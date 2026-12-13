"""Identity — Leg 1 (2026-11-22): a camera is its hardware identity,
never its address.

The doctrine (package plan §1.4, proven in production by the ThinkPad
resolver on 2026-11-11): hunt by MAC tail across every face a camera
can wear, prove by identity anchor PLUS a pulled frame, repoint only
on that proof, and call anything unprovable "not-proven" — never
"dead." A decoded frame alone is NOT proof (038 F08: any device at a
reused address would pass); a shared vendor banner is family
evidence, never identity (036 H2: sibling cameras run identical
firmware and identical banners).

Anchor grades, strongest first: exact MAC · MAC tail · ONVIF serial ·
HiP2P UID · fingerprint score. Adoption requires a hard anchor
(grade >= GRADE_UID) plus ``frame_ok``. Fingerprint scores only rank
candidates for probing and detect ambiguity; they can never adopt.
"""
import re
import subprocess

from .templates import template_for
from .util import LOG

# A house's extender may translate a camera's MAC under other
# prefixes, keeping the tail (this house's RE200 does). Translated
# faces are LEARNED data — they live on the camera's record (its
# stored aliases), never as constants in this module: no adoption
# path uses them, and matching is by tail (tail_matches)
# everywhere. faces_for() takes a caller's learned prefixes as a
# lookup aid; the core ships none of its own (owner direction,
# 2026-11-22: nothing bakes in one house's network).

GRADE_NONE = 0
GRADE_FINGERPRINT = 1
GRADE_UID = 2
GRADE_SERIAL = 3
GRADE_TAIL = 4
GRADE_MAC = 5

# A fingerprint score at or above this (after generic stripping, with
# a unique top) may rank a candidate for probing — §1.4(4).
SCORE_THRESHOLD = 2

_MAC_RE = re.compile(r"(?i)\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b"
                     r"|\b[0-9a-f]{12}\b")


def normalize_mac(value):
    """Any MAC spelling -> canonical 'AA:BB:CC:DD:EE:FF', or ''."""
    if not value:
        return ""
    digits = re.sub(r"[^0-9A-Fa-f]", "", str(value))
    if len(digits) != 12:
        return ""
    digits = digits.upper()
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


def mac_tail(mac):
    """The last three octets, canonical — the part of a camera's MAC
    that survives the extender's address translation."""
    canon = normalize_mac(mac)
    return canon[-8:] if canon else ""


def serial_digits(value):
    """A device-reported serial reduced to comparable digits."""
    if not value:
        return ""
    return re.sub(r"[^0-9A-Za-z]", "", str(value)).upper()


def faces_for(mac, translated_prefixes=()):
    """Every MAC face this camera can present on the LAN: its raw MAC
    plus, for each prefix the caller has LEARNED its extender uses,
    the translated face (same tail, extender prefix). With no learned
    prefixes this is just the raw face — matching never needs the
    translated faces, because tail_matches() covers them all."""
    canon = normalize_mac(mac)
    if not canon:
        return set()
    tail = canon[-8:]
    return {canon} | {"%s:%s" % (p, tail) for p in translated_prefixes}


def tail_matches(candidate_mac, camera_mac):
    """True when the candidate face's tail is the camera's tail —
    the raw face and both translated faces all pass this one test."""
    cand = normalize_mac(candidate_mac)
    cam = normalize_mac(camera_mac)
    if not cand or not cam:
        return False
    return cand[-8:] == cam[-8:]


def find_macs(text):
    """Every MAC-shaped string in a block of text (discovery scopes,
    banners), canonicalized."""
    return {normalize_mac(m.group(0)) for m in _MAC_RE.finditer(text or "")}


def neighbor_mac(host, runner=None):
    """The MAC face the neighbor table currently shows for ``host``
    (the raw or a translated face), or '' when it cannot be read.
    Best effort by design: a miss here costs one anchor grade, never
    a verdict."""
    runner = runner or subprocess.run
    try:
        if _is_windows():
            out = runner(["arp", "-a", host], capture_output=True,
                         text=True, timeout=4).stdout
            for line in out.splitlines():
                if host in line:
                    macs = find_macs(line)
                    if macs:
                        return sorted(macs)[0]
            return ""
        out = runner(["ip", "neigh", "show", host], capture_output=True,
                     text=True, timeout=4).stdout
        macs = find_macs(out)
        return sorted(macs)[0] if macs else ""
    except Exception:
        return ""


def _is_windows():
    import sys
    return sys.platform == "win32"


# --- evidence -------------------------------------------------------------

