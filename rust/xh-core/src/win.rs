//! Win32 system helpers for the bridge service: processes, TCP listeners, Plug and Play,
//! registry, file versions, job objects and hidden child processes.
//! Same behaviour as toolkit/winapi.py, without spawning PowerShell or console windows.
#![allow(non_snake_case, clippy::upper_case_acronyms)]

use crate::ffi::wide;
use std::ffi::c_void;
use std::io::Read;
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

type HANDLE = *mut c_void;
const INVALID_HANDLE: HANDLE = -1isize as HANDLE;
pub const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[repr(C)]
struct PROCESSENTRY32W {
    dwSize: u32,
    cntUsage: u32,
    th32ProcessID: u32,
    th32DefaultHeapID: usize,
    th32ModuleID: u32,
    cntThreads: u32,
    th32ParentProcessID: u32,
    pcPriClassBase: i32,
    dwFlags: u32,
    szExeFile: [u16; 260],
}

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct FILETIME {
    lo: u32,
    hi: u32,
}

#[repr(C)]
#[derive(Default)]
struct SYSTEMTIME {
    year: u16,
    month: u16,
    dow: u16,
    day: u16,
    hour: u16,
    minute: u16,
    second: u16,
    ms: u16,
}

#[link(name = "kernel32")]
extern "system" {
    fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> HANDLE;
    fn Process32FirstW(snap: HANDLE, e: *mut PROCESSENTRY32W) -> i32;
    fn Process32NextW(snap: HANDLE, e: *mut PROCESSENTRY32W) -> i32;
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> HANDLE;
    fn QueryFullProcessImageNameW(h: HANDLE, flags: u32, buf: *mut u16, len: *mut u32) -> i32;
    fn GetProcessTimes(h: HANDLE, c: *mut FILETIME, e: *mut FILETIME, k: *mut FILETIME, u: *mut FILETIME) -> i32;
    fn TerminateProcess(h: HANDLE, code: u32) -> i32;
    fn CloseHandle(h: HANDLE) -> i32;
    fn GetLocalTime(t: *mut SYSTEMTIME);
    fn CreateJobObjectW(attr: *mut c_void, name: *const u16) -> HANDLE;
    fn AssignProcessToJobObject(job: HANDLE, process: HANDLE) -> i32;
    fn TerminateJobObject(job: HANDLE, code: u32) -> i32;
}

#[link(name = "iphlpapi")]
extern "system" {
    fn GetExtendedTcpTable(table: *mut c_void, size: *mut u32, order: i32, af: u32, class: i32, reserved: u32) -> u32;
}

#[link(name = "cfgmgr32")]
extern "system" {
    fn CM_Get_Device_ID_List_SizeW(len: *mut u32, filter: *const u16, flags: u32) -> u32;
    fn CM_Get_Device_ID_ListW(filter: *const u16, buf: *mut u16, len: u32, flags: u32) -> u32;
    fn CM_Locate_DevNodeW(inst: *mut u32, id: *const u16, flags: u32) -> u32;
    fn CM_Get_DevNode_Status(status: *mut u32, problem: *mut u32, inst: u32, flags: u32) -> u32;
    fn CM_Uninstall_DevNode(inst: u32, flags: u32) -> u32;
}

#[link(name = "advapi32")]
extern "system" {
    fn RegGetValueW(key: isize, sub: *const u16, value: *const u16, flags: u32, ty: *mut u32, data: *mut c_void,
                    len: *mut u32) -> i32;
    fn RegOpenKeyExW(key: isize, sub: *const u16, opts: u32, sam: u32, out: *mut isize) -> i32;
    fn RegCloseKey(key: isize) -> i32;
}

#[link(name = "version")]
extern "system" {
    fn GetFileVersionInfoSizeW(path: *const u16, handle: *mut u32) -> u32;
    fn GetFileVersionInfoW(path: *const u16, handle: u32, len: u32, data: *mut c_void) -> i32;
    fn VerQueryValueW(block: *const c_void, sub: *const u16, buf: *mut *mut c_void, len: *mut u32) -> i32;
}

