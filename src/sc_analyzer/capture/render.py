"""Render moments of a replay through the SC2 API: a screenshot and a minimap per moment.

Usage: render.py <replay> <request.json>, with SC2PATH set to the StarCraft II folder. SC2 draws
with Direct3D, so this runs in a desktop session (not as a service).

The request is a list of {"loop", "center": [x, y] or null, "distance", "screenshot", "minimap"}.
Without a center the camera goes to the biggest group of army units; a larger distance zooms out
(0 or 34 is SC2's own camera). Moments are visited in one forward
pass, and each saved one prints {"stage": "shot", "index", "loop", "center", "group"}.

Runs in the capture engine's environment (requirements.txt) and imports nothing from sc_analyzer.
"""

import json
from pathlib import Path
import sys
from time import perf_counter

from PIL import Image, ImageEnhance
from s2clientprotocol import common_pb2 as common_pb
from s2clientprotocol import sc2api_pb2 as sc_pb

from engine import open_replay

RESOLUTION = (1280, 720)
MINIMAP_RESOLUTION = (256, 256)
MINIMAP_ZOOM = 2
GROUP_RADIUS = 8.0  # map units: about one screen's height is 25
STRUCTURE = 8  # data_pb2.Attribute.Structure
WORKERS = {"SCV", "Probe", "Drone", "MULE"}


def render(replay_path, request_path):
    moments = json.loads(request_path.read_text(encoding="utf-8"))
    started_at = perf_counter()
    options = sc_pb.InterfaceOptions(
        raw=True,
        render=sc_pb.SpatialCameraSetup(
            resolution=common_pb.Size2DI(x=RESOLUTION[0], y=RESOLUTION[1]),
            minimap_resolution=common_pb.Size2DI(x=MINIMAP_RESOLUTION[0], y=MINIMAP_RESOLUTION[1]),
        ),
    )
    with open_replay(replay_path, options, want_rgb=True, window_size=RESOLUTION) as (controller, info, _ping):
        print(json.dumps({"stage": "replay_started", "moments": len(moments)}), flush=True)
        types = {unit.unit_id: unit for unit in controller.data_raw().units}
        area = controller.game_info().start_raw.playable_area
        middle = ((area.p0.x + area.p1.x) / 2, (area.p0.y + area.p1.y) / 2)
        loop = controller.observe().observation.game_loop
        last = info.game_duration_loops - 2  # stepping past the end ends the replay
        for index in sorted(range(len(moments)), key=lambda i: moments[i]["loop"]):
            moment = moments[index]
            target = min(moment["loop"], last)
            if target > loop:
                controller.step(target - loop)
            units = [u for u in controller.observe().observation.raw_data.units if u.owner in (1, 2)]
            group = 0
            if moment["center"] is not None:
                center = tuple(moment["center"])
            else:
                army = [u for u in units if STRUCTURE not in types[u.unit_type].attributes
                        and types[u.unit_type].name not in WORKERS]
                center, group = densest(army or units)
                center = center or middle
            move = sc_pb.ActionObserverCameraMove(world_pos=common_pb.Point2D(x=center[0], y=center[1]),
                                                  distance=moment["distance"])
            controller.observer_act(sc_pb.ObserverAction(camera_move=move))
            controller.step(1)  # the camera moves on the next game loop
            observation = controller.observe().observation
            loop = observation.game_loop
            if not observation.HasField("render_data"):
                raise RuntimeError("StarCraft II returned no rendered image")
            brighten(image(observation.render_data.map)).save(moment["screenshot"])
            minimap = image(observation.render_data.minimap)
            minimap.resize((minimap.width * MINIMAP_ZOOM, minimap.height * MINIMAP_ZOOM),
                           Image.Resampling.LANCZOS).save(moment["minimap"])
            print(json.dumps({"stage": "shot", "index": index, "loop": loop,
                              "center": [round(c, 1) for c in center], "group": group}), flush=True)
        print(json.dumps({"stage": "render_complete", "map": info.map_name, "moments": len(moments),
                          "wall_seconds": round(perf_counter() - started_at, 2)}), flush=True)


def image(data):
    return Image.frombytes("RGB", (data.size.x, data.size.y), data.data)


def brighten(picture):
    """Maps are often dark: lift the shadows, keep the highlights, and add a little colour."""
    lifted = picture.point(lambda v: min(255, round(v + 1.6 * v * (1 - v / 255) ** 2)))
    return ImageEnhance.Color(lifted).enhance(1.25)


def densest(units):
    """Center of the biggest group: the unit with the most others within GROUP_RADIUS, averaged with them."""
    def near(unit):
        return [v for v in units if (v.pos.x - unit.pos.x) ** 2 + (v.pos.y - unit.pos.y) ** 2 <= GROUP_RADIUS ** 2]

    if not units:
        return None, 0
    group = near(max(units, key=lambda u: len(near(u))))
    return (sum(u.pos.x for u in group) / len(group), sum(u.pos.y for u in group) / len(group)), len(group)


if __name__ == "__main__":
    render(Path(sys.argv[1]), Path(sys.argv[2]))
