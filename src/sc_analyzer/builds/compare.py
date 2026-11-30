"""How alike two builds are.

Two sequences differ in what they contain and in the order of what they share:

- An item only one of them has costs its resource cost. A second Stargate is a
  bigger difference than a second Pylon.
- Two shared items in the opposite order cost a fraction (`move_rate`) of the
  cheaper one: that one is taken to have moved past the other. A moved item
  spends the same resources at another point, so this is far cheaper than an
  extra item, and it never costs more than the item itself.

Copies pair up in order: the second Gateway of one build with the second of the other.
The similarity is 1 minus the cost of the differences over the cost of everything
in both sequences: 1 for the same sequence, 0 for nothing in common.

Clock time and supply play no part: a slower run of the same build scores 1.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sc_analyzer.builds.views import Token

MOVE_RATE = 0.1


@dataclass(frozen=True)
class Move:
    item: str
    copy: int  # 1 for the first of that item
    steps: int  # places later in `b` than in `a`, among the items both have; negative: earlier
    cost: float


@dataclass(frozen=True)
class Comparison:
    similarity: float  # 0 to 1
    cost: float  # of all the differences
    only_a: tuple[Token, ...]  # in a's order
    only_b: tuple[Token, ...]
    moved: tuple[Move, ...]  # costliest first


def compare_sequences(a: Sequence[Token], b: Sequence[Token], move_rate: float = MOVE_RATE) -> Comparison:
    total = sum(t.cost for t in a) + sum(t.cost for t in b)
    if total == 0:
        return Comparison(1.0, 0.0, (), (), ())
    a_keys, b_keys = _numbered(a), _numbered(b)
    shared = set(a_keys) & set(b_keys)
    only_a = tuple(t for t, key in zip(a, a_keys) if key not in shared)
    only_b = tuple(t for t, key in zip(b, b_keys) if key not in shared)

    place_in_b = {key: i for i, key in enumerate(k for k in b_keys if k in shared)}
    in_a = [(key, t.cost) for t, key in zip(a, a_keys) if key in shared]
    places = [place_in_b[key] for key, _ in in_a]
    passed = [0.0] * len(in_a)  # how many others each item moved past
    for i in range(len(in_a)):
        for j in range(i + 1, len(in_a)):
            if places[i] > places[j]:  # in the opposite order in b
                cost_i, cost_j = in_a[i][1], in_a[j][1]
                if cost_i < cost_j:
                    passed[i] += 1
                elif cost_j < cost_i:
                    passed[j] += 1
                else:
                    passed[i] += 0.5
                    passed[j] += 0.5
    moved = [
        Move(key[0], key[1], places[i] - i, min(1.0, move_rate * passed[i]) * cost)
        for i, (key, cost) in enumerate(in_a)
        if passed[i]
    ]
    moved.sort(key=lambda m: -m.cost)
    cost = sum(t.cost for t in only_a) + sum(t.cost for t in only_b) + sum(m.cost for m in moved)
    return Comparison(1 - cost / total, cost, only_a, only_b, tuple(moved))


def level(a: Sequence[Token], b: Sequence[Token]) -> tuple[tuple[Token, ...], tuple[Token, ...]]:
    """`a` and `b` without what the longer one got to only by being further along: its
    steps past the length of the shorter that the shorter doesn't have at all. A faster
    player's run of the same build then compares as the same build.

    (Cutting both to the same length would also drop a step the two share, when one
    of them fits a cheap extra step in before it.)
    """
    if len(a) > len(b):
        b, a = level(b, a)
        return tuple(a), tuple(b)
    in_a = set(_numbered(a))
    return tuple(a), tuple(t for i, (t, key) in enumerate(zip(b, _numbered(b))) if i < len(a) or key in in_a)


def cosine(a: Mapping[str, float], b: Mapping[str, float]) -> float:
    """1 when the two spread their total over the items in the same proportions, 0 when they share no item."""
    dot = sum(x * b.get(item, 0) for item, x in a.items())
    norm = math.sqrt(sum(x * x for x in a.values())) * math.sqrt(sum(x * x for x in b.values()))
    return dot / norm if norm else 1.0 if not a and not b else 0.0


def _numbered(tokens: Sequence[Token]) -> list[tuple[str, int]]:
    """(item, which copy) for each token: Gateway, Pylon, Gateway -> (Gateway, 1), (Pylon, 1), (Gateway, 2)."""
    seen: Counter[str] = Counter()
    keys = []
    for t in tokens:
        seen[t.item] += 1
        keys.append((t.item, seen[t.item]))
    return keys
