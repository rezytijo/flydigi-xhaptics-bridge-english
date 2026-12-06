"""Selective uninstall (former Uninstall-Toolkit + Uninstaller.ps1).

Shared components (USB/IP Win2, Flydigi Engine) are never preselected and are
removed only through their vendor uninstallers. Configuration is backed up to
C:\\X-Haptic-Bridge-Backup\\<timestamp> before anything is deleted.
"""
import os
import shutil
import subprocess
import time

from . import autostart, config, engine, installer, jobs, logs, paths, usbip, winapi


def _exists(p):
    return bool(p) and os.path.exists(p)


def legacy_toolkit_items():
    root = paths.LEGACY_ROOT
    if os.path.normcase(os.path.abspath(root)) == os.path.normcase(paths.app_dir()):
        names = ["Bridge", "X-Haptic-Bridge-Win2.ps1", "Toolkit.cmd", ".win2-toolkit-installed"]
    else:
        names = ["Bridge", "X-Haptic-Bridge-Win2.ps1", "Toolkit.cmd", ".win2-toolkit-installed",
                 ".manual-start-verified", ".engine-started.json", "autorun-error.log"]
    return [os.path.join(root, n) for n in names if _exists(os.path.join(root, n))]


def components():
    """Component list for the Uninstall page."""
    reg = usbip.win2_registration()
    eng = engine.registration()
    rec = installer.load_receipt()
    legacy = usbip.legacy_driver_packages()
    task = autostart.query()
    comps = [
        {"id": "app", "name": "X-Haptic Bridge Toolkit", "present": True, "default": True, "shared": False,
         "detail": "Application files in %s" % paths.app_dir() +
                   ("" if paths.is_installed_copy() else " (portable copy: delete the folder after exit)")},
        {"id": "bridge_files", "name": "Bridge Files", "present": bool(legacy_toolkit_items()) or _exists(paths.in_app("guard.alive")),
         "default": True, "shared": False,
         "detail": "Runtime files and leftovers of the former PowerShell toolkit (%s)" % paths.LEGACY_ROOT},
        {"id": "usbip", "name": "Dedicated USB/IP Win2 Installation", "present": bool(reg), "default": False, "shared": True,
         "detail": ("USB/IP Win2 %s at %s. %s" % (reg["version"], reg["location"],
                    "Installed by this toolkit." if rec.get("usbip_installed_by_toolkit") else "May have been installed by you or another app."))
         if reg else "Not installed",
         "warning": "Other USB/IP software stops working without it, and USB hubs restart during removal."},
        {"id": "engine", "name": "Flydigi Engine", "present": bool(eng) or os.path.isfile(engine.default_exe()),
         "default": False, "shared": True,
         "detail": ("%s %s" % (eng["name"], eng["version"])) if eng else "Flydigi Engine",
         "warning": "Flydigi Space Station and Flydigi controllers use this engine too."},
        {"id": "logs", "name": "Application Logs", "present": bool(logs.log_files()), "default": True, "shared": False,
         "detail": "Bridge and toolkit log files"},
        {"id": "user_config", "name": "User Configuration", "present": True, "default": False, "shared": False,
         "detail": "Haptic settings, app.ini and dashboard preferences (a backup is kept)"},
        {"id": "startup", "name": "Startup Task", "present": bool(task.get("exists") or task.get("legacy_task")),
         "default": True, "shared": False, "detail": "Scheduled task '%s'" % paths.TASK_NAME},
    ]
    if legacy:
        comps.append({"id": "legacy_driver", "name": "Legacy USB/IP driver (usbip-win 0.3.x)", "present": True,
                      "default": False, "shared": False,
                      "detail": ", ".join("%s (%s)" % (p["published"], p["original"]) for p in legacy),
                      "warning": "A driver backup is exported first. Restart Windows afterwards."})
    return comps


ORDER = ["startup", "bridge_stop", "backup", "legacy_driver", "usbip", "engine", "bridge_files", "logs", "user_config", "app"]
LABELS = {
    "startup": "Removing startup task", "bridge_stop": "Stopping the bridge", "backup": "Backing up configuration",
    "legacy_driver": "Removing legacy USB/IP driver", "usbip": "Uninstalling USB/IP Win2",
    "engine": "Uninstalling Flydigi Engine", "bridge_files": "Removing bridge files", "logs": "Deleting logs",
    "user_config": "Removing user configuration", "app": "Removing the application",
}


