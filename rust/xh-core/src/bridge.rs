//! Bridge lifecycle service: Start / Stop / Restart as a guarded state machine
//! (port of toolkit/bridge.py with the same safety rules).
//!
//! Faster than the Python version without skipping a step:
//! * readiness checks instead of fixed sleeps: the listener is polled every 50 ms, and the
//!   "engine device discovery" wait ends as soon as the engine's route-sync (0x53) shows up
//!   in diag.log, instead of always waiting 12 s (the old fixed wait stays as the upper bound);
//! * ghost device nodes are removed in-process (cfgmgr32) instead of one pnputil per node;
//! * the 1 s settle before an attach is only spent when something was actually detached or removed;
//! * the keep-alive gives a fresh start a grace period, so a stats.log left over from an earlier
//!   session no longer triggers a re-attach right after Start.
//!
//! Until the USB/IP server itself is ported (phase 2), the service drives the existing server:
//! server.exe next to this app, or the one of an installed X-Haptic Bridge Toolkit 2.x.

use crate::{engine, guard, ini, settings, usbip, win};
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, Once};
use std::time::{Duration, Instant, SystemTime};

use std::os::windows::process::CommandExt;

pub const VIRTUAL_DEV: &str = "VID_37D7&PID_2502";
const SERVER_EXE: &str = "server.exe";
const WRITER_EXE: &str = "k5_writer.exe";
const SRV_LOG_LIMIT: u64 = 100 * 1024 * 1024;
const PY_TOOLKIT_KEY: &str =
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{6F1C2A3B-7D4E-4B8A-9C21-5E0F3A9B7D12}_is1";
const PY_TOOLKIT_DIR: &str = r"C:\Program Files\X-Haptic Bridge";
/// Upper bound of the engine-discovery wait (the fixed wait of the Python version).
const DISCOVERY_MAX: Duration = Duration::from_secs(12);
/// No stall decisions during this time after a start.
const KEEPALIVE_GRACE: Duration = Duration::from_secs(25);

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum State {
    Stopped,
    Starting,
    Running,
    Stopping,
    Error,
}

impl State {
    pub fn as_str(self) -> &'static str {
        match self {
            State::Stopped => "stopped",
            State::Starting => "starting",
            State::Running => "running",
            State::Stopping => "stopping",
            State::Error => "error",
        }
    }
}

// ------------------------------------------------------------------ layout
/// How to run the USB/IP server and where the bridge keeps app.ini, motor_config.json and logs
/// (the server always writes next to itself).
#[derive(Debug, Clone)]
pub struct Layout {
    pub dir: PathBuf,
    pub program: PathBuf,
    pub args: Vec<String>,
    /// server.exe or usbip_apex6.py; empty when none was found.
    pub server_file: PathBuf,
    pub exe_mode: bool,
}

impl Layout {
    pub fn locate(app_dir: &Path) -> Layout {
        let mut dirs = vec![app_dir.to_path_buf()];
        if let Some(d) = std::env::var_os("XHAPTIC_BRIDGE_DIR") {
            dirs.push(PathBuf::from(d));
        }
        for view in [Some(true), Some(false)] {
            if let Some(loc) = win::reg_string(win::HKLM, PY_TOOLKIT_KEY, "InstallLocation", view) {
                dirs.push(PathBuf::from(loc.trim_end_matches('\\')));
            }
        }
        dirs.push(PathBuf::from(PY_TOOLKIT_DIR));
        for d in &dirs {
            let exe = d.join(SERVER_EXE);
            if exe.is_file() {
                return Layout { dir: d.clone(), program: exe.clone(), args: vec![], server_file: exe, exe_mode: true };
            }
            let py = d.join("usbip_apex6.py");
            if py.is_file() {
                let ini = ini::read(&d.join("app.ini"));
                let interp = if ini.python.is_empty() { "python".to_string() } else { ini.python };
                return Layout { dir: d.clone(), program: PathBuf::from(interp),
                                args: vec!["-I".into(), py.to_string_lossy().into_owned()], server_file: py,
                                exe_mode: false };
            }
        }
        Layout { dir: app_dir.to_path_buf(), program: PathBuf::new(), args: vec![], server_file: PathBuf::new(),
                 exe_mode: true }
    }

    pub fn file(&self, name: &str) -> PathBuf {
        self.dir.join(name)
    }

    pub fn ini(&self) -> ini::AppIni {
        ini::read(&self.file("app.ini"))
    }

    pub fn engine_exe(&self) -> PathBuf {
        engine::resolve_exe(&self.ini().engine)
    }
}

// ------------------------------------------------------------------ log watching
/// Reads only what was appended to a log file since the last call.
pub struct LogWatch {
    path: PathBuf,
    offset: u64,
    carry: Vec<u8>,
}

impl LogWatch {
    pub fn new(path: PathBuf) -> LogWatch {
        let offset = std::fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
        LogWatch { path, offset, carry: vec![] }
    }

