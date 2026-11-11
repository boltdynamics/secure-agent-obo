"""Static web app for Numbat Bank. Serves the SPA and a tiny runtime config."""

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app.common.config import settings

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="Numbat Bank - Web")
app.mount("/static", StaticFiles(directory=STATIC), name="static")

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; "
        f"connect-src 'self' {settings.auth_url} {settings.agent_url}; "
        "img-src 'self' data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/config.js")
def config_js():
    cfg = {"authUrl": settings.auth_url, "agentUrl": settings.agent_url, "webUrl": settings.web_url,
           "clientId": "numbat-web"}
    return Response(f"window.NUMBAT={json.dumps(cfg)};", media_type="application/javascript",
                    headers={"Cache-Control": "no-store"})


@app.get("/")
@app.get("/callback")
def index():
    return FileResponse(STATIC / "index.html", headers={**SECURITY_HEADERS, "Cache-Control": "no-store"})
