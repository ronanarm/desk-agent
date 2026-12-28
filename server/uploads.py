"""Files the operator pastes or uploads into a message. They are saved on disk and the message names their paths,
so any executor opens them with its own file tools."""
from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import AsyncIterator

from . import artifacts, config

DIR = config.DATA_DIR / "uploads"
MAX_BYTES = artifacts.MAX_BYTES
# The block ui/index.html (withFiles) adds to a message.
BLOCK_RE = re.compile(r"\s*Attached files \(open them with your file tools\):\n(?:- [^\n]+(?:\n|$))+")


class TooLarge(ValueError):
    pass


def plain(text: str) -> str:
    """The operator's own words: file paths must not decide a message's project, kind or title."""
    return BLOCK_RE.sub("", text or "")


def used(text: str) -> bool:
    return f"{DIR}/" in (text or "")


async def save(name: str, chunks: AsyncIterator[bytes]) -> dict:
    name = re.sub(r"[^\w.() -]+", "_", name.replace("\\", "/").rsplit("/", 1)[-1])[-100:].strip(" .") or "file"
    f = DIR / uuid.uuid4().hex[:12] / name
    f.parent.mkdir(parents=True)
    size = 0
    try:
        with f.open("wb") as out:
            async for chunk in chunks:
                size += len(chunk)
                if size > MAX_BYTES:
                    raise TooLarge(f"{name} is over {MAX_BYTES // 1_000_000} MB")
                out.write(chunk)
    except BaseException:
        f.unlink(missing_ok=True)
        f.parent.rmdir()
        raise
    return {"name": name, "path": str(f), "size": size}


def resolve(ident: str, name: str) -> Path | None:
    return artifacts.resolve(str(DIR), f"{ident}/{name}")
