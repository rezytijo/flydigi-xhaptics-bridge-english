"""Guided installation (former Install-Bridge), in six real steps.

1 System compatibility  2 Dependency detection  3 Download missing components
4 Install and configure  5 Controller detection  6 Validation and completion

Third-party installers are downloaded from their official sources, pinned by
size and SHA-256, checked for an Authenticode signature, and run with their own
interactive wizard. Nothing proprietary is bundled with this application.
"""
import hashlib
import json
import os
import time
import urllib.request

from . import config, engine, jobs, paths, pwsh, requirements, usbip, winapi, xinput

USBIP_DOWNLOAD = {
    "name": "USB/IP Win2 0.9.8.1",
    "file": "USBip-0.9.8.1-x64.exe",
    "url": "https://github.com/vadimgrn/usbip-win2/releases/download/v.0.9.8.1/USBip-0.9.8.1-x64.exe",
    "size": 26083632,
    "sha256": "38cad6d4432b52d5bb9409d9ad03b72fdffc4ada4cd3a48fbeca1a2752a8518a",
}
ENGINE_DOWNLOAD = engine.DOWNLOAD
RECEIPT = "install-receipt.json"

STEPS = [
    ("compat", "System compatibility", 5),
    ("detect", "Dependency detection", 10),
    ("download", "Download missing components", 35),
    ("install", "Install and configure", 35),
    ("controller", "Controller detection", 5),
    ("validate", "Validation and completion", 10),
]


def sha256_file(path, progress=None, cancel=None):
    h = hashlib.sha256()
    size = os.path.getsize(path)
    done = 0
    with open(path, "rb") as f:
        while True:
            if cancel:
                cancel()
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
            done += len(b)
            if progress:
                progress(done, size)
    return h.hexdigest()


