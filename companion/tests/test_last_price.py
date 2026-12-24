# -*- coding: utf-8 -*-
"""商品最近进价 / 售价、对方最近日期、税表标记、单头修改日照 Express 原生（12-23，``docs/work/2026-12-23-cc-direct-master-last.md``）。"""

from __future__ import annotations

import datetime as dt
import threading
from pathlib import Path

import dbf
import pytest

from account_rules_fixture import seed
from companion import dbf_schema as S
from companion import last_price
from companion import shared_write as W
from test_dbf_stock import _entry, _line, _write, book  # noqa: F401
from test_stock_balance_native import _set
from test_stock_location import REVENUE_ACC, _buy, _item, _purchase, _rows, _sale, _sell, acct  # noqa: F401

IN = ("LPURPR", "LPURQU", "LPURFAC", "LPDISC", "LPURDAT")
OUT = ("LSELLPR", "LSELLQU", "LSELLFAC", "LSDISC", "LSELDAT")
BUY_DAY, SELL_DAY = dt.date(2026, 1, 15), dt.date(2026, 3, 20)


@pytest.fixture
def known(book):
    seed(book, "APMAS", [{"SUPCOD": "S001", "SUPNAM": "โรงน้ำแข็ง"}])
    seed(book, "ARMAS", [{"CUSCOD": "C001", "CUSNAM": "ร้านป้าแดง"}])
    _set(book, "STMAS", "STKCOD", "ICE01", TOTBAL=50.0, TOTVAL=500.0, MREMBAL=50.0, MREMVAL=500.0,
         LPURPR=7.0, LPURQU="ลง", LPURFAC=12.0, LPDISC="      0.06", LPURDAT=dt.date(2026, 1, 1),
         LSELLPR=9.0, LSELLQU="ลง", LSELLFAC=12.0, LSDISC="      0.02", LSELDAT=dt.date(2026, 1, 1))
    return book


def _last(acct, names, code="ICE01"):
    row = _rows(acct, "STMAS", STKCOD=code)[0]
    return tuple(row[name].strip() if isinstance(row[name], str) else row[name] for name in names)


@pytest.mark.parametrize("doctype", ["RR", "HP"])
def test_a_purchase_records_the_price_of_its_own_line_and_clears_an_old_discount(known, doctype):
    before = _last(known, OUT)
    res = _buy(known, _purchase([_item("ICE01", 5, 100.0, "stock_item")], doctype=doctype))
    assert res.ok, res.error
    line = _rows(known, "STCRD", DOCNUM=res.docnum)[0]
    assert _last(known, IN) == (line["UNITPR"], line["TQUCOD"].strip(), 1.0, "", BUY_DAY)
    assert _last(known, OUT) == before  # 进货不动售价
    assert _rows(known, "APMAS", SUPCOD="S001")[0]["LASRCV"] == BUY_DAY


@pytest.mark.parametrize("doctype", ["IV", "HS"])
def test_a_sale_records_the_price_and_the_customer_date(known, doctype):
    before = _last(known, IN)
    res = _sell(known, _sale([_item("ICE01", 2, 90.0, "stock_sale")], doctype=doctype))
    assert res.ok, res.error
    line = _rows(known, "STCRD", DOCNUM=res.docnum)[0]
    assert _last(known, OUT) == (line["UNITPR"], line["TQUCOD"].strip(), 1.0, "", SELL_DAY)
    assert _last(known, IN) == before
    customer = _rows(known, "ARMAS", CUSCOD="C001")[0]
    assert customer["LASIVC"] == SELL_DAY
    assert bool(customer["BALANCE"]) == (doctype == "IV")  # 现销不动余额


def test_a_document_dated_before_the_last_one_changes_neither_price_nor_dates(known):
    late = dt.date(2026, 12, 31)
    _set(known, "STMAS", "STKCOD", "ICE01", LPURDAT=late, LSELDAT=late)
    _set(known, "APMAS", "SUPCOD", "S001", LASRCV=late)
    _set(known, "ARMAS", "CUSCOD", "C001", LASIVC=late)
    before = _last(known, IN), _last(known, OUT)
    assert _buy(known, _purchase([_item("ICE01", 5, 100.0, "stock_item")])).ok
    assert _sell(known, _sale([_item("ICE01", 2, 90.0, "stock_sale")])).ok
    assert (_last(known, IN), _last(known, OUT)) == before
    assert _rows(known, "APMAS", SUPCOD="S001")[0]["LASRCV"] == late
    assert _rows(known, "ARMAS", CUSCOD="C001")[0]["LASIVC"] == late


