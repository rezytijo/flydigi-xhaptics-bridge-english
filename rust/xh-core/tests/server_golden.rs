//! Parity with the Python bridge server: replays the inputs recorded in
//! tests/golden/server_pure.json (written by rust/golden/gen_golden.py from the Python code)
//! and requires identical outputs.

use serde_json::Value;
use xh_core::server::cfg::Cfg;
use xh_core::server::dsp::{self, Decoder};
use xh_core::server::proto::{self, ConfigRam};
use xh_core::server::trig::{self, ForceRenderer, Gate, Rattle, RattleAct, WriteGate};

fn golden() -> Value {
    let p = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/golden/server_pure.json");
    serde_json::from_str(&std::fs::read_to_string(p).expect("golden file")).expect("golden json")
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn unhex(s: &str) -> Vec<u8> {
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
}

fn s(v: &Value) -> &str {
    v.as_str().unwrap()
}

#[test]
fn defaults_match_python_cfg() {
    let g = golden();
    assert_eq!(Value::Object(Cfg::defaults_map()), g["cfg_defaults"]);
}

#[test]
fn descriptors() {
    let g = golden();
    let d = &g["descriptors"];
    assert_eq!(hex(&proto::HID_REPORT_DESC), s(&d["hid_report"]));
    assert_eq!(hex(&proto::XUSB_UNKNOWN_DESC), s(&d["xusb_unknown"]));
    assert_eq!(hex(&proto::ms_os_string()), s(&d["ms_os_string"]));
    assert_eq!(hex(&proto::ext_compat_id()), s(&d["ext_compat_id"]));
    assert_eq!(hex(&proto::ms_os_20_set()), s(&d["ms_os_20_set"]));
    assert_eq!(hex(&proto::bos_desc()), s(&d["bos"]));
    assert_eq!(hex(&proto::config_desc()), s(&d["config"]));
    assert_eq!(hex(&proto::device_desc(0x0142)), s(&d["device_bcd_0142"]));
    for (text, want) in d["strings"].as_object().unwrap() {
        assert_eq!(hex(&proto::string_desc(text)), s(want), "string {text:?}");
    }
}

#[test]
fn frames() {
    let g = golden();
    let f = &g["frames"];
    for c in f["apex"].as_array().unwrap() {
        let out = proto::apex_frame(c["cmd"].as_u64().unwrap() as u8, &unhex(s(&c["payload"])));
        assert_eq!(hex(&out), s(&c["out"]), "apex {c}");
    }
    for c in f["v21"].as_array().unwrap() {
        let out = proto::apex_frame_v21(c["cmd"].as_u64().unwrap() as u8, &unhex(s(&c["payload"])));
        assert_eq!(hex(&out), s(&c["out"]), "v21 {c}");
    }
    assert_eq!(hex(&proto::getinfo_frame()), s(&f["getinfo"]));
    assert_eq!(hex(&proto::cfgver_frame()), s(&f["cfgver"]));
    assert_eq!(hex(&proto::versions_payload()), s(&f["versions_payload"]));
    assert_eq!(hex(&proto::A1_SLOT_STATUS), s(&f["a1_slot_status"]));
    assert_eq!(hex(&proto::golden_motor64()), s(&f["golden_motor64"]));
}

#[test]
fn config_ram_transactions() {
    let g = golden();
    let mut ram = ConfigRam::default();
    for c in g["config_ram"].as_array().unwrap() {
        let p = unhex(s(&c["in"]));
        let out = if c["op"] == "a3" { Some(ram.read(&p)) } else { ram.write(&p) };
        assert_eq!(out.map(|o| hex(&o)), c["out"].as_str().map(String::from), "{c}");
    }
}

#[test]
fn k5_trigger_frames() {
    let g = golden();
    for c in g["k5_frames"].as_array().unwrap() {
        let side = c["side"].as_u64().unwrap() as u8;
        let a: Vec<f64> = c["args"].as_array().unwrap().iter().map(|x| x.as_f64().unwrap()).collect();
        let arg = |i: usize, d: u8| a.get(i).map(|x| *x as u8).unwrap_or(d);
        let out = match s(&c["fn"]) {
            "force" => proto::k5_force_trigger(side, arg(0, 0), arg(1, 0), arg(2, 1), arg(3, 1), arg(4, 1), arg(5, 0)),
            "clear" => proto::k5_trigger_clear(side),
            "rest" => proto::k5_trigger_rest(side),
            _ => proto::k5_damp_frame(side, a[0]),
        };
        assert_eq!(hex(&out), s(&c["out"]), "{c}");
    }
}

fn variant_cfg(name: &str) -> Cfg {
    let g = golden();
    let run = g["decode_57"]["runs"].as_array().unwrap().iter().find(|r| r["variant"] == name).unwrap().clone();
    Cfg::with(&run["cfg"])
}

#[test]
fn level_curves() {
    let g = golden();
    for v in g["level_curves"].as_array().unwrap() {
        let c = variant_cfg(s(&v["variant"]));
        for row in v["rows"].as_array().unwrap() {
            let r: Vec<f64> = row.as_array().unwrap().iter().map(|x| x.as_f64().unwrap()).collect();
            let got = [
                dsp::level_from_rms(&c, r[0], false) as f64,
                dsp::level_from_rms(&c, r[0], true) as f64,
                dsp::pcen_level(&c, r[0], 0.0, None) as f64,
                dsp::pcen_level(&c, r[0], 12.5, None) as f64,
                dsp::pcen_level(&c, r[0], 40.0, Some(0.5)) as f64,
            ];
            assert_eq!(&got[..], &r[1..], "variant {} rms {}", v["variant"], r[0]);
        }
    }
}

#[test]
fn decode_57_sequences() {
    let g = golden();
    let d = &g["decode_57"];
    let payloads: Vec<Vec<u8>> = d["payloads"].as_array().unwrap().iter().map(|p| unhex(s(p))).collect();
    let (base, step) = (d["base_time"].as_f64().unwrap(), d["step"].as_f64().unwrap());
    let (every, jitter) = (d["jitter_every"].as_u64().unwrap() as usize, d["jitter"].as_f64().unwrap());
    for run in d["runs"].as_array().unwrap() {
        let c = Cfg::with(&run["cfg"]);
        let mut dec = Decoder::new();
        for (k, (p, want)) in payloads.iter().zip(run["out"].as_array().unwrap()).enumerate() {
            let now = base + k as f64 * step + if k % every == 0 { jitter } else { 0.0 };
            let (t, l, r) = dec.decode(&c, p, now);
            let want: Vec<i64> = want.as_array().unwrap().iter().map(|x| x.as_i64().unwrap()).collect();
            assert_eq!(vec![t, l, r], want, "variant {} payload #{k}", run["variant"]);
        }
    }
}

#[test]
fn trigger_renderers() {
    let g = golden();
    let tg = &g["trig"];
    let levels: Vec<f64> = tg["levels"].as_array().unwrap().iter().map(|x| x.as_f64().unwrap()).collect();
    let times: Vec<f64> = tg["times"].as_array().unwrap().iter().map(|x| x.as_f64().unwrap()).collect();
    for run in tg["force"].as_array().unwrap() {
        let c = Cfg::from_value(&run["cfg"]);
        let (mut fr, mut gate) = (ForceRenderer::new(), WriteGate::default());
        for (k, want) in run["out"].as_array().unwrap().iter().enumerate() {
            let f = fr.step(&c, times[k], levels[k]);
            let q = fr.quantize(&c, f);
            let allow = gate.allow(&c, times[k], q);
            assert!((f - want[0].as_f64().unwrap()).abs() < 1e-8, "force {} #{k}: {f} vs {}", run["variant"], want[0]);
            assert_eq!((q, allow), (want[1].as_i64().unwrap(), want[2].as_bool().unwrap()), "force {} #{k}", run["variant"]);
        }
        assert_eq!((gate.writes, gate.blocked), (run["writes"].as_u64().unwrap(), run["blocked"].as_u64().unwrap()));
    }
    for run in tg["rattle"].as_array().unwrap() {
        let c = Cfg::from_value(&run["cfg"]);
        let (mut ra, mut gate) = (Rattle::new(), Gate::default());
        let mut prev: Option<f64> = None;
        for (k, want) in run["out"].as_array().unwrap().iter().enumerate() {
            let t = times[k];
            let dt = prev.map(|p| (t - p).min(0.05).max(0.004)).unwrap_or(0.008);
            prev = Some(t);
            let act = ra.update(&c, t, levels[k], dt);
            let allow = match act {
                Some(RattleAct::Set(p2, _)) => Some(gate.allow(&c, t, p2)),
                _ => None,
            };
            let got = match act {
                None => Value::Null,
                Some(RattleAct::Rest) => serde_json::json!(["rest"]),
                Some(RattleAct::Set(a, b)) => serde_json::json!(["set", a, b]),
            };
            assert_eq!(got, want[0], "rattle {} #{k}", run["variant"]);
            assert_eq!(allow, want[1].as_bool(), "rattle gate {} #{k}", run["variant"]);
        }
        assert_eq!((ra.heads, gate.writes), (run["heads"].as_u64().unwrap(), run["writes"].as_u64().unwrap()));
    }
    for row in tg["compose"].as_array().unwrap() {
        let r: Vec<f64> = row.as_array().unwrap().iter().map(|x| x.as_f64().unwrap()).collect();
        assert!((trig::compose(r[0], r[1], r[2]) - r[3]).abs() < 1e-11, "compose {row}");
    }
}

#[test]
fn stats_verdicts_and_line() {
    let g = golden();
    let st = &g["stats"];
    for row in st["verdicts"].as_array().unwrap() {
        let a = row[0].as_array().unwrap();
        let n = |i: usize| a[i].as_i64().unwrap();
        assert_eq!(proto::flow_verdict(n(0), n(1), n(2), n(3), a[4].as_bool().unwrap()), s(&row[1]));
    }
    let line = proto::stats_line("12:00:00", &st["snap"], "正常转发", &st["d"], st["silence"].as_f64().unwrap());
    assert_eq!(line, s(&st["line"]));
    let empty = serde_json::json!({"n": 0, "nz": 0, "ml": 0, "mr": 0, "kw": 0});
    assert_eq!(proto::stats_line("12:00:00", &empty, "无有效帧(检查引擎)", &serde_json::json!({}), 0.0), s(&st["line_empty"]));
}
