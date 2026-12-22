"""Deployed Express checks over explicit, caller-authorized snapshots; no IO.

A ready result is a payload projection, not a target authorization, reservation,
queue insertion, Companion connection, or completed external write.
"""
from __future__ import annotations
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional
from pearnly_core.express_rules.contracts import push as direction_mod
from pearnly_core.express_rules.contracts.push import clean_tax_id
from pearnly_core.express_rules.push.account_rules import account_set_allowed, chart_codes, wire_account_set
from pearnly_core.express_rules.push.doc_sanity import check_document
from pearnly_core.express_rules.push.mapper import build_express_payload
from pearnly_core.express_rules.push.sales_mapper import build_express_sales_payload
from pearnly_core.express_rules.push.history import flatten_history_for_mrerp
from pearnly_core.express_rules.push import confidence, ledger, reuse
from pearnly_core.tax_documents.codes import PAYMENT_EVIDENCE, RECEIPT, SIMPLIFIED_TAX_INVOICE

# 票面本来就常没有票号的票种（:func:`_needs_number`）
_NUMBER_OPTIONAL = (RECEIPT, SIMPLIFIED_TAX_INVOICE, PAYMENT_EVIDENCE)

@dataclass(frozen=True)
class ExpressContext:
    enabled: bool
    today: date
    own_tax_id: str
    tenant_id: str
    mappings: dict
    supplier_profile: dict | None = None
    bank_index: tuple | list = ()
    prior_docnum: str | None = None
    # 推往的那份账套报的税号（目录快照 attributes.tax_id）：工作空间税号判不出方向时按它判（`contracts.push.detect_by_account`）
    account_tax_id: str = ""

    def __post_init__(self):
        if type(self.enabled) is not bool or type(self.today) is not date:
            raise ValueError("express.context_invalid")
        if not isinstance(self.mappings, dict):
            raise ValueError("express.context_invalid")


def _resolve_direction(flat, history, own_tax, account_tax=""):
    """与推送准备同一套（`contracts.push.resolve_account_direction`）→ (方向, 用过的税号锚点)；锚点空说明主体没绑。"""
    direction = direction_mod.explicit_direction(flat, history)
    if direction is not None:
        return direction, ""
    own_tax = own_tax if flat.get("workspace_client_id") else ""
    direction = direction_mod.resolve_account_direction(flat, history, own_tax_id=own_tax, account_tax_id=account_tax)
    return direction, own_tax or direction_mod.clean_tax_id(account_tax)


def _attach_payment_evidence(flat, mappings, context):
    if flat.get("direction") == "purchase" and context.tenant_id and flat.get("workspace_client_id"):
        fields = flat.get("fields") if isinstance(flat.get("fields"), dict) else {}
        seller_tax = clean_tax_id(fields.get("seller_tax") or fields.get("seller_tax_id"))
        if seller_tax:
            mappings["_supplier_profile"] = deepcopy(context.supplier_profile)
    mappings["_bank_index"] = deepcopy(context.bank_index) or []


CHECK_KEYS = (
    "feature",
    "account_set",
    "payload_version",
    "direction",
    "direction_enabled",
    "document",
    "mapping",
    "chart",
    "confidence",
)


OK = "ok"


BLOCKED = "blocked"


PENDING = "pending"


@dataclass
class Check:
    key: str
    status: str
    reason: str = ""


@dataclass
class Preflight:
    """体检结果。reason=None 且非 disabled → ready(载荷通过当前预检);disabled → 特性关;其余 blocked。"""

    disabled: bool = False
    reason: Optional[str] = None  # 规范 manual reason(喂 enqueue · 与旧行为逐字一致)
    request_body: Optional[Dict[str, Any]] = None
    payload: Optional[Dict[str, Any]] = None
    direction: Optional[str] = None
    category: str = ""
    verdict: Any = None
    checks: List[Check] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return not self.disabled and self.reason is not None

    @property
    def ready(self) -> bool:
        return not self.disabled and self.reason is None

    def checks_json(self) -> List[Dict[str, str]]:
        return [{"key": c.key, "status": c.status, "reason": c.reason} for c in self.checks]


def _category_of(flat: Dict[str, Any]) -> str:
    fields = flat.get("fields") if isinstance(flat.get("fields"), dict) else {}
    return str(flat.get("category") or (fields or {}).get("category") or "").strip()


def _unknown_account(payload: Dict[str, Any], codes: set) -> Optional[str]:
    """返回首个不在科目表白名单里的分录科目码(None=全部合法)。挡死码/AI 乱码/缓存过期。
    POS 日汇总票的付款方式转账凭证科目(`pos.transfers`)同样核。"""
    pos = payload.get("pos") if isinstance(payload.get("pos"), dict) else {}
    for ln in [*(payload.get("lines") or []), *(pos.get("transfers") or [])]:
        acc = str((ln or {}).get("acc") or "").strip()
        if acc and acc not in codes:
            return acc
    return None


