"""Thin ctypes wrappers around the Windows APIs the toolkit needs.

Everything here avoids spawning console processes (no PowerShell), so it is
cheap enough to be polled by the dashboard. Each function degrades to a safe
"unknown" value off Windows or when an API is unavailable.
"""
import ctypes
import os
import subprocess
import sys

IS_WIN = os.name == "nt"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

if IS_WIN:
    from ctypes import wintypes
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
else:  # pragma: no cover - the toolkit only ships for Windows
    wintypes = None
    _k32 = _shell32 = _user32 = None


# --------------------------------------------------------------------------
# Privileges and OS
# --------------------------------------------------------------------------
def is_admin():
    if not IS_WIN:
        return False
    try:
        return bool(_shell32.IsUserAnAdmin())
    except Exception:
        return False


def os_info():
    """Returns dict(major, minor, build, x64, arch, name)."""
    info = {"major": 0, "minor": 0, "build": 0, "x64": False, "arch": "", "name": "Unknown"}
    if not IS_WIN:
        return info

    class OSVERSIONINFOEXW(ctypes.Structure):
        _fields_ = [("dwOSVersionInfoSize", wintypes.DWORD), ("dwMajorVersion", wintypes.DWORD),
                    ("dwMinorVersion", wintypes.DWORD), ("dwBuildNumber", wintypes.DWORD),
                    ("dwPlatformId", wintypes.DWORD), ("szCSDVersion", wintypes.WCHAR * 128),
                    ("wServicePackMajor", wintypes.WORD), ("wServicePackMinor", wintypes.WORD),
                    ("wSuiteMask", wintypes.WORD), ("wProductType", wintypes.BYTE),
                    ("wReserved", wintypes.BYTE)]
    try:
        v = OSVERSIONINFOEXW()
        v.dwOSVersionInfoSize = ctypes.sizeof(v)
        ctypes.WinDLL("ntdll").RtlGetVersion(ctypes.byref(v))
        info.update(major=v.dwMajorVersion, minor=v.dwMinorVersion, build=v.dwBuildNumber)
    except Exception:
        pass
    arch = (os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE") or "").upper()
    info["arch"] = arch
    info["x64"] = arch == "AMD64"
    if info["major"] == 10:
        info["name"] = "Windows 11" if info["build"] >= 22000 else "Windows 10"
    elif info["major"]:
        info["name"] = "Windows %d.%d" % (info["major"], info["minor"])
    return info


def file_version(path):
    """Fixed file version of a PE file as a tuple (a, b, c, d), or None."""
    if not IS_WIN or not path or not os.path.isfile(path):
        return None
    try:
        ver = ctypes.WinDLL("version")
        size = ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(path, 0, size, buf):
            return None
        ptr = ctypes.c_void_p()
        ln = wintypes.UINT()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(ln)) or not ln.value:
            return None

        class VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [("sig", wintypes.DWORD), ("struc", wintypes.DWORD),
                        ("fvMS", wintypes.DWORD), ("fvLS", wintypes.DWORD),
                        ("pvMS", wintypes.DWORD), ("pvLS", wintypes.DWORD)]
        fi = ctypes.cast(ptr, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
        return (fi.fvMS >> 16, fi.fvMS & 0xFFFF, fi.fvLS >> 16, fi.fvLS & 0xFFFF)
    except Exception:
        return None


def version_str(v):
    return ".".join(str(x) for x in v) if v else ""


# --------------------------------------------------------------------------
# Processes
# --------------------------------------------------------------------------
def list_processes():
    """[(pid, exe_name, full_path_or_empty)] via Toolhelp32; no child process."""
    out = []
    if not IS_WIN:
        return out

    class PE32(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return out
    try:
        e = PE32()
        e.dwSize = ctypes.sizeof(PE32)
        ok = _k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out.append((int(e.th32ProcessID), e.szExeFile, ""))
            ok = _k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        _k32.CloseHandle(snap)
    return out


def process_path(pid):
    if not IS_WIN or not pid:
        return ""
    _k32.OpenProcess.restype = wintypes.HANDLE
    h = _k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(1024)
        if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return buf.value
        return ""
    finally:
        _k32.CloseHandle(h)


def find_processes(name=None, path_prefix=None, contains=None):
    """Processes filtered by exact exe name and/or full-path prefix."""
    res = []
    for pid, exe, _ in list_processes():
        low = exe.lower()
        if name and low != name.lower():
            continue
        if contains and contains.lower() not in low:
            continue
        full = process_path(pid) if (path_prefix or name or contains) else ""
        if path_prefix:
            if not full or not os.path.normcase(full).startswith(os.path.normcase(path_prefix)):
                continue
        res.append((pid, exe, full))
    return res


def process_start_time(pid):
    """Creation time as FILETIME integer (stable identity check), or 0."""
    if not IS_WIN or not pid:
        return 0
    _k32.OpenProcess.restype = wintypes.HANDLE
    h = _k32.OpenProcess(0x1000, False, int(pid))
    if not h:
        return 0
    try:
        c, e, k, u = (wintypes.FILETIME() for _ in range(4))
        if _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
            return (c.dwHighDateTime << 32) | c.dwLowDateTime
        return 0
    finally:
        _k32.CloseHandle(h)


def kill_pid(pid):
    if not IS_WIN or not pid:
        return False
    _k32.OpenProcess.restype = wintypes.HANDLE
    h = _k32.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
    if not h:
        return False
    try:
        return bool(_k32.TerminateProcess(h, 1))
    finally:
        _k32.CloseHandle(h)


# --------------------------------------------------------------------------
# TCP listeners (GetExtendedTcpTable) - replaces Get-NetTCPConnection
# --------------------------------------------------------------------------
def tcp_listeners(port=None):
    """[(local_ip, port, pid)] for IPv4 sockets in LISTEN state."""
    res = []
    if not IS_WIN:
        return res
    try:
        iphlp = ctypes.WinDLL("iphlpapi")
        size = wintypes.DWORD(0)
        TCP_TABLE_OWNER_PID_LISTENER = 3
        AF_INET = 2
        iphlp.GetExtendedTcpTable(None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
        buf = ctypes.create_string_buffer(size.value + 64)
        size = wintypes.DWORD(len(buf))
        if iphlp.GetExtendedTcpTable(buf, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0):
            return res

        class ROW(ctypes.Structure):
            _fields_ = [("state", wintypes.DWORD), ("laddr", wintypes.DWORD), ("lport", wintypes.DWORD),
                        ("raddr", wintypes.DWORD), ("rport", wintypes.DWORD), ("pid", wintypes.DWORD)]
        n = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0]
        rows = ctypes.cast(ctypes.addressof(buf) + 4, ctypes.POINTER(ROW * n)).contents
        for r in rows:
            p = ((r.lport & 0xFF) << 8) | ((r.lport >> 8) & 0xFF)
            ip = ".".join(str((r.laddr >> s) & 0xFF) for s in (0, 8, 16, 24))
            if port is None or p == port:
                res.append((ip, p, int(r.pid)))
    except Exception:
        pass
    return res


# --------------------------------------------------------------------------
# Plug and Play (cfgmgr32) - replaces Get-PnpDevice for presence checks
# --------------------------------------------------------------------------
CM_GETIDLIST_FILTER_ENUMERATOR = 0x1
CM_GETIDLIST_FILTER_PRESENT = 0x100


def present_device_ids(enumerator=None, present_only=True):
    """Instance IDs of present devices (optionally for one enumerator, e.g. 'USB').
    present_only=False also returns disconnected ("ghost") device nodes."""
    if not IS_WIN:
        return []
    try:
        cm = ctypes.WinDLL("cfgmgr32")
        flags = (CM_GETIDLIST_FILTER_PRESENT if present_only else 0) |             (CM_GETIDLIST_FILTER_ENUMERATOR if enumerator else 0)
        ln = wintypes.ULONG(0)
        if cm.CM_Get_Device_ID_List_SizeW(ctypes.byref(ln), enumerator, flags) != 0 or not ln.value:
            return []
        buf = ctypes.create_unicode_buffer(ln.value + 2)
        if cm.CM_Get_Device_ID_ListW(enumerator, buf, ln.value + 2, flags) != 0:
            return []
        raw = ctypes.wstring_at(ctypes.addressof(buf), ln.value)
        return [s for s in raw.split("\0") if s]
    except Exception:
        return []


def device_status(instance_id):
    """(present, problem_code). problem_code 0 = working."""
    if not IS_WIN:
        return (False, 0)
    try:
        cm = ctypes.WinDLL("cfgmgr32")
        inst = wintypes.DWORD()
        if cm.CM_Locate_DevNodeW(ctypes.byref(inst), instance_id, 0) != 0:
            return (False, 0)
        st, prob = wintypes.ULONG(), wintypes.ULONG()
        if cm.CM_Get_DevNode_Status(ctypes.byref(st), ctypes.byref(prob), inst, 0) != 0:
            return (True, 0)
        DN_HAS_PROBLEM = 0x400
        return (True, int(prob.value) if st.value & DN_HAS_PROBLEM else 0)
    except Exception:
        return (False, 0)


def devices_matching(fragment, enumerator=None):
    frag = fragment.upper()
    return [i for i in present_device_ids(enumerator) if frag in i.upper()]


# --------------------------------------------------------------------------
# Shell helpers
# --------------------------------------------------------------------------
def run_hidden(cmd, timeout=60, cwd=None):
    """subprocess.run without a console window; never raises on exit code.
    Returns (returncode, stdout_text). returncode -1 = could not start."""
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=cwd,
                           creationflags=NO_WINDOW)
        out = (r.stdout or b"") + (r.stderr or b"")
        return r.returncode, decode_console(out)
    except subprocess.TimeoutExpired:
        return -2, "timeout after %ss" % timeout
    except Exception as e:
        return -1, "%s: %s" % (type(e).__name__, e)


def decode_console(data):
    for enc in ("utf-8", "mbcs" if IS_WIN else "latin-1"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", "replace")


def shell_execute(path, params="", verb="open", show=1, cwd=None):
    """ShellExecuteW; verb 'runas' triggers the UAC prompt. True on success."""
    if not IS_WIN:
        return False
    _shell32.ShellExecuteW.restype = ctypes.c_void_p
    r = _shell32.ShellExecuteW(None, verb, path, params, cwd, show)
    return (r or 0) > 32


def open_path(path):
    try:
        os.startfile(path)  # noqa: S606 - opens a folder/file chosen by the app
        return True
    except Exception:
        return False


def set_clipboard(text):
    if not IS_WIN:
        return False
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x2
    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _k32.GlobalAlloc.restype = wintypes.HGLOBAL
    _k32.GlobalLock.restype = ctypes.c_void_p
    _k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    data = (text or "").encode("utf-16-le") + b"\0\0"
    for _ in range(5):
        if _user32.OpenClipboard(None):
            break
        import time
        time.sleep(0.05)
    else:
        return False
    try:
        _user32.EmptyClipboard()
        h = _k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        p = _k32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        _k32.GlobalUnlock(h)
        return bool(_user32.SetClipboardData(CF_UNICODETEXT, h))
    finally:
        _user32.CloseClipboard()


# --------------------------------------------------------------------------
# Single instance + "show yourself" signal
# --------------------------------------------------------------------------
class SingleInstance(object):
    """Named mutex plus a named auto-reset event used by a second launch to
    ask the running instance to show its window."""

    def __init__(self, name):
        self.name = name
        self.mutex = None
        self.event = None
        self.primary = True
        if not IS_WIN:
            return
        _k32.CreateMutexW.restype = wintypes.HANDLE
        _k32.CreateEventW.restype = wintypes.HANDLE
        _k32.OpenEventW.restype = wintypes.HANDLE
        self.mutex = _k32.CreateMutexW(None, False, name)
        self.primary = ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS
        if self.primary:
            self.event = _k32.CreateEventW(None, False, False, name + "-show")

    def wait_primary(self, seconds):
        """After an elevation relaunch the old instance may still hold the
        mutex for a moment; wait for it to go away."""
        if not IS_WIN or self.primary or not self.mutex:
            return self.primary
        WAIT_OBJECT_0, WAIT_ABANDONED = 0, 0x80
        r = _k32.WaitForSingleObject(self.mutex, int(seconds * 1000))
        if r in (WAIT_OBJECT_0, WAIT_ABANDONED):
            self.primary = True
            self.event = _k32.CreateEventW(None, False, False, self.name + "-show")
        return self.primary

    def signal_primary(self):
        if not IS_WIN:
            return False
        h = _k32.OpenEventW(0x0002, False, self.name + "-show")  # EVENT_MODIFY_STATE
        if not h:
            return False
        try:
            return bool(_k32.SetEvent(h))
        finally:
            _k32.CloseHandle(h)

    def wait_show(self, timeout_ms=1000):
        if not IS_WIN or not self.event:
            return False
        return _k32.WaitForSingleObject(self.event, timeout_ms) == 0


def message_box(text, title, flags=0x40):
    if not IS_WIN:
        print("%s: %s" % (title, text), file=sys.stderr)
        return
    try:
        _user32.MessageBoxW(None, text, title, flags)
    except Exception:
        pass