class Evidence:
    """One candidate device as discovery observed it, at one address.

    ``frame_ok`` is set only when a frame was actually pulled and
    decoded at that address for this camera's stream — the resolver
    never sets it; the probing caller does.
    """

    def __init__(self, host, mac="", onvif_serial="", hip2p_uid="",
                 family="", tokens=(), frame_ok=False, detail=""):
        self.host = host
        self.mac = normalize_mac(mac)
        self.onvif_serial = onvif_serial or ""
        self.hip2p_uid = hip2p_uid or ""
        self.family = family or ""
        self.tokens = frozenset(t.lower() for t in tokens if t)
        self.frame_ok = bool(frame_ok)
        self.detail = detail or ""
        # Future-proofing amendment: what interrogation learned this
        # device can do (capabilities dict) and its stream profiles,
        # carried to the record when identity is proven here.
        self.capabilities = None
        self.profiles = []

    def __repr__(self):
        return "Evidence(%s, mac=%s, serial=%s, frame_ok=%s)" % (
            self.host, self.mac or "-", self.onvif_serial or "-",
            self.frame_ok)


def expected_tokens(camera):
    """The fingerprint tokens this camera's evidence is expected to
    carry: its family key, the family's banner needles, and its label
    words. Sibling cameras share these almost entirely — which is
    exactly why the generic set below strips them before scoring."""
    tpl = template_for(camera.family)
    tokens = {camera.family.lower()}
    tokens |= {n.lower() for n in tpl.get("match", [])}
    tokens |= {w.lower() for w in re.split(r"[^A-Za-z0-9]+",
                                           tpl.get("label", "")) if w}
    return tokens


def generic_tokens(cameras):
    """Tokens expected by two or more cameras are fleet-generic:
    computed fresh on every resolve pass (§1.4(4)) and stripped from
    every score, so a sibling's identical banner can never adopt."""
    counts = {}
    for cam in cameras:
        for tok in expected_tokens(cam):
            counts[tok] = counts.get(tok, 0) + 1
    return {tok for tok, n in counts.items() if n >= 2}


def fingerprint_score(camera, ev, generic):
    """Non-generic expected tokens present in the evidence. Ranks
    candidates for probing; never adopts on its own."""
    wanted = expected_tokens(camera) - generic
    return len(wanted & ev.tokens)


def anchor_grade(camera, ev):
    """(grade, anchor-name) for the strongest identity anchor the
    evidence carries for this camera — or (GRADE_NONE, '')."""
    if camera.mac and ev.mac:
        if normalize_mac(ev.mac) == normalize_mac(camera.mac):
            return GRADE_MAC, "mac"
        if tail_matches(ev.mac, camera.mac):
            return GRADE_TAIL, "mac-tail"
    if camera.onvif_serial and ev.onvif_serial:
        if serial_digits(ev.onvif_serial) == serial_digits(camera.onvif_serial):
            return GRADE_SERIAL, "onvif-serial"
    if camera.hip2p_uid and ev.hip2p_uid:
        if ev.hip2p_uid.strip().upper() == camera.hip2p_uid.strip().upper():
            return GRADE_UID, "hip2p-uid"
    return GRADE_NONE, ""


# --- the resolver -----------------------------------------------------------

class Resolution:
    """The resolver's verdict for one camera after a pass."""

    def __init__(self, camera):
        self.camera = camera
        self.outcome = "not-proven"   # proven | not-proven | ambiguous
        self.host = ""
        self.anchor = ""
        self.grade = GRADE_NONE
        self.detail = ""

    def __repr__(self):
        return "Resolution(%s: %s %s %s)" % (
            self.camera.name, self.outcome, self.host, self.anchor)


