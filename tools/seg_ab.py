#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""seg_ab.py — 双扳机调查 A/B 分段捕获（2026-11-22，用户确认按压门控后的定案实验）。

A 段：input_bridge_test_rt=180（右扳机恒按压注入，保活踢自动跳过）+ 测试音频
B 段：无注入（回到保活踢 LT=40 方波）+ 同一段音频
产出：capA.log / capB.log（各自 250 帧捕获窗口），供逐字节 diff 定位右扳机通道。

用法：python tools/seg_ab.py a|b
⚠ 运行目录 = 八爪鱼k5/（server 的 _BASE = exe 所在目录）。
"""
import json
import os
import shutil
import sys
import time
import winsound

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUN = os.path.join(BASE, "八爪鱼k5")
CFGJ = os.path.join(RUN, "motor_config.json")
CAP = os.path.join(RUN, "cap57_full.log")
WAV = os.path.join(BASE, "tools", "_warm_noise_60s.wav")

MODE = sys.argv[1].lower() if len(sys.argv) > 1 else "a"
RT_TEST = 180          # 右扳机注入量（70%）
PLAY_SEC = 15          # 音频播放时长
FLUSH_WAIT = 35        # 等统计线程 20s 周期落盘的上限
MIN_NEW = 120          # 认为拿到足够样本的新增行数


def cap_lines():
    try:
        with open(CAP, "r", encoding="utf-8") as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return []


def set_rt(value):
    with open(CFGJ, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if value is None:
        cfg.pop("input_bridge_test_rt", None)
    else:
        cfg["input_bridge_test_rt"] = value
    with open(CFGJ, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    print("配置写入 input_bridge_test_rt = %s（1s 内热加载）" % value, flush=True)


def stats_frames():
    try:
        with open(os.path.join(RUN, "stats.log"), "r", encoding="utf-8") as f:
            ln = f.read().splitlines()[-1]
        import re
        return int(re.search(r"frames=(\d+)", ln).group(1))
    except Exception:
        return -1


def main():
    tag = "A" if MODE == "a" else "B"
    out = os.path.join(RUN, "cap%s.log" % tag)
    base_lines = cap_lines()
    print("== %s 段开始 == 基线 cap57 行数=%d frames=%d" % (
        tag, len(base_lines), stats_frames()), flush=True)

    if MODE == "a":
        set_rt(RT_TEST)
        time.sleep(2.5)                      # 等 _cfg_watcher 1s 轮询吃进去

    winsound.PlaySound(WAV, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
    print("音频播放 %ds ..." % PLAY_SEC, flush=True)
    fr0 = stats_frames()
    time.sleep(PLAY_SEC)
    winsound.PlaySound(None, winsound.SND_PURGE)
    fr1 = stats_frames()
    print("音频停止。frames %d → %d（Δ=%d，≈%d 帧/s）" % (
        fr0, fr1, fr1 - fr0, (fr1 - fr0) / max(1, PLAY_SEC)), flush=True)

    print("等落盘（捕获窗口 250 帧 + 统计线程 20s 周期）...", flush=True)
    deadline = time.time() + FLUSH_WAIT
    new = []
    while time.time() < deadline:
        lines = cap_lines()
        new = lines[len(base_lines):]
        if len(new) >= MIN_NEW:
            break
        time.sleep(1.0)
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(new) + "\n")
    print("== %s 段完成 == 新增 %d 行 → %s" % (tag, len(new), out), flush=True)

    if MODE == "a":
        set_rt(None)                          # 恢复：移除注入（保活踢回归）
        print("已恢复配置（test_rt 移除）", flush=True)


if __name__ == "__main__":
    main()
