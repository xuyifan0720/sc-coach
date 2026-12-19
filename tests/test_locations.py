import sys

import pytest

from sc_analyzer.locations import MAC_EXECUTABLE, Locations


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS install layout")
def test_a_saved_build_folder_survives_a_patch(tmp_path):
    root = tmp_path / "StarCraft II"
    engine = root / "Versions/Base98745" / MAC_EXECUTABLE
    engine.parent.mkdir(parents=True)
    engine.touch()
    saved = Locations(sc2_install=root / "Versions/Base98310")  # the build the patch removed
    assert saved.game_dir() == root


def test_configured_mac_build_can_find_sibling_clients(tmp_path):
    from sc_analyzer.locations import mac_executables

    engines = {tmp_path / "Versions" / build / MAC_EXECUTABLE for build in ("Base98745", "Base98310")}
    for engine in engines:
        engine.parent.mkdir(parents=True)
        engine.touch()
    assert set(mac_executables(tmp_path / "Versions/Base98745")) == engines
