"""Express 账套 DBF 直写器(无人值守录入法 · 绕过界面写账套 DBF)。

输入 = Track A `purchase_adapter` 规整好的 P1 采购载荷。一张赊购(RR)写 6 表:
ISRUN(增号)→ APTRN(单头)→ ISVAT(进项税)→ GLJNL+GLJNLIT(分录 Dr 采购/Dr 进项税
= Cr 应付)→ APBAL(供应商应付按月桶累加)。明细行走 purchase_lines 路由:选库存的行真入
STCRD/STMAS,分录照原生直接记物料科目组科目(永续借存货、定期借购货,``purchase_lines.stock_journal``),其余行照旧不碰库存。

⚠️ 风险高(替闭源 Express 复刻过账)。强制护栏:**三重一致性闸 = 写盘目标 == 客户所选账套
(目录+账套名+ISINFO 公司)· 缺所选 fail-safe 拒** · 记录式写入(``shared_write``:一张单的行记成操作清单,一次交 runner
共享加锁执行、索引随写随更,Express 开着单据窗口也照写)· 读回校验借贷平,不符按撤销日志撤回。金额用 decimal 算、写库转
double(VFP `B`)·日期存公历。

真机写 live 账套留客户机器(本模块可对只读副本/合成表全 headless 测)。
"""

from __future__ import annotations

import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Optional

import dbf

from . import amount_only
from . import cdx_lookup
from . import cdx_reindex
from . import dbf_detail
from . import docno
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
from . import price_digits
from . import purchase_lines
from . import service_vat
from . import shared_write as W
from . import stock_chain
from . import stock_location
from . import stock_template
from . import unit_code
from . import write_verify
from .consistency import account_company_matches
from .write_result import DbfWriteResult  # noqa: F401  re-export · dbf_sales 与测试从本模块取
from .dbf_fields import (
    _f,
    amount_fields,
    inclusive_items,
    audit_fields,
    entered_today,
    exempt_as_untaxed,
    untouched_tax_row,
)  # noqa: F401  抽出·再导出供 dbf_sales 复用
from .dbf_schema import account_dir_allowed  # noqa: F401  re-export · 逻辑在 dbf_schema
from .logger import get_logger
from .purchase_adapter import (
    ALLOWED_ACCOUNT_SETS,
    ERR_ENTRY_NOT_BALANCED,
    PurchaseEntry,
    build_purchase_entry,
    validate_purchase_payload,
)

log = get_logger(__name__)

ERR_VALIDATION = "PAYLOAD_INVALID"
ERR_ACCOUNT_DIR = "ACCOUNT_DIR_NOT_ALLOWED"
ERR_COMPANY = "ACCOUNT_COMPANY_MISMATCH"
ERR_NEW_SUPPLIER = "SUPPLIER_NOT_IN_APMAS"
ERR_FIELD_WIDTH = "FIELD_TOO_LONG"
ERR_WRITE = "DBF_WRITE_FAILED"
ERR_VERIFY = "READBACK_VERIFY_FAILED"
ERR_INDEX = "CDX_REINDEX_FAILED"  # CDX 重建/索引回查失败 → 回滚,Express 查不到
ERR_REINDEX_UNAVAILABLE = "REINDEX_UNAVAILABLE"  # 正式包缺 cdx_reindex_runner → 不写、转人工(10-25)
ERR_WAITING_LOCK = "ACCOUNT_BUSY_LOCKED"  # Express 占用账套 → 回滚,稍后自动重试(非失败)
ERR_UNDO_INCOMPLETE = "WRITE_UNDO_INCOMPLETE"  # 共享增量写失败后按撤销日志没撤干净(shared_write) → 不再重试,转人工核对这张单
ERR_SUPPLIER_DUP = "SUPPLIER_DUP_SUSPECTED"  # 疑似重复供应商 → 不建,转人工确认
ERR_SUPPLIER_AMBIGUOUS = "SUPPLIER_BRANCH_AMBIGUOUS"  # 同税号多分店档定不出唯一 → 转人工
ERR_DEFERRED_VAT = "ACCOUNT_NOT_POSTABLE"  # 口径 2 的「未到期进项税」科目(ISINFO.ACCNUM28)没设或不能记账 → 不写,转人工
ERR_SERVICE_VAT = service_vat.CHOICE_CODE  # 赊购单服务品进项税口径账套历史定不了、载荷也没给 → 不写,转人工选一次
ERR_GROUP_ACCOUNT = "ITEM_GROUP_ACCOUNT_MISSING"  # 物料科目组的存货 / 购货科目不在科目表(原生 1155 拒存)→ 不写,转人工(11-08)
ERR_STOCK_IN = "STOCK_IN_FAILED"  # 采购入库路失败(混行/数量成本非法/建档失败)→ 交会计
# 载荷 4 的仓库码不合格 / 不在这套账的仓库代码表(ISTAB 21)里 → 整单不写,不回落主仓(见 stock_location)
ERR_LOCATION = stock_location.ERR_LOCATION

# 真表定宽列上限(逆向 DATAT):超长 → 写前拒,绝不溢出/截断坏 Express。
_MAX_REFNUM = 15
_MAX_SUPCOD = 10
_MAX_TAXID = 15
_MAX_ACCNUM = 15


def _field_overflow(entry: PurchaseEntry) -> Optional[str]:
    """定宽列超长检查(写前快速失败)。返回错误描述或 None。"""
    checks = [
        ("ref_no (REFNUM)", entry.ref_no, _MAX_REFNUM),
        ("supplier_code (SUPCOD)", entry.supplier_code, _MAX_SUPCOD),
        ("tax_id (TAXID)", entry.supplier_tax_id, _MAX_TAXID),
    ]
    for label, val, limit in checks:
        if len((val or "").encode("cp874", "replace")) > limit:
            return f"{label} exceeds {limit} bytes: {val!r}"
    for ln in entry.lines:
        acc = str(ln.get("acc") or "")
        if len(acc.encode("cp874", "replace")) > _MAX_ACCNUM:
            return f"ACCNUM exceeds {_MAX_ACCNUM} bytes: {acc!r}"
    return None


