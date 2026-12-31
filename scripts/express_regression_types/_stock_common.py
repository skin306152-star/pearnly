"""库存单 / 调拨 / 作废插件共用（照写全路径 W4，12-04）：在真账副本里挑存货、仓、单据簿和日期拼载荷；挑真账里现成的单作废。

只读副本（``plan`` 在主进程里跑，``sys.path`` 已有新源码）。挑不到就回 (None, 原因)，回归记 skip。"""
from __future__ import annotations

import datetime as dt
import os
import sys
from collections.abc import Mapping
from decimal import Decimal
from itertools import islice
from pathlib import Path


class _Row(Mapping):
    """一行：用到哪一栏才解哪一栏。大账套库存卡 34 万行 × 几十栏，全解一遍在测试机上要几分钟，挑货只看两三栏。"""

    __slots__ = ("_rec", "_known", "_value")

    def __init__(self, rec, known, value):
        self._rec, self._known, self._value = rec, known, value

    def __getitem__(self, name):
        return self._value(self._rec, self._known[name])

    def __iter__(self):
        return iter(self._known)

    def __len__(self):
        return len(self._known)


def rows(acct: Path, name: str):
    import dbf
    from companion import dbf_schema as S

    path = acct / f"{name}.DBF"
    if not path.is_file():
        return []
    table = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        names = list(table.field_names)

        def value(r, n):
            try:
                return r[n]
            except ValueError:   # 真账套偶有半空的日期栏（TEST70 STCRD）：dbf 库读不出，当空值（新旧写法同样处理）
                return None

        known = {n.upper(): n for n in names}
        if S._blocks_instead(table):   # 大表：live_rows 本来就按块读，记录不挂在表上，留着只占一行的字节
            return [_Row(r, known, value) for r in S.live_rows(table)]
        return [{n.upper(): value(r, n) for n in names} for r in S.live_rows(table)]
    finally:
        table.close()


def text(value) -> str:
    return str(value or "").strip()


def dec(value) -> Decimal:
    return Decimal(repr(value)) if isinstance(value, float) else Decimal(str(value or 0))


def doc_date(acct: Path):
    """会计期间里的一天（同收款回归：第一期开始后 14 天）→ (公历, 佛历 YYMMDD)；没有 ISPRD 回 None。"""
    from companion import fiscal_period

    calendar = fiscal_period.load(acct)
    if not calendar:
        return None
    first = calendar.periods[0]
    day = first.beg + dt.timedelta(days=min(14, (first.end - first.beg).days - 1))
    return day, f"{(day.year + 543) % 100:02d}{day.month:02d}{day.day:02d}"


def stock_items(acct: Path, count: int = 2, loccod: str = "", only=None):
    """:func:`each_stock_item` 的前 ``count`` 件。"""
    return list(islice(each_stock_item(acct, loccod, only), count))


def each_stock_item(acct: Path, loccod: str = "", only=None):
    """逐件给出能减少 1（结存不到 1 就减现有结存）的库存品（STKTYP 0）：→ [{code, name, unit, take}]。按账套自己的负库存规则判
    （``stock_guard.shortages``，与写路同一道闸）：账套允许负库存时任何库存品都行；不许时这个仓（没给仓是主仓）结存要够。结存多的先挑。
    取一件核一件：每核一件要去账套读几次，网络盘上几百件就是几分钟。``only``：只看这些存货。"""
    from companion import stock_guard

    negative = stock_guard.negative_allowed(acct)
    candidates = []
    for r in rows(acct, "STMAS"):
        code = text(r.get("STKCOD"))
        if code and text(r.get("STKTYP")) in ("", "0") and (only is None or code in only):
            candidates.append((dec(r.get("TOTBAL")), code, text(r.get("STKDES")), text(r.get("QUCOD"))))
    for total, code, name, unit in sorted(candidates, key=lambda c: (-c[0], c[1])):
        take = Decimal(1) if negative or total >= 1 else total
        if take <= 0:
            continue
        line = {"code": code, "name": name, "qty": format(take, "f"), "item_mode": "stock_sale"}
        if not negative and stock_guard.shortages(acct, [line], [loccod or None], new_rows=False):
            continue
        yield {"code": code, "name": name, "unit": unit, "take": format(take, "f")}


