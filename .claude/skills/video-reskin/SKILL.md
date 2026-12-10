---
name: video-reskin
description: Use Seedance video editing to restyle gameplay in realistic or dark styles, or replace one or more prominent elements together. Design distinct replacement assets across output variants and preserve the original timing, end card and audio.
---

# Video reskin

Export every final MP4, including locally repaired deliveries, as constant 24 fps H.264 High (8-bit yuv420p, x264 CRF 22). Encode each included audio track as stereo AAC-LC at 44.1 kHz with a 192 kbps target. Keep silent sources silent.

Run every command from the repository root as `python -m reskin <command> ...` with the system Python; there is no virtual environment. Packages come from `requirements.txt` installed system-wide (`python -m pip install -r requirements.txt` if one is missing), and FFmpeg/FFprobe from the system PATH; `runtime --feature media` checks both. Run `auth` to check the Lumos login; it lives in the shared `lumos-api` package (`%USERPROFILE%\.lumos-api\`), so a login made by any Lumos workflow counts here too and concurrent runs do not push each other out. If needed, run `login --no-open --timeout 1800` and show each new QR image for a Feishu scan; login uses the local Microsoft Edge or Google Chrome. Reference images (style conversions and element stills) come from Codex's built-in image_gen, not Lumos: each runs a headless `codex exec` (about a minute each) on the Codex app's ChatGPT login; set `CODEX_EXE` if Codex is not found.

For 换元素 or any object substitution, follow the [element workflow](../../../docs/elements.md). Never replace the player character, and never use a mechanical replacement (machines, robots, gears, engines, electronics). Seedance must generate the replacement itself.

In every mode, including repairs, use whole frames on the source clock and preserve the original audio and end card. For defects, select a suitable full-frame take or regenerate the affected shot. Use straight cuts by default. The only visual effect the agent may choose on its own is a dissolve at a shot transition. Use masks, tracked patches, recoloring, interpolation, within-shot dissolves or other visual post-processing only when the user explicitly requests that treatment. A general request to fix a defect follows the full-frame workflow.

## Realistic and dark styles

1. Run `init --work-order <json>` with the source paths, optional `output_root` and the requested style. Use `realistic` for 写实 or realistic materials and `dark` for 暗黑 or a dark fantasy night in the game's stylized 3D look. Ask when the requested style is unclear.
2. Run `analyze` and `survey`. Read the source sheets, mark non-game intervals and the end card, and note clear appearances of scenes, characters, props and ground. Submit the findings with `plan --input` using the [command guide](../../../docs/workflow.md).
3. Run `refs` for the next unapproved segment. Choose the starting image and the fewest full frames covering the segment, prioritizing newly appearing content. Follow the [reference steps](../../../docs/workflow.md#references) and [image standards](../../../docs/review.md#reference-images).
4. Run `render`, then `check`. Open every sheet of synchronized source and result frames and every screening strip. Apply the [segment standards](../../../docs/review.md#video-segments) and record the decision with `approve` (with `--reason` for flagged segments), `redo` or `select-best`.
5. Repeat for each segment, then run `assemble` to prepare the encoded candidate and its final-review evidence.

## Final delivery in every mode

Use the [final MP4 review](../../../docs/review.md#final-mp4) for every version and repair. A local editing script writes its result into the job's work folder. Stage that exact result with `assemble --only <id> --candidate <file>`. Play the staged candidate end to end at normal speed with audio, compare actions and surrounding objects against the original, inspect the end-card boundary on both sides and resolve every flag ID. If playback or a required inspection is unavailable, leave the candidate pending. Only `publish --only <id> --input <completed-review.json>` writes the delivery filename. Report remaining accepted issues from the review receipt.

Use `status` to resume. Commands reuse submitted generation IDs. If the service reports a failed generation, rerun the command to resubmit it.

Place work files in the job's `temp` folder. Report the delivery location, review and retry outcomes, any local post-production fixes with their frame ranges and methods, and any remaining defects in the user's language.
