"""SC2 on macOS: find its window, bring it to the front, send it keys and clicks,
take screenshots and read text off them.

Needs two permissions for the app that runs this (e.g. the terminal): Screen
Recording (screenshots) and Accessibility (keys and clicks).
"""

from __future__ import annotations

import ctypes
import re
import subprocess
import time
from pathlib import Path

import Quartz
import Vision
from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication, NSWorkspace
from Foundation import NSURL, NSBundle

from sc_analyzer.locations import MAC_EXECUTABLE, mac_executables
from sc_analyzer.viewer.layout import Rect

REPLAY_HANDLER_ID = "com.blizzard.starcraft2switcher"  # SC2Switcher: hands replays to the running SC2
_KEYCODES = {"p": 35, "f10": 109, "esc": 53}  # macOS virtual key codes


class NotInFrontError(RuntimeError):
    """SC2 isn't the frontmost app, so keys and clicks would go somewhere else."""


def permissions() -> dict[str, bool]:
    """Whether this process may take screenshots and send keys/clicks. Doesn't ask."""
    services = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    services.AXIsProcessTrusted.restype = ctypes.c_bool
    return {
        "screen_recording": bool(Quartz.CGPreflightScreenCaptureAccess()),
        "accessibility": bool(services.AXIsProcessTrusted()),
    }


def _front_pid() -> int | None:
    """The frontmost app's pid, asked fresh. NSWorkspace's answer goes stale in a process
    without a run loop (like the MCP server): it kept saying VS Code after SC2 came forward."""
    asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True).stdout.strip()
    if not asn:
        return None
    out = subprocess.run(["lsappinfo", "info", "-only", "pid", asn], capture_output=True, text=True).stdout
    m = re.search(r"=\s*(\d+)", out)
    return int(m.group(1)) if m else None


