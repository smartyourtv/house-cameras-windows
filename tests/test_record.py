"""Leg 3 tests (2026-11-22): the weekly grid, the archive root
choice, overwrite-oldest retention, segment discipline, and the
one-recorder roles — all driven by hand with fakes, no cv2."""
import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cameracore import recorder as rec  # noqa: E402
from cameracore import schedule as sched  # noqa: E402
from cameracore.models import Camera  # noqa: E402

QUIET = lambda *a, **k: None  # noqa: E731


class TestSchedule(unittest.TestCase):
    def test_grid_shape_and_due(self):
        mon_0900 = datetime(2026, 11, 23, 9, 0)     # a Monday
        self.assertEqual(mon_0900.weekday(), 0)
        self.assertFalse(sched.due(sched.empty_grid(), mon_0900))
        self.assertTrue(sched.due(sched.full_grid(), mon_0900))
        g = sched.set_slot(sched.empty_grid(), 0, 18, True)  # Mon 09:00
        self.assertTrue(sched.due(g, mon_0900))
        self.assertTrue(sched.due(g, datetime(2026, 11, 23, 9, 29)))
        self.assertFalse(sched.due(g, datetime(2026, 11, 23, 9, 30)))
        self.assertFalse(sched.due(g, datetime(2026, 11, 24, 9, 0)))

    def test_nights_preset(self):
        g = sched.nights_grid()
        self.assertTrue(sched.due(g, datetime(2026, 11, 23, 23, 0)))
        self.assertTrue(sched.due(g, datetime(2026, 11, 23, 3, 0)))
        self.assertFalse(sched.due(g, datetime(2026, 11, 23, 12, 0)))

    def test_malformed_grid_fails_safe(self):
        when = datetime(2026, 11, 23, 9, 0)
        self.assertFalse(sched.due("garbage", when))
        self.assertFalse(sched.due("", when))
        self.assertFalse(sched.is_valid("garbage"))
        self.assertTrue(sched.is_valid(sched.full_grid()))


class Usage:
    def __init__(self, total, free):
        self.total, self.free = total, free


class TestArchiveRoot(unittest.TestCase):
    def test_largest_disk_wins(self):
        sizes = {"/": Usage(100, 50), "/mnt": Usage(4000, 3900),
                 "/media": Usage(500, 400)}
        home = os.path.expanduser("~")
        sizes[home] = Usage(900, 800)
        root = rec.default_archive_root(usage=lambda p: sizes[p],
                                        platform="linux")
        self.assertEqual(root, os.path.join("/mnt", "HouseCameras"))


class TestRetention(unittest.TestCase):
    def test_oldest_first_until_floor_and_spare_kept(self):
        with tempfile.TemporaryDirectory() as td:
            paths = []
            for i, name in enumerate(("a.mp4", "b.mp4", "c.mp4")):
                p = os.path.join(td, "cam", "2026-11-22", name)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "wb") as fh:
                    fh.write(b"x" * 100)
                os.utime(p, (1000 + i * 100, 1000 + i * 100))
                paths.append(p)
            state = {"free": 10}

            def usage(_p):
                return Usage(10 ** 6, state["free"])

            logs = []
            deleted = rec.enforce_floor(
                td, floor=30, spare=[paths[0]],
                log=lambda m: logs.append(m), usage=usage)
            # free never rises in this fake, so everything deletable
            # goes — oldest first, the spared (open) segment kept.
            self.assertEqual(deleted, [paths[1], paths[2]])
            self.assertTrue(os.path.exists(paths[0]))
            self.assertEqual(len(logs), 2)

    def test_above_floor_deletes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            deleted = rec.enforce_floor(
                td, floor=10, log=QUIET,
                usage=lambda p: Usage(10 ** 6, 10 ** 6))
            self.assertEqual(deleted, [])


