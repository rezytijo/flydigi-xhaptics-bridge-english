#!/usr/bin/env python3
"""Run every offline test: the original script-style suites (test_*.py, run in
isolated mode exactly like the bridge subprocesses) and the toolkit pytest suite
(tests/). Exit code 0 only when everything passed.

    python run_tests.py            # all
    python run_tests.py --toolkit  # pytest suite only
"""
import glob
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))


def run_legacy():
    failed = []
    for f in sorted(glob.glob(os.path.join(BASE, "test_*.py"))):
        name = os.path.basename(f)
        r = subprocess.run([sys.executable, "-I", "-X", "utf8", f], cwd=BASE, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=600)
        tail = (r.stdout.strip().splitlines() or [""])[-1]
        status = "ok " if r.returncode == 0 else "FAIL"
        print("[%s] %-28s %s" % (status, name, tail[:90]))
        if r.returncode != 0:
            failed.append(name)
            print(r.stdout[-2000:], r.stderr[-2000:])
    return failed


def run_pytest():
    r = subprocess.run([sys.executable, "-m", "pytest", os.path.join(BASE, "tests"), "-q", "-p", "no:cacheprovider"],
                       cwd=BASE)
    return [] if r.returncode == 0 else ["tests/"]


def main():
    try:  # suite output contains Chinese; never crash on a cp1252 console/pipe
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    failed = []
    if "--toolkit" not in sys.argv:
        print("== legacy bridge suites ==")
        failed += run_legacy()
    print("== toolkit suite (pytest) ==")
    failed += run_pytest()
    print("\nRESULT: %s" % ("all passed" if not failed else "failed: " + ", ".join(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
