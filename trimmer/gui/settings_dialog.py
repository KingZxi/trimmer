"""Settings dialog and the OBS tips page."""

from datetime import date
from pathlib import Path

from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDateEdit, QDialogButtonBox, QDoubleSpinBox, QFrame,
                               QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QKeySequenceEdit, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QSpinBox, QAbstractItemView,
                               QMessageBox, QPushButton, QScrollArea, QSizePolicy, QTabWidget, QTextBrowser, QToolButton,
                               QVBoxLayout, QWidget)

from .. import APP_NAME, AUTHOR, AUTHOR_URL, COPYRIGHT, LICENSE_NAME, __version__
from ..core import ffmpeg as ff
from ..core import savings
from ..core import updates as U
from ..core.describe import preset_summary
from ..core.encode import EncodeSettings
from ..core.render import AUDIO_RIP_FORMATS
from ..core.settings import AppSettings, default_presets
from ..core.journal import clean_logs, log_files
from ..core.util import app_data_dir
from .system_hooks import DEFAULT_IGNORE, IS_WINDOWS, play_chime
from .theme import colour, set_kind
from .widgets import CUSTOM_PRESET, EncodeForm, hbox, label


def _value(w):
    """A settings control's current value (comparable between two dialogs)."""
    if isinstance(w, (QCheckBox, QGroupBox)):
        return w.isChecked()
    if isinstance(w, QComboBox):
        return w.currentIndex()
    if isinstance(w, (QSpinBox, QDoubleSpinBox)):
        return round(w.value(), 4)
    if isinstance(w, QLineEdit):
        return w.text().strip()
    if isinstance(w, QKeySequenceEdit):
        return w.keySequence().toString(QKeySequence.PortableText)
    return None


def _set_value(w, v):
    if isinstance(w, (QCheckBox, QGroupBox)):
        w.setChecked(v)
    elif isinstance(w, QComboBox):
        w.setCurrentIndex(v)
    elif isinstance(w, (QSpinBox, QDoubleSpinBox)):
        w.setValue(v)
    elif isinstance(w, QLineEdit):
        w.setText(v)
    elif isinstance(w, QKeySequenceEdit):
        w.setKeySequence(QKeySequence(v))


def _changed_signal(w):
    if isinstance(w, (QCheckBox, QGroupBox)):
        return w.toggled
    if isinstance(w, QComboBox):
        return w.currentIndexChanged
    if isinstance(w, (QSpinBox, QDoubleSpinBox)):
        return w.valueChanged
    if isinstance(w, QLineEdit):
        return w.textChanged
    return w.keySequenceChanged


def _shown(w, v) -> str:
    """How a default value reads to a person, for the reset button's tooltip."""
    if isinstance(w, (QCheckBox, QGroupBox)):
        return "on" if v else "off"
    if isinstance(w, QComboBox):
        return w.itemText(v)
    if isinstance(w, (QSpinBox, QDoubleSpinBox)):
        return f"{w.prefix()}{w.textFromValue(v)}{w.suffix()}"
    return f'"{v}"' if v else "empty"


CONTROLS = (QCheckBox, QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit, QKeySequenceEdit)


def _form_page():
    """An empty settings page with a form laid out like the others."""
    w = QWidget()
    f = QFormLayout(w)
    f.setContentsMargins(4, 14, 4, 4)
    f.setVerticalSpacing(8)
    f.setHorizontalSpacing(18)
    return w, f


def _section(f, title, note=None, first=False):
    """A heading across the whole page that starts a group of rows, with an optional note under it."""
    h = label(title, "h2")
    h.setContentsMargins(0, 0 if first else 14, 0, 0)
    f.addRow(h)
    if note:
        n = label(note, "muted", wrap=True)
        n.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        f.addRow(n)


def _sub(widget):
    """A box that only matters when the one above it is ticked, set in a little under it."""
    w = hbox(widget)
    w.layout().setContentsMargins(26, 0, 0, 0)
    return w


def _box_with_note(f, box, text):
    """A box across the whole page with what it means always shown right under its text."""
    cell = QWidget()
    col = QVBoxLayout(cell)
    col.setContentsMargins(0, 0, 0, 0)
    col.setSpacing(2)
    top = hbox(box)
    col.addWidget(top)
    cell.reset_row = top                     # the ↺ button goes at the end of the first line
    note = label(text, "muted", wrap=True)
    note.setContentsMargins(26, 0, 0, 0)     # lined up under the box's text
    note.setAlignment(Qt.AlignLeft | Qt.AlignTop)
    col.addWidget(note)
    f.addRow(cell)
    return note


