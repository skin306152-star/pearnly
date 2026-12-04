# -*- coding: utf-8 -*-
"""本单号唯一（12-04 撞号，碰撞统计 IV0000133 / IV0000141）：CC 取号之后、写成之前，Express 用了同一个号（它的号在存单前就定了、
追加与填号时不再查我们刚写的行）——每一次写入尝试都要在最终持锁段与写完读回各核一次「取号之后别人新追加的行里没有同号」，撞上就
整单撤回、稍后重写，重写时重新取号；取到的号只作这一次尝试的提示，不跨尝试沿用。"""
from __future__ import annotations

from pathlib import Path

import dbf
import pytest

from companion import account_lock, cdx_reindex, dbf_sales as WS, dbf_schema as S, dbf_writer as W, docno, \
    shared_write as SW
from test_stock_location import _append, _sale, acct  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def fallback(monkeypatch):
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: False)
    monkeypatch.setattr(cdx_reindex, "dbf_fallback_allowed", lambda: True)
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda account_dir, tables: [])
    monkeypatch.setattr(SW, "UNIQUE_RECHECK_SECONDS", 0.0)


@pytest.fixture
def book(acct):
    """赊销簿 IV、计数器下一个号 0000133（票面号不以 IV 开头 → 单号照原生由簿往下编）；不要仓位表（只写服务品）。"""
    for path in acct.glob("STLOC.*"):
        path.unlink()
    _append(acct / "ISRUN.DBF", [{"DOCTYP": "IV", "DOCCOD": "", "PREFIX": "IV", "DOCNUM": "0000133"}])
    return acct


def _service_sale(ref="SWI2C1000"):
    return _sale([{"name": "ค่าขนส่ง", "code": "", "qty": "1", "unit_price": "100", "amount": "100.00", "unit": "",
                   "item_mode": "direct_account"}], ref_no=ref)


def _write(folder: Path, payload):
    return WS.write_sale(payload, folder, allowed_sets=("DATAT",), selected_dir=str(folder))


def _heads(folder: Path):
    table = dbf.Table(str(folder / "ARTRN.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return [(str(r.DOCNUM).strip(), dbf.is_deleted(r), str(r.YOUREF).strip()) for r in table]
    finally:
        table.close()


def _counter(folder: Path) -> str:
    table = dbf.Table(str(folder / "ISRUN.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return next(str(r.DOCNUM).strip() for r in table if str(r.DOCTYP).strip() == "IV")
    finally:
        table.close()


def _express_saves(folder: Path, docnum: str) -> None:
    """Express 存一张单：追加 ARTRN 单头（号是它存单前就定的；空串 = 刚追加还没填号）。不动计数器。"""
    _append(folder / "ARTRN.DBF", [{"RECTYP": "3", "DOCNUM": docnum, "YOUREF": "SWIEC2040"}])


def _set_last_docnum(folder: Path, docnum: str) -> None:
    table = dbf.Table(str(folder / "ARTRN.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        with table[-1] as row:
            row.DOCNUM = docnum
    finally:
        table.close()


def test_the_number_is_claimed_while_recording(book):
    rec = SW.Recorder(book)
    with SW.recording(rec):
        number = docno.next_number(book, "ARTRN", "IV690320-")
    [claim] = [op for op in rec.ops if isinstance(op, SW.Unique)]
    assert (claim.table, claim.field, claim.value, claim.since) == ("ARTRN", "DOCNUM", number, SW.row_count(book, "ARTRN"))
    assert "U|ARTRN|" in SW.plan_text(book, rec.ops)


def test_express_using_our_number_before_we_write_leaves_nothing_and_the_retry_takes_the_next(book, monkeypatch):
    real = SW.apply

    def express_saved_first(account_dir, ops):
        _express_saves(Path(account_dir), "IV0000133")   # 取号之后、写之前
        return real(account_dir, ops)

    monkeypatch.setattr(SW, "apply", express_saved_first)
    res = _write(book, _service_sale())
    assert not res.ok and res.error_code == W.ERR_WAITING_LOCK
    assert [h for h in _heads(book) if h[2] == "SWI2C1000"] == []   # 一行没写（⓪预检就停下，不占号）
    assert _counter(book) == "0000133"

    monkeypatch.setattr(SW, "apply", real)
    res = _write(book, _service_sale())   # 撤回后重写：重新取号，不沿用 IV0000133
    assert res.ok, res.error
    assert res.docnum == "IV0000134"
    assert sorted(h[0] for h in _heads(book) if not h[1]) == ["IV0000133", "IV0000134"]


def test_express_using_our_number_while_we_write_is_caught_by_the_readback(book, monkeypatch):
    """Express 取号查重在我们写之前、追加与填号在我们放锁之后：持锁段看不到，写完读回看到 → 撤回、等账套，重写换号。"""
    real = SW.apply

    def express_saved_right_after(account_dir, ops):
        applied = real(account_dir, ops)
        _express_saves(Path(account_dir), "IV0000133")
        return applied

    monkeypatch.setattr(SW, "apply", express_saved_right_after)
    res = _write(book, _service_sale())
    assert not res.ok and res.error_code == W.ERR_WAITING_LOCK
    assert [h for h in _heads(book) if not h[1]] == [("IV0000133", False, "SWIEC2040")]   # 只剩 Express 那张

    monkeypatch.setattr(SW, "apply", real)
    res = _write(book, _service_sale())
    assert res.ok and res.docnum == "IV0000134"


def test_another_writer_mid_save_makes_us_wait(book, monkeypatch):
    """取号之后有人追加了单号还空着的行（Express 先追加空白行、再填号）：不知道它会填哪个号，撞上、稍后重写。"""
    real = SW.apply

    def express_appending(account_dir, ops):
        _express_saves(Path(account_dir), "")
        return real(account_dir, ops)

    monkeypatch.setattr(SW, "apply", express_appending)
    res = _write(book, _service_sale())
    assert not res.ok and res.error_code == W.ERR_WAITING_LOCK


def test_rows_others_saved_with_other_numbers_do_not_stop_us(book, monkeypatch):
    real = SW.apply

    def express_saved_others(account_dir, ops):
        _express_saves(Path(account_dir), "IV0000999")
        applied = real(account_dir, ops)
        _express_saves(Path(account_dir), "IV0001000")
        return applied

    monkeypatch.setattr(SW, "apply", express_saved_others)
    res = _write(book, _service_sale())
    assert res.ok and res.docnum == "IV0000133"


def test_the_readback_waits_for_a_blank_row_to_be_filled(book):
    rec = SW.Recorder(book)
    rec.unique("ARTRN", "DOCNUM", "IV0000133", SW.row_count(book, "ARTRN"))
    applied = SW.Applied([])
    _express_saves(book, "")
    SW.check_unique(book, rec.ops, applied, sleep=lambda _s: _set_last_docnum(book, "IV0000132"))   # 填了别的号：照过
    _express_saves(book, "")
    with pytest.raises(SW.NumberTaken):
        SW.check_unique(book, rec.ops, applied, sleep=lambda _s: _set_last_docnum(book, "IV0000133"))
