#!/usr/bin/env python3
"""Build X-Haptic Bridge Toolkit release artefacts.

    .venv\\Scripts\\python build.py              # tests + exe bundle + portable zip + installer
    .venv\\Scripts\\python build.py --skip-tests
    .venv\\Scripts\\python build.py --no-installer

Outputs (dist\\):
    X-Haptic-Bridge\\                       onedir bundle (X-Haptic-Bridge.exe, server.exe, k5_writer.exe)
    X-Haptic-Bridge-Portable-<ver>.zip      portable release
    X-Haptic-Bridge-Setup-<ver>.exe         Inno Setup installer (if ISCC.exe is found)
    SHA256SUMS.txt

Written in Python on purpose: no PowerShell script, so no execution-policy change is ever needed.
Third-party binaries (USB/IP client, Flydigi engine) are never copied into the artefacts.
"""
import argparse
import glob
import hashlib
import os
import shutil
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from toolkit import VERSION  # noqa: E402

DIST = os.path.join(ROOT, "dist")
BUNDLE = os.path.join(DIST, "X-Haptic-Bridge")
RUNTIME_FILES = ["motor_config.json", "motor_config.defaults.json", "app.ini.example", "LICENSE",
                 "README.md", "CHANGELOG.md"]
FORBIDDEN = ("usbip.exe", "xhaptics engine.exe", "usbip2_ude", ".sys", ".inf", ".cat")


def step(msg):
    print("\n==> " + msg, flush=True)


def find_iscc():
    cands = [shutil.which("ISCC.exe") or ""]
    for base in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles(x86)", ""),
                 os.environ.get("ProgramFiles", "")):
        if base:
            cands += glob.glob(os.path.join(base, "Programs", "Inno Setup *", "ISCC.exe"))
            cands += glob.glob(os.path.join(base, "Inno Setup *", "ISCC.exe"))
    return next((c for c in cands if c and os.path.isfile(c)), None)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd):
    print("   $ " + " ".join('"%s"' % c if " " in c else c for c in cmd), flush=True)
    subprocess.check_call(cmd, cwd=ROOT)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-tests", action="store_true")
    ap.add_argument("--no-installer", action="store_true")
    a = ap.parse_args()

    if not a.skip_tests:
        step("Running tests")
        run([sys.executable, "run_tests.py"])

    step("PyInstaller bundle")
    run([sys.executable, "-m", "PyInstaller", os.path.join("packaging", "x-haptic-bridge.spec"),
         "--noconfirm", "--clean", "--distpath", DIST, "--workpath", os.path.join(ROOT, "build")])
    for f in RUNTIME_FILES:
        src = os.path.join(ROOT, f)
        if os.path.isfile(src):
            shutil.copy2(src, BUNDLE)
    for exe in ("X-Haptic-Bridge.exe", "server.exe", "k5_writer.exe"):
        if not os.path.isfile(os.path.join(BUNDLE, exe)):
            sys.exit("missing %s in bundle" % exe)

    step("Checking that no third-party binaries were bundled")
    for dirpath, _, files in os.walk(BUNDLE):
        for name in files:
            low = name.lower()
            if low in FORBIDDEN[:2] or any(low.endswith(x) for x in FORBIDDEN[3:]) or FORBIDDEN[2] in low:
                sys.exit("refusing to ship third-party file: " + os.path.join(dirpath, name))

    step("Portable zip")
    zpath = os.path.join(DIST, "X-Haptic-Bridge-Portable-%s.zip" % VERSION)
    if os.path.exists(zpath):
        os.remove(zpath)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for dirpath, _, files in os.walk(BUNDLE):
            for name in files:
                full = os.path.join(dirpath, name)
                z.write(full, os.path.join("X-Haptic-Bridge", os.path.relpath(full, BUNDLE)))
    outputs = [zpath]

    if not a.no_installer:
        step("Inno Setup installer")
        iscc = find_iscc()
        if not iscc:
            print("   ISCC.exe not found - skipping installer (winget install JRSoftware.InnoSetup)")
        else:
            run([iscc, "/Q", "/DAppVersion=" + VERSION, os.path.join("packaging", "x-haptic-bridge.iss")])
            outputs.append(os.path.join(DIST, "X-Haptic-Bridge-Setup-%s.exe" % VERSION))

    step("Checksums")
    with open(os.path.join(DIST, "SHA256SUMS.txt"), "w", encoding="ascii") as f:
        for p in outputs:
            line = "%s  %s" % (sha256(p), os.path.basename(p))
            f.write(line + "\n")
            print("   " + line)
    print("\nDone. Artefacts in %s" % DIST)


if __name__ == "__main__":
    main()
