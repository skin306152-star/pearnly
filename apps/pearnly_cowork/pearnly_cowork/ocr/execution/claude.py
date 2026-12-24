"""Cowork 的 Claude 识别路线（ADR-022）：本站点选了 Claude 时，图片 / PDF 整份（表格文件按逻辑页的文字）交共用层 ``pearnly_core.claude_ocr``
（Haiku→Opus，不调谷歌），把标准格式转成 ``PipelineResult``（每个实体页一条：该页第一张单放页上、其余进
``additional_invoices``；续页按「非发票」留作证据；长文件由共用层按段读完，段数到上限还没读到的页按「读不出」标红），
之后存档、推送、扣费照旧。"""
import hashlib
import json
import mimetypes
import time

from pearnly_core.claude_ocr import client, lines as claude_lines
from pearnly_core.recognition_job import outcome as standard
from pearnly_core.tax_documents import codes as tax_codes, payment_terms
from pearnly_cowork.ocr.engine.errors import ALL_UNREAD, ContentError
from pearnly_cowork.ocr.pages import INCLUDED_VAT_AUDIT
from pearnly_cowork.ocr.results import UNREAD_STAGE
from pearnly_cowork.ocr.schema import PipelineResult
from pearnly_cowork.ocr.validation.accounting import normalize_amounts

ENGINE = "claude_v1"
# 选了「录 / 不录」由租户定的两类（10-07）：照常出票，交给存档时的单据口径决定。
POLICY_KINDS = {"transfer_slip", "withholding_certificate"}
BAHT = {"THB", "บาท", "฿", "BAHT"}


def _s(value):
    return "" if value is None else str(value)


def _money(value):
    return client.claude_engine.rules.money(value)


def _subtotal(doc):
    """Cowork 的 subtotal 是税前基数：含税小票印的 Subtotal 就是含税合计时，按票面印的税额扣出税前（Cowork 原有口径 4e）。"""
    sub, vat, total = _money(doc.get("subtotal")), _money(doc.get("vat")), _money(doc.get("total"))
    if sub is not None and vat is not None and total is not None and sub == total and vat:
        return _s(total - vat)
    return _s(doc.get("subtotal"))


def _price_mode(doc):
    """票面价含税 / 不含税；有不是 7% 的行（零税率、免税）的留空：含税总额里不全是 7% 的，不能整张反推税额。"""
    rates = [_s(line.get("vat_rate")).strip().rstrip("%").strip() for line in doc.get("lines") or []]
    return "" if any(rate and _money(rate) != 7 for rate in rates) else _s(doc.get("price_mode"))


def invoice(item):
    """标准结果里的一张票（``recognition_job.outcome.Document``，票面规则已经用过）→ Cowork 的发票字段，这里只改名与格式。"""
    kind, doc, paid = item.kind, item.doc, item.paid
    currency = _s(doc.get("currency")).strip()
    return {
        "document_type": item.document_type, "is_not_invoice": item.entry != standard.ENTER and kind not in POLICY_KINDS,
        "is_copy_or_duplicate": item.copy, "document_flag": "withholding_certificate" if kind == "withholding_certificate" else "",
        "doc_kind": _s(kind), "price_mode": _price_mode(doc),
        "marked_cancelled": item.cancelled,
        "invoice_number": doc.get("invoice_number"), "date": doc.get("date"), "date_raw": _s(doc.get("date_raw")),
        "seller_name": _s(doc.get("seller_name")), "seller_tax": _s(doc.get("seller_tax")), "seller_addr": _s(doc.get("seller_address")),
        "seller_branch": _s(doc.get("seller_branch")), "buyer_name": _s(doc.get("buyer_name")), "buyer_tax": _s(doc.get("buyer_tax")),
        "buyer_addr": _s(doc.get("buyer_address")), "buyer_branch": _s(doc.get("buyer_branch")), "subtotal": _subtotal(doc),
        "seller_branch_text": _s(doc.get("seller_branch_text")), "buyer_branch_text": _s(doc.get("buyer_branch_text")),
        "buyer_customer_no": _s(doc.get("buyer_customer_no")),
        "vat": _s(doc.get("vat")), "wht_rate": _s(doc.get("wht_rate")), "wht_amount": _s(doc.get("wht_amount")),
        "discount": _s(doc.get("discount")), "total_amount": doc.get("total"), "payment_received": _s(doc.get("payment_received")),
        "cash_amount": _s(doc.get("cash_amount")), "change_amount": _s(doc.get("change_amount")),
        "payment_method": _s(doc.get("payment_method")),
        "payment_status": "" if not paid else "credit" if paid == payment_terms.CREDIT else "paid",
        "due_date": _s(doc.get("due_date")), "currency": "" if currency.upper() in BAHT else currency,
        "items": [{"name": _s(line.get("description")), "qty": _s(line.get("qty")), "price": _s(line.get("unit_price")),
                   "subtotal": _s(line.get("amount")), "unit": _s(line.get("unit")).strip()} for line in doc.get("lines") or []],
        "notes": _s(doc.get("notes")), "category": "", "additional_invoices": [], "source_refs": {},
        "unsettled": {field: _s(value) for field, value in item.unsettled.items()},
    }


