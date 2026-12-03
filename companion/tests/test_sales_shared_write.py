# -*- coding: utf-8 -*-
"""销货（IV / HS，含 POS 日汇总的转账凭证）的记录式写入（``write_sale(shared=True)``，照写全路径 W2，12-04）。

同一张载荷、同一本合成账套的两份副本：一份走旧写法（直接写 + 回落 reindex），一份走记录式写入（记成操作清单 → ``shared_write.commit``，
开发回落 = 同一套语义的 Python 执行器）。写出的每一张 DBF 逐字节相同；取号冲突 / 独占 / 读回不符时撤回、单据不留下。runner 侧在测试机上验。
"""

from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path

import dbf
import pytest

from companion import account_lock, cdx_reindex, dbf_sales as WS, dbf_schema as S, dbf_writer as W, product_master, \
    shared_write as SW, stock_location
from test_stock_location import _append, _item, _rows, _sale, acct  # noqa: F401  (fixture)
import test_pos_sales_writer as POS
from test_pos_sales_writer import datat  # noqa: F401  (fixture)

FIXED_NOW = dt.datetime(2026, 12, 4, 1, 30, 0)


class _FrozenDate(dt.date):
    @classmethod
    def today(cls):
        return FIXED_NOW.date()


class _FrozenDt:
    """``dbf_schema`` / ``product_master`` 里的 ``_dt``：只把「现在 / 今天」钉住（两份副本前后跨分钟时稽核栏不同）。"""
    datetime = type("datetime", (dt.datetime,), {"now": classmethod(lambda cls, tz=None: FIXED_NOW)})
    date = _FrozenDate
    timedelta = dt.timedelta


@pytest.fixture(autouse=True)
def fallback(monkeypatch):
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: False)
    monkeypatch.setattr(cdx_reindex, "dbf_fallback_allowed", lambda: True)
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda account_dir, tables: [])
    monkeypatch.setattr(S, "_dt", _FrozenDt)
    monkeypatch.setattr(product_master, "_dt", _FrozenDt)


def _without_stloc(folder: Path) -> Path:
    for path in folder.glob("STLOC.*"):
        path.unlink()
    return folder


def _write(folder: Path, payload, *, shared: bool):
    return WS.write_sale(payload, folder, allowed_sets=("DATAT",), selected_dir=str(folder), make_backup=False,
                         shared=shared)


def _bytes(folder: Path):
    return {path.name: path.read_bytes() for path in sorted(folder.glob("*.DBF"))}


def _field_diff(old: Path, new: Path, name: str):
    """两份表逐行逐栏比原始字节：[(行, 栏, 旧字节, 新字节)]，失败时一眼看出差在哪。"""
    out = []
    tables = [dbf.Table(str(folder / f"{name}.DBF"), codepage=S.CODEPAGE) for folder in (old, new)]
    for table in tables:
        table.open(dbf.READ_ONLY)
    try:
        if len(tables[0]) != len(tables[1]):
            out.append(("rows", len(tables[0]), len(tables[1])))
        for number, (a, b) in enumerate(zip(*tables), start=1):
            if dbf.is_deleted(a) != dbf.is_deleted(b):
                out.append((number, "deleted", dbf.is_deleted(a), dbf.is_deleted(b)))
            for field in tables[0].field_names:
                start, length = a._meta[field][1], a._meta[field][2]
                left, right = bytes(a._data[start:start + length]), bytes(b._data[start:start + length])
                if left != right:
                    out.append((number, field, left, right))
    finally:
        for table in tables:
            table.close()
    return name, out


def _same_as_old(folder: Path, tmp_path: Path, payload):
    old, new = tmp_path / "old" / "test", tmp_path / "new" / "test"
    shutil.copytree(folder, old)
    shutil.copytree(folder, new)
    before = _bytes(new)
    first, second = _write(old, payload, shared=False), _write(new, payload, shared=True)
    assert first.ok, first.error
    assert second.ok, second.error
    assert (second.docnum, second.party_code, second.created_party, second.line_modes, second.notes, second.revenue) == \
        (first.docnum, first.party_code, first.created_party, first.line_modes, first.notes, first.revenue)
    written, expected = _bytes(new), _bytes(old)
    differ = [name for name in expected if written[name] != expected[name]]
    assert differ == [], [_field_diff(old, new, name[:-4]) for name in differ]
    assert [name for name in expected if written[name] != before[name]], "nothing was written"
    return first, new


def _service(name, amount, **extra):
    return {"name": name, "code": "", "qty": "1", "unit_price": str(amount), "amount": f"{amount:.2f}", "unit": "",
            "item_mode": "direct_account", **extra}


def _stock(name, qty, amount, code="", **extra):
    return {"name": name, "code": code, "qty": str(qty), "unit_price": str(amount / qty), "amount": f"{amount:.2f}",
            "unit": "", "item_mode": "stock_sale", **extra}


