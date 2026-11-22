# panel_web.py — 控制台界面（WebView2 + HTML/CSS/JS）
#
# 为什么不用 Tk：Tk 的控件是系统原生绘制，做不出 180ms 缓动、数字补间、折线动画
# 这类手感；换 WebView2 之后界面就是普通网页，视觉完全可控。
#
# 分工：这个文件只做「状态搬运 + 参数写入 + 命令投递」，不碰设备。
# 设备操作一律走 app.py 注入的回调（recycler / reloader），与旧面板一致。
import collections
import json
import os
import subprocess
import sys
import threading
import time

if getattr(sys, "frozen", False):
    BASE = os.path.dirname(sys.executable)
else:
    BASE = os.path.dirname(os.path.abspath(__file__))

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CFG_PATH = os.path.join(BASE, "motor_config.json")
STATS = os.path.join(BASE, "stats.log")
PROBE = os.path.join(BASE, "k5_probe.log")
MUTE = os.path.join(BASE, "mute.flag")   # 服务端每秒看一次，存在=静音
CMD = os.path.join(BASE, "cmd.txt")      # 服务端每 0.5 秒看一次，取走即删


_CFG_WLOCK = threading.Lock()      # 面板内所有配置写串行化


def _write_cfg_atomic(cfg):
    """配置文件原子写。

    ⚠ 2026-11-22 两次事故教训：
      ① 两个进程并发 json.dump → 双尾 "}}"（JSONDecodeError: Extra data）→
         面板读失败静默回退 → 预算显示 12.5；
      ② 共享同一个 .tmp 路径的"原子写"仍会坏：两次快速写（用户连点主题切换）
         在 tmp 上交错，replace 时把上一份文档的尾巴带进正式文件（同款双尾）。
    所以：tmp 必须唯一（pid+时钟），面板内写全部串行化，读失败走自愈。
    """
    import os as _os
    tmp = "%s.tmp.%d.%d" % (CFG_PATH, _os.getpid(), int(time.time() * 1000))
    with _CFG_WLOCK:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        for _i in range(6):                   # 读句柄占用瞬间会让 replace 拒绝，短重试
            try:
                _os.replace(tmp, CFG_PATH)
                break
            except PermissionError:
                _t.sleep(0.02)


def _load_cfg_salvage():
    """读配置 + 损坏自愈：解析失败就渐进剥尾抢救，成功则顺手把好版本写回。

    返回 (cfg 或 None, 是否修复过)。
    """
    try:
        raw = open(CFG_PATH, "r", encoding="utf-8").read()
    except Exception:
        return None, False
    try:
        return json.loads(raw), False
    except Exception:
        pass
    for trim in range(1, 6):                      # 渐进剥尾（双尾/半写都救得回）
        try:
            cfg = json.loads(raw[:len(raw) - trim])
        except Exception:
            continue
        try:
            _write_cfg_atomic(cfg)                # 自愈：好版本立刻写回
        except Exception:
            pass
        return cfg, True
    return None, False


def _budget_per_s():
    """写入预算分母 = 1/k5_min_iv。
    界面曾经写死 12.5：只要把 min_iv 调小（用户为了降延迟一定会调），读数就会
    "长期超预算"，看着像链路故障，其实只是预算变宽了（2026-11-21 被这个误导过）。
    """
    try:
        cfg, _ = _load_cfg_salvage()
        iv = float((cfg or {}).get("k5_min_iv", 0.08) or 0.08)
    except Exception:
        iv = 0.08
    return round(1.0 / max(0.02, iv), 1)


# ---- 引擎侧健康/报错（§28-B3 的诊断 API 进面板，2026-11-22 用户提案）----
# 引擎自己的报错（lastFailure/output.lastError/writeFailures）以前只能开
# 飞智的诊断页肉眼看，现在直接搬进我们的界面。token 流与
# tools/engine_diag_snapshot.py 相同：页面 meta ui-token → /api/engine/version
# 换 accessToken → Bearer /api/diagnostics/runtime-inspection。
# 缓存 15s：前端 ~4 次/秒轮询 state()，不能每次都打引擎的三个 HTTP 接口。
import re as _re
import urllib.request as _ureq

