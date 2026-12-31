#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rinNET（AquaDX 系私服）机台协议查分数据层。

链路（全部实测验证）：
  卡号(20位 access code) --aimedb(TCP 22345, AES-128-ECB "Copyright(C)SEGA")--> extId
  PowerOn(keychip) --> title_url  http://host/ChusanServlet/{ver}/{keychip}/
  POST {title}/ChuniServlet/{API}  (明文 JSON + deflate) --> 游戏数据

四个关键坑（都已解决，改前先看）：
  1. 路径有两层：/ChusanServlet/{ver}/{keychip}/ChuniServlet/{API}  —— 少中间一层就 404
  2. ChuniServlet 请求/响应走 zlib deflate，**title 层不加密**（之前误判成要 AES，是错的）
  3. ChuniServlet 参数**必须全是字符串**，传整数 → HTTP 500
  4. 卡号 ≠ userId：要经 aimedb 换 extId（portal 的 No.xxxx 是账号号，不是 extId）

keychip / aimedb 都是 permissive（不严格校验 keychip），bot 用一个固定 keychip 即可。
不依赖第三方库：内置纯 Python AES-128（aimedb 偶尔调用，性能足够）。
"""
from __future__ import annotations

import base64
import json
import logging
import random
import socket
import struct
import zlib
from typing import Any, Dict, List

LOG = logging.getLogger("plate-bot.rin")

AIMEDB_KEY = b"Copyright(C)SEGA"   # SEGA aimedb 固定 AES-128-ECB key（公开）


class RinError(Exception):
    """可直接回群的错误。kind: not_found（卡号没注册）/ empty（没成绩）/ network（连不上/超时/异常）"""
    def __init__(self, message: str, kind: str = "network") -> None:
        super().__init__(message)
        self.kind = kind


# --------------------------------------------------------------------------- #
# 纯 Python AES-128（仅 ECB 单块，供 aimedb 用；无第三方依赖）
# --------------------------------------------------------------------------- #
_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d8311504c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f8453d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa851a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d197360814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df8ca1890dbfe6426841992d0fb054bb16")
_INV_SBOX = bytearray(256)
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i
_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1b, 0x36]


def _xtime(a: int) -> int:
    a <<= 1
    return (a ^ 0x11b) & 0xff if a & 0x100 else a


def _mul(a: int, b: int) -> int:
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        b >>= 1
        a = _xtime(a)
    return p & 0xff


def _expand_key(key: bytes) -> List[List[int]]:
    assert len(key) == 16
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[b] for b in t]
            t[0] ^= _RCON[i // 4 - 1]
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    return w


def _aes_block(block: bytes, rk: List[List[int]], decrypt: bool) -> bytes:
    s = [[block[r + 4 * c] for c in range(4)] for r in range(4)]  # state[row][col]

    def add_rk(rnd):
        for c in range(4):
            for r in range(4):
                s[r][c] ^= rk[rnd * 4 + c][r]

    if not decrypt:
        add_rk(0)
        for rnd in range(1, 11):
            for r in range(4):
                for c in range(4):
                    s[r][c] = _SBOX[s[r][c]]
            for r in range(1, 4):
                s[r] = s[r][r:] + s[r][:r]
            if rnd != 10:
                for c in range(4):
                    col = [s[r][c] for r in range(4)]
                    s[0][c] = _mul(col[0], 2) ^ _mul(col[1], 3) ^ col[2] ^ col[3]
                    s[1][c] = col[0] ^ _mul(col[1], 2) ^ _mul(col[2], 3) ^ col[3]
                    s[2][c] = col[0] ^ col[1] ^ _mul(col[2], 2) ^ _mul(col[3], 3)
                    s[3][c] = _mul(col[0], 3) ^ col[1] ^ col[2] ^ _mul(col[3], 2)
            add_rk(rnd)
    else:
        add_rk(10)
        for rnd in range(9, -1, -1):
            for r in range(1, 4):
                s[r] = s[r][-r:] + s[r][:-r]
            for r in range(4):
                for c in range(4):
                    s[r][c] = _INV_SBOX[s[r][c]]
            add_rk(rnd)
            if rnd != 0:
                for c in range(4):
                    col = [s[r][c] for r in range(4)]
                    s[0][c] = _mul(col[0], 14) ^ _mul(col[1], 11) ^ _mul(col[2], 13) ^ _mul(col[3], 9)
                    s[1][c] = _mul(col[0], 9) ^ _mul(col[1], 14) ^ _mul(col[2], 11) ^ _mul(col[3], 13)
                    s[2][c] = _mul(col[0], 13) ^ _mul(col[1], 9) ^ _mul(col[2], 14) ^ _mul(col[3], 11)
                    s[3][c] = _mul(col[0], 11) ^ _mul(col[1], 13) ^ _mul(col[2], 9) ^ _mul(col[3], 14)
    return bytes(s[r][c] for c in range(4) for r in range(4))


def aes128_ecb_encrypt(data: bytes, key: bytes = AIMEDB_KEY) -> bytes:
    rk = _expand_key(key)
    return b"".join(_aes_block(data[i:i + 16], rk, False) for i in range(0, len(data), 16))


def aes128_ecb_decrypt(data: bytes, key: bytes = AIMEDB_KEY) -> bytes:
    rk = _expand_key(key)
    return b"".join(_aes_block(data[i:i + 16], rk, True) for i in range(0, len(data), 16))


# --------------------------------------------------------------------------- #
# aimedb: access code -> extId
# --------------------------------------------------------------------------- #
def _build_lookup(access_code: str, keychip: str, type_: int = 0x04) -> bytes:
    buf = bytearray(0x30)
    struct.pack_into("<H", buf, 0x00, 0xa13e)              # magic
    struct.pack_into("<H", buf, 0x02, 0x3087)              # version
    struct.pack_into("<H", buf, 0x04, type_)               # type (0x04=lookup)
    struct.pack_into("<H", buf, 0x06, len(buf))            # length
    struct.pack_into("<H", buf, 0x08, 0)                   # status
    buf[0x0a:0x10] = b"SDHD\x00\x00"                       # gameId
    struct.pack_into("<I", buf, 0x10, 0)                   # storeId
    buf[0x14:0x20] = keychip.encode()[:12].ljust(12, b"\x00")
    buf[0x20:0x2a] = bytes.fromhex(access_code)            # luid (10 bytes)
    return bytes(buf)


def lookup_extid(access_code: str, keychip: str, host: str, port: int = 22345,
                 timeout: float = 10.0) -> int:
    """同步 aimedb 查询：20 位卡号 -> extId（0 表示卡号未注册）。bot 侧请用 offload 包起来。"""
    code = (access_code or "").strip()
    if len(code) != 20 or not all(c in "0123456789abcdefABCDEF" for c in code):
        raise RinError("卡号格式不对（应为 20 位数字）。", "not_found")
    pkt = aes128_ecb_encrypt(_build_lookup(code, keychip))
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        s.sendall(pkt)
        data = b""
        while len(data) < 0x130:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
    except OSError as exc:
        raise RinError("连不上 rinNET 的 aimedb，稍后再试。", "network") from exc
    finally:
        s.close()
    if len(data) < 0x28:
        raise RinError("aimedb 响应异常，稍后再试。", "network")
    dec = aes128_ecb_decrypt(data[:len(data) // 16 * 16])
    ext = struct.unpack_from("<Q", dec, 0x20)[0]
    return int(ext)


# --------------------------------------------------------------------------- #
# ChuniServlet: PowerOn + 读数据
# --------------------------------------------------------------------------- #
def split_b30_n20(charts: List[Any], version_release: Dict[str, int], floor: str = ""):
    """[(rating, 版本, Chart)] → (b30, n20, 当前版本)。当前版本的谱面只进 N20，下个版本起才进 B30。

    当前版本 = 玩家打过的谱面里 release 最新的版本（曲库跟日服走，会比 rin 快，不能直接取曲库最新），
    但不早于 floor：没打过新曲的玩家，不能把上个版本误当成当前版本。
    """
    vers = {v for _ra, v, _c in charts if v}
    if floor in version_release:
        vers.add(floor)
    cur = max(vers, key=lambda v: version_release.get(v, 0)) if vers else ""
    ranked = sorted(charts, key=lambda x: -x[0])
    b30 = [c for _ra, v, c in ranked if not cur or v != cur][:30]
    n20 = [c for _ra, v, c in ranked if cur and v == cur][:20]
    return b30, n20, cur


class ChuniRin:
    def __init__(self, *, allnet_host: str = "aqua.naominet.live", keychip: str = "A69E01A8888",
                 ver: str = "2.50", current_version: str = "Mate", aimedb_port: int = 22345, timeout: float = 20.0) -> None:
        self.base = "http://{}".format(allnet_host.rstrip("/"))
        self.host = allnet_host
        self.keychip = keychip
        self.ver = ver
        self.current_version = current_version      # rin 至少已运营到的版本，见 split_b30_n20
        self.aimedb_port = aimedb_port
        self.timeout = timeout

    # -- 卡号 -> extId（同步，bot 用 offload 调） ------------------------ #
    def lookup_extid(self, access_code: str) -> int:
        ext = lookup_extid(access_code, self.keychip, self.host, self.aimedb_port, min(self.timeout, 10.0))
        if ext <= 0:
            raise RinError("这个卡号在 rinNET 上没找到（没注册过机台？）。", "not_found")
        return ext

    # -- PowerOn + ChuniServlet 调用（async） --------------------------- #
    async def _power_on(self, session) -> str:
        body = ("game_id=SDHD&ver={}&serial={}&ip=127.0.0.1&encode=UTF-8"
                "&format_ver=3&hops=1&token={}").format(self.ver, self.keychip, random.randint(0, 2**32 - 1))
        data = base64.b64encode(zlib.compress(body.encode()))
        async with session.post(self.base + "/sys/servlet/PowerOn", data=data,
                                headers={"User-Agent": "Aqua/1.0",
                                         "Content-Type": "application/x-www-form-urlencoded",
                                         "Pragma": "DFI"}) as r:
            raw = await r.read()
        try:
            text = (zlib.decompress(base64.b64decode(raw))).decode()
        except (ValueError, zlib.error):
            text = raw.decode("utf-8", "replace")
        params = dict(kv.split("=", 1) for kv in text.strip().split("&") if "=" in kv)
        uri = params.get("uri")
        if not uri:
            raise RinError("rinNET PowerOn 没返回地址，稍后再试。", "network")
        return uri.rstrip("/") + "/"

    async def _call(self, session, title_url: str, endpoint: str, data: Dict[str, Any]) -> Any:
        payload = zlib.compress(json.dumps(data).encode())
        async with session.post(title_url + "ChuniServlet/" + endpoint, data=payload,
                                headers={"Content-Type": "application/json",
                                         "Content-Encoding": "deflate"}) as r:
            status = r.status
            raw = await r.read()
        try:
            body = raw if raw.lstrip().startswith(b"{") else zlib.decompress(raw)
            return status, (json.loads(body) if body.strip() else {})
        except (ValueError, zlib.error):
            return status, {}

    async def read_profile(self, ext_id: Any) -> Dict[str, Any]:
        """返回 {name, rating, highest_rating, level, play_count}。"""
        from aiohttp import ClientSession, ClientTimeout
        uid = str(ext_id)
        async with ClientSession(timeout=ClientTimeout(total=self.timeout), trust_env=False) as s:
            title = await self._power_on(s)
            code, d = await self._call(s, title, "GetUserDataApi", {"userId": uid})
            u = d.get("userData") if isinstance(d, dict) else None
            if not u:
                raise RinError("rinNET 上这个号没有游戏数据。", "empty")
            return {
                "name": str(u.get("userName") or "?"),
                "rating": int(u.get("playerRating") or 0),
                "highest_rating": int(u.get("highestRating") or 0),
                "level": int(u.get("level") or 0),
                "play_count": int(u.get("playCount") or 0),
            }

    async def read_records(self, ext_id: Any) -> List[Dict[str, Any]]:
        """分页读全部谱面成绩。返回 [{music_id, level_index, score, full_combo, all_justice, rank}]。"""
        from aiohttp import ClientSession, ClientTimeout
        uid = str(ext_id)
        out: List[Dict[str, Any]] = []
        async with ClientSession(timeout=ClientTimeout(total=self.timeout), trust_env=False) as s:
            title = await self._power_on(s)
            next_index = 0
            for _ in range(80):  # 安全上限：80 页 * 30 组
                code, d = await self._call(s, title, "GetUserMusicApi",
                                           {"userId": uid, "maxCount": "30", "nextIndex": str(next_index)})
                if code != 200 or not isinstance(d, dict):
                    if not out:
                        raise RinError("读取 rinNET 成绩失败（HTTP {}）。".format(code), "network")
                    break
                for grp in (d.get("userMusicList") or []):
                    for m in (grp.get("userMusicDetailList") or []):
                        try:
                            out.append({
                                "music_id": int(m["musicId"]),
                                "level_index": int(m.get("level") or 0),
                                "score": int(m.get("scoreMax") or 0),
                                "full_combo": str(m.get("isFullCombo")).lower() in ("true", "1"),
                                "all_justice": str(m.get("isAllJustice")).lower() in ("true", "1"),
                                "rank": int(m.get("scoreRank") or 0),
                            })
                        except (KeyError, TypeError, ValueError):
                            continue
                ni = d.get("nextIndex")
                if ni in (None, -1, "-1", 0, "0"):
                    break
                try:
                    next_index = int(ni)
                except (TypeError, ValueError):
                    break
        if not out:
            raise RinError("rinNET 上这个号还没有成绩。", "empty")
        return out

    async def build_b50(self, ext_id: Any, songdb: Any, *, updated: str = "", source: str = "rinNET"):
        """读档 + 查定数 → B50（旧曲 B30 + 当前版本新曲 N20）。返回 (B50, stats)。
        Chart 不带曲绘，由调用方补。"""
        from b50_image import B50, Chart, chart_rating, trunc2
        prof = await self.read_profile(ext_id)
        recs = await self.read_records(ext_id)
        charts = []  # (ra, version, Chart)
        for r in recs:
            info = songdb.info(r["music_id"], r["level_index"])
            if not info:
                continue
            title, level, ds, ver = info
            ra = trunc2(chart_rating(ds, r["score"]))
            fc = "alljustice" if r["all_justice"] else ("fullcombo" if r["full_combo"] else "")
            charts.append((ra, ver, Chart(title=title, mid=r["music_id"], level_index=r["level_index"],
                                          level=level, ds=ds, score=r["score"], ra=ra, fc=fc)))
        if not charts:      # 有成绩却一首都对不上 = 曲库没拉到，别画一张 0 分的图
            raise RinError("曲库暂时拉不到，稍后再试。", "network")
        b30, n20, cur = split_b30_n20(charts, getattr(songdb, "version_release", {}), self.current_version)
        b50 = B50(name=prof["name"], b30=b30, n20=n20, updated=updated, source=source,
                  jacket_source="CHUNITHM-NET")
        stats = {"total": len(recs), "matched": len(charts), "missing": len(recs) - len(charts),
                 "rating": prof["rating"], "highest": prof["highest_rating"], "current_version": cur}
        return b50, stats
