# -*- coding: utf-8 -*-
"""Express 里录的退供应商（行型 7，直写不写这种单）落在重算窗口里（平均成本，12-27 真机 GRb 与 12-26 真机第 7 组）：进 10 × 400（12-01）、
退供应商 1 个（12-08，引用原单、退实物，按 400 退）；补录 12-03、12-05 两次入库各 10 × 100，成本 400 → 250 → 200；一张张作废再退回来。
应付与税不动；存货贷方记新成本，与退的 400 之差在 SEQIT 2 记销货成本、摘要空着；差额没了那一行打删除标记、金额留着。"""
from __future__ import annotations

import dbf
import pytest

from account_rules_fixture import seed
from companion import dbf_schema as S
from companion import stock_recost
from test_cost_recalc_samples import CODE, IN, SAMPLES, _compare, _do, _entry, _line, _open_book, _rows, _write, acct, book   # noqa: F401
from test_dbf_stock import OFFSET_ACC
from test_stock_location import COGS_ACC, INVENTORY_ACC

PAYABLE, INPUT_VAT, DOC = "21-02-01-00", "11-05-04-01", "GR0000001"


def _as_supplier_return(book, less, qty, paid):   # noqa: F811
    """把一张调减改成 Express 录的退供应商（各栏照样本 ``grb/pre``）。"""
    def each(name, change):
        table = dbf.Table(str(book / f"{name}.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            for rec in list(S.live_rows(table)):
                key = "VOUCHER" if name.startswith("GL") else "DOCNUM"
                if str(rec[key] or "").strip() == less.docnum:
                    change(rec, table)
        finally:
            table.close()

    def card(rec, table):
        with rec as row:
            row.DOCNUM, row.POSOPR = DOC, "7"
            row.TRNQTY = row.XTRNQTY = float(qty)
            row.UNITPR = row.XUNITPR = paid / qty
            row.TRNVAL = row.XTRNVAL = row.NETVAL = row.LOTVAL = float(paid)
            row.LUNITPR = 0.0

    def head(rec, table):
        with rec as row:
            row.VOUCHER = DOC
    day = _rows(book, "STCRD", DOCNUM=less.docnum)[0]["DOCDAT"]
    each("STCRD", card)
    each("GLJNL", head)
    each("GLJNLIT", lambda rec, table: dbf.delete(rec))
    seed(book, "GLJNLIT", [{"VOUCHER": DOC, "SEQIT": seq, "VOUDAT": day, "ACCNUM": acc, "TRNTYP": side, "AMOUNT": amount, "DESCRP": "ลดหนี้/ส่งคืน"}
                           for seq, acc, side, amount in (("6", INVENTORY_ACC, "1", paid), ("1", PAYABLE, "0", paid * 1.07), ("7", INPUT_VAT, "1", paid * .07))])


def _lines(book):   # noqa: F811
    return sorted((str(r["SEQIT"]).strip(), str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), round(float(r["AMOUNT"]), 2), str(r["DESCRP"] or "").strip() == "")
                  for r in _rows(book, "GLJNLIT", VOUCHER=DOC) if str(r["SEQIT"]).strip() in ("2", "6"))


def _late(book, day):   # noqa: F811
    res = _write(book, _entry("JU", [_line(CODE, 10, unit_cost="100")], docdate_be=day, account=OFFSET_ACC))
    assert res.ok, res.error
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    return res


def _undo(book, res):   # noqa: F811
    from test_dbf_void import _void
    gone = _void(book, res.docnum, "JU", [{"seq": 1, "code": CODE, "loccod": "01", "qty": "10"}])
    assert gone.ok, gone.error
    assert stock_recost.NOTE_LEFT not in (gone.notes or {}), gone.notes


def _row(book, *names):   # noqa: F811
    row = _rows(book, "STCRD", DOCNUM=DOC)[0]
    return tuple(round(float(row[name]), 2) for name in names)


def _base(book, method="A"):   # noqa: F811
    _open_book(book, method, False)
    _do(book, IN, "691201", 10, 4000)
    less = _write(book, _entry("JU", [_line(CODE, -1)], docdate_be="691208"))
    assert less.ok, less.error
    _as_supplier_return(book, less, 1, 400.0)


def test_a_supplier_return_follows_late_documents_as_express_left_it_at_every_step(book):   # noqa: F811
    _base(book)
    assert _compare(book, SAMPLES["grb/pre"]["items"]["A2EN1"]) == []
    one = _late(book, "691203")
    assert _row(book, "XTRNVAL", "XUNITPR", "UNITPR", "TRNVAL", "LOTVAL", "LUNITPR") == (250.0, 250.0, 400.0, 400.0, 400.0, -150.0)
    assert _lines(book) == [("2", COGS_ACC, "1", 150.0, True), ("6", INVENTORY_ACC, "1", 250.0, False)]
    two = _late(book, "691205")
    assert _row(book, "XTRNVAL", "LUNITPR") == (200.0, -200.0)
    assert _lines(book) == [("2", COGS_ACC, "1", 200.0, True), ("6", INVENTORY_ACC, "1", 200.0, False)]
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (29.0, 5800.0)       # 样本 g2
    _undo(book, one)
    assert _lines(book) == [("2", COGS_ACC, "1", 150.0, True), ("6", INVENTORY_ACC, "1", 250.0, False)]
    _undo(book, two)
    assert _lines(book) == [("6", INVENTORY_ACC, "1", 400.0, False)]
    assert _compare(book, SAMPLES["grb/pre"]["items"]["A2EN1"]) == []             # 样本 g3b 与 pre 的数相同
    want = SAMPLES["grb/g3b"]["items"]["A2EN1"]["master"]
    assert (want["TOTBAL"], want["TOTVAL"]) == (9.0, 3600.0)


def test_a_cost_above_what_was_paid_back_goes_to_the_debit_side(book):   # noqa: F811
    """成本比退的钱高（12-26 真机第 7 组：按 100 退、成本 250，借销货成本 150）。"""
    _open_book(book, "A", False)
    _do(book, IN, "691201", 10, 1000)
    less = _write(book, _entry("JU", [_line(CODE, -1)], docdate_be="691208"))
    _as_supplier_return(book, less, 1, 100.0)
    late = _write(book, _entry("JU", [_line(CODE, 10, unit_cost="400")], docdate_be="691203", account=OFFSET_ACC))
    assert late.ok and stock_recost.NOTE_LEFT not in (late.notes or {}), (late.error, late.notes)
    assert _row(book, "XTRNVAL", "LUNITPR") == (250.0, 150.0)
    assert _lines(book) == [("2", COGS_ACC, "0", 150.0, True), ("6", INVENTORY_ACC, "1", 250.0, False)]


@pytest.mark.usefixtures("as_recorded")   # 各写路自己记的（整件算不了时）；整件重算有样本了，见 test_stock_whole
def test_first_in_first_out_supplier_returns_are_left_with_a_note(book):   # noqa: F811
    """先进先出的退供应商没有样本：整条链不重算、提示，旧单一分不动。"""
    _base(book, "F")
    late = _write(book, _entry("JU", [_line(CODE, 10, unit_cost="100")], docdate_be="691130", account=OFFSET_ACC))
    assert late.ok, late.error
    assert [one["why"] for one in late.notes[stock_recost.NOTE_LEFT]] == [stock_recost.WHY_KIND]
    assert _row(book, "XTRNVAL") == (400.0,) and _lines(book) == [("6", INVENTORY_ACC, "1", 400.0, False)]
