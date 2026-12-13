"""Headless self-test + diagnostics data.

Runs without any live camera: it exercises config load/repair,
password protection, the ladder (with fake probes), the decode engine
against a synthetic file, snapshot parsing, the updater math, and
crash-report writing. Exit-code friendly: returns (ok, lines).
"""
import os
import sys
import tempfile
import time

from . import APP_NAME, APP_VERSION


def run_self_test():
    lines = []
    failures = []

    def check(name, cond):
        lines.append("%s  %s" % ("PASS" if cond else "FAIL", name))
        if not cond:
            failures.append(name)

    lines.append("%s %s — self-test" % (APP_NAME, APP_VERSION))

    # redaction
    from .util import build_url, redact
    check("log redaction strips credentials",
          "secret" not in redact("rtsp://admin:secret@192.168.1.50/11"))
    check("URL builder keeps path + port",
          build_url("rtsp", "h", 554, "11").endswith("h:554/11"))

    # store: round trip + repair
    from .models import Camera, Credentials
    from .store import load_cameras, protect_password, save_cameras, unprotect_password
    check("password protection round-trips",
          unprotect_password(protect_password("pw-123")) == "pw-123")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "cameras.json")
        cam = Camera(name="t", host="127.0.0.1", family="hip2p")
        cam.credentials = Credentials("admin", "pw-123")
        save_cameras([cam], path=path)
        with open(path, encoding="utf-8") as fh:
            raw = fh.read()
        check("password not stored in plain text", "pw-123" not in raw)
        # Pack D F10: assert the protection MECHANISM, not merely
        # the absence of the literal — the stored value must carry
        # the platform's protection prefix (DPAPI on Windows).
        from .store import _DPAPI_PREFIX, _PLAIN_PREFIX
        expect = _DPAPI_PREFIX if sys.platform == "win32" else _PLAIN_PREFIX
        check("credentials stored via the platform protection "
              "mechanism (%s)" % expect.rstrip(":"),
              raw.count(expect) >= 2)   # user name + password (F14)
        loaded, repaired = load_cameras(path=path)
        check("config round-trips", loaded and loaded[0].credentials.password == "pw-123"
              and not repaired)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{ not json")
        loaded, repaired = load_cameras(path=path)
        check("corrupt config repaired + verified", repaired and isinstance(loaded, list))

    # templates & paths
    from .paths import GENERIC_RTSP_PATHS
    from .templates import identify_family, template_for
    check("HiP2P template is /11 main, /12 sub",
          template_for("hip2p")["main"].path == "/11"
          and template_for("hip2p")["sub"].path == "/12")
    check("Reolink template present",
          "h264Preview" in template_for("reolink")["main"].path)
    check("generic path library non-empty", len(GENERIC_RTSP_PATHS) >= 10)
    check("family identification", identify_family("Server: ReolinkSrv") == "reolink")

    # identity (Leg 1): tail matching, the generic-token guard, and
    # the rule that a frame alone never proves a camera
    from . import identity as _identity
    from .identity import Evidence as _Evidence
    check("identity: translated face matches by tail",
          _identity.tail_matches("c2:25:e9:aa:bb:cc", "00:11:22:AA:BB:CC")
          and not _identity.tail_matches("c2:25:e9:aa:bb:cd",
                                         "00:11:22:AA:BB:CC"))
    _fleet = [Camera(name="s1", family="hip2p", mac="00:11:22:AA:BB:CC"),
              Camera(name="s2", family="hip2p", mac="00:11:22:DD:EE:FF")]
    _ev = _Evidence("10.0.0.42", family="hip2p", frame_ok=True,
                    tokens={"hip2p", "hichip", "camhi"})
    _res, _unc = _identity.resolve(_fleet, [_ev], log=lambda *a: None)
    check("identity: a sibling's banner + frame never adopts",
          _res[0].outcome == "not-proven" and _unc == [_ev])
    _ev2 = _Evidence("10.0.0.43", mac="1A:D6:C7:AA:BB:CC", frame_ok=True)
    _res, _unc = _identity.resolve(_fleet, [_ev2], log=lambda *a: None)
    check("identity: tail + pulled frame proves",
          _res[0].outcome == "proven" and _res[0].anchor == "mac-tail")

    # ONVIF parsing
    from .onvif import parse_probe_matches, split_rtsp_url
    sample = ('<Envelope xmlns="http://www.w3.org/2003/05/soap-envelope">'
              '<Body><ProbeMatches xmlns="http://schemas.xmlsoap.org/ws/2005/04/discovery">'
              '<ProbeMatch><XAddrs>http://192.168.1.99/onvif/device_service</XAddrs>'
              '<Scopes>onvif://www.onvif.org/name/TestCam</Scopes></ProbeMatch>'
              '</ProbeMatches></Body></Envelope>')
    found = parse_probe_matches(sample)
    check("ONVIF discovery response parses",
          found and found[0]["xaddr"].startswith("http://192.168.1.99"))
    check("RTSP URL split drops credentials",
          split_rtsp_url("rtsp://u:p@h:8554/a/b") == ("h", 8554, "/a/b"))

    # ingest ladder with fake probes
    from .ingest import run_ladder
    cam = Camera(name="fake", host="10.0.0.9", family="hip2p")
    cam.credentials = Credentials("admin", "pw")
    main, _sub, note = run_ladder(
        cam, stream_probe=lambda url: url.endswith("/11"),
        snapshot_probe=lambda *a: False, onvif_lookup=lambda *a: None)
    check("ladder: template layer wins when it verifies",
          main.path == "/11" and main.via == "template")
    main, _sub, note = run_ladder(
        cam, stream_probe=lambda url: False,
        snapshot_probe=lambda *a: True, onvif_lookup=lambda *a: None)
    check("ladder: snapshot is the last resort", main.kind == "snapshot")
    main, _sub, note = run_ladder(
        cam, stream_probe=lambda url: False,
        snapshot_probe=lambda *a: False, onvif_lookup=lambda *a: None)
    check("ladder: honest failure when nothing answers",
          main.kind == "" and "cloud" in note)

    # decode engine against synthetic media
    try:
        import cv2
        import numpy as np
        with tempfile.TemporaryDirectory() as tmp:
            video = os.path.join(tmp, "synthetic.mp4")
            writer = cv2.VideoWriter(video, cv2.VideoWriter_fourcc(*"mp4v"),
                                     5, (320, 240))
            for i in range(10):
                writer.write(np.full((240, 320, 3), i * 20, dtype="uint8"))
            writer.release()
            from .engine import probe_stream
            check("decode engine reads H.264-class media", probe_stream(video))
    except ImportError:
        lines.append("SKIP  decode engine (opencv not installed here)")

    # JPEG snapshot probe against a local file is covered in unit tests;
    # here: updater math + reports
    from . import updater
    check("version compare",
          updater.is_newer_version("1.0.1", "1.0.0")
          and not updater.is_newer_version("1.0.0", "1.0.0"))
    check("update notice once per version",
          updater.update_notice_wanted({}, "9.9.9")
          and not updater.update_notice_wanted({"dismissed": "9.9.9"}, "9.9.9"))
    from . import reports
    with tempfile.TemporaryDirectory() as tmp:
        try:
            raise ValueError("self-test boom")
        except ValueError:
            etype, evalue, etb = sys.exc_info()
        path = reports.write_crash_report(etype, evalue, etb, dirs=[tmp],
                                          log_tail=["line"])
        text = reports.read_crash_report(path) if path else ""
        check("crash report written + listed + deleted",
              "ValueError: self-test boom" in text
              and any(r["path"] == path for r in reports.list_crash_reports(dirs=[tmp]))
              and reports.delete_crash_report(path))

    lines.append("SELF-TEST %s (%d failure(s))"
                 % ("OK" if not failures else "FAILED", len(failures)))
    return not failures, lines


def diagnostics_lines(cameras=(), workers=None, identity_state=None):
    """Plain-language status for the Diagnostics view."""
    import platform
    out = ["%s %s" % (APP_NAME, APP_VERSION),
           "Computer: %s %s" % (platform.system(), platform.release()),
           "Python: %s" % sys.version.split()[0]]
    try:
        import cv2
        out.append("Video engine: OpenCV %s (H.264 / HEVC / MJPEG)" % cv2.__version__)
    except ImportError:
        out.append("Video engine: NOT AVAILABLE — reinstall the app")
    workers = workers or {}
    identity_state = identity_state or {}
    now = time.time()
    for cam in cameras:
        w = workers.get(cam.name)
        if not cam.enabled:
            out.append("%s: turned off" % cam.name)
        elif w is None:
            out.append("%s (%s): not started" % (cam.name, cam.host or "no address"))
        else:
            state, age = w.status()
            age_txt = ("last picture %ds ago" % int(age)) if age is not None else "no picture yet"
            out.append("%s (%s): %s — %s" % (cam.name, cam.host, state, age_txt))
        # Identity (Leg 1): the anchor this record is keyed by, and
        # what the latest resolver pass concluded — in plain words.
        from .identity import mac_tail
        anchors = []
        if cam.mac:
            anchors.append("MAC tail %s" % mac_tail(cam.mac))
        if cam.onvif_serial:
            anchors.append("serial %s" % cam.onvif_serial)
        if cam.hip2p_uid:
            anchors.append("UID on file")
        out.append("  identity: %s" % (
            " · ".join(anchors) if anchors else "none recorded yet"))
        res = identity_state.get(cam.name)
        if res is not None:
            if res.outcome == "proven":
                out.append("  last identity check: proven at %s by %s"
                           % (res.host, res.anchor))
            elif res.outcome == "ambiguous":
                out.append("  last identity check: two possible matches "
                           "— needs a look; nothing was repointed")
            else:
                out.append("  last identity check: not proven — %s"
                           % (res.detail or "no proof found"))
        # Capabilities (future-proofing amendment): what the camera
        # itself reported it can do — advertised vs proven kept in
        # the camera's own words, never assumed from its family.
        caps = getattr(cam, "capabilities", None) or {}
        if caps:
            profs = caps.get("profiles") or []
            codec = ""
            if profs:
                main_p = max(profs, key=lambda p: (p.get("width", 0)
                                                   * p.get("height", 0)))
                codec = "%s %sx%s" % (main_p.get("encoding", "?"),
                                      main_p.get("width", 0),
                                      main_p.get("height", 0))
            out.append("  can do (asked, not assumed): ptz %s · "
                       "events %s%s%s" % (
                           caps.get("ptz", "absent"),
                           caps.get("events", "absent"),
                           (" · main picture " + codec) if codec else "",
                           (" · keep-alive " + cam.keepalive)
                           if getattr(cam, "keepalive", "") else ""))
        elif cam.enabled:
            out.append("  can do: not asked yet — the next identity "
                       "check asks the camera itself")
    return out