def test_another_document_of_the_same_day_replaces_the_price(known):
    assert _buy(known, _purchase([_item("ICE01", 5, 100.0, "stock_item")])).ok
    assert _buy(known, _purchase([_item("ICE01", 5, 150.0, "stock_item")])).ok
    assert _last(known, IN)[0] == 30.0


def test_a_free_line_keeps_the_last_price_and_date(known):
    before = _last(known, OUT)
    assert _sell(known, _sale([_item("ICE01", 1, 0.0, "stock_sale"), _item("ICE02", 1, 50.0, "stock_sale")])).ok
    assert _last(known, OUT) == before
    assert _last(known, OUT, "ICE02")[0] == 50.0


@pytest.mark.parametrize("first, second", [(500.0, 300.0), (300.0, 500.0)])
def test_the_first_line_sets_the_last_price_of_an_item_with_two_prices(known, first, second):
    """12-24 真机新录 RR0000114 / 115、IV0000038 / 39：两种先后都记第一行。"""
    assert _buy(known, _purchase([_item("ICE01", 1, first, "stock_item"), _item("ICE01", 1, second, "stock_item")])).ok
    assert _last(known, IN)[0] == first
    assert _sell(known, _sale([_item("ICE01", 1, first, "stock_sale"), _item("ICE01", 1, second, "stock_sale")])).ok
    assert _last(known, OUT)[0] == first


def test_a_later_document_of_the_same_day_replaces_the_last_price(known):
    """12-24 真机 RR0000116：同一天第二张进货，最近价 500 → 100。"""
    for price in (500.0, 100.0):
        assert _buy(known, _purchase([_item("ICE01", 1, price, "stock_item")])).ok
        assert _last(known, IN)[0] == price


def test_a_service_item_is_never_priced(known):
    seed(known, "STMAS", [{"STKCOD": "SV01", "STKDES": "ค่าบริการ", "STKTYP": "3", "ACCCOD": "ST01", "QUCOD": "ถง"}])
    rec = W.Recorder(known)
    rec.append("STCRD", {"STKCOD": "SV01", "POSOPR": "9", "UNITPR": 80.0, "TFACTOR": 1.0})
    last_price.record(known, SELL_DAY, rec)
    assert not rec.pending("STMAS") and rec.current("STMAS", 3, "LSELLPR", 0.0) == 0.0


def test_an_item_created_with_the_document_gets_the_price_on_its_new_row(known):
    res = _buy(known, _purchase([{**_item("ถ่านอัดแท่ง", 2, 60.0, "stock_item"), "code": ""}]))
    assert res.ok, res.error
    row = _rows(known, "STMAS", STKDES="ถ่านอัดแท่ง")[0]
    assert (row["LPURPR"], row["LPURDAT"]) == (30.0, BUY_DAY)


def test_a_stock_entry_leaves_the_prices_alone(known):
    before = _last(known, IN), _last(known, OUT)
    assert _write(known, _entry("JU", [_line("ICE01", 3, unit_cost="12")])).ok
    assert (_last(known, IN), _last(known, OUT)) == before


def test_the_header_date_and_the_tax_row_marks_are_like_native(known):
    bought = _buy(known, _purchase([_item("ICE01", 5, 100.0, "stock_item")]))
    sold = _sell(known, _sale([_item("ICE01", 2, 90.0, "stock_sale")]))
    for table, res in (("APTRN", bought), ("ARTRN", sold)):
        assert _rows(known, table, DOCNUM=res.docnum)[0]["CHGDAT"] == dt.date.today()
        tax = _rows(known, "ISVAT", DOCNUM=res.docnum)[0]
        assert (tax["SELF_ADDED"], tax["HAD_MODIFY"]) == ("N", "N")


