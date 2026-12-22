"""Edge cases found in the 1.4.2 review: odd sources, damaged settings files and leftovers."""

import json
import os
from pathlib import Path

import pytest

from tests import fixtures as fx
from tests.fixtures import ctx, fresh, opts
from trimmer.core import encode as en
from trimmer.core import ffmpeg as ff
from trimmer.core import packets as pk
from trimmer.core import peek, rescue, smartcut
from trimmer.core.encode import EncodeSettings, kept_ranges, sample_windows
from trimmer.core.jobs import ClipJob, MergeJob, check_copy_trim, clip_job, merge_fallback, run_job
from trimmer.core.render import Span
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


# ------------------------------------------------- awkward recordings (from the output stress test)

def _frame_times(path):
    out = ff.run_quiet([ff.ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "frame=best_effort_timestamp_time", "-of", "csv=p=0", str(path)])
    return [float(x.strip(",")) for x in out.stdout.split() if x.strip(",") not in ("", "N/A")]


def _rotation(path):
    out = ff.run_quiet([ff.ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream_side_data=rotation", "-of", "csv=p=0", str(path)])
    return int(float(out.stdout.split()[0].strip(","))) if out.stdout.split() else 0


def late_track_clip(work):
    """The sync clip, but its second track starts 0.7 s late (its beeps still match the flashes)."""
    beep = "if(gte({t}\\,1)*lt(mod({t}-1\\,2)\\,0.05)\\,0.8*sin(2*PI*{f}*{t})\\,0.05*sin(2*PI*{b}*{t}))"
    made = fx._made("late track.mp4",
                    ["-f", "lavfi", "-i", "testsrc2=s=320x180:r=60:d=14,drawbox=c=white:t=fill:"
                                          "enable='gte(t,1)*lt(mod(t-1,2),0.0167)'",
                     "-f", "lavfi", "-i", f"aevalsrc='{beep.format(t='t', f=1000, b=300)}':s=48000:d=14",
                     "-itsoffset", "0.7", "-f", "lavfi",
                     "-i", f"aevalsrc='{beep.format(t='(t+0.7)', f=500, b=200)}':s=48000:d=13.3"],
                    ["-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                     "-g", "120", "-bf", "2", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k"])
    return fx._copied(made, work / "late_track" / "Late track.mp4")


def test_cut_out_parts_dont_overlap_at_the_joins(work):
    """A lossless copy of several parts put the next part's first two or three pictures on top of
    the previous part's last ones (same times), so players stuttered at every join."""
    from tests.test_engine import _sync_errors
    src = fx.sync_clip(work / "sync")
    out = fresh(work, "out_copy_joins")
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(2.5, 6.2), (8.3, 12.9), (15.7, 21.1)], options=opts(out)), c)
    assert r.status == "done", logs
    f = next(out.glob("*.mp4"))
    times = _frame_times(f)
    assert all(b > a for a, b in zip(times, times[1:])), [(a, b) for a, b in zip(times, times[1:]) if b <= a]
    errs = _sync_errors(f)
    assert len(errs) >= 12 and max(abs(e) for e in errs) < 0.012, errs


def test_apostrophes_in_names_still_cut_exactly(work):
    """Smart cut's lists didn't quote the file name, so "Today's best" always fell back to
    re-encoding the whole trim."""
    src = fx._copied(fx.sync_clip(work / "sync"), work / "it's here" / "Today's best.mp4")
    out = fresh(work, "out_apostrophe")
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(2.5, 6.2), (8.3, 12.9)], options=opts(out, exact_cuts=True)), c)
    assert r.status == "done", logs
    assert not any("instead" in line for line in logs), logs


