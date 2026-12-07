//! Flydigi xHaptics Engine: location, version, running instances and ownership.
//! Port of toolkit/engine.py. The owner file has the same format, so a stop never kills
//! an engine the user started themselves (whichever version started it).

use crate::win;
use serde_json::json;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};

pub const EXPECTED_VERSION: &str = "5.0.2.12";
pub const EXE_NAME: &str = "xHaptics Engine.exe";
pub const OWNER_FILE: &str = ".engine-started.json";
const DEFAULT_DIR: &str = r"C:\Program Files\Flydigi\Engine";

pub fn resolve_exe(ini_value: &str) -> PathBuf {
    let default = PathBuf::from(DEFAULT_DIR).join(EXE_NAME);
    for p in [PathBuf::from(ini_value.trim()), default.clone()] {
        if !p.as_os_str().is_empty() && p.is_file() {
            return p;
        }
    }
    if ini_value.trim().is_empty() { default } else { PathBuf::from(ini_value.trim()) }
}

pub fn version(exe: &Path) -> String {
    win::version_str(win::file_version(exe))
}

/// Running engine pids; instances of exactly `exe` first when it is given.
pub fn running_pids(exe: Option<&Path>) -> Vec<u32> {
    let procs = win::find_processes(EXE_NAME, None);
    if let Some(exe) = exe {
        let want = exe.to_string_lossy().to_lowercase();
        let exact: Vec<u32> = procs
            .iter()
            .filter(|(_, p)| p.as_ref().map(|p| p.to_string_lossy().to_lowercase() == want).unwrap_or(false))
            .map(|(pid, _)| *pid)
            .collect();
        if !exact.is_empty() {
            return exact;
        }
    }
    procs.into_iter().map(|(pid, _)| pid).collect()
}

/// Starts the engine and records ownership in `owner` (pid + creation time).
pub fn start(exe: &Path, cwd: Option<&Path>, owner: &Path) -> std::io::Result<u32> {
    let dir = cwd.map(Path::to_path_buf).or_else(|| exe.parent().map(Path::to_path_buf)).unwrap_or_default();
    let child = std::process::Command::new(exe).current_dir(dir).creation_flags(win::CREATE_NO_WINDOW).spawn()?;
    let pid = child.id();
    let _ = std::fs::write(owner, json!({"pid": pid, "start": win::process_start_time(pid)}).to_string());
    Ok(pid)
}

/// Stops the engine only if this toolkit started that exact process. True if it was stopped.
pub fn stop_if_owned(owner: &Path) -> bool {
    let rec: serde_json::Value = match std::fs::read_to_string(owner).ok().and_then(|s| serde_json::from_str(&s).ok()) {
        Some(v) => v,
        None => return false,
    };
    let pid = rec["pid"].as_u64().unwrap_or(0) as u32;
    let start = rec["start"].as_u64().unwrap_or(u64::MAX);
    let killed = pid != 0 && win::process_start_time(pid) == start && win::kill_pid(pid);
    let _ = std::fs::remove_file(owner);
    killed
}

pub fn forget_owner(owner: &Path) {
    let _ = std::fs::remove_file(owner);
}
