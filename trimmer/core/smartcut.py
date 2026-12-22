"""Smart cut: frame-exact trims that keep the original video untouched.

A stream copy can only start on a keyframe. Smart cut re-encodes just the
frames from the cut up to the next keyframe (normally under two seconds)
and stream-copies everything from that keyframe on, so the cut lands on
the exact frame while nearly all of the clip keeps its original quality.

How the pieces fit together:
- Each piece is written as MPEG-TS with its parameter sets (SPS/PPS)
  in-band, so a decoder switches from the re-encoded head's settings to
  OBS's settings at the keyframe where the copied part begins.
- For H.264 the head uses a different SPS/PPS id, so the two sets never
  overwrite each other.
- Audio is cut packet by packet (no re-encode) and joined separately,
  kept within half a packet of the picture at every join.

Every result is checked by decoding across each seam and comparing the
pictures with the source. If anything differs (an encoder OBS used that
can't be matched, open-GOP keyframes, an unusual codec) the caller falls
back to re-encoding the whole trim.
"""

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from . import ffmpeg as ff
from .ffmpeg import CancelToken, FFmpegError, Progress, RunResult
from .packets import read_pts
from .render import (AudioPlan, Span, _container_args, _maps, _track_meta_args, audio_mix_graph, copy_audio_maps,
                     cut_audio_copy, exact_audio)
from .util import safe_unlink

SUPPORTED = {"h264": "libx264", "hevc": "libx265"}
_ANNEXB = {"h264": "h264_mp4toannexb", "hevc": "hevc_mp4toannexb"}
EPS = 0.0015          # a start this close to a keyframe counts as on it
CHECK_SECONDS = 1.5   # how much of each copied part is compared after a seam


class SmartCutError(FFmpegError):
    """Smart cut isn't possible or didn't verify; re-encode instead."""


@dataclass
class VideoProps:
    codec: str = ""
    profile: str = ""
    level: int = 0
    pix_fmt: str = ""
    tag: str = ""
    color_range: str = ""
    color_space: str = ""
    color_primaries: str = ""
    color_transfer: str = ""
    rotation: int = 0           # a phone held upright: shown turned by this many degrees


def video_props(path: Path, cancel: CancelToken = None) -> VideoProps:
    out = ff.run_quiet([ff.ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=codec_name,profile,level,pix_fmt,codec_tag_string,color_range,"
                        "color_space,color_primaries,color_transfer:stream_side_data=rotation", "-of", "json",
                        str(path)], cancel=cancel)
    try:
        s = (json.loads(out.stdout).get("streams") or [{}])[0]
    except (json.JSONDecodeError, IndexError):
        s = {}
    rotation = 0
    for sd in s.get("side_data_list") or []:
        try:
            rotation = int(round(float(sd.get("rotation", 0)))) or rotation
        except (TypeError, ValueError):
            pass
    return VideoProps(rotation=rotation, codec=s.get("codec_name", ""), profile=s.get("profile", ""),
                      level=int(s.get("level") or 0), pix_fmt=s.get("pix_fmt", ""),
                      tag=s.get("codec_tag_string", ""), color_range=s.get("color_range", ""),
                      color_space=s.get("color_space", ""), color_primaries=s.get("color_primaries", ""),
                      color_transfer=s.get("color_transfer", ""))


def unsupported_reason(info, props: VideoProps) -> Optional[str]:
    if props.codec not in SUPPORTED:
        return f"smart cut supports H.264 and H.265 only (this clip is {props.codec or 'unknown'})"
    if not ff.has_encoder(SUPPORTED[props.codec]):
        return f"this ffmpeg has no {SUPPORTED[props.codec]} encoder"
    if props.rotation and not ff.can_set_rotation():
        return "this ffmpeg is too old to keep a phone video upright (6.0 or newer can)"
    return None


def _x264_profile(p: str) -> Optional[str]:
    p = p.lower()
    if "baseline" in p:
        return "baseline"
    if "4:4:4" in p:
        return "high444"
    if "4:2:2" in p:
        return "high422"
    if "high 10" in p:
        return "high10"
    if p.startswith("main"):
        return "main"
    if p.startswith("high"):
        return "high"
    return None


