# /// script
# requires-python = ">=3.12"
# dependencies = ["platformdirs==4.14.5"]
# ///
"""PreToolUse hook: let Claude open view_replay's screenshots without a permission prompt.

Plugins can't add permission rules, so this approves Read calls for .png files inside
the screenshot folder and stays silent on everything else (the usual prompt applies).
Runs through uv without needing the MCP server's environment to exist first.
"""

import json
import sys
from pathlib import Path

from platformdirs import user_cache_path

SHOTS_DIR = user_cache_path("sc_analyzer", appauthor=False) / "shots"


def allowed(path: str) -> bool:
    try:
        real = Path(path).expanduser().resolve()
        root = SHOTS_DIR.resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return real.suffix.lower() == ".png" and real.is_relative_to(root)


def main() -> None:
    event = json.load(sys.stdin)
    path = (event.get("tool_input") or {}).get("file_path")
    if event.get("tool_name") == "Read" and isinstance(path, str) and allowed(path):
        decision = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": "A screenshot saved by view_replay",
        }
        print(json.dumps({"hookSpecificOutput": decision}))


if __name__ == "__main__":
    main()