class UninstallJob(jobs.Job):
    kind = "uninstall"

    def __init__(self, selected, stop_bridge):
        sel = set(selected)
        steps = [(sid, LABELS[sid], 1) for sid in ORDER
                 if sid in ("bridge_stop", "backup") or sid in sel]
        super(UninstallJob, self).__init__(steps)
        self.selected = sel
        self.stop_bridge = stop_bridge
        self.backup_dir = ""
        self.launch_app_uninstaller = False

    def run(self):
        if not winapi.is_admin():
            raise PermissionError("Administrator rights are required to uninstall components.")
        for s in list(self.steps):
            getattr(self, "do_" + s["id"])()

    def do_startup(self):
        self.begin("startup")
        autostart.disable()
        autostart.clear_verified()
        self.finish("startup")

    def do_bridge_stop(self):
        self.begin("bridge_stop")
        self.no_cancel("Stopping the bridge and detaching the virtual controller.")
        try:
            if self.stop_bridge:
                self.stop_bridge()
        finally:
            self.allow_cancel()
        self.finish("bridge_stop")

    def do_backup(self):
        self.begin("backup")
        self.backup_dir = os.path.join(paths.BACKUP_ROOT, time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(self.backup_dir, exist_ok=True)
        for p in (config.ini_path(), config.cfg_path(), os.path.join(paths.data_dir(), "settings.json"),
                  os.path.join(paths.LEGACY_ROOT, "Bridge", "app.ini"),
                  os.path.join(paths.LEGACY_ROOT, "Bridge", "motor_config.json")):
            if os.path.isfile(p):
                shutil.copy2(p, os.path.join(self.backup_dir, os.path.basename(p) if "Bridge" not in p
                                             else "legacy-" + os.path.basename(p)))
        self.result["backup"] = self.backup_dir
        self.finish("backup", detail=self.backup_dir)

    def do_legacy_driver(self):
        self.begin("legacy_driver")
        self.no_cancel("Driver removal is in progress and must not be interrupted.")
        pk = usbip.legacy_driver_packages()
        bdir = os.path.join(self.backup_dir, "Drivers")
        os.makedirs(bdir, exist_ok=True)
        for p in pk:
            if not p["published"]:
                continue
            rc, out = winapi.run_hidden(["pnputil.exe", "/export-driver", p["published"], bdir], timeout=120)
            if rc != 0:
                raise RuntimeError("Driver backup failed for %s: %s" % (p["published"], out.strip()[:200]))
            rc, out = winapi.run_hidden(["pnputil.exe", "/delete-driver", p["published"], "/uninstall"], timeout=180)
            if rc == 3010:
                self.reboot_required = True
            elif rc != 0:
                raise RuntimeError("Removing %s failed: %s. Restart Windows and retry." % (p["published"], out.strip()[:200]))
        self.reboot_required = True
        self.allow_cancel()
        self.finish("legacy_driver", detail="Restart Windows to complete the removal.")

    def do_usbip(self):
        self.begin("usbip")
        reg = usbip.win2_registration()
        if not reg:
            self.finish("usbip", jobs.SKIPPED, "Not installed")
            return
        self.no_cancel("The USB/IP Win2 uninstaller is running; interrupting a driver removal is unsafe.")
        cmd = _split_cmd(reg.get("uninstall"))
        if not cmd:
            raise RuntimeError("USB/IP Win2 uninstaller not found. Remove it from Settings > Apps.")
        rc = self._wait([cmd[0]] + cmd[1:] + ["/NORESTART"])
        self.allow_cancel()
        if rc == 3010:
            self.reboot_required = True
        if usbip.win2_registration():
            raise RuntimeError("USB/IP Win2 is still registered (uninstaller exit code %s)." % rc)
        installer.save_receipt({"usbip_installed_by_toolkit": False})
        self.finish("usbip")

    def do_engine(self):
        self.begin("engine")
        reg = engine.registration()
        cmd = _split_cmd(reg.get("uninstall")) if reg else None
        if not cmd:
            winapi.open_path("ms-settings:appsfeatures")
            self.finish("engine", jobs.SKIPPED, "Uninstaller not registered; Settings > Apps was opened instead.")
            return
        for pid in engine.running_pids():
            winapi.kill_pid(pid)
        self.no_cancel("The Flydigi Engine uninstaller is running.")
        rc = self._wait(cmd)
        self.allow_cancel()
        installer.save_receipt({"engine_installed_by_toolkit": False})
        self.finish("engine", detail="Uninstaller exit code %s" % rc)

    def do_bridge_files(self):
        self.begin("bridge_files")
        removed = 0
        for p in legacy_toolkit_items():
            try:
                shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
                removed += 1
            except OSError as e:
                self.say("Could not remove %s: %s" % (p, e))
        for n in ("guard.alive", "mute.flag", "cmd.txt", engine.OWNER_FILE):
            try:
                os.remove(paths.in_app(n))
                removed += 1
            except OSError:
                pass
        self.finish("bridge_files", detail="%d item(s) removed" % removed)

    def do_logs(self):
        self.begin("logs")
        n = logs.clear_logs()
        self.finish("logs", detail="%d file(s)" % n)

    def do_user_config(self):
        self.begin("user_config")
        for p in (os.path.join(paths.data_dir(), "settings.json"), installer.receipt_path(),
                  os.path.join(paths.data_dir(), autostart.STATE_FILE), autostart.verified_path()):
            try:
                os.remove(p)
            except OSError:
                pass
        defaults = config.load_defaults()
        if defaults:
            config.write_cfg_atomic(defaults)
        self.finish("user_config", detail="Backup kept in %s" % self.backup_dir)

    def do_app(self):
        self.begin("app")
        if paths.is_installed_copy():
            self.launch_app_uninstaller = True
            self.result["app_uninstaller"] = True
            self.finish("app", detail="The application uninstaller opens when this window closes.")
        else:
            self.result["portable_folder"] = paths.app_dir()
            self.finish("app", jobs.SKIPPED, "Portable copy: exit the app and delete %s" % paths.app_dir())

    def _wait(self, cmd):
        self.say("Running %s" % os.path.basename(cmd[0]))
        p = subprocess.Popen(cmd)
        while p.poll() is None:
            time.sleep(0.5)
        return p.returncode


def _split_cmd(s):
    if not s:
        return None
    s = s.strip()
    if s.startswith('"'):
        end = s.find('"', 1)
        exe, rest = s[1:end], s[end + 1:].strip()
    else:
        parts = s.split(" ", 1)
        exe, rest = parts[0], (parts[1] if len(parts) > 1 else "")
    if not os.path.isfile(exe):
        return None
    return [exe] + ([a for a in rest.split(" ") if a] if rest else [])


def app_uninstaller():
    d = paths.app_dir()
    try:
        for n in sorted(os.listdir(d)):
            if n.lower().startswith("unins") and n.lower().endswith(".exe"):
                return os.path.join(d, n)
    except OSError:
        pass
    return ""
