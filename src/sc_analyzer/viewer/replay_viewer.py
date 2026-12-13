"""Show moments of a replay in StarCraft II and save screenshots of them.

Watching is slow, so one call takes a list of moments and visits them in a single
forward pass. The first time SC2 reaches a point in a replay it fast-forwards at
about 8x; after that, a jump restores the nearest checkpoint and seeks from there
(seconds, not minutes). So when a replay is first opened, the viewer sends it to
the end once and reports progress until that's done.

SC2 ignores a replay opened while another one is showing, so the viewer quits the
one showing first (menu > Quit Replay; never quitting SC2, which would log out).
"""

from __future__ import annotations

import json
import math
import secrets
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Protocol

from sc_analyzer.viewer.layout import Layout, MapBounds, Rect
from sc_analyzer.viewer.panel import PanelState, is_login_screen, parse_panel

SEEK_SPEED = 8.0  # game seconds per second while SC2 fast-forwards (measured)
OPEN_TIMEOUT_S = 90  # replay load, including a re-sent open
# A jump restores the nearest checkpoint SC2 saved while playing through ("Loading"),
# then fast-forwards from there to the target: up to ~20 s.
SEEK_TIMEOUT_S = 45
JUMP_TOLERANCE_S = 60  # after SC2 visibly reacted, a landing this close counts
LANDED_S = 25  # without seeing it react, only a landing this close counts (else it's the old position)
PLAY_FORWARD_S = 45  # a moment this little ahead is reached by playing, not jumping
HANDLE_PX = 14  # clicks this close to the timeline's handle (at 1920x1200) are ignored by SC2
TIMELINE_PX = 354.4  # the timeline bar's length at 1920x1200
AWAY_S = 60
SCAN_TO = 0.995  # where to click to play through to the end (the bar's very edge may miss)
LEAD_S = 6  # land a little before a moment, then play up to it (timeline clicks are a few seconds off)
POLL_S = 0.25
PLAYING_CHECK_S = 1.2  # watch the clock this long to tell playing from paused
CAMERA_SETTLE_S = 0.4
REUSE_TOLERANCE_S = 2
QUIT_TIMEOUT_S = 20
MENU_S = 0.6  # for the game menu to appear
QUIT_REPLAY = "quit replay"  # the game menu's button (a live game's menu has no such button)
MENU_TABS = {"campaign", "versus", "replays"}  # SC2's main menus are back
RECLICK_S = 4  # no reaction to the play-through click by then: click again
PLAY_THROUGH_CLICKS = 3
REOPEN_AFTER_S = 25  # SC2 drops a replay opened at the wrong moment; ask again once
MINIMAP_ZOOM = 2
MAX_MOMENTS = 20
DEFAULT_MAX_CACHE_BYTES = 500 * 2**20
ACTIVE_S = 2 * 3600  # files this new may belong to a run still going on (another process's)


class ViewerError(RuntimeError):
    pass


class NeedsLoginError(ViewerError):
    def __init__(self) -> None:
        super().__init__(
            "StarCraft II is showing its login screen. Ask the user to log in on the Mac "
            "(SC2 stays logged in while it's running), then call again."
        )


class NotRunningError(ViewerError):
    def __init__(self) -> None:
        super().__init__(
            "StarCraft II isn't running. Ask the user to start it from Battle.net and log in, "
            "then call again."
        )


class Sc2Screen(Protocol):
    """What the viewer needs from SC2 and the OS (MacSc2Screen; a fake in tests)."""

    def running(self) -> bool: ...
    def window(self) -> Rect | None: ...  # screen points
    def focus(self) -> None: ...
    def open_replay(self, path: Path) -> None: ...  # ignored by SC2 while another replay is showing
    def other_replay_handler(self, path: Path) -> str | None: ...  # None if `open_replay` reaches SC2
    def open_replay_file(self) -> Path | None: ...  # the replay SC2 has loaded, if any
    def capture(self, path: Path) -> None: ...
    def read_text(self, image: Path, region: Rect | None = None) -> list[str]: ...  # region: window points
    def text_boxes(self, image: Path) -> list[tuple[str, Rect]]: ...  # window points
    def press(self, key: str) -> None: ...  # "p", "f10", "esc"
    def click(self, x: float, y: float) -> None: ...
    def sleep(self, seconds: float) -> None: ...
    def now(self) -> float: ...


