"""The lists and controls testers asked about: sorting by a column (Clips, Replay merge, Queue with its
warning), the hand cursor on things you can press, column dividers, and the Auto 3 target slider."""

from pathlib import Path

import pytest

# First: this sets up the offscreen app and the tests' own data folder.
from tests.gui_helpers import WORK, app, gameplay_clip, pump, replays, window  # noqa: F401
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QComboBox, QHeaderView, QPushButton

from trimmer.core.encode import EncodeSettings
from trimmer.core.ffmpeg import AudioTrack, MediaInfo
from trimmer.core.jobs import ClipJob, JobOptions
from trimmer.gui import queue_tab
from trimmer.gui.clips_tab import ClipEntry
from trimmer.gui.theme import stylesheet
from trimmer.gui.widgets import EncodeForm, auto3_words, sort_text
from trimmer.gui import theme


def fake_clip(name, seconds, size, tracks=1):
    info = MediaInfo(path=Path(name), duration=seconds, size=size, has_video=True, video_codec="h264",
                     width=1920, height=1080, fps=60, audio=[AudioTrack(i) for i in range(tracks)])
    return ClipEntry(Path(WORK / name), info)


def names(tab):
    return [tab.table.item(r, 0).text() for r in range(tab.table.rowCount())]


def test_sort_text_counts_numbers():
    assert sorted(["Clip 10", "clip 2", "Clip 1"], key=sort_text) == ["Clip 1", "clip 2", "Clip 10"]


def test_clips_sort_by_column():
    w = window(WORK / "out_sort")
    tab = w.clips
    for e in (fake_clip("Clip 10.mp4", 30, 5_000), fake_clip("Clip 2.mp4", 10, 9_000, tracks=2),
              fake_clip("Clip 1.mp4", 20, 1_000)):
        tab.entries.append(e)
        tab._add_row(e)
    tab.table.selectRow(1)                                    # Clip 2
    hdr = tab.table.horizontalHeader()
    hdr.sectionClicked.emit(0)
    assert [e.path.name for e in tab.entries] == ["Clip 1.mp4", "Clip 2.mp4", "Clip 10.mp4"]
    assert names(tab) == ["Clip 1.mp4", "Clip 2.mp4", "Clip 10.mp4"]       # rows follow the clips
    assert tab.selected_entries()[0].path.name == "Clip 2.mp4"              # selection follows too
    assert hdr.isSortIndicatorShown() and hdr.sortIndicatorOrder() == Qt.AscendingOrder
    hdr.sectionClicked.emit(0)                                              # again: reversed
    assert names(tab) == ["Clip 10.mp4", "Clip 2.mp4", "Clip 1.mp4"]
    assert hdr.sortIndicatorOrder() == Qt.DescendingOrder
    hdr.sectionClicked.emit(1)                                              # Length
    assert [e.info.duration for e in tab.entries] == [10, 20, 30]
    hdr.sectionClicked.emit(2)                                              # Size
    assert [e.info.size for e in tab.entries] == [1_000, 5_000, 9_000]
    hdr.sectionClicked.emit(4)                                              # Audio tracks
    assert tab.entries[-1].path.name == "Clip 2.mp4"
    tab.remove_selected()                                                   # still the right clip
    assert [e.path.name for e in tab.entries] == ["Clip 1.mp4", "Clip 10.mp4"]
    e = fake_clip("Clip 0.mp4", 1, 1)
    tab.entries.append(e)
    tab._add_row(e)
    assert not hdr.isSortIndicatorShown()                                   # added at the end: unsorted
    tab.clear()
    w.close()


