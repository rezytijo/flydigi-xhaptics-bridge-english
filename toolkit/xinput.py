"""XInput controller detection, live state and motor tests.

Identification rules (spec section 9):
* A brand is never inferred from the slot number.
* Vendor/product IDs come from the undocumented but long-stable
  XInputGetCapabilitiesEx (xinput1_4 ordinal 108). When it is unavailable the
  controller is shown as "XInput controller" and the user confirms manually.
* The bridge's own virtual controller is VID 37D7 / PID 2502. Without IDs the
  packet-rate heuristic from xinput_bridge.py is used (virtual ~12700 pkt/s,
  physical ~820 pkt/s) and the result is flagged as a guess.
"""
import ctypes
import math
import threading
import time

VIRTUAL_VID, VIRTUAL_PID = 0x37D7, 0x2502

VENDORS = {
    0x045E: "Microsoft", 0x054C: "Sony", 0x057E: "Nintendo", 0x37D7: "Flydigi",
    0x2DC8: "8BitDo", 0x0E6F: "PDP", 0x24C6: "PowerA", 0x0F0D: "HORI",
    0x1532: "Razer", 0x046D: "Logitech", 0x2563: "ShanWan", 0x0079: "DragonRise",
    0x20D6: "PowerA", 0x3537: "GameSir", 0x413D: "Black Shark",
}

BUTTONS = [
    (0x0001, "up"), (0x0002, "down"), (0x0004, "left"), (0x0008, "right"),
    (0x0010, "start"), (0x0020, "back"), (0x0040, "ls"), (0x0080, "rs"),
    (0x0100, "lb"), (0x0200, "rb"), (0x1000, "a"), (0x2000, "b"),
    (0x4000, "x"), (0x8000, "y"),
]


class GAMEPAD(ctypes.Structure):
    _fields_ = [("wButtons", ctypes.c_ushort), ("bLeftTrigger", ctypes.c_ubyte),
                ("bRightTrigger", ctypes.c_ubyte), ("sThumbLX", ctypes.c_short),
                ("sThumbLY", ctypes.c_short), ("sThumbRX", ctypes.c_short),
                ("sThumbRY", ctypes.c_short)]


class STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", ctypes.c_ulong), ("Gamepad", GAMEPAD)]


class VIBRATION(ctypes.Structure):
    _fields_ = [("wLeftMotorSpeed", ctypes.c_ushort), ("wRightMotorSpeed", ctypes.c_ushort)]


class CAPABILITIES(ctypes.Structure):
    _fields_ = [("Type", ctypes.c_ubyte), ("SubType", ctypes.c_ubyte), ("Flags", ctypes.c_ushort),
                ("Gamepad", GAMEPAD), ("Vibration", VIBRATION)]


class CAPABILITIES_EX(ctypes.Structure):
    _fields_ = [("Capabilities", CAPABILITIES), ("VendorId", ctypes.c_ushort),
                ("ProductId", ctypes.c_ushort), ("ProductVersion", ctypes.c_ushort),
                ("unk1", ctypes.c_ushort), ("unk2", ctypes.c_ulong)]


SUBTYPES = {1: "Gamepad", 2: "Wheel", 3: "Arcade stick", 4: "Flight stick", 5: "Dance pad",
            6: "Guitar", 8: "Drum kit", 0x13: "Arcade pad"}

_DLL = None
_DLL_NAME = ""
_GET = _SET = _CAPEX = _CAPS = None


def _load():
    global _DLL, _DLL_NAME, _GET, _SET, _CAPEX, _CAPS
    if _DLL is not None:
        return _DLL is not False
    for name in ("xinput1_4", "xinput1_3", "XInput9_1_0"):
        try:
            dll = ctypes.WinDLL(name)
        except (OSError, AttributeError):
            continue
        _DLL, _DLL_NAME = dll, name
        _GET = dll.XInputGetState
        _GET.argtypes = [ctypes.c_uint, ctypes.POINTER(STATE)]
        _GET.restype = ctypes.c_uint
        _SET = dll.XInputSetState
        _SET.argtypes = [ctypes.c_uint, ctypes.POINTER(VIBRATION)]
        _SET.restype = ctypes.c_uint
        try:
            _CAPS = dll.XInputGetCapabilities
            _CAPS.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(CAPABILITIES)]
            _CAPS.restype = ctypes.c_uint
        except AttributeError:
            _CAPS = None
        if name == "xinput1_4":
            try:
                f = dll[108]
                f.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(CAPABILITIES_EX)]
                f.restype = ctypes.c_uint
                _CAPEX = f
            except (AttributeError, OSError):
                _CAPEX = None
        return True
    _DLL = False
    return False


