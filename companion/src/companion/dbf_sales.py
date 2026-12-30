"""Express 账套 DBF 销项直写器(镜像 dbf_writer 采购)。

一张赊销(IV)/现销(HS)写 6 表(收银退货单 SR 由 write_sale 分流给 dbf_refund):ISRUN(增号)→ ARTRN(单头)→ ISVAT('S')(销项税)
→ GLJNL('03')+GLJNLIT(分录 Dr 应收/现金 = Cr 销售收入 + Cr 销项税)→ ARBAL(客户应收
按月桶)。STCRD(存货出)本期非存货不碰(同采购延后)。

字段语义逆向真 DATAT gold(现销 HL580301-001·3 行非库存):ARTRN.AMOUNT/TOTAL/NETAMT=
含税、NETVAL=税前、VATAMT=税额、FLGVAT='1'(价含税);ISVAT('S').REFNUM=票面号(gold 里与 DOCNUM
相同;票号不以这个单别某本 ISRUN 簿的前缀开头、超出 DOCNUM 宽度或为空时单号照原生由簿往下编,REFNUM 与 ARTRN.YOUREF 仍是票面号,见 _sales_docnum);
GLJNLIT SEQIT 借资产=2/贷收入=5/贷销项税=6。⚠️ DATAT 无赊销样本 → IV(Dr 应收)按现销
gold 类推,真机再证(见报告)。护栏沿用采购:DATAT 白名单/写前备份/失败回滚/读回校验/
ref_no+客户 幂等/CDX 重建。
"""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import dbf

from . import amount_only
from . import dbf_detail
from . import dbf_remarks
from . import product_master
from . import account_rules
from . import dbf_schema as S
from . import fiscal_period
from . import glbal_mark
from . import guided
from . import last_price
from . import master_create
from . import pay_method
from . import pos_journal
from . import price_digits
from . import service_vat
from . import shared_write as W
from . import write_verify
from . import stock_guard, stock_location
from . import stock_sale
from . import stock_template
from . import unit_code
from . import cdx_lookup
from . import docno
from . import cdx_reindex
from .consistency import account_company_matches
from .dbf_writer import (
    ERR_DEFERRED_VAT,
    ERR_ACCOUNT_DIR,
    ERR_COMPANY,
    ERR_FIELD_WIDTH,
    ERR_LOCATION,
    ERR_REINDEX_UNAVAILABLE,
    ERR_UNDO_INCOMPLETE,
    ERR_VALIDATION,
    ERR_VERIFY,
    ERR_WAITING_LOCK,
    ERR_WRITE,
    DbfWriteResult,
    StepClock,
    _department_accounts,
    _f,
    _gl_line,
    _next_docnum,
    _open,
    _located,
    record_chains,
    record_locations,
    settle_costs,
    verify_chains,
    verify_locations,
    _verify_index,
    _WriteError,
    amount_fields,
    check_remarks,
    remarks_problem,
    inclusive_items,
    audit_fields,
    entered_today,
    untouched_tax_row,
)
from .logger import get_logger
from .sales_adapter import (
    ALLOWED_ACCOUNT_SETS,
    ERR_POS_INVALID,
    SalesEntry,
    build_sales_entry,
    validate_sales_payload,
)

log = get_logger(__name__)

ERR_NEW_CUSTOMER = "CUSTOMER_NOT_IN_ARMAS"
ERR_CUSTOMER_DUP = "CUSTOMER_DUP_SUSPECTED"  # 疑似重复客户 → 不建,转人工确认
ERR_CUSTOMER_AMBIGUOUS = "CUSTOMER_BRANCH_AMBIGUOUS"  # 同税号多分店档定不出唯一 → 转人工
ERR_STOCK_NOT_FOUND = (
    "STOCK_ITEM_NOT_FOUND"  # 选库存但客户账里无此库存品/混合行 → 交会计
)

_MAX_YOUREF = 30
_MAX_REFNUM = 15  # ISVAT.REFNUM C(15) · 票号同时进 YOUREF(30) 与 REFNUM,取严的那个
_MAX_CUSCOD = 10
_MAX_TAXID = 15
_MAX_ACCNUM = 15


def _field_overflow(entry: SalesEntry) -> Optional[str]:
    checks = [
        ("ref_no (YOUREF/REFNUM)", entry.ref_no, min(_MAX_YOUREF, _MAX_REFNUM)),
        ("customer_code (CUSCOD)", entry.customer_code, _MAX_CUSCOD),
        ("tax_id (TAXID)", entry.customer_tax_id, _MAX_TAXID),
    ]
    for label, val, limit in checks:
        if len((val or "").encode("cp874", "replace")) > limit:
            return f"{label} exceeds {limit} bytes: {val!r}"
    for ln in [*entry.lines, *entry.pos_transfers]:
        if len(str(ln.get("acc") or "").encode("cp874", "replace")) > _MAX_ACCNUM:
            return f"ACCNUM exceeds {_MAX_ACCNUM} bytes: {ln.get('acc')!r}"
    return None


def _gl_rows(entry: SalesEntry) -> List[Tuple[str, str, str, Decimal]]:
    """entry.lines → [(SEQIT, ACCNUM, TRNTYP, amount)]。

    lines 顺序 [借 资产(应收/现金), 贷 收入, 贷 销项税(若有)];借资产=2/贷收入=5/贷税=6。
    带 ``role`` 的载荷(ERP 前台的明细按行科目拆,收入可以有几条,10-24)按角色定;没有 role 的旧载荷照旧按位置。
    """
    if any(ln.get("role") for ln in entry.lines):
        seqit = {"asset": S.SALES_SEQIT["asset"], "revenue": S.SALES_SEQIT["revenue"],
                 "output_vat": S.SALES_SEQIT["output_vat"]}
        out: List[Tuple[str, str, str, Decimal]] = []
        for ln in entry.lines:
            role = str(ln.get("role") or "")
            if role in seqit:
                side = S.TRNTYP_DEBIT if role == "asset" else S.TRNTYP_CREDIT
                out.append((seqit[role], str(ln["acc"]), side, Decimal(str(ln["amount"]))))
        return out
    debits = [ln for ln in entry.lines if str(ln.get("side", "")).upper() == "D"]
    credits = [ln for ln in entry.lines if str(ln.get("side", "")).upper() == "C"]
    rows: List[Tuple[str, str, str, Decimal]] = []
    if debits:
        a = debits[0]
        rows.append(
            (
                S.SALES_SEQIT["asset"],
                str(a["acc"]),
                S.TRNTYP_DEBIT,
                Decimal(str(a["amount"])),
            )
        )
    if credits:
        rev = credits[0]
        rows.append(
            (
                S.SALES_SEQIT["revenue"],
                str(rev["acc"]),
                S.TRNTYP_CREDIT,
                Decimal(str(rev["amount"])),
            )
        )
    if len(credits) > 1:
        vat = credits[1]
        rows.append(
            (
                S.SALES_SEQIT["output_vat"],
                str(vat["acc"]),
                S.TRNTYP_CREDIT,
                Decimal(str(vat["amount"])),
            )
        )
    return rows


_MAX_DOCNUM = 12  # ARTRN/ISVAT/STCRD 的 DOCNUM C(12)


def _sales_books(account_dir, doctype: str) -> List[Dict[str, str]]:
    """ISRUN 里这个单别（IV 赊销 / HS 现销）的全部单据簿：``[{prefix, running, jnltyp, depcod}]``。一个账套可以有好几本
    （NLTTEST 有 IV / IO / IE / IT / IG，T9WNF 75 本），不同前缀对应不同发票本；读不到 ISRUN 是空表。"""
    table = account_rules._open(account_dir, "ISRUN")
    if table is None:
        return []
    try:
        return [{"prefix": account_rules._gv(r, "PREFIX"), "running": account_rules._gv(r, "DOCNUM"),
                 "jnltyp": account_rules._gv(r, "JNLTYP"), "depcod": account_rules._gv(r, "DEPCOD")}
                for r in S.live_rows(table)
                if account_rules._gv(r, "DOCTYP") == doctype and account_rules._gv(r, "PREFIX")]
    finally:
        table.close()


