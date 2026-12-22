"""Turning "these spans of these files" into one output file.

Every operation in the app ends up here: a single-clip trim, cutting out
the middle of a clip, a replay-session merge, a compress, an audio mix.
Two paths:

- copy:   no re-encode. Cuts snap back to keyframes (never losing
          footage) and spans are joined with ffmpeg's concat demuxer.
          Near-instant and quality untouched.
- encode: one ffmpeg run that seeks, trims, joins, scales and compresses
          in a single pass, so footage is only ever re-encoded once.
"""

import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import ffmpeg as ff
from .encode import (EncodeSettings, audio_bitrate_kbps, can_copy_audio, target_video_bitrate,
                     video_codec_args, video_filters)
from .ffmpeg import CancelToken, MediaInfo, Progress, RunResult
from .tag import tag_args

AUDIO_RIP_FORMATS = {
    "copy": "Original (no re-encode)",
    "wav": "WAV (uncompressed)",
    "flac": "FLAC (lossless)",
    "mp3": "MP3 320 kbps",
    "m4a": "AAC 256 kbps (.m4a)",
}

_COPY_EXT = {"aac": ".m4a", "mp3": ".mp3", "opus": ".opus", "flac": ".flac", "vorbis": ".ogg",
             "alac": ".m4a", "ac3": ".ac3", "eac3": ".eac3"}


EPS = 0.0005          # times closer than half a millisecond are the same time


@dataclass
class Span:
    path: Path
    info: MediaInfo
    start: float = 0.0
    end: Optional[float] = None       # None = to the end of the file
    shown_end: Optional[float] = None  # stream copy: where the kept pictures really stop (mark_picture_ends)

    def __post_init__(self):
        self.path = Path(self.path).resolve()

    @property
    def cuts_start(self) -> bool:
        """It starts after the start of its file."""
        return self.start > EPS

    @property
    def cuts_end(self) -> bool:
        """It stops before the end of its file."""
        return self.end is not None and self.end < self.info.duration - EPS

    @property
    def stop(self) -> float:
        if self.shown_end is not None:
            return self.shown_end
        return self.info.duration if self.end is None else min(self.end, self.info.duration)

    @property
    def length(self) -> float:
        return max(0.0, self.stop - self.start)


@dataclass
class AudioPlan:
    tracks: Optional[List[int]] = None      # None = all, [] = no audio
    mix: Optional[List[int]] = None         # tracks to mix into one, or None
    volumes: Dict[int, float] = field(default_factory=dict)   # track -> gain (1.0 = unchanged)
    keep_originals: bool = True             # with mix: also keep the separate tracks after it

    def selected(self, n_available: int) -> List[int]:
        if self.tracks is None:
            return list(range(n_available))
        return [t for t in self.tracks if 0 <= t < n_available]

    def mixed(self, selected: List[int]) -> List[int]:
        """Which of the selected tracks are mixed into one (none unless there are two or more)."""
        mix = [t for t in (self.mix or []) if t in selected]
        return mix if len(mix) >= 2 else []

    def n_out(self, n_available: int) -> int:
        """How many audio tracks the output has."""
        selected = self.selected(n_available)
        mix = self.mixed(selected)
        return len(selected) + bool(mix) - (0 if self.keep_originals else len(mix))

    def tag_words(self, n_available: int) -> List[str]:
        """What this does to the sound, in the hidden Trimmer tag's words."""
        selected = self.selected(n_available)
        words = ["mixed audio"] if self.mixed(selected) else []
        if self.tracks is not None and len(selected) < n_available:
            words.append("removed audio tracks")
        return words

    @property
    def needs_filter(self) -> bool:
        return bool(self.mix) or any(abs(v - 1.0) > 1e-6 for v in self.volumes.values())


def output_ext(source: Path, container: str) -> str:
    if container in (".mp4", ".mkv"):
        return container
    ext = source.suffix.lower()
    return ext if ext in (".mp4", ".mkv", ".mov") else ".mp4"


def _common_track_count(spans: List[Span]) -> int:
    return min(len(s.info.audio) for s in spans) if spans else 0


def _max_track_count(spans: List[Span]) -> int:
    return max(len(s.info.audio) for s in spans) if spans else 0


def _track_meta_args(info: MediaInfo, out_tracks: List[Optional[int]], mixed_label: str = None) -> List[str]:
    """Carry OBS's track names (Mic, Desktop...) into the output."""
    args = []
    for i, t in enumerate(out_tracks):
        if t is None:
            if mixed_label:
                args += [f"-metadata:s:a:{i}", f"title={mixed_label}", f"-metadata:s:a:{i}", f"handler_name={mixed_label}"]
            continue
        if t < len(info.audio):
            tr = info.audio[t]
            if tr.title:
                # MP4 keeps a track's name in handler_name; MKV in title.
                args += [f"-metadata:s:a:{i}", f"title={tr.title}",
                         f"-metadata:s:a:{i}", f"handler_name={tr.title}"]
            if tr.language:
                args += [f"-metadata:s:a:{i}", f"language={tr.language}"]
    return args


