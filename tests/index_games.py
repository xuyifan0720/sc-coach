"""Made-up games for tests of the replay index's queries."""

from datetime import UTC, datetime

from sc_analyzer.builds import Step
from sc_analyzer.index import (
    BuildRow,
    FightRow,
    FightSideRow,
    FileStamp,
    HarassRow,
    IndexedGame,
    MinuteRow,
    PlayerRow,
    ReplayIndex,
    TimingRow,
    UnitsMadeRow,
)
from sc_analyzer.index.builds import encode_steps

ME = "1-S2-1-1111111"
OTHER = "1-S2-1-2222222"


def add_game(
    index: ReplayIndex,
    name: str,
    when: str,  # UTC, 'YYYY-MM-DD HH:MM'
    *,
    my_race: str = "Protoss",
    their_race: str = "Zerg",
    result: str = "Win",
    opponent: tuple[str, str] = ("Them", OTHER),  # name, handle
    category: str = "Ladder",
    map: str = "Blackrock LE",
    length: int = 600,
    third: int | None = None,  # my third base, seconds
    their_third: int | None = None,
    workers_at_6: int | None = None,
    mmr: int | None = 4600,
    stalkers: tuple[tuple[int, int], ...] = (),  # (minute, how many I made in it)
    fights: tuple[tuple[int, int, int], ...] = (),  # (start seconds, value I lost, value they lost), in time order
    harassed: tuple[tuple[int, int], ...] = (),  # (start seconds, workers I lost)
    me: tuple[str, str] = ("Me", ME),  # name, handle of pid 1
    baseline: bool = False,
    version: str = "5.0.17.98310",
    steps: tuple[tuple[Step, ...], tuple[Step, ...]] = ((), ()),  # my build, the opponent's
) -> str:
    """Index a game the user (pid 1) played. Returns the path of its replay file."""
    timings = [TimingRow(pid, "base_3", s) for pid, s in ((1, third), (2, their_third)) if s is not None]
    minutes = [MinuteRow(1, 6, workers_at_6, 60.0, 70, 500, 100, 50, 1500, 600, 0, 0)] if workers_at_6 else []
    game = IndexedGame(
        replay_id=name.ljust(64, "0"),
        played_at=datetime.strptime(when, "%Y-%m-%d %H:%M").replace(tzinfo=UTC),
        map=map,
        length_seconds=length,
        game_version=version,
        category=category,
        players=(
            PlayerRow(1, me[0], "CLAN", me[1], my_race, result, mmr),
            PlayerRow(2, opponent[0], "", opponent[1], their_race, {"Win": "Loss", "Loss": "Win"}[result], None),
        ),
        timings=tuple(timings),
        minutes=tuple(minutes),
        units_made=tuple(UnitsMadeRow(1, minute, "Stalker", count) for minute, count in stalkers),
        fights=tuple(FightRow(n, start, start + 20, "army fight") for n, (start, _, _) in enumerate(fights, 1)),
        fight_sides=tuple(
            FightSideRow(n, pid, lost, 0, None, None)
            for n, (_, mine, theirs) in enumerate(fights, 1)
            for pid, lost in ((1, mine), (2, theirs))
        ),
        harassment=tuple(HarassRow(n, 1, start, start + 5, workers, None, None) for n, (start, workers) in enumerate(harassed, 1)),
        builds=tuple(BuildRow(pid, encode_steps(s)) for pid, s in enumerate(steps, 1)),
    )
    path = f"/replays/{name}.SC2Replay"
    assert index.add_game(FileStamp(path, 100, 1), game, baseline)
    return path
