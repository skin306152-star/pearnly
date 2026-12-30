# -*- coding: utf-8 -*-
"""随单新建的物料，票面单位这本账的单位表里没有：连单位一起建（载荷 32 的行键 ``unit_new``，用户 12-30）。

只在真新建物料那一步建（``product_master.ensure_stock_item``，采购、销售、库存单、代录建档都走它）：单位行与物料、单据同一次写入；读回恰好一条；
没带键的照旧停下问；认到账本里已有同名物料的不建，免得留下没人用的单位。
"""

from __future__ import annotations

import sys
from pathlib import Path

import dbf
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from companion import dbf_schema as S  # noqa: E402
from companion import guided, new_masters, payload_contract, unit_code  # noqa: E402
from companion import shared_write as W  # noqa: E402
from test_new_masters import _buy, _item, _new_supplier, _purchase, _sale, _sell, acct  # noqa: E402,F401

PACK = "แพ็ค"


def _rows(folder, table, **wanted):
    t = dbf.Table(str(Path(folder) / f"{table}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        return [{name: (row[name].strip() if isinstance(row[name], str) else row[name]) for name in t.field_names} for row in t
                if not dbf.is_deleted(row) and all(str(row[key]).strip() == value for key, value in wanted.items())]
    finally:
        t.close()


def _line(name="ของใหม่", qty=2, unit=PACK, **more):
    return {**_item(name, qty, 60.0, "stock_item"), "code": "", "unit": unit, unit_code.NEW: True, **more}


def test_a_purchase_creates_the_printed_unit_with_the_item(acct):
    before = _rows(acct, "ISTAB")
    with new_masters.recording() as made:
        done = _buy(acct, _purchase([_line()], supplier=_new_supplier(), payload_version=32))
    assert done.ok, done.error
    unit, = _rows(acct, "ISTAB", TABTYP="20", TYPDES=PACK)
    assert unit["SHORTNAM"] == PACK and 1 <= len(unit["TYPCOD"]) <= 2
    assert unit["TYPCOD"] not in {row["TYPCOD"] for row in before if str(row["TABTYP"]) == "20"}
    assert len(_rows(acct, "ISTAB")) == len(before) + 1
    item, = _rows(acct, "STMAS", STKDES="ของใหม่")
    assert {item[key] for key in ("QUCOD", "CQUCOD", "PQUCOD", "SQUCOD")} == {unit["TYPCOD"]}
    assert float(item["TOTBAL"]) == 2
    line, = _rows(acct, "STCRD", STKCOD=item["STKCOD"])
    assert line["TQUCOD"] == unit["TYPCOD"] and float(line["TRNQTY"]) == 2
    assert made.payload()["units"] == [{"code": unit["TYPCOD"], "name": PACK, "short": PACK}]


def test_two_new_items_share_the_unit_and_the_next_ticket_finds_it(acct):
    done = _buy(acct, _purchase([_line("ของใหม่หนึ่ง"), _line("ของใหม่สอง", 3)], supplier=_new_supplier(), payload_version=32))
    assert done.ok, done.error
    assert len(_rows(acct, "ISTAB", TABTYP="20", TYPDES=PACK)) == 1
    again = _buy(acct, _purchase([_line("ของใหม่สาม", 4)], supplier=_new_supplier(), payload_version=32, ref_no="PO-2"))
    assert again.ok, again.error
    assert len(_rows(acct, "ISTAB", TABTYP="20", TYPDES=PACK)) == 1


def test_a_sale_creates_it_too(acct):
    done = _sell(acct, _sale([{**_line(), "item_mode": "stock_sale"}], payload_version=32))
    assert done.ok, done.error
    unit, = _rows(acct, "ISTAB", TABTYP="20", TYPDES=PACK)
    item, = _rows(acct, "STMAS", STKDES="ของใหม่")
    assert item["QUCOD"] == unit["TYPCOD"] and float(item["TOTBAL"]) == -2


def test_without_the_key_it_still_stops_for_a_choice(acct):
    before = _rows(acct, "ISTAB")
    line = _line()
    line.pop(unit_code.NEW)
    done = _buy(acct, _purchase([line], supplier=_new_supplier(), payload_version=31))
    assert not done.ok and done.error_code == guided.ERR_UNIT_CHOICE
    assert _rows(acct, "ISTAB") == before


def test_a_unit_the_code_page_cannot_hold_is_not_made_up(acct):
    before = _rows(acct, "ISTAB")
    done = _buy(acct, _purchase([_line(unit="箱")], supplier=_new_supplier(), payload_version=32))
    assert not done.ok and done.error_code == guided.ERR_UNIT_CHOICE
    assert _rows(acct, "ISTAB") == before


@pytest.mark.parametrize("sale", (False, True))
def test_no_unit_is_left_behind_when_the_item_turns_out_to_exist(acct, sale):
    """交单以后别人先建了同名物料：写进那一件，按已给的换算；单位表不多一行。"""
    first = _buy(acct, _purchase([_line(unit="ชิ้น", qty=20)], supplier=_new_supplier(), payload_version=32))
    assert first.ok, first.error
    before = _rows(acct, "ISTAB")
    line = _line(factor="2")
    done = _sell(acct, _sale([{**line, "item_mode": "stock_sale"}], payload_version=32)) if sale \
        else _buy(acct, _purchase([line], supplier=_new_supplier(), payload_version=32, ref_no="PO-2"))
    assert done.ok, done.error
    assert _rows(acct, "ISTAB") == before
    assert len(_rows(acct, "STMAS", STKDES="ของใหม่")) == 1


def test_a_document_without_a_new_unit_does_not_read_the_table_back(acct, monkeypatch):
    monkeypatch.setattr(unit_code, "_unit_rows", lambda *_a: pytest.fail("read for nothing"))
    assert unit_code.verify_created(acct, []) == ""


def test_the_table_on_disk_is_parsed_once_for_all_lines_of_a_document(acct, monkeypatch):
    seen, real = [], unit_code._disk_rows
    monkeypatch.setattr(unit_code, "_disk_rows", lambda path: seen.append(path) or real(path))
    done = _buy(acct, _purchase([_line(f"ของใหม่ {i}") for i in range(12)], supplier=_new_supplier(), payload_version=32))
    assert done.ok, done.error
    assert len(_rows(acct, "ISTAB", TABTYP="20", TYPDES=PACK)) == 1
    assert len(seen) <= 3   # 写前核一遍、记录一遍、写完读回一遍


def test_codes_never_repeat_one_that_was_ever_used(acct):
    used = set(unit_code.legal_codes(acct))
    rec = W.Recorder(acct)
    with W.recording(rec):
        made = unit_code.create_missing(acct, [{"unit": name, unit_code.NEW: True} for name in ("แพ็ค", "แพค", "พวง", "Pack", "PK", "ถาดใหญ่")], rec)
    assert len(made) == len(set(made)) and not set(made) & used


def test_the_version_is_reported():
    assert payload_contract.NEW_UNIT_PAYLOAD_VERSION == 32 == max(payload_contract.SUPPORTED_PAYLOAD_VERSIONS)
