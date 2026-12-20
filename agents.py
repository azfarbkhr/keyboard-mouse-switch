"""Open the Codex Network dashboard and manage the local discovery service."""
import argparse
import ctypes
import ipaddress
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import Body

from agent_directory import PORT, Directory, exchange, new_profile, request
from agent_lan import DISCOVERY_PORT, PAIR_SECONDS, Discovery, choose_interface
from agent_worker import SANDBOXES, Worker, sample_path, workspace_path
from local_web import dashboard, serve_dashboard
from pairing import read_private_json, write_private_json

STATE = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "state") / "CodexAgentNetwork"
APP_FOLDER = Path(__file__).resolve().parent


def load_settings(state=STATE):
    return read_private_json(state / "settings.bin", {})


def enable_windows_firewall():
    if sys.platform != "win32":
        raise ValueError("The Windows firewall setup is only available on Windows.")
    script = APP_FOLDER / "enable-agent-network.ps1"
    arguments = subprocess.list2cmdline(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)])
    launch = ctypes.windll.shell32.ShellExecuteW
    launch.restype = ctypes.c_void_p
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = launch(None, "runas", str(powershell), arguments, None, 1)
    if not result or result <= 32:
        raise ValueError("Windows did not grant permission to enable LAN access.")


class AgentNetwork:
    def __init__(self, state_dir, interface, tcp_port, discovery_port, discovery_target, runner):
        self.state_dir = state_dir
        self.settings = load_settings(state_dir)
        if not self.settings.get("workspace") and (APP_FOLDER / "agent-sample.txt").is_file():
            self.settings.update(workspace=str(APP_FOLDER), sample="agent-sample.txt")
        self.name = self.settings.get("name", socket.gethostname())
        self.interface = interface
        self.directory = None
        self.discovery = None
        self.worker = None
        self.runner = runner
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.outgoing = None
        self.notice = ""
        self.error = ""
        if interface is None:
            self.error = "No active private IPv4 network found. Connect to your home Wi-Fi or Ethernet and reopen Codex Network."
        else:
            try:
                self.directory = Directory(state_dir, interface, tcp_port)
                self.discovery = Discovery(interface, self.directory.pin, self.name,
                                           self.directory.server_address[1], self.group,
                                           discovery_port, discovery_target)
            except OSError as exc:
                self.error = f"Could not start local discovery. Close any other Codex Network window and reopen it. ({exc})"
        if self.directory and self.settings.get("listen") and self.group() == self.directory.pin:
            host, port = self.directory.server_address
            self.save(profile={**self.settings["profile"], "host": host, "port": port, "local_address": host})
            self.directory.active = True
        elif self.group() and self.interface:
            self.save(profile={**self.settings["profile"], "local_address": str(self.interface.ip)})
        self.start_worker()
        self.thread = threading.Thread(target=self.watch_connections, daemon=True)
        self.thread.start()

    def save(self, **updates):
        updated = {**self.settings, **updates}
        write_private_json(self.state_dir / "settings.bin", updated)
        self.settings = updated

    def group(self):
        return self.settings.get("profile", {}).get("pin", "")

    def profile(self):
        member = self.settings.get("profile")
        if not member:
            raise ValueError("Connect to another PC in the Codex Network dashboard first.")
        return member

    def start_worker(self):
        if self.worker:
            self.worker.close()
            self.worker = None
        if self.group():
            args = (self.profile(), self.settings.get("workspace", ""), self.settings.get("sample", ""))
            self.worker = Worker(*args, mode=self.settings.get("worker_mode", "read-only"),
                                 **({"runner": self.runner} if self.runner else {}))

    def require_discovery(self):
        if self.discovery is None:
            raise ValueError(self.error or "Local discovery is unavailable.")

    def become_host(self):
        if not self.group():
            member = new_profile(*self.directory.server_address, self.directory.pin)
            member["local_address"] = str(self.interface.ip)
            self.directory.enroll_host(member, self.name)
            self.save(profile=member, name=self.name, listen=True)
            self.directory.active = True
            self.start_worker()

    def join(self, offer):
        if self.group():
            raise ValueError("Leave the current network before joining another one.")
        if ipaddress.IPv4Address(offer["host"]) not in self.interface.network:
            raise ValueError("The directory must be on this local subnet.")
        member = new_profile(offer["host"], offer["port"], offer["pin"])
        member["local_address"] = str(self.interface.ip)
        request(member, "join", ticket=offer["ticket"], name=self.name)
        self.save(profile=member, name=self.name, listen=None)
        self.start_worker()

    def connect(self, pin):
        self.require_discovery()
        device = next((item for item in self.discovery.nearby() if item["pin"] == pin), None)
        if device is None:
            raise ValueError("That PC is no longer visible. Make sure Codex Network is open on it.")
        device = {**device, "local_address": str(self.interface.ip)}
        with self.lock:
            if self.outgoing:
                raise ValueError("Wait for the current request or cancel it first.")
            if device["group"] and self.group():
                raise ValueError("Both PCs already belong to a network. Leave one network first to connect.")
            if not device["group"]:
                self.become_host()
                offer = request(self.profile(), "offer", host=device["host"])
            else:
                offer = None
            response = exchange(device, "connection_request", name=self.name, offer=offer)
            self.outgoing = {**device, "key": response["key"], "expires": time.monotonic() + PAIR_SECONDS}
            self.notice = ""

    def respond(self, key, approved):
        self.require_discovery()
        with self.lock:
            incoming = self.directory.inbox.take(key)
            answer = None
            try:
                if approved:
                    if incoming["offer"]:
                        self.join(incoming["offer"])
                    else:
                        self.become_host()
                        answer = request(self.profile(), "offer", host=incoming["source"])
                    self.notice = f"Accepted the request from {incoming['name']}."
            except (OSError, ValueError):
                self.directory.inbox.retry(key)
                raise
            self.directory.inbox.resolve(key, approved, answer)

    def watch_connections(self):
        while not self.stop_event.wait(1):
            with self.lock:
                try:
                    self.check_outgoing()
                    self.refresh_saved_address()
                except (OSError, ValueError):
                    # A sleeping PC may come back within the request window.
                    continue

    def check_outgoing(self):
        pending = self.outgoing
        if pending is None:
            return
        if pending["expires"] <= time.monotonic():
            self.notice = f"The request to {pending['name']} expired."
            self.outgoing = None
            return
        result = exchange(pending, "connection_status", key=pending["key"])
        status = result["status"]
        if status in ("pending", "processing"):
            return
        if status == "accepted" and result["offer"]:
            try:
                self.join(result["offer"])
            except ValueError as exc:
                self.notice = str(exc)
                self.outgoing = None
                return
        self.notice = f"{pending['name']} {status} the request." if status != "expired" else "The connection request expired."
        self.outgoing = None

    def refresh_saved_address(self):
        if not self.group() or not self.discovery or self.settings.get("listen"):
            return
        member = self.profile()
        for peer in self.discovery.nearby():
            if peer["pin"] == member["pin"] and (peer["host"], peer["port"]) != (member["host"], member["port"]):
                updated = {**member, "host": peer["host"], "port": peer["port"]}
                request(updated, "peers")  # Verify the pinned directory before saving the new route.
                self.save(profile=updated)
                self.start_worker()
                break

    def leave(self):
        with self.lock:
            if self.group() and not self.settings.get("listen"):
                try:
                    request(self.profile(), "leave")
                except (OSError, ValueError):
                    pass
            self.save(profile={}, listen=None)
            if self.directory:
                self.directory.active = False
            self.outgoing = None
            self.notice = ""
            self.start_worker()

    def close(self):
        self.stop_event.set()
        self.thread.join()
        if self.worker:
            self.worker.close()
        if self.discovery:
            self.discovery.close()
        if self.directory:
            self.directory.close()


