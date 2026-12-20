"""Open the keyboard and mouse switch dashboard."""
import argparse
import threading

from fastapi import Body

from common import PORT
from controller import Controller
from invite import make_invite, read_invite
from local_web import dashboard, serve_dashboard
from receiver import Receiver, local_ips


def create_app(initial_role=None):
    app = dashboard("switch", lambda: set_role("none"))
    lock = threading.Lock()
    active = None

    @app.get("/api/state")
    def state():
        with lock:
            result = {"role": None, "status": "Choose a role"}
            if isinstance(active, Controller):
                with active.lock:
                    result.update(
                        role="controller", status=active.status, remote=active.remote,
                        connected=active.sock is not None, connecting=active.connecting,
                        saved=[f"{row['host']}:{row['port']}" for row in active.saved_pairings],
                        scroll=active.scroll_percent,
                    )
            elif active is not None:
                result.update(role="receiver", status=active.status, addresses=local_ips(),
                              ready=active.pairing is not None)
            return result

    @app.post("/api/role")
    def set_role(role: str):
        nonlocal active
        if role not in {"controller", "receiver", "none"}:
            raise ValueError("Unknown role.")
        with lock:
            if active is not None:
                active.stop()
                active = None
            if role == "receiver":
                active = Receiver()
            elif role == "controller":
                active = Controller()
                if active.saved_pairings:
                    row = active.saved_pairings[0]
                    active.start_connection(row["host"], row["port"], row["pin"], row["secret"])

    @app.post("/api/invite")
    def invite(host: str):
        with lock:
            if not isinstance(active, Receiver) or not active.pairing or host not in local_ips():
                raise ValueError("Select a receiver network address.")
            return {"code": make_invite("switch", host, PORT, **active.pairing)}

    @app.post("/api/control")
    def control(action: str = Body(), value: str = Body("")):
        with lock:
            if not isinstance(active, Controller):
                raise ValueError("Start Controller first.")
            if action == "pair":
                active.start_connection(*read_invite(value, "switch"))
            elif action == "saved":
                with active.lock:
                    index = int(value)
                    if not 0 <= index < len(active.saved_pairings):
                        raise ValueError("Select a saved receiver.")
                    row = active.saved_pairings[index]
                    active.start_connection(row["host"], row["port"], row["pin"], row["secret"])
            elif action == "scroll" and value in {"25", "50", "75", "100"}:
                active.set_scroll_speed(int(value))
            elif action == "remote":
                active.to_remote()
            elif action == "local":
                active.to_local()
            elif action == "disconnect":
                active.disconnect()
            else:
                raise ValueError("Unknown control action.")

    if initial_role:
        set_role(initial_role)
    return app


def main(initial_role=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0, help="Local dashboard port")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    serve_dashboard(create_app(initial_role), args.port, not args.no_browser)


if __name__ == "__main__":
    main()