def _native_running(artrn, book: Dict[str, str], account_dir=None) -> Optional[Tuple[str, str]]:
    """照 Express 原生留空单号时的编法：簿前缀 + 这本簿 ISRUN 的下一个号（IV0000277；带年份段的 2300002 照原样往后数）→
    (本张单号, 写完后 ISRUN.DOCNUM 该记的下一个号)。账套里已有这个号（含软删行，号用过就是用过）就往后跳；这本簿没有能用的流水号 → None。

    给了 ``account_dir``：判占用走发号水位（``docno.counter_number``，同收款 / 库存单：只读上次之后新增的行 + 索引里未删行，结论与整表读
    一致）；没给照旧整表读一遍已用单号（标准答案）。"""
    current = book.get("running", "")
    if not current.isdigit():
        return None

    def fits(docnum: str) -> bool:
        return len(docnum.encode("cp874", "replace")) <= _MAX_DOCNUM

    if account_dir is not None:
        return docno.counter_number(account_dir, "ARTRN", book["prefix"], current, opened=artrn, fits=fits)
    used = {(r.DOCNUM or "").strip() for r in S.all_rows(artrn)}
    width, number = len(current), int(current)
    for _ in range(10000):
        docnum = f"{book['prefix']}{str(number).zfill(width)}"
        if not fits(docnum):
            return None
        if docnum not in used:
            return docnum, str(number + 1).zfill(width)
        number += 1
    return None


def printed_number(ref_no: str) -> str:
    """票面号能不能当销项单号：放得进 DOCNUM C(12) 就回它，否则空串。"""
    printed = (ref_no or "").strip()
    return printed if printed and len(printed.encode("cp874", "replace")) <= _MAX_DOCNUM else ""


def printed_book(books: List[Dict[str, str]], ref_no: str) -> Optional[Dict[str, str]]:
    """票面号前两位是哪本两位前缀的簿（直写与代录同一个判定）：那本簿里单号就用票面号；没有或票面号太长回 None。"""
    printed = printed_number(ref_no)
    return next((b for b in books if len(b["prefix"]) == 2 and printed[:2] == b["prefix"]), None) if printed else None


def _sales_docnum(artrn, books: List[Dict[str, str]], doctype: str, docdate_be: str,
                  ref_no: str, account_dir=None) -> Tuple[str, str, Optional[str]]:
    """销项凭证号 → (单号, 用的那本簿的前缀, 写完后这本簿 ISRUN.DOCNUM 该记的号；None = 不动：用的是自己的号，照原生，12-23 D-25)。

    照财务在 Express 里的做法（K2，用户 11-23「按建议改」；32 本真账统计 + 70EXP 原生实录）：
      · Express 销货的单号格前缀锁死是单据簿的前缀，财务把纸面发票号打在后面（69SINCER 3,218 张前两位全是 IV）；
        所以票面号前两位是这个单别某本两位前缀簿的前缀 → 单号 = 票面号，用那本簿；
      · 票面号不以任何一本簿的前缀开头（11-16 的 SSIVA02001）、超 DOCNUM C(12) 或为空 → 单号照原生留空时由簿往下编
        （默认簿 = 前缀与单别同名的那本），票面号照旧进 ARTRN.YOUREF 与 ISVAT.REFNUM（ภ.พ.30 按 REFNUM 打印）。
        原来直接用票面号：前两位不在 ISRUN 时 Express 重算同日单弹 Message 43「ISRUN(xx)」，财务当天的原生单存不下去（11-22 实录）；
      · 账套里已有同号的单照写，不查重（用户 2026-09-30）；ISRUN 没有这个单别的簿（合成账套）→ 照旧用票面号，
        簿没有能用的流水号 → 退回 前缀 + 佛历年月日 + 当日序号。
    回退开关：PEARNLY_SALES_DOCNUM=seq → 整体退回旧的当日序号自编号。
    给了 ``account_dir`` 取号先按 DOCNUM 索引只读要看的行（含软删行；用不了索引照旧整表读）。"""
    def seq_number(prefix: str) -> str:
        return _next_docnum(artrn, prefix, docdate_be, account_dir=account_dir, name="ARTRN")

    if os.environ.get("PEARNLY_SALES_DOCNUM", "").strip().lower() == "seq":
        return seq_number(doctype), doctype, None
    printed = (ref_no or "").strip()
    fits = bool(printed_number(printed))
    if not books:
        if fits:
            return printed, doctype, None
        log.warning("sales docnum: ref_no %r 超 DOCNUM C(%d) 或为空、账套没有 %s 簿 · 退回当日序号", printed, _MAX_DOCNUM, doctype)
        return seq_number(doctype), doctype, None
    if fits:
        # Express 按单号前两位找 ISRUN（Message 43「ISRUN(K1)」）：只认两位前缀的簿；一位前缀的簿（T9WNF 的 S / R …）它怎么找没实证，
        # 票号首字母碰巧相同（SSIVA02001 对上 S 簿）也照原生由默认簿往下编，不冒这个险
        matched = printed_book(books, printed)
        if matched:
            return printed, matched["prefix"], None
    book = next((b for b in books if b["prefix"] == doctype), books[0])
    native = _native_running(artrn, book, account_dir)
    log.info("sales docnum: ref_no %r 不以 %s 簿前缀开头或不能当单号 · 照原生由 %s 簿往下编",
             printed, doctype, book["prefix"])
    if native is None:
        return seq_number(book["prefix"]), book["prefix"], None
    return native[0], book["prefix"], native[1]


def _set_running(account_dir, doctype: str, prefix: str, following: str, rec) -> None:
    """ISRUN 这一簿的 DOCNUM 记成下一个号（原生存单后就是这样）。记成比对后改，Express 同时取过号 → 冲突、整单撤回稍后再写。"""
    table = _open(account_dir, "ISRUN", dbf.READ_ONLY)
    try:
        for row in S.live_rows(table):
            if account_rules._gv(row, "DOCTYP") == doctype and account_rules._gv(row, "PREFIX") == prefix:
                rec.swap("ISRUN", W.recno(row), {"DOCNUM": (row["DOCNUM"], following)})
                return
    finally:
        table.close()


