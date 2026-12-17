"""Stage a 24 fps review master and publish a validated, double-rate delivery."""
from __future__ import annotations

import os
import shutil
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from reskin import interpolate, runtime, screening, surfaces
from reskin.common import DELIVERY_FPS_FILTER, FFMPEG, FPS, digest, packet_times, probe, read, run, sha, video_info, write


def postprocess_reason(option, parts, exhausted, *, candidate=None):
    """Require an explicit exception. A failed check or an ordinary redo is never consent."""
    if option is None:
        if candidate is not None:
            raise ValueError("external repairs require --postprocess user-requested or exhausted:<part>")
        return None
    if option == "user-requested":
        return option
    if isinstance(option, str) and option.startswith("exhausted:"):
        numbers = option.split(":", 1)[1].split(",")
        if all(n.isdecimal() and 1 <= int(n) <= len(parts) for n in numbers):
            indices = {int(n) - 1 for n in numbers}
            if not exhausted or not all(exhausted(parts[i]) for i in indices):
                raise ValueError("retry budget still available or missing completed attempt records")
            if len(indices) < len(parts) and candidate is None:
                raise ValueError("use a candidate repaired only within the exhausted parts")
            return option
    raise ValueError("use user-requested or exhausted:<1-based part numbers> only if no take qualifies")


def segment_flags(rows):
    flags = {}
    for row in rows:
        evidence = {Path(p).stem: p for p in row["strips"] if Path(p).is_file()}
        peaks = {f["frame"] for f in row["flags"]}
        for index, seam in enumerate(sorted(row.get("joins", [])), 1):
            if seam not in peaks and f"{row['id']}-J{index:02d}" not in evidence:
                raise ValueError(f"run check again for the missing join at frame {seam}")
        for flag in row["flags"]:
            if flag["id"] not in evidence:
                raise ValueError(f"run check again for the missing strip {flag['id']}")
            flags[flag["id"]] = {**flag, "strip": evidence[flag["id"]]}
    return flags


def evidence_ready(row):
    """Older jobs may have only a subset of the join or flag strips."""
    if not row.get("sheets") or "flags" not in row or "strips" not in row:
        return False
    if not all(Path(p).is_file() for p in [*row["sheets"], *row["strips"]]):
        return False
    try:
        segment_flags([row])
    except ValueError:
        return False
    return True


def inspect_encode(video, source, size, audio_tracks):
    streams = probe(video)
    info = video_info(video, streams)
    picture = next(s for s in streams["streams"] if s["codec_type"] == "video")
    sound = [s for s in streams["streams"] if s["codec_type"] == "audio"]
    if ("mp4" not in streams["format"]["format_name"].split(",") or
            (picture["codec_name"], picture["profile"], picture["pix_fmt"]) != ("h264", "High", "yuv420p") or
            (info["width"], info["height"]) != size):
        raise ValueError("candidate must match delivery dimensions and H.264 High yuv420p MP4 format")
    if len(sound) != audio_tracks or any((s["codec_name"], s.get("profile"), s["channels"], s["sample_rate"]) !=
                                          ("aac", "LC", 2, "44100") for s in sound):
        raise ValueError("candidate audio tracks must match the delivery audio format and count")
    source_duration = video_info(source)["duration"]
    times = packet_times(video)
    if (info["fps"] != FPS or any(abs(t - n / FPS) > .0011 for n, t in enumerate(times))
            or abs(info["duration"] - source_duration) > 1 / FPS + .001):
        raise ValueError("candidate must follow the source duration on the constant 24 fps delivery clock")
    run([FFMPEG, "-v", "error", "-xerror", "-i", video, "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-"])
    return len(times), source_duration


def continuity_key(folder):
    from reskin.continuity import plan_hash
    return plan_hash(folder / "continuity-plan.json")


def delivery_fps():
    rate = os.environ.get("RESKIN_DELIVERY_FPS", str(interpolate.OUTPUT_FPS))
    if rate not in (str(FPS), str(interpolate.OUTPUT_FPS)):
        raise ValueError("RESKIN_DELIVERY_FPS must be 48 or 24")
    return int(rate)


