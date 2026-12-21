"""A failed ffmpeg run is explained in plain words on the first line."""

import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import fixtures as fx
from tests.fixtures import ctx, fresh, opts
from trimmer.core import ffmpeg as ff
from trimmer.core import smartcut
from trimmer.core.encode import EncodeSettings
from trimmer.core.ffmpeg import Cancelled
from trimmer.core.jobs import ClipJob, MergeJob, output, run_job


@pytest.mark.parametrize("stderr, meaning", [
    ("[out#0/mp4 @ 0x1] Error writing trailer: No space left on device\nConversion failed!", "disk is full"),
    ("Error opening output file D:\\x.part.mp4.\nError opening output files: Permission denied", "wouldn't let"),
    ("[h264_nvenc @ 0x1] OpenEncodeSessionEx failed: unsupported device (2): (no details)", "NVIDIA encoder"),
    ("[hevc_nvenc @ 0x1] Driver does not support the required nvenc API version.", "NVIDIA encoder"),
    ("[mov,mp4 @ 0x1] moov atom not found\nD:\\Replay.mp4: Invalid data found when processing input", "damaged"),
    ("[vost#0:0 @ 0x1] Unknown encoder 'libsvtav1'", "doesn't have the encoder"),
])
def test_common_failures_are_explained(stderr, meaning):
    assert meaning in ff.explain_failure(stderr)


def test_other_failures_show_ffmpegs_last_error_line():
    text = "Input #0, mov...\n  Stream #0:0: Video: h264\n[aac @ 0x1] Too many bits per frame requested\nConversion failed!\n"
    assert ff.explain_failure(text) == "[aac @ 0x1] Too many bits per frame requested"
    assert ff.explain_failure("") == "ffmpeg stopped with an error."


def test_failure_puts_the_reason_first_and_ffmpegs_output_after():
    e = ff.failure("Saving failed", ff.RunResult("failed", "something\nNo space left on device\n"))
    first, rest = str(e).split("\n", 1)
    assert first == "Saving failed: the disk is full. Free some space where the output is saved and retry."
    assert "No space left on device" in rest


@pytest.mark.skipif(sys.platform == "win32", reason="read-only folders work differently on Windows")
def test_a_real_failed_save_says_why(work, monkeypatch):
    src = fx.single_clip(work / "single")
    out = fresh(work, "out_fail")
    c, logs = ctx()
    real = ff.run_ffmpeg

    def no_space(args, *a, **k):        # ffmpeg as it fails when the disk fills up mid-encode
        r = real(args, *a, **k)
        if not r.ok:
            return r
        Path(k["output_path"]).unlink()  # run_ffmpeg removes a failed run's partial output
        return ff.RunResult("failed", "[out#0/mp4 @ 0x1] Error writing trailer: No space left on device\n"
                                      "Conversion failed!")
    monkeypatch.setattr(ff, "run_ffmpeg", no_space)
    enc = EncodeSettings(codec="h264", quality=30, preset="ultrafast").to_dict()
    r = run_job(ClipJob(str(src), compress=True, encode=enc, options=opts(out)), c)
    assert r.status == "failed"
    assert r.messages[0].splitlines()[0].startswith("Saving failed: the disk is full")
    assert not list(out.iterdir())          # nothing half-written was left behind
    shutil.rmtree(out, ignore_errors=True)


def test_a_cancelled_copy_leaves_nothing_behind(work, monkeypatch):
    src = fx.single_clip(work / "single")
    out = fresh(work, "out_cancel_copy")
    c, logs = ctx()
    real = shutil.copyfile

    def copy_then_cancel(a, b, *k, **kw):      # Cancel pressed while the file was being copied
        real(a, b, *k, **kw)
        c.cancel.cancel()
    monkeypatch.setattr(shutil, "copyfile", copy_then_cancel)
    with pytest.raises(Cancelled):
        run_job(ClipJob(str(src), options=opts(out, add_operation_tags=False)), c)
    assert not list(out.iterdir()), list(out.iterdir())