@S.entry("write_sale", write=True)   # 写单入口（ADR-029）：整张单同一份大表只读一次，写盘时清空
def write_sale(
    payload: Dict[str, Any],
    account_dir: str | Path,
    *,
    userid: str = S.PEARNLY_USERID,
    depcod: str = "",
    make_backup: bool = True,
    allowed_sets: tuple = ALLOWED_ACCOUNT_SETS,
    selected_dir: str = "",
    expected_company: str = "",
) -> DbfWriteResult:
    """把一张销售票直写进账套 DBF(AR 表族)。失败整体回滚。

    三重一致性闸(镜像采购 · 缺所选 → fail-safe 拒):account_set 名(allowed_sets)+
    写盘目录(selected_dir)+ 目标 ISINFO 公司(expected_company)三证齐过才落盘。

    记录式写入(``shared_write``,Express 开着单据窗口也照写,12-03):写前检查与业务计算照旧,要动的行记成操作清单,一次交 runner
    共享加锁执行、索引随写随更;读回不符按撤销日志撤回。不整表备份、不整表重建、不整份拷回(``make_backup`` 不再用,留着同一个调用口)。
    收银退货单 SR 交 ``dbf_refund``。
    """
    clock = StepClock("sales")
    v = validate_sales_payload(payload, allowed=allowed_sets)
    if not v.ok:
        # POS 日汇总票的 `pos` 块不合格单独回报(云端按码出「重新导入 POS 导出」),其余照旧 PAYLOAD_INVALID
        return DbfWriteResult(
            False, error_code=ERR_POS_INVALID if v.error_code == ERR_POS_INVALID else ERR_VALIDATION,
            error=f"{v.error_code}: {v.detail}"
        )
    if payload.get("opening_stock"):
        # 补期初已删（11-24：原生期初不写库存卡，OB 行会挡财务原生录单）。旧服务端万一还带来，不悄悄丢掉期初照写，整单转人工
        return DbfWriteResult(False, error_code=ERR_VALIDATION,
                              error="opening_stock: CC Desktop no longer writes opening stock rows")
    entry = build_sales_entry(payload)

    account_dir = Path(account_dir)
    ambiguous = S.path_ambiguity(account_dir) or S.path_ambiguity(selected_dir)
    if ambiguous:  # 路径会被系统改写落点 → 宁可不写,也不能静默写进本机影子目录
        return DbfWriteResult(
            False,
            error_code=ERR_ACCOUNT_DIR,
            error=(
                f"账套路径不完整,系统会把落点改写成 {ambiguous!r}"
                f"(原值 {str(account_dir)!r} · UNC 是不是少写了一个反斜杠?)"
            ),
        )
    if not S.account_dir_allowed(account_dir, selected_dir):
        return DbfWriteResult(
            False,
            error_code=ERR_ACCOUNT_DIR,
            error=f"write target {account_dir} != selected account dir {selected_dir!r}",
        )
    co_ok, co_reason = account_company_matches(account_dir, expected_company)
    if not co_ok:
        return DbfWriteResult(False, error_code=ERR_COMPANY, error=co_reason)
    if entry.is_refund:
        # 收银退货单 SR(载荷 10):挂原 HS、退现金、货回仓,另一条写路(dbf_refund);没有 refund 块的载荷不经过这里
        from .dbf_refund import write_refund

        return write_refund(payload, account_dir, entry, userid=userid, depcod=depcod, make_backup=make_backup)
    by_vat = product_master.same_name_by_vat(account_dir, payload)
    if by_vat is not payload:
        payload, entry = by_vat, build_sales_entry(by_vat)
    # 没有明细的票补一行「编码 = 科目码」的服务品（11-24：只有单头的单在 Express 里修改再存会被清零，见 ``amount_only``）
    amount_only.fill(entry, payload, account_dir)
    if not (entry.customer_code or entry.customer_name):
        return DbfWriteResult(
            False,
            error_code=ERR_NEW_CUSTOMER,
            error="customer has neither code nor name",
        )
    overflow = _field_overflow(entry)
    if overflow:
        return DbfWriteResult(False, error_code=ERR_FIELD_WIDTH, error=overflow)
    remarks_error = remarks_problem(entry)
    if remarks_error:
        return DbfWriteResult(False, error_code=remarks_error[0], error=remarks_error[1])
    # POS 日汇总票的付款方式转账凭证:写前先定普通日记账单据簿、核收款科目可记账,定不下来就不动账套。
    journal, journal_error, journal_reason = pos_journal.check(account_dir, entry.pos_transfers)
    if journal_error:
        return DbfWriteResult(False, error_code=journal_error, error=journal_reason)
    # 逐行写进哪个仓、维护 STLOC(没带仓库码:账套有 STLOC 就按主仓记,没有 STLOC → None,整条写路不碰它)
    try:
        locations = stock_location.plan(account_dir, payload)
    except stock_location.LocationError as exc:
        return DbfWriteResult(False, error_code=ERR_LOCATION, error=str(exc))

    docdate_be = str(payload["docdate_be"])
    docdat = S.be_yymmdd_to_greg(docdate_be)
    # 载荷带 respect_period_lock（ERP 1.12.0 起，Cowork 12-22 起）：单据日期所在的会计期在 Express 里已关账（上一年度账套常全年锁）→ 不写，
    # 回 PERIOD_LOCKED 转人工，单据上显示原因。
    if payload.get("respect_period_lock") and fiscal_period.locked(account_dir, docdat):
        return DbfWriteResult(False, error_code=fiscal_period.ERR_PERIOD_LOCKED,
                              error=f"accounting period of {docdat} is locked in Express")
    # 载荷 21（引导录入，guided）的新键：值不在这本账套里（单位码、分类、科目组、对方类型、现金科目）整单拒收，不回落默认
    refusal = guided.invalid_values(account_dir, payload, guided.STOCK_OUT, "customer")
    if refusal:
        return DbfWriteResult(False, error_code=refusal.code, error=refusal.detail)
    # 账套不允许负库存(ISINFO.NEGALLOW = N):库存不够就整单不写,转人工(出入库第一期,10-25;stock_guard)。
    # 要随单新建的物料按结存 0 一起核(覆盖表 G-B6,11-12:对所有入口生效)
    short = stock_guard.shortages(account_dir, entry.items, locations,
                                  new_rows=entry.items_status == "ok" and bool(entry.items))
    if short:
        return stock_guard.refusal(account_dir, short)
    # 引导模式：原来「缺了就用默认值写」的情形（单位对不上、出库没有成本基础、现金科目不能记账）整单不写，带候选回去出题。
    # 负库存先核（上面），过了才问单位与成本
    refusal = guided.choices_needed(account_dir, payload, guided.STOCK_OUT)
    if refusal:
        return DbfWriteResult(False, error_code=refusal.code, error=refusal.detail, choice=refusal.choice)
    entry.pay, refused = pay_method.plan(account_dir, payload)
    if refused:
        return DbfWriteResult(False, error_code=refused[0], error=refused[1])
    vatprd = S.be_yymmdd_to_greg(payload.get("vat_period_be") or docdate_be)
    base = Decimal(entry.base_amount)
    vat = Decimal(entry.vat_amount)
    total = Decimal(entry.total_amount)
    # 整张免税的单（ERP 增值税登记户、全是免税商品）带 `vat_fields`（AMT01 0、AMTRAT0 全额）：照原生也写销项税记录（实录第 10 条）
    has_vat = vat > 0 or bool(entry.vat_fields)
    # 服务品销项税口径（ARTRN.SRV_VATTYP，11-12 晚）：载荷带 srv_vattyp = 2 且有服务品 → 照原生收付实现记：税贷「未到期销项税」
    # （ISINFO.ACCNUM27）、开单不写销项税记录、单头 VATDAT 空；科目没设或不能记账 → 不写、转人工（同进货的口径 2）
    write_items = entry.items_status == "ok" and bool(entry.items)
    srv = service_vat.for_sale(payload, has_vat=vat > 0, service=not write_items or any(
        str(it.get("item_mode") or "").strip() != stock_sale.ITEM_MODE for it in entry.items))
    deferred_vat = ""
    if srv == service_vat.CASH_BASIS:
        deferred_vat = account_rules.default_account(account_dir, service_vat.DEFERRED_OUTPUT_VAT_SLOT)
        if not (deferred_vat and account_rules.postable_account(account_dir, deferred_vat)):
            return DbfWriteResult(False, error_code=ERR_DEFERRED_VAT,
                                  error=f"deferred output VAT account {deferred_vat!r} (ISINFO."
                                        f"{service_vat.DEFERRED_OUTPUT_VAT_SLOT}) is not postable")
    records_vat = has_vat and not deferred_vat

    # 不查重:账套里已有同号 / 同票的单照写(用户 2026-09-30、2026-10-08:Express 手工录入也不拦重复)。
    try:
        # 人已确认新建(confirmed_new):不走级联找档,只认「要建的这一条已经在了」(同一对方连着两张都带 confirmed_new,
        # 第二张复用第一张建的档,12-04)。worker 持着账套写者锁(PEARNLY.LCK)调到这里,找与建之间别的电脑写不进来
        # 人选新建时账套里已有的同一身份候选(载荷 rejected_codes,12-05)一律不认;同一身份定不出唯一照建,不转人工
        if entry.customer_code:
            existing_code = entry.customer_code
        elif entry.customer_confirmed_new:
            existing_code = master_create.find_confirmed_new_customer_code(
                account_dir,
                entry.customer_tax_id,
                entry.customer_name,
                branch=entry.customer_branch,
                rejected=entry.customer_rejected_codes,
            )
        else:
            existing_code = master_create.find_customer_code(
                account_dir,
                entry.customer_tax_id,
                entry.customer_name,
                branch=entry.customer_branch,
            )
    except master_create.AmbiguousPartyMatch as exc:
        # 连锁同税号多档且分店号/名字定不出唯一 → 转人工,绝不静默记到总店头上。
        return DbfWriteResult(False, error_code=ERR_CUSTOMER_AMBIGUOUS, error=str(exc))
    if existing_code:
        entry.customer_code = existing_code
    elif not entry.customer_confirmed_new and master_create.suspected_customer_dup(account_dir, entry):
        # 新客户疑似重复(核心名相似·税号不同)→ 不静默建重复户,转人工确认(镜像采购)。
        return DbfWriteResult(False, error_code=ERR_CUSTOMER_DUP, error="dup")

    clock.lap("checks")
    return _record_sale(
        account_dir, entry, payload, docdate_be, docdat, vatprd, base, vat, total, has_vat, userid, depcod,
        srv=srv, deferred_vat=deferred_vat, records_vat=records_vat, locations=locations, journal=journal,
        existing_code=existing_code, clock=clock)


