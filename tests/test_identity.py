"""Leg 1 identity tests (2026-11-22). All identities here are
fictional; the fleet's real records never live in this repo."""
import os
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cameracore import identity, onvif, resolver  # noqa: E402
from cameracore.identity import Evidence  # noqa: E402
from cameracore.models import Camera  # noqa: E402

QUIET = lambda *a, **k: None  # noqa: E731

MAC_A = "00:11:22:AA:BB:CC"
MAC_B = "00:11:22:DD:EE:FF"


def cam(name, mac, serial="", uid="", host=""):
    c = Camera(name=name, host=host, family="hip2p", mac=mac)
    c.onvif_serial = serial
    c.hip2p_uid = uid
    return c


class TestMacShapes(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(identity.normalize_mac("001122aabbcc"), MAC_A)
        self.assertEqual(identity.normalize_mac("00-11-22-aa-bb-cc"), MAC_A)
        self.assertEqual(identity.normalize_mac("nope"), "")

    def test_tail_and_faces(self):
        self.assertEqual(identity.mac_tail(MAC_A), "AA:BB:CC")
        # No learned extender faces: the raw face only.
        self.assertEqual(identity.faces_for(MAC_A), {MAC_A})
        # With a house's learned extender faces passed in (data a
        # caller learned at its own house — the core ships none):
        faces = identity.faces_for(MAC_A, ("1A:D6:C7", "C2:25:E9"))
        self.assertIn(MAC_A, faces)
        self.assertIn("1A:D6:C7:AA:BB:CC", faces)
        self.assertIn("C2:25:E9:AA:BB:CC", faces)

    def test_tail_matches_translated_only(self):
        self.assertTrue(identity.tail_matches("c2:25:e9:aa:bb:cc", MAC_A))
        self.assertTrue(identity.tail_matches("1a:d6:c7:aa:bb:cc", MAC_A))
        self.assertFalse(identity.tail_matches("c2:25:e9:aa:bb:cd", MAC_A))
        self.assertFalse(identity.tail_matches("", MAC_A))


class TestAnchors(unittest.TestCase):
    def test_grade_order(self):
        c = cam("a", MAC_A, serial="001122AABBCC", uid="TTTT-1-AAAAA")
        grade, anchor = identity.anchor_grade(
            c, Evidence("h", mac=MAC_A))
        self.assertEqual((grade, anchor), (identity.GRADE_MAC, "mac"))
        grade, anchor = identity.anchor_grade(
            c, Evidence("h", mac="1A:D6:C7:AA:BB:CC"))
        self.assertEqual((grade, anchor), (identity.GRADE_TAIL, "mac-tail"))
        grade, anchor = identity.anchor_grade(
            c, Evidence("h", onvif_serial="001122aabbcc"))
        self.assertEqual((grade, anchor),
                         (identity.GRADE_SERIAL, "onvif-serial"))
        grade, anchor = identity.anchor_grade(
            c, Evidence("h", hip2p_uid="tttt-1-aaaaa"))
        self.assertEqual((grade, anchor), (identity.GRADE_UID, "hip2p-uid"))
        grade, anchor = identity.anchor_grade(c, Evidence("h"))
        self.assertEqual((grade, anchor), (identity.GRADE_NONE, ""))

    def test_wrong_serial_never_anchors(self):
        c = cam("a", MAC_A, serial="001122AABBCC")
        grade, _ = identity.anchor_grade(
            c, Evidence("h", onvif_serial="001122DDEEFF"))
        self.assertEqual(grade, identity.GRADE_NONE)


class TestGenericGuard(unittest.TestCase):
    def test_sibling_banner_scores_zero(self):
        # 036 H2 regression: two same-family cameras share every
        # banner token; after generic stripping a sibling's banner
        # scores nothing and can never be adopted.
        fleet = [cam("a", MAC_A), cam("b", MAC_B)]
        generic = identity.generic_tokens(fleet)
        ev = Evidence("h", family="hip2p",
                      tokens={"hip2p", "hichip", "camhi"})
        self.assertEqual(identity.fingerprint_score(fleet[0], ev, generic), 0)
        self.assertEqual(identity.fingerprint_score(fleet[1], ev, generic), 0)


class TestResolve(unittest.TestCase):
    def test_tail_plus_frame_proves_and_repoints(self):
        fleet = [cam("a", MAC_A, host="10.0.0.9"), cam("b", MAC_B)]
        ev = Evidence("10.0.0.42", mac="C2:25:E9:AA:BB:CC", frame_ok=True)
        resolutions, unclaimed = identity.resolve(fleet, [ev], log=QUIET)
        res = resolutions[0]
        self.assertEqual(res.outcome, "proven")
        self.assertEqual(res.anchor, "mac-tail")
        self.assertTrue(identity.repoint(fleet[0], res, log=QUIET))
        self.assertEqual(fleet[0].host, "10.0.0.42")
        self.assertEqual(resolutions[1].outcome, "not-proven")

    def test_frame_alone_never_proves(self):
        # 038 F08 regression, in the fleet's real shape (two siblings
        # sharing one family): a decodable stream at a reused address,
        # with no identity anchor, adopts nothing — and because the
        # banner tokens are fleet-generic, it does not even score.
        fleet = [cam("a", MAC_A), cam("b", MAC_B)]
        ev = Evidence("10.0.0.42", family="hip2p", frame_ok=True,
                      tokens={"hip2p", "hichip", "camhi"})
        resolutions, unclaimed = identity.resolve(fleet, [ev], log=QUIET)
        self.assertEqual(resolutions[0].outcome, "not-proven")
        self.assertEqual(resolutions[1].outcome, "not-proven")
        self.assertEqual(fleet[0].host, "")
        self.assertEqual(unclaimed, [ev])

    def test_frame_alone_single_camera_scores_but_never_adopts(self):
        # A one-camera fleet has no generic set to strip with, so the
        # sibling banner scores — ranking only. The detail names the
        # candidate; the record is not repointed.
        fleet = [cam("a", MAC_A)]
        ev = Evidence("10.0.0.42", family="hip2p", frame_ok=True,
                      tokens={"hip2p", "hichip", "camhi"})
        resolutions, unclaimed = identity.resolve(fleet, [ev], log=QUIET)
        self.assertEqual(resolutions[0].outcome, "not-proven")
        self.assertIn("fingerprint only", resolutions[0].detail)
        self.assertEqual(fleet[0].host, "")
        self.assertEqual(unclaimed, [])

    def test_filed_address_answering_as_another_camera_names_it(self):
        # Proof stage Step 1, case (a), as run live at the seat:
        # camera a's record is (wrongly) filed at the address where
        # camera b actually lives. a is refused — not adopted — b
        # proves at its own address, and a's outcome detail NAMES
        # the conflict instead of the generic no-proof line.
        fleet = [cam("a", MAC_A, host="10.0.0.42"),
                 cam("b", MAC_B, host="10.0.0.42")]
        ev = Evidence("10.0.0.42", mac=MAC_B, frame_ok=True)
        resolutions, unclaimed = identity.resolve(fleet, [ev], log=QUIET)
        self.assertEqual(resolutions[1].outcome, "proven")
        self.assertEqual(resolutions[0].outcome, "not-proven")
        self.assertIn("answers as b", resolutions[0].detail)
        self.assertIn("not adopted", resolutions[0].detail)

    def test_filed_address_answering_as_stranger_names_what_answered(self):
        # The harness construction of the same case: the victim's
        # record is alone in the fleet, so no fleet-mate exists to
        # name — the detail names the identity that DID answer.
        fleet = [cam("a", MAC_A, host="10.0.0.42")]
        ev = Evidence("10.0.0.42", mac=MAC_B,
                      onvif_serial="001122334455", frame_ok=True)
        resolutions, unclaimed = identity.resolve(fleet, [ev], log=QUIET)
        self.assertEqual(resolutions[0].outcome, "not-proven")
        self.assertIn("different identity", resolutions[0].detail)
        self.assertIn("001122334455", resolutions[0].detail)
        self.assertIn("not adopted", resolutions[0].detail)

    def test_anchor_without_frame_is_not_proven(self):
        fleet = [cam("a", MAC_A)]
        ev = Evidence("10.0.0.42", mac=MAC_A, frame_ok=False)
        resolutions, unclaimed = identity.resolve(fleet, [ev], log=QUIET)
        self.assertEqual(resolutions[0].outcome, "not-proven")
        self.assertIn("no frame", resolutions[0].detail)
        self.assertEqual(unclaimed, [])  # anchored: known, just unproven

    def test_serial_anchor_proves(self):
        fleet = [cam("a", MAC_A, serial="001122AABBCC")]
        ev = Evidence("10.0.0.42", onvif_serial="001122AABBCC",
                      frame_ok=True)
        resolutions, _ = identity.resolve(fleet, [ev], log=QUIET)
        self.assertEqual(resolutions[0].outcome, "proven")
        self.assertEqual(resolutions[0].anchor, "onvif-serial")

    def test_two_cameras_one_host_is_ambiguous(self):
        fleet = [cam("a", MAC_A, serial="001122AABBCC"),
                 cam("b", MAC_B, serial="001122AABBCC")]
        ev = Evidence("10.0.0.42", onvif_serial="001122AABBCC",
                      frame_ok=True)
        resolutions, _ = identity.resolve(fleet, [ev], log=QUIET)
        self.assertEqual(resolutions[0].outcome, "ambiguous")
        self.assertEqual(resolutions[1].outcome, "ambiguous")

    def test_one_camera_two_hosts_is_ambiguous(self):
        fleet = [cam("a", MAC_A)]
        evs = [Evidence("10.0.0.42", mac=MAC_A, frame_ok=True),
               Evidence("10.0.0.43", mac="1A:D6:C7:AA:BB:CC",
                        frame_ok=True)]
        resolutions, _ = identity.resolve(fleet, evs, log=QUIET)
        self.assertEqual(resolutions[0].outcome, "ambiguous")
        self.assertFalse(identity.repoint(fleet[0], resolutions[0],
                                          log=QUIET))

    def test_unknown_device_found_not_claimed(self):
        fleet = [cam("a", MAC_A)]
        ev = Evidence("10.0.0.99", family="reolink", frame_ok=True)
        resolutions, unclaimed = identity.resolve(fleet, [ev], log=QUIET)
        self.assertEqual(unclaimed, [ev])
        self.assertEqual(resolutions[0].outcome, "not-proven")


class TestModelRoundTrip(unittest.TestCase):
    def test_identity_fields_round_trip(self):
        c = cam("a", MAC_A, serial="001122AABBCC", uid="TTTT-1-AAAAA")
        c.profile_main = "profile1"
        back = Camera.from_dict(c.to_dict())
        self.assertEqual(back.mac, MAC_A)
        self.assertEqual(back.onvif_serial, "001122AABBCC")
        self.assertEqual(back.hip2p_uid, "TTTT-1-AAAAA")
        self.assertEqual(back.profile_main, "profile1")

    def test_old_config_loads_with_empty_identity(self):
        back = Camera.from_dict({"name": "a", "host": "10.0.0.1"})
        self.assertEqual(back.mac, "")
        self.assertEqual(back.hip2p_uid, "")


class TestOnvifReads(unittest.TestCase):
    def test_device_information_parses_serial(self):
        canned = ET.fromstring(
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"'
            ' xmlns:tds="http://www.onvif.org/ver10/device/wsdl"><s:Body>'
            "<tds:GetDeviceInformationResponse>"
            "<tds:Manufacturer>IPCAM</tds:Manufacturer>"
            "<tds:Model>C9F0</tds:Model>"
            "<tds:FirmwareVersion>V1</tds:FirmwareVersion>"
            "<tds:SerialNumber>001122AABBCC</tds:SerialNumber>"
            "<tds:HardwareId>HW1</tds:HardwareId>"
            "</tds:GetDeviceInformationResponse></s:Body></s:Envelope>")
        original = onvif._soap
        onvif._soap = lambda *a, **k: canned
        try:
            info = onvif.get_device_information("http://h:8080/x")
        finally:
            onvif._soap = original
        self.assertEqual(info["serial"], "001122AABBCC")
        self.assertEqual(info["manufacturer"], "IPCAM")

    def test_main_sub_tokens_by_picture_size(self):
        profiles = [{"token": "small", "width": 640, "height": 360,
                     "encoding": "H264"},
                    {"token": "big", "width": 1920, "height": 1080,
                     "encoding": "H264"}]
        self.assertEqual(onvif.main_sub_tokens(profiles), ("big", "small"))
        self.assertEqual(onvif.main_sub_tokens([]), ("", ""))


class TestResolverDriver(unittest.TestCase):
    def test_poisoned_copy_heals_by_tail_and_frame(self):
        # The §1.4 poisoned-copy shape, at unit scale: the camera is
        # filed at a dead address; discovery finds it elsewhere wearing
        # a translated face; tail + frame repoints the record.
        fleet = [cam("a", MAC_A, host="10.0.0.231")]
        candidates = [{"host": "10.0.0.87", "mac": "1A:D6:C7:AA:BB:CC",
                       "family": "hip2p", "detail": ""}]
        saved = []
        resolutions, unclaimed = resolver.resolve_all(
            fleet, candidates=candidates,
            frame_probe=lambda c, h, log=QUIET: h == "10.0.0.87",
            persist=lambda cams: saved.append(True), log=QUIET)
        self.assertEqual(resolutions[0].outcome, "proven")
        self.assertEqual(fleet[0].host, "10.0.0.87")
        self.assertEqual(saved, [True])

    def test_no_frame_no_repoint_no_persist(self):
        fleet = [cam("a", MAC_A, host="10.0.0.231")]
        candidates = [{"host": "10.0.0.87", "mac": "1A:D6:C7:AA:BB:CC",
                       "family": "hip2p", "detail": ""}]
        saved = []
        resolutions, _ = resolver.resolve_all(
            fleet, candidates=candidates,
            frame_probe=lambda c, h, log=QUIET: False,
            persist=lambda cams: saved.append(True), log=QUIET)
        self.assertEqual(resolutions[0].outcome, "not-proven")
        self.assertEqual(fleet[0].host, "10.0.0.231")
        self.assertEqual(saved, [])


if __name__ == "__main__":
    unittest.main()
