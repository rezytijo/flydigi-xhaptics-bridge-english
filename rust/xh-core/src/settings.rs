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

pub fn cfg_path(dir: &Path) -> PathBuf {
    dir.join("motor_config.json")
}

/// Parses motor_config.json; a file with a doubled tail (interleaved writers) is salvaged
/// by trimming up to 5 trailing bytes, like config.load_cfg.
pub fn parse_cfg(raw: &str) -> Option<Value> {
    let raw = raw.trim_start_matches('\u{feff}');
    if let Ok(v) = serde_json::from_str::<Value>(raw) {
        return v.is_object().then_some(v);
    }
    (1..6).filter(|t| *t < raw.len() && raw.is_char_boundary(raw.len() - t)).find_map(|t| {
        serde_json::from_str::<Value>(&raw[..raw.len() - t]).ok().filter(Value::is_object)
    })
}

/// motor_config.json, or None when missing or damaged beyond repair.
pub fn load_cfg_opt(dir: &Path) -> Option<Value> {
    parse_cfg(&std::fs::read_to_string(cfg_path(dir)).ok()?)
}

/// motor_config.json in the bridge folder (output backend, slot, gains…); {} if unreadable.
pub fn load_cfg(dir: &Path) -> Value {
    load_cfg_opt(dir).unwrap_or_else(|| json!({}))
}

/// Same format as the Python writer (indent 1, UTF-8, key order kept).
pub fn cfg_text(cfg: &Value) -> String {
    let mut buf = Vec::new();
    let fmt = serde_json::ser::PrettyFormatter::with_indent(b" ");
    let mut ser = serde_json::Serializer::with_formatter(&mut buf, fmt);
    serde::Serialize::serialize(cfg, &mut ser).expect("serialize json");
    String::from_utf8(buf).unwrap_or_default()
}

/// Atomic replace (the bridge hot-reloads the file). In an installed copy the folder is
/// admin-only but the file itself is writable, so fall back to rewriting it in place.
pub fn write_cfg(dir: &Path, cfg: &Value) -> std::io::Result<()> {
    let path = cfg_path(dir);
    let text = cfg_text(cfg);
    let tmp = dir.join(format!("motor_config.json.tmp.{}", std::process::id()));
    match std::fs::write(&tmp, &text) {
        Ok(()) => {
            let mut last = None;
            for _ in 0..6 {
                match std::fs::rename(&tmp, &path) {
                    Ok(()) => return Ok(()),
                    Err(e) => last = Some(e),
                }
                std::thread::sleep(std::time::Duration::from_millis(20));
            }
            let _ = std::fs::remove_file(&tmp);
            Err(last.unwrap())
        }
        Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => std::fs::write(&path, text),
        Err(e) => Err(e),
    }
}

/// Updates some keys of motor_config.json and returns the new config.
pub fn set_cfg_keys(dir: &Path, patch: &Value) -> std::io::Result<Value> {
    let mut cfg = load_cfg_opt(dir).ok_or_else(|| {
        std::io::Error::new(std::io::ErrorKind::InvalidData, "motor_config.json is missing or damaged")
    })?;
    if let (Some(c), Some(p)) = (cfg.as_object_mut(), patch.as_object()) {
        for (k, v) in p {
            c.insert(k.clone(), v.clone());
        }
    }
    write_cfg(dir, &cfg)?;
    Ok(cfg)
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
    #[test]
    fn cfg_salvage_order_and_format() {
        let v = parse_cfg(r#"{"output_backend": "xinput", "a": 1}}"#).unwrap();
        assert_eq!(v["output_backend"], "xinput");
        assert!(parse_cfg("[1,2]").is_none());
        assert!(parse_cfg("garbage").is_none());
        let t = cfg_text(&serde_json::from_str::<Value>(r#"{"z": 1, "a": "é"}"#).unwrap());
        assert_eq!(t, "{\n \"z\": 1,\n \"a\": \"é\"\n}");
    }
}