def test_an_audio_rip_of_a_cut_off_source_keeps_what_could_be_read(work):
    broken = fx.cut_off_clip(fresh(work, "damaged_rip_src"))
    out = fresh(work, "out_damaged_rip")
    c, logs = ctx()
    r = run_job(ClipJob(str(broken), make_video=False, rip_audio_tracks=[0], options=opts(out, rip_format="copy")), c)
    assert r.status == "failed" and r.messages[0].startswith("Track 1 failed verification"), (r.messages, logs)
    assert "damaged" in r.messages[0]
    [kept] = out.iterdir()
    assert " - Track 1" in kept.name and "(partial, first " in kept.name, kept.name
    assert 10 < ff.probe(kept, use_cache=False).duration < 19


def test_a_smart_cut_cancelled_while_its_joins_are_checked_leaves_nothing_behind(work, monkeypatch):
    src = fx.single_clip(work / "single")
    out = fresh(work, "out_cancel_smart")
    c, logs = ctx()
    real = smartcut.verify_seams

    def cancel_then_check(*a, **k):
        assert [p.name for p in out.iterdir()], "the joined file is written by now"
        c.cancel.cancel()
        return real(*a, **k)
    monkeypatch.setattr(smartcut, "verify_seams", cancel_then_check)
    with pytest.raises(Cancelled):
        run_job(ClipJob(str(src), segments=[(3.3, 9.0)], options=opts(out, exact_cuts=True)), c)
    assert not list(out.iterdir()), list(out.iterdir())


def test_a_short_trim_doesnt_need_room_for_the_whole_recording(work, monkeypatch):
    src = fx.single_clip(work / "single", seconds=20)
    size = src.stat().st_size
    room = [int(size * 0.8)]
    monkeypatch.setattr(output.shutil, "disk_usage", lambda p: SimpleNamespace(total=size * 9, used=0, free=room[0]))
    out = fresh(work, "out_space")
    r = run_job(ClipJob(str(src), segments=[(2.0, 5.0)], options=opts(out)), ctx()[0])
    assert r.status == "done", r.messages
    for segments in ([], [(0.0, None)], [(0.0, 18.0)]):          # these keep (nearly) all of it
        r = run_job(ClipJob(str(src), segments=segments, options=opts(out)), ctx()[0])
        assert r.status == "failed" and "Not enough free space" in r.messages[0], (segments, r.messages)
    room[0] = int(size * 0.3)
    r = run_job(ClipJob(str(src), segments=[(2.0, 5.0)], options=opts(out)), ctx()[0])
    assert r.status == "failed" and "Not enough free space" in r.messages[0], r.messages


@pytest.mark.parametrize("kind", ["smart cut", "copy", "exact merge"])
def test_every_read_of_a_whole_file_can_be_cancelled(work, monkeypatch, kind):
    """Reading all packets of a long recording takes a while: Cancel and Pause have to reach it."""
    real, reads = ff._run, []

    def run(cmd, *a, cancel=None, **k):
        if any("packet" in str(x) or "framemd5" in str(x) for x in cmd):
            reads.append((cancel, cmd))
        return real(cmd, *a, cancel=cancel, **k)
    monkeypatch.setattr(ff, "_run", run)
    out = fresh(work, "out_reads")
    if kind == "exact merge":
        job = MergeJob([str(p) for p in fx.shared_replays(work / "shared")[:3]], options=opts(out))
    else:
        job = ClipJob(str(fx.single_clip(work / "single")), segments=[(1.1, 5.5), (9.25, 14.0)],
                      options=opts(out, exact_cuts=kind == "smart cut"))
    c, logs = ctx()
    assert run_job(job, c).status == "done", logs
    assert len(reads) > 3 and all(cancel is c.cancel for cancel, _ in reads), \
        [cmd for cancel, cmd in reads if cancel is None]
