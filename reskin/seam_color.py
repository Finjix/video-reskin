"""Match exposure and colour only at continuous joins, without replacing any picture."""
from pathlib import Path

from reskin.common import FFMPEG, FPS, run

VERSION = 1
RAMP = FPS // 2


def sample(path, first, count, *, clock=""):
    """Small planar YUV samples, indexed after any presentation-clock normalization."""
    import numpy as np

    scale = f"trim=start_frame={first}:end_frame={first+count},scale=96:64:flags=area,format=yuv444p"
    data = run([FFMPEG, "-v", "error", "-threads", "2", "-i", Path(path), "-an", "-vf",
                clock + scale, "-fps_mode", "passthrough", "-f", "rawvideo", "-"], binary=True)
    return np.frombuffer(data, np.uint8).reshape(-1, 3, 64, 96).astype(np.float32)


def estimate(left, right, source_step=0):
    """Require a consistent shift over the picture. Ignore titles, moving objects and flashes."""
    import numpy as np

    if not len(left) or not len(right):
        raise ValueError("empty seam sample")
    diff = (right - left - source_step)[:, :, 5:-5, 5:-5]
    offsets = np.median(diff, axis=(2, 3))
    delta = np.median(offsets, axis=0)
    spread = np.median(np.abs(diff - delta[None, :, None, None]), axis=(0, 2, 3))
    reliable = spread <= [14, 9, 9]
    # Split the correction equally. Keep headroom for highlights and saturated UI.
    values = np.where(reliable & (np.abs(delta) >= 2), delta / 2, 0.)
    return tuple(float(v) for v in np.clip(values, [-24, -12, -12], [24, 12, 12]))


def ramp(delta, first, last, *, incoming):
    """A raised cosine outside the shared frames and a common colour through the dissolve."""
    if not any(delta):
        return ""
    if incoming:
        lo, hi = first, last + RAMP
        phase = f"clip((N-{last})/{RAMP},0,1)"
        sign = -1
    else:
        lo, hi = first - RAMP, last
        phase = f"clip(({first}-N)/{RAMP},0,1)"
        sign = 1
    weight = f"(0.5+0.5*cos(PI*{phase}))"
    planes = [f"{p}='clip(round({p}(X,Y)+({sign*v})*{weight}),0,255)'"
              for p, v in zip(("lum", "cb", "cr"), delta)]
    return ",geq=" + ":".join(planes) + f":i=nearest:enable='between(n,{lo},{hi})'"


def cut_filters(clips, source):
    """For adjacent takes subtract the original camera/lighting step at the same cut."""
    filters = [""] * len(clips)
    for i, (path, count, tick, continuous) in enumerate(clips):
        if not i or not continuous:
            continue
        prev, length, _, _ = clips[i-1]
        n = min(4, length, count, tick)
        if n < 1:
            continue
        ref = sample(source, tick-n, 2*n, clock=f"fps={FPS},")
        if len(ref) != 2*n:
            continue
        a, b = sample(prev, length-n, n), sample(path, 0, n)
        if len(a) != n or len(b) != n:
            raise ValueError("incomplete frames around a continuous join")
        delta = estimate(a, b, ref[n:] - ref[:n])
        filters[i-1] += ramp(delta, length-1, length-1, incoming=False)
        filters[i] += ramp(delta, 0, 0, incoming=True)
    return filters
