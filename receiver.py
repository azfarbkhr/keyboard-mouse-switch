"""Receiver panel: accepts TLS connections from a controller and injects input."""
import datetime
import hmac
import ipaddress
import json
import queue
import secrets
import socket
import ssl
import sys
import threading
import tkinter as tk
from contextlib import ExitStack
from pathlib import Path
from tkinter import ttk

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from common import NUM_LOCK, PORT, fingerprint, key_identity, messages, send
from ui import configure_window, fit_window

if sys.platform == "win32":
    from windows_input import WindowsReplay
elif sys.platform == "linux":
    import psutil

    from linux_input import LinuxReplay

BUTTON_NAMES = {"left", "right", "middle", "x1", "x2"}

DATA = Path(__file__).resolve().parent / "receiver-data"


def setup():
    DATA.mkdir(mode=0o700, exist_ok=True)
    if sys.platform == "linux":
        DATA.chmod(0o700)
    cert, key, config = DATA / "cert.pem", DATA / "key.pem", DATA / "config.json"
    if not cert.exists() or not key.exists():
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Keyboard Mouse Switch")])
        now = datetime.datetime.now(datetime.timezone.utc)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(private.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .sign(private, hashes.SHA256())
        )
        key.write_bytes(
            private.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    if not config.exists():
        config.write_text(json.dumps({"secret": secrets.token_urlsafe(24)}), encoding="utf-8")
    secret = json.loads(config.read_text(encoding="utf-8"))["secret"]
    certificate = x509.load_pem_x509_certificate(cert.read_bytes())
    return cert, key, secret, fingerprint(certificate.public_bytes(serialization.Encoding.DER))


def local_ips():
    if sys.platform == "linux":
        return sorted({
            address.address
            for addresses in psutil.net_if_addrs().values()
            for address in addresses
            if address.family == socket.AF_INET and not ipaddress.ip_address(address.address).is_loopback
        })
    try:
        return sorted(
            {
                info[4][0]
                for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
                if not ipaddress.ip_address(info[4][0]).is_loopback
            }
        )
    except OSError:
        return []


def release_inputs(replay, held_keys, held_buttons):
    replay.reset_pointer()
    for identity, key in list(held_keys.items()):
        replay.key(key, False)
        del held_keys[identity]
    for name in list(held_buttons):
        replay.button(name, False)
        held_buttons.remove(name)


def serve_client(sock, secret, on_status=None, replay=None):
    held_keys, held_buttons = {}, set()
    authenticated = False
    resources = ExitStack()
    try:
        sock.settimeout(10)
        stream = messages(sock)
        first = next(stream)
        if (
            first.get("type") != "auth"
            or not isinstance(first.get("secret"), str)
            or not hmac.compare_digest(first["secret"], secret)
        ):
            send(sock, {"type": "denied"})
            if on_status:
                on_status("Authentication failed - waiting for controller")
            return
        if replay is None:
            backend = WindowsReplay if sys.platform == "win32" else LinuxReplay
            replay = resources.enter_context(backend())
        send(sock, {"type": "ok"})
        sock.settimeout(None)
        authenticated = True
        if on_status:
            on_status("Controller connected")
        for event in stream:
            kind = event.get("type")
            if kind == "key":
                vk = event.get("vk")
                scan = event.get("scan", 0)
                extended = event.get("extended", False)
                down = event.get("down")
                if (
                    type(vk) is not int or not 0 < vk < 256
                    or type(scan) is not int or not 0 <= scan <= 0xFFFF
                    or type(extended) is not bool or type(down) is not bool
                ):
                    raise ValueError("Invalid key")
                identity = key_identity(vk, scan, extended)
                key = held_keys.get(identity)
                if down and key is not None and vk == NUM_LOCK:
                    continue  # Toggle once per press, even when Windows repeats the key.
                if key is None:
                    key = replay.key_code(vk, scan, extended)
                if key is None:
                    continue
                if down:
                    held_keys[identity] = key
                replay.key(key, down)
                if not down:
                    held_keys.pop(identity, None)
            elif kind == "move":
                dx, dy = event.get("dx"), event.get("dy")
                if type(dx) is not int or type(dy) is not int or abs(dx) > 10000 or abs(dy) > 10000:
                    raise ValueError("Invalid movement")
                replay.move(dx, dy)
            elif kind == "button":
                name, down = event.get("button"), event.get("down")
                if not isinstance(name, str) or name not in BUTTON_NAMES or type(down) is not bool:
                    raise ValueError("Invalid button")
                if down:
                    held_buttons.add(name)
                replay.button(name, down)
                if not down:
                    held_buttons.discard(name)
            elif kind == "scroll":
                dx, dy = event.get("dx"), event.get("dy")
                if type(dx) is not int or type(dy) is not int or abs(dx) > 100 or abs(dy) > 100:
                    raise ValueError("Invalid scroll")
                replay.scroll(dx, dy)
            elif kind == "release":
                release_inputs(replay, held_keys, held_buttons)
            else:
                raise ValueError("Unknown message")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, StopIteration) as exc:
        if on_status:
            on_status(f"Connection ended ({exc}) - waiting for controller")
    else:
        if authenticated and on_status:
            on_status("Controller disconnected - waiting for controller")
    finally:
        try:
            if replay is not None:
                release_inputs(replay, held_keys, held_buttons)
        except OSError as exc:
            if on_status:
                on_status(f"Could not release input: {exc}")
        finally:
            try:
                resources.close()
            finally:
                sock.close()


