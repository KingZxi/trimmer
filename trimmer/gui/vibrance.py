"""Vibrance preview: one frame of a clip before and after the boost, side by side.

The player can't show the filter live, so this renders stills with ffmpeg: the frame is turned
into RGB once (with the video's own colour matrix, as the encode does), then each slider position
only re-runs the vibrance filter on that small still, which takes a few tens of milliseconds.
"""

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSlider,
                               QVBoxLayout)

from ..core import ffmpeg as ff
from ..core import peek
from ..core.encode import VIBRANCE_MAX
from ..core.util import format_hms_ms
from .worker import Task

PREVIEW_W, PREVIEW_H = 480, 270
_SPOTS = (0.4, 0.15, 0.65, 0.85)      # where "Another frame" looks, as fractions of the clip


class VibrancePreview(QDialog):
    def __init__(self, path, seconds, percent: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Vibrance preview")
        self.path = Path(path)
        self.info = None
        self.seconds = seconds
        self.spot = -1 if seconds is not None else 0
        self.tmp = Path(tempfile.mkdtemp(prefix="trimmer-vibrance-"))
        self.still = None               # the current frame in RGB, as a PNG file in tmp
        self.tasks = []
        self.busy = False               # a render of the boosted frame is running
        self.again = False              # ... and the slider moved since it started
        self.closed = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 16)
        lay.setSpacing(10)
        self.where = QLabel("Loading the frame…")
        self.where.setObjectName("muted")
        lay.addWidget(self.where)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        self.before, self.after = QLabel(), QLabel()
        for col, (title, w) in enumerate((("Before", self.before), ("After", self.after))):
            grid.addWidget(QLabel(title), 0, col)
            w.setFixedSize(PREVIEW_W, PREVIEW_H)
            w.setAlignment(Qt.AlignCenter)
            w.setStyleSheet("background: #000; border-radius: 6px;")
            grid.addWidget(w, 1, col)
        lay.addLayout(grid)

        row = QHBoxLayout()
        row.addWidget(QLabel("Vibrance"))
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, VIBRANCE_MAX)
        self.slider.setPageStep(10)
        self.slider.setValue(percent)
        row.addWidget(self.slider, 1)
        self.amount = QLabel()
        self.amount.setMinimumWidth(48)
        row.addWidget(self.amount)
        self.b_other = QPushButton("Another frame")
        self.b_other.clicked.connect(lambda: self._next_frame())
        row.addWidget(self.b_other)
        lay.addLayout(row)
        note = QLabel("The boost is applied when a clip is compressed. Clips that are only trimmed or merged "
                      "without compressing keep their colours.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        lay.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Use this amount")
        bb.button(QDialogButtonBox.Ok).setProperty("kind", "primary")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(120)
        self.timer.timeout.connect(self._render_after)
        self.slider.valueChanged.connect(self._slider_moved)
        self._slider_moved(self.slider.value())
        self._load_frame()

    def value(self) -> int:
        return self.slider.value()

    # ------------------------------------------------------------ frames
    def _run(self, fn, *args, done=None):
        t = Task(fn, *args, parent=self)
        if done:
            t.done.connect(done)
        t.failed.connect(self._failed)
        t.finished.connect(lambda t=t: t in self.tasks and self.tasks.remove(t))
        self.tasks.append(t)
        t.start()
        return t

    def _load_frame(self):
        self.b_other.setEnabled(False)

        def grab():
            info = self.info or ff.probe(self.path)
            t = self.seconds if self.seconds is not None else info.duration * _SPOTS[self.spot]
            return info, t, peek.still_rgb(self.path, info, t, PREVIEW_H)
        self._run(grab, done=self._frame_loaded)

    def _frame_loaded(self, result):
        if self.closed:
            return
        self.info, t, data = result
        self.b_other.setEnabled(True)
        if not data:
            self.where.setText(f"Couldn't read a frame at {format_hms_ms(t)} of {self.path.name}.")
            return
        self.where.setText(f"{self.path.name}, frame at {format_hms_ms(t)}")
        self.still = self.tmp / f"frame-{t:.3f}.png"
        self.still.write_bytes(data)
        self._show(self.before, data)
        self._render_after()

    def _next_frame(self):
        self.seconds = None
        self.spot = (self.spot + 1) % len(_SPOTS)
        self._load_frame()

    def _slider_moved(self, v):
        self.amount.setText(f"+{v}%" if v else "Off")
        self.timer.start()

    def _render_after(self):
        if self.still is None:
            return
        if self.busy:
            self.again = True
            return
        self.busy, self.again = True, False
        v = self.slider.value()
        if v == 0:
            self._after_done(self.still.read_bytes())
            return
        self._run(peek.with_vibrance, self.still, v, done=self._after_done)

    def _after_done(self, data):
        self.busy = False
        if self.closed:
            return
        if data:
            self._show(self.after, data)
        if self.again:
            self._render_after()

    def _failed(self, text):
        self.busy = False
        if self.closed:
            return
        self.b_other.setEnabled(True)
        self.where.setText(f"Preview failed: {text}")

    @staticmethod
    def _show(target: QLabel, data: bytes):
        pm = QPixmap()
        if pm.loadFromData(data):
            target.setPixmap(pm.scaled(PREVIEW_W, PREVIEW_H, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def done(self, result):
        self.closed = True
        self.timer.stop()
        for t in list(self.tasks):
            t.wait(5000)
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().done(result)
