//! Backend for the existing dashboard (ui/app.js). The page calls
//! `window.pywebview.api.<name>(...)`; the shim in main.rs forwards each call here.
//! Names, arguments and JSON shapes follow panel_web.py so the UI runs unchanged.

use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::{Arc, Mutex, OnceLock};
use xh_core::bridge::{self, Service, State};
use xh_core::{ffi, gamepad, names, settings, win};

pub const APP_NAME: &str = "X-Haptic Bridge Toolkit";

/// Work the main thread must do (window / process control).
pub enum MainAction {
    HideWindow,
    MinimizeWindow,
    Exit,
}

pub struct Ctx {
    pub app_dir: PathBuf,
    pub ui_dir: PathBuf,
}

pub fn ctx() -> &'static Ctx {
    static C: OnceLock<Ctx> = OnceLock::new();
    C.get_or_init(|| {
        let exe_dir = std::env::current_exe().ok().and_then(|p| p.parent().map(|d| d.to_path_buf())).unwrap_or_default();
        // Installed layout: ui\ next to the exe. Development: walk up to the repository root.
        let mut dir = exe_dir.clone();
        for _ in 0..5 {
            if dir.join("ui").join("index.html").is_file() {
                return Ctx { app_dir: dir.clone(), ui_dir: dir.join("ui") };
            }
            if !dir.pop() {
                break;
            }
        }
        Ctx { app_dir: exe_dir.clone(), ui_dir: exe_dir.join("ui") }
    })
}

/// The bridge service (one per process).
pub fn service() -> &'static Arc<Service> {
    static S: OnceLock<Arc<Service>> = OnceLock::new();
    S.get_or_init(|| Service::new(&ctx().app_dir))
}

/// Folder with app.ini, motor_config.json and the bridge logs.
fn bdir() -> &'static std::path::Path {
    &service().layout.dir
}

/// Stops the bridge before the app exits (same as the Python dashboard).
pub fn shutdown() {
    if matches!(service().state(), State::Running | State::Starting) {
        service().stop(true, true);
    }
}

fn ok(message: &str) -> Value {
    json!({"ok": true, "message": message})
}

fn not_yet(name: &str) -> Value {
    json!({"ok": false, "message": format!("'{name}' is not available yet in the Rust preview build.")})
}

fn is_admin() -> bool {
    win::is_admin()
}

fn shell_exec(verb: &str, target: &str, params: &str) -> bool {
    #[link(name = "shell32")]
    extern "system" {
        fn ShellExecuteW(h: *mut std::ffi::c_void, op: *const u16, file: *const u16, params: *const u16,
                         dir: *const u16, show: i32) -> isize;
    }
    let (op, file, par) = (ffi::wide(verb), ffi::wide(target), ffi::wide(params));
    // SAFETY: valid NUL-terminated UTF-16 strings; a null directory is allowed.
    unsafe { ShellExecuteW(std::ptr::null_mut(), op.as_ptr(), file.as_ptr(), par.as_ptr(), std::ptr::null(), 1) > 32 }
}

fn shell_open(target: &str) -> bool {
    shell_exec("open", target, "")
}

/// Restarts this app elevated (UAC); the new instance waits for this one to exit.
fn relaunch_admin(page: &str, then: &str) -> (Value, Option<MainAction>) {
    if is_admin() {
        return (ok("Already running as administrator"), None);
    }
    let exe = std::env::current_exe().map(|p| p.display().to_string()).unwrap_or_default();
    let mut params = "--elevated".to_string();
    if !page.is_empty() && page.chars().all(|c| c.is_ascii_alphanumeric() || c == '_') {
        params += &format!(" --page {page}");
    }
    if then == "start" {
        params += " --start";
    }
    if !shell_exec("runas", &exe, &params) {
        return (json!({"ok": false, "message": "The administrator request was cancelled."}), None);
    }
    (ok("Restarting as administrator…"), Some(MainAction::Exit))
}

const ALLOWED_URLS: &[&str] = &[
    "https://github.com/vadimgrn/usbip-win2",
    "https://space_station.flydigi.com/",
    "https://developer.microsoft.com/microsoft-edge/webview2/",
    "https://github.com/rezytijo/flydigi-xhaptics-bridge-english",
];

