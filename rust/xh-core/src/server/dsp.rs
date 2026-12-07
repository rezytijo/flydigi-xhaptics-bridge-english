//! 0x57 RealtimeMotor decode (decode_57 of usbip_apex6.py): 8 sub-frames of
//! (trigger, left grip, right grip) i8+128 samples -> three motor levels 0..255.
//!
//! The arithmetic follows the Python code operation by operation (same order, `powf` where
//! Python uses `**`, ties-to-even rounding), so the outputs match the golden files exactly.

use super::cfg::Cfg;
use super::py_round;

const WIN: usize = 16;

/// Per-channel state (left / right grip): transient detector and PCEN filters.
#[derive(Debug, Clone, Default)]
pub struct ChanState {
    pub ring: Vec<f64>,
    pub ema: f64,
    pub hold_until: f64,
    pub latched: i64,
    pub dc: f64,
    pub lp: f64,
}

impl ChanState {
    fn push(&mut self, x: f64) {
        self.ring.push(x);
        if self.ring.len() > WIN {
            self.ring.remove(0);
        }
    }

    fn sd(&self) -> f64 {
        if self.ring.len() < 4 {
            return 0.0;
        }
        let n = self.ring.len() as f64;
        let mu = py_sum(&self.ring) / n;
        let sq: Vec<f64> = self.ring.iter().map(|x| (x - mu).powf(2.0)).collect();
        (py_sum(&sq) / n).powf(0.5)
    }
}

/// Python `sum()` over floats: plain left-to-right addition starting from integer 0.
fn py_sum(v: &[f64]) -> f64 {
    v.iter().fold(0.0, |a, b| a + b)
}

fn ema_alpha(c: &Cfg) -> f64 {
    c.f("k5_ema_alpha", 0.04).min(0.5).max(0.005)
}

fn soft_knee(c: &Cfg, out: f64) -> f64 {
    let knee = c.f("k5_knee", 215.0).max(1.0).min(254.0);
    if out > knee {
        knee + (255.0 - knee) * ((out - knee) / (255.0 - knee).max(1.0)).tanh()
    } else {
        out
    }
}

/// RMS (0..127) -> motor level 0..255 (_level_from_rms).
pub fn level_from_rms(c: &Cfg, rms: f64, rotor: bool) -> i64 {
    let thr = c.f("threshold", 3.0);
    if rms < thr {
        return 0;
    }
    let strength = c.f("strength", 100.0);
    if rotor && c.on("k5_rotor_gain") {
        let x = ((rms - thr) / (127.0 - thr).max(1.0)).min(1.0);
        let floor = c.f("k5_floor", 60.0).max(0.0).min(254.0);
        let gamma = c.f("k5_gamma", 0.6).max(0.1).min(2.0);
        let out = (floor + (255.0 - floor) * x.powf(gamma)) * strength / 100.0;
        return py_round(soft_knee(c, out)).clamp(0, 255);
    }
    let x = rms / 127.0;
    let g = c.f("pcm_gain", 150.0).max(100.0).min(200.0);
    let out127 = 127.0 * g * x / (100.0 + (g - 100.0) * x);
    let out127 = (out127 * strength / 100.0).min(127.0);
    py_round(out127 * 255.0 / 127.0).min(255)
}

/// PCEN adaptive-gain mapping (_pcen_level).
pub fn pcen_level(c: &Cfg, rms_f: f64, ema_slow: f64, alpha: Option<f64>) -> i64 {
    if rms_f < c.f("threshold", 3.0) {
        return 0;
    }
    let a = alpha.unwrap_or_else(|| c.f("k5_pcen_alpha", 0.9)).max(0.3).min(1.0);
    let nmax = c.f("k5_pcen_nmax", 6.0).max(0.5);
    let eps = c.f("k5_pcen_eps", 1.0).max(0.1);
    let norm = rms_f / (eps + ema_slow.max(0.0)).powf(a);
    let floor = c.f("k5_floor", 60.0).max(0.0).min(254.0);
    let mut out = floor + (255.0 - floor) * (norm.max(0.0) / nmax).tanh();
    out *= c.f("strength", 100.0) / 100.0;
    py_round(soft_knee(c, out)).clamp(0, 255)
}

fn rms_i(v: &[i64]) -> f64 {
    let s: i64 = v.iter().map(|x| x * x).sum();
    (s as f64 / v.len() as f64).powf(0.5)
}

/// Decoder state for one virtual device session.
#[derive(Debug, Clone, Default)]
pub struct Decoder {
    pub l: ChanState,
    pub r: ChanState,
}

impl Decoder {
    pub fn new() -> Decoder {
        Decoder::default()
    }

    /// Clears both channels (_57_reset).
    pub fn reset(&mut self) {
        *self = Decoder::default();
    }

