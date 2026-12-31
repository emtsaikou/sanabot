#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把「指令一览」画成一张图（/help 用）—— v2：双栏卡片 + 指令语法着色 + 2x 清晰度。

结构不变（main.HELP_CATALOG）：

    功能大类（HelpCategory）
      权限子分组（HelpGroup，title 留空就不画标签）
        条目 (指令, 说明)

排版：大类按顺序流进两栏；只在「子分组边界」处换栏（同一子分组不拆开），
挑让两栏最等高的切点；被拆开的大类在第二栏重复一次标题并标「续」。

指令着色：/命令 粗体主色；<必填> 强调色；[可选] 灰色；| / → 或 这类分隔符灰色。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Sequence, Tuple, Union

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from sched_image import load_font

__all__ = ["HelpCategory", "HelpGroup", "render_help", "THEMES"]

SCALE = 2
FONT_DIR = Path(__file__).resolve().parent / "fonts"


@dataclass
class HelpGroup:
    """一个权限子分组；title 留空表示不画标签（比如「所有人可用」的大类）。"""

    title: str = ""
    hint: str = ""
    items: Sequence[Tuple[str, str]] = ()


@dataclass
class HelpCategory:
    """一个功能大类，里面再按权限分子组。"""

    title: str
    hint: str = ""
    groups: Sequence[HelpGroup] = field(default_factory=list)


# ---- 主题 ---------------------------------------------------------------- #
# cat: 大类强调色，按大类顺序循环（计算 / 排表 / 中二 / 通用）
THEMES: Dict[str, Dict[str, object]] = {
    "paper": {       # 白昼：和 /chub50 的 B50 图同一套
        "bg": "#f2f0ea", "card": "#fffdf8", "card_line": "#e6e0d2", "shadow": (60, 50, 30, 38),
        "text": "#1c1c1c", "soft": "#8a857a", "faint": "#b9b3a6", "rule": "#ece6d8",
        "arg": "#b8862a", "pill_bg": "#efe7d4", "pill_text": "#5a4a26",
        "title_accent": "#e3b53b",
        "cat": ("#2bb673", "#f0a020", "#9b4dea", "#1c1c1c"),
    },
    "lemon": {       # 柠檬：沿用排表图的 #ffdd44 黄
        "bg": "#fff6d6", "card": "#fffdf3", "card_line": "#edd48a", "shadow": (120, 90, 10, 30),
        "text": "#4a3a10", "soft": "#8a7420", "faint": "#c4ad62", "rule": "#f6e7b4",
        "arg": "#c46a00", "pill_bg": "#ffe98a", "pill_text": "#4a3a10",
        "title_accent": "#ffdd44", "header_band": "#ffdd44",
        "cat": ("#e0b93f", "#e0b93f", "#e0b93f", "#e0b93f"),
    },
    "night": {       # 夜
        "bg": "#14151b", "card": "#1e2029", "card_line": "#2b2e3a", "shadow": (0, 0, 0, 90),
        "text": "#f1f1f4", "soft": "#8d90a0", "faint": "#5d6070", "rule": "#2a2d38",
        "arg": "#ffcf5a", "pill_bg": "#2c2f3c", "pill_text": "#d9dbe4",
        "title_accent": "#ffcf5a",
        "cat": ("#3ddc97", "#ffb547", "#b77cff", "#9aa0b4"),
    },
}

CAT_EN = {"计算类": "CALC", "冲榜排表": "EVENT", "中二节奏": "CHUNITHM", "通用": "GENERAL", "管理": "ADMIN"}

# ---- 尺寸（逻辑像素，画的时候 ×SCALE） ------------------------------------ #
W = 1000
M = 36                 # 外边距
GAP = 24               # 栏间距
CW = (W - 2 * M - GAP) // 2
HEAD_H = 150
CAT_H = 46             # 大类标题行
CAT_GAP = 22           # 大类之间
CARD_PAD = 16
PILL_H = 34            # 权限标签行
ITEM_PAD_Y = 11
CMD_SIZE = 16
DESC_SIZE = 13
DESC_LH = 19
FOOT_H = 56


def u(x: float) -> int:
    return int(round(x * SCALE))


_fcache: Dict[Tuple[str, int], ImageFont.FreeTypeFont] = {}


def cjk(size: float, bold: bool = False) -> ImageFont.FreeTypeFont:
    return load_font(u(size), bold)


def latin(size: float, weight: str = "Bold") -> ImageFont.FreeTypeFont:
    """英文标签/数字用 Barlow Condensed；没有就退回 CJK 粗体。"""
    key = (weight, u(size))
    if key not in _fcache:
        p = FONT_DIR / "BarlowCondensed-{}.ttf".format(weight)
        try:
            _fcache[key] = ImageFont.truetype(str(p), u(size))
        except OSError:
            _fcache[key] = cjk(size * 0.9, True)
    return _fcache[key]


