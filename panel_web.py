# panel_web.py — X-Haptic Bridge Toolkit dashboard (WebView2 + local HTML/CSS/JS)
#
# Division of labour: this file moves state and commands between the page and
# the backend (toolkit/*). It never talks to devices directly; device work goes
# through BridgeService, exactly like the original recycler/reloader callbacks.
#
# Polling budget: the page asks for a cheap cached snapshot about once per
# second. Expensive work (requirement scans, diagnostics, controller scans,
# installs) runs in background threads and is fetched as results.
import collections
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_wave  # noqa: E402

from toolkit import (APP_NAME, APP_SUBTITLE, VERSION, autostart, config, diagnostics, errors,  # noqa: E402
                     installer, logs, paths, requirements, settings, uninstall, updater, winapi, xinput)

BASE = paths.app_dir()
CFG_PATH = config.cfg_path()
STATS = os.path.join(BASE, "stats.log")
PROBE = os.path.join(BASE, "k5_probe.log")
MUTE = os.path.join(BASE, "mute.flag")   # server checks once per second: present = muted
CMD = os.path.join(BASE, "cmd.txt")      # server checks every 0.5 s: consumed then deleted
WINDOW_TITLE = "X-Haptic Bridge Toolkit"
ALLOWED_URLS = (
    "https://github.com/vadimgrn/usbip-win2",
    "https://space_station.flydigi.com/",
    "https://developer.microsoft.com/microsoft-edge/webview2/",
    "https://github.com/rezytijo/flydigi-xhaptics-bridge-english",
)


def _ok(message="", **kw):
    d = {"ok": True, "message": message}
    d.update(kw)
    return d


def _fail(err, context=""):
    f = errors.friendly(err, context)
    return {"ok": False, "message": f["message"], "error": f}


# ---------------------------------------------------------------------------
# Engine diagnostics API (Flydigi's own runtime inspection, 15 s cache)
# ---------------------------------------------------------------------------
import re as _re  # noqa: E402
import urllib.request as _ureq  # noqa: E402

_ORIGIN = "http://127.0.0.1:18757"
_ENG = {"d": None, "t": 0.0, "prev_frames": None, "prev_t": None, "fps": "—", "wf": None, "lock": threading.Lock()}


def _engine_fetch():
    html = _ureq.urlopen(_ureq.Request(_ORIGIN + "/diagnostics/"), timeout=8).read().decode("utf-8", "replace")
    m = _re.search(r'name="gpa6-ui-token" content="([^"]+)"', html)
    if not m:
        raise RuntimeError("no ui-token on page")
    req = _ureq.Request(_ORIGIN + "/api/engine/version", headers={
        "X-Engine-UI-Token": m.group(1), "X-Engine-UI-Path": "/diagnostics/"})
    at = json.loads(_ureq.urlopen(req, timeout=8).read()).get("accessToken")
    if not at:
        raise RuntimeError("no accessToken")
    req = _ureq.Request(_ORIGIN + "/api/diagnostics/runtime-inspection", headers={"Authorization": "Bearer " + at})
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
                _ENG["d"], _ENG["t"] = None, now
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
        return {"dev": dev.get("state") or "—", "sess": sess.get("state") or "—", "hid": 1 if hid.get("connected") else 0,
                "fps": _ENG["fps"], "wf": _ENG["wf"] if _ENG["wf"] is not None else "—", "err": err,
                "out": "run" if out.get("running") else "stop"}


def _tail_json(path, max_bytes=4000):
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


def _budget_per_s():
    cfg, _ = config.load_cfg()
    try:
        iv = float((cfg or {}).get("k5_min_iv", 0.08) or 0.08)
    except Exception:
        iv = 0.08
    return round(1.0 / max(0.02, iv), 1)


