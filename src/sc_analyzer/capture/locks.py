"""Cross-process file locks, on Windows and POSIX.

Standard library only: the engine scripts (render.py) import it as a sibling, in their own
environment, and sc_analyzer imports it as `sc_analyzer.capture.locks`. A lock is released when
its file is closed, including when the process holding it dies.
"""

from contextlib import contextmanager
import errno
import sys
import time
from pathlib import Path

WAIT_S = 0.05
HELD = {errno.EACCES, errno.EDEADLK}  # what msvcrt.locking raises while another process holds it


@contextmanager
def file_lock(path, blocking=True):
    """Hold an exclusive lock on `path` (created if needed). Yields whether it was acquired;
    with blocking=False, a lock held elsewhere yields False at once."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as f:
        f.seek(0)
        acquired = _acquire(f, blocking)
        try:
            yield acquired
        finally:
            if acquired:
                _release(f)


def _acquire(f, blocking):
    if sys.platform == "win32":
        import msvcrt

        while True:
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError as e:
                if e.errno not in HELD:
                    raise OSError(e.errno, f"Can't lock {f.name}: {e.strerror}") from e
                if not blocking:
                    return False
                time.sleep(WAIT_S)
    import fcntl

    try:
        fcntl.flock(f, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return True
    except BlockingIOError:
        return False


def _release(f):
    if sys.platform == "win32":
        import msvcrt

        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(f, fcntl.LOCK_UN)
