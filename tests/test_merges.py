"""Merges that can't keep everything: a replay that can't be read, or an audio track only some of
them have. The merge is still made, but says what is missing and never deletes the originals."""

import subprocess
from pathlib import Path

import pytest

from tests import fixtures as fx
from tests.fixtures import ctx, fresh, opts
from trimmer.core import ffmpeg as ff
from trimmer.core.describe import gap_note
from trimmer.core.encode import EncodeSettings
from trimmer.core.jobs import JobResult, MergeJob, run_job


def n_audio(path) -> int:
    return len(ff.probe(path, use_cache=False).audio)


@pytest.fixture
def replays(work):
    """Four replays of one session, the second without its last audio track."""
    clips = fx.shared_replays(fresh(work, "uneven_replays"))[:4]
    whole = clips[1].with_name("whole.mp4")
    clips[1].replace(whole)
    subprocess.run([ff.ffmpeg_bin(), "-v", "error", "-y", "-i", str(whole), "-map", "0:v", "-map", "0:a:0",
                    "-c", "copy", str(clips[1])], check=True)
    whole.unlink()
    assert [n_audio(c) for c in clips] == [2, 1, 2, 2]
    return clips


def merge(work, clips, name, **kw):
    o = kw.pop("options", {})
    c, logs = ctx()
    return run_job(MergeJob([str(p) for p in clips], options=opts(fresh(work, name), **o), **kw), c), logs


def test_a_track_some_replays_lack_is_reported_and_the_originals_stay(work, replays):
    r, logs = merge(work, replays, "out_uneven", options={"delete_originals": True, "permanent_delete": True})
    assert r.status == "done", logs
    assert n_audio(r.outputs[0]) == 1
    note = next(m for m in r.messages if m.startswith("Left out: "))
    assert "audio track 2 of session" in note and note in r.warnings
    assert any(m.startswith("Originals kept") and "not everything in them" in m for m in r.messages), r.messages
    assert not r.deleted and all(c.exists() for c in replays)


def test_a_track_nobody_asked_for_is_no_reason_to_keep_them(work, replays):
    r, logs = merge(work, replays, "out_uneven_first", audio_tracks=[0],
                    options={"delete_originals": True, "permanent_delete": True})
    assert r.status == "done" and not r.warnings, (r.warnings, logs)
    assert len(r.deleted) == 4


def test_ripping_says_when_the_track_isnt_in_every_replay(work, replays):
    r, logs = merge(work, replays, "out_uneven_rip", make_video=False, rip_audio_tracks=[0])
    assert r.status == "done" and not r.warnings, (r.warnings, logs)
    r, logs = merge(work, replays, "out_uneven_rip2", make_video=False, rip_audio_tracks=[0, 1])
    assert r.status == "done" and len(r.outputs) == 1, logs
    assert len(r.warnings) == 1 and "audio track 2" in r.warnings[0], r.warnings


def test_a_replay_that_cant_be_read_is_reported_and_the_originals_stay(work):
    clips = fx.shared_replays(fresh(work, "unreadable_replay"))[:4]
    clips[2].write_bytes(b"not a video" * 1000)
    r, logs = merge(work, clips, "out_unreadable", options={"delete_originals": True, "permanent_delete": True})
    assert r.status == "done", logs
    assert r.warnings and r.warnings[0] == f"Left out: {clips[2].name} couldn't be read as a video", r.warnings
    assert not r.deleted and all(c.exists() for c in clips)


def test_the_queue_note_reads_well():
    r = JobResult(warnings=["Left out: a.mp4 couldn't be read as a video"])
    assert gap_note(r) == "Left out: a.mp4 couldn't be read as a video"
    assert gap_note(r, short=True) == "something was left out"
    gap = "Gap already in the source: 2.50s with no frames at 0:08.000 (a.mp4 at 0:08.000)"
    assert gap_note(JobResult(warnings=[gap, "x"]), short=True) == "source gap 2.50s at 0:08.000 (+1 more)"
    assert gap_note(JobResult(warnings=["no colon here"]), short=True) == "no colon here"


def test_a_session_of_one_replay_says_why_it_was_skipped(work):
    clip = fx.shared_replays(fresh(work, "one_replay"))[0]
    out = fresh(work, "out_one_replay")
    (Path(out) / clip.name).write_bytes(b"x")
    c, logs = ctx()
    r = run_job(MergeJob([str(clip)], options=opts(out, conflict_policy="skip")), c)
    assert r.status == "skipped" and any("already exists; skipped" in m for m in r.messages), (r.messages, logs)


@pytest.mark.parametrize("codec, ext, mix", [("h264", "same", False), ("h265", ".mkv", True)])
def test_a_target_size_is_kept_when_replays_match_exactly(work, codec, ext, mix):
    """It was only used by the other merge method: replays matched frame by frame were encoded at
    CRF 18 whatever size was asked for."""
    clips = fx.shared_replays(work / "target_replays")[:4]
    enc = EncodeSettings(mode="target_size", codec=codec, target_size_mb=2.0, preset="ultrafast", audio="96")
    r, logs = merge(work, clips, f"out_target_{codec}", compress=True, encode=enc.to_dict(),
                    mix_tracks=[0, 1] if mix else None, options={"container": ext})
    assert r.status == "done", (r.messages, logs)
    assert any("Exact overlap found" in line for line in logs)
    assert 1.2 < r.out_bytes / 1024 ** 2 < 2.1, logs
    info = ff.probe(r.outputs[0], use_cache=False)
    plain, _ = merge(work, clips, f"out_target_plain_{codec}")
    whole = ff.probe(plain.outputs[0], use_cache=False)
    assert abs(info.duration - whole.duration) < 0.2
    assert len(info.audio) == (3 if mix else 2)
    assert any(line.startswith("Target 2 MB over") for line in logs)
