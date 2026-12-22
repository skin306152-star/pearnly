"""Pure invoice grouping from deployed ec2e5c957e6b invoice_grouper.py.

Three routing strategies, continuation/standalone money blocks, nonadjacent
same-number pages and physical page indices retain
the production algorithm; items are joined in page order without deduplication
(2026-12-15). Monetary comparisons use exact Decimal;
known differences from binary float are enumerated in source-parity tests.
Input pages must already be validated. No framework, IO, clocks or provider.

Output is directly consumable by ocr.pages.history_pages. Work on a deep copy
so the caller can retain raw OCR evidence independently of merged fields.
"""

from copy import deepcopy
from decimal import Decimal
from typing import List, Dict, Any

from pearnly_cowork.ocr.money import normalize_money
from pearnly_cowork.ocr.schema.invoice import ThaiInvoice

# 合并时标量字段全量随行,不再手工白名单——白名单漏字段会静默蒸发
# (f003 折扣漏合并、台账#5 currency/document_type 不透出,同一类病)。
# items/notes 有专用合并逻辑;嵌套结构与页级判定标志不属于发票字段。
_NON_SCALAR_FIELDS = frozenset(
    {
        "items",
        "notes",
        "additional_invoices",
        "source_refs",
        "is_not_invoice",
        "is_copy_or_duplicate",
        "marked_cancelled",
    }
)
_SCALAR_FIELDS = tuple(k for k in ThaiInvoice.model_fields if k not in _NON_SCALAR_FIELDS)

# 溯源键不在 ThaiInvoice 里(它们不是票面内容),而合并是按模型字段名重建 dict 的 ——
# 不显式带过来,会计的分类裁决与防重单钥匙就在这一步静默蒸发(2026-07-25 真机回导实锤)。
_PROVENANCE_FIELDS = ("direction", "history_id")


def _is_empty(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str) and not v.strip():
        return True
    return False


def _first_non_empty(pages: List[Dict], field: str):
    """从多页中取第一个非空的字段值"""
    for p in pages:
        f = p.get("fields") or {}
        v = f.get(field)
        if not _is_empty(v):
            return v
    return None


def _items(pages: List[Dict]) -> List[Dict]:
    """同一张票各页的明细按页序原样接上（2026-12-15 去掉原 ``_merge_items`` 的跨页 / 同页去重，用户同意）。

    原做法把（名称、数量、单价）相同或名称互为子串的行当复写联重复删掉：票面真有两行相同（油票「两种水各送一份」、赠品）
    就被删成一行（70 页油票 176 张里 44 张因此少行；金标 5 张保留重复行才对得上票面）。复写联现在由识别在读法里认成同一张
    （多行 A4 + 淡色副本联两联、同页两联、三联各读 3 遍都只出一张、明细不翻倍，12-15 补测），这里不再猜。"""
    out: List[Dict] = []
    for p in pages:
        items = (p.get("fields") or {}).get("items") or []
        if isinstance(items, list):
            out.extend(item for item in items if isinstance(item, dict))
    return out


# 金额块：同一张票的小计 / 折扣 / 税额 / 合计必须整组取自同一页。合计只印在最后一页的多页票，第 1 页常被读出一组
# 编出来的数（明细加总、税额 0），逐字段「取第一个非空」就让它盖掉末页印着的真合计（10-09 实测：54,056.40 的票
# 记成 28,770、税 0）。从最后一页往前取第一组自己对得上（小计 − 折扣 + 税额 ≈ 合计）且税额大于 0 的；编出来的那组
# 恰是「税 0、小计 = 合计」，也自洽，不能当证据（金标 215 份重放：只认自洽就弄坏 2 份续页是税 0 汇总的票）。
# 没有这样的页照旧逐字段取。
_MONEY_BLOCK = ("subtotal", "discount", "vat", "total_amount")
_MONEY_NEAR_BLOCK = ("wht_rate", "wht_amount", "cash_amount", "change_amount")  # 印在合计旁：那页没有才取别页的
_BLOCK_TOLERANCE = Decimal("1.00")


def _consistent_money_block(fields: Dict[str, Any]) -> bool:
    total, sub = normalize_money(fields.get("total_amount")), normalize_money(fields.get("subtotal"))
    if total is None or sub is None or total <= 0:
        return False
    vat = normalize_money(fields.get("vat"))
    if vat is None or vat <= 0:
        return False
    discount = normalize_money(fields.get("discount")) or Decimal(0)
    return any(abs(base + vat - total) <= _BLOCK_TOLERANCE for base in (sub - discount, sub))


