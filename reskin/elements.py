"""Native-frame element edits, review and delivery for independent variants of a source."""
from __future__ import annotations

import json
import re
import unicodedata
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

from reskin import delivery, element_render, elements_review as review, job as jobs, runtime, screening, seam_color, surfaces
from reskin import target as target_rule
from reskin.common import (DELIVERY_CODEC, DELIVERY_FPS_FILTER, FPS, FFMPEG, color_args, digest,
                           packet_times, probe, read, run, sha, video_info, write)


def integers(row, count):
    return isinstance(row, list) and len(row) == count and all(type(n) is int for n in row)


def target_selection(selection, label):
    if isinstance(selection, str) and selection.strip():
        return {"reason": selection.strip()}
    if not isinstance(selection, dict):
        raise ValueError(f"{label}: target_selection takes a reason or an object with optional named frames")
    moments = selection.get("frames", {})
    if not isinstance(moments, dict):
        raise ValueError(f"{label}: target_selection.frames maps names to source frame numbers")
    for name, value in moments.items():
        points = value if isinstance(value, list) else [value]
        if not isinstance(name, str) or not name.strip() or any(type(n) is not int or n < 0 for n in points):
            raise ValueError(f"{label}: each named selection frame must be a nonnegative frame number")
    return selection


def target_spec(spec, default_ranges, label):
    if not isinstance(spec, dict):
        raise ValueError(f"{label}: expected a target object")
    result = target_rule.single(spec.get("element"), spec.get("replacement"), label, product=spec.get("product"))
    if "replacement_key" in spec:
        key = spec["replacement_key"]
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"{label}: replacement_key must be a nonempty shared name for this appearance")
        result["replacement_key"] = key.strip()
    ranges = spec.get("ranges", default_ranges)
    if not isinstance(ranges, list) or not ranges:
        raise ValueError(f"{label}: ranges must list the target's visible source frame intervals")
    end = 0
    for interval in ranges:
        if not integers(interval, 2) or not end <= interval[0] < interval[1]:
            raise ValueError(f"{label}: ranges must be ordered disjoint [start, end) frame intervals")
        end = interval[1]
    result["ranges"] = ranges
    if "target_selection" in spec:
        result["target_selection"] = target_selection(spec["target_selection"], label)
    return result


def design_notes(rows):
    """Repeated looks may be deliberate, for example across related sources."""
    owners, notes = {}, []
    for row in rows:
        for target in row.get("targets", [row]):
            for label in dict.fromkeys((target["replacement"], target.get("replacement_key"))):
                if not label:
                    continue
                identity = "".join(unicodedata.normalize("NFKC", label).casefold().split())
                owner = owners.setdefault(identity, row["id"])
                if owner != row["id"]:
                    notes.append(f"{row['id']}: {label!r} also appears in {owner}")
                    break
    return notes


def variants_from_order(order, sources, delivery, job=None):
    requested = order.get("variants")
    if not isinstance(requested, list) or not requested:
        raise ValueError("elements requires one or more variants")
    source_ids = {s["id"] for s in sources}
    protected = {Path(s["path"]).resolve() for s in sources}
    seen_names, rows = set(), []
    clocks = {}
    surveys = order.get("surveys", {})
    if not isinstance(surveys, dict) or set(surveys) - source_ids:
        raise ValueError("surveys maps source IDs to their gameplay survey")
    for index, variant in enumerate(requested, 1):
        vid = f"V{index:02d}"
        if not isinstance(variant, dict):
            raise ValueError(f"{vid}: expected a variant object")
        name = variant.get("name", "")
        if (not isinstance(name, str) or not name.strip() or name != name.strip() or name.endswith(".")
                or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or PureWindowsPath(name).is_reserved()):
            raise ValueError(f"{vid}: give a filename without a directory or reserved characters")
        name = name[:-4] if name.lower().endswith(".mp4") else name
        if not name or name.casefold() in seen_names:
            raise ValueError(f"{vid}: delivery names must be nonempty and unique")
        seen_names.add(name.casefold())
        sid = variant.get("source", sources[0]["id"] if len(sources) == 1 else None)
        if sid not in source_ids:
            raise ValueError(f"{vid}: specify a source ID from this work order")
        row = {"id": vid, "source": sid, "name": name}
        if "targets" in variant:
            entry = target_rule.only(variant["targets"], vid)
            if "product" in variant:
                if entry.get("product", variant["product"]) != variant["product"]:
                    raise ValueError(f"{vid}: conflicting processed product")
                entry = {**entry, "product": variant["product"]}
            target = target_spec(entry, variant.get("ranges"), vid)
            if any(key in variant and variant[key] != target[key] for key in ("element", "replacement")):
                raise ValueError(f"{vid}: exactly one element per video; conflicting target fields")
            row.update(targets=[target], ranges=target["ranges"], element=target["element"],
                       replacement=target["replacement"])
            if "target_selection" in variant:
                row["target_selection"] = target_selection(variant["target_selection"], vid)
        else:
            row.update(target_spec(variant, None, vid))
        frames = variant.get("review_frames", [])
        if not isinstance(frames, list) or any(type(n) is not int or n < 0 for n in frames):
            raise ValueError(f"{vid}: review_frames must contain source frame numbers")
        row["review_frames"] = frames
        motion = variant.get("motion_review", {})
        if not isinstance(motion, dict):
            raise ValueError(f"{vid}: motion_review maps action names to [start, end) source frame intervals")
        for label, interval in motion.items():
            if (not isinstance(label, str) or not label.strip() or not integers(interval, 2)
                    or not 0 <= interval[0] < interval[1]):
                raise ValueError(f"{vid}: each motion_review entry needs a name and a nonempty [start, end) frame interval")
        if motion:
            row["motion_review"] = motion
        if sid not in clocks:
            path = next(s["path"] for s in sources if s["id"] == sid)
            clocks[sid] = [*packet_times(path), video_info(path)["duration"]]
        source = next(s for s in sources if s["id"] == sid)
        count = len(clocks[sid]) - 1
        if any(end > count for start, end in motion.values()):
            raise ValueError(f"{vid}: motion_review interval exceeds source frame count")
        if any(frame >= count for frame in frames):
            raise ValueError(f"{vid}: review frame exceeds source frame count")
        targets = row.get("targets", [row])
        for target in [row, *row.get("targets", [])]:
            for points in target.get("target_selection", {}).get("frames", {}).values():
                if any(n >= count for n in (points if isinstance(points, list) else [points])):
                    raise ValueError(f"{vid}: selection frame exceeds source frame count")
        if variant.get("model", element_render.MODEL) != element_render.MODEL or any(
                key != "happywan" and isinstance(value, dict) and ("segments" in value or "stages" in value)
                for key, value in variant.items()):
            raise ValueError(f"{vid}: use happywan.stages for the video edit plan")
        recipe = variant.get("happywan")
        if "happywan" not in variant:
            recipe = element_render.default_stages(targets, variant)
        row["happywan"] = element_render.plan(recipe, row["ranges"], vid, clocks[sid], surveys.get(sid),
                                               job=job, source=source, targets=targets)
        # The planner has propagated any stage-specific description to every segment.
        if row["happywan"]["segments"]:
            row.update(row["happywan"]["segments"][0]["target"])
        protected.update(Path(p) for segment in row["happywan"]["segments"] for p in segment["references"])
        rows.append(row)
    if any((delivery / (row["name"] + ".mp4")).resolve() in protected for row in rows):
        raise ValueError("a delivery filename would overwrite an input")
    return rows


