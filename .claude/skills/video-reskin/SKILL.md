---
name: video-reskin
description: Restyle gameplay or replace prominent elements with Lumos HappyWan. Check identity, carried shapes, empty equipment and edit boundaries before delivery.
---

# Video reskin

Use the user's requested look, targets, budget and repair constraints. Infer routine choices from the footage. Ask only when a missing decision would change the result or the authorized spend.

Run `python -m reskin <command>` from the repository root. Keep working files under the job directory, normally `temp`. Resume existing work with `status --job-dir <job>` and follow `next`. Keep generated IDs and usable takes. Local steps need Pillow and FFmpeg. Reference images use Codex image_gen. Video submissions use Lumos. Check `auth` when needed and use `login --no-open --timeout 1800` to show the QR image for a scan if login has expired.

## Plan and generate

Use only Lumos HappyWan in edit mode for every video submission. Use the numbered workflow below for standard jobs. For continuous shots requiring overlapping handles or a fitted duration, use [the dedicated HappyWan commands](../../../docs/happywan.md). Keep stable segment IDs and variant directories. Prefer one uninterrupted edit of a continuous shot. For a small overrun consider fitting the source clock and restoring it on export. Otherwise use real overlapping source handles. Allow at most ten retries after the initial submission per segment. Retry only for a diagnosed defect and stop once fixed.

For element edits, change exactly one kind of element per delivered video. Keep the same replacement across shots, stages and retries. For a fish edit, retain all original customers throughout entry, movement, queuing and service. Check moving non-targets against the synchronized source with preserved-region checks. Verify any free-form prompt and reference against the single declared replacement before submission.

For every element delivery, screen the entire encoded movie for moving colour seams, including away from joins and reported examples. For overlapping shots run HappyWan finish with `--repair` even with no alternate takes. Native element assembly tries the local correction on fresh renders. Compare `surface.json` on the old and selected encodes. If a tracked composite still flickers, constrain it to the edited foreground across camera moves, pickups, unloading and exits as described in [local colour review](../../../docs/review.md#局部色差闪烁). Check both sides of the moving edge for restored original objects, cut-off replacements or transparent doubles. Recheck the actual MP4 before publication.

For style edits, track persistent scenery on both sides of every continuous join. Check surface direction, color and fixed lights with material checks even through a gradual dissolve. If a defect was reported, run the same checks on the previous delivery and the repaired export. Inspect both at the reported time and throughout the surrounding action.

For dedicated HappyWan jobs, read `repair-plan.json` after each assembly. If checks are missing for a visible identity, loaded object or cleared state, survey those regions and recheck. Use `--repair` with same-range alternatives or complete repaired encodes when available. Inspect the selected frames, keep successful segments, and only retry the failing segment when necessary. Repeat the checks on the exact export after any repair.

For each video survey the original player from front, rear and side. Preserve silhouette, face, headwear, proportions, clothing, accessories, colors and tools across all styles. Only the material response and lighting may change. Map each repeated action through pickup, occlusion, carry, unloading and disappearance. Inspect the empty machine and the interval before its next use. Prepare moving-region checks for visible features as described in the HappyWan guide, and validate them on the source or known controls. Keep the original UI and banknotes unless targeted.

1. Use `init --work-order <json>`, then `survey` to locate gameplay, clear views, non-game footage and the first end-card frame. Skip repeated survey work when valid findings already exist.
2. For [换元素](../../../docs/elements.md), use `elements` and native frame ranges. Prefer large, recurring targets and visually distinct designs. Preserve the player, cash and UI by default. Prefer non-mechanical designs unless the brief calls for something else. Use a simple target list for straightforward replacements and stage prompts for complex action or occlusion. HappyWan creates the new subject.
3. For [换画风](../../../docs/workflow.md), use `realistic` or `dark`. Plan in source seconds, then use `refs` to choose a small set of clear frames. Accept each converted still after inspection. Before continuing a shot, check and approve its predecessor. Independent shots can proceed separately.
4. Review the reference images, then `render`. Use `--submit-only` when useful. A saved generation ID resumes on the next render. If a submission has no acknowledgement, reconcile it before spending again. Use `check` for early feedback. Pick an existing better take with `select-best` at any time. Use `redo` only for an actual defect that justifies another generation.

## Finish

- Keep straight edges intact when correcting captions. Align the glyphs to the footage without warping the surrounding scene. Compare the floor, railings and equipment against the raw take through camera movement. Inspect every continuous join on the actual encode. Compare changes to the source, including lighting, geometry and the actor. Use aligned overlapping frames for a short dissolve where needed. Keep intended hard cuts. Never hide a different costume, residual object or lost shape with a fade. Reject an occupied processor when the source is clear. Never extend the wrong state backwards. Check full-resolution crops and motion through both edges of each repair. Resolve each reported repair before delivery. Choose an existing take, local correction or focused regeneration within the user's constraints.
- Run `assemble` once the required renders exist. It builds missing checks. For a local repair, stage the actual final encode with `assemble --only <id> --candidate <file>`.
- Follow [final review](../../../docs/review.md#final-mp4). Use the comparison page, play the actual candidate at normal speed with audio, and check each flagged event, key action, protected object and end-card cut. Resolve defects before publishing. Record actual observations in the user's language with `publish --reviewed <review_id> --reason <summary>` and the observed `--card-frame` for a planned card, or use the detailed review JSON. Never claim unperformed playback.
- Deliver constant 24 fps H.264 High yuv420p CRF 22 with each original track as 44.1 kHz stereo AAC-LC at a 192 kbps target. Keep silent sources silent. Report files, material repairs with their ranges, extra generations and any remaining limitations.
