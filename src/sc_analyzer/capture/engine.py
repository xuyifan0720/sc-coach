"""Re-simulate one replay through the SC2 API and write every unit's state every 112 loops (5 s).

Usage: engine.py <replay> <output.jsonl>, with SC2PATH set to the StarCraft II folder. On Linux,
set SC2_WINE to the wine binary to run the Windows game under Wine.

Runs in its own Python 3.12 environment with PySC2 (requirements.txt), so it imports nothing
from sc_analyzer. The output's first line describes the capture, including `unit_types`
(type id -> name, from this build's game data). Each further line is one moment:
{"loop", "units": [{"id", "owner", "type", "position": [x, y, z], "hp", "shield", "energy",
"build_progress", "cloaked", "burrowed"}]}. The replay is watched as an observer, so every unit
is reported, cloaked and burrowed ones included. Unit ids are API tags: (1 << 32) | sc2reader's
unit_id, so `id & 0xFFFFFFFF` joins them with tracker events.
"""

from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import sys
from time import perf_counter

from absl import flags
import mpyq
from pysc2 import run_configs
from pysc2.lib import protocol, sc_process
from pysc2.run_configs import lib as run_configs_lib
from pysc2.run_configs import platforms
from s2clientprotocol import raw_pb2 as raw_pb
from s2clientprotocol import sc2api_pb2 as sc_pb

STEP_LOOPS = 112
# Watching as player 1, even with fog off, the API leaves out player 2's cloaked units that
# player 1 can't see (and, without show_cloaked, which ones varies between runs). As an
# observer, every unit is visible, and cloaked ones are CloakedAllied.
OBSERVER = 0
CLOAKED = {raw_pb.Cloaked, raw_pb.CloakedDetected, raw_pb.CloakedAllied}


def replay_version(replay_data):
    """The engine build and data version a replay needs. This is pysc2.lib.replay's
    get_replay_version: PySC2's Linux wheel also ships a pysc2/lib/replay/ package, which hides it."""
    archive = mpyq.MPQArchive(io.BytesIO(replay_data)).extract()
    metadata = json.loads(archive[b"replay.gamemetadata.json"].decode("utf-8"))
    return run_configs_lib.Version(
        game_version=".".join(metadata["GameVersion"].split(".")[:-1]),
        build_version=int(metadata["BaseBuild"][4:]),
        data_version=metadata.get("DataVersion"),
        binary=None,
    )


def windows_path(path):
    """A Linux path as Wine's Z: drive shows it to Windows programs."""
    return "Z:" + path.replace("/", "\\")


class WineProcess(sc_process.StarcraftProcess):
    def _check_exists(self, exec_path):
        if not os.path.isfile(exec_path):  # Wine doesn't need the executable bit, which S3 copies lack
            raise RuntimeError(f"No SC2 engine at {exec_path}")

    def _launch(self, run_config, args, **kwargs):
        exe, *rest = args
        rest = [windows_path(arg) if arg.startswith("/") else arg for arg in rest]  # -dataDir, -tempDir
        return super()._launch(run_config, [os.environ["SC2_WINE"], exe, *rest], **kwargs)


class Wine(platforms.LocalBase):
    """SC2_x64.exe under Wine on Linux. PySC2's Linux config expects Blizzard's Linux build,
    which stops at 4.10."""

    def __init__(self, version=None):
        super().__init__(os.environ["SC2PATH"], "SC2_x64.exe", version=version, cwd="Support64")

    def start(self, want_rgb=True, window_size=(640, 480), **kwargs):
        # PySC2 asks for a window only off Linux; without one SC2 may try full screen.
        width, height = window_size
        kwargs["extra_args"] = ["-displayMode", "0", "-windowwidth", str(width), "-windowheight", str(height),
                                *kwargs.get("extra_args", [])]  # fmt: skip
        exec_path = os.path.join(self.data_dir, f"Versions/Base{self.version.build_version:05d}", self._exec_name)
        return WineProcess(self, exec_path=exec_path, version=self.version, window_size=window_size, **kwargs)


