"""Bridge lifecycle service: Start / Stop / Restart as a guarded state machine.

Merges two previous implementations:
* app.py orchestration (server -> attach -> engine -> wait -> re-attach for the
  engine's fast path, in-line keep-alive, engine watchdog, hot-plug reload);
* the PowerShell toolkit's safety rules (no foreign listener, explicit physical
  XInput slot, detach only our own USB/IP imports, never kill an engine the
  user started, clean up after a failed start).

The self-healing loops only act while the bridge is in the RUNNING state, so a
stopped bridge is never re-attached behind the user's back.
"""
import os
import subprocess
import sys
import threading
import time
import traceback

from . import autostart, config, engine, errors, logs, paths, translate, usbip, winapi, xinput

STOPPED, STARTING, RUNNING, STOPPING, ERROR = "stopped", "starting", "running", "stopping", "error"
VIRTUAL_ID = "VID_37D7&PID_2502"


def ghost_virtual_nodes():
    """Disconnected device nodes of the virtual APEX 6 Pro, children first."""
    present = set(i.upper() for i in winapi.present_device_ids())
    ghosts = [i for i in winapi.present_device_ids(present_only=False)
              if VIRTUAL_ID in i.upper() and i.upper() not in present]

    def depth(i):  # HID/interface children before the composite parent
        u = i.upper()
        return 0 if u.startswith("HID\\") else (1 if ("&MI_" in u or "&IG_" in u) else 2)
    return sorted(ghosts, key=depth)
SRV_LOG_LIMIT = 100 * 1024 * 1024


class StartAborted(Exception):
    pass


