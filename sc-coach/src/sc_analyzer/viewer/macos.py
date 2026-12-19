"""SC2 on macOS: find its process and window, bring it to the front, send it keys and
clicks, take screenshots and read text off them.

Needs two permissions for the app that runs this (e.g. the terminal): Screen
Recording (screenshots) and Accessibility (keys and clicks).

Everything is bound to one SC2 process (`Client`): when SC2 hands an old replay to an
older version of itself, the process (and window) changes, and an observation of the
old one must not be taken for the new one, nor input sent into the gap.
"""

from __future__ import annotations

import ctypes
import errno
import re
import subprocess
import time
from pathlib import Path

import Quartz
import Vision
from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication, NSWorkspace
from Foundation import NSURL, NSBundle

from sc_analyzer.locations import MAC_EXECUTABLE, mac_executables
from sc_analyzer.viewer.client import (
    Candidate,
    Client,
    ClientProbe,
    FileProbe,
    Frame,
    WindowLostError,
    classify_lsof,
    parse_pgrep,
    resolve_client,
)
from sc_analyzer.viewer.layout import Rect

REPLAY_HANDLER_ID = "com.blizzard.starcraft2switcher"  # SC2Switcher: hands replays to the running SC2
_KEYCODES = {"p": 35, "f10": 109, "esc": 53}  # macOS virtual key codes
_PATH_MAX = 4096


class NotInFrontError(RuntimeError):
    """SC2 isn't the frontmost app, so keys and clicks would go somewhere else."""


def permissions() -> dict[str, bool | None]:
    """Whether this process may take screenshots and send keys/clicks (None: couldn't tell).
    Doesn't ask."""
    result: dict[str, bool | None] = {"screen_recording": None, "accessibility": None}
    try:
        result["screen_recording"] = bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:  # noqa: BLE001 - an unanswerable probe is "unknown", not denied
        pass
    try:
        services = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        services.AXIsProcessTrusted.restype = ctypes.c_bool
        result["accessibility"] = bool(services.AXIsProcessTrusted())
    except Exception:  # noqa: BLE001
        pass
    return result


def _front_pid() -> int | None:
    """The frontmost app's pid, asked fresh. NSWorkspace's answer goes stale in a process
    without a run loop (like the MCP server): it kept saying VS Code after SC2 came forward."""
    asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True).stdout.strip()
    if not asn:
        return None
    out = subprocess.run(["lsappinfo", "info", "-only", "pid", asn], capture_output=True, text=True).stdout
    m = re.search(r"=\s*(\d+)", out)
    return int(m.group(1)) if m else None


_libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)


def _executable(pid: int) -> Candidate:
    """What a process runs, from the kernel (works for any process, with or without arguments)."""
    buf = ctypes.create_string_buffer(_PATH_MAX)
    n = _libproc.proc_pidpath(pid, buf, _PATH_MAX)
    if n <= 0:
        err = ctypes.get_errno()
        if err == errno.ESRCH:
            return Candidate(pid, None)  # gone meanwhile
        return Candidate(pid, None, error=errno.errorcode.get(err, str(err)))
    return Candidate(pid, Path(buf.value.decode()).resolve())