class SettingsDialog(QDialog):
    def __init__(self, settings, encoders, parent=None, _defaults=False):
        super().__init__(parent)
        self.s = settings
        self.encoders = encoders
        self.setWindowTitle("Settings")
        self.resize(620, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 16)
        lay.setSpacing(12)
        tabs = QTabWidget()
        self.tabs = tabs
        tabs.setDocumentMode(True)
        tabs.tabBar().setDrawBase(False)     # no stray line above the tabs, as in the main window
        tabs.setStyleSheet("QTabWidget::tab-bar { left: 0px; }")   # tab names line up with the pages below
        lay.addWidget(tabs)
        pages = [(self._app(), "General"), (self._files(), "Files"), (self._compression(), "Compression"),
                 (self._merge(), "Replay merge"), (self._queue(), "Queue"), (self._features(), "Features"),
                 (self._updates(), "Updates"), (self._about(), "About")]
        if not _defaults:
            self._add_resets([page for page, _ in pages])
        for page, title in pages:
            # Each page scrolls, so the dialog (and its Save button) fits on small screens.
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.NoFrame)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            area.setWidget(page)
            area.setMinimumWidth(page.sizeHint().width() + area.verticalScrollBar().sizeHint().width())
            tabs.addTab(area, title)
        # The Replay merge page only shows while that feature is on (it follows the box at once).
        merge_page = [t for _, t in pages].index("Replay merge")
        tabs.setTabVisible(merge_page, self.show_merge.isChecked())
        self.show_merge.toggled.connect(lambda on: tabs.setTabVisible(merge_page, on))
        tallest = max(page.sizeHint().height() for page, _ in pages)
        room = self.screen().availableGeometry().height() - 60 if self.screen() else 900
        self.resize(max(620, self.width()), max(420, min(tallest + 130, room)))
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setProperty("kind", "primary")
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    # --------------------------------------------------------------- queue
    def _queue(self):
        s = self.s
        w, f = _form_page()
        _section(f, "Warn me when", first=True)
        self.warn_dup = QCheckBox("A job is already in the queue, or already done")
        self.warn_dup.setChecked(s.warn_duplicate_jobs)
        f.addRow(self.warn_dup)
        self.warn_done = QCheckBox("A file looks already trimmed, compressed or merged by Trimmer")
        self.warn_done.setChecked(s.warn_already_processed)
        f.addRow(self.warn_done)
        self.warn_sort = QCheckBox("Sorting the queue would change the order jobs run in")
        self.warn_sort.setChecked(s.warn_queue_sort)
        f.addRow(self.warn_sort)

        _section(f, "Pausing for games", None if IS_WINDOWS else "These work on Windows only.")
        self.game_pause = QCheckBox("Pause the queue while a game is full screen (or borderless), "
                                    "and carry on after")
        self.game_pause.setChecked(s.game_pause)
        self.game_pause.setEnabled(IS_WINDOWS)
        f.addRow(self.game_pause)
        self.game_ignore = QLineEdit(s.game_pause_ignore or DEFAULT_IGNORE)
        self.game_ignore.setToolTip("Programs that never pause the queue when full screen, separated by commas "
                                    "(e.g. browsers and video players). Clear it to get the built-in list back.")
        self.game_ignore.setEnabled(IS_WINDOWS)
        f.addRow("Never pause for", self.game_ignore)
        self.hotkey_edit = QKeySequenceEdit(QKeySequence(s.pause_hotkey))
        self.hotkey_edit.setMaximumSequenceLength(1)
        self.hotkey_edit.setToolTip("Click, then press the keys. Works in every program, even full screen games.")
        self.hotkey_edit.setEnabled(IS_WINDOWS)
        b_none = QPushButton("None")
        b_none.setToolTip("No global key")
        b_none.clicked.connect(self.hotkey_edit.clear)
        f.addRow("Pause / resume key", hbox(self.hotkey_edit, b_none, stretch_end=False))
        self.sounds = QCheckBox("Play a sound when the queue pauses or resumes this way")
        self.sounds.setChecked(s.pause_sounds)
        b_hear = QPushButton("Hear them")
        b_hear.clicked.connect(lambda: (play_chime("paused"), QTimer.singleShot(450, lambda: play_chime("resumed"))))
        f.addRow(hbox(self.sounds, b_hear))
        return w

    # ------------------------------------------------------------- updates
    def _updates(self):
        s = self.s
        w, f = _form_page()
        self.has_updater = U.available()
        if not self.has_updater:
            _section(f, "Update checks", first=True)
            f.addRow(label("Installed with local features only. This copy of Trimmer has no code that "
                           "connects to the internet, so it never checks for updates.", wrap=True))
            f.addRow(label("To get update checks, run the installer again and choose \"Allow update "
                           "checks\". To update by hand, download the new installer from GitHub.",
                           "muted", wrap=True))
            link = label(f'<a href="{U.RELEASES_PAGE}">Open the Releases page</a>')
            link.setOpenExternalLinks(True)          # opens in your browser; Trimmer itself stays offline
            f.addRow(link)
            return w
        _section(f, "Update checks", first=True)
        asked_by_installer = s.update_checks == "ask" and U.install_kind() == "installed"
        self.update_on = QCheckBox("Check for updates when Trimmer opens")
        self.update_on.setChecked(s.update_checks == "on" or asked_by_installer)
        self._update_initial = self.update_on.isChecked()
        _box_with_note(f, self.update_on,
                       "Trimmer only asks GitHub for the latest release, like opening the Releases page in a "
                       "browser. Nothing about you, your clips or your settings is sent. With this off, "
                       "Trimmer never connects to the internet.")
        self.b_check_now = QPushButton("Check now")
        updater = getattr(self.parent(), "updater", None)
        self.b_check_now.setEnabled(updater is not None)
        self.last_check = label(f"Last checked {s.last_update_check}" if s.last_update_check else "Never checked",
                                "muted")
        if updater is not None:
            self.b_check_now.clicked.connect(lambda: updater.check(manual=True))
            updater.checked.connect(self.last_check.setText)
            updater.turned_off.connect(lambda: self.update_on.setChecked(False))   # Don't ask again
        row = hbox(self.b_check_now, self.last_check)
        row.layout().setSpacing(14)
        row.layout().setContentsMargins(0, 10, 0, 0)
        f.addRow(row)
        if s.skipped_version:
            f.addRow(label(f"You skipped version {s.skipped_version}. Check now still shows it.", "muted"))
        return w

    # --------------------------------------------------------------- about
    def _about(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 18, 4, 4)
        lay.setSpacing(16)
        icon = QLabel()
        icon.setPixmap(QPixmap(str(Path(__file__).resolve().parent / "assets" / "trimmer.png"))
                       .scaled(64, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        names = QVBoxLayout()
        names.setSpacing(2)
        names.addStretch(1)
        names.addWidget(label(f"{APP_NAME} {__version__}", "title"))
        names.addWidget(label("Trim, merge, compress and rip OBS clips.", "muted"))
        names.addStretch(1)
        head = QHBoxLayout()
        head.setSpacing(16)
        head.addWidget(icon)
        head.addLayout(names, 1)
        lay.addLayout(head)

        card = QFrame()
        card.setObjectName("card")
        f = QFormLayout(card)
        f.setContentsMargins(16, 14, 16, 14)
        f.setVerticalSpacing(12)
        f.setHorizontalSpacing(24)
        f.setLabelAlignment(Qt.AlignLeft | Qt.AlignTop)
        link = label(f'<b>{AUTHOR}</b> \u00b7 <a href="{AUTHOR_URL}">{AUTHOR_URL.split("//")[-1]}</a>')
        link.setOpenExternalLinks(True)          # opens in your browser; Trimmer itself stays offline
        f.addRow(label("Created by", "muted"), link)
        lic = label(f"{LICENSE_NAME}: free software with no warranty. You may share and change it, as long as "
                    "what you share stays under the same licence.", wrap=True)
        lic.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        f.addRow(label("Licence", "muted"), lic)
        f.addRow(label("Built with", "muted"), label("ffmpeg for the video work, Qt (PySide6) for the window"))
        lay.addWidget(card)
        lay.addWidget(label(COPYRIGHT, "muted"))
        lay.addStretch(1)
        return w

    # --------------------------------------------------------------- files
    def _files(self):
        s = self.s
        w, f = _form_page()
        _section(f, "Saving", first=True)
        self.out = QLineEdit(s.output_dir)
        self.out.setPlaceholderText("Same folder as each original")
        b = QPushButton("Browse…")
        b.clicked.connect(lambda: self._pick(self.out))
        f.addRow("Output folder", hbox(self.out, b, stretch_end=False))
        self.conflict = QComboBox()
        for text, key in (("Ask me", "ask"), ("Keep both (rename the new file)", "rename"),
                          ("Overwrite", "overwrite"), ("Skip", "skip")):
            self.conflict.addItem(text, key)
        self.conflict.setCurrentIndex(self.conflict.findData(s.conflict_policy))
        f.addRow("If a file already exists", self.conflict)
        self.container = QComboBox()
        for text, key in (("Same as the original (MP4/MKV/MOV, others become MP4)", "same"),
                           ("Always MP4", ".mp4"), ("Always MKV", ".mkv")):
            self.container.addItem(text, key)
        self.container.setCurrentIndex(max(0, self.container.findData(s.container)))
        f.addRow("File type", self.container)
        self.rip = QComboBox()
        for k, text in AUDIO_RIP_FORMATS.items():
            self.rip.addItem(text, k)
        self.rip.setCurrentIndex(max(0, self.rip.findData(s.rip_format)))
        f.addRow("Ripped audio format", self.rip)

        _section(f, "File names")
        self.suffix = QLineEdit(s.name_suffix)
        self.suffix.setPlaceholderText("e.g. _edit")
        f.addRow("Add to every name", self.suffix)
        self.tags = QCheckBox("Add what was done, e.g. (trimmed), (no audio)")
        self.tags.setChecked(s.add_operation_tags)
        f.addRow(self.tags)
        self.trim_range = QCheckBox("Include the kept times, e.g. (trimmed 1m05s-1m32s)")
        self.trim_range.setChecked(s.add_trim_range)
        self.trim_range.setEnabled(s.add_operation_tags)
        self.tags.toggled.connect(self.trim_range.setEnabled)
        f.addRow(_sub(self.trim_range))
        self.qlabel = QCheckBox("Add compression details, e.g. (LOSSY), (CQ28, H265 NVENC)")
        self.qlabel.setChecked(s.add_quality_label)
        f.addRow(self.qlabel)
        self.prefill = QCheckBox("When renaming, start with the original name so you can add to it")
        self.prefill.setChecked(s.prefill_names)
        f.addRow(self.prefill)

        _section(f, "Trimming")
        self.exact = QCheckBox("Frame-exact trims by default (instead of starting on the keyframe before)")
        self.exact.setChecked(s.exact_cuts)
        f.addRow(self.exact)
        self.smart = QCheckBox("Smart cut: re-encode only the second or two at each cut, copy the rest")
        self.smart.setToolTip("Frame-exact trims keep the original quality and save almost instantly.\n"
                              "Works for H.264 and H.265 clips. Every join is checked against the\n"
                              "original; if it doesn't match, the whole trim is re-encoded instead.")
        self.smart.setChecked(s.smart_cut)
        f.addRow(self.smart)

        _section(f, "Originals")
        self.delete = QCheckBox("Tick \u201cDelete originals\u201d by default")
        self.delete.setChecked(s.delete_originals)
        f.addRow(self.delete)
        self.permanent = QComboBox()
        self.permanent.addItem("Move to the Recycle Bin (recoverable)", False)
        self.permanent.addItem("Delete permanently", True)
        self.permanent.setCurrentIndex(1 if s.permanent_delete else 0)
        f.addRow("Deleting originals", self.permanent)

        _section(f, "Space saved")
        self.savings_info = label(savings.summary_text(), "muted", wrap=True)
        b_edit = QPushButton("Edit…")
        b_edit.setToolTip("Set the space saved figures yourself")
        b_edit.clicked.connect(lambda: self._edit_savings())
        b_reset = QPushButton("Reset")
        b_reset.clicked.connect(lambda: self._reset_savings())
        for b in (b_edit, b_reset):
            b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        row = hbox(self.savings_info, b_edit, b_reset, stretch_end=False)
        row.layout().setStretch(0, 1)
        f.addRow(row)
        self.count_kept = QCheckBox("Count it even when originals are kept (I delete them myself later)")
        self.count_kept.setChecked(s.count_kept_savings)
        f.addRow(self.count_kept)
        return w

    # ------------------------------------------------------------- general
    def _app(self):
        s = self.s
        w, f = _form_page()
        _section(f, "Window", first=True)
        self.theme = QComboBox()
        self.theme.addItem("System (match Windows)", "system")
        self.theme.addItem("Dark", "dark")
        self.theme.addItem("Light", "light")
        self.theme.setCurrentIndex(max(0, self.theme.findData(s.theme)))
        f.addRow("Theme", self.theme)
        self.on_close = QComboBox()
        for text, key in (("Ask me", "ask"), ("Save it and restore it next time", "save"),
                          ("Close without saving", "discard")):
            self.on_close.addItem(text, key)
        self.on_close.setCurrentIndex(max(0, self.on_close.findData(s.on_close)))
        self.on_close.setToolTip("What happens to the open clips and the queue when you close Trimmer")
        f.addRow("Open work on close", self.on_close)
        self.peek = QCheckBox("Show waveform and thumbnails on the timeline")
        self.peek.setChecked(s.show_peek)
        f.addRow(self.peek)

        _section(f, "ffmpeg")
        self.ffdir = QLineEdit(s.ffmpeg_dir)
        self.ffdir.setPlaceholderText("Use ffmpeg from PATH")
        b2 = QPushButton("Browse…")
        b2.clicked.connect(lambda: self._pick(self.ffdir))
        f.addRow("Folder", hbox(self.ffdir, b2, stretch_end=False))
        ver = label(ff.ffmpeg_version(), "muted", wrap=True)
        ver.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f.addRow("Found", ver)
        hw = [k for k in self.encoders if k != "software"]
        f.addRow("GPU encoders", label(", ".join(hw) if hw else "none detected (software encoding only)", "muted"))

        _section(f, "Settings and logs")
        where = label(str(app_data_dir()), "muted", wrap=True)
        where.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f.addRow("Stored in", where)
        self.auto_logs = QCheckBox("Delete logs and crash reports older than")
        self.auto_logs.setChecked(s.auto_delete_logs)
        self.auto_logs.setToolTip("Checked when Trimmer starts. Untick to keep every log.")
        self.keep_logs = QSpinBox()
        self.keep_logs.setRange(1, 3650)
        self.keep_logs.setSuffix(" days")
        self.keep_logs.setValue(min(3650, max(1, int(s.keep_logs_days))))
        self.keep_logs.setEnabled(s.auto_delete_logs)
        self.keep_logs.setMinimumWidth(110)
        self.auto_logs.toggled.connect(self.keep_logs.setEnabled)
        f.addRow(hbox(self.auto_logs, self.keep_logs))
        self.b_clear_logs = QPushButton("Delete all logs now")
        self.b_clear_logs.clicked.connect(self._clear_logs)
        f.addRow(hbox(self.b_clear_logs))
        return w

    def _features(self):
        """Parts of Trimmer not everyone needs: off hides them, and their settings are kept."""
        s = self.s
        w, f = _form_page()
        f.setVerticalSpacing(6)
        intro = label("Turn on only the parts of Trimmer you use. Turning one off hides it and keeps "
                      "its settings.", "muted", wrap=True)
        intro.setContentsMargins(0, 0, 0, 6)
        f.addRow(intro)

        self.feature_notes = {}

        def feature(box, text):
            """The box with a small "Details" toggle beside it; the description opens below it."""
            more = set_kind(QPushButton("Details \u25b8"), "ghost")
            more.setCheckable(True)
            more.setCursor(Qt.PointingHandCursor)
            more.setToolTip("What this does")
            more.setStyleSheet("QPushButton { padding: 1px 4px; min-height: 0; }")
            note = label(text, "muted", wrap=True)
            note.setContentsMargins(26, 0, 0, 2)     # lined up under the box's text
            note.setAlignment(Qt.AlignLeft | Qt.AlignTop)   # a wrapped label can get more height than it needs
            note.hide()

            def toggle(on):
                note.setVisible(on)
                more.setText("Details \u25be" if on else "Details \u25b8")
            more.toggled.connect(toggle)
            cell = QWidget()
            col = QVBoxLayout(cell)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(0)
            top = hbox(box, more)
            top.layout().setSpacing(2)
            col.addWidget(top)
            cell.reset_row = top
            col.addWidget(note)
            f.addRow(cell)                            # whole width: no empty label column
            self.feature_notes[box] = (more, note)

        self.show_merge = QCheckBox("Replay merge")
        self.show_merge.setChecked(s.show_replay_merge)
        feature(self.show_merge, "Joins OBS replay buffer clips from the same session into one video, without "
                                 "repeats. Turning it off also stops watching the replay folder.")
        self.vibrance_on = QCheckBox("Vibrance boost")
        self.vibrance_on.setChecked(s.vibrance)
        feature(self.vibrance_on, "Adds a Vibrance slider to the compression settings, to make colours more vivid "
                                  "(like NVIDIA Digital Vibrance or Vibrance GUI, which don't show in recordings). "
                                  "It's used only when a clip is compressed, and that clip is then fully re-encoded. "
                                  "Turned off, no vibrance is applied, even by presets that have it.")
        self.vibrance_on.toggled.connect(self.enc.set_vibrance_shown)
        self.vibrance_on.toggled.connect(        # preset tooltips say whether vibrance is used
            lambda _: [self._style_preset(self.plist.item(i)) for i in range(self.plist.count())])
        return w

    # ------------------------------------------------- restore defaults
    def _controls(self):
        return {k: v for k, v in vars(self).items() if isinstance(v, CONTROLS)
                or (isinstance(v, QGroupBox) and v.isCheckable())}

    def _add_resets(self, pages):
        """A small ↺ button at the end of every row whose setting isn't the default; it puts that
        row back to the default (nothing is saved until Save)."""
        ref = SettingsDialog(AppSettings(), self.encoders, _defaults=True)
        defaults = {k: _value(w) for k, w in ref._controls().items()}
        shown = {k: _shown(w, defaults[k]) for k, w in ref._controls().items()}
        self._default_enc = ref.enc.settings().to_dict()
        ref.deleteLater()
        controls = {w: k for k, w in self._controls().items() if k in defaults}
        self.resets = {}
        for form in [f for page in pages for f in page.findChildren(QFormLayout)]:
            for row in range(form.rowCount()):
                item = form.itemAt(row, QFormLayout.FieldRole)
                field = item.widget() if item is not None else None
                if field is None:
                    continue
                inside = [w for w in [field] + field.findChildren(QWidget) if w in controls]
                if not inside:
                    continue
                keys = [controls[w] for w in inside]
                b = QToolButton()
                b.setText("↺")
                b.setAutoRaise(True)
                b.setFixedSize(28, 28)
                b.setStyleSheet("QToolButton { padding: 0; font-size: 12pt; }")
                b.setCursor(Qt.PointingHandCursor)
                b.setToolTip("Restore the default: " + ", ".join(shown[k] for k in keys))
                policy = b.sizePolicy()
                policy.setRetainSizeWhenHidden(True)      # rows don't shift as it comes and goes
                b.setSizePolicy(policy)
                top = getattr(field, "reset_row", None)
                if top is not None:
                    # A row that opens up (Settings > Features): ↺ goes at the end of its first line,
                    # and the row stays in the form itself so wrapped text gets the right height.
                    top.layout().addWidget(b)
                else:
                    role = form.getWidgetPosition(field)[1]   # a whole-width row stays whole-width
                    form.removeWidget(field)
                    form.setWidget(row, role, hbox(field, b, stretch_end=False))
                    field.setSizePolicy(QSizePolicy.Expanding, field.sizePolicy().verticalPolicy())

                def refresh(_=None, b=b, keys=keys):
                    b.setVisible(any(_value(getattr(self, k)) != defaults[k] for k in keys))

                def restore(_=False, keys=keys, refresh=refresh):
                    for k in keys:
                        _set_value(getattr(self, k), defaults[k])
                    refresh()
                b.clicked.connect(restore)
                for k in keys:
                    _changed_signal(getattr(self, k)).connect(refresh)
                refresh()
                for k in keys:
                    self.resets[k] = b
        # The custom compression settings: one button for the whole form.
        self.b_enc_default.clicked.connect(lambda: (self.enc.set_settings(EncodeSettings(**self._default_enc)),
                                                    self._enc_refresh()))
        self.enc.changed.connect(self._enc_refresh)   # every control, the sliders included
        self._enc_refresh()

    def _enc_refresh(self, *_):
        if hasattr(self, "_default_enc"):
            self.b_enc_default.setVisible(self.enc.settings().to_dict() != self._default_enc)

    def show_tab(self, title: str):
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i) == title and self.tabs.isTabVisible(i):
                self.tabs.setCurrentIndex(i)

    def _clear_logs(self):
        n = len(log_files())
        if not n:
            QMessageBox.information(self, "Logs", "There are no logs to delete.")
            return
        if QMessageBox.question(self, "Delete logs",
                                f"Delete {n} run log(s) and crash report(s)? Settings, the queue and "
                                "the space saved total are kept.") == QMessageBox.Yes:
            gone = clean_logs(0)
            QMessageBox.information(self, "Logs", f"Deleted {gone} file(s).")

    def _pick(self, line):
        d = QFileDialog.getExistingDirectory(self, "Choose folder", line.text())
        if d:
            line.setText(d)

    # --------------------------------------------------------- compression
    def _compression(self):
        """Custom settings on the left, presets on the right: the buttons between them only move
        settings across (save as preset, load into custom); the rest is on the list's right-click."""
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(22)

        left = QVBoxLayout()
        self.b_enc_default = set_kind(QPushButton("↺ Restore default"), "ghost")
        self.b_enc_default.setToolTip("Put the custom compression settings back to the defaults (H.265, CRF 23)")
        keep = self.b_enc_default.sizePolicy()
        keep.setRetainSizeWhenHidden(True)          # so the two headings line up either way
        self.b_enc_default.setSizePolicy(keep)
        self.b_enc_default.hide()
        left.addWidget(hbox(label("Custom settings", "h2"), "stretch", self.b_enc_default, stretch_end=False))
        left.addWidget(label("Used when \u201cCustom (Settings)\u201d is picked.", "muted"))
        self.enc = EncodeForm(self.encoders, vibrance=self.s.vibrance,
                              frame_source=getattr(self.parent(), "frame_source", None))
        self.enc.set_settings(self.s.encode_settings())
        left.addWidget(self.enc)
        left.addStretch(1)
        lay.addLayout(left, 3)

        right = QVBoxLayout()
        b_reset = set_kind(QPushButton("Restore defaults"), "ghost")
        b_reset.setToolTip("Put back the built-in presets (your own are removed)")
        b_reset.clicked.connect(self._reset_presets)
        right.addWidget(hbox(label("Presets", "h2"), "stretch", b_reset, stretch_end=False))
        right.addWidget(label("Ticked ones are offered in the Compress lists, in this order. Drag to reorder, "
                              "double-click to load one into the custom settings, right-click for more.",
                              "muted", wrap=True))
        self.presets = dict(self.s.presets)
        self.hidden = set(self.s.hidden_presets)
        self.renamed = {}                   # {name when the dialog opened: name now}
        self.plist = QListWidget()
        self.plist.setDragDropMode(QAbstractItemView.InternalMove)
        self.plist.setDefaultDropAction(Qt.MoveAction)
        self.plist.setMinimumHeight(220)
        self.plist.itemChanged.connect(self._preset_ticked)
        self.plist.currentRowChanged.connect(self._preset_buttons)
        self.plist.itemDoubleClicked.connect(lambda _: self._load_preset())
        self.plist.model().rowsMoved.connect(self._preset_order_from_list)
        self.plist.setContextMenuPolicy(Qt.CustomContextMenu)
        self.plist.customContextMenuRequested.connect(
            lambda pos: self._preset_menu().exec(self.plist.viewport().mapToGlobal(pos)))
        for key, fn in (("F2", self._rename_preset), ("Ctrl+D", self._dup_preset), ("Delete", self._del_preset),
                        ("Return", self._load_preset), ("Alt+Up", lambda: self._move_preset(-1)),
                        ("Alt+Down", lambda: self._move_preset(1))):
            sc = QShortcut(QKeySequence(key), self.plist)
            sc.setContext(Qt.WidgetShortcut)
            sc.activated.connect(fn)
        right.addWidget(self.plist, 1)

        def btn(text, tip, fn):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            return b
        self.b_save = btn("Save custom as preset…", "Save the custom settings as a new preset", self._save_preset)
        self.b_load = btn("Load into custom", "Copy the selected preset's settings into the custom settings "
                          "(or double-click it)", self._load_preset)
        self.b_update = btn("Update from custom", "Replace the selected preset's settings with the custom "
                            "settings", self._update_preset)
        buttons = QGridLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.b_save, 0, 0, 1, 2)
        buttons.addWidget(self.b_load, 1, 0)
        buttons.addWidget(self.b_update, 1, 1)
        right.addLayout(buttons)
        lay.addLayout(right, 2)
        self._refresh_presets()
        return w

    def _preset_menu(self) -> QMenu:
        """The presets list's right-click menu (also what its keys do)."""
        m = QMenu(self)
        name = self._current_preset()
        row, n = self.plist.currentRow(), self.plist.count()

        def add(text, fn, enabled=True, key=None):
            act = m.addAction(text + (f"\t{key}" if key else ""), fn)
            act.setEnabled(enabled)
            return act
        add("Load into custom", self._load_preset, bool(name), "Enter")
        add("Update from custom…", self._update_preset, bool(name))
        m.addSeparator()
        add("Rename…", self._rename_preset, bool(name), "F2")
        add("Duplicate", self._dup_preset, bool(name), "Ctrl+D")
        show = add("Show in the Compress lists", lambda: self._toggle_shown(name), bool(name))
        show.setCheckable(True)
        show.setChecked(bool(name) and name not in self.hidden)
        m.addSeparator()
        add("Move up", lambda: self._move_preset(-1), row > 0, "Alt+Up")
        add("Move down", lambda: self._move_preset(1), 0 <= row < n - 1, "Alt+Down")
        m.addSeparator()
        add("Delete", self._del_preset, bool(name), "Del")
        m.addSeparator()
        add("Save custom as preset…", self._save_preset)
        return m

    def _toggle_shown(self, name):
        it = self.plist.currentItem()
        if it is not None and it.text() == name:
            it.setCheckState(Qt.Checked if name in self.hidden else Qt.Unchecked)

    # The list widget is the order and the ticks; self.presets the settings, kept in the same order.
    def _current_preset(self):
        it = self.plist.currentItem()
        return it.text() if it is not None else None

    def _preset_buttons(self, *_):
        for b in (self.b_update, self.b_load):
            b.setEnabled(self.plist.currentRow() >= 0)

    def _preset_ticked(self, it):
        (self.hidden.discard if it.checkState() == Qt.Checked else self.hidden.add)(it.text())
        self._style_preset(it)

    def _style_preset(self, it):
        """A hidden preset is dimmed, and its tooltip says so."""
        name = it.text()
        self.plist.blockSignals(True)
        it.setForeground(colour("faint" if name in self.hidden else "text"))
        on = self.vibrance_on.isChecked() if hasattr(self, "vibrance_on") else self.s.vibrance
        it.setToolTip(preset_summary(self.presets[name], on)
                      + ("\nHidden from the compression lists (tick it to show it)" if name in self.hidden else ""))
        self.plist.blockSignals(False)

    def _preset_order_from_list(self, *_):
        names = [self.plist.item(i).text() for i in range(self.plist.count())]
        self.presets = {n: self.presets[n] for n in names}
        self._preset_buttons()

    def _ask_name(self, title, text, start=""):
        """A preset name nobody else uses, or None (cancelled)."""
        while True:
            name, ok = QInputDialog.getText(self, title, text, text=start)
            name = name.strip()
            if not ok or not name:
                return None
            if name == CUSTOM_PRESET:
                QMessageBox.warning(self, title, f'"{CUSTOM_PRESET}" is the name of the custom settings. '
                                    "Pick another name.")
            else:
                return name
            start = name

    def _save_preset(self):
        name = self._ask_name("Save preset", "Preset name:")
        if name is None:
            return
        if name in self.presets and QMessageBox.question(
                self, "Save preset", f'There\'s already a preset called "{name}". Replace its settings with '
                "the custom settings?", QMessageBox.Yes | QMessageBox.Cancel) != QMessageBox.Yes:
            return
        self.presets[name] = self.enc.settings().to_dict()
        self._refresh_presets(select=name)

    def _update_preset(self):
        name = self._current_preset()
        if name and QMessageBox.question(
                self, "Update preset", f'Replace the settings of "{name}" with the custom settings above?',
                QMessageBox.Yes | QMessageBox.Cancel) == QMessageBox.Yes:
            self.presets[name] = self.enc.settings().to_dict()
            self._refresh_presets(select=name)

    def _load_preset(self):
        name = self._current_preset()
        if name:
            self.enc.set_settings(EncodeSettings.from_dict(self.presets[name]))

    def _rename_preset(self):
        old = self._current_preset()
        if not old:
            return
        new = self._ask_name("Rename preset", "New name:", old)
        if new is None or new == old:
            return
        if new in self.presets:
            QMessageBox.warning(self, "Rename preset", f'There\'s already a preset called "{new}".')
            return
        self.presets = {(new if n == old else n): v for n, v in self.presets.items()}
        if old in self.hidden:
            self.hidden = (self.hidden - {old}) | {new}
        first = next((k for k, v in self.renamed.items() if v == old), old)
        self.renamed[first] = new
        self.renamed = {k: v for k, v in self.renamed.items() if k != v}
        self._refresh_presets(select=new)

    def _dup_preset(self):
        name = self._current_preset()
        if not name:
            return
        copy, n = f"{name} (copy)", 2
        while copy in self.presets:
            copy, n = f"{name} (copy {n})", n + 1
        items = list(self.presets.items())
        i = [k for k, _ in items].index(name) + 1
        self.presets = dict(items[:i] + [(copy, dict(self.presets[name]))] + items[i:])
        self._refresh_presets(select=copy)

    def _move_preset(self, step):
        name = self._current_preset()
        names = list(self.presets)
        if not name:
            return
        i = names.index(name)
        j = i + step
        if 0 <= j < len(names):
            names[i], names[j] = names[j], names[i]
            self.presets = {n: self.presets[n] for n in names}
            self._refresh_presets(select=name)

    def _del_preset(self):
        name = self._current_preset()
        if name:
            row = self.plist.currentRow()
            self.presets.pop(name, None)
            self.hidden.discard(name)
            names = list(self.presets)
            self._refresh_presets(select=names[min(row, len(names) - 1)] if names else None)

    def _reset_presets(self):
        self.presets = default_presets()
        self.hidden = set()
        self._refresh_presets()

    def _refresh_presets(self, select=None):
        self.plist.blockSignals(True)
        self.plist.clear()
        for name in self.presets:
            it = QListWidgetItem(name)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsDragEnabled)
            it.setFlags(it.flags() & ~Qt.ItemIsDropEnabled)      # dropping goes between rows, not onto one
            it.setCheckState(Qt.Unchecked if name in self.hidden else Qt.Checked)
            self.plist.addItem(it)
            self._style_preset(it)
            if name == select:
                self.plist.setCurrentItem(it)
        self.plist.blockSignals(False)
        self._preset_buttons()

    # --------------------------------------------------------------- merge
    def _merge(self):
        s = self.s
        w, f = _form_page()
        _section(f, "Sessions", first=True)
        self.packets = QCheckBox("Match clips frame by frame (exact, lossless) when they share footage")
        self.packets.setChecked(bool(s.ui.get("packet_matching", True)))
        f.addRow(self.packets)
        self.gap = QDoubleSpinBox()
        self.gap.setRange(0, 600)
        self.gap.setSuffix(" s")
        self.gap.setValue(s.max_gap)
        self.gap.setToolTip("A clip that starts more than this after the previous one ends starts a new session.")
        f.addRow("Max gap within a session", self.gap)
        self.ts_end = QComboBox()
        self.ts_end.addItem("When the clip starts", False)
        self.ts_end.addItem("When the clip was saved (its end)", True)
        self.ts_end.setCurrentIndex(1 if s.timestamp_is_end else 0)
        f.addRow("Filename time means", self.ts_end)

        _section(f, "Keyframe cuts")
        self.repeat = QDoubleSpinBox()
        self.repeat.setRange(0, 10)
        self.repeat.setSuffix(" s")
        self.repeat.setValue(s.lossless_max_repeat)
        self.repeat.setToolTip("Lossless keyframe cuts may repeat up to this much footage; beyond it the clip "
                               "is re-encoded for an exact cut. In 'Auto' merges the limit is 0.5 s.")
        f.addRow("Max repeat", self.repeat)
        self.seamless = QCheckBox("Tightest seams (allows dropping up to one keyframe interval)")
        self.seamless.setChecked(s.seamless)
        f.addRow(self.seamless)

        _section(f, "When clips can't be matched exactly",
                 "Clips from the same OBS session are normally joined frame by frame, so these rarely apply.")
        self.align = QCheckBox("Check and correct overlaps using the audio")
        self.align.setChecked(s.audio_align)
        f.addRow(self.align)
        self.align_margin = QDoubleSpinBox()
        self.align_margin.setRange(0.5, 30)
        self.align_margin.setSuffix(" s")
        self.align_margin.setValue(s.align_margin)
        self.align_margin.setEnabled(s.audio_align)
        self.align.toggled.connect(self.align_margin.setEnabled)
        f.addRow("Audio search window (±)", self.align_margin)
        self.margin_on = QCheckBox("Safety margin: repeat a moment rather than risk losing one")
        self.margin_on.setChecked(s.safety_margin_enabled)
        f.addRow(self.margin_on)
        self.margin = QDoubleSpinBox()
        self.margin.setRange(0, 5)
        self.margin.setSingleStep(0.05)
        self.margin.setSuffix(" s")
        self.margin.setValue(s.safety_margin)
        self.margin.setEnabled(s.safety_margin_enabled)
        self.margin_on.toggled.connect(self.margin.setEnabled)
        f.addRow("Safety margin", self.margin)
        self.pad = QDoubleSpinBox()
        self.pad.setRange(0, 30)
        self.pad.setSingleStep(0.25)
        self.pad.setSuffix(" s")
        self.pad.setValue(s.extra_trim_padding)
        f.addRow("Extra trim padding", self.pad)
        return w

    # ---------------------------------------------------------------- save
    def _reset_savings(self):
        if QMessageBox.question(self, "Reset space saved", "Reset the space saved totals to zero?\n"
                                "Your files are not touched.") == QMessageBox.Yes:
            savings.reset()
            self.savings_info.setText(savings.summary_text())

    def _edit_savings(self):
        d = SavingsEditDialog(savings.load(), self)
        if d.exec() == QDialog.Accepted:
            savings.set_totals(**d.values())
            self.savings_info.setText(savings.summary_text())

    def _save(self):
        s = self.s
        enc = self.enc.settings()
        if enc.problems():
            QMessageBox.warning(self, "Compression settings", "\n".join(enc.problems()))
            return
        s.output_dir = self.out.text().strip()
        s.conflict_policy = self.conflict.currentData()
        s.delete_originals = self.delete.isChecked()
        s.permanent_delete = bool(self.permanent.currentData())
        s.count_kept_savings = self.count_kept.isChecked()
        s.name_suffix = self.suffix.text()
        s.add_operation_tags = self.tags.isChecked()
        s.add_trim_range = self.trim_range.isChecked()
        s.prefill_names = self.prefill.isChecked()
        s.add_quality_label = self.qlabel.isChecked()
        s.warn_duplicate_jobs = self.warn_dup.isChecked()
        s.warn_already_processed = self.warn_done.isChecked()
        s.warn_queue_sort = self.warn_sort.isChecked()
        s.container = self.container.currentData()
        s.exact_cuts = self.exact.isChecked()
        s.smart_cut = self.smart.isChecked()
        s.show_peek = self.peek.isChecked()
        s.rip_format = self.rip.currentData()
        s.ffmpeg_dir = self.ffdir.text().strip()
        s.theme = self.theme.currentData()
        s.on_close = self.on_close.currentData()
        s.auto_delete_logs = self.auto_logs.isChecked()
        s.keep_logs_days = self.keep_logs.value()
        s.encode = enc.to_dict()
        s.presets = dict(self.presets)
        s.hidden_presets = [n for n in self.presets if n in self.hidden]
        s.max_gap = self.gap.value()
        s.audio_align = self.align.isChecked()
        s.align_margin = self.align_margin.value()
        s.safety_margin_enabled = self.margin_on.isChecked()
        s.safety_margin = self.margin.value()
        s.extra_trim_padding = self.pad.value()
        s.lossless_max_repeat = self.repeat.value()
        s.seamless = self.seamless.isChecked()
        s.timestamp_is_end = bool(self.ts_end.currentData())
        s.show_replay_merge = self.show_merge.isChecked()
        s.vibrance = self.vibrance_on.isChecked()
        s.ui["packet_matching"] = self.packets.isChecked()
        s.game_pause = self.game_pause.isChecked()
        ignore = self.game_ignore.text().strip()
        s.game_pause_ignore = "" if ignore in ("", DEFAULT_IGNORE) else ignore
        s.pause_hotkey = self.hotkey_edit.keySequence().toString(QKeySequence.PortableText)
        s.pause_sounds = self.sounds.isChecked()
        if self.has_updater and not (s.update_checks == "ask" and self.update_on.isChecked() == self._update_initial):
            s.update_checks = "on" if self.update_on.isChecked() else "off"   # untouched first-launch "ask" stays
        s.save()
        self.accept()


