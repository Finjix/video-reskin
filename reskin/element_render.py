"""Edit original source intervals with HappyWan and retain the remote generation and downloaded media evidence."""
from __future__ import annotations

import time
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from reskin import happywan, runtime
from reskin.target import consistent, instruction, only, protect_player
from reskin.common import FFMPEG, ROOT, VIDEO_MIN_SECONDS, digest, log, read, run, sha, video_info, write

# Part of the on-disk request identity, also needed when inspecting a job offline.
MODEL = happywan.MODEL
RESOLUTION = happywan.RESOLUTION
CASH_GUIDANCE = read(ROOT / "assets/prompts.json")["banknotes"]
PROTAGONIST_GUIDANCE = read(ROOT / "assets/prompts.json")["protagonist"]
LIFECYCLE_GUIDANCE = read(ROOT / "assets/prompts.json")["object_lifecycle"]
SINGLE_GUIDANCE = read(ROOT / "assets/prompts.json")["single_target"]
PRODUCT_GUIDANCE = read(ROOT / "assets/prompts.json")["product_flow"]


def default_stages(targets, variant):
    """Several appearances of the same subject share one design."""
    target = only(targets, "variant")
    stages = []
    prompt = (f"Replace {target['element']} with {target['replacement']}. "
              "Match the original movement and occlusion. Preserve camera, unrelated UI and other objects.")
    for a, b in target["ranges"]:
        if stages and stages[-1]["range"][1] == a:
            stages[-1]["range"][1] = b
            continue
        stages.append({"range": [a, b], "prompt": prompt,
                       **({"references": variant["references"]} if "references" in variant else {})})
    return {"stages": stages}


def edit_window(clock, start, end, active):
    """Keep half a second of action context, expanding short edits to the model minimum where possible."""
    if clock[end] - clock[start] <= VIDEO_MIN_SECONDS:
        return start, end
    left = max(clock[start], clock[active[0]["range"][0]] - .5)
    right = min(clock[end], clock[active[-1]["range"][1]] + .5)
    if right - left < VIDEO_MIN_SECONDS:
        left = max(clock[start], min((left + right - VIDEO_MIN_SECONDS) / 2, clock[end] - VIDEO_MIN_SECONDS))
        right = left + VIDEO_MIN_SECONDS
    return max(start, bisect_right(clock, left) - 1), min(end, bisect_left(clock, right))


