# -*- coding: utf-8 -*-
"""载荷 4：按载荷写指定仓库并维护各仓结存 STLOC（合成账套 · 过真写盘器）。

- 行上的 ``loccod`` 优先、表头的是行的默认；库存行写进那个仓，STLOC 照 Express 的记法记：LOCBAL 加减、期桶 QTY{期} /
  VAL{期}（ISPRD 财年期号）、最后进货 / 销货 / 变动日；没有那一行就照真表的样子新建；
- 仓库码不在 ISTAB（TABTYP = 21）里、超宽、不是文字 → 整单不写，回 ERR_LOCATION，不回落主仓；
- 一个 loccod 都没带的载荷（Cowork 的推送）也按实际写入的仓（主仓）维护 STLOC、STLOC 进备份（出入库第一期，10-25）；
  账套没有 STLOC 表时这种单照旧不碰；随单新建的物料补 STLOC 行；
- STLOC 进备份：写到一半失败回滚时 STLOC 一起还原；写完读回不符整单回滚。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import shutil
from decimal import Decimal
from pathlib import Path
from unittest import mock

import dbf
import pytest

import _synth_account
from account_rules_fixture import isinfo
from companion import cdx_reindex
from companion import dbf_sales as WS
from companion import dbf_schema as S
from companion import dbf_writer as W
from companion import stock_location

PURCHASE_ACC, INVENTORY_ACC, COGS_ACC = "51-03-00-00", "11-04-02-00", "51-01-00-00"
VAT_IN_ACC, AP_ACC, AR_ACC, REVENUE_ACC, VAT_OUT_ACC = "11-05-04-01", "21-02-01-00", "11-02-01-00", "41-01-00-00", \
    "11-05-04-02"


@pytest.fixture(autouse=True)
def _no_runner():
    with mock.patch.object(cdx_reindex, "runner_available", lambda: False):
        yield


def _append(path: Path, rows):
    table = dbf.Table(str(path), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for row in rows:
            table.append(row)
    finally:
        table.close()


def _rows(acct: Path, name: str, **match):
    table = dbf.Table(str(acct / f"{name}.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return [{field: row[field] for field in table.field_names} for row in S.live_rows(table)
                if all(str(row[k] or "").strip() == v for k, v in match.items())]
    finally:
        table.close()


@pytest.fixture
def acct(tmp_path):
    acct = _synth_account.build(tmp_path / "70EXP" / "test")
    isinfo(acct, MAINLOC="01")
    _append(acct / "ISTAB.DBF", [{"TABTYP": "21", "TYPCOD": "01", "TYPDES": "คลังสำนักงานใหญ่"},
                                 {"TABTYP": "21", "TYPCOD": "02", "TYPDES": "คลังสาขา"}])
    _append(acct / "STMAS.DBF", [
        {"STKCOD": "ICE01", "STKDES": "น้ำแข็งหลอด", "STKTYP": "0", "ACCCOD": "ST01", "QUCOD": "ถง", "STKCLASS": "A",
         "MREMBAL": 5.0, "MREMVAL": 50.0, "TOTBAL": 5.0, "TOTVAL": 50.0},
        {"STKCOD": "ICE02", "STKDES": "น้ำแข็งก้อน", "STKTYP": "0", "ACCCOD": "ST01", "QUCOD": "ถง", "STKCLASS": "B"},
    ])
    _append(acct / "ISACC.DBF", [{"ACCTYP": "S", "ACCCOD": "ST01", "METHOD": "A", "ACCNUM01": INVENTORY_ACC,
                                  "ACCNUM02": COGS_ACC}])
    # 主仓已有一行：期初 5（Express 自己建的样子）
    _append(acct / "STLOC.DBF", [{"STKCOD": "ICE01", "LOCCOD": "01", "STKCLASS": "A", "LOCBAL": 5.0, "BEGBAL": 5.0,
                                  "BEGVAL": 50.0, "STATUS": "A", "LMOVDAT": dt.date(2025, 12, 1)}])
    return acct


def _item(code, qty, amount, mode, **extra):
    return {"name": code, "code": code, "qty": str(qty), "unit_price": str(amount / qty), "amount": f"{amount:.2f}",
            "unit": "ถัง", "item_mode": mode, **extra}


def _purchase(items, *, docdate="690115", **header):
    base = sum(float(item["amount"]) for item in items)
    vat = round(base * 0.07, 2)
    # 合成账套没有赊购历史：服务品进项税口径照人选过的（service_vat）
    return {"doctype": "RR", "srv_vattyp": "accrual", "account_set": "DATAT", "docdate_be": docdate,
            "vat_period_be": docdate[:4] + "01",
            "ref_no": "PO-1", "supplier": {"code": "S001", "name": "โรงน้ำแข็ง", "tax_id": "", "prename": "",
                                           "supplier_new": False},
            "vat_rate": 7.0, "base_amount": f"{base:.2f}", "vat_amount": f"{vat:.2f}",
            "total_amount": f"{base + vat:.2f}",
            "lines": [{"acc": PURCHASE_ACC, "side": "D", "amount": f"{base:.2f}", "desc": "ซื้อ"},
                      {"acc": VAT_IN_ACC, "side": "D", "amount": f"{vat:.2f}", "desc": "ภาษีซื้อ"},
                      {"acc": AP_ACC, "side": "C", "amount": f"{base + vat:.2f}", "desc": "เจ้าหนี้"}],
            "items": items, "items_status": "ok", "items_account": PURCHASE_ACC, **header}


def _sale(items, *, docdate="690320", **header):
    base = sum(float(item["amount"]) for item in items)
    vat = round(base * 0.07, 2)
    return {"direction": "sales", "doctype": "IV", "account_set": "DATAT", "docdate_be": docdate,
            "vat_period_be": docdate[:4] + "01", "ref_no": "IV-1",
            "customer": {"code": "C001", "name": "ร้านป้าแดง", "tax_id": "", "prename": "", "customer_new": False},
            "vat_rate": 7.0, "base_amount": f"{base:.2f}", "vat_amount": f"{vat:.2f}",
            "total_amount": f"{base + vat:.2f}",
            "lines": [{"acc": AR_ACC, "side": "D", "amount": f"{base + vat:.2f}", "desc": "ลูกหนี้"},
                      {"acc": REVENUE_ACC, "side": "C", "amount": f"{base:.2f}", "desc": "รายได้"},
                      {"acc": VAT_OUT_ACC, "side": "C", "amount": f"{vat:.2f}", "desc": "ภาษีขาย"}],
            "items": items, "items_status": "ok", "items_account": REVENUE_ACC, **header}


def _buy(acct, payload, **kw):
    return W.write_purchase(payload, acct, allowed_sets=("DATAT",), selected_dir=str(acct),
                            make_backup=kw.pop("make_backup", False), **kw)


def _sell(acct, payload, **kw):
    return WS.write_sale(payload, acct, allowed_sets=("DATAT",), selected_dir=str(acct),
                         make_backup=kw.pop("make_backup", False), **kw)


def _state(folder: Path):
    """账套文件的指纹（我方旁路文件不是账：发号水位 ``PEARNLY.DOCNO``、Windows 上写它时加字节锁的空文件 ``PEARNLY.LCK``，不算进来）。"""
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(folder.iterdir())
            if path.is_file() and path.name not in ("PEARNLY.DOCNO", "PEARNLY.LCK")}


def _live(folder: Path):
    """各表还算数的行（字符栏去两头空白）：照写后失败按撤销日志撤回，留下带删除标记的行与用掉的号（同 Express 作废），
    还算数的内容与写前相同（逐字节整表还原是旧写法的整份拷回）。"""
    import dbf as _dbf

    out = {}
    for path in sorted(folder.iterdir()):
        if path.suffix.upper() != ".DBF":
            continue
        table = _dbf.Table(str(path), codepage=S.CODEPAGE)
        table.open(_dbf.READ_ONLY)
        try:
            out[path.name] = [tuple(value.strip() if isinstance(value, str) else value for value in row)
                              for row in table if not _dbf.is_deleted(row)]
        finally:
            table.close()
    return out


def _stloc(acct, code, loc):
    rows = _rows(acct, "STLOC", STKCOD=code, LOCCOD=loc)
    assert len(rows) <= 1
    return rows[0] if rows else None


def _live_state(folder: Path):
    """每张表还算数的行（原始字节）。记录式写入撤回时追加的行打删除标记、改过的写回旧值（同 Express 作废），文件字节不再与写前相同，
    比的是未删行。"""
    out = {}
    for path in sorted(folder.glob("*.DBF")):
        table = dbf.Table(str(path), codepage=S.CODEPAGE)
        table.open(dbf.READ_ONLY)
        try:
            out[path.name] = [bytes(record._data) for record in table if not dbf.is_deleted(record)]
        finally:
            table.close()
    return out


def test_purchase_line_numbers_are_right_aligned_like_native_express(acct):
    """主会话 10-26：进货的 APTRN.NXTSEQ、STCRD.SEQNUM、GLJNLIT.SEQIT 照原生右对齐（S 盘副本 121 本几乎全是右对齐）。"""
    res = _buy(acct, _purchase([_item("ICE01", 2, 20.0, "stock_item"), _item("ICE02", 1, 5.0, "stock_item")]))
    assert res.ok, res.error

    def raw(table, field, key):
        t = dbf.Table(str(acct / f"{table}.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_ONLY)
        try:
            return [str(getattr(rec, field)) for rec in t if str(getattr(rec, key)).strip() == res.docnum]
        finally:
            t.close()

    assert raw("APTRN", "NXTSEQ", "DOCNUM") == ["  2"]
    assert sorted(raw("STCRD", "SEQNUM", "DOCNUM")) == ["  1", "  2"]
    assert all(value == value.strip().rjust(2) for value in raw("GLJNLIT", "SEQIT", "VOUCHER"))


def test_a_purchase_goes_into_the_named_warehouse_and_starts_its_stloc_row(acct):
    res = _buy(acct, _purchase([_item("ICE01", 100, 1000.0, "stock_item")], loccod="02"))
    assert res.ok, res.error
    card = _rows(acct, "STCRD", DOCNUM=res.docnum)
    assert [row["LOCCOD"].strip() for row in card] == ["02"]
    row = _stloc(acct, "ICE01", "02")
    assert row["LOCBAL"] == 100.0 and row["QTY1"] == 100.0 and row["VAL1"] == 1000.0  # 2026-01 = 财年第 1 期
    assert row["LPURDAT"] == dt.date(2026, 1, 15) == row["LMOVDAT"] and row["LSELDAT"] is None
    assert (row["STKCLASS"], row["STATUS"], row["LOCVAL"], row["BEGBAL"]) == ("A", "A", 0.0, 0.0)
    # 主仓那一行一动不动；商品主档的总结存照旧（全仓）
    assert _stloc(acct, "ICE01", "01")["LOCBAL"] == 5.0
    assert _rows(acct, "STMAS", STKCOD="ICE01")[0]["MREMBAL"] == 105.0


def test_a_sale_takes_out_of_the_line_warehouse_and_updates_the_same_row(acct):
    assert _buy(acct, _purchase([_item("ICE01", 100, 1000.0, "stock_item")], loccod="02")).ok
    res = _sell(acct, _sale([_item("ICE01", 30, 900.0, "stock_sale", loccod="02")]))
    assert res.ok, res.error
    assert [row["LOCCOD"].strip() for row in _rows(acct, "STCRD", DOCNUM=res.docnum)] == ["02"]
    row = _stloc(acct, "ICE01", "02")
    cogs = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]["XTRNVAL"]
    assert row["LOCBAL"] == 70.0 and row["QTY3"] == -30.0 and row["VAL3"] == -cogs and cogs > 0
    assert row["QTY1"] == 100.0  # 进货那一期不变
    assert row["LSELDAT"] == dt.date(2026, 3, 20) == row["LMOVDAT"] and row["LPURDAT"] == dt.date(2026, 1, 15)
    assert row["LOCBAL"] == row["BEGBAL"] + sum(row[f"QTY{m}{s}"] for s in ("", "NY") for m in range(1, 13))


def test_line_codes_beat_the_header_and_lines_without_one_take_the_header(acct):
    res = _buy(acct, _purchase([_item("ICE01", 10, 100.0, "stock_item", loccod="01"),
                                _item("ICE02", 4, 80.0, "stock_item")], loccod="02"))
    assert res.ok, res.error
    assert {row["STKCOD"].strip(): row["LOCCOD"].strip() for row in _rows(acct, "STCRD", DOCNUM=res.docnum)} == \
        {"ICE01": "01", "ICE02": "02"}
    assert _stloc(acct, "ICE01", "01")["LOCBAL"] == 15.0  # 期初 5 + 10
    assert _stloc(acct, "ICE01", "01")["LMOVDAT"] == dt.date(2026, 1, 15)
    assert _stloc(acct, "ICE02", "02")["LOCBAL"] == 4.0 and _stloc(acct, "ICE02", "02")["STKCLASS"] == "B"
    assert _stloc(acct, "ICE02", "01") is None


@pytest.mark.parametrize("bad", [{"loccod": "09"}, {"loccod": "12345"}, {"loccod": 2}, {"items_loccod": "09"}])
def test_an_unknown_or_malformed_code_writes_nothing(acct, bad):
    before = _state(acct)
    items = [_item("ICE01", 10, 100.0, "stock_item", **({"loccod": bad.pop("items_loccod")}
                                                       if "items_loccod" in bad else {}))]
    res = _buy(acct, _purchase(items, **bad), make_backup=True)
    assert not res.ok and res.error_code == W.ERR_LOCATION == "ERR_LOCATION"
    assert _state(acct) == before  # 不回落主仓，一个字节都没写
    sale = _sell(acct, _sale([_item("ICE01", 1, 30.0, "stock_sale")], loccod="99"))
    assert not sale.ok and sale.error_code == "ERR_LOCATION"
    assert _state(acct) == before


def test_without_any_code_the_main_warehouse_stloc_row_is_kept_like_express(acct):
    # 出入库第一期（10-25）：Cowork 的推送一个仓库码都不带，原来不碰 STLOC，Express 的各仓结存与 STCRD 对不上
    res = _buy(acct, _purchase([_item("ICE01", 10, 100.0, "stock_item")]))
    assert res.ok, res.error
    sale = _sell(acct, _sale([_item("ICE01", 3, 90.0, "stock_sale")]))
    assert sale.ok, sale.error
    assert {row["LOCCOD"].strip() for row in _rows(acct, "STCRD")} == {"01"}  # 主仓 ISINFO.MAINLOC
    row = _stloc(acct, "ICE01", "01")
    assert row["LOCBAL"] == 12.0 and row["QTY1"] == 10.0 and row["QTY3"] == -3.0  # 期初 5 + 10 − 3
    assert row["LOCBAL"] == row["BEGBAL"] + sum(row[f"QTY{m}{s}"] for s in ("", "NY") for m in range(1, 13))
    assert row["LPURDAT"] == dt.date(2026, 1, 15) and row["LSELDAT"] == dt.date(2026, 3, 20)
    assert _stloc(acct, "ICE01", "02") is None


def test_an_account_set_without_stloc_is_untouched_when_no_code_is_given(acct, monkeypatch):
    (acct / "STLOC.DBF").unlink()
    for extra in acct.glob("STLOC.*"):
        extra.unlink()
    res = _buy(acct, _purchase([_item("ICE01", 10, 100.0, "stock_item")]))
    assert res.ok, res.error
    assert not (acct / "STLOC.DBF").exists()


def test_a_material_created_with_the_document_gets_its_stloc_row(acct):
    item = {"name": "น้ำแข็งบด", "code": "", "qty": "6", "unit_price": "20", "amount": "120.00", "unit": "ถัง",
            "item_mode": "stock_item", "loccod": "02"}
    res = _buy(acct, _purchase([item]))
    assert res.ok, res.error
    card = _rows(acct, "STCRD", DOCNUM=res.docnum)
    assert len(card) == 1 and card[0]["LOCCOD"].strip() == "02"
    code = card[0]["STKCOD"].strip()
    assert code and code not in ("ICE01", "ICE02")  # 随单新建的物料
    row = _stloc(acct, code, "02")
    assert row is not None and row["LOCBAL"] == 6.0 and row["STATUS"] == "A"


def test_a_failure_after_stloc_was_written_restores_it(acct, monkeypatch):
    before = _live_state(acct)

    def boom(*_args, **_kwargs):
        raise W._WriteError("forced", W.ERR_VERIFY)

    monkeypatch.setattr(W, "_verify", boom)
    res = _buy(acct, _purchase([_item("ICE01", 10, 100.0, "stock_item")], loccod="02"), make_backup=True)
    assert not res.ok and res.error_code == W.ERR_VERIFY
    assert _live_state(acct) == before  # STLOC 与整张单一起按撤销日志撤回


def test_a_readback_that_does_not_match_rolls_back(acct, monkeypatch):
    before = _live_state(acct)
    real = stock_location.apply

    def lying(account_dir, moves, **kwargs):
        expected, notes = real(account_dir, moves, **kwargs)
        return {key: {**values, "LOCBAL": values["LOCBAL"] + 1} for key, values in expected.items()}, notes

    monkeypatch.setattr(stock_location, "apply", lying)
    res = _buy(acct, _purchase([_item("ICE01", 10, 100.0, "stock_item")], loccod="02"), make_backup=True)
    assert not res.ok and res.error_code == W.ERR_VERIFY and res.evidence["table"] == "STLOC"
    assert _live_state(acct) == before


def test_a_date_outside_the_fiscal_calendar_keeps_the_balance_and_reports_the_bucket(acct):
    res = _buy(acct, _purchase([_item("ICE01", 10, 100.0, "stock_item")], loccod="02", docdate="710115"))
    assert res.ok, res.error
    row = _stloc(acct, "ICE01", "02")
    assert row["LOCBAL"] == 10.0 and all(row[f"QTY{m}{s}"] == 0 for s in ("", "NY") for m in range(1, 13))
    assert "2028-01-15" in res.notes["stloc_bucket_not_written"]


def test_non_stock_lines_take_the_code_but_never_touch_stloc(acct):
    stloc = (acct / "STLOC.DBF").read_bytes()
    items = [{"name": "ค่าขนส่ง", "qty": "1", "unit_price": "50", "amount": "50.00", "item_mode": "direct_account",
              "loccod": "02"}]
    res = _buy(acct, _purchase(items))
    assert res.ok, res.error
    assert [row["LOCCOD"].strip() for row in _rows(acct, "STCRD", DOCNUM=res.docnum)] == ["02"]
    assert (acct / "STLOC.DBF").read_bytes() == stloc


def test_the_plan_reads_only_the_warehouse_segment(acct):
    assert stock_location.warehouses(acct) == {"01": "คลังสำนักงานใหญ่", "02": "คลังสาขา"}
    assert stock_location.plan(acct, {"items": [{}]}) == [None]  # 没带仓库码：有 STLOC 就按主仓记
    assert stock_location.plan(acct, {"loccod": "", "items": [{"loccod": None}, {}]}) == [None, None]
    assert stock_location.plan(acct, {"loccod": "02", "items": [{"loccod": " 01 "}, {}]}) == ["01", "02"]
    with pytest.raises(stock_location.LocationError):
        stock_location.plan(acct, {"items": [{"loccod": "ลต"}]})  # 单位码段（TABTYP 20）的码不是仓库
    shutil.copy(acct / "STLOC.DBF", acct / "keep.DBF")
    (acct / "STLOC.DBF").unlink()
    with pytest.raises(stock_location.LocationError):
        stock_location.plan(acct, {"loccod": "02"})
    assert stock_location.plan(acct, {"items": [{}]}) is None  # 没有 STLOC、也没带仓库码：不维护


def _express_saves_meanwhile(acct, monkeypatch, *, loccod, qty, with_detail):
    """读回之前插一笔「Express 在我们放锁后存了同一件品」：卖出 ``qty``（有明细 = 追加一条 STCRD 销货行），再改 STLOC 结存。"""
    real = stock_location.verify

    def express_then_verify(account_dir, expected):
        if with_detail:
            _append(acct / "STCRD.DBF", [{"STKCOD": "ICE01", "LOCCOD": loccod, "DOCNUM": "IV9999", "POSOPR": "9",
                                          "TRNQTY": float(qty), "XTRNQTY": float(qty)}])
        table = dbf.Table(str(acct / "STLOC.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            for row in table:
                if str(row["STKCOD"]).strip() == "ICE01" and str(row["LOCCOD"]).strip() == loccod:
                    with row as fields:
                        fields.LOCBAL = fields.LOCBAL - qty
        finally:
            table.close()
        return real(account_dir, expected)

    monkeypatch.setattr(stock_location, "verify", express_then_verify)


def test_express_selling_the_item_after_we_released_the_locks_does_not_fail_the_readback(acct, monkeypatch):
    """主会话 12-04：现值能用「本单写的值 + 别人之后新存的明细」解释（Express 放锁后卖出 1 件）→ 写成；仓 01 是已有行（比对后改）。"""
    _express_saves_meanwhile(acct, monkeypatch, loccod="01", qty=1, with_detail=True)
    res = _buy(acct, _purchase([_item("ICE01", 10, 100.0, "stock_item")], loccod="01"))
    assert res.ok, res.error
    assert _rows(acct, "STLOC", STKCOD="ICE01", LOCCOD="01")[0]["LOCBAL"] == 14.0   # 5 + 10 - 1


def test_a_new_location_row_changed_by_express_right_after_does_not_fail_the_readback(acct, monkeypatch):
    """W4：本单新加的库位行（仓 02 原来没有，追加 + 改链栏 / 盘点日）被 Express 紧接着存同一件品，同样能解释 → 写成。"""
    _express_saves_meanwhile(acct, monkeypatch, loccod="02", qty=2, with_detail=True)
    res = _buy(acct, _purchase([_item("ICE01", 10, 100.0, "stock_item")], loccod="02"))
    assert res.ok, res.error
    assert _rows(acct, "STLOC", STKCOD="ICE01", LOCCOD="02")[0]["LOCBAL"] == 8.0


def test_a_balance_that_changed_without_anyones_detail_still_fails_the_readback(acct, monkeypatch):
    """现值解释不了（结存变了却没有任何别人的新明细）→ 照样判读回失败、整单撤回。"""
    monkeypatch.setattr(stock_location.explained_by_others, "__defaults__", (0.0, None))   # 不等 2 秒
    _express_saves_meanwhile(acct, monkeypatch, loccod="01", qty=1, with_detail=False)
    before = _live_state(acct)
    res = _buy(acct, _purchase([_item("ICE01", 10, 100.0, "stock_item")], loccod="01"))
    assert not res.ok and res.error_code == W.ERR_VERIFY
    after = _live_state(acct)
    assert {k: v for k, v in after.items() if k != "STLOC.DBF"} == {k: v for k, v in before.items() if k != "STLOC.DBF"}


def test_others_count_an_adjustment_or_count_line_by_its_own_sign(acct, monkeypatch):
    """W4 12-04：Express 同时存的盘点（POSOPR ':'，盘亏 XTRNQTY 为负）、调整（'8'，带正负）按明细自带的正负算，不取绝对值。"""
    from companion import shared_write as SW

    applied = SW.Applied([], since={"STCRD": len(_rows(acct, "STCRD"))})
    _append(acct / "STCRD.DBF", [{"STKCOD": "ICE01", "LOCCOD": "01", "DOCNUM": "TK9", "POSOPR": ":", "XTRNQTY": -3.0},
                                 {"STKCOD": "ICE01", "LOCCOD": "01", "DOCNUM": "JU9", "POSOPR": "8", "XTRNQTY": 2.0},
                                 {"STKCOD": "ICE01", "LOCCOD": "01", "DOCNUM": "IV9", "POSOPR": "9", "XTRNQTY": 1.0}])
    token = SW._verifying.set(applied)
    try:
        assert stock_location.others_after_us(acct, ("ICE01", "01")) == (3, -2)
    finally:
        SW._verifying.reset(token)


def test_express_saving_the_item_before_we_lock_is_added_on_top_not_a_conflict(acct, monkeypatch):
    """12-04 照写（真机 13 次撞在 LOCBAL）：Express 在我们读之后、加锁之前卖掉同仓 1 件、把最后变动日记到更晚——结存与期桶按增量加、
    日期取较晚，不再整单撤回重写；读回按锁内写下的值核（含 Express 那一份）。"""
    from companion import shared_write as SW

    real = SW.apply

    def express_first(account_dir, ops):
        _append(acct / "STCRD.DBF", [{"STKCOD": "ICE01", "LOCCOD": "01", "DOCNUM": "IV9999", "POSOPR": "9",
                                      "TRNQTY": 1.0, "XTRNQTY": 1.0, "DOCDAT": dt.date(2026, 2, 1)}])
        table = dbf.Table(str(acct / "STLOC.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            with table[0] as fields:
                fields.LOCBAL = fields.LOCBAL - 1
                fields.LMOVDAT = dt.date(2026, 2, 1)
        finally:
            table.close()
        return real(account_dir, ops)

    monkeypatch.setattr(SW, "apply", express_first)
    res = _buy(acct, _purchase([_item("ICE01", 10, 100.0, "stock_item")], loccod="01"))
    assert res.ok, res.error
    row = _stloc(acct, "ICE01", "01")
    assert row["LOCBAL"] == 14.0                       # 5 − 1（Express）+ 10（本单）
    assert row["LMOVDAT"] == dt.date(2026, 2, 1)       # 对方的更晚，留着
    assert row["LPURDAT"] == dt.date(2026, 1, 15)      # 本单的进货日（原来是空）


def test_stloc_balances_are_recorded_as_adds_and_dates_as_latest(acct):
    """已有行：LOCBAL 与期桶走按增量加（带读到的旧值与算好的新值）、日期走取较晚，不再是比对后改。"""
    from companion import shared_write as SW

    rec = SW.Recorder(acct)
    moves = [stock_location.Move("ICE01", "01", Decimal(10), Decimal(100), dt.date(2026, 1, 15), stock_location.KIND_PURCHASE)]
    expected, _notes = stock_location.apply(acct, moves, rec=rec)
    ops = [op for op in rec.ops if op.table == "STLOC"]
    assert not any(isinstance(op, SW.Swap) for op in ops)
    [add] = [op for op in ops if isinstance(op, SW.Add)]
    [latest] = [op for op in ops if isinstance(op, SW.Latest)]
    assert add.deltas["LOCBAL"] == 10 and add.expect["LOCBAL"] == (5.0, 15.0)
    assert latest.dates == {"LMOVDAT": dt.date(2026, 1, 15), "LPURDAT": dt.date(2026, 1, 15)}
    assert expected[("ICE01", "01")]["LOCBAL"] == 15.0


def test_a_second_pass_in_the_same_document_joins_the_row_it_is_about_to_create(acct):
    """一件货在各仓结存表里一行都没有、主档却有结存（很早以前的 CC 留下的）：同一张单里记两次（作废先退数量、后面旧行重算
    再记货值）只新建一行主仓行，本单之前的主档结存只补一次。以前第二次看不到第一次要建的行，补出两条、结存翻倍。"""
    from companion import shared_write as SW
    from test_dbf_stock import _set_row

    table = dbf.Table(str(acct / "STLOC.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for row in table:
            if str(row.STKCOD).strip() == "ICE01":
                dbf.delete(row)
    finally:
        table.close()
    _set_row(acct, "STMAS", "STKCOD", "ICE01", TOTBAL=7.0)
    rec = SW.Recorder(acct)
    day = dt.date(2026, 1, 15)
    stock_location.apply(acct, [stock_location.Move("ICE01", "01", Decimal(-2), Decimal(-20), day, stock_location.KIND_VOID)], rec=rec)
    stock_location.apply(acct, [stock_location.Move("ICE01", "01", Decimal(0), Decimal(5), day, stock_location.KIND_VOID)], rec=rec)
    new = [op for op in rec.ops if op.table == "STLOC" and isinstance(op, SW.Append)]
    assert len(new) == 1
    assert new[0].values["LOCBAL"] == 7.0      # 主档此刻的结存（各写路先改主档、再记各仓）：本单之前 9、本单退 2


def test_the_readback_expects_what_the_runner_wrote_under_the_lock(acct):
    """读回期间：按增量加的栏期望值取 runner 回报的锁内结果（盘上 5 = runner 写下的 5，不是本单按读到的值算的 7）；不在读回期间照旧比。"""
    from companion import shared_write as SW
    from companion import stock_chain

    with pytest.raises(stock_location.LocationVerifyError):
        stock_location.verify(acct, {("ICE01", "01"): {"LOCBAL": 7.0}})
    assert stock_chain.verify(acct, {("ICE01", "01"): {"LOCVAL": 3.0}})
    token = SW._verifying.set(SW.Applied([], reported={("STLOC", 1): {"LOCBAL": 5.0, "LOCVAL": 0.0}}))
    try:
        stock_location.verify(acct, {("ICE01", "01"): {"LOCBAL": 7.0}})
        assert stock_chain.verify(acct, {("ICE01", "01"): {"LOCVAL": 3.0}}) == []
    finally:
        SW._verifying.reset(token)
