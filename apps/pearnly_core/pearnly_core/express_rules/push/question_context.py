"""每道「要人选」的题的上下文（提问重做 12-16，docs/work/2026-12-16-ask-redo.md）：哪张票、哪一行、问什么、管多久、原件。

共用层只算一份，各入口（Cowork 网页弹窗 / 复核页、LINE、CC 引导卡 / 代录 / 待处理、ERP 网页弹窗 / LINE / CC）只负责用官方原生组件摆出来，
不各自再拼。纯函数：不读库、不调框架；原件地址由产品适配层按自己的文件服务给（``original``）。

题的形状同 `choices.resolve` 的 ``needed``：``{kind, subject, label, record_subject?, …}``。``context``：

- ``doc``：``number``（单号）、``party``（对方名）、``party_tax``（对方税号）、``direction``（sales / purchase）、``original``（原件地址，没有为空）；
- ``line``：这道题问的是哪一行（存货、仓库、按行的费用科目题才有）：``name`` / ``qty``（去掉小数末尾的 0）/ ``price``（票面原样，没有为空）、``row``（第几行，
  从 1 起）、``same_name``（同名几行；> 1 时各入口写出第几行）；对不上任何一行为 None；
- ``ask``：问什么（题名词条的类别：customer / supplier / item / account / payment / location / …），各产品按自己的叫法翻
  （ERP 存货叫物料）；
- ``scope``：选了管多久，按这道题的记忆键定，不另起判断——``ticket`` 仅此张（明细对不上、按票记的题）；``batch`` 本次提交
  （同税号几个对方档：答案记在这张票上，同一次提交里同组沿用）；``party`` 这家对方（存货 / 仓库 / 费用科目 / 付款 / 抵进项 / 服务品口径，
  键带对方税号或名称，在这份账套里记）；``book`` 此账套（对方档对应、部门、收入科目、收款 / 退货科目）；
- ``why``：为什么问、请做什么的那一句（描述句词条键 ``choice.why.<原因>``，用户 12-17 定稿 17 句）：网页弹窗标题、CC 卡左上角、
  LINE 文案第一行都用它，各入口不另写说明（:func:`why_key`）。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

from pearnly_core.express_rules.push.book_questions import norm
from pearnly_core.express_rules.push.choices import (DETAIL, LOCATION, REFUND, REVENUE_SUBJECT, UNIT, is_document_subject,
                                                       item_norm, supplier_subject, without_blank_lines)
from pearnly_core.tax_documents.amounts import quantity

from pearnly_core.tax_documents.rules import REVIEW_OTHER_BUYER, REVIEW_TAX_INVOICE_WITHOUT_BUYER

TICKET, BATCH, PARTY, BOOK = "ticket", "batch", "party", "book"
SCOPES = (TICKET, BATCH, PARTY, BOOK)
# 只管这一张的类（同 `write_precheck.contracts.PER_DOCUMENT_KINDS`；纯规则层不反向依赖写账前置，测试守两边一致）
_PER_DOCUMENT = frozenset({"posting_kind", "detail", "cost_basis", "new_party", "new_item"})
_LINE_KINDS = ("item", "location", UNIT, "cost_basis", "account")  # 按行问的题（费用科目只有按「对方 × 品名」记的那种才是按行）


def _party(fields: Mapping[str, Any], direction: str) -> tuple:
    """对方（名称、税号、分店），同 `choices.resolve` 的取法：销项是买方，进项是卖方。"""
    side = "buyer" if direction == "sales" else "seller"
    return (fields.get(f"{side}_name") or "", fields.get(f"{side}_tax") or "", fields.get(f"{side}_branch") or "")


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _doc(fields: Mapping[str, Any], direction: str, original: str) -> Dict[str, str]:
    name, tax, _branch = _party(fields, direction)
    number = _text(fields.get("invoice_number") or fields.get("invoice_no"))
    return {"number": number, "party": _text(name), "party_tax": _text(tax), "direction": direction,
            "original": _text(original)}


def _ask(item: Mapping[str, Any], direction: str) -> str:
    kind = _text(item.get("kind"))
    if kind == "party":
        return "customer" if direction == "sales" else "supplier"
    if kind == "service_vat" and direction == "sales":
        return "service_vat_sales"  # 销项（12-18 起各入口都问）：题名不能用「服务品进项税」，网页弹窗换成「服务税口径」
    return kind


def _scope(item: Mapping[str, Any], fields: Mapping[str, Any], direction: str) -> str:
    kind, subject = _text(item.get("kind")), _text(item.get("subject"))
    if item.get("record_subject"):
        return BATCH
    if kind == DETAIL or kind in _PER_DOCUMENT or is_document_subject(subject):
        return TICKET
    if kind == "party":
        return BOOK
    name, tax, _branch = _party(fields, direction)
    party_key = supplier_subject(direction, tax, name)
    # 键带这家对方：``方向|对方``（付款 / 抵进项 / 整单科目）、``方向|对方|品名``（存货 / 仓库 / 按行科目）、
    # ``账套|方向|对方``（ERP 按公司记的服务品口径，`choices.service_vat_subject`）
    if subject == party_key or subject.startswith(party_key + "|") or subject.endswith("|" + party_key):
        return PARTY
    return BOOK


def _line(item: Mapping[str, Any], fields: Mapping[str, Any], direction: str) -> Optional[Dict[str, Any]]:
    kind, subject, label = _text(item.get("kind")), _text(item.get("subject")), _text(item.get("label"))
    if kind not in _LINE_KINDS or not label:
        return None
    name, tax, _branch = _party(fields, direction)
    if kind == "account" and not subject.startswith(supplier_subject(direction, tax, name) + "|"):
        return None  # 整单科目题（键只到对方）：label 是对方名，不是哪一行
    target = item_norm(label[:50])
    rows = [row for row in without_blank_lines(fields.get("items")) or [] if isinstance(row, Mapping)]
    hits = [index for index, row in enumerate(rows) if item_norm(_text(row.get("name"))[:50]) == target]
    if not hits:
        return None
    # 单位题说的是写着那个单位的那一行（归类键最后一段，12-30 真机：同名两行，问第二行的换算却写着第一行的数量）
    asked = next((index for index in hits if kind == UNIT and _text(rows[index].get("unit")) and subject.endswith("|" + norm(rows[index]["unit"]))), hits[0])
    row = rows[asked]
    return {"name": _text(row.get("name")), "qty": quantity(row.get("qty")),
            "price": _text(row.get("price") if row.get("price") not in (None, "") else row.get("unit_price")),
            "row": asked + 1, "same_name": len(hits)}


# 描述句（用户 12-17 定稿）：题型（对方档按方向分客户 / 供应商）+ 出题原因 → 词条键 ``choice.why.<键>``，四语在共用层术语表
_WHY_FIXED = {"payment": "payment", "vat": "vat", "service_vat": "service_vat", DETAIL: "detail", LOCATION: "location", UNIT: "unit",
              "receipt": "receipt", REFUND: "refund", "cost_basis": "cost_basis",
              "pay_method": "pay_method"}  # 部门不在这类（用户 12-17：上传前按批一个原生选择框，不加说明）


# ERP 单上的仓库 / 部门在要写的这本账套里没有同名的，问对应哪一个（12-29 D-257，题上带 ``match``）
MATCH_WHY = {LOCATION: "choice.why.warehouse_match", "department": "choice.why.department_match"}


def why_key(item: Mapping[str, Any], fields: Optional[Mapping[str, Any]], direction: str) -> str:
    """这道题的描述句词条键（为什么问 + 请做什么，一句）。出题原因按 `choices.resolve` 出题时带的标记认：对方档
    ``record_subject``（同税号几个档）/ ``similar``（名称相近，含写入时疑似重复）/ 其余（同税号的档分店对不上或记过的档已不在）；
    存货 ``expense``（进项多一个「记费用」）；ERP 的存货叫物料（``context.ask`` 为 ``erp_item``，由 ERP 改写后调本函数或
    :func:`with_why`）；科目 收入 / 按行 / 整单。认不出的回空串（各入口照旧只显示题名）。"""
    kind = _text(item.get("kind"))
    direction = "sales" if direction == "sales" else "purchase"
    if kind == "party":
        who = "customer" if direction == "sales" else "supplier"
        if item.get("missing"):
            return "choice.why.customer_missing"  # 销售票没读到客户（12-23）
        reason = "several" if item.get("record_subject") else "similar" if item.get("similar") else "branch"
        return f"choice.why.{who}_{reason}"
    if kind == "item":
        return "choice.why.item_expense" if item.get("expense") else "choice.why.item"
    if kind == "account":
        if _text(item.get("subject")) == REVENUE_SUBJECT:
            return "choice.why.account_revenue"
        return "choice.why.account_line" if _line(item, fields or {}, direction) else "choice.why.account_party"
    if kind == "service_vat" and direction == "sales":
        return "choice.why.service_vat_sales"  # 进项那句说的是赊购单（12-18 起销项各入口都问）
    if item.get("match") and kind in (LOCATION, "department"):
        return MATCH_WHY[kind]
    if kind == UNIT and item.get("existing"):
        return "choice.why.unit_existing"  # 已有物料、票面单位不是它的单位（12-22）
    if kind == "vat" and item.get("undecided") == REVIEW_TAX_INVOICE_WITHOUT_BUYER:
        return "choice.why.vat_buyer"  # 完整税票没读到买方（12-23）；票种认不出的照用小票那句
    if kind == "vat" and item.get("undecided") == REVIEW_OTHER_BUYER:
        return "choice.why.vat_other_buyer"  # 买方是别家公司（12-23，D-52）
    found = _WHY_FIXED.get(kind)
    return f"choice.why.{found}" if found else ""


def with_why(context: Mapping[str, Any], ask: str) -> Dict[str, Any]:
    """产品把「问什么」改成自己的叫法（ERP 的存货叫物料 ``erp_item``）时，描述句跟着换成同一叫法的那一句。"""
    out = {**context, "ask": ask}
    if ask == "erp_item" and str(context.get("why") or "").startswith("choice.why.item"):
        out["why"] = str(context["why"]).replace("choice.why.item", "choice.why.erp_item", 1)
    return out


def question_context(item: Mapping[str, Any], fields: Optional[Mapping[str, Any]], direction: str,
                     original: str = "") -> Dict[str, Any]:
    """一道题的上下文（见文件头）。``fields``：这张票的票面（同 `choices.resolve` 收的）；``direction``：sales / purchase。"""
    fields = fields if isinstance(fields, Mapping) else {}
    direction = "sales" if direction == "sales" else "purchase"
    item = item if isinstance(item, Mapping) else {}
    return {"doc": _doc(fields, direction, original), "line": _line(item, fields, direction),
            "ask": _ask(item, direction), "scope": _scope(item, fields, direction), "why": why_key(item, fields, direction)}


def with_context(needed: Iterable[Mapping[str, Any]], fields: Optional[Mapping[str, Any]], direction: str,
                 original: str = "") -> List[Dict[str, Any]]:
    """给每道题挂上 ``context``（不改传入的题，回新的一份）。"""
    return [{**item, "context": question_context(item, fields, direction, original)}
            for item in needed or () if isinstance(item, Mapping)]


def _price(value) -> str:
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)


def detail(context: Optional[Mapping[str, Any]], kind: str, say) -> str:
    """题下那一行（各入口同一句，提问重做 12-16）：对方名（对方档题本身就是对方，不写）· 这一行「数量 × 单价」· 管多久。
    ``say``：按本轮语言翻词条的函数（`frappe._` / LINE 的 backend）。没有上下文回空串。"""
    if not isinstance(context, Mapping):
        return ""
    doc = context.get("doc") if isinstance(context.get("doc"), Mapping) else {}
    line = context.get("line") if isinstance(context.get("line"), Mapping) else {}
    parts = [] if kind == "party" else [_text(doc.get("party"))]
    if line.get("qty") and line.get("price"):
        parts.append(f"{_text(line['qty'])} × {_price(line['price'])}")
    scope = context.get("scope")
    if scope == PARTY:
        parts.append(say("choice.scope.customer" if doc.get("direction") == "sales" else "choice.scope.supplier"))
    elif scope in (TICKET, BATCH, BOOK):
        parts.append(say(f"choice.scope.{scope}"))
    return " · ".join(part for part in parts if part)


def prompt(context: Optional[Mapping[str, Any]], say) -> str:
    """描述句（用户 12-17）：``context.why`` 按本轮语言翻出来；没有回空串。``say`` 同 :func:`detail`。"""
    key = _text((context or {}).get("why")) if isinstance(context, Mapping) else ""
    if not key:
        return ""
    text = _text(say(key))
    return "" if text == key else text  # 词条缺了不把键名露给人


__all__ = ["BATCH", "BOOK", "PARTY", "SCOPES", "TICKET", "detail", "prompt", "question_context", "why_key", "with_context",
           "with_why"]
