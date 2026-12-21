"""Saved files survive a crash mid-save, two saves at once and damage: the queue, settings and open clips."""

import json
import threading

import pytest

from trimmer import __version__
from trimmer.core import journal, savings, session, settings
from trimmer.core.settings import AppSettings


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIMMER_DATA_DIR", str(tmp_path))
    return tmp_path


def test_a_damaged_queue_file_falls_back_to_the_previous_copy(data):
    journal.save_queue([{"source": "a.mp4"}])
    journal.save_queue([{"source": "a.mp4"}, {"source": "b.mp4"}])
    assert len(journal.load_queue()) == 2
    # A crash or power cut while the file was being written left it empty or cut off.
    for damage in ("", '[{"source": "a.m'):
        (data / "queue.json").write_text(damage, encoding="utf-8")
        assert journal.load_queue() == [{"source": "a.mp4"}]


def test_clearing_the_queue_also_forgets_the_previous_copy(data):
    journal.save_queue([{"source": "a.mp4"}])
    journal.save_queue([{"source": "b.mp4"}])
    journal.clear_queue()
    assert journal.load_queue() == []
    assert not list(data.glob("queue.json*"))


def test_saves_from_two_threads_leave_a_whole_file(data):
    def save(n):
        for i in range(40):
            journal.save_queue([{"source": f"{n}-{i}.mp4"}] * 50)
    threads = [threading.Thread(target=save, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    saved = json.loads((data / "queue.json").read_text(encoding="utf-8"))
    assert len(saved) == 50
    assert not list(data.glob("*.tmp"))


def test_a_byte_that_isnt_text_doesnt_stop_trimmer_starting(data, monkeypatch):
    """A disk error or a wrong encoding left bytes that aren't UTF-8. That raised an error nobody caught
    in settings, the queue and the open clips, so Trimmer closed as soon as it opened."""
    bad = b'{"name_suffix": "\xff\xfe", "on_close'
    for name in ("queue.json", "session.json", "autosave.json", "settings.json", "stats.json"):
        (data / name).write_bytes(bad)
    assert journal.load_queue() == []
    assert session.load_session() is None and session.load_session(session.autosave_path()) is None
    assert AppSettings.load().name_suffix == ""
    assert savings.load().jobs == 0

    journal.save_queue([{"source": "a.mp4"}])       # with a previous copy, that one is used
    journal.save_queue([{"source": "b.mp4"}])
    AppSettings(name_suffix="_a").save()
    AppSettings(name_suffix="_b").save()
    for name in ("queue.json", "settings.json"):
        (data / name).write_bytes(bad)
    assert journal.load_queue() == [{"source": "a.mp4"}]
    assert AppSettings.load().name_suffix == "_a"

    old = data / "old.json"                         # the old merge tool's settings, read on the first start
    monkeypatch.setattr(settings, "OLD_MERGE_SETTINGS", old)
    for damage in (bad, b"[1, 2]"):
        old.write_bytes(damage)
        s = AppSettings()
        monkeypatch.delenv("TRIMMER_DATA_DIR")
        s._import_old_merge_settings()
        monkeypatch.setenv("TRIMMER_DATA_DIR", str(data))
        assert s == AppSettings()


def test_choices_the_settings_file_got_wrong_become_the_default(data):
    good = {"theme": "light", "container": ".mkv", "rip_format": "flac", "merge_mode": "trim",
            "merge_method": "exact", "on_close": "save", "conflict_policy": "skip", "update_checks": "off"}
    assert set(good) == set(settings.CHOICES)
    (data / "settings.json").write_text(json.dumps(good), encoding="utf-8")
    s = AppSettings.load()
    assert {k: getattr(s, k) for k in good} == good
    (data / "settings.json").write_text(json.dumps(dict.fromkeys(good, "pancake")), encoding="utf-8")
    s = AppSettings.load()
    assert {k: getattr(s, k) for k in good} == {k: getattr(AppSettings(), k) for k in good}


def test_the_run_log_says_what_ran_and_why_it_failed(data):
    """Enough to find out what went wrong from the file alone: versions, each job's settings (put in
    by the queue), the whole reason with ffmpeg's own output, and every way a job can end."""
    log = journal.RunLog()
    log.record("Good.mp4", "done", "[Trim 1 part]   done", 100, 40)
    log.record("Bad.mp4", "failed", "[No re-encode]   Saving failed: the disk is full.\n\nffmpeg's output:\n" + "x" * 300)
    log.record("Stopped.mp4", "cancelled", "cancelled by user")
    log.write("Status: COMPLETED")
    text = log.path.read_text(encoding="utf-8")
    assert f"Trimmer {__version__}, ffmpeg version" in text.splitlines()[1]
    assert "ffmpeg's output:" in text and "x" * 300 in text
    for line in ("Jobs attempted:  3", "Done:            1", "Failed:          1", "Cancelled:       1"):
        assert line in text, text
