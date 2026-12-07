# X-Haptic Bridge: Rust + native UI migration plan

Branch: `rust-native` (started from `feat/ui-modernization` @ 25af353).
The Python toolkit 2.x on `feat/ui-modernization` / `main` stays the supported
version until the Rust build passes every acceptance gate below on real hardware.

## Goals

| | Python 2.0.1 (today) | Rust target |
|---|---|---|
| Install size | 53 MB (Setup 18 MB) | < 10 MB (Setup < 5 MB) |
| RAM, dashboard open | ~220 MB + WebView2 (several hundred MB) | < 30 MB |
| RAM, tray only (bridge running) | ~60–100 MB (Python processes) | < 15 MB |
| Runtime dependency | WebView2 | none (Win32 only) |

## Why this is safe

* **Separate branch, separate binaries.** Nothing on `feat/ui-modernization` changes. The
  Rust build uses a new folder name during testing, so both can be installed side by side.
* **Byte-for-byte parity tests.** The USB/IP server and the haptics pipeline are
  ported against recorded traffic: the same input frames must produce the same
  USB/IP replies and motor values as the Python implementation (golden files
  generated from the Python code).
* **Memory safety.** Rust has no buffer overflows or use-after-free in safe code. `unsafe`
  is confined to the Win32 FFI wrappers (one module per API), reviewed separately.
* **Same external contracts.** `app.ini`, `motor_config.json`, the settings JSON,
  scheduled-task name, mutex name and log file names stay identical, so users can
  switch versions without losing settings.

## Architecture

```
xhaptic.exe            one process, two parts
 ├─ ui/                plain Win32: native controls + GDI double-buffered drawing (decided in phase 0)
 ├─ tray/              Shell_NotifyIcon, menu, notifications
 ├─ service/           bridge state machine (start/stop/restart, watchdogs, hot-plug)
 ├─ usbip/             USB/IP server: virtual APEX 6 Pro (port of usbip_apex6.py)
 ├─ haptics/           0x57 frame decode, gains, XInput writer (engine_xinput.py),
 │                     K5 writer (k5_writer.py), input mirror (xinput_bridge.py)
 ├─ system/            requirements scan, installer jobs, USB/IP client control,
 │                     device names (devnames), diagnostics, logs, auto-start, updater
 └─ ffi/               the only `unsafe` code: cfgmgr32, setupapi, xinput1_4, winmm,
                       hub IOCTLs, ShellExecute, Task Scheduler COM
```

One process instead of three (dashboard + server.exe + k5_writer.exe): the server and
the writers become threads with a supervisor that restarts them on panic, so a
crash in the UI can never stop the bridge and vice versa.

## Scope decision (2026-12-07)

**Ported to Rust: only the code of this project.** Third-party components stay as they are: the
Fix & Install wizard downloads them from their official sources, and the app only runs and controls them.

| Component | Owner | Rust edition |
|---|---|---|
| Dashboard host, tray, service, installer logic, updater (`panel_web.py`, `toolkit/`) | this project | ported (phase 4/5) |
| Bridge server: `usbip_apex6.py`, `engine_xinput.py`, `xinput_bridge.py`, `k5_writer.py`, `trig_force.py`, `trig_rattle.py` (~4.1 k lines) | this project | **ported (phase 2/3)**, user decision: one Rust app, no Python server |
| Hot-plug watcher, engine waveform reader (`hotplug_core.py`, `engine_wave.py`) | this project | ported (phase 4/5) |
| Flydigi xHaptics Engine 5.0.2.12 | Flydigi | **not ported**: installed separately, started and stopped by the app |
| USB/IP Win2 0.9.8.1 (client + driver) | vadimgrn/usbip-win2 | **not ported**: installed separately, `usbip.exe` is called by the app |

Phase 2 order (each step checked against golden files produced by the Python code):

1. Pure logic: 0x57 frame decode, reply frames (GetInfo, versions, 0x53 echo, 0xA1–A4), USB descriptors,
   trigger envelopes (`trig_force`, `trig_rattle`), gains.
