# motor_panel.py — 八爪鱼 k5 马达控制台 v2（2026-11-14 全参数版）
# 参数实时可调（写 motor_config.json，服务端 1s 内热加载）+ 一键重载链路 + 马达归零
# 新增：扳机参数区 / k5 写限流（DPC 节流）/ rt_mode 下拉 / 设备重连 / 新 stats 读取
import json
import os
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk, scrolledtext

# windowed 的 app.exe 拉起 console 子进程会新建控制台窗口（黑框），统一抑制
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

if getattr(sys, "frozen", False):
    BASE = os.path.dirname(sys.executable)
else:
    BASE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.path.join(BASE, "motor_config.json")
USBIP = r"D:\USBip\usbip.exe"

DEFAULTS = {
    "boost_x": 2.0,    # 转子抬升倍率
    "boost_add": 55,   # 非零地板
    "hold_ms": 140,    # 保持时间
    "pcm_gain": 150,   # 软膝增益%
    "threshold": 3.0,  # 激活阈值
    "strength": 100,   # 全局强度%
    "trig_threshold": 12,   # 扳机门限
    "trig_burst_ms": 180,   # 扳机爆发时长
    "trig_hold_ms": 300,    # 扳机保持
    "trig_push": 1,         # 顶手层
    "trig_burst": 1,        # 爆发层
    "k5_min_iv": 0.08,      # k5 写最小间隔（DPC 节流）
    "rt_mode": "mirror",    # 右扳机 idle/mirror
}
RANGES = {
    "boost_x": (1.0, 4.0, 0.1, "转子增益 ×",
                "震动整体强弱。觉得震感轻→调大，太猛→调小"),
    "boost_add": (0, 120, 1, "非零地板",
                  "有信号时的最低力度。转子「想震但转不起来」→调大；一直嗡嗡不停→调小"),
    "hold_ms": (0, 500, 5, "保持 ms",
                "每个节拍后马达多转一会儿。感觉震动断断续续→调大；拖泥带水→调小"),
    "pcm_gain": (100, 200, 5, "软膝增益 %",
                 "安静声音的放大倍率。轻声细节震不到→调大；背景音也震→调小"),
    "threshold": (0, 10, 0.5, "激活阈值",
                  "多小的声音才算数（过滤沙沙底噪）。不该震的时候震→调大；轻的音乐没震→调小"),
    "strength": (20, 200, 5, "全局强度 %",
                 "总音量旋钮，整体缩放所有震动输出"),
}
TRIG_RANGES = {
    "trig_threshold": (0, 60, 2, "扳机门限",
                       "鼓点多大才触发扳机爆发。不触发→调小；乱触发→调大"),
    "trig_burst_ms": (80, 500, 20, "爆发时长 ms",
                      "每次鼓点打击持续多久。太短没感觉→调大；太长发糊→调小"),
    "trig_hold_ms": (100, 1000, 50, "静默保持 ms",
                     "音乐停后扳机效果保持多久才释放"),
    "k5_min_iv": (0.03, 0.2, 0.01, "k5 写间隔 s",
                  "⚠ 系统稳定性的总开关！k5 USB 驱动每次写卡内核 ~20ms（DPC），写太勤会把引擎"
                  "的写预算挤爆→周期性冻结。0.08=12.5写/s（实测稳定）；还冻→调大；想更跟手→调小（有风险）"),
}
CHECKS = [
    ("trig_burst", "扳机爆发层（鼓点打击 mode2）",
     "关=扳机只有恒定轻阻力。开=鼓点时短暂爆发（写入略多，DPC 压力略增）"),
    ("trig_push", "扳机顶手层（音乐响=持续阻力）",
     "关=扳机完全静态。一般保持开"),
]
RT_OPTIONS = ["idle", "mirror"]
RT_HINT = "右扳机：mirror=镜像左扳机（双手同震）；idle=右扳机无效果"

BTN_HINTS = {
    "motor_zero": "马达卡死狂转不停时按：立刻强制停止震动",
    "test_buzz": "发一次 0.5 秒最强震动，验证手柄通路是否正常",
    "reload": "卡死/没反应时按：约 2 分钟（设备稳定+引擎发现+重连）。期间按钮禁用，别连按；进度看下方日志",
    "recycle": "设备快速重连（约 30 秒）：引擎失联/会话假死时先试这个，不行再一键重载",
    "reset": "把上面所有参数恢复到调好的默认值",
}


def load_cfg():
    try:
        with open(CFG_PATH, "r", encoding="utf-8") as f:
            return {**DEFAULTS, **json.load(f)}
    except Exception:
        return dict(DEFAULTS)


def save_cfg(cfg):
    tmp = CFG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, CFG_PATH)


