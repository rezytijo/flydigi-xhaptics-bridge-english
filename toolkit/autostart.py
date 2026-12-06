"""Auto startup via a per-user, elevated Scheduled Task (former Auto-Menu).

Safety rules carried over from the PowerShell toolkit:
* Startup can only be enabled after a manual validation was recorded.
* The task runs elevated, so its executable folder must not be writable by
  standard users (otherwise any process could plant code that runs as admin).
  Installed copies live in Program Files; portable copies are secured with
  icacls after explicit confirmation.
* Crash protection: three consecutive failed automatic starts disable the task.
"""
import json
import os
import time

from . import paths, pwsh, winapi

VERIFIED_FILE = ".manual-start-verified"
STATE_FILE = "autostart-state.json"
MAX_FAILURES = 3
DEFAULT_DELAY = 20


def verified_path():
    return paths.in_app(VERIFIED_FILE)


def is_verified():
    return os.path.isfile(verified_path())


def mark_verified():
    with open(verified_path(), "w", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%dT%H:%M:%S"))


def clear_verified():
    try:
        os.remove(verified_path())
    except OSError:
        pass


def _state_path():
    return os.path.join(paths.data_dir(), STATE_FILE)


def load_state():
    try:
        with open(_state_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"last_result": "", "last_time": "", "failures": 0, "disabled_by_protection": False}


def save_state(st):
    try:
        with open(_state_path(), "w", encoding="utf-8") as f:
            json.dump(st, f, indent=1)
    except OSError:
        pass


def record_result(ok, message=""):
    """Called by an automatic start. Returns True if crash protection fired."""
    st = load_state()
    st["last_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
    st["last_result"] = "success" if ok else ("failed: " + message)[:300]
    st["failures"] = 0 if ok else int(st.get("failures", 0)) + 1
    fired = False
    if st["failures"] >= MAX_FAILURES:
        disable()
        st["disabled_by_protection"] = True
        fired = True
    save_state(st)
    return fired


def query():
    """Task status dict. Works unelevated for tasks of the current user."""
    script = (
        "$t=Get-ScheduledTask -TaskName %s -TaskPath '\\' -EA SilentlyContinue;"
        "$l=Get-ScheduledTask -TaskName %s -TaskPath '\\' -EA SilentlyContinue;"
        "$o=[ordered]@{exists=[bool]$t;state='';delay='';last_run='';last_result=$null;execute='';legacy=[bool]$l};"
        "if($t){$i=$t|Get-ScheduledTaskInfo;$o.state=[string]$t.State;"
        "$o.delay=[string]$t.Triggers[0].Delay;$o.execute=[string]$t.Actions[0].Execute;"
        "if($i.LastRunTime -and $i.LastRunTime.Year -gt 2000){$o.last_run=$i.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss')};"
        "$o.last_result=$i.LastTaskResult};$o|ConvertTo-Json -Compress"
    ) % (pwsh.quote(paths.TASK_NAME), pwsh.quote(paths.LEGACY_TASK))
    d = pwsh.run_json(script, timeout=30, default=None) or {}
    st = load_state()
    delay = _parse_delay(d.get("delay", ""))
    return {
        "enabled": bool(d.get("exists")) and d.get("state") not in ("Disabled",),
        "exists": bool(d.get("exists")),
        "task_state": d.get("state") or "Not registered",
        "delay_s": delay if delay is not None else DEFAULT_DELAY,
        "task_last_run": d.get("last_run") or "",
        "task_last_result": d.get("last_result"),
        "points_here": _same(d.get("execute"), paths.gui_command()[0]),
        "legacy_task": bool(d.get("legacy")),
        "verified": is_verified(),
        "last_result": st.get("last_result", ""),
        "last_time": st.get("last_time", ""),
        "failures": st.get("failures", 0),
        "protection_fired": bool(st.get("disabled_by_protection")),
        "crash_protection": "Active (disables after %d failed starts)" % MAX_FAILURES,
        "query_ok": bool(d),
    }


def _same(a, b):
    return bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _parse_delay(s):
    import re
    m = re.match(r"PT(?:(\d+)M)?(?:(\d+)S)?$", s or "")
    if not m:
        return None
    return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)


def folder_user_writable(folder):
    """True if non-admin principals have write/modify rights on the folder."""
    script = (
        "$a=(Get-Acl -LiteralPath %s).Access|Where-Object{"
        "$_.AccessControlType -eq 'Allow' -and "
        "($_.IdentityReference.Value -match 'Authenticated Users|\\\\Users$|Everyone|INTERACTIVE' -or "
        "$_.IdentityReference.Value -eq [Security.Principal.WindowsIdentity]::GetCurrent().Name) -and "
        "($_.FileSystemRights.ToString() -match 'Write|Modify|FullControl|CreateFiles')};"
        "[bool]$a|ConvertTo-Json"
    ) % pwsh.quote(folder)
    v = pwsh.run_json(script, timeout=30, require_desktop=True, default=None)
    return True if v is None else bool(v)


def secure_folder(folder):
    """Same ACL the PowerShell toolkit applied: SYSTEM + Administrators full,
    Authenticated Users read/execute, inheritance removed."""
    rc, out = winapi.run_hidden(["icacls.exe", folder, "/inheritance:r", "/grant:r",
                                 "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F",
                                 "*S-1-5-11:(OI)(CI)RX", "/T", "/C", "/Q"], timeout=120)
    if rc != 0:
        raise RuntimeError("Could not secure the application folder: %s" % out.strip()[:300])


def enable(delay_s=DEFAULT_DELAY):
    if not is_verified():
        raise RuntimeError("Start the bridge manually and confirm that vibration works before enabling automatic startup.")
    if not winapi.is_admin():
        raise PermissionError("Administrator rights are required to register an elevated startup task.")
    delay_s = max(0, min(600, int(delay_s)))
    cmd = paths.gui_command("--autostart", "--tray")
    exe, args = cmd[0], " ".join('"%s"' % a if " " in a else a for a in cmd[1:])
    script = (
        "$u=[Security.Principal.WindowsIdentity]::GetCurrent().Name;"
        "$a=New-ScheduledTaskAction -Execute %s -Argument %s -WorkingDirectory %s;"
        "$tr=New-ScheduledTaskTrigger -AtLogOn -User $u;$tr.Delay='PT%dS';"
        "$p=New-ScheduledTaskPrincipal -UserId $u -LogonType Interactive -RunLevel Highest;"
        "$s=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero);"
        "Register-ScheduledTask -TaskName %s -TaskPath '\\' -Action $a -Trigger $tr -Principal $p -Settings $s -Force|Out-Null;'ok'"
    ) % (pwsh.quote(exe), pwsh.quote(args), pwsh.quote(paths.app_dir()), delay_s, pwsh.quote(paths.TASK_NAME))
    rc, out = pwsh.run(script, timeout=60, require_desktop=True)
    if rc != 0 or "ok" not in out:
        raise RuntimeError("Scheduled task registration failed: %s" % out.strip()[:400])
    st = load_state()
    st.update(failures=0, disabled_by_protection=False)
    save_state(st)


def disable():
    script = ("foreach($n in @(%s,%s)){if(Get-ScheduledTask -TaskName $n -TaskPath '\\' -EA SilentlyContinue)"
              "{Unregister-ScheduledTask -TaskName $n -TaskPath '\\' -Confirm:$false}};'ok'") % (
        pwsh.quote(paths.TASK_NAME), pwsh.quote(paths.LEGACY_TASK))
    rc, out = pwsh.run(script, timeout=60, require_desktop=True)
    if rc != 0:
        raise RuntimeError("Could not remove the startup task: %s" % out.strip()[:400])
