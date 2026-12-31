#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PJSK 统计出图：按群开关 + /help 里的第 4 张指令表。

* 出图本身不在 sanabot：是另一个独立进程（同一个 QQ 号，协议端的第二条连接）。
  它每 10 秒读一次 sanabot 的 ``GET /pjsk/groups``，只在列出来的群里响应。
* ``/pjsk统计 on|off|状态``（bot 主 / bot 管理员）改这里的开关，存 ``pjsk_stats.json``（活数据，部署别覆盖）。
  文件不存在时按配置 ``pjsk_stats_default_groups`` 起步。
* 开着的群发 /help，聊天记录里会多一个「PJSK 统计出图」节点（``render_pjsk_help`` 画的图）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Union

import help_image
from help_image import HelpCategory, HelpGroup, render_help
from json_store import quarantine, write_json

HELP_NODE_NAME = "PJSK 统计出图"

# 指令和写法以出图进程的指令文档为准；那边改了指令要同步这里。
PJSK_HELP_CATALOG = (
    {"title": "卡牌统计", "en": "CARDS", "hint": "所有人可用", "groups": [
        {"title": "阶梯与记录", "items": [
            ("/四星数 /限定数 /三星数 …", "阶梯分布，发 /阶梯 看全部子项"),
            ("/上次四星 /四星最长 /Ban最长 …", "间隔记录，发 /记录 看全部"),
        ]},
        {"title": "特殊与矩阵", "items": [
            ("/BFES /CFES /团分 /VS四星数 …", "特殊统计，发 /特殊 看全部"),
            ("/各团同池 [团] /同池 /同活", "双人统计"),
            ("/角色矩阵 /虚拟歌手矩阵 /烤森娃娃", "矩阵与娃娃"),
        ]},
        {"title": "年份与节日", "items": [
            ("/年份 [2025|第6年] [卡面 日期]", "按年份统计，可加 三星 二星 常驻 限定"),
            ("/节日 <半周年|周年|新年…>", "节日人选"),
        ]},
    ]},
    {"title": "配队与花色", "en": "TEAMS", "hint": "所有人可用", "groups": [
        {"items": [
            ("/日挑 <角色>", "日挑配队，例 /日挑 ick、/日挑 冬弥"),
            ("/支援 <团> [总集篇]", "支援配队，例 /支援 LN 总集篇"),
            ("/花色 <角色>", "花色统计，例 /花色 ick"),
        ]},
    ]},
    {"title": "歌曲统计", "en": "SONGS", "hint": "所有人可用", "groups": [
        {"items": [
            ("/歌曲 各团 /书下 VS|OC|轮次", "各团歌曲与书下统计"),
            ("/Anvo [翻唱|仅3D|仅2D]", "Another Vocal 统计"),
            ("/双人曲 /3DMV /2DMV /愚人节曲", "其他歌曲统计"),
            ("/翻唱专辑 [文字|曲绘|图文] [仅预测]", "翻唱专辑统计"),
        ]},
    ]},
)
HELP_NOTE = "参数顺序随意，写错会提示可用参数；数据和图片来自 PJSK Planner 网站"


def render_pjsk_help(path: Union[str, Path]) -> Path:
    for cat in PJSK_HELP_CATALOG:
        help_image.CAT_EN.setdefault(cat["title"], cat["en"])
    cats = [HelpCategory(c["title"], c.get("hint", ""), [
        HelpGroup(g.get("title", ""), g.get("hint", ""), g["items"]) for g in c["groups"]])
        for c in PJSK_HELP_CATALOG]
    return render_help(path, cats, title="PJSK", subtitle="统计出图", note=HELP_NOTE)


class PjskStatsGroups:
    """哪些群开了 PJSK 统计出图。"""

    def __init__(self, store: Path, default_groups: Iterable[Any] = ()) -> None:
        self.store = store
        self.groups: Dict[str, Dict[str, Any]] = {}
        if store.exists():
            try:
                raw = json.loads(store.read_text("utf-8"))
                self.groups = {str(k): dict(v) for k, v in (raw.get("groups") or {}).items()}
            except Exception:  # noqa: BLE001
                quarantine(store)
        else:
            now = int(time.time())
            self.groups = {str(g): {"by": "default", "at": now} for g in default_groups if str(g).isdigit()}

    def save(self) -> None:
        write_json(self.store, {"groups": self.groups})

    def is_on(self, group_id: Any) -> bool:
        return str(group_id) in self.groups

    def set_on(self, group_id: Any, on: bool, by: Any = "") -> bool:
        """返回状态是否真的变了。"""
        gid = str(group_id)
        if on == (gid in self.groups):
            return False
        if on:
            self.groups[gid] = {"by": str(by), "at": int(time.time())}
        else:
            self.groups.pop(gid, None)
        self.save()
        return True

    def group_ids(self) -> List[str]:
        return sorted(self.groups)
