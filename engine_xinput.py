# -*- coding: utf-8 -*-
"""engine_xinput.py — XInput 输出后端：任意 Xbox 协议手柄直驱（XInputSetState）。

背景（2026-11-28 任务）：
  usbip_apex6.py 的 K5 后端把虚拟飞智八爪鱼6收到的震动指令转发给物理八爪鱼5
  dongle（厂商私有 HID，写进程隔离 + 12.5/s DPC 限流）。本后端把同一份指令
  用标准 XInput API 打到任意插在电脑上的 Xbox 协议手柄的转子上。

  XInputSetState 是轻量标准调用，没有 Flydigi 私有驱动的 ~20ms DPC 问题，
  所以 **不做令牌桶限流**（K5 的 k5_min_iv/k5_tok_cap 在这里仅保留字段兼容，
  不参与节拍）。rumble 仍然走死区去重 + 保活重发：XInput 同样是"电平保持型"
  （设置后保持直到下次设置），重复写同一电平纯属浪费。

接口契约 = K5 的完整子集（usbip_apex6.Apex6Virtual.on_out 与 _stats_watcher
实际读写到每一个成员，见类尾 CONTRACT 注释）：
  方法：rumble / trigger / trigger_rest / set_damp / set_rattle
  属性：writes、_trig_mode、_last_nz、_mute、_tf_last、_tr_last（on_out 会写）、
        _dedup_hits/_wq/_wfail/_throt/_sloww/_phase（_stats_watcher 读）
扳机力反馈在通用 XInput 上不存在 → mode 2（机枪/爆发）映射为**短促强转子
脉冲串**（满幅 ~200ms），set_damp 记状态不动作（避免和音频转子打架），
trigger_rest 取消脉冲并立即回落音频电平。

线程模型（与 K5 一致的约束：urb 线程绝不文件 I/O、绝不直接碰设备）：
  · rumble/trigger/... 只更新内存状态 + 投递 pend（微秒级，urb 线程安全）
  · 常驻写线程：Event 唤醒（起手零等待）→ XInputSetState → 探针 0.1s 落盘
  · 连接探测（XInputGetState 1s 一次）也在写线程里；手柄拔出 = 写调用静默
    失败计数，插回 = 自动重连并重放当前电平。

DLL 加载顺序（任务指定）：xinput1_4 → xinput1_3 → XInput.dll。
探针：与 k5_writer.write_probe 字段逐一对齐，写同一个 k5_probe.log
（面板图表 / frame_guard 心跳 / app.py 秒级自愈都读它，格式不能变）。
"""

import ctypes
import json
import os
import sys
import threading
import time as _t

if getattr(sys, "frozen", False):
    _BASE = os.path.dirname(sys.executable)
else:
    _BASE = os.path.dirname(os.path.abspath(__file__))

# 与 usbip_apex6.py 同一套界面通道路径（同目录）：mute.flag 存在即静音，
# cmd.txt 一次性命令（zero=归零 / buzz=强震）。路径一致 = 界面对两个后端通用。
MUTE_FLAG = os.path.join(_BASE, "mute.flag")
MUTE_MAX_AGE = 8 * 3600
CMD_FILE = os.path.join(_BASE, "cmd.txt")
PROBE = os.path.join(_BASE, "k5_probe.log")
PROBE_COMPACT_AT = 4 * 1024 * 1024   # 超过 4MB 时收口（tmp+os.replace 保尾部）
PROBE_KEEP_LINES = 300

# ---- XInput 绑定 -----------------------------------------------------------


class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [("wButtons", ctypes.c_ushort),
                ("bLeftTrigger", ctypes.c_ubyte),
                ("bRightTrigger", ctypes.c_ubyte),
                ("sThumbLX", ctypes.c_short),
                ("sThumbLY", ctypes.c_short),
                ("sThumbRX", ctypes.c_short),
                ("sThumbRY", ctypes.c_short)]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", ctypes.c_ulong), ("Gamepad", XINPUT_GAMEPAD)]


class XINPUT_VIBRATION(ctypes.Structure):
    # 左=低频大转子（对应 rumble 的 low），右=高频小转子（high）
    _fields_ = [("wLeftMotorSpeed", ctypes.c_ushort),
                ("wRightMotorSpeed", ctypes.c_ushort)]


_XI = None          # 加载成功的 DLL
_XI_NAME = None
for _name in ("xinput1_4", "xinput1_3", "XInput"):
    try:
        _XI = ctypes.WinDLL(_name)
        _XI_NAME = _name
        break
    except OSError:
        continue

if _XI is not None:
    try:
        _GET_STATE = _XI.XInputGetState
        _GET_STATE.argtypes = [ctypes.c_ulong, ctypes.POINTER(XINPUT_STATE)]
        _GET_STATE.restype = ctypes.c_ulong
        _SET_STATE = _XI.XInputSetState
        _SET_STATE.argtypes = [ctypes.c_ulong, ctypes.POINTER(XINPUT_VIBRATION)]
        _SET_STATE.restype = ctypes.c_ulong
    except AttributeError:      # DLL 在但缺导出（异常环境），视同不可用
        _GET_STATE = _SET_STATE = None