def test_recording_that_doesnt_start_at_zero(work):
    """MPEG-TS recordings start at 1.4 s or so: lossless trims used the wrong times and failed."""
    from tests.test_engine import _sync_errors
    made = fx._made("offset.ts", ["-i", str(fx.sync_clip(work / "sync"))],
                    ["-map", "0", "-c", "copy", "-output_ts_offset", "1.4"])
    src = fx._copied(made, work / "ts" / "Recording.ts")
    out = fresh(work, "out_ts_copy")
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(4.5, 11.5)], options=opts(out)), c)
    assert r.status == "done", logs
    f = next(out.glob("*.mp4"))
    assert 6.9 < ff.probe(f, use_cache=False).duration < 9.2
    errs = _sync_errors(f)
    assert len(errs) >= 4 and max(abs(e) for e in errs) < 0.025, errs


def test_a_track_that_starts_late_stays_in_sync(work):
    """Re-encoded parts and mixes moved a track that starts late (and all sound after a hole)
    earlier than its picture: each part's audio was started at its first sample."""
    from tests.test_engine import _sync_errors
    src = late_track_clip(work)
    parts = [(0.5, 3.4), (5.2, 8.1), (10.4, 12.9)]
    for name, kw in (("compress", dict(compress=True, encode=EncodeSettings(codec="h264", quality=20,
                                                                           preset="ultrafast").to_dict())),
                     ("mix", dict(mix_tracks=[0, 1])),
                     ("mix_exact", dict(mix_tracks=[0, 1], exact=True)),
                     ("volume", dict(volumes={"1": 0.8}))):
        out = fresh(work, f"out_late_{name}")
        c, logs = ctx()
        exact = kw.pop("exact", False)
        r = run_job(ClipJob(str(src), segments=parts, options=opts(out, exact_cuts=exact), **kw), c)
        assert r.status == "done", (name, logs)
        errs = _sync_errors(next(out.glob("*.mp4")))
        assert len(errs) >= 4 and max(abs(e) for e in errs) < 0.025, (name, errs)


def test_rotated_phone_clip_cuts_exactly_and_stays_upright(work):
    """Smart cut turned the re-encoded pieces upright but not the copied ones, so it always fell
    back to re-encoding (and its pieces would have lost the rotation)."""
    made = fx._made("rotated.mp4", ["-display_rotation:v:0", "90", "-i", str(fx.sync_clip(work / "sync"))],
                    ["-map", "0", "-c", "copy"])
    src = fx._copied(made, work / "rotated" / "Phone clip.mp4")
    out = fresh(work, "out_rotated")
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(2.5, 6.2)], options=opts(out, exact_cuts=True)), c)
    assert r.status == "done", logs
    assert not any("instead" in line for line in logs), logs
    assert _rotation(next(out.glob("*.mp4"))) == 90


def test_rotated_clip_with_an_old_ffmpeg_falls_back_upright(work, monkeypatch):
    """An ffmpeg without -display_rotation can't keep a smart cut upright: it re-encodes instead
    of failing the save."""
    made = fx._made("rotated.mp4", ["-display_rotation:v:0", "90", "-i", str(fx.sync_clip(work / "sync"))],
                    ["-map", "0", "-c", "copy"])
    src = fx._copied(made, work / "rotated old" / "Phone clip.mp4")
    out = fresh(work, "out_rotated_old")
    monkeypatch.setattr(ff, "can_set_rotation", lambda: False)
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(2.5, 6.2)], options=opts(out, exact_cuts=True)), c)
    assert r.status == "done", logs
    assert any("instead" in line for line in logs), logs
    info = ff.probe(next(out.glob("*.mp4")), use_cache=False)
    assert info.height > info.width or _rotation(next(out.glob("*.mp4"))) in (90, -90, 270)


