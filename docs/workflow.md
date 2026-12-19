# 换画风与通用命令

命令均从仓库根目录运行，前缀为 `python -m reskin`。下文省略此前缀及工单创建后的 `--job-dir <目录>`。[换元素](elements.md) 的目标区间使用原片帧号，换画风的工单勘察使用秒。

## 工单与续跑

```json
{"sources":["D:/footage/source.mp4"],"output_root":"D:/delivery","style":"dark"}
```

- `init --work-order order.json` 接受文件、文件列表或目录，目录只读取第一层视频。也可用 `--work-order -` 从标准输入读 JSON。换画风选 `realistic` 或 `dark`。命令会打印工作目录。
- 默认在 `output_root` 下建立带时间戳的目录，未指定根目录时使用桌面。换画风的成片名为 `<原名>_S01_<风格>.mp4`。换元素明确提供 `output_root` 时，成片直接写入该目录。显式指定 `init --job-dir` 时，成片写入给定的 `output_root`，省略它时写入工作目录的父目录。
- `status` 可从建单后开始使用。顶层 `next` 表示建议的下一步，指定了 `segment` 时按该段继续。候选已就绪时会显示 `review_page` 与 `review_id`，已发布时显示 `delivery`。
- `--only S01 S02` 选择原片，`--segment S01:K02` 指定片段。每个原片默认处理首个未批准的片段。独立镜头可以明确指定片段单独工作。连续镜头先检查和批准前段，避免有问题的尾帧影响后段。

## 勘察与切段

`survey` 自动准备 24 fps 无声工作副本并生成采样图。只要元数据时用 `analyze`，检查某一帧用 `survey --only S01 --at 3.25`。工作副本使用 H.264 CRF 16，保持偶数尺寸，短边最多 1080。

把勘察结果存为 `survey.json`，执行 `plan --only S01 --input survey.json`。只有一条原片时可省略 `--only`。下例在 34.5 秒进入尾板。

```json
{
  "non_game": [{"start": 0, "end": 1.5}],
  "end_card_start": 34.5,
  "cuts": [{"time": 27.5, "kind": "camera"}],
  "inventory": [{"id": "cart", "name": "小车", "kind": "prop", "start": 4, "end": 22, "first_clear": 4.5}]
}
```

没有对应内容的字段可省略。未填 `end_card_start` 表示没有尾板，整条都是游戏画面时可传 `{}`。物件清单用稳定的 ID、出现区间和清晰入镜时间。修订备注而不改变切点时可在原工单重跑 `plan`，已生成的画面保留。

规划器在 24 fps 时间轴上按最少段数切分，使用 HappyWan 编辑模式，每段最长 30 秒。优先采用靠近上限的动作、运镜或硬切点，分别标作 `motion`、`camera`、`hard_cut`。短于 2 秒的独立段用末帧补足，收件后裁回原长度。非游戏段旁不足半秒的零碎游戏画面留作原片。

## References

1. `refs --segment S01:K02` 返回该段范围、物件清单、已验收参考图，以及可用的上段尾帧和本段原片首帧。两个画面属于同一镜头、机位连续时可以选 `use_tail`。否则自动转换本段首帧。
2. 用 `refs --segment S01:K02 --input refs.json` 提交选帧。下例额外选择原片第 29.5 秒及一张已有图。初段只转换首帧时输入 `{}` 即可。

```json
{"use_tail":true,"frames":[29.5],"references":["S01-K01-f108"]}
```

3. 当返回 `inspect_reference` 时，打开 `images` 下的原图和转换图，按[参考图标准](review.md#reference-images)检查。通过后用 `refs --segment S01:K02 --accept <generation_id> --covers cart` 记录可见物件。没有清单时省略 `--covers`。该命令会继续准备下一张图。
4. 需要补充覆盖时更新 `--input`，重新生成该段参考图用 `refs --redo --segment S01:K02`。已被其他片段使用的图先解除引用。每段最多 50 张。

写实版每次转图都将原片帧放在图 1，将 [写实样图](../assets/styles/realistic.png) 固定在图 2，已通过的同镜头参考排在其后。图 2 只决定质感。保持冬日自然光，压低中间调，强化细节和边缘对比，保留偏冷的深色阴影、粗糙表面及轻微颗粒感。检查雪地亮部与暗部层次，避免过亮光滑、整片压黑或颗粒随帧闪动。场景、角色、道具、文字、角标及其出现时机全部以原片为准。暗黑版首张转图用 `assets/styles/dark.jpg`，后续沿用已验收画面。

更新样图时保留已生成的参考图及其原始记录，后续新转图使用当前样图。转图记录中的 `style_picture` 和 `style_sha256` 可用于核对样图版本。需要重新制作视频时，用原片和独立工单，沿用勘察结果。若复用已验收的旧参考图，将当前样图作为视频的风格参照，旧图只用于对应场景的角色与物件，提示词中明确各图用途。

## 生成和交付

- 风格换皮、元素换皮和独立 HappyWan 命令收件时，使用 `lumos.wait(..., timeout=None)` 每 60 秒查询原任务，运行超过 1 小时仍继续查询。旧环境需更新 `lumos-api` 以支持该参数。
- `render --segment S01:K02` 提交并等待，附加 `--submit-only` 时只保存 ID。中断后用相同的 `render` 收取结果。已有回包的片段可本地恢复中间片。明确的服务失败单独记录，重跑会占用提交次数。
- 如提交后断线且没有取得回执，先在 Lumos 核对任务，再用 `render --segment S01:K02 --generation-id <id>` 恢复。程序会核对模型、模式和提示词，不会重复提交。
- 每段首次提交后最多重试 9 次。服务端确认的超时失败单独计数，每段累计最多重试 3 次，第 4 次超时停止。服务端确认失败后，收件流程等 3 分钟再重试该段。保留运行中的任务 ID，查询超时不会触发新提交。重试用尽后请求仍失败时，状态显示 `stop`，[停止该视频并报告](review.md#请求失败)。连续段用 `check`、`approve` 确认后再继续。发现问题时选已有回包或重做，见[片段复核](review.md#video-segments)。前段换片后，重新确认连续段参考图和生成结果。
- 所有片段完成后执行 `assemble`。按 24 fps 时钟生成审核母版，原片插段与尾板直接取自原片。分段检查缺失时自动补齐。随后执行[成片验收](review.md#final-mp4)，发布时[两倍补帧到 48 fps](review.md#两倍补帧)。

## 工作文件

| 位置 | 内容 |
| --- | --- |
| `job.json`、`catalog/`、`plans/`、`survey/` | 工单、媒体参数、切点和勘察 |
| `references/`、`reference-history/`、`image-tasks/` | 参考图、历史和生成记录 |
| `state/`、`service-failures/` | 任务 ID、重试历史、已批准版本和服务错误 |
| `segments/`、`raw/`、`ai/`、`work/` | 上传片段、原始回包、时长校正结果和工作副本 |
| `review/`、`checks/`、`final-review/` | 分段证据、最终候选、复核页、发布收据 |
