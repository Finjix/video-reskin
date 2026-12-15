"""Check surveyed moving regions on the final encode. Optional dependencies: opencv-python-headless, numpy."""
from __future__ import annotations

import argparse
import json
from contextlib import ExitStack
from pathlib import Path

from reskin.common import FPS, digest, read, sha, write

AUDIT_VERSION = 4  # Changes to scoring invalidate cached decisions.


def plan_hash(path):
    """Include every example image so a replaced template invalidates prior decisions."""
    if not path.is_file():
        return None
    return digest([AUDIT_VERSION, sha(path), [sha(path.parent / item) for check in read(path)["checks"]
                                             for item in check.get("templates", [])]])


REPAIR = {
    "player": "Restore the source costume, face and silhouette. Retry only the affected shot with material-only guidance.",
    "cleared": "Select a take with an empty machine at the correct time or retry with empty-state guidance.",
    "carried": "Restore the replacement's identifying parts under occlusion. Check entry, carry, transfer and exit.",
    "product": "Check the processed output, storage, handoff and corresponding order icon. Retry the mismatched stage.",
    "preserved": "Check occlusions. Select or regenerate a take that preserves the non-target through movement and rest.",
    "material": "Compare the same surface before and after the transition. Restore grain, light and props across the shot. Prefer one continuous take.",
}


def box_at(keys, tick):
    """Linearly interpolate x,y,w,h on the survey canvas. Single-frame observations are allowed."""
    for a, b in zip(keys, keys[1:]):
        if a[0] <= tick <= b[0]:
            t = (tick - a[0]) / (b[0] - a[0])
            return [x + (y - x) * t for x, y in zip(a[1:], b[1:])]
    if tick == keys[0][0]:
        return keys[0][1:]
    raise ValueError("outside the surveyed region")


def violations(scores, lower, upper, hold):
    """Half-open runs of sustained misses, retaining short misses for the reviewer."""
    runs = []
    for frame, score in scores:
        if lower <= score <= upper:
            continue
        if not runs or runs[-1][1] != frame:
            runs.append([frame, frame + 1])
        else:
            runs[-1][1] += 1
    return [r for r in runs if r[1] - r[0] >= hold], runs