@contextmanager
def open_replay(replay_path, options, want_rgb=False, observed_player_id=1, **start_args):
    """Start the replay's own engine and play the replay in it, fog off. Yields (controller, info, ping)."""
    if not flags.FLAGS.is_parsed():
        flags.FLAGS(["sc2_worker"])  # PySC2 reads absl flags
    version = replay_version(replay_path.read_bytes())
    config = Wine() if os.environ.get("SC2_WINE") else run_configs.get(version="latest")
    config.version = version  # starts Versions\Base<build>: the replay's own engine
    raw = config.replay_data(str(replay_path))
    start = sc_pb.RequestStartReplay(
        replay_data=raw,
        options=options,
        observed_player_id=observed_player_id,
        disable_fog=True,
        realtime=False,
    )
    print(json.dumps({"stage": "launching_engine", "replay_build": version.build_version,
                      "data_version": version.data_version, "input_bytes": len(raw)}), flush=True)
    # Each API request's limit. SC2_TIMEOUT raises it where the game loads slowly.
    timeout = int(os.environ.get("SC2_TIMEOUT", 60))
    with config.start(want_rgb=want_rgb, timeout_seconds=timeout, verbose=True, **start_args) as controller:
        ping = controller.ping()
        print(json.dumps({"stage": "engine_ready", "base_build": ping.base_build,
                          "game_version": ping.game_version}), flush=True)
        if ping.base_build != version.build_version:
            raise RuntimeError(f"Engine build {ping.base_build} differs from replay build")
        info = controller.replay_info(raw)
        print(json.dumps({"stage": "replay_info", "map": info.map_name,
                          "loops": info.game_duration_loops, "map_path": info.local_map_path}), flush=True)
        if info.local_map_path:
            try:
                start.map_data = config.map_data(info.local_map_path, len(info.player_info))
            except (OSError, ValueError):
                pass
        controller.start_replay(start)
        yield controller, info, ping


def capture(replay_path, output_path):
    """Write the replay's unit states to output_path as JSON lines, printing progress."""
    started_at = perf_counter()
    options = sc_pb.InterfaceOptions(raw=True, score=True, show_cloaked=True, show_burrowed_shadows=True)
    with open_replay(replay_path, options, observed_player_id=OBSERVER) as (controller, info, ping):
        print(json.dumps({"stage": "replay_started", "interval_loops": STEP_LOOPS}), flush=True)
        unit_types = {unit.unit_id: unit.name for unit in controller.data_raw().units if unit.name}

        temp = output_path.with_suffix(".partial")
        samples = 0
        last_loop = -1
        owners = set()
        peak_units = 0
        tracked_positions = {}
        moved = False
        elapsed_limit = info.game_duration_loops + 2 * STEP_LOOPS
        with temp.open("w", encoding="utf-8", newline="\n") as output:
            output.write(json.dumps({"map": info.map_name, "engine_build": ping.base_build,
                                     "replay_loops": info.game_duration_loops, "step_loops": STEP_LOOPS,
                                     "observed_player_id": OBSERVER, "fog_disabled": True,
                                     "unit_types": unit_types}) + "\n")
            while True:
                response = controller.observe()
                observation = response.observation
                loop = observation.game_loop
                units = []
                for unit in observation.raw_data.units:
                    if unit.owner not in (1, 2):
                        continue
                    owners.add(unit.owner)
                    position = (unit.pos.x, unit.pos.y, unit.pos.z)
                    previous = tracked_positions.get(unit.tag)
                    if previous is not None and position != previous:
                        moved = True
                    tracked_positions[unit.tag] = position
                    units.append({"id": str(unit.tag), "owner": unit.owner, "type": unit.unit_type,
                                  "position": position, "hp": unit.health, "shield": unit.shield,
                                  "energy": unit.energy, "build_progress": unit.build_progress,
                                  "cloaked": unit.cloak in CLOAKED, "burrowed": unit.is_burrowed})
                output.write(json.dumps({"loop": loop, "units": units}, separators=(",", ":")) + "\n")
                samples += 1
                peak_units = max(peak_units, len(units))
                if response.player_result or controller.status == protocol.Status.ended:
                    last_loop = loop
                    break
                if loop <= last_loop or loop > elapsed_limit:
                    raise RuntimeError(f"Replay loop failed validation at {loop} after {last_loop}")
                last_loop = loop
                controller.step(STEP_LOOPS)

        if not moved or owners != {1, 2} or last_loop < info.game_duration_loops - 2 * STEP_LOOPS:
            raise RuntimeError(f"Replay capture incomplete: moved={moved}, owners={sorted(owners)}, last_loop={last_loop}")
        temp.replace(output_path)
        print(json.dumps({"stage": "replay_complete", "map": info.map_name,
                          "game_version": ping.game_version, "engine_build": ping.base_build,
                          "last_game_loop": last_loop, "sample_count": samples, "peak_units": peak_units,
                          "players_observed": sorted(owners), "unit_movement_observed": moved,
                          "wall_seconds": round(perf_counter() - started_at, 2),
                          "output_bytes": output_path.stat().st_size, "output": str(output_path)}), flush=True)


if __name__ == "__main__":
    capture(Path(sys.argv[1]), Path(sys.argv[2]))
