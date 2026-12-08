"""Controller names (brand from the device), polling-rate and circularity maths."""
import math

from toolkit import devnames, xinput


def test_compose_prefers_device_brand_and_product():
    assert devnames.compose("FANTECH", "WGP13", 0x1234) == "FANTECH WGP13"
    assert devnames.compose("GuliKit", "GuliKit KingKong 2 Pro", 0x1) == "GuliKit KingKong 2 Pro"
    assert devnames.compose("Rexus Co., Ltd.", "Gladius GX200", 0x1) == "Rexus Gladius GX200"
    assert devnames.compose("", "", 0x2DC8) == "8BitDo Gamepad"           # brand from the vendor table
    assert devnames.compose("", "Xbox Wireless Controller", 0x045E) == "Microsoft Xbox Wireless Controller"


def test_microsoft_gamepad_only_without_any_brand():
    assert devnames.compose("Gamepad", "Controller", 0x045E) == "Microsoft Gamepad"
    assert devnames.compose("©Microsoft Corporation", "Controller (XBOX 360 For Windows)", 0x045E) == "Microsoft Gamepad"
    assert devnames.compose("", "", None) == "Microsoft Gamepad"
    assert devnames.compose("", "", 0xFFFF) == "Microsoft Gamepad"


def test_parse_ids_usb_hid_bluetooth():
    assert devnames.parse_ids(r"USB\VID_045E&PID_028E\6&1") == (0x045E, 0x028E)
    assert devnames.parse_ids(r"HID\{00001124-0000-1000-8000-00805f9b34fb}_VID&0002045e_PID&0b13&IG_00\9&1") == (0x045E, 0x0B13)
    assert devnames.parse_ids("ROOT\\SYSTEM\\0001") is None


def test_match_slots_exact_then_by_elimination():
    usb = {"id": "USB", "vid": 0x2DC8, "pid": 0x3106}
    bt = {"id": "HID", "vid": 0x045E, "pid": 0x0B13}
    present = {0: (0x37D7, 0x2502), 1: (0x2DC8, 0x3106), 2: (0x045E, 0x028E)}
    m = devnames.match_slots(present, [bt, usb])
    assert m[1] is usb and m[2] is bt and 0 not in m
    # two unknown pads, one unmatched node: ambiguous -> no guess
    assert devnames.match_slots({0: (0x045E, 0x028E), 1: (0x045E, 0x028E)}, [bt]) == {}


def _samples(period_ticks, n=8000, dt=0.00025):
    out, p = [], 0
    for k in range(n):
        if k % period_ticks == 0:
            p += 1
        out.append((k * dt, p))
    return out


def test_poll_rate_snaps_to_common_rates():
    for ticks, hz in ((4, 1000), (8, 500), (16, 250), (32, 125)):
        r = xinput.poll_rate_from_samples(_samples(ticks))
        assert r["nominal"] == hz, (ticks, r)
    assert xinput.poll_rate_from_samples([(k * 0.001, 7) for k in range(3000)])["hz"] == 0   # not moving


def test_circularity_perfect_circle_and_square_gate():
    circle, square = [None] * xinput.CIRC_BINS, [None] * xinput.CIRC_BINS
    for k in range(3600):
        a = k / 3600.0 * 2 * math.pi
        c, s = math.cos(a), math.sin(a)
        xinput.circ_add(circle, int(32767 * c), int(32767 * s))
        m = max(abs(c), abs(s))
        xinput.circ_add(square, int(32767 * c / m), int(32767 * s / m))
    assert xinput.circ_summary(circle)["avg_error"] == 0.0
    assert xinput.circ_summary(circle)["coverage"] == 100
    assert 13 < xinput.circ_summary(square)["avg_error"] < 16
    empty = xinput.circ_summary([None] * xinput.CIRC_BINS)
    assert empty["avg_error"] is None and empty["coverage"] == 0
    tiny = [None] * xinput.CIRC_BINS
    xinput.circ_add(tiny, 1000, 1000)                 # inside the dead zone: ignored
    assert xinput.circ_summary(tiny)["coverage"] == 0
