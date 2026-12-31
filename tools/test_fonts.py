#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归：只靠 bot 目录下 fonts/ 的字体也能出图（不依赖系统 fonts-noto-cjk）。

背景：系统的 fonts-noto-cjk 被卸载过一次，/help、排表图、中二卡全挂。

    python tools/test_fonts.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sched_image  # noqa: E402

ok = fail = 0


def check(cond, msg):
    global ok, fail
    if cond:
        ok += 1
        print("PASS ", msg)
    else:
        fail += 1
        print("FAIL ", msg)


for mod in (sched_image,):
    name = mod.__name__
    app_dir = mod._APP_FONT_DIR
    check(app_dir == ROOT / "fonts", f"{name}: _APP_FONT_DIR 指向 bot 目录 fonts/")
    check(Path(mod._FONT_CANDIDATES[0][0]).parent == app_dir, f"{name}: 常规字体优先找 fonts/")
    check(Path(mod._FONT_BOLD_CANDIDATES[0][0]).parent == app_dir, f"{name}: 粗体优先找 fonts/")
    for fn in ("NotoSansCJK-Regular.ttc", "NotoSansCJK-Bold.ttc"):
        check((app_dir / fn).is_file(), f"{name}: fonts/{fn} 存在")

    # 模拟服务器上没有任何系统中文字体：候选只留 fonts/ 里的
    saved = (mod._FONT_CANDIDATES, mod._FONT_BOLD_CANDIDATES)
    mod._FONT_CANDIDATES = tuple(c for c in saved[0] if Path(c[0]).parent == app_dir)
    mod._FONT_BOLD_CANDIDATES = tuple(c for c in saved[1] if Path(c[0]).parent == app_dir)
    mod._font_cache.clear()
    try:
        for bold in (False, True):
            try:
                f = mod._load_font(17, bold)
                fam, style = f.getname()
                check(fam == "Noto Sans CJK SC", f"{name}: bold={bold} 只靠 fonts/ 加载到 {fam} {style}")
                check(f.getlength("排表指令") > 0, f"{name}: bold={bold} 能量中文宽度")
            except Exception as e:  # noqa: BLE001
                check(False, f"{name}: bold={bold} 只靠 fonts/ 加载失败：{e!r}")
    finally:
        mod._FONT_CANDIDATES, mod._FONT_BOLD_CANDIDATES = saved
        mod._font_cache.clear()

# 端到端：只靠 fonts/ 画一张指令表图（/help 就是挂在这）
import help_image  # noqa: E402

saved = (sched_image._FONT_CANDIDATES, sched_image._FONT_BOLD_CANDIDATES)
app_dir = sched_image._APP_FONT_DIR
sched_image._FONT_CANDIDATES = tuple(c for c in saved[0] if Path(c[0]).parent == app_dir)
sched_image._FONT_BOLD_CANDIDATES = tuple(c for c in saved[1] if Path(c[0]).parent == app_dir)
sched_image._font_cache.clear()
try:
    import tempfile
    from main import HELP_CATALOG

    cats = [help_image.HelpCategory(c["title"], c.get("hint", ""), [
        help_image.HelpGroup(g.get("title", ""), g.get("hint", ""), g["items"])
        for g in c["groups"]]) for c in HELP_CATALOG]
    hp = Path(tempfile.mkdtemp(prefix="fonts-")) / "help.png"
    try:
        help_image.render_help(hp, cats)
        check(hp.exists() and hp.stat().st_size > 40000, f"只靠 fonts/ 画出指令表图片（{hp.stat().st_size} 字节）")
    except Exception as e:  # noqa: BLE001
        check(False, f"只靠 fonts/ 画指令表失败：{e!r}")
finally:
    sched_image._FONT_CANDIDATES, sched_image._FONT_BOLD_CANDIDATES = saved
    sched_image._font_cache.clear()

import b50_image  # noqa: E402

for fn in ("Outfit-Bold.ttf", "JetBrainsMono-Bold.ttf", "BricolageGrotesque-Bold.ttf",
           "Boldonse-Regular.ttf", "Silkscreen-Regular.ttf", "Lora-Bold.ttf", "IBMPlexMono-Bold.ttf"):
    check((b50_image.FONT_DIR / fn).is_file(), f"b50_image: fonts/{fn} 存在")

b50_sample = b50_image.B50(
    name="テスト",
    b30=[b50_image.Chart(title="フィクサー", mid=987, level_index=3, level="13", ds=13.3,
                          score=1009007, ra=15.45, fc="fullcombo")],
    n20=[], source="测试", updated="2026-12-16 21:00",
)
for tid in ("aurora", "crystal"):
    bp = Path(tempfile.mkdtemp(prefix=f"b50f-{tid}-")) / f"{tid}.jpg"
    try:
        b50_image.render_b50(bp, b50_sample, theme=tid)
        check(bp.exists() and bp.stat().st_size > 20000,
              f"只靠 fonts/ 画出 B50 主题 {tid}（{bp.stat().st_size} 字节）")
    except Exception as e:  # noqa: BLE001
        check(False, f"B50 主题 {tid} 出图失败：{e!r}")

print(f"\n断言通过 {ok}，失败 {fail}")
sys.exit(1 if fail else 0)
