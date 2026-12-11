"""Passkeys for the shared browser: a CDP virtual authenticator on every page, backed by the vault.

Each page gets an internal, user-verifying CTAP2 authenticator preloaded with every stored passkey.
Passkeys a site creates (and sign-count bumps on use) are written back to the vault and pushed to the
other open pages, so a passkey registered in one session signs in from any later one.
"""
from __future__ import annotations

from typing import Any

from loguru import logger

from credentials.broker import broker

OPTIONS = {"protocol": "ctap2", "ctap2Version": "ctap2_1", "transport": "internal", "hasResidentKey": True,
           "hasUserVerification": True, "isUserVerified": True, "automaticPresenceSimulation": True}
_live: list[tuple[Any, str]] = []  # (cdp session, authenticator id) per open page


def _saved(cred: dict, source: Any) -> None:
    broker.put_passkey(cred)
    for cdp, auth in list(_live):
        if cdp is not source:
            _push(cdp, auth, cred)


def _push(cdp: Any, auth: str, cred: dict) -> None:
    import asyncio

    async def go() -> None:
        try:
            await cdp.send("WebAuthn.addCredential", {"authenticatorId": auth, "credential": cred})
        except Exception:  # noqa: BLE001
            pass

    asyncio.ensure_future(go())


async def attach(page: Any) -> None:
    try:
        cdp = await page.context.new_cdp_session(page)
        await cdp.send("WebAuthn.enable", {"enableUI": False})
        auth = (await cdp.send("WebAuthn.addVirtualAuthenticator", {"options": OPTIONS}))["authenticatorId"]
        for cred in broker.passkeys():
            try:
                await cdp.send("WebAuthn.addCredential", {"authenticatorId": auth, "credential": cred})
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"passkey for {cred.get('rpId')} not loaded: {exc}")
        cdp.on("WebAuthn.credentialAdded", lambda e: _saved(e["credential"], cdp))
        cdp.on("WebAuthn.credentialAsserted", lambda e: broker.put_passkey(e["credential"]))
        _live.append((cdp, auth))
        page.on("close", lambda *_: _live.remove((cdp, auth)) if (cdp, auth) in _live else None)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"passkey authenticator not attached: {exc}")


async def sync() -> int:
    """Pull every credential off the live authenticators into the vault (covers Chromes without the events)."""
    for cdp, auth in list(_live):
        try:
            creds = (await cdp.send("WebAuthn.getCredentials", {"authenticatorId": auth}))["credentials"]
        except Exception:  # noqa: BLE001
            continue
        for c in creds:
            broker.put_passkey(c)
    return len(broker.passkeys())