def to_pipeline(outcome, page_count, anchor_year, own_tax="", own_name=""):
    """识别的回答 → PipelineResult（每个实体页一条）。``own_tax`` / ``own_name``：本工作空间税号与主档名称（用法见共用层
    ``recognition_job.outcome.document``）。"""
    result = standard.of(outcome, own_tax, own_name)
    unread, models = set(result.pages_unread), list(result.models)

    def blank():  # 没有票的页
        return invoice(standard.document(result.read, {}))

    chain = ["CLAUDE", *[m.upper() for m in models]]
    by_page, vat_filled = {}, {}
    for item in result.documents:
        page = item.page if isinstance(item.page, int) and 1 <= item.page <= page_count else 1
        if item.vat_filled:  # 税额是算出来的：同「含税价拆税」记进这一页，自动推送不当成读到的（`push.express.automation._inferred`）
            vat_filled[page] = {"extraction_audit": {INCLUDED_VAT_AUDIT: {"subtotal": _s(item.doc.get("subtotal")), "vat": ""}}}
        by_page.setdefault(page, []).append(invoice(item))
    pages = []
    for number in range(1, page_count + 1):
        found = by_page.get(number) or []
        if number in unread:
            body = blank() | {"is_not_invoice": False}
            pages.append({"page_number": number, "invoice": body, "layer_chain": [*chain, UNREAD_STAGE],
                          "needs_manual_review": True, "confidence_band": "needs_review"})
            continue
        if found:
            first = found[0]
            first["additional_invoices"] = found[1:]
        else:
            # 没有单据的页：非票据文件的各页，或跨页单据的续页 —— 都按「非发票」留作证据。
            first = blank() | {"is_not_invoice": True, "document_type": tax_codes.OTHER,
                                                  "notes": "claude: no document starts on this page"}
        pages.append({"page_number": number, "invoice": first, "layer_chain": chain, "layer2_model": models[0] if models else "",
                      "layer3_model": models[1] if len(models) > 1 else "",
                      "trigger_reasons": list(result.why), **vat_filled.get(number, {})})
    body = {"pages": pages, "page_count": page_count, "elapsed_ms": int((result.seconds or 0) * 1000),
            "engine": ENGINE, "estimated_cost_thb": round((result.usd or 0) * 35, 4)}
    pipeline = PipelineResult.model_validate(body, context={"anchor_year": anchor_year})
    for page in pipeline.pages:
        # 数字写法规整（同谷歌路线的直读闸 `runner.gate`）：「1,234.50」「฿99」「3%」→ 纯数字，读不懂的原样留给核对（主会话 11-19：
        # Claude 路线原先完全没规整，到 MR.ERP 导入表时明细静默变 0、预扣税率丢掉）
        for invoice_ in [page.invoice, *(getattr(page.invoice, "additional_invoices", None) or [])]:
            if invoice_ is not None and not getattr(invoice_, "is_not_invoice", False):
                normalize_amounts(invoice_)
                # 到期日：账期天数从最后定下的单据日期算起（模型给的年份读错时，`ThaiInvoice` 已按票面原文改正）
                invoice_.due_date = payment_terms.due(invoice_.model_dump(include={"date", "due_date", "payment_method", "notes"}))
    return pipeline


