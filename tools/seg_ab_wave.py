#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""seg_ab_wave.py — ch0（扳机位）的逐帧时序：验证 B 段 400ms 保活方波包络 vs A 段恒定。"""
import os

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUN = os.path.join(BASE, "八爪鱼k5")


def load(name):
    fr = []
    with open(os.path.join(RUN, name), "r", encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            ms, hexs = ln.split(" ", 1)
            b = bytes.fromhex(hexs)[2:26]
            fr.append((int(ms), b))
    return fr


def frame_ch0_rms(b):
    vals = [b[i * 3] - 128 for i in range(8)]
    return (sum(v * v for v in vals) / 8) ** 0.5


def frame_grip_rms(b):
    vals = [b[i * 3 + 1] - 128 for i in range(8)]
    return (sum(v * v for v in vals) / 8) ** 0.5


def spark(vals, lo=0, hi=30):
    # 20 级火花图
    blocks = 50
    step = max(1, len(vals) // blocks)
    out = []
    for i in range(0, len(vals), step):
        seg = vals[i:i + step]
        m = sum(seg) / len(seg)
        lvl = int(max(0, min(19, (m - lo) / (hi - lo) * 19)))
        out.append("▁▂▃▄▅▆▇█"[min(7, lvl // 3)] if lvl < 21 else "█")
    return "".join(out)


for tag, name in (("A(RT注入)", "capA.log"), ("B(LT踢)", "capB.log")):
    fr = load(name)
    c0 = [frame_ch0_rms(b) for _, b in fr]
    gr = [frame_grip_rms(b) for _, b in fr]
    print("== %s（%d 帧，帧距≈8ms，全 250 帧≈2s）==" % (tag, len(fr)))
    print("  ch0(扳机位) RMS: μ=%.1f max=%.1f" % (sum(c0) / len(c0), max(c0)))
    print("  grip(3i+1)  RMS: μ=%.1f max=%.1f" % (sum(gr) / len(gr), max(gr)))
    # 每 10 帧（80ms）平均，打印时间线
    bucket = 10
    b0 = [sum(c0[i:i + bucket]) / min(bucket, len(c0) - i) for i in range(0, len(c0), bucket)]
    bg = [sum(gr[i:i + bucket]) / min(bucket, len(gr) - i) for i in range(0, len(gr), bucket)]
    print("  ch0 时间线(80ms/格): %s" % spark(b0))
    print("  grip 时间线(80ms/格): %s" % spark(bg))
    # B 段：统计高/低相位（以 ch0 RMS 阈值切）
    thr = 8.0
    on = sum(1 for v in c0 if v > thr)
    print("  ch0>%d 的帧占比: %d%%" % (thr, on * 100 // len(c0)))
    print()

# ch0 与 ch1 的比例关系（同帧回归斜率）
import statistics
for tag, name in (("A", "capA.log"), ("B", "capB.log")):
    fr = load(name)
    ratios = []
    for _, b in fr:
        c0 = [b[i * 3] - 128 for i in range(8)]
        c1 = [b[i * 3 + 1] - 128 for i in range(8)]
        den = sum(x * x for x in c1)
        if den > 100:
            ratios.append(sum(x * y for x, y in zip(c0, c1)) / den)
    if ratios:
        ratios.sort()
        print("%s 段: ch0≈k×ch1 回归斜率 k 中位数=%.2f（P25=%.2f P75=%.2f）" % (
            tag, ratios[len(ratios) // 2], ratios[len(ratios) // 4], ratios[3 * len(ratios) // 4]))
