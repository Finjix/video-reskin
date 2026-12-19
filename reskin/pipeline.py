"""Command-line entry point and the style workflow: survey, plan, references, render, review, assembly."""
from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from reskin import codex_image, delivery, happywan, job as JOB, review, runtime, screening, seam_color
from reskin.common import (DELIVERY_CODEC, FFMPEG, FPS, ROOT, VIDEO_MIN_SECONDS, color_args, digest,
                           probe, read, run, sha, video_info, write)

MAX_FRAMES = happywan.MAX_FRAMES
MIN_FRAMES = happywan.MIN_FRAMES
SLIVER = 12                    # frames: gameplay this short between original stretches is survey timing noise
MAX_RETRIES = happywan.MAX_RETRIES
SHORT_SIDE = 1080              # working copies at most, deliveries exactly
CRF = 16                       # every intermediate x264 encode
IMAGE_MODEL = "codex-image_gen"           # Codex's built-in image_gen (reskin/codex_image.py)
ASPECTS = {"9:16": 9 / 16, "16:9": 16 / 9, "3:4": 3 / 4, "4:3": 4 / 3, "1:1": 1.0, "2:3": 2 / 3, "3:2": 3 / 2,
           "4:5": 4 / 5, "5:4": 5 / 4}
UPLOAD_LIMIT = 8_000_000       # bytes: a larger PNG is uploaded as a JPEG


def prompt(kind):
    prompts = read(ROOT / "assets/prompts.json")
    if kind == "styles":
        for style in prompts[kind].values():
            for key in ("image", "video", "target"):
                style[key] += " " + prompts["style_player"]
    return prompts[kind]


def look(job):
    """The job style's prompts: its target description and its image and video prompts."""
    return prompt("styles")[read(job / JOB.STATE)["style"]]


def style_picture(job, *, continuation=False):
    """Keep the realistic example in slot 2. Dark continuations use the accepted frames."""
    style = read(job / JOB.STATE)["style"]
    if style == "realistic":
        return ROOT / "assets/styles/realistic.png"
    if continuation:
        return None
    path = ROOT / "assets/styles" / (style + ".jpg")
    return path if path.is_file() else None


def target_size(width, height):
    """The delivery size: SHORT_SIDE on the short side, the source's aspect, even dimensions."""
    if width >= height:
        return round(SHORT_SIDE * width / height / 2) * 2, SHORT_SIDE
    return SHORT_SIDE, round(SHORT_SIDE * height / width / 2) * 2


def working_size(width, height):
    """The working-copy size: the source size with even dimensions, scaled down to SHORT_SIDE on the short side."""
    if min(width, height) > SHORT_SIDE:
        return target_size(width, height)
    return width // 2 * 2, height // 2 * 2


def aspect_for(width, height):
    """The nearest aspect preset; generated stills are cropped to it."""
    ratio = width / height
    return min(ASPECTS, key=lambda name: abs(ASPECTS[name] / ratio - 1))


def upload_copy(path):
    """The picture as sent: the PNG itself, or a JPEG (quality 95) when the PNG is too large."""
    if path.stat().st_size <= UPLOAD_LIMIT:
        return path
    out = path.with_name(path.stem + ".jpg")
    if not out.is_file() or out.stat().st_mtime < path.stat().st_mtime:
        from PIL import Image
        with Image.open(path) as image:
            image.convert("RGB").save(out, quality=95, subsampling=0)
    return out


def ff(args, output):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(output.stem + ".partial" + output.suffix)
    run([FFMPEG, "-v", "error", "-y", *args, partial])
    partial.replace(output)
    return output


def codec(preset="fast"):
    return ["-c:v", "libx264", "-preset", preset, "-crf", str(CRF), "-pix_fmt", "yuv420p"]


def encode(filters, *, preset="fast"):
    return ["-vf", filters, "-an", *codec(preset)]


def still(source, frame, out):
    return ff(["-i", source, "-vf", f"select=eq(n\\,{frame})", "-frames:v", "1"], out)


def load(job):
    state = JOB.load(job)
    if state.get("schema") != JOB.SCHEMA or state.get("model") != happywan.MODEL:
        raise ValueError("unsupported job schema or model: init a new HappyWan job in a separate directory")
    return state


def saved(job, name, default=None):
    path = job / (name + ".json")
    return read(path) if path.is_file() else ({} if default is None else default)


def put(job, name, value):
    write(job / (name + ".json"), value)
    return value


def working(job, sid):
    return job / "work" / f"{sid}-24.mp4"


def reason_text(reason):
    text = (reason or "").strip()
    if not text:
        raise ValueError("--reason needs a short explanation")
    return text


def service_failure(job, key, generation_id, error, *, timed_out=False):
    """Keep failed submissions on record alongside the segment's shared submission count."""
    rows = saved(job, f"service-failures/{key}", [])
    rows.append({"generation_id": generation_id, "error": str(error), "timed_out": timed_out})
    put(job, f"service-failures/{key}", rows)
    return rows


def analyze(job, state, sid):
    source = next(s for s in state["sources"] if s["id"] == sid)
    out = working(job, sid)
    if not out.is_file():
        info = video_info(source["path"])
        width, height = working_size(info["width"], info["height"])
        ff(["-i", source["path"], *encode(f"fps={FPS},scale={width}:{height}:flags=lanczos,setsar=1", preset="slow")],
           out)
    return put(job, f"catalog/{sid}", video_info(out))


def frame_at(seconds, count):
    if not math.isfinite(seconds) or not 0 <= seconds < count / FPS:
        raise ValueError(f"time must be within the clip (0 to {count / FPS:g} seconds)")
    return min(count - 1, round(seconds * FPS))


