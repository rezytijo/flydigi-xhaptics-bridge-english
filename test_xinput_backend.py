# -*- coding: utf-8 -*-
"""test_xinput_backend.py — engine_xinput.XInputBackend 离线自测。

运行方式（与项目子进程一致，-I 隔离模式）：
    python -I test_xinput_backend.py

覆盖：模块导入、后端实例化、K5 接口契约成员、rumble（手柄在就真震 0.5s
弱震动再归零）、去重/保持语义、trigger/set_rattle/trigger_rest/set_damp
状态机、探针文件生成（k5_probe.log 兼容格式）、安全归零、usbip_apex6
语法（ast.parse）、usbip_apex6.Apex6Virtual.on_out 集成（ep1 + 0x57 路径）。
"""
import ast
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_BASE = os.path.dirname(os.path.abspath(__file__))
if _BASE not in sys.path:
    sys.path.insert(0, _BASE)

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("[PASS] %s %s" % (name, detail))
    else:
        FAIL.append(name)
        print("[FAIL] %s %s" % (name, detail))


# ---- 1. 模块导入 + DLL 状态 ------------------------------------------------
t0 = time.time()
try:
    import engine_xinput as ex
    check("import_engine_xinput", True,
          "DLL=%s" % (ex._XI_NAME or "无(写调用静默降级)"))
except Exception as e:
    check("import_engine_xinput", False, repr(e))
    _finish = None
    print("致命：模块导入失败，剩余用例跳过")
    sys.exit(1)

# ---- 2. 实例化（活配置 = motor_config.json，缺省兜底） ----------------------
cfg = {}
try:
    with open(os.path.join(_BASE, "motor_config.json"), "r", encoding="utf-8") as f:
        cfg = json.load(f)
except Exception as e:
    print("[cfg] motor_config.json 读取失败，用内置默认: %r" % (e,))
cfg_get = lambda k, d=None: cfg.get(k, d)   # noqa: E731

try:
    be = ex.XInputBackend(cfg_get=cfg_get)
    check("instantiate", True)
except Exception as e:
    check("instantiate", False, repr(e))
    sys.exit(1)

# ---- 3. K5 接口契约成员 ----------------------------------------------------
need_methods = ["rumble", "trigger", "trigger_rest", "set_damp", "set_rattle"]
need_attrs = ["writes", "_trig_mode", "_last_nz", "_mute", "_tf_last", "_tr_last",
              "_dedup_hits", "_wq", "_wfail", "_throt", "_sloww", "_phase",
              "_level_now", "_last_rumble_ts", "_trig_burst_ts", "_last_send"]
miss = [m for m in need_methods if not callable(getattr(be, m, None))]
miss += [a for a in need_attrs if not hasattr(be, a)]
check("k5_interface_contract", not miss, "缺失: %r" % (miss,))

# ---- 4. rumble：不抛异常 + 状态语义（手柄在就真震）--------------------------
# Wait for the slot probe to settle first: when a pad is present, its async
# "online" event calls _reset_state(), which would wipe _last_nz right after the
# rumble below (race seen with a real pad on slot 0). No pad → returns quickly.
_t_wait = time.time()
while not getattr(be, "_connected", False) and time.time() - _t_wait < 1.5:
    time.sleep(0.05)
try:
    be.rumble(40, 40)          # 弱震动（boost 后 ≈150 电平）
    time.sleep(0.5)            # 真震 0.5s（手柄在线时）
    check("rumble_no_raise", True,
          "last_nz=%r level_now=%r" % (be._last_nz, be._level_now))
except Exception as e:
    check("rumble_no_raise", False, repr(e))
check("rumble_last_nz_recorded", be._last_nz[0] > 0 and be._last_nz[1] > 0,
      "_last_nz=%r" % (be._last_nz,))

# 短零保持：hold_ms 窗口内的 rumble(0,0) 应保持上一次非零电平（转子不停转）
be.rumble(120, 120)              # 新的非零电平（大跳放行）
nz_before = be._last_nz
be.rumble(0, 0)                  # 立刻短零（< hold_ms）→ 保持
check("rumble_short_zero_hold",
      be._last_nz == nz_before and be._level_now != (0, 0),
      "_last_nz 未变, level_now=%r（电平保持语义）" % (be._level_now,))

# ---- 5. 死区去重：同电平快速重复 → _dedup_hits 增长 -------------------------
time.sleep(float(cfg.get("hold_ms", 140)) / 1000.0 + 0.05)
be.rumble(0, 0)               # 超过 hold_ms 的真归零
time.sleep(0.15)
d0 = be._dedup_hits
be.rumble(100, 100)           # 大跳放行，建立基准
be.rumble(100, 100)           # 同电平：死区内 → 去重
check("rumble_dedup", be._dedup_hits > d0,
      "_dedup_hits %d -> %d" % (d0, be._dedup_hits))

