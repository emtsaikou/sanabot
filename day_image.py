#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""当日班表图（柠檬主题，2x）：同一人连续的班合并成一块，本人用橙色，顶部汇总本人的班。

已结束的班变灰（now），主号 / 支援的空位标「缺人」（返场空着算正常，不标）。
数据用 sched_image.DayTable（who = 查看者 cn，群视角留空）。
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple, Union

from PIL import Image, ImageDraw

from help_image import M, SCALE, THEMES, W, _shadow, cjk, latin, u

TH = THEMES["lemon"]
ROLES = ("主号", "支援/共跑", "支援/共跑", "支援/共跑", "返场")
HEAD_H, COL_H, ROW_H, FOOT_H = 128, 46, 46, 30
TIME_W = 128
CARD_W = W - 2 * M
COL_W = (CARD_W - TIME_W - 10) / 5
BLOCK, BLOCK_LINE = "#fff0b3", "#efd27a"
MINE, MINE_LINE = "#f08a1c", "#cf6f08"
DONE, DONE_LINE, DONE_TEXT = "#efede6", "#dfdbce", "#a8a290"              # 已结束
MINE_DONE, MINE_DONE_LINE, MINE_DONE_TEXT = "#ecd8c0", "#dcc3a4", "#9c7f5e"  # 本人已结束
LACK = "#c8503c"
AUTO_BG, AUTO_HATCH = "#f3ead0", "#e6d9b0"


def _tw(d, text, font) -> float:
    return d.textlength(text, font=font) / SCALE


def _name_lines(d, text: str, size: float, bold: bool, limit: float, rows: int):
    """放得下就一行；先缩字号，再（高度够时）折两行，最后才截断。"""
    for s in (size, size - 1.5, size - 3):
        if _tw(d, text, cjk(s, bold)) <= limit:
            return [text], cjk(s, bold), s
    s = size - 3
    f = cjk(s, bold)
    lines, cur = [], ""
    for ch in text:
        if _tw(d, cur + ch, f) > limit:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    lines.append(cur)
    if len(lines) > rows:
        lines = lines[:rows]
        while lines[-1] and _tw(d, lines[-1] + "…", f) > limit:
            lines[-1] = lines[-1][:-1]
        lines[-1] += "…"
    return lines, f, s


def merge_blocks(table) -> List[Tuple[int, int, int, str, bool]]:
    """(列, 起行, 止行, 名字, 是否本人)：同一列里名字相同且连续的合并；auto 行断开。"""
    auto = {r for a, b in table.autos for r in range(a, b + 1)}
    out = []
    for c in range(5):
        run = None
        for r in range(len(table.hours) + 1):
            name, mine = "", False
            if r < len(table.hours) and r not in auto:
                name = str(table.cells[r][c] or "")
                mine = bool(table.me and table.me[r][c])
            if run and (name, mine) == (run[1], run[2]):
                continue
            if run:
                out.append((c, run[0], r - 1, run[1], run[2]))
            run = (r, name, mine) if name else None
    return out


def lack_blocks(table, first: int) -> List[Tuple[int, int, int]]:
    """主号 / 支援列的空位（列, 起行, 止行）；只看 first 行起还没过去的，auto 和返场不算。"""
    auto = {r for a, b in table.autos for r in range(a, b + 1)}
    out = []
    for c in range(4):
        start = None
        for r in range(first, len(table.hours) + 1):
            empty = r < len(table.hours) and r not in auto and not table.cells[r][c]
            if empty and start is None:
                start = r
            elif not empty and start is not None:
                out.append((c, start, r - 1))
                start = None
    return out


def _dashed(d, x1, y1, x2, y2, color) -> None:
    for x in range(int(x1), int(x2), 12):
        for y in (y1, y2):
            d.line([(u(x), u(y)), (u(min(x + 7, x2)), u(y))], fill=color, width=u(1.2))
    for y in range(int(y1), int(y2), 12):
        for x in (x1, x2):
            d.line([(u(x), u(y)), (u(x), u(min(y + 7, y2)))], fill=color, width=u(1.2))


def _span(table, a: int, b: int) -> str:
    return table.hours[a].split("~")[0] + "–" + table.hours[b].split("~")[1]