#[link(name = "shell32")]
extern "system" {
    fn IsUserAnAdmin() -> i32;
}

pub fn is_admin() -> bool {
    // SAFETY: no arguments, returns BOOL.
    unsafe { IsUserAnAdmin() != 0 }
}

/// "YYYY-MM-DD HH:MM:SS" in local time.
pub fn local_time() -> String {
    let mut t = SYSTEMTIME::default();
    // SAFETY: `t` is a valid out-pointer.
    unsafe { GetLocalTime(&mut t) };
    format!("{:04}-{:02}-{:02} {:02}:{:02}:{:02}", t.year, t.month, t.day, t.hour, t.minute, t.second)
}

// ------------------------------------------------------------------ processes
/// (pid, exe file name) of every process (Toolhelp32 snapshot).
pub fn processes() -> Vec<(u32, String)> {
    let mut out = Vec::new();
    // SAFETY: snapshot handle is checked and closed; the entry struct has dwSize set.
    unsafe {
        let snap = CreateToolhelp32Snapshot(0x2, 0);
        if snap.is_null() || snap == INVALID_HANDLE {
            return out;
        }
        let mut e: PROCESSENTRY32W = std::mem::zeroed();
        e.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
        let mut ok = Process32FirstW(snap, &mut e);
        while ok != 0 {
            let n = e.szExeFile.iter().position(|c| *c == 0).unwrap_or(260);
            out.push((e.th32ProcessID, String::from_utf16_lossy(&e.szExeFile[..n])));
            ok = Process32NextW(snap, &mut e);
        }
        CloseHandle(snap);
    }
    out
}

fn with_process<T>(pid: u32, access: u32, f: impl FnOnce(HANDLE) -> T) -> Option<T> {
    if pid == 0 {
        return None;
    }
    // SAFETY: the handle is checked and always closed.
    unsafe {
        let h = OpenProcess(access, 0, pid);
        if h.is_null() {
            return None;
        }
        let r = f(h);
        CloseHandle(h);
        Some(r)
    }
}

const QUERY_LIMITED: u32 = 0x1000;

pub fn process_path(pid: u32) -> Option<PathBuf> {
    with_process(pid, QUERY_LIMITED, |h| {
        let mut buf = [0u16; 1024];
        let mut n = buf.len() as u32;
        // SAFETY: buffer and length describe valid writable memory.
        (unsafe { QueryFullProcessImageNameW(h, 0, buf.as_mut_ptr(), &mut n) } != 0)
            .then(|| PathBuf::from(String::from_utf16_lossy(&buf[..n as usize])))
    })
    .flatten()
}

/// Creation time (FILETIME as integer): with the pid, a stable process identity.
pub fn process_start_time(pid: u32) -> u64 {
    with_process(pid, QUERY_LIMITED, |h| {
        let mut t = [FILETIME::default(); 4];
        let [c, e, k, u] = &mut t;
        // SAFETY: four valid out-pointers.
        if unsafe { GetProcessTimes(h, c, e, k, u) } != 0 {
            ((t[0].hi as u64) << 32) | t[0].lo as u64
        } else {
            0
        }
    })
    .unwrap_or(0)
}

pub fn kill_pid(pid: u32) -> bool {
    // SAFETY: handle from OpenProcess with PROCESS_TERMINATE.
    with_process(pid, 0x0001, |h| unsafe { TerminateProcess(h, 1) } != 0).unwrap_or(false)
}

fn norm(p: &Path) -> String {
    p.to_string_lossy().replace('/', "\\").to_lowercase()
}

