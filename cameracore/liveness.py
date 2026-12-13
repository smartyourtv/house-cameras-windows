"""Liveness — Leg 4 (2026-11-22): say, in plain words, what each
camera is doing right now — in every reader, from one assessment.

- **State + frame age everywhere:** LIVE / HOLDING / DOWN /
  STARTING and how old the newest picture is, computed once here
  from the pull supervisor, the last identity pass, and the
  recorder — the grid tile, the single view, and Diagnostics all
  read the same lines, so they can never disagree.
- **Honest failure words** (item 17): a camera that is not live is
  classed by what is actually wrong — *can't find* (identity not
  proven; still looking), *can't hold* (found and proven, but the
  pull will not stay up), *unreachable* (an address is on file but
  nothing answers there) — and a camera is never, in any words,
  "dead."
- **The surface watches itself** (item 16): every liveness reading
  carries the time it was taken; a reader holding a reading older
  than the staleness limit must say so instead of presenting old
  news as now.
"""
import time
from dataclasses import dataclass, field

from . import hold

STALE_S = 30.0

STATE_WORDS = {
    hold.LIVE: "LIVE",
    hold.HOLDING: "HOLDING",
    hold.DOWN: "DOWN",
    hold.STARTING: "STARTING",
}

CANT_FIND = "can't find"
CANT_HOLD = "can't hold"
UNREACHABLE = "unreachable"


@dataclass
class CameraLiveness:
    name: str
    state: str = hold.DOWN
    frame_age: float = None
    failure: str = ""            # one of the classes above, or ""
    detail: str = ""
    recorder_word: str = ""

    def line(self):
        parts = ["%s — %s" % (self.name, STATE_WORDS.get(self.state, "DOWN"))]
        if self.frame_age is not None:
            parts.append("picture %s old" % _age_words(self.frame_age))
        if self.failure:
            parts.append(self.failure)
        if self.detail:
            parts.append(self.detail)
        if self.recorder_word:
            parts.append(self.recorder_word)
        return " · ".join(parts)


def _age_words(age):
    if age < 2:
        return "%.1fs" % age
    if age < 90:
        return "%ds" % int(age)
    return "%dm %ds" % (int(age // 60), int(age % 60))


def assess(camera, supervisor, identity_state=None, recorder=None):
    """One camera's liveness, from the live instruments."""
    identity_state = identity_state or {}
    state, age = supervisor.status(camera.name)
    live = CameraLiveness(name=camera.name, state=state, frame_age=age)
    res = identity_state.get(camera.name)
    framed = supervisor.latest(camera.name)[2] > 0
    if state != hold.LIVE:
        if res is not None and res.outcome == "not-proven":
            live.failure = CANT_FIND
            live.detail = "still looking — not dead"
        elif res is not None and res.outcome == "ambiguous":
            live.detail = "two possible matches — needs a look; " \
                          "nothing was repointed"
        elif not framed and camera.host:
            live.failure = UNREACHABLE
            live.detail = "%s isn't answering" % camera.host
        elif framed or supervisor.restarts(camera.name) > 0:
            live.failure = CANT_HOLD
            live.detail = "found and proven, but the pull won't stay up"
        elif res is not None and res.outcome == "proven":
            live.failure = CANT_HOLD
            live.detail = "found and proven, but the pull won't stay up"
    if recorder is not None:
        word = recorder.status(camera.name)
        if word == "recording":
            live.recorder_word = "recording"
        elif word.startswith("error"):
            live.recorder_word = word
    return live


def assess_all(cameras, supervisor, identity_state=None, recorder=None):
    return [assess(c, supervisor, identity_state, recorder)
            for c in cameras if c.enabled]


@dataclass
class LivenessSurface:
    """A liveness reading plus the time it was taken. Readers show
    the stamp; a stale reading announces itself (item 16)."""
    lines: list = field(default_factory=list)
    taken_at: float = 0.0

    @classmethod
    def take(cls, cameras, supervisor, identity_state=None,
             recorder=None, now=None):
        return cls(lines=[lv.line() for lv in
                          assess_all(cameras, supervisor,
                                     identity_state, recorder)],
                   taken_at=now if now is not None else time.time())

    def age(self, now=None):
        return (now if now is not None else time.time()) - self.taken_at

    def is_stale(self, now=None):
        return self.age(now) > STALE_S

    def render(self, now=None):
        stamp = time.strftime("%H:%M:%S", time.localtime(self.taken_at))
        head = "Camera liveness — as of %s" % stamp
        if self.is_stale(now):
            head += " — THIS READING IS STALE (taken %s ago); " \
                    "it may no longer be true" % _age_words(self.age(now))
        return [head] + list(self.lines)
