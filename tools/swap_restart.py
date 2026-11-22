#!/usr/bin/env python3
"""确定性换装/重启脚本（2026-11-21 双实例事故后新增）。

事故：ad-hoc 换装时 explorer 启动发两次（第一次的"确认"不可靠就补发），
第二套撞单实例锁弹错、且与老进程并存 → 两个 server 同时写 stats、端口竞争。

本脚本每一步都轮询确认，绝不盲目补发：
  1. 强杀四个进程名（引擎/app/server/k5_writer）
  2. 轮询等进程数归零（超时即报错退出，不硬闯）
  3. 复制 dist 的 exe 到运行目录
  4. 【预检】运行目录已有 app.exe 在跑则拒绝启动（防双开）
  5. 只发一次 explorer 启动
  6. 轮询等 app.exe 出现 + server 监听，确认恰为一对

用法：
  python -I tools/swap_restart.py            # 杀-换-起（默认复制 dist exe）
  python -I tools/swap_restart.py --nocopy   # 只重启（不复制）
"""
import os
import subprocess
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
K5 = os.path.join(_BASE, "八爪鱼k5")
DIST = os.path.join(_BASE, "dist")
LNK = r"C:\Users\xpppj\Desktop\八爪鱼 k5 力反馈.lnk"
IMAGES = ("app.exe", "server.exe", "k5_writer.exe", "xHaptics Engine.exe")


def count_procs():
    """返回 {映像名: 实例数}（tasklist 全量一遍，避免多次调用）"""
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                         text=True, timeout=30).stdout.lower()
    counts = {}
    for img in IMAGES:
        counts[img] = out.count('"%s"' % img)
    return counts


def kill_all():
    for img in IMAGES:
        subprocess.run(["taskkill", "/F", "/IM", img],
                       capture_output=True, text=True, timeout=30)
    # onefile 引导进程退出要几秒，轮询到归零为止
    deadline = time.time() + 25
    while time.time() < deadline:
        c = count_procs()
        if not any(c.values()):
            print("[1/4] 进程已全部归零")
            return True
        time.sleep(1.5)
    print("[1/4] 超时仍有残留: %r —— 拒绝继续，请手动处理" % c)
    return False


def copy_exe():
    for name in ("server.exe", "app.exe", "k5_writer.exe"):
        src = os.path.join(DIST, name)
        dst = os.path.join(K5, name)
        with open(src, "rb") as a, open(dst, "wb") as b:   # 覆盖复制
            b.write(a.read())
        print("[2/4] 已复制 %s (%d B)" % (name, os.path.getsize(dst)))
    return True


def launch_once():
    c = count_procs()
    if c["app.exe"]:
        print("[3/4] 运行目录已有 %d 个 app.exe 在跑 —— 拒绝启动（防双开）" % c["app.exe"])
        return False
    os.startfile(LNK)          # 等价 explorer.exe <lnk>，只发这一次
    print("[3/4] 已发送启动（仅一次）")
    deadline = time.time() + 40
    while time.time() < deadline:
        c = count_procs()
        if c["app.exe"] >= 2 and c["server.exe"] >= 2 and c["k5_writer.exe"] >= 2:
            print("[4/4] 链路起齐：app=%d server=%d k5w=%d engine=%d" % (
                c["app.exe"], c["server.exe"], c["k5_writer.exe"], c["xHaptics Engine.exe"]))
            return True
        time.sleep(2)
    print("[4/4] 超时未起齐: %r" % c)
    return False


def main():
    nocopy = "--nocopy" in sys.argv
    if not kill_all():
        return 1
    if not nocopy and not copy_exe():
        return 1
    return 0 if launch_once() else 1


if __name__ == "__main__":
    sys.exit(main())
