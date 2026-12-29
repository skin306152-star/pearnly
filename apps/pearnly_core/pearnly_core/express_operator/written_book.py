"""代录的单实际写进了哪一本（多产品共用：ERP、Cowork；12-29 D-252）。

代录批次号就是任务号。任务中途换了账套，旧版 CC 桌面版仍按批次号沿用第一本的 Express 与读回，把后面的单录进第一本、报成功。两道：

- **回执**：CC 桌面版在 ``meta.operator`` 里报单号是在哪本里读回来的（:data:`META`，那台电脑的本机写法）。成功回执认出是另一本的，或任务在这台换过账套、
  回执说不出是哪本的，不能记成功（:func:`misplaced`）：单子不在要写的那本里，另一本里却多了一张。产品记「结果不明」、直接问人，不再交给电脑。
- **派单**：同一任务在这台电脑上已录过另一本、CC 又没更新到会换的那一版的，不派（:func:`stays_on_first`），原因同载荷版本不够。
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

import frappe

from pearnly_core.express_operator import contracts
from pearnly_core.express_rules.push.common import OPERATOR_WROTE_BOOK as META

ELSEWHERE = "wrote_elsewhere"   # 服务端存下的：``{"book", "docnum"}``，那张录进了哪本、几号。不叫 ``maybe_written``：那是给人核对要写的那本用的单号
SWITCHES_FROM = (1, 12, 78)    # 从这一版起，换了账套会重开 Express、按新的那本录
KEEP_SECONDS = 30 * 24 * 3600  # 记「第一次录的是哪本」多久：桌面端的批次文件留着就会接着用


def _key(task: str, device: str) -> str:
    return f"{frappe.local.site}:pearnly_operator_first_book:{task}:{device}"


def _first(task: str, device: str) -> str:
    """这个任务在这台电脑上第一次录的是哪一本；没录过、缓存没了回空串。"""
    try:
        found = frappe.cache.get(_key(task, device))
    except Exception:  # noqa: BLE001 — 缓存这会儿不在：认不出，按没换过
        return ""
    return found.decode() if isinstance(found, bytes) else str(found or "")


def handed(payload: Any, device: str, book: str) -> None:
    """这张代录单交给这台电脑了：第一次的记下是哪本（之后的不改）。"""
    task = contracts.batch_of(payload)
    if not task or not device or not book:
        return
    try:
        frappe.cache.set(_key(task, device), str(book), nx=True, ex=KEEP_SECONDS)
    except Exception:  # noqa: BLE001 — 记不下：回执自己说得出是哪本的照旧核得了
        frappe.log_error(title="Express operator first book not noted")


def _moved(payload: Any, device: str, book: str) -> bool:
    task = contracts.batch_of(payload)
    first = _first(task, device) if task and device else ""
    return bool(first) and first != str(book)


def _switches(version: Any) -> bool:
    try:
        return tuple(int(part) for part in str(version or "").strip().split(".")) >= SWITCHES_FROM
    except ValueError:
        return False


def stays_on_first(payload: Any, device: str, book: str, version: Any) -> bool:
    """派给这台会不会录进第一本：任务在这台录过另一本，CC 又没更新到会换的那一版。"""
    return not _switches(version) and _moved(payload, device, book)


def elsewhere(meta: Any, docnum: Any) -> dict:
    """录错本的那张：``{"book": 那台电脑的写法（没报为空）, "docnum"}``。"""
    operator = meta.get("operator") if isinstance(meta, Mapping) else None
    return {"book": str((operator or {}).get(META) or "") if isinstance(operator, Mapping) else "", "docnum": str(docnum or "")[:40]}


def misplaced(meta: Any, payload: Any, device: str, book: str, canonical: Callable[[str], str]) -> bool:
    """一张成功回执是不是写错了本。``book``：要写的那本（规范键）；``canonical``：那台电脑的本机写法 → 规范键，认不出回空串。"""
    if not contracts.batch_of(payload) or contracts.target_of(payload) != contracts.TARGET_EXPRESS:
        return False
    operator = meta.get("operator") if isinstance(meta, Mapping) else None
    wrote = str((operator or {}).get(META) or "").strip() if isinstance(operator, Mapping) else ""
    seen = str(canonical(wrote) or "") if wrote else ""
    # 说得出是哪本就按它；旧版没报、或写法认不出的，只在这个任务换过账套时不信
    return seen != str(book) if seen else _moved(payload, device, book)


__all__ = ["ELSEWHERE", "META", "elsewhere", "handed", "misplaced", "stays_on_first"]