# ---- 指令着色 ------------------------------------------------------------- #
_TOKEN_RE = re.compile(r"(<[^>]*>|\[[^\]]*\]|\s+|\||→|@\S+|[^\s|<\[]+)")


def cmd_runs(cmd: str) -> List[Tuple[str, str]]:
    """把一条指令拆成 (文本, 样式)；样式：cmd / lit / arg / opt / sep / sp。"""
    runs: List[Tuple[str, str]] = []
    for tok in _TOKEN_RE.findall(cmd):
        if tok.isspace():
            kind = "sp"
        elif tok.startswith("<"):
            kind = "arg"
        elif tok.startswith("["):
            kind = "opt"
        elif tok.startswith("@"):
            kind = "arg"
        elif tok in ("|", "→", "/", "或"):
            kind = "sep"
        elif tok.startswith("/") and len(tok) > 1:
            kind = "cmd"
        else:
            kind = "lit"
        runs.append((tok, kind))
    return runs


def _run_style(kind: str, th: Dict[str, object]) -> Tuple[ImageFont.FreeTypeFont, str]:
    if kind in ("cmd", "lit"):
        return cjk(CMD_SIZE, True), th["text"]
    if kind == "arg":
        return cjk(CMD_SIZE - 1, False), th["arg"]
    if kind == "opt":
        return cjk(CMD_SIZE - 1, False), th["soft"]
    if kind == "sep":
        return cjk(CMD_SIZE - 1, False), th["faint"]
    return cjk(CMD_SIZE, False), th["text"]


def wrap(draw: ImageDraw.ImageDraw, text: str, font, limit: int, max_lines: int = 2) -> List[str]:
    lines: List[str] = []
    cur = ""
    for ch in text:
        if draw.textlength(cur + ch, font=font) > limit and cur:
            lines.append(cur)
            cur = ch
            if len(lines) == max_lines:
                break
        else:
            cur += ch
    else:
        lines.append(cur)
        return lines
    # 超出行数：最后一行截断加省略号
    last = lines[-1]
    while last and draw.textlength(last + "…", font=font) > limit:
        last = last[:-1]
    lines[-1] = last + "…"
    return lines


# ---- 排版 ----------------------------------------------------------------- #
@dataclass
class _Block:
    cat_idx: int
    cat: HelpCategory
    groups: List[HelpGroup]
    cont: bool = False      # 是否是被拆开的后半截


_probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))


def _item_h(desc: str) -> int:
    n = len(wrap(_probe, desc, cjk(DESC_SIZE), u(CW - 2 * CARD_PAD))) if desc else 0
    return ITEM_PAD_Y * 2 + 22 + DESC_LH * n


def _group_h(g: HelpGroup) -> int:
    return (PILL_H if g.title else 0) + sum(_item_h(d) for _c, d in g.items)


def _block_h(b: _Block) -> int:
    return CAT_H + 2 * 6 + sum(_group_h(g) for g in b.groups)


def _col_h(blocks: Sequence[_Block]) -> int:
    return sum(_block_h(b) for b in blocks) + CAT_GAP * max(len(blocks) - 1, 0)


def layout(categories: Sequence[HelpCategory]) -> Tuple[List[_Block], List[_Block]]:
    """在子分组边界处找让两栏最等高的切点。"""
    units = [(ci, gi) for ci, c in enumerate(categories) for gi in range(len(c.groups))]
    best = None
    for k in range(len(units) + 1):
        left_u, right_u = units[:k], units[k:]
        cols = []
        for part in (left_u, right_u):
            blocks: List[_Block] = []
            for ci, gi in part:
                if blocks and blocks[-1].cat_idx == ci:
                    blocks[-1].groups.append(categories[ci].groups[gi])
                else:
                    blocks.append(_Block(ci, categories[ci], [categories[ci].groups[gi]],
                                         cont=gi > 0))
            cols.append(blocks)
        h = max(_col_h(cols[0]), _col_h(cols[1]))
        if best is None or h < best[0]:
            best = (h, cols)
    return best[1][0], best[1][1]


STRETCH_MAX = 8        # 为对齐底边，矮的一栏每条最多加高多少逻辑像素


