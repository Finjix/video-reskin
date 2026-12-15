"""Detect local palette flicker and restore matching background in registered element edits.

Measure changes of the edit-minus-source residual, not motion of the actors. Work in small
neighbourhoods with an absolute threshold so a busy river cannot hide a flickering floor.
"""
from __future__ import annotations

import os
import subprocess
from contextlib import contextmanager, ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from reskin.common import DELIVERY_CODEC, FFMPEG, FPS, color_args, probe, read, sha, video_info, write

VERSION = 1
RESTORE_VERSION = 4
PATCH = 9
MIN_PIXELS = 32
IDENTIFIER = "surface-flicker"


def _max_channel(image):
    import cv2 as cv
    a, b, c = cv.split(image)
    return cv.max(a, cv.max(b, c))


def _span(image, n):
    import cv2 as cv
    import numpy as np
    kernel = np.ones((n, n), np.uint8)
    return _max_channel(cv.dilate(image, kernel) - cv.erode(image, kernel))


def canvas(width, height):
    scale = min(1., 480 / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def sample(source, edit):
    """The inputs share the same clock, framing and analysis size. Skip texture and changed objects."""
    import cv2 as cv
    valid = ((_span(source, 5) <= 7) & (_span(edit, 3) <= 20)
             & (_max_channel(cv.absdiff(source, edit)) < 26))
    s, e = (cv.blur(frame, (3, 3)) for frame in (source, edit))
    return s, cv.addWeighted(e, 1., s, -1., 128), valid


def changes(previous, current):
    """Local support for one-frame steps, including hue changes at similar luminance."""
    import cv2 as cv
    import numpy as np
    s0, d0, q0 = previous
    s1, d1, q1 = current
    stable = q0 & q1 & (_max_channel(cv.absdiff(s0, s1)) <= 3)
    luma = cv.absdiff(cv.cvtColor(d0, cv.COLOR_BGR2GRAY), cv.cvtColor(d1, cv.COLOR_BGR2GRAY))
    delta = _max_channel(cv.absdiff(d0, d1))
    changed = stable & ((luma >= 5) | (delta >= 7))
    # Never reflect a small change at a frame boundary into a larger defect.
    density = cv.boxFilter(changed.astype(np.uint8), cv.CV_16U, (PATCH, PATCH),
                           normalize=False, borderType=cv.BORDER_CONSTANT)
    _, peak, _, (x, y) = cv.minMaxLoc(density)
    return int(peak), x, y, changed & (density >= MIN_PIXELS // 2)


@contextmanager
def _capture(path):
    import cv2 as cv
    cap = cv.VideoCapture(str(path))
    try:
        if not cap.isOpened() or abs(cap.get(cv.CAP_PROP_FPS) - FPS) > .001:
            raise ValueError(f"expected a readable {FPS} fps clip: {path}")
        yield cap
    finally:
        cap.release()


@contextmanager
def pairs(reference, candidate):
    """Decode in presentation order. Never compare unaligned native-FPS frames."""
    import cv2 as cv
    with _capture(reference) as a, _capture(candidate) as b:
        keys = cv.CAP_PROP_FRAME_WIDTH, cv.CAP_PROP_FRAME_HEIGHT, cv.CAP_PROP_FRAME_COUNT
        width, height, count = (int(a.get(k)) for k in keys)
        if (width, height, count) != tuple(int(b.get(k)) for k in keys) or count < 1:
            raise ValueError("surface check needs a source with the same canvas and frame count")
        size = canvas(width, height)

        def frames():
            for t in range(count):
                ok, image = a.read()
                good, edited = b.read()
                if not ok or not good:
                    raise ValueError(f"surface check could not decode frame {t}")
                yield (t, cv.resize(image, size, interpolation=cv.INTER_AREA),
                       cv.resize(edited, size, interpolation=cv.INTER_AREA))
        yield frames()


def _evidence(before, after, frame, x, y):
    import cv2 as cv
    import numpy as np
    images = []
    for tick, pair in ((frame-1, before), (frame, after)):
        if pair is None:
            continue
        h, w = pair[0].shape[:2]
        x0, y0 = max(0, min(x-65, w-130)), max(0, min(y-44, h-88))
        tile = np.hstack([a[y0:y0+88, x0:x0+130] for a in pair])
        tile = cv.resize(tile, None, fx=2, fy=2, interpolation=cv.INTER_NEAREST)
        for offset, name in ((0, "Source"), (tile.shape[1]//2, "Edit")):
            l, t = 2*(x-x0)+offset, 2*(y-y0)
            cv.rectangle(tile, (l-11, t-11), (l+11, t+11), (35, 225, 250), 1)
            cv.putText(tile, f"{name}  #{tick}", (offset+5, 17), 0, .45, (0, 0, 0), 3)
            cv.putText(tile, f"{name}  #{tick}", (offset+5, 17), 0, .45, (255, 255, 255), 1)
        images.append(tile)
    return np.vstack(images)


def scan(reference, candidate, folder):
    """Inspect every adjacent pair. Keep exact offending ticks, location and source colours."""
    import cv2 as cv
    import numpy as np
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    samples, blocked = [], []
    histogram = np.zeros(32**3, np.int64)
    last = prev = None
    peak = -1
    with pairs(reference, candidate) as frames:
        for t, src, edit in frames:
            current = sample(src, edit)
            score, x, y = 0, 0, 0
            if prev is not None:
                score, x, y, hits = changes(prev, current)
                if score >= MIN_PIXELS:
                    if not blocked or blocked[-1][1] != t:
                        blocked.append([t, t + 1])
                    else:
                        blocked[-1][1] += 1
                    codes = _index(current[0][hits])
                    np.add.at(histogram, codes, 1)
            if score > peak or t == 1 and peak == 0:
                peak, worst = score, t
                picture = _evidence(last, (src, edit), t, x, y)
            samples.append([t, score, x, y])
            prev, last = current, (src, edit)
    crop = folder / f"surface-{worst:05d}.png"
    cv.imencode(".png", picture)[1].tofile(crop)
    result = {"id": IDENTIFIER, "kind": "surface", "worst_frame": worst, "crop": str(crop),
              "blocked": blocked, "peak_pixels": peak, "frames": len(samples),
              "next": ("Compare the native take and source. Select a better take or retry the affected segment. "
                       "Recheck the actual encode." if blocked else "Inspect the worst frame pair.")}
    write(folder / "surface.json", {**result, "version": VERSION, "reference_sha256": sha(Path(reference)),
          "sha256": sha(Path(candidate)), "canvas": list(src.shape[1::-1]), "patch": PATCH,
          "min_pixels": MIN_PIXELS, "samples": samples, "palette": np.flatnonzero(histogram).tolist()})
    return result


def _index(pixels):
    """Five-bit per channel bins for the source colours under detected seams."""
    import numpy as np
    b, g, r = np.moveaxis(pixels.astype(np.uint16) >> 3, -1, 0)
    return (b << 10) + (g << 5) + r


def _lookup(bins):
    import numpy as np
    palette = np.zeros((32, 32, 32), bool)
    for i in bins:
        b, g, r = i >> 10, (i >> 5) & 31, i & 31
        palette[max(0,b-2):b+3, max(0,g-2):g+3, max(0,r-2):r+3] = True
    return palette.ravel()


def _focus(samples, t, shape):
    """Soft spatial and temporal falloff around residuals on the first encoded trial."""
    import cv2 as cv
    import numpy as np

    focus = None
    reach = FPS // 4
    # The event at i spans the pair i-1 and i, so cover both sides equally.
    for i, score, x, y in samples[max(1, t-reach):t+reach+2]:
        if score < MIN_PIXELS:
            continue
        if focus is None:
            focus = np.zeros(shape, np.float32)
        dt = min(abs(t-i), abs(t-i+1))
        gain = min(1., (reach + 1 - dt) / (reach - 1))
        radius = 2 * PATCH
        x0, y0 = max(0, x-radius), max(0, y-radius)
        roi = focus[y0:y+radius+1, x0:x+radius+1]
        v, u = np.ogrid[:roi.shape[0], :roi.shape[1]]
        dist = np.hypot(u+x0-x, v+y0-y)
        ramp = np.clip((radius-dist) / PATCH, 0., 1.)
        np.maximum(roi, gain*ramp*ramp*(3-2*ramp), out=roi)
    return focus


def background(source, edit, palette, *, foreground=False, focus=None):
    """Repair a detected material throughout its appearance, not only on the flagged ticks.

    Fade the correction out before textured regions, new colours or object edges. Never
    borrow pixels from a different time, even when the camera or a foreground actor moves.
    """
    import cv2 as cv
    import numpy as np

    def falloff(values, high, width):
        w = np.clip((high - values.astype(np.float32)) / width, 0., 1.)
        return w*w*(3. - 2.*w)

    # A narrower tolerance inside a known foreground protects near-colour detail.
    # Elsewhere, allow another colour bin for compressed shadows at a moving edge.
    high, width = (40, 14) if foreground else (48, 16)
    distance = _max_channel(cv.absdiff(source, edit))
    same = falloff(distance, high, width)
    if focus is not None:
        # Only relax the exposure match around a confirmed residual. A broader
        # match over the full movie would also change legitimate moving shadows.
        b, g, r = cv.split(cv.addWeighted(edit, 1., source, -1., 128))
        spread = cv.max(b, cv.max(g, r)) - cv.min(b, cv.min(g, r))
        same = cv.max(same, focus * falloff(distance, 60, 18) * falloff(spread, 14, 8))
    quiet = falloff(_span(source, 3), 24, 14) * falloff(_span(edit, 3), high, width)
    weight = quiet * same * palette[_index(source)]
    return cv.GaussianBlur(weight, (5, 5), .76) * same


def _encode(reference, candidate, target, masks, size):
    """Composite directly in the delivery pixel format, including separate chroma masks."""
    import cv2 as cv
    import numpy as np

    width, height = size
    if width % 2 or height % 2:
        raise ValueError("expected an even-sized delivery canvas")
    # A grey mask converted to yuv420p leaves both chroma planes at 128. Feed
    # the matte to every plane and match the input tags too. If FFmpeg converts
    # this raw data between matrices, even pure black/white become translucent.
    graph = ("[0:v]format=yuv420p,setpts=PTS-STARTPTS[background];"
             "[1:v]format=yuv420p,setpts=PTS-STARTPTS[edit];"
             "[background][edit][2:v]maskedmerge=planes=7[v]")
    streams = probe(reference)
    command = [FFMPEG, "-nostdin", "-v", "error", "-y", "-threads", "3", "-i", reference,
               "-threads", "3", "-i", candidate, "-f", "rawvideo", "-pix_fmt", "yuv420p",
               "-s", f"{width}x{height}", "-r", str(FPS), *color_args(streams), "-i", "pipe:0",
               "-filter_complex_threads", "3", "-filter_complex", graph,
               "-map", "[v]", "-map", "1:a?", *DELIVERY_CODEC[:DELIVERY_CODEC.index("-c:a")],
               *color_args(streams), "-c:a", "copy", "-movflags", "+faststart", target]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as proc:
        try:
            for mask in masks:
                gray = np.clip(np.rint(mask * 255), 0, 255).astype(np.uint8)
                y = cv.resize(gray, size, interpolation=cv.INTER_LINEAR)
                uv = cv.resize(y, (width // 2, height // 2), interpolation=cv.INTER_AREA)
                proc.stdin.write(y.data)
                proc.stdin.write(uv.data)
                proc.stdin.write(uv.data)
        finally:
            proc.stdin.close()
        if proc.wait():
            raise ValueError("could not encode the surface repair")


def restore(reference, candidate, analysis, output, *, mask=None, card=None, residual=None):
    """Build a local trial from matching scan evidence. No generation and no publication.

    Optional mask is an aligned, full-duration grayscale video. Black restores source;
    white allows the edit. Without a mask the conservative near-colour filter acts alone.
    """
    import cv2 as cv
    import numpy as np

    reference, candidate, output = map(Path, (reference, candidate, output))
    report = read(analysis)
    if (report.get("version") != VERSION or report["sha256"] != sha(candidate)
            or report["reference_sha256"] != sha(reference) or not report["blocked"] or not report["palette"]):
        raise ValueError("need matching surface flicker evidence before repair")
    protected = [reference, candidate, Path(analysis)] + ([Path(mask)] if mask else [])
    if output.resolve() in (p.resolve() for p in protected):
        raise ValueError("repair must use a separate output")
    info = video_info(candidate)
    size = (info["width"], info["height"])
    count = report["frames"]
    palette = _lookup(report["palette"])
    if residual is not None:
        if (any(residual.get(k) != report[k] for k in ("version", "reference_sha256", "frames", "canvas"))
                or not residual["blocked"] or len(residual["samples"]) != count):
            raise ValueError("residuals must come from a recheck on the same aligned source")
    if card is not None and not 0 <= card <= count:
        raise ValueError("invalid end card for surface repair")
    output.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        temp = Path(stack.enter_context(TemporaryDirectory(dir=output.parent))) / "trial.mp4"
        matte = stack.enter_context(_capture(mask)) if mask else None
        if matte is not None:
            w, h, frames = (int(matte.get(field)) for field in
                            (cv.CAP_PROP_FRAME_WIDTH, cv.CAP_PROP_FRAME_HEIGHT, cv.CAP_PROP_FRAME_COUNT))
            if not h or not w or abs(w/h - size[0]/size[1]) > .01 or frames != count:
                raise ValueError("foreground mask needs the same aspect ratio, clock and frame count")
        images = stack.enter_context(pairs(reference, candidate))

        def masks():
            for t, src, edit in images:
                focus = _focus(residual["samples"], t, src.shape[:2]) if residual else None
                weight = 1. - background(src, edit, palette, foreground=matte is not None, focus=focus)
                if matte is not None:
                    ok, frame = matte.read()
                    if not ok:
                        raise ValueError(f"could not read foreground mask at frame {t}")
                    gray = cv.cvtColor(frame, cv.COLOR_BGR2GRAY)
                    opacity = cv.resize(gray, weight.shape[::-1], interpolation=cv.INTER_AREA) / 255.
                    if focus is not None:
                        # Exclude a translucent second pose on the receding edge only.
                        opacity *= 1 - focus * np.clip((.4 - opacity) / .2, 0., 1.)
                    weight *= opacity
                if card is not None and t >= card:
                    weight = np.zeros_like(weight)
                yield weight

        _encode(reference, candidate, temp, masks(), size)
        if video_info(temp)["frames"] != count:
            raise ValueError("surface repair changed the number of frames")
        os.replace(temp, output)
    return output


def repair_export(report, output, *, mask=None, recheck=None):
    """Always work from the first export. A refinement must not recompress a trial."""
    residual = None
    if recheck is not None:
        residual = read(recheck["surface_report"])
        if residual["sha256"] != sha(Path(recheck["candidate"])):
            raise ValueError("the rechecked candidate changed before refinement")
    return restore(report["source_at_24fps"], report["candidate"], report["surface_report"], output,
                   mask=mask, card=report["planned_card_frame"], residual=residual)