@dataclass(frozen=True)
class Moment:
    seconds: int
    center: tuple[float, float] | None = None  # map position to put the camera on
    note: str | None = None
    wide: bool = False  # camera farther out (Windows only)


@dataclass(frozen=True)
class Shot:
    moment: Moment
    shown_seconds: int  # what the replay clock showed in the screenshot
    screenshot: Path
    minimap: Path
    reused: bool  # taken by an earlier call
    clock_read: bool = True  # False: the clock couldn't be read, so shown_seconds is the moment asked for
    shown_loop: int | None = None  # the exact game loop shown, when known (rendered through the API)
    units: Path | None = None  # every unit's state in that frame, one JSON line each (rendered through the API)
    unit_rows: tuple[dict, ...] | None = None  # those lines, read while the files were safe from trimming

    def files(self) -> tuple[Path, ...]:
        return (self.screenshot, self.minimap) + ((self.units,) if self.units is not None else ())


def shared_shot(shot: Shot, m: Moment) -> Shot:
    """`shot` for another moment that maps to the same file: same picture and time, its own note."""
    return replace(shot, moment=replace(shot.moment, note=m.note))


@dataclass(frozen=True)
class ViewResult:
    status: str  # "ready"; "fast-forwarding" (Mac); "processing" or "busy" (the engine, on Windows)
    shots: tuple[Shot, ...] = ()
    at_seconds: int | None = None  # fast-forwarding or processing: where the game is now, if known
    ready_in_s: int | None = None
    busy_with: str | None = None  # busy: the replay the engine is working on
    elsewhere: bool = False  # processing: another program on this computer is recording the replay


@dataclass(frozen=True)
class ViewerStatus:
    running: bool
    replay: Path | None  # the replay SC2 has loaded
    on_screen: bool  # SC2's window is visible, so the clock could be read
    panel: PanelState | None  # the replay clock, when on screen


@dataclass(frozen=True)
class ReplayToView:
    path: Path
    replay_id: str
    length_seconds: int
    map_hash: str | None  # finds the map file, for moving the camera
    base_build: int | None = None  # the engine that plays it (EngineReplayViewer)
    players: tuple[tuple[int, str], ...] = ()  # (pid, name), for the engine's recording
    length_loops: int | None = None


