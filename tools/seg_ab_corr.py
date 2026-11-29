#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""seg_ab_corr.py — 0x57 帧内通道结构分析：字节对相关 + 替代布局假设检验。"""
import math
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
            _, hexs = ln.split(" ", 1)
            fr.append([b - 128 for b in bytes.fromhex(hexs)[2:26]])
    return fr


def corr(x, y):
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    sx = math.sqrt(sum((a - mx) ** 2 for a in x))
    sy = math.sqrt(sum((b - my) ** 2 for b in y))
    return sxy / (sx * sy) if sx > 0 and sy > 0 else 0.0


def analyze(tag, frames):
    print("== %s 段（%d 帧）==" % (tag, len(frames)))
    ch0 = [f[i * 3] for f in frames for i in range(8)]           # 3i+0 全部子帧
    ch1 = [f[i * 3 + 1] for f in frames for i in range(8)]
    ch2 = [f[i * 3 + 2] for f in frames for i in range(8)]
    print("  3×8 布局: ch0~ch1 r=%.2f  ch0~ch2 r=%.2f  ch1~ch2 r=%.2f" % (
        corr(ch0, ch1), corr(ch0, ch2), corr(ch1, ch2)))
    # 子帧内相邻字节对（同子帧 3 字节）
    p0 = [f[i * 3] for f in frames for i in range(8)]
    p1 = [f[i * 3 + 1] for f in frames for i in range(8)]
    p2 = [f[i * 3 + 2] for f in frames for i in range(8)]
    print("  子帧内: b+1 vs b+2 r=%.2f（反相则≈-1）  b+0 vs b+1 r=%.2f" % (
        corr(p1, p2), corr(p0, p1)))
    # 跨子帧同位置（时间序列连续性）
    for off in range(3):
        seqs = [[f[i * 3 + off] for i in range(8)] for f in frames]
        pairs = [(s[k], s[k + 1]) for s in seqs for k in range(7)]
        print("  字节位+%d 跨子帧相邻相关 r=%.2f" % (off, corr([a for a, _ in pairs], [b for _, b in pairs])))
    # 替代布局：4ch×6、6ch×4、12ch×2 —— 用"跨子帧连续性"判优：
    # 真正的时间序列布局，相邻样本相关性应明显更高
    for nch, nsf in ((4, 6), (6, 4), (12, 2), (8, 3)):
        scores = []
        for off in range(nch):
            seqs = [[f[i * nch + off] for i in range(nsf)] for f in frames]
            pairs = [(s[k], s[k + 1]) for s in seqs for k in range(nsf - 1)]
            if pairs:
                scores.append(corr([a for a, _ in pairs], [b for _, b in pairs]))
        print("  布局 %dch×%d子帧: 各通道相邻相关均值 %.2f  %s" % (
            nch, nsf, sum(scores) / len(scores), ["%.2f" % s for s in scores]))
    print()


A = load("capA.log")
B = load("capB.log")
OLD = []
with open(os.path.join(RUN, "cap57_full.log"), "r", encoding="utf-8") as f:
    lines = f.read().splitlines()[:500]     # 11:33 前（音乐期）的旧捕获
for ln in lines:
    if ln.strip():
        _, hexs = ln.split(" ", 1)
        OLD.append([b - 128 for b in bytes.fromhex(hexs)[2:26]])

analyze("A(RT注入+噪声)", A)
analyze("B(LT踢+噪声)", B)
analyze("旧(音乐,无注入)", OLD)
