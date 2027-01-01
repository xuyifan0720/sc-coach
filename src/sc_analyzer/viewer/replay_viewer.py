"""Show moments of a replay in StarCraft II and save screenshots of them.

Watching is slow, so one call takes a list of moments and visits them in a single
forward pass. The first time SC2 reaches a point in a replay it fast-forwards at
about 8x; after that, a jump restores the nearest checkpoint and seeks from there
(seconds, not minutes). So when a replay is first opened, the viewer sends it to
the end once and reports progress until that's done.

SC2 ignores a replay opened while another one is showing, so the viewer quits the
one showing first (menu > Quit Replay; never quitting SC2, which would log out).

A replay plays only in the build that recorded it. Opening an older one makes SC2 hand
it to that version of itself (a new process, after a prompt), and that version exits
when its replay is quit; the current one may come back at its login screen. So every
observation is tied to one SC2 process (`Client`), waits tolerate the gap, nothing is
sent into it, and each outcome is reported as what was seen.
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

from sc_analyzer.viewer.client import Client, ClientProbe, FileProbe, Frame, WindowLostError
from sc_analyzer.viewer.layout import Layout, MapBounds, Rect
from sc_analyzer.viewer.panel import PanelState, is_login_screen, is_replay_desync, parse_panel

SEEK_SPEED = 8.0  # game seconds per second while SC2 fast-forwards (measured)
# One budget for getting to a replay: quitting the one showing, opening this one (including
# a re-sent open or SC2 handing it to another version of itself) and starting the play-through.
OPEN_TIMEOUT_S = 90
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
WAIT_POLL_S = 1.0  # while SC2 loads or changes hands
PLAYING_CHECK_S = 1.2  # watch the clock this long to tell playing from paused
CAMERA_SETTLE_S = 0.4
REUSE_TOLERANCE_S = 2
QUIT_TIMEOUT_S = 20  # an ordinary quit; SC2 exiting or changing hands may take the rest of the budget
MENU_S = 0.6  # for the game menu to appear
QUIT_REPLAY = "quit replay"  # the game menu's button (a live game's menu has no such button)
MENU_TABS = {"campaign", "versus", "replays"}  # SC2's main menus are back
RECLICK_S = 4  # no reaction to the play-through click by then: click again
PLAY_THROUGH_CLICKS = 3
QUIT_CLICKS = 3  # SC2 can ignore Quit Replay too (seen live); same RECLICK_S between clicks
REOPEN_AFTER_S = 25  # SC2 drops a replay opened at the wrong moment; ask again once
# After its older-version prompt is accepted, SC2 stays at its menus a moment, then is gone until the
# other version starts. Only this long without change means it isn't switching (real timing not measured).
HANDOFF_S = 20
STALL_S = 45  # the same busy clock across calls this long: SC2 has stopped
STALL_CONFIRM_S = 3
# "Replay Desync!" dialog title, as fractions of the window (measured at 16:10).
DESYNC_TITLE = (0.30, 0.12, 0.40, 0.19)
MINIMAP_ZOOM = 2
MAX_MOMENTS = 20
DEFAULT_MAX_CACHE_BYTES = 500 * 2**20
ACTIVE_S = 2 * 3600  # files this new may belong to a run still going on (another process's)

_GRANT = (
    "Ask the user to allow it for the app running SC2 Coach (e.g. the terminal or Claude) in System "
    "Settings > Privacy & Security, then restart that app if it still reads as denied, and call again."
)

# For a step the viewer can't do itself. Claude may have computer use where this server doesn't.
_BY_HAND = "with computer use if you have it (click only that button), else ask the user to"


class ViewerError(RuntimeError):
    pass


class NeedsLoginError(ViewerError):
    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "StarCraft II is showing its login screen. Ask the user to log in on the Mac "
            "(SC2 stays logged in while it's running), then call again."
        )


class NotRunningError(ViewerError):
    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "StarCraft II isn't running. Ask the user to start it from Battle.net and log in, "
            "then call again."
        )


class ReplayDesyncError(ViewerError):
    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "StarCraft II shows \"Replay Desync!\": playback of this replay stopped, so there's "
            "nothing to wait for. Check that the replay file is the original (a modified or damaged "
            "file desyncs). Viewing another replay, or close_replay, quits it."
        )


class PlaybackStalledError(ViewerError):
    pass


class MissingPermissionError(ViewerError):
    pass


class _StillAtMenusError(ViewerError):
    """A replay sent by an earlier call hasn't opened, and SC2 isn't switching versions either."""


_LEFT_FOR_LOGIN = (
    "The previous replay closed and StarCraft II is now at its login screen (an older version of "
    "SC2, swapped in for an older replay, exits when its replay ends). The next replay wasn't sent. "
    "Ask the user to log in on the Mac, then call again."
)
_LEFT_STOPPED = (
    "The previous replay closed and StarCraft II exited (an older version of SC2, swapped in for an "
    "older replay, exits when its replay ends). The next replay wasn't sent. Ask the user to start "
    "StarCraft II from Battle.net and log in, then call again."
)


class Sc2Screen(Protocol):
    """What the viewer needs from SC2 and the OS (MacSc2Screen; a fake in tests).

    Observations and input name the SC2 process (`Client`) they're for; the screen
    raises WindowLostError when that process or its window is gone."""

    def permissions(self) -> dict[str, bool | None]: ...  # screen_recording, accessibility; None: unknown
    def client(self) -> ClientProbe: ...
    def window(self, client: Client) -> Rect | None: ...  # screen points
    def focus(self, client: Client, allow_open: bool = True) -> None: ...
    def open_replay(self, path: Path, client: Client) -> None: ...  # ignored by SC2 while another replay is showing
    def other_replay_handler(self, path: Path) -> str | None: ...  # None if `open_replay` reaches SC2
    def open_replay_file(self, client: Client) -> FileProbe: ...  # the replay SC2 has loaded
    def capture(self, path: Path, client: Client) -> Frame: ...
    def read_text(self, frame: Frame, region: Rect | None = None) -> list[str]: ...  # region: window points
    def text_boxes(self, frame: Frame) -> list[tuple[str, Rect]]: ...  # window points
    def press(self, key: str, client: Client) -> None: ...  # "p", "f10", "esc"
    def click(self, x: float, y: float, client: Client) -> None: ...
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
    running: bool | None  # None: couldn't tell
    replay: Path | None  # the replay SC2 has loaded
    on_screen: bool  # SC2's window is visible, so the clock could be read
    panel: PanelState | None  # the replay clock, when on screen
    # "replay", "menu", "login", "desync", "loading", "no_window", "stopped" or "unknown"
    state: str = "unknown"
    client_build: int | None = None  # the running SC2's build, from its folder
    permissions: tuple[tuple[str, bool | None], ...] = ()
    target: Path | None = None  # the replay asked about
    target_build: int | None = None
    warning: str | None = None  # what opening `target` may cost
    detail: str | None = None  # why the state is unknown


@dataclass(frozen=True)
class CloseResult:
    closed: Path | None  # the replay quit; None if none was open
    running: bool | None  # SC2 still running afterwards (None: couldn't tell)
    state: str  # "menu", "login", "stopped", "starting" or "unknown"


@dataclass(frozen=True)
class ReplayToView:
    path: Path
    replay_id: str
    length_seconds: int
    map_hash: str | None  # finds the map file, for moving the camera
    base_build: int | None = None  # the engine that plays it
    players: tuple[tuple[int, str], ...] = ()  # (pid, name), for the engine's recording
    length_loops: int | None = None


@dataclass(frozen=True)
class _Pending:
    """A replay sent to SC2 that hasn't been seen open yet."""

    path: Path
    client: Client  # the SC2 it was sent to
    reported: bool = False  # a call already said SC2 stayed at its menus; the next may send it again