def _sale_error_code(e: Exception) -> str:
    return (
        ERR_STOCK_NOT_FOUND
        if isinstance(e, stock_sale.StockItemNotFound)
        else stock_template.ERR_STOCK_GROUP
        if isinstance(e, stock_template.InventoryAccountUnfit)
        else e.code  # 直接记科目要的商品码已是库存品:交人(1.12.11);人选的服务物料已不在(载荷 26)
        if isinstance(e, (product_master.AccountItemIsStock, product_master.ServiceItemMissing, product_master.StockUnitMissing,
                          price_digits.QuantityTooFine))
        else (
            e.args[1]
            if (isinstance(e, _WriteError) and len(e.args) > 1)
            else ERR_WRITE
        )
    )


def _record_sale(account_dir, entry, payload, docdate_be, docdat, vatprd, base, vat, total, has_vat, userid, depcod, *,
                       srv, deferred_vat, records_vat, locations, journal, existing_code, clock) -> DbfWriteResult:
    """记录式写入一张销售票(``shared_write``):与旧写法同一套行的算法记成操作清单 → ``W.commit``(探独占 → APPLY → 读回,读回不符按撤销
    日志撤回)。新建的客户 / 商品 / 科目在 APPLY 前从记录器取出,读回时逐个核对(同码被 Express 同时新建也在这里拦)。科目余额标待重算
    (GLBAL)按整张单(销货分录 + POS 转账凭证)一次算。"""
    rec = W.Recorder(account_dir)
    docnum = ""
    moves = [] if locations is not None else None
    costing: dict = {}
    try:
        since = _table_sizes(account_dir)  # 读回只核对这之后追加的行(见 _VERIFY_TABLES)
        journal_since = pos_journal.sizes(account_dir) if journal else {}
        cash_missing = existing_code == master_create.CASH_CUSTOMER and not master_create._code_exists(
            account_dir, "ARMAS", "CUSCOD", master_create.CASH_CUSTOMER
        )
        # 记录期间按码读主档(新客户的分店号 / 科目 / 账期、新品的单位)也看得见本单待追加的行(``shared_write.recording``)
        with W.recording(rec):
            unit_code.create_missing(account_dir, payload.get("items") or (), rec)
            entry.customer_code = master_create.ensure_customer(account_dir, entry, created_date=docdat, userid=userid, rec=rec)
            created_customer = bool(not existing_code) or (
                cash_missing and entry.customer_code == master_create.CASH_CUSTOMER
            )
            gl_lines: list = []
            docnum, line_modes, has_stock, notes, gl_rows = _write_all(
                account_dir, entry, docdate_be, docdat, vatprd, base, vat, total, has_vat, userid, depcod,
                **_located(locations, moves, costing), srv=srv, deferred_vat=deferred_vat, rec=rec, gl_lines=gl_lines,
            )
            gl_lines.extend(settle_costs(costing, moves))  # 这件存货后面已有的旧出库跟着重算（补录以前日期）
            stloc_expected, notes = record_locations(account_dir, moves, notes, rec=rec)
            chain_expected = record_chains(account_dir, costing, rec=rec)
            remarks = dbf_remarks.write(account_dir, docnum, enumerate(entry.items, start=1), rec=rec)
            vouchers, cash_acc = [], ""
            if journal:
                cash_acc = next(str(ln.get("acc") or "") for ln in entry.lines
                                if str(ln.get("side", "")).upper() == "D")
                voucher_dep = account_rules.department(depcod, account_rules.book(account_dir, journal).get("DEPCOD", ""))
                vouchers = pos_journal.write(
                    account_dir, journal, docnum=docnum, docdat=docdat, docdate_be=docdate_be, cash_acc=cash_acc,
                    transfers=entry.pos_transfers, userid=userid, depcod=voucher_dep,
                    departmental=_department_accounts(account_dir) if voucher_dep else frozenset(),
                    rec=rec, lines_out=gl_lines,
                )
                notes = {**(notes or {}), "pos_vouchers": [item["voucher"] for item in vouchers]}
            rec.extend(glbal_mark.ops(account_dir, gl_lines))  # 科目余额对应格标待重算（照 Express 原生，11-12）
            price_digits.check_quantities(account_dir, rec)
        parties = master_create.created_parties(rec)
        nonstock, stock = product_master.created_codes(rec)
        accounts, units = product_master.created_accounts(rec), unit_code.created_codes(rec)
    except Exception as e:  # 记录阶段一个字节都没写
        clock.lap("failed_step")
        clock.log(docnum, "refused")
        log.exception("dbf sale write failed before anything was written")
        return DbfWriteResult(False, error_code=_sale_error_code(e), error=str(e),
                              evidence=e.evidence if isinstance(e, _WriteError) else None)
    clock.lap("record")
    detail_n = len(entry.items) if (entry.items_status == "ok" and entry.items) else 0
    pos_differ: list = []

    def readback(applied) -> None:
        clock.lap("apply")
        written = _written(applied)
        _verify(account_dir, docnum, total, records_vat, base=base, detail_n=detail_n, has_stock=has_stock, since=since,
                stock_seqs=dbf_detail.stock_line_numbers(line_modes), written=written)
        verify_locations(account_dir, stloc_expected)
        verify_chains(account_dir, chain_expected)
        check_remarks(account_dir, docnum, remarks)
        pos_differ.clear()   # 读回可能跑第二遍（shared_write.read_back）：上一遍比出来的不算
        if vouchers:
            pos_differ.extend(pos_journal.verify(account_dir, vouchers, cash_acc, journal_since, docdat=docdat,
                                                 rows=written))
        problem = master_create.verify_created(account_dir, parties) \
            or product_master.verify_created(account_dir, nonstock, stock, accounts) \
            or unit_code.verify_created(account_dir, units) \
            or pay_method.problem(account_dir, entry.pay, docnum, total, written)
        if problem:
            raise _WriteError(problem, ERR_VERIFY)
        clock.lap("verify")
        _verify_index(account_dir, cdx_reindex.TAG_AR_DOCNUM, docnum, shared=True)
        clock.lap("index_check")

    try:
        applied = W.commit(rec, verify=readback)
    except (W.Busy, W.Conflict) as e:  # Express 独占着表 / 写的同时别人刚改了取号、结存、余额:没留下东西,稍后再写
        clock.log(docnum, "waiting")
        return DbfWriteResult(False, error_code=ERR_WAITING_LOCK, error=str(e))
    except W.RunnerMissing as e:
        clock.log(docnum, "refused")
        return DbfWriteResult(False, error_code=ERR_REINDEX_UNAVAILABLE, error=str(e))
    except W.ApplyError as e:
        clock.log(docnum, "rolled_back" if e.undone else "undo_incomplete")
        return DbfWriteResult(False, error_code=ERR_WRITE if e.undone else ERR_UNDO_INCOMPLETE, error=str(e))
    except Exception as e:  # 读回不符:已按撤销日志撤回(``undone`` 是 False = 没撤干净,转人工)
        clock.lap("failed_step")
        if getattr(e, "undone", True) is False:
            clock.log(docnum, "undo_incomplete")
            log.exception("dbf sale readback failed and the undo did not finish")
            return DbfWriteResult(False, error_code=ERR_UNDO_INCOMPLETE, error=str(e))
        if getattr(e, "code", "") == ERR_WAITING_LOCK:  # 新码 Express 同一刻也建了:已撤回,稍后重写另发码
            clock.log(docnum, "waiting")
            return DbfWriteResult(False, error_code=ERR_WAITING_LOCK, error=str(e))
        clock.log(docnum, "rolled_back")
        log.exception("dbf sale readback failed, undone")
        return DbfWriteResult(False, error_code=_sale_error_code(e), error=str(e),
                              evidence=e.evidence if isinstance(e, _WriteError) else None)
    # 写完顺手核对(第 3 期第 6 条):只报不回滚,随回执 meta.verify 交回
    verify = write_verify.check(account_dir, write_verify.Expected(
        side="sales", docnum=docnum, party_code=entry.customer_code, docdat=docdat,
        rectyp=S.SALES_RECTYP[entry.doctype], refnum=entry.ref_no, lines=[row[:3] for row in gl_rows],
        tax_id=entry.customer_tax_id, branch=entry.customer_branch, has_vat=records_vat, since=since,
        department=write_verify.wanted_department(depcod)),
        extra=pos_differ)
    clock.lap("write_check")
    product_master.backfill_committed(account_dir)
    if applied.notes:  # 写入时段内 Express 同时存的凭证借贷不平(只报,不动它的单)
        notes = {**(notes or {}), **applied.notes}
    clock.log(docnum, "ok")
    return DbfWriteResult(True, docnum=docnum, backup_dir=None, party_code=entry.customer_code,
                          created_party=created_customer, line_modes=line_modes, notes=notes, verify=verify,
                          revenue=revenue_entries(gl_rows))


