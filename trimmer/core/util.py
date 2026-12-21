"""Small helpers shared by the whole engine: formatting, safe file
handling and the per-user data folder."""

import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".flv", ".ts", ".avi", ".webm", ".m4v"}

APP_NAME = "Trimmer"
OLD_APP_NAME = "ClipForge"      # earlier name; its settings folder is moved over once


def app_data_dir() -> Path:
    """Where settings, logs and the job journal live.

    Windows: %APPDATA%\\Trimmer. Elsewhere: ~/.config/trimmer (or
    $XDG_CONFIG_HOME). Not next to the script, so it keeps working when the
    app is packaged and never mixes with an output folder.
    """
    override = os.environ.get("TRIMMER_DATA_DIR")
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / APP_NAME
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP_NAME.lower()
    if not override and not base.exists():
        old = base.with_name(OLD_APP_NAME if base.name == APP_NAME else OLD_APP_NAME.lower())
        if old.is_dir():
            try:
                old.rename(base)
            except OSError:
                pass
    return base


def logs_dir() -> Path:
    return app_data_dir() / "Logs"


def format_size(num_bytes) -> str:
    """Human readable size; negative values keep their sign."""
    if num_bytes is None:
        return "?"
    sign = "-" if num_bytes < 0 else ""
    size = float(abs(num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return f"{sign}{size:.1f} {unit}"
        size /= 1024
    return f"{sign}{size:.1f} PB"


def format_hms(seconds) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def format_hms_ms(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    h, rem = divmod(total_ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h}:{m:02d}:{s:02d}.{ms:03d}" if h else f"{m}:{s:02d}.{ms:03d}"


def format_name_time(seconds: float) -> str:
    """A time for file names, which can't hold ':' on Windows: '1m05s', '1h02m05s'.
    Rounded to the nearest second."""
    total = max(0, int(seconds + 0.5))
    h, rem = divmod(total, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}h{m:02d}m{sec:02d}s" if h else f"{m}m{sec:02d}s"


def trim_range_label(ranges, shown: int = 2) -> str:
    """'trimmed 1m05s-1m32s' for the kept (start, stop) ranges, listing the
    first `shown` and counting the rest."""
    parts = [f"{format_name_time(a)}-{format_name_time(b)}" for a, b in ranges[:shown]]
    more = f" +{len(ranges) - shown} more" if len(ranges) > shown else ""
    return f"trimmed {', '.join(parts)}{more}"


def parse_timecode(text: str) -> float:
    """Parse '75', '1:15', '1:15.5' or '0:01:15.500' into seconds."""
    text = text.strip()
    if not text:
        raise ValueError("empty time")
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(f"bad time: {text}")
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    if total < 0:
        raise ValueError("negative time")
    return total


_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Device names Windows won't let a file have, even with an extension ("con.mp4", "NUL (trimmed).mkv"
# is fine, "nul.mp4" isn't).
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\.|$)", re.IGNORECASE)


def sanitize_filename(name: str) -> str:
    """Make a string safe to use as a Windows file name component."""
    cleaned = _ILLEGAL.sub("_", name).strip().rstrip(".").strip()
    if _RESERVED.match(cleaned):
        cleaned = "_" + cleaned
    return cleaned or "untitled"


def write_safely(path: Path, text: str) -> None:
    """Replace a small file so a crash or power cut can't leave it empty or half written: the new
    text is flushed to disk before it takes the old file's place, and the old one is kept as
    name.bak. Raises OSError."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # A temporary name of its own, so two saves at once can't write into the same file.
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        safe_unlink(tmp)
        raise
    if path.exists() and path.stat().st_size > 0:
        try:
            os.replace(path, backup_path(path))
        except OSError:
            pass
    try:
        os.replace(tmp, path)
    except OSError:
        safe_unlink(tmp)            # (a virus scanner holding the file left a stray .tmp behind)
        raise


def backup_path(path: Path) -> Path:
    """The previous copy write_safely keeps of a file."""
    return Path(path).with_name(Path(path).name + ".bak")


def read_json(path: Path, backup: bool = False):
    """A JSON file's data, or None when it's missing or damaged (cut short, not JSON, or not even text).
    `backup`: then use the previous copy write_safely kept."""
    for p in (path, backup_path(path)) if backup else (path,):
        try:
            return json.loads(Path(p).read_text(encoding="utf-8"))
        except (OSError, ValueError):       # ValueError: bad JSON, or bytes that aren't UTF-8
            continue
    return None


def safe_unlink(path: Path, attempts: int = 8, delay: float = 0.25, wait=time.sleep) -> None:
    """Delete a file, retrying briefly while Windows still holds a handle.

    A just-killed ffmpeg can keep its output locked for a moment on Windows,
    which raised PermissionError in the old compressor. Kept from there.
    `wait(seconds)` between tries (the GUI passes one that keeps Qt running).
    """
    path = Path(path)
    for attempt in range(attempts):
        try:
            if path.exists():
                path.unlink()
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            wait(delay)


def unique_path(path: Path) -> Path:
    """path, or 'name (2).ext', 'name (3).ext'... if it already exists."""
    path = Path(path)
    if not path.exists():
        return path
    n = 2
    while True:
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def same_file(a: Path, b: Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve() or (
            Path(a).exists() and Path(b).exists() and os.path.samefile(a, b))
    except OSError:
        return False


def recycle_or_delete(path: Path, permanent: bool = False, attempts: int = 12, delay: float = 0.5,
                      wait=time.sleep) -> str:
    """Send a file to the Recycle Bin (default) or delete it outright.

    Returns a short description of what happened. Raises OSError if neither
    worked, so the caller can report it instead of silently keeping/losing it.
    """
    path = Path(path)
    if not permanent:
        try:
            from send2trash import send2trash
        except ImportError:
            raise OSError("send2trash is not installed, so the Recycle Bin can't be used. "
                          "Install it (pip install send2trash) or switch to permanent delete in Settings.")
        # A player, a thumbnail look-up or the virus scanner can hold the file
        # for a moment on Windows; keep trying for a few seconds.
        for attempt in range(attempts):
            try:
                send2trash(str(path))
                return "moved to Recycle Bin"
            except OSError:
                if attempt == attempts - 1 or not path.exists():
                    raise
                wait(delay)
    safe_unlink(path, attempts=attempts, delay=delay, wait=wait)
    return "deleted"


def find_video_files(paths, recursive: bool = True):
    """Expand a mix of files and folders into a sorted list of video files."""
    found = []
    seen = set()
    for p in paths:
        p = Path(p)
        if p.is_dir():
            it = p.rglob("*") if recursive else p.iterdir()
            for f in it:
                if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS:
                    key = str(f.resolve())
                    if key not in seen:
                        seen.add(key)
                        found.append(f)
        elif p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
            key = str(p.resolve())
            if key not in seen:
                seen.add(key)
                found.append(p)
    return sorted(found, key=lambda f: str(f).lower())
