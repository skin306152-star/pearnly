# -*- coding: utf-8 -*-
"""大账套的目录上报（12-22 限制整改 M1、M3）：主档与科目表读全并明说报全了；库存卡扫最近的，不是最老的。行数按真的来（2.5 万、15 万）。"""

from __future__ import annotations

import json
import struct
from types import SimpleNamespace

import dbf
import pytest

from companion import account_index, account_probe, catalog_probe as CP, dbf_schema as S, queue_client
from account_rules_fixture import isinfo
from test_catalog_probe import _add, acct  # noqa: F401  夹具


def _repeat(path, count: int, codes=None) -> None:
    """表里最后一行再抄 ``count`` 份（直接写字节，几十万行也只要一瞬间）；``codes=(栏, 格式)``：每份的编码不同。"""
    data = path.read_bytes()
    rows, head, width = struct.unpack("<IHH", data[4:12])
    body, last = data[:head + rows * width], data[head + (rows - 1) * width:head + rows * width]
    if codes is None:
        extra = last * count
    else:
        name, form = codes
        table = dbf.Table(str(path), codepage=S.CODEPAGE)
        table.open(dbf.READ_ONLY)
        info = table._meta[name]
        table.close()
        from dbf.constants import END, START

        parts = []
        for index in range(count):
            row = bytearray(last)
            row[info[START]:info[END]] = (form % index).encode().ljust(info[END] - info[START])
            parts.append(bytes(row))
        extra = b"".join(parts)
    path.write_bytes(body[:4] + struct.pack("<I", rows + count) + body[8:] + extra + b"\x1a")


def test_every_product_customer_and_supplier_is_reported_and_said_to_be_whole(acct):
    _add(acct, "STMAS", STKCOD="P", STKDES="สินค้า", STKTYP="0")
    _add(acct, "ARMAS", CUSCOD="C", CUSNAM="ลูกค้า")
    _add(acct, "APMAS", SUPCOD="S", SUPNAM="ผู้ขาย")
    for table, field in (("STMAS", "STKCOD"), ("ARMAS", "CUSCOD"), ("APMAS", "SUPCOD")):
        _repeat(acct / f"{table}.DBF", 24999, (field, "K%05d"))
    for payload in (CP.catalog_payload(acct), CP.master_catalog_payload(acct)):
        assert {name: len(payload[name]) for name in ("products", "customers", "suppliers")} == \
            {"products": 25000, "customers": 25000, "suppliers": 25000}
        assert payload["products"][-1]["code"] == payload["customers"][-1]["code"] == payload["suppliers"][-1]["code"] == "K24998"
        assert payload["truncated"] == []


def test_a_catalog_too_big_for_one_report_is_cut_and_says_which(acct, monkeypatch):
    """大到服务端收不下：从最大的那张减、说明是哪张；不能让整个心跳报不上去。"""
    _add(acct, "STMAS", STKCOD="P", STKDES="สินค้า", STKTYP="0")
    _add(acct, "ARMAS", CUSCOD="C", CUSNAM="ลูกค้า")
    _add(acct, "APMAS", SUPCOD="S", SUPNAM="ผู้ขาย")
    _repeat(acct / "STMAS.DBF", 999, ("STKCOD", "K%05d"))
    monkeypatch.setattr(CP, "CATALOG_MAX_BYTES", 20000)
    payload = CP.catalog_payload(acct)
    assert payload["truncated"] == ["products"] and 200 < len(payload["products"]) < 1000
    assert len(payload["customers"]) == len(payload["suppliers"]) == 1
    assert sum(len(json.dumps(payload[k], ensure_ascii=False).encode()) for k in ("products", "customers", "suppliers")) <= 20000
    assert payload["fingerprint"]["stock_master_count"] == 1000   # 减的是上报的行，件数照实


def test_every_account_is_reported_and_a_chart_cut_by_an_older_version_is_read_again(acct):
    _add(acct, "GLACC", ACCNUM="1", ACCNAM="บัญชี", ACCTYP="0", STATUS="A", GROUP="1")
    _repeat(acct / "GLACC.DBF", 3999, ("ACCNUM", "%d"))
    rows = account_probe.chart_accounts_payload(acct)
    assert len(rows) == 4000 and rows[-1]["code"] == "3998"

    # 旧版存在本机索引里的那份截在 3000 行、文件没变：升级后不能照它当全的报
    account_index.INDEX.save()
    path = account_index.index_file()
    stored = json.loads(path.read_text(encoding="utf-8"))
    (entry,) = stored["charts"].values()
    entry[1] = entry[1][:3000]
    path.write_text(json.dumps(stored), encoding="utf-8")
    account_index.INDEX._reset_for_tests()
    assert account_probe.cached_chart(acct) == []
    assert len(account_probe.chart_accounts_payload(acct)) == 4000


