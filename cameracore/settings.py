"""Settings — Leg 5 (2026-11-22): the app's own configuration,
kept apart from the camera records and from camera credentials.

Three rules this module exists to keep:

- **Show the effective config, and where it lives.** Every value
  the app runs on can be read back with its source: set in the
  settings file, or the default the app fell back to — never a
  silent guess (the fleet's standing wound: a belief about where
  recordings live that no surface ever contradicted).
- **Client-local, always.** These are THIS machine's choices —
  its recorder role, its archive root. They live in
  ``settings.json`` beside ``cameras.json`` and never travel with
  a camera record or a seed.
- **Camera credentials are not app settings.** The shared camera
  login lives on the camera records (apply-to-all writes it
  there); nothing in this file ever holds a password.
"""
import json
import os
import shutil

from . import recorder as rec_mod
from .store import data_dir
from .util import LOG

ROLES = ("off", "primary", "secondary")

DEFAULTS = {
    "recorder_role": "off",     # this machine does not record until told
    "archive_root": "",         # "" = the largest local disk (Leg 3)
    "recorder_floor_gb": 10,    # the janitor's free-space floor, GB:
                                # oldest segments are deleted until
                                # this much space is free again (Leg 3's
                                # standing 10 GB, unless a deployment
                                # stages its own — Tiara stages 4096)
    "primary_host": "",         # for a secondary: the primary's address
    "recorder_id": "",          # D3 seat: this recorder's name in
                                # segment/event records ("" = the
                                # machine's own name, read at runtime)
    "site_name": "",            # S9/D7 seat: the house's name for
                                # this site ("" = "home" until a fresh
                                # setup asks, once, first)
}


def settings_path(base=None):
    return os.path.join(base or data_dir(), "settings.json")


def load_settings(base=None, log=LOG):
    """Returns (settings dict, repaired bool). A broken file is
    kept as .bad-<stamp> and defaults take over — loudly."""
    path = settings_path(base)
    if not os.path.exists(path):
        return dict(DEFAULTS), False
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("settings shape not recognized")
        out = dict(DEFAULTS)
        for key in DEFAULTS:
            if key in data:
                out[key] = data[key]
        if out["recorder_role"] not in ROLES:
            out["recorder_role"] = "off"
        return out, False
    except Exception as exc:
        import time
        bad = "%s.bad-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
        try:
            os.replace(path, bad)
        except OSError:
            pass
        log("Settings could not be read (%s) — kept as %s and "
            "fell back to defaults." % (exc, os.path.basename(bad)))
        return dict(DEFAULTS), True


def recorder_id(settings):
    """This recorder's identity as written into segment and event
    records (D3): the configured id, else the machine's own name."""
    rid = (settings or {}).get("recorder_id", "")
    if rid:
        return rid
    import socket
    return socket.gethostname() or "recorder"


def recorder_floor_bytes(settings):
    """The janitor's free-space floor in bytes, from the staged
    ``recorder_floor_gb`` setting. A missing, unreadable, or
    non-positive value falls back to the package's standing floor
    (Leg 3's FLOOR_BYTES) — never to zero, never to a guess: the
    floor is a quota a deployment stages on purpose (Tiara: 4096),
    and a silent wrong value is exactly the failure this key
    exists to end."""
    try:
        gb = float((settings or {}).get(
            "recorder_floor_gb", DEFAULTS["recorder_floor_gb"]))
        if gb <= 0:
            raise ValueError("floor must be positive")
        return int(gb * 1024 ** 3)
    except (TypeError, ValueError):
        return rec_mod.FLOOR_BYTES


def save_settings(settings, base=None):
    path = settings_path(base)
    clean = {k: settings.get(k, DEFAULTS[k]) for k in DEFAULTS}
    if clean["recorder_role"] not in ROLES:
        clean["recorder_role"] = "off"
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(clean, indent=2))
    os.replace(tmp, path)
    return clean


def effective(settings, usage=shutil.disk_usage):
    """The values the app actually runs on, each with its source.
    Returns a list of (label, value, source) in plain words."""
    role = settings.get("recorder_role", "off")
    role_src = "settings file" if role != DEFAULTS["recorder_role"] \
        else "default — this machine does not record until its role is set"
    root = settings.get("archive_root", "")
    if root:
        root_val, root_src = root, "settings file"
    else:
        root_val = rec_mod.default_archive_root(usage=usage)
        root_src = "default — the largest disk on this computer"
    try:
        free = usage(root_val).free
        free_txt = " · %.0f GB free" % (free / 1024 ** 3)
    except Exception:
        free_txt = ""
    floor_gb = recorder_floor_bytes(settings) // 1024 ** 3
    floor_src = "settings file" \
        if settings.get("recorder_floor_gb",
                        DEFAULTS["recorder_floor_gb"]) \
        != DEFAULTS["recorder_floor_gb"] \
        else "default — the package's standing 10 GB floor"
    rows = [
        ("Recording role", role, role_src),
        ("Recordings live at", root_val + free_txt, root_src),
        ("Recording floor — free space kept", "%d GB" % floor_gb,
         floor_src),
        ("Recorder name in records", recorder_id(settings),
         "settings file" if settings.get("recorder_id")
         else "default — this computer's name"),
        ("Site", settings.get("site_name", "") or "home",
         "settings file" if settings.get("site_name")
         else "default — asked once at a fresh setup"),
    ]
    if role == "secondary":
        rows.append(("Primary recorder",
                     settings.get("primary_host", "") or "(not set)",
                     "settings file"))
    rows.append(("Camera list lives at", "cameras.json in the app "
                 "data folder", "fixed"))
    rows.append(("These settings live at", "settings.json in the "
                 "app data folder", "fixed"))
    return rows


def describe(settings, usage=shutil.disk_usage):
    return ["%s: %s (%s)" % row for row in effective(settings, usage)]
