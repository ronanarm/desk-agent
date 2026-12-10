"""Claude Code PreToolUse hook: `python guard_hook.py <data-dir> [managed-dir...] < hook.json`.
Prints a permissionDecision for blocked/asked actions and nothing otherwise. Fails open: any internal
error lets the tool run and is logged to <data-dir>/guard.log."""
import importlib.util
import json
import sys
import time
from pathlib import Path


def main(argv: list[str]) -> int:
    try:
        spec = importlib.util.spec_from_file_location("desk_guard", Path(__file__).with_name("guard.py"))
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        guard.configure(argv)
        out = guard.hook(json.load(sys.stdin))
    except Exception as exc:  # noqa: BLE001
        try:
            with (Path(argv[0]) / "guard.log").open("a") as f:
                f.write(json.dumps({"ts": round(time.time(), 1), "decision": "error", "reason": f"{type(exc).__name__}: {exc}"}) + "\n")
        except Exception:  # noqa: BLE001
            pass
        return 0
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
