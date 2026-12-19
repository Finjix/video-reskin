# Lumos HappyWan 视频编辑

全项目的视频生成统一使用 HappyWan 编辑模式。常规工单用 `python -m reskin render`，本页命令适合连续镜头变速、重叠分段和按段返修。同一任务沿用原入口和目录，避免重复提交。用 `python -m reskin auth` 检查登录。自动选叠化点和接缝校色需要 NumPy，区域检测另需 OpenCV，可用 `python -m pip install numpy opencv-python-headless` 安装缺失依赖。已有可用的 cv2 时无需再装第二个版本。

## 分段与生成

1. 对照原片标记动作、硬切、非玩法镜头、尾板首帧。时间统一用 24 fps、从零开始的左闭右开帧号。按真实镜头规划。每个连续镜头可用 `reskin.happywan.plan_ranges(帧数)` 均分出含两秒重叠的区间，再加上镜头起始帧。新请求每段 2 到 30 秒，重叠区也算在 720 帧上限内。优先把重叠放在运镜慢、遮挡少、同一物件状态稳定的位置。不要让两个返回片段只在首尾相接。
2. 为每个版本单独建目录。提示词写清主角的原衣帽、配色和道具，风格只改变受光和材质。换元素明确被兜住、堆叠、遮挡、卸下、加工和清空时的状态。先描述源片中何时该有货、何时必须为空。涉及[加工后的成品](elements.md#加工后的成品)时，各段使用同一 `--product`，同步出炉、堆叠、交付与订单中的商品图案。保留其他商品、钞票、数字和布局。
3. 每条换元素成片只改一种对象。在所有片段和重试中指定相同的 `--element` 与 `--replacement`，省略 `--style`。目标记录保存在版本目录的 `target.json`。把不同目标拆成独立版本。生成前对照原片检查提示词和参考图，避免在动作说明里引入第二个替换。示例中的路径和帧号按实际镜头修改。
4. 禁止更换主角。出现跨段冲突时，用同帧原片确定哪段出错，仅返修错误段。换顾客时保留主角和工作人员，检查[队列范围及参考图](elements.md)。若遮挡后造型或朝向漂移，优先从合格片段提取相同动作的清晰画面。在提示词中说明图 1、图 2 各自要约束的内容，按顺序重复添加 `--reference <图片路径>`。收件时沿用相同参数。重试前核对平台状态，服务端明确失败才自动重试，仍在运行的任务继续按原 ID 收件。

```powershell
python -m reskin.happywan --job-dir D:/temp/dark --source D:/in.mp4 --segment K01 --frames 0 690 --style --prompt-file D:/temp/dark/K01.txt --submit-only
python -m reskin.happywan --job-dir D:/temp/dark --source D:/in.mp4 --segment K02 --frames 600 1290 --style --prompt-file D:/temp/dark/K02.txt --submit-only
python -m reskin.happywan --job-dir D:/temp/lobster --source D:/in.mp4 --segment K01 --frames 0 690 --element 鱼 --replacement 龙虾 --prompt-file D:/temp/lobster/K01.txt --submit-only
python -m reskin.happywan --job-dir D:/temp/grill --source D:/in.mp4 --segment K01 --frames 0 529 --element 肉排 --replacement 菠萝 --product 金黄色带孔烤菠萝圈 --prompt-file D:/temp/grill/K01.txt --submit-only
```

### 连续长镜头

优先保留完整运镜。在同一场地连续拍摄、仅略超 30 秒且能看清加速后的动作时，可以把玩法段匀速采样为一条输入。比如把 32 秒的玩法段从 768 帧采样到 717 帧，保留尾板和原声另行合成。这个方案和分段方案选其一。

```powershell
python -m reskin.happywan --job-dir D:/temp/day --source D:/in.mp4 --segment K01 --frames 0 768 --fit-frames 717 --style --prompt-file D:/temp/day/K01.txt
```

在拼接计划里填写 `"parts":[{"range":[0,768],"fit_frames":717,"raw":"D:/temp/day/take.mp4"}]`。组装器核验模型实际返回时长，按整个原始区间恢复时间轴。核对开头、中间、末尾的动作与原声，同步检查快速移动时的重复帧、拖影、角色和物件形态。满足[后期修复条件](review.md#后期修复条件)且需要运动补帧或恢复原版 UI 时，导入处理好的实际成片重新检查。不要压缩片尾板或音轨。

去掉 `--submit-only` 收件。保存响应中的 `raw` 路径和生成 ID。相同命令恢复任务。提交未获确认时先查 Lumos，再用原参数加 `--recover-id <id>` 绑定已核实的 ID。不要重复提交。新请求上限为 720 帧，已有的长片可按原参数收件、组装。收件时只有服务端确认失败才自动重试，每次从确认失败起等待 3 分钟，运行中、查询超时或回执不明时沿用原任务核实。首次提交后最多再试 9 次（共 10 次，不含服务端确认的超时失败），包括质量返工。每 60 秒查询原任务，本地等待无时限。服务端确认超时失败后每次等待 3 分钟，每段累计最多因超时重提 3 次，第 4 次超时停止并报告。重提可能产生额外费用。遇到中断或需要修正的片段，在同一目录、同一源片、同一片段编号下用 `--retry "秒数、缺陷、修复思路"` 提交一次，后续查询去掉该参数。换提示词或微调区间不会重置。若最后一次请求失败无法出片，[停止该视频并报告](review.md#请求失败)。若最后一次有回包但画面仍有缺陷，先复查所有原生版本。保留各次结果，不为凑次数重复生成。

## 拼接与复核

拼接、复核和尾板位置都使用 24 fps。通过验收后，`--publish` 默认在本机[两倍补帧到 48 fps](review.md#两倍补帧)，保留母版和每条音轨。

建立 plan.json，使用绝对路径。以下例子适用于开头连续玩法、其余为原片尾板的片源。中间的非玩法段可以用原片截出的 24 fps 片段配合真实硬切。首段从零开始，最后一个区间的结束帧决定切回原片的位置。

```json
{
  "source": "D:/in.mp4",
  "destination": "D:/out/dark.mp4",
  "size": [1920,1080],
  "actions": ["主角衣着与剪影", "入网到卸货的形态", "加工结束后空槽", "接缝和音画同步"],
  "parts": [
    {"range":[0,690], "raw":"D:/temp/dark/first.mp4"},
    {"range":[600,1290], "raw":"D:/temp/dark/second.mp4", "window":[615,675], "dissolve":["auto",12]}
  ]
}
```

先看重叠区的同帧对照。自动选点在给定窗口内寻找整体和中心差异小、运动少的一段。可用 `"dissolve":[625,12]` 指定从第 625 帧开始叠化 12 帧。自动和手动选点都会按源帧对齐，先[自动匹配接缝亮度与色度](review.md#接缝和动作)再叠化，时长不变。出现双影先调窗口或缩短过渡，角色和道具错位先修内容。真实硬切用无重叠区间和 `"hard_cut":true`。导出前复查原片声明文字、标志、数值、钞票和片尾。文字受损先选择其他原生片段或重试。

## 区域检查

对换元素和换画风分别设置检查。按照实际镜头和遮挡选取下列适用项。

在组装前由执行任务的助手根据源片确定位置，将 `continuity-plan.json` 放在下方的 review 目录。常规工单对应换画风的 `final-review/S01` 或换元素的 `elements/V01/final-review`，以 assemble 返回的 pending.json 所在目录为准。下面只示范写法，实际位置和阈值需通过正确、错误样本校准，不能直接套坐标。

```json
{
  "canvas":[300,169],
  "checks":[
    {"id":"coat-front","kind":"player","keys":[[96,155,37,11,10]],"hsv":[[[0,0,145],[179,85,255]]],"min":0.11},
    {"id":"cleared-after-second-load","kind":"cleared","keys":[[648,71,137,29,14],[696,70,136,30,15]],"hsv":[[[0,165,115],[10,255,255]],[[171,148,90],[179,255,255]]],"max":0.055,"hold":4},
    {"id":"duck-in-net","kind":"carried","keys":[[96,157,39,27,29],[120,145,77,29,29]],"templates":["bill.png"],"scales":[0.75,1,1.25],"min":0.735,"hold":8},
    {"id":"arrivals","kind":"preserved","keys":[[1224,220,0,78,51],[1260,204,0,94,79],[1289,189,0,109,85]],"delta":24,"max":0.02,"hold":2},
    {"id":"wood-grain","kind":"material","measure":"grain","keys":[[558,80,85,25,20],[574,80,85,25,20],[590,64,103,25,20]],"max":0.21,"hold":6}
  ]
}
```

- 每个 keys 项为帧号、左、上、宽、高，在画布坐标系中逐帧插值，包含末个抽查帧。给每次动作独立编号。加速运动和镜头转向要补关键帧。检查主角正、背、侧面和遮挡后形象。换装、换发型或剪影明显变形时，重做对应段。
- 换元素用 `preserved` 对照同时间的原片，检查非目标角色从进入、移动、排队到停驻的全过程。检查框避开替换对象，前排和后到的队伍分别检查。降噪后任一颜色通道差值超过 `delta` 的像素占比持续高于 `max` 会阻止发布。查看最差帧的左右对照，排除错帧和正常遮挡。组装时自动使用对齐的源片，独立检测需附加 `--reference source-24fps.mp4`。
- 换画风用 `material` 锁定同一片地面、河面或固定灯光，以第一帧局部为参照。分别用 `grain` 检查纹路方向、`color` 检查色调、`light` 检查高亮物件，偏差范围为 0 到 1。检查窗口覆盖过渡前后各约两秒及再次回到同一地点的画面。运镜时追踪同一块表面，避开遮挡和视觉特效。对照返修前后，纹理翻转、固定灯具消失等持续变化应拦截。优先使用连续镜头或同材质的已有片段，避免仅调整叠化时长。
- 空槽区间必须以原片清空和下次投料时刻为准。用 OpenCV HSV 颜色范围检测残留面积占比，先在原片空槽做阴性验证。错误状态持续时优先找同角度干净段，不能把错误物件向前延长。
- 形态检查从同分辨率清晰帧提取有辨识度的细节，如鸭眼连着橙嘴的小图，与配置放一起。逐帧做多尺度、双向灰度模板匹配。不能只测黄色。检查实际曲线和最差帧，只有一只鸭子正确时也可能高分，仍需核对整网形态。遮挡误报需对照源片修正区域后重测。
- 群体目标可以将模板与缩放字段替换为 `"hsv":[[[4,166,133],[14,255,255]]],"relative_to":[[[16,110,110],[34,255,255]]],"components":{"aspect":[0.54,3.2],"min_area":70,"count":4},"min":0.06,"hold":5`。此例只计算符合长宽比、面积至少 70 个成片像素的橙色连通区域。少于四个时记零，否则用总面积除以黄色身体面积。入网初期和满载时要按可见数量分别校准。
- `product` 检查加工后的成品。给出炉区、成品堆、上桌和订单各建一个移动区域，用模板或 HSV 识别新商品。示例 `{"id":"grilled-corn","kind":"product","keys":[[145,42,83,16,24],[150,44,82,16,24]],"hsv":[[[18,110,105],[36,255,255]]],"min":0.08}`。先确认旧肉排在该区域会失败，避开火光、黄色台面、原料等干扰。命中颜色仍应复核形状和加工逻辑。若出现旧商品，按报告定位重做对应片段。
- 连续不达标达到 hold 帧就给出返修区间和建议，阻止发布。短暂未命中保存在 regions/continuity.json 中。所有指标过关只表示可进入视觉复核。没有配置时不做语义判断。独立运行 `python -m reskin.continuity candidate.mp4 continuity-plan.json evidence` 可反测旧片，需返修时退出码为 2。

```powershell
python -m reskin.happywan_finish D:/temp/dark/plan.json D:/temp/dark/review
```

## 换元素的局部色差

换元素计划填写 `element` 和 `replacement`。组装只检测，默认不修改画面。先检查完整生成片段，再判断是否有必要换段或重试。

只有符合[后期修复条件](review.md#后期修复条件)，才在计划里声明 `"postprocess":"user-requested"` 或 `"postprocess":"exhausted:1"` 等例外。后者核验相应原生文件同目录的 `attempts.json`。允许整片修色时，普通组装可尝试修色并写出 `surface_repair`。有明确后期依据时才可在计划中添加 `foreground_mask`，使用与成片相同帧数、宽高比的 24 fps 灰度视频。黑色区域恢复同帧背景，白色区域保留替换内容并允许校正近色平面。遮罩内容改变后重新验收。

## 自动选择返修方案

每次组装都会写出 `repair-plan.json`，按实际叠化区间列出问题帧和涉及的片段下标（从 0 开始）。叠化区内检查两段，叠化结束后只处理仍在出镜的那一段。先核实 `region_checks`，为零时需要补充上面的动作区域，接缝扫描无法代替造型检查。

1. 同一片段有多份生成结果时，在对应的 part 里加 `"alternatives":["D:/temp/dark/take-02.mp4"]`。仅放同一版本、相同源帧区间的素材。手动定点的叠化也可保留 `window` 用于寻找更平稳的替代点。运行下方第一条命令。
2. 满足后期修复条件并已记录依据的成片才可用第二条命令，按需重复 `--alternative-candidate`。这种模式只比较已有的完整导出文件，保留后期处理。单独使用 `--candidate` 可以只复核指定文件。

```powershell
python -m reskin.happywan_finish D:/temp/dark/plan.json D:/temp/dark/review --repair
python -m reskin.happywan_finish D:/temp/dark/plan.json D:/temp/dark/review --repair --candidate D:/temp/dark/current.mp4 --alternative-candidate D:/temp/dark/repaired.mp4
```

程序优先试换对应原生段、重选叠化位置。只有授权范围覆盖整片才可尝试修色。每次重新检查整条候选片，要求失败的帧或接缝、尾板告警减少，且其他检查没有新增阻断。处理记录写入 `repair-history.json`，选中方案写入 `selected-plan.json`。这一步不提交付费请求，也不直接发布。仍有问题时逐项查看最差帧和相同源时刻的未剪生成片。若原段已存在相同的运镜加速，保留对照片和判定理由。确认发生造型漂移、加工残留或道具错位时，按清单修复对应动作或重试该段，再用更新后的实际成片复核。

按[成片复核](review.md)查看实际交付编码、原声、全片与接缝连帧图。完成详细复核 JSON 后使用选中方案和原复核目录加 `--publish D:/temp/dark/reviewed.json` 发布。源片、计划、生成片、候选文件或区域模板变化均需重新复核。
