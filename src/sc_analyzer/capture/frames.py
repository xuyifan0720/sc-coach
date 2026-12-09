"""The engine pass, without the engine: what render.py does at each game loop.

Standard library only, so tests drive `play` with a fake controller. render.py (in the engine's
own environment) supplies the real controller and the protobuf and image code.

One forward pass visits the moments in loop order (camera, one step, screenshot, every unit)
and, when recording, observes every `sample_loops` in between and to the end of the game. Every
observation goes to the recorder at its actual loop.
"""

import hashlib
import json
import struct
import time

GROUP_RADIUS = 8.0  # map units: about one screen's height is 25
PROGRESS_LOOPS = 224  # a progress line every 10 s of game time
# The engine can answer a long step before it has played all of it (seen rendering on a CPU:
# a step of 1679 loops answered at 359), so the pass watches until it gets there.
SETTLE_POLL_S = 0.05
SETTLE_STALL_S = 30.0  # no progress at all for this long: the engine is stuck
# raw.proto's CloakState. render.py checks these against the installed protocol.
CLOAK_NAMES = {0: "CloakedUnknown", 1: "Cloaked", 2: "CloakedDetected", 3: "NotCloaked", 4: "CloakedAllied"}
# Optional fields of a raw unit, written only when the engine reports them.
UNIT_FIELDS = (
    ("hp", "health"), ("hp_max", "health_max"), ("shield", "shield"), ("shield_max", "shield_max"),
    ("energy", "energy"), ("energy_max", "energy_max"), ("build_progress", "build_progress"),
)  # fmt: skip
PASSENGER_FIELDS = UNIT_FIELDS[:6]
FLAGS = (("burrowed", "is_burrowed"), ("flying", "is_flying"), ("hallucination", "is_hallucination"))


class ReplayMismatch(RuntimeError):
    pass


def verified_replay(path, expected_id):
    """The replay's bytes, read once, if they are the file the caller identified (its SHA-256)."""
    with open(path, "rb") as f:
        data = f.read()
    if hashlib.sha256(data).hexdigest() != expected_id:
        raise ReplayMismatch(f"{path} changed since it was read; call again")
    return data


def f32(value):
    """A float32 from the engine as the shortest float that is still exactly that float32."""
    packed = struct.pack("<f", value)
    for digits in range(6, 10):
        short = float(f"{value:.{digits}g}")
        if struct.pack("<f", short) == packed:
            return short
    return value


def unit_id(tag):
    """API tags are (1 << 32) | the tracker events' unit id."""
    return tag & 0xFFFFFFFF


def has_xy(unit):
    return unit.HasField("pos") and unit.pos.HasField("x") and unit.pos.HasField("y")


def unit_lines(unit, names):
    """The unit's row, then one per passenger. Only fields the engine reported are written."""
    row = {"id": unit_id(unit.tag), "owner": unit.owner, "type": names.get(unit.unit_type, str(unit.unit_type))}
    if has_xy(unit):
        row["x"], row["y"] = f32(unit.pos.x), f32(unit.pos.y)
        if unit.pos.HasField("z"):
            row["z"] = f32(unit.pos.z)
    for key, field in UNIT_FIELDS:
        if unit.HasField(field):
            row[key] = f32(getattr(unit, field))
    if unit.HasField("cloak"):
        row["cloak"] = CLOAK_NAMES.get(unit.cloak, str(unit.cloak))
    for key, field in FLAGS:
        if unit.HasField(field):
            row[key] = getattr(unit, field)
    rows = [row]
    for p in unit.passengers:
        cargo = {"id": unit_id(p.tag), "owner": unit.owner, "type": names.get(p.unit_type, str(p.unit_type)), "in": row["id"]}
        for key, field in PASSENGER_FIELDS:
            if p.HasField(field):
                cargo[key] = f32(getattr(p, field))
        rows.append(cargo)
    return rows


def player_rows(observation, players, names):
    return [row for u in observation.raw_data.units if u.owner in players for row in unit_lines(u, names)]


