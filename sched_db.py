#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""冲榜排表数据库（プロセカ / 世界计划）。

存储：SQLite 单文件（默认 ``sched.db``，和 state.json 同级）。Python 自带 sqlite3，
不用装任何服务；WAL 模式 + busy_timeout，进程内加锁，协程里直接调用即可。

表结构
------
================  ============================================================
events            活动期：一期冲榜一份排表，历史多期可并存
members           群成员 CN 名册：群内 QQ ↔ CN 一一对应（每群独立）
slots             班次：一个时间段，可挂多人（一个班 = 一车/一场）
rest_blocks       auto 休息段：疲劳值恢复，排表上显示成灰色 auto
assignments       排班明细：谁在哪个班次、什么角色
sched_groups      排表功能开关：按群独立，`/pb on` / `/pb off` 写这里
reminder_settings 整点提醒开关：enabled、skip_next（只跳过一次）
sched_log         操作流水：谁、何时、改了什么
meta              键值配置：默认容量等
================  ============================================================

时间约定
--------
所有时间列都是 **unix 秒（整数）**，按本机时区显示（部署时应固定为 Asia/Shanghai）。
``start_ts`` 闭、``end_ts`` 开，即 ``[start, end)``；相邻两班 23:00 结束、
23:00 开始不算重叠。

命令行：``python sched_db.py -d sched.db info`` 可查看库的基本状况。
"""

from __future__ import annotations

import argparse
import contextlib
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

SCHEMA_VERSION = 5

#: 排班角色（可自由填汉字，但回执里按这个顺序展示）
ROLES: Tuple[str, ...] = ("车头", "队员", "替补")
#: 排班状态
ASSIGN_STATUS: Tuple[str, ...] = ("ok", "pending", "leave")
ASSIGN_STATUS_CN = {"ok": "正常", "pending": "待确认", "leave": "请假"}

TSLike = Union[int, float]


class SchedError(Exception):
    """业务校验失败。message 是可直接回给群友的中文，不要带堆栈味。"""


# --------------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------------- #
def now_ts() -> int:
    return int(time.time())


def as_ts(value: TSLike) -> int:
    """把 int/float/数字字符串 统一成 unix 秒。"""
    if isinstance(value, bool):
        raise SchedError("时间格式不对")
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if not text or not text.lstrip("-").isdigit():
        raise SchedError(f"时间格式不对：{value!r}")
    return int(text)


def fmt_ts(ts: Optional[int], *, with_date: bool = True, with_year: bool = False) -> str:
    """时间戳 → 本地时间字符串。默认 ``11-24 20:00``。"""
    if not ts:
        return "--"
    lt = time.localtime(int(ts))
    if with_year:
        return time.strftime("%Y-%m-%d %H:%M", lt)
    if with_date:
        return time.strftime("%m-%d %H:%M", lt)
    return time.strftime("%H:%M", lt)


def fmt_span(start_ts: int, end_ts: int) -> str:
    """``11-24 20:00-23:00``；跨天时两端都带日期。"""
    if time.strftime("%m-%d", time.localtime(start_ts)) == time.strftime(
        "%m-%d", time.localtime(end_ts - 1)
    ):
        return f"{fmt_ts(start_ts)}-{fmt_ts(end_ts, with_date=False)}"
    return f"{fmt_ts(start_ts)}-{fmt_ts(end_ts)}"


def fmt_duration(seconds: int) -> str:
    """秒 → ``3小时30分`` / ``45分``。"""
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds // 60, 60)
    if hours and rest:
        return f"{hours}小时{rest}分"
    if hours:
        return f"{hours}小时"
    return f"{rest}分"


def day_bounds(ts: TSLike) -> Tuple[int, int]:
    """返回 ts 所在自然日的 [00:00, 次日 00:00)。"""
    lt = time.localtime(int(ts))
    start = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)))
    return start, start + 86400


# --------------------------------------------------------------------------- #
# 建表语句
# --------------------------------------------------------------------------- #
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id    TEXT    NOT NULL,
    name        TEXT    NOT NULL,
    start_ts    INTEGER NOT NULL,
    end_ts      INTEGER NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'open',
    kind        TEXT    NOT NULL DEFAULT '',
    target      TEXT    NOT NULL DEFAULT '',
    note        TEXT    NOT NULL DEFAULT '',
    created_by  TEXT    NOT NULL DEFAULT '',
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL,
    CHECK (end_ts > start_ts),
    CHECK (status IN ('open', 'closed'))
);
CREATE INDEX IF NOT EXISTS idx_events_group ON events(group_id, status, start_ts);
CREATE UNIQUE INDEX IF NOT EXISTS uq_events_group_name ON events(group_id, name);

CREATE TABLE IF NOT EXISTS members (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id    TEXT    NOT NULL,
    qq          TEXT    NOT NULL,
    cn          TEXT    NOT NULL,
    game_id     TEXT    NOT NULL DEFAULT '',
    note        TEXT    NOT NULL DEFAULT '',
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL,
    UNIQUE (group_id, qq)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_members_cn ON members(group_id, cn);
CREATE INDEX IF NOT EXISTS idx_members_group ON members(group_id);

CREATE TABLE IF NOT EXISTS slots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    group_id    TEXT    NOT NULL,
    start_ts    INTEGER NOT NULL,
    end_ts      INTEGER NOT NULL,
    title       TEXT    NOT NULL DEFAULT '',
    capacity    INTEGER NOT NULL DEFAULT 5,
    note        TEXT    NOT NULL DEFAULT '',
    created_by  TEXT    NOT NULL DEFAULT '',
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL,
    CHECK (end_ts > start_ts),
    CHECK (capacity >= 0)
);
CREATE INDEX IF NOT EXISTS idx_slots_event ON slots(event_id, start_ts);
CREATE INDEX IF NOT EXISTS idx_slots_range ON slots(event_id, end_ts, start_ts);

CREATE TABLE IF NOT EXISTS assignments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    slot_id     INTEGER NOT NULL REFERENCES slots(id) ON DELETE CASCADE,
    qq          TEXT    NOT NULL,
    cn          TEXT    NOT NULL DEFAULT '',
    role        TEXT    NOT NULL DEFAULT '队员',
    status      TEXT    NOT NULL DEFAULT 'ok',
    note        TEXT    NOT NULL DEFAULT '',
    created_at  INTEGER NOT NULL,
    CHECK (status IN ('ok', 'pending', 'leave'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_assign_slot_qq ON assignments(slot_id, qq);
CREATE INDEX IF NOT EXISTS idx_assign_qq ON assignments(qq);

CREATE TABLE IF NOT EXISTS rest_blocks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    group_id    TEXT    NOT NULL,
    start_ts    INTEGER NOT NULL,
    end_ts      INTEGER NOT NULL,
    created_by  TEXT    NOT NULL DEFAULT '',
    created_at  INTEGER NOT NULL,
    CHECK (end_ts > start_ts)
);
CREATE INDEX IF NOT EXISTS idx_rest_event ON rest_blocks(event_id, start_ts);

CREATE TABLE IF NOT EXISTS reminder_settings (
    group_id    TEXT PRIMARY KEY,
    enabled     INTEGER NOT NULL DEFAULT 0,
    skip_next   INTEGER NOT NULL DEFAULT 0,
    updated_by  TEXT    NOT NULL DEFAULT '',
    updated_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS sched_groups (
    group_id    TEXT PRIMARY KEY,
    enabled     INTEGER NOT NULL DEFAULT 0,
    enabled_by  TEXT    NOT NULL DEFAULT '',
    updated_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS sched_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          INTEGER NOT NULL,
    group_id    TEXT    NOT NULL DEFAULT '',
    event_id    INTEGER,
    actor       TEXT    NOT NULL DEFAULT '',
    action      TEXT    NOT NULL,
    detail      TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_log_group ON sched_log(group_id, ts);
"""


