# -*- coding: utf-8 -*-
"""单据明细行的附加说明（Express 工具栏「Note」录的「ป้อนหมายเหตุเพิ่มเติม」，表 ``ARTRNRM``）：按台商品每台的号码随单据写进去，
Express 打印时印在那一行正下方（载荷 17，评估 ``docs/work/2026-11-02-vehicle-artrnrm-评估.md``）。

照 Express 原生写法（服务器测试账套 ``70EXP\\test`` 实录 IV0000040 / RR0000014，``2026-10-25-express-native-rules.md`` 4.9；
S 盘副本 1,040 本、962 万条只读统计，11-02）：

- 一条说明 = 一行：``DOCNUM`` = 单号、``SEQNUM`` C(8) = 明细行号**右对齐 3 位再补空格到 8 位**（「  1     」；「@n」是整单说明，
  这里不写）、``REMARK`` C(50)；同一行的几条按顺序排；只写这张表，单头 / 明细不多任何字段。进货、销售、库存单共用这一张表。
- 界面一行最多录 10 条（962 万条里没有一行超过 10），但表里多于 10 条 Express 照样打开、打印（明细区满了续到下一页）、编辑保存
  不重写说明（69EXP\\TEST 实录 HP691102-002 一行 12 条，11-02），所以不设条数上限。
- 每本账套都有 ``ARTRNRM.CDX``（标签 DOCNUM+SEQNUM）：调用方把 :data:`TABLE` 放进写前备份与重建索引的表。
- 作废：OU / JU / IV / RR / SR 等把这张单的行说明打删除标记（字段不改），调拨 RL 原生保留（统计 157 留 : 5 删）。

载荷明细行带 ``remarks``（来源拼好的说明，每条 ≤ 50 字节 cp874）。没带的单不碰这张表，写出来与以前逐字节相同。
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

import dbf

from . import dbf_schema as S

TABLE = "ARTRNRM"
KEY = "remarks"
MAX_BYTES = 50  # REMARK C(50)

ERR_TOO_LONG = "FIELD_TOO_LONG"


class RemarkError(Exception):
    """说明对不上（读回条数 / 内容不符）→ 调用方整单回滚。"""




def _active(rec):
    """照写的记录器：调用方给了就用它，没给就取这次写入正在记录的（``with shared_write.recording(rec):``，``W.current()``）；都没有回 None（写函数的外壳 ``records`` 再自己开一个）。"""
    if rec is not None:
        return rec
    from . import shared_write as W

    return W.current()



def _records(func):
    """写函数外壳(同 ``product_master.records``):没给记录器、也不在记录中时自己开一个,返回前提交。"""
    import functools

    @functools.wraps(func)
    def run(account_dir, *args, rec=None, **kwargs):
        from . import product_master

        with product_master.recorder_for(account_dir, rec) as active:
            return func(account_dir, *args, rec=active, **kwargs)

    return run


def seqnum_text(seq) -> str:
    """行说明的 SEQNUM：行号右对齐 3 位再补空格到 8 位（「  1     」「 12     」）。"""
    return str(seq).strip().rjust(3).ljust(8)


def of_item(item) -> List[str]:
    """载荷明细行上的说明（去掉空的）。"""
    raw = item.get(KEY) if isinstance(item, dict) else None
    if not isinstance(raw, list):
        return []
    return [text for text in (str(value or "").strip() for value in raw) if text]


def any_remarks(items: Iterable) -> bool:
    return any(of_item(item) for item in items or [])


def tables(items: Iterable) -> Tuple[str, ...]:
    """这张单要不要动 ARTRNRM：带说明才进写前备份 / 重建索引（没带的单与以前逐字节相同）。"""
    return (TABLE,) if any_remarks(items) else ()


def problem(items: Iterable) -> Optional[Tuple[str, str]]:
    """写前查：每条 ≤ 50 字节（cp874）。有问题回 ``(错误码, 说明)``，整单不写。"""
    for index, item in enumerate(items or [], start=1):
        for text in of_item(item):
            if len(text.encode(S.CODEPAGE, "replace")) > MAX_BYTES:
                return ERR_TOO_LONG, f"line {index} remark exceeds {MAX_BYTES} bytes: {text!r}"
    return None


def planned(pairs: Iterable[Tuple[object, object]]) -> List[Tuple[str, str]]:
    """``[(行号, 载荷明细行)]`` → ``[(SEQNUM, 说明)]``，按行号、行内顺序排。行号由写入器给（它实际写的 STCRD 行号）。"""
    out = []
    for seq, item in pairs:
        out.extend((seqnum_text(seq), text) for text in of_item(item))
    return out


@_records
def append(account_dir, docnum: str, rows: Sequence[Tuple[str, str]], rec=None) -> int:
    """追加这张单的行说明（照写：记进记录器，见 ``product_master.recorder_for``）；回记录时的记录数（读回只看这之后的行：同号单早有
    说明时不混；提交时别人追加的行号也在它之后，读回按单号过滤）。SEQNUM 按原样字节写（``verbatim``，不去空格、不按行号右对齐——行说明
    的行号是「右对齐 3 位再补空格到 8 位」，不是整栏右对齐）。"""
    table = S.Table(str(Path(account_dir) / f"{TABLE}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        since = len(table)
        for seqnum, text in rows:
            rec.append(TABLE, {"DOCNUM": docnum, "SEQNUM": seqnum.ljust(8)[:8], "REMARK": text},
                       native=False, verbatim=("SEQNUM",))
        return since
    finally:
        table.close()


def _read(account_dir, docnum: str, since: int = 0) -> List[Tuple[str, str, bool]]:
    table = S.Table(str(Path(account_dir) / f"{TABLE}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        out = []
        for record in _by_docnum(account_dir, table, docnum, everything=True):
            if dbf.recno(record) < since or (record.DOCNUM or "").strip() != docnum:
                continue
            out.append((_raw_seqnum(record), (record.REMARK or "").rstrip(), dbf.is_deleted(record)))
        return out
    finally:
        table.close()


def _by_docnum(account_dir, table, docnum: str, *, everything: bool = False):
    """``table``（已打开的行说明表）里这张单的行，按行号升序：按 DOCNUM+SEQNUM 索引只读这几行（第二轮读表提速，只有未删的——调用方本就
    只认未删的）；用不了索引照旧整表（``everything``：连软删行一起给，调用方自己滤；否则 ``S.live_rows``），也是比对的标准答案。
    调用方照旧再按单号比一遍。"""
    from . import cdx_lookup

    found = cdx_lookup.find(account_dir, TABLE, "DOCNUM", docnum)
    if found is not None:
        return cdx_lookup.records(table, found)
    return S.all_rows(table) if everything else S.live_rows(table)


def _raw_seqnum(record) -> str:
    from dbf.constants import LENGTH, START

    fielddef = record._meta["SEQNUM"]
    start, length = fielddef[START], fielddef[LENGTH]
    return bytes(record._data[start:start + length]).decode("ascii", "replace")


def verify(account_dir, docnum: str, rows: Sequence[Tuple[str, str]], since: int) -> None:
    """读回本次追加的行：条数、行号字节、内容都要与计划一致，不一致抛 :class:`RemarkError`。"""
    found = [(seqnum, text) for seqnum, text, deleted in _read(account_dir, docnum, since) if not deleted]
    wanted = [(seqnum.ljust(8)[:8], text) for seqnum, text in rows]
    if found != wanted:
        raise RemarkError(f"{TABLE} readback {found!r} != {wanted!r}")


Written = Tuple[List[Tuple[str, str]], int]  # (写了哪些行, 追加前的记录数)


def write(account_dir, docnum: str, pairs: Iterable[Tuple[object, object]], rec=None) -> Written:
    """写入器写完明细后调：``pairs`` = ``[(这一项实际写的 STCRD 行号, 载荷明细行)]``。没有说明什么都不碰。
    ``rec``：只记进记录器（见 :func:`append`），读回照旧在 APPLY 后调 :func:`check`。"""
    rec = _active(rec)
    rows = planned(pairs)
    return (rows, append(account_dir, docnum, rows, rec=rec)) if rows else (rows, 0)


def check(account_dir, docnum: str, written: Optional[Written]) -> None:
    """写入器读回时调（:func:`write` 的回值）。"""
    if written and written[0]:
        verify(account_dir, docnum, written[0], written[1])


def has_line_remarks(account_dir, docnum: str) -> bool:
    """这张单有没有还算数的行说明（作废前判，有才把 :data:`TABLE` 放进写前备份与重建索引）。"""
    if not (Path(account_dir) / f"{TABLE}.DBF").is_file():
        return False
    return any(not deleted and not seqnum.strip().startswith("@") for seqnum, _text, deleted in _read(account_dir, docnum))


@_records
def void(account_dir, docnum: str, rec=None) -> int:
    """作废：给这张单的行说明打删除标记（字段不改，整单说明「@n」不动），回打了几条。调拨 RL 原生保留说明，调用方不调。
    ``rec``（照写）：记成「打删除标记」操作，不落盘。"""
    rec = _active(rec)
    path = Path(account_dir) / f"{TABLE}.DBF"
    if not path.is_file():
        return 0
    table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    count = 0
    try:
        for record in _by_docnum(account_dir, table, docnum):
            if (record.DOCNUM or "").strip() == docnum and not (record.SEQNUM or "").strip().startswith("@"):
                rec.delete(TABLE, dbf.recno(record) + 1)
                count += 1
        return count
    finally:
        table.close()


__all__ = ["ERR_TOO_LONG", "KEY", "MAX_BYTES", "RemarkError", "TABLE", "Written",
           "any_remarks", "append", "check", "has_line_remarks", "of_item", "planned", "problem", "seqnum_text", "tables", "verify", "void",
           "write"]
