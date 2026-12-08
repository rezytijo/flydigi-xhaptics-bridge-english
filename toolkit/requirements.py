"""Requirement checks (former Show-Requirements / Test-Win2 / Test-ConfigReady).

Each requirement reports name, expected and installed versions, a status and
the repair action. Status values: ok | missing | mismatch | warning | info.
Only blocking statuses (missing, mismatch) make the system "not ready".
"""
import os
import time

from . import config, engine, paths, pwsh, usbip, winapi, xinput

BLOCKING = ("missing", "mismatch")


def _req(rid, name, expected, installed, status, detail="", action=None, shared=False, tip=""):
    return {"id": rid, "name": name, "expected": expected, "installed": installed or "—",
            "status": status, "detail": detail, "action": action if status != "ok" else None,
            "shared": shared, "tip": tip}


def check_windows():
    o = winapi.os_info()
    ok = o["major"] >= 10 and o["build"] >= 17763 and o["x64"]
    installed = "%s build %d (%s)" % (o["name"], o["build"], o["arch"] or "?")
    return _req("windows", "Windows 10/11 x64", "Windows 10 1809+ x64", installed,
                "ok" if ok else "mismatch",
                "" if ok else "Native x64 Windows 10 (1809 or newer) or Windows 11 is required.",
                tip="ARM64 and 32-bit Windows are not supported by the USB/IP driver.")


def check_powershell():
    rt = pwsh.runtimes()
    if rt["desktop"]:
        return _req("powershell", "Windows PowerShell 5.1", "5.1", "Available", "ok",
                    tip="Used for driver, scheduled task and signature checks. Execution policy is never changed.")
    if rt["core"]:
        return _req("powershell", "Windows PowerShell 5.1", "5.1", "Only PowerShell 7", "warning",
                    "Driver checks may be limited without Windows PowerShell 5.1.")
    return _req("powershell", "Windows PowerShell 5.1", "5.1", "", "missing",
                "Windows PowerShell 5.1 is part of Windows; repair Windows features to restore it.")


def check_webview2():
    try:
        import winreg
        for root, key in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
                          (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}")):
            try:
                with winreg.OpenKey(root, key) as k:
                    v = str(winreg.QueryValueEx(k, "pv")[0])
                    if v and v != "0.0.0.0":
                        return _req("webview2", "Microsoft Edge WebView2 Runtime", "Evergreen", v, "ok")
            except OSError:
                continue
    except ImportError:
        pass
    return _req("webview2", "Microsoft Edge WebView2 Runtime", "Evergreen", "", "warning",
                "Not found in the registry. The dashboard falls back to a basic panel without it.")


def check_legacy(packages=None):
    pk = usbip.legacy_driver_packages() if packages is None else packages
    if not pk:
        return _req("legacy", "No legacy USB/IP driver", "Not installed", "Not installed", "ok",
                    tip="usbip-win 0.3.x needs test-signing and conflicts with USB/IP Win2.")
    names = ", ".join("%s (%s)" % (p["published"] or "?", p["original"]) for p in pk)
    return _req("legacy", "No legacy USB/IP driver", "Not installed", "Installed: " + names, "mismatch",
                "Remove the legacy usbip-win driver from the Uninstall page, then restart Windows.",
                action="uninstall_legacy")


