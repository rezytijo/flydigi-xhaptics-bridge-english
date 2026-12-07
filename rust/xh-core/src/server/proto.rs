//! Virtual Flydigi APEX 6 Pro: USB descriptors, APEX command frames, config RAM (0xA3/0xA4),
//! K5 trigger frames and the stats.log line. Byte-for-byte the same as usbip_apex6.py.

use serde_json::Value;

pub const VID: u16 = 0x37D7;
pub const PID: u16 = 0x2502;
pub const MANUFACTURER: &str = "Flydigi";
pub const PRODUCT: &str = "Flydigi APEX 6";
pub const MS_VENDOR_CODE: u8 = 0x01;

pub const HID_REPORT_DESC: [u8; 27] = [
    0x06, 0xA0, 0xFF, 0x09, 0x01, 0xA1, 0x01, 0x09, 0x01, 0x15, 0x00, 0x26, 0xFF, 0x00, 0x75, 0x08, 0x95, 0x20,
    0x81, 0x02, 0x09, 0x02, 0x95, 0x20, 0x91, 0x02, 0xC0,
];
pub const XUSB_UNKNOWN_DESC: [u8; 17] =
    [0x11, 0x21, 0x00, 0x01, 0x01, 0x25, 0x81, 0x14, 0x00, 0x00, 0x00, 0x00, 0x13, 0x01, 0x08, 0x00, 0x00];
pub const A1_SLOT_STATUS: [u8; 11] = [0x00, 0x89, 0x16, 0x12, 0x41, 0x12, 0x41, 0x12, 0x41, 0x15, 0xB8];
const UUID_GOLDEN: [u8; 16] =
    [0x14, 0x20, 0xC5, 0x6E, 0xAA, 0x1E, 0x00, 0x00, 0x00, 0x00, 0x75, 0x20, 0x01, 0x00, 0x00, 0x00];

fn le16(v: &mut Vec<u8>, x: u16) {
    v.extend_from_slice(&x.to_le_bytes());
}

fn le32(v: &mut Vec<u8>, x: u32) {
    v.extend_from_slice(&x.to_le_bytes());
}

/// String descriptor (UTF-16LE).
pub fn string_desc(s: &str) -> Vec<u8> {
    let raw: Vec<u8> = s.encode_utf16().flat_map(u16::to_le_bytes).collect();
    let mut v = vec![(raw.len() + 2) as u8, 0x03];
    v.extend(raw);
    v
}

/// "MSFT100" OS string descriptor with the vendor code.
pub fn ms_os_string() -> Vec<u8> {
    let mut v = vec![0x12, 0x03];
    v.extend("MSFT100".encode_utf16().flat_map(u16::to_le_bytes));
    v.extend([MS_VENDOR_CODE, 0x00]);
    v
}

/// MS OS 1.0 extended compat id: XUSB10.
pub fn ext_compat_id() -> Vec<u8> {
    let mut v = Vec::new();
    le32(&mut v, 40);
    le16(&mut v, 0x0100);
    le16(&mut v, 4);
    v.push(1);
    v.extend([0u8; 7]);
    v.extend([0, 0]);
    v.extend(b"XUSB10");
    v.extend([0u8; 2 + 8 + 6]);
    v
}

/// MS OS 2.0 descriptor set (46 bytes): configuration + function subset, compatible id XUSB10.
pub fn ms_os_20_set() -> Vec<u8> {
    let mut v = Vec::new();
    le16(&mut v, 10);
    le16(&mut v, 0x0000);
    le32(&mut v, 0x0603_0000);
    le16(&mut v, 46);
    le16(&mut v, 36);
    le16(&mut v, 0x0001);
    v.extend([1, 0]);
    le16(&mut v, 28);
    le16(&mut v, 28);
    le16(&mut v, 0x0002);
    v.extend([0, 0]);
    le16(&mut v, 20);
    le16(&mut v, 20);
    le16(&mut v, 0x0003);
    v.extend(b"XUSB10");
    v.extend([0u8; 10]);
    v
}

