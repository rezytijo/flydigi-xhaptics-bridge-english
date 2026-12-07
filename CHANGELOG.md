# Changelog

## 2.0.1

### Fixed
- **Rumble went to the virtual APEX 6 Pro after a bridge or audio restart.** The bridge's own virtual APEX 6 Pro (37D7:2502) is also an XInput slot, and slot numbers change across restarts and reconnects. The output controller is now tracked by its **VID/PID** instead of a slot number, and the virtual device is never used as the output.
  - This covers the bridge server, the dashboard, the requirements scan, diagnostics and the input mirror.
  - Existing slot-only selections are upgraded automatically the next time the dashboard starts.
- **Space Station shows the APEX 6 Pro as Disconnected after a restart or reconnect.** The page keeps a handle to the previous virtual device. The dashboard now reminds you to refresh the page (F5) whenever the bridge enters Running, and the Controllers page explains this.

- **Unused virtual-device entries piled up in Windows.** The virtual APEX 6 Pro gets a new random serial on every bridge start (deliberate upstream: it makes the engine start a clean session), so Windows kept about 9 hidden device nodes per session. The existing clean-up never worked because it passed an invalid device ID. Disconnected nodes of the virtual device (37D7:2502 only, never the attached one) are now removed on Stop and, a few at a time, during re-attach. **Tools → Diagnostics → Clean Up Unused Devices** removes them all, and Diagnostics shows the count.

- **Blank dashboard window.** A text string in the language file had an unescaped apostrophe, so none of the dashboard's scripts loaded. A test now checks that every UI script parses.
- **The window did not appear when the app was opened.** *Start minimized* also hid the window when you opened the app yourself. It now applies only to automatic launches (Auto Startup at sign-in). Opening the app yourself always shows the window.
- **A permanent warning on Requirements.** The badge kept the result of the first scan, so a controller that was off at that moment stayed a warning for the whole session. The controller row is now re-checked live. A controller that is simply off or asleep is shown as *Info* instead of a warning, and turns OK as soon as you switch it on.

- **A red dot next to Requirements and an "update available" badge that never went away.** Badges and buttons ignored the `hidden` attribute, so an empty red badge, the green Settings badge and the *Download and Install* button were always visible. The update check itself was correct. Settings now also says when the installed version is newer than the latest release.
- **"No audio" and an orange "Check" on XInput Backend.** When the Flydigi Engine hears no sound it stops sending frames, and the dashboard then blamed the output backend. *XInput Backend* is now flagged only when writes fail or the controller is gone. After about 25 s of *No audio*, the Overview shows what to check on that computer: X-Haptics activation (needed once per computer), the Windows default output device, mute or exclusive mode, and restarting the bridge. It has buttons for Space Station and Windows Sound settings.

### Changed
- The dashboard's own minimize and close buttons are removed. Use the normal Windows title bar: **X** keeps the app running in the tray (default; see Settings → Window and tray), and **Exit** in the tray menu quits completely.

### Added
- **Real controller names.** The Controllers page shows the brand and model reported by the device itself (for example *FANTECH WGP13*, *GuliKit KingKong 2 Pro*, *8BitDo Gamepad*). They come from the USB manufacturer/product strings or the Bluetooth name, with a vendor-ID table as backup. *Microsoft Gamepad* is used only when the controller names no brand.
- **Polling rate in the Input Tester.** **Measure Polling Rate** samples the controller for 3 s while you move a stick and shows the report rate (125 / 250 / 500 / 1000 Hz …) with the measured value.
- **Circularity test.** It records the outer edge of both sticks at about 1 kHz while you rotate them, draws the trace over a perfect circle and shows the average error and coverage.
- **In-app updates from GitHub.** Go to **Settings → Updates**.
  - The app checks this project's releases at startup and every 12 hours (you can turn this off) and shows a badge and a notification when a new version exists.
  - **Download and Install** downloads the Setup, verifies it against the release's `SHA256SUMS.txt` and installs it silently. The app closes and reopens by itself, and the bridge is restarted if it was running.
  - Portable copies get a link to the releases page instead.
- **Controllers → Flydigi Space Station card.** It has an *Open Space Station* button and a **Mirror my controller to the virtual APEX 6 Pro** switch (the `input_bridge` option, now switchable while the bridge runs). With it on, your buttons, sticks and triggers appear on the APEX 6 Pro, so Space Station's input tests react to your controller.


