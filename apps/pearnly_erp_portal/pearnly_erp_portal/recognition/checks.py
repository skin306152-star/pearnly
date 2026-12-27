"""识别结果的确定性检查（纯函数，不读库、不联网）。

照旧线上 `pearnly-app@ec2e5c95` 发票直读的两层闸（`services/ocr/direct_read.py:429-445`
`_invoice_hard_gates`、`services/ocr/triggers.py:75-100`、`services/ocr/sanity.py:36-280`、
`services/ocr/date_sanity.py:20-46`），数值与容差照抄：

- **硬闸**（不过就换升级模型重读，仍不过则标「需复核」）：票面合计缺失；小计 − 折扣 + VAT
  ≠ 合计；负数；买卖同税号；合计小于单行；VAT 不是 7%；13 位税号 MOD-11 不过；明细和大于小计
  （含税明细的小票豁免）。
- **软标注**（只标「需复核」）：单据日期晚于今天 1 天以上或早于 5 年。

另加一条旧线上在入账确认时才做的（`services/erp/invoice_amounts.py:28-58`，不平返回 422）：
**按识别出的明细算出的合计必须等于票面合计**。这里提前到识别阶段，因为新流程的卡片
直接给出合计（09-26 真机：20% 折扣被丢、只有金额没有单价，这两次都该在这里被拦下）。
"""
from datetime import date, timedelta
import json

from pearnly_core import site_time
from pearnly_core.express_rules.push import credit_days
from pearnly_core.tax_documents import codes as tax_codes, ledger_guard, rules as tax_rules, unsure
# 票面核对的纯规则 2026-09-27 起在共用层（Cowork 同用）；这里只留 ERP 的提示语、重读策略与提示词片段。
from pearnly_core.tax_documents.amounts import (  # noqa: F401 - ERP 各处按 checks.<名字> 调用
    TOLERANCE, VAT_RATE, computed_issues, is_discount_line, money, printed_issues, valid_tax_id,
    vat_mode, withholding_rate,
)

MAX_BACKDATE_YEARS = 5
MAX_FUTURE_DAYS = 1

# 多页 PDF 里有页几次都读不出：标在前一张单据上，只标注、不重读（ERP 旧版静默跳过那页）。
PAGE_UNREAD = "page_unread"

# 代码 → 原因（英文）：只写进复核提示词告诉模型要核对什么（`policy`），不给用户看 ——
# 用户 2026-10-02：录入侧不出识别后的错误提示，只靠提升识别质量把结果显示出来。
MESSAGES = {
    PAGE_UNREAD: "A page of this file could not be read: a document on it may be missing. Check the original",
    "total_missing": "The total printed on the document was not found",
    "printed_math": "Subtotal, discount and VAT do not add up to the printed total",
    "computed_total": "The items do not add up to the printed total",
    "computed_vat": "The VAT worked out from the items does not match the printed VAT",
    "negative": "A negative amount was read",
    "same_tax_id": "Seller and buyer have the same tax ID",
    "tax_id_checksum": "A tax ID failed its check digit",
    "vat_ratio": "VAT is not 7% of the amount before VAT",
    "line_sum": "The items add up to more than the subtotal",
    "total_below_line": "The total is less than one of the items",
    "date_future": "The document date is in the future",
    "date_old": "The document date is more than 5 years old",
    # 共用决策表（`pearnly_core.tax_documents.rules`，ADR-0012）要人看的原因：只标注、不换模型重读。
    tax_rules.REVIEW_UNKNOWN_TYPE: "The document type was not recognised, so input VAT is not claimed",
    tax_rules.REVIEW_TAX_INVOICE_WITHOUT_VAT: "This tax invoice shows no VAT, so input VAT is not claimed",
    tax_rules.REVIEW_TAX_INVOICE_WITHOUT_BUYER: "This tax invoice does not name the buyer, so input VAT is not claimed",
    tax_rules.REVIEW_CREDIT_NOTE: "This is a credit note: check the amounts and the original invoice",
    unsure.CODE: "A field could not be settled after re-reading",
}
SOFT = frozenset({PAGE_UNREAD, "date_future", "date_old", tax_rules.REVIEW_UNKNOWN_TYPE, tax_rules.REVIEW_TAX_INVOICE_WITHOUT_VAT,
                  tax_rules.REVIEW_TAX_INVOICE_WITHOUT_BUYER, tax_rules.REVIEW_CREDIT_NOTE, unsure.CODE})