def test_merge_sort_by_column():
    w = window(WORK / "out_sort_merge")
    w.tabs.setCurrentWidget(w.merge)
    w._route([str(replays())])
    m = w.merge
    pump(30, lambda: m.tree.topLevelItemCount() == 2)
    assert m.tree.topLevelItemCount() == 2
    before = [s.start for s in m.sessions]
    count = lambda: [len(s.clips) for s in m.sessions]  # noqa: E731
    first_name = m.tree.topLevelItem(0).text(0)
    m.tree.topLevelItem(0).setCheckState(0, Qt.Unchecked)              # a tick that must follow its row
    hdr = m.tree.header()
    hdr.sectionClicked.emit(1)                                         # Clips: 1 then 4
    assert count() == [1, 4]
    hdr.sectionClicked.emit(1)
    assert count() == [4, 1]
    hdr.sectionClicked.emit(0)
    hdr.sectionClicked.emit(0)                                         # newest first
    assert [s.start for s in m.sessions] == sorted(before, reverse=True)
    rows = {m.tree.topLevelItem(i).text(0): (m.sessions[i], m.tree.topLevelItem(i)) for i in range(2)}
    assert rows[first_name][1].checkState(0) == Qt.Unchecked
    assert all(len(s.clips) == it.childCount() for s, it in rows.values())   # rows still match sessions
    m.clear()
    w.close()


def test_queue_sort_warns_and_only_moves_waiting_jobs(monkeypatch):
    clip = str(gameplay_clip())
    w = window(WORK / "out_sort_queue")
    q = w.queue
    w.settings.warn_queue_sort = True
    asked = []

    def box_exec(self):
        asked.append(self.text())
        self.checkBox().setChecked(True)                      # Don't ask again
        b = next(b for b in self.buttons() if b.text() == "Sort")
        b.click()
        return 0

    monkeypatch.setattr(queue_tab.QMessageBox, "exec", box_exec)
    q.add_jobs([ClipJob(clip, segments=[(0, 2)], output_name=n, options=JobOptions(output_dir=str(WORK)))
                for n in ("C", "A", "D", "B")], start=False)
    q.items[0].status = "done"                                # finished jobs keep their place
    titles = lambda: [i.job.title for i in q.items]  # noqa: E731
    hdr = q.table.horizontalHeader()
    hdr.sectionClicked.emit(queue_tab.C_NAME)
    assert asked and "order the jobs run in" in asked[0]
    assert titles() == ["C", "A", "B", "D"]
    assert [q.table.item(r, queue_tab.C_NAME).text() for r in range(4)] == titles()
    assert not w.settings.warn_queue_sort                      # "Don't ask again" stuck
    hdr.sectionClicked.emit(queue_tab.C_NAME)
    assert titles() == ["C", "D", "B", "A"] and len(asked) == 1
    hdr.sectionClicked.emit(queue_tab.C_STATUS)               # not a sorting column
    assert titles() == ["C", "D", "B", "A"]
    q.table.selectRow(3)
    q.move(-1)                                                 # moved by hand: no longer sorted
    assert not hdr.isSortIndicatorShown()
    # Cancel leaves the order alone.
    w.settings.warn_queue_sort = True

    def cancel(self):
        next(b for b in self.buttons() if b.text() != "Sort").click()
        return 0

    monkeypatch.setattr(queue_tab.QMessageBox, "exec", cancel)
    before = titles()
    hdr.sectionClicked.emit(queue_tab.C_NAME)
    assert titles() == before and not hdr.isSortIndicatorShown()
    w.close()


def test_hand_cursor_on_pressable_things():
    theme.apply_theme(app, "dark")              # as Trimmer starts: the theme (and its cursor hook) first
    w = window(WORK / "out_cursor")
    pump(0.2)
    buttons = [b for b in w.findChildren(QPushButton) if b.isVisible()]
    assert buttons
    for b in buttons:
        assert b.cursor().shape() == (Qt.PointingHandCursor if b.isEnabled() else Qt.ArrowCursor), b.text()
    b = buttons[0]
    b.setEnabled(False)
    assert b.cursor().shape() == Qt.ArrowCursor                # disabled: the plain arrow
    b.setEnabled(True)
    assert b.cursor().shape() == Qt.PointingHandCursor
    for c in w.findChildren(QCheckBox) + w.findChildren(QComboBox):
        if c.isVisible() and c.isEnabled():
            assert c.cursor().shape() == Qt.PointingHandCursor
    assert w.tabs.tabBar().cursor().shape() == Qt.PointingHandCursor
    w.close()


