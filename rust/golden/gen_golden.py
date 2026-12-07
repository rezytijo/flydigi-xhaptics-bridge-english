"""Golden-file generator for the Rust port of the bridge server (phase 2).

Runs the ORIGINAL Python functions (branch feat/ui-modernization) with deterministic
inputs and a fake clock, and writes their outputs to JSON. The Rust tests replay the
same inputs and must produce exactly the same outputs.

Usage (Python 3.10+, no third-party packages needed):
    git worktree add ../xhb-python feat/ui-modernization      # once
    python rust/golden/gen_golden.py ../xhb-python rust/xh-core/tests/golden/server_pure.json

Re-run whenever the Python server logic changes.
"""
import json
import math
import random
import sys
import time as real_time


class FakeClock:
    """Stands in for the `time` module inside usbip_apex6 (decode uses time())."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def strftime(self, fmt, *a):
        return "12:00:00"

    def perf_counter(self):
        return real_time.perf_counter()

    def sleep(self, s):
        pass


def hx(b):
    return None if b is None else bytes(b).hex()


def main(src, out_path):
    sys.path.insert(0, src)
    import usbip_apex6 as S
    import trig_force as TF
    import trig_rattle as TR

    clock = FakeClock()
    S._t = clock
    rnd = random.Random(20261207)
    g = {}

    # ---------------------------------------------------------------- descriptors
    g["descriptors"] = {
        "hid_report": hx(S.HID_REPORT_DESC), "xusb_unknown": hx(S.XUSB_UNKNOWN_DESC),
        "ms_os_string": hx(S.MS_OS_STRING), "ext_compat_id": hx(S.EXT_COMPAT_ID),
        "ms_os_20_set": hx(S.MS_OS_20_SET), "bos": hx(S.BOS_DESC), "config": hx(S.CONFIG_DESC),
        "device_bcd_0142": hx(S.struct.pack("<BBHBBBBHHHBBBB", 18, 0x01, 0x0200, 0, 0, 0, 0x40,
                                            S.VID, S.PID, 0x0142, 1, 2, 3, 1)),
        "device_live_matches": S.DEVICE_DESC == S.struct.pack(
            "<BBHBBBBHHHBBBB", 18, 0x01, 0x0200, 0, 0, 0, 0x40, S.VID, S.PID, S.BCD_DEVICE, 1, 2, 3, 1),
        "strings": {s: hx(S.string_desc(s)) for s in ("Flydigi", "Flydigi APEX 6", "APEX6_12345", "")},
    }

    # ---------------------------------------------------------------- frames
    frames = []
    for cmd in (0x01, 0x04, 0x07, 0x53, 0x57, 0xA1):
        for n in (0, 1, 5, 26, 30):
            p = bytes(rnd.randrange(256) for _ in range(n))
            frames.append({"cmd": cmd, "payload": hx(p), "out": hx(S.apex_frame(cmd, p))})
    v21 = []
    for cmd in (0xA3, 0xA4):
        for n in (0, 3, 28, 31):
            p = bytes(rnd.randrange(256) for _ in range(n))
            v21.append({"cmd": cmd, "payload": hx(p), "out": hx(S.apex_frame_v21(cmd, p))})
    g["frames"] = {"apex": frames, "v21": v21, "getinfo": hx(S.getinfo_frame()),
                   "cfgver": hx(S.cfgver_frame()), "versions_payload": hx(S.versions_payload()),
                   "a1_slot_status": hx(S.A1_SLOT_STATUS), "golden_motor64": hx(S.GOLDEN_MOTOR64)}

    # ---------------------------------------------------------------- A3 / A4 config RAM
    S.CFG_RAM.clear()
    S.CFG_WRITE.update(ram=None, data=bytearray())
    ops = [("a3", "00060014"), ("a3", "00060114"), ("a3", "00060214"), ("a3", "00060314"),
           ("a3", "00050010"), ("a4", "0007" + "20000000" + "deadbeef"),
           ("a4", "010000" + "08" + "0102030405060708"), ("a4", "010800" + "04" + "aabbccdd"),
           ("a4", "02" + "0c000000" + "11223344"), ("a3", "00070008"), ("a3", "00070108"),
           ("a4", "05"), ("a4", "0001"), ("a4", "01ff"), ("a4", "0201"),
           ("a4", "0006" + "10000000" + "00000000"), ("a4", "010400" + "02" + "eeff"),
           ("a4", "02" + "06000000" + "01020304"), ("a3", "00060006")]
    g["config_ram"] = [{"op": op, "in": p, "out": hx((S.handle_a3_read if op == "a3" else S.handle_a4_write)(
        bytes.fromhex(p)))} for op, p in ops]

    # ---------------------------------------------------------------- K5 trigger frames
    k5 = []
    for side in (0, 1):
        for args in ((0,), (1, 0, 1, 1, 1, 0), (2, 0, 0, 120, 60, 0), (2, 10, 255, 0, 255, 1), (1, 3, 5)):
            k5.append({"fn": "force", "side": side, "args": list(args), "out": hx(S.k5_force_trigger(side, *args))})
        k5.append({"fn": "clear", "side": side, "args": [], "out": hx(S.k5_trigger_clear(side))})
        k5.append({"fn": "rest", "side": side, "args": [], "out": hx(S.k5_trigger_rest(side))})
        for force in (-5, 0, 1, 37.6, 255, 999):
            k5.append({"fn": "damp", "side": side, "args": [force], "out": hx(S.k5_damp_frame(side, force))})
    g["k5_frames"] = k5

    # ---------------------------------------------------------------- level curves + decode_57
    base_cfg = dict(S._CFG_DEFAULTS)
    g["cfg_defaults"] = base_cfg
    variants = {
        "default": {},
        "rotor_merged": {"k5_rotor_gain": 1},
        "rotor_merged_fixed": {"k5_rotor_gain": 1, "k5_transient_adaptive": 0},
        "pcen": {"k5_pcen": 1},
        "pcen_strong": {"k5_pcen": 1, "strength": 160, "k5_floor": 30, "k5_knee": 200, "k5_lpf_hz": 60},
        "loud_gain": {"pcm_gain": 200, "strength": 140, "threshold": 5.5},
        "rotor_soft": {"k5_rotor_gain": 1, "k5_gamma": 1.4, "strength": 70, "k5_transient_k": 1.5},
    }

    def set_cfg(v):
        S.CFG.clear()
        S.CFG.update(base_cfg)
        S.CFG.update(v)

    curves = []
    for name, v in variants.items():
        set_cfg(v)
        rows = []
        for rms in [0, 1, 2.99, 3, 3.01, 5, 7.5, 10, 20, 33.3, 50, 64, 80, 100, 120, 127, 140]:
            rows.append([rms, S._level_from_rms(rms, False), S._level_from_rms(rms, True),
                         S._pcen_level(rms, 0.0), S._pcen_level(rms, 12.5), S._pcen_level(rms, 40.0, alpha=0.5)])
        curves.append({"variant": name, "rows": rows})
    g["level_curves"] = curves

    def signal(n):
        """Payload sequence: silence, sine bursts of rising level, sharp hits, noise, a short payload."""
        seq = []
        ph = 0.0
        for k in range(n):
            seg = (k // 25) % 6
            body = bytearray(24)
            for i in range(8):
                ph += 0.37 + 0.05 * seg
                if seg == 0:
                    l = r = t = 0
                elif seg == 1:
                    amp = 8 + k % 25
                    l, r, t = amp * math.sin(ph), amp * math.sin(ph * 1.3), (amp // 2) * math.sin(ph * 0.7)
                elif seg == 2:
                    amp = 100 if (k % 25) in (3, 4, 12) and i >= 6 else 6
                    l, r, t = amp * math.sin(ph), -amp * math.sin(ph), amp * 0.9
                elif seg == 3:
                    l, r, t = rnd.uniform(-60, 60), rnd.uniform(-20, 20), rnd.uniform(-127, 127)
                elif seg == 4:
                    l, r, t = 40 + 30 * math.sin(ph), 0, 0      # DC-offset signal (pcen DC tracker)
                else:
                    l, r, t = 127 * math.sin(ph), 127 * math.cos(ph), -128 if i % 2 else 127
                body[i * 3] = max(0, min(255, int(round(t)) + 128))
                body[i * 3 + 1] = max(0, min(255, int(round(l)) + 128))
                body[i * 3 + 2] = max(0, min(255, int(round(r)) + 128))
            if k % 97 == 50:
                body = body[:7]                                   # truncated payload: 2 sub-frames
            if k % 131 == 70:
                body = body[:2]                                   # too short: no sub-frame
            seq.append(bytes(body) + bytes(rnd.randrange(256) for _ in range(2)))
        return seq

    payloads = [hx(p) for p in signal(400)]
    dec = []
    for name, v in variants.items():
        set_cfg(v)
        S._57_reset()
        clock.now = 5000.0
        res = []
        for k, p in enumerate(payloads):
            clock.now = 5000.0 + k * 0.008 + (0.003 if k % 7 == 0 else 0.0)
            res.append(list(S.decode_57(bytes.fromhex(p))))
        dec.append({"variant": name, "cfg": v, "out": res})
    g["decode_57"] = {"payloads": payloads, "base_time": 5000.0, "step": 0.008, "jitter_every": 7,
                      "jitter": 0.003, "runs": dec}
    set_cfg({})

    # ---------------------------------------------------------------- trigger renderers
    levels = []
    lv = 0.0
    for k in range(600):
        seg = (k // 60) % 5
        if seg == 0:
            lv = 0
        elif seg == 1:
            lv = 30 + 20 * math.sin(k / 5.0)
        elif seg == 2:
            lv = 200 if k % 15 == 0 else max(0, lv * 0.7)
        elif seg == 3:
            lv = rnd.uniform(0, 255)
        else:
            lv = -90 if k % 2 else 4
        levels.append(round(lv, 3))
    times = [round(100.0 + k * 0.008 + (0.005 if k % 11 == 0 else 0.0), 6) for k in range(600)]

    tf_vars = {"default": dict(TF.DEFAULTS),
               "punchy": dict(TF.DEFAULTS, tf_punch_db=30, tf_step=4, tf_max=220, tf_gain=1.3, tf_idle_release_s=0.5)}
    tf_runs = []
    for name, c in tf_vars.items():
        fr, gate = TF.ForceRenderer(c), TF.WriteGate(c)
        out = []
        for t, l in zip(times, levels):
            f = fr.step(t, l)
            q = fr.quantize(f)
            out.append([round(f, 9), q, gate.allow(t, q)])
        tf_runs.append({"variant": name, "cfg": c, "out": out, "writes": gate.writes, "blocked": gate.blocked})

    tr_vars = {"default": dict(TR.DEFAULTS),
               "tight": dict(TR.DEFAULTS, tr_thr=12, tr_step=5, tr_knee=0.3, tr_ceiling=0.95, tr_head_db=20,
                             tr_min_iv_ms=60)}
    tr_runs = []
    for name, c in tr_vars.items():
        ra, gate = TR.Rattle(c), TR.Gate(c)
        out = []
        prev = None
        for t, l in zip(times, levels):
            dt = 0.008 if prev is None else max(0.004, min(0.05, t - prev))
            prev = t
            act = ra.update(t, l, dt)
            allow = gate.allow(t, act[1]) if act and act[0] == "set" else None
            out.append([list(act) if act else None, allow])
        tr_runs.append({"variant": name, "cfg": c, "out": out, "heads": ra.heads, "writes": gate.writes})
    compose = [[x, k, c, round(TR.compose(x, k, c), 12)]
               for x in (-0.5, 0, 0.1, 0.25, 0.5, 0.75, 1, 1.5) for k, c in ((0.5, 0.8), (0.3, 0.95), (0.9, 0.2), (0.01, 1.2))]
    g["trig"] = {"levels": levels, "times": times, "force": tf_runs, "rattle": tr_runs, "compose": compose}

    # ---------------------------------------------------------------- stats verdict + line
    verd = []
    for args in ((0, 5, 0, 0, False), (3, 0, 2, 0, False), (3, 0, 0, 9, False), (3, 4, 0, 0, False),
                 (3, 0, 0, 0, False), (3, 4, 0, 0, True), (-1, 0, 0, 0, False)):
        verd.append([list(args), S.flow_verdict(*args)])
    snap = {"n": 12520, "nz": 1118, "ml": 249, "mr": 235, "kw": 1305, "tnz": 500, "tmax": 185, "lmax": 249,
            "rmax": 235, "slow": 0, "maxlat": 0.0, "gcpause": 1.5, "q": 1, "qmax": 1, "qcmd": "0x04", "a3": 5,
            "hw": 133.9, "hwn": 14, "dw": 545.6, "dwn": 1, "park_q": 1}
    d = {"_wq": 1029, "_wfail": 0, "_dedup_hits": 1746, "_throt": 0, "_sloww": 0, "_phase": 0, "in_rel": 168400}
    g["stats"] = {"verdicts": verd, "snap": snap, "d": d, "silence": 20.04,
                  "line": S.stats_line(snap, "正常转发", d, 20.04),
                  "line_empty": S.stats_line({"n": 0, "nz": 0, "ml": 0, "mr": 0, "kw": 0}, "无有效帧(检查引擎)", {}, 0.0)}

    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(g, f, ensure_ascii=False, indent=1)
    print("golden written: %s (%d decode runs x %d payloads)" % (out_path, len(dec), len(payloads)))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