def test_odd_sized_capture_can_be_compressed(work):
    """A 321x181 window capture couldn't be compressed: 4:2:0 needs an even size."""
    made = fx._made("odd size.mkv", ["-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=3"],
                    ["-vf", "scale=321:181", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv444p"])
    src = fx._copied(made, work / "odd" / "Window capture.mkv")
    out = fresh(work, "out_odd")
    c, logs = ctx()
    r = run_job(ClipJob(str(src), compress=True, options=opts(out),
                        encode=EncodeSettings(codec="h264", quality=28, preset="ultrafast").to_dict()), c)
    assert r.status == "done", logs
    info = ff.probe(next(out.glob("*.mkv")), use_cache=False)
    assert (info.width, info.height) == (320, 180)


def test_tests_never_read_the_old_merge_settings_in_the_home_folder(work, monkeypatch):
    """The first-run import of the old obs_merge.py settings read ~/.obs_merge_settings.json even
    with a separate settings folder (TRIMMER_DATA_DIR, as the tests use), so a tester's own file
    changed what the tests saw. With that folder set it's left alone."""
    from trimmer.core import settings as st
    old = work / "old merge settings.json"
    old.write_text(json.dumps({"generate_clip_log": True, "extra_trim_padding": 2.5}), encoding="utf-8")
    monkeypatch.setattr(st, "OLD_MERGE_SETTINGS", old)
    monkeypatch.setenv("TRIMMER_DATA_DIR", str(work / "data"))
    s = AppSettings()
    before = (s.generate_clip_log, s.extra_trim_padding)
    s._import_old_merge_settings()
    assert (s.generate_clip_log, s.extra_trim_padding) == before
    monkeypatch.delenv("TRIMMER_DATA_DIR")
    s._import_old_merge_settings()                       # the real app still carries them over
    assert (s.generate_clip_log, s.extra_trim_padding) == (True, 2.5)


def test_lossless_sound_waits_for_a_piece_that_starts_after_its_first_packet(monkeypatch):
    """Newer ffmpeg builds carry the source's AAC priming (1024 samples) onto each cut audio
    piece, so the piece starts 21 ms after its first packet; the concat demuxer starts it at its
    start time, and every lossless trim's sound came out 21 ms early. The lead is measured and
    the joined sound delayed by it (on ffmpeg 6.1 the piece starts at its first packet: no change)."""
    from types import SimpleNamespace

    from trimmer.core import render
    probe = {"packets": [{"pts_time": "0.000000"}], "format": {"start_time": "0.021333"}}
    monkeypatch.setattr(ff, "run_quiet", lambda cmd, **k: SimpleNamespace(stdout=json.dumps(probe)))
    assert abs(render._concat_lead(Path("piece.mka"), 0.004) - (0.004 + 0.021333)) < 1e-9
    probe["format"]["start_time"] = "0.000000"
    assert abs(render._concat_lead(Path("piece.mka"), 0.004) - 0.004) < 1e-9
    monkeypatch.setattr(ff, "run_quiet", lambda cmd, **k: SimpleNamespace(stdout="not json"))
    assert render._concat_lead(Path("piece.mka"), 0.004) == 0.004


# ------------------------------------------------- the same picture twice in a recording

def test_a_lossless_trim_can_start_on_a_picture_seen_before(work):
    """Black (or a still menu) at 0-4 s and again at 8-12 s, encoded the same both times. The check
    looked for the trim's first frame from the start of the recording, found the first black screen,
    and failed a trim that was fine."""
    black = "testsrc2=s=320x180:r=30:d=16,drawbox=c=black:t=fill:enable='lt(t,4)+between(t,8,11.99)'"
    made = fx._made("black twice.mp4", ["-f", "lavfi", "-i", black, "-f", "lavfi", "-i", "sine=f=440:r=48000:d=16"],
                    ["-c:v", "libx264", "-preset", "veryfast", "-qp", "23", "-g", "30", "-x264-params", "scenecut=0",
                     "-c:a", "aac", "-b:a", "96k"])
    src = fx._copied(made, work / "black_twice" / "Black twice.mp4")
    hashes = pk.read_packets(src, "video").hashes
    assert hashes.index(hashes[9 * 30]) < 4 * 30, "the two black parts should be encoded the same"
    out = fresh(work, "out_black_twice")
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(9.2, 15.0)], options=opts(out)), c)
    assert r.status == "done", (r.messages, logs)
    assert abs(ff.probe(r.outputs[0], use_cache=False).duration - 6.0) < 0.2


