#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模拟 OneBot v11 客户端，用于端到端自测。

用法：
    bash scripts/e2e.sh          # 清理旧产物、挑空闲端口、启动 bot、跑本脚本

手动跑：先 ``python main.py -c tools/test.config.json --port 18080``，再运行本脚本；
端口不是 18080 时用环境变量 ``MOCK_PORT`` 指定。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import sqlite3
import sys
import zipfile
import time
from datetime import date, timedelta
from pathlib import Path

from aiohttp import ClientSession

WS_URL = "ws://127.0.0.1:{}/onebot/v11/ws".format(os.environ.get("MOCK_PORT", "18080"))
SELF_ID = 10000
TOOLS = Path(__file__).resolve().parent
GROUP_ID = 987654321
ORIGINAL_NAME = "王者荣耀开黑群"

ADMIN = 20001
OWNER = 20002
MEMBER = 20003
SUPER = 100000001  # 白名单用户，群内只是普通成员
NEW_ADMIN = 123456789  # 测试里临时加的管理员

set_name_calls: list[str] = []
left_groups: list[int] = []
add_requests: list[dict] = []
apply_requests: list[dict] = []
upload_calls: list[dict] = []
forward_calls: list[dict] = []
private_msgs: list[dict] = []   # send_private_msg / send_private_forward_msg
image_msgs: list[str] = []
replies: list[str] = []
mid = 1000
last_action = 0.0               # 上次收到 bot 调用的时刻
QUIET = 0.2                     # bot 这么久没有新调用，就当这条消息处理完了
QUIET_SLOW = 1.2                # 出图、退群这类中间会停顿的操作：至少有过一次调用，且安静这么久


async def settle(limit: float) -> None:
    """等 bot 处理完刚发的消息，最多 limit 秒。"""
    start = time.monotonic()
    slow = limit >= 1.0
    while time.monotonic() - start < limit:
        await asyncio.sleep(0.02)
        if slow and last_action <= start:
            continue                # 一直没有动静就等满
        if time.monotonic() - max(start, last_action) >= (QUIET_SLOW if slow else QUIET):
            return


def make_event(user_id: int, role: str, text: str) -> dict:
    global mid
    mid += 1
    return {
        "time": int(time.time()),
        "self_id": SELF_ID,
        "post_type": "message",
        "message_type": "group",
        "sub_type": "normal",
        "message_id": mid,
        "group_id": GROUP_ID,
        "user_id": user_id,
        "raw_message": text,
        "font": 0,
        "sender": {"user_id": user_id, "nickname": f"u{user_id}", "role": role},
        "message": [{"type": "text", "data": {"text": text}}],
    }


def inject_cells(blob: bytes, sheet_name: str, cells: dict) -> bytes:
    """在模板某个 sheet 里塞几个文本单元格，模拟用户填表（只加单元格，不动别的）。"""
    src = zipfile.ZipFile(io.BytesIO(blob))
    workbook = src.read("xl/workbook.xml").decode("utf-8")
    names = re.findall(r'<sheet name="([^"]+)"', workbook)
    if sheet_name not in names:
        raise AssertionError(f"模板里没有 sheet {sheet_name}，实际 {names}")
    part = "xl/worksheets/sheet{}.xml".format(names.index(sheet_name) + 1)
    xml = src.read(part).decode("utf-8")
    for ref, value in cells.items():
        row = re.sub(r"\D", "", ref)
        m = re.search(r'<row r="%s"[^>]*>.*?</row>' % row, xml, re.S)
        if not m:
            raise AssertionError(f"模板里没有第 {row} 行")
        row_xml = m.group(0)
        cell = ('<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>'
                % (ref, value))
        xml = xml.replace(row_xml, row_xml[:-len("</row>")] + cell + "</row>", 1)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = xml.encode("utf-8") if item.filename == part else src.read(item.filename)
            dst.writestr(item, data)
    return out.getvalue()


class MockServer:
    """维护群名状态，并按 OneBot 规范回应 action。"""

    def __init__(self) -> None:
        self.group_name = ORIGINAL_NAME
        self.bot_role = "admin"  # 机器人自身在该群的角色
        self.groups: set[int] = {GROUP_ID}  # bot 当前所在的群，测试里可增删
        self.fail_upload = False  # True 时模拟 upload_group_file 失败
        self.reply_file_b64 = ""  # get_group_file_url 返回的文件内容（base64）

    def handle_action(self, payload: dict) -> dict:
        global last_action
        last_action = time.monotonic()
        action = payload.get("action")
        params = payload.get("params") or {}
        echo = payload.get("echo")
        ok = {"status": "ok", "retcode": 0, "data": None, "echo": echo}

        if action == "get_group_info":
            ok["data"] = {"group_id": GROUP_ID, "group_name": self.group_name, "member_count": 42}
        elif action == "set_group_name":
            self.group_name = params.get("group_name", "")
            set_name_calls.append(self.group_name)
            print(f"  [API] set_group_name -> {self.group_name}")
        elif action == "get_group_member_info":
            uid = params.get("user_id")
            if uid == SELF_ID:
                role = self.bot_role
            else:
                role = "owner" if uid == OWNER else "admin" if uid == ADMIN else "member"
            ok["data"] = {"group_id": GROUP_ID, "user_id": uid, "role": role}
        elif action == "send_group_msg":
            msg = params.get("message", "")
            if isinstance(msg, list):
                parts = []
                for seg in msg:
                    stype = seg.get("type")
                    if stype == "image":
                        image_msgs.append(str((seg.get("data") or {}).get("file", "")))
                        parts.append("<图片>")
                    elif stype == "at":
                        parts.append("@" + str((seg.get("data") or {}).get("qq", "")))
                    else:
                        parts.append(str((seg.get("data") or {}).get("text", "")))
                text_out = "".join(parts)
                replies.append(text_out)
                print(f"  [回复] {text_out}")
            else:
                replies.append(msg)
                print(f"  [回复] {msg}")
        elif action == "set_group_leave":
            left_groups.append(params.get("group_id"))
            print(f"  [API] set_group_leave -> {params.get('group_id')}")
        elif action == "get_group_list":
            ok["data"] = [{"group_id": g, "group_name": f"群{g}", "member_count": 42} for g in sorted(self.groups)]
        elif action in ("send_private_msg", "send_private_forward_msg"):
            private_msgs.append({"action": action, **params})
            if action == "send_private_msg" and isinstance(params.get("message"), list):
                private_msgs[-1]["message"] = "".join(
                    str(seg["data"].get("text", "")) for seg in params["message"])
            print(f"  [API] {action} -> {params.get('user_id')}")
        elif action == "set_group_add_request":
            add_requests.append(params)
            print(f"  [API] set_group_add_request -> {params}")
        elif action == "upload_group_file":
            upload_calls.append(params)
            source = "base64" if str(params.get("file", "")).startswith("base64://") else "path"
            print(f"  [API] upload_group_file name={params.get('name')} source={source}"
                  f"{' [模拟失败]' if self.fail_upload else ''}")
            if self.fail_upload:
                return {"status": "failed", "retcode": 1200, "data": None,
                        "message": "upload failed", "wording": "模拟失败", "echo": echo}
        elif action == "send_group_forward_msg":
            forward_calls.append(params)
            nodes = params.get("messages") or []
            print(f"  [API] send_group_forward_msg 合并转发 {len(nodes)} 个节点："
                  + "、".join(str(n.get("data", {}).get("name", "?")) for n in nodes))
        elif action == "get_group_file_url":
            ok["data"] = {"url": "base64://" + self.reply_file_b64} if self.reply_file_b64 else {}
            print(f"  [API] get_group_file_url -> {'有内容' if self.reply_file_b64 else '空'}")
        elif action in ("send_group_request", "group_add_request"):
            apply_requests.append(params)
            print(f"  [API] {action} -> {params}")
        elif action == "get_login_info":
            ok["data"] = {"user_id": SELF_ID, "nickname": "sana"}
        elif action == "get_status":
            ok["data"] = {"online": True, "good": True}
        elif action == "get_version_info":
            ok["data"] = {"app_name": "MockBot", "app_version": "1.0"}
        elif action == "get_friend_list":
            ok["data"] = [{"user_id": 1}, {"user_id": 2}, {"user_id": 3}]
        return ok