def render_day(path: Union[str, Path], table, *, now: Optional[float] = None) -> Path:
    """now：出图时刻在当天是几点（14.33 = 14:20）；None = 不是今天，不区分已结束。"""
    who, day_label, subtitle = table.who, table.day_label, table.footer
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    blocks = merge_blocks(table)
    first_h = int(table.hours[0][:2]) if table.hours else 0
    past = 0 if now is None else max(0, min(len(table.hours), int(now) - first_h))   # 前 past 行已结束
    cur = past if now is not None and now >= first_h and past < len(table.hours) else -1
    mine = sorted((b for b in blocks if b[4]), key=lambda b: (b[1], b[0]))

    # 本人的班：头部小标签，放不下就换行
    f_t, f_r = latin(21, "Bold"), cjk(13.5, True)
    chips: List[List[Tuple[str, str, float, bool]]] = [[]]
    x = 0.0
    for c, a, b, _n, _m in mine:
        t, r = _span(table, a, b), ROLES[c]
        w = _tw(probe, t, f_t) + 8 + _tw(probe, r, f_r) + 28
        if x + w > CARD_W and chips[-1]:
            chips.append([])
            x = 0.0
        chips[-1].append((t, r, w, b < past))
        x += w + 10
    chip_h = len(chips) * 42 + 8 if mine else 0

    n = len(table.hours)
    top = HEAD_H + chip_h + 22
    H = top + COL_H + n * ROW_H + 10 + FOOT_H
    img = Image.new("RGBA", (u(W), u(H)), TH["bg"])
    d = ImageDraw.Draw(img)

    # 头部
    d.rectangle([0, 0, u(W), u(HEAD_H + chip_h)], fill=TH["header_band"])
    label = day_label or table.title
    date_part, _, week = label.partition(" ")
    is_num = date_part.replace("/", "").isdigit()
    f_big = latin(68, "Bold") if is_num else cjk(34, True)
    d.text((u(M), u(80)), date_part, font=f_big, fill=TH["text"], anchor="ls")
    d.text((u(M + _tw(d, date_part, f_big) + 16), u(78)), week, font=cjk(28, True), fill=TH["text"], anchor="ls")
    sub = subtitle
    if now is not None and past + (cur >= 0) > 0 and (past or now % 1 > 0.05):
        sub += " · 截至 {:02d}:{:02d}".format(int(now), int(round(now % 1 * 60)) % 60)
    d.text((u(M), u(110)), sub, font=cjk(14.5), fill=TH["text"], anchor="ls")
    if who:
        hours = len({r for _c, a, b, _n, _m in mine for r in range(a, b + 1)})
        left = len({r for _c, a, b, _n, _m in mine for r in range(max(a, past), b + 1)})
        lines, f, _s = _name_lines(d, who, 24, True, 330, 1)
        d.text((u(W - M), u(66)), lines[0] + " 的班", font=f, fill=TH["text"], anchor="rs")
        d.text((u(W - M), u(106)), ("共 {} 小时".format(hours) + (" · 还剩 {} 小时".format(left) if past and left else
                                              " · 已全部结束" if past and not left else "")) if hours else "这天没有班",
               font=cjk(18, True), fill=TH["text"], anchor="rs")
    else:
        d.text((u(W - M), u(66)), "本群班表", font=cjk(24, True), fill=TH["text"], anchor="rs")
    cy = HEAD_H
    for line in chips if mine else []:
        x = M
        for t, r, w, done in line:
            d.rounded_rectangle([u(x), u(cy), u(x + w), u(cy + 34)], radius=u(17), fill=MINE_DONE if done else MINE)
            tc = MINE_DONE_TEXT if done else "#ffffff"
            d.text((u(x + 14), u(cy + 18)), t, font=f_t, fill=tc, anchor="lm")
            d.text((u(x + 22 + _tw(d, t, f_t)), u(cy + 17)), r, font=f_r, fill=tc, anchor="lm")
            x += w + 10
        cy += 42

    # 表格
    box = (u(M), u(top), u(W - M), u(top + COL_H + n * ROW_H + 10))
    _shadow(img, box, u(12), TH["shadow"])
    d.rounded_rectangle(box, radius=u(12), fill=TH["card"], outline=TH["card_line"], width=u(1))
    f_h = cjk(15.5, True)
    d.text((u(M + TIME_W / 2), u(top + COL_H / 2)), "时间", font=f_h, fill=TH["soft"], anchor="mm")
    x0, y0 = M + TIME_W, top + COL_H
    for c, name in enumerate(ROLES):
        d.text((u(x0 + (c + .5) * COL_W), u(top + COL_H / 2)), name, font=f_h, fill=TH["text"], anchor="mm")
    my_rows = {r for _c, a, b, _n, _m in mine for r in range(a, b + 1)}
    for r, h in enumerate(table.hours):
        y = y0 + r * ROW_H
        d.line([(u(M + 1), u(y)), (u(W - M - 1), u(y))], fill=TH["card_line"] if r == 0 else TH["rule"], width=u(1))
        if r == cur:
            d.rounded_rectangle([u(M + 8), u(y + 7), u(M + TIME_W - 8), u(y + ROW_H - 7)], radius=u(16), fill=TH["text"])
        d.text((u(M + TIME_W / 2), u(y + ROW_H / 2 + 1)), h.replace("~", "–"),
               font=latin(20, "Bold" if r in my_rows else "Medium"),
               fill="#ffffff" if r == cur else DONE_TEXT if r < past else
               MINE_LINE if r in my_rows else TH["text"], anchor="mm")

    for c, a, b in lack_blocks(table, past):
        x1, x2 = x0 + c * COL_W + 4, x0 + (c + 1) * COL_W - 4
        y1, y2 = y0 + a * ROW_H + 4, y0 + (b + 1) * ROW_H - 4
        d.rectangle([u(x1), u(y1), u(x2), u(y2)], fill=TH["card"])
        _dashed(d, x1, y1, x2, y2, LACK)
        d.text((u((x1 + x2) / 2), u((y1 + y2) / 2)), "缺人", font=cjk(15, True), fill=LACK, anchor="mm")

    for a, b in table.autos:
        over = b < past
        bx = [u(x0 + 3), u(y0 + a * ROW_H + 3), u(x0 + 5 * COL_W - 3), u(y0 + (b + 1) * ROW_H - 3)]
        w, h = bx[2] - bx[0], bx[3] - bx[1]
        tile = Image.new("RGBA", (w, h), DONE if over else AUTO_BG)
        td = ImageDraw.Draw(tile)
        for k in range(-h, w, u(16)):
            td.line([(k, h), (k + h, 0)], fill=DONE_LINE if over else AUTO_HATCH, width=u(3))
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=u(8), fill=255)
        img.paste(tile, (bx[0], bx[1]), mask)
        txt = "auto  " + _span(table, a, b)
        cx, my = (bx[0] + bx[2]) // 2, (bx[1] + bx[3]) // 2
        tw = u(_tw(d, txt, cjk(16, True)) / 2 + 14)
        d.rounded_rectangle([cx - tw, my - u(14), cx + tw, my + u(14)], radius=u(14), fill=DONE if over else AUTO_BG)
        d.text((cx, my), txt, font=cjk(16, True), fill=DONE_TEXT if over else TH["soft"], anchor="mm")

    for c, a, b, name, me in blocks:
        x1, x2 = x0 + c * COL_W + 3, x0 + (c + 1) * COL_W - 3
        y1, y2 = y0 + a * ROW_H + 3, y0 + (b + 1) * ROW_H - 3
        done = b < past
        bg, line, fg, fg2 = {
            (True, True): (MINE_DONE, MINE_DONE_LINE, MINE_DONE_TEXT, MINE_DONE_TEXT),
            (True, False): (MINE, MINE_LINE, "#ffffff", "#ffffff"),
            (False, True): (DONE, DONE_LINE, DONE_TEXT, DONE_TEXT),
            (False, False): (BLOCK, BLOCK_LINE, TH["text"], TH["soft"])}[(me, done)]
        d.rounded_rectangle([u(x1), u(y1), u(x2), u(y2)], radius=u(8), fill=bg, outline=line, width=u(1))
        k = b - a + 1
        lines, f, size = _name_lines(d, name, 17, True, COL_W - 18, 2 if k >= 2 else 1)
        lh = size + 5
        total = lh * len(lines) + (20 if k >= 2 else 0)
        yy = (y1 + y2) / 2 - total / 2 + lh / 2
        for ln in lines:
            d.text((u((x1 + x2) / 2), u(yy)), ln, font=f, fill=fg, anchor="mm")
            yy += lh
        if k >= 2:
            d.text((u((x1 + x2) / 2), u(yy)), _span(table, a, b), font=latin(15.5, "SemiBold"),
                   fill=fg2, anchor="mm")

    img.convert("RGB").save(out, "PNG", optimize=True)
    return out
