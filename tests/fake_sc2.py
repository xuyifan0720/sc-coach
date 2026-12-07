"""A simulated StarCraft II replay screen for viewer tests."""

from pathlib import Path

from PIL import Image

from sc_analyzer.viewer import Rect
from sc_analyzer.viewer.replay_viewer import SEEK_SPEED

WINDOW = Rect(0, 0, 1920, 1200)
CHECKPOINT_S = 120  # SC2 restores the nearest earlier checkpoint, then seeks to the target
QUIT_BUTTON = Rect(887, 491, 145, 20)  # "Quit Replay" in the game menu


class FakeSc2:
    """Just enough of SC2's replay screen: a clock, fast-forwarding, the timeline, pause, the menu."""

    def __init__(
        self,
        length: int,
        running: bool = True,
        login: bool = False,
        click_error_s: int = -3,
        showing: Path | None = None,  # a replay already loaded
        handler: str | None = None,  # another app .SC2Replay files open with
    ):
        self.length = length
        self.is_running = running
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
        self.drop_opens = 0
        self.ignore_clicks = 0  # like SC2 right after loading a replay: timeline clicks do nothing  # like SC2 right after leaving a replay: the open is lost
        self.keys: list[str] = []
        self.shot_lines: list[str] | None = None  # what a moment's screenshot shows instead, e.g. an unreadable clock
        self.captured: list[Path] = []  # moments' screenshots, in order
        self.focused = 0
        self.in_front = False
        self._captures: dict[Path, list[str]] = {}
        if showing is not None:
            self.loaded = showing

    # time passes only when the viewer sleeps
    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds
        if self.seek_target is not None:
            self.game = min(self.game + SEEK_SPEED * seconds, self.seek_target)
            if self.game >= self.seek_target:
                self.seek_target = None
        elif self.playing:
            self.game = min(self.game + seconds, self.length)
        self.played_to = max(self.played_to, self.game)

    def running(self) -> bool:
        return self.is_running

    def window(self) -> Rect | None:
        return WINDOW if self.is_running else None

    def focus(self) -> None:
        assert self.is_running
        self.focused += 1
        self.in_front = True

    def open_replay(self, path: Path) -> None:
        self.opened.append(path)
        if self.loaded is not None:  # like SC2: ignored while a replay is showing
            return
        if self.drop_opens:
            self.drop_opens -= 1
            return
        if not self.login:
            self.loaded, self.game, self.played_to, self.seek_target, self.playing = path, 0, 0, None, True

    def other_replay_handler(self, path: Path) -> str | None:
        return self.handler

    def open_replay_file(self) -> Path | None:
        return self.loaded

    def _lines(self) -> list[str]:
        if self.login:
            return ["STARCRAFT", "Password", "Keep me logged in", "Log in"]
        if self.loaded is None:
            return ["CAMPAIGN", "VERSUS", "REPLAYS"]
        if self.loading_reads > 0:  # shows the target, not the clock
            self.loading_reads -= 1
            return [f"{_clock(self.loading_target)} / {_clock(self.length)}", "Loading"]
        menu = ["Options", "Quit Replay", "Return to Game"] if self.menu_open else []
        now = _clock(self.game)
        if self.seek_target is not None:
            return menu + [f"{now} > {_clock(self.seek_target)}", "Seeking"]
        return menu + [f"{now} / {_clock(self.length)}", "Faster"]

    def capture(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (192, 120)).save(path)
        self._captures[path] = self._lines()
        if not path.name.startswith("_"):  # the viewer's own looks at the screen are "_screen.png", "_panel.png"
            self.captured.append(path)
            if self.shot_lines is not None:
                self._captures[path] = self.shot_lines

    def read_text(self, image: Path, region: Rect | None = None) -> list[str]:
        lines = self._captures[image]
        return [line for line in lines if line not in ("Options", "Quit Replay", "Return to Game")] if region else lines

    def text_boxes(self, image: Path) -> list[tuple[str, Rect]]:
        return [(line, QUIT_BUTTON if line == "Quit Replay" else Rect(0, 0, 10, 10)) for line in self._captures[image]]

    def press(self, key: str) -> None:
        assert self.in_front
        self.keys.append(key)
        if key == "f10":
            self.menu_open = not self.menu_open
            return
        if key == "esc":
            self.menu_open = False
            return
        assert key == "p"
        if self.seek_target is not None:  # like SC2: a key press stops the seek where it is
            self.seek_target = None
        self.playing = not self.playing

    def click(self, x: float, y: float) -> None:
        assert self.in_front
        if self.menu_open:
            b = QUIT_BUTTON
            if self.loaded is not None and b.x <= x <= b.x + b.w and b.y <= y <= b.y + b.h:
                self.loaded = None  # back to SC2's menus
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
