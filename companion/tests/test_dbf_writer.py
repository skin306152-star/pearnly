"""DBF 直写器测试。

主体对**合成 VFP 表**(据 dbf_schema 建)跑 → 不依赖客户数据,CI 可跑:写一张 RR →
读回比字段 / 借贷平衡 / ISRUN+1 / 当日序号 / 白名单拒 / 备份回滚 / 幂等 / reindex 可见。

末尾一个 gold 比对(对真 DATAT 只读副本)验证我们的字段语义假设与 Express 实写一致;
无副本(env PEARNLY_DATAT_COPY 未设且默认路径不存在)则 skip。
"""

from __future__ import annotations

import os
import sys
from decimal import Decimal
from pathlib import Path

import dbf
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from companion import dbf_schema as S  # noqa: E402
from companion import dbf_writer as W  # noqa: E402

from _synth_account import seed_fiscal_year  # noqa: E402


def _payload(**over):
    p = {
        "doctype": "RR",
        "srv_vattyp": "accrual",  # 合成账套没有赊购历史：服务品进项税口径照人选过的（service_vat）
        "account_set": "DATAT",
        "docdate_be": "581231",
        "vat_period_be": "581201",
        "ref_no": "INV-9001",
        "supplier": {
            "code": "S001",
            "name": "บริษัท ปตท จำกัด",
            "tax_id": "0107544000108",
            "prename": "บริษัท",
            "supplier_new": False,
        },
        "vat_rate": 7.0,
        "base_amount": "388804.80",
        "vat_amount": "27216.34",
        "total_amount": "416021.14",
        "lines": [
            {"acc": "11-04-02-00", "side": "D", "amount": "388804.80", "desc": "ซื้อ"},
            {
                "acc": "11-05-04-01",
                "side": "D",
                "amount": "27216.34",
                "desc": "ภาษีซื้อ",
            },
            {
                "acc": "21-02-01-00",
                "side": "C",
                "amount": "416021.14",
                "desc": "เจ้าหนี้",
            },
        ],
    }
    p.update(over)
    return p


@pytest.fixture
def datat(tmp_path):
    """建空 DATAT 合成账套(…/70EXP/test),6 表齐。"""
    d = tmp_path / "70EXP" / "test"
    d.mkdir(parents=True)
    for name, spec in S.TABLE_SPECS.items():
        t = dbf.Table(
            str(d / f"{name}.DBF"), spec, codepage=S.CODEPAGE, dbf_type=S.DBF_TYPE
        )
        t.open(dbf.READ_WRITE)
        t.close()
    # 账套会计期间(余额表月桶的列号读它)。本模块的票是佛历 58xx = 公历 2015。
    seed_fiscal_year(d, 2015)
    return d


def _rows(d, name, **match):
    t = dbf.Table(str(d / f"{name}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        out = []
        for r in t:
            if all((r[k] or "").strip() == v for k, v in match.items()):
                out.append(r)
        return out
    finally:
        t.close()


# ── 所选账套目录闸(C2)──────────────────────────────────────
@pytest.mark.skipif(sys.platform != "win32", reason="Windows 路径 / 系统接口")
def test_account_dir_matches_selected(tmp_path):
    sel = tmp_path / "70EXP" / "test"
    assert W.account_dir_allowed(sel, str(sel))  # 目标 == 所选 → 放行
    assert not W.account_dir_allowed(tmp_path / "70EXP" / "PDATAT", str(sel))  # 目标 != 所选 → 拒
    assert not W.account_dir_allowed(sel, "")  # 缺所选 → fail-safe 拒
    # 归一:正斜杠/大小写差异仍匹配
    assert W.account_dir_allowed("//x/70EXP/test", r"\\x\70EXP\TEST")


def test_reject_write_to_dir_other_than_selected(datat, tmp_path):
    # 所选 = datat,写盘目标给了别的目录 → C2 闸拒(在落盘前返回,不碰 DBF)
    bad = tmp_path / "70EXP" / "PDATAT"
    bad.mkdir(parents=True)
    res = W.write_purchase(_payload(), bad, allowed_sets=("DATAT",),
                           selected_dir=str(datat), make_backup=False)
    assert not res.ok and res.error_code == W.ERR_ACCOUNT_DIR


def test_reject_write_when_no_selection(datat):
    # 缺所选(selected_dir 空)→ fail-safe 拒,绝不瞎写
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), make_backup=False)
    assert not res.ok and res.error_code == W.ERR_ACCOUNT_DIR


