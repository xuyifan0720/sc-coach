"""Where sc_analyzer keeps its rebuildable files."""

from platformdirs import user_cache_path

# Files that can be rebuilt. macOS: ~/Library/Caches/sc_analyzer, Windows:
# AppData\Local\sc_analyzer\Cache, Linux: ~/.cache/sc_analyzer.
CACHE_DIR = user_cache_path("sc_analyzer", appauthor=False)

SHOTS_DIR = CACHE_DIR / "shots"  # view_replay's screenshots
CAPTURES_DIR = CACHE_DIR / "captures"  # capture_replay's unit states
