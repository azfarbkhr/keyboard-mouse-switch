"""Accept a paired controller and replay its keyboard and mouse input."""
import hmac
import ipaddress
import socket
import ssl
import sys
import threading
from contextlib import ExitStack
from pathlib import Path

from common import NUM_LOCK, PORT, key_identity, messages, send

from identity import setup_identity

if sys.platform == "win32":
    from windows_input import WindowsReplay
elif sys.platform == "linux":
    import psutil

    from linux_input import LinuxReplay

BUTTON_NAMES = {"left", "right", "middle", "x1", "x2"}

DATA = Path(__file__).resolve().parent / "receiver-data"


def setup():
    return setup_identity(DATA, "Keyboard Mouse Switch")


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


class Receiver:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.server_sock = None
        self.client_sock = None
        self.status = "Starting receiver..."
        self.pairing = None
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def post_status(self, value):
        self.status = value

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
                self.pairing = {"pin": pin, "secret": secret}
            self.post_status("Listening - waiting for controller")
            while not self.stop_event.is_set():
                try:
                    raw, address = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                client = raw
                try:
                    client = ctx.wrap_socket(raw, server_side=True, do_handshake_on_connect=False)
                    with self.lock:
                        if self.stop_event.is_set():
                            break
                        self.client_sock = client
                    client.settimeout(5)
                    client.do_handshake()
                    if not self.stop_event.is_set():
                        serve_client(client, secret, on_status=self.post_status, replay=replay)
                except OSError as exc:
                    if not self.stop_event.is_set():
                        self.post_status(f"Connection from {address[0]} failed: {exc}")
                finally:
                    client.close()
                    with self.lock:
                        self.client_sock = None
        except OSError as exc:
            if not self.stop_event.is_set():
                self.post_status(f"Failed to listen on port {PORT}: {exc}")
        finally:
            with self.lock:
                self.server_sock = None
                self.pairing = None
            try:
                server.close()
            except OSError:
                pass

    def stop(self):
        self.stop_event.set()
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


if __name__ == "__main__":
    from main import main

    main("receiver")
