"""Small things about the window: closing in the middle of an estimate, picking another ffmpeg folder,
the Delete keys, and the preview's play button and frame steps."""

import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QUrl

from tests.gui_helpers import WORK, gameplay_clip, obs_stream, pump, window
from trimmer.core import ffmpeg as ff
from trimmer.core.encode import EncodeSettings
from trimmer.core.estimate import prepare_job
from trimmer.core.ffmpeg import Cancelled, CancelToken
from trimmer.core.jobs import ClipJob, JobOptions
from trimmer.gui import main_window
from trimmer.gui.fallback_player import FramePlayer
from trimmer.gui.playback import HAVE_PLAYBACK
from trimmer.gui.player import frame_step

SLOW = EncodeSettings(codec="h265", quality="auto2", preset="veryslow").to_dict()


def open_window(name):
    w = window(WORK / name)
    w.settings.on_close = "discard"         # closing with clips open doesn't ask
    w.queue.auto_start.setChecked(False)
    return w


def test_a_size_estimate_can_be_cancelled(monkeypatch):
    token = CancelToken()
    real, runs = ff._run, []

    def run(cmd, *a, **k):
        runs.append(k.get("cancel"))
        if len(runs) > 2:
            token.cancel()
        return real(cmd, *a, **k)
    monkeypatch.setattr(ff, "_run", run)
    with pytest.raises(Cancelled):
        prepare_job(ClipJob(str(gameplay_clip()), compress=True, encode=SLOW), token)


def test_closing_during_an_estimate_is_quick():
    out = WORK / "out_close_estimate"
    w = open_window(out.name)
    w.queue.add_jobs([ClipJob(str(gameplay_clip()), compress=True, encode=SLOW, options=JobOptions(output_dir=str(out)))])
    w.clips.add_paths([gameplay_clip()])
    pump(10, lambda: w.clips.entries)
    w.settings.encode = SLOW
    w.clips.compress.setChecked(True)
    w.clips.estimate()
    pump(10, lambda: any(p.args and "ffmpeg" in str(p.args[0]) for p in ff._children))
    tasks = [w.queue._est_task, w.clips.tasks[-1]]
    assert all(t.isRunning() for t in tasks)
    t0 = time.time()
    w.close()
    assert time.time() - t0 < 4 and not any(t.isRunning() for t in tasks)


def test_another_ffmpeg_folder_doesnt_bring_the_queue_back_twice(monkeypatch):
    out = WORK / "out_ffmpeg_folder"
    w = open_window(out.name)
    w.queue.add_jobs([ClipJob(str(gameplay_clip()), options=JobOptions(output_dir=str(out)))])
    w.clips.add_paths([gameplay_clip()])
    pump(10, lambda: w.clips.entries)
    w.autosave()
    folder = WORK / "other ffmpeg"
    folder.mkdir(exist_ok=True)
    for tool in ("ffmpeg", "ffprobe"):
        if not (folder / tool).exists():
            (folder / tool).symlink_to(shutil.which(tool))

    class Dialog:
        renamed = {}

        def __init__(self, settings, encoders, parent):
            self.settings = settings

        def exec(self):
            self.settings.ffmpeg_dir = str(folder)
            return True
    monkeypatch.setattr(main_window, "SettingsDialog", Dialog)
    monkeypatch.setattr(main_window.QMessageBox, "question",
                        staticmethod(lambda *a, **k: pytest.fail(f"asked: {a[1:3]}")))
    try:
        w.open_settings()
        assert ff.ffmpeg_bin().startswith(str(folder))
        assert len(w.queue.items) == 1 and len(w.clips.entries) == 1
    finally:
        monkeypatch.undo()
        ff.set_ffmpeg_dir(None)
        w.settings.ffmpeg_dir = ""
        w.close()


def test_delete_keys_with_split_parts(monkeypatch):
    w = open_window("out_delete_keys")
    c = w.clips
    src = WORK / "delete keys" / "Clip.mp4"
    src.parent.mkdir(exist_ok=True)
    shutil.copy(gameplay_clip(), src)
    c.add_paths([src, obs_stream()])
    pump(10, lambda: len(c.entries) == 2)
    c.table.selectRow(next(i for i, e in enumerate(c.entries) if e.path == src))
    pump(0.2)
    e = c.current
    e.segments = [(1.0, 4.0), (6.0, 9.0)]
    c._refresh_segments()

    # Delete in the list of kept parts takes out the part, not the clip
    c.seg_list.setCurrentRow(0)
    monkeypatch.setattr(c.seg_list, "hasFocus", lambda: True)
    c._delete_key()
    assert e.segments == [(6.0, 9.0)] and len(c.entries) == 2
    monkeypatch.setattr(c.seg_list, "hasFocus", lambda: False)

    # Shift+Delete on one split part takes every part of that file out of the list
    e.segments = [(1.0, 4.0), (6.0, 9.0)]
    c.split_parts(e)
    parts = [x for x in c.entries if x.path == src]
    assert len(parts) == 2 and len(c.entries) == 3
    w.settings.permanent_delete = True
    c.delete_selected([parts[1]])
    assert not src.exists() and [x.path for x in c.entries] == [obs_stream()]
    assert c.current is None or c.current.path != src
    c._delete_key()                                # nothing selected: nothing happens
    w.settings.permanent_delete = False
    w.close()


