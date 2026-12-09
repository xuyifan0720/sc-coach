"""Stand-ins for the SC2 API's raw units and controller, for capture/frames.py.

Fields are proto2-like: HasField says whether the engine reported a field.
"""

from dataclasses import dataclass, field
from types import SimpleNamespace


class Proto:
    def __init__(self, **values):
        self.__dict__.update(values)

    def HasField(self, name):  # noqa: N802 - protobuf's name
        return name in self.__dict__


def pos(x=None, y=None, z=None):
    return Proto(**{k: v for k, v in (("x", x), ("y", y), ("z", z)) if v is not None})


def unit(tag, owner, unit_type, x=None, y=None, *, passengers=(), **fields):
    values = dict(fields)
    if x is not None or y is not None:
        values["pos"] = pos(x, y, 10.0 if x is not None and y is not None else None)
    return Proto(tag=(1 << 32) | tag, owner=owner, unit_type=unit_type, passengers=list(passengers), **values)


def passenger(tag, unit_type, **fields):
    return Proto(tag=(1 << 32) | tag, unit_type=unit_type, **fields)


NAMES = {48: "Marine", 54: "Medivac", 74: "Stalker", 18: "CommandCenter", 59: "Nexus", 45: "SCV"}
ARMY_TYPES = {48, 54, 74}


@dataclass
class FakeController:
    """Advances one loop per stepped loop; `units(loop)` gives the raw units then."""

    units: object
    loop: int = 0
    end: int = 1000
    steps: list = field(default_factory=list)
    cameras: list = field(default_factory=list)

    def observe(self):
        observation = SimpleNamespace(game_loop=self.loop, raw_data=SimpleNamespace(units=self.units(self.loop)))
        return SimpleNamespace(observation=observation, player_result=[1] if self.loop >= self.end else [])

    def step(self, loops):
        assert loops > 0, "never a zero or negative step"
        self.steps.append(loops)
        self.loop = min(self.loop + loops, self.end)


def ended(response):
    return bool(response.player_result)


@dataclass
class LaggingController(FakeController):
    """Answers a step before it's played: each observation plays at most `per_observe` more loops."""

    per_observe: int = 100
    pending: int = 0

    def observe(self):
        played = min(self.pending, self.per_observe)
        self.loop, self.pending = min(self.loop + played, self.end), self.pending - played
        return super().observe()

    def step(self, loops):
        assert loops > 0, "never a zero or negative step"
        self.steps.append(loops)
        self.pending += loops
