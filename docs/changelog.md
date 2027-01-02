# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **A tone when the radar is ready for the next shot (#474).** The IWR6843
  reads each capture back for several seconds and sees no swing until that
  ends. The UI now plays two low pips at that moment, after a shot and after
  a trigger rejected as not a shot, next to the unchanged rising chirp for a
  shot. The server sends a new `radar_ready` socket event when a capture's
  dump is complete; a readback that failed stays silent. Menu → Sounds turns
  both tones off for that device.
- **A setup manifest next to the IWR6843 dumps (#383).** Each session that
  saves dumps (`--debug`) writes `manifest_<session id>.json` into the dump
  folder: the tee and net tapes, the array depth, the radar and ball heights,
  the tilt and its source, the OPS243 firmware, the command line and the
  OpenFlight commit, plus copies of the calibration JSON and the cfg.
  `not_measured` lists the array depth and the tilt when they were defaults,
  and the kiosk warns about them at startup. What to record and send is in
  [Share your test data](iwr6843/test-sessions.md).
- **The IWR6843 antenna depth is added for you, and can be set for another
  radar front.** `--iwr6843-tee-m` and `--iwr6843-net-m` are now tapes from
  the enclosure front; the software adds the depth of the antenna array behind
  it. The depth comes from `--iwr6843-array-depth-m` (`--array-depth-m` on
  `calibrate.py`), else this board's calibration JSON (`array_depth_m`), else
  27 mm, the openflight-enclosure#12 radar front's CAD. It is checked to
  0-100 mm, logged at startup with its source, and kept in the session log
  beside the tape readings. See
  [Which radar front the defaults assume](iwr6843/mounting.md#which-radar-front-the-defaults-assume).
- **This board's IWR6843 calibration loads by default.** The kiosk and
  `calibrate.py` use `~/.config/openflight/iwr6843_calibration.json` when it
  exists, else the shipped reference; `--iwr6843-cal` / `--cal` still
  override. The kiosk logs which one it loaded.
- **Sounds can be turned off per device.** Menu → Sounds turns the tones off
  for that device, and a browser that holds audio back until the page is
  tapped says so. A tone that could not start within a second is dropped
  instead of sounding at the first tap.
- **Per-profile club visibility.** Each profile can now hide clubs it doesn't
  carry from the club picker, via a new clubs button (🏌) on its card in the
  Profiles panel. Pick which clubs show and save; the picker filters down to
  just those clubs for that profile, and empty club-family tabs are hidden.
  Existing profiles are unaffected until customized (all clubs remain
  visible by default). Backed by a new `enabled_clubs` key in the profile's
  existing open `settings` dict and a new `set_profile_clubs` socket event.
- **The OPS243 idles while OpenFlight is not running.** OpenFlight sends
  `PI` when it shuts down, so the radar stops sampling and powers its RF down
  (about 0.6 W instead of 1.5 W) instead of running until power is removed.
  `scripts/setup/install_ops_idle_service.sh` adds an optional boot service
  that idles it from power-up until OpenFlight first starts, and
  `scripts/setup/setup.sh` offers to install it. See
  [Idle While OpenFlight Is Not Running](setup/rolling-buffer.md#idle-while-openflight-is-not-running).
- **Session log keeps the OPS I/Q of rejected triggers.** A sound or OPS
  hardware trigger rejected as not a shot (no outbound speed) used to leave
  only its `trigger_event`; its samples now go to a `rejected_capture` entry,
  at most 200 per session (~10 MB), so false triggers and missed shots can be
  replayed. Cloud sync uploads them only in raw mode.
- **`scripts/setup/setup.sh` offers the low-battery shutdown.** Answering yes
  to the Geekworm X1202/X1206 question now also asks whether to install
  `openflight-battery-guard.service` (default yes). A failed Geekworm step,
  such as the taskbar package, warns instead of ending the setup run.
- **Optional low-battery shutdown for UPS builds.**
  `scripts/battery/install_battery_guard.sh` installs a systemd service that,
  when external power is offline and the battery is at or below 10% or 3.40 V
  for three readings 20 seconds apart, stops OpenFlight and powers the Pi off.
  It never acts on external power or when the battery or charger state is
  unreadable. Limits live in `/etc/default/openflight-battery-guard`; see
  [Low-Battery Shutdown](build/battery.md#low-battery-shutdown).
- **Phone-assisted IWR6843 tilt calibration.** A phone can send a stable
  accelerometer measurement with the BLE command
  `iwr6843_orientation_calibration` or `POST /api/calibration/iwr6843/orientation`
  (`GET` reads the current tilt). The Pi recomputes tilt and roll from the
  gravity vector, rejects unstable or inconsistent measurements, subtracts the
  enclosure LIS3DH pitch when it is enabled, applies the tilt immediately and
  saves it to `~/.config/openflight/iwr6843_phone_orientation.json`. At startup
  `--iwr6843-tilt-deg` wins over the saved phone calibration, which wins over
  the calibration JSON. This is the first BLE command that writes persisted
  configuration; see
  [Security and scope](ios-ble.md#security-and-scope).
- **Help Needed page** listing the testing and development work that would help
  most: the IWR6843 self-trigger, TrackMan 4 comparison sessions, cheaper
  OPS243 firmware updates, newer OPS firmware features, the new radar front,
  radome tests, automatic setup measurement, camera sensor fusion, the mobile
  app, the software (SQLite storage and the open profile, club and history
  PRs), and azimuth calibration; see
  [Help Needed](development/help-needed.md).
- **Current OmniPreSense notes checked into `docs/radar/`:** AN-010-AF (API,
  September 2026), AN-013-H (code update, November 2026, which adds a UART
  update for firmware older than 1.3.3) and AN-027-C (rolling buffer,
  September 2026). The older AN-010-AD and AN-027-A stay, since the code cites
  their page numbers. Plus a history page on the OPS243 internal trigger and
  firmware updates; see
  [OPS243 internal trigger and firmware updates](reference/ops243-firmware-history.md).

### Changed
- **IWR6843 tee and net distances are taped from the enclosure front.** If
  your start script holds `--iwr6843-tee-m` and `--iwr6843-net-m` with the
  27 mm antenna depth added by hand, as the mounting guide used to ask, take
  it off again: the software now adds it. The session log's
  `tee_slant_range_m` and `net_range_m` hold the tape readings, with the
  depth as `array_depth_m`. `scripts/iwr6843/replay.py` still takes ranges
  from the antenna.
- **OpenFlight requires Python 3.13 and the latest Raspberry Pi OS (Trixie).**
  Keep your OS updated. Setup and the kiosk's camera start stop on an older one.
- **Camera capture runs in its own process.** At high frame rates its per-frame
  callbacks no longer compete with the radar math for the Python GIL. The process
  is pinned with `--camera-cpu-core` (default `2,3`), restarts automatically after
  a crash, hang or failed start, and `--camera-in-process` keeps the old behavior.
- **Geekworm X120x setup uses Raspberry Pi's own overlay and taskbar.** On
  kernel 6.18.65 or later, `scripts/battery/geekworm/setup.sh` writes
  `dtoverlay=geekworm-x120x`, which also reports Charging/Discharging, and
  replaces the two generic overlays earlier versions wrote. On an older kernel
  it warns to `apt full-upgrade`; only the taskbar needs it. The stock `wfplug-batt` reads the
  battery from 1.12, so OpenFlight's patched taskbar package and its patch are
  removed.
- **OPS243 shots are handed over sooner.** The sound trigger returns an accepted
  capture at once and runs the post-dump clock sync and re-arm on a helper thread,
  about 1.35 s of serial work that no longer delays the shot.
- **Per-shot compute is faster with unchanged results.** Ballistics, OPS243 FFT
  windows and the multitaper fade search are batched or unrolled, and
  `scripts/analysis/bench_compute.py` times the compute path on the current
  machine.
- **The interactive setup can configure an OPS243 on the Pi GPIO UART.**
  Pass `--ops-port /dev/ttyAMA0` to `scripts/setup/setup.sh`; the selected
  device is used for both rolling-buffer setup and post-power-cycle verification.
- **Parts list: tools and a resistor kit.** A new "Tools You Need" section
  names the soldering iron (heat-set inserts and the one `R17` joint) and the
  long driver the case screws need. The `R17` row links a resistor kit, the
  OPS243 row gives its order code, and the battery note says to decide before
  assembling.
- **Parts list: the Raspberry Pi Touch Display 2 is the core display.** Its
  200 mm DSI ribbon and the female/male header jumpers are listed with it. The
  cheaper Hosyond 7" DSI panel is the alternative, with the screen front to print
  for each. The micro-USB cable row is gone (the IWR6843LEVM
  kit includes one), as are the internal-trigger programmer and the filament
  estimate. The IWR6843LEVM is now $172.
- **IWR6843 measuring guide:** the antenna center is shown on TI's antenna
  figure, a side and top diagram shows what each geometry argument measures,
  and a warning says the defaults come from the old enclosure and must be
  measured on your own unit; see
  [Mount, aim, and measure](iwr6843/mounting.md#measure-the-geometry)
  ([#339](https://github.com/open-flight/openflight/issues/339)).
- **"Moving the OPS243 from USB to the Pi GPIO UART" is now "Connecting the
  OPS243 to the Pi"**, with a note at the top for builds still on USB.
- **The OPS sound-trigger hardware test defaults to the Pi GPIO UART.**
  `scripts/hardware-test/test_sound_trigger.py` now uses `/dev/ttyAMA0`
  when `--port` is omitted. For USB, pass the device explicitly, for example
  `--port /dev/ttyACM0`.
- **Chromium fallback is reachable during Electron upgrades.** If `ui/dist`
  already exists, a missing Electron install no longer requires Node 22.12 and
  a successful `npm install` before the kiosk can start. Old Node or a failed
  install warns and continues to system Chromium. A missing UI still requires
  Node 22.12+ and a successful build.
- **First switch from Chromium to Electron resets browser-local UI state.**
  Electron persists its own session under `~/.config/openflight-ui` (Linux),
  not the system Chromium profile. Units, language, theme, pinned Live metric,
  and validation annotations in `localStorage` do not carry over. Export the
  Shots CSV on Chromium before switching. Profiles and shot logs are
  server-owned and unaffected. See
  [Electron Kiosk Shell](electron-kiosk-shell.md#browser-local-state-breaking-on-first-electron-launch).

### Fixed
- **The club picker closes on every screen once the club is chosen (#473).**
  With the UI open on the kiosk and in a browser, choosing the club on one
  left the opening picker over the Live view on the other until it was tapped
  there. A `club_changed` event for a club chosen just now (on a screen, a
  phone or the simulator) carries `selected: true`, and every connected screen
  closes its club picker on it. The club a screen is sent on connect is not a
  choice, so the picker still opens on every load.
- **Calculated spin is labeled estimated in simulator output.** Spin produced by
  `--calculated-spin` keeps its RPM value but no longer appears measured in the
  simulator badges or session-log provenance, including derived backspin and sidespin.
- **Camera analysis handles flickering lights.** Club analysis removes frame-to-frame
  lighting flicker first, by frame or by row, and the startup lighting check uses
  the brightest phase across several frames instead of one random frame.
- **The UI gets the current state when it connects, with python-socketio
  5.19.1 too.** The server broadcast that state from its connect handler, and
  that release no longer delivers a broadcast to a client whose connect handler
  is still running. On a fresh install the UI then got no simulator or battery
  status until the next update of each, and was not told that the server runs
  in mock or debug mode. The state is now addressed to the connecting client.
- **GSPro no longer shows unmeasured club fields as zero.** Shots send club speed,
  plus club path only when it was measured, instead of the full club schema with
  zero defaults.
- **Simulator output tags estimated launch angles as estimated.** When the
  server fills in a launch angle before the sim fan-out, the resolver tagged
  it, and the carry built on it, as measured. It now reads the angle's source,
  so the simulator badges, `sim_shot` event and `sim_send` log entries match
  the data.
- **Doc paths named from the Python package resolve again.** The K-LD7
  OPS-bin penalty warning, the cloud client and session-logger comments,
  and the two-ray module docstring pointed at flat `docs/*.md` files that
  moved in the docs restructure. A new test scans `src/openflight`,
  `scripts/`, `.github/`, and the top-level guides for `docs/…​.md`
  references and fails on any that do not exist.
- **`openflight-cloud` honors `--config`/`--log-dir` before the subcommand.**
  The subcommand's defaults overwrote options given before it, so
  `openflight-cloud --log-dir X push` scanned the default session directory.
  The server's session-end push uses that form, so with a custom `--log-dir`
  it looked in the wrong place.
- **Stale doc paths from the docs restructure.** The hardware-help issue
  template and the user-facing messages in `scripts/setup/setup.sh`,
  `setup_kld7_devices.sh`, `capture_kld7_radc.py`, `replay_spin_dechirp.py`,
  and `test_yolo_detection.py` still pointed at flat `docs/*.md` files
  (`raspberry-pi-setup`, `sound-trigger-wiring`, `kld7-troubleshooting`,
  `cloud-sync`, `spin-dechirp-replay`, `yolo-performance-tuning`) that
  moved into `docs/setup/`, `docs/build/`, `docs/legacy/`, `docs/using/`,
  and `docs/development/`.
- **Repository links point at the `open-flight` GitHub org.** The clone
  commands in README and CONTRIBUTING, the package metadata in
  `pyproject.toml`, the docs site config, the issue templates, and
  cross-links throughout `docs/` still used the pre-move
  `jewbetcha/openflight` URL and relied on GitHub's redirect.
- **The "no OPS243 radar found" error no longer suggests a flag the
  hardware-test scripts do not accept.** The hint named `--radar-port`,
  which only `start-kiosk.sh` understands; `test_rolling_buffer_persist.py`
  and friends take `--port`. The message is now tool-neutral. (#270)
- **A crash-looping boot service no longer kills the desktop kiosk.** Every
  launcher exit ran a `pkill` that matched the Electron binary path, so an
  `openflight.service` that failed at startup (for example because systemd's
  PATH hides `~/.local/bin/uv`) restarted every 5 s and killed whichever
  kiosk was on screen; Chromium then died with "GPU process isn't usable.
  Goodbye." `start-kiosk.sh` now launches the browser in its own process
  group and stops only that group (`scripts/kiosk-browser.sh`), refuses to
  start while another instance holds `/tmp/openflight-kiosk-<port>.lock`
  (exit 3, `OPENFLIGHT_KIOSK_LOCK_FILE` overrides the path), finds `uv` in
  `~/.local/bin` / `~/.cargo/bin` when PATH omits them, and prints the
  recovery hint to the terminal and journal. The unit file stops retrying
  after five failures in five minutes and never retries exit 3. Re-copy
  `scripts/setup/openflight.service` (or rerun `scripts/setup/setup.sh`) on
  existing Pis to pick up the unit changes.
- **Kiosk startup no longer rebuilds the UI after Electron has already launched.**
  `ensure_kiosk_ui` now runs before the splash browser. The helper is also
  stored with Unix line endings so a Windows checkout cannot make `ui/dist`
  look missing (a CR in the path) and run `npm install` over a live Electron
  GPU process.
- **On-screen keyboard for profile names.** Adding or renaming a profile on the
  Pi kiosk now shows a full-screen keyboard. Chromium in `--kiosk` mode does not
  surface a system keyboard, so the native text field was unusable on the
  touchscreen.
- **Clear-session confirmation is a modal again.** The overlay, scrim, and
  centered dialog styles were missing after the class-name rename, so at the
  800×480 kiosk size the prompt rendered as inline page content.
- **Attack angle no longer inflated by 1/cos(club path).** The camera club
  delivery divided vertical speed by the forward component alone instead of the
  full horizontal speed, overstating attack angle on any shot with club path.

### Added
- **Mock mode simulates the optional hardware phones react to.** So a Pi
  with no radar, UPS or camera can exercise every phone event: mock shots
  now report `shot_processing` `capturing` then `calculating` like the radar,
  `simulate_shot` with `{"fail": true}` reports `failed` without a shot,
  `--mock-enrichment-ms MS` sends mock shots provisional then final through the
  real enrichment pipeline (above the 20 s deadline they finalize as skipped),
  and `--battery mock` cycles `power_status` through every state. See
  [simulating hardware](ios-ble.md#simulating-hardware-on-a-pi-without-it).
- **Network shot stream and club API for phone apps, and catch-up after a
  reconnect.** `GET /api/shots/stream` sends the same schema 2 messages as BLE
  as Server-Sent Events: a stream opens with the current club, profiles and
  (with `--battery`) power status, then the session's shots, then live shots
  and events, with a heartbeat every 15 s. It needs no flag and accepts up to
  eight clients (`503` beyond that). `GET`/`POST /api/club` reads and sets the
  club through the same server operation as the kiosk and BLE, and club
  changes are broadcast on the stream too. A reconnecting phone names the
  newest shot it has (`last_event_id` in BLE `hello`, or `Last-Event-ID` on the
  stream) and is sent that shot again plus every later current-session shot,
  oldest first, up to 100; replays are the exact bytes sent live, and cleared
  or deleted shots are never replayed. Shots deleted on the kiosk while the
  phone was away are sent first, as `shot_deleted` events, and a shot taken
  during a BLE catch-up no longer pushes a missed shot out of the delivery
  queue. `hello` advertises the `shot_catch_up` and `deletion_catch_up`
  features, and the stream names the same list in an `OpenFlight-Features`
  header, so phone apps can tell an older Pi apart. See
  [phone app connection](ios-ble.md#catch-up-after-a-reconnect).
- **Bluetooth LE connection for phone apps.** `--ble` (with the optional `ble`
  extra, `bless==0.3.0` on Linux) advertises one GATT service with a shot and a
  control characteristic, speaking schema version 2; without BlueZ or the
  extra, `--ble` logs that Bluetooth is unavailable and the server carries on.
  Shots carry `event_id`, `shot_number`, profile, `carry_range`,
  `spin_source`, `launch_angle_confidence`, `final` and `enrichment`;
  hardware-enriched shots arrive twice, provisional then final, with one
  `event_id`. Phones also get `club_changed`, `profiles`, `power_status`,
  `shot_processing`, `session_cleared` and `shot_deleted` events, and can
  `get_club`, `set_club`, `get_profiles`, `set_active_profile` and
  `get_power_status` through the same server functions Socket.IO uses. BLE is
  unauthenticated, so it is read-and-select only: clearing sessions, deleting
  shots and editing profiles stay on the kiosk. Every club change (kiosk,
  phone, simulator) is broadcast over Socket.IO and BLE. `hello` reports the
  schema, features and characteristics. New
  `scripts/setup/configure_bluetooth.sh` (offered by `setup.sh`) sets
  `Client = false` under `[GATT]` in `/etc/bluetooth/main.conf`, which stops
  iPhones being asked to pair every 30 s. `start-kiosk.sh --ble` syncs the
  `ble` extra and `setup.sh` installs it. Tests run the real publisher against
  a loopback fake of Bless/BlueZ, and `tests/fixtures/ble_goldens/` holds
  framed hex goldens for client test suites
  (`scripts/ble/generate_goldens.py`). See
  [phone app connection](ios-ble.md). Behaviour changes: Socket.IO `set_club`
  now ignores `unknown` and a missing club (it used to fall back to driver),
  and a failed Socket.IO shot emit no longer stops BLE and simulator delivery.
- **Electron kiosk shell.** `scripts/start-kiosk.sh` now opens the UI in a pinned
  Electron window (`electron@44`) instead of whichever system browser happens to
  be installed. Chromium remains a fallback if Electron is not installed (including
  when Node is older than 22.12 or `npm install` fails and `ui/dist` already
  exists). Installing Electron needs **Node.js 22.12 or newer**. See
  [Electron Kiosk Shell](electron-kiosk-shell.md).
- **PAR-TEE connector.** `"type": "partee"` in `config/sim.json` streams shots
  to the [PAR-TEE](https://playpartee.com) iPhone app over OpenConnect V1 on the
  phone's Wi-Fi address (port 921 by default). Same shared codec as GSPro and
  OpenGolfSim; the header pill and "Sent to" panel read PAR-TEE.
- **Profiles replace players.** Shots are now attributed to a server-owned profile
  (a person *or* a place) with a stable id, persisted to
  `~/.config/openflight/profiles.json` (override with `OPENFLIGHT_PROFILES_PATH`
  or `--profiles-path`). Profiles can be renamed without orphaning their shots.
  Removing a profile is refused while it still has session rows. The socket
  exposes a single authoritative `profiles` snapshot plus
  `set_active_profile` / `add_profile` / `rename_profile` / `remove_profile`.
  Breaking: `set_player` / `player_changed` are gone, `Shot.player_name` is replaced
  by `profile_id` + `profile_name`, and existing browser-local player rosters are
  discarded.
- **Automatic OV9281 exposure control.** High-speed camera capture now measures
  the impact area every five seconds, restores the last known-good setting at
  startup, and selects a shutter/gain combination that preserves club contrast
  without excessive clipping or motion blur. Large lighting changes re-enter
  fast convergence while smaller changes require confirmation. Camera-derived
  shot analysis is withheld when lighting is unsuitable, but radar processing
  and shot display continue normally with an operator-facing lighting warning.
- **Instrument-panel kiosk UI.** The dashboard is a tabbed shell (Live, Stats,
  Shots, Camera, Profiles, Debug) instead of the previous stacked shot and stats
  views. Tap a Live metric to pin it top-left while keeping all ten metrics
  visible. The footer logo opens units, dark/light theme, language, simulator,
  and ball-detection status; a persistent footer power button opens the shutdown
  confirmation. Club (or training implement) selection is a Live header action.
  See the [UI README](https://github.com/open-flight/openflight/blob/main/ui/README.md).
- **Kiosk languages.** English, Spanish, French, and Portuguese. Choice is
  stored in `localStorage` (`openflight.locale:v1`).
- **Dark and light themes.** Toggle in the footer menu; stored as
  `openflight.theme` (default dark).
- **Synchronized OV9281 high-speed camera capture.** OpenFlight can now retain
  pre- and post-impact camera frames from the shared sound trigger, align them
  with OPS243 and IWR6843 captures, and use camera-assisted or camera-only
  fallbacks for horizontal launch, club path, and angle of attack. The Camera
  tab adds live alignment, crop, orientation, and lighting controls while the
  rolling buffer remains armed. See [OV9281 Camera](camera/README.md).
- **On-demand camera shot replay.** Camera-backed shots can open a 60 FPS
  slow-motion impact player from Live or Shots, with touch controls, scrubbing,
  and a trigger-frame impact marker. MP4 conversion starts only after a manual
  Replay selection, caches the result beside the raw capture, and reports
  retryable preparation or playback failures without affecting shot results.
- **Opt-in OPS243 internal hardware trigger.** `--trigger hardware` configures
  the radar's internal speed trigger with 25 mph, magnitude 25, and the tested
  `S#6` split at 30 ksps. Captures are parsed and the radar is re-armed with
  `PA` after each dump. The existing sound-trigger default and
  `--sound-pre-trigger` behavior are unchanged. Hardware mode requires and
  validates OPS243-A firmware v1.3.2 or newer in the 1.3 release train;
  firmware v1.3.1 is rejected because of a vendor data-sequence bug. See
  [OPS243 Internal Hardware Trigger](hardware-trigger.md).
- **Battery and external-power status for Raspberry Pi UPS boards.** OpenFlight
  can now display charging state and battery percentage, issue dismissible 20%
  and 10% warnings while discharging, and record throttled power telemetry in
  session logs. Enable the initial Geekworm X1202/X1206 provider with
  `--battery geekworm`; monitoring remains disabled when no provider is
  selected. The accompanying Pi setup installs native Linux power-supply
  telemetry and optional taskbar capacity support without enabling automatic
  shutdown or charging control. See [Battery Monitoring](using/battery.md).
- **System Prerequisites:** Documented missing binary dependencies (`swig`, `liblgpio-dev`, `python3-dev`) required prior to executing `./scripts/setup/setup.sh`.
- **Environment Reload Guidance:** Added instructions for reloading terminal environment variables (`source ~/.bashrc`) when installed dependencies or scripts (`setup.sh`, `start-kiosk.sh`) are not recognized in the current terminal session.
- **Configurable IWR6843 capture compression.** One firmware image can now
  switch at runtime between the recommended 24-frame, 3 ms, 53-bin IQ16
  profile and an advanced 36-frame, 2 ms, 32-bin IQ8 profile. Both retain the
  same 72 ms shot movie and all 3 TX x 4 RX channels. Per-frame range windows,
  timing, and IQ8 scales are carried in the dump so offline and live processing
  use the actual capture geometry. The dense profile uses a sparse scale
  preview to sustain the 2 ms HWA rearm budget and exposes missed frames,
  overruns, and clipped components through firmware `stats`.
- **OPS243 over the Raspberry Pi GPIO UART.** The radar can now run on the J3
  header instead of USB, which frees the Pi's USB power budget for the TI angle
  radar. Baud is the real wire rate on that transport and the factory default of
  19,200 would stretch a 40.6KB dump to 21 seconds, so the driver probes for the
  rate the board is actually using and raises it to 230,400 (`I5`), bringing a
  dump down to ~1.8 seconds. Every dump timeout now scales with the negotiated
  rate, so a link that settles low runs slowly instead of truncating captures.
  Pass `--radar-port /dev/ttyAMA0` (and optionally `--ops-baud`); USB behaviour
  is unchanged. `diagnose.py --ops-port` adds a preflight for the three
  UART-only failures that all look like an unresponsive radar — missing device
  node, a login console holding the port, and the OPS USB cable still plugged in
  (which silences the UART). See
  [Moving the OPS243 from USB to the Pi GPIO UART](build/ops243-uart.md).
- **Flash IWR6843 firmware directly from a Raspberry Pi.** Contributors no
  longer need an Intel Mac, UniFlash, or TI Cloud Agent for routine firmware
  updates. The guided terminal workflow verifies the image hash, offers a
  non-destructive bootloader probe, erases the existing image, transfers the
  replacement in acknowledged chunks, and requires the radar's ROM bootloader
  to verify the completed image. The current IWR6843LEVM still requires its
  physical flash-mode switch and reset button.
- **Experimental three-transmitter capture for horizontal launch direction.**
  The TX2 firmware variant captures all three transmitters while retaining the
  TX1/TX3 vertical array, giving the offline and live pipelines the antenna
  diversity needed to begin measuring left/right start direction.
- **On-chip range snapshots for smaller IWR6843 shot captures.** The radar uses
  its hardware accelerator and EDMA to retain 53 selected complex range-FFT
  bins in moving early, middle, and late windows instead of every raw ADC
  sample. The production ring keeps 18 frames at 4 ms spacing in a 549,542-byte
  dump while preserving vertical and horizontal processing inputs.
- **`--kld7` now delivers the full launch-angle pipeline by default.** Enabling
  the K-LD7 radars turns on the **two-ray multipath vertical launch-angle
  estimator** (per-frame demodulation that separates the ball from its floor
  reflection to recover true elevation instead of averaging across the
  multipath) plus the **ball-speed cosine correction** (OPS radial → true
  speed). Each shot is graded into a tour-derived Tier-1/Tier-2 confidence with
  a tour-average boost for suppressed reads; measurements that clear the
  physics guard but trip a soft consistency guard are shown as **marginal
  (one-dot) confidence** rather than silently replaced by the club estimate.
  Far-net flights are de-aliased past the FSK range wrap (`--net-distance`).
- `--kld7-mount-tilt` is **required** with `--kld7` (measure with a phone
  inclinometer — no safe default). `--kld7-angle-offset` defaults to the
  calibrated `1.5`.
- `--calculated-spin` (opt-in, off by default): replaces radar spin with the
  kinematic estimate `170·v·sin(LA)^1.2`; the measured value is retained in
  `spin_rpm_measured` for scoring.
- `--kld7-vertical-raw` test mode surfaces the raw radar angle for every shot
  (all display guards bypassed).
- **Club path from the IWR6843's pre-impact frames.** `Shot.club_path_deg` has
  been wired end to end since the K-LD7 era but unpopulated since that radar
  was deprecated. It now comes from the six pre-impact frames the L3-dump
  firmware already retains. The estimator fits `x(t)` and `y(t)` in Cartesian
  coordinates and reports `path = atan2(v_y, v_x)`; absolute azimuth enters
  additively rather than cancelling out, so a constant per-element phase error
  from the shipped array calibration (measured on a different board) shifts
  the reported path by a constant rather than the estimator itself — which is
  what `--iwr6843-azimuth-offset-deg` is for. Measured on a first-principles
  fixture across ±12°, absolute error grows with angle (0.034° at 4° to
  0.303° at −12°, roughly symmetric), so it separates deliberate in-to-out
  from out-to-in swings but does not support degree-level claims. Ships
  experimental; validate with `scripts/iwr6843/club_path_report.py` before
  trusting it.

### Changed
- Club physics and simulation defaults now lives in one immutable registry
- Core server, session logging, kiosk startup, and UI code now share canonical
  shot/session helpers and omit redundant compatibility paths.
- Session JSONL format version is now 2 after consolidating trigger and shot
  entries and removing obsolete entry types.
- Display mode (`/display`) now uses the same metric cards and theme tokens as
  the kiosk Live view.
- The vertical estimator is now a fixed cascade (two_ray → geometry →
  single-frame geometry → naive); it is no longer user-selectable. Launch-angle
  source and confidence semantics changed accordingly.

### Removed
- Deprecated integrated-camera detection, obsolete K-LD7 experiment/replay
  tooling, unused session-log writers, and their redundant tests and controls.
- `--kld7-vertical-estimator` (estimator is a fixed cascade), `--kld7-geometry`
  (kiosk preset), and `--ball-speed-cosine-correction` (folded into `--kld7`).
  `--kld7-bypass-vertical-gate` renamed to `--kld7-vertical-raw`.

### Fixed
- Kiosk startup no longer exits when the optional Alloy service is unavailable,
  and it rebuilds the UI bundle before launching the server.
- **Graceful IWR6843 shutdown.** Kiosk shutdown now asks the server to finish
  hardware cleanup before escalating to process signals. An active TI dump is
  allowed to complete, capture firmware is stopped and verified inactive, and
  the serial port is then closed. This prevents an interrupted L3 transfer or
  failed GPIO setup from leaving the radar unresponsive on the next startup.
- **Raspberry Pi 5 & OS Compatibility:** Updated UART configuration documentation to support Debian Bookworm and Raspberry Pi 5 hardware using `dtparam=uart0=on` alongside legacy `enable_uart=1`.
- **UART Diagnostic Commands:** Simplified UART verification instructions in `docs/iwr6843/README.md` and `docs/ops243-uart-migration.md` using `grep -E` to check for both legacy and modern device-tree parameters simultaneously across config paths.
- Session logging: serialize all access to the session JSONL file with a
  lock. The `log_*` methods are called concurrently from the OPS243
  capture thread, the K-LD7 stream thread, and Flask-SocketIO handlers;
  without synchronization, large entries (e.g. `rolling_buffer_capture`
  with 2×4096 samples) could interleave and corrupt JSONL lines, and a
  write could race `end_session()` closing the file (`AttributeError` /
  `ValueError: I/O operation on closed file`). Corrupt lines break the
  offline replay tooling that depends on these logs.
- IWR6843 runtime: the ball-estimate call passed a hardcoded
  `tdm_sign_policy="positive"` instead of the runtime's configurable field
  (the club-path fallback already honored the field, and offline replay
  plumbs a caller-supplied policy end to end). Any non-default policy
  silently produced different live-vs-replay answers for the same capture.
  Live behavior with the default is unchanged.
- **GPIO startup on a Raspberry Pi 5.** Anything using the sound-trigger GPIO —
  the IWR6843 capture monitor and the GPIO sound trigger — died with
  `BadPinFactory: Unable to load any default pin factory!`. The cause is
  upstream: gpiozero 2.0.1.post2 (the latest release) calls `os.path.exists`
  in its lgpio chip auto-detection without importing `os`, and that code path
  only runs on a Pi 5, so gpiozero swallows the `NameError` and every remaining
  backend then fails for its own reason. OpenFlight now selects the lgpio
  factory itself with an explicit gpiochip, which skips the broken branch.
  `OPENFLIGHT_GPIO_CHIP` overrides the chip if a kernel update renumbers the
  header. Note that `GPIOZERO_PIN_FACTORY=lgpio` was never a workaround — it
  forces the same failing call.
- IWR6843 range-snapshot capture now freezes only at a completed ring boundary
  and correctly rearms the HWA/EDMA chain, preventing partial or one-shot-only
  captures during repeated shots.
- K-LD7 tracker: shots could silently lose their launch angle when the
  stream thread appended a frame while the shot path iterated the ring
  buffer (`snapshot_buffer` / `_radc_frames_for_extraction`). CPython
  raises `RuntimeError: deque mutated during iteration` for this, and
  the server's broad K-LD7 exception handler swallowed it, so the shot
  was reported without an angle and no error was visible. Buffer reads
  now copy under a lock; appends and resets take the same lock.
- **One collapsed channel no longer drags the launch angle down.** The vertical
  estimator averaged its two channel estimates unweighted. On a 0.229 m, 5.5°
  mount the `two8` channel collapsed to about 0° on five of six shots while
  `four4_path_tdm` read 15.3–22.0°, so five 7-irons that actually launched near
  17° were reported at 7–9°, each stamped with 0.95 confidence while
  `component_std_deg` sat at 8–10° in the log. Across a seven-shot session the
  plain mean read 10.9° with one channel collapsed; channel selection recovers
  18.3°. Channels that disagree beyond 8° now resolve to the better-supported
  one with reduced confidence; channels that agree are still averaged.
- **Launch-angle confidence is derived instead of hardcoded.** Both the vertical
  and horizontal angles reported a constant 0.95. The horizontal case computed
  HLCMF-v0 coherence, logged it, and then discarded it in favour of the
  constant, so five estimates whose own channels disagreed by 8–10° were
  presented as high confidence. Vertical confidence now follows channel
  agreement and corroboration, horizontal follows coherence, and `spin_axis_deg`
  gates on the horizontal leg rather than appearing the moment club path exists.
- **Track-span floor relaxed from 18 ms to 15 ms, and the span is now logged.**
  Recovers usable captures — one range session went from 6/7 accepted at a
  10.9° mean to 7/7 at 18.3°, and the 18 ms → 15 ms change is what recovered
  the seventh shot. The span is now recorded, since it was the gate rejecting
  most shots and was invisible without an offline replay.
- **A channel that measured nothing can no longer win the channel selection.**
  Objective curvature scored 0 both when a channel's minimum was genuinely
  flat and when its minimum sat on the edge of the −5° to 45° search grid —
  two different things, since an edge minimum means the true angle lies
  outside the searched range and a real launch above 45° pins a perfectly
  healthy channel there. Curvature now returns "no measurement" for an edge
  minimum, and such a channel takes no part in selection, in the spread
  comparison, or in the reported `component_std_deg`. When the channels
  disagree and none has positive curvature — all flat, all off-grid, or
  unscored — the shot is rejected as `rejected_no_conditioned_channel`
  instead of returning whichever channel came first in the dictionary, which
  was `two8`, the one that collapses.
- **The `fast_*` estimates no longer veto corroboration they cannot win.** All
  five components fed the agreement comparison while only the two channel
  models could be selected, so one `fast_*` outlier pushed the spread past
  the 8° gate and cut two channels agreeing to 0.4° down to a single channel
  flagged as uncorroborated and derated. They are diagnostic-only: still
  logged in `components_deg`, now excluded from the selection decision and
  from `component_std_deg`. Affects raw-ADC captures only — range-snapshot
  captures never computed the fast-time models.

### Known Limitations

Deferred pending a session paired with a reference instrument. See
[the IWR6843 operator guide](iwr6843/calibration.md#launch-angle-estimator-limitations).

- **The calibration tilt sweep cannot recommend a tilt.** It minimises
  `component_std_deg`, which is monotonic in tilt across the swept window, so
  its minimum lands on a window edge instead of the mount angle: on the
  2026-07-25 session, with the mount measured at 5.5°, a ±3° sweep returned
  2.5° on two shots and 8.5° on two others. Set tilt by physical measurement.
- **The curvature criterion is not scale-normalised.** `four4_path_tdm`'s
  objective range is 2–4× larger than `two8`'s, so most of the "3.7–10.7×
  sharper" margin is model scale — on one shot the true margin is 1.14×. It is
  validated as a degeneracy detector, not an accuracy ranker, and it is
  one-sided: a collapsed `four4_path_tdm` would likely still win.
- **Selecting is worse than averaging when both channels are healthy but
  disagree.** Monte Carlo at 6° of noise: 4.26° RMS averaging against 5.79°
  selecting, 7.93° on the disagreeing subset. The 8° gate's justification is a
  gap between one shot at 4.59° and six at 15.9–20.2°, from a single session,
  club, geometry and tilt.

### Changed
- Spin detection: drop the autocorrelation override branch. The autocorr
  peak inside the envelope search region often lands at minimum lag
  (~12000 RPM / upper rail) by spectral coincidence, which previously
  flipped legitimate mid-range FFT seam picks to the upper rail and got
  them rejected as bandpass-shoulder noise. The autocorr fallback still
  *confirms* the FFT pick when the two agree within 10%; disagreements
  are now logged for diagnostics but never replace the FFT result.
- Spin detection: lower `SPIN_SNR_MIN` from 3.0 → 2.5 so marginal but
  real seam tones are reported at low confidence instead of dropped.

### Added
- `scripts/analysis/replay_club_speed.py`: offline replay of a proposed
  MEDIAN club-speed picker against any session log. Builds the same
  candidate set the production picker uses, applies a 30 % magnitude
  floor, and reports the median speed for each `rolling_buffer_capture`
  alongside the originally logged (magnitude-pick) value, with smash
  factors as a physical sanity check. The script is exploratory and
  does not change production behaviour — it lets us inspect what a
  median-based picker would have produced before committing to a code
  change.
- `scripts/analysis/plot_spin_debug.py`: 4-panel diagnostic for a single
  `rolling_buffer_capture` (speed timeline, raw I/Q, bandpass envelope,
  envelope FFT spectrum) to inspect what the spin algorithm saw and why
  it accepted or rejected a shot.
- K-LD7 shot-correlation analysis workflow and theory writeup
  - `scripts/analyze_kld7.py --pair-shots` for offline club-to-ball pairing on `.pkl` captures
  - `docs/kld7-ball-detection-theory.md` with capture findings and detection rationale
- Persistent rolling buffer mode workaround for OPS243-A HOST_INT pin bug (per OmniPreSense)
  - `persist_rolling_buffer_mode()` method saves settings to flash memory
  - `test_rolling_buffer_persist.py` script for one-time radar setup and verification
  - Rolling buffer + sound trigger is now the default operating mode
- Grafana Alloy integration for shipping session logs to Grafana Cloud Loki
  - Setup script (`scripts/setup_alloy.sh`) and config (`config/alloy.alloy`)
  - Auto-starts with `start-kiosk.sh` when credentials are configured
  - Observability documentation with LogQL query examples
- Launch angle estimation from club type and ball speed (fallback when camera unavailable)
- Tunable Hough circle detection with all 5 parameters as CLI args (`--hough-param1`, `--hough-param2`, `--hough-min-radius`, `--hough-max-radius`, `--hough-min-dist`)
- Interactive `--tune` mode in `test_launch_angle.py` with live OpenCV trackbar sliders
- Mock mode now simulates realistic spin and launch angle data (TrackMan-based per-club averages)
- Sound trigger wiring guide with MOSFET circuit design (`docs/sound-trigger-wiring.md`)
- Camera integration with real-time ball detection in UI
- Ball detection indicator in header (shows detection status)
- Camera tab with live MJPEG stream and detection overlay
- Hough circle transform as default ball detector (replaces YOLO dependency)
- ByteTrack object tracking for persistent ball identification
- Club speed detection and smash factor calculation
- Rolling buffer mode for experimental spin rate detection
- Session logging to JSONL files (`~/openflight_sessions/`)
- I/Q streaming mode with FFT and 2D CFAR noise rejection
- `--mode rolling-buffer` flag for spin detection
- `--session-location` and `--log-dir` flags for session logging
- Roboflow API integration as optional detection backend
- YOLO performance tuning documentation for Raspberry Pi
- ONNX model export support for faster inference
- Threaded camera capture for improved FPS
- Rolling buffer spin detection documentation

### Changed
- K-LD7 launch-angle processing now uses OPS243 impact timestamps for live correlation
- K-LD7 ball-burst selection now prefers coherent far-target paths instead of averaging all far PDAT detections
- Live K-LD7 vertical launch angles now fall back to the existing club-and-speed estimate when the radar result is an obvious false positive
- Spin detection improved: Hann windowing, zero-padding to 256 points, band-limited search
- All shot metrics (spin, launch angle, club speed, carry) always shown in UI
- Shot logging unified — all metrics in single `shot_detected` entry
- Shot `mode` and `readings_data` are now proper dataclass fields (no more monkey-patching)
- Session logging enabled in mock mode for testing Alloy integration
- Default ball detection uses Hough circles instead of YOLO (no ML model required)
- Camera enabled by default in kiosk mode (use `--no-camera` to disable)
- Dropped Python 3.9 support (requires >=3.10)
- Updated Raspberry Pi setup guide with camera UI and observability instructions

## [0.2.0] - 2024-12-01

### Added
- Web UI with React frontend and Flask-SocketIO backend
- Real-time shot display with ball speed, carry distance, smash factor
- Session statistics view with per-club filtering
- Shot history with pagination
- Debug panel for radar tuning and raw readings
- Mock mode for development without hardware
- Kiosk mode script for Raspberry Pi deployment
- Systemd service for auto-start on boot
- Camera module for launch angle detection (experimental)
- Camera-based ball tracking for launch angle
- Club type selection (Driver through PW)

### Changed
- Migrated from CDM324/HB100 radar to OPS243-A
- Improved carry distance estimation model

## [0.1.0] - 2024-10-01

### Added
- Initial OPS243-A radar driver
- Basic launch monitor with shot detection
- CLI interface for monitoring shots
- Python API for integration
- Carry distance estimation based on ball speed

[Unreleased]: https://github.com/open-flight/openflight/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/open-flight/openflight/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/open-flight/openflight/releases/tag/v0.1.0
