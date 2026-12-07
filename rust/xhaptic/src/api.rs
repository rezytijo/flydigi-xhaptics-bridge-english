//! Backend for the existing dashboard (ui/app.js). The page calls
//! `window.pywebview.api.<name>(...)`; the shim in main.rs forwards each call here.
//! Names, arguments and JSON shapes follow panel_web.py so the UI runs unchanged.

use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::{Mutex, OnceLock};
use xh_core::{ffi, gamepad, names, settings};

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

fn ok(message: &str) -> Value {
    json!({"ok": true, "message": message})
}

fn not_yet(name: &str) -> Value {
    json!({"ok": false, "message": format!("'{name}' is not available yet in the Rust preview build.")})
}

fn is_admin() -> bool {
    #[link(name = "shell32")]
    extern "system" {
        fn IsUserAnAdmin() -> i32;
    }
    // SAFETY: no arguments, returns BOOL.
    unsafe { IsUserAnAdmin() != 0 }
}

fn shell_open(target: &str) -> bool {
    #[link(name = "shell32")]
    extern "system" {
        fn ShellExecuteW(h: *mut std::ffi::c_void, op: *const u16, file: *const u16, params: *const u16,
                         dir: *const u16, show: i32) -> isize;
    }
    let (op, file) = (ffi::wide("open"), ffi::wide(target));
    // SAFETY: valid NUL-terminated UTF-16 strings; null params/dir are allowed.
    unsafe { ShellExecuteW(std::ptr::null_mut(), op.as_ptr(), file.as_ptr(), std::ptr::null(), std::ptr::null(), 1) > 32 }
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

fn parse_hex(v: &Value) -> Option<u16> {
    v.as_str().and_then(|s| u16::from_str_radix(s, 16).ok()).or_else(|| v.as_u64().map(|n| n as u16)).filter(|n| *n != 0)
}

/// Slot the bridge drives: follows the chosen pad's VID/PID, never the virtual APEX 6 Pro
/// (same rules as toolkit/xinput.py effective_slot / pick_slot).
fn effective_slot(cfg: &Value) -> i64 {
    let want = cfg.get("xinput_index").and_then(Value::as_i64).unwrap_or(-1);
    let want_id = match (cfg.get("xinput_vid").and_then(parse_hex), cfg.get("xinput_pid").and_then(parse_hex)) {
        (Some(v), Some(p)) => Some((v, p)),
        _ => None,
    };
    if want < 0 && want_id.is_none() {
        return -1;
    }
    let present: Vec<(u32, Option<(u16, u16)>)> = (0..4)
        .filter(|s| ffi::xinput_state(*s).is_some())
        .map(|s| (s, ffi::xinput_ids(s).map(|(v, p, _)| (v, p))))
        .collect();
    let cands: Vec<&(u32, Option<(u16, u16)>)> = present.iter().filter(|(_, id)| *id != Some(xh_core::VIRTUAL_ID)).collect();
    let known = cands.iter().any(|(_, id)| id.is_some());
    if let (Some(wid), true) = (want_id, known) {
        let hits: Vec<u32> = cands.iter().filter(|(_, id)| *id == Some(wid)).map(|(s, _)| *s).collect();
        return if hits.contains(&(want as u32)) { want } else { hits.first().map(|s| *s as i64).unwrap_or(-1) };
    }
    if want >= 0 {
        if cands.iter().any(|(s, _)| *s as i64 == want) {
            return want;
        }
        if present.iter().any(|(s, _)| *s as i64 == want) || cands.len() == 1 {
            return cands.first().map(|(s, _)| *s as i64).unwrap_or(-1);
        }
        return -1;
    }
    cands.first().map(|(s, _)| *s as i64).unwrap_or(-1)
}

fn controllers_scan() -> Value {
    let cfg = settings::load_cfg(&ctx().app_dir);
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
           "bridge_running": false})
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
    let cfg = settings::load_cfg(&ctx().app_dir);
    let slot = effective_slot(&cfg);
    let connected = slot >= 0 && ffi::xinput_state(slot as u32).is_some();
    let selected = cfg.get("xinput_index").and_then(Value::as_i64).unwrap_or(-1) >= 0
        || cfg.get("xinput_vid").and_then(parse_hex).is_some();
    let backend = cfg.get("output_backend").and_then(Value::as_str).unwrap_or("k5").to_lowercase();
    json!({
        "bridge": {"state": "stopped", "step": "", "uptime_s": 0, "backend": backend, "engine_pids": [],
                   "virtual_ok": false, "frames": {}, "events": [], "error": null},
        "primary": "start",
        "stages": [
            {"id": "audio", "status": "off"}, {"id": "engine", "status": "off"}, {"id": "virtual", "status": "off"},
            {"id": "backend", "status": "off", "detail": backend},
            {"id": "controller", "status": if connected { "ok" } else if selected { "warn" } else { "off" }, "detail": slot}
        ],
        "muted": false, "audio_hint": null,
        "requirements": {"ready": null, "blocking": 0, "warnings": 0, "busy": false},
        "controller": {"slot": slot, "connected": connected, "selected": selected},
        "admin": is_admin(), "verified": false,
        "update": {"available": false, "latest": null}
    })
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
            "page": start_page(), "issues": ["Rust preview: Controllers and Settings are live; the bridge service is being ported."]
        }),
        "settings_get" => settings::load(),
        "settings_set" => match settings::update(args.first().unwrap_or(&Value::Null)) {
            Ok(s) => json!({"ok": true, "message": "Settings saved", "settings": s}),
            Err(e) => json!({"ok": false, "message": e.to_string()}),
        },
        "overview" => overview(),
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
        "mirror_get" => json!({"on": settings::load_cfg(&ctx().app_dir).get("input_bridge").and_then(Value::as_i64).unwrap_or(0) != 0}),
        "open_url" => {
            let u = arg_s(0);
            if ALLOWED_URLS.iter().any(|a| u.starts_with(a)) && shell_open(&u) { ok("") } else { json!({"ok": false, "message": "Blocked link"}) }
        }
        "open_sound_settings" => json!({"ok": shell_open("ms-settings:sound")}),
        "update_status" => json!({"state": "idle", "progress": 0, "error": null, "info": null, "file": false}),
        "window_hide" => return (ok(""), Some(MainAction::HideWindow)),
        "window_minimize" => return (ok(""), Some(MainAction::MinimizeWindow)),
        "app_exit" => return (ok("Exiting…"), Some(MainAction::Exit)),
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
