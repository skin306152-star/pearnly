"""Physical-page evidence and recognition quality from deployed ec2e5c957e6b.

Sources: services/ocr/legacy_adapter.py, recognize/core.py:44-62,287-345,
recognize/persist.py:178-186 and entrypoints.py:187-197.
The adapter consumes validated pipeline value objects with model_dump(), not
unvalidated provider JSON. It performs no OCR, schema validation or grouping.
"""

from copy import deepcopy

from pearnly_core.tax_documents import codes as tax_codes, ledger_guard, rules as tax_rules

# 拆过税的页在 `_extraction_audit` 里记下识别原读数的键（只给排查看，不显示、不交人选）。
INCLUDED_VAT_AUDIT = "vat_included"


def _invoice_fields(invoice) -> dict:
	fields = invoice.model_dump(mode="json")
	fields.pop("additional_invoices", None)
	if not fields.get("payment_received"):
		fields.pop("payment_received", None)
	for key in ("payment_status", "due_date", "price_mode"):
		if not fields.get(key):
			fields.pop(key, None)  # 只在票面写明现 / 赊、到期日 / 账期、含税 / 不含税时带（见 ThaiInvoice）
	if not fields.get("marked_cancelled"):
		fields.pop("marked_cancelled", None)  # 只在认出作废时带（内部标记，见 ThaiInvoice.marked_cancelled）
	tax_ids = []
	if invoice.seller_tax:
		tax_ids.append(invoice.seller_tax)
	if invoice.buyer_tax and invoice.buyer_tax not in tax_ids:
		tax_ids.append(invoice.buyer_tax)
	fields["tax_ids"] = tax_ids
	return fields


def _page_entry(page, invoice=None, *, additional=False) -> dict:
	invoice = page.invoice if invoice is None else invoice
	entry = {
		"page_number": page.page_number, "page": page.page_number, "page_index": page.page_number,
		"text": "", "lines": [], "fields": _invoice_fields(invoice),
		"is_copy": bool(invoice.is_copy_or_duplicate), "is_duplicate": False,
		"_multi_invoice_sibling": bool(additional),
		"elapsed_ms": int(page.total_ms),
		"input_tokens": int(page.layer2_input_tokens + page.layer3_input_tokens),
		"output_tokens": int(page.layer2_output_tokens + page.layer3_output_tokens),
		"error": page.error, "_layer_chain": list(page.layer_chain),
		"_trigger_reasons": list(page.trigger_reasons),
		"_needs_manual_review": bool(page.needs_manual_review),
		"_layer1_avg_confidence": float(page.layer1_avg_confidence),
		"_document_type": str(page.document_type), "_confidence_band": str(page.confidence_band),
		"_final_confidence": float(page.final_confidence),
		"_validation_warnings": list(page.validation_warnings),
		"_extraction_audit": page.extraction_audit,
	}
	if page.declared_direction:
		entry["fields"]["direction"] = page.declared_direction
	if page.source_history_id:
		entry["fields"]["history_id"] = page.source_history_id
	if page.document is not None:
		entry["document"] = page.document.model_dump(mode="json")
	return entry


def flatten_pipeline_pages(pages) -> list[dict]:
	"""Expand same-page invoices while retaining their original 1-based page ID.

	Extra invoices repeat page-level diagnostics, timings and token counts in
	legacy history. Never sum this expanded list to derive physical pages or
	provider usage; use the unexpanded pipeline result for those measures.
	"""
	result = []
	for page in pages:
		result.append(_page_entry(page))
		for invoice in page.invoice.additional_invoices or []:
			result.append(_page_entry(page, invoice, additional=True))
	return deepcopy(result)


def aggregate_confidence_band(pages) -> str:
	priority = {"needs_review": 2, "yellow_confirm": 1, "auto": 0}
	worst = "auto"
	for page in pages:
		if priority.get(page.confidence_band, 0) > priority[worst]:
			worst = page.confidence_band
	return worst


def page_confidence(page: dict) -> int:
	fields = page.get("fields", {}) or {}
	score = sum(bool(fields.get(key)) for key in ("invoice_number", "date", "total_amount"))
	score += bool(fields.get("seller_name") or fields.get("seller_tax"))
	score += bool(fields.get("buyer_name") or fields.get("buyer_tax"))
	if fields.get("items") or (fields.get("subtotal") and fields.get("vat")):
		score += 2
	return score


