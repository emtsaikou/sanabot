#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""排表图的公用部分：字体加载 + DayTable 数据结构。画图在 day_image.py。

字体按 ``_FONT_CANDIDATES`` 顺序找，找不到就抛错（会写进日志）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Sequence, Tuple

from PIL import ImageFont

__all__ = ["DayTable", "load_font"]

# 优先用随 bot 部署的字体（fonts/），不依赖系统包：系统字体被卸载过一次，导致所有出图失败。
_APP_FONT_DIR = Path(__file__).resolve().parent / "fonts"

_FONT_CANDIDATES = (
    (str(_APP_FONT_DIR / "NotoSansCJK-Regular.ttc"), 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", 2),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
    ("C:/Windows/Fonts/msyh.ttc", 0),
    ("C:/Windows/Fonts/simhei.ttf", 0),
)
_FONT_BOLD_CANDIDATES = (
    (str(_APP_FONT_DIR / "NotoSansCJK-Bold.ttc"), 2),
    (str(_APP_FONT_DIR / "NotoSansCJK-Regular.ttc"), 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
    ("C:/Windows/Fonts/msyhbd.ttc", 0),
    ("C:/Windows/Fonts/msyh.ttc", 0),
)

_font_cache: Dict[Tuple[int, bool], ImageFont.FreeTypeFont] = {}


def _load_font(size: int, bold: bool) -> ImageFont.FreeTypeFont:
    key = (size, bold)
    if key in _font_cache:
        return _font_cache[key]
    for path, index in (_FONT_BOLD_CANDIDATES if bold else _FONT_CANDIDATES):
        if Path(path).exists():
            try:
                font = ImageFont.truetype(path, size, index=index)
                _font_cache[key] = font
                return font
            except OSError:
                continue
    raise RuntimeError(
        "找不到可用的中文字体：把 NotoSansCJK-Regular/Bold.ttc 放到 bot 目录的 fonts/ 下"
        "（或安装 fonts-noto-cjk）"
    )


def font_available() -> bool:
    try:
        _load_font(16, False)
        return True
    except RuntimeError:
        return False


@dataclass
class DayTable:
    """一天的班表数据。cells 是 (行, 5 列)：主号 / 支援×3 / 返场。"""

    title: str
    hours: Sequence[str]
    cells: Sequence[Sequence[str]]
    me: Sequence[Sequence[bool]] = field(default_factory=list)
    autos: Sequence[Tuple[int, int]] = ()      # 闭区间行号，0 = 第一行数据
    footer: str = ""                           # 副标题：哪一期、哪个群
    who: str = ""                              # 查看者 cn；空 = 群视角
    day_label: str = ""                        # 「12/31 周四」


# 给别的渲染模块复用（help_image 用）
load_font = _load_font
