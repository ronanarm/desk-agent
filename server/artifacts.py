"""Files a task created or changed: snapshot the working folder before a run, diff after."""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
from collections import deque
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".next", "dist", "build", ".cache", ".idea", "target", ".pytest_cache"}
SKIP_EXT = {".pyc", ".pyo", ".log", ".lock", ".sqlite", ".db", ".DS_Store"}
MAX_FILES = 60_000
MAX_ARTIFACTS = 40
MAX_BYTES = 50_000_000  # bundled single-file apps (an editor with its data inlined) run well past a few MB
VIDEO_EXT = {".mp4", ".webm", ".mov"}
VIDEO_MAX_BYTES = 500_000_000  # recordings are served as files with range requests, never read into memory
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
    queue = deque([base])  # breadth first: past the cap, deep toolchains go unscanned, not the folders the work lands in
    while queue and len(out) < MAX_FILES:
        try:
            with os.scandir(queue.popleft()) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        if e.name not in SKIP_DIRS:
                            queue.append(Path(e.path))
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
    if base not in f.parents or not f.is_file() or f.stat().st_size > (VIDEO_MAX_BYTES if f.suffix.lower() in VIDEO_EXT else MAX_BYTES):
        return None
    return f


def mime(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or ("text/plain" if path.suffix in TEXT_EXT else "application/octet-stream")


# Sandboxed pages have no real origin, so localStorage/cookies throw. A shim keeps them in memory, seeded from a
# per-scope snapshot injected into the page; the viewer saves changes back (the page itself can't reach the API).
_SHIM = """<script>(()=>{const S=window.__DESK_STORE||{},ls=S.ls||{},ck=S.ck||{};let t;
const sync=()=>{clearTimeout(t);t=setTimeout(()=>parent.postMessage({desk:"store",data:{ls,ck}},"*"),300)};
const mk=(m,persist)=>new Proxy({},{get(_,k){switch(k){
case"getItem":return k=>k in m?String(m[k]):null;case"setItem":return(k,v)=>{m[k]=String(v);persist&&sync()};
case"removeItem":return k=>{delete m[k];persist&&sync()};case"clear":return()=>{for(const k in m)delete m[k];persist&&sync()};
case"key":return i=>Object.keys(m)[i]??null;case"length":return Object.keys(m).length;default:return k in m?m[k]:undefined}},
set(_,k,v){m[k]=String(v);persist&&sync();return true},deleteProperty(_,k){delete m[k];persist&&sync();return true},has(_,k){return k in m},ownKeys(){return Object.keys(m)},
getOwnPropertyDescriptor(_,k){return k in m?{value:m[k],enumerable:true,configurable:true,writable:true}:undefined}});
const def=(o,k,d)=>{try{Object.defineProperty(o,k,{configurable:true,...d})}catch(e){}};
def(window,"localStorage",{get:()=>L});const L=mk(ls,true),SS=mk({},false);def(window,"sessionStorage",{get:()=>SS});
def(document,"cookie",{get:()=>Object.entries(ck).map(([k,v])=>k+"="+v).join("; "),set(s){const[p]=String(s).split(";"),i=p.indexOf("=");if(i<0)return;
const k=p.slice(0,i).trim(),v=p.slice(i+1).trim();/max-age=0|expires=\\w+, \\d+ \\w+ 1970/i.test(s)?delete ck[k]:ck[k]=v;sync()}});
})()</script>"""


def _store_path(scope: str) -> Path:
    from . import config
    return config.DATA_DIR / "artifact_store" / (hashlib.sha1(scope.encode()).hexdigest() + ".json")


def store_get(scope: str) -> dict:
    try:
        return json.loads(_store_path(scope).read_text())
    except (OSError, ValueError):
        return {}


def store_put(scope: str, data: dict) -> None:
    p = _store_path(scope)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"ls": {str(k): str(v) for k, v in (data.get("ls") or {}).items()},
                             "ck": {str(k): str(v) for k, v in (data.get("ck") or {}).items()}}))


def with_shim(html: bytes, scope: str) -> bytes:
    snap = json.dumps(store_get(scope)).replace("<", "\\u003c")
    tag = f"<script>window.__DESK_STORE={snap}</script>{_SHIM}".encode()
    m = re.search(rb"<head[^>]*>", html, re.I) or re.search(rb"<html[^>]*>", html, re.I) or re.search(rb"<!doctype[^>]*>", html, re.I)
    i = m.end() if m else 0
    return html[:i] + tag + html[i:]