def assess_confidence(pages: list[dict], mark_duplicates: bool = True) -> dict:
	"""Legacy duplicate marking and highest-page quality, on an independent copy.

	``mark_duplicates=False``（Claude 路线，主会话 12-03）：模型已把跨页的票、原件与副本合成一条，出几条存几张，这一层不再按单号标重复
	（同一页上被读成同号的不同小票会被吞掉，用户口径推送不查重、不拦）。"""
	pages = deepcopy(pages)
	if not mark_duplicates:
		for page in pages:
			page["is_duplicate"] = False
		maximum = max((page_confidence(page) for page in pages), default=0)
		return {"pages": pages, "confidence": "high" if maximum >= 6 else "medium" if maximum >= 3 else "low"}
	seen, primary = set(), []
	for page in pages:
		number = (page.get("fields") or {}).get("invoice_number")
		if page.get("is_copy", False) or (number and number in seen):
			page["is_duplicate"] = True
			continue
		if number:
			seen.add(number)
		page["is_duplicate"] = False
		primary.append(page)
	if not primary and pages:
		unique, seen = [], set()
		for page in pages:
			number = (page.get("fields") or {}).get("invoice_number")
			if number and number in seen:
				continue
			if number:
				seen.add(number)
			unique.append(page)
		if unique:
			best = max(unique, key=page_confidence)
			best["is_duplicate"] = False
			primary.append(best)
	maximum = max((page_confidence(page) for page in primary), default=0)
	return {"pages": pages, "confidence": "high" if maximum >= 6 else "medium" if maximum >= 3 else "low"}


def restore_total_before_withholding(pages: list[dict]) -> int:
	"""读出了预扣税额、合计却是扣了预扣税之后的实付额（未税 + 税额 − 预扣 = 合计）：合计改回扣前的含税总额（票面
	「จำนวนเงินรวมทั้งสิ้น」，会计登记与金标都按它），预扣额照旧单独存。回改了几张。

	2026-10-02 金标评测（零费用重放已存结果）：第一批改 5 张全对、扩充批改 17 张合计错 28 → 14，其余字段不变。"""
	from decimal import Decimal, InvalidOperation

	def money(value):
		try:
			return Decimal(str(value).replace(",", "").strip()) if value not in (None, "") else None
		except InvalidOperation:
			return None

	changed = 0
	for page in pages or []:
		fields = (page or {}).get("fields") or {}
		subtotal, vat, total, withheld = (money(fields.get(key)) for key in ("subtotal", "vat", "total_amount", "wht_amount"))
		if withheld and withheld > 0 and None not in (subtotal, vat, total) and abs(subtotal + vat - withheld - total) <= Decimal("0.02"):
			fields["total_amount"] = f"{subtotal + vat:.2f}"
			changed += 1
	return changed


def _not_invoice(fields) -> bool:
	value = fields.get("is_not_invoice")
	return value.strip().lower() == "true" if isinstance(value, str) else bool(value)


def printed_texts(fields: dict) -> list:
	"""这张票识别字段里抄自票面的文字：备注、品名、金额栏（看有没有写明免税 / 零税率）。

	同一栏的栏名与原文拼成一条（「VAT」+「0%」→「VAT 0%」）：识别常把栏名与数分开记，分开就认不出写明的零税率。"""
	texts = [fields.get("notes")]
	texts += [item.get("name") for item in fields.get("items") or [] if isinstance(item, dict)]
	refs = fields.get("source_refs")
	for ref in (refs.values() if isinstance(refs, dict) else ()):
		if isinstance(ref, dict):
			texts.append(" ".join(part.strip() for part in (ref.get("source_column"), ref.get("source_text"))
				if isinstance(part, str) and part.strip()))
	return [text for text in texts if isinstance(text, str) and text.strip()]


def _vat_printed(fields: dict):
	"""税额那一栏的票面原文（识别的 `source_refs.vat.source_text`）；没有就是 None。"""
	refs = fields.get("source_refs")
	ref = refs.get("vat") if isinstance(refs, dict) else None
	return ref.get("source_text") if isinstance(ref, dict) else None