    /// True if `needle` appeared in the new part of the file.
    pub fn saw(&mut self, needle: &str) -> bool {
        let Ok(mut f) = std::fs::File::open(&self.path) else { return false };
        let len = f.metadata().map(|m| m.len()).unwrap_or(0);
        if len < self.offset {
            self.offset = 0; // rotated or truncated
            self.carry.clear();
        }
        if len == self.offset || f.seek(SeekFrom::Start(self.offset)).is_err() {
            return false;
        }
        let mut buf = std::mem::take(&mut self.carry);
        let start = buf.len();
        if f.take(4 * 1024 * 1024).read_to_end(&mut buf).is_err() {
            return false;
        }
        self.offset += (buf.len() - start) as u64;
        let n = needle.as_bytes();
        let hit = buf.windows(n.len()).any(|w| w == n);
        let keep = buf.len().saturating_sub(n.len().saturating_sub(1));
        self.carry = buf[keep..].to_vec();
        hit
    }
}

// ------------------------------------------------------------------ pure helpers
/// Verdict code of a stats.log line (same table as toolkit/translate.py).
pub fn verdict_code(line: &str) -> &'static str {
    let Some(i) = line.find("判层=") else { return "" };
    let v = line[i + "判层=".len()..].split_whitespace().next().unwrap_or("");
    match v {
        "引擎有帧但全零(音源未点火)" => "idle",
        "正常转发" => "ok",
        "静音开关开启(mute.flag)" => "muted",
        "dongle写失败(第3层)" => "write_fail",
        "全被去重挡下(第2层)" => "dedup",
        "无有效帧(检查引擎)" => "no_frames",
        _ => "unknown",
    }
}

fn num_after(line: &str, key: &str) -> u64 {
    line.split(key).nth(1).and_then(|r| r.split_whitespace().next()).and_then(|n| n.parse().ok()).unwrap_or(0)
}

/// Frame counters of the last stats.log line.
pub fn frame_activity_from(line: &str, age: Option<f64>) -> Value {
    let parts: Vec<&str> = line.split('|').collect();
    let summary = if parts.len() >= 3 { parts[parts.len() - 2].trim() } else { line.trim() };
    json!({"line": line, "age_s": age.map(|a| (a * 10.0).round() / 10.0), "frames": num_after(line, "frames="),
           "nonzero": num_after(line, "nonzero="), "verdict": verdict_code(line), "summary": summary})
}

fn last_line(path: &Path) -> String {
    let Ok(mut f) = std::fs::File::open(path) else { return String::new() };
    let len = f.metadata().map(|m| m.len()).unwrap_or(0);
    let _ = f.seek(SeekFrom::Start(len.saturating_sub(8192)));
    let mut buf = Vec::new();
    let _ = f.read_to_end(&mut buf);
    String::from_utf8_lossy(&buf).lines().rev().find(|l| !l.trim().is_empty()).unwrap_or("").to_string()
}

/// Overview pipeline (port of panel_web.pipeline_stages). Returns (stages, audio hint).
pub fn pipeline_stages(s: &Value, engine_on: bool, running: bool, muted: bool, slot: i64, connected: bool)
                       -> (Value, Option<&'static str>) {
    let fr = &s["frames"];
    let fresh = fr["age_s"].as_f64().map(|a| a < 30.0).unwrap_or(false);
    let verdict = fr["verdict"].as_str().unwrap_or("");
    let audio = if !running { "off" } else if muted { "muted" } else if verdict == "ok" && fresh { "active" } else { "idle" };
    let backend = if !running {
        "off"
    } else if verdict == "write_fail" && fresh || s["backend"] == "xinput" && !connected {
        "warn"
    } else {
        "ok"
    };
    let warn_or_off = |ok: bool| if ok { "ok" } else if running { "warn" } else { "off" };
    let stages = json!([
        {"id": "audio", "status": audio},
        {"id": "engine", "status": warn_or_off(engine_on)},
        {"id": "virtual", "status": warn_or_off(s["virtual_ok"] == true)},
        {"id": "backend", "status": backend, "detail": s["backend"]},
        {"id": "controller", "status": if connected { "ok" } else if (0..4).contains(&slot) || running { "warn" } else { "off" },
         "detail": slot},
    ]);
    let hint = running && audio == "idle" && s["uptime_s"].as_u64().unwrap_or(0) >= 25;
    (stages, hint.then_some("no_sound"))
}

