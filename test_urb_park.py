#!/usr/bin/env python3
"""urb 停驻限速（§27）离线回归——零硬件 / 零 TCP / 零真实 urb。

覆盖：
  1. _park_put 容量上限（超出拒绝 → 调用方降级即时应答的安全阀）
  2. _park_releaser 节拍放行（FIFO、按 in_park_rate 节拍、stop 即停）
  3. find_physical 的虚拟槽位身份判据（服务端应答计数匹配 = 自己的回声，
     绝不认成物理）——这是 §27 停驻限速后唯一的物理/虚拟区分手段，
     且必须修掉"物理速率高于虚拟时旧速率判据选错槽位"的回归
  4. quick_cycle.slot_is_virtual 双信号判据（LT 方波 / 停驻速率带）

直接运行：python -I test_urb_park.py
"""
import os
import sys
import threading
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import usbip_apex6 as ua
import xinput_bridge as xb


def main():
    results = []

    def check(label, cond, detail=""):
        results.append((label, bool(cond)))
        print("%s %-56s %s" % ("[PASS]" if cond else "[FAIL]", label, detail))

    # --- 1. _park_put 容量上限 ---
    s = ua.UsbIpServer(dev=None, port=0)
    park = ua._ParkQ()
    ua.CFG["in_park_maxq"] = 8
    full = all(s._park_put(park, i, 32) for i in range(8))
    check("停驻队列可容纳 maxq 个 urb", full and len(park.q) == 8, "%d 个" % len(park.q))
    check("超出 maxq 拒绝入队（即时应答降级）", s._park_put(park, 99, 32) is False)
    ua.CFG["in_park_maxq"] = 32

    # --- 2. _park_releaser 节拍放行 ---
    ua.CFG["in_park_rate"] = 1000          # 1ms 节拍，测试提速
    sent = []

    class FakeConn:
        def sendall(self, b):
            sent.append(b)

    calls = []

    class FakeDev:
        def bulk_in(self, ep, tlen):
            calls.append((ep, tlen))
            return 0, b"\x00\x14" + bytes(18)

    s.dev = FakeDev()
    park2 = ua._ParkQ()
    for i in range(10):
        s._park_put(park2, 100 + i, 20)
    th = threading.Thread(target=s._park_releaser, args=(FakeConn(), park2), daemon=True)
    th.start()
    deadline = time.time() + 2.0
    while len(sent) < 10 and time.time() < deadline:
        time.sleep(0.02)
    park2.stop.set()
    th.join(1.0)
    check("停驻 urb 按 FIFO 全部放行", len(sent) == 10, "%d/10" % len(sent))
    seqs = [int.from_bytes(b[4:8], "big") for b in sent]
    check("放行顺序 FIFO（seqnum 递增）", seqs == list(range(100, 110)), str(seqs[:5]))
    check("放行时调用 bulk_in(ep=0x01)", calls and all(c[0] == 0x01 for c in calls),
          "%d 次调用" % len(calls))
    check("应答帧头 cmd=RET_SUBMIT(3) 状态=0",
          bool(sent) and int.from_bytes(sent[0][0:4], "big") == 3
          and int.from_bytes(sent[0][20:24], "big", signed=True) == 0)
    check("stop 后线程退出", not th.is_alive())

    # --- 3. find_physical 虚拟槽位身份判据（速率无关）---
    # 场景：虚拟槽位 1600/s（停驻后），物理 3000/s（更高）——旧"取最低速率"
    # 必选错虚拟；新判据靠服务端应答计数匹配排除虚拟，选中物理。
    orig_read, orig_getter = xb._read, xb._IN_SENT_GETTER

    def make_fake_read(deltas):
        """每槽位首次读=基准包号，第二次读=基准+增量。"""
        per = {}

        def fake_read(idx):
            base = deltas.get(idx, {}).get("base")
            if base is None:
                return None                   # 离线槽位
            delta = deltas[idx]["delta"]
            n = per.get(idx, 0)
            per[idx] = n + 1
            return (base if n == 0 else base + delta), (0, 0, 0, 0, 0, 0, 0)

        fake_read.per = per
        return fake_read

    # 服务端应答计数桩：第一次调用返回基准，之后返回基准+480（模拟 0.8s 放行 480 份）
    def make_getter():
        v = [1000]

        def getter():
            ret = v[0]
            if v[0] == 1000:
                v[0] = 1480
            return ret

        return getter

    xb._read = make_fake_read({0: {"base": 10000, "delta": 480},   # 虚拟 600/s
                               1: {"base": 5000, "delta": 900}})   # 物理 1125/s（更高）
    xb._IN_SENT_GETTER = make_getter()
    try:
        best, info = xb.find_physical(probe_s=0.4)
        check("虚拟槽位被身份判据排除（计数 480 匹配）", best == 1,
              "best=%s info=%s" % (best, info))
        check("物理速率高于虚拟时仍选中物理（旧判据的回归场景）",
              best == 1 and info.get(1, 0) > info.get(0, 0),
              "物理 %.0f > 虚拟 %.0f" % (info.get(1, 0), info.get(0, 0)))
        # 场景二：只有虚拟槽位在线（自回声模式）→ 必须返回 None 回落假半扣
        xb._read = make_fake_read({1: {"base": 30000, "delta": 480},
                                   2: {"base": 40000, "delta": 480}})
        xb._IN_SENT_GETTER = make_getter()    # 每个场景独立的计数序列
        best2, info2 = xb.find_physical(probe_s=0.4)
        check("仅虚拟槽位在线 → 无物理候选（自回声消除）",
              best2 is None and 1 in info2 and 2 in info2, "best=%s info=%s" % (best2, info2))
        # 场景三：计数不可用（getter 抛异常）→ 退回旧速率判据不崩溃
        def bad_getter():
            raise RuntimeError("计数不可用")

        xb._read = make_fake_read({0: {"base": 10000, "delta": 400}})
        xb._IN_SENT_GETTER = bad_getter
        best3, _ = xb.find_physical(probe_s=0.4)
        check("计数不可用 → 退回旧判据（选唯一在线槽位）", best3 == 0, "best=%s" % best3)
    finally:
        xb._read = orig_read
        xb._IN_SENT_GETTER = orig_getter

    # --- 4. quick_cycle.slot_is_virtual 双信号判据 ---
    import quick_cycle as qc
    check("停驻+LT 方波振荡 → 虚拟", qc.slot_is_virtual(600, {0, 40}, True, 600))
    check("停驻+速率落在目标带（±50%）→ 虚拟", qc.slot_is_virtual(600, {0}, True, 600))
    check("停驻+物理速率 119（带外且无方波）→ 非虚拟",
          not qc.slot_is_virtual(119, {0}, True, 600))
    check("未停驻+17k/s → 虚拟（旧判据保留）", qc.slot_is_virtual(17000, {0}, False, 600))
    check("未停驻+600/s 无方波 → 非虚拟", not qc.slot_is_virtual(600, {0}, False, 600))
    check("用户扣着扳机（恒定非零）不算方波",
          not qc.slot_is_virtual(119, {200}, True, 600))

    bad = [r for r in results if not r[1]]
    print("\n=== %d/%d PASS ===" % (len(results) - len(bad), len(results)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