def plan(value, ranges, label, clock, survey=None, *, job=None, source=None, targets=()):
    from reskin.pipeline import FPS, IMAGE_MODEL, build_plan
    target = only(targets, label) if targets else None
    segments = value.get("stages", value.get("segments")) if isinstance(value, dict) else None
    if not isinstance(segments, list) or not segments:
        raise ValueError(f"{label}: happywan.segments must describe the original video intervals to edit")
    if not all(isinstance(segment, dict) for segment in segments):
        raise ValueError(f"{label}: expected a HappyWan segment")
    # Validate declarations before turning individual stages into combined model prompts.
    # Otherwise merging adjacent stages silently discards a conflicting subject.
    target = consistent(([target] if target else []) + [value, *segments])
    result = []
    recipes = {}
    union = []
    for segment in segments:
        span = segment.get("range")
        if (not isinstance(span, list) or len(span) != 2 or not all(type(x) is int for x in span)
                or not 0 <= span[0] < span[1] or (union and span[0] < union[-1][1])):
            raise ValueError(f"{label}: HappyWan frame intervals must be ordered and disjoint")
        references = segment.get("references")
        if references is None and job is not None:
            frame = segment.get("reference_frame", span[0])
            description = segment.get("reference_prompt", segment.get("prompt"))
            if type(frame) is not int or not span[0] <= frame < span[1] or not isinstance(description, str) or not description.strip():
                raise ValueError(f"{label}: invalid reference_frame or reference_prompt")
            design = instruction(target) if target else ""
            edit = (f"Edit this gameplay still in its original art style. {design} {description} "
                    "Keep camera, other objects, character and interface layout in place. " + CASH_GUIDANCE
                    + " " + PROTAGONIST_GUIDANCE + " " + SINGLE_GUIDANCE + " " + PRODUCT_GUIDANCE)
            key = digest([source["sha256"], frame, edit, IMAGE_MODEL])
            output = str((job / "elements" / "references" / key / "result.png").resolve())
            recipes[output] = {"frame": frame, "prompt": edit, "model": IMAGE_MODEL}
            references = [output]
        if (not isinstance(references, list) or not 1 <= len(references) <= happywan.MAX_IMAGES
                or any(not isinstance(p, str) or not p.strip() for p in references)):
            raise ValueError(f"{label}: provide 1 to 50 reference images per HappyWan segment")
        prompt = segment.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError(f"{label}: provide the edit prompt for each HappyWan segment")
        result.append({"range": span, "references": [str(Path(p).expanduser().resolve()) for p in references],
                       "prompt": prompt.strip()})
        if union and span[0] == union[-1][1]:
            union[-1][1] = span[1]
        else:
            union.append(list(span))
    covered = []
    for start, end in ranges:
        if covered and covered[-1][1] == start:
            covered[-1][1] = end
        else:
            covered.append([start, end])
    if union != covered:
        raise ValueError(f"{label}: HappyWan segments must cover exactly the target ranges")
    # Style and element edits share the same continuous runs, semantic cuts and end-card handling.
    duration = clock[-1]
    if survey is not None and not isinstance(survey, dict):
        raise ValueError(f"{label}: expected a source survey object")
    survey = {"non_game": [], "end_card_start": duration, "cuts": [], **(survey or {})}
    working_frames = max(1, round(duration * FPS))
    style_plan = build_plan({"frames": working_frames}, survey)
    boundaries = [float(t) for span in survey["non_game"] for t in (span["start"], span["end"])]
    boundaries.append(float(survey["end_card_start"]))
    native_times = {round(t * FPS): t for t in boundaries}
    def native(n):
        if n == working_frames:
            return len(clock) - 1
        return min(len(clock) - 1, bisect_left(clock, native_times.get(n, n / FPS) - 1e-8))
    outputs = []
    if any(b > len(clock) - 1 for a, b in ranges):
        raise ValueError(f"{label}: target range exceeds source")
    for begin, end in style_plan["originals"]:
        a, b = native(begin), native(end)
        if any(lo < b and a < hi for lo, hi in ranges):
            raise ValueError(f"{label}: target overlaps non-game footage or end card")
    for section in style_plan["segments"]:
        start, end = map(native, section["frames"])
        active = [stage for stage in result if stage["range"][0] < end and start < stage["range"][1]]
        if not active:
            continue
        start, end = edit_window(clock, start, end, active)
        refs = list(dict.fromkeys(p for stage in active for p in stage["references"]))
        if len(refs) > happywan.MAX_IMAGES:
            raise ValueError(f"{label}: select at most 50 distinct references for this shared style segment")
        notes = []
        for stage in active:
            a, b = stage["range"]
            t0, t1 = clock[max(a, start)] - clock[start], clock[min(b, end)] - clock[start]
            notes.append(f"{t0:.4f}s to {t1:.4f}s: {stage['prompt']}")
        prompt = (active[0]["prompt"] if len(active) == 1 and active[0]["range"] == [start, end] else
                  "Follow the input timeline in seconds. Preserve the original scene when the target is absent.\n" +
                  "\n".join(notes))
        part = {"range": [start, end], "references": refs, "prompt": prompt}
        if (section["continuous"] and outputs and outputs[-1]["range"][1] == start
                and any(lo < start < hi for lo, hi in covered)):
            part["continuous"] = True
        if target:
            part["target"] = target.copy()
        outputs.append(part)
    return {"segments": outputs, **({"image_tasks": recipes} if recipes else {})}


