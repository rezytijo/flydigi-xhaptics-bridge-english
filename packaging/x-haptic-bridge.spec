# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for X-Haptic Bridge Toolkit.
#
# Builds three executables that share ONE onedir bundle (dist\X-Haptic-Bridge\):
#   X-Haptic-Bridge.exe  windowed dashboard / easy launcher (asInvoker; elevates on demand)
#   server.exe           virtual APEX 6 Pro USB/IP server (usbip_apex6.py)
#   k5_writer.exe        K5 HID writer subprocess (k5_writer.py)
#
# Build with:  .venv\Scripts\python -m PyInstaller packaging\x-haptic-bridge.spec --noconfirm
# (build.ps1 does this and then adds the runtime config files next to the exes.)
import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, os.pardir))
sys.path.insert(0, ROOT)
from toolkit import VERSION  # noqa: E402

ICON = os.path.join(ROOT, "assets", "icon.ico")

ui_datas = []
for name in os.listdir(os.path.join(ROOT, "ui")):
    src = os.path.join(ROOT, "ui", name)
    if os.path.isfile(src):
        ui_datas.append((src, "ui"))
asset_datas = [(os.path.join(ROOT, "assets", "icon.ico"), "assets"),
               (os.path.join(ROOT, "assets", "icon-1024.png"), "assets")]


def version_file(name, description):
    from PyInstaller.utils.win32 import versioninfo as vi
    parts = [int(p) for p in (VERSION.split(".") + ["0", "0", "0"])[:4]]
    return vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=tuple(parts), prodvers=tuple(parts)),
        kids=[vi.StringFileInfo([vi.StringTable("040904B0", [
            vi.StringStruct("CompanyName", "X-Haptic Bridge contributors"),
            vi.StringStruct("FileDescription", description),
            vi.StringStruct("FileVersion", VERSION),
            vi.StringStruct("InternalName", name),
            vi.StringStruct("OriginalFilename", name + ".exe"),
            vi.StringStruct("ProductName", "X-Haptic Bridge Toolkit"),
            vi.StringStruct("ProductVersion", VERSION)])]),
              vi.VarFileInfo([vi.VarStruct("Translation", [0x0409, 1200])])])


EXCLUDES = ["tkinter.test", "unittest", "pydoc_data", "test", "pytest"]

gui_a = Analysis(
    [os.path.join(ROOT, "app.py")],
    pathex=[ROOT],
    datas=ui_datas + asset_datas,
    hiddenimports=["pystray._win32", "webview.platforms.winforms", "clr", "motor_panel", "tray"],
    excludes=EXCLUDES,
    noarchive=False,
)
srv_a = Analysis(
    [os.path.join(ROOT, "usbip_apex6.py")],
    pathex=[ROOT],
    hiddenimports=["engine_xinput", "trig_force", "trig_rattle", "xinput_bridge", "frame_guard_core"],
    excludes=EXCLUDES + ["webview", "pystray", "PIL", "clr"],
)
k5_a = Analysis(
    [os.path.join(ROOT, "k5_writer.py")],
    pathex=[ROOT],
    hiddenimports=["hid"],
    excludes=EXCLUDES + ["webview", "pystray", "PIL", "clr", "tkinter"],
)

gui_pyz = PYZ(gui_a.pure)
srv_pyz = PYZ(srv_a.pure)
k5_pyz = PYZ(k5_a.pure)

gui_exe = EXE(gui_pyz, gui_a.scripts, [], exclude_binaries=True, name="X-Haptic-Bridge",
              console=False, icon=ICON, version=version_file("X-Haptic-Bridge", "X-Haptic Bridge Toolkit"),
              uac_admin=False, upx=False)
# server/writer are console-subsystem so their stdout can be redirected to srv_out.log;
# the dashboard always starts them with CREATE_NO_WINDOW.
srv_exe = EXE(srv_pyz, srv_a.scripts, [], exclude_binaries=True, name="server",
              console=True, icon=ICON, version=version_file("server", "X-Haptic Bridge virtual device server"),
              upx=False)
k5_exe = EXE(k5_pyz, k5_a.scripts, [], exclude_binaries=True, name="k5_writer",
             console=True, icon=ICON, version=version_file("k5_writer", "X-Haptic Bridge K5 writer"),
             upx=False)

coll = COLLECT(
    gui_exe, gui_a.binaries, gui_a.datas,
    srv_exe, srv_a.binaries, srv_a.datas,
    k5_exe, k5_a.binaries, k5_a.datas,
    name="X-Haptic-Bridge",
    upx=False,
)
