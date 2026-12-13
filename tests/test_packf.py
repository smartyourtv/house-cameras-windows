"""Pack F tests (2026-11-22): the ingest ladder's ONVIF rung runs
from the camera record alone — no caller-supplied address — which
is the shape the GUI actually calls (038 F03)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cameracore import ingest  # noqa: E402
from cameracore.models import Camera, Credentials  # noqa: E402

QUIET = lambda *a, **k: None  # noqa: E731


def cam(**kw):
    c = Camera(name="t", host="192.0.2.10", family="generic")
    c.credentials = Credentials("admin", "pw")
    for k, v in kw.items():
        setattr(c, k, v)
    return c


class TestOnvifRung(unittest.TestCase):
    def test_rung_fires_from_recorded_port(self):
        seen = []

        def lookup(xaddr, user, pw):
            seen.append(xaddr)
            if ":8080/" in xaddr:
                return "rtsp://192.0.2.10:554/onvif1"
            return None

        main, _sub, note = ingest.run_ladder(
            cam(onvif_port=8080), stream_probe=lambda url: True,
            snapshot_probe=lambda *a, **k: False,
            onvif_lookup=lookup, log=QUIET)
        self.assertEqual(note, "ONVIF")
        self.assertEqual(main.via, "onvif")
        self.assertTrue(any(":8080/" in x for x in seen))

    def test_rung_tries_common_doors_when_port_unknown(self):
        seen = []

        def lookup(xaddr, user, pw):
            seen.append(xaddr)
            if xaddr.startswith("http://192.0.2.10:80/"):
                return "rtsp://192.0.2.10:554/onvif1"
            return None

        main, _sub, note = ingest.run_ladder(
            cam(), stream_probe=lambda url: True,
            snapshot_probe=lambda *a, **k: False,
            onvif_lookup=lookup, log=QUIET)
        self.assertEqual(note, "ONVIF")
        self.assertEqual(len(seen), 2)   # 8080 missed, 80 hit

    def test_explicit_xaddr_still_wins(self):
        seen = []

        def lookup(xaddr, user, pw):
            seen.append(xaddr)
            return "rtsp://192.0.2.10:554/onvif1"

        _m, _s, note = ingest.run_ladder(
            cam(), onvif_xaddr="http://192.0.2.10:9999/onvif/device_service",
            stream_probe=lambda url: True,
            snapshot_probe=lambda *a, **k: False,
            onvif_lookup=lookup, log=QUIET)
        self.assertEqual(note, "ONVIF")
        self.assertEqual(seen, ["http://192.0.2.10:9999/onvif/device_service"])


if __name__ == "__main__":
    unittest.main()