def survey(job, state, sid, at=None):
    source = working(job, sid)
    info = (source.is_file() and saved(job, f"catalog/{sid}")) or analyze(job, state, sid)
    folder = job / "review" / f"{sid}-survey"
    if at is not None:
        frame = frame_at(at, info["frames"])
        return {"at": frame / FPS, "image": str(still(source, frame, folder / f"frame-{frame}.png"))}
    return {"source_video": str(source), "duration": info["frames"] / FPS,
            **review.sheets(source, 0, info["frames"], (info["width"], info["height"]), folder)}


def split_run(a, b, candidates):
    """The fewest segments of at most MAX_FRAMES and, when a run needs several, none under MIN_FRAMES. Each cut is
    the latest semantic candidate in the last seven seconds before the limit, else the run is split evenly."""
    result = []
    while a < b:
        count = math.ceil((b - a) / MAX_FRAMES)
        if count == 1:
            end = b
        else:
            hi = min(a + MAX_FRAMES, b - (count - 1) * MIN_FRAMES)
            lo = max(a + MIN_FRAMES, b - (count - 1) * MAX_FRAMES)
            options = [c for c in candidates if max(lo, hi - 7 * FPS) <= c <= hi]
            end = max(options) if options else min(hi, max(lo, a + round((b - a) / count)))
        result.append([a, end])
        a = end
    return result


def build_plan(info, survey):
    total = info["frames"]

    def frame(t):
        return min(total, max(0, round(float(t) * FPS)))
    originals = [[frame(x["start"]), frame(x["end"])] for x in survey["non_game"]]
    card = frame(survey["end_card_start"])
    if card < total:
        originals.append([card, total])
    merged = []
    for a, b in sorted(originals):
        if b <= a:
            continue
        if merged and a - merged[-1][1] < SLIVER:
            merged[-1][1] = max(b, merged[-1][1])
        else:
            merged.append([a, b])
    if merged and merged[0][0] < SLIVER:
        merged[0][0] = 0
    if merged and total - merged[-1][1] < SLIVER:
        merged[-1][1] = total
    cuts = [frame(x["time"]) for x in survey["cuts"]]
    hard = {frame(x["time"]) for x in survey["cuts"] if x["kind"] == "hard_cut"}
    segments, pos = [], 0
    for a, b in [*merged, [total, total]]:
        for start, end in split_run(pos, a, cuts):
            segments.append({"id": f"K{len(segments) + 1:02d}", "frames": [start, end],
                             "continuous": bool(segments and segments[-1]["frames"][1] == start and start not in hard)})
        pos = b
    return {"total": total, "segments": segments, "originals": merged}


def save_plan(job, sid, survey=None):
    info = saved(job, f"catalog/{sid}")
    if not info:
        raise ValueError("run analyze first")
    key = f"survey/{sid}"
    previous = saved(job, key)
    if survey is None:
        if not previous:
            raise ValueError("run survey and submit its findings with plan --input")
        survey = previous
    if not isinstance(survey, dict):
        raise ValueError("expected a survey object")
    survey = {"non_game": [], "end_card_start": info["frames"] / FPS, "cuts": [], "inventory": [], **survey}
    ids = [item["id"] for item in survey["inventory"]]
    if len(ids) != len(set(ids)):
        raise ValueError("survey inventory IDs must be unique")
    plan = build_plan(info, survey)
    if previous and saved(job, f"plans/{sid}") != plan and any(
        next((job / folder).glob(f"{sid}-K*.json"), None)
        for folder in ("state", "image-tasks", "references")
    ):
        raise ValueError("these cuts move existing segment boundaries; start a new job for a different timeline")
    put(job, key, survey)
    return put(job, f"plans/{sid}", plan)


def record(job, sid, seg):
    row = saved(job, f"state/{sid}-{seg['id']}")
    if any(x.get("generation_id") and (x.get("model"), x.get("generation_mode")) != (happywan.MODEL, happywan.MODE)
           for x in [row, *row.get("history", [])]):
        raise ValueError("unverified video model in saved render; initialize a separate HappyWan job")
    return row


def predecessor(job, sid, plan, seg):
    """The generation a continuing segment follows, or None."""
    i = plan["segments"].index(seg)
    return record(job, sid, plan["segments"][i - 1]).get("generation_id") if seg["continuous"] and i else None


def check_token(job, sid, plan, seg, generation_id=None):
    previous = predecessor(job, sid, plan, seg)
    return digest([generation_id or record(job, sid, seg).get("generation_id"), previous, seg["frames"]])


def approved(job, sid, plan, seg):
    r = record(job, sid, seg)
    return bool(r.get("generation_id") and r.get("approved") == check_token(job, sid, plan, seg))


def ready(job, sid, plan, seg):
    # A hard cut or original insert starts an independent shot.
    while seg["continuous"]:
        prev = plan["segments"][plan["segments"].index(seg) - 1]
        if not approved(job, sid, plan, prev):
            raise ValueError(f"waiting for {sid}:{prev['id']}: check and approve first")
        seg = prev


def tail_images(job, sid, plan, seg, previous):
    prev = plan["segments"][plan["segments"].index(seg) - 1]
    key = f"{sid}-{seg['id']}"
    folder = job / "review" / f"{key}-tail-{previous}"
    tail = folder / f"{key}-tail.png"
    first = folder / "first-source.png"
    if not tail.is_file():
        still(job / "ai" / f"{sid}-{prev['id']}.mp4", prev["frames"][1] - prev["frames"][0] - 1, tail)
    if not first.is_file():
        still(working(job, sid), seg["frames"][0], first)
    return {"tail": str(tail), "first": str(first)}


def image_paths(job, rid):
    folder = job / "references"
    return {"original": str(folder / f"{rid}-source.png"), "result": str(folder / f"{rid}.png")}