/// Processes with this exe name (case-insensitive), optionally only those whose full path
/// is inside `dir`. Never matches by name alone when a folder is given.
pub fn find_processes(name: &str, dir: Option<&Path>) -> Vec<(u32, Option<PathBuf>)> {
    let want = name.to_lowercase();
    let prefix = dir.map(|d| {
        let mut s = norm(d);
        if !s.ends_with('\\') {
            s.push('\\');
        }
        s
    });
    processes()
        .into_iter()
        .filter(|(_, exe)| exe.to_lowercase() == want)
        .map(|(pid, _)| (pid, process_path(pid)))
        .filter(|(_, path)| match (&prefix, path) {
            (None, _) => true,
            (Some(pre), Some(p)) => norm(p).starts_with(pre.as_str()),
            (Some(_), None) => false,
        })
        .collect()
}

// ------------------------------------------------------------------ network
/// (local address, port, owning pid) of IPv4 sockets listening on `port`.
pub fn tcp_listeners(port: u16) -> Vec<(Ipv4Addr, u16, u32)> {
    let mut res = Vec::new();
    let mut size = 0u32;
    // SAFETY: first call only reports the size; the second gets a buffer of that size.
    unsafe {
        GetExtendedTcpTable(std::ptr::null_mut(), &mut size, 0, 2, 3, 0);
        if size == 0 {
            return res;
        }
        let mut buf = vec![0u32; (size as usize + 64) / 4 + 1];
        size = (buf.len() * 4) as u32;
        if GetExtendedTcpTable(buf.as_mut_ptr() as *mut c_void, &mut size, 0, 2, 3, 0) != 0 {
            return res;
        }
        let n = buf[0] as usize;
        for i in 0..n {
            let row = &buf[1 + i * 6..1 + i * 6 + 6]; // state, laddr, lport, raddr, rport, pid
            let p = (((row[2] & 0xFF) << 8) | ((row[2] >> 8) & 0xFF)) as u16;
            if p == port {
                res.push((Ipv4Addr::from(u32::from_be(row[1])), p, row[5]));
            }
        }
    }
    res
}

pub fn port_open(port: u16) -> bool {
    TcpStream::connect_timeout(&SocketAddr::from(([127, 0, 0, 1], port)), Duration::from_millis(300)).is_ok()
}

// ------------------------------------------------------------------ plug and play
/// Device instance ids (optionally of one enumerator such as "ROOT" or "USB").
/// `present_only = false` also returns disconnected ("ghost") nodes.
pub fn device_ids(enumerator: Option<&str>, present_only: bool) -> Vec<String> {
    let flags = if present_only { 0x100 } else { 0 } | if enumerator.is_some() { 0x1 } else { 0 };
    let filter = enumerator.map(wide);
    let fp = filter.as_ref().map_or(std::ptr::null(), |f| f.as_ptr());
    let mut len = 0u32;
    // SAFETY: valid out-pointer and optional NUL-terminated filter.
    unsafe {
        if CM_Get_Device_ID_List_SizeW(&mut len, fp, flags) != 0 || len == 0 {
            return vec![];
        }
        let mut buf = vec![0u16; len as usize + 2];
        if CM_Get_Device_ID_ListW(fp, buf.as_mut_ptr(), buf.len() as u32, flags) != 0 {
            return vec![];
        }
        buf.split(|c| *c == 0).filter(|s| !s.is_empty()).map(String::from_utf16_lossy).collect()
    }
}

/// (present, problem code); problem 0 = working.
pub fn device_status(id: &str) -> (bool, u32) {
    let w = wide(id);
    let mut inst = 0u32;
    // SAFETY: valid NUL-terminated id and out-pointers.
    unsafe {
        if CM_Locate_DevNodeW(&mut inst, w.as_ptr(), 0) != 0 {
            return (false, 0);
        }
        let (mut st, mut prob) = (0u32, 0u32);
        if CM_Get_DevNode_Status(&mut st, &mut prob, inst, 0) != 0 {
            return (true, 0);
        }
        (true, if st & 0x400 != 0 { prob } else { 0 })
    }
}

