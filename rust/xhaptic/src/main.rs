//! Phase 0 spike B: plain Win32 window + native buttons + GDI drawing (no GPU driver).
//! Same features as the egui spike: pad list, sticks, triggers, circularity, polling rate.
#![windows_subsystem = "windows"]
#![allow(non_snake_case, clippy::upper_case_acronyms)]

use std::ffi::c_void;
use std::sync::{mpsc, Mutex};
use xh_core::gamepad::{self, CircularityTest, PollRate};

type HWND = *mut c_void;
type HDC = *mut c_void;
type HGDIOBJ = *mut c_void;
type WPARAM = usize;
type LPARAM = isize;
type LRESULT = isize;

#[repr(C)]
struct WNDCLASSEXW {
    cbSize: u32,
    style: u32,
    lpfnWndProc: unsafe extern "system" fn(HWND, u32, WPARAM, LPARAM) -> LRESULT,
    cbClsExtra: i32,
    cbWndExtra: i32,
    hInstance: *mut c_void,
    hIcon: *mut c_void,
    hCursor: *mut c_void,
    hbrBackground: *mut c_void,
    lpszMenuName: *const u16,
    lpszClassName: *const u16,
    hIconSm: *mut c_void,
}
#[repr(C)]
#[derive(Default, Clone, Copy)]
struct RECT {
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
}
#[repr(C)]
#[derive(Clone, Copy)]
struct POINT {
    x: i32,
    y: i32,
}
#[repr(C)]
struct MSG {
    hwnd: HWND,
    message: u32,
    wParam: WPARAM,
    lParam: LPARAM,
    time: u32,
    pt: POINT,
    private: u32,
}
#[repr(C)]
struct PAINTSTRUCT {
    hdc: HDC,
    fErase: i32,
    rcPaint: RECT,
    fRestore: i32,
    fIncUpdate: i32,
    rgbReserved: [u8; 32],
}

#[link(name = "user32")]
extern "system" {
    fn RegisterClassExW(c: *const WNDCLASSEXW) -> u16;
    fn CreateWindowExW(ex: u32, cls: *const u16, name: *const u16, style: u32, x: i32, y: i32, w: i32, h: i32,
                       parent: HWND, menu: *mut c_void, inst: *mut c_void, param: *mut c_void) -> HWND;
    fn DefWindowProcW(h: HWND, m: u32, w: WPARAM, l: LPARAM) -> LRESULT;
    fn GetMessageW(m: *mut MSG, h: HWND, a: u32, b: u32) -> i32;
    fn TranslateMessage(m: *const MSG) -> i32;
    fn DispatchMessageW(m: *const MSG) -> LRESULT;
    fn PostQuitMessage(code: i32);
    fn SetTimer(h: HWND, id: usize, ms: u32, f: *mut c_void) -> usize;
    fn InvalidateRect(h: HWND, r: *const RECT, erase: i32) -> i32;
    fn BeginPaint(h: HWND, p: *mut PAINTSTRUCT) -> HDC;
    fn EndPaint(h: HWND, p: *const PAINTSTRUCT) -> i32;
    fn GetClientRect(h: HWND, r: *mut RECT) -> i32;
    fn LoadCursorW(i: *mut c_void, name: usize) -> *mut c_void;
    fn FillRect(dc: HDC, r: *const RECT, br: HGDIOBJ) -> i32;
    fn SetProcessDpiAwarenessContext(v: isize) -> i32;
    fn GetDpiForWindow(h: HWND) -> u32;
    fn SetWindowTextW(h: HWND, s: *const u16) -> i32;
    fn SendMessageW(h: HWND, m: u32, w: WPARAM, l: LPARAM) -> LRESULT;
}
#[link(name = "gdi32")]
extern "system" {
    fn CreateSolidBrush(c: u32) -> HGDIOBJ;
    fn CreatePen(style: i32, w: i32, c: u32) -> HGDIOBJ;
    fn SelectObject(dc: HDC, o: HGDIOBJ) -> HGDIOBJ;
    fn DeleteObject(o: HGDIOBJ) -> i32;
    fn Ellipse(dc: HDC, l: i32, t: i32, r: i32, b: i32) -> i32;
    fn MoveToEx(dc: HDC, x: i32, y: i32, p: *mut POINT) -> i32;
    fn LineTo(dc: HDC, x: i32, y: i32) -> i32;
    fn Polygon(dc: HDC, p: *const POINT, n: i32) -> i32;
    fn TextOutW(dc: HDC, x: i32, y: i32, s: *const u16, n: i32) -> i32;
    fn SetBkMode(dc: HDC, m: i32) -> i32;
    fn SetTextColor(dc: HDC, c: u32) -> u32;
    fn CreateCompatibleDC(dc: HDC) -> HDC;
    fn CreateCompatibleBitmap(dc: HDC, w: i32, h: i32) -> HGDIOBJ;
    fn BitBlt(d: HDC, x: i32, y: i32, w: i32, h: i32, s: HDC, sx: i32, sy: i32, op: u32) -> i32;
    fn DeleteDC(dc: HDC) -> i32;
    fn GetStockObject(i: i32) -> HGDIOBJ;
    fn CreateFontW(h: i32, w: i32, e: i32, o: i32, weight: i32, i: u32, u: u32, s: u32, cs: u32, op: u32, cp: u32,
                   q: u32, pf: u32, face: *const u16) -> HGDIOBJ;
}
#[link(name = "kernel32")]
extern "system" {
    fn GetModuleHandleW(n: *const u16) -> *mut c_void;
}