def any_stock_items(acct: Path, count: int = 2):
    """任意库存品（增加用，不看结存）：→ [{code, name, unit}]。"""
    out = []
    for r in sorted(rows(acct, "STMAS"), key=lambda r: text(r.get("STKCOD"))):
        code = text(r.get("STKCOD"))
        if code and text(r.get("STKTYP")) in ("", "0"):
            out.append({"code": code, "name": text(r.get("STKDES")), "unit": text(r.get("QUCOD"))})
            if len(out) >= count:
                break
    return out


def line(item: dict, qty: str, **extra) -> dict:
    return {"code": item["code"], "name": item["name"], "unit": item["unit"], "qty": qty, **extra}


def entry(acct: Path, doctype: str, lines):
    """库存单载荷（ERP ``express/stock_entry`` 的形状，载荷 15）。"""
    from companion import account_rules, dbf_stock

    when = doc_date(acct)
    if when is None:
        return None, "no ISPRD"
    if doctype != "TK":
        book = dbf_stock.book_row(acct, doctype)
        if book is None:
            return None, f"no single {doctype} book in ISRUN"
        if not account_rules.postable_account(acct, book["account"]):
            return None, f"{doctype} book account {book['account']!r} not postable"
    return {"payload_version": 15, "direction": "stock", "doctype": doctype, "docdate_be": when[1],
            "ref_no": f"REG-{doctype}-0001", "remark": "", "items": lines}, None


def write_entry(payload: dict, book: Path):
    from companion import dbf_stock

    return dbf_stock.write_stock_entry(payload, book, selected_dir=str(book))


# ── 作废：先在原始副本里写一张底单（新写法），新旧两份都从这份含底单的副本出发再作废 ─────────────────────────────


def _runner_arg() -> str:
    """回归主进程的 ``--runner``（插件约定不传 args，从命令行取）；没给（本机冒烟）回空。"""
    argv = sys.argv
    return argv[argv.index("--runner") + 1] if "--runner" in argv and argv.index("--runner") + 1 < len(argv) else ""


def seed(acct: Path, write, payload: dict):
    """在原始副本 ``acct`` 里用新写法写一张底单（有 runner 用 runner 共享写，索引随写随更，副本的索引仍与整表重建一致；没给 runner
    用开发回落，只给本机合成账套冒烟）→ 回执。只改这份原始副本，旧新两份都从它复制出来。"""
    from companion import cdx_reindex

    exe = _runner_arg()
    saved = (cdx_reindex.runner_path, cdx_reindex.runner_available, os.environ.get(cdx_reindex.DBF_FALLBACK_ENV))
    try:
        if exe:
            cdx_reindex.runner_path = lambda: Path(exe)
            cdx_reindex.runner_available = lambda: True
        else:
            cdx_reindex.runner_available = lambda: False
            os.environ[cdx_reindex.DBF_FALLBACK_ENV] = "1"
        return write(payload, acct)
    finally:
        cdx_reindex.runner_path, cdx_reindex.runner_available = saved[0], saved[1]
        if saved[2] is None:
            os.environ.pop(cdx_reindex.DBF_FALLBACK_ENV, None)
        else:
            os.environ[cdx_reindex.DBF_FALLBACK_ENV] = saved[2]


def seeded_void(acct: Path, transfer: bool):
    """写一张底单再作废它：库存单先试领用 OU（减少，走取价与回链），挑不到能领的存货就调增 JU +1；调拨照 RL 插件挑仓与存货。
    底单写不成（账套缺簿、缺仓、科目不可记账）就退回挑真账里现成的单（:func:`void_plan`）。"""
    if transfer:
        from companion import dbf_transfer

        payload, why = transfer_payload(acct)
        if payload is None:
            found, why_found = void_plan(acct, transfer=True)
            return (found, None) if found else (None, f"no transfer to seed ({why}) and {why_found}")
        res = seed(acct, lambda p, b: dbf_transfer.write_transfer(p, b, selected_dir=str(b)), payload)
    else:
        payload, why = None, ""
        items = stock_items(acct, 1)
        if items:
            payload, why = entry(acct, "OU", [line(items[0], items[0]["take"])])
        if payload is None:
            more = any_stock_items(acct, 1)
            payload, why = entry(acct, "JU", [line(more[0], "1", unit_cost="10")]) if more else (None, why or "no stock item")
        if payload is None:
            found, why_found = void_plan(acct, transfer=False)
            return (found, None) if found else (None, f"no entry to seed ({why}) and {why_found}")
        res = seed(acct, write_entry, payload)
    if not res.ok:
        return None, f"seed {payload['doctype']} failed: {res.error_code} {str(res.error)[:120]}"
    return void_plan(acct, transfer, docnum=res.docnum)


