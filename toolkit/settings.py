"""Per-user application settings (theme, language, tray, notifications)."""
import json
import os
import threading
import time

from . import paths

DEFAULTS = {
    "theme": "dark",                 # dark | light
    "language": "en",                # en | id
    "close_to_tray": True,           # closing the window keeps the app in the tray
    "start_minimized": False,
    "start_bridge_on_launch": False,
    "check_updates": True,           # check GitHub releases at startup and every 12 h
    "notifications": {
        "controller_connected": True,
        "controller_disconnected": True,
        "bridge_started": True,
        "bridge_stopped": True,
        "bridge_error": True,
        "restart_required": True,
    },
    "first_run_done": False,
}

_LOCK = threading.Lock()


def _path():
    return os.path.join(paths.data_dir(), "settings.json")


def _merge(base, extra):
    out = dict(base)
    for k, v in (extra or {}).items():
        if k not in base:
            continue
        if isinstance(base[k], dict) and isinstance(v, dict):
            out[k] = _merge(base[k], v)
        elif isinstance(base[k], bool):
            out[k] = bool(v)
        elif type(v) is type(base[k]):
            out[k] = v
    return out


def load():
    try:
        with open(_path(), "r", encoding="utf-8") as f:
            return _merge(DEFAULTS, json.load(f))
    except Exception:
        return json.loads(json.dumps(DEFAULTS))


def save(data):
    merged = _merge(DEFAULTS, data)
    p = _path()
    tmp = "%s.%d.%d.tmp" % (p, os.getpid(), int(time.time() * 1000))
    with _LOCK:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(merged, f, indent=1, ensure_ascii=False)
        os.replace(tmp, p)
    return merged


def update(patch):
    cur = load()
    for k, v in (patch or {}).items():
        if isinstance(cur.get(k), dict) and isinstance(v, dict):
            cur[k].update(v)
        else:
            cur[k] = v
    return save(cur)


def reset():
    try:
        os.remove(_path())
    except OSError:
        pass
