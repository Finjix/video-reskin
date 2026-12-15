# 换元素

**每条成片只换一种元素，所有片段遵循同一套加工和交付逻辑。** 入网、搬运、加工、成品和对应订单图案是同一目标的不同表现。顾客、主角、现金、界面布局、无关商品和场景沿用原片。另一个目标单独做一版。优先选在手机上看得清、反复出现、贯穿关键动作的物件。多版可分别选用不同造型，文件名必须唯一。

### 加工后的成品

勘察时从原料跟到最后一次交付。画出原料消失后成品独立出现的时间段，把成品堆、手持、抛送、柜台和对应的订单或结算图案都纳入 `ranges`。只覆盖进料时间会把后面的原片肉排接回来。保留原片加工顺序、产量、交易时机和清空状态。盘子、货币、文字和无关商品保持原样。不同区域的商品即使都是肉类也要区分。

有加工环节时，用 `product` 说明熟食或加工品的形状、颜色和辨认特征。生成参考图和每段视频都会带上这项设计。检查自定义提示和参考图，删除“保留原棕色成品”“所有订单图案保持不变”等冲突约束。下例为一段示意工单，帧号按实际原片调整。

```json
{
  "name": "烤菠萝",
  "element": "烤肉生产线的肉排",
  "replacement": "带绿色叶冠的金黄菠萝",
  "product": "带圆孔和浅烤纹的金黄菠萝圈",
  "ranges": [[0, 480]],
  "motion_review": {"整果进炉时出餐台仍空": [48, 96], "出炉堆叠": [96, 144], "端盘上桌与订单": [144, 230], "售完清台与收款": [230, 260]}
}
```

西瓜可用带绿皮、红瓤和黑籽的烤瓜片，玉米可用保留颗粒的金黄烤玉米棒。逐次检查每条传送带、出炉、库存、搬运和上桌，尤其留意被蒸汽、钞票或角色遮住后再露出的商品。参考[区域检查](happywan.md#区域检查)，给成品和订单分别选取可识别的特征。即使原料完全正确，出炉后变回原商品也要返工。

同时核对成品不该出现的时段。提示词和参考帧注明出炉前、取货后和售出后的台面状态。订单气泡可以先出现，空台不能提前摆货。原片有余货时按原数量保留。在同一台面可辨认的空置时段，用 `cleared` 和 `max` 限制成品特征占比，出货后改用 `product` 和 `min`。各时段分别建检查框，避开气泡、火焰和移动中的货物。用确实提前上货的片段或同位置有货的帧验证空台检查能发现问题。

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
- 在每段内裁去目标出现前后的长空档，尽量各保留半秒动作上下文。短动作在可用区间内扩至 2 秒，不够时以末帧补足。最长 30 秒。合成时只在 `ranges` 内采用生成画面，目标离场后按原片帧号接回原片。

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
3. `status` 显示各段状态、生成 ID 和下一步。已取得 ID 的请求可续收，服务端确认失败后，收件流程等待 3 分钟再重试该段，重试可能产生新费用。无回执时先查服务记录。换元素同版同一原片帧首次提交后最多重试 3 次，共 4 次，含失败及回执不明的提交，改提示词或挪动切点仍会计数。请求失败无法出片时 `status` 返回 `next: stop`，按[请求失败](review.md#请求失败)处理。
4. `check` 可提前核对每秒 6 帧的原片、结果、差异图及动态对照。逐帧筛查覆盖闪烁、目标消失、范围异常和接缝。重点跟踪物件从地面、背运到装车的外观变化，尤其是原色回闪、轮廓漂移和周边物件串色。
5. `assemble` 自动补齐分段检查，并检查整条片的[局部色差闪烁](review.md#局部色差闪烁)。默认只检查，优先换用合格原生片段或返工重试。从 `review_page` 完成[成片验收](review.md#final-mp4)，`publish` 后成片才会写入交付目录。合成直接从回包采样至 24 fps 审核母版，发布时[两倍补帧到 48 fps](review.md#两倍补帧)。

## HappyWan 与后期的分工

用 HappyWan 生成替代物，默认按原片时间轴直切完整画面。优先比较已有回包，`select-best` 可以在用满重试次数前选回较好版本。结构性错误或整段动作偏差用 `redo` 重做必要的片段。具体命令见[片段复核](review.md#video-segments)。

除接缝拼接外，蒙版合成、局部调色、跟踪补丁及其他后期操作只在满足[后期修复条件](review.md#后期修复条件)时启用。检查水中细尾、背鳍、影子和倒影，逐帧核对入网、遮挡、卸货时有无闪回原物。
