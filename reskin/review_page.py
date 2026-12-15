"""Build a portable, read-only comparison page beside the staged MP4."""
import os
from html import escape
from itertools import groupby
from pathlib import Path
from string import Template
from urllib.parse import quote

from reskin.common import FPS, ROOT

LABELS = {"join": "接缝复核", "player": "核对主角外观", "cleared": "检查清空后残留", "carried": "检查搬运中变形",
          "preserved": "原片人物与物件对照", "material": "检查纹路、色调与固定光源",
          "product": "核对加工成品、交付与订单图案",
          "surface": "局部色差闪烁", "flicker": "闪烁", "seam-jump": "接缝跳变", "dropout": "目标消失", "spread": "范围扩大",
          "wide-change": "大面积变化", "unchanged": "目标变化不明显", "outside-change": "区间外变化",
          "early-return": "提前切回原片", "end-card-change": "尾板变化"}


def write_page(report, segments):
    path = Path(report["review_page"])

    def local(file):
        return quote(Path(os.path.relpath(file, path.parent)).as_posix(), safe="/")

    def gallery(title, files, opened=False):
        if not files:
            return ""
        tiles = "".join(f'<a href="{local(file)}" target="_blank"><img loading="lazy" '
                        f'src="{local(file)}" alt="{escape(Path(file).stem)}"></a>' for file in files)
        return (f'<details{" open" if opened else ""}><summary>{escape(title)} · {len(files)}</summary>'
                f'<div class="tiles">{tiles}</div></details>')

    markers = []
    for row in report.get("regions", []):
        label = ("需返修 " if row["blocked"] else "抽查 ") + row["id"]
        markers.append((row["worst_frame"], label, row["kind"], local(row["crop"])))
    card = report["planned_card_frame"]
    if card is not None and card < report["frames"]:
        markers.append((card, "尾板", "核对切点", None))
    for flag in report["final_flags"]:
        markers.append((flag["frame"], flag["id"], flag["kind"], "strips/" + flag["id"] + ".jpg"))
    for flag in report["segment_flags"].values():
        frame = round(flag["seconds"] * FPS) if "seconds" in flag else None
        markers.append((frame, flag["id"], flag["kind"], local(flag["strip"])))
    events = []
    markers.sort(key=lambda event: (event[0] is None, event[0]))
    for frame, group in groupby(markers, key=lambda event: event[0]):
        seek = f'<button data-frame="{frame}">#{frame}</button>' if frame is not None else ""
        links = []
        for _, label, kind, strip in group:
            title = escape(f"{LABELS.get(kind, kind)} · {label}")
            links.append(f'<a href="{strip}" target="_blank">{title} ↗</a>' if strip else title)
        events.append(f"<li>{seek}<div>{'<br>'.join(links)}</div></li>")
    panels = [gallery("尾板切点", report["boundary_sheets"], True),
              gallery("成片告警", report["strips"]), gallery("全片对照", report["sheets"])]
    for i, row in enumerate(segments, 1):
        panels.append(gallery(f"K{i:02d} 分段对照与接缝", [*row["sheets"], *row["strips"]]))
    template = Template((ROOT / "assets/review.html").read_text(encoding="utf-8"))
    page = template.substitute(source=escape(Path(report["source"]).name), fps=FPS, frames=report["frames"],
                               review_id=report["review_id"], actions=escape("　/　".join(report["actions"])),
                               events="".join(events) or "<li>未发现自动告警</li>", panels="".join(panels))
    path.write_text(page, encoding="utf-8")