else:
    _GET_STATE = _SET_STATE = None

ERROR_DEVICE_NOT_CONNECTED = 1167


# ---- 身份识别（X-Haptic Bridge Toolkit 2.0）---------------------------------
# 我们自己的虚拟 APEX 6 Pro（37D7:2502）在 Windows 里同样是一个 XInput 槽位。
# 桥重启 / 手柄重连后槽位顺序会变（虚拟设备可能占到 slot 0），按固定索引写
# 就会把震动写进虚拟设备。所以按 VID/PID 认物理手柄，并且永远排除虚拟设备。
# VID/PID 来自 xinput1_4 的未公开导出 XInputGetCapabilitiesEx（序号 108）。
VIRTUAL_ID = (0x37D7, 0x2502)


class _XCAPS(ctypes.Structure):
    _fields_ = [("Type", ctypes.c_ubyte), ("SubType", ctypes.c_ubyte), ("Flags", ctypes.c_ushort),
                ("Gamepad", XINPUT_GAMEPAD), ("Vibration", XINPUT_VIBRATION)]


class _XCAPSEX(ctypes.Structure):
    _fields_ = [("Capabilities", _XCAPS), ("VendorId", ctypes.c_ushort), ("ProductId", ctypes.c_ushort),
                ("ProductVersion", ctypes.c_ushort), ("unk1", ctypes.c_ushort), ("unk2", ctypes.c_ulong)]


_CAPEX = None
if _XI is not None and _XI_NAME == "xinput1_4":
    try:
        _CAPEX = _XI[108]
        _CAPEX.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(_XCAPSEX)]
        _CAPEX.restype = ctypes.c_uint
    except (AttributeError, OSError):
        _CAPEX = None


def slot_identity(i):
    """(vid, pid) of a connected slot, or None when unknown."""
    if _CAPEX is None:
        return None
    c = _XCAPSEX()
    try:
        if _CAPEX(1, i, 0, ctypes.byref(c)) == 0 and c.VendorId:
            return (int(c.VendorId), int(c.ProductId))
    except Exception:
        pass
    return None


def parse_id(vid, pid):
    """cfg xinput_vid / xinput_pid ("045E" / 0x045E / 1118) -> (vid, pid) or None."""
    def one(v):
        if v in (None, "", 0):
            return None
        if isinstance(v, str):
            return int(v, 16)
        return int(v)
    try:
        a, b = one(vid), one(pid)
    except (TypeError, ValueError):
        return None
    return (a, b) if a and b is not None else None


def pick_slot(present, want, want_id=None):
    """Choose the physical output slot.

    present: {slot: (vid, pid) or None} for connected slots.
    want: configured xinput_index (0..3, -1 = auto). want_id: configured (vid, pid) or None.
    The virtual APEX 6 Pro is never chosen. Returns a slot or None."""
    cands = [s for s in sorted(present) if present[s] != VIRTUAL_ID]
    known = any(present[s] is not None for s in cands)
    if want_id and known:
        hits = [s for s in cands if present[s] == want_id]
        if hits:
            return want if want in hits else hits[0]
        return None                      # the chosen controller is offline
    if want is not None and want >= 0:
        if want in cands:
            return want
        if want in present or len(cands) == 1:
            # the configured index now holds the virtual device (or the only
            # physical pad moved): follow the physical pad
            return cands[0] if cands else None
        return None
    return cands[0] if cands else None


def _scale_255_to_65535(v):
    """0..255 → 0..65535（255×257=65535，整比无舍入误差）。"""
    v = 0 if v < 0 else (255 if v > 255 else int(v))
    return v * 257


class _CfgView(object):
    """cfg_get(key[, default]) → 带 .get 的 dict 视图。

    trig_force/trig_rattle 的渲染器只要求 c.get(k, d)（它们拿到的是
    `lambda: CFG`），所以这里给它们一个只读转发视图即可，无需复制字典。
    """

    def __init__(self, cfg_get):
        self._get = cfg_get

    def get(self, key, default=None):
        try:
            v = self._get(key)
        except Exception:
            v = None
        if v is None:
            return default
        return v


def _bridge_snap():
    """输入桥快照（物理手柄扳机按压量），扳机路由用。

    优先用构造注入的 getter；没注入就按模块名找 usbip_apex6（作为模块被
    import 时）或 __main__（脚本直接运行时）里的 xinput_bridge._INST._snap。
    找不到 → None（路由回落右侧，与 K5 同款兜底）。
    """
    for mname in ("usbip_apex6", "__main__"):
        m = sys.modules.get(mname)
        xb = getattr(m, "xinput_bridge", None) if m else None
        inst = getattr(xb, "_INST", None) if xb is not None else None
        if inst is not None:
            try:
                return inst._snap
            except Exception:
                return None
    return None