def convert(job, sid, rid, at, inventory, available):
    """Generate one full-frame reference and return its inspection images or accepted coverage."""
    images = image_paths(job, rid)
    full, out = Path(images["original"]), Path(images["result"])
    if not full.is_file():
        still(working(job, sid), at, full)
    task = saved(job, f"image-tasks/{rid}")
    if not out.is_file():
        needed = {x["id"] for x in inventory}
        example = style_picture(job, continuation=bool(available))
        limit = 14 if example else 15  # Image 1 is always the source frame.
        selected = []
        for ref in reversed(available):
            if needed.intersection(ref["covers"]):
                selected.append(ref)
                needed.difference_update(ref["covers"])
            if not needed or len(selected) == limit:
                break
        selected = selected or available[-1:]
        ids = [ref["id"] for ref in selected]
        looks = [example] if example else []
        looks.extend(Path(ref["path"]) for ref in selected)
        info = saved(job, f"catalog/{sid}")
        threads = []
        try:
            codex_image.generate(look(job)["image"], out, [upload_copy(p) for p in [full, *looks]],
                                 aspect=aspect_for(info["width"], info["height"]), on_thread=threads.append)
        except codex_image.ImageFailed as error:
            service_failure(job, rid, threads[-1] if threads else None, error)
            raise RuntimeError(f"{error}; recorded as a service failure: rerun refs to generate again") from None
        # the Codex thread id names this generation (refs --accept takes it)
        task = put(job, f"image-tasks/{rid}", {"generation_id": threads[-1] if threads else sha(out)[:16],
                                                "model": IMAGE_MODEL, "dependencies": ids,
                                                **({"style_picture": example.name, "style_sha256": sha(example)}
                                                   if example else {})})
    coverage = saved(job, f"references/{rid}-coverage")
    entry = {"id": rid, "path": str(out), "at": at / FPS, "dependencies": task.get("dependencies", []),
             "generation_id": task["generation_id"]}
    if coverage.get("sha256") != sha(out):
        return {**entry, "status": "inspect_reference", "target_style": look(job)["target"],
                "images": images, "inventory": inventory}
    if not coverage["ok"]:
        raise ValueError(f"reference {rid} failed: {coverage['note']}; run refs --redo")
    return {**entry, "covers": coverage["covers"]}


def accept_reference(job, frame_ids, generation_id, covers, inventory):
    for rid in frame_ids:
        if saved(job, f"image-tasks/{rid}").get("generation_id") != generation_id:
            continue
        images = image_paths(job, rid)
        if not all(Path(p).is_file() for p in images.values()):
            raise ValueError("run refs to prepare the reference images first")
        if not set(covers) <= {item["id"] for item in inventory}:
            raise ValueError("--covers must list inventory IDs for this segment")
        key = f"references/{rid}-coverage"
        old = saved(job, key)
        checksum = sha(Path(images["result"]))
        if old.get("sha256") == checksum:
            if not old["ok"]:
                raise ValueError(f"reference {rid} failed: run refs --redo")
            if set(old["covers"]) != set(covers):
                raise ValueError(f"reference {rid} already has recorded coverage")
            return
        put(job, key, {"ok": True, "covers": list(dict.fromkeys(covers)), "sha256": checksum})
        return
    raise ValueError("unknown reference generation; use the generation_id printed by refs")


def refs(job, sid, plan, seg, selection=None, accept=None, covers=()):
    ready(job, sid, plan, seg)
    key = f"{sid}-{seg['id']}"
    previous = predecessor(job, sid, plan, seg)
    existing = saved(job, f"references/{key}")
    if (selection is None and not accept and existing
            and saved(job, f"references/{key}-dependency").get("previous") == previous
            and all(Path(r["path"]).is_file() for r in existing)):
        return existing
    survey = saved(job, f"survey/{sid}")
    a, b = seg["frames"]
    inventory = [x for x in survey["inventory"] if x["start"] < b / FPS and x["end"] > a / FPS]
    registry_key = f"references/{sid}-registry"
    registry = {r["id"]: r for r in saved(job, registry_key, []) if Path(r["path"]).is_file()}
    selection_key = f"references/{key}-frames"
    supplied = selection is not None
    if supplied:
        if not isinstance(selection, dict):
            raise ValueError("reference selection must be a JSON object")
        selection = {**selection, "previous": previous}
    else:
        selection = saved(job, selection_key)
    if not selection or selection.get("previous") != previous:
        if accept:
            raise ValueError("select reference frames first")
        return {"status": "select_frames", "source_range": [a / FPS, b / FPS], "inventory": inventory,
                "references": list(registry.values()),
                "continuity_images": tail_images(job, sid, plan, seg, previous) if previous else None}

    use_tail = selection.get("use_tail", False)
    if not isinstance(use_tail, bool) or use_tail and not previous:
        raise ValueError("use_tail requires a continuous predecessor")
    frames = selection.get("frames", [])
    ids = selection.get("references", [])
    if not isinstance(frames, list) or not isinstance(ids, list):
        raise ValueError("frames and references must be lists")
    if any(not isinstance(rid, str) or rid not in registry for rid in ids) or len(set(ids)) != len(ids):
        raise ValueError("invalid existing video reference IDs")
    times = [round(float(spec["at"] if isinstance(spec, dict) else spec) * FPS) for spec in frames]
    if any(not a <= at < b for at in times):
        raise ValueError("reference times must be within the segment on the source timeline")
    if not use_tail:
        times.insert(0, a)
    frame_ids = {f"{key}-f{at}": at for at in times}
    if len(set(ids) | frame_ids.keys()) + use_tail > happywan.MAX_IMAGES:
        raise ValueError("a segment supports at most 50 reference images")
    if supplied:
        (job / f"references/{key}.json").unlink(missing_ok=True)
        put(job, selection_key, selection)
    if accept:
        accept_reference(job, frame_ids, accept, covers, inventory)

    chosen = []
    if use_tail:
        tail = tail_images(job, sid, plan, seg, previous)["tail"]
        chosen.append({"id": key + "-tail", "path": tail, "covers": [],
                       "at": a / FPS})
    for rid, at in frame_ids.items():
        entry = registry.get(rid)
        if entry is None:
            available = [*registry.values(), *(ref for ref in chosen if ref["id"] not in registry)]
            entry = convert(job, sid, rid, at, inventory, available)
            if entry.get("status") == "inspect_reference":
                return entry
            registry[rid] = entry
            put(job, registry_key, list(registry.values()))
        chosen.append(entry)
    chosen += [registry[rid] for rid in ids if rid not in frame_ids]
    missing = {x["id"] for x in inventory} - {x for r in chosen for x in r["covers"]}
    if missing:
        raise ValueError(f"reference coverage incomplete: {sorted(missing)}; update the selection with refs --input")
    put(job, f"references/{key}-dependency", {"previous": previous})
    return put(job, f"references/{key}", chosen)