def resolve(cameras, evidences, log=LOG):
    """Match evidence to cameras under the §1.4 rules.

    Returns (resolutions, unclaimed): one Resolution per camera, and
    the evidence claimed by no camera (found-but-unclaimed — never
    auto-trusted, never bound to a known camera's slot).
    """
    generic = generic_tokens(cameras)
    claims = {}   # host -> list of (camera, grade, anchor, score)
    for ev in evidences:
        for cam in cameras:
            grade, anchor = anchor_grade(cam, ev)
            score = fingerprint_score(cam, ev, generic)
            if grade > GRADE_NONE or score >= SCORE_THRESHOLD:
                claims.setdefault(ev.host, []).append(
                    (cam, grade, anchor, score))
    resolutions = {cam.name: Resolution(cam) for cam in cameras}

    # Pass 1: hard-anchor claims. A host claimed by two cameras, or a
    # camera proven at two hosts, is ambiguity — surfaced, not settled
    # by picking one (§1.4(8)).
    anchor_claims = {}
    for host, lst in claims.items():
        hard = [c for c in lst if c[1] >= GRADE_UID]
        if hard:
            anchor_claims[host] = hard
    by_camera = {}
    for host, hard in anchor_claims.items():
        for cam, grade, anchor, _score in hard:
            by_camera.setdefault(cam.name, []).append((host, grade, anchor))
    ambiguous_cameras = set()
    for host, hard in anchor_claims.items():
        names = {c[0].name for c in hard}
        if len(names) > 1:
            ambiguous_cameras |= names
    for name, lst in by_camera.items():
        if len({h for h, _g, _a in lst}) > 1:
            ambiguous_cameras.add(name)
    for name in ambiguous_cameras:
        res = resolutions[name]
        res.outcome = "ambiguous"
        res.detail = ("more than one identity match — needs a look; "
                      "nothing was repointed")
    for host, hard in anchor_claims.items():
        cam, grade, anchor, _score = hard[0]
        if cam.name in ambiguous_cameras:
            continue
        res = resolutions[cam.name]
        ev = next(e for e in evidences if e.host == host)
        if ev.frame_ok:
            res.outcome = "proven"
            res.host = host
            res.anchor = anchor
            res.grade = grade
        else:
            res.detail = ("identity anchor %s at %s, but no frame was "
                          "pulled there — not proven" % (anchor, host))

    # Pass 2: a candidate no camera claimed at all — no anchor and no
    # qualifying score — is found-but-unclaimed (§1.4(6)). A candidate
    # that anchored to a camera but lacked a frame is NOT unclaimed;
    # it is that camera's unproven candidate, named in its detail.
    unclaimed = [ev for ev in evidences if ev.host not in claims]
    for cam in cameras:
        res = resolutions[cam.name]
        if res.outcome == "not-proven" and not res.detail:
            # The most specific reason first: this camera's own filed
            # address answered with a DIFFERENT camera's anchors
            # (proof stage Step 1, case (a) — the conflict was in the
            # pass's evidence but the outcome line read generic; an
            # installer reading only the outcome would hunt cables
            # when the address simply belongs to another camera).
            conflict = None
            if cam.host and cam.host in anchor_claims:
                claimants = {c[0].name for c in anchor_claims[cam.host]}
                if cam.name not in claimants and claimants:
                    conflict = sorted(claimants)[0]
            scored = [(host, entry[3]) for host, lst in claims.items()
                      for entry in lst
                      if entry[0].name == cam.name and entry[1] == GRADE_NONE]
            if conflict:
                res.detail = ("its filed address %s answers as %s — a "
                              "different camera; not adopted"
                              % (cam.host, conflict))
            elif cam.host and any(
                    e.host == cam.host and (e.onvif_serial or e.mac)
                    for e in evidences):
                # The same conflict with no fleet record to name:
                # the address answered with SOME identity, and it
                # is not this camera's (an anchor match would have
                # claimed it above). Name what answered.
                ev = next(e for e in evidences if e.host == cam.host)
                seen = ev.onvif_serial or ev.mac
                res.detail = ("its filed address %s answers with a "
                              "different identity (serial %s) — not "
                              "this camera; not adopted" % (cam.host, seen))
            elif scored:
                host, score = max(scored, key=lambda hs: hs[1])
                res.detail = ("a same-family device at %s scored %d as a "
                              "possible match — fingerprint only, not "
                              "proven, not adopted" % (host, score))
            else:
                res.detail = "no identity proof found this pass"
        log("Resolver: %s — %s%s" % (
            cam.name, res.outcome,
            (" at %s by %s" % (res.host, res.anchor)) if res.host
            else (" (%s)" % res.detail if res.detail else "")))
    for ev in unclaimed:
        log("Resolver: %s answered but matches no known camera — "
            "found, not claimed." % ev.host)
    return [resolutions[cam.name] for cam in cameras], unclaimed


def repoint(camera, resolution, log=LOG):
    """Apply a proven resolution: rewrite the cached address. The
    caller persists (store.save_cameras writes atomically). Only a
    'proven' resolution may repoint — anything else is refused here,
    at the last gate, whatever the caller believed."""
    if resolution.outcome != "proven" or not resolution.host:
        log("Resolver: refusing to repoint %s — resolution is %s, "
            "not proven." % (camera.name, resolution.outcome))
        return False
    old = camera.host
    camera.host = resolution.host
    log("Resolver: %s repointed %s -> %s on %s proof plus a pulled "
        "frame." % (camera.name, old or "(none)", resolution.host,
                    resolution.anchor))
    return True
