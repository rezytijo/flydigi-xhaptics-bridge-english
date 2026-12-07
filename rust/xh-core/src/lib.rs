//! X-Haptic Bridge core library (Rust port of the Python toolkit).
//! Phase 1: XInput access, controller names, polling rate and circularity.
//! Phase 4: bridge service (start/stop, readiness checks, keep-alive, engine watchdog).
//! See docs/RUST_MIGRATION.md for the full plan.

pub mod bridge;
pub mod engine;
pub mod ffi;
pub mod gamepad;
pub mod guard;
pub mod ini;
pub mod names;
pub mod server;
pub mod settings;
pub mod usbip;
pub mod win;

use serde_json::Value;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
pub const VIRTUAL_ID: (u16, u16) = (0x37D7, 0x2502);

/// One XInput slot as the UI shows it.
#[derive(Debug, Clone)]
pub struct Pad {
    pub slot: u32,
    pub state: ffi::XState,
    pub ids: Option<(u16, u16)>,
    pub is_virtual: bool,
    pub name: String,
}

/// Connected XInput slots with their display names (vendor table only for now;
/// device-tree names from USB descriptors arrive with the devnames port).
pub fn scan_pads() -> Vec<Pad> {
    (0..4u32)
        .filter_map(|slot| {
            let state = ffi::xinput_state(slot)?;
            let ids = ffi::xinput_ids(slot).map(|(v, p, _)| (v, p));
            let is_virtual = ids == Some(VIRTUAL_ID);
            let name = if is_virtual {
                "Virtual bridge device (APEX 6 Pro emulation)".to_string()
            } else {
                names::compose("", "", ids.map(|i| i.0))
            };
            Some(Pad { slot, state, ids, is_virtual, name })
        })
        .collect()
}

/// "045E" / 0x045E in motor_config.json; 0 and invalid values are "not set".
pub fn parse_hex(v: &Value) -> Option<u16> {
    v.as_str().and_then(|s| u16::from_str_radix(s.trim(), 16).ok()).or_else(|| v.as_u64().map(|n| n as u16)).filter(|n| *n != 0)
}

/// Same selection as toolkit/xinput.py pick_slot: the output follows the chosen
/// controller's VID/PID and never the virtual APEX 6 Pro. `present`: (slot, ids or None).
pub fn pick_slot(present: &[(u32, Option<(u16, u16)>)], want: i64, want_id: Option<(u16, u16)>) -> i64 {
    let cands: Vec<&(u32, Option<(u16, u16)>)> = present.iter().filter(|(_, id)| *id != Some(VIRTUAL_ID)).collect();
    let known = cands.iter().any(|(_, id)| id.is_some());
    if let (Some(wid), true) = (want_id, known) {
        let hits: Vec<i64> = cands.iter().filter(|(_, id)| *id == Some(wid)).map(|(s, _)| *s as i64).collect();
        return if hits.contains(&want) { want } else { hits.first().copied().unwrap_or(-1) };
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

pub fn want_id(cfg: &Value) -> Option<(u16, u16)> {
    match (cfg.get("xinput_vid").and_then(parse_hex), cfg.get("xinput_pid").and_then(parse_hex)) {
        (Some(v), Some(p)) => Some((v, p)),
        _ => None,
    }
}

/// A controller has been chosen on the Controllers page (slot or identity).
pub fn controller_chosen(cfg: &Value) -> bool {
    (0..4).contains(&cfg.get("xinput_index").and_then(Value::as_i64).unwrap_or(-1)) || want_id(cfg).is_some()
}

/// Slot the bridge drives for this config, or -1 (none chosen / offline).
pub fn effective_slot(cfg: &Value) -> i64 {
    let want = cfg.get("xinput_index").and_then(Value::as_i64).unwrap_or(-1);
    let wid = want_id(cfg);
    if want < 0 && wid.is_none() {
        return -1;
    }
    let present: Vec<(u32, Option<(u16, u16)>)> = (0..4)
        .filter(|s| ffi::xinput_state(*s).is_some())
        .map(|s| (s, ffi::xinput_ids(s).map(|(v, p, _)| (v, p))))
        .collect();
    pick_slot(&present, want, wid)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pick_slot_follows_identity_and_skips_virtual() {
        let pad = Some((0x045E, 0x028E));
        let present = [(0, Some(VIRTUAL_ID)), (1, pad)];
        assert_eq!(pick_slot(&present, 0, None), 1); // slot 0 is the virtual device
        assert_eq!(pick_slot(&present, 3, pad), 1); // identity wins over a stale slot
        assert_eq!(pick_slot(&present, 1, pad), 1);
        assert_eq!(pick_slot(&present, 0, Some((1, 2))), -1); // chosen pad absent
        assert_eq!(pick_slot(&[(2, None), (3, None)], 3, None), 3);
        assert_eq!(pick_slot(&[(2, None), (3, None)], 0, None), -1);
        assert_eq!(pick_slot(&[], -1, None), -1);
        assert_eq!(parse_hex(&serde_json::json!("045e")), Some(0x045E));
        assert_eq!(parse_hex(&serde_json::json!("")), None);
    }
}
