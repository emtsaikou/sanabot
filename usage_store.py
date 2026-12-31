#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每个群的 bot 使用情况（/群统计 用）：最后发言、最后一次指令、各指令次数、每日指令数。

口径
----
* 「指令」= 以 / 开头的消息（同号上其他 bot 的指令也算：退群会影响所有 bot）。
  其中能认出是 sanabot 的（见 SANA_FEATURES）另记 ``last_sana``。
  sanabot 自己的其他前缀（! . 。）只在认得出是 sanabot 指令时才算，免得把「。。。」当指令。
* 车牌：本群开着车牌检测且有人发 5 位数字 → 记一次「车牌」。
* 不记 bot 自己发的消息；/群统计 本身不算使用（bot 主查看不应让群显得活跃）。

存 ``group_usage.json``（运行数据，部署别覆盖），和 bot_stats 一起 60 秒落一次盘。
"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from json_store import quarantine, write_json

LOG = logging.getLogger("plate-bot.usage")

# 指令首词 → sanabot 功能分类（首词小写比较）
SANA_FEATURES: Dict[str, str] = {}
for _feat, _words in {
    "计算": ["dz", "dzex"],
    "排表": ["pb", "添加cn", "cnlist", "cn名册", "创建排表", "pbn", "清除排表", "清空排表", "pbc",
           "查看排表", "推时", "替换", "auto", "开启提醒", "恢复提醒", "取消提醒"],
    "车牌": ["车牌", "开启车牌检测", "打开车牌检测", "车牌检测开启", "车牌检测打开", "关闭车牌检测",
           "车牌检测关闭", "车牌检测状态", "查询车牌检测", "车牌检测"],
    "中二": ["chub50", "chu", "chutheme", "rin", "lx"],
    "通用": ["help", "帮助", "指令", "菜单", "status", "状态", "bye", "退群", "移除bot", "移除机器人",
           "确认", "确定"],
    "管理": ["群白名单开启", "开启群白名单", "白名单开启", "群白名单关闭", "关闭群白名单", "白名单关闭",
           "群白名单状态", "白名单状态", "查询群白名单", "添加群白名单", "移除群白名单",
           "addadmin", "deladmin", "adminlist", "管理员列表", "pjsk统计"],
}.items():
    for _w in _words:
        SANA_FEATURES[_w.lower()] = _feat

# PJSK 统计出图（独立进程，同一个 QQ 号）：算作 sanabot 的使用，词表是它的全部指令首词。
# 那边只认「/」开头，所以这些词不接受 ! . 。前缀。
PJSK_WORDS = frozenset(_w.lower() for _w in [
    "阶梯", "记录", "双人", "特殊", "节日", "配队", "花色", "年份", "年份统计", "角色矩阵", "虚拟歌手矩阵",
    "烤森娃娃", "歌曲", "四星数", "限定数", "分卡数", "四星分卡数", "报酬数", "P分数", "普分数", "奶卡数",
    "判卡数", "三星数", "二星数", "Banner数", "限Ban数", "百六限定数", "百六限Ban数", "上次四星", "上次限定",
    "四星最长", "四星最短", "限定最长", "限定最短", "Ban最长", "Ban最短", "各团同池", "同池", "同活",
    "VS上次四星", "VS四星数", "团分", "原V", "CFES", "BFES", "特殊限定", "日挑", "支援", "各团歌曲总览",
    "书下", "Anvo", "双人曲", "3DMV", "2DMV", "翻唱专辑", "翻唱专辑统计", "愚人节曲",
])
for _w in PJSK_WORDS:
    SANA_FEATURES.setdefault(_w, "PJSK")

REPORT_WORDS = {"群统计", "groupstat"}          # /群统计 本身不计入使用
SLASHES = "/／"
SANA_PREFIXES = "/／!！.。"
_ZW_RE = re.compile("[\u200b-\u200f\u2060\ufeff]")
_CQ_RE = re.compile(r"\[CQ:[^\]]*\]")
_TAIL_DIGITS_RE = re.compile(r"^(.*?\D)\d{3,}$")
PLATE_RE = re.compile(r"^\d{5}$")
MAX_CMDS_PER_GROUP = 40
KEEP_DAYS = 60


def command_word(text: str) -> Optional[str]:
    """消息 → 指令首词（小写、去前缀、去粘连的长数字）；不是指令返回 None。"""
    t = _ZW_RE.sub("", _CQ_RE.sub("", text or "")).strip()
    if len(t) < 2:
        return None
    t = unicodedata.normalize("NFKC", t)
    prefix, rest = t[0], t[1:].lstrip()
    if prefix not in SANA_PREFIXES or not rest:
        return None
    word = rest.split()[0].lower()[:20]
    m = _TAIL_DIGITS_RE.match(word)          # /card1508 → card；/lxbind100115… → lxbind
    if m:
        word = m.group(1)
    if prefix not in SLASHES and (word not in SANA_FEATURES or word in PJSK_WORDS):
        return None                          # ! . 。只认 sanabot 自己的指令（PJSK 出图只认 /）
    return word


def feature_of(word: str) -> Optional[str]:
    return SANA_FEATURES.get((word or "").lower())


