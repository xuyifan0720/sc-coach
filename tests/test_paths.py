import sys
from pathlib import Path

import pytest

from sc_analyzer.index import INDEX_DB, INDEX_VERSION
from sc_analyzer.paths import CACHE_DIR, SHOTS_DIR


@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS location")
def test_cache_folder_on_macos():
    # The README and the Read permission rule name this folder.
    assert CACHE_DIR == Path.home() / "Library/Caches/sc_analyzer"


def test_screenshots_and_index_are_in_the_cache_folder():
    assert SHOTS_DIR == CACHE_DIR / "shots"
    assert INDEX_DB == CACHE_DIR / f"index-v{INDEX_VERSION}.sqlite"
