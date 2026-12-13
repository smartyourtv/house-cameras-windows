# House Cameras (Windows) — Design

Owner order: Sat 2026-10-24 16:30 PDT via main chat ("Make it so").
Spec source: `goals/kitt-van-voice-ai-build/hidden_files/house-camera-rewrite-requirements.md`
(§1 maximum diversity is the governing requirement), plus the HiP2P /
CamHi / Reolink dissections and the 2026-10-23 camera-stack audit.

## What it is

A Windows desktop app that views the house Wi-Fi cameras on the local
network — built to accept as wide a range of camera families as
possible, not fitted to today's fleet. First install target (later,
coordinated): the Dell laptop 192.168.40.100, replacing the vendor
HiP2P Client as the viewing seat. Windows-only; nothing lands on the
ThinkPad.

- Display name: **House Cameras** · exe `HouseCameras.exe` ·
  installer `HouseCameras-Setup.exe` · v1.0.0
- Repo: `smartyourtv/house-cameras-windows` (no credentials, no
  private data in the repo — cameras are configured on the machine)

## Architecture — one core, swappable family templates

Pattern borrowed from the approved DVR-hub design: a stable core, and
each camera family is a *template* behind it. Adding a family = adding
a template file entry, never a rewrite (spec §1.4).

```
house_cameras.py        Tkinter GUI: grid views, single view, add/edit
                        camera, diagnostics view, crash-report view
cameracore/
  models.py             Camera + Credentials (kept as separate objects,
                        per audit item 2: URLs are built, never stored)
  store.py              Config load/save in %LOCALAPPDATA%\HouseCameras,
                        self-repair (corrupt file -> .bad backup + safe
                        defaults, verified by re-read, logged)
  discovery.py          ONVIF WS-Discovery · HiP2P VSCP broadcast ·
                        Reolink identification · plain LAN sweep
  onvif.py              Minimal ONVIF client (SOAP + WS-UsernameToken)
  templates.py          Per-family stream/snapshot path templates:
                        hip2p, reolink, dahua, hikvision, foscam,
                        xmeye, tapo, generic
  paths.py              Generic RTSP known-path library for probing
  ingest.py             The ordered ladder (below); first verified
                        picture wins and is remembered per camera
  engine.py             Frame engine: one thread per camera, latest
                        frame buffer, reconnect with backoff, status
  reports.py            Crash/error reports (in-app + Downloads file)
  updater.py            GitHub release check, one notice per version,
                        hash-verified download, install only on tap
  selftest.py           Diagnostics data + one-tap self-test
```

### Discovery (§1.1) — all methods run, results merged
1. **ONVIF WS-Discovery** — SOAP Probe to 239.255.255.250:3702,
   parses ProbeMatches (device service URL + scopes).
2. **HiP2P-family VSCP LAN search** — UDP broadcast of the exact probe
   string recovered from the vendor SearchLib.dll (`SEARCH * HDS/1.0`);
   any reply is recorded as a HiP2P-family candidate. (Best-effort:
   the vendor binary's port set is not documented; replies are also
   caught opportunistically during the sweep. The fleet's reliable
   path is the sweep + RTSP template — see below.)
3. **Reolink identification** — hosts answering on TCP 9000 or the
   Reolink HTTP API (`/cgi-bin/api.cgi?cmd=GetDevInfo`) are tagged
   Reolink candidates.
4. **LAN sweep** — threaded connect scan of the local subnet on
   554/80/8000/8899/9000, RTSP `OPTIONS` + HTTP banner fingerprinting.
   Unknown hosts are *reported*, never interrogated beyond banners
   (spec §3, the .108 rule).

### Ingest ladder (§1.2) — in order, first verified picture wins
(a) **ONVIF** profiles → stream URI (main + sub).
(b) **Vendor template** for the identified family.
(c) **Generic RTSP** — known-path library probed automatically.
(d) **MJPEG stream**, else **HTTP JPEG snapshot polling** (last resort).
"Verified" means a frame actually decoded (or a JPEG actually
fetched and parsed) — never a port merely being open.

