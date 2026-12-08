"""app.ini + motor_config.json management (paths, backend, slot, haptics).

motor_config.json is hot-reloaded by the bridge server (~1 s), so writes must
stay atomic: unique temp file + os.replace, serialized in-process. The salvage
logic mirrors panel_web's (double-tail JSON from interleaved writers).
"""
import configparser
import json
import os
import threading
import time

from . import paths

INI_NAME = "app.ini"
CFG_NAME = "motor_config.json"
DEFAULTS_NAME = "motor_config.defaults.json"

_WLOCK = threading.Lock()

BACKENDS = ("xinput", "k5")

# Basic haptic controls exposed in the simple UI. Ranges are enforced here,
# the UI sliders are only a view.
BASIC_SPEC = {
    "strength": (0, 200, False),
    "xi_left_gain": (0, 200, False),
    "xi_right_gain": (0, 200, False),
}

PRESETS = {
    "soft": {"strength": 70, "xi_left_gain": 80, "xi_right_gain": 80},
    "balanced": {"strength": 100, "xi_left_gain": 100, "xi_right_gain": 100},
    "strong": {"strength": 140, "xi_left_gain": 120, "xi_right_gain": 120},
}

# Keys that describe the machine rather than the feel; preserved on import/reset.
MACHINE_KEYS = ("output_backend", "xinput_index", "xinput_vid", "xinput_pid", "engine_wave")


def ini_path():
    return paths.in_app(INI_NAME)


def cfg_path():
    return paths.in_app(CFG_NAME)


def defaults_path():
    return paths.in_app(DEFAULTS_NAME)


# --------------------------------------------------------------------------
# app.ini
# --------------------------------------------------------------------------
def read_ini():
    d = {"usbip": "", "engine": "", "engine_dir": "", "python": "", "fakegame": "", "watchdog_engine": 1}
    cp = configparser.ConfigParser()
    try:
        cp.read(ini_path(), encoding="utf-8")
    except Exception:
        return d
    if cp.has_section("paths"):
        for k in ("usbip", "engine", "engine_dir", "python", "fakegame"):
            d[k] = (cp.get("paths", k, fallback="") or "").strip()
    try:
        d["watchdog_engine"] = cp.getint("watchdog", "engine", fallback=1)
    except Exception:
        pass
    return d


def write_ini(usbip=None, engine=None, engine_dir=None):
    """Update [paths] keeping every other key/section (python, fakegame, watchdog)."""
    cp = configparser.ConfigParser()
    try:
        cp.read(ini_path(), encoding="utf-8")
    except Exception:
        cp = configparser.ConfigParser()
    if not cp.has_section("paths"):
        cp.add_section("paths")
    for k, v in (("usbip", usbip), ("engine", engine), ("engine_dir", engine_dir)):
        if v is not None:
            cp.set("paths", k, v)
    for k in ("python", "fakegame"):
        if not cp.has_option("paths", k):
            cp.set("paths", k, "")
    backup(ini_path())
    tmp = ini_path() + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        cp.write(f)
    os.replace(tmp, ini_path())


def backup(path):
    if os.path.isfile(path):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        bdir = os.path.join(os.path.dirname(path), "backup")
        try:
            os.makedirs(bdir, exist_ok=True)
            dst = os.path.join(bdir, "%s.%s.bak" % (os.path.basename(path), stamp))
            with open(path, "rb") as s, open(dst, "wb") as d:
                d.write(s.read())
            _prune(bdir, os.path.basename(path), keep=10)
        except OSError:
            pass


def _prune(bdir, prefix, keep):
    try:
        files = sorted(n for n in os.listdir(bdir) if n.startswith(prefix))
        for n in files[:-keep]:
            os.remove(os.path.join(bdir, n))
    except OSError:
        pass