/// BOS descriptor with the MS OS 2.0 platform capability.
pub fn bos_desc() -> Vec<u8> {
    let mut v = vec![5, 0x0F];
    le16(&mut v, 33);
    v.push(1);
    v.extend([28, 0x10, 0x05, 0]);
    v.extend([0xDF, 0x60, 0xDD, 0xD8, 0x89, 0x45, 0xC7, 0x4C, 0x9C, 0xD2, 0x65, 0x9D, 0x9E, 0x64, 0x8A, 0x9F]);
    le32(&mut v, 0x0603_0000);
    le16(&mut v, ms_os_20_set().len() as u16);
    v.extend([MS_VENDOR_CODE, 0]);
    v
}

/// Device descriptor. `bcd` changes on every server start (see usbip_apex6.py BCD_DEVICE).
pub fn device_desc(bcd: u16) -> Vec<u8> {
    let mut v = vec![18, 0x01];
    le16(&mut v, 0x0200);
    v.extend([0, 0, 0, 0x40]);
    le16(&mut v, VID);
    le16(&mut v, PID);
    le16(&mut v, bcd);
    v.extend([1, 2, 3, 1]);
    v
}

fn ep(v: &mut Vec<u8>, addr: u8, interval: u8) {
    v.extend([7, 0x05, addr, 0x03]);
    le16(v, 32);
    v.push(interval);
}

/// Configuration: interface 0 = XUSB (vendor 0xFF/0x5D/0x01), interface 1 = vendor HID page 0xFFA0.
pub fn config_desc() -> Vec<u8> {
    let mut body = vec![9, 0x04, 0, 0, 2, 0xFF, 0x5D, 0x01, 0];
    body.extend(XUSB_UNKNOWN_DESC);
    ep(&mut body, 0x81, 4);
    ep(&mut body, 0x01, 4);
    body.extend([9, 0x04, 1, 0, 2, 0x03, 0x00, 0x00, 0]);
    body.extend([9, 0x21]);
    le16(&mut body, 0x0111);
    body.extend([0, 1, 0x22]);
    le16(&mut body, HID_REPORT_DESC.len() as u16);
    ep(&mut body, 0x82, 1);
    ep(&mut body, 0x02, 1);
    let mut v = vec![9, 0x02];
    le16(&mut v, (9 + body.len()) as u16);
    v.extend([2, 1, 0, 0x80, 50]);
    v.extend(body);
    v
}

fn checksum(f: &mut [u8; 32]) {
    f[31] = f[2..31].iter().fold(0u8, |a, b| a.wrapping_add(*b));
}

/// APEX frame: 5A A5 cmd len(=payload+2) pkgIdx payload… sum.
pub fn apex_frame(cmd: u8, payload: &[u8]) -> [u8; 32] {
    let p = &payload[..payload.len().min(26)];
    let mut f = [0u8; 32];
    f[0] = 0x5A;
    f[1] = 0xA5;
    f[2] = cmd;
    f[3] = (p.len() + 2) as u8;
    f[5..5 + p.len()].copy_from_slice(p);
    checksum(&mut f);
    f
}

/// v2.1 frame with a 3-byte header (0xA3/0xA4): 5A A5 cmd payload… sum.
pub fn apex_frame_v21(cmd: u8, payload: &[u8]) -> [u8; 32] {
    let p = &payload[..payload.len().min(28)];
    let mut f = [0u8; 32];
    f[0] = 0x5A;
    f[1] = 0xA5;
    f[2] = cmd;
    f[3..3 + p.len()].copy_from_slice(p);
    checksum(&mut f);
    f
}

/// 0x01 GetInfo reply: deviceType 0x96 (Pro), connection 0x01, features 0xFF, firmware versions.
pub fn getinfo_frame() -> [u8; 32] {
    let mut p = [0u8; 26];
    p[0] = 0x96;
    p[1] = 0x01;
    p[6] = 0x07;
    p[10] = 0x90;
    p[11] = 0x76;
    p[12] = 0x05;
    p[13] = 0x09;
    p[14] = 0x01;
    p[15] = 0x11;
    p[18] = 0x01;
    p[19] = 0x00;
    p[22] = 0x10;
    p[23] = 0x63;
    p[24] = 0xFF;
    apex_frame(0x01, &p)
}

