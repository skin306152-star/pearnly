"""代录的单实际写进了哪一本（多产品共用：ERP、Cowork；12-29 D-252）。

代录批次号就是任务号。任务中途换了账套，旧版 CC 桌面版仍按批次号沿用第一本的 Express 与读回，把后面的单录进第一本、报成功。两道：

- **回执**：CC 桌面版在 ``meta.operator`` 里报单号是在哪本里读回来的（:data:`META`，那台电脑的本机写法）。成功回执认出是另一本的，或任务在这台换过账套、
  回执说不出是哪本的，不能记成功（:func:`misplaced`）：单子不在要写的那本里，另一本里却多了一张。产品记「结果不明」、直接问人，不再交给电脑。CC 说这张在另一本已经录过、没有再录的（:func:`kept_out`）同样处理。
- **派单**：同一任务在这台电脑上已录过另一本、CC 又没更新到会换的那一版的，不派（:func:`stays_on_first`），原因同载荷版本不够。

「第一次录的是哪本」以产品的写账记录为准（调用方给 ``earliest``），缓存只省一次查询：部署会清空缓存，部署前录过的任务也没记过（独立审查）。
"""
from __future__ import annotations

import json
from typing import Any, Callable, Iterable, Mapping

import frappe

from pearnly_core.express_operator import contracts
from pearnly_core.express_rules.push.common import OPERATOR_WRITTEN_IN, OPERATOR_WROTE_BOOK as META
from pearnly_core.express_rules.targets.identity import normalize_express_account_key

ELSEWHERE = "wrote_elsewhere"   # 服务端存下的：``{"book", "docnum"}``，那张录进了哪本、几号。不叫 ``maybe_written``：那是给人核对要写的那本用的单号
SWITCHES_FROM = (1, 12, 79)    # 从这一版起，换了账套会重开 Express、按新的那本录。1.12.78 只有测试包，不带这次修复，照旧版算
# 光看版本号不够：退回包是旧代码改个更大的版本号（历来编 1.12.90）。它报的最高载荷版本还是旧的（1.12.49 = 26），两样都够才算。
# 以后谁用 1.12.79 以前的代码出退回包、又把载荷上限抬到 31，这道就失效：先把 D-252 的桌面端修复带上
SWITCHES_PAYLOAD = 31
KEEP_SECONDS = 30 * 24 * 3600  # 记多久；查以前的写账记录也只看这么久（任务 7 天没动静就失效）
EARLIER_MAX = 50


def _express(payload: Any) -> dict:
    """代录进 Express 的载荷（字典或存库的文本）；别的（直写、MR.ERP 代录）回空。"""
    if isinstance(payload, (str, bytes)):
        try:
            payload = json.loads(payload or "{}")
        except ValueError:
            return {}
    ours = contracts.batch_of(payload) and contracts.target_of(payload) == contracts.TARGET_EXPRESS
    return payload if ours else {}


def _key(kind: str, *parts: str) -> str:
    return ":".join([frappe.local.site, "pearnly_operator_" + kind, *parts])


def _noted(key: str) -> str:
    try:
        found = frappe.cache.get(key)
    except Exception:  # noqa: BLE001 — 缓存这会儿不在：查库
        return ""
    return found.decode() if isinstance(found, bytes) else str(found or "")


def _note(key: str, value: str, **how) -> None:
    try:
        frappe.cache.set(key, value, ex=KEEP_SECONDS, **how)
    except Exception:  # noqa: BLE001 — 记不下：下次查库
        pass


def handed(payload: Any, device: str, book: str, path: str) -> None:
    """这张代录单交给这台电脑了：记下交的是它的哪个写法（``path``）。领单之后心跳可能报上文件号、规范键跟着变，回执按这个写法照样认得。"""
    if _express(payload) and device and path:
        _note(_key("sent_book", contracts.batch_of(payload), device, str(book)), str(path))


def earliest_of(rows: Iterable[Mapping[str, Any]], task: str) -> str:
    """产品取回的这台电脑领过的写账件（``{payload, book}``，旧 → 新）里，这个任务最早那件是哪本。"""
    return next((str(row["book"]) for row in rows if _express(row["payload"]) and contracts.batch_of(row["payload"]) == task), "")


def _moved(payload: Any, device: str, book: str, earliest: Callable[[str], str]) -> bool:
    """这个任务在这台电脑上第一次录的不是这本。``earliest(任务号)``：查写账记录（:func:`earliest_of`），没录过回空。"""
    task = contracts.batch_of(payload)
    if not task or not device:
        return False
    key = _key("first_book", task, device)
    first = _noted(key)
    if not first:
        first = str(earliest(task) or "")
        if first:
            _note(key, first, nx=True)
    return bool(first) and first != str(book)