def check_win2(ini_usbip):
    reg = usbip.win2_registration()
    client = usbip.Client(usbip.default_client_path(ini_usbip))
    rows = []
    if reg and not reg.get("client_present") and not client.available:
        rows.append(_req("usbip_win2", "USB/IP Win2", usbip.WIN2_VERSION, "%s (files missing)" % reg["version"], "missing",
                         "USB/IP Win2 is registered in Windows, but its program folder (%s) no longer exists. "
                         "Fix reinstalls it to repair the installation." % (reg["location"] or "unknown"),
                         action="install_usbip", shared=True,
                         tip="The usbip.exe client is gone although the driver may still be loaded. "
                             "Re-running the official Win2 installer restores it."))
    elif reg:
        ok_ver = reg["version"].startswith(usbip.WIN2_VERSION)
        rows.append(_req("usbip_win2", "USB/IP Win2", usbip.WIN2_VERSION, reg["version"],
                         "ok" if ok_ver else "mismatch",
                         "" if ok_ver else "A different USB/IP Win2 version is installed; it is shared, so it is not replaced automatically.",
                         action="install_usbip", shared=True,
                         tip="Signed USB/IP client and driver used to attach the virtual controller."))
    elif client.flavor == "legacy":
        rows.append(_req("usbip_win2", "USB/IP Win2", usbip.WIN2_VERSION, "Legacy usbip-win client", "warning",
                         "Legacy client configured. It still works if its test-signed driver is active; Win2 is recommended.",
                         action="install_usbip", shared=True))
    else:
        rows.append(_req("usbip_win2", "USB/IP Win2", usbip.WIN2_VERSION, "", "missing",
                         "Required to attach the virtual controller.", action="install_usbip", shared=True,
                         tip="Downloaded from github.com/vadimgrn/usbip-win2 and verified by SHA-256."))
    if reg or client.flavor == "win2":
        st = usbip.service_state()
        status = {"running": "ok", "stopped": "warning", "missing": "missing"}.get(st, "warning")
        rows.append(_req("usbip_driver", "USB/IP Win2 driver (usbip2_ude)", "Running", st.capitalize(), status,
                         {"stopped": "Driver installed but not running. Restart Windows to activate it.",
                          "missing": "Driver service is not registered. Repair USB/IP Win2."}.get(st, ""),
                         action="reboot" if st == "stopped" else "install_usbip", shared=True))
        if st == "running":
            nodes = usbip.vhci_nodes()
            if len(nodes) > 1:
                rows.append(_req("usbip_vhci", "USB/IP virtual host controller", "1", "%d instances" % len(nodes),
                                 "mismatch",
                                 "Duplicate USB/IP host controllers (%s). Attach fails with 'Multiple instances of "
                                 "VHCI device interface found'. Fix removes the extra one." % ", ".join(nodes),
                                 action="configure", shared=True,
                                 tip="Usually left behind when USB/IP Win2 is installed again over an existing "
                                     "installation. The first controller is kept."))
            elif not nodes:
                rows.append(_req("usbip_vhci", "USB/IP virtual host controller", "1", "0 instances", "missing",
                                 "The driver is loaded but its host controller device is missing. Fix reinstalls "
                                 "USB/IP Win2.", action="install_usbip", shared=True))
    return rows, client


def check_engine(ini_engine):
    exe = engine.resolve_exe(ini_engine)
    v = engine.version(exe)
    if not v:
        return _req("engine", "Flydigi xHaptics Engine", engine.EXPECTED_VERSION, "", "missing",
                    "Converts game audio into haptic signals.", action="install_engine", shared=True,
                    tip="Downloaded from the official Flydigi CDN and verified by SHA-256.")
    if v != engine.EXPECTED_VERSION:
        return _req("engine", "Flydigi xHaptics Engine", engine.EXPECTED_VERSION, v, "mismatch",
                    "The bridge is pinned to engine 5.0.2.12 (frame layout changes between versions). Uninstall this version first.",
                    action="install_engine", shared=True)
    return _req("engine", "Flydigi xHaptics Engine", engine.EXPECTED_VERSION, v, "ok", shared=True)


def check_bridge(backend):
    server = paths.in_app(paths.SERVER_EXE)
    src = paths.in_app("usbip_apex6.py")
    have_server = os.path.isfile(server) or (not paths.frozen() and os.path.isfile(src))
    rows = [_req("bridge", "Bridge server", "Included", "Present" if have_server else "", "ok" if have_server else "missing",
                 "" if have_server else "server.exe is missing from the application folder. Reinstall or repair the app.",
                 action="repair_app")]
    if backend == "k5":
        writer = paths.in_app(paths.WRITER_EXE)
        ok = os.path.isfile(writer) or (not paths.frozen() and os.path.isfile(paths.in_app("k5_writer.py")))
        rows.append(_req("writer", "K5 writer process", "Included", "Present" if ok else "", "ok" if ok else "missing",
                         action="repair_app"))
    return rows