def test_column_dividers_in_both_themes():
    for t in (theme.DARK, theme.LIGHT):
        css = stylesheet(t)
        assert f"border-right: 1px solid {t['border']}" in css.split("QHeaderView::section {")[1].split("}")[0]
        assert "QTableView::item { padding: 0 8px; border: none; border-right: 1px solid" in css


def test_auto3_slider_goes_below_90():
    f = EncodeForm()
    f.set_settings(EncodeSettings(codec="h265", quality="auto3", auto3_target=85))
    assert f.auto3_target.minimum() == 80 and f.auto3_target.maximum() == 99
    assert f.settings().auto3_target == 85.0
    assert f.auto3_text.text() == "85: smaller, visible loss"
    f.auto3_target.setValue(93)
    assert f.auto3_text.text() == "93: balanced (default)" and f.settings().auto3_target == 93.0
    assert f.auto3_marks.marks == [95.0, 93.0, 90.0]
    f.set_settings(EncodeSettings(codec="h265", quality="auto3", auto3_target=93.4))    # hand-edited file
    assert f.auto3_target.value() == 93
    assert auto3_words(80) == "smallest, clearly visible loss" and auto3_words(97).startswith("even closer")
    f.resize(600, 400)
    f.show()
    pump(0.05)
    xs = [f.auto3_marks.mark_x(v) for v in (90, 93, 95)]
    assert xs == sorted(xs) and xs[0] > 0                          # marks in order along the slider
    f.close()


def test_gpu_encoder_is_kept_when_this_pc_has_not_found_it():
    """With the encoder check not finished (or not finding it), the form switched a saved NVENC
    choice to Software (CPU) without a word, and OK saved that."""
    f = EncodeForm(["software"])
    f.set_settings(EncodeSettings(codec="h265", encoder="nvenc", quality=28))
    assert f.settings().encoder == "nvenc"
    assert f.encoder.currentText().endswith("(not found on this PC)")
    f.set_encoders(["software", "nvenc"])            # found after all
    assert f.settings().encoder == "nvenc" and "not found" not in f.encoder.currentText()
    assert f.encoder.count() == 2
    f.set_settings(EncodeSettings(codec="h265", encoder="software"))
    assert f.settings().encoder == "software" and f.encoder.count() == 2
    f.close()


