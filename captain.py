#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""队长次数 / EXP 换算表，数据来自游戏内「队长次数任务预览」截图。

游戏里**普通任务和 EX 任务分开计数**，所以这是两张独立的表：

普通任务（160 档，每档 1 EXP）
    #1 ~ #60  成本递增档位，#60 = 10,000 次
    #61 ~ #160 从 10,000 次起，每 500 次 = 1 EXP，线性到 #160 = 60,000 次
    满档：60,000 次 / 160 EXP

EX 任务（35 档，但只有前 30 档给 EXP）
    #1 ~ #30 每 3 档 +100 次，#30 = 28,500 次，每档 1 EXP
    #31 ~ #35 每档 +1,500 次但 EXP 为 0（截图显示 0、进度行写「EXP+?」）
    拿满 EXP：28,500 次 / 30 EXP；刷到 #35 是 36,000 次但没有额外 EXP

本模块只做纯计算，不依赖 aiohttp，可以单独 import 做单元测试。
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Optional, Sequence

# --------------------------------------------------------------------------- #
# 原始数据（逐行读自截图）
# --------------------------------------------------------------------------- #
NORMAL_HEAD: Sequence[int] = (
    10, 20, 40, 60, 90, 120, 160, 200, 250, 300,
    360, 420, 490, 560, 640, 720, 810, 900, 1000, 1100,
    1210, 1320, 1440, 1560, 1690, 1820, 1960, 2100, 2250, 2400,
    2560, 2720, 2890, 3060, 3240, 3420, 3610, 3800, 4000, 4200,
    4410, 4620, 4840, 5060, 5290, 5520, 5760, 6000, 6250, 6500,
    6750, 7000, 7300, 7600, 7950, 8300, 8700, 9100, 9550, 10000,
)
NORMAL_MAX_TIER = 160
NORMAL_KNEE = 10000
NORMAL_STEP = 500

NORMAL_CUM: Sequence[int] = tuple(NORMAL_HEAD) + tuple(
    NORMAL_KNEE + (n - 60) * NORMAL_STEP for n in range(61, NORMAL_MAX_TIER + 1)
)

# EX #1~#35 全部档位（#31 之后 EXP 为 0，但档位确实存在）
EX_CUM: Sequence[int] = (
    500, 1000, 1500, 2100, 2700, 3300, 4000, 4700, 5400, 6200,
    7000, 7800, 8700, 9600, 10500, 11500, 12500, 13500, 14600, 15700,
    16800, 18000, 19200, 20400, 21700, 23000, 24300, 25700, 27100, 28500,
    30000, 31500, 33000, 34500, 36000,
)
EX_EXP_TIERS = 30


@dataclass(frozen=True)
class Table:
    """cum[i] 是第 i+1 档的累计需求，exp[i] 是该档给的经验。"""

    key: str
    name: str
    cum: Sequence[int]
    exp: Sequence[int]

    @property
    def max_tier(self) -> int:
        return len(self.cum)

    @property
    def total(self) -> int:
        """满档所需累计次数（含不给 EXP 的尾巴档位）。"""
        return int(self.cum[-1])

    @property
    def max_exp(self) -> int:
        return int(sum(self.exp))

    @property
    def exp_cap_tier(self) -> int:
        """最后一个给 EXP 的档位。"""
        return max(i for i, e in enumerate(self.exp) if e > 0) + 1

    @property
    def exp_cap_count(self) -> int:
        """拿满 EXP 所需的累计次数。"""
        return int(self.cum[self.exp_cap_tier - 1])

    def tier_at(self, count: int) -> int:
        if count <= 0:
            return 0
        return bisect_right(self.cum, count)

    def exp_at(self, count: int) -> int:
        return int(sum(self.exp[: self.tier_at(count)]))

    def count_for_exp(self, exp: int) -> Optional[int]:
        """拿到累计 exp 点 EXP 所需的最小累计次数；该表给不到这么多时返回 None。"""
        if exp <= 0:
            return 0
        acc = 0
        for i, e in enumerate(self.exp):
            acc += e
            if acc >= exp:
                return int(self.cum[i])
        return None


ORDINARY = Table(
    key="normal",
    name="普通任务",
    cum=NORMAL_CUM,
    exp=tuple([1] * NORMAL_MAX_TIER),
)

