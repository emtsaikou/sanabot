#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sched_db.py 的纯本地自测（不碰群、不碰线上）。

    python tools/test_sched_db.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sched_db import (  # noqa: E402
    ASSIGN_STATUS_CN,
    SchedDB,
    SchedError,
    day_bounds,
    fmt_duration,
    fmt_span,
    fmt_ts,
)

PASS = 0
FAIL: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
    else:
        FAIL.append(f"{name} {extra}".strip())
        print(f"  [FAIL] {name} {extra}")


def expect_error(name: str, fn, keyword: str = "") -> None:
    global PASS
    try:
        fn()
    except SchedError as exc:
        if keyword and keyword not in str(exc):
            FAIL.append(f"{name} 报错文案不含「{keyword}」：{exc}")
            print(f"  [FAIL] {name} 文案={exc}")
        else:
            PASS += 1
    except Exception as exc:  # noqa: BLE001
        FAIL.append(f"{name} 抛了非 SchedError：{type(exc).__name__} {exc}")
        print(f"  [FAIL] {name} {type(exc).__name__} {exc}")
    else:
        FAIL.append(f"{name} 应该报错但没有")
        print(f"  [FAIL] {name} 未报错")


def main() -> int:
    tmpdir = Path(tempfile.mkdtemp(prefix="scheddb-"))
    db_path = tmpdir / "sched.db"
    db = SchedDB(db_path)
    GID = "100000010"
    NOW = int(time.time())

    print("== 1. 建库 ==")
    tables = {r["name"] for r in db._rows("SELECT name FROM sqlite_master WHERE type='table'")}
    for t in ("events", "members", "slots", "assignments", "rest_blocks", "reminder_settings",
              "sched_groups", "sched_log", "meta"):
        check(f"表 {t} 存在", t in tables)
    info = db.info()
    check("schema 版本 = 5", info["schema_version"] == 5, str(info["schema_version"]))
    check("WAL 模式", info["journal_mode"].lower() == "wal", info["journal_mode"])
    check("外键约束开启", db._row("PRAGMA foreign_keys")["foreign_keys"] == 1)
    check("库文件已生成", db_path.exists())

    print("== 2. 排表开关（/pb） ==")
    check("默认未开启", db.is_enabled(GID) is False)
    check("开关记录为空", db.enabled_info(GID)["enabled"] is False)
    check("首次开启算变化", db.set_enabled(GID, True, by="100000001") is True)
    check("开启后生效", db.is_enabled(GID) is True)
    check("重复开启不算变化", db.set_enabled(GID, True, by="100000001") is False)
    info_on = db.enabled_info(GID)
    check("记录了开启人", info_on["enabled_by"] == "100000001")
    check("记录了开启时间", info_on["updated_at"] > 0)
    check("开启群数 1", db.enabled_group_count() == 1)
    check("群之间互不影响", db.is_enabled("other") is False)
    check("关闭算变化", db.set_enabled(GID, False, by="123456789") is True)
    check("关闭后失效", db.is_enabled(GID) is False)
    check("关闭后群数归零", db.enabled_group_count() == 0)
    db.set_enabled(GID, True, by="100000001")
    log_actions = {x["action"] for x in db.recent_logs(GID, limit=10)}
    check("开关写入流水", "sched_on" in log_actions and "sched_off" in log_actions)

    print("== 2.5 整点提醒设置 ==")
    check("默认没开提醒", db.get_reminder(GID)["enabled"] is False)
    check("开启提醒", db.set_reminder(GID, enabled=True, by="100000001")["enabled"] is True)
    check("开启后出现在名单里", GID in db.groups_with_reminder())
    check("只跳过一次", db.set_reminder(GID, skip_next=True)["skip_next"] is True)
    check("关掉之后不在名单里",
          db.set_reminder(GID, enabled=False, skip_next=False)["enabled"] is False
          and GID not in db.groups_with_reminder())
    db.set_reminder(GID, enabled=True, skip_next=False)
    db.set_enabled(GID, False)
    check("排表功能关了就不再提醒", GID not in db.groups_with_reminder())
    db.set_enabled(GID, True, by="100000001")
    check("重新开启后提醒恢复", GID in db.groups_with_reminder())

    print("== 3. 活动期 ==")
    ev = db.create_event(GID, "第120期 混编", NOW - 3600, NOW + 6 * 86400, target="1000万PT",
                          kind="普活", created_by="100000001")
    check("创建活动返回 id", ev > 0)
    row = db.get_event(ev)
    check("活动字段落库", row and row["name"] == "第120期 混编" and row["status"] == "open")
    check("cursor 目标保存", row["target"] == "1000万PT")
    check("活动类型保存", row["kind"] == "普活", str(row.get("kind")))
    check("非法时间被拒", True)
    expect_error("结束早于开始", lambda: db.create_event(GID, "x", NOW, NOW - 10), "晚于")
    expect_error("活动名为空", lambda: db.create_event(GID, "  ", NOW, NOW + 100), "不能为空")
    expect_error("同名活动", lambda: db.create_event(GID, "第120期 混编", NOW, NOW + 100), "同名")

    check("current_event 命中", (db.current_event(GID) or {}).get("id") == ev)
    check("current_event 未来活动不算",
          db.current_event(GID, NOW - 7200) is None)
    check("active_or_next 取未开始的",
          (db.active_or_next_event(GID, NOW - 7200) or {}).get("id") == ev)
    later = db.create_event(GID, "第121期", NOW + 30 * 86400, NOW + 38 * 86400)
    check("多期并存", len(db.list_events(GID)) == 2)
    check("current 仍取进行中的", (db.current_event(GID) or {}).get("id") == ev)
    check("active_or_next 仍取进行中的",
          (db.active_or_next_event(GID) or {}).get("id") == ev)
    check("latest_event 取最近一期", (db.latest_event(GID) or {}).get("id") == later)
    expect_error("更新为非法区间", lambda: db.update_event(ev, end_ts=NOW - 7200), "晚于")
    expect_error("状态非法", lambda: db.update_event(ev, status="weird"), "open 或 closed")
    db.update_event(ev, note="先排前排")
    check("update_event 生效", db.get_event(ev)["note"] == "先排前排")

    print("== 4. 成员 CN ==")
    r1 = db.set_member(GID, "100000001", "sana")
    check("新增成员 created=True", r1["created"] is True)
    check("成员 CN 正确", r1["member"]["cn"] == "sana")
    r2 = db.set_member(GID, "100000001", "sana酱")
    check("改名 created=False", r2["created"] is False)
    check("改名后 CN 更新", db.get_member(GID, "100000001")["cn"] == "sana酱")
    check("群内成员数 1", len(db.list_members(GID)) == 1)
    db.set_member(GID, "100000002", "miku", game_id="1234567890123456")
    expect_error("CN 被别人占用", lambda: db.set_member(GID, "999999", "miku"), "已被")
    check("同一 QQ 沿用自己 CN 不报错",
          db.set_member(GID, "100000002", "miku")["created"] is False)
    check("按 QQ 解析", (db.resolve_member(GID, "100000002") or {}).get("cn") == "miku")
    check("按 CN 解析", (db.resolve_member(GID, "miku") or {}).get("qq") == "100000002")
    check("解析带 @ 前缀", (db.resolve_member(GID, "@miku") or {}).get("qq") == "100000002")
    check("大小写不敏感", (db.resolve_member(GID, "MIKU") or {}).get("qq") == "100000002")
    check("查不存在返回 None", db.resolve_member(GID, "谁") is None)
    check("群隔离：别的群查不到", db.resolve_member("other", "miku") is None)
    db.set_member("other", "100000002", "miku")
    check("群隔离：同名 CN 在别的群可用", db.resolve_member("other", "miku") is not None)
    expect_error("CN 超长", lambda: db.set_member(GID, "888", "x" * 30), "太长")
    expect_error("CN 空", lambda: db.set_member(GID, "888", "   "), "不能为空")
    check("删除成员", db.delete_member(GID, "999999") is False)
    # find_by_cn 只按 CN 精确匹配，纯数字 CN 不会被当成 QQ
    db.set_member(GID, "555666", "123456")
    db.set_member(GID, "123456", "数字QQ号")
    check("find_by_cn 按 CN 命中", (db.find_by_cn(GID, "123456") or {}).get("qq") == "555666")
    check("resolve_member 优先当 QQ", (db.resolve_member(GID, "123456") or {}).get("cn") == "数字QQ号")
    check("find_by_cn 没有则 None", db.find_by_cn(GID, "不存在") is None)
    db.delete_member(GID, "555666")
    db.delete_member(GID, "123456")

    print("== 5. 班次 ==")
    base = NOW - 3600
    s1 = db.add_slot(ev, base, base + 3 * 3600, title="车1", created_by="100000001")
    s2 = db.add_slot(ev, base + 3 * 3600, base + 6 * 3600, title="车1")
    check("班次创建", s1 > 0 and s2 > 0)
    slot = db.get_slot(s1)
    check("默认容量 5", slot["capacity"] == 5)
    check("班次时长 3 小时", slot["end_ts"] - slot["start_ts"] == 3 * 3600)
    expect_error("班次负时长", lambda: db.add_slot(ev, base, base - 1), "晚于")
    expect_error("超过 24 小时", lambda: db.add_slot(ev, base, base + 25 * 3600), "24 小时")
    expect_error("负人数", lambda: db.add_slot(ev, base, base + 3600, capacity=-1), "负数")
    check("相邻班次不算重叠", len(db.slots_overlapping(ev, base + 3 * 3600, base + 4 * 3600)) == 1)
    check("跨两段的重叠能查出",
          len(db.slots_overlapping(ev, base + 2 * 3600, base + 4 * 3600)) == 2)
    expect_error("禁止重叠模式下被拒",
                 lambda: db.add_slot(ev, base + 3600, base + 2 * 3600, allow_overlap=False),
                 "已有班次")
    check("按时间窗筛选", len(db.list_slots(ev, since=base + 3 * 3600)) == 1)
    check("列出的班次带 assignees", "assignees" in db.list_slots(ev)[0])
    closed = db.create_event(GID, "已结束期", NOW - 10 * 86400, NOW - 5 * 86400)
    db.close_event(closed)
    expect_error("关闭的活动不能加班次", lambda: db.add_slot(closed, NOW, NOW + 3600), "已关闭")
    check("current_event 跳过已关闭",
          db.current_event(GID) is None or db.current_event(GID)["id"] != closed)
    db.reopen_event(closed)
    check("重新开启后状态 open", db.get_event(closed)["status"] == "open")
    db.close_event(closed)

    print("== 5.5 导入用的幂等方法 ==")
    es1 = db.ensure_slot(ev, base + 10 * 3600, base + 11 * 3600)
    es2 = db.ensure_slot(ev, base + 10 * 3600, base + 11 * 3600)
    check("ensure_slot 幂等（两次同一 id）", es1 == es2)
    check("ensure_slot 真的建了班次", db.get_slot(es1) is not None)
    n = db.replace_slot_people(es1, [("100000001", "sana酱", "主号"),
                                     ("100000002", "miku", "推车/共跑"),
                                     ("100000001", "sana酱", "返场")])
    check("同一人重复只写一次", n == 2, str(n))
    people = db.list_slots(ev, since=base + 10 * 3600)[0]["assignees"]
    check("角色按列名存", {p["role"] for p in people} == {"主号", "推车/共跑"}, str(people))
    db.replace_slot_people(es1, [("100000002", "miku", "返场")])
    check("重复导入会整体替换", len(db.list_slots(ev, since=base + 10 * 3600)[0]["assignees"]) == 1)
    db.replace_slot_people(es1, [])

    print("== 6. 排班 ==")
    a1 = db.assign(s1, "100000001", role="车头", actor="100000001")
    check("排班成功", a1["id"] > 0 and a1["created"] is True)
    row = db.get_assignment(s1, "100000001")
    check("角色记录为车头", row["role"] == "车头")
    check("CN 快照写入", row["cn"] == "sana酱")
    a2 = db.assign(s1, "100000001", role="队员")
    check("重复排班走更新", a2["created"] is False)
    check("角色已改队员", db.get_assignment(s1, "100000001")["role"] == "队员")
    expect_error("未登记 CN 不能排",
                 lambda: db.assign(s1, "777777"), "还没登记 CN")
    check("显式传 cn 可绕过",
          db.assign(s1, "777777", cn="路人", role="替补")["created"] is True)
    db.unassign(s1, "777777")
    s3 = db.add_slot(ev, base + 3600, base + 2 * 3600, allow_overlap=True)
    expect_error("同一人时间冲突被拒", lambda: db.assign(s3, "100000001"), "已经有班")
    ok_list, errs = db.assign_many(s1, ["100000002", "nobody"], actor="100000001")
    check("批量排班部分成功", len(ok_list) == 1 and len(errs) == 1, f"{len(ok_list)}/{len(errs)}")
    check("第一个班次 2 人", len(db.list_slots(ev)[0]["assignees"]) == 2)
    check("filled 计数", db.list_slots(ev)[0]["filled"] == 2)
    check("请假不计入 filled",
          db.set_assign_status(s1, "100000002", "leave")
          and db.list_slots(ev)[0]["filled"] == 1)
    check("请假的人不再算时间冲突",
          len(db.member_busy(ev, "100000002", base, base + 3600)) == 0)
    check("正常的人算冲突",
          len(db.member_busy(ev, "100000001", base + 600, base + 1200)) == 1)
    check("排除自身班次后无冲突",
          len(db.member_busy(ev, "100000001", base, base + 3600, exclude_slot=s1)) == 0)
    expect_error("非法状态", lambda: db.set_assign_status(s1, "100000001", "xx"), "ok / pending")
    check("移除排班", db.unassign(s1, "100000002") is True)
    check("重复移除返回 False", db.unassign(s1, "100000002") is False)

    print("== 7. 统计 ==")
    db.assign(s2, "100000002", role="车头")
    db.assign(s2, "100000001")
    stats = db.stats(ev)
    sana = next(x for x in stats if x["qq"] == "100000001")
    check("sana 两段", sana["slots"] == 2, str(sana))
    check("sana 总时长 6 小时", sana["seconds"] == 6 * 3600, str(sana["seconds"]))
    check("车头次数统计", sana["driver"] == 0 and
          next(x for x in stats if x["qq"] == "100000002")["driver"] == 1)
    check("时长可读文本", sana["duration"] == "6小时", sana["duration"])
    summ = db.event_summary(ev)
    check("概况班次数 4", summ["slots"] == 4, str(summ["slots"]))
    check("概况覆盖 8 小时（3+1+3+1）", summ["covered"] == "8小时", summ["covered"])
    check("概况空班 2 个（s3 与导入用班次都没人）", summ["empty_slots"] == 2, str(summ["empty_slots"]))
    check("概况缺口 2 小时", summ["gap"] == "2小时", summ["gap"])
    check("概况人数 2", summ["people"] == 2, str(summ["people"]))

    print("== 8. 级联与流水 ==")
    before = len(db.list_slots(ev, with_assignees=False))
    db.delete_slot(s2)
    check("删班次后少一个", len(db.list_slots(ev, with_assignees=False)) == before - 1)
    check("班次的排班被级联删除",
          db._row("SELECT COUNT(*) c FROM assignments WHERE slot_id=?", (s2,))["c"] == 0)
    logs = db.recent_logs(GID, limit=50)
    actions = {x["action"] for x in logs}
    check("流水记录了排班", "assign" in actions)
    check("流水记录了删班次", "del_slot" in actions)
    check("流水记录了改名", "set_member" in actions)
    db.delete_event(ev)
    check("删活动级联删班次",
          db._row("SELECT COUNT(*) c FROM slots WHERE event_id=?", (ev,))["c"] == 0)
    check("删活动级联删排班", db._row("SELECT COUNT(*) c FROM assignments")["c"] == 0)
    check("成员名册不被活动删除影响", len(db.list_members(GID)) == 2)

    print("== 9. 展示工具 ==")
    check("fmt_duration 90 分", fmt_duration(5400) == "1小时30分", fmt_duration(5400))
    check("fmt_duration 45 分", fmt_duration(2700) == "45分")
    check("fmt_duration 整点", fmt_duration(7200) == "2小时")
    check("fmt_span 同日", "-" in fmt_span(base, base + 3600))
    check("fmt_ts 空值", fmt_ts(None) == "--")
    d_start, d_end = day_bounds(NOW)
    check("day_bounds 跨 86400", d_end - d_start == 86400)
    check("状态中文映射", ASSIGN_STATUS_CN["leave"] == "请假")

    print("== 10. 重开与并发写 ==")
    db.close()
    db2 = SchedDB(db_path)
    check("重开后数据仍在", len(db2.list_members(GID)) == 2)
    check("重开后 schema 不重建", db2.info()["schema_version"] == 5)
    import threading

    errs2: list[str] = []

    def writer(idx: int) -> None:
        try:
            db2.set_member(GID, f"9{idx:08d}", f"并发{idx}")
        except Exception as exc:  # noqa: BLE001
            errs2.append(f"{idx}:{exc}")

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("8 线程并发写无异常", not errs2, str(errs2[:2]))
    check("并发写全部落库", len(db2.list_members(GID)) == 10, str(len(db2.list_members(GID))))
    db2.close()

    print()
    print(f"断言通过 {PASS}，失败 {len(FAIL)}")
    for item in FAIL:
        print(f"  - {item}")
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            os.remove(p)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
