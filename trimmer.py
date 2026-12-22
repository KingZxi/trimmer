"""Trimmer: trim, merge, compress and rip OBS clips, offline on your own PC.

Run:  python trimmer.py  [files or folders to open]
Or double-click Trimmer.pyw to start it without a console window.
"""

import sys

sys.dont_write_bytecode = True      # no __pycache__ folders in the Trimmer folder

from pathlib import Path

# Packaged builds (PyInstaller) unpack their files to sys._MEIPASS.
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
ICON = ROOT / "trimmer" / "gui" / "assets" / "trimmer.ico"


def _splash():
    """A small splash with the logo and name, shown while the main window loads."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
    from PySide6.QtWidgets import QApplication, QSplashScreen
    png = ICON.with_suffix(".png")
    if not png.exists():
        return None
    dpr = QApplication.primaryScreen().devicePixelRatio() if QApplication.primaryScreen() else 1.0
    w, h = 320, 200
    pm = QPixmap(int(w * dpr), int(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(QColor("#17181c"))
    p = QPainter(pm)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawPixmap((w - 88) // 2, 34, 88, 88, QPixmap(str(png)))
    font = QFont()
    font.setPointSize(15)
    font.setBold(True)
    p.setFont(font)
    p.setPen(QColor("#f2f3f5"))
    p.drawText(0, 132, w, 28, Qt.AlignHCenter | Qt.AlignVCenter, "Trimmer")
    font.setPointSize(9)
    font.setBold(False)
    p.setFont(font)
    p.setPen(QColor("#8b8f98"))
    p.drawText(0, 160, w, 20, Qt.AlignHCenter | Qt.AlignVCenter, "Loading…")
    p.end()
    splash = QSplashScreen(pm)
    splash.show()
    QApplication.processEvents()
    return splash


def _open_anyway() -> bool:
    from PySide6.QtWidgets import QMessageBox
    return QMessageBox.question(
        None, "Trimmer is already open",
        "Trimmer is already open but isn't answering. It may be busy for a moment, or stuck.\n\n"
        "Open a second window anyway? The two would overwrite each other's saved queue and open clips.",
        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--check-playback":
        # Build self test (see .github/workflows/release.yml): can Qt's video player load here?
        from trimmer.gui.playback import check
        sys.exit(check(sys.argv[2]))
    if len(sys.argv) == 3 and sys.argv[1] == "--check-updater":
        # Build self test: the update file is there and everything it imports was bundled (no connection).
        from trimmer.core.updates import check_module
        sys.exit(check_module(sys.argv[2]))
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    from trimmer.core.journal import write_crash_log
    from trimmer.core.settings import AppSettings
    from trimmer.gui.main_window import MainWindow
    from trimmer.gui.widgets import apply_theme

    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        # Its own taskbar entry and icon, instead of grouping under python(w).exe. Not in the built
        # Trimmer.exe: there Windows takes the icon from the exe itself, and a made-up ID that its
        # Start menu shortcut doesn't carry leaves the running app with a blank taskbar icon.
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Trimmer.App")
        except (AttributeError, OSError):
            pass
    app = QApplication(sys.argv)
    from trimmer.gui import one_window
    others = one_window.OneWindow(app)
    found = others.start(sys.argv[1:])
    if found == one_window.SHOWN or (found == one_window.NO_ANSWER and not _open_anyway()):
        return
    from trimmer.core import ffmpeg as ff
    app.aboutToQuit.connect(ff.shutdown)    # no ffmpeg may keep running once Trimmer quits
    from trimmer import __version__
    app.setApplicationName("Trimmer")
    app.setApplicationVersion(__version__)
    if ICON.exists():
        icon = QIcon(str(ICON))
        png = ICON.with_suffix(".png")
        if png.exists():
            icon.addFile(str(png))           # crisp at large sizes (Alt+Tab, high DPI taskbars)
        app.setWindowIcon(icon)
    settings = AppSettings.load()
    from trimmer.gui.playback import write_report
    write_report()                          # Logs\playback.txt says why, if the preview has no sound
    apply_theme(app, settings.theme)
    splash = _splash()                       # the logo while the window is being built

    def excepthook(exc_type, exc, tb):
        path = write_crash_log(exc_type, exc, tb)
        if sys.stderr is not None:          # None when started windowless (pythonw)
            sys.__excepthook__(exc_type, exc, tb)
        try:
            QMessageBox.critical(None, "Trimmer hit an error",
                                 f"{exc_type.__name__}: {exc}\n\nDetails were saved to:\n{path}\n\n"
                                 "Your original files are untouched. Unfinished outputs are only ever "
                                 "written as .part files.")
        except Exception:
            pass

    sys.excepthook = excepthook
    win = MainWindow(settings)
    others.listen(win.come_forward)
    win.show()
    if splash is not None:
        splash.finish(win)
    win.startup_checks()
    win.updater.on_launch()                 # asks first, and does nothing unless the user said yes
    if len(sys.argv) > 1:
        win._route(sys.argv[1:])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