def normalize(job, sid, seg, raw, *, input_frames=None, output=None):
    """The generated clip at the segment's frame count: one constant retime without motion warping; short-clip
    padding trimmed."""
    a, b = seg["frames"]
    speed = (input_frames or max(MIN_FRAMES, b - a)) / FPS / video_info(raw)["duration"]
    return ff(["-i", raw, *encode(f"setpts=PTS*{speed:.10f},fps={FPS},tpad=stop_mode=clone:stop_duration=1"),
               "-frames:v", str(b - a)], output or job / "ai" / f"{sid}-{seg['id']}.mp4")


def collect_render(job, sid, seg, r):
    """Recover the local clip from the saved download or generation ID, without submitting again."""
    key = f"{sid}-{seg['id']}"
    raw = job / "raw" / f"{key}-{r['generation_id']}.mp4"
    if not raw.is_file() or (r.get("raw_sha256") and sha(raw) != r["raw_sha256"]):
        lumos, net = runtime.require_lumos()
        try:
            result = lumos.wait(r["generation_id"], timeout=None)
        except lumos.GenerationFailed as error:
            happywan.verify(error.generation, r["generation_id"], failed=True)
            timed_out = happywan.is_timeout(error.generation)
            failures = service_failure(job, key, r["generation_id"], error, timed_out=timed_out)
            failed = {k: v for k, v in r.items() if k not in ("generation_id", "status", "prompt")}
            failed.update(failed_at=time.time(), submissions=r.get("submissions", len(r.get("history", [])) + 1))
            if timed_out:
                failed["submissions"] -= 1
                failed["retries"] = max(0, failed["submissions"] - 1)
            if happywan.timeout_exhausted(failures) or failed["submissions"] >= MAX_RETRIES + 1:
                failed.update(status="stopped", error=str(error), failed_generation_id=r["generation_id"])
            put(job, f"state/{key}", failed)
            raise happywan.ConfirmedFailure(f"{error}; recorded as a service failure") from error
        happywan.verify(result, r["generation_id"])
        net.download(lumos.result_urls(result)[0], raw)
    result = normalize(job, sid, seg, raw, input_frames=r.get("input_frames"))
    r.update(status="done", raw_sha256=sha(raw), video_sha256=sha(result))
    return put(job, f"state/{key}", r)


def render_available(job, sid, seg, r):
    video = job / "ai" / f"{sid}-{seg['id']}.mp4"
    return bool(r.get("status") == "done" and r.get("generation_id") and video.is_file()
                and (not r.get("video_sha256") or sha(video) == r["video_sha256"]))


def render(job, sid, plan, seg, *, submit_only=False, recover_id=None):
    while True:
        for part in plan["segments"]:
            state = record(job, sid, part)
            if state.get("status") == "stopped":
                raise RuntimeError(happywan.stopped(f"{sid}-{part['id']}", state["failed_generation_id"], state["error"]))
        try:
            return render_once(job, sid, plan, seg, submit_only=submit_only, recover_id=recover_id)
        except happywan.ConfirmedFailure:
            recover_id = None


def render_once(job, sid, plan, seg, *, submit_only, recover_id):
    ready(job, sid, plan, seg)
    key = f"{sid}-{seg['id']}"
    r = record(job, sid, seg)
    if r.get("frames") and r["frames"] != seg["frames"]:
        raise ValueError("segment frames changed: explicitly redo this segment")
    previous = predecessor(job, sid, plan, seg)
    if recover_id:
        if r.get("status") != "submitting" or r.get("after") != previous:
            raise ValueError("recovery requires an unacknowledged submission for this segment")
        happywan.recover(recover_id, r["prompt"], r.get("history", []))
        r.update(status="submitted", generation_id=recover_id)
        put(job, f"state/{key}", r)
    if r.get("status") == "submitting":
        raise ValueError("unacknowledged HappyWan submission; use render --segment with --generation-id to recover")
    if r.get("status") == "submitted" and r.get("after") == previous:
        return r if submit_only else collect_render(job, sid, seg, r)
    references = saved(job, f"references/{key}", [])
    basis = digest([previous, [[x["id"], x.get("generation_id")] for x in references]])
    if r.get("status") == "done" and r.get("after") == previous and (
            not references or approved(job, sid, plan, seg) or r.get("references") == basis):
        return r if render_available(job, sid, seg, r) or submit_only else collect_render(job, sid, seg, r)
    if not references or saved(job, f"references/{key}-dependency").get("previous") != previous:
        raise ValueError("run refs first")

    attempts = r.get("submissions", len(r.get("history", [])) + bool(r.get("generation_id")))
    if attempts >= 1 + MAX_RETRIES:
        raise ValueError(f"HappyWan exhausted the initial edit and {MAX_RETRIES} retries; select a completed take")
    a, b = seg["frames"]
    clip = job / "segments" / f"{key}.mp4"
    input_frames = max(MIN_FRAMES, b - a)
    if input_frames > MAX_FRAMES:
        raise ValueError("replan this segment before submission: HappyWan inputs must be at most 30 seconds")
    happywan.wait_for_retry(r.pop("failed_at", None))
    lumos, _ = runtime.require_lumos()
    if not clip.is_file() or video_info(clip)["frames"] != input_frames:
        ff(["-ss", str(a / FPS), "-i", working(job, sid),
            *encode(f"fps={FPS},trim=end_frame={b - a},tpad=stop_mode=clone:stop_duration={VIDEO_MIN_SECONDS}"),
            "-frames:v", str(input_frames)], clip)
    if clip.stat().st_size > happywan.MAX_BYTES:
        raise ValueError("reference clip exceeds upload limit")
    uses_tail = references[0]["id"] == f"{key}-tail"
    text = look(job)["video"] + (" " + prompt("continuation") if uses_tail else "")
    text += "\n" + happywan.guidance(style=True)
    video = lumos.upload(clip, "video-to-video")
    images = [lumos.upload(upload_copy(Path(x["path"])), "video-to-video") for x in references]
    if r.get("generation_id"):
        attempt = {**{k: v for k, v in r.items() if k != "history"}, "superseded": "references changed"}
        r = {"history": [*r.get("history", []), attempt]}
    r.update(model=happywan.MODEL, generation_mode=happywan.MODE, submissions=attempts + 1,
             status="submitting", prompt=text, frames=seg["frames"], retries=attempts,
             references=basis, after=previous, input_frames=input_frames)
    put(job, f"state/{key}", r)
    gid = happywan.submit(lumos, video, images, text)
    r.update(generation_id=gid, status="submitted")
    put(job, f"state/{key}", r)
    return r if submit_only else collect_render(job, sid, seg, r)