# ---------------------------------------------------------------------------
# Background task runner: one running instance per name, result cached
# ---------------------------------------------------------------------------
class _Tasks(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.running = set()
        self.results = {}

    def run(self, name, fn):
        with self.lock:
            if name in self.running:
                return False
            self.running.add(name)

        def work():
            try:
                res = {"ok": True, "data": fn(), "at": time.time()}
            except Exception as e:
                logs.logger().exception("task %s failed", name)
                res = {"ok": False, "error": errors.friendly(e), "at": time.time()}
            with self.lock:
                self.results[name] = res
                self.running.discard(name)
        threading.Thread(target=work, name="task-" + name, daemon=True).start()
        return True

    def get(self, name):
        with self.lock:
            r = dict(self.results.get(name) or {})
            r["busy"] = name in self.running
        return r


class Api:
    """Methods callable from JavaScript as window.pywebview.api.<name>()."""

    def __init__(self, service=None, notifier=None, issues=None, args=None):
        self._service = service
        self._notifier = notifier
        self._args = args
        self._window = None
        self._tray = None
        self._exiting = False
        self._tasks = _Tasks()
        self._updater = updater.Updater()
        self._log = collections.deque(maxlen=120)
        self._wsamples = collections.deque(maxlen=40)
        self._last_frames = None
        self._last_mode = "steady"
        self._reader = logs.LogReader()
        self._log_entries = collections.deque(maxlen=3000)
        self._install = None
        self._uninstall = None
        self._ctrl_last = {}
        for m in (issues or []):
            self.plog(m)

    # ------------------------------------------------------------- basics
    def plog(self, msg):
        self._log.append("[%s] %s" % (time.strftime("%H:%M:%S"), msg))

    def app_info(self):
        prefs = settings.load()
        return {
            "name": APP_NAME, "subtitle": APP_SUBTITLE, "version": VERSION, "admin": winapi.is_admin(),
            "frozen": paths.frozen(), "installed": paths.is_installed_copy(), "app_dir": paths.app_dir(),
            "settings": prefs, "page": (self._args.page if self._args else "") or "",
            "issues": list(self._log),
        }

    def settings_get(self):
        return settings.load()

    def settings_set(self, patch):
        try:
            saved = settings.update(patch or {})
            if "theme" in (patch or {}):
                _dark_titlebar(WINDOW_TITLE, timeout=1.0, dark=saved.get("theme") == "dark")
            return _ok("Settings saved", settings=saved)
        except Exception as e:
            return _fail(e)

    def open_url(self, url):
        if not any(str(url).startswith(u) for u in ALLOWED_URLS):
            return {"ok": False, "message": "Blocked link"}
        winapi.open_path(url)
        return _ok()

    def open_sound_settings(self):
        winapi.open_path("ms-settings:sound")
        return _ok()

    # ------------------------------------------------------------- updates
    def _update_badge(self):
        info = self._updater.snapshot().get("info") or {}
        return {"available": bool(info.get("available")), "latest": info.get("latest")}

    def auto_update_check(self, force=False):
        """Startup / periodic check (respects the setting); notifies once per version."""
        if not force and not settings.load().get("check_updates", True):
            return False

        def on_new(info):
            msg = "Version %s is available. Open Settings to update." % info.get("latest")
            self.plog(msg)
            if self._tray is not None:
                try:
                    self._tray.notify(APP_NAME, msg)
                except Exception:
                    pass
        return self._updater.check_async(force=force, on_new=on_new)

    def update_check(self):
        self.auto_update_check(force=True)
        return _ok("Checking for updates…")

    def update_status(self):
        return self._updater.snapshot()

    def update_download(self):
        ok, msg = self._updater.download_async()
        return {"ok": ok, "message": msg}

    def update_install(self):
        restart = bool(self._service and self._service.state == "running")
        ok, msg = self._updater.launch_installer(
            restart_bridge=restart, starter=lambda p, a: _start_setup(p, a))
        if ok:
            logs.logger().info("update: installer started (%s), exiting", msg)
            self.app_exit()
        return {"ok": ok, "message": msg}

    def update_open_page(self):
        info = self._updater.snapshot().get("info") or {}
        url = info.get("url") or updater.RELEASES_PAGE
        if not url.startswith(updater.RELEASES_PAGE.rsplit("/releases", 1)[0]):
            url = updater.RELEASES_PAGE
        winapi.open_path(url)
        return _ok()

    # ------------------------------------------------------------- window
    def window_hide(self):
        if self._window:
            self._window.hide()
        return _ok()

    def window_minimize(self):
        if self._window:
            self._window.minimize()
        return _ok()

    def app_exit(self):
        """Exit completely: stop the bridge, remove the tray icon, close."""
        self._exiting = True
        threading.Thread(target=self._do_exit, daemon=True).start()
        return _ok("Exiting…")

    def _do_exit(self):
        try:
            if self._service:
                self._service.stop(wait=True, quiet=True)
        finally:
            if self._tray:
                self._tray.stop()
            if self._window:
                self._window.destroy()

    def relaunch_admin(self, page="", then=""):
        """Restart elevated (UAC). The new instance waits for this one to exit."""
        if winapi.is_admin():
            return _ok("Already running as administrator")
        cmd = paths.gui_command("--elevated")
        if page:
            cmd += ["--page", str(page)]
        if then == "start":
            cmd.append("--start")
        exe, params = cmd[0], " ".join('"%s"' % a if " " in a else a for a in cmd[1:])
        if not winapi.shell_execute(exe, params, verb="runas", cwd=paths.app_dir()):
            return {"ok": False, "message": "The administrator request was cancelled."}
        self.app_exit()
        return _ok("Restarting as administrator…")

    def reboot_windows(self):
        rc, out = winapi.run_hidden(["shutdown.exe", "/r", "/t", "15", "/c",
                                     "X-Haptic Bridge Toolkit: restarting to finish driver installation"], timeout=15)
        return _ok("Windows restarts in 15 seconds") if rc == 0 else {"ok": False, "message": out.strip()}

    # ------------------------------------------------------------ overview
    def overview(self):
        s = self._service.snapshot() if self._service else {"state": "stopped"}
        req = self._tasks.get("requirements")
        if not req.get("data") and not req.get("busy"):
            self.requirements_scan()
        cfg = config.load_cfg()[0] or {}
        rdata = requirements.refresh_controller(req.get("data"), cfg) or {}
        slot = xinput.effective_slot(cfg)
        ctrl = xinput.state_dict(slot) if slot in (0, 1, 2, 3) else {"connected": False}
        self._watch_controller(slot, ctrl.get("connected"))
        frames = s.get("frames") or {}
        engine_on = bool(s.get("engine_pids"))
        running = s.get("state") == "running"
        stages, audio_hint = pipeline_stages(s, frames, engine_on, running, os.path.exists(MUTE),
                                             slot, bool(ctrl.get("connected")))
        if s.get("state") in ("starting", "stopping"):
            primary = s["state"]
        elif running:
            primary = "stop"
        elif rdata.get("reboot_required"):
            primary = "reboot"
        elif rdata and not rdata.get("ready"):
            primary = "fix"
        else:
            primary = "start"
        return {
            "bridge": s, "primary": primary, "stages": stages, "muted": os.path.exists(MUTE),
            "audio_hint": audio_hint,
            "requirements": {"ready": rdata.get("ready"), "blocking": rdata.get("blocking"),
                             "warnings": rdata.get("warnings"), "busy": req.get("busy"),
                             "reboot_required": rdata.get("reboot_required"),
                             "usbip": next((i for i in rdata.get("items", []) if i["id"] == "usbip_win2"), None),
                             "driver": next((i for i in rdata.get("items", []) if i["id"] == "usbip_driver"), None),
                             "engine": next((i for i in rdata.get("items", []) if i["id"] == "engine"), None)},
            "controller": {"slot": slot, "connected": bool(ctrl.get("connected")),
                           "selected": requirements.controller_selected(cfg)},
            "admin": winapi.is_admin(), "verified": autostart.is_verified(),
            "update": self._update_badge(),
        }

    def _watch_controller(self, slot, connected):
        if slot not in (0, 1, 2, 3) or not self._notifier:
            return
        prev = self._ctrl_last.get(slot)
        self._ctrl_last[slot] = connected
        if prev is None or prev == connected:
            return
        if connected:
            self._notifier.notify("controller_connected", "Controller connected", "XInput slot %d is connected." % slot)
        else:
            self._notifier.notify("controller_disconnected", "Controller disconnected",
                                  "XInput slot %d was disconnected." % slot)

    # -------------------------------------------------------- requirements
    def requirements_scan(self):
        started = self._tasks.run("requirements", requirements.scan)
        return _ok("Scanning…" if started else "A scan is already running")

    def requirements_result(self):
        r = self._tasks.get("requirements")
        if r.get("data"):
            requirements.refresh_controller(r["data"], config.load_cfg()[0] or {})
            r["data"]["fixable"] = requirements.fixable(r["data"]["items"])
        return r

    # ------------------------------------------------------------- install
    def install_start(self, only=None):
        if not winapi.is_admin():
            return {"ok": False, "message": "Administrator rights are required.", "needs_admin": True}
        if self._install and self._install.running():
            return {"ok": False, "message": "Installation is already running."}
        if self._service and self._service.state in ("running", "starting"):
            return {"ok": False, "message": "Stop the bridge before installing or repairing components."}
        self._install = installer.InstallJob(only=only or None)
        self._install._rescanned = False
        self._install.start()
        return _ok("Installation started")

    def install_status(self):
        if not self._install:
            return {"state": "idle"}
        snap = self._install.snapshot()
        if snap["state"] in ("done", "failed", "cancelled") and not getattr(self._install, "_rescanned", False):
            self._install._rescanned = True
            self.requirements_scan()
            if snap["reboot_required"] and self._notifier:
                self._notifier.notify("restart_required", "Restart required",
                                      "Restart Windows to finish installing the USB/IP driver.")
        return snap

    def install_cancel(self):
        if not self._install:
            return {"ok": False, "message": "Nothing to cancel."}
        ok, msg = self._install.cancel()
        return {"ok": ok, "message": msg}

    # -------------------------------------------------------------- bridge
    def bridge_start(self):
        ok, msg = self._service.start(source="manual")
        return {"ok": ok, "message": msg}

    def bridge_stop(self):
        ok, msg = self._service.stop(wait=False)
        return {"ok": ok, "message": msg}

    def bridge_restart(self):
        ok, msg = self._service.restart()
        return {"ok": ok, "message": msg}

    def bridge_status(self):
        s = self._service.snapshot()
        s["verified"] = autostart.is_verified()
        return s

    def confirm_working(self, works):
        if not works:
            autostart.clear_verified()
            return _ok("Validation cleared. Open Diagnostics for troubleshooting.")
        s = self._service.snapshot(light=True)
        if s.get("state") != "running" or not s.get("virtual_ok"):
            return {"ok": False, "message": "Start the bridge and play some audio first."}
        try:
            autostart.mark_verified()
        except Exception as e:
            return _fail(e)
        return _ok("Manual validation recorded. Automatic startup can now be enabled.")

    def bridge_reload(self):
        def run():
            try:
                self.plog("Full chain reload started")
                self._service.reload_inline()
                self.plog("Full chain reload finished")
            except Exception as e:
                self.plog("Reload failed: %r" % (e,))
        threading.Thread(target=run, daemon=True).start()
        return _ok("Reload started")

    # ---------------------------------------------------------- controllers
    def controllers_scan(self):
        cfg = config.load_cfg()[0] or {}
        sel = xinput.effective_slot(cfg)
        return {"available": xinput.available(), "dll": xinput.dll_name(),
                "controllers": xinput.scan(measure_rate=True, selected=sel), "selected": sel,
                "backend": str(cfg.get("output_backend", "k5")).lower(),
                "bridge_running": self._service.state == "running"}

    def controller_poll_rate(self, slot, seconds=3.0):
        return xinput.measure_poll_rate(int(slot), min(6.0, max(1.0, float(seconds))))

    def circularity(self, action="get", slot=-1):
        c = xinput.CIRCULARITY
        if action == "start":
            c.start(int(slot))
        elif action == "stop":
            c.stop()
        elif action == "reset":
            c.reset()
        return c.snapshot()

    def controllers_live(self):
        return [xinput.state_dict(i) for i in range(4)]

    def controller_test(self, slot, which="both"):
        lvl = {"left": (0.45, 0.0), "right": (0.0, 0.45), "both": (0.45, 0.45)}.get(which, (0.45, 0.45))
        ok, msg = xinput.vibrate(int(slot), lvl[0], lvl[1], 600)
        return {"ok": ok, "message": msg + (". Confirm that you felt the vibration." if ok else "")}

    def mirror_get(self):
        cfg = config.load_cfg()[0] or {}
        return {"on": bool(cfg.get("input_bridge", 0))}

    def mirror_set(self, on):
        """Mirror the chosen physical controller's input into the virtual APEX 6 Pro
        (input_bridge, hot-reloaded by the server)."""
        try:
            config.set_keys({"input_bridge": 1 if on else 0})
        except Exception as e:
            return _fail(e)
        return _ok("Controller input is mirrored to the virtual APEX 6 Pro" if on else "Input mirroring is off")

    def controller_select(self, slot):
        try:
            config.set_slot(int(slot))
            if config.haptics_view()["backend"] != "xinput":
                config.set_backend("xinput")
            autostart.clear_verified()
        except Exception as e:
            return _fail(e)
        running = self._service.state == "running"
        return _ok("Output controller set to slot %d. The bridge follows this controller even if its slot "
                   "number changes." % int(slot), restart_needed=False)

    # ------------------------------------------------------------- haptics
    def haptics_get(self):
        v = config.haptics_view()
        v["muted"] = os.path.exists(MUTE)
        v["presets"] = config.PRESETS
        return v

    def haptics_set(self, key, value):
        if key not in config.BASIC_SPEC:
            return {"ok": False, "message": "Unsupported setting"}
        try:
            v = config.clamp_basic(key, value)
            config.set_keys({key: v})
            return _ok("%s = %s" % (key, v), value=v, view=config.haptics_view())
        except Exception as e:
            return _fail(e)

    def haptics_apply(self, values):
        try:
            patch = {k: config.clamp_basic(k, v) for k, v in (values or {}).items() if k in config.BASIC_SPEC}
            config.set_keys(patch)
            return _ok("Applied (takes effect in about 1 second)", view=config.haptics_view())
        except Exception as e:
            return _fail(e)

    def haptics_preset(self, name):
        try:
            config.apply_preset(name)
            return _ok("Preset applied", view=config.haptics_view())
        except Exception as e:
            return _fail(e)

    def haptics_reset(self):
        try:
            config.reset_to_defaults()
            return _ok("Defaults restored", view=config.haptics_view())
        except Exception as e:
            return _fail(e)

    def set_backend(self, backend):
        try:
            config.set_backend(backend)
            autostart.clear_verified()
        except Exception as e:
            return _fail(e)
        running = self._service.state == "running"
        return _ok("Output backend set to %s.%s" % (backend, " Restart the bridge to apply." if running else ""),
                   restart_needed=running)

    def _dialog(self, kind, name=""):
        import webview
        if not self._window:
            return None
        if kind == "save_txt":
            r = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name,
                                                file_types=("Text (*.txt)", "All files (*.*)"))
        elif kind == "save":
            r = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name,
                                                file_types=("Configuration (*.json)", "Text (*.txt)", "All files (*.*)"))
        else:
            r = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=("Configuration (*.json)",))
        if not r:
            return None
        return r if isinstance(r, str) else r[0]

    def haptics_export(self):
        p = self._dialog("save", "x-haptic-config.json")
        if not p:
            return {"ok": False, "message": "Cancelled"}
        try:
            config.export_to(p)
            return _ok("Exported to %s" % p)
        except Exception as e:
            return _fail(e)

    def haptics_import(self):
        p = self._dialog("open")
        if not p:
            return {"ok": False, "message": "Cancelled"}
        try:
            r = config.import_from(p)
            msg = "Imported %d setting(s)" % r["accepted"]
            if r["rejected"]:
                msg += "; ignored %d unknown or invalid" % len(r["rejected"])
            return _ok(msg, view=config.haptics_view())
        except Exception as e:
            return _fail(e)

    # ----------------------------------------------------------- autostart
    def autostart_status(self):
        started = self._tasks.run("autostart", autostart.query)
        r = self._tasks.get("autostart")
        r["refreshing"] = started or r.get("busy")
        return r

    def autostart_enable(self, delay_s=20, secure=False):
        if not winapi.is_admin():
            return {"ok": False, "message": "Administrator rights are required.", "needs_admin": True}
        try:
            if not paths.is_installed_copy() and autostart.folder_user_writable(paths.app_dir()):
                if not secure:
                    return {"ok": False, "needs_secure": True, "folder": paths.app_dir(),
                            "message": "This portable folder can be modified by standard users. It must be secured "
                                       "before an elevated startup task may run from it."}
                autostart.secure_folder(paths.app_dir())
            autostart.enable(delay_s)
            self._tasks.run("autostart", autostart.query)
            return _ok("Automatic startup enabled")
        except Exception as e:
            return _fail(e)

    def autostart_disable(self):
        try:
            autostart.disable()
            self._tasks.run("autostart", autostart.query)
            return _ok("Automatic startup disabled")
        except Exception as e:
            return _fail(e)

    # --------------------------------------------------------- diagnostics
    def diagnostics_run(self):
        snap = self._service.snapshot(light=True) if self._service else None
        started = self._tasks.run("diagnostics", lambda: diagnostics.run_full(snap))
        return _ok("Running diagnostics…" if started else "Diagnostics already running")

    def diagnostics_result(self):
        return self._tasks.get("diagnostics")

    def diagnostics_copy(self):
        r = self._tasks.get("diagnostics").get("data")
        if not r:
            return {"ok": False, "message": "Run diagnostics first."}
        return _ok("Copied to clipboard") if winapi.set_clipboard(diagnostics.to_text(r)) else \
            {"ok": False, "message": "Clipboard is busy; try again."}

    def diagnostics_export(self):
        r = self._tasks.get("diagnostics").get("data")
        if not r:
            return {"ok": False, "message": "Run diagnostics first."}
        p = self._dialog("save", "x-haptic-diagnostics-%s.txt" % time.strftime("%Y%m%d-%H%M%S"))
        if not p:
            return {"ok": False, "message": "Cancelled"}
        try:
            diagnostics.save_report(r, p)
            return _ok("Report saved to %s" % p)
        except Exception as e:
            return _fail(e)

    # ------------------------------------------------------------ clipboard
    def copy_text(self, text):
        """Copy arbitrary UI text (log lines, error details) to the clipboard."""
        text = str(text or "")
        if not text.strip():
            return {"ok": False, "message": "Nothing to copy."}
        text = text[-2000000:].replace("\r\n", "\n").replace("\n", "\r\n")
        if winapi.set_clipboard(text):
            return _ok("Copied to clipboard")
        return {"ok": False, "message": "Clipboard is busy; try again."}

    def save_text(self, text, name="x-haptic-logs.txt"):
        text = str(text or "")
        if not text.strip():
            return {"ok": False, "message": "Nothing to save."}
        p = self._dialog("save_txt", name)
        if not p:
            return {"ok": False, "message": "Cancelled"}
        try:
            with open(p, "w", encoding="utf-8-sig", newline="\r\n") as f:
                f.write(text)
            return _ok("Saved to %s" % p)
        except Exception as e:
            return _fail(e)

    def cleanup_ghost_devices(self):
        """Remove disconnected device entries of the virtual APEX 6 Pro (admin)."""
        from toolkit.bridge import ghost_virtual_nodes
        n = len(ghost_virtual_nodes())
        if not n:
            return _ok("No unused virtual device entries found.")
        if not winapi.is_admin():
            return {"ok": False, "message": "Administrator rights are required.", "needs_admin": True}
        removed = self._service.remove_stale_node() if self._service else 0
        return _ok("Removed %d of %d unused virtual APEX 6 Pro device entries." % (removed, n))

    def open_log_folder(self):
        winapi.open_path(paths.app_dir())
        return _ok()

    def logs_poll(self, reset=False):
        lang = settings.load().get("language", "en")
        if reset:
            self._reader = logs.LogReader()
            self._log_entries.clear()
        new = self._reader.poll(lang)
        self._log_entries.extend(new)
        return {"entries": new if not reset else list(self._log_entries), "reset": bool(reset)}

    def logs_clear(self):
        n = logs.clear_logs()
        self._reader = logs.LogReader()
        self._log_entries.clear()
        return _ok("Cleared %d log file(s)" % n)

    # ----------------------------------------------------------- uninstall
    def uninstall_components(self):
        started = self._tasks.run("uninstall_components", uninstall.components)
        r = self._tasks.get("uninstall_components")
        r["refreshing"] = started or r.get("busy")
        return r

    def uninstall_start(self, ids):
        if not winapi.is_admin():
            return {"ok": False, "message": "Administrator rights are required.", "needs_admin": True}
        if self._uninstall and self._uninstall.running():
            return {"ok": False, "message": "Uninstall is already running."}
        stop = (lambda: self._service.stop(wait=True, quiet=True)) if self._service else None
        self._uninstall = uninstall.UninstallJob(ids or [], stop)
        self._uninstall.start()
        return _ok("Uninstall started")

    def uninstall_status(self):
        return self._uninstall.snapshot() if self._uninstall else {"state": "idle"}

    def uninstall_finish(self):
        """Hand over to the Inno Setup uninstaller (if selected) and exit."""
        job = self._uninstall
        if job and job.launch_app_uninstaller:
            exe = uninstall.app_uninstaller()
            if exe:
                winapi.shell_execute(exe, "", cwd=os.path.dirname(exe))
        self.app_exit()
        return _ok()

    # ======================================================================
    # Live monitor + advanced tuning (original panel functionality)
    # ======================================================================
    def cfg(self):
        cfg, _ = config.load_cfg()
        return cfg or {}

    SPEC = {
        "threshold": (0, 20, True), "strength": (0, 200, False), "boost_x": (0.5, 4.0, True),
        "boost_add": (0, 200, False), "k5_rotor_gain": (0, 1, False), "k5_pcen": (0, 1, False),
        "k5_floor": (0, 254, False), "k5_gamma": (0.1, 2.0, True), "k5_knee": (50, 254, False),
        "hold_ms": (0, 400, False), "pcm_gain": (100, 200, False), "k5_min_iv": (0.03, 0.20, True),
        "k5_hard_iv": (0.02, 0.08, True), "k5_jump_bypass": (0, 255, False),
        "k5_jump_bypass_merged": (10, 255, False), "k5_transient_k": (0.5, 8.0, True),
        "k5_transient_floor": (0, 30, False), "k5_ema_alpha": (0.005, 0.5, True),
        "k5_transient_hold_ms": (0, 400, False), "k5_dead_attack": (0, 60, False),
        "k5_dead_release": (0, 80, False), "k5_max_hold_ms": (50, 600, False), "k5_tok_cap": (0.2, 2.0, True),
        "k5_refresh_ms": (10, 400, False), "tr_enable": (0, 1, False), "tr_p2_max": (60, 255, False),
        "tr_head_ms": (5, 80, False), "tr_lockout_ms": (20, 250, False), "tr_body_hold_ms": (0, 400, False),
        "tr_release_ms": (60, 500, False), "tr_p3_min": (20, 120, False), "tr_p3_max": (20, 120, False),
        "tr_head_floor": (0, 120, False), "tf_enable": (0, 1, False), "tf_max": (20, 255, False),
        "tf_base": (1, 60, False), "tf_attack_ms": (1, 80, False), "tf_release_ms": (20, 600, False),
        "trig_burst": (0, 1, False), "trig_threshold": (0, 80, False), "trig_burst_ms": (60, 400, False),
        "xi_left_gain": (0, 200, False), "xi_right_gain": (0, 200, False), "engine_wave": (0, 1, False),
    }

    def set_cfg(self, key, value):
        """Whitelisted numeric keys only; values are clamped, not rejected."""
        if key not in self.SPEC:
            return {"ok": False, "message": "Unsupported parameter"}
        lo, hi, is_float = self.SPEC[key]
        try:
            v = float(value) if is_float else int(round(float(value)))
        except Exception:
            return {"ok": False, "message": "Value must be a number"}
        v = max(lo, min(hi, v))
        if is_float:
            v = round(v, 3)
        try:
            config.set_keys({key: v})
            self.plog("%s = %s (hot reload ~1 s)" % (key, v))
            return {"ok": True, "message": "%s set to %s" % (key, v)}
        except Exception as e:
            self.plog("Writing configuration failed: %r" % (e,))
            return _fail(e)

    def engine_wave(self, channels=None):
        try:
            return engine_wave.snapshot(channels=channels)
        except Exception as e:
            return {"ok": False, "status": "err: %s" % e, "channels": {}}

    def set_mute(self, on):
        try:
            if on:
                with open(MUTE, "w", encoding="utf-8") as f:
                    f.write(str(int(time.time())))
                self.plog("Haptics paused (motors zeroed, triggers released)")
                return _ok("Haptics paused: audio keeps playing without vibration")
            if os.path.exists(MUTE):
                os.remove(MUTE)
            self.plog("Haptics resumed")
            return _ok("Haptics resumed")
        except Exception as e:
            return _fail(e)

    def muted(self):
        return os.path.exists(MUTE)

    def action(self, name):
        if name in ("zero", "test"):
            try:
                with open(CMD, "w", encoding="utf-8") as f:
                    f.write("zero" if name == "zero" else "buzz")
                self.plog("Motors zeroed" if name == "zero" else "Test buzz 255 (auto zero after ~2 s)")
                return _ok("Command sent")
            except Exception as e:
                return _fail(e)
        if name == "recycle":
            def run():
                try:
                    self.plog("Quick re-attach started")
                    self._service.quick_cycle()
                    self.plog("Quick re-attach finished")
                except Exception as e:
                    self.plog("Quick re-attach failed: %r" % (e,))
            threading.Thread(target=run, daemon=True).start()
            return _ok("Started; progress appears in the log")
        if name == "reload":
            return self.bridge_reload()
        return {"ok": False, "message": "Unknown action"}

    def state(self):
        """Live monitor snapshot (envelope, write rate, engine health)."""
        probe = _tail_json(PROBE) or {}
        stats = logs.last_line(STATS)
        writes = probe.get("writes") or 0
        now = time.time()
        self._wsamples.append((now, writes))
        while len(self._wsamples) > 2 and now - self._wsamples[0][0] > 3.0:
            self._wsamples.popleft()
        w_per_s = 0.0
        if len(self._wsamples) >= 2:
            base_t, base_w = self._wsamples[0]
            for t, w in self._wsamples:
                if now - t <= 1.0:
                    break
                base_t, base_w = t, w
            span = now - base_t
            if span >= 0.5:
                w_per_s = max(0.0, (writes - base_w) / span)
        ch = probe.get("level") or [0, 0]
        tm = probe.get("trig_mode")
        if tm is not None:
            self._last_mode = "impact" if int(tm) == 2 else ("steady" if int(tm) == 1 else "release")
        frames = 0
        if "frames=" in stats:
            try:
                frames = int(stats.split("frames=")[1].split()[0])
            except Exception:
                frames = 0
        if frames and self._last_frames is not None and frames > self._last_frames:
            handshake = "streaming"
        elif frames:
            handshake = "silent"
        else:
            handshake = "waiting"
        self._last_frames = frames
        fa = self._service.frame_activity() if self._service else {}
        return {
            "seq": writes, "channels": [probe.get("trig_level") or 0, ch[0], ch[1]],
            "writes_per_s": round(w_per_s, 1), "budget_per_s": _budget_per_s(),
            "fails": probe.get("fail", 0), "avg_ms": probe.get("avg_ms", 0.0),
            "handshake": handshake, "trig_mode": self._last_mode,
            "status_line": fa.get("summary") or "", "engine": _engine_cached(),
            "muted": self.muted(), "log": list(self._log)[-60:],
        }


