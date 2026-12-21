"""Small things about the window: closing in the middle of an estimate, picking another ffmpeg folder
and the Delete keys."""

import shutil
import time

import pytest

from tests.gui_helpers import WORK, gameplay_clip, obs_stream, pump, window
from trimmer.core import ffmpeg as ff
from trimmer.core.encode import EncodeSettings
from trimmer.core.estimate import prepare_job
from trimmer.core.ffmpeg import Cancelled, CancelToken
from trimmer.core.jobs import ClipJob, JobOptions
from trimmer.gui import main_window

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
