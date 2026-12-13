"""Headless runtime — the package with no window (Nov 24, 2026).

Built for Tiara's recorder deployment: her box runs the package as
a service — no display, no tkinter (which is not even installed
there). ``house_cameras.py --headless`` wires exactly what the GUI
wires, minus the pixels:

- the shared pull supervisor (Leg 2 — one pull per camera, held,
  never parked);
- the event bus (liveness changes are events, as in the GUI);
- the identity pass (Leg 1 — at startup, then again whenever a
  camera stays unproven: prove by identity + a pulled frame,
  repoint only on proof);
- the ingest ladder for any camera whose record carries no stream
  source yet;
- the recorder (Leg 3) built from THIS machine's settings — role,
  archive root, primary host, recorder id, and the free-space
  FLOOR from the staged ``recorder_floor_gb`` setting, passed to
  the Recorder constructor explicitly. The floor is never the
  silent default on a deployment that staged its own (Tiara:
  4096 GB, her §4 quota).

What it deliberately does NOT do: open a window, prompt for
anything, or invent credentials. A camera whose login has not
been staged yet simply reports its honest state in the liveness
lines until the login exists and the service restarts.
"""
import signal
import threading
import time

from . import events, hold, ingest, liveness, recorder as recorder_mod
from . import reports, resolver, store
from . import settings as appsettings
from .util import LOG

STATUS_S = 60.0          # liveness lines to the log, once a minute
IDENTITY_RECHECK_S = 300.0   # re-prove while any camera is unproven


def want_source(cam, mode):
    """The app's main/sub choice — the same rule the GUI uses."""
    if mode == "main":
        return cam.main if cam.main.kind else cam.sub
    return cam.sub if cam.sub.kind else cam.main


