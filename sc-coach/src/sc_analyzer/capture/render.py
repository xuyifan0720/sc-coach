"""Play a replay through the SC2 API: record every unit's state, and render moments.

Usage: render.py <replay> <request.json>, with SC2PATH set to the StarCraft II folder. SC2 draws
with Direct3D, so this runs in a desktop session (not as a service).

The request is {"replay_id": sha256 of the replay file, "players": [{"pid", "name"}],
"record": {"folder", "token", "sample_loops", "keyframe_loops", "lock"} or null,
"moments": [{"loop", "center": [x, y] or null, "distance", "screenshot", "minimap", "units"}]}.
One forward pass (frames.play) shows each moment: the camera goes to its center (without one,
to the biggest group of army units; a larger distance zooms out, 34 is SC2's own camera), and
the game view, the minimap and every unit's state are saved. With "record", it first plays the
whole game without rendering (each rendered observation costs seconds), observing every
sample_loops, and writes a recording (recorder.py) while holding the replay's lock file; if
another process holds it, or a recording already exists, it doesn't record. Moments are then
rendered in a second session. Progress goes to stdout as JSON lines.

Runs in the capture engine's environment (requirements.txt) and imports nothing from sc_analyzer.
"""

import json
from pathlib import Path
import sys
from time import perf_counter

from PIL import Image, ImageEnhance
from pysc2.lib import protocol
from s2clientprotocol import common_pb2 as common_pb
from s2clientprotocol import raw_pb2 as raw_pb
from s2clientprotocol import sc2api_pb2 as sc_pb

sys.path.insert(0, str(Path(__file__).resolve().parent))  # the siblings, also under an embedded Python
import frames  # noqa: E402
from engine import OBSERVER, open_replay  # noqa: E402
from locks import file_lock  # noqa: E402
from recorder import Recorder, check_manifest  # noqa: E402

RESOLUTION = (1280, 720)
MINIMAP_RESOLUTION = (256, 256)
MINIMAP_ZOOM = 2
STRUCTURE = 8  # data_pb2.Attribute.Structure
WORKERS = {"SCV", "Probe", "Drone", "MULE"}


def log(stage):
    print(json.dumps(stage), flush=True)


def render(replay_path, request_path):
    request = json.loads(request_path.read_text(encoding="utf-8"))
    for value, name in frames.CLOAK_NAMES.items():
        assert raw_pb.CloakState.Name(value) == name, f"CloakState {value} is {raw_pb.CloakState.Name(value)}"
    data = frames.verified_replay(replay_path, request["replay_id"])
    record = request.get("record")
    if record is None:
        run(data, request, None)
        return
    with file_lock(record["lock"], blocking=False) as acquired:
        if not acquired:
            log({"stage": "recording_elsewhere"})
        elif _recorded(Path(record["folder"]), request["replay_id"]):
            log({"stage": "recording_exists"})
        else:
            # Raw data only: with rendering on, every observation draws an image (seconds each).
            run(data, {**request, "moments": []}, record)
    if request["moments"]:
        run(data, request, None)


def run(data, request, record):
    started_at = perf_counter()
    moments = [{**m, "index": i} for i, m in enumerate(request["moments"])]
    players = {p["pid"] for p in request["players"]}
    options = sc_pb.InterfaceOptions(raw=True, show_cloaked=True, show_burrowed_shadows=True)
    if moments:
        options.render.CopyFrom(sc_pb.SpatialCameraSetup(
            resolution=common_pb.Size2DI(x=RESOLUTION[0], y=RESOLUTION[1]),
            minimap_resolution=common_pb.Size2DI(x=MINIMAP_RESOLUTION[0], y=MINIMAP_RESOLUTION[1]),
        ))
    with open_replay(data, options, want_rgb=bool(moments), observed_player_id=OBSERVER,
                     minimize=record is not None and not moments, window_size=RESOLUTION) as (controller, info, ping):
        log({"stage": "replay_started", "moments": len(moments), "recording": record is not None,
             "loops": info.game_duration_loops})
        data_units = controller.data_raw().units
        names = {u.unit_id: u.name for u in data_units if u.name}
        army_types = {u.unit_id for u in data_units if STRUCTURE not in u.attributes and u.name not in WORKERS}
        area = controller.game_info().start_raw.playable_area
        middle = ((area.p0.x + area.p1.x) / 2, (area.p0.y + area.p1.y) / 2)
        duration = info.game_duration_loops
        recorder = None
        if record is not None:
            recorder = Recorder(record["folder"], record["token"], record["sample_loops"], record["keyframe_loops"], {
                "replay_id": request["replay_id"], "base_build": ping.base_build, "duration_loops": duration,
                "players": request["players"],
            })

        def move_camera(center, distance):
            move = sc_pb.ActionObserverCameraMove(world_pos=common_pb.Point2D(x=center[0], y=center[1]), distance=distance)
            controller.observer_act(sc_pb.ObserverAction(camera_move=move))

        def ended(response):
            return bool(response.player_result) or controller.status == protocol.Status.ended

        try:
            frames.play(
                controller, moments, players=players, names=names, army_types=army_types, middle=middle,
                last=duration - 2, duration_loops=duration, move_camera=move_camera, save_images=save_images,
                ended=ended, log=log, recorder=recorder, sample_loops=record and record["sample_loops"],
            )
            if recorder is not None:
                manifest = recorder.finish(duration - record["sample_loops"], players)
                log({"stage": "recorded", "manifest": str(manifest), "last_loop": recorder.last_loop})
        finally:
            if recorder is not None:
                recorder.close()
        log({"stage": "render_complete", "map": info.map_name, "moments": len(moments),
             "wall_seconds": round(perf_counter() - started_at, 2)})


def _recorded(folder, replay_id):
    """A recording the server accepts (the reader uses the same check_manifest)."""
    try:
        check_manifest(json.loads((folder / "manifest.json").read_text(encoding="utf-8")), replay_id)
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def save_images(observation, moment):
    if not observation.HasField("render_data"):
        raise RuntimeError("StarCraft II returned no rendered image")
    brighten(image(observation.render_data.map)).save(moment["screenshot"])
    minimap = image(observation.render_data.minimap)
    minimap.resize((minimap.width * MINIMAP_ZOOM, minimap.height * MINIMAP_ZOOM),
                   Image.Resampling.LANCZOS).save(moment["minimap"])


def image(data):
    return Image.frombytes("RGB", (data.size.x, data.size.y), data.data)


def brighten(picture):
    """Maps are often dark: lift the shadows, keep the highlights, and add a little colour."""
    lifted = picture.point(lambda v: min(255, round(v + 1.6 * v * (1 - v / 255) ** 2)))
    return ImageEnhance.Color(lifted).enhance(1.25)


if __name__ == "__main__":
    render(Path(sys.argv[1]), Path(sys.argv[2]))