def create_app(state_dir=STATE, runner=None, *, interface=None, lan_address=None,
               tcp_port=PORT, discovery_port=DISCOVERY_PORT, discovery_target=None):
    network = AgentNetwork(state_dir, interface or choose_interface(lan_address), tcp_port,
                           discovery_port, discovery_target, runner)
    app = dashboard("agents", network.close)

    @app.get("/api/state")
    def state():
        settings = network.settings
        return {
            "member": settings.get("profile", {}).get("id"),
            "group": settings.get("profile", {}).get("pin"),
            "name": network.name,
            "workspace": settings.get("workspace", ""),
            "sample": settings.get("sample", ""),
            "worker_mode": settings.get("worker_mode", "read-only"),
            "address": str(network.interface.ip) if network.interface else "",
            "discovery": network.discovery is not None,
            "notice": network.notice,
            "status": network.error or (network.worker.status if network.worker else "Looking for nearby PCs"),
            "windows": sys.platform == "win32",
        }

    @app.get("/api/nearby")
    def nearby():
        outgoing = network.outgoing
        return {
            "devices": network.discovery.nearby() if network.discovery else [],
            "incoming": [
                {key: row[key] for key in ("key", "name", "source")}
                for row in network.directory.inbox.pending()
            ] if network.directory else [],
            "sent": {key: outgoing[key] for key in ("pin", "name")} if outgoing else None,
        }

    @app.post("/api/connect")
    def connect(pin: str = Body(embed=True)):
        network.connect(pin)

    @app.post("/api/respond")
    def respond(key: str = Body(), approved: bool = Body()):
        network.respond(key, approved)

    @app.post("/api/cancel")
    def cancel():
        with network.lock:
            if network.outgoing:
                exchange(network.outgoing, "connection_cancel", key=network.outgoing["key"])
                network.outgoing = None

    @app.post("/api/leave")
    def leave():
        network.leave()

    @app.post("/api/firewall")
    def firewall():
        enable_windows_firewall()

    @app.post("/api/sample")
    def configure_workspace(workspace: str = Body(), sample: str = Body(""), mode: str = Body("read-only")):
        if mode not in SANDBOXES:
            raise ValueError("Choose Read only or Workspace write.")
        root = workspace_path(workspace)
        if sample:
            _, sample_file = sample_path(str(root), sample)
            sample = str(sample_file.relative_to(root))
        with network.lock:
            network.save(workspace=str(root), sample=sample, worker_mode=mode)
            network.start_worker()

    @app.get("/api/peers")
    def peers():
        return request(network.profile(), "peers")

    @app.get("/api/history")
    def history():
        return request(network.profile(), "history")

    @app.get("/api/task/{task_id}")
    def task(task_id: str):
        return request(network.profile(), "status", task_id=task_id)

    @app.post("/api/submit")
    def submit(target: str = Body(), prompt: str | None = Body(None)):
        if prompt is None:
            return request(network.profile(), "submit", target=target)
        return request(network.profile(), "submit_prompt", target=target, prompt=prompt)

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0, help="Local dashboard port")
    parser.add_argument("--state-dir", type=Path, default=STATE, help="State directory for this instance")
    parser.add_argument("--lan-address", help="Use a specific local private IPv4 address")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    serve_dashboard(create_app(args.state_dir, lan_address=args.lan_address), args.port, not args.no_browser)


if __name__ == "__main__":
    main()
