#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安全与容错回归：注入、损坏的配置和数据文件、空群列表、超大表格、接口权限、发送失败。不联网。"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import main  # noqa: E402
import xlsx_export  # noqa: E402
from admin_store import AdminStore  # noqa: E402
from group_guard import GroupGuard  # noqa: E402
from sched_db import SchedDB  # noqa: E402

logging.disable(logging.CRITICAL)
ok = fail = 0


def check(name: str, cond: bool, detail: object = "") -> None:
    global ok, fail
    ok, fail = ok + bool(cond), fail + (not cond)
    if not cond:
        print("  [FAIL]", name, detail)


class Conn:
    self_id = "10000"

    def __init__(self, data: object = None, resp: dict | None = None) -> None:
        self.data, self.resp, self.calls = data, resp, []

    async def call(self, action: str, params: dict | None = None, timeout: float = 10) -> dict:
        self.calls.append((action, params or {}))
        return self.resp or {"status": "ok", "retcode": 0, "data": self.data}


def make(tmp: Path, **cfg) -> main.PlateBot:
    files = {k: str(tmp / v) for k, v in {
        "chuni_server_bind_file": "bind.json", "chuni_songs_cache": "songs.json", "rin_jacket_dir": "jackets",
        "lx_secret_file": "lx.json", "stats_file": "stats.json", "usage_file": "usage.json",
        "pjsk_stats_file": "pstats.json",
        "sched_export_dir": "exports"}.items()}
    db = SchedDB(tmp / "sched.db")
    return main.PlateBot({**main.DEFAULT_CONFIG, **files, "owners": [1], **cfg}, main.StateStore(tmp / "state.json"),
                         main.ConnectionHub(), GroupGuard(tmp / "wl.json"), AdminStore(tmp / "admins.json"), db)


def newdir() -> Path:
    return Path(tempfile.mkdtemp(prefix="hardening-"))


# -- 默认配置：不带任何人的号，也不对外监听 ------------------------------- #
D = main.DEFAULT_CONFIG
check("默认没有 bot 主 / 管理员", not D["owners"] and not D["protected_admins"] and not D["super_admins"])
check("默认只听本机", D["host"] == "127.0.0.1")
example = json.loads((Path(main.__file__).parent / "config.example.json").read_text("utf-8"))
check("示例配置里没有写错的键", set(example) <= set(D), set(example) - set(D))

# -- 配置损坏：拒绝启动，而不是退回默认值 --------------------------------- #
for text in ('{"access_token": "x",}', "[]"):
    bad = newdir() / "config.json"
    bad.write_text(text, "utf-8")
    try:
        main.load_config(bad)
        check("损坏的配置要拒绝启动", False, text)
    except SystemExit:
        check("损坏的配置要拒绝启动", True)

# -- 群友写的 CQ 码不能被 bot 当指令发出去 -------------------------------- #
EVIL = "[CQ:at,qq=all]"
bot, conn = make(newdir()), Conn()
asyncio.run(bot._handle_chutheme(EVIL, conn, 100, 200))
asyncio.run(bot._usage_send(conn, "群名 " + EVIL, user_id=1))
check("带 CQ 码的回执按纯文本段发送",
      len(conn.calls) == 2 and all([s["type"] for s in p["message"]] == ["text"] and EVIL in p["message"][0]["data"]["text"]
                                   for _a, p in conn.calls), conn.calls)

# -- 数据文件损坏：留底，不带着残缺名单继续 ------------------------------- #
tmp = newdir()
wl = tmp / "whitelist.json"
wl.write_text(json.dumps({"enabled": True, "groups": {"1": {"added_ts": 1}, "2": {"added_ts": "坏的"}}}), "utf-8")
guard = GroupGuard(wl)
check("白名单读到一半出错：不开启检查，也不留半份名单", not guard.enabled and not guard.groups)
check("白名单原文件留底", len(list(tmp.glob("whitelist.json.corrupt-*"))) == 1)
(tmp / "admins.json").write_text("{", "utf-8")
AdminStore(tmp / "admins.json", seed=[5])
check("管理员名单原文件留底", len(list(tmp.glob("admins.json.corrupt-*"))) == 1)
(tmp / "state.json").write_text("{", "utf-8")
main.StateStore(tmp / "state.json")
check("车牌状态原文件留底", len(list(tmp.glob("state.json.corrupt-*"))) == 1)

# -- 协议端返回空群列表时不能开白名单（否则下次扫描会退掉所有群） --------- #
bot = make(newdir())
asyncio.run(bot._handle_whitelist_toggle("群白名单开启", Conn(data=[]), 100, 1))
check("空群列表：不开启白名单", not bot.guard.enabled)
asyncio.run(bot._handle_whitelist_toggle("群白名单开启", Conn(data=[{"group_id": 100}]), 100, 1))
check("正常群列表：开启并收录现有群", bot.guard.enabled and bot.guard.is_whitelisted(100))

# -- 重连后用新连接 -------------------------------------------------------- #
hub = main.ConnectionHub()
old, new = (SimpleNamespace(key=k, self_id="10000") for k in "ab")
hub.register(old)
hub.register(new)
check("有新旧两条连接时用新的", hub.pick() is new and hub.pick("10000") is new)

