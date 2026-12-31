#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中二查分的「默认服务器 + 各服绑定」存储（JSON）。

结构： QQ -> {
    "server": "rin" | "lx",          # 默认服务器（/chu server 设）
    "theme":  "aurora" | "crystal" | ...,   # B50 皮肤（/chutheme 设）
    "rin":    {"ext_id": <int>, "ts": <int>},   # rinNET：只存 extId，不存明文卡号
    "lx":     {"friend_code": "<15位>", "ts": <int>},  # 落雪：好友码
}

活数据文件（``chuni_server_bind.json``），部署时**绝不能上传覆盖**。
文件很小，同步读写 + 原子替换。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

from json_store import quarantine, write_json

SERVERS = ("rin", "lx")
DEFAULT_THEME = "aurora"
VALID_THEMES = ("aurora", "crystal", "pop", "pixel", "washi", "paper")


class ServerBindStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._data: Dict[str, Dict[str, Any]] = {}
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text("utf-8"))
                if isinstance(raw, dict):
                    self._data = {str(k): v for k, v in raw.items() if isinstance(v, dict)}
            except Exception:  # noqa: BLE001
                quarantine(self.path)

    # -- 默认服务器 ------------------------------------------------------ #
    def get_server(self, qq: Any) -> Optional[str]:
        rec = self._data.get(str(qq))
        s = rec.get("server") if rec else None
        return s if s in SERVERS else None

    def set_server(self, qq: Any, server: str) -> None:
        rec = self._data.setdefault(str(qq), {})
        rec["server"] = server
        self._save()

    # -- B50 分表皮肤 ---------------------------------------------------- #
    def get_theme(self, qq: Any) -> str:
        rec = self._data.get(str(qq))
        t = rec.get("theme") if rec else None
        return t if t in VALID_THEMES else DEFAULT_THEME

    def set_theme(self, qq: Any, theme: str) -> None:
        if theme not in VALID_THEMES:
            raise ValueError(f"unsupported theme: {theme}")
        rec = self._data.setdefault(str(qq), {})
        rec["theme"] = theme
        self._save()

    # -- rinNET 绑定（存 extId） ----------------------------------------- #
    def get_rin(self, qq: Any) -> Optional[int]:
        rec = self._data.get(str(qq))
        v = (rec or {}).get("rin") or {}
        return int(v["ext_id"]) if v.get("ext_id") else None

    def set_rin(self, qq: Any, ext_id: int) -> None:
        rec = self._data.setdefault(str(qq), {})
        rec["rin"] = {"ext_id": int(ext_id), "ts": int(time.time())}
        self._save()

    # -- 落雪绑定（好友码） ---------------------------------------------- #
    def get_lx(self, qq: Any) -> Optional[str]:
        rec = self._data.get(str(qq))
        v = (rec or {}).get("lx") or {}
        return str(v["friend_code"]) if v.get("friend_code") else None

    def set_lx(self, qq: Any, friend_code: str) -> None:
        rec = self._data.setdefault(str(qq), {})
        rec["lx"] = {"friend_code": str(friend_code), "ts": int(time.time())}
        self._save()

    def bound_count(self) -> int:
        """绑定了任一查分服务器（rin / lx）的人数。"""
        return sum(1 for v in self._data.values() if v.get("rin") or v.get("lx"))

    # -- 解绑 ------------------------------------------------------------ #
    def unbind(self, qq: Any, server: str) -> bool:
        rec = self._data.get(str(qq))
        if not rec or server not in rec:
            return False
        rec.pop(server, None)
        self._save()
        return True

    def _save(self) -> None:
        write_json(self.path, self._data, indent=1)
