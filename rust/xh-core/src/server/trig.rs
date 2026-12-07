//! Trigger renderers (trig_force.py and trig_rattle.py): pure state machines fed with the
//! trigger channel level and the current time.

use super::cfg::Cfg;
use super::py_round;

const EPS: f64 = 1e-9;

// ------------------------------------------------------------------ damping force (mode 1)
/// Audio envelope -> damping force 1..255 (trig_force.ForceRenderer).
#[derive(Debug, Clone, Default)]
pub struct ForceRenderer {
    pub env: f64,
    pub force: f64,
    prev: f64,
    punch_until: f64,
    last_active: f64,
    t: Option<f64>,
}

impl ForceRenderer {
    pub fn new() -> ForceRenderer {
        ForceRenderer::default()
    }

    pub fn step(&mut self, c: &Cfg, now: f64, level: f64) -> f64 {
        let x = level.abs();
        if x > 0.0 {
            self.last_active = now;
        }
        let dt = self.t.map(|t| (now - t).max(0.0)).unwrap_or(0.0);
        self.t = Some(now);
        if dt > EPS {
            let ms = if x > self.env { c.f("tf_attack_ms", 15.0) } else { c.f("tf_release_ms", 180.0) };
            let tau = ms.max(1.0) / 1000.0;
            let a = 1.0 - 2.718281828f64.powf(-dt / tau);
            self.env += (x - self.env) * a;
        }
        let mut punch = 0.0;
        if x >= 8.0 && x > self.prev * 1.8 + 4.0 {
            self.punch_until = now + c.f("tf_punch_ms", 90.0) / 1000.0;
        }
        if now < self.punch_until {
            punch = self.env * c.f("tf_punch_db", 6.0).max(0.0) / 100.0;
        }
        self.prev = x;
        let mut f = c.f("tf_base", 1.0) + (self.env * c.f("tf_gain", 1.0)) + punch;
        let rel_s = c.f("tf_idle_release_s", 0.0);
        if rel_s > 0.0 && (now - self.last_active) > rel_s {
            f = 0.0;
        }
        self.force = f.min(c.f("tf_max", 140.0)).max(0.0);
        self.force
    }

    /// Quantizes to force steps; a positive force never becomes 0 (0 means "release").
    pub fn quantize(&self, c: &Cfg, force: f64) -> i64 {
        let step = c.i("tf_step", 8).max(1);
        let mut q = py_round(force / step as f64) * step;
        if q < 1 && force > 0.0 {
            q = step;
        }
        q.clamp(0, 255)
    }
}

/// Lets a force value through only when it changed and enough time has passed
/// (trig_force.WriteGate).
#[derive(Debug, Clone, Default)]
pub struct WriteGate {
    pub last_val: Option<i64>,
    pub last_at: f64,
    pub writes: u64,
    pub blocked: u64,
}

impl WriteGate {
    pub fn allow(&mut self, c: &Cfg, now: f64, val: i64) -> bool {
        if self.last_val == Some(val) {
            return false;
        }
        let iv = c.f("tf_min_iv_ms", 95.0).max(20.0) / 1000.0;
        let jump = self.last_val.map(|l| (val - l).abs()).unwrap_or(255) as f64;
        if now - self.last_at < iv && jump < c.f("tf_jump_bypass", 24.0) {
            self.blocked += 1;
            return false;
        }
        self.last_val = Some(val);
        self.last_at = now;
        self.writes += 1;
        true
    }

    pub fn reset(&mut self) {
        self.last_val = None;
        self.last_at = 0.0;
    }
}

// ------------------------------------------------------------------ rattle (mode 2)
fn clamp(x: f64, lo: f64, hi: f64) -> f64 {
    if x < lo {
        lo
    } else if x > hi {
        hi
    } else {
        x
    }
}

