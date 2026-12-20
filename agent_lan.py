"""Find Codex Network instances by listening for same-subnet announcements."""
import ipaddress
import json
import secrets
import socket
import threading
import time

import psutil

DISCOVERY_PORT = 45843
ANNOUNCEMENT = "codex-network/2"
PAIR_SECONDS = 180
MAX_PEERS = 32
PRIVATE_LANS = tuple(ipaddress.IPv4Network(block) for block in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))


def choose_interface(preferred=None):
    stats = psutil.net_if_stats()
    candidates = []
    for name, addresses in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        for address in addresses:
            if address.family == socket.AF_INET and address.netmask:
                interface = ipaddress.IPv4Interface(f"{address.address}/{address.netmask}")
                if any(interface.network.subnet_of(block) for block in PRIVATE_LANS):
                    candidates.append(interface)
    if preferred:
        return next((item for item in candidates if str(item.ip) == preferred), None)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        try:
            route.connect(("192.0.2.1", 9))  # Select a source route without sending a packet.
            source = route.getsockname()[0]
            return next((item for item in candidates if str(item.ip) == source), None)
        except OSError:
            return candidates[0] if len(candidates) == 1 else None


def is_pin(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789ABCDEF" for c in value)


def valid_name(value):
    return isinstance(value, str) and 1 <= len(value.strip()) <= 48 and value.isprintable()


class Discovery:
    def __init__(self, interface, identity, label, service_port, group, port=DISCOVERY_PORT, target=None):
        self.interface = interface
        self.identity = identity
        self.label = label
        self.service_port = service_port
        self.group = group
        self.target = target or (str(interface.network.broadcast_address), port)
        self.devices = {}
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.listener.bind(("0.0.0.0", port))
            self.listener.settimeout(0.4)
            self.sender.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            self.sender.bind((str(interface.ip), 0))
        except OSError:
            self.listener.close()
            self.sender.close()
            raise
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        last_sent = float("-inf")
        while not self.stop_event.is_set():
            now = time.monotonic()
            if now - last_sent >= 1.5:
                packet = json.dumps({
                    "kind": ANNOUNCEMENT, "pin": self.identity, "name": self.label,
                    "port": self.service_port, "group": self.group(),
                }, ensure_ascii=False).encode()
                try:
                    self.sender.sendto(packet, self.target)
                except OSError:
                    pass
                last_sent = now
            try:
                packet, (host, _) = self.listener.recvfrom(1024)
                self.receive(packet, host)
            except (OSError, ValueError):
                continue

    def receive(self, packet, host):
        if ipaddress.IPv4Address(host) not in self.interface.network:
            return
        msg = json.loads(packet)
        if not isinstance(msg, dict) or msg.get("kind") != ANNOUNCEMENT:
            return
        pin, port, name, group = (msg.get(key) for key in ("pin", "port", "name", "group"))
        if (pin == self.identity or not is_pin(pin) or not valid_name(name)
                or type(port) is not int or not 1 <= port <= 65535
                or (group and not is_pin(group))):
            return
        with self.lock:
            self.prune()
            if pin in self.devices or len(self.devices) < MAX_PEERS:
                self.devices[pin] = {"pin": pin, "name": name, "host": host, "port": port,
                                     "group": group or "", "seen": time.monotonic()}

    def prune(self):
        cutoff = time.monotonic() - 8
        self.devices = {pin: item for pin, item in self.devices.items() if item["seen"] > cutoff}

    def nearby(self):
        with self.lock:
            self.prune()
            return list(self.devices.values())

    def close(self):
        self.stop_event.set()
        self.thread.join()
        self.listener.close()
        self.sender.close()


class Inbox:
    """Time-limited requests. Only the local dashboard can approve one."""

    def __init__(self, network):
        self.network = network
        self.requests = {}
        self.lock = threading.Lock()

    def prune(self):
        now = time.monotonic()
        self.requests = {key: row for key, row in self.requests.items() if row["expires"] > now}

    def dispatch(self, msg, source):
        with self.lock:
            self.prune()
            if msg["action"] in ("connection_status", "connection_cancel"):
                key = msg.get("key")
                row = self.requests.get(key) if isinstance(key, str) else None
                if not row or row["source"] != source:
                    return {"status": "expired"}
                if msg["action"] == "connection_cancel":
                    if row["status"] != "pending":
                        raise ValueError("The other PC has already handled this request.")
                    row["status"] = "cancelled"
                return {"status": row["status"], "offer": row["answer"]}

            name, offer = msg.get("name"), msg.get("offer")
            if not valid_name(name):
                raise ValueError("Invalid computer name.")
            if offer is not None:
                if not isinstance(offer, dict):
                    raise ValueError("Invalid connection offer.")
                try:
                    host = ipaddress.IPv4Address(offer.get("host"))
                except (ValueError, TypeError):
                    raise ValueError("Invalid directory address.") from None
                port, ticket = offer.get("port"), offer.get("ticket")
                if (host not in self.network or not is_pin(offer.get("pin"))
                        or type(port) is not int or not 1 <= port <= 65535
                        or not isinstance(ticket, str) or len(ticket) != 32):
                    raise ValueError("Invalid connection offer for this local network.")
            if len(self.requests) >= MAX_PEERS:
                raise ValueError("There are too many pending connection requests.")
            key = secrets.token_urlsafe(24)
            self.requests[key] = {"key": key, "name": name.strip(), "source": source, "offer": offer,
                                  "answer": None, "status": "pending",
                                  "expires": time.monotonic() + PAIR_SECONDS}
            return {"key": key}

    def pending(self):
        with self.lock:
            self.prune()
            return [row.copy() for row in self.requests.values() if row["status"] == "pending"]

    def resolve(self, key, approved, answer=None):
        with self.lock:
            row = self.requests.get(key)
            if row and row["status"] == "processing":
                row.update(status="accepted" if approved else "declined", answer=answer)

    def take(self, key):
        with self.lock:
            self.prune()
            row = self.requests.get(key)
            if not row or row["status"] != "pending":
                raise ValueError("This request is no longer waiting for approval.")
            row["status"] = "processing"
            return row.copy()

    def retry(self, key):
        with self.lock:
            row = self.requests.get(key)
            if row and row["status"] == "processing":
                row["status"] = "pending"