class ReplayViewer:
    def __init__(
        self,
        screen: Sc2Screen,
        shots_dir: Path,
        *,
        bounds_for: Callable[[str], MapBounds | None],  # e.g. viewer.maps.map_bounds
        max_cache_bytes: int = DEFAULT_MAX_CACHE_BYTES,
        minimap_zoom: Callable[[Path, Rect, Path], None] | None = None,  # (screenshot, region as 0..1 fractions, out)
    ) -> None:
        self._screen = screen
        self._shots_dir = shots_dir
        self._max_cache_bytes = max_cache_bytes
        self._zoom = minimap_zoom or _zoom_minimap
        self._bounds_for = bounds_for
        self._lock = threading.Lock()  # one SC2, one viewer at a time
        self._scanned: str | None = None  # replay_id that SC2 has played through to the end

    @property
    def shots_dir(self) -> Path:
        return self._shots_dir

    def view(self, replay: ReplayToView, moments: list[Moment]) -> ViewResult:
        check_moments(replay, moments)
        with self._lock:
            folder = self._shots_dir / replay.replay_id[:16]
            shots: list[Shot | None] = [self._reuse(folder, m) for m in moments]
            if None in shots:
                status = self._ready(replay)
                if status is not None:
                    return status
                taken: dict[Path, Shot] = {}  # moments that map to the same file are taken once
                for i in sorted(range(len(moments)), key=lambda i: moments[i].seconds):  # one forward pass
                    if shots[i] is None:
                        path = shot_paths(folder, moments[i])[0]
                        if path not in taken:
                            taken[path] = self._take(replay, folder, moments[i])
                        shots[i] = shared_shot(taken[path], moments[i])
                keep = frozenset(f for s in shots if s is not None for f in s.files())
                trim_cache(self._shots_dir, self._max_cache_bytes, keep=keep)
            return ViewResult("ready", tuple(s for s in shots if s is not None))

    def status(self) -> ViewerStatus:
        """Which replay SC2 shows and its clock. Sends no keys or clicks and doesn't
        bring SC2 to the front (the clock is read only if its window is visible)."""
        with self._lock:
            if not self._screen.running():
                return ViewerStatus(False, None, False, None)
            replay = self._screen.open_replay_file()
            if self._screen.window() is None:
                return ViewerStatus(True, replay, False, None)
            return ViewerStatus(True, replay, True, self._panel() if replay is not None else None)

    def close(self) -> Path | None:
        """Quit the replay SC2 shows (SC2 keeps running). Returns it, or None if none was."""
        with self._lock:
            if not self._screen.running():
                return None
            replay = self._screen.open_replay_file()
            if replay is not None:
                self._screen.focus()
                self._quit_replay()
            return replay

    # --- getting SC2 to this replay, fully played through ---

    def _ready(self, replay: ReplayToView) -> ViewResult | None:
        """None when SC2 shows this replay and has played through it; else progress."""
        if not self._screen.running():
            # Starting SC2 here would stop at its login screen; the user starts it from Battle.net.
            raise NotRunningError()
        self._screen.focus()
        self._look()  # stops at the login screen
        showing = self._screen.open_replay_file()
        if showing is not None and _same_file(showing, replay.path):
            # Already open (opening it again would do nothing): make sure it's played through.
            state = self._wait_until_loaded(replay)
            if state.busy and self._playing_through(state, replay):
                return self._progress(state, replay)
            return None if self._scanned == replay.replay_id else self._play_through(replay)
        self._check_handler(replay)  # before quitting the one showing
        if showing is not None:
            self._quit_replay()
        self._scanned = None
        self._send(replay)
        self._wait_until_loaded(replay, reopen=True)
        return self._play_through(replay)

    def _send(self, replay: ReplayToView) -> None:
        self._check_handler(replay)
        if not self._screen.running():  # sent now, it would start SC2 at its login screen; checked last
            raise NotRunningError()
        self._screen.open_replay(replay.path)

    def _check_handler(self, replay: ReplayToView) -> None:
        other = self._screen.other_replay_handler(replay.path)
        if other is not None:
            raise ViewerError(
                f".SC2Replay files open with {other} instead of StarCraft II's SC2Switcher. Ask the user "
                "to set it in Finder (Get Info > Open with > Change All), then call again."
            )

    def _quit_replay(self) -> None:
        """Menu > Quit Replay. SC2 goes back to its menus and stays running."""
        self._scanned = None
        button = self._find_text(QUIT_REPLAY)
        if button is None:  # the menu isn't open yet
            self._screen.press("f10")
            self._screen.sleep(MENU_S)
            button = self._find_text(QUIT_REPLAY)
        if button is None:
            self._screen.press("esc")  # close whatever opened; never click blindly
            raise ViewerError("Couldn't find Quit Replay in StarCraft II's menu")
        window = self._layout().window
        self._screen.click(window.x + button.x + button.w / 2, window.y + button.y + button.h / 2)
        # The file closes before the menus are back; a replay opened in between is dropped.
        deadline = self._screen.now() + QUIT_TIMEOUT_S
        while self._screen.open_replay_file() is not None or self._find_text(*MENU_TABS) is None:
            if self._screen.now() > deadline:
                raise ViewerError(f"StarCraft II didn't leave the replay within {QUIT_TIMEOUT_S} s")
            self._screen.sleep(POLL_S)

    def _find_text(self, *wanted: str) -> Rect | None:
        image = self._shots_dir / "_screen.png"
        self._screen.capture(image)
        for text, box in self._screen.text_boxes(image):
            if text.strip().lower() in wanted:
                return box
        return None

    def _playing_through(self, state: PanelState, replay: ReplayToView) -> bool:
        """Whether this seek is our play-through of this replay (maybe from before a restart)."""
        if self._scanned == replay.replay_id:
            return True
        target = state.seek_target
        if self._scanned is None and target is not None and abs(target - replay.length_seconds * SCAN_TO) <= JUMP_TOLERANCE_S:
            self._scanned = replay.replay_id
            return True
        return False

    def _play_through(self, replay: ReplayToView) -> ViewResult | None:
        """Send SC2 to the end once, so it has checkpoints to jump from everywhere."""
        self._scanned = None
        end = replay.length_seconds * SCAN_TO
        point = self._layout().timeline_point(end, replay.length_seconds)
        self._screen.click(*point)
        clicks, clicked_at = 1, self._screen.now()
        reacted = False
        deadline = clicked_at + SEEK_TIMEOUT_S
        while self._screen.now() < deadline:
            self._screen.sleep(POLL_S)
            state = self._panel()
            if state is not None and state.seeking:
                self._scanned = replay.replay_id
                return self._progress(state, replay)
            if state is not None and state.now >= end - JUMP_TOLERANCE_S:  # it had been played through already
                self._scanned = replay.replay_id
                return None
            reacted = reacted or (state is not None and state.loading)
            # Right after a replay loads, SC2 ignores timeline clicks for a few seconds.
            if not reacted and clicks < PLAY_THROUGH_CLICKS and self._screen.now() - clicked_at >= RECLICK_S:
                self._screen.click(*point)
                clicks, clicked_at = clicks + 1, self._screen.now()
        raise ViewerError("StarCraft II didn't start playing through the replay")

    def _wait_until_loaded(self, replay: ReplayToView, reopen: bool = False) -> PanelState:
        start = self._screen.now()
        deadline = start + OPEN_TIMEOUT_S
        while self._screen.now() < deadline:
            if not self._screen.running():
                raise NotRunningError()
            if reopen and self._screen.now() - start >= REOPEN_AFTER_S and self._screen.open_replay_file() is None:
                self._send(replay)
                reopen = False
            if self._screen.window() is not None:
                state = self._look()
                # While seeking the panel shows the target instead of the length.
                if state is not None and (state.busy or _same_game(state, replay)):
                    self._screen.focus()
                    return state
            self._screen.sleep(1.0)
        raise ViewerError(f"StarCraft II didn't show the replay within {OPEN_TIMEOUT_S} s")

    def _progress(self, state: PanelState, replay: ReplayToView) -> ViewResult:
        target = state.seek_target or replay.length_seconds  # "Loading" shows no target yet
        return ViewResult(
            "fast-forwarding",
            at_seconds=state.now,
            ready_in_s=math.ceil(max(target - state.now, 0) / SEEK_SPEED) + 5,
        )

    # --- one moment ---

    def _take(self, replay: ReplayToView, folder: Path, m: Moment) -> Shot:
        self._go_to(m.seconds, replay.length_seconds)
        if m.center is not None:
            # Looked up only now: SC2 downloads the map file when it opens the replay.
            bounds = self._bounds_for(replay.map_hash) if replay.map_hash else None
            if bounds is None:
                raise ViewerError("Can't move the camera: the map file isn't in SC2's cache, or can't be read")
            self._screen.click(*self._layout().minimap_point(*m.center, bounds))
            self._screen.sleep(CAMERA_SETTLE_S)
        screenshot, minimap = shot_paths(folder, m)
        self._screen.capture(screenshot)
        state = parse_panel(self._screen.read_text(screenshot, self._panel_region()))
        clock_read = state is not None and not state.busy  # while busy the clock shows the target
        shown = state.now if clock_read else m.seconds
        self._zoom(screenshot, self._fraction(self._layout().minimap()), minimap)
        # Only a shot of the right moment, from a known camera position, is reusable.
        if clock_read and m.center is not None and abs(shown - m.seconds) <= REUSE_TOLERANCE_S:
            meta = {"shown_seconds": shown, "note": m.note, "clock_read": True, "center": list(m.center)}
            sidecar(screenshot).write_text(json.dumps(meta))
        else:
            # Its own files: a later call would take this moment again into the same path,
            # replacing the picture this call returns.
            screenshot, minimap = _set_aside(screenshot, minimap)
        return Shot(m, shown, screenshot, minimap, reused=False, clock_read=clock_read)

    def _go_to(self, seconds: int, length: int) -> None:
        """Pause the replay at `seconds`."""
        state = self._idle()
        if not 0 <= seconds - state.now <= PLAY_FORWARD_S:  # a little ahead: just play there
            state = self._jump(max(seconds - LEAD_S, 0), length, state)
            if state.now > seconds:  # landed late; aim earlier
                state = self._jump(max(seconds - 3 * LEAD_S, 0), length, state)
        state = self._pause(state)
        if state.now < seconds:
            self._screen.press("p")
            deadline = self._screen.now() + (seconds - state.now) + 10
            while state.now < seconds and self._screen.now() < deadline:
                self._screen.sleep(POLL_S)
                state = self._panel() or state
            self._screen.press("p")

    def _jump(self, seconds: int, length: int, current: PanelState) -> PanelState:
        layout = self._layout()
        here = layout.timeline_point(current.now, length)[0]
        there = layout.timeline_point(seconds, length)[0]
        if abs(there - here) < HANDLE_PX * layout.scale:
            # Clicking the slider's handle does nothing; step away first.
            away = max(AWAY_S, 3 * HANDLE_PX * length / TIMELINE_PX)
            self._click_timeline(seconds - away if seconds >= away else min(seconds + away, length), length)
        return self._click_timeline(seconds, length)

    def _click_timeline(self, seconds: float, length: int) -> PanelState:
        self._screen.click(*self._layout().timeline_point(seconds, length))
        reacted = False  # a clock that hasn't moved is the old position, not an arrival
        deadline = self._screen.now() + SEEK_TIMEOUT_S
        while self._screen.now() < deadline:
            self._screen.sleep(POLL_S)
            state = self._panel()
            if state is None:
                continue
            if state.busy:
                reacted = True
                continue
            off = abs(state.now - seconds)
            if off <= LANDED_S or (reacted and off <= JUMP_TOLERANCE_S):
                return state
        raise ViewerError(f"StarCraft II didn't reach {_clock(round(seconds))} within {SEEK_TIMEOUT_S} s")

    def _idle(self) -> PanelState:
        """The panel once SC2 isn't loading or seeking."""
        deadline = self._screen.now() + SEEK_TIMEOUT_S
        while self._screen.now() < deadline:
            state = self._panel()
            if state is not None and not state.busy:
                return state
            self._screen.sleep(POLL_S)
        raise ViewerError("StarCraft II stayed busy (loading or seeking)")

    def _pause(self, state: PanelState) -> PanelState:
        """Pause if playing. Only call when SC2 isn't busy: a key press cancels a seek."""
        self._screen.sleep(PLAYING_CHECK_S)
        later = self._panel() or state
        if later.now > state.now:  # the clock moved: it's playing
            self._screen.press("p")
            self._screen.sleep(POLL_S)
            later = self._panel() or later
        return later

    # --- reading the screen ---

    def _layout(self) -> Layout:
        window = self._screen.window()
        if window is None:
            raise ViewerError("StarCraft II has no window on screen")
        return Layout(window)

    def _relative(self, rect: Rect) -> Rect:
        """Screen points -> points within the window."""
        window = self._layout().window
        return Rect(rect.x - window.x, rect.y - window.y, rect.w, rect.h)

    def _fraction(self, rect: Rect) -> Rect:
        """Screen points -> 0..1 fractions of the window (screenshots may be 2x on Retina)."""
        window = self._layout().window
        r = self._relative(rect)
        return Rect(r.x / window.w, r.y / window.h, r.w / window.w, r.h / window.h)

    def _panel_region(self) -> Rect:
        return self._relative(self._layout().panel_text())

    def _look(self) -> PanelState | None:
        """The replay panel's state; raises if SC2 shows its login screen instead."""
        image = self._shots_dir / "_screen.png"
        self._screen.capture(image)
        if is_login_screen(self._screen.read_text(image)):
            raise NeedsLoginError()
        return parse_panel(self._screen.read_text(image, self._panel_region()))

    def _panel(self) -> PanelState | None:
        image = self._shots_dir / "_panel.png"
        self._screen.capture(image)
        return parse_panel(self._screen.read_text(image, self._panel_region()))

    # --- saved screenshots ---

    def _reuse(self, folder: Path, m: Moment) -> Shot | None:
        if m.center is None:  # the camera is wherever it was: not repeatable
            return None
        screenshot, minimap = shot_paths(folder, m)
        meta = sidecar(screenshot)
        if not (screenshot.is_file() and minimap.is_file() and meta.is_file()):
            return None
        saved = json.loads(meta.read_text())
        if not saved.get("clock_read"):  # older shots may carry the time asked for, not the one shown
            return None
        # The saved center: another center that rounds to the same file may have taken it.
        moment = Moment(m.seconds, tuple(saved["center"]), m.note, m.wide)
        return Shot(moment, saved["shown_seconds"], screenshot, minimap, reused=True)


