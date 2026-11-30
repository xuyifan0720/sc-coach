"""Find the builds that have what a few keywords ask for: TF-IDF over build orders.

A query is a list of terms, each an item and which copy of it: 'BlinkTech',
'Gateway 4' (the fourth Gateway). A build has a term once that copy is made within
the window. Workers count the ones a game starts with ('Probe 20' is the 20th
worker); town halls count only the ones built ('Nexus 1' is the first expansion).

- TF: how early. The build is read as its prefixes, ending every `step_s` up to the
  end of the window (0:10, 0:20, ..., 6:00), and a term counts once for each prefix
  it is in: in a 6:00 window, made at 0:20 it counts 35, at 0:40 33, at 5:55 1.
  Divided by the largest count of that term among the builds, so each term gives 0 to 1.
- IDF: how rare. A term most builds have says little about which build is meant.
- The terms named first weigh most (the i-th weighs 1/i), so 'blink robo' and 'robo
  blink' favor different builds: roughly, the ones that made the first-named sooner.

A build's score is the weighted sum over the terms, divided by the most it could be:
1 for a build that has every term as early as any build has it.

Without a window given, it fits the query: an opening ('Gateway', 'Nexus 1') is
searched over its first minutes, a longer build ('Stargate 2', 'Carrier') further.
Each term's time is the 75th percentile of when the builds that have it (within
`SCAN_S`) made it, and the window ends at the next `WINDOW_ROUND_S` after the latest.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from sc_analyzer.builds.model import WORKER, Build
from sc_analyzer.builds.views import STARTING_WORKERS, WINDOW_S

STEP_S = 10
SCAN_S = 10 * 60  # the longest window fitted to a query
WINDOW_PERCENTILE = 0.75
WINDOW_ROUND_S = 30

_TERM = re.compile(r"^\s*(.*?\S)(?:\s+(\d+))?\s*$")


@dataclass(frozen=True)
class Term:
    item: str  # as the query wrote it, without spaces: 'RoboticsFacility'
    copy: int  # 1 for the first

    def __str__(self) -> str:
        return self.item if self.copy == 1 else f"{self.item} {self.copy}"

    @property
    def key(self) -> tuple[str, int]:
        return self.item.lower(), self.copy


@dataclass(frozen=True)
class Hit:
    build: Build
    score: float  # 0 to 1
    times: tuple[float | None, ...]  # when the build made each term, None: not in the window


@dataclass(frozen=True)
class SearchResult:
    terms: tuple[Term, ...]  # the query's, without repeats, in its order
    builds_with: tuple[int, ...]  # for each term, how many builds have it
    hits: tuple[Hit, ...]  # every build with at least one term, best first
    window_s: float  # how much of each build was searched


def parse_term(text: str) -> Term:
    """'Gateway 4' -> the fourth Gateway; 'Robotics Facility' -> the first one."""
    match = _TERM.match(text)
    if not match:
        raise ValueError(f"Empty search term {text!r}")
    copy = int(match.group(2) or 1)
    if copy < 1:
        raise ValueError(f"{text!r}: copies count from 1")
    return Term(re.sub(r"\s+", "", match.group(1)), copy)


def first_copy(kind: str) -> int:
    """The first copy of an item a build makes: workers count the ones a game starts with."""
    return STARTING_WORKERS + 1 if kind == WORKER else 1


def term_times(build: Build, window_s: float = WINDOW_S) -> dict[tuple[str, int], float]:
    """When each copy of each item was made within the window, keyed like `Term.key`."""
    times: dict[tuple[str, int], float] = {}
    made: Counter[str] = Counter()
    for step in build.steps:
        if step.seconds >= window_s:
            break
        name = step.item.lower()
        if not made[name] and step.kind == WORKER:
            made[name] = STARTING_WORKERS
        for _ in range(step.count):
            made[name] += 1
            times.setdefault((name, made[name]), step.seconds)
    return times


def fitted_window(found: Sequence[Sequence[float | None]]) -> float:
    """The window for a query, from when each build made each term (None: not within `SCAN_S`).

    A term no build has is left out, as in the scores; with none of the terms, `SCAN_S`.
    """
    latest = None
    for times in zip(*found):
        made = sorted(s for s in times if s is not None)
        if made:
            latest = max(latest or 0.0, made[math.ceil(WINDOW_PERCENTILE * len(made)) - 1])
    if latest is None:
        return SCAN_S
    return min(SCAN_S, (latest // WINDOW_ROUND_S + 1) * WINDOW_ROUND_S)


def search(
    builds: Sequence[Build], terms: Sequence[Term], window_s: float | None = None, step_s: float = STEP_S
) -> SearchResult:
    """`window_s`: how much of each build to search; None fits it to the terms (`fitted_window`)."""
    unique: dict[tuple[str, int], Term] = {}
    for term in terms:
        unique.setdefault(term.key, term)
    terms = tuple(unique.values())
    times = [term_times(b, window_s or SCAN_S) for b in builds]
    found = [[t.get(term.key) for term in terms] for t in times]
    if window_s is None:
        window_s = fitted_window(found)
        found = [[s if s is not None and s < window_s else None for s in f] for f in found]
    prefixes = math.ceil(window_s / step_s)

    def tf(seconds: float) -> int:  # how many prefixes, ending at step_s, 2 step_s, ..., window_s, it is in
        return prefixes - max(1, math.ceil(seconds / step_s)) + 1

    builds_with =tuple(sum(f[i] is not None for f in found) for i in range(len(terms)))
    most = [max((tf(f[i]) for f in found if f[i] is not None), default=0) for i in range(len(terms))]
    weights = [
        (1 / (i + 1)) * (math.log((1 + len(builds)) / (1 + n)) + 1) if n else 0.0 for i, n in enumerate(builds_with)
    ]
    best = sum(weights) or 1.0
    hits = [
        Hit(build, sum(w * tf(s) / m for w, s, m in zip(weights, f, most) if s is not None) / best, tuple(f))
        for build, f in zip(builds, found)
        if any(s is not None for s in f)
    ]
    hits.sort(key=lambda h: -h.score)
    return SearchResult(terms, builds_with, tuple(hits), window_s)