# ---------------------------------------------------------------------------
# Window / tray glue
# ---------------------------------------------------------------------------
def _dark_titlebar(title, timeout=8.0, dark=True):
    """Match the DWM title bar to the theme (WebView2 only paints the client area)."""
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
                dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr, ctypes.byref(val), ctypes.sizeof(val))
        except Exception:
            pass
    threading.Thread(target=work, daemon=True).start()


def pipeline_stages(s, frames, engine_on, running, muted, slot, connected):
    """Overview pipeline. stats.log is only written while the engine produces
    frames, so a stale file means the engine hears no sound (the engine suspends
    output on silence). That is an *audio* condition: the output backend itself
    is only flagged when writes actually fail or the controller is gone.
    Returns (stages, audio_hint)."""
    age = frames.get("age_s")
    fresh = age is not None and age < 30
    verdict = frames.get("verdict") or ""
    if not running:
        audio = "off"
    elif muted:
        audio = "muted"
    elif verdict == "ok" and fresh:
        audio = "active"
    else:
        audio = "idle"                    # zero frames, or no frames at all
    if not running:
        backend = "off"
    elif verdict in ("write_fail",) and fresh:
        backend = "warn"
    elif s.get("backend") == "xinput" and not connected:
        backend = "warn"
    else:
        backend = "ok"
    stages = [
        {"id": "audio", "status": audio},
        {"id": "engine", "status": "ok" if engine_on else ("warn" if running else "off")},
        {"id": "virtual", "status": "ok" if s.get("virtual_ok") else ("warn" if running else "off")},
        {"id": "backend", "status": backend, "detail": s.get("backend")},
        {"id": "controller", "status": "ok" if connected else ("warn" if slot in (0, 1, 2, 3) or running else "off"),
         "detail": slot},
    ]
    # Explain "No audio" once the bridge has had time to settle.
    hint = running and audio == "idle" and (s.get("uptime_s") or 0) >= 25
    return stages, ("no_sound" if hint else None)


