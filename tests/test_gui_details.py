"""Small things about the window: closing in the middle of an estimate, picking another ffmpeg folder,
the Delete keys, and the preview's play button and frame steps."""

import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QImage

from tests import fixtures as fx
from tests.gui_helpers import ROOT, WORK, gameplay_clip, obs_stream, pump, window
from trimmer.core import ffmpeg as ff
from trimmer.core.encode import EncodeSettings
from trimmer.core.estimate import prepare_job
from trimmer.core.ffmpeg import Cancelled, CancelToken
from trimmer.core.jobs import ClipJob, JobContext, JobOptions, run_job
from trimmer.gui import main_window, one_window
from trimmer.gui.fallback_player import FramePlayer
from trimmer.gui.playback import HAVE_PLAYBACK
from trimmer.gui.player import frame_at, frame_step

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
        if not list(folder.glob(tool + "*")):
            real = shutil.which(tool)
            (folder / Path(real).name).symlink_to(real)         # ffmpeg.exe on Windows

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


def pictures(path) -> np.ndarray:
    """Every picture of a video, small and grey."""
    raw = ff.run_bytes([ff.ffmpeg_bin(), "-v", "error", "-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough",
                        "-vf", "scale=160:90,format=gray", "-f", "rawvideo", "-"]).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, 90, 160).astype(int)


def which(picture, source) -> int:
    """The number of the source picture this one was made from."""
    return int(np.abs(source - picture).mean(axis=(1, 2)).argmin())


MARK_CLIPS = {      # name: (source, encoding)
    "60.mp4": ("testsrc2=s=320x180:r=60:d=3", []),
    "60.mkv": ("testsrc2=s=320x180:r=60:d=3", []),
    "23.976.mp4": ("testsrc2=s=320x180:r=24000/1001:d=6", []),
    "uneven.mp4": ("testsrc2=s=320x180:r=60:d=3,select='not(eq(mod(n,7),3))'", ["-fps_mode", "vfr"]),
}


