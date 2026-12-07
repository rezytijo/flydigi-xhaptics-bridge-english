# X-Haptic Bridge — Rust edition (work in progress)

This branch (`rust-native`) holds the **Rust** codebase of X-Haptic Bridge. It is a port of the
Python toolkit, which lives on branch
[`feat/ui-modernization`](https://github.com/rezytijo/flydigi-xhaptics-bridge-english/tree/feat/ui-modernization).

> **Status: preview.** The dashboard, tray, Controllers page and the bridge service
> (Start / Stop / Restart, keep-alive, engine watchdog) run on Rust. The USB/IP server and the haptics
> pipeline are still being ported, so the service drives the `server.exe` of an installed
> X-Haptic Bridge Toolkit 2.x. **For everyday use, install the Python release (Setup 2.0.x)** until
> this edition reaches feature parity. The plan and
> acceptance gates are in [`docs/RUST_MIGRATION.md`](docs/RUST_MIGRATION.md).

## Why Rust

| | Python 2.0.1 | Rust preview |
|---|---|---|
| App binary | 53 MB bundle | 0.67 MB |
| Window visible after | several seconds | ~160 ms |
| Sitting in the tray | ~220 MB + WebView2 | ~24 MB, WebView2 closed |

The UI is the same HTML dashboard (`ui/`), hosted in WebView2. The WebView only exists while
the window is open.

## Layout

```
rust/
  xh-core/     core library: XInput FFI, controller names, polling rate, circularity, settings,
               bridge service (bridge.rs), USB/IP client, engine control, keep-alive, Win32 helpers
               server/: port of the bridge server (descriptors, frames, 0x57 decode, triggers)
  golden/      generator of the golden files that check the port against the Python code
  xhaptic/     the app: window + WebView2 (wry/tao), tray, single instance, API bridge (api.rs)
ui/            dashboard (HTML/JS/CSS), shared with the Python edition
assets/        icons
docs/          migration plan and protocol references (architecture, trigger protocol, calibration)
```

The dashboard calls `window.pywebview.api.<name>(...)`. A small shim in `xhaptic/src/main.rs`
forwards each call to `xhaptic/src/api.rs`, with the same names and JSON as the Python
`panel_web.py`, so `ui/` runs unchanged. Calls that are not ported yet answer *"not available
yet in the Rust preview build"*.

## Build

Requirements: Windows 10/11 x64, [Rust](https://rustup.rs) (stable, MSVC toolchain) and the
Visual Studio Build Tools with the C++ workload. WebView2 Runtime is part of Windows 11.

```bat
cd rust
cargo test
cargo build --release
target\release\xhaptic.exe            :: --page controllers  opens a page, --tray  starts hidden
```

Set `XHAPTIC_DEBUG=1` to enable the WebView developer tools.

Bridge service without the dashboard (from an **elevated** prompt, repository root):

```bat
rust\target\release\examples\bridge_probe.exe          :: status
rust\target\release\examples\bridge_probe.exe cycle    :: start, report each step with timings, stop
```

Build it with `cargo build --release -p xh-core --example bridge_probe`. Starting the bridge needs
administrator rights; the dashboard offers *Restart as Administrator* when needed.

## License

MIT (see [LICENSE](LICENSE)). Not affiliated with Flydigi.