def _write_all(
    account_dir,
    entry,
    docdate_be,
    docdat,
    vatprd,
    base,
    vat,
    total,
    has_vat,
    userid,
    depcod="",
    *,
    locations=None,
    moves=None,
    costing=None,
    srv=None,
    deferred_vat="",
    rec=None,
    gl_lines: Optional[list] = None,
) -> tuple:
    """写完销项六表,返回 (凭证号, 逐行 mode, 有无库存行, 诚实标注, 实际写的分录 [(SEQIT, ACCNUM, 借贷, 金额)])。
    ``srv`` / ``deferred_vat``:服务品销项税口径与口径 2 的「未到期销项税」科目(``service_vat.for_sale``);不给同以前。

    ``rec``(记录式写入的记录器):行照旧算,只记进 ``rec`` 不落盘(表只读打开取栏位、读现值)。科目余额标待重算要整张单(含 POS
    转账凭证)的分录一次算:给了 ``gl_lines`` 就把本单分录行交给调用方汇总,没给才在这里记 ``glbal_mark.ops``。"""
    prefix = entry.doctype  # IV / HS
    cash = prefix == "HS"
    # 按这套账自己的设置(2026-10-08):单据簿的日记账 / 默认部门;赊销的应收行记客户档上的科目、到期日按客户档
    # 付款期(以前恒用账套默认应收科目,62 套里 44% 的客户挂的不是它,控制科目与明细账对不上)。
    # 单号先定（K2）：票面号对上哪本销货簿就用那本簿的日记账 / 默认部门 / 计数器；POS 日汇总照旧自编
    following = None
    book_prefix = prefix
    if not entry.is_pos:
        books = _sales_books(account_dir, prefix)
        ar_read = _open(account_dir, "ARTRN", dbf.READ_ONLY)
        try:
            docnum, book_prefix, following = _sales_docnum(ar_read, books, prefix, docdate_be, entry.ref_no,
                                                              account_dir=account_dir)
        finally:
            ar_read.close()
    book = account_rules.book(account_dir, book_prefix)
    jnltyp = book.get("JNLTYP") or S.JNLTYP_SALES
    depcod = account_rules.department(depcod, book.get("DEPCOD", ""))
    duedat = None
    debits = [ln for ln in entry.lines if str(ln.get("side", "")).upper() == "D"]
    payterm = 0
    if cash:
        # 现销:Express 原生借现金(ISINFO.ACCNUM00),完全不碰应收(真实账套 1.4 万张 HS 无一例外;2026-10-08 核对)。
        # 载荷 21:人在引导卡上选了收款科目(``cash_account``,现金或银行,写前已核可记账)就借它
        cash_acc = entry.pay.account if entry.pay else entry.cash_account or account_rules.default_account(account_dir, "ACCNUM00")
        if debits and cash_acc and account_rules.postable_account(account_dir, cash_acc):
            debits[0]["acc"] = cash_acc
    else:
        if debits:
            debits[0]["acc"] = account_rules.control_account(
                account_dir, "ARMAS", entry.customer_code, str(debits[0].get("acc") or "")
            )
        payterm = account_rules.party_terms(account_dir, "ARMAS", entry.customer_code)[1]
        duedat = account_rules.due_date(docdat, payterm)
        if entry.due_date_be:
            # 载荷 21:复核卡上的到期日(票面写的 / 人改的)盖过客户档账期;账期天数 = 到期日 − 单据日(同原生:到期日 = 单据日 + 账期)
            duedat = S.be_yymmdd_to_greg(entry.due_date_be)
            payterm = (duedat - docdat).days
    name = entry.customer_name
    salesman = account_rules.party_salesman(account_dir, entry.customer_code)
    area = account_rules.party_area(account_dir, entry.customer_code)
    # 凭证表头与销项税记录的分店号 = 这家客户档的分店号(税表分店一栏;真账一致 99%+)。
    orgnum = master_create.party_orgnum(account_dir, "ARMAS", "CUSCOD", entry.customer_code)
    # 税表的称谓 / 名称 / 税号、单头地区、凭证摘要里的客户名：一律取这一档主档当下的值，不用票面识别出的（12-15 用户定，
    # ``master_create.party_face``）；现金客户、收银日汇总与查不到码照旧用票面
    # 收银日汇总（POS）照旧：原生 POS 汇总的税表行没有实录过（code review 12-15）
    face = None if entry.is_pos else master_create.party_face(account_dir, "ARMAS", "CUSCOD", entry.customer_code,
                                                              printed_tax=entry.customer_tax_id)
    if face is not None:
        name = face.display()
    vat_prename, vat_name, vat_tax = ((face.prename, face.name, face.tax_id) if face is not None
                                      else (entry.customer_prename, name, entry.customer_tax_id))
    flgvat, amount, aftdisc, total_, netval, netamt = amount_fields(
        cash, has_vat, base, vat, total
    )

    # V1 安全明细:仅 items_status==ok 落 STCRD。NXTSEQ 必须=明细行数(否则 Express 视作
    # 0 行清掉孤儿明细);表头模式(无明细)保持 audit_fields 默认,零回归。
    write_detail = entry.items_status == "ok" and bool(entry.items)
    nxtseq_override = {"NXTSEQ": str(len(entry.items))} if write_detail else {}

    ar = _open(account_dir, "ARTRN", dbf.READ_ONLY)
    try:
        # POS 日汇总票单号自编(HS + 佛历年月日 + 序号);票号起止写进销项税摘要与参考号
        if entry.is_pos:
            docnum = _next_docnum(ar, prefix, docdate_be, account_dir=account_dir, name="ARTRN")
        # 销项 ARTRN.VATPRD 真单恒空(税期记在 ISVAT);CSHRCV/IVCAMT 现销=含税·赊销=0。
        rec.append("ARTRN",
            {
                "RECTYP": S.SALES_RECTYP[prefix],
                "DOCNUM": docnum,
                "DOCDAT": docdat,
                "YOUREF": entry.ref_no,
                "FLGVAT": flgvat,
                "CUSCOD": entry.customer_code,
                "VATRAT": float(entry.vat_rate),
                "AMOUNT": amount,
                "AFTDISC": aftdisc,
                "TOTAL": total_,
                "NETVAL": netval,
                "VATAMT": _f(vat),
                "NETAMT": netamt,
                # 免税部分（载荷 `vat_fields` 的 AMTRAT0）：单头同销项税记录也记一份（Express 原生，实录第 10 条）；老账套没有这一栏不写
                **({"AMTRAT0": _f(Decimal(entry.vat_fields["AMTRAT0"]))}
                   if "AMTRAT0" in entry.vat_fields and "AMTRAT0" in {f.upper() for f in ar.field_names} else {}),
                "RCVAMT": netamt if cash else 0.0,
                "REMAMT": 0.0 if cash else netamt,
                "CSHRCV": netamt if cash else 0.0,
                "IVCAMT": netamt if cash else 0.0,
                **pay_method.head_fields(entry.pay, netamt, ar.field_names),  # 不是收现金的（载荷 30）
                "DOCSTAT": "N",
                "USERID": userid,
                **entered_today(ar),
                **audit_fields(docdat, depcod, has_vat, orgnum, duedat, srv=srv, settled=cash or not netamt),
                **({"VATDAT": None} if deferred_vat else {}),  # 口径 2:收款时 Express 才记税期(原生单头 VATDAT 空)
                **({"PAYTRM": payterm} if "PAYTRM" in ar.field_names else {}),
                # 销售员照 Express 取客户档上的（G-A15，11-12）；客户档没有就不写这一栏（同以前）
                **({"SLMCOD": salesman} if salesman and "SLMCOD" in {f.upper() for f in ar.field_names} else {}),
                # 地区照客户档（原生 69SINCER 97% 与主档一致；以前不写）；现金客户与收银日汇总同样照客户档（以前漏了，12-23）
                **({"AREACOD": area} if area and "AREACOD" in {f.upper() for f in ar.field_names} else {}),
                **nxtseq_override,
            }
        , native=True)
    finally:
        ar.close()

    line_modes = []
    cogs_rows = []  # V2-b:卖库存品的 COGS 分录(借成本/贷存货),接在 asset/rev/vat 之后
    if write_detail:
        items = inclusive_items(entry.items, flgvat, total)  # 现销价含税：明细 UNITPR / TRNVAL 记含税（同原生）
        # 混行(库存品 + 非库存,载荷 19,ERP 按行选出库 / 只记账,11-06):照载荷顺序分段写,每行 SEQNUM = 整张单的行号
        # (以前两条路各从 1 起会撞,V1 整单拒收);只有库存行扣库存、结转成本。只有一种行时调用与以前一字不差。
        segments = dbf_detail.runs(items, lambda it: str(it.get("item_mode") or "") == stock_sale.ITEM_MODE)
        whole = len(segments) == 1
        for stock, seqs, part in segments:
            numbered = {} if whole else {"seqs": seqs}
            if stock:
                modes, rows = stock_sale.write_stock_lines(
                    account_dir,
                    docnum,
                    docdat,
                    part,
                    entry.customer_code,
                    depcod=depcod,
                    userid=userid,
                    acccod=getattr(entry, "stock_acccod", ""),
                    slmcod=salesman,
                    **_located(locations, moves, costing),
                    **numbered,
                    rec=rec,
                )
                line_modes += modes
                cogs_rows = merge_gl_rows(cogs_rows + rows)
            else:
                line_modes += _write_stcrd_detail(
                    account_dir, docnum, docdat, entry, depcod, userid=userid, items=part, **_located(locations),
                    slmcod=salesman, **numbered, rec=rec,
                )

    if has_vat and not deferred_vat:  # 口径 2 开单不写销项税记录(收款时 Express 转)
        iv = _open(account_dir, "ISVAT", dbf.READ_ONLY)
        try:
            columns = {f.upper() for f in iv.field_names}
            # 载荷 9:来源按规则算好的金额栏(混有免税商品时 AMT01 只记应税部分);账套里没有的栏不写、记一笔
            given = {name: _f(Decimal(value)) for name, value in entry.vat_fields.items() if name in columns}
            if len(given) != len(entry.vat_fields):
                log.warning("ISVAT 没有这些栏,不写: %s", sorted(set(entry.vat_fields) - set(given)))
            rec.append("ISVAT",
                {
                    "VATREC": S.ISVAT_VATREC_OUTPUT,
                    "RECTYP": S.SALES_RECTYP[prefix],
                    "VATPRD": vatprd,
                    "VATDAT": docdat,
                    "DOCDAT": docdat,
                    "DOCNUM": docnum,
                    # 报税单号必须是票面那张的号,不是我们生成的凭证号 —— ภ.พ.30 销项税
                    # 报告出自本表,填 docnum 会让报告与客户手上的实体票对不上(税局按票号
                    # 核)。采购侧一直是 entry.ref_no,销项"镜像采购"时这一处抄反了。
                    "REFNUM": entry.ref_no,
                    "DESCRP": (pos_journal.vat_description(entry.pos_first, entry.pos_last) if entry.is_pos
                               else vat_name[:60]),
                    "AMT01": _f(base),
                    "VAT01": _f(vat),
                    "DOCSTAT": "N",
                    "TAXID": vat_tax,
                    "PRENAM": vat_prename[:15],
                    **({"ORGNUM": orgnum} if "ORGNUM" in columns else {}),
                    **untouched_tax_row(iv),
                    # 部门同单头（原生三张表都记：69SINCER 销项 ISVAT 4747 行带 SUTI；以前这一栏没写，12-15）
                    **({"DEPCOD": depcod} if depcod and "DEPCOD" in columns else {}),
                    **given,
                }
            , native=False)
        finally:
            iv.close()

    descrp = (f"ขายเชื่อให้ {name}" if prefix == "IV" else f"ขายสดให้ {name}")[:50]
    if entry.is_pos:
        descrp = pos_journal.sale_description(entry.pos_first, entry.pos_last)
    gj = _open(account_dir, "GLJNL", dbf.READ_ONLY)
    try:
        rec.append("GLJNL", S.journal_stamp(gj, {  # 稽核栏照原生（录入人 / 当天，``dbf_schema.journal_stamp``）
                "JNLTYP": jnltyp,
                "VOUDAT": docdat,
                "VOUCHER": docnum,
                "DESCRP": descrp,
                "TRNSTAT": "P",
                "DOCSTAT": "N",
                "CREBY": S.PEARNLY_USERID,  # 凭证建立人一律记机器标记（``dbf_schema.is_pearnly``）
            }, userid=userid), native=False)
    finally:
        gj.close()

    departmental = _department_accounts(account_dir) if depcod else frozenset()
    gl_rows = revenue_journal(account_dir, _gl_rows(entry), entry.items if write_detail else [], line_modes,
                              entry.items_account) + cogs_rows
    if deferred_vat:  # 口径 2:税那一行贷「未到期销项税」(原生 4124 / 4127 张)
        gl_rows = [(seq, deferred_vat if seq == S.SALES_SEQIT["output_vat"] else acc, side, amt)
                   for seq, acc, side, amt in gl_rows]
    gi = _open(account_dir, "GLJNLIT", dbf.READ_ONLY)
    written = [_gl_line(docnum, seqit, docdat, accnum, descrp, trntyp, amt, depcod, departmental)
               for seqit, accnum, trntyp, amt in gl_rows]
    try:
        for line in written:
            rec.append("GLJNLIT", S.journal_stamp(gi, line), native=True)
    finally:
        gi.close()
    if gl_lines is not None:
        gl_lines.extend(written)
    else:
        rec.extend(glbal_mark.ops(account_dir, written))  # 科目余额对应格标待重算（照 Express 原生，11-12）
    pay_method.record(account_dir, entry.pay, rec, docnum=docnum, docdat=docdat, amount=total, party=entry.customer_code, name=name,
                      depcod=depcod, userid=userid)

    if following is not None:  # 自己的号（日汇总的日期号、票面号）一律不动 Express 的下一个号，正好等于它也不动（12-23 D-25 实录）
        _set_running(account_dir, prefix, book_prefix, following, rec)
    notes = _update_arbal(account_dir, entry.customer_code, docdat, prefix, total, rec)
    # 赊销加客户余额，现销不动余额；最近销售日两种都记（原生，``master_create.move_party_balance``）
    master_create.move_party_balance(account_dir, "ARMAS", entry.customer_code, total if prefix == "IV" else None, dated=docdat, rec=rec)
    last_price.record(account_dir, docdat, rec)
    return docnum, line_modes, stock_sale.has_stock_lines(line_modes), notes, gl_rows


