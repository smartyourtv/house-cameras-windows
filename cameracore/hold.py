"""Hold — Leg 2 (2026-11-22): keep a found camera.

The pull layer every consumer on this machine shares:

- **One pull per camera per machine.** Tiles, the recorder, and
  diagnostics all read from the supervisor's buffer; nobody opens a
  second pull and trips a camera's connection limit (item 10).
- **Never fully park.** A camera with no consumer keeps a warm
  sub-stream pull, so a loss is noticed in seconds and the session
  never goes cold (item 6 — the ThinkPad streamer's Nov 15 holding
  pull, brought into the package).
- **Frame-stall watchdog ~20 s + tiered backoff** 1s → 5s → 10s →
  60s (item 9): a worker that stops delivering frames is torn down
  and re-pulled on the ladder; consumers keep their last good frame
  and their place while the producer reconnects, because the buffer
  lives here, not in the worker.
- **Keep-alive + timeouts** (items 7–8): pulls ride the engine's
  OpenCV/FFmpeg session, which speaks RTCP / SET_PARAMETER inside
  the camera's declared timeout itself, with socket timeouts set
  (stimeout) so silence becomes an error, never a hang. There is no
  ffmpeg command line here at all — and `ffmpeg -reconnect` is an
  HTTP-only flag that must never be used for RTSP. Which keep-alive
  method each camera family honours is a bench test (proof phase),
  not an assumption written into this layer.
"""
import threading
import time

from . import engine
from .util import LOG

STALL_S = 20.0            # frame-stall watchdog (item 9)
BACKOFF = [1.0, 5.0, 10.0, 60.0]
TICK_S = 2.0

# Supervisor state words — Leg 4 surfaces these per tile.
LIVE = "live"
HOLDING = "holding"
DOWN = "down"
STARTING = "starting"


class _Slot:
    def __init__(self, camera):
        self.camera = camera
        self.worker = None
        self.worker_since = 0.0
        self.wants = {}            # consumer -> mode; none = holding (sub)
        self.mode = "sub"          # effective pull mode
        self.frame = None
        self.frame_is_jpeg = False
        self.frame_at = 0.0
        self.rung = 0
        self.next_start = 0.0
        self.restarts = 0


