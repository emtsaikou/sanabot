#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""排表模板生成 + 表格回传导入 的本地自测（不连群、不碰线上）。

    python tools/test_sched_template.py

用 openpyxl 模拟「用户填表」这一步（读模板 → 填 cn → 另存），
再走 main.PlateBot 的导入逻辑，检查回执和库里的数据。
"""

from __future__ import annotations

import asyncio
import base64
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openpyxl import load_workbook  # noqa: E402  仅测试用，运行时不需要

from admin_store import AdminStore  # noqa: E402
from group_guard import GroupGuard  # noqa: E402
from main import AUTO_RE, SCHED_WEEKDAYS, PlateBot, StateStore  # noqa: E402
from sched_db import SchedDB  # noqa: E402

PASS = 0
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
    else:
        FAIL.append(f"{name} {detail}".strip())
        print(f"  [FAIL] {name} {detail}".rstrip())


class FakeConn:
    """假的 OneBot 连接：记录发出的群消息，API 一律成功。"""

    self_id = "10000"

    def __init__(self) -> None:
        self.replies: list[str] = []
        self.uploads: list[dict] = []
        self.forwards: list[dict] = []
        self.images: list[dict] = []

    async def call(self, action: str, params: dict | None = None, timeout: float = 10.0) -> dict:
        params = params or {}
        if action == "send_group_msg":
            message = params.get("message")
            if isinstance(message, list) and all(s["type"] == "text" for s in message):
                self.replies.append("".join(s["data"]["text"] for s in message))
            elif isinstance(message, list):
                self.images.append(params)      # @ 消息 / 图片消息
            else:
                self.replies.append(str(message))
        elif action == "upload_group_file":
            self.uploads.append(params)
        elif action == "send_group_forward_msg":
            self.forwards.append(params)
        return {"status": "ok", "retcode": 0, "data": {}}

    @property
    def last(self) -> str:
        return self.replies[-1] if self.replies else ""


def make_bot(tmp: Path, group_id: str) -> tuple[PlateBot, SchedDB, FakeConn]:
    db = SchedDB(tmp / "sched.db")
    cfg = {
        "reply": True, "bot_name": "sana", "sched_export_dir": str(tmp / "exports"),
        "sched_export_keep_hours": 24, "owners": [100000001], "protected_admins": [100000001],
        "admins_file": "admins.json", "state_file": "state.json",
        "whitelist_file": "wl.json", "max_group_name_len": 30, "separator": " ",
    }
    bot = PlateBot(cfg, StateStore(tmp / "state.json"), None, GroupGuard(tmp / "wl.json"),
                   AdminStore(tmp / "admins.json", seed=[100000001]), db)
    db.set_enabled(group_id, True, by="100000001")
    conn = FakeConn()
    return bot, db, conn


def fill(path: Path, edits: dict) -> Path:
    """按 {(sheet, 单元格): 值} 改表并存到同目录同名文件。"""
    wb = load_workbook(path)
    for (sheet, cell), value in edits.items():
        wb[sheet][cell] = value
    wb.save(path)
    return path


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="schedtpl-"))
    GID = "100000010"
    bot, db, conn = make_bot(tmp, GID)
    # 用例里的日期一律相对「今天」：2026-11-25 这个锚点整体平移，免得隔天就变成"过去"
    SHIFT = (date.today() + timedelta(days=1)) - date(2026, 11, 25)

    def fx(m: int, d: int) -> date:
        return date(2026, m, d) + SHIFT

    def sheet_of(dt: date) -> str:
        return "{}-{} {}".format(dt.month, dt.day, SCHED_WEEKDAYS[dt.weekday()])

    def md_of(dt: date) -> str:
        return "{}/{}".format(dt.month, dt.day)

    def ymd_of(dt: date) -> str:
        return "{}/{}/{}".format(dt.year, dt.month, dt.day)

    D0, D1, D2, D3, D4, D5 = (fx(11, 25), fx(11, 26), fx(11, 27),
                              fx(11, 28), fx(11, 29), fx(11, 30))
    S0, S1, S2, S3, S4, S5 = [sheet_of(d) for d in (D0, D1, D2, D3, D4, D5)]
    M0, M1, M2, M3, M4, M5 = [md_of(d) for d in (D0, D1, D2, D3, D4, D5)]
    Y0, Y1 = ymd_of(D0), ymd_of(D1)

    # 名册：三个人
    db.set_member(GID, "100000001", "sana")
    db.set_member(GID, "100000002", "miku")
    db.set_member(GID, "123456", "kaito")

    print("== 1. 普活模板（14:00-24:00，每天一个 sheet） ==")
    d0, d1 = D0, D1
    ev_id = db.create_event(GID, f"普活 {Y0}-{Y1}",
                            bot._ts_at(d0, 14), bot._ts_at(d1, 20),
                            kind="普活", created_by="100000001")
    ev = db.get_event(ev_id)
    tpl = asyncio.run(bot._build_sched_template(ev, GID))
    check("模板文件已生成", tpl.exists() and tpl.name.startswith(f"排表_{GID}_"))
    check("磁盘文件名带 event id（防同群多期覆盖）",
          tpl.name == f"排表_{GID}_{ev_id}.xlsx", tpl.name)
    check("发给群里的名字是 排表_群号",
          bot._template_filename(GID) == f"排表_{GID}.xlsx", bot._template_filename(GID))

    wb = load_workbook(tpl)
    check("每天一个 sheet，共 2 个", wb.sheetnames == [S0, S1], str(wb.sheetnames))
    ws = wb[S0]
    check("第一行是群号", str(ws["A1"].value) == GID, str(ws["A1"].value))
    check("第二行是 7 列表头",
          [ws.cell(row=2, column=c).value for c in range(1, 8)]
          == ["日期", "时间", "主号", "支援/共跑", "支援/共跑", "支援/共跑", "返场"])
    check("日期单元格带换行和星期", "\n" in str(ws["A3"].value) and SCHED_WEEKDAYS[D0.weekday()] in str(ws["A3"].value),
          repr(ws["A3"].value))
    times = [ws.cell(row=r, column=2).value for r in range(3, 13)]
    check("普活 10 行，14:00 起", times[0] == "14:00-15:00" and len(times) == 10, str(times[:2]))
    check("首日最后一行 23:00-24:00", times[-1] == "23:00-24:00", str(times[-1]))

    ws_b = wb[S1]
    day2_times = [ws_b.cell(row=r, column=2).value for r in range(3, 23)]
    check("末日 20 行，0:00 起", day2_times[0] == "00:00-01:00" and len(day2_times) == 20,
          str(day2_times[:2]))
    check("末日最后一行 19:00-20:00（活动 20:00 结束）",
          day2_times[-1] == "19:00-20:00", str(day2_times[-1]))
    check("末日 20:00 之后没有行", ws_b.cell(row=24, column=2).value is None,
          str(ws_b.cell(row=24, column=2).value))
    check("日期列纵向合并到第 12 行", "A3:A12" in str(ws.merged_cells.ranges), str(ws.merged_cells.ranges))
    check("第二天 sheet 表头也在第 2 行", wb[S1]["B2"].value == "时间")

    print("== 2. WL 模板（19:00-24:00，5 行） ==")
    ev2_id = db.create_event(GID, f"WL {ymd_of(D2)}-{ymd_of(D2)}",
                             bot._ts_at(D2, 19),
                             bot._ts_at(D2, 24),
                             kind="WL", created_by="100000001")
    tpl2 = asyncio.run(bot._build_sched_template(db.get_event(ev2_id), GID))
    ws2 = load_workbook(tpl2)[S2]
    wl_times = [ws2.cell(row=r, column=2).value for r in range(3, 8)]
    check("WL 5 行，19:00 起", wl_times[0] == "19:00-20:00" and len(wl_times) == 5, str(wl_times))
    check("WL 单日最后一行 23:00-24:00", wl_times[-1] == "23:00-24:00", str(wl_times[-1]))

    # 跨天 WL：首日 19-24（5 行）、中间整天（24 行）、末日 0-19（19 行）
    d0w, d2w = D2, D4
    ev3_id = db.create_event(GID, f"WL {ymd_of(D2)}-{ymd_of(D4)}",
                             bot._ts_at(d0w, 19), bot._ts_at(d2w, 19),
                             kind="WL", created_by="100000001")
    tpl3 = asyncio.run(bot._build_sched_template(db.get_event(ev3_id), GID))
    wb3 = load_workbook(tpl3)
    counts = []
    for name in wb3.sheetnames:
        ws3 = wb3[name]
        counts.append(sum(1 for r in range(3, 40) if ws3.cell(row=r, column=2).value))
    check("WL 三天：5 / 24 / 19 行", counts == [5, 24, 19], str(counts))
    last_ws = wb3[wb3.sheetnames[-1]]
    check("WL 末日最后一行 18:00-19:00",
          last_ws.cell(row=21, column=2).value == "18:00-19:00",
          str(last_ws.cell(row=21, column=2).value))

    print("== 3. 填表导入成功 ==")
    fill(tpl, {
        (S0, "C3"): "sana",        # 14:00 主号
        (S0, "E3"): "miku",        # 14:00 推车/共跑
        (S0, "G3"): "kaito",       # 14:00 返场
        (S0, "C4"): "miku",        # 15:00 主号
        (S1, "C3"): "@sana",       # 带 @ 也能认
        (S1, "D5"): "100000002",  # 填 QQ 号也能认（16:00）
    })
    asyncio.run(bot._import_sched(tpl, GID, "100000001", conn))
    check("导入成功有回执", "已导入" in conn.last, conn.last[:60])
    check("回执写了 2 天 / 30 个时段 / 6 人次",
          "2 天 / 30 个时段 / 6 人次" in conn.last, conn.last)

    slots = db.list_slots(ev_id)
    check("首日 10 + 末日 20 = 30 个时段落库", len(slots) == 30, str(len(slots)))
    first = slots[0]
    check("第一个时段是首日 14:00", datetime.fromtimestamp(first["start_ts"]).hour == 14)
    check("第一个时段 3 个人", len(first["assignees"]) == 3, str(len(first["assignees"])))
    roles = {p["cn"]: p["role"] for p in first["assignees"]}
    check("角色按列名存（主号/推车/返场）",
          roles == {"sana": "主号", "miku": "推车/共跑", "kaito": "返场"}, str(roles))
    check("空时段也建出来了（30 个里 4 个有人）",
          sum(1 for s in slots if not s["assignees"]) == 26,
          str(sum(1 for s in slots if not s["assignees"])))
    check("带 @ 的 cn 也认出来了（末日第一个时段）",
          slots[10]["filled"] == 1 and slots[10]["assignees"][0]["cn"] == "sana",
          str(slots[10]["assignees"]))
    check("填 QQ 号能反查到 cn",
          any(p["cn"] == "miku" for s in slots for p in s["assignees"]))

    print("== 4. 重复导入是覆盖而不是叠加 ==")
    fill(tpl, {(S0, "C3"): "kaito", (S0, "E3"): "", (S0, "G3"): ""})
    asyncio.run(bot._import_sched(tpl, GID, "100000001", conn))
    first = db.list_slots(ev_id)[0]
    check("改过的时段只剩 1 人", len(first["assignees"]) == 1, str(len(first["assignees"])))
    check("人也换成了 kaito", first["assignees"][0]["cn"] == "kaito")

    print("== 5. 有无效 cn 时整份拒绝 ==")
    before_slots = len(db.list_slots(ev_id))
    fill(tpl, {
        (S0, "C5"): "不存在的人",
        (S1, "F6"): "sana",
    })
    asyncio.run(bot._import_sched(tpl, GID, "100000001", conn))
    check("提示有无效 cn", "对不上名册" in conn.last, conn.last[:40])
    check("指出了日期时间", M0 in conn.last and "16:00" in conn.last, conn.last)
    check("指出是哪一列", "主号" in conn.last, conn.last)
    check("指出填错的内容", "不存在的人" in conn.last)
    check("说明没有导入", "没有导入" in conn.last)
    check("库里没有多出时段", len(db.list_slots(ev_id)) == before_slots)
    check("原有数据没被清掉", db.list_slots(ev_id)[0]["filled"] == 1)

    print("== 6. 同一时段重复填同一个人 ==")
    fill(tpl, {
        (S0, "C5"): "",
        (S1, "F6"): "",
        (S0, "C6"): "sana",
        (S0, "G6"): "sana",
    })
    asyncio.run(bot._import_sched(tpl, GID, "100000001", conn))
    check("同一时段重复填会被拦",
          "同一时段填了多次" in conn.last, conn.last[:60])

    print("== 7. 空表 / 对不上活动 ==")
    fill(tpl, {(S0, "C6"): "", (S0, "G6"): "",
               (S0, "C3"): "", (S0, "C4"): "",
               (S1, "C3"): "", (S1, "D5"): ""})
    asyncio.run(bot._import_sched(tpl, GID, "100000001", conn))
    check("全空时提示先填", "一个 cn 都没填" in conn.last, conn.last[:40])

    # 文件名被人改了（丢了群号/日期）时，退回「本群当前这期」照样能导入
    fill(tpl, {(S0, "C3"): "sana"})
    stray = tmp / "排表_改过名字.xlsx"
    stray.write_bytes(tpl.read_bytes())
    asyncio.run(bot._import_sched(stray, GID, "100000001", conn))
    check("文件名丢了日期也能按当前活动导入", "已导入" in conn.last, conn.last[:40])

    print("== 8. 日期解析 ==")
    check("2026/11/25 能解析", bot._parse_ymd("2026/11/25") == date(2026, 11, 25))
    check("2026-11-25 也能解析", bot._parse_ymd("2026-11-25") == date(2026, 11, 25))
    check("2026/2/3 单位数也行", bot._parse_ymd("2026/2/3") == date(2026, 2, 3))
    check("乱写的返回 None", bot._parse_ymd("11/25") is None)
    check("不存在的日期返回 None", bot._parse_ymd("2026/2/30") is None)
    check("只写月日补今年",
          bot._resolve_dates("11/25", "11/30", today=date(2026, 11, 24))
          == (date(2026, 11, 25), date(2026, 11, 30)))
    check("只写月日跨年自动加一年",
          bot._resolve_dates("12/28", "1/3", today=date(2026, 11, 24))
          == (date(2026, 12, 28), date(2027, 1, 3)))
    check("跨年排表写全了年就按写的来",
          bot._resolve_dates("2026/12/28", "2027/1/3", today=date(2026, 11, 24))
          == (date(2026, 12, 28), date(2027, 1, 3)))
    check("年和月日可以混写",
          bot._resolve_dates("2026/11/25", "11/30", today=date(2026, 11, 24))
          == (date(2026, 11, 25), date(2026, 11, 30)))
    check("1 月里写 12/28 顺延到今年底",
          bot._resolve_dates("12/28", "1/3", today=date(2027, 1, 2))
          == (date(2027, 12, 28), date(2028, 1, 3)))
    check("2/29 落到下一个闰年",
          bot._resolve_dates("2/29", "3/2", today=date(2026, 11, 24))
          == (date(2028, 2, 29), date(2028, 3, 2)))
    check("不存在的日期返回 None", bot._resolve_dates("11/32", "11/30") == (None, None))
    check("乱写返回 None", bot._resolve_dates("下周三", "11/30") == (None, None))
    check("时间标签 23 点收尾是 24:00", bot._slot_label(23) == "23:00-24:00")
    check("单日普活 14:00-20:00", bot._day_span("普活", date(2026, 11, 25),
                                               date(2026, 11, 25), date(2026, 11, 25)) == (14, 20))
    check("单日 WL 19:00-24:00", bot._day_span("WL", date(2026, 11, 25),
                                              date(2026, 11, 25), date(2026, 11, 25)) == (19, 24))
    check("中间日整天", bot._day_span("普活", date(2026, 11, 26),
                                     date(2026, 11, 25), date(2026, 11, 27)) == (0, 24))

    print("== 9. auto 休息段 ==")
    evt = {"user_id": "100000001", "sender": {"role": "member"}}
    before_slots = len(db.list_slots(ev_id))
    conn.replies.clear()
    asyncio.run(bot._handle_auto(AUTO_RE.match("auto {} 20 3h".format(M0)), evt, conn, GID, "100000001"))
    check("auto 有回执且带时间段", "已设为 auto" in conn.last and "20:00-23:00" in conn.last,
          conn.last[:80])
    rests = db.list_rest(ev_id)
    check("休息段落库", len(rests) == 1 and rests[0]["end_ts"] - rests[0]["start_ts"] == 10800,
          str(rests))
    check("原本排好的 3 个班次被清掉", len(db.list_slots(ev_id)) == before_slots - 3,
          "{} → {}".format(before_slots, len(db.list_slots(ev_id))))

    tpl_auto = asyncio.run(bot._build_sched_template(db.get_event(ev_id), GID))
    ws_a = load_workbook(tpl_auto)[S0]
    ranges = [str(r) for r in ws_a.merged_cells.ranges]
    check("20:00-23:00 三行合并成 B9:G11", "B9:G11" in ranges, str(ranges))
    check("合并块里写着 auto", ws_a["B9"].value == "auto", repr(ws_a["B9"].value))
    check("auto 是灰底", str(ws_a["B9"].fill.fgColor.rgb) == "FFD9D9D9",
          str(ws_a["B9"].fill.fgColor.rgb))
    check("auto 是居中", ws_a["B9"].alignment.horizontal == "center",
          str(ws_a["B9"].alignment.horizontal))
    check("被合并的格子留空", ws_a["C10"].value is None, repr(ws_a["C10"].value))
    check("auto 之外的时段照常", ws_a["B8"].value == "19:00-20:00", repr(ws_a["B8"].value))

    # 各种非法输入
    conn.replies.clear()
    asyncio.run(bot._handle_auto(AUTO_RE.match("auto {} 20 2h".format(M0)), evt, conn, GID, "100000001"))
    check("重复设置同一段会被拒", "已经有 auto" in conn.last, conn.last[:60])

    conn.replies.clear()
    asyncio.run(bot._handle_auto(AUTO_RE.match("auto {} 3 1h".format(M0)), evt, conn, GID, "100000001"))
    check("不在当天排表范围的小时会被拒", "不在里面" in conn.last, conn.last[:60])

    conn.replies.clear()
    out_day = D5 + timedelta(days=40)                      # 按当天推算，别写死日期（写死的 12/25 会撞进活动范围）
    out_md = "{}/{}".format(out_day.month, out_day.day)
    asyncio.run(bot._handle_auto(AUTO_RE.match("auto {} 14 1h".format(out_md)), evt, conn, GID, "100000001"))
    check("活动范围外的日期会被拒", "没有 {} 这天的排表".format(out_md) in conn.last, conn.last[:60])

    conn.replies.clear()
    asyncio.run(bot._handle_auto(AUTO_RE.match("auto {} 19 3h".format(M1)), evt, conn, GID, "100000001"))
    check("超出活动结束会被拒", "超出活动结束" in conn.last, conn.last[:60])

    print("== 10. 导入时 auto 段被跳过 ==")
    fill(tpl_auto, {(S0, "C8"): "miku"})  # 19:00 正常段
    conn.replies.clear()
    asyncio.run(bot._import_sched(tpl_auto, GID, "100000001", conn))
    check("导入回执提示跳过了 auto", "auto 休息段跳过 3 个时段" in conn.last, conn.last)
    slots_after = db.list_slots(ev_id)
    check("auto 时段没有生成班次",
          not any(datetime.fromtimestamp(x["start_ts"]).hour == 20
                  and datetime.fromtimestamp(x["start_ts"]).day == 25 for x in slots_after))
    check("正常时段照常导入",
          any(x["filled"] == 1 for x in slots_after), str([x["filled"] for x in slots_after][:6]))

    print("== 11. 清除排表 ==")
    conn.replies.clear()
    asyncio.run(bot._handle_clear_sched(evt, conn, GID, "100000001"))
    check("清除前要确认", "确定清除本群所有排表吗" in conn.last, conn.last[:60])
    check("确认提示里说了名册保留", "cn 名册会保留" in conn.last, conn.last[:80])
    asyncio.run(bot._cancel_pending_by_chat(conn, GID, "100000001", "算了"))
    check("发别的内容会取消", "已取消清除排表" in conn.last, conn.last[:40])
    check("取消后数据还在", len(db.list_events(GID)) == 3, str(len(db.list_events(GID))))

    asyncio.run(bot._handle_clear_sched(evt, conn, GID, "100000001"))
    asyncio.run(bot._handle_confirm(evt, conn, GID, "100000001"))
    check("确认后清空", "已清除本群排表" in conn.last, conn.last[:60])
    check("活动全删", db.list_events(GID) == [])
    check("班次与排班都清空", db._row("SELECT COUNT(*) c FROM slots")["c"] == 0)
    check("auto 记录跟着活动一起删", db._row("SELECT COUNT(*) c FROM rest_blocks")["c"] == 0)
    check("cn 名册保留", len(db.list_members(GID)) == 3)

    print("== 12. 查看排表（图片） ==")
    d_view = D3
    ev4 = db.create_event(GID, f"普活 {ymd_of(D3)}",
                          bot._ts_at(d_view, 14), bot._ts_at(d_view, 20),
                          kind="普活", created_by="100000001")
    s18 = db.ensure_slot(ev4, bot._ts_at(d_view, 18), bot._ts_at(d_view, 19))
    db.replace_slot_people(s18, [("100000002", "miku", "主号"),
                                 ("100000001", "sana", "推车/共跑"),
                                 ("123456", "kaito", "返场")])
    s19 = db.ensure_slot(ev4, bot._ts_at(d_view, 19), bot._ts_at(d_view, 20))
    db.replace_slot_people(s19, [("777888999", "rin", "主号"),
                                 ("100000001", "sana", "推车/共跑")])
    db.add_rest(ev4, bot._ts_at(d_view, 15), bot._ts_at(d_view, 17))

    conn.replies.clear()
    conn.forwards.clear()
    conn.images.clear()
    asyncio.run(bot._handle_view_sched(conn, GID, "100000001"))
    check("回执文案符合要求",
          conn.replies and conn.replies[0] == "sana在本群未来的排表已生成，共2小时。",
          str(conn.replies[:1]))
    check("用合并转发发出", len(conn.forwards) == 1, str(len(conn.forwards)))
    nodes = (conn.forwards[0] if conn.forwards else {}).get("messages") or []
    check("每天一个节点", len(nodes) == 1, str(len(nodes)))
    check("节点标题带日期",
          bool(nodes) and nodes[0]["data"]["name"] == "{} 班表".format(M3),
          str(nodes[0]["data"]["name"] if nodes else ""))
    raw = nodes[0]["data"]["content"][0]["data"]["file"] if nodes else ""
    check("节点里是 base64 图片", raw.startswith("base64://"))
    blob = base64.b64decode(raw[len("base64://"):]) if raw else b""
    check("是合法 PNG", blob[:8] == b"\x89PNG\r\n\x1a\n", repr(blob[:8]))
    check("图片不是空图", len(blob) > 8000, str(len(blob)))

    png = Path(tempfile.mkdtemp(prefix="view-")) / "day.png"
    png.write_bytes(blob)
    from PIL import Image as _Image
    im = _Image.open(png).convert("RGB")
    colors = im.getcolors(maxcolors=1 << 20) or []
    top = {c: n for n, c in colors}
    check("标题行用了 #ffdd44", (255, 221, 68) in top, str(list(top)[:4]))
    check("本人格子高亮 #f08a1c 出现了", (240, 138, 28) in top, str(list(top)[:4]))
    check("AUTO 段底色也存在", (243, 234, 208) in top, str(list(top)[:4]))
    check("图片宽度是 2000", im.width == 2000, str(im.width))
    # 20:00 收尾 → 6 行（14:00~20:00）
    import day_image as _di
    _rest = _di.HEAD_H + 22 + _di.COL_H + 6 * _di.ROW_H + 10 + _di.FOOT_H
    check("当天 6 个时段的高度（标签可占若干行）", im.height > _di.u(_rest) and (im.height - _di.u(_rest + 8)) % _di.u(42) == 0,
          str(im.height))

    # 没排班的人
    db.set_member(GID, "555000111", "nobody")
    conn.replies.clear()
    asyncio.run(bot._handle_view_sched(conn, GID, "555000111"))
    check("没有排班时的提示", "接下来没有排班" in conn.replies[0], str(conn.replies[:1]))

    # 没设 cn 的人
    conn.replies.clear()
    asyncio.run(bot._handle_view_sched(conn, GID, "999000111"))
    check("没设 cn 时提示先 /添加cn", "先发 /添加cn" in conn.replies[0], str(conn.replies[:1]))

    print("== 13. 代添加支持 @某人 ==")
    from main import extract_at
    msg = [{"type": "text", "data": {"text": "/添加cn attarget "}},
           {"type": "at", "data": {"qq": "888777666"}}]
    check("从数组消息里取到 @ 的 QQ", extract_at(msg) == "888777666", str(extract_at(msg)))
    check("CQ 字符串也能取", extract_at("/添加cn x [CQ:at,qq=123]") == "123")
    check("@全体不算目标", extract_at("[CQ:at,qq=all]") is None)

    evt2 = {"user_id": "100000001", "sender": {"role": "member"}, "message": msg}
    conn.replies.clear()
    asyncio.run(bot._handle_cn("attarget", evt2, conn, GID, "100000001", at_qq="888777666"))
    check("@ 代添加有回执", "已把 888777666 的 cn 设为 attarget" in conn.replies[-1],
          str(conn.replies[-1:]))
    check("@ 代添加落库", (db.get_member(GID, "888777666") or {}).get("cn") == "attarget")

    conn.replies.clear()
    asyncio.run(bot._handle_cn("explicit 999000222", evt2, conn, GID, "100000001",
                               at_qq="888777666"))
    check("写了 QQ 号时优先用 QQ 号",
          (db.get_member(GID, "999000222") or {}).get("cn") == "explicit",
          str(conn.replies[-1:]))
    check("@ 的那个没被误改", (db.get_member(GID, "888777666") or {}).get("cn") == "attarget")

    print("== 14. 整点提醒 ==")
    d_rem = D4
    ev5 = db.create_event(GID, f"普活 {ymd_of(D4)}~{ymd_of(D4)}",
                          bot._ts_at(d_rem, 14), bot._ts_at(d_rem, 20),
                          kind="普活", created_by="100000001")
    t18 = bot._ts_at(d_rem, 18)
    sid18 = db.ensure_slot(ev5, t18, t18 + 3600)
    db.replace_slot_people(sid18, [("100000002", "miku", "主号"),
                                   ("100000001", "sana", "推车/共跑")])
    t19 = bot._ts_at(d_rem, 19)
    sid19 = db.ensure_slot(ev5, t19, t19 + 3600)
    db.replace_slot_people(sid19, [("123456", "kaito", "返场")])

    db.set_reminder(GID, enabled=True, skip_next=False, by="100000001")
    bot._reminded.clear()
    conn.images.clear()
    check("提前 5 分钟到点会提醒", asyncio.run(bot.run_reminders(t18 - 300, conn)) == 1)
    msgs = [m for m in conn.images if isinstance(m.get("message"), list)]
    check("提醒是一次 @ 消息", len(msgs) == 1, str(len(msgs)))
    segs = msgs[0]["message"] if msgs else []
    ats = [s["data"]["qq"] for s in segs if s.get("type") == "at"]
    text = "".join(s["data"]["text"] for s in segs if s.get("type") == "text")
    check("两个人都被 @ 到", ats == ["100000002", "100000001"], str(ats))
    check("文案是「下个点的老师准备上车啦」",
          text.strip() == "下个点的老师准备上车啦", repr(text))

    conn.images.clear()
    check("同一小时不重复提醒", asyncio.run(bot.run_reminders(t18 - 200, conn)) == 0)
    check("没发出多余消息", not conn.images)

    check("离整点还早不会提醒", asyncio.run(bot.run_reminders(t18 - 900, conn)) == 0)

    # 请假的人不 @
    db.set_assign_status(sid18, "100000002", "leave")
    bot._reminded.clear()
    conn.images.clear()
    asyncio.run(bot.run_reminders(t18 - 300, conn))
    msgs = [m for m in conn.images if isinstance(m.get("message"), list)]
    ats = [s["data"]["qq"] for s in msgs[0]["message"] if s.get("type") == "at"] if msgs else []
    check("请假的人不被 @", ats == ["100000001"], str(ats))
    db.set_assign_status(sid18, "100000002", "ok")

    # /取消提醒：只跳过下一次
    db.set_reminder(GID, skip_next=True)
    bot._reminded.clear()
    conn.images.clear()
    check("取消下一次后不再提醒", asyncio.run(bot.run_reminders(t19 - 300, conn)) == 0)
    check("跳过标记用完即清", db.get_reminder(GID)["skip_next"] is False)
    check("提醒本身还是开着的", db.get_reminder(GID)["enabled"] is True)
    bot._reminded.clear()
    conn.images.clear()
    check("下一个整点照常提醒",
          asyncio.run(bot.run_reminders(t19 - 300, conn)) == 1)

    # /取消提醒 all
    db.set_reminder(GID, enabled=False, skip_next=False)
    bot._reminded.clear()
    conn.images.clear()
    check("关掉之后不再提醒", asyncio.run(bot.run_reminders(t19 - 300, conn)) == 0)

    print("== 15. 换人 /替换 ==")
    d_rep = D5
    ev6 = db.create_event(GID, f"普活 {ymd_of(D5)}~{ymd_of(D5)}",
                          bot._ts_at(d_rep, 14), bot._ts_at(d_rep, 20),
                          kind="普活", created_by="100000001")
    for h, people in {
        18: [("123456", "kaito", "返场"), ("100000002", "miku", "主号")],
        19: [("123456", "kaito", "返场")],
        20: [("100000002", "miku", "返场")],
    }.items():
        sid = db.ensure_slot(ev6, bot._ts_at(d_rep, h), bot._ts_at(d_rep, h + 1))
        db.replace_slot_people(sid, people)

    conn.replies.clear()
    asyncio.run(bot._handle_replace(f"{M5} 18 sana kaito 2h", evt, conn, GID, "100000001"))
    check("换人有回执", "的 kaito 换成 sana" in conn.last, conn.last[:80])
    check("回执列出两段替换", conn.last.count("→") == 2, conn.last)

    s18 = db.find_slot_at(GID, bot._ts_at(d_rep, 18))
    roles18 = {p["cn"]: p["role"] for p in s18["assignees"]}
    check("18 点换成 sana 且沿用返场角色", roles18.get("sana") == "返场", str(roles18))
    check("kaito 从 18 点消失", "kaito" not in roles18, str(roles18))
    check("同班次其他人不受影响", roles18.get("miku") == "主号", str(roles18))
    s19 = db.find_slot_at(GID, bot._ts_at(d_rep, 19))
    check("19 点也换成 sana",
          [p["cn"] for p in s19["assignees"]] == ["sana"], str(s19["assignees"]))

    # 不带时长只换 1 小时（20 点上是 miku）
    conn.replies.clear()
    asyncio.run(bot._handle_replace(f"{M5} 20 sana miku", evt, conn, GID, "100000001"))
    s20 = db.find_slot_at(GID, bot._ts_at(d_rep, 20))
    check("不带时长只换一小时", [p["cn"] for p in s20["assignees"]] == ["sana"],
          str(s20["assignees"]))

    # 各种拒绝
    conn.replies.clear()
    asyncio.run(bot._handle_replace(f"{M5} 18 sana 查无此人", evt, conn, GID, "100000001"))
    check("名册里没有的人会提示", "名册里没有 cn「查无此人」" in conn.last, conn.last[:60])

    conn.replies.clear()
    asyncio.run(bot._handle_replace(f"{M5} 18 sana sana", evt, conn, GID, "100000001"))
    check("自己换自己会被拦", "是同一个" in conn.last, conn.last[:60])

    conn.replies.clear()
    asyncio.run(bot._handle_replace(f"{M5} 17 sana kaito", evt, conn, GID, "100000001"))
    check("那时段没人时给出说明", "没有排班" in conn.last or "上没有" in conn.last, conn.last[:80])

    conn.replies.clear()
    asyncio.run(bot._handle_replace(f"{M5} 18 miku kaito", evt, conn, GID, "100000001"))
    check("目标人不在该时段会有说明", "上没有 kaito" in conn.last, conn.last[:80])

    conn.replies.clear()
    asyncio.run(bot._handle_replace(M5, evt, conn, GID, "100000001"))
    check("参数不足给用法", "用法：/替换" in conn.last, conn.last[:60])

    conn.replies.clear()
    asyncio.run(bot._handle_replace(f"{ymd_of(D5 + timedelta(days=40))} 18 sana kaito", evt, conn, GID, "100000001"))
    check("没有那天排表时提示", "这天的排表" in conn.last, conn.last[:60])

    print("== 16. 推时 ==")
    conn.replies.clear()
    asyncio.run(bot._handle_push_time(conn, GID, "100000001"))
    check("推时有回执", "共 2 小时的班" in conn.last, conn.last)
    check("回执带期次", f"「普活 {ymd_of(D3)}」" in conn.last, conn.last)
    check("按天汇总", f"按天：{M3} 2小时" in conn.last, conn.last)
    check("按角色汇总", "按角色：推车/共跑 2小时" in conn.last, conn.last)

    conn.replies.clear()
    asyncio.run(bot._handle_push_time(conn, GID, "555000111"))
    check("没排班的人会提示", "还没有排班" in conn.last, conn.last[:60])

    conn.replies.clear()
    asyncio.run(bot._handle_push_time(conn, GID, "999000111"))
    check("没设 cn 的时间提示先添加", "先发 /添加cn" in conn.last, conn.last[:60])

    from PIL import Image as _Img

    print("== 16.5 换日自动发当日班表 ==")
    # ev6 是 11/30 那天，18/19/20 点都有人
    bot._daily_date = D4
    conn.images.clear()
    check("换日发一次", asyncio.run(bot.run_daily(D5, conn)) == 1)
    imgs = [m for m in conn.images if isinstance(m.get("message"), list)]
    check("发的是一条图片消息", len(imgs) == 1 and imgs[0]["message"][0]["type"] == "image",
          str(len(imgs)))
    daily_blob = base64.b64decode(imgs[0]["message"][0]["data"]["file"][len("base64://"):])
    check("班表是合法 PNG", daily_blob[:8] == b"\x89PNG\r\n\x1a\n", repr(daily_blob[:8]))
    dim = Path(tempfile.mkdtemp(prefix="daily-")) / "d.png"
    dim.write_bytes(daily_blob)
    dimg = _Img.open(dim).convert("RGB")
    dcolors = set(c for _n, c in (dimg.getcolors(1 << 20) or []))
    check("群视角不出现「本人」高亮色", (240, 138, 28) not in dcolors, str(list(dcolors)[:4]))
    check("同一天不会重复发", asyncio.run(bot.run_daily(D5, conn)) == 0)
    check("活动范围外不发", asyncio.run(bot.run_daily(D5 + timedelta(days=60), conn)) == 0)

    print("== 17. 指令表图片（两级分类） ==")
    from PIL import Image as _Img
    from help_image import HelpCategory, HelpGroup, render_help
    from main import HELP_CATALOG

    cats = [HelpCategory(c["title"], c.get("hint", ""), [
        HelpGroup(g.get("title", ""), g.get("hint", ""), g["items"])
        for g in c["groups"]]) for c in HELP_CATALOG]
    n_items = sum(len(g.items) for c in cats for g in c.groups)
    import help_image as _hi
    left, right = _hi.layout(cats)
    expect_h = _hi.u(_hi.HEAD_H + max(_hi._col_h(left), _hi._col_h(right)) + _hi.FOOT_H)

    hp = Path(tempfile.mkdtemp(prefix="help-")) / "help.png"
    render_help(hp, cats)
    check("指令表图片已生成", hp.exists() and hp.stat().st_size > 40000,
          str(hp.stat().st_size if hp.exists() else 0))
    check("指令表图片不超过 1.5MB", hp.stat().st_size < 1_500_000, str(hp.stat().st_size))
    him = _Img.open(hp).convert("RGB")
    check("宽度 2000（1000 逻辑像素 ×2）", him.width == 2000, str(him.width))
    check("高度按两栏较高的一栏算出", him.height == expect_h,
          "{} vs {}".format(him.height, expect_h))
    _lh, _rh = _hi._col_h(left), _hi._col_h(right)
    check("两栏比单栏矮 30% 以上", max(_lh, _rh) < 0.7 * (_lh + _rh), "{} / {}".format(_lh, _rh))
    _max_grp = max(_hi._group_h(g) for c in cats for g in c.groups)
    check("两栏高度差不超过最大的一个子分组（只在子分组边界换栏，这是最小粒度）",
          abs(_lh - _rh) <= _max_grp, "{} / {}，最大子分组 {}".format(_lh, _rh, _max_grp))
    check("分栏不拆散权限子分组（两栏子分组总数 = 原总数）",
          sum(len(b.groups) for b in left + right) == sum(len(c.groups) for c in cats))
    split_cats = [b.cat.title for b in right if b.cont]
    check("被拆开的大类在右栏标了「续」且只拆一个", len(split_cats) <= 1, str(split_cats))
    check("现在没有大类被拆到两栏", split_cats == [], str(split_cats))
    _b = max(_lh, _rh)
    check("矮的一栏匀行距后两栏底边对齐",
          all(_hi.u(_hi._col_h(c)) + sum(_hi.stretch_px(c, _b)) == _hi.u(_b) for c in (left, right)),
          "{} / {}".format(_lh, _rh))
    check("差太多时不硬拉", sum(_hi.stretch_px(left, _lh + 1000)) == 0)
    check("左栏从第一个大类开始", left and left[0].cat.title == cats[0].title and not left[0].cont)
    hcolors = set(c for _n, c in (him.getcolors(1 << 22) or []))
    check("头部是 #ffdd44 柠檬黄", (255, 221, 68) in hcolors)
    check("权限标签是 #ffe98a", (255, 233, 138) in hcolors)
    check("卡片底色 #fffdf3", (255, 253, 243) in hcolors)
    check("默认主题是 lemon", _hi.render_help.__kwdefaults__["theme"] == "lemon")
    runs = _hi.cmd_runs("/替换 <日期> <时间> <cn1> <cn2> [Nh]")
    check("指令着色：命令 / 必填 / 可选 分得开",
          [k for _t, k in runs if k != "sp"] == ["cmd", "arg", "arg", "arg", "arg", "opt"], str(runs))
    runs = _hi.cmd_runs("/chu server rin|lx")
    check("指令着色：rin|lx 拆成 字面量 分隔符 字面量",
          [k for _t, k in runs if k != "sp"] == ["cmd", "lit", "lit", "sep", "lit"], str(runs))
    runs = _hi.cmd_runs("/添加群白名单 <群号> / /移除群白名单 <群号>")
    check("指令着色：两条指令之间的 / 是分隔符",
          [k for _t, k in runs if k != "sp"] == ["cmd", "arg", "sep", "cmd", "arg"], str(runs))
    check("大类顺序：计算类 / 冲榜排表 / 中二节奏 / 通用 / 管理",
          [c.title for c in cats] == ["计算类", "冲榜排表", "中二节奏", "通用", "管理"],
          str([c.title for c in cats]))
    check("冲榜排表下有三个权限子分组",
          [g.title for g in cats[1].groups] == ["所有人", "群主 / 群管理员", "bot 主 / bot 管理员"],
          str([g.title for g in cats[1].groups]))
    check("计算类只有 2 条且不分权限", len(cats[0].groups) == 1
          and len(cats[0].groups[0].items) == 2, str(len(cats[0].groups[0].items)))
    check("/dzex 说明写的是 30 档",
          "30 档" in cats[0].groups[0].items[1][1], cats[0].groups[0].items[1][1])
    check("「/确认」不再单列",
          not any(cmd.strip() == "/确认" for g in cats[1].groups for cmd, _d in g.items))
    check("车牌检测归在冲榜排表里",
          any("车牌检测" in cmd for g in cats[1].groups for cmd, _d in g.items))
    check(" /dz 归在计算类里",
          any(cmd.startswith("/dz ") for cmd, _d in cats[0].groups[0].items))
    check("/help 在通用类里",
          any(cmd == "/help" for g in cats[3].groups for cmd, _d in g.items))
    check("/bye 在通用类的群管子分组里，不在冲榜排表",
          any(g.title == "群主 / 群管理员" and any(c.startswith("/bye") for c, _d in g.items)
              for g in cats[3].groups)
          and not any(c.startswith("/bye") for g in cats[1].groups for c, _d in g.items))
    check("总共 28 条", n_items == 28, str(n_items))
    _adm = [c for g in cats[4].groups for c, _d in g.items]
    check("管理类：群统计 / PJSK 统计开关 / 白名单 / 管理员，标明仅 bot 侧",
          [c.split()[0] for c in _adm] == ["/群统计", "/pjsk统计", "/群白名单开启", "/添加群白名单",
                                           "/adminlist", "/addadmin"] and "bot 主" in cats[4].hint, str(_adm))
    check("白名单 / 管理员指令不再混在冲榜排表里",
          not any("白名单" in c or "admin" in c for g in cats[1].groups for c, _d in g.items))
    check("私聊 /退群 <群号> 不进指令表",
          not any(c.startswith("/退群") for cc in cats for g in cc.groups for c, _d in g.items))
    check("/status 在通用 › 所有人，紧跟 /help",
          [c for c, _d in cats[3].groups[0].items][:2] == ["/help", "/status"],
          str([c for c, _d in cats[3].groups[0].items]))
    chu_items = [cmd for g in cats[2].groups for cmd, _d in g.items]
    check("中二节奏 5 条：/chub50 起、含 /chu server、/chutheme、/rin bind、/lx bind（带空格），无 /chubind，且只有一个子分组",
          len(cats[2].groups) == 1 and len(chu_items) == 5
          and chu_items[0].startswith("/chub50")
          and any(c.startswith("/chutheme") for c in chu_items)
          and any(c.startswith("/rin bind ") for c in chu_items)
          and any(c.startswith("/lx bind ") for c in chu_items)
          and not any(c.startswith("/chubind") for c in chu_items),
          str(chu_items))
    check("中二节奏对所有人开放", "所有人" in getattr(cats[2], "hint", ""))
    check("指令表里没有会被别的 bot 抢答的 /b50",
          not any(cmd.split()[0].lower() in ("/b50", "/b30") for c in cats for g in c.groups
                  for cmd, _d in g.items))
    check("「把填好的排表 xlsx 发到群里」不在指令列表里",
          not any("xlsx" in cmd for g in cats[1].groups for cmd, _d in g.items))
    create_desc = next(d for g in cats[1].groups for c, d in g.items if c.startswith("/创建排表"))
    check("导入用法写进了 /创建排表 的说明", "xlsx" in create_desc and "自动导入" in create_desc,
          create_desc)

    print("== 18. 加固点（Claude review 版新增） ==")
    from main import cq_unescape, resp_ok

    check("CQ 转义会还原", cq_unescape("&#91;1&#93;&#44;&amp;") == "[1],&", cq_unescape("&#91;1&#93;"))
    check("resp_ok 认可 retcode 0", resp_ok({"retcode": 0, "status": "ok"}))
    check("resp_ok 拒绝 timeout", resp_ok({"retcode": -1, "status": "timeout"}) is False)
    check("resp_ok 拒绝 failed", resp_ok({"retcode": 0, "status": "failed"}) is False)

    # 待确认 TTL：过期的静默作废（测试直接构造 cfg，不会合并 DEFAULTS，所以要手动开）
    bot.cfg["pending_ttl"] = 120
    bot._pending_leave[str(GID)] = {"user_id": "100000001", "ts": time.time() - 10_000}
    bot._pending_clear[str(GID)] = {"user_id": "100000001", "ts": time.time() - 10_000}
    bot._purge_expired_pending()
    check("过期的退群确认被清掉", str(GID) not in bot._pending_leave)
    check("过期的清表确认被清掉", str(GID) not in bot._pending_clear)

    # /确认 权限：普通成员不能替别人确认清表，也不会把待确认吞掉
    ev_norm = {"user_id": "2002", "sender": {"role": "member"}}
    db.set_member(GID, "2002", "ordinary")
    bot._pending_clear[str(GID)] = {"user_id": "100000001", "ts": time.time()}
    conn.replies.clear()
    asyncio.run(bot._handle_confirm(ev_norm, conn, GID, "2002"))
    check("普通人 /确认 清表被拒", "只有群主、群管理员、bot 主或 bot 管理员" in conn.last,
          conn.last[:60])
    check("待确认没被无权限的人吞掉", str(GID) in bot._pending_clear)

    # 指令表图片会缓存，第二次不再重新渲染
    b64_a = asyncio.run(bot._help_image_b64())
    b64_b = asyncio.run(bot._help_image_b64())
    check("指令表图片有缓存", b64_a is b64_b and b64_a.startswith("base64://"),
          str(b64_a[:20]))

    # 换日班表：没有连接时不记日期，下一分钟还会重试
    bot._daily_date = D5
    bot.hub = None
    check("没连接时不发也不记日期",
          asyncio.run(bot.run_daily(D5 + timedelta(days=1))) == 0 and bot._daily_date == D5,
          str(bot._daily_date))

    # 有权的人确认清表能正常执行（放最后，会把数据清掉）
    bot._pending_clear[str(GID)] = {"user_id": "100000001", "ts": time.time()}
    ev_priv = {"user_id": "100000001", "sender": {"role": "member"}}
    conn.replies.clear()
    asyncio.run(bot._handle_confirm(ev_priv, conn, GID, "100000001"))
    check("有权限的人能确认清表", "已清除本群排表" in conn.last, conn.last[:60])

    print("== 19. B50 皮肤与 /chutheme 主题存储 ==")
    import b50_image as bi
    from chuni_server_store import DEFAULT_THEME, ServerBindStore

    check("默认主题是 aurora", bi.DEFAULT_THEME == "aurora" and DEFAULT_THEME == "aurora")
    check("resolve_theme 支持中英文别名",
          bi.resolve_theme("极光") == "aurora"
          and bi.resolve_theme("冰晶") == "crystal"
          and bi.resolve_theme("波普") == "pop"
          and bi.resolve_theme("8bit") == "pixel"
          and bi.resolve_theme("墨韵") == "washi"
          and bi.resolve_theme("白昼") == "paper"
          and bi.resolve_theme("原版") == "paper"
          and bi.resolve_theme("unknown") is None)
    st_path = Path(tempfile.mkdtemp(prefix="bstore-")) / "bind.json"
    st = ServerBindStore(st_path)
    check("未设置主题返回默认 aurora", st.get_theme("10001") == "aurora")
    st.set_server("10001", "lx")
    st.set_theme("10001", "crystal")
    st2 = ServerBindStore(st_path)
    check("主题持久化且不破坏 server", st2.get_theme("10001") == "crystal" and st2.get_server("10001") == "lx")

    sample = bi.B50(
        name="TestPlayer",
        b30=[bi.Chart(title="Titania", mid=2171, level_index=2, level="13+", ds=13.8,
                      score=1007762, ra=15.82, fc="fullcombo")],
        n20=[bi.Chart(title="テトリス", mid=2800, level_index=3, level="14", ds=14.2,
                      score=1009000, ra=16.35, fc="alljustice")],
        source="测试", updated="2026-12-16 21:00",
    )
    out_dir = Path(tempfile.mkdtemp(prefix="b50t-"))
    for tid in bi.THEMES:
        tp = bi.render_b50(out_dir / f"{tid}.jpg", sample, theme=tid)
        check(f"主题 {tid} 离线出图成功", tp.is_file() and tp.stat().st_size > 30000, str(tp.stat().st_size))
    empty_sample = bi.B50(name="EmptyN20", b30=sample.b30, n20=[], source="测试")
    ep = bi.render_b50(out_dir / "empty.jpg", empty_sample, theme="crystal")
    check("N20 为空可正常出图", ep.is_file() and ep.stat().st_size > 20000)

    db.close()
    print()
    print(f"断言通过 {PASS}，失败 {len(FAIL)}")
    for item in FAIL:
        print(f"  - {item}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
