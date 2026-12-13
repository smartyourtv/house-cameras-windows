"""Record — Leg 3 (2026-11-22): the recorder half of the package.

- **Schedule:** each camera's weekly grid (cameracore.schedule)
  decides; the recorder writes only inside due slots.
- **Segments:** 5 minutes, wall-clock aligned, laid out as
  ``<archive>/<camera>/<YYYY-MM-DD>/<HHMMSS>.mp4`` (Bill's TRecord
  habit, kept). A 5-second pre-record buffer seeds each segment,
  so a slot's first seconds are never missing.
- **One pull:** the recorder reads the shared PullSupervisor and
  asks it for the main stream while recording — it never opens a
  pull of its own (Leg 2, item 10).
- **Retention:** overwrite-oldest with a hard 10 GB free-space
  floor: the janitor deletes oldest segments first, logs every
  deletion, spares the segment being written, and never lets a
  full disk stop the recorder (item 13).
- **Archive root:** defaults to the largest local disk — never
  silently the system drive when a bigger disk sits idle (the
  Bill lesson: ~9 days of history beside an idle 3.7 TB E:).
- **One-recorder discipline** (item 15): a config role — primary
  records; secondary records only while the primary is provably
  absent from the LAN, and logs takeover and hand-back; off never
  records. Each machine writes only its own archive, so a network
  partition can duplicate coverage but can never corrupt it.
"""
import collections
import os
import shutil
import threading
import time
from datetime import datetime

from . import schedule as sched
from .util import LOG

SEGMENT_S = 300
PRE_RECORD_S = 5
FLOOR_BYTES = 10 * 1024 ** 3
POLL_S = 0.2


def default_archive_root(usage=shutil.disk_usage, platform=None):
    """The largest local disk's HouseCameras folder. Candidates are
    injected in tests; on the real machine: every fixed drive on
    Windows, the usual mounts on Linux."""
    import sys
    platform = platform or sys.platform
    if platform == "win32":
        candidates = ["%s:\\" % chr(c) for c in range(ord("C"), ord("Z") + 1)]
    else:
        candidates = ["/", "/mnt", "/media", os.path.expanduser("~")]
    best, best_total = None, -1
    for cand in candidates:
        try:
            if not os.path.exists(cand):
                continue
            total = usage(cand).total
        except Exception:
            continue
        if total > best_total:
            best, best_total = cand, total
    return os.path.join(best or os.path.expanduser("~"), "HouseCameras")


def segment_path(root, camera_name, when):
    day = when.strftime("%Y-%m-%d")
    return os.path.join(root, camera_name, day,
                        when.strftime("%H%M%S") + ".mp4")


def list_segments(root):
    """All segments under the archive root, oldest first."""
    found = []
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if name.endswith(".mp4"):
                path = os.path.join(dirpath, name)
                try:
                    found.append((os.path.getmtime(path), path))
                except OSError:
                    pass
    found.sort()
    return [p for _t, p in found]


def enforce_floor(root, floor=FLOOR_BYTES, spare=(), log=LOG,
                  usage=shutil.disk_usage):
    """Delete oldest segments until free space reaches the floor.
    Returns the list of deleted paths (every one logged)."""
    deleted = []
    spare = set(spare)
    try:
        free = usage(root).free
    except Exception:
        return deleted
    if free >= floor:
        return deleted
    for path in list_segments(root):
        if path in spare:
            continue
        try:
            os.remove(path)
            deleted.append(path)
            log("Record: disk floor — deleted oldest segment %s" % path)
        except OSError:
            continue
        try:
            free = usage(root).free
        except Exception:
            break
        if free >= floor:
            break
    return deleted


class _Cv2Writer:
    """The real segment writer (cv2.VideoWriter, mp4v). Frames may
    be ndarrays or JPEG bytes; the segment's size is fixed by its
    first frame and later frames are resized to match."""

    def __init__(self, path, fps=15.0):
        import cv2
        self._cv2 = cv2
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._path = path
        self._fps = fps
        self._writer = None
        self._size = None

    def write(self, frame, is_jpeg):
        cv2 = self._cv2
        if is_jpeg:
            import numpy as np
            frame = cv2.imdecode(np.frombuffer(frame, dtype=np.uint8),
                                 cv2.IMREAD_COLOR)
            if frame is None:
                return
        if self._writer is None:
            h, w = frame.shape[:2]
            self._size = (w, h)
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            self._writer = cv2.VideoWriter(self._path, fourcc,
                                           self._fps, self._size)
            if not self._writer.isOpened():
                raise RuntimeError("could not open segment writer for %s"
                                   % self._path)
        if (frame.shape[1], frame.shape[0]) != self._size:
            frame = cv2.resize(frame, self._size)
        self._writer.write(frame)

    def close(self):
        if self._writer is not None:
            self._writer.release()
            self._writer = None


