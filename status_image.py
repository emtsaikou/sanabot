#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""/status 状态卡（柠檬主题，和 /help 指令表同一套配色/字体，2x 渲染）。

    ┌──────────── 黄色头部 ────────────┐
    │ (头像)  名称            已上线 NN 天 │
    │         QQ 号 / ● 在线 · 延迟       │
    └──────────────────────────────────┘
    [ 消息 ]  [ 运行 ]
    [ 服务器 ] [ 功能 ]

数据全部由调用方准备好（StatusData），本模块只负责画；拿不到的值传 None，画成「—」。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

from PIL import Image, ImageDraw, ImageOps

from bot_stats import fmt_bytes, fmt_duration
from help_image import SCALE, THEMES, W, M, GAP, CW, _shadow, cjk, latin, u

__all__ = ["StatusData", "render_status"]

TH = THEMES["lemon"]
HEAD_H = 214
AV = 128                    # 头像直径
CARD_GAP = 22
CARD_PAD = 18
CARD_TITLE_H = 50
ROW_H = 38
BAR_ROW_H = 56
TILE_H = 88
TILE_GAP = 12
FOOT_H = 58

GOOD, WARN, BAD = "#2bb673", "#f0a020", "#e8364f"
TILE_BG = "#fff3c4"
BAR_TRACK = "#f6e7b4"
HEAD_SOFT = "#7a6420"


@dataclass
class StatusData:
    name: str
    qq: str
    avatar: Optional[Path] = None
    online: bool = True
    latency_ms: Optional[int] = None
    days_online: Optional[int] = None
    since: str = ""
    run_secs: Optional[float] = None          # 本次进程运行
    conn_secs: Optional[float] = None         # 本次 OneBot 连接
    impl: str = ""                            # 协议端名称版本，如 LLOneBot 8.2.1
    groups: Optional[int] = None
    friends: Optional[int] = None
    whitelist: Optional[int] = None           # None = 白名单关闭
    msg_today: Tuple[int, int] = (0, 0)       # (收, 发)
    msg_total: Tuple[int, int] = (0, 0)
    stats_since: str = ""
    sent_scope: str = "本 bot"                # 发出统计口径
    cpu: Optional[float] = None
    cores: Optional[int] = None
    load: Optional[Tuple[float, float, float]] = None
    mem: Optional[Tuple[int, int]] = None     # (已用, 总量) 字节
    disk: Optional[Tuple[int, int]] = None
    sys_uptime: Optional[float] = None
    os_name: str = ""
    rss: Optional[int] = None
    python: str = ""
    features: Sequence[Tuple[str, str]] = field(default_factory=list)
    generated: str = ""


def _n(v: Optional[int]) -> str:
    return "—" if v is None else str(v)        # 不加千分位


def _pct_color(p: float) -> str:
    return GOOD if p < 60 else (WARN if p < 85 else BAD)


def _avatar(path: Optional[Path], name: str, size: int) -> Image.Image:
    """圆形头像；没有/坏图就画首字母圆。"""
    im: Optional[Image.Image] = None
    if path:
        try:
            im = ImageOps.fit(Image.open(path).convert("RGB"), (size, size), Image.LANCZOS)
        except Exception:  # noqa: BLE001
            im = None
    if im is None:
        im = Image.new("RGB", (size, size), "#f0a020")
        d = ImageDraw.Draw(im)
        d.text((size // 2, size // 2), (name or "?")[:1], font=cjk(size / SCALE * 0.5, True),
               fill="#fffdf3", anchor="mm")
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size - 1, size - 1], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out


