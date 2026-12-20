"""Open the Codex network dashboard and run the local worker."""
import argparse
import os
import socket
import threading
from pathlib import Path

from fastapi import Body

from agent_directory import Directory, PORT, allowed_addresses, new_profile, request
from agent_worker import Worker, sample_path
from invite import read_invite
from local_web import dashboard, serve_dashboard
from pairing import read_private_json, write_private_json
from receiver import local_ips

STATE = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "state") / "CodexAgentNetwork"


def load_settings(state=STATE):
    return read_private_json(state / "settings.bin", {})


def create_app(state_dir=STATE, runner=None):
    lock = threading.RLock()
    settings = load_settings(state_dir)
    directory = None
    worker = None
    startup_error = None

    def start_worker():
        nonlocal worker
        if worker:
            worker.close()
        worker = None
        if settings.get("profile"):
            args = (settings["profile"], settings.get("workspace", ""), settings.get("sample", ""))
            worker = Worker(*args, **({"runner": runner} if runner else {}))

    def save(**updates):
        nonlocal settings
        updated = {**settings, **updates}
        write_private_json(state_dir / "settings.bin", updated)
        settings = updated

    def close():
        if worker:
            worker.close()
        if directory:
            directory.close()

    if settings.get("listen"):
        try:
            directory = Directory(state_dir, **settings["listen"])
        except (OSError, ValueError) as exc:
            startup_error = f"Could not restore directory: {exc}"
    start_worker()
    app = dashboard("agents", close)

    def profile():
        if not settings.get("profile"):
            raise ValueError("Host a directory or join with a pairing code first.")
        return settings["profile"]

    @app.get("/api/state")
    def state():
        with lock:
            return {
                "hosted": directory is not None,
                "member": settings.get("profile", {}).get("id"),
                "name": settings.get("name", socket.gethostname()),
                "workspace": settings.get("workspace", ""),
                "sample": settings.get("sample", ""),
                "status": startup_error or (worker.status if worker else "Choose how to connect to a directory."),
                "addresses": local_ips(),
                "endpoint": (f"{profile()['host']}:{profile()['port']}" if settings.get("profile") else None),
                "allowed_peers": ", ".join((settings.get("listen") or {}).get("allowed_peers", [])),
            }

    @app.post("/api/host")
    def host(name: str = Body(), address: str = Body(), peers: str = Body(""), port: int = Body(PORT)):
        nonlocal directory, startup_error
        with lock:
            if settings.get("profile") or directory:
                raise ValueError("Leave the current directory first.")
            listen = {"host": address, "port": port, "allowed_peers": peers.replace(",", " ").split()}
            new_directory = Directory(state_dir, **listen)
            try:
                member = new_profile(*new_directory.server_address, new_directory.pin)
                new_directory.enroll_host(member, name)
                listen["port"] = member["port"]
                save(profile=member, name=name, listen=listen)
            except BaseException:
                new_directory.close()
                raise
            directory = new_directory
            startup_error = None
            start_worker()

    @app.post("/api/join")
    def join(name: str = Body(), code: str = Body()):
        nonlocal startup_error
        with lock:
            if settings.get("profile"):
                raise ValueError("Leave the current directory first.")
            host, port, pin, invitation = read_invite(code, "agents")
            member = new_profile(host, port, pin)
            request(member, "join", invitation=invitation, name=name)
            save(profile=member, name=name, listen=None)
            startup_error = None
            start_worker()

    @app.post("/api/leave")
    def leave():
        nonlocal directory, worker, startup_error
        with lock:
            save(profile={}, listen=None)
            if worker:
                worker.close()
                worker = None
            if directory:
                directory.close()
                directory = None
            startup_error = None

    @app.post("/api/invite")
    def invite():
        with lock:
            if directory is None:
                raise ValueError("Only the directory host can issue a pairing code.")
            return {"code": directory.invite()}

    @app.post("/api/allowed-peers")
    def configure_allowed_peers(peers: str = Body(embed=True)):
        with lock:
            if directory is None:
                raise ValueError("Only the directory host can update the allowed PCs.")
            addresses = peers.replace(",", " ").split()
            updated = allowed_addresses(directory.server_address[0], addresses)
            save(listen={**settings["listen"], "allowed_peers": addresses})
            directory.allowed = updated

    @app.post("/api/sample")
    def configure_sample(workspace: str = Body(), sample: str = Body()):
        root, sample_file = sample_path(workspace, sample)
        with lock:
            save(workspace=str(root), sample=str(sample_file.relative_to(root)))
            start_worker()

    @app.get("/api/peers")
    def peers():
        return request(profile(), "peers")

    @app.get("/api/history")
    def history():
        return request(profile(), "history")

    @app.get("/api/task/{task_id}")
    def task(task_id: str):
        return request(profile(), "status", task_id=task_id)

    @app.post("/api/submit")
    def submit(target: str = Body(embed=True)):
        return request(profile(), "submit", target=target)

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0, help="Local dashboard port")
    parser.add_argument("--state-dir", type=Path, default=STATE, help="State directory for this instance")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    serve_dashboard(create_app(args.state_dir), args.port, not args.no_browser)


if __name__ == "__main__":
    main()
