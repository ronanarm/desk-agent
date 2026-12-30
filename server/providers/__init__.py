"""Provider registry + model router.

route(kind, tier) picks the first available executor that supports the kind's tool mode,
following the operator's preference order, and maps the tier (fast/standard/deep) to that
executor's model. Planning and browser steps prefer executors with a light per-call
footprint so long-running goals stay cheap.
"""
from __future__ import annotations

import re
import time
from typing import Optional

from server import accounts, catalog, config, settings_store

from .base import Provider, ProgressCb, RunResult, RunSpec
from .claude_cli import ClaudeCLI
from .codex_cli import CodexCLI
from .gemini_cli import Antigravity, GeminiCLI
from .mock import MockProvider
from .openai_api import PRESETS, OpenAIAPI

KINDS = ("ask", "research", "code", "web", "plan")
TIERS = ("fast", "standard", "deep")
MODE_FOR_KIND = {"ask": "none", "plan": "none", "web": "none", "research": "research", "code": "agent"}


def full_harness(name: str) -> bool:
    """Whether operator tasks on this executor run with its whole harness (tools, MCP, skills)."""
    if accounts.family(name) != "claude":
        return False
    from .claude_cli import access
    return access() == "full"
# Executors whose per-call overhead is small enough for many short calls.
LIGHT = ("mock", "claude", "api", "gemini", "codex")

_builtin: dict[str, Provider] = {p.name: p for p in (ClaudeCLI(), CodexCLI(), GeminiCLI(), Antigravity())}
_avail: dict[str, tuple[float, tuple[bool, str]]] = {}


class NoProvider(RuntimeError):
    pass


def make(name: str) -> Provider:
    """The executor for an added Claude or ChatGPT account (server/accounts.py)."""
    p = (ClaudeCLI if accounts.family(name) == "claude" else CodexCLI)(name)
    p.label = title(name)
    return p


def title(name: str) -> str:
    """`Claude · work`: the account behind a Claude or ChatGPT executor, by its label or email."""
    who = accounts.label(name) or catalog.get(name).get("email", "")
    kind = accounts.TYPES[accounts.family(name)]
    return f"{kind} · {who}" if who else kind


def registry() -> dict[str, Provider]:
    reg: dict[str, Provider] = {}
    if config.ENABLE_MOCK:
        reg["mock"] = MockProvider()
    reg.update(_builtin)
    for a in accounts.listing():
        reg[a["id"]] = make(a["id"])
    for entry in settings_store.get().get("apis", []):
        p = OpenAIAPI(entry)
        reg[p.name] = p
    return reg


def available(p: Provider) -> tuple[bool, str]:
    hit = _avail.get(p.name)
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    v = p.available()
    _avail[p.name] = (time.time(), v)
    return v


def invalidate() -> None:
    _avail.clear()


def billing(name: str) -> str:
    """Who pays for an executor's reported cost: metered 'api' money, a flat-rate 'subscription', or 'free' (local/mock)."""
    if name == "mock":
        return "free"
    if name == "claude":
        keyed = config.ANTHROPIC_API_KEY or ((settings_store.get().get("claude") or {}).get("mode") == "api"
                                             and settings_store.get_secret("claude", "primary", "api_key"))
        return "api" if keyed else "subscription"
    if name.startswith("api:"):
        entry = next((e for e in settings_store.get().get("apis", []) if f"api:{e.get('id')}" == name), {})
        local = any(h in str(entry.get("base_url", "")) for h in ("127.0.0.1", "localhost"))
        return "free" if local else "api"
    return "subscription"  # codex / gemini / antigravity sign in with a plan


# Executors that hit a usage or rate limit sit out for a while; routing falls through to the next one.
_cooldown: dict[str, float] = {}
LIMIT_RE = re.compile(r"usage limit|rate.?limit|limit reached|hit your (?:[\w-]+ )?limit|too many requests|\b429\b|quota|overloaded|credit balance", re.I)


def cool_down(name: str, error: str, default_secs: int = 1800) -> float:
    """Park an executor after a limit error; honours a reset epoch like 'limit reached|1760000000' when present."""
    m = re.search(r"\b(1[6-9]\d{8})\b", error)
    until = float(m.group(1)) if m and float(m.group(1)) > time.time() else time.time() + default_secs
    _cooldown[name] = until
    return until