/// Plain-language error (port of toolkit/errors.py friendly) for the dashboard.
pub fn friendly(text: &str, context: &str) -> Value {
    let probe = format!("{context} {text}").to_lowercase();
    let has = |words: &[&str]| words.iter().any(|w| probe.contains(w));
    let rule: Option<(&str, &str, &str, &str)> = if has(&["multiple instances of vhci"]) {
        Some(("Duplicate USB/IP host controller",
              "Windows has two USB/IP virtual host controllers, so the virtual controller cannot be attached.",
              "Select Fix Problem: the repair removes the extra controller (administrator rights needed).", "fix"))
    } else if has(&["usb/ip client not found", "driver service is missing"]) {
        Some(("USB/IP client missing", "USB/IP Client could not be found.",
              "Select Fix Problem to repair the installation.", "fix"))
    } else if has(&["access is denied", "administrator rights are required", "requires elevation", "os error 5"]) {
        Some(("Administrator rights needed", "This action needs administrator rights.",
              "Select Restart as Administrator and try again.", "elevate"))
    } else if has(&["controller is not connected", "select the physical", "controller not connected"]) {
        Some(("Controller not ready", "The selected controller is not connected or no controller has been selected.",
              "Connect your controller, then choose it on the Controllers page.", "controllers"))
    } else if has(&["listener", "port 3241", "address already in use", "10048"]) {
        Some(("Bridge port busy", "Another program is already using the bridge port (3241).",
              "Stop the other bridge instance or restart Windows, then start again.", "diagnostics"))
    } else if has(&["engine not found", "flydigi engine version", "xhaptics engine"]) {
        Some(("Flydigi Engine not ready", "Flydigi Engine is missing or is not the supported version (5.0.2.12).",
              "Select Fix Problem to install the supported version.", "fix"))
    } else if has(&["attach did not produce", "virtual export missing", "virtual device", "attach failed"]) {
        Some(("Virtual controller did not appear", "Windows did not create the virtual controller.",
              "Restart Windows (the USB/IP driver may need a reboot), then try again.", "diagnostics"))
    } else {
        None
    };
    match rule {
        Some((title, msg, action, aid)) => {
            json!({"title": title, "message": msg, "action": action, "action_id": aid, "technical": text})
        }
        None => json!({"title": "Something went wrong", "message": "The operation could not be completed.",
                       "action": "Open Diagnostics and run a full check; the details below describe the failure.",
                       "action_id": "diagnostics", "technical": text}),
    }
}

/// Disconnected nodes of the virtual APEX 6 Pro, children (HID, interfaces) first.
pub fn ghost_virtual_nodes() -> Vec<String> {
    let present: Vec<String> = win::device_ids(None, true).iter().map(|i| i.to_uppercase()).collect();
    let mut ghosts: Vec<String> = win::device_ids(None, false)
        .into_iter()
        .filter(|i| {
            let u = i.to_uppercase();
            u.contains(VIRTUAL_DEV) && !present.contains(&u)
        })
        .collect();
    let depth = |i: &String| {
        let u = i.to_uppercase();
        if u.starts_with("HID\\") { 0 } else if u.contains("&MI_") || u.contains("&IG_") { 1 } else { 2 }
    };
    ghosts.sort_by_key(depth);
    ghosts
}

// ------------------------------------------------------------------ service
enum Fail {
    Aborted,
    Msg(String),
}

impl From<String> for Fail {
    fn from(s: String) -> Fail {
        Fail::Msg(s)
    }
}

impl From<&str> for Fail {
    fn from(s: &str) -> Fail {
        Fail::Msg(s.to_string())
    }
}

struct St {
    state: State,
    step: String,
    started_at: Option<Instant>,
    error: Option<Value>,
    attach_port: Option<u32>,
    last_attach_error: String,
    events: VecDeque<String>,
}

struct Server {
    child: Child,
    job: Option<win::Job>,
}

pub struct Service {
    pub layout: Layout,
    st: Mutex<St>,
    chain: Mutex<()>,
    abort: AtomicBool,
    server: Mutex<Option<Server>>,
    last_engine_spawn: Mutex<Option<Instant>>,
    threads: Once,
    log_file: PathBuf,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl Service {
    pub fn new(app_dir: &Path) -> Arc<Service> {
        let log_dir = std::env::var_os("LOCALAPPDATA").map(PathBuf::from).unwrap_or_else(std::env::temp_dir)
            .join("X-Haptic-Bridge");
        let _ = std::fs::create_dir_all(&log_dir);
        Arc::new(Service {
            layout: Layout::locate(app_dir),
            st: Mutex::new(St { state: State::Stopped, step: String::new(), started_at: None, error: None,
                                attach_port: None, last_attach_error: String::new(), events: VecDeque::new() }),
            chain: Mutex::new(()),
            abort: AtomicBool::new(false),
            server: Mutex::new(None),
            last_engine_spawn: Mutex::new(None),
            threads: Once::new(),
            log_file: log_dir.join("xhaptic.log"),
        })
    }

    // -------------------------------------------------------------- util
    pub fn state(&self) -> State {
        lock(&self.st).state
    }

    fn set(&self, state: State, step: &str) {
        let mut s = lock(&self.st);
        s.state = state;
        s.step = step.to_string();
    }

    fn step(&self, step: &str) {
        self.set(State::Starting, step);
    }

    pub fn note(&self, msg: &str, level: &str) {
        let now = win::local_time();
        {
            let mut s = lock(&self.st);
            s.events.push_back(format!("[{}] {msg}", &now[11..]));
            while s.events.len() > 200 {
                s.events.pop_front();
            }
        }
        if std::fs::metadata(&self.log_file).map(|m| m.len() > 5 * 1024 * 1024).unwrap_or(false) {
            let _ = std::fs::rename(&self.log_file, self.log_file.with_extension("log.1"));
        }
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&self.log_file) {
            let _ = writeln!(f, "[{now}] {} bridge: {msg}", level.to_uppercase());
        }
    }

