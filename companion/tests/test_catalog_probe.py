"""catalog_probe 目录 + 记账指纹 + 存货科目组候选上报测试 · 合成 VFP 表 · 不依赖真账。

覆盖:商品 kind 派生(STKTYP=0→stock 其它→non_stock)+ stock_master_count / 客户三字段 /
指纹动库存行占比(MREMBAL 非零=moving)/ 缺表全空不抛 /
ISACC 候选(fit 判据与 stock_template 同一份 · 排序 · 固定资产组不列 · 只报 fit 且限量)。
"""

from __future__ import annotations

import sys
from pathlib import Path

import dbf
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import _synth_account  # noqa: E402
from account_rules_fixture import isinfo  # noqa: E402

from companion import catalog_probe as CP  # noqa: E402
from companion import dbf_schema as S  # noqa: E402

# 取自 70EXP 真账套 ISACC:(ACCTYP, ACCCOD, ACCDES, 存货科目, 成本科目)。
# 前两条是真存货组,后两条是这套账里真实存在的"看着像库存、其实是费用/固定资产"。
_ISACC = (
    ("S", "ST01", "ST01", "11-04-02-00", "51-01-00-00"),
    ("S", "ST10", "สินค้าสำเร็จรูป\xa0น้ำมันเครื่อง", "11-04-04-00", "51-01-00-00"),
    ("S", "ST02", "ST02", "52-08-00-00", "51-01-00-00"),  # ค่าใช้จ่าย-ส่งเสริมการขาย
    ("S", "ST06", "ST06", "14-01-03-00", "51-01-00-00"),  # อุปกรณ์สำนักงาน
    ("F", "FA02", "FA02  อุปกรณ์สำนักงาน", "14-01-03-00", "53-03-05-02"),  # 固定资产组
)


@pytest.fixture
def acct(tmp_path):
    d = tmp_path / "acct"
    d.mkdir()
    for name, spec in S.TABLE_SPECS.items():
        t = dbf.Table(str(d / f"{name}.DBF"), spec, codepage=S.CODEPAGE, dbf_type=S.DBF_TYPE)
        t.open(dbf.READ_WRITE)
        t.close()
    return d


@pytest.fixture
def chart(tmp_path):
    """带真账套 GLACC 科目树的合成账套 + 70EXP 的 ISACC 组(候选判定要靠这两张)。"""
    d = _synth_account.build(tmp_path / "70EXP" / "test")
    for typ, code, des, inv, cogs in _ISACC:
        _add(
            d,
            "ISACC",
            ACCTYP=typ,
            ACCCOD=code,
            ACCDES=des,
            METHOD="A",
            ACCNUM01=inv,
            ACCNUM02=cogs,
        )
    return d


