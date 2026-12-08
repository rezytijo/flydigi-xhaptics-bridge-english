"""Path resolution shared by the GUI, the bridge and the installer logic."""
import os
import sys

# Former PowerShell toolkit (1.x) installation root. Only used to detect and
# clean up remnants of that installation; the new app never writes here.
LEGACY_ROOT = r"C:\X-Haptic-Bridge"
LEGACY_TASK = "X-Haptic-Bridge-Win2"
TASK_NAME = "X-Haptic-Bridge"
BACKUP_ROOT = r"C:\X-Haptic-Bridge-Backup"

GUI_EXE = "X-Haptic-Bridge.exe"
SERVER_EXE = "server.exe"
WRITER_EXE = "k5_writer.exe"


def frozen():
    return bool(getattr(sys, "frozen", False))


def app_dir():
    """Directory holding the executables, app.ini, motor_config.json and the
    bridge runtime logs (the bridge has always written next to itself)."""
    if frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _env_dir(var, fallback):
    base = os.environ.get(var) or os.path.expanduser(fallback)
    return os.path.join(base, "X-Haptic-Bridge")


def data_dir():
    """Per-user settings (theme, language, notifications). Writable without
    elevation; the elevated instance of the same user resolves the same path."""
    d = _env_dir("APPDATA", "~")
    os.makedirs(d, exist_ok=True)
    return d


def cache_dir():
    """Download cache for vendor installers (kept on failure for diagnosis)."""
    d = os.path.join(_env_dir("LOCALAPPDATA", "~"), "downloads")
    os.makedirs(d, exist_ok=True)
    return d


def reports_dir():
    d = os.path.join(_env_dir("LOCALAPPDATA", "~"), "reports")
    os.makedirs(d, exist_ok=True)
    return d


def in_app(*parts):
    return os.path.join(app_dir(), *parts)


def ui_dir():
    if frozen():
        for c in (os.path.join(getattr(sys, "_MEIPASS", ""), "ui"), in_app("ui")):
            if os.path.isdir(c):
                return c
    return in_app("ui")


def gui_command(*args):
    """Command line that relaunches this GUI (frozen exe or source script)."""
    if frozen():
        return [os.path.abspath(sys.executable)] + list(args)
    return [sys.executable, in_app("app.py")] + list(args)


def is_installed_copy():
    """True when running from an Inno Setup installation (uninstaller present)."""
    d = app_dir()
    try:
        return any(n.lower().startswith("unins") and n.lower().endswith(".exe")
                   for n in os.listdir(d))
    except OSError:
        return False