def delivered(previous, report, path):
    return (previous.get("candidate") == report["candidate"] and previous.get("path") == str(path)
            and previous.get("master_sha256", previous.get("sha256")) == report["sha256"]
            and previous.get("fps", FPS) == delivery_fps() and path.is_file() and sha(path) == previous["sha256"])


def survey_cuts(survey):
    times = [row["time"] for row in survey.get("cuts", []) if row.get("kind") == "hard_cut"]
    times.extend(row[k] for row in survey.get("non_game", []) for k in ("start", "end"))
    return [round(float(t) * FPS) for t in times]


def progress(folder, context, receipt):
    pending = folder / "pending.json"
    report = read(pending) if pending.is_file() else {}
    if report.get("context") != context or report.get("continuity_key") != continuity_key(folder):
        return {"next": "assemble"}
    candidate = Path(report["candidate"])
    if not candidate.is_file() or sha(candidate) != report["sha256"]:
        return {"next": "assemble"}
    if report.get("repairs"):
        return {"next": "repair", "repairs": report["repairs"], "candidate": str(candidate)}
    previous = read(receipt) if receipt.is_file() else {}
    path = Path(previous.get("path", ""))
    if delivered(previous, report, path):
        return {"next": "done", "delivery": str(path)}
    if "postprocess" not in report:
        return {"next": "assemble"}
    return {"next": "publish", "candidate": str(candidate), "review_id": report["review_id"],
            "review_page": report.get("review_page")}


def improves(old, new):
    """Never trade one blocked action for another, or a good transition for a new jump."""
    def defects(report):
        blocks = {(r["id"], i) for r in report["repairs"] for a, b in r["blocked"] for i in range(a, b)}
        owners = {t["id"]: tuple(t["parts"]) for t in report.get("diagnosis", {}).get("tasks", [])}
        flags = Counter((r["kind"], owners.get(r.get("id"), ())) for r in report["final_flags"]
                        if r["kind"] in ("early-return", "end-card-change", "seam-jump"))
        return blocks, flags

    a, x = defects(old)
    b, y = defects(new)
    return (b <= a and all(n <= x.get(k, 0) for k, n in y.items())
            and (b != a or sum(y.values()) < sum(x.values())))


def repair_surfaces(original, directory, evaluate, mask=None):
    """Run a full recheck after each encode. Refine only residuals, using the initial input."""
    def remaining(report):
        return sum(end - start for row in report["repairs"] if row["kind"] == "surface"
                   for start, end in row["blocked"])

    best, trials, recheck = original, [], None
    if not remaining(original):
        return best, trials
    for strategy in ("surface", "surface-refine"):
        path = surfaces.repair_export(original, directory / f"{strategy}.mp4", mask=mask, recheck=recheck)
        trial = evaluate(path)
        accepted = improves(best, trial)
        trials.append({"strategy": strategy, "improved": accepted, **{
            k: trial[k] for k in ("candidate", "sha256", "surface_report", "diagnosis") if k in trial}})
        if accepted:
            best = trial
        if not 0 < remaining(trial) <= remaining(original):
            break
        recheck = trial
    return best, trials