def available():
    return _load()


def dll_name():
    _load()
    return _DLL_NAME


def read(slot):
    """STATE or None if the slot is empty."""
    if not _load():
        return None
    s = STATE()
    return s if _GET(slot, ctypes.byref(s)) == 0 else None


def state_dict(slot):
    s = read(slot)
    if s is None:
        return {"slot": slot, "connected": False}
    g = s.Gamepad
    return {
        "slot": slot, "connected": True, "packet": int(s.dwPacketNumber),
        "buttons": [n for bit, n in BUTTONS if g.wButtons & bit],
        "lt": g.bLeftTrigger, "rt": g.bRightTrigger,
        "lx": g.sThumbLX, "ly": g.sThumbLY, "rx": g.sThumbRX, "ry": g.sThumbRY,
    }


def identify(slot):
    info = {"vid": None, "pid": None, "subtype": "", "ids_reliable": False}
    if not _load():
        return info
    if _CAPEX is not None:
        c = CAPABILITIES_EX()
        try:
            if _CAPEX(1, slot, 0, ctypes.byref(c)) == 0:
                info.update(vid=c.VendorId, pid=c.ProductId, ids_reliable=bool(c.VendorId),
                            subtype=SUBTYPES.get(c.Capabilities.SubType, ""))
                return info
        except Exception:
            pass
    if _CAPS is not None:
        c = CAPABILITIES()
        if _CAPS(slot, 1, ctypes.byref(c)) == 0:
            info["subtype"] = SUBTYPES.get(c.SubType, "")
    return info


def packet_rate(slot, window=0.4):
    a = read(slot)
    if a is None:
        return None
    t0 = time.perf_counter()
    time.sleep(window)
    b = read(slot)
    if b is None:
        return None
    return ((b.dwPacketNumber - a.dwPacketNumber) & 0xFFFFFFFF) / max(0.05, time.perf_counter() - t0)


COMMON_RATES = (125, 250, 500, 1000, 2000, 4000, 8000)


def nearest_rate(hz):
    """Snap a measured report rate to the usual USB/Bluetooth polling rates."""
    if not hz:
        return 0
    best = min(COMMON_RATES, key=lambda r: abs(r - hz))
    return best if abs(best - hz) <= best * 0.2 else 0