def evidence(outcome):
    """与谷歌路线的 ``provider_evidence`` 同一形状：每次模型调用一条（不含原始回复正文）。"""
    rows = []
    for attempt, stage in enumerate(outcome.get("stages") or []):
        usage = stage.get("usage") or {}
        rows.append({"checkpoint_key": hashlib.sha256(json.dumps([stage.get("model"), attempt, outcome.get("why")],
                                                                  sort_keys=True).encode()).hexdigest(),
                     "stage": ("claude_lines" if stage.get("purpose") == claude_lines.PURPOSE
                               else "claude_read" if attempt == 0 else "claude_review"), "page": None, "attempt": attempt,
                     "model": stage.get("model"), "raw_sha256": "", "input_tokens": usage.get("input_tokens", 0),
                     "output_tokens": usage.get("output_tokens", 0), "finish_reason": stage.get("stop_reason"),
                     "usd": stage.get("usd"), "where": outcome.get("where")})
    return rows


def recognize(content, filename, page_count, anchor_year, on_pages=None, own_tax="", own_name=""):
    """返回 ``(pipeline_json, evidence)``（与 ``forward.recognize`` 同形）。两次都读不出（``client`` 已再读过一次）抛 ``ContentError``，由工作单记失败。
    ``on_pages(已读完几页, 共几页)``：长文件分段读时每段读完报一次（``claude_ocr.segments``）。"""
    media_type = mimetypes.guess_type(filename or "")[0] or ""
    if not media_type.startswith("image/") and media_type != "application/pdf":
        from pearnly_core import ocr
        media_type = ocr.detect_image_mime(content)
    started = time.monotonic()
    outcome = client.read("voucher", [(content, media_type)], on_pages=on_pages, buyer_tax=own_tax)
    if not outcome.get("read"):
        raise ContentError(ALL_UNREAD)
    outcome.setdefault("seconds", round(time.monotonic() - started, 2))
    return to_pipeline(outcome, page_count, anchor_year, own_tax, own_name).model_dump_json(), evidence(outcome)


def recognize_original(stored, filename, page_count, anchor_year, on_pages=None, own_tax="", own_name=""):
    """原件存在甲骨文（ADR-023，``files.service.edge_original``）：只交 ``(对象名, sha256)``，甲骨文读文件、转正、渲染、交 Claude。
    返回同 :func:`recognize`。甲骨文连不上抛 ``Deferred``（原件就在那台上，等它回来再读）。"""
    started = time.monotonic()
    # 登记成几页的图片只有多页 TIFF
    frames = page_count if (mimetypes.guess_type(filename or "")[0] or "").startswith("image/") else 1
    outcome = client.read_original("voucher", *stored, on_pages=on_pages, frames=frames, buyer_tax=own_tax)
    if not outcome.get("read"):
        raise ContentError(ALL_UNREAD)
    outcome.setdefault("seconds", round(time.monotonic() - started, 2))
    return to_pipeline(outcome, page_count, anchor_year, own_tax, own_name).model_dump_json(), evidence(outcome)


def recognize_table(document, anchor_year):
    """表格文件（Excel / Word，``table_inputs`` 解出的逻辑页）：每个逻辑页的文字交 Claude（与谷歌路线 ``run_table`` 同样按页读），
    每页的结果放回同一页号。返回 ``(pipeline_json, evidence)``。"""
    from pearnly_cowork.ocr.engine.runner import page_text

    pages, rows, usd, seconds = [], [], 0.0, 0.0
    for logical in document.pages:
        outcome = client.read("voucher", [], text=page_text(logical))
        if not outcome.get("read"):
            raise ContentError(ALL_UNREAD)
        page = to_pipeline(outcome, 1, anchor_year).pages[0]
        page.page_number = logical.page_number
        pages.append(page)
        rows += evidence(outcome)
        usd += outcome.get("usd") or 0
        seconds += outcome.get("seconds") or 0
    body = {"pages": [page.model_dump(mode="json") for page in pages], "page_count": document.page_count,
            "elapsed_ms": int(seconds * 1000), "engine": ENGINE, "estimated_cost_thb": round(usd * 35, 4)}
    return PipelineResult.model_validate(body, context={"anchor_year": anchor_year}).model_dump_json(), rows