def render_key(source, variant):
    jobs.check_source(source, content=True)
    signatures = [element_render.signature(source, segment) for segment in variant["happywan"]["segments"]]
    joins = [i for i, part in enumerate(variant["happywan"]["segments"]) if part.get("continuous")]
    return digest([variant["source"], variant["element"], variant["replacement"], signatures,
                   *([seam_color.VERSION, joins] if joins else [])])


def playback_times(path):
    metadata = probe(path)
    video = next(s for s in metadata["streams"] if s["codec_type"] == "video")
    offset = float(video.get("start_time", 0)) - float(metadata["format"].get("start_time", 0))
    return [offset + time for time in packet_times(path)]


def frame_near(times, at):
    end = min(bisect_left(times, at), len(times) - 1)
    before = max(0, end - 1)
    return before if at - times[before] <= abs(times[end] - at) else end


def periodic_frames(times, first, end, seconds):
    """Cover each requested playback interval, including variable-frame-rate clips."""
    elapsed = times[end - 1] - times[first]
    return {frame_near(times, times[first] + i * seconds) for i in range(int(elapsed / seconds) + 1)}


def check_clock(times, path):
    other = packet_times(path)
    if len(times) != len(other) or any(abs(t - u) > .0011 for t, u in zip(times, other)):
        raise ValueError(f"frame count or presentation timing differs from source: {path}")


def render(job, source, variant, key, output, *, submit_only=False):
    original = Path(source["path"])
    times = packet_times(original)
    if variant["ranges"][-1][1] > len(times) or any(i >= len(times) for i in variant["review_frames"]):
        raise ValueError("range or review frame exceeds source frame count")
    generations = element_render.obtain(output.parent, source, variant, times, video_info(original), budget_job=job,
                                          submit_only=submit_only)
    if submit_only:
        return {"submitted": [g["generation_id"] for g in generations if g["status"] == "submitted"]}
    checksum = compose(source, variant, generations, output)
    receipt = {"key": key, "sha256": checksum, "video": str(output), "generations": generations}
    write(job / "elements" / variant["id"] / "render.json", receipt)
    return receipt