def head_codec_args(props: VideoProps) -> List[str]:
    """Encoder settings for the re-encoded head, matched to the source so
    the join stays smooth. Quality is set high since it's only a second or so."""
    args = ["-pix_fmt", props.pix_fmt] if props.pix_fmt else []
    if props.codec == "h264":
        args += ["-c:v", "libx264", "-preset", "medium", "-crf", "16",
                 "-x264-params", "sps-id=1:repeat-headers=1"]
        prof = _x264_profile(props.profile)
        if prof:
            args += ["-profile:v", prof]
        if props.level:
            args += ["-level:v", f"{props.level / 10:.1f}"]
    else:
        args += ["-c:v", "libx265", "-preset", "medium",
                 "-x265-params", "log-level=error:crf=18:open-gop=0:repeat-headers=1"]
    for opt, val in (("-color_range", props.color_range), ("-colorspace", props.color_space),
                     ("-color_primaries", props.color_primaries), ("-color_trc", props.color_transfer)):
        if val and val != "unknown":
            args += [opt, val]
    return args


def _packets(path: Path, a: float, b: Optional[float], cancel: CancelToken = None) -> List[tuple]:
    """(presentation time, is keyframe) for video packets in roughly [a, b],
    sorted by time."""
    part = ff.read_from(a - 3, None if b is None else b + 3)
    rows = ff.packet_rows(path, "v:0", "pts_time,flags", ("-read_intervals", part), cancel)
    return sorted((t, "K" in flags) for t, flags in rows if t == t)


@dataclass
class Piece:
    kind: str                  # "encode" | "copy"
    start: float               # source time of the piece's first frame
    end: float                 # source time just after its last frame
    frames: int                # frames in the piece


def plan_span(span: Span, cancel: CancelToken = None) -> List[Piece]:
    """Split a span into: re-encoded frames from the cut to the first
    keyframe, an untouched copy from there to the last keyframe before the
    end, and re-encoded frames from that keyframe to the end. A span that
    starts or ends on a keyframe (or the end of the file) skips that part."""
    # Packet times are the file's own; the span's times count from its start
    # (they differ when a stream starts before 0, e.g. audio in an OBS MKV).
    off = span.info.start_time
    s, stop = span.start + off, span.stop + off
    to_eof = span.end is None
    rows = _packets(span.path, s, None if to_eof else stop, cancel)
    frames = [t for t, _ in rows if s - EPS <= t and (to_eof or t < stop - EPS)]
    if not frames:
        raise SmartCutError("couldn't find the frames at the cut")
    keys = [t for t, k in rows if k and frames[0] <= t <= frames[-1]]
    a = keys[0] if keys else None                  # where copying can start
    b = frames[-1] + 1.0 if to_eof else (keys[-1] if keys else None)   # where it must stop
    if to_eof:
        b = float("inf")

    def count(x, y):
        return sum(1 for t in frames if x <= t < y)

    def piece(kind, x, y):
        inside = [t for t in frames if x <= t < y]
        return Piece(kind, inside[0], y if y != float("inf") else stop, len(inside))

    if a is None or b is None or a >= b or count(a, b) == 0:
        return [piece("encode", frames[0], float("inf"))]
    pieces = []
    if count(frames[0], a):
        pieces.append(piece("encode", frames[0], a))
    pieces.append(piece("copy", a, b))
    if b != float("inf") and count(b, float("inf")):
        pieces.append(piece("encode", b, float("inf")))
    return pieces


def _frames_missed(span: Span, plan: List[Piece], cancel: CancelToken = None) -> Optional[str]:
    """A problem if the plan has fewer frames than the source has in this part, else None. The plan's
    count is what the output is checked against, so a frame it missed would go unnoticed there. This
    counts them again from the times of the whole file (which the check for gaps needs anyway)."""
    first, stop = span.start + span.info.start_time - EPS, span.stop + span.info.start_time - EPS
    planned = sum(p.frames for p in plan)
    there = sum(1 for t in read_pts(span.path, cancel) if first <= t and (span.end is None or t < stop))
    return f"only {planned} of the {there} frames to keep were found" if there > planned else None


def _framemd5(args: List[str], cancel: CancelToken) -> List[str]:
    out = ff.run_quiet([ff.ffmpeg_bin(), "-hide_banner", "-v", "error"] + args
                       + ["-map", "0:v:0", "-fps_mode", "passthrough", "-f", "framemd5", "-"],
                       cancel=cancel)       # Cancel and Pause reach the check too
    errors = out.stderr.strip()
    if out.returncode != 0 or errors:
        raise SmartCutError(f"the joined video doesn't decode cleanly ({errors[-200:] or 'ffmpeg failed'})")
    return [ln.rsplit(",", 1)[-1].strip() for ln in out.stdout.splitlines()
            if ln.strip() and not ln.startswith("#")]