OBS_TIPS = """
<h3>OBS settings that make editing easier</h3>
<p>These are suggestions only. Trimmer never changes OBS.</p>
<h4>Keyframe interval: 1 or 2 seconds</h4>
<p><i>Settings → Output → Recording (Advanced mode) → Keyframe Interval.</i><br>
Lossless trims can only start on a keyframe. With the default "0 (auto)" keyframes can be
several seconds apart, so a lossless cut may start up to that much earlier than you marked.
1–2 s keeps lossless cuts tight with almost no size cost.</p>
<h4>Record at a quality you'd be happy to keep</h4>
<p>Every re-encode loses a little quality. If OBS records with a sensible quality setting
(for example NVENC/AMF/QSV <b>CQP</b> or x264 <b>CRF</b> around 18–23), many clips won't need
compressing at all, and the ones that do start from a better source.</p>
<h4>Consider HEVC (H.265) or AV1 recording</h4>
<p>If your GPU supports it, HEVC or AV1 recording gives much smaller files at the same quality,
straight out of OBS.</p>
<h4>Keep the replay filename format</h4>
<p>The replay merger reads the date and time from names like
<code>Replay 2026-10-20 20-15-03.mp4</code>. If you change OBS's filename format, keep
<code>%CCYY-%MM-%DD %hh-%mm-%ss</code> in it.</p>
<h4>Separate audio tracks</h4>
<p>Recording mic and game/desktop audio on separate tracks lets you rip, drop or mix them
later. Use "Mix tracks into one" when sharing, because most players only play track 1.</p>
"""


class TipsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("OBS settings tips")
        self.resize(560, 560)
        lay = QVBoxLayout(self)
        t = QTextBrowser()
        t.setOpenLinks(False)
        t.setHtml(OBS_TIPS)
        lay.addWidget(t)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        bb.accepted.connect(self.accept)
        lay.addWidget(bb)


class _SizeInput(QWidget):
    """An amount of disk space as a number plus MB / GB / TB."""

    UNITS = (("MB", 1024 ** 2), ("GB", 1024 ** 3), ("TB", 1024 ** 4))

    def __init__(self, current_bytes, parent=None):
        super().__init__(parent)
        self.amount = QDoubleSpinBox()
        self.amount.setDecimals(2)
        self.amount.setRange(-1_000_000, 1_000_000)
        self.amount.setMinimumWidth(130)
        self.unit = QComboBox()
        for name, mult in self.UNITS:
            self.unit.addItem(name, mult)
        big = abs(current_bytes) >= 1024 ** 4
        small = abs(current_bytes) < 1024 ** 3
        self.unit.setCurrentIndex(2 if big else 0 if small else 1)
        self.amount.setValue(current_bytes / self.unit.currentData())
        self._mult = self.unit.currentData()
        self.unit.currentIndexChanged.connect(lambda _: self._unit_changed())
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.amount)
        lay.addWidget(self.unit)
        lay.addStretch(1)

    def _unit_changed(self):
        # keep the same amount of space when switching units
        new = self.unit.currentData()
        self.amount.setValue(self.amount.value() * self._mult / new)
        self._mult = new

    def value(self) -> int:
        return round(self.amount.value() * self.unit.currentData())