# 识别重读后仍定不下来的栏（`tax_documents.unsure`，12-14 识别第三车）→ ERP 网页表单的格：只标不拦（官方出错样式），人一改就去掉。
# 销售单的单号由系统编，没有对应的格；买方税号 / 分店定下的是客户，标在客户那一格；合计标在票面合计。
UNSURE_FIELDS = {
    "purchase": {"invoice_number": "doc_no", "date": "doc_date", "seller_tax": "supplier_tax_id",
                 "seller_branch": "supplier_branch_no", "total": "printed_total"},
    "sales": {"date": "doc_date", "buyer_tax": "customer", "buyer_branch": "customer", "total": "printed_total"},
}
# 客户在页面上显示在对方选择框（`p.bind_entry_choice` 的 entry_choice；客户那格隐藏）：两格都框
UNSURE_SHOWN_AS = {"customer": "entry_choice"}


# 提示词片段（采购、销售共用）：语料实测 7-Eleven 小票把门店 / POS 码当成单号；SM 小票的 3% 刷卡费没算进明细。
POS_RULES = ("On a shop or POS slip doc_no is the receipt running number (printed after R#, Rcpt, No. or เลขที่),\n"
             "never the branch, store, POS, terminal or cashier code. Discount and coupon rows (ส่วนลด ...) are not\n"
             "items: add them to discount_total. A service charge or card fee printed below the items\n"
             "(Service Charge 10%, Credit Card 3%) is an extra line with its printed amount.")


def date_issues(value, today=None) -> list:
    try:
        year, month, day = (int(part) for part in str(value or "")[:10].split("-"))
        parsed = date(year, month, day)
    except (ValueError, TypeError):
        return []
    anchor = today or site_time.today()
    if parsed > anchor + timedelta(days=MAX_FUTURE_DAYS):
        return ["date_future"]
    if parsed < anchor - timedelta(days=365 * MAX_BACKDATE_YEARS):
        return ["date_old"]
    return []


def hard(issues) -> list:
    return [code for code in issues if code not in SOFT]


# 值得再读一遍的只有「金额 / 结构对不上」。税号校验位不过：语料实测 3.8 重读后多半还是错，改由 OCR 原文
# 按校验位核对（`purchasing.recognition._anchor`）；贷项通知单本来就不录；票种 / 进项原因、日期软标注只标红。
NOT_REREAD = frozenset({"tax_id_checksum", "negative", "same_tax_id"})


def reread(issues) -> list:
    """值得让模型再读的问题（ADR-013）。"""
    return [code for code in hard(issues) if code not in NOT_REREAD]


def issued_by(result, own_tax, own_branch=None) -> bool:
    """这张单是不是本公司开出去的：卖方税号 = 本公司税号，买方不是本公司（10-24 验收：本公司 00001 分店开给第三方的税票、
    公司本身是 00000，按分店比会漏过）。买方也是本公司的是分店之间调拨，照常是进项。``own_branch`` 留着兼容，不再参与判断。"""
    digits = lambda value: "".join(ch for ch in str(value or "") if ch.isdigit())  # noqa: E731
    if len(own_tax or "") != 13 or digits(result.get("supplier_tax_id")) != own_tax:
        return False
    return digits(result.get("buyer_tax_id")) != own_tax


def adjustment_note(result) -> bool:
    """这张是贷项 / 借项通知单（采购、销售识别都不录成普通单，12-18 7-11 缺口二）：票种是贷项，或识别结果标了借项
    （``debit_note``：Claude 路线的种类、谷歌路线的标题）。Claude 的种类是整份文件一个值，一份文件里混着普通票时整份同判。"""
    return result.get("document_type") == "credit_note" or result.get("debit_note") is True


def unsure_codes(result, party) -> list:
    """复核码里的「识别拿不准」（软标注，不换模型重读）：重读后仍定不下来的栏，除本方税号（本方与公司 / 账套的出入只在格上标，
    同 Cowork 复核原因）。``party``：对方，采购 ``seller``、销售 ``buyer``。"""
    return [unsure.CODE] if unsure.still(result.get(unsure.KEY), skip=(unsure.own_tax(party),)) else []