def _shared_supports_locations() -> bool:
    import inspect
    return "rec" in inspect.signature(stock_location.apply).parameters


# ── 新旧逐字节 ─────────────────────────────────────────────────────────────────────────────────────────


def test_a_credit_sale_of_services_is_byte_for_byte_the_old_write(acct, tmp_path):
    _same_as_old(_without_stloc(acct), tmp_path, _sale([_service("ค่าขนส่ง", 100.0), _service("ค่าแรง", 50.0)]))


def test_a_cash_sale_is_byte_for_byte_the_old_write(acct, tmp_path):
    _same_as_old(_without_stloc(acct), tmp_path, _sale([_service("ค่าขนส่ง", 80.0)], doctype="HS"))


def test_a_sale_without_lines_is_byte_for_byte_the_old_write(acct, tmp_path):
    payload = _sale([_service("ค่าขนส่ง", 80.0)])
    payload.update(items=[], items_status="none")
    _same_as_old(_without_stloc(acct), tmp_path, payload)


def test_a_new_customer_with_a_credit_balance_is_created_in_the_same_apply_byte_for_byte(acct, tmp_path):
    payload = _sale([_service("ค่าขนส่ง", 120.0)])
    payload["customer"] = {"code": "", "name": "ร้านลูกค้าใหม่", "tax_id": "0999888777666", "prename": "ร้าน",
                           "customer_new": True, "branch": "00002"}
    first, new = _same_as_old(_without_stloc(acct), tmp_path, payload)
    assert first.created_party and len(_rows(new, "ARMAS", CUSCOD=first.party_code)) == 1


def test_remarks_under_the_lines_are_byte_for_byte_the_old_write(acct, tmp_path):
    _same_as_old(_without_stloc(acct), tmp_path, _sale([_service("ค่าซ่อม", 60.0, remarks=["เลขตัวถัง MR0001"])]))


def test_stock_lines_from_existing_items_are_byte_for_byte_the_old_write(acct, tmp_path):
    # ICE01 有货（同一件两行，第二行在第一行扣过之后算）、ICE02 没货卖成负
    _same_as_old(_without_stloc(acct), tmp_path,
                 _sale([_stock("น้ำแข็งหลอด", 2, 30.0), _stock("น้ำแข็งหลอด", 4, 60.0), _stock("น้ำแข็งก้อน", 1, 10.0)]))


def test_a_same_named_item_that_runs_out_moves_to_the_next_one_like_the_old_write(acct, tmp_path):
    # 同名两件：第一件卖空后，第二行按「前面的行已扣过」读到它没货、改卖第二件（旧写法重读刚写过的主档）
    _append(acct / "STMAS.DBF", [{"STKCOD": "ICE03", "STKDES": "น้ำแข็งหลอด", "STKTYP": "0", "ACCCOD": "ST01",
                                  "QUCOD": "ถง", "MREMBAL": 9.0, "MREMVAL": 90.0, "TOTBAL": 9.0, "TOTVAL": 90.0}])
    first, _new = _same_as_old(_without_stloc(acct), tmp_path,
                               _sale([_stock("น้ำแข็งหลอด", 5, 75.0), _stock("น้ำแข็งหลอด", 2, 30.0)]))
    assert [mode["stkcod"] for mode in first.line_modes] == ["ICE01", "ICE03"]


def test_a_new_stock_item_sold_twice_in_one_sale_is_created_once_byte_for_byte(acct, tmp_path):
    first, new = _same_as_old(_without_stloc(acct), tmp_path,
                              _sale([_stock("น้ำแข็งบด", 3, 45.0), _stock("น้ำแข็งบด", 2, 30.0),
                                     _service("ค่าขนส่ง", 10.0)]))
    codes = {mode["stkcod"] for mode in first.line_modes if mode.get("mode") == "stock_sale"}
    assert len(codes) == 1 and len(_rows(new, "STMAS", STKCOD=codes.pop())) == 1


@pytest.mark.skipif(not _shared_supports_locations(), reason="stock_location.apply(rec=) 由 W4 接上")
def test_stock_lines_with_warehouse_balances_are_byte_for_byte_the_old_write(acct, tmp_path):
    _same_as_old(acct, tmp_path, _sale([_stock("น้ำแข็งหลอด", 2, 30.0, loccod="01"), _stock("น้ำแข็งบด", 1, 15.0)]))


def test_a_pos_day_with_transfer_vouchers_is_byte_for_byte_the_old_write(datat, tmp_path):
    POS._set_counter(datat, "GL", "00", "0000007")  # 计数器有号：每张凭证 +1，两次合成一条比对后改
    first, new = _same_as_old(datat, tmp_path, POS._pos_sale())
    assert len(first.notes["pos_vouchers"]) == 2
    assert ("GL", "00", "JV", "0000009", "") in POS._isrun(new)


# ── 冲突与读回 ─────────────────────────────────────────────────────────────────────────────────────────


