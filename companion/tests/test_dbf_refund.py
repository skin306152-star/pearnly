# -*- coding: utf-8 -*-
"""收银退货单 SR 写进 Express（载荷 10，dbf_refund；ERP B3b）。合成账套，先用 CC 自己的现销日汇总写法写一张原单 HS，再退货。

逐字段对照服务器测试账套实录 SR0000001（挂 HS0000039，退 1 个、100 含税，退现金）：ARTRN（RECTYP 5、CNTYP 3、SONUM、IVCAMT、RCVAMT、
CMPLAPP）、STCRD（POSOPR 2、FLAG 2、RETSTK Y、RDOCNUM C(15)「原单号左对齐、行号右对齐到第 15 位」、含税的 UNITPR / TRNVAL、税前的 NETVAL / XSALVAL、
原单那一行的成本）、STMAS / STLOC 回仓、凭证 JNLTYP 03（借退货 1 / 借销项税 2 / 贷现金 3、借存货 8 / 贷成本 9）、ISVAT（RECTYP 5 正数、
REFNUM = SR 单号）、ISRUN SR +1、ARBAL SR 桶、ARMAS.BALANCE 冲减。另覆盖：非现金退款的反向转账凭证、部分退后再退、四种拒收与
存货认不出时一行不写、读回不符整单回滚、载荷校验与旧版 CC 桌面版拒收；原单第 12 行的 RDOCNUM 正好 15 位、已退数量认得到；
非库存行（服务、费用）只记金额与总账；同一张退货汇总换电脑 / 重领任务 / 回执丢失后重发只写一张（写前按 SONUM + YOUREF + DOCDAT + NETAMT 判重）。
"""

from __future__ import annotations

import copy
from pathlib import Path
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import dbf
import pytest

from account_rules_fixture import glacc, isinfo, seed
from companion import account_lock, shared_write
from companion import dbf_refund
from companion import dbf_schema as S
from companion import dbf_sales as WS
from companion import fiscal_period
from companion import payload_contract
from test_stock_location import COGS_ACC, INVENTORY_ACC, _no_runner, _rows, _stloc, acct  # noqa: F401
from test_stock_location import _state as _all_files


def _state(folder: Path):
    """账套目录各文件摘要；不含发号水位 ``PEARNLY.DOCNO``（取号读过账套就会更新它，只记盘上已有行的事实，不是写进账套的数据）。"""
    return {name: digest for name, digest in _all_files(folder).items() if name.upper() != "PEARNLY.DOCNO"}

CASH, QR_ACC, REFUND_ACC, REVENUE, OUTPUT_VAT = "11-01-01-00", "11-02-01-01", "41-02-00-00", "41-01-00-00", "11-05-04-02"
SERVICE_ACC = "41-03-00-00"  # Express 服务类物料（编码就是科目，ERP 前台按行带 account）
CUSTOMER = "เงินสด"


_TAGGED = {("ARTRN", "DOCNUM"), ("STCRD", "DOCNUM"), ("STCRD", "STKCOD"), ("ARMAS", "CUSCOD")}  # 真账套有的标签（SONUM、RDOCNUM 没有）


