"""Make sense of the text read off SC2's screen."""

from __future__ import annotations

import re
from dataclasses import dataclass

_CLOCK = r"(\d{1,2}(?::\d{2}){1,2})"
# "19:36 / 39:28" (now / game length) or "2:26 > 19:17" (now > seek target). Text
# recognition reads the ">" variously ("›", "»", nothing), so only "/" means "length".
_PANEL = re.compile(_CLOCK + r"\s*([^\d\s:]?)\s*" + _CLOCK)
_ALONE = re.compile(r"^\s*" + _CLOCK + r"\s*$")


@dataclass(frozen=True)
class PanelState:
    now: int  # seconds shown on the replay clock
    total: int | None  # game length, when shown
    seek_target: int | None  # where SC2 is fast-forwarding to
    complete: bool = False  # "Replay Complete": stopped at the end
    loading: bool = False  # restoring a checkpoint before seeking; the clock shows the target

    @property
    def seeking(self) -> bool:
        return self.seek_target is not None

    @property
    def busy(self) -> bool:
        """Loading or seeking: the clock isn't where it's going yet, and keys can interrupt it."""
        return self.seeking or self.loading


def clock_seconds(text: str) -> int:
    parts = [int(p) for p in text.split(":")]
    seconds = 0
    for p in parts:
        seconds = seconds * 60 + p
    return seconds


def parse_panel(lines: list[str]) -> PanelState | None:
    """The replay panel's state from its text lines, or None when it isn't showing."""
    text = " ".join(lines)
    complete = "replay complete" in text.lower()
    loading = "loading" in text.lower()
    m = _PANEL.search(text)
    if m:
        now, sep, other = clock_seconds(m.group(1)), m.group(2), clock_seconds(m.group(3))
        if sep != "/" or "seeking" in text.lower():
            return PanelState(now, None, other, complete, loading)
        return PanelState(now, other, None, complete, loading)
    if complete:  # at the very end only the clock is shown
        for line in lines:
            alone = _ALONE.match(line)
            if alone:
                now = clock_seconds(alone.group(1))
                return PanelState(now, now, None, True)
    return None


def is_login_screen(lines: list[str]) -> bool:
    text = " ".join(lines).lower()
    return "password" in text and "log in" in text


def is_replay_desync(lines: list[str]) -> bool:
    """SC2's "Replay Desync!" dialog title, in text read off its title area.

    Matches the title words only (case, spaces, punctuation and line breaks as text
    recognition gives them); a frozen clock or a "Load" button alone isn't a desync.
    """
    letters = re.sub(r"[^a-z]", "", " ".join(lines).lower())
    return "replaydesync" in letters
