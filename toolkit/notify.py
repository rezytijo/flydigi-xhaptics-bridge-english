"""Desktop notifications with per-type opt-out and anti-spam cooldowns."""
import threading
import time

from . import settings

COOLDOWN_S = {
    "controller_connected": 20, "controller_disconnected": 20,
    "bridge_started": 10, "bridge_stopped": 10, "bridge_error": 60, "restart_required": 600,
}


class Notifier(object):
    def __init__(self, sink=None):
        self.sink = sink            # callable(title, message)
        self.last = {}
        self.lock = threading.Lock()

    def notify(self, kind, title, message, now=None):
        """Returns True when the notification was delivered."""
        now = time.time() if now is None else now
        prefs = settings.load().get("notifications", {})
        if not prefs.get(kind, True):
            return False
        with self.lock:
            key = (kind, message)
            cd = COOLDOWN_S.get(kind, 30)
            if now - self.last.get(key, -1e9) < cd or now - self.last.get(kind, -1e9) < min(cd, 5):
                return False
            self.last[key] = now
            self.last[kind] = now
        if self.sink:
            try:
                self.sink(title, message)
            except Exception:
                return False
        return True