def _contains(hay: List[str], needle: List[str]) -> bool:
    n = len(needle)
    return any(hay[i:i + n] == needle for i in range(len(hay) - n + 1))


def verify_seams(out: Path, src: Path, seams: List[tuple], cancel: CancelToken = None,
                 src_start: float = 0.0) -> Optional[str]:
    """seams: (output time, source time, "in" | "out"). "in" is where copied
    footage starts after re-encoded frames, "out" where it ends before
    them. Decodes the output across each seam and checks the copied side
    shows exactly the source's pictures. Returns a problem, or None."""
    w = CHECK_SECONDS
    for out_t, src_t, side in seams:
        if side == "in":
            # Start decoding at the re-encoded part before the seam (it's
            # short and starts on its own keyframe).
            got = _framemd5(["-ss", f"{max(0.0, out_t[0]):.6f}", "-i", str(out),
                             "-t", f"{out_t[1] + w + 0.5:.6f}"], cancel)
            want = _framemd5(["-ss", f"{src_t - src_start:.6f}", "-i", str(src), "-t", f"{w:.6f}"], cancel)
            want = want[:-2] if len(want) > 4 else want     # rounding at the window's end
        else:
            got = _framemd5(["-ss", f"{max(0.0, out_t - w - 0.5):.6f}", "-i", str(out),
                             "-t", f"{w + 1.5:.6f}"], cancel)
            want = _framemd5(["-ss", f"{max(0.0, src_t - w - src_start):.6f}", "-i", str(src),
                              "-t", f"{w:.6f}"], cancel)
            want = want[2:-1] if len(want) > 4 else want
        if not want or not _contains(got, want):
            return f"the pictures at the join near {src_t:.2f}s don't match the original"
    return None


