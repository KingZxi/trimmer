"""Settings > Features, the Vibrance row in the compression settings, and its preview."""

from PySide6.QtCore import Qt

from tests.gui_helpers import WORK, gameplay_clip, pump, window
from trimmer.core.encode import EncodeSettings
from trimmer.core.settings import AppSettings


def test_features_page_and_vibrance_slider():
    from trimmer.gui.settings_dialog import SettingsDialog
    w = window(WORK / "out_vib")
    d = SettingsDialog(w.settings, w.encoders, w)
    titles = [d.tabs.tabText(i) for i in range(d.tabs.count())]
    assert "Features" in titles
    page = d.tabs.widget(titles.index("Features")).widget()
    assert page.isAncestorOf(d.show_merge) and page.isAncestorOf(d.vibrance_on)
    assert d.show_merge.isChecked()                       # window() turns it on for the tests
    assert not AppSettings().show_replay_merge            # a new install starts without it
    merge_page = titles.index("Replay merge")             # its Settings page follows the box
    assert d.tabs.isTabVisible(merge_page)
    d.show_merge.setChecked(False)
    assert not d.tabs.isTabVisible(merge_page)
    d.show_merge.setChecked(True)
    assert d.tabs.isTabVisible(merge_page)
    more, note = d.feature_notes[d.vibrance_on]                  # details stay closed until asked for
    assert note.isHidden()
    more.click()
    assert not note.isHidden() and "Vibrance GUI" in note.text()
    more.click()
    assert note.isHidden()
    # Off by default: no slider anywhere.
    assert not d.vibrance_on.isChecked() and not d.enc.form.isRowVisible(d.enc.vibrance_row)
    d.vibrance_on.setChecked(True)                        # shows straight away, before Save
    assert d.enc.form.isRowVisible(d.enc.vibrance_row)
    assert d.enc.vibrance_text.text() == "Off"
    d.enc.revert.setChecked(True)
    d.enc.vibrance.setValue(35)
    assert d.enc.vibrance_text.text() == "+35%" and not d.enc.revert.isEnabled()
    d._save()
    s = AppSettings.load()
    assert s.vibrance and s.encode["vibrance"] == 35
    d = SettingsDialog(w.settings, w.encoders, w)
    assert d.vibrance_on.isChecked() and d.enc.vibrance.value() == 35
    d.vibrance_on.setChecked(False)                       # hidden again, the amount is kept
    assert not d.enc.form.isRowVisible(d.enc.vibrance_row) and d.enc.settings().vibrance == 35
    d.presets["Vivid"] = EncodeSettings(vibrance=50).to_dict()
    d._refresh_presets("Vivid")
    item = d.plist.findItems("Vivid", Qt.MatchExactly)[0]
    assert "vibrance off (Settings > Features)" in item.toolTip()
    d.vibrance_on.setChecked(True)
    assert "vibrance +50%" in item.toolTip()
    d.reject()
    w.close()


def test_jobs_follow_the_feature_switch():
    from trimmer.gui.clips_tab import CustomEncodeDialog
    w = window(WORK / "out_vib_jobs")
    w._route([str(gameplay_clip())])
    pump(15, lambda: w.clips.entries)
    c = w.clips
    c.table.selectRow(0)
    pump(0.5)
    c.compress.setChecked(True)
    c.preset.setCurrentIndex(0)                           # Custom (Settings)
    w.settings.encode = EncodeSettings(vibrance=35).to_dict()
    w.settings.vibrance = False
    assert c.build_jobs(c.entries)[0].encode["vibrance"] == 0
    assert not CustomEncodeDialog(EncodeSettings(vibrance=35), w.encoders, c, w).form.vibrance_row.isVisibleTo(c)
    w.settings.vibrance = True
    assert c.build_jobs(c.entries)[0].encode["vibrance"] == 35
    dlg = CustomEncodeDialog(EncodeSettings(vibrance=35), w.encoders, c, w)
    assert dlg.form.form.isRowVisible(dlg.form.vibrance_row) and dlg.form.settings().vibrance == 35
    w.settings.vibrance = False
    w.close()


def test_vibrance_preview():
    from trimmer.gui.clips_tab import CustomEncodeDialog
    w = window(WORK / "out_vib_preview")
    clip = gameplay_clip()
    w._route([str(clip)])
    pump(15, lambda: w.clips.entries)
    w.clips.table.selectRow(0)
    pump(2, lambda: w.clips.current is not None)
    path, t = w.frame_source()
    assert path == w.clips.current.path and t >= 0
    w.settings.vibrance = True
    dlg = CustomEncodeDialog(EncodeSettings(vibrance=30), w.encoders, w.clips, w)
    p = dlg.form.preview_vibrance()
    assert p.value() == 30
    pump(15, lambda: p.before.pixmap() is not None and not p.before.pixmap().isNull()
         and p.after.pixmap() is not None and not p.after.pixmap().isNull())
    assert not p.before.pixmap().isNull() and not p.after.pixmap().isNull()
    assert clip.name in p.where.text()
    first = p.after.pixmap().toImage()
    p.slider.setValue(90)
    assert p.amount.text() == "+90%"
    pump(10, lambda: p.after.pixmap().toImage() != first and not p.busy)
    assert p.after.pixmap().toImage() != first
    p.b_other.click()                                     # another spot in the clip
    pump(10, lambda: p.b_other.isEnabled() and not p.busy)
    assert "frame at" in p.where.text()
    p.accept()
    assert dlg.form.vibrance.value() == 90 and not p.tmp.exists()
    w.settings.vibrance = False
    w.close()


def test_spin_box_text_lines_up_with_drop_downs():
    """Spin box text starts 10 px in, like a combo box's, whatever the platform does with padding."""
    from trimmer.gui.settings_dialog import SettingsDialog
    w = window(WORK / "out_spin")
    d = SettingsDialog(w.settings, w.encoders, w)
    d.show()
    pump(0.3)
    for spin in (d.gap, d.repeat, d.enc.crf, d.enc.gop):
        le = spin.lineEdit()
        if spin.isVisible():
            assert le.geometry().x() + le.textMargins().left() + 2 == 10
    d.reject()
    w.close()