# ---- 卡片内容：每种「行」自己知道高度和画法 ---------------------------------- #
class _Rows:
    def __init__(self) -> None:
        self.items: List[Tuple[str, tuple]] = []

    def kv(self, label: str, value: str) -> "_Rows":
        self.items.append(("kv", (label, value)))
        return self

    def bar(self, label: str, value: str, pct: Optional[float]) -> "_Rows":
        self.items.append(("bar", (label, value, pct)))
        return self

    def tiles(self, cells: Sequence[Tuple[str, str]]) -> "_Rows":
        self.items.append(("tiles", tuple(cells)))
        return self

    def note(self, text: str) -> "_Rows":
        self.items.append(("note", (text,)))
        return self

    @staticmethod
    def _h(kind: str, args: tuple) -> int:
        if kind == "kv":
            return ROW_H
        if kind == "bar":
            return BAR_ROW_H
        if kind == "tiles":
            rows = (len(args) + 1) // 2
            return rows * TILE_H + (rows - 1) * TILE_GAP + 6
        return 30

    def height(self) -> int:
        return CARD_TITLE_H + sum(self._h(k, a) for k, a in self.items) + CARD_PAD - 4

    def draw(self, d: ImageDraw.ImageDraw, x: int, y: int) -> None:
        ix, iw = x + CARD_PAD, CW - 2 * CARD_PAD
        cy = y + CARD_TITLE_H
        prev = ""
        for kind, args in self.items:
            h = self._h(kind, args)
            if kind == "kv":
                label, value = args
                if prev == "kv":
                    d.line([(u(ix), u(cy)), (u(ix + iw), u(cy))], fill=TH["rule"], width=u(1))
                mid = cy + h / 2
                d.text((u(ix), u(mid)), label, font=cjk(14.5), fill=TH["soft"], anchor="lm")
                d.text((u(ix + iw), u(mid)), value, font=cjk(16, True), fill=TH["text"], anchor="rm")
            elif kind == "bar":
                label, value, pct = args
                d.text((u(ix), u(cy + 22)), label, font=cjk(14.5), fill=TH["soft"], anchor="ls")
                d.text((u(ix + iw), u(cy + 22)), value, font=cjk(15, True), fill=TH["text"], anchor="rs")
                by = cy + 32
                d.rounded_rectangle([u(ix), u(by), u(ix + iw), u(by + 10)], radius=u(5), fill=BAR_TRACK)
                if pct is not None and pct > 0:
                    pw = max(10, iw * min(pct, 100) / 100)
                    d.rounded_rectangle([u(ix), u(by), u(ix + pw), u(by + 10)], radius=u(5),
                                        fill=_pct_color(pct))
            elif kind == "tiles":
                tw = (iw - TILE_GAP) / 2
                for i, (label, value) in enumerate(args):
                    tx = ix + (i % 2) * (tw + TILE_GAP)
                    ty = cy + (i // 2) * (TILE_H + TILE_GAP)
                    d.rounded_rectangle([u(tx), u(ty), u(tx + tw), u(ty + TILE_H)], radius=u(10),
                                        fill=TILE_BG)
                    d.text((u(tx + 14), u(ty + 26)), label, font=cjk(13), fill=TH["soft"], anchor="ls")
                    d.text((u(tx + 14), u(ty + TILE_H - 14)), value, font=latin(42, "Bold"),
                           fill=TH["text"], anchor="ls")
            else:
                d.text((u(ix), u(cy + 21)), args[0], font=cjk(12), fill=TH["faint"], anchor="ls")
            cy += h
            prev = kind


def _card(img: Image.Image, d: ImageDraw.ImageDraw, x: int, y: int, h: int,
          title: str, en: str, rows: _Rows) -> None:
    box = (u(x), u(y), u(x + CW), u(y + h))
    _shadow(img, box, u(12), TH["shadow"])
    d.rounded_rectangle(box, radius=u(12), fill=TH["card"], outline=TH["card_line"], width=u(1))
    ty = y + 30
    d.rounded_rectangle([u(x + CARD_PAD), u(ty - 11), u(x + CARD_PAD + 5), u(ty + 9)], radius=u(3),
                        fill=TH["cat"][0])
    f_t = cjk(19, True)
    d.text((u(x + CARD_PAD + 14), u(ty)), title, font=f_t, fill=TH["text"], anchor="lm")
    tx = x + CARD_PAD + 14 + d.textlength(title, font=f_t) / SCALE + 9
    d.text((u(tx), u(ty + 1)), en, font=latin(14, "SemiBold"), fill=TH["faint"], anchor="lm")
    rows.draw(d, x, y)


def build_cards(s: StatusData) -> List[Tuple[str, str, _Rows]]:
    msg = (_Rows()
           .tiles([("今日收到", _n(s.msg_today[0])), ("今日发出", _n(s.msg_today[1])),
                   ("累计收到", _n(s.msg_total[0])), ("累计发出", _n(s.msg_total[1]))])
           .note("累计自 {} · 发出统计范围：{}".format(s.stats_since or "—", s.sent_scope)))
    run = (_Rows()
           .kv("本次运行", fmt_duration(s.run_secs))
           .kv("协议连接", fmt_duration(s.conn_secs))
           .kv("协议端", s.impl or "—")
           .kv("群聊", "{} 个".format(_n(s.groups)))
           .kv("好友", "{} 个".format(_n(s.friends)))
           .kv("群白名单", "关闭" if s.whitelist is None else "{} 个群".format(s.whitelist)))
    mem_pct = s.mem[0] * 100 / s.mem[1] if s.mem and s.mem[1] else None
    disk_pct = s.disk[0] * 100 / s.disk[1] if s.disk and s.disk[1] else None
    srv = (_Rows()
           .bar("CPU", "—" if s.cpu is None else "{:.0f}%{}".format(
               s.cpu, " · {} 核".format(s.cores) if s.cores else ""), s.cpu)
           .bar("内存", "—" if not s.mem else "{} / {}".format(fmt_bytes(s.mem[0]), fmt_bytes(s.mem[1])),
                mem_pct)
           .bar("磁盘", "—" if not s.disk else "{} / {}".format(fmt_bytes(s.disk[0]), fmt_bytes(s.disk[1])),
                disk_pct)
           .kv("负载", "—" if not s.load else "{:.2f}  {:.2f}  {:.2f}".format(*s.load))
           .kv("系统运行", fmt_duration(s.sys_uptime)))
    feat = _Rows()
    for label, value in s.features:
        feat.kv(label, value)
    feat.kv("bot 内存", fmt_bytes(s.rss)).kv("Python", s.python or "—")
    if s.os_name:
        feat.kv("系统", s.os_name)
    return [("消息", "MESSAGES", msg), ("运行", "UPTIME", run),
            ("服务器", "SERVER", srv), ("功能", "FEATURES", feat)]


def render_status(path: Union[str, Path], s: StatusData) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cards = build_cards(s)
    row_h = [max(cards[i][2].height(), cards[i + 1][2].height()) for i in (0, 2)]
    H = HEAD_H + 28 + row_h[0] + CARD_GAP + row_h[1] + FOOT_H
    img = Image.new("RGBA", (u(W), u(H)), TH["bg"])
    d = ImageDraw.Draw(img)

    # ---- 头部 ---- #
    d.rectangle([0, 0, u(W), u(HEAD_H)], fill=TH["header_band"])
    ax, ay = M, (HEAD_H - AV) // 2
    ring = u(6)
    _shadow(img, (u(ax) - ring, u(ay) - ring, u(ax + AV) + ring, u(ay + AV) + ring), u(AV // 2 + 6),
            (120, 90, 10, 50))
    d.ellipse([u(ax) - ring, u(ay) - ring, u(ax + AV) + ring, u(ay + AV) + ring], fill="#fffdf3")
    img.alpha_composite(_avatar(s.avatar, s.name, u(AV)), (u(ax), u(ay)))

    tx = ax + AV + 30
    f_name = cjk(34, True)
    name = s.name or "?"
    while len(name) > 1 and d.textlength(name, font=f_name) > u(430):
        name = name[:-1]
    if name != (s.name or "?"):
        name = name[:-1] + "…"
    d.text((u(tx), u(ay + 44)), name, font=f_name, fill=TH["text"], anchor="ls")
    d.text((u(tx), u(ay + 78)), "QQ  " + (s.qq or "—"), font=latin(21, "SemiBold"), fill=HEAD_SOFT,
           anchor="ls")
    # 在线胶囊
    pill = "在线" if s.online else "离线"
    if s.latency_ms is not None:
        pill += " · 延迟 {} ms".format(s.latency_ms)
    f_p = cjk(14.5, True)
    pw = d.textlength(pill, font=f_p) / SCALE + 44
    py = ay + 96
    d.rounded_rectangle([u(tx), u(py), u(tx + pw), u(py + 30)], radius=u(15), fill="#fffdf3")
    d.ellipse([u(tx + 13), u(py + 10), u(tx + 23), u(py + 20)], fill=GOOD if s.online else BAD)
    d.text((u(tx + 31), u(py + 15)), pill, font=f_p, fill=TH["text"], anchor="lm")

    # 右侧：已上线 N 天
    rx = W - M
    f_day = cjk(26, True)
    d.text((u(rx), u(150)), "天", font=f_day, fill=TH["text"], anchor="rs")
    dw = d.textlength("天", font=f_day) / SCALE + 8
    d.text((u(rx - dw), u(152)), _n(s.days_online), font=latin(104, "Bold"), fill=TH["text"], anchor="rs")
    d.text((u(rx), u(52)), "已上线", font=cjk(16, True), fill=HEAD_SOFT, anchor="rs")
    if s.since:
        d.text((u(rx), u(182)), "自 " + s.since, font=cjk(13), fill=HEAD_SOFT, anchor="rs")

    # ---- 卡片 2×2 ---- #
    y = HEAD_H + 28
    for r in range(2):
        for c in range(2):
            title, en, rows = cards[r * 2 + c]
            _card(img, d, M + c * (CW + GAP), y, row_h[r], title, en, rows)
        y += row_h[r] + CARD_GAP

    # ---- 页脚 ---- #
    fy = H - FOOT_H
    d.line([(u(M), u(fy + 14)), (u(W - M), u(fy + 14))], fill=TH["card_line"], width=u(1))
    d.text((u(M), u(fy + 40)), "sanabot", font=latin(15, "SemiBold"), fill=TH["faint"], anchor="ls")
    if s.generated:
        d.text((u(W - M), u(fy + 40)), "生成于 " + s.generated, font=cjk(12), fill=TH["faint"], anchor="rs")

    img.convert("RGB").save(out, "PNG", optimize=True)
    return out
