#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""/status 离线测试：收发计数（含落盘/上报模式切换）、/proc 指标、格式化、状态卡出图。不联网。"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bot_stats as bs  # noqa: E402
from bot_stats import MessageStats  # noqa: E402

ok = fail = 0


def check(cond: bool, name: str, detail: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
        print("PASS ", name)
    else:
        fail += 1
        print("FAIL ", name, detail)


tmp = Path(tempfile.mkdtemp(prefix="status-"))

print("== 1. 收发计数 ==")
p = tmp / "stats.json"
st = MessageStats(p)
check(st.since == date.today().isoformat(), "首次运行 since = 今天", st.since)
check(st.flush() and p.exists(), "首次运行就落盘（记下 since）")
for _ in range(5):
    st.note_recv()
st.note_api_sent("send_group_msg")
st.note_api_sent("send_group_forward_msg")
st.note_api_sent("get_group_list")          # 不是发送接口
check(st.total == {"recv": 5, "sent": 2}, "收 5 / 发 2（非发送接口不计）", str(st.total))
check(st.today() == {"recv": 5, "sent": 2}, "今日计数", str(st.today()))
st.note_recv("2026-01-01")
check(st.today() == {"recv": 5, "sent": 2} and st.total["recv"] == 6, "别的日子只进累计不进今日")
check(st.flush(), "有改动时落盘")
check(not st.flush(), "没改动时不重复写")
st2 = MessageStats(p)
check(st2.total == st.total and st2.today() == st.today() and st2.since == st.since, "重启后读回一致")

print("== 2. 协议端上报自身消息 → 改数上报，不重复计 ==")
st3 = MessageStats(tmp / "s3.json")
st3.note_api_sent("send_group_msg")
st3.note_self_message()
st3.note_api_sent("send_group_msg")          # 已切上报模式，API 不再计
st3.note_self_message()
check(st3.self_report, "进入上报模式")
check(st3.total["sent"] == 3, "切换前 API 1 条 + 上报 2 条 = 3", str(st3.total))
st3.flush()
check(MessageStats(tmp / "s3.json").self_report, "上报模式会落盘")

print("== 2b. 协议端账号级已发送计数 → 按增量算整个账号 ==")
check(bs.account_sent_from_status({"online": True, "good": True}) is None, "没有计数 → None")
check(bs.account_sent_from_status({"stat": {"message_sent": 120}}) == 120, "snake_case stat.message_sent")
check(bs.account_sent_from_status({"stat": {"MessageSent": 7}}) == 7, "go-cqhttp 风格 stat.MessageSent")
check(bs.account_sent_from_status({"stat": {"message_sent": True}}) is None, "布尔不算")
check(bs.account_sent_from_status(None) is None, "data 为空")
sa = MessageStats(tmp / "sa.json")
sa.note_api_sent("send_group_msg")
check(sa.scope == "本 bot" and sa.total["sent"] == 1, "默认只数本 bot")
check(sa.note_account_sent_total(1000) == 0 and sa.scope == "整个账号", "第一次只当基线，口径切到整个账号")
sa.note_api_sent("send_group_msg")
check(sa.total["sent"] == 1, "账号计数模式下 API 发送不再重复计")
check(sa.note_account_sent_total(1012) == 12 and sa.total["sent"] == 13, "增量 12 记进发出")
check(sa.note_account_sent_total(5) == 5 and sa.total["sent"] == 18, "计数变小 = 协议端重启，从 0 重算")
sa.flush()
sb = MessageStats(tmp / "sa.json")
check(sb.account_stat and sb.scope == "整个账号", "账号计数模式落盘")
check(sb.note_account_sent_total(999) == 0, "重启后第一次重新取基线（不把登录以来的总数一次性灌进来）")

print("== 3. 旧数据裁剪 ==")
st4 = MessageStats(tmp / "s4.json", keep_days=10)
old = (date.today() - timedelta(days=30)).isoformat()
st4.note_recv(old)
st4.note_recv()
st4.flush()
raw = json.loads((tmp / "s4.json").read_text("utf-8"))
check(old not in raw["days"] and date.today().isoformat() in raw["days"], "超过 keep_days 的日计数被裁掉")
check(raw["total"]["recv"] == 2, "累计不受裁剪影响", str(raw["total"]))

print("== 4. 坏文件不崩 ==")
bad = tmp / "bad.json"
bad.write_text("{not json", "utf-8")
st5 = MessageStats(bad)
check(st5.total == {"recv": 0, "sent": 0}, "坏文件当作从 0 开始")

print("== 5. 服务器指标 ==")
a = bs.cpu_times()
import time  # noqa: E402
time.sleep(0.2)
b = bs.cpu_times()
pct = bs.cpu_percent(a, b)
check(pct is not None and 0 <= pct <= 100, "CPU 占用 0~100", str(pct))
check(bs.cpu_percent(None, b) is None and bs.cpu_percent(b, b) is None, "采样无效返回 None")
mem = bs.meminfo()
check(mem is not None and 0 < mem[0] < mem[1], "内存 已用 < 总量", str(mem))
dk = bs.disk("/")
check(dk is not None and 0 < dk[0] < dk[1], "磁盘 已用 < 总量", str(dk))
check(bs.loadavg() is not None and len(bs.loadavg()) == 3, "负载三个值")
check((bs.system_uptime() or 0) > 0, "系统运行时长 > 0")
check((bs.process_rss() or 0) > 1 << 20, "进程内存 > 1MB", str(bs.process_rss()))
check(bool(bs.os_name()), "系统名", bs.os_name())

print("== 6. 格式化 ==")
check(bs.fmt_duration(None) == "—", "None → —")
check(bs.fmt_duration(30) == "不到1分钟", "30 秒", bs.fmt_duration(30))
check(bs.fmt_duration(8 * 60 + 5) == "8分钟", "8 分钟", bs.fmt_duration(485))
check(bs.fmt_duration(5 * 3600 + 12 * 60) == "5小时12分", "5 小时 12 分", bs.fmt_duration(18720))
check(bs.fmt_duration(3 * 86400 + 4 * 3600 + 59) == "3天4小时", "3 天 4 小时")
check(bs.fmt_bytes(None) == "—" and bs.fmt_bytes(512) == "512 B", "字节")
check(bs.fmt_bytes(int(1.5 * (1 << 30))) == "1.5 GB", "1.5 GB", bs.fmt_bytes(int(1.5 * (1 << 30))))
check(bs.fmt_bytes(250 * (1 << 30)) == "250 GB", ">=100 不带小数", bs.fmt_bytes(250 * (1 << 30)))
check(bs.days_since(date.today().isoformat()) == 1, "当天算第 1 天")
check(bs.days_since("2026-11-18", date(2026, 12, 17)) == 30, "11-18 → 12-17 是第 30 天")
check(bs.days_since("bad") is None, "坏日期 None")

print("== 7. 状态卡出图 ==")
from PIL import Image  # noqa: E402
from status_image import StatusData, render_status  # noqa: E402

full = StatusData(name="sana", qq="10000", online=True, latency_ms=12, days_online=30,
                  since="2026-11-18", run_secs=100000, conn_secs=90000, impl="LLOneBot 8.2.1",
                  groups=96, friends=200, whitelist=88, msg_today=(1834, 57), msg_total=(23891, 812),
                  stats_since="2026-12-17", cpu=37.5, cores=4, load=(0.1, 0.2, 0.3),
                  mem=(1 << 30, 4 << 30), disk=(9 << 30, 40 << 30), sys_uptime=5e6, os_name="Ubuntu",
                  rss=80 << 20, python="3.12.3",
                  features=[("排表开启", "3 个群"), ("车牌检测开启", "4 个群"), ("中二绑定", "5 人")],
                  generated="2026-12-17 14:03")
out = render_status(tmp / "full.png", full)
im = Image.open(out)
check(im.size[0] == 2000 and 1500 < im.size[1] < 2200, "完整数据出图 2000 宽", str(im.size))
check(out.stat().st_size < 1_500_000, "PNG < 1.5MB", str(out.stat().st_size))
colors = set(c for _n, c in (im.convert("RGB").getcolors(1 << 22) or []))
check((255, 221, 68) in colors, "头部柠檬黄 #ffdd44")
check((43, 182, 115) in colors, "在线绿点 / 低占用绿条 #2bb673")

empty = StatusData(name="", qq="", online=False)
out2 = render_status(tmp / "empty.png", empty)
check(Image.open(out2).size[0] == 2000, "全部拿不到（None）也能出图")
colors2 = set(c for _n, c in (Image.open(out2).convert("RGB").getcolors(1 << 22) or []))
check((232, 54, 79) in colors2, "离线是红点 #e8364f")

hot = StatusData(name="x" * 80, qq="1", cpu=95, mem=(9, 10), disk=(7, 10))
out3 = render_status(tmp / "hot.png", hot)
colors3 = set(c for _n, c in (Image.open(out3).convert("RGB").getcolors(1 << 22) or []))
check((232, 54, 79) in colors3 and (240, 160, 32) in colors3, "高占用红条 / 中占用橙条")

# 坏头像文件 → 退回首字母圆，不崩
badav = tmp / "bad.jpg"
badav.write_bytes(b"not an image")
full.avatar = badav
check(render_status(tmp / "badav.png", full).exists(), "坏头像不崩（画首字母）")

print(f"\n断言通过 {ok}，失败 {fail}")
sys.exit(1 if fail else 0)
