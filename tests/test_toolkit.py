"""Offline tests for the X-Haptic Bridge Toolkit backend (pytest)."""
import hashlib
import http.server
import json
import os
import threading
import time

import pytest

from conftest import read_json
from toolkit import (autostart, config, errors, installer, jobs, logs, notify, requirements, settings, translate,
                     uninstall, usbip, xinput)


# ----------------------------------------------------------------- config
def test_cfg_roundtrip_and_presets(sandbox):
    config.ensure_defaults_file()
    assert os.path.isfile(config.defaults_path())
    config.apply_preset("strong")
    v = config.haptics_view()
    assert v["preset"] == "strong" and v["strength"] == 140
    config.set_keys({"strength": 123})
    assert config.haptics_view()["preset"] == "custom"


def test_cfg_salvage_double_tail(sandbox):
    p = config.cfg_path()
    with open(p, "w", encoding="utf-8") as f:
        f.write('{"strength": 90, "boost_x": 2.0}}')
    cfg, repaired = config.load_cfg()
    assert repaired and cfg["strength"] == 90
    assert read_json(p)["strength"] == 90  # repaired copy written back


def test_clamp_basic():
    assert config.clamp_basic("strength", 999) == 200
    assert config.clamp_basic("xi_left_gain", -5) == 0
    assert config.clamp_basic("xi_right_gain", "55.4") == 55


def test_set_slot_validation(sandbox):
    config.set_slot(2)
    assert config.haptics_view()["slot"] == 2
    with pytest.raises(ValueError):
        config.set_slot(7)
    with pytest.raises(ValueError):
        config.set_backend("ds5")


def test_reset_keeps_machine_keys(sandbox):
    config.ensure_defaults_file()
    config.set_keys({"output_backend": "xinput", "xinput_index": 1, "strength": 33})
    config.reset_to_defaults()
    cfg = config.load_cfg()[0]
    assert cfg["xinput_index"] == 1 and cfg["output_backend"] == "xinput"
    assert cfg["strength"] == config.load_defaults()["strength"]


def test_import_rejects_unknown_and_wrong_types(sandbox, tmp_path):
    config.ensure_defaults_file()
    config.set_keys({"xinput_index": 3})
    src = tmp_path / "in.json"
    src.write_text(json.dumps({"config": {"strength": 77, "evil": "rm -rf", "boost_x": "high",
                                          "xinput_index": 0}}), encoding="utf-8")
    r = config.import_from(str(src))
    cfg = config.load_cfg()[0]
    assert r["accepted"] == 1 and "evil" in r["rejected"] and "boost_x" in r["rejected"]
    assert cfg["strength"] == 77 and "evil" not in cfg and cfg["xinput_index"] == 3


def test_export_import_roundtrip(sandbox, tmp_path):
    config.ensure_defaults_file()
    config.set_keys({"strength": 111})
    out = tmp_path / "x.json"
    config.export_to(str(out))
    config.set_keys({"strength": 5})
    config.import_from(str(out))
    assert config.load_cfg()[0]["strength"] == 111


def test_ini_write_preserves_other_keys(sandbox):
    with open(config.ini_path(), "w", encoding="utf-8") as f:
        f.write("[paths]\nusbip = old\npython = C:\\py\\python.exe\n[watchdog]\nengine = 0\n")
    config.write_ini(usbip="C:\\new\\usbip.exe")
    ini = config.read_ini()
    assert ini["usbip"] == "C:\\new\\usbip.exe" and ini["python"] == "C:\\py\\python.exe"
    assert ini["watchdog_engine"] == 0


# ----------------------------------------------------------------- usbip
PORT_OUTPUT = """Imported USB devices
====================
Port 01: <Port in Use> at High Speed(480Mbps)
       unknown vendor : unknown product (37d7:2502)
       1-1 -> usbip://127.0.0.1:3241/1-1
           -> remote bus/dev 001/002
Port 02: <Port in Use> at Full Speed(12Mbps)
       some device (1234:5678)
       2-3 -> usbip://192.168.1.20:3240/2-3
"""


def test_parse_own_ports_only_ours():
    assert usbip.parse_own_ports(PORT_OUTPUT) == [1]
    assert usbip.parse_own_ports("") == []
    assert usbip.parse_own_ports(PORT_OUTPUT.replace("/1-1\n", "/1-10\n")) == []


def test_detect_flavor_missing(tmp_path):
    assert usbip.detect_flavor(str(tmp_path / "nope.exe")) == "missing"
    assert usbip.Client("").available is False