def reference_images(source, plan, *, workers=4):
    """Generate missing Codex stills once, sharing identical requests between variants."""
    from concurrent.futures import ThreadPoolExecutor
    from PIL import Image
    from reskin import codex_image
    from reskin.pipeline import aspect_for, still

    outputs = list(dict.fromkeys(p for segment in plan["segments"] for p in segment["references"]))
    recipes = plan.get("image_tasks", {})
    for name in outputs:
        if name not in recipes and not Path(name).is_file():
            raise ValueError(f"supplied reusable reference is missing: {name}")

    def make(item):
        name, recipe = item
        output = Path(name)
        folder = output.parent
        folder.mkdir(parents=True, exist_ok=True)
        with runtime.locked(str(output)):
            receipt = folder / "request.json"
            task = read(receipt) if receipt.exists() else {}
            if output.is_file() and task.get("sha256") == sha(output):
                return
            original = folder / "source.png"
            protect_player(recipe["prompt"])
            still(source["path"], recipe["frame"], original)
            with Image.open(original) as image:
                aspect = aspect_for(*image.size)
            threads = []
            codex_image.generate(recipe["prompt"], output, [original], aspect=aspect, on_thread=threads.append)
            with Image.open(output) as image:
                image.verify()
            write(receipt, {**recipe, "generation_id": threads[-1] if threads else None, "sha256": sha(output)})

    pending = list(recipes.items())
    if workers == 1 or len(pending) <= 1:
        for item in pending:
            make(item)
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(pending))) as pool:
            list(pool.map(make, pending))
    return {"references": outputs}


def signature(source, segment):
    identity = [MODEL, RESOLUTION, happywan.MODE, source["sha256"], segment["range"], segment["prompt"],
                [sha(Path(p)) for p in segment["references"]]]
    if "target" in segment:
        identity.append(segment["target"])
    return digest(identity)


def segment_folder(folder, index, key):
    root = folder / "happywan"
    expected = root / f"{index:02d}-{key[:16]}"
    if expected.exists():
        return expected
    # Reuse a surviving edit when a preceding interval is removed or split during review.
    for candidate in sorted(root.glob(f"*-{key[:16]}/request.json")):
        if read(candidate).get("key") == key:
            return candidate.parent
    return expected


def submission_history(job, ledger, names):
    """The ledger of paid submissions, rebuilt from the request receipts when it is missing."""
    rows = read(ledger) if ledger.exists() else None
    if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
        return rows
    rows, seen = [], set()
    for path in (job / "elements").glob("*/happywan/*/request.json"):
        request = read(path)
        slot = path.parents[2].name
        record = {"key": request["key"], "source": request["source_sha256"], "slot": slot,
                  "variant": names.get(slot, slot), "range": request["range"]}
        for gid in request.get("timeout_ids", []):
            if gid not in seen:
                rows.append({**record, "timeout_id": gid})
                seen.add(gid)
        rejected = [entry.get("generation_id") for entry in request.get("history", [])]
        for generation in [*request.get("failed_generation_ids", []), *rejected, request.get("generation_id")]:
            if generation and generation not in seen and generation not in request.get("timeout_ids", []):
                rows.append(record)
                seen.add(generation)
    return rows


def range_exhausted(rows, attempt, names, limit, *, timeouts=False):
    """A shifted, split or merged interval still consumes the allowance of the original pictures."""
    start, end = attempt["range"]
    events = Counter()
    for row in rows:
        if bool(row.get("timeout_id")) != timeouts:
            continue
        same_name = row["variant"] == attempt["variant"]
        renamed_slot = row["slot"] == attempt["slot"] and row["variant"] not in names.values()
        if row["source"] != attempt["source"] or not (same_name or renamed_slot):
            continue
        lo, hi = max(start, row["range"][0]), min(end, row["range"][1])
        if lo < hi:
            events[lo] += 1
            events[hi] -= 1
    depth = 0
    for frame in sorted(events):
        depth += events[frame]
        if depth >= limit:
            return True
    return False


def submission_budget(job, key, source_hash, slot, span):
    """Use the same overlapping frame ledger for retries and postprocessing eligibility."""
    order = read(job / "job.json")
    ledger = job / "elements" / "submissions.json"
    names = {v["id"]: unicodedata.normalize("NFKC", v["name"]).casefold() for v in order.get("variants", [])}
    attempt = {"key": key, "source": source_hash, "variant": names.get(slot, slot), "slot": slot, "range": span}
    history = submission_history(job, ledger, names)
    from reskin.pipeline import MAX_RETRIES
    exhausted = range_exhausted(history, attempt, names, 1 + MAX_RETRIES)
    timeout_stop = range_exhausted(history, attempt, names, 1 + happywan.MAX_TIMEOUT_RETRIES, timeouts=True)
    return exhausted, timeout_stop, ledger, history, attempt