def engine_pid():
    """零子进程查引擎 PID。

    原实现每 2 秒起一次 PowerShell(Get-Process)，在 windowed 的 app.exe 里会
    不停弹控制台黑框（被当成「错误框」），且每次冷启动 PowerShell 约 0.2s。
    改用 Toolhelp32 纯 Win32 枚举：无子进程、无窗口、几乎零开销。
    """
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return ""
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            found = []
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                name = entry.szExeFile.lower()
                if "xhaptics" in name and "engine" in name:
                    found.append(str(entry.th32ProcessID))
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
            return ",".join(found)
        finally:
            k32.CloseHandle(snap)
    except Exception:
        return ""


def ps(cmd):
    """兼容保留：确需用 PowerShell 时也抑制控制台窗口"""
    return subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                          capture_output=True, text=True, timeout=30,
                          creationflags=NO_WINDOW).stdout.strip()


def latest_stats():
    """读 stats.log 尾部（服务端 20s 一条，冻结时 mtime 变老=链路信号）"""
    path = os.path.join(BASE, "stats.log")
    try:
        with open(path, "rb") as f:
            data = f.read()
        parts = data.split(b"] ")
        out = []
        for p in parts[-2:]:
            try:
                out.append(p.decode("utf-8", errors="replace").strip()[:170])
            except Exception:
                pass
        return "\n".join(out) if out else "(无数据)"
    except FileNotFoundError:
        return "(stats.log 不存在)"