def included_vat(fields):
	"""一张票的识别字段按共用规则（`pearnly_core.tax_documents.rules.included_vat`）该不该拆含税价；不是票据返回 None。"""
	if not isinstance(fields, dict) or _not_invoice(fields):
		return None
	return tax_rules.included_vat(fields.get("document_type"), fields.get("total_amount"),
		subtotal=fields.get("subtotal"), vat=fields.get("vat"), wht_amount=fields.get("wht_amount"),
		currency=fields.get("currency"), texts=printed_texts(fields), vat_printed=_vat_printed(fields))


def included_sale(fields, own_tax=""):
	"""本公司开的正式税票，写明含税、税前额与税额都没读到：税额由总额准确算出（同一条拆法），不交人补。ERP 的销售识别本来就这样算
	（12-24 D-51，两产品对齐）。采购的正式税票不算：没印税额就没有能抵的进项税，照旧停下交人。不是这种情形返回 None。"""
	if not isinstance(fields, dict) or _not_invoice(fields) or fields.get("price_mode") != "inclusive":
		return None
	# 平台码「正式税票」还包括没有税票抬头的发票、水电单等：按识别给的种类认（同写账前的护栏）
	if fields.get("document_type") != tax_codes.TAX_INVOICE or fields.get("doc_kind") not in ledger_guard.TAX_INVOICE_TITLES or any(str(fields.get(key) or "").strip() for key in ("subtotal", "vat")):
		return None
	from pearnly_core.express_rules.contracts.push import resolve_direction  # 识别镜像也导入本模块、不带写账规则：用到时才导入

	if resolve_direction({"fields": fields}, {}, own_tax_id=own_tax) != "sales":
		return None
	return included_vat({**fields, "document_type": tax_codes.SIMPLIFIED_TAX_INVOICE})


def split_included_vat(pages: list[dict], own_tax="") -> int:
	"""简式税票的票面价依法含 VAT（ม.86/6）：识别出税额 0 / 没写、税前额就是总额的，按 7/107 拆出税前额与税额。
	销项、进项一样拆（进项抵不抵仍由推送时「小票 / 简式税票问一次抵不抵进项」定）；已拆好的、别的票种、外币、
	写明免税 / 零税率的、票面税额栏明确印着 0 的不动。只规整数字：不加提示、不交人选，原读数记进这一页的 `_extraction_audit`。返回改了几页。

	2026-10-13 testcowork 教程录制：手写 ABB 合计 727.00 读成税前 727.00、税额 0，ภ.พ.30 少记 47.56 销项税；
	同一本另三张模型自己拆对了（597.00 → 557.94 + 39.06）。

	``own_tax``：本公司税号，没声明方向的票按它认是不是销售（:func:`included_sale`）。"""
	changed = 0
	for page in pages or []:
		fields = page.get("fields") if isinstance(page, dict) else None
		split = included_sale(fields, own_tax) or included_vat(fields)
		if split is None or not split.applies:
			continue
		audit = page.get("_extraction_audit")
		page["_extraction_audit"] = {**(audit if isinstance(audit, dict) else {}),
			INCLUDED_VAT_AUDIT: {"subtotal": fields.get("subtotal"), "vat": fields.get("vat")}}
		fields["subtotal"], fields["vat"] = f"{split.subtotal:.2f}", f"{split.vat:.2f}"
		changed += 1
	return changed


def all_pages_not_invoice(pages: list[dict]) -> bool:
	if not pages:
		return False
	for page in pages:
		value = ((page or {}).get("fields") or {}).get("is_not_invoice")
		if isinstance(value, str):
			value = value.strip().lower() == "true"
		if not value:
			return False
	return True


def history_pages(group: dict) -> list[dict]:
	"""Save every source page; only the first page receives the merged fields.

	Input is a source grouper result: source_pages plus invoice_fields. This
	function does not decide invoice boundaries or recompute money.
	"""
	pages = deepcopy(group["source_pages"])
	if pages and group.get("invoice_fields"):
		pages[0]["fields"] = deepcopy(group["invoice_fields"])
	return pages
