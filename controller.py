"""Capture local keyboard and mouse input and forward it to a receiver."""
import ctypes
import ctypes.wintypes
import queue
import socket
import sys
import threading

from common import SHIFT_KEYS, connect, key_identity, send_batch
from pairing import load_pairings, save_pairing

if sys.platform == "win32":
    from pynput import keyboard, mouse
elif sys.platform == "linux":
    from evdev import ecodes as e

    from linux_input import ALT as LINUX_ALT, CTRL as LINUX_CTRL
    from linux_input import CAPTURE_BUTTONS, LINUX_TO_WINDOWS, WHEELS, LinuxCapture

CTRL = {0x11, 0xA2, 0xA3}
ALT = {0x12, 0xA4, 0xA5}
SPACE = 0x20
KEY_DOWN, KEY_UP = {0x100, 0x104}, {0x101, 0x105}
MAX_SEND_BATCH = 64


class ScrollAccumulator:
    """Preserve high-resolution wheel deltas and scale them without rounding up."""
    def __init__(self):
        self.remaining = {"x": 0, "y": 0}

    def add(self, axis, delta, percent):
        total = self.remaining[axis] + delta * percent
        steps = abs(total) // 12000
        if total < 0:
            steps = -steps
        self.remaining[axis] = total - steps * 12000
        return steps

    def reset(self):
        self.remaining = {"x": 0, "y": 0}


