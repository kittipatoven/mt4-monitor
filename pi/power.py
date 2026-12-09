"""Power menu for the touch screen: screen off, restart or shut down the Pi.

Opened by holding a finger on the screen. The web API cannot reach any of this: only a
touch can. The service has no right to power the Pi off itself; it leaves a one-word
request that a small root helper (mt4-power.path -> power.sh) carries out.
"""
import os

# (action, English, Thai); the harmless choice is first, so it is the one selected at start
ITEMS = (("cancel", "Cancel", "ยกเลิก"),
         ("pin", "Keep this page", "ค้างหน้านี้"),
         ("screen_off", "Screen off", "ปิดหน้าจอ"),
         ("reboot", "Restart the Pi", "รีสตาร์ต Pi"),
         ("poweroff", "Shut down the Pi", "ปิดเครื่อง Pi"))
DONE_SECONDS = 60         # still running this long after a request: the helper did not act
MENU_SECONDS = 15         # closes by itself when nobody touches it
HOLD_SECONDS = 3.0
BOUNCE = 0.12             # a resistive panel can drop contact this long during one press
RUN_DIR = os.environ.get("RUNTIME_DIRECTORY", "").split(":")[0].strip()


class Gesture:
    """Turns press / release events into "tap" and "hold" (hold fires while still pressed)."""

    def __init__(self, emit):
        self.emit = emit
        self.down = self.up = None
        self.fired = False

    @property
    def active(self):
        return self.down is not None

    def press(self, t):
        self.poll(t)
        if self.down is None:
            self.down, self.fired = t, False
        self.up = None

    def release(self, t):
        if self.down is not None and self.up is None:
            self.poll(t)
            self.up = t

    def poll(self, t):
        if self.down is None:
            return
        if self.up is None:
            if not self.fired and t - self.down >= HOLD_SECONDS:
                self.fired = True
                self.emit("hold")
        elif t - self.up >= BOUNCE:
            if not self.fired:
                self.emit("tap")
            self.down = self.up = None


class Menu:
    """What a gesture means right now. Pure logic: no drawing, no system calls."""

    def __init__(self):
        self.mode = "pages"                # pages | menu | dark | done
        self.index, self.touched, self.urgent = 0, 0.0, False
        self.action = None

    def gesture(self, kind, now):
        """Returns "page" (show the next page), an action from ITEMS, or None."""
        if self.mode == "done":
            return None
        if self.mode == "dark":            # any touch only wakes the screen
            self.mode = "pages"
            return None
        if self.mode == "menu":
            self.touched = now
            if kind == "tap":
                self.index = (self.index + 1) % len(ITEMS)
                return None
            self.mode, self.action = "pages", ITEMS[self.index][0]
            if self.action == "screen_off":
                self.mode = "dark"
            elif self.action in ("reboot", "poweroff"):
                self.mode = "done"
            return self.action
        if kind == "hold":
            self.mode, self.index, self.touched = "menu", 0, now
            return None
        return "page"

    def tick(self, now, urgent):
        """Close a forgotten menu; a new urgent situation wakes a dark screen."""
        if self.mode == "menu" and now - self.touched >= MENU_SECONDS:
            self.mode = "pages"
        if self.mode == "done" and now - self.touched > DONE_SECONDS:
            self.mode = "pages"
        if self.mode == "dark" and urgent and not self.urgent:
            self.mode = "pages"
        self.urgent = urgent

    def failed(self):
        self.mode = "pages"


def request(action, run_dir=None):
    """Ask the root helper to restart or shut down. False when the helper is not installed."""
    run_dir = RUN_DIR if run_dir is None else run_dir
    if action not in ("reboot", "poweroff") or not run_dir:
        return False
    try:
        tmp = os.path.join(run_dir, "power.tmp")
        with open(tmp, "w", encoding="ascii") as f:
            f.write(action + "\n")
        os.replace(tmp, os.path.join(run_dir, "power"))
        return True
    except OSError:
        return False
