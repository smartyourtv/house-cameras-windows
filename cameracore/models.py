"""Data model. Credentials live in their own object, separate from the
camera's stream description (2026-10-23 audit item 2): the config file
stores paths and templates; URLs are built in memory at connect time.
"""
from dataclasses import dataclass, field, asdict


@dataclass
class Credentials:
    username: str = ""
    password: str = ""


@dataclass
class CameraSource:
    """The winning ingest result for a camera (what actually plays)."""
    kind: str = ""            # rtsp | mjpeg | snapshot
    path: str = ""            # stream/snapshot path (no credentials)
    port: int = 554
    scheme: str = "rtsp"
    via: str = ""             # which ladder layer won: onvif/template/generic/mjpeg/snapshot

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        if not d:
            return cls()
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**known)


def apply_credentials(cameras, credentials):
    """Give every camera the same login (a fleet that shares one
    password is the common case; per-camera settings can still
    override any camera afterwards). Returns how many were set."""
    count = 0
    for cam in cameras:
        cam.credentials = Credentials(credentials.username, credentials.password)
        count += 1
    return count


@dataclass
class Camera:
    name: str = ""
    # ``host`` is a cached locator — the last address discovery proved
    # for this camera — never part of its identity (Leg 1, 2026-11-22).
    # It is rewritten only on identity proof plus a pulled frame; see
    # cameracore.identity.
    host: str = ""
    family: str = "generic"   # template key (cameracore.templates)
    enabled: bool = True
    credentials: Credentials = field(default_factory=Credentials)
    main: CameraSource = field(default_factory=CameraSource)
    sub: CameraSource = field(default_factory=CameraSource)
    notes: str = ""
    # Identity (Leg 1): the record is keyed by these, not by address.
    # ``mac`` is canonical colon form (AA:BB:CC:DD:EE:FF); on this
    # fleet the ONVIF serial is the same value without colons, but the
    # serial is stored as the device reports it — never derived.
    mac: str = ""
    onvif_serial: str = ""
    hip2p_uid: str = ""       # stored attribute; no LAN protocol offers it
    profile_main: str = ""    # ONVIF profile token for the main stream
    profile_sub: str = ""     # ONVIF profile token for the sub stream
    onvif_port: int = 0       # ONVIF device-service port, when known
    record_schedule: str = ""  # Leg 3: weekly grid (cameracore.schedule)
    # Future-proofing amendment (owner via HQ, 2026-11-22): what the
    # camera PROVED it can do, learned by interrogation — never
    # assumed from the family name. A plain dict so a future camera's
    # new capability needs no schema change:
    #   {"onvif_services": ["media", "events", ...],
    #    "profiles": [{"token","encoding","width","height"}, ...],
    #    "ptz": "proven" | "advertised" | "absent",
    #    "events": "advertised" | "absent",
    #    "learned_at": <epoch>}
    # "advertised" means the service LISTS itself; "proven" means a
    # read-only call against it actually answered (today's fleet
    # advertises PTZ it does not have fitted — that distinction is
    # the whole point). Features gate on "proven", never on
    # "advertised".
    capabilities: dict = field(default_factory=dict)
    # Behavior as data, not code (same amendment): how this camera's
    # pull is kept alive, as LEARNED ("" = not learned yet;
    # "rtcp" | "set_parameter" | "none"). Filled by the keep-alive
    # bench; the supervisor's transport rides the library's own
    # handling of both methods today — the field is the record the
    # bench writes and Diagnostics shows, so a family that needs
    # different handling tomorrow is a data change, not a code branch.
    keepalive: str = ""
    # Where this camera's events actually come from today:
    # "" = not learned · "frame" = our own frame analysis ·
    # "onvif" = the camera's native subscription · "onboard" = the
    # camera's own detection. The event bus (cameracore.events)
    # carries the source on every event; nothing downstream cares
    # where an event was born. A future native-events camera flips
    # this one field.
    event_source: str = ""
    # Pile-2 reserved seats (field-study additions, 2026-11-22) —
    # each ships EMPTY and honest; the feature lights up when its
    # day comes, and nothing in the UI pretends otherwise:
    claim_token: str = ""     # S7: a factory-printed claim code
                              # (Reolink UID / P2P UID class), when
                              # the camera carries one; serial serves
                              # as the token on today's fleet.
    zones: list = field(default_factory=list)  # D5: analysis zones
                              # as polygons ([[x, y], ...] in frame
                              # fractions) — analysis config as data.
    viewers: str = "household"  # D4: who may view this camera
                              # (comma-joined viewer identities);
                              # the playback path checks it.
    recorder: str = ""        # D3: which recorder this camera is
                              # assigned to ("" = the house rule:
                              # the primary recorder).
    site_id: str = "home"     # D7/S9: the site this record belongs
                              # to; one value today, asked first at
                              # a fresh setup.
    setup_class: str = ""     # S8: wired | battery | poe |
                              # via-recorder — the claim flow reads
                              # its step list by this class, as data.

    def to_dict(self, protect=None):
        """Serialize. ``protect`` (password -> protected string) is
        applied by the store so this module stays platform-free."""
        d = asdict(self)
        if protect is not None:
            d["credentials"]["password"] = protect(self.credentials.password)
            # Pack D F14: the user name is protected with the same
            # mechanism — decided, not accidental.
            if self.credentials.username:
                d["credentials"]["username"] = protect(self.credentials.username)
        return d

    @classmethod
    def from_dict(cls, d, unprotect=None):
        cam = cls(
            name=d.get("name", ""),
            host=d.get("host", ""),
            family=d.get("family", "generic"),
            enabled=bool(d.get("enabled", True)),
            notes=d.get("notes", ""),
            mac=d.get("mac", ""),
            onvif_serial=d.get("onvif_serial", ""),
            hip2p_uid=d.get("hip2p_uid", ""),
            profile_main=d.get("profile_main", ""),
            profile_sub=d.get("profile_sub", ""),
            onvif_port=int(d.get("onvif_port", 0) or 0),
            record_schedule=d.get("record_schedule", ""),
            capabilities=d.get("capabilities") or {},
            keepalive=d.get("keepalive", ""),
            event_source=d.get("event_source", ""),
            claim_token=d.get("claim_token", ""),
            zones=d.get("zones") or [],
            viewers=d.get("viewers", "household") or "household",
            recorder=d.get("recorder", ""),
            site_id=d.get("site_id", "home") or "home",
            setup_class=d.get("setup_class", ""),
        )
        cred = d.get("credentials") or {}
        pw = cred.get("password", "")
        if unprotect is not None:
            pw = unprotect(pw)
        cam.credentials = Credentials(cred.get("username", ""), pw)
        cam.main = CameraSource.from_dict(d.get("main"))
        cam.sub = CameraSource.from_dict(d.get("sub"))
        return cam