### Codecs (§1.3)
Decode via OpenCV's FFmpeg backend: **H.264, H.265/HEVC, MJPEG**.
(house-4's main stream is HEVC 2304×1296 — covered.)

### Honest limit (§1.5) — stated in the app, not papered over
Closed cloud-only cameras (Ring, Blink, stock Wyze, Nest) expose no
local stream and cannot be added. If discovery/ingest fails for a
device, the app says plainly that it offers no local stream we can
use, instead of promising a path that doesn't exist.

## Viewing
- Grids: All cameras, 4-up, single view. Each picture is drawn **as
  large as its box allows with its true shape kept — no stretch, no
  crop** (owner's standing camera rule; letterboxing accepted).
- Grid shows the sub-stream (lighter); single view uses the main
  stream. Per-camera status line: Live / Connecting / No signal,
  with the age of the last good frame (freshness, not process state).
- The shipped app starts with an **empty** camera list: no owner's
  addresses or house layout ever live in the repo. At install time a
  `fleet-seed.json` (same schema as the config, addresses + names
  only, still no credentials) is placed in the app's data folder on
  the target machine and adopted on first run — the acceptance fleet
  from the 2026-10-24 census (house-1…6 HiP2P + disabled house-7
  Reolink placeholder) is prepared that way, kept with the project
  files, never committed. Discovery is the normal path for everyone
  else.

## Credentials & security (from the 2026-10-23 audit)
- Entered **on the machine, in the app** — never in chat, never in
  the repo, never in this design.
- Stored as a separate credentials object, protected with Windows
  DPAPI (`CryptProtectData`, current-user scope) inside the local
  config file. Stream URLs are built in memory at connect time.
- **Never logged**: log lines and crash reports carry host + path
  only; URLs are redacted before any string reaches disk.
- Credentials are never put in a child-process command line (the
  engine is in-process OpenCV; there is no ffmpeg argv).

## Standing build laws — how each is met
- **One per-user `HouseCameras-Setup.exe`**: PyInstaller single-file +
  Inno Setup template (same proven packaging as Windows Health &
  Repair), built on GitHub Actions `windows-latest` — never faked
  from Linux. Start Menu + Desktop shortcut, uninstaller, no Python
  prerequisite. README documents SmartScreen "More info → Run anyway".
- **Diagnostics/status view + one-tap self-test**: engine versions,
  per-camera state, last-frame ages, config health, log tail; the
  self-test exercises config repair, discovery sockets, and the decode
  engine against a synthetic stream — no live camera needed.
- **Crash/error reports**: in-app viewer (list/read/share/delete) AND
  `HouseCameras-crash-<YYYYMMDD-HHMMSS>.txt` in Downloads, written
  synchronously at crash time. Never auto-uploaded.
- **Self-repair**: corrupt config → backup + defaults (verified);
  stale per-camera state → re-run the ingest ladder; dead engine
  thread → restart with backoff. Conservative, verified, logged.
- **Updater**: checks GitHub releases (24 h throttle), ONE subtle
  notice per version, user taps to apply; download verified by size +
  SHA-256 before launch. Never forced, never silent.
- **No on-screen keyboard** (there is none). Plain-language UI.

## Coordination & sequencing
- A sibling remote-viewing relay (Enterprise Security lane) verifies
  against the live cameras FIRST today. This app's on-camera
  acceptance runs AFTER that, coordinated through main — no live
  camera load from this lane until main clears it.
- The cameras' internet block flips only in the post-stack camera
  pass; this app being verified is one of its gates. The app itself
  is LAN-only by design, so the block does not affect it.
- v1 acceptance without live cameras: unit tests, self-test,
  synthetic-stream decode test, installer built on a real Windows
  runner and smoke-tested there (`--version`, `--self-test`).

## Recording — viewer + DVR, one total package (owner ruling 2026-11-06)

Owner ruling, 2026-11-06 (via Main Chat 2): recording is IN scope
for this app. House Cameras is viewer + DVR as ONE total package —
the app is part of Scout, and an install on any machine carries the
whole package, not a viewer-only subset. This reverses the v1 line
that put recording out of scope (marked as removed below).

- **Any install can record.** Which installs DO record is a
  per-install Settings choice (recorder on/off, default OFF).
  **Bill is this house's designated recorder (primary)** — Bill is
  the house's camera device. A ThinkPad/Scout install records if
  needed (secondary — while Bill is down, or for a specific need).
- **One-recorder discipline.** By house rule only one install is
  the active recorder at a time, so the fleet never silently
  records the same cameras three times over. The app's Status
  screen says plainly whether recording is ON on that machine.
- **Disk + retention are app settings** (a consequence named to
  the owner in the same exchange and accepted): storage folder,
  retention by days and/or a size cap with oldest footage deleted
  first, and a per-camera choice of what records. A full disk is
  a stated Status-screen state, never a silent stop.
- **Alongside what already exists** — stated plainly, not silently
  duplicated:
  - The ThinkPad streamer already pulls the camera streams to
    serve live frames to Scout / God's Eye. That is a frame
    service, not an archive; app recording does not replace it,
    and it does not replace app recording.
  - Bill already runs the vendor client. Any recording that
    client does is the vendor's own silo; the app's recording is
    the Scout-family record, under this app's settings, laid out
    the same on both platforms.
  - The standalone DVR on the LAN keeps its own recordings on
    its own disk. The app neither manages nor copies it; the
    app's DVR row (viewing that unit's feed via the laptop
    relay) is a viewing feature, separate from app recording.
- Sequencing: this amendment is paper only. No build before
  Nov 15 (schedule-lock; the owner has not overridden it).

## Automatic discovery (owner ruling 2026-11-06, second requirement)

Owner ruling, 2026-11-06 12:01 (via Main Chat 2), same amendment
as Recording above: the app finds its cameras BY ITSELF.

- The app scans the LAN for known cameras **at startup** and
  **whenever a tile loses its camera**, and shows what it found
  on its own — no button press, no typed addresses. (Today's
  build has discovery, but it runs only when told and never
  re-finds a moved camera — the direct cause of the Nov 6
  stale-address failure on this machine.)
- **Repointing only on identity proof** — a camera UID (ONVIF
  UUID / HiP2P UID), its MAC (including translated faces: behind
  a range extender a camera wears a translated MAC, and matching
  uses the surviving tail/alias forms), or a frame actually
  pulled from the candidate address. Never on address alone.
  A shared vendor banner is family evidence, not identity —
  sibling cameras run identical firmware (proven the hard way
  on the Android build, 2026-11-02).
- **Unknown devices are never auto-trusted.** A device that
  matches no known camera appears as found-but-unclaimed, for
  the user to add deliberately; it never silently takes a known
  camera's slot or credentials.
- **Setup as easy as possible, no calibration.** A user never
  types an address for a camera the app can find and prove;
  manual entry stays as the fallback for what discovery cannot
  prove. When a moved camera cannot be proven, the tile says so
  plainly and keeps the last address; scans, proofs used, and
  repoints are visible on the diagnostics/Status screen.

## View navigation — the way back is IN the app (owner ruling 2026-11-06, third requirement)

Owner ruling, 2026-11-06 12:13 (via Main Chat 2), joining the
recording + automatic-discovery amendment. Zooming into one
camera works today, but there is no clear way back to the
all-cameras wall; the owner wants the way back IN THE
APPLICATION — "not from you explaining… something simple."

- **The way in stays:** click a tile → single view.
- **The way back:** a plainly labeled **ALL CAMERAS** control,
  **always visible** in single view, **one click** back to the
  wall. The label is the words ALL CAMERAS — plain language,
  no icon-only mystery, nothing to be taught; a guest at the
  screen finds it without asking.
- Keyboard/remote equivalents stay as second ways back; the
  labeled control is the obvious one.
- Same amendment terms: paper only, build after Nov 15.

## Out of scope for v1
Recording/DVR — REMOVED from this list by the owner ruling of
2026-11-06 (see "Recording — viewer + DVR, one total package"
above). PTZ controls (templates reserve the fields), two-way
talk, remote (off-LAN) viewing — the relay lane owns remote viewing.
PPPP/PPCS LAN-direct leg: only if the queued ThinkPad-side test ever
proves the house cameras speak it (spec §3).
