"""Assemble HappyWan overlaps and run the same delivery checks as the other video workflows."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from reskin import delivery, happywan, happywan_repair, seam_color, surfaces
from reskin.target import consistent, product_actions, protect_player
from reskin.common import (DELIVERY_CODEC, FFMPEG, FPS, color_args, digest, probe, read, run, sha,
                           video_info, write)


def normalize(index, info, frames, size, fit_frames=None):
    # Already generated 30–45 s takes remain usable. Only new requests have a 30 s limit.
    if fit_frames is not None and (type(fit_frames) is not int or
                                   not happywan.MIN_FRAMES <= fit_frames <= min(frames, 45 * FPS)):
        raise ValueError("invalid fit_frames for the recorded take")
    expected = fit_frames or frames
    if abs(info["duration"] * FPS - expected) > 6 or info["fps"] != FPS:
        raise ValueError("check take duration and 24 fps clock before aligning")
    if abs(info["width"] * size[1] / (info["height"] * size[0]) - 1) > .03:
        raise ValueError("take aspect ratio does not match the source")
    # HappyWan often samples 4k + 1 frames, e.g. 645 frames from a 648-frame reference.
    return (f"[{index}:v]{clock_filter(info, frames)}"
            f"scale={size[0]}:{size[1]}:flags=lanczos,setsar=1,format=yuv420p,"
            f"tpad=stop_mode=clone:stop_duration=1,trim=end_frame={frames},setpts=N[v{index}]")


def clock_filter(info, frames):
    return f"settb=1/{FPS},setpts=floor(N*{frames}/{info['frames']}),fps={FPS},"


def match_dissolve(filters, left, right, start, length, previous, index):
    """Measure identical source ticks in both takes, even after restoring fitted durations."""
    def sample(part):
        a, b = part["range"]
        info = video_info(Path(part["raw"]))
        clock = clock_filter(info, b-a) + "tpad=stop_mode=clone:stop_duration=1,"
        return seam_color.sample(part["raw"], start-a, length, clock=clock)

    delta = seam_color.estimate(sample(left), sample(right))
    if not any(delta):
        return previous, f"v{index}"
    labels = (f"matchL{index}", f"matchR{index}")
    for name, label, incoming, pos in ((previous, labels[0], False, start),
                                       (f"v{index}", labels[1], True, start-right["range"][0])):
        adjustment = seam_color.ramp(delta, pos, pos+length-1, incoming=incoming)
        filters.append(f"[{name}]null{adjustment}[{label}]")
    return labels


def choose_transition(left, right, window, length):
    """Minimize disagreement and motion across a surveyed continuous interval, on matching ticks."""
    import numpy as np

    lo, hi = window
    if not right["range"][0] <= lo < hi <= left["range"][1] or not 2 <= length <= hi - lo:
        raise ValueError("transition window is outside the common source interval")

    first = video_info(Path(left["raw"]))
    scale = 224 / max(first["width"], first["height"])
    w, h = [max(2, round(first[k] * scale / 2) * 2) for k in ("width", "height")]

    def preview(part):
        a, b = part["range"]
        path = Path(part["raw"])
        # Limit memory for a long overlap, keeping the original aspect ratio.
        info = video_info(path)
        graph = normalize(0, info, b-a, (w, h), part.get("fit_frames"))
        graph += f";[v0]trim=start_frame={lo-a}:end_frame={hi-a}[small]"
        data = run([FFMPEG, "-v", "error", "-i", path, "-filter_complex", graph, "-map", "[small]",
                    "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], binary=True)
        return np.frombuffer(data, dtype=np.uint8).reshape(hi-lo, h, w, 3).astype(np.float32)

    a, b = preview(left), preview(right)
    error = np.abs(a - b)
    _, h, w, _ = error.shape
    cost = error.mean(axis=(1, 2, 3)) + .45 * error[:, h//5:4*h//5, w//4:3*w//4].mean(axis=(1, 2, 3))
    # Small, rapidly moving objects (e.g. airborne plates) can ghost even when the room is still.
    cost += .2 * np.percentile(error.mean(axis=3), 97, axis=(1, 2))
    for frames in (a, b):
        motion = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2, 3))
        cost[1:] += .35 * motion
    return lo + int(np.argmin(np.convolve(cost, np.ones(length), "valid")))


def graph(parts, size):
    """Return filters and the actual overlap entry, middle and exit ticks for final-MP4 screening."""
    filters, seams = [], []
    previous = "v0"
    end = last_exit = 0
    for i, part in enumerate(parts):
        a, b = part["range"]
        if not (type(a) is int and type(b) is int and 0 <= a < b and b > end) or (not i and a):
            raise ValueError("ordered 24 fps ranges must begin at zero and advance")
        filters.append(normalize(i, video_info(Path(part["raw"])), b - a, size, part.get("fit_frames")))
        if i:
            joined = f"joined{i}"
            if part.get("hard_cut"):
                if a != end:
                    raise ValueError("a hard cut must have consecutive, non-overlapping ranges")
                filters.append(f"[{previous}][v{i}]concat=n=2:v=1:a=0[{joined}]")
                last_exit = a
            else:
                start, length = part["dissolve"]
                if start == "auto":
                    start = choose_transition(parts[i-1], part, part["window"], length)
                if type(start) is not int or type(length) is not int or start < last_exit or a <= parts[i-1]["range"][0]:
                    raise ValueError("overlapping transitions or invalid frame positions")
                if not a <= start < start + length <= end or length < 2:
                    raise ValueError("a dissolve needs at least two shared frames inside a continuous shot")
                labels = match_dissolve(filters, parts[i-1], part, start, length, previous, i)
                filters.append(happywan.dissolve((0, end), (a, b), start, length, joined, labels))
                last_exit = start + length
                seams.extend([start, start + length // 2, last_exit])
            previous = joined
        end = b
    if not parts:
        raise ValueError("no HappyWan takes")
    filters.append(f"[{previous}]settb=1/{FPS},setpts=N[game]")
    return filters, seams


def compose(source, parts, filters, size, output):
    streams = probe(source)
    count = round(video_info(source, streams)["duration"] * FPS)
    card = parts[-1]["range"][1]
    args = [FFMPEG, "-y", "-v", "error"]
    for part in parts:
        args.extend(["-i", part["raw"]])
    args.extend(["-i", source])
    graph_parts = filters.copy()
    label = "game"
    if card < count:
        graph_parts.append(f"[{len(parts)}:v]fps={FPS},tpad=stop_mode=clone:stop_duration=1,"
                           f"trim=start_frame={card}:end_frame={count},setpts=PTS-STARTPTS,"
                           f"scale={size[0]}:{size[1]},setsar=1,format=yuv420p[tail]")
        graph_parts.append("[game][tail]concat=n=2:v=1:a=0[out]")
        label = "out"
    run([*args, "-filter_complex", ";".join(graph_parts), "-map", f"[{label}]", "-map", f"{len(parts)}:a?",
         *DELIVERY_CODEC, *color_args(streams), output])


def exhausted(part):
    raw = Path(part["raw"]).resolve()
    ledger = raw.parent / "attempts.json"
    rows = read(ledger) if ledger.is_file() else []
    return (len({r["generation_id"] for r in rows if r.get("generation_id") and not r.get("timed_out")}) >= happywan.MAX_RETRIES + 1
            and rows[-1]["status"] == "succeeded"
            and all(r["status"] in {"failed", "succeeded"} for r in rows)
            and any(r.get("raw_sha256") == sha(raw) and r["status"] == "succeeded" for r in rows))


def finish(plan, folder, candidate=None, review=None, *, defer_restore=False):
    source = Path(plan["source"])
    parts = plan["parts"]
    # A manually assembled plan may point at takes from different variant directories.
    # Include their recorded target even if the caller passed only a raw filename.
    declarations = [plan, *parts]
    for part in parts:
        take_dir = Path(part["raw"]).resolve().parent
        manifest = take_dir.parent / "target.json"
        if (take_dir / "attempts.json").is_file():
            happywan.check_stopped(take_dir.parent)
            for take in read(take_dir / "attempts.json"):
                if take.get("raw") and Path(take["raw"]).resolve() == Path(part["raw"]).resolve():
                    protect_player(take.get("prompt", ""))
            if manifest.is_file():
                declarations.append(read(manifest))
    target = consistent(declarations)
    if plan.get("foreground_mask") and not plan.get("postprocess"):
        raise ValueError("foreground_mask requires an explicit postprocess exception")
    info = video_info(source)
    size = tuple(plan.get("size", [info["width"], info["height"]]))
    filters, seams = graph(parts, size)
    card = parts[-1]["range"][1]
    if card > round(info["duration"] * FPS):
        raise ValueError("planned edit extends beyond the source")
    dissolves = list(zip(seams[::3], seams[2::3]))
    inputs = [plan, sha(source), [sha(Path(p["raw"])) for p in parts], filters, dissolves]
    mask = plan.get("foreground_mask") if target else None
    if target:
        inputs.extend([target, surfaces.VERSION, sha(Path(mask)) if mask else None])
    context = digest(inputs)
    if review is not None:
        if candidate is not None:
            raise ValueError("stage the candidate before publishing")
        cuts = [part["range"][0] for part in parts if part.get("hard_cut")]
        return delivery.publish(folder, context, review, Path(plan["destination"]), folder / "delivery.json", cuts=cuts)
    result = delivery.stage(folder, source, context,
                            lambda out: compose(source, parts, filters, size, out), candidate, size=size,
                            audio_tracks=info["audio_tracks"], flags={}, actions=plan["actions"] + product_actions(target),
                            card_seconds=card / FPS, seams=seams, dissolves=dissolves, surface_check=bool(target),
                            postprocess=plan.get("postprocess"), parts=parts, exhausted=exhausted,
                            defer_restore=defer_restore, foreground_mask=mask)
    diagnosis = happywan_repair.diagnose(plan, result, seams)
    write(folder / "repair-plan.json", diagnosis)
    return {**result, "diagnosis": diagnosis}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("plan", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--candidate", type=Path)
    p.add_argument("--publish", type=Path, help="completed review JSON")
    p.add_argument("--repair", action="store_true", help="compare native takes and joins; postprocessing requires a plan exception")
    p.add_argument("--alternative-candidate", type=Path, action="append", default=[],
                   help="alternate final encode for --repair --candidate, repeatable")
    args = p.parse_args()
    if args.repair and args.publish or args.alternative_candidate and not args.repair:
        p.error("--repair is separate from --publish and required for --alternative-candidate")
    if args.repair:
        result = happywan_repair.repair(read(args.plan), args.folder, candidate=args.candidate,
                                        alternatives=args.alternative_candidate)
    else:
        result = finish(read(args.plan), args.folder, args.candidate, read(args.publish) if args.publish else None)
    if isinstance(result, dict):
        print(json.dumps({key: result[key] for key in ("candidate", "review_page", "template", "repairs",
                                                       "surface_report", "surface_repair", "diagnosis", "selected_plan") if key in result}))
    else:
        print(json.dumps(result))