def pieces(plan):
    rows = [{"frames": x, "original": True} for x in plan["originals"]]
    rows += [{**s, "original": False} for s in plan["segments"]]
    return sorted(rows, key=lambda r: r["frames"][0])


def assemble(job, state, sid, plan, output=None):
    info = saved(job, f"catalog/{sid}")
    w, h = target_size(info["width"], info["height"])
    original = next(s for s in state["sources"] if s["id"] == sid)
    streams = probe(original["path"])
    inputs = ["-threads:v", "3", "-i", original["path"]]
    graph = []
    # Decode the original once. Non-game frames and the end card never go through a work-copy encode.
    originals = len(plan["originals"])
    if originals:
        split = f",split={originals}" if originals > 1 else ""
        graph.append(f"[0:v:0]fps={FPS}{split}" + "".join(f"[src{i}]" for i in range(originals)))
    orig_index = generated = 0
    labels = []
    clips = [(job / "ai" / f"{sid}-{s['id']}.mp4", s["frames"][1]-s["frames"][0],
              s["frames"][0], s.get("continuous", False)) for s in plan["segments"]]
    matches = seam_color.cut_filters(clips, original["path"])
    for index, row in enumerate(pieces(plan)):
        a, b = row["frames"]
        if row["original"]:
            source, start = f"src{orig_index}", a
            orig_index += 1
        else:
            generated += 1
            inputs.extend(["-threads:v", "2", "-i", job / "ai" / f"{sid}-{row['id']}.mp4"])
            source, start = f"{generated}:v:0", 0
        match = "" if row["original"] else matches[generated-1]
        labels.append(f"[p{index}]")
        graph.append(f"[{source}]trim=start_frame={start}:end_frame={start + b - a},setpts=PTS-STARTPTS,"
                     f"scale={w}:{h}:flags=lanczos,setsar=1,format=yuv420p{match}{labels[-1]}")
    graph.append("".join(labels) + f"concat=n={len(labels)}:v=1:a=0,settb=1/{FPS},setpts=N[out]")
    audio = ["-map", "0:a", "-af", "apad"] if any(s["codec_type"] == "audio" for s in streams["streams"]) else []
    count = plan["total"]
    output = output or job / "work" / f"{sid}-candidate.mp4"
    ff([*inputs, "-filter_complex_threads", "3", "-filter_complex", ";".join(graph), "-map", "[out]", *audio,
        *DELIVERY_CODEC, "-enc_time_base:v", f"1/{FPS}", *color_args(streams), "-t", str(count / FPS)], output)
    if video_info(output)["frames"] != count:
        raise ValueError(f"assembled frame count differs from the plan ({count} frames)")
    return output


def check(job, sid, plan, seg, generation_id=None, at=None):
    ready(job, sid, plan, seg)
    r = record(job, sid, seg)
    if r.get("status") != "done":
        raise ValueError("render first")
    if r.get("after") != predecessor(job, sid, plan, seg):
        raise ValueError("the previous segment changed after this render: run refs and render again")
    key = f"{sid}-{seg['id']}"
    current = r["generation_id"]
    generation_id = generation_id or current
    token = check_token(job, sid, plan, seg, generation_id)
    folder = job / "review" / f"{key}-{generation_id}-{token[:12]}"
    source = working(job, sid)
    result = job / "ai" / f"{key}.mp4"
    if generation_id != current:
        prior = next((item for item in r.get("history", []) if item.get("generation_id") == generation_id), {})
        if prior.get("status") != "done" or prior.get("superseded"):
            raise ValueError("select a completed generation of this segment")
        result = folder / "result.mp4"
        if not result.is_file():
            normalize(job, sid, seg, job / "raw" / f"{key}-{generation_id}.mp4", input_frames=prior.get("input_frames"), output=result)
    a, b = seg["frames"]
    if at is not None:
        frame = frame_at(at, b - a)
        original = still(source, a + frame, folder / f"frame-{frame}-source.png")
        generated = still(result, frame, folder / f"frame-{frame}-result.png")
        return {"at": frame / FPS, "images": {"original": str(original), "result": str(generated)}}
    info = saved(job, f"catalog/{sid}")
    size = (info["width"], info["height"])
    evidence = review.sheets(source, a, b, size, folder, result)
    evidence.update(screen_segment(source, a, b, size, folder, result, seg["id"]))
    for flag in evidence["flags"]:
        flag["seconds"] = (a + flag["frame"]) / FPS
    data = {"id": seg["id"], "token": token, "generation_id": generation_id, "source_video": str(source),
            "source_range": [a / FPS, b / FPS], "result_video": str(result), "target_style": look(job)["target"], **evidence}
    if generation_id == current:
        put(job, f"checks/{key}", data)
    return data