/// Removes a disconnected (phantom) device node in-process (administrator only).
/// Present devices are never touched: CM_LOCATE_DEVNODE_PHANTOM finds them, but the
/// caller only passes ids that are not present.
pub fn remove_phantom(id: &str) -> bool {
    let w = wide(id);
    let mut inst = 0u32;
    // SAFETY: valid NUL-terminated id; flag 1 = CM_LOCATE_DEVNODE_PHANTOM.
    unsafe { CM_Locate_DevNodeW(&mut inst, w.as_ptr(), 1) == 0 && CM_Uninstall_DevNode(inst, 0) == 0 }
}

// ------------------------------------------------------------------ registry
pub const HKLM: isize = 0x8000_0002u32 as i32 as isize;

/// REG_SZ / REG_EXPAND_SZ / REG_MULTI_SZ value as strings. `view64`: Some(true) 64-bit view,
/// Some(false) 32-bit view, None default.
pub fn reg_strings(root: isize, key: &str, value: &str, view64: Option<bool>) -> Option<Vec<String>> {
    let (k, v) = (wide(key), wide(value));
    let view = match view64 { Some(true) => 0x10000, Some(false) => 0x20000, None => 0 };
    let flags = 0x2 | 0x4 | 0x20 | view; // RRF_RT_REG_SZ | REG_EXPAND_SZ | REG_MULTI_SZ
    let mut len = 0u32;
    // SAFETY: size query first, then a buffer of the reported size.
    unsafe {
        if RegGetValueW(root, k.as_ptr(), v.as_ptr(), flags, std::ptr::null_mut(), std::ptr::null_mut(), &mut len) != 0 {
            return None;
        }
        let mut buf = vec![0u16; len as usize / 2 + 2];
        len = (buf.len() * 2) as u32;
        if RegGetValueW(root, k.as_ptr(), v.as_ptr(), flags, std::ptr::null_mut(), buf.as_mut_ptr() as *mut c_void, &mut len) != 0 {
            return None;
        }
        buf.truncate(len as usize / 2);
        Some(buf.split(|c| *c == 0).filter(|s| !s.is_empty()).map(String::from_utf16_lossy).collect())
    }
}

pub fn reg_string(root: isize, key: &str, value: &str, view64: Option<bool>) -> Option<String> {
    reg_strings(root, key, value, view64).and_then(|v| v.into_iter().next())
}

pub fn reg_key_exists(root: isize, key: &str) -> bool {
    let k = wide(key);
    let mut h = 0isize;
    // SAFETY: valid key name and out-pointer; the key is closed again.
    unsafe {
        let ok = RegOpenKeyExW(root, k.as_ptr(), 0, 0x20019, &mut h) == 0; // KEY_READ
        if ok {
            RegCloseKey(h);
        }
        ok
    }
}

// ------------------------------------------------------------------ files
/// Fixed file version of a PE file.
pub fn file_version(path: &Path) -> Option<[u16; 4]> {
    let w = wide(&path.to_string_lossy());
    // SAFETY: buffer sized by GetFileVersionInfoSizeW; VerQueryValueW returns a pointer into it.
    unsafe {
        let size = GetFileVersionInfoSizeW(w.as_ptr(), std::ptr::null_mut());
        if size == 0 {
            return None;
        }
        let mut buf = vec![0u8; size as usize];
        if GetFileVersionInfoW(w.as_ptr(), 0, size, buf.as_mut_ptr() as *mut c_void) == 0 {
            return None;
        }
        let root = wide("\\");
        let mut p: *mut c_void = std::ptr::null_mut();
        let mut n = 0u32;
        if VerQueryValueW(buf.as_ptr() as *const c_void, root.as_ptr(), &mut p, &mut n) == 0 || n < 16 || p.is_null() {
            return None;
        }
        let fi = std::slice::from_raw_parts(p as *const u32, 4); // signature, struc, MS, LS
        Some([(fi[2] >> 16) as u16, fi[2] as u16, (fi[3] >> 16) as u16, fi[3] as u16])
    }
}

pub fn version_str(v: Option<[u16; 4]>) -> String {
    v.map(|v| format!("{}.{}.{}.{}", v[0], v[1], v[2], v[3])).unwrap_or_default()
}

