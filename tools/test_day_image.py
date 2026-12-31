#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""班表图离线测试：合并连续班次、缺人、已结束变灰、长名字、边界输入。"""
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image  # noqa: E402

import day_image as di  # noqa: E402
from main import PlateBot  # noqa: E402
from sched_image import DayTable  # noqa: E402

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    ok, fail = ok + bool(cond), fail + (not cond)
    if not cond:
        print("  [FAIL]", name, detail)


tmp = Path(tempfile.mkdtemp(prefix="day-"))


def tab(rows, me="", first=0, autos=()):
    return DayTable(title="t", hours=["{:02d}:00~{:02d}:00".format(first + i, first + i + 1) for i in range(len(rows))],
                    cells=rows, me=[[bool(me) and x == me for x in r] for r in rows], autos=autos,
                    footer="普活", who=me, day_label="12/31 周四")


def colors(t, now=None):
    im = Image.open(di.render_day(tmp / "x.png", t, now=now)).convert("RGB")
    check("宽 2000", im.width == 2000)
    return {"#%02x%02x%02x" % c for _n, c in im.getcolors(1 << 24)}


full = ["a", "b", "c", "d", ""]
t = tab([full, full, [""] * 5, full, ["a", "b", "", "d", ""]], me="a", autos=[(2, 2)])
bl = di.merge_blocks(t)
check("连续的合并，auto 断开", (0, 0, 1, "a", True) in bl and (0, 3, 4, "a", True) in bl, str(bl))
check("缺人：只算支援空位，返场和 auto 不算", di.lack_blocks(t, 0) == [(2, 4, 4)], str(di.lack_blocks(t, 0)))
check("已过去的空位不标缺人", di.lack_blocks(t, 5) == [])
check("只有自己相邻同名才高亮合并", all(b[4] == (b[3] == "a") for b in bl))

c = colors(t)
check("不是今天：没有灰色，有缺人", di.DONE not in c and di.MINE_DONE not in c and di.LACK in c and di.MINE in c)
c = colors(t, 1.5)
check("班没结束（到 2 点）不变灰", di.MINE_DONE not in c and di.DONE not in c)
c = colors(t, 2.0)
check("整点结束就变灰，后面的班还是橙色", di.MINE_DONE in c and di.DONE in c and di.MINE in c)
c = colors(t, 23.98)
check("全结束：没有橙色和缺人", di.MINE not in c and di.LACK not in c and di.MINE_DONE in c)
c = colors(tab([full] * 10, first=14), 0.0)
check("首日 14 点开始、0 点出图：没有灰色", di.DONE not in c)
c = colors(tab([full] * 10), 5.0)
check("群视角没有本人色", di.MINE not in c and di.MINE_DONE not in c)

long = "这是一个特别特别特别长的游戏昵称abcdefg"
colors(tab([[long, "", "", "", long]] * 2 + [[long] * 5], me=long), 1.0)
colors(tab([["a", "", "", "", ""] if i % 2 else ["", "", "", "", "a"] for i in range(24)], me="a"), 12.0)
check("长名字 / 标签多行都能出图", True)

check("今天返回当前钟点", 0 <= PlateBot._now_hour(date.today()) < 24)
check("别的日子返回 None", PlateBot._now_hour(date.today() + timedelta(days=1)) is None)
print("断言通过 {}，失败 {}".format(ok, fail))
sys.exit(1 if fail else 0)
