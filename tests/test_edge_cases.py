"""Edge cases found in the 1.4.2 review: odd sources, damaged settings files and leftovers."""

import json
import os

import pytest

from tests import fixtures as fx
from tests.fixtures import ctx, fresh, opts
from trimmer.core import encode as en
from trimmer.core import ffmpeg as ff
from trimmer.core import peek
from trimmer.core.encode import EncodeSettings, kept_ranges, sample_windows
from trimmer.core.jobs import ClipJob, MergeJob, run_job
from trimmer.core.settings import AppSettings
from trimmer.core.util import sanitize_filename, write_safely


def short_audio_clip(work):
    """10 s of picture whose sound stops at 6 s (a recording whose audio device dropped out)."""
    made = fx._made("short audio.mp4", ["-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=10",
                                        "-f", "lavfi", "-i", "sine=f=440:r=48000:d=6"],
                    ["-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-c:a", "aac", "-b:a", "96k"])
    return fx._copied(made, work / "short_audio" / "Short audio.mp4")


# ------------------------------------------------- a kept part with no sound

def test_trim_after_the_sound_stops_fails_in_plain_words(work):
    """A part after the sound stops crashed with "unsupported format string passed to
    NoneType.__format__" instead of saying what was wrong."""
    src = short_audio_clip(work)
    out = fresh(work, "out_short_audio")
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(7.0, None)], options=opts(out)), c)
    assert r.status == "failed", logs
    assert r.messages[0].startswith("the audio stops before this part: no audio found between 7.00s and the end")
    assert "Untick its audio tracks" in r.messages[0]
    assert not list(out.iterdir())
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(7.0, None)], options=opts(out, exact_cuts=True)), c)
    assert r.status == "failed" and "sound may stop before the part kept" in r.messages[0], (r.messages, logs)
    assert not list(out.iterdir())
    c, logs = ctx()                     # what the message says to do works
    r = run_job(ClipJob(str(src), segments=[(7.0, None)], audio_tracks=[], options=opts(out)), c)
    assert r.status == "done", logs
    assert abs(ff.probe(next(out.iterdir()), use_cache=False).duration - 3.0) < 0.2


# ------------------------------------------------- auto quality looks at the kept parts

def test_kept_ranges():
    assert kept_ranges([], 60) is None
    assert kept_ranges([(0, None)], 60) is None                 # the whole clip
    assert kept_ranges([(0, 60)], 60) is None
    assert kept_ranges([(10, 20), (30, None)], 60) == [(10.0, 20.0), (30.0, 60.0)]
    assert kept_ranges([(10, 90)], 60) == [(10.0, 60.0)]        # past the end
    assert kept_ranges([(5, 5.01)], 60) is None                 # nothing kept to sample


def test_sample_windows_stay_inside_the_kept_parts():
    assert sample_windows(600) == en.pick_sample_windows(600)
    ranges = [(100.0, 130.0)]
    for start, length in sample_windows(600, ranges):
        assert 100 <= start and start + length <= 130 + 1e-9
    ranges = [(100.0, 110.0), (300.0, 302.0)]            # a window that runs past a part goes on in the next
    windows = sample_windows(600, ranges)
    assert all(any(a <= s and s + n <= b + 1e-9 for a, b in ranges) for s, n in windows), windows
    assert abs(sum(n for _, n in windows) - 7.5) < 1e-6
    [(start, length)] = sample_windows(600, [(590.0, 600.0)])   # a short trim: one window over all of it
    assert start == 590 and abs(length - 7.5) < 1e-6


def test_trimmed_clip_is_analysed_on_what_it_keeps(work, monkeypatch):
    from trimmer.core.jobs import clip_job
    src = fx.single_clip(work / "single")
    seen = []

    def fake_resolve(src, info, settings, cancel=None, log=None, ranges=None):
        seen.append(ranges)
        return 30, "auto2"
    monkeypatch.setattr(clip_job, "resolve_quality", fake_resolve)
    enc = EncodeSettings(codec="h264", quality="auto2", preset="ultrafast").to_dict()
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(2.0, 6.0), (12.0, None)], compress=True, encode=enc,
                        options=opts(fresh(work, "out_auto_trim"))), c)
    assert r.status == "done", logs
    assert seen and seen[0][0] == (2.0, 6.0) and seen[0][1][0] == 12.0


def test_auto_settings_analysis_of_a_trim(work, monkeypatch):
    from trimmer.core.jobs import run as run_mod
    src = fx.single_clip(work / "single")
    seen = []

    def fake_pick(src, info, settings, cancel=None, log=None, on_step=None, ranges=None):
        seen.append(ranges)
        raise ff.FFmpegError("stop here")
    monkeypatch.setattr(run_mod, "pick_settings", fake_pick)
    enc = EncodeSettings(quality="autoset", preset="ultrafast").to_dict()
    with pytest.raises(ff.FFmpegError):
        run_mod.analyse_job(ClipJob(str(src), segments=[(4.0, 9.0)], compress=True, encode=enc), None, None)
    with pytest.raises(ff.FFmpegError):
        run_mod.analyse_job(MergeJob([str(src)], compress=True, encode=enc), None, None)
    assert seen == [[(4.0, 9.0)], None]