def screen_segment(source, a, b, size, folder, result, name):
    """Screen every frame of a segment against the source: flicker flags, their strips and a timeline."""
    count = b - a
    path = folder / "screening.json"
    stats = read(path) if path.is_file() else None
    if not stats or len(stats.get("changed", [])) != count:
        stats = put(folder, "screening", screening.block_stats(source, a, result, 0, count, size, folder / "screening"))
    flags, threshold = screening.flicker_flags(stats, range(count))
    flags = screening.number(flags, name + "-")
    labels = [f"{n / FPS:.3f} s" for n in range(count)]
    events = screening.strip_events(flags, [], stats, name + "-")
    strips = screening.strips(source, a, result, 0, events, labels, size, stats["grid"], folder / "strips")
    chart = screening.timeline(stats, [[0, count]], [], flags, labels, folder / "timeline.png", threshold=threshold)
    return {"flags": flags, "strips": strips, "timeline": chart}


def approve(job, sid, plan, seg, reason=None):
    ready(job, sid, plan, seg)
    c = saved(job, f"checks/{sid}-{seg['id']}")
    token = check_token(job, sid, plan, seg)
    r = record(job, sid, seg)
    evidence = [*c.get("sheets", []), *c.get("strips", [])]
    if (r.get("status") != "done" or c.get("token") != token or not c.get("sheets") or "strips" not in c
            or not all(Path(p).is_file() for p in evidence)):
        raise ValueError("run check and review the current generation before approving")
    if c["flags"] and reason is None:
        raise ValueError(f"screening flagged {sid}:{seg['id']} ({', '.join(f['id'] for f in c['flags'])}): inspect each "
                         "flag's strip, then redo the segment or approve --segment <segment> --reason "
                         "\"<why each flag is acceptable>\"")
    if reason is not None:
        r["approval_note"] = {"reason": reason_text(reason), "flags": [f["id"] for f in c["flags"]]}
    r["approved"] = token
    return put(job, f"state/{sid}-{seg['id']}", r)


def redo(job, sid, plan, seg, reason):
    reason = reason_text(reason)
    r = record(job, sid, seg)
    if not r.get("generation_id") or r.get("status") != "done":
        raise ValueError("collect the completed generation with render before redo")
    if r.get("retries", 0) >= MAX_RETRIES:
        raise ValueError(f"{MAX_RETRIES} retries exhausted: compare available versions and use select-best")
    history = [*r.get("history", []), {**{k: v for k, v in r.items() if k != "history"}, "review_note": reason}]
    return put(job, f"state/{sid}-{seg['id']}", {"retries": r.get("retries", 0) + 1, "history": history,
                                                 "submissions": r.get("submissions", len(history)), "reason": reason})


def select_best(job, sid, plan, seg, generation_id, reason):
    ready(job, sid, plan, seg)
    reason = reason_text(reason)
    r = record(job, sid, seg)
    attempts = [*r.get("history", []), {k: v for k, v in r.items() if k != "history"}]
    finished = {x.get("generation_id"): x for x in attempts if x.get("status") == "done" and not x.get("superseded")}
    if r.get("status") == "submitted":
        raise ValueError("finish collecting the submitted generation with render before selecting a take")
    if generation_id not in finished:
        raise ValueError(f"select a completed generation: {', '.join(finished) or 'none'}")
    chosen = finished[generation_id]
    if chosen.get("after") != predecessor(job, sid, plan, seg):
        raise ValueError("the previous segment changed after this render: run refs and render again")
    raw = job / "raw" / f"{sid}-{seg['id']}-{generation_id}.mp4"
    if not raw.is_file():
        raise ValueError("selected raw result is missing")
    if r.get("generation_id") != generation_id or not (job / "ai" / f"{sid}-{seg['id']}.mp4").is_file():
        normalized = normalize(job, sid, seg, raw, input_frames=chosen.get("input_frames"))
        chosen = {**chosen, "raw_sha256": sha(raw), "video_sha256": sha(normalized)}
    put(job, f"review/{sid}-{seg['id']}-best-selection",
        {"generation_id": generation_id, "reason": reason, "attempts": attempts,
         "check_at_selection": saved(job, f"checks/{sid}-{seg['id']}")})
    history = [x for x in attempts if x.get("generation_id") and x["generation_id"] != generation_id]
    r = {**chosen, "retries": r.get("retries", 0), "history": history, "submissions": r.get("submissions", len(finished)),
         "acceptance": {"mode": "best_available", "reason": reason},
         "approved": check_token(job, sid, plan, seg, generation_id)}
    return put(job, f"state/{sid}-{seg['id']}", r)


def reset_refs(job, sid, plan, seg):
    key = f"{sid}-{seg['id']}"
    for other in plan["segments"]:
        used = [r["id"] for r in saved(job, f"references/{sid}-{other['id']}", []) if r["id"].startswith(key + "-f")]
        if other is not seg and used:
            raise ValueError(f"{sid}:{other['id']} uses {used}: redo that segment's references first")
    for task in (job / "image-tasks").glob(key + "-f*.json"):
        output = job / "references" / (task.stem + ".png")
        if output.is_file():
            archive = job / "reference-history" / f"{task.stem}-{sha(output)[:12]}.png"
            archive.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(output, archive)
            output.unlink()
        task.unlink()
    for path in (job / "references").glob(key + "-f*-coverage.json"):
        path.unlink()
    for suffix in ("", "-dependency"):
        (job / "references" / (key + suffix + ".json")).unlink(missing_ok=True)
    registry = saved(job, f"references/{sid}-registry", [])
    put(job, f"references/{sid}-registry", [r for r in registry if not r["id"].startswith(key + "-f")])


