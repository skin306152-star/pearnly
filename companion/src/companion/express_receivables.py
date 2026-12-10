# -*- coding: utf-8 -*-
"""按需请求 ``express_ar_open``（收款单 RE，载荷 20 的前一步；评估 ``docs/work/2026-11-11-collection-receipt-assessment.md``「读：新按需种类」）：
只读读出一本 Express 账套全部还没收清的发票，交回服务端做「未收清发票快照」给收款员勾选。Express 为准，ERP 不改它。

- 账套判据、不碰「等账套」、不拿写者锁、Express 开着照读：与 ``express_masters`` / ``express_read`` 同一套（``resolve``）。
- 读法（ADR-029「要一位客户就按索引」）：带 ``customer`` 时按 Express 标签 ``RECTYP+CUSCOD…`` 直接在账套上只读这位客户的发票（与抵减单）
  行、按 ``DOCNUM`` 标签只读点名的单号（共享只读，经读取层一段一次预取），不复制整张 ARTRN；索引用不了、这位客户一行都没命中
  （码带前导空格等：索引按原样比）、或命中的行散得要超过 ``INDEX_READS_MAX`` 段（大客户）时退回下面的整份读法，结果逐字相同。不带 ``customer``（要全部客户）是整表内容本身：只复制 ARTRN
  到本机再读（登记用途 ``snapshot``）；复制途中表变了整份重读，读满次数仍在变就照交，meta 报 ``snapshot_changed``。
- 参数：``{account_set, account_root}``（通用位置键），可选 ``customer``（只读这一个客户，给写前刷新用）、``docnums``（1.12.22 起：
  另按单号查这几张发票在账套里的状态，最多 ``DOCNUMS_MAX`` 张）；多一个键回 ``params_invalid``（旧版对 ``docnums`` 也这样，服务端只派给新版）。
- 条件：ARTRN 未删、``RECTYP = '3'``（发票）、``DOCSTAT != 'C'``、``REMAMT > 0``（两位小数后）、不是服务品现金制增值税
  （``SRV_VATTYP != '2'``，本批不收）。
- 结果（gzip JSON）：``{"version", "account_set", "ar_mark", "read_at", "items": [{docnum, rectyp, docdat, customer, salesman, department,
  net, received, remaining}]}``；日期 ISO、金额两位小数的字符串。``ar_mark`` 同 ``express_marks`` 报的那一个（复制前取），服务端据此判快照
  新不新。超过 ``MAX_BYTES["express_ar_open"]`` 回 ``too_large``，不截断。
- 带 ``docnums`` 时结果另有 ``looked_up``：``[{docnum, customer, state, remaining}]``，``state`` 是 ``open``（还没收清）/ ``settled``
  （余额 0）/ ``cancelled``（作废）；不论客户、不论上面那几条筛选（服务品现金制的也报），账套里没有的单号不列（服务端当「账套里没有」）。
  ``items`` 照旧。
- 可选 ``offsets: true``（1.12.26 起，退货 / 减项进收款，评估 ``docs/work/2026-11-28-credit-note-assessment.md``）：``items`` 另列这位
  （这本）客户还没抵完的**抵减单**——减项（``RECTYP 5``，单据簿 CN 的 SR / SE / EC）与定金（``RECTYP 0``，AI），条件同发票（未删、
  没作废、余额 > 0、不是服务品现金制）；``rectyp`` 照原样交，金额照原样正数（收款时从合计里扣，服务端按类型判）。不带时只列发票
  （旧服务端照旧）；旧版 CC 不认这个参数，服务端只派给新版。``looked_up`` 按单号查同样认这三类。带了时结果另有 ``"offsets": true``。
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import time
from pathlib import Path
from typing import Callable

from . import dbf_schema as S
from . import express_masters, express_read
from .logger import get_logger
from .request_contract import MAX_BYTES, RequestFailed, Result

log = get_logger(__name__)

KIND = "express_ar_open"
RESULT_VERSION = 1
TABLES = ("ARTRN",)
PARAM_KEYS = ("account_set", "account_root")
OPTIONAL_KEYS = ("customer", "docnums", "offsets")
LOOKUP_STATES = ("open", "settled", "cancelled")
DOCNUMS_MAX = 20
DOCNUM_MAX = 40
INVOICE_RECTYP = "3"
OFFSET_RECTYPS = ("5", "0")   # 抵减单：减项（CN 簿）、定金（AI）；原生 RE 里与发票同表 ARRCPIT，从合计里扣
CANCELLED = "C"
CASH_BASIS_VAT = "2"   # 服务品现金制增值税的发票（SRV_VATTYP 2）本批不收，不列（主会话 11-11，写入那边同样挡掉）
CUSTOMER_MAX = 10
# 按索引读这位客户时最多这么多段（一段一次网络往返，留出余量给表头与点名单号，``dbf_schema.READ_BUDGET_CALLS`` 的一半）
INDEX_READS_MAX = 100


def _params(params: dict) -> tuple:
    if not isinstance(params, dict) or set(params) - set(PARAM_KEYS) - set(OPTIONAL_KEYS):
        raise RequestFailed("params_invalid")
    values = [params.get(key) for key in (*PARAM_KEYS, "customer")]
    if any(value is not None and not isinstance(value, str) for value in values):
        raise RequestFailed("params_invalid")
    customer = str(values[2] or "").strip()
    if len(customer.encode("cp874", "replace")) > CUSTOMER_MAX:
        raise RequestFailed("params_invalid")
    docnums = params.get("docnums")
    if docnums is not None and (not isinstance(docnums, list) or len(docnums) > DOCNUMS_MAX or any(
            not isinstance(value, str) or not value.strip() or len(value) > DOCNUM_MAX for value in docnums)):
        raise RequestFailed("params_invalid")
    offsets = params.get("offsets", False)
    if not isinstance(offsets, bool):
        raise RequestFailed("params_invalid")
    return values[0], values[1], customer, sorted({value.strip() for value in docnums or ()}), offsets


def _open_invoice(customer: str, offsets: bool = False):
    get, money = express_read._get, express_masters.money
    code = express_masters._code
    wanted = (INVOICE_RECTYP, *OFFSET_RECTYPS) if offsets else (INVOICE_RECTYP,)

    def pick(rec, columns, _gone):
        rectyp = code(get(rec, columns, "RECTYP"))
        if rectyp not in wanted or code(get(rec, columns, "DOCSTAT")) == CANCELLED \
                or code(get(rec, columns, "SRV_VATTYP")) == CASH_BASIS_VAT:
            return None
        who = code(get(rec, columns, "CUSCOD"))
        if customer and who != customer:
            return None
        remaining = money(get(rec, columns, "REMAMT"))
        if remaining.startswith("-") or remaining == "0.00":
            return None
        return {"docnum": code(get(rec, columns, "DOCNUM")), "rectyp": rectyp,
                "docdat": express_read._iso(get(rec, columns, "DOCDAT")), "customer": who,
                "salesman": code(get(rec, columns, "SLMCOD")), "department": code(get(rec, columns, "DEPCOD")),
                "net": money(get(rec, columns, "NETAMT")), "received": money(get(rec, columns, "RCVAMT")),
                "remaining": remaining}

    return pick


def _looked_up(docnums) -> Callable:
    """按单号查（``docnums``）：发票（RECTYP 3）与抵减单（5 / 0）此刻的状态，不论客户与别的筛选。"""
    get, money, code = express_read._get, express_masters.money, express_masters._code
    wanted = set(docnums)

    def pick(rec, columns, _gone):
        docnum = code(get(rec, columns, "DOCNUM"))
        if docnum not in wanted or code(get(rec, columns, "RECTYP")) not in (INVOICE_RECTYP, *OFFSET_RECTYPS):
            return None
        remaining = money(get(rec, columns, "REMAMT"))
        if code(get(rec, columns, "DOCSTAT")) == CANCELLED:
            state = "cancelled"
        elif remaining.startswith("-") or remaining == "0.00":
            state = "settled"
        else:
            state = "open"
        return {"docnum": docnum, "customer": code(get(rec, columns, "CUSCOD")), "state": state, "remaining": remaining}

    return pick


def collect(folder: Path, customer: str = "", docnums=(), offsets: bool = False) -> tuple:
    """从复制出来的 ARTRN 读出未收清的发票 → (行, 诊断, 按单号查到的)。没有 ARTRN 回 ``account_tables_missing``。
    没带单号时第三项是 None（结果里不带 ``looked_up``）。"""
    if not (folder / "ARTRN.DBF").is_file():
        raise RequestFailed("account_tables_missing")
    diag = {"rows": {}, "bad_rows": {}}
    items = express_read._rows(folder, "ARTRN", diag, _open_invoice(customer, offsets))
    looked = express_read._rows(folder, "ARTRN", {"rows": {}, "bad_rows": {}}, _looked_up(docnums)) if docnums else None
    return items, diag, looked


def _indexed(folder: Path, customer: str, docnums, offsets: bool):
    """带客户时按索引直接在账套上读 → 同 :func:`collect` 的 (行, 诊断, 按单号查到的)；用不了索引或这位客户一行都没命中回 None。"""
    import dbf

    from . import cdx_lookup

    path = folder / "ARTRN.DBF"
    if not customer or not path.is_file():
        return None
    hits = set()
    for rectyp in (INVOICE_RECTYP, *OFFSET_RECTYPS) if offsets else (INVOICE_RECTYP,):
        found = cdx_lookup.find_key(folder, "ARTRN", [("RECTYP", rectyp), ("CUSCOD", customer)])
        if found is None:
            return None
        hits.update(found)
    if not hits:
        return None
    named = None
    if docnums:
        named = cdx_lookup.find_many(folder, "ARTRN", "DOCNUM", docnums)
        if named is None:
            return None
    diag = {"rows": {}, "bad_rows": {}}
    table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        wanted = hits | ({n for numbers in named.values() for n in numbers} if named is not None else set())
        if len(cdx_lookup._clusters(table, sorted(wanted))) > INDEX_READS_MAX:
            return None   # 大客户的行散在全表：一段一次往返会超读次数预算，整份复制（一次顺序读）反而快
        columns = {str(item).upper() for item in table.field_names}

        def run(numbers, pick, counted):
            out, bad = [], 0
            rows = cdx_lookup.records(table, numbers, live=True)
            for rec in rows:
                try:
                    item = pick(rec, columns, False)
                except RequestFailed:
                    raise
                except Exception:  # noqa: BLE001 —— 同整份读法：读不出的单行跳过并计数
                    bad += 1
                    continue
                if item is not None:
                    out.append(item)
            if counted:
                diag["rows"]["ARTRN"] = len(rows)
                if bad:
                    diag["bad_rows"]["ARTRN"] = bad
            return out

        items = run(hits, _open_invoice(customer, offsets), True)
        looked = run({n for numbers in named.values() for n in numbers}, _looked_up(docnums), False) \
            if named is not None else None
    finally:
        table.close()
    return items, diag, looked


@S.entry("express_ar_open")   # 只读入口（ADR-029）
def read_ar_open(cfg, params: dict, *, sleep: Callable[[float], None] = time.sleep) -> Result:
    """{account_set, account_root[, customer][, docnums][, offsets]} → 未收清发票（与抵减单，gzip JSON）。"""
    started = time.monotonic()
    express_read.times_start()
    account_set, account_root, customer, docnums, offsets = _params(params)
    folder = express_read.resolve(cfg, account_set, account_root)
    read, changed, stamp = None, False, ""
    if customer:
        stamp = express_masters.mark(folder, express_masters.AR_MARK_TABLES)
        read = _indexed(folder, customer, docnums, offsets)
    for attempt in range(express_read.READS if read is None else 0):
        stamp = express_masters.mark(folder, express_masters.AR_MARK_TABLES)  # 复制前取：复制途中又改了，下一次标记不同
        try:
            with express_read.snapshot(folder, tables=TABLES, sleep=sleep) as (copy, moved):
                read, changed = collect(copy, customer, docnums, offsets), moved
        except express_read._Unreadable as error:
            log.info("账套副本读不全，稍后重读: %s", error)
        else:
            if not changed:
                break
            log.info("复制账套途中单据表变了，稍后重读")
        if attempt < express_read.READS - 1:
            sleep(express_read.REREAD_WAIT)
    if read is None:
        raise RequestFailed("account_unreadable")
    items, diag, looked = read
    data = {"version": RESULT_VERSION, "account_set": express_read._norm(folder)[:500], "ar_mark": stamp,
            "read_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "items": items}
    if customer:
        data["customer"] = customer
    if offsets:
        data["offsets"] = True  # 这份读回列了抵减单（服务端据此判：没列的读回不删快照里已有的抵减单）
    if looked is not None:
        data["looked_up"] = looked
    content = gzip.compress(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if len(content) > MAX_BYTES[KIND]:
        raise RequestFailed("too_large")
    meta = {"format": "json.gz", "version": RESULT_VERSION, "counts": {"items": len(items)},
            "read_seconds": round(time.monotonic() - started, 2), **express_read.times()}
    if diag["bad_rows"]:
        meta["bad_rows"] = diag["bad_rows"]
    if changed:
        meta["snapshot_changed"] = True
    return Result(content, meta)
