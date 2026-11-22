#!/usr/bin/env python3
"""HidHide 自动配置（发布用，2026-11-22）。

目标（§20.6 终极闭环）：物理手柄对游戏/引擎隐身，只留虚拟设备——
游戏 → 虚拟设备(输入=桥注入的真输入，震动=桥翻译) → k5。白名单自动识别，
无需手工填 App/EXE：

  自动白名单（扫三处）：
    1. 本项目 exe（server/k5_writer/app 的运行目录实例）
    2. 飞智空间站安装目录全部 *.exe（原生功能依赖物理设备）
    3. HidHideCLI 自身
  自动隐藏（枚举活的 37d7:2501 游戏接口，按 class/名称识别）：
    · XnaComposite「XBOX 360 手柄」（XInput 绑定点）
    · HID「游戏控制器」集合（DirectInput/WinRT 绑定点）
  不动：FFA0 厂商接口（k5_writer 写路径）、键盘/鼠标集合（空间站映射）。

安全：先白名单后隐藏；--revert 一键全解；桥失联时 cloak-off 即全局恢复。
用法：python -I tools/hidhide_setup.py [--revert|--status]
"""
import subprocess
import sys

CLI = r"C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe"
import os as _os

_SCRIPT_DIR = _os.path.dirname(_os.path.abspath(__file__))
# 发布布局：tools/ 与 exe 同级（exe 在 tools/ 的上一级）；开发目录：exe 在 ../八爪鱼k5/
_ROOT_CANDIDATES = [_os.path.join(_SCRIPT_DIR, ".."),
                    _os.path.join(_SCRIPT_DIR, "..", "八爪鱼k5"),
                    _SCRIPT_DIR]
OUR_EXES = []
for _root in _ROOT_CANDIDATES:
    for _n in ("server.exe", "k5_writer.exe", "app.exe"):
        _p = _os.path.normpath(_os.path.join(_root, _n))
        if _os.path.isfile(_p) and _p not in OUR_EXES:
            OUR_EXES.append(_p)
if not OUR_EXES:   # 兜底：开发机路径（发布包不存在此路径时自动为空）
    OUR_EXES = [
        r"C:\Users\xpppj\WorkBuddy AI\2026-10-31-22-22-23\八爪鱼k5\server.exe",
        r"C:\Users\xpppj\WorkBuddy AI\2026-10-31-22-22-23\八爪鱼k5\k5_writer.exe",
        r"C:\Users\xpppj\WorkBuddy AI\2026-10-31-22-22-23\八爪鱼k5\app.exe",
    ]

SS_DIR = None
for _drive in ("D:", "C:", "E:", "F:"):
    _cand = _os.path.join(_drive + "\\", "Flydigi Space Station")
    if _os.path.isdir(_cand):
        SS_DIR = _cand
        break
if SS_DIR is None:   # 开发机兜底
    SS_DIR = r"D:\Flydigi Space Station"


def run(*args):
    return subprocess.run([CLI] + list(args), capture_output=True, text=True)


def status():
    print("cloak:", run("--cloak-state").stdout.strip())
    print("隐藏:", run("--dev-list").stdout.strip() or "(空)")
    print("白名单尾部:", run("--app-list").stdout.strip()[-300:])


def find_gamepad_instances():
    """枚举活的 37d7:2501 游戏接口（XnaComposite 游戏手柄 + HID 游戏控制器）"""
    ps = ("Get-PnpDevice | Where-Object { $_.InstanceId -like '*VID_37D7&PID_2501*' "
          "-and $_.Status -eq 'OK' } | ForEach-Object { '{0}|{1}|{2}' -f "
          "$_.Class, $_.InstanceId, $_.FriendlyName }")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, text=True)
    out = []
    for line in r.stdout.splitlines():
        cls, iid, name = (line.split("|", 2) + ["", ""])[:3]
        if cls == "XnaComposite" or (cls == "HIDClass" and "游戏控制" in name):
            out.append((cls, iid.strip(), name.strip()))
    return out


def setup():
    print("== 白名单（自动识别）==")
    targets = list(OUR_EXES)
    try:
        import os
        for f in os.listdir(SS_DIR):
            if f.lower().endswith(".exe"):
                targets.append(os.path.join(SS_DIR, f))
    except OSError:
        print("  空间站目录不可达，跳过")
    targets.append(CLI)
    for t in targets:
        r = run("--app-reg", t)
        print("  [%s] %s" % ("OK" if r.returncode == 0 else "FAIL", t))

    print("== 隐藏物理游戏接口 ==")
    for cls, iid, name in find_gamepad_instances():
        r = run("--dev-hide", iid)
        print("  [%s] %s | %s" % ("OK" if r.returncode == 0 else "FAIL", name, iid))
    print("== 激活 ==")
    print(run("--cloak-on").stdout.strip())
    status()


def revert():
    print("== 一键回滚 ==")
    for cls, iid, name in find_gamepad_instances():
        run("--dev-unhide", iid)
        print("  dev-unhide", iid)
    print(run("--cloak-off").stdout.strip())
    status()


def main():
    if "--revert" in sys.argv:
        revert()
    elif "--status" in sys.argv:
        status()
    else:
        setup()


if __name__ == "__main__":
    main()
