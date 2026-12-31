#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OneBot v11 反向 WS 过滤代理：拦掉会误触发上游 bot 的消息。

拓扑：

    LLBot  ──(ws-reverse)──▶  本代理  ──(ws client)──▶  上游 bot（MaiBot，别人的）

为什么需要它
------------
MaiBot 的触发条件是「消息第一个字是 导」，群里正常聊天（如「导员还专门嘱咐…」）
就会被它当成指令抢答。那个 bot 的配置和代码都在别人手上改不了，
但 LLBot 的反向 WS 地址是我们自己管的 —— 把那条连接改指向本代理，
由本代理决定哪些消息真正下发给它。

规则（config 里可调）
--------------------
1. 以「导」开头、没有前缀的消息   → 丢弃（不转发给上游）
2. 以「/导」「／导」开头的消息    → 去掉那个斜杠后转发（上游仍能识别，等于把触发词改成 /导）
3. 其他消息、心跳、API 回包       → 原样双向转发

用法
----
    python maibot_proxy.py -c maibot_proxy.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from aiohttp import ClientSession, WSMsgType, web

BASE_DIR = Path(__file__).resolve().parent
LOG = logging.getLogger("maibot-proxy")

DEFAULT_CONFIG: Dict[str, Any] = {
    "listen_host": "127.0.0.1",
    "listen_port": 8089,
    "ws_path": "/onebot/v11/ws",
    "upstream": "",
    "trigger": "导",
    "pass_prefixes": ["/", "／"],
    "rewrite": True,          # /导xxx 去掉斜杠再转发；false 则整条丢弃
    "group_ids": [],          # 为空 = 所有群、所有消息都过滤
    "forward_headers": ["X-Self-ID", "X-Client-Role", "Authorization"],
    "log_dropped": True,
    "log_level": "INFO",
}

STATS: Dict[str, int] = {"clients": 0, "dropped": 0, "rewritten": 0, "passed": 0}


def load_config(path: Path) -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            user = json.loads(path.read_text("utf-8"))
            if isinstance(user, dict):
                cfg.update({k: v for k, v in user.items() if v is not None})
        except (OSError, ValueError) as exc:
            raise SystemExit("读取配置文件失败（{}）：{}".format(path, exc)) from exc
    return cfg


# --------------------------------------------------------------------------- #
# 消息过滤
# --------------------------------------------------------------------------- #
def _leading_text(payload: Dict[str, Any]) -> tuple[str, str]:
    """取消息「第一个字」所在的文本：返回 (文本, 格式)。

    只有消息真的以纯文本开头才算，@ 开头的消息不动（避免误伤 @机器人 的对话）。
    """
    msg = payload.get("message")
    if isinstance(msg, str):
        return msg, "string"
    if isinstance(msg, list) and msg:
        seg = msg[0]
        if isinstance(seg, dict) and seg.get("type") == "text":
            return str((seg.get("data") or {}).get("text") or ""), "array"
    return "", ""


def _replace_leading_text(payload: Dict[str, Any], kind: str, text: str) -> None:
    if kind == "string":
        payload["message"] = text
        if isinstance(payload.get("raw_message"), str):
            payload["raw_message"] = text
    elif kind == "array":
        payload["message"][0].setdefault("data", {})["text"] = text
        if isinstance(payload.get("raw_message"), str):
            payload["raw_message"] = text


def decide(raw: str, cfg: Dict[str, Any]) -> tuple[str, Optional[str], str]:
    """判断一条原始帧该怎么处理。

    返回 (动作, 新帧, 说明)，动作取值：
        pass   —— 原样转发（新帧为 None）
        send   —— 转发改写后的帧
        drop   —— 丢弃
    """
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return "pass", None, ""
    if not isinstance(payload, dict) or "action" in payload:
        return "pass", None, ""            # API 调用不碰
    if payload.get("post_type") != "message":
        return "pass", None, ""            # 心跳 / 通知不碰

    groups = {str(x) for x in (cfg.get("group_ids") or [])}
    if groups and str(payload.get("group_id")) not in groups:
        return "pass", None, ""

    lead, kind = _leading_text(payload)
    if not lead:
        return "pass", None, ""

    trigger = str(cfg.get("trigger") or "导")
    if not lead.startswith(trigger):
        # 允许带前缀的写法（/导、／导），去前缀后仍以上游能识别的形式转发
        for prefix in (cfg.get("pass_prefixes") or []):
            head = str(prefix) + trigger
            if lead.startswith(head):
                rest = lead[len(head):]
                if not cfg.get("rewrite", True):
                    return "drop", None, "带前缀但 rewrite 关闭"
                new_text = trigger + rest
                _replace_leading_text(payload, kind, new_text)
                return "send", json.dumps(payload, ensure_ascii=False), f"改写为「{new_text[:12]}」"
        return "pass", None, ""

    return "drop", None, f"以「{trigger}」开头：{lead[:16]}"


