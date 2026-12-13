"""The control area's content, rendered from capability DATA
(D2 seat, field-study additions 2026-11-22).

ZoneMinder's one good idea inside its heavy shape: the UI renders
only the controls the capability entry declares. This module is
that renderer for our single view: given a camera record, it
returns the control descriptors the view should draw. A camera
whose PTZ is not PROVEN gets no controls — the area is empty by
declaration, not by omission, and there are no dead buttons: a
control exists only when the camera proved the capability, and
pressing one emits a "camera.control" event on the bus, which is
where the future PTZ driver subscribes. Today's fleet proves no
PTZ (advertised only), so every strip renders empty — honestly.
"""


def controls_for(camera):
    """Control descriptors for ``camera``: a list of dicts
    {kind, label, command, args}. Empty unless PTZ is proven."""
    caps = getattr(camera, "capabilities", None) or {}
    if caps.get("ptz") != "proven":
        return []
    out = []
    for cmd, label in (("left", "◀"), ("right", "▶"),
                       ("up", "▲"), ("down", "▼"),
                       ("zoom_in", "Zoom +"), ("zoom_out", "Zoom −")):
        out.append({"kind": "move", "label": label,
                    "command": "ptz." + cmd, "args": {}})
    for preset in caps.get("ptz_presets") or []:
        out.append({"kind": "preset", "label": preset,
                    "command": "ptz.goto_preset",
                    "args": {"preset": preset}})
    return out
