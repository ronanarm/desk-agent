"""Second origin for generated pages: real cookies/localStorage, none of the dashboard's. Access is a signed link."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import time

from fastapi import FastAPI, HTTPException, Response

from . import artifacts, config

# the main desk serves every profile's pages, so a profile signs its links with the key it was handed
_KEY = (config.DATA_DIR / "artifact.key").read_bytes() if config.PROFILE else secrets.token_bytes(32)
TTL = 12 * 3600

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

CSP = ("default-src 'none'; script-src https: http: 'self' 'unsafe-inline' 'unsafe-eval'; style-src https: http: 'self' 'unsafe-inline'; "
       "img-src https: http: 'self' data: blob:; font-src https: http: 'self' data:; media-src https: http: 'self' data: blob:; "
       "connect-src https: http: wss: ws: 'self' data: blob:; frame-ancestors *")


def _sign(body: str) -> str:
    return hmac.new(_KEY, body.encode(), hashlib.sha256).hexdigest()[:32]


def mint(root: str) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"r": root, "e": int(time.time()) + TTL}).encode()).decode().rstrip("=")
    return f"{body}.{_sign(body)}"


def _root(token: str) -> str:
    body, _, sig = token.partition(".")
    if not hmac.compare_digest(sig, _sign(body)):
        raise HTTPException(403, "bad link")
    d = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    if d["e"] < time.time():
        raise HTTPException(403, "link expired")
    return d["r"]


@app.get("/a/{token}/{path:path}")
async def serve(token: str, path: str) -> Response:
    f = artifacts.resolve(_root(token), path)
    if not f:
        raise HTTPException(404, "file not found or too large")
    return Response(await asyncio.to_thread(f.read_bytes), media_type=artifacts.mime(f), headers={"Content-Security-Policy": CSP})
