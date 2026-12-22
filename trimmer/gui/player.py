"""Playing a clip, stepping through its frames and choosing the audio track to hear: the same in the
Clips tab's preview and in the clip viewer window."""

import math

from PySide6.QtCore import QObject, QUrl, Signal

from ..core.util import format_hms_ms
from .audio_device import follow_default_output
# Qt's player, or the silent frame fallback when Windows blocks its DLLs
from .playback import QAudioOutput, QMediaPlayer


def frame_at(position_ms: int, fps: float) -> int:
    """The number of the frame shown at position_ms. Exactly where a frame starts, the player still
    shows the one before."""
    return max(0, math.ceil(position_ms * fps / 1000 - 1e-6) - 1)


def frame_step(position_ms: int, frames: int, fps: float) -> int:
    """The position (ms) that shows the frame `frames` after (or before) the one shown at position_ms.
    Positions are whole milliseconds and frames mostly aren't (16.67 ms at 60 fps), so this counts in
    frames and lands just inside the new one: adding the frame's length and rounding down stayed on
    the same picture now and then."""
    n = frame_at(position_ms, fps) + frames
    return math.floor(n * 1000 / fps + 1e-6) + 1 if n > 0 else 0


class _Calls(QObject):
    """Stopping the player and changing its file, sent as signals instead of called.

    Both take apart what was playing, partly on the player's own sound thread, which needs Python's
    lock (the GIL) to finish. A direct call keeps that lock while it waits for the thread, so closing
    a preview just as its sound started could freeze Trimmer for good. A signal lets go of the lock."""
    stop = Signal()
    source = Signal(QUrl)


class PlayerControls:
    """Mixed into the window that shows the player. It makes the widgets (video, timeline, b_play,
    time_label and preview_track), calls make_player(), and says what is open with open_info()."""

    def open_info(self):
        """The open file's MediaInfo, or None."""
        raise NotImplementedError

    def make_player(self):
        self.player = QMediaPlayer(self)
        if QAudioOutput is not None:
            self.audio_out = QAudioOutput(self)
            self.player.setAudioOutput(self.audio_out)
            follow_default_output(self.audio_out)     # don't stay on the device it started on
        self.player.setVideoOutput(self.video)
        self._calls = _Calls(self)
        self._calls.stop.connect(self.player.stop)
        self._calls.source.connect(self.player.setSource)
        self.player.playbackStateChanged.connect(self._show_playing)
        self.player.tracksChanged.connect(self._tracks_changed)

    def stop_player(self):
        self._calls.stop.emit()

    def open_in_player(self, path=None):
        """Stop, and have the player open `path`, or nothing (which lets go of the file it had)."""
        self.stop_player()
        self._calls.source.emit(QUrl.fromLocalFile(str(path)) if path else QUrl())

    def _is_playing(self) -> bool:
        return self.player.playbackState() == QMediaPlayer.PlayingState

    def _show_playing(self, *_):
        """The button says what it does now: also after the clip plays to its end or another is opened."""
        self.b_play.setText("Pause" if self._is_playing() else "Play")

    def toggle_play(self):
        self.player.pause() if self._is_playing() else self.player.play()

    def step(self, frames):
        self.player.pause()
        info = self.open_info()
        self.player.setPosition(frame_step(self.player.position(), frames, (info.fps if info else 0) or 30))

    def shown_picture(self):
        """(start, end) in seconds: a part marked from `start` begins with the picture on screen, one
        marked to `end` finishes with it, however it is saved. Whole milliseconds, rounded down, and the
        end 1 ms earlier still: ffmpeg counts a part's length from its first picture, which can be up
        to 1 ms after the mark, and would let the next picture in."""
        ms, info = self.player.position(), self.open_info()
        fps = (info.fps if info else 0) or 30
        n = frame_at(ms, fps)
        start, end = n * 1000 / fps, (n + 1) * 1000 / fps
        # The player knows the frame's own times, which also count when frames aren't evenly spaced.
        # Not while a jump is still loading: then its picture is the old one.
        sink = getattr(self.video, "videoSink", lambda: None)()
        if sink is not None:
            f = sink.videoFrame()
            a, b = f.startTime() / 1000, f.endTime() / 1000
            late = b - a if self._is_playing() else 0       # the picture runs a little behind the clock
            if 0 <= a < b and a - late <= ms <= b + late:
                start, end = a, b
        return math.floor(start + 1e-3) / 1000, (math.floor(end + 1e-3) - 1) / 1000

    def jump(self, seconds):
        self.player.setPosition(max(0, int(self.player.position() + seconds * 1000)))

    def show_position(self, ms):
        t = ms / 1000
        self.timeline.set_state(position=t)
        self.time_label.setText(f"{format_hms_ms(t)}  /  {format_hms_ms(self.timeline.duration)}")

    def _tracks_changed(self):
        info = self.open_info()
        audio = info.audio if info is not None else []
        n = len(self.player.audioTracks())
        labels = [audio[i].label if i < len(audio) else f"Track {i + 1}" for i in range(n)]
        titles = [(audio[i].title or audio[i].label) if i < len(audio) else labels[i] for i in range(n)]
        self.preview_track.set_tracks(labels, titles)

    def thumbnail_count(self) -> int:
        """How many thumbnails fit along the timeline."""
        return max(4, min(60, self.timeline.width() // 80))