def test_the_trim_check_still_catches_a_wrong_start(work):
    src = fx.single_clip(work / "single")
    out = fresh(work, "out_wrong_start")
    r = run_job(ClipJob(str(src), segments=[(6.0, 12.0)], options=opts(out)), ctx()[0])
    st = ff.probe(src).start_time
    assert check_copy_trim(src, Path(r.outputs[0]), 6.0 + st, 12.0 + st) is None
    assert "after the requested start" in check_copy_trim(src, Path(r.outputs[0]), 2.0 + st, 12.0 + st)
    assert "before the requested end" in check_copy_trim(src, Path(r.outputs[0]), 6.0 + st, 18.0 + st)


# ------------------------------------------- pictures missing at the end

def uneven_clip(work, picture, sound):
    """A clip whose picture and sound stop at different times (seconds)."""
    name = f"picture {picture} sound {sound}.mp4"
    made = fx._made(name, ["-f", "lavfi", "-i", f"testsrc2=s=320x180:r=30:d={picture}",
                           "-f", "lavfi", "-i", f"sine=f=440:r=48000:d={sound}"],
                    ["-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-c:a", "aac", "-b:a", "96k"])
    return fx._copied(made, work / "uneven" / name)


def test_reading_to_the_end_gets_every_frame(work, monkeypatch):
    """ffprobe up to 8.0 stops at a random point when it is given a start and no end. glibc can fill the
    memory it reads that from, which makes it happen every time (on Windows it happened by itself)."""
    monkeypatch.setenv("MALLOC_PERTURB_", "85")
    src = uneven_clip(work, 10, 10)
    assert not ff.read_from(4.0).endswith("%")
    rows = ff.packet_rows(src, "v:0", "pts_time", ("-read_intervals", ff.read_from(4.0)))
    assert len(rows) == 180
    plan = smartcut.plan_span(Span(src, ff.probe(src), 4.5, None))
    assert sum(p.frames for p in plan) == 165
    bad = fx.unreadable_middle_clip(work / "rescue_src")
    assert len(rescue.readable_stretches(bad, ff.probe(bad, use_cache=False))) == 2


def test_a_smart_cut_never_trusts_a_short_list_of_frames(work, monkeypatch):
    """The finished file was compared with the same list, so the picture stopped early while the sound
    went on, and it said Done."""
    src = uneven_clip(work, 10, 10)
    out = fresh(work, "out_short_list")
    real = ff.packet_rows

    def cut_off(path, stream, fields, options=(), cancel=None):
        rows = real(path, stream, fields, options, cancel)
        return rows[:len(rows) // 2] if "-read_intervals" in options else rows
    monkeypatch.setattr(ff, "packet_rows", cut_off)
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(4.5, None)], options=opts(out, exact_cuts=True)), c)
    assert r.status == "done", (r.messages, logs)
    assert any("of the 165 frames to keep were found" in line for line in logs), logs
    assert len(pk.read_pts(Path(r.outputs[0]))) == 165


@pytest.mark.parametrize("kind", ["copy", "smart cut", "encode"])
def test_an_output_whose_picture_stops_early_is_never_saved(work, monkeypatch, kind):
    src = uneven_clip(work, 10, 10)
    short = uneven_clip(work, 4, 6)
    out = fresh(work, "out_picture_stops")

    def write_short(*a, **k):
        part = a[1]
        ff.run_checked(["-i", str(short), "-c", "copy", "-y", str(part)])
        return ff.RunResult("ok")
    monkeypatch.setattr(clip_job, "render", write_short)
    monkeypatch.setattr(clip_job, "smart_render", write_short)
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(4.0, None)], compress=kind == "encode",
                        encode=EncodeSettings(codec="h264", quality=30, preset="ultrafast").to_dict(),
                        options=opts(out, exact_cuts=kind == "smart cut", delete_originals=True)), c)
    assert r.status == "failed" and src.exists() and not r.deleted, (r.messages, logs)
    assert not list(out.glob("*")), logs
    if kind != "copy":          # a copy is compared with the original's packets first
        assert "the picture stops 2.0s before the end" in " ".join(r.messages + logs), (r.messages, logs)


