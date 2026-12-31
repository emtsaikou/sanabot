#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中二曲库（官方数据源，含最新 Mate 版本）：musicId + 难度 → 定数/等级/版本，并下载曲绘。

数据源（公开、免 token、更新快）：
  * 歌名/曲师/封面文件名/各难度等级：SEGA 官方 ``chunithm.sega.jp/storage/json/music.json``
  * 定数/版本/BPM/物量：``reiwa.f5.si/chunithm_record.json``（含 Mate 定数）
  * 曲绘：``new.chunithm-net.com/chuni-mobile/html/mobile/img/`` + 封面文件名

两源按「封面文件名(sega.image 去 .jpg == reiwa.img) + 难度」合并，过滤 World's End。
N20 的「当前版本」= reiwa 里 release 最新的 version 名（如 "Mate"）。
缓存合成库到磁盘（24h TTL + 失败退避），曲绘命中后永久缓存。不依赖第三方库（除 aiohttp）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple

LOG = logging.getLogger("plate-bot.chuni")

SEGA_MUSIC_URL = "https://chunithm.sega.jp/storage/json/music.json"
REIWA_URL = "https://reiwa.f5.si/chunithm_record.json"
JACKET_BASE = "https://new.chunithm-net.com/chuni-mobile/html/mobile/img/"
DIFF_NAMES = ("BAS", "ADV", "EXP", "MAS", "ULT")
SEGA_LEV = ("lev_bas", "lev_adv", "lev_exp", "lev_mas", "lev_ult")
JPEG_MAGIC = b"\xff\xd8\xff"

FetchBytes = Callable[[str, float], Awaitable[Tuple[int, bytes]]]


async def _aiohttp_fetch(url: str, timeout: float) -> Tuple[int, bytes]:
    from aiohttp import ClientSession, ClientTimeout
    async with ClientSession(timeout=ClientTimeout(total=timeout), trust_env=False) as s:
        async with s.get(url) as r:
            return r.status, await r.read()


