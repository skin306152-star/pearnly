# -*- coding: utf-8 -*-
"""写入撞在单号上时本机立即重试（12-04 照写，A层接手5）。只依赖 ``glbal_mark`` / 标准库：worker 与实测驱动（live_drive）共用同一份。"""
from __future__ import annotations

import random
import re
import time
from typing import Optional

from . import glbal_mark
from .logger import get_logger

log = get_logger(__name__)

# 撞在单号计数器（ISRUN 比对后改）或单号被占（shared_write.Unique：取号之后别人用了 / 正在存）上：本机立即重新计划重试，不回服务端
# 歇 30 秒（12-04 自动补齐连录：Express 每半分钟存一张同簿单，一张最多撞 10 轮约 5 分钟）。撞上时 runner 一个字节没留（或已撤干净），
# 重试只持本机写者锁 PEARNLY.LCK（Express 不用它），等待期间不持任何 Express 也要的锁。别的原因（被独占、结存 / 余额被改）照旧回服务端。
QUICK_RETRIES = 3
QUICK_RETRY_SECONDS = (1.0, 3.0)
# 多栏键（``STKCOD+LOCCOD`` / ``ACCNUM+DEPCOD``）：首建 STLOC / GLBAL 行时 Express 同时首建了同键（code review 1204 第 7 条），重新计划时
# 读到对方那一行、改走按增量加 / 比对后改
_NUMBER_CONFLICT = re.compile(r"ISRUN:\d+:DOCNUM|:(?:DOCNUM|VOUCHER) (?:taken|pending)|:[A-Z0-9_]+(?:\+[A-Z0-9_]+)+ taken")


def number_conflict(res) -> bool:
    from .dbf_writer import ERR_WAITING_LOCK

    return (not res.ok and res.error_code == ERR_WAITING_LOCK and "nothing touched" not in str(res.error or "")
            and bool(_NUMBER_CONFLICT.search(str(res.error or ""))))


def quick_retry(write_once, task_id, *, sleep=None, retries: Optional[int] = None):
    """``write_once()`` → DbfWriteResult；撞在单号上就随机歇 1–3 秒重来，最多 :data:`QUICK_RETRIES` 次。回 (结果, 最后一次的科目余额未标格)。"""
    tries = QUICK_RETRIES if retries is None else retries
    for attempt in range(tries + 1):
        with glbal_mark.collecting() as unmarked:
            res = write_once()
        if attempt == tries or not number_conflict(res):
            return res, unmarked
        pause = random.uniform(*QUICK_RETRY_SECONDS)
        log.info(f"… dbf task {task_id} number taken meanwhile ({res.error}), re-planning in {pause:.1f}s ({attempt + 1}/{tries})")
        (sleep or time.sleep)(pause)
    return res, unmarked
