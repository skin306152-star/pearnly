# -*- coding: utf-8 -*-
"""进货（RR / HP）的记录式写入（照写全路径 W1，12-03 晚）：一张单记成操作清单 → ``shared_write.commit``（开发回落 = 同一套语义的
Python 执行器）。取号比对后改；Express 同时取号 / 独占着表 / 读回不符 / 记录阶段拒写时，单据不留下。与旧写法逐字节对照由真账副本
回归承担（``scripts/express_regression_types/purchase*.py``，旧源码 vs 新源码）；runner 侧在测试机上验。
"""

from __future__ import annotations

import json
from pathlib import Path

import dbf
import pytest

from companion import account_lock, cdx_reindex, dbf_detail, dbf_schema as S, dbf_writer as W, docno, shared_write as SW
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


# ── 发号走水位（12-04 主会话方案 F；逐情形与整表扫比号见 ``test_docno_watermark.py``） ─────────────────────────────────────


def test_a_purchase_numbers_through_the_watermark_and_the_next_one_reads_only_its_own_row(acct):
    _without_stloc(acct)
    payload = _purchase([_service("ค่าขนส่ง", 100.0)])
    first = _write(acct, payload)
    assert first.ok, first.error
    mark = json.loads((acct / docno.FILE).read_text(encoding="utf-8"))["tables"]["APTRN"]["max:DOCNUM"]
    second = _write(acct, payload | {"ref_no": "INV-2"})
    assert second.ok, second.error
    head = f"RR{payload['docdate_be']}-"
    assert first.docnum.startswith(head) and second.docnum == f"{head}{int(first.docnum[len(head):]) + 1:03d}"
    after = json.loads((acct / docno.FILE).read_text(encoding="utf-8"))["tables"]["APTRN"]["max:DOCNUM"]
    assert after["rows"] == mark["rows"] + 1 and after["tail"] == first.docnum


# ── 读回只读这次追加的行（APPLY 回报的行号；提速验收 12-04） ─────────────────────────────────────────────────────


def _numbers(folder: Path, name: str, field: str, docnum: str):
    table = dbf.Table(str(folder / f"{name}.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return [dbf.recno(r) + 1 for r in table if not dbf.is_deleted(r) and str(r[field]).strip() == docnum]
    finally:
        table.close()


def test_the_readback_reads_only_the_rows_the_write_reported(acct, monkeypatch):
    _without_stloc(acct)
    seen = {}
    real = W._verify

    def spy(*args, **kwargs):
        seen.update(kwargs.get("written") or {})
        return real(*args, **kwargs)

    monkeypatch.setattr(W, "_verify", spy)
    payload = _purchase([_item("ICE01", 2, 20.0, "stock_item"), _service("ค่าขนส่ง", 10.0)])
    res = _write(acct, payload)
    assert res.ok, res.error
    docnum = res.docnum
    for name, field in (("APTRN", "DOCNUM"), ("GLJNLIT", "VOUCHER"), ("ISVAT", "DOCNUM"), ("STCRD", "DOCNUM")):
        assert set(_numbers(acct, name, field, docnum)) <= set(seen[name])
    whole = dict(base=None, detail_n=0, has_stock=True)
    total = W.Decimal(str(payload["total_amount"]))
    W._verify(acct, docnum, total, True, **whole)                                    # 整表读：过
    W._verify(acct, docnum, total, True, **whole, written=seen)                     # 只读追加行：同样过
    with pytest.raises(W._WriteError, match="APTRN row missing"):
        W._verify(acct, docnum, total, True, **whole, written={})                   # 没报追加行 = 没有这张单（不回落整表）
    lines = _numbers(acct, "GLJNLIT", "VOUCHER", docnum)
    with pytest.raises(W._WriteError, match="GL not balanced"):   # 少报一条分录：借贷不平（只看报回的行）
        W._verify(acct, docnum, total, True, **whole, written={**seen, "GLJNLIT": lines[1:]})


def test_the_detail_readback_gets_the_stcrd_rows(acct, monkeypatch):
    _without_stloc(acct)
    got = {}
    real = dbf_detail.verify_detail

    def spy(*args, **kwargs):
        got["recnos"] = kwargs.get("recnos")
        return real(*args, **kwargs)

    monkeypatch.setattr(dbf_detail, "verify_detail", spy)
    res = _write(acct, _purchase([_item("ICE01", 2, 20.0, "stock_item"), _service("ค่าขนส่ง", 10.0)]))
    assert res.ok, res.error
    assert sorted(got["recnos"]) == _numbers(acct, "STCRD", "DOCNUM", res.docnum)