def check_config():
    issues = config.validate()
    bad = [m for ok, m in issues if not ok]
    if bad:
        return _req("config", "Configuration", "Valid", "Needs attention", "missing", "; ".join(bad), action="configure")
    return _req("config", "Configuration", "Valid", "Valid", "ok")


def controller_selected(cfg):
    try:
        if int(cfg.get("xinput_index", -1)) in (0, 1, 2, 3):
            return True
    except Exception:
        pass
    return bool(xinput.parse_id(cfg.get("xinput_vid"), cfg.get("xinput_pid")))


def check_controller(cfg):
    backend = str(cfg.get("output_backend", "k5")).lower()
    if backend != "xinput":
        return _req("controller", "Output controller", "Flydigi APEX 5 (k5)", "k5 backend", "info",
                    "The k5 backend writes directly to a wired Flydigi APEX 5.")
    if not controller_selected(cfg):
        return _req("controller", "Output controller", "Selected XInput slot", "Not selected", "missing",
                    "Choose your physical controller so haptics never loop into the virtual device.",
                    action="controllers")
    slot = xinput.effective_slot(cfg)
    st = xinput.state_dict(slot) if slot >= 0 else {"connected": False}
    if not st["connected"]:
        # Not a system problem: the pad is simply off / asleep / unplugged right now.
        # Shown as information so a healthy setup never carries a permanent warning;
        # the row turns OK by itself as soon as the controller is switched on.
        return _req("controller", "Output controller", "Connected", "Controller off or not connected", "info",
                    "Turn on or connect your controller before playing.", action="controllers")
    return _req("controller", "Output controller", "Connected", "Slot %d connected" % slot, "ok")


def summarize(items):
    blocking = [i for i in items if i["status"] in BLOCKING]
    return {"ready": not blocking, "blocking": len(blocking),
            "warnings": len([i for i in items if i["status"] == "warning"]),
            "reboot_required": any(i["action"] == "reboot" for i in items)}


def refresh_controller(data, cfg):
    """Re-evaluate only the (cheap, fast-changing) controller row of a previous
    scan, so the Requirements badge follows the controller being switched on or
    off without a full rescan. Updates ``data`` in place and returns it."""
    if not data or not data.get("items"):
        return data
    try:
        row = check_controller(cfg)
    except Exception:
        return data
    data["items"] = [row if i.get("id") == "controller" else i for i in data["items"]]
    data.update(summarize(data["items"]))
    return data


def scan(include_legacy=True):
    """Full requirement scan (runs in a background thread; ~1-5 s)."""
    t0 = time.time()
    ini = config.read_ini()
    cfg = config.load_cfg()[0] or {}
    backend = str(cfg.get("output_backend", "k5")).lower()
    items = [check_windows(), check_powershell(), check_webview2()]
    if include_legacy:
        items.append(check_legacy())
    win2_rows, client = check_win2(ini.get("usbip", ""))
    items += win2_rows
    items.append(check_engine(ini.get("engine", "")))
    items += check_bridge(backend)
    items.append(check_config())
    items.append(check_controller(cfg))
    return dict(summarize(items), **{
        "items": items,
        "admin": winapi.is_admin(),
        "usbip_flavor": client.flavor,
        "scanned_at": time.strftime("%H:%M:%S"),
        "duration_s": round(time.time() - t0, 1),
    })


def fixable(items):
    """Requirement ids that Fix All can repair automatically."""
    auto = {"install_usbip", "install_engine", "configure"}
    return [i["id"] for i in items if i["status"] in BLOCKING and i["action"] in auto]