async def main() -> int:
    mock = MockServer()
    # 排表用例的日期一律相对「今天」，免得跑着跑着变成过去
    D1 = date.today() + timedelta(days=1)
    D2 = D1 + timedelta(days=1)
    WK = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    M1, M2 = "{}/{}".format(D1.month, D1.day), "{}/{}".format(D2.month, D2.day)
    # 回执里走 %Y/%m/%d（补零），表格单元格里是未补零的，两种各准备一份
    Y1 = "{}/{:02d}/{:02d}".format(D1.year, D1.month, D1.day)
    Y2 = "{}/{:02d}/{:02d}".format(D2.year, D2.month, D2.day)
    U1 = "{}/{}/{}".format(D1.year, D1.month, D1.day)
    S1 = "{}-{} {}".format(D1.month, D1.day, WK[D1.weekday()])
    S2 = "{}-{} {}".format(D2.month, D2.day, WK[D2.weekday()])
    WD1 = WK[D1.weekday()]
    failures: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        print(f"{'PASS' if cond else 'FAIL'}  {name}")
        if not cond:
            failures.append(f"{name} {detail}".strip())
            if detail:
                print(f"      {detail}"[:300])

    async with ClientSession() as session:
        async with session.ws_connect(
            WS_URL,
            headers={"X-Self-ID": str(SELF_ID), "X-Client-Role": "Universal"},
        ) as ws:
            print(f"已连接 {WS_URL}")

            async def reader() -> None:
                async for msg in ws:
                    if msg.type.name != "TEXT":
                        continue
                    data = json.loads(msg.data)
                    if "action" in data:
                        await ws.send_str(json.dumps(mock.handle_action(data), ensure_ascii=False))

            reader_task = asyncio.create_task(reader())

            async def send(user_id: int, role: str, text: str, wait: float = 0.4) -> None:
                print(f">>> [{role}:{user_id}] {text}")
                await ws.send_str(json.dumps(make_event(user_id, role, text), ensure_ascii=False))
                await settle(wait)

            async def send_segments(segments: list, user_id: int = SUPER,
                                    role: str = "member", wait: float = 0.8) -> None:
                ev = make_event(user_id, role, "")
                ev["message"] = segments
                ev["raw_message"] = "".join(
                    str(seg.get("data", {}).get("text", ""))
                    for seg in segments if seg.get("type") == "text")
                print(f">>> [seg:{role}:{user_id}] {ev['raw_message']} + @")
                await ws.send_str(json.dumps(ev, ensure_ascii=False))
                await settle(wait)

            async def send_raw(ev: dict, wait: float = 0.6) -> None:
                print(f">>> [raw] {ev.get('post_type')}/{ev.get('notice_type') or ev.get('request_type')}"
                      f" group={ev.get('group_id')}")
                await ws.send_str(json.dumps(ev, ensure_ascii=False))
                await settle(wait)

            await asyncio.sleep(0.3)

            # 1. 未开启时，管理员发车牌不生效
            await send(ADMIN, "admin", "12345")
            check("未开启时不改群名", set_name_calls == [] and mock.group_name == ORIGINAL_NAME)

            # 2. 普通成员无权开启
            await send(MEMBER, "member", "/开启车牌检测")
            check("普通成员无法开启", any("只有群主或管理员" in r for r in replies))

            # 3. 管理员开启
            await send(ADMIN, "admin", "/开启车牌检测")
            check("管理员可开启", any("车牌检测已开启" in r for r in replies))

            # 4. 普通成员发 5 位数字无效
            await send(MEMBER, "member", "55555")
            check("普通成员发数字不改群名", set_name_calls == [])

            # 5. 管理员发 5 位数字 → 改名（数字后带一个空格）
            await send(ADMIN, "admin", "12345", wait=0.8)
            check("管理员发 12345 后群名 = '12345 原群名'",
                  mock.group_name == f"12345 {ORIGINAL_NAME}")

            # 6. 群主发另一个车牌 → 替换旧前缀，不叠加
            await send(OWNER, "owner", "67890", wait=0.8)
            check("群主发 67890 后不叠加前缀",
                  mock.group_name == f"67890 {ORIGINAL_NAME}")

            # 7. 非 5 位数字不触发
            await send(ADMIN, "admin", "1234", wait=0.5)
            await send(ADMIN, "admin", "123456", wait=0.5)
            check("4 位/6 位数字不触发", mock.group_name == f"67890 {ORIGINAL_NAME}")

            # 8. 带斜杠的状态查询
            before = len(replies)
            await send(ADMIN, "admin", "/车牌检测状态")
            check("状态查询有回复", len(replies) > before and any("已开启" in r for r in replies))

            # 9. 关闭时清空已加的数字，之后再发数字无效
            await send(ADMIN, "admin", "/关闭车牌检测", wait=0.8)
            check("管理员可关闭", any("车牌检测已关闭" in r for r in replies))
            check("关闭后群名里的数字被清空", mock.group_name == ORIGINAL_NAME)
            check("关闭回执提到前缀已清空", any("前缀已清空" in r for r in replies))
            await send(ADMIN, "admin", "11111", wait=0.6)
            check("关闭后不改群名", mock.group_name == ORIGINAL_NAME)

            # 10. 数组格式消息 + 混合文本也能识别
            await send(ADMIN, "admin", "/开启车牌检测")
            await asyncio.sleep(0.3)
            event = make_event(ADMIN, "admin", "22222")
            event["message"] = [
                {"type": "at", "data": {"qq": "10000"}},
                {"type": "text", "data": {"text": " 22222 "}},
            ]
            await ws.send_str(json.dumps(event, ensure_ascii=False))
            await asyncio.sleep(0.8)
            check("at + 空格包裹的数字也能识别", mock.group_name == f"22222 {ORIGINAL_NAME}")

            # 11. 群名被管理员手动改过（不含我们加的前缀）时，关闭不应误改
            await send(ADMIN, "admin", "/关闭车牌检测", wait=0.8)
            check("再次关闭能清空前缀", mock.group_name == ORIGINAL_NAME)
            mock.group_name = "管理员手动改的群名"
            await send(ADMIN, "admin", "/开启车牌检测")
            await send(ADMIN, "admin", "/关闭车牌检测", wait=0.8)
            check("群名被手动改过时关闭不误改", mock.group_name == "管理员手动改的群名")

            # 12. 机器人自己不是管理员时，开启会带告警
            mock.bot_role = "member"
            await send(ADMIN, "admin", "/开启车牌检测", wait=0.6)
            check("bot 非管理员时开启有告警",
                  any("不是管理员" in r and "改群名会失败" in r for r in replies))

            # 13. 白名单用户（群内普通成员）与管理员同权
            mock.bot_role = "admin"
            await send(ADMIN, "admin", "/关闭车牌检测", wait=0.6)
            before = len(replies)
            await send(SUPER, "member", "/开启车牌检测", wait=0.6)
            check("白名单成员可以开启", any("车牌检测已开启" in r for r in replies[before:]))
            await send(SUPER, "member", "88888", wait=0.8)
            check("白名单成员发数字也能改群名",
                  mock.group_name == "88888 管理员手动改的群名")

            # 14. /dz 计算指令：普通成员也能用
            before = len(replies)
            await send(MEMBER, "member", "/dz 5000 500 50", wait=0.6)
            r = replies[-1] if len(replies) > before else ""
            check("dz 指令普通成员可用", "队长次数规划" in r and "当前次数：" in r)
            check("当前次数与档位：#5000（#43）", "当前次数：5000（#43）" in r)
            check("目标档位 #93", "目标：#93" in r)
            check("还需次数与天数", "还需21500次，每天500次，还需约43天" in r)
            check("距拿满 160EXP 的差额", "当前距离#160还差117EXP，还需55000次" in r)

            # 15. 普通任务的满档线是 60,000 次 / 160 EXP
            before = len(replies)
            await send(MEMBER, "member", "/dz 61700 300 10", wait=0.6)
            r = replies[-1] if len(replies) > before else ""
            check("普通任务超过 60,000 次提示已拿满", "已拿满 160 EXP（60000 次）" in r)
            check("回执无千分位逗号", "," not in r)
            check("普通任务表名正确", "普通任务" in r)

            # 16. EX 任务独立一张表（28,500 次 / 30 EXP）
            before = len(replies)
            await send(MEMBER, "member", "/dzex 5000 500 10", wait=0.6)
            r = replies[-1] if len(replies) > before else ""
            check("dzex 走 EX 表", "EX任务" in r)
            check("EX 当前档位 #8 / 目标 #18", "当前次数：5000（#8）目标：#18" in r)
            check("EX 还需 8500 次 / 17 天", "还需8500次，每天500次，还需约17天" in r)
            check("EX 距满 30EXP 的差额", "当前距离#30还差22EXP，还需23500次" in r)
            before = len(replies)
            await send(MEMBER, "member", "/dzex 34500 300 5", wait=0.6)
            r = replies[-1] if len(replies) > before else ""
            check("EX #31 之后提示已拿满 30 EXP", "已拿满 30 EXP（28500 次）" in r)
            check("EX 尾段说明不再给 EXP", "不再给 EXP" in r)
            before = len(replies)
            await send(MEMBER, "member", "/DZEX 5000 500 10", wait=0.6)
            r = replies[-1] if len(replies) > before else ""
            check("大写 /DZEX 也能用", "当前次数：5000（#8）" in r)

            # 17. ex 变体已移除、必须带斜杠、旧指令 /队长 已停用
            before = len(replies)
            await send(MEMBER, "member", "/dzex 5000 500", wait=0.5)
            check("dzex 参数不够回用法提示", any("用法" in x for x in replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "dzex 5000 500 10", wait=0.5)
            check("不带 / 的 dzex 不响应", len(replies) == before)
            before = len(replies)
            await send(MEMBER, "member", "dz 5000 500 50", wait=0.5)
            check("不带 / 的 dz 指令不响应", len(replies) == before)
            before = len(replies)
            await send(MEMBER, "member", "/队长 5000 500 50", wait=0.5)
            check("旧 /队长 指令已停用（不响应）", len(replies) == before)
            before = len(replies)
            await send(MEMBER, "member", "/DZ 5000 500 50", wait=0.6)
            r = replies[-1] if len(replies) > before else ""
            check("大写 /DZ 也能用", "当前次数：5000（#43）" in r)

            # 18. 参数异常
            before = len(replies)
            await send(MEMBER, "member", "/dz 5000 500", wait=0.5)
            check("参数不够时给用法提示", any("用法" in x for x in replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/dz 5000 0 50", wait=0.5)
            check("每天次数为 0 时报错", any("每天次数必须大于 0" in x for x in replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/dz 10000 500 0", wait=0.5)
            r = replies[-1] if len(replies) > before else ""
            check("目标 0 EXP 时不报错且提示无需刷", "无需再刷" in r)

            # 19. 全局：所有指令都必须带前缀
            before = len(replies)
            await send(ADMIN, "admin", "关闭车牌检测", wait=0.5)
            check("不带 / 的关闭指令不响应", len(replies) == before)
            before = len(replies)
            await send(ADMIN, "admin", "车牌检测状态", wait=0.5)
            check("不带 / 的状态查询不响应", len(replies) == before)
            before = len(replies)
            await send(ADMIN, "admin", "/关闭车牌检测", wait=0.8)
            check("带 / 的关闭指令正常响应", any("车牌检测已关闭" in x for x in replies[before:]))
            # 车牌本身不受影响：5 位数字不需要前缀
            before = len(replies)
            await send(ADMIN, "admin", "/开启车牌检测", wait=0.6)
            await send(ADMIN, "admin", "33333", wait=0.8)
            check("5 位数字仍不需要前缀", mock.group_name.startswith("33333 "))

            # 20. /bye 两步确认退群（发起者发其他内容即取消）
            before = len(replies)
            await send(ADMIN, "admin", "/确认", wait=0.5)
            check("没有 /bye 时 /确认 提示无待确认",
                  any("没有待确认" in x for x in replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/bye", wait=0.5)
            check("普通成员不能 /bye", any("只有群主或管理员" in x for x in replies[before:]))
            check("普通成员 /bye 不会退群", left_groups == [])

            before = len(replies)
            await send(SUPER, "member", "/bye", wait=0.5)
            r = replies[-1] if len(replies) > before else ""
            check("白名单用户可以 /bye", "确定要移除sana吗" in r and "/确认" in r)
            check("/bye 回执不再提时间限制", "秒" not in r)

            # 发起者发别的内容 → 取消
            before = len(replies)
            await send(SUPER, "member", "算了先不退了", wait=0.5)
            check("发起者发其他内容会取消", any("已取消移除操作" in x for x in replies[before:]))
            before = len(replies)
            await send(ADMIN, "admin", "/确认", wait=0.5)
            check("取消后 /确认 提示无待确认",
                  any("没有待确认" in x for x in replies[before:]))
            check("取消后不会退群", left_groups == [])

            # 重新发起：别人聊天不取消，权限内的 /确认 生效
            before = len(replies)
            await send(ADMIN, "admin", "/bye", wait=0.5)
            check("/bye 可重新发起", any("确定要移除sana吗" in x for x in replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "今天有人打日服吗", wait=0.5)
            check("别人聊天不会取消待确认",
                  not any("已取消移除操作" in x for x in replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/确认", wait=0.5)
            check("普通成员 /确认 被拒、不退群", left_groups == [])
            await send(ADMIN, "admin", "/确认", wait=1.0)
            check("管理员 /确认 后机器人退群", left_groups == [GROUP_ID])
            check("退群前有回执", any("正在退出本群" in x for x in replies[-3:]))

            # 21. 群白名单：只有超级用户能加白，未授权的群会被请出去
            wl_path = Path(__file__).resolve().parent / "test-whitelist.json"

            before = len(replies)
            await send(MEMBER, "member", "/添加群白名单 111222333", wait=0.5)
            check("普通成员不能加白", any("只有 bot 主" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/群白名单状态", wait=0.6)
            check("白名单初始为关闭", any("群白名单：关闭" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/群白名单开启", wait=0.8)
            r = replies[-1] if len(replies) > before else ""
            check("超级用户可以开启白名单", "群白名单已开启" in r)
            wl = json.loads(wl_path.read_text("utf-8"))
            check("开启时把现有群快照进名单", str(GROUP_ID) in wl["groups"])
            check("enabled 已落盘", wl["enabled"] is True)

            # 加白一个 bot 不在的群 → 默认就开自动同意，另询问是否自动申请
            before = len(replies)
            await send(SUPER, "member", "/添加群白名单 555666777", wait=0.8)
            r = replies[-1] if len(replies) > before else ""
            check("加白回执询问是否自动申请",
                  "已将 555666777 加入白名单。是否要自动申请" in r
                  and "/确认" in r and "输入其他内容则取消" in r)
            wl = json.loads(wl_path.read_text("utf-8"))
            check("加白默认打开自动同意邀请", wl["groups"]["555666777"]["auto_join"] is True)

            # 白名单群的邀请直接自动同意，不用再确认
            await send_raw({
                "time": int(time.time()), "self_id": SELF_ID, "post_type": "request",
                "request_type": "group", "sub_type": "invite", "group_id": 555666777,
                "user_id": 20009, "flag": "flag-a", "comment": "邀请你加入群聊",
            }, wait=0.8)
            check("白名单群的邀请自动同意",
                  any(x.get("approve") is True and x.get("flag") == "flag-a"
                      for x in add_requests))

            # 别人「申请加群」(sub_type=add) 绝不能被自动同意
            join_before = len(add_requests)
            await send_raw({
                "time": int(time.time()), "self_id": SELF_ID, "post_type": "request",
                "request_type": "group", "sub_type": "add", "group_id": 555666777,
                "user_id": 20010, "flag": "flag-join", "comment": "申请加入群聊",
            }, wait=0.8)
            check("别人申请加群不会被自动同意", len(add_requests) == join_before)
            check("加群申请不会占用邀请缓存", not any(
                x.get("flag") == "flag-join" for x in add_requests))

            # /确认 → 主动提交加群申请（验证消息 bot）
            before = len(replies)
            await send(SUPER, "member", "/确认", wait=0.8)
            check("确认后提交加群申请",
                  any("已提交 555666777 的入群申请" in x for x in replies[before:]))
            check("申请内容填 bot",
                  any(x.get("group_id") == 555666777
                      and str(x.get("message")) == "bot" for x in apply_requests))

            # 加白后发别的内容 → 取消自动申请
            before = len(replies)
            await send(SUPER, "member", "/添加群白名单 333222111", wait=0.8)
            check("第二个群也会询问自动申请",
                  any("333222111 加入白名单。是否要自动申请" in x for x in replies[before:]))
            before = len(replies)
            await send(SUPER, "member", "算了不用申请", wait=0.6)
            check("发其他内容取消自动申请",
                  any("已取消自动申请" in x for x in replies[before:]))
            before = len(replies)
            await send(SUPER, "member", "/确认", wait=0.6)
            check("取消后 /确认 提示无待确认",
                  any("没有待确认的操作" in x for x in replies[before:]))

            # 不在白名单的邀请不自动同意
            count_before = len(add_requests)
            await send_raw({
                "time": int(time.time()), "self_id": SELF_ID, "post_type": "request",
                "request_type": "group", "sub_type": "invite", "group_id": 888777666,
                "user_id": 20009, "flag": "flag-b", "comment": "邀请你加入群聊",
            }, wait=0.6)
            check("不在白名单的邀请不自动同意", len(add_requests) == count_before)

            # 定时扫描到未授权群 → 提示 + 退群
            mock.groups.add(999888777)
            await asyncio.sleep(3.4)
            check("未授权群被自动退出", 999888777 in left_groups)
            check("退群前有白名单提示", any("本群不在白名单中" in x for x in replies))

            # 超级用户直接拉入 → 自动加白、不退
            await send_raw({
                "time": int(time.time()), "self_id": SELF_ID, "post_type": "notice",
                "notice_type": "group_increase", "sub_type": "invite",
                "group_id": 777666555, "operator_id": SUPER, "user_id": SELF_ID,
            }, wait=0.8)
            wl = json.loads(wl_path.read_text("utf-8"))
            check("超级用户拉入自动加白", "777666555" in wl["groups"])
            check("超级用户拉入不退群", 777666555 not in left_groups)

            # 普通成员拉入陌生群 → 提示 + 退
            await send_raw({
                "time": int(time.time()), "self_id": SELF_ID, "post_type": "notice",
                "notice_type": "group_increase", "sub_type": "invite",
                "group_id": 666555444, "operator_id": MEMBER, "user_id": SELF_ID,
            }, wait=1.8)
            check("陌生人拉入的群会被退出", 666555444 in left_groups)

            # 关闭功能后不再踢人
            before = len(replies)
            await send(SUPER, "member", "/群白名单关闭", wait=0.6)
            check("超级用户可以关闭白名单", any("已关闭" in x for x in replies[before:]))
            mock.groups.add(444333222)
            await asyncio.sleep(2.4)
            check("关闭后不再踢群", 444333222 not in left_groups)

            # 22. bot 管理员管理（增删只有 bot 主能做）
            before = len(replies)
            await send(MEMBER, "member", "/addadmin 123456789", wait=0.5)
            check("普通成员不能加管理员", any("只有 bot 主可以添加" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/addadmin 123456789", wait=0.6)
            check("bot 主可以加管理员", any("已把 123456789 加为 bot 管理员" in x for x in replies[before:]))

            before = len(replies)
            await send(NEW_ADMIN, "member", "/adminlist", wait=0.6)
            check("新管理员能看名单且含自己与 bot 主",
                  "123456789" in replies[-1] and "100000001" in replies[-1])

            before = len(replies)
            await send(NEW_ADMIN, "member", "/群白名单状态", wait=0.6)
            check("新管理员白名单指令仍可用",
                  any("群白名单：" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/addadmin 123456789", wait=0.5)
            check("重复加管理员有提示", any("已经是 bot 管理员" in x for x in replies[before:]))

            # 层级校验：bot 管理员不能增删管理员
            before = len(replies)
            await send(NEW_ADMIN, "member", "/addadmin 555666777", wait=0.5)
            check("bot 管理员不能加管理员",
                  any("只有 bot 主可以添加" in x for x in replies[before:]))

            before = len(replies)
            await send(NEW_ADMIN, "member", "/deladmin 100000001", wait=0.5)
            check("bot 管理员不能移除管理员",
                  any("只有 bot 主可以移除" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/deladmin 100000001", wait=0.5)
            check("bot 主账号不能被移除（bot 主自己也不行）",
                  any("是 bot 主账号，不允许移除" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/addadmin 100000001", wait=0.5)
            check("bot 主不会被加成管理员",
                  any("本来就是 bot 主" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/deladmin 123456789", wait=0.6)
            check("可以移除管理员", any("已把 123456789 从 bot 管理员移除" in x for x in replies[before:]))

            before = len(replies)
            await send(NEW_ADMIN, "member", "/群白名单状态", wait=0.5)
            check("移除后失去管理员权限", any("只有 bot 主" in x for x in replies[before:]))

            # 23. 排表开关 /pb（bot 主 + bot 管理员，群主与普通成员不可）
            await send(SUPER, "member", "/pb off", wait=0.5)   # 先归零，保证用例可重复跑
            before = len(replies)
            await send(MEMBER, "member", "/pb on", wait=0.5)
            check("普通成员不能开排表",
                  any("只有 bot 主和 bot 管理员" in x for x in replies[before:]))

            before = len(replies)
            await send(OWNER, "owner", "/pb on", wait=0.5)
            check("群主也不能开排表（功能只给 bot 侧）",
                  any("只有 bot 主和 bot 管理员" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/pb", wait=0.5)
            check("默认是关闭状态", any("本群排表功能：关闭" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/pb on", wait=0.6)
            check("bot 主可以开排表", any("本群排表功能已开启" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/pb on", wait=0.5)
            check("重复开启有提示", any("已经是开启状态" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/pb", wait=0.5)
            check("状态显示开启且记录开启人",
                  "开启" in replies[-1] and str(SUPER) in replies[-1])
            check("状态里带开启时间", "-" in replies[-1] and ":" in replies[-1])

            # bot 管理员也能开关，但开关记录的是他自己
            await send(SUPER, "member", "/addadmin 123456789", wait=0.6)
            before = len(replies)
            await send(NEW_ADMIN, "member", "/pb off", wait=0.6)
            check("bot 管理员可以关排表",
                  any("本群排表功能已关闭" in x for x in replies[before:]))

            before = len(replies)
            await send(NEW_ADMIN, "member", "/pb off", wait=0.5)
            check("重复关闭有提示", any("本来就是关闭" in x for x in replies[before:]))

            before = len(replies)
            await send(NEW_ADMIN, "member", "/pb on", wait=0.5)
            check("bot 管理员可以开排表", any("本群排表功能已开启" in x for x in replies[before:]))

            before = len(replies)
            await send(NEW_ADMIN, "member", "/pb", wait=0.5)
            check("开关人记录为管理员自己", str(NEW_ADMIN) in replies[-1])

            # 24. CN 名册 /添加cn
            await send(SUPER, "member", "/pb off", wait=0.4)
            before = len(replies)
            await send(MEMBER, "member", "/添加cn sana", wait=0.5)
            check("排表没开时不能设 cn",
                  any("还没开启排表功能" in x for x in replies[before:]))
            await send(SUPER, "member", "/pb on", wait=0.4)

            before = len(replies)
            await send(MEMBER, "member", "/添加cn sana", wait=0.5)
            check("首次设置 cn 成功", any("已把你的 cn 设为 sana" in x for x in replies[before:]))

            before = len(replies)
            await send(MEMBER, "member", "/添加cn sana2", wait=0.5)
            check("重复设置给出确认提示",
                  any("您已经设置过cn了" in x and "请输入/确认" in x for x in replies[before:]))
            check("提示里说明了代添加写法",
                  any("代添加请在cn后加上对应qq号" in x for x in replies[before:]))

            before = len(replies)
            await send(MEMBER, "member", "嗯嗯", wait=0.5)
            check("发别的消息会取消改 cn",
                  any("已取消修改 cn" in x for x in replies[before:]))

            await send(MEMBER, "member", "/添加cn sana2", wait=0.5)
            before = len(replies)
            await send(MEMBER, "member", "/确认", wait=0.6)
            check("普通成员能用 /确认 替换自己的 cn",
                  any("已把 cn 从 sana 换成 sana2" in x for x in replies[before:]))

            before = len(replies)
            await send(MEMBER, "member", "/添加cn sana2", wait=0.5)
            check("重复设成同一个 cn 有提示",
                  any("你的 cn 已经是 sana2" in x for x in replies[before:]))

            # 代添加：群里管理员可以
            before = len(replies)
            await send(ADMIN, "admin", "/添加cn miku 333444555", wait=0.6)
            check("群管理员可以代添加 cn",
                  any("已把 333444555 的 cn 设为 miku" in x for x in replies[before:]))

            before = len(replies)
            await send(MEMBER, "member", "/添加cn miku", wait=0.5)
            check("cn 被别人占用会被拒",
                  any("已被 333444555 占用" in x for x in replies[before:]))

            before = len(replies)
            await send(MEMBER, "member", "/添加cn hack 999888777", wait=0.5)
            check("普通成员不能代别人设置 cn",
                  any("只有群主、群管理员、bot 主或 bot 管理员可以代别人" in x for x in replies[before:]))

            before = len(replies)
            await send(OWNER, "owner", "/添加cn kaito 444555666", wait=0.5)
            check("群主也能代添加", any("已把 444555666 的 cn 设为 kaito" in x for x in replies[before:]))

            before = len(replies)
            await send(ADMIN, "admin", "/添加cn miku2 333444555", wait=0.5)
            check("代添加可以覆盖旧 cn",
                  any("已把 333444555 的 cn 从 miku 改成 miku2" in x for x in replies[before:]))

            before = len(replies)
            await send(MEMBER, "member", "/添加cn", wait=0.5)
            check("缺参数时给用法", any("用法：/添加cn" in x for x in replies[before:]))

            before = len(replies)
            await send(MEMBER, "member", "/添加cn 带 空格的名字", wait=0.5)
            check("cn 里可以有空格",
                  any("您已经设置过cn了" in x for x in replies[before:]))

            # 25. cn 名册导出 /cnlist（等级 ≥1）
            before = len(replies)
            await send(MEMBER, "member", "/cnlist", wait=0.5)
            check("普通成员不能用 /cnlist",
                  any("只有 bot 主和 bot 管理员" in x for x in replies[before:]))

            before = len(replies)
            await send(OWNER, "owner", "/cnlist", wait=0.5)
            check("群主也不在等级 ≥1 内",
                  any("只有 bot 主和 bot 管理员" in x for x in replies[before:]))

            await send(SUPER, "member", "/pb off", wait=0.4)
            before = len(replies)
            await send(SUPER, "member", "/cnlist", wait=0.5)
            check("排表没开时不导出", any("还没开启排表功能" in x for x in replies[before:]))
            await send(SUPER, "member", "/pb on", wait=0.4)

            uploads_before = len(upload_calls)
            before = len(replies)
            await send(SUPER, "member", "/cnlist", wait=1.0)
            check("bot 主能导出 cn 名册",
                  any("已导出 3 人的 cn 名册" in x for x in replies[before:]))
            check("真的调了 upload_group_file", len(upload_calls) == uploads_before + 1)

            uploads_before = len(upload_calls)
            before = len(replies)
            await send(NEW_ADMIN, "member", "/cnlist", wait=1.0)
            check("bot 管理员也能导出",
                  any("已导出 3 人的 cn 名册" in x for x in replies[before:]))
            check("管理员那次也上传了", len(upload_calls) == uploads_before + 1)

            last = upload_calls[-1]
            fname = str(last.get("name") or "")
            check("上传带正确群号", str(last.get("group_id")) == str(GROUP_ID))
            check("文件名 cn名册_群号_时间.xlsx",
                  fname.startswith(f"cn名册_{GROUP_ID}_") and fname.endswith(".xlsx"))
            raw = str(last.get("file") or "")
            check("优先用 base64 上传（容器读不到宿主路径）", raw.startswith("base64://"))

            blob = base64.b64decode(raw[len("base64://"):])
            zf = zipfile.ZipFile(io.BytesIO(blob))
            names = zf.namelist()
            check("xlsx 是合法 zip 且含必需部件",
                  "xl/workbook.xml" in names and "xl/worksheets/sheet1.xml" in names
                  and "[Content_Types].xml" in names)
            sheet = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
            check("表头只有 序号/QQ/CN 三列",
                  "序号" in sheet and ">cn<" in sheet and "QQ" in sheet)
            check("CN 后面的列已去掉",
                  "游戏ID" not in sheet and "最近修改" not in sheet)
            check("第一行是群号",
                  '<c r="A1" t="inlineStr" s="2"><is><t xml:space="preserve">'
                  + str(GROUP_ID) + "</t></is></c>" in sheet)
            check("表头在第 2 行", '<row r="2"' in sheet)
            check("数据从第 3 行开始", '<row r="3"' in sheet)
            check("表里有 sana2", "sana2" in sheet)
            check("表里有 miku2", "miku2" in sheet)
            check("表里有 kaito", "kaito" in sheet)
            check("QQ 写成文本（不会被转科学计数法）",
                  't="inlineStr"' in sheet and "333444555" in sheet)
            check("行数 = 群号 1 + 表头 1 + 数据 3", sheet.count("<row ") == 5)
            import xml.etree.ElementTree as _ET
            _ok = True
            for n in names:
                try:
                    _ET.fromstring(zf.read(n))
                except Exception:  # noqa: BLE001
                    _ok = False
            check("xlsx 里每个 XML 都能解析", _ok)

            # 上传失败要能退化成文字列表
            uploads_before = len(upload_calls)
            mock.fail_upload = True
            before = len(replies)
            await send(SUPER, "member", "/cnlist", wait=1.5)
            check("上传失败时退化成文字列表",
                  any("群文件发送失败" in x and "sana2" in x for x in replies[before:]))
            check("base64 和路径都试过了",
                  len(upload_calls) == uploads_before + 2)
            mock.fail_upload = False

            # 26. 创建排表 → 模板 → 填好回传 → 导入
            before = len(replies)
            await send(MEMBER, "member", "/创建排表 普活 {} {}".format(Y1, Y2), wait=0.8)
            check("普通成员不能创建排表",
                  any("只有群主、群管理员、bot 主或 bot 管理员" in x for x in replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/创建排表 普活 {} {}".format(Y1, Y2), wait=1.5)
            check("bot 主能创建排表", any("排表模板已发出" in x for x in replies[before:]))
            uploads_before = len(upload_calls)
            check("模板走 upload_group_file 发出", uploads_before >= 1)
            tpl_call = upload_calls[uploads_before - 1]
            tpl_name = str(tpl_call.get("name") or "")
            check("模板文件名是 排表_群号", tpl_name == f"排表_{GROUP_ID}.xlsx", tpl_name)

            tpl_blob = base64.b64decode(str(tpl_call["file"])[len("base64://"):])
            tpl_zip = zipfile.ZipFile(io.BytesIO(tpl_blob))
            wb_xml = tpl_zip.read("xl/workbook.xml").decode("utf-8")
            check("模板每天一个 sheet（2 天）", wb_xml.count("<sheet ") == 2, wb_xml)
            check("sheet 名带日期和星期", S1 in wb_xml and S2 in wb_xml, wb_xml)
            sheet1 = tpl_zip.read("xl/worksheets/sheet1.xml").decode("utf-8")
            check("第一行是群号", f">{GROUP_ID}<" in sheet1)
            check("模板有 7 列表头",
                  all(h in sheet1 for h in ["日期", "时间", "主号", "返场"]), sheet1[:200])
            check("表头是「支援/共跑」×3", sheet1.count("支援/共跑") == 3,
                  str(sheet1.count("支援/共跑")))
            check("首日从 14:00 起、到 23:00-24:00",
                  "14:00-15:00" in sheet1 and "23:00-24:00" in sheet1)
            sheet2 = tpl_zip.read("xl/worksheets/sheet2.xml").decode("utf-8")
            check("末日从 00:00 起、到 19:00-20:00",
                  "00:00-01:00" in sheet2 and "19:00-20:00" in sheet2)
            check("末日 20:00 之后没有时段", "20:00-21:00" not in sheet2)
            check("日期单元格带换行与星期", "{}..{}".format(U1, WD1) in sheet1.replace("\n", ".."))

            # 只写月日也能创建（年份自动补今年）
            before = len(replies)
            await send(SUPER, "member", "/创建排表 普活 {} {}".format(M1, M2), wait=1.5)
            check("只写月日也能创建", any("排表模板已发出" in x for x in replies[before:]),
                  str(replies[before:]))
            year = date.today().year
            check(f"自动补的年份是今年 {year}",
                  any(Y1 in x and Y2 in x for x in replies[before:]),
                  str(replies[before:]))
            check("模板文件名不含日期",
                  str(upload_calls[-1].get("name") or "") == f"排表_{GROUP_ID}.xlsx",
                  str(upload_calls[-1].get("name")))

            # 填三个人（名册里是 sana2 / miku2 / kaito）
            filled = inject_cells(tpl_blob, S1,
                                  {"C3": "sana2", "D3": "miku2", "G3": "kaito"})
            mock.reply_file_b64 = base64.b64encode(filled).decode()

            before = len(replies)
            await send_raw({
                "time": int(time.time()), "self_id": SELF_ID, "post_type": "notice",
                "notice_type": "group_upload", "group_id": GROUP_ID, "user_id": SUPER,
                "file": {"id": "file-1", "file_id": "file-1", "name": tpl_name,
                         "size": len(filled), "busid": 102},
            }, wait=2.5)
            check("回传表格后自动导入", any("已导入" in x for x in replies[before:]),
                  str(replies[before:]))
            check("导入回执写了 2 天 / 30 个时段 / 3 人次",
                  any("2 天 / 30 个时段 / 3 人次" in x for x in replies[before:]),
                  str(replies[before:]))

            # 无效 cn 会被整份拒绝
            bad = inject_cells(tpl_blob, S2, {"E5": "没有这个人"})
            mock.reply_file_b64 = base64.b64encode(bad).decode()
            before = len(replies)
            await send_raw({
                "time": int(time.time()), "self_id": SELF_ID, "post_type": "notice",
                "notice_type": "group_upload", "group_id": GROUP_ID, "user_id": SUPER,
                "file": {"id": "file-2", "file_id": "file-2", "name": tpl_name,
                         "size": len(bad), "busid": 102},
            }, wait=2.5)
            check("无效 cn 会报出日期时间与列",
                  any("对不上名册" in x and M2 in x and "推车/共跑" in x
                      and "没有这个人" in x for x in replies[before:]),
                  str(replies[before:]))
            mock.reply_file_b64 = ""

            # 27. 查看排表（图片 + 合并转发）
            before = len(replies)
            fwd_before = len(forward_calls)
            await send(MEMBER, "member", "/查看排表", wait=2.5)
            check("查看排表有回执",
                  any("在本群未来的排表已生成" in x for x in replies[before:]),
                  str(replies[before:]))
            check("回执写了总小时数",
                  any("共1小时" in x for x in replies[before:]), str(replies[before:]))
            check("走的是合并转发", len(forward_calls) == fwd_before + 1,
                  str(len(forward_calls)))
            nodes = forward_calls[-1].get("messages") or []
            check("每天一个节点（2 天）", len(nodes) == 2, str(len(nodes)))
            check("节点标题带日期",
                  [n["data"]["name"] for n in nodes] == ["{} 班表".format(M1), "{} 班表".format(M2)],
                  str([n["data"]["name"] for n in nodes]))
            img = nodes[0]["data"]["content"][0]["data"]["file"]
            check("节点内容是 base64 图片", str(img).startswith("base64://"))
            png = base64.b64decode(str(img)[len("base64://"):])
            check("图是合法 PNG", png[:8] == b"\x89PNG\r\n\x1a\n", repr(png[:8]))
            check("图不是空图（>8KB）", len(png) > 8000, str(len(png)))

            # 名册里有、但这期没排班的人
            await send(SUPER, "member", "/添加cn nobody 555000111", wait=0.6)
            before = len(replies)
            await send(555000111, "member", "/查看排表", wait=2.0)
            check("没排班的人得到提示",
                  any("接下来没有排班" in x for x in replies[before:]),
                  str(replies[before:]))

            # 28. auto 休息段
            before = len(replies)
            await send(MEMBER, "member", "/auto {} 20 2h".format(M1), wait=0.8)
            check("普通成员不能设 auto",
                  any("只有群主、群管理员、bot 主或 bot 管理员" in x for x in replies[before:]),
                  str(replies[before:]))

            uploads_before = len(upload_calls)
            before = len(replies)
            await send(SUPER, "member", "/auto {} 20 2h".format(M1), wait=1.5)
            check("bot 主能设 auto", any("已设为 auto" in x for x in replies[before:]),
                  str(replies[before:]))
            check("auto 之后重发了表格", len(upload_calls) == uploads_before + 1)

            auto_zip = zipfile.ZipFile(io.BytesIO(
                base64.b64decode(str(upload_calls[-1]["file"])[len("base64://"):])))
            auto_sheet = auto_zip.read("xl/worksheets/sheet1.xml").decode("utf-8")
            check("20:00-22:00 两行合并成 B9:G10", "B9:G10" in auto_sheet, auto_sheet[-300:])
            check("合并格里写着 auto", ">auto<" in auto_sheet)
            check("用了灰底居中样式（s=4）", 's="4"' in auto_sheet)

            before = len(replies)
            await send(SUPER, "member", "/auto {} 20 1h".format(M1), wait=1.0)
            check("重复设置同一段会被拒",
                  any("已经有 auto" in x for x in replies[before:]), str(replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/auto {} 3 1h".format(M1), wait=0.8)
            check("不在当天排表范围的小时会被拒",
                  any("不在里面" in x for x in replies[before:]), str(replies[before:]))

            # 28.5 换人 /替换（此时 11/25 14:00 有 sana2/miku2/kaito）
            before = len(replies)
            await send(MEMBER, "member", "/替换 {} 14 nobody kaito".format(M1), wait=0.8)
            check("普通成员不能换人",
                  any("只有群主、群管理员" in x for x in replies[before:]), str(replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/替换 {} 14 nobody kaito 3h".format(M1), wait=1.0)
            check("换人有回执且写明谁换成谁",
                  any("的 kaito 换成 nobody" in x for x in replies[before:]),
                  str(replies[before:]))
            check("回执里带了具体时段",
                  any("→" in x and "返场" in x for x in replies[before:]),
                  str(replies[before:]))
            check("没有该人的时段会说明",
                  any("上没有 kaito" in x for x in replies[before:]), str(replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/替换 {} 14 查无此人 kaito".format(M1), wait=0.8)
            check("名册里没有的人会提示",
                  any("名册里没有 cn「查无此人」" in x for x in replies[before:]),
                  str(replies[before:]))

            # 28.6 推时
            before = len(replies)
            await send(MEMBER, "member", "/推时", wait=1.0)
            check("推时有回执", any("共 1 小时的班" in x for x in replies[before:]),
                  str(replies[before:]))
            check("推时按天汇总", any("按天：{} 1小时".format(M1) in x for x in replies[before:]),
                  str(replies[before:]))
            check("推时按角色汇总", any("按角色：主号 1小时" in x for x in replies[before:]),
                  str(replies[before:]))

            # kaito 在 14:00 那班已被换掉，现在是 0 小时
            before = len(replies)
            await send(444555666, "member", "/推时", wait=0.8)
            check("没排班的人得到提示", any("还没有排班" in x for x in replies[before:]),
                  str(replies[before:]))

            # 29. 清除排表（两步确认）
            before = len(replies)
            await send(MEMBER, "member", "/清除排表", wait=0.8)
            check("普通成员不能清除排表",
                  any("只有群主、群管理员、bot 主或 bot 管理员" in x for x in replies[before:]),
                  str(replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/清除排表", wait=1.0)
            check("清除前要确认", any("确定清除本群所有排表吗" in x for x in replies[before:]),
                  str(replies[before:]))
            check("提示里说明了名册保留",
                  any("cn 名册会保留" in x for x in replies[before:]), str(replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/确认", wait=1.2)
            check("确认后清空排表", any("已清除本群排表" in x for x in replies[before:]),
                  str(replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/清除排表", wait=0.8)
            check("清完再清会提示没东西可清",
                  any("还没有排表" in x for x in replies[before:]), str(replies[before:]))

            # 29. 代添加用 @某人 代替 QQ 号
            before = len(replies)
            await send_segments([{"type": "text", "data": {"text": "/添加cn atname "}},
                                 {"type": "at", "data": {"qq": "444555666"}}],
                                user_id=SUPER, role="member", wait=0.9)
            check("用 @某人 代替 QQ 号代添加",
                  any("已把 444555666 的 cn 从 kaito 改成 atname" in x for x in replies[before:]),
                  str(replies[before:]))

            await send(SUPER, "member", "/添加cn kaito 444555666", wait=0.6)   # 还原

            # 30. 整点提醒开关
            before = len(replies)
            await send(MEMBER, "member", "/开启提醒", wait=0.8)
            check("普通成员不能开启提醒",
                  any("只有群主、群管理员" in x for x in replies[before:]), str(replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/开启提醒", wait=0.8)
            check("bot 主能开启提醒", any("整点提醒已开启" in x for x in replies[before:]),
                  str(replies[before:]))
            check("提示里说了提前 5 分钟", any("5 分钟" in x for x in replies[before:]),
                  str(replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/取消提醒", wait=0.8)
            check("取消下一次提醒", any("下个整点的提醒不发了" in x for x in replies[before:]),
                  str(replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/取消提醒 all", wait=0.8)
            check("取消全部提醒", any("已取消接下来所有的整点提醒" in x for x in replies[before:]),
                  str(replies[before:]))

            before = len(replies)
            await send(SUPER, "member", "/取消提醒", wait=0.8)
            check("没开提醒时给出提示", any("本群还没开启提醒" in x for x in replies[before:]),
                  str(replies[before:]))

            # 31. /help 指令表（欢迎语 + 图片整合成一条聊天记录）
            fwd_before = len(forward_calls)
            await send(MEMBER, "member", "/help", wait=3.5)
            check("普通成员也能用 /help", len(forward_calls) == fwd_before + 1,
                  str(len(forward_calls)))
            help_nodes = forward_calls[-1].get("messages") or []
            check("一条聊天记录里三个节点", len(help_nodes) == 3, str(len(help_nodes)))
            check("节点标题是 另一个 bot / sanabot / 指令一览",
                  [n["data"]["name"] for n in help_nodes]
                  == ["另一个 bot", "sanabot", "指令一览"],
                  str([n["data"]["name"] for n in help_nodes]))

            extra = help_nodes[0]["data"]["content"][0]["data"].get("text", "")
            check("第一个节点是配置里的附加说明（help_extra_nodes）", extra == "同号另一个 bot 的使用帮助", extra)

            sanabot_seg = help_nodes[1]["data"]["content"][0]
            wtext = sanabot_seg["data"]["text"] if sanabot_seg.get("type") == "text" else ""
            check("第二个节点是 sanabot 欢迎语", "欢迎使用sanabot" in wtext, wtext[:60])
            check("欢迎语含拉群提示", "100000099" in wtext and "白名单" in wtext, wtext)
            check("欢迎语含 /bye 提示", "/bye" in wtext and "风控" in wtext, wtext)

            raw_img = help_nodes[2]["data"]["content"][0]["data"]["file"]
            check("第三个节点是指令表图片", str(raw_img).startswith("base64://"))
            help_png = base64.b64decode(str(raw_img)[len("base64://"):])
            check("指令表是合法 PNG", help_png[:8] == b"\x89PNG\r\n\x1a\n", repr(help_png[:8]))
            check("指令表体积正常（>40KB）", len(help_png) > 40000, str(len(help_png)))
            check("不再单独发文字消息", len(image_msgs) == 0, str(len(image_msgs)))

            await send(MEMBER, "member", "/帮助", wait=3.5)
            check("中文别名 /帮助 也能用", len(forward_calls) == fwd_before + 2,
                  str(len(forward_calls)))

            before = len(replies)
            await send(SUPER, "member", "/deladmin 123456789", wait=0.5)  # 收尾

            # 24.6 中二 B50：多服务器分流（水鱼已移除；rin/lx 真查分要联网，这里只验路由/校验）
            await send(MEMBER, "member", "/chub50", wait=0.6)
            check("/chub50 没设服务器给提示", any("查分服务器" in r for r in replies))
            await send(MEMBER, "member", "/chu server", wait=0.5)
            check("/chu server 不带参数显示用法", any("默认服务器" in r for r in replies))
            await send(MEMBER, "member", "/chu server foo", wait=0.5)
            check("/chu server 非法值被拒", any("只能是 rin 或 lx" in r for r in replies))
            # 绑定指令是「/rin bind」「/lx bind」（带空格）；连写的 /lxbind 是 skrbot 的，本 bot 不接
            before = len(replies)
            await send(MEMBER, "member", "/rin bind", wait=0.5)
            check("/rin bind 不带参数给用法", any("/rin bind <你的20位卡号>" in r for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/rin bind 123", wait=0.5)
            check("/rin bind 卡号格式校验", any("20 位数字" in r for r in replies[before:]), str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/lx bind 123", wait=0.5)
            check("/lx bind 好友码格式校验", any("15 位数字" in r for r in replies[before:]), str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/lx bind", wait=0.5)
            check("/lx bind 不带参数给用法", any("/lx bind <你的15位好友码>" in r for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/lx bind123", wait=0.5)
            check("/lx bind123（bind 后漏空格）也认", any("15 位数字" in r for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/LX  BIND 456", wait=0.5)
            check("/LX  BIND 大小写/多空格也认", any("15 位数字" in r for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/lxbind 100000000000001", wait=0.6)
            await send(MEMBER, "member", "/rinbind 12345678901234567890", wait=0.6)
            await send(MEMBER, "member", "/lxbind", wait=0.5)
            check("连写的 /lxbind /rinbind 本 bot 不回（留给 skrbot）", len(replies) == before,
                  str(replies[before:]))
            # 24.7 /status 状态卡（所有人可用；同群 30 秒冷却；测试配置不下载头像）
            img_before, before = len(image_msgs), len(replies)
            await send(MEMBER, "member", "/status", wait=3.0)
            check("/status 发出一张图片", len(image_msgs) == img_before + 1 and "<图片>" in replies[before:],
                  str(replies[before:]))
            if len(image_msgs) > img_before:
                import base64 as _b64, io as _io
                from PIL import Image as _PImg
                raw = image_msgs[-1].split("base64://", 1)[-1]
                _st = _PImg.open(_io.BytesIO(_b64.b64decode(raw)))
                check("状态卡是 2000 宽的 PNG", _st.format == "PNG" and _st.width == 2000,
                      "{} {}".format(_st.format, _st.size))
            before = len(replies)
            await send(MEMBER, "member", "/状态", wait=0.6)
            check("/状态 是别名，且同群 30 秒内再查提示冷却", any("刚查过" in r for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "status", wait=0.5)
            check("不带 / 的 status 不响应", len(replies) == before, str(replies[before:]))

            # 24.8 /群统计（bot 主 / bot 管理员；群里或私聊）
            fwd_before, before = len(forward_calls), len(replies)
            await send(MEMBER, "member", "/群统计", wait=0.8)
            check("普通成员发 /群统计 不回应", len(forward_calls) == fwd_before and len(replies) == before,
                  str(replies[before:]))
            await send(SUPER, "member", "/群统计", wait=3.0)
            ok_fwd = len(forward_calls) == fwd_before + 1
            check("bot 主在群里 /群统计 → 一条合并转发", ok_fwd, str(len(forward_calls)))
            if ok_fwd:
                nodes = forward_calls[-1].get("messages") or []
                check("合并转发里只有表格图片，没有文字清单",
                      len(nodes) >= 1 and all(n["data"]["content"][0]["type"] == "image" for n in nodes),
                      str([n["data"]["content"][0]["type"] for n in nodes]))
            before = len(replies)
            await send(SUPER, "member", "/群统计 abc", wait=0.6)
            check("/群统计 参数不对给用法", any("用法：/群统计" in r for r in replies[before:]), str(replies[before:]))
            pm_before = len(private_msgs)
            await send_raw({"post_type": "message", "message_type": "private", "sub_type": "friend",
                            "self_id": SELF_ID, "user_id": SUPER, "message_id": 777, "time": int(time.time()),
                            "message": "/群统计 0", "raw_message": "/群统计 0", "sender": {"user_id": SUPER}},
                           wait=3.0)
            check("私聊 bot 主 /群统计 → 私聊合并转发",
                  len(private_msgs) == pm_before + 1 and private_msgs[-1]["action"] == "send_private_forward_msg",
                  str(private_msgs[pm_before:])[:200])
            pm_before = len(private_msgs)
            await send_raw({"post_type": "message", "message_type": "private", "sub_type": "friend",
                            "self_id": SELF_ID, "user_id": MEMBER, "message_id": 778, "time": int(time.time()),
                            "message": "/群统计", "raw_message": "/群统计", "sender": {"user_id": MEMBER}},
                           wait=0.8)
            check("陌生人私聊 /群统计 不理", len(private_msgs) == pm_before, str(private_msgs[pm_before:])[:200])

            before = len(replies)
            await send(MEMBER, "member", "/b50", wait=0.6)
            check("/b50 不响应（留给别的 bot）", len(replies) == before)

            # 24.7 /chutheme 换皮肤
            before = len(replies)
            await send(MEMBER, "member", "/chutheme", wait=0.5)
            check("/chutheme 无参列出当前与可选主题",
                  any("当前 B50 主题：极光琉璃" in r and "crystal" in r
                      and "paper" in r and "白昼经典" in r
                      and "（冷白" not in r and "（原版" not in r
                      for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/chutheme crystal", wait=0.5)
            check("/chutheme crystal 切换成功", any("已切换为 冰晶毛玻璃（crystal）" in r for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/CHUTHEME 波普", wait=0.5)
            check("/CHUTHEME 中文别名+大小写切换成功", any("东京波普（pop）" in r for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/chutheme 8bit", wait=0.5)
            check("/chutheme 8bit 切换成功", any("复古 8-Bit（pixel）" in r for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/chutheme 墨韵", wait=0.5)
            check("/chutheme 墨韵 切换成功", any("京都墨韵（washi）" in r for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/chutheme unknown_xyz", wait=0.5)
            check("/chutheme 非法主题被拒绝", any("没有找到主题" in r for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/chutheme", wait=0.5)
            check("非法输入不会覆盖已选主题", any("京都墨韵（washi）" in r for r in replies[before:]),
                  str(replies[before:]))
            before = len(replies)
            await send(MEMBER, "member", "/chutheme 原版", wait=0.5)
            check("/chutheme 原版 切换成功", any("白昼经典（paper）" in r for r in replies[before:]),
                  str(replies[before:]))

            # 24.9 私聊 /退群 <群号>（bot 主 / bot 管理员）：确认后告别 → 退群 → 移出白名单。放最后：会退掉测试群
            def pm(user: int, text: str) -> dict:
                return {"post_type": "message", "message_type": "private", "sub_type": "friend",
                        "self_id": SELF_ID, "user_id": user, "message_id": int(time.time() * 1000) % 100000,
                        "time": int(time.time()), "message": text, "raw_message": text,
                        "sender": {"user_id": user}}

            def last_pm() -> str:
                return str(private_msgs[-1].get("message", "")) if private_msgs else ""

            # PJSK 统计出图开关：/pjsk统计 on|off，开着的群 /help 多第 4 个节点；/pjsk/groups 给出图进程读
            groups_url = WS_URL.replace("ws://", "http://").split("/onebot")[0] + "/pjsk/groups"
            await send(ADMIN, "admin", "/pjsk统计 on", wait=0.6)
            check("PJSK 统计：群管理员不能开", "只有 bot 主" in replies[-1], replies[-1])
            await send(SUPER, "member", "/pjsk统计", wait=0.6)
            check("PJSK 统计：默认关闭", "出图：关闭" in replies[-1], replies[-1])
            async with session.get(groups_url) as resp:
                pg = await resp.json()
            check("PJSK 统计：接口里没有本群", str(GROUP_ID) not in pg.get("groups", []), str(pg))
            await send(SUPER, "member", "/PJSK统计 on", wait=0.6)
            check("PJSK 统计：bot 主开启（大小写不限）", "已开启 PJSK 统计出图" in replies[-1], replies[-1])
            async with session.get(groups_url) as resp:
                pg = await resp.json()
            check("PJSK 统计：接口列出本群", pg.get("groups") == [str(GROUP_ID)], str(pg))
            fwd_before = len(forward_calls)
            await send(MEMBER, "member", "/help", wait=4.0)
            pnodes = forward_calls[-1].get("messages") or [] if len(forward_calls) > fwd_before else []
            check("PJSK 统计：开着的群 /help 有四个节点",
                  [n["data"]["name"] for n in pnodes] == ["另一个 bot", "sanabot", "指令一览", "PJSK 统计出图"],
                  str([n["data"]["name"] for n in pnodes]))
            if len(pnodes) == 4:
                pimg = pnodes[3]["data"]["content"][0]["data"]["file"]
                check("PJSK 统计：第四个节点是图片", pimg.startswith("base64://") and len(pimg) > 50000, str(len(pimg)))
            await send(SUPER, "member", "/pjsk统计 on", wait=0.6)
            check("PJSK 统计：重复开启有提示", "已经开着" in replies[-1], replies[-1])
            await send(SUPER, "member", "/pjsk统计 off", wait=0.6)
            check("PJSK 统计：关闭", "已关闭 PJSK 统计出图" in replies[-1], replies[-1])
            fwd_before = len(forward_calls)
            await send(MEMBER, "member", "/help", wait=3.5)
            pnodes = forward_calls[-1].get("messages") or [] if len(forward_calls) > fwd_before else []
            check("PJSK 统计：关了以后 /help 回到三个节点", len(pnodes) == 3, str(len(pnodes)))
            await send(SUPER, "member", "/pjsk统计 乱写", wait=0.6)
            check("PJSK 统计：乱写给用法", "用法：/pjsk统计" in replies[-1], replies[-1])

            await send_raw(pm(SUPER, "/退群"), wait=0.6)
            check("私聊 /退群 不带群号给用法", "用法：/退群 <群号>" in last_pm(), last_pm()[:60])
            await send_raw(pm(SUPER, "/退群 123456789"), wait=0.8)
            check("bot 不在的群：直接说明", "bot 不在这些群里" in last_pm(), last_pm()[:60])
            pm_before, left_before = len(private_msgs), len(left_groups)
            await send_raw(pm(MEMBER, "/退群 {}".format(GROUP_ID)), wait=0.8)
            check("普通人私聊 /退群 不理", len(private_msgs) == pm_before and len(left_groups) == left_before)
            before = len(replies)
            await send(SUPER, "member", "/退群 {}".format(GROUP_ID), wait=0.8)
            check("群里发 /退群 <群号> 不会远程退群（只认私聊）", len(left_groups) == left_before, str(left_groups))
            await send_raw(pm(SUPER, "/退群 {}".format(GROUP_ID)), wait=1.0)
            tip = last_pm()
            check("确认提示列出群号 + 最后使用情况", "确认让" in tip and str(GROUP_ID) in tip and "最后使用 bot" in tip,
                  tip[:120])
            check("开着排表的群有 ⚠ 提示", "⚠" in tip and "排表" in tip, tip[:200])
            await send_raw(pm(SUPER, "算了"), wait=0.8)
            check("发别的 = 取消", "已取消退群" in last_pm() and len(left_groups) == left_before, last_pm()[:60])
            await send_raw(pm(SUPER, "/确认"), wait=0.8)
            check("取消后再 /确认 不会退群", len(left_groups) == left_before)
            await send_raw(pm(SUPER, "/退群 {}, 123456789".format(GROUP_ID)), wait=1.0)
            check("多个群号（逗号分隔），不在的跳过", "跳过：123456789" in last_pm(), last_pm()[-120:])
            before = len(replies)
            await send_raw(pm(SUPER, "/确认"), wait=3.0)
            check("/确认 后退出该群", left_groups[left_before:] == [GROUP_ID], str(left_groups[left_before:]))
            check("退之前在群里发了告别语", any("先退群啦" in r for r in replies[before:]), str(replies[before:]))
            check("私聊回报结果", "退群完成：成功 1 个" in last_pm(), last_pm()[:80])

            reader_task.cancel()

    # 25. 落库核对：直接读排表库，确认 CN 真的写进去了
    db_path = Path(__file__).resolve().parent / "test-sched.db"
    if db_path.exists():
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        rows = {str(q): str(c) for q, c in con.execute("SELECT qq, cn FROM members")}
        left = {t: con.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
                for t in ("events", "slots", "assignments")}
        con.close()
        check(f"MEMBER 的 cn 落库为 sana2（实际 {rows.get(str(MEMBER))}）",
              rows.get(str(MEMBER)) == "sana2")
        check(f"代添加的 cn 落库（实际 {rows.get('333444555')}）",
              rows.get("333444555") == "miku2")
        check(f"群主代添加的 cn 落库（实际 {rows.get('444555666')}）",
              rows.get("444555666") == "kaito")
        check(f"名册共 4 人（实际 {len(rows)}）", len(rows) == 4)
        check(f"清除后排表数据为空（实际 {left}）", all(v == 0 for v in left.values()))
    else:
        check("排表库已生成", False)

    print("\n最终群名：", mock.group_name)
    if failures:
        print("失败用例：", "；".join(failures))
        return 1
    print("全部用例通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
