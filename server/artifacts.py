"""Files a task created or changed: snapshot the working folder before a run, diff after."""
from __future__ import annotations

import mimetypes
import os
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".next", "dist", "build", ".cache", ".idea", "target", ".pytest_cache"}
SKIP_EXT = {".pyc", ".pyo", ".log", ".lock", ".sqlite", ".db", ".DS_Store"}
MAX_FILES = 20_000
MAX_ARTIFACTS = 40
MAX_BYTES = 2_000_000
TEXT_EXT = {".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".csv", ".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".sh", ".sql",
            ".go", ".rs", ".java", ".c", ".h", ".cpp", ".rb", ".php", ".xml", ".svg", ".ini", ".env", ".tex", ".ipynb"}

# Interactive pages run sandboxed (opaque origin: no dashboard cookies or storage) but may load sibling files from
# this server and call out to the network over https/wss (CDN libs, fonts, external APIs). The opaque origin means
# 'self' never matches, so the server's origin is named explicitly.
def csp(origin: str) -> str:
    net = f"{origin} https:"
    return (f"sandbox allow-scripts allow-forms allow-modals; default-src 'none'; script-src {net} 'unsafe-inline' 'unsafe-eval'; "
            f"style-src {net} 'unsafe-inline'; img-src {net} data: blob:; font-src {net} data:; media-src {net} data: blob:; "
            f"connect-src {net} wss: data: blob:")


def snapshot(root: str) -> dict[str, tuple[float, int]]:
    out: dict[str, tuple[float, int]] = {}
    base = Path(root)
    if not root or not base.is_dir():
        return out
    stack = [base]
    while stack and len(out) < MAX_FILES:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        if e.name not in SKIP_DIRS:
                            stack.append(Path(e.path))
                    elif e.is_file(follow_symlinks=False) and Path(e.name).suffix not in SKIP_EXT:
                        st = e.stat()
                        out[os.path.relpath(e.path, base)] = (st.st_mtime, st.st_size)
        except OSError:
            continue
    return out


def changed(before: dict, after: dict) -> list[dict]:
    items = [{"path": p, "status": "new" if p not in before else "edited", "size": v[1]}
             for p, v in after.items() if p not in before or before[p] != v]
    items.sort(key=lambda a: (a["status"] != "new", Path(a["path"]).suffix not in TEXT_EXT, a["path"]))
    return items[:MAX_ARTIFACTS]


def resolve(root: str, rel: str) -> Path | None:
    """The file only if it really lives inside the task folder (no .., no symlink escape) and is small enough."""
    if not root:
        return None
    base = Path(root).resolve()
    f = (base / rel).resolve()
    if base not in f.parents or not f.is_file() or f.stat().st_size > MAX_BYTES:
        return None
    return f


def mime(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or ("text/plain" if path.suffix in TEXT_EXT else "application/octet-stream")
