"""Settings → AI accounts: sign in to more Claude and ChatGPT accounts, and refresh the model lists."""
from __future__ import annotations

import asyncio

from fastapi import HTTPException
from pydantic import BaseModel

from server import accounts, catalog, providers, settings_store


class LoginIn(BaseModel):
    type: str = ""
    name: str = ""  # sign in again to this one; empty adds an account
    label: str = ""


class CodeIn(BaseModel):
    code: str


class AccountIn(BaseModel):
    label: str | None = None
    color: str | None = None


class TiersIn(BaseModel):
    models: dict[str, str]


async def start(ctx) -> None:
    await asyncio.to_thread(accounts.sweep)


async def stop() -> None:
    for name in list(accounts._logins):
        await accounts.cancel_login(name)


def setup(app, ctx) -> None:
    @app.post("/api/ai-accounts/login")
    async def login(body: LoginIn) -> dict:
        kind = accounts.family(body.name) if body.name else body.type
        if body.name and body.name not in accounts.TYPES and not any(a["id"] == body.name for a in accounts.listing()):
            raise HTTPException(404, "no such account")
        try:
            return await accounts.start_login(kind, body.name, body.label)
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.get("/api/ai-accounts/{name}/login")
    async def login_state(name: str) -> dict:
        return accounts.login_view(name)

    @app.post("/api/ai-accounts/{name}/code")
    async def login_code(name: str, body: CodeIn) -> dict:
        if not body.code.strip():
            raise HTTPException(400, "paste the code from the sign-in page")
        try:
            return await accounts.submit_code(name, body.code)
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    @app.delete("/api/ai-accounts/{name}/login")
    async def login_cancel(name: str) -> dict:
        await accounts.cancel_login(name)
        return {"ok": True}

    @app.patch("/api/ai-accounts/{name}")
    async def edit(name: str, body: AccountIn) -> dict:
        try:
            ok = (body.label is None or accounts.rename(name, body.label)) and (body.color is None or accounts.set_color(name, body.color))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if not ok:
            raise HTTPException(404, "no such account")
        return {"ok": True}

    @app.delete("/api/ai-accounts/{name}")
    async def remove(name: str) -> dict:
        if any(t["provider"] == name for t in await ctx.db.tasks_with_status("running")):
            raise HTTPException(409, "a task is running on this account; stop it first")
        if not await accounts.remove(name):
            raise HTTPException(404, "no such account")
        return {"ok": True}

    @app.post("/api/models/refresh")
    async def refresh_models() -> dict:
        """Ask every available executor for its models again."""
        providers.invalidate()
        ps = [p for p in providers.registry().values() if p.lists_models and (await asyncio.to_thread(providers.available, p))[0]]
        got = await asyncio.gather(*(catalog.refresh(p) for p in ps))
        return {"counts": {p.name: len(g.get("models") or []) for p, g in zip(ps, got)},
                "errors": {p.name: g["error"] for p, g in zip(ps, got) if g.get("error")}}

    @app.put("/api/apis/{api_id}/models")
    async def api_tiers(api_id: str, body: TiersIn) -> dict:
        entry = next((a for a in settings_store.get().get("apis", []) if a["id"] == api_id), None)
        if not entry:
            raise HTTPException(404, "no such endpoint")
        entry["models"] = {t: body.models.get(t, "").strip() for t in providers.TIERS}
        settings_store.save()
        return {"ok": True}
