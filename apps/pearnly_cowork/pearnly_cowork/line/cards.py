"""LINE 识别结果卡：每张票一张，版式照 ERP `pearnly_erp_portal.integrations.line_cards`（用户 2026-09-27：参考 ERP）。

标题「复核单据 · 进项/销项」+ 副标题，进项绿、销项红；左灰标签、右粗体值；上面是 LINE 里的选择
（目标 · 公司 · 年度、业务类型、入账方式），分隔线后是票面（单据号、日期、票种、对方名称 / 税号 / 分店 / 地址），
再是全部明细（名称、数量 单位 × 单价 = 金额），最后是金额与付款。字段取识别记录的主页面，与复核页同一判据。
推往 ERP 的票出卡前已在 LINE 里问完要人定的题（`line.ask`，用户 11-19），答过的结果列在 LINE 的选择那一组后面（题 · 对象 → 选的值）。
"""
import json
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

import frappe
from frappe import _

from pearnly_core.account import line_login
from pearnly_core.express_rules.push import doc_sanity
from pearnly_core.express_rules.push import effect as effect_rules
from pearnly_core.tax_documents import codes as tax_codes, payment_terms, unsure

COLORS = {"purchase": "#16873E", "sales": "#B11B50"}
PAYMENTS = {"cash": "Cash", "credit": "Credit", "transfer": "Transfer", "promptpay": "PromptPay",
            "cheque": "Cheque", "card": "Card"}
# 一张气泡的 JSON 有大小上限（LINE 30 KB）：明细按实际大小列，放不下的报「还有 N 项」（ERP 同法）。
MAX_BYTES = 28 * 1024


def _payment(fields, direction, target) -> str:
    """票面写明的付款方式（认法只有 `tax_documents.payment_terms` 一份）；没写明的：销售收据按现销写，照实写出来；税票出卡前已问过。写进去的
    与卡上的同一个判定（12-23：卡上照抄票面「Card」，写进去却是赊销）。采购没写明的出卡前已问过；还没定的回空。"""
    from pearnly_core.express_rules.push import payment

    paid, source = payment.payment_verdict(fields, direction=direction)
    if source == payment.SRC_EXPLICIT:
        code = payment_terms.settled(fields, fields.get("document_type"))
        return "credit" if not paid else "card" if code == "other" and payment_terms.is_card(fields.get("payment_method")) \
            else code if code in PAYMENTS and code != payment_terms.CREDIT else "cash"  # 税票页写账期、收据页写已付的并成一张：写进去是已付，卡上不写赊
    if direction != "sales" or target not in ("express", "mrerp"):
        return ""
    return "cash" if paid else ""


def _money(value) -> str:
    if value in (None, ""):
        return "-"
    try:
        return f"{Decimal(str(value).replace(',', '')):,.2f}"
    except (InvalidOperation, ValueError, TypeError):
        return str(value)


def _number(value) -> str:
    try:
        return f"{Decimal(str(value).replace(',', '')).normalize():f}"
    except (InvalidOperation, ValueError, TypeError):
        return str(value or "")


def _be_date(iso, raw) -> str:
    """日期按佛历年份显示（ERP 卡片同一口径，标签不写「佛历」）；没有公历日期就用票面原样。"""
    try:
        year, month, day = str(iso)[:10].split("-")
        return f"{int(day):02d}/{int(month):02d}/{int(year) + 543}"
    except (ValueError, TypeError):
        return str(raw or "-")


def _kv(label, value, *, accent=None, unsure_row=False):
    """一行「标签 — 值」。``unsure_row``：识别拿不准的那一行，值换成 `unsure.LINE_COLOR`（只换颜色，不加字；12-14 识别第三车）。"""
    return {"type": "box", "layout": "horizontal", "margin": "sm", "contents": [
        {"type": "text", "text": str(label), "size": "xxs", "color": accent or "#777777",
         "weight": "bold" if accent else "regular", "flex": 2, "wrap": True},
        {"type": "text", "text": str(value) if value not in (None, "") else "-", "size": "sm" if accent else "xxs",
         "weight": "bold", "color": unsure.LINE_COLOR if unsure_row else accent or "#1B1B2B", "align": "end", "flex": 3,
         "wrap": True}]}