def _fake_index(account_dir, table, field, values, *, deleted=False, **_kw):
    """模拟 Express 的 CDX 标签（都带 FOR .NOT.DELETED()）：有标签的字段按值找未删行的行号；要连软删行一起看、或没有标签 → None（整表读）。"""
    if deleted or (table.upper(), field.upper()) not in _TAGGED:
        return None
    t = dbf.Table(str(Path(account_dir) / f"{table}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        out = {str(v): [] for v in values}
        for r in t:
            if dbf.is_deleted(r):
                continue
            key = str(r[field] or "").rstrip()
            if key in out:
                out[key].append(dbf.recno(r) + 1)
        return out
    finally:
        t.close()


@pytest.fixture(autouse=True, params=["scan", "index"])
def reading(request, monkeypatch):
    """每条用例两种读法各跑一遍（照写第二轮读表提速）：整表读（标准答案）与按索引只读需要的行，结论必须一样。"""
    from companion import cdx_lookup

    if request.param == "index":
        monkeypatch.setattr(cdx_lookup, "find_many", _fake_index)
    return request.param


@pytest.fixture
def book(acct):
    isinfo(acct, MAINLOC="01", ACCNUM00=CASH, ISPERPETUA="Y")
    glacc(acct, (CASH, "เงินสด"), (QR_ACC, "ธนาคาร QR"), (REFUND_ACC, "รับคืน/ลดหนี้"), (REVENUE, "รายได้"),
          (OUTPUT_VAT, "ภาษีขาย"), (SERVICE_ACC, "รายได้ค่าบริการ"))
    seed(acct, "ISRUN", [{"DOCTYP": "HS", "PREFIX": "HS", "DOCNUM": "0000039", "JNLTYP": "03"},
                         {"DOCTYP": "SR", "PREFIX": "SR", "DOCNUM": "0000001", "JNLTYP": "03"},
                         {"DOCTYP": "GL", "DOCCOD": "00", "PREFIX": "JV", "DOCNUM": "", "JNLTYP": ""}])
    seed(acct, "ARMAS", [{"CUSCOD": CUSTOMER, "CUSNAM": CUSTOMER, "BALANCE": 160.5}])
    res = _write(acct, _sale())
    assert res.ok, res.error
    assert res.docnum == "HS691025-001"
    return acct


def _sale(qty=2, total="200.00", base="186.92", vat="13.08"):
    """原单：收银日汇总现销 HS（CC 现有写法，载荷 3 / 4），ICE01 卖 2 个、200 含税。"""
    return {"payload_version": 4, "direction": "sales", "doctype": "HS", "account_set": "DATAT", "docdate_be": "691025",
            "vat_period_be": "691001", "ref_no": "SI2569-000001",
            "customer": {"code": CUSTOMER, "name": CUSTOMER, "tax_id": "", "prename": "", "customer_new": False},
            "vat_rate": 7.0, "base_amount": base, "vat_amount": vat, "total_amount": total,
            "lines": [{"acc": CASH, "side": "D", "amount": total, "desc": CUSTOMER},
                      {"acc": REVENUE, "side": "C", "amount": base, "desc": "รายได้จากการขาย"},
                      {"acc": OUTPUT_VAT, "side": "C", "amount": vat, "desc": "ภาษีขาย"}],
            "items": [{"name": "น้ำแข็งหลอด", "code": "ICE01", "qty": str(qty), "unit_price": "93.46", "amount": base,
                       "unit": "ถัง", "item_mode": "stock_sale", "loccod": "01"}],
            "items_status": "ok", "items_account": REVENUE,
            "pos": {"first": "SI2569-000001", "last": "SI2569-000001", "count": 1, "docnum": "auto", "cash": total,
                    "transfers": []}}


def _refund(qty="1", total="100.00", base="93.46", vat="6.54", *, against="HS691025-001", against_total="200.00",
            code="ICE01", loccod="01", transfers=None, cash=None, **over):
    """退货单（共用写账规则出的载荷 10 的样子）：退 1 个、100 含税，退现金。"""
    transfers = transfers or []
    if cash is None:
        cash = format(Decimal(total) - sum((Decimal(row["amount"]) for row in transfers), Decimal(0)), "f")
    lines = [{"acc": REFUND_ACC, "side": "D", "amount": base, "desc": "ลดหนี้/รับคืน", "role": "refund"}]
    if Decimal(vat) > 0:
        lines.append({"acc": OUTPUT_VAT, "side": "D", "amount": vat, "desc": "ภาษีขาย", "role": "output_vat"})
    lines.append({"acc": CASH, "side": "C", "amount": total, "desc": CUSTOMER, "role": "cash"})
    payload = {"payload_version": 10, "direction": "sales", "doctype": "SR", "account_set": "DATAT",
               "docdate_be": "691026", "vat_period_be": "691001", "ref_no": "SI2569-000009",
               "customer": {"code": CUSTOMER, "name": CUSTOMER, "tax_id": "", "prename": "", "customer_new": False},
               "vat_rate": 7.0 if Decimal(vat) > 0 else 0.0, "base_amount": base, "vat_amount": vat,
               "total_amount": total, "lines": lines,
               "items": [{"name": "น้ำแข็งหลอด", "code": code, "qty": qty, "unit_price": base, "amount": base,
                          "unit": "ถัง", "item_mode": "stock_sale", "loccod": loccod}],
               "items_status": "ok", "items_account": REVENUE,
               "pos": {"first": "SI2569-000009", "last": "SI2569-000009", "count": 1, "docnum": "auto", "cash": cash,
                       "transfers": transfers},
               "refund": {"against": against, "against_total": against_total, "cntyp": 3, "retstk": "Y"}}
    payload.update(over)
    return payload


def _write(acct, payload, **kw):
    return WS.write_sale(payload, acct, allowed_sets=("DATAT",), selected_dir=str(acct),
                         make_backup=kw.pop("make_backup", False), **kw)


def _journal(acct, voucher):
    return sorted((row["SEQIT"].strip(), row["ACCNUM"].strip(), row["TRNTYP"].strip(), Decimal(str(row["AMOUNT"])))
                  for row in _rows(acct, "GLJNLIT", VOUCHER=voucher))


def _sr_bucket(acct):
    field = fiscal_period.resolve_month_field(acct, dt.date(2026, 10, 26), "SR")[0]
    return _rows(acct, "ARBAL", CUSCOD=CUSTOMER)[0][field]


def test_a_cash_refund_writes_every_table_like_the_recorded_sr(book):
    res = _write(book, _refund())
    assert res.ok, res.error
    docnum = res.docnum
    assert docnum == "SR691026-001" and res.party_code == CUSTOMER
    head = _rows(book, "ARTRN", DOCNUM=docnum)
    assert len(head) == 1
    head = head[0]
    assert (head["RECTYP"], head["CNTYP"], head["SONUM"].strip(), head["FLGVAT"]) == ("5", "3", "HS691025-001", "1")
    assert (head["AMOUNT"], head["AFTDISC"], head["TOTAL"], head["NETAMT"]) == (100.0, 100.0, 100.0, 100.0)
    assert (head["NETVAL"], head["VATAMT"], head["RCVAMT"], head["IVCAMT"]) == (93.46, 6.54, 100.0, 200.0)
    assert (head["REMAMT"], head["CSHRCV"]) == (0.0, 0.0)
    assert (head["CMPLAPP"], head["CMPLDAT"], head["DOCSTAT"], head["SRV_VATTYP"]) == ("Y", dt.date(2026, 10, 26), "N", "1")
    assert head["NXTSEQ"].strip() == "1" and head["CUSCOD"].strip() == CUSTOMER and head["YOUREF"].strip() == "SI2569-000009"

    line = _rows(book, "STCRD", DOCNUM=docnum)
    assert len(line) == 1
    line = line[0]
    assert (line["POSOPR"], line["FLAG"], line["RETSTK"]) == ("2", "2", "Y")
    assert line["RDOCNUM"].rstrip() == "HS691025-001  1"  # 原单号补空格到 14 位 + 原单行号（实录「HS0000039     1」）
    assert (line["STKCOD"].strip(), line["LOCCOD"].strip(), line["PEOPLE"].strip()) == ("ICE01", "01", CUSTOMER)
    assert (line["TRNQTY"], line["UNITPR"], line["TRNVAL"]) == (1.0, 100.0, 100.0)  # 含税（照原生 SR）
    assert (line["NETVAL"], line["XSALVAL"]) == (93.46, 93.46)  # 税前
    assert (line["XTRNQTY"], line["XUNITPR"], line["XTRNVAL"]) == (1.0, 10.0, 10.0)  # 原单那一行的成本
    # 期初 5 卖 2 退 1：明细记写前的链（3 / 30）与当前批的指针，退回的成为新的一批（原生 SR0000001：写前 10 / 45、LOT 1 / 4.5）
    assert (line["MREMBAL"], line["MREMVAL"], line["LOTBAL"], line["LOTVAL"]) == (3.0, 30.0, 1.0, 10.0)

    master = _rows(book, "STMAS", STKCOD="ICE01")[0]
    assert (master["MREMBAL"], master["MREMVAL"], master["TOTBAL"], master["TOTVAL"]) == (4.0, 40.0, 4.0, 40.0)
    stloc = _stloc(book, "ICE01", "01")
    assert stloc["LOCBAL"] == 4.0 and stloc["QTY10"] == -1.0 and stloc["VAL10"] == -10.0  # 10 月：卖 −2 / −20、退 +1 / +10
    assert stloc["LMOVDAT"] == dt.date(2026, 10, 26) and stloc["LSELDAT"] == dt.date(2026, 10, 25)

    heads = _rows(book, "GLJNL", VOUCHER=docnum)
    assert len(heads) == 1 and heads[0]["JNLTYP"] == "03" and heads[0]["DESCRP"].strip() == f"ลดหนี้/รับคืน {CUSTOMER}"
    assert _journal(book, docnum) == sorted([
        ("1", REFUND_ACC, "0", Decimal("93.46")), ("2", OUTPUT_VAT, "0", Decimal("6.54")), ("3", CASH, "1", Decimal("100.00")),
        ("8", INVENTORY_ACC, "0", Decimal("10.00")), ("9", COGS_ACC, "1", Decimal("10.00"))])

    vat = _rows(book, "ISVAT", DOCNUM=docnum)
    assert len(vat) == 1
    vat = vat[0]
    assert (vat["VATREC"], vat["RECTYP"], vat["AMT01"], vat["VAT01"]) == ("S", "5", 93.46, 6.54)
    assert vat["REFNUM"].strip() == docnum and vat["DESCRP"].strip() == CUSTOMER and vat["DOCSTAT"] == "N"
    assert vat["VATPRD"] == dt.date(2026, 10, 1)

    assert _rows(book, "ISRUN", PREFIX="SR")[0]["DOCNUM"].strip() == "0000001"  # 日期号是自己的号，不动下一个号（12-23 D-25）
    assert _sr_bucket(book) == 100.0
    assert _rows(book, "ARMAS", CUSCOD=CUSTOMER)[0]["BALANCE"] == 60.5  # 实录：160.5 → 60.5
    assert [mode["mode"] for mode in res.line_modes] == ["stock_sale"]


def test_a_refund_adds_to_the_total_on_hand_not_the_lot_chain(book):
    """总结存 TOTBAL 与批次链 MREMBAL 不等时（S 盘 18% 的品），退货回仓加在总结存上，UNITPR 随之重算（11-07 照原生）。"""
    table = dbf.Table(str(book / "STMAS.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for row in table:
            if row["STKCOD"].strip() == "ICE01":
                with row as rec:
                    rec["TOTBAL"], rec["TOTVAL"] = 43.0, 430.0  # 批次链仍是 3 / 30
    finally:
        table.close()
    res = _write(book, _refund())
    assert res.ok, res.error
    master = _rows(book, "STMAS", STKCOD="ICE01")[0]
    assert (master["TOTBAL"], master["TOTVAL"], master["UNITPR"]) == (44.0, 440.0, 10.0)  # 旧写法：TOTBAL = 3 + 1 = 4
    assert (master["MREMBAL"], master["MREMVAL"]) == (4.0, 40.0)


def test_a_non_cash_refund_writes_a_reversed_transfer_voucher(book):
    res = _write(book, _refund(transfers=[{"acc": QR_ACC, "amount": "60.00", "label": "พร้อมเพย์"}]))
    assert res.ok, res.error
    vouchers = res.notes["pos_vouchers"]
    assert vouchers == ["JV691026-001"]
    assert _journal(book, vouchers[0]) == [("1", CASH, "0", Decimal("60.00")), ("2", QR_ACC, "1", Decimal("60.00"))]
    assert _rows(book, "GLJNL", VOUCHER=vouchers[0])[0]["JNLTYP"] == "00"


def test_a_second_refund_counts_what_was_already_returned(book):
    assert _write(book, _refund()).ok
    second = _write(book, _refund(ref_no="SI2569-000010"))  # 另一张退货汇总（票号区间不同）
    assert second.ok and not second.skipped, second.error
    assert second.docnum == "SR691026-002"
    assert _rows(book, "STCRD", DOCNUM=second.docnum)[0]["RDOCNUM"].rstrip() == "HS691025-001  1"
    before = _state(book)
    third = _write(book, _refund(ref_no="SI2569-000011"))  # 原单卖 2、已退 2
    assert not third.ok and third.error_code == dbf_refund.ERR_EXCEEDS
    assert _state(book) == before


@pytest.mark.parametrize("payload, code", [
    (_refund(against="HS691025-009"), "REFUND_ORIGINAL_NOT_FOUND"),
    (_refund(against_total="210.00"), "REFUND_ORIGINAL_CHANGED"),
    (_refund(code="ICE02"), "REFUND_LINE_NOT_FOUND"),
    (_refund(loccod="02"), "REFUND_LINE_NOT_FOUND"),  # 原单是 01 仓卖的
    (_refund(qty="3", total="300.00", base="280.37", vat="19.63"), "REFUND_EXCEEDS_ORIGINAL"),
    (_refund(code="NOPE"), "STOCK_ITEM_NOT_FOUND"),
])
def test_what_cannot_be_returned_writes_nothing(book, payload, code):
    before = _state(book)
    res = _write(book, payload, make_backup=True)
    assert not res.ok and res.error_code == code, res.error
    assert _state(book) == before


def test_a_voided_original_is_not_found(book):
    t = dbf.Table(str(book / "ARTRN.DBF"), codepage="cp874")
    t.open(dbf.READ_WRITE)
    try:
        for row in t:
            if (row["DOCNUM"] or "").strip() == "HS691025-001":
                with row as rec:
                    rec["DOCSTAT"] = "C"
    finally:
        t.close()
    res = _write(book, _refund())
    assert not res.ok and res.error_code == "REFUND_ORIGINAL_NOT_FOUND"


def test_a_failed_readback_rolls_everything_back(book):
    before = _live(book)
    with mock.patch.object(dbf_refund, "_verify", side_effect=dbf_refund._WriteError("boom", "READBACK_VERIFY_FAILED")):
        res = _write(book, _refund(transfers=[{"acc": QR_ACC, "amount": "60.00", "label": "พร้อมเพย์"}]),
                     make_backup=True)
    assert not res.ok and res.error_code == "READBACK_VERIFY_FAILED"
    # 记录式写入按撤销日志撤回：追加的行留着删除标记（同 Express 作废留痕），改过的值写回；还算数的行与写前一样
    assert _live(book) == before


def test_a_readback_whose_undo_did_not_finish_goes_to_a_person(book):
    """读回不符而撤销日志没撤干净：报 WRITE_UNDO_INCOMPLETE（不再自动重试，转人工核对这张单），同收款。"""
    with mock.patch.object(dbf_refund, "_verify", side_effect=dbf_refund._WriteError("boom", "READBACK_VERIFY_FAILED")), \
            mock.patch.object(shared_write.Applied, "rollback", lambda self: False):
        res = _write(book, _refund())
    assert not res.ok and res.error_code == "WRITE_UNDO_INCOMPLETE"


@pytest.mark.parametrize("undone,code", [(True, "ACCOUNT_BUSY_LOCKED"), (False, "WRITE_UNDO_INCOMPLETE")])
def test_a_customer_code_created_meanwhile_waits_unless_the_undo_did_not_finish(book, undone, code):
    """读回发现同一刻 Express 也建了这个客户码：撤干净按「等账套」稍后再写；没撤干净转人工（重试会把半张认成已写）。"""
    from companion import master_create

    taken = master_create.CodeTakenMeanwhile("ARMAS", CUSTOMER, [1, 2])
    with mock.patch.object(dbf_refund, "_verify", side_effect=taken), \
            mock.patch.object(shared_write.Applied, "rollback", lambda self: undone):
        res = _write(book, _refund())
    assert not res.ok and res.error_code == code


def test_a_copied_row_keeps_only_fields_the_runner_can_write(tmp_path):
    """跨年复制客户档：备注类栏（M）runner 写不了，跳过，其余照抄。"""
    table = dbf.Table(str(tmp_path / "ARMAS.DBF"), "CUSCOD C(10); BALANCE N(14,2); TAXRAT N(5,2); NOTE M",
                      codepage=S.CODEPAGE, dbf_type=S.DBF_TYPE)
    table.open(dbf.READ_WRITE)
    table.close()
    row = {"CUSCOD": "C1", "BALANCE": 0.0, "TAXRAT": None, "NOTE": "long text", "GONE": "x"}
    # 原档空白的数字栏（TAXRAT）不传：runner 追加的新行本来全空白，传 None 会被写成 0.00（真 runner 回归 12-04）
    assert dbf_refund._encodable(tmp_path, "ARMAS", row) == {"CUSCOD": "C1", "BALANCE": 0.0}


def test_a_copied_customer_keeps_a_blank_numeric_field_blank_byte_for_byte(tmp_path):
    """跨年复制客户档：原年度那条客户档的空白数字栏（ARMAS.TAXRAT 这类）不交给 runner，新年度追加的那行这一栏仍是全空白，与旧写法
    逐字节一致（真 runner 回归 12-04：传了空值被写成「0.00」）。"""
    from companion import shared_write as W

    table = dbf.Table(str(tmp_path / "ARMAS.DBF"), "CUSCOD C(10); BALANCE N(14,2); TAXRAT N(5,2)", codepage=S.CODEPAGE,
                      dbf_type=S.DBF_TYPE)
    table.open(dbf.READ_WRITE)
    table.close()
    source = {"CUSCOD": "NEWC", "BALANCE": -107.0, "TAXRAT": None}
    plan = W.plan_text(tmp_path, [W.Append("ARMAS", dbf_refund._encodable(tmp_path, "ARMAS", source), native=False)])
    fields = dict(part.split("=") for part in plan.splitlines()[0].split("|")[2].split(";"))
    assert set(fields) == {"CUSCOD", "BALANCE"}
    W.apply_with_dbf(tmp_path, [W.Append("ARMAS", dbf_refund._encodable(tmp_path, "ARMAS", source), native=False)])
    raw = (tmp_path / "ARMAS.DBF").read_bytes()
    header, length = int.from_bytes(raw[8:10], "little"), int.from_bytes(raw[10:12], "little")
    assert raw[header + 1 + 10 + 14: header + 1 + 10 + 14 + 5] == b"     "


def _live(folder: Path):
    return {path.stem: _rows(folder, path.stem) for path in sorted(folder.iterdir())
            if path.is_file() and path.suffix.upper() == ".DBF"}


def test_an_exclusive_open_touches_nothing_and_waits(book):
    """Express 重算 / 期末 / 重建索引独占着账套：一个字节不动，按「等账套」稍后再写；只是共享打开（单据窗口开着）照写。"""
    before = _state(book)
    with mock.patch.object(account_lock, "exclusive_tables", lambda account_dir, tables: ["ARTRN"]):
        res = _write(book, _refund())
    assert not res.ok and res.error_code == "ACCOUNT_BUSY_LOCKED"
    assert _state(book) == before


def test_express_taking_a_number_meanwhile_does_not_hold_up_the_refund(book):
    """记下之后、写进去之前 Express 刚存了一张（SR 计数走了一位）：我们用的是日期号、不碰计数，照写，Express 的计数留着。"""
    real = shared_write.apply

    def bumped(account_dir, ops):
        table = dbf.Table(str(Path(account_dir) / "ISRUN.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            for row in S.live_rows(table):
                if str(row["PREFIX"]).strip() == "SR":
                    with row as fields:
                        fields["DOCNUM"] = "0000002"
        finally:
            table.close()
        return real(account_dir, ops)

    with mock.patch.object(shared_write, "apply", bumped):
        res = _write(book, _refund())
    assert res.ok, res.error
    assert _rows(book, "ISRUN", PREFIX="SR")[0]["DOCNUM"].strip() == "0000002"


def test_the_refund_is_one_commit_and_never_backs_up_or_rebuilds_indexes(book):
    """照写（12-03）：整张退货单（单头、明细、结存、销项税、凭证、退款转账凭证、月桶、客户余额、各仓、行说明）一次交 runner，
    不整表备份、不重建索引。"""
    from companion import cdx_reindex

    calls = []
    real = shared_write.apply

    def counted(account_dir, ops):
        calls.append(shared_write.tables(ops))
        return real(account_dir, ops)

    # 整表重建 / 备份的函数已删（机器闸零容忍拦回来），这里只核「一次 commit」
    assert not hasattr(cdx_reindex, "reindex")
    with mock.patch.object(shared_write, "apply", counted):
        res = _write(book, _refund(transfers=[{"acc": QR_ACC, "amount": "60.00", "label": "พร้อมเพย์"}]))
    assert res.ok, res.error
    assert len(calls) == 1
    assert {"ARTRN", "STCRD", "STMAS", "GLJNL", "GLJNLIT", "ARBAL", "ARMAS"} <= set(calls[0])
    assert "ISRUN" not in calls[0]


@pytest.mark.parametrize("change", [
    lambda p: p.pop("refund"),                                       # SR 只在带 refund 块时认
    lambda p: p.update(doctype="HS"),                                # refund 块必须是 SR
    lambda p: p["refund"].update(against="IV691025-001"),            # 原单必须是现销 HS
    lambda p: p["refund"].update(against="HS691025-0001"),           # 超过 12 字节
    lambda p: p["refund"].update(against_total="0"),
    lambda p: p["refund"].update(cntyp=2),                           # 只支持退现金
    lambda p: p["refund"].update(retstk="N"),                        # 只支持货回仓
    lambda p: p.pop("pos"),
    lambda p: p["items"][0].pop("code"),                             # 明细必须带存货码
    lambda p: p["items"][0].update(item_mode="stock_item"),          # 行模式认不出（进货的库存行）
    lambda p: p["items"][0].update(qty="0"),
    lambda p: p["lines"][0].update(acc=""),
    lambda p: p["lines"].insert(0, {"acc": SERVICE_ACC, "side": "D", "amount": "1.00", "role": "refund"}),  # 借方合计 ≠ 税前
    lambda p: p.update(items_status="empty"),
    lambda p: p["lines"].reverse(),                                  # 分录角色顺序
    lambda p: p["lines"][0].update(amount="90.00", side="D"),
    lambda p: p["pos"].update(cash="-10.00", transfers=[{"acc": QR_ACC, "amount": "110.00", "label": "QR"}]),
])
def test_a_malformed_refund_is_refused_before_touching_the_account_set(book, change):
    payload = _refund()
    change(payload)
    before = _state(book)
    res = _write(book, payload)
    assert not res.ok and res.error_code == "PAYLOAD_INVALID", res.error
    assert _state(book) == before


def test_payload_ten_is_supported_and_older_cc_desktops_refuse_it():
    assert payload_contract.check_payload_version(_refund()) is None
    older = frozenset(range(1, 10))
    with mock.patch.object(payload_contract, "SUPPORTED_PAYLOAD_VERSIONS", older):
        assert payload_contract.check_payload_version(_refund()) == payload_contract.ERR_PAYLOAD_VERSION


def test_refusals_need_a_person_and_ordinary_sales_never_reach_the_refund_writer(book):
    from companion import worker

    for code in dbf_refund.REFUSALS:
        assert worker._outcome_for(code) == "needs_review"
    with mock.patch.object(dbf_refund, "write_refund", side_effect=AssertionError("not a refund")):
        res = _write(book, _sale(qty=1, total="100.00", base="93.46", vat="6.54"))
    assert res.ok, res.error
    assert res.docnum.startswith("HS")


def test_the_original_line_number_is_right_aligned_to_fifteen_like_native_express():
    """RDOCNUM C(15)：原单号左对齐、原单行号右对齐到第 15 位（10-26 测试机 S 盘副本 1039 本账套读到的原生写法；
    验收：原来「补到 14 位再接行号」从第 10 行起多出一位）。"""
    assert dbf_refund.rdocnum("HS0000039", 1) == "HS0000039     1"   # 实录 SR0000001
    assert dbf_refund.rdocnum("IV5801890", 12) == "IV5801890    12"  # S 盘副本原生 SR
    assert dbf_refund.rdocnum("RR2016055", 100) == "RR2016055   100"
    assert dbf_refund.rdocnum("HS691025-001", 10) == "HS691025-001 10"
    assert dbf_refund.rdocnum("HS691025-001", 100) == "HS691025-001100"
    assert all(len(dbf_refund.rdocnum(doc, seq)) == 15 for doc in ("HS0000039", "HS691025-001") for seq in (1, 9, 10, 99, 100))


def _origin(seq, stkcod="ICE01"):
    return dbf_refund._Origin(str(seq), stkcod, "01", Decimal(10), Decimal(100), Decimal(10))


def test_earlier_returns_are_counted_per_original_line_from_ten_and_up(book):
    """以前的退货单按原单行号累计已退数量：第 10、100 行照样认；别的单号以它开头的不算。"""
    seed(book, "STCRD", [{"DOCNUM": "SR0000005", "SEQNUM": "1", "POSOPR": "2", "XTRNQTY": 1.0, "STKCOD": "ICE01",
                          "RDOCNUM": dbf_refund.rdocnum("HS0000039", 12)},
                         {"DOCNUM": "SR0000005", "SEQNUM": "2", "POSOPR": "2", "XTRNQTY": 2.0, "STKCOD": "ICE01",
                          "RDOCNUM": dbf_refund.rdocnum("HS0000039", 100)},
                         {"DOCNUM": "SR0000006", "SEQNUM": "1", "POSOPR": "2", "XTRNQTY": 4.0, "STKCOD": "ICE01",
                          "RDOCNUM": dbf_refund.rdocnum("HS0000039", 12)},
                         {"DOCNUM": "SR0000007", "SEQNUM": "1", "POSOPR": "2", "XTRNQTY": 9.0, "STKCOD": "ICE01",
                          "RDOCNUM": dbf_refund.rdocnum("HS00000391", 2)}])
    origins = [_origin(seq) for seq in (1, 2, 12, 100)]
    assert dbf_refund._returned(book, "HS0000039", origins) == {"12": Decimal("5"), "100": Decimal("2")}


def test_a_longer_original_number_is_not_read_as_a_line_of_a_shorter_one(book):
    """验收 10-26：单号长短不一时不按前缀认。14 位单号第 1 行「HS000003912345」+「1」与 13 位单号第 51 行拼出来一样，
    只认原单真有的行号、物料码也对得上的。"""
    seed(book, "STCRD", [{"DOCNUM": "SR0000008", "SEQNUM": "1", "POSOPR": "2", "XTRNQTY": 3.0, "STKCOD": "ICE02",
                          "RDOCNUM": dbf_refund.rdocnum("HS000003912345", 1)},
                         {"DOCNUM": "SR0000009", "SEQNUM": "1", "POSOPR": "2", "XTRNQTY": 7.0, "STKCOD": "ICE01",
                          "RDOCNUM": dbf_refund.rdocnum("HS00000391234", 5)}])
    assert dbf_refund.rdocnum("HS000003912345", 1) == dbf_refund.rdocnum("HS00000391234", 51)
    assert dbf_refund._returned(book, "HS00000391234", [_origin(5), _origin(51)]) == {"5": Decimal("7")}
    assert dbf_refund._returned(book, "HS00000391234", [_origin(5)]) == {"5": Decimal("7")}  # 原单没有第 51 行


def test_the_exempt_part_of_a_refund_goes_into_amtrat0(book):
    """实录第 10 条（Express 原生写法）：混有免税商品的退货单，销项税记录 AMT01 只记应税部分、免税部分记 AMTRAT0，照载荷 ``vat_fields``。"""
    res = _write(book, _refund(vat_fields={"AMT01": "60.00", "AMTRAT0": "33.46"}))
    assert res.ok, res.error
    vat = _rows(book, "ISVAT", DOCNUM=res.docnum)[0]
    assert (Decimal(str(vat["AMT01"])), Decimal(str(vat["AMTRAT0"])), Decimal(str(vat["VAT01"]))) == (
        Decimal("60.00"), Decimal("33.46"), Decimal("6.54"))


def _mixed_sale(*, exempt_only=False):
    """登记户的现销日汇总混有免税商品（实录第 10 条，原生 HH2200117 的口径）：ICE01 应税 100 + ICE02 免税 50，含税 157；
    ``exempt_only``：整张都是免税的 ICE02 50（AMT01 0、AMTRAT0 全额）。"""
    ice = {"name": "น้ำแข็งก้อน", "code": "ICE02", "qty": "1", "unit_price": "50.00", "amount": "50.00", "unit": "ถัง",
           "item_mode": "stock_sale", "loccod": "01", "vat_exempt": True}
    if exempt_only:
        sale = _sale_of([ice], ref_no="SI2569-000003", total="50.00", base="50.00", vat="0.00")
        sale.update(payload_version=9, vat_rate=0.0, vat_fields={"AMT01": "0.00", "AMTRAT0": "50.00"})
        sale["lines"] = [line for line in sale["lines"] if line["acc"] != OUTPUT_VAT]
        return sale
    taxable = {"name": "น้ำแข็งหลอด", "code": "ICE01", "qty": "1", "unit_price": "100.00", "amount": "100.00", "unit": "ถัง",
               "item_mode": "stock_sale", "loccod": "01"}
    sale = _sale_of([taxable, ice], ref_no="SI2569-000002", total="157.00", base="150.00", vat="7.00")
    sale.update(payload_version=9, vat_fields={"AMT01": "100.00", "AMTRAT0": "50.00"})
    return sale


def test_a_mixed_sale_and_its_refund_write_exempt_lines_like_native_express(book):
    """实录第 10 条（S 盘副本 6412NLT 的 HH2200117）：免税行 STCRD.VATCOD '0'、NETVAL = TRNVAL，应税行 VATCOD 空；ARTRN.AMTRAT0 与
    ISVAT.AMTRAT0 记免税金额、ISVAT.AMT01 只记应税部分。退货单 SR 同一口径。"""
    sale = _write(book, _mixed_sale())
    assert sale.ok, sale.error
    lines = {row["STKCOD"].strip(): row for row in _rows(book, "STCRD", DOCNUM=sale.docnum)}
    assert (lines["ICE01"]["VATCOD"].strip(), lines["ICE02"]["VATCOD"].strip()) == ("", "0")
    assert lines["ICE02"]["NETVAL"] == lines["ICE02"]["TRNVAL"]
    # 现销价含税（FLGVAT 1）：明细 UNITPR / TRNVAL 记含税、NETVAL 记税前，同原生（S 盘副本 HS 32 万行 98%；10-26 试点窗口发现）
    assert [tuple(Decimal(str(lines[code][field])) for field in ("UNITPR", "TRNVAL", "NETVAL")) for code in ("ICE01", "ICE02")] == [
        (Decimal("107"), Decimal("107"), Decimal("100")), (Decimal("50"), Decimal("50"), Decimal("50"))]
    assert Decimal(str(_rows(book, "ARTRN", DOCNUM=sale.docnum)[0]["AMTRAT0"])) == Decimal("50")
    vat = _rows(book, "ISVAT", DOCNUM=sale.docnum)[0]
    assert (Decimal(str(vat["AMT01"])), Decimal(str(vat["AMTRAT0"])), Decimal(str(vat["VAT01"]))) == (
        Decimal("100"), Decimal("50"), Decimal("7"))
    refund = _refund(total="157.00", base="150.00", vat="7.00", against=sale.docnum, against_total="157.00",
                     vat_fields={"AMT01": "100.00", "AMTRAT0": "50.00"})
    refund["items"] = [{**item, "unit_price": item["amount"]} for item in _mixed_sale()["items"]]
    res = _write(book, refund)
    assert res.ok, res.error
    returned = {row["STKCOD"].strip(): row for row in _rows(book, "STCRD", DOCNUM=res.docnum)}
    assert (returned["ICE01"]["VATCOD"].strip(), returned["ICE02"]["VATCOD"].strip()) == ("", "0")
    assert (Decimal(str(returned["ICE01"]["TRNVAL"])), Decimal(str(returned["ICE02"]["TRNVAL"]))) == (Decimal("107"), Decimal("50"))
    assert Decimal(str(_rows(book, "ARTRN", DOCNUM=res.docnum)[0]["AMTRAT0"])) == Decimal("50")


def test_a_fully_exempt_sale_still_writes_its_output_vat_record(book):
    """实录第 10 条（整张免税的 SR002100392）：登记户整张都是免税商品，照样写销项税记录：AMT01 0、AMTRAT0 全额、税额 0。"""
    res = _write(book, _mixed_sale(exempt_only=True))
    assert res.ok, res.error
    vat = _rows(book, "ISVAT", DOCNUM=res.docnum)
    assert [(Decimal(str(row["AMT01"])), Decimal(str(row["AMTRAT0"])), Decimal(str(row["VAT01"]))) for row in vat] == [
        (Decimal("0"), Decimal("50"), Decimal("0"))]
    assert _rows(book, "STCRD", DOCNUM=res.docnum)[0]["VATCOD"].strip() == "0"


def test_an_exempt_line_takes_no_share_of_the_vat_in_its_gross_amount():
    """实验栈实测 10-26：应税 100 + 免税 50 退货、含税 157，原来按税前额占比摊成 104.67 / 52.33；免税行含税额就是税前额。"""
    taxable = {"amount": "100.00"}
    exempt = {"amount": "50.00", "vat_exempt": True}
    assert dbf_refund._gross([taxable, exempt], Decimal("157.00")) == [Decimal("107.00"), Decimal("50.00")]
    assert dbf_refund._gross([exempt, taxable, {"amount": "50.00"}], Decimal("210.50")) == [
        Decimal("50.00"), Decimal("107.00"), Decimal("53.50")]
    assert dbf_refund._gross([{**exempt}, {**exempt, "amount": "30.00"}], Decimal("80.00")) == [Decimal("50.00"), Decimal("30.00")]
    assert dbf_refund._gross([taxable], Decimal("107.00")) == [Decimal("107.00")]


def test_an_express_refund_against_an_old_cc_summary_is_counted_with_the_left_aligned_line(book):
    """验收 10-26 B3b 实录点 ①：Express 拼 RDOCNUM 是「原单号 C(12) + 原单 SEQNUM 原样」，存量 CC 日汇总的行号左对齐，Express 里对着它
    手工录的退货是「HS690705-0011␣␣」。已退数量两种写法都认（新写的明细照原生右对齐）。"""
    seed(book, "STCRD", [{"DOCNUM": "SR0000002", "SEQNUM": "1", "POSOPR": "2", "XTRNQTY": 1.0, "STKCOD": "ICE01",
                          "RDOCNUM": "HS690705-0011"},
                         {"DOCNUM": "SR0000003", "SEQNUM": "1", "POSOPR": "2", "XTRNQTY": 2.0, "STKCOD": "ICE01",
                          "RDOCNUM": dbf_refund.rdocnum("HS690705-001", 1)}])
    assert dbf_refund._returned(book, "HS690705-001", [_origin(1)]) == {"1": Decimal("3")}


def test_new_detail_lines_are_numbered_right_aligned_like_native_express(book):
    """新写的明细 SEQNUM 照 Express 原生右对齐（"  1"），Express 对着 CC 的单录退货时拼出的 RDOCNUM 与原生单一样。"""
    import dbf
    from companion import dbf_schema

    table = dbf.Table(str(book / "STCRD.DBF"), codepage=dbf_schema.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        raw = [str(rec.SEQNUM) for rec in table if str(rec.DOCNUM).strip() == "HS691025-001"]
    finally:
        table.close()
    assert raw == ["  1"]


def _raw(acct, table, field, key, value):
    """原样读一栏（dbf 库读字符栏保留前导空格），用来核行号类字段的对齐。"""
    import dbf
    from companion import dbf_schema

    t = dbf.Table(str(acct / f"{table}.DBF"), codepage=dbf_schema.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        return [str(getattr(rec, field)) for rec in t if str(getattr(rec, key)).strip() == value]
    finally:
        t.close()


def test_every_line_number_field_is_right_aligned_like_native_express(book):
    """主会话 10-26：行号 / 序号 / 下一行号类字段照原生右对齐（S 盘副本 121 本：GLJNLIT.SEQIT C(2)、ARTRN.NXTSEQ C(3) 几乎全是右对齐）。"""
    res = _write(book, _refund())
    assert res.ok, res.error
    for docnum in ("HS691025-001", res.docnum):
        assert _raw(book, "ARTRN", "NXTSEQ", "DOCNUM", docnum) == ["  1"]
        seqits = _raw(book, "GLJNLIT", "SEQIT", "VOUCHER", docnum)
        assert seqits and all(value == value.strip().rjust(2) for value in seqits), seqits


def test_a_line_without_a_unit_takes_the_stock_unit_of_the_product(book):
    """验收 10-26 B3b 实录点 ①：CC 写的 HS 明细单位空着，Express 录退货时要人手补选单位、倍数默认 0（不改成 1 就报 13）。
    行上没单位（ERP 收银小票）时用这件品主档的库存单位、倍数 1。"""
    sale = _sale(qty=1, total="100.00", base="93.46", vat="6.54")
    sale["items"][0]["unit"] = ""
    sale.update(ref_no="SI2569-000011")
    res = _write(book, sale)
    assert res.ok, res.error
    line = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    master = _rows(book, "STMAS", STKCOD="ICE01")[0]
    assert line["TQUCOD"].strip() == master["QUCOD"].strip() != "" and line["TFACTOR"] == 1.0


def test_a_cross_year_refund_links_avgpr_and_returns_the_goods_at_the_average_cost(book):
    """B3b 实录点 ②（S 盘 4,079 张原生 SR 挂本账套里没有的原单）：原单在上一年度的账套时照原生写——SONUM 原单号、IVCAMT 原单合计
    （ERP 记的），明细 RDOCNUM「AVGPR」、货回仓、按这件品此刻的平均成本回冲；不核原单、不核已退数量。没标跨年的照旧找不到原单就拒。"""
    master = _rows(book, "STMAS", STKCOD="ICE01")[0]
    average = Decimal(str(master["MREMVAL"])) / Decimal(str(master["MREMBAL"]))
    refund = _refund(against="HS681231-007", against_total="535.00")
    assert _write(book, copy.deepcopy(refund)).error_code == dbf_refund.ERR_ORIGINAL_NOT_FOUND
    refund["refund"]["cross_year"] = True
    res = _write(book, refund)
    assert res.ok, res.error
    head = _rows(book, "ARTRN", DOCNUM=res.docnum)[0]
    assert (head["SONUM"].strip(), Decimal(str(head["IVCAMT"])), head["CUSCOD"].strip()) == ("HS681231-007", Decimal("535"), CUSTOMER)
    line = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (line["RDOCNUM"].strip(), line["RETSTK"].strip(), line["POSOPR"].strip(), line["FLAG"].strip()) == ("AVGPR", "Y", "2", "1")   # 取价法 1 = 按均价；记 2 时 Express 重算会冻住它的成本
    assert Decimal(str(line["XUNITPR"])).quantize(Decimal("0.01")) == average.quantize(Decimal("0.01"))
    assert _rows(book, "STMAS", STKCOD="ICE01")[0]["MREMBAL"] == master["MREMBAL"] + 1


def test_a_cross_year_refund_copies_the_cash_customer_from_the_original_year(book, tmp_path):
    """主会话 10-26：新年度账套还没有现金客户档时，照 Express 年度结转从原年度账套复制过来再写（余额从 0 起）；原年度账套读不到、
    里面也没有这个客户档就停下转人工（REFUND_CUSTOMER_NOT_COPIED），一行不写。"""
    import shutil

    import dbf
    from companion import dbf_schema

    last_year = tmp_path / "T8LAST"
    shutil.copytree(book, last_year)   # 原年度账套：有现金客户档（余额 160.5）；会计期间早一年
    real_load = dbf_refund.fiscal_period.load

    def load(path):
        calendar = real_load(path)
        if calendar and Path(path).name in ("T8LAST", "T8OTHER"):
            return SimpleNamespace(periods=[SimpleNamespace(beg=calendar.periods[0].beg.replace(year=calendar.periods[0].beg.year - 1))])
        return calendar

    patcher = mock.patch.object(dbf_refund.fiscal_period, "load", load)
    patcher.start()
    table = dbf.Table(str(book / "ARMAS.DBF"), codepage=dbf_schema.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for rec in table:
            if str(rec.CUSCOD).strip() == CUSTOMER:
                dbf.delete(rec)
        table.pack()
    finally:
        table.close()
    refund = _refund(against="HS681231-007", against_total="535.00")
    refund["refund"].update(cross_year=True, against_book=str(tmp_path / "MISSING"))
    before = _state(book)
    failed = _write(book, copy.deepcopy(refund))
    assert (failed.ok, failed.error_code) == (False, dbf_refund.ERR_CUSTOMER_NOT_COPIED) and _state(book) == before
    other = tmp_path / "T8OTHER"   # 别家公司的账套：不复制（复核 10-26：载荷给的位置要核是不是同一家公司）
    shutil.copytree(last_year, other)
    import dbf as _dbf
    info = _dbf.Table(str(other / "ISINFO.DBF"), codepage=dbf_schema.CODEPAGE)
    info.open(_dbf.READ_WRITE)
    try:
        for rec in info:
            with rec as fields:
                fields["THINAM"] = "OTHER CO"
    finally:
        info.close()
    refund["refund"]["against_book"] = str(other)
    assert _write(book, copy.deepcopy(refund)).error_code == dbf_refund.ERR_CUSTOMER_NOT_COPIED and _state(book) == before
    refund["refund"]["against_book"] = str(last_year)
    from companion import new_masters

    with new_masters.recording() as made:
        res = _write(book, refund)
    assert res.ok, res.error
    copied = _rows(book, "ARMAS", CUSCOD=CUSTOMER)
    # 复制过来的客户档同新建的一样随写成回执带回（``new_masters``，12-05）
    assert [row["code"] for row in made.payload()["customers"]] == [CUSTOMER]
    patcher.stop()
    assert res.created_party is True and len(copied) == 1
    # 不是更早年度的（同一年度的另一本）不复制
    assert dbf_refund.customer_from(last_year, CUSTOMER) and True
    try:
        dbf_refund.customer_from(last_year, CUSTOMER, book)
        raise AssertionError("same year copied")
    except dbf_refund.Refused as exc:
        assert exc.code == dbf_refund.ERR_CUSTOMER_NOT_COPIED
    assert Decimal(str(copied[0]["BALANCE"])) == Decimal("-100.00")   # 从 0 起，再被这张退货单冲减 100


def _sale_of(items, *, ref_no, total, base, vat):
    """原单：收银日汇总现销 HS（CC 现有写法），明细照给的行。"""
    sale = _sale(total=total, base=base, vat=vat)
    sale.update(ref_no=ref_no, items=items)
    sale["pos"].update(first=ref_no, last=ref_no, cash=total)
    return sale


def test_returning_line_twelve_of_a_twelve_line_sale_fits_fifteen_and_is_counted_afterwards(book):
    """原单 12 行、退第 12 行：RDOCNUM 正好 15 位（合成表同真表 C(15)），读回时已退数量按第 12 行认得到、再退就退超。"""
    items = [{"name": "น้ำแข็งก้อน", "code": "ICE02", "qty": "1", "unit_price": "10.00", "amount": "10.00", "unit": "ถัง",
              "item_mode": "stock_sale", "loccod": "01"} for _ in range(11)]
    items.append({"name": "น้ำแข็งหลอด", "code": "ICE01", "qty": "1", "unit_price": "10.00", "amount": "10.00",
                  "unit": "ถัง", "item_mode": "stock_sale", "loccod": "01"})
    sale = _write(book, _sale_of(items, ref_no="SI2569-000002", total="128.40", base="120.00", vat="8.40"))
    assert sale.ok, sale.error
    assert sale.docnum == "HS691025-002"
    assert sorted(int(row["SEQNUM"]) for row in _rows(book, "STCRD", DOCNUM=sale.docnum))[-1] == 12

    refund = _refund(qty="1", total="10.70", base="10.00", vat="0.70", against=sale.docnum, against_total="128.40")
    res = _write(book, refund)
    assert res.ok, res.error
    line = _rows(book, "STCRD", DOCNUM=res.docnum)
    assert len(line) == 1
    assert line[0]["RDOCNUM"] == "HS691025-002 12" and len(line[0]["RDOCNUM"]) == 15
    assert dbf_refund._returned(book, sale.docnum, dbf_refund._origins(book, sale.docnum)) == {"12": Decimal("1")}
    again = _write(book, {**copy.deepcopy(refund), "ref_no": "SI2569-000010"})  # 第 12 行只卖了 1 个、已退 1 个
    assert not again.ok and again.error_code == dbf_refund.ERR_EXCEEDS, again.error


def _mixed():
    """退货里混有非库存行：ICE01 退 1 个（库存）+ 服务费（非库存，没带科目 → 借退货科目）+ 安装费（服务类物料，带自己的科目）。"""
    payload = _refund(total="174.90", base="163.46", vat="11.44")
    payload["items"] += [
        {"name": "ค่าบริการ", "qty": "1", "unit_price": "50.00", "amount": "50.00", "unit": "", "item_mode": "non_stock_item"},
        {"name": "ค่าติดตั้ง", "qty": "1", "unit_price": "20.00", "amount": "20.00", "unit": "", "item_mode": "direct_account",
         "account": SERVICE_ACC},
    ]
    payload["lines"][:1] = [
        {"acc": REFUND_ACC, "side": "D", "amount": "143.46", "desc": "ลดหนี้/รับคืน", "role": "refund"},
        {"acc": SERVICE_ACC, "side": "D", "amount": "20.00", "desc": "ลดหนี้/รับคืน", "role": "refund"},
    ]
    return payload


def test_non_stock_lines_that_are_not_on_the_original_only_post_their_amount(book):
    """原单（日汇总）没有这两行明细：照旧只记金额与总账，不拦退货。"""
    master_before = _rows(book, "STMAS", STKCOD="ICE01")[0]
    res = _write(book, _mixed())
    assert res.ok, res.error
    head = _rows(book, "ARTRN", DOCNUM=res.docnum)[0]
    assert (head["NETAMT"], head["NETVAL"], head["VATAMT"]) == (174.9, 163.46, 11.44)
    assert head["NXTSEQ"].strip() == "1"  # 只数库存行
    lines = _rows(book, "STCRD", DOCNUM=res.docnum)
    assert [(row["SEQNUM"].strip(), row["STKCOD"].strip()) for row in lines] == [("1", "ICE01")]
    master = _rows(book, "STMAS", STKCOD="ICE01")[0]
    assert (master["MREMBAL"], master["MREMVAL"]) == (master_before["MREMBAL"] + 1, master_before["MREMVAL"] + 10)
    assert _journal(book, res.docnum) == sorted([
        ("1", REFUND_ACC, "0", Decimal("143.46")), ("1", SERVICE_ACC, "0", Decimal("20.00")),
        ("2", OUTPUT_VAT, "0", Decimal("11.44")), ("3", CASH, "1", Decimal("174.90")),
        ("8", INVENTORY_ACC, "0", Decimal("10.00")), ("9", COGS_ACC, "1", Decimal("10.00"))])
    assert _rows(book, "ISVAT", DOCNUM=res.docnum)[0]["AMT01"] == 163.46
    assert [(mode["seq"], mode["mode"]) for mode in res.line_modes] == [
        (1, "stock_sale"), (2, "non_stock_item"), (3, "direct_account")]


def _sold_with_services(book, *, service_first=False):
    """原单：ICE01 一行 + 服务费、安装费各一行（现销日汇总）。"""
    sale = _sale(qty=1, total="174.90", base="163.46", vat="11.44")
    extra = _mixed()["items"][1:]
    sale["items"] = [*extra, *sale["items"]] if service_first else [*sale["items"], *extra]
    sale["items"] = [{**item, "amount": "93.46", "unit_price": "93.46"} if item.get("item_mode") == "stock_sale" else item for item in sale["items"]]
    sold = _write(book, sale)
    assert sold.ok, sold.error
    return sold.docnum


def test_the_original_is_sorted_into_services_once_however_many_service_lines_come_back(book, monkeypatch):
    original = _sold_with_services(book)
    payload = _mixed()
    payload["refund"].update(against=original, against_total="174.90")
    payload["items"][0].update(amount="93.46", unit_price="93.46")
    calls, real = [], dbf_refund._service_rows
    monkeypatch.setattr(dbf_refund, "_service_rows", lambda *args: calls.append(1) or real(*args))
    assert _write(book, payload).ok
    assert calls == [1]


@pytest.mark.parametrize("service_first", [False, True])
def test_service_lines_of_a_refund_are_written_and_hung_on_the_original_like_native(book, service_first):
    """原生 SR0000006：服务行 POSOPR 2、挂原单行号、含税价、成本 0，两个标记空；单头行数数全部行。行号照载荷顺序。"""
    original = _sold_with_services(book, service_first=service_first)
    payload = _mixed()
    payload["refund"].update(against=original, against_total="174.90")
    payload["items"][0].update(amount="93.46", unit_price="93.46")
    res = _write(book, payload)
    assert res.ok, res.error
    assert _rows(book, "ARTRN", DOCNUM=res.docnum)[0]["NXTSEQ"].strip() == "3"
    rows = _rows(book, "STCRD", DOCNUM=res.docnum)
    sold = {row["SEQNUM"].strip(): row for row in _rows(book, "STCRD", DOCNUM=original)}
    assert [row["SEQNUM"].strip() for row in rows] == ["1", "2", "3"]
    for row in rows:
        seq = row["RDOCNUM"][12:].strip()
        assert row["RDOCNUM"][:12].strip() == original[:12] and sold[seq]["STKCOD"] == row["STKCOD"] and row["POSOPR"].strip() == "2"
    stock, *services = rows
    assert (stock["RETSTK"].strip(), stock["FLAG"].strip()) == ("Y", "2")
    assert [(r["RETSTK"].strip(), r["FLAG"].strip(), r["XTRNVAL"], r["XUNITPR"], r["TRNQTY"], r["XTRNQTY"]) for r in services] == [
        ("", "", 0.0, 0.0, 1.0, 1.0)] * 2
    assert [(r["TRNVAL"], r["UNITPR"], r["NETVAL"], r["XSALVAL"]) for r in services] == [
        (row["TRNVAL"], row["TRNVAL"], net, net) for row, net in zip(services, (50.0, 20.0))]
    assert round(sum(r["TRNVAL"] for r in rows), 2) == 174.9 and round(sum(r["NETVAL"] for r in rows), 2) == 163.46
    assert _rows(book, "STMAS", STKCOD="ICE01")[0]["LASUPD"] == _rows(book, "ARTRN", DOCNUM=res.docnum)[0]["DOCDAT"]


def test_a_refund_dated_before_the_last_movement_leaves_the_master_date(book):
    from test_stock_balance_native import _set
    original = _sold_with_services(book)
    late = dt.date(2027, 12, 31)
    _set(book, "STMAS", "STKCOD", "ICE01", LASUPD=late)
    payload = _mixed()
    payload["refund"].update(against=original, against_total="174.90")
    payload["items"][0].update(amount="93.46", unit_price="93.46")
    assert _write(book, payload).ok
    assert _rows(book, "STMAS", STKCOD="ICE01")[0]["LASUPD"] == late


def test_a_refund_of_only_non_stock_lines_leaves_the_stock_alone(book):
    payload = _refund(total="53.50", base="50.00", vat="3.50")
    payload["items"] = [{"name": "ค่าบริการ", "qty": "1", "unit_price": "50.00", "amount": "50.00", "unit": "",
                         "item_mode": "non_stock_item"}]
    stock_before = (_rows(book, "STMAS", STKCOD="ICE01"), _stloc(book, "ICE01", "01"))
    res = _write(book, payload)
    assert res.ok, res.error
    assert _rows(book, "STCRD", DOCNUM=res.docnum) == []
    assert (_rows(book, "STMAS", STKCOD="ICE01"), _stloc(book, "ICE01", "01")) == stock_before
    assert _journal(book, res.docnum) == sorted([
        ("1", REFUND_ACC, "0", Decimal("50.00")), ("2", OUTPUT_VAT, "0", Decimal("3.50")), ("3", CASH, "1", Decimal("53.50"))])
    assert _rows(book, "ARTRN", DOCNUM=res.docnum)[0]["NXTSEQ"].strip() == "1"  # 同 HS 表头模式


# ── 换电脑 / 重领任务 / 回执丢失：只写一张 ─────────────────────────────────────────────────────────────


def _srs(book):
    return [row["DOCNUM"].strip() for row in _rows(book, "ARTRN", RECTYP="5", SONUM="HS691025-001")]


def test_the_same_refund_written_again_returns_the_one_already_there(book):
    first = _write(book, _refund())
    assert first.ok and first.written
    before = _state(book)
    again = _write(book, _refund(), make_backup=True)
    assert again.ok and again.skipped and not again.written, again.error
    assert (again.docnum, again.party_code) == (first.docnum, CUSTOMER)
    assert _state(book) == before
    assert _srs(book) == [first.docnum]


@pytest.mark.parametrize("change", [
    lambda p: p.update(ref_no="SI2569-000010"),        # 另一张退货汇总
    lambda p: p.update(docdate_be="691027"),           # 另一天
])
def test_a_different_refund_is_written(book, change):
    first = _write(book, _refund())
    payload = _refund()
    change(payload)
    second = _write(book, payload)
    assert second.ok and second.written, second.error
    assert second.docnum != first.docnum and len(_srs(book)) == 2


def test_a_voided_earlier_refund_does_not_count(book):
    first = _write(book, _refund())
    t = dbf.Table(str(book / "ARTRN.DBF"), codepage="cp874")
    t.open(dbf.READ_WRITE)
    try:
        for row in t:
            if (row["DOCNUM"] or "").strip() == first.docnum:
                with row as rec:
                    rec["DOCSTAT"] = "C"
    finally:
        t.close()
    second = _write(book, _refund())
    assert second.ok and second.written and second.docnum != first.docnum


class _Queue:
    """推送队列的回执口；``lose`` = 回执没送到服务器（断网 / 关机）。"""

    def __init__(self, lose=False):
        self.acks, self.lose = [], lose

    def ack_success(self, task_id, extracted_invoice_no=None, line_modes=None, meta=None):
        self.acks.append(("ok", extracted_invoice_no, meta))
        return not self.lose

    def ack_failure(self, task_id, error, error_code=None, outcome=None, meta=None):
        self.acks.append(("failed", error_code, error))
        return not self.lose


def _deliver(monkeypatch, book, journal_dir, task_id, payload, *, lose_receipt=False):
    """CC 桌面版收到一个推送任务（worker 真流程：本机已写记录 → 找账套 → 写 → 回执）；``journal_dir`` 是这台电脑的本机记录目录。"""
    from companion import task_journal, worker

    journal_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(task_journal, "FILE", journal_dir / "written_tasks.json")
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, p: SimpleNamespace(
        account_dir=str(book), account_set="DATAT", account_company="", has_selection=lambda: True))
    queue = _Queue(lose=lose_receipt)
    worker._handle_dbf_task(SimpleNamespace(default_depcod="", ui_lang="en"), queue,
                            SimpleNamespace(id=task_id, payload=copy.deepcopy(payload), invoice_no="SI2569-000009"))
    return queue.acks[-1]


def test_two_computers_writing_the_same_refund_task_make_one_sr(book, tmp_path, monkeypatch):
    first = _deliver(monkeypatch, book, tmp_path / "pc-a", "ERP-PUSH-1", _refund())
    second = _deliver(monkeypatch, book, tmp_path / "pc-b", "ERP-PUSH-1", _refund())  # 另一台：本机记录里没有它
    assert first[0] == second[0] == "ok", (first, second)
    assert first[1] == second[1] == "SR691026-001"
    assert first[2]["written"] is True and second[2]["written"] is False and second[2]["duplicate_skipped"] is True
    assert _srs(book) == ["SR691026-001"]


def test_a_reclaimed_task_after_a_crash_before_the_journal_was_saved_makes_one_sr(book, tmp_path, monkeypatch):
    from companion import task_journal

    with mock.patch.object(task_journal, "remember", lambda *a, **kw: None):  # 写完、记本机记录前断电
        first = _deliver(monkeypatch, book, tmp_path / "pc-a", "ERP-PUSH-1", _refund())
    again = _deliver(monkeypatch, book, tmp_path / "pc-a", "ERP-PUSH-1", _refund())  # 租约到期、同一台重领
    assert first[:2] == again[:2] == ("ok", "SR691026-001")
    assert again[2]["duplicate_skipped"] is True
    assert _srs(book) == ["SR691026-001"]


def test_a_lost_receipt_then_the_same_payload_again_makes_one_sr(book, tmp_path, monkeypatch):
    first = _deliver(monkeypatch, book, tmp_path / "pc-a", "ERP-PUSH-1", _refund(), lose_receipt=True)
    resent = _deliver(monkeypatch, book, tmp_path / "pc-a", "ERP-PUSH-1", _refund())  # 服务器重发同一个任务
    pushed = _deliver(monkeypatch, book, tmp_path / "pc-b", "ERP-PUSH-2", _refund())  # ERP 原样再交一次（新任务、另一台）
    assert first[1] == resent[1] == pushed[1] == "SR691026-001"
    assert resent[2]["duplicate_skipped"] is True and pushed[2]["duplicate_skipped"] is True
    assert _srs(book) == ["SR691026-001"]


def test_a_refund_hangs_the_unit_numbers_under_its_stock_line(book):
    """载荷 17：退回的那一台的号码写进 ARTRNRM，行号同这张退货单的库存行（dbf_remarks）。"""
    payload = _refund()
    payload["items"][0]["remarks"] = ["S/N 352948094653751"]
    res = _write(book, payload, make_backup=True)
    assert res.ok, res.error
    from companion import dbf_schema

    table = dbf.Table(str(book / "ARTRNRM.DBF"), codepage=dbf_schema.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        rows = [(r.SEQNUM, r.REMARK.rstrip()) for r in table if r.DOCNUM.strip() == res.docnum]
    finally:
        table.close()
    assert [(seq.strip(), text) for seq, text in rows] == [("1", "S/N 352948094653751")]


def test_the_reads_before_writing_use_the_index_and_never_the_whole_table(book, reading, monkeypatch):
    """有索引时：原单、原单明细、已退数量（按存货码）、跨年客户档都只读索引找到的行，不整表扫 ARTRN / STCRD。"""
    if reading != "index":
        pytest.skip("index reading only")
    from companion import cdx_lookup

    asked = []
    real = cdx_lookup.find_many
    monkeypatch.setattr(cdx_lookup, "find_many", lambda *a, **k: asked.append((a[1], a[2])) or real(*a, **k))
    scans = []
    real_live = S.live_rows
    monkeypatch.setattr(S, "live_rows", lambda t: scans.append(Path(t.filename).stem.upper()) or real_live(t))
    assert dbf_refund.original(book, "HS691025-001", Decimal("200.00")) == CUSTOMER
    origins = dbf_refund._origins(book, "HS691025-001")
    assert dbf_refund._returned(book, "HS691025-001", origins) == {}
    assert ("ARTRN", "DOCNUM") in asked and ("STCRD", "DOCNUM") in asked and ("STCRD", "STKCOD") in asked
    assert "ARTRN" not in scans and "STCRD" not in scans


def test_the_refund_number_comes_from_the_numbering_mark_like_the_other_documents(book):
    """退货 SR 取号同进货 / 销货 / 库存单走发号水位（方案 F，``PEARNLY.DOCNO``）：写过一张后水位文件在，再写一张号接着往后。"""
    first = _write(book, _refund())
    assert first.ok and (book / "PEARNLY.DOCNO").is_file()
    second = _write(book, _refund(ref_no="SI2569-000010"))
    assert second.ok and second.docnum == "SR691026-002"


def _edit_artrn(book, docnum, **values):
    table = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for r in table:
            if str(r["DOCNUM"]).strip() == docnum:
                if values.pop("_delete", False):
                    dbf.delete(r)
                if values:
                    with r as fields:
                        for key, value in values.items():
                            fields[key] = value
    finally:
        table.close()


def _entry(payload):
    from companion.sales_adapter import build_sales_entry

    return build_sales_entry(payload)


def test_the_duplicate_check_matches_the_whole_table_read_even_after_express_renumbers_or_deletes(book):
    """判重（照写第二轮提速）：按发号水位记的「原单号 → 行号」只读那几行，与整表读结论逐项一致——Express 手工改了单号仍认得（按行号
    读，不按单号找），软删了就不算（同整表读只看未删行）；水位文件没了 / 表被 PACK 重新整表播种。"""
    payload = _refund()
    entry, day = _entry(payload), dt.date(2026, 10, 26)
    assert dbf_refund.existing(book, entry, day) is None and dbf_refund._existing_scan(book, entry, day) is None
    written = _write(book, copy.deepcopy(payload))
    assert written.ok
    both = (dbf_refund.existing(book, entry, day), dbf_refund._existing_scan(book, entry, day))
    assert both == ((written.docnum, CUSTOMER),) * 2
    _edit_artrn(book, written.docnum, DOCNUM="SR-MANUAL-1")          # Express 里手工改号
    assert dbf_refund.existing(book, entry, day) == dbf_refund._existing_scan(book, entry, day) == ("SR-MANUAL-1", CUSTOMER)
    (book / "PEARNLY.DOCNO").unlink()                                 # 水位文件没了：整表重播
    assert dbf_refund.existing(book, entry, day) == ("SR-MANUAL-1", CUSTOMER)
    _edit_artrn(book, "SR-MANUAL-1", _delete=True)                    # 软删（作废留痕）：不算写过
    assert dbf_refund.existing(book, entry, day) is None and dbf_refund._existing_scan(book, entry, day) is None
    again = _write(book, copy.deepcopy(payload))
    assert again.ok and not again.skipped
    table = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)  # PACK：行号全变，水位那一行对不上 → 整表重播
    table.open(dbf.READ_WRITE)
    try:
        table.pack()
    finally:
        table.close()
    assert dbf_refund.existing(book, entry, day) == dbf_refund._existing_scan(book, entry, day) == (again.docnum, CUSTOMER)


def test_the_duplicate_check_reads_only_rows_added_since_the_last_time(book, monkeypatch):
    """播种之后判重不再整表读 ARTRN：只读水位之后新增的行和挂这张原单的那几行。"""
    payload = _refund()
    entry, day = _entry(payload), dt.date(2026, 10, 26)
    dbf_refund.existing(book, entry, day)   # 播种
    scans = []
    real_live = S.live_rows
    monkeypatch.setattr(S, "live_rows", lambda t: scans.append(Path(t.filename).stem.upper()) or real_live(t))
    real_iter = dbf.Table.__iter__
    monkeypatch.setattr(dbf.Table, "__iter__", lambda t: scans.append("iter:" + Path(t.filename).stem.upper()) or real_iter(t))
    assert dbf_refund.existing(book, entry, day) is None
    assert not [name for name in scans if name.endswith("ARTRN")]


def test_an_old_refund_moved_to_another_original_in_express_is_still_found_like_the_whole_table_read(book):
    """水位之前的老退货单在 Express 里被原地改了原单号（SONUM）/ 日期：判重按行号读现值，与整表读逐项一致——改走的那张不再算原单的，
    改成这张原单的照样认出（按参考号那一路找到它的行号）。"""
    second_sale = _sale(qty=2)
    second_sale.update(ref_no="SI2569-000002")
    other = _write(book, second_sale)
    assert other.ok
    payload = _refund()
    entry, day = _entry(payload), dt.date(2026, 10, 26)
    written = _write(book, copy.deepcopy(payload))
    assert written.ok
    assert dbf_refund.existing(book, entry, day) == (written.docnum, CUSTOMER)   # 记进水位文件
    moved = _refund(against=other.docnum)                                     # 同一参考号、挂另一张原单的退货
    moved_entry = _entry(moved)
    _edit_artrn(book, written.docnum, SONUM=other.docnum)                     # Express 里把老退货单改挂到另一张原单
    for e in (entry, moved_entry):
        assert dbf_refund.existing(book, e, day) == dbf_refund._existing_scan(book, e, day)
    assert dbf_refund.existing(book, moved_entry, day) == (written.docnum, CUSTOMER)
    assert dbf_refund.existing(book, entry, day) is None
    _edit_artrn(book, written.docnum, DOCDAT=dt.date(2026, 10, 27))          # 改了日期：两种读法都不再算
    for e in (entry, moved_entry):
        assert dbf_refund.existing(book, e, day) == dbf_refund._existing_scan(book, e, day) is None


def test_the_first_seed_reads_three_columns_in_blocks_with_the_same_keys_as_row_reads(book, monkeypatch):
    """第一次判重的整表播种按栏快读（``S.field_rows``），不逐行读 ARTRN（12-10 极端测试：大账套隔网逐行读，第一张退货 4–6 分钟）；
    认出的键（连软删行、行号）与逐行读 ``_sr_keys`` 逐字相同。"""
    written = _write(book, copy.deepcopy(_refund()))
    assert written.ok
    second = _refund(ref_no="SI2569-000009")
    assert _write(book, copy.deepcopy(second)).ok
    table = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)   # 软删一张：连软删行一起记
    table.open(dbf.READ_WRITE)
    try:
        dbf.delete(table[len(table) - 1])
    finally:
        table.close()
    table = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        by_row = {v for r in table for v in dbf_refund._sr_keys(r)}
        assert by_row and set(dbf_refund._sr_seed(table)) == by_row
    finally:
        table.close()
    (book / "PEARNLY.DOCNO").unlink(missing_ok=True)
    iterated = []
    real_iter = dbf.Table.__iter__
    monkeypatch.setattr(dbf.Table, "__iter__", lambda t: iterated.append(Path(t.filename).stem.upper()) or real_iter(t))
    entry, day = _entry(_refund()), dt.date(2026, 10, 26)
    assert dbf_refund.existing(book, entry, day) == dbf_refund._existing_scan(book, entry, day)
    assert iterated.count("ARTRN") == 1   # 只有标准答案 _existing_scan 那一次逐行读；播种走按栏快读


# ── 判重的水位按日期有界（12-11 BIGA：退货单的键超过 2000 个就不写回，大账套每张退货都整读 ARTRN） ─────────────────────────────


def _old_refunds(book, count: int, first: dt.date, *, match=None):
    """直接往 ARTRN 追加 ``count`` 张历史退货单（RECTYP 5，各自不同的原单号 / 参考号），从 ``first`` 起每天 5 张；``match``：再追加一张
    与这次退货条件全同、日期为 ``match`` 的。"""
    table = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for n in range(count):
            table.append({"RECTYP": "5", "DOCNUM": f"SROLD{n:05d}", "DOCDAT": first + dt.timedelta(days=n // 5),
                          "SONUM": f"HSOLD{n:05d}", "YOUREF": f"SIOLD{n:05d}", "NETAMT": 10.0, "CUSCOD": CUSTOMER})
        if match is not None:
            table.append({"RECTYP": "5", "DOCNUM": "SR-OLD-SAME", "DOCDAT": match, "SONUM": "HS691025-001",
                          "YOUREF": "SI2569-000009", "NETAMT": 100.0, "CUSCOD": CUSTOMER})
    finally:
        table.close()


def _artrn_reads(before):
    got = S.meter_since(before)
    return (sum(cell["reads"] for key, cell in got.items() if key.startswith("ARTRN@")),
            sum(cell["bytes"] for key, cell in got.items() if key.startswith("ARTRN@")))


def _dated(book):
    import json

    from companion import docno

    return json.loads((book / docno.FILE).read_text(encoding="utf-8"))["tables"]["ARTRN"]["dated:refund-sr"]


def test_thousands_of_old_refunds_keep_the_mark_and_the_second_check_reads_only_new_rows(book, monkeypatch):
    """上千张历史退货（键远超 2000）：水位照样写回（只记 since 之后的日期，超了从最早的日期整天丢），第二次判重只读新增行与命中的行，
    往返个位数；新追加一张退货下一次即认得。结论与整表读一致。"""
    from companion import docno

    monkeypatch.setattr(docno, "_today", lambda: dt.date(2026, 12, 11))
    monkeypatch.setattr(S, "_local_copy", lambda _name: False)   # 测试账套在临时目录：照网络盘计量
    monkeypatch.setattr(S, "SMALL_TABLE_BYTES", 1024)
    _old_refunds(book, 1500, dt.date(2026, 1, 1))                   # 3000 个键，300 天
    entry, day = _entry(_refund()), dt.date(2026, 10, 26)
    before = S.meter_snapshot()
    assert dbf_refund.existing(book, entry, day) is None            # 播种：按栏块读整表
    seeded = _dated(book)
    assert len(seeded["items"]) <= docno.MAX_ITEMS and seeded["since"] > 20260101
    assert all(value >= seeded["since"] for value in seeded["items"].values())
    first_reads, _ = _artrn_reads(before)
    before = S.meter_snapshot()
    assert dbf_refund.existing(book, entry, day) is None == dbf_refund._existing_scan(book, entry, day)
    reads, _ = _artrn_reads(before)
    before = S.meter_snapshot()
    assert dbf_refund.existing(book, entry, day) is None
    again, nbytes = _artrn_reads(before)
    assert again <= 10 and again < first_reads and nbytes < (book / "ARTRN.DBF").stat().st_size // 10
    written = _write(book, copy.deepcopy(_refund()))
    assert written.ok and not written.skipped
    before = S.meter_snapshot()
    assert dbf_refund.existing(book, entry, day) == dbf_refund._existing_scan(book, entry, day) == (written.docnum, CUSTOMER)
    assert _dated(book)["rows"] == seeded["rows"] + 1
    assert _artrn_reads(before)[0] < reads + 20
    assert _write(book, copy.deepcopy(_refund())).skipped


def test_a_refund_dated_before_since_reads_the_whole_table_and_agrees_with_the_standard_answer(book, monkeypatch):
    """本次日期早于 since（被裁掉的老日子）：整表读（标准答案），连那几天的老退货一样认出。"""
    from companion import docno

    monkeypatch.setattr(docno, "_today", lambda: dt.date(2026, 12, 11))
    old_day = dt.date(2026, 1, 3)
    _old_refunds(book, 1500, dt.date(2026, 1, 1), match=old_day)
    payload = _refund()
    payload["docdate_be"] = "690103"
    entry = _entry(payload)
    since = docno.collect_since(book, "ARTRN", dbf_refund._SR_PART, dbf_refund._sr_rows, field="DOCNUM")[1]
    assert dbf_refund._ymd(old_day) < since
    assert dbf_refund.existing(book, entry, old_day) == dbf_refund._existing_scan(book, entry, old_day) == ("SR-OLD-SAME", CUSTOMER)
    newer = _entry(_refund())
    assert dbf_refund.existing(book, newer, dt.date(2026, 10, 26)) is None is dbf_refund._existing_scan(book, newer, dt.date(2026, 10, 26))
    _edit_artrn(book, "SR-OLD-SAME", _delete=True)                  # 软删：两种读法都不算
    assert dbf_refund.existing(book, entry, old_day) is None is dbf_refund._existing_scan(book, entry, old_day)


def test_the_dated_seed_gives_the_same_keys_and_days_as_row_reads(book):
    """按栏块读（含日期栏 DOCDAT 原样文本）认出的键与日期，与逐行读 ``_sr_keys`` / ``record["DOCDAT"]`` 逐字相同（连软删行）。"""
    _old_refunds(book, 30, dt.date(2026, 3, 1), match=dt.date(2026, 10, 26))
    _edit_artrn(book, "SROLD00007", _delete=True)
    table = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        by_row = [(key, dbf_refund._day_number(r["DOCDAT"])) for r in table for key in dbf_refund._sr_keys(r)]
        assert by_row and list(dbf_refund._sr_rows(table, 0)) == by_row
        assert list(dbf_refund._sr_rows(table, 10)) == [pair for pair in by_row if int(pair[0].rsplit("\t", 1)[1]) > 10]
    finally:
        table.close()


def test_fewer_rows_or_a_pack_reseeds_the_dated_mark(book, monkeypatch):
    """PACK（行号全变、行数变少）后水位不可信：从第 0 行整表重播，结论仍与整表读一致。"""
    from companion import docno

    monkeypatch.setattr(docno, "_today", lambda: dt.date(2026, 12, 11))
    _old_refunds(book, 40, dt.date(2026, 10, 1))
    entry, day = _entry(_refund()), dt.date(2026, 10, 26)
    written = _write(book, copy.deepcopy(_refund()))
    assert written.ok
    assert dbf_refund.existing(book, entry, day) == (written.docnum, CUSTOMER)
    for n in range(0, 40, 2):
        _edit_artrn(book, f"SROLD{n:05d}", _delete=True)
    table = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        table.pack()
    finally:
        table.close()
    starts = []
    real = dbf_refund._sr_rows
    monkeypatch.setattr(dbf_refund, "_sr_rows", lambda t, start: starts.append(start) or real(t, start))
    assert dbf_refund.existing(book, entry, day) == dbf_refund._existing_scan(book, entry, day) == (written.docnum, CUSTOMER)
    assert starts == [0]


def test_the_standard_answer_reads_a_large_artrn_in_blocks_with_the_same_verdict(book, monkeypatch):
    """ARTRN 超过 64 MB（这里把上限调小）：标准答案 ``_existing_scan`` 经 ``live_rows`` 按块读，不逐行迭代表；结论（含软删不算）
    与逐行读、与水位判重一致。"""
    payload = _refund()
    entry, day = _entry(payload), dt.date(2026, 10, 26)
    written = _write(book, copy.deepcopy(payload))
    assert written.ok
    plain = dbf_refund._existing_scan(book, entry, day)
    monkeypatch.setattr(S, "PRELOAD_MAX_BYTES", 1)
    iterated = []
    real_iter = dbf.Table.__iter__
    monkeypatch.setattr(dbf.Table, "__iter__", lambda t: iterated.append(Path(t.filename).stem.upper()) or real_iter(t))
    assert dbf_refund._existing_scan(book, entry, day) == plain == dbf_refund.existing(book, entry, day) == \
        (written.docnum, CUSTOMER)
    _edit_artrn(book, written.docnum, _delete=True)
    iterated.clear()
    assert dbf_refund._existing_scan(book, entry, day) is None is dbf_refund.existing(book, entry, day)
    assert "ARTRN" not in iterated


def test_a_small_book_remembers_refunds_of_any_age_so_an_early_date_does_not_read_the_whole_table(book):
    """水位按数量有界、不按日期窗口（12-11 small 回归 nlt：退货日期 2024 年早于「今天往前 740 天」，每张退货整读 ARTRN 两遍、超字节预算）：
    键不超过上限时从最早的一张记起，很早日期的退货也只按行号读那几行。"""
    from companion import docno

    old_day = dt.date(2019, 5, 3)
    _old_refunds(book, 20, dt.date(2019, 5, 1), match=old_day)
    payload = _refund()
    payload["docdate_be"] = "620503"
    entry = _entry(payload)
    since = docno.collect_since(book, "ARTRN", dbf_refund._SR_PART, dbf_refund._sr_rows, field="DOCNUM")[1]
    assert since <= dbf_refund._ymd(dt.date(2019, 5, 1))
    before = S.meter_snapshot()
    assert dbf_refund.existing(book, entry, old_day) == dbf_refund._existing_scan(book, entry, old_day) == ("SR-OLD-SAME", CUSTOMER)
    assert not any(key.endswith("#early-date") for key in S.meter_since(before))
