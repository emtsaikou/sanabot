#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""QQ 群「车牌检测」机器人 —— OneBot v11 反向 WebSocket 服务端。

功能
----
1. 群管理员 / 群主在群里发送一条「纯 5 位数字」消息（如 12345），
   机器人自动把群名改成「12345 + 原群名」（已经是 12345 开头则不重复加）。
2. ``/开启车牌检测``、``/关闭车牌检测`` 按群独立控制开关，状态落盘到 state.json。
3. 附带 ``/车牌检测状态`` 查询当前群开关与基准群名。
4. ``/dz 5000 500 50`` 按「队长次数任务」档位表算出还要刷多少次 / 多少天。
   （原名 ``/队长``，改成 ``/dz`` 是为了不触发群里其他机器人）
5. ``/bye`` + ``/确认``：两步确认后机器人自己退群（仅群主/管理员/白名单可用）。
6. 群白名单：只允许名单内的群，其他群发现后提示并自动退群（仅 bot 主和 bot 管理员管理）。
7. ``/pb on`` / ``/pb off``：按群开关「冲榜排表」功能（仅 bot 主和 bot 管理员）。
8. ``/添加cn <cn>``：把自己的 QQ 和游戏内昵称对应起来；``/添加cn <cn> <QQ>`` 可代他人设置。
   已设置过的要再发 ``/确认`` 才替换。
9. ``/cnlist``：导出本群 CN ↔ QQ 对照表为 Excel 并发到群里（等级 ≥1：bot 主 + bot 管理员）。
10. ``/创建排表 <普活|wl> <开始> <结束>``：生成「每天一个 sheet」的排表模板发到群里；
    填好后把表格发回群里，自动下载、核对 cn 并入库。
11. bot 主 / bot 管理员两层权限：增删管理员只有 bot 主能做，管理员低一级。

权限层级
--------
0. bot 主（``owners`` / ``protected_admins``）：全部权限，可增删管理员
1. bot 管理员（``/addadmin`` 添加，存 admins.json）：白名单、``/pb``、``/bye``、车牌，不能增删管理员
2. 群主 / 群管理员：车牌开关、车牌、``/bye``
3. 普通成员：``/dz``、``/dzex``

接入方式
--------
本程序是 WebSocket **服务端**，由 OneBot 实现（NapCat / LLOneBot / go-cqhttp 等）
以「反向 WebSocket」方式连上来，默认地址：

    ws://<本机IP>:8080/onebot/v11/ws

事件与 API 调用复用同一条连接（OneBot v11 Universal 客户端行为）。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hmac
import itertools
import json
import logging
import os
import platform
import re
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from aiohttp import ClientSession, ClientTimeout, WSMsgType, web

import captain
from admin_store import AdminStore
from group_guard import GroupGuard
from sched_db import SchedDB, SchedError, fmt_span, fmt_ts
from b50_image import THEMES, render_b50, resolve_theme
from chuni_rin import ChuniRin, RinError
from chuni_lx import ChuniLx, LxError
from chuni_server_store import SERVERS as CHU_SERVERS, ServerBindStore
from chuni_songdb import SongDB
from help_image import HelpCategory, HelpGroup, render_help
from json_store import quarantine, write_json
import bot_stats
from bot_stats import MessageStats
from status_image import StatusData, render_status
from usage_store import REPORT_WORDS as USAGE_REPORT_WORDS, GroupUsage, days_ago, rel_time, sort_key
from usage_image import UsageRow, level_of, render_usage_pages
from pjsk_stats import HELP_NODE_NAME as PJSK_HELP_NODE, PjskStatsGroups, render_pjsk_help
from day_image import render_day
from sched_image import DayTable
from xlsx_export import SheetSpec, read_book, write_book, write_table

BASE_DIR = Path(__file__).resolve().parent
LOG = logging.getLogger("plate-bot")
MAX_SHEET_BYTES = 10 * 1024 * 1024      # 群里回传的排表 xlsx 最大体积

# --------------------------------------------------------------------------- #
# 默认配置（可被同目录 config.json 覆盖）
# --------------------------------------------------------------------------- #
DEFAULT_CONFIG: Dict[str, Any] = {
    "host": "127.0.0.1",            # 要让别的机器连进来才改，并且务必设置 access_token
    "port": 8080,
    "ws_path": "/onebot/v11/ws",
    "access_token": "",            # 与 OneBot 端配置的 token 保持一致，留空则不校验
    "state_file": "state.json",
    "require_command_prefix": True,   # 所有指令是否必须带 / ! . 等前缀（5 位数字不受影响）
    "command_requires_admin": True,  # 开关指令是否只允许管理员/群主
    "plate_requires_admin": True,    # 5 位数字是否只认管理员/群主
    "captain_requires_admin": False,  # /dz 计算指令是否只允许管理员/群主
    "super_admins": [],              # 白名单 QQ，与群主/管理员同权（仅作 admins.json 的初始种子）
    "admins_file": "admins.json",    # bot 管理员名单（/addadmin、/deladmin 改这里）
    "owners": [],                    # bot 主（第 0 层）；留空则用 protected_admins
    "protected_admins": [],          # 不允许被 /deladmin 移除的 bot 主账号
    "check_bot_permission": True,    # 开启时自检机器人是否为群管理员发的
    "max_group_name_len": 30,        # QQ 群名长度上限，超出截断原群名部分
    "separator": "",                 # 数字与原群名之间的分隔符，如 " "
    "bot_name": "sana",              # /bye 回执里显示的机器人名字
    "contact_group": "",             # 联系 bot 主的群号，写进 /help 欢迎语；留空 = 不写群号
    "help_extra_nodes": [],          # /help 聊天记录最前面附加的节点 [{"name": "标题", "text": "正文"}]
    "leave_cancel_scope": "sender",  # /bye 待确认被谁的下一条消息取消：sender=发起者，anyone=任何人
    "whitelist_file": "whitelist.json",   # 群白名单存储
    "whitelist_scan_interval": 120,       # 多久扫一次群列表（秒），0 = 不轮询只用事件
    "whitelist_kick_notice": "本群不在白名单中，请联系bot主添加",
    "whitelist_kick_cooldown": 600,       # 同一个群重复处理的最小间隔（秒）
    # 主动加群：OneBot v11 没有标准接口（LLOneBot 会返回 1404），留空 = 关闭询问，直接提示手动邀请
    "whitelist_apply_action": "",
    "whitelist_apply_params": {"message": "bot", "answer": "bot"},
    "sched_db_file": "sched.db",          # 冲榜排表库（SQLite，见 sched_db.py）
    "sched_default_capacity": 5,          # 新建班次默认需要几人（一车 5 人）
    "sched_export_dir": "exports",        # 导出的 xlsx 临时目录（相对 main.py）
    "sched_export_keep_hours": 24,        # 导出文件保留多久（小时），过期自动清
    # /status 状态卡
    "status_enabled": True,
    "status_cooldown": 30,                # 同一个群两次 /status 的最小间隔（秒）
    "status_since": "",                   # 「已上线 N 天」从哪天算（YYYY-MM-DD）；留空 = 首次启动日
    "stats_file": "bot_stats.json",       # 收发消息计数（运行数据，部署别覆盖）
    "usage_file": "group_usage.json",     # 各群 bot 使用记录（/群统计；运行数据，部署别覆盖）
    # 私聊 /退群 <群号…>：退之前在群里发的告别语（{name} = bot 名；留空 = 静默退群）
    "remote_leave_notice": "本群很久没有使用 bot 了，{name}先退群啦～之后需要的话，可以联系 bot 主重新拉群。",
    "remote_leave_max": 50,               # 一次最多退几个群
    "remote_leave_interval": 3,           # 连续退群的间隔（秒），免得触发风控
    # PJSK 统计出图（出图是另一个独立进程，读 GET /pjsk/groups 决定在哪些群响应）
    "pjsk_stats_file": "pjsk_stats.json",          # 哪些群开了（运行数据，部署别覆盖）
    "pjsk_stats_default_groups": [],               # 文件还不存在时的初始群
    "status_avatar": True,                # 是否下载 QQ 头像（测试里关掉，不联网）
    "avatar_cache_dir": "cache/avatar",   # 头像缓存（6 小时刷新一次）
    "chuni_b50": True,                    # 中二 B50 分表（/chub50，按 /chu server 分流）
    "chuni_b50_cooldown": 20,             # 同一个人两次 /chub50 的最小间隔（秒）
    # 中二多服务器（rinNET 机台查分 / 落雪）。chuni_server_bind.json 是运行数据，部署别覆盖。
    "chuni_server_bind_file": "chuni_server_bind.json",  # QQ→{默认服务器, rin extId, lx 好友码}
    "rin_enabled": True,                  # rinNET 私服查分（/chu server rin、/rin bind）
    "rin_allnet_host": "aqua.naominet.live",  # rinNET ALL.Net/title 地址
    "rin_keychip": "A69E01A8888",         # bot 用的机台 keychip（permissive，占位即可）
    "rin_game_ver": "2.50",               # PowerOn 用的游戏版本段
    "rin_current_version": "Mate",        # rin 至少已运营到的版本（N20 用；有人打过更新的会自动往上走）
    "chuni_songs_cache": "cache/chuni_songs.json",  # 合成曲库缓存（SEGA+reiwa，含Mate；可重建）
    "rin_jacket_dir": "cache/chuni_jackets",        # 中二曲绘缓存（chunithm-net 官方）
    "lx_secret_file": "lx_secret.json",             # 落雪开发者 API key（运行数据，别上传；{"api_key":"..."}）
    "lx_api_base": "https://maimai.lxns.net",       # 落雪 API 根
    "rename_cooldown": 3.0,          # 同一群两次改名的最小间隔（秒），防抖
    "pending_ttl": 120,              # /bye、/清除排表、改 cn 等「待 /确认」的有效期（秒），0 = 不过期
    "reply": True,                   # 是否在群里回执
    "log_level": "INFO",
}

PLATE_RE = re.compile(r"^\d{5}$")
CMD_PREFIXES = "/／!！.。"
CQ_CODE_RE = re.compile(r"\[CQ:[^\]]*\]")

ENABLE_CMDS = {"开启车牌检测", "打开车牌检测", "车牌检测开启", "车牌检测打开"}
DISABLE_CMDS = {"关闭车牌检测", "车牌检测关闭"}
STATUS_CMDS = {"车牌检测状态", "查询车牌检测", "车牌检测"}
BYE_CMDS = {"bye", "退群", "移除bot", "移除机器人"}
CONFIRM_CMDS = {"确认", "确定"}

# 群白名单（bot 主 + bot 管理员可用）
WL_ENABLE_CMDS = {"群白名单开启", "开启群白名单", "白名单开启"}
WL_DISABLE_CMDS = {"群白名单关闭", "关闭群白名单", "白名单关闭"}
WL_STATUS_CMDS = {"群白名单状态", "白名单状态", "查询群白名单"}
WL_ADD_RE = re.compile(r"^添加群白名单\s+(\d{5,12})$")
WL_DEL_RE = re.compile(r"^移除群白名单\s+(\d{5,12})$")

# bot 管理员管理（仅现役管理员可用）
ADMIN_ADD_RE = re.compile(r"^addadmin\s+(\d{5,12})$", re.IGNORECASE)
ADMIN_DEL_RE = re.compile(r"^deladmin\s+(\d{5,12})$", re.IGNORECASE)
ADMIN_LIST_CMDS = {"adminlist", "管理员列表"}

ADMIN_ROLES = {"owner", "admin"}

# 权限不足时的统一回复
NO_PERM_GROUP = "只有群主或管理员可以使用该指令。"
NO_PERM_PRIV = "只有群主、群管理员、bot 主或 bot 管理员可以使用该指令。"
NO_PERM_BOT = "只有 bot 主和 bot 管理员可以使用该指令。"

# 排表功能开关（bot 主 ← bot 管理员；群主/普通成员不可用）
PB_RE = re.compile(r"^pb(?:\s+(on|off|开启|开|关闭|关|状态))?$", re.IGNORECASE)
PB_ON_WORDS = {"on", "开启", "开"}
PB_OFF_WORDS = {"off", "关闭", "关"}
PB_USAGE = "用法：/pb on 开启排表，/pb off 关闭，/pb 查看状态。"
PB_STATUS_WORDS = {"状态"}
PB_DISABLED_TIP = "本群还没开启排表功能，bot 主或 bot 管理员发送 /pb on 开启。"

# PJSK 统计出图按群开关（bot 主 / bot 管理员）；开着的群 /help 多一张 PJSK 指令表
PJSK_STATS_RE = re.compile(r"^pjsk\s*统计(?:\s+(\S+))?$", re.IGNORECASE)
PJSK_STATS_USAGE = "用法：/pjsk统计 on 开启，/pjsk统计 off 关闭，/pjsk统计 查看状态。"

# CN 名册（/添加cn）
CN_RE = re.compile(r"^添加cn(?:\s+(.*))?$", re.IGNORECASE)
CN_USAGE = ("用法：/添加cn <cn> 设置自己的昵称\n"
            "代别人设置：/添加cn <cn> <QQ> 或 /添加cn <cn> @某人")
CN_ALREADY_TIP = ("您已经设置过cn了，如果需要替换自己的cn请输入/确认，"
                  "代添加请在cn后加上对应qq号")
CN_REPLACE_LOST = "已取消修改 cn。"
QQ_RE = re.compile(r"^\d{5,12}$")
# 导出 cn 名册（等级 ≥1：bot 主 + bot 管理员）
CNLIST_CMDS = {"cnlist", "cn名册"}
CNLIST_HEADERS = ["序号", "QQ", "cn"]

# 创建排表 / 模板导入
SCHED_CREATE_RE = re.compile(r"^(?:创建排表|pbn)\s+(\S+)\s+(\S+)\s+(\S+)$", re.IGNORECASE)
SCHED_KINDS = {"普活": "普活", "普通": "普活", "普通活动": "普活", "wl": "WL", "世界链接": "WL"}
SCHED_KIND_HOURS = {"普活": (14, 20), "WL": (19, 19)}   # (首日开始小时, 末日结束小时)
SCHED_HEADERS = ["日期", "时间", "主号", "支援/共跑", "支援/共跑", "支援/共跑", "返场"]
SCHED_ROLES = ["主号", "推车/共跑", "推车/共跑", "推车/共跑", "返场"]  # 与 C~G 列对应
SCHED_WIDTHS = [14, 14, 12, 12, 12, 12, 12]
SCHED_WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
SCHED_TEMPLATE_TAG = "排表"
SCHED_CLEAR_CMDS = {"清除排表", "清空排表", "pbc"}
SCHED_VIEW_CMDS = {"查看排表"}
SCHED_PUSH_CMDS = {"推时"}

# 换人：/替换 <日期> <小时> <替换人cn> <被替换人cn> [3h]
REPLACE_CMD = "替换"
REPLACE_USAGE = ("用法：/替换 <日期> <时间> <替换人cn> <被替换人cn> [时长]\n"
                 "例如 /替换 11/25 20 sana kaito     → 只换 20:00 那一小时\n"
                 "     /替换 11/25 20 sana kaito 3h  → 20:00 起连换 3 小时")
HOURS_SUFFIX_RE = re.compile(r"^(\d{1,2})\s*[hH]$")

# 中二节奏 B50 分表（所有人可用；只读，不依赖 /pb）。指令统一带 chu 前缀，
# 不能用 /b50：同群的舞萌 bot 会抢答。
CHU_B50_RE = re.compile(r"^chub50$", re.IGNORECASE)
CHU_UNBIND_WORDS = {"解绑", "取消", "取消绑定", "unbind", "删除"}

# 中二多服务器：/chu server <rin|lx>、/rin bind <卡号>、/lx bind <15位好友码>
CHU_SERVER_RE = re.compile(r"^chu\s+server(?:\s+(\S+))?$", re.IGNORECASE)
CHU_THEME_RE = re.compile(r"^chutheme(?:\s+(.+))?$", re.IGNORECASE)
# 必须写成「/rin bind」「/lx bind」（中间有空格）：/lxbind（连写）是 skrbot 的指令，
# 同一个群里装了它就会两边一起回。bind 和参数之间的空格可省（/lx bind100115…）。
RIN_BIND_RE = re.compile(r"^rin\s+bind\s*(.*)$", re.IGNORECASE)
LX_BIND_RE = re.compile(r"^lx\s+bind\s*(.*)$", re.IGNORECASE)
RIN_CARD_RE = re.compile(r"^\d{20}$")          # 20 位卡号（access code）
LX_FC_RE = re.compile(r"^\d{15}$")             # 15 位好友码
CHU_SERVER_NAMES = {"rin": "rinNET", "lx": "落雪"}

# /help 的指令表内容（改这里就能更新图）
HELP_CMDS = {"help", "帮助", "指令", "菜单"}
BOT_STATUS_CMDS = {"status", "状态"}
REMOTE_LEAVE_WORDS = {"退群", "leavegroup"}     # 仅私聊、带群号；群里 /退群（不带号）仍是 /bye
GID_RE = re.compile(r"\d{5,12}")
HELP_CATALOG = (
    {
        "title": "计算类", "hint": "所有人可用",
        "groups": [
            {"items": [
                ("/dz <当前次数> <每天次数> <目标EXP>", "计算当前距离目标exp还需刷的天数"),
                ("/dzex <当前次数> <每天次数> <目标EXP>", "同上，查 EX 任务（30 档）"),
            ]},
        ],
    },
    {
        "title": "冲榜排表", "hint": "本群要先 /pb on",
        "groups": [
            {"title": "所有人", "hint": "本群成员都能用", "items": [
                ("/添加cn <cn>", "把自己的 QQ 和游戏昵称绑起来（改要再发 /确认）"),
                ("/查看排表", "看自己接下来每天几点要上车（发图片）"),
                ("/推时", "算自己整期一共多少小时的班"),
            ]},
            {"title": "群主 / 群管理员", "hint": "还需 bot 侧开启对应功能", "items": [
                ("/添加cn <cn> <QQ> 或 <cn> @某人", "代别人绑 cn"),
                ("/创建排表 <普活|wl> <开始> <结束>", "生成排表模板；填好后把 xlsx 直接发到群里即可自动导入"),
                ("/auto <月/日> <小时> <时长>", "把一段设成 auto，例 /auto 11/25 20 3h"),
                ("/替换 <日期> <时间> <cn1> <cn2> [Nh]", "把某小时起的人换掉，可连换几小时"),
                ("/开启提醒 /取消提醒 /取消提醒 all", "整点前 5 分钟 @ 下一班要上车的人"),
                ("/清除排表 → /确认", "清空本群所有排表（cn 名册保留）"),
                ("/车牌检测开启 | 关闭 | 状态", "是否处理「5 位数字改名」"),
            ]},
            {"title": "bot 主 / bot 管理员", "items": [
                ("/pb on | off | 状态", "开关本群排表功能"),
                ("/cnlist", "导出 cn ↔ QQ 名册 Excel"),
            ]},
        ],
    },
    {
        "title": "中二节奏", "hint": "所有人可用",
        "groups": [
            {"items": [
                ("/chub50 [@某人]", "B50 分表：按默认服务器查（先用 /chu server 设）"),
                ("/chu server rin | lx", "设默认查分服务器（lx=落雪，rin=私服机台）"),
                ("/chutheme [主题名]", "切换 B50 分表皮肤（极光/冰晶/波普/8bit/墨韵/白昼）"),
                ("/rin bind <20位卡号> | 解绑", "绑定 rinNET（会尽量自动撤回卡号消息）"),
                ("/lx bind <15位好友码> | 解绑", "绑定落雪查分"),
            ]},
        ],
    },
    {
        "title": "通用", "hint": "",
        "groups": [
            {"title": "所有人", "items": [
                ("/help", "发这张指令表（别名 /帮助 /指令 /菜单）"),
                ("/status", "bot 状态：在线天数、收发消息、服务器负载（别名 /状态）"),
            ]},
            {"title": "群主 / 群管理员", "hint": "bot 主 / bot 管理员也能用", "items": [
                ("/bye → /确认", "让 bot 退出本群"),
            ]},
        ],
    },
    {
        "title": "管理", "hint": "仅 bot 主 / bot 管理员",
        "groups": [
            {"items": [
                ("/群统计 [天数]", "各群多久没用 bot、常用哪些指令（私聊 bot 也能用）"),
                ("/pjsk统计 on | off | 状态", "本群开关 PJSK 统计出图；开着时 /help 多一张 PJSK 指令表"),
                ("/群白名单开启 | 关闭 | 状态", "群白名单总开关"),
                ("/添加群白名单 <群号> / /移除群白名单 <群号>", "维护白名单"),
                ("/adminlist", "查看 bot 管理员"),
                ("/addadmin <QQ> / /deladmin <QQ>", "增删 bot 管理员（只有 bot 主能加删）"),
            ]},
        ],
    },
)

# 整点提醒
REMIND_ON_CMDS = {"开启提醒", "恢复提醒"}
REMIND_OFF_PREFIX = "取消提醒"
REMIND_LEAD_MIN = 5          # 整点前几分钟提醒
REMIND_TEXT = "下个点的老师准备上车啦"
# /auto <月/日> <起始小时> <休息时长>，例如 /auto 11/25 20 3h
AUTO_RE = re.compile(r"^auto\s+(\d{1,2})/(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s*"
                     r"(?:h|H|小时|hours?)$", re.IGNORECASE)
AUTO_USAGE = ("用法：/auto <月/日> <起始小时> <休息时长>\n"
              "例如 /auto 11/25 20 3h → 11/25 20:00-23:00 变成灰色 auto")
SCHED_MAX_DAYS = 31
SCHED_USAGE = ("用法：/创建排表 <普活|wl> <开始日期> <结束日期>\n"
               "日期写 月/日 就行（年份自动补今年），例如 /创建排表 普活 11/25 12/01\n"
               "也可以写全 年/月/日；普活 14:00 开、20:00 止，wl 19:00 开、19:00 止，每天一个 sheet。")

# /dz、/dzex <当前次数> <每天次数> <想再刷的 EXP>，必须带指令前缀
CAPTAIN_RE = re.compile(r"^dz\s+([\d,]{1,15})\s+([\d,]{1,15})\s+([\d,]{1,15})$", re.IGNORECASE)
CAPTAIN_EX_RE = re.compile(r"^dzex\s+([\d,]{1,15})\s+([\d,]{1,15})\s+([\d,]{1,15})$", re.IGNORECASE)
CAPTAIN_WORD = "dz"          # 用法提示的触发词（小写比较）
CAPTAIN_MAX_DAYS = 3650      # 超过 10 年的规划直接提示，避免刷屏