def _stop_row(text):
    """卡底那句「录不了」的原因（没有「保存」时，12-22）。"""
    return {"type": "text", "text": str(text), "size": "sm", "weight": "bold", "color": "#1B1B2B", "margin": "md", "wrap": True}


def _separator():
    return {"type": "separator", "margin": "md", "color": "#EEEAF7"}


def _primary(pages):
    """主页面（`public/desk/intake-upload.js` 的 `primary_index` 同一判据）。"""
    keys = ("invoice_number", "total_amount", "seller_name")
    for page in pages:
        fields = (page or {}).get("fields") or {}
        if not page.get("is_copy") and not page.get("is_duplicate") and any(fields.get(key) for key in keys):
            return fields
    scored = [(sum(bool(((p or {}).get("fields") or {}).get(k)) for k in (*keys, "date")), p) for p in pages]
    best = max(scored, key=lambda item: item[0], default=(0, None))[1]
    return ((best or {}).get("fields") or {}) if best else {}


def _items(items, shown, written=()):
    rows = [{"type": "text", "text": f"{_('Items')} · {len(items)}", "size": "sm", "weight": "bold",
             "color": "#30295F", "wrap": True}]
    for index, row in enumerate(items[:shown]):
        rows.append({"type": "box", "layout": "horizontal", "margin": "md", "contents": [
            {"type": "text", "text": f"{index + 1}. {row.get('name') or '-'}", "size": "xxs",
             "color": "#1B1B2B", "flex": 5, "wrap": True},
            {"type": "text", "text": _money(row.get("subtotal")) if row.get("subtotal") not in (None, "") else " ",
             "size": "xxs", "weight": "bold", "color": "#1B1B2B", "align": "end", "flex": 2, "wrap": True}]})
        rows.append({"type": "text", "text": " ".join(part for part in (_number(row.get("qty") or 1), str(row.get("unit") or ""), "×", _money(row.get("price"))) if part),
                     "size": "xxs", "color": "#6F688C", "wrap": True})
        if index < len(written) and written[index]:
            rows[-1]["text"] += f" · {written[index]}"  # 对到的物料、科目（会怎么写，说不准的空着）
    if len(items) > shown:
        from pearnly_core.line_ui import labels

        rows.append({"type": "text", "size": "xxs", "color": "#6F688C", "margin": "sm",
                     "text": labels.more(len(items) - shown)})
    if not items:
        rows.append({"type": "text", "size": "xxs", "color": "#6F688C", "text": _("No items were read")})
    return {"type": "box", "layout": "vertical", "margin": "md", "contents": rows}


def _party_rows(role, fields, prefix, unsure_rows=frozenset()):
    """对方那一组：名称、税号、分店、地址。每个标签是一条完整的词条，不拼接。"""
    if role == "Seller":
        labels = (_("Seller"), _("Seller tax ID"), _("Seller branch"), _("Seller address"))
    else:
        labels = (_("Buyer"), _("Buyer tax ID"), _("Buyer branch"), _("Buyer address"))
    values = (fields.get(prefix + "_name"), fields.get(prefix + "_tax"), fields.get(prefix + "_branch"),
              fields.get(prefix + "_addr"))
    rows = (None, "party_tax", "party_branch", None)
    return [_kv(label, value, unsure_row=row in unsure_rows) for label, value, row in zip(labels, values, rows)]


def _account(record, labels):
    """推到 ERP 的票写上推送账套（上传前用户选定、记在票上的那份）。"""
    if record.get("intake_target") not in ("express", "mrerp"):
        return []
    key = (record.get("push_connection"), record.get("push_account_set"))
    if key not in labels:
        from pearnly_cowork.connections import directory

        labels[key] = directory.account_label(*key) if all(key) else ""
    return [_kv(_("intake.target.accountSet"), labels[key])]


