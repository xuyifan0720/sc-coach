"""Start a replay's own StarCraft II engine through the SC2 API (render.py's shared part).

`open_replay` starts Versions\\Base<build> for the replay's build (SC2PATH is the StarCraft II
folder; on Linux, set SC2_WINE to the wine binary to run the Windows game under Wine) and plays
the replay in it with fog off. Replays are watched as an observer (OBSERVER), so every unit of
both players is reported, cloaked and burrowed ones included. Unit ids are API tags:
(1 << 32) | sc2reader's unit_id, so `tag & 0xFFFFFFFF` joins them with tracker events.

Runs in its own Python 3.12 environment with PySC2 (requirements.txt), so it imports nothing
from sc_analyzer.
"""

from contextlib import contextmanager, nullcontext
import io
import json
import os
import threading

from absl import flags
import mpyq
from pysc2 import run_configs
from pysc2.lib import sc_process
from pysc2.run_configs import lib as run_configs_lib
from pysc2.run_configs import platforms
from s2clientprotocol import sc2api_pb2 as sc_pb

# Watching as player 1, even with fog off, the API leaves out player 2's cloaked units that
# player 1 can't see (and, without show_cloaked, which ones varies between runs). As an
# observer, every unit is visible, and cloaked ones are CloakedAllied.
OBSERVER = 0
WINDOW_CHECK_SECONDS = 2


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


def _minimize_engine_window(pid):
    """Ask Windows to minimize the replay engine's visible windows without taking focus."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    requested = False

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        nonlocal requested
        window = wintypes.HWND(hwnd)  # keep the full handle on 64-bit Windows
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(window) and not user32.IsIconic(window):
            if user32.ShowWindowAsync(window, 7):  # SW_SHOWMINNOACTIVE
                requested = True
        return True

    user32.EnumWindows(visit, 0)
    return requested


@contextmanager
def _keep_engine_minimized(process):
    """Recheck the current windows, including ones SC2 restores or recreates."""
    stopped = threading.Event()

    def watch():
        while not stopped.wait(WINDOW_CHECK_SECONDS):
            pid = process.pid  # PySC2 returns None after its child exits
            if pid is None:
                return
            if _minimize_engine_window(pid):
                print(json.dumps({"stage": "recording_window", "minimize_requested": True}), flush=True)

    requested = _minimize_engine_window(process.pid)
    print(json.dumps({"stage": "recording_window", "minimize_requested": requested}), flush=True)
    watcher = threading.Thread(target=watch, name="SC2 recording window", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        stopped.set()
        watcher.join()


@contextmanager
def open_replay(raw, options, want_rgb=False, observed_player_id=OBSERVER, *, minimize=False, **start_args):
    """Start the replay's own engine and play the replay (its bytes) in it, fog off.
    Yields (controller, info, ping)."""
    if not flags.FLAGS.is_parsed():
        flags.FLAGS(["sc2_worker"])  # PySC2 reads absl flags
    version = replay_version(raw)
    config = Wine() if os.environ.get("SC2_WINE") else run_configs.get(version="latest")
    config.version = version  # starts Versions\Base<build>: the replay's own engine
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
    process = config.start(want_rgb=want_rgb, timeout_seconds=timeout, verbose=True, **start_args)
    with process as controller:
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
        # SC2 can restore its window during startup and while the replay is running.
        guard_window = minimize and os.name == "nt" and not flags.FLAGS.sc2_port
        with _keep_engine_minimized(process) if guard_window else nullcontext():
            yield controller, info, ping
