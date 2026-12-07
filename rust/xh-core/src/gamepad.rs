//! Controller tools ported from toolkit/xinput.py: polling rate and circularity.
//! The maths is pure (unit-tested); sampling uses the XInput FFI.

use crate::ffi;
use std::f64::consts::TAU;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

pub const COMMON_RATES: [u32; 7] = [125, 250, 500, 1000, 2000, 4000, 8000];

/// Snap a measured report rate to the usual USB/Bluetooth polling rates (0 = none within 20 %).
pub fn nearest_rate(hz: f64) -> u32 {
    if hz <= 0.0 {
        return 0;
    }
    let best = *COMMON_RATES
        .iter()
        .min_by(|a, b| ((**a as f64) - hz).abs().total_cmp(&((**b as f64) - hz).abs()))
        .unwrap();
    if ((best as f64) - hz).abs() <= best as f64 * 0.2 {
        best
    } else {
        0
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct PollRate {
    pub hz: u32,
    pub peak_hz: u32,
    pub nominal: u32,
    pub active_s: f64,
}

/// `samples`: (seconds, packet number) taken much faster than the pad reports.
/// Packet numbers grow by one per changed input report, so while a stick keeps
/// moving, packets/second = the controller's report rate. Only windows with
/// continuous movement (a change in >= 60 % of 10 ms buckets) are used; median.
pub fn poll_rate_from_samples(samples: &[(f64, u32)], window: f64) -> PollRate {
    let mut rates: Vec<f64> = Vec::new();
    if samples.len() < 2 {
        return PollRate::default();
    }
    let t_end = samples[samples.len() - 1].0;
    let mut i = 0usize;
    while i < samples.len() - 1 {
        let (t0, p0) = samples[i];
        let mut j = i;
        while j < samples.len() - 1 && samples[j].0 - t0 < window {
            j += 1;
        }
        let span = samples[j].0 - t0;
        if span < window * 0.8 {
            break;
        }
        let dp = samples[j].1.wrapping_sub(p0);
        let mut buckets = std::collections::HashSet::new();
        for k in i..j {
            if samples[k].1 != samples[k + 1].1 {
                buckets.insert(((samples[k].0 - t0) / 0.010) as i64);
            }
        }
        if dp > 0 && buckets.len() as f64 >= 0.6 * (window / 0.010) {
            rates.push(dp as f64 / span);
        }
        i = j;
        if samples[i].0 >= t_end {
            break;
        }
    }
    if rates.is_empty() {
        return PollRate::default();
    }
    rates.sort_by(|a, b| a.total_cmp(b));
    let hz = rates[rates.len() / 2];
    PollRate {
        hz: hz.round() as u32,
        peak_hz: rates[rates.len() - 1].round() as u32,
        nominal: nearest_rate(hz),
        active_s: (rates.len() as f64 * window * 100.0).round() / 100.0,
    }
}

/// Samples `slot` for `seconds` at ~4 kHz. None if the controller is not connected.
pub fn measure_poll_rate(slot: u32, seconds: f64) -> Option<PollRate> {
    ffi::xinput_state(slot)?;
    let _timer = ffi::TimerResolution::one_ms();
    let start = Instant::now();
    let end = Duration::from_secs_f64(seconds.clamp(1.0, 6.0));
    let mut samples = Vec::with_capacity(16_000);
    let mut last: Option<u32> = None;
    while start.elapsed() < end {
        let now = start.elapsed().as_secs_f64();
        let s = ffi::xinput_state(slot)?;
        if Some(s.packet) != last || samples.last().map_or(true, |&(t, _)| now - t > 0.002) {
            samples.push((now, s.packet));
            last = Some(s.packet);
        }
        std::thread::sleep(Duration::from_micros(200));
    }
    Some(poll_rate_from_samples(&samples, 0.25))
}

// ------------------------------------------------------------------ circularity
pub const CIRC_BINS: usize = 72; // 5 degree sectors

pub fn normalize(v: i16) -> f64 {
    if v < 0 {
        (v as f64 / 32768.0).max(-1.0)
    } else {
        v as f64 / 32767.0
    }
}

/// Keep the largest radius reached per sector (inside `min_r` = dead zone, ignored).
pub fn circ_add(bins: &mut [Option<f64>], x: i16, y: i16, min_r: f64) {
    let (nx, ny) = (normalize(x), normalize(y));
    let r = nx.hypot(ny);
    if r < min_r || bins.is_empty() {
        return;
    }
    let a = ny.atan2(nx).rem_euclid(TAU);
    let i = ((a / (TAU / bins.len() as f64)) as usize).min(bins.len() - 1);
    if bins[i].map_or(true, |b| r > b) {
        bins[i] = Some(r);
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct CircSummary {
    pub coverage: u32,
    pub avg_error: Option<f64>,
}

/// avg_error = mean |r - 1| over reached sectors, percent of full throw.
pub fn circ_summary(bins: &[Option<f64>]) -> CircSummary {
    let got: Vec<f64> = bins.iter().flatten().copied().collect();
    let coverage = if bins.is_empty() { 0 } else { (got.len() as f64 * 100.0 / bins.len() as f64).round() as u32 };
    let avg_error = (!got.is_empty())
        .then(|| (got.iter().map(|r| (r - 1.0).abs()).sum::<f64>() / got.len() as f64 * 1000.0).round() / 10.0);
    CircSummary { coverage, avg_error }
}

#[derive(Clone, Default)]
pub struct CircData {
    pub ls: Vec<Option<f64>>,
    pub rs: Vec<Option<f64>>,
}

/// Background ~1 kHz sampler; stops when dropped or after 5 minutes.
pub struct CircularityTest {
    data: Arc<Mutex<CircData>>,
    stop: Arc<std::sync::atomic::AtomicBool>,
}

impl CircularityTest {
    pub fn start(slot: u32) -> Self {
        let data = Arc::new(Mutex::new(CircData { ls: vec![None; CIRC_BINS], rs: vec![None; CIRC_BINS] }));
        let stop = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let (d, s) = (data.clone(), stop.clone());
        std::thread::Builder::new()
            .name("circularity".into())
            .spawn(move || {
                let _timer = ffi::TimerResolution::one_ms();
                let t0 = Instant::now();
                while !s.load(std::sync::atomic::Ordering::Relaxed) && t0.elapsed() < Duration::from_secs(300) {
                    if let Some(st) = ffi::xinput_state(slot) {
                        let g = st.gamepad;
                        let mut d = d.lock().unwrap();
                        circ_add(&mut d.ls, g.thumb_lx, g.thumb_ly, 0.25);
                        circ_add(&mut d.rs, g.thumb_rx, g.thumb_ry, 0.25);
                    }
                    std::thread::sleep(Duration::from_millis(1));
                }
            })
            .expect("spawn circularity sampler");
        CircularityTest { data, stop }
    }

    pub fn snapshot(&self) -> CircData {
        self.data.lock().unwrap().clone()
    }

    pub fn reset(&self) {
        let mut d = self.data.lock().unwrap();
        d.ls = vec![None; CIRC_BINS];
        d.rs = vec![None; CIRC_BINS];
    }
}

impl Drop for CircularityTest {
    fn drop(&mut self) {
        self.stop.store(true, std::sync::atomic::Ordering::Relaxed);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn samples(period_ticks: usize) -> Vec<(f64, u32)> {
        let mut p = 0u32;
        (0..8000)
            .map(|k| {
                if k % period_ticks == 0 {
                    p += 1;
                }
                (k as f64 * 0.00025, p)
            })
            .collect()
    }

    #[test]
    fn poll_rate_snaps_to_common_rates() {
        for (ticks, hz) in [(4, 1000), (8, 500), (16, 250), (32, 125)] {
            assert_eq!(poll_rate_from_samples(&samples(ticks), 0.25).nominal, hz, "ticks {ticks}");
        }
        let still: Vec<(f64, u32)> = (0..3000).map(|k| (k as f64 * 0.001, 7)).collect();
        assert_eq!(poll_rate_from_samples(&still, 0.25).hz, 0);
    }

    #[test]
    fn circularity_circle_and_square_gate() {
        let mut circle = vec![None; CIRC_BINS];
        let mut square = vec![None; CIRC_BINS];
        for k in 0..3600 {
            let a = k as f64 / 3600.0 * TAU;
            let (c, s) = (a.cos(), a.sin());
            circ_add(&mut circle, (32767.0 * c) as i16, (32767.0 * s) as i16, 0.25);
            let m = c.abs().max(s.abs());
            circ_add(&mut square, (32767.0 * c / m) as i16, (32767.0 * s / m) as i16, 0.25);
        }
        assert_eq!(circ_summary(&circle), CircSummary { coverage: 100, avg_error: Some(0.0) });
        let sq = circ_summary(&square).avg_error.unwrap();
        assert!(sq > 13.0 && sq < 16.0, "{sq}");
        let mut tiny = vec![None; CIRC_BINS];
        circ_add(&mut tiny, 1000, 1000, 0.25);
        assert_eq!(circ_summary(&tiny).coverage, 0);
    }
}
