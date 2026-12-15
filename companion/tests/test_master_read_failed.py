# -*- coding: utf-8 -*-
"""主档读不到要如实失败，不报成「读出来是空的」（12-14 K）。

线上（正式租户，12-14 12:52，CC 桌面版 1.12.27）：服务端排了一次重读账套资料，一台电脑领走、回报成功，科目表 / 客户 / 商品全是
0 条；同一时段这台电脑对同一本账套的写入连续 waiting_lock（Express 正占着）。读主档的几处都「best-effort」：表打不开、读到一半出错、
表文件看不见都吞成空表，服务端拿空表盖掉了好的资料，引导卡把 25 张票卡在「读不到科目表」。

这里在合成账套上模拟 Express 占着表（打开时共享冲突、读到一半锁冲突）与账套目录够不着，核：

- 旧行为（:func:`_old_catalog`，照 1.12.27 的吞法）是「成功 + 0 条」；
- 新行为：商品 / 客户 / 供应商 / 科目表读不到抛 ``MasterReadFailed``、带原因码；按需重读（``catalog_refresh``）回失败与原因码、不交这一份；
  科目表读不到回 None（心跳不上报，服务端留着上一份）；
- 表在、打得开、确实 0 行的照实报空（区分「读不到」与「空表」）。
"""
import sys
import time
from pathlib import Path

import dbf
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import _synth_account  # noqa: E402

from companion import account_probe  # noqa: E402
from companion import catalog_probe as CP  # noqa: E402
from companion import catalog_refresh  # noqa: E402
from companion import dbf_schema as S  # noqa: E402


class _Sharing(OSError):
    """Windows 的共享冲突（ERROR_SHARING_VIOLATION 32）：Express 独占打开着这张表。"""
    winerror = 32


class _LockViolation(OSError):
    """Windows 的锁冲突（ERROR_LOCK_VIOLATION 33）：读到 Express 锁着的那一段。"""
    winerror = 33


@pytest.fixture
def book(tmp_path):
    return _synth_account.build(tmp_path / "70EXP" / "test")


