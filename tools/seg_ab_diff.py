#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""seg_ab_diff.py — A/B 段 0x57 帧逐字节分布对比，定位右扳机通道。

布局假设（decode_57 注释）：payload[2:26] = 8子帧×3B（扳机,左握,右握），i8+128。
判据：B 段（LT 保活踢）某字节活跃 / A 段（RT 注入）该字节活跃情况的变化。
"""
import os

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUN = os.path.join(BASE, "八爪鱼k5")


def load(name):
    frames = []
    with open(os.path.join(RUN, name), "r", encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            ms, hexs = ln.split(" ", 1)
            b = bytes.fromhex(hexs)
            frames.append((int(ms), b))
    return frames


def dist(frames):
    """payload[2:26] 每字节：非静默率、i8 域 min/max、平均绝对值。"""
    stats = []
    for pos in range(24):
        vals = [f[1][2 + pos] for f in frames]
        nz = sum(1 for v in vals if v != 0x80)
        ivals = [v - 128 for v in vals]
        stats.append({
            "nz": nz, "rate": nz / len(vals),
            "min": min(ivals), "max": max(ivals),
            "mean_abs": sum(abs(v) for v in ivals) / len(ivals),
        })
    return stats


A = load("capA.log")
B = load("capB.log")
print("A 段 %d 帧，B 段 %d 帧\n" % (len(A), len(B)))

dA, dB = dist(A), dist(B)
hdr = "%-4s | %-22s | %-22s | %s" % ("字节", "A段(RT注入)", "B段(LT踢)", "角色")
print(hdr)
print("-" * len(hdr))
role = []
for i in range(24):
    grp = i // 3
    off = i % 3
    offname = ["扳机?", "左握?", "右握?"][off]
    a, b = dA[i], dB[i]
    fa = "%3d%% %3d..%-3d μ%.0f" % (a["rate"] * 100, a["min"], a["max"], a["mean_abs"])
    fb = "%3d%% %3d..%-3d μ%.0f" % (b["rate"] * 100, b["min"], b["max"], b["mean_abs"])
    print("d%02d.%d | %-22s | %-22s | 子帧%d %s" % (grp, off, fa, fb, grp, offname))
    role.append((i, a, b))

print("\n== 差异摘要（|A-B| 显著的字节）==")
for i, a, b in role:
    if abs(a["mean_abs"] - b["mean_abs"]) > 8 or (a["nz"] == 0) != (b["nz"] == 0):
        print("  d%02d.%d: A μ=%.1f(%d%%)  B μ=%.1f(%d%%)" % (
            i // 3, i % 3, a["mean_abs"], a["rate"] * 100, b["mean_abs"], b["rate"] * 100))

print("\n== 帧头字节（前2B）与尾字节分布 ==")
for name, fr in (("A", A), ("B", B)):
    h0 = set(f[1][0] for f in fr)
    h1 = set(f[1][1] for f in fr)
    tail = set(f[1][26] for f in fr)
    print("  %s: h0=%s h1(seq)=%d个值 tail=%s" % (
        name, sorted(h0), len(h1), sorted(tail)))

print("\n== A 段扳机字节(每子帧首)非零的帧数 vs B 段 ==")
ta = [f[1][2 + i * 3] for f in A for i in range(8)]
tb = [f[1][2 + i * 3] for f in B for i in range(8)]
print("  A: 扳机位非零 %d/2000 (max %d)" % (sum(1 for v in ta if v != 0x80), max(ta) - 128))
print("  B: 扳机位非零 %d/2000 (max %d)" % (sum(1 for v in tb if v != 0x80), max(tb) - 128))
