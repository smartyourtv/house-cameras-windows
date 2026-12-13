"""The event bus (future-proofing amendment, rule 3).

One road for everything the house's cameras "notice", whatever
noticed it. Today the only producer is our own frame analysis and
the viewer's liveness transitions — this fleet's cameras cannot
speak for themselves (no ONVIF event pull-point on any of the six,
proven 2026-11-20). A future camera's native events — an ONVIF
subscription, onboard detection — feed THIS bus through the same
emit() call, and nothing downstream (recorder, diagnostics, any
future alerting) cares where an event was born: the source rides
on the event itself.

Sources: "frame" (our analysis) · "native" (the camera's own
events — an ONVIF subscription or onboard detection; the D1 seat)
· "external" (something outside triggered us; the N8 seat) ·
"viewer" (the reader's own state transitions — liveness changes
ride the same road). Older spellings "onvif"/"onboard" are
accepted and normalized to "native".

The bus is deliberately small: emit, subscribe, recent. Events
also append to a JSONL file when one is set, so a restart does
not erase the recent past.

Pile-2 seats carried on every event from day one (D3/D5/D7):
labels[] (label + confidence — today's motion writes "motion"
only, honestly), zone, recorder_id, site_id, and a topic family
("camera.native" is D1's reserved namespace; "camera.control" is
D2's). Retrofitting any of these onto an aging archive is the
expensive path; the fields cost nothing now.
"""
import json
import os
import threading
import time
from dataclasses import dataclass, asdict, field

SOURCES = ("frame", "native", "external", "viewer")
_SOURCE_ALIASES = {"onvif": "native", "onboard": "native"}


@dataclass
class Event:
    camera: str          # the camera record's name (identity, not address)
    kind: str            # "motion" | "liveness" | "tamper" | ... (open set)
    at: float            # epoch seconds (UTC by construction)
    source: str = "frame"
    detail: str = ""
    topic: str = ""      # bus family, e.g. "camera.native" (D1 seat)
    labels: list = field(default_factory=list)  # D5: [{label, confidence}]
    zone: str = ""       # D5: the zone the event fired in, when known
    recorder_id: str = ""  # D3: which recorder wrote it, when one did
    site_id: str = "home"  # D7: the site the event belongs to

    def line(self):
        stamp = time.strftime("%H:%M:%S", time.localtime(self.at))
        return "%s — %s — %s (via %s)%s" % (
            stamp, self.camera, self.kind, self.source,
            (" — " + self.detail) if self.detail else "")


class EventBus:
    """In-process bus + ring of the most recent events + an
    optional JSONL tail on disk. Thread-safe; emit never blocks a
    producer on a slow subscriber (callbacks run inline but are
    expected to be trivial — queue inside the subscriber if not)."""

    def __init__(self, ring_size=200, path=""):
        self._ring = []
        self._ring_size = ring_size
        self._subs = []
        self._lock = threading.Lock()
        self._path = path

    def subscribe(self, callback, topic=""):
        """Subscribe to every event, or to one topic family
        (prefix match — "camera.native" hears the D1 seat)."""
        with self._lock:
            self._subs.append((callback, topic))

    def emit(self, camera, kind, source="frame", detail="", at=None,
             topic="", labels=None, zone="", recorder_id="",
             site_id="home"):
        source = _SOURCE_ALIASES.get(source, source)
        ev = Event(camera=camera, kind=kind,
                   at=at if at is not None else time.time(),
                   source=source if source in SOURCES else "frame",
                   detail=detail, topic=topic,
                   labels=list(labels) if labels else [],
                   zone=zone, recorder_id=recorder_id, site_id=site_id)
        with self._lock:
            self._ring.append(ev)
            del self._ring[:-self._ring_size]
            subs = list(self._subs)
        if self._path:
            try:
                with open(self._path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(asdict(ev)) + "\n")
            except OSError:
                pass    # the bus never fails a producer over its log
        for cb, topic_filter in subs:
            if topic_filter and not ev.topic.startswith(topic_filter):
                continue
            try:
                cb(ev)
            except Exception:
                pass    # a broken subscriber never breaks the bus
        return ev

    def recent(self, n=20, camera=""):
        with self._lock:
            items = [e for e in self._ring
                     if not camera or e.camera == camera]
        return items[-n:]


def default_path(data_dir):
    return os.path.join(data_dir, "events.jsonl")