# ── V1 安全明细(采购 STCRD 直接科目行)──────────────────────
def _payload_items(**over):
    # 行合计 388804.80 = 税前额 → items_status=ok。
    p = _payload(
        items=[
            {"name": "น้ำมันดีเซล", "qty": "16000", "unit": "ลิตร",
             "unit_price": "24.3003", "amount": "388804.80"},
        ],
        items_status="ok",
        items_account="11-04-02-00",
    )
    p.update(over)
    return p


def test_purchase_detail_writes_stcrd_and_nxtseq(datat):
    res = W.write_purchase(_payload_items(), datat, allowed_sets=("DATAT",),
                           selected_dir=str(datat), make_backup=False)
    assert res.ok, res.error
    st = _rows(datat, "STCRD", DOCNUM=res.docnum)
    assert len(st) == 1
    ap = _rows(datat, "APTRN", DOCNUM=res.docnum)[0]
    assert (ap.NXTSEQ or "").strip() == "1"
    assert (st[0].STKCOD or "").strip() == "11-04-02-00"  # 挂采购科目
    assert (st[0].PEOPLE or "").strip() == "S001"  # 供应商码
    assert (st[0].STKDES or "").strip() == "น้ำมันดีเซล"
    # 直接记科目照 Express 原生:主档里有编码 = 科目码的非库存商品(3 型,ACCCOD 联到这个科目),行按非库存商品行写
    # (X 记净额、不动库存)。只写科目码、主档里没有这件商品时 Express 原生作废报 2101(11-02)
    assert float(st[0].XTRNVAL) == float(st[0].NETVAL) != 0.0
    item = _rows(datat, "STMAS", STKCOD="11-04-02-00")
    assert len(item) == 1 and (item[0].STKTYP or "").strip() == "3"
    link = _rows(datat, "ISACC", ACCCOD=(item[0].ACCCOD or "").strip())
    assert link and (link[0].ACCNUM01 or "").strip() == "11-04-02-00"


def test_purchase_with_detail_lines_is_written(datat):
    res = W.write_purchase(_payload_items(), datat, allowed_sets=("DATAT",),
                           selected_dir=str(datat), make_backup=False)
    assert res.ok, res.error


def test_purchase_items_not_ok_get_one_account_line_instead(datat):
    # 明细不可信（incomplete）：以前退回只有单头——Express 里「修改再存」会把这种单清零（11-24）；现在不用带来的行，补一行
    # 「编码 = 科目码」的服务品（``amount_only``）
    payload = _payload_items(items_status="incomplete")
    res = W.write_purchase(payload, datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert res.ok, res.error
    [line] = _rows(datat, "STCRD", DOCNUM=res.docnum)
    assert (line.STKCOD or "").strip() == payload["items_account"]


def _write_isinfo(d, company):
    t = dbf.Table(str(d / "ISINFO.DBF"), "THINAM C(40); TAXID C(15)",
                  codepage=S.CODEPAGE, dbf_type=S.DBF_TYPE)
    t.open(dbf.READ_WRITE)
    t.append({"THINAM": company})
    t.close()


def test_company_leg_rejects_mismatch(datat):
    # 三重一致性闸第三证:目录 ISINFO 公司 != 期望公司 → 拒(防同尾目录串账套)
    _write_isinfo(datat, "บริษัท ก จำกัด")
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",),
                           selected_dir=str(datat), expected_company="บริษัท ข จำกัด",
                           make_backup=False)
    assert not res.ok and res.error_code == W.ERR_COMPANY


def test_company_leg_passes_when_match(datat):
    _write_isinfo(datat, "บริษัท\xa0มานะชัยบริการ\xa0จำกัด")
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",),
                           selected_dir=str(datat),
                           expected_company="บริษัท มานะชัยบริการ จำกัด", make_backup=False)
    assert res.ok, res.error