def compose(source, variant, generations, output, *, delivery=False):
    """Select whole generated frames directly on the native review clock or the final delivery clock."""
    original = Path(source["path"])
    streams = probe(original)
    info = video_info(original, streams)
    video = next(s for s in streams["streams"] if s["codec_type"] == "video")
    times = packet_times(original)
    start = float(video.get("start_time", 0)) - float(streams["format"].get("start_time", 0))
    inputs = ["-threads:v", "3", "-i", original]
    graph_parts = []
    previous = "0:v:0"
    if delivery:
        graph_parts.append(f"[0:v:0]{DELIVERY_FPS_FILTER},settb=AVTB[clock]")
        previous = "clock"
    # FFmpeg's fps filter rounds source timestamps to the nearest output tick.
    boundaries = range(len(times) + 1)
    if delivery:
        first = int(start * FPS + .5)
        boundaries = [int((start + t) * FPS + .5) - first for t in times]
        video_duration = float(video.get("duration") or (info["duration"] - start))
        boundaries.append(max(1, int((start + video_duration) * FPS + .5) - first))
    segments = variant.get("happywan", {}).get("segments", generations)
    clips = [(g["raw"], round(g["raw_duration"] * FPS), round(times[g["range"][0]] * FPS),
              part.get("continuous", False)) for g, part in zip(generations, segments)]
    matches = seam_color.cut_filters(clips, original)
    for i, generation in enumerate(generations, 1):
        a, b = generation["range"]
        inputs.extend(["-threads:v", "2", "-i", generation["raw"]])
        if generation["width"] * info["height"] != generation["height"] * info["width"]:
            # Providers can pad a few pixels to meet encoder alignment. Wider changes imply a different shot.
            aspect_error = abs(generation["width"] / generation["height"] / (info["width"] / info["height"]) - 1)
            if aspect_error > .03:
                raise ValueError(f"unexpected HappyWan aspect ratio for {generation['generation_id']}")
        speed = (generation["input_frames_24fps"] / 24) / generation["raw_duration"]
        shift = (round((first + boundaries[a]) * 1_000_000 / FPS) if delivery
                 else int((start + times[a]) * 1_000_000))
        graph_parts.append(f"[{i}:v:0]scale={info['width']}:{info['height']}:flags=lanczos,setsar=1,"
                           f"format=yuv420p{matches[i-1]},settb=1/1000000,setpts=(PTS-STARTPTS)*{speed:.12f}+{shift}[gen{i}]")
        enabled = "+".join(f"between(n,{boundaries[max(a, lo)]},{boundaries[min(b, hi)]-1})"
                           for lo, hi in variant["ranges"] if lo < b and a < hi)
        graph_parts.append(f"[{previous}][gen{i}]overlay=ts_sync_mode=nearest:eof_action=repeat:"
                           f"enable='{enabled}'[base{i}]")
        previous = f"base{i}"
    graph_parts.append(f"[{previous}]trim=end_frame={boundaries[-1]},pad=ceil(iw/2)*2:ceil(ih/2)*2[out]")
    graph = ";".join(graph_parts)
    audio = ["-c:a", "copy"]
    for i, stream in enumerate(s for s in streams["streams"] if s["codec_type"] == "audio"):
        if stream["codec_name"] not in {"aac", "ac3", "eac3", "alac", "mp3", "opus", "flac"}:
            audio += [f"-c:a:{i}", "aac", f"-b:a:{i}", "192k"]
    color = color_args(streams)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as td:
        partial = Path(td) / "render.mp4"
        graph_file = Path(td) / "overlay.ffgraph"
        graph_file.write_text(graph, encoding="utf-8")
        codec = [*DELIVERY_CODEC, "-enc_time_base:v", f"1/{FPS}", "-t", str(start + info["duration"])] if delivery else [
            *audio, "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p", "-crf", "16", "-preset", "fast",
            "-fps_mode:v", "passthrough", "-enc_time_base:v", video["time_base"], "-movflags", "+faststart"]
        run([FFMPEG, "-v", "error", "-filter_complex_threads", "2", *inputs, "-/filter_complex", graph_file,
             "-map", "[out]", "-map", "0:a?", *codec, "-threads:v", "6", *color, partial])
        if not delivery:
            check_clock(times, partial)
        if abs(video_info(partial)["duration"] - info["duration"]) > 1 / (FPS if delivery else info["fps"]) + .001:
            raise ValueError("rendered video duration differs from source")
        checksum = sha(partial)
        partial.replace(output)
    return checksum