def _live(folder: Path, name: str):
    table = dbf.Table(str(folder / f"{name}.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return [dict(zip(table.field_names, record)) for record in table if not dbf.is_deleted(record)]
    finally:
        table.close()


_TABLES = ("ARTRN", "GLJNL", "GLJNLIT", "ISVAT", "STCRD", "STMAS", "ARBAL", "ARMAS", "ISRUN")


def test_express_taking_a_journal_number_meanwhile_leaves_nothing_and_waits(datat, monkeypatch):
    POS._set_counter(datat, "GL", "00", "0000007")
    before = {name: _live(datat, name) for name in ("ARTRN", "GLJNL", "GLJNLIT", "ISVAT", "ARBAL")}
    real = SW.apply

    def express_saved_first(account_dir, ops):
        POS._set_counter(Path(account_dir), "GL", "00", "0000008")  # Express 刚存了一张普通日记账凭证
        return real(account_dir, ops)

    monkeypatch.setattr(SW, "apply", express_saved_first)
    res = _write(datat, POS._pos_sale(), shared=True)
    assert not res.ok and res.error_code == W.ERR_WAITING_LOCK
    assert {name: _live(datat, name) for name in before} == before


def test_express_changing_a_stock_balance_meanwhile_leaves_nothing_and_waits(acct, monkeypatch):
    _without_stloc(acct)
    before = {name: _live(acct, name) for name in ("ARTRN", "GLJNL", "GLJNLIT", "ISVAT", "STCRD", "ARBAL")}
    real = SW.apply

    def express_sold_first(account_dir, ops):
        table = dbf.Table(str(Path(account_dir) / "STMAS.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            with table[0] as row:  # ICE01：Express 同时卖掉一件
                row.TOTBAL, row.TOTVAL = 4.0, 40.0
        finally:
            table.close()
        return real(account_dir, ops)

    monkeypatch.setattr(SW, "apply", express_sold_first)
    res = _write(acct, _sale([_stock("น้ำแข็งหลอด", 2, 30.0)]), shared=True)
    assert not res.ok and res.error_code == W.ERR_WAITING_LOCK
    assert {name: _live(acct, name) for name in before} == before
    assert [(r["TOTBAL"], r["TOTVAL"]) for r in _live(acct, "STMAS") if r["STKCOD"].strip() == "ICE01"] == [(4.0, 40.0)]


def test_an_exclusive_open_writes_nothing(acct, monkeypatch):
    _without_stloc(acct)
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda account_dir, tables: ["ARTRN"])
    before = _bytes(acct)
    res = _write(acct, _sale([_service("ค่าขนส่ง", 100.0)]), shared=True)
    assert not res.ok and res.error_code == W.ERR_WAITING_LOCK
    assert _bytes(acct) == before


def test_a_readback_mismatch_undoes_the_whole_sale(acct, monkeypatch):
    _without_stloc(acct)
    before = {name: _live(acct, name) for name in _TABLES}

    def wrong(*args, **kwargs):
        raise W._WriteError("ARTRN row missing or NETAMT mismatch", W.ERR_VERIFY)

    monkeypatch.setattr(WS, "_verify", wrong)
    payload = _sale([_stock("น้ำแข็งหลอด", 2, 30.0), _stock("น้ำแข็งบด", 1, 15.0), _service("ค่าขนส่ง", 10.0)])
    payload["customer"] = {"code": "", "name": "ร้านลูกค้าใหม่", "tax_id": "0999888777666", "prename": "ร้าน",
                           "customer_new": True}
    res = _write(acct, payload, shared=True)
    assert not res.ok and res.error_code == W.ERR_VERIFY
    assert {name: _live(acct, name) for name in before} == before


def test_a_pos_voucher_readback_mismatch_undoes_the_whole_day(datat, monkeypatch):
    before = {name: _live(datat, name) for name in ("ARTRN", "GLJNL", "GLJNLIT", "ISVAT", "ARBAL", "ISRUN")}

    def wrong(*args, **kwargs):
        raise W._WriteError("POS transfer voucher not written", W.ERR_VERIFY)

    monkeypatch.setattr(WS.pos_journal, "verify", wrong)
    res = _write(datat, POS._pos_sale(), shared=True)
    assert not res.ok and res.error_code == W.ERR_VERIFY
    assert {name: _live(datat, name) for name in before} == before


def test_a_refusal_while_recording_writes_nothing(acct, monkeypatch):
    _without_stloc(acct)
    before = _bytes(acct)

    def missing(*args, **kwargs):
        raise WS.stock_sale.StockItemNotFound("ISACC[ST01] 缺存货/COGS 科目")

    monkeypatch.setattr(WS.stock_sale, "stock_accounts", missing)
    res = _write(acct, _sale([_stock("น้ำแข็งหลอด", 2, 30.0)]), shared=True)
    assert not res.ok and res.error_code == WS.ERR_STOCK_NOT_FOUND
    assert _bytes(acct) == before
