"""Small copies of view_replay's images for a report page, and reading map files."""

from pathlib import Path

import pytest
from PIL import Image

from sc_analyzer.profile import PlayerProfile
from sc_analyzer.replay.cache import ReplayCache
from sc_analyzer.tools import ReplayTools
from sc_analyzer.viewer import MapBounds, ReplayViewer
from sc_analyzer.viewer.export import MAX_IMAGES, export_images
from sc_analyzer.viewer.maps import map_bounds
from tests.fake_sc2 import FakeSc2

ME = PlayerProfile(frozenset({"1-S2-1-1111111"}))
MAP_HASH = "ab" * 32
RORSCHACH = MapBounds(42, 58, 194, 180)  # 152 x 122, from the map file


# --- map_bounds ---


def put_map(cache: Path, data: bytes) -> Path:
    path = cache / MAP_HASH[:2] / MAP_HASH[2:4] / f"{MAP_HASH}.s2ma"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_a_map_downloaded_later_is_found(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    assert map_bounds(MAP_HASH, (cache,)) is None  # not downloaded yet: not remembered
    put_map(cache, b"a map")

    class Map:
        def __init__(self, f, filename):
            self.map_info = type("Info", (), {"camera_left": 42, "camera_bottom": 58, "camera_right": 194, "camera_top": 180})

    import sc2reader.resources

    monkeypatch.setattr(sc2reader.resources, "Map", Map)
    assert map_bounds(MAP_HASH, (cache,)) == RORSCHACH


@pytest.mark.parametrize("data", [b"not a map at all", b"MPQ\x1a\x00\x00"])  # garbage; a truncated MPQ header
def test_an_unreadable_map_has_no_bounds(tmp_path, data):
    put_map(tmp_path / "cache", data)
    assert map_bounds(MAP_HASH, (tmp_path / "cache",)) is None


# --- export_images ---


def save_png(path: Path, size, mode="RGBA") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new(mode, size, (40, 90, 160, 255)[: len(mode)]).save(path)
    return str(path)


@pytest.fixture
def shots(tmp_path):
    return tmp_path / "cache" / "shots"


def test_screenshots_shrink_and_minimaps_keep_their_size(shots, tmp_path):
    shot = save_png(shots / "62ed0e7e7c2ce20a" / "08m00s_36_42.png", (1920, 1200))
    minimap = save_png(shots / "62ed0e7e7c2ce20a" / "08m00s_36_42_minimap.png", (582, 574))
    out = tmp_path / "report" / "img"
    result = export_images([shot, minimap], out, shots)
    assert [(e.file, e.width, e.height) for e in result.images] == [
        ("62ed0e7e7c2ce20a_08m00s_36_42.jpg", 1600, 1000),
        ("62ed0e7e7c2ce20a_08m00s_36_42_minimap.jpg", 582, 574),
    ]
    assert result.missing == []
    for e in result.images:
        with Image.open(out / e.file) as im:
            assert (im.format, im.mode) == ("JPEG", "RGB")
        assert e.bytes == (out / e.file).stat().st_size
    assert sorted(p.name for p in out.iterdir()) == [e.file for e in result.images]  # no temp files left


def test_small_screenshots_keep_their_size(shots, tmp_path):
    shot = save_png(shots / "aaaaaaaaaaaaaaaa" / "05m00s_camera-0123abcd.png", (772, 720), "RGB")  # Windows
    [e] = export_images([shot], tmp_path / "img", shots).images
    assert (e.width, e.height) == (772, 720)


def test_shots_of_two_games_with_the_same_name_dont_collide(shots, tmp_path):
    a = save_png(shots / "aaaaaaaaaaaaaaaa" / "05m00s_camera.png", (100, 100))
    b = save_png(shots / "bbbbbbbbbbbbbbbb" / "05m00s_camera.png", (100, 100))
    result = export_images([a, b], tmp_path / "img", shots)
    assert [e.file for e in result.images] == ["aaaaaaaaaaaaaaaa_05m00s_camera.jpg", "bbbbbbbbbbbbbbbb_05m00s_camera.jpg"]


def test_a_shared_image_is_exported_once_and_a_trimmed_one_is_missing(shots, tmp_path):
    shot = save_png(shots / "aaaaaaaaaaaaaaaa" / "05m00s_camera_1a2b3c4d.png", (100, 100))  # set aside (Mac)
    gone = str(shots / "aaaaaaaaaaaaaaaa" / "06m00s_camera.png")
    result = export_images([shot, gone, shot], tmp_path / "img", shots)
    assert [e.source for e in result.images] == [shot]
    assert result.missing == [gone]


@pytest.mark.parametrize("name", ["_screen.png", "_panel.png"])  # the Mac viewer's own captures
def test_files_outside_a_replays_folder_are_refused(shots, tmp_path, name):
    path = save_png(shots / name, (100, 100))
    with pytest.raises(ValueError, match="view_replay returned"):
        export_images([path], tmp_path / "img", shots)


def test_other_files_are_refused(shots, tmp_path):
    elsewhere = save_png(tmp_path / "private" / "photo.png", (10, 10))
    deeper = save_png(shots / "aaaaaaaaaaaaaaaa" / "sub" / "x.png", (10, 10))
    units = shots / "aaaaaaaaaaaaaaaa" / "05m00s_units.jsonl"
    units.write_text("{}\n")
    for path in (elsewhere, str(units), deeper, str(shots / "aaaaaaaaaaaaaaaa" / ".." / ".." / "private" / "photo.png")):
        with pytest.raises(ValueError):
            export_images([path], tmp_path / "img", shots)
    assert not (tmp_path / "img").exists()  # refused before writing anything


def test_limits(shots, tmp_path):
    shot = save_png(shots / "aaaaaaaaaaaaaaaa" / "05m00s_camera.png", (10, 10))
    with pytest.raises(ValueError, match=f"At most {MAX_IMAGES}"):
        export_images([shot] * (MAX_IMAGES + 1), tmp_path / "img", shots)
    with pytest.raises(ValueError, match="absolute"):
        export_images([shot], Path("img"), shots)


# --- the tools ---


def mac_tools(tmp_path):
    viewer = ReplayViewer(FakeSc2(length=481), tmp_path / "shots", bounds_for=lambda h: None)
    return ReplayTools(ReplayCache(), profile=ME, viewer=viewer)


def test_export_images_tool(tmp_path):
    tools = mac_tools(tmp_path)
    assert "export_images" in [s.name for s in tools.specs()]
    shot = save_png(tmp_path / "shots" / "aaaaaaaaaaaaaaaa" / "05m00s_camera.png", (1920, 1200))
    gone = str(tmp_path / "shots" / "aaaaaaaaaaaaaaaa" / "06m00s_camera.png")
    out = tools.export_images({"images": [shot, gone], "folder": str(tmp_path / "report" / "img")})
    assert out["images"] == [
        {"from": shot, "file": "aaaaaaaaaaaaaaaa_05m00s_camera.jpg", "width": 1600, "height": 1000,
         "bytes": (tmp_path / "report" / "img" / "aaaaaaaaaaaaaaaa_05m00s_camera.jpg").stat().st_size},
    ]  # fmt: skip
    assert out["total_bytes"] == out["images"][0]["bytes"]
    assert out["missing"] == [gone]


def test_no_export_without_screenshots():
    assert "export_images" not in [s.name for s in ReplayTools(ReplayCache(), profile=ME).specs()]

