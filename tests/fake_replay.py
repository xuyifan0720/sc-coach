"""A small hand-built 1v1 replay with known unit and structure counts at known times."""

from sc_analyzer.replay.model import ParsedReplay, ReplayPlayer, StatsSample, UnitRecord

REPLAY_ID = "cd34" * 16
LENGTH_LOOPS = 10771  # 8:01
TERRAN, PROTOSS = 1, 2


def _unit(uid, pid, name, started, finished=None, died=None):
    finished = started if finished is None else finished  # trained units appear when done
    return UnitRecord(uid, pid, ((started, name),), started, finished, died, (50, 50))


def _stats(loop, workers, supply):
    return StatsSample(loop, 50, 0, 600, 0, supply, 31, workers, 100, 0, 0)


UNITS = (
    _unit(1, TERRAN, "CommandCenter", 0),
    _unit(2, TERRAN, "Barracks", 1344, finished=2374),  # 1:00 to 1:46
    _unit(3, TERRAN, "Marine", 2688, died=4032),  # 2:00 to 3:00
    _unit(4, PROTOSS, "Nexus", 0),
    _unit(5, PROTOSS, "Stalker", 6721),  # one loop after 5:00
)

REPLAY = ParsedReplay(
    replay_id=REPLAY_ID,
    map_name="Rainfall LE",
    game_version="5.0.17.98745",
    base_build=98745,
    duration_loops=LENGTH_LOOPS,
    players=(
        ReplayPlayer(TERRAN, "SpeCial", "", "Terran", "Loss", "1-S2-1-2222222", "Red"),
        ReplayPlayer(PROTOSS, "Me", "", "Protoss", "Win", "1-S2-1-1111111", "Blue"),
    ),
    units=UNITS,
    game_type="1v1",
    stats={
        # The game's samples: the first at loop 1, then every 160 loops (here, a few).
        TERRAN: (_stats(1, 12, 12), _stats(2560, 16, 18), _stats(6560, 0, 1)),  # every SCV lost by 5:00
        PROTOSS: (_stats(1, 12, 12), _stats(2560, 16, 17), _stats(6560, 30, 36)),
    },
)


class FakeReplayCache:
    """Gives REPLAY for any path."""

    def get(self, path):
        return REPLAY
