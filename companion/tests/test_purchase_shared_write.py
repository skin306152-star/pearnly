# -*- coding: utf-8 -*-
"""进货（RR / HP）的记录式写入（``write_purchase(shared=True)``，照写全路径 W1，12-03 晚）。

同一张载荷、同一本合成账套的两份副本：一份走旧写法（直接写 + 回落 reindex），一份走记录式写入（记成操作清单 → ``shared_write.commit``，
开发回落 = 同一套语义的 Python 执行器）。写出的每一张 DBF 逐字节相同；冲突 / 读回不符时撤回、单据不留下。runner 侧在测试机上验。
"""

from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path

import dbf
import pytest

from companion import account_lock, cdx_reindex, dbf_schema as S, dbf_writer as W, product_master, shared_write as SW
from test_stock_location import _append, _item, _purchase, _rows, acct  # noqa: F401  (fixture)

FIXED_NOW = dt.datetime(2026, 12, 3, 23, 30, 0)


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


def _copies(acct: Path, tmp_path: Path):
    old, new = tmp_path / "old" / "test", tmp_path / "new" / "test"
    shutil.copytree(acct, old)
    shutil.copytree(acct, new)
    return old, new


def _write(folder: Path, payload, *, shared: bool):
    return W.write_purchase(payload, folder, allowed_sets=("DATAT",), selected_dir=str(folder), make_backup=False,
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
            for field in tables[0].field_names:
                start, length = a._meta[field][1], a._meta[field][2]
                left, right = bytes(a._data[start:start + length]), bytes(b._data[start:start + length])
                if left != right:
                    out.append((number, field, left, right))
    finally:
        for table in tables:
            table.close()
    return name, out


def _same_as_old(acct, tmp_path, payload):
    old, new = _copies(acct, tmp_path)
    before = _bytes(new)
    first, second = _write(old, payload, shared=False), _write(new, payload, shared=True)
    assert first.ok, first.error
    assert second.ok, second.error
    assert (second.docnum, second.party_code, second.created_party, second.line_modes, second.notes) == \
        (first.docnum, first.party_code, first.created_party, first.line_modes, first.notes)
    written, expected = _bytes(new), _bytes(old)
    differ = [name for name in expected if written[name] != expected[name]]
    assert differ == [], [_field_diff(old, new, name[:-4]) for name in differ]
    assert [name for name in expected if written[name] != before[name]], "nothing was written"
    return first, new


def _service(name, amount, **extra):
    return {"name": name, "code": "", "qty": "1", "unit_price": str(amount), "amount": f"{amount:.2f}", "unit": "",
            "item_mode": "direct_account", **extra}


# ── 新旧逐字节 ─────────────────────────────────────────────────────────────────────────────────────────


def test_a_credit_purchase_of_services_is_byte_for_byte_the_old_write(acct, tmp_path):
    _same_as_old(_without_stloc(acct), tmp_path, _purchase([_service("ค่าขนส่ง", 100.0), _service("ค่าแรง", 50.0)]))


def test_a_cash_purchase_is_byte_for_byte_the_old_write(acct, tmp_path):
    _same_as_old(_without_stloc(acct), tmp_path, _purchase([_service("ค่าขนส่ง", 80.0)], doctype="HP"))


def test_a_purchase_without_lines_is_byte_for_byte_the_old_write(acct, tmp_path):
    payload = _purchase([_service("ค่าขนส่ง", 80.0)])
    payload.update(items=[], items_status="none")
    _same_as_old(_without_stloc(acct), tmp_path, payload)


def test_a_new_supplier_is_created_in_the_same_apply_byte_for_byte(acct, tmp_path):
    payload = _purchase([_service("ค่าขนส่ง", 120.0)])
    payload["supplier"] = {"code": "", "name": "ร้านทดสอบใหม่", "tax_id": "0999888777666", "prename": "ร้าน",
                           "supplier_new": True, "branch": "00002"}
    first, new = _same_as_old(_without_stloc(acct), tmp_path, payload)
    assert first.created_party and len(_rows(new, "APMAS", SUPCOD=first.party_code)) == 1


def test_remarks_under_the_lines_are_byte_for_byte_the_old_write(acct, tmp_path):
    _same_as_old(_without_stloc(acct), tmp_path,
                 _purchase([_service("ค่าซ่อม", 60.0, remarks=["เลขตัวถัง MR0001"])]))


def test_stock_lines_into_existing_items_are_byte_for_byte_the_old_write(acct, tmp_path):
    _same_as_old(_without_stloc(acct), tmp_path,
                 _purchase([_item("ICE01", 2, 20.0, "stock_item"), _item("ICE01", 3, 30.0, "stock_item"),
                            _item("ICE02", 1, 5.0, "stock_item")]))


def test_a_new_stock_item_created_with_the_purchase_is_byte_for_byte_the_old_write(acct, tmp_path):
    item = {"name": "น้ำแข็งบด", "code": "", "qty": "6", "unit_price": "20", "amount": "120.00", "unit": "ถัง",
            "item_mode": "stock_item"}
    _same_as_old(_without_stloc(acct), tmp_path, _purchase([item, _service("ค่าขนส่ง", 10.0)]))


def test_stock_lines_with_warehouse_balances_are_byte_for_byte_the_old_write(acct, tmp_path):
    item = {"name": "น้ำแข็งบด", "code": "", "qty": "6", "unit_price": "20", "amount": "120.00", "unit": "ถัง",
            "item_mode": "stock_item", "loccod": "02"}
    _same_as_old(acct, tmp_path, _purchase([_item("ICE01", 4, 40.0, "stock_item"), item]))


# ── 冲突与读回 ─────────────────────────────────────────────────────────────────────────────────────────


def _isrun(folder: Path, prefix="RR", number="0000041"):
    _append(folder / "ISRUN.DBF", [{"PREFIX": prefix, "JNLTYP": S.JNLTYP_PURCHASE, "DOCNUM": number}])


def _live(folder: Path, name: str):
    table = dbf.Table(str(folder / f"{name}.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return [dict(zip(table.field_names, record)) for record in table if not dbf.is_deleted(record)]
    finally:
        table.close()


def test_the_book_counter_is_a_compare_and_swap(acct):
    _isrun(_without_stloc(acct))
    res = _write(acct, _purchase([_service("ค่าขนส่ง", 100.0)]), shared=True)
    assert res.ok, res.error
    assert [row["DOCNUM"].strip() for row in _live(acct, "ISRUN")] == ["0000042"]


def test_express_taking_a_number_meanwhile_leaves_nothing_and_waits(acct, monkeypatch):
    _isrun(_without_stloc(acct))
    before = {name: _live(acct, name) for name in ("APTRN", "GLJNL", "GLJNLIT", "ISVAT", "STCRD", "APBAL")}
    real = SW.apply

    def express_saved_first(account_dir, ops):
        table = dbf.Table(str(Path(account_dir) / "ISRUN.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            with table[0] as row:
                row.DOCNUM = "0000042"
        finally:
            table.close()
        return real(account_dir, ops)

    monkeypatch.setattr(SW, "apply", express_saved_first)
    res = _write(acct, _purchase([_service("ค่าขนส่ง", 100.0)]), shared=True)
    assert not res.ok and res.error_code == W.ERR_WAITING_LOCK
    assert {name: _live(acct, name) for name in before} == before


def test_an_exclusive_open_writes_nothing(acct, monkeypatch):
    _without_stloc(acct)
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda account_dir, tables: ["APTRN"])
    before = _bytes(acct)
    res = _write(acct, _purchase([_service("ค่าขนส่ง", 100.0)]), shared=True)
    assert not res.ok and res.error_code == W.ERR_WAITING_LOCK
    assert _bytes(acct) == before


def test_a_readback_mismatch_undoes_the_whole_purchase(acct, monkeypatch):
    _without_stloc(acct)
    before = {name: _live(acct, name) for name in ("APTRN", "GLJNL", "GLJNLIT", "ISVAT", "STCRD", "STMAS", "APBAL")}

    def wrong(*args, **kwargs):
        raise W._WriteError("APTRN row missing or NETAMT mismatch", W.ERR_VERIFY)

    monkeypatch.setattr(W, "_verify", wrong)
    res = _write(acct, _purchase([_item("ICE01", 2, 20.0, "stock_item"), _service("ค่าขนส่ง", 10.0)]), shared=True)
    assert not res.ok and res.error_code == W.ERR_VERIFY
    assert {name: _live(acct, name) for name in before} == before


def test_a_refusal_while_recording_writes_nothing(acct):
    _without_stloc(acct)
    before = _bytes(acct)
    res = _write(acct, _purchase([_item("ICE01", -1, 20.0, "stock_item")]), shared=True)
    assert not res.ok and res.error_code == W.ERR_STOCK_IN
    assert _bytes(acct) == before
