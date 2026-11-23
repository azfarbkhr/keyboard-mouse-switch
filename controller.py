"""Controller panel: captures local keyboard/mouse and forwards to a receiver."""
import ctypes
import ctypes.wintypes
import queue
import socket
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from common import PORT, SHIFT_KEYS, connect, key_identity, send_batch
from pairing import load_pairings, save_pairing
from ui import configure_window, fit_window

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


class ControllerPanel(ttk.Frame):
    """Tkinter panel and input-hook lifecycle for the controller role."""

    def __init__(self, parent):
        super().__init__(parent, padding=16)
        self.columnconfigure(3, weight=1)
        self.lock = threading.RLock()
        self.sock = None
        self.remote = False
        self.stopped = False
        self.pressed = {}
        self.swallow_keyups = set()
        self.swallow_buttons = set()
        self.remote_buttons = set()
        self.outgoing = queue.Queue(maxsize=8192)
        self.ui_events = queue.Queue()
        self.scroll_percent = 50
        self.scroll_accumulator = ScrollAccumulator()
        self.status = tk.StringVar(value="Disconnected - controller has control")
        self.host = tk.StringVar()
        self.port = tk.StringVar(value=str(PORT))
        self.pin = tk.StringVar()
        self.secret = tk.StringVar()
        self.saved_pairings = []
        self._pump_id = None
        self._autoconnect_id = None

        try:
            self.saved_pairings = load_pairings()
            if self.saved_pairings:
                saved_pairing = self.saved_pairings[0]
                self.host.set(saved_pairing["host"])
                self.port.set(str(saved_pairing["port"]))
                self.pin.set(saved_pairing["pin"])
                self.secret.set(saved_pairing["secret"])
        except (OSError, ValueError, KeyError) as exc:
            self.status.set(f"Could not read saved pairing: {exc}. Enter details again.")

        for row, (label, var, show) in enumerate([
            ("Receiver IP address", self.host, ""),
            ("Port", self.port, ""),
            ("Receiver certificate fingerprint", self.pin, ""),
            ("Pairing secret", self.secret, "*"),
        ]):
            ttk.Label(self, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(self, textvariable=var, width=29, show=show).grid(
                row=row, column=1, columnspan=3, sticky="ew", padx=(10, 0)
            )

        self.connect_button = ttk.Button(self, text="Connect", command=self.connect_clicked)
        self.connect_button.grid(row=4, column=1, sticky="w", pady=10)
        ttk.Button(self, text="Disconnect", command=self.disconnect).grid(row=4, column=2, sticky="w", pady=10)

        ttk.Label(self, text="Control:").grid(row=5, column=0, sticky="w")
        ttk.Button(self, text="Controller", command=self.to_local).grid(row=5, column=1, sticky="w")
        ttk.Button(self, text="Receiver", command=self.to_remote).grid(row=5, column=2, sticky="w")

        ttk.Label(self, text="Scroll speed:").grid(row=6, column=0, sticky="w", pady=(10, 0))
        self.scroll_choice = ttk.Combobox(self, values=("25%", "50%", "75%", "100%"), width=8, state="readonly")
        self.scroll_choice.set("50%")
        self.scroll_choice.grid(row=6, column=1, sticky="w", pady=(10, 0))
        self.scroll_choice.bind("<<ComboboxSelected>>", self.set_scroll_speed)

        ttk.Label(self, textvariable=self.status, wraplength=self.winfo_fpixels("330p")).grid(
            row=7, column=0, columnspan=4, sticky="w", pady=(15, 4)
        )
        ttk.Label(self, text="Return to controller: Ctrl + Alt + Space", wraplength=self.winfo_fpixels("330p")).grid(
            row=8, column=0, columnspan=4, sticky="w"
        )
        ttk.Label(self, text="Saved receivers:").grid(row=9, column=0, sticky="w", pady=(10, 0))
        self.saved_choice = ttk.Combobox(self, width=27, state="readonly")
        self.saved_choice.grid(row=9, column=1, columnspan=3, sticky="ew", padx=(10, 0), pady=(10, 0))
        self.saved_choice.bind("<<ComboboxSelected>>", self.select_saved_pairing)
        self.refresh_saved_choices()

        self.capture = None
        self.linux_buttons = {}
        if sys.platform == "win32":
            self.klistener = keyboard.Listener(on_press=lambda key: None, win32_event_filter=self.key_filter)
            self.mlistener = mouse.Listener(on_move=lambda x, y: None, win32_event_filter=self.mouse_filter)
            self.klistener.start()
            self.mlistener.start()

        self._pump_id = self.after(100, self.pump_ui)
        if self.saved_pairings:
            self._autoconnect_id = self.after(200, self.connect_clicked)

    def refresh_saved_choices(self):
        labels = [f"{p['host']}:{p['port']} - {p['pin'][-12:]}" for p in self.saved_pairings]
        self.saved_choice["values"] = labels
        if labels:
            self.saved_choice.current(0)
        else:
            self.saved_choice.set("")

    def select_saved_pairing(self, _event=None):
        index = self.saved_choice.current()
        if index < 0 or index >= len(self.saved_pairings):
            return
        if self.sock:
            self.disconnect()
        pairing = self.saved_pairings[index]
        self.host.set(pairing["host"])
        self.port.set(str(pairing["port"]))
        self.pin.set(pairing["pin"])
        self.secret.set(pairing["secret"])
        self.status.set("Saved receiver selected - click Connect")

    def set_scroll_speed(self, _event=None):
        with self.lock:
            self.scroll_percent = int(self.scroll_choice.get().rstrip("%"))
            self.scroll_accumulator.reset()

    def post_status(self, value):
        self.ui_events.put(("status", value))

    def pump_ui(self):
        if self.stopped:
            return
        try:
            while True:
                kind, value = self.ui_events.get_nowait()
                if kind == "status":
                    self.status.set(value)
                elif kind == "connect_enabled":
                    self.connect_button.config(state="normal")
                elif kind == "saved_pairings":
                    self.saved_pairings = value
                    self.refresh_saved_choices()
        except queue.Empty:
            pass
        self._pump_id = self.after(100, self.pump_ui)

    def connect_clicked(self):
        self._autoconnect_id = None
        if self.stopped or self.sock:
            return
        try:
            port = int(self.port.get())
            if not self.host.get().strip() or not self.secret.get() or not 1 <= port <= 65535:
                raise ValueError("Enter the receiver address, port, fingerprint and secret.")
        except ValueError as exc:
            messagebox.showerror("Connection", str(exc))
            return
        self.connect_button.config(state="disabled")
        self.status.set("Connecting...")
        args = (self.host.get().strip(), port, self.pin.get(), self.secret.get())
        threading.Thread(target=self.connect_worker, args=args, daemon=True).start()

    def connect_worker(self, host, port, pin, secret):
        try:
            sock, stream = connect(host, port, pin, secret)
            if self.stopped:
                sock.close()
                return
            save_error = None
            try:
                saved_pairings = save_pairing(host, port, pin, secret)
                self.ui_events.put(("saved_pairings", saved_pairings))
            except (OSError, ValueError, KeyError) as exc:
                save_error = str(exc)
            with self.lock:
                if self.stopped:
                    sock.close()
                    return
                self.sock = sock
                self.outgoing = queue.Queue(maxsize=8192)
                outgoing = self.outgoing
            self.post_status(
                "Connected - controller has control"
                if not save_error
                else f"Connected, but could not remember pairing: {save_error}"
            )
            threading.Thread(target=self.sender, args=(sock, outgoing), daemon=True).start()
            threading.Thread(target=self.reader, args=(sock, stream), daemon=True).start()
        except Exception as exc:
            self.post_status(f"Connection failed: {exc}")
            self.ui_events.put(("connect_enabled", True))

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
        self.post_status("Disconnected - controller has control")
        self.ui_events.put(("connect_enabled", True))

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
                messagebox.showinfo("Not connected", "Connect to the receiver first.")
                return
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
        self.stopped = True
        if self._pump_id is not None:
            self.after_cancel(self._pump_id)
            self._pump_id = None
        if self._autoconnect_id is not None:
            self.after_cancel(self._autoconnect_id)
            self._autoconnect_id = None
        self.disconnect()
        if sys.platform == "win32":
            self.klistener.stop()
            self.mlistener.stop()


def main():
    root = tk.Tk()
    root.title("Keyboard & Mouse Switch - Controller")
    configure_window(root)
    panel = ControllerPanel(root)
    panel.grid(sticky="nsew")
    fit_window(root)
    root.protocol("WM_DELETE_WINDOW", lambda: (panel.stop(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    main()