def count_frames(path: Path, cancel: CancelToken = None) -> int:
    out = ff.run_quiet([ff.ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-count_packets",
                        "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)], cancel=cancel)
    try:
        return int(out.stdout.strip().strip(","))
    except ValueError:
        return -1


def smart_render(spans: List[Span], out_path: Path, audio: AudioPlan, *, mixed_label: str = "Mixed",
                 on_progress: Callable[[Progress], None] = None, cancel: CancelToken = None,
                 log: Callable[[str], None] = None, tag: str = "") -> RunResult:
    """Write the spans (all from one source) to out_path by smart cut.
    Raises SmartCutError when smart cut can't be used or didn't verify."""
    log = log or (lambda m: None)
    out_path = Path(out_path)
    src = spans[0].path
    info = spans[0].info
    props = video_props(src, cancel)
    reason = unsupported_reason(info, props)
    if reason:
        raise SmartCutError(reason)
    container = out_path.suffix.lower()
    total = sum(s.length for s in spans)
    bsf = _ANNEXB[props.codec]

    plans = [plan_span(s, cancel) for s in spans]
    encoded = sum(p.end - p.start for pl in plans for p in pl if p.kind == "encode")
    cuts = sum(1 for pl in plans for p in pl if p.kind == "encode")
    log(f"Smart cut: re-encoding {encoded:.2f}s at {cuts} cut(s), copying the other "
        f"{max(0.0, total - encoded):.2f}s untouched")

    def report(done: float, length: float):
        if not on_progress:
            return None
        return lambda pr: on_progress(Progress(
            min(1.0, (done + (pr.fraction or 0) * length) / total) if total else None,
            done + pr.out_time, pr.size, pr.speed, None))

    with tempfile.TemporaryDirectory(prefix="trimmer_smart_") as td:
        td = Path(td)
        vlist = ["ffconcat version 1.0"]
        seams, out_t, done, idx, n_frames = [], 0.0, 0.0, 0, 0
        selected = audio.selected(len(info.audio))
        for span, plan in zip(spans, plans):
            prev = None
            for p in plan:
                idx += 1
                piece = td / f"v{idx}.ts"
                length = max(0.0, p.end - p.start)
                # Re-encoding: seek a hair before the first frame so rounding can't
                # skip it. Copying: start on the keyframe itself through a concat
                # in-point (an input -ss can land a keyframe early: in MKV with
                # B-frames ffmpeg seeks ~0.13 s before the time given).
                if p.kind == "encode" or p.start - info.start_time <= 0.0005:
                    at = p.start - info.start_time      # -ss counts from the file's start
                    seek = ["-ss", f"{at - 0.0005:.6f}"] if at > 0.0005 else []
                    # The pictures as stored, not turned upright: the copied pieces aren't turned.
                    # (-noautorotate works in every version; newer builds refuse "-autorotate 0".)
                    inp = seek + (["-noautorotate"] if props.rotation else []) + ["-i", str(src)]
                else:
                    lst = td / f"in{idx}.ffconcat"
                    lst.write_text(f"ffconcat version 1.0\n{ff.concat_file(src)}\n"
                                   f"inpoint {p.start:.6f}\n", encoding="utf-8")
                    inp = ["-f", "concat", "-safe", "0", "-i", str(lst)]
                args = inp + ["-map", "0:v:0", "-frames:v", str(p.frames), "-an", "-sn", "-dn"]
                if p.kind == "encode":
                    args += ["-fps_mode", "passthrough"] + head_codec_args(props)
                else:
                    args += ["-c:v", "copy"]
                args += ["-bsf:v", bsf, "-f", "mpegts", "-y", str(piece)]
                r = ff.run_ffmpeg(args, length, report(done, length), cancel, output_path=piece)
                if not r.ok:
                    raise SmartCutError(f"writing a piece failed: {r.stderr_tail[-300:]}")
                vlist.append(ff.concat_file(piece))
                if prev is not None and prev.kind == "encode" and p.kind == "copy":
                    seams.append(((out_t - (prev.end - prev.start), prev.end - prev.start), p.start, "in"))
                if prev is not None and prev.kind == "copy" and p.kind == "encode":
                    seams.append((out_t, p.start, "out"))
                out_t += length
                done += length
                n_frames += p.frames
                prev = p

        (td / "video.ffconcat").write_text("\n".join(vlist) + "\n", encoding="utf-8")
        changes_sound = bool(selected) and audio.needs_filter
        if selected and not changes_sound:
            # Each part's audio is copied from where its first frame is, cut
            # so the sound never drifts from the picture across the joins.
            try:
                alist = cut_audio_copy([(src, pl[0].start, None if s.end is None else pl[-1].end)
                                        for s, pl in zip(spans, plans)], td, cancel)
            except FFmpegError as e:
                raise SmartCutError(str(e)[-300:])
        # MPEG-TS pieces can't carry a phone video's rotation: put it back on the output.
        args = (["-display_rotation:v:0", str(props.rotation)] if props.rotation else [])
        args += ["-f", "concat", "-safe", "0", "-i", str(td / "video.ffconcat")]
        out_tracks: List[Optional[int]] = []
        maps = ["-map", "0:v:0"]
        codec = ["-c:v", "copy"]
        if changes_sound:
            # Re-encoded anyway (a mix or volume change): cut to the exact frame times instead.
            st = info.start_time
            a_args, eparts, elabels = exact_audio(
                [(src, pl[0].start - st, None if s.end is None else pl[-1].end - st) for s, pl in zip(spans, plans)],
                1, selected)
            mparts, mlabels, out_tracks = audio_mix_graph(audio, selected, elabels)
            args += a_args
            maps += _maps(mlabels)
            codec += ["-c:a", "aac", "-b:a", "192k"]
            args += ["-filter_complex", ";".join(eparts + mparts)]
        elif selected:
            args += ["-f", "concat", "-safe", "0", "-i", str(alist)]
            fparts, amaps, out_tracks, acodec = copy_audio_maps(info, audio, selected, container,
                                                                input_index=1)
            maps += amaps
            codec += acodec
            if fparts:
                args += ["-filter_complex", ";".join(fparts)]
        if props.tag in ("hvc1", "hev1", "avc1", "avc3") and container in (".mp4", ".mov"):
            codec += ["-tag:v", props.tag]
        args += maps + codec + _track_meta_args(info, out_tracks, mixed_label)
        args += _container_args(container, tag) + ["-y", str(out_path)]
        r = ff.run_ffmpeg(args, total, None, cancel, output_path=out_path)
        if not r.ok:
            return r

    got = count_frames(out_path, cancel)
    problem = (None if got == n_frames else f"the output has {got} frames, {n_frames} were expected") \
        or next(filter(None, (_frames_missed(s, pl, cancel) for s, pl in zip(spans, plans))), None) \
        or verify_seams(out_path, src, seams, cancel, info.start_time)
    if problem:
        safe_unlink(out_path)
        raise SmartCutError(problem)
    return r