@pytest.mark.parametrize("fps", [23.976, 24, 29.97, 30, 50, 59.94, 60, 120, 143.86, 240])
def test_every_step_shows_the_next_frame(fps):
    """Whole milliseconds, always just inside the frame, however long the clip is."""
    start = round(3 * fps)
    pos = int(start * 1000 / fps) + 1
    for n in range(start + 1, start + 500):
        pos = frame_step(pos, 1, fps)
        assert n * 1000 / fps < pos <= n * 1000 / fps + 1.001, (n, pos)
    for n in range(start + 498, start, -1):
        pos = frame_step(pos, -1, fps)
        assert n * 1000 / fps < pos <= n * 1000 / fps + 1.001, (n, pos)
    assert frame_step(1000, 1, 60) == 1001 and frame_step(1000, -1, 60) == 967     # shows frame 59 there
    assert frame_step(0, 1, fps) == int(1000 / fps) + 1
    assert frame_step(0, -1, fps) == 0 and frame_step(1, -1, fps) == 0
    assert frame_step(int(1000 / fps) + 1, -1, fps) == 0


@pytest.fixture
def short_clip():
    """2 s at 60 fps, every picture different."""
    src = WORK / "short60.mp4"
    subprocess.run([ff.ffmpeg_bin(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=60:d=2",
                    "-c:v", "libx264", "-preset", "veryfast", str(src)], check=True)
    return src


def test_steps_and_state_of_the_player_used_when_windows_blocks_qts(short_clip):
    def picture(n):
        return ff.run_bytes([ff.ffmpeg_bin(), "-v", "error", "-i", str(short_clip), "-vf", f"select=eq(n\\,{n}),scale=-2:540",
                             "-frames:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "-"]).stdout
    seen, states = [], []
    p = FramePlayer()
    p.setVideoOutput(SimpleNamespace(clear_frame=lambda: None, show_jpeg=seen.append))
    p.playbackStateChanged.connect(states.append)
    p.setSource(QUrl.fromLocalFile(str(short_clip)))
    for n in (0, 1, 2, 3, 4, 3):
        want = picture(n)
        pump(15, lambda: seen and seen[-1] == want)
        assert seen[-1] == want, n
        p.setPosition(frame_step(p.position(), 1 if n < 4 else -1, 60))
    p.play()
    p.play()
    p.pause()
    p.play()
    p.stop()
    assert states == [p.PlayingState, p.PausedState, p.PlayingState, p.StoppedState]


@pytest.mark.skipif(not HAVE_PLAYBACK, reason="needs Qt's player")
def test_the_play_button_and_steps_with_the_real_player(short_clip):
    from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
    w = open_window("out_player")
    c = w.clips
    c.add_paths([short_clip])
    pump(10, lambda: c.entries)
    c.table.selectRow(0)
    sink = QVideoSink()
    c.player.setVideoSink(sink)
    pump(15, lambda: c.player.mediaStatus() == QMediaPlayer.LoadedMedia)
    if c.player.mediaStatus() != QMediaPlayer.LoadedMedia:
        w.close()
        pytest.skip("Qt's player can't open files on this computer")

    def shown():
        return round(sink.videoFrame().startTime() * 60 / 1e6)
    c.player.pause()                                    # as a step does; a stopped player shows nothing new
    for start, first in ((500, 29), (1010, 60)):        # exactly between two frames, and inside one
        c.player.setPosition(start)
        pump(15, lambda: shown() == first)
        assert shown() == first
        for change in (1, 1, 1, -1, -1, -1, -1):
            want = shown() + change
            c.step(change)
            pump(15, lambda: shown() == want)
            assert shown() == want
    assert c.b_play.text() == "Play"
    c.toggle_play()
    pump(15, lambda: c.b_play.text() == "Pause")
    assert c.b_play.text() == "Pause"
    pump(20, lambda: c.b_play.text() == "Play")
    assert c.b_play.text() == "Play", "it played to the end"
    c.toggle_play()
    pump(15, lambda: c.b_play.text() == "Pause")
    c.deselect_all()                                # closing the clip stops it
    pump(15, lambda: c.b_play.text() == "Play")
    assert c.b_play.text() == "Play"
    w.close()
