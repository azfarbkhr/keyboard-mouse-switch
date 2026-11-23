"""Windows receiver input using the original pynput and SendInput paths."""
import ctypes
import time
from ctypes import wintypes

from pynput import keyboard, mouse
from pynput._util.win32 import KEYBDINPUT
from pynput.mouse._win32 import INPUT, INPUT_union, MOUSEINPUT, SendInput

from common import NUM_LOCK, SHIFT_KEYS

USER32 = ctypes.windll.user32
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE = ctypes.c_void_p(-3)
MONITOR_CALLBACK = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
)
MOVE_ABSOLUTE_ON_VIRTUAL_DESKTOP = MOUSEINPUT.MOVE | 0x8000 | 0x4000
POINTER_IDLE_SECONDS = 0.030

# DPI awareness contexts and monitor handles are pointer-sized on Windows.
USER32.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
USER32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p


class Pointer:
    """Apply the controller's pixel deltas using absolute Windows mouse input."""

    def __init__(self):
        self.last_move = None

    def sync(self):
        point = wintypes.POINT()
        clip = wintypes.RECT()
        monitors = []

        @MONITOR_CALLBACK
        def collect_monitor(_monitor, _dc, bounds, _data):
            rect = bounds.contents
            monitors.append((rect.left, rect.top, rect.right, rect.bottom))
            return True

        if (
            not USER32.GetPhysicalCursorPos(ctypes.byref(point))
            or not USER32.GetClipCursor(ctypes.byref(clip))
            or not USER32.EnumDisplayMonitors(None, None, collect_monitor, 0)
            or not monitors
        ):
            raise OSError("Could not read receiver cursor or display bounds")

        self.x, self.y = point.x, point.y
        self.left = min(left for left, _, _, _ in monitors)
        self.top = min(top for _, top, _, _ in monitors)
        self.width = max(right for _, _, right, _ in monitors) - self.left
        self.height = max(bottom for _, _, _, bottom in monitors) - self.top
        self.bounds = []
        for left, top, right, bottom in monitors:
            left, top = max(left, clip.left), max(top, clip.top)
            right, bottom = min(right, clip.right), min(bottom, clip.bottom)
            if left < right and top < bottom:
                self.bounds.append((left, top, right, bottom))
        if not self.bounds:
            raise OSError("Receiver cursor is confined outside its display bounds")

    def move(self, dx, dy):
        now = time.monotonic()
        if self.last_move is None or now - self.last_move >= POINTER_IDLE_SECONDS:
            self.sync()

        # SendInput queues events. Keep the last target through a burst so the
        # next delta still applies if Windows has yet to move the cursor there.
        x, y = self.x + dx, self.y + dy
        targets = (
            (min(max(x, left), right - 1), min(max(y, top), bottom - 1))
            for left, top, right, bottom in self.bounds
        )
        self.x, self.y = min(targets, key=lambda target: (target[0] - x)**2 + (target[1] - y)**2)

        # Choose the center of each pixel's bin in the normalized 16-bit range.
        event = INPUT(type=INPUT.MOUSE, value=INPUT_union(mi=MOUSEINPUT(
            dx=(2 * (self.x - self.left) + 1) * 32768 // self.width,
            dy=(2 * (self.y - self.top) + 1) * 32768 // self.height,
            dwFlags=MOVE_ABSOLUTE_ON_VIRTUAL_DESKTOP,
        )))
        if SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT)) != 1:
            raise OSError("Windows rejected mouse movement")
        self.last_move = now


def replay_key(vk, scan, extended):
    if vk == NUM_LOCK:
        return keyboard.Key.num_lock.value
    physical_shift = vk in SHIFT_KEYS and scan in (0x2A, 0x36)
    physical_keypad = not extended and 0x47 <= scan <= 0x53
    if physical_shift or physical_keypad:
        # Preserve Shift's side and let the receiver interpret the physical keypad.
        return keyboard.KeyCode.from_vk(vk, _scan=scan, _flags=KEYBDINPUT.SCANCODE)
    return keyboard.KeyCode.from_vk(
        vk, _scan=scan if scan <= 0xFF else 0,
        _flags=KEYBDINPUT.EXTENDEDKEY if extended else 0,
    )


class WindowsReplay:
    def __enter__(self):
        self.keyboard = keyboard.Controller()
        self.mouse = mouse.Controller()
        self.pointer = Pointer()
        self.previous_dpi_context = USER32.SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE)
        if not self.previous_dpi_context:
            raise OSError("Could not enable physical screen coordinates on the receiver")
        return self

    def __exit__(self, *_exc):
        USER32.SetThreadDpiAwarenessContext(self.previous_dpi_context)

    key_code = staticmethod(replay_key)

    def key(self, code, down):
        action = self.keyboard.press if down else self.keyboard.release
        action(code)

    def button(self, name, down):
        action = self.mouse.press if down else self.mouse.release
        action(mouse.Button[name])

    def move(self, dx, dy):
        self.pointer.move(dx, dy)

    def scroll(self, dx, dy):
        self.mouse.scroll(dx, dy)

    def reset_pointer(self):
        self.pointer.last_move = None
