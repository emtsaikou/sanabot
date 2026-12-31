#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""落雪(lxns)查分数据层：开发者 API 按 15 位好友码查 CHUNITHM B50。

认证：``Authorization: <developer_token>``（实测，不带 Bearer）。
端点（maimai.lxns.net）：
  * ``GET /api/v0/chunithm/player/{friend_code}``        → 玩家信息（name/rating）
  * ``GET /api/v0/chunithm/player/{friend_code}/bests``  → bests(旧曲B30) + new_bests(新曲N20)
落雪已算好 B30/N20 拆分，直接取。曲目 id 与官方/rin 同一套，定数仍用合成曲库(songdb)算单曲 rating。
api_key 是敏感凭据，存服务器活数据文件，绝不入代码/git/日志。
"""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

LOG = logging.getLogger("plate-bot.chuni")

LX_BASE = "https://maimai.lxns.net"
FetchJson = Callable[[str, Dict[str, str], float], Awaitable[Tuple[int, Any]]]


class LxError(Exception):
    """可直接回群的错误。kind: not_found / private / empty / network"""
    def __init__(self, message: str, kind: str = "network") -> None:
        super().__init__(message)
        self.kind = kind


async def _aiohttp_json(url: str, headers: Dict[str, str], timeout: float) -> Tuple[int, Any]:
    import json
    from aiohttp import ClientSession, ClientTimeout
    async with ClientSession(timeout=ClientTimeout(total=timeout), trust_env=False) as s:
        async with s.get(url, headers=headers) as r:
            text = await r.text()
            try:
                return r.status, json.loads(text)
            except ValueError:
                return r.status, text


class ChuniLx:
    def __init__(self, api_key: str, *, base: str = LX_BASE, timeout: float = 15.0,
                 fetch_json: Optional[FetchJson] = None) -> None:
        self.api_key = api_key or ""
        self.base = base.rstrip("/")
        self.timeout = timeout
        self._fetch = fetch_json or _aiohttp_json

    async def _get(self, path: str) -> Tuple[int, Any]:
        headers = {"Authorization": self.api_key}
        try:
            return await self._fetch(self.base + path, headers, self.timeout)
        except Exception as exc:  # noqa: BLE001
            raise LxError("连不上落雪查分器，稍后再试。", "network") from exc

    @staticmethod
    def _data(body: Any) -> Dict[str, Any]:
        return body.get("data") or {} if isinstance(body, dict) else {}

    async def build_b50(self, friend_code: str, songdb: Any, *, updated: str = "",
                        source: str = "落雪"):
        """按好友码查落雪 B50。返回 (B50, stats)。Chart 不带曲绘，由调用方补。"""
        from b50_image import B50, Chart, chart_rating, trunc2

        fc = str(friend_code).strip()
        # 玩家信息
        status, body = await self._get("/api/v0/chunithm/player/{}".format(fc))
        if status == 401:
            raise LxError("落雪开发者 API 鉴权失败（key 不对或没配）。", "network")
        if status == 404:
            raise LxError("落雪上没有这个好友码（没绑定/没导入成绩？）。", "not_found")
        if status == 403:
            raise LxError("这个玩家在落雪设置了不允许第三方查询。", "private")
        if status != 200 or not isinstance(body, dict) or not body.get("success"):
            raise LxError("落雪查分返回异常（HTTP {}），稍后再试。".format(status), "network")
        player = self._data(body)
        name = str(player.get("name") or "?")

        # B30 + N20
        status, body = await self._get("/api/v0/chunithm/player/{}/bests".format(fc))
        if status == 403:
            raise LxError("这个玩家在落雪不允许第三方查成绩。", "private")
        if status != 200 or not isinstance(body, dict) or not body.get("success"):
            raise LxError("落雪取成绩失败（HTTP {}），稍后再试。".format(status), "network")
        data = self._data(body)

        def to_chart(sc: Dict[str, Any]) -> Optional[Chart]:
            try:
                mid = int(sc["id"])
                li = int(sc["level_index"])
                score = int(sc.get("score") or 0)
            except (KeyError, TypeError, ValueError):
                return None
            info = songdb.info(mid, li)
            if info:
                title, level, ds, _ver = info
                ra = trunc2(chart_rating(ds, score))
            else:   # 合成曲库查不到：退用落雪自带字段
                title = str(sc.get("song_name") or "?")
                level = str(sc.get("level") or "")
                ds = 0.0
                ra = float(sc.get("rating") or 0)
            fc_v = str(sc.get("full_combo") or "")
            return Chart(title=title, mid=mid, level_index=li, level=level, ds=ds,
                         score=score, ra=ra, fc=fc_v)

        b30 = [c for c in (to_chart(s) for s in (data.get("bests") or [])) if c][:30]
        n20 = [c for c in (to_chart(s) for s in (data.get("new_bests") or [])) if c][:20]
        if not b30 and not n20:
            raise LxError("落雪上这个号还没有中二成绩。", "empty")
        b50 = B50(name=name, b30=b30, n20=n20, updated=updated, source=source,
                  jacket_source="CHUNITHM-NET")
        stats = {"name": name, "rating": player.get("rating"),
                 "b30": len(b30), "n20": len(n20)}
        return b50, stats