def sample_frames(variant, times):
    count = len(times)
    frames = {0, count - 1, *variant["review_frames"]}
    for start, end in {tuple(span) for target in variant.get("targets", [variant]) for span in target["ranges"]}:
        frames.update((start - 1, start, (start + end - 1) // 2, end - 1, end))
        frames.update(periodic_frames(times, start, end, 5))
    priority = {}
    for target in [variant, *variant.get("targets", [])]:
        for named in target.get("target_selection", {}).get("frames", {}).values():
            for n in named if isinstance(named, list) else [named]:
                if n >= count:
                    raise ValueError(f"selection frame {n} exceeds the source frame count")
                priority[n] = None
    return [*priority, *sorted(n for n in frames if 0 <= n < count and n not in priority)]


def motion_ranges(variant):
    """Keep the requested action names and fill uncovered parts of each generated source interval."""
    clips = dict(variant.get("motion_review", {}))
    named = sorted(clips.values())
    for segment in variant.get("happywan", {}).get("segments", []):
        start, end = segment["range"]
        cursor = start
        for first, after in [*named, [end, end]]:
            if first > cursor:
                stop = min(first, end)
                name = f"Frames {cursor}–{stop - 1}"
                while name in clips:
                    name += " (auto)"
                clips[name] = [cursor, stop]
            cursor = max(cursor, after)
            if cursor >= end:
                break
    return dict(sorted(clips.items(), key=lambda item: item[1]))


def motion_valid(record, interval, video):
    return (isinstance(record, dict) and record.get("frames") == interval and record.get("video") == str(video)
            and video.is_file() and record.get("sha256") == sha(video))


def motion_path(folder, interval):
    start, end = interval
    return folder / f"motion-{start}-{end}.mp4"


def motion_evidence(source, result, ranges, times, info, folder, previous):
    clips = {}
    by_interval = {}
    for name, interval in ranges.items():
        start, end = interval
        if (start, end) in by_interval:
            clips[name] = by_interval[start, end]
            continue
        video = motion_path(folder, interval)
        record = previous.get(name, {})
        if not motion_valid(record, interval, video):
            with TemporaryDirectory(dir=folder) as td:
                temp = Path(td) / "pair.mp4"
                until = times[end] if end < len(times) else times[0] + info["duration"]
                last_hold = until - times[end - 1]
                review.motion_clip(source, result, interval, (info["width"], info["height"]), last_hold, temp)
                check_clock([t - times[start] for t in times[start:end]], temp)
                if abs(video_info(temp)["duration"] - (until - times[start])) > .0011:
                    raise ValueError("motion review duration differs from the source interval")
                checksum = sha(temp)
                temp.replace(video)
            record = {"frames": interval, "video": str(video), "sha256": checksum}
        clips[name] = by_interval[start, end] = record
    return clips


OUTSIDE_LEVEL = 16             # block difference in frames that should be the untouched original
WIDE_CHANGE = 0.6              # share of the picture changed: the edit reached beyond the target


def owners(variant, count):
    """The segment whose generation supplies each frame, or -1 where the original shows."""
    owner = [-1] * count
    for index, segment in enumerate(variant["happywan"]["segments"]):
        a, b = segment["range"]
        for lo, hi in variant["ranges"]:
            for n in range(max(a, lo), min(b, hi, count)):
                owner[n] = index
    return owner


def joins(owner):
    """Frames whose picture comes from a different source than the frame before."""
    return [n for n in range(1, len(owner)) if owner[n] != owner[n - 1]]


def join_segment(owner, n):
    return owner[n] if owner[n] >= 0 else owner[n - 1]


def segment_ids(variant):
    return [f"K{i:02d}" for i in range(1, len(variant["happywan"]["segments"]) + 1)]


def segment_index(variant, segment):
    if segment is None:
        return None
    ids = segment_ids(variant)
    name = segment.split(":", 1)[-1]
    if name not in ids:
        raise ValueError(f"unknown segment {segment}; {variant['id']} has {', '.join(ids)}")
    return ids.index(name)


def segment_token(variant, index, generations, review_key):
    """Approval follows the generation, its frames and the generation it joins, like style segments."""
    segments = variant["happywan"]["segments"]
    a, b = segments[index]["range"]
    previous = generations[index - 1]["generation_id"] if index and segments[index - 1]["range"][1] == a else None
    spans = [[max(a, lo), min(b, hi)] for lo, hi in variant["ranges"] if lo < b and a < hi]
    return digest([generations[index]["generation_id"], previous, [a, b], spans, review_key])


def runs(frames):
    result = []
    for n in frames:
        if result and n == result[-1][-1] + 1:
            result[-1].append(n)
        else:
            result.append([n])
    return result


def element_flags(variant, stats, owner):
    """Screening flags for each segment: flicker and jumps at joins, a replacement that is barely visible,
    drops out for a moment, spreads suddenly or covers most of the picture, and changes where no target is."""
    count = len(owner)
    cells = stats["grid"][0] * stats["grid"][1]
    changed, peak_block = stats["changed"], stats["peak_block"]
    segments = variant["happywan"]["segments"]
    result, thresholds = {i: [] for i in range(len(segments))}, {}
    seams = joins(owner)

    def flag(i, kind, frames, frame, score, block, note):
        result[i].append({"kind": kind, "frames": frames, "frame": frame, "score": score, "block": block, "note": note})

    for i, segment in enumerate(segments):
        a, b = segment["range"]
        own = [n for n in seams if join_segment(owner, n) == i]
        flicker, thresholds[i] = screening.flicker_flags(stats, sorted(set(range(a, min(b, count))) | set(own)), own)
        result[i].extend(flicker)
        for span in runs([n for n in range(a, min(b, count)) if owner[n] == i]):
            values = [changed[n] for n in span]
            level = screening.median(values)
            middle = span[len(span) // 2]
            if level < max(2, cells * .004):
                flag(i, "unchanged", [span[0], span[-1] + 1], middle, level, peak_block[middle],
                     "the replacement is barely visible against the source in this span")
                continue
            if level > WIDE_CHANGE * cells:
                flag(i, "wide-change", [span[0], span[-1] + 1], middle, level, peak_block[middle],
                     "most of the picture differs from the source: check the protagonist, cash, text and background")
            drops, spreads = {}, {}
            for k, n in enumerate(span):
                before, after = values[max(0, k - 12):k], values[k + 1:k + 13]
                if len(before) < 3 or len(after) < 3:
                    continue
                low = min(screening.median(before), screening.median(after))
                high = max(screening.median(before), screening.median(after))
                if low >= max(6, cells * .01) and values[k] < .35 * low:
                    drops[n] = low - values[k]
                if values[k] > 2.5 * high and values[k] - high >= .05 * cells:
                    spreads[n] = values[k] - high
            for first, last, top in screening.group(drops):
                flag(i, "dropout", [first, last + 1], top, drops[top], peak_block[max(span[0], first - 2)],
                     "the replacement fades or the original shows through for a moment")
            for first, last, top in screening.group(spreads):
                flag(i, "spread", [first, last + 1], top, spreads[top], peak_block[top],
                     "the change spreads far beyond its usual area for a moment")
    outside = {n: stats["peak"][n] for n in range(count) if owner[n] < 0 and stats["peak"][n] > OUTSIDE_LEVEL}
    for first, last, top in screening.group(outside):
        home = min(range(len(segments)), key=lambda i: 0 if segments[i]["range"][0] <= top < segments[i]["range"][1]
                   else min(abs(top - segments[i]["range"][0]), abs(top - segments[i]["range"][1])))
        flag(home, "outside-change", [first, last + 1], top, outside[top], peak_block[top],
             "a frame without an active target differs from the source")
    return result, thresholds


def screen(source, video, times, size, folder):
    path = folder / "screening.json"
    if path.is_file():
        stats = read(path)
        if len(stats.get("changed", [])) == len(times):
            return stats
    stats = screening.block_stats(source, 0, video, 0, len(times), size, folder / "screening")
    write(path, stats)
    return stats


def segment_review(source, video, variant, times, size, stats, owner, flags, index, folder, labels):
    """Six samples per second of the whole generated interval, plus frame-by-frame strips of every flag and join."""
    a, b = variant["happywan"]["segments"][index]["range"]
    name = f"K{index + 1:02d}"
    flags = screening.number(flags, name + "-")
    for flag in flags:
        flag["seconds"] = times[flag["frame"]] - times[0]
    own = [n for n in joins(owner) if join_segment(owner, n) == index]
    frames = sorted(periodic_frames(times, a, b, 1 / screening.SAMPLE_FPS))
    sheets = screening.triplet_sheets(source, video, frames, labels, size, folder / f"{name}-sheets")
    events = screening.strip_events(flags, own, stats, name + "-")
    strips = screening.strips(source, 0, video, 0, events, labels, size, stats["grid"], folder / f"{name}-strips")
    return {"id": name, "range": [a, b], "sample_fps": screening.SAMPLE_FPS, "sheets": sheets, "joins": own,
            "flags": flags, "strips": strips}


def frame_labels(times):
    return [f"#{n} {t:.2f}s" for n, t in enumerate(times)]


def change_take(action, job, source, variant, folder, index, reason, generation_id, approvals):
    from reskin.pipeline import reason_text

    if index is None or (action == "select-best") != bool(generation_id):
        raise ValueError("redo takes --segment and --reason; select-best also takes --generation-id")
    note = reason_text(reason)
    name = segment_ids(variant)[index]
    part = variant["happywan"]["segments"][index]
    identity = element_render.signature(source, part)
    part_folder = element_render.segment_folder(folder, index + 1, identity)
    path = part_folder / "request.json"
    request = read(path) if path.is_file() else {}
    if action == "redo":
        if request.get("status") != "succeeded":
            raise ValueError("render this segment before redoing it")
        try:
            element_render.reserve_submission(job, identity, source["sha256"], variant["id"], part["range"],
                                                check_only=True)
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}. Compare available takes with check and use select-best") from exc
        element_render.reject(part_folder, request, note)
        result = {"rejected": request["generation_id"]}
    else:
        if request.get("status") == "submitted":
            raise ValueError("finish collecting the submitted generation with render before selecting a take")
        found = element_render.candidates(folder, part["range"], source["sha256"])
        if generation_id not in found:
            raise ValueError(f"{name} has finished generations {', '.join(found) or 'none'}")
        element_render.select(part_folder, identity, part, found[generation_id], note)
        result = {"selected": generation_id}
    (folder / "render.json").unlink(missing_ok=True)
    approvals.pop(name, None)
    if action == "select-best":
        approvals[name] = {"select_best": generation_id, "reason": note}
    write(folder / "approvals.json", approvals)
    return {"segment": name, **result, "next": "render, then check"}


def command(action, job, state, variant, at=None, *, submit_only=False, segment=None, reason=None,
            generation_id=None, candidate=None, final_review=None, ref_workers=4, postprocess=None):
    """Run one element command for one variant. submit_only (render) only submits the HappyWan generations; Codex
    reference images are always generated synchronously."""
    if "happywan" not in variant:
        raise ValueError("this variant has no HappyWan plan: submit it again with plan --input")
    if action != "status":
        # Also block generation or publication from a legacy multi-target work order.
        target_rule.consistent([variant, *variant["happywan"]["segments"]])
    source = next(s for s in state["sources"] if s["id"] == variant["source"])
    folder = job / "elements" / variant["id"]
    output = folder / "render.mp4"
    receipt_path, checks_path = folder / "render.json", folder / "check.json"
    receipt = read(receipt_path) if receipt_path.exists() else {}
    checks = read(checks_path) if checks_path.exists() else {}
    selection = {k: variant[k] for k in ("targets", "target_selection", "motion_review", "replacement_key")
                 if k in variant}
    if action == "refs":
        jobs.check_source(source, content=True)
        return element_render.reference_images(source, variant["happywan"], workers=ref_workers)
    missing = [p for segment in variant["happywan"]["segments"] for p in segment["references"]
               if not Path(p).is_file()]
    if missing and action == "status":
        return {"next": "refs", "status": "awaiting reference images", "missing": missing}
    if missing:
        raise ValueError("missing reference images: run refs for planned Codex images or restore the supplied references")
    for name in variant["happywan"].get("image_tasks", {}):
        path = Path(name)
        task = path.with_name("request.json")
        if not task.is_file() or read(task).get("sha256") != sha(path):
            if action == "status":
                return {"next": "refs", "status": "reference image needs verification", "path": name}
            raise ValueError(f"run refs to verify the Codex reference: {path}")
    key = render_key(source, variant)
    rows = receipt.get("generations", [])
    current = (receipt.get("key") == key and output.is_file() and receipt["sha256"] == sha(output)
               and len(rows) == len(variant["happywan"]["segments"])
               and all(r.get("status") == "succeeded" and r.get("model") == element_render.MODEL
                       and r.get("generation_mode") == "edit" and r.get("generation_id")
                       and r.get("raw_sha256") and r.get("range") == seg["range"]
                       and r.get("key") == element_render.signature(source, seg)
                       for r, seg in zip(rows, variant["happywan"]["segments"])))
    if action == "render":
        if current and all(Path(g["raw"]).is_file() and sha(Path(g["raw"])) == g["raw_sha256"] for g in rows):
            return receipt
        return render(job, source, variant, key, output, submit_only=submit_only)
    review_key = digest([key, variant["review_frames"], selection, element_render.CASH_GUIDANCE])
    review_folder = folder / "review" / (review_key[:12] + "-" + str(receipt.get("sha256", ""))[:12])
    motion = motion_ranges(variant)
    prior_clips = checks.get("motion_clips", {})
    segments = variant["happywan"]["segments"]
    ids = segment_ids(variant)
    index = segment_index(variant, segment)
    rows = checks.get("segments", [])
    checked = bool(current and checks.get("render_sha256") == receipt["sha256"] and checks.get("key") == review_key
                   and checks.get("sheets") and all(Path(p).is_file() for p in checks["sheets"])
                   and all(motion_valid(prior_clips.get(name, {}), span, motion_path(review_folder, span))
                           for name, span in motion.items())
                   and [row.get("id") for row in rows] == ids and Path(checks.get("timeline", "")).is_file()
                   and [row.get("generation_id") for row in rows] == [g["generation_id"] for g in receipt["generations"]]
                   and all(map(delivery.evidence_ready, rows)))
    approvals_path = folder / "approvals.json"
    approvals = read(approvals_path) if approvals_path.exists() else {}
    generations = receipt.get("generations", []) if current else []
    # Review notes and extra inspection frames change the sheets, not an accepted picture.
    tokens = [segment_token(variant, i, generations, generations[i]["key"]) if current else None
              for i in range(len(segments))]

    def segment_ok(i):
        entry = approvals.get(ids[i], {})
        if not current:
            return False
        if entry.get("select_best") == generations[i]["generation_id"] and "token" not in entry:
            return True
        return entry.get("token") in (tokens[i], segment_token(variant, i, generations, review_key))

    approved = bool(checked and all(segment_ok(i) for i in range(len(segments))))
    final = folder / "final-review"
    survey = state.get("surveys", {}).get(source["id"], {})

    def final_context(flags):
        return digest([source, variant, receipt["sha256"], tokens, survey, flags, surfaces.VERSION])

    if action == "status":
        requests = []
        for number, part in enumerate(segments, 1):
            identity = element_render.signature(source, part)
            state_file = element_render.segment_folder(folder, number, identity) / "request.json"
            request = read(state_file) if state_file.is_file() else {}
            requests.append({"segment": ids[number - 1], "range": part["range"],
                             "status": request.get("status", "waiting"), "generation_id": request.get("generation_id"),
                             **({"error": request["error"]} if request.get("error") else {}),
                             "approved": segment_ok(number - 1),
                             "retries": len(request.get("history", [])) + len(request.get("failed_generation_ids", []))})
        progress = {"next": "assemble" if current else "render"}
        if checked and (final / "pending.json").is_file():
            progress = delivery.progress(final, final_context(delivery.segment_flags(rows)), folder / "delivery.json")
        if any(r["status"] == "stopped" for r in requests):
            progress = {"next": "stop"}
        return {"element": variant["element"], "replacement": variant["replacement"],
                **progress, **selection, "rendered": current, "checked": checked, "approved": approved,
                "segments": requests, "generation_ids": [r["generation_id"] for r in requests if r["generation_id"]]}
    if action in ("redo", "select-best"):
        return change_take(action, job, source, variant, folder, index, reason, generation_id, approvals)
    if not current:
        raise ValueError("run render for the current source and replacement asset first")
    if action == "check":
        if generation_id is None and at is None:
            for i, name in enumerate(ids):
                if segment_ok(i) and "select_best" in approvals[name] and "token" not in approvals[name]:
                    approvals[name]["token"] = tokens[i]
                    write(approvals_path, approvals)
        if checked and at is None and generation_id is None:
            for i, row in enumerate(rows):
                row["approved"] = segment_ok(i)
            checks.update(approved=approved,
                          open_flags=[f["id"] for row in rows if not row["approved"] for f in row["flags"]])
            write(checks_path, checks)
            return checks
        info = video_info(output)
        times = playback_times(output)
        size = (info["width"], info["height"])
        if at is not None:
            if not times[0] <= at < times[0] + info["duration"]:
                raise ValueError("--at must be within the source duration")
            return review.element_sheets(source["path"], output, [frame_near(times, at)], times, review_folder,
                                         full_size=True)
        labels = frame_labels(times)
        if generation_id is not None:
            if index is None:
                raise ValueError("--generation-id requires --segment V01:Kxx")
            found = element_render.candidates(folder, segments[index]["range"], source["sha256"])
            if generation_id not in found:
                raise ValueError(f"{ids[index]} has finished generations {', '.join(found) or 'none'}")
            alternative = [dict(g) for g in generations]
            alternative[index] = {**alternative[index], **found[generation_id]}
            alt_key = digest([key, [g["raw_sha256"] for g in alternative]])
            alt_folder = folder / "review" / f"alt-{ids[index]}-{alt_key[:12]}"
            alt = alt_folder / "render.mp4"
            if not alt.is_file():
                compose(source, variant, alternative, alt)
            stats = screen(source["path"], alt, times, size, alt_folder)
            owner = owners(variant, len(times))
            flagged, _ = element_flags(variant, stats, owner)
            row = segment_review(source["path"], alt, variant, times, size, stats, owner, flagged[index], index,
                                 alt_folder, labels)
            return {"generation_id": generation_id, "video": str(alt), "current": generation_id == generations[index]
                    ["generation_id"], **row}
        frames = sample_frames(variant, times)
        if any(end > len(times) for start, end in motion.values()):
            raise ValueError("motion_review interval exceeds source frame count")
        evidence = review.element_sheets(source["path"], output, frames, times, review_folder)
        if motion:
            evidence["motion_clips"] = motion_evidence(source["path"], output, motion, times, info, review_folder,
                                                      prior_clips)
        owner = owners(variant, len(times))
        stats = screen(source["path"], output, times, size, review_folder)
        flagged, thresholds = element_flags(variant, stats, owner)
        rows = []
        for i in range(len(segments)):
            row = segment_review(source["path"], output, variant, times, size, stats, owner, flagged[i], i,
                                 review_folder, labels)
            row.update(generation_id=generations[i]["generation_id"], token=tokens[i], approved=segment_ok(i))
            rows.append(row)
        flags = [f for row in rows for f in row["flags"]]
        evidence["timeline"] = screening.timeline(stats, variant["ranges"], joins(owner), flags, labels,
                                                  review_folder / "timeline.png", threshold=min(thresholds.values()))
        report = {**evidence, **selection, "key": review_key, "render_sha256": receipt["sha256"],
                  "approved": all(row["approved"] for row in rows), "element": variant["element"],
                  "replacement": variant["replacement"], "video": str(output),
                  "generation_ids": [g["generation_id"] for g in generations], "segments": rows,
                  "open_flags": [f["id"] for row in rows if not row["approved"] for f in row["flags"]]}
        write(checks_path, report)
        return report
    if action == "approve":
        if not checked:
            raise ValueError("run check and inspect its source/result pairs before approving")
        from reskin.pipeline import reason_text
        note = reason_text(reason) if reason is not None else None
        waiting = []
        for i in range(len(segments)) if index is None else [index]:
            flags = rows[i]["flags"]
            if segment_ok(i) and (index is None or note is None):
                continue
            if flags and note is None:
                waiting.append(f"{variant['id']}:{ids[i]} ({', '.join(f['id'] for f in flags)})")
                continue
            approvals[ids[i]] = {"token": tokens[i], "generation_id": generations[i]["generation_id"],
                                 **({"flags": [f["id"] for f in flags], "reason": note} if note else {})}
        if waiting:
            raise ValueError("screening flagged " + "; ".join(waiting) + ": inspect each flag's strip, then redo the "
                             "segment or approve --segment <segment> --reason \"<why each flag is acceptable>\"")
        write(approvals_path, approvals)
        return {"approved": all(segment_ok(i) for i in range(len(segments))),
                "segments": {ids[i]: segment_ok(i) for i in range(len(segments))}}
    if action in ("assemble", "publish"):
        if not checked:
            if action == "publish":
                raise ValueError("run assemble to prepare the current candidate and its checks")
            rows = command("check", job, state, variant)["segments"]
        destination = Path(state["delivery_dir"]) / (variant["name"] + ".mp4")
        for generation in generations:
            if sha(Path(generation["raw"])) != generation["raw_sha256"]:
                raise ValueError("HappyWan video changed since review; run render to restore it")
        flags = delivery.segment_flags(rows)
        context = final_context(flags)
        with runtime.locked(str(job / jobs.STATE)):
            latest = read(job / jobs.STATE)
            if variant not in latest["variants"] or latest.get("surveys", {}).get(source["id"], {}) != survey:
                raise ValueError("variant plan changed; render and review the current plan")
            if action == "publish":
                return delivery.publish(final, context, final_review, destination, folder / "delivery.json",
                                        cuts=delivery.survey_cuts(survey))
        original = Path(source["path"])
        info = video_info(original)
        actions = list(variant.get("motion_review", {}))
        targets = variant.get("targets", [variant])
        actions.extend(f"{t['element']} → {t['replacement']}" for t in targets)
        actions.extend(target_rule.product_actions(variant))
        stamps = packet_times(original)
        owner = owners(variant, len(stamps))
        seams = [int(stamps[n] * FPS + .5) for n in joins(owner) if min(owner[n - 1], owner[n]) >= 0]
        def exhausted(g):
            return element_render.submission_budget(job, g["key"], source["sha256"], variant["id"], g["range"])[0]

        return delivery.stage(final, original, context,
                              lambda path: compose(source, variant, generations, path, delivery=True), candidate,
                              size=(info["width"] + info["width"] % 2, info["height"] + info["height"] % 2),
                              audio_tracks=info["audio_tracks"], flags=flags, actions=list(dict.fromkeys(actions)),
                              card_seconds=survey.get("end_card_start"), segment_reports=rows, seams=seams,
                              surface_check=True, postprocess=postprocess, parts=generations, exhausted=exhausted)
    raise ValueError(f"unsupported elements command: {action}")


def dispatch(args, job, state):
    """Report each selected source or variant, allowing unrelated variants to finish independently."""
    style_options = any(getattr(args, name, None) for name in ("accept", "covers", "redo"))
    review_options = {name for name in ("segment", "reason", "generation_id") if getattr(args, name, None)}
    if args.command == "publish":
        review_options.discard("reason")
    if args.command == "plan":
        if args.only or style_options or review_options or args.at is not None:
            raise ValueError("elements plan takes --input with the job's variants")
        if args.input:
            order = read(args.input)
            with runtime.locked(str(job / jobs.STATE)):
                state = jobs.load(job)
                order.setdefault("surveys", state.get("surveys", {}))
                variants = variants_from_order(order, state["sources"], Path(state["delivery_dir"]), job)
                state["variants"] = variants
                state["surveys"] = order["surveys"]
                write(job / jobs.STATE, state)
        print(json.dumps({"variants": state["variants"], "notes": design_notes(state["variants"]),
                          "planned_segments": sum(len(v.get("happywan", {}).get("segments", []))
                         for v in state["variants"])}, ensure_ascii=False))
        return
    survey = args.command in ("analyze", "survey")
    if not survey and args.command not in ("refs", "render", "check", "approve", "redo", "select-best", "assemble", "publish",
                                            "status"):
        raise ValueError("elements uses analyze/survey, plan, refs, render, check, approve, redo, select-best and assemble")
    if style_options or (args.input and args.command != "publish"):
        raise ValueError("elements accepts --only to select variant IDs, or source IDs for analyze/survey")
    allowed = {"check": {"segment", "generation_id"}, "approve": {"segment", "reason"}, "redo": {"segment", "reason"},
               "select-best": {"segment", "reason", "generation_id"}}.get(args.command, set())
    if review_options - allowed:
        raise ValueError(f"{args.command} does not take --{', --'.join(sorted(review_options - allowed)).replace('_', '-')}")
    if args.command in ("redo", "select-best") and not args.segment:
        raise ValueError(f"{args.command} requires --segment V01:Kxx")
    if args.segment:
        owner = args.segment.split(":", 1)[0]
        if ":" not in args.segment or (args.only and set(args.only) != {owner}):
            raise ValueError("--segment names one variant's segment, such as V01:K02")
        args.only = [owner]
    if args.at is not None and args.command not in ("survey", "check"):
        raise ValueError("--at applies to survey or check")
    items = state["sources" if survey else "variants"]
    selected = set(args.only or [])
    unknown = selected - {item["id"] for item in items}
    if unknown:
        raise ValueError(f"unknown selection: {', '.join(sorted(unknown))}")
    if not items:
        if args.command == "status":
            print(json.dumps({"next": "plan", "status": "awaiting variant plan", "sources": [s["id"] for s in state["sources"]]}))
            return
        raise ValueError("survey the source, then run plan --input with its element variants")
    chosen = [item for item in items if not selected or item["id"] in selected]
    errors = []
    submit_only = getattr(args, "submit_only", False)
    failures = (ValueError, RuntimeError, OSError, KeyError)
    if args.command == "render" and len(chosen) > 1 and not submit_only:
        # A failed POST might have been accepted remotely. Never retry it in the collection pass.
        submitted = []
        for item in chosen:
            try:
                with runtime.locked(str(job / "elements" / item["id"])):
                    command("render", job, state, item, submit_only=True)
                submitted.append(item)
            except failures as exc:
                errors.append(f"{item['id']}: {exc}")
        chosen = submitted

    parallel_refs = args.command == "refs" and len(chosen) > 1

    def process(item):
        key = item["id"]
        try:
            if survey:
                jobs.check_source(item)
                result = video_info(item["path"])
                if args.command == "survey":
                    times = playback_times(item["path"])
                    if args.at is None:
                        frames = sorted(periodic_frames(times, 0, len(times), 3) | {len(times) - 1})
                    else:
                        if not times[0] <= args.at < times[0] + result["duration"]:
                            raise ValueError("--at must be within the source duration")
                        frames = [frame_near(times, args.at)]
                    result = review.element_sheets(item["path"], None, frames, times, job / "elements" / key / "survey",
                                                   full_size=args.at is not None)
            else:
                with nullcontext() if args.command == "status" else runtime.locked(str(job / "elements" / key)):
                    result = command(args.command, job, state, item, args.at, segment=args.segment,
                                     reason=args.reason, generation_id=args.generation_id,
                                     candidate=getattr(args, "candidate", None), submit_only=submit_only,
                                     postprocess=getattr(args, "postprocess", None),
                                     ref_workers=1 if parallel_refs else 4,
                                     final_review=delivery.review_input(args) if args.command == "publish" else None)
            print(json.dumps({"source" if survey else "variant": key, "result": result}, ensure_ascii=False), flush=True)
        except failures as exc:
            return f"{key}: {exc}"

    if parallel_refs:
        with ThreadPoolExecutor(max_workers=4) as pool:
            errors.extend(filter(None, pool.map(process, chosen)))
    else:
        errors.extend(filter(None, map(process, chosen)))
    if errors:
        raise ValueError("; ".join(errors))
