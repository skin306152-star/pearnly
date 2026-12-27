"""写账前的通用护栏接到 Express / MR.ERP 直写（2026-11-03）：从推送用的展平 history（``history.flatten_history_for_mrerp``）
取票面金额与必填项，交 ``tax_documents.ledger_guard.check``；原因码换成两边各自已有的拦截原因（文案、待处理归类都沿用）。纯函数。"""
from pearnly_core.express_rules.contracts.push import normalize_direction
from pearnly_core.express_rules.push import field_clean, missing
from pearnly_core.tax_documents import codes, ledger_guard

# Express 直写：沿用 mapper / confidence 已有的原因（已有文案 intake.error.*，待处理照「转人工」显示）
EXPRESS_REASON = {ledger_guard.AMOUNTS_NOT_CLOSED: "amounts_not_consistent", ledger_guard.DATE_MISSING: "bad_or_missing_date"}
# 护栏说缺了的 → 缺的是哪几项（12-26：一次说全，`missing`）
MISSING = {ledger_guard.TOTAL_MISSING: (missing.TOTAL,), ledger_guard.TAX_INVOICE_TOTAL_ONLY: (missing.SUBTOTAL, missing.VAT),
           ledger_guard.NUMBER_MISSING: (missing.NUMBER,), ledger_guard.DATE_MISSING: (missing.DATE,)}
# MR.ERP 直写：沿用预检已有的错误码；金额不闭合是新码（同属「用户数据错」，不自动重试，``mrerp.push.user_data``）
MRERP_REASON = {ledger_guard.TOTAL_MISSING: "ERR_NO_TOTAL_AMOUNT", ledger_guard.AMOUNTS_NOT_CLOSED: "ERR_AMOUNTS_NOT_CLOSED",
                ledger_guard.TAX_INVOICE_TOTAL_ONLY: "ERR_NO_SUBTOTAL_VAT", ledger_guard.NUMBER_MISSING: "ERR_NO_INVOICE_NO",
                ledger_guard.DATE_MISSING: "ERR_NO_INVOICE_DATE"}


# 票面本来就常没有票号的票种（:func:`needs_number`）
_NUMBER_OPTIONAL = (codes.RECEIPT, codes.SIMPLIFIED_TAX_INVOICE, codes.PAYMENT_EVIDENCE)


def _pick(flat, *keys):
    fields = flat.get("fields") if isinstance(flat.get("fields"), dict) else {}
    for key in keys:
        for source in (flat, fields):
            value = source.get(key)
            if value not in (None, ""):
                return value
    return None


def reasons(flat) -> list:
    """展平的 history → 护栏原因码（空 = 可以写账）。总额先看顶层、再看票面字段（同 ``common.amounts``）。
    ``doc_kind``：Claude 判的单据种类，Cowork 的 Claude 路线带在票面字段上（`ocr.execution.claude.invoice`）；谷歌路线、
    ERP 单据没有（ERP 按票面合计另核，`erp_portal.express.contracts.printed_hold`），那时「完整税票只读到总额」这一条不判。"""
    # 人把单据类型改成了别的（``document_type_manual``，12-22）、按票面改判成简易税票 / 收据的（没印买方、没有卖方税号，
    # `claude_kinds.document_type`，12-24）：识别给的种类不再作数，只印总额是正常的，不按「税票只读到总额」拦
    formal = all(_pick(flat, key) in (None, codes.TAX_INVOICE) for key in ("document_type_manual", "document_type"))
    title = _pick(flat, "doc_kind") if formal else None
    return ledger_guard.check(document_type=_pick(flat, "document_type"), title=title, number=_pick(flat, "invoice_number", "invoice_no"),
                              date=_pick(flat, "invoice_date", "date"), subtotal=_pick(flat, "subtotal"),
                              discount=_pick(flat, "discount"), vat=_pick(flat, "vat"), total=_pick(flat, "total_amount", "total"))


def needs_number(flat, direction) -> bool:
    """这张票没有票号算不算缺（12-22 主会话定，同 `tax_documents.ledger_guard` 的口径与 11-12 覆盖表 D-5）。

    进项：收据、简式税票、付款凭证本来就常没有票号，照写、Express 的发票号栏（REFNUM）留空——原生赊购单 17%、现购单 50% 没有
    （S 盘副本 1033 套），线上 CC 桌面版收空的。其余（完整税票、票种没读出来等）照旧要。以前这里取不到票种，一律按完整税票要。
    销项：一律要——票面号就是写进 Express 的单号、也是电脑端防重复写的凭据（`sales_adapter` 没有就拒收）。"""
    if direction != "purchase":
        return True
    fields = flat.get("fields") if isinstance(flat.get("fields"), dict) else {}
    kind = str(flat.get("document_type") or fields.get("document_type") or "").strip()
    return kind not in _NUMBER_OPTIONAL


def _direction(flat):
    """推送准备已写在顶层；LINE 出卡时只有票面字段上声明的，照推送同一个函数归一（income 是销售、expense 是采购）。"""
    return normalize_direction(_pick(flat, "direction"))


def express_reason(flat):
    """停在哪：金额对不上说金额；其余是缺东西，把缺的几项（连同对方，方向已知时）一次说全；只缺日期的照旧说日期那句。
    护栏没话说、只缺对方或单号的也在这里停（D-122）：推送判级一定停在这两项上，LINE 出卡前就说，不先问一圈题、给一个点了必失败的「保存」。"""
    found = reasons(flat)
    if found and found[0] == ledger_guard.AMOUNTS_NOT_CLOSED:
        return EXPRESS_REASON[found[0]]
    lacking = [*party_missing(flat), *(item for code in found for item in MISSING[code])]
    direction = _direction(flat)
    if direction in ("purchase", "sales") and needs_number(flat, direction) \
            and not field_clean.clean_invoice_no(_pick(flat, "invoice_no", "invoice_number")):
        lacking.append(missing.NUMBER)  # 护栏只管完整税票；这种票后面判级也会停在单号上，一起说
    if not lacking:
        return None
    return EXPRESS_REASON[ledger_guard.DATE_MISSING] if lacking == [missing.DATE] else missing.reason(lacking)


def party_missing(flat) -> list:
    """缺对方名称（同两个 mapper 写进载荷的那个名字，判级按它停）：方向没判出来的不说。"""
    fields = flat.get("fields") if isinstance(flat.get("fields"), dict) else {}
    direction = _direction(flat)
    if direction == "purchase":
        return [] if field_clean.supplier_name(flat, fields) else [missing.SUPPLIER]
    return [missing.CUSTOMER] if direction == "sales" and field_clean.buyer_unnamed(flat, fields) else []


def mrerp_reason(flat, also=()):
    """MR.ERP 停在哪：只缺一样的照旧说那一句；同时缺几样的一次说全（同 Express 的 ``missing`` 码，两个产品与网页本来就认）。
    ``also``：各模块预检另外查出缺的项（``mrerp.push.transport``，护栏只管完整税票的单号、不管客户）。金额对不上的先说金额。"""
    found = reasons(flat)
    if found and found[0] == ledger_guard.AMOUNTS_NOT_CLOSED:
        return MRERP_REASON[found[0]]
    lacking = {*also, *(item for code in found for item in MISSING[code])}
    if len(lacking) > 1 and lacking != set(MISSING[ledger_guard.TAX_INVOICE_TOTAL_ONLY]):
        return missing.reason(lacking)
    return MRERP_REASON[found[0]] if found else None
