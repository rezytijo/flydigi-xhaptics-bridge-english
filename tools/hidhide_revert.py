#!/usr/bin/env python3
"""一键解除 HidHide 隐藏（回滚开关）。

适用：游戏看不到手柄/震动消失/任何异常——先跑这个，秒级恢复到隐藏前状态。
再做：--dev-unhide 两个游戏接口 + cloak-off（双保险）。
需要管理员权限（与配置时一致）。"""
import subprocess
import sys

CLI = r"C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe"
HIDDEN = [
    r"USB\VID_37D7&PID_2501&MI_00\6&30DF0C63&0&0000",   # 物理 XInput 手柄接口
    r"HID\VID_37D7&PID_2501&IG_00\8&2173FFBC&0&0000",   # 物理 HID 游戏控制器集合
]


def main():
    ok = True
    for dev in HIDDEN:
        r = subprocess.run([CLI, "--dev-unhide", dev], capture_output=True, text=True)
        print("[%s] dev-unhide %s" % ("OK" if r.returncode == 0 else "FAIL", dev))
        ok = ok and r.returncode == 0
    r = subprocess.run([CLI, "--cloak-off"], capture_output=True, text=True)
    print("[%s] cloak-off（全局开关）" % ("OK" if r.returncode == 0 else "FAIL"))
    r = subprocess.run([CLI, "--dev-list"], capture_output=True, text=True)
    print("剩余隐藏列表:", r.stdout.strip() or "(空)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
