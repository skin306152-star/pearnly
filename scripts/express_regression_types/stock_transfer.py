"""仓间调拨 RL（照写全路径 W4）：从结存够的仓调 1 到另一个仓（要 ISRUN 有 RL 簿、ISTAB 有两个仓、有 STLOC）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path


def _common():
    path = Path(__file__).resolve().parent / "_stock_common.py"
    spec = importlib.util.spec_from_file_location("regtype_stock_common", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TABLES = ("STTRN", "STCRD", "STMAS", "ISRUN", "STLOC", "ARTRNRM")
READBACK = ("dbf_transfer", "_verify")


def plan(acct: Path):
    c = _common()
    from companion import dbf_transfer, stock_location

    if dbf_transfer.book_row(acct) is None:
        return None, "no RL book in ISRUN"
    if stock_location._file(acct, stock_location.TABLE) is None:
        return None, "no STLOC"
    places = sorted(stock_location.warehouses(acct))
    if len(places) < 2:
        return None, "fewer than two locations in ISTAB 21"
    when = c.doc_date(acct)
    if when is None:
        return None, "no ISPRD"
    for source in places:
        items = c.stock_items(acct, Decimal(2), source)[:2]
        if items:
            target = next(code for code in places if code != source)
            return {"payload_version": 15, "direction": "stock", "doctype": "RL", "docdate_be": when[1],
                    "ref_no": "REG-RL-0001", "remark": "", "loccod": source, "to_loccod": target,
                    "items": [{**item, "qty": "1", "loccod": source} for item in items]}, None
    return None, "no location holds a stock item with balance >= 2"


def write(payload: dict, book: Path):
    from companion import dbf_transfer

    return dbf_transfer.write_transfer(payload, book, selected_dir=str(book))
