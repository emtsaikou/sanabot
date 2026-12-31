#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中二节奏 B50 分表（旧曲 B30 + 新曲 N20）——Pillow 2x 超采样多主题绘制。

支持主题：
  - aurora  (默认): 极光琉璃
  - crystal : 冰晶毛玻璃（物理高斯磨砂折射）
  - pop     : 东京波普（半调网点 + 硬偏移阴影）
  - pixel   : 复古 8-Bit（CRT 扫描线 + 像素方块）
  - washi   : 京都墨韵（宣纸 + 朱砂方印）
  - paper   : 白昼经典（原版纸感风格）

用法：
    from b50_image import B50, Chart, render_b50
    render_b50("out.jpg", B50(name=..., b30=[Chart(...)], n20=[...]), theme="aurora")
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

__all__ = [
    "Chart", "B50", "render_b50", "rank_of", "chart_rating", "trunc2", "rating_tier",
    "THEMES", "DEFAULT_THEME", "resolve_theme",
]

# 默认找同目录 fonts/；在本地开发目录测试时也允许通过环境变量或回退到 ../fonts
_HERE = Path(__file__).resolve().parent
FONT_DIR = _HERE / "fonts" if (_HERE / "fonts").is_dir() else _HERE.parent / "fonts"
SCALE = 2

# ---- 规则 --------------------------------------------------------------- #
DIFF_SHORT = ("BAS", "ADV", "EXP", "MAS", "ULT", "WE")
DIFF_COLOR = ("#159a62", "#d9820b", "#da2547", "#7c32e6", "#141824", "#e11d84")

RANKS: Tuple[Tuple[int, str], ...] = (
    (1009000, "SSS+"), (1007500, "SSS"), (1005000, "SS+"), (1000000, "SS"),
    (990000, "S+"), (975000, "S"), (950000, "AAA"), (925000, "AA"), (900000, "A"),
    (800000, "BBB"), (700000, "BB"), (600000, "B"), (500000, "C"), (0, "D"),
)


def rank_of(score: int) -> str:
    for line, name in RANKS:
        if score >= line:
            return name
    return "D"


