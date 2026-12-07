//! X-Haptic Bridge core library (Rust port of the Python toolkit).
//! Phase 1: XInput access, controller names, polling rate and circularity.
//! See docs/RUST_MIGRATION.md for the full plan.

pub mod ffi;
pub mod gamepad;
pub mod names;
pub mod settings;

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
