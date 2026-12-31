#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""/status 用的数据：收发消息计数（落盘）+ 服务器指标（读 /proc，无第三方依赖）。

收发计数
--------
OneBot v11 没有「历史消息数」接口，只能自己数：

* 收 = 账号收到的每条 message 事件（群聊 + 私聊；所有事件都会推给本 bot，所以等于整个账号）
* 发 = 默认数本 bot 成功调用的发送接口（send_group_msg / send_msg / 合并转发 …）。
  如果协议端开了「上报自身消息」（post_type=message_sent，或 user_id==self_id 的 message），
  就改成数这些上报 —— 那是整个账号发出的（含同号上其他 bot 的消息），且不会和 API 计数重复。

计数存 ``bot_stats.json``（运行数据，部署别覆盖）：60 秒落一次盘 + 退出时落盘，丢一分钟无所谓。
"""
from __future__ import annotations

import json
import logging
import os
import platform
import shutil
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from json_store import quarantine, write_json

LOG = logging.getLogger("plate-bot.stats")

SEND_ACTIONS = frozenset({
    "send_group_msg", "send_private_msg", "send_msg",
    "send_group_forward_msg", "send_private_forward_msg", "send_forward_msg",
})


class MessageStats:
    def __init__(self, path: Path, *, keep_days: int = 60) -> None:
        self.path = Path(path)
        self.keep_days = keep_days
        self.since = date.today().isoformat()
        self.total = {"recv": 0, "sent": 0}
        self.days: Dict[str, Dict[str, int]] = {}
        self.self_report = False        # 协议端会上报自身消息 → 发出改数上报
        self.account_stat = False       # 协议端 get_status 给了账号级「已发送」计数 → 发出按它的增量算
        self._acct_last: Optional[int] = None   # 上一次看到的账号已发送计数（只在内存：基线）
        self._dirty = False
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text("utf-8"))
                self.since = str(raw.get("since") or self.since)
                self.total = {k: int((raw.get("total") or {}).get(k) or 0) for k in ("recv", "sent")}
                self.days = {str(d): {k: int(v.get(k) or 0) for k in ("recv", "sent")}
                             for d, v in (raw.get("days") or {}).items() if isinstance(v, dict)}
                self.self_report = bool(raw.get("self_report"))
                self.account_stat = bool(raw.get("account_stat"))
            except Exception:  # noqa: BLE001
                quarantine(self.path)
        else:
            self._dirty = True          # 首次运行就把 since 落盘

    # -- 计数 ------------------------------------------------------------ #
    def _bump(self, key: str, today: Optional[str] = None) -> None:
        d = today or date.today().isoformat()
        self.total[key] += 1
        self.days.setdefault(d, {"recv": 0, "sent": 0})[key] += 1
        self._dirty = True

    def note_recv(self, today: Optional[str] = None) -> None:
        self._bump("recv", today)

    def note_self_message(self, today: Optional[str] = None) -> None:
        """协议端上报了一条「自己发出」的消息。"""
        if not self.self_report:
            self.self_report = True
            LOG.info("协议端会上报自身消息：发出计数改为按上报统计（整个账号）")
        self._bump("sent", today)

    def note_api_sent(self, action: str, today: Optional[str] = None) -> None:
        """本 bot 成功调用了一次发送接口。已切到上报 / 账号计数模式时不再重复计。"""
        if action in SEND_ACTIONS and not self.self_report and not self.account_stat:
            self._bump("sent", today)

    def note_account_sent_total(self, value: int, today: Optional[str] = None) -> int:
        """协议端报来的「账号已发送消息总数」（自协议端登录起累计）。按增量记进发出，返回本次增量。

        第一次看到只当基线；数字变小 = 协议端重启过，从 0 重新算。上报自身消息模式优先，此时不用它。
        """
        v = int(value)
        if not self.account_stat:
            self.account_stat = True
            self._dirty = True
            LOG.info("协议端提供账号级已发送计数：发出改为按整个账号统计")
        last, self._acct_last = self._acct_last, v
        if last is None or self.self_report:
            return 0
        delta = v - last if v >= last else v
        for _ in range(max(0, min(delta, 100000))):
            self._bump("sent", today)
        return delta

    @property
    def scope(self) -> str:
        return "整个账号" if (self.self_report or self.account_stat) else "本 bot"

    def today(self, today: Optional[str] = None) -> Dict[str, int]:
        return dict(self.days.get(today or date.today().isoformat(), {"recv": 0, "sent": 0}))

    # -- 落盘 ------------------------------------------------------------ #
    def flush(self) -> bool:
        if not self._dirty:
            return False
        cutoff = (date.today() - timedelta(days=self.keep_days)).isoformat()
        self.days = {d: v for d, v in self.days.items() if d >= cutoff}
        data = {"since": self.since, "total": self.total, "self_report": self.self_report,
                "account_stat": self.account_stat,
                "days": dict(sorted(self.days.items()))}
        try:
            write_json(self.path, data, indent=1)
            self._dirty = False
            return True
        except OSError:
            LOG.exception("写消息统计失败（%s）", self.path)
            return False


def account_sent_from_status(data: Any) -> Optional[int]:
    """从 get_status 的 data 里找账号级「已发送消息数」：兼容 go-cqhttp 风格（stat.MessageSent）
    和 snake_case（stat.message_sent）；找不到返回 None。"""
    if not isinstance(data, dict):
        return None
    for holder in (data.get("stat"), data.get("statistics"), data):
        if not isinstance(holder, dict):
            continue
        for key in ("message_sent", "MessageSent", "messageSent", "msg_sent"):
            v = holder.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                return int(v)
    return None


# --------------------------------------------------------------------------- #
# 服务器指标（Linux /proc；别的系统拿不到就返回 None，图上显示「—」）
# --------------------------------------------------------------------------- #
def cpu_times() -> Optional[Tuple[int, int]]:
    """(busy, total) jiffies，两次相减算占用率。"""
    try:
        with open("/proc/stat", encoding="ascii") as f:
            parts = [int(x) for x in f.readline().split()[1:]]
    except (OSError, ValueError):
        return None
    idle = parts[3] + (parts[4] if len(parts) > 4 else 0)     # idle + iowait
    total = sum(parts[:8])                                     # 不含 guest（已计入 user）
    return total - idle, total


def cpu_percent(a: Optional[Tuple[int, int]], b: Optional[Tuple[int, int]]) -> Optional[float]:
    if not a or not b or b[1] <= a[1]:
        return None
    return max(0.0, min(100.0, (b[0] - a[0]) * 100.0 / (b[1] - a[1])))


def meminfo() -> Optional[Tuple[int, int]]:
    """(已用, 总量) 字节；已用 = MemTotal - MemAvailable。"""
    try:
        vals: Dict[str, int] = {}
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                k, _, rest = line.partition(":")
                vals[k] = int(rest.split()[0]) * 1024
        total = vals["MemTotal"]
        avail = vals.get("MemAvailable", vals.get("MemFree", 0))
        return total - avail, total
    except (OSError, ValueError, KeyError, IndexError):
        return None


def disk(path: str = "/") -> Optional[Tuple[int, int]]:
    try:
        du = shutil.disk_usage(path)
        return du.used, du.total
    except OSError:
        return None


def loadavg() -> Optional[Tuple[float, float, float]]:
    try:
        a, b, c = os.getloadavg()
        return a, b, c
    except (OSError, AttributeError):
        return None


def system_uptime() -> Optional[float]:
    try:
        with open("/proc/uptime", encoding="ascii") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def process_rss() -> Optional[int]:
    try:
        with open("/proc/self/status", encoding="ascii") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def os_name() -> str:
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.system()


def fmt_duration(seconds: Optional[float]) -> str:
    """'3天4小时' / '5小时12分' / '8分钟'；None → '—'。"""
    if seconds is None:
        return "—"
    s = int(max(seconds, 0))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m = s // 60
    if d:
        return "{}天{}小时".format(d, h)
    if h:
        return "{}小时{}分".format(h, m)
    return "{}分钟".format(m) if m else "不到1分钟"


def fmt_bytes(n: Optional[int]) -> str:
    if n is None:
        return "—"
    for unit, size in (("TB", 1 << 40), ("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= size:
            v = n / size
            return ("{:.1f}" if v < 100 else "{:.0f}").format(v) + " " + unit
    return "{} B".format(n)


def days_since(day: str, today: Optional[date] = None) -> Optional[int]:
    """从某天（YYYY-MM-DD）到今天是第几天：当天算第 1 天。"""
    try:
        start = date.fromisoformat(str(day))
    except ValueError:
        return None
    return ((today or date.today()) - start).days + 1