# ---- 6. 扳机状态机（不抛异常 + _trig_mode 变化）-----------------------------
try:
    be.trigger(1, 2, 0, 1, 150, 60)      # mode 2 爆发 → 双转子满幅 ~200ms 脉冲
    check("trigger_mode2_state", be._trig_mode == 2 and be._trig_burst_ts > 0,
          "_trig_mode=%d burst_ts=%.3f" % (be._trig_mode, be._trig_burst_ts))
    be.set_rattle(120, 50)               # 机枪抖动 → p2 直接映射转子脉冲
    check("set_rattle_state", be._trig_mode == 2, "_trig_mode=%d" % be._trig_mode)
    be.trigger_rest()                    # 回落常态
    check("trigger_rest_state", be._trig_mode == 1 and be._trig_burst_ts == 0.0,
          "_trig_mode=%d" % be._trig_mode)
    be.set_damp(100)
    check("set_damp_state", be._trig_mode == 1, "_trig_mode=%d" % be._trig_mode)
    be.set_damp(0)
    check("set_damp_release_state", be._trig_mode == 0, "_trig_mode=%d" % be._trig_mode)
    be.trigger_rest()                    # 收尾回常态
except Exception as e:
    check("trigger_state_machine", False, repr(e))

# ---- 7. 探针文件生成（k5_probe.log 兼容格式）-------------------------------
time.sleep(0.4)               # 写线程 0.1s 节拍落盘
probe_path = os.path.join(_BASE, "k5_probe.log")
probe_ok, keys_missing = False, []
try:
    with open(probe_path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 4000))
        data = f.read().decode("utf-8", "replace")
    last = None
    for line in reversed(data.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            last = json.loads(line)
            break
    if last:
        need = ["ts", "writes", "ok", "fail", "last_cmd", "level", "peak",
                "trig_mode", "trig_side", "trig_level", "nz_period", "nz",
                "max_level", "last_hex", "trig_period", "trig_log",
                "max_ms", "avg_ms"]
        keys_missing = [k for k in need if k not in last]
        probe_ok = not keys_missing and last.get("writes", 0) >= 1
        detail = "writes=%s level=%s trig_mode=%s avg_ms=%s" % (
            last.get("writes"), last.get("level"), last.get("trig_mode"),
            last.get("avg_ms"))
    else:
        detail = "探针无 JSON 行"
except Exception as e:
    detail = repr(e)
check("probe_file_generated", probe_ok, detail + (" 缺字段:%r" % keys_missing
                                                  if keys_missing else ""))

# ---- 8. 安全归零：2s 无新 rumble 且电平非零 → 自动归零 ----------------------
be.rumble(90, 90)             # 建立非零电平（大跳放行）
time.sleep(2.5)               # > 2.0s 安全窗口
check("safety_zero", be._level_now == (0, 0), "_level_now=%r" % (be._level_now,))

# ---- 9. usbip_apex6.py 语法（ast.parse）------------------------------------
try:
    with open(os.path.join(_BASE, "usbip_apex6.py"), "r", encoding="utf-8") as f:
        src = f.read()
    ast.parse(src, filename="usbip_apex6.py")
    check("usbip_apex6_ast_parse", True, "%d 字节" % len(src))
except Exception as e:
    check("usbip_apex6_ast_parse", False, repr(e))

# ---- 10. on_out 集成（ep1 xusb 直通 + 0x57 音频帧）-------------------------
try:
    import usbip_apex6 as ua
    dev = ua.Apex6Virtual(busid="1-1", k5=be)
    # ep1：xusb22 震动报文 [00 08 LT RT ...]
    be._dedup_hits = 0
    dev.on_out(bytes([0x00, 0x08, 0, 0, 100, 80]) + bytes(6), ep=1)
    w0 = be.writes
    # 0x57：8 子帧 × 3B（t/l/r 线上编码 i8+128），构造持续左通道音频
    body = bytearray(24)
    for i in range(8):
        body[i * 3 + 1] = 128 + 60    # l 通道 ≈ +60
        body[i * 3 + 2] = 128 + 30    # r 通道 ≈ +30
    f = bytearray(32)
    f[0], f[1], f[2], f[3], f[4] = 0x5A, 0xA5, 0x57, 26, 1
    f[5:29] = body
    ck = 0
    for i in range(2, 31):
        ck = (ck + f[i]) & 0xFF
    f[31] = ck
    dev.on_out(bytes(f))
    dev.on_out(bytes(f))
    time.sleep(0.3)
    integrated = (be._wq + be._wfail > 0 or be.writes > 0)
    check("on_out_integration", integrated,
          "writes=%d _wq=%d _wfail=%d muted=%s" % (
              be.writes, be._wq, be._wfail, os.path.exists(
                  os.path.join(_BASE, "mute.flag"))))
    # 帧处理计数：0x57 帧数 + ep1 直通
    check("on_out_frame_counters", ua._STATS.get("n", 0) >= 2,
          "_STATS n=%d" % ua._STATS.get("n", 0))
except Exception as e:
    check("on_out_integration", False, repr(e))

# ---- 收尾：归零状态退出，汇报 ------------------------------------------------
be.rumble(0, 0) if (be._last_nz[0] and time.time() - be._last_nz[0] >
                    float(cfg.get("hold_ms", 140)) / 1000.0) else time.sleep(0.2)
time.sleep(0.3)

print("-" * 60)
print("通过 %d / 失败 %d  （耗时 %.1fs）" % (len(PASS), len(FAIL), time.time() - t0))
if FAIL:
    print("失败项: %r" % (FAIL,))
sys.exit(1 if FAIL else 0)
