"""USB/IP client abstraction: USB/IP Win2 (primary) and legacy usbip-win.

* Win2 (vadimgrn/usbip-win2 0.9.x): signed UDE driver, CLI
  ``usbip --tcp-port 3241 attach -r 127.0.0.1 -b 1-1``; ``usbip port`` lists
  imports as ``usbip://127.0.0.1:3241/1-1`` so we can detach only our own.
* Legacy (cezanne/usbip-win 0.3.x): ``usbip -t 3241 attach ...``, success is
  reported as "attached"; historic behaviour detaches port 1.
"""
import os
import re

from . import winapi

HOST = "127.0.0.1"
PORT = 3241
BUSID = "1-1"
WIN2_VERSION = "0.9.8.1"
WIN2_UNINSTALL_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{199505b0-b93d-4521-a8c7-897818e0205a}_is1"
WIN2_SERVICE = "usbip2_ude"
LEGACY_INFS = ("usbip_vhci_ude.inf", "usbip_vhci.inf", "usbip_stub.inf")

_FLAVOR_CACHE = {}


def win2_registration():
    """Installed Win2 per its Inno Setup uninstall key, or None."""
    try:
        import winreg
    except ImportError:
        return None
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, WIN2_UNINSTALL_KEY, 0, winreg.KEY_READ | view) as k:
                def val(n):
                    try:
                        return str(winreg.QueryValueEx(k, n)[0])
                    except OSError:
                        return ""
                loc = val("InstallLocation").rstrip("\\")
                client = os.path.join(loc, "usbip.exe") if loc else ""
                return {"version": val("DisplayVersion").split(" ")[0], "location": loc,
                        "uninstall": val("UninstallString"), "name": val("DisplayName"),
                        "client": client,
                        # False when the install folder was deleted but the uninstall key
                        # (and usually the driver) survived: a broken install to repair.
                        "client_present": bool(client) and os.path.isfile(client)}
        except OSError:
            continue
    return None


WIN2_HWID = r"ROOT\USBIP_WIN2\UDE"


def _hardware_ids(instance_id):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            "SYSTEM\\CurrentControlSet\\Enum\\" + instance_id) as k:
            v = winreg.QueryValueEx(k, "HardwareID")[0]
            return [str(x).upper() for x in (v if isinstance(v, (list, tuple)) else [v])]
    except (ImportError, OSError):
        return []


def vhci_nodes():
    """Present Win2 emulated host controller (VHCI) device nodes, sorted.

    Win2 needs exactly one. Re-running its installer over an existing install can
    add a second node, and every attach then fails with
    'Multiple instances of VHCI device interface found.'"""
    return sorted(i for i in winapi.present_device_ids("ROOT") if WIN2_HWID in _hardware_ids(i))


def remove_duplicate_vhci(nodes=None):
    """Keep the first VHCI node and remove the rest (needs admin).
    Returns (removed, errors) lists of instance ids / messages."""
    nodes = vhci_nodes() if nodes is None else nodes
    removed, errors = [], []
    for inst in nodes[1:]:
        rc, out = winapi.run_hidden(["pnputil", "/remove-device", inst], timeout=60)
        if rc == 0 and inst not in vhci_nodes():
            removed.append(inst)
        else:
            last = ((out or "").strip().splitlines() or ["exit code %s" % rc])[-1]
            errors.append("%s: %s" % (inst, last))
    return removed, errors


def service_state(name=WIN2_SERVICE):
    """'running' | 'stopped' | 'missing' | 'unknown' for a kernel driver service."""
    try:
        import winreg
        winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\%s" % name).Close()
    except ImportError:
        return "unknown"
    except OSError:
        return "missing"
    rc, out = winapi.run_hidden(["sc.exe", "query", name], timeout=10)
    if rc == -1:
        return "unknown"
    m = re.search(r"STATE\s*:\s*(\d+)", out)
    if not m:
        return "unknown"
    return "running" if m.group(1) == "4" else "stopped"