# --------------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------------- #
def load_config(path: Path) -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            user_cfg = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError) as exc:
            # 不能退回默认值继续跑：access_token、监听地址、bot 主都会悄悄失效
            raise SystemExit("读取配置文件失败（{}）：{}".format(path, exc)) from exc
        if not isinstance(user_cfg, dict):
            raise SystemExit("配置文件格式不对（{}）：最外层必须是 {{…}}".format(path))
        cfg.update({k: v for k, v in user_cfg.items() if v is not None})
    return cfg


def resp_ok(resp: Dict[str, Any]) -> bool:
    """OneBot API 返回是否成功（超时 / 断线返回的 retcode 为负，也算失败）。"""
    return resp.get("retcode") in (0, None) and str(resp.get("status") or "") != "failed"


# 渲染图片 / 读写 xlsx 都是同步重活，丢到单线程池里跑，不卡事件循环。
# 用单线程是为了绘图库（如 matplotlib）不必线程安全；SQLite 仍只在主线程访问。
_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="plate-bot-io")


async def offload(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    return await asyncio.get_running_loop().run_in_executor(
        _WORKER, lambda: fn(*args, **kwargs))


def _file_b64(path: Path) -> str:
    return "base64://" + base64.b64encode(path.read_bytes()).decode()


async def file_b64(path: Path) -> str:
    return await offload(_file_b64, path)


def text_message(text: str) -> List[Dict[str, Any]]:
    """纯文本消息段。

    回执里常带群友写的内容（cn、群名、主题名）。直接发字符串会被协议端按 CQ 码解析，
    别人写一句 ``[CQ:at,qq=all]`` 就能借 bot 的管理员身份 @全体成员，所以文本一律用消息段发。
    """
    return [{"type": "text", "data": {"text": str(text)}}]


def cq_unescape(text: str) -> str:
    """CQ 码字符串格式里的转义还原（&#91; → [ 等）。"""
    return (text.replace("&#91;", "[").replace("&#93;", "]")
            .replace("&#44;", ",").replace("&amp;", "&"))


def extract_text(message: Any) -> str:
    """从 OneBot 消息（string 或 array 格式）里取出纯文本。"""
    if isinstance(message, str):
        return cq_unescape(CQ_CODE_RE.sub("", message)).strip()
    if isinstance(message, list):
        chunks = []
        for seg in message:
            if isinstance(seg, dict) and seg.get("type") == "text":
                data = seg.get("data") or {}
                chunks.append(str(data.get("text", "")))
        return "".join(chunks).strip()
    return ""


AT_CQ_RE = re.compile(r"\[CQ:at,qq=(\d+)[^\]]*\]")


def extract_at(message: Any) -> Optional[str]:
    """从消息里取第一个 @ 的 QQ 号（CQ 字符串或数组两种格式都支持）。"""
    if isinstance(message, str):
        m = AT_CQ_RE.search(message)
        return m.group(1) if m else None
    if isinstance(message, list):
        for seg in message:
            if isinstance(seg, dict) and seg.get("type") == "at":
                qq = str((seg.get("data") or {}).get("qq") or "")
                if qq.isdigit():
                    return qq
    return None


def normalize_command(text: str) -> str:
    text = text.strip()
    while text and text[0] in CMD_PREFIXES:
        text = text[1:].strip()
    return text


def to_group_id(group_id: Any) -> Any:
    """OneBot 接口的 group_id 一般是 int，这里尽量转成 int。"""
    try:
        return int(group_id)
    except (TypeError, ValueError):
        return group_id


def compose_name(prefix: str, base: str, cfg: Dict[str, Any]) -> str:
    """拼出「数字 + 分隔符 + 原群名」，并按长度上限裁剪原群名部分。"""
    sep = str(cfg.get("separator") or "")
    limit = int(cfg.get("max_group_name_len") or 0)
    if limit > 0:
        room = limit - len(prefix) - len(sep)
        if room <= 0:
            return prefix[:limit]
        base = base[:room]
    return (prefix + sep + base).strip()


def derive_base(current: str, st: Dict[str, Any], cfg: Dict[str, Any]) -> str:
    """推导出「原群名」，避免数字前缀越叠越长。

    - 群名仍是我们上次改成的样子 → 用记录里的原始群名；
    - 群名被管理员手动改过 → 以当前群名作为新的基准。
    """
    base = st.get("base_name")
    if base:
        last_full = st.get("last_full_name")
        if last_full and current == last_full:
            return base
        prefix = st.get("last_prefix")
        if prefix and current == compose_name(str(prefix), str(base), cfg):
            return base
    return current


# --------------------------------------------------------------------------- #
# 状态存储（按群独立 + 落盘）
# --------------------------------------------------------------------------- #
class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._groups: Dict[str, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text("utf-8"))
            groups = raw.get("groups", raw) if isinstance(raw, dict) else {}
            for gid, item in (groups or {}).items():
                if not isinstance(item, dict):
                    continue
                self._groups[str(gid)] = {
                    "enabled": bool(item.get("enabled", False)),
                    "base_name": item.get("base_name"),
                    "last_prefix": item.get("last_prefix"),
                    "last_full_name": item.get("last_full_name"),
                    "last_apply_ts": float(item.get("last_apply_ts") or 0),
                }
            LOG.info("已载入状态：%d 个群", len(self._groups))
        except Exception:  # noqa: BLE001
            quarantine(self.path)

    async def save(self) -> None:
        async with self._lock:
            write_json(self.path, {"groups": self._groups})

    def get(self, group_id: Any) -> Dict[str, Any]:
        gid = str(group_id)
        return self._groups.setdefault(
            gid,
            {
                "enabled": False,
                "base_name": None,
                "last_prefix": None,
                "last_full_name": None,
                "last_apply_ts": 0.0,
            },
        )

    def enabled_count(self) -> int:
        return sum(1 for g in self._groups.values() if g.get("enabled"))

    def remove(self, group_id: Any) -> None:
        """机器人退群后把该群记录清掉。"""
        self._groups.pop(str(group_id), None)

    def enabled(self, group_id: Any) -> bool:
        item = self._groups.get(str(group_id))   # 只读查询，不顺手建空记录
        return bool(item and item.get("enabled"))


# --------------------------------------------------------------------------- #
# OneBot 连接
# --------------------------------------------------------------------------- #
class OneBotConnection:
    """一条反向 WS 连接：既能收事件，也能对着同一条连接发 action。"""

    def __init__(self, ws: web.WebSocketResponse, self_id: str) -> None:
        self.ws = ws
        self.self_id = self_id
        self.key = f"{self_id}:{id(ws)}"
        self._pending: Dict[str, asyncio.Future] = {}
        self._seq = itertools.count(1)
        self.closed = False
        self.connected_at = time.time()
        # 每次 API 有返回时回调 (action, resp)：/status 用它数「发出」的消息
        self.on_result: Optional[Callable[[str, Dict[str, Any]], None]] = None

    async def call(self, action: str, params: Optional[Dict[str, Any]] = None,
                   timeout: float = 10.0) -> Dict[str, Any]:
        if self.closed or self.ws.closed:
            LOG.warning("连接已断开，放弃调用 %s", action)
            return {"status": "failed", "retcode": -2, "data": None}
        echo = f"{self.self_id}-{next(self._seq)}"
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[echo] = fut
        try:
            await self.ws.send_json({"action": action, "params": params or {}, "echo": echo})
            result = await asyncio.wait_for(fut, timeout)
            if self.on_result is not None:
                try:
                    self.on_result(action, result)
                except Exception:  # noqa: BLE001
                    LOG.exception("API 结果回调出错")
            return result
        except asyncio.TimeoutError:
            # 不打参数：里面可能是整张图 / 整个文件的 base64
            LOG.warning("API 超时：%s（%s 秒）", action, timeout)
            return {"status": "timeout", "retcode": -1, "data": None}
        except (ConnectionError, RuntimeError) as exc:   # 发送时连接已关闭
            LOG.warning("API 发送失败：%s（%s）", action, exc)
            return {"status": "failed", "retcode": -2, "data": None}
        finally:
            self._pending.pop(echo, None)

    def resolve(self, payload: Dict[str, Any]) -> None:
        fut = self._pending.get(str(payload.get("echo")))
        if fut and not fut.done():
            fut.set_result(payload)

    def close(self) -> None:
        """连接断开：让还在等返回的调用立刻失败，不用干等超时。"""
        self.closed = True
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_result({"status": "failed", "retcode": -2, "data": None})
        self._pending.clear()


class ConnectionHub:
    def __init__(self) -> None:
        self._conns: Dict[str, OneBotConnection] = {}

    def register(self, conn: OneBotConnection) -> None:
        self._conns[conn.key] = conn
        LOG.info("OneBot 已连接（self_id=%s），当前连接数 %d", conn.self_id or "?", len(self._conns))

    def unregister(self, conn: OneBotConnection) -> None:
        if self._conns.pop(conn.key, None) is not None:
            LOG.info("OneBot 断开（self_id=%s），剩余连接数 %d", conn.self_id or "?", len(self._conns))

    def count(self) -> int:
        return len(self._conns)

    def pick(self, self_id: str = "") -> Optional[OneBotConnection]:
        """优先取指定 self_id 的连接，没有就随便给一条。

        从最新的开始找：协议端断线重连时，旧连接要等心跳超时才会移除。
        """
        fallback = None
        for conn in reversed(list(self._conns.values())):
            if not self_id or conn.self_id == self_id:
                return conn
            fallback = fallback or conn
        return fallback


# --------------------------------------------------------------------------- #
# 核心逻辑
# --------------------------------------------------------------------------- #
class PlateBot:
    def __init__(self, cfg: Dict[str, Any], state: StateStore, hub: ConnectionHub,
                 guard: GroupGuard, admins: AdminStore, sched: SchedDB) -> None:
        self.cfg = cfg
        self.state = state
        self.hub = hub
        self.guard = guard
        self.admins = admins
        self.sched = sched
        self._locks: Dict[str, asyncio.Lock] = {}
        self._pending_leave: Dict[str, Dict[str, Any]] = {}   # /bye 待确认，仅内存
        self._pending_add: Dict[str, Dict[str, Any]] = {}     # /添加群白名单 待确认自动同意邀请
        self._pending_cn: Dict[str, Dict[str, Any]] = {}      # 改 cn 待 /确认，key=群:人
        self._pending_clear: Dict[str, Dict[str, Any]] = {}   # 清空排表待 /确认，key=群号
        self._reminded: set = set()                           # 已提醒过的 (群号, 整点ts)
        self._daily_date: Optional[date] = None               # 换日发班表：已处理到哪一天
        self._invite_flags: Dict[str, Dict[str, str]] = {}    # 群号 -> 最近一条入群邀请
        self._last_kick: Dict[str, float] = {}                 # 群号 -> 上次退群时间，防重复
        self._event_locks: Dict[str, asyncio.Lock] = {}       # 群号 -> 事件串行锁
        self._help_image: Optional[str] = None                # 指令表图片（base64），首次生成后缓存
        self._pjsk_help_image: Optional[str] = None           # PJSK 统计出图指令表（同上）
        self._chu_last: Dict[str, float] = {}                 # QQ -> 上次 /chub50 时间
        # 中二多服务器：默认服务器 + 各服绑定
        self.server_binds = ServerBindStore(
            self._data_path("chuni_server_bind_file", "chuni_server_bind.json"))
        self.rin = ChuniRin(
            allnet_host=str(cfg.get("rin_allnet_host") or "aqua.naominet.live"),
            keychip=str(cfg.get("rin_keychip") or "A69E01A8888"),
            ver=str(cfg.get("rin_game_ver") or "2.50"),
            current_version=str(cfg.get("rin_current_version") or ""))
        self.songdb = SongDB(self._data_path("chuni_songs_cache", "cache/chuni_songs.json"),
                             self._data_path("rin_jacket_dir", "cache/chuni_jackets"))
        lx_key = ""
        try:
            _lxp = self._data_path("lx_secret_file", "lx_secret.json")
            if _lxp.exists():
                lx_key = str(json.loads(_lxp.read_text("utf-8")).get("api_key") or "")
        except Exception:  # noqa: BLE001
            LOG.exception("读取落雪 API key 失败")
        self.lx = ChuniLx(lx_key, base=str(cfg.get("lx_api_base") or "https://maimai.lxns.net"))
        self._chu_busy: Set[str] = set()                      # 正在出图的 QQ
        # /status：收发计数 + 运行时长
        self.stats = MessageStats(self._data_path("stats_file", "bot_stats.json"))
        self.started_at = time.time()
        self._status_last: Dict[str, float] = {}              # 群号 -> 上次 /status
        self._status_busy = False
        self._status_logged = False                           # get_status 原始返回只记一次日志
        # /群统计：各群使用记录
        self.usage = GroupUsage(self._data_path("usage_file", "group_usage.json"))
        self._usage_busy = False
        self._pending_remote_leave: Dict[str, Dict[str, Any]] = {}   # 私聊 /退群 待 /确认，key=QQ
        self._remote_leaving = False
        # PJSK 统计出图：按群开关
        self.pjsk_stats = PjskStatsGroups(self._data_path("pjsk_stats_file", "pjsk_stats.json"),
                                          cfg.get("pjsk_stats_default_groups") or [])

    def _data_path(self, key: str, default: str) -> Path:
        """配置里的文件路径：相对路径一律相对 main.py 所在目录。"""
        path = Path(str(self.cfg.get(key) or default))
        return path if path.is_absolute() else BASE_DIR / path

    # -- 小工具 ---------------------------------------------------------- #
    def _lock(self, group_id: Any) -> asyncio.Lock:
        return self._locks.setdefault(str(group_id), asyncio.Lock())

    async def dispatch(self, event: Dict[str, Any], conn: OneBotConnection) -> None:
        """同一个群的事件按到达顺序逐条处理（/bye 紧跟 /确认 时不会乱序）。

        asyncio.Lock 按 FIFO 唤醒，任务又是按收包顺序创建的，所以顺序有保证。
        """
        gid = event.get("group_id")
        if not gid:
            await self.handle_event(event, conn)
            return
        async with self._event_locks.setdefault(str(gid), asyncio.Lock()):
            await self.handle_event(event, conn)

    @staticmethod
    def _event_days(ev: Dict[str, Any]) -> Tuple[date, date]:
        """一期活动的起止日期。"""
        return (datetime.fromtimestamp(int(ev["start_ts"])).date(),
                datetime.fromtimestamp(int(ev["end_ts"])).date())

    def _pending_ttl(self) -> float:
        return float(self.cfg.get("pending_ttl") or 0)

    def _ttl_hint(self) -> str:
        ttl = self._pending_ttl()
        if ttl <= 0:
            return ""
        return "（{} 内有效）".format(
            "{} 分钟".format(int(ttl // 60)) if ttl >= 60 and ttl % 60 == 0
            else "{} 秒".format(int(ttl)))

    def _purge_expired_pending(self) -> None:
        """过期的待确认静默作废，避免很久以后一条 /确认 误触发退群/清表。"""
        ttl = self._pending_ttl()
        if ttl <= 0:
            return
        deadline = time.time() - ttl
        for label, store in (("退群", self._pending_leave), ("清空排表", self._pending_clear),
                             ("改 cn", self._pending_cn), ("自动申请", self._pending_add)):
            for key in [k for k, v in store.items() if float(v.get("ts") or 0) < deadline]:
                store.pop(key, None)
                LOG.info("待确认的%s已过期作废（%s）", label, key)

    async def _reply(self, conn: OneBotConnection, group_id: Any, text: str) -> None:
        if not self.cfg.get("reply", True):
            return
        await conn.call("send_group_msg", {"group_id": to_group_id(group_id), "message": text_message(text)})

    async def _role(self, conn: OneBotConnection, event: Dict[str, Any], group_id: Any) -> str:
        sender = event.get("sender") or {}
        role = sender.get("role")
        if role:
            return str(role)
        # 部分实现对群消息事件不带 role，兜底查一次
        resp = await conn.call(
            "get_group_member_info",
            {
                "group_id": to_group_id(group_id),
                "user_id": event.get("user_id"),
                "no_cache": True,
            },
        )
        data = resp.get("data") or {}
        return str(data.get("role") or (data.get("sender") or {}).get("role") or "")

    def _owner_ids(self) -> set:
        """bot 主：owners 配置 + protected_admins（后者固定不可移除）。"""
        ids = {str(x).strip() for x in (self.cfg.get("owners") or []) if str(x).strip()}
        ids |= {str(x).strip() for x in (self.cfg.get("protected_admins") or [])
                if str(x).strip()}
        return ids

    def _is_owner(self, user_id: Any) -> bool:
        return str(user_id).strip() in self._owner_ids()

    def _is_bot_admin(self, user_id: Any) -> bool:
        """bot 主，或 bot 主通过 /addadmin 添加的管理员（比 bot 主低一级）。"""
        return self._is_owner(user_id) or self.admins.contains(user_id)

    async def _is_privileged(self, conn: OneBotConnection, event: Dict[str, Any],
                             group_id: Any) -> bool:
        """bot 主/管理员直接放行，其余看群内角色是否为群主/管理员。"""
        if self._is_bot_admin(event.get("user_id")):
            LOG.info("群 %s：%s 命中 bot 权限，放行", group_id, event.get("user_id"))
            return True
        return await self._role(conn, event, group_id) in ADMIN_ROLES

    async def _bot_role(self, conn: OneBotConnection, group_id: Any, self_id: str) -> str:
        """查机器人自己在群里的角色，拿不到时返回空串（视为未知，不做拦截）。"""
        if not self_id:
            return ""
        resp = await conn.call(
            "get_group_member_info",
            {
                "group_id": to_group_id(group_id),
                "user_id": to_group_id(self_id),
                "no_cache": True,
            },
        )
        data = resp.get("data") or {}
        return str(data.get("role") or (data.get("sender") or {}).get("role") or "")

    # -- 事件入口 -------------------------------------------------------- #
    def count_event(self, event: Dict[str, Any], conn: OneBotConnection) -> None:
        """/status 的收发计数：收到的消息 / 协议端上报的「自己发出」。"""
        post_type = event.get("post_type")
        if post_type == "message_sent":
            self.stats.note_self_message()
        elif post_type == "message":
            self_id = str(event.get("self_id") or conn.self_id or "")
            if self_id and str(event.get("user_id")) == self_id:
                self.stats.note_self_message()
            else:
                self.stats.note_recv()

    async def poll_account_sent(self) -> None:
        """get_status 里有账号级已发送计数就按增量记（=整个账号，含同号其他 bot）。
        第一次把原始返回写进日志，方便确认协议端到底给了什么。"""
        conn = self.hub.pick()
        if conn is None:
            return
        resp = await conn.call("get_status", timeout=5)
        if not resp_ok(resp):
            return
        data = resp.get("data")
        if not self._status_logged:
            self._status_logged = True
            LOG.info("协议端 get_status 返回：%s", json.dumps(data, ensure_ascii=False)[:500])
        total = bot_stats.account_sent_from_status(data)
        if total is not None:
            self.stats.note_account_sent_total(total)

    def on_api_result(self, action: str, resp: Dict[str, Any]) -> None:
        if action in bot_stats.SEND_ACTIONS and resp_ok(resp):
            self.stats.note_api_sent(action)

    async def handle_event(self, event: Dict[str, Any], conn: OneBotConnection) -> None:
        post_type = event.get("post_type")
        if post_type == "notice":
            await self._on_notice(event, conn)
            return
        if post_type == "request":
            await self._on_request(event, conn)
            return
        if post_type != "message":
            return
        if event.get("message_type") == "private":
            await self._on_private(event, conn)
            return
        if event.get("message_type") != "group":
            return

        group_id = event.get("group_id")
        user_id = event.get("user_id")
        self_id = str(event.get("self_id") or conn.self_id or "")
        if not group_id or not user_id:
            return
        if self_id and str(user_id) == self_id:  # 忽略机器人自己发的消息
            return

        raw_message = event.get("message", event.get("raw_message", ""))
        text = extract_text(raw_message)
        try:                                    # /群统计：记一笔本群的使用情况
            self.usage.note_text(group_id, text, plate_enabled=self.state.enabled(group_id))
        except Exception:  # noqa: BLE001
            LOG.exception("记录群使用情况出错")
        at_qq = extract_at(raw_message)
        if at_qq and self_id and at_qq == self_id:
            at_qq = None                 # @机器人 不算指定对象
        if not text:
            return

        # 1. 指令优先（默认必须带指令前缀，可用 require_command_prefix 关掉）
        cmd = normalize_command(text)
        has_prefix = bool(text) and text[0] in CMD_PREFIXES
        # 待确认状态：先清掉过期的，再看发起者是不是发了别的消息（发了就作废）
        self._purge_expired_pending()
        await self._cancel_pending_by_chat(conn, group_id, user_id, cmd)
        if has_prefix or not self.cfg.get("require_command_prefix", True):
            # bot 管理员管理（仅现役管理员）
            if cmd.lower() in HELP_CMDS:
                await self._handle_help(conn, group_id, user_id)
                return
            if cmd.lower() in BOT_STATUS_CMDS:
                await self._handle_status(event, conn, group_id, self_id)
                return
            if cmd.split() and cmd.split()[0].lower() in USAGE_REPORT_WORDS:
                if self._is_bot_admin(user_id):          # 别人发不回应（免得和别的 bot 抢）
                    parts = cmd.split(None, 1)
                    await self._handle_group_usage(conn, parts[1] if len(parts) > 1 else "",
                                                   group_id=group_id)
                return
            m = ADMIN_ADD_RE.match(cmd)
            if m:
                await self._handle_admin_add(m.group(1), conn, group_id, user_id)
                return
            m = ADMIN_DEL_RE.match(cmd)
            if m:
                await self._handle_admin_del(m.group(1), conn, group_id, user_id)
                return
            if cmd.lower() in ADMIN_LIST_CMDS:
                await self._handle_admin_list(conn, group_id, user_id)
                return
            # CN 名册（bot 侧 + 群主/管理员可代他人）
            m = CN_RE.match(cmd)
            if m:
                await self._handle_cn(m.group(1) or "", event, conn, group_id, user_id,
                                      at_qq=at_qq)
                return
            if cmd.lower() in CNLIST_CMDS:
                await self._handle_cnlist(conn, group_id, user_id)
                return
            # 中二 B50（所有人可用；只读，不需要 /pb）
            if CHU_B50_RE.match(cmd):
                await self._handle_chub50(event, conn, group_id, user_id, at_qq)
                return
            m = CHU_SERVER_RE.match(cmd)
            if m:
                await self._handle_chu_server(m.group(1) or "", conn, group_id, user_id)
                return
            m = CHU_THEME_RE.match(cmd)
            if m:
                await self._handle_chutheme(m.group(1) or "", conn, group_id, user_id)
                return
            m = RIN_BIND_RE.match(cmd)
            if m:
                await self._handle_rinbind(m.group(1) or "", event, conn, group_id, user_id, self_id)
                return
            m = LX_BIND_RE.match(cmd)
            if m:
                await self._handle_lxbind(m.group(1) or "", conn, group_id, user_id)
                return
            # 创建排表（群主/管理员/bot 侧）
            m = SCHED_CREATE_RE.match(cmd)
            if m:
                await self._handle_create_sched(m, event, conn, group_id, user_id)
                return
            if cmd in SCHED_CLEAR_CMDS:
                await self._handle_clear_sched(event, conn, group_id, user_id)
                return
            m = AUTO_RE.match(cmd)
            if m:
                await self._handle_auto(m, event, conn, group_id, user_id)
                return
            if cmd in SCHED_VIEW_CMDS:
                await self._handle_view_sched(conn, group_id, user_id)
                return
            if cmd in SCHED_PUSH_CMDS:
                await self._handle_push_time(conn, group_id, user_id)
                return
            if cmd.startswith(REPLACE_CMD):
                await self._handle_replace(cmd[len(REPLACE_CMD):], event, conn, group_id, user_id)
                return
            if cmd in REMIND_ON_CMDS or cmd.startswith(REMIND_OFF_PREFIX):
                await self._handle_remind(cmd, event, conn, group_id, user_id)
                return
            # 排表功能开关（bot 主 + bot 管理员）
            m = PB_RE.match(cmd)
            if m:
                await self._handle_pb(m, conn, group_id, user_id)
                return
            # PJSK 统计出图开关（bot 主 + bot 管理员）
            m = PJSK_STATS_RE.match(cmd)
            if m:
                await self._handle_pjsk_stats(m, conn, group_id, user_id)
                return
            # 群白名单管理（bot 主 + bot 管理员）
            if cmd in WL_ENABLE_CMDS or cmd in WL_DISABLE_CMDS or cmd in WL_STATUS_CMDS:
                await self._handle_whitelist_toggle(cmd, conn, group_id, user_id)
                return
            m = WL_ADD_RE.match(cmd)
            if m:
                await self._handle_whitelist_add(m.group(1), conn, group_id, user_id)
                return
            m = WL_DEL_RE.match(cmd)
            if m:
                await self._handle_whitelist_del(m.group(1), conn, group_id, user_id)
                return
            m = CAPTAIN_EX_RE.match(cmd)
            if m:
                await self._handle_captain(m, captain.EX, event, conn, group_id, user_id)
                return
            m = CAPTAIN_RE.match(cmd)
            if m:
                await self._handle_captain(m, captain.ORDINARY, event, conn, group_id, user_id)
                return
            if has_prefix and cmd[:len(CAPTAIN_WORD)].lower() == CAPTAIN_WORD:
                await self._reply(conn, group_id, captain.USAGE)
                return
            if cmd.lower() in BYE_CMDS:
                await self._handle_bye(event, conn, group_id, user_id)
                return
            if cmd in CONFIRM_CMDS:
                await self._handle_confirm(event, conn, group_id, user_id)
                return
            if cmd in ENABLE_CMDS or cmd in DISABLE_CMDS or cmd in STATUS_CMDS:
                await self._handle_command(cmd, event, conn, group_id, user_id)
                return

        # 2. 车牌（纯 5 位数字）
        digit_text = text.strip()
        if not PLATE_RE.match(digit_text):
            return
        if not self.state.enabled(group_id):
            return
        if self.cfg.get("plate_requires_admin", True):
            if not await self._is_privileged(conn, event, group_id):
                LOG.info("群 %s：%s 不是管理员，忽略车牌 %s", group_id, user_id, digit_text)
                return
        await self.apply_plate(conn, group_id, digit_text)

    async def _handle_captain(self, m: "re.Match[str]", table, event: Dict[str, Any],
                              conn: OneBotConnection, group_id: Any, user_id: Any) -> None:
        """``/dz``（普通任务）和 ``/dzex``（EX 任务）：两张表分开算。"""
        if self.cfg.get("captain_requires_admin", False):
            if not await self._is_privileged(conn, event, group_id):
                LOG.info("群 %s：%s 无权限执行队长规划", group_id, user_id)
                await self._reply(conn, group_id, NO_PERM_GROUP)
                return

        try:
            count = int(m.group(1).replace(",", ""))
            per_day = int(m.group(2).replace(",", ""))
            want = int(m.group(3).replace(",", ""))
        except (TypeError, ValueError):
            await self._reply(conn, group_id, captain.USAGE)
            return

        if per_day <= 0 or want < 0 or count < 0:
            await self._reply(
                conn, group_id,
                "参数不合法：当前次数和 EXP 不能为负，每天次数必须大于 0。\n" + captain.USAGE,
            )
            return

        text = captain.format_plan(table, count, per_day, want)
        r = captain.plan(table, count, per_day, want)
        if r["days"] > CAPTAIN_MAX_DAYS:
            text += "\n注意：算出来超过 10 年，确认一下参数有没有输错。"
        LOG.info(
            "群 %s：%s 查询队长规划[%s] 当前=%s 每天=%s 目标EXP=%s → 还需 %s 次 / %s 天",
            group_id, user_id, table.key, count, per_day, want, r["need"], r["days"],
        )
        await self._reply(conn, group_id, text)

    async def _handle_bye(self, event: Dict[str, Any], conn: OneBotConnection,
                          group_id: Any, user_id: Any) -> None:
        """``/bye``：先回执要确认，收到 ``/确认`` 才真的退群。"""
        if not await self._is_privileged(conn, event, group_id):
            LOG.info("群 %s：%s 无权限执行 /bye", group_id, user_id)
            await self._reply(conn, group_id, NO_PERM_GROUP)
            return

        # 只记在内存里、且有有效期（pending_ttl）：避免很久以后翻出一条 /确认 误退群
        self._pending_leave[str(group_id)] = {
            "user_id": str(user_id),
            "ts": time.time(),
        }
        name = str(self.cfg.get("bot_name") or "sana")
        LOG.info("群 %s：%s 请求移除机器人，等待 /确认", group_id, user_id)
        await self._reply(conn, group_id,
                          f"确定要移除{name}吗，确认请输入/确认{self._ttl_hint()}")

    async def _cancel_pending_by_chat(self, conn: OneBotConnection, group_id: Any,
                                      user_id: Any, cmd: str) -> None:
        """待确认期间发别的消息 = 放弃这次操作。"""
        if cmd in CONFIRM_CMDS or cmd.lower() in BYE_CMDS:
            return
        if cmd.startswith("添加群白名单"):
            return
        if CN_RE.match(cmd):   # 重新发 /添加cn，直接覆盖待确认内容
            return
        if cmd in SCHED_CLEAR_CMDS:
            return

        # 改 cn 待确认：发其他内容即作废
        if self._pending_cn.pop(self._cn_key(group_id, user_id), None) is not None:
            LOG.info("群 %s：%s 发送了其他内容，取消修改 cn", group_id, user_id)
            await self._reply(conn, group_id, CN_REPLACE_LOST)

        # 清空排表待确认：发起者发其他内容即取消
        clear_item = self._pending_clear.get(str(group_id))
        if clear_item and str(clear_item.get("user_id")) == str(user_id):
            self._pending_clear.pop(str(group_id), None)
            LOG.info("群 %s：%s 发送了其他内容，取消清空排表", group_id, user_id)
            await self._reply(conn, group_id, "已取消清除排表。")

        # 「自动申请」待确认：发起者发其他内容即取消
        if self._pending_add.pop(str(user_id), None) is not None:
            LOG.info("群 %s：%s 发送了其他内容，取消自动申请", group_id, user_id)
            await self._reply(conn, group_id, "已取消自动申请。")

        item = self._pending_leave.get(str(group_id))
        if not item:
            return
        scope = str(self.cfg.get("leave_cancel_scope") or "sender")
        if scope != "anyone" and item.get("user_id") != str(user_id):
            return
        self._pending_leave.pop(str(group_id), None)
        LOG.info("群 %s：%s 发送了其他内容，取消移除请求", group_id, user_id)
        await self._reply(conn, group_id, "已取消移除操作。")

    async def _handle_confirm(self, event: Dict[str, Any], conn: OneBotConnection,
                              group_id: Any, user_id: Any) -> None:
        """``/确认``：在「这个人有权确认的」待确认里，取最新一条分派。

        改 cn / 自动申请只认发起者本人；清空排表 / 退群要求确认者有群管理权限。
        没权限的人发 /确认 不会顺手把别人的待确认作废。
        """
        self._purge_expired_pending()
        cn_key = self._cn_key(group_id, user_id)
        gid, uid = str(group_id), str(user_id)
        cands: List[Tuple[float, str]] = []
        if cn_key in self._pending_cn:
            cands.append((float(self._pending_cn[cn_key].get("ts") or 0), "cn"))
        if uid in self._pending_add:
            cands.append((float(self._pending_add[uid].get("ts") or 0), "add"))

        group_pending = gid in self._pending_clear or gid in self._pending_leave
        privileged = group_pending and await self._is_privileged(conn, event, group_id)
        if privileged:
            if gid in self._pending_clear:
                cands.append((float(self._pending_clear[gid].get("ts") or 0), "clear"))
            if gid in self._pending_leave:
                cands.append((float(self._pending_leave[gid].get("ts") or 0), "leave"))

        if not cands:
            if group_pending:
                LOG.info("群 %s：%s 无权限执行 /确认", group_id, user_id)
                await self._reply(conn, group_id, NO_PERM_PRIV)
                return
            LOG.info("群 %s：%s 发 /确认 但没有待确认的操作", group_id, user_id)
            ttl = self._pending_ttl()
            await self._reply(
                conn, group_id,
                "没有待确认的操作{}。可以用 /bye 退群、/添加群白名单 加白、"
                "/添加cn 改 cn、/清除排表 清空排表。".format(
                    "（超过 {} 秒的确认会自动失效）".format(int(ttl)) if ttl > 0 else ""),
            )
            return

        kind = max(cands)[1]
        if kind == "cn":
            await self._commit_pending_cn(self._pending_cn.pop(cn_key),
                                          conn, group_id, user_id)
            return
        if kind == "add":
            await self._confirm_add(conn, group_id, user_id, self._pending_add[uid])
            return
        if kind == "clear":
            self._pending_clear.pop(gid, None)
            await self._do_clear_sched(conn, group_id, user_id)
            return

        # kind == "leave"
        item = self._pending_leave.pop(gid)
        name = str(self.cfg.get("bot_name") or "sana")
        await self._reply(conn, group_id, f"已确认，{name}正在退出本群。")
        resp = await conn.call(
            "set_group_leave", {"group_id": to_group_id(group_id)}
        )
        if not resp_ok(resp):
            LOG.error("群 %s：退群失败，返回：%s", group_id, resp)
            await self._reply(conn, group_id, "退群失败了（日志里有 retcode），可以稍后再试。")
            return

        LOG.info(
            "群 %s：已退出该群（发起者 %s，确认者 %s）", group_id, item.get("user_id"), user_id
        )
        self.state.remove(group_id)
        await self.state.save()

    # -- bot 管理员（只有 bot 主能增删，管理员本身不能） ------------------ #
    async def _handle_admin_add(self, raw_qq: str, conn: OneBotConnection,
                                group_id: Any, user_id: Any) -> None:
        if not self._is_owner(user_id):
            LOG.info("群 %s：%s 不是 bot 主，拒绝 /addadmin", group_id, user_id)
            await self._reply(conn, group_id, "只有 bot 主可以添加 bot 管理员。")
            return
        qq = str(int(raw_qq))
        if self._is_owner(qq):
            await self._reply(conn, group_id, "{} 本来就是 bot 主，不用再加。".format(qq))
            return
        added = self.admins.add(qq)
        if added:
            await self.admins.save()
        LOG.info("群 %s：%s %s %s 为 bot 管理员", group_id, user_id,
                 "添加" if added else "重复添加", qq)
        if added:
            await self._reply(conn, group_id,
                              "已把 {} 加为 bot 管理员（当前 {} 人）。".format(qq, self.admins.count()))
        else:
            await self._reply(conn, group_id, "{} 已经是 bot 管理员了。".format(qq))

    async def _handle_admin_del(self, raw_qq: str, conn: OneBotConnection,
                                group_id: Any, user_id: Any) -> None:
        if not self._is_owner(user_id):
            LOG.info("群 %s：%s 不是 bot 主，拒绝 /deladmin", group_id, user_id)
            await self._reply(conn, group_id, "只有 bot 主可以移除 bot 管理员。")
            return
        qq = str(int(raw_qq))
        if self._is_owner(qq):
            LOG.info("群 %s：%s 试图移除 bot 主账号 %s，已拒绝", group_id, user_id, qq)
            await self._reply(conn, group_id, "{} 是 bot 主账号，不允许移除。".format(qq))
            return
        if not self.admins.contains(qq):
            await self._reply(conn, group_id, "{} 不是 bot 管理员。".format(qq))
            return
        self.admins.remove(qq)
        await self.admins.save()
        LOG.info("群 %s：%s 把 %s 移出 bot 管理员", group_id, user_id, qq)
        tip = "，你现在已经不是管理员了" if str(user_id) == qq else ""
        await self._reply(conn, group_id,
                          "已把 {} 从 bot 管理员移除（当前 {} 人）{}。".format(
                              qq, self.admins.count(), tip))

    async def _handle_admin_list(self, conn: OneBotConnection,
                                 group_id: Any, user_id: Any) -> None:
        if not self._is_bot_admin(user_id):
            await self._reply(conn, group_id, NO_PERM_BOT)
            return
        owners = sorted(self._owner_ids())
        names = self.admins.listing()
        lines = ["bot 主：" + ("、".join(owners) if owners else "未配置")]
        lines.append("bot 管理员（{} 人）：{}".format(
            len(names), "、".join(names) if names else "无"))
        await self._reply(conn, group_id, "\n".join(lines))

    # -- 排表功能开关（/pb，bot 主 + bot 管理员） ------------------------- #
    def _sched_ready(self, group_id: Any) -> bool:
        return self.sched.is_enabled(group_id)

    async def _require_sched(self, conn: OneBotConnection, group_id: Any) -> bool:
        """排表类指令的统一前置检查：没开启就提示并返回 False。"""
        if self._sched_ready(group_id):
            return True
        await self._reply(conn, group_id, PB_DISABLED_TIP)
        return False

    async def _handle_pjsk_stats(self, m: "re.Match[str]", conn: OneBotConnection,
                                 group_id: Any, user_id: Any) -> None:
        if not self._is_bot_admin(user_id):
            await self._reply(conn, group_id, NO_PERM_BOT)
            return
        action = (m.group(1) or "").lower()
        if action in PB_ON_WORDS:
            changed = self.pjsk_stats.set_on(group_id, True, by=user_id)
            if changed:
                LOG.info("群 %s：%s 开启 PJSK 统计出图", group_id, user_id)
            text = ("已开启 PJSK 统计出图，约 10 秒后生效；发 /help 可以看指令。" if changed
                    else "本群已经开着 PJSK 统计出图了。")
        elif action in PB_OFF_WORDS:
            changed = self.pjsk_stats.set_on(group_id, False)
            if changed:
                LOG.info("群 %s：%s 关闭 PJSK 统计出图", group_id, user_id)
            text = "已关闭 PJSK 统计出图，约 10 秒后生效。" if changed else "本群没有开启 PJSK 统计出图。"
        elif not action or action in PB_STATUS_WORDS:
            text = "本群 PJSK 统计出图：{}".format(
                "开启" if self.pjsk_stats.is_on(group_id) else "关闭\n发送 /pjsk统计 on 开启")
        else:
            text = PJSK_STATS_USAGE
        await self._reply(conn, group_id, text)

    async def _handle_pb(self, m: "re.Match[str]", conn: OneBotConnection,
                         group_id: Any, user_id: Any) -> None:
        if not self._is_bot_admin(user_id):
            LOG.info("群 %s：%s 没有 bot 权限，拒绝 /pb", group_id, user_id)
            await self._reply(conn, group_id, NO_PERM_BOT)
            return

        action = (m.group(1) or "").lower()
        try:
            if not action or action in PB_STATUS_WORDS:
                info = self.sched.enabled_info(group_id)
                if info["enabled"]:
                    lines = ["本群排表功能：开启"]
                    if info["enabled_by"]:
                        lines.append("由 {} 于 {} 开启".format(
                            info["enabled_by"], fmt_ts(info["updated_at"])))
                else:
                    lines = ["本群排表功能：关闭", "发送 /pb on 开启"]
                await self._reply(conn, group_id, "\n".join(lines))
                return

            if action in PB_ON_WORDS:
                changed = self.sched.set_enabled(group_id, True, by=str(user_id))
                LOG.info("群 %s：%s %s排表功能", group_id, user_id,
                         "开启" if changed else "重复开启")
                await self._reply(
                    conn, group_id,
                    "本群排表功能已开启。" if changed else "本群排表功能已经是开启状态。",
                )
                return

            if action in PB_OFF_WORDS:
                changed = self.sched.set_enabled(group_id, False, by=str(user_id))
                LOG.info("群 %s：%s %s排表功能", group_id, user_id,
                         "关闭" if changed else "重复关闭")
                await self._reply(
                    conn, group_id,
                    "本群排表功能已关闭（已有排表数据保留）。" if changed
                    else "本群排表功能本来就是关闭的。",
                )
                return

            await self._reply(conn, group_id, PB_USAGE)
        except SchedError as exc:
            LOG.warning("群 %s：/pb 操作失败：%s", group_id, exc)
            await self._reply(conn, group_id, "操作失败：{}".format(exc))
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：/pb 处理出错", group_id)
            await self._reply(conn, group_id, "排表库读写出错，请稍后再试。")

    # -- CN 名册（/添加cn；代他人设置需群主/管理员/bot 侧） -------------- #
    @staticmethod
    def _cn_key(group_id: Any, user_id: Any) -> str:
        return "{}:{}".format(group_id, user_id)

    @staticmethod
    def _parse_cn_args(rest: str) -> Tuple[str, Optional[str]]:
        """把「添加cn」后面的内容拆成 (cn, 目标QQ)。

        CN 本身允许带空格，只有末尾整段是 5~12 位纯数字时才当成代添加的 QQ。
        """
        text = (rest or "").strip()
        if not text:
            return "", None
        head, _, tail = text.rpartition(" ")
        if head and tail.isdigit() and 5 <= len(tail) <= 12:
            return head.strip(), tail
        return text, None

    def _check_cn_free(self, group_id: Any, cn: str, qq: str) -> None:
        owner = self.sched.find_by_cn(group_id, cn)
        if owner and str(owner["qq"]) != str(qq):
            raise SchedError("cn「{}」已被 {} 占用，换一个".format(cn, owner["qq"]))

    async def _handle_cn(self, rest: str, event: Dict[str, Any], conn: OneBotConnection,
                         group_id: Any, user_id: Any,
                         at_qq: Optional[str] = None) -> None:
        if not await self._require_sched(conn, group_id):
            return

        cn, target = self._parse_cn_args(rest)
        cn = cn.strip()
        if not target and at_qq:
            target = at_qq               # 用 @某人 代替 QQ 号
        me = str(user_id)
        if target and str(target) == me:      # 写了自己的 QQ，等价于给自己设
            target = None
        for_other = bool(target)

        if not cn:
            await self._reply(conn, group_id, CN_USAGE)
            return
        if for_other and not await self._is_privileged(conn, event, group_id):
            LOG.info("群 %s：%s 无权限代 %s 设置 cn", group_id, user_id, target)
            await self._reply(conn, group_id, "只有群主、群管理员、bot 主或 bot 管理员可以代别人设置 cn。")
            return

        try:
            if for_other:
                await self._set_cn_for_other(conn, group_id, user_id, str(target), cn)
            else:
                await self._set_cn_self(conn, group_id, user_id, cn)
        except SchedError as exc:
            LOG.info("群 %s：%s 设置 cn 失败：%s", group_id, user_id, exc)
            await self._reply(conn, group_id, str(exc))
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：设置 cn 出错", group_id)
            await self._reply(conn, group_id, "排表库读写出错，请稍后再试。")

    async def _set_cn_self(self, conn: OneBotConnection, group_id: Any,
                           user_id: Any, cn: str) -> None:
        me = str(user_id)
        old = self.sched.get_member(group_id, me)
        if old and old["cn"] == cn:
            await self._reply(conn, group_id, "你的 cn 已经是 {} 了。".format(cn))
            return
        if old:
            # 已经设置过：先占位等 /确认，避免误覆盖
            self._check_cn_free(group_id, cn, me)
            self._pending_cn[self._cn_key(group_id, me)] = {
                "qq": me, "cn": cn, "old": old["cn"], "ts": time.time(),
            }
            LOG.info("群 %s：%s 想改 cn %s → %s，等待 /确认",
                     group_id, user_id, old["cn"], cn)
            await self._reply(conn, group_id, CN_ALREADY_TIP)
            return
        res = self.sched.set_member(group_id, me, cn, actor=me)
        LOG.info("群 %s：%s 设置 cn = %s", group_id, user_id, cn)
        await self._reply(conn, group_id,
                          "已把你的 cn 设为 {}。".format(res["member"]["cn"]))

    async def _set_cn_for_other(self, conn: OneBotConnection, group_id: Any,
                                user_id: Any, target: str, cn: str) -> None:
        old = self.sched.get_member(group_id, target)
        self.sched.set_member(group_id, target, cn, actor=user_id)
        LOG.info("群 %s：%s 代 %s 设置 cn = %s", group_id, user_id, target, cn)
        if old and old["cn"] != cn:
            await self._reply(conn, group_id, "已把 {} 的 cn 从 {} 改成 {}。".format(
                target, old["cn"], cn))
        else:
            await self._reply(conn, group_id,
                              "已把 {} 的 cn 设为 {}。".format(target, cn))

    async def _commit_pending_cn(self, item: Dict[str, Any], conn: OneBotConnection,
                                 group_id: Any, user_id: Any) -> None:
        try:
            self._check_cn_free(group_id, item["cn"], item["qq"])
            res = self.sched.set_member(group_id, item["qq"], item["cn"], actor=user_id)
        except SchedError as exc:
            LOG.info("群 %s：%s 确认改 cn 失败：%s", group_id, user_id, exc)
            await self._reply(conn, group_id, "替换失败：{}".format(exc))
            return
        LOG.info("群 %s：%s 确认把 cn %s → %s",
                 group_id, user_id, item.get("old"), item["cn"])
        await self._reply(conn, group_id, "已把 cn 从 {} 换成 {}。".format(
            item.get("old") or "-", res["member"]["cn"]))

    # -- cn 名册导出（/cnlist，等级 ≥1） ---------------------------------- #
    def _export_dir(self) -> Path:
        raw = str(self.cfg.get("sched_export_dir") or "exports")
        directory = Path(raw)
        if not directory.is_absolute():
            directory = BASE_DIR / directory
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _prune_exports(self, directory: Path) -> None:
        """清掉过期的导出文件，避免服务器磁盘被 xlsx 堆满。"""
        keep = float(self.cfg.get("sched_export_keep_hours") or 24) * 3600
        deadline = time.time() - keep
        for old in list(directory.glob("*.xlsx")) + list(directory.glob("*.png")):
            try:
                if old.stat().st_mtime < deadline:
                    old.unlink()
            except OSError:
                pass

    async def _send_file(self, conn: OneBotConnection, group_id: Any,
                         path: Path, name: str) -> str:
        """发群文件，返回成功的上传方式（base64 / path），全失败返回空串。

        LLBot 跑在容器里，看不到宿主机路径，所以先试 base64；
        万一实现不支持 base64，再退回绝对路径。
        """
        gid = to_group_id(group_id)
        payload_b64 = await file_b64(path)
        for mode, value in (("base64", payload_b64), ("path", str(path))):
            try:
                resp = await conn.call(
                    "upload_group_file",
                    {"group_id": gid, "file": value, "name": name},
                    timeout=60,
                )
            except Exception as exc:  # noqa: BLE001
                LOG.warning("群 %s：上传群文件异常（%s）：%s", group_id, mode, exc)
                continue
            if resp_ok(resp):
                LOG.info("群 %s：%s 上传成功（%s）", group_id, name, mode)
                return mode
            LOG.warning("群 %s：上传群文件失败（%s），返回：%s", group_id, mode, resp)
        return ""

    @staticmethod
    def _cnlist_text(members: Any, reason: str) -> str:
        lines = [reason]
        for i, m in enumerate(members[:60], 1):
            lines.append("{}. {} - {}".format(i, m["cn"], m["qq"]))
        if len(members) > 60:
            lines.append("…… 还有 {} 人".format(len(members) - 60))
        return "\n".join(lines)

    async def _handle_cnlist(self, conn: OneBotConnection, group_id: Any,
                             user_id: Any) -> None:
        if not self._is_bot_admin(user_id):
            LOG.info("群 %s：%s 等级不足，拒绝 /cnlist", group_id, user_id)
            await self._reply(conn, group_id, NO_PERM_BOT)
            return
        if not await self._require_sched(conn, group_id):
            return

        members = self.sched.list_members(group_id)
        if not members:
            await self._reply(conn, group_id,
                              "本群 cn 名册还是空的，先让大家发 /添加cn <cn>。")
            return

        rows = [
            [i, str(m["qq"]), m["cn"]]
            for i, m in enumerate(members, 1)
        ]
        name = "cn名册_{}_{}.xlsx".format(group_id, time.strftime("%m%d-%H%M"))
        try:
            directory = self._export_dir()
            self._prune_exports(directory)
            path = await offload(
                write_table,
                directory / name,
                CNLIST_HEADERS,
                rows,
                sheet_name="cn名册",
                widths=[8, 18, 24],
                title=str(group_id),      # 第一行放群号，方便认出这是哪个群的表
            )
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：生成 cn 名册失败", group_id)
            await self._reply(conn, group_id, "生成 Excel 失败了，日志里有详情。")
            return

        mode = await self._send_file(conn, group_id, path, name)
        LOG.info("群 %s：%s 导出 cn 名册 %d 人（%s）", group_id, user_id, len(rows),
                 mode or "文件发送失败")
        if mode:
            await self._reply(conn, group_id,
                              "已导出 {} 人的 cn 名册。".format(len(rows)))
            return
        await self._reply(conn, group_id,
                          self._cnlist_text(members, "群文件发送失败，先给你文字版（共 {} 人）："
                                            .format(len(members))))

    # -- 创建排表 / 表格回传导入 ------------------------------------------ #
    @staticmethod
    def _slot_label(hour: int) -> str:
        """14 → 14:00-15:00；23 → 23:00-24:00。"""
        return "{:02d}:00-{:02d}:00".format(hour, hour + 1)

    @staticmethod
    def _parse_md(text: str) -> Optional[Tuple[int, int]]:
        """``11/25`` → (11, 25)。月份日期的合法性按闰年校验。"""
        m = re.fullmatch(r"(\d{1,2})/(\d{1,2})", str(text or "").strip())
        if not m:
            return None
        month, day = int(m.group(1)), int(m.group(2))
        try:
            date(2000, month, day)       # 2000 是闰年，2/29 也能过
        except ValueError:
            return None
        return month, day

    @staticmethod
    def _date_from_md(year: int, md: Tuple[int, int]) -> Optional[date]:
        """按 月/日 取某年（或之后第一个存在该日期的年份，照顾 2/29）。"""
        for candidate_year in range(year, year + 5):
            try:
                return date(candidate_year, md[0], md[1])
            except ValueError:
                continue
        return None

    def _resolve_dates(self, raw_a: str, raw_b: str,
                       today: Optional[date] = None) -> Tuple[Optional[date], Optional[date]]:
        """把两个日期参数解析成具体日期，只写月日时自动补年份。

        规则：
        - 写全了 年/月/日 就按写的来（两个参数可以混用）；
        - 只写 月/日 用今年；算出来的开始日期已经过去一个多月（1 月里写 12/28 这种）
          就顺延到明年；
        - 结束日期早于开始日期时自动跨年（12/28 → 01/03）。
        """
        today = today or date.today()
        a_full, b_full = self._parse_ymd(raw_a), self._parse_ymd(raw_b)
        a_md, b_md = self._parse_md(raw_a), self._parse_md(raw_b)

        if a_full:
            d0 = a_full
        elif a_md:
            base_year = (b_full or today).year
            d0 = self._date_from_md(base_year, a_md)
            if d0 is None:
                return None, None
            if d0 < today - timedelta(days=30):
                d0 = self._date_from_md(d0.year + 1, a_md) or d0
        else:
            return None, None

        if b_full:
            d1 = b_full
        elif b_md:
            d1 = self._date_from_md(d0.year, b_md)
            if d1 is None:
                return None, None
            if d1 < d0:                   # 跨年
                d1 = self._date_from_md(d0.year + 1, b_md) or d1
        else:
            return None, None
        return d0, d1

    @staticmethod
    def _parse_ymd(text: str) -> Optional[date]:
        m = re.fullmatch(r"(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})", str(text or "").strip())
        if not m:
            return None
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    @staticmethod
    def _ts_at(day: date, hour: int) -> int:
        """当天的 hour 点（hour 允许 24，表示次日 0 点）。"""
        base = datetime.combine(day, datetime.min.time())
        return int((base + timedelta(hours=hour)).timestamp())

    def _day_span(self, kind: str, day: date, d0: date, d1: date) -> Tuple[int, int]:
        """某一天要排的小时区间 [起, 止)。

        首日从活动开始时间排到 24:00，中间日整天 0:00-24:00，
        末日从 0:00 排到活动结束时间。只有一天时按「首日=末日」处理。
        """
        first_h, last_h = SCHED_KIND_HOURS.get(kind, (14, 20))
        if d0 == d1:
            return first_h, (last_h if last_h > first_h else 24)
        if day == d0:
            return first_h, 24
        if day == d1:
            return 0, last_h
        return 0, 24

    async def _build_sched_template(self, ev: Dict[str, Any], group_id: Any) -> Path:
        """按活动类型生成「每天一个 sheet」的空白模板：首日半段、中间整天、末日半段。

        查库在主线程做，写 xlsx 丢到工作线程。
        """
        kind = str(ev.get("kind") or "普活")
        day0, day1 = self._event_days(ev)

        rests = self.sched.list_rest(int(ev["id"])) if ev.get("id") else []
        sheets: List[SheetSpec] = []
        day = day0
        while day <= day1:
            begin_h, end_h = self._day_span(kind, day, day0, day1)
            rows = []
            for i, hour in enumerate(range(begin_h, end_h)):
                date_cell = ("{}/{}/{}\n{}".format(day.year, day.month, day.day,
                                                   SCHED_WEEKDAYS[day.weekday()])
                             if i == 0 else "")
                rows.append([date_cell, self._slot_label(hour), "", "", "", "", ""])
            sheets.append(SheetSpec(
                name="{}-{} {}".format(day.month, day.day, SCHED_WEEKDAYS[day.weekday()]),
                headers=SCHED_HEADERS, rows=rows, widths=SCHED_WIDTHS,
                title=str(group_id), merge_first_col=True,
                merges=self._rest_merges(rests, day, begin_h, end_h),
            ))
            day += timedelta(days=1)

        # 磁盘上带 event id，避免同群多期互相覆盖；发到群里的名字由 _template_filename 给
        name = "{}_{}_{}.xlsx".format(SCHED_TEMPLATE_TAG, group_id, ev.get("id"))
        return await offload(write_book, self._export_dir() / name, sheets)

    def _rest_merges(self, rests: List[Dict[str, Any]], day: date,
                     begin_h: int, end_h: int) -> List[Tuple[str, str]]:
        """把落在这一天的 auto 休息段换算成行号，返回 [("B3:G5", "auto")]。"""
        day_start = self._ts_at(day, 0)
        day_end = self._ts_at(day + timedelta(days=1), 0)
        merges: List[Tuple[str, str]] = []
        for block in rests:
            s0 = max(int(block["start_ts"]), day_start)
            s1 = min(int(block["end_ts"]), day_end)
            if s0 >= s1:
                continue
            lo = max((s0 - day_start) // 3600, begin_h)
            hi = min((s1 - day_start + 3599) // 3600, end_h)   # 向上取整到整点
            if lo >= hi:
                continue
            first = 3 + (lo - begin_h)            # 第 1 行群号、第 2 行表头
            last = 3 + (hi - begin_h) - 1
            merges.append((f"B{first}:G{last}", "auto"))
        return merges

    def _find_same_event(self, group_id: Any, kind: str,
                         d0: date, d1: date) -> Optional[Dict[str, Any]]:
        """本群同类型、同起止日期的那期排表（不看名字，方便覆盖与兼容老数据）。"""
        for cand in self.sched.list_events(group_id, limit=30):
            c0, c1 = self._event_days(cand)
            if c0 == d0 and c1 == d1 and str(cand.get("kind") or "") == kind:
                return cand
        return None

    @staticmethod
    def _template_filename(group_id: Any) -> str:
        """发给群里的模板文件名：排表_群号.xlsx（简洁）。"""
        return "{}_{}.xlsx".format(SCHED_TEMPLATE_TAG, group_id)

    async def _handle_create_sched(self, m: "re.Match[str]", event: Dict[str, Any],
                                   conn: OneBotConnection, group_id: Any, user_id: Any) -> None:
        if not await self._is_privileged(conn, event, group_id):
            LOG.info("群 %s：%s 无权限创建排表", group_id, user_id)
            await self._reply(conn, group_id, NO_PERM_PRIV)
            return
        if not await self._require_sched(conn, group_id):
            return

        raw_kind = m.group(1)
        kind = SCHED_KINDS.get(raw_kind.lower()) or SCHED_KINDS.get(raw_kind)
        if not kind:
            await self._reply(conn, group_id, "活动类型只支持 普活 和 wl。\n" + SCHED_USAGE)
            return
        d0, d1 = self._resolve_dates(m.group(2), m.group(3))
        if not d0 or not d1:
            await self._reply(conn, group_id,
                              "日期要写成 月/日 或 年/月/日，例如 11/25。\n" + SCHED_USAGE)
            return
        if d1 < d0:
            await self._reply(conn, group_id, "结束日期不能早于开始日期。")
            return
        days = (d1 - d0).days + 1
        if days > SCHED_MAX_DAYS:
            await self._reply(conn, group_id,
                              "一次最多排 {} 天，这次是 {} 天。".format(SCHED_MAX_DAYS, days))
            return

        span = (d0.strftime("%Y/%m/%d") if d0 == d1
                else "{}~{}".format(d0.strftime("%Y/%m/%d"), d1.strftime("%Y/%m/%d")))
        name = "{} {}".format(kind, span)
        first_h, _ = SCHED_KIND_HOURS.get(kind, (14, 20))
        _, last_h = self._day_span(kind, d1, d0, d1)
        start_ts = self._ts_at(d0, first_h)
        end_ts = self._ts_at(d1, last_h)
        try:
            existing = self._find_same_event(group_id, kind, d0, d1)
            if existing:
                event_id = int(existing["id"])
                fields = {"start_ts": start_ts, "end_ts": end_ts, "kind": kind}
                if str(existing.get("name") or "") != name:
                    fields["name"] = name        # 顺手把老格式的名字归一
                try:
                    self.sched.update_event(event_id, **fields)
                except SchedError:               # 名字撞了就只更新时间
                    self.sched.update_event(event_id, start_ts=start_ts, end_ts=end_ts, kind=kind)
            else:
                event_id = self.sched.create_event(group_id, name, start_ts, end_ts,
                                                   kind=kind, created_by=str(user_id))
        except SchedError as exc:
            await self._reply(conn, group_id, str(exc))
            return

        ev = self.sched.get_event(event_id)
        try:
            path = await self._build_sched_template(ev, group_id)
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：生成排表模板失败", group_id)
            await self._reply(conn, group_id, "模板生成失败了，日志里有详情。")
            return

        mode = await self._send_file(conn, group_id, path,
                                     self._template_filename(group_id))
        if not mode:
            await self._reply(conn, group_id, "模板生成好了但群文件发不出去，日志里有 retcode。")
            return

        LOG.info("群 %s：%s %s排表 %s~%s（%d 天，event=%s，文件=%s）", group_id, user_id,
                 "覆盖" if existing else "创建", d0, d1, days, event_id, mode)
        head = "这期已有排表，这次按覆盖处理。\n" if existing else ""
        await self._reply(
            conn, group_id,
            head + "{}排表模板已发出：{}~{}，共 {} 天。\n"
            "将填完后的表格发送到群里即可将对应信息上传至数据库。（cn必须和数据库内一致）".format(
                kind, d0.strftime("%Y/%m/%d"), d1.strftime("%Y/%m/%d"), days),
        )

    async def _handle_auto(self, m: "re.Match[str]", event: Dict[str, Any],
                          conn: OneBotConnection, group_id: Any, user_id: Any) -> None:
        """``/auto 11/25 20 3h``：把一段时间设成休息，模板里合并成灰色 auto。"""
        if not await self._is_privileged(conn, event, group_id):
            LOG.info("群 %s：%s 无权限设置 auto", group_id, user_id)
            await self._reply(conn, group_id, NO_PERM_PRIV)
            return
        if not await self._require_sched(conn, group_id):
            return

        month, day = int(m.group(1)), int(m.group(2))
        hour, hours = int(m.group(3)), int(m.group(4))
        if not (0 <= hour <= 23) or not (1 <= hours <= 24):
            await self._reply(conn, group_id, AUTO_USAGE)
            return

        ev, target = self._find_event_for_date(group_id, month, day)
        if not ev or not target:
            await self._reply(conn, group_id,
                              "本群没有 {}/{} 这天的排表，先 /创建排表。".format(month, day))
            return
        kind = str(ev.get("kind") or "普活")
        d0, d1 = self._event_days(ev)
        begin_h, end_h = self._day_span(kind, target, d0, d1)
        if not (begin_h <= hour < end_h):
            await self._reply(
                conn, group_id,
                "{}/{} 的排表范围是 {:02d}:00-{:02d}:00，{} 点不在里面。".format(
                    month, day, begin_h, end_h, hour))
            return

        start_ts = self._ts_at(target, hour)
        end_ts = start_ts + hours * 3600
        if end_ts > int(ev["end_ts"]):
            await self._reply(conn, group_id, "这个 auto 超出活动结束时间了（活动 {} 结束）。".format(
                fmt_ts(ev["end_ts"])))
            return

        try:
            self.sched.add_rest(int(ev["id"]), start_ts, end_ts, by=str(user_id))
        except SchedError as exc:
            await self._reply(conn, group_id, str(exc))
            return
        dropped = self.sched.drop_slots_in_range(int(ev["id"]), start_ts, end_ts,
                                                 actor=str(user_id))
        LOG.info("群 %s：%s 设 auto %s~%s（%dh，清掉 %d 个班次）", group_id, user_id,
                 fmt_ts(start_ts), fmt_ts(end_ts), hours, dropped)

        try:
            path = await self._build_sched_template(ev, group_id)
            mode = await self._send_file(conn, group_id, path,
                                         self._template_filename(group_id))
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：重新生成 auto 后的模板失败", group_id)
            await self._reply(conn, group_id, "auto 记下了，但重新生成表格失败，日志里有详情。")
            return

        text = "{} 已设为 auto（{} 小时）。".format(fmt_span(start_ts, end_ts), hours)
        if dropped:
            text += "\n清掉了这期间已经排的 {} 个班次。".format(dropped)
        text += "\n表格已更新重发。" if mode else "\n但表格没发出去，日志里有 retcode。"
        await self._reply(conn, group_id, text)

    async def _handle_clear_sched(self, event: Dict[str, Any], conn: OneBotConnection,
                                  group_id: Any, user_id: Any) -> None:
        if not await self._is_privileged(conn, event, group_id):
            LOG.info("群 %s：%s 无权限清空排表", group_id, user_id)
            await self._reply(conn, group_id, NO_PERM_PRIV)
            return
        if not await self._require_sched(conn, group_id):
            return

        events = self.sched.list_events(group_id)
        if not events:
            await self._reply(conn, group_id, "本群还没有排表，没东西可清。")
            return
        slots = sum(len(self.sched.list_slots(int(ev["id"]), with_assignees=False))
                    for ev in events)
        self._pending_clear[str(group_id)] = {"user_id": str(user_id), "ts": time.time()}
        LOG.info("群 %s：%s 请求清空排表（%d 期 / %d 班次），等待 /确认",
                 group_id, user_id, len(events), slots)
        await self._reply(
            conn, group_id,
            "确定清除本群所有排表吗？共 {} 期 / {} 个班次，cn 名册会保留。\n"
            "回复 /确认 执行{}，发其他内容取消。".format(len(events), slots, self._ttl_hint()),
        )

    async def _do_clear_sched(self, conn: OneBotConnection,
                              group_id: Any, user_id: Any) -> None:
        result = self.sched.clear_group(group_id, actor=str(user_id))
        LOG.info("群 %s：%s 清空排表 %s", group_id, user_id, result)
        await self._reply(
            conn, group_id,
            "已清除本群排表：{} 期 / {} 个班次 / {} 条排班。\n"
            "cn 名册还在，可以直接重新 /创建排表。".format(
                result["events"], result["slots"], result["assignments"]),
        )

    # -- 推时（/推时：本人本期一共排了多少小时） -------------------------- #
    @staticmethod
    def _fmt_hours(value: float) -> str:
        return str(int(value)) if abs(value - int(value)) < 1e-6 else ("%.1f" % value)

    async def _handle_push_time(self, conn: OneBotConnection, group_id: Any,
                                user_id: Any) -> None:
        if not await self._require_sched(conn, group_id):
            return
        member = self.sched.get_member(group_id, user_id)
        if not member:
            await self._reply(conn, group_id, "你还没设置 cn，先发 /添加cn <你的昵称>。")
            return
        cn, qq = str(member["cn"]), str(member["qq"])

        ev = self.active_or_next(group_id)
        if not ev:
            await self._reply(conn, group_id, "本群还没有排表，先 /创建排表。")
            return

        total = 0.0
        by_day: Dict[date, float] = {}
        by_role: Dict[str, float] = {}
        for slot in self.sched.list_slots(int(ev["id"])):
            mine = [p for p in slot["assignees"]
                    if str(p["qq"]) == qq and p["status"] != "leave"]
            if not mine:
                continue
            hours = (int(slot["end_ts"]) - int(slot["start_ts"])) / 3600
            day = datetime.fromtimestamp(int(slot["start_ts"])).date()
            total += hours
            by_day[day] = by_day.get(day, 0.0) + hours
            for person in mine:          # 同一时段身兼两职也只算一次时长
                by_role[person["role"]] = by_role.get(person["role"], 0.0) + hours

        title = "「{}」".format(ev.get("name") or "")
        if total <= 0:
            await self._reply(conn, group_id, "{} 在{}里还没有排班。".format(cn, title))
            return

        lines = ["{} 在{}共 {} 小时的班。".format(cn, title, self._fmt_hours(total))]
        if by_day:
            lines.append("按天：" + "、".join(
                "{}/{} {}小时".format(d.month, d.day, self._fmt_hours(h))
                for d, h in sorted(by_day.items())))
        if by_role:
            lines.append("按角色：" + "、".join(
                "{} {}小时".format(role, self._fmt_hours(h))
                for role, h in sorted(by_role.items(), key=lambda x: -x[1])))
        LOG.info("群 %s：%s 查推时 %s 小时（%d 天）", group_id, user_id,
                 self._fmt_hours(total), len(by_day))
        await self._reply(conn, group_id, "\n".join(lines))

    # -- 换人（/替换 11/25 20 cn1 cn2 [3h]） ------------------------------ #
    @staticmethod
    def _parse_replace_args(rest: str) -> Optional[Tuple[str, int, str, str, int]]:
        """拆成 (日期, 小时, 替换人, 被替换人, 时长)。cn1 不能带空格，cn2 可以。"""
        tokens = str(rest or "").split()
        if not tokens:
            return None
        hours = 1
        m = HOURS_SUFFIX_RE.match(tokens[-1])
        if m and len(tokens) > 4:
            hours = int(m.group(1))
            tokens.pop()
        if len(tokens) < 4:
            return None
        if not re.fullmatch(r"\d{1,2}", tokens[1]):
            return None
        return tokens[0], int(tokens[1]), tokens[2], " ".join(tokens[3:]), hours

    async def _handle_replace(self, rest: str, event: Dict[str, Any],
                              conn: OneBotConnection, group_id: Any, user_id: Any) -> None:
        if not await self._is_privileged(conn, event, group_id):
            await self._reply(conn, group_id,
                              NO_PERM_PRIV)
            return
        if not await self._require_sched(conn, group_id):
            return

        parsed = self._parse_replace_args(rest)
        if not parsed:
            await self._reply(conn, group_id, REPLACE_USAGE)
            return
        date_s, hour, incoming_cn, leaving_cn, hours = parsed
        if not (0 <= hour <= 23) or not (1 <= hours <= 24):
            await self._reply(conn, group_id, REPLACE_USAGE)
            return

        full = self._parse_ymd(date_s)
        md = self._parse_md(date_s)
        if full is None and md is None:
            await self._reply(conn, group_id,
                              "日期写 月/日 或 年/月/日，例如 11/25。\n" + REPLACE_USAGE)
            return
        ev, target = self._find_event_for_date(
            group_id, md[0] if md else 0, md[1] if md else 0, full=full)
        if not ev or not target:
            await self._reply(conn, group_id,
                              "本群没有 {} 这天的排表，先 /创建排表。".format(date_s))
            return

        incoming = (self.sched.find_by_cn(group_id, incoming_cn)
                    or self.sched.resolve_member(group_id, incoming_cn))
        if not incoming:
            await self._reply(conn, group_id,
                              "名册里没有 cn「{}」，先让大家 /添加cn。".format(incoming_cn))
            return
        leaving = (self.sched.find_by_cn(group_id, leaving_cn)
                   or self.sched.resolve_member(group_id, leaving_cn))
        if not leaving:
            await self._reply(conn, group_id,
                              "名册里没有 cn「{}」，先让大家 /添加cn。".format(leaving_cn))
            return
        if str(incoming["qq"]) == str(leaving["qq"]):
            await self._reply(conn, group_id, "替换人和被替换人是同一个，不用换。")
            return

        lines: List[str] = []
        done = 0
        for i in range(hours):
            start_ts = self._ts_at(target, hour + i)
            day = datetime.fromtimestamp(start_ts).date()
            label = "{}/{} {}".format(day.month, day.day,
                                      self._slot_label(datetime.fromtimestamp(start_ts).hour))
            slot = self.sched.find_slot_at(group_id, start_ts)
            if not slot:
                lines.append("· {} 没有排班".format(label))
                continue
            person = next((p for p in slot["assignees"]
                           if str(p["qq"]) == str(leaving["qq"]) and p["status"] != "leave"),
                          None)
            if not person:
                lines.append("· {} 上没有 {}".format(label, leaving["cn"]))
                continue
            if any(str(p["qq"]) == str(incoming["qq"]) for p in slot["assignees"]):
                lines.append("· {} 里已经有 {} 了".format(label, incoming["cn"]))
                continue
            try:
                self.sched.replace_person(slot["id"], leaving["qq"], incoming["qq"],
                                          cn=str(incoming["cn"]), actor=str(user_id))
            except SchedError as exc:
                lines.append("· {} 替换失败：{}".format(label, exc))
                continue
            done += 1
            lines.append("· {} {}：{} → {}".format(label, person["role"],
                                                  leaving["cn"], incoming["cn"]))

        LOG.info("群 %s：%s 用 %s 替换 %s（%s %s点起 %d 小时，成功 %d 段）", group_id, user_id,
                 incoming["cn"], leaving["cn"], target, hour, hours, done)
        if not done:
            text = "没能替换（{} {}:00 起 {} 小时）：\n".format(target, hour, hours)
            text += "\n".join(lines[:12])
            await self._reply(conn, group_id, text)
            return
        head = "已把 {} {}:00 起 {} 个小时的 {} 换成 {}。".format(
            target.strftime("%m/%d"), "{:02d}".format(hour), hours, leaving["cn"], incoming["cn"])
        await self._reply(conn, group_id, head + "\n" + "\n".join(lines[:12]))

    # -- 换日自动发当日班表 ----------------------------------------------- #
    def _today_slots(self, ev: Dict[str, Any], day: date) -> List[Dict[str, Any]]:
        """某天有人的班次（用来判断这天值不值得发）。"""
        slots = self.sched.list_slots(int(ev["id"]),
                                      since=self._ts_at(day, 0),
                                      until=self._ts_at(day, 0) + 86399)
        return [s for s in slots
                if any(p["status"] != "leave" for p in s["assignees"])]

    def _event_on(self, group_id: Any, day: date) -> Optional[Dict[str, Any]]:
        """这一天落在哪一期活动里。"""
        for ev in self._import_candidates(group_id, ""):
            d0, d1 = self._event_days(ev)
            if d0 <= day <= d1:
                return ev
        return None

    async def run_daily(self, today: Optional[date] = None,
                        conn: Optional[OneBotConnection] = None) -> int:
        """换日时给开了排表的群发一张当日班表；返回发了几个群。"""
        today = today or date.today()
        if self._daily_date is None:
            self._daily_date = today          # 刚启动不补发
            return 0
        if today <= self._daily_date:
            return 0

        if conn is None:
            conn = self.hub.pick("") if self.hub else None
        if conn is None:
            return 0                          # 没连上就不记日期，下一分钟重试，不会漏发当天
        self._daily_date = today

        sent = 0
        for group_id in self.sched.enabled_groups():
            ev = self._event_on(group_id, today)
            if not ev:
                continue
            if not self._today_slots(ev, today):
                LOG.info("群 %s：%s 没有排班，跳过当日班表", group_id, today)
                continue
            try:
                table = self._day_table(ev, today, "", "", group_id)
                png = self._export_dir() / "日报_{}_{}.png".format(
                    group_id, today.strftime("%m%d"))
                await offload(render_day, png, table, now=self._now_hour(today))
                resp = await conn.call("send_group_msg", {
                    "group_id": to_group_id(group_id),
                    "message": [{"type": "image", "data": {"file": await file_b64(png)}}],
                }, timeout=60)
                if not resp_ok(resp):
                    LOG.error("群 %s：发当日班表失败：%s", group_id, resp)
                    continue
                sent += 1
                LOG.info("群 %s：已发 %s 的当日班表", group_id, today)
            except Exception:  # noqa: BLE001
                LOG.exception("群 %s：发当日班表失败", group_id)
        self._prune_exports(self._export_dir())
        return sent

    # -- 中二多服务器：默认服务器 + 各服绑定 ----------------------------- #
    async def _handle_chu_server(self, arg: str, conn: OneBotConnection, group_id: Any,
                                 user_id: Any) -> None:
        arg = arg.strip().lower()
        if not arg:
            cur = self.server_binds.get_server(user_id)
            await self._reply(conn, group_id,
                              "当前默认服务器：{}\n用法：/chu server rin|lx\n"
                              "  rin = rinNET（/rin bind 绑 20 位卡号）\n"
                              "  lx  = 落雪（/lx bind 绑 15 位好友码）"
                              .format(CHU_SERVER_NAMES.get(cur, "未设置")))
            return
        if arg not in CHU_SERVERS:
            await self._reply(conn, group_id, "服务器只能是 rin 或 lx。")
            return
        self.server_binds.set_server(user_id, arg)
        tip = "默认服务器已设为 {}。".format(CHU_SERVER_NAMES[arg])
        if arg == "rin" and not self.server_binds.get_rin(user_id):
            tip += "\n你还没绑定，发 /rin bind <你的20位卡号> 绑定。"
        elif arg == "lx" and not self.server_binds.get_lx(user_id):
            tip += "\n你还没绑定，发 /lx bind <你的15位好友码> 绑定。"
        await self._reply(conn, group_id, tip)

    async def _handle_chutheme(self, arg: str, conn: OneBotConnection, group_id: Any,
                               user_id: Any) -> None:
        raw = arg.strip()
        lines = [f"  {tid:<7} · {name}" for tid, (name, _desc) in THEMES.items()]
        usage = "\n".join(lines) + "\n用法：/chutheme <主题名>，支持英文或中文，如 /chutheme 冰晶"
        if not raw:
            cur = self.server_binds.get_theme(user_id)
            cur_name = THEMES.get(cur, (cur, ""))[0]
            await self._reply(conn, group_id, f"当前 B50 主题：{cur_name}（{cur}）\n可选主题：\n{usage}")
            return
        tid = resolve_theme(raw)
        if not tid or tid not in THEMES:
            await self._reply(conn, group_id, f"没有找到主题「{raw}」。\n可选主题：\n{usage}")
            return
        self.server_binds.set_theme(user_id, tid)
        name = THEMES[tid][0]
        await self._reply(conn, group_id, f"B50 主题已切换为 {name}（{tid}），下次 /chub50 生效。")

    async def _handle_rinbind(self, arg: str, event: Dict[str, Any], conn: OneBotConnection,
                              group_id: Any, user_id: Any, self_id: str) -> None:
        if not self.cfg.get("rin_enabled", True):
            await self._reply(conn, group_id, "rinNET 查分功能没开。")
            return
        arg = arg.strip()
        if not arg:
            cur = self.server_binds.get_rin(user_id)
            head = ("已绑定 rinNET（内部 ID {}）。\n".format(cur) if cur else "还没绑定 rinNET。\n")
            await self._reply(conn, group_id, head + "用法：/rin bind <你的20位卡号>\n      /rin bind 解绑")
            return
        if arg.lower() in CHU_UNBIND_WORDS:
            if self.server_binds.unbind(user_id, "rin"):
                await self._reply(conn, group_id, "已解绑 rinNET。")
            else:
                await self._reply(conn, group_id, "本来就没绑定 rinNET。")
            return
        if not RIN_CARD_RE.match(arg):
            await self._reply(conn, group_id, "卡号格式不对，应为 20 位数字（portal 上的卡号）。")
            return
        # 先撤回再查：不管绑没绑成，卡号都不该留在群里
        tail = ("（卡号消息已撤回）" if await self._recall_card(event, conn, group_id, self_id)
                else "\n⚠️ 请手动撤回你刚发的卡号消息。")
        try:            # 联网查询可能要等十几秒，不占用出图的单线程池
            ext_id = await asyncio.to_thread(self.rin.lookup_extid, arg)
        except RinError as exc:
            await self._reply(conn, group_id, str(exc) + tail)
            return
        except Exception:  # noqa: BLE001
            LOG.exception("rinbind aimedb 查询失败")
            await self._reply(conn, group_id, "绑定失败（连不上 rinNET），稍后再试。" + tail)
            return
        self.server_binds.set_rin(user_id, ext_id)
        if not self.server_binds.get_server(user_id):
            self.server_binds.set_server(user_id, "rin")
        LOG.info("群 %s：%s 绑定 rinNET extId=%s", group_id, user_id, ext_id)
        await self._reply(conn, group_id, "绑定成功！" + tail)

    async def _recall_card(self, event: Dict[str, Any], conn: OneBotConnection,
                            group_id: Any, self_id: str) -> bool:
        """撤回含卡号的消息，返回是否撤成。
        注意：bot 撤不了同级或更高权限的消息（管理员撤不了群主/其他管理员）。"""
        message_id = event.get("message_id")
        rank = {"member": 0, "admin": 1, "owner": 2}
        try:
            bot_role = await self._bot_role(conn, group_id, self_id)
        except Exception:  # noqa: BLE001
            bot_role = ""
        sender_role = str((event.get("sender") or {}).get("role") or "")
        # 只有 bot 权限严格高于发送者时才撤得动
        can_recall = (message_id is not None and bot_role in ("admin", "owner")
                      and rank.get(bot_role, 0) > rank.get(sender_role, 0))
        return can_recall and resp_ok(await conn.call("delete_msg", {"message_id": message_id}))

    async def _handle_lxbind(self, arg: str, conn: OneBotConnection, group_id: Any,
                             user_id: Any) -> None:
        arg = arg.strip()
        if not arg:
            cur = self.server_binds.get_lx(user_id)
            head = ("已绑定落雪好友码 {}。\n".format(cur) if cur else "还没绑定落雪。\n")
            await self._reply(conn, group_id, head + "用法：/lx bind <你的15位好友码>\n      /lx bind 解绑")
            return
        if arg.lower() in CHU_UNBIND_WORDS:
            if self.server_binds.unbind(user_id, "lx"):
                await self._reply(conn, group_id, "已解绑落雪。")
            else:
                await self._reply(conn, group_id, "本来就没绑定落雪。")
            return
        if not LX_FC_RE.match(arg):
            await self._reply(conn, group_id, "好友码格式不对，应为 15 位数字。")
            return
        self.server_binds.set_lx(user_id, arg)
        if not self.server_binds.get_server(user_id):
            self.server_binds.set_server(user_id, "lx")
        await self._reply(conn, group_id, "落雪绑定成功！发 /chub50 查分。")

    # -- 中二 B50（/chub50，按 /chu server 分流到 rin / lx） -------------- #
    async def _handle_chub50(self, event: Dict[str, Any], conn: OneBotConnection, group_id: Any,
                             user_id: Any, at_qq: Optional[str]) -> None:
        if not self.cfg.get("chuni_b50", True):
            await self._reply(conn, group_id, "B50 分表功能没开（配置里 chuni_b50）。")
            return
        target = str(at_qq or user_id)
        self_query = target == str(user_id)
        server = self.server_binds.get_server(target)
        if server == "rin":
            await self._chub50_rin(event, conn, group_id, user_id, target, self_query)
        elif server == "lx":
            await self._chub50_lx(event, conn, group_id, user_id, target, self_query)
        else:
            who = "你" if self_query else "TA"
            await self._reply(conn, group_id,
                              "{}还没设查分服务器。先发其中一个：\n"
                              "/chu server lx  —— 落雪（国服主流）\n"
                              "/chu server rin —— rinNET 私服".format(who))

    async def _chub50_rin(self, event: Dict[str, Any], conn: OneBotConnection, group_id: Any,
                          user_id: Any, target: str, self_query: bool) -> None:
        if not self.cfg.get("rin_enabled", True):
            await self._reply(conn, group_id, "rinNET 查分功能没开。")
            return
        ext_id = self.server_binds.get_rin(target)
        if not ext_id:
            await self._reply(conn, group_id,
                              "还没绑定 rinNET，发 /rin bind <你的20位卡号> 绑定。" if self_query
                              else "TA 还没绑定 rinNET。")
            return
        key = str(user_id)
        if key in self._chu_busy:
            await self._reply(conn, group_id, "上一张还在画，稍等一下。")
            return
        cooldown = float(self.cfg.get("chuni_b50_cooldown", 20) or 0)
        wait = cooldown - (time.time() - self._chu_last.get(key, 0))
        if wait > 0:
            await self._reply(conn, group_id, "查得太快了，{} 秒后再试。".format(int(wait) + 1))
            return
        self._chu_busy.add(key)
        self._chu_last[key] = time.time()
        out: Optional[Path] = None
        try:
            await self.songdb.ensure()
            b50, stats = await self.rin.build_b50(
                ext_id, self.songdb,
                updated="查询于 " + datetime.now().strftime("%Y-%m-%d %H:%M"))
            jackets = await self.songdb.jackets(c.mid for c in (b50.b30 + b50.n20))
            for c in (b50.b30 + b50.n20):
                c.jacket = jackets.get(c.mid)
            theme = self.server_binds.get_theme(user_id)
            out = self._export_dir() / "rinb50_{}_{}.jpg".format(target, int(time.time() * 1000))
            await offload(render_b50, out, b50, theme=theme)
            seg = {"type": "image", "data": {"file": await file_b64(out)}}
            message: List[Dict[str, Any]] = []
            if event.get("message_id") is not None:
                message.append({"type": "reply", "data": {"id": str(event["message_id"])}})
            message.append(seg)
            resp = await conn.call("send_group_msg",
                                   {"group_id": to_group_id(group_id), "message": message}, timeout=60)
            if resp_ok(resp):
                LOG.info("群 %s：已发送 %s 的 rinNET B50（主题 %s，Rating %.2f，匹配 %d/%d，%d 张曲绘）",
                         group_id, target, theme, b50.rating, stats["matched"], stats["total"], len(jackets))
            else:
                LOG.warning("群 %s：发送 rinNET B50 失败：%s", group_id, resp)
        except RinError as exc:
            self._chu_last.pop(key, None)
            await self._reply(conn, group_id, str(exc))
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：生成 %s 的 rinNET B50 失败", group_id, target)
            await self._reply(conn, group_id, "分表生成失败了，日志里有详情。")
        finally:
            self._chu_busy.discard(key)
            if out is not None:
                try:
                    out.unlink()
                except OSError:
                    pass

    async def _chub50_lx(self, event: Dict[str, Any], conn: OneBotConnection, group_id: Any,
                         user_id: Any, target: str, self_query: bool) -> None:
        if not self.lx.api_key:
            await self._reply(conn, group_id, "落雪查分还没配置好（缺 API key）。")
            return
        fc = self.server_binds.get_lx(target)
        if not fc:
            await self._reply(conn, group_id,
                              "还没绑定落雪，发 /lx bind <你的15位好友码> 绑定。" if self_query
                              else "TA 还没绑定落雪。")
            return
        key = str(user_id)
        if key in self._chu_busy:
            await self._reply(conn, group_id, "上一张还在画，稍等一下。")
            return
        cooldown = float(self.cfg.get("chuni_b50_cooldown", 20) or 0)
        wait = cooldown - (time.time() - self._chu_last.get(key, 0))
        if wait > 0:
            await self._reply(conn, group_id, "查得太快了，{} 秒后再试。".format(int(wait) + 1))
            return
        self._chu_busy.add(key)
        self._chu_last[key] = time.time()
        out: Optional[Path] = None
        try:
            await self.songdb.ensure()
            b50, stats = await self.lx.build_b50(
                fc, self.songdb, updated="查询于 " + datetime.now().strftime("%Y-%m-%d %H:%M"))
            jackets = await self.songdb.jackets(c.mid for c in (b50.b30 + b50.n20))
            for c in (b50.b30 + b50.n20):
                c.jacket = jackets.get(c.mid)
            theme = self.server_binds.get_theme(user_id)
            out = self._export_dir() / "lxb50_{}_{}.jpg".format(target, int(time.time() * 1000))
            await offload(render_b50, out, b50, theme=theme)
            seg = {"type": "image", "data": {"file": await file_b64(out)}}
            message: List[Dict[str, Any]] = []
            if event.get("message_id") is not None:
                message.append({"type": "reply", "data": {"id": str(event["message_id"])}})
            message.append(seg)
            resp = await conn.call("send_group_msg",
                                   {"group_id": to_group_id(group_id), "message": message}, timeout=60)
            if resp_ok(resp):
                LOG.info("群 %s：已发送 %s 的落雪 B50（主题 %s，Rating %.2f）", group_id, target, theme, b50.rating)
            else:
                LOG.warning("群 %s：发送落雪 B50 失败：%s", group_id, resp)
        except LxError as exc:
            self._chu_last.pop(key, None)
            await self._reply(conn, group_id, str(exc))
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：生成 %s 的落雪 B50 失败", group_id, target)
            await self._reply(conn, group_id, "分表生成失败了，日志里有详情。")
        finally:
            self._chu_busy.discard(key)
            if out is not None:
                try:
                    out.unlink()
                except OSError:
                    pass

    # -- 指令表（/help） -------------------------------------------------- #
    def _sanabot_welcome(self) -> str:
        contact = str(self.cfg.get("contact_group") or "").strip()
        return ("欢迎使用sanabot，使用帮助见下图\n"
                "如需拉群请{}联系bot主添加白名单\n"
                "为避免风控，请勿直接踢出bot，使用/bye指令确认即可自动退群"
                ).format("添加群{}".format(contact) if contact else "")

    def _help_texts(self) -> List[Tuple[str, str]]:
        """/help 里的文字节点 [(标题, 正文)]：配置的附加节点（如同号其他 bot 的帮助）+ 欢迎语。"""
        extra = [(str(n.get("name") or "帮助"), str(n["text"]))
                 for n in (self.cfg.get("help_extra_nodes") or [])
                 if isinstance(n, dict) and n.get("text")]
        return extra + [("sanabot", self._sanabot_welcome())]

    async def _help_image_b64(self) -> str:
        """指令表是静态内容：进程里只渲染一次，之后直接用缓存（改 HELP_CATALOG 重启生效）。"""
        if self._help_image is None:
            catalog = [
                HelpCategory(cat["title"], cat.get("hint", ""), [
                    HelpGroup(grp.get("title", ""), grp.get("hint", ""), grp["items"])
                    for grp in cat["groups"]
                ])
                for cat in HELP_CATALOG
            ]
            path = await offload(render_help, self._export_dir() / "help.png", catalog)
            self._help_image = await file_b64(path)
        return self._help_image

    async def _pjsk_help_image_b64(self) -> str:
        """PJSK 统计出图的指令表，同样只渲染一次。"""
        if self._pjsk_help_image is None:
            path = await offload(render_pjsk_help, self._export_dir() / "help_pjsk.png")
            self._pjsk_help_image = await file_b64(path)
        return self._pjsk_help_image

    # -- /群统计：各群 bot 使用情况 ---------------------------------------- #
    async def _on_private(self, event: Dict[str, Any], conn: OneBotConnection) -> None:
        """私聊只接 bot 主 / bot 管理员的 /群统计、/退群 <群号…>（+ /确认），其余私聊一律不理。"""
        user_id = event.get("user_id")
        if not self._is_bot_admin(user_id):
            return
        text = extract_text(event.get("message", event.get("raw_message", "")))
        key = str(user_id)
        pending = self._pending_remote_leave.get(key)
        if pending and time.time() - float(pending["ts"]) > float(self.cfg.get("pending_ttl") or 120):
            self._pending_remote_leave.pop(key, None)
            pending = None
        is_cmd = bool(text) and text[0] in CMD_PREFIXES
        parts = normalize_command(text).split(None, 1) if is_cmd else []
        word = parts[0].lower() if parts else ""
        if pending:
            if word in CONFIRM_CMDS:
                self._pending_remote_leave.pop(key, None)
                await self._do_remote_leave(conn, user_id, pending["groups"])
                return
            self._pending_remote_leave.pop(key, None)          # 发别的 = 放弃
            await self._usage_send(conn, "已取消退群。", user_id=user_id)
        if not is_cmd:
            return
        if word in USAGE_REPORT_WORDS:
            await self._handle_group_usage(conn, parts[1] if len(parts) > 1 else "", user_id=user_id)
        elif word in REMOTE_LEAVE_WORDS:
            await self._handle_remote_leave(conn, user_id, parts[1] if len(parts) > 1 else "")

    async def _handle_remote_leave(self, conn: OneBotConnection, user_id: Any, arg: str) -> None:
        """私聊 /退群 <群号…>：列出要退的群（最后使用情况 + 警示），等 /确认。"""
        gids = list(dict.fromkeys(GID_RE.findall(arg or "")))
        if not gids:
            await self._usage_send(conn, "用法：/退群 <群号> [群号…]（空格或逗号分隔，可一次多个）\n"
                                         "先用 /群统计 找出久没用的群。", user_id=user_id)
            return
        limit = int(self.cfg.get("remote_leave_max") or 50)
        if len(gids) > limit:
            await self._usage_send(conn, "一次最多退 {} 个群，这次有 {} 个。".format(limit, len(gids)),
                                   user_id=user_id)
            return
        if self._remote_leaving:
            await self._usage_send(conn, "上一批还在退，等它完成再发。", user_id=user_id)
            return
        resp = await conn.call("get_group_list", {"no_cache": True}, timeout=20)
        glist = resp.get("data") if resp_ok(resp) else None
        if not isinstance(glist, list):
            await self._usage_send(conn, "拿不到群列表（协议端超时），稍后再试。", user_id=user_id)
            return
        info = {str(g.get("group_id")): g for g in glist}
        now = time.time()
        targets: List[Tuple[str, str]] = []
        lines: List[str] = []
        missing = [g for g in gids if g not in info]
        for gid in gids:
            if gid not in info:
                continue
            name = str(info[gid].get("group_name") or "?")
            targets.append((gid, name))
            u = self.usage.get(gid) or {}
            warn = []
            if self.sched.is_enabled(gid):
                warn.append("开着排表")
            if self.state.enabled(gid):
                warn.append("开着车牌检测")
            d = days_ago(u.get("last_cmd"), now)
            if d is not None and d < 7:
                warn.append("7 天内有人用过 bot")
            lines.append("{}. {} {} · 最后使用 bot {} · 最后发言 {}{}".format(
                len(targets), name, gid, rel_time(u.get("last_cmd"), now), rel_time(u.get("last_msg"), now),
                "  ⚠ " + "、".join(warn) if warn else ""))
        if not targets:
            await self._usage_send(conn, "bot 不在这些群里：{}".format(" ".join(missing)), user_id=user_id)
            return
        self._pending_remote_leave[str(user_id)] = {"groups": targets, "ts": now}
        name = str(self.cfg.get("bot_name") or "sana")
        notice = str(self.cfg.get("remote_leave_notice") or "")
        tip = ["确认让 {} 退出这 {} 个群？".format(name, len(targets))] + lines
        if missing:
            tip.append("（不在这些群里，跳过：{}）".format(" ".join(missing)))
        tip.append("")
        tip.append(("退之前会在群里发一句告别；" if notice else "静默退群；")
                   + "退出后同时移出群白名单（以后谁再拉进来会被自动退出，要回去得重新加白名单）。")
        tip.append("{} 秒内发 /确认 执行，发别的取消。".format(int(float(self.cfg.get("pending_ttl") or 120))))
        await self._usage_send(conn, "\n".join(tip), user_id=user_id)

    async def _do_remote_leave(self, conn: OneBotConnection, user_id: Any,
                               groups: List[Tuple[str, str]]) -> None:
        """逐个退群：告别语 → set_group_leave → 移出白名单 + 清车牌状态。间隔几秒，结束回报结果。"""
        self._remote_leaving = True
        done: List[str] = []
        failed: List[str] = []
        name = str(self.cfg.get("bot_name") or "sana")
        notice = str(self.cfg.get("remote_leave_notice") or "").replace("{name}", name)
        interval = float(self.cfg.get("remote_leave_interval") or 0)
        try:
            await self._usage_send(conn, "开始退群，共 {} 个……".format(len(groups)), user_id=user_id)
            for i, (gid, gname) in enumerate(groups):
                if i and interval > 0:
                    await asyncio.sleep(interval)
                if notice:
                    await conn.call("send_group_msg", {"group_id": to_group_id(gid), "message": text_message(notice)})
                    await asyncio.sleep(1)
                resp = await conn.call("set_group_leave", {"group_id": to_group_id(gid)})
                if not resp_ok(resp):
                    LOG.error("远程退群失败：群 %s，返回 %s", gid, resp)
                    failed.append("{} {}".format(gname, gid))
                    continue
                # 先退再移白名单：反过来的话白名单扫描可能抢先「踢」一次并发拒绝提示
                self.guard.remove(gid)
                self.state.remove(gid)
                self._last_kick[gid] = time.time()
                LOG.info("群 %s：已远程退群并移出白名单（操作者 %s）", gid, user_id)
                done.append("{} {}".format(gname, gid))
            await self.guard.save()
            await self.state.save()
        except Exception:  # noqa: BLE001
            LOG.exception("远程退群出错")
            failed.append("（中途出错，见日志）")
        finally:
            self._remote_leaving = False
        msg = "退群完成：成功 {} 个".format(len(done))
        if done:
            msg += "\n" + "\n".join(done)
        if failed:
            msg += "\n\n失败 {} 个（可能已被移出 / 协议端报错，可稍后重试）：\n".format(len(failed)) + "\n".join(failed)
        await self._usage_send(conn, msg, user_id=user_id)

    async def _usage_send(self, conn: OneBotConnection, message: Any, *, group_id: Any = None,
                          user_id: Any = None, timeout: float = 10.0) -> Dict[str, Any]:
        if isinstance(message, str):
            message = text_message(message)
        if group_id is not None:
            return await conn.call("send_group_msg", {"group_id": to_group_id(group_id), "message": message},
                                   timeout=timeout)
        return await conn.call("send_private_msg", {"user_id": to_group_id(user_id), "message": message},
                               timeout=timeout)

    def _usage_rows(self, glist: List[Dict[str, Any]], min_days: Optional[float],
                    now: float) -> Tuple[List[UsageRow], Dict[str, int], int]:
        """群列表 + 使用记录 → (表格行, 各档计数, 群总数)。最久没用的在前。"""
        entries = []
        for item in glist:
            gid = str(item.get("group_id") or "")
            if gid:
                entries.append((sort_key(self.usage.get(gid)), gid, item))
        entries.sort(key=lambda e: (e[0], e[1]))
        rows: List[UsageRow] = []
        counts = {"good": 0, "warn": 0, "bad": 0}
        for _key, gid, item in entries:
            g = self.usage.get(gid) or {}
            d_cmd = days_ago(g.get("last_cmd"), now)
            level = level_of(d_cmd)
            counts[level] += 1
            name = str(item.get("group_name") or "")
            if min_days is not None and d_cmd is not None and d_cmd < min_days:
                continue
            tags = [t for t, on in (("排表", self.sched.is_enabled(gid)),
                                    ("车牌", self.state.enabled(gid))) if on]
            try:
                members = int(item["member_count"]) if item.get("member_count") is not None else None
            except (TypeError, ValueError):
                members = None
            rows.append(UsageRow(
                name=name, gid=gid, members=members,
                last_cmd=rel_time(g.get("last_cmd"), now), last_sana=rel_time(g.get("last_sana"), now),
                last_msg=rel_time(g.get("last_msg"), now), n30=self.usage.recent_count(gid, 30),
                top=self.usage.top_commands(gid, 4), level=level, tags=tags))
        return rows, counts, len(entries)

    async def _handle_group_usage(self, conn: OneBotConnection, arg: str, *, group_id: Any = None,
                                  user_id: Any = None) -> None:
        """/群统计 [天数]：合并转发里是表格图（每页 25 个群）。"""
        target = {"group_id": group_id, "user_id": user_id}
        arg = (arg or "").strip()
        min_days: Optional[float] = None
        if arg:
            m = re.match(r"^(\d{1,4})\s*(?:天|d|D)?$", arg)
            if not m:
                await self._usage_send(conn, "用法：/群统计 [天数]\n例：/群统计 7 → 只看 7 天以上没用过 bot 的群",
                                       **target)
                return
            min_days = float(m.group(1))
        if self._usage_busy:
            await self._usage_send(conn, "群统计正在生成，稍等一下。", **target)
            return
        self._usage_busy = True
        paths: List[Path] = []
        try:
            resp = await conn.call("get_group_list", {"no_cache": True}, timeout=20)
            glist = resp.get("data") if resp_ok(resp) else None
            if not isinstance(glist, list):
                await self._usage_send(conn, "拿不到群列表（协议端超时），稍后再试。", **target)
                return
            now = time.time()
            rows, counts, total = self._usage_rows(glist, min_days, now)
            since = datetime.fromtimestamp(self.usage.since).strftime("%Y-%m-%d")
            summary = "共 {} 个群  ·  7 天内用过 {}  ·  7~30 天 {}  ·  超过 30 天 / 无记录 {}".format(
                total, counts["good"], counts["warn"], counts["bad"])
            if min_days is not None:
                summary += "  ·  只看 ≥{:g} 天没用的 {} 个".format(min_days, len(rows))
            paths = await offload(render_usage_pages, self._export_dir(), rows, summary=summary,
                                  generated=datetime.now().strftime("%Y-%m-%d %H:%M"), since=since,
                                  prefix="usage_{}".format(int(now * 1000)))
            images = [await file_b64(p) for p in paths]
            me = str(conn.self_id or "10000")
            nodes = [{"type": "node", "data": {"name": "群统计", "uin": me,
                                               "content": [{"type": "image", "data": {"file": b}}]}}
                     for b in images]
            if group_id is not None:
                fresp = await conn.call("send_group_forward_msg",
                                        {"group_id": to_group_id(group_id), "messages": nodes}, timeout=120)
            else:
                fresp = await conn.call("send_private_forward_msg",
                                        {"user_id": to_group_id(user_id), "messages": nodes}, timeout=120)
            if not resp_ok(fresp):
                LOG.warning("群统计合并转发失败，改逐条发：%s", fresp)
                for b in images:
                    await self._usage_send(conn, [{"type": "image", "data": {"file": b}}], timeout=60, **target)
            LOG.info("已发送群统计（%s，%d 个群，%d 页）",
                     "群 {}".format(group_id) if group_id is not None else "私聊 {}".format(user_id),
                     len(rows), len(paths))
        except Exception:  # noqa: BLE001
            LOG.exception("生成群统计失败")
            await self._usage_send(conn, "群统计生成失败了，日志里有详情。", **target)
        finally:
            self._usage_busy = False
            for p in paths:
                try:
                    p.unlink()
                except OSError:
                    pass

    # -- /status 状态卡 -------------------------------------------------- #
    async def _status_avatar(self, qq: str) -> Optional[Path]:
        """QQ 头像（qlogo），缓存 6 小时；下载失败就用旧缓存，再没有返回 None（画首字母）。"""
        if not qq or not self.cfg.get("status_avatar", True):
            return None
        path = self._data_path("avatar_cache_dir", "cache/avatar") / "{}.jpg".format(qq)
        if path.exists() and time.time() - path.stat().st_mtime < 6 * 3600:
            return path
        url = "https://q1.qlogo.cn/g?b=qq&nk={}&s=640".format(qq)
        try:
            async with ClientSession(timeout=ClientTimeout(total=8), trust_env=False) as sess:
                async with sess.get(url) as r:
                    data = await r.read() if r.status == 200 else b""
            if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n":
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".part")
                tmp.write_bytes(data)
                os.replace(tmp, path)
                return path
            LOG.info("头像下载返回异常（HTTP 内容 %d 字节）", len(data))
        except Exception as exc:  # noqa: BLE001
            LOG.info("头像下载失败：%s", exc or type(exc).__name__)
        return path if path.exists() else None

    async def _collect_status(self, conn: OneBotConnection, self_id: str) -> StatusData:
        async def timed_status() -> Tuple[Dict[str, Any], Optional[int]]:
            t0 = time.perf_counter()
            resp = await conn.call("get_status", timeout=5)
            ms = int((time.perf_counter() - t0) * 1000) if resp_ok(resp) else None
            return resp, ms

        async def cpu_sample() -> Optional[float]:
            a = bot_stats.cpu_times()
            await asyncio.sleep(0.5)
            return bot_stats.cpu_percent(a, bot_stats.cpu_times())

        (login, (st, latency), ver, groups, friends, cpu) = await asyncio.gather(
            conn.call("get_login_info", timeout=5), timed_status(),
            conn.call("get_version_info", timeout=5),
            conn.call("get_group_list", timeout=10), conn.call("get_friend_list", timeout=10),
            cpu_sample())
        ld = login.get("data") if resp_ok(login) else None
        ld = ld if isinstance(ld, dict) else {}
        qq = str(ld.get("user_id") or self_id or conn.self_id or "")
        sd = st.get("data") if resp_ok(st) else None
        sd = sd if isinstance(sd, dict) else {}
        vd = ver.get("data") if resp_ok(ver) else None
        vd = vd if isinstance(vd, dict) else {}
        impl = " ".join(str(x) for x in (vd.get("app_name"), vd.get("app_version")) if x)
        gl = groups.get("data") if resp_ok(groups) else None
        fl = friends.get("data") if resp_ok(friends) else None
        today = self.stats.today()
        bound = self.server_binds.bound_count()
        return StatusData(
            name=str(ld.get("nickname") or self.cfg.get("bot_name") or "bot"),
            qq=qq,
            avatar=await self._status_avatar(qq),
            online=bool(sd.get("online", True)) if sd else resp_ok(st),
            latency_ms=latency,
            days_online=bot_stats.days_since(str(self.cfg.get("status_since") or self.stats.since)),
            since=str(self.cfg.get("status_since") or self.stats.since),
            run_secs=time.time() - self.started_at,
            conn_secs=time.time() - conn.connected_at,
            impl=impl,
            groups=len(gl) if isinstance(gl, list) else None,
            friends=len(fl) if isinstance(fl, list) else None,
            whitelist=self.guard.count() if self.guard.enabled else None,
            msg_today=(today["recv"], today["sent"]),
            msg_total=(self.stats.total["recv"], self.stats.total["sent"]),
            stats_since=self.stats.since,
            sent_scope=self.stats.scope,
            cpu=cpu, cores=os.cpu_count(), load=bot_stats.loadavg(),
            mem=bot_stats.meminfo(), disk=bot_stats.disk("/"),
            sys_uptime=bot_stats.system_uptime(), os_name=bot_stats.os_name(),
            rss=bot_stats.process_rss(), python=platform.python_version(),
            features=[("排表开启", "{} 个群".format(self.sched.enabled_group_count())),
                      ("车牌检测开启", "{} 个群".format(self.state.enabled_count())),
                      ("中二绑定", "{} 人".format(bound))],
            generated=datetime.now().strftime("%Y-%m-%d %H:%M"),
        )

    async def _handle_status(self, event: Dict[str, Any], conn: OneBotConnection, group_id: Any,
                             self_id: str) -> None:
        if not self.cfg.get("status_enabled", True):
            return
        gid = str(group_id)
        cooldown = float(self.cfg.get("status_cooldown", 30) or 0)
        wait = cooldown - (time.time() - self._status_last.get(gid, 0))
        if wait > 0:
            await self._reply(conn, group_id, "刚查过，{} 秒后再试。".format(int(wait) + 1))
            return
        if self._status_busy:
            await self._reply(conn, group_id, "状态卡正在生成，稍等一下。")
            return
        self._status_busy = True
        self._status_last[gid] = time.time()
        out: Optional[Path] = None
        try:
            data = await self._collect_status(conn, self_id)
            out = self._export_dir() / "status_{}_{}.png".format(gid, int(time.time() * 1000))
            await offload(render_status, out, data)
            message: List[Dict[str, Any]] = []
            if event.get("message_id") is not None:
                message.append({"type": "reply", "data": {"id": str(event["message_id"])}})
            message.append({"type": "image", "data": {"file": await file_b64(out)}})
            resp = await conn.call("send_group_msg",
                                   {"group_id": to_group_id(group_id), "message": message}, timeout=60)
            if resp_ok(resp):
                LOG.info("群 %s：已发送状态卡（今日收 %d / 发 %d）", group_id, *data.msg_today)
            else:
                LOG.warning("群 %s：发送状态卡失败：%s", group_id, resp)
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：生成状态卡失败", group_id)
            self._status_last.pop(gid, None)
            await self._reply(conn, group_id, "状态卡生成失败了，日志里有详情。")
        finally:
            self._status_busy = False
            if out is not None:
                try:
                    out.unlink()
                except OSError:
                    pass

    async def _handle_help(self, conn: OneBotConnection, group_id: Any,
                           user_id: Any) -> None:
        try:
            image_b64 = await self._help_image_b64()
        except Exception:  # noqa: BLE001
            LOG.exception("生成指令表图片失败")
            await self._reply(conn, group_id, "指令表生成失败了，日志里有详情。")
            return

        gid = to_group_id(group_id)
        image_seg = {"type": "image", "data": {"file": image_b64}}

        # 合成一条「聊天记录」：附加节点（可选）→ sanabot 欢迎 → 指令表图片
        texts = self._help_texts()
        nodes = [{"type": "node", "data": {
            "name": name, "uin": str(user_id), "content": text_message(text)}} for name, text in texts]
        nodes.append({"type": "node", "data": {
            "name": "指令一览", "uin": str(user_id), "content": [image_seg]}})
        # 开了 PJSK 统计出图的群：再加一张 PJSK 指令表（出图失败就不带这张）
        pjsk_seg = None
        if self.pjsk_stats.is_on(group_id):
            try:
                pjsk_seg = {"type": "image", "data": {"file": await self._pjsk_help_image_b64()}}
                nodes.append({"type": "node", "data": {
                    "name": PJSK_HELP_NODE, "uin": str(user_id), "content": [pjsk_seg]}})
            except Exception:  # noqa: BLE001
                LOG.exception("生成 PJSK 指令表图片失败")
        try:
            resp = await conn.call("send_group_forward_msg",
                                   {"group_id": gid, "messages": nodes}, timeout=90)
            if resp_ok(resp):
                LOG.info("群 %s：已发送指令表（合并转发）", group_id)
                return
            LOG.warning("群 %s：合并转发指令表失败，改逐条发：%s", group_id, resp)
        except Exception:  # noqa: BLE001
            LOG.warning("群 %s：合并转发指令表异常，改逐条发", group_id, exc_info=True)

        # 兜底：文字 + 图片各发一条
        await self._reply(conn, group_id, "\n\n".join(text for _name, text in texts))
        try:
            await conn.call("send_group_msg", {"group_id": gid, "message": [image_seg]},
                            timeout=60)
            if pjsk_seg:
                await conn.call("send_group_msg", {"group_id": gid, "message": [pjsk_seg]},
                                timeout=60)
            LOG.info("群 %s：已发送指令表（逐条兜底）", group_id)
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：发送指令表失败", group_id)

    # -- 整点提醒（/开启提醒、/取消提醒） --------------------------------- #
    async def _handle_remind(self, cmd: str, event: Dict[str, Any],
                             conn: OneBotConnection, group_id: Any, user_id: Any) -> None:
        if not await self._is_privileged(conn, event, group_id):
            await self._reply(conn, group_id,
                              NO_PERM_PRIV)
            return
        if not await self._require_sched(conn, group_id):
            return

        if cmd in REMIND_ON_CMDS:
            self.sched.set_reminder(group_id, enabled=True, skip_next=False, by=str(user_id))
            LOG.info("群 %s：%s 开启整点提醒", group_id, user_id)
            await self._reply(
                conn, group_id,
                "整点提醒已开启：每个整点前 {} 分钟 @ 下一个时段要上车的人。".format(REMIND_LEAD_MIN),
            )
            return

        rest = cmd[len(REMIND_OFF_PREFIX):].strip().lower()
        if rest in ("all", "全部", "所有"):
            self.sched.set_reminder(group_id, enabled=False, skip_next=False, by=str(user_id))
            LOG.info("群 %s：%s 取消全部整点提醒", group_id, user_id)
            await self._reply(conn, group_id, "已取消接下来所有的整点提醒，想恢复发 /开启提醒。")
            return

        if not self.sched.get_reminder(group_id)["enabled"]:
            await self._reply(conn, group_id, "本群还没开启提醒，先发 /开启提醒。")
            return
        self.sched.set_reminder(group_id, skip_next=True, by=str(user_id))
        LOG.info("群 %s：%s 取消下次整点提醒", group_id, user_id)
        await self._reply(conn, group_id, "好的，下个整点的提醒不发了，之后的照常。")

    @staticmethod
    def _next_hour_ts(now: int) -> int:
        return (now // 3600 + 1) * 3600

    async def run_reminders(self, now: int,
                            conn: Optional[OneBotConnection] = None) -> int:
        """到点就提醒；返回本次发出去的群数（供测试直接调）。"""
        target = self._next_hour_ts(now)
        if not (0 <= target - now <= REMIND_LEAD_MIN * 60):
            return 0
        if conn is None:
            conn = self.hub.pick("") if self.hub else None
        if conn is None:
            return 0

        sent = 0
        for group_id in self.sched.groups_with_reminder():
            key = (str(group_id), target)
            if key in self._reminded:
                continue
            slot = self.sched.find_slot_at(group_id, target)
            people = [p for p in (slot or {}).get("assignees", []) if p["status"] != "leave"]
            if not people:
                self._reminded.add(key)      # 这小时没班，别反复查
                continue
            if self.sched.get_reminder(group_id)["skip_next"]:
                self.sched.set_reminder(group_id, skip_next=False)
                self._reminded.add(key)
                LOG.info("群 %s：按 /取消提醒 跳过 %s 的提醒", group_id, fmt_ts(target))
                continue

            message = [{"type": "at", "data": {"qq": str(p["qq"])}} for p in people]
            message.append({"type": "text", "data": {"text": " " + REMIND_TEXT}})
            try:
                resp = await conn.call("send_group_msg",
                                       {"group_id": to_group_id(group_id), "message": message},
                                       timeout=20)
            except Exception:  # noqa: BLE001
                LOG.exception("群 %s：整点提醒发送失败", group_id)
                continue
            if resp.get("retcode") == -2:    # 连接断了，消息肯定没出去：窗口内下一轮再试
                continue
            self._reminded.add(key)          # 其余失败不重试：超时的那次可能已经发出去了
            if not resp_ok(resp):
                LOG.error("群 %s：整点提醒发送失败：%s", group_id, resp)
                continue
            sent += 1
            LOG.info("群 %s：已提醒 %s 上车的 %d 人（%s）", group_id, fmt_ts(target),
                     len(people), "、".join(str(p["cn"]) for p in people))

        self._reminded = {k for k in self._reminded if int(k[1]) >= target}
        return sent

    # -- 查看排表（/查看排表，输出当天班表图片） -------------------------- #
    @staticmethod
    def _now_hour(day: date) -> Optional[float]:
        """day 是今天就返回现在几点（14.5 = 14:30），用来把已结束的班变灰；不是今天返回 None。"""
        now = datetime.now()
        return now.hour + now.minute / 60 if day == now.date() else None

    def _day_table(self, ev: Dict[str, Any], day: date, cn: str = "",
                   qq: str = "", group_id: Any = "") -> DayTable:
        """把某一天的班次、auto 段、自己的格子整理成渲染用的 DayTable。"""
        kind = str(ev.get("kind") or "普活")
        d0, d1 = self._event_days(ev)
        begin_h, end_h = self._day_span(kind, day, d0, d1)

        day_start = self._ts_at(day, 0)
        slots = {int(s["start_ts"]): s
                 for s in self.sched.list_slots(int(ev["id"]),
                                                since=self._ts_at(day, begin_h),
                                                until=self._ts_at(day, end_h))}

        hours_lbl: List[str] = []
        cells: List[List[str]] = []
        me: List[List[bool]] = []
        autos: List[Tuple[int, int]] = []
        auto_run = -1

        for idx, hour in enumerate(range(begin_h, end_h)):
            hours_lbl.append(self._slot_label(hour).replace("-", "~"))
            if self.sched.is_rest(int(ev["id"]), day_start + hour * 3600):
                cells.append([""] * 5)
                me.append([False] * 5)
                if auto_run < 0:
                    auto_run = idx
                continue
            if auto_run >= 0:
                autos.append((auto_run, idx - 1))
                auto_run = -1

            slot = slots.get(day_start + hour * 3600)
            buckets: Dict[str, List[Dict[str, Any]]] = {}
            for person in (slot or {}).get("assignees", []):
                if person["status"] == "leave":
                    continue
                buckets.setdefault(person["role"], []).append(person)

            def names(role: str) -> str:
                return "、".join(str(p["cn"]) for p in buckets.get(role, []))

            def is_me(role: str) -> bool:
                return any(str(p["qq"]) == qq for p in buckets.get(role, []))

            support = buckets.get("推车/共跑", [])
            row = [
                names("主号"),
                str(support[0]["cn"]) if len(support) > 0 else "",
                str(support[1]["cn"]) if len(support) > 1 else "",
                ("、".join(str(p["cn"]) for p in support[2:]) if len(support) > 2 else ""),
                names("返场"),
            ]
            flag = [
                is_me("主号"),
                len(support) > 0 and str(support[0]["qq"]) == qq,
                len(support) > 1 and str(support[1]["qq"]) == qq,
                len(support) > 2 and any(str(p["qq"]) == qq for p in support[2:]),
                is_me("返场"),
            ]
            cells.append(row)
            me.append(flag)

        if auto_run >= 0:
            autos.append((auto_run, len(hours_lbl) - 1))

        title = ("{} 在本群的 {}月{}日（{}）班表".format(cn, day.month, day.day,
                                                   SCHED_WEEKDAYS[day.weekday()])
                 if cn else "本群 {}月{}日（{}）班表".format(
                     day.month, day.day, SCHED_WEEKDAYS[day.weekday()]))
        return DayTable(
            title=title,
            hours=hours_lbl, cells=cells, me=me, autos=autos,
            footer="{} · 群 {}".format(ev.get("name") or kind + "排表", group_id),
            who=cn,
            day_label="{}/{} {}".format(day.month, day.day, SCHED_WEEKDAYS[day.weekday()]),
        )

    async def _send_images(self, conn: OneBotConnection, group_id: Any,
                           items: List[Tuple[str, Path]], user_id: Any) -> str:
        """按「聊天记录」合并转发发送多张图；不支持时退回逐张发图。"""
        gid = to_group_id(group_id)
        images = [await file_b64(p) for _title, p in items]
        payload = [{"type": "node", "data": {
            "name": title, "uin": str(user_id),
            "content": [{"type": "image", "data": {"file": b64}}],
        }} for (title, _p), b64 in zip(items, images)]
        try:
            resp = await conn.call("send_group_forward_msg",
                                   {"group_id": gid, "messages": payload}, timeout=90)
            if resp_ok(resp):
                return "forward"
            LOG.warning("群 %s：合并转发失败，改逐张发图：%s", group_id, resp)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("群 %s：合并转发异常，改逐张发图：%s", group_id, exc)

        for (_title, path), b64 in zip(items, images):
            try:
                resp = await conn.call("send_group_msg", {
                    "group_id": gid,
                    "message": [{"type": "image", "data": {"file": b64}}],
                }, timeout=90)
            except Exception:  # noqa: BLE001
                LOG.exception("群 %s：发图失败 %s", group_id, path.name)
                return ""
            if not resp_ok(resp):
                LOG.error("群 %s：发图失败 %s：%s", group_id, path.name, resp)
                return ""
        return "images"

    async def _handle_view_sched(self, conn: OneBotConnection, group_id: Any,
                                 user_id: Any) -> None:
        if not await self._require_sched(conn, group_id):
            return
        member = self.sched.get_member(group_id, user_id)
        if not member:
            await self._reply(conn, group_id, "你还没设置 cn，先发 /添加cn <你的昵称>。")
            return
        cn, qq = str(member["cn"]), str(member["qq"])

        ev = self.active_or_next(group_id)
        if not ev:
            await self._reply(conn, group_id, "本群还没有排表，先 /创建排表。")
            return

        now = int(time.time())
        slots = [s for s in self.sched.list_slots(int(ev["id"])) if int(s["end_ts"]) > now]
        mine = [s for s in slots
                if any(str(p["qq"]) == qq and p["status"] != "leave" for p in s["assignees"])]
        if not mine:
            await self._reply(conn, group_id, "{}在本群接下来没有排班。".format(cn))
            return

        total_sec = sum(int(s["end_ts"]) - int(s["start_ts"]) for s in mine)
        hours_text = self._fmt_hours(total_sec / 3600)

        days: List[date] = []
        for s in slots:
            d = datetime.fromtimestamp(int(s["start_ts"])).date()
            if d not in days:
                days.append(d)
        days = sorted(days)[:10]        # 一期最多出 10 天，避免刷屏

        items: List[Tuple[str, Path]] = []
        try:
            directory = self._export_dir()
            self._prune_exports(directory)      # 先清一次过期文件，不必每张图都扫目录
            for d in days:
                table = self._day_table(ev, d, cn, qq, group_id)   # 查库：主线程
                png = directory / "排表_{}_{}_{}.png".format(
                    group_id, qq, d.strftime("%m%d"))
                await offload(render_day, png, table, now=self._now_hour(d))   # 画图：工作线程
                items.append(("{}/{} 班表".format(d.month, d.day), png))
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：渲染排表图片失败", group_id)
            await self._reply(conn, group_id, "排表图片生成失败了，日志里有详情。")
            return

        await self._reply(conn, group_id,
                          "{}在本群未来的排表已生成，共{}小时。".format(cn, hours_text))
        mode = await self._send_images(conn, group_id, items, user_id)
        LOG.info("群 %s：%s 查看排表（%d 天 / %s 小时 / %s）", group_id, user_id,
                 len(items), hours_text, mode or "发图失败")

    # -- 群文件回传 ------------------------------------------------------ #
    async def _on_group_upload(self, event: Dict[str, Any], conn: OneBotConnection) -> None:
        file_obj = event.get("file") or {}
        name = str(file_obj.get("name") or "")
        group_id = event.get("group_id")
        user_id = event.get("user_id")
        if not name.lower().endswith(".xlsx") or SCHED_TEMPLATE_TAG not in name:
            return                      # 不是排表模板，不插手
        if not group_id or not self._sched_ready(group_id):
            return
        if not await self._is_privileged(conn, event, group_id):
            LOG.info("群 %s：%s 无权限导入排表", group_id, user_id)
            await self._reply(conn, group_id, NO_PERM_PRIV)
            return

        LOG.info("群 %s：%s 上传了排表文件 %s，开始下载", group_id, user_id, name)
        path: Optional[Path] = None
        try:
            path = await self._fetch_group_file(conn, group_id, file_obj)
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：下载群文件失败", group_id)
        if not path:
            await self._reply(conn, group_id, "表格下载失败了，日志里有详情（retcode / 接口名）。")
            return

        try:
            await self._import_sched(path, group_id, user_id, conn)
        except Exception as exc:  # noqa: BLE001
            LOG.exception("群 %s：导入排表失败", group_id)
            await self._reply(conn, group_id, "导入失败了（{}: {}），日志里有详情。".format(
                type(exc).__name__, exc))

    async def _fetch_group_file(self, conn: OneBotConnection, group_id: Any,
                                file_obj: Dict[str, Any]) -> Optional[Path]:
        """把群文件取到本地。依次尝试 get_group_file_url / get_file，支持 url、base64、本地路径。"""
        file_id = str(file_obj.get("file_id") or file_obj.get("id") or "")
        busid = file_obj.get("busid", 0)
        out = self._export_dir() / "import_{}_{}.xlsx".format(group_id, int(time.time()))
        sources: List[str] = []

        if file_id:
            try:
                resp = await conn.call(
                    "get_group_file_url",
                    {"group_id": to_group_id(group_id), "file_id": file_id, "busid": busid},
                    timeout=30,
                )
                url = (resp.get("data") or {}).get("url")
                if url:
                    sources.append(str(url))
                else:
                    LOG.warning("get_group_file_url 没返回 url：%s", resp)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("get_group_file_url 调用失败：%s", exc)
            try:
                resp = await conn.call("get_file", {"file_id": file_id}, timeout=60)
                data = resp.get("data") or {}
                for key in ("url", "file", "base64"):
                    if data.get(key):
                        sources.append(str(data[key]))
            except Exception as exc:  # noqa: BLE001
                LOG.warning("get_file 调用失败：%s", exc)

        for src in sources:
            try:
                if src.startswith("base64://"):
                    out.write_bytes(base64.b64decode(src[len("base64://"):]))
                elif src.startswith(("http://", "https://")):
                    timeout = ClientTimeout(total=60)
                    async with ClientSession(timeout=timeout) as session:
                        async with session.get(src) as resp:
                            if resp.status != 200:
                                LOG.warning("下载 %s 返回 %s", src[:50], resp.status)
                                continue
                            blob = bytearray()
                            async for chunk in resp.content.iter_chunked(65536):
                                blob += chunk
                                if len(blob) > MAX_SHEET_BYTES:
                                    break
                            if len(blob) > MAX_SHEET_BYTES:
                                LOG.warning("群 %s：表格超过 %d 字节，不处理", group_id, MAX_SHEET_BYTES)
                                continue
                            out.write_bytes(blob)
                else:
                    local = Path(src)
                    if not local.exists():
                        LOG.warning("返回的路径不存在：%s", src[:80])
                        continue
                    out.write_bytes(local.read_bytes())
                if zipfile.is_zipfile(out):
                    LOG.info("群 %s：表格已下载 %s（%d 字节）", group_id, out.name,
                             out.stat().st_size)
                    return out
                LOG.warning("下载到的不是 xlsx：%s", src[:60])
            except Exception as exc:  # noqa: BLE001
                LOG.warning("取文件失败（%s）：%s", src[:40], exc)
        return None

    def _import_candidates(self, group_id: Any, filename: str) -> List[Dict[str, Any]]:
        """按「最可能对应的那期」排序候选活动。

        老模板文件名带日期（``排表_群号_20261125-20261130.xlsx``）能精确命中；
        新模板只有 ``排表_群号.xlsx``，就按「进行中 → 即将开始 → 最近结束」排，
        具体用哪期由后面「sheet 日期是否落在活动范围内」来定。
        """
        m = re.search(r"排表_(\d+)_(\d{8})-(\d{8})", filename)
        if m and str(m.group(1)) == str(group_id):
            try:
                d0 = datetime.strptime(m.group(2), "%Y%m%d").date()
                d1 = datetime.strptime(m.group(3), "%Y%m%d").date()
            except ValueError:
                d0 = d1 = None
            if d0:
                for ev in self.sched.list_events(group_id, limit=30):
                    ev0, ev1 = self._event_days(ev)
                    if ev0 == d0 and ev1 == d1:
                        return [ev]

        events = [ev for ev in self.sched.list_events(group_id, limit=30)
                  if str(ev.get("status") or "open") == "open"]
        if not events:
            return []
        now = int(time.time())
        running = sorted([e for e in events if int(e["start_ts"]) <= now < int(e["end_ts"])],
                         key=lambda e: int(e["start_ts"]))
        future = sorted([e for e in events if int(e["start_ts"]) > now],
                        key=lambda e: int(e["start_ts"]))
        past = sorted([e for e in events if int(e["end_ts"]) <= now],
                      key=lambda e: -int(e["start_ts"]))
        return running + future + past

    def active_or_next(self, group_id: Any) -> Optional[Dict[str, Any]]:
        return self.sched.active_or_next_event(group_id) or self.sched.latest_event(group_id)

    def _find_event_for_date(self, group_id: Any, month: int, day: int,
                             full: Optional[date] = None
                             ) -> Tuple[Optional[Dict[str, Any]], Optional[date]]:
        """按日期找它属于哪一期排表（同群多期时不会认错）。"""
        weak: Optional[Tuple[Dict[str, Any], date]] = None
        for cand in self._import_candidates(group_id, ""):
            if full is not None:
                if int(cand["start_ts"]) <= self._ts_at(full, 12) <= int(cand["end_ts"]):
                    return cand, full
                continue
            found = self._resolve_sheet_date(cand, month, day)
            if not found:
                continue
            # 先认「日期正好落在活动范围内」的，再退回带一天余量的
            ev0, ev1 = self._event_days(cand)
            if ev0 <= found <= ev1:
                return cand, found
            if weak is None:
                weak = (cand, found)
        return weak if weak else (None, None)

    def _resolve_sheet_date(self, ev: Dict[str, Any], month: int, day: int) -> Optional[date]:
        start, end = self._event_days(ev)
        for year in (start.year, start.year + 1, start.year - 1):
            try:
                cand = date(year, month, day)
            except ValueError:
                continue
            if start - timedelta(days=1) <= cand <= end + timedelta(days=1):
                return cand
        return None

    def _parse_sheets(self, ev: Dict[str, Any], books: Any,
                      group_id: Any) -> Dict[str, Any]:
        """按某一期活动解析表格，返回 entries / errors / slot_keys / rest_rows。

        ``ranges_ok`` 为 False 表示有 sheet 的日期不在这一期范围内（可能选错了期）。
        """
        event_id = int(ev["id"])
        kind = str(ev.get("kind") or "普活")
        ev_d0, ev_d1 = self._event_days(ev)

        entries: List[Tuple[date, int, str, str, str]] = []
        errors: List[str] = []
        slot_keys: List[Tuple[date, int]] = []
        seen: Dict[Tuple[date, int], set] = {}
        rest_rows = 0
        ranges_ok = True

        for sheet_name, grid in books:
            md = re.match(r"^(\d{1,2})-(\d{1,2})", str(sheet_name).strip())
            if not md:
                LOG.info("群 %s：跳过不认识的 sheet「%s」", group_id, sheet_name)
                continue
            sheet_date = self._resolve_sheet_date(ev, int(md.group(1)), int(md.group(2)))
            if not sheet_date:
                ranges_ok = False
                errors.append("sheet「{}」的日期不在这次活动范围里".format(sheet_name))
                continue

            day_begin, day_end = self._day_span(kind, sheet_date, ev_d0, ev_d1)
            for rest_hour in range(day_begin, day_end):
                if self.sched.is_rest(event_id, self._ts_at(sheet_date, rest_hour)):
                    rest_rows += 1

            for row in grid[2:]:        # 第 1 行群号、第 2 行表头，数据从第 3 行开始
                if len(row) < 2:
                    continue
                time_text = str(row[1]).strip()
                tm = re.match(r"^(\d{1,2})[:：](\d{2})", time_text)
                if not tm:
                    continue
                hour = int(tm.group(1))
                if not (0 <= hour <= 23):
                    continue
                if self.sched.is_rest(event_id, self._ts_at(sheet_date, hour)):
                    continue          # auto 段不排人（模板里行已被合并，正常情况走不到这里）
                key = (sheet_date, hour)
                if key not in seen:
                    seen[key] = set()
                    slot_keys.append(key)

                for offset, role in enumerate(SCHED_ROLES):
                    col = 2 + offset
                    raw = str(row[col]).strip().lstrip("@").strip() if len(row) > col else ""
                    if not raw:
                        continue
                    member = (self.sched.find_by_cn(group_id, raw)
                              or self.sched.resolve_member(group_id, raw))
                    if not member:
                        errors.append("{}/{} {}（{}）：{}".format(
                            sheet_date.month, sheet_date.day, time_text, role, raw))
                        continue
                    if member["qq"] in seen[key]:
                        errors.append("{}/{} {}：{} 同一时段填了多次".format(
                            sheet_date.month, sheet_date.day, time_text, member["cn"]))
                        continue
                    seen[key].add(member["qq"])
                    entries.append((sheet_date, hour, str(member["qq"]), member["cn"], role))

        return {"entries": entries, "errors": errors, "slot_keys": slot_keys,
                "rest_rows": rest_rows, "ranges_ok": ranges_ok}

    async def _import_sched(self, path: Path, group_id: Any, user_id: Any,
                            conn: OneBotConnection) -> None:
        books = await offload(read_book, path)
        if not books:
            await self._reply(conn, group_id, "这个表格里没读到内容，确认是按模板填的？")
            return

        candidates = self._import_candidates(group_id, path.name)
        if not candidates:
            await self._reply(conn, group_id,
                              "没对上这期排表：本群还没有排表，先 /创建排表。")
            return

        # 用第一个候选解析；sheet 日期对不上就换下一期再试
        ev = candidates[0]
        parsed = self._parse_sheets(ev, books, group_id)
        if not parsed["ranges_ok"]:
            for other in candidates[1:]:
                alt = self._parse_sheets(other, books, group_id)
                if alt["ranges_ok"]:
                    LOG.info("群 %s：表格日期匹配到另一期「%s」", group_id, other.get("name"))
                    ev, parsed = other, alt
                    break
        event_id = int(ev["id"])
        entries = parsed["entries"]
        errors = parsed["errors"]
        slot_keys = parsed["slot_keys"]
        rest_rows = parsed["rest_rows"]

        if errors:
            lines = ["表格里有 {} 处 cn/qq 对不上名册，这次没有导入：".format(len(errors))]
            lines += ["· " + e for e in errors[:15]]
            if len(errors) > 15:
                lines.append("…… 还有 {} 处".format(len(errors) - 15))
            lines.append("改完把表格再发一次就行。")
            LOG.info("群 %s：导入中止，%d 处无效 cn", group_id, len(errors))
            await self._reply(conn, group_id, "\n".join(lines))
            return

        if not slot_keys or (not entries and not rest_rows):
            await self._reply(conn, group_id, "表格是空的，一个 cn 都没填，先填好再发。")
            return

        by_slot: Dict[Tuple[date, int], List[Tuple[str, str, str]]] = {}
        for d, hour, qq, cn, role in entries:
            by_slot.setdefault((d, hour), []).append((qq, cn, role))

        written_slots = written_people = 0
        try:
            with self.sched.tx():          # 要么整份写入，要么一点不写
                for key in slot_keys:
                    d, hour = key
                    start_ts = self._ts_at(d, hour)
                    slot_id = self.sched.ensure_slot(
                        event_id, start_ts, start_ts + 3600,
                        title="{} {}".format(d.month, d.day),
                        capacity=int(self.cfg.get("sched_default_capacity") or 5),
                        created_by=user_id)
                    written_people += self.sched.replace_slot_people(
                        slot_id, by_slot.get(key, []), actor=user_id)
                    written_slots += 1
        except SchedError as exc:
            await self._reply(conn, group_id, "写入失败：{}".format(exc))
            return

        empty = sum(1 for key in slot_keys if not by_slot.get(key))
        days = len({key[0] for key in slot_keys})
        LOG.info("群 %s：%s 导入排表 %d 天 / %d 时段 / %d 人次（event=%s）",
                 group_id, user_id, days, written_slots, written_people, event_id)
        text = "已导入「{}」：{} 天 / {} 个时段 / {} 人次。".format(
            ev.get("name") or "", days, written_slots, written_people)
        text += "\n其中 {} 个时段还空着。".format(empty) if empty else "\n没有空档，全填满了。"
        if rest_rows:
            text += "\nauto 休息段跳过 {} 个时段。".format(rest_rows)
        await self._reply(conn, group_id, text)

    # -- 群白名单 -------------------------------------------------------- #
    async def _fetch_group_ids(self, conn: OneBotConnection) -> Optional[set[str]]:
        """取 bot 当前所在的全部群号；失败返回 None（调用方据此不做任何动作）。"""
        resp = await conn.call("get_group_list", {})
        data = resp.get("data")
        if not resp_ok(resp) or not isinstance(data, list):
            LOG.warning("get_group_list 失败：%s", resp)
            return None
        ids = {str(g.get("group_id")) for g in data
               if isinstance(g, dict) and g.get("group_id")}
        if not ids:                     # 协议端刚登录时会返回空列表，当成「还没读到」
            LOG.warning("get_group_list 返回空列表，忽略这次结果")
            return None
        return ids

    async def _handle_whitelist_toggle(self, cmd: str, conn: OneBotConnection,
                                       group_id: Any, user_id: Any) -> None:
        if not self._is_bot_admin(user_id):
            LOG.info("群 %s：%s 没有 bot 权限，忽略白名单指令 %s", group_id, user_id, cmd)
            await self._reply(conn, group_id, NO_PERM_BOT)
            return

        if cmd in WL_STATUS_CMDS:
            known = await self._fetch_group_ids(conn)
            lines = [
                "群白名单：{}".format("开启" if self.guard.enabled else "关闭"),
                "已收录 {} 个群".format(self.guard.count()),
            ]
            sample = sorted(self.guard.groups)[:10]
            if sample:
                lines.append("名单：" + "、".join(sample) + ("…" if self.guard.count() > 10 else ""))
            if known is None:
                lines.append("（读取群列表失败，无法比对当前所在群）")
            else:
                outsiders = sorted(known - set(self.guard.groups))
                if outsiders:
                    lines.append("当前不在白名单：" + "、".join(outsiders[:10]))
            await self._reply(conn, group_id, "\n".join(lines))
            return

        if cmd in WL_ENABLE_CMDS:
            if self.guard.enabled:
                await self._reply(conn, group_id, "群白名单已经是开启状态。")
                return
            known = await self._fetch_group_ids(conn)
            if known is None:
                await self._reply(
                    conn, group_id,
                    "读取群列表失败，为避免误踢现有群，这次没有开启，请稍后重试。",
                )
                return
            added = self.guard.snapshot(known, by=str(user_id))
            self.guard.enabled = True
            await self.guard.save()
            LOG.info("群 %s：%s 开启群白名单，现有 %d 个群已入白名单（新增 %d）",
                     group_id, user_id, self.guard.count(), added)
            await self._reply(
                conn, group_id,
                "群白名单已开启。现有 {} 个群已自动收录（新增 {} 个）；"
                "之后不在名单里的群会被提示并自动退出。".format(self.guard.count(), added),
            )
            return

        self.guard.enabled = False
        await self.guard.save()
        LOG.info("群 %s：%s 关闭群白名单", group_id, user_id)
        await self._reply(conn, group_id, "群白名单已关闭，不再检查群列表（名单数据保留）。")

    async def _handle_whitelist_add(self, raw_gid: str, conn: OneBotConnection,
                                    group_id: Any, user_id: Any) -> None:
        if not self._is_bot_admin(user_id):
            LOG.info("群 %s：%s 没有 bot 权限，忽略加白请求", group_id, user_id)
            await self._reply(conn, group_id, NO_PERM_BOT)
            return

        gid = str(int(raw_gid))
        is_new = self.guard.add(gid, by=str(user_id), source="command", auto_join=True)
        await self.guard.save()
        LOG.info("群 %s：%s 把 %s 加入白名单（新增=%s，auto_join=True）",
                 group_id, user_id, gid, is_new)

        known = await self._fetch_group_ids(conn)
        if known is not None and gid in known:
            await self._reply(
                conn, group_id,
                "已将 {} 加入白名单{}（bot 已在该群，自动同意邀请已开启）。".format(
                    gid, "" if is_new else "（本来就在）"),
            )
            return

        if not str(self.cfg.get("whitelist_apply_action") or "").strip():
            # 框架不支持主动加群（LLOneBot 返回 1404），直接让用户手动邀请
            await self._reply(
                conn, group_id,
                "已将 {} 加入白名单。bot 目前不在该群，请手动邀请，收到邀请会自动同意。".format(gid),
            )
            return

        self._pending_add[str(user_id)] = {"group_id": gid, "ts": time.time()}
        await self._reply(
            conn, group_id,
            "已将 {} 加入白名单。是否要自动申请，回复/确认 同意，输入其他内容则取消".format(gid),
        )

    async def _handle_whitelist_del(self, raw_gid: str, conn: OneBotConnection,
                                    group_id: Any, user_id: Any) -> None:
        if not self._is_bot_admin(user_id):
            await self._reply(conn, group_id, NO_PERM_BOT)
            return
        gid = str(int(raw_gid))
        removed = self.guard.remove(gid)
        await self.guard.save()
        LOG.info("群 %s：%s 移除白名单 %s（存在=%s）", group_id, user_id, gid, removed)
        await self._reply(
            conn, group_id,
            "已把 {} 移出白名单，下次扫描到它就会退出。".format(gid) if removed
            else "{} 本来就不在白名单里。".format(gid),
        )

    async def _confirm_add(self, conn: OneBotConnection, group_id: Any,
                           user_id: Any, add: Dict[str, Any]) -> None:
        """确认「自动申请」：优先接受已收到的邀请，否则主动提交加群申请。"""
        self._pending_add.pop(str(user_id), None)
        gid = str(add.get("group_id"))
        if await self._approve_invite(conn, gid):
            await self._reply(conn, group_id, "已同意 {} 的入群邀请。".format(gid))
            return

        ok, resp = await self._apply_group(conn, gid)
        if ok:
            LOG.info("群 %s：%s 已为 %s 提交加群申请", group_id, user_id, gid)
            await self._reply(conn, group_id, "已提交 {} 的入群申请（验证消息：bot）。".format(gid))
            return
        LOG.error("群 %s：为 %s 提交加群申请失败 %s", group_id, gid, resp)
        await self._reply(
            conn, group_id,
            "自动申请失败（{}）。当前 bot 框架可能不支持主动加群，建议手动把 bot 拉进群。".format(
                resp.get("retcode") if resp.get("retcode") not in (None, 0) else resp.get("status")),
        )

    async def _apply_group(self, conn: OneBotConnection, gid: str) -> tuple[bool, dict]:
        action = str(self.cfg.get("whitelist_apply_action") or "send_group_request")
        params = dict(self.cfg.get("whitelist_apply_params") or {"message": "bot"})
        params["group_id"] = to_group_id(gid)
        resp = await conn.call(action, params)
        ok = resp_ok(resp)
        LOG.info("群 %s：主动加群 action=%s 参数=%s → %s", gid, action, params,
                 "成功" if ok else resp)
        return ok, resp

    async def _approve_invite(self, conn: OneBotConnection, gid: str) -> bool:
        info = self._invite_flags.pop(str(gid), None)
        if not info:
            return False
        if str(info.get("sub_type") or "") != "invite":   # 兜底：绝不替群主同意「加群申请」
            LOG.warning("群 %s：缓存的是 %s 请求，不是邀请，跳过", gid, info.get("sub_type"))
            return False
        resp = await conn.call("set_group_add_request", {
            "flag": info.get("flag"),
            "sub_type": "invite",
            "approve": True,
        })
        ok = resp_ok(resp)
        if ok:
            LOG.info("群 %s：已同意入群邀请", gid)
        else:
            LOG.error("群 %s：同意入群邀请失败 %s", gid, resp)
        return ok

    async def _kick_unknown(self, conn: OneBotConnection, group_id: Any) -> None:
        """提示一句然后退群；同一个群在冷却期内只处理一次，防刷屏。"""
        gid = str(group_id)
        now = time.time()
        cooldown = float(self.cfg.get("whitelist_kick_cooldown") or 600)
        if now - self._last_kick.get(gid, 0) < cooldown:
            return
        self._last_kick[gid] = now
        LOG.info("群 %s：不在白名单，提示后退群", gid)
        try:
            await self._reply(conn, group_id, str(
                self.cfg.get("whitelist_kick_notice") or "本群不在白名单中，请联系bot主添加"))
            await asyncio.sleep(0.8)          # 给消息一点发送时间
            resp = await conn.call("set_group_leave", {"group_id": to_group_id(group_id)})
            ok = resp_ok(resp)
            if ok:
                LOG.info("群 %s：已退出（不在白名单）", gid)
                self.state.remove(group_id)
                await self.state.save()
            else:
                LOG.error("群 %s：退群失败 %s", gid, resp)
                self._last_kick.pop(gid, None)
        except Exception:  # noqa: BLE001
            LOG.exception("群 %s：退群过程出错", gid)
            self._last_kick.pop(gid, None)

    async def _on_notice(self, event: Dict[str, Any], conn: OneBotConnection) -> None:
        """入群事件（白名单）+ 群文件上传（排表表格回传）。"""
        notice_type = event.get("notice_type")
        if notice_type == "group_upload":
            await self._on_group_upload(event, conn)
            return
        if notice_type != "group_increase":
            return
        self_id = str(event.get("self_id") or conn.self_id or "")
        if not self_id or str(event.get("user_id")) != self_id:
            return                      # 普通成员进群，与白名单无关
        self.usage.note_join(event.get("group_id"))
        if not self.guard.enabled:
            return

        group_id = event.get("group_id")
        operator = str(event.get("operator_id") or "")
        if operator and self._is_bot_admin(operator):
            is_new = self.guard.add(group_id, by=operator, source="invite")
            await self.guard.save()
            LOG.info("群 %s：由 bot 侧 %s 拉入，已自动加入白名单（新增=%s）",
                     group_id, operator, is_new)
            return
        if self.guard.is_whitelisted(group_id):
            LOG.info("群 %s：bot 进群，已在白名单内，放行", group_id)
            return
        await self._kick_unknown(conn, group_id)

    async def _on_request(self, event: Dict[str, Any], conn: OneBotConnection) -> None:
        """只处理「别人邀请 bot 进群」(sub_type=invite)。

        注意 ``sub_type=add`` 是**别人申请加入群聊**，那是群主/管理员该决定的事，
        bot 绝不能替他们同意，否则会让陌生人随意进群。
        """
        if event.get("request_type") != "group":
            return
        sub_type = str(event.get("sub_type") or "")
        gid = str(event.get("group_id") or "")
        if sub_type != "invite":
            LOG.info("群 %s：收到加群申请（sub_type=%s, 申请人=%s），交给群管理员处理",
                     gid or "?", sub_type or "?", event.get("user_id"))
            return
        flag = event.get("flag")
        if not gid or not flag:
            return
        if not self.guard.enabled:
            return

        self._invite_flags[gid] = {"flag": str(flag), "sub_type": sub_type}
        item = self.guard.get(gid)
        if not item:
            LOG.info("群 %s：收到入群邀请但不在白名单，交给框架处理", gid)
            return
        if not item.get("auto_join"):
            LOG.info("群 %s：在白名单但未开自动同意，等 bot 主确认", gid)
            return
        await self._approve_invite(conn, gid)

    async def scan_whitelist(self) -> None:
        """定时扫描：把当前所在但不在白名单里的群清掉。"""
        if not self.guard.enabled:
            return
        conn = self.hub.pick()
        if conn is None:
            LOG.debug("白名单扫描：当前没有 OneBot 连接，跳过")
            return
        known = await self._fetch_group_ids(conn)
        if known is None:
            return                      # 读不到列表就不动手，避免误踢
        outsiders = sorted(g for g in known if not self.guard.is_whitelisted(g))
        if outsiders:
            LOG.info("白名单扫描：%d 个群不在名单里 %s", len(outsiders), outsiders)
            for gid in outsiders:
                await self._kick_unknown(conn, gid)

    async def _handle_command(self, cmd: str, event: Dict[str, Any], conn: OneBotConnection,
                              group_id: Any, user_id: Any) -> None:
        if self.cfg.get("command_requires_admin", True):
            if not await self._is_privileged(conn, event, group_id):
                LOG.info("群 %s：%s 无权限执行 %s", group_id, user_id, cmd)
                await self._reply(conn, group_id, NO_PERM_GROUP)
                return

        st = self.state.get(group_id)

        if cmd in ENABLE_CMDS:
            st["enabled"] = True
            await self.state.save()
            LOG.info("群 %s：车牌检测已开启（操作者 %s）", group_id, user_id)
            msg = "车牌检测已开启。管理员发送 5 位数字即可自动修改群名。"
            if self.cfg.get("check_bot_permission", True):
                bot_role = await self._bot_role(
                    conn, group_id, str(event.get("self_id") or conn.self_id or "")
                )
                if bot_role and bot_role not in ADMIN_ROLES:
                    role_cn = {"member": "普通成员", "admin": "管理员", "owner": "群主"}.get(
                        bot_role, bot_role)
                    LOG.warning("群 %s：机器人角色为 %s，缺少改群名权限", group_id, bot_role)
                    msg = ("车牌检测已开启，但机器人当前是「{}」，不是管理员，"
                           "改群名会失败。请先把机器人设为管理员。").format(role_cn)
            await self._reply(conn, group_id, msg)
            return

        if cmd in DISABLE_CMDS:
            st["enabled"] = False
            LOG.info("群 %s：车牌检测已关闭（操作者 %s）", group_id, user_id)
            async with self._lock(group_id):      # 和 apply_plate 互斥，避免同时改群名
                outcome = await self.restore_group_name(conn, group_id)
            await self.state.save()
            if outcome == "restored":
                msg = "车牌检测已关闭，群名中的数字前缀已清空。"
            elif outcome == "failed":
                msg = "车牌检测已关闭，但群名还原失败（请确认机器人有改群名权限）。"
            else:
                msg = "车牌检测已关闭，群名不再自动修改。"
            await self._reply(conn, group_id, msg)
            return

        # 状态查询
        base = st.get("base_name")
        await self._reply(
            conn, group_id,
            "车牌检测：{}\n当前群名基准：{}\n最近车牌：{}".format(
                "已开启" if st["enabled"] else "已关闭",
                base or "（尚未修改过，取当前群名）",
                st.get("last_prefix") or "无",
            ),
        )

    async def restore_group_name(self, conn: OneBotConnection, group_id: Any) -> str:
        """关闭功能时把群名里的数字前缀去掉。

        返回 "restored" / "skip" / "failed"。群名已被管理员手动改过（不含前缀）时不做任何修改。
        """
        st = self.state.get(group_id)
        prefix = str(st.get("last_prefix") or "")
        if not prefix:
            st["last_prefix"] = None
            st["last_full_name"] = None
            return "skip"

        info = await conn.call("get_group_info", {"group_id": to_group_id(group_id)})
        current = str((info.get("data") or {}).get("group_name") or "")
        if not current:
            LOG.warning("群 %s：拿不到当前群名，跳过还原", group_id)
            return "skip"

        if not current.startswith(prefix):
            LOG.info("群 %s：当前群名「%s」不含前缀 %s，无需还原", group_id, current, prefix)
            st["last_prefix"] = None
            st["last_full_name"] = None
            return "skip"

        base = derive_base(current, st, self.cfg)
        if base == current:  # 记录对不上（群名被手动改过/分隔符变过），直接削掉前缀
            sep = str(self.cfg.get("separator") or "")
            rest = current[len(prefix):]
            if sep and rest.startswith(sep):
                rest = rest[len(sep):]
            base = rest.strip()

        if not base:
            LOG.warning("群 %s：去掉前缀后群名会为空，跳过还原", group_id)
            return "skip"

        resp = await conn.call(
            "set_group_name",
            {"group_id": to_group_id(group_id), "group_name": base},
        )
        if not resp_ok(resp):
            LOG.error("群 %s：群名还原失败 %s -> %s，返回：%s", group_id, current, base, resp)
            return "failed"

        st["base_name"] = base
        st["last_prefix"] = None
        st["last_full_name"] = None
        LOG.info("群 %s：群名已还原为 %s（原：%s）", group_id, base, current)
        return "restored"

    async def apply_plate(self, conn: OneBotConnection, group_id: Any, digits: str) -> None:
        cfg = self.cfg
        async with self._lock(group_id):
            st = self.state.get(group_id)
            cooldown = float(cfg.get("rename_cooldown") or 0)
            now = time.time()
            if cooldown and now - float(st.get("last_apply_ts") or 0) < cooldown:
                LOG.info("群 %s：改名冷却中，忽略车牌 %s", group_id, digits)
                return

            info = await conn.call("get_group_info", {"group_id": to_group_id(group_id)})
            current = str(((info.get("data") or {}).get("group_name")) or "")
            if not current:
                LOG.warning("群 %s：拿不到当前群名，无法改名。返回：%s", group_id, info)
                return

            base = derive_base(current, st, cfg)
            new_name = compose_name(digits, base, cfg)
            if new_name == current:
                LOG.info("群 %s：群名已是 %s，跳过", group_id, new_name)
                return

            resp = await conn.call(
                "set_group_name",
                {"group_id": to_group_id(group_id), "group_name": new_name},
            )
            if not resp_ok(resp):
                LOG.error("群 %s：改群名失败 %s -> %s，返回：%s", group_id, current, new_name, resp)
                await self._reply(conn, group_id, "改群名失败了，请确认机器人是管理员且有改群名权限。")
                return

            st["base_name"] = base
            st["last_prefix"] = digits
            st["last_full_name"] = new_name
            st["last_apply_ts"] = now
            await self.state.save()
            LOG.info("群 %s：群名已改为 %s（原：%s）", group_id, new_name, current)


# --------------------------------------------------------------------------- #
# HTTP / WebSocket 服务
# --------------------------------------------------------------------------- #
def _authorized(request: web.Request, cfg: Dict[str, Any]) -> bool:
    token = str(cfg.get("access_token") or "").strip()
    if not token:
        return True
    got = request.headers.get("Authorization", "")
    if got.lower().startswith("bearer "):
        got = got[7:]
    if not got:
        got = request.query.get("access_token", "")
    # 用 bytes 比较：str 版 compare_digest 遇到非 ASCII 字符会抛 TypeError
    return hmac.compare_digest(got.strip().encode("utf-8"), token.encode("utf-8"))


def _is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost")


def create_app(cfg: Dict[str, Any], state: StateStore, hub: ConnectionHub,
               guard: GroupGuard, admins: AdminStore, sched: SchedDB) -> web.Application:
    bot = PlateBot(cfg, state, hub, guard, admins, sched)
    # create_task 只返回弱引用，任务可能执行到一半被 GC，这里持有强引用直到结束
    bg_tasks: Set[asyncio.Task] = set()

    def spawn(payload: Dict[str, Any], conn: OneBotConnection) -> None:
        task = asyncio.create_task(_safe_handle(bot, payload, conn))
        bg_tasks.add(task)
        task.add_done_callback(bg_tasks.discard)

    async def ws_handler(request: web.Request) -> web.WebSocketResponse | web.Response:
        if not _authorized(request, cfg):
            LOG.warning("鉴权失败，拒绝连接：%s", request.remote)
            return web.Response(status=401, text="unauthorized")

        ws = web.WebSocketResponse(heartbeat=30.0, max_msg_size=16 * 1024 * 1024)
        await ws.prepare(request)
        self_id = request.headers.get("X-Self-ID", "")
        conn = OneBotConnection(ws, self_id)
        conn.on_result = bot.on_api_result
        hub.register(conn)
        try:
            async for msg in ws:
                if msg.type not in (WSMsgType.TEXT, WSMsgType.BINARY):
                    continue
                try:
                    raw = msg.data if msg.type is WSMsgType.TEXT else msg.data.decode("utf-8")
                    payload = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    LOG.warning("收到非 JSON 数据，已忽略")
                    continue
                if not isinstance(payload, dict):
                    continue
                if "echo" in payload:  # API 调用结果（文本帧、二进制帧都要处理）
                    conn.resolve(payload)
                    continue
                try:
                    bot.count_event(payload, conn)
                except Exception:  # noqa: BLE001
                    LOG.exception("消息计数出错")
                spawn(payload, conn)
        finally:
            hub.unregister(conn)
            conn.close()
        return ws

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({
            "ok": True,
            "connections": hub.count(),
            "whitelist_enabled": guard.enabled,
            "whitelist_groups": guard.count(),
            "sched_groups": sched.enabled_group_count(),
            "reminder_groups": len(sched.groups_with_reminder()),
        })

    async def pjsk_groups(request: web.Request) -> web.Response:
        """给出图进程读：哪些群开了 PJSK 统计出图。含群号，所以只给本机或带正确 token 的请求。"""
        has_token = bool(str(cfg.get("access_token") or "").strip()) and _authorized(request, cfg)
        if not (_is_loopback(request.remote or "") or has_token):
            return web.Response(status=403, text="forbidden")
        return web.json_response({"groups": bot.pjsk_stats.group_ids()})

    async def guard_loop() -> None:
        interval = float(cfg.get("whitelist_scan_interval") or 0)
        if interval <= 0:
            return
        while True:
            await asyncio.sleep(interval)
            try:
                await bot.scan_whitelist()
            except Exception:  # noqa: BLE001
                LOG.exception("白名单扫描出错")

    async def reminder_loop() -> None:
        """整点前 5 分钟提醒；20 秒一轮，靠 run_reminders 自己判断时间窗。"""
        while True:
            try:
                await bot.run_reminders(int(time.time()))
            except Exception:  # noqa: BLE001
                LOG.exception("整点提醒任务出错")
            await asyncio.sleep(20)

    async def daily_loop() -> None:
        """每分钟看一眼是不是换日了。"""
        while True:
            try:
                await bot.run_daily()
            except Exception:  # noqa: BLE001
                LOG.exception("换日班表任务出错")
            await asyncio.sleep(60)

    async def stats_loop() -> None:
        """收发计数每分钟落一次盘；顺便问一次协议端的账号级已发送计数（有的话）。"""
        while True:
            await asyncio.sleep(60)
            try:
                await bot.poll_account_sent()
            except Exception:  # noqa: BLE001
                LOG.exception("读取协议端状态出错")
            try:      # 文件很小，直接在主线程写：丢到工作线程会和正在进行的计数抢同一份数据
                bot.stats.flush()
                bot.usage.flush()
            except Exception:  # noqa: BLE001
                LOG.exception("写消息统计出错")

    async def on_startup(app: web.Application) -> None:
        app["guard_task"] = asyncio.create_task(guard_loop())
        app["stats_task"] = asyncio.create_task(stats_loop())
        app["reminder_task"] = asyncio.create_task(reminder_loop())
        app["daily_task"] = asyncio.create_task(daily_loop())
        LOG.info(
            "群白名单：%s（%d 个群，扫描间隔 %ss）",
            "开启" if guard.enabled else "关闭", guard.count(),
            cfg.get("whitelist_scan_interval"),
        )

    async def on_cleanup(app: web.Application) -> None:
        for key in ("guard_task", "reminder_task", "daily_task", "stats_task"):
            task = app.get(key)
            if task:
                task.cancel()
        bot.stats.flush()
        bot.usage.flush()
        _WORKER.shutdown(wait=False)

    app = web.Application()
    app["config"] = cfg
    app["state"] = state
    app["hub"] = hub
    app["bot"] = bot
    app["guard"] = guard
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    paths = {str(cfg.get("ws_path") or "/onebot/v11/ws"), "/ws"}
    for path in paths:
        app.router.add_get(path, ws_handler)
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_get("/pjsk/groups", pjsk_groups)
    return app


async def _safe_handle(bot: PlateBot, payload: Dict[str, Any], conn: OneBotConnection) -> None:
    try:
        await bot.dispatch(payload, conn)
    except Exception:  # noqa: BLE001
        LOG.exception("处理事件时出错：%s", payload.get("post_type"))


def main() -> None:
    parser = argparse.ArgumentParser(description="QQ 群车牌检测机器人（OneBot v11 反向 WS）")
    parser.add_argument("-c", "--config", default=str(BASE_DIR / "config.json"))
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    args = parser.parse_args()

    cfg = load_config(Path(args.config))
    if args.host:
        cfg["host"] = args.host
    if args.port:
        cfg["port"] = args.port

    logging.basicConfig(
        level=getattr(logging, str(cfg.get("log_level", "INFO")).upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    def data_path(key: str, default: str) -> Path:
        """配置里的文件路径：相对路径一律相对 main.py 所在目录。"""
        path = Path(str(cfg.get(key) or default))
        return path if path.is_absolute() else BASE_DIR / path

    state = StateStore(data_path("state_file", "state.json"))
    guard = GroupGuard(data_path("whitelist_file", "whitelist.json"))
    admins = AdminStore(data_path("admins_file", "admins.json"),
                        seed=cfg.get("super_admins") or [])
    sched = SchedDB(data_path("sched_db_file", "sched.db"),
                    default_capacity=int(cfg.get("sched_default_capacity") or 5))

    owners = {str(x).strip() for x in (cfg.get("owners") or []) if str(x).strip()}
    owners |= {str(x).strip() for x in (cfg.get("protected_admins") or []) if str(x).strip()}
    # bot 主由配置决定，不该混在「被添加的管理员」名单里（否则 /adminlist 会重复显示）
    stale = [qq for qq in admins.listing() if qq in owners]
    if stale:
        for qq in stale:
            admins.remove(qq)
        admins.save_sync()  # 事件循环还没起，直接同步落盘
        LOG.info("已把 bot 主 %s 从 admins.json 移出（由 owners/protected_admins 管辖）",
                 "、".join(stale))

    hub = ConnectionHub()
    app = create_app(cfg, state, hub, guard, admins, sched)

    if not Path(args.config).exists():
        LOG.warning("找不到配置文件 %s，按默认值运行（参考 config.example.json）", args.config)
    LOG.info("反向 WS 监听 ws://%s:%s%s", cfg["host"], cfg["port"], cfg.get("ws_path"))
    if not str(cfg.get("access_token") or "").strip() and not _is_loopback(str(cfg["host"])):
        LOG.warning("!!! 未设置 access_token 且监听 %s：任何能访问 %s 端口的人都能冒充 OneBot "
                    "伪造事件（包括冒充 bot 主）。请在 config.json 设置 access_token，"
                    "或把 host 改成 127.0.0.1 / docker 网桥地址。", cfg["host"], cfg["port"])
    if not owners:
        LOG.warning("没有配置 bot 主：在 config.json 的 owners 填上自己的 QQ，否则没人能用管理指令")
    LOG.info("bot 主 %s；bot 管理员 %d 人：%s", "、".join(sorted(owners)) or "未配置",
             admins.count(), "、".join(admins.listing()) or "无")
    LOG.info("排表库 %s（已开启 %d 个群，%d 个群开了整点提醒）", sched.path,
             sched.enabled_group_count(), len(sched.groups_with_reminder()))
    web.run_app(app, host=str(cfg["host"]), port=int(cfg["port"]), print=None)


if __name__ == "__main__":
    main()