// ------------------------------------------------------------------ controllers
const BUTTONS: &[(u16, &str)] = &[
    (0x0001, "up"), (0x0002, "down"), (0x0004, "left"), (0x0008, "right"), (0x0010, "start"), (0x0020, "back"),
    (0x0040, "ls"), (0x0080, "rs"), (0x0100, "lb"), (0x0200, "rb"), (0x1000, "a"), (0x2000, "b"), (0x4000, "x"),
    (0x8000, "y"),
];

fn state_dict(slot: u32) -> Value {
    match ffi::xinput_state(slot) {
        None => json!({"slot": slot, "connected": false}),
        Some(s) => {
            let g = s.gamepad;
            let buttons: Vec<&str> = BUTTONS.iter().filter(|(b, _)| g.buttons & b != 0).map(|(_, n)| *n).collect();
            json!({"slot": slot, "connected": true, "packet": s.packet, "buttons": buttons,
                   "lt": g.left_trigger, "rt": g.right_trigger, "lx": g.thumb_lx, "ly": g.thumb_ly,
                   "rx": g.thumb_rx, "ry": g.thumb_ry})
        }
    }
}

fn subtype(code: u8) -> &'static str {
    match code {
        1 => "Gamepad", 2 => "Wheel", 3 => "Arcade stick", 4 => "Flight stick", 5 => "Dance pad", 6 => "Guitar",
        7 => "Guitar", 8 => "Drum kit", 11 => "Guitar", 19 => "Arcade pad", _ => "",
    }
}

fn effective_slot(cfg: &Value) -> i64 {
    xh_core::effective_slot(cfg)
}

fn controllers_scan() -> Value {
    let cfg = settings::load_cfg(bdir());
    let sel = effective_slot(&cfg);
    let pads: Vec<Value> = (0..4u32)
        .map(|slot| {
            let mut st = state_dict(slot);
            if st["connected"] != true {
                st["selected"] = json!(slot as i64 == sel);
                return st;
            }
            let ids = ffi::xinput_ids(slot);
            let is_virtual = ids.map(|(v, p, _)| (v, p)) == Some(xh_core::VIRTUAL_ID);
            let name = if is_virtual {
                "Virtual bridge device (APEX 6 Pro emulation)".to_string()
            } else {
                names::compose("", "", ids.map(|i| i.0))
            };
            let o = st.as_object_mut().unwrap();
            o.insert("selected".into(), json!(slot as i64 == sel));
            o.insert("kind".into(), json!(if is_virtual { "virtual" } else { "physical" }));
            o.insert("kind_reliable".into(), json!(ids.is_some()));
            o.insert("name".into(), json!(name));
            o.insert("brand".into(), json!(ids.and_then(|i| names::vendor(i.0)).unwrap_or("")));
            o.insert("product".into(), json!(""));
            o.insert("subtype".into(), json!(ids.map(|i| subtype(i.2)).unwrap_or("")));
            o.insert("vid".into(), json!(ids.map(|i| format!("{:04X}", i.0)).unwrap_or_default()));
            o.insert("pid".into(), json!(ids.map(|i| format!("{:04X}", i.1)).unwrap_or_default()));
            o.insert("packet_rate".into(), Value::Null);
            st
        })
        .collect();
    json!({"available": ffi::xinput_dll().is_some(), "dll": ffi::xinput_dll().unwrap_or(""), "controllers": pads,
           "selected": sel, "backend": cfg.get("output_backend").and_then(Value::as_str).unwrap_or("k5").to_lowercase(),
           "bridge_running": service().state() == State::Running})
}

fn circularity(action: &str, slot: i64) -> Value {
    static CIRC: Mutex<Option<(u32, gamepad::CircularityTest)>> = Mutex::new(None);
    let mut c = CIRC.lock().unwrap();
    match action {
        "start" if (0..4).contains(&slot) => *c = Some((slot as u32, gamepad::CircularityTest::start(slot as u32))),
        "stop" => *c = None,
        "reset" => {
            if let Some((_, t)) = c.as_ref() {
                t.reset()
            }
        }
        _ => {}
    }
    let summ = |bins: &[Option<f64>]| {
        let s = gamepad::circ_summary(bins);
        json!({"bins": bins, "coverage": s.coverage, "avg_error": s.avg_error})
    };
    match c.as_ref() {
        Some((slot, t)) => {
            let d = t.snapshot();
            json!({"active": true, "slot": slot, "ls": summ(&d.ls), "rs": summ(&d.rs)})
        }
        None => {
            let empty = vec![None; gamepad::CIRC_BINS];
            json!({"active": false, "slot": -1, "ls": summ(&empty), "rs": summ(&empty)})
        }
    }
}

