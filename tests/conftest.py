import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

# Isolate every test run: temp data dir, mock executor only, fast scheduler.
_tmp = tempfile.mkdtemp(prefix="desk-test-")
atexit.register(shutil.rmtree, _tmp, ignore_errors=True)
os.environ.update({
    "DESK_DATA_DIR": _tmp, "DESK_WORKDIR_ROOT": f"{_tmp}/work", "DESK_PROJECTS_ROOT": f"{_tmp}/projects", "DESK_BROWSER_PROFILE": f"{_tmp}/browser",
    "DESK_ENABLE_MOCK": "1", "DESK_SCHEDULER_TICK_SECS": "0.2", "DESK_HOST": "127.0.0.1", "DESK_TOKEN": "", "DESK_MAX_PARALLEL": "0",
    "CLAUDE_CLI_PATH": "/nonexistent", "CODEX_CLI_PATH": "/nonexistent", "CODEX_HOME": f"{_tmp}/codex",
    "ANTIGRAVITY_HOME": f"{_tmp}/ag", "CLAUDE_PROJECTS_DIR": f"{_tmp}/claude",
})
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
