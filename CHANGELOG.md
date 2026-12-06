# Changelog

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

### Changed
- `app.py` is now the toolkit entry point. The legacy Tk panel is still available with `--legacy-panel` and is used as a fallback when WebView2 is missing.
- `motor_config.json` writes are atomic and keep a pristine `motor_config.defaults.json` for Reset.

### Unchanged
- The bridge protocol, the server (`usbip_apex6.py`), the K5 writer and the frame/trigger pipelines. All legacy test suites still pass.
