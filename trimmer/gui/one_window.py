"""One Trimmer window at a time. A second one took over the first one's saved queue and open clips, so
starting Trimmer again brings the open window to the front instead, with any files it was started with.

The open window holds a lock file in the data folder. Another Trimmer finds it taken, leaves a small
request file beside it and waits for the open window to pick that up."""

import json
import os
import sys
import time
from pathlib import Path
from typing import List

from PySide6.QtCore import QLockFile, QObject, QTimer, Signal

from ..core.util import app_data_dir

FIRST, SHOWN, NO_ANSWER = "first", "shown", "no answer"


class OneWindow(QObject):
    asked = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.folder = app_data_dir()
        self.lock_file = self.folder / "open.lock"
        self.lock = QLockFile(str(self.lock_file))
        self.lock.setStaleLockTime(0)           # held for as long as the window is open, not 30 seconds
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self._look)

    def start(self, paths: List[str] = (), wait: float = 10.0) -> str:
        """FIRST: no other window, this one may open. SHOWN: the open one came forward and took `paths`.
        NO_ANSWER: there is one, but it didn't react in `wait` seconds."""
        request = self.folder / f"open {os.getpid()}.json"
        end, asked = time.monotonic() + wait, False
        try:
            while not self._take_lock():        # (a window that was just closing lets go of it)
                if not asked:
                    self._ask(request, [os.path.abspath(p) for p in paths])
                    asked = True
                elif not request.exists():
                    return SHOWN                # the open window picked it up
                elif time.monotonic() > end:
                    return NO_ANSWER
                time.sleep(0.1)
        except OSError:                         # the data folder can't be written to: open as before
            return FIRST
        finally:
            request.unlink(missing_ok=True)
        return FIRST

    def listen(self, show):
        """The window is there: call show(paths) each time Trimmer is started again."""
        self.asked.connect(show)
        self.timer.start()

    def _take_lock(self) -> bool:
        if self.lock.tryLock(0):
            return True
        if self.lock.error() != QLockFile.LockFailedError:
            raise OSError("can't make the lock file")
        if sys.platform == "win32":
            # Left behind by a crash or power cut, while its process number belongs to another program
            # now. Windows never lets a file be deleted that a running Trimmer still holds.
            try:
                self.lock_file.unlink()
                return self.lock.tryLock(0)
            except OSError:
                pass
        return False

    def _ask(self, request: Path, paths: List[str]):
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)   # only the program you just started can allow it
        making = request.with_suffix(".tmp")
        making.write_text(json.dumps(paths), encoding="utf-8")
        making.replace(request)

    def _look(self):
        for request in self.folder.glob("open *.json"):
            try:
                paths = json.loads(request.read_text(encoding="utf-8"))
                request.unlink()
            except (OSError, ValueError):
                continue
            self.asked.emit([p for p in paths if isinstance(p, str)] if isinstance(paths, list) else [])