class HeadlessRuntime:
    """The wired runtime, with injectable factories for tests.

    ``supervisor_factory(cameras)`` and ``recorder_factory(...)``
    default to the real PullSupervisor and Recorder; the bus is a
    real EventBus unless one is injected."""

    def __init__(self, cameras, settings, log=LOG,
                 supervisor_factory=None, recorder_factory=None,
                 bus=None):
        self.cameras = cameras
        self.settings = settings
        self.log = log
        self.supervisor = (supervisor_factory or
                           (lambda cams: hold.PullSupervisor(
                               cams, want_source, log=log)))(cameras)
        self.bus = bus or events.EventBus(
            path=events.default_path(store.data_dir()))
        self.identity_state = {}
        self.recorder = None
        role = settings.get("recorder_role", "off")
        if role != "off":
            root_dir = settings.get("archive_root", "") \
                or recorder_mod.default_archive_root()
            factory = recorder_factory or recorder_mod.Recorder
            self.recorder = factory(
                self.supervisor, cameras, root_dir, role=role,
                primary_host=settings.get("primary_host", ""),
                recorder_id=appsettings.recorder_id(settings),
                floor=appsettings.recorder_floor_bytes(settings),
                log=log)
        self._stop = threading.Event()
        self._thread = None
        self._resolving = set()
        self._bus_states = {}
        self._identity_running = False
        self._identity_last = 0.0

    # -- lifecycle ----------------------------------------------------
    def start(self):
        self.supervisor.start()
        if self.recorder is not None:
            self.recorder.start()
        for cam in self.cameras:
            if cam.enabled and cam.host and not (
                    want_source(cam, "sub").kind
                    or want_source(cam, "main").kind):
                self._ladder(cam)
        self._identity_pass()
        self._thread = threading.Thread(target=self._status_loop,
                                        daemon=True, name="headless")
        self._thread.start()
        self.log("Headless: running — %d camera(s), recorder %s."
                 % (len([c for c in self.cameras if c.enabled]),
                    self.settings.get("recorder_role", "off")))

    def stop(self):
        self._stop.set()
        if self.recorder is not None:
            self.recorder.stop()
        self.supervisor.stop()
        self.log("Headless: stopped.")

    # -- ingest ladder --------------------------------------------------
    def _ladder(self, cam):
        if cam.name in self._resolving:
            return
        self._resolving.add(cam.name)

        def job():
            try:
                main, sub, note = ingest.run_ladder(cam)
                if main.kind:
                    cam.main = main
                    if sub.kind:
                        cam.sub = sub
                    store.save_cameras(self.cameras)
                    self.supervisor.refresh(cam)
                    self.log("Headless: %s connected — %s"
                             % (cam.name, note))
                else:
                    self.log("Headless: %s: %s" % (cam.name, note))
            finally:
                self._resolving.discard(cam.name)

        threading.Thread(target=job, daemon=True,
                         name="ladder-%s" % cam.name).start()

    # -- identity pass ----------------------------------------------------
    def _identity_pass(self):
        if self._identity_running:
            return
        self._identity_running = True

        def job():
            before = {c.name: c.host for c in self.cameras}
            try:
                resolutions, _unclaimed = resolver.resolve_all(
                    self.cameras,
                    persist=lambda cams: store.save_cameras(cams))
                for res in resolutions:
                    self.identity_state[res.camera.name] = res
            except Exception as exc:  # a pass must not die quietly
                self.log("Headless: identity check failed (%s) — "
                         "will retry." % exc)
            finally:
                self._identity_running = False
                self._identity_last = time.time()
            moved = [c for c in self.cameras
                     if before.get(c.name) != c.host]
            for cam in moved:
                self.supervisor.refresh(cam)
                if not (want_source(cam, "sub").kind
                        or want_source(cam, "main").kind):
                    self._ladder(cam)
            proven = sum(1 for r in self.identity_state.values()
                         if r.outcome == "proven")
            total = len([c for c in self.cameras if c.enabled])
            self.log("Headless: identity check — %d of %d camera(s) "
                     "proven." % (proven, total))

        threading.Thread(target=job, daemon=True,
                         name="identity-pass").start()

    # -- status loop ------------------------------------------------------
    def _status_loop(self):
        while not self._stop.wait(STATUS_S):
            try:
                self._status_tick()
            except Exception as exc:  # the loop must not die quietly
                self.log("Headless: status tick failed (%s) — "
                         "continuing." % exc)

    def _status_tick(self):
        surface = liveness.LivenessSurface.take(
            self.cameras, self.supervisor, self.identity_state,
            self.recorder)
        for line in surface.render():
            self.log("Headless: %s" % line)
        for cam in self.cameras:
            if not cam.enabled:
                continue
            assessment = liveness.assess(cam, self.supervisor,
                                         self.identity_state,
                                         self.recorder)
            prev = self._bus_states.get(cam.name)
            if prev is not None and prev != assessment.state:
                self.bus.emit(cam.name, "liveness", source="viewer",
                              detail="%s → %s" % (prev, assessment.state))
            self._bus_states[cam.name] = assessment.state
        # A camera still unproven earns another identity pass —
        # at most one per recheck window, as in the GUI.
        now = time.time()
        any_unproven = any(
            self.supervisor.status(c.name)[0] != hold.LIVE
            for c in self.cameras if c.enabled)
        if (any_unproven and not self._identity_running
                and now - self._identity_last > IDENTITY_RECHECK_S):
            self._identity_pass()


def _stdout_log(message):
    """The headless log: the package's own LOG (in-memory tail for
    Diagnostics and crash reports) AND stdout — a service's journal
    is its only window, and a log nobody can read is a silent
    failure. The printed form is redacted exactly as LOG redacts.
    """
    from .util import redact
    LOG(message)
    print(redact(message), flush=True)


def run_headless(log=None):
    """Load this machine's cameras + settings and run until
    SIGINT/SIGTERM. Returns the process exit code."""
    log = log or _stdout_log
    reports.install_excepthook()
    cameras, config_repaired = store.load_cameras(log=log)
    app_cfg, cfg_repaired = appsettings.load_settings(log=log)
    if config_repaired:
        log("Headless: the camera list had a problem and was "
            "repaired — see the log above.")
    if cfg_repaired:
        log("Headless: the settings file had a problem and was "
            "repaired — running on the repaired values below.")
    for line in appsettings.describe(app_cfg):
        log("Headless: %s" % line)
    runtime = HeadlessRuntime(cameras, app_cfg, log=log)
    done = threading.Event()

    def _signal(signum, _frame):
        log("Headless: signal %d — stopping." % signum)
        done.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _signal)
        except (ValueError, OSError):
            pass    # not the main thread — the caller's loop owns it
    runtime.start()
    try:
        while not done.wait(0.5):
            pass
    finally:
        runtime.stop()
    return 0