def _allowed_directions(config: Dict[str, Any]) -> tuple:
    """本连接处理的方向(进项/销项/两者)· 默认两者。"""
    raw = config.get("directions")
    if not raw:
        return ("purchase", "sales")
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(",") if x.strip()]
    out = tuple(str(x).lower() for x in raw)
    return out or ("purchase", "sales")


def _needs_number(flat: Dict[str, Any], direction: str) -> bool:
    """这张票没有票号算不算缺（12-22 主会话定，同 `tax_documents.ledger_guard` 的口径与 11-12 覆盖表 D-5）。

    进项：收据、简式税票、付款凭证本来就常没有票号，照写、Express 的发票号栏（REFNUM）留空——原生赊购单 17%、现购单 50% 没有
    （S 盘副本 1033 套），线上 CC 桌面版收空的。其余（完整税票、票种没读出来等）照旧要。以前这里取不到票种，一律按完整税票要。
    销项：一律要——票面号就是写进 Express 的单号、也是电脑端防重复写的凭据（`sales_adapter` 没有就拒收）。"""
    if direction != "purchase":
        return True
    fields = flat.get("fields") if isinstance(flat.get("fields"), dict) else {}
    kind = str(flat.get("document_type") or fields.get("document_type") or "").strip()
    return kind not in _NUMBER_OPTIONAL


def _grade(history: Dict[str, Any], payload: Dict[str, Any], has_category: bool, direction: str, needs_number: bool = True):
    """置信判级(复用 confidence.grade · 按实际方向传)。失败返 None 放行。"""
    try:

        fields = history.get("fields") if isinstance(history.get("fields"), dict) else {}
        party = payload.get("customer") if direction == "sales" else payload.get("supplier")
        # confidence 的"可入账"门是采购/费用语义(销项不在其中)。销项按 Express 政策可过账,
        # 故以 purchase 口径复用其金额/卖家/票号/band 闸 —— direction 仅控可入账门,其余无关。
        grade_direction = "purchase" if direction == "sales" else direction
        return confidence.grade(
            amount=payload.get("total_amount"),
            vendor_name=(party or {}).get("name") or "",
            invoice_number=payload.get("ref_no") or "",
            document_type=str((fields or {}).get("document_type") or "tax_invoice"),
            direction=grade_direction,
            confidence_band=str(history.get("confidence") or ""),
            has_category=has_category,
            require_category=False,
            # 识别质量不拦推送（用户 2026-09-27）：票先识别、再由用户复核改好才推，按复核后的票推。
            # 金额 / 卖方 / 票号缺失与疑似重复仍拦 —— 那是推不了或会重复记账，不是识别好不好。
            require_confidence=False,
            require_invoice_no=needs_number,
        )
    except Exception:
        pass  # Diagnostic logging belongs to the calling service.
        return None


def _fill_pending(checks: List[Check]) -> None:
    present = {c.key for c in checks}
    for k in CHECK_KEYS:
        if k not in present:
            checks.append(Check(k, PENDING))


def _block(
    pf: Preflight,
    key: str,
    *,
    reason: str,
    request_body: Dict[str, Any],
    check_reason: Optional[str] = None,
) -> Preflight:
    pf.checks.append(Check(key, BLOCKED, check_reason if check_reason is not None else reason))
    _fill_pending(pf.checks)
    pf.reason = reason
    pf.request_body = request_body
    return pf