_capped: frozenset = frozenset()  # billing classes whose daily cap is reached; the orchestrator keeps this current


def set_capped(classes: frozenset) -> None:
    global _capped
    _capped = classes


def plan_known() -> bool:
    """Claude reports its real plan usage, so that, not a list-price guess, decides whether it may run."""
    from server import plan_usage

    return plan_usage.known()


def plan_held() -> bool:
    from server import plan_usage

    return plan_usage.blocked()[0]


def cooling() -> dict[str, float]:
    now = time.time()
    return {k: v for k, v in _cooldown.items() if v > now}


def models_for(p: Provider) -> dict:
    if isinstance(p, OpenAIAPI):
        return p.models
    # an added account uses the same tiers as its main one
    return (settings_store.get().get("routing", {}).get("models") or {}).get(accounts.family(p.name), {})


def _expand(names: list[str], reg: dict[str, Provider]) -> list[str]:
    out: list[str] = []
    for n in names:
        group = [k for k in reg if k.startswith("api:")] if n == "api" else [n]
        out += [g for g in group if g and g not in out]
    return out


def route(kind: str, tier: str = "standard", prefer: str = "") -> tuple[Provider, str]:
    kind = kind if kind in KINDS else "ask"
    tier = tier if tier in TIERS else "standard"
    mode = MODE_FOR_KIND[kind]
    reg = registry()
    capped = _capped
    r = settings_store.get().get("routing", {})
    disabled = set(r.get("disabled") or [])
    pref = list(r.get("preference") or [])
    if kind in ("plan", "web"):
        pref = sorted(pref, key=lambda n: LIGHT.index(n) if n in LIGHT else 99)
        pref = [n for n in pref if n != "antigravity"]
    order = _expand(["mock"] + [prefer, (r.get("kinds") or {}).get(kind, "")] + pref + list(reg), reg)
    chosen = {prefer, (r.get("kinds") or {}).get(kind, ""), *pref}
    for name in order:
        p = reg.get(name)
        if accounts.is_extra(name) and name not in chosen:  # added accounts only do work you send them
            continue
        if not p or name in disabled and name != prefer or mode not in p.modes:
            continue
        if not available(p)[0] or name in cooling() or billing(name) in capped and not (name == "claude" and plan_known()):
            continue
        if name == "claude" and billing(name) == "subscription" and plan_held():
            continue
        return p, models_for(p).get(tier, "")
    raise NoProvider(f"no available executor for {kind} tasks — open Settings → Executors"
                     + (" (some are rate-limited or over budget right now)" if cooling() or capped else ""))


def status() -> list[dict]:
    disabled = set(settings_store.get().get("routing", {}).get("disabled") or [])
    out = []
    for p in registry().values():
        ok, why = available(p)
        known, fam = catalog.get(p.name), accounts.family(p.name)
        out.append({"name": p.name, "label": p.label, "modes": list(p.modes), "resumable": p.resumable,  # not info(): it would probe again
                    "available": ok, "detail": why, "enabled": p.name not in disabled, "models": models_for(p),
                    "family": fam, "extra": accounts.is_extra(p.name), "title": title(p.name) if fam in accounts.TYPES else p.label,
                    "nick": accounts.label(p.name) if fam in accounts.TYPES else "", "lists_models": p.lists_models,
                    "catalog": {k: known.get(k) or "" for k in ("email", "plan", "at", "error")} | {"models": known.get("models") or []}})
    return out


async def complete(prompt: str, system: str = "", tier: str = "fast", kind: str = "plan",
                   timeout: float = 180, prefer: str = "") -> RunResult:
    """One cheap, tool-less call — used for planning, triage, browser steps."""
    p, model = route(kind, tier, prefer)
    res = await p.run(RunSpec(prompt=prompt, system=system, model=model, tools="none", timeout=timeout, max_turns=1,
                                 persist=False))
    res.meta["provider"] = p.name
    return res


__all__ = ["Provider", "ProgressCb", "RunResult", "RunSpec", "NoProvider", "PRESETS", "KINDS", "TIERS",
           "MODE_FOR_KIND", "registry", "make", "route", "status", "complete", "invalidate", "models_for"]