def _write_stcrd_detail(
    account_dir, docnum: str, docdat, entry, depcod: str = "", userid: str = S.PEARNLY_USERID, locations=None,
    items=None, seqs=None, slmcod: str = "", rec=None,
):
    """逐行写 STCRD(委托共用 dbf_detail·PEOPLE=客户码)。返回逐行 mode 结果。``items`` 不给用 ``entry.items``;
    ``seqs``:混行单分段写时这几行在整张单里的行号。"""
    return dbf_detail.write_stcrd_detail(
        account_dir,
        docnum,
        docdat,
        entry.items if items is None else items,
        entry.customer_code,
        entry.items_account,
        depcod=depcod,
        userid=userid,
        slmcod=slmcod,
        **_located(locations),
        **({"seqs": seqs} if seqs is not None else {}),
        rec=rec,
    )


EXPENSE_GROUP = "5"  # GLACC.GROUP:1 资产、2 负债、3 权益、4 收入、5 费用


def revenue_journal(account_dir, gl_rows, items, line_modes, items_account: str = ""):
    """收入照 Express 原生按物料科目组记(11-08,S 盘 95 本取证,``docs/work/2026-11-07-cc-sales-revenue-native-评估.md``):
    明细行的物料科目组配了收入科目 ``ISACC.ACCNUM03`` 且能记账 → 这一行的税前额从它原来那条收入贷方里扣出、改记 ACCNUM03
    (SEQIT 5,同科目合成一条);科目组没配 / 不能记账 / 是费用类照载荷(原生库存品几乎都没配,记账套默认收入 ACCNUM11,载荷本来就是它)。

    - 一行原来记在哪条收入:载荷收入有几条(ERP 按行科目拆)时找科目 = 这一行 ``account`` 的那条,再找 ``items_account`` 的那条,
      都没有用第一条;
    - 扣出的合计超过原来那条收入(行额与收入对不上,如整单折扣)→ 那一条整条照载荷,不改、不报错(以前就是照载荷写的)。
    """
    revenue_seq = S.SALES_SEQIT["revenue"]
    revenue = [i for i, row in enumerate(gl_rows) if row[0] == revenue_seq and row[2] == S.TRNTYP_CREDIT]
    lines = [(m.get("seq"), str(m.get("stkcod") or "").strip()) for m in line_modes or [] if isinstance(m, dict)]
    lines = [(seq, code) for seq, code in lines if code and isinstance(seq, int) and 1 <= seq <= len(items)]
    if not revenue or not lines:
        return gl_rows
    groups = account_rules.item_group_accounts(account_dir, [code for _seq, code in lines], "ACCNUM03")
    postable: Dict[str, bool] = {}
    moves: Dict[int, Dict[str, Decimal]] = {}
    for seq, code in lines:
        target = groups.get(code, "")
        item = items[seq - 1]
        amount = Decimal(str(item.get("amount") or "0"))
        if not target or amount <= 0:
            continue
        source = _revenue_row(gl_rows, revenue, str(item.get("account") or ""), items_account)
        if gl_rows[source][1] == target:
            continue
        if target not in postable:
            # 能记账、且不是费用类(GLACC.GROUP 5):S 盘 95 本原生非库存行贷科目组收入科目的,收入类 8.9 万行、负债类(预收定金)5,184、
            # 资产类 1,528、费用类只有 51 行——按品名配到采购侧建的费用品时照载荷记收入,不贷进费用科目(主会话 11-08)
            postable[target] = account_rules.postable_account(account_dir, target) \
                and account_rules.account_group(account_dir, target) != EXPENSE_GROUP
        if not postable[target]:
            continue
        bucket = moves.setdefault(source, {})
        bucket[target] = bucket.get(target, Decimal("0")) + amount
    out = []
    for i, row in enumerate(gl_rows):
        moved = sum(moves.get(i, {}).values(), Decimal("0"))
        if not moved:
            out.append(row)
            continue
        seqit, acc, side, amount = row
        rest = Decimal(str(amount)) - moved
        if rest < 0:
            log.warning("收入科目组改记跳过:行额 %s 超出收入 %s(%s)", moved, amount, acc)
            out.append(row)
            continue
        out += [(seqit, target, side, value) for target, value in moves[i].items()]
        if rest:
            out.append((seqit, acc, side, rest))
    return merge_gl_rows(out)


