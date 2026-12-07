//! Frame-stall detection (port of frame_guard_core.py): a pure state machine fed with the
//! age of the freshest heartbeat file, so it is fully testable offline.

use std::path::Path;
use std::time::SystemTime;

/// Heartbeat files and the extra stall allowance for each (stats.log is only written
/// every ~20 s while frames change).
pub const SOURCES: &[(&str, f64)] = &[("frame_hb", 0.0), ("k5_probe.log", 0.0), ("stats.log", 17.0)];

pub fn file_age(path: &Path) -> Option<f64> {
    let m = std::fs::metadata(path).ok()?.modified().ok()?;
    Some(SystemTime::now().duration_since(m).map(|d| d.as_secs_f64()).unwrap_or(0.0))
}

/// Freshest heartbeat: (name, age, extra). None when no heartbeat file exists.
pub fn pick_source(ages: &[(&'static str, Option<f64>, f64)]) -> Option<(&'static str, f64, f64)> {
    ages.iter()
        .filter_map(|(n, a, e)| a.map(|a| (*n, a, *e)))
        .min_by(|a, b| a.1.partial_cmp(&b.1).unwrap_or(std::cmp::Ordering::Equal))
}

pub fn heartbeat(dir: &Path) -> Option<(&'static str, f64, f64)> {
    let ages: Vec<_> = SOURCES.iter().map(|(n, e)| (*n, file_age(&dir.join(n)), *e)).collect();
    pick_source(&ages)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Decision {
    SkipNoLink,
    SkipBusy,
    Healthy,
    Rearmed,
    WaitConfirm,
    Cooldown,
    Trigger,
}

#[derive(Debug, Clone)]
pub struct FrameState {
    pub stall: f64,
    pub base_cooldown: f64,
    pub cooldown: f64,
    pub max_cooldown: f64,
    pub confirm: u32,
    pub rearm_after: f64,
    pub last_trigger: f64,
    pub consecutive: u32,
    stall_hits: u32,
    healthy_since: Option<f64>,
}

impl FrameState {
    pub fn new(stall: f64, cooldown: f64, confirm: u32) -> FrameState {
        FrameState { stall, base_cooldown: cooldown, cooldown, max_cooldown: 180.0, confirm: confirm.max(1),
                     rearm_after: 60.0, last_trigger: -1e9, consecutive: 0, stall_hits: 0, healthy_since: None }
    }

    pub fn observe(&mut self, now: f64, age: f64, stall: f64, link_alive: bool, busy: bool) -> Decision {
        if !link_alive || busy {
            self.stall_hits = 0;
            self.healthy_since = None;
            return if busy && link_alive { Decision::SkipBusy } else { Decision::SkipNoLink };
        }
        if age <= stall {
            self.stall_hits = 0;
            let since = *self.healthy_since.get_or_insert(now);
            if now - since >= self.rearm_after && (self.cooldown != self.base_cooldown || self.consecutive > 0) {
                self.cooldown = self.base_cooldown;
                self.consecutive = 0;
                return Decision::Rearmed;
            }
            return Decision::Healthy;
        }
        self.healthy_since = None;
        if now - self.last_trigger < self.cooldown {
            self.stall_hits = self.confirm;
            return Decision::Cooldown;
        }
        self.stall_hits += 1;
        if self.stall_hits < self.confirm { Decision::WaitConfirm } else { Decision::Trigger }
    }

    pub fn on_trigger(&mut self, now: f64) {
        self.last_trigger = now;
        self.stall_hits = 0;
        self.consecutive += 1;
        if self.consecutive >= 2 {
            let step = (self.consecutive - 1).min(2);
            self.cooldown = self.max_cooldown.min(self.base_cooldown * 2f64.powi(step as i32));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Decision::*;

    #[test]
    fn debounce_trigger_cooldown_and_backoff() {
        let mut s = FrameState::new(4.0, 45.0, 2);
        assert_eq!(s.observe(0.0, 1.0, 4.0, true, false), Healthy);
        assert_eq!(s.observe(1.0, 5.0, 4.0, true, false), WaitConfirm);
        assert_eq!(s.observe(1.5, 5.5, 4.0, true, false), Trigger);
        s.on_trigger(1.5);
        assert_eq!(s.observe(2.0, 6.0, 4.0, true, false), Cooldown);
        assert_eq!(s.observe(47.0, 50.0, 4.0, true, false), Trigger); // cooldown over: no re-debounce
        s.on_trigger(47.0);
        assert_eq!(s.cooldown, 90.0);
        s.on_trigger(140.0);
        assert_eq!(s.cooldown, 180.0);
        s.on_trigger(330.0);
        assert_eq!(s.cooldown, 180.0); // capped
    }

    #[test]
    fn no_link_or_busy_never_triggers_and_rearm_resets() {
        let mut s = FrameState::new(4.0, 45.0, 2);
        assert_eq!(s.observe(0.0, 99.0, 4.0, false, false), SkipNoLink);
        assert_eq!(s.observe(0.0, 99.0, 4.0, true, true), SkipBusy);
        s.on_trigger(0.0);
        s.on_trigger(1.0);
        assert_eq!(s.cooldown, 90.0);
        assert_eq!(s.observe(100.0, 1.0, 4.0, true, false), Healthy);
        assert_eq!(s.observe(161.0, 1.0, 4.0, true, false), Rearmed);
        assert_eq!((s.cooldown, s.consecutive), (45.0, 0));
    }

    #[test]
    fn freshest_source_wins() {
        let ages = [("frame_hb", None, 0.0), ("k5_probe.log", Some(400000.0), 0.0), ("stats.log", Some(3.0), 17.0)];
        assert_eq!(pick_source(&ages), Some(("stats.log", 3.0, 17.0)));
        assert_eq!(pick_source(&[("frame_hb", None, 0.0)]), None);
    }
}