/// 0x04 reply payload: UUID + firmware versions (26 bytes).
pub fn versions_payload() -> Vec<u8> {
    let mut v = UUID_GOLDEN.to_vec();
    v.extend([0x90, 0x76, 0x01, 0x11, 0x01, 0x00, 0x10, 0x63, 0x05, 0x09]);
    v
}

/// 0x07 GetConfigVersions ACK (pkgCount 1, pkgIndex 0, three u16 versions = 1).
pub fn cfgver_frame() -> [u8; 32] {
    let mut f = [0u8; 32];
    f[0] = 0x5A;
    f[1] = 0xA5;
    f[2] = 0x07;
    f[3] = 1;
    f[5..11].copy_from_slice(&[1, 0, 1, 0, 1, 0]);
    checksum(&mut f);
    f
}

/// Default motor configuration (ramId 6) the engine reads back.
pub fn golden_motor64() -> Vec<u8> {
    let mut v = vec![0x02];
    v.extend([0u8; 19]);
    v.extend([0, 0, 0, 1, 0x40, 1, 0x40, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0]);
    v.extend([0u8; 24]);
    v
}

/// Config RAM written by the engine with 0xA4 and read back with 0xA3.
#[derive(Debug, Default)]
pub struct ConfigRam {
    ram: std::collections::HashMap<u8, Vec<u8>>,
    write_ram: Option<u8>,
    write_data: Vec<u8>,
    pub reads: u64,
}

impl ConfigRam {
    /// 0xA3 read: payload [area, ramId, chunkIdx, chunkSize].
    pub fn read(&mut self, p: &[u8]) -> [u8; 32] {
        let (area, ram_id, cidx, csize) = (p[0], p[1], p[2] as usize, p[3] as usize);
        let blob = match self.ram.get(&ram_id) {
            Some(b) => b.clone(),
            None if ram_id == 6 => golden_motor64(),
            None => vec![0u8; 13],
        };
        let off = (cidx * csize).min(blob.len());
        let chunk = &blob[off..(off + csize).min(blob.len())];
        let mut r = vec![area, 0, ram_id, 0];
        r.extend((blob.len() as u16).to_le_bytes());
        r.extend([cidx as u8, chunk.len() as u8]);
        r.extend_from_slice(chunk);
        self.reads += 1;
        apex_frame_v21(0xA3, &r)
    }

    /// 0xA4 write: FULL_BEGIN / FULL_CHUNK / FULL_COMMIT, all acknowledged with status 0.
    pub fn write(&mut self, p: &[u8]) -> Option<[u8; 32]> {
        let sub = *p.first()?;
        let reply = if sub == 0x00 && p.len() >= 10 {
            self.write_ram = Some(p[1]);
            self.write_data.clear();
            vec![0x00, 0x00, p[1]]
        } else if sub == 0x01 && p.len() >= 4 {
            let off = u16::from_le_bytes([p[1], p[2]]) as usize;
            let clen = p[3] as usize;
            let chunk = &p[4..(4 + clen).min(p.len())];
            if self.write_data.len() < off + chunk.len() {
                self.write_data.resize(off + chunk.len(), 0);
            }
            self.write_data[off..off + chunk.len()].copy_from_slice(chunk);
            vec![0x01, 0x00, self.write_ram.unwrap_or(0)]
        } else if sub == 0x02 && p.len() >= 9 {
            let ram_id = self.write_ram.unwrap_or(0);
            let total = u32::from_le_bytes([p[1], p[2], p[3], p[4]]);
            self.ram.insert(ram_id, self.write_data.clone());
            let mut r = vec![0x02, 0x00, ram_id, 0];
            r.extend(((total & 0xFFFF) as u16).to_le_bytes());
            r.extend_from_slice(&p[5..9]);
            r
        } else {
            return None;
        };
        Some(apex_frame_v21(0xA4, &reply))
    }
}

// ------------------------------------------------------------------ K5 trigger frames (0x51)
fn k5_frame(payload: [u8; 8]) -> [u8; 32] {
    let mut f = [0u8; 32];
    f[..5].copy_from_slice(&[0x03, 0x5A, 0xA5, 0x51, 8]);
    f[5..13].copy_from_slice(&payload);
    checksum(&mut f);
    f
}

