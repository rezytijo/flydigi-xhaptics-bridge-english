//! USB/IP client control (USB/IP Win2 0.9.x primary, legacy usbip-win 0.3.x fallback).
//! Port of toolkit/usbip.py: attach, own-port detection, detach only our own imports.

use crate::win;
use std::path::{Path, PathBuf};
use std::time::Duration;

pub const HOST: &str = "127.0.0.1";
pub const PORT: u16 = 3241;
pub const BUSID: &str = "1-1";
const WIN2_KEY: &str = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{199505b0-b93d-4521-a8c7-897818e0205a}_is1";
const WIN2_SERVICE: &str = r"SYSTEM\CurrentControlSet\Services\usbip2_ude";
const WIN2_HWID: &str = r"ROOT\USBIP_WIN2\UDE";

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Flavor {
    Win2,
    Legacy,
    Missing,
}

/// usbip.exe of the registered USB/IP Win2 install, if its folder still exists.
pub fn win2_client() -> Option<PathBuf> {
    [Some(true), Some(false)].into_iter().find_map(|view| {
        let loc = win::reg_string(win::HKLM, WIN2_KEY, "InstallLocation", view)?;
        let exe = PathBuf::from(loc.trim_end_matches('\\')).join("usbip.exe");
        exe.is_file().then_some(exe)
    })
}

/// Configured client (app.ini), else the registered Win2 client.
pub fn default_client_path(ini_value: &str) -> PathBuf {
    let p = PathBuf::from(ini_value.trim());
    if !ini_value.trim().is_empty() && p.is_file() {
        return p;
    }
    win2_client().unwrap_or(p)
}

pub fn detect_flavor(path: &Path) -> Flavor {
    if path.as_os_str().is_empty() || !path.is_file() {
        return Flavor::Missing;
    }
    match win::file_version(path) {
        Some(v) if v[0] > 0 || v[1] >= 9 => Flavor::Win2,
        Some(_) => Flavor::Legacy,
        None => {
            let (_, out) = win::run_hidden(path, &["--help"], Duration::from_secs(10));
            if out.contains("tcp-port") { Flavor::Win2 } else { Flavor::Legacy }
        }
    }
}

pub fn driver_service_present() -> bool {
    win::reg_key_exists(win::HKLM, WIN2_SERVICE)
}

/// Present Win2 virtual host controller nodes (exactly one is healthy).
pub fn vhci_nodes() -> Vec<String> {
    let mut v: Vec<String> = win::device_ids(Some("ROOT"), true)
        .into_iter()
        .filter(|id| {
            win::reg_strings(win::HKLM, &format!(r"SYSTEM\CurrentControlSet\Enum\{id}"), "HardwareID", None)
                .unwrap_or_default()
                .iter()
                .any(|h| h.eq_ignore_ascii_case(WIN2_HWID))
        })
        .collect();
    v.sort();
    v
}

/// Port numbers in `usbip port` output that import our bridge (never other USB/IP users).
pub fn parse_own_ports(text: &str) -> Vec<u32> {
    let target = format!("usbip://{HOST}:{PORT}/{BUSID}");
    let mut res = Vec::new();
    let mut cur: Option<(u32, bool)> = None;
    let mut flush = |c: Option<(u32, bool)>| {
        if let Some((p, true)) = c {
            res.push(p)
        }
    };
    for line in text.lines() {
        let t = line.trim_start();
        if let Some(rest) = t.strip_prefix("Port") {
            let num = rest.trim_start();
            let digits: String = num.chars().take_while(|c| c.is_ascii_digit()).collect();
            if !digits.is_empty() && num[digits.len()..].starts_with(':') && rest.starts_with(char::is_whitespace) {
                flush(cur.take());
                cur = Some((digits.parse().unwrap_or(0), false));
            }
        }
        if let Some((_, hit)) = cur.as_mut() {
            if let Some(i) = line.find(&target) {
                let after = &line[i + target.len()..];
                *hit |= after.is_empty() || after.starts_with(char::is_whitespace);
            }
        }
    }
    flush(cur);
    res
}

pub struct Client {
    pub path: PathBuf,
    pub flavor: Flavor,
}

impl Client {
    pub fn new(ini_value: &str) -> Client {
        let path = default_client_path(ini_value);
        let flavor = detect_flavor(&path);
        Client { path, flavor }
    }

    pub fn available(&self) -> bool {
        self.flavor != Flavor::Missing
    }

    fn run(&self, args: &[&str], secs: u64) -> (i32, String) {
        win::run_hidden(&self.path, args, Duration::from_secs(secs))
    }

    pub fn attach(&self) -> (bool, String) {
        if !self.available() {
            return (false, format!("USB/IP client not found: {}", self.path.display()));
        }
        let port = PORT.to_string();
        if self.flavor == Flavor::Win2 {
            let (rc, out) = self.run(&["--tcp-port", &port, "attach", "-r", HOST, "-b", BUSID], 60);
            (rc == 0, out)
        } else {
            let (_, out) = self.run(&["-t", &port, "attach", "-r", HOST, "-b", BUSID], 60);
            (out.to_lowercase().contains("attached"), out)
        }
    }

    pub fn list_remote(&self) -> (i32, String) {
        let port = PORT.to_string();
        let flag = if self.flavor == Flavor::Win2 { "--tcp-port" } else { "-t" };
        self.run(&[flag, &port, "list", "-r", HOST], 30)
    }

    pub fn own_ports(&self) -> Vec<u32> {
        if !self.available() {
            return vec![];
        }
        let (rc, out) = self.run(&["port"], 30);
        if rc != 0 { vec![] } else { parse_own_ports(&out) }
    }

    /// Detaches only the ports that import this bridge. Returns (port, ok, output).
    pub fn detach_own(&self) -> Vec<(u32, bool, String)> {
        if !self.available() {
            return vec![];
        }
        let mut ports = self.own_ports();
        if ports.is_empty() && self.flavor == Flavor::Legacy {
            ports = vec![1]; // historic behaviour of app.py / stop_chain.py
        }
        ports
            .into_iter()
            .map(|p| {
                let (rc, out) = self.run(&["detach", "-p", &p.to_string()], 30);
                (p, rc == 0, out.trim().to_string())
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn own_ports_only_match_our_import() {
        let text = "Imported USB devices\n====================\nPort 01: <device in use> at High Speed(480Mbps)\n       \
                    unknown vendor : unknown product (37d7:2502)\n       ?-? -> usbip://127.0.0.1:3241/1-1\n           \
                    -> remote bus/dev 001/001\nPort 02: <device in use>\n       ?-? -> usbip://192.168.1.5:3240/1-1\n\
                    Port 03: x\n  -> usbip://127.0.0.1:3241/1-10\nPort 004: y\n  -> usbip://127.0.0.1:3241/1-1\n";
        assert_eq!(parse_own_ports(text), vec![1, 4]);
        assert!(parse_own_ports("").is_empty());
        assert!(parse_own_ports("Ports: none\n").is_empty());
    }
}