def _runner(cmd, action, folder=None):
    """假 runner：照 ``cdx_reindex_runner.prg`` 的 S 步做——APPLY 写新值、记撤销日志；UNDO 按清单逐栏：还是我们写的写回旧值，被改过的
    数字栏减差额、派生栏与文字日期留对方的。只认 STMAS 的 S 步。"""
    folder_, plan, undo, out = Path(cmd[2]), Path(cmd[3]), Path(cmd[4]), Path(cmd[6])
    ops = [line.split("|") for line in plan.read_text(encoding="ascii").splitlines() if line]
    table = S.Table(str(folder_ / "STMAS.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_WRITE)

    def parsed(name, raw):
        kind = chr(table.field_info(name)[0])
        text = bytes.fromhex(raw).decode(S.CODEPAGE)
        return float(text or 0) if kind in "NFB" else (dt.datetime.strptime(text, "%Y%m%d").date() if text.strip() else None) if kind == "D" else text

    try:
        steps = [(int(op[2]), index, op[3]) for index, op in enumerate(ops, start=1) if op[0] == "S"] if action == "APPLY" else [
            (int(line.split("|")[2]), int(line.split("|")[3]), ops[int(line.split("|")[3]) - 1][3]) for line in undo.read_text().splitlines()]
        for number, index, pairs in steps:
            if action == "APPLY":
                with undo.open("a") as log:
                    log.write(f"S|STMAS|{number}|{index}\n")
            with table[number - 1] as row:
                for pair in [pair for pair in pairs.split(";") if pair]:
                    name, values = pair.split("=", 1)
                    old, new = (parsed(name.rstrip("~"), raw) for raw in values.split(">"))
                    if action == "APPLY":
                        row[name.rstrip("~")] = new
                    elif W._same(row[name.rstrip("~")], new):
                        row[name.rstrip("~")] = old
                    elif not W._same(row[name.rstrip("~")], old) and isinstance(new, float) and not name.endswith("~"):
                        row[name] = row[name] - (new - old)
    finally:
        table.close()
    out.write_text("applied=.T.\n" if action == "APPLY" else "undone=.T.\n", encoding="ascii")
    return False


GROUPS = [("0", IN, BUY_DAY), ("9", OUT, SELL_DAY)]
# 对方存的：价、单位、倍数、折扣、日期里和我们不同的几栏
THEIRS = [{0: 100.0}, {1: "ขด"}, {2: 6.0}, {3: "10%"}, {4: dt.date(2026, 4, 1)}, {0: 100.0, 1: "ขด", 2: 6.0, 3: "10%", 4: dt.date(2026, 4, 1)}]


@pytest.fixture(params=["python", "readback", "startup"])
def undo_after(request, known, monkeypatch, tmp_path):
    """写一行最近价，回撤回的办法：开发回落、读回没过当场撤（真入口交给 runner 的清单）、CC 被杀后启动时按撤销日志自动撤。"""
    monkeypatch.setattr(W.tempfile, "tempdir", str(tmp_path))
    exe = tmp_path / "runner.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(W.cdx_reindex, "runner_path", lambda: exe)
    monkeypatch.setattr(W.cdx_reindex, "runner_available", lambda: request.param != "python")
    monkeypatch.setattr(W.cdx_reindex, "dbf_fallback_allowed", lambda: True)
    monkeypatch.setattr(W, "_run_runner", _runner)

    def write(action, day):
        rec = W.Recorder(known)
        rec.append("STCRD", {"STKCOD": "ICE01", "POSOPR": action, "UNITPR": 90.0, "TQUCOD": "ถง", "TFACTOR": 1.0})
        last_price.record(known, day, rec)
        applied = W.apply(known, [op for op in rec.ops if op.table == "STMAS"])
        if request.param != "startup":
            return applied.rollback

        def recover():
            monkeypatch.setattr(W, "_recovered", threading.Lock())
            return W.recover_leftovers(min_age=0) == [f"{known}: undone=True"]
        return recover
    return write


@pytest.mark.parametrize("action, columns, day", GROUPS)
def test_undoing_puts_the_last_price_back_when_nobody_touched_it(known, undo_after, action, columns, day):
    before = _last(known, IN), _last(known, OUT)
    undo = undo_after(action, day)
    assert _last(known, columns)[0] == 90.0
    assert undo()
    assert (_last(known, IN), _last(known, OUT)) == before


@pytest.mark.parametrize("theirs", THEIRS)
@pytest.mark.parametrize("action, columns, day", GROUPS)
def test_undoing_keeps_the_whole_group_when_express_changed_any_of_it(known, undo_after, action, columns, day, theirs):
    """写完到撤回之间 Express 又录了同一件：那一组整组留着，不拼出「对方的新价 + 更早的旧单位」；另一组照旧（12-24 D-89）。"""
    other = OUT if columns is IN else IN
    before = _last(known, other)
    undo = undo_after(action, day)
    _set(known, "STMAS", "STKCOD", "ICE01", **{columns[index]: value for index, value in theirs.items()})
    saved = _last(known, columns)
    assert undo()
    assert _last(known, columns) == saved
    assert _last(known, other) == before


def test_the_other_steps_of_the_undo_stay_as_they_are(known, tmp_path):
    """去掉一组只改那一步里的几栏：清单的条数、次序、别的步骤与撤销日志一字不变，原清单也不动（下次启动照它重新判）。"""
    number = next(index for index, row in enumerate(_rows(known, "STMAS"), start=1) if row["STKCOD"].strip() == "ICE01")
    ops = [W.Append("STCRD", {"STKCOD": "ICE01", "DOCNUM": "RR1"}),
           W.Swap("STMAS", number, {"TOTVAL": (500.0, 590.0), "LPURPR": (7.0, 90.0), "LPURQU": ("ลง", "ถง"), "LSELLPR": (9.0, 95.0)}),
           W.Add("STLOC", 1, {"LOCBAL": 1})]
    plan, undo = tmp_path / "plan.txt", tmp_path / "undo.txt"
    plan.write_text(W.plan_text(known, ops), encoding="ascii")
    undo.write_text(f"H|STMAS|00\nA|STCRD|1|1\nS|STMAS|{number}|2\nD|STLOC|1|LOCBAL=30>31\n", encoding="ascii")
    first, log = plan.read_text(), undo.read_text()
    _set(known, "STMAS", "STKCOD", "ICE01", TOTVAL=590.0, LPURPR=100.0, LPURQU="ถง", LSELLPR=95.0)
    lines, kept = first.splitlines(), W._undo_plan(known, plan, undo, tmp_path).read_text().splitlines()
    assert (kept[0], kept[2], len(kept)) == (lines[0], lines[2], len(lines))
    assert [pair.split("=")[0] for pair in kept[1].split("|")[3].split(";")] == ["TOTVAL", "LSELLPR~"]
    assert (plan.read_text(), undo.read_text()) == (first, log)
    _set(known, "STMAS", "STKCOD", "ICE01", LPURPR=90.0)
    assert W._undo_plan(known, plan, undo, tmp_path) == plan  # 都还是我们写的：用原清单


def test_an_unreadable_master_does_not_stop_the_undo(known, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(W, "_undo_plan", lambda *args: (_ for _ in ()).throw(OSError("locked")))
    monkeypatch.setattr(W, "_run_runner", lambda cmd, action, folder=None: calls.append(cmd[3]) or Path(cmd[6]).write_text("undone=.T.\n") and False)
    (tmp_path / "plan.txt").write_text("")
    (tmp_path / "undo.txt").write_text("")
    assert W._undo_with_runner(known, tmp_path / "plan.txt", tmp_path / "undo.txt", tmp_path) and calls == [str(tmp_path / "plan.txt")]


def test_undoing_twice_takes_nothing_more_away(known, tmp_path, monkeypatch):
    """同一份撤销日志撤第二遍：第一遍撤回的、留给对方的都不再动。"""
    monkeypatch.setattr(W, "_run_runner", _runner)
    rec = W.Recorder(known)
    rec.append("STCRD", {"STKCOD": "ICE01", "POSOPR": "0", "UNITPR": 90.0, "TQUCOD": "ถง", "TFACTOR": 1.0})
    last_price.record(known, BUY_DAY, rec)
    ops = [op for op in rec.ops if op.table == "STMAS"]
    before = _last(known, IN)
    plan, undo = tmp_path / "plan.txt", tmp_path / "undo.txt"
    plan.write_text(W.plan_text(known, ops), encoding="ascii")
    _runner(["", "APPLY", str(known), str(plan), str(undo), "", str(tmp_path / "out.log")], "APPLY")
    for _ in range(2):
        assert W._undo_with_runner(known, plan, undo, tmp_path) and _last(known, IN) == before
    _set(known, "STMAS", "STKCOD", "ICE01", LPURPR=100.0, LPURDAT=dt.date(2026, 4, 1))
    saved = _last(known, IN)
    assert W._undo_with_runner(known, plan, undo, tmp_path) and _last(known, IN) == saved


def test_the_groups_are_the_columns_this_module_writes():
    assert {frozenset(group) for group in W.PRICE_GROUPS} == {frozenset(names) for names in last_price._FIELDS.values()}