    fn sleep(&self, d: Duration) -> Result<(), Fail> {
        let end = Instant::now() + d;
        loop {
            if self.abort.load(Ordering::SeqCst) {
                return Err(Fail::Aborted);
            }
            let left = end.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Ok(());
            }
            std::thread::sleep(left.min(Duration::from_millis(50)));
        }
    }

    fn client(&self) -> usbip::Client {
        usbip::Client::new(&self.layout.ini().usbip)
    }

    fn owner_file(&self) -> PathBuf {
        self.layout.file(engine::OWNER_FILE)
    }

    pub fn listener(&self) -> Option<(std::net::Ipv4Addr, u16, u32)> {
        win::tcp_listeners(usbip::PORT).into_iter().next()
    }

    // -------------------------------------------------------------- server
    fn server_start(&self) -> Result<(), Fail> {
        let log = self.layout.file("srv_out.log");
        if std::fs::metadata(&log).map(|m| m.len() > SRV_LOG_LIMIT).unwrap_or(false) {
            let old = self.layout.file("srv_out.log.1");
            let _ = std::fs::remove_file(&old);
            let _ = std::fs::rename(&log, &old);
        }
        let out = std::fs::OpenOptions::new().create(true).append(true).open(&log)
            .map_err(|e| format!("Cannot write {}: {e}", log.display()))?;
        let err = out.try_clone().map_err(|e| e.to_string())?;
        let child = Command::new(&self.layout.program)
            .args(&self.layout.args)
            .current_dir(&self.layout.dir)
            .stdin(Stdio::null())
            .stdout(out)
            .stderr(err)
            .env("PYTHONIOENCODING", "utf-8")
            .creation_flags(win::CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| format!("Bridge server could not be started ({}): {e}", self.layout.program.display()))?;
        let job = win::Job::new().filter(|j| j.assign(&child));
        *lock(&self.server) = Some(Server { child, job });
        Ok(())
    }

    fn server_exited(&self) -> Option<String> {
        let mut g = lock(&self.server);
        let s = g.as_mut()?;
        match s.child.try_wait() {
            Ok(Some(st)) => Some(st.code().map(|c| c.to_string()).unwrap_or_else(|| "?".into())),
            _ => None,
        }
    }

    pub fn server_pids(&self) -> Vec<u32> {
        let mut pids = Vec::new();
        if let Some(s) = lock(&self.server).as_mut() {
            if matches!(s.child.try_wait(), Ok(None)) {
                pids.push(s.child.id());
            }
        }
        for name in [SERVER_EXE, WRITER_EXE] {
            for (pid, _) in win::find_processes(name, Some(&self.layout.dir)) {
                if !pids.contains(&pid) {
                    pids.push(pid);
                }
            }
        }
        pids
    }

    fn server_stop(&self) {
        if let Some(mut s) = lock(&self.server).take() {
            if let Some(j) = &s.job {
                j.terminate(); // the server and its writer process
            }
            let _ = s.child.kill();
            let _ = s.child.wait();
        }
        for name in [SERVER_EXE, WRITER_EXE] {
            for (pid, _) in win::find_processes(name, Some(&self.layout.dir)) {
                win::kill_pid(pid);
            }
        }
    }

    /// Stops bridge processes of this folder that nobody owns (left by a crashed session).
    pub fn cleanup_orphans(&self) -> usize {
        if self.state() != State::Stopped || lock(&self.server).is_some() {
            return 0;
        }
        let found: Vec<u32> = [SERVER_EXE, WRITER_EXE].iter()
            .flat_map(|n| win::find_processes(n, Some(&self.layout.dir)))
            .map(|(p, _)| p)
            .collect();
        if found.is_empty() {
            return 0;
        }
        self.note(&format!("Stopping {} orphaned bridge process(es) left by a previous session", found.len()), "warning");
        self.detach();
        found.iter().filter(|p| win::kill_pid(**p)).count()
    }

    // -------------------------------------------------------------- device
    fn detach(&self) -> usize {
        let c = self.client();
        if !c.available() {
            self.note("USB/IP detach skipped: client not found", "warning");
            return 0;
        }
        let mut n = 0;
        for (port, ok, out) in c.detach_own() {
            n += ok as usize;
            let tail: String = out.chars().take(120).collect();
            self.note(&format!("Detached USB/IP port {port}{}", if ok { String::new() } else { format!(" ({tail})") }), "info");
        }
        lock(&self.st).attach_port = None;
        n
    }

    /// Removes disconnected nodes of the virtual APEX 6 Pro (the server gives the device a new
    /// serial on every start, so Windows keeps ~9 leftover nodes per session). Present nodes
    /// are never touched.
    fn remove_ghosts(&self, limit: Option<usize>) -> usize {
        let mut ghosts = ghost_virtual_nodes();
        if let Some(l) = limit {
            ghosts.truncate(l);
        }
        let removed = ghosts.iter().filter(|id| {
            win::remove_phantom(id)
                || win::run_hidden(Path::new("pnputil.exe"), &["/remove-device", id.as_str()], Duration::from_secs(30)).0 == 0
        }).count();
        if !ghosts.is_empty() {
            self.note(&format!("Removed {removed} of {} unused virtual APEX 6 Pro device entries", ghosts.len()), "info");
        }
        removed
    }

    fn attach(&self) -> bool {
        let c = self.client();
        let (ok, out) = c.attach();
        if ok {
            let port = if c.flavor == usbip::Flavor::Win2 { c.own_ports().first().copied() } else { Some(1) };
            lock(&self.st).attach_port = port;
            self.note(&format!("Virtual controller attached{}", port.map(|p| format!(" on port {p}")).unwrap_or_default()), "info");
        } else {
            let e: String = out.trim().chars().take(300).collect();
            self.note(&format!("USB/IP attach failed: {e}"), "warning");
            lock(&self.st).last_attach_error = e;
        }
        ok
    }

    /// detach -> remove stale nodes -> attach. Caller holds the chain lock.
    fn cycle_locked(&self) -> bool {
        let changed = self.detach() + self.remove_ghosts(Some(12));
        if changed > 0 {
            std::thread::sleep(Duration::from_secs(1)); // let Windows settle before re-attaching
        }
        self.attach()
    }

    pub fn quick_cycle(&self) -> bool {
        let _g = lock(&self.chain);
        self.cycle_locked()
    }

    pub fn virtual_present(&self) -> (bool, String) {
        let id = win::device_ids(None, true).into_iter().find(|i| i.to_uppercase().contains(VIRTUAL_DEV));
        match id {
            None => (false, String::new()),
            Some(id) => {
                let (present, problem) = win::device_status(&id);
                (present && problem == 0, id)
            }
        }
    }

    // -------------------------------------------------------------- engine
    pub fn engine_pids(&self) -> Vec<u32> {
        engine::running_pids(Some(&self.layout.engine_exe()))
    }

    /// Starts the engine unless it already runs. True if this call started it.
    fn engine_start(&self) -> bool {
        let exe = self.layout.engine_exe();
        if !exe.is_file() {
            self.note("Flydigi Engine not found; start skipped", "warning");
            return false;
        }
        if !self.engine_pids().is_empty() {
            return false;
        }
        let dir = self.layout.ini().engine_dir;
        let cwd = (!dir.is_empty()).then(|| PathBuf::from(&dir));
        match engine::start(&exe, cwd.as_deref(), &self.owner_file()) {
            Ok(_) => {
                *lock(&self.last_engine_spawn) = Some(Instant::now());
                self.note("Flydigi Engine started", "info");
                true
            }
            Err(e) => {
                self.note(&format!("Flydigi Engine could not be started: {e}"), "warning");
                false
            }
        }
    }

    // -------------------------------------------------------------- preflight
    fn preflight(&self) -> Result<(), Fail> {
        let ini = self.layout.ini();
        let c = usbip::Client::new(&ini.usbip);
        if !c.available() {
            let p = c.path.display().to_string();
            return Err(format!("USB/IP client not found ({}).", if p.is_empty() { "not configured".into() } else { p }).into());
        }
        if c.flavor == usbip::Flavor::Win2 {
            if !usbip::driver_service_present() {
                return Err("USB/IP Win2 driver service is missing. Restart Windows or repair USB/IP Win2.".into());
            }
            let v = usbip::vhci_nodes();
            if v.len() > 1 {
                return Err(format!("Multiple instances of VHCI device interface found ({}).", v.join(", ")).into());
            }
        }
        let exe = self.layout.engine_exe();
        if !exe.is_file() {
            return Err(format!("Flydigi xHaptics Engine not found ({}).", exe.display()).into());
        }
        let v = engine::version(&exe);
        if !v.is_empty() && v != engine::EXPECTED_VERSION {
            return Err(format!("Flydigi Engine version {v} found; the bridge requires {}.", engine::EXPECTED_VERSION).into());
        }
        if !self.layout.server_file.is_file() {
            return Err("Bridge server not found. Install X-Haptic Bridge Toolkit 2.x (its server is used until the \
                        Rust server is ready) or put server.exe next to this app.".into());
        }
        let cfg = settings::load_cfg_opt(&self.layout.dir)
            .ok_or("motor_config.json is missing or damaged. Use Haptics > Reset to Default.")?;
        if cfg["output_backend"].as_str().unwrap_or("k5").eq_ignore_ascii_case("xinput") {
            if !crate::controller_chosen(&cfg) {
                return Err("Select the physical controller on the Controllers page before Start \
                            (automatic slot selection could pick the virtual device).".into());
            }
            if crate::effective_slot(&cfg) < 0 {
                return Err("The selected controller is not connected. Connect it (or choose another one on the \
                            Controllers page) and start again.".into());
            }
        }
        if let Some(l) = self.listener() {
            if !self.server_pids().contains(&l.2) {
                return Err(format!("Port 3241 listener already owned by another process (pid {}).", l.2).into());
            }
        }
        if !win::is_admin() {
            return Err("Administrator rights are required to attach the virtual controller.".into());
        }
        if ini.usbip.is_empty() {
            let _ = ini::set_path(&self.layout.file("app.ini"), "usbip", &c.path.to_string_lossy());
        }
        Ok(())
    }

    // -------------------------------------------------------------- start
    pub fn start(self: &Arc<Self>, source: &str) -> (bool, String) {
        {
            let mut s = lock(&self.st);
            match s.state {
                State::Starting | State::Stopping => return (false, format!("The bridge is already {}.", s.state.as_str())),
                State::Running => return (false, "The bridge is already running.".into()),
                _ => {}
            }
            s.state = State::Starting;
            s.step = "Checking requirements".into();
            s.error = None;
        }
        self.abort.store(false, Ordering::SeqCst);
        let me = self.clone();
        let source = source.to_string();
        std::thread::Builder::new()
            .name("bridge-start".into())
            .spawn(move || me.start_impl(&source))
            .expect("spawn bridge-start");
        (true, "Starting the bridge…".into())
    }

    fn start_impl(self: &Arc<Self>, source: &str) {
        let t0 = Instant::now();
        let mut started_server = false;
        let r = {
            let _g = lock(&self.chain);
            self.run_start(&mut started_server)
        };
        match r {
            Ok(()) => {
                {
                    let mut s = lock(&self.st);
                    s.started_at = Some(Instant::now());
                    s.state = State::Running;
                    s.step = "Running".into();
                }
                self.ensure_threads();
                self.note(&format!("Bridge running ({source} start, {:.1} s)", t0.elapsed().as_secs_f64()), "info");
                let me = self.clone();
                std::thread::spawn(move || me.watch_stream());
            }
            Err(Fail::Aborted) => {
                self.note("Start cancelled", "info");
                self.cleanup_after_failure(started_server);
                self.set(State::Stopped, "Stopped");
            }
            Err(Fail::Msg(e)) => {
                self.note(&format!("Start failed: {e}"), "error");
                self.cleanup_after_failure(started_server);
                let mut s = lock(&self.st);
                s.error = Some(friendly(&e, "bridge start"));
                s.state = State::Error;
                s.step = "Start failed".into();
            }
        }
    }

    fn run_start(&self, started_server: &mut bool) -> Result<(), Fail> {
        self.preflight()?;
        self.step("Starting bridge server");
        let t = Instant::now();
        self.server_start()?;
        *started_server = true;
        let lst = loop {
            if let Some(l) = self.listener() {
                break l;
            }
            if let Some(code) = self.server_exited() {
                return Err(format!("Bridge server exited during startup (code {code}). See srv_out.log.").into());
            }
            if t.elapsed() > Duration::from_secs(20) {
                return Err("Expected loopback bridge listener on port 3241 not found.".into());
            }
            self.sleep(Duration::from_millis(50))?;
        };
        if !lst.0.is_loopback() {
            return Err(format!("Bridge listener is not loopback-only ({}).", lst.0).into());
        }
        self.note(&format!("Bridge server listening after {:.1} s", t.elapsed().as_secs_f64()), "info");
        let c = self.client();
        if c.flavor == usbip::Flavor::Win2 {
            self.step("Checking exported virtual controller");
            let (rc, out) = c.list_remote();
            if !out.to_lowercase().contains("37d7") {
                return Err(format!("Expected virtual export missing (usbip list returned {rc}).").into());
            }
        }
        // Readiness signal: the engine answers a new device with route-sync (0x53) requests,
        // which the server records in diag.log.
        let mut diag = LogWatch::new(self.layout.file("diag.log"));
        self.step("Attaching virtual controller");
        if !self.cycle_locked() {
            let detail = lock(&self.st).last_attach_error.clone();
            return Err(format!("USB/IP attach failed. Attach did not produce a virtual device.{}",
                               if detail.is_empty() { String::new() } else { format!(" Client said: {detail}") }).into());
        }
        let attached = Instant::now();
        self.step("Starting Flydigi Engine");
        self.engine_start();
        self.step("Waiting for engine device discovery");
        let found = loop {
            if diag.saw("0x53 REQ") {
                break true;
            }
            if attached.elapsed() >= DISCOVERY_MAX {
                break false;
            }
            self.sleep(Duration::from_millis(100))?;
        };
        if found {
            self.note(&format!("Engine found the virtual controller after {:.1} s", attached.elapsed().as_secs_f64()), "info");
            self.sleep(Duration::from_millis(500))?; // let the route-sync burst finish
        } else {
            self.note("No engine handshake within 12 s; re-attaching anyway", "warning");
        }
        self.step("Re-attaching for the engine fast path");
        self.cycle_locked();
        self.step("Verifying virtual controller");
        let t = Instant::now();
        while !self.virtual_present().0 {
            if t.elapsed() > Duration::from_secs(20) {
                return Err("Attach did not produce a healthy virtual device in Windows.".into());
            }
            self.sleep(Duration::from_millis(100))?;
        }
        Ok(())
    }

    /// Notes when the engine's 0x57 frame stream starts (information for the event list).
    fn watch_stream(self: Arc<Self>) {
        let t0 = Instant::now();
        let since = SystemTime::now();
        let mut diag = LogWatch::new(self.layout.file("diag.log"));
        while t0.elapsed() < Duration::from_secs(30) && self.state() == State::Running {
            let stats_new = std::fs::metadata(self.layout.file("stats.log"))
                .and_then(|m| m.modified())
                .map(|m| m > since)
                .unwrap_or(false);
            if stats_new || diag.saw("0x57") {
                self.note(&format!("Haptic frames flowing {:.1} s after start", t0.elapsed().as_secs_f64()), "info");
                return;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
        if self.state() == State::Running {
            self.note("No haptic frames yet. Play some audio; Overview shows the audio status.", "info");
        }
    }

    fn cleanup_after_failure(&self, started_server: bool) {
        if !started_server {
            return;
        }
        let _g = lock(&self.chain);
        self.detach();
        self.server_stop();
        engine::stop_if_owned(&self.owner_file());
    }

    // -------------------------------------------------------------- stop
    pub fn stop(self: &Arc<Self>, wait: bool, quiet: bool) -> (bool, String) {
        let prev = {
            let mut s = lock(&self.st);
            if s.state == State::Stopping {
                return (false, "The bridge is already stopping.".into());
            }
            let prev = s.state;
            s.state = State::Stopping;
            s.step = "Stopping".into();
            prev
        };
        self.abort.store(true, Ordering::SeqCst);
        let me = self.clone();
        let work = move || {
            {
                let _g = lock(&me.chain);
                me.detach();
                me.server_stop();
                me.remove_ghosts(None);
                if engine::stop_if_owned(&me.owner_file()) {
                    me.note("Flydigi Engine stopped (it was started by the toolkit)", "info");
                }
            }
            {
                let mut s = lock(&me.st);
                s.started_at = None;
                s.state = State::Stopped;
                s.step = "Stopped".into();
            }
            me.note("Bridge stopped", "info");
            let _ = (prev, quiet);
        };
        if wait {
            work();
        } else {
            std::thread::spawn(work);
        }
        (true, "Stopping the bridge…".into())
    }

    pub fn restart(self: &Arc<Self>) -> (bool, String) {
        if matches!(self.state(), State::Starting | State::Stopping) {
            return (false, "Please wait for the current operation to finish.".into());
        }
        let me = self.clone();
        std::thread::spawn(move || {
            me.stop(true, true);
            std::thread::sleep(Duration::from_secs(1));
            me.start("restart");
        });
        (true, "Restarting the bridge…".into())
    }

    /// Full chain reload: stop, end every engine instance, start again (Tools > Reload).
    pub fn reload(self: &Arc<Self>) -> (bool, String) {
        if matches!(self.state(), State::Starting | State::Stopping) {
            return (false, "Please wait for the current operation to finish.".into());
        }
        let me = self.clone();
        std::thread::spawn(move || {
            me.note("Full chain reload started", "info");
            me.stop(true, true);
            for pid in engine::running_pids(None) {
                win::kill_pid(pid);
            }
            engine::forget_owner(&me.owner_file());
            std::thread::sleep(Duration::from_secs(2));
            me.start("reload");
        });
        (true, "Reload started".into())
    }

    // -------------------------------------------------------------- self-healing loops
    fn ensure_threads(self: &Arc<Self>) {
        self.threads.call_once(|| {
            let me = self.clone();
            std::thread::Builder::new().name("keepalive".into()).spawn(move || me.keepalive_loop()).ok();
            let me = self.clone();
            std::thread::Builder::new().name("engine-watchdog".into()).spawn(move || me.engine_watchdog_loop()).ok();
        });
    }

    fn running_for(&self) -> Option<Duration> {
        let s = lock(&self.st);
        (s.state == State::Running).then(|| s.started_at.map(|t| t.elapsed()).unwrap_or_default())
    }

    fn keepalive_loop(self: Arc<Self>) {
        let mut fs = guard::FrameState::new(4.0, 45.0, 2);
        let t0 = Instant::now();
        loop {
            std::thread::sleep(Duration::from_millis(500));
            let Some(up) = self.running_for() else { continue };
            if up < KEEPALIVE_GRACE {
                continue;
            }
            if guard::file_age(&self.layout.file("guard.alive")).map(|a| a < 5.0).unwrap_or(false) {
                std::thread::sleep(Duration::from_secs(2)); // an external keep-alive is in charge
                continue;
            }
            let (name, age, extra) = guard::heartbeat(&self.layout.dir).unwrap_or(("none", f64::INFINITY, 0.0));
            let busy = self.chain.try_lock().is_err();
            let link = win::port_open(usbip::PORT) && win::port_open(18757);
            let now = t0.elapsed().as_secs_f64();
            if fs.observe(now, age, fs.stall + extra, link, busy) == guard::Decision::Trigger {
                fs.on_trigger(now);
                self.note(&format!("Frame stall detected ({name} {age:.0} s old); quick re-attach"), "warning");
                self.quick_cycle();
            }
        }
    }

    fn engine_watchdog_loop(self: Arc<Self>) {
        loop {
            std::thread::sleep(Duration::from_secs(15));
            if self.running_for().is_none() || self.layout.ini().watchdog_engine != 1 || !self.engine_pids().is_empty() {
                continue;
            }
            if lock(&self.last_engine_spawn).map(|t| t.elapsed() < Duration::from_secs(90)).unwrap_or(false) {
                continue;
            }
            *lock(&self.last_engine_spawn) = Some(Instant::now());
            self.note("Engine watchdog: engine exited, restarting (90 s cooldown)", "warning");
            self.engine_start();
            let me = self.clone();
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_secs(10));
                if me.running_for().is_some() {
                    me.quick_cycle();
                    me.note("Engine watchdog: virtual device re-attached", "info");
                }
            });
        }
    }

    // -------------------------------------------------------------- snapshot
    pub fn frame_activity(&self) -> Value {
        let stats = self.layout.file("stats.log");
        frame_activity_from(&last_line(&stats), guard::file_age(&stats))
    }

    pub fn muted(&self) -> bool {
        self.layout.file("mute.flag").is_file()
    }

    pub fn snapshot(&self, light: bool) -> Value {
        let cfg = settings::load_cfg(&self.layout.dir);
        let lst = self.listener();
        let pids = self.server_pids();
        let (mut state, step, started, error, port, events) = {
            let s = lock(&self.st);
            (s.state, s.step.clone(), s.started_at, s.error.clone(), s.attach_port,
             s.events.iter().rev().take(40).rev().cloned().collect::<Vec<_>>())
        };
        if state == State::Stopped && lst.map(|l| pids.contains(&l.2)).unwrap_or(false) {
            state = State::Running; // server left over from a previous session (adopted on Stop)
        }
        let (vok, vid) = self.virtual_present();
        let mut snap = json!({
            "state": state.as_str(), "step": step,
            "uptime_s": if state == State::Running { started.map(|t| t.elapsed().as_secs()).unwrap_or(0) } else { 0 },
            "server_pid": pids.first(), "port": usbip::PORT, "listening": lst.is_some(),
            "virtual_ok": vok, "virtual_id": vid, "usbip_port": port, "engine_pids": self.engine_pids(),
            "backend": cfg["output_backend"].as_str().unwrap_or("k5").to_lowercase(),
            "slot": cfg.get("xinput_index").cloned().unwrap_or(json!(-1)),
            "error": error, "events": events,
            "server": self.layout.server_file.display().to_string(),
        });
        if !light {
            snap["frames"] = self.frame_activity();
        }
        snap
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn verdicts_and_frame_counters() {
        let line = "[19:47:51] frames=12520 nonzero=1118 maxL=249 | t_nz=500 | urb8ms=0 | 判层=正常转发 本周期:投喂=1029 | park=q1";
        let f = frame_activity_from(line, Some(3.04));
        assert_eq!(f["frames"], 12520);
        assert_eq!(f["nonzero"], 1118);
        assert_eq!(f["verdict"], "ok");
        assert_eq!(f["age_s"], 3.0);
        assert_eq!(f["summary"], "判层=正常转发 本周期:投喂=1029");
        assert_eq!(verdict_code("x 判层=引擎有帧但全零(音源未点火) y"), "idle");
        assert_eq!(verdict_code("x 判层=新的 y"), "unknown");
        assert_eq!(verdict_code(""), "");
    }

    #[test]
    fn pipeline_matches_python_rules() {
        let s = json!({"virtual_ok": true, "backend": "xinput", "uptime_s": 30,
                       "frames": {"age_s": 5.0, "verdict": "idle"}});
        let (st, hint) = pipeline_stages(&s, true, true, false, 0, true);
        assert_eq!(st[0]["status"], "idle");
        assert_eq!(hint, Some("no_sound"));
        assert_eq!(st[3]["status"], "ok");
        let (st, _) = pipeline_stages(&s, true, true, false, 0, false);
        assert_eq!(st[3]["status"], "warn");
        assert_eq!(st[4]["status"], "warn");
        let (st, hint) = pipeline_stages(&s, false, false, false, -1, false);
        // virtual_ok is reported as-is (an adopted device), everything else is off
        assert!(st.as_array().unwrap().iter().all(|x| x["status"] == "off" || x["id"] == "virtual"));
        assert_eq!(hint, None);
        let s2 = json!({"frames": {"age_s": 1.0, "verdict": "ok"}, "uptime_s": 99});
        assert_eq!(pipeline_stages(&s2, true, true, false, 0, true).0[0]["status"], "active");
        assert_eq!(pipeline_stages(&s2, true, true, true, 0, true).0[0]["status"], "muted");
    }

    #[test]
    fn friendly_errors_map_to_actions() {
        assert_eq!(friendly("Administrator rights are required to attach", "")["action_id"], "elevate");
        assert_eq!(friendly("Port 3241 listener already owned by another process (pid 4).", "")["action_id"], "diagnostics");
        assert_eq!(friendly("Multiple instances of VHCI device interface found (a, b).", "")["action_id"], "fix");
        assert_eq!(friendly("Select the physical controller on the Controllers page", "")["action_id"], "controllers");
        assert_eq!(friendly("weird", "")["title"], "Something went wrong");
    }

    #[test]
    fn log_watch_sees_only_new_text_across_reads() {
        let p = std::env::temp_dir().join(format!("xh-logwatch-{}.log", std::process::id()));
        std::fs::write(&p, "[1] 0x53 REQ old\n").unwrap();
        let mut w = LogWatch::new(p.clone());
        assert!(!w.saw("0x53 REQ"));
        let mut f = std::fs::OpenOptions::new().append(true).open(&p).unwrap();
        write!(f, "[2] park 0x5").unwrap();
        assert!(!w.saw("0x53 REQ"));
        write!(f, "3 REQ payload\n").unwrap(); // needle split across two reads
        assert!(w.saw("0x53 REQ"));
        assert!(!w.saw("0x53 REQ"));
        std::fs::write(&p, "0x53 REQ\n").unwrap(); // truncated + rewritten
        assert!(w.saw("0x53 REQ"));
        let _ = std::fs::remove_file(&p);
    }
}