def _money_page(pages_group: List[Dict]):
    for page in reversed(pages_group):
        fields = page.get("fields") or {}
        if _consistent_money_block(fields):
            return fields
    return None


def _build_invoice_from_pages(pages_group: List[Dict]) -> Dict[str, Any]:
    """把同一张发票的 N 页合并成一个 fields 字典"""
    if not pages_group:
        return {}
    # 标量字段一律取第一个非空(跨页发票各字段可能散在不同页)
    merged_fields: Dict[str, Any] = {k: _first_non_empty(pages_group, k) for k in _SCALAR_FIELDS}
    money = _money_page(pages_group) if len(pages_group) > 1 else None
    if money is not None:
        for key in _MONEY_BLOCK:
            merged_fields[key] = money.get(key) if not _is_empty(money.get(key)) else None
        for key in _MONEY_NEAR_BLOCK:
            if not _is_empty(money.get(key)):
                merged_fields[key] = money.get(key)
    # 录不录的类别标记要每页一致才算：并成一张的几页里只有一页带标记时，不让整张票跟着这一页走（2026-10-07）
    flags = {str((p.get("fields") or {}).get("document_flag") or "") for p in pages_group}
    merged_fields["document_flag"] = flags.pop() if len(flags) == 1 else ""
    # 作废标记相反：并成一张的几页里哪一页认出作废，整张都算（只让自动推送停下，认多了不丢票，12-15）
    if any((p.get("fields") or {}).get("marked_cancelled") is True for p in pages_group):
        merged_fields["marked_cancelled"] = True
    # 票面写明的现 / 赊：税票页写账期、同号收据页写已付时，收据在场就是已付（12-22），不按先后取第一页的
    if any((p.get("fields") or {}).get("payment_status") == "paid" for p in pages_group):
        merged_fields["payment_status"] = "paid"
    for k in _PROVENANCE_FIELDS:
        v = _first_non_empty(pages_group, k)
        if not _is_empty(v):
            merged_fields[k] = v
    merged_fields["items"] = _items(pages_group)
    # notes 拼接
    notes = []
    for p in pages_group:
        f = p.get("fields") or {}
        n = f.get("notes")
        if not _is_empty(n):
            notes.append(str(n))
    if notes:
        merged_fields["notes"] = " · ".join(notes)
    return merged_fields


def _self_contained_total(fields: Dict[str, Any]):
    """无发票号的页若自带完整钱块(总额 + 税基或税额)→ 它自成一张发票,不是续页。

    真正的续页至多带一个结尾总额(或只是溢出的明细行),不会自带 subtotal/vat;据此把
    「另一张打包票的号没读出来」与「同一张票跨页续表」区分开——前者过去被无条件并进第一
    张(见旧策略1),N 张打包票于是塌成 1 张、被吞票的金额一并蒸发。返回归一化后的总额
    (供与前一张比对,避免把每页重复打印汇总块的续页误判成独立票);非自足页返回 None。"""
    if _is_empty(fields.get("total_amount")):
        return None
    if _is_empty(fields.get("subtotal")) and _is_empty(fields.get("vat")):
        return None
    return normalize_money(fields.get("total_amount"))


def _group_by_invoice_boundary(pages: List[Dict]) -> List[Dict[str, Any]]:
    """按页序切分发票:带号页开一张(同号页再并回,治跨页重复页眉);无号页默认续接当前
    发票,但「自足且总额与当前不同」的无号页判为独立发票。取代旧「无号页一律并入第一组」。"""
    groups: List[Dict[str, Any]] = []
    by_number: Dict[str, Dict[str, Any]] = {}
    current = None
    pending: List[Dict] = []  # 首张发票成型前的前导无号非自足页,等它来收

    def _new_group() -> Dict[str, Any]:
        g = {"source_pages": [], "page_indices": [], "_total": None}
        groups.append(g)
        return g

    def _flush_pending(group: Dict[str, Any]) -> None:
        if pending:
            group["source_pages"][:0] = pending
            group["page_indices"].extend(pp["page_index"] for pp in pending)
            pending.clear()

    for p in pages:
        f = p.get("fields") or {}
        inv_no = f.get("invoice_number")
        if not _is_empty(inv_no):
            key = str(inv_no).strip()
            current = by_number.get(key)
            if current is None:
                current = _new_group()
                by_number[key] = current
                _flush_pending(current)
        else:
            sc_total = _self_contained_total(f)
            cur_total = current["_total"] if current else None
            if sc_total is not None and (current is None or sc_total != cur_total):
                current = _new_group()
                _flush_pending(current)
            elif current is None:
                pending.append(p)  # 前导无号非自足页 · 挂起等第一张发票
                continue
        current["source_pages"].append(p)
        current["page_indices"].append(p["page_index"])
        if current["_total"] is None and not _is_empty(f.get("total_amount")):
            current["_total"] = normalize_money(f.get("total_amount"))

    if pending:  # 全程无一张成型发票(极少见)→ 兜成一张
        g = current or _new_group()
        for pp in pending:
            g["source_pages"].append(pp)
            g["page_indices"].append(pp["page_index"])

    return [
        {
            "invoice_fields": _build_invoice_from_pages(g["source_pages"]),
            "source_pages": g["source_pages"],
            "page_indices": sorted(g["page_indices"]),
        }
        for g in groups
    ]