def test_list_corners_stay_rounded():
    """The header and the corner between scroll bars mustn't paint square corners past the lists'
    rounded edges (a tester spotted the header's corner poking out)."""
    from PySide6.QtCore import QPoint
    for mode in ("dark", "light"):
        theme.apply_theme(app, mode)
        w = window(WORK / f"out_corners_{mode}")
        w.resize(1280, 800)
        for i in range(30):                                   # enough rows for both scroll bars
            e = fake_clip(f"Clip {i}.mp4", 30, 5_000_000)
            w.clips.entries.append(e)
            w.clips._add_row(e)
        for tab, view in ((w.clips, w.clips.table), (w.queue, w.queue.table), (w.merge, w.merge.tree)):
            w.tabs.setCurrentWidget(tab)
            pump(0.2)
            img = w.grab().toImage()
            o = view.mapTo(w, QPoint(0, 0))
            outside = img.pixelColor(o.x() - 2, o.y() + view.height() // 2).name()
            for x, y in ((1, 1), (view.width() - 2, 1), (1, view.height() - 2), (view.width() - 2, view.height() - 2)):
                assert img.pixelColor(o.x() + x, o.y() + y).name() == outside, (mode, type(tab).__name__, x, y)
        w.clips.clear()
        w.close()
    theme.apply_theme(app, "dark")


def test_auto3_numbers_hide_when_cramped():
    """The small Edit window has a short slider: tick lines only, no overlapping numbers.
    (How short depends on the system's font, so the slider's own width is set here.)"""
    from trimmer.gui.widgets import CustomEncodeDialog
    d = CustomEncodeDialog(EncodeSettings(codec="h265", quality="auto3", auto3_target=90), ["software"])
    marks = d.form.auto3_marks
    marks.slider.setFixedWidth(200)
    d.show()
    pump(0.1)
    assert not marks.fits() and marks.height() == marks.TICKS_ONLY
    marks.slider.setFixedWidth(500)
    pump(0.1)
    assert marks.fits() and marks.height() == marks.HEIGHT
    d.close()


def _mouse(vp, typ, x, buttons):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    btn = Qt.LeftButton if typ != QEvent.MouseMove else Qt.NoButton
    QApplication.sendEvent(vp, QMouseEvent(typ, QPointF(x, 10), vp.mapToGlobal(QPointF(x, 10)), btn, buttons,
                                           Qt.NoModifier))


def test_column_dividers_are_easy_to_drag():
    """A divider can be dragged from a few pixels either side (Qt's own grab area is ~2 px, so a near
    miss sorted the list), every Queue column can be resized, and the last column fills the rest."""
    from trimmer.gui.widgets import HeaderSort
    w = window(WORK / "out_dividers")
    w.resize(1500, 900)
    w.show()
    for tab, view in ((w.clips, w.clips.table), (w.merge, w.merge.tree), (w.queue, w.queue.table)):
        w.tabs.setCurrentWidget(tab)
        pump(0.05)
        h = view.horizontalHeader() if hasattr(view, "horizontalHeader") else view.header()
        vp = h.viewport()
        sorted_by = []
        h.sectionClicked.connect(sorted_by.append)
        for col in range(h.count() - 1):
            edge = h.sectionViewportPosition(col) + h.sectionSize(col)
            for off in (-HeaderSort.GRAB + 1, 0, HeaderSort.GRAB - 1):
                x = edge + off
                before = h.sectionSize(col)
                _mouse(vp, QEvent.MouseMove, x, Qt.NoButton)
                assert vp.cursor().shape() == Qt.SplitHCursor, (tab, col, off)
                _mouse(vp, QEvent.MouseButtonPress, x, Qt.LeftButton)
                _mouse(vp, QEvent.MouseMove, x + 40, Qt.LeftButton)
                _mouse(vp, QEvent.MouseButtonRelease, x + 40, Qt.NoButton)
                assert h.sectionSize(col) == before + 40, (tab, col, off)
                h.resizeSection(col, before)
        assert sorted_by == []                                   # resizing never sorts
        assert h.stretchLastSection()
        h.sectionClicked.disconnect()
    assert all(w.queue.table.horizontalHeader().sectionResizeMode(c) == QHeaderView.Interactive
               for c in range(len(queue_tab.COLS)))              # Settings no longer stuck stretching
    w.close()


def test_failed_damaged_job_offers_rescue(monkeypatch):
    from trimmer.core.jobs import JobResult
    w = window(WORK / "out_rescue_menu")
    q = w.queue
    q.add_jobs([ClipJob(str(WORK / f"{n}.mp4"), segments=[(0, 5)], output_name=n,
                        options=JobOptions(output_dir=str(WORK))) for n in ("Short", "Other")], start=False)
    short, other = q.items
    for it, msg in ((short, "Output failed verification: output is 600.0s long but 1200.0s was expected. "
                             "The source is probably damaged after 10:00"), (other, "Saving failed: disk full")):
        it.status, it.result = "failed", JobResult(status="failed", messages=[msg])
        q._row(it)
    assert queue_tab.can_rescue(short) and not queue_tab.can_rescue(other)
    assert "Rescue what can be read" in q.table.item(0, queue_tab.C_DETAIL).toolTip()
    seen = []

    class Menu(queue_tab.QMenu):
        def exec(self, *a):
            seen.extend(x.text() for x in self.actions())
    monkeypatch.setattr(queue_tab, "QMenu", Menu)
    q.table.selectRow(1)
    q._menu(q.table.rect().center())
    assert "Retry" in seen and "Rescue what can be read" not in seen
    seen.clear()
    q.table.selectRow(0)
    q._menu(q.table.rect().center())
    assert "Rescue what can be read" in seen
    q.auto_start.setChecked(False)
    q.rescue([short, other])
    assert short.status == "queued" and short.job.options.rescue
    assert other.status == "failed" and not other.job.options.rescue
    w.close()


def test_queue_jobs_drag_to_reorder():
    from PySide6.QtCore import QItemSelectionModel, QMimeData, QPointF
    from PySide6.QtGui import QDropEvent
    w = window(WORK / "out_queue_drag")
    q = w.queue
    clip = str(gameplay_clip())
    q.add_jobs([ClipJob(clip, segments=[(0, 2)], output_name=n, options=JobOptions(output_dir=str(WORK)))
                for n in ("A", "B", "C", "D")], start=False)
    titles = lambda: [i.job.title for i in q.items]  # noqa: E731
    assert q.table.dragEnabled()
    assert not any(b.text() in ("Move up", "Move down") for b in q.findChildren(QPushButton))

    # Dropped on the lower half of a row: after it. Several jobs keep their order.
    q.table.selectRow(0)
    r = q.table.visualRect(q.table.model().index(2, 0))
    drop = QDropEvent(QPointF(10, r.bottom() - 2), Qt.MoveAction, QMimeData(), Qt.LeftButton, Qt.NoModifier)
    q.table.dropEvent(drop)
    assert titles() == ["B", "C", "A", "D"]
    assert drop.isAccepted() and drop.dropAction() == Qt.IgnoreAction   # Qt doesn't remove the rows itself
    assert [q.table.item(r, queue_tab.C_NAME).text() for r in range(4)] == titles()
    assert [i.job.title for i in q._selected()] == ["A"]               # still selected
    q.table.clearSelection()
    for row in (0, 3):
        q.table.selectionModel().select(q.table.model().index(row, 0),
                                        QItemSelectionModel.Select | QItemSelectionModel.Rows)
    q.move_to(2)                                                       # in front of A
    assert titles() == ["C", "B", "D", "A"]
    q.table.selectRow(0)
    q.move_to(q.table.drop_row(10_000))                                # below the last row: the end
    assert titles() == ["B", "D", "A", "C"]
    q.items.clear()
    q._rebuild()
    w.close()


def test_delete_tries_keep_qt_running(monkeypatch):
    """On Windows a closed viewer or preview lets go of its file from Qt's event loop, but the
    delete tries slept with Qt frozen, so every try found the file "being used by another
    process" and Delete original failed. Here the file is held until a queued Qt event lets go."""
    from trimmer.core import util
    from trimmer.gui import main_window as mw

    f = WORK / "held by a preview.mp4"
    held = {"on": True}
    real_unlink = Path.unlink

    def unlink(self, *a, **k):
        if self == f and held["on"]:
            raise PermissionError(32, "The process cannot access the file because it is being used by another process")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", unlink)
    f.write_bytes(b"x")
    QTimer.singleShot(0, lambda: held.update(on=False))
    with pytest.raises(PermissionError):           # a plain sleep never lets the release happen
        util.recycle_or_delete(f, permanent=True, attempts=3, delay=0.05)
    held["on"] = True
    assert util.recycle_or_delete(f, permanent=True, attempts=3, delay=0.05,
                                  wait=mw._wait_with_qt_running) == "deleted"
    assert not f.exists()