def download(spec, dest_dir, progress, cancel, timeout=30):
    """Streamed download with real byte progress, size + hash pinning.
    Reuses a cached file whose hash already matches."""
    dest = os.path.join(dest_dir, spec["file"])
    if os.path.isfile(dest) and os.path.getsize(dest) == spec["size"]:
        if sha256_file(dest, cancel=cancel) == spec["sha256"]:
            progress(spec["size"], spec["size"])
            return dest, True
    part = dest + ".part"
    req = urllib.request.Request(spec["url"], headers={"User-Agent": "X-Haptic-Bridge-Toolkit"})
    received = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or spec["size"])
            while True:
                cancel()
                chunk = r.read(128 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                received += len(chunk)
                progress(received, total)
        if received != spec["size"]:
            raise IOError("Unexpected download size: %d (expected %d)" % (received, spec["size"]))
        actual = sha256_file(part, cancel=cancel)
        if actual != spec["sha256"]:
            raise IOError("SHA256 mismatch for %s. Download rejected." % spec["url"])
        os.replace(part, dest)
        return dest, False
    finally:
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass


def authenticode(path):
    """(status, signer). status: Valid | NotSigned | HashMismatch | ... | Unknown"""
    d = pwsh.run_json("$s=Get-AuthenticodeSignature -LiteralPath %s;"
                      "@{status=[string]$s.Status;signer=[string]$s.SignerCertificate.Subject}|ConvertTo-Json -Compress"
                      % pwsh.quote(path), timeout=60, default=None)
    if not d:
        return "Unknown", ""
    return d.get("status") or "Unknown", d.get("signer") or ""


def receipt_path():
    return os.path.join(paths.data_dir(), RECEIPT)


def load_receipt():
    try:
        with open(receipt_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_receipt(update):
    r = load_receipt()
    r.update(update)
    with open(receipt_path(), "w", encoding="utf-8") as f:
        json.dump(r, f, indent=1)


class InstallJob(jobs.Job):
    kind = "install"

    def __init__(self, only=None):
        super(InstallJob, self).__init__(STEPS)
        self.only = set(only or [])  # optional subset: {"usbip","engine","configure"}
        self.plan = {}
        self.files = {}

    def wants(self, what):
        return not self.only or what in self.only

    def run(self):
        self.step_compat()
        self.step_detect()
        self.step_download()
        self.step_install()
        self.step_controller()
        self.step_validate()

    # 1 -------------------------------------------------------------------
    def step_compat(self):
        self.begin("compat")
        o = winapi.os_info()
        if not o["x64"] or o["major"] < 10 or o["build"] < 17763:
            raise RuntimeError("Unsupported system: %s build %d %s. Windows 10 1809+ x64 is required."
                               % (o["name"], o["build"], o["arch"]))
        if not winapi.is_admin():
            raise PermissionError("Administrator rights are required to install drivers and components.")
        if not pwsh.desktop_path():
            self.say("Windows PowerShell 5.1 not found: signature checks will be limited.")
        self.finish("compat", detail="%s build %d x64" % (o["name"], o["build"]))

    # 2 -------------------------------------------------------------------
    def step_detect(self):
        self.begin("detect")
        legacy = usbip.legacy_driver_packages()
        self.set_fraction(0.3)
        if legacy:
            raise RuntimeError("Legacy USB/IP driver is still installed (%s). Remove it from the Uninstall page "
                               "and restart Windows first." % ", ".join(p["original"] for p in legacy))
        reg = usbip.win2_registration()
        broken = bool(reg) and not reg.get("client_present") and             not usbip.Client(usbip.default_client_path(config.read_ini().get("usbip", ""))).available
        need_usbip = self.wants("usbip") and (not reg or broken)
        if broken:
            self.say("USB/IP Win2 is registered but its files are missing (%s); it will be reinstalled to repair it."
                     % (reg["location"] or "unknown folder"))
        elif reg and not reg["version"].startswith(usbip.WIN2_VERSION):
            self.say("USB/IP Win2 %s is installed (shared component); it will not be replaced." % reg["version"])
        self.set_fraction(0.6)
        exe = engine.resolve_exe(config.read_ini().get("engine", ""))
        ev = engine.version(exe)
        if ev and ev != engine.EXPECTED_VERSION and self.wants("engine"):
            raise RuntimeError("Flydigi Engine %s is installed, but the bridge requires 5.0.2.12. Uninstall the other "
                               "version first (it may be used by other Flydigi software)." % ev)
        need_engine = self.wants("engine") and not ev
        self.plan = {"usbip": need_usbip, "engine": need_engine}
        parts = []
        parts.append("USB/IP Win2: %s" % ("will repair" if broken and need_usbip else
                                          "will install" if need_usbip else "already installed"))
        parts.append("Flydigi Engine: %s" % ("will install" if need_engine else "already installed"))
        self.finish("detect", detail="; ".join(parts))

    # 3 -------------------------------------------------------------------
    def step_download(self):
        todo = [(k, s) for k, s in (("usbip", USBIP_DOWNLOAD), ("engine", ENGINE_DOWNLOAD)) if self.plan.get(k)]
        if not todo:
            self.begin("download")
            self.finish("download", jobs.SKIPPED, "Nothing to download")
            return
        self.begin("download")
        total = float(sum(s["size"] for _, s in todo))
        base = 0.0
        cache = paths.cache_dir()
        for key, spec in todo:
            self.activity("Downloading %s" % spec["name"])

            def prog(rcv, tot, spec=spec, base=base):
                self.set_sub(spec["name"], rcv, tot)
                self.set_fraction((base + rcv) / total)
            path, cached = download(spec, cache, prog, self.check_cancel)
            self.say("%s %s (SHA-256 verified)" % (spec["name"], "found in cache" if cached else "downloaded"))
            status, signer = authenticode(path)
            if status == "Valid":
                self.say("Signature valid: %s" % signer)
            elif status in ("NotSigned", "Unknown"):
                self.say("%s is %s; accepted because its pinned SHA-256 matched." %
                         (spec["file"], "unsigned" if status == "NotSigned" else "not signature-checked"))
            else:
                raise RuntimeError("Installer signature check failed for %s: %s" % (spec["file"], status))
            self.files[key] = path
            base += spec["size"]
        self.finish("download", detail="Verified %d installer(s)" % len(todo))

    # 4 -------------------------------------------------------------------
    def step_install(self):
        self.begin("install")
        changed = []
        if self.plan.get("engine"):
            self.activity("Installing Flydigi Engine (follow the installer window)")
            self.no_cancel("The Flydigi Engine installer is running. Interrupting it could leave a broken installation; "
                           "finish or cancel inside its own window.")
            rc = self._run_installer(self.files["engine"], [])
            self.allow_cancel()
            if engine.version(engine.default_exe()) != engine.EXPECTED_VERSION:
                raise RuntimeError("Flydigi Engine installation could not be verified (installer exit code %s)." % rc)
            save_receipt({"engine_installed_by_toolkit": True})
            changed.append("Flydigi Engine installed")
        self.set_fraction(0.45)
        if self.plan.get("usbip"):
            self.activity("Installing USB/IP Win2 (USB hubs restart briefly)")
            self.no_cancel("The USB/IP Win2 driver installer is running. Interrupting a driver installation is unsafe; "
                           "finish or cancel inside its own window.")
            rc = self._run_installer(self.files["usbip"], ["/NORESTART"])
            self.allow_cancel()
            if rc == 3010:
                self.reboot_required = True
            elif rc != 0:
                raise RuntimeError("USB/IP Win2 installer exit code %s." % rc)
            reg = usbip.win2_registration()
            if not reg:
                raise RuntimeError("USB/IP Win2 was not registered after installation. Restart Windows and run Fix again.")
            if not reg.get("client_present"):
                raise RuntimeError("USB/IP Win2 installer finished but usbip.exe was not found in %s." % reg["location"])
            save_receipt({"usbip_installed_by_toolkit": True, "usbip_location": reg["location"]})
            if usbip.service_state() != "running":
                self.reboot_required = True
            changed.append("USB/IP Win2 installed")
        self.set_fraction(0.75)
        if self.wants("usbip") or self.wants("configure"):
            self._dedupe_vhci(changed)
        self.set_fraction(0.8)
        self.activity("Writing configuration")
        self._configure()
        changed.append("configuration written")
        self.finish("install", detail=", ".join(changed))

    def _dedupe_vhci(self, changed):
        nodes = usbip.vhci_nodes()
        if len(nodes) <= 1:
            return
        self.activity("Removing duplicate USB/IP host controller")
        removed, errors = usbip.remove_duplicate_vhci(nodes)
        for inst in removed:
            self.say("Removed duplicate USB/IP host controller %s (kept %s)" % (inst, nodes[0]))
        if errors:
            self.reboot_required = True
            raise RuntimeError("Could not remove the duplicate USB/IP host controller: %s. Restart Windows and "
                               "run Fix again." % "; ".join(errors))
        changed.append("duplicate USB/IP host controller removed")

    def _run_installer(self, path, args):
        import subprocess
        self.say("Launching %s" % os.path.basename(path))
        p = subprocess.Popen([path] + list(args), cwd=os.path.dirname(path))
        while p.poll() is None:
            time.sleep(0.5)
        self.say("%s exited with code %s" % (os.path.basename(path), p.returncode))
        return p.returncode

    def _configure(self):
        ini = config.read_ini()
        client = usbip.default_client_path(ini.get("usbip", ""))
        exe = engine.resolve_exe(ini.get("engine", ""))
        config.write_ini(usbip=client or "", engine=exe, engine_dir=os.path.dirname(exe))
        config.ensure_defaults_file()
        cfg, _ = config.load_cfg()
        if cfg is None:
            cfg = config.load_defaults()
            if not cfg:
                raise RuntimeError("motor_config.json is missing and no defaults are available. Reinstall the app.")
        patch = {}
        if str(cfg.get("output_backend", "")).lower() not in config.BACKENDS or "output_backend" not in cfg:
            patch["output_backend"] = "xinput"
        if "xinput_index" not in cfg:
            patch["xinput_index"] = -1
        if cfg.get("engine_wave", 0) != 0:
            patch["engine_wave"] = 0  # correlated with stream stalls upstream; keep off by default
        if patch or cfg is not None:
            config.set_keys(patch)

    # 5 -------------------------------------------------------------------
    def step_controller(self):
        self.begin("controller")
        cfg = config.load_cfg()[0] or {}
        if str(cfg.get("output_backend", "")).lower() != "xinput":
            self.finish("controller", jobs.SKIPPED, "k5 backend selected; no XInput slot needed")
            return
        if int(cfg.get("xinput_index", -1)) in (0, 1, 2, 3):
            self.finish("controller", jobs.SKIPPED, "Controller already selected (slot %s)" % cfg["xinput_index"])
            return
        found = xinput.scan(measure_rate=True)
        phys = [c for c in xinput.physical_candidates(found) if c.get("kind_reliable")]
        if len(phys) == 1:
            config.set_slot(phys[0]["slot"])
            self.finish("controller", detail="%s selected (slot %d). You can change it on the Controllers page."
                        % (phys[0]["name"], phys[0]["slot"]))
        else:
            n = len([c for c in found if c.get("connected")])
            self.finish("controller", jobs.SKIPPED,
                        "%d controller(s) detected; choose yours on the Controllers page." % n)

    # 6 -------------------------------------------------------------------
    def step_validate(self):
        self.begin("validate")
        res = requirements.scan()
        self.result = {"ready": res["ready"], "blocking": res["blocking"]}
        if res["reboot_required"]:
            self.reboot_required = True
        missing = [i["name"] for i in res["items"] if i["status"] in requirements.BLOCKING]
        if self.reboot_required:
            detail = "Restart Windows to finish the driver installation."
        elif missing:
            detail = "Still needs attention: " + ", ".join(missing)
        else:
            detail = "All requirements are satisfied."
        self.finish("validate", detail=detail)
