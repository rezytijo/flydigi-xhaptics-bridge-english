"""UI scripts must parse (a single syntax error leaves the dashboard blank),
the updater must pick the right release and verify downloads, and a switched-off
controller must not leave a permanent warning on the Requirements page."""
import hashlib
import json
import os
import shutil
import subprocess

import pytest

from toolkit import requirements, updater, xinput

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "ui")


# --------------------------------------------------------------------- UI syntax
@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
@pytest.mark.parametrize("name", sorted(f for f in os.listdir(UI) if f.endswith(".js")))
def test_ui_script_parses(name):
    r = subprocess.run(["node", "--check", os.path.join(UI, name)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_i18n_languages_have_same_keys_and_no_bad_quotes():
    import re
    src = open(os.path.join(UI, "i18n.js"), encoding="utf-8").read()
    # single-quoted JS strings containing an unescaped apostrophe break the whole file
    for m in re.finditer(r"'([a-z0-9_.]+)':\s*'((?:[^'\\]|\\.)*)'(?=\s*[,}\n])", src):
        assert "\n" not in m.group(2), m.group(1)
    en = src[src.index("en: {"):src.index("id: {")]
    idn = src[src.index("id: {"):]
    keys = lambda block: set(re.findall(r"'([a-z0-9_.]+)':\s*['\"]", block))
    missing = keys(en) - keys(idn)
    assert not {k for k in missing if k.startswith(("up.", "st.check_updates", "ctrl.off"))}, missing


# --------------------------------------------------------------------- updater
def _rel(tag, draft=False, pre=False, assets=()):
    return {"tag_name": tag, "draft": draft, "prerelease": pre, "html_url": "https://github.com/x/releases/tag/" + tag,
            "body": "notes", "assets": [{"name": n, "size": s, "browser_download_url": "https://github.com/dl/" + n}
                                        for n, s in assets]}


def test_version_compare():
    assert updater.parse_version("toolkit-v2.0.10") == (2, 0, 10)
    assert updater.is_newer("2.0.10", "2.0.9") and not updater.is_newer("2.0.1", "2.0.1")
    assert not updater.is_newer("garbage", "2.0.1")


def test_pick_release_ignores_drafts_prereleases_and_other_tags():
    rels = [_rel("v9.9.9"), _rel("toolkit-v3.0.0", draft=True), _rel("toolkit-v2.5.0", pre=True),
            _rel("toolkit-v2.0.2"), _rel("toolkit-v2.0.10"), _rel("toolkit-v2.0.0")]
    assert updater.pick_release(rels)["tag_name"] == "toolkit-v2.0.10"
    assert updater.pick_release([_rel("v1")]) is None


def test_check_reports_available_with_assets(monkeypatch):
    monkeypatch.setattr(updater.paths, "is_installed_copy", lambda: True)
    rels = [_rel("toolkit-v99.0.0", assets=[("X-Haptic-Bridge-Setup-99.0.0.exe", 10), ("SHA256SUMS.txt", 1),
                                           ("X-Haptic-Bridge-Portable-99.0.0.zip", 5)])]
    info = updater.check(lambda url: json.dumps(rels).encode())
    assert info["available"] and info["latest"] == "99.0.0" and info["installed"]
    assert info["setup"]["name"] == "X-Haptic-Bridge-Setup-99.0.0.exe"
    assert updater.check(lambda url: json.dumps([_rel("toolkit-v0.0.1")]).encode())["available"] is False


def test_check_never_raises():
    def boom(url):
        raise IOError("offline")
    info = updater.check(boom)
    assert info["available"] is False and "offline" in info["error"]


def test_parse_sums():
    h = "a" * 64
    assert updater.parse_sums("%s  X-Haptic-Bridge-Setup-1.exe\n%s *b.zip\njunk" % (h, h)) == \
        {"X-Haptic-Bridge-Setup-1.exe": h, "b.zip": h}


def test_blocked_hosts():
    with pytest.raises(IOError):
        updater._get("https://evil.example.com/x.exe")


def test_download_verifies_checksum_and_launches(monkeypatch, tmp_path):
    payload = b"MZ fake setup"
    name = "X-Haptic-Bridge-Setup-99.0.0.exe"
    good = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(updater, "updates_dir", lambda: str(tmp_path))
    monkeypatch.setattr(updater.paths, "is_installed_copy", lambda: True)

    def fake_download(spec, dest, progress, cancel, timeout=0):
        if spec["sha256"] != good:
            raise IOError("SHA256 mismatch")
        p = os.path.join(dest, spec["file"])
        open(p, "wb").write(payload)
        progress(len(payload), len(payload))
        return p, False
    monkeypatch.setattr(updater.installer, "download", fake_download)

    for sums, final in ((good, "ready"), ("b" * 64, "failed")):
        rels = [_rel("toolkit-v99.0.0", assets=[(name, len(payload)), ("SHA256SUMS.txt", 1)])]
        fetch = lambda url, s=sums: (("%s  %s\n" % (s, name)).encode() if url.endswith("SHA256SUMS.txt")
                                     else json.dumps(rels).encode())
        u = updater.Updater(fetch=fetch)
        u.info = updater.check(fetch)
        ok, _ = u.download_async()
        assert ok
        u_thread = [t for t in __import__("threading").enumerate() if t.name == "update-download"]
        for t in u_thread:
            t.join(5)
        assert u.snapshot()["state"] == final

    launched = []
    ok, _ = u.launch_installer(restart_bridge=True, starter=lambda p, a: launched.append((p, a)))
    assert not ok and not launched          # failed download is never launched
    u.state, u.file = "ready", os.path.join(str(tmp_path), name)
    ok, _ = u.launch_installer(restart_bridge=True, starter=lambda p, a: launched.append((p, a)))
    assert ok and launched[0][1] == "/SILENT /SUPPRESSMSGBOXES /NORESTART /XHUPDATE /XHSTART"


def test_portable_copy_is_not_auto_installed(monkeypatch):
    monkeypatch.setattr(updater.paths, "is_installed_copy", lambda: False)
    rels = [_rel("toolkit-v99.0.0", assets=[("X-Haptic-Bridge-Setup-99.0.0.exe", 1), ("SHA256SUMS.txt", 1)])]
    u = updater.Updater(fetch=lambda url: json.dumps(rels).encode())
    u.info = updater.check(u._fetch)
    ok, msg = u.download_async()
    assert not ok and "Portable" in msg


# --------------------------------------------------------------------- requirements
CFG = {"output_backend": "xinput", "xinput_index": 1, "xinput_vid": "045E", "xinput_pid": "028E"}


def test_controller_off_is_info_not_warning(monkeypatch):
    monkeypatch.setattr(xinput, "present_map", lambda: {})
    row = requirements.check_controller(CFG)
    assert row["status"] == "info"


def test_refresh_controller_updates_stale_badge(monkeypatch):
    stale = {"items": [{"id": "engine", "status": "ok", "action": None},
                       {"id": "controller", "status": "warning", "action": "controllers"}]}
    stale.update(requirements.summarize(stale["items"]))
    assert stale["warnings"] == 1
    monkeypatch.setattr(xinput, "present_map", lambda: {0: (0x37D7, 0x2502), 1: (0x045E, 0x028E)})
    monkeypatch.setattr(xinput, "state_dict", lambda s: {"slot": s, "connected": True})
    requirements.refresh_controller(stale, CFG)
    assert stale["warnings"] == 0 and stale["items"][1]["status"] == "ok" and stale["ready"]
    assert requirements.refresh_controller(None, CFG) is None


def test_unselected_controller_still_blocks():
    row = requirements.check_controller({"output_backend": "xinput", "xinput_index": -1})
    assert row["status"] == "missing"


# --------------------------------------------------------------------- regressions (2nd laptop report)
def test_hidden_attribute_wins_over_component_display():
    """.badge / .btn set display, which overrode [hidden]: an empty red dot stayed
    next to Requirements and the update badge/button were always visible."""
    css = open(os.path.join(UI, "style.css"), encoding="utf-8").read().replace(" ", "")
    assert "[hidden]{display:none!important}" in css


def test_local_newer_than_cloud_is_not_an_update():
    rels = [_rel("toolkit-v2.0.0", assets=[("X-Haptic-Bridge-Setup-2.0.0.exe", 1), ("SHA256SUMS.txt", 1)])]
    info = updater.check(lambda url: json.dumps(rels).encode())
    assert info["latest"] == "2.0.0" and info["available"] is False and info["newer_local"] is True


def _stages(verdict, age, running=True, muted=False, connected=True, uptime=60):
    import panel_web
    s = {"state": "running" if running else "stopped", "backend": "xinput", "virtual_ok": True, "uptime_s": uptime}
    return panel_web.pipeline_stages(s, {"verdict": verdict, "age_s": age}, True, running, muted, 1, connected)


def test_silent_engine_is_no_audio_not_a_backend_problem():
    for verdict, age in (("idle", 5), ("idle", 300), ("ok", 300), ("", None)):
        stages, hint = _stages(verdict, age)
        st = {x["id"]: x["status"] for x in stages}
        assert st["audio"] == "idle" and st["backend"] == "ok", (verdict, age, st)
        assert hint == "no_sound"
    stages, hint = _stages("ok", 3)
    assert {x["id"]: x["status"] for x in stages}["audio"] == "active" and hint is None
    assert _stages("idle", 5, uptime=5)[1] is None            # still settling
    assert _stages("idle", 5, muted=True)[1] is None
    st = {x["id"]: x["status"] for x in _stages("write_fail", 2)[0]}
    assert st["backend"] == "warn"
    st = {x["id"]: x["status"] for x in _stages("ok", 2, connected=False)[0]}
    assert st["backend"] == "warn"
