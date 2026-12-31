#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""/群统计 的表格图（柠檬主题，2x）：一页最多 PAGE_ROWS 个群，最久没用的排前面。

每行：状态点 | 群名 + 群号·人数 | 最后使用 bot（+ sanabot 最后使用） | 最后发言 | 近30天指令数 | 常用指令
状态点：绿 = 7 天内用过；橙 = 7~30 天；红 = 超过 30 天或没有记录。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

from PIL import Image, ImageDraw

from help_image import SCALE, THEMES, W, M, _shadow, cjk, latin, u

__all__ = ["UsageRow", "render_usage_pages", "PAGE_ROWS", "level_of"]

TH = THEMES["lemon"]
PAGE_ROWS = 25
HEAD_H = 170
COLHEAD_H = 40
ROW_H = 60
FOOT_H = 56
GOOD, WARN, BAD = "#2bb673", "#f0a020", "#e8364f"
ZEBRA = "#fff8de"

# 列 x（逻辑像素，卡片内左边起）
X_DOT, X_NAME, X_LAST, X_MSG, X_N30, X_TOP = 18, 36, 352, 516, 640, 718
CARD_W = W - 2 * M


@dataclass
class UsageRow:
    name: str
    gid: str
    members: Optional[int]
    last_cmd: str              # 已格式化的相对时间
    last_sana: str
    last_msg: str
    n30: int
    top: Sequence[Tuple[str, int, bool]] = field(default_factory=list)   # (首词, 次数, 是否 sanabot)
    level: str = "bad"         # good / warn / bad
    tags: Sequence[str] = ()   # 排表 / 车牌 …


def level_of(days: Optional[float]) -> str:
    if days is None or days >= 30:
        return "bad"
    return "warn" if days >= 7 else "good"


def _fit(d: ImageDraw.ImageDraw, text: str, font, limit: float) -> str:
    lim = u(limit)
    if d.textlength(text, font=font) <= lim:
        return text
    while text and d.textlength(text + "…", font=font) > lim:
        text = text[:-1]
    return text + "…"