def test_splitting_neither_repeats_nor_loses_a_picture():
    """Split twice, save each part by re-encoding and by smart cut: together they have every picture once."""
    src = WORK / "marks" / "split.mp4"
    src.parent.mkdir(exist_ok=True)
    subprocess.run([ff.ffmpeg_bin(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=60:d=3", "-c:v", "libx264",
                    "-preset", "veryfast", "-crf", "12", "-g", "30", str(src)], check=True)
    want = pictures(src)
    w = open_window("out_split_marks")
    c = w.clips
    c.add_paths([src])
    pump(10, lambda: c.entries)
    player = c.player
    for ms in (1040, 2060):             # pictures 62 and 123, starting at 1033.33 and 2050 ms
        c.table.selectRow(len(c.entries) - 1)
        c.player = SimpleNamespace(position=lambda ms=ms: ms, playbackState=lambda: None, setPosition=lambda _: None,
                                   stop=lambda: None)
        c.video = SimpleNamespace(videoSink=lambda: None)
        c.split_here()
        c.player = player
    encode = EncodeSettings(codec="h264", quality=12, preset="ultrafast").to_dict()
    for kw in ({"compress": True, "encode": encode}, {}):
        got = []
        for e in c.entries:
            opts = JobOptions(output_dir=str(WORK / "out_split_marks"), conflict_policy="overwrite", exact_cuts=True)
            r = run_job(ClipJob(str(src), segments=e.segments, options=opts, **kw), JobContext())
            got += [which(p, want) for p in pictures(r.outputs[0])]
        assert got == list(range(180)), kw
    w.close()


@pytest.mark.parametrize("name", MARK_CLIPS)
@pytest.mark.parametrize("real_player", [True, False])
def test_marks_keep_the_pictures_shown_when_they_were_set(name, real_player):
    """The first and last picture saved are the ones on screen at I and O, whichever way it is saved."""
    if name == "uneven.mp4" and not real_player:
        pytest.skip("without the player's own frame times the marks count evenly spaced frames")
    source, how = MARK_CLIPS[name]
    src = WORK / "marks" / name
    src.parent.mkdir(exist_ok=True)
    subprocess.run([ff.ffmpeg_bin(), "-v", "error", "-y", "-f", "lavfi", "-i", source, *how, "-c:v", "libx264",
                    "-preset", "veryfast", "-crf", "12", "-g", "30", "-bf", "2", str(src)], check=True)
    want = pictures(src)
    w = open_window("out_marks")
    c = w.clips
    c.add_paths([src])
    pump(10, lambda: c.entries)
    c.table.selectRow(0)
    fps = c.current.info.fps
    frame = SimpleNamespace(startTime=lambda: -1, endTime=lambda: -1)
    if real_player:
        if not HAVE_PLAYBACK:
            w.close()
            pytest.skip("needs Qt's player")
        from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
        sink = QVideoSink()
        c.player.setVideoSink(sink)
        pump(15, lambda: c.player.mediaStatus() == QMediaPlayer.LoadedMedia)
        c.player.pause()
        c.video = SimpleNamespace(videoSink=lambda: sink)
    else:
        c.video = SimpleNamespace(videoSink=lambda: SimpleNamespace(videoFrame=lambda: frame))

    def go(ms):
        """Move there and say which picture is shown."""
        c.player.setPosition(ms)
        if not real_player:
            c.player = SimpleNamespace(position=lambda: ms, playbackState=lambda: None, setPosition=lambda _: None)
            return frame_at(ms, fps)
        pump(5, lambda: sink.videoFrame().startTime() / 1000 - 1 <= ms <= sink.videoFrame().endTime() / 1000 + 1)
        pump(0.1)
        image = sink.videoFrame().toImage().scaled(160, 90).convertToFormat(QImage.Format_Grayscale8)
        return which(np.array(image.constBits()).reshape(90, -1)[:, :160].astype(int), want)

    player = c.player
    try:
        for a, b in ((500, 1500), (508, 1492), (1001, 1977), (0, 700)):
            first = go(a)
            c.mark_in()
            last = go(b)
            c.mark_out()
            seg = c.current.segments[-1]
            encode = EncodeSettings(codec="h264", quality=12, preset="ultrafast").to_dict()
            for how, kw in (("compressed", {"compress": True, "encode": encode}), ("smart cut", {})):
                opts = JobOptions(output_dir=str(WORK / "out_marks" / how), conflict_policy="overwrite", exact_cuts=True)
                r = run_job(ClipJob(str(src), segments=[seg], options=opts, **kw), JobContext())
                assert r.status == "done", r.messages
                got = pictures(r.outputs[0])
                start, end = which(got[0], want), which(got[-1], want)
                if name == "uneven.mp4":
                    # Qt can show a picture for longer than it lasts there, and skip the next one. (Some
                    # ffmpeg versions also fill the gaps with repeats, so the number isn't checked.)
                    assert start == first and end in (last, last + 1), (how, a, b, seg)
                else:
                    assert (start, end, len(got)) == (first, last, last - first + 1), (how, a, b, seg)
            c.clear_segments()
    finally:
        c.player = player
        w.close()


@pytest.mark.parametrize("fps", [30, 60])
def test_marking_the_last_picture_keeps_the_very_end(fps):
    """O on the last picture ended the part 1 ms before the end of the video, so a frame-exact cut
    re-encoded its last seconds instead of copying them."""
    src = WORK / "marks" / f"end{fps}.mp4"
    src.parent.mkdir(exist_ok=True)
    fx.run("-f", "lavfi", "-i", f"testsrc2=s=160x90:r={fps}:d=6", "-c:v", "libx264", "-preset", "ultrafast",
           "-g", str(fps), str(src))
    w = open_window("out_end")
    c = w.clips
    c.add_paths([src])
    pump(10, lambda: c.entries)
    c.table.selectRow(0)
    player, length = c.player, c.current.info.duration
    try:
        for ms, at_end in ((length * 1000, True), (length * 1000 - 5, True), (length * 1000 - 1500 / fps, False)):
            c.player = SimpleNamespace(position=lambda ms=int(ms): ms, playbackState=lambda: None)
            c.timeline.set_state(pending_in=2.0)
            c.mark_out()
            assert (c.current.segments == [(2.0, length)]) == at_end, (ms, c.current.segments)
            assert at_end or c.current.segments[0][1] == pytest.approx(length - 1 / fps, abs=0.0021)
            c.clear_segments()
    finally:
        c.player = player
        w.close()


def start_trimmer(*args):
    """Start Trimmer itself, with the tests' data folder."""
    return subprocess.Popen([sys.executable, str(ROOT / "trimmer.py"), *map(str, args)], cwd=WORK)


@pytest.fixture
def open_trimmer():
    """The main window, holding the lock as trimmer.py does."""
    w = open_window("out_one_window")
    one = one_window.OneWindow(w)
    assert one.start() == one_window.FIRST
    one.listen(w.come_forward)
    yield w, one
    one.timer.stop()
    one.lock.unlock()
    w.close()


def test_starting_trimmer_again_shows_the_open_window(open_trimmer):
    w, one = open_trimmer
    gameplay_clip()
    w.showMinimized()
    second = start_trimmer(Path("src") / "Gameplay clip.mp4")       # a path from the folder it was started in
    pump(20, lambda: second.poll() is not None)
    assert second.poll() == 0, "the second one closes by itself"
    pump(10, lambda: w.clips.entries)
    assert [e.path for e in w.clips.entries] == [gameplay_clip()]
    assert not w.isMinimized() and not list(one.folder.glob("open *"))


def test_a_stuck_or_closing_window_doesnt_keep_trimmer_from_opening(open_trimmer):
    w, one = open_trimmer
    other = one_window.OneWindow()
    one.timer.stop()                                                # stuck: it never looks
    assert other.start(wait=0.5) == one_window.NO_ANSWER
    assert not list(one.folder.glob("open *"))
    QTimer.singleShot(0, one.lock.unlock)
    pump(0.1)
    assert other.start(wait=0.5) == one_window.FIRST                # it closed
    other.lock.unlock()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows keeps a lock file from being deleted")
def test_a_lock_left_by_a_power_cut_is_taken_over():
    one = one_window.OneWindow()
    first = one_window.OneWindow()
    assert first.start() == one_window.FIRST
    left = one.lock_file.read_bytes()               # names a program that runs: this one
    first.lock.unlock()
    one.lock_file.write_bytes(left)
    assert one.start(wait=0.5) == one_window.FIRST
    one.lock.unlock()


def test_the_pc_stays_awake_only_while_the_queue_works(monkeypatch):
    calls = []
    monkeypatch.setattr(main_window, "keep_awake", calls.append)
    w = open_window("out_awake")
    q = w.queue
    q.add_jobs([ClipJob(str(gameplay_clip()), compress=True, encode=EncodeSettings(preset="slow").to_dict(),
                        options=JobOptions(output_dir=str(WORK / "out_awake")))])
    pump(10, lambda: q._est_task is None or not q._est_task.isRunning())
    assert not any(calls)
    q.start()
    pump(10, lambda: calls[-1])
    assert calls[-1]
    q.pause()
    pump(5, lambda: not calls[-1])
    assert not calls[-1], "paused"
    q.start_or_resume()
    pump(5, lambda: calls[-1])
    assert calls[-1]
    pump(60, lambda: q.items[0].status == "done" and not q.is_running())
    pump(0.3)
    assert q.items[0].status == "done" and not calls[-1]
    w.close()
