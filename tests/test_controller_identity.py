"""Output controller follows the chosen pad's VID/PID, never the virtual APEX 6 Pro.

Regression for: after a bridge/audio restart the virtual APEX 6 Pro (37D7:2502)
took XInput slot 0, the physical pad moved to slot 1, and a slot-only selection
sent the rumble to the virtual device.
"""
import itertools

import pytest

import engine_xinput
import xinput_bridge
from toolkit import config, xinput

VIRT = (0x37D7, 0x2502)
PAD = (0x045E, 0x028E)
PAD2 = (0x37D7, 0x2501)


CASES = [
    # present, want, want_id, expected
    ({0: VIRT, 1: PAD}, 0, None, 1),            # slot-only config, virtual took slot 0
    ({0: VIRT, 1: PAD}, 1, None, 1),
    ({0: PAD, 1: VIRT}, 1, None, 0),            # flipped the other way
    ({0: VIRT, 1: PAD}, 0, PAD, 1),             # identity wins over stale index
    ({0: VIRT}, 0, PAD, None),                  # chosen pad offline -> nothing (never virtual)
    ({0: VIRT, 1: PAD, 2: PAD2}, 1, PAD2, 2),   # two pads: the chosen one
    ({0: VIRT, 1: PAD}, -1, None, 1),           # auto never picks the virtual device
    ({}, 0, PAD, None),
    ({0: None, 1: None}, 1, PAD, 1),            # no CapsEx: fall back to the index
    ({1: PAD}, 3, None, 1),                     # only pad moved slots
    ({1: PAD, 2: PAD2}, 3, None, None),         # ambiguous without identity
]


@pytest.mark.parametrize("present,want,want_id,expected", CASES)
def test_pick_slot(present, want, want_id, expected):
    assert engine_xinput.pick_slot(present, want, want_id) == expected
    # the dashboard uses its own copy; both must agree
    assert xinput.pick_slot(present, want, want_id) == expected


def test_pick_slot_copies_agree_exhaustively():
    ids = [None, VIRT, PAD, PAD2]
    for combo in itertools.product(ids + ["-"], repeat=3):
        present = {i: v for i, v in enumerate(combo) if v != "-"}
        for want in (-1, 0, 1, 2, 3):
            for want_id in (None, PAD, PAD2):
                assert engine_xinput.pick_slot(present, want, want_id) == xinput.pick_slot(present, want, want_id)


def test_parse_id_variants():
    for f in (engine_xinput.parse_id, xinput.parse_id):
        assert f("045E", "028E") == PAD
        assert f(0x045E, 0x028E) == PAD
        assert f("", "") is None and f(None, None) is None and f("zz", "1") is None


def test_set_slot_records_identity_and_refuses_virtual(sandbox, monkeypatch):
    ids = {0: VIRT, 1: PAD}
    monkeypatch.setattr(xinput, "identify", lambda s: {"vid": ids[s][0], "pid": ids[s][1], "ids_reliable": True})
    config.set_slot(1)
    cfg, _ = config.load_cfg()
    assert (cfg["xinput_index"], cfg["xinput_vid"], cfg["xinput_pid"]) == (1, "045E", "028E")
    with pytest.raises(ValueError, match="virtual"):
        config.set_slot(0)


def test_remember_identity_upgrades_slot_only_config(sandbox, monkeypatch):
    config.set_keys({"output_backend": "xinput", "xinput_index": 0, "xinput_vid": "", "xinput_pid": ""})
    monkeypatch.setattr(xinput, "present_map", lambda: {0: VIRT, 1: PAD})
    assert config.remember_identity() == "045E:028E"
    cfg, _ = config.load_cfg()
    assert (cfg["xinput_index"], cfg["xinput_vid"], cfg["xinput_pid"]) == (1, "045E", "028E")
    assert config.remember_identity() is None          # idempotent


def test_effective_slot_follows_identity(monkeypatch):
    cfg = {"xinput_index": 0, "xinput_vid": "045E", "xinput_pid": "028E"}
    assert xinput.effective_slot(cfg, {0: VIRT, 1: PAD}) == 1
    assert xinput.effective_slot(cfg, {0: VIRT}) == -1
    assert xinput.effective_slot({"xinput_index": -1}, {0: PAD}) == -1   # nothing chosen


def test_mirror_hot_switch_off_returns_none(monkeypatch):
    monkeypatch.setattr(xinput_bridge, "start_if_enabled", lambda g: pytest.fail("must not start when off"))
    assert xinput_bridge.current_report(lambda k, d=None: {"input_bridge": 0}.get(k, d)) is None


def test_mirror_uses_configured_identity(monkeypatch):
    monkeypatch.setattr(engine_xinput, "_CAPEX", object())
    monkeypatch.setattr(engine_xinput, "slot_identity", lambda i: {0: VIRT, 1: PAD}.get(i))
    monkeypatch.setattr(xinput_bridge, "_read", lambda i: (1, None) if i in (0, 1) else None)
    cfg = {"xinput_vid": "045E", "xinput_pid": "028E"}
    assert xinput_bridge._identity_slot(lambda k, d=None: cfg.get(k, d)) == 1
    assert xinput_bridge._identity_slot(lambda k, d=None: d) is None     # no identity -> fingerprint scan


def test_ghost_nodes_only_disconnected_virtual_children_first(monkeypatch):
    from toolkit import bridge
    bs = chr(92)
    live = "USB" + bs + "VID_37D7&PID_2502" + bs + "APEX6_9999"
    old_parent = "USB" + bs + "VID_37D7&PID_2502" + bs + "APEX6_1382"
    old_iface = "USB" + bs + "VID_37D7&PID_2502&MI_00" + bs + "3&1&0&0000"
    old_hid = "HID" + bs + "VID_37D7&PID_2502&MI_01" + bs + "4&2&0&0000"
    other = "USB" + bs + "VID_045E&PID_028E" + bs + "1"

    def ids(enumerator=None, present_only=True):
        return [live, other] if present_only else [old_parent, live, old_iface, other, old_hid]
    monkeypatch.setattr(bridge.winapi, "present_device_ids", ids)
    assert bridge.ghost_virtual_nodes() == [old_hid, old_iface, old_parent]

    removed = []
    monkeypatch.setattr(bridge.winapi, "run_hidden", lambda cmd, timeout=0: removed.append(cmd[-1]) or (0, ""))
    svc = bridge.BridgeService()
    assert svc.remove_stale_node(limit=2) == 2 and removed == [old_hid, old_iface]
    assert live not in removed and other not in removed