_ORIGIN = "http://127.0.0.1:18757"
_ENG = {"d": None, "t": 0.0, "prev_frames": None, "prev_t": None,
        "fps": "—", "wf": None, "lock": threading.Lock()}


def _engine_fetch():
    html = _ureq.urlopen(_ureq.Request(_ORIGIN + "/diagnostics/"), timeout=8).read().decode("utf-8", "replace")
    m = _re.search(r'name="gpa6-ui-token" content="([^"]+)"', html)
    if not m:
        raise RuntimeError("页面无 ui-token")
    req = _ureq.Request(_ORIGIN + "/api/engine/version", headers={
        "X-Engine-UI-Token": m.group(1), "X-Engine-UI-Path": "/diagnostics/"})
    at = json.loads(_ureq.urlopen(req, timeout=8).read()).get("accessToken")
    if not at:
        raise RuntimeError("version 无 accessToken")
    req = _ureq.Request(_ORIGIN + "/api/diagnostics/runtime-inspection",
                        headers={"Authorization": "Bearer " + at})
    return json.loads(_ureq.urlopen(req, timeout=8).read())


def _engine_cached():
    with _ENG["lock"]:
        now = time.time()
        if _ENG["d"] is None or now - _ENG["t"] > 15.0:
            try:
                d = _engine_fetch()
                hid = ((d.get("backendRuntime") or {}).get("realtimeAudio") or {}).get("hid") or {}
                frames = hid.get("framesSent")
                if isinstance(frames, int):
                    if _ENG["prev_frames"] is not None and now - (_ENG["prev_t"] or 0) > 1:
                        _ENG["fps"] = "%.0f" % ((frames - _ENG["prev_frames"]) / (now - _ENG["prev_t"]))
                    _ENG["prev_frames"], _ENG["prev_t"] = frames, now
                _ENG["wf"] = hid.get("writeFailures")
                _ENG["d"], _ENG["t"] = d, now
            except Exception:
                _ENG["d"], _ENG["t"] = None, now   # 引擎没起/重启中：下次再试
        d = _ENG["d"]
        if d is None:
            return None
        dev = d.get("device") or {}
        sess = d.get("session") or {}
        ra = (d.get("backendRuntime") or {}).get("realtimeAudio") or {}
        hid = ra.get("hid") or {}
        out = ra.get("output") or {}
        lf = d.get("lastFailure")
        err = (out.get("lastError") or "").strip()
        if not err and lf:
            err = json.dumps(lf, ensure_ascii=False)[:120]
        return {
            "dev": dev.get("state") or "—",
            "sess": sess.get("state") or "—",
            "hid": 1 if hid.get("connected") else 0,
            "fps": _ENG["fps"],
            "wf": _ENG["wf"] if _ENG["wf"] is not None else "—",
            "err": err,
            "out": "run" if out.get("running") else "stop",
        }


def _panel_theme():
    """面板主题：motor_config.json 的 panel_theme（默认 light）。"""
    try:
        cfg, _ = _load_cfg_salvage()
        return (cfg or {}).get("panel_theme", "light") or "light"
    except Exception:
        return "light"


def _ui_dir():
    if getattr(sys, "frozen", False):
        for c in (os.path.join(getattr(sys, "_MEIPASS", ""), "ui"),
                  os.path.join(os.path.dirname(sys.executable), "ui")):
            if os.path.isdir(c):
                return c
    return os.path.join(BASE, "ui")


def _tail_json(path, max_bytes=4000):
    """读文件尾部最后一行 JSON（探针/状态都是一行一条）"""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read().decode("utf-8", "replace")
        for line in reversed(data.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                return json.loads(line)
    except Exception:
        pass
    return None


def _stats_line():
    try:
        with open(STATS, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 2000))
            data = f.read().decode("utf-8", "replace")
        lines = [x for x in data.splitlines() if x.strip()]
        return lines[-1] if lines else ""
    except Exception:
        return ""


def _engine_pid():
    """Toolhelp32 枚举，零子进程（windowed 下不弹黑框）"""
    try:
        import ctypes
        from ctypes import wintypes

        class PE32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return ""
        try:
            e = PE32()
            e.dwSize = ctypes.sizeof(PE32)
            ok = k32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                n = e.szExeFile.lower()
                if "xhaptics" in n and "engine" in n:
                    return str(e.th32ProcessID)
                ok = k32.Process32NextW(snap, ctypes.byref(e))
            return ""
        finally:
            k32.CloseHandle(snap)
    except Exception:
        return ""