# --------------------------------------------------------------------------
# motor_config.json
# --------------------------------------------------------------------------
def write_cfg_atomic(cfg, path=None):
    path = path or cfg_path()
    tmp = "%s.tmp.%d.%d" % (path, os.getpid(), int(time.time() * 1000))
    with _WLOCK:
        try:
            f = open(tmp, "w", encoding="utf-8")
        except PermissionError:
            # Installed copy: the folder is admin-only but the installer grants Users
            # modify on motor_config.json itself, so rewrite it in place (the bridge's
            # hot-reload tolerates and retries a torn read).
            data = json.dumps(cfg, ensure_ascii=False, indent=1)
            with open(path, "r+", encoding="utf-8") as g:
                g.write(data)
                g.truncate()
            return
        with f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        for _ in range(6):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                time.sleep(0.02)
        else:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise PermissionError("motor_config.json is locked by another process")


def load_cfg(path=None):
    """(cfg dict or None, repaired flag)."""
    path = path or cfg_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
    except Exception:
        return None, False
    try:
        v = json.loads(raw)
        return (v if isinstance(v, dict) else None), False
    except Exception:
        pass
    for trim in range(1, 6):
        try:
            v = json.loads(raw[:len(raw) - trim])
        except Exception:
            continue
        if isinstance(v, dict):
            try:
                write_cfg_atomic(v, path)
            except Exception:
                pass
            return v, True
    return None, False


def load_defaults():
    v, _ = load_cfg(defaults_path())
    return v or {}


def ensure_defaults_file():
    """Keep a pristine copy of the shipped motor_config.json for Reset."""
    if os.path.isfile(defaults_path()):
        return True
    cfg, _ = load_cfg()
    if cfg is None:
        return False
    clean = {k: v for k, v in cfg.items() if k not in MACHINE_KEYS}
    try:
        write_cfg_atomic(clean, defaults_path())
        return True
    except Exception:
        return False


def set_keys(patch):
    cfg, _ = load_cfg()
    if cfg is None:
        cfg = load_defaults()
        if not cfg:
            raise ValueError("motor_config.json is missing or damaged and no defaults are available")
    cfg.update(patch)
    write_cfg_atomic(cfg)
    return cfg


def clamp_basic(key, value):
    lo, hi, is_float = BASIC_SPEC[key]
    v = float(value) if is_float else int(round(float(value)))
    return max(lo, min(hi, v))


def haptics_view(cfg=None):
    cfg = cfg if cfg is not None else (load_cfg()[0] or {})
    view = {
        "backend": str(cfg.get("output_backend", "k5") or "k5").lower(),
        "slot": _int(cfg.get("xinput_index", -1), -1),
        "strength": _int(cfg.get("strength", 100), 100),
        "xi_left_gain": _int(cfg.get("xi_left_gain", 100), 100),
        "xi_right_gain": _int(cfg.get("xi_right_gain", 100), 100),
    }
    view["preset"] = detect_preset(view)
    return view


def detect_preset(view):
    for name, p in PRESETS.items():
        if all(int(view.get(k, -1)) == v for k, v in p.items()):
            return name
    return "custom"


def apply_preset(name):
    if name not in PRESETS:
        raise ValueError("Unknown preset")
    return set_keys(dict(PRESETS[name]))


def set_backend(backend):
    if backend not in BACKENDS:
        raise ValueError("Unsupported output backend")
    return set_keys({"output_backend": backend})


def set_slot(slot):
    slot = int(slot)
    if slot not in (-1, 0, 1, 2, 3):
        raise ValueError("XInput slot must be 0-3")
    patch = {"xinput_index": slot, "xinput_vid": "", "xinput_pid": ""}
    if slot >= 0:
        # Remember WHICH controller was chosen: slot numbers change when the bridge
        # restarts or a pad reconnects (the virtual APEX 6 Pro is an XInput slot too).
        from . import xinput
        ident = xinput.identify(slot)
        if ident.get("ids_reliable"):
            if (ident["vid"], ident["pid"]) == xinput.VIRTUAL_ID:
                raise ValueError("That slot is the bridge's own virtual APEX 6 Pro; choose the physical controller")
            patch.update(xinput_vid="%04X" % ident["vid"], xinput_pid="%04X" % ident["pid"])
    return set_keys(patch)