class XInputBackend(object):
    """K5 兼容的 XInput 输出后端。构造参数：

    cfg_get     : callable(key[, default]) → 活配置（usbip_apex6 的 CFG.get）。
                  None 时用内置默认（离线回归/独立测试用）。
    snap_getter : callable() → 输入桥快照 (btn, lt, rt, lx, ly, rx, ry) 或 None。
                  None 时自动探测（见 _bridge_snap）。
    """

    _RUMBLE_TTL = 1.0        # 与 K5 一致：零电平去重的兜底重发周期
    _TRIG_TTL = 3.0          # 与 K5 一致：扳机 state-change 去重窗口
    _PULSE_MS_MODE2 = 200    # mode 2（RecoilRattle）≈ 双转子满幅 200ms 脉冲
    _PULSE_MS_MODE1 = 120    # mode 1（Race/阻尼）≈ p1 力度 × 120ms 脉冲
    _PULSE_MS_OTHER = 100    # mode 3/4/5 ≈ 中等脉冲
    _inst = None             # 对齐 K5._inst（main() 统一改绑，这里兜底自记）

    def __init__(self, cfg_get=None, snap_getter=None):
        # ---- 兼容字段（外部与诊断读到的名字/语义与 K5 完全一致）----
        self.dev = None            # 与 K5.dev 同名占位（已废弃）
        self._proc = None          # 与 K5._proc 同名占位（本后端无子进程）
        self._last = None          # 上一次入队的电平（去重基准）
        self._last_sent_at = 0.0   # 去重时间戳（TTL/保活重发基准）
        self._last_nz = (0.0, 0, 0)     # 最近非零 rumble (ts, low, high)（安全归零/路由判据）
        self.writes = 0            # 累计设备写（探针 seq / stats kw）
        self.boosted_max = 0       # 历史峰值电平（K5 遗留诊断字段）
        self._pend = None          # 待写帧（写线程消费；帧格式与 k5 0x12 一致）
        self._pend_lock = threading.Lock()
        self._trig_q = []          # 与 K5 同名占位（XInput 无帧队列，恒空）
        self._last_trig = None     # 扳机 state-change 去重 key
        self._last_trig_at = 0.0
        self._trig_burst_ts = 0.0  # 最近 mode 2 爆发时刻（独立回落兜底）
        self._trig_mode = 1        # 事实来源：1=常态/阻尼 2=爆发 0=释放
        self._fail_streak = 0      # 连续写失败（>=50 重置去重状态并重扫槽位）
        self._last_send = 0.0      # 兼容保留（K5 同名，已不参与节拍）
        self._next_send_at = 0.0   # 兼容保留（同上）
        self._tokens = 1.0         # 兼容保留（K5 令牌桶字段；本后端不限流）
        self._tok_at = 0.0
        self._tok_cap = 1.6
        self._last_write_at = 0.0
        self._sent_level = (0, 0)  # 上一次入队电平（K5 同名语义）
        self._level_now = (0, 0)   # 当前马达电平（安全归零监控）
        self._last_rumble_ts = 0.0 # 流活性信号（2s 静默 → 安全归零）
        self._prev_lv = None       # 上升沿判据（死区分上升/下降沿用 K5）
        self._mute = False         # 静音状态（on_out getattr 读）
        self._flag_t = [0.0, 0.0]  # 静音/命令文件查询节拍
        self._tf_last = 0.0        # ⚠ on_out 会直接写这两个（外部写）
        self._tr_last = 0.0
        self._k5_min_iv = 0.08     # 兼容保留：XInput 不需要 12.5/s 限流（无 DPC），
                                   # 参数只存储不执行——写调用由去重决定
        # 分类累计计数（_stats_watcher 按 K5._inst 读）
        self._dedup_hits = 0
        self._wq = 0
        self._wfail = 0
        self._throt = 0            # 本后端不限流，恒 0（字段保留）
        self._sloww = 0            # SetState >5ms 计数（对齐 K5 慢写观测）
        self._phase = 0            # K5 同名占位（恒 0）
        # ---- 本后端私有 ----
        self._cfg_get = cfg_get if cfg_get is not None else (lambda k, d=None: d)
        self._cfg = _CfgView(self._cfg_get)
        self._snap_getter = snap_getter
        self._tf = None            # 渲染器在 _init_renderers 里创建（导入失败=None）
        self._tfg = None
        self._tr = None
        self._trg = None
        self._init_renderers()
        # 脉冲状态（扳机近似）：urb 线程写 → 写线程应用，_pend_lock 保护
        self._pulse_active = False
        self._pulse_until = 0.0
        self._pulse_lv = (0, 0)
        self._restore_pending = False   # 脉冲结束/取消后回放音频电平
        # 设备连接状态
        self._slot = None               # 实际使用的 XInput 槽位（探测确认后）
        self._connected = False
        self._probe_t = 0.0             # 上次连接探测时刻
        self._dev_level = (0, 0)        # 设备当前保持的电平（去重，电平保持型）
        # 探针统计（字段与 k5_writer.main() 的 st 一一对齐；dirty=本周期有输出
        # 活动 → 落一行探针，心跳语义与 k5_writer"处理过帧才落盘"一致）
        self._st = {"writes": 0, "ok": 0, "fail": 0, "max_ms": 0.0, "sum_ms": 0.0,
                    "last_cmd": 0, "level": [0, 0], "nz": 0, "max_level": [0, 0],
                    "peak_level": [0, 0], "nz_period": 0, "trig_log": [],
                    "trig_mode": 0, "trig_side": 0, "trig_level": 0, "trig_at": 0.0,
                    "last_hex": "", "last_flush": _t.time(), "dirty": False}
        self._st_lock = threading.Lock()
        self._wake = threading.Event()
        XInputBackend._inst = self
        threading.Thread(target=self._writer, daemon=True, name="xinput-writer").start()
        print("[xinput] 输出后端 = XInputSetState 直驱（DLL=%s, 槽位=%s）" % (
            _XI_NAME or "不可用", self._slot_cfg()), flush=True)

    # ---- 配置 ----

    def _slot_cfg(self):
        """config 键 xinput_index（默认 0）：0..3 固定槽位；-1 = 自动扫描第一个
        在线槽位。热加载生效（每次探测都读）。"""
        try:
            v = int(self._cfg_get("xinput_index", 0))
        except Exception:
            v = 0
        return v

    def _motor_gains(self):
        """(left, right) multipliers from xi_left_gain / xi_right_gain (0..200 %)."""
        out = []
        for key in ("xi_left_gain", "xi_right_gain"):
            try:
                v = float(self._cfg_get(key, 100))
            except Exception:
                v = 100.0
            out.append(max(0.0, min(2.0, v / 100.0)))
        return out[0], out[1]

    def _init_renderers(self):
        """扳机渲染器与 K5 完全同款（tf/tr 开关关闭时它们不参与，构造失败无害）。"""
        try:
            import trig_force
            self._tf = trig_force.ForceRenderer(lambda: self._cfg)
            self._tfg = trig_force.WriteGate(lambda: self._cfg)
        except Exception:
            self._tf = self._tfg = None
        try:
            import trig_rattle
            self._tr = trig_rattle.Rattle(lambda: self._cfg)
            self._trg = trig_rattle.Gate(lambda: self._cfg)
        except Exception:
            self._tr = self._trg = None

    # ---- 设备写（只在写线程调用）----

    def _send_levels(self, low, high):
        """XInputSetState 一次双转子电平。0..255 → 0..65535；电平保持型：
        与设备当前电平相同就跳过实际调用（但记 dirty——输出路径活着，
        心跳不能停，否则稳态音频段会被误判成停帧）。任何失败都静默计数
        （手柄拔出不掉线不崩）。"""
        with self._st_lock:
            self._st["dirty"] = True
        if _SET_STATE is None:
            with self._st_lock:
                self._st["writes"] += 1
                self._st["fail"] += 1
                self._st["last_cmd"] = 0x12
                self._st["last_hex"] = "035aa51204%02x%02x" % (low & 0xFF, high & 0xFF)
                self._st["level"] = [low, high]
            self.writes += 1
            self._wfail += 1
            self._fail_streak += 1
            return
        if (low, high) == self._dev_level:
            return                     # 电平保持：设备已在该电平，免写（不计数）
        slot = self._slot
        if slot is None:               # 探测前：退回配置槽位，但绝不写进我们自己的虚拟设备
            slot = max(0, self._slot_cfg())
            if slot_identity(slot) == VIRTUAL_ID:
                slot = 4               # 非法索引 → 写失败计数，等探测锁定物理手柄
        # Per-motor intensity (X-Haptic Bridge Toolkit 2.0): xi_left_gain /
        # xi_right_gain in percent, 100 = unchanged. Applied only at the device
        # write so dedup/keep-alive/probe semantics stay byte-identical.
        gl, gr = self._motor_gains()
        vib = XINPUT_VIBRATION(_scale_255_to_65535(low * gl), _scale_255_to_65535(high * gr))
        t0 = _t.perf_counter()
        try:
            r = _SET_STATE(slot, ctypes.byref(vib))
        except Exception:
            r = 0xFFFFFFFF
        ms = (_t.perf_counter() - t0) * 1000.0
        self.writes += 1
        with self._st_lock:
            st = self._st
            st["writes"] += 1
            st["sum_ms"] += ms
            st["max_ms"] = max(st["max_ms"], ms)
            st["last_cmd"] = 0x12
            st["last_hex"] = "035aa51204%02x%02x" % (low & 0xFF, high & 0xFF)
            st["level"] = [low, high]
            if low or high:
                st["nz"] += 1
                st["nz_period"] += 1
                st["max_level"] = [max(st["max_level"][0], low),
                                   max(st["max_level"][1], high)]
                st["peak_level"] = [max(st["peak_level"][0], low),
                                    max(st["peak_level"][1], high)]
        self._last_write_at = _t.time()
        if r == 0:
            self._dev_level = (low, high)
            self._sent_level = (low, high)
            self._wq += 1
            self._fail_streak = 0
            with self._st_lock:
                self._st["ok"] += 1
        else:
            self._wfail += 1
            self._fail_streak += 1
            with self._st_lock:
                self._st["fail"] += 1
        if ms > 5.0:
            self._sloww += 1
        if self._fail_streak >= 50:
            # 手柄长期不在：重置去重状态并强制重扫（重连即恢复，K5 同款哲学）
            print("[xinput] 连续写失败，重置链路状态并重扫槽位", flush=True)
            self._reset_state()
            self._probe_t = 0.0

    def _reset_state(self):
        """去重状态归零（对齐 K5._spawn_writer 的状态重置段）：连接换代后
        旧基准必须作废，否则同电平被一直去重掉 = 重连后永久不震。"""
        self._last = None
        self._last_sent_at = 0.0
        self._last_trig = None
        self._last_trig_at = 0.0
        self._trig_burst_ts = 0.0
        self._last_nz = (0.0, 0, 0)
        self._trig_mode = 1
        self._level_now = (0, 0)
        self._sent_level = (0, 0)
        self._prev_lv = None
        self._last_rumble_ts = _t.time()
        self._last_send = 0.0
        self._next_send_at = 0.0
        self._dev_level = (0, 0)
        self._pulse_active = False
        self._pulse_until = 0.0
        self._restore_pending = False
        with self._pend_lock:
            self._pend = None
            self._trig_q[:] = []
        _tf = getattr(self, "_tfg", None)
        if _tf is not None:
            _tf.reset()
        _trg = getattr(self, "_trg", None)
        if _trg is not None:
            _trg.reset()
        _tr = getattr(self, "_tr", None)
        if _tr is not None:
            _tr.reset()

    # ---- 连接探测（写线程 1s 一次；XInputGetState 可能阻塞也只卡自己线程）----

    def _probe_connection(self):
        if _GET_STATE is None:
            return
        want = self._slot_cfg()
        st = XINPUT_STATE()
        present = {}
        for i in range(4):
            if _GET_STATE(i, ctypes.byref(st)) == 0:
                present[i] = slot_identity(i)
        want_id = parse_id(self._cfg_get("xinput_vid", None), self._cfg_get("xinput_pid", None))
        found = pick_slot(present, want, want_id)
        if found is not None and not self._connected:
            self._connected = True
            self._slot = found
            self._reset_state()     # 重连换代：去重基准作废（K5._spawn_writer 同款，
                                    # 不重放旧电平——下一个 rumble 帧 120ms 内必然重发）
            print("[xinput] 手柄上线 slot=%d" % found, flush=True)
        elif found is not None and self._connected and found != self._slot:
            self._slot = found      # 槽位漂移（拔插换序），跟随
            self._dev_level = (0, 0)
            print("[xinput] 槽位漂移 -> slot=%d" % found, flush=True)
        elif found is None and self._connected:
            self._connected = False
            self._slot = None
            self._dev_level = (0, 0)
            print("[xinput] 手柄离线（写调用静默降级）", flush=True)

    # ---- 界面通道（静音/命令文件；只在写线程轮询，文件 I/O 不在 urb 线程）----

    def _take_cmd(self):
        try:
            if not os.path.exists(CMD_FILE):
                return ""
            with open(CMD_FILE, "r", encoding="utf-8", errors="replace") as f:
                s = f.read().strip()
            os.remove(CMD_FILE)
            return s
        except Exception:
            return ""

    def _poll_flags(self):
        now = _t.time()
        ft = self._flag_t
        if now - ft[0] >= 1.0:
            ft[0] = now
            self._mute = os.path.exists(MUTE_FLAG)
            if self._mute:
                try:
                    _age = now - os.path.getmtime(MUTE_FLAG)
                    if _age > MUTE_MAX_AGE:
                        os.remove(MUTE_FLAG)
                        self._mute = False
                        print("[xinput] 残留静音标记已 %.1fh，自动清除" % (_age / 3600.0),
                              flush=True)
                except OSError:
                    pass
        if self._mute:
            if self._level_now != (0, 0):
                self._level_now = (0, 0)
                self._last = None
                self._last_sent_at = 0.0
                with self._pend_lock:
                    self._pend = [0x03, 0x5A, 0xA5, 0x12, 0x04, 0, 0]
            if self._trig_mode == 2:
                self.trigger_rest()
        if now - ft[1] >= 0.5:
            ft[1] = now
            cmd = self._take_cmd()
            if cmd == "zero":
                self._level_now = (0, 0)
                self._last = None
                self._last_sent_at = 0.0
                with self._pend_lock:
                    self._pend = [0x03, 0x5A, 0xA5, 0x12, 0x04, 0, 0]
            elif cmd == "buzz":
                self._level_now = (255, 255)
                self._last = (255, 255)
                self._last_rumble_ts = now
                with self._pend_lock:
                    self._pend = [0x03, 0x5A, 0xA5, 0x12, 0x04, 255, 255]

    # ---- 脉冲（扳机力反馈的转子近似）----

    def _start_pulse(self, sides, amp, dur):
        """短暂强转子脉冲：urb 线程只改状态（加锁 + 唤醒），写线程应用。
        sides=1 左 / 2 右 / 双侧 → 脉冲按侧分配到左右转子（保留空间线索）。"""
        if amp <= 0 or dur <= 0:
            return
        lv = (amp if 1 in sides else 0, amp if 2 in sides else 0)
        if lv == (0, 0):
            lv = (amp, amp)
        with self._pend_lock:
            self._pulse_lv = lv
            self._pulse_until = _t.time() + dur
            self._pulse_active = True
        self._wake.set()

    def _cancel_pulse(self):
        """取消脉冲并标记回放音频电平（写线程在下一拍执行）。"""
        with self._pend_lock:
            self._pulse_active = False
            self._pulse_until = 0.0
            self._restore_pending = True
        self._wake.set()

    # ---- K5 兼容接口（urb 线程可调用：零文件 I/O、零设备 I/O）----

    def rumble(self, low, high):
        """与 K5.rumble 逐段对齐：短零保持 → 转子抬升（回滚模式）→ 死区去重
        （上升/下降沿 + 大跳放行 + 保活重发 + TTL 兜底）→ 投递 pend。
        差异仅两处：不做令牌桶限流（XInputSetState 无 DPC 代价）；写线程用
        Event 即刻唤醒（无 10ms 轮询延迟）。"""
        low, high = low & 0xFF, high & 0xFF
        now = _t.time()
        if low == 0 and high == 0:
            # 短保持：节拍间隙不归零，转子不停转（K5 同款）
            if self._last_nz[0] > 0 and now - self._last_nz[0] < \
                    float(self._cfg.get("hold_ms", 140)) / 1000.0:
                low, high = self._last_nz[1], self._last_nz[2]
        else:
            self._last_nz = (now, low, high)
        # 转子抬升：D1 合并模式（k5_rotor_gain=1）下映射链已输出终值，不再放大
        if not self._cfg.get("k5_rotor_gain"):
            if low:
                low = min(255, int(low * float(self._cfg.get("boost_x", 2.0))
                                   + float(self._cfg.get("boost_add", 55))))
            if high:
                high = min(255, int(high * float(self._cfg.get("boost_x", 2.0))
                                    + float(self._cfg.get("boost_add", 55))))
        self.boosted_max = max(self.boosted_max, low, high)
        self._last_rumble_ts = now
        # 死区去重（与 K5 同款判据：上升沿看包络涨没涨，下降沿给转子惯性留死区）
        base = self._last if self._last else (0, 0)
        dl = low - base[0]
        dr = high - base[1]
        step = max(abs(dl), abs(dr))
        prev = getattr(self, "_prev_lv", None) or base
        rising = (low > prev[0]) or (high > prev[1])
        self._prev_lv = (low, high)
        dead = float(self._cfg.get("k5_dead_attack" if rising else "k5_dead_release",
                                   6 if rising else 16))
        burst_thr = (float(self._cfg.get("k5_jump_bypass_merged", 40))
                     if self._cfg.get("k5_rotor_gain")
                     else float(self._cfg.get("k5_jump_bypass", 70)))
        if step >= burst_thr:
            dead = 0.0
        if step < dead:
            idle = now - self._last_sent_at
            keep = (float(self._cfg.get("k5_refresh_ms", 120)) / 1000.0
                    if (low or high) else self._RUMBLE_TTL)
            if idle < keep:
                self._dedup_hits += 1
                return
        self._last = (low, high)
        self._last_sent_at = now
        self._level_now = (low, high)
        with self._pend_lock:
            self._pend = [0x03, 0x5A, 0xA5, 0x12, 0x04, low, high]
        self._wake.set()

    def _route_sides(self, side=1):
        """扳机写入侧选择（与 K5._route_sides 同款）：trig_route=1 读输入桥
        快照里物理手柄的扳机按压量路由；桥不可用回落右侧 2；trig_route=0 走
        rt_mode（mirror 双侧 / 指定单侧）。"""
        if self._cfg.get("trig_route"):
            thr = max(1, int(self._cfg.get("trig_route_thr", 45) or 45))
            snap = None
            try:
                snap = self._snap_getter() if self._snap_getter else _bridge_snap()
            except Exception:
                snap = None
            if snap is not None and len(snap) >= 3:
                sides = []
                if snap[1] >= thr:      # bLeftTrigger
                    sides.append(1)
                if snap[2] >= thr:      # bRightTrigger
                    sides.append(2)
                if sides:
                    return sides
            return [2]
        if self._cfg.get("rt_mode") == "mirror":
            return [1, 2]
        return [side]

    def _probe_trig(self, mode, side, p1, p2, p3):
        """0x51 等效事件的探针记录（trig_log 格式与 k5_writer 逐字对齐）。"""
        with self._st_lock:
            st = self._st
            st["dirty"] = True
            st["trig_log"].append("%s m%s/s%s f%s p%s,%s" % (
                _t.strftime("%H:%M:%S"), mode, side, p1, p2, p3))
            st["trig_mode"] = mode
            st["trig_side"] = side
            st["trig_level"] = p2 if mode == 2 else 0
            st["trig_at"] = _t.time()
            if len(st["trig_log"]) > 64:
                del st["trig_log"][:-32]

    def trigger(self, side, mode, start=0, p1=1, p2=1, p3=1, match=0):
        """0x51 SetForceTrigger 等效：state-change 去重（3s TTL）→ 记 _trig_mode
        → mode 2 双转子满幅 ~200ms 脉冲（ routed 侧），mode 1 → p1 力度脉冲。"""
        key = (side, mode, start, p1, p2, p3, match)
        now = _t.time()
        if key == self._last_trig and (now - self._last_trig_at) < self._TRIG_TTL:
            return
        self._last_trig = key
        self._last_trig_at = now
        self._trig_mode = mode
        self._trig_burst_ts = now if mode == 2 else 0.0
        sides = self._route_sides(side)
        self._probe_trig(mode, side, max(1, p1), max(1, p2), max(1, p3))
        if mode == 2:
            self._start_pulse(sides, 255, self._PULSE_MS_MODE2 / 1000.0)
        elif mode == 1:
            amp = max(1, min(255, int(p1)))
            self._start_pulse(sides, amp, self._PULSE_MS_MODE1 / 1000.0)
        elif mode == 0:
            self._cancel_pulse()     # 释放：停脉冲，回落音频电平
        else:
            self._start_pulse(sides, 180, self._PULSE_MS_OTHER / 1000.0)
        # 与 K5 一致：不重置 rumble 去重（转子去重与扳机事件互不干扰）

    def trigger_rest(self):
        """回落常态：取消扳机脉冲 + 立即回放音频电平（K5 语义=扳机回 mode 1
        常态轻阻力；XInput 上常态阻力不存在，转子交给音频层）。"""
        self._cancel_pulse()
        self._trig_mode = 1
        self._trig_burst_ts = 0.0
        self._last_trig = None
        self._last_trig_at = 0.0
        with self._st_lock:
            self._st["trig_mode"] = 1
            self._st["trig_level"] = 0

    def set_damp(self, force, now=None):
        """力包络（tf 层）→ 阻尼力度。XInput 扳机没有阻尼通道，且 tf 路径
        与音频转子同时活跃——在这里脉冲会糊掉握把音频，所以只记录状态
        （_trig_mode / 探针），转子不动。tf_enable 默认关闭，仅实验路径。"""
        force = int(max(0, min(255, force)))
        sides = self._route_sides()
        self._trig_mode = 1 if force > 0 else 0
        self._trig_burst_ts = 0.0        # 力包络模式下不保留爆发状态
        self._last_trig = None
        with self._st_lock:
            self._st["trig_mode"] = 1 if force > 0 else 0
            self._st["trig_side"] = sides[-1] if sides else 2
            self._st["trig_level"] = 0

    def set_rattle(self, p2, p3):
        """机枪抖动（tr 层，mode 2 的头/身状态机）→ p2 强度直接映射为 routed
        侧转子的短脉冲（120ms，与 tr_body_hold 同量级）：通用手柄上扳机抖动
        的近似 = 短促强弱交替的转子脉冲串。"""
        p2 = int(max(1, min(255, p2)))
        p3 = int(max(1, min(255, p3)))
        sides = self._route_sides()
        self._trig_mode = 2
        self._trig_burst_ts = 0.0        # 回落由 _tr_tick / _writer 兜底管
        self._last_trig = None
        self._probe_trig(2, sides[-1] if sides else 2, 1, p2, p3)
        self._start_pulse(sides, p2, self._PULSE_MS_MODE1 / 1000.0)

    # ---- 引擎停帧兜底（与 K5._tr_tick/_tf_tick 同款）----

    def _tr_tick(self):
        tr = getattr(self, "_tr", None)
        if tr is None or not self._cfg.get("tr_enable"):
            return
        now = _t.time()
        idle = now - getattr(self, "_tr_last", 0.0)
        if idle > float(self._cfg.get("tr_release_ms", 120)) / 1000.0 + 0.35:
            if self._trig_mode == 2:
                self.trigger_rest()
            tr.reset()

    def _tf_tick(self):
        tf = getattr(self, "_tf", None)
        gate = getattr(self, "_tfg", None)
        if tf is None or gate is None or not self._cfg.get("tf_enable"):
            return
        now = _t.time()
        if now - getattr(self, "_tf_last", 0.0) < 0.30:
            return
        f = tf.step(now, 0)              # 当作静默：走 release 衰减
        q = tf.quantize(f)
        if gate.allow(now, q):
            self.set_damp(q, now)

    # ---- 写线程 ----

    def _writer(self):
        """常驻写线程：唯一做设备 I/O 与文件 I/O 的地方。
        Event 唤醒保证起手零等待；空闲时 20ms 节拍兜底（flag/探测/安全归零）。"""
        while True:
            self._wake.wait(0.02)
            self._wake.clear()
            self._poll_flags()
            now = _t.time()
            # 安全归零：2s 无新 rumble 且马达非零 → 归零（电平保持型，K5 同款）
            if self._level_now != (0, 0) and now - self._last_rumble_ts > 2.0:
                self._level_now = (0, 0)
                self._last = None
                self._last_sent_at = 0.0
                with self._pend_lock:
                    self._pend = [0x03, 0x5A, 0xA5, 0x12, 0x04, 0, 0]
            # mode 2 独立回落兜底（K5._writer 同款判据）
            if self._trig_mode == 2 and self._trig_burst_ts > 0:
                _now = _t.time()
                _keep = float(self._cfg.get("trig_burst_ms", 180)) / 1000.0 + 0.5
                _rotor_idle = (_now - self._last_nz[0]) if self._last_nz[0] else 0.0
                if (_now - self._trig_burst_ts > _keep
                        or _now - self._last_rumble_ts > 2.0
                        or _rotor_idle > 1.5):
                    self.trigger_rest()   # 兜底回落（取消脉冲 + 回 mode 1）
            # 扳机脉冲：活跃期取 max(音频电平, 脉冲电平)——静音时脉冲可感，
            # 音频响时音频自然主导（不糊掉握把内容），到期回放音频电平
            if self._pulse_active:
                if _t.time() < self._pulse_until:
                    self._send_levels(max(self._level_now[0], self._pulse_lv[0]),
                                      max(self._level_now[1], self._pulse_lv[1]))
                else:
                    with self._pend_lock:
                        self._pulse_active = False
                    self._send_levels(self._level_now[0], self._level_now[1])
            elif self._restore_pending:
                with self._pend_lock:
                    self._restore_pending = False
                self._send_levels(self._level_now[0], self._level_now[1])
            self._tf_tick()
            self._tr_tick()
            # 连接探测：1s 一次（写线程内，阻塞也不影响 urb 线程）
            if now - self._probe_t >= 1.0:
                self._probe_t = now
                self._probe_connection()
            # 消费 pend（rumble/静音/命令投递）
            with self._pend_lock:
                pend = self._pend
                self._pend = None
            if pend is not None and len(pend) > 6 and pend[3] == 0x12:
                self._send_levels(pend[5], pend[6])
            # 探针落盘：0.1s 节拍、有新写才算心跳（帧停 → k5_probe.log 停更 →
            # frame_guard/app.py 的秒级自愈判据保持成立，与 k5_writer 语义一致）
            self._maybe_flush_probe()

    def _maybe_flush_probe(self):
        now = _t.time()
        with self._st_lock:
            st = self._st
            if now - st["last_flush"] < 0.1:
                return
            if not st.get("dirty"):
                # 本周期没有任何输出活动：不写行（心跳停更语义 = 输出确实停了，
                # frame_guard/app.py 的秒级自愈判据保持成立）
                return
            # mode 2 扳机电平的 0.3s 自然回落（k5_writer 同款）
            if st["trig_level"] and now - st["trig_at"] > 0.3:
                st["trig_level"] = 0
            rec = {
                "ts": _t.strftime("%H:%M:%S"), "writes": st["writes"],
                "ok": st["ok"], "fail": st["fail"],
                "last_cmd": "0x%02X" % st["last_cmd"], "level": st["level"],
                "peak": st["peak_level"],
                "trig_mode": st["trig_mode"], "trig_side": st["trig_side"],
                "trig_level": st["trig_level"],
                "nz_period": st["nz_period"], "nz": st["nz"],
                "max_level": st["max_level"], "last_hex": st["last_hex"],
                "trig_period": len(st["trig_log"]), "trig_log": st["trig_log"][:8],
                "max_ms": round(st["max_ms"], 1),
                "avg_ms": round(st["sum_ms"] / max(1, st["writes"]), 2),
            }
            st["last_flush"] = now
            st["peak_level"] = [0, 0]
            st["nz_period"] = 0
            st["trig_log"] = []
            st["dirty"] = False
        try:
            with open(PROBE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            # 收口：追加日志超过 4MB 时 tmp+os.replace 保尾部重写（上限不再增长）
            if os.path.getsize(PROBE) > PROBE_COMPACT_AT:
                self._compact_probe()
        except Exception:
            pass

    def _compact_probe(self):
        """探针收口：读尾部 KEEP_LINES 行 → 写 tmp → os.replace 原子换回。
        （任务约束：配置/日志类全量重写一律 tmp + os.replace，绝不原地截断。）"""
        try:
            with open(PROBE, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            tail = lines[-PROBE_KEEP_LINES:]
            tmp = PROBE + ".compact"
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(tail)
            os.replace(tmp, PROBE)
        except Exception:
            try:
                if os.path.exists(PROBE + ".compact"):
                    os.remove(PROBE + ".compact")
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 接口契约备忘（与 usbip_apex6.py 对 K5 的全部读写点逐一对应，改这里先对表）：
#   on_out ep1 xusb:            self.k5.rumble(lo, hi)
#   on_out 0x57 统计:           self.k5.writes
#   on_out 静音闸:              getattr(self.k5, "_mute", False)
#   on_out 扳机状态机:          self.k5._trig_mode（读）
#   on_out 转子静默判据:        self.k5._last_nz[0]（读）
#   on_out tf 层:               self.k5._tf_last = now（写！）+ set_damp(_q, now)
#   on_out tr 层:               self.k5._tr_last = now（写！）+ set_rattle/trigger_rest
#   on_out 旧爆发:              self.k5.trigger(1, 2, 0, 1, intens, p3v) + trigger_rest()
#   _stats_watcher:             K5._inst（main() 统一改绑）→
#                               getattr(k, key, 0) for _dedup_hits/_wq/_wfail/_throt/_sloww/_phase
#   main():                     构造（无参也可用）
# ---------------------------------------------------------------------------