def _ffconcat(spans: List[Span], tmpdir: Path, with_outpoint: bool = True) -> Path:
    lines = ["ffconcat version 1.0"]
    for s in spans:
        st = s.info.start_time         # in- and outpoints are the file's own times, not from 0
        lines.append(ff.concat_file(s.path))
        if s.cuts_start:
            lines.append(f"inpoint {s.start + st:.6f}")
        if with_outpoint and s.cuts_end:
            lines.append(f"outpoint {s.end + st:.6f}")
            if s.shown_end is not None:
                # The next part starts after this one's last picture, not on top of it.
                lines.append(f"duration {s.shown_end - (s.start if s.cuts_start else 0.0):.6f}")
    path = tmpdir / "list.ffconcat"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _audio_packets(path: Path, cancel: CancelToken = None) -> List[tuple]:
    """(pts, duration) of the first audio stream's packets, by time."""
    rows = ff.packet_rows(path, "a:0", "pts_time,duration_time", cancel=cancel)
    return sorted((t, d) for t, d in rows if t == t and d == d)


def _video_end(path: Path, cancel: CancelToken = None) -> Optional[float]:
    """When the last picture of a file ends (packet time), None without video."""
    rows = ff.packet_rows(path, "v:0", "pts_time,duration_time", cancel=cancel)
    return max((t + d for t, d in rows if t == t and d == d), default=None)


