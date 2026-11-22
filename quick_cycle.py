#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""设备快速重连（独立脚本，供 keepalive / 人工排障调用）

为什么是独立进程：`frame_guard_core.Guard.quick_cycle()` 判定停帧后会用
`python -I quick_cycle.py` 拉起它。用子进程而不是 in-process，是因为这条路
要跑 pnputil / usbip 这类会阻塞、可能弹控制台的命令，卡死时不能连带把守护
线程一起拖住——超时杀掉即可。

做三件事（顺序不能换）：
  1. usbip detach -p 1                       摘掉现有虚拟设备
  2. pnputil /remove-device USB\\VID_37D7&PID_2502
                                             删掉设备节点（只 detach 不删节点，
                                             重新 attach 会复用坏句柄）
  3. usbip -t 3241 attach -r 127.0.0.1 -b 1-1
                                             挂回服务端；stdout 含 "attached" 即成功

退出码：0 = 已挂上；1 = 命令跑了但没挂上；2 = 配置缺失（app.ini 里没有 usbip）
`--dry-run` 只打印将要执行的命令，不做任何设备操作（改配置后先这样验一遍）。

注意：pnputil 删设备节点需要管理员权限。以普通权限运行时本脚本会照常跑完，
但 attach 大概率失败——调用方（keepalive）会据此升级到 reload_chain，属预期。
"""
import configparser
import os
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DETACH_ARGS = ["detach", "-p", "1"]
NODE = r"USB\VID_37D7&PID_2502"
ATTACH_ARGS = ["-t", "3241", "attach", "-r", "127.0.0.1", "-b", "1-1"]
SETTLE_S = 1.0


def out(s):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(s, flush=True)


def load_usbip():
    """只读 app.ini 的 usbip 项；读不到就返回空串（由调用方报错退出）"""
    ini = configparser.ConfigParser()
    try:
        ini.read(os.path.join(BASE, "app.ini"), encoding="utf-8")
        if ini.has_section("paths"):
            return (ini.get("paths", "usbip", fallback="") or "").strip()
    except Exception as e:
        out("[warn] app.ini 解析失败: %r" % (e,))
    return ""


def run(args, timeout):
    """统一抑制 console 子进程弹窗；windowed 宿主下不留黑框"""
    return subprocess.run(args, capture_output=True, timeout=timeout,
                          creationflags=NO_WINDOW,
                          encoding="utf-8", errors="replace")




def read_park_cfg():
    cfg = {}
    try:
        import json as _json
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "八爪鱼k5", "motor_config.json")
        cfg = _json.load(open(p, encoding="utf-8"))
    except Exception:
        pass
    return bool(cfg.get("in_park", 1)), int(cfg.get("in_park_rate", 600) or 600)


def slot_is_virtual(rate, lt_seen, parked, park_rate):
    """双信号虚拟槽位判据（§27）。
    osc：LT 保活方波 0↔kick_lt 振荡（桥在跑且无人操作时必然出现——我们
         自己的注入签名，物理槽位只有用户真在快速扣扳机才会像，可忽略）。
    rate：停驻模式下 |rate − park_rate| ≤ 50% park_rate；未停驻回退旧 ≥2000/s。
    """
    osc = (0 in lt_seen) and any(v > 0 for v in lt_seen)
    if parked:
        return osc or abs(rate - park_rate) <= 0.5 * park_rate
    return osc or rate >= 2000.0


def main(argv):
    dry = "--dry-run" in argv[1:]
    usbip = load_usbip()
    if not usbip:
        out("[!!] app.ini 缺少 usbip 路径（参考 app.ini.example 填写）")
        return 2
    if not os.path.exists(usbip):
        out("[!!] usbip 不存在：%s" % usbip)
        return 2

    steps = [(usbip, DETACH_ARGS, 30),
             ("pnputil", ["/remove-device", NODE], 30),
             (usbip, ATTACH_ARGS, 60)]
    if dry:
        for exe, args, to in steps:
            out("[dry-run] %s %s (timeout=%ss)" % (exe, " ".join(args), to))
        out("[dry-run] 中间 sleep %.1fs；未触碰任何设备" % SETTLE_S)
        return 0

    r = run([usbip] + DETACH_ARGS, 30)
    out("detach: " + ((r.stdout or "") + (r.stderr or "")).strip()[:100])

    try:
        r = run(["pnputil", "/remove-device", NODE], 30)
        out("remove: " + " ".join(((r.stdout or "") + (r.stderr or "")).split())[:120])
    except Exception as e:
        # 没有管理员权限时这里常抛；继续 attach 仍有概率成功，不当作致命错误
        out("remove 跳过: %r" % (e,))
    time.sleep(SETTLE_S)

    r = run([usbip] + ATTACH_ARGS, 60)
    txt = ((r.stdout or "") + (r.stderr or "")).strip()
    out("attach: " + txt[:100])
    ok = "attached" in txt.lower()

    # ---- 指纹自愈验证（2026-11-22，交接文档 §21.3；§27 换双信号判据）----
    # 重挂后 XUSB 槽位映射可能丢失：引擎「有人在」判据走 XInput 层，
    # 槽位没回来 → 引擎永不点火且不自愈（实测：内容恒全零）。
    # §27 起 IN 停驻限速到 ~600/s，旧速率指纹（≥2000/s）失效——虚拟槽位改为
    # 双信号判据（slot_is_virtual）：LT 保活方波振荡（强身份，任何模式都在）
    # 或速率落在停驻速率带内。引擎没在跑时跳过验证（attach 本来就成功、
    # 槽位等引擎起来再出现）。3 次重挂仍未回归 → 退出码 1，守护升级 reload_chain。
    # 退出码契约不变。
    def engine_running():
        try:
            r2 = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq xHaptics Engine.exe", "/NH"],
                capture_output=True, text=True, timeout=30,
                creationflags=NO_WINDOW)
            return "xhaptics" in (r2.stdout or "").lower()
        except Exception:
            return False

    def probe_slots(sample_s=1.2):
        """返回 (最大速率, {槽位: LT 值集合})；无 XInput 返回 (-1.0, {})。"""
        import ctypes as C
        from ctypes import wintypes as W
        try:
            xi = C.WinDLL("xinput1_4.dll")
        except OSError:
            return -1.0, {}

        class St(C.Structure):
            _fields_ = [("dwPacketNumber", W.DWORD), ("pad", C.c_ubyte * 16)]

        class Gp(C.Structure):
            _fields_ = [("wButtons", W.WORD), ("bLT", C.c_ubyte), ("bRT", C.c_ubyte),
                        ("lx", C.c_short), ("ly", C.c_short),
                        ("rx", C.c_short), ("ry", C.c_short)]

        class Full(C.Structure):
            _fields_ = [("dwPacketNumber", W.DWORD), ("g", Gp)]

        first = {}
        lts = {}
        getf = xi.XInputGetState
        for i in range(4):
            s = Full()
            if getf(i, C.byref(s)) == 0:
                first[i] = s.dwPacketNumber
        # 采样窗口内周期抽 LT 值（保活方波 0↔40，周期 800ms；1.2s 至少见到两个相位）
        t0 = time.time()
        deadline = t0 + sample_s
        while time.time() < deadline:
            for i in first:
                s = Full()
                if getf(i, C.byref(s)) == 0:
                    lts.setdefault(i, set()).add(s.g.bLT & 0xFF)
            time.sleep(0.05)
        best = 0.0
        for i, p0 in first.items():
            s = Full()
            if getf(i, C.byref(s)) == 0:
                best = max(best, (s.dwPacketNumber - p0) / max(0.1, time.time() - t0))
        return best, lts

    if ok and engine_running():
        parked, park_rate = read_park_cfg()
        rate, lts = probe_slots()
        all_lt = set()
        for v in lts.values():
            all_lt |= v
        if rate < 0:
            out("槽位验证: 无 XInput，跳过")
        else:
            for attempt in range(1, 4):
                if slot_is_virtual(rate, all_lt, parked, park_rate):
                    sig = ("LT方波" if (0 in all_lt and any(v > 0 for v in all_lt))
                           else "速率带")
                    out("槽位验证: 虚拟设备在线 (包速 %.0f/s，指纹=%s)" % (rate, sig))
                    break
                out("槽位验证: 未回归 (最大包速 %.0f/s，parked=%s 目标=%d)，重挂 %d/3"
                    % (rate, parked, park_rate, attempt))
                r = run([usbip] + DETACH_ARGS, 30)
                try:
                    run(["pnputil", "/remove-device", NODE], 30)
                except Exception as e:
                    out("remove 跳过: %r" % (e,))
                time.sleep(SETTLE_S)
                r = run([usbip] + ATTACH_ARGS, 60)
                txt = ((r.stdout or "") + (r.stderr or "")).strip()
                ok = "attached" in txt.lower()
                out("attach: " + txt[:100])
                rate, lts = probe_slots()
                all_lt = set()
                for v in lts.values():
                    all_lt |= v
            else:
                if ok and rate >= 0 and not slot_is_virtual(rate, all_lt, parked, park_rate):
                    out("结果: 3 次重挂槽位仍未回归 → 判定失败（守护升级 reload）")
                    return 1
    out("结果: " + ("已挂上" if ok else "未挂上"))
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception as e:
        out("[!!] 异常: %r" % (e,))
        sys.exit(1)
