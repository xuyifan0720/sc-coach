# /// script
# requires-python = ">=3.12"
# dependencies = ["platformdirs==4.14.5"]
# ///
"""PreToolUse hook: let Claude open the files view_replay and process_replay save, without a
permission prompt.

Plugins can't add permission rules, so this approves Read calls for screenshots (.png) and unit
files (.jsonl) inside the screenshot and recording folders, and stays silent on everything else
(the usual prompt applies).
Runs through uv without needing the MCP server's environment to exist first.
"""

import json
import sys
from pathlib import Path

from platformdirs import user_cache_path

CACHE_DIR = user_cache_path("sc_analyzer", appauthor=False)
FOLDERS = (CACHE_DIR / "shots", CACHE_DIR / "recordings")
SUFFIXES = {".png", ".jsonl"}


def allowed(path: str) -> bool:
    try:
        real = Path(path).expanduser().resolve()
        roots = [folder.resolve() for folder in FOLDERS]
    except (OSError, RuntimeError, ValueError):
        return False
    return real.suffix.lower() in SUFFIXES and any(real.is_relative_to(root) for root in roots)


def main() -> None:
    event = json.load(sys.stdin)
    path = (event.get("tool_input") or {}).get("file_path")
    if event.get("tool_name") == "Read" and isinstance(path, str) and allowed(path):
        decision = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": "A file saved by view_replay or process_replay",
        }
        print(json.dumps({"hookSpecificOutput": decision}))


if __name__ == "__main__":
    main()
