#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""过滤代理的端到端自测：起一个假上游 bot + 一个假 LLBot，走真实 WS 链路。

用法：
    python tools/test_proxy.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

from aiohttp import ClientSession, WSMsgType, web

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import maibot_proxy as mp  # noqa: E402

UPSTREAM_PORT = 19099
PROXY_PORT = 18099
GROUP_ID = 123456789
SELF_ID = 10000

received: list[dict] = []
failures: list[str] = []
mid = 0


def check(name: str, cond: bool) -> None:
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        failures.append(name)


def event(text: str, group_id: int = GROUP_ID) -> str:
    global mid
    mid += 1
    return json.dumps({
        "time": int(time.time()), "self_id": SELF_ID,
        "post_type": "message", "message_type": "group",
        "message_id": mid, "group_id": group_id, "user_id": 20001,
        "raw_message": text,
        "sender": {"user_id": 20001, "role": "member"},
        "message": [{"type": "text", "data": {"text": text}}],
    }, ensure_ascii=False)


def texts() -> list[str]:
    return [str((p.get("message") or [{}])[0].get("data", {}).get("text", ""))
            for p in received if p.get("post_type") == "message"]


def msg_count() -> int:
    return sum(1 for p in received if p.get("post_type") == "message")


async def start_upstream() -> web.AppRunner:
    """假上游：记录收到的每一帧，收到 action 就回一个 echo 响应。"""
    async def handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=None, max_msg_size=0)
        await ws.prepare(request)
        async for msg in ws:
            if msg.type is not WSMsgType.TEXT:
                continue
            payload = json.loads(msg.data)
            if "action" in payload:
                await ws.send_str(json.dumps(
                    {"status": "ok", "retcode": 0, "data": {"ok": True},
                     "echo": payload.get("echo")}, ensure_ascii=False))
            else:
                received.append(payload)
        return ws

    app = web.Application()
    app.router.add_get("/onebot/v11/ws", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", UPSTREAM_PORT).start()
    return runner


async def start_proxy() -> tuple[web.AppRunner, ClientSession]:
    cfg = dict(mp.DEFAULT_CONFIG)
    cfg.update({
        "listen_host": "127.0.0.1", "listen_port": PROXY_PORT,
        "ws_path": "/onebot/v11/ws",
        "upstream": f"ws://127.0.0.1:{UPSTREAM_PORT}/onebot/v11/ws",
        "trigger": "导", "pass_prefixes": ["/", "／"], "rewrite": True,
        "group_ids": [], "log_level": "WARNING",
    })
    session = ClientSession()
    app = mp.create_app(cfg, session)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PROXY_PORT).start()
    return runner, session


async def main() -> int:
    up = await start_upstream()
    proxy, proxy_session = await start_proxy()
    await asyncio.sleep(0.2)

    async with ClientSession() as session:
        async with session.ws_connect(
            f"ws://127.0.0.1:{PROXY_PORT}/onebot/v11/ws",
            headers={"X-Self-ID": str(SELF_ID), "X-Client-Role": "Universal"},
        ) as ws:
            print("假 LLBot 已通过代理连上假上游")

            async def send(raw: str, wait: float = 0.25) -> None:
                await ws.send_str(raw)
                await asyncio.sleep(wait)

            # 1. 会误触发的消息被拦掉
            await send(event("导员还专门嘱咐留着军训服到时候干这个用"))
            check("「导」开头的聊天被拦截", received == [])

            # 2. 只发一个「导」也拦
            await send(event("导"))
            check("单独一个「导」也被拦截", received == [])

            # 3. /导 前缀会被去掉斜杠后转发
            await send(event("/导 绑定"))
            check("/导 去掉斜杠后转发为「导 绑定」", texts() == ["导 绑定"])

            # 4. 全角 ／导 同样处理
            await send(event("／导 导出"))
            check("／导 也能改写为「导 导出」", texts()[-1] == "导 导出")

            # 5. 普通消息原样透传
            await send(event("今天有人打日服吗"))
            check("普通聊天原样转发", texts()[-1] == "今天有人打日服吗")

            # 6. 5 位数字车牌照常透传（不受影响）
            await send(event("12345"))
            check("5 位数字照常转发", texts()[-1] == "12345")

            # 7. 「导师」这种也拦（因为第一个字是导）
            await send(event("导师说下周考试"))
            check("「导师…」同样被拦截", texts()[-1] == "12345")

            # 8. 非 message 事件（心跳）不拦
            await send(json.dumps({"time": int(time.time()), "self_id": SELF_ID,
                                   "post_type": "meta_event", "meta_event_type": "heartbeat",
                                   "interval": 30000}, ensure_ascii=False))
            check("心跳事件原样转发", received[-1].get("post_type") == "meta_event")

            # 9. API 调用与回包双向通
            await ws.send_str(json.dumps({"action": "send_group_msg",
                                          "params": {"group_id": GROUP_ID, "message": "hi"},
                                          "echo": "e1"}, ensure_ascii=False))
            resp = await asyncio.wait_for(ws.receive(), timeout=3)
            got = json.loads(resp.data) if resp.type is WSMsgType.TEXT else {}
            check("上游 API 回包能回到 LLBot", got.get("echo") == "e1" and got.get("retcode") == 0)

            # 10. 被拦的消息不会出现在上游
            check("被拦消息没有漏到上游", "导员还专门嘱咐留着军训服到时候干这个用" not in texts())
            check("上游共收到 4 条消息事件", msg_count() == 4)

            print("\n最终上游收到：", texts())

    await proxy.cleanup()
    await up.cleanup()
    await proxy_session.close()
    print("\n拦截 %d 条 / 改写 %d 条 / 透传 %d 条" % (
        mp.STATS["dropped"], mp.STATS["rewritten"], mp.STATS["passed"]))
    if failures:
        print("失败用例：", "；".join(failures))
        return 1
    print("全部用例通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