def stage(folder, source, context, build, repair, *, size, audio_tracks, actions, flags, card_seconds,
          segment_reports=(), seams=(), dissolves=(), surface_check=False, postprocess=None,
          parts=(), exhausted=None, defer_restore=False, foreground_mask=None):
    """Reuse a complete matching candidate. Commit the pending manifest only after all evidence succeeds."""
    from reskin.review_page import write_page

    postprocess = postprocess_reason(postprocess, parts, exhausted, candidate=repair)
    if foreground_mask is not None and not postprocess:
        raise ValueError("foreground masks require --postprocess")
    auto_restore = surface_check and bool(postprocess) and repair is None and not defer_restore
    folder.mkdir(parents=True, exist_ok=True)
    pending = folder / "pending.json"
    seams = sorted(set(seams))
    region_key = continuity_key(folder)
    if surface_check:
        actions = [*actions, "逐段对照原片主角的脸、衣帽、体型和工具，核对接缝两侧及遮挡后再出场"]
    checks = [surfaces.VERSION] if surface_check else []
    if auto_restore:
        checks.append(surfaces.RESTORE_VERSION)
    build_key = digest([context, seams, dissolves, region_key, sha(source), sha(repair) if repair is not None else None,
                        size, audio_tracks, actions, flags, card_seconds, postprocess, *checks])
    previous = read(pending) if pending.is_file() else {}
    if previous.get("build_key") == build_key:
        files = [previous["source_at_24fps"], previous["template"], *(r["crop"] for r in previous.get("regions", [])),
                 *previous["sheets"], *previous["strips"], *previous["boundary_sheets"]]
        if checks:
            files.append(previous["surface_report"])
        candidate = Path(previous["candidate"])
        if (candidate.is_file() and sha(candidate) == previous["sha256"]
                and all(Path(p).is_file() for p in files)):
            write_page(previous, segment_reports)
            return previous

    def evaluate(media, reference=None):
        return _evaluate(folder, source, context, build, media, size, audio_tracks, actions, flags, card_seconds,
                         segment_reports, seams, dissolves, checks, region_key, build_key, reference)

    report = evaluate(repair)
    if auto_restore and any(r["kind"] == "surface" for r in report["repairs"]):
        first = report["surface_report"]
        reference = Path(report["source_at_24fps"])
        with TemporaryDirectory(dir=folder) as td:
            report, trials = repair_surfaces(report, Path(td), lambda video: evaluate(video, reference), foreground_mask)
        report["surface_repair"] = {"before": first, "after": report["surface_report"],
                                    "improved": any(t["improved"] for t in trials), "trials": trials}
    report["postprocess"] = postprocess
    write(Path(report["candidate"]).with_name("evidence.json"), report)
    write(pending, report)
    return report


