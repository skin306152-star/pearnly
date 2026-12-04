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
from test_dbf_writer import datat  # noqa: F401  (fixture)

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
    def find_many(account_dir, table, field, values, deleted=False, **_kw):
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


# ── 存量补建（每本账套首单）：候选按 STCRD.STKCOD 索引找，单头按 DOCNUM 索引看，凭证标记只在要时读 ──

def _seed_old_lines(folder, _append, _old_cc_document):
    for acc, nam in (("53-01-00-00", "ค่าบริการ"), ("53-02-00-00", "ค่าเช่า"), ("53-03-00-00", "ค่าน้ำ"), ("53-04-00-00", "ค่าไฟ")):
        _append(folder, "GLACC", {"ACCNUM": acc, "ACCNAM": nam})
    _old_cc_document(folder, "RR0000001", "53-01-00-00")
    _old_cc_document(folder, "RR0000002", "53-02-00-00", userid="ACC01")    # 会计录的：不碰
    _old_cc_document(folder, "RR0000003", "53-03-00-00", userid="ACC01")    # 录入人是会计、凭证有 CC 标记：算 CC 写的
    _old_cc_document(folder, "RR0000004", "53-01-00-00")                    # 同码第二张：取第一张的行
    _old_cc_document(folder, "RR0000005", "53-04-00-00")
    t = dbf.Table(str(folder / "STCRD.DBF"), codepage=S.CODEPAGE)        # RR0000005 的明细软删了：不补
    t.open(dbf.READ_WRITE)
    try:
        dbf.delete(next(r for r in t if str(r["DOCNUM"]).strip() == "RR0000005"))
    finally:
        t.close()


def _backfill(folder):
    from companion import product_master as P

    made = P.backfill_account_items(folder, created_date=DAY)
    return made, (folder / "STMAS.DBF").read_bytes()


def test_backfill_through_the_indexes_matches_the_whole_table_read(datat, tmp_path, monkeypatch):
    import shutil

    from companion import writer_id
    from test_account_items import _append, _old_cc_document

    _seed_old_lines(datat, _append, _old_cc_document)
    other = tmp_path / "copy"
    shutil.copytree(datat, other)
    marks = []
    monkeypatch.setattr(writer_id, "cc_vouchers", lambda d: {"RR0000003"})
    monkeypatch.setattr(writer_id, "cc_written", lambda d, v: marks.append(d) or {"RR0000003"} & set(v))

    _whole(monkeypatch)
    want = _backfill(datat)
    assert want[0] == ["53-01-00-00", "53-03-00-00"]
    calls = []
    _indexed(monkeypatch, calls)
    marks.clear()
    assert _backfill(other) == want
    assert ("STCRD", "STKCOD") in calls and ("APTRN", "DOCNUM") in calls
    assert len(marks) == 1                                   # RR0000002 / 3 的录入人不是 PEARNLY：才读凭证标记


def test_backfill_with_no_candidate_lines_reads_no_heads_vouchers_or_details(datat, monkeypatch):
    from companion import writer_id

    monkeypatch.setattr(writer_id, "cc_vouchers", lambda d: pytest.fail("vouchers read"))
    monkeypatch.setattr(writer_id, "cc_written", lambda d, v: pytest.fail("vouchers read"))
    calls = []
    _indexed(monkeypatch, calls)
    assert _backfill(datat)[0] == []
    assert all(table == "STCRD" for table, _f in calls)


# ── 行说明：读回与作废按 DOCNUM 索引 ──

def test_line_remarks_readback_and_void_through_the_index_match_the_whole_table(tmp_path, monkeypatch):
    import shutil

    from companion import dbf_remarks

    folder = _synth_account.build(tmp_path / "book")
    items = [{"remarks": ["เลขตัวถัง A1", "เลขเครื่อง B2"]}, {"name": "x"}, {"remarks": ["S/N 1"]}]
    first = dbf_remarks.write(folder, "IV0000041", enumerate(items, start=1))
    dbf_remarks.write(folder, "IV0000042", enumerate(items[:1], start=1))
    dbf_remarks.void(folder, "IV0000042")                                   # 同号以外的软删行
    other = tmp_path / "copy"
    shutil.copytree(folder, other)

    def run(book):
        dbf_remarks.check(book, "IV0000041", first)
        return (dbf_remarks.has_line_remarks(book, "IV0000041"), dbf_remarks.has_line_remarks(book, "IV0000042"),
                dbf_remarks.void(book, "IV0000041"), (book / "ARTRNRM.DBF").read_bytes())

    _whole(monkeypatch)
    want = run(folder)
    calls = []
    _indexed(monkeypatch, calls)
    assert run(other) == want and want[:3] == (True, False, 3)
    assert ("ARTRNRM", "DOCNUM") in calls
