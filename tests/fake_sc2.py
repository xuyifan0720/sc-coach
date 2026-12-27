"""A simulated StarCraft II replay screen for viewer tests.

Time passes only when the viewer sleeps. Besides the replay screen it models what changes
when SC2 hands a replay to another version of itself: the process (pid and build), its
window, the file it has open, the login screen, a "Replay Desync!" dialog and the macOS
permissions, with scripted events at fake times.
"""

from pathlib import Path
from typing import Callable

from PIL import Image

from sc_analyzer.viewer import Rect
from sc_analyzer.viewer.client import Client, ClientProbe, FileProbe, Frame, WindowLostError
from sc_analyzer.viewer.replay_viewer import SEEK_SPEED

WINDOW = Rect(0, 0, 1920, 1200)
CHECKPOINT_S = 120  # SC2 restores the nearest earlier checkpoint, then seeks to the target
QUIT_BUTTON = Rect(887, 491, 145, 20)  # "Quit Replay" in the game menu
DIALOG_QUIT = Rect(887, 491, 145, 20)  # "Quit Replay" on the "Replay Desync!" dialog
TITLE_BOX = Rect(820, 250, 280, 40)  # the dialog's title
MENU_LINES = ("Options", "Quit Replay", "Return to Game")
DIALOG_LINES = ("Options", "Load", "Quit Replay")


