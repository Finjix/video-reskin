"""Lumos HappyWan editor. All ranges use the source's 24 fps presentation clock."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from reskin import runtime
from reskin.target import instruction, protect_player, single
from reskin.common import FFMPEG, FPS, ROOT, VIDEO_MIN_SECONDS, digest, log, read, run, sha, video_info, write

MAX_RETRIES = 9
MAX_TIMEOUT_RETRIES = 3
RETRY_INTERVAL = 180
MODEL = "happywan"
MODE = "edit"
RESOLUTION = "1080P"
MAX_IMAGES = 50
MAX_BYTES = 200_000_000
MIN_FRAMES = VIDEO_MIN_SECONDS * FPS
MAX_FRAMES = 30 * FPS

# Only for matching an existing paid receipt. New requests always use the live rules.
_OLD_PLAYER = ("Unless specifically targeted by the edit, keep the player character exactly as in the input: "
               "same model, body shape, face, hair, clothing, colors, held tools, pose, motion and layering "
               "in front of or behind other objects.")


class ConfirmedFailure(RuntimeError):
    """Only a verified, terminal provider failure permits automatic resubmission."""


def is_timeout(generation):
    """Use only confirmed failure metadata, never a local polling exception."""
    for key in ("error_code", "error_message", "raw_error_message", "code", "message", "error"):
        value = str(generation.get(key, "")).lower().replace("_", " ").replace("-", " ")
        if any(token in value for token in ("timeout", "time out", "timed out", "deadline exceeded", "超时")):
            return True
    return False


def counted_attempts(history):
    return sum(not row.get("timed_out") for row in history)


def timeout_exhausted(history):
    return sum(bool(row.get("timed_out")) for row in history) > MAX_TIMEOUT_RETRIES


def stopped(segment, gid, error):
    return f"HappyWan stopped {segment}, generation_id={gid}: {error}. No further requests or fallback."


def check_stopped(folder):
    """One variant per folder. Completed jobs remain readable, but a missing part stops new work."""
    for ledger in folder.glob("*/attempts.json"):
        rows = read(ledger)
        if rows and rows[-1].get("stopped"):
            row = rows[-1]
            raise ConfirmedFailure(stopped(row["segment"], row["generation_id"], row["error"]))


def wait_for_retry(failed_at):
    if failed_at is not None:
        remaining = failed_at + RETRY_INTERVAL - time.time()
        if remaining > 0:
            log(f"HappyWan failed; waiting {remaining:.1f}s before retry")
            time.sleep(remaining)


def submit(lumos, video, images, prompt):
    """All video edits use Lumos HappyWan with the input clock and original audio restored at delivery."""
    if len(images) > MAX_IMAGES:
        raise ValueError(f"at most {MAX_IMAGES} HappyWan reference images")
    result = lumos.submit_happywan_video(prompt, [video], mode=MODE, images=images,
                                         resolution=RESOLUTION, generate_audio=False)
    gid = result.get("generation_id")
    if not isinstance(gid, str) or not gid.strip():
        raise ValueError("HappyWan submission returned no generation_id")
    return gid


def plan_ranges(count, overlap=2 * FPS, maximum=MAX_FRAMES):
    """Balance consecutive segments so that even the last take has real overlap and usable context."""
    if not MIN_FRAMES <= maximum <= MAX_FRAMES or not 2 <= overlap <= maximum // 2 or count < MIN_FRAMES:
        raise ValueError("invalid HappyWan length or overlap")
    n = max(1, (count - overlap + maximum - overlap - 1) // (maximum - overlap))
    cuts = [round(i * (count - overlap) / n) for i in range(n + 1)]
    return [(a, b + overlap) for a, b in zip(cuts, cuts[1:])]


def dissolve(left, right, start, length, output="game", inputs=("v0", "v1")):
    """Merge two normalized streams on matching source frames; no time removed from the action."""
    a, b = left
    c, d = right
    if not a < c <= start < start + length <= b < d or length < 2:
        raise ValueError("a dissolve needs at least two shared frames inside a continuous shot")
    # Inputs v0/v1 are normalized to the planned lengths and start at PTS 0.
    return (f"[{inputs[0]}]trim=end_frame={start + length - a},settb=1/{FPS},setpts=N[l];"
            f"[{inputs[1]}]trim=start_frame={start - c},settb=1/{FPS},setpts=N[r];"
            f"[l][r]xfade=transition=fade:duration={length / FPS:.9f}:offset={(start-a) / FPS:.9f},"
            f"format=yuv420p,trim=end_frame={d-a},setpts=PTS-STARTPTS[{output}]")


def guidance(style):
    rules = read(ROOT / "assets/prompts.json")
    lines = [rules["style_player" if style else "protagonist"], rules["banknotes"], rules["object_lifecycle"]]
    if not style:
        lines.extend([rules["single_target"], rules["product_flow"]])
    return " ".join(lines)


def bind_target(folder, source_hash, target):
    """Share a single target across all segment IDs and retries of this video."""
    path = folder / "target.json"
    identity = {"source_sha256": source_hash, **target}
    with runtime.locked(str(path)):
        if path.exists():
            if read(path) != identity:
                raise ValueError("exactly one element and replacement per video; use a separate variant directory")
        else:
            write(path, identity)


def reserve(history, reason, prompt, span):
    if history and history[-1]["status"] not in {"failed", "succeeded"}:
        raise ValueError("resolve the pending submission before retrying")
    if timeout_exhausted(history):
        raise ValueError("HappyWan timeout retries exhausted")
    if counted_attempts(history) >= MAX_RETRIES + 1:
        raise ValueError(f"HappyWan segment exhausted the initial edit and {MAX_RETRIES} retries; compare all native takes first")
    if history and not reason.strip():
        raise ValueError("record the observed defect before retrying")
    return {"attempt": len(history) + 1, "reason": reason, "prompt": prompt, "range": list(span),
            "status": "submitting", "model": MODEL}


def verify(result, gid, *, failed=False):
    if not gid or result.get("generation_id") != gid:
        raise ValueError(f"HappyWan generation_id mismatch for {gid}")
    config = result.get("generation_config") or {}
    if not isinstance(config, dict):
        raise ValueError(f"invalid HappyWan generation_config for {gid}")
    for field, expected in (("model", MODEL), ("generation_mode", MODE)):
        if (not failed or field in config) and config.get(field) != expected:
            raise ValueError(f"HappyWan {field} mismatch for {gid}")


def recover(gid, prompt, history):
    lumos, _ = runtime.require_lumos()
    result = lumos.generation(gid)
    verify(result, gid)
    if (result["generation_config"].get("prompt") != prompt
            or gid in {item.get("generation_id") for item in history}):
        raise ValueError("recovery prompt mismatch or reused generation")


def input_filter(span, fit_frames=None):
    """Sample the native source uniformly before the 24 fps conversion for a modest speed-up."""
    a, b = span
    if fit_frames is None:
        if not MIN_FRAMES <= b - a <= MAX_FRAMES:
            raise ValueError("provide a 2–30 second clip or specify fit_frames for a continuous shot")
        return f"fps={FPS},trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS"
    if type(fit_frames) is not int or not MIN_FRAMES <= fit_frames <= min(b-a, MAX_FRAMES):
        raise ValueError("fit_frames must be 2–30 seconds in 24 fps ticks and cannot lengthen the take")
    return (f"settb=AVTB,setpts=PTS-STARTPTS,trim=start={a/FPS:.9f}:end={b/FPS:.9f},"
            f"setpts=(PTS-STARTPTS)*{fit_frames}/{b-a},fps={FPS},"
            f"tpad=stop_mode=clone:stop_duration=1,trim=end_frame={fit_frames},setpts=N")


def edit(folder, source, segment, span, prompt, *, style=False, retry=None, submit_only=False,
         recover_id=None, references=(), fit_frames=None, element=None, replacement=None, product=None):
    """One persistent ledger per source/variant directory and stable segment name, across prompt/range edits."""
    a, b = span
    if not 0 <= a < b <= round(video_info(source)["duration"] * FPS):
        raise ValueError("provide an in-bounds interval in 24 fps ticks")
    uploaded_frames = fit_frames or b-a
    if not segment.strip() or not prompt.strip():
        raise ValueError("segment and prompt required")
    if len(references) > MAX_IMAGES:
        raise ValueError("at most 50 HappyWan reference images")
    reference_hashes = [sha(Path(p)) for p in references]
    source_hash = sha(source)
    folder = Path(folder).resolve() / digest([source_hash, segment])[:24]
    folder.mkdir(parents=True, exist_ok=True)
    ledger = folder / "attempts.json"
    text = prompt.strip() + "\n" + guidance(style)
    if style and any(value is not None for value in (element, replacement, product)):
        raise ValueError("choose a style edit or a single element edit")
    with runtime.locked(str(ledger)):
        history = read(ledger) if ledger.exists() else []
        last = history[-1] if history else None
        if last and (last.get("model") != MODEL or last.get("generation_mode", MODE) != MODE):
            raise ValueError("incompatible HappyWan receipt")
        target = None
        if not style:
            if (last and "target" not in last and retry is None and element is None and replacement is None
                    and product is None):
                # An already submitted legacy request can be collected without a second charge.
                rules = read(ROOT / "assets/prompts.json")
                legacy = prompt.strip() + "\n" + " ".join(
                    rules[k] for k in ("protagonist", "banknotes", "object_lifecycle"))
                if last["prompt"] not in (legacy, legacy.replace(rules["protagonist"], _OLD_PLAYER)):
                    raise ValueError("resume the original request or supply a single element and replacement")
                text = last["prompt"]
            else:
                target = single(element, replacement, segment, product=product)
                text = instruction(target) + "\n" + text
                if last and last.get("target", target) != target:
                    raise ValueError("exactly one element and replacement per video")
                # Resume a pre-upgrade submission without changing its recorded prompt or spending again.
                if last and retry is None:
                    rules = read(ROOT / "assets/prompts.json")
                    saved = last["prompt"].replace(_OLD_PLAYER, rules["protagonist"])
                    if saved == text or (not product and saved + " " + rules["product_flow"] == text):
                        text = last["prompt"]
        if recover_id:
            if not last or last["status"] != "submitting" or retry is not None:
                raise ValueError("recovery applies only to an unacknowledged submission")
            recover(recover_id, last["prompt"], history)
            last.update(status="submitted", generation_id=recover_id, generation_mode=MODE)
            write(ledger, history)
        if not last and retry is not None:
            raise ValueError("no previous take for this segment; verify the original directory, source and segment ID")
        if last and last["status"] == "failed" and (last.get("stopped") or timeout_exhausted(history)
                                                    or counted_attempts(history) >= MAX_RETRIES + 1):
            raise ConfirmedFailure(stopped(segment, last["generation_id"], last["error"]))
        while True:
            if not last or retry is not None:
                protect_player(prompt)
                if not style:
                    if not target:
                        raise ValueError("supply a single element and replacement before retrying a legacy request")
                    text = instruction(target) + "\n" + prompt.strip() + "\n" + guidance(False)
                filters = input_filter(span, fit_frames)
                last = reserve(history, retry or "", text, span)
                if history and history[-1]["status"] == "failed":
                    wait_for_retry(history[-1].get("failed_at", ledger.stat().st_mtime))
                check_stopped(folder.parent)
                if target:
                    bind_target(folder.parent, source_hash, target)
                    last["target"] = target
                lumos, _ = runtime.require_lumos()
                suffix = f"-fit-{fit_frames}" if fit_frames is not None else ""
                clip = folder / f"input-{a}-{b}{suffix}.mp4"
                run([FFMPEG, "-y", "-v", "error", "-i", source, "-an", "-vf", filters,
                     "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", clip])
                if video_info(clip)["frames"] != uploaded_frames or clip.stat().st_size > MAX_BYTES:
                    raise ValueError("check the HappyWan input length or reduce segment size")
                media = lumos.upload(clip, "video-to-video")
                images = [lumos.upload(Path(p), "video-to-video") for p in references]
                last.update(segment=segment, input_sha256=sha(clip), reference_hashes=reference_hashes,
                            fit_frames=fit_frames)
                check_stopped(folder.parent)
                history.append(last)
                write(ledger, history)
                gid = submit(lumos, media, images, text)
                last.update(status="submitted", generation_id=gid, generation_mode=MODE)
                write(ledger, history)
            if last["status"] == "submitting":
                raise ValueError("unacknowledged HappyWan submission; use --recover-id")
            if (last["prompt"] != text or last["range"] != list(span) or last.get("fit_frames") != fit_frames
                    or last.get("reference_hashes", []) != reference_hashes):
                raise ValueError("different prompt/range/images; resume the original request or supply --retry REASON")
            if last["status"] == "failed":
                raise ValueError("failed HappyWan take; check the error and use --retry REASON")
            raw = folder / f"take-{last['attempt']:02d}.mp4"
            if submit_only or (raw.is_file() and last.get("raw_sha256") == sha(raw)):
                return last
            lumos, net = runtime.require_lumos()
            try:
                # A local timeout must leave the original ID resumable.
                result = lumos.wait(last["generation_id"], timeout=None)
            except lumos.GenerationFailed as exc:
                verify(exc.generation, last["generation_id"], failed=True)
                last.update(status="failed", error=str(exc), failed_at=time.time(), timed_out=is_timeout(exc.generation))
                last.update(stopped=timeout_exhausted(history) or counted_attempts(history) >= MAX_RETRIES + 1
                            or uploaded_frames > MAX_FRAMES)
                write(ledger, history)
                if last["stopped"]:
                    raise ConfirmedFailure(stopped(segment, last["generation_id"], exc)) from exc
                retry = f"Confirmed generation failure: {last['generation_id']}"
                continue
            verify(result, last["generation_id"])
            net.download(lumos.result_urls(result)[0], raw)
            info = video_info(raw)
            if abs(info["duration"] * FPS - uploaded_frames) > 6:
                last.update(status="failed", error="unexpected duration", failed_at=time.time())
                write(ledger, history)
                raise ValueError("HappyWan output duration differs by more than six frames")
            last.update(status="succeeded", raw=str(raw), raw_sha256=sha(raw))
            write(ledger, history)
            return last


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job-dir", type=Path, required=True, help="one directory per variant")
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--segment", required=True)
    parser.add_argument("--frames", type=int, nargs=2, required=True)
    parser.add_argument("--fit-frames", type=int, help="fit one continuous shot to this many 24 fps input frames")
    parser.add_argument("--prompt-file", type=Path, required=True)
    parser.add_argument("--reference", type=Path, action="append", default=[])
    parser.add_argument("--style", action="store_true")
    parser.add_argument("--element", help="single source object class for the entire variant")
    parser.add_argument("--replacement", help="single replacement shared by all segments of this variant")
    parser.add_argument("--product", help="appearance of the same item after processing and at handoff")
    parser.add_argument("--retry", metavar="REASON")
    parser.add_argument("--recover-id")
    parser.add_argument("--submit-only", action="store_true")
    args = parser.parse_args()
    result = edit(args.job_dir, args.source, args.segment, args.frames,
                  args.prompt_file.read_text(encoding="utf-8-sig"), style=args.style,
                  retry=args.retry, submit_only=args.submit_only, recover_id=args.recover_id, references=args.reference,
                  fit_frames=args.fit_frames, element=args.element, replacement=args.replacement, product=args.product)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
