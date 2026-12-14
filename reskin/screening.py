"""Automatic screening shared by the style and element reviews.

Every frame of the source and the result is decoded at a small analysis size and reduced to a grid of block means.
That measures one-frame flashes, jumps at joins and local changes instead of leaving them to sparse samples. Flags
only direct attention: the reviewer still inspects every sheet, and decides each flag on approval.
"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from reskin.common import FFMPEG, run

SAMPLE_FPS = 6                 # review sheets show six pictures per second of every generated interval
ANALYSIS_LONG_SIDE = 480
BLOCK = 16                     # analysis pixels per grid cell (about 64 source pixels at 1080x1920)
CHANGE_LEVEL = 24              # block mean difference that counts as a visible change from the source
FLICKER_FLOOR = 24             # result motion beyond the source's own motion in one block, between two frames
STRIP_FRAMES = 6


def analysis_size(size):
    scale = min(1, ANALYSIS_LONG_SIDE / max(size))
    width, height = (max(BLOCK, int(n * scale) // 2 * 2) for n in size)
    return (width, height), (max(1, round(width / BLOCK)), max(1, round(height / BLOCK)))


def block_stats(source, source_start, result, result_start, count, size, folder):
    """Per frame: how many blocks differ from the source, and the largest result motion beyond the source's."""
    (width, height), (gw, gh) = analysis_size(size)
    folder.mkdir(parents=True, exist_ok=True)
    prepare = f"settb=1/1000,setpts=N,scale={width}:{height}:flags=area,setsar=1,format=yuv444p"
    grid = f"scale={gw}:{gh}:flags=area,format=yuv444p"
    graph = (f"[0:v:0]trim=start_frame={source_start}:end_frame={source_start + count},{prepare},split=2[s0][s1];"
             f"[1:v:0]trim=start_frame={result_start}:end_frame={result_start + count},{prepare},split=2[r0][r1];"
             f"[s0][r0]blend=all_mode=difference,{grid}[d];"
             f"[s1]tblend=all_mode=difference,{grid}[sm];[r1]tblend=all_mode=difference,{grid}[rm]")
    outputs = {name: folder / f"{name}.raw" for name in ("d", "sm", "rm")}
    command = [FFMPEG, "-v", "error", "-y", "-i", source, "-i", result, "-filter_complex", graph]
    for name, path in outputs.items():
        command += ["-map", f"[{name}]", "-fps_mode", "passthrough", "-f", "rawvideo", path]
    run(command)
    cells = gw * gh

    def frames(path):
        data = path.read_bytes()
        path.unlink()
        rows = []
        for offset in range(0, len(data) - 3 * cells + 1, 3 * cells):
            y, u, v = (data[offset + i * cells: offset + (i + 1) * cells] for i in range(3))
            rows.append(bytes(min(255, max(a, 2 * b, 2 * c)) for a, b, c in zip(y, u, v)))
        return rows

    difference, source_motion, result_motion = (frames(outputs[name]) for name in ("d", "sm", "rm"))
    if len(difference) != count:
        raise ValueError("screening did not decode every frame of both videos")
    still = bytes(cells)
    # tblend starts at the second picture: motion n compares frame n with frame n - 1.
    source_motion = [still] * (count - len(source_motion)) + source_motion
    result_motion = [still] * (count - len(result_motion)) + result_motion
    changed, peak, peak_block, excess, where, broad = [], [], [], [], [], []
    for d, sm, rm in zip(difference, source_motion, result_motion):
        # A palette/light change may be small in every cell but affect the entire frame.
        broad.append(round(sum(max(0, a - b) for a, b in zip(rm, sm)) / cells, 3))
        changed.append(sum(1 for x in d if x >= CHANGE_LEVEL))
        peak.append(max(d))
        peak_block.append(d.index(peak[-1]))
        best, at = 0, 0
        for i, (a, b) in enumerate(zip(rm, sm)):
            if a - b > best:
                best, at = a - b, i
        excess.append(best)
        where.append(at)
    excess[0] = 0   # no earlier picture inside the screened interval
    return {"grid": [gw, gh], "changed": changed, "peak": peak, "peak_block": peak_block,
            "excess": excess, "excess_block": where, "broad": broad}


