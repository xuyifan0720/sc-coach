"""Three ways to look at a build, each compared in the way that suits it.

- `full_sequence`: everything that defines the build, in order. Compared step by step.
- `tech_path`: only the choices in it that define the strategy. Short, so it also
  works as a path in a tree (`trie`).
- `spending`: how much went into each kind of thing, regardless of order.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from sc_analyzer.builds.model import STRUCTURE, TOWNHALL, UNIT, UPGRADE, WORKER, Build

WINDOW_S = 6 * 60
WORKER_STEP = 4  # every 4th worker is a place in the sequence: 'Probe 16', 'Probe 20', ...
STARTING_WORKERS = 12
# Every unit is a place in the sequence. A race that makes many small units can take
# every Nth of a type instead, like workers: 'Zergling 4', 'Zergling 8', ...
UNIT_STEP = 1


@dataclass(frozen=True)
class Token:
    """One place in a sequence."""

    item: str
    cost: int
    tech: bool = False  # part of the tech path


def full_sequence(
    build: Build, window_s: float = WINDOW_S, worker_step: int = WORKER_STEP, unit_step: int = UNIT_STEP
) -> tuple[Token, ...]:
    """Every structure (supply included), upgrade and unit, and worker milestones,
    which put the size of the economy into the order.

    The tech path is marked in it: the first of each structure type other than
    supply, gas and defense, every town hall, and the first of each upgrade."""
    tokens: list[Token] = []
    units: Counter[str] = Counter()
    seen_tech: set[str] = set()
    workers = STARTING_WORKERS
    for step in build.steps:
        if step.seconds >= window_s:
            break
        if step.kind == WORKER:
            for _ in range(step.count):
                workers += 1
                if workers % worker_step == 0:
                    tokens.append(Token(f"{step.item} {workers}", step.cost * worker_step))
        elif step.kind == UNIT:
            for _ in range(step.count):
                units[step.item] += 1
                if unit_step == 1:
                    tokens.append(Token(step.item, step.cost))
                elif units[step.item] % unit_step == 0:
                    tokens.append(Token(f"{step.item} {units[step.item]}", step.cost * unit_step))
        else:
            for _ in range(step.count):
                tech = step.kind == TOWNHALL or step.kind in (STRUCTURE, UPGRADE) and step.item not in seen_tech
                seen_tech.add(step.item)
                tokens.append(Token(step.item, step.cost, tech))
    return tuple(tokens)


def tech_path(sequence: Sequence[Token]) -> tuple[Token, ...]:
    """The strategy-defining part of a full sequence (or of its first steps)."""
    return tuple(t for t in sequence if t.tech)


def spending(build: Build, window_s: float = WINDOW_S) -> dict[str, int]:
    """Resources put into each item, every copy counted."""
    spent: Counter[str] = Counter()
    for step in build.steps:
        if step.seconds >= window_s:
            break
        spent[step.item] += step.cost * step.count
    return dict(spent)