class FakeSupervisor:
    def __init__(self):
        self.frame = (None, False, 0.0)
        self.wants = []

    def latest(self, name):
        return self.frame

    def want(self, name, mode, consumer="default"):
        self.wants.append((name, mode, consumer))

    def release(self, name, consumer="default"):
        self.wants.append((name, "released", consumer))


class FakeWriter:
    def __init__(self, path):
        self.path = path
        self.frames = []
        self.closed = False

    def write(self, frame, is_jpeg):
        self.frames.append(frame)

    def close(self):
        self.closed = True


class TestRecorder(unittest.TestCase):
    def make(self, role="primary", present=True, grid=None):
        cam = Camera(name="house-1", host="h", family="hip2p",
                     record_schedule=grid if grid is not None
                     else sched.full_grid())
        sup = FakeSupervisor()
        made = []

        def factory(path):
            w = FakeWriter(path)
            made.append(w)
            return w

        r = rec.Recorder(sup, [cam], "/archive", role=role,
                         primary_host="bill",
                         primary_present=lambda: present,
                         log=QUIET, writer_factory=factory)
        return r, sup, made

    def test_records_in_slot_with_prerecord_and_rolls(self):
        r, sup, made = self.make()
        t0 = datetime(2026, 11, 23, 9, 0, 10)
        sup.frame = ("F1", False, 1000.0)
        r._tick(t0)                       # pre-buffer only (frame seen)
        sup.frame = ("F2", False, 1001.0)
        r._tick(datetime(2026, 11, 23, 9, 0, 12))
        self.assertEqual(len(made), 1)    # segment opened
        self.assertIn("090000.mp4", made[0].path)   # wall-aligned
        self.assertEqual(made[0].frames[:2], ["F1", "F2"])  # pre-roll
        self.assertEqual(r.status("house-1"), "recording")
        self.assertIn(("house-1", "main", "recorder"), sup.wants)
        r._tick(datetime(2026, 11, 23, 9, 5, 1))    # next segment
        self.assertTrue(made[0].closed)
        self.assertEqual(len(made), 2)
        self.assertIn("090500.mp4", made[1].path)

    def test_no_record_outside_schedule(self):
        r, sup, made = self.make(grid=sched.empty_grid())
        sup.frame = ("F1", False, 1000.0)
        r._tick(datetime(2026, 11, 23, 9, 0, 10))
        self.assertEqual(made, [])
        self.assertEqual(r.status("house-1"),
                         "idle (not in a scheduled slot)")

    def test_secondary_defers_and_takes_over(self):
        r, sup, made = self.make(role="secondary", present=True)
        sup.frame = ("F1", False, 1000.0)
        r._tick(datetime(2026, 11, 23, 9, 0, 10))
        self.assertEqual(made, [])        # primary has it
        self.assertEqual(r.status("house-1"),
                         "standing by (primary has it)")
        r2, sup2, made2 = self.make(role="secondary", present=False)
        sup2.frame = ("F1", False, 1000.0)
        r2._tick(datetime(2026, 11, 23, 9, 0, 10))
        self.assertEqual(len(made2), 1)   # primary absent: takeover

    def test_off_role_never_records(self):
        r, sup, made = self.make(role="off")
        self.assertFalse(r.active())
        self.assertEqual(r.status("house-1"), "off")

    def test_writer_failure_is_loud_not_silent(self):
        cam = Camera(name="house-1", host="h", family="hip2p",
                     record_schedule=sched.full_grid())
        sup = FakeSupervisor()
        sup.frame = ("F1", False, 1000.0)

        def bad_factory(path):
            raise RuntimeError("disk gone")

        r = rec.Recorder(sup, [cam], "/archive", role="primary",
                         log=QUIET, writer_factory=bad_factory)
        r._tick(datetime(2026, 11, 23, 9, 0, 10))
        self.assertTrue(r.status("house-1").startswith("error"))


if __name__ == "__main__":
    unittest.main()
