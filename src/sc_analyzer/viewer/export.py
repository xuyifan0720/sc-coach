"""Small copies of view_replay's images, for a report page.

The originals stay in the shots cache, which is trimmed, and are large (a Mac screenshot is
about 3 MB). A report gets JPEG copies in a folder its author picks (Claude's scratchpad, Codex's
workspace), where the page can use them: a screenshot at most 1600 px wide is about 300 KB, a
minimap (kept at its size) about 60 KB. Only images the viewers
saved for a replay are copied: files directly inside a replay's folder of the shots cache.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

MAX_IMAGES = 40  # 20 moments, a screenshot and a minimap each
SCREENSHOT_MAX_SIDE = 1600
SCREENSHOT_QUALITY = 82
MINIMAP_QUALITY = 88


@dataclass(frozen=True)
class Exported:
    source: str  # as the caller named it
    file: str  # its name in the folder
    width: int
    height: int
    bytes: int


@dataclass(frozen=True)
class ExportResult:
    images: list[Exported]  # one per distinct source, in the order asked
    missing: list[str]  # sources no longer there (the cache was trimmed)


def export_images(images: list[str], folder: Path, shots_dir: Path) -> ExportResult:
    if not images:
        raise ValueError("No images to export")
    if len(images) > MAX_IMAGES:
        raise ValueError(f"At most {MAX_IMAGES} images per call")
    if not folder.is_absolute():
        raise ValueError(f"`folder` must be an absolute path, not {folder}")
    root = shots_dir.resolve()
    sources: dict[Path, str] = {}
    for name in images:
        real = Path(name).expanduser().resolve()
        if real.suffix.lower() != ".png" or real.parent.parent != root:
            raise ValueError(f"{name} isn't a screenshot or minimap view_replay returned")
        sources.setdefault(real, name)
    folder.mkdir(parents=True, exist_ok=True)
    done: list[Exported] = []
    missing: list[str] = []
    for real, name in sources.items():
        try:
            done.append(_export(real, name, folder))
        except FileNotFoundError:
            missing.append(name)
    return ExportResult(done, missing)


def _export(source: Path, name: str, folder: Path) -> Exported:
    from PIL import Image

    minimap = source.stem.endswith("_minimap")
    target = folder / f"{source.parent.name}_{source.stem}.jpg"  # the replay's folder: games don't collide
    temp = folder / f".{target.name}.{secrets.token_hex(4)}.tmp"
    try:
        with Image.open(source) as im:
            picture = im.convert("RGB")
        if not minimap and max(picture.size) > SCREENSHOT_MAX_SIDE:
            picture.thumbnail((SCREENSHOT_MAX_SIDE, SCREENSHOT_MAX_SIDE), Image.Resampling.LANCZOS)
        quality = MINIMAP_QUALITY if minimap else SCREENSHOT_QUALITY
        picture.save(temp, "JPEG", quality=quality, optimize=True)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return Exported(name, target.name, picture.width, picture.height, target.stat().st_size)