def segment_command(command, job, sid, plan, seg, args):
    if args.redo:
        if command != "refs":
            raise ValueError("--redo is only for refs")
        ready(job, sid, plan, seg)
        reset_refs(job, sid, plan, seg)
    if command == "refs":
        selection = read(args.input) if args.input else None
        return refs(job, sid, plan, seg, selection, args.accept, args.covers)
    if command == "check":
        return check(job, sid, plan, seg, args.generation_id, args.at)
    if command == "redo":
        return redo(job, sid, plan, seg, args.reason)
    if command == "select-best":
        if not args.generation_id:
            raise ValueError("select-best requires --generation-id and --reason")
        return select_best(job, sid, plan, seg, args.generation_id, args.reason)
    if command == "approve":
        return approve(job, sid, plan, seg, args.reason)
    return render(job, sid, plan, seg, submit_only=args.submit_only, recover_id=args.generation_id)


def style_delivery(command, job, state, sid, plan, args):
    """Resolve the current takes. Only assembly is allowed to rebuild missing review material."""
    report = []
    rows, versions = [], []
    for i, seg in enumerate(plan["segments"]):
        name = f"{sid}-{seg['id']}"
        r = record(job, sid, seg)
        token = check_token(job, sid, plan, seg)
        row = saved(job, f"checks/{name}")
        result = job / "ai" / f"{name}.mp4"
        rendered = render_available(job, sid, seg, r) and r.get("after") == predecessor(job, sid, plan, seg)
        checked = rendered and row.get("token") == token and delivery.evidence_ready(row)
        if command == "status":
            next_step = None
            if r.get("status") == "stopped":
                report.append({"segment": seg["id"], "status": "stopped", "next": "stop",
                               "generation_id": r["failed_generation_id"], "error": r["error"],
                               "retries": r["retries"], "approved": False})
                continue
            if r.get("status") == "submitting":
                next_step = "render --segment " + sid + ":" + seg["id"] + " --generation-id <id>"
            elif not rendered:
                previous = predecessor(job, sid, plan, seg)
                resumable = r.get("generation_id") and r.get("after") == previous
                has_refs = (saved(job, f"references/{name}") and
                            saved(job, f"references/{name}-dependency").get("previous") == previous)
                next_step = "render" if resumable or has_refs else "refs"
            elif i + 1 < len(plan["segments"]) and plan["segments"][i + 1]["continuous"]:
                if not approved(job, sid, plan, seg):
                    next_step = "approve" if checked else "check"
            report.append({"segment": seg["id"], "generation_id": r.get("generation_id"),
                           "status": r.get("status", "waiting"), "retries": r.get("retries", 0),
                           "approved": approved(job, sid, plan, seg), "next": next_step})
            if not checked:
                continue
        elif not rendered:
            raise ValueError(f"render the current {sid}:{seg['id']} before assembly")
        elif not checked:
            if command == "publish":
                raise ValueError(f"run assemble to rebuild the checks for {sid}:{seg['id']}")
            row = check(job, sid, plan, seg)
        rows.append(row)
        versions.append([token, sha(result)])
    if command == "status":
        item = next((r for r in report if r["next"] == "stop"), None)
        item = item or next((r for r in report if r["next"]), None)
        if item:
            return {"segments": report, "next": item["next"], "segment": f"{sid}:{item['segment']}"}
        if len(rows) < len(report):
            return {"segments": report, "next": "assemble"}
    flags = delivery.segment_flags(rows)
    source = next(s for s in state["sources"] if s["id"] == sid)
    original = JOB.check_source(source, content=True)
    findings = saved(job, f"survey/{sid}")
    context = digest([source, state["style"], plan, versions, findings, flags, seam_color.VERSION])
    folder = job / "final-review" / sid
    dest = Path(state["delivery_dir"]) / f"{source['name']}_{sid}_{state['style']}.mp4"
    if command == "status":
        return {"segments": report, **delivery.progress(folder, context, folder / "delivery.json")}
    if command == "publish":
        return delivery.publish(folder, context, delivery.review_input(args), dest, folder / "delivery.json",
                                cuts=delivery.survey_cuts(findings))
    info = video_info(original)

    def exhausted(segment):
        return record(job, sid, segment).get("submissions", 0) >= MAX_RETRIES + 1

    return delivery.stage(folder, original, context, lambda path: assemble(job, state, sid, plan, path),
                          args.candidate, size=target_size(info["width"], info["height"]), segment_reports=rows,
                          postprocess=getattr(args, "postprocess", None), parts=plan["segments"], exhausted=exhausted,
                          seams=[s["frames"][0] for s in plan["segments"] if s["continuous"]],
                          audio_tracks=info["audio_tracks"], flags=flags, card_seconds=findings.get("end_card_start"),
                          actions=[f"{s['id']} ({s['frames'][0]/FPS:.2f}–{s['frames'][1]/FPS:.2f}s)"
                                   for s in plan["segments"]] or ["Original footage"])


