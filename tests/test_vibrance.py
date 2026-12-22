"""Vibrance boost (Settings > Features): the filter chain, encodes and merges with it, the
feature switch, the compression form's slider and the before/after preview."""

import json
import subprocess

from tests import fixtures as fx
from tests.fixtures import ctx, fresh, opts
from trimmer.core import ffmpeg as ff
from trimmer.core import peek
from trimmer.core.encode import EncodeSettings, quality_label, video_filters
from trimmer.core.ffmpeg import MediaInfo
from trimmer.core.jobs import ClipJob, MergeJob, run_job
from trimmer.core.settings import AppSettings


def muted_clip(folder, name="Muted.mp4", seconds=4):
    """Soft, dull colours (what vibrance is for), tagged BT.709 like an OBS recording."""
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    if not p.exists():
        subprocess.run([ff.ffmpeg_bin(), "-v", "error", "-y", "-f", "lavfi", "-i",
                        "gradients=s=1280x720:r=30:c0=0x806a5a:c1=0x5a7a8a:c2=0x6a8a5a:c3=0x8a5a7a:"
                        f"nb_colors=4:speed=0.02:d={seconds}",
                        "-f", "lavfi", "-i", f"sine=f=440:d={seconds}",
                        "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=range=tv:"
                        "colorspace=bt709:color_primaries=bt709:color_trc=bt709",      # (2026 builds go by the pictures')
                        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                        "-c:v", "libx264", "-crf", "14", "-preset", "veryfast", "-g", "30",
                        "-c:a", "aac", "-shortest", str(p)], check=True, stdin=subprocess.DEVNULL)
    return p


