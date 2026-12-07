//! X-Haptic Bridge (Rust host) - option A: the existing HTML dashboard in WebView2.
//!
//! * The WebView exists only while the window is open. Closing the window (X) hides it to
//!   the tray and drops the WebView, so a tray-only app holds just the Rust backend.
//! * `window.pywebview.api.<name>(...)` is provided by a small shim, so ui/app.js runs as-is.
//! * Every API call runs on a worker thread; replies return to the page via the event loop.
#![windows_subsystem = "windows"]

mod api;

use serde_json::Value;
use std::borrow::Cow;
use std::path::Path;
use tao::event::{Event, StartCause, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy};
use tao::window::{Theme, Window, WindowBuilder};
use tray_icon::menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem};
use tray_icon::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use wry::http::{header::CONTENT_TYPE, Request, Response, StatusCode};
use wry::{WebContext, WebView, WebViewBuilder};

const START_URL: &str = "http://xh.localhost/index.html";

/// Makes `window.pywebview.api` exist before app.js runs.
const SHIM: &str = r#"(() => {
  let seq = 0; const pending = new Map();
  window.__xhReply = (id, value) => { const p = pending.get(id); if (p) { pending.delete(id); p(value); } };
  const api = new Proxy({}, { get: (_, name) => (...args) => new Promise((resolve) => {
    const id = ++seq; pending.set(id, resolve);
    window.ipc.postMessage(JSON.stringify({ id, name: String(name), args }));
  }) });
  window.pywebview = { api };
  const ready = () => window.dispatchEvent(new Event('pywebviewready'));
  if (document.readyState === 'loading') window.addEventListener('DOMContentLoaded', ready); else ready();
})();"#;

enum UserEvent {
    Reply(u64, String),
    Main(api::MainAction),
    Menu(MenuEvent),
    Tray(TrayIconEvent),
    Show,
}

fn mime(path: &str) -> &'static str {
    match Path::new(path).extension().and_then(|e| e.to_str()).unwrap_or("") {
        "html" => "text/html; charset=utf-8",
        "js" => "text/javascript; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "ico" => "image/x-icon",
        "json" => "application/json",
        "woff2" => "font/woff2",
        _ => "application/octet-stream",
    }
}

/// Serves ui\ files only (no "..", no absolute paths).
fn serve(req: Request<Vec<u8>>) -> Response<Cow<'static, [u8]>> {
    let path = req.uri().path().trim_start_matches('/');
    let path = if path.is_empty() { "index.html" } else { path };
    let safe = !path.split(['/', '\\']).any(|p| p == ".." || p.contains(':'));
    let file = api::ctx().ui_dir.join(path);
    match (safe, std::fs::read(&file)) {
        (true, Ok(bytes)) => Response::builder()
            .header(CONTENT_TYPE, mime(path))
            .header("Cache-Control", "no-store")
            .body(Cow::Owned(bytes))
            .unwrap(),
        _ => Response::builder().status(StatusCode::NOT_FOUND).body(Cow::Borrowed(&b"not found"[..])).unwrap(),
    }
}

fn build_webview(window: &Window, web_ctx: &mut WebContext, proxy: EventLoopProxy<UserEvent>) -> wry::Result<WebView> {
    let dark = api::is_dark_theme();
    WebViewBuilder::new_with_web_context(web_ctx)
        .with_custom_protocol("xh".into(), |_id, req| serve(req))
        .with_initialization_script(SHIM)
        .with_background_color(if dark { (11, 17, 32, 255) } else { (248, 250, 252, 255) })
        .with_devtools(std::env::var_os("XHAPTIC_DEBUG").is_some())
        .with_navigation_handler(|url| url.starts_with("http://xh.localhost/"))
        .with_ipc_handler(move |req: Request<String>| {
            let Ok(msg) = serde_json::from_str::<Value>(req.body()) else { return };
            let id = msg["id"].as_u64().unwrap_or(0);
            let name = msg["name"].as_str().unwrap_or("").to_string();
            let args = msg["args"].as_array().cloned().unwrap_or_default();
            let proxy = proxy.clone();
            std::thread::spawn(move || {
                let (reply, action) = api::dispatch(&name, &args);
                let _ = proxy.send_event(UserEvent::Reply(id, reply.to_string()));
                if let Some(a) = action {
                    let _ = proxy.send_event(UserEvent::Main(a));
                }
            });
        })
        .with_url(START_URL)
        .build(window)
}

