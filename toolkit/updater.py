"""Updates from this fork's GitHub releases.

* Checks https://api.github.com/repos/<REPO>/releases for the newest published
  (non-draft, non-prerelease) release whose tag starts with ``toolkit-v``.
* Installed copy: downloads ``X-Haptic-Bridge-Setup-<ver>.exe``, verifies it
  against the release's ``SHA256SUMS.txt`` (size + SHA-256), runs it silently
  and the app exits so Setup can replace the files. Setup relaunches the app.
* Portable copy: the release page is opened instead (the user extracts the zip).

Only the release metadata and assets of this repository are requested; no
user data is sent (generic User-Agent, no query string).
"""
import json
import os
import re
import threading
import time
import urllib.request

from . import VERSION, installer, paths, winapi

REPO = "rezytijo/flydigi-xhaptics-bridge-english"
API = "https://api.github.com/repos/%s/releases?per_page=20" % REPO
RELEASES_PAGE = "https://github.com/%s/releases" % REPO
TAG_PREFIX = "toolkit-v"
ALLOWED_HOSTS = ("https://github.com/", "https://objects.githubusercontent.com/",
                 "https://release-assets.githubusercontent.com/")
UA = {"User-Agent": "X-Haptic-Bridge-Updater", "Accept": "application/vnd.github+json"}
CHECK_EVERY_S = 12 * 3600


def parse_version(s):
    """'toolkit-v2.0.10' / 'v2.0.1' / '2.0.1' -> (2, 0, 10); None if unparsable."""
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", str(s or ""))
    if not m:
        return None
    return tuple(int(x or 0) for x in m.groups())


def is_newer(remote, local=VERSION):
    r, l = parse_version(remote), parse_version(local)
    return bool(r and l and r > l)


def pick_release(releases):
    """Newest published toolkit release (highest version), or None."""
    best = None
    for rel in releases or []:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or "")
        if not tag.startswith(TAG_PREFIX):
            continue
        v = parse_version(tag)
        if v and (best is None or v > best[0]):
            best = (v, rel)
    return best[1] if best else None


def parse_sums(text):
    out = {}
    for line in (text or "").splitlines():
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if m:
            out[m.group(2)] = m.group(1).lower()
    return out


def _asset(rel, pattern):
    for a in rel.get("assets") or []:
        if re.match(pattern, a.get("name") or "", re.I):
            return a
    return None


def _get(url, timeout=15):
    if not url.startswith(("https://api.github.com/",) + ALLOWED_HOSTS):
        raise IOError("Blocked update URL: %s" % url)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def check(fetch=_get):
    """Returns a dict describing the newest release (never raises)."""
    out = {"current": VERSION, "latest": None, "available": False, "url": RELEASES_PAGE,
           "notes": "", "setup": None, "checked_at": time.strftime("%H:%M:%S"), "error": None,
           "installed": paths.is_installed_copy()}
    try:
        rel = pick_release(json.loads(fetch(API).decode("utf-8")))
        if not rel:
            out["error"] = "No toolkit release found"
            return out
        latest = ".".join(str(x) for x in parse_version(rel["tag_name"]))
        out.update(latest=latest, available=is_newer(latest), newer_local=is_newer(VERSION, latest),
                   url=rel.get("html_url") or RELEASES_PAGE,
                   notes=(rel.get("body") or "")[:4000], published=rel.get("published_at"))
        setup = _asset(rel, r"^X-Haptic-Bridge-Setup-[\d.]+\.exe$")
        sums = _asset(rel, r"^SHA256SUMS\.txt$")
        if setup and sums:
            out["setup"] = {"name": setup["name"], "size": int(setup.get("size") or 0),
                            "url": setup.get("browser_download_url"),
                            "sums_url": sums.get("browser_download_url")}
    except Exception as e:
        out["error"] = str(e) or e.__class__.__name__
    return out


def updates_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "X-Haptic-Bridge", "updates")
    os.makedirs(d, exist_ok=True)
    return d


class Updater(object):
    """Background check + download state, polled by the dashboard."""

    def __init__(self, fetch=_get):
        self._fetch = fetch
        self.lock = threading.Lock()
        self.info = None              # last check() result
        self.state = "idle"           # idle | checking | downloading | ready | installing | failed
        self.progress = 0
        self.error = None
        self.file = None
        self._last_check = 0.0
        self._notified = None

    def snapshot(self):
        with self.lock:
            return {"state": self.state, "progress": self.progress, "error": self.error,
                    "info": self.info, "file": bool(self.file)}

    def check_async(self, force=False, on_new=None):
        with self.lock:
            if self.state in ("checking", "downloading", "installing"):
                return False
            if not force and time.time() - self._last_check < CHECK_EVERY_S:
                return False
            self.state, self.error = "checking", None
            self._last_check = time.time()

        def run():
            info = check(self._fetch)
            with self.lock:
                self.info = info
                self.state = "idle"
                self.error = info.get("error")
            if info.get("available") and on_new and self._notified != info.get("latest"):
                self._notified = info.get("latest")
                try:
                    on_new(info)
                except Exception:
                    pass
        threading.Thread(target=run, name="update-check", daemon=True).start()
        return True

    def download_async(self):
        with self.lock:
            info = self.info or {}
            if self.state in ("downloading", "installing"):
                return False, "An update is already in progress."
            if not info.get("available"):
                return False, "You already have the latest version."
            if not info.get("installed"):
                return False, "Portable copy: download the new zip from the releases page."
            if not info.get("setup"):
                return False, "The release has no installer with checksums; open the releases page instead."
            self.state, self.progress, self.error = "downloading", 0, None

        def run():
            try:
                s = info["setup"]
                sums = parse_sums(self._fetch(s["sums_url"]).decode("ascii", "replace"))
                sha = sums.get(s["name"])
                if not sha:
                    raise IOError("%s is not listed in SHA256SUMS.txt" % s["name"])
                if not s["url"].startswith(ALLOWED_HOSTS):
                    raise IOError("Blocked update URL")
                spec = {"file": s["name"], "url": s["url"], "size": s["size"], "sha256": sha}

                def prog(rcv, tot):
                    with self.lock:
                        self.progress = int(rcv * 100 / tot) if tot else 0

                path, _ = installer.download(spec, updates_dir(), prog, lambda: None, timeout=60)
                with self.lock:
                    self.file, self.state, self.progress = path, "ready", 100
            except Exception as e:
                with self.lock:
                    self.state, self.error = "failed", str(e) or e.__class__.__name__
        threading.Thread(target=run, name="update-download", daemon=True).start()
        return True, "Downloading update…"

    def launch_installer(self, restart_bridge=False, starter=None):
        """Start the verified Setup silently. The caller must exit the app right
        after, so Setup (which waits for it) can replace the files."""
        with self.lock:
            if self.state != "ready" or not self.file or not os.path.isfile(self.file):
                return False, "Download the update first."
            self.state = "installing"
            path = self.file
        args = '/SILENT /SUPPRESSMSGBOXES /NORESTART /XHUPDATE' + (' /XHSTART' if restart_bridge else '')
        try:
            (starter or _shell_open)(path, args)
            return True, "Installing update…"
        except Exception as e:
            with self.lock:
                self.state, self.error = "failed", str(e)
            return False, "Could not start the installer: %s" % e


def _shell_open(path, args):
    # ShellExecute so Setup's requireAdministrator manifest raises the UAC prompt.
    if not winapi.shell_execute(path, args, cwd=os.path.dirname(path)):
        raise OSError("the installer did not start (UAC declined?)")