2. USB/IP server: TCP 127.0.0.1:3241, device list / import, URB submit and unlink, control and interrupt
   transfers, IN-queue releaser; same `stats.log` / `diag.log` / `srv_out.log` lines so the service,
   keep-alive and dashboard keep working.
3. Outputs: XInput writer (slot tracking, gains, mute), K5 writer (Windows HID API instead of hidapi),
   input mirror.
4. Side-by-side switch: the service can run either `server.exe` (Python) or the Rust server, so both can be
   compared on hardware before the Python server is dropped.

**Step 1 done (2026-12-07):** `rust/xh-core/src/server/` (`cfg`, `proto`, `dsp`, `trig`) matches the Python
code on every golden case in `rust/xh-core/tests/golden/server_pure.json`: all descriptors, APEX/v2.1 frames,
a 0xA3/0xA4 config-RAM session, K5 trigger frames, level curves, 7 config variants x 400 `0x57` packets
(2,800 decodes with exact equality, including the transient latch and the PCEN front end), the force and rattle
trigger renderers (600 steps each, 2 variants) and the stats.log line. Notes for exact parity: Python `round()`
rounds ties to even (`round_ties_even` in Rust), `**` is `powf`, and float `sum()` is plain left-to-right
addition in Python 3.11 (the version the release is built with; 3.12+ uses compensated summation).
Regenerate the golden file with `python rust/golden/gen_golden.py <python-checkout> rust/xh-core/tests/golden/server_pure.json`.

## Phases and acceptance gates

| Phase | Scope | Gate (must pass before the next phase) |
|---|---|---|
| 0. Toolchain & spike | Install rustup + MSVC Build Tools; choose UI toolkit (egui vs raw Win32) with a 1-window prototype: memory, startup time, DPI, dark/light | Prototype < 30 MB RAM, < 300 ms start |
| 1. Core library | config/settings/app.ini parsing, logs, XInput FFI, devnames, polling rate, circularity | Unit tests ported from `tests/` pass; same results on this PC as Python |
| 2. USB/IP server | Port `usbip_apex6.py` (descriptors, URB handling, 0x57/0xA1–A4 commands, CFG_RAM, stats.log) | Golden-file parity with the Python server; Space Station sees the APEX 6 Pro; engine sends 0x57 frames |
| 3. Haptics output | XInput writer (VID/PID slot tracking, gains, mute), K5 writer, input mirror, frame guard + hot-plug | Legacy `test_*` suites re-expressed as Rust tests; vibration verified on hardware (wired + Bluetooth) |
| 4. Service | Bridge state machine, watchdogs, quick re-attach, ghost-node cleanup, VHCI dedupe | 2-hour soak test: no leaks, no missed re-attach |
| 5. API parity | Port every panel_web.py API the dashboard calls (64) to Rust | Every page works with the Rust backend; screenshots reviewed by the user |
| 6. Packaging | Inno Setup (same AppId, upgrade from Python 2.x keeps settings), portable zip, in-app updater | Upgrade + uninstall tested on a clean Windows VM and on the second laptop |
| 7. Release | `toolkit-v3.0.0` | User sign-off |

## Decision update (2026-12-07): option A, Rust backend + existing HTML UI

The user preferred the look of the current dashboard. A native GDI UI looked too plain, so
the **ui/ folder is kept unchanged** and hosted by Rust in WebView2 (`wry` + `tao` + `tray-icon`).

* `window.pywebview.api` is provided by a shim. Each call goes over IPC to `api::dispatch`
  on a worker thread, with the same names, arguments and JSON as panel_web.py.
* **WebView2 exists only while the window is open.** Close (X) hides the window to the tray and
  drops the WebView; reopening (tray or a second launch) recreates it.
* Priority: a **fast and reliable bridge start** in the Rust service (phase 4 moves
  before the UI pages, since the UI already exists).

Measured on the development PC (release build):

| | window open | in the tray |
|---|---|---|
| host process | 22.5 MB | 24 MB working set, **4.3 MB private** |
| incl. WebView2 | ~350–430 MB (7 processes) | **no WebView2 processes** |
| exe | 0.67 MB | |
| window visible after | 158 ms | |