# ------------------------------------------------- files and settings

def test_reserved_windows_names_are_made_safe():
    for name in ("con", "CON", "nul.mp4", "Com1.mkv", "lpt9", "aux. ", "prn  "):
        assert sanitize_filename(name).startswith("_"), name
    for name in ("console", "PRN (trimmed)", "connor.mp4", "com10", "Replay 2026"):
        assert sanitize_filename(name) == name
    assert sanitize_filename("clip . ") == "clip"
    assert sanitize_filename(" ... ") == "untitled"


def test_write_safely_leaves_no_temp_file_when_it_cant_replace(work, monkeypatch):
    folder = fresh(work, "write_safely")
    target = folder / "queue.json"
    target.write_text("old", encoding="utf-8")
    real = os.replace

    def blocked(a, b):                  # a virus scanner holding the file
        if str(a).endswith(".tmp"):
            raise PermissionError("in use")
        return real(a, b)
    monkeypatch.setattr(os, "replace", blocked)
    with pytest.raises(OSError):
        write_safely(target, "new")
    assert not [p for p in folder.iterdir() if p.name.endswith(".tmp")], list(folder.iterdir())


def test_hand_edited_numbers_in_encode_settings():
    s = EncodeSettings.from_dict({"target_size_mb": "8", "max_height": "720.0", "max_fps": None,
                                  "keyframe_interval": -3})
    assert (s.target_size_mb, s.max_height, s.max_fps, s.keyframe_interval) == (8.0, 720, 0, 0)
    assert isinstance(s.max_height, int)
    s = EncodeSettings.from_dict({"target_size_mb": float("nan"), "max_height": 99999, "max_fps": "fast"})
    assert (s.target_size_mb, s.max_height, s.max_fps) == (25.0, 10000, 0)
    s = EncodeSettings.from_dict({"target_size_mb": 10, "max_fps": 60})     # good values are kept as they are
    assert s.target_size_mb == 10 and s.max_fps == 60


def test_damaged_presets_in_the_settings_file(work, monkeypatch):
    path = fresh(work, "settings_presets") / "settings.json"
    monkeypatch.setattr(AppSettings, "path", classmethod(lambda cls: path))
    path.write_text(json.dumps({"presets": {"Good": {"codec": "h265", "quality": 26, "max_height": "1080"},
                                            "Broken": "x", "List": [1, 2]},
                                "hidden_presets": ["Broken", "Good"]}), encoding="utf-8")
    s = AppSettings.load()
    assert "Broken" not in s.presets and "List" not in s.presets
    assert s.presets["Good"]["codec"] == "h265" and s.presets["Good"]["max_height"] == 1080
    assert s.hidden_presets == ["Good"]


def test_long_recordings_draw_their_waveform_at_a_lower_rate(monkeypatch):
    lengths = {"short.mp4": 600.0, "long.mp4": 7200.0, "huge.mp4": 1e6, "unknown.mp4": 0.0}

    def fake_probe(path, *a, **k):
        info = ff.MediaInfo(path=str(path))
        info.duration = lengths[os.path.basename(str(path))]
        return info
    monkeypatch.setattr(ff, "probe", fake_probe)
    assert peek._rate("short.mp4") == peek.RATE
    assert peek._rate("unknown.mp4") == peek.RATE
    assert peek._rate("long.mp4") == peek.RATE * peek.FULL_RATE_SECONDS // 7200
    assert peek._rate("huge.mp4") == 1000


def test_ffmpeg_is_stopped_if_reporting_progress_fails(work):
    out = fresh(work, "out_progress_error") / "x.mkv"

    def broken(p):
        raise RuntimeError("progress display broke")
    with pytest.raises(RuntimeError):
        ff.run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=30", "-c:v", "libx264",
                       "-preset", "ultrafast", "-y", str(out)], 30.0, on_progress=broken, output_path=out)
    assert not out.exists()
    assert not [p for p in ff._children if p.poll() is None], "ffmpeg still running"


def test_an_analysed_job_is_still_a_duplicate():
    from trimmer.gui.queue_checks import job_signature
    enc = EncodeSettings(quality="autoset").to_dict()
    a = ClipJob("C:/x.mp4", compress=True, encode=enc)
    b = ClipJob("C:/x.mp4", compress=True, encode={**enc, "chosen": {"codec": "h265", "quality": 30}})
    assert job_signature(a) == job_signature(b)
    assert job_signature(a) != job_signature(ClipJob("C:/x.mp4", compress=True, encode={**enc, "codec": "av1"}))
