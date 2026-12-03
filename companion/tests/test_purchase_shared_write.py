# -*- coding: utf-8 -*-
"""进货（RR / HP）的记录式写入（照写全路径 W1，12-03 晚）：一张单记成操作清单 → ``shared_write.commit``（开发回落 = 同一套语义的
Python 执行器）。取号比对后改；Express 同时取号 / 独占着表 / 读回不符 / 记录阶段拒写时，单据不留下。与旧写法逐字节对照由真账副本
回归承担（``scripts/express_regression_types/purchase*.py``，旧源码 vs 新源码）；runner 侧在测试机上验。
"""

from __future__ import annotations

from pathlib import Path

import dbf
import pytest

from companion import account_lock, cdx_reindex, dbf_schema as S, dbf_writer as W, shared_write as SW
from test_stock_location import _append, _item, _purchase, acct  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def fallback(monkeypatch):
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: False)
    monkeypatch.setattr(cdx_reindex, "dbf_fallback_allowed", lambda: True)
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda account_dir, tables: [])


def _without_stloc(folder: Path) -> Path:
    for path in folder.glob("STLOC.*"):
        path.unlink()
    return folder


def _write(folder: Path, payload):
    return W.write_purchase(payload, folder, allowed_sets=("DATAT",), selected_dir=str(folder))


def _bytes(folder: Path):
    return {path.name: path.read_bytes() for path in sorted(folder.glob("*.DBF"))}


def _service(name, amount, **extra):
    return {"name": name, "code": "", "qty": "1", "unit_price": str(amount), "amount": f"{amount:.2f}", "unit": "",
            "item_mode": "direct_account", **extra}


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
    res = _write(acct, _purchase([_service("ค่าขนส่ง", 100.0)]))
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
    res = _write(acct, _purchase([_service("ค่าขนส่ง", 100.0)]))
    assert not res.ok and res.error_code == W.ERR_WAITING_LOCK
    assert {name: _live(acct, name) for name in before} == before


def test_an_exclusive_open_writes_nothing(acct, monkeypatch):
    _without_stloc(acct)
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda account_dir, tables: ["APTRN"])
    before = _bytes(acct)
    res = _write(acct, _purchase([_service("ค่าขนส่ง", 100.0)]))
    assert not res.ok and res.error_code == W.ERR_WAITING_LOCK
    assert _bytes(acct) == before


def test_a_readback_mismatch_undoes_the_whole_purchase(acct, monkeypatch):
    _without_stloc(acct)
    before = {name: _live(acct, name) for name in ("APTRN", "GLJNL", "GLJNLIT", "ISVAT", "STCRD", "STMAS", "APBAL")}

    def wrong(*args, **kwargs):
        raise W._WriteError("APTRN row missing or NETAMT mismatch", W.ERR_VERIFY)

    monkeypatch.setattr(W, "_verify", wrong)
    res = _write(acct, _purchase([_item("ICE01", 2, 20.0, "stock_item"), _service("ค่าขนส่ง", 10.0)]))
    assert not res.ok and res.error_code == W.ERR_VERIFY
    assert {name: _live(acct, name) for name in before} == before


def test_a_refusal_while_recording_writes_nothing(acct):
    _without_stloc(acct)
    before = _bytes(acct)
    res = _write(acct, _purchase([_item("ICE01", -1, 20.0, "stock_item")]))
    assert not res.ok and res.error_code == W.ERR_STOCK_IN
    assert _bytes(acct) == before


# ── 同一张单新建的档：记录期间读得到（``shared_write.recording``） ─────────────────────────────────────────────


def test_a_supplier_created_with_the_purchase_gives_its_branch_to_the_header_and_the_vat_record(acct):
    payload = _purchase([_service("ค่าขนส่ง", 120.0)])
    payload["supplier"] = {"code": "", "name": "ร้านทดสอบใหม่", "tax_id": "0999888777666", "prename": "ร้าน",
                           "supplier_new": True, "branch": "00002"}
    res = _write(_without_stloc(acct), payload)
    assert res.ok, res.error
    assert res.created_party
    header = [row for row in _live(acct, "APTRN") if row["DOCNUM"].strip() == res.docnum]
    vat = [row for row in _live(acct, "ISVAT") if row["DOCNUM"].strip() == res.docnum]
    assert len(header) == len(vat) == 1
    assert int(str(header[0]["ORGNUM"]).strip()) == 2 and int(str(vat[0]["ORGNUM"]).strip()) == 2
    assert len([row for row in _live(acct, "APMAS") if row["SUPCOD"].strip() == res.party_code]) == 1


def test_a_service_line_takes_the_unit_of_the_item_created_with_it(acct):
    res = _write(_without_stloc(acct), _purchase([_service("ค่าขนส่ง", 100.0)]))
    assert res.ok, res.error
    lines = [row for row in _live(acct, "STCRD") if row["DOCNUM"].strip() == res.docnum]
    assert len(lines) == 1 and lines[0]["TQUCOD"].strip()


# ── 发号按索引只读这个前缀的行（12-04 主会话方案 D；用不了索引照旧整表扫） ─────────────────────────────────────────


def _heads(folder: Path, numbers, deleted=()):
    _append(folder / "APTRN.DBF", [{"RECTYP": "1", "DOCNUM": number} for number in numbers])
    if deleted:
        table = dbf.Table(str(folder / "APTRN.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            for record in table:
                if record["DOCNUM"].strip() in deleted:
                    dbf.delete(record)
        finally:
            table.close()


def _recnos(folder: Path, numbers):
    table = dbf.Table(str(folder / "APTRN.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return [dbf.recno(record) + 1 for record in table if record["DOCNUM"].strip() in numbers]
    finally:
        table.close()


def _number(folder: Path):
    table = dbf.Table(str(folder / "APTRN.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return W._next_docnum(table, "RR", "690531", account_dir=folder)
    finally:
        table.close()


def test_numbering_reads_only_the_rows_the_prefix_index_gives_deleted_ones_included(acct, monkeypatch):
    from companion import cdx_lookup

    _heads(acct, ["RR690531-001", "RR690531-002", "RR690531-007", "RR690601-009"], deleted={"RR690531-002"})
    asked = []

    def by_index(account_dir, table, field, prefix, *, deleted=False):
        asked.append((table, field, prefix, deleted))
        return _recnos(acct, {"RR690531-001", "RR690531-002"})   # 索引给的行（软删的 -002 也在）；-007 不在 → 证明只读这几行

    monkeypatch.setattr(cdx_lookup, "find_prefix", by_index)
    assert _number(acct) == "RR690531-003"
    assert asked == [("APTRN", "DOCNUM", "RR690531-", True)]


def test_numbering_without_a_usable_index_scans_the_whole_table_deleted_rows_included(acct, monkeypatch):
    from companion import cdx_lookup

    _heads(acct, ["RR690531-001", "RR690531-004", "RR690601-009"], deleted={"RR690531-004"})
    monkeypatch.setattr(cdx_lookup, "find_prefix", lambda *a, **k: None)
    assert _number(acct) == "RR690531-005"


def test_a_purchase_numbers_through_the_prefix_index(acct, monkeypatch):
    from companion import cdx_lookup

    asked = []

    def none(account_dir, table, field, prefix, *, deleted=False):
        asked.append((table, field, prefix, deleted))
        return None

    monkeypatch.setattr(cdx_lookup, "find_prefix", none)
    payload = _purchase([_service("ค่าขนส่ง", 100.0)])
    res = _write(_without_stloc(acct), payload)
    assert res.ok, res.error
    assert ("APTRN", "DOCNUM", f"RR{payload['docdate_be']}-", True) in asked