def _page(rows: Sequence[UsageRow], *, title: str, summary: str, page: int, pages: int,
          start_idx: int, generated: str, since: str) -> Image.Image:
    H = HEAD_H + COLHEAD_H + ROW_H * max(len(rows), 1) + 24 + FOOT_H
    img = Image.new("RGBA", (u(W), u(H)), TH["bg"])
    d = ImageDraw.Draw(img)

    # 头部
    d.rectangle([0, 0, u(W), u(HEAD_H - 34)], fill=TH["header_band"])
    d.text((u(M), u(62)), title, font=cjk(30, True), fill=TH["text"], anchor="ls")
    if pages > 1:
        d.text((u(W - M), u(62)), "{} / {}".format(page, pages), font=latin(26, "SemiBold"),
               fill=TH["text"], anchor="rs")
    d.text((u(M), u(98)), summary, font=cjk(14), fill=TH["text"], anchor="ls")
    # 图例
    lx = M
    for color, label in ((GOOD, "7 天内用过"), (WARN, "7~30 天"), (BAD, "超过 30 天 / 无记录")):
        d.ellipse([u(lx), u(114), u(lx + 10), u(124)], fill=color)
        d.text((u(lx + 16), u(119)), label, font=cjk(12.5), fill=TH["text"], anchor="lm")
        lx += 16 + d.textlength(label, font=cjk(12.5)) / SCALE + 22
    if since:
        d.text((u(W - M), u(119)), "记录起点 " + since, font=cjk(12.5), fill=TH["text"], anchor="rm")

    # 表格卡片
    top = HEAD_H
    box = (u(M), u(top), u(M + CARD_W), u(top + COLHEAD_H + ROW_H * max(len(rows), 1) + 8))
    _shadow(img, box, u(12), TH["shadow"])
    d.rounded_rectangle(box, radius=u(12), fill=TH["card"], outline=TH["card_line"], width=u(1))
    cy = top + COLHEAD_H / 2 + 2
    f_h = cjk(12.5, True)
    for x, label in ((X_NAME, "群聊"), (X_LAST, "最后使用 bot"), (X_MSG, "最后发言"),
                     (X_N30, "近30天"), (X_TOP, "常用指令（累计）")):
        d.text((u(M + x), u(cy)), label, font=f_h, fill=TH["soft"], anchor="lm")
    d.line([(u(M + 1), u(top + COLHEAD_H)), (u(M + CARD_W - 1), u(top + COLHEAD_H))],
           fill=TH["card_line"], width=u(1))

    if not rows:
        d.text((u(W // 2), u(top + COLHEAD_H + ROW_H / 2)), "没有符合条件的群", font=cjk(15),
               fill=TH["soft"], anchor="mm")
    for i, r in enumerate(rows):
        ry = top + COLHEAD_H + i * ROW_H
        if i % 2 == 1:
            d.rectangle([u(M + 1), u(ry), u(M + CARD_W - 1), u(ry + ROW_H)], fill=ZEBRA)
        col = {"good": GOOD, "warn": WARN}.get(r.level, BAD)
        mid = ry + ROW_H / 2
        d.ellipse([u(M + X_DOT - 5), u(mid - 5), u(M + X_DOT + 5), u(mid + 5)], fill=col)
        # 群名 + 群号·人数·标签
        d.text((u(M + X_NAME), u(ry + 26)),
               _fit(d, "{}. {}".format(start_idx + i, r.name or "?"), cjk(15, True), X_LAST - X_NAME - 12),
               font=cjk(15, True), fill=TH["text"], anchor="ls")
        sub = r.gid + ("  ·  {} 人".format(r.members) if r.members is not None else "")
        if r.tags:
            sub += "  ·  " + " ".join(r.tags)
        d.text((u(M + X_NAME), u(ry + 46)), _fit(d, sub, cjk(11.5), X_LAST - X_NAME - 12),
               font=cjk(11.5), fill=TH["soft"], anchor="ls")
        # 最后使用
        d.text((u(M + X_LAST), u(ry + 26)), r.last_cmd, font=cjk(15, True), fill=col, anchor="ls")
        d.text((u(M + X_LAST), u(ry + 46)), "sanabot " + r.last_sana, font=cjk(11.5), fill=TH["soft"],
               anchor="ls")
        # 最后发言
        d.text((u(M + X_MSG), u(mid)), r.last_msg, font=cjk(14), fill=TH["text"], anchor="lm")
        # 近 30 天
        d.text((u(M + X_N30), u(mid + 1)), str(r.n30), font=latin(24, "Bold"),
               fill=TH["text"] if r.n30 else TH["faint"], anchor="lm")
        # 常用指令：两行，每行最多两个
        tx_lim = CARD_W - X_TOP - 14
        lines: List[List[Tuple[str, bool]]] = [[], []]
        for k, (w, n, sana) in enumerate(list(r.top)[:4]):
            lines[k // 2].append(("/{}×{}".format(w, n), sana))
        if not r.top:
            d.text((u(M + X_TOP), u(mid)), "—", font=cjk(13), fill=TH["faint"], anchor="lm")
        for li, items in enumerate(lines):
            x = M + X_TOP
            yb = ry + (26 if li == 0 else 46)
            for text, sana in items:
                f = cjk(12.5, sana)
                t = _fit(d, text, f, max(10, M + X_TOP + tx_lim - x))
                d.text((u(x), u(yb)), t, font=f, fill=TH["arg"] if sana else TH["text"], anchor="ls")
                x += d.textlength(t + "  ", font=f) / SCALE
                if x > M + X_TOP + tx_lim:
                    break

    fy = H - FOOT_H
    d.text((u(M), u(fy + 36)), "sanabot  ·  橙色指令 = sanabot 的功能，其余为同号其他 bot", font=cjk(12),
           fill=TH["faint"], anchor="ls")
    if generated:
        d.text((u(W - M), u(fy + 36)), "生成于 " + generated, font=cjk(12), fill=TH["faint"], anchor="rs")
    return img


def render_usage_pages(out_dir: Union[str, Path], rows: Sequence[UsageRow], *, summary: str,
                       generated: str = "", since: str = "", title: str = "群聊使用情况",
                       prefix: str = "usage") -> List[Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    chunks = [rows[i:i + PAGE_ROWS] for i in range(0, len(rows), PAGE_ROWS)] or [[]]
    paths: List[Path] = []
    for pi, chunk in enumerate(chunks):
        img = _page(chunk, title=title, summary=summary, page=pi + 1, pages=len(chunks),
                    start_idx=pi * PAGE_ROWS + 1, generated=generated, since=since)
        p = out_dir / "{}_{}.png".format(prefix, pi + 1)
        img.convert("RGB").save(p, "PNG", optimize=True)
        paths.append(p)
    return paths