#[link(name = "kernel32")]
extern "system" {
    fn CreateMutexW(attr: *mut std::ffi::c_void, owner: i32, name: *const u16) -> *mut std::ffi::c_void;
    fn CreateEventW(attr: *mut std::ffi::c_void, manual: i32, initial: i32, name: *const u16) -> *mut std::ffi::c_void;
    fn SetEvent(h: *mut std::ffi::c_void) -> i32;
    fn WaitForSingleObject(h: *mut std::ffi::c_void, ms: u32) -> u32;
    fn GetLastError() -> u32;
    fn CloseHandle(h: *mut std::ffi::c_void) -> i32;
}

/// One instance per user session. A second launch signals the first one to show its
/// window (named event) and exits. The Python toolkit uses its own mutex name.
fn single_instance(proxy_slot: &std::sync::Arc<std::sync::Mutex<Option<EventLoopProxy<UserEvent>>>>) -> bool {
    let name = xh_core::ffi::wide(r"Local\xhaptic-rust-preview");
    let ev_name = xh_core::ffi::wide(r"Local\xhaptic-rust-preview-show");
    // After "Restart as administrator" the old instance may still be exiting: wait for it.
    let wait_old = std::env::args().any(|a| a == "--elevated");
    // SAFETY: valid NUL-terminated names; handles are kept for the process lifetime.
    unsafe {
        let mut h = CreateMutexW(std::ptr::null_mut(), 0, name.as_ptr());
        let mut first = !h.is_null() && GetLastError() != 183; // ERROR_ALREADY_EXISTS
        let t0 = std::time::Instant::now();
        while !first && wait_old && t0.elapsed() < std::time::Duration::from_secs(15) {
            if !h.is_null() {
                CloseHandle(h);
            }
            std::thread::sleep(std::time::Duration::from_millis(200));
            h = CreateMutexW(std::ptr::null_mut(), 0, name.as_ptr());
            first = !h.is_null() && GetLastError() != 183;
        }
        let ev = CreateEventW(std::ptr::null_mut(), 0, 0, ev_name.as_ptr());
        if !first {
            if !ev.is_null() {
                SetEvent(ev);
            }
            return false;
        }
        let ev = ev as usize;
        let slot = proxy_slot.clone();
        std::thread::spawn(move || loop {
            if WaitForSingleObject(ev as *mut std::ffi::c_void, 0xFFFF_FFFF) == 0 {
                if let Some(p) = slot.lock().unwrap().as_ref() {
                    let _ = p.send_event(UserEvent::Show);
                }
            }
        });
        true
    }
}

/// Stops the bridge (it needs the event loop to stay responsive), then exits.
fn exit_after_stop(proxy: &EventLoopProxy<UserEvent>) {
    let p = proxy.clone();
    std::thread::spawn(move || {
        api::shutdown();
        let _ = p.send_event(UserEvent::Main(api::MainAction::Exit));
    });
}