def poll_rate_from_samples(samples, window=0.25):
    """samples: [(t, packet)] taken much faster than the pad reports. The packet
    number grows by one per input report that changed something, so while the
    user keeps moving a stick, packets per second = the controller's report
    (polling) rate. Uses only windows with continuous movement; returns
    {"hz", "peak_hz", "nominal", "active_s"}."""
    rates = []
    if len(samples) < 2:
        return {"hz": 0, "peak_hz": 0, "nominal": 0, "active_s": 0.0}
    i = 0
    t_end = samples[-1][0]
    while i < len(samples) - 1:
        t0, p0 = samples[i]
        j = i
        while j < len(samples) - 1 and samples[j][0] - t0 < window:
            j += 1
        if samples[j][0] - t0 < window * 0.8:
            break
        dp = (samples[j][1] - p0) & 0xFFFFFFFF
        # a change in most 10 ms buckets = continuous movement (>= 100 Hz)
        buckets = {int((t - t0) / 0.010) for (t, p), (_, q) in zip(samples[i:j], samples[i + 1:j + 1]) if p != q}
        if dp and len(buckets) >= 0.6 * (window / 0.010):
            rates.append(dp / (samples[j][0] - t0))
        i = j
        if samples[i][0] >= t_end:
            break
    if not rates:
        return {"hz": 0, "peak_hz": 0, "nominal": 0, "active_s": 0.0}
    rates.sort()
    hz = rates[len(rates) // 2]
    return {"hz": round(hz), "peak_hz": round(rates[-1]), "nominal": nearest_rate(hz),
            "active_s": round(len(rates) * window, 2)}


def measure_poll_rate(slot, seconds=3.0):
    """Sample XInput as fast as possible for ``seconds`` (1 ms timer resolution)."""
    if read(slot) is None:
        return {"ok": False, "message": "Controller not connected", "hz": 0}
    winmm = None
    try:
        winmm = ctypes.WinDLL("winmm")
        winmm.timeBeginPeriod(1)
    except Exception:
        winmm = None
    samples = []
    try:
        end = time.perf_counter() + seconds
        last = None
        while True:
            now = time.perf_counter()
            if now >= end:
                break
            s = read(slot)
            if s is None:
                return {"ok": False, "message": "Controller disconnected", "hz": 0}
            if s.dwPacketNumber != last:
                samples.append((now, s.dwPacketNumber))
                last = s.dwPacketNumber
            elif not samples or now - samples[-1][0] > 0.002:
                samples.append((now, s.dwPacketNumber))
            time.sleep(0.0002)
    finally:
        if winmm:
            try:
                winmm.timeEndPeriod(1)
            except Exception:
                pass
    r = poll_rate_from_samples(samples)
    r["ok"] = bool(r["hz"])
    r["message"] = "" if r["hz"] else "Keep moving a stick in circles during the measurement."
    return r


CIRC_BINS = 72                      # 5 degree sectors, like common gamepad testers


def circ_summary(bins):
    """bins: max stick radius per sector (None = not reached yet).
    avg_error = mean |r - 1| over the reached sectors, in percent of full throw
    (0 % = perfect circle; outer-gate overshoot and shortfall both count)."""
    got = [r for r in bins if r is not None]
    cov = len(got) / float(len(bins)) if bins else 0.0
    err = sum(abs(r - 1.0) for r in got) / len(got) * 100.0 if got else None
    return {"bins": [None if r is None else round(r, 4) for r in bins], "coverage": round(cov * 100),
            "avg_error": None if err is None else round(err, 1)}


def circ_add(bins, x, y, min_r=0.25):
    nx = max(-1.0, x / 32768.0) if x < 0 else x / 32767.0
    ny = max(-1.0, y / 32768.0) if y < 0 else y / 32767.0
    r = math.hypot(nx, ny)
    if r < min_r:
        return
    a = math.atan2(ny, nx) % (2 * math.pi)
    i = min(len(bins) - 1, int(a / (2 * math.pi / len(bins))))
    if bins[i] is None or r > bins[i]:
        bins[i] = r


class CircularityTest(object):
    """Samples one slot at ~1 kHz in the background while active."""

    def __init__(self):
        self.lock = threading.Lock()
        self.active = False
        self.slot = -1
        self.ls = [None] * CIRC_BINS
        self.rs = [None] * CIRC_BINS
        self._gen = 0

    def start(self, slot):
        with self.lock:
            self._gen += 1
            gen = self._gen
            self.active, self.slot = True, int(slot)
            self.ls, self.rs = [None] * CIRC_BINS, [None] * CIRC_BINS
        threading.Thread(target=self._run, args=(gen,), name="circularity", daemon=True).start()

    def stop(self):
        with self.lock:
            self.active = False
            self._gen += 1

    def reset(self):
        with self.lock:
            self.ls, self.rs = [None] * CIRC_BINS, [None] * CIRC_BINS

    def snapshot(self):
        with self.lock:
            return {"active": self.active, "slot": self.slot,
                    "ls": circ_summary(self.ls), "rs": circ_summary(self.rs)}

    def _run(self, gen):
        winmm = None
        try:
            winmm = ctypes.WinDLL("winmm")
            winmm.timeBeginPeriod(1)
        except Exception:
            winmm = None
        deadline = time.time() + 300           # never sample forever
        try:
            while time.time() < deadline:
                with self.lock:
                    if gen != self._gen or not self.active:
                        return
                    slot = self.slot
                st = read(slot)
                if st is not None:
                    g = st.Gamepad
                    with self.lock:
                        circ_add(self.ls, g.sThumbLX, g.sThumbLY)
                        circ_add(self.rs, g.sThumbRX, g.sThumbRY)
                time.sleep(0.001)
        finally:
            if winmm:
                try:
                    winmm.timeEndPeriod(1)
                except Exception:
                    pass
            with self.lock:
                if gen == self._gen:
                    self.active = False


CIRCULARITY = CircularityTest()


def classify(ident, rate=None):
    """('virtual'|'physical'|'unknown', reliable_bool)."""
    if ident.get("ids_reliable"):
        virt = ident["vid"] == VIRTUAL_VID and ident["pid"] == VIRTUAL_PID
        return ("virtual" if virt else "physical"), True
    if rate is not None:
        if rate > 5000:
            return "virtual", False
        if rate > 0:
            return "physical", False
    return "unknown", False


def name_for(ident, kind):
    if kind == "virtual" and ident.get("ids_reliable"):
        return "Virtual bridge device (APEX 6 Pro emulation)"
    vid = ident.get("vid")
    if ident.get("ids_reliable") and vid:
        vendor = VENDORS.get(vid)
        label = ident.get("subtype") or "controller"
        return ("%s %s" % (vendor, label.lower())) if vendor else "XInput %s" % label.lower()
    return "XInput controller"


def _fallback_name(ident):
    from . import devnames
    return devnames.compose("", "", ident.get("vid") if ident.get("ids_reliable") else None)


def scan(measure_rate=True, selected=-1):
    """Full scan of the four XInput slots."""
    res = []
    idents = {s: identify(s) for s in range(4) if read(s) is not None}
    try:
        from . import devnames
        present = {s: ((i["vid"], i["pid"]) if i.get("ids_reliable") else None) for s, i in idents.items()}
        names = devnames.names_for_slots(present)
    except Exception:
        names = {}
    for slot in range(4):
        st = state_dict(slot)
        if not st["connected"]:
            res.append({"slot": slot, "connected": False, "selected": slot == selected})
            continue
        ident = idents.get(slot) or identify(slot)
        rate = packet_rate(slot, 0.25) if measure_rate and not ident.get("ids_reliable") else None
        kind, reliable = classify(ident, rate)
        dn = names.get(slot) or {}
        name = name_for(ident, kind)
        if kind != "virtual":
            name = dn.get("name") or _fallback_name(ident)
        st.update({
            "selected": slot == selected, "kind": kind, "kind_reliable": reliable,
            "name": name, "brand": dn.get("brand", ""), "product": dn.get("product", ""),
            "subtype": ident.get("subtype") or "",
            "vid": ("%04X" % ident["vid"]) if ident.get("vid") else "",
            "pid": ("%04X" % ident["pid"]) if ident.get("pid") else "",
            "packet_rate": round(rate) if rate is not None else None,
        })
        res.append(st)
    return res


VIRTUAL_ID = (0x37D7, 0x2502)


def parse_id(vid, pid):
    """cfg xinput_vid / xinput_pid -> (vid, pid) or None (same rules as engine_xinput)."""
    def one(v):
        if v in (None, "", 0):
            return None
        return int(v, 16) if isinstance(v, str) else int(v)
    try:
        a, b = one(vid), one(pid)
    except (TypeError, ValueError):
        return None
    return (a, b) if a and b is not None else None


def pick_slot(present, want, want_id=None):
    """Same selection as engine_xinput.pick_slot (kept in sync by tests): the
    output follows the chosen controller's VID/PID and never the virtual APEX 6 Pro."""
    cands = [s for s in sorted(present) if present[s] != VIRTUAL_ID]
    known = any(present[s] is not None for s in cands)
    if want_id and known:
        hits = [s for s in cands if present[s] == want_id]
        if hits:
            return want if want in hits else hits[0]
        return None
    if want is not None and want >= 0:
        if want in cands:
            return want
        if want in present or len(cands) == 1:
            return cands[0] if cands else None
        return None
    return cands[0] if cands else None


def present_map():
    out = {}
    for slot in range(4):
        if read(slot) is not None:
            i = identify(slot)
            out[slot] = (i["vid"], i["pid"]) if i.get("ids_reliable") else None
    return out


def effective_slot(cfg, present=None):
    """Slot the bridge actually drives for this config, or -1 (none / offline)."""
    try:
        want = int(cfg.get("xinput_index", -1))
    except (TypeError, ValueError):
        want = -1
    want_id = parse_id(cfg.get("xinput_vid"), cfg.get("xinput_pid"))
    if want < 0 and not want_id:
        return -1                         # nothing selected yet
    r = pick_slot(present_map() if present is None else present, want, want_id)
    return -1 if r is None else r


def physical_candidates(scan_result):
    return [c for c in scan_result if c.get("connected") and c.get("kind") == "physical"]


_VIB_LOCK = threading.Lock()


def vibrate(slot, left=0.25, right=0.25, ms=500):
    """Blocking motor test, always returns the motors to zero.
    Returns (ok, message)."""
    if not _load():
        return False, "XInput is not available on this system"
    if read(slot) is None:
        return False, "Slot %d is not connected" % slot
    left = max(0.0, min(1.0, float(left)))
    right = max(0.0, min(1.0, float(right)))
    ms = max(50, min(2000, int(ms)))
    with _VIB_LOCK:
        v = VIBRATION(int(left * 65535), int(right * 65535))
        try:
            rc = _SET(slot, ctypes.byref(v))
            if rc != 0:
                return False, "XInputSetState returned %d" % rc
            time.sleep(ms / 1000.0)
        finally:
            z = VIBRATION(0, 0)
            _SET(slot, ctypes.byref(z))
    return True, "XInput accepted the vibration command"
