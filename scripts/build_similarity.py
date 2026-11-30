"""Try the build comparison (sc_analyzer.builds) on your own games.

Usage:
    uv run python scripts/build_similarity.py [--matchup PvZ] [--samples 3] [--cache builds.json]

Reads your games of one matchup from the replay index, takes your build from each
replay, and prints for each patch (patches that `[patches] same` in the config
file puts in one list go together): how the scores spread, the tree of tech paths, and for a few games the closest and
the least alike builds with what differs, to judge by eye.
`--cache` keeps the parsed builds in a file, so a second run doesn't read the replays again.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from dataclasses import asdict
from pathlib import Path

from sc_analyzer.analysis.build_parser import ReplayBuildParser, same_patches
from sc_analyzer.builds import Build, BuildPool, Comparison, Match, Step, read_builds
from sc_analyzer.index import INDEX_DB, GameQuery, ReplayIndex, find_games
from sc_analyzer.replay.gametime import format_clock, seconds_to_loop

WINDOW_S = 6 * 60
RACES = {"P": "Protoss", "T": "Terran", "Z": "Zerg"}


def main() -> None:
    args = _args()
    index = ReplayIndex(INDEX_DB)
    games = {
        g.path: g
        for g in find_games(index, GameQuery(matchups=(args.matchup,), category="all", min_length=WINDOW_S))
    }
    my_handles = {r["handle"] for r in index.query("SELECT handle FROM my_handles")}
    builds = [b for b in _builds(list(games), args.cache) if b.player in my_handles and b.replay in games]
    print(f"{len(builds)} {args.matchup} games of 6:00 or longer")

    # Builds are matched within one patch, or patches the config file says play the same.
    for pool in BuildPool(builds, window_s=WINDOW_S, same_patches=same_patches()).by_patch().values():
        patches = sorted({b.patch for b in pool.builds}, key=lambda p: [int(n) for n in p.split(".")])
        print(f"\n\n{'#' * 100}\nPatch {' and '.join(patches)}: {len(pool.builds)} games\n")
        if len(pool.builds) < 2:
            continue
        _spread(pool)
        min_games = max(3, len(pool.builds) // 40)
        print(f"\nTech paths (branches with {min_games} or more games):")
        for line in pool.tech_trie().lines(min_games=min_games, max_depth=8):
            print("  " + line)

        for build in _samples(pool, args.samples):
            game = games[build.replay]
            print(f"\n{'=' * 100}\n{_title(game)}")
            print("  tech: " + " > ".join(pool.tech_path(build)))
            print("  full: " + " > ".join(pool.full_sequence(build)))
            matches = pool.closest(build)
            for title, shown in (("Closest", matches[:3]), ("Least alike", matches[-3:])):
                print(f"\n  {title}:")
                for m in shown:
                    _show(m, games)


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--matchup", default="PvZ", help="your race first (default PvZ)")
    parser.add_argument("--samples", type=int, default=3, help="how many games of each patch to show matches for")
    parser.add_argument("--cache", type=Path, help="file to keep the parsed builds in")
    return parser.parse_args()


def _builds(paths: list[str], cache: Path | None) -> list[Build]:
    if cache is not None and cache.is_file():
        return [Build(**(b | {"steps": tuple(Step(**s) for s in b["steps"])})) for b in json.loads(cache.read_text())]
    parser = ReplayBuildParser()
    done = 0

    def read(path: Path) -> list[Build]:
        nonlocal done
        done += 1
        if done % 25 == 0 or done == len(paths):
            print(f"\r{done}/{len(paths)} replays", end="", file=sys.stderr, flush=True)
        return parser(path)

    builds = read_builds(map(Path, paths), read, lambda path, e: print(f"\nskipped {path.name}: {e}", file=sys.stderr))
    print(file=sys.stderr)
    if parser.unpriced:
        print(f"no cost known for: {dict(parser.unpriced)}", file=sys.stderr)
    if cache is not None:
        cache.write_text(json.dumps([asdict(b) for b in builds]))
    return builds


def _spread(pool: BuildPool) -> None:
    """How each score spreads over random pairs: a score that is nearly the same for every pair tells nothing."""
    rng = random.Random(0)
    pairs = [rng.sample(pool.builds, 2) for _ in range(2000)]
    matches = [pool.compare(a, b) for a, b in pairs]  # a pool here is one patch group
    print("Scores over 2,000 random pairs (lowest 5%, median, highest 5%):")
    for name, values in (
        ("overall", [m.overall for m in matches]),
        ("full sequence", [m.full.similarity for m in matches]),
        ("tech path", [m.tech.similarity for m in matches]),
        ("spending", [m.spending for m in matches]),
    ):
        cuts = statistics.quantiles(values, n=20)
        print(f"  {name:<14} {cuts[0]:.2f}  {statistics.median(values):.2f}  {cuts[-1]:.2f}")


def _samples(pool: BuildPool, n: int) -> list[Build]:
    """The newest game from each of the most played ways to start (first four tech choices)."""
    by_start: dict[tuple[str, ...], list[Build]] = {}
    for b in pool.builds:  # newest first, as the index gave them
        by_start.setdefault(pool.tech_path(b)[:4], []).append(b)
    common = sorted(by_start.values(), key=len, reverse=True)
    return [group[0] for group in common[:n]]


def _title(game) -> str:
    when = game.played_at.astimezone().strftime("%Y-%m-%d %H:%M")
    length = format_clock(seconds_to_loop(game.length_seconds))
    return f"{when}  {game.patch:<7} {game.result:<4}  {length:>5}  {game.map}  ({Path(game.path).name})"


def _show(m: Match, games: dict) -> None:
    print(
        f"    {m.overall:.2f} overall | full {m.full.similarity:.2f} | tech {m.tech.similarity:.2f} | "
        f"spending {m.spending:.2f}   {_title(games[m.build.replay])}"
    )
    print(f"         tech path: {_differences(m.tech)}")
    print(f"         full:      {_differences(m.full)}")


def _differences(c: Comparison) -> str:
    """Seen from the sample game: what only it has (-), what only the other has (+), what sits elsewhere."""
    parts = []
    if c.only_a:
        parts.append("only this game: " + ", ".join(_counted(t.item for t in c.only_a)))
    if c.only_b:
        parts.append("only the other: " + ", ".join(_counted(t.item for t in c.only_b)))
    if c.moved:
        moves = [f"{m.item}{'' if m.copy == 1 else f' #{m.copy}'} {abs(m.steps)} {'later' if m.steps > 0 else 'earlier'}" for m in c.moved[:4] if m.steps]
        more = f" and {len(c.moved) - 4} more" if len(c.moved) > 4 else ""
        parts.append("in the other: " + ", ".join(moves) + more)
    return "; ".join(parts) or "the same"


def _counted(items) -> list[str]:
    counts: dict[str, int] = {}
    for item in items:
        counts[item] = counts.get(item, 0) + 1
    return [item if n == 1 else f"{item} x{n}" for item, n in counts.items()]


if __name__ == "__main__":
    main()
