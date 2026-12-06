"""Unified, filterable view over the bridge's log files.

Reads files incrementally (byte offsets) so the live log view costs one small
read per file per refresh. Levels are inferred from content because the bridge
logs are free-form text.
"""
import logging
import os
import re
import time

from . import paths, translate

BRIDGE_LOGS = ["toolkit.log", "srv_out.log", "stats.log", "diag.log", "hotplug.log",
               "engine_wave.log", "app_error.log", "watchdog.log", "autorun-error.log", "srv_err.log"]
CLEARABLE_SUFFIXES = (".log", ".log.1")

_ERR = re.compile(r"traceback|error|exception|failed|失败|异常|错误|\bfail\b|winerror|refused|forcibly closed", re.I)
_WARN = re.compile(r"warn|⚠|跳过|skipped|cooldown|冷却|timeout|断线|静默|stall|停帧|离线|offline|retry", re.I)
_DEBUG = re.compile(r"\[park-stat\]|^\s*xin s\d|frames=|\burb|maxlat=", re.I)

_LOGGER = None


def logger():
    """Application log (toolkit.log next to the executables; falls back to the
    per-user data folder when the install folder is read-only)."""
    global _LOGGER
    if _LOGGER is not None:
        return _LOGGER
    lg = logging.getLogger("xhaptic")
    lg.setLevel(logging.DEBUG)
    for target in (paths.in_app("toolkit.log"), os.path.join(paths.data_dir(), "toolkit.log")):
        try:
            _rotate(target, 2 * 1024 * 1024)
            h = logging.FileHandler(target, encoding="utf-8")
            h.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
            lg.addHandler(h)
            break
        except OSError:
            continue
    _LOGGER = lg
    return lg


def _rotate(path, limit):
    try:
        if os.path.getsize(path) > limit:
            old = path + ".1"
            if os.path.exists(old):
                os.remove(old)
            os.replace(path, old)
    except OSError:
        pass


# The USB/IP client closing its socket (list/detach/failed attach) is reported by the
# server as "client error: [WinError 10054]". That is a disconnect, not a fault.
_BENIGN = re.compile(r"client error: \[WinError 1005[34]\]|ConnectionResetError|ConnectionAbortedError", re.I)


def classify(line):
    if _BENIGN.search(line):
        return "info"
    if re.search(r"\]\s+ERROR\b", line) or _ERR.search(line):
        return "error"
    if re.search(r"\]\s+WARNING\b", line) or _WARN.search(line):
        return "warning"
    if re.search(r"\]\s+DEBUG\b", line) or _DEBUG.search(line):
        return "debug"
    return "info"


def log_files():
    res = []
    for name in BRIDGE_LOGS:
        for base in (paths.app_dir(), paths.data_dir()):
            p = os.path.join(base, name)
            if os.path.isfile(p):
                res.append(p)
    return res


class LogReader(object):
    """Incremental multi-file reader. ``poll()`` returns new entries only."""

    def __init__(self, max_initial=400, max_bytes_initial=64 * 1024):
        self.offsets = {}
        self.max_initial = max_initial
        self.max_bytes_initial = max_bytes_initial
        self.seq = 0

    def poll(self, lang="en"):
        out = []
        for p in log_files():
            try:
                size = os.path.getsize(p)
            except OSError:
                continue
            off = self.offsets.get(p)
            if off is None or off > size:
                off = max(0, size - self.max_bytes_initial)
            if size == off:
                self.offsets[p] = off
                continue
            try:
                with open(p, "rb") as f:
                    f.seek(off)
                    data = f.read(min(size - off, 512 * 1024))
                    self.offsets[p] = off + len(data)
            except OSError:
                continue
            text = data.decode("utf-8", "replace")
            lines = text.splitlines()
            if off and not text.startswith("\n") and lines and off == max(0, size - self.max_bytes_initial):
                lines = lines[1:]  # first line of a tail read is usually partial
            name = os.path.basename(p)
            mtime = os.path.getmtime(p)
            for line in lines[-self.max_initial:]:
                if not line.strip():
                    continue
                self.seq += 1
                out.append({"id": self.seq, "file": name, "level": classify(line), "text": line,
                            "summary": translate.translate(line, lang), "mtime": mtime})
        return out


def filter_entries(entries, levels=None, query=""):
    q = (query or "").lower()
    res = []
    for e in entries:
        if levels and e["level"] not in levels:
            continue
        if q and q not in e["text"].lower() and q not in (e.get("summary") or "").lower():
            continue
        res.append(e)
    return res


def clear_logs():
    """Deletes application log files (never configuration). Returns count."""
    n = 0
    for base in (paths.app_dir(), paths.data_dir()):
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for name in names:
            if name.lower().endswith(CLEARABLE_SUFFIXES) or name == "k5_probe.log":
                p = os.path.join(base, name)
                try:
                    if name == "toolkit.log":
                        open(p, "w").close()
                    else:
                        os.remove(p)
                    n += 1
                except OSError:
                    try:
                        open(p, "w").close()  # file in use by the server: truncate
                        n += 1
                    except OSError:
                        pass
    return n


def tail(path, lines=30):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 16384))
            return f.read().decode("utf-8", "replace").splitlines()[-lines:]
    except OSError:
        return []


def last_line(path):
    t = tail(path, 3)
    t = [x for x in t if x.strip()]
    return t[-1] if t else ""


def file_age(path):
    try:
        return time.time() - os.path.getmtime(path)
    except OSError:
        return None
