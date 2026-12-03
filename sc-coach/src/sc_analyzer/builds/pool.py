"""Many builds together: the closest matches for one of them, and the tree of all."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sc_analyzer.builds.compare import MOVE_RATE, Comparison, compare_sequences, cosine, level
from sc_analyzer.builds.model import Build
from sc_analyzer.builds.trie import BuildTrie
from sc_analyzer.builds.views import UNIT_STEP, WINDOW_S, Token, full_sequence, spending, tech_path


@dataclass(frozen=True)
class Weights:
    """How much each view counts in the overall score."""

    full: float = 0.4
    tech: float = 0.4
    spending: float = 0.2


@dataclass(frozen=True)
class Match:
    build: Build
    overall: float
    full: Comparison
    tech: Comparison
    spending: float


@dataclass(frozen=True)
class _Views:
    full: tuple[Token, ...]
    spending: dict[str, int]


def _patch_groups(same_patches: Iterable[Iterable[str]]) -> dict[str, str]:
    """Each listed patch -> the name of its group. Only the first time a patch is listed counts."""
    group_of: dict[str, str] = {}
    for patches in same_patches:
        name = None
        for patch in patches:
            if patch in group_of:
                continue
            name = name or patch  # the first of the list that isn't in an earlier group
            group_of[patch] = name
    return group_of


class BuildPool:
    """Builds to match with one another.

    A build is matched with builds of its own patch only: on another patch the same
    build can come out in a different order. `same_patches` lists the patches that
    play the same, one list for each group: [['5.0.15', '5.0.17']] puts the builds
    of both in one group, named after the first ('5.0.15'). A patch that is listed
    more than once counts only where it is listed first. A patch that isn't listed
    is a group of its own, and so are the builds with no patch.
    """

    def __init__(
        self,
        builds: Iterable[Build],
        window_s: float = WINDOW_S,
        weights: Weights = Weights(),
        move_rate: float = MOVE_RATE,
        same_patches: Iterable[Iterable[str]] = (),
        unit_step: int = UNIT_STEP,
    ) -> None:
        self.builds = list(builds)
        self._window_s = window_s
        self._weights = weights
        self._move_rate = move_rate
        self._same_patches = tuple(tuple(patches) for patches in same_patches)
        self._group_of = _patch_groups(self._same_patches)
        self._unit_step = unit_step
        self._views = [self._view(b) for b in self.builds]

    def patch_group(self, build: Build) -> str | None:
        """The name of the build's patch group: its own patch, or the first patch of the list it is in."""
        return self._group_of.get(build.patch, build.patch)

    def by_patch(self) -> dict[str | None, BuildPool]:
        """One pool for each patch group, the group with the most builds first."""
        groups: dict[str | None, list[Build]] = {}
        for build in self.builds:
            groups.setdefault(self.patch_group(build), []).append(build)
        return {
            group: BuildPool(
                builds, self._window_s, self._weights, self._move_rate, self._same_patches, self._unit_step
            )
            for group, builds in sorted(groups.items(), key=lambda g: -len(g[1]))
        }

    def compare(self, a: Build, b: Build) -> Match:
        """`b` as a match for `a`, whatever their patches."""
        return self._match(self._view(a), b, self._view(b))

    def closest(self, build: Build) -> list[Match]:
        """Every other build of the same patch group, most alike first."""
        mine, group = self._view(build), self.patch_group(build)
        matches = [
            self._match(mine, b, v)
            for b, v in zip(self.builds, self._views)
            if b is not build and self.patch_group(b) == group
        ]
        matches.sort(key=lambda m: -m.overall)
        return matches

    def tech_trie(self) -> BuildTrie:
        """The tree of every build in the pool. For one patch group: `by_patch()[group].tech_trie()`."""
        trie = BuildTrie()
        for build, views in zip(self.builds, self._views):
            trie.add([t.item for t in tech_path(views.full)], build.result)
        return trie

    def tech_path(self, build: Build) -> tuple[str, ...]:
        return tuple(t.item for t in tech_path(self._view(build).full))

    def full_sequence(self, build: Build) -> tuple[str, ...]:
        return tuple(t.item for t in self._view(build).full)

    def _view(self, build: Build) -> _Views:
        w = self._window_s
        return _Views(full_sequence(build, w, unit_step=self._unit_step), spending(build, w))

    def _match(self, mine: _Views, other: Build, theirs: _Views) -> Match:
        # Getting further into the build within the window (a faster player) isn't a difference.
        a, b = level(mine.full, theirs.full)
        full = compare_sequences(a, b, self._move_rate)
        tech = compare_sequences(tech_path(a), tech_path(b), self._move_rate)
        spent = cosine(mine.spending, theirs.spending)
        w = self._weights
        overall = (w.full * full.similarity + w.tech * tech.similarity + w.spending * spent) / (w.full + w.tech + w.spending)
        return Match(other, overall, full, tech, spent)