const fn rgb(r: u8, g: u8, b: u8) -> u32 {
    r as u32 | (g as u32) << 8 | (b as u32) << 16
}
const BG: u32 = rgb(11, 17, 32);
const CARD: u32 = rgb(24, 32, 52);
const LINE: u32 = rgb(70, 82, 110);
const ACCENT: u32 = rgb(96, 165, 250);
const OK: u32 = rgb(34, 197, 94);
const TEXT: u32 = rgb(226, 232, 240);
const MUTED: u32 = rgb(148, 163, 184);
const ID_CIRC: usize = 101;
const ID_POLL: usize = 102;
const ID_RESET: usize = 103;

struct State {
    slot: u32,
    circ: Option<CircularityTest>,
    poll_rx: Option<mpsc::Receiver<Option<PollRate>>>,
    poll_text: String,
    btn_circ: usize,
    font: usize,
}
static STATE: Mutex<Option<State>> = Mutex::new(None);

fn w(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

unsafe fn text(dc: HDC, x: i32, y: i32, s: &str, color: u32) {
    let v: Vec<u16> = s.encode_utf16().collect();
    SetTextColor(dc, color);
    TextOutW(dc, x, y, v.as_ptr(), v.len() as i32);
}

unsafe fn stick(dc: HDC, cx: i32, cy: i32, r: i32, x: i16, y: i16, trace: Option<&[Option<f64>]>, s: f32) {
    let card = CreateSolidBrush(CARD);
    let pen = CreatePen(0, 1, LINE);
    let old_b = SelectObject(dc, card);
    let old_p = SelectObject(dc, pen);
    Ellipse(dc, cx - r, cy - r, cx + r, cy + r);
    MoveToEx(dc, cx - r, cy, std::ptr::null_mut());
    LineTo(dc, cx + r, cy);
    MoveToEx(dc, cx, cy - r, std::ptr::null_mut());
    LineTo(dc, cx, cy + r);
    if let Some(bins) = trace {
        let n = bins.len() as f64;
        let pts: Vec<POINT> = bins
            .iter()
            .enumerate()
            .filter_map(|(i, v)| {
                v.map(|rad| {
                    let a = (i as f64 + 0.5) * std::f64::consts::TAU / n;
                    let rr = rad.min(1.15) * r as f64;
                    POINT { x: cx + (rr * a.cos()) as i32, y: cy - (rr * a.sin()) as i32 }
                })
            })
            .collect();
        if pts.len() > 2 {
            let tp = CreatePen(0, (2.0 * s) as i32, OK);
            let op = SelectObject(dc, tp);
            SelectObject(dc, GetStockObject(5)); // NULL_BRUSH
            Polygon(dc, pts.as_ptr(), pts.len() as i32);
            SelectObject(dc, op);
            DeleteObject(tp);
        }
    }
    let (nx, ny) = (gamepad::normalize(x), gamepad::normalize(y));
    let (dx, dy) = (cx + (nx * r as f64) as i32, cy - (ny * r as f64) as i32);
    let ap = CreatePen(0, (2.0 * s) as i32, ACCENT);
    let ab = CreateSolidBrush(ACCENT);
    SelectObject(dc, ap);
    SelectObject(dc, ab);
    MoveToEx(dc, cx, cy, std::ptr::null_mut());
    LineTo(dc, dx, dy);
    let d = (6.0 * s) as i32;
    Ellipse(dc, dx - d, dy - d, dx + d, dy + d);
    SelectObject(dc, old_b);
    SelectObject(dc, old_p);
    DeleteObject(card);
    DeleteObject(pen);
    DeleteObject(ap);
    DeleteObject(ab);
}

unsafe fn paint(hwnd: HWND, dc: HDC) {
    let mut rc = RECT::default();
    GetClientRect(hwnd, &mut rc);
    let s = GetDpiForWindow(hwnd) as f32 / 96.0;
    let sc = |v: f32| (v * s) as i32;
    let bg = CreateSolidBrush(BG);
    FillRect(dc, &rc, bg);
    DeleteObject(bg);
    SetBkMode(dc, 1);
    let mut st = STATE.lock().unwrap();
    let st = st.as_mut().unwrap();
    SelectObject(dc, st.font as HGDIOBJ);
    if let Some(rx) = &st.poll_rx {
        if let Ok(r) = rx.try_recv() {
            st.poll_text = match r {
                Some(r) if r.hz > 0 => format!(
                    "Polling rate: {}  (measured {} Hz, peak {} Hz)",
                    if r.nominal > 0 { format!("{} Hz", r.nominal) } else { format!("~{} Hz", r.hz) },
                    r.hz,
                    r.peak_hz
                ),
                _ => "No movement detected. Move a stick while measuring.".into(),
            };
            st.poll_rx = None;
        }
    }
    let pads = xh_core::scan_pads();
    text(dc, sc(16.0), sc(54.0), "Controllers", TEXT);
    let mut y = sc(76.0);
    if pads.is_empty() {
        text(dc, sc(16.0), y, "No XInput controller connected.", MUTED);
    }
    for p in &pads {
        if !pads.iter().any(|q| q.slot == st.slot) && !p.is_virtual {
            st.slot = p.slot;
        }
        let ids = p.ids.map(|(v, q)| format!("{v:04X}:{q:04X}")).unwrap_or_default();
        let mark = if p.slot == st.slot { ">" } else { " " };
        text(dc, sc(16.0), y, &format!("{mark} Slot {} - {} {}", p.slot, p.name, ids),
             if p.is_virtual { MUTED } else { TEXT });
        y += sc(20.0);
    }
    text(dc, sc(16.0), y + sc(4.0), &st.poll_text, ACCENT);
    let Some(pad) = pads.iter().find(|p| p.slot == st.slot) else { return };
    let g = pad.state.gamepad;
    let snap = st.circ.as_ref().map(|c| c.snapshot());
    let r = sc(70.0);
    let top = y + sc(40.0) + r;
    for (i, (label, x, yv, tr)) in [
        ("Left stick", g.thumb_lx, g.thumb_ly, snap.as_ref().map(|s| s.ls.clone())),
        ("Right stick", g.thumb_rx, g.thumb_ry, snap.as_ref().map(|s| s.rs.clone())),
    ]
    .into_iter()
    .enumerate()
    {
        let cx = sc(100.0) + i as i32 * sc(200.0);
        text(dc, cx - r, top - r - sc(22.0), label, TEXT);
        stick(dc, cx, top, r, x, yv, tr.as_deref(), s);
        text(dc, cx - r, top + r + sc(8.0),
             &format!("X {:+.3}  Y {:+.3}", gamepad::normalize(x), gamepad::normalize(yv)), MUTED);
        if let Some(bins) = tr.as_deref() {
            let c = gamepad::circ_summary(bins);
            let t = match c.avg_error {
                Some(e) => format!("Avg error {e:.1}%  coverage {}%", c.coverage),
                None => "Rotate along the edge...".into(),
            };
            text(dc, cx - r, top + r + sc(28.0), &t, OK);
        }
    }
    let tx = sc(440.0);
    text(dc, tx, top - r - sc(22.0), "Triggers", TEXT);
    for (i, (n, v)) in [("LT", g.left_trigger), ("RT", g.right_trigger)].into_iter().enumerate() {
        let yy = top - r + i as i32 * sc(34.0);
        let back = CreateSolidBrush(CARD);
        let fill = CreateSolidBrush(ACCENT);
        let full = RECT { left: tx + sc(30.0), top: yy, right: tx + sc(230.0), bottom: yy + sc(18.0) };
        FillRect(dc, &full, back);
        let part = RECT { right: full.left + ((full.right - full.left) as f32 * v as f32 / 255.0) as i32, ..full };
        FillRect(dc, &part, fill);
        DeleteObject(back);
        DeleteObject(fill);
        text(dc, tx, yy, &format!("{n}"), TEXT);
        text(dc, tx + sc(240.0), yy, &format!("{v}"), MUTED);
    }
    text(dc, tx, top + sc(10.0), &format!("Buttons 0x{:04X}", g.buttons), MUTED);
    text(dc, tx, top + sc(30.0), &format!("Packet #{}", pad.state.packet), MUTED);
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    match msg {
        0x0001 => {
            // WM_CREATE: native push buttons
            let s = GetDpiForWindow(hwnd) as f32 / 96.0;
            let sc = |v: f32| (v * s) as i32;
            let btn = |label: &str, x: f32, wdt: f32, id: usize| {
                let h = CreateWindowExW(0, w("BUTTON").as_ptr(), w(label).as_ptr(), 0x5000_0000, sc(x), sc(12.0),
                                        sc(wdt), sc(30.0), hwnd, id as *mut c_void, GetModuleHandleW(std::ptr::null()),
                                        std::ptr::null_mut());
                let f = STATE.lock().unwrap().as_ref().unwrap().font;
                SendMessageW(h, 0x0030, f, 1); // WM_SETFONT
                h as usize
            };
            let c = btn("Circularity Test", 16.0, 150.0, ID_CIRC);
            btn("Reset", 172.0, 80.0, ID_RESET);
            btn("Measure Polling Rate", 258.0, 180.0, ID_POLL);
            STATE.lock().unwrap().as_mut().unwrap().btn_circ = c;
            SetTimer(hwnd, 1, 16, std::ptr::null_mut());
            0
        }
        0x0111 => {
            // WM_COMMAND
            let mut g = STATE.lock().unwrap();
            let st = g.as_mut().unwrap();
            match wp & 0xFFFF {
                ID_CIRC => {
                    st.circ = if st.circ.is_some() { None } else { Some(CircularityTest::start(st.slot)) };
                    let label = if st.circ.is_some() { "Stop Circularity" } else { "Circularity Test" };
                    SetWindowTextW(st.btn_circ as HWND, w(label).as_ptr());
                }
                ID_RESET => {
                    if let Some(c) = &st.circ {
                        c.reset();
                    }
                }
                ID_POLL if st.poll_rx.is_none() => {
                    let (tx, rx) = mpsc::channel();
                    let slot = st.slot;
                    std::thread::spawn(move || {
                        let _ = tx.send(gamepad::measure_poll_rate(slot, 3.0));
                    });
                    st.poll_rx = Some(rx);
                    st.poll_text = "Measuring for 3 s: move a stick in circles...".into();
                }
                _ => {}
            }
            0
        }
        0x0113 => {
            InvalidateRect(hwnd, std::ptr::null(), 0); // WM_TIMER
            0
        }
        0x0014 => 1, // WM_ERASEBKGND: painted with double buffering
        0x000F => {
            let mut ps: PAINTSTRUCT = std::mem::zeroed();
            let dc = BeginPaint(hwnd, &mut ps);
            let mut rc = RECT::default();
            GetClientRect(hwnd, &mut rc);
            let mem = CreateCompatibleDC(dc);
            let bmp = CreateCompatibleBitmap(dc, rc.right, rc.bottom);
            let old = SelectObject(mem, bmp);
            paint(hwnd, mem);
            BitBlt(dc, 0, 0, rc.right, rc.bottom, mem, 0, 0, 0x00CC_0020);
            SelectObject(mem, old);
            DeleteObject(bmp);
            DeleteDC(mem);
            EndPaint(hwnd, &ps);
            0
        }
        0x0002 => {
            PostQuitMessage(0);
            0
        }
        _ => DefWindowProcW(hwnd, msg, wp, lp),
    }
}

fn main() {
    unsafe {
        SetProcessDpiAwarenessContext(-4); // per-monitor v2
        let font = CreateFontW(-15, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, w("Segoe UI").as_ptr());
        *STATE.lock().unwrap() = Some(State {
            slot: 0,
            circ: None,
            poll_rx: None,
            poll_text: String::new(),
            btn_circ: 0,
            font: font as usize,
        });
        let inst = GetModuleHandleW(std::ptr::null());
        let cls = w("XHapticW32");
        let wc = WNDCLASSEXW {
            cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
            style: 3,
            lpfnWndProc: wndproc,
            cbClsExtra: 0,
            cbWndExtra: 0,
            hInstance: inst,
            hIcon: std::ptr::null_mut(),
            hCursor: LoadCursorW(std::ptr::null_mut(), 32512),
            hbrBackground: std::ptr::null_mut(),
            lpszMenuName: std::ptr::null(),
            lpszClassName: cls.as_ptr(),
            hIconSm: std::ptr::null_mut(),
        };
        RegisterClassExW(&wc);
        CreateWindowExW(0, cls.as_ptr(), w("X-Haptic Bridge (Rust, Win32)").as_ptr(), 0x10CF_0000, 100, 100, 960,
                        560, std::ptr::null_mut(), std::ptr::null_mut(), inst, std::ptr::null_mut());
        let mut msg: MSG = std::mem::zeroed();
        while GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0) > 0 {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
}