def stretch_px(blocks: Sequence[_Block], target_h: int) -> List[int]:
    """矮的一栏每条指令各加高几个像素，让两栏底边对齐；差太多就不拉（会显得稀）。"""
    n = sum(len(g.items) for b in blocks for g in b.groups)
    gap = u(target_h) - u(_col_h(blocks))
    if n == 0 or gap <= 0 or gap > n * u(STRETCH_MAX):
        return [0] * n
    return [gap // n + (1 if i < gap % n else 0) for i in range(n)]


# ---- 绘制 ----------------------------------------------------------------- #
def _shadow(img: Image.Image, box: Tuple[int, int, int, int], radius: int, rgba) -> None:
    x0, y0, x1, y1 = box
    pad = u(14)
    layer = Image.new("RGBA", (x1 - x0 + 2 * pad, y1 - y0 + 2 * pad), (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle([pad, pad + u(3), pad + x1 - x0, pad + y1 - y0 + u(3)],
                                            radius=radius, fill=rgba)
    layer = layer.filter(ImageFilter.GaussianBlur(u(6)))
    img.alpha_composite(layer, (x0 - pad, y0 - pad))


def _draw_cmd(draw: ImageDraw.ImageDraw, x: int, y: int, cmd: str, th, limit: int) -> None:
    """y 是基线。超宽就整体缩小一点（很少见）。"""
    for tok, kind in cmd_runs(cmd):
        font, color = _run_style(kind, th)
        if kind == "sp":
            x += max(int(draw.textlength(" ", font=font)), u(6))
            continue
        draw.text((x, y), tok, font=font, fill=color, anchor="ls")
        x += int(draw.textlength(tok, font=font))
        if x > limit:
            break


def _draw_block(img: Image.Image, draw: ImageDraw.ImageDraw, b: _Block, x: int, y: int, th,
                extra: Sequence[int] = ()) -> int:
    """extra：本块每条指令额外加高的像素（见 stretch_px），文字随之居中。"""
    extra = list(extra) or [0] * sum(len(g.items) for g in b.groups)
    k = 0
    cat_col = th["cat"][b.cat_idx % len(th["cat"])]
    # 大类标题：色块 + 中文 + 英文小标 + 右侧提示
    cy = y + u(CAT_H) // 2
    draw.rounded_rectangle([x, cy - u(11), x + u(6), cy + u(11)], radius=u(3), fill=cat_col)
    f_cat = cjk(21, True)
    title = b.cat.title
    draw.text((x + u(16), cy), title, font=f_cat, fill=th["text"], anchor="lm")
    tx = x + u(16) + int(draw.textlength(title, font=f_cat)) + u(10)
    en = CAT_EN.get(title, "")
    if en:
        draw.text((tx, cy + u(1)), en, font=latin(15, "SemiBold"), fill=th["faint"], anchor="lm")
        tx += int(draw.textlength(en, font=latin(15, "SemiBold"))) + u(8)
    if b.cont:
        draw.text((tx, cy), "续", font=cjk(12), fill=th["faint"], anchor="lm")
    hint = b.cat.hint if not b.cont else ""
    if hint:
        draw.text((x + u(CW), cy), hint, font=cjk(12), fill=th["soft"], anchor="rm")
    y += u(CAT_H)

    # 卡片
    hpx = u(sum(_group_h(g) for g in b.groups) + 12) + sum(extra)
    box = (x, y, x + u(CW), y + hpx)
    _shadow(img, box, u(12), th["shadow"])
    draw.rounded_rectangle(box, radius=u(12), fill=th["card"], outline=th["card_line"], width=u(1))
    iy = y + u(6)
    ix = x + u(CARD_PAD)
    inner = u(CW - 2 * CARD_PAD)
    first_in_card = True
    for g in b.groups:
        if g.title:
            if not first_in_card:
                draw.line([(x + u(1), iy), (x + u(CW) - u(1), iy)], fill=th["card_line"], width=u(1))
            py = iy + u(PILL_H) // 2 + u(2)
            f_p = cjk(12.5, True)
            pw = int(draw.textlength(g.title, font=f_p)) + u(20)
            draw.rounded_rectangle([ix, py - u(11), ix + pw, py + u(11)], radius=u(11), fill=th["pill_bg"])
            draw.text((ix + pw // 2, py), g.title, font=f_p, fill=th["pill_text"], anchor="mm")
            if g.hint:
                draw.text((ix + pw + u(10), py), g.hint, font=cjk(12), fill=th["soft"], anchor="lm")
            iy += u(PILL_H)
        for i, (cmd, desc) in enumerate(g.items):
            ih = u(_item_h(desc)) + extra[k]
            ty = iy + extra[k] // 2
            k += 1
            if i > 0:
                draw.line([(ix, iy), (ix + inner, iy)], fill=th["rule"], width=u(1))
            _draw_cmd(draw, ix, ty + u(ITEM_PAD_Y + 17), cmd, th, ix + inner)
            f_d = cjk(DESC_SIZE)
            for li, line in enumerate(wrap(draw, desc, f_d, inner)):
                draw.text((ix, ty + u(ITEM_PAD_Y + 22 + 15 + li * DESC_LH)), line, font=f_d,
                          fill=th["soft"], anchor="ls")
            iy += ih
        first_in_card = False
    return y + hpx


def render_help(path: Union[str, Path], categories: Sequence[HelpCategory], *,
                title: str = "sanabot", subtitle: str = "指令一览", note: str = "",
                theme: str = "lemon") -> Path:
    th = THEMES[theme]
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    left, right = layout(categories)
    body_h = max(_col_h(left), _col_h(right))
    note_h = 34 if note else 0
    H = HEAD_H + body_h + note_h + FOOT_H
    img = Image.new("RGBA", (u(W), u(H)), th["bg"])
    draw = ImageDraw.Draw(img)

    # 头部
    if th.get("header_band"):
        draw.rectangle([0, 0, u(W), u(HEAD_H - 26)], fill=th["header_band"])
    f_big = latin(58, "Bold")
    draw.text((u(M), u(70)), title, font=f_big, fill=th["text"], anchor="ls")
    tw = int(draw.textlength(title, font=f_big))
    draw.text((u(M) + tw + u(14), u(66)), subtitle, font=cjk(26, True), fill=th["text"], anchor="ls")
    if not th.get("header_band"):
        draw.rounded_rectangle([u(M), u(82), u(M + 120), u(86)], radius=u(2), fill=th["title_accent"])
    n_items = sum(len(g.items) for c in categories for g in c.groups)
    draw.text((u(M), u(110)), "所有指令都要带 / 前缀 · 共 {} 条".format(n_items),
              font=cjk(14), fill=th["soft"] if not th.get("header_band") else th["text"], anchor="ls")

    # 右上角：语法图例
    lx = u(W - M)
    ly = u(62)
    legend = [("/指令", "cmd", "照抄"), ("<参数>", "arg", "必填"), ("[参数]", "opt", "可不填"),
              ("a | b", "sep", "任选一")]
    rows = []
    for sample, kind, label in legend:
        f_s, col = _run_style(kind, th)
        if kind == "sep":
            f_s, col = cjk(CMD_SIZE - 1, True), th["text"]
        rows.append((sample, f_s, col, label))
    # 两行两列
    colw = u(132)
    last_w = max(int(draw.textlength(sm, font=f) + draw.textlength(lb, font=cjk(12))) + u(8)
                 for sm, f, _c, lb in rows[1::2])          # 右列最宽的一条贴住右边距
    for i, (sample, f_s, col, label) in enumerate(rows):
        cx = lx - last_w - (1 - i % 2) * colw
        cy = ly + (i // 2) * u(28)
        draw.text((cx, cy), sample, font=f_s, fill=col, anchor="ls")
        sw = int(draw.textlength(sample, font=f_s))
        draw.text((cx + sw + u(8), cy), label, font=cjk(12),
                  fill=th["soft"] if not th.get("header_band") else th["text"], anchor="ls")

    # 两栏
    for ci, col in enumerate((left, right)):
        x = u(M + ci * (CW + GAP))
        y = u(HEAD_H)
        extra = stretch_px(col, body_h)
        for b in col:
            n = sum(len(g.items) for g in b.groups)
            y = _draw_block(img, draw, b, x, y, th, extra[:n]) + u(CAT_GAP)
            extra = extra[n:]

    y = u(HEAD_H + body_h)
    if note:
        draw.text((u(W // 2), y + u(22)), "※ " + note, font=cjk(13), fill=th["soft"], anchor="mm")
        y += u(note_h)
    draw.line([(u(M), y + u(16)), (u(W - M), y + u(16))], fill=th["card_line"], width=u(1))
    draw.text((u(M), y + u(40)), "sanabot", font=latin(15, "SemiBold"), fill=th["faint"], anchor="ls")
    draw.text((u(W - M), y + u(40)), "发 /help /帮助 /指令 /菜单 随时再看", font=cjk(12),
              fill=th["faint"], anchor="rs")

    img.convert("RGB").save(out, "PNG", optimize=True)
    return out


if __name__ == "__main__":   # 自检：python help_image.py [paper|lemon|night]
    import sys
    demo = [
        HelpCategory("计算类", "所有人可用", [HelpGroup(items=[
            ("/dz <次数> <每天> <目标>", "算普通任务还要几天"),
        ])]),
        HelpCategory("冲榜排表", "需 /pb on", [
            HelpGroup("所有人", "本群成员", [("/查看排表", "看自己接下来的班")]),
            HelpGroup("群主 / 群管理员", "群管层", [("/创建排表 <普活|wl> <开始> <结束>", "生成模板")]),
        ]),
    ]
    p = render_help("help_demo.png", demo, theme=(sys.argv[1] if len(sys.argv) > 1 else "lemon"))
    print("已生成", p.resolve(), p.stat().st_size, "字节")