def remember_identity():
    """Upgrade a slot-only selection (xinput_index) to an identity selection by
    recording the VID/PID of the physical controller it currently resolves to.
    Returns the recorded "VID:PID" or None. Safe to call at every start."""
    cfg, _ = load_cfg()
    if not cfg or str(cfg.get("output_backend", "")).lower() != "xinput":
        return None
    from . import xinput
    if xinput.parse_id(cfg.get("xinput_vid"), cfg.get("xinput_pid")):
        return None
    try:
        if int(cfg.get("xinput_index", -1)) not in (0, 1, 2, 3):
            return None
    except (TypeError, ValueError):
        return None
    present = xinput.present_map()
    slot = xinput.effective_slot(cfg, present)
    ident = present.get(slot) if slot >= 0 else None
    if not ident or ident == xinput.VIRTUAL_ID:
        return None
    set_keys({"xinput_index": slot, "xinput_vid": "%04X" % ident[0], "xinput_pid": "%04X" % ident[1]})
    return "%04X:%04X" % ident


def reset_to_defaults():
    defaults = load_defaults()
    if not defaults:
        raise ValueError("Default configuration is not available")
    cur, _ = load_cfg()
    keep = {k: cur[k] for k in MACHINE_KEYS if cur and k in cur}
    new = dict(defaults)
    new.update(keep)
    backup(cfg_path())
    write_cfg_atomic(new)
    return new


def export_to(path):
    cfg, _ = load_cfg()
    if cfg is None:
        raise ValueError("Current configuration cannot be read")
    payload = {"x_haptic_bridge_config": 1, "exported": time.strftime("%Y-%m-%d %H:%M:%S"), "config": cfg}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=1, ensure_ascii=False)
    return path


def import_from(path):
    """Import a previously exported file (or a raw motor_config.json).
    Only keys that already exist in the current/default config are accepted and
    values must keep their JSON type, so a hostile or broken file cannot inject
    unknown settings. Machine keys (backend/slot) are kept from this PC."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict) and isinstance(data.get("config"), dict):
        data = data["config"]
    if not isinstance(data, dict):
        raise ValueError("The file is not a configuration object")
    cur, _ = load_cfg()
    cur = cur or load_defaults()
    known = dict(load_defaults())
    known.update(cur)
    accepted, rejected = {}, []
    for k, v in data.items():
        if k in MACHINE_KEYS:
            continue
        if k not in known or not _same_kind(known[k], v):
            rejected.append(k)
            continue
        accepted[k] = v
    if not accepted:
        raise ValueError("No compatible settings were found in the file")
    backup(cfg_path())
    cur.update(accepted)
    write_cfg_atomic(cur)
    return {"accepted": len(accepted), "rejected": rejected}


def _same_kind(a, b):
    num = (int, float)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) == isinstance(b, bool) or (isinstance(b, num) and isinstance(a, num))
    if isinstance(a, num):
        return isinstance(b, num)
    return type(a) is type(b)


def _int(v, d):
    try:
        return int(v)
    except Exception:
        return d


def validate():
    """Configuration readiness: list of (ok, message) tuples."""
    issues = []
    ini = read_ini()
    for k in ("usbip", "engine"):
        p = ini.get(k)
        if not p:
            issues.append((False, "app.ini: '%s' path is empty" % k))
        elif not os.path.isfile(p):
            issues.append((False, "app.ini: %s not found (%s)" % (k, p)))
    cfg, repaired = load_cfg()
    if cfg is None:
        issues.append((False, "motor_config.json missing or invalid"))
    else:
        if repaired:
            issues.append((True, "motor_config.json was damaged and has been repaired"))
        if str(cfg.get("output_backend", "k5")).lower() not in BACKENDS:
            issues.append((False, "output_backend must be 'xinput' or 'k5'"))
        if _int(cfg.get("xinput_index", -1), 99) not in (-1, 0, 1, 2, 3):
            issues.append((False, "xinput_index must be -1..3"))
    return issues