# ----------------------------------------------------------------- translate & errors
def test_translate_verdict_lines():
    line = "[00:12:15] frames=0 | 判层=引擎有帧但全零(音源未点火) 本周期:投喂=0"
    en = translate.translate(line, "en")
    assert "no audio playing" in en and "diagnosis=" in en
    assert "tidak ada audio" in translate.translate(line, "id")
    assert translate.translate("plain english", "en") == ""
    assert translate.verdict_code(line) == "idle"
    assert translate.verdict_code("判层=正常转发 x") == "ok"


def test_translate_never_leaves_raw_cjk():
    out = translate.translate("完全未知的消息 123", "en")
    assert not translate.has_cjk(out) and "untranslated" in out


def test_friendly_errors():
    f = errors.friendly(FileNotFoundError(2, "The system cannot find the file specified"), "usbip attach")
    assert f["message"] == "USB/IP Client could not be found." and f["action_id"] == "fix"
    f = errors.friendly("Expected one app.exe payload, found 0.")
    assert "preserved the package" in f["message"]
    f = errors.friendly(PermissionError(13, "Access is denied"))
    assert f["action_id"] == "elevate"
    f = errors.friendly("weird")
    assert f["action"] and f["technical"] == "weird"


# ----------------------------------------------------------------- logs
def test_log_classify():
    assert logs.classify("Traceback (most recent call last):") == "error"
    assert logs.classify("[usbip] client error: [WinError 10061] connection refused") == "error"
    assert logs.classify("[usbip] client error: [WinError 10054]") == "info"  # client hung up: benign
    assert logs.classify("usbip attach 跳过") == "warning"
    assert logs.classify("[00:51:02] [park-stat] in_park=1") == "debug"
    assert logs.classify("[usbip] listening 127.0.0.1:3241") == "info"


def test_log_reader_incremental(sandbox):
    p = sandbox["app"] / "srv_out.log"
    p.write_text("[usbip] listening 127.0.0.1:3241\n", encoding="utf-8")
    r = logs.LogReader()
    first = r.poll()
    assert any("listening" in e["text"] for e in first)
    assert r.poll() == []
    with open(p, "a", encoding="utf-8") as f:
        f.write("[xinput] 手柄上线 slot=0\n")
    new = r.poll("en")
    assert len(new) == 1 and "controller online" in new[0]["summary"]
    assert logs.filter_entries(first + new, levels={"info"}, query="slot") == [new[0]]


def test_clear_logs_keeps_config(sandbox):
    (sandbox["app"] / "stats.log").write_text("x")
    (sandbox["app"] / "app_error.log").write_text("x")
    assert logs.clear_logs() >= 2
    assert os.path.isfile(config.cfg_path())
    assert not (sandbox["app"] / "stats.log").exists()


# ----------------------------------------------------------------- jobs
class TwoStep(jobs.Job):
    kind = "t"

    def __init__(self, gate):
        super(TwoStep, self).__init__([("a", "A", 1), ("b", "B", 3)])
        self.gate = gate

    def run(self):
        self.begin("a")
        self.finish("a")
        self.begin("b")
        self.set_fraction(0.5)
        self.gate.wait(5)
        self.check_cancel()
        self.finish("b")


def test_job_progress_is_real_and_cancellable():
    gate = threading.Event()
    j = TwoStep(gate)
    j.start()
    deadline = time.time() + 3
    while j.snapshot()["overall"] < 62 and time.time() < deadline:
        time.sleep(0.01)
    assert j.snapshot()["overall"] == int(100 * (1 + 1.5) / 4)
    j.cancel()
    gate.set()
    j.thread.join(3)
    s = j.snapshot()
    assert s["state"] == "cancelled" and s["overall"] < 100


def test_job_no_cancel_window():
    j = TwoStep(threading.Event())
    j.no_cancel("installer running")
    ok, msg = j.cancel()
    assert not ok and msg == "installer running"


def test_job_failure_is_friendly():
    class Boom(jobs.Job):
        def run(self):
            self.begin("x")
            raise FileNotFoundError(2, "cannot find usbip.exe")
    j = Boom([("x", "X", 1)])
    j.start()
    j.thread.join(3)
    s = j.snapshot()
    assert s["state"] == "failed" and s["steps"][0]["status"] == "failed"
    assert s["error"]["action_id"] == "fix"


# ----------------------------------------------------------------- downloads
class _Handler(http.server.BaseHTTPRequestHandler):
    payload = b""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, *a):
        pass


@pytest.fixture
def http_payload():
    _Handler.payload = os.urandom(300 * 1024)
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d/f.exe" % srv.server_address[1], _Handler.payload
    srv.shutdown()


