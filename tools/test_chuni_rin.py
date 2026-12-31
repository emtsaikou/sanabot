#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rin 查分 B30 / N20 拆分（离线）：当前版本新谱只进 N20，下个版本起才进 B30。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chuni_rin import split_b30_n20  # noqa: E402

VR = {"Mate PLUS": 4, "Mate": 3, "X-VERSE-X": 2, "VERSE": 1}
ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    ok, fail = ok + bool(cond), fail + (not cond)
    if not cond:
        print("  [FAIL]", name, detail)


def mk(ver, n, base):
    return [(base - i * 0.01, ver, "{}{}".format(ver, i)) for i in range(n)]


old, new = mk("X-VERSE-X", 40, 15.0), mk("Mate", 25, 16.0)
b30, n20, cur = split_b30_n20(old + new, VR, "Mate")
check("新谱分再高也不进 B30", all(c.startswith("X-VERSE-X") for c in b30) and len(b30) == 30, b30[:3])
check("N20 只有当前版本，按分取前 20", n20 == ["Mate%d" % i for i in range(20)] and cur == "Mate", n20[:3])
check("没有重复计算", not set(b30) & set(n20))

b30, n20, cur = split_b30_n20(old, VR, "Mate")
check("没打过新曲：N20 空，上个版本照进 B30", cur == "Mate" and n20 == [] and len(b30) == 30, cur)

b30, n20, cur = split_b30_n20(old + new + mk("Mate PLUS", 2, 14.0), VR, "Mate")
check("升到下个版本：旧的 Mate 谱进 B30", cur == "Mate PLUS" and b30[0] == "Mate0" and len(n20) == 2, (cur, b30[:1]))

b30, n20, cur = split_b30_n20(old + [(17.0, "", "未知")], VR, "Mate")
check("版本未知的当旧曲", b30[0] == "未知" and n20 == [])
check("保底版本不在曲库里就忽略", split_b30_n20(new, VR, "不存在")[2] == "Mate")
check("没有成绩不报错", split_b30_n20([], VR, "")[:2] == ([], []))
print("断言通过 {}，失败 {}".format(ok, fail))
sys.exit(1 if fail else 0)
