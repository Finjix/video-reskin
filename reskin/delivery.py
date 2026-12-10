"""Stage an exact delivery encode and publish its reviewed bytes, including local repairs."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from reskin import runtime, screening
from reskin.common import DELIVERY_FPS_FILTER, FFMPEG, FPS, digest, packet_times, probe, read, run, sha, video_info, write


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


def inspect_encode(video, source, size, audio_tracks):
    info = video_info(video)
    streams = probe(video)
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


def stage(folder, source, context, build, repair, *, size, audio_tracks, actions, flags, card_seconds):
    """Only the manifest committed after all evidence succeeds can be published."""
    folder.mkdir(parents=True, exist_ok=True)
    pending = folder / "pending.json"
    pending.unlink(missing_ok=True)
    with TemporaryDirectory(dir=folder) as td:
        temp = Path(td) / "candidate.mp4"
        if repair is None:
            build(temp)
        else:
            shutil.copyfile(repair, temp)
        count, source_duration = inspect_encode(temp, source, size, audio_tracks)
        checksum = sha(temp)
        token = digest([context, checksum, actions, flags, card_seconds])
        evidence = folder / token
        evidence.mkdir(exist_ok=True)
        video = evidence / "candidate.mp4"
        temp.replace(video)
    # Compare both on the final presentation clock, including the last rounded tick.
    reference = evidence / "source-24fps.mp4"
    filters = (f"{DELIVERY_FPS_FILTER},scale={size[0]}:{size[1]},setsar=1,"
               f"tpad=stop_duration={1 / FPS}:stop_mode=clone")
    run([FFMPEG, "-v", "error", "-y", "-i", source, "-map", "0:v:0", "-an", "-vf", filters,
         "-frames:v", str(count), "-c:v", "libx264", "-crf", "12", "-threads:v", "4", reference])
    labels = [f"#{n} {n / FPS:.3f}s" for n in range(count)]
    stats = screening.block_stats(reference, 0, video, 0, count, size, evidence / "screen")
    final_flags, _ = screening.flicker_flags(stats, range(count))
    card = None if card_seconds is None else min(count, max(0, round(float(card_seconds) * FPS)))
    if card_seconds is not None and float(card_seconds) >= source_duration:
        card = count
    if card is not None:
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
    if card is not None:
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
              "source": str(source), "source_at_24fps": str(reference), "frames": count, "actions": actions,
              "planned_card_frame": card, "boundary_sheets": boundary, "segment_flags": flags,
              "final_flags": final_flags, "sheets": sheets, "strips": strips, "template": str(template)}
    write(evidence / "evidence.json", report)
    write(pending, report)
    return report


def validate_review(report, review):
    if not isinstance(review, dict):
        raise ValueError("supply the completed final review JSON object")
    if (review.get("review_id"), review.get("sha256")) != (report["review_id"], report["sha256"]):
        raise ValueError("review belongs to a different candidate or plan")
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


def publish(folder, context, review, destination, receipt_path):
    pending = folder / "pending.json"
    if not pending.is_file():
        raise ValueError("assemble a final candidate before publishing")
    report = read(pending)
    if report["context"] != context:
        raise ValueError("the plan or reviewed generations changed; assemble again")
    validate_review(report, review)
    video = Path(report["candidate"])
    checksum = report["sha256"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    with runtime.locked(str(destination.resolve()).casefold()):
        with TemporaryDirectory(dir=destination.parent) as td:
            copy = Path(td) / "reviewed.mp4"
            shutil.copyfile(video, copy)
            if sha(copy) != checksum:
                raise ValueError("candidate changed after review; assemble again")
            previous = read(receipt_path) if receipt_path.is_file() else {}
            existing = sha(destination) if destination.exists() else None
            if existing is not None and existing != checksum:
                managed = previous.get("path") == str(destination) and previous.get("sha256") == existing
                legacy = not previous and review.get("previous_delivery_sha256") == existing
                if not (managed or legacy):
                    raise FileExistsError(f"delivery filename is already occupied: {destination}")
                copy.replace(destination)
            elif existing is None:
                if os.name == "nt":
                    copy.rename(destination)
                else:
                    os.link(copy, destination)
            write(receipt_path, {"path": str(destination), "sha256": checksum, "review": review,
                                 "candidate": str(video), "source": report["source"]})
    return str(destination)