def reserve_submission(job, key, source_hash, slot, span, *, check_only=False):
    """Reserve before the paid POST, even when its response might never arrive."""
    if job is None:
        raise ValueError("a job directory is required before submitting a new HappyWan task")
    job = job.resolve()
    state = job / "job.json"
    with runtime.locked(str(state)):
        exhausted, timeout_stop, ledger, history, attempt = submission_budget(job, key, source_hash, slot, span)
        if timeout_stop:
            raise ValueError(f"HappyWan {slot} {span}: timeout retries exhausted")
        from reskin.pipeline import MAX_RETRIES
        segment_limit = 1 + MAX_RETRIES
        if exhausted:
            raise ValueError(f"HappyWan {slot} {span}: source frames already reached the {segment_limit}-submission limit "
                             f"(initial edit and {MAX_RETRIES} retries)")
        if not check_only:
            write(ledger, [*history, attempt])


def original_clip(folder, source, span, frame_count):
    folder.mkdir(parents=True, exist_ok=True)
    clip = folder / "original.mp4"
    ready = False
    if clip.is_file():
        try:
            info = video_info(clip)
            ready = info["frames"] == frame_count and info["fps"] == 24
        except (ValueError, RuntimeError):
            pass  # an unreadable or empty cached clip is encoded again
    if not ready:
        partial = folder / "original.partial.mp4"
        start, end = span
        filters = (f"trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,"
                   f"tpad=stop_mode=clone:stop_duration={VIDEO_MIN_SECONDS},fps=24,"
                   "scale=w='min(iw,if(gte(iw,ih),-2,1080))':h='min(ih,if(gte(iw,ih),1080,-2))',"
                   "pad=ceil(iw/2)*2:ceil(ih/2)*2,setsar=1")
        run([FFMPEG, "-v", "error", "-y", "-i", source["path"], "-map", "0:v:0", "-an", "-vf", filters,
             "-frames:v", str(frame_count), "-c:v", "libx264", "-crf", "16", "-preset", "fast", "-threads", "4",
             "-pix_fmt", "yuv420p", partial])
        if video_info(partial)["frames"] != frame_count:
            raise ValueError(f"HappyWan reference clip did not produce all {frame_count} input frames")
        partial.replace(clip)
    if clip.stat().st_size > happywan.MAX_BYTES:
        raise ValueError("HappyWan reference video is too large; split this interval in the plan")
    return clip


def upload_reference(path, working, index):
    from PIL import Image, ImageOps
    from reskin.pipeline import UPLOAD_LIMIT

    lumos, _ = runtime.require_lumos()
    with Image.open(path) as image:
        oriented = ImageOps.exif_transpose(image)
        w, h = oriented.size
        prepared = path
        if min(w, h) < 300 or path.stat().st_size > UPLOAD_LIMIT:
            if min(w, h) < 300:
                scale = 300 / min(w, h)
                oriented = oriented.resize((round(w * scale), round(h * scale)), Image.Resampling.LANCZOS)
            prepared = working / f"reference-{index}.jpg"
            oriented.convert("RGB").save(prepared, quality=95, subsampling=0)
    return lumos.upload(prepared, "video-to-video"), {
        "path": str(path), "sha256": sha(path), "uploaded_sha256": sha(prepared)}