# ── 主写入 + 读回 ───────────────────────────────────────────
def test_write_creates_all_rows(datat):
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert res.ok, res.error
    assert res.docnum == "RR581231-001"

    ap = _rows(datat, "APTRN", DOCNUM="RR581231-001")[0]
    assert (ap.RECTYP or "").strip() == "3"
    assert (ap.SUPCOD or "").strip() == "S001"
    assert (ap.REFNUM or "").strip() == "INV-9001"
    assert float(ap.AMOUNT) == 388804.80  # 税前
    assert float(ap.TOTAL) == 388804.80  # TOTAL=税前(Express 口径)
    assert float(ap.VATAMT) == 27216.34
    assert float(ap.NETAMT) == 416021.14  # 含税
    assert float(ap.REMAMT) == 416021.14  # RR 未付
    assert float(ap.PAYAMT) == 0.0 and float(ap.RCVAMT or 0) == 0.0
    assert ap.DOCDAT.year == 2015 and ap.DOCDAT.month == 12 and ap.DOCDAT.day == 31
    # 赊购价不含税 + Express GUI 自填、外部直写必补的可见性字段
    assert (ap.FLGVAT or "").strip() == "2"
    assert (ap.CMPLAPP or "").strip() == "N" and ap.CMPLDAT is None  # 还没付：不记完成（同原生，12-23）
    assert (ap.BILNUM or "").strip() == "~"
    assert (ap.SRV_VATTYP or "").strip() == "1"
    assert (ap.PVATPRORAT or "").strip() == "-"
    assert int(ap.ORGNUM or 0) == 0

    iv = _rows(datat, "ISVAT", DOCNUM="RR581231-001")[0]
    assert (iv.VATREC or "").strip() == "P"
    assert (iv.TAXID or "").strip() == "0107544000108"
    assert float(iv.AMT01) == 388804.80 and float(iv.VAT01) == 27216.34

    gj = _rows(datat, "GLJNL", VOUCHER="RR581231-001")[0]
    assert (gj.JNLTYP or "").strip() == "04"

    gi = _rows(datat, "GLJNLIT", VOUCHER="RR581231-001")
    by_seq = {(r.SEQIT or "").strip(): r for r in gi}
    assert set(by_seq) == {"0", "3", "6"}
    assert (by_seq["0"].ACCNUM or "").strip() == "11-04-02-00" and (
        by_seq["0"].TRNTYP or ""
    ).strip() == "0"
    assert (by_seq["3"].ACCNUM or "").strip() == "11-05-04-01" and (
        by_seq["3"].TRNTYP or ""
    ).strip() == "0"
    assert (by_seq["6"].ACCNUM or "").strip() == "21-02-01-00" and (
        by_seq["6"].TRNTYP or ""
    ).strip() == "1"
    assert float(by_seq["6"].AMOUNT) == 416021.14


def test_cash_purchase_hp(datat):
    res = W.write_purchase(
        _payload(doctype="HP", ref_no="HP-1"), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False
    )
    assert res.ok and res.docnum == "HP581231-001"
    ap = _rows(datat, "APTRN", DOCNUM="HP581231-001")[0]
    assert (ap.RECTYP or "").strip() == "1"  # 现购 HP=1
    assert (ap.FLGVAT or "").strip() == "1"  # 现单价含税 → AMOUNT=含税
    assert float(ap.AMOUNT) == 416021.14 and float(ap.NETVAL) == 388804.80
    assert float(ap.PAYAMT) == 416021.14 and float(ap.REMAMT) == 0.0  # 现购已付
    assert float(ap.RCVAMT) == 416021.14  # 同 Express 原生（12-23 D-26）
    assert (ap.CMPLAPP or "").strip() == "Y" and ap.CMPLDAT == ap.DOCDAT  # 现购当场付清
    assert float(ap.CSHPAY) == 416021.14
    # APBAL 按单别分桶:现购落 HP 月桶(BANKREC 真账反证),错挂 RR 桶=赊购月报虚高。
    ab = _rows(datat, "APBAL", SUPCOD="S001")[0]
    assert float(ab.HP12) == 416021.14
    assert float(ab.RR12 or 0) == 0.0


def test_gl_balanced(datat):
    W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    gi = _rows(datat, "GLJNLIT", VOUCHER="RR581231-001")
    dr = sum(Decimal(str(r.AMOUNT)) for r in gi if (r.TRNTYP or "").strip() == "0")
    cr = sum(Decimal(str(r.AMOUNT)) for r in gi if (r.TRNTYP or "").strip() == "1")
    assert dr == cr == Decimal("416021.14")


def test_journal_lines_carry_the_department_only_on_departmental_accounts(datat):
    # 真账:科目表「使用部门」= Y 的科目分录行带单据部门码,其余不带(69SINCER 进项 1702/1702 行)
    t = dbf.Table(str(datat / "GLACC.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"ACCNUM": "11-04-02-00", "ACCTYP": "0", "USEDEP": "Y", "STATUS": "A"})
    t.append({"ACCNUM": "11-05-04-01", "ACCTYP": "0", "USEDEP": "N", "STATUS": "A"})
    t.close()
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat),
                           make_backup=False, depcod="0008")
    assert res.ok
    deps = {(r.ACCNUM or "").strip(): (r.DEPCOD or "").strip() for r in _rows(datat, "GLJNLIT", VOUCHER="RR581231-001")}
    assert deps == {"11-04-02-00": "0008", "11-05-04-01": "", "21-02-01-00": ""}
    # 没选部门:分录一律不带
    res = W.write_purchase(_payload(ref_no="RR-NO-DEP"), datat, allowed_sets=("DATAT",), selected_dir=str(datat),
                           make_backup=False)
    assert res.ok
    assert all(not (r.DEPCOD or "").strip() for r in _rows(datat, "GLJNLIT", VOUCHER=res.docnum))


