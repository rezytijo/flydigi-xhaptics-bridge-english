# app.py — X-Haptic Bridge Toolkit entry point (PyInstaller: X-Haptic-Bridge.exe)
#
# Packaged as X-Haptic-Bridge.exe (dashboard + orchestration) + server.exe
# (USB/IP virtual device) + k5_writer.exe (isolated HID writer).
#
# 2.0 changes:
#   * The bridge no longer starts implicitly when the window opens; it is a
#     guarded Start/Stop/Restart state machine (toolkit/bridge.py) driven by
#     the dashboard, the tray menu, --start or the --autostart task.
#   * Closing the window hides it to the system tray (configurable); Exit
#     from the tray stops the bridge and quits.
#   * USB/IP Win2 is the primary client; legacy usbip-win syntax is detected
#     automatically (toolkit/usbip.py).
#   * A second launch focuses the running window instead of a message box.
#
# Historical notes kept from the original implementation:
#   * Every external process runs with CREATE_NO_WINDOW, and errors are written
#     to app_error.log: a windowed exe must never flash consoles or tracebacks.
#   * Single instance is mandatory: two chains writing to one dongle doubled
#     the write rate into the range that froze the engine.
import argparse
import os
import sys
import threading
import time
import traceback

if getattr(sys, "frozen", False):
    BASE = os.path.dirname(sys.executable)
else:
    BASE = os.path.dirname(os.path.abspath(__file__))
    if BASE not in sys.path:
        sys.path.insert(0, BASE)

from toolkit import APP_NAME, autostart, config, logs, notify, settings, winapi  # noqa: E402
from toolkit.bridge import BridgeService  # noqa: E402

ERR_LOG = os.path.join(BASE, "app_error.log")
MUTEX_NAME = "apex-haptic-bridge-singleton"   # unchanged so 1.x builds also see us
STARTUP_ISSUES = []
_SEEN_ISSUES = set()

SERVICE = None
NOTIFIER = notify.Notifier()


def log_error(label, exc=None):
    """Exceptions go to a log file (windowed mode has no console; never a dialog)."""
    try:
        with open(ERR_LOG, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), label))
            if exc is not None:
                f.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
            f.write("\n")
    except Exception:
        pass


def note(label, exc=None):
    key = (label, type(exc).__name__ if exc is not None else "")
    if key in _SEEN_ISSUES:
        return
    _SEEN_ISSUES.add(key)
    STARTUP_ISSUES.append(label if exc is None else "%s: %r" % (label, exc))
    log_error(label, exc)


def _check_ini():
    ini = config.read_ini()
    missing = [n for n in ("usbip", "engine") if not ini.get(n)]
    if missing:
        STARTUP_ISSUES.append("app.ini paths not configured: %s (open Fix & Install to set them up)" % ", ".join(missing))


# ---- compatibility surface for panels/tools that imported these from app.py ----
def quick_cycle():
    return SERVICE.quick_cycle()


def reload_inline():
    return SERVICE.reload_inline()


def server_start():
    return SERVICE.server_start()


def server_stop():
    return SERVICE.server_stop()


def engine_start():
    return SERVICE.engine_start()


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="X-Haptic-Bridge", add_help=True)
    ap.add_argument("--start", action="store_true", help="start the bridge after the dashboard opens")
    ap.add_argument("--autostart", action="store_true", help="launched by the sign-in task")
    ap.add_argument("--tray", action="store_true", help="start hidden in the system tray")
    ap.add_argument("--page", default="", help="open a dashboard page (overview, requirements, ...)")
    ap.add_argument("--elevated", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--legacy-panel", action="store_true", help="use the basic Tk panel")
    args, _ = ap.parse_known_args(argv)
    return args


def main(argv=None):
    global SERVICE
    args = parse_args(sys.argv[1:] if argv is None else argv)
    inst = winapi.SingleInstance(MUTEX_NAME)
    if not inst.primary and args.elevated:
        inst.wait_primary(15)          # previous unelevated instance is shutting down
    if not inst.primary:
        if not inst.signal_primary():
            winapi.message_box("X-Haptic Bridge is already running.\n\nUse the tray icon to open the dashboard.",
                               APP_NAME)
        return 0

    logs.logger().info("starting %s args=%s admin=%s", APP_NAME, vars(args), winapi.is_admin())
    _check_ini()
    config.ensure_defaults_file()
    SERVICE = BridgeService(notifier=NOTIFIER, issues=STARTUP_ISSUES)
    try:
        SERVICE.cleanup_orphans()
    except Exception as e:
        log_error("orphan cleanup failed", e)
    try:
        ident = config.remember_identity()
        if ident:
            note("Output controller is now tracked by identity %s (slot numbers may change)" % ident)
    except Exception as e:
        log_error("controller identity migration failed", e)
    prefs = settings.load()

    if args.autostart:
        if not autostart.is_verified():
            autostart.record_result(False, "manual validation not recorded")
            note("Automatic start skipped: manual validation has not been recorded")
        else:
            SERVICE.start(source="autostart")
    elif args.start or prefs.get("start_bridge_on_launch"):
        SERVICE.start(source="launch")

    try:
        if args.legacy_panel:
            raise RuntimeError("legacy panel requested")
        import panel_web
        panel_web.run(SERVICE, NOTIFIER, inst, args, issues=list(STARTUP_ISSUES))
    except Exception as e:
        note("Web dashboard unavailable, falling back to the basic panel", e)
        _run_tk_fallback()
    finally:
        try:
            SERVICE.stop(wait=True, quiet=True)
        except Exception as e:
            log_error("stop on exit failed", e)
    return 0


def _run_tk_fallback():
    """Basic Tk panel (no WebView2): keeps the original behaviour of starting the
    chain immediately, because that panel has no Start button."""
    if SERVICE.state not in ("starting", "running"):
        SERVICE.start(source="fallback")
    import motor_panel
    p = motor_panel.Panel(recycler=quick_cycle, reloader=reload_inline)
    for msg in STARTUP_ISSUES:
        p.plog("! " + msg)
    p.run()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:
        log_error("Unhandled exception (X-Haptic-Bridge.exe exiting)", e)
        sys.exit(1)
