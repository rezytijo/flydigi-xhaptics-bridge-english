# tray.py — system tray icon for X-Haptic Bridge Toolkit.
#
# Three distinct actions are kept separate on purpose:
#   * closing the window   -> hides it here (bridge keeps running)
#   * Stop Bridge          -> stops haptics, app stays in the tray
#   * Exit                 -> stops the bridge and quits completely
import os
import sys
import threading

from toolkit import APP_NAME, paths, xinput


def _icon_image():
    from PIL import Image
    for c in (os.path.join(getattr(sys, "_MEIPASS", ""), "assets", "icon.ico"),
              paths.in_app("assets", "icon.ico")):
        if c and os.path.isfile(c):
            try:
                return Image.open(c)
            except Exception:
                pass
    img = Image.new("RGBA", (64, 64), (11, 17, 32, 255))
    return img


class Tray(object):
    def __init__(self, service, on_open, on_exit, on_controllers):
        self.service = service
        self.on_open = on_open
        self.on_exit = on_exit
        self.on_controllers = on_controllers
        self.icon = None
        self._stop = threading.Event()

    def _controller_text(self):
        try:
            slot = int(self.service.snapshot(light=True).get("slot", -1))
        except Exception:
            slot = -1
        if slot not in (0, 1, 2, 3):
            return "Controller: not selected"
        return "Controller: slot %d %s" % (slot, "connected" if xinput.state_dict(slot)["connected"] else "disconnected")

    def start(self):
        import pystray
        from pystray import Menu, MenuItem as Item
        st = lambda: self.service.state  # noqa: E731
        menu = Menu(
            Item("Open Dashboard", lambda i, it: self.on_open(), default=True),
            Menu.SEPARATOR,
            Item("Start Bridge", lambda i, it: self.service.start(source="tray"),
                 enabled=lambda it: st() in ("stopped", "error")),
            Item("Stop Bridge", lambda i, it: self.service.stop(wait=False),
                 enabled=lambda it: st() in ("running", "starting")),
            Item("Restart Bridge", lambda i, it: self.service.restart(),
                 enabled=lambda it: st() == "running"),
            Menu.SEPARATOR,
            Item(lambda it: self._controller_text(), lambda i, it: self.on_controllers()),
            Menu.SEPARATOR,
            Item("Exit", lambda i, it: self.on_exit()),
        )
        self.icon = pystray.Icon("x-haptic-bridge", _icon_image(), APP_NAME, menu)
        threading.Thread(target=self.icon.run, name="tray", daemon=True).start()
        threading.Thread(target=self._title_loop, name="tray-title", daemon=True).start()

    def _title_loop(self):
        labels = {"running": "Bridge running", "starting": "Bridge starting…", "stopping": "Bridge stopping…",
                  "error": "Bridge error", "stopped": "Bridge stopped"}
        last = None
        while not self._stop.wait(2.0):
            s = self.service.state
            if s != last and self.icon is not None:
                last = s
                try:
                    self.icon.title = "%s — %s" % (APP_NAME, labels.get(s, s))
                    self.icon.update_menu()
                except Exception:
                    pass

    def notify(self, title, message):
        if self.icon is not None:
            self.icon.notify(message, title)

    def stop(self):
        self._stop.set()
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
