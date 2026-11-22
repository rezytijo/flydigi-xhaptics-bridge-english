#!/usr/bin/env python3
"""engine_diag_snapshot.py — 引擎诊断 API 自动快照（§27-B3，2026-11-22）。

绕开 GUI 直接拿引擎侧地面真值（真输入接管观测的最后一环）：
  页面 HTML meta[gpa6-ui-token] → GET /api/engine/version（X-Engine-UI-Token +
  X-Engine-UI-Path 头）→ accessToken → Bearer → GET /api/diagnostics/runtime-inspection
  → JSON（11KB：device/session/realtimeAudio{hid,output,telemetry,...}）。

用法：
  python -I tools/engine_diag_snapshot.py            # 单次：打印一行摘要
  python -I tools/engine_diag_snapshot.py --watch 60 # 每 60s 追加到 八爪鱼k5/engine_diag.log
  python -I tools/engine_diag_snapshot.py --json     # 单次：打印完整 JSON

行格式：[HH:MM:SS] dev=ready sess=Running hid=1 fps=125.3 wf=8 out=run
  fps = framesSent 相邻两次快照的差值速率（引擎真实发包率，流健康的最硬信号）。
"""
import json
import os
import re
import sys
import time
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUN = os.path.join(BASE, "八爪鱼k5")
ORIGIN = "http://127.0.0.1:18757"
LOG = os.path.join(RUN, "engine_diag.log")
_PAGE = ORIGIN + "/diagnostics/"


def _get(url, headers=None, timeout=10):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _get_text(url, headers=None, timeout=10):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


_prev = {"frames": None, "t": None}


def snapshot():
    """完整走一遍 token 流并返回 (摘要行, 完整 dict 或 None)。"""
    try:
        html = _get_text(_PAGE)
        m = re.search(r'name="gpa6-ui-token" content="([^"]+)"', html)
        if not m:
            return "[diag] 页面无 ui-token（引擎版本变了？）", None
        tok = m.group(1)
        v = _get(ORIGIN + "/api/engine/version",
                 headers={"X-Engine-UI-Token": tok, "X-Engine-UI-Path": "/diagnostics/"})
        at = v.get("accessToken")
        if not at:
            return "[diag] version 无 accessToken", None
        d = _get(ORIGIN + "/api/diagnostics/runtime-inspection",
                 headers={"Authorization": "Bearer " + at})
    except Exception as e:
        return "[diag] 引擎不可达: %r" % (e,), None

    dev = (d.get("device") or {})
    sess = (d.get("session") or {})
    ra = ((d.get("backendRuntime") or {}).get("realtimeAudio") or {})
    hid = (ra.get("hid") or {})
    out = (ra.get("output") or {})
    frames = hid.get("framesSent")
    wf = hid.get("writeFailures")

    fps = "-"
    if isinstance(frames, int):
        now = time.time()
        if _prev["frames"] is not None and now - _prev["t"] > 1:
            fps = "%.1f" % ((frames - _prev["frames"]) / (now - _prev["t"]))
        _prev["frames"], _prev["t"] = frames, now

    line = ("dev=%s sess=%s hid=%s fps=%s wf=%s out=%s" % (
        dev.get("state", "?"), sess.get("state", "?"),
        1 if hid.get("connected") else 0, fps,
        wf if wf is not None else "-", "run" if out.get("running") else "stop"))
    return line, d


def main():
    if "--json" in sys.argv:
        line, d = snapshot()
        print(line)
        if d:
            print(json.dumps(d, ensure_ascii=False, indent=1))
        return
    if "--watch" in sys.argv:
        n = float(sys.argv[sys.argv.index("--watch") + 1]) if len(sys.argv) > sys.argv.index("--watch") + 1 else 60.0
        print("watch 每 %.0fs → %s" % (n, LOG), flush=True)
        while True:
            line, _ = snapshot()
            try:
                with open(LOG, "a", encoding="utf-8") as f:
                    f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), line))
            except OSError:
                pass
            print(line, flush=True)
            time.sleep(n)
        return
    line, _ = snapshot()
    print(line)


if __name__ == "__main__":
    main()
