"""System-wide Linux input through evdev and uinput, on Wayland and X11."""
import threading
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ

from evdev import InputDevice, UInput, ecodes as e
from evdev.uinput import UInputError

from keymap import LINUX_TO_WINDOWS, linux_key

DEVICE_NAME = "Keyboard Mouse Switch"
BUTTONS = {
    "left": e.BTN_LEFT, "right": e.BTN_RIGHT, "middle": e.BTN_MIDDLE,
    "x1": e.BTN_SIDE, "x2": e.BTN_EXTRA,
}
CAPTURE_BUTTONS = {code: name for name, code in BUTTONS.items()}
CAPTURE_BUTTONS.update({e.BTN_BACK: "x1", e.BTN_FORWARD: "x2"})
WHEELS = {
    e.REL_HWHEEL: ("x", 120), e.REL_WHEEL: ("y", 120),
    e.REL_HWHEEL_HI_RES: ("x", 1), e.REL_WHEEL_HI_RES: ("y", 1),
}
CTRL = {e.KEY_LEFTCTRL, e.KEY_RIGHTCTRL}
ALT = {e.KEY_LEFTALT, e.KEY_RIGHTALT}


class LinuxCapture:
    """Grab available keyboards and relative mice only while forwarding input."""

    def __init__(self, on_input, on_error):
        self.on_input = on_input
        self.on_error = on_error
        self.stopped = threading.Event()
        self.devices = []
        self.grabbed = []
        self.selector = DefaultSelector()
        self.has_mouse = False

    def start(self):
        keyboard_found = False
        try:
            for path in sorted(Path("/dev/input").glob("event*")):
                try:
                    device = InputDevice(str(path))
                except (PermissionError, FileNotFoundError):
                    continue
                self.devices.append(device)
                caps = device.capabilities(absinfo=False)
                keys = set(caps.get(e.EV_KEY, ()))
                axes = set(caps.get(e.EV_REL, ()))
                keyboard = e.KEY_SPACE in keys and bool(keys & CTRL) and bool(keys & ALT)
                mouse = {e.REL_X, e.REL_Y}.issubset(axes)
                if device.name.startswith(DEVICE_NAME) or not (keyboard or mouse):
                    self.devices.pop().close()
                    continue
                device.grab()
                self.grabbed.append(device)
                if device.active_keys():
                    raise OSError(f"Release all keys and buttons on {device.name} before switching.")
                self.selector.register(device, EVENT_READ, axes)
                self.has_mouse |= mouse
                keyboard_found |= keyboard
            if not keyboard_found:
                raise OSError("No accessible keyboard found. Grant access to its /dev/input/event device "
                              "as described in the README.")
            threading.Thread(target=self.run, daemon=True).start()
        except BaseException:
            self.stop()
            self.close()
            raise

    def stop(self):
        self.stopped.set()
        while self.grabbed:
            try:
                self.grabbed.pop().ungrab()
            except OSError:
                pass

    def close(self):
        self.selector.close()
        for device in self.devices:
            device.close()

    def run(self):
        try:
            while not self.stopped.is_set():
                for entry, _ in self.selector.select(timeout=0.1):
                    try:
                        for event in entry.fileobj.read():
                            if self.stopped.is_set():
                                return
                            if event.type == e.EV_SYN and event.code == e.SYN_DROPPED:
                                raise OSError("Linux dropped input events")
                            self.on_input(self, entry.fd, entry.data, event)
                    except BlockingIOError:
                        pass
        except OSError as exc:
            if not self.stopped.is_set():
                self.on_error(self, exc)
        finally:
            self.close()


class LinuxReplay:
    """Expose a virtual keyboard and relative mouse to the desktop."""

    def __enter__(self):
        try:
            self.keyboard = UInput(
                {e.EV_KEY: sorted(LINUX_TO_WINDOWS)}, name=f"{DEVICE_NAME} Keyboard"
            )
            try:
                self.mouse = UInput(
                    {e.EV_KEY: list(BUTTONS.values()),
                     e.EV_REL: [e.REL_X, e.REL_Y, e.REL_HWHEEL, e.REL_WHEEL]},
                    name=f"{DEVICE_NAME} Mouse",
                )
            except BaseException:
                self.keyboard.close()
                raise
        except (OSError, UInputError) as exc:
            raise OSError(f"Cannot open /dev/uinput. See Linux setup in the README ({exc}).") from exc
        return self

    def __exit__(self, *_exc):
        try:
            self.mouse.close()
        finally:
            self.keyboard.close()

    @staticmethod
    def key_code(vk, scan, extended):
        return linux_key(vk, scan, extended)

    def key(self, code, down):
        self.keyboard.write(e.EV_KEY, code, int(down))
        self.keyboard.syn()

    def button(self, name, down):
        self.mouse.write(e.EV_KEY, BUTTONS[name], int(down))
        self.mouse.syn()

    def relative(self, x_axis, y_axis, dx, dy):
        if dx:
            self.mouse.write(e.EV_REL, x_axis, dx)
        if dy:
            self.mouse.write(e.EV_REL, y_axis, dy)
        self.mouse.syn()

    def move(self, dx, dy):
        self.relative(e.REL_X, e.REL_Y, dx, dy)

    def scroll(self, dx, dy):
        self.relative(e.REL_HWHEEL, e.REL_WHEEL, dx, dy)

    def reset_pointer(self):
        pass
