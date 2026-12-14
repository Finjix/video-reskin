# 换元素

**每条成片只换一种元素，所有片段沿用同一个替换造型。** 例如只把河里的鱼换成龙虾。入网、搬运和卸货是同一目标的不同状态。顾客、主角、现金、订单图标和场景都沿用原片。另一个目标单独做一版。优先选在手机上看得清、反复出现、贯穿关键动作的物件。多版可分别选用不同造型，文件名必须唯一。

## 从勘察到计划

```json
{"sources":["D:/footage/source.mp4"],"style":"elements","output_root":"D:/delivery"}
```

```powershell
$job = 'D:/delivery/temp'
python -m reskin init --work-order order.json --job-dir $job
python -m reskin survey --only S01 --job-dir $job
python -m reskin survey --only S01 --at 3.25 --job-dir $job
python -m reskin plan --input variants.json --job-dir $job
```

`survey` 标出原生帧号和时间，`--at` 按秒取原尺寸画面。记录目标出现、遮挡和再出现的区间。所有目标、阶段和动作区间都用**原片帧号**，从零开始，含起点不含终点。`surveys` 的非游戏片段、尾板和切点用**秒**。同一原片的各版本共享勘察。已经看过原片时可以把以下字段直接写进工单。

### 简单工单

```json
{
  "surveys": {"S01": {"end_card_start": 22, "non_game": [{"start": 0, "end": 1}]}},
  "variants": [
    {
      "name": "青竹版",
      "element": "原木和加工后的木段",
      "replacement": "有凸起竹节和厚实空心切面的粗竹筒",
      "ranges": [[60, 180], [300, 490]]
    },
    {
      "name": "藤筐版",
      "element": "运货车斗",
      "replacement": "带粗藤筐沿和提手的藤编大筐",
      "ranges": [[425, 525]],
      "references": ["D:/ref/basket.png"]
    }
  ]
}
```

- 一条原片可省略 `source`，多条用 `"source":"S01"` 指定。程序按目标进出画自动分阶段，生成对应动作提示。省略 `references` 时，用每个阶段的首帧生成参考图。
- `plan` 只做本地规划。查看 `planned_segments`、各段范围、`image_tasks` 和 `notes`。目标应在原片范围内，避开标注的非游戏画面和尾板。需要重复设计的系列可用同一 `replacement_key`。
- 在每段内裁去目标出现前后的长空档，尽量各保留半秒动作上下文。短动作在可用区间内扩至 2 秒，不够时以末帧补足。最长 45 秒。合成时只在 `ranges` 内采用生成画面，目标离场后按原片帧号接回原片。

### 同一目标多次出现和遮挡

推荐使用 `element` 和 `replacement`。兼容旧格式的 `targets` 仅可包含一个目标，可以继承版本的 `ranges`。多目标工单在生成前会被拒绝，即使它们在不同时间出现。动作和材质写在阶段说明里，禁止通过提示词或参考图夹带第二种替换。每次勘察都要跟踪非目标角色从入画、移动、排队、静止到离场的过程。为其准备原片对照区域，见[连续性检查](happywan.md#区域检查)。

```json
{
  "variants": [{
    "source": "S01",
    "name": "青竹_竖版",
    "targets": [
      {
        "element": "原木",
        "replacement": "带竹节与空心管壁的粗竹筒",
        "ranges": [[300, 490]],
        "target_selection": {"reason": "贯穿搬运和装车", "frames": {"背运遮挡": 418}}
      }
    ],
    "happywan": {
      "stages": [
        {"range": [300, 425], "reference_frame": 355, "reference_prompt": "Show hollow bamboo and raised nodes.",
         "prompt": "Replace logs with thick hollow bamboo through pickup and carrying."},
        {"range": [425, 490], "references": ["D:/ref/loading.png"],
         "prompt": "Load the same bamboo into the original cargo bed. Preserve the bed and its occlusions."}
      ]
    },
    "review_frames": [461],
    "motion_review": {"拾取到退场": [295, 530]}
  }]
}
```

- 阶段按时间排序，互不重叠，合起来覆盖目标区间的并集。已有成图用 `references`，每次请求最多 50 张不同图片。需要新图时可指定 `reference_frame` 和 `reference_prompt`，未写说明时使用该阶段的 `prompt`。
- `target_selection`、`review_frames`、`motion_review` 都是可选项。只改这些复核信息，无需重新付费生成。检查页会优先展示命名的关键帧，动态对照片覆盖指定动作及其余生成区间。
- 近景观察材料截面和数量，远景看堆叠方式，交接时看手、栏杆和货物的遮挡次序。冰冻版可保留原模型，用手机上能辨认的厚冰层表现材质。只出现空货台或空车斗时，参考图应保留空置状态。

## 生成与恢复

以下命令省略 `python -m reskin` 和 `--job-dir $job`。用 `--only V01 V02` 选择版本，不写时处理全部。

1. `refs` 用 Codex image_gen 生成缺少的图片，最多四个并发。原帧、说明和模型相同的任务会复用，外部参考图可直接使用。检查参考图后再提交视频。
2. `render` 将原片片段、参考图和提示词交给 HappyWan。批量时先提交各版再收件。相同原片区间共用上传副本。可用 `render --submit-only` 提交后返回，随后运行 `render` 继续。
3. `status` 显示各段状态、生成 ID 和下一步。已取得 ID 的请求可续收，明确失败的任务重跑可能产生新费用。无回执时先查服务记录。换元素同版同一原片帧首次提交后最多重试 10 次，共 11 次，含失败及回执不明的提交，改提示词或挪动切点仍会计数。
4. `check` 可提前核对每秒 6 帧的原片、结果、差异图及动态对照。逐帧筛查覆盖闪烁、目标消失、范围异常和接缝。重点跟踪物件从地面、背运到装车的外观变化，尤其是原色回闪、轮廓漂移和周边物件串色。
5. `assemble` 自动补齐分段检查，并检查整条片的[局部色差闪烁](review.md#局部色差闪烁)。新组装的片子若有闪烁，程序尝试本地校正并复检，必要时再处理剩余位置。`surface_repair` 记录前后结果。传入 `--candidate` 时原样验收。从 `review_page` 完成[成片验收](review.md#final-mp4)，`publish` 后成片才会写入交付目录。合成直接从回包采样至 24 fps，避免先转原片帧率再转成片帧率。

## HappyWan 与后期的分工

用 HappyWan 生成替代物，默认按原片时间轴直切完整画面。优先比较已有回包，`select-best` 可以在用满重试次数前选回较好版本。结构性错误或整段动作偏差用 `redo` 重做必要的片段。具体命令见[片段复核](review.md#video-segments)。

颜色、边缘、短暂穿帮或接缝等局部缺陷，可根据实际观感选用调色、遮罩、跟踪或衔接处理。用户指定整帧、禁用某种后期或限制生成次数时，以该要求为准。修复后连续查看修改区间和前后动作，核对遮挡、色彩和音画同步，记录范围、方法和遗留问题。修好的成片先写入工作目录，再用 `assemble --only V01 --candidate <文件>` 验收。