def chart_rating(ds: float, score: int) -> float:
    """单曲 Rating（截到 0.01，和水鱼/官方规则一致）。"""
    s = int(score)
    if s >= 1009000:
        r = ds + 2.15
    elif s >= 1007500:
        r = ds + 2.0 + ((s - 1007500) // 100) * 0.01
    elif s >= 1005000:
        r = ds + 1.5 + ((s - 1005000) // 50) * 0.01
    elif s >= 1000000:
        r = ds + 1.0 + ((s - 1000000) // 100) * 0.01
    elif s >= 975000:
        r = ds + ((s - 975000) // 250) * 0.01
    elif s >= 925000:
        r = ds - 3.0 + (s - 925000) * 3 / 50000
    elif s >= 900000:
        r = ds - 5.0 + (s - 900000) * 2 / 25000
    elif s >= 800000:
        r = (ds - 5) / 2 + (s - 800000) * ((ds - 5) / 2) / 100000
    elif s >= 500000:
        r = (s - 500000) * ((ds - 5) / 2) / 300000
    else:
        r = 0.0
    return math.floor(max(r, 0.0) * 100 + 1e-6) / 100


def trunc2(x: float) -> float:
    return math.floor(x * 100 + 1e-6) / 100


# Rating 段位色（VERSE 起的档位）
def rating_tier(r: float) -> Tuple[str, Sequence[str]]:
    if r >= 17.0:
        return "KIWAMI", ("#ff6ec7", "#ffd36e", "#6effc1", "#6ec8ff", "#c86eff")
    if r >= 16.0:
        return "RAINBOW", ("#ff7a7a", "#ffd36e", "#7dffa8", "#6ec8ff", "#c38bff")
    if r >= 15.25:
        return "PLATINUM", ("#f4f7ff", "#c9d6ff", "#f4f7ff")
    if r >= 14.5:
        return "GOLD", ("#ffe58a", "#f5b81f", "#ffe58a")
    if r >= 13.25:
        return "SILVER", ("#f2f4f8", "#a9b3c4", "#f2f4f8")
    if r >= 12.0:
        return "COPPER", ("#f2b88a", "#b8683a", "#f2b88a")
    if r >= 10.0:
        return "PURPLE", ("#d6a8ff", "#9b4dea")
    if r >= 7.0:
        return "RED", ("#ff8a8a", "#e8364f")
    if r >= 4.0:
        return "ORANGE", ("#ffc36e", "#f0a020")
    return "GREEN", ("#8affb8", "#2bb673")


# ---- 数据 --------------------------------------------------------------- #
@dataclass
class Chart:
    title: str
    mid: int
    level_index: int
    level: str
    ds: float
    score: int
    ra: float
    fc: str = ""                      # "" / fullcombo / alljustice / alljusticecritical
    jacket: Optional[Path] = None

    @property
    def rank(self) -> str:
        return rank_of(self.score)

    @property
    def fc_label(self) -> str:
        return {"fullcombo": "FC", "alljustice": "AJ",
                "alljusticecritical": "AJC"}.get(self.fc or "", "")


@dataclass
class B50:
    name: str
    b30: List[Chart]
    n20: List[Chart]
    source: str = "水鱼查分器"
    jacket_source: str = "落雪咖啡屋"
    updated: str = ""
    note: str = ""
    n20_note: str = ""

    @property
    def rating(self) -> float:
        return trunc2((sum(c.ra for c in self.b30) + sum(c.ra for c in self.n20)) / 50)

    @staticmethod
    def avg(cs: Sequence[Chart]) -> float:
        return trunc2(sum(c.ra for c in cs) / len(cs)) if cs else 0.0


# ---- 画笔 --------------------------------------------------------------- #
def u(x: float) -> int:
    return int(round(x * SCALE))


_fcache: Dict[Tuple[str, int, int], ImageFont.FreeTypeFont] = {}


def _font(file: str, size: float, index: int = 0) -> ImageFont.FreeTypeFont:
    key = (file, u(size), index)
    if key not in _fcache:
        _fcache[key] = ImageFont.truetype(str(FONT_DIR / file), u(size), index=index)
    return _fcache[key]


def font_opt(file: str, size: float, fallback: str = "BarlowCondensed-Bold.ttf",
             fallback_size: Optional[float] = None, index: int = 0) -> ImageFont.FreeTypeFont:
    """加载指定字体，若不存在则安全回退到内置基础字体。"""
    p = FONT_DIR / file
    if p.is_file():
        try:
            return _font(file, size, index=index)
        except OSError:
            pass
    return _font(fallback, fallback_size if fallback_size is not None else size, index=0)


def cjk(size: float, bold: bool = False, jp: bool = False) -> ImageFont.FreeTypeFont:
    """中日文。曲名用 JP 字形（index 0），其余用 SC（index 2）。"""
    return _font("NotoSansCJK-Bold.ttc" if bold else "NotoSansCJK-Regular.ttc", size,
                 0 if jp else 2)


def num(size: float, weight: str = "Bold") -> ImageFont.FreeTypeFont:
    """数字/英文：Barlow Condensed（OFL，随 bot 放在 fonts/）。"""
    return _font("BarlowCondensed-{}.ttf".format(weight), size)


def fit(draw: ImageDraw.ImageDraw, text: str, font, limit: float) -> str:
    lim = u(limit)
    if draw.textlength(text, font=font) <= lim:
        return text
    ell = "…"
    while text and draw.textlength(text + ell, font=font) > lim:
        text = text[:-1]
    return text + ell


def hexa(c: str, a: int = 255) -> Tuple[int, int, int, int]:
    c = c.lstrip("#")
    if len(c) == 8:
        a = int(c[6:8], 16)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), a)


def gradient(size: Tuple[int, int], stops: Sequence[str], horizontal: bool = True) -> Image.Image:
    w, h = size
    n = max(1, w if horizontal else h)
    line = Image.new("RGBA", (n, 1))
    px = line.load()
    cols = [hexa(s) for s in stops]
    if len(cols) == 1:
        cols = cols * 2
    for i in range(n):
        t = i / max(n - 1, 1) * (len(cols) - 1)
        k = min(int(t), len(cols) - 2)
        f = t - k
        a, b = cols[k], cols[k + 1]
        px[i, 0] = tuple(int(a[j] + (b[j] - a[j]) * f) for j in range(4))
    if horizontal:
        return line.resize((w, h))
    return line.resize((h, 1)).rotate(90, expand=True).transpose(Image.FLIP_TOP_BOTTOM).resize((w, h))


def rounded_mask(size: Tuple[int, int], r: int) -> Image.Image:
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], r, fill=255)
    return m


