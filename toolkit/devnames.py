"""Human names for XInput controllers: brand (manufacturer) and product.

XInput only exposes a VID/PID (and for HID/Bluetooth pads usually the generic
045E:028E). The real names come from Windows' device tree:

* product  : DEVPKEY_Device_BusReportedDeviceDesc (the USB iProduct / Bluetooth name)
* brand    : the USB iManufacturer string descriptor, read from the parent hub
             (IOCTL_USB_GET_DESCRIPTOR_FROM_NODE_CONNECTION, no admin needed),
             else a vendor-ID table.

"Microsoft Gamepad" is used only when nothing names a brand.
Every function is best effort and never raises.
"""
import ctypes
import re
import sys
from ctypes import wintypes

IS_WIN = sys.platform == "win32"

# Well-known USB vendor IDs of game controllers.
VENDORS = {
    0x045E: "Microsoft", 0x054C: "Sony", 0x057E: "Nintendo", 0x37D7: "Flydigi", 0x04B4: "Flydigi",
    0x2DC8: "8BitDo", 0x0E6F: "PDP", 0x24C6: "PowerA", 0x20D6: "PowerA", 0x0F0D: "HORI",
    0x1532: "Razer", 0x046D: "Logitech", 0x2563: "ShanWan", 0x0079: "DragonRise", 0x3537: "GameSir",
    0x413D: "Black Shark", 0x0738: "Mad Catz", 0x044F: "Thrustmaster", 0x146B: "Nacon",
    0x1BAD: "Harmonix", 0x12AB: "Honey Bee", 0x11C0: "Betop", 0x20BC: "ShanWan",
}

# Strings that are not a brand / product name.
_GENERIC_BRAND = re.compile(r"^(?:\W*|generic|unknown|n/?a|none|usb|hid|controller|gamepad|game ?pad|joystick|"
                            r"\(standard.*\)|standard.*|microsoft xbox 360 controller)$", re.I)
_GENERIC_PRODUCT = re.compile(r"^(?:\W*|controller|game ?controller|gamepad|game ?pad|joystick|usb gamepad|"
                              r"usb joystick|usb input device|hid-compliant game controller|"
                              r"controller \(xbox 360 for windows\)|xbox 360 controller(?: for windows)?|"
                              r"xinput (?:compatible )?(?:hid )?controller|wireless controller)$", re.I)
_MS_ALIASES = re.compile(r"microsoft", re.I)

_CR_SUCCESS = 0


def clean_brand(s):
    s = re.sub(r"[©®™]|\(c\)|\(r\)", " ", s or "", flags=re.I)
    s = re.sub(r"[,.]?\s*\b(?:co\.?,?\s*ltd\.?|ltd\.?|inc\.?|corp\.?|corporation|limited|llc|gmbh|"
               r"technology|technologies|tech\.?|electronics?|international|trading)\b\.?", " ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" .,-_")
    if not s or _GENERIC_BRAND.match(s):
        return ""
    if _MS_ALIASES.search(s):
        return "Microsoft"
    return s[:1].upper() + s[1:] if s.islower() else s


def clean_product(s):
    s = re.sub(r"\s+", " ", (s or "").replace("\x00", "")).strip()
    return "" if not s or _GENERIC_PRODUCT.match(s) else s


def compose(brand="", product="", vid=None):
    """Display name. Brand from the device, else the vendor table; "Microsoft
    Gamepad" only when nothing names a brand or product."""
    brand = clean_brand(brand) or VENDORS.get(vid or 0, "")
    product = clean_product(product)
    if product and brand and brand.lower() in product.lower():
        return product
    if brand and product:
        return "%s %s" % (brand, product)
    if product:
        return product
    if brand and brand != "Microsoft":
        return "%s Gamepad" % brand
    return "Microsoft Gamepad"


# --------------------------------------------------------------------- Windows plumbing
class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, s):
        h = s.strip("{}").replace("-", "")
        g = cls(int(h[0:8], 16), int(h[8:12], 16), int(h[12:16], 16))
        for i in range(8):
            g.Data4[i] = int(h[16 + 2 * i:18 + 2 * i], 16)
        return g


class DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", ctypes.c_ulong)]


def _key(guid, pid):
    return DEVPROPKEY(GUID.parse(guid), pid)


_DEVPKEY_BUS_DESC = ("{540b947e-8b40-45bc-a8a2-6a0b894cbda2}", 4)
_DEVPKEY_DEVICE = "{a45c254e-df1c-4efd-8020-67d146a850e0}"
_DEVPKEY_DESC = (_DEVPKEY_DEVICE, 2)
_DEVPKEY_SERVICE = (_DEVPKEY_DEVICE, 6)
_DEVPKEY_MFG = (_DEVPKEY_DEVICE, 13)
_DEVPKEY_FRIENDLY = (_DEVPKEY_DEVICE, 14)
_DEVPKEY_ADDRESS = (_DEVPKEY_DEVICE, 30)
_HUB_IFACE = "{f18a0e88-c30c-11d0-8815-00a0c906bed8}"


