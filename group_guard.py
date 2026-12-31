#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""群白名单：只有白名单里的群允许 bot 待着。

用途：bot 被频繁拉进各种群容易触发风控。开启本功能后，
凡是不在白名单里的群，bot 发现后会提示一句再自动退群。

存储：whitelist.json（和 state.json 同级）

    {
      "enabled": true,
      "groups": {
        "123456789": {"added_ts": 1763..., "by": "987654321",
                      "source": "command|invite|init", "auto_join": false}
      }
    }

source 含义：
    command —— 超级用户用 /添加群白名单 手动加的
    invite  —— 超级用户直接把 bot 拉进群，自动收录
    init    —— 开启功能时快照的「现有群」，保证老群不受影响
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from json_store import quarantine, write_json


class GroupGuard:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.enabled: bool = False
        self.groups: Dict[str, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._load()

    # -- 持久化 ---------------------------------------------------------- #
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text("utf-8"))
            groups: Dict[str, Dict[str, Any]] = {}
            for gid, item in (raw.get("groups") or {}).items():
                if not isinstance(item, dict):
                    item = {}
                groups[str(gid)] = {
                    "added_ts": float(item.get("added_ts") or 0),
                    "by": str(item.get("by") or ""),
                    "source": str(item.get("source") or ""),
                    "auto_join": bool(item.get("auto_join", False)),
                }
            enabled = bool(raw.get("enabled", False))
        except Exception:  # noqa: BLE001
            # 名单不完整时绝不能开着检查：会把没读出来的群全退掉
            quarantine(self.path)
            return
        self.groups, self.enabled = groups, enabled

    async def save(self) -> None:
        async with self._lock:
            write_json(self.path, {"enabled": self.enabled, "groups": self.groups})

    # -- 查询 ------------------------------------------------------------ #
    def is_whitelisted(self, group_id: Any) -> bool:
        return str(group_id) in self.groups

    def get(self, group_id: Any) -> Optional[Dict[str, Any]]:
        return self.groups.get(str(group_id))

    def count(self) -> int:
        return len(self.groups)

    # -- 修改（调用方负责 save） ------------------------------------------ #
    def add(self, group_id: Any, by: str = "", source: str = "",
            auto_join: Optional[bool] = None) -> bool:
        """返回是否为新加入。新条目默认 auto_join=True（加白即自动同意邀请）。"""
        gid = str(group_id)
        is_new = gid not in self.groups
        item = self.groups.setdefault(gid, {
            "added_ts": time.time(), "by": str(by), "source": source, "auto_join": True,
        })
        if source:
            item["source"] = source
        if by:
            item["by"] = str(by)
        if auto_join is not None:
            item["auto_join"] = bool(auto_join)
        return is_new

    def snapshot(self, group_ids: Iterable[Any], by: str = "init") -> int:
        """把一批群直接收进白名单，返回新增数量。"""
        added = 0
        for gid in group_ids:
            if self.add(gid, by=by, source="init"):
                added += 1
        return added

    def remove(self, group_id: Any) -> bool:
        return self.groups.pop(str(group_id), None) is not None

    def set_auto_join(self, group_id: Any, value: bool) -> None:
        gid = str(group_id)
        item = self.groups.setdefault(gid, {
            "added_ts": time.time(), "by": "", "source": "", "auto_join": False,
        })
        item["auto_join"] = bool(value)