def revenue_entries(gl_rows) -> list:
    """实际记的收入贷方(SEQIT 5)[{acc, amount}]:随回执 ``meta.revenue`` 交回服务端,读回比分录按它(收入按科目组拆了科目,载荷里没有)。"""
    return [{"acc": str(acc).strip(), "amount": f"{Decimal(str(amount)):.2f}"} for seqit, acc, side, amount in gl_rows
            if seqit == S.SALES_SEQIT["revenue"] and side == S.TRNTYP_CREDIT]


def _revenue_row(gl_rows, revenue, account: str, items_account: str) -> int:
    """这一行原来记在哪条收入(下标):科目 = 行科目的那条 → 科目 = ``items_account`` 的那条 → 第一条。"""
    for wanted in (account.strip(), str(items_account or "").strip()):
        hit = next((i for i in revenue if wanted and str(gl_rows[i][1]).strip() == wanted), None)
        if hit is not None:
            return hit
    return revenue[0]


def merge_gl_rows(rows):
    """同一 (SEQIT, 科目, 借贷) 的分录合并成一条、按第一次出现的顺序(混行单几段库存行各自算出的成本分录,合起来与一次写完相同)。"""
    merged = {}
    for seqit, accnum, trntyp, amount in rows:
        key = (seqit, accnum, trntyp)
        merged[key] = merged.get(key, Decimal("0")) + Decimal(str(amount))
    return [(seqit, accnum, trntyp, amount) for (seqit, accnum, trntyp), amount in merged.items()]


def _update_arbal(account_dir: Path, cuscod: str, docdat, doctype: str, total: Decimal, rec) -> dict:
    """销项应收按单别 × 会计期分桶累加。IV(赊销)→ 'IV{期}',HS(现销)→ 'HS{期}'(规则见 :func:`arbal_ops`,记进 ``rec``)。

    期号是 ISPRD 财年期号 + 年槽,不是单号里的日历月(见 fiscal_period)。判不出就不写桶,
    把原因回给调用方上报 —— 猜一个 CY 出来是最坏的选项:客户对账单错了不报错,试算表照样平。
    """
    ops, notes = arbal_ops(account_dir, cuscod, docdat, doctype, total)
    rec.extend(ops)
    return notes