## 2.0.0 — X-Haptic Bridge Toolkit (UI/UX modernization + easy launcher)

### Added
- **X-Haptic-Bridge.exe easy launcher.** A double-click opens the dashboard: no PowerShell typing and no execution-policy changes. It is single-instance (a second launch focuses the open window) and elevates only when an action needs administrator rights.
- **New dashboard.** It has a sidebar, a header with bridge, controller and admin status chips, a dark/light theme and an English/Indonesian language toggle. Pages:
  - **Overview:** one primary action, 4 status cards and a 5-stage pipeline.
  - **Requirements:** a scan with a status, a detected value and a fix for each item.
  - **Fix & Install:** a 6-step wizard with real weighted progress and safe cancel. Downloads use pinned size and SHA-256 and are cached and resumable. Vendor installers run interactively.
  - **Bridge Control:** start, stop, restart and reload, with live metrics.
  - **Controllers:** physical and virtual pads are told apart, with a motor test, slot selection and a live gamepad tester.
  - **Haptics:** Soft, Balanced, Strong and Custom presets, strength and left/right motor gain, advanced parameters, and import/export/reset. Adaptive triggers are not presented as functional on XInput.
  - **Auto Startup:** a scheduled task that can be enabled only after a manual start has been confirmed working. It is disabled automatically after 3 consecutive failed auto-starts.
  - **Tools:** a grouped diagnostics report (copy/export) and a live log viewer with level filters, search, Chinese→English/Indonesian translation and clear-with-confirmation. Also a monitor chart.
  - **Settings** and **Uninstall:** uninstall is selective, and shared components (USB/IP, Flydigi Engine) are never preselected. A backup is taken first.
- **System tray.** Open, Start/Stop/Restart and controller status. Close-to-tray, and notifications that are de-duplicated and can be turned off per type.
- **Friendly errors.** Every failure shows a title, a plain explanation, a next step and the technical detail.
- **USB/IP Win2 (vadimgrn 0.9.8.x) support** is now the primary client. The legacy cezanne client is detected automatically.
- **Per-motor gains** for the XInput backend (`xi_left_gain`, `xi_right_gain`, 0–200 %).
- **Packaging:** a PyInstaller spec (one bundle with 3 exes), an Inno Setup installer (Program Files, upgrade/repair, uninstaller) and a portable zip. `build.py` produces all of them along with SHA256SUMS. Third-party binaries are never bundled.
- **Tests:** an automated pytest suite (`tests/`) for the toolkit and the bridge state machine. `run_tests.py` runs it together with all legacy suites.

- **Log copy tools.** Copy Shown Logs (respects the filters and search, with a header), Save to .txt and a copy button on every line. Copy buttons also on error *Technical details*, recent events and the install/uninstall logs.
- **New input tester.** A landscape gamepad diagram with analog trigger fill, an axes panel (stick plots, values from -1 to 1 and raw values, triggers) and B0–B15 button tiles in Gamepad API order.

### Fixed
- A USB/IP Win2 install whose program folder was deleted (registry entry and driver still present) was reported as OK. It is now detected as *files missing*, and Fix reinstalls it.
- Duplicate USB/IP Win2 host controllers (`ROOT\USBIP_WIN2\UDE`) made every attach fail with *Multiple instances of VHCI device interface found*. Requirements now detects them and Fix removes the extra one. This also runs automatically after any Win2 install or repair, and the bridge refuses to start until it is fixed.
- `[usbip] client error: [WinError 10054]` (the client hanging up) is shown as information instead of an error.
- Orphaned `server.exe` / `k5_writer.exe` processes, left behind when the dashboard is force-closed, are stopped when the dashboard starts and before an upgrade. Setup no longer asks to close the *virtual device server*.
- In the Program Files install, haptics changes can be saved without elevation.

### Changed
- `app.py` is now the toolkit entry point. The legacy Tk panel is still available with `--legacy-panel` and is used as a fallback when WebView2 is missing.
- `motor_config.json` writes are atomic and keep a pristine `motor_config.defaults.json` for Reset.

### Unchanged
- The bridge protocol, the server (`usbip_apex6.py`), the K5 writer and the frame/trigger pipelines. All legacy test suites still pass.