def test_download_verifies_hash_and_reports_progress(tmp_path, http_payload):
    url, data = http_payload
    spec = {"name": "x", "file": "f.exe", "url": url, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    seen = []
    path, cached = installer.download(spec, str(tmp_path), lambda r, t: seen.append((r, t)), lambda: None)
    assert not cached and open(path, "rb").read() == data
    assert seen[-1][0] == len(data) and all(a <= b for (a, _), (b, _) in zip(seen, seen[1:]))
    path2, cached2 = installer.download(spec, str(tmp_path), lambda r, t: None, lambda: None)
    assert cached2


def test_download_rejects_bad_hash_and_size(tmp_path, http_payload):
    url, data = http_payload
    bad = {"name": "x", "file": "g.exe", "url": url, "size": len(data), "sha256": "0" * 64}
    with pytest.raises(IOError, match="SHA256 mismatch"):
        installer.download(bad, str(tmp_path), lambda r, t: None, lambda: None)
    assert not os.path.exists(tmp_path / "g.exe") and not os.path.exists(tmp_path / "g.exe.part")
    wrong = dict(bad, file="h.exe", size=len(data) + 1)
    with pytest.raises(IOError, match="Unexpected download size"):
        installer.download(wrong, str(tmp_path), lambda r, t: None, lambda: None)


def test_download_cancel(tmp_path, http_payload):
    url, data = http_payload
    spec = {"name": "x", "file": "c.exe", "url": url, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    def cancel():
        raise jobs.Cancelled()
    with pytest.raises(jobs.Cancelled):
        installer.download(spec, str(tmp_path), lambda r, t: None, cancel)
    assert not os.path.exists(tmp_path / "c.exe.part")


# ----------------------------------------------------------------- notify & settings
def test_notifier_cooldown_and_optout(sandbox):
    got = []
    n = notify.Notifier(lambda t, m: got.append(m))
    assert n.notify("bridge_started", "t", "a", now=100)
    assert not n.notify("bridge_started", "t", "a", now=101)
    assert n.notify("bridge_started", "t", "a", now=200)
    settings.update({"notifications": {"bridge_error": False}})
    assert not n.notify("bridge_error", "t", "x", now=300)
    assert got == ["a", "a"]


def test_settings_merge_ignores_unknown(sandbox):
    s = settings.update({"theme": "light", "bogus": 1, "language": 5})
    assert s["theme"] == "light" and "bogus" not in s and s["language"] == "en"


# ----------------------------------------------------------------- requirements / misc
def test_check_legacy_and_fixable():
    ok = requirements.check_legacy(packages=[])
    bad = requirements.check_legacy(packages=[{"published": "oem12.inf", "original": "usbip_vhci_ude.inf"}])
    assert ok["status"] == "ok" and ok["action"] is None
    assert bad["status"] == "mismatch" and bad["action"] == "uninstall_legacy"
    items = [dict(bad), {"id": "engine", "status": "missing", "action": "install_engine"},
             {"id": "x", "status": "ok", "action": None}]
    assert requirements.fixable(items) == ["engine"]


def test_autostart_delay_parse_and_protection(sandbox, monkeypatch):
    assert autostart._parse_delay("PT20S") == 20 and autostart._parse_delay("PT1M5S") == 65
    disabled = []
    monkeypatch.setattr(autostart, "disable", lambda: disabled.append(1))
    assert not autostart.record_result(False, "a")
    assert not autostart.record_result(False, "b")
    assert autostart.record_result(False, "c") and disabled == [1]
    autostart.record_result(True)
    assert autostart.load_state()["failures"] == 0


def test_split_uninstall_cmd(tmp_path):
    exe = tmp_path / "unins000.exe"
    exe.write_bytes(b"MZ")
    assert uninstall._split_cmd('"%s" /SILENT' % exe) == [str(exe), "/SILENT"]
    assert uninstall._split_cmd('"C:\\nope\\x.exe"') is None
    assert uninstall._split_cmd("") is None


def test_xinput_classification():
    virt = {"vid": 0x37D7, "pid": 0x2502, "ids_reliable": True, "subtype": "Gamepad"}
    pad = {"vid": 0x045E, "pid": 0x0B12, "ids_reliable": True, "subtype": "Gamepad"}
    assert xinput.classify(virt) == ("virtual", True)
    assert xinput.classify(pad) == ("physical", True)
    assert xinput.classify({"ids_reliable": False}, rate=12000) == ("virtual", False)
    assert xinput.classify({"ids_reliable": False}, rate=800) == ("physical", False)
    assert xinput.classify({"ids_reliable": False}) == ("unknown", False)
    assert xinput.name_for(pad, "physical") == "Microsoft gamepad"
    assert xinput.name_for({"ids_reliable": False}, "unknown") == "XInput controller"


def test_cfg_write_falls_back_in_place_when_folder_is_read_only(sandbox, monkeypatch):
    """Installed copy: Program Files folder is admin-only, motor_config.json itself is user-writable."""
    import builtins
    real_open = builtins.open

    def guarded(path, mode="r", *a, **k):
        if ".tmp." in str(path) and "w" in mode:
            raise PermissionError(13, "Access is denied", str(path))
        return real_open(path, mode, *a, **k)
    monkeypatch.setattr(builtins, "open", guarded)
    cfg, _ = config.load_cfg()
    cfg["strength"] = 55
    config.write_cfg_atomic(cfg)
    monkeypatch.setattr(builtins, "open", real_open)
    again, repaired = config.load_cfg()
    assert again["strength"] == 55 and not repaired


def _broken_win2(monkeypatch, tmp_path):
    gone = str(tmp_path / "USBIP-Win2")  # folder deleted, uninstall key survived
    reg = {"version": "0.9.8.1", "location": gone, "uninstall": "", "name": "USBip 0.9.8.1",
           "client": os.path.join(gone, "usbip.exe"), "client_present": False}
    monkeypatch.setattr(usbip, "win2_registration", lambda: reg)
    monkeypatch.setattr(usbip, "service_state", lambda name=None: "running")
    return reg


def test_requirements_flags_registered_win2_with_missing_files(sandbox, monkeypatch, tmp_path):
    _broken_win2(monkeypatch, tmp_path)
    rows, client = requirements.check_win2("")
    row = next(r for r in rows if r["id"] == "usbip_win2")
    assert row["status"] == "missing" and row["action"] == "install_usbip"
    assert "files missing" in row["installed"]
    assert "usbip_win2" in requirements.fixable(rows)


def test_installer_plans_repair_for_broken_win2(sandbox, monkeypatch, tmp_path):
    _broken_win2(monkeypatch, tmp_path)
    monkeypatch.setattr(usbip, "legacy_driver_packages", lambda: [])
    monkeypatch.setattr(installer.engine, "version", lambda exe: "5.0.2.12")
    job = installer.InstallJob(only=["usbip"])
    job.step_detect()
    assert job.plan["usbip"] is True


def test_duplicate_vhci_is_blocking_and_fixable(sandbox, monkeypatch):
    reg = {"version": "0.9.8.1", "location": r"C:\x", "uninstall": "", "name": "USBip", "client": r"C:\x\usbip.exe",
           "client_present": True}
    monkeypatch.setattr(usbip, "win2_registration", lambda: reg)
    monkeypatch.setattr(usbip, "service_state", lambda name=None: "running")
    monkeypatch.setattr(usbip, "vhci_nodes", lambda: [r"ROOT\USB\0001", r"ROOT\USB\0002"])
    rows, _ = requirements.check_win2("")
    row = next(r for r in rows if r["id"] == "usbip_vhci")
    assert row["status"] == "mismatch" and "usbip_vhci" in requirements.fixable(rows)


def test_remove_duplicate_vhci_keeps_first(monkeypatch):
    present = [r"ROOT\USB\0001", r"ROOT\USB\0002"]
    calls = []

    def fake_run(cmd, timeout=0):
        calls.append(cmd)
        present.remove(cmd[-1])
        return 0, "Device removed successfully."
    monkeypatch.setattr(usbip.winapi, "run_hidden", fake_run)
    monkeypatch.setattr(usbip, "vhci_nodes", lambda: list(present))
    removed, errs = usbip.remove_duplicate_vhci(list(present))
    assert removed == [r"ROOT\USB\0002"] and not errs and present == [r"ROOT\USB\0001"]
    assert calls == [["pnputil", "/remove-device", r"ROOT\USB\0002"]]


def test_vhci_error_is_friendly_and_disconnect_is_not_an_error():
    e = errors.friendly(RuntimeError("USB/IP attach failed. Client said: error: Multiple instances of VHCI device "
                                     "interface found."))
    assert e["title"] == "Duplicate USB/IP host controller" and e["action_id"] == "fix"
    assert logs.classify("[usbip] client error: [WinError 10054] An existing connection was forcibly closed") == "info"
    assert logs.classify("[2026-12-07 06:37:49] ERROR bridge start failed") == "error"
