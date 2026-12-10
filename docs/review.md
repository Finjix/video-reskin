# Review

## Video segments

Style and element reviews share these steps. Open each sheet returned by `check` and scan the complete segment in time order. Each sheet shows the source and the result at the same moment, sampled six times per second; element sheets add a difference panel that marks changed areas in red. Use `check --at <seconds>` for an independent full-size image from each video. When stills leave motion unclear, play the reported source range and the result at normal speed, or the element `motion_clips`.

### Screening

`check` also decodes every frame of both videos and compares them in blocks of about 64 source pixels. It returns `flags`, a `strips` image per flag, and a `timeline` of the segment. A strip shows six consecutive frames of the source, the result and their difference, with full-resolution crops of the flagged area around the peak frame, so one-frame flashes and small details are visible. Element checks also strip every join where the picture switches between the original and a generation or between two generations.

- `flicker`: the result changes between consecutive frames far more than the source at the same place.
- `seam-jump`: the same at a join between sources.
- Element checks only: `dropout` (the replacement vanishes for a moment), `spread` (the change suddenly covers far more of the picture), `wide-change` (most of the picture differs from the source), `unchanged` (no visible replacement) and `outside-change` (a frame without an active target differs from the source).

Flags direct attention; they do not replace the sheets. Open every strip. Confirm a flag as a defect, or explain why it is acceptable, for example when the source shows the same flash, explosion or cut at that moment. Review unflagged segments just as fully.

Judge style against the task's target and quality by what a viewer sees during normal playback. Flag visible style gaps, unexpected changes in content or movement, and noticeable artifacts. Tolerate subtle texture differences, brief minor clipping and small shape inconsistencies. Treat defects present in the source as part of the baseline.

For UI, HUD and text, tolerate mild blur, ghosting and deformation during changes if placement stays stable and the elements look normal when static. Flag obvious drift, severe distortion, persistent defects or major missing or added elements.

Run `approve --segment S01:K01` once the current result passes inspection. A segment with flags needs `approve --segment S01:K01 --reason "<English: why each flag is acceptable>"`; the reason is stored with the approval. For a noticeable defect, run `redo --segment S01:K01 --reason "<English description and time range>"`, then render and inspect again. Each segment allows two quality retries. If all three versions fall short, inspect earlier versions with `check --segment S01:K01 --generation-id <id>`. Use `select-best --segment S01:K01 --generation-id <id> --reason "<comparison and remaining defects>"` to record the choice and proceed.

## Reference images

Open the source and converted image files reported by `refs` at full size. Record inventory items visibly rendered in the target style. Each logo and piece of text, including numbers, warnings and HUD labels, must keep its original content, lettering, font, color, shape, size and position. Preserve any existing blur, occlusion or overlap. Accept a conforming result with `refs --accept`. Replace a defective image with `refs --redo` before rendering.

## Final MP4

Run these commands from the repository root with the job directory and a single variant ID (use a source ID such as `S01` for a style conversion).

```powershell
python -m reskin assemble --job-dir <job> --only V01
# For an externally edited candidate, stage the actual finished encode instead.
python -m reskin assemble --job-dir <job> --only V01 --candidate <repaired.mp4>
python -m reskin publish --job-dir <job> --only V01 --input <completed-review.json>
```

1. Open the returned `candidate` and play it end to end at normal speed with sound. Compare key actions with the original. Use `source_at_24fps` for frame-number comparisons and the original for sound. Check camera speed, motion cadence, contact and sound timing. Record what you actually watched in a copy of `template`. Set `watched_full_speed` only after playback.
2. For each entry in `actions`, record the time or frame interval and the visible sequence. Follow each target through movement, occlusion, handoff, exit and reappearance. In `protected_content`, describe what happens to the surrounding characters, cash, equipment, counters and UI at those moments. For example, follow the fish into the net and onto the processing line, then look at the pot before and after ignition while the fish is elsewhere.
3. Locate the first end-card frame independently on the source and the candidate. Enter both zero-based frame numbers on the 24 fps clock. Use the frame count for a film without an end card. Inspect the last few gameplay frames for a premature switch back to the original, then the first end-card frames, and describe both sides in `boundary_observation`. The returned boundary sheet shows the surveyed cut when available. Inspect any `early-return` alert for an edit that disappears just before the title and any `end-card-change` alert for a persistent difference inside the title. Resolve a disagreement with the source survey or edit before delivery.
4. Inspect the final comparison pages, all final strips and the segment strips. Record every ID once in `flag_groups`. Group several IDs only when the same observed cause explains them, for example `{"ids":["K01-F01","FINAL-F02"],"disposition":"source_match","reason":"The same pickup flash is visible on the original and the candidate at 4.2 s."}`. Use `source_match`, `intended_change`, `fixed_in_candidate` or `accepted_limitation` to record the outcome. For a repair, check that the original alert is resolved on the staged candidate and look for new defects around the repair. If a defect remains, fix the candidate and stage it again, or document a previously accepted tradeoff with its time and visible effect. Keep unresolved defects pending.
5. Submit the completed review using `publish`. Publication verifies the candidate SHA-256, current plan and generations, action observations, card frames and full flag coverage. The delivery receipt records the review and checksum. A changed candidate needs its own review. For older jobs with missing flag or join strips, rerun the relevant segment or variant `check` to rebuild evidence.

When updating a legacy delivery that predates publication receipts, verify its filename and SHA-256 against the previous handoff. Add that recorded hash as `previous_delivery_sha256` in the completed review. The publisher checks it against the existing file before replacing it.