def stats(path):
    """Average saturation and brightness over the whole video (ffmpeg's signalstats)."""
    out = subprocess.run([ff.ffmpeg_bin(), "-v", "error", "-i", str(path), "-vf",
                          "signalstats,metadata=print:file=-", "-an", "-f", "null", "-"],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
    sat = [float(line.split("=")[1]) for line in out.splitlines() if "lavfi.signalstats.SATAVG=" in line]
    lum = [float(line.split("=")[1]) for line in out.splitlines() if "lavfi.signalstats.YAVG=" in line]
    return sum(sat) / len(sat), sum(lum) / len(lum)


def psnr(a, b) -> float:
    err = subprocess.run([ff.ffmpeg_bin(), "-i", str(a), "-i", str(b), "-lavfi", "[0:v][1:v]psnr", "-f", "null", "-"],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL).stderr
    return float(err.rsplit("average:", 1)[1].split()[0])


def colour_tags(path):
    out = subprocess.run([ff.ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=pix_fmt,color_space,color_range,color_primaries,color_transfer:format_tags=comment",
                          "-of", "json", str(path)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    data = json.loads(out.stdout)
    s = data["streams"][0]
    s["comment"] = data.get("format", {}).get("tags", {}).get("comment", "")
    return s


def compress(src, out, **kw):
    enc = EncodeSettings(**{"preset": "ultrafast", "codec": "h264", "quality": 18, **kw}).to_dict()
    c, logs = ctx()
    r = run_job(ClipJob(str(src), compress=True, encode=enc, options=opts(out)), c)
    assert r.status == "done", logs
    return next(out.glob("*.mp4")), logs


def info(**kw):
    i = MediaInfo(path="x.mp4", has_video=True, width=1920, height=1080, pix_fmt="yuv420p")
    for k, v in kw.items():
        setattr(i, k, v)
    return i


def test_settings_and_filter_chain():
    assert EncodeSettings.from_dict({}).vibrance == 0                     # old settings files: off
    assert EncodeSettings.from_dict({"vibrance": 250}).vibrance == 100
    assert EncodeSettings.from_dict({"vibrance": -5}).vibrance == 0
    assert EncodeSettings.from_dict({"vibrance": "x"}).vibrance == 0
    assert EncodeSettings.from_dict({"vibrance": 40.4}).vibrance == 40
    assert video_filters(EncodeSettings(), info()) == []                  # off: nothing changes

    f = video_filters(EncodeSettings(vibrance=40, max_height=720), info(color_space="bt709"))
    assert f[0].startswith("scale=-2:720")                               # smaller first, then boost
    assert "scale=in_color_matrix=bt709:in_range=tv" in f and "format=gbrp" in f
    assert "vibrance=intensity=0.4" in f and "scale=out_color_matrix=bt709:out_range=tv" in f
    assert f[-2] == "format=yuv420p" and f[-1].startswith("setparams=range=tv:colorspace=bt709")

    # Untagged: HD is read as BT.709, SD as BT.601; full range stays full range.
    assert "scale=in_color_matrix=bt601:in_range=tv" in video_filters(EncodeSettings(vibrance=10),
                                                                     info(height=480, width=854))
    f = video_filters(EncodeSettings(vibrance=10), info(pix_fmt="yuvj420p"))
    assert "scale=in_color_matrix=bt709:in_range=pc" in f and "format=yuvj420p" in f

    # 10-bit keeps 10-bit precision through RGB and ends in the encoder's own format.
    f = video_filters(EncodeSettings(vibrance=50, codec="h265", ten_bit=True), info())
    assert "format=gbrp10le" in f and f[-2] == "format=yuv420p10le"
    f = video_filters(EncodeSettings(vibrance=50, codec="h265", encoder="nvenc", ten_bit=True), info())
    assert f[-2] == "format=p010le"
    # Lossless keeps the source's format (and never asks the encoder for RGB).
    f = video_filters(EncodeSettings(vibrance=50, mode="lossless"), info(pix_fmt="yuv444p"))
    assert f[-2] == "format=yuv444p"
    # Odd tags aren't passed to setparams, so they can't fail an encode.
    f = video_filters(EncodeSettings(vibrance=50), info(color_space="bt709", color_transfer="made-up"))
    assert "made-up" not in f[-1]

    # Keeping the original when it's smaller would drop the boost, so it doesn't apply.
    assert EncodeSettings(revert_if_larger=True).keeps_original_if_larger
    assert not EncodeSettings(revert_if_larger=True, vibrance=30).keeps_original_if_larger
    assert quality_label(EncodeSettings(vibrance=30), 23) == " (LOSSY), (CRF23, H265, medium, vibrance +30%)"
    assert quality_label(EncodeSettings(mode="lossless", codec="h264", vibrance=30), 0) == \
        " (LOSSLESS) (vibrance +30%)"


def test_feature_switch_strips_vibrance_from_new_jobs():
    s = AppSettings()
    assert not s.vibrance                                                 # off by default
    enc = EncodeSettings(vibrance=45).to_dict()
    assert s.for_job(enc)["vibrance"] == 0 and enc["vibrance"] == 45     # the preset keeps it
    s.vibrance = True
    assert s.for_job(enc)["vibrance"] == 45


def test_compress_with_vibrance(work):
    src = muted_clip(work / "vibrance")
    plain, _ = compress(src, fresh(work, "out_vib_plain"))
    boosted, logs = compress(src, fresh(work, "out_vib_60"), vibrance=60, revert_if_larger=True)
    sat0, lum0 = stats(plain)
    sat1, lum1 = stats(boosted)
    assert sat1 > sat0 * 1.25, (sat0, sat1)                               # clearly more colourful
    assert abs(lum1 - lum0) < 3, (lum0, lum1)                             # not brighter or darker
    assert "vibrance +60%" in boosted.name, boosted.name
    t = colour_tags(boosted)
    assert (t["pix_fmt"], t["color_space"], t["color_range"], t["color_primaries"], t["color_transfer"]) == \
        ("yuv420p", "bt709", "tv", "bt709", "bt709"), t
    assert "vibrance +60%" in t["comment"], t["comment"]
    assert not any("larger than" in line for line in logs)               # never swapped for the original

    # The trip through RGB and back must not shift colours (ffmpeg's default would use BT.601
    # on this BT.709 video): a 1% boost looks the same as no boost.
    faint, _ = compress(src, fresh(work, "out_vib_1"), vibrance=1)
    assert psnr(faint, plain) > 40


def test_ten_bit_and_trimmed_vibrance(work):
    src = muted_clip(work / "vibrance")
    out = fresh(work, "out_vib_10bit")
    enc = EncodeSettings(codec="h265", quality=28, preset="ultrafast", ten_bit=True, vibrance=50).to_dict()
    c, logs = ctx()
    r = run_job(ClipJob(str(src), segments=[(1.0, 3.0)], compress=True, encode=enc, options=opts(out)), c)
    assert r.status == "done", logs
    f = next(out.glob("*.mp4"))
    assert colour_tags(f)["pix_fmt"] == "yuv420p10le"
    assert abs(ff.probe(f, use_cache=False).duration - 2.0) < 0.2


def test_merge_with_vibrance(work):
    clips = fx.shared_replays(work / "shared")
    out = fresh(work, "out_vib_merge")
    enc = EncodeSettings(codec="h264", quality=28, preset="ultrafast", vibrance=50).to_dict()
    c, logs = ctx()
    r = run_job(MergeJob([str(p) for p in clips[:4]], compress=True, encode=enc, options=opts(out)), c)
    assert r.status == "done", logs
    f = next(out.glob("Merged*.mp4"))
    assert "vibrance +50%" in f.name and "vibrance +50%" in colour_tags(f)["comment"]
    assert abs(ff.probe(f, use_cache=False).duration - 48.0) < 0.3


def test_preview_stills(work):
    src = muted_clip(work / "vibrance")
    i = ff.probe(src)
    still = peek.still_rgb(src, i, 1.0, 180)
    assert still and still[:4] == b"\x89PNG"
    p = work / "vibrance" / "still.png"
    p.write_bytes(still)
    boosted = peek.with_vibrance(p, 80)
    assert boosted and boosted[:4] == b"\x89PNG" and boosted != still


def test_preset_tooltip_follows_the_feature_switch():
    from trimmer.core.describe import preset_summary
    p = EncodeSettings(codec="h264", quality=20, vibrance=40, revert_if_larger=True).to_dict()
    on, off = preset_summary(p), preset_summary(p, vibrance_on=False)
    assert "vibrance +40%" in on and "keep original" not in on      # doesn't apply with vibrance
    assert "vibrance off (Settings > Features)" in off and "+40%" not in off and "keep original if larger" in off