/// Force-feedback trigger frame. p1..p3 are raised to at least 1 (as in Python).
pub fn k5_force_trigger(side: u8, mode: u8, start: u8, p1: u8, p2: u8, p3: u8, matched: u8) -> [u8; 32] {
    k5_frame([1, side, mode, start, p1.max(1), p2.max(1), p3.max(1), matched])
}

/// Trigger back to normal (mode 0).
pub fn k5_trigger_clear(side: u8) -> [u8; 32] {
    k5_force_trigger(side, 0, 0, 1, 1, 1, 0)
}

/// Mode 1 damping with force 1..255.
pub fn k5_damp_frame(side: u8, force: f64) -> [u8; 32] {
    let f = (force.trunc() as i64).clamp(1, 255) as u8;
    k5_frame([1, side, 1, 0, f, 0, 0, 0])
}

/// Light resting resistance, exactly the payload k5_writer.open_dev() sets.
pub fn k5_trigger_rest(side: u8) -> [u8; 32] {
    k5_frame([1, side, 1, 0, 1, 0, 0, 0])
}

// ------------------------------------------------------------------ stats.log
/// Which layer stops the vibration (flow_verdict).
pub fn flow_verdict(d_nz: i64, d_wq: i64, d_wfail: i64, d_dedup: i64, muted: bool) -> &'static str {
    if muted {
        "静音开关开启(mute.flag)"
    } else if d_nz <= 0 {
        "引擎有帧但全零(音源未点火)"
    } else if d_wfail > 0 && d_wq == 0 {
        "dongle写失败(第3层)"
    } else if d_wq == 0 && d_dedup > 0 {
        "全被去重挡下(第2层)"
    } else if d_wq > 0 {
        "正常转发"
    } else {
        "无有效帧(检查引擎)"
    }
}

/// Python `%s` of a number: floats always show a fraction ("0.0"), ints do not.
pub fn py_str(v: &Value) -> String {
    match v {
        Value::Number(n) if n.is_f64() => {
            let f = n.as_f64().unwrap_or(0.0);
            if f.fract() == 0.0 && f.abs() < 1e16 { format!("{f:.1}") } else { format!("{f}") }
        }
        Value::Number(n) => n.to_string(),
        Value::String(s) => s.clone(),
        Value::Null => "None".into(),
        other => other.to_string(),
    }
}

/// One stats.log line (stats_line); `clock` is "HH:MM:SS".
pub fn stats_line(clock: &str, snap: &Value, verdict: &str, d: &Value, silence: f64) -> String {
    let i = |v: &Value, k: &str| v.get(k).and_then(|x| x.as_i64().or_else(|| x.as_f64().map(|f| f.trunc() as i64))).unwrap_or(0);
    let s = |k: &str| snap.get(k).map(py_str).unwrap_or_else(|| "0".into());
    let qcmd = snap.get("qcmd").map(py_str).unwrap_or_default();
    format!(
        "[{clock}] frames={} nonzero={} maxL={} maxR={} k5w={} | t_nz={} t_max={} l_max={} r_max={} | \
         urb8ms={} maxlat={}ms gc={}ms q={} qmax={}({qcmd}) a3={} hw={}ms({}) dw={}ms({}) | \
         判层={verdict} 本周期:投喂={} 失败={} 去重={} 节流={} 慢写={} 相位重置={} 静默={silence:.1}s | park=q{} rel={}/s",
        i(snap, "n"), i(snap, "nz"), i(snap, "ml"), i(snap, "mr"), i(snap, "kw"),
        i(snap, "tnz"), i(snap, "tmax"), i(snap, "lmax"), i(snap, "rmax"),
        i(snap, "slow"), s("maxlat"), s("gcpause"), i(snap, "q"), i(snap, "qmax"), i(snap, "a3"),
        s("hw"), i(snap, "hwn"), s("dw"), i(snap, "dwn"),
        i(d, "_wq"), i(d, "_wfail"), i(d, "_dedup_hits"), i(d, "_throt"), i(d, "_sloww"), i(d, "_phase"),
        i(snap, "park_q"), i(d, "in_rel"),
    )
}
