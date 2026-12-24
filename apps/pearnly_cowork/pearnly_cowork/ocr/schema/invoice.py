# -*- coding: utf-8 -*-
"""Invoice fields from ec2e5c957e6b; deterministic year injection replaces runtime clock/ERP context."""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Dict, List, Literal, Optional, get_args

from pydantic import BaseModel, Field, PrivateAttr, ValidationInfo, field_validator, model_serializer, model_validator
from pearnly_cowork.ocr.schema.evidence import FieldRef
from pearnly_core.tax_documents import codes as tax_codes
from pearnly_core.tax_documents.amounts import repaired_tax_id

# 泰式 2 位年(DD/MM/YY)正则:两个分隔符 + 结尾 2 位年。
_TWO_DIGIT_DATE = re.compile(r"^\s*\d{1,2}[/\-.]\d{1,2}[/\-.](\d{2})\s*$")


def _fix_two_digit_year_date(date_raw: str, model_date: Optional[str], today_year: int):
    """泰式收据 2 位年消歧(B · 24/08/25 模型常猜成 2023)。
    只在 date_raw 是 DD/MM/YY 时介入,且只重算「年」(保留模型的 -MM-DD,避免日/月歧义):
    候选 = 公历 20YY 与 2 位佛历 25YY−543,取 [2000, 今年+1] 内最接近今天的那个。
    4 位年/非日期 → 原样交还模型(不干预 4 位佛历减 543 的既有逻辑)。"""
    if not model_date or not re.match(r"^\d{4}-\d{2}-\d{2}$", model_date):
        return model_date
    m = _TWO_DIGIT_DATE.match(date_raw or "")
    if not m:
        return model_date
    yy = int(m.group(1))
    cands = [y for y in (2000 + yy, 2500 + yy - 543) if 2000 <= y <= today_year + 1]
    if not cands:
        return model_date
    year = min(cands, key=lambda y: abs(today_year - y))
    return f"{year:04d}{model_date[4:]}"


_BE_YEAR_RE = re.compile(r"(?<!\d)(\d{4})(?!\d)")


def _fix_gregorian_year_date(date_raw: str, model_date: Optional[str], today_year: int):
    """票面印 4 位公历年(date_raw 如 "18/06/2026")→ 以印出的年为准覆盖模型 date 的年(保留 -MM-DD)。

    治模型把印着 2026 的票算成 2021 这类年份漂移(铁律 #8:印出来的真值优先于模型推算)。仅当印出
    年落 [2000, 今年+1] 公历范围才采信;佛历 25xx 由 _fix_buddhist_year_date 先处理(两段范围不重叠)。"""
    if not model_date or not re.match(r"^\d{4}-\d{2}-\d{2}$", model_date):
        return model_date
    for m in _BE_YEAR_RE.finditer(date_raw or ""):
        printed = int(m.group(1))
        if 2000 <= printed <= today_year + 1:
            return f"{printed:04d}{model_date[4:]}"
    return model_date


def _fix_buddhist_year_date(date_raw: str, model_date: Optional[str], today_year: int):
    """4 位佛历年确定性减 543(不信 LLM 算术 · 铁律:换算用确定性代码)。

    票面印 4 位年(date_raw 如 "17/06/2569")时,以印出的年份为准做 BE−543,覆盖模型 date 的年(保留
    -MM-DD)。治模型把 2569 误算成 2023 这类。仅当结果落 [2000, 今年+1] 才采信。无 4 位佛历年 → 原样。"""
    if not model_date or not re.match(r"^\d{4}-\d{2}-\d{2}$", model_date):
        return model_date
    for m in _BE_YEAR_RE.finditer(date_raw or ""):
        be = int(m.group(1))
        if 2400 <= be <= 2700:
            ce = be - 543
            if 2000 <= ce <= today_year + 1:
                return f"{ce:04d}{model_date[4:]}"
    return model_date


# ============================================================
# Layer 2 schemas (Flash-Lite field extraction)
# ============================================================
def _coerce_to_str(v):
    """Permissive coercion for required string fields: None -> "", numbers -> str."""
    if v is None:
        return ""
    if isinstance(v, bool):
        # JSON booleans are not expected for string fields; stringify defensively
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return v


def _coerce_to_optional_str(v):
    """Coercion for Optional[str] fields: None stays None, numbers -> str,
    empty strings -> None (treats "" same as missing for consumers that
    do truthiness checks)."""
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    if isinstance(v, str) and not v:
        return None
    return v


# 识别会打的类别标记（见 ThaiInvoice.document_flag）。
DOCUMENT_FLAGS = ("withholding_certificate",)


