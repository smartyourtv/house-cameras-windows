"""Future-proofing amendment (2026-11-22): capability over
assumption, behavior as data, the event bus's empty seat."""
import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

from cameracore import events, identity, onvif, resolver
from cameracore.models import Camera


class TestRecordShape(unittest.TestCase):
    def test_new_fields_round_trip(self):
        cam = Camera(name="x", keepalive="rtcp", event_source="frame")
        cam.capabilities = {"ptz": "advertised", "events": "absent",
                            "profiles": [{"token": "t", "encoding": "H264",
                                          "width": 1920, "height": 1080}]}
        back = Camera.from_dict(cam.to_dict())
        self.assertEqual(back.keepalive, "rtcp")
        self.assertEqual(back.event_source, "frame")
        self.assertEqual(back.capabilities["ptz"], "advertised")
        self.assertEqual(back.capabilities["profiles"][0]["width"], 1920)

    def test_old_record_loads_with_defaults(self):
        back = Camera.from_dict({"name": "old"})
        self.assertEqual(back.capabilities, {})
        self.assertEqual(back.keepalive, "")
        self.assertEqual(back.event_source, "")


SERVICES_XML = """<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
 xmlns:tds="http://www.onvif.org/ver10/device/wsdl"
 xmlns:tt="http://www.onvif.org/ver10/schema"><s:Body>
 <tds:GetServicesResponse>
  <tds:Service><tds:Namespace>http://www.onvif.org/ver10/media/wsdl</tds:Namespace>
   <tds:XAddr>http://cam/onvif/media</tds:XAddr></tds:Service>
  <tds:Service><tds:Namespace>http://www.onvif.org/ver20/ptz/wsdl</tds:Namespace>
   <tds:XAddr>http://cam/onvif/ptz</tds:XAddr></tds:Service>
  <tds:Service><tds:Namespace>http://www.onvif.org/ver10/events/wsdl</tds:Namespace>
   <tds:XAddr>http://cam/onvif/events</tds:XAddr></tds:Service>
 </tds:GetServicesResponse></s:Body></s:Envelope>"""

STATUS_XML = """<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
 xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl"><s:Body>
 <tptz:GetStatusResponse><tptz:PTZStatus/></tptz:GetStatusResponse>
 </s:Body></s:Envelope>"""


class TestOnvifCapabilities(unittest.TestCase):
    def test_get_services_short_names(self):
        with mock.patch.object(onvif, "_soap",
                               return_value=ET.fromstring(SERVICES_XML)):
            services = onvif.get_services("http://cam/onvif/device_service")
        self.assertEqual(sorted(services), ["events", "media", "ptz"])
        self.assertEqual(services["ptz"], "http://cam/onvif/ptz")

    def test_ptz_status_proves_only_on_a_real_answer(self):
        with mock.patch.object(onvif, "_soap",
                               return_value=ET.fromstring(STATUS_XML)):
            self.assertTrue(onvif.ptz_status("http://cam/onvif/ptz", "t"))
        with mock.patch.object(onvif, "_soap",
                               side_effect=OSError("refused")):
            self.assertFalse(onvif.ptz_status("http://cam/onvif/ptz", "t"))
        self.assertFalse(onvif.ptz_status("", "t"))

    def test_learn_capabilities_keeps_advertised_apart_from_proven(self):
        ev = identity.Evidence("192.0.2.5")
        profiles = [{"token": "main", "encoding": "H264",
                     "width": 1920, "height": 1080}]
        with mock.patch.object(onvif, "get_services",
                               return_value={"media": "m", "ptz": "p",
                                             "events": "e"}), \
             mock.patch.object(onvif, "get_profiles",
                               return_value=profiles), \
             mock.patch.object(onvif, "ptz_status", return_value=False):
            resolver.learn_capabilities(ev, "", "")
        # Listed but unfitted (today's fleet): advertised, NOT proven.
        self.assertEqual(ev.capabilities["ptz"], "advertised")
        self.assertEqual(ev.capabilities["events"], "advertised")
        self.assertEqual(ev.profiles, profiles)
        with mock.patch.object(onvif, "get_services",
                               return_value={"media": "m", "ptz": "p"}), \
             mock.patch.object(onvif, "get_profiles",
                               return_value=profiles), \
             mock.patch.object(onvif, "ptz_status", return_value=True):
            resolver.learn_capabilities(ev, "", "")
        self.assertEqual(ev.capabilities["ptz"], "proven")
        self.assertEqual(ev.capabilities["events"], "absent")


class TestEventBus(unittest.TestCase):
    def test_emit_subscribe_recent_and_source_clamp(self):
        bus = events.EventBus()
        seen = []
        bus.subscribe(seen.append)
        ev = bus.emit("house-1", "motion", source="onvif",
                      detail="person at the door")
        self.assertEqual(seen, [ev])
        # "onvif" is the older spelling; the study's word is
        # "native" and the bus normalizes to it (D1 seat).
        self.assertEqual(ev.source, "native")
        self.assertIn("via native", ev.line())
        bus.emit("house-1", "liveness", source="viewer",
                 detail="LIVE → DOWN")
        bus.emit("house-2", "motion", source="bogus")
        self.assertEqual(bus.recent(1)[0].source, "frame")  # clamped
        self.assertEqual(len(bus.recent(camera="house-1")), 2)

    def test_jsonl_tail_written(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "events.jsonl")
            bus = events.EventBus(path=path)
            bus.emit("house-3", "liveness", source="viewer")
            rows = open(path).read().strip().splitlines()
            self.assertEqual(json.loads(rows[0])["camera"], "house-3")

    def test_broken_subscriber_never_breaks_the_bus(self):
        bus = events.EventBus()
        bus.subscribe(lambda e: 1 / 0)
        bus.emit("house-1", "motion")   # must not raise
        self.assertEqual(len(bus.recent()), 1)


if __name__ == "__main__":
    unittest.main()