class FakeSc2:
    """Just enough of SC2: a clock, fast-forwarding, the timeline, pause, the menu, and its process."""

    def __init__(
        self,
        length: int,
        running: bool = True,
        login: bool = False,
        click_error_s: int = -3,
        showing: Path | None = None,  # a replay already loaded
        handler: str | None = None,  # another app .SC2Replay files open with
        pid: int = 100,
        build: int | None = 98745,
    ):
        self.length = length
        self.is_running = running
        self.pid = pid
        self.build = build
        self.login = login
        self.handler = handler
        self.click_error_s = click_error_s  # where a timeline click lands, relative to the aim
        self.loaded: Path | None = None
        self.t = 0.0  # fake wall clock
        self.game = 0.0  # replay clock
        self.played_to = 0.0  # SC2 can jump instantly anywhere up to here
        self.seek_target: float | None = None
        self.playing = False
        self.opened: list[Path] = []
        self.camera_clicks: list[tuple[float, float]] = []
        self.loading_reads = 0  # captures that still show "Loading" after a jump
        self.timeline_clicks = 0
        self.menu_open = False
        self.drop_opens = 0  # like SC2 right after leaving a replay: the open is lost
        self.ignore_clicks = 0  # like SC2 right after loading a replay: timeline clicks do nothing
        self.ignore_quit_clicks = 0  # Quit Replay does nothing and its menu or dialog stays open
        self.keys: list[str] = []
        self.inputs: list[tuple] = []  # every key, click and open, in order
        self.shot_lines: list[str] | None = None  # what a moment's screenshot shows instead, e.g. an unreadable clock
        self.captured: list[Path] = []  # moments' screenshots (staged), in order
        self.scratch: list[Path] = []  # the viewer's own looks at the screen
        self.focused = 0
        self.focus_calls: list[bool] = []  # allow_open per focus
        self.in_front = False
        self.window_visible = True
        self.desync = False  # "Replay Desync!" is showing; the clock is frozen
        self.frozen = False  # the clock stops without any dialog SC2 can be seen showing
        self.desync_quit_button = True  # the dialog's Quit Replay can be read
        self.desync_on_open = False  # the next replay loaded desyncs at once
        self.perms: dict[str, bool | None] = {"screen_recording": True, "accessibility": True}
        self.replay_builds: dict[Path, int] = {}  # replays from another build: opening one swaps SC2
        self.handoff = (3.0, 4.0, 5.0)  # after an open: no SC2 for this long, then no window, then no file
        self.quit_exits = False  # this SC2 exits when its replay is quit (an older version)
        self.after_exit: tuple[float, int, int | None] | None = None  # (delay, pid, build): a SC2 comes back at login
        self.client_probes: list[ClientProbe] = []  # scripted answers to client(), used first
        self.file_probes: list[FileProbe] = []  # scripted answers to open_replay_file()
        self.events: list[tuple[float, Callable[[], None]]] = []
        self._captures: dict[Path, list[tuple[str, Rect]]] = {}
        if showing is not None:
            self.loaded = showing

    # time passes only when the viewer sleeps
    def now(self) -> float:
        return self.t

    def at(self, t: float, event: Callable[[], None]) -> None:
        self.events.append((t, event))
        self.events.sort(key=lambda e: e[0])

    def sleep(self, seconds: float) -> None:
        self.t += seconds
        while self.events and self.events[0][0] <= self.t:
            _, event = self.events.pop(0)
            event()
        if self.desync or self.frozen or not self.is_running:
            return
        if self.seek_target is not None:
            self.game = min(self.game + SEEK_SPEED * seconds, self.seek_target)
            if self.game >= self.seek_target:
                self.seek_target = None
        elif self.playing:
            self.game = min(self.game + seconds, self.length)
        self.played_to = max(self.played_to, self.game)

    # --- the process ---

    def permissions(self) -> dict[str, bool | None]:
        return dict(self.perms)

    def client(self) -> ClientProbe:
        if self.client_probes:
            return self.client_probes.pop(0)
        if not self.is_running:
            return ClientProbe("absent")
        return ClientProbe("found", Client(self.pid, self.build))

    def _alive(self, client: Client) -> bool:
        return self.is_running and client.pid == self.pid

    def _require(self, client: Client) -> None:
        if not self._alive(client):
            raise WindowLostError("StarCraft II changed or closed")

    def window(self, client: Client) -> Rect | None:
        return WINDOW if self._alive(client) and self.window_visible else None

    def focus(self, client: Client, allow_open: bool = True) -> None:
        self._require(client)
        self.focused += 1
        self.focus_calls.append(allow_open)
        self.in_front = True

    def open_replay_file(self, client: Client) -> FileProbe:
        if self.file_probes:
            return self.file_probes.pop(0)
        if not self._alive(client):
            return FileProbe("failed", detail="no such process")
        return FileProbe("loaded", self.loaded) if self.loaded is not None else FileProbe("empty")

    def other_replay_handler(self, path: Path) -> str | None:
        return self.handler

    def open_replay(self, path: Path, client: Client) -> None:
        self._require(client)  # like MacSc2Screen: never sent to no SC2 (that would start one)
        self.opened.append(path)
        self.inputs.append(("open", path))
        if self.loaded is not None:  # like SC2: ignored while a replay is showing
            return
        if self.drop_opens:
            self.drop_opens -= 1
            return
        if self.login:
            return
        build = self.replay_builds.get(path)
        if build is not None and build != self.build:
            self._hand_off(path, build)
            return
        self._load(path)

    def _load(self, path: Path) -> None:
        self.loaded, self.game, self.played_to, self.seek_target, self.playing = path, 0, 0, None, True
        if self.desync_on_open:
            self.desync, self.seek_target, self.desync_on_open = True, 531, False

    def _hand_off(self, path: Path, build: int) -> None:
        """Like SC2Switcher with a replay from another build: this SC2 exits, that version starts."""
        gap, window, file = self.handoff
        self.is_running, self.in_front = False, False

        def start() -> None:
            self.pid, self.build, self.is_running, self.window_visible = self.pid + 1, build, True, False
            self.quit_exits = True  # an older version exits when its replay is quit

        def show() -> None:
            self.window_visible = True

        self.at(self.t + gap, start)
        self.at(self.t + gap + window, show)
        self.at(self.t + gap + window + file, lambda: self._load(path))

    def _exit_after_quit(self) -> None:
        self.is_running, self.in_front, self.loaded = False, False, None
        if self.after_exit is not None:
            delay, pid, build = self.after_exit

            def back_at_login() -> None:
                self.pid, self.build, self.is_running, self.window_visible = pid, build, True, True
                self.login, self.quit_exits = True, False

            self.at(self.t + delay, back_at_login)

    # --- the screen ---

    def _lines(self) -> list[tuple[str, Rect]]:
        box = Rect(0, 0, 10, 10)
        if self.login:
            return [(t, box) for t in ("STARCRAFT", "Password", "Keep me logged in", "Log in")]
        if self.loaded is None:
            return [(t, box) for t in ("CAMPAIGN", "VERSUS", "REPLAYS")]
        if self.desync:
            dialog = [("Replay Desync!", TITLE_BOX)] + [
                (t, DIALOG_QUIT if t == "Quit Replay" else box)
                for t in DIALOG_LINES
                if t != "Quit Replay" or self.desync_quit_button
            ]
            return dialog + [(f"{_clock(self.game)} > {_clock(self.seek_target or self.length)}", box), ("Seeking", box)]
        if self.loading_reads > 0:  # shows the target, not the clock
            self.loading_reads -= 1
            return [(f"{_clock(self.loading_target)} / {_clock(self.length)}", box), ("Loading", box)]
        menu = [(t, QUIT_BUTTON if t == "Quit Replay" else box) for t in MENU_LINES] if self.menu_open else []
        now = _clock(self.game)
        if self.seek_target is not None:
            return menu + [(f"{now} > {_clock(self.seek_target)}", box), ("Seeking", box)]
        return menu + [(f"{now} / {_clock(self.length)}", box), ("Faster", box)]

    def capture(self, path: Path, client: Client) -> Frame:
        if self.window(client) is None:
            raise WindowLostError("StarCraft II has no window on screen")
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (192, 120)).save(path)
        self._captures[path] = self._lines()
        if path.name.startswith("_"):  # the viewer's own looks: "_screen.png", "_panel.png"
            self.scratch.append(path)
        else:  # a moment's screenshot, taken under a staging name
            self.captured.append(path)
            if self.shot_lines is not None and not self.desync:
                self._captures[path] = [(t, Rect(0, 0, 10, 10)) for t in self.shot_lines]
        return Frame(path, client, WINDOW, 1)

    def read_text(self, frame: Frame, region: Rect | None = None) -> list[str]:
        self._require(frame.client)
        lines = self._captures[frame.path]
        if region is None:
            return [t for t, _ in lines]
        if region.y < 600:  # the dialog title area
            return [t for t, box in lines if box == TITLE_BOX]
        return [t for t, box in lines if t not in MENU_LINES + DIALOG_LINES and box != TITLE_BOX]  # the panel

    def text_boxes(self, frame: Frame) -> list[tuple[str, Rect]]:
        self._require(frame.client)
        return list(self._captures[frame.path])

    def press(self, key: str, client: Client) -> None:
        self._require(client)
        assert self.in_front
        self.keys.append(key)
        self.inputs.append(("key", key))
        if key == "f10":
            self.menu_open = not self.menu_open
            return
        if key == "esc":
            self.menu_open = False
            return
        assert key == "p"
        if self.desync:
            return
        if self.seek_target is not None:  # like SC2: a key press stops the seek where it is
            self.seek_target = None
        self.playing = not self.playing

    def _on(self, b: Rect, x: float, y: float) -> bool:
        return b.x <= x <= b.x + b.w and b.y <= y <= b.y + b.h

    def _quit(self) -> None:
        self.desync, self.menu_open = False, False
        if self.quit_exits:
            self._exit_after_quit()
        else:
            self.loaded = None  # back to SC2's menus

    def click(self, x: float, y: float, client: Client) -> None:
        self._require(client)
        assert self.in_front
        self.inputs.append(("click", x, y))
        if self.ignore_quit_clicks and (self.desync or self.menu_open) and self._on(QUIT_BUTTON, x, y):
            self.ignore_quit_clicks -= 1
            return
        if self.desync:
            if self.desync_quit_button and self._on(DIALOG_QUIT, x, y):
                self._quit()
            return
        if self.menu_open:
            if self.loaded is not None and self._on(QUIT_BUTTON, x, y):
                self._quit()
            self.menu_open = False
            return
        if abs(y - 705) < 5:  # the timeline
            if self.ignore_clicks:
                self.ignore_clicks -= 1
                return
            handle_x = 1542.6 + (1897.0 - 1542.6) * self.game / self.length
            if abs(x - handle_x) < 12:  # like SC2: a click on the slider's handle does nothing
                return
            self.timeline_clicks += 1
            aim = (x - 1542.6) / (1897.0 - 1542.6) * self.length
            land = min(max(aim + self.click_error_s, 0), self.length)
            if land <= self.played_to:  # restore a checkpoint, then seek forward to the target
                self.game = land // CHECKPOINT_S * CHECKPOINT_S
                self.seek_target = land if land > self.game else None
                self.loading_target, self.loading_reads = land, 1
            else:  # past what's been played: fast-forward from there
                self.game, self.seek_target = self.played_to, land
        else:
            self.camera_clicks.append((x, y))


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60}:{s % 60:02d}"