@dataclass(frozen=True)
class _Look:
    """One screenshot of SC2, read: what it shows."""

    frame: Frame
    boxes: tuple[tuple[str, Rect], ...]
    login: bool
    menu: bool  # SC2's main menus
    desync: bool  # the "Replay Desync!" dialog
    panel: PanelState | None


@dataclass(frozen=True)
class _Seen:
    """SC2 as observed once, without touching it."""

    state: str  # as in ViewerStatus.state
    client: Client | None = None
    file: FileProbe | None = None
    look: _Look | None = None
    detail: str | None = None
    running: bool | None = True  # False: confirmed stopped; None: couldn't tell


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
        self._scanned: tuple[int, str] | None = None  # (SC2 process, replay_id) played through to the end
        self._deadline: float | None = None  # the shared budget of the current call's transition
        self._current_pid: int | None = None  # updated when another client accepts the replay
        self._pending: _Pending | None = None  # an open may outlive the call that sent it
        # SC2 processes seen taking over a replay we sent (another version), and the build they took it from
        self._switched: dict[int, int | None] = {}
        self._at_menu: set[int] = set()  # SC2 processes seen at the main menus (started normally)
        self._stall: tuple[tuple, float] | None = None  # (busy clock seen, since when), across calls

    @property
    def shots_dir(self) -> Path:
        return self._shots_dir

    def view(self, replay: ReplayToView, moments: list[Moment]) -> ViewResult:
        check_moments(replay, moments)
        with self._lock:
            folder = self._shots_dir / replay.replay_id[:16]
            shots: list[Shot | None] = [self._reuse(folder, m) for m in moments]
            if None in shots:
                try:
                    ready = self._ready(replay)
                    if isinstance(ready, ViewResult):
                        return ready
                    client = ready
                    self._stall = None
                    taken: dict[Path, Shot] = {}  # moments that map to the same file are taken once
                    for i in sorted(range(len(moments)), key=lambda i: moments[i].seconds):  # one forward pass
                        if shots[i] is None:
                            path = shot_paths(folder, moments[i])[0]
                            if path not in taken:
                                taken[path] = self._take(client, replay, folder, moments[i])
                            shots[i] = shared_shot(taken[path], moments[i])
                except WindowLostError as e:
                    raise self._lost(e) from e
                except (ReplayDesyncError, PlaybackStalledError):
                    self._scanned = None
                    self._stall = None
                    raise
                finally:
                    self._deadline = None
                keep = frozenset(f for s in shots if s is not None for f in s.files())
                trim_cache(self._shots_dir, self._max_cache_bytes, keep=keep)
            return ViewResult("ready", tuple(s for s in shots if s is not None))

    def status(self, target: Path | None = None, target_build: int | None = None) -> ViewerStatus:
        """Which SC2 runs, what it shows and its clock, and what opening `target` may cost.
        Sends no keys or clicks and doesn't bring SC2 to the front (the screen is read only
        if its window is visible and screenshots are allowed)."""
        with self._lock:
            perms = self._screen.permissions()
            seen = self._see(capture=perms.get("screen_recording") is not False)
            c = seen.client
            if c is not None and seen.state == "menu":
                self._at_menu.add(c.pid)
            replay = seen.file.path if seen.file is not None and seen.file.kind == "loaded" else None
            on_screen = c is not None and self._screen.window(c) is not None
            panel = None
            if seen.look is not None and replay is not None and seen.state == "replay":
                panel = seen.look.panel
            return ViewerStatus(
                running=seen.running,
                replay=replay,
                on_screen=on_screen,
                panel=panel,
                state=seen.state,
                client_build=c.build if c is not None else None,
                permissions=tuple(sorted(perms.items())),
                target=target,
                target_build=target_build,
                warning=self._warning(c, replay, target, target_build) if target is not None else None,
                detail=seen.detail,
            )

    def close(self) -> CloseResult:
        """Quit the replay SC2 shows. Reports what SC2 did afterwards: back at its menus,
        at its login screen, or exited (an older version swapped in for an old replay)."""
        with self._lock:
            self._deadline = self._screen.now() + OPEN_TIMEOUT_S
            try:
                probe = self._screen.client()
                if probe.kind == "absent":
                    return CloseResult(None, False, "stopped")
                client = self._known(probe)
                self._current_pid = client.pid
                file = self._file(client)
                if file.kind != "loaded":
                    seen = self._see(capture=self._screen.permissions().get("screen_recording") is not False)
                    return CloseResult(None, seen.running, _close_state(seen.state))
                assert file.path is not None
                self._require_permissions()
                self._focus(client)
                look = self._look(client, panel=False)
                if look.login:
                    raise NeedsLoginError()
                seen, released = self._quit_replay(client, file.path, dialog=look if look.desync else None)
                if not released:
                    raise ViewerError(
                        f"StarCraft II didn't leave the replay within {QUIT_TIMEOUT_S} s (last seen: "
                        f"{_describe(seen)}). If its menu still shows Quit Replay, click it {_BY_HAND}. Then call again."
                    )
                if seen.client is not None and seen.state == "menu":
                    self._at_menu.add(seen.client.pid)
                return CloseResult(file.path, seen.running, _close_state(seen.state))
            except WindowLostError as e:
                raise self._lost(e) from e
            finally:
                self._deadline = None
                self._scanned = None

    # --- getting SC2 to this replay, fully played through ---

    def _ready(self, replay: ReplayToView) -> ViewResult | Client:
        """The SC2 showing this replay, played through; else progress."""
        self._deadline = self._screen.now() + OPEN_TIMEOUT_S
        pending = self._pending
        if pending is not None and _same_file(pending.path, replay.path):
            # A previous call timed out during a handoff. Observe without sending again, also while
            # no SC2 runs: it may be between versions.
            self._require_permissions()
            try:
                client, state = self._await_load(replay, pending.client, sent=False)
                return self._resume(client, state, replay)
            except _StillAtMenusError:
                if not pending.reported:
                    self._pending = replace(pending, reported=True)
                    raise
                self._pending = None  # the caller was told, and it still hasn't opened: send it again
        probe = self._screen.client()
        if probe.kind == "absent":
            self._pending = None
            # Starting SC2 here would stop at its login screen; the user starts it from Battle.net.
            raise NotRunningError()
        client = self._known(probe)
        self._current_pid = client.pid
        self._require_permissions()
        file = self._file(client)
        same = file.kind == "loaded" and file.path is not None and _same_file(file.path, replay.path)
        if not same:
            self._check_handler(replay)  # before quitting the one showing
        self._focus(client)
        look = self._look(client)
        if look.login:
            raise NeedsLoginError()
        if file.kind == "empty":
            if look.desync:
                raise ReplayDesyncError()
            if not look.menu:
                raise ViewerError("StarCraft II isn't at its menus. Check for a prompt or wait for loading to finish, then call again.")
            self._at_menu.add(client.pid)
        if same:
            if look.desync:
                raise ReplayDesyncError()
            client, state = self._await_load(replay, client, sent=False)
            return self._resume(client, state, replay)
        if file.kind == "loaded":
            assert file.path is not None
            client = self._leave(client, file.path, dialog=look if look.desync else None)
        return self._open(replay, client)

    def _resume(self, client: Client, state: PanelState, replay: ReplayToView) -> ViewResult | Client:
        if state.busy and self._playing_through(state, replay, client):
            return self._progress(client, state, replay)
        if self._scanned == (client.pid, replay.replay_id):
            return client
        return self._play_through(client, replay)

    def _open(self, replay: ReplayToView, client: Client) -> ViewResult | Client:
        self._scanned = None
        self._stall = None
        self._send(replay, client)
        client, _ = self._await_load(replay, client, sent=True)
        return self._play_through(client, replay)

    def _leave(self, client: Client, outgoing: Path, dialog: _Look | None) -> Client:
        """Quit the replay showing, on the way to another one. The SC2 at its menus afterwards."""
        seen, released = self._quit_replay(client, outgoing, dialog)
        if seen.state == "menu" and seen.client is not None:
            self._at_menu.add(seen.client.pid)  # the same SC2, or the current version back at its menus
            if self._left() < REOPEN_AFTER_S:
                raise ViewerError(
                    "The previous replay closed and StarCraft II is at its menus, but too little of this "
                    "call's time is left to open the next one. Call view_replay again."
                )
            return seen.client
        raise _after_quit_error(seen, released)

    def _send(self, replay: ReplayToView, client: Client) -> None:
        self._require_permissions()
        self._check_handler(replay)
        self._expect(client)
        if self._file(client).kind != "empty" or self._screen.window(client) is None:
            raise ViewerError("StarCraft II changed before the replay could be sent. Check its status and call again.")
        # Sent to no SC2, the handler would start one at its login screen; checked last.
        self._expect(client)
        if self._left() < REOPEN_AFTER_S:
            raise ViewerError("Too little time remains to send the replay safely. Check its status and call again.")
        self._screen.open_replay(replay.path, client)
        self._pending = _Pending(replay.path, client)

    def _check_handler(self, replay: ReplayToView) -> None:
        other = self._screen.other_replay_handler(replay.path)
        if other is not None:
            raise ViewerError(
                f".SC2Replay files open with {other} instead of StarCraft II's SC2Switcher. Ask the user "
                "to set it in Finder (Get Info > Open with > Change All), then call again."
            )

    def _quit_replay(self, client: Client, outgoing: Path, dialog: _Look | None = None) -> tuple[_Seen, bool]:
        """Quit Replay (in the game menu, or on a "Replay Desync!" dialog), then watch what
        SC2 does. Returns the last observation and whether the replay was confirmed released."""
        self._scanned = None
        self._stall = None
        self._pending = None
        if dialog is not None:
            frame, button = dialog.frame, _desync_quit_button(dialog)
        else:
            frame, button = self._find_text(client, QUIT_REPLAY)
            if button is None:  # the menu isn't open yet
                self._press("f10", client)
                self._screen.sleep(MENU_S)
                frame, button = self._find_text(client, QUIT_REPLAY)
            if button is None:
                self._press("esc", client)  # close whatever opened; never click blindly
                raise ViewerError("Couldn't find Quit Replay in StarCraft II's menu")
        # Right before clicking: the same SC2, the same replay, the window where the button was seen.
        self._expect(client)
        still = self._screen.open_replay_file(client)
        if still.kind != "loaded" or still.path is None or not _same_file(still.path, outgoing):
            raise ViewerError("The replay showing changed before it was quit; nothing was clicked. Call again.")
        if self._screen.window(client) != frame.window:
            raise WindowLostError("StarCraft II's window moved")
        w = frame.window
        self._click(w.x + button.x + button.w / 2, w.y + button.y + button.h / 2, client)
        # The file closes before the menus are back; a replay opened in between is dropped.
        started = clicked_at = self._screen.now()
        clicks = 1
        end = self._capped(started + QUIT_TIMEOUT_S)
        released = False
        while True:
            seen = self._see()
            other = seen.state == "stopped" or (seen.client is not None and seen.client.pid != client.pid)
            if other or (seen.client is not None and seen.file is not None and seen.file.kind == "empty"):
                released = True
            if other or seen.state == "no_window":  # exiting or changing hands: may take the whole budget
                end = self._capped(started + OPEN_TIMEOUT_S)
            if seen.state in ("menu", "login"):
                return seen, released
            if self._screen.now() >= end:
                return seen, released
            if not released and clicks < QUIT_CLICKS and self._screen.now() - clicked_at >= RECLICK_S:
                if self._click_quit_again(client, outgoing, seen):
                    clicks, clicked_at = clicks + 1, self._screen.now()
            self._screen.sleep(POLL_S)

    def _click_quit_again(self, client: Client, outgoing: Path, seen: _Seen) -> bool:
        """Click Quit Replay once more if SC2 ignored the last click: the same SC2 still has the
        same replay open and the button still shows in the latest screenshot. Else do nothing."""
        look = seen.look
        if look is None or seen.client is None or seen.client.pid != client.pid:
            return False
        buttons = [box for text, box in look.boxes if text.strip().lower() == QUIT_REPLAY]
        if len(buttons) != 1:
            return False
        probe = self._screen.client()
        if probe.kind != "found" or probe.client is None or probe.client.pid != client.pid:
            return False
        still = self._screen.open_replay_file(client)
        if still.kind != "loaded" or still.path is None or not _same_file(still.path, outgoing):
            return False
        w = look.frame.window
        if self._screen.window(client) != w:
            return False
        button = buttons[0]
        self._click(w.x + button.x + button.w / 2, w.y + button.y + button.h / 2, client)
        return True

    def _find_text(self, client: Client, wanted: str) -> tuple[Frame, Rect | None]:
        frame = self._screen.capture(self._scratch("_screen.png"), client)
        for text, box in self._screen.text_boxes(frame):
            if text.strip().lower() == wanted:
                return frame, box
        return frame, None

    def _await_load(self, replay: ReplayToView, sent_to: Client, sent: bool) -> tuple[Client, PanelState]:
        """Wait until SC2 shows this replay with a usable panel. After an open is sent SC2 may
        drop it, or hand it to another version of itself: no process, then a new one, then its
        window, then the file. Returns that SC2 and its panel.

        `sent=False`: an earlier call sent it. SC2 being at its menus or gone for a moment may be
        that switch starting, so neither is taken as the outcome before HANDOFF_S."""
        start = self._screen.now()
        cross = _builds_differ(sent_to, replay)
        may_switch = sent_to.build is None or replay.base_build is None or cross
        patience = HANDOFF_S if may_switch else 0
        may_resend = sent and not cross
        changed = False  # a gap or another process: never resend then
        last = _Seen("unknown")
        steady_since = start  # when SC2 was first seen in `last`'s state, without a change since
        while self._screen.now() < self._capped(start + OPEN_TIMEOUT_S):
            seen = self._see()
            if (seen.state, seen.client) != (last.state, last.client):
                steady_since = self._screen.now()
            last = seen
            settled = self._screen.now() - steady_since >= patience
            c = seen.client
            if c is None or c.pid != sent_to.pid or seen.state == "no_window":
                changed = True
            if not sent and settled and seen.state == "stopped":
                self._pending = None
                raise NotRunningError()
            # At the menus of the SC2 it was sent to, or of one restarted since (the version the replay
            # needs may pass through its menus on the way to loading it).
            if not sent and settled and seen.state == "menu" and c is not None and (c == sent_to or _builds_differ(c, replay)):
                raise _StillAtMenusError(
                    "StarCraft II is still at its menus without opening the replay. "
                    "If a prompt to load an older version shows, accept it "
                    f"{_BY_HAND}. Then call again: if the replay still doesn't open, it's sent again."
                )
            if seen.state == "login":  # before accepting a panel or resending
                self._pending = None
                raise NeedsLoginError(
                    "StarCraft II is at its login screen; the replay wasn't opened. Ask the user to log "
                    "in on the Mac, then call again." if sent else None
                )
            f = seen.file
            if c is not None and f is not None and f.kind == "loaded" and f.path is not None and _same_file(f.path, replay.path):
                self._pending = None
                if seen.state == "desync":
                    raise ReplayDesyncError()
                state = seen.look.panel if seen.look is not None else None  # no look: the window went away
                if not _builds_differ(c, replay) and state is not None and (state.busy or _same_game(state, replay)):
                    if c.pid != sent_to.pid and cross and c.build == replay.base_build:
                        self._switched[c.pid] = sent_to.build
                    self._current_pid = c.pid
                    self._focus(c, transition=changed)
                    return c, state
            elif (
                may_resend and not changed and c is not None and seen.state == "menu"
                and self._screen.now() - start >= REOPEN_AFTER_S and self._left() >= REOPEN_AFTER_S
            ):
                self._send(replay, c)
                may_resend = False
            self._screen.sleep(WAIT_POLL_S)
        settled = self._screen.now() - steady_since >= patience
        if last.state == "stopped" and not settled:  # still pending
            raise ViewerError(
                "No StarCraft II is running right now, but it may be switching to the version this replay "
                "needs. Call again in a few seconds."
            )
        # Allow a fresh attempt after a passive retry spent its budget ending at a menu.
        # Keep waiting across calls for a window, prompt, or a replacement still loading.
        if (last.state == "stopped" or (last.file is not None and last.file.kind == "loaded")
                or (last.state == "menu" and ((not sent and settled) or (last.client == sent_to and not may_switch)))):
            self._pending = None
        raise _load_timeout(last, replay, cross)

    def _playing_through(self, state: PanelState, replay: ReplayToView, client: Client) -> bool:
        """Whether this seek is our play-through of this replay (maybe from before a restart)."""
        if self._scanned == (client.pid, replay.replay_id):
            return True
        target = state.seek_target
        if self._scanned is None and target is not None and abs(target - replay.length_seconds * SCAN_TO) <= JUMP_TOLERANCE_S:
            self._scanned = (client.pid, replay.replay_id)
            return True
        return False

    def _play_through(self, client: Client, replay: ReplayToView) -> ViewResult | Client:
        """Send SC2 to the end once, so it has checkpoints to jump from everywhere."""
        self._scanned = None
        self._stall = None
        end = replay.length_seconds * SCAN_TO
        started = self._screen.now()
        deadline = self._capped(started + SEEK_TIMEOUT_S)
        cut_short = deadline < started + SEEK_TIMEOUT_S
        if started < deadline:
            point = self._layout(client).timeline_point(end, replay.length_seconds)
            self._click(*point, client)
            clicks, clicked_at = 1, self._screen.now()
            reacted = False
            while self._screen.now() < deadline:
                self._screen.sleep(POLL_S)
                state = self._panel(client)
                if state is not None and state.seeking:
                    self._scanned = (client.pid, replay.replay_id)
                    return self._progress(client, state, replay)
                if state is not None and state.now >= end - JUMP_TOLERANCE_S:  # it had been played through already
                    self._scanned = (client.pid, replay.replay_id)
                    return client
                reacted = reacted or (state is not None and state.loading)
                # Right after a replay loads, SC2 ignores timeline clicks for a few seconds.
                if (not reacted and clicks < PLAY_THROUGH_CLICKS and self._screen.now() - clicked_at >= RECLICK_S
                        and self._screen.now() < deadline):
                    self._click(*point, client)
                    clicks, clicked_at = clicks + 1, self._screen.now()
        if cut_short:
            raise ViewerError("The replay is loaded. Call view_replay again with the same moments to continue.")
        raise ViewerError("StarCraft II didn't start playing through the replay")

    def _progress(self, client: Client, state: PanelState, replay: ReplayToView) -> ViewResult | Client:
        """Fast-forwarding, with an estimate; unless the same busy clock has been seen for a while."""
        key = (client.pid, str(replay.path), state.now, state.seek_target, state.loading)
        now = self._screen.now()
        if self._stall is None or self._stall[0] != key:
            self._stall = (key, now)
        elif now - self._stall[1] >= STALL_S:
            since = self._stall[1]
            self._screen.sleep(STALL_CONFIRM_S)
            again = self._panel(client)
            if again is not None and (again.now, again.seek_target, again.loading) == key[2:]:
                self._stall = None
                self._scanned = None
                raise PlaybackStalledError(
                    f"StarCraft II's replay clock has stood at {_clock(state.now)} for {round(self._screen.now() - since)} s "
                    "while it says it's busy, so playback seems stuck. Ask the user to check SC2 on the Mac "
                    "(a dialog may be open); close_replay or viewing another replay quits it."
                )
            if again is not None:
                if not again.busy:
                    self._stall = None
                    return client
                state = again
                self._stall = ((client.pid, str(replay.path), again.now, again.seek_target, again.loading), self._screen.now())
        target = state.seek_target or replay.length_seconds  # "Loading" shows no target yet
        return ViewResult(
            "fast-forwarding",
            at_seconds=state.now,
            ready_in_s=math.ceil(max(target - state.now, 0) / SEEK_SPEED) + 5,
        )

    # --- one moment ---

    def _take(self, client: Client, replay: ReplayToView, folder: Path, m: Moment) -> Shot:
        self._go_to(client, m.seconds, replay.length_seconds)
        if m.center is not None:
            # Looked up only now: SC2 downloads the map file when it opens the replay.
            bounds = self._bounds_for(replay.map_hash) if replay.map_hash else None
            if bounds is None:
                raise ViewerError("Can't move the camera: the map file isn't in SC2's cache, or can't be read")
            self._click(*self._layout(client).minimap_point(*m.center, bounds), client)
            self._screen.sleep(CAMERA_SETTLE_S)
        screenshot, minimap = shot_paths(folder, m)
        # Taken under a name of its own and moved into place only once it's known to be good:
        # a desynced frame must not replace an earlier picture.
        token = secrets.token_hex(4)
        # export_images only accepts direct children of a replay folder, even after a crash.
        staging = folder / ".pending"
        staged = staging / f"{screenshot.stem}.{token}.png"
        staged_minimap = staging / f"{screenshot.stem}.{token}_minimap.png"
        try:
            frame = self._screen.capture(staged, client)
            if self._desync_on(frame):
                raise ReplayDesyncError()
            state = parse_panel(self._screen.read_text(frame, self._panel_region(frame)))
            clock_read = state is not None and not state.busy  # while busy the clock shows the target
            shown = state.now if clock_read else m.seconds
            layout = Layout(frame.window)
            self._zoom(staged, _fraction(frame.window, layout.minimap()), staged_minimap)
            # Only a shot of the right moment, from a known camera position, is reusable.
            if clock_read and m.center is not None and abs(shown - m.seconds) <= REUSE_TOLERANCE_S:
                sidecar(screenshot).unlink(missing_ok=True)
                staged.replace(screenshot)
                staged_minimap.replace(minimap)
                meta = {"shown_seconds": shown, "note": m.note, "clock_read": True, "center": list(m.center)}
                sidecar(screenshot).write_text(json.dumps(meta))
            else:
                # Its own files: a later call would take this moment again into the same path,
                # replacing the picture this call returns.
                screenshot, minimap = _own_names(screenshot, minimap)
                staged.replace(screenshot)
                staged_minimap.replace(minimap)
        finally:
            staged.unlink(missing_ok=True)
            staged_minimap.unlink(missing_ok=True)
        return Shot(m, shown, screenshot, minimap, reused=False, clock_read=clock_read)

    def _go_to(self, client: Client, seconds: int, length: int) -> None:
        """Pause the replay at `seconds`."""
        state = self._idle(client)
        if not 0 <= seconds - state.now <= PLAY_FORWARD_S:  # a little ahead: just play there
            state = self._jump(client, max(seconds - LEAD_S, 0), length, state)
            if state.now > seconds:  # landed late; aim earlier
                state = self._jump(client, max(seconds - 3 * LEAD_S, 0), length, state)
        state = self._pause(client, state)
        if state.now < seconds:
            self._press("p", client)
            deadline = self._screen.now() + (seconds - state.now) + 10
            moved_at, checked = self._screen.now(), True
            frame: Frame | None = None
            while state.now < seconds and self._screen.now() < deadline:
                self._screen.sleep(POLL_S)
                # Panel only while it plays (each look costs time); the dialog title only
                # when the clock looks wrong: gone, busy or not moving.
                read, frame = self._read_panel(client)
                if read is not None and read.now > state.now:
                    moved_at = self._screen.now()
                suspicious = read is None or read.busy or self._screen.now() - moved_at >= PLAYING_CHECK_S
                checked = suspicious
                if suspicious and self._desync_on(frame):
                    raise ReplayDesyncError()
                state = read or state
            if frame is not None and not checked and self._desync_on(frame):  # before the pause and the shot
                raise ReplayDesyncError()
            self._press("p", client)

    def _jump(self, client: Client, seconds: int, length: int, current: PanelState) -> PanelState:
        layout = self._layout(client)
        here = layout.timeline_point(current.now, length)[0]
        there = layout.timeline_point(seconds, length)[0]
        if abs(there - here) < HANDLE_PX * layout.scale:
            # Clicking the slider's handle does nothing; step away first.
            away = max(AWAY_S, 3 * HANDLE_PX * length / TIMELINE_PX)
            self._click_timeline(client, seconds - away if seconds >= away else min(seconds + away, length), length)
        return self._click_timeline(client, seconds, length)

    def _click_timeline(self, client: Client, seconds: float, length: int) -> PanelState:
        self._click(*self._layout(client).timeline_point(seconds, length), client)
        reacted = False  # a clock that hasn't moved is the old position, not an arrival
        deadline = self._screen.now() + SEEK_TIMEOUT_S
        while self._screen.now() < deadline:
            self._screen.sleep(POLL_S)
            state = self._panel(client)
            if state is None:
                continue
            if state.busy:
                reacted = True
                continue
            off = abs(state.now - seconds)
            if off <= LANDED_S or (reacted and off <= JUMP_TOLERANCE_S):
                return state
        raise ViewerError(f"StarCraft II didn't reach {_clock(round(seconds))} within {SEEK_TIMEOUT_S} s")

    def _idle(self, client: Client) -> PanelState:
        """The panel once SC2 isn't loading or seeking."""
        deadline = self._screen.now() + SEEK_TIMEOUT_S
        while self._screen.now() < deadline:
            state = self._panel(client)
            if state is not None and not state.busy:
                return state
            self._screen.sleep(POLL_S)
        raise ViewerError("StarCraft II stayed busy (loading or seeking)")

    def _pause(self, client: Client, state: PanelState) -> PanelState:
        """Pause if playing. Only call when SC2 isn't busy: a key press cancels a seek."""
        self._screen.sleep(PLAYING_CHECK_S)
        later = self._panel(client) or state
        if later.now > state.now:  # the clock moved: it's playing
            self._press("p", client)
            self._screen.sleep(POLL_S)
            later = self._panel(client) or later
        return later

    # --- which SC2, and acting on it ---

    def _known(self, probe: ClientProbe) -> Client:
        """The SC2 a probe found, or why it can't be used (never "not running" unless confirmed)."""
        if probe.kind == "found" and probe.client is not None:
            return probe.client
        if probe.kind == "ambiguous":
            raise ViewerError(
                f"Can't tell which StarCraft II to use ({probe.detail}). If one is closing or starting, "
                "wait a few seconds and call again."
            )
        raise ViewerError(f"Couldn't check whether StarCraft II is running ({probe.detail or probe.kind}).")

    def _file(self, client: Client) -> FileProbe:
        file = self._screen.open_replay_file(client)
        if file.kind in ("loaded", "empty"):
            return file
        raise ViewerError(
            f"Couldn't tell which replay StarCraft II has open ({file.detail or file.kind}); nothing was "
            "sent to it. Call again."
        )

    def _expect(self, client: Client) -> None:
        """Right before acting: `client` is still the SC2."""
        probe = self._screen.client()
        if probe.kind == "absent":
            raise NotRunningError()
        if probe.kind != "found" or probe.client is None or probe.client.pid != client.pid:
            raise WindowLostError("StarCraft II changed")

    def _focus(self, client: Client, *, transition: bool = False) -> None:
        # The fallback can start SC2, so exclude pending opens and replacement clients.
        allow_open = (not transition and client.pid == self._current_pid and client.pid not in self._switched
                      and self._pending is None and self._screen.window(client) is not None)
        self._screen.focus(client, allow_open=allow_open)

    def _press(self, key: str, client: Client) -> None:
        self._require_permissions()
        self._screen.press(key, client)

    def _click(self, x: float, y: float, client: Client) -> None:
        self._require_permissions()
        self._screen.click(x, y, client)

    def _require_permissions(self) -> None:
        perms = self._screen.permissions()
        missing = []
        if perms.get("screen_recording") is False:
            missing.append("Screen Recording (for screenshots)")
        if perms.get("accessibility") is False:
            missing.append("Accessibility (for keys and clicks)")
        if missing:
            raise MissingPermissionError(f"Missing macOS permission: {' and '.join(missing)}. {_GRANT}")

    def _capped(self, t: float) -> float:
        return t if self._deadline is None else min(t, self._deadline)

    def _left(self) -> float:
        return float("inf") if self._deadline is None else self._deadline - self._screen.now()

    def _lost(self, e: WindowLostError) -> ViewerError:
        """Explain SC2 (or its window) disappearing outside a wait for it."""
        self._scanned = None
        probe = self._screen.client()
        if probe.kind == "absent":
            return NotRunningError(
                "StarCraft II closed while the viewer was using it. Ask the user to start it from "
                "Battle.net and log in, then call again."
            )
        if probe.kind == "found" and probe.client is not None and probe.client.pid != self._current_pid:
            return ViewerError(
                "StarCraft II changed while the viewer was using it (another version took over, or it "
                "restarted). Nothing more was sent to it. Call again."
            )
        return ViewerError(f"StarCraft II's window went away ({e}). Make sure SC2 is on screen, then call again.")

    def _warning(self, c: Client | None, loaded: Path | None, target: Path, target_build: int | None) -> str | None:
        """What opening `target` may cost (for relaying before view_replay)."""
        group = " Group the moments you need from each replay into as few calls as possible."
        if loaded is not None and _same_file(loaded, target):
            return None
        differ = c is not None and c.build is not None and target_build is not None and c.build != target_build
        if c is not None and loaded is not None:  # the replay showing is quit first
            switched = c.pid in self._switched
            # An SC2 older than a replay the user has isn't their current one.
            older = differ and c.build < target_build and c.pid not in self._at_menu
            if switched or older:
                home = self._switched.get(c.pid)  # the build that comes back, when seen
                # It plays in the version running now, or in another one than comes back.
                again = target_build is not None and (not differ or (home is not None and home != target_build))
                return (
                    f"The StarCraft II running{f' (build {c.build})' if c.build is not None else ''} "
                    f"{'was' if switched else 'seems to have been'} swapped in for the older replay it shows. "
                    "If new screenshots are needed, leaving that replay may close SC2 and need another login "
                    "before this one can be opened."
                    + (f" This replay is from build {target_build}, so SC2 may then switch versions for it (it may "
                       "ask first), and leaving it later may need a login too." if again else "") + group
                )
        if differ:
            return (
                f"This replay is from build {target_build}; the StarCraft II running is build {c.build}. If new "
                "screenshots are needed, SC2 may switch to that version (it may ask first), and leaving that "
                "replay later may close SC2 and need another login." + group
            )
        if c is None or loaded is None:
            return None
        if c.pid not in self._at_menu:
            return (
                "If new screenshots are needed, the replay showing is quit first. If this StarCraft II is an "
                "older version swapped in for an old replay, that may close it and need another login." + group
            )
        return None

    # --- reading the screen ---

    def _scratch(self, name: str) -> Path:
        return self._shots_dir / name

    def _see(self, capture: bool = True) -> _Seen:
        """SC2 as it is now, without touching it. `capture=False`: process and file only."""
        probe = self._screen.client()
        if probe.kind == "absent":
            return _Seen("stopped", running=False)
        if probe.kind != "found" or probe.client is None:  # several SC2s still run; a failed probe can't tell
            return _Seen("unknown", detail=probe.detail or probe.kind, running=True if probe.kind == "ambiguous" else None)
        c = probe.client
        file = self._screen.open_replay_file(c)
        loaded = file.kind == "loaded"
        if self._screen.window(c) is None:
            return _Seen("no_window", c, file)
        if not capture:
            return _Seen("replay" if loaded else "unknown", c, file, detail=None if loaded else "no Screen Recording permission")
        try:
            look = self._look(c, panel=loaded)
        except WindowLostError:
            return _Seen("no_window", c, file)
        if look.login:
            state = "login"
        elif look.desync:
            state = "desync"
        elif loaded:
            state = "replay"
        elif file.kind == "empty":
            state = "menu" if look.menu else "loading"
        else:
            return _Seen("unknown", c, file, look, detail=file.detail or file.kind)
        return _Seen(state, c, file, look)

    def _look(self, client: Client, panel: bool = True) -> _Look:
        """One screenshot, read once in full (login, menus, a desync dialog) and once at the panel."""
        frame = self._screen.capture(self._scratch("_screen.png"), client)
        boxes = tuple(self._screen.text_boxes(frame))
        lines = [text for text, _ in boxes]
        title = self._title_region(frame)
        desync = is_replay_desync([text for text, box in boxes if _inside(box, title)])
        state = parse_panel(self._screen.read_text(frame, self._panel_region(frame))) if panel else None
        return _Look(
            frame, boxes, is_login_screen(lines), any(t.strip().lower() in MENU_TABS for t in lines), desync, state
        )

    def _read_panel(self, client: Client) -> tuple[PanelState | None, Frame]:
        frame = self._screen.capture(self._scratch("_panel.png"), client)
        return parse_panel(self._screen.read_text(frame, self._panel_region(frame))), frame

    def _panel(self, client: Client) -> PanelState | None:
        """The replay panel, from a frame that doesn't show a "Replay Desync!" dialog."""
        state, frame = self._read_panel(client)
        if self._desync_on(frame):
            raise ReplayDesyncError()
        return state

    def _desync_on(self, frame: Frame) -> bool:
        return is_replay_desync(self._screen.read_text(frame, self._title_region(frame)))

    def _layout(self, client: Client) -> Layout:
        window = self._screen.window(client)
        if window is None:
            raise WindowLostError("StarCraft II has no window on screen")
        return Layout(window)

    def _panel_region(self, frame: Frame) -> Rect:
        """The panel's text, in the frame's window points."""
        r = Layout(frame.window).panel_text()
        return Rect(r.x - frame.window.x, r.y - frame.window.y, r.w, r.h)

    def _title_region(self, frame: Frame) -> Rect:
        x, y, w, h = DESYNC_TITLE
        return Rect(x * frame.window.w, y * frame.window.h, w * frame.window.w, h * frame.window.h)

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