// ------------------------------------------------------------------ overview
fn overview() -> Value {
    let svc = service();
    let snap = svc.snapshot(false);
    let cfg = settings::load_cfg(bdir());
    let slot = effective_slot(&cfg);
    let connected = slot >= 0 && ffi::xinput_state(slot as u32).is_some();
    let state = snap["state"].as_str().unwrap_or("stopped").to_string();
    let running = state == "running";
    let muted = svc.muted();
    let engine_on = snap["engine_pids"].as_array().map(|a| !a.is_empty()).unwrap_or(false);
    let (stages, hint) = bridge::pipeline_stages(&snap, engine_on, running, muted, slot, connected);
    let primary = match state.as_str() {
        "starting" | "stopping" => state.as_str(),
        "running" => "stop",
        _ => "start",
    };
    json!({
        "bridge": snap, "primary": primary, "stages": stages, "muted": muted, "audio_hint": hint,
        "requirements": {"ready": null, "blocking": 0, "warnings": 0, "busy": false},
        "controller": {"slot": slot, "connected": connected, "selected": xh_core::controller_chosen(&cfg)},
        "admin": is_admin(), "verified": verified_path().is_file(),
        "update": {"available": false, "latest": null}
    })
}

fn verified_path() -> std::path::PathBuf {
    bdir().join(".manual-start-verified")
}

fn reply((ok, message): (bool, String)) -> Value {
    json!({"ok": ok, "message": message})
}

fn controller_select(slot: i64) -> Value {
    if !(-1..4).contains(&slot) {
        return json!({"ok": false, "message": "XInput slot must be 0-3"});
    }
    let mut patch = json!({"xinput_index": slot, "xinput_vid": "", "xinput_pid": ""});
    if slot >= 0 {
        if let Some((v, p, _)) = ffi::xinput_ids(slot as u32) {
            if (v, p) == xh_core::VIRTUAL_ID {
                return json!({"ok": false, "message":
                    "That slot is the bridge's own virtual APEX 6 Pro; choose the physical controller"});
            }
            patch["xinput_vid"] = json!(format!("{v:04X}"));
            patch["xinput_pid"] = json!(format!("{p:04X}"));
        }
    }
    patch["output_backend"] = json!("xinput");
    match settings::set_cfg_keys(bdir(), &patch) {
        Ok(_) => {
            let _ = std::fs::remove_file(verified_path());
            json!({"ok": true, "restart_needed": false, "message": format!(
                "Output controller set to slot {slot}. The bridge follows this controller even if its slot number changes.")})
        }
        Err(e) => json!({"ok": false, "message": e.to_string(), "error": bridge::friendly(&e.to_string(), "settings")}),
    }
}

fn set_mute(on: bool) -> Value {
    let flag = bdir().join("mute.flag");
    let r = if on {
        let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
        std::fs::write(&flag, secs.to_string())
    } else if flag.exists() {
        std::fs::remove_file(&flag)
    } else {
        Ok(())
    };
    match r {
        Ok(()) if on => ok("Haptics paused: audio keeps playing without vibration"),
        Ok(()) => ok("Haptics resumed"),
        Err(e) => json!({"ok": false, "message": e.to_string(), "error": bridge::friendly(&e.to_string(), "mute")}),
    }
}

fn confirm_working(works: bool) -> Value {
    if !works {
        let _ = std::fs::remove_file(verified_path());
        return ok("Validation cleared. Open Diagnostics for troubleshooting.");
    }
    let s = service().snapshot(true);
    if s["state"] != "running" || s["virtual_ok"] != true {
        return json!({"ok": false, "message": "Start the bridge and play some audio first."});
    }
    match std::fs::write(verified_path(), win::local_time().replace(' ', "T")) {
        Ok(()) => ok("Manual validation recorded. Automatic startup can now be enabled."),
        Err(e) => json!({"ok": false, "message": e.to_string()}),
    }
}

