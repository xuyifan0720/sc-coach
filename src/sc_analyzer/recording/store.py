"""Where recordings live, reading them safely, and keeping the folder within its size.

Recordings are folders under `root`, one per replay (`<replay_id[:16]>`). Two locks sit beside
`root`, so eviction never deletes them: `recordings.lock` serializes reads with eviction (a
query validates one manifest and loads every segment it needs while holding it, then works on
that copy), and `locks/<replay_id[:16]>.lock` is held by the engine writing that recording
(render.py), so eviction skips it.
"""

from __future__ import annotations

import shutil
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from sc_analyzer.capture.locks import file_lock
from sc_analyzer.recording.reader import Manifest, RecordingDamaged, Segment, load_segment, read_manifest

DEFAULT_MAX_BYTES = 2 * 2**30
ABANDONED_S = 2 * 3600  # files of a run this old without a manifest listing them are left over
CACHED_SEGMENTS = 16


@dataclass(frozen=True)
class Loaded:
    manifest: Manifest
    segments: dict[int, Segment]  # by index in the manifest


class RecordingStore:
    def __init__(self, root: Path, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        self.root = root
        self.max_bytes = max_bytes
        self._lock = root.parent / "recordings.lock"
        self._cache: OrderedDict[tuple[str, str, int], Segment] = OrderedDict()

    def folder(self, replay_id: str) -> Path:
        return self.root / replay_id[:16]

    def writer_lock(self, replay_id: str) -> Path:
        return self.root.parent / "locks" / f"{replay_id[:16]}.lock"

    def manifest(self, replay_id: str) -> Manifest | None:
        """The replay's recording, if there's a complete one."""
        with file_lock(self._lock):
            return self._manifest(replay_id)

    def being_written(self, replay_id: str) -> bool:
        with file_lock(self.writer_lock(replay_id), blocking=False) as acquired:
            return not acquired

    def load(self, replay_id: str, first: int, last: int) -> Loaded | None:
        """The manifest and every segment covering loops first..last, read in one go.
        None without a recording; RecordingDamaged (after dropping it) if it doesn't add up."""
        with file_lock(self._lock):
            manifest = self._manifest(replay_id)
            if manifest is None:
                return None
            try:
                indexes = range(manifest.segment_index(first), manifest.segment_index(last) + 1)
                segments = {i: self._segment(manifest, i) for i in indexes}
            except RecordingDamaged:
                (manifest.folder / "manifest.json").unlink(missing_ok=True)  # made again next time
                raise
            try:
                (manifest.folder / "manifest.json").touch()  # recently used: evicted last
            except OSError:
                pass
            return Loaded(manifest, segments)

    def evict(self) -> None:
        """Delete the oldest recordings until the folder is within max_bytes, and left-over files.
        Recordings being written are skipped."""
        if not self.root.is_dir():
            return
        with file_lock(self._lock):
            now = time.time()
            kept: list[tuple[float, int, Path]] = []
            for folder in [p for p in self.root.iterdir() if p.is_dir()]:
                with file_lock(self.root.parent / "locks" / f"{folder.name}.lock", blocking=False) as free:
                    if not free:
                        continue
                    size = self._clean(folder, now)
                    if size is not None:
                        kept.append((_mtime(folder / "manifest.json"), size, folder))
            total = sum(size for _, size, _ in kept)
            for _, size, folder in sorted(kept):
                if total <= self.max_bytes:
                    break
                with file_lock(self.root.parent / "locks" / f"{folder.name}.lock", blocking=False) as free:
                    if free:
                        shutil.rmtree(folder, ignore_errors=True)
                        total -= size

    def _clean(self, folder: Path, now: float) -> int | None:
        """Delete what no manifest lists once it's old; the recording's size, or None if none is left."""
        manifest = read_manifest(folder)
        listed = {"manifest.json"} | ({s["file"] for s in manifest.segments} if manifest else set())
        size = 0
        for f in [p for p in folder.iterdir() if p.is_file()]:
            try:
                stat = f.stat()
                if f.name not in listed and now - stat.st_mtime > ABANDONED_S:
                    f.unlink()
                else:
                    size += stat.st_size
            except FileNotFoundError:
                continue
        if manifest is None:
            if not any(folder.iterdir()):
                folder.rmdir()
            return None
        return size

    def _manifest(self, replay_id: str) -> Manifest | None:
        manifest = read_manifest(self.folder(replay_id))
        return manifest if manifest is not None and manifest.replay_id == replay_id else None

    def _segment(self, manifest: Manifest, index: int) -> Segment:
        key = (manifest.replay_id, manifest.segments[index]["sha256"], index)
        segment = self._cache.get(key)
        if segment is None:
            segment = load_segment(manifest, index)
            self._cache[key] = segment
            if len(self._cache) > CACHED_SEGMENTS:
                self._cache.popitem(last=False)
        else:
            self._cache.move_to_end(key)
        return segment


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0
