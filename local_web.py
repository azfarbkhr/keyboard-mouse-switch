"""Serve a browser dashboard exclusively on this machine."""
import hmac
import secrets
import socket
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

ASSETS = Path(__file__).resolve().parent / "web"


def dashboard(page, cleanup):
    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            cleanup()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    token = secrets.token_urlsafe(32)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if request.headers.get("host") != app.state.authority:
            return Response(status_code=403)
        if request.url.path.startswith("/api/"):
            key = request.headers.get("x-local-key", "")
            if not hmac.compare_digest(key.encode(), token.encode()):
                return Response(status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        return response

    @app.exception_handler(ValueError)
    @app.exception_handler(OSError)
    async def operation_error(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/")
    def index():
        return HTMLResponse((ASSETS / (page + ".html")).read_text(encoding="utf-8").replace("@LOCAL_KEY@", token))

    @app.get("/style.css")
    def style():
        return Response((ASSETS / "style.css").read_bytes(), media_type="text/css")

    @app.get("/app.js")
    def script():
        return Response((ASSETS / (page + ".js")).read_bytes(), media_type="text/javascript")

    @app.post("/api/shutdown")
    def shutdown():
        app.state.server.should_exit = True

    return app


def serve_dashboard(app, port=0, open_browser=True):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", port))
        app.state.authority = f"127.0.0.1:{listener.getsockname()[1]}"
        url = "http://" + app.state.authority
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning", ws="none"))
        app.state.server = server

        def open_when_ready():
            while not server.started and not server.should_exit:
                time.sleep(0.05)
            if server.started:
                webbrowser.open(url)

        print(url, flush=True)
        if open_browser:
            threading.Thread(target=open_when_ready, daemon=True).start()
        server.run(sockets=[listener])