@pytest.mark.parametrize("kind", ["copy", "smart cut", "encode"])
def test_a_clip_whose_own_picture_stops_early_still_saves(work, kind):
    src = uneven_clip(work, 6, 10)
    for segments in ([(2.5, None)], [(1.0, 3.0), (4.5, 9.0)]):
        out = fresh(work, "out_own_picture")
        c, logs = ctx()
        r = run_job(ClipJob(str(src), segments=segments, compress=kind == "encode",
                            encode=EncodeSettings(codec="h264", quality=30, preset="ultrafast").to_dict(),
                            options=opts(out, exact_cuts=kind == "smart cut")), c)
        assert r.status == "done", (segments, r.messages, logs)


# ------------------------------------------------- a kept part that starts in a hole of its picture

@pytest.mark.parametrize("volume", [1.0, 0.5], ids=["sound as it is", "sound changed"])
@pytest.mark.parametrize("segments", [[(9.0, 14.0)], [(1.0, 3.0), (9.0, 14.0)]], ids=["one part", "joined"])
def test_a_part_starting_in_a_hole_keeps_its_picture_in_time(work, segments, volume):
    """The picture stops from 8 to 10.5 s while the sound runs on. Compressed from 9 s, the picture was
    moved to the part's start: 1.5 s ahead of the sound, and 1.5 s on past the end of the part (which
    failed the whole save when it was the only one)."""
    src = fx.gap_clip(work / "gap_start")
    out = fresh(work, "out_gap_start")
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=segments, compress=True, volumes={"0": volume},
                        encode=EncodeSettings(codec="h264", quality=30, preset="ultrafast").to_dict(),
                        options=opts(out)), c)
    assert r.status == "done", (r.messages, logs)
    made = Path(r.outputs[0])
    start = ff.probe(made, use_cache=False).start_time
    before = sum(b - a for a, b in segments[:-1])
    pts = [t - start - before for t in pk.read_pts(made)]
    shown = [t for t in pts if t > 0.02]
    assert abs(shown[0] - 1.5) < 0.1, shown[:3]             # as in the source: 10.5 s, 1.5 s into the part
    assert abs(shown[-1] - 5.0) < 0.1, shown[-3:]
    assert len(shown) == pytest.approx(3.5 * 30, abs=2)


def test_replays_saved_separately_are_checked_for_missing_frames(work, monkeypatch):
    """Re-encoded replays that are kept as separate files were only checked for their length when their
    frames couldn't be matched, so one with frames missing in the middle was saved as fine."""
    clips = fx.gap_replays(work / "separate_replays")
    real = merge_fallback.render

    def run(name):
        out = fresh(work, name)
        c, logs = ctx()
        r = run_job(MergeJob([str(p) for p in clips], compress=True,
                             encode=EncodeSettings(codec="h264", quality=30, preset="ultrafast").to_dict(),
                             options=opts(out, merge_mode="trim", use_packet_matching=False)), c)
        return r, logs, [p.name for p in out.rglob("*.mkv")]
    r, logs, files = run("out_separate")
    assert r.status == "done" and len(files) == 2, (r.messages, logs)
    assert any("with no frames at" in w for w in r.warnings), r.warnings        # the source's own gap: only reported

    def drop_frames(spans, part, **k):
        whole = part.with_name("whole" + part.suffix)
        result = real(spans, whole, **k)
        ff.run_checked(["-i", str(whole), "-vf", "select='not(between(t,1,2.5))'", "-fps_mode", "passthrough",
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "copy", "-y", str(part)])
        whole.unlink()
        return result
    monkeypatch.setattr(merge_fallback, "render", drop_frames)
    r, logs, files = run("out_separate_holed")
    assert r.status == "failed" and not files, (r.messages, logs, files)
    assert "gap in its frames at 0:0" in r.messages[0], r.messages
