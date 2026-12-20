"""Authenticated LAN directory and SQLite task queue."""
import hmac
import ipaddress
import secrets
import socket
import socketserver
import sqlite3
import ssl
import threading
import time
import uuid
from contextlib import closing

from agent_lan import PAIR_SECONDS, Inbox, choose_interface, valid_name
from common import messages, pinned_socket, send
from identity import setup_identity

PORT = 45840
LEASE_SECONDS = 240
ONLINE_SECONDS = 12


def new_profile(host, port, pin):
    return {"host": host, "port": port, "pin": pin,
            "id": uuid.uuid4().hex, "token": secrets.token_urlsafe(32)}


def request(profile, action, **fields):
    return exchange(profile, action, id=profile["id"], token=profile["token"], **fields)


def exchange(peer, action, **fields):
    host = ipaddress.IPv4Address(peer["host"])
    source = None
    if not host.is_loopback:
        interface = choose_interface(peer.get("local_address"))
        if not interface or host not in interface.network:
            raise ValueError("This peer is outside the active local network.")
        source = str(interface.ip)
    with pinned_socket(str(host), peer["port"], peer["pin"], source=source) as sock:
        send(sock, {"action": action, **fields})
        reply = next(messages(sock), None)
    if reply is None:
        raise OSError("Directory closed the connection.")
    if "error" in reply:
        raise ValueError(reply["error"])
    return reply["data"]