/// Flydigi composer soft knee: x in [0,1] -> [0, ceiling], linear below the knee.
pub fn compose(x: f64, knee: f64, ceiling: f64) -> f64 {
    let x = clamp(x, 0.0, 1.0);
    let knee = clamp(knee, 0.02, 0.98);
    let ceiling = clamp(ceiling, 0.05, 1.0);
    if ceiling < knee {
        return x * ceiling;
    }
    let mid = knee + (ceiling - knee) * 0.5;
    if x <= knee {
        x * (mid / knee)
    } else {
        mid + (ceiling - mid) * ((x - knee) / (1.0 - knee))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RattleAct {
    /// mode 2 with strength p2 and frequency p3
    Set(i64, i64),
    /// back to the resting resistance
    Rest,
}

/// Mode-2 rattle: head / body / lockout / release (trig_rattle.Rattle).
#[derive(Debug, Clone)]
pub struct Rattle {
    pub env: f64,
    prev: f64,
    head_until: f64,
    body_until: f64,
    lock_until: f64,
    last_active: f64,
    on: bool,
    pub last_p2: Option<i64>,
    pub last_p3: Option<i64>,
    pub heads: u64,
}

impl Default for Rattle {
    fn default() -> Self {
        Rattle { env: 0.0, prev: 0.0, head_until: 0.0, body_until: 0.0, lock_until: 0.0, last_active: -1e9,
                 on: false, last_p2: None, last_p3: None, heads: 0 }
    }
}

impl Rattle {
    pub fn new() -> Rattle {
        Rattle::default()
    }

    pub fn reset(&mut self) {
        let heads = self.heads;
        *self = Rattle { heads, ..Rattle::default() };
    }

    pub fn update(&mut self, c: &Cfg, now: f64, level: f64, dt: f64) -> Option<RattleAct> {
        let l = level.abs();
        let thr = c.f("tr_thr", 6.0);
        if l > self.env {
            self.env = l;
        } else {
            let rel = (c.f("tr_release_ms", 120.0) / 1000.0).max(0.02);
            self.env = (self.env - 255.0 * (dt / rel)).max(0.0);
        }
        let mut sharp = 0.0;
        if l >= thr {
            self.last_active = now;
            if l > self.prev {
                sharp = ((l - self.prev) / l.max(25.0)).min(1.0);
            }
            let floor = c.f("tr_head_floor", 40.0);
            if l >= floor.max(thr * 2.0) && l > self.prev * 1.6 + 5.0 && now >= self.lock_until {
                let head_s = c.f("tr_head_ms", 30.0) / 1000.0;
                let body_s = c.f("tr_body_hold_ms", 150.0) / 1000.0;
                self.head_until = now + head_s;
                self.body_until = self.body_until.max(now + head_s + body_s);
                self.lock_until = now + c.f("tr_lockout_ms", 70.0) / 1000.0;
                self.heads += 1;
            }
        }
        self.prev = l;
        if l < thr {
            if !self.on {
                return None;
            }
            if now > self.body_until && now - self.last_active > c.f("tr_release_ms", 120.0) / 1000.0 {
                self.on = false;
                self.env = 0.0;
                self.last_p2 = None;
                self.last_p3 = None;
                return Some(RattleAct::Rest);
            }
        }
        let p2_base = c.f("tr_p2_base", 55.0);
        let p2_max = c.f("tr_p2_max", 200.0);
        let y = compose((self.env / 255.0) * c.f("tr_gain", 1.0), c.f("tr_knee", 0.5), c.f("tr_ceiling", 0.8));
        let body = p2_base + (p2_max - p2_base) * y;
        let head = now < self.head_until;
        let p2 = if head { p2_max } else { p2_max.min(body * (1.0 + c.f("tr_head_db", 0.0) / 200.0)) };
        let (p3_min, p3_max) = (c.f("tr_p3_min", 45.0), c.f("tr_p3_max", 70.0));
        let p3 = if head { p3_max } else { p3_min + (p3_max - p3_min) * sharp };
        let step = c.i("tr_step", 10).max(1);
        let q2 = (py_round(p2 / step as f64) * step) as f64;
        let q2 = clamp(q2, p2_base, p2_max).trunc() as i64;
        let q3 = py_round(p3 / 5.0) * 5;
        if self.on && Some(q2) == self.last_p2 && Some(q3) == self.last_p3 {
            return None;
        }
        self.on = true;
        self.last_p2 = Some(q2);
        self.last_p3 = Some(q3);
        Some(RattleAct::Set(q2, q3))
    }
}

/// Rattle write gate: same value never, inside the interval only for big jumps (trig_rattle.Gate).
#[derive(Debug, Clone, Default)]
pub struct Gate {
    pub last_val: Option<i64>,
    pub last_at: f64,
    pub writes: u64,
    pub blocked: u64,
}

impl Gate {
    pub fn allow(&mut self, c: &Cfg, now: f64, val: i64) -> bool {
        if self.last_val == Some(val) {
            return false;
        }
        let iv = c.f("tr_min_iv_ms", 110.0).max(20.0) / 1000.0;
        let jump = self.last_val.map(|l| (val - l).abs()).unwrap_or(255) as f64;
        if now - self.last_at < iv && jump < c.f("tr_jump_bypass", 30.0) {
            self.blocked += 1;
            return false;
        }
        self.last_val = Some(val);
        self.last_at = now;
        self.writes += 1;
        true
    }

    pub fn reset(&mut self) {
        self.last_val = None;
        self.last_at = 0.0;
    }
}
