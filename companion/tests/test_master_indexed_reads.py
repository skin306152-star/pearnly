# -*- coding: utf-8 -*-
"""主档按码读、明细读回只读要的行（第二轮读表提速，W5，12-04）：与整表读的结果完全相同。

真 runner 的 ``ROWS`` 在测试机上用真账副本验（``scripts/express-shared-write-regression.py``）；这里用整表扫描实现的假查找把各读点
切到「按索引」分支（同 runner 语义：字段等于值的行、升序；Express 的标签不含软删行，要连软删行一起看时回 ``None``），
再与「用不了索引、整表读」逐项比。账套里放一条同码的软删旧档（排在活档前面、分店号与税号都不同），核两条路都只认活档。"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import dbf
import pytest

from companion import cdx_lookup, cdx_reindex, dbf_detail, master_create, shared_write as W
from companion import dbf_schema as S

from tests import _synth_account
from tests.test_master_record_ops import _cus_entry, _sup_entry

DAY = dt.date(2026, 6, 25)


@pytest.fixture(autouse=True)
def fallback(monkeypatch):
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: False)
    monkeypatch.setattr(cdx_reindex, "dbf_fallback_allowed", lambda: True)


def _scan(path: Path, field: str, value: str):
    t = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        return [dbf.recno(r) + 1 for r in t if str(r[field] or "").strip() == value and not dbf.is_deleted(r)]
    finally:
        t.close()


def _indexed(monkeypatch, calls):
    def find_many(account_dir, table, field, values, deleted=False):
        calls.append((table, field))
        if deleted:
            return None
        return {str(v): _scan(Path(account_dir) / f"{table}.DBF", field, str(v)) for v in values}

    monkeypatch.setattr(cdx_lookup, "find_many", find_many)


def _whole(monkeypatch):
    monkeypatch.setattr(cdx_lookup, "find_many", lambda *a, **k: None)


def _old_twin_deleted(folder: Path, table: str, field: str, code: str) -> None:
    """同码的软删旧档排在活档前面：把活档复制一份追加在后，原行改成分店 3、别的税号再打删除标记。"""
    t = dbf.Table(str(folder / f"{table}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_WRITE)
    try:
        row = next(r for r in t if str(r[field] or "").strip() == code and not dbf.is_deleted(r))
        t.append({name: row[name] for name in t.field_names})
        dbf.write(row, ORGNUM=3, TAXID="9999999999999")
        dbf.delete(row)
    finally:
        t.close()


@pytest.fixture
def book(tmp_path):
    folder = _synth_account.build(tmp_path / "book")
    sup = master_create.ensure_supplier(folder, _sup_entry(), created_date=DAY)
    cus = master_create.ensure_customer(folder, _cus_entry(), created_date=DAY)
    _old_twin_deleted(folder, "APMAS", "SUPCOD", sup)
    _old_twin_deleted(folder, "ARMAS", "CUSCOD", cus)
    return folder, sup, cus


def _reads(folder: Path, sup: str, cus: str):
    out = []
    for table, field, code, tax in (("APMAS", "SUPCOD", sup, "0107544000108"), ("ARMAS", "CUSCOD", cus, "2222222222222")):
        for probe in (code, "NOPE999"):
            out.append((
                master_create.party_orgnum(folder, table, field, probe),
                master_create._code_exists(folder, table, field, probe),
                master_create._verify_row(folder, table, field, probe, tax),
                master_create._verify_row(folder, table, field, probe, "1111111111111"),
                [(op.table, op.recno, op.deltas) for op in master_create.party_balance_ops(folder, table, probe, Decimal("5"))],
            ))
    rec = W.Recorder(folder)
    master_create.move_party_balance(folder, "APMAS", sup, Decimal("7"), received=DAY + dt.timedelta(days=1), rec=rec)
    out.append([(type(op).__name__, op.recno) for op in rec.ops])
    return out


def test_reads_by_party_code_through_the_index_match_the_whole_table_scan(book, monkeypatch):
    folder, sup, cus = book
    _whole(monkeypatch)
    want = _reads(folder, sup, cus)
    calls = []
    _indexed(monkeypatch, calls)
    assert _reads(folder, sup, cus) == want
    assert ("APMAS", "SUPCOD") in calls and ("ARMAS", "CUSCOD") in calls
    # 软删旧档不算：活档在后面（分店 0、原税号），按码读到的就是它
    assert want[0][:4] == (0, True, None, want[0][3]) and "TAXID readback mismatch" in want[0][3]
    assert want[1][:4] == (0, False, "APMAS row NOPE999 not found after create", "APMAS row NOPE999 not found after create")
    assert want[0][4] and want[0][4][0][1] > 1


def _detail(folder: Path):
    items = [{"name": "ค่าบริการ", "qty": "1", "unit_price": "100", "amount": "100", "item_mode": "non_stock_item"},
             {"name": "ค่าธรรมเนียม", "amount": "30", "account": "52-06-00-00"}]
    rec = W.Recorder(folder)
    dbf_detail.write_stcrd_detail(folder, "RR0000001", DAY, items, "ป001", "53-01-00-00",
                                  ref_no="R-1", posopr=S.STCRD_POSOPR_PURCHASE, rec=rec)
    applied = W.commit(rec)
    return [number for table, number in applied.appended if table == "STCRD"]


def _verdict(fn):
    try:
        return ("ok", fn())
    except dbf_detail.DetailVerifyError as exc:
        return ("err", str(exc), exc.evidence if hasattr(exc, "evidence") else exc.args)


def test_detail_readback_by_the_reported_row_numbers_matches_the_whole_table_read(tmp_path):
    folder = _synth_account.build(tmp_path / "book")
    recnos = _detail(folder)
    assert len(recnos) == 2

    def both(*args, **kwargs):
        whole = _verdict(lambda: dbf_detail.verify_detail(folder, "RR0000001", *args, **kwargs))
        indexed = _verdict(lambda: dbf_detail.verify_detail(folder, "RR0000001", *args, recnos=recnos, **kwargs))
        assert indexed == whole
        return whole

    assert both(Decimal("130"), 2) == ("ok", None)
    assert both(Decimal("130"), 3)[0] == "err"                       # 行数不符：证据（含软删行数）两条路一样
    assert both(Decimal("999"), 2)[0] == "err"                       # 合计不符
    assert both(Decimal("130"), 2, since_recno=recnos[-1] - 1)[0] == "err"   # 只看不早于 since_recno 的行
    assert both(Decimal("130"), 2, allow_stock_impact=True) == ("ok", None)


def test_detail_readback_only_reads_the_reported_rows(tmp_path, monkeypatch):
    folder = _synth_account.build(tmp_path / "book")
    recnos = _detail(folder)
    monkeypatch.setattr(S, "live_rows", lambda *_a, **_k: pytest.fail("whole-table read"))
    assert dbf_detail.verify_detail(folder, "RR0000001", Decimal("130"), 2, recnos=recnos) is None
    # 回报的行号漏了一行 → 照样判不符（不会因为只读回报的行而放过）
    with pytest.raises(dbf_detail.DetailVerifyError):
        dbf_detail.verify_detail(folder, "RR0000001", Decimal("130"), 2, recnos=recnos[:1])