API status: app_info, settings, overview (live bridge pipeline), bridge_start/stop/restart/status/reload,
confirm_working, set_mute, controller_select, relaunch_admin (UAC, `--elevated --start`), controllers (scan,
live, motor test, polling rate, circularity), open_url, sound settings, window/exit (exit stops the bridge
first). Every other call answers "not available yet in the Rust preview build".

## Phase 4 (bridge service), first part (2026-12-07)

`rust/xh-core/src/bridge.rs` ports toolkit/bridge.py, including the same preflight checks, the same
"detach only our own USB/IP port" rule, engine ownership and cleanup after a failed start.
Until the USB/IP server itself is ported (phase 2), it drives the existing server: `server.exe` next to
the app, or the one of the installed Python toolkit (found through its uninstall key). The bridge folder
(app.ini, motor_config.json, logs) is that server's folder, so both versions share one configuration.

Start-time changes (each one keeps the Python behaviour as its fallback):

| Step | Python 2.0.x | Rust |
|---|---|---|
| wait for the server listener | poll every 0.5 s | poll every 50 ms |
| remove ghost device nodes | one `pnputil` process per node | in-process `CM_Uninstall_DevNode` (pnputil as fallback) |
| settle before attach | always 1 s | only when something was detached or removed |
| engine device discovery | fixed 12 s | ends when the engine's route-sync (`0x53 REQ`) appears in diag.log; 12 s stays the upper bound |
| verify the virtual device | poll every 0.5 s | poll every 100 ms |
| keep-alive right after start | could re-attach 2 s after start because of an old stats.log | 25 s grace period |

Logs from this PC (Python 2.0.1, engine already running): the engine sent its first `0x53` **1 s** after
the first attach, but the Python start waited the full 12 s. Expected gain: about 10 s per start when the
engine is already running.

Server processes run in a Windows job object, so Stop ends the server and its writer process together.
Service events go to `%LOCALAPPDATA%\X-Haptic-Bridge\xhaptic.log`. To try the service without the dashboard:
`cargo run --release -p xh-core --example bridge_probe -- cycle` (elevated prompt; run it from the repository root).

Still to port in phase 4: hot-plug reload (hotplug_core.py), auto-start task, tray notifications, ghost-device
cleanup and requirements on the dashboard pages.

## Phase 0 result (2026-12-07)

Same prototype (controller list, live sticks/triggers, circularity, polling rate) built twice
and measured on the development PC (release build, LTO, `opt-level = "z"`):

| | egui 0.38 + OpenGL (glow) | **Win32 + GDI** |
|---|---|---|
| exe size | 3.7 MB | **0.21 MB** |
| window visible after | 178 ms | **97 ms** |
| working set | 146 MB | **14 MB** |
| private memory | 244 MB | **2.4 MB** |
| CPU at 60 fps redraw | ~13 % of a core | ~5 % of a core |

egui's memory is almost entirely the GPU's OpenGL driver, so it fails the gate.
**Decision: plain Win32 + GDI.** Native buttons, lists and edits, with custom-drawn panels
(sticks, plots, pipeline) in a dark/light theme. Next UI work: dark title bar (DWM),
sidebar navigation, per-page layout, EN/ID strings, and redraw only when the input changes
(to bring idle CPU close to 0).

Core library so far (`rust/xh-core`): XInput FFI (state, CapabilitiesEx ids, vibration),
controller names (`compose`, same results as Python), polling rate and circularity, with
unit tests mirroring `tests/test_controller_tools.py`.

## Risks

* **USB/IP server port is the riskiest part** (2.3 k lines of protocol code tuned on
  hardware). Mitigation: golden files + keeping the Python `server.exe` usable from the
  Rust UI until phase 2 passes (the Rust UI can drive either server).
* **UI parity**: a native UI will look simpler than the HTML dashboard (no CSS). Agree on
  screens in phase 0/5 before building all pages.
* **Antivirus heuristics** on new unsigned Rust binaries: same as today (not code-signed);
  publish SHA256SUMS.

## Not changing

Upstream protocol behaviour, engine version pin (xHaptics Engine 5.0.2.12), USB/IP Win2 as
the client, and the fact that third-party binaries are never bundled.