def _add(folder, table, **row):
    t = dbf.Table(str(Path(folder) / f"{table}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        t.append(row)
    finally:
        t.close()


@pytest.fixture
def filled(book):
    _add(book, "STMAS", STKCOD="P1", STKDES="น้ำมัน", STKTYP="0")
    _add(book, "ARMAS", CUSCOD="C1", CUSNAM="ลูกค้า", TAXID="0105561214020", ORGNUM=0)
    _add(book, "APMAS", SUPCOD="S1", SUPNAM="ปั๊ม", TAXID="0105561214071", ORGNUM=2161)
    return book


def _hold_on_open(monkeypatch, tables):
    """这几张表打开时共享冲突（Express 独占打开）。"""
    real = dbf.Table.open

    def open_(self, *args, **kwargs):
        if Path(str(self.filename)).stem.upper() in tables:
            raise _Sharing(13, "The process cannot access the file because it is being used by another process")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(dbf.Table, "open", open_)


def _hold_mid_read(monkeypatch, tables):
    """这几张表读到一半锁冲突（读到 Express 正锁着的那一段）。"""
    real = S.all_rows

    def rows(table):
        if Path(str(table.filename)).stem.upper() in tables:
            raise _LockViolation(13, "The process cannot access the file because another process has locked a portion")
        yield from real(table)

    monkeypatch.setattr(S, "all_rows", rows)


def _old_catalog(folder):
    """1.12.27 的吞法（逐块 try/except → 空表）：用同一组 probe 复现旧行为，作对照。"""
    out = {}
    for key, probe in (("products", lambda: CP.probe_products(folder)[0]), ("customers", lambda: CP.probe_customers(folder)),
                       ("suppliers", lambda: CP.probe_suppliers(folder))):
        try:
            out[key] = probe()
        except Exception:
            out[key] = []
    try:
        out["accounts"] = [row.code for row in account_probe.probe_chart_of_accounts(folder)]
    except Exception:
        out["accounts"] = []
    return out


def test_readable_book_reports_its_rows(filled):
    found = CP.catalog_payload(filled)
    assert [row["code"] for row in found["products"]] == ["P1"]
    assert [row["code"] for row in found["customers"]] == ["C1"]
    assert [row["code"] for row in found["suppliers"]] == ["S1"]
    assert isinstance(account_probe.chart_accounts_payload(filled), list)  # 读得到：列表（不是 None）


def test_empty_but_readable_tables_are_reported_empty(book):
    # 表在、打得开、确实 0 行：照实报空（不是读不到）
    found = CP.catalog_payload(book)
    assert (found["products"], found["customers"], found["suppliers"]) == ([], [], [])


@pytest.mark.parametrize("hold", [_hold_on_open, _hold_mid_read], ids=["exclusive-open", "lock-mid-read"])
@pytest.mark.parametrize("table", ["STMAS", "ARMAS", "APMAS"])
def test_a_held_master_table_fails_with_locked_instead_of_zero_rows(filled, monkeypatch, hold, table):
    hold(monkeypatch, {table})
    old = _old_catalog(filled)
    key = {"STMAS": "products", "ARMAS": "customers", "APMAS": "suppliers"}[table]
    assert old[key] == []  # 旧行为：读不到吞成 0 条，照样当成功交上去
    with pytest.raises(CP.MasterReadFailed) as caught:
        CP.catalog_payload(filled)
    assert (caught.value.code, caught.value.table) == (CP.ERR_TABLE_LOCKED, table)


@pytest.mark.parametrize("hold", [_hold_on_open, _hold_mid_read], ids=["exclusive-open", "lock-mid-read"])
def test_a_held_item_account_table_does_not_fail_the_masters(filled, monkeypatch, hold):
    # 存货科目组 ISACC 不是主档：被占着时商品照报（非库存品这次不带科目），不把整份主档判成读不到（代码审查 12-15）
    hold(monkeypatch, {"ISACC"})
    found = CP.catalog_payload(filled)
    assert [row["code"] for row in found["products"]] == ["P1"]
    assert [row["code"] for row in found["suppliers"]] == ["S1"]


@pytest.mark.parametrize("hold", [_hold_on_open, _hold_mid_read], ids=["exclusive-open", "lock-mid-read"])
def test_a_held_chart_is_not_reported_as_an_empty_chart(filled, monkeypatch, hold):
    hold(monkeypatch, {"GLACC"})
    assert _old_catalog(filled)["accounts"] == []  # 旧行为：科目表 0 条
    failures: list = []
    assert account_probe.chart_accounts_payload(filled, failures) is None
    assert [(failure.code, failure.table) for failure in failures] == [(CP.ERR_TABLE_LOCKED, "GLACC")]


def test_an_unreachable_book_fails_as_unreachable(tmp_path):
    gone = tmp_path / "S" / "2569" / "EXP69" / "69SINCER"  # 盘符没映射 / 网络盘没连上：目录列不出
    with pytest.raises(CP.MasterReadFailed) as caught:
        CP.catalog_payload(gone)
    assert caught.value.code == CP.ERR_UNREACHABLE
    failures: list = []
    assert account_probe.chart_accounts_payload(gone, failures) is None
    assert failures[0].code == CP.ERR_UNREACHABLE


def _refresh(path):
    catalog_refresh._reset_for_tests()
    catalog_refresh.request_target_catalog(path)
    deadline, result = time.time() + 5, (None, 0.0)
    while time.time() < deadline and not result[1]:
        result = catalog_refresh.request_target_catalog(path)
        time.sleep(0.01)
    return result


def test_the_requested_reread_fails_with_the_reason_and_hands_in_nothing(filled, monkeypatch):
    # 线上那条路：服务端排的「重读这本账套资料」→ 电脑读 → 回执。Express 占着时不交空表、回失败与原因码
    _hold_mid_read(monkeypatch, {"STMAS"})
    payload, done = _refresh(str(filled))
    assert payload is None and done > 0
    assert catalog_refresh.target_refresh_error(str(filled), newer_than=done - 1) == CP.ERR_TABLE_LOCKED


def test_the_requested_reread_still_hands_in_a_readable_book(filled):
    payload, done = _refresh(str(filled))
    assert done > 0 and [row["code"] for row in payload["catalog"]["products"]] == ["P1"]
    assert isinstance(payload["accounts"], list)


def test_the_masters_export_retries_instead_of_handing_in_an_empty_chart(filled, monkeypatch):
    # 同类：按需读整套主档（express_masters，ERP 按整份结果换掉上一份）。副本里有 GLACC 却读不出：整份重读、不交空科目表
    from companion import express_masters, express_read

    _hold_mid_read(monkeypatch, {"GLACC"})
    with pytest.raises(express_read._Unreadable):
        express_masters._facts(Path(filled))
    monkeypatch.undo()
    (Path(filled) / "GLACC.DBF").unlink()  # 真没有科目表的账套：照旧不带科目表（不是读不到）
    assert express_masters._facts(Path(filled))["accounts"] == []


def test_the_routine_scan_hands_in_nothing_and_waits_before_reading_again(filled, monkeypatch):
    # 心跳那次读不到：不带目录（不报空表），10 分钟内不再每拍整读
    _hold_mid_read(monkeypatch, {"ARMAS"})
    catalog_refresh._reset_for_tests()
    started = []
    real = catalog_refresh._scan
    monkeypatch.setattr(catalog_refresh, "_scan", lambda key, path: started.append(path) or real(key, path))
    catalog_refresh.request_catalog(str(filled))
    deadline = time.time() + 5
    while time.time() < deadline and catalog_refresh._refreshes[catalog_refresh._key(str(filled))].running:
        time.sleep(0.01)
    assert catalog_refresh.request_catalog(str(filled)) == (None, 0.0)
    assert len(started) == 1  # 读不到之后这一阵不再起读
    monkeypatch.setattr(catalog_refresh, "_RETRY_AFTER_FAILURE_S", 0.0)
    catalog_refresh.request_catalog(str(filled))
    assert len(started) == 2