# -- 整点提醒：发送失败不算已提醒 ------------------------------------------ #
bot = make(newdir())
hour = (int(time.time()) // 3600 + 1) * 3600
bot.sched.set_enabled("100", True)
bot.sched.set_reminder("100", enabled=True)
ev = bot.sched.create_event("100", "e", hour - 7200, hour + 7200)
bot.sched.replace_slot_people(bot.sched.add_slot(ev, hour, hour + 3600), [("200", "甲", "主号")])
lost = Conn(resp={"status": "failed", "retcode": -2, "data": None})
check("连接断开：不算发出", asyncio.run(bot.run_reminders(hour - 60, lost)) == 0)
check("连上后补发", asyncio.run(bot.run_reminders(hour - 40, Conn())) == 1)
check("同一个整点不重复发", asyncio.run(bot.run_reminders(hour - 20, Conn())) == 0)

# -- 两期重叠：提醒取排了人的那期 ------------------------------------------- #
ev2 = bot.sched.create_event("100", "e2", hour - 3600, hour + 3600)
empty_slot = bot.sched.add_slot(ev2, hour, hour + 3600)
check("重叠时取排了人的班次", [p["qq"] for p in bot.sched.find_slot_at("100", hour)["assignees"]] == ["200"])

# -- 导入是一个事务 --------------------------------------------------------- #
try:
    with bot.sched.tx():
        bot.sched.replace_slot_people(empty_slot, [("201", "乙", "主号")])
        bot.sched.ensure_slot(ev2, hour - 3600, hour)
        raise main.SchedError("中途出错")
except main.SchedError:
    pass
check("中途出错全部撤销", len(bot.sched.list_slots(ev2)) == 1 and not bot.sched.list_slots(ev2)[0]["assignees"])
bot.sched.replace_slot_people(empty_slot, [("201", "乙", "主号")])
check("撤销之后还能正常写入", len(bot.sched.list_slots(ev2)[0]["assignees"]) == 1)


# -- /rin bind：不管成不成功，都要处理含卡号的消息 --------------------------- #
class RinConn(Conn):
    def __init__(self, role: str) -> None:
        super().__init__(data={"role": role})


def rin_bind(role: str, found: bool) -> tuple[list[str], str]:
    def lookup(_card: str) -> int:
        if not found:
            raise main.RinError("没找到")
        return 7
    b, c = make(newdir()), RinConn(role)
    b.rin.lookup_extid = lookup
    event = {"message_id": 5, "sender": {"role": "member"}}
    asyncio.run(b._handle_rinbind("0" * 20, event, c, 100, 200, "10000"))
    return [a for a, _p in c.calls], c.calls[-1][1]["message"][0]["data"]["text"]


for found, word in ((True, "绑定成功"), (False, "没找到")):
    acts, text = rin_bind("admin", found)
    check("bot 是管理员：撤回卡号", "delete_msg" in acts and word in text and "已撤回" in text, text)
    acts, text = rin_bind("member", found)
    check("bot 撤不了：提示手动撤回", "delete_msg" not in acts and word in text and "手动撤回" in text, text)

# -- xlsx 上限 -------------------------------------------------------------- #
tmp = newdir()
book = xlsx_export.write_table(tmp / "a.xlsx", ["x"], [["1"]])
with zipfile.ZipFile(book) as zf:
    parts = {n: zf.read(n) for n in zf.namelist()}
sheet = parts["xl/worksheets/sheet1.xml"].decode("utf-8")
far = sheet.replace("</sheetData>", '<row r="999999999"><c r="A999999999"><v>1</v></c></row>'
                    '<row r="3"><c r="ZZZZZ3"><v>1</v></c></row></sheetData>')
with zipfile.ZipFile(tmp / "far.xlsx", "w") as zf:
    for n, b in parts.items():
        zf.writestr(n, far if n.endswith("sheet1.xml") else b)
grid = xlsx_export.read_book(tmp / "far.xlsx")[0][1]
check("超远的行列被忽略，正常内容照读", grid == [["x"], ["1"]], (len(grid), grid[:3]))
with zipfile.ZipFile(tmp / "bomb.xlsx", "w", zipfile.ZIP_DEFLATED) as zf:
    for n, b in parts.items():
        zf.writestr(n, b)
    zf.writestr("xl/pad.bin", b"\0" * (xlsx_export.MAX_UNZIPPED + 1))
try:
    xlsx_export.read_book(tmp / "bomb.xlsx")
    check("压缩炸弹被拒", False)
except ValueError:
    check("压缩炸弹被拒", True)


# -- HTTP：鉴权 ------------------------------------------------------------- #
async def http_checks() -> None:
    d = newdir()
    b = make(d)
    app = main.create_app({**b.cfg, "access_token": "密钥"}, b.state, main.ConnectionHub(), b.guard, b.admins, b.sched)
    async with TestClient(TestServer(app)) as cli:
        check("反向 WS 没带 token 被拒", (await cli.get("/onebot/v11/ws")).status == 401)
        check("反向 WS token 不对被拒", (await cli.get("/onebot/v11/ws", params={"access_token": "x"})).status == 401)
        check("本机可以读 /pjsk/groups", (await cli.get("/pjsk/groups")).status == 200)
        route = next(r for r in app.router.routes() if r.resource.canonical == "/pjsk/groups")
        for headers, want in (({}, 403), ({"Authorization": "Bearer x"}, 403)):
            req = SimpleNamespace(remote="203.0.113.9", headers=headers, query={})
            resp: web.Response = await route.handler(req)
            check("外部请求读 /pjsk/groups 被拒", resp.status == want, resp.status)
        good = SimpleNamespace(remote="203.0.113.9", headers={"Authorization": "Bearer 密钥"}, query={})
        check("外部请求带对 token 可以读", (await route.handler(good)).status == 200)


asyncio.run(http_checks())

print("断言通过 {}，失败 {}".format(ok, fail))
sys.exit(1 if fail else 0)