# --------------------------------------------------------------------------- #
# WS 代理
# --------------------------------------------------------------------------- #
def create_app(cfg: Dict[str, Any], session: ClientSession) -> web.Application:
    upstream_url = str(cfg.get("upstream") or "").strip()
    paths = {str(cfg.get("ws_path") or "/onebot/v11/ws"), "/ws"}

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        client = web.WebSocketResponse(heartbeat=None, max_msg_size=0)
        await client.prepare(request)
        if not upstream_url:
            LOG.error("未配置 upstream，拒绝连接")
            await client.close(code=1011, message=b"upstream not configured")
            return client

        headers = {}
        for name in (cfg.get("forward_headers") or []):
            value = request.headers.get(name)
            if value:
                headers[name] = value

        try:
            upstream = await session.ws_connect(
                upstream_url, headers=headers, heartbeat=None, max_msg_size=0
            )
        except Exception as exc:  # noqa: BLE001
            LOG.error("连接上游失败 %s：%s", upstream_url, exc)
            await client.close(code=1011, message=b"upstream unavailable")
            return client

        STATS["clients"] += 1
        LOG.info("LLBot 已接入，上游 %s 已连通（当前 %d 条连接）", upstream_url, STATS["clients"])

        async def client_to_upstream() -> None:
            async for msg in client:
                if msg.type is WSMsgType.TEXT:
                    action, new_raw, reason = decide(msg.data, cfg)
                    if action == "drop":
                        STATS["dropped"] += 1
                        if cfg.get("log_dropped", True):
                            LOG.info("拦截：%s", reason)
                        continue
                    if action == "send" and new_raw is not None:
                        STATS["rewritten"] += 1
                        LOG.info("改写：%s", reason)
                        await upstream.send_str(new_raw)
                        continue
                    STATS["passed"] += 1
                    await upstream.send_str(msg.data)
                elif msg.type is WSMsgType.BINARY:
                    await upstream.send_bytes(msg.data)
                else:
                    break

        async def upstream_to_client() -> None:
            async for msg in upstream:
                if msg.type is WSMsgType.TEXT:
                    await client.send_str(msg.data)
                elif msg.type is WSMsgType.BINARY:
                    await client.send_bytes(msg.data)
                else:
                    break

        tasks = [asyncio.create_task(client_to_upstream()),
                 asyncio.create_task(upstream_to_client())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if not client.closed:
                await client.close()
            if not upstream.closed:
                await upstream.close()
            STATS["clients"] = max(0, STATS["clients"] - 1)
            LOG.info("连接已断开（当前 %d 条连接）", STATS["clients"])
        return client

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "upstream": upstream_url, **STATS})

    app = web.Application()
    for path in paths:
        app.router.add_get(path, ws_handler)
    app.router.add_get("/health", health)
    app.router.add_get("/", health)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="OneBot v11 消息过滤代理")
    parser.add_argument("-c", "--config", default=str(BASE_DIR / "maibot_proxy.json"))
    args = parser.parse_args()

    cfg = load_config(Path(args.config))
    logging.basicConfig(
        level=getattr(logging, str(cfg.get("log_level", "INFO")).upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    if not cfg.get("upstream"):
        raise SystemExit("配置里缺少 upstream（上游 bot 的 ws 地址）")

    async def run() -> None:
        async with ClientSession() as session:
            app = create_app(cfg, session)
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, str(cfg["listen_host"]), int(cfg["listen_port"]))
            await site.start()
            LOG.info(
                "过滤代理已启动 ws://%s:%s%s → %s（拦截以「%s」开头的消息）",
                cfg["listen_host"], cfg["listen_port"], cfg["ws_path"],
                cfg["upstream"], cfg["trigger"],
            )
            await asyncio.Event().wait()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        LOG.info("已退出")


if __name__ == "__main__":
    main()