class BridgeService(object):
    def __init__(self, notifier=None, issues=None):
        self.notifier = notifier
        self.issues = issues if issues is not None else []
        self.chain_lock = threading.RLock()      # serializes every device operation
        self.state_lock = threading.Lock()
        self.state = STOPPED
        self.step = ""
        self.started_at = None
        self.error = None
        self.server_proc = None
        self.attach_port = None
        self.events = []
        self._abort = threading.Event()
        self._last_engine_spawn = [0.0]
        self._threads_started = False
        self._srv_log_fh = None
        self.log = logs.logger()

    # ------------------------------------------------------------------ util
    def _ini(self):
        return config.read_ini()

    def client(self):
        return usbip.Client(usbip.default_client_path(self._ini().get("usbip", "")))

    def engine_exe(self):
        return engine.resolve_exe(self._ini().get("engine", ""))

    def note(self, msg, level="info"):
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
        self.events.append(line)
        del self.events[:-200]
        getattr(self.log, level if level in ("info", "warning", "error") else "info")("bridge: %s", msg)

    def _set(self, state, step=None):
        with self.state_lock:
            self.state = state
            if step is not None:
                self.step = step

    def _notify(self, kind, title, msg):
        if self.notifier:
            self.notifier.notify(kind, title, msg)

    def _sleep(self, seconds):
        if self._abort.wait(seconds):
            raise StartAborted()

    # --------------------------------------------------------------- server
    def server_cmd(self):
        exe = paths.in_app(paths.SERVER_EXE)
        if os.path.isfile(exe):
            return [exe]
        py = (self._ini().get("python") or "").strip() or sys.executable
        return [py, "-I", paths.in_app("usbip_apex6.py")]

    def server_start(self):
        srv_log = paths.in_app("srv_out.log")
        try:
            if os.path.exists(srv_log) and os.path.getsize(srv_log) > SRV_LOG_LIMIT:
                old = srv_log + ".1"
                if os.path.exists(old):
                    os.remove(old)
                os.replace(srv_log, old)
        except OSError:
            pass
        self._srv_log_fh = open(srv_log, "ab")
        self.server_proc = subprocess.Popen(self.server_cmd(), cwd=paths.app_dir(), stdout=self._srv_log_fh,
                                            stderr=subprocess.STDOUT, creationflags=winapi.NO_WINDOW)
        return self.server_proc

    def server_pids(self):
        pids = []
        if self.server_proc and self.server_proc.poll() is None:
            pids.append(self.server_proc.pid)
        for name in (paths.SERVER_EXE, paths.WRITER_EXE):
            for pid, _, _ in winapi.find_processes(name=name, path_prefix=paths.app_dir()):
                if pid not in pids:
                    pids.append(pid)
        return pids

    def server_stop(self):
        p = self.server_proc
        if p and p.poll() is None:
            try:
                p.kill()
                p.wait(5)
            except Exception:
                pass
        self.server_proc = None
        for name in (paths.SERVER_EXE, paths.WRITER_EXE):
            for pid, _, _ in winapi.find_processes(name=name, path_prefix=paths.app_dir()):
                winapi.kill_pid(pid)
        if self._srv_log_fh:
            try:
                self._srv_log_fh.close()
            except Exception:
                pass
            self._srv_log_fh = None

    def cleanup_orphans(self):
        """Stop bridge processes from this folder that no dashboard owns.

        They are left behind when the dashboard is force-closed (Task Manager,
        crash) while the bridge runs; they keep port 3241 busy and lock files
        during upgrades. Only called while the service is stopped."""
        if self.state != STOPPED or (self.server_proc and self.server_proc.poll() is None):
            return 0
        found = []
        for name in (paths.SERVER_EXE, paths.WRITER_EXE):
            found += [pid for pid, _, _ in winapi.find_processes(name=name, path_prefix=paths.app_dir())]
        if not found:
            return 0
        self.note("Stopping %d orphaned bridge process(es) left by a previous session" % len(found), "warning")
        try:
            self.detach()
        except Exception:
            pass
        left = [pid for pid in found if not winapi.kill_pid(pid)]
        if left:
            self.note("Could not stop orphaned bridge process(es) %s; restart the dashboard as administrator"
                      % ", ".join(map(str, left)), "warning")
        return len(found) - len(left)

    def listener(self):
        lst = winapi.tcp_listeners(usbip.PORT)
        return lst[0] if lst else None

    # --------------------------------------------------------------- device
    def detach(self):
        c = self.client()
        if not c.available:
            self.note("USB/IP detach skipped: client not found", "warning")
            return
        for port, ok, out in c.detach_own():
            self.note("Detached USB/IP port %d%s" % (port, "" if ok else " (%s)" % out[:120]))
        self.attach_port = None

    def remove_stale_node(self, limit=None):
        """Remove disconnected ("ghost") device nodes of the virtual APEX 6 Pro.

        The server gives the virtual device a new random serial on every start
        (deliberate upstream: a fixed identity makes the engine try to restore the
        previous session, which always fails). Windows therefore keeps ~9 leftover
        nodes (composite, Xbox 360 controller, HID, ...) per bridge session. Only
        NON-present nodes are touched; the attached device is never removed."""
        try:
            ghosts = ghost_virtual_nodes()
        except Exception:
            return 0
        if limit:
            ghosts = ghosts[:limit]
        removed = 0
        for inst in ghosts:
            rc, _ = winapi.run_hidden(["pnputil", "/remove-device", inst], timeout=30)
            removed += rc == 0
        if ghosts:
            self.note("Removed %d of %d unused virtual APEX 6 Pro device entries" % (removed, len(ghosts)))
        return removed

    def attach(self):
        c = self.client()
        ok, out = c.attach()
        if ok:
            ports = c.own_ports() if c.flavor == "win2" else [1]
            self.attach_port = ports[0] if ports else None
            self.note("Virtual controller attached%s" % (" on port %d" % self.attach_port if self.attach_port else ""))
        else:
            self.last_attach_error = out.strip()[:300]
            self.note("USB/IP attach failed: %s" % self.last_attach_error, "warning")
        return ok

    def quick_cycle(self):
        """Device quick re-attach: detach -> remove stale node -> attach."""
        with self.chain_lock:
            self.detach()
            self.remove_stale_node(limit=12)  # bounded: keep re-attach fast
            time.sleep(1)
            return self.attach()

    def virtual_present(self):
        ids = winapi.devices_matching(VIRTUAL_ID)
        if not ids:
            return False, ""
        present, problem = winapi.device_status(ids[0])
        return present and problem == 0, ids[0]

    # --------------------------------------------------------------- engine
    def engine_running(self):
        return bool(engine.running_pids(self.engine_exe()))

    def engine_start(self):
        exe = self.engine_exe()
        if not os.path.isfile(exe):
            self.note("Flydigi Engine not found; start skipped", "warning")
            return
        if self.engine_running():
            return
        engine.start(exe, self._ini().get("engine_dir") or None)
        self._last_engine_spawn[0] = time.time()
        self.note("Flydigi Engine started")

    def engine_kill(self):
        for pid in engine.running_pids():
            winapi.kill_pid(pid)
        engine.forget_owner()
        time.sleep(2)

    # ------------------------------------------------------------ preflight
    def preflight(self):
        ini = self._ini()
        c = self.client()
        if not c.available:
            raise RuntimeError("USB/IP client not found (%s)." % (c.path or "not configured"))
        if c.flavor == "win2" and usbip.service_state() == "missing":
            raise RuntimeError("USB/IP Win2 driver service is missing. Restart Windows or repair USB/IP Win2.")
        if c.flavor == "win2" and len(usbip.vhci_nodes()) > 1:
            raise RuntimeError("Multiple instances of VHCI device interface found (%s)." % ", ".join(usbip.vhci_nodes()))
        exe = self.engine_exe()
        if not os.path.isfile(exe):
            raise RuntimeError("Flydigi xHaptics Engine not found (%s)." % exe)
        v = engine.version(exe)
        if v and v != engine.EXPECTED_VERSION:
            raise RuntimeError("Flydigi Engine version %s found; the bridge requires 5.0.2.12." % v)
        cmd = self.server_cmd()
        if not os.path.isfile(cmd[-1]):
            raise RuntimeError("Bridge server is missing from the application folder (%s)." % cmd[-1])
        cfg, _ = config.load_cfg()
        if cfg is None:
            raise RuntimeError("motor_config.json is missing or damaged. Use Haptics > Reset to Default.")
        backend = str(cfg.get("output_backend", "k5")).lower()
        if backend == "xinput":
            try:
                chosen = int(cfg.get("xinput_index", -1)) in (0, 1, 2, 3)
            except (TypeError, ValueError):
                chosen = False
            chosen = chosen or bool(xinput.parse_id(cfg.get("xinput_vid"), cfg.get("xinput_pid")))
            if not chosen:
                raise RuntimeError("Select the physical controller on the Controllers page before Start "
                                   "(automatic slot selection could pick the virtual device).")
            if xinput.effective_slot(cfg) < 0:
                raise RuntimeError("The selected controller is not connected. Connect it (or choose another "
                                   "one on the Controllers page) and start again.")
        lst = self.listener()
        if lst and lst[2] not in self.server_pids():
            raise RuntimeError("Port 3241 listener already owned by another process (pid %d)." % lst[2])
        if not winapi.is_admin():
            raise PermissionError("Administrator rights are required to attach the virtual controller.")
        if not ini.get("usbip"):
            config.write_ini(usbip=c.path)

    # ---------------------------------------------------------------- start
    def start(self, wait=False, source="manual"):
        with self.state_lock:
            if self.state in (STARTING, STOPPING):
                return False, "The bridge is already %s." % self.state
            if self.state == RUNNING:
                return False, "The bridge is already running."
            self.state = STARTING
            self.step = "Checking requirements"
            self.error = None
        self._abort.clear()
        t = threading.Thread(target=self._start_impl, args=(source,), name="bridge-start", daemon=True)
        t.start()
        if wait:
            t.join()
        return True, "Starting the bridge…"

    def _start_impl(self, source):
        started_server = False
        try:
            with self.chain_lock:
                self.preflight()
                self._set(STARTING, "Starting bridge server")
                self.server_start()
                started_server = True
                for _ in range(40):
                    if self.listener():
                        break
                    if self.server_proc.poll() is not None:
                        raise RuntimeError("Bridge server exited during startup (code %s). See srv_out.log."
                                           % self.server_proc.returncode)
                    self._sleep(0.5)
                lst = self.listener()
                if not lst:
                    raise RuntimeError("Expected loopback bridge listener on port 3241 not found.")
                if lst[0] != "127.0.0.1":
                    raise RuntimeError("Bridge listener is not loopback-only (%s)." % lst[0])
                c = self.client()
                if c.flavor == "win2":
                    self._set(STARTING, "Checking exported virtual controller")
                    rc, out = c.list_remote()
                    if "37d7" not in out.lower():
                        raise RuntimeError("Expected virtual export missing (usbip list returned %s)." % rc)
                self._set(STARTING, "Attaching virtual controller")
                if not self.quick_cycle():
                    detail = getattr(self, "last_attach_error", "")
                    raise RuntimeError("USB/IP attach failed. Attach did not produce a virtual device."
                                       + (" Client said: %s" % detail if detail else ""))
                self._set(STARTING, "Starting Flydigi Engine")
                self.engine_start()
                self._set(STARTING, "Waiting for engine device discovery")
                self._sleep(12)
                self._set(STARTING, "Re-attaching for the engine fast path")
                self.quick_cycle()
                self._set(STARTING, "Verifying virtual controller")
                for _ in range(40):
                    ok, _ = self.virtual_present()
                    if ok:
                        break
                    self._sleep(0.5)
                else:
                    raise RuntimeError("Attach did not produce a healthy virtual device in Windows.")
            self.started_at = time.time()
            self._set(RUNNING, "Running")
            self.ensure_threads()
            self.note("Bridge running (%s start)" % source)
            self._notify("bridge_started", "Bridge started", "Audio haptics are active.")
            if source == "autostart":
                autostart.record_result(True)
        except StartAborted:
            self.note("Start cancelled")
            self._cleanup_after_failure(started_server)
            self._set(STOPPED, "Stopped")
        except Exception as e:
            self.log.error("bridge start failed: %s", traceback.format_exc())
            self.error = errors.friendly(e, "bridge start")
            self.note("Start failed: %s" % e, "error")
            self._cleanup_after_failure(started_server)
            self._set(ERROR, "Start failed")
            self._notify("bridge_error", "Bridge error", self.error["message"])
            if source == "autostart":
                if autostart.record_result(False, str(e)):
                    self.note("Crash protection disabled automatic startup after repeated failures", "warning")

    def _cleanup_after_failure(self, started_server):
        if not started_server:
            return
        try:
            with self.chain_lock:
                self.detach()
                self.server_stop()
                engine.stop_if_owned()
        except Exception as e:
            self.note("Cleanup incomplete: %s" % e, "warning")

    # ----------------------------------------------------------------- stop
    def stop(self, wait=True, quiet=False):
        with self.state_lock:
            if self.state == STOPPING:
                return False, "The bridge is already stopping."
            prev = self.state
            self.state = STOPPING
            self.step = "Stopping"
        self._abort.set()

        def work():
            try:
                with self.chain_lock:
                    self.detach()
                    self.server_stop()
                    self.remove_stale_node()
                    if engine.stop_if_owned():
                        self.note("Flydigi Engine stopped (it was started by the toolkit)")
                self.started_at = None
                self._set(STOPPED, "Stopped")
                self.note("Bridge stopped")
                if prev == RUNNING and not quiet:
                    self._notify("bridge_stopped", "Bridge stopped", "Audio haptics are off.")
            except Exception as e:
                self.error = errors.friendly(e, "bridge stop")
                self._set(ERROR, "Stop failed")
        if wait:
            work()
        else:
            threading.Thread(target=work, name="bridge-stop", daemon=True).start()
        return True, "Stopping the bridge…"

    def restart(self):
        def work():
            self.stop(wait=True, quiet=True)
            time.sleep(1)
            self.start(source="restart")
        if self.state in (STARTING, STOPPING):
            return False, "Please wait for the current operation to finish."
        threading.Thread(target=work, name="bridge-restart", daemon=True).start()
        return True, "Restarting the bridge…"

    def reload_inline(self):
        """Full chain reload (original app.py behaviour, used by Tools and hot-plug)."""
        with self.chain_lock:
            self.server_stop()
            self.engine_kill()
            self.server_start()
            time.sleep(1)
            self.quick_cycle()
            self.engine_start()
            time.sleep(20)
            self.quick_cycle()

    def is_running(self):
        return self.state == RUNNING

    # ----------------------------------------------------- self-healing loops
    def ensure_threads(self):
        if self._threads_started:
            return
        self._threads_started = True
        threading.Thread(target=self._keepalive_loop, name="keepalive", daemon=True).start()
        threading.Thread(target=self._engine_watchdog_loop, name="engine-watchdog", daemon=True).start()
        self._start_hotplug()

    def _keepalive_loop(self):
        try:
            from frame_guard_core import FrameState, heartbeat_ages, pick_source, link_alive
        except Exception as e:
            self.note("Keep-alive module unavailable, using 45 s fallback (%r)" % e, "warning")
            return self._keepalive_legacy()
        st = FrameState(stall=4.0, cooldown=45.0, confirm=2)
        guard_flag = paths.in_app("guard.alive")
        while True:
            try:
                if not self.is_running():
                    time.sleep(1)
                    continue
                try:
                    external = time.time() - os.path.getmtime(guard_flag) < 5
                except OSError:
                    external = False
                if external:
                    time.sleep(2)
                    continue
                _, age, extra = pick_source(heartbeat_ages(paths.app_dir()))
                d = st.observe(time.time(), age, st.stall + extra, link_alive=link_alive())
                if d == "trigger":
                    st.on_trigger(time.time())
                    self.note("Frame stall detected; quick re-attach", "warning")
                    self.quick_cycle()
            except Exception:
                pass
            time.sleep(0.5)

    def _keepalive_legacy(self):
        last = 0.0
        stats = paths.in_app("stats.log")
        while True:
            try:
                if self.is_running():
                    age = time.time() - os.path.getmtime(stats)
                    if age > 45 and time.time() - last > 90:
                        last = time.time()
                        self.quick_cycle()
            except Exception:
                pass
            time.sleep(10)

    def _engine_watchdog_loop(self):
        while True:
            time.sleep(15)
            try:
                if not self.is_running() or self._ini().get("watchdog_engine", 1) != 1:
                    continue
                if self.engine_running():
                    continue
                now = time.time()
                if now - self._last_engine_spawn[0] < 90:
                    continue
                self._last_engine_spawn[0] = now
                self.note("Engine watchdog: engine exited, restarting (90 s cooldown)", "warning")
                self.engine_start()

                def reseat():
                    time.sleep(10)
                    if self.is_running():
                        self.quick_cycle()
                        self.note("Engine watchdog: virtual device re-attached")
                threading.Thread(target=reseat, daemon=True).start()
            except Exception as e:
                self.note("Engine watchdog error: %r" % e, "warning")

    def _start_hotplug(self):
        try:
            import hotplug_core

            def on_trigger():
                if self.is_running():
                    self.reload_inline()
            w = hotplug_core.HotplugWatcher(base=paths.app_dir(), on_trigger=on_trigger,
                                            log_path=paths.in_app("hotplug.log"))
            threading.Thread(target=w.run, daemon=True, name="hotplug-watch").start()
        except Exception as e:
            self.note("Hot-plug watcher failed to start (bridge unaffected): %r" % e, "warning")

    # -------------------------------------------------------------- snapshot
    def frame_activity(self):
        stats = paths.in_app("stats.log")
        line = logs.last_line(stats)
        age = logs.file_age(stats)
        frames = nonzero = 0
        if "frames=" in line:
            try:
                frames = int(line.split("frames=")[1].split()[0])
                nonzero = int(line.split("nonzero=")[1].split()[0])
            except Exception:
                pass
        return {"line": line, "age_s": round(age, 1) if age is not None else None,
                "frames": frames, "nonzero": nonzero, "verdict": translate.verdict_code(line),
                "summary": translate.translate(line.split("|")[-2] if line.count("|") >= 2 else line)}

    def snapshot(self, light=False):
        cfg = config.load_cfg()[0] or {}
        lst = self.listener()
        pids = self.server_pids()
        state = self.state
        if state == STOPPED and lst and lst[2] in pids:
            state = RUNNING  # server left over from a previous session (adopted on Stop)
        vok, vid = self.virtual_present()
        eng = engine.running_pids(self.engine_exe())
        snap = {
            "state": state, "step": self.step,
            "uptime_s": int(time.time() - self.started_at) if self.started_at and state == RUNNING else 0,
            "server_pid": pids[0] if pids else None, "port": usbip.PORT,
            "listening": bool(lst), "virtual_ok": vok, "virtual_id": vid,
            "usbip_port": self.attach_port, "engine_pids": eng,
            "backend": str(cfg.get("output_backend", "k5")).lower(),
            "slot": cfg.get("xinput_index", -1),
            "error": self.error, "events": self.events[-40:],
        }
        if not light:
            snap["frames"] = self.frame_activity()
        return snap
