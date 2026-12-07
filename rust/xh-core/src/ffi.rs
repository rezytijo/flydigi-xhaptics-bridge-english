//! The only module with `unsafe`: thin wrappers over the Win32 functions we need.
//! Every wrapper validates its inputs and returns plain Rust values.
#![allow(non_snake_case, clippy::upper_case_acronyms)]

use std::ffi::c_void;
use std::sync::OnceLock;

pub type HMODULE = *mut c_void;
pub type FARPROC = *const c_void;

#[link(name = "kernel32")]
extern "system" {
    fn LoadLibraryW(name: *const u16) -> HMODULE;
    fn GetProcAddress(module: HMODULE, name: *const u8) -> FARPROC;
}

#[link(name = "winmm")]
extern "system" {
    fn timeBeginPeriod(ms: u32) -> u32;
    fn timeEndPeriod(ms: u32) -> u32;
}

pub fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

/// Loads a system DLL by name; None if absent.
pub fn load_library(name: &str) -> Option<usize> {
    let w = wide(name);
    // SAFETY: `w` is a valid NUL-terminated UTF-16 string that outlives the call.
    let h = unsafe { LoadLibraryW(w.as_ptr()) };
    (!h.is_null()).then_some(h as usize)
}

/// Export by name (NUL-terminated ASCII) or by ordinal (`ordinal` != 0).
pub fn proc_address(module: usize, name: Option<&[u8]>, ordinal: u16) -> Option<usize> {
    let ptr: *const u8 = match name {
        Some(n) => {
            assert!(n.last() == Some(&0), "proc name must be NUL-terminated");
            n.as_ptr()
        }
        None => ordinal as usize as *const u8, // MAKEINTRESOURCE
    };
    // SAFETY: `module` came from LoadLibraryW and is never freed; `ptr` is either a
    // NUL-terminated string or an ordinal in the low word, as GetProcAddress expects.
    let p = unsafe { GetProcAddress(module as HMODULE, ptr) };
    (!p.is_null()).then_some(p as usize)
}

/// 1 ms timer resolution for as long as the guard lives (high-rate sampling).
pub struct TimerResolution;

impl TimerResolution {
    pub fn one_ms() -> Self {
        // SAFETY: plain value call, paired with timeEndPeriod in Drop.
        unsafe { timeBeginPeriod(1) };
        TimerResolution
    }
}

impl Drop for TimerResolution {
    fn drop(&mut self) {
        // SAFETY: matches the timeBeginPeriod(1) in one_ms().
        unsafe { timeEndPeriod(1) };
    }
}

// ------------------------------------------------------------------ XInput
#[repr(C)]
#[derive(Clone, Copy, Default, Debug, PartialEq, Eq)]
pub struct XGamepad {
    pub buttons: u16,
    pub left_trigger: u8,
    pub right_trigger: u8,
    pub thumb_lx: i16,
    pub thumb_ly: i16,
    pub thumb_rx: i16,
    pub thumb_ry: i16,
}

#[repr(C)]
#[derive(Clone, Copy, Default, Debug)]
pub struct XState {
    pub packet: u32,
    pub gamepad: XGamepad,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct XVibration {
    left: u16,
    right: u16,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct XCaps {
    kind: u8,
    sub_type: u8,
    flags: u16,
    gamepad: XGamepad,
    vibration: XVibration,
}

/// XINPUT_CAPABILITIES_EX (undocumented, xinput1_4 ordinal 108).
#[repr(C)]
#[derive(Clone, Copy, Default)]
struct XCapsEx {
    caps: XCaps,
    vendor_id: u16,
    product_id: u16,
    product_version: u16,
    unknown1: u16,
    unknown2: u32,
}

type GetStateFn = unsafe extern "system" fn(u32, *mut XState) -> u32;
type SetStateFn = unsafe extern "system" fn(u32, *mut XVibration) -> u32;
type GetCapsExFn = unsafe extern "system" fn(u32, u32, u32, *mut XCapsEx) -> u32;

struct XInputApi {
    get_state: GetStateFn,
    set_state: SetStateFn,
    caps_ex: Option<GetCapsExFn>,
    dll: &'static str,
}

fn api() -> Option<&'static XInputApi> {
    static API: OnceLock<Option<XInputApi>> = OnceLock::new();
    API.get_or_init(|| {
        for dll in ["xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"] {
            let Some(m) = load_library(dll) else { continue };
            let (Some(gs), Some(ss)) = (
                proc_address(m, Some(b"XInputGetState\0"), 0),
                proc_address(m, Some(b"XInputSetState\0"), 0),
            ) else {
                continue;
            };
            let cx = if dll == "xinput1_4.dll" { proc_address(m, None, 108) } else { None };
            // SAFETY: the addresses are the documented exports with exactly these signatures.
            return Some(unsafe {
                XInputApi {
                    get_state: std::mem::transmute::<usize, GetStateFn>(gs),
                    set_state: std::mem::transmute::<usize, SetStateFn>(ss),
                    caps_ex: cx.map(|p| std::mem::transmute::<usize, GetCapsExFn>(p)),
                    dll,
                }
            });
        }
        None
    })
    .as_ref()
}

pub fn xinput_dll() -> Option<&'static str> {
    api().map(|a| a.dll)
}

pub fn xinput_state(slot: u32) -> Option<XState> {
    let a = api()?;
    if slot > 3 {
        return None;
    }
    let mut s = XState::default();
    // SAFETY: `s` is a valid, writable XINPUT_STATE.
    (unsafe { (a.get_state)(slot, &mut s) } == 0).then_some(s)
}

/// (vendor id, product id, subtype) via XInputGetCapabilitiesEx; None if unavailable.
pub fn xinput_ids(slot: u32) -> Option<(u16, u16, u8)> {
    let a = api()?;
    let f = a.caps_ex?;
    if slot > 3 {
        return None;
    }
    let mut c = XCapsEx::default();
    // SAFETY: `c` is a valid, writable XINPUT_CAPABILITIES_EX; first arg must be 1.
    let ok = unsafe { f(1, slot, 0, &mut c) } == 0;
    (ok && c.vendor_id != 0).then_some((c.vendor_id, c.product_id, c.caps.sub_type))
}

pub fn xinput_vibrate(slot: u32, left: u16, right: u16) -> bool {
    let Some(a) = api() else { return false };
    if slot > 3 {
        return false;
    }
    let mut v = XVibration { left, right };
    // SAFETY: `v` is a valid XINPUT_VIBRATION.
    unsafe { (a.set_state)(slot, &mut v) == 0 }
}
