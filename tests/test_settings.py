"""Leg 5 tests (2026-11-22): app settings are client-local, the
effective config names its source, a broken settings file falls
back loudly, and the shared login applies to all cameras."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cameracore import settings as appsettings  # noqa: E402
from cameracore.models import Camera, Credentials, apply_credentials  # noqa: E402

QUIET = lambda *a, **k: None  # noqa: E731


class Usage:
    def __init__(self, total, free):
        self.total, self.free = total, free


class TestSettings(unittest.TestCase):
    def test_round_trip_and_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, repaired = appsettings.load_settings(base=td, log=QUIET)
            self.assertEqual(cfg, appsettings.DEFAULTS)
            self.assertFalse(repaired)
            cfg["recorder_role"] = "primary"
            appsettings.save_settings(cfg, base=td)
            back, _ = appsettings.load_settings(base=td, log=QUIET)
            self.assertEqual(back["recorder_role"], "primary")

    def test_broken_file_falls_back_and_is_kept(self):
        with tempfile.TemporaryDirectory() as td:
            with open(appsettings.settings_path(td), "w") as fh:
                fh.write("{not json")
            logs = []
            cfg, repaired = appsettings.load_settings(
                base=td, log=lambda m: logs.append(m))
            self.assertTrue(repaired)
            self.assertEqual(cfg, appsettings.DEFAULTS)
            self.assertTrue(any("fell back" in m for m in logs))
            self.assertTrue(any(f.startswith("settings.json.bad-")
                                for f in os.listdir(td)))

    def test_bad_role_is_clamped_to_off(self):
        with tempfile.TemporaryDirectory() as td:
            with open(appsettings.settings_path(td), "w") as fh:
                json.dump({"recorder_role": "everything"}, fh)
            cfg, _ = appsettings.load_settings(base=td, log=QUIET)
            self.assertEqual(cfg["recorder_role"], "off")

    def test_effective_names_sources(self):
        cfg = dict(appsettings.DEFAULTS)
        rows = dict((label, (value, src)) for label, value, src
                    in appsettings.effective(
                        cfg, usage=lambda p: Usage(4000, 3000)))
        self.assertIn("largest disk", rows["Recordings live at"][1])
        self.assertIn("GB free", rows["Recordings live at"][0])
        cfg["archive_root"] = "/data/cams"
        rows = dict((label, (value, src)) for label, value, src
                    in appsettings.effective(
                        cfg, usage=lambda p: Usage(4000, 3000)))
        self.assertEqual(rows["Recordings live at"][0].split(" ·")[0],
                         "/data/cams")
        self.assertEqual(rows["Recordings live at"][1], "settings file")

    def test_settings_hold_no_passwords(self):
        cfg = dict(appsettings.DEFAULTS)
        self.assertFalse(any("pass" in k for k in cfg))


class TestApplyCredentials(unittest.TestCase):
    def test_shared_login_applies_to_all(self):
        cams = [Camera(name="a"), Camera(name="b")]
        n = apply_credentials(cams, Credentials("admin", "pw"))
        self.assertEqual(n, 2)
        self.assertTrue(all(c.credentials.username == "admin"
                            and c.credentials.password == "pw"
                            for c in cams))
        # A per-camera override afterwards still wins for that camera.
        cams[1].credentials = Credentials("other", "pw2")
        self.assertEqual(cams[1].credentials.username, "other")


if __name__ == "__main__":
    unittest.main()
