"""Non-blocking, shared Express catalog refreshes for Companion heartbeats."""

from __future__ import annotations

import ntpath
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

from .catalog_probe import ERR_READ_FAILED, MasterReadFailed, catalog_payload
from .logger import get_logger

log = get_logger(__name__)


@dataclass
class _Refresh:
    running: bool = False
    payload: Optional[Dict[str, Any]] = None
    completed_at: float = 0.0
    error: str = ""
    failed_at: float = 0.0  # 平时那次（心跳）读不到的时刻：:data:`_RETRY_AFTER_FAILURE_S` 内不再起读


_lock = threading.Lock()
_refreshes: dict[str, _Refresh] = {}
_target_refreshes: dict[str, _Refresh] = {}
# 按账套读完的结果只留最近几份（心跳交出去后就用不着了）：一台电脑按账套读几十家客户的账套时，
# 不把每份的整套目录都留在内存里（1.5.1 起云端会按需请读电脑没选的账套）。
_TARGET_KEEP = 4
# 心跳那次读不到主档（12-14 K 起不再报空、整份不交）：隔这么久再读，账套一直读不到时不每拍都整读一遍
_RETRY_AFTER_FAILURE_S = 600.0


def _key(account_dir: str) -> str:
    return ntpath.normcase(
        ntpath.normpath(str(account_dir or "").strip().replace("/", "\\"))
    )


def _stamp(previous: float) -> float:
    """完成时间严格递增:Windows 的 time.time() 精度约 15ms,同一刻度内完成的新快照不能看起来"不更新"。"""
    return max(time.time(), previous + 1e-6)


# 目录读的是账套里的原表（不复制）：读的途中 Express 写了这几张，读到的可能是半截（12-15 账套盯守之后读得更勤）。
# 读前读后各看一眼它们的大小与修改时间，变了就等一会儿重读；不看 STCRD（每开一张单都变，它只用来算记账指纹，差一点无妨）。
STEADY_TABLES = ("ARMAS", "APMAS", "STMAS", "ISTAB", "STLOC", "GLACC", "ISACC")


def _steady(read, account_dir: str, *, sleep=time.sleep):
    """``read()`` 一次，读前读后几张主档表的文件属性一样才算数；不一样等 `express_read.REREAD_WAIT` 秒重读，最多
    `express_read.READS` 次（同整套读 `express_masters.read_masters`），一直在变就交最后一次读到的。"""
    from pathlib import Path

    from . import express_read
    from .express_masters import mark

    folder = Path(account_dir)
    result = None
    for attempt in range(express_read.READS):
        before = mark(folder, STEADY_TABLES)
        result = read()
        if mark(folder, STEADY_TABLES) == before:
            return result
        log.info("catalog read: tables changed while reading, read again: %s", account_dir)
        if attempt < express_read.READS - 1:
            sleep(express_read.REREAD_WAIT)
    return result


def _scan(key: str, account_dir: str) -> None:
    try:
        payload = _steady(lambda: catalog_payload(account_dir), account_dir)
    except MasterReadFailed as failed:
        # 主档读不到：这一拍不带目录（服务端留着上一份），不报空表（12-14 K）
        log.warning("catalog refresh: %s %s: %s", failed.code, failed.table, account_dir)
        payload = None
    except Exception:
        log.exception("catalog refresh failed: %s", account_dir)
        payload = None
    with _lock:
        refresh = _refreshes.get(key)
        if refresh is None:
            return
        refresh.running = False
        refresh.payload = payload
        refresh.completed_at = _stamp(refresh.completed_at) if payload is not None else 0.0
        refresh.failed_at = 0.0 if payload is not None else time.time()


