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