def densest(points):
    """Center of the biggest group of (x, y): the point with the most others within GROUP_RADIUS,
    averaged with them. Returns (center, size), or (None, 0) without points."""
    def near(p):
        return [q for q in points if (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2 <= GROUP_RADIUS ** 2]

    if not points:
        return None, 0
    group = near(max(points, key=lambda p: len(near(p))))
    return (sum(q[0] for q in group) / len(group), sum(q[1] for q in group) / len(group)), len(group)


def camera_center(observation, players, army_types, middle):
    """The biggest army group of the players, else of all their units, else the map's middle."""
    units = [u for u in observation.raw_data.units if u.owner in players and has_xy(u)]
    army = [(u.pos.x, u.pos.y) for u in units if u.unit_type in army_types]
    center, group = densest(army or [(u.pos.x, u.pos.y) for u in units])
    return (center or middle), group


def write_units(path, rows):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.writelines(json.dumps(row, separators=(",", ":")) + "\n" for row in rows)


def play(controller, moments, *, players, names, army_types, middle, last, duration_loops,
         move_camera, save_images, ended, log, recorder=None, sample_loops=None):
    """One forward pass. `moments`: [{"index", "loop", "center", "distance", "units", ...}];
    `last`: the last loop a moment may be shown at (stepping past the end ends the replay).
    With a recorder, observes every `sample_loops` and plays to the end of the game.
    Returns {index: {"loop", "center", "group"}} for the moments shown."""
    order = sorted(moments, key=lambda m: m["loop"])
    response = controller.observe()
    loop = response.observation.game_loop
    if order and last - loop < len(order):
        raise RuntimeError(f"Only {last - loop} game loops left for {len(order)} moments")
    pass_ = _Pass(controller, players, names, recorder, duration_loops, sample_loops, log, ended)
    pass_.seen(response)
    shown = {}
    for k, m in enumerate(order):
        target = min(m["loop"], last - (len(order) - k))  # room for each later camera step
        response = pass_.advance_to(target)  # the current frame if it's already there
        observation = response.observation
        if m["center"] is not None:
            center, group = tuple(m["center"]), 0
        else:
            center, group = camera_center(observation, players, army_types, middle)
        move_camera(center, m["distance"])
        response = pass_.step(1)  # the camera moves on the next game loop
        observation = response.observation
        save_images(observation, m)
        write_units(m["units"], player_rows(observation, players, names))
        shown[m["index"]] = {"loop": observation.game_loop, "center": [round(c, 1) for c in center], "group": group}
        log({"stage": "shot", "index": m["index"], **shown[m["index"]]})
    if recorder is not None:
        while not ended(response):
            response = pass_.step(sample_loops)
    return shown


class _Pass:
    def __init__(self, controller, players, names, recorder, duration_loops, sample_loops, log, ended, sleep=time.sleep):
        self.controller = controller
        self.ended = ended
        self.sleep = sleep
        self.players = players
        self.names = names
        self.recorder = recorder
        self.limit = duration_loops + 2 * (sample_loops or 1)
        self.sample_loops = sample_loops
        self.log = log
        self.loop = None
        self.response = None
        self.reported = -PROGRESS_LOOPS
        self.started = time.perf_counter()

    def seen(self, response):
        loop = response.observation.game_loop
        if self.loop is not None and loop <= self.loop:
            raise RuntimeError(f"The replay stopped advancing at loop {loop} (after {self.loop})")
        if loop > self.limit:
            raise RuntimeError(f"Loop {loop} is past the end of the game")
        self.loop, self.response = loop, response
        if self.recorder is not None:
            self.recorder.observe(loop, player_rows(response.observation, self.players, self.names))
        if loop - self.reported >= PROGRESS_LOOPS:
            self.reported = loop
            self.log({"stage": "progress", "loop": loop, "s": round(time.perf_counter() - self.started, 1)})

    def step(self, loops):
        """Play `loops` more and observe there (not before: see SETTLE_POLL_S)."""
        expected = self.loop + loops
        self.controller.step(loops)
        response = self.controller.observe()
        last, still = response.observation.game_loop, time.monotonic()
        while response.observation.game_loop < expected and not self.ended(response):
            if time.monotonic() - still > SETTLE_STALL_S:
                raise RuntimeError(f"The engine stopped at loop {response.observation.game_loop} on its way to {expected}")
            self.sleep(SETTLE_POLL_S)
            response = self.controller.observe()
            if response.observation.game_loop != last:
                last, still = response.observation.game_loop, time.monotonic()
        self.seen(response)
        return self.response

    def advance_to(self, target):
        while self.loop < target:
            gap = target - self.loop
            self.step(min(gap, self.sample_loops) if self.recorder is not None else gap)
        return self.response
