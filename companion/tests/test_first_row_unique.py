# -*- coding: utf-8 -*-
"""首建「品×仓」STLOC 行 / 「科目×部门」GLBAL 行同键唯一（code review 1204 第 7 条）：CC 记录时读到没有这一行、要追加；
同一刻 Express 也首次往这个组合存单、先追加了同键的行 → 留两行，结存 / 余额被拆成两半。

做法（a）：本单号唯一（``shared_write.Unique``）扩成多栏键——runner ⓪ / ② 持锁段与写完读回核「读表之后别人新追加的未删行里每一栏
都相同」就撞上、整单撤回；本机立即重试（``write_retry``）重新计划时读到对方那一行，改走按增量加 / 比对后改。"""
from __future__ import annotations

import dbf
import pytest

from companion import dbf_schema as S, dbf_writer, shared_write as W, write_retry
from test_glbal_mark import DONE12, _native_glbal
from test_stock_location import (AP_ACC, PURCHASE_ACC, VAT_IN_ACC, _append, _buy, _item, _no_runner,  # noqa: F401
                                 _purchase, _rows, acct)


@pytest.fixture
def table(tmp_path):
    t = dbf.Table(str(tmp_path / "STLOC.DBF"), "STKCOD C(20); LOCCOD C(4); LOCBAL N(12,2)", dbf_type="vfp",
                  codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"STKCOD": "ICE01", "LOCCOD": "01", "LOCBAL": 5})
    t.close()
    return tmp_path


def _later(folder, *rows, deleted=False):
    t = dbf.Table(str(folder / "STLOC.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        for row in rows:
            t.append(row)
            if deleted:
                dbf.delete(t[-1])
    finally:
        t.close()


KEY = W.Unique("STLOC", "STKCOD", "ICE01", 1, (("LOCCOD", "02"),))


def test_a_multi_field_key_goes_into_the_plan_as_one_u_line(table):
    line = W.plan_text(table, [KEY]).strip()
    head, pairs = line.rsplit("|", 1)
    assert head == "U|STLOC|1"
    assert [pair.split("=")[0] for pair in pairs.split(";")] == ["STKCOD", "LOCCOD"]
    assert bytes.fromhex(pairs.split(";")[1].split("=")[1]) == b"02"


@pytest.mark.parametrize("row, deleted, hit", [
    ({"STKCOD": "ICE01", "LOCCOD": "02"}, False, True),     # Express 同时首建了同一品×仓
    ({"STKCOD": "ICE01", "LOCCOD": "03"}, False, False),    # 别的仓
    ({"STKCOD": "ICE01", "LOCCOD": "02"}, True, False),     # 软删行不算
    ({}, False, False),                                     # 多栏键不认空白行
])
def test_the_fallback_finds_the_same_key_appended_meanwhile(table, row, deleted, hit):
    _later(table, row, deleted=deleted)
    ops = [W.Append("STLOC", {"STKCOD": "ICE01", "LOCCOD": "02", "LOCBAL": 10}, native=False), KEY]
    if hit:
        with pytest.raises(W.Conflict, match=r"STLOC:2:STKCOD\+LOCCOD taken"):
            W.apply_with_dbf(table, ops)
    else:
        applied = W.apply_with_dbf(table, ops)
        assert applied.appended == [("STLOC", 3)]


def test_the_readback_finds_the_same_key_appended_after_our_write(table):
    applied = W.apply_with_dbf(table, [W.Append("STLOC", {"STKCOD": "ICE01", "LOCCOD": "02"}, native=False), KEY])
    W.check_unique(table, [KEY], applied)   # 只有我们自己的行：照过
    _later(table, {"STKCOD": "ICE01", "LOCCOD": "02"})
    with pytest.raises(W.NumberTaken, match=r"STKCOD\+LOCCOD taken"):
        W.check_unique(table, [KEY], applied, sleep=lambda s: None)


def test_the_recorder_keeps_one_check_per_key():
    rec = W.Recorder("x")
    rec.unique("STLOC", "STKCOD", "ICE01", 9, more=(("LOCCOD", "02"),))
    rec.unique("STLOC", "STKCOD", "ICE01", 4, more=(("LOCCOD", "02"),))
    rec.unique("STLOC", "STKCOD", "ICE01", 4, more=(("LOCCOD", "03"),))
    assert [(op.since, op.more) for op in rec.ops] == [(4, (("LOCCOD", "02"),)), (4, (("LOCCOD", "03"),))]


def test_a_same_key_conflict_is_retried_on_this_machine_at_once():
    res = dbf_writer.DbfWriteResult(False, error_code=dbf_writer.ERR_WAITING_LOCK,
                                    error="the account set changed while writing (STLOC:7:STKCOD+LOCCOD taken), nothing kept")
    assert write_retry.number_conflict(res)
    res = dbf_writer.DbfWriteResult(False, error_code=dbf_writer.ERR_WAITING_LOCK, error="GLBAL:4:ACCNUM+DEPCOD taken 21-01/")
    assert write_retry.number_conflict(res)


def test_a_purchase_into_a_new_warehouse_backs_off_when_express_starts_the_same_stloc_row(acct, monkeypatch):
    """同一件品第一次进仓 02：记录后、写之前 Express 也首建了 ICE01×02 → 整单撤回、按「等账套」回（本机立即重试会重新计划）；
    账套里只留 Express 那一行。"""
    real = W.apply

    def express_first(account_dir, ops):
        _append(acct / "STLOC.DBF", [{"STKCOD": "ICE01", "LOCCOD": "02", "LOCBAL": 3.0}])
        return real(account_dir, ops)

    monkeypatch.setattr(W, "apply", express_first)
    res = _buy(acct, _purchase([_item("ICE01", 10, 100.0, "stock_item")], loccod="02"))
    assert not res.ok and res.error_code == dbf_writer.ERR_WAITING_LOCK and "STKCOD+LOCCOD taken" in res.error
    assert write_retry.number_conflict(res)
    assert [row["LOCBAL"] for row in _rows(acct, "STLOC", STKCOD="ICE01", LOCCOD="02")] == [3.0]


def test_a_journal_account_new_to_glbal_backs_off_when_express_starts_the_same_row(acct, monkeypatch):
    _native_glbal(acct, [(PURCHASE_ACC, DONE12), (VAT_IN_ACC, DONE12), ("11-04-02-00", DONE12)])   # 应付科目这一行还没有
    real = W.apply

    def express_first(account_dir, ops):
        _append(acct / "GLBAL.DBF", [{"ACCNUM": AP_ACC, "DEPCOD": ""}])
        return real(account_dir, ops)

    monkeypatch.setattr(W, "apply", express_first)
    res = _buy(acct, _purchase([_item("ICE01", 2, 20.0, "stock_item")]))
    assert not res.ok and res.error_code == dbf_writer.ERR_WAITING_LOCK and "ACCNUM+DEPCOD taken" in res.error
    assert len(_rows(acct, "GLBAL", ACCNUM=AP_ACC)) == 1


def test_the_runner_checks_every_field_of_a_multi_field_key():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "packaging" / "native" / "cdx_reindex_runner.prg").read_text(encoding="utf-8")
    body = text.split("STATIC FUNCTION CheckUnique", 1)[1].split("STATIC FUNCTION", 1)[0]
    assert 'cLabel += iif(j == 1, "", "+")' in body and "ELSEIF ! Deleted()" in body
