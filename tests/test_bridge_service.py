"""BridgeService state machine tests with the system layer stubbed out."""
import threading
import time

import pytest

from toolkit import bridge, config


@pytest.fixture
def svc(sandbox, monkeypatch):
    s = bridge.BridgeService()
    monkeypatch.setattr(s, "ensure_threads", lambda: None)
    return s


def wait_state(s, states, timeout=5):
    t0 = time.time()
    while s.state not in states and time.time() - t0 < timeout:
        time.sleep(0.02)
    return s.state


def test_preflight_failure_sets_friendly_error(svc, monkeypatch):
    def boom():
        raise RuntimeError("USB/IP client not found (C:\\x\\usbip.exe).")
    monkeypatch.setattr(svc, "preflight", boom)
    ok, _ = svc.start()
    assert ok
    assert wait_state(svc, ("error",)) == "error"
    assert svc.error["message"] == "USB/IP Client could not be found."


def test_double_start_rejected(svc, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(svc, "preflight", lambda: gate.wait(5))
    monkeypatch.setattr(svc, "server_start", lambda: (_ for _ in ()).throw(RuntimeError("stop here")))
    ok1, _ = svc.start()
    ok2, msg2 = svc.start()
    assert ok1 and not ok2 and "already" in msg2
    gate.set()
    wait_state(svc, ("error",))


def test_successful_start_and_stop(svc, monkeypatch):
    calls = []

    class P(object):
        pid = 4242
        returncode = None

        def poll(self):
            return None
    monkeypatch.setattr(svc, "preflight", lambda: calls.append("preflight"))
    monkeypatch.setattr(svc, "server_start", lambda: setattr(svc, "server_proc", P()) or calls.append("server"))
    monkeypatch.setattr(svc, "listener", lambda: ("127.0.0.1", 3241, 4242))
    monkeypatch.setattr(svc, "client", lambda: type("C", (), {"flavor": "win2", "available": True,
                                                            "list_remote": lambda self: (0, "1-1: 37d7:2502")})())
    monkeypatch.setattr(svc, "quick_cycle", lambda: calls.append("attach") or True)
    monkeypatch.setattr(svc, "engine_start", lambda: calls.append("engine"))
    monkeypatch.setattr(svc, "_sleep", lambda s: None)
    monkeypatch.setattr(svc, "virtual_present", lambda: (True, "USB\\VID_37D7&PID_2502\\1"))
    svc.start()
    assert wait_state(svc, ("running", "error")) == "running", svc.error
    assert calls == ["preflight", "server", "attach", "engine", "attach"]
    stopped = []
    monkeypatch.setattr(svc, "detach", lambda: stopped.append("detach"))
    monkeypatch.setattr(svc, "server_stop", lambda: stopped.append("server_stop"))
    monkeypatch.setattr(svc, "remove_stale_node", lambda: stopped.append("node"))
    svc.stop(wait=True)
    assert svc.state == "stopped" and stopped == ["detach", "server_stop", "node"]


def test_failed_attach_cleans_up(svc, monkeypatch):
    cleaned = []

    class P(object):
        pid = 1
        returncode = None

        def poll(self):
            return None
    monkeypatch.setattr(svc, "preflight", lambda: None)
    monkeypatch.setattr(svc, "server_start", lambda: setattr(svc, "server_proc", P()))
    monkeypatch.setattr(svc, "listener", lambda: ("127.0.0.1", 3241, 1))
    monkeypatch.setattr(svc, "client", lambda: type("C", (), {"flavor": "legacy", "available": True})())
    monkeypatch.setattr(svc, "quick_cycle", lambda: False)
    monkeypatch.setattr(svc, "detach", lambda: cleaned.append("detach"))
    monkeypatch.setattr(svc, "server_stop", lambda: cleaned.append("server_stop"))
    svc.start()
    assert wait_state(svc, ("error",)) == "error"
    assert cleaned == ["detach", "server_stop"]


def test_preflight_requires_explicit_slot(svc, monkeypatch):
    config.set_keys({"output_backend": "xinput", "xinput_index": -1})
    monkeypatch.setattr(svc, "client", lambda: type("C", (), {"flavor": "legacy", "available": True, "path": "x"})())
    monkeypatch.setattr(svc, "engine_exe", lambda: __file__)
    monkeypatch.setattr(bridge.engine, "version", lambda exe: "5.0.2.12")
    monkeypatch.setattr(svc, "server_cmd", lambda: [__file__])
    with pytest.raises(RuntimeError, match="Select the physical controller"):
        svc.preflight()


def test_cleanup_orphans_kills_only_when_stopped(svc, monkeypatch):
    killed, detached = [], []
    monkeypatch.setattr(bridge.winapi, "find_processes",
                        lambda name=None, path_prefix=None: [(111, name, "x")] if name == "server.exe" else [])
    monkeypatch.setattr(bridge.winapi, "kill_pid", lambda pid: killed.append(pid) or True)
    monkeypatch.setattr(svc, "detach", lambda: detached.append(1))
    assert svc.cleanup_orphans() == 1 and killed == [111] and detached == [1]
    svc.state = "running"
    assert svc.cleanup_orphans() == 0 and killed == [111]