class Controller:
    def __init__(self):
        self.lock = threading.RLock()
        self.sock = None
        self.remote = False
        self.stopped = False
        self.pressed = {}
        self.swallow_keyups = set()
        self.swallow_buttons = set()
        self.remote_buttons = set()
        self.outgoing = queue.Queue(maxsize=8192)
        self.scroll_percent = 50
        self.scroll_accumulator = ScrollAccumulator()
        self.status = "Disconnected - controller has control"
        self.connecting = False
        try:
            self.saved_pairings = load_pairings()
        except (OSError, ValueError, KeyError) as exc:
            self.saved_pairings = []
            self.status = f"Could not read saved receivers: {exc}"

        self.capture = None
        self.linux_buttons = {}
        if sys.platform == "win32":
            self.klistener = keyboard.Listener(on_press=lambda key: None, win32_event_filter=self.key_filter)
            self.mlistener = mouse.Listener(on_move=lambda x, y: None, win32_event_filter=self.mouse_filter)
            self.klistener.start()
            self.mlistener.start()

    def set_scroll_speed(self, percent):
        with self.lock:
            self.scroll_percent = percent
            self.scroll_accumulator.reset()

    def post_status(self, value):
        with self.lock:
            self.status = value

    def start_connection(self, host, port, pin, secret):
        with self.lock:
            if self.stopped or self.sock or self.connecting:
                raise ValueError("Disconnect before starting another connection.")
            self.connecting = True
            self.status = "Connecting..."
        args = (host, port, pin, secret)
        threading.Thread(target=self.connect_worker, args=args, daemon=True).start()

    def connect_worker(self, host, port, pin, secret):
        try:
            sock, stream = connect(host, port, pin, secret)
            with self.lock:
                if self.stopped:
                    sock.close()
                    return
                self.sock = sock
                self.outgoing = queue.Queue(maxsize=8192)
                outgoing = self.outgoing
                self.status = "Connected - controller has control"
                try:
                    self.saved_pairings = save_pairing(host, port, pin, secret)
                except (OSError, ValueError, KeyError) as exc:
                    self.status = f"Connected, but could not remember receiver: {exc}"
            threading.Thread(target=self.sender, args=(sock, outgoing), daemon=True).start()
            threading.Thread(target=self.reader, args=(sock, stream), daemon=True).start()
        except (OSError, ValueError) as exc:
            self.post_status(f"Connection failed: {exc}")
        finally:
            with self.lock:
                self.connecting = False

    def sender(self, sock, outgoing):
        try:
            while True:
                msg = outgoing.get()
                if msg is None:
                    return
                # Drain events already queued during a burst, without delaying the first one.
                batch = [msg]
                for _ in range(MAX_SEND_BATCH - 1):
                    try:
                        msg = outgoing.get_nowait()
                    except queue.Empty:
                        break
                    if msg is None:
                        return
                    batch.append(msg)
                send_batch(sock, batch)
        except (OSError, ValueError):
            self.connection_lost(sock)

    def reader(self, sock, stream):
        try:
            for _ in stream:
                pass
        except (OSError, ValueError):
            pass
        self.connection_lost(sock)

    def connection_lost(self, sock):
        with self.lock:
            if self.sock is not sock:
                return
            self._local_locked()
            self.sock = None
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
            try:
                self.outgoing.put_nowait(None)
            except queue.Full:
                pass
            self.status = "Disconnected - controller has control"

    def disconnect(self):
        with self.lock:
            sock = self.sock
        if sock:
            self.connection_lost(sock)

    def enqueue(self, event):
        try:
            self.outgoing.put_nowait(event)
        except queue.Full:
            # Never block input capture; close the connection and fail safe.
            sock = self.sock
            if sock:
                threading.Thread(target=self.connection_lost, args=(sock,), daemon=True).start()

    def _local_locked(self):
        if self.remote:
            if self.capture is not None:
                self.capture.stop()
                self.capture = None
                self.pressed.clear()
                self.linux_buttons.clear()
            else:
                self.swallow_keyups.update(self.pressed)
                self.swallow_buttons.update(self.remote_buttons)
            self.remote_buttons.clear()
            self.scroll_accumulator.reset()
            self.remote = False
            self.enqueue({"type": "release"})

    def to_local(self):
        with self.lock:
            self._local_locked()
            connected = self.sock is not None
        self.post_status(
            "Connected - controller has control" if connected else "Disconnected - controller has control"
        )

    def to_remote(self):
        with self.lock:
            if not self.sock:
                raise ValueError("Connect to a receiver first.")
            if self.remote:
                return
            if self.pressed:
                self.post_status("Release all keyboard keys before switching to the receiver.")
                return
            if sys.platform == "linux":
                capture = LinuxCapture(self.linux_input, self.linux_capture_failed)
                try:
                    capture.start()
                except OSError as exc:
                    self.post_status(f"Controller still has control: {exc}")
                    return
                self.capture = capture
            self.remote = True
            status = "Connected - receiver has control. Press Ctrl + Alt + Space to return."
            if self.capture is not None and not self.capture.has_mouse:
                status += " Only the keyboard was captured. Connect an accessible relative mouse for pointer control."
            self.post_status(status)

    def linux_capture_failed(self, capture, error):
        with self.lock:
            if self.capture is capture:
                self._local_locked()
                self.post_status(f"Controller has control: {error}")

    def linux_input(self, capture, device, axes, event):
        with self.lock:
            if self.capture is not capture:
                return
            if event.type == e.EV_KEY:
                self.linux_key_event(device, event.code, event.value)
            elif event.type == e.EV_REL:
                if event.code in (e.REL_X, e.REL_Y):
                    self.enqueue({
                        "type": "move",
                        "dx": event.value if event.code == e.REL_X else 0,
                        "dy": event.value if event.code == e.REL_Y else 0,
                    })
                elif event.code in WHEELS:
                    axis, scale = WHEELS[event.code]
                    hires = e.REL_HWHEEL_HI_RES if axis == "x" else e.REL_WHEEL_HI_RES
                    if scale == 1 or hires not in axes:
                        self.forward_scroll(axis, event.value * scale)

    def linux_key_event(self, device, code, value):
        down = value != 0
        if code in CAPTURE_BUTTONS:
            name = CAPTURE_BUTTONS[code]
            identity = (device, code)
            if down:
                already_held = name in self.linux_buttons.values()
                self.linux_buttons[identity] = name
                if already_held:
                    return
            elif self.linux_buttons.pop(identity, None) is None or name in self.linux_buttons.values():
                return
            self.enqueue({"type": "button", "button": name, "down": down})
            return
        wire_key = LINUX_TO_WINDOWS.get(code)
        if wire_key is None:
            return
        identity = (device, code)
        already_held = code in self.pressed.values()
        if down:
            self.pressed[identity] = code
            if (
                code == e.KEY_SPACE
                and LINUX_CTRL.intersection(self.pressed.values())
                and LINUX_ALT.intersection(self.pressed.values())
            ):
                self._local_locked()
                self.post_status("Connected - controller has control")
                return
            if already_held and value != 2:
                return
        else:
            if self.pressed.pop(identity, None) is None or code in self.pressed.values():
                return
        vk, scan, extended = wire_key
        self.enqueue({"type": "key", "vk": vk, "scan": scan, "extended": extended, "down": down})

    def forward_scroll(self, axis, delta):
        steps = self.scroll_accumulator.add(axis, delta, self.scroll_percent)
        if steps:
            self.enqueue({
                "type": "scroll",
                "dx": steps if axis == "x" else 0,
                "dy": steps if axis == "y" else 0,
            })

    def key_filter(self, msg, data):
        if data.flags & 0x10:
            return True  # Ignore injected events.
        vk = data.vkCode
        scan = data.scanCode
        extended = bool(data.flags & 1)
        key = key_identity(vk, scan, extended)
        down = msg in KEY_DOWN
        up = msg in KEY_UP
        if not (down or up):
            return True
        with self.lock:
            # Windows temporarily synthesizes Shift transitions around keypad input.
            # The receiver generates its own from the forwarded physical keypad key.
            if vk in SHIFT_KEYS and scan in (0x22A, 0x236):
                if self.remote:
                    self.klistener.suppress_event()
                return True
            if down:
                self.pressed[key] = vk
            else:
                self.pressed.pop(key, None)
            if key in self.swallow_keyups:
                if up:
                    self.swallow_keyups.discard(key)
                self.klistener.suppress_event()
            if self.remote:
                if (
                    down and vk == SPACE
                    and CTRL.intersection(self.pressed.values())
                    and ALT.intersection(self.pressed.values())
                ):
                    self._local_locked()
                    self.post_status("Connected - controller has control")
                else:
                    self.enqueue({"type": "key", "vk": vk, "scan": scan, "extended": extended, "down": down})
                self.klistener.suppress_event()
        return True

    def mouse_filter(self, msg, data):
        if data.flags & 1:
            return True  # Ignore injected events.
        button_map = {
            0x201: ("left", True), 0x202: ("left", False),
            0x204: ("right", True), 0x205: ("right", False),
            0x207: ("middle", True), 0x208: ("middle", False),
            0x20B: ("x1" if (data.mouseData >> 16) == 1 else "x2", True),
            0x20C: ("x1" if (data.mouseData >> 16) == 1 else "x2", False),
        }
        with self.lock:
            if msg in button_map:
                name, down = button_map[msg]
                if not down and name in self.swallow_buttons:
                    self.swallow_buttons.discard(name)
                    self.mlistener.suppress_event()
            if not self.remote:
                return True
            if msg == 0x200:
                point = ctypes.wintypes.POINT()
                # Low-level hook coordinates are physical pixels, including on scaled displays.
                if ctypes.windll.user32.GetPhysicalCursorPos(ctypes.byref(point)):
                    dx, dy = data.pt.x - point.x, data.pt.y - point.y
                    if dx or dy:
                        self.enqueue({"type": "move", "dx": dx, "dy": dy})
            elif msg in button_map:
                name, down = button_map[msg]
                if down:
                    self.remote_buttons.add(name)
                else:
                    self.remote_buttons.discard(name)
                self.enqueue({"type": "button", "button": name, "down": down})
            elif msg in (0x20A, 0x20E):
                delta = ctypes.c_short((data.mouseData >> 16) & 0xffff).value
                axis = "x" if msg == 0x20E else "y"
                self.forward_scroll(axis, delta)
            self.mlistener.suppress_event()
        return True

    def stop(self):
        with self.lock:
            self.stopped = True
        self.disconnect()
        if sys.platform == "win32":
            self.klistener.stop()
            self.mlistener.stop()


if __name__ == "__main__":
    from main import main

    main("controller")