def legacy_driver_packages():
    """Legacy usbip-win driver packages in the DriverStore (pnputil, read-only).
    Returns list of dicts(published, original). Language independent: only the
    INF file names are matched."""
    rc, out = winapi.run_hidden(["pnputil.exe", "/enum-drivers"], timeout=60)
    if rc not in (0,):
        return []
    found = []
    block = []
    for line in out.splitlines() + [""]:
        if line.strip():
            block.append(line)
            continue
        text = "\n".join(block)
        block = []
        low = text.lower()
        hit = next((inf for inf in LEGACY_INFS if inf in low), None)
        if hit:
            pub = re.search(r"\b(oem\d+\.inf)\b", low)
            found.append({"published": pub.group(1) if pub else "", "original": hit})
    return found


class Client(object):
    def __init__(self, path):
        self.path = (path or "").strip()
        self.flavor = detect_flavor(self.path)

    @property
    def available(self):
        return self.flavor in ("win2", "legacy")

    def version(self):
        return winapi.version_str(winapi.file_version(self.path))

    def _run(self, args, timeout):
        return winapi.run_hidden([self.path] + list(args), timeout=timeout)

    def attach(self, host=HOST, port=PORT, busid=BUSID):
        if not self.available:
            return False, "USB/IP client not found: %s" % (self.path or "(not configured)")
        if self.flavor == "win2":
            rc, out = self._run(["--tcp-port", str(port), "attach", "-r", host, "-b", busid], 60)
            return rc == 0, out
        rc, out = self._run(["-t", str(port), "attach", "-r", host, "-b", busid], 60)
        return "attached" in out.lower(), out

    def list_remote(self, host=HOST, port=PORT):
        if self.flavor == "win2":
            return self._run(["--tcp-port", str(port), "list", "-r", host], 30)
        return self._run(["-t", str(port), "list", "-r", host], 30)

    def port_text(self):
        if not self.available:
            return -1, ""
        return self._run(["port"], 30)

    def own_ports(self, host=HOST, port=PORT, busid=BUSID):
        """Imported ports that belong to this bridge (never other USB/IP users)."""
        rc, out = self.port_text()
        if rc != 0:
            return []
        return parse_own_ports(out, host, port, busid)

    def detach_own(self):
        if not self.available:
            return []
        ports = self.own_ports()
        if not ports and self.flavor == "legacy":
            ports = [1]  # historic behaviour of app.py / stop_chain.py
        results = []
        for p in ports:
            rc, out = self._run(["detach", "-p", str(p)], 30)
            results.append((p, rc == 0, out.strip()))
        return results


def parse_own_ports(text, host=HOST, port=PORT, busid=BUSID):
    target = re.compile(r"usbip://%s:%d/%s(?:\s|$)" % (re.escape(host), port, re.escape(busid)))
    res = []
    for m in re.finditer(r"(?ms)^\s*Port\s+0*(\d+):.*?(?=^\s*Port\s+\d+:|\Z)", text or ""):
        if target.search(m.group(0)):
            res.append(int(m.group(1)))
    return res


def detect_flavor(path):
    """'win2' | 'legacy' | 'missing'. Uses the PE version (Win2 is 0.9+);
    falls back to the help text when the binary carries no version resource."""
    if not path or not os.path.isfile(path):
        return "missing"
    key = (os.path.normcase(path), os.path.getmtime(path))
    if key in _FLAVOR_CACHE:
        return _FLAVOR_CACHE[key]
    v = winapi.file_version(path)
    if v and (v[0] > 0 or v[1] >= 9):
        flavor = "win2"
    elif v:
        flavor = "legacy"
    else:
        _, out = winapi.run_hidden([path, "--help"], timeout=10)
        flavor = "win2" if "tcp-port" in out else "legacy"
    _FLAVOR_CACHE[key] = flavor
    return flavor


def default_client_path(ini_value=""):
    """Configured client, else the registered Win2 client."""
    if ini_value and os.path.isfile(ini_value):
        return ini_value
    reg = win2_registration()
    if reg and reg.get("client") and os.path.isfile(reg["client"]):
        return reg["client"]
    return ini_value
