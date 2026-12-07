//! Rust port of the bridge server (usbip_apex6.py and its modules), phase 2.
//!
//! Step 1 (this part): the pure logic, checked byte-for-byte against golden files produced
//! by the Python code (`rust/golden/gen_golden.py`, `tests/golden/server_pure.json`):
//! * [`cfg`]   motor_config.json view with the server's defaults and Python truthiness
//! * [`proto`] USB descriptors, APEX frames, 0xA3/0xA4 config RAM, K5 trigger frames, stats line
//! * [`dsp`]   0x57 realtime-motor decode (three level curves, transient latch, PCEN front end)
//! * [`trig`]  trigger renderers: damping force envelope (trig_force) and mode-2 rattle (trig_rattle)

pub mod cfg;
pub mod dsp;
pub mod proto;
pub mod trig;

/// Python's `round()` (ties to even) followed by `int()`.
pub fn py_round(x: f64) -> i64 {
    x.round_ties_even() as i64
}

#[cfg(test)]
mod tests {
    use super::py_round;

    #[test]
    fn rounds_like_python() {
        assert_eq!([py_round(0.5), py_round(1.5), py_round(2.5), py_round(-0.5), py_round(2.6)], [0, 2, 2, 0, 3]);
    }
}
