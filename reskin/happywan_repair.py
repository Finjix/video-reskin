"""Target failing intervals and compare local replacements on the encoded delivery clock."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from reskin.common import FPS, digest, read, sha, write
from reskin.delivery import improves, repair_surfaces


def spans(parts, seams):
    """Exposure on the final timeline, including both contributors during a dissolve."""
    result = [list(p["range"]) for p in parts]
    it = iter(seams)
    for i in range(1, len(parts)):
        if parts[i].get("hard_cut"):
            continue
        start, _, end = next(it), next(it), next(it)
        result[i-1][1], result[i][0] = end, start
    return result


def diagnose(plan, report, seams):
    parts = plan["parts"]
    shown = spans(parts, seams)
    tasks = []
    for row in report["repairs"]:
        for a, b in row["blocked"]:
            affected = [i for i, (lo, hi) in enumerate(shown) if a < hi and b > lo]
            tasks.append({"id": row["id"], "kind": row["kind"], "frames": [a, b],
                          "seconds": [round(a / FPS, 3), round(b / FPS, 3)], "parts": affected,
                          "next": row["next"], "crop": row["crop"]})
    for flag in report["final_flags"]:
        if flag["kind"] not in {"seam-jump", "early-return", "end-card-change"}:
            continue
        if flag["kind"] == "seam-jump":
            joins = [i for i in range(1, len(shown)) if not parts[i].get("hard_cut")]
            if not joins:
                continue
            j = min(joins, key=lambda i: abs(flag["frame"] - (shown[i][0]+shown[i-1][1])/2))
            affected = [j-1, j]
            action = ("Compare the same motion in both uncut takes. Try a quieter point in their common "
                      "window before regenerating. Inspect the entrance, midpoint and exit again.")
        else:
            affected = []
            action = "Verify the first end-card frame against the source and restore the original tail."
        tasks.append({"id": flag["id"], "kind": flag["kind"], "frames": flag["frames"],
                      "parts": affected, "next": action})
    return {"review_id": report["review_id"], "sha256": report["sha256"],
            "decision": "repair" if report["repairs"] else "inspect_flags" if tasks else "visual_review",
            "region_checks": sum(r["kind"] != "surface" for r in report.get("regions", [])), "tasks": tasks}


def repair(plan, folder, *, candidate=None, alternatives=()):
    """Try existing media only. A supplied final encode may include overlays, so never rebuild it from raw."""
    from reskin.happywan_finish import finish

    folder = Path(folder).resolve()
    if alternatives and candidate is None:
        raise ValueError("supply the current candidate when testing complete repaired exports")
    # Manage the correction here, after selecting takes. Do not run it twice.
    best = finish(plan, folder, candidate, defer_restore=True)
    initial = best["diagnosis"]
    best_plan = deepcopy(plan)
    log = []
    key = best["continuity_key"]

    def evaluate(variant, media):
        token = digest([variant, sha(media) if media is not None else None, key])
        trial = folder / "trials" / token
        if key:
            spec = read(folder / "continuity-plan.json")
            # Resolve template paths without copying or modifying a user's files.
            for row in spec["checks"]:
                if "templates" in row:
                    row["templates"] = [str((folder / p).resolve()) for p in row["templates"]]
            write(trial / "continuity-plan.json", spec)
        return finish(variant, trial, media, defer_restore=True)

    def attempt(variant, media=None, strategy="alternative"):
        nonlocal best_plan, best
        result = evaluate(variant, media)
        accept = improves(best, result)
        log.append({"strategy": strategy, "candidate": result["candidate"], "sha256": result["sha256"], "improved": accept,
                    "diagnosis": result["diagnosis"]})
        if accept:
            best_plan, best = variant, result

    if candidate is not None:
        for path in alternatives:
            if not best["diagnosis"]["tasks"]:
                break
            if sha(path) != best["sha256"]:
                attempt(best_plan, Path(path))
    else:
        for i, part in enumerate(plan["parts"]):
            for alternative in part.get("alternatives", []):
                # A property failure should change only the take visible during that failure.
                if not any(i in task["parts"] and task["kind"] != "seam-jump"
                           for task in best["diagnosis"]["tasks"]):
                    break
                if sha(Path(alternative)) != sha(Path(best_plan["parts"][i]["raw"])):
                    variant = deepcopy(best_plan)
                    variant["parts"][i]["raw"] = alternative
                    attempt(variant)
        for i, part in enumerate(best_plan["parts"]):
            if not any(task["kind"] == "seam-jump" and i == task["parts"][-1]
                       for task in best["diagnosis"]["tasks"]):
                continue
            if part.get("window") and part["dissolve"][0] != "auto":
                variant = deepcopy(best_plan)
                variant["parts"][i]["dissolve"][0] = "auto"
                attempt(variant, strategy="transition")

    # Partial exhaustion permits only a supplied repair of those specific parts.
    reason = best["postprocess"]
    if reason and (reason == "user-requested" or candidate is None):
        best, trials = repair_surfaces(best, folder / "trials" / best["review_id"],
                                       lambda media: evaluate(best_plan, media), best_plan.get("foreground_mask"))
        log.extend(trials)

    if any(r["improved"] for r in log):
        from reskin.delivery import continuity_key
        if key != continuity_key(folder):
            raise ValueError("continuity checks changed during repair")
        # Re-check the selected bytes with the original survey and bind the review to the selected plan.
        media = Path(best["candidate"]) if reason else None
        selected = finish(best_plan, folder, media)
        if selected["sha256"] != best["sha256"]:
            raise ValueError("selected export changed during repair")
        best = selected
    selected_plan = write(folder / "selected-plan.json", best_plan)
    write(folder / "repair-history.json", {"initial": initial, "trials": log, "selected": best["diagnosis"]})
    return {**best, "selected_plan": str(selected_plan)}
