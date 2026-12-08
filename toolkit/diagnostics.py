"""Full diagnostic report grouped for humans, with raw details on demand."""
import os
import platform
import time

from . import VERSION, autostart, config, engine, logs, paths, requirements, usbip, winapi, xinput

GROUPS = ["System", "Drivers", "USB/IP", "Bridge Server", "Flydigi Engine", "Controllers",
          "Configuration", "Startup", "Crash History"]


def _item(label, value, status="info"):
    return {"label": label, "value": str(value), "status": status}


def run_full(bridge_snapshot=None):
    t0 = time.time()
    rep = {g: [] for g in GROUPS}
    raw = []
    o = winapi.os_info()
    rep["System"] += [
        _item("Operating system", "%s build %d (%s)" % (o["name"], o["build"], o["arch"]),
              "ok" if o["x64"] and o["build"] >= 17763 else "error"),
        _item("Administrator", "Yes" if winapi.is_admin() else "No", "ok" if winapi.is_admin() else "warning"),
        _item("Toolkit version", VERSION),
        _item("Application folder", paths.app_dir()),
        _item("Python runtime", "%s (%s)" % (platform.python_version(), "frozen" if paths.frozen() else "source")),
    ]
    req = requirements.scan()
    by = {i["id"]: i for i in req["items"]}
    st_map = {"ok": "ok", "missing": "error", "mismatch": "error", "warning": "warning", "info": "info"}

    def from_req(group, rid):
        i = by.get(rid)
        if i:
            rep[group].append(_item(i["name"], "%s%s" % (i["installed"], (" — " + i["detail"]) if i["detail"] else ""),
                                    st_map.get(i["status"], "info")))
    from_req("System", "powershell")
    from_req("System", "webview2")
    from_req("Drivers", "legacy")
    from_req("Drivers", "usbip_driver")
    from_req("USB/IP", "usbip_win2")
    ini = config.read_ini()
    client = usbip.Client(usbip.default_client_path(ini.get("usbip", "")))
    rep["USB/IP"].append(_item("Client", "%s (%s)" % (client.path or "not configured", client.flavor),
                               "ok" if client.available else "error"))
    if client.available:
        rc, out = client.port_text()
        raw.append("--- usbip port ---\n" + out)
        ports = usbip.parse_own_ports(out)
        rep["USB/IP"].append(_item("Bridge imports", ", ".join("port %d" % p for p in ports) or "none",
                                   "ok" if ports else "info"))
    virt = winapi.devices_matching("VID_37D7&PID_2502")
    rep["Drivers"].append(_item("Virtual controller (37D7:2502)", ", ".join(virt) or "not present",
                                "ok" if virt else "info"))
    phys = winapi.devices_matching("VID_37D7&PID_2501")
    if phys:
        rep["Drivers"].append(_item("Flydigi APEX 5 (37D7:2501)", "present", "ok"))
    lst = winapi.tcp_listeners(usbip.PORT)
    rep["Bridge Server"].append(_item("TCP %d listener" % usbip.PORT,
                                      ", ".join("%s pid %d" % (ip, pid) for ip, _, pid in lst) or "not listening",
                                      "ok" if lst else "info"))
    if bridge_snapshot:
        rep["Bridge Server"].append(_item("Bridge state", bridge_snapshot.get("state"),
                                          "ok" if bridge_snapshot.get("state") == "running" else "info"))
        if bridge_snapshot.get("error"):
            rep["Bridge Server"].append(_item("Last error", bridge_snapshot["error"].get("technical", ""), "error"))
    stats = paths.in_app("stats.log")
    age = logs.file_age(stats)
    rep["Bridge Server"].append(_item("Latest frame statistics", logs.last_line(stats) or "none",
                                      "ok" if age is not None and age < 30 else "info"))
    from_req("Bridge Server", "bridge")
    from_req("Flydigi Engine", "engine")
    pids = engine.running_pids()
    rep["Flydigi Engine"].append(_item("Process", ", ".join("pid %d" % p for p in pids) or "not running",
                                       "ok" if pids else "info"))
    cfg = config.load_cfg()[0] or {}
    sel = xinput.effective_slot(cfg)
    for c in xinput.scan(measure_rate=False, selected=sel):
        if c.get("connected"):
            rep["Controllers"].append(_item("Slot %d" % c["slot"], "%s%s%s" % (
                c["name"], (" [%s:%s]" % (c["vid"], c["pid"])) if c.get("vid") else "",
                " (selected)" if c.get("selected") else ""), "ok"))
    if not rep["Controllers"]:
        rep["Controllers"].append(_item("XInput", "no controller connected (%s)" % (xinput.dll_name() or "XInput unavailable"),
                                        "warning"))
    from_req("Controllers", "controller")
    try:
        from .bridge import ghost_virtual_nodes
        n = len(ghost_virtual_nodes())
        rep["Controllers"].append(_item("Unused virtual APEX 6 Pro entries", "%d (Windows keeps one set per bridge session; "
                                        "Tools > Clean Up Unused Devices removes them)" % n if n else "0",
                                        "warning" if n > 60 else "info"))
    except Exception:
        pass
    for ok, msg in config.validate():
        rep["Configuration"].append(_item("Check", msg, "ok" if ok else "error"))
    rep["Configuration"] += [
        _item("Output backend", cfg.get("output_backend", "k5")),
        _item("XInput slot", cfg.get("xinput_index", -1)),
        _item("Engine waveform capture", "on" if cfg.get("engine_wave") else "off"),
        _item("app.ini usbip", ini.get("usbip") or "(empty)"),
        _item("app.ini engine", ini.get("engine") or "(empty)"),
    ]
    a = autostart.query()
    rep["Startup"] += [
        _item("Task", a["task_state"], "ok" if a["enabled"] else "info"),
        _item("Manual validation", "recorded" if a["verified"] else "not recorded", "ok" if a["verified"] else "info"),
        _item("Last automatic start", "%s %s" % (a["last_time"], a["last_result"]) if a["last_time"] else "never"),
        _item("Crash protection", a["crash_protection"] + (" — fired" if a["protection_fired"] else ""),
              "warning" if a["protection_fired"] else "ok"),
    ]
    if a["legacy_task"]:
        rep["Startup"].append(_item("Legacy task", "'%s' from the PowerShell toolkit is still registered" % paths.LEGACY_TASK,
                                    "warning"))
    err_log = paths.in_app("app_error.log")
    tb = [ln for ln in logs.tail(err_log, 400) if ln.startswith("[")]
    rep["Crash History"].append(_item("app_error.log entries", len(tb), "warning" if tb else "ok"))
    for ln in tb[-5:]:
        rep["Crash History"].append(_item("Recent", ln, "warning"))
    auto_err = paths.in_app("autorun-error.log")
    if os.path.isfile(auto_err):
        for ln in logs.tail(auto_err, 3):
            rep["Crash History"].append(_item("Auto start", ln, "warning"))
    for name in ("srv_out.log", "stats.log", "hotplug.log", "engine_wave.log", "app_error.log"):
        p = paths.in_app(name)
        if os.path.isfile(p):
            raw.append("--- %s (last 30 lines) ---\n%s" % (name, "\n".join(logs.tail(p, 30))))
    counts = {"error": 0, "warning": 0, "ok": 0}
    for items in rep.values():
        for it in items:
            if it["status"] in counts:
                counts[it["status"]] += 1
    return {"groups": [{"name": g, "items": rep[g]} for g in GROUPS], "counts": counts,
            "raw": "\n\n".join(raw), "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "duration_s": round(time.time() - t0, 1)}


def to_text(report):
    marks = {"ok": "[ OK ]", "error": "[FAIL]", "warning": "[WARN]", "info": "[INFO]"}
    out = ["X-Haptic Bridge Toolkit %s - diagnostic report" % VERSION, "Generated: %s" % report.get("generated", ""), ""]
    for g in report.get("groups", []):
        out.append("== %s ==" % g["name"])
        for it in g["items"]:
            out.append("%s %s: %s" % (marks.get(it["status"], "[INFO]"), it["label"], it["value"]))
        out.append("")
    if report.get("raw"):
        out += ["== Technical details ==", report["raw"]]
    return "\n".join(out)


def save_report(report, path=None):
    path = path or os.path.join(paths.reports_dir(), "diagnostics-%s.txt" % time.strftime("%Y%m%d-%H%M%S"))
    with open(path, "w", encoding="utf-8") as f:
        f.write(to_text(report))
    return path
