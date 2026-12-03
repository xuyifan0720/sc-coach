"""Compare and group build orders.

Stands on its own: it imports nothing from the rest of sc_analyzer and knows
nothing about replay files. A caller hands it `Build`s, or a `BuildParser` that
turns a replay file into them (see `parsing`), so another replay reader can be
plugged in.

- `model`: a `Build` is one player's steps in one game, each with its resource cost.
- `views`: three ways to look at a build: the full sequence, the tech path, and
  where the resources went.
- `compare`: how alike two sequences are, weighted by resource cost.
- `trie`: builds grouped by how they start, like an opening book.
- `pool`: many builds together: the closest matches for one, and the tree of all.
- `search`: the builds that have what a few keywords ask for ('BlinkTech', 'Gateway 4').
"""

from sc_analyzer.builds.compare import Comparison, Move, compare_sequences, cosine, level
from sc_analyzer.builds.model import Build, Step
from sc_analyzer.builds.parsing import BuildParser, read_builds
from sc_analyzer.builds.pool import BuildPool, Match, Weights
from sc_analyzer.builds.trie import BuildTrie, TrieNode
from sc_analyzer.builds.views import Token, full_sequence, spending, tech_path

__all__ = [
    "Build",
    "BuildParser",
    "BuildPool",
    "BuildTrie",
    "Comparison",
    "Match",
    "Move",
    "Step",
    "Token",
    "TrieNode",
    "Weights",
    "compare_sequences",
    "cosine",
    "full_sequence",
    "level",
    "read_builds",
    "spending",
    "tech_path",
]
