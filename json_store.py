#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JSON 数据文件的公共读写：原子写入 + 损坏时先留底。

各数据文件读取失败时都会退回空数据继续跑，下一次保存就会把原文件覆盖掉。
所以读取失败时必须先调用 ``quarantine`` 把原文件另存一份，让人还能手工恢复。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any, Optional

LOG = logging.getLogger("plate-bot.store")


def write_json(path: Path, data: Any, *, indent: Optional[int] = 2,
               separators: Optional[tuple] = None) -> None:
    """先写同目录临时文件再替换，中途崩溃不会留下半个文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent, separators=separators), "utf-8")
    os.replace(tmp, path)


def quarantine(path: Path) -> Optional[Path]:
    """把读不了的数据文件复制成 ``<名字>.corrupt-<时间>``，返回副本路径。在 except 里调用。"""
    backup = path.with_name("{}.corrupt-{}".format(path.name, time.strftime("%Y%m%d-%H%M%S")))
    try:
        shutil.copy2(path, backup)
    except OSError:
        LOG.exception("读取 %s 失败，而且没能留底", path)
        return None
    LOG.exception("读取 %s 失败，原文件已另存为 %s", path, backup.name)
    return backup