def submit(folder, source, segment, count, identity, *, budget_job=None, stopped=None):
    with runtime.locked(str(folder.resolve())):
        state = folder / "request.json"
        previous = read(state) if state.exists() else {}
        if previous.get("status") == "stopped":
            raise RuntimeError(happywan.stopped(segment["range"], previous["generation_id"], previous["error"]))
        if previous.get("generation_id") and previous.get("status") not in ("failed", "rejected"):
            if (previous.get("model"), previous.get("generation_mode")) != (MODEL, happywan.MODE):
                raise ValueError("incompatible HappyWan receipt")
            return previous
        consistent([segment])
        allowance = (budget_job, identity, source["sha256"], folder.parent.parent.name, segment["range"])
        reserve_submission(*allowance, check_only=True)
        if count > happywan.MAX_FRAMES:
            raise ValueError("replan this segment before submission: HappyWan inputs must be at most 30 seconds")
        if previous.get("status") == "failed":
            happywan.wait_for_retry(previous.get("failed_at", state.stat().st_mtime))
        if stopped is not None and stopped.is_set():
            return None
        lumos, _ = runtime.require_lumos()
        clip_key = digest([source["sha256"], segment["range"], count])
        cache = budget_job / "elements" / "clips" / clip_key[:24]
        with runtime.locked(str(cache)):
            clip = original_clip(cache, source, segment["range"], count)
        folder.mkdir(parents=True, exist_ok=True)
        video = lumos.upload(clip, "video-to-video")
        with TemporaryDirectory(dir=folder) as td:
            prepared = [upload_reference(Path(p), Path(td), i) for i, p in enumerate(segment["references"])]
        images = [asset for asset, metadata in prepared]
        prefix = instruction(segment["target"]) + "\n" if "target" in segment else ""
        prompt = prefix + segment["prompt"] + "\n\n" + " ".join(
            [CASH_GUIDANCE, PROTAGONIST_GUIDANCE, LIFECYCLE_GUIDANCE, SINGLE_GUIDANCE, PRODUCT_GUIDANCE])
        if stopped is not None and stopped.is_set():
            return None
        reserve_submission(*allowance)
        generation_id = happywan.submit(lumos, video, images, prompt)
        receipt = {"key": identity, "range": segment["range"], "model": MODEL, "generation_mode": happywan.MODE,
                   "generation_id": generation_id, "status": "submitted", "source_sha256": source["sha256"],
                   "input_sha256": sha(clip), "input_frames_24fps": count, "prompt": prompt,
                   "reference_images": [metadata for asset, metadata in prepared]}
        if previous.get("timeout_ids"):
            receipt["timeout_ids"] = previous["timeout_ids"]
        if previous.get("failed_generation_ids"):
            receipt["failed_generation_ids"] = previous["failed_generation_ids"]
        if previous.get("status") == "failed" and previous["generation_id"] not in previous.get("timeout_ids", []):
            receipt["failed_generation_ids"] = [*previous.get("failed_generation_ids", []), previous["generation_id"]]
        if previous.get("history"):
            receipt["history"] = previous["history"]
        write(state, receipt)
        log(f"HappyWan {segment['range']} submitted {receipt['generation_id']}")
        return receipt


def complete(folder, receipt, budget_job):
    raw = folder / "model.mp4"
    state = folder / "request.json"
    if receipt.get("status") == "succeeded" and raw.is_file() and sha(raw) == receipt.get("raw_sha256"):
        return receipt
    lumos, net = runtime.require_lumos()
    try:
        result = lumos.wait(receipt["generation_id"], timeout=None)
    except lumos.GenerationFailed as error:
        happywan.verify(error.generation, receipt["generation_id"], failed=True)
        if happywan.is_timeout(error.generation):
            gid = receipt["generation_id"]
            receipt["timeout_ids"] = [*receipt.get("timeout_ids", []), gid]
            job = budget_job.resolve()
            with runtime.locked(str(job / "job.json")):
                ledger = job / "elements" / "submissions.json"
                if ledger.exists():
                    rows = read(ledger)
                    for row in reversed(rows):
                        if row["key"] == receipt["key"] and row["slot"] == folder.parent.parent.name:
                            row["timeout_id"] = gid
                            write(ledger, rows)
                            break
        write(state, {**receipt, "status": "failed", "error": str(error), "failed_at": time.time()})
        raise happywan.ConfirmedFailure(str(error)) from error
    happywan.verify(result, receipt["generation_id"])
    net.download(lumos.result_urls(result)[0], raw)
    info = video_info(raw)
    updated = {**receipt, "status": "succeeded", "raw_sha256": sha(raw), "raw": str(raw),
               "raw_duration": info["duration"], "width": info["width"], "height": info["height"]}
    write(state, updated)
    return updated