    /// Decodes one 0x57 payload at time `now` (seconds) into (trigger, left, right).
    pub fn decode(&mut self, c: &Cfg, payload: &[u8], now: f64) -> (i64, i64, i64) {
        let body = &payload[..payload.len().min(24)];
        let (mut tv, mut lv, mut rv) = (vec![], vec![], vec![]);
        for i in 0..8 {
            let base = i * 3;
            if base + 2 >= body.len() {
                break;
            }
            tv.push(body[base] as i64 - 128);
            lv.push(body[base + 1] as i64 - 128);
            rv.push(body[base + 2] as i64 - 128);
        }
        if lv.is_empty() {
            return (0, 0, 0);
        }
        let t = lv1(c, &tv, false, None, now);
        if c.on("k5_pcen") {
            let l = pcen_channel(c, &mut self.l, &lv, now);
            let r = pcen_channel(c, &mut self.r, &rv, now);
            (t, l, r)
        } else {
            let l = lv1(c, &lv, true, Some(&mut self.l), now);
            let r = lv1(c, &rv, true, Some(&mut self.r), now);
            (t, l, r)
        }
    }
}

/// Whole-packet RMS for stability, last two sub-frames for attack (lv1 inside decode_57).
fn lv1(c: &Cfg, vals: &[i64], rotor: bool, st: Option<&mut ChanState>, now: f64) -> i64 {
    let a = level_from_rms(c, rms_i(vals), rotor);
    if vals.len() < 2 {
        return a;
    }
    let tail = &vals[vals.len() - 2..];
    if rotor && c.on("k5_rotor_gain") {
        let (ra, rb) = (rms_i(vals), rms_i(tail));
        let st = if c.on_or("k5_transient_adaptive", true) { st } else { None };
        if let Some(st) = st {
            let ema = st.ema;
            if now < st.hold_until {
                st.push(ra);
                st.ema = ema + ema_alpha(c) * (ra - ema);
                return if st.latched > a { st.latched } else { a };
            }
            let sd = st.sd();
            let hit = (rb - ema) > c.f("k5_transient_floor", 3.0).max(c.f("k5_transient_k", 2.5) * sd) && rb > ra;
            st.push(ra);
            st.ema = ema + ema_alpha(c) * (ra - ema);
            if hit {
                let b = level_from_rms(c, rb, rotor);
                if b > a {
                    st.hold_until = now + c.f("k5_transient_hold_ms", 140.0) / 1000.0;
                    st.latched = b;
                    return b;
                }
            }
            return a;
        }
        if rb > ra * 1.15 {
            let b = level_from_rms(c, rb, rotor);
            if b > a {
                return b;
            }
        }
    } else {
        let b = level_from_rms(c, rms_i(tail), rotor);
        if b as f64 > a as f64 * 1.15 {
            return b;
        }
    }
    a
}

/// k5_pcen=1 channel: DC removal + low-pass per sample, envelope RMS, adaptive transient latch,
/// PCEN mapping (_pcen_channel).
fn pcen_channel(c: &Cfg, st: &mut ChanState, vals: &[i64], now: f64) -> i64 {
    let (mut dc, mut lp) = (st.dc, st.lp);
    let a_lp = 1.0 - (-2.0 * std::f64::consts::PI * c.f("k5_lpf_hz", 100.0) / 1000.0).exp();
    let g_dc = c.f("k5_dc_g", 0.005);
    let mut filt = Vec::with_capacity(vals.len());
    for &x in vals {
        let x = x as f64;
        dc += g_dc * (x - dc);
        lp += a_lp * ((x - dc) - lp);
        filt.push(lp);
    }
    st.dc = dc;
    st.lp = lp;
    let sq: Vec<f64> = filt.iter().map(|v| v * v).collect();
    let rms8 = (py_sum(&sq) / filt.len().max(1) as f64).powf(0.5);
    let n = filt.len();
    let rms2 = if n >= 2 { ((filt[n - 1].powf(2.0) + filt[n - 2].powf(2.0)) / 2.0).powf(0.5) } else { rms8 };
    if st.ema == 0.0 && rms8 > 0.0 {
        st.ema = rms8;
    }
    let a = pcen_level(c, rms8, st.ema, None);
    if n < 2 {
        return a;
    }
    let ema = st.ema;
    if now < st.hold_until {
        st.push(rms8);
        st.ema = ema + ema_alpha(c) * (rms8 - ema);
        return if st.latched > a { st.latched } else { a };
    }
    let sd = st.sd();
    let hit = (rms2 - ema) > c.f("k5_transient_floor", 3.0).max(c.f("k5_transient_k", 2.5) * sd) && rms2 > rms8;
    st.push(rms8);
    st.ema = ema + ema_alpha(c) * (rms8 - ema);
    if hit {
        let b = pcen_level(c, rms2, st.ema, Some(c.f("k5_pcen_alpha_hit", 0.5)));
        if b > a {
            st.hold_until = now + c.f("k5_transient_hold_ms", 140.0) / 1000.0;
            st.latched = b;
            return b;
        }
    }
    a
}