def _scan_target(key: str, account_dir: str) -> None:
    error = ""
    try:
        from .account_probe import chart_accounts_payload

        # 完整目录(含记账指纹、可选存货科目组):推到非默认账套时服务端按这份做库存检查
        # (用户 2026-09-27;以前只读商品 / 客户,库存检查拿不到这两样)。
        # 主档或科目表读不到:整份不交、按原因码回失败(12-14 K:Express 占着账套时三张主档吞成 0 条、回报成功,盖掉了好的资料)
        def read():
            failures: list = []
            accounts = chart_accounts_payload(account_dir, failures)
            if accounts is None:
                raise failures[0] if failures else MasterReadFailed(ERR_READ_FAILED, "GLACC")
            return {"catalog": catalog_payload(account_dir), "accounts": accounts}

        payload = _steady(read, account_dir)
    except MasterReadFailed as failed:
        log.warning("target catalog refresh: %s %s: %s", failed.code, failed.table, account_dir)
        payload = None
        error = failed.code
    except Exception:
        log.exception("target catalog refresh failed: %s", account_dir)
        payload = None
        error = "ERR_TARGET_CATALOG_SCAN_FAILED"
    with _lock:
        refresh = _target_refreshes.get(key)
        if refresh is None:
            return
        refresh.running = False
        refresh.payload = payload
        refresh.completed_at = _stamp(refresh.completed_at)
        refresh.error = error


def request_catalog(
    account_dir: str, *, newer_than: float = 0.0
) -> tuple[Optional[Dict[str, Any]], float]:
    """Return a newer snapshot or start one daemon refresh and return immediately."""
    normalized = _key(account_dir)
    if not normalized:
        return None, 0.0
    with _lock:
        refresh = _refreshes.setdefault(normalized, _Refresh())
        if refresh.payload is not None and refresh.completed_at > newer_than:
            return refresh.payload, refresh.completed_at
        if refresh.running or (refresh.failed_at and time.time() - refresh.failed_at < _RETRY_AFTER_FAILURE_S):
            return None, 0.0
        refresh.running = True
        thread = threading.Thread(
            target=_scan,
            args=(normalized, account_dir),
            name="pearnly-catalog-refresh",
            daemon=True,
        )
        thread.start()
    return None, 0.0


def target_refresh_error(account_dir: str, *, newer_than: float) -> str:
    normalized = _key(account_dir)
    with _lock:
        refresh = _target_refreshes.get(normalized)
        if refresh and refresh.completed_at > newer_than and refresh.payload is None:
            return refresh.error or "ERR_TARGET_CATALOG_SCAN_FAILED"
    return ""


def request_target_catalog(
    account_dir: str, *, newer_than: float = 0.0
) -> tuple[Optional[Dict[str, Any]], float]:
    """Refresh the full catalog (products, customers, bookkeeping fingerprint, stock account groups)
    and chart accounts for one requested account set."""
    normalized = _key(account_dir)
    if not normalized:
        return None, 0.0
    with _lock:
        refresh = _target_refreshes.setdefault(normalized, _Refresh())
        if refresh.completed_at > newer_than:
            return refresh.payload, refresh.completed_at
        if refresh.running:
            return None, 0.0
        _prune_targets(keep=normalized)
        refresh.running = True
        refresh.error = ""
        thread = threading.Thread(
            target=_scan_target,
            args=(normalized, account_dir),
            name="pearnly-target-catalog-refresh",
            daemon=True,
        )
        thread.start()
    return None, 0.0


def _prune_targets(keep: str) -> None:
    """只留最近读完的几份（调用方持锁）；正在读的、这次要读的不动。"""
    done = sorted(
        (key for key, item in _target_refreshes.items() if key != keep and not item.running),
        key=lambda key: _target_refreshes[key].completed_at,
        reverse=True,
    )
    for key in done[_TARGET_KEEP:]:
        _target_refreshes.pop(key, None)


def _reset_for_tests() -> None:
    with _lock:
        _refreshes.clear()
        _target_refreshes.clear()


__all__ = ["request_catalog", "request_target_catalog", "target_refresh_error"]