class Recorder:
    """Owns recording for every camera on this machine.

    ``supervisor`` is the Leg 2 PullSupervisor; ``cameras`` carry
    the schedules; ``primary_present()`` is the secondary role's
    absence probe (injectable; the default probes the primary's
    host in the neighbor table / by TCP). ``writer_factory(path)``
    is injectable for tests."""

    CONSUMER = "recorder"

    def __init__(self, supervisor, cameras, archive_root, role="off",
                 primary_host="", primary_present=None, log=LOG,
                 writer_factory=None, floor=FLOOR_BYTES, recorder_id=""):
        self.supervisor = supervisor
        self.cameras = {c.name: c for c in cameras}
        self.archive_root = archive_root
        self.role = role
        # D3 seat: this recorder's identity, stamped into every
        # segment's index record from day one — splitting a merged
        # archive later must never mean re-indexing everything.
        self.recorder_id = recorder_id or "recorder"
        self.primary_host = primary_host
        self.primary_present = primary_present or self._default_probe
        self.log = log
        self.writer_factory = writer_factory or (lambda p: _Cv2Writer(p))
        self.floor = floor
        self._stop = threading.Event()
        self._thread = None
        self._open = {}       # name -> (writer, path, segment_start)
        self._pre = {c.name: collections.deque() for c in cameras}
        self._last_at = {}
        self._written_at = {}
        self._last_janitor = 0.0
        self._taking_over = False
        self.errors = {}

    # -- role ---------------------------------------------------------
    def _default_probe(self):
        if not self.primary_host:
            return False
        from .identity import neighbor_mac
        if neighbor_mac(self.primary_host):
            return True
        import socket
        try:
            with socket.create_connection((self.primary_host, 554), timeout=1):
                return True
        except OSError:
            return False

    def active(self):
        """Whether this machine should be recording right now."""
        if self.role == "primary":
            return True
        if self.role == "secondary":
            present = self.primary_present()
            if present and self._taking_over:
                self.log("Record: primary is back — handing recording "
                         "back and standing down.")
                self._taking_over = False
            if not present and not self._taking_over:
                self.log("Record: primary absent — this machine is "
                         "taking over recording.")
                self._taking_over = True
            return not present
        return False

    # -- lifecycle ------------------------------------------------------
    def start(self):
        if self.role == "off":
            self.log("Record: role is off — this machine does not record.")
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="recorder")
        self._thread.start()
        self.log("Record: %s recording from %s (floor %s GB)."
                 % (self.role, self.archive_root,
                    int(self.floor / 1024 ** 3)))

    def stop(self):
        self._stop.set()
        for name in list(self._open):
            self._close_segment(name)

    # -- the loop ---------------------------------------------------------
    def _run(self):
        while not self._stop.wait(POLL_S):
            try:
                self._tick(datetime.now())
            except Exception as exc:  # a recorder must not die quietly
                self.log("Record: tick failed (%s) — continuing." % exc)

    def _tick(self, now):
        is_active = self.active()
        for name, cam in self.cameras.items():
            frame, is_jpeg, at = self.supervisor.latest(name)
            if at and at != self._last_at.get(name):
                self._last_at[name] = at
                self._push_pre(name, frame, is_jpeg, at)
            due = is_active and sched.due(cam.record_schedule, now)
            if due:
                self._record(name, now)
            elif name in self._open:
                self._close_segment(name)
                self.supervisor.release(name, consumer=self.CONSUMER)

    def _push_pre(self, name, frame, is_jpeg, at):
        buf = self._pre[name]
        buf.append((at, frame, is_jpeg))
        while buf and at - buf[0][0] > PRE_RECORD_S + 1:
            buf.popleft()

    def _record(self, name, now):
        slot_start = now.replace(second=0, microsecond=0)
        slot_start = slot_start.replace(
            minute=(slot_start.minute // 5) * 5)
        current = self._open.get(name)
        if current is not None and current[2] != slot_start:
            self._close_segment(name)
            current = None
        if current is None:
            path = segment_path(self.archive_root, name, slot_start)
            try:
                writer = self.writer_factory(path)
            except Exception as exc:
                self.errors[name] = str(exc)
                self.log("Record: %s — could not start a segment (%s)."
                         % (name, exc))
                return
            self._open[name] = (writer, path, slot_start)
            self.supervisor.want(name, "main", consumer=self.CONSUMER)
            for at0, frame, is_jpeg in list(self._pre[name]):
                writer.write(frame, is_jpeg)   # the 5s pre-record
                self._written_at[name] = at0
            self.errors.pop(name, None)
        writer = self._open[name][0]
        frame, is_jpeg, at = self.supervisor.latest(name)
        if at and at != self._written_at.get(name):
            writer.write(frame, is_jpeg)
            self._written_at[name] = at
        if now.timestamp() - self._last_janitor >= 60:
            self._last_janitor = now.timestamp()
            self._janitor()

    def _close_segment(self, name):
        writer, path, start = self._open.pop(name)
        try:
            writer.close()
        except Exception:
            pass
        self.log("Record: %s segment closed: %s" % (name, path))
        self._index_segment(name, path, start)

    def _index_segment(self, name, path, start):
        """The sidecar index (D3 seat + the open-archive rule):
        one JSON line per closed segment in the day folder's
        index.jsonl — camera, file, start in UTC epoch, the
        recorder that wrote it, the site it belongs to. This is
        the substrate A4's timeline and A12's re-analysis read;
        segment filenames stay the local wall-clock names the
        Leg 3 layout fixed, the INDEX is the data."""
        import json as _json
        cam = self.cameras.get(name)
        row = {"camera": name, "file": os.path.basename(path),
               "start_utc": start.timestamp() if start else 0,
               "recorder_id": self.recorder_id,
               "site_id": getattr(cam, "site_id", "home") or "home"}
        try:
            with open(os.path.join(os.path.dirname(path),
                                   "index.jsonl"), "a",
                      encoding="utf-8") as fh:
                fh.write(_json.dumps(row) + "\n")
        except OSError as exc:
            self.log("Record: %s — segment index write failed (%s); "
                     "the segment itself is safe." % (name, exc))

    def _janitor(self):
        spare = [path for _w, path, _s in self._open.values()]
        enforce_floor(self.archive_root, floor=self.floor,
                      spare=spare, log=self.log)

    # -- status for Leg 4 ---------------------------------------------------
    def status(self, name):
        if self.role == "off":
            return "off"
        if name in self.errors:
            return "error: %s" % self.errors[name]
        if name in self._open:
            return "recording"
        if self.role == "secondary" and not self._taking_over:
            return "standing by (primary has it)"
        return "idle (not in a scheduled slot)"
