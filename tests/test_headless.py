"""Headless runtime + recorder-floor tests (2026-11-24).

The Tiara gap: the package had no headless entry point, and no
construction site passed a floor to the Recorder — so a staged
deployment quota (Tiara's 4.0 TB) silently could not exist. These
tests pin both fixes: the floor rides config into the constructor
at the runtime's call site, and the headless runtime wires
supervisor + recorder with no window anywhere on the path.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cameracore import headless, settings as appsettings  # noqa: E402
from cameracore import recorder as recorder_mod  # noqa: E402
from cameracore.models import Camera, CameraSource  # noqa: E402

QUIET = lambda *a, **k: None  # noqa: E731


class TestRecorderFloorSetting(unittest.TestCase):
    def test_default_is_the_package_floor(self):
        self.assertEqual(appsettings.recorder_floor_bytes({}),
                         recorder_mod.FLOOR_BYTES)
        self.assertEqual(
            appsettings.recorder_floor_bytes(dict(appsettings.DEFAULTS)),
            10 * 1024 ** 3)

    def test_staged_floor_converts(self):
        self.assertEqual(
            appsettings.recorder_floor_bytes({"recorder_floor_gb": 4096}),
            4096 * 1024 ** 3)
        self.assertEqual(
            appsettings.recorder_floor_bytes({"recorder_floor_gb": 4}),
            4 * 1024 ** 3)

    def test_bad_values_fall_back_never_zero(self):
        for bad in (0, -5, "abc", None):
            self.assertEqual(
                appsettings.recorder_floor_bytes(
                    {"recorder_floor_gb": bad}),
                recorder_mod.FLOOR_BYTES)

    def test_floor_survives_save_load_round_trip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            cfg = dict(appsettings.DEFAULTS)
            cfg["recorder_floor_gb"] = 4096
            appsettings.save_settings(cfg, base=td)
            loaded, repaired = appsettings.load_settings(
                base=td, log=QUIET)
            self.assertFalse(repaired)
            self.assertEqual(loaded["recorder_floor_gb"], 4096)

    def test_effective_names_the_floor_and_its_source(self):
        rows = dict((label, (value, src)) for label, value, src
                    in appsettings.effective(
                        {"recorder_floor_gb": 4096},
                        usage=lambda p: _Usage()))
        self.assertIn("Recording floor — free space kept", rows)
        self.assertEqual(rows["Recording floor — free space kept"][0],
                         "4096 GB")
        self.assertEqual(rows["Recording floor — free space kept"][1],
                         "settings file")
        rows = dict((label, (value, src)) for label, value, src
                    in appsettings.effective(
                        {}, usage=lambda p: _Usage()))
        self.assertEqual(rows["Recording floor — free space kept"][0],
                         "10 GB")
        self.assertIn("default", rows["Recording floor — free space kept"][1])


class _Usage:
    total = 8000 * 1024 ** 3
    free = 6000 * 1024 ** 3


class FakeSupervisor:
    def __init__(self):
        self.started = False
        self.stopped = False
        self.refreshed = []

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def refresh(self, cam):
        self.refreshed.append(cam.name)

    def latest(self, name):
        return None, False, 0.0

    def status(self, name):
        return "down", None


class FakeRecorder:
    def __init__(self):
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def status(self, name):
        return "idle (not in a scheduled slot)"


class FakeBus:
    def __init__(self):
        self.emitted = []

    def emit(self, *args, **kwargs):
        self.emitted.append((args, kwargs))


class TestHeadlessRuntime(unittest.TestCase):
    def _runtime(self, settings, captured):
        sup = FakeSupervisor()

        def rec_factory(supervisor, cameras, root, **kwargs):
            captured.update(kwargs)
            captured["root"] = root
            captured["recorder"] = FakeRecorder()
            return captured["recorder"]

        cams = [Camera(name="house-1", host="", family="generic")]
        return headless.HeadlessRuntime(
            cams, settings, log=QUIET,
            supervisor_factory=lambda c: sup,
            recorder_factory=rec_factory, bus=FakeBus()), sup

    def test_floor_reaches_the_recorder_constructor(self):
        captured = {}
        rt, _sup = self._runtime(
            {"recorder_role": "primary", "archive_root": "/arch",
             "recorder_floor_gb": 4096}, captured)
        self.assertEqual(captured["floor"], 4096 * 1024 ** 3)
        self.assertEqual(captured["role"], "primary")
        self.assertEqual(captured["root"], "/arch")
        self.assertIs(rt.recorder, captured["recorder"])

    def test_unstaged_floor_is_the_package_default(self):
        captured = {}
        self._runtime({"recorder_role": "primary",
                       "archive_root": "/arch"}, captured)
        self.assertEqual(captured["floor"], recorder_mod.FLOOR_BYTES)

    def test_role_off_builds_no_recorder(self):
        captured = {}
        rt, _sup = self._runtime({"recorder_role": "off"}, captured)
        self.assertIsNone(rt.recorder)
        self.assertEqual(captured, {})

    def test_start_stop_propagate(self):
        captured = {}
        rt, sup = self._runtime(
            {"recorder_role": "primary", "archive_root": "/arch"},
            captured)
        orig = headless.resolver.resolve_all
        headless.resolver.resolve_all = lambda cams, persist=None: ([], [])
        try:
            rt.start()
        finally:
            headless.resolver.resolve_all = orig
        self.assertTrue(sup.started)
        self.assertTrue(captured["recorder"].started)
        rt.stop()
        self.assertTrue(sup.stopped)
        self.assertTrue(captured["recorder"].stopped)

    def test_want_source_rule(self):
        cam = Camera(name="c", main=CameraSource(kind="rtsp"),
                     sub=CameraSource(kind=""))
        self.assertIs(headless.want_source(cam, "sub"), cam.main)
        self.assertIs(headless.want_source(cam, "main"), cam.main)
        cam2 = Camera(name="c2", main=CameraSource(kind=""),
                      sub=CameraSource(kind="rtsp"))
        self.assertIs(headless.want_source(cam2, "main"), cam2.sub)


if __name__ == "__main__":
    unittest.main()