def preflight_express(
    endpoint: Dict[str, Any],
    history: Dict[str, Any],
    *,
    context: ExpressContext,
    posting_kind: Optional[str] = None,
) -> Preflight:
    """对一条 history 跑全部前置条件,返回逐项体检结果(纯读 · 不入队不写库)。

    context:服务层冻结的身份主档、映射、供应商/银行/原凭证号与日期；本层绝不自查。
    posting_kind:本批过账去向(录入向导每批开关)· 销项/进项两个 mapper 都消费:销项据此扣
    库存结转 COGS,进项据此建库存品真入库(合起来才是一条闭环)· 解析口径见 posting_kind 模块。
    """
    endpoint, history = reuse.copied(endpoint), deepcopy(history)
    config = (endpoint or {}).get("config") or {}
    pf = Preflight()

    if not context.enabled:
        pf.disabled = True
        pf.checks.append(Check("feature", BLOCKED, "express_disabled"))
        _fill_pending(pf.checks)
        return pf
    pf.checks.append(Check("feature", OK))

    # 账套白名单(逐端点 · 须 == 本端点配置账套)。
    account_set = str(config.get("account_set") or "").strip()
    if not account_set_allowed(account_set, endpoint, config.get("express_root")):
        return _block(
            pf,
            "account_set",
            reason=f"account_set_not_allowed:{account_set or 'none'}",
            request_body={"adapter": "express", "account_set": account_set},
        )
    pf.checks.append(Check("account_set", OK))

    # 载荷版本协商不在准备时做(ADR-021,方案 2.5):多台电脑时准备那会儿还不知道由哪台写。电脑来领时按领取的那台判
    # (`companion.route_contracts`):支持这张单载荷版本的电脑都不在线就等,池里一台都不支持就显示「需更新」。
    pf.checks.append(Check("payload_version", OK))

    try:

        flat = flatten_history_for_mrerp(history)
        mappings = deepcopy(context.mappings)
        category = _category_of(flat)
        pf.category = category

        # 方向(确定性·税号锚点):显式标签优先,否则比对自家公司税号、再比推往的账套税号 × 票面 seller/buyer。
        direction, own_tax = _resolve_direction(flat, history, context.own_tax_id, context.account_tax_id)
        if direction is None:
            # 区分两种判不出:主体没绑/税号没读到(subject_unbound)vs 票面对不上(ambiguous)。
            # 仅供 UI 提示;喂 enqueue 的规范 reason 仍是 direction_unknown。
            sub = "subject_unbound" if not own_tax else "ambiguous"
            return _block(
                pf,
                "direction",
                reason="direction_unknown",
                request_body={"adapter": "express", "history_id": str(flat.get("id") or "")},
                check_reason=sub,
            )
        flat["direction"] = direction  # 写回 → 下游同口径分流
        pf.direction = direction
        pf.checks.append(Check("direction", OK))

        if direction not in _allowed_directions(config):
            return _block(
                pf,
                "direction_enabled",
                reason=f"direction_not_enabled:{direction}",
                request_body={"adapter": "express", "direction": direction},
            )
        pf.checks.append(Check("direction_enabled", OK))

        # 单据防呆(确定性):外币/贷项/未来日期等"不该当普通票直推"的单据 → 转人工。
        doc_reason = check_document(flat.get("fields") or {}, flat, today=context.today)
        # 写账前的通用护栏（`tax_documents.ledger_guard`）：缺总额、金额不闭合、完整税票只读到总额、缺单号 / 日期 → 转人工
        doc_reason = doc_reason or ledger.express_reason(flat)
        if doc_reason:
            return _block(
                pf,
                "document",
                reason=doc_reason,
                request_body={"adapter": "express", "history_id": str(flat.get("id") or "")},
            )
        pf.checks.append(Check("document", OK))

        _attach_payment_evidence(flat, mappings, context)

        if direction == "sales":
            mres = build_express_sales_payload(
                flat, config=config, mappings=mappings, category=category, posting_kind=posting_kind,
                today=context.today, prior_docnum=context.prior_docnum
            )
        else:
            mres = build_express_payload(
                flat, config=config, mappings=mappings, category=category, posting_kind=posting_kind,
                today=context.today, prior_docnum=context.prior_docnum
            )
        if not mres.ok:
            body = {"adapter": "express", "manual_reason": mres.reason}
            if mres.items:
                # 库存类失败要靠它渲染补救卡(derive_stock_fix 读 request_body.items)。
                body["items"] = mres.items
            return _block(pf, "mapping", reason=mres.reason, request_body=body)
        payload = mres.payload
        # 带了选定存货码 / 部门码的载荷是 2:旧版会静默忽略这两个键,领取时只交给报过支持 2 的电脑(`route_contracts`)。
        pf.payload = payload
        payload.update(
            {
                "account_root": str(config.get("express_root") or "").strip(),
                "account_dir": str(config.get("account_dir") or account_set).strip(),
                "account_company": str(config.get("account_company") or "").strip(),
                "account_set_row": int(config.get("account_set_row") or 0),
            }
        )
        payload['account_set'] = wire_account_set(payload.get('account_set'), payload['account_dir'])
        pf.checks.append(Check("mapping", OK))

        # 防御性复核白名单(mapper 已带 account_set · 与 Agent lease 同口径)· 命中归 account_set 项。
        if not account_set_allowed(
            payload.get("account_set"), endpoint, payload.get("account_root")
        ):
            for c in pf.checks:
                if c.key == "account_set":
                    c.status = BLOCKED
                    c.reason = "account_set_not_allowed"
            _fill_pending(pf.checks)
            pf.reason = "account_set_not_allowed"
            pf.request_body = payload
            return pf

        # 写前科目白名单(闸2):分录每个科目须 ∈ 账套上报科目表;未上报则跳过(不阻塞旧 Agent)。
        chart = chart_codes(config)
        if chart is not None:
            bad = _unknown_account(payload, chart)
            if bad:
                return _block(
                    pf, "chart", reason=f"account_not_in_chart:{bad}", request_body=payload
                )
        pf.checks.append(Check("chart", OK))

        verdict = _grade(history, payload, bool(category), direction, _needs_number(flat, direction))
        pf.verdict = verdict
        if verdict is not None and verdict.action != "post":
            reason = "low_confidence:" + ",".join(verdict.reasons)
            return _block(pf, "confidence", reason=reason, request_body=payload)
        pf.checks.append(Check("confidence", OK))

        return pf  # ready

    except Exception as e:
        pass  # Diagnostic logging belongs to the calling service.
        pf.reason = f"enqueue_error:{type(e).__name__}"
        pf.request_body = {"adapter": "express"}
        _fill_pending(pf.checks)
        return pf