class Panel:
    def __init__(self, recycler=None, reloader=None):
        # 冻结模式注入回调：recycler/reloader 为阻塞函数（exe 内部编排）；
        # 脚本模式 None → 子进程跑对应 .py
        self._recycler_cb = recycler
        self._reloader_cb = reloader
        self.cfg = load_cfg()
        self.root = tk.Tk()
        self.root.title("八爪鱼 k5 马达控制台 v2")
        self.root.geometry("600x980")
        self._build()
        threading.Thread(target=self._status_loop, daemon=True).start()

    def _build(self):
        frm = ttk.Frame(self.root, padding=8)
        frm.pack(fill=tk.BOTH, expand=True)

        # 状态区
        stf = ttk.LabelFrame(frm, text=" 实时状态（urb8ms/hw 飙高=内核卡顿；stats 长期不更新=会话冻）", padding=6)
        stf.pack(fill=tk.X)
        self.status_var = tk.StringVar(value="加载中…")
        tk.Label(stf, textvariable=self.status_var, anchor="w",
                 font=("Consolas", 8), justify=tk.LEFT).pack(fill=tk.X)

        hint_font = ("Microsoft YaHei UI", 8)
        hint_fg = "#999999"

        def add_slider(parent, key, lo, hi, step, label, hint):
            row = ttk.Frame(parent)
            row.pack(fill=tk.X, pady=2)
            tk.Label(row, text=label, width=12, anchor="w").pack(side=tk.LEFT)
            var = tk.DoubleVar(value=float(self.cfg[key]))
            self.sliders[key] = var
            val_label = tk.Label(row, width=8, anchor="e", text=str(self.cfg[key]))
            val_label.pack(side=tk.RIGHT)

            def on_move(v, k=key, vl=val_label):
                self.cfg[k] = round(float(v), 2)
                vl.config(text=str(self.cfg[k]))
                save_cfg(self.cfg)

            tk.Scale(row, from_=lo, to=hi, resolution=step, orient=tk.HORIZONTAL,
                     variable=var, command=on_move, length=300).pack(
                side=tk.LEFT, fill=tk.X, expand=True)
            tk.Label(parent, text=hint, font=hint_font, fg=hint_fg,
                     anchor="w").pack(fill=tk.X)

        # 转子参数区
        parf = ttk.LabelFrame(frm, text=" 握把转子（拖动即时生效，约 1s 服务端热加载）", padding=6)
        parf.pack(fill=tk.X, pady=4)
        self.sliders = {}
        for key, (lo, hi, step, label, hint) in RANGES.items():
            add_slider(parf, key, lo, hi, step, label, hint)

        # 扳机参数区
        trf = ttk.LabelFrame(frm, text=" 扳机力反馈（常态轻阻力 + 鼓点爆发）", padding=6)
        trf.pack(fill=tk.X, pady=4)
        for key, (lo, hi, step, label, hint) in TRIG_RANGES.items():
            add_slider(trf, key, lo, hi, step, label, hint)
        for key, label, hint in CHECKS:
            row = ttk.Frame(trf)
            row.pack(fill=tk.X, pady=1)
            var = tk.BooleanVar(value=bool(self.cfg.get(key, 1)))
            self.checks = getattr(self, "checks", {})
            self.checks[key] = var

            def on_toggle(k=key):
                self.cfg[k] = 1 if self.checks[k].get() else 0
                save_cfg(self.cfg)

            tk.Checkbutton(row, text=label, variable=var,
                           command=on_toggle).pack(side=tk.LEFT)
            tk.Label(trf, text=hint, font=hint_font, fg=hint_fg,
                     anchor="w").pack(fill=tk.X)

        # rt_mode 下拉
        row = ttk.Frame(trf)
        row.pack(fill=tk.X, pady=2)
        tk.Label(row, text="右扳机", width=12, anchor="w").pack(side=tk.LEFT)
        self.rt_var = tk.StringVar(value=str(self.cfg.get("rt_mode", "mirror")))
        ttk.Combobox(row, textvariable=self.rt_var, values=RT_OPTIONS,
                     width=10, state="readonly").pack(side=tk.LEFT)

        def on_rt(v):
            self.cfg["rt_mode"] = v
            save_cfg(self.cfg)

        self.rt_var.trace("w", lambda *_: on_rt(self.rt_var.get()))
        tk.Label(trf, text=RT_HINT, font=hint_font, fg=hint_fg,
                 anchor="w").pack(fill=tk.X)

        # 按钮区
        btnf = ttk.LabelFrame(frm, text=" 操作 ", padding=6)
        btnf.pack(fill=tk.X, pady=4)

        ttk.Button(btnf, text="🛑 马达归零",
                   command=self.motor_zero).pack(fill=tk.X, pady=2)
        tk.Label(btnf, text=BTN_HINTS["motor_zero"], font=hint_font, fg=hint_fg,
                 anchor="w").pack(fill=tk.X)
        ttk.Button(btnf, text="💥 测试强震 255 × 0.5s",
                   command=self.test_buzz).pack(fill=tk.X, pady=2)
        tk.Label(btnf, text=BTN_HINTS["test_buzz"], font=hint_font, fg=hint_fg,
                 anchor="w").pack(fill=tk.X)
        ttk.Button(btnf, text="🔌 设备快速重连（约 30s）",
                   command=self.recycle).pack(fill=tk.X, pady=2)
        tk.Label(btnf, text=BTN_HINTS["recycle"], font=hint_font, fg=hint_fg,
                 anchor="w").pack(fill=tk.X)
        self.reload_btn = ttk.Button(btnf, text="🔄 一键重载全链路（约 2 分钟）",
                                     command=self.reload_chain)
        self.reload_btn.pack(fill=tk.X, pady=2)
        tk.Label(btnf, text=BTN_HINTS["reload"], font=hint_font, fg=hint_fg,
                 anchor="w").pack(fill=tk.X)
        ttk.Button(btnf, text="↩ 恢复默认参数",
                   command=self.reset_defaults).pack(fill=tk.X, pady=2)
        tk.Label(btnf, text=BTN_HINTS["reset"], font=hint_font, fg=hint_fg,
                 anchor="w").pack(fill=tk.X)

        # 日志区
        logf = ttk.LabelFrame(frm, text=" 操作日志 ", padding=6)
        logf.pack(fill=tk.BOTH, expand=True)
        self.log = scrolledtext.ScrolledText(logf, height=8, font=("Consolas", 8))
        self.log.pack(fill=tk.BOTH, expand=True)

    def plog(self, msg):
        self.log.insert(tk.END, "[%s] %s\n" % (_now(), msg))
        self.log.see(tk.END)

    def motor_zero(self):
        def run():
            try:
                import hid
                for d in hid.enumerate(0x37D7, 0x2501):
                    if d.get("usage_page") == 0xFFA0:
                        dev = hid.device()
                        dev.open_path(d["path"])
                        dev.write([0x03, 0x5A, 0xA5, 0x12, 0x04, 0, 0])
                        dev.close()
                        self.plog("马达已归零")
                        return
                self.plog("未找到 k5")
            except Exception as e:
                self.plog("归零失败: %r" % e)
        threading.Thread(target=run, daemon=True).start()

    def test_buzz(self):
        def run():
            try:
                import hid, time
                for d in hid.enumerate(0x37D7, 0x2501):
                    if d.get("usage_page") == 0xFFA0:
                        dev = hid.device()
                        dev.open_path(d["path"])
                        dev.write([0x03, 0x5A, 0xA5, 0x12, 0x04, 255, 255])
                        time.sleep(0.5)
                        dev.write([0x03, 0x5A, 0xA5, 0x12, 0x04, 0, 0])
                        dev.close()
                        self.plog("测试强震完成")
                        return
                self.plog("未找到 k5")
            except Exception as e:
                self.plog("测试失败: %r" % e)
        threading.Thread(target=run, daemon=True).start()

    def recycle(self):
        """设备快速重连（quick_cycle）：引擎失联/会话假死的第一选择"""
        if getattr(self, "_recycling", False):
            return
        self._recycling = True
        if self._recycler_cb is not None:
            def run():
                self.plog("设备快速重连开始（约 30 秒）…")
                try:
                    self._recycler_cb()
                    self.plog("✅ 重连完成，等会话点火（音乐在放就会自动恢复）")
                except Exception as e:
                    self.plog("❌ 重连异常: %r" % e)
                finally:
                    self._recycling = False
            threading.Thread(target=run, daemon=True).start()
            return

        def run():
            self.plog("设备快速重连开始（约 30 秒）…")
            try:
                p = subprocess.run(
                    [sys.executable, "-I", os.path.join(BASE, "quick_cycle.py")],
                    capture_output=True, text=True, errors="replace",
                    cwd=BASE, timeout=120,
                    creationflags=NO_WINDOW)
                for line in (p.stdout or "").splitlines():
                    if line.strip():
                        self.plog(line.strip()[:120])
                self.plog("✅ 重连完成，等会话点火（音乐在放就会自动恢复）")
            except Exception as e:
                self.plog("❌ 重连异常: %r" % e)
            finally:
                self._recycling = False
        threading.Thread(target=run, daemon=True).start()

    def reload_chain(self):
        # 防连按：重载约 2 分钟，期间界面必须持续反馈，且绝不能并发
        if getattr(self, "_reloading", False):
            self.plog("重载正在进行中，请等它跑完（约 2 分钟）")
            return
        self._reloading = True
        self.reload_btn.config(state=tk.DISABLED, text="⏳ 重载中…约 2 分钟")

        if self._reloader_cb is not None:
            def run():
                self.plog("一键重载开始（约 2 分钟，期间别关控制台 / 别连按）…")
                try:
                    self._reloader_cb()
                    self.plog("✅ 重载完成，等几秒让会话点火")
                except Exception as e:
                    self.plog("❌ 重载异常: %r" % e)
                finally:
                    self._reloading = False
                    self.reload_btn.config(state=tk.NORMAL, text="🔄 一键重载全链路（约 2 分钟）")
            threading.Thread(target=run, daemon=True).start()
            return

        def run():
            self.plog("一键重载开始（约 2 分钟，期间别关控制台 / 别连按）…")
            p = None
            timer = None
            try:
                p = subprocess.Popen(
                    [sys.executable, "-I", os.path.join(BASE, "reload_chain.py")],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, errors="replace", cwd=BASE, bufsize=1,
                    creationflags=NO_WINDOW)

                def _kill():
                    if p.poll() is None:
                        p.kill()
                        self.plog("❌ 重载超过 5 分钟，已强制终止")

                timer = threading.Timer(300, _kill)
                timer.daemon = True
                timer.start()
                for line in p.stdout:          # 实时逐行显示进度
                    line = line.rstrip()
                    if line:
                        self.plog(line)
                rc = p.wait()
                if rc == 0:
                    self.plog("✅ 重载完成，等几秒让会话点火")
                else:
                    self.plog("❌ 重载失败 rc=%d" % rc)
            except Exception as e:
                self.plog("❌ 重载异常: %r" % e)
            finally:
                if timer is not None:
                    timer.cancel()
                self._reloading = False
                self.reload_btn.config(state=tk.NORMAL, text="🔄 一键重载全链路（约 2 分钟）")
        threading.Thread(target=run, daemon=True).start()

    def reset_defaults(self):
        self.cfg = dict(DEFAULTS)
        save_cfg(self.cfg)
        for k, var in self.sliders.items():
            var.set(self.cfg[k])
        for k, var in getattr(self, "checks", {}).items():
            var.set(bool(self.cfg.get(k, 1)))
        self.rt_var.set(self.cfg.get("rt_mode", "mirror"))
        self.plog("参数已恢复默认")

    def _status_loop(self):
        while True:
            try:
                eng = engine_pid()
                stats = latest_stats()
                age = 9999
                try:
                    import time as _t
                    age = _t.time() - os.path.getmtime(os.path.join(BASE, "stats.log"))
                except OSError:
                    pass
                state = "✅流正常" if age < 40 else "⚠疑似冻结(age=%.0fs)" % age
                txt = "引擎PID: %s | 会话: %s\n%s" % (eng or "未运行!", state, stats)
                self.root.after(0, lambda t=txt: self.status_var.set(t))
            except Exception:
                pass
            import time
            time.sleep(2)

    def run(self):
        self.root.mainloop()


def _now():
    import time
    return time.strftime("%H:%M:%S")


if __name__ == "__main__":
    Panel().run()