def source_command(command, job, state, sid, args, selected):
    if command == "analyze":
        return analyze(job, state, sid)
    if command == "survey":
        return survey(job, state, sid, args.at)
    if command == "plan":
        if not working(job, sid).is_file() or not saved(job, f"catalog/{sid}"):
            analyze(job, state, sid)
        return save_plan(job, sid, read(args.input) if args.input else None)
    plan = saved(job, f"plans/{sid}")
    if not plan:
        if command == "status":
            return {"next": "plan" if (job / "review" / f"{sid}-survey").is_dir() else "survey"}
        raise ValueError("run plan first")
    if command in ("assemble", "publish", "status"):
        return style_delivery(command, job, state, sid, plan, args)
    wanted = args.segment or next((x for x in selected if x.startswith(sid + ":")), None)
    if wanted:
        seg = next((s for s in plan["segments"] if f"{sid}:{s['id']}" == wanted), None)
        if seg is None:
            raise ValueError(f"unknown segment {wanted}")
    else:
        seg = next((s for s in plan["segments"] if not approved(job, sid, plan, s)), None)
        if seg is None:
            return "all segments approved"
    return segment_command(command, job, sid, plan, seg, args)


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["auth", "login", "runtime", "init", "analyze", "survey", "plan", "refs",
                                       "render", "check", "approve", "redo", "select-best", "assemble", "publish", "status"])
    p.add_argument("--job-dir", type=Path)
    p.add_argument("--work-order", type=Path)
    p.add_argument("--input", type=Path, help="plan, reference selection, or completed final review for publish")
    p.add_argument("--candidate", type=Path, help="stage a locally repaired final MP4 for review (assemble)")
    p.add_argument("--postprocess", help="assemble only: user-requested or exhausted:1,2 for failed parts")
    p.add_argument("--segment")
    p.add_argument("--generation-id")
    p.add_argument("--at", type=float, help="full-size frame at seconds from the start of the source (survey) or segment (check)")
    p.add_argument("--only", nargs="+", help="source/segment IDs, or V01 V02 ... for element variants")
    p.add_argument("--accept", help="record the inspected reference's generation ID (refs)")
    p.add_argument("--covers", nargs="*", default=[], help="inventory IDs visible in the accepted reference")
    p.add_argument("--reason", help="short review or retry note in any language")
    p.add_argument("--reviewed", metavar="ID", help="publish: confirm full playback and review of this review_id")
    p.add_argument("--card-frame", type=int, help="publish: observed first end-card frame on the 24 fps clock")
    p.add_argument("--submit-only", action="store_true", help="render: save submission IDs and return before polling")
    p.add_argument("--redo", action="store_true", help="explicitly redo this segment's reference images")
    args, extra = p.parse_known_args()
    if args.command in ("auth", "login", "runtime"):
        from reskin.account import main as account_main
        return account_main()
    try:
        if extra:
            raise ValueError(f"unsupported arguments: {extra}")
        if args.command == "init":
            if not args.work_order:
                raise ValueError("--work-order is required")
            order = (json.loads(sys.stdin.buffer.read().decode("utf-8-sig")) if str(args.work_order) == "-"
                     else read(args.work_order))
            job, _ = JOB.init(order, args.job_dir)
            print(f"job_dir: {job}")
            return
        if not args.job_dir:
            raise ValueError("--job-dir is required")
        job = args.job_dir.resolve()
        state = load(job)
        if args.submit_only and args.command != "render":
            raise ValueError("--submit-only applies to render")
        if args.postprocess is not None and args.command != "assemble":
            raise ValueError("--postprocess applies to assemble")
        if args.candidate or args.postprocess or args.command == "publish":
            items = state["variants" if state["style"] == "elements" else "sources"]
            if not args.only and len(items) == 1:
                args.only = [items[0]["id"]]
            if len(args.only or []) != 1:
                raise ValueError("select one source or variant with --only")
        if args.candidate and args.command != "assemble":
            raise ValueError("--candidate applies to assemble")
        if args.command == "publish":
            if bool(args.input) == bool(args.reviewed) or (args.input and (args.reason or args.card_frame is not None)):
                raise ValueError("publish takes --reviewed <id> --reason <observations> or --input <review.json>")
            if args.reviewed:
                reason_text(args.reason)
        elif args.reviewed or args.card_frame is not None:
            raise ValueError("--reviewed and --card-frame apply to publish")
        if args.command in ("assemble", "publish") and (args.segment or any(":" in s for s in args.only or [])):
            raise ValueError("select whole sources or variants for final review")
        if state["style"] == "elements":
            from reskin import elements
            return elements.dispatch(args, job, state)
        if args.command == "render" and args.generation_id and not args.segment:
            raise ValueError("recover one unacknowledged render with --segment and --generation-id")
        if args.command in ("approve", "redo", "select-best") and not args.segment:
            raise ValueError("--segment is required for approve, redo and select-best")
        if args.input and not (
            (args.command == "plan" and (len(args.only or []) == 1 and ":" not in args.only[0]
                                         or not args.only and len(state["sources"]) == 1))
            or (args.command == "refs" and args.segment)
            or args.command == "publish"
        ):
            raise ValueError("--input requires plan --only <source> or refs --segment <segment>")
        if args.accept and (args.command != "refs" or not args.segment or args.input or args.redo):
            raise ValueError("--accept requires refs --segment <segment> after inspecting the images")
        if args.covers and not args.accept:
            raise ValueError("--covers requires --accept")
        if args.at is not None and args.command not in ("survey", "check"):
            raise ValueError("--at applies to survey or check")
        errors = []
        selected = args.only or []
        known = {s["id"] for s in state["sources"]}
        owners = [key.split(":")[0] for key in selected]
        if set(owners) - known or len(owners) != len(set(owners)):
            raise ValueError("select each known source once, e.g. --only S01 S02")
        if args.segment:
            owner = args.segment.split(":")[0]
            if owner not in known or (selected and selected != [owner]) or ":" not in args.segment:
                raise ValueError("--segment must name one selected segment, e.g. S01:K02")
        for source in state["sources"]:
            sid = source["id"]
            if selected and not any(x == sid or x.startswith(sid + ":") for x in selected):
                continue
            if args.segment and not args.segment.startswith(sid + ":"):
                continue
            try:
                JOB.check_source(source, content=args.command in ("refs", "render"))
                with nullcontext() if args.command == "status" else runtime.locked(str(job / sid)):
                    result = source_command(args.command, job, state, sid, args, selected)
                print(json.dumps({"source": sid, "result": result}, ensure_ascii=False), flush=True)
            except (ValueError, RuntimeError, OSError, KeyError) as e:
                errors.append(f"{sid}: {e}")
        if errors:
            raise ValueError("; ".join(errors))
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        raise SystemExit(2)