def cut_audio_copy(ranges: List[tuple], tmpdir: Path, cancel: CancelToken = None, lead_out: list = None) -> Path:
    """All audio tracks over the ranges (file, start, stop) [start, stop)
    (stop None = to the end), joined end to end without re-encoding.
    Returns an ffconcat list of the pieces.

    Copied audio can only be cut between packets (about 21 ms for AAC), so
    each part's audio is a little longer or shorter than its picture. Left
    alone that error adds up at every join and the sound drifts away from
    the picture. Here each cut picks the packet that keeps the running
    total in step with the picture, so every part stays within half a
    packet of it, however many parts there are.

    `lead_out`, if given, gets the -itsoffset the joined audio needs to line up with a picture
    cut at ranges[0]'s start (see _concat_lead)."""
    cache = {}
    lines = ["ffconcat version 1.0"]
    drift = 0.0                       # audio written minus picture written so far
    for i, (src, start, stop) in enumerate(ranges):
        if stop is None and i < len(ranges) - 1:
            # A part running to the end of its file (a merge) is followed by
            # another, so its sound has to stop with its picture too, or the
            # difference carries on into every later part.
            stop = _video_end(src, cancel)
        if src not in cache:
            cache[src] = _audio_packets(src, cancel)
        packets = cache[src]
        if not packets:
            raise ff.FFmpegError(f"couldn't read the audio packets of {Path(src).name}")
        durs = sorted(d for _, d in packets if d > 0)
        frame = durs[len(durs) // 2] if durs else 0.021
        half = frame / 2
        lo = start + drift - half
        hi = float("inf") if stop is None else stop + drift - half
        sel = [(t, d) for t, d in packets if lo <= t < hi]
        if not sel:
            # (stop is None for a part that runs to the end; formatting it crashed the job.)
            until = "the end" if stop is None else f"{stop:.2f}s"
            raise ff.FFmpegError(f"the audio stops before this part: no audio found between {start:.2f}s and "
                                 f"{until}. Untick its audio tracks to save this part without sound.")
        # Every packet is played in full once joined: a file's last packet
        # is often marked shorter, but that only holds at the very end.
        first, last = sel[0][0], sel[-1][0] + frame
        if i == 0 and lead_out is not None:
            # The joined audio is delayed by this part's lead (see lead_out), so later cuts keep in
            # step with that instead of with a sound starting exactly on the first frame.
            drift += first - start
        if stop is not None:
            drift += (last - first) - (stop - start)
        piece = tmpdir / f"audio{i}.mka"
        # -copyts keeps the source's own times, so the packet times picked
        # above select exactly those packets.
        coarse = max(0.0, first - 10.0)
        args = ["-copyts"] + (["-ss", f"{coarse:.6f}"] if coarse > 0 else []) + ["-i", str(src)]
        args += ["-map", "0:a", "-c", "copy", "-ss", f"{first - 0.0001:.6f}", "-copypriorss", "0"]
        if stop is not None:
            args += ["-t", f"{last - first:.6f}"]
        r = ff.run_ffmpeg(args + ["-y", str(piece)], 0, None, cancel, output_path=piece)
        if not r.ok:
            raise ff.failure("Cutting the audio failed", r)
        lines.append(ff.concat_file(piece))
        if i == 0 and lead_out is not None:
            lead_out.append(_concat_lead(piece, first - start, cancel))
    path = tmpdir / "audio.ffconcat"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _concat_lead(piece: Path, wanted: float, cancel: CancelToken = None) -> float:
    """How far to delay the joined audio so its first packet plays `wanted` seconds after the
    picture's first frame. The concat demuxer starts each file at its start time, which needn't be
    its first packet: newer ffmpeg builds carry the source's 1024-sample AAC priming onto the cut
    piece, so the .mka starts 21 ms after its first packet and the sound came out 21 ms early.
    Measured rather than assumed, so it holds for any ffmpeg version."""
    out = ff.run_quiet([ff.ffprobe_bin(), "-v", "error", "-select_streams", "a:0", "-show_entries",
                        "packet=pts_time:format=start_time", "-read_intervals", "%+#1", "-of", "json", str(piece)],
                       cancel=cancel)
    try:
        d = json.loads(out.stdout)
        pkt = float(d["packets"][0]["pts_time"])
        start = float(d["format"]["start_time"])
    except (ValueError, KeyError, IndexError, TypeError):
        return wanted
    return wanted - (pkt - start)


def copy_compatible(spans: List[Span]) -> Optional[str]:
    """None if the spans can be joined by stream copy, else the reason."""
    sigs = {s.info.stream_signature() for s in spans}
    if len(sigs) > 1:
        return "the clips use different codecs, resolutions or audio layouts"
    return None


def snap_spans_to_keyframes(spans: List[Span], cancel: CancelToken = None) -> List[str]:
    """For stream copy, move each span's start back to the keyframe at or
    before it (so nothing the user wanted is lost). Mutates spans; returns notes."""
    notes = []
    for s in spans:
        if not s.cuts_start:
            continue
        st = s.info.start_time        # keyframe times are the file's own, spans count from its start
        kf = ff.keyframe_at_or_before(s.path, s.start + st, cancel)
        kf = 0.0 if kf is None else max(0.0, kf - st)
        if s.start - kf > 0.01:
            notes.append(f"{s.path.name}: start moved back {s.start - kf:.2f}s to a keyframe "
                         f"({s.start:.2f}s -> {kf:.2f}s) so nothing is lost")
        s.start = kf
    return notes


def mark_picture_ends(spans: List[Span], cancel: CancelToken = None) -> None:
    """For a stream copy of several parts: set shown_end on each part followed by another.

    A copy can only stop a part between packets in decoding order, and with B-frames the last
    packets before the cut show two or three pictures past it. The next part was placed at the cut,
    so at every join those pictures and the next part's first ones had the same times: players
    stuttered or showed them out of order. Now the next part, and the sound, start where this
    part's last picture really ends (a few hundredths of a second later)."""
    for s in spans[:-1]:
        if s.cuts_end:
            st = s.info.start_time
            end = ff.copy_picture_end(s.path, s.start + st if s.cuts_start else None, s.end + st, st, cancel)
            if end is not None and end - st > s.end + EPS:
                s.shown_end = end - st


def render(spans: List[Span], out_path: Path, *, encode: Optional[EncodeSettings], quality: Optional[int],
           audio: AudioPlan, include_video: bool = True, mixed_label: str = "Mixed",
           on_progress: Callable[[Progress], None] = None, cancel: CancelToken = None,
           size_limit: int = None, log: Callable[[str], None] = None,
           normalize_audio: bool = False, tag: str = "") -> RunResult:
    """Write `spans` (joined in order) to out_path, with `tag` as its hidden Trimmer tag.

    encode=None -> stream copy (spans must already be keyframe-snapped and
    stream-compatible; audio mix/volume still works, re-encoding audio only).
    """
    out_path = Path(out_path)
    total = sum(s.length for s in spans)
    first = spans[0].info
    container = out_path.suffix.lower()

    if encode is None:
        return _render_copy(spans, out_path, audio, include_video, mixed_label, total,
                            on_progress, cancel, container, tag)

    args, maps_meta = _encode_inputs_and_filters(spans, encode, audio, include_video, normalize_audio)
    out_args = _track_meta_args(first, maps_meta["out_tracks"], mixed_label) + _container_args(container, tag)
    if encode.mode == "target_size":
        return _two_pass(args, maps_meta, encode, first, total, out_path, out_args, on_progress, cancel, log)

    args += maps_meta["maps"]
    if include_video and first.has_video:
        args += video_codec_args(encode, first, quality=quality, container=container)
        if maps_meta["vf"]:
            args += ["-vf", ",".join(maps_meta["vf"])]
    args += _audio_codec_args(encode, maps_meta, container) + out_args + ["-y", str(out_path)]
    return ff.run_ffmpeg(args, total, on_progress, cancel, size_limit=size_limit, output_path=out_path)


def _container_args(container: str, tag: str = "") -> List[str]:
    a = ["-map_metadata", "-1", "-map_chapters", "-1"] + tag_args(tag)
    if container in (".mp4", ".mov"):
        a += ["-movflags", "+faststart"]
    return a


def _audio_codec_args(encode: EncodeSettings, meta, container: str) -> List[str]:
    if not meta["out_tracks"]:
        return []
    if meta["audio_filtered"] or encode.audio != "copy" or encode.mode == "target_size":
        kbps = audio_bitrate_kbps(encode, default=192)
        return ["-c:a", "aac", "-b:a", f"{kbps}k"]
    if all(can_copy_audio(c, container) for c in meta["src_codecs"]):
        return ["-c:a", "copy"]
    return ["-c:a", "aac", "-b:a", "256k"]


def _drop_preroll(span: Span) -> List[str]:
    """Output options for a stream-copied track of an input seeked with -ss.
    The demuxer lands before the seek point (on the video keyframe), and a
    copied track keeps those earlier packets with negative timestamps,
    hidden behind an MP4 edit list. Players that ignore the edit list then
    play that audio late by up to a keyframe interval. Dropping everything
    before 0 makes the copied audio start at the cut, like the picture."""
    return ["-ss", "0", "-copypriorss", "0"] if span.cuts_start else []


# Puts each sample at its own time: silence where a track starts late or has a hole, and what comes
# before 0 (encoder priming) dropped. Joining with asetpts=PTS-STARTPTS (or mixing, which goes by
# sample counts) moved a track that starts late, and everything after a hole, earlier than its
# picture. Holes and offsets under 10 ms are left alone.
ALIGN_AUDIO = "aresample=async=1:min_hard_comp=0.01:first_pts=0"


def audio_mix_graph(audio: AudioPlan, selected: List[int], labels: Dict[int, str]):
    """The volume changes and the mix for the selected tracks, as filter graph parts.

    labels[t] is where track t comes from: an input stream ("[1:a:0]") or a label already in the
    graph ("[c0]"). Returns (filter parts, the output labels in order, the source track of each
    output; None for the mix). The mix comes first; with keep_originals the mixed tracks are also
    kept on their own after it (split first, as a label can only be used once)."""
    labels = dict(labels)
    parts = []
    for t in selected:
        gain = audio.volumes.get(t, 1.0)
        if abs(gain - 1.0) > 1e-6:
            parts.append(f"{labels[t]}volume={gain:.3f}[g{t}]")
            labels[t] = f"[g{t}]"
    mix = audio.mixed(selected)
    outs: List[str] = []
    out_tracks: List[Optional[int]] = []
    if mix:
        mix_in = []
        for t in mix:
            if audio.keep_originals:
                parts.append(f"{labels[t]}asplit=2[m{t}][k{t}]")
                mix_in.append(f"[m{t}]")
                labels[t] = f"[k{t}]"
            else:
                mix_in.append(labels[t])
        parts.append(f"{''.join(mix_in)}amix=inputs={len(mix)}:normalize=0:duration=longest,"
                     f"alimiter=limit=0.98:latency=1[mixed]")
        outs.append("[mixed]")
        out_tracks.append(None)
    for t in selected:
        if t in mix and not audio.keep_originals:
            continue
        outs.append(labels[t])
        out_tracks.append(t)
    return parts, outs, out_tracks


def exact_audio(ranges: List[tuple], first_input: int, selected: List[int], copyts: bool = False):
    """Audio for a stream copy or smart cut that changes the sound anyway (a mix or a volume
    change): each part (file, start, stop) in seconds from the file's start (stop None = to its
    end) is decoded from exactly its picture's times, every sample put at its own time
    (ALIGN_AUDIO, so a track that starts late keeps its delay), padded to the part's length and
    joined. Copied packets could only be cut to within half a packet, and a mix of them went by
    sample counts, which moved a late track earlier. `copyts`: the command keeps the files' own
    times. Returns (input args, graph parts, {track: label})."""
    args, parts, labels = [], [], {}
    for path, start, stop in ranges:
        if start > EPS:
            args += ["-ss", f"{start:.6f}"]
        if stop is not None:
            args += ["-t", f"{stop - start + 1:.6f}"]   # only a read limit: ffmpeg counts it from each
        args += ["-i", str(path)]                      # track's own first sample (atrim cuts below)
    for t in selected:
        ins = []
        for i, (path, start, stop) in enumerate(ranges):
            chain = ALIGN_AUDIO
            if copyts:
                at = (start if start > EPS else 0.0) + ff.probe(path).start_time
                chain = f"asetpts=PTS-{at:.6f}/TB," + chain
            if stop is not None:
                chain += f",atrim=end={stop - start:.6f},apad=whole_dur={stop - start:.6f}"
            parts.append(f"[{first_input + i}:a:{t}]{chain}[e{i}t{t}]")
            ins.append(f"[e{i}t{t}]")
        if len(ins) > 1:
            parts.append(f"{''.join(ins)}concat=n={len(ins)}:v=0:a=1[j{t}]")
            labels[t] = f"[j{t}]"
        else:
            labels[t] = ins[0]
    return args, parts, labels


def _maps(labels: List[str]) -> List[str]:
    """-map for each label: a graph label as it is, an input stream ("[1:a:0]") without brackets."""
    out = []
    for lbl in labels:
        inner = lbl[1:-1]
        out += ["-map", inner if inner[:1].isdigit() else lbl]
    return out


# How late the picture of a part may start, in seconds, and still be moved to the part's start. Seeking
# lands up to a frame before the first picture; a later one means the part starts in a hole in its
# source's picture (or before the picture starts at all), and it has to stay at its own time.
LATE_PICTURE = 0.1


def _seek_inputs(spans: List[Span], decimals: int = 3) -> List[str]:
    """Each span as an input, seeked with -ss/-t (fast, and frame-accurate when re-encoding)."""
    args = []
    for s in spans:
        if s.cuts_start:
            args += ["-ss", f"{s.start:.{decimals}f}"]
        if s.cuts_end:
            args += ["-t", f"{s.length:.{decimals}f}"]
        args += ["-i", str(s.path)]
    return args


def _join_graph(spans: List[Span], selected: List[int], video: bool) -> List[str]:
    """Filter graph parts that start every input at 0, give them one picture size and one audio
    format, and join them: the picture as [cv], each selected track t as [c<t>]. A clip missing a
    track gets silence there, so the clips that have it keep it."""
    parts = []
    first = spans[0].info
    w, h = first.width, first.height
    sizes_differ = video and any((s.info.width, s.info.height) != (w, h) for s in spans)
    fmt = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    for i, s in enumerate(spans):
        if video:
            # (A picture moved to the start of its part ran ahead of the sound, and on past the
            # part's end: -t counts from the first picture too.)
            chain = f"setpts='PTS-if(lt(STARTT,{LATE_PICTURE}),STARTPTS,0)'"
            if s.cuts_end:
                chain += f",trim=end={s.length:.3f}"
            if sizes_differ:
                chain += (f",scale={w}:{h}:force_original_aspect_ratio=decrease,"
                          f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1")
            parts.append(f"[{i}:v:0]{chain}[v{i}]")
        for t in selected:
            if t < len(s.info.audio):
                # (-t counts from each track's own first sample, so a late track ran on past the
                # part's end and pushed the next part later: cut it at the part's end.)
                end = f",atrim=end={s.length:.6f}" if s.cuts_end else ""
                parts.append(f"[{i}:a:{t}]{ALIGN_AUDIO}{end},{fmt}[a{i}t{t}]")
            else:
                parts.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={s.length:.3f},{fmt}[a{i}t{t}]")
    n = len(spans)
    concat_in = "".join((f"[v{i}]" if video else "") + "".join(f"[a{i}t{t}]" for t in selected)
                        for i in range(n))
    outs = ("[cv]" if video else "") + "".join(f"[c{t}]" for t in selected)
    parts.append(f"{concat_in}concat=n={n}:v={1 if video else 0}:a={len(selected)}{outs}")
    return parts


def _encode_inputs_and_filters(spans: List[Span], encode: EncodeSettings, audio: AudioPlan,
                               include_video: bool, normalize_audio: bool):
    """Inputs, maps and filters for an encode. One span with no audio processing maps streams
    directly (so audio can still be copied); anything else goes through one filter_complex
    that trims, joins and mixes."""
    first = spans[0].info
    args = _seek_inputs(spans)
    selected = audio.selected(_max_track_count(spans))     # missing tracks are filled with silence
    vf = video_filters(encode, first) if include_video else []
    video = include_video and all(s.info.has_video for s in spans)

    if len(spans) == 1 and not audio.needs_filter and not normalize_audio:
        maps = (["-map", "0:v:0"] if video else []) + sum((["-map", f"0:a:{t}"] for t in selected), [])
        maps += _drop_preroll(spans[0])
        if video and spans[0].cuts_end:         # (as in _join_graph: -t counts from the first picture)
            vf = [f"select='if(lt(start_t,{LATE_PICTURE}),1,lt(t,{spans[0].length:.3f}))'"] + vf
        return args, {"maps": maps, "vf": vf, "out_tracks": selected, "audio_filtered": False,
                      "src_codecs": [first.audio[t].codec for t in selected]}

    parts = _join_graph(spans, selected, video)
    aparts, alabels, out_tracks = audio_mix_graph(audio, selected, {t: f"[c{t}]" for t in selected})
    parts += aparts
    maps = []
    if video:
        if vf:
            parts.append(f"[cv]{','.join(vf)}[vout]")
        maps += ["-map", "[vout]" if vf else "[cv]"]
    maps += _maps(alabels)
    args += ["-filter_complex", ";".join(parts)]
    return args, {"maps": maps, "vf": [], "out_tracks": out_tracks, "audio_filtered": True,
                  "src_codecs": []}


def copy_audio_maps(first: MediaInfo, audio: AudioPlan, selected: List[int], container: str,
                    input_index: int = 0):
    """Audio for a stream-copy output: (filter parts, maps, output tracks,
    audio codec args). Tracks are copied untouched unless a mix or volume
    change needs them re-encoded."""
    if not audio.needs_filter:
        maps = sum((["-map", f"{input_index}:a:{t}"] for t in selected), [])
        ok = all(can_copy_audio(first.audio[t].codec, container) for t in selected)
        return [], maps, list(selected), (["-c:a", "copy"] if ok else ["-c:a", "aac", "-b:a", "256k"])
    parts, labels, out_tracks = audio_mix_graph(audio, selected, {t: f"[{input_index}:a:{t}]" for t in selected})
    return parts, _maps(labels), out_tracks, ["-c:a", "aac", "-b:a", "192k"]


def join_maps(encode: EncodeSettings, info: MediaInfo, audio: AudioPlan, selected: List[int], audio_input: int):
    """Filters and maps to encode an exact packet join: input 0 holds its picture, input audio_input
    its sound (0 when it has none). Returns (args, what encode_join needs to know about them)."""
    parts, vmap = [], "0:v:0"
    vf = video_filters(encode, info)
    if vf:
        parts.append(f"[0:v:0]{','.join(vf)}[vout]")
        vmap = "[vout]"
    aparts, alabels, out_tracks = ([], [], []) if not audio_input else \
        audio_mix_graph(audio, selected, {t: f"[{audio_input}:a:{t}]" for t in selected})
    parts += aparts
    return (["-filter_complex", ";".join(parts)] if parts else []), {
        "maps": ["-map", vmap] + _maps(alabels), "vf": [], "out_tracks": out_tracks,
        "audio_filtered": bool(aparts), "src_codecs": [info.audio[t].codec for t in selected]}


def encode_join(args: List[str], meta: dict, out_path: Path, *, encode: EncodeSettings, info: MediaInfo,
                quality: Optional[int], total: float, out_args: List[str],
                on_progress: Callable[[Progress], None] = None, cancel: CancelToken = None,
                size_limit: int = None, log: Callable[[str], None] = None) -> RunResult:
    """Encode an exact packet join to out_path: `args` are its inputs and join_maps' filters, `meta`
    the rest of join_maps' answer, out_args what goes just before the output file."""
    container = Path(out_path).suffix.lower()
    out_args = _track_meta_args(info, meta["out_tracks"], "Mixed") + out_args
    if encode.mode == "target_size":
        return _two_pass(args, meta, encode, info, total, out_path, out_args, on_progress, cancel, log)
    args = args + meta["maps"]
    args += video_codec_args(encode, info, quality=quality if quality is not None else 18, container=container)
    args += _audio_codec_args(encode, meta, container) + out_args + ["-y", str(out_path)]
    return ff.run_ffmpeg(args, total, on_progress, cancel, size_limit=size_limit, output_path=out_path)


def _render_copy(spans, out_path, audio: AudioPlan, include_video, mixed_label, total,
                 on_progress, cancel, container, tag: str = "") -> RunResult:
    first = spans[0].info
    n_avail = _common_track_count(spans)
    selected = audio.selected(n_avail)
    video = include_video and first.has_video
    with tempfile.TemporaryDirectory(prefix="trimmer_copy_") as td:
        if len(spans) == 1 and not spans[0].cuts_start:
            s = spans[0]
            args = []
            if s.cuts_end:
                args += ["-t", f"{s.length:.6f}"]
            args += ["-i", str(s.path)]
        else:
            # Starts are cut with the concat demuxer's in-points even for one
            # span: an input -ss can land a whole keyframe interval early (in
            # MKV with B-frames ffmpeg seeks ~0.13 s before the time given).
            args = ["-f", "concat", "-safe", "0", "-i", str(_ffconcat(spans, Path(td)))]
            if selected and not audio.needs_filter:
                # The concat demuxer also passes the audio from before each
                # in-point, so the sound fell further behind at every join; each
                # part's audio is cut separately instead. -copyts keeps that
                # unused early audio from shifting the picture.
                # (cut_audio_copy takes the file's own times, which needn't start at 0.)
                st = [s.info.start_time for s in spans]
                lead = []
                alist = cut_audio_copy([(s.path, s.start + t, s.stop + t if s.cuts_end else None)
                                        for s, t in zip(spans, st)], Path(td), cancel, lead_out=lead)
                shift = ["-itsoffset", f"{lead[0]:.6f}"] if lead and abs(lead[0]) > 0.0005 else []
                args = ["-copyts"] + args + shift + ["-f", "concat", "-safe", "0", "-i", str(alist)]

        maps = ["-map", "0:v:0"] if video else []
        if selected and audio.needs_filter:
            # Re-encoded anyway: cut exactly instead of by whole packets.
            concat = len(spans) > 1 or spans[0].cuts_start
            if concat:
                args = ["-copyts"] + args
            a_args, aparts, alabels = exact_audio([(s.path, s.start, s.stop if s.cuts_end else None) for s in spans],
                                                  1, selected, copyts=concat)
            mparts, mlabels, out_tracks = audio_mix_graph(audio, selected, alabels)
            args += a_args
            parts, amaps, acodec = aparts + mparts, _maps(mlabels), ["-c:a", "aac", "-b:a", "192k"]
        else:
            a_in = 1 if (len(spans) > 1 or spans[0].cuts_start) and selected else 0
            parts, amaps, out_tracks, acodec = copy_audio_maps(first, audio, selected, container, input_index=a_in)
        if parts:
            args += ["-filter_complex", ";".join(parts)]
        maps += amaps
        codec = (["-c:v", "copy"] if video else []) + acodec
        args += maps + codec + _track_meta_args(first, out_tracks, mixed_label)
        args += ["-avoid_negative_ts", "make_zero"] + _container_args(container, tag) + ["-y", str(out_path)]
        return ff.run_ffmpeg(args, total, on_progress, cancel, output_path=out_path)


def _two_pass(args: List[str], meta: dict, encode: EncodeSettings, info: MediaInfo, total: float, out_path: Path,
              out_args: List[str], on_progress, cancel, log) -> RunResult:
    """Encode to a target file size: `args` are the inputs and filters, `meta` their maps and what
    they carry (see _encode_inputs_and_filters), out_args what goes just before the output file."""
    container = Path(out_path).suffix.lower()
    n_audio = len(meta["out_tracks"])
    audio_kbps = audio_bitrate_kbps(encode, default=128) * n_audio
    vkbps = target_video_bitrate(encode, total, audio_kbps)
    if log:
        log(f"Target {encode.target_size_mb:g} MB over {total:.1f}s: video {vkbps} kbps, "
            f"audio {audio_kbps} kbps total")
    enc_args = _audio_codec_args(encode, meta, container)
    if encode.audio == "copy" and n_audio:
        enc_args = ["-c:a", "aac", "-b:a", "128k"]
    two_pass = encode.encoder_name in ("libx264", "libx265")
    vf = ["-vf", ",".join(meta["vf"])] if meta["vf"] else []
    # Both passes must see the same frames. Left to itself ffmpeg passes
    # frames straight through to the null output of pass 1 but evens them
    # out to a constant rate for an MP4, and x265 then stops on a stats
    # file with the wrong frame count.
    if two_pass:
        vf += ["-fps_mode", "cfr" if container in (".mp4", ".mov") else "vfr"]

    def half(p):
        return (lambda pr: on_progress(Progress(
            None if pr.fraction is None else (pr.fraction / 2 + (0.5 if p == 2 else 0)),
            pr.out_time, pr.size, pr.speed, None))) if on_progress else None

    with tempfile.TemporaryDirectory(prefix="trimmer_2pass_") as td:
        if two_pass:
            # Run inside the temp folder with a bare relative stats name, so
            # x265's ':'-separated params never see a Windows drive letter.
            # Pass 1 maps the same streams as pass 2 (a filter graph with
            # unmapped outputs is an error); the audio work is thrown away.
            p1 = args + meta["maps"] + video_codec_args(encode, info, bitrate_kbps=vkbps, pass_no=1,
                                                        passlog="pass", container=container)
            p1 += vf + (["-c:a", "aac", "-b:a", "64k"] if n_audio else []) + ["-f", "null", "-"]
            r = ff.run_ffmpeg(p1, total, half(1), cancel, cwd=td)
            if not r.ok:
                return r
        p2 = args + meta["maps"] + video_codec_args(
            encode, info, bitrate_kbps=vkbps, pass_no=2 if two_pass else None,
            passlog="pass", container=container) + vf + enc_args
        p2 += out_args + ["-y", str(Path(out_path).resolve())]
        return ff.run_ffmpeg(p2, total, half(2) if two_pass else on_progress, cancel,
                             output_path=Path(out_path).resolve(), cwd=td)


def rip_extension(track, fmt: str) -> str:
    """The file extension an audio rip of `track` in format `fmt` gets."""
    if fmt == "copy":
        return _COPY_EXT.get(track.codec, ".mka")
    return {"wav": ".wav", "flac": ".flac", "mp3": ".mp3"}.get(fmt, ".m4a")


def rip_audio(spans: List[Span], track: int, fmt: str, out_base: Path,
              on_progress=None, cancel: CancelToken = None, tag: str = "") -> (RunResult, Path):
    """Extract one audio track (over the given spans) to its own file.
    Returns (result, actual output path)."""
    first = spans[0].info
    tr = first.audio[track]
    total = sum(s.length for s in spans)
    multi = len(spans) > 1
    if fmt == "copy":
        # A copied FLAC stream keeps the source's STREAMINFO (its total length), so the .flac
        # would claim the whole source's duration. Encoding FLAC again is lossless and exact.
        codec = ["-c:a", "flac"] if tr.codec == "flac" else ["-c:a", "copy"]
    elif fmt == "wav":
        codec = ["-c:a", "pcm_s16le"]
    elif fmt == "flac":
        codec = ["-c:a", "flac"]
    elif fmt == "mp3":
        codec = ["-c:a", "libmp3lame", "-b:a", "320k"]
    else:
        codec = ["-c:a", "aac", "-b:a", "256k"]
    ext = rip_extension(tr, fmt)
    out_path = Path(str(out_base) + ext)
    inputs = _seek_inputs(spans, decimals=6)
    if multi:
        # Several parts: join with the concat filter (sample-exact; the
        # concat demuxer would let in extra audio before each in-point).
        graph = "".join(f"[{i}:a:{track}]" for i in range(len(spans))) + f"concat=n={len(spans)}:v=0:a=1[a]"
        args = inputs + ["-filter_complex", graph, "-map", "[a]"]
    else:
        args = inputs + ["-map", f"0:a:{track}"] + _drop_preroll(spans[0])
    args += ["-vn"] + codec + ["-map_metadata", "-1"] + tag_args(tag)
    if tr.title:
        # The file's title, plus the track's own name (MKV/MKA keep it in the stream title,
        # MP4/M4A in handler_name), so players and Trimmer show "Mic" rather than nothing.
        args += ["-metadata", f"title={tr.title}",
                 "-metadata:s:a:0", f"title={tr.title}", "-metadata:s:a:0", f"handler_name={tr.title}"]
    if ext in (".m4a",):
        args += ["-movflags", "+faststart"]
    args += ["-y", str(out_path)]
    return ff.run_ffmpeg(args, total, on_progress, cancel, output_path=out_path), out_path


class WrongLength(str):
    """verify_output's answer when an output's length is off: the reason, as for any other problem,
    and both lengths (`got`, `expected`), so a short output can be told apart."""

    def __new__(cls, got: float, expected: float):
        self = super().__new__(cls, f"output is {got:.1f}s long but {expected:.1f}s was expected")
        self.got, self.expected = got, expected
        return self


def length_tolerance(expected: float) -> float:
    """How far an output's length may be from the expected length and still pass the check: 1 s,
    or 0.2% past 8 minutes (1.2 s on 10 minutes, 3.6 s on 30). Copied audio can only be cut between
    packets and containers round lengths a little differently, but footage that goes missing is
    far more than that. (It used to be 2%: 12 s on a 10-minute clip.)"""
    return max(1.0, expected * 0.002)


def verify_output(path: Path, expected_duration: float, expect_video: bool = True,
                  n_audio: int = None) -> Optional[str]:
    """None if the output looks complete, else a reason. Used before any
    original is deleted."""
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return "output file is missing or empty"
    try:
        info = ff.probe(path, use_cache=False)
    except ff.FFmpegError as e:
        return f"output can't be read back: {e}"
    if expect_video and not info.has_video:
        return "output has no video stream"
    if n_audio is not None and len(info.audio) != n_audio:
        hint = " (the original's sound may stop before the part kept)" if not info.audio else ""
        return f"output has {len(info.audio)} audio track(s), expected {n_audio}{hint}"
    if expected_duration > 0 and abs(info.duration - expected_duration) > length_tolerance(expected_duration):
        return WrongLength(info.duration, expected_duration)
    return None