def _answered(rows):
    """出卡前在 LINE 里答过的（`line.ask`）：``[{label, value}]``，每行「题 · 对象」→ 选的值。"""
    return [_kv(row.get("label") or "-", row.get("value")) for row in rows or () if isinstance(row, dict)]


def _card(record, pending, shown, labels=None, answered=(), stop=""):
    fields = _primary(json.loads(record.pages or "[]"))
    direction = fields.get("direction") or pending.get("direction") or "purchase"
    accent = COLORS.get(direction, COLORS["purchase"])
    head = _("intake.dir.sales") if direction == "sales" else _("intake.dir.purchase")
    items = fields.get("items") or []
    kind = doc_sanity.shown_type(fields)  # 判成借项 / 贷项的照判出来的写，和卡底原因、编辑页对得上（12-22）
    kinds = {**tax_codes.LABELS, **tax_codes.NOTE_LABELS}
    # 这张单上人定的 > 出卡前答过的 / 这家记住的（``pending["payment"]``，`line.ask._final`；记在账套里、不在票面上，12-22）> 票面写的
    payment = fields.get("posting_payment_manual") or pending.get("payment") or _payment(fields, direction, record.get("intake_target"))
    total = fields.get("total_amount") or record.total_amount
    # 税额并进成本的写要记的数（`line.ask._final`，12-23）；付款方式写判出来的结果，不照抄票面的字
    subtotal, vat = (total, "0") if pending.get("vat_expensed") else (fields.get("subtotal"), fields.get("vat"))
    # 会怎么写进 Express（`express_rules.push.effect`，两产品同一份，12-24）：付款方式、税额照它写，另列对方编号、科目等
    written = effect_rules.rows(pending.get("effect"), direction, _, [row.get("name") for row in items if isinstance(row, dict)])
    said = {row["key"]: row for row in written.get("head") or ()}
    if "vat_expensed" in said:
        subtotal, vat = total, "0"
    party = "buyer" if direction == "sales" else "seller"
    flagged = unsure.card_rows(fields.get(unsure.KEY), party, fields)  # 识别拿不准、还是读出值的行（共用 `tax_documents.unsure`）
    body = [
        _kv(_("Target ERP"), pending.get("target")),
        *_account(record, {} if labels is None else labels),
        _kv(_("Transaction type"), head),
        *([_kv(_("Posting"), pending["mode"])] if pending.get("mode") else []),
        *_answered(answered),
        _separator(),
        _kv(_("Document no."), fields.get("invoice_number"), unsure_row="doc_no" in flagged),
        _kv(_("Date"), _be_date(fields.get("date"), fields.get("date_raw")), unsure_row="date" in flagged),
        # 票种按全平台共用码表写（ADR-0012，与 ERP 卡片同一份名称）。
        _kv(_("Document type"), _(kinds[kind]) if kind in kinds else "-"),
        # 进项只列卖方（供应商），销项只列买方（客户）：本方不在卡上（ERP 同一口径）。
        *(_party_rows("Seller", fields, "seller", flagged) if direction != "sales"
          else _party_rows("Buyer", fields, "buyer", flagged)),
        _separator(),
        _items(items, shown, written.get("lines") or ()),
        _separator(),
        _kv(_("Subtotal"), _money(subtotal), unsure_row="subtotal" in flagged),
        _kv(_("Discount"), _money(fields.get("discount")) if fields.get("discount") not in (None, "", "0", 0) else "-"),
        _kv(_("VAT"), _money(vat), unsure_row="vat" in flagged),
        _kv(_("WHT amount"), _money(fields.get("wht_amount")) if fields.get("wht_amount") not in (None, "") else "-"),
        _kv(_("Document total"), _money(fields.get("total_amount") or record.total_amount), accent=accent,
            unsure_row="total" in flagged),
        _kv(_("Currency"), fields.get("currency") or "THB"),
        _kv(_("Payment method"), said["payment"]["value"] if "payment" in said else _(PAYMENTS[payment]) if payment in PAYMENTS else "-"),
        *(_kv(row["label"], row["value"]) for key, row in said.items() if key != "payment"),
        *([_separator(), _stop_row(stop)] if stop else []),
    ]
    title = f"{_('Review document')} · {head}"
    # 经免密入口：LINE 里未登录直接走 LINE 登录（与 ERP 卡片同一入口）。
    uri = line_login.entry_url("/desk/pearnly-intake/new/" + record.name)
    grand = fields.get("total_amount") or record.total_amount
    alt = f"{title} · {_money(grand)}" if grand not in (None, "") else title
    return {"type": "flex", "altText": alt[:400],
            "contents": {"type": "bubble", "size": "mega",
                "header": {"type": "box", "layout": "vertical", "backgroundColor": accent, "paddingAll": "16px",
                           "contents": [
                               {"type": "text", "text": title, "size": "lg", "weight": "bold",
                                "color": "#FFFFFF", "wrap": True},
                               {"type": "text", "text": _("Document summary"),
                                "size": "xxs", "color": "#F4F4F4", "margin": "xs", "wrap": True}]},
                "body": {"type": "box", "layout": "vertical", "paddingAll": "16px", "contents": body},
                "footer": {"type": "box", "layout": "vertical", "paddingAll": "14px", "contents": [
                    # 三个实底按钮（用户 11-18、11-19，与 ERP 卡片同一个样子）：保存 = 业务色（推往 ERP 的票推送、「仅识别」的票
                    # 完成，`line.save`）、编辑 = 灰、取消 = 灰（这一张什么都不做、记录删掉）。录不了的票（``stop``）卡底写原因、不放「保存」（11-19，12-22）
                    *([{"type": "button", "style": "primary", "height": "sm", "color": accent,
                        "action": {"type": "postback", "label": str(_("Save"))[:20], "displayText": str(_("Save"))[:20],
                                   "data": urlencode({"a": "cowork_save", "n": record.name})}}] if not stop else []),  # = SAVE_ACTION
                    {"type": "button", "style": "secondary", "height": "sm", "margin": "none" if stop else "sm",
                     "action": {"type": "uri", "label": str(_("Edit"))[:20], "uri": uri}},
                    {"type": "button", "style": "secondary", "height": "sm", "margin": "sm",
                     "action": {"type": "postback", "label": str(_("Cancel"))[:20], "displayText": str(_("Cancel"))[:20],
                                "data": urlencode({"a": "cowork_cancel", "n": record.name})}}]}}}


def preview(record, pending, labels=None, answered=(), stop="") -> dict:
    """``stop``：这张一定录不了的那句原因（`line.ask._final`）：写在卡底、不放「保存」，留「编辑」「取消」。"""
    items = _primary(json.loads(record.pages or "[]")).get("items") or []
    shown = len(items)
    labels = {} if labels is None else labels
    while True:
        card = _card(record, pending, shown, labels, answered, stop)
        if shown == 0 or len(json.dumps(card, ensure_ascii=False).encode()) <= MAX_BYTES:
            return card
        shown -= 1


def previews(records, pending, answered=None, held=None) -> list:
    """``answered``：``{单号: [{label, value}]}``，出卡前在 LINE 里答过的（`line.ask`）；``held``：``{单号: 原因}``，录不了、卡上不放「保存」的。"""
    rows = {row.name: row for row in frappe.get_all(
        "Cowork OCR History", filters={"name": ["in", records]},
        fields=["name", "pages", "total_amount", "intake_target", "push_connection", "push_account_set"])}
    labels = {}  # 同一批的账套名只按连接读一次目录
    return [preview(rows[name], pending, labels, (answered or {}).get(name) or (), (held or {}).get(name) or "")
            for name in records if name in rows]
