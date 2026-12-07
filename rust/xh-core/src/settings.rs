//! Shared files with the Python toolkit (same paths and keys, so both versions can
//! be used on one PC): per-user settings.json and the bridge's motor_config.json.

use serde_json::{json, Map, Value};
use std::path::{Path, PathBuf};

/// %APPDATA%\X-Haptic-Bridge (same folder as toolkit/paths.py data_dir()).
pub fn data_dir() -> PathBuf {
    let base = std::env::var_os("APPDATA").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    let d = base.join("X-Haptic-Bridge");
    let _ = std::fs::create_dir_all(&d);
    d
}

pub fn defaults() -> Value {
    json!({
        "theme": "dark",
        "language": "en",
        "close_to_tray": true,
        "start_minimized": false,
        "start_bridge_on_launch": false,
        "check_updates": true,
        "notifications": {
            "controller_connected": true, "controller_disconnected": true, "bridge_started": true,
            "bridge_stopped": true, "bridge_error": true, "restart_required": true
        },
        "first_run_done": false
    })
}

/// Same rules as settings._merge: only known keys, same JSON type, nested dicts merged.
pub fn merge(base: &Value, extra: &Value) -> Value {
    let (Some(b), Some(e)) = (base.as_object(), extra.as_object()) else { return base.clone() };
    let mut out: Map<String, Value> = b.clone();
    for (k, v) in e {
        let Some(cur) = b.get(k) else { continue };
        let same = matches!(
            (cur, v),
            (Value::Bool(_), Value::Bool(_)) | (Value::String(_), Value::String(_)) | (Value::Number(_), Value::Number(_))
        );
        if cur.is_object() && v.is_object() {
            out.insert(k.clone(), merge(cur, v));
        } else if same {
            out.insert(k.clone(), v.clone());
        }
    }
    Value::Object(out)
}

fn settings_path() -> PathBuf {
    data_dir().join("settings.json")
}

pub fn load() -> Value {
    let raw = std::fs::read_to_string(settings_path()).ok();
    let user = raw.and_then(|s| serde_json::from_str::<Value>(&s).ok()).unwrap_or(Value::Null);
    merge(&defaults(), &user)
}

pub fn update(patch: &Value) -> std::io::Result<Value> {
    let merged = merge(&load(), patch);
    write_atomic(&settings_path(), &serde_json::to_string_pretty(&merged)?)?;
    Ok(merged)
}

pub fn write_atomic(path: &Path, text: &str) -> std::io::Result<()> {
    let tmp = path.with_extension(format!("{}.tmp", std::process::id()));
    std::fs::write(&tmp, text)?;
    std::fs::rename(&tmp, path)
}

/// motor_config.json in the app folder (bridge settings: output backend, slot, gains…).
pub fn load_cfg(app_dir: &Path) -> Value {
    std::fs::read_to_string(app_dir.join("motor_config.json"))
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_else(|| json!({}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn merge_keeps_known_keys_and_types() {
        let m = merge(&defaults(), &json!({"theme": "light", "bogus": 1, "close_to_tray": "yes",
                                           "notifications": {"bridge_error": false}}));
        assert_eq!(m["theme"], "light");
        assert!(m.get("bogus").is_none());
        assert_eq!(m["close_to_tray"], true); // wrong type ignored
        assert_eq!(m["notifications"]["bridge_error"], false);
        assert_eq!(m["notifications"]["bridge_started"], true);
    }
}
