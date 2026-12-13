"""Resolver driver — Leg 1: one full identity pass over the fleet.

Ties discovery, ONVIF interrogation, frame probing, and the identity
rules together (§1.4): for every camera, prove where it lives right
now — at its filed address or wherever it moved — and repoint the
cached address only on an identity anchor plus a pulled frame.

When it runs (the app calls it): at startup, and whenever a tile
loses its camera. A camera that cannot be proven keeps its last
proven address and is reported "not-proven" — never "dead."

Interrogation note: the ONVIF serial read uses the fleet's shared
login (the first configured camera's credentials), falling back to
no-auth. A failed read only loses one anchor grade for that pass —
it can never invent one — so a per-camera login still fails closed.
"""
import copy

from . import discovery, engine, identity, onvif
from .templates import template_for
from .util import LOG, build_url

ONVIF_DEVICE_PATH = "/onvif/device_service"


def device_xaddr(host, port=8080):
    return "http://%s:%d%s" % (host, port or 8080, ONVIF_DEVICE_PATH)


def interrogate(ev, cameras, log=LOG):
    """Read the ONVIF device information at the evidence's address
    and fill in the serial anchor (and the family, when the maker
    string names one). Returns the info dict or None."""
    username = password = ""
    for cam in cameras:
        if cam.credentials.username:
            username = cam.credentials.username
            password = cam.credentials.password
            break
    info = onvif.get_device_information(device_xaddr(ev.host),
                                        username, password)
    if info is None and username:
        info = onvif.get_device_information(device_xaddr(ev.host))
        username = password = ""
    if info:
        if info.get("serial"):
            ev.onvif_serial = info["serial"]
        log("Resolver: %s answers ONVIF — %s %s, serial %s" % (
            ev.host, info.get("manufacturer", ""), info.get("model", ""),
            info.get("serial", "") or "(none)"))
        learn_capabilities(ev, username, password, log=log)
    return info


def learn_capabilities(ev, username, password, log=LOG):
    """Ask the device what it can do and remember it as DATA
    (future-proofing amendment, rules 1–2): the services it lists,
    its stream profiles with codecs and sizes, and — kept strictly
    separate — what it PROVED: a listed PTZ service is only
    "advertised" until a read-only GetStatus answers (today's fleet
    advertises PTZ it does not have fitted). Nothing here enables a
    feature; it fills the record the features will gate on."""
    import time as _time
    xaddr = device_xaddr(ev.host)
    services = onvif.get_services(xaddr, username, password)
    profiles = onvif.get_profiles(xaddr, username, password)
    ev.profiles = profiles
    if not services and not profiles:
        return
    caps = {
        "onvif_services": sorted(services),
        "profiles": profiles,
        "ptz": "absent",
        "events": "advertised" if "events" in services else "absent",
        # D1 seat: native events are PROVEN only by a working
        # pull-point subscription — a separate proof for the day a
        # camera claims them. On today's fleet the honest value is
        # False (Part 3: no pull-point on any of the six), written
        # explicitly so the seat is visible in every record.
        "native_events": False,
        # D8 seat: two-way talk starts from a camera whose profiles
        # carry an audio channel at all.
        "talk": "advertised" if any(p.get("audio") for p in profiles)
                else "absent",
        "ptz_presets": [],
        "learned_at": int(_time.time()),
    }
    if "ptz" in services:
        main_token, _sub = onvif.main_sub_tokens(profiles)
        caps["ptz"] = "proven" if onvif.ptz_status(
            services["ptz"], main_token, username, password) \
            else "advertised"
        if caps["ptz"] == "proven":
            caps["ptz_presets"] = onvif.get_ptz_presets(
                services["ptz"], main_token, username, password)
    ev.capabilities = caps
    log("Resolver: %s capabilities — services %s, ptz %s, events %s, "
        "%d profile(s)" % (ev.host, caps["onvif_services"], caps["ptz"],
                           caps["events"], len(profiles)))