class SavingsEditDialog(QDialog):
    """Set the space saved figures yourself: both totals, the clip count and the start date."""

    def __init__(self, current, parent=None):
        super().__init__(parent)
        if not isinstance(current, savings.Savings):        # just a space saved total
            current = savings.Savings(saved_bytes=int(current))
        self.setWindowTitle("Edit space saved")
        lay = QVBoxLayout(self)
        lay.addWidget(label("Set the figures yourself, for example to carry over totals from before, or to\n"
                            "count clips you deleted outside Trimmer. New jobs keep adding to them as usual.",
                            "muted"))
        f = QFormLayout()
        f.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        self.saved = _SizeInput(current.saved_bytes)
        self.amount, self.unit = self.saved.amount, self.saved.unit
        f.addRow("Space saved", self.saved)
        self.reduction = _SizeInput(current.reduction_bytes)
        self.reduction.setToolTip("How much smaller all outputs are than their sources (negative if larger)")
        f.addRow("Outputs smaller by", self.reduction)
        self.clips = QSpinBox()
        self.clips.setRange(0, 2_000_000_000)
        self.clips.setGroupSeparatorShown(True)
        self.clips.setValue(max(0, current.clips))
        self.clips.setMinimumWidth(130)
        f.addRow("Clips processed", self.clips)
        self.since = QDateEdit()
        self.since.setCalendarPopup(True)
        self.since.setDisplayFormat("d MMM yyyy")
        try:
            d = date.fromisoformat(current.since)
        except ValueError:
            d = date.today()
        self.since.setDate(QDate(d.year, d.month, d.day))
        self.since.setMaximumDate(QDate.currentDate())
        self.since.setMinimumWidth(130)
        f.addRow("Counting since", self.since)
        lay.addLayout(f)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def value(self) -> int:
        """The space saved total in bytes."""
        return self.saved.value()

    def values(self) -> dict:
        q = self.since.date()
        return {"saved_bytes": self.saved.value(), "reduction_bytes": self.reduction.value(),
                "clips": self.clips.value(), "since": date(q.year(), q.month(), q.day()).isoformat()}