def metric(rule, base):
    import cv2 as cv
    import numpy as np

    if rule.get("kind") == "material":
        measure = rule.get("measure")
        if (measure not in {"grain", "color", "light"} or "max" not in rule or "min" in rule
                or "hsv" in rule or "templates" in rule or len(rule["keys"]) < 2):
            raise ValueError("material needs a tracked surface, grain/color/light measurement and maximum drift")
        anchor = None

        def drift(crop):
            """Compare a tracked patch to its own pre-transition appearance, even across gradual fades."""
            nonlocal anchor
            if measure == "grain":
                # A double angle treats opposite edges of the same plank as one direction.
                gray = cv.GaussianBlur(cv.cvtColor(crop, cv.COLOR_BGR2GRAY), (5, 5), 1.1)
                dx = cv.Sobel(gray, cv.CV_32F, 1, 0)
                dy = cv.Sobel(gray, cv.CV_32F, 0, 1)
                mag = np.hypot(dx, dy)
                weight = 1 / (mag + 1e-5)
                signature = np.array([((dx*dx - dy*dy)*weight).sum(), (2*dx*dy*weight).sum()])
                signature = signature / (mag.sum() + 1e-5) / 2
            elif measure == "light":
                signature = np.percentile(crop.max(axis=2), 97) / 255
            else:
                signature = np.median(crop.reshape(-1, 3), axis=0) / 255
            if anchor is None:
                anchor = signature
            delta = signature - anchor
            return min(1., float(np.linalg.norm(delta) if measure == "grain" else np.max(np.abs(delta))))

        return drift

    if "hsv" in rule:
        limits = rule["hsv"]
        if not limits or "templates" in rule or ("relative_to" in rule and not rule["relative_to"]):
            raise ValueError("specify HSV bands or templates, with non-empty color ranges")

        def bands(pixels, ranges):
            mask = np.zeros(pixels.shape[:2], np.uint8)
            for lo, hi in ranges:
                mask |= cv.inRange(pixels, tuple(lo), tuple(hi))
            return mask

        def coverage(crop):
            pixels = cv.cvtColor(crop, cv.COLOR_BGR2HSV)
            mask = bands(pixels, limits)
            area = cv.countNonZero(mask)
            if "components" in rule:
                # Count only discrete, well-shaped features. Discard compression speckles and long lines.
                shape = rule["components"]
                clean = cv.morphologyEx(mask, cv.MORPH_OPEN, np.ones((3, 3), np.uint8))
                stats = cv.connectedComponentsWithStats(clean)[2][1:]
                lo, hi = shape["aspect"]
                valid = [int(s) for x, y, w, h, s in stats if lo <= w/h <= hi
                         and shape["min_area"] <= s <= shape.get("max_area", mask.size)]
                area = sum(valid) if len(valid) >= shape.get("count", 1) else 0
            if "relative_to" in rule:
                # E.g. bill area per unit of yellow body area in a crowded net.
                body = cv.countNonZero(bands(pixels, rule["relative_to"]))
                return area / body if body else 0.0
            return area / mask.size

        return coverage
    # Use small distinctive features (e.g. eye + bill), never a full scene or a flat swatch.
    features = []
    for path in rule["templates"]:
        image = cv.imdecode(np.fromfile(base / path, np.uint8), cv.IMREAD_GRAYSCALE)
        if image is None or image.std() < 5:
            raise ValueError(f"unusable feature template: {path}")
        for scale in rule.get("scales", [.75, 1, 1.25]):
            resized = cv.resize(image, None, fx=scale, fy=scale)
            features.extend([resized, cv.flip(resized, 1)])
    if not features:
        raise ValueError("no feature templates")

    def match(crop):
        gray = cv.cvtColor(crop, cv.COLOR_BGR2GRAY)
        hits = [cv.minMaxLoc(cv.matchTemplate(gray, ref, cv.TM_CCOEFF_NORMED))[1] for ref in features
                if ref.shape[0] <= gray.shape[0] and ref.shape[1] <= gray.shape[1]]
        if not hits:
            raise ValueError("survey region is smaller than the feature")
        return max(hits)
    return match


def changed_fraction(crop, reference, delta):
    """Fraction of the survey region that differs materially after suppressing compression noise."""
    import cv2 as cv
    import numpy as np

    a, b = (cv.GaussianBlur(image, (5, 5), 1.1) for image in (crop, reference))
    return float(np.mean(cv.absdiff(a, b).max(axis=2) > delta))


def audit(video, spec_path, folder, *, reference=None):
    """Use an aligned 24 fps source for non-target regions, never for the replacement itself."""
    import cv2 as cv

    video, spec_path, folder = map(Path, (video, spec_path, folder))
    spec = read(spec_path)
    rules = spec["checks"]
    if not rules or len({r["id"] for r in rules}) != len(rules):
        raise ValueError("provide distinct checks for the observed actions")
    folder.mkdir(parents=True, exist_ok=True)
    with ExitStack() as handles:
        def open_clip(path):
            clip = cv.VideoCapture(str(path))
            handles.callback(clip.release)
            if not clip.isOpened() or abs(clip.get(cv.CAP_PROP_FPS) - FPS) > .001:
                raise ValueError(f"check the 24 fps video: {path}")
            return clip

        cap, original = open_clip(video), None
        if any(r["kind"] == "preserved" for r in rules):
            if reference is None:
                raise ValueError("preserved checks require an aligned 24 fps source reference")
            original = open_clip(reference)
            if any(cap.get(k) != original.get(k) for k in
                   (cv.CAP_PROP_FRAME_WIDTH, cv.CAP_PROP_FRAME_HEIGHT, cv.CAP_PROP_FRAME_COUNT)):
                raise ValueError("source and candidate must have matching canvas and frame count")
        return _audit_frames(video, spec_path, folder, spec, cap, original)


