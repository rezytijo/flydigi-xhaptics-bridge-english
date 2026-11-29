#!/usr/bin/env python3
"""通宵稳定性监测（2026-11-22，无线接收器模式首夜）。
每 5 分钟采一行：判层 / 帧率 / fail / 流恢复次数 / stats 新鲜度 / XInput 槽位指纹。
异常（停流/槽位丢失/fail>0）单独标 [!!]。产物：overnight_monitor.log"""
import re
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = r"C:\Users\xpppj\WorkBuddy AI\2026-10-31-22-22-23\八爪鱼k5"
try:   # 发布/异地运行时相对脚本定位（../八爪鱼k5）
    import os as _os
    _cand = _os.path.normpath(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                                            "..", "八爪鱼k5"))
    if _os.path.isdir(_cand):
        BASE = _cand
except Exception:
    pass
OUT = BASE + r"\..\overnight_monitor.log"
ROUNDS = 96          # 96 × 5min = 8h
PERIOD = 300


def last_stats():
    try:
        with open(BASE + r"\stats.log", encoding="utf-8") as f:
            lines = f.read().splitlines()
        ln = lines[-1]
        ts = re.search(r"\[([\d:]+)\]", ln).group(1)
        fr = int(re.search(r"frames=(\d+)", ln).group(1))
        nz = int(re.search(r"nonzero=(\d+)", ln).group(1))
        v = re.search(r"判层=(\S+)", ln).group(1)
        fail = re.search(r"失败=(\d+)", ln)
        return ts, fr, v, int(fail.group(1)) if fail else -1, nz
    except Exception as e:
        return None, None, "stats读取失败:%r" % e, -1, 0


def diag_counts():
    try:
        with open(BASE + r"\diag.log", encoding="utf-8") as f:
            txt = f.read()
        return txt.count("流恢复"), txt.rfind("XIN")
    except Exception:
        return -1, -1


def xin_last():
    """最近一条 XIN 行的槽位表（虚拟槽位丢失 = 指纹）"""
    try:
        with open(BASE + r"\diag.log", encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if "XIN" in ln]
        if lines:
            return lines[-1][-60:]
    except Exception:
        pass
    return "-"


def main():
    out = open(OUT, "a", encoding="utf-8")
    out.write("=== 通宵监测开始 %s（无线接收器模式）===\n" % time.strftime("%m-%d %H:%M"))
    out.flush()
    prev_fr = None
    prev_nz = None
    alerts = 0
    for i in range(ROUNDS):
        time.sleep(PERIOD)
        ts, fr, v, fail, nz = last_stats()
        rc, _ = diag_counts()
        rate = "" if prev_fr is None or fr is None else " 帧率%d/s" % max(0, (fr - prev_fr) // PERIOD)
        alert = ""
        if fail and fail > 0:
            alert += " [!!fail=%d]" % fail
        if prev_fr is not None and fr is not None and (fr - prev_fr) < PERIOD * 100:
            alert += " [!!帧率低]"          # 5 分钟应涨 ~37500 帧（125/s），少一半即停流
        prev_fr = fr                        # 必须在告警判断之后更新（首夜踩过：先更新=差值恒 0 全误报）
        # [零内容] 分级（2026-11-22）：夜里没声音时"全零+nz 静止"=正常闲置；
        # "nz 在涨（音频在响）却被判全零"=真异常（点火失败指纹，§21.3）。
        if "全零" in v:
            nz_delta = 0 if prev_nz is None else max(0, nz - prev_nz)
            if nz_delta > 0:
                alert += " [!!音频在响但全零 nz+%d]" % nz_delta
            else:
                alert += " [闲置]"
        prev_nz = nz
        if alert:
            alerts += 1
        line = "#%02d %s frames=%s %s%s 流恢复累计=%d%s" % (i, ts, fr, v, rate, rc, alert)
        line += " | " + xin_last()
        print(line, flush=True)
        out.write(line + "\n")
        out.flush()
    out.write("=== 结束 %s：异常轮数 %d/%d ===\n" % (time.strftime("%m-%d %H:%M"), alerts, ROUNDS))
    out.close()


if __name__ == "__main__":
    main()
