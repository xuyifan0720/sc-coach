"""Run the SC2 API engine scripts (capture_replay, and view_replay on Windows) in their own environment."""

from collections.abc import Callable
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from . import deps

ENGINE = Path(__file__).with_name("engine.py")
REQUIREMENTS = Path(__file__).with_name("requirements.txt")
# NumPy 1.26 in the capture dependencies supports Python up to 3.12.
ENGINE_PYTHON = "3.12"
DEFAULT_SC2_DIR = Path(r"C:\Program Files (x86)\StarCraft II")
TIMEOUT_S = 3600
# Bump when engine.py's output changes, so captures made before aren't returned as current ones.
# 2: cloaked and burrowed units, with `cloaked` and `burrowed`.
CAPTURE_VERSION = 2

JsonDict = dict[str, object]


class CaptureError(Exception):
    pass


def installed_builds(sc2_dir: Path) -> list[int]:
    """Builds with an engine in Versions\\Base<build>. Battle.net adds one per patch."""
    names = (exe.parent.name.removeprefix("Base") for exe in sc2_dir.glob("Versions/Base*/SC2_x64.exe"))
    return sorted(int(name) for name in names if name.isdigit())


def find_sc2_dir(env: dict[str, str] | None = None) -> Path | None:
    env = os.environ if env is None else env
    candidates = ([Path(env["SC2PATH"])] if env.get("SC2PATH") else []) + [DEFAULT_SC2_DIR]
    return next((d for d in candidates if installed_builds(d)), None)


def find_uv(env: dict[str, str] | None = None) -> str | None:
    """uv sets UV for the processes it starts, such as this MCP server."""
    env = os.environ if env is None else env
    return env.get("UV") or shutil.which("uv")


def engine_command(uv: str, script: Path, *args: Path) -> list[str]:
    return [
        uv, "run", "--no-project", "--python", ENGINE_PYTHON, "--with-requirements", str(REQUIREMENTS),
        "python", str(script), *map(str, args),
    ]  # fmt: skip


def run_logged(command: list[str], log: Path, env: dict[str, str], timeout: float) -> bool:
    """Run the engine with its output appended to log. A hang is killed with its SC2."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # no console flashing up
    with log.open("a", encoding="utf-8") as out:
        process = subprocess.Popen(command, stdout=out, stderr=subprocess.STDOUT, env=env, creationflags=flags)
        try:
            return process.wait(timeout=timeout) == 0
        except subprocess.TimeoutExpired:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
            else:
                process.kill()
            process.wait()
            out.write(f"\ntimed out after {timeout} s\n")
            return False


class ReplayCapturer:
    """Re-simulates replays through the SC2 API. Each replay is captured once."""

    def __init__(
        self,
        sc2_dir: Path,
        out_dir: Path,
        uv: str,
        fetch: Callable[[Path], list[str]] | None = None,  # caches the replay's map and mods
        run: Callable[[list[str], Path, dict[str, str], float], bool] = run_logged,
        timeout: float = TIMEOUT_S,
        *,
        cache_dir: Path | None = None,
    ) -> None:
        self._sc2_dir = sc2_dir
        self._out_dir = out_dir
        self._uv = uv
        self._fetch = fetch or (lambda replay: deps.fetch_dependencies(deps.cache_handles(replay), cache=cache_dir))
        self._run = run
        self._timeout = timeout

    def run_engine(self, script: Path, replay: Path, base_build: int, log: Path, *args: Path) -> bool:
        """Fetch the replay's map and mods, then run `script replay *args` with its output in log."""
        builds = installed_builds(self._sc2_dir)
        if base_build not in builds:
            raise CaptureError(
                f"This replay needs StarCraft II build {base_build}, and this computer has "
                f"{', '.join(map(str, builds)) or 'none'}. Opening the replay in StarCraft II "
                "normally makes Battle.net download its build."
            )
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("\n".join(self._fetch(replay)) + "\n", encoding="utf-8")
        env = {**os.environ, "SC2PATH": str(self._sc2_dir)}
        return self._run(engine_command(self._uv, script, replay, *args), log, env, self._timeout)

    def capture(self, replay: Path, replay_id: str, base_build: int) -> JsonDict:
        stem = f"{replay_id[:16]}.v{CAPTURE_VERSION}"
        output = self._out_dir / f"{stem}.game-state.jsonl"
        summary_path = self._out_dir / f"{stem}.summary.json"
        log = self._out_dir / f"{stem}.log"
        if output.is_file() and summary_path.is_file():
            return {**json.loads(summary_path.read_text(encoding="utf-8")), "cached": True}
        ok = self.run_engine(ENGINE, replay, base_build, log, output)
        summary = _completed(log)
        if not ok or summary is None or not output.is_file():
            raise CaptureError(f"The capture failed (log: {log}): {log_tail(log)}")
        summary = {
            "path": str(output),
            "log": str(log),
            "map": summary["map"],
            "game_version": summary["game_version"],
            "game_loops": summary["last_game_loop"],
            "samples": summary["sample_count"],
            "seconds_between_samples": 5,
            "peak_units": summary["peak_units"],
            "capture_seconds": summary["wall_seconds"],
        }
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        return {**summary, "cached": False}


def log_tail(log: Path, lines: int = 5) -> str:
    return " | ".join(log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-lines:])


def _completed(log: Path) -> JsonDict | None:
    """The engine's last progress line, if it says the replay was captured to the end."""
    for line in reversed(log.read_text(encoding="utf-8", errors="replace").splitlines()):
        if line.startswith("{"):
            try:
                stage = json.loads(line)
            except ValueError:
                continue
            return stage if stage.get("stage") == "replay_complete" else None
    return None
