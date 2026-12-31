#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中二节奏 B50 群聊大字号多主题纯 Pillow 渲染引擎。

包含 5 套群聊超大字号皮肤：
  - aurora  : 极光琉璃（冷白极光柔光 × 双层投影玻璃卡 × 平滑面积图）
  - crystal : 冰晶毛玻璃（散景棱镜 × 物理高斯磨砂折射 × 亮白倒角）
  - pop     : 东京波普（奶油黄网点 × 粗黑描边 × 硬核偏移阴影）
  - pixel   : 复古 8-Bit（CRT 扫描线 × 双线像素框 × 方块堆叠分布图）
  - washi   : 京都墨韵（宣纸月白 × 蓝染深靛 × 朱砂方印章）
"""

from __future__ import annotations

import math
from collections import OrderedDict
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFilter

import b50_image as core

DEFAULT_THEME = "aurora"

# 有序主题元数据：(显示名, 一句话简介)
THEMES: "OrderedDict[str, Tuple[str, str]]" = OrderedDict([
    ("aurora", ("极光琉璃", "冷白极光漫射 × 双层投影卡 × 面积曲线")),
    ("crystal", ("冰晶毛玻璃", "散景棱镜光带 × 物理磨砂折射 × 亮白边")),
    ("pop", ("东京波普", "半调漫画网点 × 粗黑描边 × 硬偏移阴影")),
    ("pixel", ("复古 8-Bit", "CRT 扫描线 × 像素双框 × 方块分布图")),
    ("washi", ("京都墨韵", "宣纸月白 × 蓝染深靛 × 朱砂方印章")),
    ("paper", ("白昼经典", "原版暖米纸感紧凑布局")),
])

_ALIASES: Dict[str, str] = {
    "aurora": "aurora", "1": "aurora", "极光": "aurora", "极光琉璃": "aurora", "极光玻璃": "aurora",
    "crystal": "crystal", "2": "crystal", "冰晶": "crystal", "毛玻璃": "crystal", "冰晶毛玻璃": "crystal", "玻璃": "crystal",
    "pop": "pop", "3": "pop", "波普": "pop", "东京波普": "pop", "漫画": "pop",
    "pixel": "pixel", "4": "pixel", "8bit": "pixel", "8-bit": "pixel", "像素": "pixel", "复古": "pixel", "复古点阵": "pixel",
    "washi": "washi", "5": "washi", "墨韵": "washi", "京都墨韵": "washi", "京都": "washi", "和风": "washi",
    "paper": "paper", "0": "paper", "白昼": "paper", "白昼经典": "paper", "经典": "paper", "原版": "paper", "默认": DEFAULT_THEME,
}


def resolve_theme(raw: str) -> Optional[str]:
    key = (raw or "").strip().lower()
    if not key:
        return None
    return _ALIASES.get(key)


# ---- 通用排印与图形工具 -------------------------------------------------- #
u = core.u
hexa = core.hexa
cjk = core.cjk
num = core.num
fit = core.fit
font_opt = core.font_opt
gradient = core.gradient
rounded_mask = core.rounded_mask
load_jacket = core.load_jacket
paste_rounded = core.paste_rounded
shadow = core.shadow

W = 1800
PAD = 28
COLS = 5
TIERS_NEXT: Tuple[Tuple[float, str, str], ...] = (
    (17.0, "KIWAMI", "极"),
    (16.0, "RAINBOW", "虹"),
    (15.25, "PLATINUM", "白金"),
    (14.5, "GOLD", "黄金"),
    (13.25, "SILVER", "白银"),
    (12.0, "COPPER", "赤铜"),
    (10.0, "PURPLE", "紫"),
    (7.0, "RED", "红"),
    (4.0, "ORANGE", "橙"),
    (0.0, "GREEN", "绿"),
)


def _tier_detail(rating: float) -> Tuple[str, str, Optional[Tuple[float, str]]]:
    for i, (m, name, cn) in enumerate(TIERS_NEXT):
        if rating >= m:
            nxt = (TIERS_NEXT[i - 1][0], TIERS_NEXT[i - 1][1]) if i > 0 else None
            return name, cn, nxt
    return "GREEN", "绿", (4.0, "ORANGE")


def _empty_text(is_n20: bool) -> Tuple[str, str]:
    """某一段没有成绩时的提示和右侧计数。"""
    return ("暂无当前版本新曲成绩", "0 / 20") if is_n20 else ("暂无旧曲成绩", "0 / 30")


def _calc_bins(b30: Sequence[core.Chart], n20: Sequence[core.Chart]) -> List[Tuple[float, int, int]]:
    allc = list(b30) + list(n20)
    if not allc:
        return []
    lo = math.floor(min(c.ra for c in allc) * 4) / 4
    hi = math.floor(max(c.ra for c in allc) * 4) / 4 + 0.25
    if hi - lo < 1.5:
        lo = max(0.0, hi - 1.5)
    nb = max(4, min(20, round((hi - lo) / 0.25)))
    lo = hi - nb * 0.25
    c30, c20 = [0] * nb, [0] * nb
    for c in b30:
        i = max(0, min(nb - 1, math.floor((c.ra - lo) / 0.25 + 1e-9)))
        c30[i] += 1
    for c in n20:
        i = max(0, min(nb - 1, math.floor((c.ra - lo) / 0.25 + 1e-9)))
        c20[i] += 1
    return [(lo + i * 0.25, c30[i], c20[i]) for i in range(nb)]


def _wrap2(d: ImageDraw.ImageDraw, text: str, font, limit_dp: float) -> List[str]:
    """把曲名按字符宽拆为最多 2 行，超出第 2 行末尾加省略号。"""
    lim = u(limit_dp)
    if d.textlength(text, font=font) <= lim:
        return [text]
    line1 = ""
    rest_idx = 0
    for idx, ch in enumerate(text):
        if d.textlength(line1 + ch, font=font) <= lim:
            line1 += ch
            rest_idx = idx + 1
        else:
            break
    if not line1:
        line1 = text[:1]
        rest_idx = 1
    rem = text[rest_idx:].lstrip()
    if not rem:
        return [line1]
    if d.textlength(rem, font=font) <= lim:
        return [line1, rem]
    ell = "…"
    line2 = rem
    while line2 and d.textlength(line2 + ell, font=font) > lim:
        line2 = line2[:-1]
    return [line1, (line2 + ell) if line2 else ell]


def _radial_orb(radius_px: int, color_hex: str, peak_alpha: int) -> Image.Image:
    """生成平滑径向光球 RGBA（先算小图再放大，速度极快）。"""
    sz = 128
    half = (sz - 1) / 2.0
    rgb = hexa(color_hex)[:3]
    im = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
    px = im.load()
    for y in range(sz):
        dy = (y - half) / half
        for x in range(sz):
            dx = (x - half) / half
            dist = math.sqrt(dx * dx + dy * dy)
            if dist < 1.0:
                w = (1.0 - dist) ** 2.1
                px[x, y] = (rgb[0], rgb[1], rgb[2], int(peak_alpha * w))
    return im.resize((radius_px * 2, radius_px * 2), Image.BILINEAR)


def _draw_gradient_text(canvas: Image.Image, xy_ls: Tuple[int, int], text: str,
                        font, stops: Sequence[str]) -> None:
    """使用水平渐变绘制大字号文字（xy_ls 为左下基线对齐）。"""
    tmp = ImageDraw.Draw(canvas, "RGBA")
    bbox = tmp.textbbox(xy_ls, text, font=font, anchor="ls")
    pad = u(4)
    x0, y0, x1, y1 = bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad
    gw, gh = max(2, x1 - x0), max(2, y1 - y0)
    mask = Image.new("L", (gw, gh), 0)
    md = ImageDraw.Draw(mask)
    md.text((xy_ls[0] - x0, xy_ls[1] - y0), text, font=font, fill=255, anchor="ls")
    grad = gradient((gw, gh), stops, horizontal=True)
    canvas.paste(grad, (x0, y0), mask)


def _draw_pill(d: ImageDraw.ImageDraw, x: int, y_mid: int, text: str, font,
               bg: str, fg: str = "#ffffff", px: float = 9, py: float = 4,
               radius: float = 99, border: Optional[str] = None,
               border_w: float = 1.5, alpha: int = 255) -> int:
    """从左侧 x 起绘制居中圆角胶囊，返回占据宽度（逻辑 dp）。"""
    tw = d.textlength(text, font=font) / core.SCALE
    bw = tw + px * 2
    bh = (font.size / core.SCALE) * 0.92 + py * 2
    box = [u(x), u(y_mid - bh / 2), u(x + bw), u(y_mid + bh / 2)]
    d.rounded_rectangle(box, u(min(radius, bh / 2)), fill=hexa(bg, alpha),
                        outline=hexa(border) if border else None,
                        width=u(border_w) if border else 0)
    d.text((u(x + bw / 2), u(y_mid)), text, font=font, fill=hexa(fg), anchor="mm")
    return int(round(bw))


def _draw_pill_right(d: ImageDraw.ImageDraw, x_right: int, y_mid: int, text: str, font,
                     bg: str, fg: str = "#ffffff", px: float = 8, py: float = 4,
                     radius: float = 99, border: Optional[str] = None,
                     border_w: float = 1.5, alpha: int = 255) -> int:
    """从右侧 x_right 向左绘制圆角胶囊，返回占据宽度（逻辑 dp）。"""
    tw = d.textlength(text, font=font) / core.SCALE
    bw = tw + px * 2
    bh = (font.size / core.SCALE) * 0.92 + py * 2
    x0 = x_right - bw
    box = [u(x0), u(y_mid - bh / 2), u(x_right), u(y_mid + bh / 2)]
    d.rounded_rectangle(box, u(min(radius, bh / 2)), fill=hexa(bg, alpha),
                        outline=hexa(border) if border else None,
                        width=u(border_w) if border else 0)
    d.text((u(x0 + bw / 2), u(y_mid)), text, font=font, fill=hexa(fg), anchor="mm")
    return int(round(bw))


def _draw_card_upper(img: Image.Image, d: ImageDraw.ImageDraw, x: float, y: float, cw: float,
                     idx: int, c: core.Chart, *,
                     j_radius: float, idx_bg: str, idx_fg: str, idx_border: Optional[str],
                     title_col: str, pill_radius: float,
                     rank_styles: Dict[str, Tuple[str, str, Optional[str]]],
                     fc_styles: Dict[str, Tuple[str, str]],
                     pill_border: Optional[str] = None,
                     j_frame_bg: Optional[str] = None, j_frame_border: Optional[str] = None) -> None:
    """绘制所有 5 套皮肤共用的上区：86px 曲绘 + 左上序号标 + 右侧 2 行曲名 + 难度/评级/FC 胶囊。"""
    js = 86
    jx, jy = x + 12, y + 10
    if j_frame_bg:
        d.rectangle([u(jx - 2), u(jy - 2), u(jx + js + 2), u(jy + js + 2)],
                    fill=hexa(j_frame_bg), outline=hexa(j_frame_border or "#cccccc"), width=u(1))
    j_im = load_jacket(c, u(js))
    if j_radius > 0:
        paste_rounded(img, j_im, (u(jx), u(jy)), u(j_radius))
        if idx_border:
            d.rounded_rectangle([u(jx), u(jy), u(jx + js), u(jy + js)], u(j_radius),
                                outline=hexa(idx_border, 160), width=u(1))
    else:
        img.paste(j_im, (u(jx), u(jy)))
        if idx_border:
            d.rectangle([u(jx), u(jy), u(jx + js), u(jy + js)], outline=hexa(idx_border), width=u(2))

    # 序号角标
    idx_txt = f"#{idx:02d}"
    f_idx = font_opt("BarlowCondensed-Bold.ttf", 16.5)
    iw = d.textlength(idx_txt, font=f_idx) / core.SCALE + 11
    ih = 22
    if j_radius > 0:
        d.rounded_rectangle([u(jx + 2), u(jy + 2), u(jx + 2 + iw), u(jy + 2 + ih)], u(6),
                            fill=hexa(idx_bg, 218))
        d.text((u(jx + 2 + iw / 2), u(jy + 2 + ih / 2)), idx_txt, font=f_idx, fill=hexa(idx_fg), anchor="mm")
    else:
        d.rectangle([u(jx), u(jy), u(jx + iw), u(jy + ih)], fill=hexa(idx_bg),
                    outline=hexa(idx_fg if idx_bg != "#ffd60a" else "#111111"), width=u(1.5))
        d.text((u(jx + iw / 2), u(jy + ih / 2)), idx_txt, font=f_idx, fill=hexa(idx_fg), anchor="mm")

    # 右侧曲名（最多 2 行）
    tx = jx + js + 11
    tw = (x + cw - 12) - tx
    f_title = cjk(19.5, True, jp=True)
    lines = _wrap2(d, c.title, f_title, tw)
    for li, line in enumerate(lines):
        d.text((u(tx), u(jy + 1 + li * 23)), line, font=f_title, fill=hexa(title_col), anchor="la")

    # 难度胶囊 + 评级 + FC/AJ
    py_mid = jy + 71
    f_diff = num(18.5, "Bold")
    dcol = core.DIFF_COLOR[c.level_index % 6]
    _draw_pill(d, int(round(tx)), py_mid, f"{core.DIFF_SHORT[c.level_index]} {c.ds:.1f}",
               f_diff, dcol, "#ffffff", px=8, py=3.5, radius=pill_radius,
               border=pill_border, border_w=1.5)

    rx = int(round(x + cw - 12))
    f_badge = num(17.5, "Bold")
    if c.fc_label:
        fc_bg, fc_fg = fc_styles.get(c.fc, ("#0d9488", "#ffffff"))
        w_fc = _draw_pill_right(d, rx, py_mid, c.fc_label, f_badge, fc_bg, fc_fg,
                                px=7, py=3.5, radius=pill_radius,
                                border=pill_border, border_w=1.5)
        rx -= w_fc + 5

    rk = c.rank
    rk_bg, rk_fg, rk_bd = rank_styles.get(rk, rank_styles.get("OTHER", ("#f1f5f9", "#475569", None)))
    _draw_pill_right(d, rx, py_mid, rk, f_badge, rk_bg, rk_fg,
                     px=7, py=3.5, radius=pill_radius,
                     border=rk_bd or pill_border, border_w=1.5)


def _draw_area_chart(img: Image.Image, bins: List[Tuple[float, int, int]],
                     px0: float, py0: float, pw: float, ph: float,
                     b30_col: str, n20_col: str, text_col: str, grid_col: str) -> None:
    """绘制平滑多边形面积曲线分布图（用于 aurora 与 crystal）。"""
    if not bins:
        return
    d = ImageDraw.Draw(img, "RGBA")
    pad_l, pad_r, pad_t, pad_b = 22, 18, 28, 28
    gx0, gx1 = px0 + pad_l, px0 + pw - pad_r
    gy0, gy1 = py0 + pad_t, py0 + ph - pad_b
    plot_w, plot_h = gx1 - gx0, gy1 - gy0
    mx = max(1, max(a + b for _, a, b in bins))
    n = len(bins)
    step = plot_w / max(1, n - 1)

    for g in (1, 2, 3):
        yy = gy0 + plot_h * (3 - g) / 3
        d.line([u(gx0), u(yy), u(gx1), u(yy)], fill=hexa(grid_col, 42), width=u(1))

    pts_tot = [(gx0 + i * step, gy1 - ((c30 + c20) / mx) * plot_h, c30 + c20, val)
               for i, (val, c30, c20) in enumerate(bins)]
    pts_b30 = [(gx0 + i * step, gy1 - (c30 / mx) * plot_h)
               for i, (_, c30, _) in enumerate(bins)]

    def interp_cosine(pts: Sequence[Tuple[float, float]]) -> List[Tuple[float, float]]:
        out: List[Tuple[float, float]] = []
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            for s in range(10):
                t = s / 10.0
                mu = (1.0 - math.cos(t * math.pi)) * 0.5
                out.append((x0 + (x1 - x0) * t, y0 * (1.0 - mu) + y1 * mu))
        out.append(pts[-1])
        return out

    s_tot = interp_cosine([(p[0], p[1]) for p in pts_tot])
    s_b30 = interp_cosine(pts_b30)

    poly_tot = [(u(x), u(y)) for x, y in s_tot] + [(u(s_tot[-1][0]), u(gy1)), (u(s_tot[0][0]), u(gy1))]
    poly_b30 = [(u(x), u(y)) for x, y in s_b30] + [(u(s_b30[-1][0]), u(gy1)), (u(s_b30[0][0]), u(gy1))]
    d.polygon(poly_tot, fill=hexa(n20_col, 42))
    d.polygon(poly_b30, fill=hexa(b30_col, 58))

    d.line([(u(x), u(y)) for x, y in s_tot], fill=hexa(n20_col, 235), width=u(2.5))
    d.line([(u(x), u(y)) for x, y in s_b30], fill=hexa(b30_col, 235), width=u(2.5))

    f_val = font_opt("JetBrainsMono-Bold.ttf", 14.5, "BarlowCondensed-Bold.ttf", 16)
    f_ax = font_opt("JetBrainsMono-Bold.ttf", 13.5, "BarlowCondensed-SemiBold.ttf", 15)
    for i, (cx, cy, tot, val) in enumerate(pts_tot):
        if tot > 0:
            r = 4.2
            d.ellipse([u(cx - r), u(cy - r), u(cx + r), u(cy + r)],
                      fill="#ffffff", outline=hexa(n20_col), width=u(2.2))
            d.text((u(cx), u(cy - 8)), str(tot), font=f_val, fill=hexa(text_col), anchor="ms")
        if i % 2 == 0 or n <= 8:
            d.text((u(cx), u(gy1 + 21)), f"{val:.2f}", font=f_ax, fill=hexa(text_col), anchor="ms")


def _draw_bar_chart(d: ImageDraw.ImageDraw, bins: List[Tuple[float, int, int]],
                    px0: float, py0: float, pw: float, ph: float,
                    b30_col: str, n20_col: str, text_col: str, grid_col: str,
                    axis_col: str, val_col: str, rx: float = 2.0,
                    stroke: Optional[str] = None, stroke_w: float = 1.6,
                    font_name: str = "JetBrainsMono-Bold.ttf") -> None:
    if not bins:
        return
    pad_l, pad_r, pad_t, pad_b = 20, 14, 28, 28
    gx0, gx1 = px0 + pad_l, px0 + pw - pad_r
    gy0, gy1 = py0 + pad_t, py0 + ph - pad_b
    plot_w, plot_h = gx1 - gx0, gy1 - gy0
    mx = max(1, max(a + b for _, a, b in bins))
    n = len(bins)
    step = plot_w / n
    bw = min(42.0, step * 0.62)

    for g in (1, 2, 3):
        yy = gy0 + plot_h * (3 - g) / 3
        d.line([u(gx0), u(yy), u(gx1), u(yy)], fill=hexa(grid_col, 48), width=u(1))
    d.line([u(gx0), u(gy1), u(gx1), u(gy1)], fill=hexa(axis_col), width=u(1.5))

    f_val = font_opt(font_name, 14.5, "BarlowCondensed-Bold.ttf", 16)
    f_ax = font_opt(font_name, 13.5, "BarlowCondensed-SemiBold.ttf", 15)
    for i, (val, c30, c20) in enumerate(bins):
        bx0 = gx0 + i * step + (step - bw) / 2
        bx1 = bx0 + bw
        h30 = (c30 / mx) * plot_h
        h20 = (c20 / mx) * plot_h
        if c30 > 0:
            y30 = gy1 - max(2.0, h30)
            if rx > 0:
                d.rounded_rectangle([u(bx0), u(y30), u(bx1), u(gy1)], u(rx), fill=hexa(b30_col),
                                    outline=hexa(stroke) if stroke else None,
                                    width=u(stroke_w) if stroke else 0)
            else:
                d.rectangle([u(bx0), u(y30), u(bx1), u(gy1)], fill=hexa(b30_col),
                            outline=hexa(stroke) if stroke else None,
                            width=u(stroke_w) if stroke else 0)
        if c20 > 0:
            gap = 1.5 if (c30 > 0 and not stroke) else 0.0
            y20_bot = gy1 - h30 - gap
            y20_top = y20_bot - max(2.0, h20)
            if rx > 0:
                d.rounded_rectangle([u(bx0), u(y20_top), u(bx1), u(y20_bot)], u(rx), fill=hexa(n20_col),
                                    outline=hexa(stroke) if stroke else None,
                                    width=u(stroke_w) if stroke else 0)
            else:
                d.rectangle([u(bx0), u(y20_top), u(bx1), u(y20_bot)], fill=hexa(n20_col),
                            outline=hexa(stroke) if stroke else None,
                            width=u(stroke_w) if stroke else 0)
        tot = c30 + c20
        if tot > 0:
            top_y = gy1 - h30 - h20 - (2.0 if c30 > 0 and c20 > 0 else 0.0)
            d.text((u(bx0 + bw / 2), u(top_y - 5)), str(tot), font=f_val, fill=hexa(val_col), anchor="ms")
        if i % 2 == 0 or n <= 8:
            d.text((u(bx0 + bw / 2), u(gy1 + 21)), f"{val:.2f}", font=f_ax, fill=hexa(text_col), anchor="ms")


# ======================================================================== #
#  1. aurora — 极光琉璃                                                      #
# ======================================================================== #
def _render_aurora(data: core.B50) -> Image.Image:
    GAP = 12
    CARD_W = (W - 2 * PAD - (COLS - 1) * GAP) // COLS
    HEAD_H, SEC, CH, EMPTY = 304, 62, 150, 74
    top_y = 28

    def sec_h(cs: Sequence[core.Chart]) -> int:
        return math.ceil(len(cs) / COLS) * (CH + GAP) if cs else EMPTY

    H = top_y + HEAD_H + 22 + SEC + sec_h(data.b30) + SEC + sec_h(data.n20) + 64
    img = Image.new("RGBA", (u(W), u(H)), hexa("#f2f6fc"))

    # 4 组极光柔光球
    for cx, cy, r, col, a in (
        (220, 180, 560, "#38bdf8", 110),
        (1580, 210, 560, "#f472b6", 96),
        (920, int(H * 0.48), 640, "#a78bfa", 56),
        (320, int(H * 0.88), 540, "#2dd4bf", 76),
    ):
        orb = _radial_orb(u(r), col, a)
        img.alpha_composite(orb, (u(cx - r), u(cy - r)))

    # 顶部 Header 玻璃主舱
    hx0, hy0, hx1, hy1 = PAD, top_y, W - PAD, top_y + HEAD_H
    shadow(img, (u(hx0), u(hy0), u(hx1), u(hy1)), u(22), u(16), (59, 130, 246, 36), (0, u(10)))
    d = ImageDraw.Draw(img, "RGBA")
    d.rounded_rectangle([u(hx0), u(hy0), u(hx1), u(hy1)], u(22),
                        fill=(255, 255, 255, 206), outline=(255, 255, 255, 245), width=u(1.5))

    # 左侧玩家与超大渐变总 Rating
    src_tag = f"AURORA GLASS · CHUNITHM VERSE · {data.source}"
    _draw_pill(d, hx0 + 30, hy0 + 38, src_tag, cjk(14.5, True),
               "#e0f2fe", "#0284c7", px=14, py=5, radius=99)
    d.text((u(hx0 + 30), u(hy0 + 114)), fit(d, data.name, cjk(54, True, jp=True), 640),
           font=cjk(54, True, jp=True), fill="#0f172a", anchor="ls")

    r_val = data.rating
    t_name, _, nxt = _tier_detail(r_val)
    _draw_gradient_text(img, (u(hx0 + 26), u(hy0 + 272)), f"{r_val:.2f}",
                        num(158, "Bold"), ("#0f172a", "#0284c7", "#db2777"))

    tx_tier = hx0 + 340
    _draw_pill(d, tx_tier, hy0 + 218, t_name, font_opt("Outfit-Bold.ttf", 18.5),
               "#ec4899", "#ffffff", px=16, py=5, radius=99)
    nxt_txt = f"距 {nxt[1]} {nxt[0]:.2f} 还差 {nxt[0] - r_val:.2f}" if nxt else "已达最高段位"
    d.text((u(tx_tier), u(hy0 + 266)), nxt_txt, font=cjk(17, True), fill="#334155", anchor="ls")

    # 右侧分布图舱
    rx0, ry0, rx1, ry1 = hx0 + 720, hy0 + 18, hx1 - 24, hy1 - 18
    d.rounded_rectangle([u(rx0), u(ry0), u(rx1), u(ry1)], u(16),
                        fill=(255, 255, 255, 165), outline=(255, 255, 255, 235), width=u(1))
    d.text((u(rx0 + 18), u(ry0 + 26)), "单曲 Rating 分布（平滑曲线）", font=cjk(16.5, True), fill="#1e293b", anchor="ls")
    d.rounded_rectangle([u(rx1 - 150), u(ry0 + 14), u(rx1 - 139), u(ry0 + 25)], u(5), fill="#0ea5e9")
    d.text((u(rx1 - 132), u(ry0 + 26)), "B30", font=num(16, "Bold"), fill="#475569", anchor="ls")
    d.rounded_rectangle([u(rx1 - 80), u(ry0 + 14), u(rx1 - 69), u(ry0 + 25)], u(5), fill="#ec4899")
    d.text((u(rx1 - 62), u(ry0 + 26)), "N20", font=num(16, "Bold"), fill="#475569", anchor="ls")

    bins = _calc_bins(data.b30, data.n20)
    _draw_area_chart(img, bins, rx0 + 8, ry0 + 30, rx1 - rx0 - 16, 162,
                     "#0ea5e9", "#ec4899", "#334155", "#0f172a")
    d = ImageDraw.Draw(img, "RGBA")

    # 4 格统计条
    allc = data.b30 + data.n20
    st_w = (rx1 - rx0 - 36 - 30) // 4
    st_y = ry1 - 54
    stats_items = (
        ("B30 均分", f"{core.B50.avg(data.b30):.2f}"),
        ("N20 均分", f"{core.B50.avg(data.n20):.2f}" if data.n20 else "—"),
        ("SSS+", str(sum(1 for c in allc if c.rank == "SSS+"))),
        ("AJ / FC", "{} / {}".format(sum(1 for c in allc if c.fc_label in ("AJ", "AJC")),
                                     sum(1 for c in allc if c.fc_label))),
    )
    for idx_s, (sl, sv) in enumerate(stats_items):
        sx = rx0 + 18 + idx_s * (st_w + 10)
        d.rounded_rectangle([u(sx), u(st_y), u(sx + st_w), u(st_y + 42)], u(10),
                            fill=(255, 255, 255, 215), outline=(226, 232, 240, 245), width=u(1))
        d.text((u(sx + 12), u(st_y + 27)), sl, font=cjk(15.5, True), fill="#475569", anchor="ls")
        d.text((u(sx + st_w - 12), u(st_y + 32)), sv, font=num(33, "Bold"), fill="#0f172a", anchor="rs")

    rk_styles = {
        "SSS+": ("#fef3c7", "#92400e", None),
        "SSS": ("#fffbeb", "#b45309", None),
        "SS+": ("#e0f2fe", "#0369a1", None),
        "SS": ("#e0f2fe", "#0369a1", None),
        "OTHER": ("#f1f5f9", "#475569", None),
    }
    fc_styles = {
        "fullcombo": ("#0d9488", "#ffffff"),
        "alljustice": ("#ec4899", "#ffffff"),
        "alljusticecritical": ("#7c3aed", "#ffffff"),
    }

    y = hy1 + 22
    for title, sub, is_n20, cs in (
        ("BEST 30", "旧曲", False, data.b30),
        ("NEW 20", "新曲" + (" · " + data.n20_note if data.n20_note else ""), True, data.n20),
    ):
        d.text((u(PAD), u(y + 46)), title, font=num(48, "Bold"), fill="#0f172a", anchor="ls")
        tw_t = d.textlength(title, font=num(48, "Bold")) / core.SCALE
        chip_w = _draw_pill(d, int(round(PAD + tw_t + 14)), y + 29, sub, cjk(17, True),
                            "#fce7f3" if is_n20 else "#e0f2fe",
                            "#be185d" if is_n20 else "#0369a1", px=14, py=5, radius=99)
        line_x0 = PAD + tw_t + 14 + chip_w + 14
        if cs:
            st_txt = f"平均 {core.B50.avg(cs):.2f} · 最高 {max(c.ra for c in cs):.2f} · 底分 {min(c.ra for c in cs):.2f}"
            sw = _draw_pill_right(d, W - PAD, y + 29, st_txt, cjk(18, True),
                                  "#ffffff", "#1e293b", px=16, py=5, radius=99, alpha=210)
            line_x1 = W - PAD - sw - 14
        else:
            line_x1 = W - PAD
        if line_x1 > line_x0:
            d.line([u(line_x0), u(y + 29), u(line_x1), u(y + 29)], fill=(148, 163, 184, 95), width=u(1.5))
        y += SEC
        if not cs:
            d.rounded_rectangle([u(PAD), u(y), u(W - PAD), u(y + 62)], u(14),
                                fill=(255, 255, 255, 175), outline=(148, 163, 184, 150), width=u(1.5))
            d.text((u(PAD + 22), u(y + 39)), _empty_text(is_n20)[0], font=cjk(18, True), fill="#475569", anchor="ls")
            d.text((u(W - PAD - 22), u(y + 39)), _empty_text(is_n20)[1], font=num(22, "Bold"), fill="#64748b", anchor="rs")
            y += EMPTY
            continue
        for i, c in enumerate(cs):
            cx = PAD + (i % COLS) * (CARD_W + GAP)
            cy = y + (i // COLS) * (CH + GAP)
            hl = c.rank == "SSS+" or c.fc_label in ("AJ", "AJC")
            # 双层柔和投影：冷蓝环境影 + 深色接触影
            shadow(img, (u(cx), u(cy), u(cx + CARD_W), u(cy + CH)), u(16), u(10),
                   (180, 105, 14, 46) if hl else (59, 130, 246, 36), (0, u(7)))
            shadow(img, (u(cx), u(cy), u(cx + CARD_W), u(cy + CH)), u(16), u(4),
                   (15, 23, 42, 34), (0, u(3)))
            d = ImageDraw.Draw(img, "RGBA")
            fill_c = (255, 250, 235, 230) if hl else (255, 255, 255, 212)
            out_c = (245, 158, 11, 185) if hl else (255, 255, 255, 245)
            d.rounded_rectangle([u(cx), u(cy), u(cx + CARD_W), u(cy + CH)], u(16),
                                fill=fill_c, outline=out_c, width=u(1.5))
            _draw_card_upper(img, d, cx, cy, CARD_W, i + 1, c,
                             j_radius=10, idx_bg="#0f172a", idx_fg="#ffffff", idx_border=None,
                             title_col="#0f172a", pill_radius=99,
                             rank_styles=rk_styles, fc_styles=fc_styles)
            d.line([u(cx + 12), u(cy + 102), u(cx + CARD_W - 12), u(cy + 102)],
                   fill=(148, 163, 184, 70), width=u(1))
            d.text((u(cx + 12), u(cy + CH - 11)), f"{c.score:,}", font=num(30, "SemiBold"), fill="#334155", anchor="ls")
            d.text((u(cx + CARD_W - 12), u(cy + CH - 8)), f"{c.ra:.2f}", font=num(47, "Bold"),
                   fill="#be185d" if is_n20 else "#0f172a", anchor="rs")
        y += math.ceil(len(cs) / COLS) * (CH + GAP)

    d = ImageDraw.Draw(img, "RGBA")
    d.line([u(PAD), u(H - 52), u(W - PAD), u(H - 52)], fill=(148, 163, 184, 80), width=u(1))
    foot_l = f"sanabot · 极光琉璃 · 数据：{data.source} · 曲绘：{data.jacket_source}" + (f" · {data.updated}" if data.updated else "")
    d.text((u(PAD), u(H - 22)), foot_l, font=cjk(17, True), fill="#475569", anchor="ls")
    if data.note:
        d.text((u(W - PAD), u(H - 22)), data.note, font=cjk(17, True), fill="#475569", anchor="rs")
    return img


# ======================================================================== #
#  2. crystal — 冰晶毛玻璃（物理高斯磨砂折射）                               #
# ======================================================================== #
def _paste_frosted(base: Image.Image, blur_bg: Image.Image, box_dp: Tuple[float, float, float, float],
                   radius_dp: float, tint_rgba: Tuple[int, int, int, int],
                   border_rgba: Tuple[int, int, int, int],
                   shadow_rgba: Tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = u(box_dp[0]), u(box_dp[1]), u(box_dp[2]), u(box_dp[3])
    shadow(base, (x0, y0, x1, y1), u(radius_dp), u(10), shadow_rgba, (0, u(8)))
    cw, ch = x1 - x0, y1 - y0
    mask = rounded_mask((cw, ch), u(radius_dp))
    patch = blur_bg.crop((x0, y0, x1, y1)).convert("RGBA")
    tint = Image.new("RGBA", (cw, ch), tint_rgba)
    # 顶部强反光高光过渡
    shine = Image.new("RGBA", (cw, ch), (255, 255, 255, 0))
    sd = ImageDraw.Draw(shine)
    sd.rectangle([0, 0, cw, ch // 3], fill=(255, 255, 255, 38))
    patch = Image.alpha_composite(patch, tint)
    patch = Image.alpha_composite(patch, shine)
    base.paste(patch, (x0, y0), mask)
    d = ImageDraw.Draw(base, "RGBA")
    d.rounded_rectangle([x0, y0, x1, y1], u(radius_dp), outline=border_rgba, width=u(1.6))


def _render_crystal(data: core.B50) -> Image.Image:
    GAP = 12
    CARD_W = (W - 2 * PAD - (COLS - 1) * GAP) // COLS
    HEAD_H, SEC, CH, EMPTY = 304, 62, 150, 74
    top_y = 28

    def sec_h(cs: Sequence[core.Chart]) -> int:
        return math.ceil(len(cs) / COLS) * (CH + GAP) if cs else EMPTY

    H = top_y + HEAD_H + 22 + SEC + sec_h(data.b30) + SEC + sec_h(data.n20) + 64
    bg = gradient((u(W), u(H)), ("#dceafe", "#efe2ff", "#ffe2ec"), horizontal=True)

    # 高饱和光球 + 棱镜斜切带 + 清晰几何环（穿过卡片边缘产生真实磨砂折射）
    for cx, cy, r, col, a in (
        (230, 180, 480, "#0284c7", 150),
        (1560, 230, 500, "#f43f5e", 135),
        (920, int(H * 0.36), 520, "#14b8a6", 125),
        (300, int(H * 0.65), 480, "#a855f7", 130),
        (1460, int(H * 0.78), 520, "#f59e0b", 135),
    ):
        bg.alpha_composite(_radial_orb(u(r), col, a), (u(cx - r), u(cy - r)))

    bd = ImageDraw.Draw(bg, "RGBA")
    bd.polygon([(u(80), 0), (u(440), 0), (u(1340), u(H)), (u(980), u(H))], fill=(56, 189, 248, 72))
    bd.polygon([(u(1720), 0), (u(1800), 0), (u(740), u(H)), (u(420), u(H))], fill=(244, 114, 182, 68))
    bd.ellipse([u(1200), u(230), u(1640), u(670)], outline=(2, 132, 199, 95), width=u(22))
    bd.ellipse([u(180), u(720), u(580), u(1120)], outline=(236, 72, 153, 88), width=u(20))
    bd.ellipse([u(1050), u(H - 680), u(1510), u(H - 220)], outline=(245, 158, 11, 92), width=u(20))

    blur_bg = bg.filter(ImageFilter.GaussianBlur(radius=u(20)))
    img = bg.copy()

    hx0, hy0, hx1, hy1 = PAD, top_y, W - PAD, top_y + HEAD_H
    _paste_frosted(img, blur_bg, (hx0, hy0, hx1, hy1), 22,
                   (255, 255, 255, 128), (255, 255, 255, 228), (30, 64, 175, 36))
    d = ImageDraw.Draw(img, "RGBA")

    _draw_pill(d, hx0 + 30, hy0 + 38, f"FROSTED CRYSTAL · CHUNITHM VERSE · {data.source}",
               cjk(14.5, True),
               "#ffffff", "#0369a1", px=14, py=5, radius=99, border="#ffffff", alpha=165)
    d.text((u(hx0 + 30), u(hy0 + 114)), fit(d, data.name, cjk(54, True, jp=True), 640),
           font=cjk(54, True, jp=True), fill="#0f172a", anchor="ls")

    r_val = data.rating
    t_name, _, nxt = _tier_detail(r_val)
    d.text((u(hx0 + 26), u(hy0 + 272)), f"{r_val:.2f}", font=num(158, "Bold"), fill="#0f172a", anchor="ls")
    tx_tier = hx0 + 340
    _draw_pill(d, tx_tier, hy0 + 218, t_name, font_opt("Outfit-Bold.ttf", 18.5),
               "#ec4899", "#ffffff", px=16, py=5, radius=99)
    nxt_txt = f"距 {nxt[1]} {nxt[0]:.2f} 还差 {nxt[0] - r_val:.2f}" if nxt else "已达最高段位"
    d.text((u(tx_tier), u(hy0 + 266)), nxt_txt, font=cjk(17, True), fill="#1e293b", anchor="ls")

    rx0, ry0, rx1, ry1 = hx0 + 720, hy0 + 18, hx1 - 24, hy1 - 18
    d.rounded_rectangle([u(rx0), u(ry0), u(rx1), u(ry1)], u(16),
                        fill=(255, 255, 255, 112), outline=(255, 255, 255, 210), width=u(1.2))
    d.text((u(rx0 + 18), u(ry0 + 26)), "单曲 Rating 分布（平滑曲线）", font=cjk(16.5, True), fill="#1e293b", anchor="ls")
    d.rounded_rectangle([u(rx1 - 150), u(ry0 + 14), u(rx1 - 139), u(ry0 + 25)], u(5), fill="#0284c7")
    d.text((u(rx1 - 132), u(ry0 + 26)), "B30", font=num(16, "Bold"), fill="#1e293b", anchor="ls")
    d.rounded_rectangle([u(rx1 - 80), u(ry0 + 14), u(rx1 - 69), u(ry0 + 25)], u(5), fill="#e11d48")
    d.text((u(rx1 - 62), u(ry0 + 26)), "N20", font=num(16, "Bold"), fill="#1e293b", anchor="ls")

    bins = _calc_bins(data.b30, data.n20)
    _draw_area_chart(img, bins, rx0 + 8, ry0 + 30, rx1 - rx0 - 16, 162,
                     "#0284c7", "#e11d48", "#1e293b", "#0f172a")
    d = ImageDraw.Draw(img, "RGBA")

    allc = data.b30 + data.n20
    st_w = (rx1 - rx0 - 36 - 30) // 4
    st_y = ry1 - 54
    for idx_s, (sl, sv, sc_col) in enumerate((
        ("B30 均分", f"{core.B50.avg(data.b30):.2f}", "#0284c7"),
        ("N20 均分", f"{core.B50.avg(data.n20):.2f}" if data.n20 else "—", "#e11d48"),
        ("SSS+", str(sum(1 for c in allc if c.rank == "SSS+")), "#0f172a"),
        ("AJ / FC", "{} / {}".format(sum(1 for c in allc if c.fc_label in ("AJ", "AJC")),
                                     sum(1 for c in allc if c.fc_label)), "#0f172a"),
    )):
        sx = rx0 + 18 + idx_s * (st_w + 10)
        d.rounded_rectangle([u(sx), u(st_y), u(sx + st_w), u(st_y + 42)], u(10),
                            fill=(255, 255, 255, 165), outline=(255, 255, 255, 235), width=u(1))
        d.text((u(sx + 12), u(st_y + 27)), sl, font=cjk(15.5, True), fill="#334155", anchor="ls")
        d.text((u(sx + st_w - 12), u(st_y + 32)), sv, font=num(33, "Bold"), fill=sc_col, anchor="rs")

    rk_styles = {
        "SSS+": ("#ffffff", "#0f172a", "#0f172a"),
        "SSS": ("#ffffff", "#0f172a", "#334155"),
        "SS+": ("#ffffff", "#0f172a", "#64748b"),
        "SS": ("#ffffff", "#0f172a", "#64748b"),
        "OTHER": ("#ffffff", "#334155", "#94a3b8"),
    }
    fc_styles = {
        "fullcombo": ("#0d9488", "#ffffff"),
        "alljustice": ("#ec4899", "#ffffff"),
        "alljusticecritical": ("#7c3aed", "#ffffff"),
    }

    y = hy1 + 22
    for title, sub, is_n20, cs in (
        ("BEST 30", "旧曲", False, data.b30),
        ("NEW 20", "新曲" + (" · " + data.n20_note if data.n20_note else ""), True, data.n20),
    ):
        d.text((u(PAD), u(y + 46)), title, font=num(48, "Bold"), fill="#0f172a", anchor="ls")
        tw_t = d.textlength(title, font=num(48, "Bold")) / core.SCALE
        chip_w = _draw_pill(d, int(round(PAD + tw_t + 14)), y + 29, sub, cjk(17, True),
                            "#ffffff", "#be123c" if is_n20 else "#0369a1",
                            px=14, py=5, radius=99, border="#ffffff", alpha=165)
        line_x0 = PAD + tw_t + 14 + chip_w + 14
        if cs:
            st_txt = f"平均 {core.B50.avg(cs):.2f} · 最高 {max(c.ra for c in cs):.2f} · 底分 {min(c.ra for c in cs):.2f}"
            sw = _draw_pill_right(d, W - PAD, y + 29, st_txt, cjk(18, True),
                                  "#ffffff", "#0f172a", px=16, py=5, radius=99, border="#ffffff", alpha=160)
            line_x1 = W - PAD - sw - 14
        else:
            line_x1 = W - PAD
        if line_x1 > line_x0:
            d.line([u(line_x0), u(y + 29), u(line_x1), u(y + 29)], fill=(15, 23, 42, 42), width=u(1.5))
        y += SEC
        if not cs:
            _paste_frosted(img, blur_bg, (PAD, y, W - PAD, y + 62), 15,
                           (255, 255, 255, 130), (255, 255, 255, 230), (30, 64, 175, 22))
            d = ImageDraw.Draw(img, "RGBA")
            d.text((u(PAD + 22), u(y + 39)), _empty_text(is_n20)[0], font=cjk(18, True), fill="#334155", anchor="ls")
            d.text((u(W - PAD - 22), u(y + 39)), _empty_text(is_n20)[1], font=num(22, "Bold"), fill="#475569", anchor="rs")
            y += EMPTY
            continue
        for i, c in enumerate(cs):
            cx = PAD + (i % COLS) * (CARD_W + GAP)
            cy = y + (i // COLS) * (CH + GAP)
            hl = c.rank == "SSS+" or c.fc_label in ("AJ", "AJC")
            tint = (255, 248, 225, 138) if hl else (255, 255, 255, 118)
            bdr = (245, 158, 11, 205) if hl else (255, 255, 255, 225)
            _paste_frosted(img, blur_bg, (cx, cy, cx + CARD_W, cy + CH), 15,
                           tint, bdr, (30, 64, 175, 28))
            d = ImageDraw.Draw(img, "RGBA")
            _draw_card_upper(img, d, cx, cy, CARD_W, i + 1, c,
                             j_radius=10, idx_bg="#0f172a", idx_fg="#ffffff", idx_border="#ffffff",
                             title_col="#0f172a", pill_radius=99,
                             rank_styles=rk_styles, fc_styles=fc_styles)
            d.line([u(cx + 12), u(cy + 102), u(cx + CARD_W - 12), u(cy + 102)],
                   fill=(15, 23, 42, 42), width=u(1))
            d.text((u(cx + 12), u(cy + CH - 11)), f"{c.score:,}", font=num(30, "SemiBold"), fill="#1e293b", anchor="ls")
            d.text((u(cx + CARD_W - 12), u(cy + CH - 8)), f"{c.ra:.2f}", font=num(47, "Bold"),
                   fill="#be123c" if is_n20 else "#0f172a", anchor="rs")
        y += math.ceil(len(cs) / COLS) * (CH + GAP)

    _paste_frosted(img, blur_bg, (PAD, H - 58, W - PAD, H - 14), 12,
                   (255, 255, 255, 138), (255, 255, 255, 225), (30, 64, 175, 20))
    d = ImageDraw.Draw(img, "RGBA")
    foot_l = f"sanabot · 冰晶毛玻璃 · 数据：{data.source} · 曲绘：{data.jacket_source}" + (f" · {data.updated}" if data.updated else "")
    d.text((u(PAD + 18), u(H - 29)), foot_l, font=cjk(17, True), fill="#1e293b", anchor="ls")
    if data.note:
        d.text((u(W - PAD - 18), u(H - 29)), data.note, font=cjk(17, True), fill="#1e293b", anchor="rs")
    return img


# ======================================================================== #
#  3. pop — 东京波普漫画                                                     #
# ======================================================================== #
def _paste_sticker(canvas: Image.Image, xy: Tuple[int, int], text: str, font,
                   bg: str, fg: str, angle: float, pad_x: float = 12, pad_y: float = 5,
                   shadow_off: float = 3.0, border_w: float = 2.0) -> int:
    tmp = ImageDraw.Draw(canvas)
    tw = tmp.textlength(text, font=font) / core.SCALE
    fh = font.size / core.SCALE
    bw = int(round(tw + pad_x * 2))
    bh = int(round(fh + pad_y * 2))
    m = int(round(shadow_off + 6))
    lay = Image.new("RGBA", (u(bw + m * 2), u(bh + m * 2)), (0, 0, 0, 0))
    ld = ImageDraw.Draw(lay)
    ld.rectangle([u(m + shadow_off), u(m + shadow_off), u(m + bw + shadow_off), u(m + bh + shadow_off)],
                 fill="#111111")
    ld.rectangle([u(m), u(m), u(m + bw), u(m + bh)], fill=bg, outline="#111111", width=u(border_w))
    ld.text((u(m + bw / 2), u(m + bh / 2)), text, font=font, fill=fg, anchor="mm")
    rot = lay.rotate(angle, resample=Image.BICUBIC, expand=True)
    canvas.alpha_composite(rot, (u(xy[0] - m), u(xy[1] - m)))
    return bw


def _render_pop(data: core.B50) -> Image.Image:
    GAP = 14
    CARD_W = (W - 2 * PAD - (COLS - 1) * GAP) // COLS
    HEAD_H, SEC, CH, EMPTY = 304, 66, 150, 78
    top_y = 28

    def sec_h(cs: Sequence[core.Chart]) -> int:
        return math.ceil(len(cs) / COLS) * (CH + GAP) if cs else EMPTY

    H = top_y + HEAD_H + 22 + SEC + sec_h(data.b30) + SEC + sec_h(data.n20) + 74
    img = Image.new("RGBA", (u(W), u(H)), hexa("#fff4b8"))

    # 半调漫画圆点背景（用 16x16 tile 平铺最快）
    tile = Image.new("RGBA", (u(16), u(16)), (0, 0, 0, 0))
    ImageDraw.Draw(tile).ellipse([u(6), u(6), u(9), u(9)], fill=(17, 17, 17, 34))
    for ty in range(0, u(H), tile.height):
        for tx in range(0, u(W), tile.width):
            img.alpha_composite(tile, (tx, ty))

    d = ImageDraw.Draw(img, "RGBA")
    hx0, hy0, hx1, hy1 = PAD, top_y, W - PAD, top_y + HEAD_H
    d.rounded_rectangle([u(hx0 + 7), u(hy0 + 7), u(hx1 + 7), u(hy1 + 7)], u(12), fill="#111111")
    d.rounded_rectangle([u(hx0), u(hy0), u(hx1), u(hy1)], u(12), fill="#ffffff", outline="#111111", width=u(3))

    f_stk = cjk(14.5, True)
    w_s1 = _paste_sticker(img, (hx0 + 28, hy0 + 24), "CHUNITHM VERSE!!", f_stk, "#38bdf8", "#111111", 1.5)
    _paste_sticker(img, (hx0 + 28 + w_s1 + 14, hy0 + 24), f"{data.source}", f_stk, "#ff4d8d", "#ffffff", -1.5)

    d = ImageDraw.Draw(img, "RGBA")
    d.text((u(hx0 + 28), u(hy0 + 132)), fit(d, data.name, cjk(54, True, jp=True), 630),
           font=cjk(54, True, jp=True), fill="#111111", anchor="ls")
    f_big = font_opt("Boldonse-Regular.ttf", 98, "BarlowCondensed-Bold.ttf", 140)
    r_val = data.rating
    t_name, _, _ = _tier_detail(r_val)
    d.text((u(hx0 + 28), u(hy0 + 258)), f"{r_val:.2f}", font=f_big, fill="#111111", anchor="ls")
    _paste_sticker(img, (hx0 + 380, hy0 + 190), f"{t_name} TIER",
                   font_opt("BricolageGrotesque-Bold.ttf", 19), "#ffd60a", "#111111", 2.0,
                   pad_x=16, pad_y=6, shadow_off=3.5, border_w=2.5)

    rx0, ry0, rx1, ry1 = hx0 + 690, hy0 + 18, hx1 - 24, hy1 - 18
    d.rounded_rectangle([u(rx0), u(ry0), u(rx1), u(ry1)], u(10), fill="#f8fafc", outline="#111111", width=u(2.5))
    bins = _calc_bins(data.b30, data.n20)
    _draw_bar_chart(d, bins, rx0 + 8, ry0 + 6, rx1 - rx0 - 16, 178,
                    "#38bdf8", "#ff4d8d", "#111111", "#111111", "#111111", "#111111",
                    rx=0.0, stroke="#111111", stroke_w=1.8)

    allc = data.b30 + data.n20
    st_w = (rx1 - rx0 - 36 - 30) // 4
    st_y = ry1 - 54
    for idx_s, (sl, sv, sc_col) in enumerate((
        ("B30 AVG", f"{core.B50.avg(data.b30):.2f}", "#0284c7"),
        ("N20 AVG", f"{core.B50.avg(data.n20):.2f}" if data.n20 else "—", "#db2777"),
        ("SSS+", str(sum(1 for c in allc if c.rank == "SSS+")), "#111111"),
        ("AJ / FC", "{}/{}".format(sum(1 for c in allc if c.fc_label in ("AJ", "AJC")),
                                   sum(1 for c in allc if c.fc_label)), "#111111"),
    )):
        sx = rx0 + 18 + idx_s * (st_w + 10)
        d.rectangle([u(sx + 2), u(st_y + 2), u(sx + st_w + 2), u(st_y + 44)], fill="#111111")
        d.rectangle([u(sx), u(st_y), u(sx + st_w), u(st_y + 42)], fill="#ffffff", outline="#111111", width=u(2))
        d.text((u(sx + 10), u(st_y + 27)), sl, font=font_opt("JetBrainsMono-Bold.ttf", 14), fill="#111111", anchor="ls")
        d.text((u(sx + st_w - 10), u(st_y + 32)), sv, font=num(32, "Bold"), fill=sc_col, anchor="rs")

    rk_styles = {
        "SSS+": ("#ffd60a", "#111111", "#111111"),
        "SSS": ("#fff4b8", "#111111", "#111111"),
        "SS+": ("#fff4b8", "#111111", "#111111"),
        "SS": ("#fff4b8", "#111111", "#111111"),
        "OTHER": ("#fff4b8", "#111111", "#111111"),
    }
    fc_styles = {
        "fullcombo": ("#4ade80", "#111111"),
        "alljustice": ("#ff4d8d", "#ffffff"),
        "alljusticecritical": ("#a855f7", "#ffffff"),
    }

    y = hy1 + 22
    for title, sub, is_n20, cs in (
        ("BEST 30", "旧曲", False, data.b30),
        ("NEW 20", "新曲" + (" · " + data.n20_note if data.n20_note else ""), True, data.n20),
    ):
        bw = d.textlength(title, font=num(42, "Bold")) / core.SCALE + 36
        d.rectangle([u(PAD + 4), u(y + 10), u(PAD + bw + 4), u(y + 58)], fill="#111111")
        d.rectangle([u(PAD), u(y + 6), u(PAD + bw), u(y + 54)],
                    fill="#ff4d8d" if is_n20 else "#38bdf8", outline="#111111", width=u(2.5))
        d.text((u(PAD + bw / 2), u(y + 30)), title, font=num(42, "Bold"),
               fill="#ffffff" if is_n20 else "#111111", anchor="mm")

        cx_tag = PAD + bw + 14
        tw_tag = d.textlength(sub, font=cjk(17, True)) / core.SCALE + 26
        d.rectangle([u(cx_tag), u(y + 14), u(cx_tag + tw_tag), u(y + 48)], fill="#ffffff", outline="#111111", width=u(2.5))
        d.text((u(cx_tag + tw_tag / 2), u(y + 31)), sub, font=cjk(17, True), fill="#111111", anchor="mm")
        lx0 = cx_tag + tw_tag + 14
        if cs:
            st_txt = f"AVG {core.B50.avg(cs):.2f} · TOP {max(c.ra for c in cs):.2f} · MIN {min(c.ra for c in cs):.2f}"
            sw = d.textlength(st_txt, font=num(22, "Bold")) / core.SCALE + 32
            d.rectangle([u(W - PAD - sw + 3), u(y + 15), u(W - PAD + 3), u(y + 49)], fill="#111111")
            d.rectangle([u(W - PAD - sw), u(y + 12), u(W - PAD), u(y + 46)], fill="#ffffff", outline="#111111", width=u(2.5))
            d.text((u(W - PAD - sw / 2), u(y + 29)), st_txt, font=num(22, "Bold"), fill="#111111", anchor="mm")
            lx1 = W - PAD - sw - 14
        else:
            lx1 = W - PAD
        if lx1 > lx0:
            d.line([u(lx0), u(y + 30), u(lx1), u(y + 30)], fill="#111111", width=u(3))
        y += SEC
        if not cs:
            d.rounded_rectangle([u(PAD + 4), u(y + 4), u(W - PAD + 4), u(y + 66)], u(8), fill="#111111")
            d.rounded_rectangle([u(PAD), u(y), u(W - PAD), u(y + 62)], u(8),
                                fill="#ffffff", outline="#111111", width=u(2.5))
            d.text((u(PAD + 22), u(y + 39)), _empty_text(is_n20)[0], font=cjk(18, True), fill="#111111", anchor="ls")
            d.text((u(W - PAD - 22), u(y + 39)), _empty_text(is_n20)[1], font=num(22, "Bold"), fill="#111111", anchor="rs")
            y += EMPTY
            continue
        for i, c in enumerate(cs):
            cx = PAD + (i % COLS) * (CARD_W + GAP)
            cy = y + (i // COLS) * (CH + GAP)
            d.rounded_rectangle([u(cx + 4), u(cy + 4), u(cx + CARD_W + 4), u(cy + CH + 4)], u(8), fill="#111111")
            d.rounded_rectangle([u(cx), u(cy), u(cx + CARD_W), u(cy + CH)], u(8),
                                fill="#fff0f6" if is_n20 else "#ffffff", outline="#111111", width=u(2.5))
            _draw_card_upper(img, d, cx, cy, CARD_W, i + 1, c,
                             j_radius=5, idx_bg="#ffd60a", idx_fg="#111111", idx_border="#111111",
                             title_col="#111111", pill_radius=3,
                             rank_styles=rk_styles, fc_styles=fc_styles, pill_border="#111111")
            d.line([u(cx + 12), u(cy + 102), u(cx + CARD_W - 12), u(cy + 102)], fill="#111111", width=u(2))
            d.text((u(cx + 12), u(cy + CH - 11)), f"{c.score:,}", font=num(30, "SemiBold"), fill="#111111", anchor="ls")
            d.text((u(cx + CARD_W - 12), u(cy + CH - 8)), f"{c.ra:.2f}", font=num(46, "Bold"),
                   fill="#db2777" if is_n20 else "#111111", anchor="rs")
        y += math.ceil(len(cs) / COLS) * (CH + GAP)

    d.rectangle([u(PAD + 4), u(H - 56), u(W - PAD + 4), u(H - 14)], fill="#111111")
    d.rectangle([u(PAD), u(H - 60), u(W - PAD), u(H - 18)], fill="#ffffff", outline="#111111", width=u(2.5))
    foot_l = f"sanabot · 东京波普 · 数据：{data.source} · 曲绘：{data.jacket_source}" + (f" · {data.updated}" if data.updated else "")
    d.text((u(PAD + 16), u(H - 31)), foot_l, font=cjk(17, True), fill="#111111", anchor="ls")
    if data.note:
        d.text((u(W - PAD - 16), u(H - 31)), data.note, font=cjk(17, True), fill="#111111", anchor="rs")
    return img


# ======================================================================== #
#  4. pixel — 复古 8-Bit CRT                                                 #
# ======================================================================== #
def _render_pixel(data: core.B50) -> Image.Image:
    GAP = 13
    CARD_W = (W - 2 * PAD - (COLS - 1) * GAP) // COLS
    HEAD_H, SEC, CH, EMPTY = 304, 62, 150, 74
    top_y = 28

    def sec_h(cs: Sequence[core.Chart]) -> int:
        return math.ceil(len(cs) / COLS) * (CH + GAP) if cs else EMPTY

    H = top_y + HEAD_H + 22 + SEC + sec_h(data.b30) + SEC + sec_h(data.n20) + 64
    img = Image.new("RGBA", (u(W), u(H)), hexa("#131129"))
    d = ImageDraw.Draw(img, "RGBA")

    # CRT 水平扫描线
    for sy in range(0, u(H), u(4)):
        d.line([0, sy, u(W), sy], fill=(255, 255, 255, 9), width=u(2))

    f_px = lambda sz: font_opt("Silkscreen-Regular.ttf", sz, "BarlowCondensed-Bold.ttf", sz * 1.25)
    f_mono = lambda sz: font_opt("JetBrainsMono-Bold.ttf", sz, "BarlowCondensed-Bold.ttf", sz * 1.2)

    hx0, hy0, hx1, hy1 = PAD, top_y, W - PAD, top_y + HEAD_H
    d.rectangle([u(hx0 + 6), u(hy0 + 6), u(hx1 + 6), u(hy1 + 6)], fill="#090817")
    d.rectangle([u(hx0), u(hy0), u(hx1), u(hy1)], fill="#1c193d", outline="#38e8ff", width=u(4))
    d.rectangle([u(hx0 + 6), u(hy0 + 6), u(hx1 - 6), u(hy1 - 6)], outline="#131129", width=u(4))

    d.text((u(hx0 + 28), u(hy0 + 42)), "1UP HI-SCORE // CHUNITHM VERSE · ",
           font=f_px(15.5), fill="#39ff14", anchor="ls")
    kx = hx0 + 28 + d.textlength("1UP HI-SCORE // CHUNITHM VERSE · ", font=f_px(15.5)) / core.SCALE
    d.text((u(kx), u(hy0 + 42)), str(data.source), font=cjk(15.5, True), fill="#39ff14", anchor="ls")
    d.text((u(hx0 + 28), u(hy0 + 114)), fit(d, data.name, cjk(52, True, jp=True), 640),
           font=cjk(52, True, jp=True), fill="#ffffff", anchor="ls")

    r_val = data.rating
    t_name, _, _ = _tier_detail(r_val)
    d.text((u(hx0 + 30), u(hy0 + 258)), f"{r_val:.2f}", font=f_px(102), fill="#8a3b08", anchor="ls")
    d.text((u(hx0 + 26), u(hy0 + 254)), f"{r_val:.2f}", font=f_px(102), fill="#ffd93d", anchor="ls")
    _draw_pill(d, hx0 + 430, hy0 + 206, t_name, f_px(17), "#ffd93d", "#131129",
               px=14, py=6, radius=0, border="#ffffff", border_w=2)
    d.text((u(hx0 + 430), u(hy0 + 252)), "CREDIT 50 CHARTS", font=f_px(14.5), fill="#a5b4fc", anchor="ls")

    # 右侧像素块分布图
    rx0, ry0, rx1, ry1 = hx0 + 695, hy0 + 18, hx1 - 24, hy1 - 18
    d.rectangle([u(rx0), u(ry0), u(rx1), u(ry1)], fill="#131129", outline="#6366f1", width=u(3))
    bins = _calc_bins(data.b30, data.n20)
    if bins:
        gx0, gx1 = rx0 + 20, rx1 - 14
        gy0, gy1 = ry0 + 28, ry1 - 92
        plot_w, plot_h = gx1 - gx0, gy1 - gy0
        mx = max(1, max(a + b for _, a, b in bins))
        step = plot_w / len(bins)
        bw = min(40.0, step * 0.6)
        cell_h, gap_b = 7.0, 2.5
        max_blocks = max(1, int(plot_h // (cell_h + gap_b)))
        d.line([u(gx0), u(gy1), u(gx1), u(gy1)], fill="#4c4780", width=u(2))
        for i, (val, c30, c20) in enumerate(bins):
            bx0 = gx0 + i * step + (step - bw) / 2
            tot = c30 + c20
            tb = max(1, round((tot / mx) * max_blocks)) if tot > 0 else 0
            b30_b = round((c30 / max(1, tot)) * tb) if c30 > 0 else 0
            for k in range(tb):
                by1 = gy1 - k * (cell_h + gap_b)
                by0 = by1 - cell_h
                col = "#38e8ff" if k < b30_b else "#ff4769"
                d.rectangle([u(bx0), u(by0), u(bx0 + bw), u(by1)], fill=col)
            if tot > 0:
                ty = gy1 - tb * (cell_h + gap_b) - 5
                d.text((u(bx0 + bw / 2), u(ty)), str(tot), font=f_px(13), fill="#e2e8f0", anchor="ms")
            if i % 2 == 0 or len(bins) <= 8:
                d.text((u(bx0 + bw / 2), u(gy1 + 21)), f"{val:.2f}", font=f_px(12), fill="#a5b4fc", anchor="ms")

    allc = data.b30 + data.n20
    st_w = (rx1 - rx0 - 36 - 30) // 4
    st_y = ry1 - 56
    for idx_s, (sl, sv, sc_col) in enumerate((
        ("B30", f"{core.B50.avg(data.b30):.2f}", "#38e8ff"),
        ("N20", f"{core.B50.avg(data.n20):.2f}" if data.n20 else "--", "#ff4769"),
        ("SSS+", str(sum(1 for c in allc if c.rank == "SSS+")), "#39ff14"),
        ("AJ/FC", "{}/{}".format(sum(1 for c in allc if c.fc_label in ("AJ", "AJC")),
                                 sum(1 for c in allc if c.fc_label)), "#39ff14"),
    )):
        sx = rx0 + 18 + idx_s * (st_w + 10)
        d.rectangle([u(sx), u(st_y), u(sx + st_w), u(st_y + 42)], fill="#1e1b4b", outline="#4f46e5", width=u(2))
        d.text((u(sx + 10), u(st_y + 27)), sl, font=f_px(13), fill="#a5b4fc", anchor="ls")
        d.text((u(sx + st_w - 10), u(st_y + 29)), sv, font=f_px(21), fill=sc_col, anchor="rs")

    rk_styles = {
        "SSS+": ("#131129", "#ffd93d", "#ffd93d"),
        "SSS": ("#131129", "#ffd93d", "#ffd93d"),
        "SS+": ("#131129", "#ffd93d", "#ffd93d"),
        "SS": ("#131129", "#ffd93d", "#ffd93d"),
        "OTHER": ("#131129", "#ffd93d", "#ffd93d"),
    }
    fc_styles = {
        "fullcombo": ("#39ff14", "#131129"),
        "alljustice": ("#ffd93d", "#131129"),
        "alljusticecritical": ("#ff4769", "#ffffff"),
    }

    y = hy1 + 22
    for title, sub, is_n20, cs in (
        ("STAGE 1 : BEST 30", "旧曲", False, data.b30),
        ("STAGE 2 : NEW 20", "新曲" + (" · " + data.n20_note if data.n20_note else ""), True, data.n20),
    ):
        d.text((u(PAD), u(y + 42)), title, font=f_px(32), fill="#ff4769" if is_n20 else "#38e8ff", anchor="ls")
        tw_t = d.textlength(title, font=f_px(32)) / core.SCALE
        chip_w = _draw_pill(d, int(round(PAD + tw_t + 14)), y + 29, sub, cjk(17, True),
                            "#ff4769" if is_n20 else "#38e8ff",
                            "#ffffff" if is_n20 else "#131129", px=12, py=4, radius=0)
        lx0 = PAD + tw_t + 14 + chip_w + 14
        if cs:
            st_txt = f"AVG {core.B50.avg(cs):.2f} / TOP {max(c.ra for c in cs):.2f} / MIN {min(c.ra for c in cs):.2f}"
            d.text((u(W - PAD), u(y + 39)), st_txt, font=f_px(15.5), fill="#ffd93d", anchor="rs")
            sw = d.textlength(st_txt, font=f_px(15.5)) / core.SCALE
            lx1 = W - PAD - sw - 14
        else:
            lx1 = W - PAD
        for dx in range(int(lx0), int(lx1), 14):
            d.line([u(dx), u(y + 29), u(min(dx + 8, lx1)), u(y + 29)], fill="#4c4780", width=u(3))
        y += SEC
        if not cs:
            d.rectangle([u(PAD), u(y), u(W - PAD), u(y + 62)], fill="#1b183b", outline="#ff4769", width=u(3))
            d.text((u(PAD + 20), u(y + 39)), _empty_text(is_n20)[0], font=cjk(17.5, True), fill="#cbd5e1", anchor="ls")
            d.text((u(W - PAD - 20), u(y + 39)), _empty_text(is_n20)[1], font=f_px(18), fill="#ffd93d", anchor="rs")
            y += EMPTY
            continue
        for i, c in enumerate(cs):
            cx = PAD + (i % COLS) * (CARD_W + GAP)
            cy = y + (i // COLS) * (CH + GAP)
            d.rectangle([u(cx + 4), u(cy + 4), u(cx + CARD_W + 4), u(cy + CH + 4)], fill="#090817")
            d.rectangle([u(cx), u(cy), u(cx + CARD_W), u(cy + CH)],
                        fill="#1b183b", outline="#ff4769" if is_n20 else "#38e8ff", width=u(3))
            _draw_card_upper(img, d, cx, cy, CARD_W, i + 1, c,
                             j_radius=0, idx_bg="#131129", idx_fg="#39ff14", idx_border="#ffffff",
                             title_col="#ffffff", pill_radius=0,
                             rank_styles=rk_styles, fc_styles=fc_styles)
            d.line([u(cx + 12), u(cy + 102), u(cx + CARD_W - 12), u(cy + 102)], fill="#37306b", width=u(2))
            d.text((u(cx + 12), u(cy + CH - 12)), f"{c.score:,}", font=f_mono(22), fill="#e2e8f0", anchor="ls")
            d.text((u(cx + CARD_W - 12), u(cy + CH - 10)), f"{c.ra:.2f}", font=f_px(29),
                   fill="#ffd93d" if is_n20 else "#39ff14", anchor="rs")
        y += math.ceil(len(cs) / COLS) * (CH + GAP)

    d.line([u(PAD), u(H - 52), u(W - PAD), u(H - 52)], fill="#37306b", width=u(3))
    foot_l = f"sanabot · 复古点阵 8-BIT · {data.source} · 曲绘：{data.jacket_source}" + (f" · {data.updated}" if data.updated else "")
    d.text((u(PAD), u(H - 22)), foot_l, font=cjk(16.5, True), fill="#a5b4fc", anchor="ls")
    if data.note:
        d.text((u(W - PAD), u(H - 22)), data.note, font=cjk(16.5, True), fill="#a5b4fc", anchor="rs")
    return img


# ======================================================================== #
#  5. washi — 京都墨韵                                                       #
# ======================================================================== #
def _render_washi(data: core.B50) -> Image.Image:
    GAP = 13
    CARD_W = (W - 2 * PAD - (COLS - 1) * GAP) // COLS
    HEAD_H, SEC, CH, EMPTY = 304, 62, 150, 74
    top_y = 28

    def sec_h(cs: Sequence[core.Chart]) -> int:
        return math.ceil(len(cs) / COLS) * (CH + GAP) if cs else EMPTY

    H = top_y + HEAD_H + 22 + SEC + sec_h(data.b30) + SEC + sec_h(data.n20) + 64
    img = Image.new("RGBA", (u(W), u(H)), hexa("#f4f0e6"))

    # 细腻宣纸纹理点
    tile = Image.new("RGBA", (u(22), u(22)), (0, 0, 0, 0))
    ImageDraw.Draw(tile).ellipse([u(10), u(10), u(12), u(12)], fill=(120, 113, 108, 22))
    for ty in range(0, u(H), tile.height):
        for tx in range(0, u(W), tile.width):
            img.alpha_composite(tile, (tx, ty))

    f_serif = lambda sz: font_opt("Lora-Bold.ttf", sz, "BarlowCondensed-Bold.ttf", sz * 1.1)
    f_mono = lambda sz: font_opt("IBMPlexMono-Bold.ttf", sz, "BarlowCondensed-SemiBold.ttf", sz * 1.2)

    d = ImageDraw.Draw(img, "RGBA")
    hx0, hy0, hx1, hy1 = PAD, top_y, W - PAD, top_y + HEAD_H
    d.rectangle([u(hx0), u(hy0), u(hx1), u(hy1)], fill="#faf8f2", outline="#1e3a5f", width=u(2))
    d.rectangle([u(hx0 + 6), u(hy0 + 6), u(hx1 - 6), u(hy1 - 6)], outline=(30, 58, 95, 72), width=u(1))

    d.text((u(hx0 + 30), u(hy0 + 42)), "WASHI EDITION · CHUNITHM VERSE · ",
           font=f_mono(14.5), fill="#1e3a5f", anchor="ls")
    wx = hx0 + 30 + d.textlength("WASHI EDITION · CHUNITHM VERSE · ", font=f_mono(14.5)) / core.SCALE
    d.text((u(wx), u(hy0 + 42)), str(data.source), font=cjk(14.5, True), fill="#1e3a5f", anchor="ls")
    d.text((u(hx0 + 30), u(hy0 + 114)), fit(d, data.name, cjk(54, True, jp=True), 560),
           font=cjk(54, True, jp=True), fill="#1c1917", anchor="ls")

    r_val = data.rating
    t_name, t_cn, _ = _tier_detail(r_val)
    d.text((u(hx0 + 26), u(hy0 + 266)), f"{r_val:.2f}", font=f_serif(128), fill="#1e3a5f", anchor="ls")
    _draw_pill(d, hx0 + 390, hy0 + 240, t_name, f_mono(17.5), "#faf8f2", "#c83e37",
               px=14, py=5, radius=0, border="#c83e37", border_w=2)

    # 旋转朱砂方印章
    stamp = Image.new("RGBA", (u(84), u(84)), (0, 0, 0, 0))
    sd = ImageDraw.Draw(stamp)
    sd.rounded_rectangle([u(5), u(5), u(79), u(79)], u(7), fill=(200, 62, 55, 14), outline="#c83e37", width=u(3.5))
    sd.text((u(42), u(27)), "中二", font=cjk(23, True), fill="#c83e37", anchor="mm")
    sd.text((u(42), u(56)), t_cn, font=cjk(23, True), fill="#c83e37", anchor="mm")
    rot_s = stamp.rotate(4.0, resample=Image.BICUBIC, expand=True)
    img.alpha_composite(rot_s, (u(hx0 + 575), u(hy0 + 22)))

    d = ImageDraw.Draw(img, "RGBA")
    rx0, ry0, rx1, ry1 = hx0 + 695, hy0 + 18, hx1 - 24, hy1 - 18
    d.rectangle([u(rx0), u(ry0), u(rx1), u(ry1)], fill="#f4f0e6", outline="#d6cfc2", width=u(1.2))
    bins = _calc_bins(data.b30, data.n20)
    _draw_bar_chart(d, bins, rx0 + 8, ry0 + 6, rx1 - rx0 - 16, 178,
                    "#1e3a5f", "#c83e37", "#44403c", "#1e3a5f", "#1e3a5f", "#1c1917",
                    rx=1.5, font_name="IBMPlexMono-Bold.ttf")

    d.line([u(rx0 + 18), u(ry1 - 62), u(rx1 - 18), u(ry1 - 62)], fill="#d6cfc2", width=u(1))
    allc = data.b30 + data.n20
    st_w = (rx1 - rx0 - 36) // 4
    st_y = ry1 - 56
    for idx_s, (sl, sv, sc_col) in enumerate((
        ("旧曲平均", f"{core.B50.avg(data.b30):.2f}", "#1c1917"),
        ("新曲平均", f"{core.B50.avg(data.n20):.2f}" if data.n20 else "—", "#c83e37"),
        ("SSS+ 曲数", str(sum(1 for c in allc if c.rank == "SSS+")), "#1c1917"),
        ("AJ / FC", "{} / {}".format(sum(1 for c in allc if c.fc_label in ("AJ", "AJC")),
                                     sum(1 for c in allc if c.fc_label)), "#1c1917"),
    )):
        sx = rx0 + 18 + idx_s * st_w
        d.text((u(sx), u(st_y + 18)), sl, font=cjk(15, True), fill="#57534e", anchor="ls")
        d.text((u(sx), u(st_y + 49)), sv, font=f_serif(32), fill=sc_col, anchor="ls")

    rk_styles = {
        "SSS+": ("#fcfbf7", "#1e3a5f", "#1e3a5f"),
        "SSS": ("#fcfbf7", "#1e3a5f", "#1e3a5f"),
        "SS+": ("#fcfbf7", "#1e3a5f", "#1e3a5f"),
        "SS": ("#fcfbf7", "#1e3a5f", "#1e3a5f"),
        "OTHER": ("#fcfbf7", "#1e3a5f", "#1e3a5f"),
    }
    fc_styles = {
        "fullcombo": ("#c83e37", "#ffffff"),
        "alljustice": ("#c83e37", "#ffffff"),
        "alljusticecritical": ("#c83e37", "#ffffff"),
    }

    y = hy1 + 22
    for title, sub, is_n20, cs in (
        ("BEST 30", "旧曲", False, data.b30),
        ("NEW 20", "新曲" + (" · " + data.n20_note if data.n20_note else ""), True, data.n20),
    ):
        d.text((u(PAD), u(y + 44)), title, font=f_serif(40), fill="#c83e37" if is_n20 else "#1e3a5f", anchor="ls")
        tw_t = d.textlength(title, font=f_serif(40)) / core.SCALE
        chip_w = _draw_pill(d, int(round(PAD + tw_t + 14)), y + 29, sub, cjk(17, True),
                            "#f4f0e6", "#c83e37" if is_n20 else "#1e3a5f",
                            px=13, py=4, radius=0, border="#c83e37" if is_n20 else "#1e3a5f", border_w=1.5)
        lx0 = PAD + tw_t + 14 + chip_w + 14
        if cs:
            st_txt = f"平均 {core.B50.avg(cs):.2f} · 最高 {max(c.ra for c in cs):.2f} · 底分 {min(c.ra for c in cs):.2f}"
            d.text((u(W - PAD), u(y + 39)), st_txt, font=cjk(17, True), fill="#44403c", anchor="rs")
            sw = d.textlength(st_txt, font=cjk(17, True)) / core.SCALE
            lx1 = W - PAD - sw - 14
        else:
            lx1 = W - PAD
        if lx1 > lx0:
            d.line([u(lx0), u(y + 29), u(lx1), u(y + 29)], fill="#c7bfa8", width=u(1.5))
        y += SEC
        if not cs:
            d.rectangle([u(PAD), u(y), u(W - PAD), u(y + 62)], fill="#fcfbf7", outline="#c7bfa8", width=u(1.5))
            d.text((u(PAD + 20), u(y + 39)), _empty_text(is_n20)[0], font=cjk(17.5, True), fill="#57534e", anchor="ls")
            d.text((u(W - PAD - 20), u(y + 39)), _empty_text(is_n20)[1], font=f_mono(18), fill="#57534e", anchor="rs")
            y += EMPTY
            continue
        for i, c in enumerate(cs):
            cx = PAD + (i % COLS) * (CARD_W + GAP)
            cy = y + (i // COLS) * (CH + GAP)
            shadow(img, (u(cx), u(cy), u(cx + CARD_W), u(cy + CH)), u(2), u(4), (28, 25, 23, 24), (0, u(2)))
            d = ImageDraw.Draw(img, "RGBA")
            d.rectangle([u(cx), u(cy), u(cx + CARD_W), u(cy + CH)],
                        fill="#fcfbf7", outline="#d9a7a4" if is_n20 else "#cfc8b8", width=u(1.5))
            _draw_card_upper(img, d, cx, cy, CARD_W, i + 1, c,
                             j_radius=0, idx_bg="#1c1917", idx_fg="#faf8f2", idx_border=None,
                             title_col="#1c1917", pill_radius=0,
                             rank_styles=rk_styles, fc_styles=fc_styles,
                             j_frame_bg="#ffffff", j_frame_border="#d6cfc2")
            d.line([u(cx + 12), u(cy + 102), u(cx + CARD_W - 12), u(cy + 102)], fill="#e7e1d3", width=u(1))
            d.text((u(cx + 12), u(cy + CH - 12)), f"{c.score:,}", font=f_mono(22), fill="#44403c", anchor="ls")
            d.text((u(cx + CARD_W - 12), u(cy + CH - 9)), f"{c.ra:.2f}", font=f_serif(40),
                   fill="#c83e37" if is_n20 else "#1e3a5f", anchor="rs")
        y += math.ceil(len(cs) / COLS) * (CH + GAP)

    d.line([u(PAD), u(H - 52), u(W - PAD), u(H - 52)], fill="#c7bfa8", width=u(1.5))
    foot_l = f"sanabot · 京都墨韵 · 数据：{data.source} · 曲绘：{data.jacket_source}" + (f" · {data.updated}" if data.updated else "")
    d.text((u(PAD), u(H - 22)), foot_l, font=cjk(16.5, True), fill="#57534e", anchor="ls")
    if data.note:
        d.text((u(W - PAD), u(H - 22)), data.note, font=cjk(16.5, True), fill="#57534e", anchor="rs")
    return img


_RENDERERS = {
    "aurora": _render_aurora,
    "crystal": _render_crystal,
    "pop": _render_pop,
    "pixel": _render_pixel,
    "washi": _render_washi,
}


def render_themed(theme_id: str, data: core.B50) -> Image.Image:
    fn = _RENDERERS.get(theme_id, _render_aurora)
    return fn(data)
