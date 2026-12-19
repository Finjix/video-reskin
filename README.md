# video-reskin

换画风和换元素统一使用 [Lumos HappyWan](docs/happywan.md) 视频编辑，输出 1080P。每个请求最长 30 秒（24 fps 下 720 帧）。每 60 秒查询原任务，取消本地 1 小时等待上限。每段普通失败与质量返工共用 9 次重试。服务端明确返回超时失败时，另有 3 次重试，累计第 4 次超时即停止。每次确认失败后等待 3 分钟再提交。请求最终失败时停止该条视频，报告片段、任务 ID 和错误，不用后期替代。换元素时每条成片只改一种元素，可为同一原片制作多版。换画风内置写实材质 `realistic` 和暗黑夜景 `dark`。默认保留原片时间轴、非游戏画面、尾板和各条原声。

## 快速开始

在仓库根目录使用 64 位 Python 3.11+。将 FFmpeg、FFprobe 放入 PATH。

```powershell
python -m pip install -r requirements.txt
python -m reskin runtime --feature media
```

默认交付 **48 fps**。审核仍用 24 fps 母版，发布时在本机用 RIFE 4.26 全分辨率补帧。需要支持 CUDA 的 PyTorch。已配置的机器运行 `python -m reskin runtime --feature interpolation` 检查显卡与依赖。安装、离线缓存和已有成片的用法见[两倍补帧](docs/review.md#两倍补帧)。

本地勘察、计划和复核使用 Pillow、FFmpeg 和 FFprobe。接缝自动校色需要 NumPy，换元素的[逐帧色差检查和修复](docs/review.md#局部色差闪烁)另用 OpenCV。新参考图调用 Codex 内置 image_gen，使用本机 Codex 登录，找不到可执行文件时设置 `CODEX_EXE`。视频生成用共享 [lumos-api](https://github.com/Finjix/lumos-api) 登录，凭据保存在 `%USERPROFILE%\.lumos-api`。需要提交视频时用 `python -m reskin auth` 检查，登录失效时运行 `python -m reskin login`。

## 使用已有素材

使用支持 `submit_happywan_video` 的 lumos-api。工单无需指定模型。旧版工单在新的临时目录运行 `init`，重新引用原片和可用的参考图。自定义阶段写在 `happywan.stages` 中。旧目录和已交付的 MP4 保留，旧视频任务 ID 不参与新计划的续跑和选片。

## 从一条换元素工单开始

**换元素禁止更换主角，返工也一样。** 换顾客时只改排队的顾客，保留主角和工人。每段与原片核对，不用出错片段给其他镜头定造型。见[选材与主角检查](docs/elements.md)。

把下面的例子存为 `order.json`，将路径、帧号和尾板时间换成实际素材的值。帧号从零开始，包含起点，不包含终点。示例假设目标在原片第 270 至 329 帧出现，尾板从第 18 秒开始。

```json
{
  "style": "elements",
  "sources": ["D:/footage/source.mp4"],
  "output_root": "D:/delivery",
  "surveys": {"S01": {"end_card_start": 18}},
  "variants": [
    {"name": "青竹版", "element": "原木", "replacement": "有竹节和空心切面的粗竹筒", "ranges": [[270, 330]]}
  ]
}
```

```powershell
$job = 'D:/delivery/temp'
python -m reskin init --work-order order.json --job-dir $job
python -m reskin plan --job-dir $job
python -m reskin refs --job-dir $job
# 确认参考图和计划区间后，执行付费生成
python -m reskin render --job-dir $job
python -m reskin assemble --job-dir $job
python -m reskin status --job-dir $job
```

- 还没看过原片时，先省略 `surveys` 和 `variants`，执行 `init`、`survey`，再用 `plan --input variants.json` 登记。简单工单会自动生成分段提示。已有参考图可直接给 `references`。
- `render --submit-only` 只提交，随后用 `render` 收取同一批任务。已有生成 ID 会复用。确认失败的任务再次运行可能产生新费用，回执不明时先查任务记录。
- `assemble` 自动补齐分段检查，导出候选 MP4、逐帧筛查结果和本地 `review.html`。相同输入重跑可复用完整结果。返工优先换用合格的原生整帧片段，按需重试缺陷段。查看进度时按 `status` 的 `next` 和 `segment` 继续。
- 打开 `review_page`，对照原片原速带声看完候选，检查动作、告警和尾板。确认通过后，用 `publish --reviewed <review_id> --reason "<实看结论>"` 发布。存在已规划的尾板时加 `--card-frame <实测的24fps首帧号>`。多版加 `--only V01`。详细验收表仍可用 `publish --input <review.json>`。

## 换画风

```json
{"sources":["D:/footage/source.mp4"],"output_root":"D:/delivery","style":"dark"}
```

`survey` 自动准备 24 fps 工作副本。`plan` 标记非游戏片段和尾板，`refs` 选帧并逐张验图，`render` 生成。连续镜头需要用上段结果时，先 `check` 和 `approve`，独立镜头可直接指定 `--segment`。全部片段完成后按上面的步骤合成、验收和发布。

## 交付与返修

保留原片硬切。拼接连续镜头时[自动匹配接缝亮度和色度](docs/review.md#接缝和动作)，逐帧检查过渡，必要时用相同源帧上的重叠片段叠化。换画风只改主角材质和光照。换元素核对每次遮挡、搬运、卸货、清空和再次出现。涉及加工时用 [`product` 描述成品](docs/elements.md#加工后的成品)，核对原料、加工产物、库存、交付和订单图案是否一致。默认仅检测，保留原生生成画面。除接缝拼接外，只有用户明确要求后期，或缺陷段返工和失败重试额度已用尽仍无合格片段，才可用蒙版合成、调色、贴回 UI 等[后期修复](docs/review.md#后期修复条件)。

审核母版为 24 fps、x264 CRF 22。默认交付为恒定 48 fps、H.264 High、8 位 yuv420p、x264 CRF 15、faststart MP4。换画风短边 1080，换元素保留原片尺寸并补齐偶数边。保留全部原声音轨，每轨编码为双声道 AAC-LC、44.1 kHz、目标 192 kbps。无声原片保持无声。

- [工作流入口](.claude/skills/video-reskin/SKILL.md) · [换画风与命令](docs/workflow.md) · [换元素与多版计划](docs/elements.md) · [复核和发布](docs/review.md)
- [生成提示词](assets/prompts.json) · [实测记录](dev/VALIDATION.md)
- `python dev/run_tests.py` 运行离线测试，使用真实 FFmpeg 和模拟的 Lumos、Codex 调用。