def default_frame_probe(camera, host, log=LOG):
    """Pull a real frame at ``host`` for this camera: the family's
    sub stream first (cheap), then main, through the engine's probe
    (a frame must actually decode). The probe camera is a copy — the
    record's cached address is never touched by probing."""
    probe_cam = copy.copy(camera)
    probe_cam.host = host
    tpl = template_for(camera.family)
    cred = camera.credentials
    for source in (tpl["sub"], tpl["main"]):
        if not source.path:
            continue
        url = build_url("rtsp", host, source.port, source.path,
                        cred.username, cred.password)
        if engine.probe_stream(url):
            log("Resolver: frame pulled at %s for %s (%s)"
                % (host, camera.name, source.path))
            return True
    return False


def resolve_all(cameras, candidates=None, frame_probe=None, persist=None,
                log=LOG):
    """One full pass. Returns (resolutions, unclaimed).

    ``candidates``: discovery dicts (a fresh discover() runs when not
    supplied). ``frame_probe(camera, host) -> bool`` is injectable
    for tests; the default pulls real frames. ``persist(cameras)``
    is called once when any repoint landed, so the caller saves the
    store atomically in its own way.
    """
    frame_probe = frame_probe or default_frame_probe
    if candidates is None:
        candidates = discovery.discover(log=log)
    by_host = {c["host"]: c for c in candidates}

    evidences = []
    # The filed addresses are candidates too: a camera still living
    # at its cached address is re-proven there, not hunted past.
    filed = {cam.host for cam in cameras if cam.host}
    for host in sorted(filed | set(by_host)):
        cand = by_host.get(host, {"host": host})
        ev = discovery.to_evidence(cand)
        evidences.append(ev)
    answered_onvif = set()
    for ev in evidences:
        if interrogate(ev, cameras, log=log):
            answered_onvif.add(ev.host)

    # Frame-probe only where a hard anchor gives the frame meaning:
    # an anchor without a frame is "not proven," a frame without an
    # anchor is nothing at all (038 F08).
    for cam in cameras:
        for ev in evidences:
            grade, _anchor = identity.anchor_grade(cam, ev)
            if grade >= identity.GRADE_UID and not ev.frame_ok:
                if frame_probe(cam, ev.host, log=log):
                    ev.frame_ok = True

    resolutions, unclaimed = identity.resolve(cameras, evidences, log=log)
    ev_by_host = {ev.host: ev for ev in evidences}
    changed = False
    for res in resolutions:
        if res.outcome == "proven" and res.host != res.camera.host:
            if identity.repoint(res.camera, res, log=log):
                changed = True
        # A proven camera whose address answers ONVIF teaches the
        # record its ONVIF door (Pack F F03: the ladder's first rung
        # needs it recorded, not rediscovered by luck).
        if res.outcome == "proven" and res.host in answered_onvif \
                and not res.camera.onvif_port:
            res.camera.onvif_port = 8080
            changed = True
        # Future-proofing amendment: a proven camera's record learns
        # what the camera reported about ITSELF — profile tokens and
        # the capabilities block (advertised vs proven kept apart).
        # Behavior follows the record, so a different camera at this
        # name tomorrow is interrogated fresh, never inherited.
        if res.outcome == "proven":
            ev = ev_by_host.get(res.host)
            if ev is not None and ev.capabilities:
                cam = res.camera
                main_tok, sub_tok = onvif.main_sub_tokens(ev.profiles)
                if main_tok and main_tok != cam.profile_main:
                    cam.profile_main = main_tok
                    changed = True
                if sub_tok and sub_tok != cam.profile_sub:
                    cam.profile_sub = sub_tok
                    changed = True
                if ev.capabilities != cam.capabilities:
                    cam.capabilities = ev.capabilities
                    changed = True
                if not cam.event_source:
                    # Its events come from our frame analysis until
                    # the day its native events feed the bus.
                    cam.event_source = "frame"
                    changed = True
    if changed and persist is not None:
        persist(cameras)
    return resolutions, unclaimed