def _add(d, table, **fields):
    t = dbf.Table(str(d / f"{table}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        t.append(fields)
    finally:
        t.close()


def test_products_kind_and_stock_count(acct):
    _add(acct, "STMAS", STKCOD="0001", STKDES="สินค้าคงคลัง", STKTYP="0")  # 库存
    _add(acct, "STMAS", STKCOD="PN001", STKDES="ค่าบริการ", STKTYP="3")  # 非库存
    prods, stock_n = CP.probe_products(acct)
    assert stock_n == 1
    kinds = {p["code"]: p["kind"] for p in prods}
    assert kinds["0001"] == "stock"
    assert kinds["PN001"] == "non_stock"


def test_customers(acct):
    _add(acct, "ARMAS", CUSCOD="C001", CUSNAM="บริษัท เอบีซี", TAXID="0105546015062")
    _add(
        acct,
        "ARMAS",
        CUSCOD="C002",
        CUSNAM="บริษัท เอบีซี (สาขา)",
        TAXID="0105546015062",
        ORGNUM=18,
    )
    custs = CP.probe_customers(acct)
    assert custs == [
        {
            "code": "C001",
            "name": "บริษัท เอบีซี",
            "tax_id": "0105546015062",
            "branch": "00000",
            "srv": "0",
            "cash": "0",  # 没有赊销历史（service_vat，11-12 晚）
        },
        {
            "code": "C002",
            "name": "บริษัท เอบีซี (สาขา)",
            "tax_id": "0105546015062",
            "branch": "00018",
            "srv": "0",
            "cash": "0",
        },
    ]


def test_fingerprint_moving_vs_static(acct):
    _add(acct, "STCRD", STKCOD="0001", MREMBAL=5.0)  # 动库存(余额非零)
    _add(acct, "STCRD", STKCOD="PN001", MREMBAL=0)  # 不动库存
    lines, moving = CP.probe_stcrd_fingerprint(acct)
    assert lines == 2
    assert moving == 1


def test_department_usage_counts_recent_live_documents_by_kind(acct):
    # 12-15：近 12 个月有效单按单种数部门（含 PEARNLY 写的、不含作废、不含一年前的），空 = 没填
    import datetime as dt

    today = dt.date(2026, 12, 15)
    for number, (rectyp, dep, stat, day) in enumerate((("3", "SUTI", "N", dt.date(2026, 12, 1)), ("3", "SUTI", "N", dt.date(2026, 6, 1)),
                                   ("3", "", "N", dt.date(2026, 11, 1)), ("3", "SUTI", "C", dt.date(2026, 11, 1)),
                                   ("3", "MIN", "N", dt.date(2025, 6, 1)), ("1", "", "N", dt.date(2026, 10, 1)))):
        _add(acct, "ARTRN", RECTYP=rectyp, DEPCOD=dep, DOCSTAT=stat, DOCDAT=day, DOCNUM=f"IV{number}")
    _add(acct, "APTRN", RECTYP="3", DEPCOD="MIN", DOCSTAT="N", DOCDAT=dt.date(2026, 12, 1), DOCNUM="R1")
    found = CP.probe_department_usage(acct, today=today)
    assert found == {"IV": {"SUTI": 2, "": 1}, "HS": {"": 1}, "RR": {"MIN": 1}, "HP": {}}


def test_catalog_payload_shape(acct):
    _add(acct, "STMAS", STKCOD="0001", STKDES="x", STKTYP="0")
    _add(acct, "STCRD", STKCOD="0001", MREMBAL=1.0)
    pay = CP.catalog_payload(acct)
    assert set(pay) == {"products", "customers", "suppliers", "departments", "warehouses", "fingerprint",
                        "isacc_candidates", "department_usage", "truncated", "payment_types", "receipt_types"}  # 这本没有 ISINFO：不带现金科目
    assert pay["fingerprint"] == {
        "stock_master_count": 1,
        "stcrd_lines": 1,
        "stcrd_lines_moving_stock": 1,
    }
    assert pay["isacc_candidates"] == []  # 没配存货科目组 → 诚实报空,不编一个


def test_missing_master_tables_fail_with_a_reason_and_optional_ones_stay_empty(tmp_path):
    # 12-14 K：主档三张读不到不能当成「读出来是空的」：目录在、表不在 → MISSING；目录够不着 → UNREACHABLE
    empty = tmp_path / "none"
    empty.mkdir()
    for probe, table in ((CP.probe_products, "STMAS"), (CP.probe_customers, "ARMAS"), (CP.probe_suppliers, "APMAS")):
        with pytest.raises(CP.MasterReadFailed) as caught:
            probe(empty)
        assert (caught.value.code, caught.value.table) == (CP.ERR_TABLE_MISSING, table)
    with pytest.raises(CP.MasterReadFailed) as caught:
        CP.probe_products(tmp_path / "unmapped")
    assert caught.value.code == CP.ERR_UNREACHABLE
    with pytest.raises(CP.MasterReadFailed):
        CP.catalog_payload(empty)
    # 其余几块照旧：表不在给空
    assert CP.probe_stcrd_fingerprint(empty) == (0, 0)
    assert CP.probe_isacc_candidates(empty) == []
    assert CP.probe_departments(empty) == []


def test_suppliers_and_departments_are_reported(acct):
    # 2026-09-28 压测:同税号多个供应商档要让会计选一次;部门(ISTAB TABTYP=50)账套设置里选一次
    _add(acct, "APMAS", SUPCOD="B004", SUPNAM="BANGCHAK", TAXID="0105536080112", ORGNUM=0)
    _add(acct, "ISTAB", TABTYP="50", TYPCOD="SUTI", TYPDES="สาขาที่ 1")
    _add(acct, "ISTAB", TABTYP="20", TYPCOD="ชด", TYPDES="ชุด")
    # srv：这家在本账套赊购单上的服务品进项税口径串，这本没有赊购历史记 "0"（service_vat，10-29）；
    # ivt：小票税额抵不抵进项的口径串，没有带税额的进货单记 "0"（input_vat，12-03）
    assert CP.probe_suppliers(acct) == [{"code": "B004", "name": "BANGCHAK", "tax_id": "0105536080112",
                                          "branch": "00000", "srv": "0", "ivt": "0"}]
    assert CP.probe_departments(acct) == [{"code": "SUTI", "name": "สาขาที่ 1"}]


def test_isacc_candidates_fit_matches_real_chart_facts(chart):
    """70EXP 事实:ST01/ST10 是存货组,ST02(费用)/ST06(固定资产)不是。"""
    fit = {c["code"]: c["fit"] for c in CP.probe_isacc_candidates(chart)}
    assert fit == {"ST01": True, "ST10": True, "ST02": False, "ST06": False}


def test_isacc_candidates_carry_account_names_and_usage(chart):
    _stock(chart, "OIL01", "ST01")
    for i in range(3):
        _stock(chart, f"ENG0{i}", "ST10")
    _add(chart, "STMAS", STKCOD="SRV1", STKDES="ค่าบริการ", STKTYP="3", ACCCOD="ST10")
    top = CP.probe_isacc_candidates(chart)[0]
    assert top == {
        "code": "ST10",  # fit 优先 + used_by 最多 → 排头
        "desc": "สินค้าสำเร็จรูป น้ำมันเครื่อง",  # NBSP 归一成普通空格
        "inv_acc": "11-04-04-00",
        "inv_acc_name": "สินค้าสำเร็จรูป(น้ำมันเครื่อง)",
        "cogs_acc": "51-01-00-00",
        "cogs_acc_name": "ต้นทุนสินค้าเพื่อขาย",
        "used_by": 3,  # 只数 STKTYP=0,那条服务档不算
        "fit": True,
    }


def test_isacc_candidates_rank_fit_over_usage(chart):
    """在用的多但判据不过 → 仍排在没人用的合格组之后:不合格的组不该诱人选。"""
    for i in range(5):
        _stock(chart, f"PROMO{i}", "ST02")
    codes = [c["code"] for c in CP.probe_isacc_candidates(chart)]
    assert codes == ["ST01", "ST10", "ST02", "ST06"]  # 并列 fit 保持 ISACC 物理行序


def test_fixed_asset_groups_are_not_offered(chart):
    assert "FA02" not in {c["code"] for c in CP.probe_isacc_candidates(chart)}


def test_payload_reports_only_fit_candidates_capped(chart):
    for i in range(25):  # 25 个合格组,心跳只带得动 20 个
        _add(
            chart,
            "ISACC",
            ACCTYP="S",
            ACCCOD=f"S{i:03d}",
            ACCDES=f"S{i:03d}",
            METHOD="A",
            ACCNUM01="11-04-02-00",
            ACCNUM02="51-01-00-00",
        )
    got = CP.catalog_payload(chart)["isacc_candidates"]
    assert len(got) == CP._MAX_ISACC_CANDIDATES
    assert all(c["fit"] for c in got)


def _stock(acct, stkcod, acccod):
    _add(acct, "STMAS", STKCOD=stkcod, STKDES=stkcod, STKTYP="0", ACCCOD=acccod)


def test_account_refresh_finds_an_account_missing_from_the_cached_list(monkeypatch):
    # 2026-09-28:推送能写的 SINCTEST,按账套刷新却报「账套不可用」—— 缓存清单里没有它,改为直接读登录清单
    from types import SimpleNamespace

    from companion import account_probe, catalog_refresh, projection_refresh

    seen = {}
    monkeypatch.setattr(account_probe, "probe_account_sets", lambda root: [
        SimpleNamespace(path=r"\\Accserver\d$\ACCOUNT\70EXP\SINCTEST", writable=True)])
    monkeypatch.setattr(catalog_refresh, "request_target_catalog",
                        lambda path, newer_than: (seen.setdefault("path", path) and None, 0.0))
    monkeypatch.setattr(catalog_refresh, "target_refresh_error", lambda key, newer_than: "")
    state = {"master_refresh_received_at": 100.0}
    result = projection_refresh.collect_account(state, [], r"\\accserver\d$\account\70exp\sinctest", 101.0,
                                                roots=[r"\\Accserver\d$\ACCOUNT\70EXP"])
    assert seen["path"] == r"\\Accserver\d$\ACCOUNT\70EXP\SINCTEST"
    assert result[3] != "ERR_ACCOUNT_SET_UNAVAILABLE"
    missing = projection_refresh.collect_account(state, [], r"\\x\none", 101.0, roots=[r"\\Accserver\d$\ACCOUNT\70EXP"])
    assert missing[3] == "ERR_ACCOUNT_SET_UNAVAILABLE"


def test_an_empty_rescan_keeps_the_last_account_sets():
    # 2026-09-28 录制：登记表一时打不开，心跳连续报 0 个账套
    from src.companion import projection_refresh

    state = {"reported_account_sets": [{"path": r"S:\\EXP\\ACME", "writable": True}]}
    projection_refresh.apply_endpoint_snapshot(state, {"account_sets": [], "accounts": [{"code": "1"}]}, 2.0)
    assert state["reported_account_sets"] == [{"path": r"S:\\EXP\\ACME", "writable": True}]
    assert state["reported_accounts"] == [{"code": "1"}]
    projection_refresh.apply_endpoint_snapshot(state, {"account_sets": [{"path": "B"}], "accounts": []}, 3.0)
    assert state["reported_account_sets"] == [{"path": "B"}]


def test_the_last_scanned_account_sets_are_used_until_this_start_finishes_scanning():
    # 2026-09-28 真机复测：刚启动几分钟没有清单，按账套刷新带回的主档服务端认不出
    from src.companion import projection_refresh

    scanned = {"reported_account_sets": [{"path": "A", "writable": True}]}
    projection_refresh.save_account_sets(scanned, "p1")
    started = {}
    projection_refresh.load_account_sets(started, "p1")
    assert started["reported_account_sets"] == [{"path": "A", "writable": True}]
    fresh = {}
    projection_refresh.load_account_sets(fresh, "other")
    assert "reported_account_sets" not in fresh


def test_warehouses_mark_main_and_the_ones_in_use(acct):
    # 1.12.18 Cowork 选仓：代码表全部仓 + 主仓；STCRD 动库存的行出现过的仓与主仓标 used（只有它们 ≥ 2 才让人选）
    isinfo(acct, MAINLOC="01")
    _add(acct, "ISTAB", TABTYP="21", TYPCOD="01", TYPDES="คลังหลัก")
    _add(acct, "ISTAB", TABTYP="21", TYPCOD="02", TYPDES="คลัง 2")
    _add(acct, "ISTAB", TABTYP="21", TYPCOD="30", TYPDES="\xa0สาขา")
    _add(acct, "ISTAB", TABTYP="50", TYPCOD="SUTI", TYPDES="แผนก")
    _add(acct, "STCRD", STKCOD="0001", LOCCOD="30", POSOPR="0", MREMBAL=5.0)  # 进货动库存、进了 30 仓
    _add(acct, "STCRD", STKCOD="PN001", LOCCOD="02", POSOPR="9", MREMBAL=0)  # 不动库存的行不算 02 在用
    _add(acct, "STCRD", STKCOD="0001", LOCCOD="40", POSOPR="3", MREMBAL=2.0)  # 只调拨进过的 40 仓不算（Cowork 不推调拨）
    _add(acct, "ISTAB", TABTYP="21", TYPCOD="40", TYPDES="โอน")
    pay = CP.catalog_payload(acct)
    assert pay["warehouses"] == [
        {"code": "01", "name": "คลังหลัก", "main": "1", "used": "1"},
        {"code": "02", "name": "คลัง 2"},
        {"code": "30", "name": "สาขา", "used": "1"},
        {"code": "40", "name": "โอน"},
    ]


def test_warehouses_list_a_main_location_missing_from_the_code_table(acct):
    # 主仓不在代码表里（少见）：照样列上，写入不带仓码就是写它
    isinfo(acct, MAINLOC="1001")
    _add(acct, "ISTAB", TABTYP="21", TYPCOD="01", TYPDES="A")
    assert CP.probe_warehouses(acct) == [{"code": "1001", "name": "", "main": "1", "used": "1"},
                                         {"code": "01", "name": "A"}]


def test_warehouses_left_out_when_stcrd_cannot_be_read(acct, monkeypatch):
    # 读坏了不报空表冒充「没有仓」：不带这个键，云端当旧版照写主仓
    def broken(_dir):
        raise OSError("locked")

    monkeypatch.setattr(CP, "_scan_stcrd", broken)
    assert "warehouses" not in CP.catalog_payload(acct)


def test_a_group_without_a_cost_of_sales_account_is_reported_unfit(chart):
    """11-20：69EXP\\TEST 有个组只配了存货科目、没配销货成本科目，选了它写账就停在 STOCK_IN_FAILED（缺存货 / COGS 科目）。
    合格判据与写账同一份（存货科目过建档那关，且存货、销货成本科目都在），这种组标不合格。1.12.23 起 CC 照报全部组、
    不合格的排在合格的后面（服务端出卡与保存只认合格的，主会话 11-20），所以它在上报里、带 fit=False。"""
    _add(chart, "ISACC", ACCTYP="S", ACCCOD="ST11", ACCDES="ไม่มีต้นทุนขาย", METHOD="A",
         ACCNUM01="11-04-04-00", ACCNUM02="")
    fit = {c["code"]: c["fit"] for c in CP.probe_isacc_candidates(chart)}
    assert fit["ST11"] is False and fit["ST10"] is True
    reported = CP.catalog_payload(chart)["isacc_candidates"]
    assert {c["code"]: c["fit"] for c in reported}["ST11"] is False
    first_unfit = next(i for i, c in enumerate(reported) if not c["fit"])
    assert all(not c["fit"] for c in reported[first_unfit:])


def test_has_department_reads_only_the_department_table(acct):
    """部门码在不在这份账套的部门表（ISTAB TABTYP 50）。12-18 起直写不再读本机默认部门（`worker` 只认载荷），这里只守读表本身。"""
    _add(acct, "ISTAB", TABTYP="50", TYPCOD="SUTI", TYPDES="แผนก")
    _add(acct, "ISTAB", TABTYP="21", TYPCOD="GONE", TYPDES="คลัง")  # 同码的仓不算部门
    assert CP.has_department(acct, "SUTI") is True and CP.has_department(acct, "GONE") is False


def test_the_write_check_is_the_reported_fit_for_every_group(chart, monkeypatch):
    """接缝（主会话 11-23）：CC 只有一份「这个组能不能用」的判据。心跳上报的 fit 与写账建档的核对（人选的、记住的、
    按众数挑的都一样）对同一个组结果一致：上报合格的写得进，上报不合格的停在 STOCK_ACC_GROUP_UNFIT 由服务端重问。"""
    from companion import stock_template as ST

    _add(chart, "ISACC", ACCTYP="S", ACCCOD="ST11", ACCDES="ไม่มีต้นทุนขาย", METHOD="A",
         ACCNUM01="11-04-04-00", ACCNUM02="")
    reported = {c["code"]: c["fit"] for c in CP.catalog_payload(chart)["isacc_candidates"]}
    assert True in reported.values() and False in reported.values()
    for code, fit in reported.items():
        try:
            ST.assert_usable_group(chart, code)
            writable = True
        except ST.InventoryAccountUnfit:
            writable = False
        assert writable is fit, code
    calls = []
    monkeypatch.setattr(ST, "assert_usable_group", lambda d, c: calls.append(c))
    CP._fits_inventory(chart, "ST10")
    assert calls == ["ST10"]  # 上报 fit 就是调写账那一个函数，不另写一套


def test_isacc_and_glacc_are_read_once_per_entry_call_however_many_groups(chart, monkeypatch):
    """catalog_report 每个科目组都问 ``stock_template.assert_usable_group``（12-11 BIGA：每组都重开重扫 ISACC / GLACC）：入口一次调用内
    两张表各只读一次，读的次数与组数无关；判据结论与不缓存时相同。"""
    monkeypatch.setattr(S, "_local_copy", lambda _name: False)   # 测试账套在临时目录：照网络盘计量
    plain = {c["code"]: c["fit"] for c in CP.probe_isacc_candidates(chart)}

    def reads():
        before = S.meter_snapshot()
        with S.reuse_reads():
            got = {c["code"]: c["fit"] for c in CP.probe_isacc_candidates(chart)}
        meter = S.meter_since(before)
        return got, {key: cell["reads"] for key, cell in meter.items()
                     if key.split("@")[0] in ("ISACC", "GLACC") and "@stock_" in key}

    got, few = reads()
    assert got == plain and few
    for i in range(12):
        _add(chart, "ISACC", ACCTYP="S", ACCCOD=f"S{i:03d}", ACCDES=f"S{i:03d}", METHOD="A",
             ACCNUM01="11-04-02-00", ACCNUM02="51-01-00-00" if i % 2 else "")
    got, many = reads()
    assert len(got) == len(plain) + 12 and many == few
    assert got == {c["code"]: c["fit"] for c in CP.probe_isacc_candidates(chart)}
    assert [got[f"S{i:03d}"] for i in range(3)] == [False, True, False]   # 没配成本科目的组不合格


def test_the_unit_table_is_reported_like_the_full_read_and_left_out_when_it_cannot_be_read(acct, monkeypatch):
    """12-22：随单新建的库存物料定不出单位时让人选，选项 = 这本账的单位表（代码、名称、简称，与 ERP 整读同形状）；读不到不带这个键。"""
    from companion import unit_code

    assert "units" not in CP.catalog_payload(acct)  # 空表 = 没读到
    for code, short, name in (("ถง", "ถง", "ถัง"), ("CT", "", "หีบ")):
        _add(acct, "ISTAB", TABTYP="20", TYPCOD=code, SHORTNAM=short, TYPDES=name)
    _add(acct, "ISTAB", TABTYP="21", TYPCOD="01", TYPDES="คลัง")
    units = CP.catalog_payload(acct)["units"]
    assert units == [{"code": "ถง", "name": "ถัง", "short": "ถง"}, {"code": "CT", "name": "หีบ", "short": ""}]
    assert [row["code"] for row in units] == unit_code.legal_codes(acct)

    def broken(_dir):
        raise OSError("locked")

    monkeypatch.setattr(CP, "probe_units", broken)
    assert "units" not in CP.catalog_payload(acct)


def test_stock_items_report_their_own_units_and_nothing_that_says_nothing(acct):
    """D-44：服务端拿它判票面单位是不是这件物料的单位。空的、与库存单位同码且换算 1 的不带；非库存品不带。"""
    _add(acct, "STMAS", STKCOD="A", STKDES="a", STKTYP="0", QUCOD="ชน", SQUCOD="กล", SFACTOR=12.0, PQUCOD="ชน", PFACTOR=1.0)
    _add(acct, "STMAS", STKCOD="B", STKDES="b", STKTYP="0", QUCOD="ชน", SQUCOD="ชน", SFACTOR=30.0, PQUCOD="ลง", PFACTOR=1.0)
    _add(acct, "STMAS", STKCOD="C", STKDES="c", STKTYP="3", QUCOD="ชน", SQUCOD="กล", SFACTOR=12.0)
    rows = {row["code"]: {key: value for key, value in row.items() if key not in ("code", "name", "kind")}
            for row in CP.probe_products(acct)[0]}
    assert rows == {"A": {"unit": "ชน", "sale_unit": "กล", "sale_factor": "12"},
                    "B": {"unit": "ชน", "sale_unit": "ชน", "sale_factor": "30", "purchase_unit": "ลง"}, "C": {}}


def test_an_old_item_table_without_unit_columns_reports_items_as_before(tmp_path):
    class Old(dict):
        pass

    assert CP.item_units(lambda field: CP._gv(Old(STKCOD="A"), field)) == {}
    assert CP.item_units({"QUCOD": "ชน", "SQUCOD": "กล", "SFACTOR": "."}.get) == {"unit": "ชน", "sale_unit": "กล"}
    assert CP.item_units({"QUCOD": "ชน", "SQUCOD": "กล", "SFACTOR": 1e300}.get) == {"unit": "ชน", "sale_unit": "กล"}  # 一格坏数不挡整份目录