class SongDB:
    def __init__(self, cache_path: Path, jacket_dir: Path, *, ttl: float = 86400,
                 timeout: float = 30.0, jacket_timeout: float = 15.0, jacket_concurrency: int = 4,
                 fetch: Optional[FetchBytes] = None) -> None:
        self.cache_path = Path(cache_path)
        self.jacket_dir = Path(jacket_dir)
        self.ttl = ttl
        self.timeout = timeout
        self.jacket_timeout = jacket_timeout
        self._fetch = fetch or _aiohttp_fetch
        self._sem = asyncio.Semaphore(max(1, jacket_concurrency))
        self._by_mid: Dict[int, Dict[str, Any]] = {}
        self._ver_release: Dict[str, int] = {}
        self._loaded_at = 0.0
        self._retry_after = 0.0
        self._missing: Dict[int, float] = {}
        if self.cache_path.exists():
            try:
                self._load_cache(json.loads(self.cache_path.read_text("utf-8")))
                self._loaded_at = self.cache_path.stat().st_mtime
            except Exception:  # noqa: BLE001
                LOG.exception("读取合成曲库缓存失败（%s）", self.cache_path)

    # -- 缓存（合成库） -------------------------------------------------- #
    def _load_cache(self, data: Dict[str, Any]) -> None:
        vr = {str(k): int(v) for k, v in (data.get("version_release") or {}).items()}
        songs = data.get("songs") or {}
        by_mid: Dict[int, Dict[str, Any]] = {}
        for k, v in songs.items():
            try:
                by_mid[int(k)] = {
                    "title": str(v.get("title") or "?"),
                    "image": str(v.get("image") or ""),
                    "charts": {int(li): (float(c[0]), str(c[1])) for li, c in (v.get("charts") or {}).items()},
                    "levels": {int(li): str(lv) for li, lv in (v.get("levels") or {}).items()},
                }
            except (TypeError, ValueError):
                continue
        if by_mid:
            self._by_mid = by_mid
            self._ver_release = vr

    def _dump_cache(self) -> Dict[str, Any]:
        return {"version_release": self._ver_release, "songs": {
            str(mid): {"title": m["title"], "image": m["image"],
                       "charts": {str(li): [c[0], c[1]] for li, c in m["charts"].items()},
                       "levels": {str(li): lv for li, lv in m["levels"].items()}}
            for mid, m in self._by_mid.items()}}

    # -- 合并两源 -------------------------------------------------------- #
    @staticmethod
    def _merge(sega: List[Dict[str, Any]], reiwa: List[Dict[str, Any]]) -> Tuple[Dict[int, Dict[str, Any]], Dict[str, int]]:
        img_diff: Dict[Tuple[str, str], Tuple[float, str]] = {}
        rel_ver: Dict[str, int] = {}
        for r in reiwa:
            img = str(r.get("img") or "")
            d = str(r.get("diff") or "")
            ver = str(r.get("version") or "")
            try:
                const = float(r.get("const"))
            except (TypeError, ValueError):
                continue
            img_diff[(img, d)] = (const, ver)
            try:
                rel_ver[ver] = max(rel_ver.get(ver, 0), int(r.get("release") or 0))
            except (TypeError, ValueError):
                pass
        by_mid: Dict[int, Dict[str, Any]] = {}
        for s in sega:
            if s.get("we_kanji") or s.get("we_star"):   # World's End 过滤
                continue
            try:
                mid = int(s["id"])
            except (KeyError, TypeError, ValueError):
                continue
            image = str(s.get("image") or "")
            img = image[:-4] if image.lower().endswith(".jpg") else image
            charts: Dict[int, Tuple[float, str]] = {}
            levels: Dict[int, str] = {}
            for li, (dname, levkey) in enumerate(zip(DIFF_NAMES, SEGA_LEV)):
                cd = img_diff.get((img, dname))
                if cd:
                    charts[li] = cd
                lev = str(s.get(levkey) or "")
                if lev:
                    levels[li] = lev
            if charts:
                by_mid[mid] = {"title": str(s.get("title") or "?"), "image": image,
                               "charts": charts, "levels": levels}
        return by_mid, rel_ver

    async def ensure(self) -> None:
        now = time.time()
        if self._by_mid and now - self._loaded_at < self.ttl:
            return
        if now < self._retry_after:
            return
        try:
            s1, sega_raw = await self._fetch(SEGA_MUSIC_URL, self.timeout)
            s2, reiwa_raw = await self._fetch(REIWA_URL, self.timeout)
            if s1 != 200 or s2 != 200 or not sega_raw or not reiwa_raw:
                LOG.warning("曲库源拉取异常 sega=%s reiwa=%s", s1, s2)
                raise RuntimeError("fetch failed")
            sega = json.loads(sega_raw.decode("utf-8", "replace"))
            reiwa = json.loads(reiwa_raw.decode("utf-8-sig", "replace"))   # reiwa 带 BOM
            by_mid, relver = self._merge(sega, reiwa)
            if not by_mid:
                raise RuntimeError("merge empty")
            self._by_mid, self._ver_release, self._loaded_at = by_mid, relver, now
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._dump_cache(), ensure_ascii=False), "utf-8")
            tmp.replace(self.cache_path)
            LOG.info("曲库已更新：%d 首，%d 个版本", len(by_mid), len(relver))
            return
        except Exception as exc:  # noqa: BLE001
            LOG.warning("曲库更新失败：%s", exc)
        self._retry_after = now + 300

    # -- 查询 ------------------------------------------------------------ #
    @property
    def ready(self) -> bool:
        return bool(self._by_mid)

    @property
    def version_release(self) -> Dict[str, int]:
        """版本名 → 该版本最新谱面的 release 时间戳（用于判断版本新旧）。"""
        return self._ver_release

    def info(self, mid: Any, level_index: Any) -> Optional[Tuple[str, str, float, str]]:
        """(title, 等级字符串, 定数, 版本名)；查不到返回 None。"""
        m = self._by_mid.get(int(mid))
        if not m:
            return None
        c = m["charts"].get(int(level_index))
        if not c:
            return None
        const, ver = c
        return m["title"], m["levels"].get(int(level_index), ""), const, ver

    def _image(self, mid: int) -> str:
        m = self._by_mid.get(int(mid))
        return m["image"] if m else ""

    # -- 曲绘（chunithm-net 官方） --------------------------------------- #
    def jacket_path(self, mid: int) -> Path:
        return self.jacket_dir / "{}.jpg".format(int(mid))

    async def jackets(self, mids: Iterable[int]) -> Dict[int, Path]:
        want = sorted({int(m) for m in mids})
        out: Dict[int, Path] = {}
        todo: List[int] = []
        now = time.time()
        for mid in want:
            p = self.jacket_path(mid)
            if p.exists() and p.stat().st_size > 0:
                out[mid] = p
            elif now - self._missing.get(mid, 0) > 6 * 3600:
                todo.append(mid)
        if todo:
            results = await asyncio.gather(*(self._download(mid) for mid in todo))
            for mid, ok in zip(todo, results):
                if ok:
                    out[mid] = self.jacket_path(mid)
        return out

    async def _download(self, mid: int) -> bool:
        image = self._image(mid)
        if not image:
            return False
        async with self._sem:
            try:
                status, data = await self._fetch(JACKET_BASE + image, self.jacket_timeout)
            except Exception as exc:  # noqa: BLE001  慢/断：不记负缓存，下次再试
                LOG.info("曲绘下载失败（mid=%s）：%s", mid, exc or type(exc).__name__)
                return False
            if status == 404:
                self._missing[mid] = time.time()
                return False
            if status != 200 or not data.startswith(JPEG_MAGIC):
                return False
            path = self.jacket_path(mid)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".part")
            tmp.write_bytes(data)
            os.replace(tmp, path)
            return True