class Api:
    def __init__(self, recycler=None, reloader=None, issues=None):
        self._recycler = recycler
        self._reloader = reloader
        self._log = collections.deque(maxlen=80)
        # 写入速率采样窗：探针写入是累计计数，任何时候都可能"一步跳好几帧"。
        # 若直接用「上次调用到现在」的差值，0.5s 轮询撞上 1s 桶，会出现
        # 0 与 24/s 交替（14:4x 用户看到"蹦到 22"就是这么来的）。
        # 正确做法：留一秒以上的样本，用两端差值除以真实时间跨度。
        self._wsamples = collections.deque(maxlen=40)
        self._last_frames = None
        self._last_mode = "常态"
        for m in (issues or []):
            self.plog(m)

    # ---- 日志 ----
    def plog(self, msg):
        self._log.append("[%s] %s" % (time.strftime("%H:%M:%S"), msg))

    def _reset_log(self):
        pass

    # ---- 配置 ----
    def cfg(self):
        try:
            with open(CFG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            self.plog("读取 motor_config.json 失败")
            return {}

    # 白名单 = (下限, 上限, 是否浮点)。范围写在这里，前端滑杆只是视图；
    # 越界一律夹紧而不是拒绝——拖动滑杆时夹紧的体验比弹错误好。
    SPEC = {
        "threshold": (0, 20, True),
        "strength": (0, 200, False),
        "boost_x": (0.5, 4.0, True),
        "boost_add": (0, 200, False),
        "k5_rotor_gain": (0, 1, False),
        "k5_floor": (0, 254, False),
        "k5_gamma": (0.1, 2.0, True),
        "k5_knee": (50, 254, False),
        "hold_ms": (0, 400, False),
        "pcm_gain": (100, 200, False),
        "k5_min_iv": (0.03, 0.20, True),
        "k5_hard_iv": (0.02, 0.08, True),
        "k5_jump_bypass": (0, 255, False),
        "k5_jump_bypass_merged": (10, 255, False),
        "k5_transient_k": (0.5, 8.0, True),
        "k5_transient_floor": (0, 30, False),
        "k5_ema_alpha": (0.005, 0.5, True),
        "k5_transient_hold_ms": (0, 400, False),
        # 2026-11-21：写入需求整形（死区分上升/下降）
        "k5_dead_attack": (0, 60, False),
        "k5_dead_release": (0, 80, False),
        "k5_max_hold_ms": (50, 600, False),
        "k5_tok_cap": (0.2, 2.0, True),
        "k5_refresh_ms": (10, 400, False),
        "tr_enable": (0, 1, False),
        "tr_p2_max": (60, 255, False),
        "tr_head_ms": (5, 80, False),
        "tr_lockout_ms": (20, 250, False),
        "tr_body_hold_ms": (0, 400, False),
        "tr_release_ms": (60, 500, False),
        "tr_p3_min": (20, 120, False),
        "tr_p3_max": (20, 120, False),
        "tr_head_floor": (0, 120, False),
        "tf_enable": (0, 1, False),
        "tf_max": (20, 255, False),
        "tf_base": (1, 60, False),
        "tf_attack_ms": (1, 80, False),
        "tf_release_ms": (20, 600, False),
        "trig_burst": (0, 1, False),
        "trig_threshold": (0, 80, False),
        "trig_burst_ms": (60, 400, False),
    }

    def set_cfg(self, key, value):
        """只接受白名单内的数值键——避免前端手滑把整份配置写坏"""
        if key not in self.SPEC:
            return {"ok": False, "message": "不支持的参数"}
        lo, hi, is_float = self.SPEC[key]
        try:
            v = float(value) if is_float else int(round(float(value)))
        except Exception:
            return {"ok": False, "message": "参数必须是数字"}
        v = max(lo, min(hi, v))
        if is_float:
            v = round(v, 3)
        try:
            cfg, _fixed = _load_cfg_salvage()
            if cfg is None:
                return {"ok": False, "message": "配置损坏且无法抢救"}
            cfg[key] = v
            _write_cfg_atomic(cfg)
            self.plog("%s = %s（热加载约 1s）" % (key, v))
            return {"ok": True, "message": "%s 已改为 %s" % (key, v)}
        except Exception as e:
            self.plog("写配置失败: %r" % (e,))
            return {"ok": False, "message": "写配置失败"}

    # ---- 静音 ----
    def set_theme(self, theme):
        """面板深浅色切换：持久化到 motor_config.json 的 panel_theme，
        并实时切 DWM 标题栏（浅色内容配深色标题栏会打架）。"""
        theme = "dark" if theme == "dark" else "light"
        try:
            cfg, _fixed = _load_cfg_salvage()
            cfg = cfg or {}
            cfg["panel_theme"] = theme
            _write_cfg_atomic(cfg)
        except Exception:
            pass
        try:
            import ctypes
            u = ctypes.WinDLL("user32", use_last_error=True)
            u.FindWindowW.restype = ctypes.c_void_p
            hwnd = u.FindWindowW(None, "haptics bridge") or 0
            if hwnd:
                dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
                val = ctypes.c_int(1 if theme == "dark" else 0)
                for attr in (20, 19):
                    dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr,
                                              ctypes.byref(val), ctypes.sizeof(val))
        except Exception:
            pass
        return {"ok": True, "theme": theme}

    def set_mute(self, on):
        try:
            if on:
                with open(MUTE, "w", encoding="utf-8") as f:
                    f.write(str(int(time.time())))
                self.plog("已暂停震动（马达归零 + 扳机回落）")
                return {"ok": True, "message": "已暂停，声音照常但不震"}
            if os.path.exists(MUTE):
                os.remove(MUTE)
            self.plog("已恢复震动")
            return {"ok": True, "message": "已恢复"}
        except Exception as e:
            self.plog("切换静音失败: %r" % (e,))
            return {"ok": False, "message": "切换失败"}

    def muted(self):
        return os.path.exists(MUTE)

    # ---- 动作 ----
    def action(self, name):
        if name == "zero":
            try:
                with open(CMD, "w", encoding="utf-8") as f:
                    f.write("zero")
                self.plog("马达归零（当前会话，不摘设备）")
                return {"ok": True, "message": "马达已归零"}
            except Exception as e:
                return {"ok": False, "message": "投递失败: %r" % (e,)}
        if name == "test":
            try:
                with open(CMD, "w", encoding="utf-8") as f:
                    f.write("buzz")
                self.plog("测试强震 255（约 2 秒后自动归零）")
                return {"ok": True, "message": "已发强震"}
            except Exception as e:
                return {"ok": False, "message": "投递失败: %r" % (e,)}
        if name in ("recycle", "reload"):
            fn = self._recycler if name == "recycle" else self._reloader
            if fn is None:
                return {"ok": False, "message": "当前形态不支持（请用脚本形态）"}

            def run():
                try:
                    self.plog("开始 %s …" % ("设备重连" if name == "recycle" else "重载全链路"))
                    fn()
                    self.plog("%s 完成" % ("设备重连" if name == "recycle" else "重载全链路"))
                except Exception as e:
                    self.plog("%s 失败: %r" % (name, e))
            threading.Thread(target=run, daemon=True).start()
            return {"ok": True, "message": "已开始，日志里会有进度"}
        return {"ok": False, "message": "未知动作"}

    # ---- 状态 ----
    def state(self):
        probe = _tail_json(PROBE) or {}
        stats = _stats_line()
        writes = probe.get("writes") or 0
        now = time.time()
        self._wsamples.append((now, writes))
        while len(self._wsamples) > 2 and now - self._wsamples[0][0] > 3.0:
            self._wsamples.popleft()
        w_per_s = 0.0
        if len(self._wsamples) >= 2:
            # 取「至少 1 秒前」的样本当基准；不足 1 秒就退而用最早的
            base_t, base_w = self._wsamples[0]
            for t, w in self._wsamples:
                if now - t <= 1.0:
                    break
                base_t, base_w = t, w
            span = now - base_t
            if span >= 0.5:
                w_per_s = max(0.0, (writes - base_w) / span)

        # 瞬时电平：界面要跟着手感走，不能用周期峰值
        ch = probe.get("level") or [0, 0]
        # 扳机模式由探针持久记录（0x51 一到就更新），不再靠 trig_log 的
        # 200ms 窗口去猜——那会让"冲击"只在命中那一刻闪一下。
        tm = probe.get("trig_mode")
        if tm is not None:
            self._last_mode = "冲击" if int(tm) == 2 else ("常态" if int(tm) == 1 else "释放")

        age = now - os.path.getmtime(STATS) if os.path.exists(STATS) else 999
        pid = _engine_pid()
        if not pid:
            link_state, link_text = "bad", "引擎未运行"
        elif age > 26:
            link_state, link_text = "warn", "流已静默 %s" % (
                ">99s" if age > 99 else "%ds" % int(age))
        else:
            link_state, link_text = "on", "链路在线"

        # 握手：看 stats 的 frames 是否还在涨（涨=引擎确实在发 0x57）
        frames = 0
        line = ""
        if stats:
            seg = stats.split("|")
            head = seg[0]
            if "frames=" in head:
                try:
                    frames = int(head.split("frames=")[1].split()[0])
                except Exception:
                    frames = 0
            verdict = ""
            for s in seg:
                if "判层=" in s:
                    verdict = s.split("判层=")[1].split("本周期")[0].strip()
            body = head.split("]")[-1].strip() if "]" in head else ""
            line = "%s · %s" % (body, verdict) if body else verdict

        if frames and self._last_frames is not None and frames > self._last_frames:
            handshake = "0x57 在流"
        elif frames:
            handshake = "0x57 静默"
        else:
            handshake = "等待握手"
        self._last_frames = frames

        return {
            # seq：探针累计写数。前端拿它判"有没有新样本"，避免同一帧重复入图
            "seq": writes,
            "channels": [probe.get("trig_level") or 0, ch[0], ch[1]],
            "writes_per_s": round(w_per_s, 1),
            # 预算分母 = 1/k5_min_iv。界面写死 12.5，min_iv 一调小读数必然"超预算"，
            # 看起来像 bug（2026-11-21 就是被这个误导的）。
            "budget_per_s": _budget_per_s(),
            "fails": probe.get("fail", 0),
            "avg_ms": probe.get("avg_ms", 0.0),
            "link_state": link_state,
            "link_text": link_text,
            "engine_pid": pid or "",
            "handshake": handshake,
            "trig_mode": self._last_mode,
            "status_line": line,
            # 引擎侧健康/报错（飞智自己的视角，15s 缓存）
            "engine": _engine_cached(),
            "theme": _panel_theme(),
            "muted": self.muted(),
            "log": list(self._log)[-40:],
        }