EX = Table(
    key="ex",
    name="EX任务",
    cum=EX_CUM,
    exp=tuple([1] * EX_EXP_TIERS + [0] * (len(EX_CUM) - EX_EXP_TIERS)),
)

TABLES = {ORDINARY.key: ORDINARY, EX.key: EX}


# --------------------------------------------------------------------------- #
# 规划计算
# --------------------------------------------------------------------------- #
def plan(table: Table, count: int, per_day: int, want: int) -> dict:
    """算出「再刷 want 点 EXP 需要多少次数 / 多少天」。"""
    tier = table.tier_at(count)
    exp = table.exp_at(count)
    result: dict = {
        "table": table,
        "count": count,
        "per_day": per_day,
        "want": want,
        "tier": tier,
        "exp": exp,
        "full": exp >= table.max_exp,
        "capped": False,
        "need": 0,
        "days": 0,
        "target_exp": exp,
        "target_tier": tier,
        "gap_to_next": 0,
        "next_tier": None,
    }

    if result["full"]:
        return result

    result["next_tier"] = tier + 1
    result["gap_to_next"] = int(table.cum[tier]) - count

    target = exp + want
    if target > table.max_exp:
        target = table.max_exp
        result["capped"] = True
    result["target_exp"] = target

    if target > exp:
        reach = table.count_for_exp(target)
        if reach is not None:
            need = max(0, reach - count)
            result["need"] = need
            result["target_tier"] = table.tier_at(reach)
            if need and per_day > 0:
                result["days"] = -(-need // per_day)
    return result


def format_plan(table: Table, count: int, per_day: int, want: int) -> str:
    """四行短回执：档位 / 还需次数与天数 / 距拿满 EXP 的差额。"""
    r = plan(table, count, per_day, want)
    lines = [f"【队长次数规划 · {table.name}】"]

    if r["full"]:
        lines.append(
            f"当前次数：{count}（#{r['tier']}）已拿满 {table.max_exp} EXP"
            f"（{table.exp_cap_count} 次）。"
        )
        if table.key == "ex" and r["tier"] > table.exp_cap_tier:
            lines.append(f"#{table.exp_cap_tier} 之后的档位不再给 EXP，可以停手了。")
        return "\n".join(lines)

    head = f"当前次数：{count}（#{r['tier']}）"
    if want <= 0:
        lines.append(head + "目标就是当前档位，无需再刷")
        return "\n".join(lines)

    lines.append(f"{head}目标：#{r['target_tier']}")

    if r["need"] <= 0:
        lines.append("这些次数已经够了，无需再刷")
    else:
        lines.append(f"还需{r['need']}次，每天{per_day}次，还需约{r['days']}天")

    if r["target_tier"] < table.exp_cap_tier:
        lines.append(
            f"当前距离#{table.exp_cap_tier}还差{table.max_exp - r['exp']}EXP，"
            f"还需{table.exp_cap_count - count}次"
        )
    return "\n".join(lines)


USAGE = (
    "用法：\n"
    "/dz <当前次数> <每天次数> <想再刷的EXP>  —— 普通任务（满 160EXP / 60000 次）\n"
    "/dzex <当前次数> <每天次数> <想再刷的EXP> —— EX任务（满 30EXP / 28500 次）\n"
    "例：/dz 5000 500 50"
)


def _selfcheck() -> None:  # pragma: no cover - 手动跑一遍用
    assert NORMAL_CUM[59] == 10000 and NORMAL_CUM[-1] == 60000
    assert EX_CUM[-1] == 36000 and EX.cum[29] == 28500
    assert ORDINARY.max_exp == 160 and ORDINARY.exp_cap_count == 60000
    assert EX.max_exp == 30 and EX.exp_cap_count == 28500 and EX.max_tier == 35
    assert all(b > a for a, b in zip(NORMAL_CUM, NORMAL_CUM[1:]))
    assert all(b > a for a, b in zip(EX_CUM, EX_CUM[1:]))
    for table, args in ((ORDINARY, (5000, 500, 50)), (EX, (5000, 500, 10)),
                        (EX, (34500, 300, 5)), (ORDINARY, (61700, 300, 10))):
        print(format_plan(table, *args))
        print()


if __name__ == "__main__":
    _selfcheck()
