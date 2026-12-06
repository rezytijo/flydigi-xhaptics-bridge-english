"""PowerShell runtime detection and invocation.

Rules (from the product spec):
* DISM / PnP / ScheduledTasks / Authenticode cmdlets run in Windows
  PowerShell 5.1 (``powershell.exe``), which is where those modules are
  guaranteed to exist.
* PowerShell 7 (``pwsh.exe``) is used only as a fallback for compatible
  operations when 5.1 is missing.
* Scripts are passed with ``-EncodedCommand``. Execution policy applies to
  script *files* only, so nothing here touches or bypasses the machine or
  organization execution policy.
"""
import base64
import os
import shutil

from . import winapi


def desktop_path():
    p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                     "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return p if os.path.isfile(p) else ""


def core_path():
    p = shutil.which("pwsh")
    if p:
        return p
    c = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "PowerShell", "7", "pwsh.exe")
    return c if os.path.isfile(c) else ""


def runtimes():
    return {"desktop": desktop_path(), "core": core_path()}


PRELUDE = ("$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue';"
           "[Console]::OutputEncoding=[Text.Encoding]::UTF8;")


def run(script, timeout=60, require_desktop=False):
    """Run a PowerShell snippet hidden. Returns (returncode, output_text).
    returncode -3 means no suitable PowerShell runtime was found."""
    exe = desktop_path()
    if not exe and not require_desktop:
        exe = core_path()
    if not exe:
        return -3, "Windows PowerShell 5.1 was not found on this system."
    enc = base64.b64encode((PRELUDE + script).encode("utf-16-le")).decode("ascii")
    return winapi.run_hidden([exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                             timeout=timeout)


def run_json(script, timeout=60, require_desktop=False, default=None):
    """Run a snippet whose last output is JSON (ConvertTo-Json)."""
    import json
    rc, out = run(script, timeout=timeout, require_desktop=require_desktop)
    if rc != 0:
        return default
    text = out.strip()
    if not text:
        return default
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0] or [0])
    try:
        return json.loads(text[start:])
    except Exception:
        return default


def quote(s):
    """Single-quoted PowerShell literal."""
    return "'" + str(s).replace("'", "''") + "'"