def _open(account_dir: Path, name: str, mode):
    t = S.Table(str(account_dir / f"{name}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(mode)
    return t


def _department_accounts(account_dir: Path) -> frozenset:
    """科目表里「使用部门」= Y 的科目:Express 在这些科目的分录行上记单据的部门码,其余科目不记。

    真账(69SINCER)进项 1702/1702 行照此规律(52-01 进货成本、11-01 现金带部门,53 费用不带);
    2026-09-28 真机复测推送的分录一律没带部门。读不到科目表 / 没有这一列 → 空集(照旧不带)。"""
    try:
        t = _open(account_dir, "GLACC", dbf.READ_ONLY)
    except Exception:
        return frozenset()
    try:
        if "USEDEP" not in t.field_names:
            return frozenset()
        return frozenset(
            (r.ACCNUM or "").strip()
            for r in S.live_rows(t)
            if (r.USEDEP or "").strip().upper() == "Y"
        )
    finally:
        t.close()


def _gl_line(docnum, seqit, docdat, accnum, descrp, trntyp, amt, depcod, departmental) -> dict:
    row = {
        "VOUCHER": docnum,
        "SEQIT": seqit,
        "VOUDAT": docdat,
        "ACCNUM": accnum,
        "DESCRP": descrp,
        "TRNTYP": trntyp,
        "AMOUNT": float(amt),
    }
    if depcod and str(accnum).strip() in departmental:
        row["DEPCOD"] = depcod
    return row


def _next_docnum(aptrn, prefix: str, docdate_be: str, *, account_dir=None, name: str = "APTRN") -> str:
    """DOCNUM = PREFIX + 佛历YYMMDD + '-' + 当日序号(3位)。扫 APTRN 取当日最大 +1。

    ⚠️ 这里**故意连软删行一起扫**(与 _verify 相反)。号是给人看的凭证编号,
    删掉的 RR690531-002 在会计手上、在打印件上仍是"用过的号";跳过软删行就会把它再发一次,
    PACK 前后同号两张单撞在一起。查重问"还算不算数",发号问"用没用过",判据本就不同。

    给了 ``account_dir``(``name`` = 这张表的表名)走发号水位(``docno.next_number``,12-04 方案 F:只读上次之后新增的行,
    结论与整表扫一致);没给照旧整表扫(标准答案)。
    """
    head = f"{prefix}{docdate_be}-"
    if account_dir is not None:
        return docno.next_number(account_dir, name, head, opened=aptrn)
    return f"{head}{docno.scan_max(S.all_rows(aptrn), head) + 1:03d}"


class StepClock:
    """一张单写盘各步耗时(秒),写进日志一行 `[timing]`,用来找推送慢在哪(2026-09-28 压测:约 10 秒一张、
    每第三张 30–35 秒,现有日志看不出卡在哪一步)。只计时,不改任何写盘行为。"""

    def __init__(self, direction: str):
        self.direction = direction
        self.started = self.last = time.monotonic()
        self.steps: Dict[str, float] = {}

    def lap(self, name: str) -> None:
        now = time.monotonic()
        self.steps[name] = round(now - self.last, 2)
        self.last = now

    def log(self, docnum: str, outcome: str) -> None:
        total = round(time.monotonic() - self.started, 2)
        log.info(
            "[timing] %s %s %s total=%.2fs %s",
            self.direction,
            docnum or "-",
            outcome,
            total,
            " ".join(f"{k}={v:.2f}" for k, v in self.steps.items()),
        )


@S.entry("write_purchase", write=True)   # 写单入口（ADR-029）：整张单同一份大表只读一次，写盘时清空
def write_purchase(
    payload: Dict[str, Any],
    account_dir: str | Path,
    *,
    userid: str = S.PEARNLY_USERID,
    depcod: str = "",
    allowed_sets: tuple = ALLOWED_ACCOUNT_SETS,
    selected_dir: str = "",
    expected_company: str = "",
    **retired,
) -> DbfWriteResult:
    """把一张采购票直写进账套 DBF。失败整体回滚,绝不留半截单。

    三重一致性闸(客户所选账套·缺所选 fail-safe 拒):allowed_sets=账套名(C3)+
    selected_dir=写盘目录(C2)+ expected_company=目标 ISINFO 公司(防同尾目录串账套)。

    记录式写入(``shared_write``,Express 开着单据窗口也照写,12-03):写前检查与业务计算不变,要动的行记成操作清单,一次交 runner
    共享加锁执行、索引随写随更;读回不符按撤销日志撤回。不整表备份、不整表重建、不整份拷回。

    ``retired``:以前的 ``make_backup`` / ``index_batch``(整表备份、批末重建索引,都已删)——老调用方还在传,收下不用;别的键照常报错。
    """
    unknown = set(retired) - {"make_backup", "index_batch"}
    if unknown:
        raise TypeError(f"write_purchase() got unexpected keyword arguments {sorted(unknown)}")
    clock = StepClock("purchase")
    v = validate_purchase_payload(payload, allowed=allowed_sets)
    if not v.ok:
        return DbfWriteResult(
            False, error_code=ERR_VALIDATION, error=f"{v.error_code}: {v.detail}"
        )
    entry = build_purchase_entry(payload)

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
    if entry.vat_fields and not account_rules.per_item_vat(account_dir):
        payload = exempt_as_untaxed(payload)
        entry = build_purchase_entry(payload)
    by_vat = product_master.same_name_by_vat(account_dir, payload)
    if by_vat is not payload:
        payload, entry = by_vat, build_purchase_entry(by_vat)
    # 没有明细的票补一行「编码 = 科目码」的服务品（11-24：只有单头的单在 Express 里修改再存会被清零，见 ``amount_only``）
    amount_only.fill(entry, payload, account_dir)
    if not (entry.supplier_code or entry.supplier_name):
        return DbfWriteResult(
            False,
            error_code=ERR_NEW_SUPPLIER,
            error="supplier has neither code nor name",
        )
    overflow = _field_overflow(entry)
    if overflow:
        return DbfWriteResult(False, error_code=ERR_FIELD_WIDTH, error=overflow)
    remarks_error = remarks_problem(entry)
    if remarks_error:
        return DbfWriteResult(False, error_code=remarks_error[0], error=remarks_error[1])
    # 逐行写进哪个仓、维护 STLOC(没带仓库码:账套有 STLOC 就按主仓记,没有 STLOC → None,整条写路不碰它)
    try:
        locations = stock_location.plan(account_dir, payload)
    except stock_location.LocationError as exc:
        return DbfWriteResult(False, error_code=ERR_LOCATION, error=str(exc))

    docdate_be = str(payload["docdate_be"])
    prefix = entry.doctype  # RR / HP
    docdat = S.be_yymmdd_to_greg(docdate_be)
    # 载荷带 respect_period_lock（ERP 1.12.0 起，Cowork 12-22 起）：单据日期所在的会计期在 Express 里已关账（上一年度账套常全年锁）→ 不写，
    # 回 PERIOD_LOCKED 转人工，单据上显示原因。
    if payload.get("respect_period_lock") and fiscal_period.locked(account_dir, docdat):
        return DbfWriteResult(False, error_code=fiscal_period.ERR_PERIOD_LOCKED,
                              error=f"accounting period of {docdat} is locked in Express")
    # 载荷 21（引导录入，guided）的新键：值不在这本账套里整单拒收；引导模式下原来「缺了就用默认值写」的情形（新物料单位解析不出、
    # 单位对不上、现金科目不能记账）整单不写，带候选回去出题
    refusal = guided.invalid_values(account_dir, payload, guided.STOCK_IN, "supplier") \
        or guided.choices_needed(account_dir, payload, guided.STOCK_IN)
    if refusal:
        return DbfWriteResult(False, error_code=refusal.code, error=refusal.detail, choice=refusal.choice)
    entry.pay, refused = pay_method.plan(account_dir, payload)
    if refused:
        return DbfWriteResult(False, error_code=refused[0], error=refused[1])
    vatprd = S.be_yymmdd_to_greg(payload.get("vat_period_be") or docdate_be)
    base, vat, total = (
        Decimal(entry.base_amount),
        Decimal(entry.vat_amount),
        Decimal(entry.total_amount),
    )
    # 整单免税（来源标了免税行、带 `vat_fields`：AMT01 0、AMTRAT0 全额），开了「按商品记增值税」的账套照原生主流也是有税的单：价格类型 1 / 2、单头 AMTRAT0
    # 记全额、明细 VATCOD '0'，不写进项税记录（语料 5,078 张全免税进货单：这样记的 55%，价格类型 0 的 28%，另写了税记录的 5%；
    # 主会话 10-29）。没开的账套在前面已换成无增值税的写法（``exempt_as_untaxed``，12-22）。供应商不开税票、没有免税行的单是 FLGVAT 0
    has_vat = vat > 0 or bool(entry.vat_fields)

    # 不查重:账套里已有同号 / 同票的单照写(用户 2026-09-30、2026-10-08:Express 手工录入也不拦重复)。
    try:
        # 人已确认新建(confirmed_new):不走级联找档,只认「要建的这一条已经在了」(同一对方连着两张都带 confirmed_new,
        # 第二张复用第一张建的档,12-04)。worker 持着账套写者锁(PEARNLY.LCK)调到这里,找与建之间别的电脑写不进来
        # 人选新建时账套里已有的同一身份候选(载荷 rejected_codes,12-05)一律不认;同一身份定不出唯一照建,不转人工
        if entry.supplier_code:
            existing_code = entry.supplier_code
        elif entry.supplier_confirmed_new:
            existing_code = master_create.find_confirmed_new_supplier_code(
                account_dir,
                entry.supplier_tax_id,
                entry.supplier_name,
                branch=entry.supplier_branch,
                rejected=entry.supplier_rejected_codes,
            )
        else:
            existing_code = master_create.find_supplier_code(
                account_dir,
                entry.supplier_tax_id,
                entry.supplier_name,
                branch=entry.supplier_branch,
            )
    except master_create.AmbiguousPartyMatch as exc:
        # 连锁同税号多档且分店号/名字定不出唯一 → 转人工,绝不静默挂错分店。
        return DbfWriteResult(False, error_code=ERR_SUPPLIER_AMBIGUOUS, error=str(exc))
    if existing_code:
        entry.supplier_code = existing_code
    elif not entry.supplier_confirmed_new and master_create.suspected_supplier_dup(account_dir, entry):
        # 新供应商疑似重复(核心名相似·税号不同)→ 不静默建重复户,转人工确认。
        return DbfWriteResult(False, error_code=ERR_SUPPLIER_DUP, error="dup")
    # 服务品进项税口径(SRV_VATTYP,10-29):赊购单有服务品(或没有明细)时按这本账套的历史定(service_vat),定不了用载荷里人选的,
    # 都没有就不写、转人工让人选一次(以前恒写 1,语料里一贯 2 的供应商被记错)。现购单、只有库存品的赊购单、没有税的照原生
    write_detail = entry.items_status == "ok" and bool(entry.items)
    srv = service_vat.for_purchase(
        account_dir, has_vat=has_vat, cash=prefix == "HP",
        service=not write_detail or any(str(it.get("item_mode") or "").strip() != dbf_detail.ITEM_MODE_STOCK for it in entry.items),
        supplier_code=existing_code, chosen=payload.get(service_vat.PAYLOAD_KEY) or "")
    if srv is None:
        return DbfWriteResult(False, error_code=ERR_SERVICE_VAT,
                              error=f"service input VAT basis of supplier {existing_code or entry.supplier_name!r} not decided")
    # 口径 2(เกณฑ์เงินสด)照原生:进项税借「未到期进项税」(账套设置 ISINFO.ACCNUM28)、单头 VATPRD 空、开单不写进项税记录,
    # 付款时 Express 才转进项税(语料 78 / 78 张没有 ISVAT、6,690 行挂 ACCNUM28;10-30)。科目不能记账就不写、转人工,不挂普通进项税科目
    deferred_vat = ""
    if srv == service_vat.CASH_BASIS:
        deferred_vat = account_rules.default_account(account_dir, service_vat.DEFERRED_VAT_SLOT)
        if not (deferred_vat and account_rules.postable_account(account_dir, deferred_vat)):
            return DbfWriteResult(False, error_code=ERR_DEFERRED_VAT,
                                  error=f"deferred input VAT account {deferred_vat!r} (ISINFO.{service_vat.DEFERRED_VAT_SLOT}) "
                                        "is not postable")
    records_vat = vat > 0 and not deferred_vat

    clock.lap("checks")
    return _write_purchase_shared(
        account_dir, entry, payload, docdat, vatprd, base, vat, total, has_vat, prefix, userid, depcod,
        srv=srv, deferred_vat=deferred_vat, records_vat=records_vat, locations=locations,
        existing_code=existing_code, clock=clock)


def _write_purchase_shared(account_dir, entry, payload, docdat, vatprd, base, vat, total, has_vat, prefix, userid, depcod, *,
                           srv, deferred_vat, records_vat, locations, existing_code, clock) -> DbfWriteResult:
    """记录式写入一张采购票(``shared_write``):与旧写法同一套行的算法记成操作清单 → ``W.commit``(探独占 → APPLY → 读回,
    读回不符按撤销日志撤回)。新建的供应商 / 商品 / 科目在 APPLY 前从记录器取出,读回时逐个核对(同码被 Express 同时新建也在这里拦)。"""
    rec = W.Recorder(account_dir)
    docnum = ""
    moves = [] if locations is not None else None
    costing: dict = {}
    try:
        with W.recording(rec):  # 记录期间按码读主档(新供应商的分店号、新品的单位)也看得见本单待追加的行
            unit_code.create_missing(account_dir, payload.get("items") or (), rec)
            entry.supplier_code = master_create.ensure_supplier(account_dir, entry, created_date=docdat, userid=userid,
                                                                rec=rec)
            created_supplier = bool(not existing_code)
            docnum, line_modes, has_stock, notes, gl_rows = _write_all(
                account_dir, entry, payload, docdat, vatprd, base, vat, total, has_vat, prefix, userid, depcod,
                srv=srv, deferred_vat=deferred_vat, rec=rec, **_located(locations, moves, costing))
            stloc_expected, notes = record_locations(account_dir, moves, notes, rec=rec)
            chain_expected = record_chains(account_dir, costing, rec=rec)
            remarks = dbf_remarks.write(account_dir, docnum, enumerate(entry.items, start=1), rec=rec)
            price_digits.check_quantities(account_dir, rec)
        parties = master_create.created_parties(rec)
        nonstock, stock = product_master.created_codes(rec)
        accounts, units = product_master.created_accounts(rec), unit_code.created_codes(rec)
    except Exception as e:  # 记录阶段一个字节都没写
        clock.lap("failed_step")
        clock.log(docnum, "refused")
        log.exception("dbf write failed before anything was written")
        return DbfWriteResult(False, error_code=_error_code(e), error=str(e),
                              evidence=e.evidence if isinstance(e, _WriteError) else None)
    clock.lap("record")
    detail_n = len(entry.items) if (entry.items_status == "ok" and entry.items) else 0

    def readback(applied) -> None:
        clock.lap("apply")
        _verify(account_dir, docnum, total, records_vat, base=base, detail_n=detail_n, has_stock=has_stock,
                stock_seqs=dbf_detail.stock_line_numbers(line_modes), written=_written(applied),
                paid_seqit=pay_method.SEQIT_PAID if entry.pay else S.SEQIT["ap"])
        verify_locations(account_dir, stloc_expected)
        verify_chains(account_dir, chain_expected)
        check_remarks(account_dir, docnum, remarks)
        problem = master_create.verify_created(account_dir, parties) \
            or product_master.verify_created(account_dir, nonstock, stock, accounts) \
            or unit_code.verify_created(account_dir, units) \
            or pay_method.problem(account_dir, entry.pay, docnum, total, _written(applied))
        if problem:
            raise _WriteError(problem, ERR_VERIFY)
        clock.lap("verify")
        _verify_index(account_dir, cdx_reindex.TAG_AP_DOCNUM, docnum, shared=True)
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
            log.exception("dbf write readback failed and the undo did not finish")
            return DbfWriteResult(False, error_code=ERR_UNDO_INCOMPLETE, error=str(e))
        if getattr(e, "code", "") == ERR_WAITING_LOCK:  # 新码 Express 同一刻也建了(master_create.CodeTakenMeanwhile):已撤回,稍后重写另发码
            clock.log(docnum, "waiting")
            return DbfWriteResult(False, error_code=ERR_WAITING_LOCK, error=str(e))
        clock.log(docnum, "rolled_back")
        log.exception("dbf write readback failed, undone")
        return DbfWriteResult(False, error_code=_error_code(e), error=str(e),
                              evidence=e.evidence if isinstance(e, _WriteError) else None)
    # 写完顺手核对(第 3 期第 6 条):只报不回滚,随回执 meta.verify 交回
    verify = write_verify.check(account_dir, write_verify.Expected(
        side="purchase", docnum=docnum, party_code=entry.supplier_code, docdat=docdat,
        rectyp=S.RECTYP[prefix], refnum=entry.ref_no, lines=gl_rows,
        tax_id=entry.supplier_tax_id, branch=entry.supplier_branch, has_vat=records_vat,
        department=write_verify.wanted_department(depcod)))
    clock.lap("write_check")
    product_master.backfill_committed(account_dir)
    if applied.notes:  # 写入时段内 Express 同时存的凭证借贷不平(只报,不动它的单)
        notes = {**(notes or {}), **applied.notes}
    clock.log(docnum, "ok")
    return DbfWriteResult(True, docnum=docnum, backup_dir=None, party_code=entry.supplier_code,
                          created_party=created_supplier, line_modes=line_modes, notes=notes, verify=verify)


class _WriteError(Exception):
    """写盘失败。args 保持 (message[, code]) —— 既有 len(e.args)>1 / args[1] 取码、
    str(e) 取文本的判读一字不变;evidence 只挂属性不进 args,避免诊断数据串进错误文本。"""

    def __init__(self, message, code=None, evidence=None):
        if code is not None:
            super().__init__(message, code)
        else:
            super().__init__(message)
        self.evidence = evidence


def _error_code(e: Exception) -> str:
    """异常 → 云端错误码。入库路的失败单独给码,会计一眼知道是"库存"这步卡住而非写盘出错。"""
    if isinstance(e, purchase_lines.GroupAccountMissing):
        return ERR_GROUP_ACCOUNT
    if isinstance(e, product_master.StockUnitMissing) or isinstance(e.__cause__, product_master.StockUnitMissing):
        return product_master.StockUnitMissing.code
    if isinstance(e, purchase_lines.StockLineError):
        # 入库路新建库存品挂的存货科目组不合格:单独给码,产品端让人选一次组(见 stock_template.ERR_STOCK_GROUP)
        return (stock_template.ERR_STOCK_GROUP if isinstance(e.__cause__, stock_template.InventoryAccountUnfit)
                else ERR_STOCK_IN)
    if isinstance(e, (product_master.AccountItemIsStock, price_digits.QuantityTooFine)):
        return e.code  # 直接记科目要的商品码已是库存品:交人(1.12.11)
    if isinstance(e, _WriteError) and len(e.args) > 1:
        return e.args[1]
    return ERR_WRITE


def _writable(account_dir, name: str, rec: W.Recorder):
    """要写的表:只读打开(取栏位、读现值),写的内容记进记录器 ``rec``。"""
    return _open(account_dir, name, dbf.READ_ONLY)


def _append(table, name: str, rec: W.Recorder, row: dict, *, native: bool) -> None:
    """追加一行记进 ``rec``:``native`` 同 ``S.append_native``(行号类栏右对齐),否则同 ``table.append``。``table`` 留着与调用口一致。"""
    rec.append(name, row, native=native)


def _vat_department(table, depcod: str) -> dict:
    """税记录的部门（同单头 DEPCOD）：没有部门或表里没有这一列就不写。"""
    return {"DEPCOD": depcod} if depcod and "DEPCOD" in {f.upper() for f in table.field_names} else {}


def _vat_branch(table, orgnum: int) -> dict:
    """税记录的分店号列(真表有 ORGNUM;老表没有这一列就不写)。"""
    return {"ORGNUM": int(orgnum or 0)} if "ORGNUM" in {f.upper() for f in table.field_names} else {}


def _write_all(
    account_dir,
    entry,
    payload,
    docdat,
    vatprd,
    base,
    vat,
    total,
    has_vat,
    prefix,
    userid,
    depcod="",
    *,
    srv=None,
    deferred_vat="",
    locations=None,
    moves=None,
    costing=None,
    rec: W.Recorder,
) -> tuple:
    """把采购六表要写的行记进 ``rec``(记录式写入,不落盘;表只读打开取栏位),返回 (凭证号, 逐行 mode, 有无库存行, 诚实标注,
    实际写的分录 [(SEQIT, ACCNUM, 借贷, 金额)])。"""
    rectyp = S.RECTYP[prefix]
    paid = prefix == "HP"
    # 按这套账自己的设置(2026-10-08):这本单据簿挂哪本日记账、设没设默认部门;赊购的应付行记供应商档上的科目、
    # 到期日按供应商档的付款期(以前恒用账套默认应付科目、到期日 = 单据日期)。
    book = account_rules.book(account_dir, prefix)
    jnltyp = book.get("JNLTYP") or S.JNLTYP_PURCHASE
    depcod = account_rules.department(depcod, book.get("DEPCOD", ""))
    duedat = None
    # 期末盘存制的账套:采购借记账套的「购货」科目(ISINFO.ACCNUM18),不借存货;库存行另按物料科目组的购货科目记(``stock_journal``)
    # (以前一律借账套默认存货科目 ACCNUM04,7 套期末盘存制账套记错科目)。只换默认存货科目,会计选过的科目不动。
    periodic = account_rules.periodic_inventory(account_dir)
    if periodic:
        debits = [ln for ln in entry.lines if str(ln.get("side", "")).upper() == "D"]
        stock_default = account_rules.default_account(account_dir, "ACCNUM04")
        purchases = account_rules.default_account(account_dir, "ACCNUM18")
        if debits and stock_default and str(debits[0].get("acc") or "") == stock_default \
                and account_rules.postable_account(account_dir, purchases):
            debits[0]["acc"] = purchases
    credits = [ln for ln in entry.lines if str(ln.get("side", "")).upper() == "C"]
    payterm = 0
    if paid:
        # 现购:Express 原生贷现金(ISINFO.ACCNUM00),完全不碰应付(真实账套 2165 张 HP 无一例外;2026-10-08 核对)。
        # 以前贷应付、表头却写已付 → 应付控制科目虚挂一笔。
        # 载荷 21:人在引导卡上选了付款科目(``cash_account``,写前已核可记账)就贷它
        cash = entry.pay.account if entry.pay else entry.cash_account or account_rules.default_account(account_dir, "ACCNUM00")
        if credits and cash and account_rules.postable_account(account_dir, cash):
            credits[0]["acc"] = cash
        # 单据上的付款天数照供应商档记，到期日仍是单据日（原生 HP0000091：档上 30 天存出 30，12-23）
        payterm = account_rules.party_terms(account_dir, "APMAS", entry.supplier_code)[1]
    else:
        if credits:
            credits[0]["acc"] = account_rules.control_account(
                account_dir, "APMAS", entry.supplier_code, str(credits[0].get("acc") or "")
            )
        payterm = account_rules.party_terms(account_dir, "APMAS", entry.supplier_code)[1]
        duedat = account_rules.due_date(docdat, payterm)
        if entry.due_date_be:
            # 载荷 21:复核卡上的到期日(票面写的 / 人改的)盖过供应商档账期;账期天数 = 到期日 − 单据日(同原生:到期日 = 单据日 + 账期)
            duedat = S.be_yymmdd_to_greg(entry.due_date_be)
            payterm = (duedat - docdat).days
    name = entry.supplier_name
    # 凭证表头与进项税记录的分店号 = 这家供应商档的分店号(税表分店一栏;真账一致 99%+)。
    orgnum = master_create.party_orgnum(account_dir, "APMAS", "SUPCOD", entry.supplier_code)
    # 税表的称谓 / 名称 / 税号、凭证摘要里的供应商名：一律取这一档主档当下的值，不用票面识别出的（12-15 用户定，
    # ``master_create.party_face``，同销项）；查不到码照旧用票面
    face = master_create.party_face(account_dir, "APMAS", "SUPCOD", entry.supplier_code, printed_tax=entry.supplier_tax_id,
                                    rec=rec)
    if face is not None:
        name = face.display()
    vat_prename, vat_name, vat_tax = ((face.prename, face.name, face.tax_id) if face is not None
                                      else (entry.supplier_prename, name, entry.supplier_tax_id))
    flgvat, amount, aftdisc, total_, netval, netamt = amount_fields(
        paid, has_vat, base, vat, total
    )

    # V1 安全明细(镜像销项):仅 items_status==ok 落 STCRD,NXTSEQ 必须=明细行数。
    write_detail = entry.items_status == "ok" and bool(entry.items)
    nxtseq_override = {"NXTSEQ": str(len(entry.items))} if write_detail else {}

    ap = _writable(account_dir, "APTRN", rec)
    try:
        docnum = _next_docnum(ap, prefix, str(payload["docdate_be"]), account_dir=account_dir)
        _append(ap, "APTRN", rec,
            {
                "RECTYP": rectyp,
                "DOCNUM": docnum,
                "DOCDAT": docdat,
                "REFNUM": entry.ref_no,
                "VATPRD": vatprd if has_vat and not deferred_vat else None,  # 口径 2 付款时才定税期
                "SUPCOD": entry.supplier_code,
                "FLGVAT": flgvat,
                "VATRAT": float(entry.vat_rate),
                "AMOUNT": amount,
                "AFTDISC": aftdisc,
                "TOTAL": total_,
                "NETVAL": netval,
                "VATAMT": _f(vat),
                "NETAMT": netamt,
                # 免税部分（载荷 `vat_fields` 的 AMTRAT0）：单头同进项税记录也记一份（原生 HP67012204）；老账套没有这一栏不写
                **({"AMTRAT0": _f(Decimal(entry.vat_fields["AMTRAT0"]))}
                   if "AMTRAT0" in entry.vat_fields and "AMTRAT0" in {f.upper() for f in ap.field_names} else {}),
                "REMAMT": 0.0 if paid else netamt,
                "PAYAMT": netamt if paid else 0.0,
                "CSHPAY": netamt if paid else 0.0,
                # 现购一张付清：RCVAMT 同净额（照原生，285 张现金、1 张转账都是；以前没写、停在 0，12-23 D-26）；赊购原生是 0，照旧不写
                **({"RCVAMT": netamt} if paid and "RCVAMT" in ap.field_names else {}),
                **pay_method.head_fields(entry.pay, netamt, ap.field_names),  # 不是付现金的（载荷 30）
                "PVATPRORAT": "-",
                "DOCSTAT": "N",
                "USERID": userid,
                **entered_today(ap),
                **audit_fields(docdat, depcod, has_vat, orgnum, duedat, srv=srv, settled=paid or not netamt),
                # 口径 2:付款时 Express 才记税期(原生单头 VATDAT 空,70EXP\test 代录 RR0000031;同销货 dbf_sales)
                **({"VATDAT": None} if deferred_vat else {}),
                # 单据上的付款天数(真账 RR 89% 等于供应商档的);老合成表没有这一列就不写
                **({"PAYTRM": payterm} if "PAYTRM" in ap.field_names else {}),
                **nxtseq_override,
            }
        , native=True)
    finally:
        ap.close()

    # 明细行路由:选库存的行真入库,回吐按物料科目组累计的入库额;分录里这部分从采购借方扣出、直接记科目组科目(原生,11-07)。
    gl_rows = purchase_lines.journal_rows(entry)
    if deferred_vat:
        # 口径 2：进项税那一行改借「未到期进项税」（同原生）
        gl_rows = [(seq, deferred_vat if seq == S.SEQIT["input_vat"] else acc, side, amt) for seq, acc, side, amt in gl_rows]
    line_modes, groups, changes = [], {}, {}
    adjusted: frozenset = frozenset()
    if write_detail:
        line_modes, groups = purchase_lines.write_detail(
            account_dir, docnum, docdat, entry, gl_rows, depcod=depcod, userid=userid,
            items=inclusive_items(entry.items, flgvat, total),  # 现购价含税：明细记含税（同原生）
            changes=changes, **_located(locations, moves, costing), rec=rec,
        )
        gl_rows = purchase_lines.stock_journal(account_dir, gl_rows, groups, getattr(entry, "items_account", ""),
                                               periodic=periodic)
        if changes and not periodic:
            before, gl_rows = gl_rows, purchase_lines.cost_change(account_dir, gl_rows, changes)
            adjusted = purchase_lines.adjusted_accounts(before, gl_rows)
    # 同一条成本链上已有的旧行跟着重算（补录、先进先出卖超后进货；``stock_costing.Book.finish``）：旧库存卡、旧凭证记进同一个记录器，
    # 各仓当期货值的增减并进本单的变动，改到的旧分录并进下面的待重算标记
    recosted = settle_costs(costing, moves)

    if vat > 0 and not deferred_vat:
        # 进项税记录只给有税额的单：整单免税（税额 0）原生不记（语料 5,078 张全免税进货单 95% 没有这一行，主会话 10-29）；
        # 混合税率的单照记，免税部分记 AMTRAT0
        iv = _writable(account_dir, "ISVAT", rec)
        try:
            _append(iv, "ISVAT", rec,
                {
                    "VATREC": S.ISVAT_VATREC_INPUT,
                    "RECTYP": rectyp,
                    "VATPRD": vatprd,
                    "VATDAT": docdat,
                    "DOCDAT": docdat,
                    "DOCNUM": docnum,
                    "REFNUM": entry.ref_no,
                    "DESCRP": vat_name[:60],
                    "AMT01": _f(base),
                    "VAT01": _f(vat),
                    "DOCSTAT": "N",
                    "TAXID": vat_tax,
                    "PRENAM": vat_prename[:15],
                    **_vat_branch(iv, orgnum),
                    **untouched_tax_row(iv),
                    # 部门同单头（原生三张表都记：69SINCER 进项 ISVAT 151 行带 MIN；以前这一栏没写，12-15）；账套没有这一栏不写
                    **_vat_department(iv, depcod),
                    # 来源按规则算好的金额栏(混合税率:AMT01 只记应税部分、免税部分记 AMTRAT0,同原生 HP67012204);账套没有的栏不写
                    **{name: _f(Decimal(value)) for name, value in entry.vat_fields.items()
                       if name in {f.upper() for f in iv.field_names}},
                }
            , native=False)
        finally:
            iv.close()

    descrp = (f"ซื้อเชื่อจาก {name}" if prefix == "RR" else f"ซื้อสดจาก {name}")[:50]
    gj = _writable(account_dir, "GLJNL", rec)
    try:
        _append(gj, "GLJNL", rec, S.journal_stamp(gj, {  # 稽核栏照原生（录入人 / 当天，``dbf_schema.journal_stamp``）
                "JNLTYP": jnltyp,
                "VOUDAT": docdat,
                "VOUCHER": docnum,
                "DESCRP": descrp,
                "TRNSTAT": "P",
                "DOCSTAT": "N",
                "CREBY": S.PEARNLY_USERID,  # 凭证建立人一律记机器标记（认 CC 写的单；单头录入人记 Express 账户名，``writer_id``）
            }, userid=userid), native=False)
    finally:
        gj.close()

    gl_rows = pay_method.journal(entry.pay, gl_rows)
    unbalanced = purchase_lines.imbalance(gl_rows)
    if unbalanced:  # 宁可整单失败,也不写出一张不平的凭证
        raise _WriteError(unbalanced, ERR_ENTRY_NOT_BALANCED)

    departmental = _department_accounts(account_dir) if depcod else frozenset()
    gi = _writable(account_dir, "GLJNLIT", rec)
    def text(seqit, accnum):  # 成本差额那条，和只因差额才有的存货那条，用 Express 自己记的摘要
        own = seqit == S.SEQIT["cost_change"] or (seqit == S.SEQIT["purchase"] and accnum in adjusted)
        return purchase_lines.COST_CHANGE_TEXT if own else descrp

    written = [_gl_line(docnum, seqit, docdat, accnum, text(seqit, accnum), trntyp, amt, depcod, departmental)
               for seqit, accnum, trntyp, amt in gl_rows]
    try:
        for line in written:
            _append(gi, "GLJNLIT", rec, S.journal_stamp(gi, line), native=True)
    finally:
        gi.close()
    rec.extend(glbal_mark.ops(account_dir, written + recosted))  # 科目余额对应格标待重算（照 Express 原生，11-12）
    pay_method.record(account_dir, entry.pay, rec, docnum=docnum, docdat=docdat, amount=total, party=entry.supplier_code, name=name,
                      depcod=depcod, userid=userid)

    notes = _update_apbal(account_dir, prefix, entry.supplier_code, docdat, total, rec=rec)
    # 赊购加供应商余额，现购不动余额；最近进货日两种都记（原生，``master_create.move_party_balance``）
    master_create.move_party_balance(account_dir, "APMAS", entry.supplier_code, total if prefix == "RR" else None, dated=docdat, rec=rec)
    last_price.record(account_dir, docdat, rec)
    return docnum, line_modes, purchase_lines.has_stock_lines(line_modes), notes, [row[:3] for row in gl_rows]


def _update_apbal(
    account_dir: Path, doctype: str, supcod: str, docdat, total: Decimal, rec: W.Recorder
) -> dict:
    """采购应付按单别 × 会计期分桶累加。RR(赊购)→ 'RR{期}',HP(现购)→ 'HP{期}'。

    单别分桶的真账反证(BANKREC):Express 原生 HP 单精确落 HP 桶、RR 桶为 0 —— 一律塞 RR
    桶会把现购挂进赊购月报。期号是 ISPRD 财年期号 + 年槽,不是单号里的日历月;判不出就不写
    桶,把原因回给调用方上报(见 _update_arbal 同款理由)。
    """
    field, why = fiscal_period.resolve_month_field(account_dir, docdat, doctype.upper())
    if field is None:
        log.warning("APBAL 月桶未写(会计需人工补记):%s", why)
        return {"apbal_not_written": why}
    t = _writable(account_dir, "APBAL", rec)
    try:
        # 同 _update_arbal:命中软删行 = 应付余额加进 Express 看不见的行。没有活行就 append。
        # 按 SUPCOD 索引只读这家的行(``cdx_lookup``;用不了索引照旧整表读),判据不变。
        found = cdx_lookup.find(account_dir, "APBAL", "SUPCOD", supcod)
        for r in (S.live_rows(t) if found is None else cdx_lookup.records(t, found)):
            if (r.SUPCOD or "").strip() == supcod:
                rec.add("APBAL", W.recno(r), {field: total})  # 纯累加栏:锁内重读再加(Express 同时加的照样算进去)
                return {}
        _append(t, "APBAL", rec, {"SUPCOD": supcod, field: _f(total)}, native=False)
    finally:
        t.close()
    return {}


def _located(locations, moves=None, costing=None) -> dict:
    """要维护 STLOC 的单才往下层传仓库与变动收集(``locations`` / ``moves``);账套没有 STLOC 时调用与以前一字不差。
    ``costing``:库存行共用的取价状态(``stock_costing.Book``,分仓计价账套的批次链由调用方 ``record_chains`` 写进 STLOC)。"""
    if locations is None:
        return {}
    if moves is None:
        return {"locations": locations}
    return {"locations": locations, "moves": moves, **({"costing": costing} if costing is not None else {})}


def remarks_problem(entry) -> Optional[tuple]:
    """按台号码(明细行 ``remarks``,载荷 17)写前查:每条 ≤ 50 字节;带号的单必须写得出明细(说明挂在明细行下)。
    采购 / 销售共用,有问题回 ``(错误码, 说明)``。"""
    if dbf_remarks.any_remarks(entry.items) and entry.items_status != "ok":
        return ERR_VALIDATION, f"remarks need detail lines (items_status={entry.items_status})"
    return dbf_remarks.problem(entry.items)


def check_remarks(account_dir, docnum, written) -> None:
    """读回本次写的按台号码,对不上整单回滚(读回不符)。"""
    try:
        dbf_remarks.check(account_dir, docnum, written)
    except dbf_remarks.RemarkError as exc:
        raise _WriteError(str(exc), ERR_VERIFY) from exc


def record_locations(account_dir, moves, notes, *, rec):
    """把这张单的库存变动记进各仓结存 STLOC(记进记录器 ``rec``,不落盘)→ (读回要核的终值, 合并后的 notes)。账套没有 STLOC
    (moves 是 None)什么都不做、notes 原样。"""
    if moves is None:
        return {}, notes
    try:
        expected, extra = stock_location.apply(account_dir, moves, rec=rec)
    except stock_location.LocationError as e:
        raise _WriteError(str(e), ERR_LOCATION) from e
    return expected, ({**(notes or {}), **extra} if extra else notes)


def settle_costs(costing, moves) -> list:
    """这张单的库存行都记完之后、记各仓结存与待重算标记之前调一次：同一条成本链上已有的旧行跟着重算（``stock_costing.Book.finish``）。
    各仓当期货值的增减并进 ``moves``，回改到的旧凭证分录行（调用方并进本单的分录一起交 ``glbal_mark.ops``）。进货、销货、退货共用。"""
    book = (costing or {}).get("book")
    if book is None:
        return []
    settled = book.finish(located=moves is not None)
    if moves is not None:
        moves.extend(settled.moves)
    return settled.entries


def record_chains(account_dir, costing, *, rec) -> dict:
    """分仓计价账套:这张单动过的各 (存货, 仓) 批次链与本单货值记进 STLOC(``stock_chain``;STLOC 结存已由 ``record_locations`` 记好)
    → 读回要核的值。没有库存行 / 不分仓计价时什么都不做。"""
    book = (costing or {}).get("book")
    if book is None or not book.by_place:
        return {}
    return stock_chain.write(account_dir, *book.chain_writes(), rec=rec)


def verify_chains(account_dir, expected) -> None:
    """读回 STLOC 的批次链栏,不符按读回失败整单回滚。"""
    problems = stock_chain.verify(account_dir, expected)
    if problems:
        raise _WriteError("; ".join(problems[:5]), ERR_VERIFY)


def verify_locations(account_dir, expected) -> None:
    """读回 STLOC,不符按读回失败整单回滚。"""
    try:
        stock_location.verify(account_dir, expected)
    except stock_location.LocationVerifyError as e:
        raise _WriteError(str(e), ERR_VERIFY, e.evidence) from e


def _verify_index(account_dir: Path, header: tuple, docnum: str, *, shared: bool = False) -> None:
    """V3 索引回查:按 Express 自己的 DOCNUM 索引确认单头可被查到。runner 不在则跳过
    (无法回查·已回落 PACK 路)。回查不中 → 抛 _WriteError 触发回滚。"""
    if not cdx_reindex.runner_available():
        return
    try:
        cdx_reindex.verify_indexed(account_dir, header, docnum, shared=shared)
    except cdx_reindex.CdxBusyError as e:
        raise _WriteError(str(e), ERR_WAITING_LOCK) from e
    except cdx_reindex.CdxReindexError as e:
        raise _WriteError(str(e), ERR_INDEX) from e


def _written(applied) -> Dict[str, list]:
    """APPLY 回报的追加行 → ``{表名: [行号]}``。"""
    out: Dict[str, list] = {}
    for table, number in getattr(applied, "appended", None) or ():
        out.setdefault(str(table).upper(), []).append(number)
    return out


def _readback_rows(table, name: str, written: Optional[Dict[str, list]]):
    """读回要看的未删行:给了 ``written`` 只读这张表这次追加的行(没追加 = 没有行),没给整表读。"""
    return S.live_rows(table) if written is None else cdx_lookup.records(table, written.get(name, []))


def _verify(
    account_dir: Path,
    docnum: str,
    total: Decimal,
    has_vat: bool,
    *,
    base: Optional[Decimal] = None,
    detail_n: int = 0,
    has_stock: bool = False,
    stock_seqs=None,
    written: Optional[Dict[str, list]] = None,
    paid_seqit: str = S.SEQIT["ap"],
) -> None:
    """读回:APTRN 行在、含税额对、GLJNLIT 借贷平且应付贷方==含税、有税则 ISVAT 行在;
    有明细则行数==NXTSEQ + 行合计≈税前(走库存的行带成本签名,不查"无成本")。

    ``written``(APPLY 回报的追加行 ``{表名: [行号]}``,:func:`_written`):只读这次追加的那几行(``cdx_lookup.records``,同收款 / 销货
    读回),判据一字不变;没给(旧调用、单测)照旧整表读(标准答案)。"""
    # 读回只看还算数的行(同销项 _verify):软删的旧单/旧分录若也算进来,会拿旧行的金额
    # 判新单、把旧分录累加进借贷合计,好端端的一张单被判失败回滚。
    ap = _open(account_dir, "APTRN", dbf.READ_ONLY)
    try:
        hit = next(
            (r for r in _readback_rows(ap, "APTRN", written) if (r.DOCNUM or "").strip() == docnum), None
        )
        if hit is None or abs(Decimal(str(hit.NETAMT)) - total) > Decimal("0.02"):
            ev = {
                "kind": "readback_verify",
                "table": "APTRN",
                "docnum": docnum,
                "expected_total": float(total),
            }
            if hit is not None:
                ev["found_total"] = float(hit.NETAMT)
            raise _WriteError("APTRN row missing or NETAMT mismatch", ERR_VERIFY, ev)
        if detail_n and (hit.NXTSEQ or "").strip() != str(detail_n):
            nxt = (hit.NXTSEQ or "").strip()
            raise _WriteError(
                f"APTRN.NXTSEQ {hit.NXTSEQ!r} != line count {detail_n}",
                ERR_VERIFY,
                {
                    "kind": "readback_verify",
                    "table": "APTRN",
                    "docnum": docnum,
                    "expected_lines": detail_n,
                    "found_lines": int(nxt) if nxt.isdigit() else None,
                },
            )
    finally:
        ap.close()

    if detail_n:
        try:
            err = dbf_detail.verify_detail(
                account_dir, docnum, base, detail_n, allow_stock_impact=has_stock, stock_seqs=stock_seqs,
                recnos=None if written is None else written.get("STCRD", []),
            )
        except dbf_detail.DetailVerifyError as e:
            # 明细读回不符:message 一字不改(云端按文本 match 的既有断言依赖),证据随第三参带走。
            raise _WriteError(e.message, ERR_VERIFY, evidence=e.evidence) from e
        if err:
            raise _WriteError(err, ERR_VERIFY)

    gi = _open(account_dir, "GLJNLIT", dbf.READ_ONLY)
    try:
        dr = cr = ap_cr = Decimal("0")
        rows = 0
        for r in _readback_rows(gi, "GLJNLIT", written):
            if (r.VOUCHER or "").strip() == docnum:
                rows += 1
                amt = Decimal(str(r.AMOUNT))
                if (r.TRNTYP or "").strip() == S.TRNTYP_DEBIT:
                    dr += amt
                else:
                    cr += amt
                    if (r.SEQIT or "").strip() == paid_seqit:
                        ap_cr += amt
        # 校验「借贷平 + 应付贷方==含税总额」(库存行按科目组拆了借方,总借方仍 == 总额;不再要求某一条借方 == 总额)。
        if rows < 2 or dr != cr or ap_cr != total:
            raise _WriteError(
                f"GL not balanced (dr={dr} cr={cr} ap={ap_cr} total={total} rows={rows})",
                ERR_VERIFY,
                {
                    "kind": "readback_verify",
                    "table": "GLJNLIT",
                    "docnum": docnum,
                    "expected_total": float(total),
                    "found_total": float(ap_cr),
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
            if not any((r.DOCNUM or "").strip() == docnum for r in _readback_rows(iv, "ISVAT", written)):
                raise _WriteError(
                    "ISVAT row missing",
                    ERR_VERIFY,
                    {"kind": "readback_verify", "table": "ISVAT", "docnum": docnum},
                )
        finally:
            iv.close()