fn main() {
    let proxy_slot = std::sync::Arc::new(std::sync::Mutex::new(None));
    if !single_instance(&proxy_slot) {
        return;
    }
    let start_hidden = std::env::args().any(|a| a == "--tray");
    let event_loop = EventLoopBuilder::<UserEvent>::with_user_event().build();
    let proxy = event_loop.create_proxy();
    *proxy_slot.lock().unwrap() = Some(proxy.clone());

    let window = WindowBuilder::new()
        .with_title("X-Haptic Bridge Toolkit")
        .with_inner_size(tao::dpi::LogicalSize::new(1180.0, 780.0))
        .with_min_inner_size(tao::dpi::LogicalSize::new(900.0, 600.0))
        .with_theme(Some(if api::is_dark_theme() { Theme::Dark } else { Theme::Light }))
        .with_visible(!start_hidden)
        .build(&event_loop)
        .expect("create window");

    let data_dir = std::env::var_os("LOCALAPPDATA")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(std::env::temp_dir)
        .join("X-Haptic-Bridge")
        .join("webview2");
    let mut web_ctx = WebContext::new(Some(data_dir));
    let mut webview: Option<WebView> =
        if start_hidden { None } else { build_webview(&window, &mut web_ctx, proxy.clone()).ok() };

    // Tray icon + menu.
    let open_item = MenuItem::new("Open Dashboard", true, None);
    let exit_item = MenuItem::new("Exit", true, None);
    let menu = Menu::new();
    let _ = menu.append_items(&[&open_item, &PredefinedMenuItem::separator(), &exit_item]);
    let icon = tray_icon::Icon::from_path(api::ctx().app_dir.join("assets").join("icon.ico"), None).ok();
    let mut tray_builder = TrayIconBuilder::new().with_menu(Box::new(menu)).with_tooltip(api::APP_NAME);
    if let Some(i) = icon {
        tray_builder = tray_builder.with_icon(i);
    }
    let mut tray = None;
    let mut tray_builder = Some(tray_builder);
    {
        let p = proxy.clone();
        MenuEvent::set_event_handler(Some(std::sync::Arc::new(move |e: MenuEvent| {
            let _ = p.send_event(UserEvent::Menu(e));
        })));
        let p = proxy.clone();
        TrayIconEvent::set_event_handler(Some(move |e| {
            let _ = p.send_event(UserEvent::Tray(e));
        }));
    }
    let (open_id, exit_id) = (open_item.id().clone(), exit_item.id().clone());

    event_loop.run(move |event, _, control_flow| {
        *control_flow = ControlFlow::Wait;
        let show = |webview: &mut Option<WebView>, web_ctx: &mut WebContext| {
            window.set_visible(true);
            window.set_minimized(false);
            window.set_focus();
            if webview.is_none() {
                *webview = build_webview(&window, web_ctx, proxy.clone()).ok();
            }
        };
        match event {
            Event::NewEvents(StartCause::Init) => {
                tray = tray_builder.take().and_then(|b| b.build().ok()); // tray must be created after the loop starts
                let auto = std::env::args().any(|a| a == "--start")
                    || xh_core::settings::load()["start_bridge_on_launch"].as_bool().unwrap_or(false);
                if auto && xh_core::win::is_admin() {
                    api::service().start("manual");
                }
            }
            Event::WindowEvent { event: WindowEvent::CloseRequested, .. } => {
                if xh_core::settings::load()["close_to_tray"].as_bool().unwrap_or(true) && tray.is_some() {
                    window.set_visible(false);
                    webview = None; // frees WebView2 while the app sits in the tray
                } else {
                    window.set_visible(false);
                    exit_after_stop(&proxy);
                }
            }
            Event::UserEvent(UserEvent::Reply(id, json)) => {
                if let Some(w) = &webview {
                    let _ = w.evaluate_script(&format!("window.__xhReply({id},{json})"));
                }
            }
            Event::UserEvent(UserEvent::Main(a)) => match a {
                api::MainAction::HideWindow => {
                    window.set_visible(false);
                    webview = None;
                }
                api::MainAction::MinimizeWindow => window.set_minimized(true),
                api::MainAction::Exit => *control_flow = ControlFlow::Exit,
            },
            Event::UserEvent(UserEvent::Show) => show(&mut webview, &mut web_ctx),
            Event::UserEvent(UserEvent::Menu(e)) => {
                if e.id == open_id {
                    show(&mut webview, &mut web_ctx);
                } else if e.id == exit_id {
                    window.set_visible(false);
                    exit_after_stop(&proxy);
                }
            }
            Event::UserEvent(UserEvent::Tray(TrayIconEvent::Click {
                button: MouseButton::Left, button_state: MouseButtonState::Up, ..
            })) => show(&mut webview, &mut web_ctx),
            _ => {}
        }
    });
}