class MacSc2Screen:
    """The real SC2. See `ReplayViewer` for how it's driven."""

    def __init__(self, install_dir: Path) -> None:
        self._install = install_dir  # the install root or one Versions/Base<build> folder

    def _app(self):
        # Found by process, not NSWorkspace's app list, which also goes stale without a run loop.
        out = subprocess.run(["pgrep", "-f", str(MAC_EXECUTABLE)], capture_output=True, text=True).stdout
        executables = {exe.resolve() for exe in mac_executables(self._install)}  # a patch adds a version
        for pid in out.split():
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
            url = app.executableURL() if app is not None else None
            if url is not None and Path(str(url.path())).resolve() in executables:
                return app
        return None

    def running(self) -> bool:
        return self._app() is not None

    def _window_info(self) -> tuple[int, Rect] | None:
        app = self._app()
        if app is None:
            return None
        pid = app.processIdentifier()
        best = None
        windows = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
        for w in windows:
            if w.get(Quartz.kCGWindowOwnerPID) != pid:
                continue
            b = w[Quartz.kCGWindowBounds]
            rect = Rect(b["X"], b["Y"], b["Width"], b["Height"])
            if best is None or rect.w * rect.h > best[1].w * best[1].h:
                best = (int(w[Quartz.kCGWindowNumber]), rect)
        return best

    def window(self) -> Rect | None:
        info = self._window_info()
        return info[1] if info else None

    def _in_front(self) -> bool:
        app = self._app()
        return app is not None and _front_pid() == app.processIdentifier()

    def focus(self) -> None:
        app = self._app()
        if app is None:
            raise RuntimeError("StarCraft II isn't running")
        if self._in_front():
            return
        app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        if self._wait_in_front(2):
            return
        # macOS may ignore activation requests from background processes; `open` isn't ignored.
        # It would start SC2 if it had quit meanwhile, so only while that process still runs
        # (asked fresh: isTerminated() goes stale without a run loop).
        again = self._app()
        if again is None or again.processIdentifier() != app.processIdentifier():
            raise RuntimeError("StarCraft II isn't running")
        subprocess.run(["open", "-a", str(app.bundleURL().path())], check=False)
        if self._wait_in_front(3):
            return
        raise NotInFrontError("Couldn't bring StarCraft II to the front (is the Mac locked?)")

    def _wait_in_front(self, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._in_front() and self.window() is not None:
                return True
            time.sleep(0.1)
        return False

    def open_replay_file(self) -> Path | None:
        """The replay SC2 is showing: it keeps the file open while the replay is loaded."""
        app = self._app()
        if app is None:
            return None
        out = subprocess.run(
            ["lsof", "-a", "-p", str(app.processIdentifier()), "-Fn"], capture_output=True, text=True
        ).stdout
        for line in out.splitlines():
            if line.startswith("n") and line.lower().endswith(".sc2replay"):
                return Path(line[1:])
        return None

    def other_replay_handler(self, path: Path) -> str | None:
        url = NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(NSURL.fileURLWithPath_(str(path)))
        if url is None:
            return "no app"
        bundle = NSBundle.bundleWithURL_(url)
        if bundle is not None and bundle.bundleIdentifier() == REPLAY_HANDLER_ID:
            return None
        return Path(str(url.path())).name

    def open_replay(self, path: Path) -> None:
        # The registered handler hands it to the running SC2; SC2 started by Battle.net
        # ignores replays sent to its own bundle (`open -a SC2.app`).
        subprocess.run(["open", str(path)], check=True)

    def capture(self, path: Path) -> None:
        info = self._window_info()
        if info is None:
            raise RuntimeError("StarCraft II has no window on screen")
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["screencapture", "-x", "-o", "-l", str(info[0]), str(path)], check=True)

    def read_text(self, image: Path, region: Rect | None = None) -> list[str]:
        """Text lines in a screenshot. `region` is in window points, origin top-left."""
        return [text for text, _ in self._recognize(image, region)]

    def text_boxes(self, image: Path) -> list[tuple[str, Rect]]:
        """Text lines in a screenshot with where they are, in window points."""
        return self._recognize(image, None)

    def _recognize(self, image: Path, region: Rect | None) -> list[tuple[str, Rect]]:
        window = self.window()
        if window is None:
            raise RuntimeError("StarCraft II has no window on screen")
        handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(str(image)), None)
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(False)
        if region is not None:
            # Vision wants a 0..1 rectangle with its origin at the bottom left.
            request.setRegionOfInterest_(
                Quartz.CGRectMake(
                    region.x / window.w,
                    1 - (region.y + region.h) / window.h,
                    region.w / window.w,
                    region.h / window.h,
                )
            )
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise RuntimeError(f"Text recognition failed: {error}")
        lines = []
        for r in request.results() or []:
            # Boxes are 0..1 of the whole image, origin bottom left.
            b = r.boundingBox()
            box = Rect(
                b.origin.x * window.w,
                (1 - b.origin.y - b.size.height) * window.h,
                b.size.width * window.w,
                b.size.height * window.h,
            )
            lines.append((r.topCandidates_(1)[0].string(), box))
        return lines

    def press(self, key: str) -> None:
        self._require_front()
        code = _KEYCODES[key]
        for down in (True, False):
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateKeyboardEvent(None, code, down))
            time.sleep(0.03)

    def click(self, x: float, y: float) -> None:
        self._require_front()
        point = Quartz.CGPointMake(x, y)
        for kind in (Quartz.kCGEventMouseMoved, Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
            event = Quartz.CGEventCreateMouseEvent(None, kind, point, Quartz.kCGMouseButtonLeft)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
            time.sleep(0.03)

    def _require_front(self) -> None:
        # Keys and clicks go to whatever app is in front; never send them anywhere but SC2.
        if not self._in_front():
            raise NotInFrontError("StarCraft II isn't the frontmost app")

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def now(self) -> float:
        return time.monotonic()