def arbal_ops(account_dir: Path, cuscod: str, docdat, doctype: str, total: Decimal) -> Tuple[list, dict]:
    """共享增量写（``shared_write``）用：同 :func:`_update_arbal` 的规则，算成操作清单而不写盘——客户那一行（未删）的月桶按增量加，
    没有就照旧追加一行。判不出期就不写桶，回 ``({}, {"arbal_not_written": 原因})``。"""
    from . import shared_write as W

    field, why = fiscal_period.resolve_month_field(account_dir, docdat, doctype.upper())
    if field is None:
        log.warning("ARBAL 月桶未写(会计需人工补记):%s", why)
        return [], {"arbal_not_written": why}
    t = _open(account_dir, "ARBAL", dbf.READ_ONLY)
    try:
        # 按 CUSCOD 索引只读这位客户的行（``stock_location.rows_where``），用不了索引照旧整表读
        for r in stock_location.rows_where(account_dir, t, "ARBAL", "CUSCOD", [cuscod]):
            if (r.CUSCOD or "").strip() == cuscod:
                return [W.Add("ARBAL", W.recno(r), {field: Decimal(total)})], {}
    finally:
        t.close()
    return [W.Append("ARBAL", {"CUSCOD": cuscod, field: _f(total)})], {}


# 写后读回只核对**本次追加**的行:写入前记下这几张表的行数,之后追加的行记录号都 >= 它。
_VERIFY_TABLES = ("ARTRN", "STCRD", "GLJNLIT", "ISVAT")


def _table_sizes(account_dir: Path) -> Dict[str, int]:
    sizes = {}
    for name in _VERIFY_TABLES:
        t = _open(account_dir, name, dbf.READ_ONLY)
        try:
            sizes[name] = len(t)
        finally:
            t.close()
    return sizes


def _appended(table, since: int, numbers=None):
    """本次追加的未删行。``numbers`` = APPLY 回报的这张表的行号：只读这几行（``cdx_lookup.records``，收款 12-03 的做法）；
    没给（开发回落以外的旧调用、单测）照旧从写前行数往后整表读（标准答案）。"""
    source = S.live_rows(table) if numbers is None else cdx_lookup.records(table, numbers)
    return (r for r in source if dbf.recno(r) >= since)


def _written(applied) -> Dict[str, List[int]]:
    """APPLY 回报的追加行 → ``{表名: [行号]}``。"""
    out: Dict[str, List[int]] = {}
    for table, number in getattr(applied, "appended", None) or ():
        out.setdefault(str(table).upper(), []).append(number)
    return out


def _verify(
    account_dir: Path,
    docnum: str,
    total: Decimal,
    has_vat: bool,
    *,
    base: Optional[Decimal] = None,
    detail_n: int = 0,
    has_stock: bool = False,
    since: Optional[Dict[str, int]] = None,
    stock_seqs=None,
    written: Optional[Dict[str, List[int]]] = None,
) -> None:
    """``written``：APPLY 回报的追加行号（``_written``），给了就只读这几行，没给照旧整表读。"""
    since = since or {}
    written = written or {}
    # 读回一律只看还算数的行。销项 DOCNUM 就是票面发票号,删单重推时新单与那条软删的旧单
    # 同号:连软删行一起读,ARTRN 会先命中旧行(拿旧 NETAMT/NXTSEQ 判新单),GLJNLIT 会把
    # 旧分录金额一起累加而判成借贷不平 —— 幂等闸放行之后,单据就改在这里被判失败回滚。
    ar = _open(account_dir, "ARTRN", dbf.READ_ONLY)
    try:
        hit = next(
            (r for r in _appended(ar, since.get("ARTRN", 0), written.get("ARTRN"))
             if (r.DOCNUM or "").strip() == docnum), None
        )
        if hit is None or abs(Decimal(str(hit.NETAMT)) - total) > Decimal("0.02"):
            ev = {
                "kind": "readback_verify",
                "table": "ARTRN",
                "docnum": docnum,
                "expected_total": float(total),
            }
            if hit is not None:
                ev["found_total"] = float(hit.NETAMT)
            raise _WriteError("ARTRN row missing or NETAMT mismatch", ERR_VERIFY, ev)
        if detail_n and (hit.NXTSEQ or "").strip() != str(detail_n):
            nxt = (hit.NXTSEQ or "").strip()
            raise _WriteError(
                f"ARTRN.NXTSEQ {hit.NXTSEQ!r} != line count {detail_n}",
                ERR_VERIFY,
                {
                    "kind": "readback_verify",
                    "table": "ARTRN",
                    "docnum": docnum,
                    "expected_lines": detail_n,
                    "found_lines": int(nxt) if nxt.isdigit() else None,
                },
            )
    finally:
        ar.close()

    if detail_n:
        _verify_detail(account_dir, docnum, base, detail_n, has_stock=has_stock,
                       since_recno=since.get("STCRD", 0), stock_seqs=stock_seqs, recnos=written.get("STCRD"))

    gi = _open(account_dir, "GLJNLIT", dbf.READ_ONLY)
    try:
        dr = cr = asset_dr = Decimal("0")
        rows = 0
        for r in _appended(gi, since.get("GLJNLIT", 0), written.get("GLJNLIT")):
            if (r.VOUCHER or "").strip() == docnum:
                rows += 1
                amt = Decimal(str(r.AMOUNT))
                if (r.TRNTYP or "").strip() == S.TRNTYP_DEBIT:
                    dr += amt
                    if (r.SEQIT or "").strip() == S.SALES_SEQIT["asset"]:
                        asset_dr += amt
                else:
                    cr += amt
        # V2-b:卖库存品多一对 COGS 分录(借成本/贷存货),dr/cr 各 +COGS 仍平。故校验
        # 「借贷平 + 资产借方(应收/现金)== 销售总额」,不再要求总借方==总额(否则 COGS 误判不平)。
        if rows < 2 or dr != cr or asset_dr != total:
            raise _WriteError(
                f"GL not balanced (dr={dr} cr={cr} asset={asset_dr} total={total} rows={rows})",
                ERR_VERIFY,
                {
                    "kind": "readback_verify",
                    "table": "GLJNLIT",
                    "docnum": docnum,
                    "expected_total": float(total),
                    "found_total": float(asset_dr),
                    "dr": float(dr),
                    "cr": float(cr),
                    "rows": rows,
                },
            )
    finally:
        gi.close()

    if has_vat:
        iv = _open(account_dir, "ISVAT", dbf.READ_ONLY)
        try:
            if not any(
                (r.DOCNUM or "").strip() == docnum
                and (r.VATREC or "").strip() == S.ISVAT_VATREC_OUTPUT
                for r in _appended(iv, since.get("ISVAT", 0), written.get("ISVAT"))
            ):
                raise _WriteError(
                    "ISVAT('S') row missing",
                    ERR_VERIFY,
                    {"kind": "readback_verify", "table": "ISVAT", "docnum": docnum},
                )
        finally:
            iv.close()


def _verify_detail(
    account_dir: Path,
    docnum: str,
    base: Optional[Decimal],
    detail_n: int,
    *,
    has_stock: bool = False,
    since_recno: int = 0,
    stock_seqs=None,
    recnos=None,
) -> None:
    """读回明细(委托共用 dbf_detail);不符 → 抛错触发回滚。V2-b 卖库存放行库存影响行(混行单只放行 ``stock_seqs`` 那几行)。
    ``recnos``:APPLY 回报的 STCRD 追加行号,给了只读这几行;没给照旧整表读。"""
    try:
        err = dbf_detail.verify_detail(
            account_dir, docnum, base, detail_n, allow_stock_impact=has_stock,
            since_recno=since_recno, stock_seqs=stock_seqs, recnos=recnos,
        )
    except dbf_detail.DetailVerifyError as e:
        # 明细读回不符:message 一字不改(既有按文本 match 的断言依赖),证据随第三参带走。
        raise _WriteError(e.message, ERR_VERIFY, evidence=e.evidence) from e
    if err:
        raise _WriteError(err, ERR_VERIFY)
