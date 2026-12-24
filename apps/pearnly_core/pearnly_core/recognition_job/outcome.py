"""识别的标准结果（多产品共用，纯计算：不依赖 Frappe、不碰 IO、不认识产品的表）。

``claude_ocr.client`` 回来的一份读法，先在这里整理成 :class:`Outcome`，产品再把它改成自己的字段（Cowork ``ocr.execution.claude``、
ERP ``recognition.claude``）。票面规则按什么次序用只写在 :func:`document` 一处：以后加一步规则，两个产品同时生效，不用各接一遍
（2026-12-22，识别共用框架第 1 步）。产品里不得再直接调这几条规则，由 tests/test_recognition_outcome.py 守住。

到期日不在这里：两个产品定单据日期的时机不同，各自用 ``tax_documents.payment_terms.due`` 从最后定下的日期算。
"""
from dataclasses import dataclass, field
from typing import Any, Mapping

from pearnly_core.claude_ocr import consistency, lines, segments, spec
from pearnly_core.tax_documents import amounts, claude_kinds, codes, payment_terms, printed_parties, rules

ENTER = "enter"


@dataclass(frozen=True)
class Document:
    """一张票。``doc`` 是整理后的票面（识别标准格式，字段一个不少）；其余是由票面定下来的结论。"""
    doc: Mapping[str, Any]
    kind: Any            # 识别给的票种（``claude_ocr.spec``），整份文件一个
    entry: Any           # ``enter`` = 要录的单据
    copy: bool           # 票面印着副本
    document_type: str   # 全平台票种码（``tax_documents.codes``）
    paid: str            # 票面写明的付款方式 / 账期，没写明是空（``payment_terms.settled``）
    cancelled: bool      # 票面印着作废
    unsettled: Mapping[str, Any]  # 重读后仍定不下来的栏：``{栏: 读出的值}``
    vat_filled: bool     # 税额是由税前与总额算出来补上的，不是票上读到的（:func:`_with_missed_vat`）
    page: Any            # 从第几页起（模型给的原值，出界的由产品自己的口径归页）


@dataclass(frozen=True)
class Outcome:
    """一份文件的读法。``ok`` 为假是读不出（这时没有票）。"""
    ok: bool
    kind: Any = None
    entry: Any = None
    copy: bool = False
    documents: tuple = ()
    pages_unread: tuple = ()  # 没读到的页
    models: tuple = ()        # 识别用过的模型，按次序（明细补读不算）
    why: tuple = ()
    escalated: Any = None
    usd: Any = None
    seconds: Any = None
    where: Any = None
    read: Mapping[str, Any] = field(default_factory=dict)  # 识别的原话，产品只为兼容取用


def _with_missed_vat(doc, kind, document_type):
    """只漏读了税额的税票补上（`amounts.with_missed_vat`，12-24 D-51）→ ``(票面, 补没补)``。要有 13 位卖方税号、票面没写免税 / 零税率；
    普通收据、增减项单、别的种类不补。补上后含税 / 未税照明细再定一次（读到税额时 `consistency.settle` 本来就会定）。"""
    if document_type not in (codes.TAX_INVOICE, codes.SIMPLIFIED_TAX_INVOICE) or rules.is_debit_note(kind) \
            or len(amounts.digits(doc.get("seller_tax"))) != 13 \
            or rules.no_vat_marked([doc.get("notes"), *(line.get("description") for line in doc.get("lines") or [])]):
        return doc, False
    filled = amounts.with_missed_vat(doc)
    if filled.get("vat") == doc.get("vat"):
        return doc, False
    consistency.settle({"entry": ENTER, "documents": [filled]})
    return filled, True


def document(read, doc, own_tax=None, own_name=None) -> Document:
    """一张票的整理，次序就是口径：本公司做买方补税号 → 本方名称、分店号、全空明细行 → 票种 → 漏读的税额 → 票面写明的付款方式。
    ``own_tax`` / ``own_name``：本公司税号与主档名称，由产品给。不改传进来的 ``doc``。"""
    kind = read.get("doc_kind")
    doc = printed_parties.settle(claude_kinds.with_own_buyer(doc, own_tax), own_tax, own_name)
    document_type = claude_kinds.document_type(kind, doc, own_tax)
    doc, vat_filled = _with_missed_vat(doc, kind, document_type)
    return Document(doc=doc, kind=kind, entry=read.get("entry"), copy=read.get("copy_marking") == "copy",
                    document_type=document_type, paid=payment_terms.settled(doc, document_type),
                    cancelled=doc.get(spec.CANCELLED) is True, unsettled=dict(doc.get(segments.UNSETTLED) or {}),
                    vat_filled=vat_filled,
                    page=doc.get("page"))


def of(answer, own_tax=None, own_name=None) -> Outcome:
    """``claude_ocr.client`` 的回答 → :class:`Outcome`。"""
    read = answer.get("read") or {}
    return Outcome(ok=bool(read), kind=read.get("doc_kind"), entry=read.get("entry"), copy=read.get("copy_marking") == "copy",
                   documents=tuple(document(read, doc, own_tax, own_name) for doc in read.get("documents") or []),
                   pages_unread=tuple(answer.get("pages_unread") or ()),
                   models=tuple(stage["model"] for stage in lines.reading_stages(answer.get("stages"))),
                   why=tuple(answer.get("why") or ()), escalated=answer.get("escalated"), usd=answer.get("usd"),
                   seconds=answer.get("seconds"), where=answer.get("where"), read=read)


__all__ = ["Document", "ENTER", "Outcome", "document", "of"]