def _cm():
    return ctypes.WinDLL("cfgmgr32")


def _locate(dev_id):
    inst = wintypes.DWORD()
    return inst.value if _cm().CM_Locate_DevNodeW(ctypes.byref(inst), dev_id, 0) == _CR_SUCCESS else None


def _parent(inst):
    p = wintypes.DWORD()
    return p.value if _cm().CM_Get_Parent(ctypes.byref(p), inst, 0) == _CR_SUCCESS else None


def _dev_id(inst):
    buf = ctypes.create_unicode_buffer(512)
    return buf.value if _cm().CM_Get_Device_IDW(inst, buf, 512, 0) == _CR_SUCCESS else ""


def _prop(inst, key):
    k = _key(*key)
    ptype = ctypes.c_ulong()
    size = ctypes.c_ulong(0)
    cm = _cm()
    cm.CM_Get_DevNode_PropertyW(inst, ctypes.byref(k), ctypes.byref(ptype), None, ctypes.byref(size), 0)
    if not size.value:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if cm.CM_Get_DevNode_PropertyW(inst, ctypes.byref(k), ctypes.byref(ptype), buf, ctypes.byref(size), 0):
        return None
    if ptype.value == 0x12:                                   # DEVPROP_TYPE_STRING
        return ctypes.wstring_at(ctypes.addressof(buf)).strip()
    if ptype.value == 0x07 and size.value >= 4:               # DEVPROP_TYPE_UINT32
        return ctypes.c_ulong.from_buffer(buf).value
    return None


def _hub_path(hub_id):
    g = GUID.parse(_HUB_IFACE)
    cm = _cm()
    ln = ctypes.c_ulong(0)
    if cm.CM_Get_Device_Interface_List_SizeW(ctypes.byref(ln), ctypes.byref(g), hub_id, 0) or ln.value < 2:
        return None
    buf = ctypes.create_unicode_buffer(ln.value)
    if cm.CM_Get_Device_Interface_ListW(ctypes.byref(g), hub_id, buf, ln.value, 0):
        return None
    return buf.value or None


class _SETUP(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("bmRequest", ctypes.c_ubyte), ("bRequest", ctypes.c_ubyte), ("wValue", ctypes.c_ushort),
                ("wIndex", ctypes.c_ushort), ("wLength", ctypes.c_ushort)]


class _DESC_REQ(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("ConnectionIndex", ctypes.c_ulong), ("SetupPacket", _SETUP), ("Data", ctypes.c_ubyte * 255)]


_IOCTL_GET_DESCRIPTOR = 0x220410


def _hub_descriptor(handle, port, dtype, index, lang=0, length=255):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    req = _DESC_REQ()
    req.ConnectionIndex = port
    req.SetupPacket.bmRequest = 0x80
    req.SetupPacket.bRequest = 6
    req.SetupPacket.wValue = (dtype << 8) | index
    req.SetupPacket.wIndex = lang
    req.SetupPacket.wLength = length
    out = ctypes.c_ulong()
    ok = k32.DeviceIoControl(handle, _IOCTL_GET_DESCRIPTOR, ctypes.byref(req), ctypes.sizeof(req),
                             ctypes.byref(req), ctypes.sizeof(req), ctypes.byref(out), None)
    if not ok:
        return b""
    n = max(0, out.value - 12)
    return bytes(req.Data[:n])


def usb_strings(inst):
    """(manufacturer, product) string descriptors of the USB device that owns
    devnode ``inst`` (walks up from an interface node to the device on a hub)."""
    if not IS_WIN:
        return "", ""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    node = inst
    for _ in range(4):
        par = _parent(node) if node else None
        if not par:
            break
        hub = _hub_path(_dev_id(par))
        port = _prop(node, _DEVPKEY_ADDRESS)
        if hub and isinstance(port, int) and port > 0:
            h = k32.CreateFileW(hub, 0x40000000, 0x2, None, 3, 0, None)   # GENERIC_WRITE, SHARE_WRITE
            if not h or h == wintypes.HANDLE(-1).value:
                return "", ""
            try:
                dd = _hub_descriptor(h, port, 1, 0, 0, 18)
                if len(dd) < 16:
                    return "", ""
                langs = _hub_descriptor(h, port, 3, 0, 0)
                lang = int.from_bytes(langs[2:4], "little") if len(langs) >= 4 else 0x0409

                def string(idx):
                    if not idx:
                        return ""
                    d = _hub_descriptor(h, port, 3, idx, lang)
                    return d[2:d[0] if d and d[0] <= len(d) else len(d)].decode("utf-16-le", "ignore").strip("\x00 ") \
                        if len(d) > 2 else ""
                return string(dd[14]), string(dd[15])
            finally:
                k32.CloseHandle(h)
        node = par
    return "", ""