def join_flags(stats, seams, dissolves=()):
    """Inspect every dissolve tick, retaining all anchors plus unexpected interior spikes."""
    result = []
    anchors = set(seams)
    ticks = anchors.copy()
    for start, end in dissolves:
        if not 0 <= start < end <= len(stats["excess"]):
            raise ValueError("dissolve is outside the delivery clock")
        ticks.update(range(start, end + 1))
    for n in sorted(ticks):
        if not 0 < n < len(stats["excess"]):
            continue
        scores = stats["broad"]
        nearby = [scores[i] for i in range(max(1, n - 12), min(len(scores), n + 13)) if abs(i - n) > 1]
        baseline = median(nearby)
        jump = scores[n] >= max(4, baseline * 2.5, baseline + 3)
        if not jump and n not in anchors:
            continue
        result.append({"kind": "seam-jump" if jump else "join", "frame": n, "frames": [n, n + 1],
                       "score": scores[n], "baseline": baseline, "block": stats["excess_block"][n],
                       "note": "Compare both sides for changes in lighting, player, props and action. "
                               "Align overlapping takes and dissolve, or regenerate if geometry differs."})
    return result


def median(values):
    ordered = sorted(values)
    if not ordered:
        return 0
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def flicker_threshold(excess):
    level = median(excess)
    spread = median([abs(x - level) for x in excess])
    return max(FLICKER_FLOOR, level + 6 * spread)


def group(scores, gap=3):
    """Join flagged frames into events [first, last, peak], the peak being the highest score."""
    events = []
    for frame, score in sorted(scores.items()):
        if events and frame - events[-1][1] <= gap:
            first, _, best = events[-1]
            events[-1] = [first, frame, frame if score > scores[best] else best]
        else:
            events.append([frame, frame, frame])
    return events


def flicker_flags(stats, frames, seams=(), threshold=None):
    """Frames where the result jumps much more than the source between two pictures, including at joins."""
    excess = stats["excess"]
    if threshold is None:
        threshold = flicker_threshold([excess[n] for n in frames if n] or [0])
    seams = set(seams)
    hits = {n: excess[n] for n in frames if n and excess[n] >= threshold}
    flags = []
    for first, last, peak in group(hits):
        joined = any(first - 1 <= s <= last + 1 for s in seams)
        flags.append({"kind": "seam-jump" if joined else "flicker", "frames": [first, last + 1], "frame": peak,
                      "score": excess[peak], "block": stats["excess_block"][peak],
                      "note": ("the picture jumps where two sources join" if joined else
                               "the result changes between consecutive frames far more than the source")})
    return flags, threshold


def number(flags, prefix):
    for index, flag in enumerate(sorted(flags, key=lambda f: f["frame"]), 1):
        flag["id"] = f"{prefix}F{index:02d}"
    return sorted(flags, key=lambda f: f["frame"])


def strip_events(flags, seams, stats, prefix):
    """Every flag gets its own evidence; an exact peak frame can also cover a join."""
    events = [dict(flag) for flag in flags]
    covered = {f["frame"] for f in events}
    for index, seam in enumerate(sorted(set(seams)), 1):
        if seam in covered:
            continue
        events.append({"id": f"{prefix}J{index:02d}", "kind": "join", "frame": seam, "frames": [seam, seam + 1],
                       "score": stats["excess"][seam], "block": stats["excess_block"][seam],
                       "note": "every join between sources is shown frame by frame"})
    return sorted(events, key=lambda e: e["frame"])


def block_box(block, grid, size):
    gw, gh = grid
    x, y = block % gw, block // gw
    w, h = size[0] / gw, size[1] / gh
    return [x * w, y * h, (x + 1) * w, (y + 1) * h]


def frame_selector(frames):
    """Compress runs and regular samples. Balance the sum for FFmpeg's expression nesting limit."""
    terms = []
    i = 0
    while i < len(frames):
        first = frames[i]
        if i + 2 < len(frames) and frames[i+2] - frames[i+1] == frames[i+1] - first:
            step = frames[i+1] - first
            while i + 1 < len(frames) and frames[i+1] - frames[i] == step:
                i += 1
            term = f"between(n,{first},{frames[i]})"
            if step > 1:
                term += f"*not(mod(n-{first},{step}))"
        else:
            term = f"eq(n,{first})"
        terms.append(term)
        i += 1
    while len(terms) > 1:
        terms = ["(" + "+".join(terms[k:k+8]) + ")" for k in range(0, len(terms), 8)]
    return f"trim=end_frame={frames[-1] + 1},select='{terms[0]}'"