def load_jacket(c: Chart, size: int) -> Image.Image:
    if c.jacket and Path(c.jacket).exists():
        try:
            im = Image.open(c.jacket).convert("RGB")
            return ImageOps.fit(im, (size, size), Image.LANCZOS)
        except OSError:
            pass
    im = gradient((size, size), (DIFF_COLOR[c.level_index % 6], "#20232e")).convert("RGB")
    d = ImageDraw.Draw(im, "RGBA")
    d.text((size // 2, size // 2), "♪", font=cjk(size / SCALE * 0.4, True), fill=(255, 255, 255, 150),
           anchor="mm")
    return im


def paste_rounded(canvas: Image.Image, im: Image.Image, xy: Tuple[int, int], r: int) -> None:
    canvas.paste(im, xy, rounded_mask(im.size, r))


def shadow(canvas: Image.Image, box: Tuple[int, int, int, int], r: int, blur: int,
           color=(0, 0, 0, 90), offset: Tuple[int, int] = (0, 0)) -> None:
    x0, y0, x1, y1 = box
    pad = blur * 3
    layer = Image.new("RGBA", (x1 - x0 + pad * 2, y1 - y0 + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle([pad, pad, pad + x1 - x0, pad + y1 - y0], r, fill=color)
    layer = layer.filter(ImageFilter.GaussianBlur(blur))
    canvas.paste(layer, (x0 - pad + offset[0], y0 - pad + offset[1]), layer)


# ---- 原版白昼 paper 主题 ------------------------------------------------- #
W = 1800
PAD = 44
COLS = 5
GAP = 16
CARD_W = (W - 2 * PAD - (COLS - 1) * GAP) // COLS     # 331


def _paper(data: B50) -> Image.Image:
    CH = 128
    HEAD = 320
    SEC = 74
    INK, MUTED = "#1d1c1a", "#8a857b"
    EMPTY = 56

    def body(cs: Sequence[Chart]) -> int:
        return math.ceil(len(cs) / COLS) * (CH + GAP) if cs else EMPTY

    H = HEAD + SEC + body(data.b30) + SEC + body(data.n20) + 70
    img = Image.new("RGB", (u(W), u(H)), "#f3f0e8")
    d = ImageDraw.Draw(img, "RGBA")

    r = data.rating
    tier, stops = rating_tier(r)
    d.text((u(PAD), u(84)), fit(d, data.name, cjk(44, True, jp=True), 700), font=cjk(44, True, jp=True),
           fill=INK, anchor="ls")
    d.text((u(PAD + 2), u(124)), "RATING", font=num(20, "SemiBold"), fill=MUTED, anchor="ls")
    d.text((u(PAD - 4), u(262)), "{:.2f}".format(r), font=num(150, "Bold"), fill=INK, anchor="ls")
    bar_x = PAD + 2
    img.paste(gradient((u(150), u(8)), stops if len(stops) > 1 else (stops[0], stops[0])),
              (u(bar_x), u(282)), rounded_mask((u(150), u(8)), u(4)))
    d.text((u(bar_x + 162), u(290)), tier, font=num(18, "SemiBold"), fill=MUTED, anchor="ls")

    allc = data.b30 + data.n20
    px0, py0, pw, ph = 760, 70, W - PAD - 760, 200
    d.text((u(px0), u(py0 - 12)), "单曲 Rating 分布", font=cjk(16), fill=MUTED, anchor="ls")
    if allc:
        lo = math.floor(min(c.ra for c in allc) * 4) / 4
        hi = math.ceil(max(c.ra for c in allc) * 4) / 4 + 0.25
        bins = max(int(round((hi - lo) / 0.25)), 1)
        cnt30 = [0] * bins
        cnt20 = [0] * bins
        for c in data.b30:
            cnt30[min(int((c.ra - lo) / 0.25), bins - 1)] += 1
        for c in data.n20:
            cnt20[min(int((c.ra - lo) / 0.25), bins - 1)] += 1
        mx = max(a + b for a, b in zip(cnt30, cnt20)) or 1
        bw = pw / bins
        for i in range(bins):
            bx = px0 + i * bw
            h30 = (ph - 40) * cnt30[i] / mx
            h20 = (ph - 40) * cnt20[i] / mx
            base = py0 + ph - 28
            if h30:
                d.rounded_rectangle([u(bx + 3), u(base - h30), u(bx + bw - 3), u(base)], u(3), fill=INK)
            if h20:
                d.rounded_rectangle([u(bx + 3), u(base - h30 - h20 - (2 if h30 else 0)), u(bx + bw - 3),
                                     u(base - h30 - (2 if h30 else 0))], u(3), fill="#c9a24a")
            if i % 2 == 0:
                d.text((u(bx + bw / 2), u(base + 20)), "{:.2f}".format(lo + i * 0.25), font=num(15, "Medium"),
                       fill=MUTED, anchor="ms")
        d.line([u(px0), u(py0 + ph - 28), u(px0 + pw), u(py0 + ph - 28)], fill=hexa("#cfc9bb"), width=u(1))
    lx = px0
    for label, colr in (("B30 {:.2f}".format(B50.avg(data.b30)), INK),
                        ("N20 {}".format("{:.2f}".format(B50.avg(data.n20)) if data.n20 else "—"), "#c9a24a")):
        d.rounded_rectangle([u(lx), u(py0 + ph + 4), u(lx + 12), u(py0 + ph + 16)], u(3), fill=colr)
        d.text((u(lx + 18), u(py0 + ph + 16)), label, font=num(19, "SemiBold"), fill=INK, anchor="ls")
        lx += 130
    d.text((u(W - PAD), u(py0 + ph + 16)), "AJ {}   FC {}   SSS+ {}".format(
        sum(1 for c in allc if c.fc_label in ("AJ", "AJC")), sum(1 for c in allc if c.fc_label),
        sum(1 for c in allc if c.rank == "SSS+")), font=num(19, "SemiBold"), fill=MUTED, anchor="rs")

    y = HEAD
    for title, sub, cs in (("BEST 30", "旧曲", data.b30),
                           ("NEW 20", "新曲" + (" · " + data.n20_note if data.n20_note else ""), data.n20)):
        d.line([u(PAD), u(y + 22), u(W - PAD), u(y + 22)], fill=hexa("#d8d2c4"), width=u(1))
        d.text((u(PAD), u(y + 58)), title, font=num(32, "Bold"), fill=INK, anchor="ls")
        tx = PAD + d.textlength(title, font=num(32, "Bold")) / SCALE + 12
        d.text((u(tx), u(y + 56)), sub, font=cjk(17), fill=MUTED, anchor="ls")
        if cs:
            d.text((u(W - PAD), u(y + 56)), "平均 {:.2f}   底分 {:.2f}".format(B50.avg(cs), cs[-1].ra),
                   font=cjk(17), fill=MUTED, anchor="rs")
        y += SEC
        if not cs:
            d.text((u(PAD), u(y + 30)), "暂无成绩", font=cjk(18), fill=MUTED, anchor="ls")
            y += EMPTY
            continue
        for i, c in enumerate(cs):
            cx = PAD + (i % COLS) * (CARD_W + GAP)
            cy = y + (i // COLS) * (CH + GAP)
            _paper_card(img, cx, cy, CH, i + 1, c, INK, MUTED)
        y += math.ceil(len(cs) / COLS) * (CH + GAP)
    _footer(ImageDraw.Draw(img, "RGBA"), data, H, MUTED)
    return img


def _paper_card(img, x: int, y: int, CH: int, idx: int, c: Chart, INK: str, MUTED: str) -> None:
    shadow(img, (u(x), u(y), u(x + CARD_W), u(y + CH)), u(12), u(7), (60, 45, 20, 38), (0, u(3)))
    d = ImageDraw.Draw(img, "RGBA")
    d.rounded_rectangle([u(x), u(y), u(x + CARD_W), u(y + CH)], u(12), fill="#fffdf8")
    col = DIFF_COLOR[c.level_index % 6]
    js = 102
    jx, jy = x + 13, y + (CH - js) // 2
    paste_rounded(img, load_jacket(c, u(js)), (u(jx), u(jy)), u(8))
    tx = jx + js + 14
    tw = x + CARD_W - 14 - tx
    d.text((u(x + CARD_W - 12), u(y + 30)), "#{}".format(idx), font=num(18, "SemiBold"), fill="#bdb6a6",
           anchor="rs")
    d.text((u(tx), u(y + 32)), fit(d, c.title, cjk(17, True, jp=True), tw - 34),
           font=cjk(17, True, jp=True), fill=INK, anchor="ls")
    d.rounded_rectangle([u(tx), u(y + 44), u(tx + 5), u(y + 62)], u(2), fill=col)
    d.text((u(tx + 11), u(y + 60)), "{} {:.1f}".format(DIFF_SHORT[c.level_index], c.ds),
           font=num(19, "SemiBold"), fill=INK, anchor="ls")
    rk = c.rank + (" · " + c.fc_label if c.fc_label else "")
    d.text((u(x + CARD_W - 12), u(y + 60)), rk, font=num(19, "SemiBold"), fill=MUTED, anchor="rs")
    d.line([u(tx), u(y + 74), u(x + CARD_W - 12), u(y + 74)], fill=hexa("#ece6d8"), width=u(1))
    d.text((u(tx), u(y + CH - 18)), "{:,}".format(c.score), font=num(25, "Medium"), fill=MUTED,
           anchor="ls")
    d.text((u(x + CARD_W - 12), u(y + CH - 15)), "{:.2f}".format(c.ra), font=num(40, "Bold"),
           fill=INK, anchor="rs")


def _footer(d: ImageDraw.ImageDraw, data: B50, H: int, color: str) -> None:
    parts = ["sanabot", "数据：" + data.source, "曲绘：" + data.jacket_source]
    if data.updated:
        parts.append(data.updated)
    d.text((u(PAD), u(H - 26)), "  ·  ".join(parts), font=cjk(15), fill=color, anchor="ls")
    if data.note:
        d.text((u(W - PAD), u(H - 26)), data.note, font=cjk(15), fill=color, anchor="rs")


# ---- 多主题入口 ---------------------------------------------------------- #
from b50_themes import DEFAULT_THEME, THEMES, render_themed, resolve_theme  # noqa: E402


def render_b50(path: Union[str, Path], data: B50, fmt: str = "JPEG",
               theme: str = DEFAULT_THEME) -> Path:
    """画 B50 分表。默认 aurora（极光琉璃），支持 aurora/crystal/pop/pixel/washi/paper。"""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tid = resolve_theme(theme) or DEFAULT_THEME
    if tid == "paper":
        big = _paper(data)
    else:
        big = render_themed(tid, data)
    img = big.resize((big.width // SCALE, big.height // SCALE), Image.LANCZOS).convert("RGB")
    if fmt.upper() == "JPEG":
        img.save(out, "JPEG", quality=92, optimize=True, progressive=True)
    else:
        img.save(out, "PNG", optimize=True)
    _fcache.clear()
    return out