def _start_setup(path, args):
    if not winapi.shell_execute(path, args, cwd=os.path.dirname(path)):
        raise OSError("the installer did not start (UAC declined?)")


def run(service, notifier, instance, args, issues=None):
    import webview

    api = Api(service=service, notifier=notifier, issues=issues, args=args)
    try:
        cfg, _ = config.load_cfg()
        if (cfg or {}).get("engine_wave", 0):
            engine_wave.start()
    except Exception:
        pass
    index = os.path.join(paths.ui_dir(), "index.html")
    if not os.path.isfile(index):
        raise RuntimeError("Dashboard files missing: %s" % index)
    prefs = settings.load()
    # "Start minimized" applies to automatic launches (sign-in task / --tray). Opening the
    # app by hand always shows the window, otherwise a double-click looks like nothing happened.
    auto_launch = bool(args and (args.tray or args.autostart))
    hidden = auto_launch and (bool(args.tray) or prefs.get("start_minimized"))
    _dark_titlebar(WINDOW_TITLE, dark=prefs.get("theme", "dark") == "dark")
    window = webview.create_window(
        WINDOW_TITLE, url=index, js_api=api, width=1180, height=780, min_size=(900, 600),
        background_color="#0B1120" if prefs.get("theme", "dark") == "dark" else "#F8FAFC",
        text_select=False, easy_drag=False, hidden=hidden)
    api._window = window

    def show():
        try:
            window.show()
            window.restore()
        except Exception:
            pass
        try:
            window.evaluate_js("window.XH && XH.onShown && XH.onShown()")
        except Exception:
            pass

    def on_closing():
        if api._exiting:
            return True
        if settings.load().get("close_to_tray", True) and api._tray is not None:
            window.hide()
            if notifier and not getattr(api, "_tray_hint_shown", False):
                api._tray_hint_shown = True
                api._tray.notify(APP_NAME, "Still running in the system tray. Right-click the icon to exit.")
            return False
        api._exiting = True
        return True

    window.events.closing += on_closing

    def on_controllers():
        show()
        try:
            window.evaluate_js("window.XH && XH.go('controllers')")
        except Exception:
            pass

    try:
        import tray as tray_mod
        api._tray = tray_mod.Tray(service, on_open=show, on_exit=api.app_exit, on_controllers=on_controllers)
        api._tray.start()
        if notifier is not None:
            notifier.sink = api._tray.notify
    except Exception as e:
        api._tray = None
        api.plog("System tray unavailable: %r" % (e,))

    def show_listener():
        while not api._exiting:
            if instance.wait_show(1000):
                show()
    threading.Thread(target=show_listener, name="show-listener", daemon=True).start()

    def update_loop():
        time.sleep(8)
        while not api._exiting:
            try:
                api.auto_update_check()
            except Exception:
                pass
            time.sleep(1800)
    threading.Thread(target=update_loop, name="update-loop", daemon=True).start()

    webview.start(debug=bool(os.environ.get("XHAPTIC_DEBUG")), http_server=False)
    api._exiting = True
    if api._tray:
        api._tray.stop()
    return window