def _builds_differ(client: Client, replay: ReplayToView) -> bool:
    return client.build is not None and replay.base_build is not None and client.build != replay.base_build


def _inside(box: Rect, area: Rect) -> bool:
    cx, cy = box.x + box.w / 2, box.y + box.h / 2
    return area.x <= cx <= area.x + area.w and area.y <= cy <= area.y + area.h


def _fraction(window: Rect, rect: Rect) -> Rect:
    """Screen points -> 0..1 fractions of the window (screenshots may be 2x on Retina)."""
    return Rect((rect.x - window.x) / window.w, (rect.y - window.y) / window.h, rect.w / window.w, rect.h / window.h)


def _desync_quit_button(look: _Look) -> Rect:
    """The one Quit Replay button on a "Replay Desync!" dialog, from the same screenshot."""
    buttons = [box for text, box in look.boxes if text.strip().lower() == QUIT_REPLAY]
    if len(buttons) != 1:
        raise ReplayDesyncError(
            "StarCraft II shows \"Replay Desync!\" on the replay that's open, and its Quit Replay button "
            "couldn't be found for certain, so nothing was clicked. Ask the user to click Quit Replay on "
            "that dialog, then call again."
        )
    return buttons[0]


def _describe(seen: _Seen) -> str:
    return {
        "stopped": "StarCraft II not running",
        "no_window": "StarCraft II running without a window on screen (starting, or another version taking over)",
        "login": "the login screen",
        "menu": "the main menus",
        "replay": "a replay open",
        "desync": "a \"Replay Desync!\" dialog",
        "loading": "neither a replay nor the main menus (loading, or a prompt)",
    }.get(seen.state, f"couldn't tell ({seen.detail})" if seen.detail else "couldn't tell")