class ReceiverPanel(ttk.Frame):
    """Tkinter panel and TLS server lifecycle for the receiver role."""

    def __init__(self, parent):
        super().__init__(parent, padding=16)
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.stopped = False
        self.server_sock = None
        self.client_sock = None
        self.ui_events = queue.Queue()
        self._pump_id = None
        self._copy_after_ids = {}

        self.columnconfigure(1, weight=1)
        self.ips_var = tk.StringVar()
        self.port_var = tk.StringVar(value=str(PORT))
        self.pin_var = tk.StringVar()
        self.secret_var = tk.StringVar()
        self.status_var = tk.StringVar(value="Starting receiver...")
        self.copy_buttons = []

        fields = [
            ("Receiver IP address(es)", self.ips_var),
            ("Port", self.port_var),
            ("Certificate fingerprint", self.pin_var),
            ("Pairing secret", self.secret_var),
        ]
        for row, (label, var) in enumerate(fields):
            ttk.Label(self, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(self, textvariable=var, width=29, state="readonly").grid(
                row=row, column=1, sticky="ew", padx=(10, 6)
            )
            btn = ttk.Button(self, text="Copy", width=7, state="disabled")
            self.copy_buttons.append(btn)
            btn.configure(command=lambda v=var, b=btn: self.copy_value(v, b))
            btn.grid(row=row, column=2, sticky="e", pady=4)

        ttk.Label(self, textvariable=self.status_var, wraplength=self.winfo_fpixels("330p")).grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(15, 4)
        )
        ttk.Label(
            self,
            text=(
                "Keep this window open. Allow Python on private networks if Windows Firewall asks."
                if sys.platform == "win32" else "Keep this window open while using the receiver."
            ),
            wraplength=self.winfo_fpixels("330p"),
        ).grid(row=5, column=0, columnspan=3, sticky="w")

        self._pump_id = self.after(100, self.pump_ui)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def copy_value(self, var, button):
        value = var.get()
        if not value:
            return
        self.clipboard_clear()
        self.clipboard_append(value)
        button.configure(text="Copied")
        prior = self._copy_after_ids.pop(button, None)
        if prior is not None:
            self.after_cancel(prior)

        def reset():
            self._copy_after_ids.pop(button, None)
            if not self.stopped and button.winfo_exists():
                button.configure(text="Copy")

        self._copy_after_ids[button] = self.after(1500, reset)

    def post_status(self, value):
        if not self.stop_event.is_set():
            self.ui_events.put(("status", value))

    def pump_ui(self):
        if self.stopped:
            return
        try:
            while True:
                kind, value = self.ui_events.get_nowait()
                if kind == "status":
                    self.status_var.set(value)
                elif kind == "config":
                    ips_text, port_text, pin, secret = value
                    self.ips_var.set(ips_text)
                    self.port_var.set(port_text)
                    self.pin_var.set(pin)
                    self.secret_var.set(secret)
                    for button in self.copy_buttons:
                        button.state(["!disabled"])
        except queue.Empty:
            pass
        self._pump_id = self.after(100, self.pump_ui)

    def serve(self):
        with ExitStack() as resources:
            try:
                replay = resources.enter_context(LinuxReplay()) if sys.platform == "linux" else None
            except OSError as exc:
                self.post_status(f"Failed to initialize receiver: {exc}")
                return
            self.listen(replay)

    def listen(self, replay):
        try:
            cert, key, secret, pin = setup()
            ip_command = "ipconfig" if sys.platform == "win32" else "ip -4 addr"
            ips_text = ", ".join(local_ips()) or f"Run {ip_command} to find IPv4 address"
            self.ui_events.put(("config", (ips_text, str(PORT), pin, secret)))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(cert, key)
        except Exception as exc:
            self.post_status(f"Failed to initialize receiver: {exc}")
            return

        server = socket.socket()
        try:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(("0.0.0.0", PORT))
            server.listen(1)
            server.settimeout(0.5)
            with self.lock:
                if self.stop_event.is_set():
                    server.close()
                    return
                self.server_sock = server
            self.post_status("Listening - waiting for controller")
            while not self.stop_event.is_set():
                try:
                    raw, address = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    raw.settimeout(10)
                    client = ctx.wrap_socket(raw, server_side=True)
                except (OSError, ssl.SSLError) as exc:
                    self.post_status(f"Connection from {address[0]} failed: {exc}")
                    try:
                        raw.close()
                    except OSError:
                        pass
                    continue
                with self.lock:
                    if self.stop_event.is_set():
                        client.close()
                        break
                    self.client_sock = client
                serve_client(client, secret, on_status=self.post_status, replay=replay)
                with self.lock:
                    self.client_sock = None
        except OSError as exc:
            if not self.stop_event.is_set():
                self.post_status(f"Failed to listen on port {PORT}: {exc}")
        finally:
            with self.lock:
                self.server_sock = None
            try:
                server.close()
            except OSError:
                pass

    def stop(self):
        self.stopped = True
        self.stop_event.set()
        if self._pump_id is not None:
            self.after_cancel(self._pump_id)
            self._pump_id = None
        for after_id in list(self._copy_after_ids.values()):
            self.after_cancel(after_id)
        self._copy_after_ids.clear()
        with self.lock:
            client = self.client_sock
            server = self.server_sock
        if client:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                client.close()
            except OSError:
                pass
        if server:
            try:
                server.close()
            except OSError:
                pass
        if self.thread.is_alive():
            self.thread.join(timeout=1.5)


def main():
    root = tk.Tk()
    root.title("Keyboard & Mouse Switch - Receiver")
    configure_window(root)
    panel = ReceiverPanel(root)
    panel.grid(sticky="nsew")
    fit_window(root)
    root.protocol("WM_DELETE_WINDOW", lambda: (panel.stop(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    main()