def _dark_titlebar(title, timeout=8.0, dark=False):
    """把系统标题栏切成深/浅色（2026-11-22 界面改苹果浅色系 → 默认 light）。

    WebView2 只管内容区，标题栏是 DWM 画的——颜色不合就是"半成品"。
    DWMWA_USE_IMMERSIVE_DARK_MODE：新版本 20，旧版本 19。
    """
    def work():
        try:
            import ctypes
            u = ctypes.WinDLL("user32", use_last_error=True)
            u.FindWindowW.restype = ctypes.c_void_p
            t0 = time.time()
            hwnd = 0
            while time.time() - t0 < timeout:
                hwnd = u.FindWindowW(None, title) or 0
                if hwnd:
                    break
                time.sleep(0.12)
            if not hwnd:
                return
            dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
            val = ctypes.c_int(1 if dark else 0)
            for attr in (20, 19):
                dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr,
                                          ctypes.byref(val), ctypes.sizeof(val))
        except Exception:
            pass
    threading.Thread(target=work, daemon=True).start()


def run(recycler=None, reloader=None, issues=None):
    import webview

    api = Api(recycler=recycler, reloader=reloader, issues=issues)
    ui = _ui_dir()
    index = os.path.join(ui, "index.html")
    if not os.path.isfile(index):
        raise RuntimeError("缺少界面文件: %s" % index)

    api.plog("界面载入 %s" % os.path.basename(index))
    _dark_titlebar("haptics bridge", dark=(_panel_theme() == "dark"))
    w = webview.create_window(
        "haptics bridge", url=index, js_api=api,
        width=1040, height=812, min_size=(760, 560),
        background_color=("#000000" if _panel_theme() == "dark" else "#f5f5f7"), text_select=False, easy_drag=False,
    )
    webview.start(debug=False, http_server=False)
    return w