_ID_RE = re.compile(r"VID[_&](?:000[12])?([0-9A-F]{4})[&_]PID[_&]([0-9A-F]{4})", re.I)


def parse_ids(dev_id):
    m = _ID_RE.search(dev_id or "")
    return (int(m.group(1), 16), int(m.group(2), 16)) if m else None


def xinput_nodes(ids=None):
    """Present XInput-capable physical controllers: wired XUSB/GIP devices and
    HID pads with an "IG_" (XInput) collection. -> [{id, vid, pid, inst}]"""
    from . import winapi
    out, seen = [], set()
    for dev_id in (ids if ids is not None else winapi.present_device_ids()):
        up = dev_id.upper()
        vp = parse_ids(up)
        if not vp or vp == (0x37D7, 0x2502):                 # the bridge's own virtual APEX 6 Pro
            continue
        is_hid_xinput = up.startswith("HID\\") and "IG_" in up
        is_usb = up.startswith("USB\\") and "&MI_" not in up
        if not (is_hid_xinput or is_usb):
            continue
        inst = _locate(dev_id) if ids is None else None
        if is_hid_xinput and inst and _usb_ancestor(inst):
            continue          # HID collection of a wired pad: the USB node below represents it
        if is_usb and ids is None:
            svc = (_prop(inst, _DEVPKEY_SERVICE) or "").lower() if inst else ""
            kids = _xusb_child(inst) if inst else False
            if not (svc.startswith(("xusb", "xboxgip", "dc1-controller")) or kids):
                continue
        key = vp + ("hid" if is_hid_xinput else "usb",)
        if key in seen:
            continue
        seen.add(key)
        out.append({"id": dev_id, "vid": vp[0], "pid": vp[1], "inst": inst})
    return out


def _usb_ancestor(inst):
    n = inst
    for _ in range(4):
        n = _parent(n)
        if not n:
            return False
        if _dev_id(n).upper().startswith("USB\VID_"):
            return True
    return False


def _xusb_child(inst):
    """Composite USB device whose interface runs the XInput driver."""
    cm = _cm()
    child = wintypes.DWORD()
    if cm.CM_Get_Child(ctypes.byref(child), inst, 0) != _CR_SUCCESS:
        return False
    node = child.value
    for _ in range(8):
        svc = (_prop(node, _DEVPKEY_SERVICE) or "").lower()
        if svc.startswith(("xusb", "xboxgip")):
            return True
        sib = wintypes.DWORD()
        if cm.CM_Get_Sibling(ctypes.byref(sib), node, 0) != _CR_SUCCESS:
            return False
        node = sib.value
    return False


def describe(node):
    """Brand + product for one xinput_nodes() entry."""
    inst = node.get("inst")
    product = brand = ""
    if inst:
        # The pad's own node, then (HID / Bluetooth pads only) its HID and Bluetooth
        # parents. Never hubs or host controllers ("USB Root Hub", "...Controller").
        n = inst
        for _ in range(3):
            dev_id = _dev_id(n).upper()
            if not dev_id.startswith(("USB\VID_", "HID\\", "BTHENUM\\", "BTHLEDEVICE\\", "{")):
                break
            product = clean_product(_prop(n, _DEVPKEY_BUS_DESC) or "")
            if not product and dev_id.startswith(("BTHENUM\\", "BTHLEDEVICE\\")):
                product = clean_product(_prop(n, _DEVPKEY_FRIENDLY) or "")
            if product or dev_id.startswith("USB\\"):
                break
            n = _parent(n)
            if not n:
                break
        if node["id"].upper().startswith("USB\\"):
            mfr, prod = usb_strings(inst)
            brand = clean_brand(mfr)
            product = product or clean_product(prod)
    return {"brand": brand or VENDORS.get(node["vid"], ""), "product": product,
            "name": compose(brand, product, node["vid"]), "vid": node["vid"], "pid": node["pid"]}


def match_slots(present, nodes):
    """Assign device-tree controllers to XInput slots.
    present: {slot: (vid, pid) | None}. HID/Bluetooth pads report the generic
    045E:028E through XInput, so they are matched by elimination."""
    out, used = {}, set()
    for slot, vp in sorted(present.items()):
        if vp == (0x37D7, 0x2502):
            continue
        for i, n in enumerate(nodes):
            if i not in used and vp and (n["vid"], n["pid"]) == vp:
                out[slot] = n
                used.add(i)
                break
    left = [s for s, vp in sorted(present.items()) if s not in out and vp != (0x37D7, 0x2502)]
    rest = [n for i, n in enumerate(nodes) if i not in used]
    if left and rest and len(left) == len(rest):
        for s, n in zip(left, rest):
            out[s] = n
    return out


def names_for_slots(present):
    """{slot: {"brand","product","name","vid","pid"}} for physical controllers."""
    if not IS_WIN:
        return {}
    try:
        return {s: describe(n) for s, n in match_slots(present, xinput_nodes()).items()}
    except Exception:
        return {}
