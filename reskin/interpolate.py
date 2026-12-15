"""Generate a verified 48 fps delivery from a reviewed 24 fps master."""
from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from reskin import rife
from reskin.common import FFMPEG, FPS, color_args, log, packet_times, probe, run, sha, video_info, write

OUTPUT_FPS = 2 * FPS


def cadence(frames, cuts=()):
    """Find short repeated pictures in motion. Keep longer holds and step across hard cuts."""
    import numpy as np

    boundaries = set(c for c in cuts if c is not None)
    still, motion = set(), [0.]
    for i, (a, b) in enumerate(zip(frames, frames[1:]), 1):
        diff = np.abs(b.astype(np.int16) - a)
        change = float(diff.mean())
        motion.append(change)
        if change > 24:
            hist = [np.bincount(f.ravel() // 16, minlength=16) for f in (a, b)]
            if change > 48 or abs(hist[1] - hist[0]).sum() > .9 * a.size:
                boundaries.add(i)
        if change < .48 and diff.reshape(18, 6, 24, 8).mean((1, 3)).max() < 4:
            still.add(i)
    i, n = 0, len(frames)
    while i < n - 1:
        j = i + 1
        while j < n and j in still and j not in boundaries:
            j += 1
        if j - i > 1 and not (j < n and j - i <= 4 and j not in boundaries and
                              i not in boundaries and motion[i] > .75 and motion[j] > .75):
            yield i, j-1, "hold"
            i = j-1
        if j == n:
            break
        yield i, j, "cut" if j in boundaries else "flow"
        i = j


def preview(source):
    import numpy as np

    data = run([FFMPEG, "-v", "error", "-xerror", "-threads", "3", "-i", source, "-an",
                "-filter_threads", "2", "-vf", "scale=192:108:flags=area", "-pix_fmt", "gray",
                "-fps_mode", "passthrough", "-f", "rawvideo", "-"], binary=True)
    return np.frombuffer(data, np.uint8).reshape(-1, 108, 192)


def synthesize(reader, writer, model, size, intervals):
    def frame():
        data = reader.read(size)
        if len(data) != size:
            raise ValueError("incomplete video frame during interpolation")
        return data

    first, left = frame(), None
    for a, b, kind in intervals:
        if kind != "flow":
            for _ in range(b-a):
                writer.write(first)
                writer.write(first)
                first = frame()
            left = None
            continue
        writer.write(first)
        if left is None:
            left = model.prepare(first)
        for _ in range(b-a):
            first = frame()
        right = model.prepare(first)
        length = 2 * (b-a)
        for step in range(1, length):
            writer.write(model.predict(left, right, step / length))
        left = right
    writer.write(first)
    writer.write(first)
    if reader.read(1):
        raise ValueError("input longer than planned")


def encode(source, path, streams, intervals, model):
    video = next(s for s in streams["streams"] if s["codec_type"] == "video")
    w, h = video["width"], video["height"]
    model.configure(w, h, video.get("color_space"), video.get("color_range") == "pc")
    flags = dict(creationflags=0x08000000 if os.name == "nt" else 0)
    colors = color_args(streams)
    params = ":".join(f"{key.removeprefix('-').replace('color_range', 'range')}={value}"
                      for key, value in zip(colors[::2], colors[1::2]))
    decode = [FFMPEG, "-v", "error", "-nostdin", "-xerror", "-threads", "3", "-i", source,
              "-an", "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"]
    output = [FFMPEG, "-v", "error", "-nostdin", "-xerror", "-f", "rawvideo", "-s", f"{w}x{h}",
              "-pix_fmt", "yuv420p", "-framerate", str(OUTPUT_FPS), "-i", "-", "-i", source,
              "-map", "0:v:0", "-map", "1:a?", "-c:a", "copy", "-c:v", "libx264", "-profile:v", "high",
              "-preset", "fast", "-crf", "15", "-threads:v", "8", "-movflags", "+faststart",
              *(["-vf", "setparams=" + params] if params else []), *colors, path]
    with subprocess.Popen(decode, stdout=subprocess.PIPE, **flags) as reader, \
            subprocess.Popen(output, stdin=subprocess.PIPE, **flags) as writer:
        try:
            synthesize(reader.stdout, writer.stdin, model, w*h*3//2, intervals)
            writer.stdin.close()
            if reader.wait() or writer.wait():
                raise RuntimeError("FFmpeg failed during frame interpolation")
        finally:
            if reader.poll() is None:
                reader.kill()
            if writer.poll() is None:
                writer.kill()


def audio_hash(path):
    return run([FFMPEG, "-v", "error", "-i", path, "-map", "0:a", "-c", "copy",
                "-f", "streamhash", "-hash", "sha256", "-"]).strip()


def verify(source, path, frames):
    streams = probe(path)
    info = video_info(path, streams)
    original = probe(source)
    before = video_info(source, original)
    picture = next(s for s in streams["streams"] if s["codec_type"] == "video")
    if (any(before[k] != info[k] for k in ("width", "height", "audio_tracks")) or
            picture.get("pix_fmt") != "yuv420p" or picture.get("profile") != "High" or
            info["fps"] != OUTPUT_FPS or info["frames"] != frames * 2 or info["codec"] != "h264" or
            abs(info["duration"] - before["duration"]) > .0011 or color_args(streams) != color_args(original)):
        raise ValueError("48 fps output format, duration, frame count or colour metadata mismatch")
    pts = packet_times(path)
    if len(pts) != frames * 2 or any(abs(t - i / OUTPUT_FPS) > .0011 for i, t in enumerate(pts)):
        raise ValueError("irregular 48 fps presentation clock")
    if before["audio"] and audio_hash(source) != audio_hash(path):
        raise ValueError("audio streams changed during interpolation")
    audio = [[s for s in data["streams"] if s["codec_type"] == "audio"] for data in (original, streams)]
    for a, b in zip(*audio):
        if any(abs(float(a.get(key, 0)) - float(b.get(key, 0))) > .002 for key in ("start_time", "duration")):
            raise ValueError("audio timing changed during interpolation")
    run([FFMPEG, "-v", "error", "-xerror", "-threads", "4", "-i", path, "-map", "0:v:0",
         "-map", "0:a?", "-f", "null", "-"])
    return info


def check_motion(before, after, plan):
    """Check that retained pictures stay in place and known cuts have no blended frame."""
    import numpy as np

    if len(after) != 2 * len(before):
        raise ValueError("decoded 48 fps frame count mismatch")
    peak = 0.
    for i, j, kind in plan:
        if kind == "cut" and np.abs(after[2*i].astype(float) - after[2*i+1]).mean() > 3:
            raise ValueError(f"interpolation crossed the cut at frame {j}")
        peak = max(peak, float(np.abs(before[i].astype(float) - after[2*i]).mean()))
    peak = max(peak, float(np.abs(before[-1].astype(float) - after[-2]).mean()))
    if peak > 4:
        raise ValueError(f"48 fps picture alignment or luminance mismatch: {peak:.2f}")
    return peak


def convert(source, output, *, cuts=(), model=None, thumbnails=None):
    source, output = Path(source), Path(output)
    if output.exists():
        raise FileExistsError(output)
    checksum = sha(source)
    streams = probe(source)
    info = video_info(source, streams)
    times = packet_times(source)
    if (info["fps"] != FPS or len(times) != info["frames"] or
            any(abs(t - i / FPS) > .0011 for i, t in enumerate(times))):
        raise ValueError("expected a constant 24 fps master")
    frames = preview(source) if thumbnails is None else thumbnails
    if len(frames) != info["frames"]:
        raise ValueError("source did not decode to the expected length")
    plan = list(cadence(frames, cuts))
    output.parent.mkdir(exist_ok=True, parents=True)
    model = model or rife.Rife()
    with TemporaryDirectory(dir=output.parent) as td:
        path = Path(td) / "48fps.mp4"
        encode(source, path, streams, plan, model)
        result = verify(source, path, len(frames))
        result["max_anchor_error"] = check_motion(frames, preview(path), plan)
        if sha(source) != checksum:
            raise ValueError("24 fps master changed during interpolation")
        result.update(model=f"RIFE {rife.MODEL}", source=str(source), source_sha256=checksum,
                      sha256=sha(path), cuts=[j for i, j, k in plan if k == "cut"],
                      inserted=sum(2*(j-i)-1 for i, j, k in plan if k == "flow"),
                      repeated_retimed=sum(j-i-1 for i, j, k in plan if k == "flow"))
        path.rename(output)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cut", type=int, action="append", default=[])
    args = parser.parse_args()
    report = convert(args.source, args.output, cuts=args.cut)
    write(args.output.with_suffix(".48fps.json"), report)
    log(str(report))