class MacSc2Screen:
    """The real SC2. See `ReplayViewer` for how it's driven."""

    def __init__(self, install_dir: Path) -> None:
        self._install = install_dir  # the install root or one Versions/Base<build> folder

    def permissions(self) -> dict[str, bool | None]:
        return permissions()

    def client(self) -> ClientProbe:
        # Found by process, not NSWorkspace's app list, which goes stale without a run loop.
        try:
            out = subprocess.run(["pgrep", "-f", str(MAC_EXECUTABLE)], capture_output=True, text=True)
        except OSError as e:
            return ClientProbe("failed", detail=f"pgrep: {e}")
        pids = parse_pgrep(out.returncode, out.stdout, out.stderr)
        if pids is None:
            return ClientProbe("failed", detail=f"pgrep exited {out.returncode}: {out.stderr.strip()}")
        executables = {exe.resolve() for exe in mac_executables(self._install)}  # a patch adds a version
        return resolve_client([_executable(pid) for pid in pids], executables)

    def _same(self, client: Client) -> None:
        """Raise unless `client` is still the one SC2 (checked right before acting)."""
        probe = self.client()
        if probe.kind != "found" or probe.client is None or probe.client.pid != client.pid:
            raise WindowLostError("StarCraft II changed or closed")

    def _window_info(self, pid: int) -> tuple[int, Rect] | None:
        best = None
        windows = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
        for w in windows or []:
            if w.get(Quartz.kCGWindowOwnerPID) != pid:
                continue
            b = w[Quartz.kCGWindowBounds]
            rect = Rect(b["X"], b["Y"], b["Width"], b["Height"])
            if best is None or rect.w * rect.h > best[1].w * best[1].h:
                best = (int(w[Quartz.kCGWindowNumber]), rect)
        return best

    def window(self, client: Client) -> Rect | None:
        info = self._window_info(client.pid)
        return info[1] if info else None

    def _in_front(self, pid: int) -> bool:
        return _front_pid() == pid

    def focus(self, client: Client, allow_open: bool = True) -> None:
        """Bring this SC2 to the front. `allow_open=False` while SC2 may be changing hands:
        the `open -a` fallback would start SC2 if it had just quit."""
        self._same(client)
        if self._in_front(client.pid):
            return
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(client.pid)
        if app is None:
            raise WindowLostError("StarCraft II closed")
        app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        if self._wait_in_front(2, client):
            return
        if not allow_open:
            raise NotInFrontError(
                "Couldn't bring StarCraft II to the front. Ask the user to click its window, then call again."
            )
        # macOS may ignore activation requests from background processes; `open` isn't ignored.
        # It would start SC2 if it had quit meanwhile, so only while that process still runs
        # (asked fresh: isTerminated() goes stale without a run loop).
        self._same(client)
        subprocess.run(["open", "-a", str(app.bundleURL().path())], check=False)
        if self._wait_in_front(3, client):
            return
        raise NotInFrontError("Couldn't bring StarCraft II to the front (is the Mac locked?)")

    def _wait_in_front(self, seconds: float, client: Client) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._in_front(client.pid) and self.window(client) is not None:
                return True
            time.sleep(0.1)
        return False

    def open_replay_file(self, client: Client) -> FileProbe:
        """The replay SC2 is showing: it keeps the file open while the replay is loaded."""
        try:
            out = subprocess.run(["lsof", "-a", "-p", str(client.pid), "-Fn"], capture_output=True, text=True)
        except OSError as e:
            return FileProbe("failed", detail=f"lsof: {e}")
        return classify_lsof(client.pid, out.returncode, out.stdout, out.stderr)

    def other_replay_handler(self, path: Path) -> str | None:
        url = NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(NSURL.fileURLWithPath_(str(path)))
        if url is None:
            return "no app"
        bundle = NSBundle.bundleWithURL_(url)
        if bundle is not None and bundle.bundleIdentifier() == REPLAY_HANDLER_ID:
            return None
        return Path(str(url.path())).name

    def open_replay(self, path: Path, client: Client) -> None:
        # The registered handler hands it to the running SC2; SC2 started by Battle.net
        # ignores replays sent to its own bundle (`open -a SC2.app`). Checked last: sent to
        # no SC2, the handler would start one at its login screen.
        self._same(client)
        subprocess.run(["open", str(path)], check=True)

    def capture(self, path: Path, client: Client) -> Frame:
        info = self._window_info(client.pid)
        if info is None:
            raise WindowLostError("StarCraft II has no window on screen")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        out = subprocess.run(
            ["screencapture", "-x", "-o", "-l", str(info[0]), str(path)], capture_output=True, text=True
        )
        if out.returncode != 0 or not path.is_file():
            again = self._window_info(client.pid)
            if again is None or again[0] != info[0]:
                raise WindowLostError("StarCraft II's window went away during a screenshot")
            raise RuntimeError(f"Screenshot failed: {out.stderr.strip() or f'exit {out.returncode}'}")
        return Frame(path, client, info[1], info[0])

    def read_text(self, frame: Frame, region: Rect | None = None) -> list[str]:
        """Text lines in a screenshot. `region` is in window points, origin top-left."""
        return [text for text, _ in self._recognize(frame, region)]

    def text_boxes(self, frame: Frame) -> list[tuple[str, Rect]]:
        """Text lines in a screenshot with where they are, in window points."""
        return self._recognize(frame, None)

    def _recognize(self, frame: Frame, region: Rect | None) -> list[tuple[str, Rect]]:
        window = frame.window  # the size it had when taken: no new lookup that may find another
        handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(str(frame.path)), None)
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
        # Still the same window of the same SC2? Otherwise this text may be stale.
        again = self._window_info(frame.client.pid)
        if again is None or (frame.window_id is not None and again[0] != frame.window_id):
            raise WindowLostError("StarCraft II's window went away while its text was read")
        return lines

    def press(self, key: str, client: Client) -> None:
        self._require_front(client)
        code = _KEYCODES[key]
        for down in (True, False):
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateKeyboardEvent(None, code, down))
            time.sleep(0.03)

    def click(self, x: float, y: float, client: Client) -> None:
        self._require_front(client)
        point = Quartz.CGPointMake(x, y)
        for kind in (Quartz.kCGEventMouseMoved, Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
            event = Quartz.CGEventCreateMouseEvent(None, kind, point, Quartz.kCGMouseButtonLeft)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
            time.sleep(0.03)

    def _require_front(self, client: Client) -> None:
        # Keys and clicks go to whatever app is in front; never send them anywhere but this SC2.
        if not self._in_front(client.pid):
            raise NotInFrontError("StarCraft II isn't the frontmost app")

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def now(self) -> float:
        return time.monotonic()
