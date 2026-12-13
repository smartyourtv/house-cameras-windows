"""Leg 2 hold-layer tests (2026-11-22): one shared pull per camera,
never parked, the ~20s stall watchdog with the tiered ladder, and a
consumer-preserving buffer. Driven by hand — no real time passes."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cameracore import hold  # noqa: E402
from cameracore.models import Camera, CameraSource  # noqa: E402

QUIET = lambda *a, **k: None  # noqa: E731


class FakeWorker:
    def __init__(self, cam, src):
        self.camera, self.source = cam, src
        self.frame_at = 0.0
        self.state = "starting"
        self.stopped = False
        self.started = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def latest(self):
        return ("FRAME", False, self.frame_at) if self.frame_at else (None, False, 0.0)

    def status(self):
        age = (1000.0 - self.frame_at) if self.frame_at else None
        return self.state, age


def make_supervisor(cams):
    made = []

    def factory(cam, src):
        w = FakeWorker(cam, src)
        made.append(w)
        return w

    def source_for(cam, mode):
        return CameraSource(kind="rtsp", path="/11" if mode == "main" else "/12")

    sup = hold.PullSupervisor(cams, source_for, log=QUIET,
                              worker_factory=factory)
    return sup, made


class TestHold(unittest.TestCase):
    def setUp(self):
        self.cams = [Camera(name="a", host="h1", family="hip2p"),
                     Camera(name="b", host="h2", family="hip2p"),
                     Camera(name="off", host="h3", family="hip2p",
                            enabled=False)]

    def test_one_pull_per_enabled_camera(self):
        sup, made = make_supervisor(self.cams)
        sup.start()
        self.assertEqual(len(made), 2)          # 'off' gets no pull
        self.assertEqual(sup.status("off"), (hold.DOWN, None))
        sup.stop()

    def test_never_parks_on_release(self):
        sup, made = make_supervisor(self.cams)
        sup.start()
        sup.want("a", "main")
        self.assertEqual(made[-1].source.path, "/11")
        sup.release("a")
        self.assertEqual(made[-1].source.path, "/12")   # back to holding
        self.assertIsNotNone(sup._slots["a"].worker)    # still pulling
        sup.stop()

    def test_buffer_survives_stall_restart(self):
        sup, made = make_supervisor(self.cams)
        sup.start()
        slot = sup._slots["a"]
        slot.worker.frame_at = 100.0
        sup._tick_slot(slot, 101.0)                      # buffer takes it
        self.assertEqual(sup.latest("a"), ("FRAME", False, 100.0))
        slot.worker.state = "live"
        sup._tick_slot(slot, 121.0)                      # 21s stale: stall
        self.assertIsNone(slot.worker)
        self.assertEqual(slot.restarts, 1)
        # The consumer still sees the last good frame throughout.
        self.assertEqual(sup.latest("a"), ("FRAME", False, 100.0))
        sup.stop()

    def test_backoff_ladder_and_reset(self):
        sup, made = make_supervisor(self.cams)
        sup.start()
        slot = sup._slots["a"]
        now = 200.0
        # Stalls with no frame in between climb the ladder.
        for expected in (1.0, 5.0, 10.0, 60.0, 60.0):
            slot.worker.state = "error"                  # never framed
            sup._tick_slot(slot, now)                    # stall fires
            self.assertEqual(slot.next_start, now + expected)
            deadline = slot.next_start
            sup._tick_slot(slot, deadline)               # re-pull
            self.assertIsNotNone(slot.worker)
            now = deadline
        # A delivered frame resets the ladder to the bottom rung.
        slot.worker.frame_at = now
        sup._tick_slot(slot, now + 0.5)                  # buffer takes it
        self.assertEqual(slot.rung, 0)
        slot.worker.state = "live"
        sup._tick_slot(slot, now + 100.0)                # stale again
        self.assertEqual(slot.next_start, now + 100.0 + 1.0)
        sup.stop()

    def test_status_words(self):
        sup, made = make_supervisor(self.cams)
        sup.start()
        slot = sup._slots["a"]
        slot.worker.frame_at = 100.0
        sup._tick_slot(slot, 101.0)
        import time as _t
        slot.frame_at = _t.time() - 3
        self.assertEqual(sup.status("a")[0], hold.LIVE)
        slot.frame_at = _t.time() - 15
        self.assertEqual(sup.status("a")[0], hold.HOLDING)
        slot.worker.state = "error"
        slot.frame_at = 0.0
        self.assertEqual(sup.status("a")[0], hold.DOWN)
        sup.stop()


if __name__ == "__main__":
    unittest.main()