# --------------------------------------------------------------------------- #
# 主类
# --------------------------------------------------------------------------- #
class SchedDB:
    """排表库。所有方法都是同步的（单条操作 < 1ms），可直接在事件循环里调用。"""

    def __init__(self, path: Union[str, Path], *, default_capacity: int = 5) -> None:
        self.path = Path(path)
        self.default_capacity = int(default_capacity)
        self._lock = threading.RLock()
        created_dir = self.path.parent
        if str(created_dir) and not created_dir.exists():
            created_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self.path), timeout=10.0, isolation_level=None, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    # -- 连接与事务 ------------------------------------------------------ #
    def _init_db(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.executescript(SCHEMA_SQL)
            self._migrate(cur)
            version = cur.execute("PRAGMA user_version").fetchone()[0]
            if version < SCHEMA_VERSION:
                cur.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            cur.close()

    @staticmethod
    def _migrate(cur) -> None:
        """增量迁移。建表用 IF NOT EXISTS，所以只有加列需要单独处理。"""
        cols = {row[1] for row in cur.execute("PRAGMA table_info(events)").fetchall()}
        if "kind" not in cols:
            cur.execute("ALTER TABLE events ADD COLUMN kind TEXT NOT NULL DEFAULT ''")

    @contextlib.contextmanager
    def tx(self):
        """写事务，失败自动回滚。可以嵌套：里层并入外层，由最外层统一提交或回滚。"""
        with self._lock:
            if self._conn.in_transaction:
                cur = self._conn.cursor()
                try:
                    yield cur
                finally:
                    cur.close()
                return
            cur = self._conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            try:
                yield cur
            except Exception:
                cur.execute("ROLLBACK")
                cur.close()
                raise
            else:
                cur.execute("COMMIT")
                cur.close()

    def _rows(self, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(sql, args)
            try:
                return [dict(r) for r in cur.fetchall()]
            finally:
                cur.close()

    def _row(self, sql: str, args: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        rows = self._rows(sql, args)
        return rows[0] if rows else None

    def _exec(self, sql: str, args: Sequence[Any] = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, args)
            try:
                return cur.lastrowid or 0
            finally:
                cur.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- meta ------------------------------------------------------------ #
    def get_meta(self, key: str, default: str = "") -> str:
        row = self._row("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else default

    def set_meta(self, key: str, value: Any) -> None:
        self._exec(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(key), str(value)),
        )

    # -- 整点提醒（按群） ------------------------------------------------- #
    def get_reminder(self, group_id: Any) -> Dict[str, Any]:
        row = self._row("SELECT * FROM reminder_settings WHERE group_id=?", (str(group_id),))
        if not row:
            return {"enabled": False, "skip_next": False, "updated_by": "", "updated_at": 0}
        return {"enabled": bool(row["enabled"]), "skip_next": bool(row["skip_next"]),
                "updated_by": row["updated_by"] or "", "updated_at": int(row["updated_at"])}

    def set_reminder(self, group_id: Any, *, enabled: Optional[bool] = None,
                     skip_next: Optional[bool] = None, by: Any = "") -> Dict[str, Any]:
        """改提醒设置；只传要改的字段。"""
        current = self.get_reminder(group_id)
        new_enabled = current["enabled"] if enabled is None else bool(enabled)
        new_skip = current["skip_next"] if skip_next is None else bool(skip_next)
        self._exec(
            "INSERT INTO reminder_settings(group_id, enabled, skip_next, updated_by, updated_at)"
            " VALUES(?,?,?,?,?) ON CONFLICT(group_id) DO UPDATE SET"
            " enabled=excluded.enabled, skip_next=excluded.skip_next,"
            " updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            (str(group_id), 1 if new_enabled else 0, 1 if new_skip else 0,
             str(by or ""), now_ts()),
        )
        self.log("reminder", group_id=str(group_id), actor=by,
                 detail=("开启" if new_enabled else "关闭") + ("，跳过下一次" if new_skip else ""))
        return self.get_reminder(group_id)

    def groups_with_reminder(self) -> List[str]:
        """要发整点提醒的群。排表功能关掉（/pb off）的群不算，提醒设置本身保留。"""
        return [str(r["group_id"]) for r in self._rows(
            "SELECT r.group_id FROM reminder_settings r"
            " JOIN sched_groups g ON g.group_id=r.group_id"
            " WHERE r.enabled=1 AND g.enabled=1")]

    def find_slot_at(self, group_id: Any, ts: TSLike) -> Optional[Dict[str, Any]]:
        """某群「开始时间正好是 ts」的班次，带 assignees（提醒用）。

        两期排表在这个点重叠时，优先取排了人的那个。
        """
        row = self._row(
            "SELECT s.* FROM slots s JOIN events e ON e.id=s.event_id"
            " WHERE e.group_id=? AND s.start_ts=? ORDER BY"
            " EXISTS(SELECT 1 FROM assignments a WHERE a.slot_id=s.id AND a.status<>'leave') DESC,"
            " s.id DESC LIMIT 1",
            (str(group_id), as_ts(ts)),
        )
        if not row:
            return None
        people = self._rows(
            "SELECT qq, cn, role, status FROM assignments WHERE slot_id=? ORDER BY id",
            (int(row["id"]),),
        )
        row["assignees"] = people
        return row

    # -- 功能开关（按群） ------------------------------------------------- #
    def is_enabled(self, group_id: Any) -> bool:
        row = self._row("SELECT enabled FROM sched_groups WHERE group_id=?",
                        (str(group_id),))
        return bool(row and row["enabled"])

    def enabled_info(self, group_id: Any) -> Dict[str, Any]:
        row = self._row("SELECT * FROM sched_groups WHERE group_id=?", (str(group_id),))
        if not row:
            return {"enabled": False, "enabled_by": "", "updated_at": 0}
        return {"enabled": bool(row["enabled"]), "enabled_by": row["enabled_by"] or "",
                "updated_at": int(row["updated_at"])}

    def set_enabled(self, group_id: Any, enabled: bool, *, by: Any = "") -> bool:
        """设置群的功能开关，返回是否发生变化。"""
        gid = str(group_id)
        old = self.is_enabled(gid)
        new = bool(enabled)
        self._exec(
            "INSERT INTO sched_groups(group_id, enabled, enabled_by, updated_at)"
            " VALUES(?,?,?,?) ON CONFLICT(group_id) DO UPDATE SET"
            " enabled=excluded.enabled, enabled_by=excluded.enabled_by,"
            " updated_at=excluded.updated_at",
            (gid, 1 if new else 0, str(by or ""), now_ts()),
        )
        changed = old != new
        self.log("sched_on" if new else "sched_off", group_id=gid, actor=by,
                 detail="开启排表" if new else "关闭排表")
        return changed

    def enabled_group_count(self) -> int:
        row = self._row("SELECT COUNT(*) AS c FROM sched_groups WHERE enabled=1")
        return int(row["c"]) if row else 0

    def enabled_groups(self) -> List[str]:
        """开了排表功能的群号列表（换日自动发班表用）。"""
        return [str(r["group_id"]) for r in
                self._rows("SELECT group_id FROM sched_groups WHERE enabled=1")]

    # -- 操作流水 -------------------------------------------------------- #
    def log(
        self,
        action: str,
        *,
        group_id: Any = "",
        event_id: Optional[int] = None,
        actor: Any = "",
        detail: str = "",
    ) -> None:
        self._exec(
            "INSERT INTO sched_log(ts, group_id, event_id, actor, action, detail) "
            "VALUES(?,?,?,?,?,?)",
            (now_ts(), str(group_id or ""), event_id, str(actor or ""), str(action), detail),
        )

    def recent_logs(self, group_id: Any = None, limit: int = 20) -> List[Dict[str, Any]]:
        if group_id is None:
            return self._rows(
                "SELECT * FROM sched_log ORDER BY id DESC LIMIT ?", (int(limit),)
            )
        return self._rows(
            "SELECT * FROM sched_log WHERE group_id=? ORDER BY id DESC LIMIT ?",
            (str(group_id), int(limit)),
        )

    # ------------------------------------------------------------------ #
    # 活动期
    # ------------------------------------------------------------------ #
    def create_event(
        self,
        group_id: Any,
        name: str,
        start_ts: TSLike,
        end_ts: TSLike,
        *,
        kind: str = "",
        target: str = "",
        note: str = "",
        created_by: Any = "",
    ) -> int:
        gid = str(group_id)
        name = (name or "").strip()
        if not name:
            raise SchedError("活动名不能为空")
        start, end = as_ts(start_ts), as_ts(end_ts)
        if end <= start:
            raise SchedError("活动结束时间必须晚于开始时间")
        if self._row("SELECT id FROM events WHERE group_id=? AND name=?", (gid, name)):
            raise SchedError(f"本群已有同名活动「{name}」，换个名字或直接用它")
        ts = now_ts()
        event_id = self._exec(
            "INSERT INTO events(group_id, name, start_ts, end_ts, status, kind, target, note,"
            " created_by, created_at, updated_at) VALUES(?,?,?,?,'open',?,?,?,?,?,?)",
            (gid, name, start, end, str(kind or ""), target or "", note or "",
             str(created_by or ""), ts, ts),
        )
        self.log("create_event", group_id=gid, event_id=event_id, actor=created_by,
                 detail=f"{name} {fmt_ts(start)}~{fmt_ts(end)}")
        return event_id

    def get_event(self, event_id: Any) -> Optional[Dict[str, Any]]:
        try:
            eid = int(event_id)
        except (TypeError, ValueError):
            return None
        return self._row("SELECT * FROM events WHERE id=?", (eid,))

    def find_event(self, group_id: Any, name: str) -> Optional[Dict[str, Any]]:
        return self._row(
            "SELECT * FROM events WHERE group_id=? AND name=?", (str(group_id), (name or "").strip())
        )

    def list_events(
        self, group_id: Any, *, include_closed: bool = True, limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM events WHERE group_id=?"
        args: List[Any] = [str(group_id)]
        if not include_closed:
            sql += " AND status='open'"
        sql += " ORDER BY start_ts DESC"
        if limit:
            sql += " LIMIT ?"
            args.append(int(limit))
        return self._rows(sql, args)

    def current_event(self, group_id: Any, now: Optional[TSLike] = None) -> Optional[Dict[str, Any]]:
        """正在进行的活动（now 落在 [start,end) 且未关闭）；有多条取最近开始的。"""
        t = as_ts(now) if now is not None else now_ts()
        return self._row(
            "SELECT * FROM events WHERE group_id=? AND status='open'"
            " AND start_ts<=? AND end_ts>? ORDER BY start_ts DESC LIMIT 1",
            (str(group_id), t, t),
        )

    def active_or_next_event(
        self, group_id: Any, now: Optional[TSLike] = None
    ) -> Optional[Dict[str, Any]]:
        """进行中的活动；没有就取最近一个还没结束的（未开的）。"""
        t = as_ts(now) if now is not None else now_ts()
        cur = self.current_event(group_id, t)
        if cur:
            return cur
        return self._row(
            "SELECT * FROM events WHERE group_id=? AND status='open' AND end_ts>?"
            " ORDER BY start_ts ASC LIMIT 1",
            (str(group_id), t),
        )

    def latest_event(self, group_id: Any) -> Optional[Dict[str, Any]]:
        """最近一期活动（含已关闭），用于「没指定就用最新那期」。"""
        return self._row(
            "SELECT * FROM events WHERE group_id=? ORDER BY start_ts DESC LIMIT 1",
            (str(group_id),),
        )

    def update_event(self, event_id: Any, **fields: Any) -> bool:
        allowed = {"name", "start_ts", "end_ts", "status", "kind", "target", "note"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return False
        if "start_ts" in sets:
            sets["start_ts"] = as_ts(sets["start_ts"])
        if "end_ts" in sets:
            sets["end_ts"] = as_ts(sets["end_ts"])
        if "name" in sets:
            sets["name"] = str(sets["name"]).strip()
            if not sets["name"]:
                raise SchedError("活动名不能为空")
        if "status" in sets and sets["status"] not in ("open", "closed"):
            raise SchedError("状态只能是 open 或 closed")
        event = self.get_event(event_id)
        if not event:
            raise SchedError("没有这个活动")
        new_start = sets.get("start_ts", event["start_ts"])
        new_end = sets.get("end_ts", event["end_ts"])
        if new_end <= new_start:
            raise SchedError("活动结束时间必须晚于开始时间")
        if "name" in sets and sets["name"] != event["name"]:
            dup = self._row("SELECT id FROM events WHERE group_id=? AND name=?",
                            (event["group_id"], sets["name"]))
            if dup:
                raise SchedError(f"本群已有同名活动「{sets['name']}」")
        sets["updated_at"] = now_ts()
        cols = ", ".join(f"{k}=?" for k in sets)
        self._exec(f"UPDATE events SET {cols} WHERE id=?", (*sets.values(), int(event_id)))
        return True

    def close_event(self, event_id: Any, *, actor: Any = "") -> bool:
        ok = self.update_event(event_id, status="closed")
        if ok:
            ev = self.get_event(event_id)
            self.log("close_event", group_id=ev["group_id"] if ev else "",
                     event_id=int(event_id), actor=actor)
        return ok

    def reopen_event(self, event_id: Any, *, actor: Any = "") -> bool:
        ok = self.update_event(event_id, status="open")
        if ok:
            ev = self.get_event(event_id)
            self.log("reopen_event", group_id=ev["group_id"] if ev else "",
                     event_id=int(event_id), actor=actor)
        return ok

    def delete_event(self, event_id: Any, *, actor: Any = "") -> bool:
        """删除活动，连带删掉它的所有班次与排班（CASCADE）。"""
        ev = self.get_event(event_id)
        if not ev:
            return False
        self._exec("DELETE FROM events WHERE id=?", (int(event_id),))
        self.log("delete_event", group_id=ev["group_id"], event_id=None, actor=actor,
                 detail=f"删除活动 {ev['name']}")
        return True

    # ------------------------------------------------------------------ #
    # 成员 CN 名册
    # ------------------------------------------------------------------ #
    def set_member(
        self,
        group_id: Any,
        qq: Any,
        cn: str,
        *,
        game_id: Optional[str] = None,
        note: Optional[str] = None,
        actor: Any = "",
    ) -> Dict[str, Any]:
        """登记/修改 CN。返回 ``{"created": bool, "member": {...}}``。

        CN 在一个群内唯一：别人已占用则报错，避免 @CN 时指错人。
        """
        gid, q = str(group_id), str(qq).strip()
        cn = (cn or "").strip()
        if not q:
            raise SchedError("QQ 号不能为空")
        if not cn:
            raise SchedError("CN 不能为空")
        if len(cn) > 24:
            raise SchedError("CN 太长了，24 字以内")
        if any(ch in cn for ch in "\r\n\t"):
            raise SchedError("CN 里不要带换行/制表符")
        existed = self._row("SELECT * FROM members WHERE group_id=? AND qq=?", (gid, q))
        taken = self._row("SELECT * FROM members WHERE group_id=? AND cn=?", (gid, cn))
        if taken and taken["qq"] != q:
            raise SchedError(f"CN「{cn}」已被 {taken['qq']} 占用，换一个")
        ts = now_ts()
        if existed:
            fields: Dict[str, Any] = {"cn": cn, "updated_at": ts}
            if game_id is not None:
                fields["game_id"] = str(game_id).strip()
            if note is not None:
                fields["note"] = str(note)
            cols = ", ".join(f"{k}=?" for k in fields)
            self._exec(f"UPDATE members SET {cols} WHERE group_id=? AND qq=?",
                       (*fields.values(), gid, q))
            created = False
            detail = f"{existed['cn']} → {cn}" if existed["cn"] != cn else "更新资料"
        else:
            self._exec(
                "INSERT INTO members(group_id, qq, cn, game_id, note, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (gid, q, cn, str(game_id or "").strip(), str(note or ""), ts, ts),
            )
            created = True
            detail = f"新增 {cn}"
        self.log("set_member", group_id=gid, actor=actor or q, detail=f"{q} {detail}")
        return {"created": created, "member": self.get_member(gid, q)}

    def get_member(self, group_id: Any, qq: Any) -> Optional[Dict[str, Any]]:
        return self._row("SELECT * FROM members WHERE group_id=? AND qq=?",
                         (str(group_id), str(qq).strip()))

    def resolve_member(self, group_id: Any, key: Any) -> Optional[Dict[str, Any]]:
        """把 QQ 或 CN 解析成成员记录（先按 QQ，再按 CN 精确，最后忽略大小写）。"""
        text = str(key or "").strip().lstrip("@")
        if not text:
            return None
        gid = str(group_id)
        if text.isdigit():
            row = self.get_member(gid, text)
            if row:
                return row
        row = self._row("SELECT * FROM members WHERE group_id=? AND cn=?", (gid, text))
        if row:
            return row
        return self._row("SELECT * FROM members WHERE group_id=? AND lower(cn)=lower(?)",
                         (gid, text))

    def find_by_cn(self, group_id: Any, cn: str) -> Optional[Dict[str, Any]]:
        """按 CN 精确查（注意：不要用 resolve_member 做占用检查，它会把纯数字当 QQ）。"""
        return self._row("SELECT * FROM members WHERE group_id=? AND cn=?",
                         (str(group_id), str(cn or "").strip()))

    def list_members(self, group_id: Any) -> List[Dict[str, Any]]:
        return self._rows("SELECT * FROM members WHERE group_id=? ORDER BY cn", (str(group_id),))

    def delete_member(self, group_id: Any, qq: Any, *, actor: Any = "") -> bool:
        gid, q = str(group_id), str(qq).strip()
        row = self.get_member(gid, q)
        if not row:
            return False
        self._exec("DELETE FROM members WHERE group_id=? AND qq=?", (gid, q))
        self.log("del_member", group_id=gid, actor=actor or q, detail=f"删除 {row['cn']}({q})")
        return True

    # ------------------------------------------------------------------ #
    # auto 休息段（疲劳值恢复，不排人）
    # ------------------------------------------------------------------ #
    def list_rest(self, event_id: Any) -> List[Dict[str, Any]]:
        return self._rows("SELECT * FROM rest_blocks WHERE event_id=? ORDER BY start_ts",
                          (int(event_id),))

    def rest_overlapping(self, event_id: Any, start_ts: TSLike,
                         end_ts: TSLike) -> List[Dict[str, Any]]:
        return self._rows(
            "SELECT * FROM rest_blocks WHERE event_id=? AND start_ts<? AND end_ts>?"
            " ORDER BY start_ts",
            (int(event_id), as_ts(end_ts), as_ts(start_ts)),
        )

    def add_rest(self, event_id: Any, start_ts: TSLike, end_ts: TSLike,
                 *, by: Any = "") -> int:
        ev = self.get_event(event_id)
        if not ev:
            raise SchedError("没有这个活动")
        start, end = as_ts(start_ts), as_ts(end_ts)
        if end <= start:
            raise SchedError("休息结束时间必须晚于开始时间")
        if start < int(ev["start_ts"]) or end > int(ev["end_ts"]):
            raise SchedError("休息时间超出活动范围")
        clash = self.rest_overlapping(event_id, start, end)
        if clash:
            c = clash[0]
            raise SchedError("这段时间已经有 auto 了：{}".format(
                fmt_span(c["start_ts"], c["end_ts"])))
        rid = self._exec(
            "INSERT INTO rest_blocks(event_id, group_id, start_ts, end_ts, created_by,"
            " created_at) VALUES(?,?,?,?,?,?)",
            (int(event_id), ev["group_id"], start, end, str(by or ""), now_ts()),
        )
        self.log("add_rest", group_id=ev["group_id"], event_id=int(event_id), actor=by,
                 detail=fmt_span(start, end))
        return rid

    def drop_slots_in_range(self, event_id: Any, start_ts: TSLike, end_ts: TSLike,
                            *, actor: Any = "") -> int:
        """删掉完全落在 [start, end) 里的班次（连带排班）。设 auto 时用。"""
        rows = self._rows(
            "SELECT id FROM slots WHERE event_id=? AND start_ts>=? AND end_ts<=?",
            (int(event_id), as_ts(start_ts), as_ts(end_ts)),
        )
        if not rows:
            return 0
        ids = [int(r["id"]) for r in rows]
        marks = ",".join("?" for _ in ids)
        with self.tx() as cur:
            cur.execute(f"DELETE FROM slots WHERE id IN ({marks})", tuple(ids))
        self.log("drop_slots", event_id=int(event_id), actor=actor,
                 detail=f"auto 期间移除 {len(ids)} 个班次")
        return len(ids)

    def is_rest(self, event_id: Any, ts: TSLike) -> bool:
        t = as_ts(ts)
        row = self._row("SELECT id FROM rest_blocks WHERE event_id=? AND start_ts<=? AND end_ts>?",
                        (int(event_id), t, t))
        return row is not None

    def delete_rest(self, rest_id: Any, *, actor: Any = "") -> bool:
        row = self._row("SELECT * FROM rest_blocks WHERE id=?", (int(rest_id),))
        if not row:
            return False
        self._exec("DELETE FROM rest_blocks WHERE id=?", (int(rest_id),))
        self.log("del_rest", group_id=row["group_id"], event_id=row["event_id"],
                 actor=actor, detail=fmt_span(row["start_ts"], row["end_ts"]))
        return True

    # ------------------------------------------------------------------ #
    # 班次 slots
    # ------------------------------------------------------------------ #
    def add_slot(
        self,
        event_id: Any,
        start_ts: TSLike,
        end_ts: TSLike,
        *,
        title: str = "",
        capacity: Optional[int] = None,
        note: str = "",
        created_by: Any = "",
        allow_overlap: bool = True,
    ) -> int:
        ev = self.get_event(event_id)
        if not ev:
            raise SchedError("没有这个活动")
        if ev["status"] == "closed":
            raise SchedError(f"活动「{ev['name']}」已关闭，不能再加班次")
        start, end = as_ts(start_ts), as_ts(end_ts)
        if end <= start:
            raise SchedError("班次结束时间必须晚于开始时间")
        if end - start > 24 * 3600:
            raise SchedError("单个班次不能超过 24 小时")
        if not allow_overlap:
            dup = self.slots_overlapping(int(event_id), start, end)
            if dup:
                first = dup[0]
                raise SchedError(f"这个时间已有班次：{fmt_span(first['start_ts'], first['end_ts'])}")
        cap = self.default_capacity if capacity is None else int(capacity)
        if cap < 0:
            raise SchedError("人数不能是负数")
        ts = now_ts()
        slot_id = self._exec(
            "INSERT INTO slots(event_id, group_id, start_ts, end_ts, title, capacity, note,"
            " created_by, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (int(event_id), ev["group_id"], start, end, (title or "").strip(), cap,
             note or "", str(created_by or ""), ts, ts),
        )
        self.log("add_slot", group_id=ev["group_id"], event_id=int(event_id),
                 actor=created_by, detail=f"#{slot_id} {fmt_span(start, end)}")
        return slot_id

    def get_slot(self, slot_id: Any) -> Optional[Dict[str, Any]]:
        try:
            sid = int(slot_id)
        except (TypeError, ValueError):
            return None
        return self._row("SELECT * FROM slots WHERE id=?", (sid,))

    def slots_overlapping(
        self, event_id: Any, start_ts: TSLike, end_ts: TSLike, *, exclude_id: Any = None
    ) -> List[Dict[str, Any]]:
        """与该区间有交叠的班次（[start,end) 语义）。"""
        sql = "SELECT * FROM slots WHERE event_id=? AND start_ts<? AND end_ts>?"
        args: List[Any] = [int(event_id), as_ts(end_ts), as_ts(start_ts)]
        if exclude_id is not None:
            sql += " AND id<>?"
            args.append(int(exclude_id))
        sql += " ORDER BY start_ts"
        return self._rows(sql, args)

    def find_slot(self, event_id: Any, start_ts: TSLike, end_ts: TSLike) -> Optional[Dict[str, Any]]:
        """按起止时间精确找班次（重复导入同一张表时用它保证幂等）。"""
        return self._row(
            "SELECT * FROM slots WHERE event_id=? AND start_ts=? AND end_ts=?",
            (int(event_id), as_ts(start_ts), as_ts(end_ts)),
        )

    def ensure_slot(
        self,
        event_id: Any,
        start_ts: TSLike,
        end_ts: TSLike,
        *,
        title: str = "",
        capacity: Optional[int] = None,
        created_by: Any = "",
    ) -> int:
        """有就用现有的，没有就建一个，返回 slot_id。"""
        found = self.find_slot(event_id, start_ts, end_ts)
        if found:
            return int(found["id"])
        return self.add_slot(event_id, start_ts, end_ts, title=title,
                             capacity=capacity, created_by=created_by)

    def list_slots(
        self,
        event_id: Any,
        *,
        since: Optional[TSLike] = None,
        until: Optional[TSLike] = None,
        with_assignees: bool = True,
    ) -> List[Dict[str, Any]]:
        """按开始时间列出班次；since/until 用于「只看今天」这类查询。"""
        sql = "SELECT * FROM slots WHERE event_id=?"
        args: List[Any] = [int(event_id)]
        if since is not None:
            sql += " AND end_ts>?"
            args.append(as_ts(since))
        if until is not None:
            sql += " AND start_ts<?"
            args.append(as_ts(until))
        sql += " ORDER BY start_ts, id"
        slots = self._rows(sql, args)
        if with_assignees and slots:
            self._attach_assignees(slots)
        return slots

    def _attach_assignees(self, slots: List[Dict[str, Any]]) -> None:
        ids = [int(s["id"]) for s in slots]
        marks = ",".join("?" for _ in ids)
        rows = self._rows(
            f"SELECT * FROM assignments WHERE slot_id IN ({marks}) ORDER BY "
            "CASE role WHEN '车头' THEN 0 WHEN '队员' THEN 1 WHEN '替补' THEN 2 ELSE 3 END, id",
            tuple(ids),
        )
        bucket: Dict[int, List[Dict[str, Any]]] = {i: [] for i in ids}
        for r in rows:
            bucket.setdefault(int(r["slot_id"]), []).append(r)
        for s in slots:
            people = bucket.get(int(s["id"]), [])
            s["assignees"] = people
            s["filled"] = len([p for p in people if p["status"] != "leave"])
            s["is_full"] = bool(s["capacity"]) and s["filled"] >= int(s["capacity"])
            s["duration"] = int(s["end_ts"]) - int(s["start_ts"])

    def update_slot(self, slot_id: Any, **fields: Any) -> bool:
        allowed = {"start_ts", "end_ts", "title", "capacity", "note"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return False
        slot = self.get_slot(slot_id)
        if not slot:
            raise SchedError("没有这个班次")
        if "start_ts" in sets:
            sets["start_ts"] = as_ts(sets["start_ts"])
        if "end_ts" in sets:
            sets["end_ts"] = as_ts(sets["end_ts"])
        if "capacity" in sets:
            sets["capacity"] = int(sets["capacity"])
            if sets["capacity"] < 0:
                raise SchedError("人数不能是负数")
        if "title" in sets:
            sets["title"] = str(sets["title"]).strip()
        new_start = sets.get("start_ts", slot["start_ts"])
        new_end = sets.get("end_ts", slot["end_ts"])
        if new_end <= new_start:
            raise SchedError("班次结束时间必须晚于开始时间")
        sets["updated_at"] = now_ts()
        cols = ", ".join(f"{k}=?" for k in sets)
        self._exec(f"UPDATE slots SET {cols} WHERE id=?", (*sets.values(), int(slot_id)))
        return True

    def delete_slot(self, slot_id: Any, *, actor: Any = "") -> bool:
        slot = self.get_slot(slot_id)
        if not slot:
            return False
        self._exec("DELETE FROM slots WHERE id=?", (int(slot_id),))
        self.log("del_slot", group_id=slot["group_id"], event_id=slot["event_id"],
                 actor=actor, detail=f"#{slot_id} {fmt_span(slot['start_ts'], slot['end_ts'])}")
        return True

    # ------------------------------------------------------------------ #
    # 排班 assignments
    # ------------------------------------------------------------------ #
    def assign(
        self,
        slot_id: Any,
        qq: Any,
        *,
        role: str = "队员",
        status: str = "ok",
        note: str = "",
        cn: Optional[str] = None,
        allow_overlap: bool = False,
        actor: Any = "",
    ) -> Dict[str, Any]:
        """把某人排进某个班次。

        - CN 默认取成员名册（写进 assignments.cn 作快照，成员改名不影响历史表）
        - ``allow_overlap=False`` 时，同一活动里时间重叠的班次会报冲突
        """
        slot = self.get_slot(slot_id)
        if not slot:
            raise SchedError("没有这个班次")
        q = str(qq or "").strip()
        if not q:
            raise SchedError("QQ 号不能为空")
        role = (role or "队员").strip() or "队员"
        if status not in ASSIGN_STATUS:
            raise SchedError("状态只能是 ok / pending / leave")
        member = self.get_member(slot["group_id"], q)
        cn_text = (cn or (member["cn"] if member else "")).strip()
        if not cn_text:
            raise SchedError("这个人还没登记 CN，先 /添加cn 设置一下")
        if not allow_overlap:
            clash = self.member_busy(slot["event_id"], q, slot["start_ts"], slot["end_ts"],
                                     exclude_slot=int(slot["id"]))
            if clash:
                c = clash[0]
                raise SchedError(
                    f"{cn_text} 这个时间已经有班：{fmt_span(c['start_ts'], c['end_ts'])}"
                )
        exists = self._row("SELECT * FROM assignments WHERE slot_id=? AND qq=?",
                           (int(slot["id"]), q))
        if exists:
            self._exec(
                "UPDATE assignments SET cn=?, role=?, status=?, note=? WHERE id=?",
                (cn_text, role, status, note or "", int(exists["id"])),
            )
            assign_id = int(exists["id"])
            action = "update_assign"
        else:
            assign_id = self._exec(
                "INSERT INTO assignments(slot_id, qq, cn, role, status, note, created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (int(slot["id"]), q, cn_text, role, status, note or "", now_ts()),
            )
            action = "assign"
        self.log(action, group_id=slot["group_id"], event_id=slot["event_id"],
                 actor=actor or q,
                 detail=f"#{slot['id']} {cn_text}({q}) {role} {ASSIGN_STATUS_CN.get(status, status)}")
        return {"id": assign_id, "created": not exists}

    def assign_many(
        self, slot_id: Any, qqs: Iterable[Any], *, role: str = "队员", actor: Any = "",
        allow_overlap: bool = False,
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """批量排班。返回 (成功列表, 失败原因列表)，单条失败不影响其他。"""
        ok_list: List[Dict[str, Any]] = []
        errs: List[str] = []
        for qq in qqs:
            try:
                ok_list.append(self.assign(slot_id, qq, role=role, actor=actor,
                                           allow_overlap=allow_overlap))
            except SchedError as exc:
                errs.append(str(exc))
        return ok_list, errs

    def replace_slot_people(
        self, slot_id: Any, people: Sequence[Tuple[Any, str, str]], *, actor: Any = ""
    ) -> int:
        """把班次里的人整体替换成 people（(qq, cn, role) 列表），返回写入条数。

        导入排表时用：同一张表重复导入不会留下上一次的残留。
        """
        slot = self.get_slot(slot_id)
        if not slot:
            raise SchedError("没有这个班次")
        seen = set()
        rows = []
        ts = now_ts()
        for qq, cn, role in people:
            q = str(qq).strip()
            if not q or q in seen:
                continue
            seen.add(q)
            rows.append((int(slot["id"]), q, str(cn or "").strip(), str(role or "队员"),
                         "ok", "", ts))
        with self.tx() as cur:
            cur.execute("DELETE FROM assignments WHERE slot_id=?", (int(slot["id"]),))
            cur.executemany(
                "INSERT INTO assignments(slot_id, qq, cn, role, status, note, created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                rows,
            )
        self.log("import_slot", group_id=slot["group_id"], event_id=slot["event_id"],
                 actor=actor, detail=f"#{slot['id']} 写入 {len(rows)} 人")
        return len(rows)

    def replace_person(self, slot_id: Any, old_qq: Any, new_qq: Any, *,
                       cn: str = "", actor: Any = "") -> Optional[Dict[str, Any]]:
        """把班次里的 old_qq 换成 new_qq，保留原本的角色与状态；返回被替换的那行。"""
        slot = self.get_slot(slot_id)
        if not slot:
            raise SchedError("没有这个班次")
        old = self.get_assignment(slot_id, old_qq)
        if not old:
            return None
        if self.get_assignment(slot_id, new_qq):
            raise SchedError("这个人已经在同一时段里了")
        cn_text = str(cn or "").strip() or str(new_qq)
        with self.tx() as cur:
            cur.execute(
                "UPDATE assignments SET qq=?, cn=?, status='ok', note='' WHERE id=?",
                (str(new_qq), cn_text, int(old["id"])),
            )
        self.log("replace_person", group_id=slot["group_id"], event_id=int(slot["event_id"]),
                 actor=actor, detail="#{} {} → {}".format(slot["id"], old["cn"], cn_text))
        return old

    def get_assignment(self, slot_id: Any, qq: Any) -> Optional[Dict[str, Any]]:
        return self._row("SELECT * FROM assignments WHERE slot_id=? AND qq=?",
                         (int(slot_id), str(qq).strip()))

    def unassign(self, slot_id: Any, qq: Any, *, actor: Any = "") -> bool:
        slot = self.get_slot(slot_id)
        if not slot:
            return False
        row = self.get_assignment(slot_id, qq)
        if not row:
            return False
        self._exec("DELETE FROM assignments WHERE slot_id=? AND qq=?",
                   (int(slot_id), str(qq).strip()))
        self.log("unassign", group_id=slot["group_id"], event_id=slot["event_id"],
                 actor=actor or qq, detail=f"#{slot['id']} 移除 {row['cn']}({row['qq']})")
        return True

    def set_assign_status(self, slot_id: Any, qq: Any, status: str, *, actor: Any = "") -> bool:
        if status not in ASSIGN_STATUS:
            raise SchedError("状态只能是 ok / pending / leave")
        if not self.get_assignment(slot_id, qq):
            return False
        self._exec("UPDATE assignments SET status=? WHERE slot_id=? AND qq=?",
                   (status, int(slot_id), str(qq).strip()))
        slot = self.get_slot(slot_id) or {}
        self.log("set_assign_status", group_id=slot.get("group_id", ""),
                 event_id=slot.get("event_id"), actor=actor or qq,
                 detail=f"#{slot_id} {qq} → {ASSIGN_STATUS_CN.get(status, status)}")
        return True

    def member_busy(
        self,
        event_id: Any,
        qq: Any,
        start_ts: TSLike,
        end_ts: TSLike,
        *,
        exclude_slot: Any = None,
    ) -> List[Dict[str, Any]]:
        """某人在这段时间内已排的其他班次（请假的不算）。"""
        sql = (
            "SELECT s.*, a.role, a.status AS assign_status FROM slots s"
            " JOIN assignments a ON a.slot_id = s.id"
            " WHERE s.event_id=? AND a.qq=? AND a.status<>'leave'"
            " AND s.start_ts<? AND s.end_ts>?"
        )
        args: List[Any] = [int(event_id), str(qq).strip(), as_ts(end_ts), as_ts(start_ts)]
        if exclude_slot is not None:
            sql += " AND s.id<>?"
            args.append(int(exclude_slot))
        sql += " ORDER BY s.start_ts"
        return self._rows(sql, args)

    def member_slots(self, event_id: Any, qq: Any) -> List[Dict[str, Any]]:
        return self._rows(
            "SELECT s.*, a.role, a.status AS assign_status FROM slots s"
            " JOIN assignments a ON a.slot_id = s.id"
            " WHERE s.event_id=? AND a.qq=? ORDER BY s.start_ts",
            (int(event_id), str(qq).strip()),
        )

    # ------------------------------------------------------------------ #
    # 统计
    # ------------------------------------------------------------------ #
    def stats(self, event_id: Any, *, include_leave: bool = False) -> List[Dict[str, Any]]:
        """按人汇总：段数 / 总时长 / 车头次数，按总时长倒序。"""
        sql = (
            "SELECT a.qq, a.cn, a.role, a.status, s.start_ts, s.end_ts FROM assignments a"
            " JOIN slots s ON s.id = a.slot_id WHERE s.event_id=?"
        )
        args: List[Any] = [int(event_id)]
        if not include_leave:
            sql += " AND a.status<>'leave'"
        rows = self._rows(sql, args)
        agg: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            item = agg.setdefault(
                r["qq"],
                {"qq": r["qq"], "cn": r["cn"], "slots": 0, "seconds": 0, "driver": 0,
                 "leave": 0},
            )
            item["cn"] = r["cn"] or item["cn"]
            item["slots"] += 1
            item["seconds"] += int(r["end_ts"]) - int(r["start_ts"])
            if r["role"] == "车头":
                item["driver"] += 1
            if r["status"] == "leave":
                item["leave"] += 1
        out = sorted(agg.values(), key=lambda x: (-x["seconds"], x["cn"]))
        for item in out:
            item["duration"] = fmt_duration(item["seconds"])
        return out

    def event_summary(self, event_id: Any) -> Dict[str, Any]:
        """活动概况：班次数、已排人数、缺口、覆盖时长。"""
        ev = self.get_event(event_id)
        if not ev:
            raise SchedError("没有这个活动")
        slots = self.list_slots(event_id, with_assignees=True)
        total_sec = sum(int(s["end_ts"]) - int(s["start_ts"]) for s in slots)
        gap = 0
        empty = 0
        people: set = set()
        for s in slots:
            if s["filled"] == 0:
                empty += 1
                gap += int(s["end_ts"]) - int(s["start_ts"])
            for p in s["assignees"]:
                if p["status"] != "leave":
                    people.add(p["qq"])
        return {
            "event": ev,
            "slots": len(slots),
            "empty_slots": empty,
            "covered": fmt_duration(total_sec),
            "gap": fmt_duration(gap),
            "people": len(people),
        }

    # ------------------------------------------------------------------ #
    # 维护
    # ------------------------------------------------------------------ #
    def info(self) -> Dict[str, Any]:
        """库的基本状况，供 ``python sched_db.py info`` 与健康检查用。"""
        counts = {}
        for table in ("events", "members", "slots", "assignments", "rest_blocks",
                      "sched_groups", "reminder_settings", "sched_log"):
            row = self._row(f"SELECT COUNT(*) AS c FROM {table}")
            counts[table] = int(row["c"]) if row else 0
        version = self._row("PRAGMA user_version")
        journal = self._row("PRAGMA journal_mode")
        return {
            "path": str(self.path),
            "size": self.path.stat().st_size if self.path.exists() else 0,
            "schema_version": int(list(version.values())[0]) if version else 0,
            "journal_mode": str(list(journal.values())[0]) if journal else "",
            "counts": counts,
        }

    def clear_group(self, group_id: Any, *, actor: Any = "") -> Dict[str, int]:
        """清空某个群的所有排表（活动 → 班次 → 排班 级联删除）。cn 名册不动。"""
        gid = str(group_id)
        ids = [int(r["id"]) for r in self._rows("SELECT id FROM events WHERE group_id=?", (gid,))]
        if not ids:
            return {"events": 0, "slots": 0, "assignments": 0}
        marks = ",".join("?" for _ in ids)
        args = tuple(ids)
        slots = int(self._rows(
            f"SELECT COUNT(*) AS c FROM slots WHERE event_id IN ({marks})", args)[0]["c"])
        people = int(self._rows(
            "SELECT COUNT(*) AS c FROM assignments a JOIN slots s ON s.id=a.slot_id"
            f" WHERE s.event_id IN ({marks})", args)[0]["c"])
        with self.tx() as cur:
            cur.execute("DELETE FROM events WHERE group_id=?", (gid,))
        self.log("clear_sched", group_id=gid, actor=actor,
                 detail=f"清空 {len(ids)} 期 / {slots} 班次 / {people} 条排班")
        return {"events": len(ids), "slots": slots, "assignments": people}

    def vacuum(self) -> None:
        with self._lock:
            self._conn.execute("VACUUM")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _main() -> None:
    ap = argparse.ArgumentParser(description="冲榜排表库维护工具")
    ap.add_argument("-d", "--db", default="sched.db", help="数据库路径")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("init", help="建库（已存在则只补表）")
    sub.add_parser("info", help="查看库状况")
    sub.add_parser("check", help="完整性检查")
    args = ap.parse_args()

    db = SchedDB(args.db)
    if args.cmd == "info":
        info = db.info()
        print(f"路径        {info['path']}")
        print(f"大小        {info['size']} 字节")
        print(f"schema 版本 {info['schema_version']}   journal {info['journal_mode']}")
        for k, v in info["counts"].items():
            print(f"{k:<11} {v}")
    elif args.cmd == "check":
        row = db._row("PRAGMA integrity_check")
        print(list(row.values())[0] if row else "?")
        for e in db._rows("SELECT * FROM events ORDER BY start_ts DESC LIMIT 5"):
            print(f"  活动 #{e['id']} {e['name']} {fmt_ts(e['start_ts'])}~{fmt_ts(e['end_ts'])}"
                  f" [{e['status']}]")
    else:
        print(f"已就绪：{db.path}")
    db.close()


if __name__ == "__main__":
    _main()
