"""Background job with steps, real progress, cancellation and a snapshot API.

Progress is computed only from real work: completed steps plus the byte
fraction of the current download. There are no timers that fake movement.
"""
import threading
import time
import traceback

from . import errors, logs

PENDING, RUNNING, DONE, SKIPPED, FAILED, CANCELLED = "pending", "running", "done", "skipped", "failed", "cancelled"


class Cancelled(Exception):
    pass


class Job(object):
    kind = "job"

    def __init__(self, steps):
        # steps: list of (id, label, weight)
        self.steps = [{"id": s[0], "label": s[1], "weight": float(s[2]), "status": PENDING, "detail": ""}
                      for s in steps]
        self.lock = threading.Lock()
        self.cancel_event = threading.Event()
        self.thread = None
        self.state = "idle"          # idle | running | done | failed | cancelled
        self.current = ""
        self.cur_index = -1
        self.sub = None              # {"name","received","total","pct"}
        self.sub_fraction = 0.0
        self.can_cancel = True
        self.cancel_reason = ""
        self.reboot_required = False
        self.error = None
        self.log = []
        self.result = {}
        self.started = None
        self.finished = None

    # ---- lifecycle -------------------------------------------------------
    def start(self):
        if self.thread and self.thread.is_alive():
            return False
        self.state = "running"
        self.started = time.time()
        self.thread = threading.Thread(target=self._main, name=self.kind, daemon=True)
        self.thread.start()
        return True

    def running(self):
        return self.state == "running"

    def cancel(self):
        if not self.can_cancel:
            return False, self.cancel_reason or "This step cannot be interrupted safely."
        self.cancel_event.set()
        self.say("Cancellation requested…")
        return True, "Cancelling after the current safe point."

    def check_cancel(self):
        if self.cancel_event.is_set():
            raise Cancelled()

    def _main(self):
        try:
            self.run()
            with self.lock:
                self.state = "done"
        except Cancelled:
            with self.lock:
                self.state = "cancelled"
                for s in self.steps:
                    if s["status"] in (PENDING, RUNNING):
                        s["status"] = CANCELLED if s["status"] == RUNNING else SKIPPED
            self.say("Cancelled by user.")
        except Exception as e:
            logs.logger().error("%s failed: %s", self.kind, traceback.format_exc())
            with self.lock:
                self.state = "failed"
                self.error = errors.friendly(e)
                for s in self.steps:
                    if s["status"] == RUNNING:
                        s["status"] = FAILED
                        s["detail"] = self.error["message"]
            self.say("Failed: %s" % e)
        finally:
            self.finished = time.time()
            self.can_cancel = False
            self.sub = None

    def run(self):  # pragma: no cover - overridden
        raise NotImplementedError

    # ---- step helpers ----------------------------------------------------
    def _find(self, sid):
        for i, s in enumerate(self.steps):
            if s["id"] == sid:
                return i, s
        raise KeyError(sid)

    def begin(self, sid, current=None):
        self.check_cancel()
        i, s = self._find(sid)
        with self.lock:
            s["status"] = RUNNING
            self.cur_index = i
            self.current = current or s["label"]
            self.sub = None
            self.sub_fraction = 0.0
        self.say(self.current)

    def finish(self, sid, status=DONE, detail=""):
        _, s = self._find(sid)
        with self.lock:
            s["status"] = status
            s["detail"] = detail
            self.sub = None
            self.sub_fraction = 0.0
        if detail:
            self.say("%s: %s" % (s["label"], detail))

    def activity(self, text):
        with self.lock:
            self.current = text
        self.say(text)

    def set_sub(self, name, received, total):
        pct = int(100 * received / total) if total else 0
        with self.lock:
            self.sub = {"name": name, "received": received, "total": total, "pct": min(100, pct)}
            self.sub_fraction = min(1.0, received / total) if total else 0.0

    def set_fraction(self, f):
        with self.lock:
            self.sub_fraction = max(0.0, min(1.0, f))

    def no_cancel(self, reason):
        with self.lock:
            self.can_cancel = False
            self.cancel_reason = reason

    def allow_cancel(self):
        with self.lock:
            self.can_cancel = True
            self.cancel_reason = ""

    def say(self, text):
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), text)
        with self.lock:
            self.log.append(line)
            del self.log[:-300]
        logs.logger().info("%s: %s", self.kind, text)

    # ---- snapshot --------------------------------------------------------
    def overall(self):
        total = sum(s["weight"] for s in self.steps) or 1.0
        done = sum(s["weight"] for s in self.steps if s["status"] in (DONE, SKIPPED))
        if 0 <= self.cur_index < len(self.steps) and self.steps[self.cur_index]["status"] == RUNNING:
            done += self.steps[self.cur_index]["weight"] * self.sub_fraction
        pct = int(100 * done / total)
        return 100 if self.state == "done" else min(99, pct)

    def snapshot(self):
        with self.lock:
            return {
                "kind": self.kind, "state": self.state, "overall": self.overall(),
                "current": self.current, "steps": [dict(s) for s in self.steps],
                "download": dict(self.sub) if self.sub else None,
                "can_cancel": self.can_cancel and self.state == "running",
                "cancel_reason": self.cancel_reason,
                "reboot_required": self.reboot_required, "error": self.error,
                "log": self.log[-80:], "result": self.result,
            }