def _switches(version: Any, payload_version: Any) -> bool:
    try:
        return tuple(int(part) for part in str(version or "").strip().split(".")) >= SWITCHES_FROM and int(payload_version or 0) >= SWITCHES_PAYLOAD
    except ValueError:
        return False


def stays_on_first(payload: Any, device: str, book: str, cc: tuple, earliest: Callable[[str], str]) -> bool:
    """派给这台会不会录进第一本：任务在这台录过另一本，CC 又没更新到会换的那一版。``cc``：这台报的（版本号, 最高载荷版本）。"""
    return not _switches(*cc) and bool(_express(payload)) and _moved(payload, device, book, earliest)


def elsewhere(meta: Any, docnum: Any) -> dict:
    """录错本的那张：``{"book": 那台电脑的写法（没报为空）, "docnum"}``。"""
    operator = meta.get("operator") if isinstance(meta, Mapping) else None
    operator = operator if isinstance(operator, Mapping) else {}
    there = operator.get(OPERATOR_WRITTEN_IN) or {}
    return {"book": str(there.get(META) or operator.get(META) or ""), "docnum": str(there.get("docnum") or docnum or "")[:40]}


def noted(meta: Any, docnum: Any, book: str, canonical: Callable[[str], str], reported: Callable[[], bool]) -> dict:
    """录错本的那张要存下的：:func:`elsewhere`，加 ``absent``：确实认得出是另一本，要写的那本（``book``）里就没有它。写法认不出的可能正是那本，不说没有；
    那台电脑此刻报的账套里已没有要写的那本（``reported`` 为假：领单后文件号变了、键跟着换），认出的「另一本」可能就是它，也不说；
    CC 说要写的那本里也留着没录完的、或读不准（净化后的 ``written_in.unsure``），也不说。"""
    where = elsewhere(meta, docnum)
    seen = str(canonical(where["book"]) or "") if where["book"] else ""
    operator = meta.get("operator") if isinstance(meta, Mapping) else None
    unsure = bool(((operator or {}).get(OPERATOR_WRITTEN_IN) or {}).get("unsure")) if isinstance(operator, Mapping) else False
    return {**where, "absent": bool(seen) and seen != str(book) and not unsure and bool(reported())}


def kept_out(meta: Any, payload: Any) -> bool:
    """失败回执里说这张在另一本已经录过、所以这次没录（``meta.operator.written_in``）：同录错本的，记「结果不明」、写明在哪本问人。不当成普通的
    「公司不符」：那种给【继续】，点了又原样拦一次（D-252）。"""
    operator = meta.get("operator") if isinstance(meta, Mapping) else None
    return bool(_express(payload)) and isinstance(operator, Mapping) and isinstance(operator.get(OPERATOR_WRITTEN_IN), Mapping)


def told(meta: Any) -> dict:
    """存下的回执 meta 里录进了另一本的那张 → 给人看的 ``{"docnum", "book", "absent"}``（账套写目录的最后两级，会计认得的那个名字）；没有、说不全回空。"""
    found = meta.get(ELSEWHERE) if isinstance(meta, Mapping) else None
    if not isinstance(found, Mapping) or not found.get("book") or not found.get("docnum"):
        return {}
    return {"docnum": str(found["docnum"]), "absent": found.get("absent") is True, "book": "\\".join([part for part in str(found["book"]).replace("/", "\\").split("\\") if part][-2:])}


def misplaced(meta: Any, payload: Any, device: str, book: str, canonical: Callable[[str], str], earliest: Callable[[str], str]) -> bool:
    """一张成功回执是不是写错了本。``book``：要写的那本（规范键）；``canonical``：那台电脑的本机写法 → 规范键，认不出回空串。"""
    if not _express(payload):
        return False
    wrote = elsewhere(meta, "")["book"].strip()
    if wrote:
        sent = _noted(_key("sent_book", contracts.batch_of(payload), device, str(book)))
        if sent and normalize_express_account_key(sent) == normalize_express_account_key(wrote):
            return False
    seen = str(canonical(wrote) or "") if wrote else ""
    # 说得出是哪本就按它；旧版没报、或写法认不出的，只在这个任务换过账套时不信
    return seen != str(book) if seen else _moved(payload, device, book, earliest)


__all__ = ["EARLIER_MAX", "ELSEWHERE", "KEEP_SECONDS", "META", "earliest_of", "elsewhere", "handed", "kept_out", "misplaced", "noted", "stays_on_first", "told"]
