# -*- coding: utf-8 -*-
"""销货（IV / HS，含 POS 日汇总的转账凭证）的记录式写入（``write_sale``，照写全路径 W2，12-04）。

只有记录式写入（记成操作清单 → ``shared_write.commit``，开发回落 = 同一套语义的 Python 执行器）。与旧写法逐字节相同在旧写法删掉之前
已逐场景比过（12-04，W2 分支 b465fd3ab），之后由测试机回归（``scripts/express_regression_types/sales*.py``，旧源码对新源码）守着；
这里核每个场景的关键结果（本单新建的客户 / 物料同单读得到、同一行多次改合成一条、计数器连号），以及取号冲突 / 结存被改 / 独占 /
读回不符时撤回、单据不留下。runner 侧在测试机上验。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import dbf
import pytest

from companion import account_lock, cdx_reindex, dbf_sales as WS, dbf_schema as S, dbf_writer as W, product_master, \
    shared_write as SW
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


def _write(folder: Path, payload):
    return WS.write_sale(payload, folder, allowed_sets=("DATAT",), selected_dir=str(folder))


def _bytes(folder: Path):
    return {path.name: path.read_bytes() for path in sorted(folder.glob("*.DBF"))}


def _written(folder: Path, payload):
    before = _bytes(folder)
    res = _write(folder, payload)
    assert res.ok, res.error
    assert [name for name, data in _bytes(folder).items() if data != before.get(name)], "nothing was written"
    return res


def _service(name, amount, **extra):
    return {"name": name, "code": "", "qty": "1", "unit_price": str(amount), "amount": f"{amount:.2f}", "unit": "",
            "item_mode": "direct_account", **extra}


def _stock(name, qty, amount, code="", **extra):
    return {"name": name, "code": code, "qty": str(qty), "unit_price": str(amount / qty), "amount": f"{amount:.2f}",
            "unit": "ถัง", "item_mode": "stock_sale", **extra}


# ── 各场景的关键结果 ─────────────────────────────────────────────────────────────────────────────────


def test_a_credit_sale_of_services_is_written(acct):
    res = _written(_without_stloc(acct), _sale([_service("ค่าขนส่ง", 100.0), _service("ค่าแรง", 50.0)]))
    [head] = _rows(acct, "ARTRN", DOCNUM=res.docnum)
    assert len(_rows(acct, "STCRD", DOCNUM=res.docnum)) == 2 and head["NXTSEQ"].strip() == "2"


def test_a_cash_sale_and_a_sale_without_lines_are_written(acct):
    _written(_without_stloc(acct), _sale([_service("ค่าขนส่ง", 80.0)], doctype="HS"))
    payload = _sale([_service("ค่าขนส่ง", 80.0)], ref_no="IV-2")
    payload.update(items=[], items_status="none")
    _written(acct, payload)


def test_a_new_customer_created_in_the_same_sale_gives_its_branch_and_balance(acct):
    payload = _sale([_service("ค่าขนส่ง", 120.0)])
    payload["customer"] = {"code": "", "name": "ร้านลูกค้าใหม่", "tax_id": "0999888777666", "prename": "ร้าน",
                           "customer_new": True, "branch": "00002"}
    res = _written(_without_stloc(acct), payload)
    assert res.created_party
    [party] = _rows(acct, "ARMAS", CUSCOD=res.party_code)
    assert party["BALANCE"] == float(payload["total_amount"])  # 赊销加客户余额，并进新档那一行
    [head] = _rows(acct, "ARTRN", DOCNUM=res.docnum)
    assert int(head["ORGNUM"]) == 2  # 单头分店号按同单新建的客户档


def test_a_new_service_item_gives_its_unit_to_the_card_line(acct):
    res = _written(_without_stloc(acct), _sale([_service("ค่าซ่อม", 60.0, remarks=["เลขตัวถัง MR0001"])]))
    [line] = _rows(acct, "STCRD", DOCNUM=res.docnum)
    [item] = _rows(acct, "STMAS", STKCOD=line["STKCOD"].strip())
    assert line["TQUCOD"].strip() == item["QUCOD"].strip()  # 主档单位：同单新建的服务品读得到
    assert len(_rows(acct, "ARTRNRM", DOCNUM=res.docnum)) == 1


def test_two_lines_of_one_item_change_its_master_once_from_the_running_balance(acct):
    res = _written(_without_stloc(acct),
                   _sale([_stock("น้ำแข็งหลอด", 2, 30.0), _stock("น้ำแข็งหลอด", 4, 60.0), _stock("น้ำแข็งก้อน", 1, 10.0)]))
    [ice01] = _rows(acct, "STMAS", STKCOD="ICE01")
    [ice02] = _rows(acct, "STMAS", STKCOD="ICE02")
    assert (ice01["TOTBAL"], ice02["TOTBAL"]) == (-1.0, -1.0)  # 5 − 2 − 4；0 − 1 卖成负
    rows = _rows(acct, "STCRD", DOCNUM=res.docnum)
    assert [row["MREMBAL"] for row in rows[:2]] == [5.0, 3.0]  # 第二行按第一行扣过之后的批次链记


def test_a_same_named_item_that_runs_out_moves_to_the_next_one(acct):
    _append(acct / "STMAS.DBF", [{"STKCOD": "ICE03", "STKDES": "น้ำแข็งหลอด", "STKTYP": "0", "ACCCOD": "ST01",
                                  "QUCOD": "ถง", "MREMBAL": 9.0, "MREMVAL": 90.0, "TOTBAL": 9.0, "TOTVAL": 90.0}])
    res = _written(_without_stloc(acct), _sale([_stock("น้ำแข็งหลอด", 5, 75.0), _stock("น้ำแข็งหลอด", 2, 30.0)]))
    assert [mode["stkcod"] for mode in res.line_modes] == ["ICE01", "ICE03"]


def test_a_new_stock_item_sold_twice_in_one_sale_is_created_once(acct):
    res = _written(_without_stloc(acct), _sale([_stock("น้ำแข็งบด", 3, 45.0), _stock("น้ำแข็งบด", 2, 30.0),
                                                _service("ค่าขนส่ง", 10.0)]))
    codes = {mode["stkcod"] for mode in res.line_modes if mode.get("mode") == "stock_sale"}
    assert len(codes) == 1
    [item] = _rows(acct, "STMAS", STKCOD=codes.pop())
    assert item["TOTBAL"] == -5.0  # 两行都扣在待追加的新品那一行上


def test_stock_lines_with_warehouse_balances_are_written(acct):
    res = _written(acct, _sale([_stock("น้ำแข็งหลอด", 2, 30.0, loccod="01"), _stock("น้ำแข็งบด", 1, 15.0)]))
    new = next(mode["stkcod"] for mode in res.line_modes if mode["stkcod"] != "ICE01")
    assert [row["LOCBAL"] for row in _rows(acct, "STLOC", STKCOD="ICE01")] == [3.0]
    assert [row["LOCBAL"] for row in _rows(acct, "STLOC", STKCOD=new)] == [-1.0]


@pytest.mark.parametrize("number", ("0000007", ""))
def test_a_pos_day_with_transfer_vouchers_leaves_the_journal_book_number_alone(datat, number):
    POS._set_counter(datat, "GL", "00", number)  # 凭证号是自己的日期号：有号、空着都不动（12-23 D-25）
    res = _written(datat, POS._pos_sale())
    assert len(res.notes["pos_vouchers"]) == 2
    assert ("GL", "00", "JV", number, "") in POS._isrun(datat)


# ── 冲突与读回 ─────────────────────────────────────────────────────────────────────────────────────────


def _live(folder: Path, name: str):
    table = dbf.Table(str(folder / f"{name}.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return [dict(zip(table.field_names, record)) for record in table if not dbf.is_deleted(record)]
    finally:
        table.close()


_TABLES = ("ARTRN", "GLJNL", "GLJNLIT", "ISVAT", "STCRD", "STMAS", "ARBAL", "ARMAS", "ISRUN")


def test_express_taking_a_journal_number_meanwhile_does_not_hold_up_the_day(datat, monkeypatch):
    POS._set_counter(datat, "GL", "00", "0000007")
    real = SW.apply

    def express_saved_first(account_dir, ops):
        POS._set_counter(Path(account_dir), "GL", "00", "0000008")  # Express 刚存了一张普通日记账凭证
        return real(account_dir, ops)

    monkeypatch.setattr(SW, "apply", express_saved_first)
    res = _written(datat, POS._pos_sale())
    assert len(res.notes["pos_vouchers"]) == 2
    assert ("GL", "00", "JV", "0000008", "") in POS._isrun(datat)


def _express_sells_one_first(monkeypatch, *, chain: bool):
    """Express 在我们读之后、加锁之前卖掉一件 ICE01：总结存 5 → 4（``chain``：批次链 MREMBAL / MREMVAL 也跟着动，同原生）。"""
    real = SW.apply

    def express_sold_first(account_dir, ops):
        table = dbf.Table(str(Path(account_dir) / "STMAS.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            with table[0] as row:
                row.TOTBAL, row.TOTVAL = 4.0, 40.0
                if chain:
                    row.MREMBAL, row.MREMVAL = 4.0, 40.0
        finally:
            table.close()
        return real(account_dir, ops)

    monkeypatch.setattr(SW, "apply", express_sold_first)


def test_express_changing_the_lot_chain_meanwhile_leaves_nothing_and_waits(acct, monkeypatch):
    """批次链（次序相关）照旧比对后改：Express 同时动了它 → 整单撤回、等账套。"""
    _without_stloc(acct)
    before = {name: _live(acct, name) for name in ("ARTRN", "GLJNL", "GLJNLIT", "ISVAT", "STCRD", "ARBAL")}
    _express_sells_one_first(monkeypatch, chain=True)
    res = _write(acct, _sale([_stock("น้ำแข็งหลอด", 2, 30.0)]))
    assert not res.ok and res.error_code == W.ERR_WAITING_LOCK
    assert {name: _live(acct, name) for name in before} == before
    assert [(r["TOTBAL"], r["TOTVAL"]) for r in _live(acct, "STMAS") if r["STKCOD"].strip() == "ICE01"] == [(4.0, 40.0)]


def test_express_changing_only_the_total_balance_meanwhile_is_added_on_top(acct, monkeypatch):
    """12-04 照写：总结存 TOTBAL / TOTVAL 是纯累加栏，按增量加——Express 同时减的那一件照样算进去，不再整单撤回重写。"""
    _without_stloc(acct)
    _express_sells_one_first(monkeypatch, chain=False)
    res = _write(acct, _sale([_stock("น้ำแข็งหลอด", 2, 30.0)]))
    assert res.ok, res.error
    [ice01] = [r for r in _live(acct, "STMAS") if r["STKCOD"].strip() == "ICE01"]
    assert (ice01["TOTBAL"], ice01["TOTVAL"]) == (2.0, 20.0)   # 5 − 1（Express）− 2（本单，均价 10）


def test_an_exclusive_open_writes_nothing(acct, monkeypatch):
    _without_stloc(acct)
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda account_dir, tables: ["ARTRN"])
    before = _bytes(acct)
    res = _write(acct, _sale([_service("ค่าขนส่ง", 100.0)]))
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
    res = _write(acct, payload)
    assert not res.ok and res.error_code == W.ERR_VERIFY
    assert {name: _live(acct, name) for name in before} == before


def test_a_pos_voucher_readback_mismatch_undoes_the_whole_day(datat, monkeypatch):
    before = {name: _live(datat, name) for name in ("ARTRN", "GLJNL", "GLJNLIT", "ISVAT", "ARBAL", "ISRUN")}

    def wrong(*args, **kwargs):
        raise W._WriteError("POS transfer voucher not written", W.ERR_VERIFY)

    monkeypatch.setattr(WS.pos_journal, "verify", wrong)
    res = _write(datat, POS._pos_sale())
    assert not res.ok and res.error_code == W.ERR_VERIFY
    assert {name: _live(datat, name) for name in before} == before


def test_a_refusal_while_recording_writes_nothing(acct, monkeypatch):
    _without_stloc(acct)
    before = _bytes(acct)

    def missing(*args, **kwargs):
        raise WS.stock_sale.StockItemNotFound("ISACC[ST01] 缺存货/COGS 科目")

    monkeypatch.setattr(WS.stock_sale, "stock_accounts", missing)
    res = _write(acct, _sale([_stock("น้ำแข็งหลอด", 2, 30.0)]))
    assert not res.ok and res.error_code == WS.ERR_STOCK_NOT_FOUND
    assert _bytes(acct) == before


def test_the_master_total_is_an_add_while_the_unit_price_and_lot_chain_stay_compared(acct):
    """STMAS：TOTBAL / TOTVAL 按增量加（带读到的旧值与算好的新值，无并发时字节同以前）；UNITPR（派生）、MREMBAL / MREMVAL（批次链）、
    照旧比对后改；LASUPD 取较晚（12-23）。"""
    from decimal import Decimal

    from companion import stock_sale

    rec = SW.Recorder(acct)
    assert stock_sale.move_stmas(acct, "ICE01", -2, -20, fields={"LASUPD": dt.date(2026, 3, 20)}, rec=rec)
    [add] = [op for op in rec.ops if isinstance(op, SW.Add)]
    [swap] = [op for op in rec.ops if isinstance(op, SW.Swap)]
    assert add.table == "STMAS" and add.deltas == {"TOTBAL": Decimal(-2), "TOTVAL": Decimal(-20)}
    assert add.expect == {"TOTBAL": (5.0, 3.0), "TOTVAL": (50.0, 30.0)}
    [moved] = [op for op in rec.ops if isinstance(op, SW.Latest)]
    assert set(swap.changes) == {"UNITPR", "MREMBAL", "MREMVAL"}
    assert (moved.table, moved.recno, moved.dates) == ("STMAS", add.recno, {"LASUPD": dt.date(2026, 3, 20)})
    assert rec.current("STMAS", add.recno, "TOTBAL", 5.0) == 3.0
    stock_sale.move_stmas(acct, "ICE01", 0, 0, fields={"MLOTNUM": "X"}, rec=rec)   # 增量 0：照样记（字节同以前），合并进同一条
    [merged] = [op for op in rec.ops if isinstance(op, SW.Add)]
    assert merged.deltas == add.deltas and merged.expect == add.expect


def test_a_new_customer_sale_reads_the_customer_master_once_before_writing_and_once_to_check(acct, monkeypatch):
    """整张单同一份大表只读一次（``S.reuse_reads`` 套在写单入口上，写盘时清空，12-10）：以前写前查码、疑似重复、建档查码、常用类型、
    写单各读一遍整张 ARMAS（BIGA 上一张新客户销售读了 17.7 MB）。写盘之后的读回照样从文件重读（看得到刚写的档）。"""
    table = dbf.Table(str(Path(acct) / "ARMAS.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for i in range(3000):   # 放大到超过小表门槛
            table.append({"CUSCOD": f"Z{i:05d}", "CUSNAM": f"cust {i}"})
    finally:
        table.close()
    monkeypatch.setattr(S, "_local_copy", lambda _name: False)
    size = (Path(acct) / "ARMAS.DBF").stat().st_size
    before = S.meter_snapshot()
    payload = _sale([_service("ค่าขนส่ง", 120.0)])
    payload["customer"] = {"code": "", "name": "ร้านลูกค้าใหม่", "tax_id": "0999888777666", "prename": "ร้าน",
                           "customer_new": True}
    res = _written(_without_stloc(acct), payload)
    assert res.created_party
    whole = sum(cell["bytes"] for key, cell in S.meter_since(before).items()
                if key.startswith("ARMAS@") and "#" not in key)
    assert whole <= 2 * size + 64 * 1024, (whole, size)
