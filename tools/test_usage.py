#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""/群统计 离线测试：指令识别、记录、落盘、排序/筛选、出图。不联网。"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import usage_store as us  # noqa: E402
from usage_store import GroupUsage, command_word, feature_of  # noqa: E402

ok = fail = 0


def check(cond: bool, name: str, detail: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
        print("PASS ", name)
    else:
        fail += 1
        print("FAIL ", name, detail)


tmp = Path(tempfile.mkdtemp(prefix="usage-"))

print("== 1. 指令识别 ==")
cases = {
    "/chub50": "chub50", "／查卡 nene": "查卡", "/lx bind 123": "lx", "/lxbind100000000000001": "lxbind",
    "/card1508": "card", "/b50": "b50", "/ 卡牌一览": "卡牌一览", "/DZ 1 2 3": "dz",
    "[CQ:reply,id=1]/查卡": "查卡", "​/help": "help", ".pb on": "pb", "。查看排表": "查看排表",
}
for text, want in cases.items():
    check(command_word(text) == want, "识别 {!r} → {}".format(text, want), str(command_word(text)))
for text in ("。。。", "...", "!!", "hello", "/", "", "12345", ".hello", "!随便"):
    check(command_word(text) is None, "不是指令：{!r}".format(text), str(command_word(text)))
check(feature_of("chub50") == "中二" and feature_of("dz") == "计算" and feature_of("pb") == "排表",
      "sanabot 功能分类")
check(feature_of("lxbind") is None and feature_of("查卡") is None, "别的 bot 的指令不算 sanabot")
check(feature_of("四星数") == "PJSK" and feature_of("年份") == "PJSK" and feature_of("bfes") == "PJSK",
      "PJSK 出图指令算 sanabot")
check(command_word("/四星数 WL3") == "四星数" and command_word("/3DMV") == "3dmv", "PJSK 出图指令能识别")
check(command_word("。四星数") is None and command_word(".年份") is None, "PJSK 出图只认 /，别的前缀不算")
check(feature_of("状态") == "通用" and feature_of("help") == "通用", "PJSK 词表不改动 sanabot 原有分类")
check(feature_of("pjsk统计") == "管理", "/pjsk统计 开关算管理")

print("== 2. 记录 ==")
u = GroupUsage(tmp / "u.json")
now = time.time()
u.note_text("100", "随便聊聊", ts=now - 3600)
check(u.get("100")["last_msg"] == now - 3600 and not u.get("100")["last_cmd"], "普通消息只更新最后发言")
u.note_text("100", "/查卡 nene", ts=now - 1800)
u.note_text("100", "/查卡 rui", ts=now - 1700)
u.note_text("100", "/chub50", ts=now - 1600)
g = u.get("100")
check(g["last_cmd"] == now - 1600 and g["last_sana"] == now - 1600, "最后指令 / 最后 sanabot")
check(u.top_commands("100") == [("查卡", 2, False), ("chub50", 1, True)], "常用指令排序 + 标 sanabot",
      str(u.top_commands("100")))
check(u.recent_count("100", 30) == 3, "近 30 天 3 条指令")
u.note_text("100", "/群统计", ts=now)
check(u.get("100")["last_cmd"] == now - 1600, "/群统计 本身不算使用")
u.note_text("200", "12345", plate_enabled=True, ts=now)
u.note_text("201", "12345", plate_enabled=False, ts=now)
check(u.top_commands("200") == [("车牌", 1, True)], "开了车牌检测的群发 5 位数字 = 车牌")
check(not u.get("201")["last_cmd"], "没开车牌检测的群不算")
u.note_text("300", "/旧指令", ts=now - 40 * 86400)
check(u.recent_count("300", 30) == 0, "40 天前的不进近 30 天")
for i in range(us.MAX_CMDS_PER_GROUP + 5):
    u.note_text("400", "/cmd{}x".format(i), ts=now - 1000 + i)
check(len(u.get("400")["cmds"]) == us.MAX_CMDS_PER_GROUP, "每群最多存 40 种指令")
check("cmd0x" not in u.get("400")["cmds"] and "cmd44x" in u.get("400")["cmds"], "挤掉最久没用的")
u.note_join("500", ts=now)
check(u.get("500")["joined"] == now, "记 bot 入群时间")

print("== 3. 落盘 ==")
check(u.flush() and not u.flush(), "有改动才写")
u2 = GroupUsage(tmp / "u.json")
check(u2.get("100") == u.get("100") and u2.since == u.since, "读回一致")
(tmp / "bad.json").write_text("{oops", "utf-8")
check(GroupUsage(tmp / "bad.json").groups == {}, "坏文件当空表")
old = (date.today() - timedelta(days=90)).isoformat()
u.get("100")["days"][old] = 5
u._dirty = True
u.flush()
check(old not in json.loads((tmp / "u.json").read_text("utf-8"))["groups"]["100"]["days"], "60 天前的日计数裁掉")

print("== 4. 相对时间 ==")
check(us.rel_time(None) == "无记录" and us.rel_time(now - 10, now) == "刚刚", "无记录 / 刚刚")
check(us.rel_time(now - 25 * 60, now) == "25分钟前" and us.rel_time(now - 3 * 3600, now) == "3小时前", "分钟/小时")
check(us.rel_time(now - 5 * 86400 - 10, now) == "5天前", "天")

print("== 5. 排序 / 筛选（main._usage_rows） ==")
import main  # noqa: E402
u3 = GroupUsage(tmp / "u3.json")
u3.note_text("1", "/查卡", ts=now - 2 * 86400)          # 2 天前用过
u3.note_text("2", "/查卡", ts=now - 10 * 86400)         # 10 天前
u3.note_text("3", "聊天", ts=now - 3600)                # 只聊天没用过
u3.note_text("4", "/chub50", ts=now - 45 * 86400)       # 45 天前
glist = [{"group_id": int(g), "group_name": "群" + g, "member_count": 10} for g in ("1", "2", "3", "4", "5")]
ns = SimpleNamespace(usage=u3, sched=SimpleNamespace(is_enabled=lambda g: g == "1"),
                     state=SimpleNamespace(enabled=lambda g: False))
rows, counts, total = main.PlateBot._usage_rows(ns, glist, None, now)
check([r.gid for r in rows] == ["5", "3", "4", "2", "1"], "最久没用的在前（完全没动静 → 只聊天 → 45 天 → 10 天 → 2 天）",
      str([r.gid for r in rows]))
check(counts == {"good": 1, "warn": 1, "bad": 3} and total == 5, "分档计数", str(counts))
check(rows[-1].tags == ["排表"] and rows[-1].level == "good", "标签 + 档位")
rows7, _c, _t = main.PlateBot._usage_rows(ns, glist, 7, now)
check([r.gid for r in rows7] == ["5", "3", "4", "2"], "/群统计 7 只留 ≥7 天没用的（含无记录）",
      str([r.gid for r in rows7]))

print("== 6. 出图 ==")
from PIL import Image  # noqa: E402
from usage_image import PAGE_ROWS, UsageRow, render_usage_pages  # noqa: E402
many = [UsageRow(name="测试群{}".format(i) * (3 if i == 0 else 1), gid=str(10000 + i), members=i,
                 last_cmd="3天前", last_sana="无记录", last_msg="1小时前", n30=i,
                 top=[("查卡", 3, False), ("chub50", 2, True), ("一个特别特别长的指令名字", 1, False)],
                 level=("good", "warn", "bad")[i % 3], tags=["排表"] if i % 4 == 0 else [])
        for i in range(PAGE_ROWS + 5)]
ps = render_usage_pages(tmp / "out", many, summary="共 30 个群", since="2026-12-07", generated="x")
check(len(ps) == 2, "30 个群分 2 页", str(len(ps)))
ims = [Image.open(p) for p in ps]
check(all(im.width == 2000 for im in ims), "每页 2000 宽")
check(ims[0].height > ims[1].height, "第 2 页只有 5 行，更矮")
check(all(p.stat().st_size < 1_500_000 for p in ps), "每页 < 1.5MB", str([p.stat().st_size for p in ps]))
colors = set(c for _n, c in (ims[0].convert("RGB").getcolors(1 << 22) or []))
check({(43, 182, 115), (240, 160, 32), (232, 54, 79)} <= colors, "三档状态色都画出来了")
check((196, 106, 0) in colors, "sanabot 指令用橙色 #c46a00")
p0 = render_usage_pages(tmp / "out0", [], summary="空", prefix="e")
check(len(p0) == 1 and p0[0].exists(), "没有群也出一页（写「没有符合条件的群」）")

print(f"\n断言通过 {ok}，失败 {fail}")
sys.exit(1 if fail else 0)
