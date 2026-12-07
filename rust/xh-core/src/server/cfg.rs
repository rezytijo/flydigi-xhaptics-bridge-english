//! Server configuration: motor_config.json on top of the built-in defaults (the `CFG` dict of
//! usbip_apex6.py, exported to cfg_defaults.json by the golden generator).

use serde_json::{Map, Value};

const DEFAULTS_JSON: &str = include_str!("cfg_defaults.json");

#[derive(Debug, Clone, PartialEq)]
pub struct Cfg {
    map: Map<String, Value>,
}

impl Default for Cfg {
    fn default() -> Self {
        Cfg::defaults()
    }
}

impl Cfg {
    pub fn defaults_map() -> Map<String, Value> {
        serde_json::from_str(DEFAULTS_JSON).expect("cfg_defaults.json")
    }

    /// The server defaults.
    pub fn defaults() -> Cfg {
        Cfg { map: Cfg::defaults_map() }
    }

    /// Only the given keys (the trigger renderers read a plain dict with their own defaults).
    pub fn from_value(v: &Value) -> Cfg {
        Cfg { map: v.as_object().cloned().unwrap_or_default() }
    }

    /// Defaults plus `patch`.
    pub fn with(patch: &Value) -> Cfg {
        let mut c = Cfg::defaults();
        if let Some(p) = patch.as_object() {
            for (k, v) in p {
                c.map.insert(k.clone(), v.clone());
            }
        }
        c
    }

    /// load_cfg semantics: keys that are neither defaults nor in the new file are dropped,
    /// then the file's keys are applied on top.
    pub fn apply_file(&mut self, new: &Map<String, Value>) {
        let defaults = Cfg::defaults_map();
        self.map.retain(|k, _| defaults.contains_key(k) || new.contains_key(k));
        for (k, v) in new {
            self.map.insert(k.clone(), v.clone());
        }
    }

    pub fn get(&self, key: &str) -> Option<&Value> {
        self.map.get(key)
    }

    /// `float(CFG.get(key, default))`.
    pub fn f(&self, key: &str, default: f64) -> f64 {
        match self.map.get(key) {
            Some(Value::Number(n)) => n.as_f64().unwrap_or(default),
            Some(Value::Bool(b)) => *b as i64 as f64,
            Some(Value::String(s)) => s.trim().parse().unwrap_or(default),
            _ => default,
        }
    }

    /// `int(CFG.get(key, default))` (truncation toward zero).
    pub fn i(&self, key: &str, default: i64) -> i64 {
        match self.map.get(key) {
            Some(Value::Number(n)) => n.as_i64().unwrap_or_else(|| n.as_f64().unwrap_or(default as f64).trunc() as i64),
            Some(Value::Bool(b)) => *b as i64,
            _ => default,
        }
    }

    /// Python truthiness of `CFG.get(key, default)`.
    pub fn on_or(&self, key: &str, default: bool) -> bool {
        match self.map.get(key) {
            None => default,
            Some(Value::Null) => false,
            Some(Value::Bool(b)) => *b,
            Some(Value::Number(n)) => n.as_f64().map(|x| x != 0.0).unwrap_or(false),
            Some(Value::String(s)) => !s.is_empty(),
            Some(Value::Array(a)) => !a.is_empty(),
            Some(Value::Object(o)) => !o.is_empty(),
        }
    }

    pub fn on(&self, key: &str) -> bool {
        self.on_or(key, false)
    }

    pub fn s(&self, key: &str, default: &str) -> String {
        self.map.get(key).and_then(Value::as_str).unwrap_or(default).to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn defaults_values_and_truthiness() {
        let c = Cfg::defaults();
        assert_eq!(c.f("threshold", 0.0), 3.0);
        assert_eq!(c.i("in_park_rate", 0), 700);
        assert!(c.on("in_park"));
        assert!(!c.on("k5_pcen"));
        assert!(c.on_or("missing", true));
        assert_eq!(c.s("output_backend", ""), "k5");
        let mut c2 = Cfg::with(&json!({"strength": 150, "custom": 1}));
        assert_eq!(c2.f("strength", 0.0), 150.0);
        c2.apply_file(json!({"pcm_gain": 120}).as_object().unwrap());
        assert!(c2.get("custom").is_none()); // dropped: not a default, not in the file
        assert_eq!(c2.f("strength", 0.0), 150.0); // kept: load_cfg never resets keys to defaults
        assert_eq!(c2.f("pcm_gain", 0.0), 120.0);
    }
}