def _close_state(state: str) -> str:
    return {"menu": "menu", "login": "login", "stopped": "stopped", "no_window": "starting"}.get(state, "unknown")


def _after_quit_error(seen: _Seen, released: bool) -> ViewerError:
    """Leaving a replay on the way to another didn't end at SC2's menus."""
    if seen.state == "login":
        return NeedsLoginError(_LEFT_FOR_LOGIN)
    if seen.state == "stopped":
        return NotRunningError(_LEFT_STOPPED)
    if not released:
        return ViewerError(
            f"StarCraft II didn't leave the replay within {QUIT_TIMEOUT_S} s (last seen: {_describe(seen)}). "
            f"If its menu still shows Quit Replay, click it {_BY_HAND}. Then call again."
        )
    return ViewerError(
        f"The previous replay closed, but StarCraft II didn't get back to its menus (last seen: {_describe(seen)}). "
        "The next replay wasn't sent. Check StarCraft II on the Mac, then call again."
    )


def _load_timeout(seen: _Seen, replay: ReplayToView, cross: bool) -> ViewerError:
    """The replay didn't show in time: say what was seen last."""
    prompt = f" If SC2 shows a prompt to load an older version, accept it {_BY_HAND}."
    if seen.state == "stopped":
        return NotRunningError(
            "StarCraft II closed after the replay was sent and didn't come back"
            + (" (opening a replay from another version swaps SC2 for that version)" if cross else "")
            + ". Ask the user to start it from Battle.net and log in, then call again."
        )
    f = seen.file
    if f is not None and f.kind == "loaded" and f.path is not None and not _same_file(f.path, replay.path):
        return ViewerError(f"StarCraft II has another replay open ({f.path.name}), not the one asked for. Call again.")
    if seen.client is not None and f is not None and f.kind == "loaded" and _builds_differ(seen.client, replay):
        return ViewerError(
            f"The replay is open in StarCraft II build {seen.client.build}, but it's from build {replay.base_build}."
            + prompt + " Then call again."
        )
    return ViewerError(
        f"StarCraft II didn't show the replay within {OPEN_TIMEOUT_S} s (last seen: {_describe(seen)})." + prompt
        + " Then call again."
    )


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


def _own_names(screenshot: Path, minimap: Path) -> tuple[Path, Path]:
    """File names of its own for a shot that won't be reused."""
    stem = f"{screenshot.stem}_{secrets.token_hex(4)}"
    return screenshot.with_name(f"{stem}.png"), minimap.with_name(f"{stem}_minimap.png")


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