def transfer_payload(acct: Path):
    """调拨载荷：ISRUN 有 RL 簿、ISTAB 有两个仓、有 STLOC；从能调出 1 的仓调到另一个仓（按账套负库存规则判）。"""
    from companion import dbf_transfer, stock_location

    if dbf_transfer.book_row(acct) is None:
        return None, "no RL book in ISRUN"
    if stock_location._file(acct, stock_location.TABLE) is None:
        return None, "no STLOC"
    places = sorted(stock_location.warehouses(acct))
    if len(places) < 2:
        return None, "fewer than two locations in ISTAB 21"
    when = doc_date(acct)
    if when is None:
        return None, "no ISPRD"
    for source in places:
        items = stock_items(acct, 2, source)
        if items:
            target = next(code for code in places if code != source)
            return {"payload_version": 15, "direction": "stock", "doctype": "RL", "docdate_be": when[1],
                    "ref_no": "REG-RL-0001", "remark": "", "loccod": source, "to_loccod": target,
                    "items": [line(item, item["take"], loccod=source) for item in items]}, None
    return None, "no location can give a stock item under this book's stock rules"


def void_plan(acct: Path, transfer: bool, docnum: str = ""):
    """要作废的单：给了 ``docnum`` 就是那一张（底单），否则真账里最后一张未作废、能作废的库存单（OU / JU / TK）或调拨 RL
    （最新那张多半是链尾，回链走原样回写前的路）。"""
    from companion import dbf_schema as S
    from companion import dbf_void

    kinds = {S.STCRD_POSOPR_TRANSFER_OUT: "RL"} if transfer else \
        {S.STCRD_POSOPR_ISSUE: "OU", S.STCRD_POSOPR_ADJUST: "JU", S.STCRD_POSOPR_COUNT: "TK"}
    heads = [r for r in rows(acct, "STTRN") if text(r.get("POSOPR")) in kinds and text(r.get("DOCSTAT")) != dbf_void.VOIDED
             and text(r.get("DOCNUM")) and r.get("DOCDAT") and (not docnum or text(r.get("DOCNUM")) == docnum)]
    if not heads:
        return None, "no live stock document of that kind"
    lines = {}
    for r in rows(acct, "STCRD"):
        lines.setdefault(text(r.get("DOCNUM")), []).append(r)
    heads.sort(key=lambda r: (r["DOCDAT"], text(r.get("DOCNUM"))), reverse=True)
    for head in heads[:20]:
        docnum = text(head["DOCNUM"])
        found = sorted(lines.get(docnum, []), key=lambda r: int(text(r.get("SEQNUM")) or 0) if text(r.get("SEQNUM")).isdigit() else 0)
        if not found:
            continue
        doctype = kinds[text(head["POSOPR"])]
        if transfer:
            items = [{"code": text(r["STKCOD"]), "loccod": text(r["LOCCOD"]), "qty": format(dec(r["TRNQTY"]), "f")}
                     for r in found if text(r.get("POSOPR")) == S.STCRD_POSOPR_TRANSFER_OUT]
        else:
            items = [{"code": text(r["STKCOD"]), "loccod": text(r["LOCCOD"]), "qty": format(dec(r["TRNQTY"]), "f")} for r in found]
        payload = {"payload_version": 8, "direction": "stock", "action": "void", "doctype": doctype, "docnum": docnum,
                   "items": items}
        kind = "RL" if transfer else dbf_void.KINDS[doctype]
        if dbf_void._validate(payload) or dbf_void._shortages(acct, dbf_void._lines(acct, docnum), kind):
            continue
        return payload, None
    return None, "no voidable stock document (lines, quantities or stock rules)"


def write_void(payload: dict, book: Path):
    from companion import dbf_void

    return dbf_void.void_stock_entry(payload, book, selected_dir=str(book))
