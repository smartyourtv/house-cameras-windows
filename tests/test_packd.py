"""Pack D tests (2026-11-22): protection fails loud, unlock
failures are flagged by name, legacy values migrate, seeds are
password-free by enforcement, and redaction covers bare shapes.
No credential value appears in this file beyond test fixtures."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cameracore import store  # noqa: E402
from cameracore.models import Camera, Credentials  # noqa: E402
from cameracore.util import redact  # noqa: E402

QUIET = lambda *a, **k: None  # noqa: E731


class TestPackD(unittest.TestCase):
    def test_unprotect_of_corrupt_dpapi_value_is_none_not_empty(self):
        self.assertIsNone(store.unprotect_password("dpapi:!!!not-base64!!!"))
        self.assertEqual(store.unprotect_password(""), "")

    def test_legacy_plaintext_value_migrates(self):
        # A pre-protection stored value is read once (not dropped)
        # and protected on the next save.
        self.assertEqual(store.unprotect_password("legacy-pw"), "legacy-pw")
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "cameras.json")
            payload = {"version": 1, "cameras": [{
                "name": "old", "host": "h", "family": "hip2p",
                "credentials": {"username": "admin",
                                "password": "legacy-pw"}}]}
            with open(path, "w") as fh:
                json.dump(payload, fh)
            cams, _ = store.load_cameras(path=path)
            self.assertEqual(cams[0].credentials.password, "legacy-pw")
            store.save_cameras(cams, path=path)
            with open(path) as fh:
                raw = fh.read()
            self.assertNotIn("legacy-pw", raw)
            self.assertNotIn('"admin"', raw)   # username protected too

    def test_unlock_failure_is_flagged_by_name(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "cameras.json")
            payload = {"version": 1, "cameras": [{
                "name": "locked-cam", "host": "h", "family": "hip2p",
                "credentials": {"username": "admin",
                                "password": "dpapi:!!!bad!!!"}}]}
            with open(path, "w") as fh:
                json.dump(payload, fh)
            cams, _ = store.load_cameras(path=path)
            self.assertEqual(cams[0].credentials.password, "")
            self.assertIn("locked-cam", store.LAST_UNLOCK_FAILURES)

    def test_seed_with_password_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            seed = {"cameras": [{
                "name": "s", "host": "h", "family": "hip2p",
                "credentials": {"username": "a", "password": "x"}}]}
            with open(store.seed_path(td), "w") as fh:
                json.dump(seed, fh)
            self.assertEqual(store.default_cameras(base=td), [])
            seed["cameras"][0]["credentials"]["password"] = ""
            with open(store.seed_path(td), "w") as fh:
                json.dump(seed, fh)
            self.assertEqual(len(store.default_cameras(base=td)), 1)

    def test_redact_covers_bare_shapes(self):
        self.assertNotIn("hunter2", redact("login failed password=hunter2 ok"))
        self.assertNotIn("hunter2", redact("Error: password: hunter2"))
        self.assertNotIn("hunter2",
                         redact("rtsp://admin:hunter2@192.168.1.5/11"))
        self.assertIn("no secrets here", redact("no secrets here"))


if __name__ == "__main__":
    unittest.main()