class Directory(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, state_dir, interface, port=PORT):
        self.network = interface.network
        self.inbox = Inbox(self.network)
        cert, key, _, self.pin = setup_identity(state_dir, "Codex Network Directory")
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_2
        self.tls.load_cert_chain(cert, key)
        self.database = state_dir / "directory.sqlite3"
        self.offers = {}
        self.active = False
        self.lock = threading.Lock()
        super().__init__((str(interface.ip), port), DirectoryRequest, bind_and_activate=False)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            self.server_bind()
            self.server_activate()
            with closing(self.connect()) as db, db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS peers (
                        id TEXT PRIMARY KEY, name TEXT NOT NULL, token TEXT NOT NULL,
                        seen REAL NOT NULL DEFAULT 0, ready INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS tasks (
                        id TEXT PRIMARY KEY, source TEXT NOT NULL, target TEXT NOT NULL,
                        status TEXT NOT NULL, created REAL NOT NULL, deadline REAL,
                        result TEXT NOT NULL DEFAULT ''
                    );
                """)
        except BaseException:
            self.server_close()
            raise
        self.thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        self.thread.start()

    def connect(self):
        db = sqlite3.connect(self.database)
        db.row_factory = sqlite3.Row
        return db

    def verify_request(self, _request, address):
        return ipaddress.IPv4Address(address[0]) in self.network

    def close(self):
        self.shutdown()
        self.server_close()
        self.thread.join()

    def offer(self, host):
        if not isinstance(host, str) or ipaddress.IPv4Address(host) not in self.network:
            raise ValueError("The other PC must be on this local subnet.")
        now = time.monotonic()
        self.offers = {key: value for key, value in self.offers.items() if value[1] > now}
        if len(self.offers) >= 32:
            raise ValueError("There are too many outstanding connection requests.")
        ticket = secrets.token_urlsafe(24)
        self.offers[ticket] = (host, now + PAIR_SECONDS)
        address, port = self.server_address
        return {"host": address, "port": port, "pin": self.pin, "ticket": ticket}

    def register(self, db, peer_id, token, name):
        if not valid_name(name):
            raise ValueError("Enter a machine name of 1–48 characters.")
        if not isinstance(peer_id, str) or uuid.UUID(hex=peer_id).hex != peer_id:
            raise ValueError("Invalid machine ID.")
        if not isinstance(token, str) or len(token) != 43 or not token.isascii():
            raise ValueError("Invalid membership credential.")
        if db.execute("SELECT COUNT(*) FROM peers").fetchone()[0] >= 24:
            raise ValueError("The directory is full.")
        db.execute("INSERT INTO peers(id, name, token) VALUES (?, ?, ?)", (peer_id, name.strip(), token))

    def enroll_host(self, profile, name):
        with self.lock, closing(self.connect()) as db, db:
            self.register(db, profile["id"], profile["token"], name)

    def dispatch(self, msg, source):
        if not isinstance(msg, dict):
            raise ValueError("Invalid request.")
        action, peer_id, token = msg.get("action"), msg.get("id"), msg.get("token")
        if action in ("connection_request", "connection_status", "connection_cancel"):
            return self.inbox.dispatch(msg, source)
        if not isinstance(peer_id, str) or not isinstance(token, str):
            raise ValueError("Invalid membership.")
        with self.lock, closing(self.connect()) as db, db:
            if not self.active:
                raise ValueError("This PC is available for pairing. Its task directory is offline.")
            member = db.execute("SELECT token FROM peers WHERE id = ?", (peer_id,)).fetchone()
            authenticated = member and hmac.compare_digest(member["token"].encode(), token.encode())
            if action == "join":
                if authenticated:
                    return None
                ticket = msg.get("ticket")
                offer = self.offers.get(ticket) if isinstance(ticket, str) else None
                if not offer or offer[0] != source or offer[1] < time.monotonic():
                    raise ValueError("This connection offer expired. Send a new request.")
                self.register(db, peer_id, token, msg.get("name"))
                db.commit()
                del self.offers[ticket]
                return None

            if not authenticated:
                raise ValueError("Directory membership rejected.")
            if action == "offer":
                return self.offer(msg.get("host"))
            if action == "leave":
                db.execute("DELETE FROM peers WHERE id = ?", (peer_id,))
                return None

            now = time.time()
            db.execute("""UPDATE tasks SET status = 'failed', result = 'Worker stopped reporting before the deadline.'
                          WHERE status = 'running' AND deadline <= ?""", (now,))
            return self.member_request(db, msg, action, peer_id, now)

    def member_request(self, db, msg, action, peer_id, now):
        if action == "poll":
            ready = msg.get("ready") is True
            db.execute("UPDATE peers SET seen = ?, ready = ? WHERE id = ?", (now, ready, peer_id))
            if ready and msg.get("claim") is True:
                task = db.execute(
                    "SELECT id FROM tasks WHERE target = ? AND status = 'queued' ORDER BY created LIMIT 1",
                    (peer_id,),
                ).fetchone()
                if task:
                    db.execute("UPDATE tasks SET status = 'running', deadline = ? WHERE id = ?",
                               (now + LEASE_SECONDS, task["id"]))
                    return task["id"]
            return None
        if action == "peers":
            return [dict(row) for row in db.execute(
                """SELECT id, name, seen > ? AS online, ready FROM peers ORDER BY name, id""",
                (now - ONLINE_SECONDS,),
            )]
        if action == "submit":
            target = msg.get("target")
            if not isinstance(target, str) or target == peer_id:
                raise ValueError("Choose another registered computer.")
            peer = db.execute("SELECT seen, ready FROM peers WHERE id = ?", (target,)).fetchone()
            if not peer or not peer["ready"] or peer["seen"] <= now - ONLINE_SECONDS:
                raise ValueError("That computer is offline or has no sample configured.")
            task_id = uuid.uuid4().hex
            db.execute("INSERT INTO tasks(id, source, target, status, created) VALUES (?, ?, ?, 'queued', ?)",
                       (task_id, peer_id, target, now))
            return {"id": task_id, "status": "queued"}
        if action == "history":
            return [dict(row) for row in db.execute(
                """SELECT id, source, target, status FROM tasks WHERE source = ? OR target = ?
                   ORDER BY created DESC LIMIT 25""", (peer_id, peer_id),
            )]
        task_id = msg.get("task_id")
        if not isinstance(task_id, str):
            raise ValueError("Enter a task ID.")
        if action == "status":
            row = db.execute(
                """SELECT id, source, target, status, result FROM tasks
                   WHERE id = ? AND (source = ? OR target = ?)""", (task_id, peer_id, peer_id),
            ).fetchone()
            if row is None:
                raise ValueError("Task not found for this computer.")
            return dict(row)
        if action == "finish":
            result, status = msg.get("result"), msg.get("status")
            if not isinstance(result, str) or len(result) > 1300 or status not in ("completed", "failed"):
                raise ValueError("Invalid result.")
            row = db.execute("SELECT status, result FROM tasks WHERE id = ? AND target = ?",
                             (task_id, peer_id)).fetchone()
            if not row or (row["status"] != "running" and (row["status"], row["result"]) != (status, result)):
                raise ValueError("The task is no longer assigned to this worker.")
            db.execute("UPDATE tasks SET status = ?, result = ? WHERE id = ?", (status, result, task_id))
            return None
        raise ValueError("Unknown directory operation.")


class DirectoryRequest(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        try:
            with self.server.tls.wrap_socket(self.request, server_side=True) as sock:
                try:
                    data = self.server.dispatch(next(messages(sock), None), self.client_address[0])
                    send(sock, {"data": data})
                except (ValueError, sqlite3.IntegrityError) as exc:
                    send(sock, {"error": str(exc)})
        except OSError:
            pass