def _evaluate(folder, source, context, build, repair, size, audio_tracks, actions, flags, card_seconds,
              segment_reports, seams, dissolves, checks, region_key, build_key, aligned):
    from reskin.review_page import write_page

    with TemporaryDirectory(dir=folder) as td:
        temp = Path(td) / "candidate.mp4"
        if repair is None:
            build(temp)
        else:
            shutil.copyfile(repair, temp)
        count, source_duration = inspect_encode(temp, source, size, audio_tracks)
        checksum = sha(temp)
        token = digest([context, checksum, actions, flags, card_seconds, seams, dissolves, region_key, *checks])
        evidence = folder / token
        evidence.mkdir(exist_ok=True)
        video = evidence / "candidate.mp4"
        temp.replace(video)
    # Compare both on the final presentation clock, including the last rounded tick.
    reference = evidence / "source-24fps.mp4"
    filters = (f"{DELIVERY_FPS_FILTER},scale={size[0]}:{size[1]},setsar=1,"
               f"tpad=stop_duration={1 / FPS}:stop_mode=clone")
    if aligned is None:
        run([FFMPEG, "-v", "error", "-y", "-i", source, "-map", "0:v:0", "-an", "-vf", filters,
             "-frames:v", str(count), "-c:v", "libx264", "-crf", "12", "-threads:v", "4", reference])
    elif aligned != reference:
        # Same assembly, same aligned source. Do not resample a long original just to verify the correction.
        shutil.copyfile(aligned, reference)
    regions = []
    if region_key:
        from reskin.continuity import audit
        audit_result = audit(video, folder / "continuity-plan.json", evidence / "regions", reference=reference)
        if audit_result["spec_sha256"] != region_key:
            raise ValueError("the continuity plan changed during screening")
        regions = [{k: row[k] for k in ("id", "kind", "blocked", "crop", "next", "worst_frame")}
                   for row in audit_result["checks"]]
    if checks:
        regions.append(surfaces.scan(reference, video, evidence))
    repairs = [row for row in regions if row["blocked"]]
    labels = [f"#{n} {n / FPS:.3f}s" for n in range(count)]
    stats = screening.block_stats(reference, 0, video, 0, count, size, evidence / "screen")
    transition_frames = set(seams)
    for start, end in dissolves:
        transition_frames.update(range(start, end + 1))
    final_flags, _ = screening.flicker_flags(stats, range(count), transition_frames)
    final_flags.extend(screening.join_flags(stats, seams, dissolves))
    card = None if card_seconds is None else min(count, max(0, round(float(card_seconds) * FPS)))
    if card_seconds is not None and float(card_seconds) >= source_duration:
        card = count
    if card is not None and card < count:
        # A few original gameplay frames spliced in early match the source perfectly.
        # Look for the abrupt loss of an established edit immediately before the title.
        first = card
        while first > max(0, card - FPS // 2) and stats["changed"][first - 1] == 0:
            first -= 1
        if 0 < first < card < count and screening.median(stats["changed"][max(0, first - 6):first]) >= 2:
            final_flags.append({"kind": "early-return", "frames": [first, card], "frame": first,
                                "score": stats["peak"][first - 1], "block": stats["peak_block"][first - 1],
                                "note": "edited gameplay appears to return to the original before the planned end card"})
        # A stable but wrong graphic can differ throughout the tail without ever flickering.
        differences = {n: stats["peak"][n] for n in range(card, count)
                       if stats["peak"][n] >= screening.CHANGE_LEVEL}
        for first, last, peak in screening.group(differences):
            final_flags.append({"kind": "end-card-change", "frames": [first, last + 1], "frame": peak,
                                "score": differences[peak], "block": stats["peak_block"][peak],
                                "note": "the planned original end card differs from the source"})
    final_flags = screening.number(final_flags, "FINAL-")
    strips = screening.strips(reference, 0, video, 0, final_flags, labels, size, stats["grid"], evidence / "strips")
    sheets = screening.triplet_sheets(reference, video, range(0, count, FPS // screening.SAMPLE_FPS),
                                      labels, size, evidence / "sheets")
    boundary = []
    if card is not None and card < count:
        frames = list(range(max(0, card - 4), min(count, card + 4)))
        boundary = screening.triplet_sheets(reference, video, frames, labels, size, evidence / "end-card")
    all_flags = [*flags, *(f["id"] for f in final_flags)]
    template = evidence / "review-template.json"
    write(template, {"review_id": token, "sha256": checksum, "watched_full_speed": False,
                     "playback_and_audio": "", "actions": dict.fromkeys(actions, ""), "protected_content": "",
                     "source_card_frame": None, "candidate_card_frame": None, "boundary_observation": "",
                     "flag_groups": [{"ids": [identifier], "disposition": None, "reason": ""}
                                     for identifier in all_flags]})
    report = {"review_id": token, "context": context, "sha256": checksum, "candidate": str(video),
              "build_key": build_key, "review_page": str(evidence / "review.html"),
              "continuity_key": region_key, "regions": regions, "repairs": repairs,
              "source": str(source), "source_at_24fps": str(reference), "frames": count, "actions": actions,
              "planned_card_frame": card, "boundary_sheets": boundary, "segment_flags": flags,
              "final_flags": final_flags, "sheets": sheets, "strips": strips, "template": str(template)}
    if checks:
        report["surface_report"] = str(evidence / "surface.json")
    write_page(report, segment_reports)
    write(evidence / "evidence.json", report)
    return report


def review_input(args):
    if args.input:
        return read(args.input)
    return {"review_id": args.reviewed, "summary": (args.reason or "").strip(),
            "card_frame": args.card_frame}


def validate_review(report, review):
    if report.get("repairs"):
        raise ValueError("continuity defects remain; repair and reassemble: " + str(report["repairs"]))
    if not isinstance(review, dict):
        raise ValueError("supply the completed final review JSON object")
    if review.get("review_id") != report["review_id"] or review.get("sha256", report["sha256"]) != report["sha256"]:
        raise ValueError("review belongs to a different candidate or plan")
    if "summary" in review and "watched_full_speed" not in review:
        if any(f["kind"] == "seam-jump" for f in report.get("final_flags", [])):
            raise ValueError("seam-jump: repair and recheck the join or document each finding in the review JSON")
        if not isinstance(review["summary"], str) or not review["summary"].strip():
            raise ValueError("give the final playback and flag review with --reason")
        planned = report["planned_card_frame"]
        frame = review.get("card_frame")
        if frame is None and planned in (None, report["frames"]):
            return
        if type(frame) is not int or not 0 <= frame <= report["frames"] or (planned is not None and frame != planned):
            raise ValueError(f"confirm the observed end-card cut with --card-frame (planned {planned})")
        return
    if "sha256" not in review:
        raise ValueError("keep the candidate SHA-256 from the supplied review template")

    def observed(value):
        return isinstance(value, str) and bool(value.strip())
    if review.get("watched_full_speed") is not True or not all(observed(review.get(k)) for k in
            ("playback_and_audio", "protected_content", "boundary_observation")):
        raise ValueError("record full-speed playback, sound, protected content and the end-card boundary")
    notes = review.get("actions")
    if not isinstance(notes, dict) or set(notes) != set(report["actions"]) or not all(map(observed, notes.values())):
        raise ValueError("record what happened during each listed action or target transition")
    count = report["frames"]
    card = review.get("source_card_frame")
    other = review.get("candidate_card_frame")
    if (type(card) is not int or type(other) is not int or card != other or not 0 <= card <= count
            or (report["planned_card_frame"] is not None and card != report["planned_card_frame"])):
        raise ValueError("source, candidate and surveyed end-card frames must agree (use frame count for no card)")
    expected = set(report["segment_flags"]) | {f["id"] for f in report["final_flags"]}
    groups = review.get("flag_groups")
    if not isinstance(groups, list):
        raise ValueError("supply a disposition for every flag")
    covered = set()
    for group in groups:
        ids = group.get("ids") if isinstance(group, dict) else None
        if (not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids)
                or len(set(ids)) != len(ids) or set(ids) & covered or not observed(group.get("reason"))):
            raise ValueError("each group needs distinct flag IDs and an observed reason")
        if group.get("disposition") not in ("source_match", "intended_change", "fixed_in_candidate", "accepted_limitation"):
            raise ValueError("each flag group needs a resolved disposition before publication")
        covered.update(ids)
    if expected != covered:
        raise ValueError(f"flag dispositions differ: missing {sorted(expected-covered)}, extra {sorted(covered-expected)}")


def publish(folder, context, review, destination, receipt_path, *, cuts=()):
    pending = folder / "pending.json"
    if not pending.is_file():
        raise ValueError("assemble a final candidate before publishing")
    report = read(pending)
    if ("postprocess" not in report or report["context"] != context
            or report.get("continuity_key") != continuity_key(folder)):
        raise ValueError("the plan or reviewed generations changed; assemble again")
    validate_review(report, review)
    video = Path(report["candidate"])
    checksum = report["sha256"]
    if "summary" in review and "watched_full_speed" not in review:
        review = {**review, "sha256": checksum,
                  "flag_ids": [*report["segment_flags"], *(f["id"] for f in report["final_flags"])]}
    destination.parent.mkdir(parents=True, exist_ok=True)
    with runtime.locked(str(destination.resolve()).casefold()):
        if sha(video) != checksum:
            raise ValueError("candidate changed after review; assemble again")
        previous = read(receipt_path) if receipt_path.is_file() else {}
        if delivered(previous, report, destination):
            return str(destination)
        existing = sha(destination) if destination.exists() else None
        if existing is not None and existing != checksum:
            managed = previous.get("path") == str(destination) and previous.get("sha256") == existing
            legacy = not previous and review.get("previous_delivery_sha256") == existing
            if not (managed or legacy):
                raise FileExistsError(f"delivery filename is already occupied: {destination}")
        rate = delivery_fps()
        with TemporaryDirectory(dir=destination.parent) as td:
            copy = Path(td) / "delivery.mp4"
            interpolation = None
            if rate == interpolate.OUTPUT_FPS:
                interpolation = interpolate.convert(video, copy, cuts=[*cuts, report.get("planned_card_frame")])
                if interpolation["source_sha256"] != checksum:
                    raise ValueError("master changed after review")
            else:
                shutil.copyfile(video, copy)
            result_hash = sha(copy)
            if result_hash != (interpolation["sha256"] if interpolation else checksum):
                raise ValueError("delivery changed after verification")
            if existing is None:
                if os.name == "nt":
                    copy.rename(destination)
                else:
                    os.link(copy, destination)
            elif sha(destination) != existing:
                raise FileExistsError(f"delivery changed during export: {destination}")
            elif existing != result_hash:
                copy.replace(destination)
            write(receipt_path, {"path": str(destination), "sha256": result_hash, "review": review,
                                 "master_sha256": checksum, "fps": rate, "interpolation": interpolation,
                                 "postprocess": report.get("postprocess"),
                                 "candidate": str(video), "source": report["source"]})
    return str(destination)
