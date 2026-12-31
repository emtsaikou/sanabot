#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bot 管理员（超级用户）名单。

config.json 里的 `super_admins` 只是**初始种子**：第一次启动时拷进 admins.json，
之后一律以 admins.json 为准，这样 /addadmin、/deladmin 改的是独立数据文件，
不会去重写 config.json（否则会把所有默认值一起写进去）。

    {
      "admins": ["123456789"]
    }
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Iterable, List, Optional

from json_store import quarantine, write_json


class AdminStore:
    def __init__(self, path: Path, seed: Optional[Iterable[Any]] = None) -> None:
        self.path = path
        self.admins: List[str] = []
        self._lock = asyncio.Lock()
        self._loaded_from_file = self._load()
        if not self._loaded_from_file:
            self.admins = [str(x).strip() for x in (seed or []) if str(x).strip()]
            if self.admins:
                self._save_sync()

    def _load(self) -> bool:
        if not self.path.exists():
            return False
        try:
            raw = json.loads(self.path.read_text("utf-8"))
            items = raw.get("admins") if isinstance(raw, dict) else raw
            self.admins = [str(x).strip() for x in (items or []) if str(x).strip()]
            # 去重保序
            seen, uniq = set(), []
            for qq in self.admins:
                if qq not in seen:
                    seen.add(qq)
                    uniq.append(qq)
            self.admins = uniq
            return True
        except Exception:  # noqa: BLE001
            quarantine(self.path)
            self.admins = []
            return False

    def _save_sync(self) -> None:
        write_json(self.path, {"admins": self.admins})

    async def save(self) -> None:
        async with self._lock:
            self._save_sync()

    def save_sync(self) -> None:
        """同步落盘。用于事件循环启动前（如启动时的一次性迁移）。"""
        self._save_sync()

    # -- 查询 ----------------------------------------------------------- #
    def contains(self, qq: Any) -> bool:
        return str(qq).strip() in self.admins

    def count(self) -> int:
        return len(self.admins)

    def listing(self) -> List[str]:
        return list(self.admins)

    # -- 修改（调用方负责 save） ----------------------------------------- #
    def add(self, qq: Any) -> bool:
        qq = str(qq).strip()
        if not qq or qq in self.admins:
            return False
        self.admins.append(qq)
        return True

    def remove(self, qq: Any) -> bool:
        qq = str(qq).strip()
        if qq not in self.admins:
            return False
        self.admins.remove(qq)
        return True