def test_department_reaches_header_tax_record_and_verify(datat):
    # 12-15:原生三张表都记部门(69SINCER 进项 ISVAT 151 行带 MIN),以前 ISVAT 这一栏没写;写完核对把部门纳入
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat),
                           make_backup=False, depcod="MIN")
    assert res.ok
    assert (_rows(datat, "APTRN", DOCNUM=res.docnum)[0].DEPCOD or "").strip() == "MIN"
    assert [(r.DEPCOD or "").strip() for r in _rows(datat, "ISVAT", DOCNUM=res.docnum)] == ["MIN"]
    assert "department" not in res.verify["fields"]


def test_no_department_ignores_the_book_default(datat):
    # 载荷 24 的「不记部门」(worker 交哨兵 NO_DEPARTMENT):单据簿设了默认部门也不带,三张表都空;核对按空比
    from companion import account_rules

    t = dbf.Table(str(datat / "ISRUN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"DOCTYP": "RR", "PREFIX": "RR", "DOCNUM": "0000001", "JNLTYP": "04", "DEPCOD": "HQ"})
    t.close()
    plain = W.write_purchase(_payload(ref_no="RR-BOOK"), datat, allowed_sets=("DATAT",), selected_dir=str(datat),
                             make_backup=False)
    assert plain.ok and (_rows(datat, "APTRN", DOCNUM=plain.docnum)[0].DEPCOD or "").strip() == "HQ"
    none = W.write_purchase(_payload(ref_no="RR-NONE"), datat, allowed_sets=("DATAT",), selected_dir=str(datat),
                            make_backup=False, depcod=account_rules.NO_DEPARTMENT)
    assert none.ok
    assert (_rows(datat, "APTRN", DOCNUM=none.docnum)[0].DEPCOD or "").strip() == ""
    assert all(not (r.DEPCOD or "").strip() for r in _rows(datat, "ISVAT", DOCNUM=none.docnum))
    assert "department" not in none.verify["fields"]


def test_apbal_accumulates_month_bucket(datat):
    W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    ab = _rows(datat, "APBAL", SUPCOD="S001")[0]
    assert float(ab.RR12) == 416021.14  # 赊购 12 月桶
    assert float(ab.HP12 or 0) == 0.0  # 现购桶不沾赊购单


def test_our_own_number_leaves_the_express_running_number_alone(datat):
    """日期号是 CC 自己的号：RR 簿的下一个号不动（照原生；以前每张 +1，Express 的连号空一个，12-23 D-25）。"""
    t = dbf.Table(str(datat / "ISRUN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"DOCTYP": "RR", "PREFIX": "RR", "DOCNUM": "0000024", "JNLTYP": "04"})
    t.close()
    W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    r = _rows(datat, "ISRUN", PREFIX="RR")[0]
    assert (r.DOCNUM or "").strip() == "0000024"


def test_docnum_daily_sequence(datat):
    t = dbf.Table(str(datat / "APTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"RECTYP": "3", "DOCNUM": "RR581231-001", "SUPCOD": "X", "REFNUM": "OLD"})
    t.close()
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert res.docnum == "RR581231-002"


# ── 不查重:同一张票再推就再写一张(用户 2026-09-30、2026-10-08) ─────────────────
def test_same_invoice_pushed_again_is_written_again(datat):
    r1 = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert r1.ok and not r1.skipped
    r2 = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert r2.ok and not r2.skipped and r2.docnum != r1.docnum
    assert len(_rows(datat, "APTRN", REFNUM="INV-9001")) == 2


# ── 备份 + 回滚 ─────────────────────────────────────────────
def test_a_failed_readback_leaves_no_document(datat, monkeypatch):
    monkeypatch.setattr(
        W,
        "_verify",
        lambda *a, **k: (_ for _ in ()).throw(W._WriteError("boom", W.ERR_VERIFY)),
    )
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat))
    assert not res.ok and res.error_code == W.ERR_VERIFY
    assert res.backup_dir is None  # 记录式写入不整表备份
    # 按撤销日志撤回后账套无还算数的残留行(追加过的行打了删除标记,同 Express 作废)
    assert [r for r in _rows(datat, "APTRN", DOCNUM="RR581231-001") if not dbf.is_deleted(r)] == []
    assert [r for r in _rows(datat, "GLJNLIT", VOUCHER="RR581231-001") if not dbf.is_deleted(r)] == []


def test_a_purchase_logs_its_step_timing(datat, caplog):
    # 写完日志留一行分步耗时(2026-09-28 压测找慢在哪;记录式写入:检查 → 记录 → 执行 → 读回)
    import logging

    with caplog.at_level(logging.INFO):
        res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat))
    assert res.ok, res.error
    timing = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[timing] purchase")]
    assert timing and "record=" in timing[0] and "apply=" in timing[0] and " ok " in timing[0]


# ── 新供应商自动建档(原拒写 → 现 APMAS 建档)─────────────────
def test_auto_create_new_supplier(datat):
    p = _payload(
        supplier={
            "code": "",
            "name": "ร้านทดสอบใหม่",
            "tax_id": "0999888777666",
            "prename": "ร้าน",
            "supplier_new": True,
        },
        ref_no="NEW-1",
    )
    res = W.write_purchase(p, datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert res.ok, res.error
    assert res.created_party and res.party_code
    sup = _rows(datat, "APMAS", SUPCOD=res.party_code)[0]
    assert (sup.SUPNAM or "").strip() == "ทดสอบใหม่"  # 去法人前缀 ร้าน
    assert (sup.ACCNUM or "").strip() == "21-02-01-00"  # 默认应付(从贷方行推)
    assert (sup.STATUS or "").strip() == "A"  # 可见性关键
    assert (sup.TAXID or "").strip() == "0999888777666"
    assert (sup.SUPTYP or "").strip() == "00"
    ap = _rows(datat, "APTRN", DOCNUM=res.docnum)[0]
    assert (ap.SUPCOD or "").strip() == res.party_code  # 单据用新建码过账


def test_new_supplier_idempotent_reuse(datat):
    """同一新供应商两张票 → 只建一次档,第二张复用同码。"""
    base = dict(
        supplier={
            "code": "",
            "name": "ร้านเดียวกัน",
            "tax_id": "0111222333444",
            "prename": "ร้าน",
            "supplier_new": True,
        }
    )
    r1 = W.write_purchase(_payload(ref_no="A-1", **base), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    r2 = W.write_purchase(_payload(ref_no="A-2", **base), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert r1.ok and r2.ok
    assert r1.created_party and not r2.created_party  # 第二次不再建
    assert r1.party_code == r2.party_code
    assert len(_rows(datat, "APMAS", SUPCOD=r1.party_code)) == 1


def test_reject_supplier_no_code_no_name(datat):
    res = W.write_purchase(
        _payload(supplier={"code": "", "name": ""}), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False
    )
    assert not res.ok and res.error_code in (W.ERR_VALIDATION, W.ERR_NEW_SUPPLIER)


def test_overlong_supplier_ref_no_is_fitted_into_refnum(datat):
    # REFNUM 是 C(15):供应商票号超长先去分隔符(会计手录也这样缩),还长就留后 15 位(流水号在后)。
    res = W.write_purchase(
        _payload(ref_no="PEARNLY-TEST-001"), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False
    )
    assert res.ok, res.error
    assert len(_rows(datat, "APTRN", REFNUM="PEARNLYTEST001")) == 1
    from companion.purchase_adapter import fit_ref_no

    assert fit_ref_no("G0012-69-0045871") == "G0012690045871"
    assert fit_ref_no("IV2569000000012345") == "569000000012345"
    assert fit_ref_no("RR/69-001") == "RR/69-001"


# ── 零税 ────────────────────────────────────────────────────
def test_zero_vat_no_isvat(datat):
    p = _payload(
        vat_rate=0.0,
        base_amount="1000.00",
        vat_amount="0.00",
        total_amount="1000.00",
        lines=[
            {"acc": "11-04-02-00", "side": "D", "amount": "1000.00", "desc": "ซื้อ"},
            {
                "acc": "21-02-01-00",
                "side": "C",
                "amount": "1000.00",
                "desc": "เจ้าหนี้",
            },
        ],
    )
    res = W.write_purchase(p, datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert res.ok
    assert _rows(datat, "ISVAT", DOCNUM=res.docnum) == []
    gi = _rows(datat, "GLJNLIT", VOUCHER=res.docnum)
    assert {(r.SEQIT or "").strip() for r in gi} == {"0", "6"}


# ── reindex 后新行可见(重开表) ────────────────────────────
def test_reindex_row_visible(datat):
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert len(_rows(datat, "APTRN", DOCNUM=res.docnum)) == 1


# ── gold 比对(真 DATAT 副本·无则 skip)────────────────────
def _gold_dir():
    p = os.environ.get("PEARNLY_DATAT_COPY") or "D:/datat_dev_copy"
    d = Path(p)
    return d if (d / "APTRN.DBF").exists() else None


@pytest.mark.skipif(
    _gold_dir() is None, reason="no DATAT copy (set PEARNLY_DATAT_COPY)"
)
def test_gold_field_assumptions_hold():
    """验证我们的字段语义假设与 Express 实写(RR580101-001/PTT)一致。"""
    d = _gold_dir()
    DOC = "RR580101-001"
    ap = next(r for r in _rows(d, "APTRN", DOCNUM=DOC))
    base, vat, net = (
        Decimal(str(ap.AMOUNT)),
        Decimal(str(ap.VATAMT)),
        Decimal(str(ap.NETAMT)),
    )
    assert (ap.RECTYP or "").strip() == "3"
    assert Decimal(str(ap.TOTAL)) == base  # TOTAL = 税前
    assert abs(base + vat - net) <= Decimal("0.02")  # NETAMT = 含税
    iv = next(r for r in _rows(d, "ISVAT", DOCNUM=DOC))
    assert (iv.VATREC or "").strip() == "P"
    gi = {(r.SEQIT or "").strip(): r for r in _rows(d, "GLJNLIT", VOUCHER=DOC)}
    assert set(gi) == {"0", "3", "6"}
    assert (gi["0"].TRNTYP or "").strip() == "0"  # 采购借
    assert (gi["3"].TRNTYP or "").strip() == "0"  # 进项税借
    assert (gi["6"].TRNTYP or "").strip() == "1"  # 应付贷


# ── 分店号跟着供应商档进凭证与税记录(用户 2026-09-27 · 旧项目分店票记到总店名下)──────
def _seed_supplier(d, code, name, tax_id, orgnum):
    t = dbf.Table(str(d / "APMAS.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        t.append({"SUPCOD": code, "SUPNAM": name, "TAXID": tax_id, "ORGNUM": orgnum, "STATUS": "A"})
    finally:
        t.close()


def test_branch_supplier_number_lands_on_voucher_and_vat_record(datat):
    """真账:凭证表头分店号 = 对方档(99%+),税记录 = 表头(99%+);以前恒写 0 → 税表上成了总店。"""
    _seed_supplier(datat, "S018", "บิ๊กซี", "0107536000633", 18)
    p = _payload(ref_no="BR-18", supplier={"code": "", "name": "บิ๊กซี", "tax_id": "0107536000633",
                                           "prename": "บริษัท", "supplier_new": False, "branch": "00018"})
    res = W.write_purchase(p, datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert res.ok, res.error
    assert res.party_code == "S018"
    assert int(_rows(datat, "APTRN", DOCNUM=res.docnum)[0].ORGNUM) == 18
    assert int(_rows(datat, "ISVAT", DOCNUM=res.docnum)[0].ORGNUM) == 18


def test_branch_without_its_own_record_gets_one_instead_of_the_head_office(datat):
    _seed_supplier(datat, "S000", "บิ๊กซี", "0107536000633", 0)
    p = _payload(ref_no="BR-54", supplier={"code": "", "name": "บิ๊กซี", "tax_id": "0107536000633",
                                           "prename": "บริษัท", "supplier_new": True, "branch": "00054"})
    res = W.write_purchase(p, datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert res.ok, res.error
    assert res.created_party and res.party_code != "S000"
    assert int(_rows(datat, "APMAS", SUPCOD=res.party_code)[0].ORGNUM) == 54
    assert int(_rows(datat, "APTRN", DOCNUM=res.docnum)[0].ORGNUM) == 54
    assert int(_rows(datat, "ISVAT", DOCNUM=res.docnum)[0].ORGNUM) == 54


def test_head_office_supplier_keeps_zero(datat):
    _seed_supplier(datat, "S000", "ปตท", "0107544000108", 0)
    p = _payload(ref_no="HQ-1", supplier={"code": "", "name": "ปตท", "tax_id": "0107544000108",
                                          "prename": "บริษัท", "supplier_new": False, "branch": "00000"})
    res = W.write_purchase(p, datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert res.ok, res.error
    assert res.party_code == "S000"
    assert int(_rows(datat, "APTRN", DOCNUM=res.docnum)[0].ORGNUM) == 0
    assert int(_rows(datat, "ISVAT", DOCNUM=res.docnum)[0].ORGNUM) == 0


def test_periodic_inventory_account_set_debits_purchases_not_stock(datat):
    """2026-10-08:期末盘存制(ISPERPETUA=N)账套,采购借「购货」科目(ISINFO.ACCNUM18),不借默认存货科目。"""
    import account_rules_fixture as F

    F.isinfo(datat, ISPERPETUA="N", ACCNUM04="11-04-02-00", ACCNUM18="51-03-00-00")
    F.glacc(datat, ("51-03-00-00", "ซื้อ"), ("11-04-02-00", "สินค้าสำเร็จรูป"))
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert res.ok, res.error
    debits = [(r.ACCNUM or "").strip() for r in _rows(datat, "GLJNLIT", VOUCHER=res.docnum)
              if (r.TRNTYP or "").strip() == S.TRNTYP_DEBIT]
    assert debits[0] == "51-03-00-00"
    assert "11-04-02-00" not in debits


def test_payable_line_uses_the_suppliers_own_account(datat):
    import account_rules_fixture as F

    F.glacc(datat, ("21-02-05-00", "เจ้าหนี้-ต่างประเทศ"))
    F.seed(datat, "APMAS", [{"SUPCOD": "S001", "SUPNAM": "ปตท", "ACCNUM": "21-02-05-00"}])
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert res.ok, res.error
    credits = [(r.ACCNUM or "").strip() for r in _rows(datat, "GLJNLIT", VOUCHER=res.docnum)
               if (r.TRNTYP or "").strip() == S.TRNTYP_CREDIT]
    assert credits == ["21-02-05-00"]


def test_cash_purchase_credits_the_cash_account_not_payables(datat):
    """2026-10-08:现购 HP 贷现金(ISINFO.ACCNUM00),不碰应付 —— 与真实账套里 Express 自己记的一致。"""
    import account_rules_fixture as F

    F.isinfo(datat, ACCNUM00="11-01-01-00")
    F.glacc(datat, ("11-01-01-00", "เงินสด"))
    res = W.write_purchase(_payload(doctype="HP"), datat, allowed_sets=("DATAT",), selected_dir=str(datat),
                           make_backup=False)
    assert res.ok, res.error
    credits = [(r.ACCNUM or "").strip() for r in _rows(datat, "GLJNLIT", VOUCHER=res.docnum)
               if (r.TRNTYP or "").strip() == S.TRNTYP_CREDIT]
    assert credits == ["11-01-01-00"]


def test_the_journal_carries_who_and_when_like_a_native_voucher(datat):
    """凭证稽核栏照原生（11-16 取样：原生每张凭证都写谁、哪天、几点录的，我们这几栏全空）：单头 CREDAT / CHGDAT = 当天、USERID = 单头
    录入人（同 APTRN.USERID）；CREBY 仍是机器标记 PEARNLY；明细 CHGDAT = 当天、CHGTIM = HHMM 四位。"""
    import datetime as dt

    W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False, userid="KIK")
    head, = _rows(datat, "GLJNL", VOUCHER="RR581231-001")
    today = dt.date.today()
    assert (head.CREBY.strip(), head.USERID.strip(), head.CREDAT, head.CHGDAT) == (S.PEARNLY_USERID, "KIK", today, today)
    lines = _rows(datat, "GLJNLIT", VOUCHER="RR581231-001")
    assert lines and all(r.CHGDAT == today and len(r.CHGTIM.strip()) == 4 and r.CHGTIM.strip().isdigit() for r in lines)
    aptrn, = _rows(datat, "APTRN", DOCNUM="RR581231-001")
    assert aptrn.USERID.strip() == head.USERID.strip()  # 同一个录入人口径，不另造


# ── 人已确认新建(confirmed_new)仍先认「要建的这一条已经在了」(12-04)─────────
def _confirmed(name, tax="", branch="", **extra):
    return {"code": "", "name": name, "tax_id": tax, "prename": "ร้าน", "supplier_new": True,
            "confirmed_new": True, "branch": branch, **extra}


def _write(d, ref, supplier):
    return W.write_purchase(_payload(ref_no=ref, supplier=supplier), d, allowed_sets=("DATAT",),
                            selected_dir=str(d), make_backup=False)


def test_confirmed_new_supplier_twice_creates_one_record(datat):
    """同一对方连着两张都带 confirmed_new:只建一个档,第二张用第一张建的码(回执照常带 party_code)。"""
    sup = _confirmed("ร้านยืนยันใหม่", tax="0111222333555")
    r1, r2 = _write(datat, "CN-1", sup), _write(datat, "CN-2", sup)
    assert r1.ok and r2.ok, (r1.error, r2.error)
    assert r1.created_party and not r2.created_party
    assert r1.party_code and r2.party_code == r1.party_code
    assert len(_rows(datat, "APMAS", TAXID="0111222333555")) == 1
    assert (_rows(datat, "APTRN", DOCNUM=r2.docnum)[0].SUPCOD or "").strip() == r1.party_code


def test_confirmed_new_supplier_other_branch_is_created(datat):
    _seed_supplier(datat, "S000", "บิ๊กซี", "0107536000633", 0)
    res = _write(datat, "CN-54", _confirmed("บิ๊กซี", tax="0107536000633", branch="00054"))
    assert res.ok, res.error
    assert res.created_party and res.party_code != "S000"
    assert int(_rows(datat, "APMAS", SUPCOD=res.party_code)[0].ORGNUM) == 54
    # 没给分店 = 总店:与总店档身份相同 → 复用,不再建
    head = _write(datat, "CN-HQ", _confirmed("บิ๊กซี", tax="0107536000633"))
    assert head.ok and not head.created_party and head.party_code == "S000"


def test_confirmed_new_supplier_without_tax_same_name_is_reused(datat):
    r1 = _write(datat, "CN-N1", _confirmed("ร้านไม่มีเลขภาษี"))
    # 空白不同(不换行空格、多空格)同名判据照 _find_code:去法人前缀、空白归一
    r2 = _write(datat, "CN-N2", _confirmed("ร้าน  ไม่มีเลขภาษี".replace("ร้าน  ", "ร้าน\xa0")))
    assert r1.ok and r2.ok, (r1.error, r2.error)
    assert r1.created_party and not r2.created_party and r2.party_code == r1.party_code
    assert len(_rows(datat, "APMAS", SUPNAM="ไม่มีเลขภาษี")) == 1


def test_confirmed_new_supplier_without_tax_similar_name_is_created(datat):
    """名字相近但不同:confirmed_new = 人已确认新建,照建(不判疑似重复)。"""
    r1 = _write(datat, "CN-S1", _confirmed("ABC Trading"))
    r2 = _write(datat, "CN-S2", _confirmed("ABC Tradng"))
    assert r1.ok and r2.ok, (r1.error, r2.error)
    assert r1.created_party and r2.created_party and r1.party_code != r2.party_code


def test_unconfirmed_similar_name_still_goes_to_manual(datat):
    """没带 confirmed_new 的现有判定照旧:名字相近、税号不同 → 疑似重复转人工。"""
    assert _write(datat, "U-1", _confirmed("ABC Trading", tax="1111111111111")).ok
    sup = {**_confirmed("ABC Tradng", tax="2222222222222"), "confirmed_new": False}
    res = _write(datat, "U-2", sup)
    assert not res.ok and res.error_code == W.ERR_SUPPLIER_DUP


def test_confirmed_new_supplier_skips_the_rejected_same_name_record(datat):
    """人看过同名档 S900 选了「新建」（服务端随对方块带 rejected_codes）：不复用 S900，照建（12-05）。"""
    _seed_supplier(datat, "S900", "ชื่อซ้ำ", "", 0)
    from companion import master_create as M
    assert M.find_confirmed_new_supplier_code(datat, "", "ร้านชื่อซ้ำ") == "S900"   # 不带 rejected_codes 会认它
    res = _write(datat, "RJ-1", _confirmed("ร้านชื่อซ้ำ", rejected_codes=["S900"]))
    assert res.ok, res.error
    assert res.created_party and res.party_code != "S900"
    # 同一对方第二张（服务端照样带人否掉的 S900）：认第一张建的，不再建
    again = _write(datat, "RJ-2", _confirmed("ร้านชื่อซ้ำ", rejected_codes=["S900"]))
    assert again.ok and not again.created_party and again.party_code == res.party_code


def test_confirmed_new_supplier_same_tax_branch_undecided_creates_instead_of_manual(datat):
    """同税号同分店多档、名字定不出唯一：确认新建照建，不回 AMBIGUOUS（否则人再选新建又转人工，死循环）。"""
    _seed_supplier(datat, "M001", "หนึ่ง", "0109999000011", 0)
    _seed_supplier(datat, "M002", "สอง", "0109999000011", 0)
    res = _write(datat, "AM-1", _confirmed("ร้านสาม", tax="0109999000011"))
    assert res.ok, res.error
    assert res.created_party and res.party_code not in ("M001", "M002")
