//! app.ini (machine paths), same keys as toolkit/config.py read_ini / write_ini.

use std::path::Path;

#[derive(Debug, Clone, Default, PartialEq)]
pub struct AppIni {
    pub usbip: String,
    pub engine: String,
    pub engine_dir: String,
    pub python: String,
    pub watchdog_engine: i64,
}

pub fn parse(text: &str) -> AppIni {
    let mut ini = AppIni { watchdog_engine: 1, ..Default::default() };
    let mut section = String::new();
    for raw in text.lines() {
        let line = raw.trim().trim_start_matches('\u{feff}');
        if line.is_empty() || line.starts_with(';') || line.starts_with('#') {
            continue;
        }
        if line.starts_with('[') && line.ends_with(']') {
            section = line[1..line.len() - 1].trim().to_lowercase();
            continue;
        }
        let Some((k, v)) = line.split_once('=').or_else(|| line.split_once(':')) else { continue };
        let (k, v) = (k.trim().to_lowercase(), v.trim().to_string());
        match (section.as_str(), k.as_str()) {
            ("paths", "usbip") => ini.usbip = v,
            ("paths", "engine") => ini.engine = v,
            ("paths", "engine_dir") => ini.engine_dir = v,
            ("paths", "python") => ini.python = v,
            ("watchdog", "engine") => ini.watchdog_engine = v.parse().unwrap_or(1),
            _ => {}
        }
    }
    ini
}

pub fn read(path: &Path) -> AppIni {
    parse(&std::fs::read_to_string(path).unwrap_or_default())
}

/// Sets `key` in [paths], keeping every other line, section and comment.
pub fn set_path_text(text: &str, key: &str, value: &str) -> String {
    let mut out: Vec<String> = Vec::new();
    let (mut in_paths, mut seen_paths, mut done) = (false, false, false);
    for line in text.lines() {
        let t = line.trim();
        if t.starts_with('[') && t.ends_with(']') {
            if in_paths && !done {
                out.push(format!("{key} = {value}"));
                done = true;
            }
            in_paths = t[1..t.len() - 1].trim().eq_ignore_ascii_case("paths");
            seen_paths |= in_paths;
        } else if in_paths && !done {
            if let Some((k, _)) = t.split_once('=') {
                if k.trim().eq_ignore_ascii_case(key) {
                    out.push(format!("{key} = {value}"));
                    done = true;
                    continue;
                }
            }
        }
        out.push(line.to_string());
    }
    if !done {
        if !seen_paths {
            out.push("[paths]".into());
        }
        out.push(format!("{key} = {value}"));
    }
    out.join("\n") + "\n"
}

pub fn set_path(path: &Path, key: &str, value: &str) -> std::io::Result<()> {
    let text = std::fs::read_to_string(path).unwrap_or_default();
    std::fs::write(path, set_path_text(&text, key, value))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_and_updates_keeping_other_keys() {
        let text = "[paths]\nusbip = \nengine = C:\\E\\xHaptics Engine.exe\npython = py\n\n[watchdog]\nengine = 0\n";
        let ini = parse(text);
        assert_eq!(ini.engine, "C:\\E\\xHaptics Engine.exe");
        assert_eq!(ini.watchdog_engine, 0);
        let t2 = set_path_text(text, "usbip", "C:\\U\\usbip.exe");
        let ini2 = parse(&t2);
        assert_eq!(ini2.usbip, "C:\\U\\usbip.exe");
        assert_eq!(ini2.python, "py");
        assert_eq!(ini2.watchdog_engine, 0);
        assert_eq!(parse(&set_path_text("", "usbip", "x")).usbip, "x");
        assert_eq!(parse("").watchdog_engine, 1);
    }
}
