"""Session-only capture shortcut. No keyboard hook or keystroke logging."""
import ctypes
from ctypes import wintypes
import threading


class CaptureShortcut:
    def __init__(self):
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.thread = None
        self.active = False

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=1)

    def start(self, window):
        self.thread = threading.Thread(target=self._listen, args=(window,), daemon=True)
        self.thread.start()
        if not self.ready.wait(2) or not self.active:
            self.close()
            return False
        return True

    def _listen(self, window):
        user = ctypes.windll.user32
        # Ctrl + Alt + J, MOD_NOREPEAT. Register and release on this thread.
        message = wintypes.MSG()
        user.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
        self.active = bool(user.RegisterHotKey(None, 1, 0x4003, ord("J")))
        self.ready.set()
        if not self.active:
            return
        try:
            while not self.stop.wait(0.06):
                if user.PeekMessageW(ctypes.byref(message), None, 0x0312, 0x0312, 1):
                    window.run_js("window.dispatchEvent(new Event('jev-capture'))")
        finally:
            user.UnregisterHotKey(None, 1)
            self.active = False