def obtain(folder, source, variant, times, info, *, budget_job=None, submit_only=False):
    """Submit every interval without a live generation, then wait for all of them. With submit_only the call
    returns after submitting, so several variants can render at the same time."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    stopped = Event()
    segments = variant["happywan"]["segments"]
    specs = []
    for index, segment in enumerate(segments):
        a, b = segment["range"]
        if b > len(times):
            raise ValueError("HappyWan segment exceeds source frame count")
        end = times[b] if b < len(times) else info["duration"]
        duration = end - times[a]
        # The planner's 30 s cut can land just between two native source frames.
        if duration <= 0:
            raise ValueError("HappyWan ranges must have positive duration")
        key = signature(source, segment)
        path = segment_folder(folder, index + 1, key)
        receipt = read(path / "request.json") if (path / "request.json").exists() else {}
        if receipt.get("status") == "stopped":
            raise RuntimeError(happywan.stopped(segment["range"], receipt["generation_id"], receipt["error"]))
        count = max(happywan.MIN_FRAMES, round(duration * 24))
        if count == happywan.MAX_FRAMES + 1:
            count = happywan.MAX_FRAMES
        specs.append((path, segment, count, key))
    # Persist each accepted ID before polling. A retry resumes every already-submitted interval.
    requests = [submit(path, source, segment, count, key, budget_job=budget_job) for path, segment, count, key in specs]
    if submit_only:
        return requests
    def collect(pair):
        (path, segment, count, key), receipt = pair
        while True:
            try:
                return complete(path, receipt, budget_job)
            except happywan.ConfirmedFailure as error:
                exhausted, timeout_stop, *_ = submission_budget(
                    budget_job, key, source["sha256"], folder.name, segment["range"])
                if exhausted or timeout_stop:
                    stopped.set()
                    state = path / "request.json"
                    write(state, {**read(state), "status": "stopped"})
                    raise RuntimeError(happywan.stopped(segment["range"], receipt["generation_id"], error)) from error
                if stopped.is_set():
                    return
                receipt = submit(path, source, segment, count, key, budget_job=budget_job, stopped=stopped)
                if receipt is None:
                    return
    with ThreadPoolExecutor(max_workers=min(4, len(requests))) as pool:
        return list(pool.map(collect, zip(specs, requests)))


KEPT = ("generation_id", "range", "key", "model", "generation_mode", "raw_sha256", "raw_duration", "width", "height",
        "input_frames_24fps", "prompt", "source_sha256", "reference_images")


def reject(folder, receipt, note):
    """Keep a reviewed generation's media on record and let the next render submit this interval again."""
    raw = folder / "model.mp4"
    name = "".join(c if c.isalnum() or c in "-_" else "_" for c in receipt["generation_id"])
    kept = folder / f"model-{name}.mp4"
    if raw.is_file():
        raw.replace(kept)
    entry = {k: receipt[k] for k in KEPT if k in receipt}
    entry.update(raw=str(kept), review_note=note)
    updated = {**receipt, "status": "rejected", "history": [*receipt.get("history", []), entry]}
    write(folder / "request.json", updated)
    return updated


def candidates(variant_folder, span, source_hash):
    """Every finished generation of this source interval in this variant whose media is still on disk."""
    found = {}
    for path in sorted((variant_folder / "happywan").glob("*/request.json")):
        request = read(path)
        rows = [*request.get("history", [])]
        if request.get("status") == "succeeded":
            rows.append({k: request[k] for k in KEPT if k in request} | {"raw": request.get("raw")})
        for row in rows:
            raw = Path(row.get("raw") or "")
            if (row.get("model") == MODEL and row.get("generation_mode") == happywan.MODE
                    and row.get("source_sha256") == source_hash and row.get("range") == span
                    and row.get("generation_id") and raw.is_file()
                    and sha(raw) == row.get("raw_sha256")):
                found[row["generation_id"]] = row
    return found


def select(folder, identity, segment, chosen, note):
    """Make a reviewed earlier generation the current result of this interval."""
    state = folder / "request.json"
    folder.mkdir(parents=True, exist_ok=True)
    current = read(state) if state.exists() else {}
    if current.get("status") == "succeeded" and current.get("generation_id") != chosen["generation_id"]:
        current = reject(folder, current, "superseded by select-best")
    history = [row for row in current.get("history", []) if row.get("generation_id") != chosen["generation_id"]]
    raw = folder / "model.mp4"
    source = Path(chosen["raw"])
    if source.resolve() != raw.resolve():
        import shutil
        shutil.copyfile(source, raw)
    if sha(raw) != chosen["raw_sha256"]:
        raise ValueError("selected generation media changed on disk")
    receipt = {**{k: v for k, v in chosen.items() if k != "review_note"}, "key": identity,
               "range": segment["range"], "status": "succeeded", "raw": str(raw), "history": history,
               "selection": {"mode": "best_available", "reason": note, "from_key": chosen.get("key")}}
    for field in ("failed_generation_ids", "timeout_ids"):
        if current.get(field):
            receipt[field] = current[field]
    write(state, receipt)
    return receipt