// ------------------------------------------------------------------ child processes
/// Runs a program without a console window and returns (exit code, stdout + stderr).
/// -1 = could not start, -2 = timeout (the process is killed).
pub fn run_hidden(program: &Path, args: &[&str], timeout: Duration) -> (i32, String) {
    let child = Command::new(program)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .creation_flags(CREATE_NO_WINDOW)
        .spawn();
    let mut child = match child {
        Ok(c) => c,
        Err(e) => return (-1, format!("{}: {e}", program.display())),
    };
    let readers: Vec<_> = [child.stdout.take().map(|s| Box::new(s) as Box<dyn Read + Send>),
                           child.stderr.take().map(|s| Box::new(s) as Box<dyn Read + Send>)]
        .into_iter()
        .flatten()
        .map(|mut r| std::thread::spawn(move || {
            let mut v = Vec::new();
            let _ = r.read_to_end(&mut v);
            v
        }))
        .collect();
    let t0 = Instant::now();
    let code = loop {
        match child.try_wait() {
            Ok(Some(s)) => break s.code().unwrap_or(-1),
            Ok(None) if t0.elapsed() < timeout => std::thread::sleep(Duration::from_millis(15)),
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                break -2;
            }
        }
    };
    let mut out = Vec::new();
    for r in readers {
        out.extend(r.join().unwrap_or_default());
    }
    let text = String::from_utf8_lossy(&out).into_owned();
    if code == -2 {
        return (-2, format!("timeout after {}s", timeout.as_secs()));
    }
    (code, text)
}

/// A job object: every process assigned to it (and its children) can be stopped at once.
pub struct Job(HANDLE);

// SAFETY: a job handle can be used from any thread.
unsafe impl Send for Job {}
unsafe impl Sync for Job {}

impl Job {
    pub fn new() -> Option<Job> {
        // SAFETY: anonymous job with default security.
        let h = unsafe { CreateJobObjectW(std::ptr::null_mut(), std::ptr::null()) };
        (!h.is_null()).then_some(Job(h))
    }

    pub fn assign(&self, child: &std::process::Child) -> bool {
        use std::os::windows::io::AsRawHandle;
        // SAFETY: both handles are valid for the duration of the call.
        unsafe { AssignProcessToJobObject(self.0, child.as_raw_handle() as HANDLE) != 0 }
    }

    pub fn terminate(&self) -> bool {
        // SAFETY: valid job handle.
        unsafe { TerminateJobObject(self.0, 1) != 0 }
    }
}

impl Drop for Job {
    fn drop(&mut self) {
        // SAFETY: handle owned by this value.
        unsafe { CloseHandle(self.0) };
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sees_own_process_and_times() {
        let me = std::process::id();
        assert!(processes().iter().any(|(p, _)| *p == me));
        assert!(process_path(me).is_some());
        assert!(process_start_time(me) > 0);
        assert!(!local_time().is_empty());
    }

    #[test]
    fn run_hidden_captures_output_and_timeout() {
        let cmd = PathBuf::from(std::env::var("ComSpec").unwrap_or_else(|_| r"C:\Windows\System32\cmd.exe".into()));
        let (rc, out) = run_hidden(&cmd, &["/c", "echo", "hello"], Duration::from_secs(10));
        assert_eq!(rc, 0);
        assert!(out.contains("hello"));
        let (rc, _) = run_hidden(&cmd, &["/c", "ping", "-n", "5", "127.0.0.1"], Duration::from_millis(300));
        assert_eq!(rc, -2);
    }

    #[test]
    fn listener_table_and_kernel_version() {
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = l.local_addr().unwrap().port();
        let found = tcp_listeners(port);
        assert_eq!(found.first().map(|f| (f.0, f.2)), Some((Ipv4Addr::LOCALHOST, std::process::id())));
        assert!(port_open(port));
        let k32 = PathBuf::from(r"C:\Windows\System32\kernel32.dll");
        assert!(file_version(&k32).map(|v| v[0] >= 6).unwrap_or(false));
        assert!(!device_ids(Some("ROOT"), true).is_empty());
    }
}
