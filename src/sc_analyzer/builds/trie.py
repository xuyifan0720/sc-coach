"""Builds grouped by how they start: a prefix tree, like an opening book.

Each node is "everything chosen so far" and counts the games that got there and
how they ended. Building it is one pass over the builds; no build is compared
with another. It needs exact matches, so it suits short sequences (`tech_path`):
two long sequences that differ by one early swap share almost nothing in it.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field


@dataclass
class TrieNode:
    item: str  # '' for the root
    games: int = 0  # that got here
    wins: int = 0
    losses: int = 0
    ended: int = 0  # whose sequence stops here
    children: dict[str, TrieNode] = field(default_factory=dict)

    def _count(self, result: str | None) -> None:
        self.games += 1
        self.wins += result == "Win"
        self.losses += result == "Loss"


class BuildTrie:
    def __init__(self) -> None:
        self.root = TrieNode("")

    def add(self, sequence: Sequence[str], result: str | None = None) -> None:
        node = self.root
        node._count(result)
        for item in sequence:
            node = node.children.setdefault(item, TrieNode(item))
            node._count(result)
        node.ended += 1

    def walk(self, sequence: Sequence[str]) -> list[TrieNode]:
        """The nodes along `sequence`, for as long as the tree has them: where it stops
        is where this build leaves every build in the tree."""
        nodes: list[TrieNode] = []
        node = self.root
        for item in sequence:
            child = node.children.get(item)
            if child is None:
                break
            nodes.append(child)
            node = child
        return nodes

    def lines(self, min_games: int = 1, max_depth: int | None = None) -> Iterator[str]:
        """The tree as indented text, most played branch first."""
        yield from _lines(self.root, 0, min_games, max_depth)


def _lines(node: TrieNode, depth: int, min_games: int, max_depth: int | None) -> Iterator[str]:
    if max_depth is not None and depth >= max_depth:
        return
    for child in sorted(node.children.values(), key=lambda n: -n.games):
        if child.games >= min_games:
            yield f"{'  ' * depth}{child.item}  {child.games} games, {child.wins} wins"
            yield from _lines(child, depth + 1, min_games, max_depth)
