"""Leg 4 tests (2026-11-22): one liveness assessment, the honest
failure classes, and a surface that stamps — and watches — itself."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cameracore import hold, liveness  # noqa: E402
from cameracore.identity import Resolution  # noqa: E402
from cameracore.models import Camera  # noqa: E402


class FakeSupervisor:
    def __init__(self, state=hold.DOWN, age=None, framed=False, restarts=0):
        self._state, self._age = state, age
        self._framed, self._restarts = framed, restarts

    def status(self, name):
        return self._state, self._age

    def latest(self, name):
        return (None, False, 100.0) if self._framed else (None, False, 0.0)

    def restarts(self, name):
        return self._restarts


def res(outcome):
    r = Resolution(camera=None)
    r.outcome = outcome
    return r


class TestAssess(unittest.TestCase):
    def cam(self):
        return Camera(name="house-4", host="192.168.40.50", family="hip2p")

    def test_live_line_has_state_and_age(self):
        sup = FakeSupervisor(state=hold.LIVE, age=0.4, framed=True)
        lv = liveness.assess(self.cam(), sup)
        self.assertEqual(lv.failure, "")
        self.assertIn("LIVE", lv.line())
        self.assertIn("0.4s", lv.line())

    def test_not_proven_is_cant_find_never_dead(self):
        sup = FakeSupervisor(state=hold.DOWN, framed=False)
        lv = liveness.assess(self.cam(), sup,
                             {"house-4": res("not-proven")})
        self.assertEqual(lv.failure, liveness.CANT_FIND)
        self.assertIn("not dead", lv.line())
        self.assertNotIn("dead camera", lv.line().lower().replace(
            "not dead", ""))

    def test_framed_then_lost_is_cant_hold(self):
        sup = FakeSupervisor(state=hold.DOWN, age=45.0, framed=True,
                             restarts=2)
        lv = liveness.assess(self.cam(), sup,
                             {"house-4": res("proven")})
        self.assertEqual(lv.failure, liveness.CANT_HOLD)

    def test_never_framed_with_filed_host_is_unreachable(self):
        sup = FakeSupervisor(state=hold.DOWN, framed=False, restarts=0)
        lv = liveness.assess(self.cam(), sup,
                             {"house-4": res("proven")})
        self.assertEqual(lv.failure, liveness.UNREACHABLE)
        self.assertIn("192.168.40.50", lv.line())

    def test_ambiguous_is_a_surface_not_a_class(self):
        sup = FakeSupervisor(state=hold.DOWN, framed=False)
        lv = liveness.assess(self.cam(), sup,
                             {"house-4": res("ambiguous")})
        self.assertEqual(lv.failure, "")
        self.assertIn("two possible matches", lv.line())

    def test_recorder_word_rides_along(self):
        class FakeRecorder:
            def status(self, name):
                return "recording"
        sup = FakeSupervisor(state=hold.LIVE, age=1.0, framed=True)
        lv = liveness.assess(self.cam(), sup, recorder=FakeRecorder())
        self.assertIn("recording", lv.line())


class TestSurface(unittest.TestCase):
    def test_stamp_and_staleness(self):
        sup = FakeSupervisor(state=hold.LIVE, age=0.5, framed=True)
        cam = Camera(name="house-1", host="h", family="hip2p")
        surface = liveness.LivenessSurface.take([cam], sup, now=1000.0)
        fresh = surface.render(now=1010.0)
        self.assertIn("as of", fresh[0])
        self.assertNotIn("STALE", fresh[0])
        stale = surface.render(now=1000.0 + liveness.STALE_S + 5)
        self.assertIn("STALE", stale[0])
        self.assertTrue(surface.is_stale(now=1000.0 + liveness.STALE_S + 5))
        self.assertFalse(surface.is_stale(now=1000.0 + 5))


if __name__ == "__main__":
    unittest.main()