// ------------------------------------------------------------------ dispatch
/// Runs on a worker thread. Returns the JSON reply and an optional main-thread action.
pub fn dispatch(name: &str, args: &[Value]) -> (Value, Option<MainAction>) {
    let arg_i = |i: usize, d: i64| args.get(i).and_then(Value::as_i64).unwrap_or(d);
    let arg_s = |i: usize| args.get(i).and_then(Value::as_str).unwrap_or("").to_string();
    let v = match name {
        "app_info" => json!({
            "name": APP_NAME, "subtitle": "Universal Audio Haptics for XInput Controllers",
            "version": format!("{} (Rust preview)", xh_core::VERSION), "admin": is_admin(), "frozen": true,
            "installed": false, "app_dir": ctx().app_dir.display().to_string(), "settings": settings::load(),
            "page": start_page(), "issues": [format!("Rust preview: Overview, Bridge Control, Controllers and Settings are live. Bridge server: {}",
                               if service().layout.server_file.as_os_str().is_empty() { "not found (install X-Haptic Bridge Toolkit 2.x)".to_string() }
                               else { service().layout.server_file.display().to_string() })]
        }),
        "settings_get" => settings::load(),
        "settings_set" => match settings::update(args.first().unwrap_or(&Value::Null)) {
            Ok(s) => json!({"ok": true, "message": "Settings saved", "settings": s}),
            Err(e) => json!({"ok": false, "message": e.to_string()}),
        },
        "overview" => overview(),
        "bridge_start" => reply(service().start("manual")),
        "bridge_stop" => reply(service().stop(false, false)),
        "bridge_restart" => reply(service().restart()),
        "bridge_reload" => reply(service().reload()),
        "bridge_status" => {
            let mut s = service().snapshot(false);
            s["verified"] = json!(verified_path().is_file());
            s
        }
        "confirm_working" => confirm_working(args.first().and_then(Value::as_bool).unwrap_or(false)),
        "set_mute" => set_mute(args.first().and_then(Value::as_bool).unwrap_or(false)),
        "controller_select" => controller_select(arg_i(0, -1)),
        "relaunch_admin" => return relaunch_admin(&arg_s(0), &arg_s(1)),
        "controllers_scan" => controllers_scan(),
        "controllers_live" => json!((0..4).map(state_dict).collect::<Vec<_>>()),
        "controller_test" => {
            let slot = arg_i(0, -1);
            let (l, r) = match arg_s(1).as_str() { "left" => (29000, 0), "right" => (0, 29000), _ => (29000, 29000) };
            if !(0..4).contains(&slot) || ffi::xinput_state(slot as u32).is_none() {
                json!({"ok": false, "message": "Controller not connected"})
            } else {
                ffi::xinput_vibrate(slot as u32, l, r);
                std::thread::sleep(std::time::Duration::from_millis(600));
                ffi::xinput_vibrate(slot as u32, 0, 0);
                ok("Motor test sent. Confirm that you felt the vibration.")
            }
        }
        "controller_poll_rate" => {
            let secs = args.get(1).and_then(Value::as_f64).unwrap_or(3.0);
            match gamepad::measure_poll_rate(arg_i(0, -1).clamp(0, 3) as u32, secs) {
                Some(r) => json!({"ok": r.hz > 0, "hz": r.hz, "peak_hz": r.peak_hz, "nominal": r.nominal,
                                  "active_s": r.active_s,
                                  "message": if r.hz > 0 { "" } else { "Keep moving a stick in circles during the measurement." }}),
                None => json!({"ok": false, "hz": 0, "message": "Controller not connected"}),
            }
        }
        "circularity" => circularity(&arg_s(0), arg_i(1, -1)),
        "mirror_get" => json!({"on": settings::load_cfg(bdir()).get("input_bridge").and_then(Value::as_i64).unwrap_or(0) != 0}),
        "open_url" => {
            let u = arg_s(0);
            if ALLOWED_URLS.iter().any(|a| u.starts_with(a)) && shell_open(&u) { ok("") } else { json!({"ok": false, "message": "Blocked link"}) }
        }
        "open_sound_settings" => json!({"ok": shell_open("ms-settings:sound")}),
        "update_status" => json!({"state": "idle", "progress": 0, "error": null, "info": null, "file": false}),
        "window_hide" => return (ok(""), Some(MainAction::HideWindow)),
        "window_minimize" => return (ok(""), Some(MainAction::MinimizeWindow)),
        "app_exit" => {
            shutdown();
            return (ok("Exiting…"), Some(MainAction::Exit));
        }
        _ => not_yet(name),
    };
    (v, None)
}

pub fn is_dark_theme() -> bool {
    settings::load()["theme"].as_str().unwrap_or("dark") != "light"
}

/// `--page <name>` opens the dashboard on that page (same flag as app.py).
fn start_page() -> String {
    let a: Vec<String> = std::env::args().collect();
    a.iter().position(|x| x == "--page").and_then(|i| a.get(i + 1)).cloned().unwrap_or_default()
}
