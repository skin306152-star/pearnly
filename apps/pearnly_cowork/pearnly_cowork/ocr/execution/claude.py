"""Cowork 的 Claude 识别路线（ADR-022）：本站点选了 Claude 时，图片 / PDF 整份（表格文件按逻辑页的文字）交共用层 ``pearnly_core.claude_ocr``
（Haiku→Opus，不调谷歌），把标准格式转成 ``PipelineResult``（每个实体页一条：该页第一张单放页上、其余进
``additional_invoices``；续页按「非发票」留作证据；长文件由共用层按段读完，段数到上限还没读到的页按「读不出」标红），
之后存档、推送、扣费照旧。"""
import hashlib
import json
import mimetypes
import time

from pearnly_core.claude_ocr import client, lines as claude_lines, segments, spec
from pearnly_core.tax_documents import claude_kinds, codes as tax_codes, payment_terms, printed_parties
from pearnly_cowork.ocr.engine.errors import ALL_UNREAD, ContentError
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


def invoice(read, doc, copy, own_tax="", own_name=""):
    """一张单 → Cowork 的发票字段。``own_tax`` 是本工作空间的税号：票上印着本公司做买方就补进买方税号（`claude_kinds.with_own_buyer`）。
    之后按识别后规整（`printed_parties.settle`，12-14）：本方名称用 ``own_name``（工作空间主档名称）、分店号只认数字、去掉全空明细行。"""
    kind = read.get("doc_kind")
    doc = printed_parties.settle(claude_kinds.with_own_buyer(doc, own_tax), own_tax, own_name)
    currency = _s(doc.get("currency")).strip()
    document_type = claude_kinds.document_type(kind, doc, own_tax)
    paid = payment_terms.settled(doc, document_type)  # 票面写明的现 / 赊（12-22，与 ERP 同一份）：写账时在记住的选择之前
    return {
        "document_type": document_type, "is_not_invoice": read.get("entry") != "enter" and kind not in POLICY_KINDS,
        "is_copy_or_duplicate": copy, "document_flag": "withholding_certificate" if kind == "withholding_certificate" else "",
        "doc_kind": _s(kind),
        "marked_cancelled": doc.get(spec.CANCELLED) is True,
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
                   "subtotal": _s(line.get("amount"))} for line in doc.get("lines") or []],
        "notes": _s(doc.get("notes")), "category": "", "additional_invoices": [], "source_refs": {},
        "unsettled": {field: _s(value) for field, value in (doc.get(segments.UNSETTLED) or {}).items()},
    }


def to_pipeline(outcome, page_count, anchor_year, own_tax="", own_name=""):
    """标准格式 → PipelineResult（每个实体页一条）。``own_tax`` / ``own_name``：本工作空间税号与主档名称（见 :func:`invoice`）。"""
    read = outcome.get("read") or {}
    copy = read.get("copy_marking") == "copy"
    unread = set(outcome.get("pages_unread") or ())
    models = [s["model"] for s in claude_lines.reading_stages(outcome.get("stages"))]  # 明细补读不算升级
    chain = ["CLAUDE", *[m.upper() for m in models]]
    by_page = {}
    for doc in read.get("documents") or []:
        page = doc.get("page") if isinstance(doc.get("page"), int) and 1 <= doc["page"] <= page_count else 1
        by_page.setdefault(page, []).append(invoice(read, doc, copy, own_tax, own_name))
    pages = []
    for number in range(1, page_count + 1):
        found = by_page.get(number) or []
        if number in unread:
            body = invoice(read, {}, copy) | {"is_not_invoice": False}
            pages.append({"page_number": number, "invoice": body, "layer_chain": [*chain, UNREAD_STAGE],
                          "needs_manual_review": True, "confidence_band": "needs_review"})
            continue
        if found:
            first = found[0]
            first["additional_invoices"] = found[1:]
        else:
            # 没有单据的页：非票据文件的各页，或跨页单据的续页 —— 都按「非发票」留作证据。
            first = invoice(read, {}, copy) | {"is_not_invoice": True, "document_type": tax_codes.OTHER,
                                                  "notes": "claude: no document starts on this page"}
        pages.append({"page_number": number, "invoice": first, "layer_chain": chain, "layer2_model": models[0] if models else "",
                      "layer3_model": models[1] if len(models) > 1 else "",
                      "trigger_reasons": list(outcome.get("why") or [])})
    body = {"pages": pages, "page_count": page_count, "elapsed_ms": int((outcome.get("seconds") or 0) * 1000),
            "engine": ENGINE, "estimated_cost_thb": round((outcome.get("usd") or 0) * 35, 4)}
    result = PipelineResult.model_validate(body, context={"anchor_year": anchor_year})
    for page in result.pages:
        # 数字写法规整（同谷歌路线的直读闸 `runner.gate`）：「1,234.50」「฿99」「3%」→ 纯数字，读不懂的原样留给核对（主会话 11-19：
        # Claude 路线原先完全没规整，到 MR.ERP 导入表时明细静默变 0、预扣税率丢掉）
        for invoice_ in [page.invoice, *(getattr(page.invoice, "additional_invoices", None) or [])]:
            if invoice_ is not None and not getattr(invoice_, "is_not_invoice", False):
                normalize_amounts(invoice_)
                # 到期日：账期天数从最后定下的单据日期算起（模型给的年份读错时，`ThaiInvoice` 已按票面原文改正）
                invoice_.due_date = payment_terms.due(invoice_.model_dump(include={"date", "due_date", "payment_method", "notes"}))
    return result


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
    outcome = client.read("voucher", [(content, media_type)], on_pages=on_pages)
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
    outcome = client.read_original("voucher", *stored, on_pages=on_pages, frames=frames)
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