@pytest.mark.parametrize("accounts, expected", [([{"code": "1"}], False), ([], False), (None, None)])
def test_the_report_says_the_chart_is_whole(accounts, expected):
    sent = []

    class Client:
        def post(self, _path, json=None, **_kwargs):
            sent.append(json)
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"message": {}})

    client = queue_client.QueueClient.__new__(queue_client.QueueClient)
    client._client, client._paths, client.cfg = Client(), {"heartbeat": "/x"}, SimpleNamespace(timeout=5)
    client.health(accounts=accounts)
    assert sent[0].get("accounts_truncated") is expected


def test_a_warehouse_opened_recently_counts_as_in_use(acct):
    """15 万行库存卡，新仓 03 只在最后 1 万行里：以前只看最老的 10 万行，03 判成不在用，不问就写主仓。"""
    isinfo(acct, MAINLOC="01")
    for code in ("01", "02", "03"):
        _add(acct, "ISTAB", TABTYP="21", TYPCOD=code, TYPDES=f"คลัง {code}")
    _add(acct, "STCRD", STKCOD="0001", LOCCOD="02", POSOPR="0", MREMBAL=5.0)
    _repeat(acct / "STCRD.DBF", 39999)
    _add(acct, "STCRD", STKCOD="0001", LOCCOD="01", POSOPR="0", MREMBAL=0)
    _repeat(acct / "STCRD.DBF", 99999)
    _add(acct, "STCRD", STKCOD="0001", LOCCOD="03", POSOPR="9", MREMBAL=5.0)
    _repeat(acct / "STCRD.DBF", 9999)

    payload = CP.catalog_payload(acct)
    assert {row["code"]: row.get("used") for row in payload["warehouses"]} == {"01": "1", "02": None, "03": "1"}
    # 记账方式按最近 10 万行的比例算（服务端只用这两个数的比例）
    assert (payload["fingerprint"]["stcrd_lines"], payload["fingerprint"]["stcrd_lines_moving_stock"]) == (100000, 10000)


def test_every_warehouse_and_department_in_the_code_table_is_reported(acct):
    """真实账套（库存卡 34 万行的那本）有 278 个仓，在用的排在第 200 个以后：以前列到 200 个就停。"""
    isinfo(acct, MAINLOC="01")
    _add(acct, "ISTAB", TABTYP="50", TYPCOD="D", TYPDES="แผนก")
    _repeat(acct / "ISTAB.DBF", 599, ("TYPCOD", "D%03d"))
    _add(acct, "ISTAB", TABTYP="21", TYPCOD="01", TYPDES="คลัง")
    _repeat(acct / "ISTAB.DBF", 299, ("TYPCOD", "W%03d"))
    _add(acct, "STCRD", STKCOD="0001", LOCCOD="W298", POSOPR="0", MREMBAL=5.0)
    payload = CP.catalog_payload(acct)
    assert len(payload["warehouses"]) == 300 and len(payload["departments"]) == 600
    assert [row["code"] for row in payload["warehouses"] if row.get("used")] == ["01", "W298"]


def test_stock_cards_are_not_scanned_again_until_they_change(acct, monkeypatch):
    _add(acct, "STCRD", STKCOD="0001", LOCCOD="02", POSOPR="0", MREMBAL=5.0)
    scans = []
    real = S.range_rows
    monkeypatch.setattr(S, "range_rows", lambda *a, **k: scans.append(1) or real(*a, **k))
    assert CP._scan_stcrd(acct) == CP._scan_stcrd(acct) == (1, 1, {"02"})
    assert len(scans) == 1
    _add(acct, "STCRD", STKCOD="0001", LOCCOD="03", POSOPR="0", MREMBAL=5.0)
    assert CP._scan_stcrd(acct) == (2, 2, {"02", "03"}) and len(scans) == 2