def extract_frames(video, frames, folder, size=None):
    """Extract exact presentation frames in one decode, even for a long list of sparse events."""
    folder.mkdir(parents=True, exist_ok=True)
    ordered = sorted(set(frames))
    if not ordered:
        return {}
    filters = frame_selector(ordered)
    if size:
        filters += f",scale={size[0]}:{size[1]}:flags=lanczos,setsar=1"
    script = folder / "frames.ffgraph"
    script.write_text(filters, encoding="utf-8")
    run([FFMPEG, "-v", "error", "-i", video, "-map", "0:v:0", "-/filter:v", script, "-an",
         "-fps_mode", "passthrough", "-q:v", "2", "-threads", "1", folder / "%06d.jpg"])
    paths = sorted(folder.glob("*.jpg"))
    if len(paths) != len(ordered):
        raise ValueError(f"could not extract the requested frames from {video}")
    return dict(zip(ordered, paths))


def heat(source, result):
    """Where the result differs from the source: red over a dimmed copy of the result."""
    from PIL import Image, ImageChops
    difference = ImageChops.difference(source.convert("RGB"), result.convert("RGB")).convert("L")
    amplified = difference.point(lambda v: min(255, v * 4))
    base = result.convert("L").point(lambda v: v // 3)
    return Image.merge("RGB", (ImageChops.lighter(base, amplified), base, base))


def fit(size, bounds=None):
    bounds = bounds or ((240, 427) if size[0] <= size[1] else (360, 203))
    scale = min(1, bounds[0] / size[0], bounds[1] / size[1])
    return tuple(max(2, int(n * scale) // 2 * 2) for n in size)


def triplet_sheets(source, result, frames, labels, size, folder, per_page=8):
    """Source, result and difference for each listed frame of two videos on the same frame clock."""
    from PIL import Image, ImageDraw, ImageFont

    folder.mkdir(parents=True, exist_ok=True)
    pages = [folder / f"page-{i:03d}.jpg" for i in range(1, (len(frames) + per_page - 1) // per_page + 1)]
    if not pages or all(page.is_file() for page in pages):
        return [str(p) for p in pages]
    width, height = fit(size)
    gap, label_height, columns = 8, 22, 6
    font = ImageFont.load_default(size=14)
    with TemporaryDirectory(dir=folder) as temporary:
        work = Path(temporary)
        left = extract_frames(source, frames, work / "source", (width, height))
        right = extract_frames(result, frames, work / "result", (width, height))
        for offset, page in enumerate(pages):
            chunk = frames[offset * per_page:(offset + 1) * per_page]
            rows = (len(chunk) * 3 + columns - 1) // columns
            canvas = Image.new("RGB", (gap + columns * (width + gap), gap + rows * (height + label_height + gap)),
                               "#15191e")
            draw = ImageDraw.Draw(canvas)
            for index, frame in enumerate(chunk):
                with Image.open(left[frame]) as a, Image.open(right[frame]) as b:
                    a, b = a.convert("RGB"), b.convert("RGB")
                    panels = (a, b, heat(a, b))
                    for side, (image, name) in enumerate(zip(panels, ("Source", "Result", "Diff"))):
                        row, column = divmod(index * 3 + side, columns)
                        x = gap + column * (width + gap)
                        y = gap + row * (height + label_height + gap)
                        draw.text((x, y), f"{labels[frame]}  {name}", font=font, fill="white")
                        canvas.paste(image, (x, y + label_height))
            target = work / page.name
            canvas.save(target, quality=94, subsampling=0)
            target.replace(page)
    return [str(p) for p in pages]


def strips(source, source_start, result, result_start, events, labels, size, grid, folder):
    """Per event: six consecutive frames of source, result and difference, then full-resolution crops of the
    flagged area for the frames around the peak, so small details stay legible. Frames count from the start of
    the screened interval; labels give each frame's name."""
    from PIL import Image, ImageDraw, ImageFont

    folder.mkdir(parents=True, exist_ok=True)
    outputs = [folder / f"{event['id']}.jpg" for event in events]
    if all(path.is_file() for path in outputs):
        return [str(p) for p in outputs]
    count = len(labels)
    windows = []
    for event in events:
        first = max(0, min(event["frame"] - STRIP_FRAMES // 2 + 1, count - STRIP_FRAMES))
        windows.append(list(range(first, min(count, first + STRIP_FRAMES))))
    wanted = sorted({n for window in windows for n in window})
    width, height = fit(size)
    gap, label_height, title = 8, 22, 26
    font = ImageFont.load_default(size=14)
    side = max(2, min(size) // 5)
    zoom = width
    with TemporaryDirectory(dir=folder) as temporary:
        work = Path(temporary)
        left = extract_frames(source, [source_start + n for n in wanted], work / "source")
        right = extract_frames(result, [result_start + n for n in wanted], work / "result")
        for event, window, output in zip(events, windows, outputs):
            box = block_box(event.get("block", 0), grid, size)
            cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            x0 = int(max(0, min(size[0] - side, cx - side / 2)))
            y0 = int(max(0, min(size[1] - side, cy - side / 2)))
            crop = (x0, y0, x0 + side, y0 + side)
            canvas = Image.new("RGB", (gap + STRIP_FRAMES * (width + gap),
                                       title + gap + 3 * (height + label_height + gap) + label_height + zoom + gap),
                               "#15191e")
            draw = ImageDraw.Draw(canvas)
            draw.text((gap, gap), f"{event['id']}  {event['kind']}  {labels[event['frame']]}: {event['note']}",
                      font=font, fill="#ffcc66")
            top = title + gap
            for column, frame in enumerate(window):
                with Image.open(left[source_start + frame]) as a, Image.open(right[result_start + frame]) as b:
                    a, b = a.convert("RGB"), b.convert("RGB")
                    small = (a.resize((width, height), Image.Resampling.LANCZOS),
                             b.resize((width, height), Image.Resampling.LANCZOS))
                    panels = (*small, heat(*small))
                    x = gap + column * (width + gap)
                    scale = width / size[0]
                    for row, (image, name) in enumerate(zip(panels, ("Source", "Result", "Diff"))):
                        y = top + row * (height + label_height + gap)
                        mark = " *" if frame == event["frame"] else ""
                        draw.text((x, y), f"{labels[frame]}{mark}  {name}", font=font, fill="white")
                        canvas.paste(image, (x, y + label_height))
                        draw.rectangle([x + crop[0] * scale, y + label_height + crop[1] * scale,
                                        x + crop[2] * scale, y + label_height + crop[3] * scale],
                                       outline="#ff3030", width=1)
                    offset = frame - event["frame"]
                    if -1 <= offset <= 1:
                        y = top + 3 * (height + label_height + gap)
                        for k, image in enumerate((a, b)):
                            x = gap + ((offset + 1) * 2 + k) * (width + gap)
                            draw.text((x, y), f"{labels[frame]} {('Source', 'Result')[k]} detail", font=font,
                                      fill="white")
                            canvas.paste(image.crop(crop).resize((zoom, zoom), Image.Resampling.LANCZOS),
                                         (x, y + label_height))
            target = work / output.name
            canvas.save(target, quality=93, subsampling=0)
            target.replace(output)
    return [str(p) for p in outputs]


def timeline(stats, spans, joins, flags, labels, path, *, threshold):
    """One overview of the screened interval: changed area, excess motion, generated spans, joins and flags."""
    from PIL import Image, ImageDraw, ImageFont

    count = len(stats["changed"])
    width, height, left, top = 1600, 380, 50, 30
    plot_w, plot_h = width - left - 20, height - top - 60
    image = Image.new("RGB", (width, height), "#15191e")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=13)

    def x(n):
        return left + plot_w * n / max(1, count - 1)

    cells = stats["grid"][0] * stats["grid"][1]
    for a, b in spans:
        draw.rectangle([x(a), top, x(max(a, b - 1)), top + plot_h], fill="#26323d")
    for n in joins:
        draw.line([x(n), top, x(n), top + plot_h], fill="#6b7a88", width=1)

    def series(values, scale, colour):
        points = [(x(n), top + plot_h - plot_h * min(1, v / scale)) for n, v in enumerate(values)]
        if len(points) > 1:
            draw.line(points, fill=colour, width=1)

    series([c / cells for c in stats["changed"]], 1, "#4aa3ff")
    series(stats["excess"], 128, "#ffa040")
    y = top + plot_h - plot_h * min(1, threshold / 128)
    draw.line([left, y, left + plot_w, y], fill="#7a4a20", width=1)
    for flag in flags:
        draw.line([x(flag["frame"]), top, x(flag["frame"]), top + plot_h], fill="#ff3030", width=2)
        draw.text((x(flag["frame"]) + 2, top + 2), flag["id"], font=font, fill="#ff6060")
    for i in range(6):
        n = round(i * (count - 1) / 5)
        draw.text((x(n) - 20, top + plot_h + 6), labels[n], font=font, fill="white")
    draw.text((left, height - 22), "blue: share of blocks changed from source   orange: result motion beyond the "
              "source (line: flag threshold)   shaded: generated spans   grey: joins   red: flags",
              font=font, fill="#c8d0d8")
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)
    return str(path)
