"""House Cameras — Windows viewer for the house Wi-Fi cameras.

Views as wide a range of Wi-Fi camera families as possible: discovery
runs ONVIF, the HiP2P-family VSCP search, Reolink identification and a
plain LAN sweep; each camera is connected through an ordered ladder
(ONVIF -> family template -> generic RTSP probing -> MJPEG/snapshot),
and the first layer that produces a verified picture is the one used.

Credentials are typed into this app on this machine only. They are
stored DPAPI-protected in the app's own settings folder, never logged,
never shown in a stream address.

Run `python house_cameras.py --self-test` for a headless check,
or `python house_cameras.py --headless` to run pulls + recorder
with no window at all (the recorder-machine service shape).
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cameracore import APP_NAME, APP_VERSION  # noqa: E402
from cameracore.util import LOG  # noqa: E402


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

def launch_gui():
    import tkinter as tk
    from tkinter import messagebox, ttk

    import cv2
    import numpy as np
    from PIL import Image, ImageTk

    from cameracore import discovery, events, hold, ingest, liveness, reports, resolver, store, updater
    from cameracore import recorder as recorder_mod
    from cameracore import schedule as sched_mod
    from cameracore import settings as appsettings
    from cameracore.models import Camera, Credentials
    from cameracore.selftest import diagnostics_lines, run_self_test
    from cameracore.templates import TEMPLATES

    reports.install_excepthook()

    cameras, config_repaired = store.load_cameras()

    # -- the shared pull (Legs 2 + 4) -----------------------------------
    # One pull per camera for the whole machine, owned by the pull
    # supervisor: tiles, the recorder, and Diagnostics all read from
    # it, and a camera nobody is watching is still held at the low
    # rate — never parked, never double-pulled.
    def want_source(cam, mode):
        if mode == "main":
            return cam.main if cam.main.kind else cam.sub
        return cam.sub if cam.sub.kind else cam.main

    supervisor = hold.PullSupervisor(cameras, want_source)

    # The event bus (future-proofing amendment, rule 3): every
    # producer — today's liveness transitions and frame analysis,
    # tomorrow's native camera events — emits here, and readers
    # (Diagnostics today) consume without caring where an event
    # was born. The JSONL tail survives restarts.
    bus = events.EventBus(path=events.default_path(store.data_dir()))
    bus_states = {}

    # -- this machine's own settings + recorder (Legs 3 + 5) ------------
    # App settings are client-local: this machine's recorder role and
    # archive root, never a camera's credentials.
    app_cfg, _cfg_repaired = appsettings.load_settings()
    recorder_box = {"rec": None}

    def apply_recorder():
        old = recorder_box["rec"]
        if old is not None:
            old.stop()
            recorder_box["rec"] = None
        role = app_cfg.get("recorder_role", "off")
        if role == "off":
            return
        root_dir = app_cfg.get("archive_root", "") \
            or recorder_mod.default_archive_root()
        rec = recorder_mod.Recorder(
            supervisor, cameras, root_dir, role=role,
            primary_host=app_cfg.get("primary_host", ""),
            recorder_id=appsettings.recorder_id(app_cfg),
            floor=appsettings.recorder_floor_bytes(app_cfg))
        recorder_box["rec"] = rec
        rec.start()

    root = tk.Tk()
    root.title("%s — house cameras" % APP_NAME)
    root.geometry("1180x760")
    root.minsize(800, 520)

    def report_callback_exception(etype, evalue, etb):
        path = reports.write_crash_report(etype, evalue, etb)
        messagebox.showerror(
            APP_NAME,
            "Something went wrong in the window, but the app is still "
            "running.\n\nA crash report was saved%s.\nReports are never "
            "sent anywhere — they stay on this computer."
            % ((" to your Downloads folder:\n%s" % path) if path else ""))
    root.report_callback_exception = report_callback_exception

    resolving = set()

    def resolve_camera(cam):
        """Run the ingest ladder in the background; save what wins."""
        if cam.name in resolving:
            return
        resolving.add(cam.name)

        def job():
            try:
                _resolve_job(cam)
            finally:
                resolving.discard(cam.name)

        threading.Thread(target=job, daemon=True).start()

    def _resolve_job(cam):
        main, sub, note = ingest.run_ladder(cam)
        if main.kind:
            cam.main = main
            if sub.kind:
                cam.sub = sub
            store.save_cameras(cameras)
            root.after(0, lambda: supervisor.refresh(cam))
            root.after(0, lambda: status_var.set(
                "%s connected — %s" % (cam.name, note)))
        else:
            root.after(0, lambda: status_var.set("%s: %s" % (cam.name, note)))

    # -- identity pass (Leg 1, §1.4) ------------------------------------
    # Runs at startup and whenever a tile has lost its camera: prove
    # every camera's address by identity + a pulled frame, repoint
    # only on that proof, and say plainly what was and was not proven.
    identity_state = {}   # name -> Resolution from the latest pass
    identity_pass = {"running": False, "last_finished": 0.0}

    def run_identity_pass():
        if identity_pass["running"]:
            return
        identity_pass["running"] = True

        def job():
            before = {c.name: c.host for c in cameras}
            try:
                resolutions, _unclaimed = resolver.resolve_all(
                    cameras,
                    persist=lambda cams: store.save_cameras(cams))
                for res in resolutions:
                    identity_state[res.camera.name] = res
            finally:
                identity_pass["running"] = False
                identity_pass["last_finished"] = time.time()

            def apply():
                moved = [c for c in cameras if before.get(c.name) != c.host]
                for cam in moved:
                    supervisor.refresh(cam)
                    if not (want_source(cam, "sub").kind
                            or want_source(cam, "main").kind):
                        resolve_camera(cam)
                proven = sum(1 for r in identity_state.values()
                             if r.outcome == "proven")
                total = len([c for c in cameras if c.enabled])
                note = ""
                if moved:
                    note = (" — %s moved and was repointed on identity proof"
                            % ", ".join(c.name for c in moved))
                unproven = [r.camera.name for r in identity_state.values()
                            if r.outcome == "not-proven"]
                if unproven:
                    note += (" — not proven yet: %s (still looking; "
                             "not dead)" % ", ".join(unproven))
                status_var.set("Identity check: %d of %d camera(s) proven%s."
                               % (proven, total, note))
            root.after(0, apply)

        threading.Thread(target=job, daemon=True).start()

    # -- layout ---------------------------------------------------------
    top = tk.Frame(root)
    top.pack(fill="x", padx=8, pady=6)
    tk.Label(top, text="House Cameras", font=("Segoe UI", 15, "bold")).pack(side="left")
    update_btn = tk.Button(top, text="", relief="flat", fg="#2050a0")
    view_mode = {"mode": "grid", "single": None}

    stage = tk.Frame(root, bg="#101010")
    stage.pack(fill="both", expand=True, padx=8)
    tiles = {}  # name -> (label_widget, caption_var)

    bottom = tk.Frame(root)
    bottom.pack(fill="x", padx=8, pady=6)
    status_var = tk.StringVar(value="Starting…")
    tk.Label(bottom, textvariable=status_var, anchor="w").pack(side="left", fill="x", expand=True)

    def clear_stage():
        for child in stage.winfo_children():
            child.destroy()
        tiles.clear()

    def build_stage():
        clear_stage()
        shown = [c for c in cameras if c.enabled] if view_mode["mode"] == "grid" \
            else [c for c in cameras if c.name == view_mode["single"]]
        shown = [c for c in shown if c is not None]
        if not shown:
            tk.Label(stage, text="No cameras yet — use “Find cameras” or “Add a camera”.",
                     fg="white", bg="#101010", font=("Segoe UI", 12)).pack(expand=True)
            return
        cols = 1 if len(shown) == 1 else (2 if len(shown) <= 4 else 3)
        rows = (len(shown) + cols - 1) // cols
        # The view's pull wants: shown cameras at the view's rate,
        # everything else released back to the holding rate.
        for cam in cameras:
            supervisor.release(cam.name, consumer="view")
        for cam in shown:
            supervisor.want(cam.name,
                            "main" if view_mode["mode"] == "single" else "sub",
                            consumer="view")
        for r in range(rows):
            stage.rowconfigure(r, weight=1)
        for c in range(cols):
            stage.columnconfigure(c, weight=1)
        for i, cam in enumerate(shown):
            cell = tk.Frame(stage, bg="#101010")
            cell.grid(row=i // cols, column=i % cols, sticky="nsew", padx=3, pady=3)
            img = tk.Label(cell, bg="black", fg="white",
                           text="%s\nwaiting for picture…" % cam.name)
            img.pack(fill="both", expand=True)
            img.bind("<Double-Button-1>", lambda _e, n=cam.name: show_single(n))
            cap = tk.StringVar(value=cam.name)
            tk.Label(cell, textvariable=cap, fg="white", bg="#101010",
                     font=("Segoe UI", 10)).pack(fill="x")
            tiles[cam.name] = (img, cap)
            # D2 seat: the single view's control area renders from
            # the camera's capability DATA (controls.controls_for).
            # Today's fleet proves no PTZ, so the strip is empty —
            # by declaration, not omission; a camera that proves
            # PTZ fills it at claim, and its buttons speak onto the
            # bus's camera.control family, where the future driver
            # subscribes. No dead buttons: no proof, no button.
            if view_mode["mode"] == "single":
                from cameracore import controls as controls_mod
                strip = tk.Frame(cell, bg="#101010")
                strip.pack(fill="x")
                for ctl in controls_mod.controls_for(cam):
                    tk.Button(
                        strip, text=ctl["label"],
                        command=lambda c=ctl, n=cam.name: bus.emit(
                            n, "control", source="viewer",
                            topic="camera.control",
                            detail=c["command"])).pack(side="left",
                                                       padx=2)
            if not want_source(cam, "sub").kind and cam.host:
                resolve_camera(cam)

    def show_single(name):
        view_mode["mode"] = "single"
        view_mode["single"] = name
        build_stage()

    def show_grid():
        view_mode["mode"] = "grid"
        view_mode["single"] = None
        build_stage()

    # -- frame pump -----------------------------------------------------
    dark_since = {}   # tile name -> when it stopped showing a live picture
    decode_errors = {}   # tile name -> bad-frame count (Pack F F25)
    decode_logged = {}   # tile name -> last time the count was logged

    def letterbox(frame_bgr, box_w, box_h):
        h, w = frame_bgr.shape[:2]
        if w <= 0 or h <= 0 or box_w <= 0 or box_h <= 0:
            return None
        scale = min(box_w / w, box_h / h)
        nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
        resized = cv2.resize(frame_bgr, (nw, nh), interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
        return Image.fromarray(rgb)

    def pump():
        for name, (label, cap) in list(tiles.items()):
            cam = next((c for c in cameras if c.name == name), None)
            if cam is None:
                continue
            frame, is_jpeg, _at = supervisor.latest(name)
            state, age = supervisor.status(name)
            if state == "live":
                dark_since.pop(name, None)
            else:
                dark_since.setdefault(name, time.time())
            # One liveness assessment feeds every reader (Leg 4):
            # state + frame age + the honest failure class.
            assessment = liveness.assess(cam, supervisor, identity_state,
                                         recorder_box["rec"])
            cap.set(assessment.line())
            # A liveness CHANGE is an event on the bus — the first
            # producer. Its source is the camera's own event_source
            # once native events exist; today these are the viewer's.
            prev = bus_states.get(name)
            if prev is not None and prev != assessment.state:
                bus.emit(name, "liveness", source="viewer",
                         detail="%s → %s" % (prev, assessment.state))
            bus_states[name] = assessment.state
            bw, bh = label.winfo_width(), label.winfo_height()
            if frame is None or bw < 40 or bh < 40:
                continue
            try:
                if is_jpeg:
                    import io
                    img = Image.open(io.BytesIO(frame)).convert("RGB")
                    iw, ih = img.size
                    scale = min(bw / iw, bh / ih)
                    img = img.resize((max(1, int(iw * scale)), max(1, int(ih * scale))))
                else:
                    img = letterbox(np.asarray(frame), bw, bh)
                if img is None:
                    continue
                photo = ImageTk.PhotoImage(img)
                label.configure(image=photo, text="")
                label.image = photo
            except Exception as exc:
                # Pack F F25: a corrupt frame used to vanish without
                # a trace. Count them; log the first and every
                # minute's worth per tile.
                decode_errors[name] = decode_errors.get(name, 0) + 1
                last = decode_logged.get(name, 0.0)
                if time.time() - last > 60:
                    decode_logged[name] = time.time()
                    from cameracore.util import LOG as _LOG
                    _LOG("%s: picture could not be shown (%s) — %d "
                         "bad frame(s) so far."
                         % (name, exc, decode_errors[name]))
        # A tile dark for over a minute earns an identity pass — the
        # camera may have moved; the pass re-proves or repoints it.
        # Passes are single-flight and at most one per five minutes.
        now = time.time()
        if (any(now - t > 60 for t in dark_since.values())
                and not identity_pass["running"]
                and now - identity_pass["last_finished"] > 300):
            run_identity_pass()
        root.after(120, pump)

    # -- dialogs ----------------------------------------------------------
    def open_diagnostics():
        win = tk.Toplevel(root)
        win.title("Diagnostics — House Cameras")
        win.geometry("720x520")
        text = tk.Text(win, font=("Consolas", 10), wrap="word")
        text.pack(fill="both", expand=True)

        def refresh(extra=()):
            text.delete("1.0", "end")

            class _WorkerView:
                """diagnostics_lines speaks worker; answer from the
                supervisor (Leg 4 — one source of truth)."""
                def __init__(self, name):
                    self._name = name

                def status(self):
                    return supervisor.status(self._name)

                def latest(self):
                    return supervisor.latest(self._name)

            views = {c.name: _WorkerView(c.name) for c in cameras}
            surface = liveness.LivenessSurface.take(
                cameras, supervisor, identity_state, recorder_box["rec"])
            # Pack G: the card carries recording state — how much
            # archive exists and the retention rule that bounds it.
            rec_lines = []
            try:
                root_dir = app_cfg.get("archive_root", "") \
                    or recorder_mod.default_archive_root()
                segs = recorder_mod.list_segments(root_dir)
                total = sum(os.path.getsize(p) for p in segs)
                rec_lines = ["Recordings: %d segment(s), %.1f GB in %s"
                             % (len(segs), total / 1024 ** 3, root_dir),
                             "Retention: oldest segments are deleted "
                             "when free space falls below 10 GB "
                             "(checked while recording)."]
            except Exception:
                pass
            notes = []
            # Pack E F15: a repair is TOLD to the user, not silent.
            if config_repaired:
                notes.append("Your camera list had a problem and was "
                             "repaired — the list you see is the "
                             "repaired one.")
            if store.LAST_UNLOCK_FAILURES:
                notes.append("The stored login for %s could not be "
                             "unlocked on this computer — re-enter it "
                             "in Camera settings."
                             % ", ".join(store.LAST_UNLOCK_FAILURES))
            lines = diagnostics_lines(cameras, views, identity_state) \
                + ([""] + notes if notes else []) + [""] \
                + surface.render() + [""] \
                + ["Camera events (newest last):"] \
                + [e.line() for e in bus.recent(10)] + [""] \
                + appsettings.describe(app_cfg) + [""] \
                + rec_lines + [""] \
                + list(extra) + ["", "Recent activity:"] + LOG.tail(60)
            text.insert("1.0", "\n".join(lines))
        refresh()

        def self_test():
            def job():
                ok, lines = run_self_test()
                root.after(0, lambda: refresh(lines))
                root.after(0, lambda: status_var.set(
                    "Self-test %s" % ("passed" if ok else "found a problem — see Diagnostics")))
            threading.Thread(target=job, daemon=True).start()
        tk.Button(win, text="Run the self-test", command=self_test).pack(pady=6)

    def open_reports():
        win = tk.Toplevel(root)
        win.title("Crash & error reports")
        win.geometry("720x520")
        tk.Label(win, text="Reports stay on this computer. They are never sent anywhere.",
                 wraplength=680).pack(padx=10, pady=6, anchor="w")
        listing = tk.Listbox(win, font=("Consolas", 10))
        listing.pack(fill="both", expand=True, padx=10)
        items = {"rows": []}

        def refresh():
            listing.delete(0, "end")
            items["rows"] = reports.list_crash_reports()
            for r in items["rows"]:
                listing.insert("end", "%s   (%s)" % (
                    r["name"], time.strftime("%Y-%m-%d %H:%M", time.localtime(r["mtime"]))))
            if not items["rows"]:
                listing.insert("end", "No crash reports saved.")
        refresh()

        def selected():
            sel = listing.curselection()
            return items["rows"][sel[0]] if sel and items["rows"] else None

        def view():
            r = selected()
            if r:
                top2 = tk.Toplevel(win)
                top2.title(r["name"])
                t = tk.Text(top2, font=("Consolas", 10), wrap="word")
                t.pack(fill="both", expand=True)
                t.insert("1.0", reports.read_crash_report(r["path"]))

        btns = tk.Frame(win)
        btns.pack(pady=6)
        tk.Button(btns, text="Read", command=view).pack(side="left", padx=4)
        tk.Button(btns, text="Delete", command=lambda: (
            reports.delete_crash_report(selected()["path"]), refresh())
            if selected() else None).pack(side="left", padx=4)
        tk.Button(btns, text="Open Downloads folder",
                  command=lambda: os.startfile(reports.downloads_dir())
                  if hasattr(os, "startfile") else None).pack(side="left", padx=4)

    def open_help():
        win = tk.Toplevel(root)
        win.title("Help — House Cameras")
        win.geometry("640x460")
        t = tk.Text(win, font=("Segoe UI", 11), wrap="word")
        t.pack(fill="both", expand=True, padx=10, pady=10)
        t.insert("1.0",
                 "Watching a camera\n"
                 "• The grid shows all cameras. Double-click one to see it big; "
                 "“All cameras” brings the grid back.\n"
                 "• Each picture is shown as large as its box allows, in its true "
                 "shape — never stretched or cropped.\n\n"
                 "Adding a camera\n"
                 "• “Find cameras” searches the home network four ways (ONVIF, the "
                 "HiP2P family search, Reolink, and a plain sweep) and lists what "
                 "answers. Pick one and add it — the app then tries, in order: the "
                 "camera's ONVIF settings, its family recipe, a library of common "
                 "stream addresses, and finally still pictures — and keeps the "
                 "first that actually shows a picture.\n"
                 "• Type the camera's password here, on this computer. It is kept "
                 "protected in the app's own settings and never leaves this PC.\n\n"
                 "A camera that cannot be added\n"
                 "• Some cameras only work through their maker's cloud app "
                 "(Ring, Blink, Wyze on its original software, Nest). Those offer "
                 "nothing on the home network to view, so no app can show them "
                 "directly. If a camera offers RTSP, ONVIF or a local stream of "
                 "any kind, this app will find a way to show it.\n\n"
                 "Problems\n"
                 "• Diagnostics shows each camera's state and the age of its last "
                 "picture, and has a self-test that needs no cameras at all.\n"
                 "• If the app ever crashes, a plain-language report is saved in "
                 "your Downloads folder and listed under Reports. Reports are "
                 "never sent anywhere.\n\n"
                 "Updating\n"
                 "• The app checks for a new version about once a day and shows a "
                 "small note here. Nothing ever installs unless you tap Update.\n")
        t.configure(state="disabled")

    def edit_camera(cam=None):
        is_new = cam is None
        cam = cam or Camera(name="", host="", family="generic")
        win = tk.Toplevel(root)
        win.title("Add a camera" if is_new else "Camera settings")
        win.geometry("440x520")
        fields = {}

        def row(label, key, initial, show=None, widget="entry"):
            tk.Label(win, text=label).pack(anchor="w", padx=12, pady=(8, 0))
            if widget == "combo":
                var = tk.StringVar(value=initial)
                ttk.Combobox(win, textvariable=var, state="readonly",
                             values=sorted(TEMPLATES.keys())).pack(fill="x", padx=12)
                fields[key] = var
            else:
                var = tk.StringVar(value=initial)
                tk.Entry(win, textvariable=var, show=show or "").pack(fill="x", padx=12)
                fields[key] = var
        row("Name", "name", cam.name)
        row("Network address (e.g. 192.168.1.50)", "host", cam.host)
        row("Camera family", "family", cam.family, widget="combo")
        row("Camera user name", "username", cam.credentials.username)
        row("Camera password (kept only on this PC)", "password",
            cam.credentials.password, show="•")
        row("Notes (where it is, what it watches)", "notes", cam.notes)
        enabled = tk.BooleanVar(value=cam.enabled)
        tk.Checkbutton(win, text="Show this camera", variable=enabled).pack(
            anchor="w", padx=12, pady=8)
        # Recording schedule (Leg 3): presets over the weekly grid;
        # a grid matching no preset is kept untouched unless changed.
        current = cam.record_schedule
        preset_now = ("Record always" if current == sched_mod.full_grid()
                      else "Record nights (6pm–6am)"
                      if current == sched_mod.nights_grid()
                      else "Never record" if current in ("", sched_mod.empty_grid())
                      else "Keep current schedule")
        tk.Label(win, text="Recording").pack(anchor="w", padx=12, pady=(8, 0))
        sched_var = tk.StringVar(value=preset_now)
        ttk.Combobox(win, textvariable=sched_var, state="readonly",
                     values=["Never record", "Record always",
                             "Record nights (6pm–6am)",
                             "Keep current schedule"]).pack(fill="x", padx=12)
        fields["schedule"] = sched_var
        apply_all = tk.BooleanVar(value=True)
        tk.Checkbutton(win, text="Use this user name and password for ALL cameras",
                       variable=apply_all).pack(anchor="w", padx=12)

        def save():
            cam.name = fields["name"].get().strip() or cam.name or "camera"
            cam.host = fields["host"].get().strip()
            cam.family = fields["family"].get()
            cam.credentials = Credentials(fields["username"].get().strip(),
                                          fields["password"].get())
            cam.notes = fields["notes"].get().strip()
            cam.enabled = enabled.get()
            choice = fields["schedule"].get()
            if choice == "Record always":
                cam.record_schedule = sched_mod.full_grid()
            elif choice == "Record nights (6pm–6am)":
                cam.record_schedule = sched_mod.nights_grid()
            elif choice == "Never record":
                cam.record_schedule = sched_mod.empty_grid()
            if apply_all.get() and cam.credentials.username:
                from cameracore.models import apply_credentials
                apply_credentials(cameras, cam.credentials)
            if is_new:
                cameras.append(cam)
            cam.main, cam.sub = cam.main.__class__(), cam.sub.__class__()
            store.save_cameras(cameras)
            supervisor.sync(cameras)
            apply_recorder()
            win.destroy()
            build_stage()
            if cam.enabled and cam.host:
                resolve_camera(cam)
        tk.Button(win, text="Save", command=save).pack(pady=6)

    def find_cameras():
        win = tk.Toplevel(root)
        win.title("Find cameras")
        win.geometry("680x440")
        status = tk.StringVar(value="Searching the home network — this takes a few seconds…")
        tk.Label(win, textvariable=status, wraplength=640).pack(padx=10, pady=8, anchor="w")
        listing = tk.Listbox(win, font=("Consolas", 10))
        listing.pack(fill="both", expand=True, padx=10)
        found = {"rows": []}

        def job():
            try:
                rows = discovery.discover()
            except Exception as exc:
                # Pack F F06: a discovery failure ends the dialog
                # with a plain message — never a stuck "Searching…".
                from cameracore.util import LOG as _LOG
                _LOG("Find cameras failed (%s)" % exc)
                root.after(0, lambda: status.set(
                    "The search failed — check the network connection "
                    "and try again. (%s)" % exc))
                return
            found["rows"] = rows

            def fill():
                listing.delete(0, "end")
                from cameracore.identity import mac_tail, tail_matches
                known = {c.host for c in cameras}
                for r in rows:
                    tag = ""
                    if r["host"] in known:
                        tag = " (already added)"
                    elif r.get("mac") and any(
                            tail_matches(r["mac"], c.mac)
                            for c in cameras if c.mac):
                        tag = " (already added — same camera, new address)"
                    ident = ""
                    if r.get("onvif_serial"):
                        ident = " · serial %s" % r["onvif_serial"]
                    elif r.get("mac"):
                        ident = " · identity tail %s" % mac_tail(r["mac"])
                    # Pack K F17: the sweep's port + method facts
                    # were collected and never shown — show them.
                    extra = ""
                    if r.get("open_ports"):
                        extra += " · ports %s" % ", ".join(
                            str(p) for p in r["open_ports"])
                    vias = [v for v in dict.fromkeys(
                        r.get("via_all") or [r.get("via", "")]) if v]
                    if vias:
                        extra += " · found by %s" % "+".join(vias)
                    listing.insert("end", "%s  %s%s  %s%s%s" % (
                        r["host"], r.get("family") or "unknown family", tag,
                        (r.get("detail") or "")[:60], ident, extra))
                status.set("Found %d device(s). Cameras that only work through a "
                           "maker's cloud app will not appear — they offer nothing "
                           "on the home network." % len(rows))
            root.after(0, fill)
        threading.Thread(target=job, daemon=True).start()

        def add_selected():
            sel = listing.curselection()
            if not sel:
                return
            r = found["rows"][sel[0]]
            cam = Camera(name="camera-%s" % r["host"].split(".")[-1],
                         host=r["host"], family=r.get("family") or "generic")
            # Identity the discovery reply carried becomes the new
            # record's anchor from birth (Leg 1) — never just an address.
            cam.mac = r.get("mac", "") or ""
            cam.onvif_serial = r.get("onvif_serial", "") or ""
            cam.onvif_port = int(r.get("onvif_port", 0) or 0)
            win.destroy()
            claim_camera(cam)

        def claim_camera(cam):
            """The claim step of the fresh-house flow (owner, Nov 22:
            discover → claim → prove → name, in plain words). The
            finder found a device; claiming names it and gives its
            login, and only then does the app prove it (the identity
            ladder runs right after) — an address alone is never
            trusted."""
            dlg = tk.Toplevel(root)
            dlg.title("Claim this camera")
            dlg.geometry("480x300")
            tk.Label(dlg, text="You found a camera at %s. Name it and "
                               "give its login — the app then proves it "
                               "really is this camera before trusting "
                               "the address." % cam.host,
                     wraplength=440).pack(padx=12, pady=(10, 4), anchor="w")
            tk.Label(dlg, text="Name (where it watches, e.g. Front door)"
                     ).pack(anchor="w", padx=12, pady=(8, 0))
            name_var = tk.StringVar(value=cam.name)
            tk.Entry(dlg, textvariable=name_var).pack(fill="x", padx=12)
            # Most houses use ONE login for every camera: prefill
            # from the first camera that has one (the shared login,
            # amendment 4's shape) — changed only when this camera
            # really is different.
            shared = next((c for c in cameras if c.credentials.username),
                          None)
            tk.Label(dlg, text="Camera user name").pack(
                anchor="w", padx=12, pady=(8, 0))
            user_var = tk.StringVar(
                value=shared.credentials.username if shared else "")
            tk.Entry(dlg, textvariable=user_var).pack(fill="x", padx=12)
            tk.Label(dlg, text="Camera password").pack(
                anchor="w", padx=12, pady=(8, 0))
            pass_var = tk.StringVar(
                value=shared.credentials.password if shared else "")
            tk.Entry(dlg, textvariable=pass_var, show="•").pack(
                fill="x", padx=12)
            if shared:
                tk.Label(dlg, text="Filled in from your other cameras — "
                                   "most houses use one login for all "
                                   "of them.", wraplength=440,
                         fg="#555").pack(padx=12, anchor="w")

            def finish():
                from cameracore.models import Credentials
                cam.name = name_var.get().strip() or cam.name
                cam.credentials = Credentials(user_var.get().strip(),
                                              pass_var.get())
                # S8 seat: the claim records HOW this camera was
                # set up, as data — the flow's step list is keyed
                # by setup class (SETUP_STEPS below), so a future
                # battery/PoE/behind-a-recorder class brings its
                # own steps without rewriting this flow. A camera
                # found on the LAN was set up the wired way.
                if not cam.setup_class:
                    cam.setup_class = "wired"
                cam.site_id = app_cfg.get("site_name", "") or "home"
                dlg.destroy()
                cameras.append(cam)
                store.save_cameras(cameras)
                supervisor.sync(cameras)
                apply_recorder()
                build_stage()
                resolve_camera(cam)

            row = tk.Frame(dlg)
            row.pack(pady=10)
            tk.Button(row, text="Add camera", command=finish).pack(
                side="left", padx=6)
            tk.Button(row, text="Cancel", command=dlg.destroy).pack(
                side="left", padx=6)
        tk.Button(win, text="Add the selected camera", command=add_selected).pack(pady=6)

    # -- app settings (Leg 5) --------------------------------------------
    def open_settings():
        win = tk.Toplevel(root)
        win.title("Settings — this computer")
        win.geometry("560x470")
        tk.Label(win, text="These settings belong to this computer only. "
                           "Camera user names and passwords live on each "
                           "camera, not here.",
                 wraplength=520).pack(padx=12, pady=(10, 2), anchor="w")
        tk.Label(win, text="Recording role for this computer").pack(
            anchor="w", padx=12, pady=(10, 0))
        role_var = tk.StringVar(value=app_cfg.get("recorder_role", "off"))
        ttk.Combobox(win, textvariable=role_var, state="readonly",
                     values=list(appsettings.ROLES)).pack(fill="x", padx=12)
        tk.Label(win, text="off = never records · primary = the house "
                           "recorder · secondary = records only while the "
                           "primary is off the network",
                 wraplength=520, fg="#555").pack(padx=12, anchor="w")
        tk.Label(win, text="Where recordings are kept (blank = the "
                           "largest disk on this computer)").pack(
            anchor="w", padx=12, pady=(10, 0))
        root_var = tk.StringVar(value=app_cfg.get("archive_root", ""))
        tk.Entry(win, textvariable=root_var).pack(fill="x", padx=12)
        tk.Label(win, text="Primary recorder's network address "
                           "(only used when this computer is secondary)").pack(
            anchor="w", padx=12, pady=(10, 0))
        host_var = tk.StringVar(value=app_cfg.get("primary_host", ""))
        tk.Entry(win, textvariable=host_var).pack(fill="x", padx=12)
        tk.Label(win, text="What this computer is actually using:",
                 font=("Segoe UI", 10, "bold")).pack(
            anchor="w", padx=12, pady=(14, 0))
        tk.Label(win, text="\n".join(appsettings.describe(app_cfg)),
                 justify="left", wraplength=520).pack(padx=12, anchor="w")

        def save():
            app_cfg["recorder_role"] = role_var.get()
            app_cfg["archive_root"] = root_var.get().strip()
            app_cfg["primary_host"] = host_var.get().strip()
            appsettings.save_settings(app_cfg)
            apply_recorder()
            win.destroy()
            status_var.set("Settings saved — %s." % "; ".join(
                "%s: %s" % (label, value)
                for label, value, _src in appsettings.effective(app_cfg)[:2]))
        tk.Button(win, text="Save", command=save).pack(pady=10)

    # -- updater ---------------------------------------------------------
    def check_updates(manual=False):
        def job():
            state = updater.load_state()
            if not manual and not updater.update_check_due(state):
                return
            try:
                release = updater.check_latest()
            except Exception as exc:
                # Pack F F16: an automatic check that fails is noted
                # once in the log and the status line — not silent.
                from cameracore.util import LOG as _LOG
                _LOG("Update check failed (%s) — will try again later."
                     % exc)
                if manual:
                    root.after(0, lambda: status_var.set("Could not check for updates."))
                else:
                    root.after(0, lambda: status_var.set(
                        "Update check failed — will try again later."))
                return
            updater.record_update_check(state)
            state = updater.load_state()
            if updater.update_notice_wanted(state, release["version"]):
                def offer():
                    update_btn.configure(
                        text="Version %s is available — tap to update" % release["version"],
                        command=lambda: apply_update(release))
                    update_btn.pack(side="right")
                root.after(0, offer)
            elif manual:
                root.after(0, lambda: status_var.set("You have the latest version."))
        threading.Thread(target=job, daemon=True).start()

    def apply_update(release):
        def job():
            import tempfile
            dest_dir = tempfile.mkdtemp(prefix="HouseCameras-update-")
            path, err = updater.download_update(release, dest_dir)
            if err:
                root.after(0, lambda: status_var.set("Update download failed: %s" % err))
                return
            ok, why = updater.verify_download(
                path, release["setup"]["size"], release["setup"]["sha256"])
            if not ok:
                root.after(0, lambda: status_var.set(
                    "Update was NOT installed — it failed its safety check (%s)." % why))
                return
            updater.dismiss_update_notice(updater.load_state(), release["version"])
            if hasattr(os, "startfile"):
                os.startfile(path)  # noqa: S606 — verified installer, user tapped
            root.after(0, lambda: status_var.set("Update downloaded — follow the installer."))
        threading.Thread(target=job, daemon=True).start()

    # -- buttons -----------------------------------------------------------
    buttons = tk.Frame(root)
    buttons.pack(fill="x", padx=8, pady=(0, 4))
    tk.Button(buttons, text="All cameras", command=show_grid).pack(side="left", padx=3)
    tk.Button(buttons, text="Find cameras", command=find_cameras).pack(side="left", padx=3)
    tk.Button(buttons, text="Add a camera", command=lambda: edit_camera()).pack(side="left", padx=3)
    tk.Button(buttons, text="Camera settings", command=lambda: (
        edit_camera(next((c for c in cameras if c.name == view_mode["single"]), cameras[0] if cameras else None))
        if cameras else None)).pack(side="left", padx=3)
    tk.Button(buttons, text="Diagnostics", command=open_diagnostics).pack(side="left", padx=3)
    tk.Button(buttons, text="Settings", command=open_settings).pack(side="left", padx=3)
    tk.Button(buttons, text="Reports", command=open_reports).pack(side="left", padx=3)
    tk.Button(buttons, text="Check for updates",
              command=lambda: check_updates(manual=True)).pack(side="left", padx=3)
    tk.Button(buttons, text="Help", command=open_help).pack(side="left", padx=3)

    supervisor.start()
    apply_recorder()

    def _on_close():
        if recorder_box["rec"] is not None:
            recorder_box["rec"].stop()
        supervisor.stop()
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", _on_close)

    build_stage()
    pump()
    if config_repaired:
        status_var.set("Your camera list had a problem and was repaired — "
                       "see Diagnostics. %d camera(s) configured."
                       % len([c for c in cameras if c.enabled]))
    else:
        status_var.set("Ready — %d camera(s) configured." % len([c for c in cameras if c.enabled]))
    run_identity_pass()
    threading.Thread(target=lambda: check_updates(manual=False), daemon=True).start()
    root.mainloop()


# S8 seat: the claim flow's steps, as DATA keyed by camera class —
# not one hard-coded path. A fresh house will meet classes this
# house hasn't (battery, PoE, behind-a-recorder); each brings its
# own step list here, and the flow reads the record's class.
SETUP_STEPS = {
    "wired": ["discover", "claim", "prove", "name"],
    "battery": ["discover", "claim", "prove", "name"],
    "poe": ["discover", "claim", "prove", "name"],
    "via-recorder": ["discover", "claim", "prove", "name"],
}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--version" in argv:
        print("%s %s" % (APP_NAME, APP_VERSION))
        return 0
    if "--self-test" in argv:
        from cameracore.selftest import run_self_test
        ok, lines = run_self_test()
        for line in lines:
            print(line)
        return 0 if ok else 1
    if "--headless" in argv:
        # No window, no tkinter: pulls + identity + recorder as a
        # service (cameracore/headless.py) — the recorder-machine
        # shape (Tiara, Nov 24).
        from cameracore.headless import run_headless
        return run_headless()
    launch_gui()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
