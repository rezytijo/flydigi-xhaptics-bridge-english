"""Flydigi xHaptics Engine detection and process ownership."""
import json
import os
import subprocess
import time

from . import paths, winapi

EXPECTED_VERSION = "5.0.2.12"
DEFAULT_DIR = r"C:\Program Files\Flydigi\Engine"
EXE_NAME = "xHaptics Engine.exe"
OWNER_FILE = ".engine-started.json"

DOWNLOAD = {
    "name": "Flydigi Engine 5.0.2.12",
    "file": "Flydigi-Engine-5.0.2.12-x64-setup.exe",
    "url": "https://tencent-api.cdn.flydigi.com/app/Flydigi-Engine-5.0.2.12-x64-setup.exe",
    "size": 61250144,
    "sha256": "097a867c9192c7b3104cd07ef6c2e0fdde31a2c7884a76dcdf885f200a89b0b8",
}


def default_exe():
    return os.path.join(DEFAULT_DIR, EXE_NAME)


def resolve_exe(ini_value=""):
    for p in (ini_value, default_exe()):
        if p and os.path.isfile(p):
            return p
    return ini_value or default_exe()


def version(exe):
    return winapi.version_str(winapi.file_version(exe))


def registration():
    """Flydigi Engine uninstall entry (name, version, uninstall string) or None."""
    try:
        import winreg
    except ImportError:
        return None
    roots = [(winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY), (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
             (winreg.HKEY_CURRENT_USER, 0)]
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for root, view in roots:
        try:
            with winreg.OpenKey(root, base, 0, winreg.KEY_READ | view) as k:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(k, i)
                    except OSError:
                        break
                    i += 1
                    try:
                        with winreg.OpenKey(k, sub) as s:
                            name = str(winreg.QueryValueEx(s, "DisplayName")[0])
                            if "flydigi" not in name.lower() and "xhaptics" not in name.lower():
                                continue

                            def val(n):
                                try:
                                    return str(winreg.QueryValueEx(s, n)[0])
                                except OSError:
                                    return ""
                            return {"name": name, "version": val("DisplayVersion"),
                                    "uninstall": val("UninstallString"), "location": val("InstallLocation")}
                    except OSError:
                        continue
        except OSError:
            continue
    return None


def running_pids(exe=None):
    procs = winapi.find_processes(name=EXE_NAME)
    if exe:
        norm = os.path.normcase(exe)
        exact = [p for p in procs if p[2] and os.path.normcase(p[2]) == norm]
        return [p[0] for p in (exact or procs)]
    return [p[0] for p in procs]


def start(exe, cwd=None):
    """Start the engine and remember that the toolkit owns this instance so a
    later Stop never kills an engine the user started themselves."""
    cwd = cwd or os.path.dirname(exe)
    try:
        p = subprocess.Popen([exe], cwd=cwd, creationflags=winapi.NO_WINDOW)
        pid = p.pid
    except Exception:
        if not winapi.shell_execute(exe, cwd=cwd):
            raise
        time.sleep(2)
        pids = running_pids(exe)
        pid = pids[0] if pids else 0
    if pid:
        _save_owner(pid)
    return pid


def _owner_path():
    return paths.in_app(OWNER_FILE)


def _save_owner(pid):
    try:
        with open(_owner_path(), "w", encoding="utf-8") as f:
            json.dump({"pid": pid, "start": winapi.process_start_time(pid)}, f)
    except OSError:
        pass


def stop_if_owned():
    """Stops the engine only when this toolkit started it. Returns True if killed."""
    try:
        with open(_owner_path(), "r", encoding="utf-8") as f:
            owner = json.load(f)
    except Exception:
        return False
    killed = False
    pid = int(owner.get("pid") or 0)
    if pid and winapi.process_start_time(pid) == owner.get("start"):
        killed = winapi.kill_pid(pid)
    try:
        os.remove(_owner_path())
    except OSError:
        pass
    return killed


def forget_owner():
    try:
        os.remove(_owner_path())
    except OSError:
        pass