class PullSupervisor:
    """Owns every camera pull on this machine. ``source_for(camera,
    mode)`` returns the CameraSource to pull (the app's main/sub
    choice); ``worker_factory`` is injectable for tests."""

    def __init__(self, cameras, source_for, log=LOG,
                 worker_factory=None, stall_s=STALL_S):
        self.log = log
        self.source_for = source_for
        self.worker_factory = worker_factory or (
            lambda cam, src: engine.CameraWorker(cam, src, log=log))
        self.stall_s = stall_s
        self._slots = {c.name: _Slot(c) for c in cameras if c.enabled}
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()

    # -- lifecycle ----------------------------------------------------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        for slot in self._slots.values():
            self._start_worker(slot)
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="pull-supervisor")
        self._thread.start()
        self.log("Hold: %d camera pull(s) up — one per camera, shared, "
                 "never parked." % len(self._slots))

    def stop(self):
        self._stop.set()
        for slot in self._slots.values():
            if slot.worker:
                slot.worker.stop()
                slot.worker = None

    # -- consumer interest ---------------------------------------------
    def want(self, name, mode, consumer="default", viewer="household"):
        """A consumer wants this camera at ``mode`` ('main'|'sub').
        The effective pull is main while ANY consumer wants main;
        the buffer never blanks on a change.

        D4 seat: the request carries a viewer identity and the
        camera record's ``viewers`` allowance is checked HERE, in
        the one playback path — from day one, with exactly one
        identity ("household") in use. Returns False when the
        viewer is not allowed this camera."""
        slot = self._slots.get(name)
        if slot is None:
            return False
        allowed = [v.strip() for v in
                   (getattr(slot.camera, "viewers", "household")
                    or "household").split(",")]
        if viewer not in allowed:
            self.log("Hold: viewer %s is not on %s's allowance (%s) — "
                     "pull refused." % (viewer, name,
                                        ",".join(allowed)))
            return False
        slot.wants[consumer] = mode
        self._apply_mode(slot)
        return True

    def release(self, name, consumer="default"):
        """One consumer left. When none remain, the pull drops back
        to the holding rate (sub) — it never stops; that is the
        point of holding."""
        slot = self._slots.get(name)
        if slot is None:
            return
        slot.wants.pop(consumer, None)
        self._apply_mode(slot)

    def _apply_mode(self, slot):
        effective = "main" if "main" in slot.wants.values() else "sub"
        if effective != slot.mode:
            slot.mode = effective
            self._start_worker(slot)

    # -- reads ----------------------------------------------------------
    def latest(self, name):
        slot = self._slots.get(name)
        if slot is None:
            return None, False, 0.0
        with self._lock:
            return slot.frame, slot.frame_is_jpeg, slot.frame_at

    def status(self, name):
        """(state, frame_age_seconds or None) in the Leg 4 words."""
        slot = self._slots.get(name)
        if slot is None:
            return DOWN, None
        age = time.time() - slot.frame_at if slot.frame_at else None
        if age is not None and age < 10:
            return LIVE, age
        if slot.worker is None:
            return DOWN, age
        wstate, _wage = slot.worker.status()
        if wstate == "error":
            return DOWN, age
        if age is not None and age < self.stall_s:
            return HOLDING, age
        return STARTING if slot.frame_at == 0 else HOLDING, age

    def restarts(self, name):
        slot = self._slots.get(name)
        return slot.restarts if slot else 0

    # -- record changes ---------------------------------------------------
    def refresh(self, camera):
        """The camera's record changed (repointed on identity proof,
        or the ingest ladder found its sources): re-pull from the
        record as it now stands, at the slot's current rate."""
        slot = self._slots.get(camera.name)
        if slot is None:
            if camera.enabled:
                slot = _Slot(camera)
                self._slots[camera.name] = slot
                self._start_worker(slot)
            return
        slot.camera = camera
        self._start_worker(slot)

    def sync(self, cameras):
        """Reconcile the pull set with the camera list after an
        edit: new enabled cameras start holding, removed or
        disabled ones stop."""
        wanted = {c.name: c for c in cameras if c.enabled}
        for name in list(self._slots):
            if name not in wanted:
                slot = self._slots.pop(name)
                if slot.worker:
                    slot.worker.stop()
        for name, cam in wanted.items():
            if name not in self._slots:
                slot = _Slot(cam)
                self._slots[name] = slot
                self._start_worker(slot)
            else:
                self._slots[name].camera = cam

    # -- internals --------------------------------------------------------
    def _start_worker(self, slot):
        src = self.source_for(slot.camera, slot.mode)
        if slot.worker:
            slot.worker.stop()
            slot.worker = None
        if src is None or not getattr(src, "kind", ""):
            return
        slot.worker = self.worker_factory(slot.camera, src)
        slot.worker.start()
        slot.worker_since = time.time()
        slot.next_start = 0.0

    def _run(self):
        while not self._stop.wait(TICK_S):
            now = time.time()
            for slot in self._slots.values():
                self._tick_slot(slot, now)

    def _tick_slot(self, slot, now):
        worker = slot.worker
        if worker is not None:
            frame, is_jpeg, at = worker.latest()
            if at and at != slot.frame_at:
                with self._lock:
                    slot.frame, slot.frame_is_jpeg, slot.frame_at = \
                        frame, is_jpeg, at
                slot.rung = 0
            wstate, wage = worker.status()
            stalled = (slot.frame_at and now - slot.frame_at > self.stall_s) \
                or (not slot.frame_at and wstate == "error") \
                or (not slot.frame_at and slot.worker_since
                    and now - slot.worker_since > self.stall_s * 3)
            if not stalled:
                return
            # Stall: tear down and re-pull on the ladder. The buffer
            # keeps the last good frame for consumers throughout.
            self.log("Hold: %s stalled (%s) — re-pulling (backoff "
                     "rung %d)." % (slot.camera.name,
                                    "no frames for %ds" % int(now - slot.frame_at)
                                    if slot.frame_at else "never framed",
                                    slot.rung))
            worker.stop()
            slot.worker = None
            slot.restarts += 1
            slot.next_start = now + BACKOFF[slot.rung]
            slot.rung = min(slot.rung + 1, len(BACKOFF) - 1)
            return
        if slot.next_start and now >= slot.next_start:
            self._start_worker(slot)
