//! Runs the bridge service without the dashboard and prints what it does.
//!
//!   cargo run --release -p xh-core --example bridge_probe            status only
//!   cargo run --release -p xh-core --example bridge_probe -- start   start, wait, print events
//!   cargo run --release -p xh-core --example bridge_probe -- cycle   start, then stop again
//!
//! Start needs an elevated prompt (Administrator), like the dashboard.
use std::time::{Duration, Instant};
use xh_core::bridge::{Service, State};

fn main() {
    let app_dir = std::env::current_dir().unwrap();
    let svc = Service::new(&app_dir);
    let mode = std::env::args().nth(1).unwrap_or_default();
    println!("bridge folder : {}", svc.layout.dir.display());
    println!("server        : {} (exe mode: {})", svc.layout.server_file.display(), svc.layout.exe_mode);
    println!("engine        : {}", svc.layout.engine_exe().display());
    println!("admin         : {}", xh_core::win::is_admin());
    if mode == "start" || mode == "cycle" {
        let t0 = Instant::now();
        println!("{:?}", svc.start("probe"));
        let mut last = String::new();
        while matches!(svc.state(), State::Starting) && t0.elapsed() < Duration::from_secs(90) {
            let step = svc.snapshot(true)["step"].as_str().unwrap_or("").to_string();
            if step != last {
                println!("{:>6.2} s  {step}", t0.elapsed().as_secs_f64());
                last = step;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        println!("{:>6.2} s  -> {:?}", t0.elapsed().as_secs_f64(), svc.state());
        if svc.state() == State::Running {
            std::thread::sleep(Duration::from_secs(12)); // let the stream watcher report
        }
    }
    let snap = svc.snapshot(false);
    println!("events:");
    for e in snap["events"].as_array().into_iter().flatten() {
        println!("  {}", e.as_str().unwrap_or(""));
    }
    let mut short = snap.clone();
    short.as_object_mut().unwrap().remove("events");
    println!("{}", serde_json::to_string_pretty(&short).unwrap());
    if mode == "cycle" && svc.state() == State::Running {
        let t = Instant::now();
        svc.stop(true, false);
        println!("stopped in {:.2} s", t.elapsed().as_secs_f64());
    }
}
