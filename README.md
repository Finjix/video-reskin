# video-reskin

Windows 游戏视频换皮工作流，支持换写实画风（`realistic`）、换暗黑画风（`dark`）和换元素（`elements`）。三个模式都由 Seedance 编辑原片，共用同一个切片规划器，保留原声和尾板。

成片使用 Seedance 整帧画面，返修时选用合格的整帧回包或重新生成。镜头衔接默认直切，agent 可在衔接处自行使用叠化。遮罩、跟踪回贴、改色、插帧等其他画面后期效果仅在用户明确要求相应处理时使用。

## 换画风

1. 生成 24 fps 工作副本，用 `survey` 查看原片采样，标记非游戏画面、尾板和场景、人物、道具等内容。用 `plan` 规划片段，每段最长 30 秒。
2. 用 `refs` 选帧并检查转换后的参考图。同一镜头的后续段可用上段生成尾帧起手。
3. Seedance 生成后，用 `check` 生成原片与生成片每秒 6 帧的对照页，并逐帧自动筛查闪烁和跳变，给每处标记出连帧图。按正常播放观感审核，再批准或重做；有标记的段批准时要写明理由。每段最多重做两次，三版都不合格时选出最好的一版并记录遗留问题。
4. 各段放行后用 `assemble` 生成待审 MP4。按原片时间轴直切完整画面和尾板。

## 换元素

每条成片替换一个或多个醒目元素，各版本使用互不重复的替代造型，钞票保持原样。`plan --input` 登记各版的目标、可见区间、分段提示和参考图；`refs` 用 Codex 内置 image_gen 生成替代物参考图；`render` 把原视频片段交给 Seedance 编辑；`check` 按段生成每秒 6 帧的原片/成片/差异对照页、自动筛查标记、每处标记和拼接点的连帧图，以及原帧率对照视频；审核与换画风一致，逐段 `approve`、`redo` 或 `select-best`，全部放行后 `assemble` 拼回原时间轴与原声。多个版本的生成任务会同时提交。详见[换元素工单与命令](docs/elements.md)。

## 成片验收与发布

换画风、换元素、后续返修统一从 `publish` 发布。`assemble` 将候选 MP4、全片对照页、告警连帧图和验收表写入工单临时目录。用原速从头到尾播放这份候选，带原声对照关键动作、同屏物件和尾板切点。把观察结果填入验收表副本，每个告警编号都要有处置理由。另存的返修片用 `assemble --candidate` 导入。命令示例和填写方法见[成片验收](docs/review.md#final-mp4)。

## 准备

运行环境和依赖都用系统级的，不建虚拟环境：

```
python -m pip install -r requirements.txt
```
需要 64 位 Python 3.11 或更新版本，FFmpeg / FFprobe 装在系统里并加入 PATH（`python -m reskin runtime --feature media` 可检查）。扫码登录需要本机装有 Microsoft Edge 或 Google Chrome。

## 使用

所有命令都从仓库根目录运行：

```
python -m reskin login          # 弹出飞书二维码，扫码登录 Lumos
python -m reskin auth           # 查看登录状态
python -m reskin init --work-order order.json
python -m reskin status --job-dir <job_dir>
```

```json
{"sources":["D:/footage/source.mp4"],"output_root":"D:/delivery","style":"dark"}
```

`init --work-order order.json` 读取上面这样的工单，后续命令使用打印出的 `--job-dir`。`status` 可查看进度。中间文件（`temp/`）和成片都放在交付目录里（`output_root` 下按时间新建，不填时在桌面），不放进仓库。Lumos 登录和接口调用来自共用的 [lumos-api](https://github.com/Finjix/lumos-api)：登录状态（加密的 refresh token、共用的 access token、登录用的浏览器配置）存在 `%USERPROFILE%\.lumos-api\`（环境变量 `LUMOS_API_HOME` 可覆盖），与 video-boomer 等工作流共用一份，同时运行不会互相挤掉；旧的 `%APPDATA%\video-reskin\` 登录会在首次使用时自动导入。Lumos 只用于 Seedance 视频；参考图（换画风的转换帧、换元素的替代物静帧）由 Codex 内置的 image_gen 生成（`reskin/codex_image.py`，每张起一个无头 `codex exec`，约 1 分钟一张，走 Codex 应用的 ChatGPT 登录，不需要 API key；找不到 Codex 时用环境变量 `CODEX_EXE` 指向 `codex.exe`）。

- 完整步骤和规则见 [.claude/skills/video-reskin/SKILL.md](.claude/skills/video-reskin/SKILL.md)。
- [命令和数据格式](docs/workflow.md) · [换元素工单与命令](docs/elements.md) · [审核标准](docs/review.md) · [风格与生成提示词](assets/prompts.json)

## 离线验证

运行 `python dev/run_tests.py`。测试模拟 Lumos 和 Codex 调用，用本地 FFmpeg 验证采样、重试、恢复及拼接流程。规则背后的实测记录见 [dev/VALIDATION.md](dev/VALIDATION.md)。