def _audit_frames(video, spec_path, folder, spec, cap, original):
    import cv2 as cv

    rules = spec["checks"]
    count = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
    w, h = spec["canvas"]
    active = {}
    evaluators = []
    for i, rule in enumerate(rules):
        keys = rule["keys"]
        if (not keys or rule["kind"] not in REPAIR or rule.get("hold", 1) < 1
                or not (0 <= rule.get("min", 0) <= rule.get("max", 1) <= 1)
                or ("min" not in rule and "max" not in rule)
                or any(type(t) is not int or not 0 <= t < count or min(x, y) < 0 or min(dx, dy) <= 0
                       or x + dx > w or y + dy > h for t, x, y, dx, dy in keys)
                or any(a[0] >= b[0] for a, b in zip(keys, keys[1:]))):
            raise ValueError(f"invalid region or threshold: {rule['id']}")
        if rule["kind"] == "preserved":
            if ("max" not in rule or "min" in rule or "hsv" in rule or "templates" in rule
                    or not 0 <= rule.get("delta", 24) < 255):
                raise ValueError("preserved checks need a maximum changed fraction and optional pixel delta")
            evaluators.append(None)
        else:
            evaluators.append(metric(rule, spec_path.parent))
        for t in range(keys[0][0], keys[-1][0] + 1):
            active.setdefault(t, []).append(i)
    scores = [[] for _ in rules]
    worst, anchors = {}, {}
    for t in range(max(active) + 1):
        if not cap.grab() or (original is not None and not original.grab()):
            raise ValueError(f"decode failed at {t}")
        if t not in active:
            continue
        ok, frame = cap.retrieve()
        if not ok:
            raise ValueError(f"decode failed at {t}")
        if any(evaluators[i] is None for i in active[t]):
            ok, ref = original.retrieve()
            if not ok:
                raise ValueError(f"source decode failed at {t}")
        sy, sx = frame.shape[0] / h, frame.shape[1] / w
        for i in active[t]:
            rule = rules[i]
            x, y, dx, dy = box_at(rule["keys"], t)
            region = slice(round(y*sy), round((y+dy)*sy)), slice(round(x*sx), round((x+dx)*sx))
            crop = frame[region]
            if evaluators[i] is None:
                score = changed_fraction(crop, ref[region], rule.get("delta", 24))
            else:
                score = float(evaluators[i](crop))
            if rule["kind"] == "material" and i not in anchors:
                anchors[i] = crop.copy()
            scores[i].append((t, score))
            # Only active bounds count. A perfectly preserved area (zero change)
            # must not outrank the largest sub-threshold difference.
            risk = max(rule.get("min", -1) - score, score - rule.get("max", 2))
            if i not in worst or risk > worst[i][0]:
                if evaluators[i] is None:
                    crop = cv.hconcat([ref[region], crop])
                elif i in anchors:
                    crop = cv.hconcat([cv.resize(anchors[i], crop.shape[1::-1]), crop])
                worst[i] = (risk, t, crop.copy())
    results = []
    for i, rule in enumerate(rules):
        blocked, misses = violations(scores[i], rule.get("min", 0), rule.get("max", 1), rule.get("hold", 1))
        _, t, crop = worst[i]
        evidence = folder / f"region-{i:03d}-{t}.png"
        cv.imencode(".png", crop)[1].tofile(evidence)
        results.append({"id": rule["id"], "kind": rule["kind"], "worst_frame": t, "crop": str(evidence),
                        "scores": scores[i], "misses": misses, "blocked": blocked,
                        "next": REPAIR[rule["kind"]] if blocked else "Inspect the actual motion and worst crop."})
    report = {"sha256": sha(video), "spec_sha256": plan_hash(spec_path), "checks": results,
              "decision": "repair" if any(r["blocked"] for r in results) else "visual_review"}
    write(folder / "continuity.json", report)
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("video", type=Path)
    p.add_argument("spec", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--reference", type=Path, help="aligned source, same resolution, 24 fps and frame count")
    args = p.parse_args()
    result = audit(args.video, args.spec, args.folder, reference=args.reference)
    print(json.dumps({"decision": result["decision"], "checks": [
        {k: r[k] for k in ("id", "blocked", "crop", "next")} for r in result["checks"]]}))
    raise SystemExit(2 if result["decision"] == "repair" else 0)