class GroupUsage:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.groups: Dict[str, Dict[str, Any]] = {}
        self.since: float = time.time()          # 最早一条记录的时间（回填会往前推）
        self.backfilled_until: float = 0.0
        self._dirty = False
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text("utf-8"))
                self.since = float(raw.get("since") or self.since)
                self.backfilled_until = float(raw.get("backfilled_until") or 0)
                for gid, g in (raw.get("groups") or {}).items():
                    if isinstance(g, dict):
                        self.groups[str(gid)] = self._clean(g)
            except Exception:  # noqa: BLE001
                quarantine(self.path)
        else:
            self._dirty = True

    @staticmethod
    def _clean(g: Dict[str, Any]) -> Dict[str, Any]:
        def f(v: Any) -> Optional[float]:
            try:
                return float(v) if v else None
            except (TypeError, ValueError):
                return None
        cmds: Dict[str, List[float]] = {}
        for w, v in (g.get("cmds") or {}).items():
            try:
                cmds[str(w)] = [int(v[0]), float(v[1])]
            except (TypeError, ValueError, IndexError):
                continue
        return {"last_msg": f(g.get("last_msg")), "last_cmd": f(g.get("last_cmd")),
                "last_sana": f(g.get("last_sana")), "joined": f(g.get("joined")),
                "days": {str(d): int(n) for d, n in (g.get("days") or {}).items()},
                "cmds": cmds}

    def _g(self, gid: Any) -> Dict[str, Any]:
        return self.groups.setdefault(str(gid), self._clean({}))

    # -- 记录 ------------------------------------------------------------ #
    def note_message(self, gid: Any, ts: Optional[float] = None) -> None:
        ts = ts or time.time()
        g = self._g(gid)
        if not g["last_msg"] or ts > g["last_msg"]:
            g["last_msg"] = ts
        self.since = min(self.since, ts)
        self._dirty = True

    def note_command(self, gid: Any, word: str, ts: Optional[float] = None) -> None:
        if not word or word in REPORT_WORDS:
            return
        ts = ts or time.time()
        g = self._g(gid)
        if not g["last_cmd"] or ts > g["last_cmd"]:
            g["last_cmd"] = ts
        if feature_of(word) and (not g["last_sana"] or ts > g["last_sana"]):
            g["last_sana"] = ts
        day = datetime.fromtimestamp(ts).date().isoformat()
        g["days"][day] = g["days"].get(day, 0) + 1
        c = g["cmds"].setdefault(word, [0, ts])
        c[0] += 1
        c[1] = max(c[1], ts)
        if len(g["cmds"]) > MAX_CMDS_PER_GROUP:       # 挤掉最久没用的
            oldest = min(g["cmds"], key=lambda k: g["cmds"][k][1])
            g["cmds"].pop(oldest, None)
        self.since = min(self.since, ts)
        self._dirty = True

    def note_join(self, gid: Any, ts: Optional[float] = None) -> None:
        self._g(gid)["joined"] = ts or time.time()
        self._dirty = True

    def note_text(self, gid: Any, text: str, *, plate_enabled: bool = False,
                  ts: Optional[float] = None) -> Optional[str]:
        """一条群消息的全部记录逻辑。返回记下的指令首词。"""
        self.note_message(gid, ts)
        word = command_word(text)
        if word is None and plate_enabled and PLATE_RE.match(_CQ_RE.sub("", text or "").strip()):
            word = "车牌"
        if word:
            self.note_command(gid, word, ts)
        return word

    # -- 统计 ------------------------------------------------------------ #
    def recent_count(self, gid: Any, days: int = 30, today: Optional[date] = None) -> int:
        g = self.groups.get(str(gid))
        if not g:
            return 0
        cutoff = ((today or date.today()) - timedelta(days=days - 1)).isoformat()
        return sum(n for d, n in g["days"].items() if d >= cutoff)

    def top_commands(self, gid: Any, n: int = 3) -> List[Tuple[str, int, bool]]:
        """[(首词, 次数, 是否 sanabot)]，按次数降序。"""
        g = self.groups.get(str(gid))
        if not g:
            return []
        items = sorted(g["cmds"].items(), key=lambda kv: (-kv[1][0], -kv[1][1]))
        return [(w, int(v[0]), bool(feature_of(w))) for w, v in items[:n]]

    def get(self, gid: Any) -> Optional[Dict[str, Any]]:
        return self.groups.get(str(gid))

    # -- 落盘 ------------------------------------------------------------ #
    def flush(self) -> bool:
        if not self._dirty:
            return False
        cutoff = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
        for g in self.groups.values():
            g["days"] = {d: n for d, n in g["days"].items() if d >= cutoff}
        data = {"since": self.since, "backfilled_until": self.backfilled_until,
                "groups": self.groups}
        try:
            write_json(self.path, data, indent=None, separators=(",", ":"))
            self._dirty = False
            return True
        except OSError:
            LOG.exception("写群使用记录失败（%s）", self.path)
            return False


def rel_time(ts: Optional[float], now: Optional[float] = None) -> str:
    """'刚刚' / '25分钟前' / '3小时前' / '5天前'；None → '无记录'。"""
    if not ts:
        return "无记录"
    s = max(0, (now or time.time()) - ts)
    if s < 60:
        return "刚刚"
    if s < 3600:
        return "{}分钟前".format(int(s // 60))
    if s < 86400:
        return "{}小时前".format(int(s // 3600))
    return "{}天前".format(int(s // 86400))


def days_ago(ts: Optional[float], now: Optional[float] = None) -> Optional[float]:
    return None if not ts else max(0.0, ((now or time.time()) - ts) / 86400)


def sort_key(g: Optional[Dict[str, Any]]) -> Tuple[float, float]:
    """最久没用的排前面：没有指令记录的最前，再按最后发言。"""
    if not g:
        return (0.0, 0.0)
    return (g.get("last_cmd") or 0.0, g.get("last_msg") or 0.0)