def unsure_fields(kind, result) -> list:
    """ERP 网页表单上要框出来的格（`UNSURE_FIELDS`）：页面填完识别结果后加官方出错样式，一改就去掉。"""
    cells = set(unsure.still(result.get(unsure.KEY), names=UNSURE_FIELDS.get(kind, {})))
    return sorted(cells | {UNSURE_SHOWN_AS[cell] for cell in cells if cell in UNSURE_SHOWN_AS})


# 复核卡上人定的两项（收单记录的识别结果里，D-23）：改过数后确认的合计（有这个键 = 改之前与票面合计对得上，此后跟着每次改动更新）；
# 人改过的票面合计（识别读到的留在 ``printed`` 里不动）
CONFIRMED_TOTAL = "confirmed_total"
PRINTED_BY_USER = "printed_by_user"
READ_LINES = "read_lines"       # 第一次改数之前、识别读到的明细（`purchasing.recognition._finish_edited`）


def marks(result, party_tax="", read=None) -> dict:
    """识别结果落到单据上的两栏（2026-11-03「CC 通用疑难处理」）：``printed_total`` 票面印的合计（人可以改），``ocr_review``
    识别标记——这次识别的复核码与识别读到的合计（JSON，不给页面看）。有标记的单写账前核对票面合计（`express.contracts.printed_hold`），
    识别读到的合计留在标记里，与人改过的值分得清；``confirmed`` 是人在复核卡上改过数、确认的合计。``vat_unread``：正式税票只读到总额
    （两个产品同一判据 `tax_documents.ledger_guard`，D-51）；按票面改判成简易税票 / 收据的（没印买方、没有卖方税号）只印总额是正常的，不算。
    ``party_tax``：票面读到的对方税号，单据自己没有这一栏的（销售单）才给：所选客户档没有税号时写账用它（`choices.kept_tax`，12-27）。
    ``read``：票面读到的对方（名称, 税号），采购、销售都给：单据上的名称会换成所选那一档的，往 MR.ERP 的档里补税号要拿票面原名去核
    （`pearnly_core.mrerp.push.party_tax`）。"""
    total = money((result.get("printed") or {}).get("total"))
    printed = float(total) if total is not None else None
    review = [str(code) for code in result.get("review") or []]
    marks = result.get("party_marks") if isinstance(result.get("party_marks"), dict) else {}
    marks = {key: str(marks[key]).strip()[:80] for key in ("customer_no", "branch_text") if str(marks.get(key) or "").strip()}
    if party_tax:
        marks["tax"] = str(party_tax)
    marks.update({key: str(value).strip()[:200] for key, value in zip(("read_name", "read_tax"), read or ()) if str(value or "").strip()})
    # 票面的到期日 / 账期（12-22，复核卡可改）：赊账写账按它；不带就沿用对方档的账期（`express.push.due_of`）
    due = str(result.get("printed_due") or "")[:10]
    days = credit_days.number(result.get(credit_days.KEY))  # 票面写明的账期天数：写账新建对方档时带（`credit_days.marked`）
    # 票面对方记号（客户编号 / 分店原文，12-14）：写账时同税号几个 Express 档按它问、记（`express.push.party_of`）
    by_user, confirmed = money(result.get(PRINTED_BY_USER)), money(result.get(CONFIRMED_TOTAL))
    read = result.get("printed") or {}
    unread = result.get("document_type") == tax_codes.TAX_INVOICE and ledger_guard.TAX_INVOICE_TOTAL_ONLY in ledger_guard.check(
        title=result.get("voucher_kind"), subtotal=read.get("subtotal"), discount=read.get("discount"), vat=read.get("vat"), total=read.get("total"))
    return {"printed_total": float(by_user) if by_user is not None else printed,
            "ocr_review": json.dumps({"codes": review, "total": printed, **({"party": marks} if marks else {}), **({"due": due} if due else {}), **({credit_days.KEY: days} if days else {}),
                                      **({"confirmed": float(confirmed)} if confirmed else {}), **({"vat_unread": True} if unread else {})},
                                     ensure_ascii=False, separators=(",", ":"))}