def _same_game(state: PanelState, replay: ReplayToView) -> bool:
    return state.total is not None and abs(state.total - replay.length_seconds) <= 1


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return a.resolve() == b.resolve()


def _clock(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"


def check_moments(replay: ReplayToView, moments: list[Moment]) -> None:
    if not moments:
        raise ValueError("Give at least one moment")
    if len(moments) > MAX_MOMENTS:
        raise ValueError(f"At most {MAX_MOMENTS} moments per call")
    for m in moments:
        if not 0 <= m.seconds <= replay.length_seconds:
            raise ValueError(f"{_clock(m.seconds)} is outside the game (0:00-{_clock(replay.length_seconds)})")


def shot_paths(folder: Path, m: Moment, uncentered: str = "camera") -> tuple[Path, Path]:
    stem = f"{m.seconds // 60:02d}m{m.seconds % 60:02d}s"
    if m.center is not None:
        stem += f"_{round(m.center[0])}_{round(m.center[1])}"
    else:
        stem += f"_{uncentered}"
    if m.wide:
        stem += "_wide"
    return folder / f"{stem}.png", folder / f"{stem}_minimap.png"


def sidecar(screenshot: Path) -> Path:
    return screenshot.with_suffix(".json")


def _set_aside(screenshot: Path, minimap: Path) -> tuple[Path, Path]:
    """Move a shot that won't be reused to file names of its own."""
    stem = f"{screenshot.stem}_{secrets.token_hex(4)}"
    moved = screenshot.with_name(f"{stem}.png"), minimap.with_name(f"{stem}_minimap.png")
    screenshot.replace(moved[0])
    minimap.replace(moved[1])
    return moved


def trim_cache(shots_dir: Path, max_bytes: int, keep: frozenset[Path] = frozenset(), active_s: float = ACTIVE_S) -> None:
    """Delete the oldest files until the folder is within max_bytes. Files in `keep` (what the
    caller is returning) and files written in the last `active_s` (another process may be
    writing them, or about to return them) stay."""
    now = time.time()
    files = []
    for p in shots_dir.rglob("*"):
        try:
            if p.is_file():
                files.append((p.stat().st_mtime, p.stat().st_size, p))
        except FileNotFoundError:  # another process trimmed it meanwhile
            continue
    total = sum(size for _, size, _ in files)
    keep = {k.resolve() for k in keep}
    for mtime, size, p in sorted(files):
        if total <= max_bytes:
            break
        if now - mtime < active_s or p.resolve() in keep:
            continue
        p.unlink(missing_ok=True)
        total -= size


def _zoom_minimap(screenshot: Path, region: Rect, out: Path) -> None:
    """Save an enlarged crop; `region` is in 0..1 fractions of the image."""
    from PIL import Image

    with Image.open(screenshot) as im:
        box = (
            round(region.x * im.width),
            round(region.y * im.height),
            round((region.x + region.w) * im.width),
            round((region.y + region.h) * im.height),
        )
        crop = im.crop(box)
        crop.resize((crop.width * MINIMAP_ZOOM, crop.height * MINIMAP_ZOOM), Image.Resampling.LANCZOS).save(out)