def group_invoices(pages: List[Dict]) -> List[Dict[str, Any]]:
    """
    把一个 PDF 的所有页分组成 M 张独立发票

    输入:pages = [{"page_index": 1, "fields": {...}}, ...]
    输出:[
        {
            "invoice_fields": {合并后的字段},
            "source_pages": [原始页对象列表],
            "page_indices": [1, 2]  # 1-based
        },
        ...
    ]
    """
    if not pages:
        return []
    # Keep source evidence owned by the caller intact; the source algorithm
    # appends page_index and may replace an item name during copy deduplication.
    pages = deepcopy(pages)

    # 给每页标上 1-based 的 page_index(如果没有)
    for i, p in enumerate(pages, start=1):
        if "page_index" not in p:
            p["page_index"] = i

    # ------ 策略 1:按 invoice_number 分界 ------
    # 门槛:有发票号的页覆盖过半(无号页 ≤ 半数)才按号分界;否则落金额分界(策略2)。
    # groups_by_inv/pages_without_inv 仅用于门槛判定;分界与无号页归属见
    # _group_by_invoice_boundary(续页并入当前票,自足的无号页自成一张 · 不再吞进第一组)。
    groups_by_inv = {}
    pages_without_inv = []
    for p in pages:
        f = p.get("fields") or {}
        if not _is_empty(f.get("invoice_number")):
            groups_by_inv.setdefault(str(f["invoice_number"]).strip(), []).append(p)
        else:
            pages_without_inv.append(p)

    if groups_by_inv and len(pages_without_inv) * 2 <= len(pages):
        return _group_by_invoice_boundary(pages)

    # ------ 策略 2:按金额页分界 ------
    # 没有发票号 · 看每页是否有 total_amount
    # 规则:有 total 的页作为一张发票的"结束页" · 它和前面所有无 total 的页合并
    has_total_any = any(not _is_empty((p.get("fields") or {}).get("total_amount")) for p in pages)

    if has_total_any:
        result = []
        buffer = []  # 累积无 total 的页
        for p in pages:
            buffer.append(p)
            f = p.get("fields") or {}
            total = f.get("total_amount")
            if not _is_empty(total):
                # 这是一张发票的结束
                result.append(
                    {
                        "invoice_fields": _build_invoice_from_pages(buffer),
                        "source_pages": buffer,
                        "page_indices": [pp["page_index"] for pp in buffer],
                    }
                )
                buffer = []
        # Retain the deployed tail behavior: append evidence pages but do not
        # rebuild invoice_fields here. A trailing page's items/notes are not
        # merged into the first-page summary; changing this needs its own fix.
        # 剩余的 buffer(结尾无 total 的页)· 附加到最后一张
        if buffer:
            if result:
                result[-1]["source_pages"].extend(buffer)
                result[-1]["page_indices"].extend([p["page_index"] for p in buffer])
            else:
                # 理论上不会到这里 · 但保险
                result.append(
                    {
                        "invoice_fields": _build_invoice_from_pages(buffer),
                        "source_pages": buffer,
                        "page_indices": [p["page_index"] for p in buffer],
                    }
                )
        return result

    # ------ 策略 3:fallback 全部作为一张 ------
    return [
        {
            "invoice_fields": _build_invoice_from_pages(pages),
            "source_pages": pages,
            "page_indices": [p["page_index"] for p in pages],
        }
    ]