class LineItem(BaseModel):
    """A single line item in a Thai tax invoice.

    All numeric-looking fields stay as strings (no Decimal) for compatibility
    with the existing gemini_engine output schema and downstream consumers
    (mrerp_xlsx_generator reads these as strings; converting now would
    cascade-break consumers).
    """

    name: str = Field(default="", description="item description as printed")
    qty: str = Field(default="", description="quantity, number-as-string")
    price: str = Field(default="", description="unit price, number-as-string, no commas")
    subtotal: str = Field(default="", description="line subtotal, number-as-string, no commas")

    # 票面写的单位原文（12-24 D-99）：推送按它和物料的单位对、换算。票面没写的不带这一键，存下的明细照旧。
    unit: str = Field(default="", description="unit of the quantity as printed")

    # Gemini may return null / number for any of these; coerce defensively.
    _str_coerce = field_validator("name", "qty", "price", "subtotal", "unit", mode="before")(_coerce_to_str)

    @model_serializer(mode="wrap")
    def _without_blank_unit(self, handler):
        row = handler(self)
        if not row.get("unit"):
            row.pop("unit", None)
        return row


class ThaiInvoice(BaseModel):
    """Structured Thai tax invoice fields, produced by layer 2.

    Field naming uses `_tax` suffix (NOT `_tax_id`) per migration-plan
    decision 2; this matches the existing gemini_engine output schema and
    keeps all downstream consumers working unchanged.

    Default values are chosen so that an empty / missing field passes
    validation while remaining distinguishable from "explicitly null":
        - strings  -> ""  (empty string)
        - optional -> None (Gemini was unable to extract)
        - lists    -> []
        - bools    -> False

    All numeric fields are strings (no commas, no currency) to match the
    existing schema; pipeline.py / validators.py converts to Decimal when
    arithmetic validation is needed.
    """

    # 票种码表与说明取自全平台共用的一份（`pearnly_core.tax_documents.codes`，ADR-0012）。
    document_type: Literal[tax_codes.DOCUMENT_TYPES] = Field(
        default=tax_codes.TAX_INVOICE,
        description=tax_codes.PROMPT_DESCRIPTION,
    )
    is_not_invoice: bool = Field(
        default=False,
        description="true when the text is clearly NOT an invoice (letter, "
        "contract, blank page, etc.)",
    )
    is_copy_or_duplicate: bool = Field(
        default=False,
        description="true when text contains สำเนา / COPY / DUPLICATE markers",
    )
    # 录不录由租户选的类别（`contracts.document_policy`，用户 2026-10-07）：原文标题认出的预扣税凭证；普通票据为空。
    # 取值清单在本模块（`DOCUMENT_FLAGS`）：识别代码在 Cloud Run 镜像里只带识别目录，不能引用 contracts。
    document_flag: str = Field(default="", description="withholding_certificate, empty for an ordinary document")
    # Claude 识别判的单据种类（``doc_kind``，如 tax_invoice / receipt_tax_invoice / bill_invoice），原样带到票面上：写账前的护栏
    # 「模型判为税票却只读到总额」按它判（`tax_documents.ledger_guard`，2026-11-03）。谷歌路线没有，为空。
    doc_kind: str = Field(default="", description="the document kind as Claude read it; empty on other routes")
    # Claude 读的「票面价含税 / 不含税」（``inclusive`` / ``exclusive``，12-24 D-51）：写明含税、只读到总额的销售税票按它算税额（`ocr.pages.split_included_vat`）。
    # 谷歌路线没有，为空。
    price_mode: str = Field(default="", description="inclusive / exclusive as Claude read it; empty on other routes")
    # Claude 认出票上印着作废（``claude_ocr.spec.CANCELLED``，用户 12-15）：票照常录、照常复核；只给无人值守的自动推送停下用
    # （`push.express.automation` 的 ``void``），不显示、不进推送载荷。谷歌路线没有，为 False。
    marked_cancelled: bool = Field(default=False, description="Claude saw a cancelled marking; internal, never shown")

    invoice_number: Optional[str] = Field(default=None)
    date: Optional[str] = Field(
        default=None,
        description="YYYY-MM-DD Gregorian (Buddhist year converted -543 by Gemini)",
    )
    date_raw: str = Field(default="", description="date text exactly as printed")

    seller_name: str = Field(default="")
    seller_tax: str = Field(default="", description="13-digit Thai tax ID or empty")
    seller_addr: str = Field(default="")
    # 分店号(สาขาที่ · 5 位,总店=00000;空=票面没印/未提供)。连锁全分店共用税号,
    # ERP 一分店一档 —— 只有税号会把分店票记到总店头上。当前由回导/汇总表人工提供,
    # OCR 提取指令未接(prompt 不出此键 → 默认空,不影响识别行为)。
    seller_branch: str = Field(default="", description="branch no. as printed, e.g. 00018")

    buyer_name: str = Field(default="")
    buyer_tax: str = Field(default="", description="13-digit Thai tax ID or empty")
    buyer_addr: str = Field(default="")
    buyer_branch: str = Field(default="", description="branch no. as printed, e.g. 00018")
    # 票面分店原文（Claude 路线识别后规整 `printed_parties.settle` 另存，不归一；对方档区分同税号多档用，12-14）
    seller_branch_text: str = Field(default="", description="seller branch text exactly as printed")
    buyer_branch_text: str = Field(default="", description="buyer branch text exactly as printed")
    # 票面印的客户编号（开票方给买方的编号，对方档区分同税号多档的第一记号，见对方档记号字段约定 12-14）
    buyer_customer_no: str = Field(default="", description="customer number the issuer gives the buyer, as printed")

    subtotal: str = Field(default="", description="number-as-string, no commas")
    vat: str = Field(default="", description="number-as-string, no commas")
    wht_rate: str = Field(default="", description='number only, e.g. "3" not "3%"')
    wht_amount: str = Field(default="", description="number-as-string, no commas")
    discount: str = Field(
        default="",
        description="total discount as printed (ส่วนลด/discount), number-as-string. "
        "The amount subtracted before the net payable; empty if none.",
    )
    total_amount: Optional[str] = Field(
        default=None,
        description="final net payable (Total / NET / ยอดสุทธิ / รวมสุทธิ / grand total), "
        "AFTER any discount. NEVER the cash tendered or change.",
    )
    payment_received: str = Field(
        default="",
        description="Explicit net amount actually paid; empty when not printed. Never infer from payment method or total.",
    )
    cash_amount: str = Field(
        default="",
        description="cash tendered / amount received (เงินสด/รับเงิน/รับมา/CASH), "
        "number-as-string. This is NOT the bill total; empty if not printed.",
    )
    change_amount: str = Field(
        default="",
        description="change returned (เงินทอน/ทอน/change), number-as-string; empty if none.",
    )
    payment_method: str = Field(
        default="", description="how paid as printed: cash|transfer|qr|card, empty if not shown"
    )
    payment_status: str = Field(default="", description="paid|credit as written on the document; set by code from the printed payment "
                                "words (tax_documents.payment_terms), never asked from a model")
    due_date: str = Field(default="", description="due date (YYYY-MM-DD) as printed, or the document date plus the printed credit days; "
                          "set by code (tax_documents.payment_terms), never asked from a model")
    currency: str = Field(
        default="",
        description="currency code/word as printed ONLY if clearly NOT Thai baht "
        "(e.g. USD, EUR, $, ดอลลาร์); empty when THB/บาท or no currency shown. "
        "Downstream blocks foreign-currency invoices from auto-posting as baht.",
    )

    items: List[LineItem] = Field(default_factory=list)

    notes: str = Field(default="", description="remark text")
    category: str = Field(default="", description="3-5 char summary in items' language")
    # 识别定不下来的栏（Claude 路线 `claude_ocr.segments.unsettle`，12-14）：{栏: 读出的值}；复核按它标出那一格，改过就不再标
    unsettled: Dict[str, str] = Field(default_factory=dict, description="fields still unsure after re-reading: field -> value as read")

    # P0 修 (2026-05-26) · 同页多票:图片型 PDF 一页可能印多张独立发票
    # (各自 invoice_number + 合计)。Layer 2 把第 1 张放顶层字段,其余每张作为
    # 完整对象放这里(嵌套层的 additional_invoices 必须为空 · 不递归)。
    # legacy_adapter 会把它们拆成多个 page 条目 → invoice_grouper 产出多张发票。
    additional_invoices: List["ThaiInvoice"] = Field(
        default_factory=list,
        description="extra invoices found on the SAME page beyond the primary "
        "(multi-invoice-per-page). Each is a full ThaiInvoice; their own "
        "additional_invoices must stay empty.",
    )

    # 2026-05-21 multi-schema refactor: per-field source provenance.
    # Optional — populated by Layer 2 / Layer 3 when the model returns
    # bbox / source_text info. Used by validators to enforce "amount only
    # from total/subtotal/vat columns".
    source_refs: Dict[str, FieldRef] = Field(
        default_factory=dict,
        description="map of field_name -> FieldRef (invoice_number / "
        "total_amount / subtotal / vat / seller_tax / buyer_tax / date)",
    )

    # ---- Defensive coercion: Gemini sometimes returns null for empty fields
    # or number for a number-as-string. Without these, valid Gemini output
    # fails strict pydantic validation and triggers the layer 2 retry budget
    # for no reason.
    _str_coerce = field_validator(
        "date_raw",
        "seller_name",
        "seller_tax",
        "seller_addr",
        "seller_branch",
        "buyer_name",
        "buyer_tax",
        "buyer_addr",
        "buyer_branch",
        "seller_branch_text",
        "buyer_branch_text",
        "buyer_customer_no",
        "subtotal",
        "vat",
        "wht_rate",
        "wht_amount",
        "discount",
        "payment_received",
        "cash_amount",
        "change_amount",
        "notes",
        "category",
        "payment_method",
        "payment_status",
        "due_date",
        "currency",
        mode="before",
    )(_coerce_to_str)

    _opt_str_coerce = field_validator(
        "invoice_number",
        "date",
        "total_amount",
        mode="before",
    )(_coerce_to_optional_str)

    @field_validator("seller_tax", "buyer_tax", mode="after")
    @classmethod
    def _repair_tax_id(cls, v):
        """读成 12 位的税号补回开头的 0（校验位通过才补，共用规则见 pearnly_core.tax_documents.amounts）。"""
        return repaired_tax_id(v)

    @field_validator("is_not_invoice", "is_copy_or_duplicate", "marked_cancelled", mode="before")
    @classmethod
    def _coerce_bool(cls, v):
        """Gemini sometimes returns null for booleans; treat null as False."""
        return False if v is None else v

    @field_validator("document_flag", mode="before")
    @classmethod
    def _coerce_document_flag(cls, v):
        """认不得的标记当作没有：标记只决定录不录要不要人定，读错一个值不能让票消失。"""
        return v if v in DOCUMENT_FLAGS else ""

    @field_validator("items", mode="before")
    @classmethod
    def _coerce_items(cls, v):
        """Gemini may return null for empty items list."""
        return [] if v is None else v

    @field_validator("document_type", mode="before")
    @classmethod
    def _coerce_document_type(cls, v):
        """Gemini may return null or an unexpected value; fall back to tax_invoice."""
        if v is None:
            return "tax_invoice"
        # 允许集直接取自字段 Literal → 单一事实源,加枚举值只改上面一处。
        allowed = set(get_args(cls.model_fields["document_type"].annotation))
        return v if v in allowed else "other"

    @field_validator("source_refs", mode="before")
    @classmethod
    def _coerce_source_refs(cls, v):
        # Gemini 有两种 null 玩法都得防(否则整份发票 422/400):
        #   1) 整个 source_refs = null            → {}
        #   2) 个别字段 = null,如 {"vat": null}  → 丢掉该键(不是合法 FieldRef dict)
        # 真实踩坑(2026-05-26 Codex 验收 qa_3):source_refs.vat=null →
        #   "Input should be a valid dictionary" → 整份 PDF 400。根因是只防了 case 1。
        if v is None:
            return {}
        if isinstance(v, dict):
            # 只保留可构造 FieldRef 的条目:dict(Gemini JSON)或已是 FieldRef 实例(代码内构造);
            # null / 标量 / list 一律丢弃。漏掉 FieldRef 实例会静默丢溯源 → validator 拦不住误源金额。
            return {k: val for k, val in v.items() if isinstance(val, (dict, FieldRef))}
        return v

    @field_validator("additional_invoices", mode="before")
    @classmethod
    def _coerce_additional(cls, v):
        return [] if v is None else v

    _anchor_year: Optional[int] = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _normalize_year(self, info: ValidationInfo):
        # Existing validated values may be wrapped in a page result without
        # new context. Their private anchor is retained; raw JSON cannot set it.
        context = info.context if isinstance(info.context, dict) else {}
        anchor = context.get("anchor_year", self._anchor_year)
        if type(anchor) is not int or not 1 <= anchor <= 9998:
            raise ValueError("anchor_year must be an explicit calendar year")
        if self._anchor_year is not None and anchor != self._anchor_year:
            raise ValueError("a validated invoice cannot change its anchor_year in place")
        self._anchor_year = anchor
        self.date = _fix_two_digit_year_date(self.date_raw, self.date, anchor)
        self.date = _fix_buddhist_year_date(self.date_raw, self.date, anchor)
        self.date = _fix_gregorian_year_date(self.date_raw, self.date, anchor)
        return self


# Self-referencing field (additional_invoices: List[ThaiInvoice]) needs rebuild.
ThaiInvoice.model_rebuild()


def validate_invoice(value, *, anchor_year: int) -> ThaiInvoice:
    """Validate an independent invoice, including every same-page sibling.

    The caller fixes the calendar year once per work item. This preserves the
    source's year-only correction and never substitutes manual-history dates.
    """
    if type(anchor_year) is not int or not 1 <= anchor_year <= 9998:
        raise ValueError("anchor_year must be an explicit calendar year")
    if isinstance(value, ThaiInvoice):
        value = value.model_dump(mode="python")
    else:
        value = deepcopy(value)
    return ThaiInvoice.model_validate(value, context={"anchor_year": anchor_year})
