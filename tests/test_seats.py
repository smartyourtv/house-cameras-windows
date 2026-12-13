"""Pile 2 — DESIGN-FOR seats (field-study additions, 2026-11-22;
HQ Amendment 2): every seat ships EMPTY and honest — a record
field, a bus shape, a config slot, a capability flag. No dead
buttons, no fake settings."""
import json
import os
import tempfile
import unittest
from unittest import mock

from cameracore import controls, events, hold, onvif, recorder, resolver
from cameracore import settings as appsettings
from cameracore.identity import Evidence
from cameracore.models import Camera


class TestRecordSeats(unittest.TestCase):
    def test_seats_round_trip_and_default_empty(self):
        cam = Camera(name="x")
        # Honest defaults: nothing pretends to be filled.
        self.assertEqual(cam.claim_token, "")
        self.assertEqual(cam.zones, [])
        self.assertEqual(cam.viewers, "household")
        self.assertEqual(cam.recorder, "")
        self.assertEqual(cam.site_id, "home")
        self.assertEqual(cam.setup_class, "")
        cam.claim_token = "TTTT-1"
        cam.zones = [[[0.1, 0.1], [0.5, 0.1], [0.5, 0.5]]]
        back = Camera.from_dict(cam.to_dict())
        self.assertEqual(back.claim_token, "TTTT-1")
        self.assertEqual(back.zones, cam.zones)

    def test_old_record_loads_seats_at_defaults(self):
        back = Camera.from_dict({"name": "old"})
        self.assertEqual(back.viewers, "household")
        self.assertEqual(back.site_id, "home")
        self.assertEqual(back.zones, [])


class TestCapabilitySeats(unittest.TestCase):
    def test_learn_writes_native_events_false_and_talk(self):
        ev = Evidence("192.0.2.5")
        profiles = [{"token": "main", "encoding": "H264", "width": 640,
                     "height": 480, "audio": True}]
        with mock.patch.object(onvif, "get_services",
                               return_value={"media": "m",
                                             "events": "e"}), \
             mock.patch.object(onvif, "get_profiles",
                               return_value=profiles):
            resolver.learn_capabilities(ev, "", "")
        caps = ev.capabilities
        # The flag READS false — written, not absent (D1).
        self.assertIs(caps["native_events"], False)
        self.assertEqual(caps["talk"], "advertised")   # D8
        self.assertEqual(caps["ptz_presets"], [])

    def test_presets_filled_only_when_ptz_proven(self):
        ev = Evidence("192.0.2.5")
        profiles = [{"token": "main", "encoding": "H264", "width": 640,
                     "height": 480, "audio": False}]
        with mock.patch.object(onvif, "get_services",
                               return_value={"media": "m", "ptz": "p"}), \
             mock.patch.object(onvif, "get_profiles",
                               return_value=profiles), \
             mock.patch.object(onvif, "ptz_status", return_value=True), \
             mock.patch.object(onvif, "get_ptz_presets",
                               return_value=["gate", "door"]):
            resolver.learn_capabilities(ev, "", "")
        self.assertEqual(ev.capabilities["ptz"], "proven")
        self.assertEqual(ev.capabilities["ptz_presets"], ["gate", "door"])
        self.assertEqual(ev.capabilities["talk"], "absent")


class TestControlsRenderer(unittest.TestCase):
    def test_no_proof_no_controls(self):
        cam = Camera(name="x")
        self.assertEqual(controls.controls_for(cam), [])
        cam.capabilities = {"ptz": "advertised"}
        self.assertEqual(controls.controls_for(cam), [])

    def test_proven_ptz_renders_moves_and_presets(self):
        cam = Camera(name="x")
        cam.capabilities = {"ptz": "proven", "ptz_presets": ["gate"]}
        out = controls.controls_for(cam)
        cmds = [c["command"] for c in out]
        self.assertIn("ptz.left", cmds)
        self.assertIn("ptz.goto_preset", cmds)
        preset = [c for c in out if c["command"] == "ptz.goto_preset"][0]
        self.assertEqual(preset["args"], {"preset": "gate"})


class TestEventSeats(unittest.TestCase):
    def test_topic_family_filter_and_d5_fields(self):
        bus = events.EventBus()
        native, other = [], []
        bus.subscribe(native.append, topic="camera.native")
        bus.subscribe(other.append)
        bus.emit("h", "motion", topic="camera.native",
                 labels=[{"label": "motion", "confidence": 0.5}],
                 zone="door")
        bus.emit("h", "liveness", source="viewer")
        self.assertEqual(len(native), 1)
        self.assertEqual(len(other), 2)
        self.assertEqual(native[0].labels[0]["label"], "motion")
        self.assertEqual(native[0].zone, "door")
        self.assertEqual(native[0].site_id, "home")

    def test_control_family_is_a_bus_namespace(self):
        bus = events.EventBus()
        got = []
        bus.subscribe(got.append, topic="camera.control")
        bus.emit("h", "control", source="viewer",
                 topic="camera.control", detail="ptz.left")
        self.assertEqual(len(got), 1)


class _Src:
    kind = "rtsp"
    path = "/x"
    port = 554
    via = ""


class TestViewerCheck(unittest.TestCase):
    def test_allowance_checked_in_the_playback_path(self):
        cam = Camera(name="h")
        sup = hold.PullSupervisor([cam], lambda c, m: _Src(),
                                  worker_factory=lambda c, s: mock.Mock())
        self.assertTrue(sup.want("h", "main", viewer="household"))
        self.assertFalse(sup.want("h", "main", viewer="guest"))
        cam.viewers = "household,guest"
        self.assertTrue(sup.want("h", "main", viewer="guest"))


class TestRecorderIndexSeat(unittest.TestCase):
    def test_segment_index_carries_recorder_and_site(self):
        with tempfile.TemporaryDirectory() as td:
            sup = mock.Mock()
            sup.latest.return_value = (b"f", False, 1.0)
            cam = Camera(name="h", site_id="home")
            cam.schedule = "0" * 48 + "1" * 288   # always on today
            rec = recorder.Recorder(sup, [cam], td, role="primary",
                                    recorder_id="bill-pc",
                                    writer_factory=lambda p: _W())
            import datetime
            when = datetime.datetime(2026, 11, 22, 10, 0, 0)
            rec._open["h"] = (_W(), recorder.segment_path(td, "h", when),
                              when)
            os.makedirs(os.path.dirname(rec._open["h"][1]),
                        exist_ok=True)
            rec._close_segment("h")
            idx = os.path.join(td, "h", "2026-11-22", "index.jsonl")
            row = json.loads(open(idx).read().strip())
            self.assertEqual(row["recorder_id"], "bill-pc")
            self.assertEqual(row["site_id"], "home")
            self.assertEqual(row["camera"], "h")
            self.assertGreater(row["start_utc"], 0)


class _W:
    def write(self, frame, is_jpeg):
        pass

    def close(self):
        pass


class TestSettingsSeats(unittest.TestCase):
    def test_recorder_id_and_site_slots(self):
        self.assertTrue(appsettings.recorder_id({}))
        self.assertEqual(appsettings.recorder_id(
            {"recorder_id": "thinkpad"}), "thinkpad")
        rows = dict((r[0], r[1]) for r in appsettings.effective({}))
        self.assertIn("Recorder name in records", rows)
        self.assertEqual(rows["Site"], "home")


if __name__ == "__main__":
    unittest.main()
