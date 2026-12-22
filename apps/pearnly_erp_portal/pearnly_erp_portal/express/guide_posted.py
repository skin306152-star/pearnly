"""待处理里收银日汇总、出入库、盘点的引导（``cc_guides`` 的 ``posted``，声明 ``handed``）：用户 12-22「待处理都在对话里答」。

这三类是已提交 / 已过账的单，停在要人选的一项上；原来点了只能去单据页。现在同采购 / 销售：判定卡出题、记答案全走写账前置判定
（`express.precheck` 认 ``D:`` / ``T:`` / ``C:``），这里只有复核、确定、结果三个函数，都转调已有的，不另写规则：

- 复核：单号、日期、合计、明细，只看不改（要改去单据页）。成本不列（按岗位看不看得到成本，网页各页自己管）。
- 确定：对话推送同一条（`guide_documents.push_document` → `cc_tools._push_one`：写入计划的门、本对话账套、结果不明不再推）。
- 结果：同采购 / 销售的结果行（`guide_documents.outcome_row`）。

**编号**：写账判定的出入库单是 ``T:``，对话推送工具的是 ``M:``（:func:`_target` 换算；写入计划两个都认，`push.PLAN_PREFIXES`）。
"""
from __future__ import annotations

import frappe

from pearnly_core.write_precheck import review as card
from pearnly_erp_portal.express import contracts, guide_documents, pending

DOCTYPES = {prefix: doctype for prefix, doctype in pending.PRECHECK_PREFIXES.items()
            if pending.GUIDED[doctype][0] == pending.POSTED}
# 明细从哪来：``(表, 上级栏, 条件, 品名栏, 数量栏)``；盘点只列有差异的（写进账本的就是它们）。日汇总不列明细（一天的小票合起来的）
LINES = {pending.STOCK: ("ERP Stock Entry Line", "parent", {}, "product", "qty"),
         pending.COUNT: ("ERP Stock Count Item", "count", {"difference": ["!=", 0]}, "product_name", "difference")}


def _target(ctx, doc_id):
    """``D:`` / ``T:`` / ``C:`` 的一张 → ``(`cc_tools.KINDS` 的一种, 单据名)``；不是本人能写的、不是这家公司的、别的编号回 None
    （同写账判定 `precheck.resolve_target`）。"""
    from pearnly_erp_portal.express import cc_tools, precheck

    if str(doc_id or "").partition(":")[0] not in DOCTYPES:
        return None
    found = precheck.resolve_target(str(ctx.get("company") or ""), doc_id)
    return (cc_tools.BY_DOCTYPE[found[0]], found[1]) if found else None


def _lines(doctype, name) -> list:
    if doctype not in LINES:
        return []
    table, parent, extra, label, qty = LINES[doctype]
    rows = frappe.get_all(table, filters={parent: name, **extra}, fields=[label, qty], order_by="idx asc, name asc",  # bounded: 一张单的明细
                          limit_page_length=0)
    titles = {}
    if label == "product":
        products = list({row[label] for row in rows if row[label]})
        titles = dict(frappe.get_all("ERP Product", filters={"name": ["in", products]}, fields=["name", "product_name"],
                                     as_list=True, limit_page_length=len(products))) if products else {}
    return [{"description": (titles.get(row[label]) if label == "product" else row[label]) or "", "qty": row[qty]} for row in rows]


def _review(doc_id, doctype, name) -> dict:
    kind = pending.KINDS[doctype]
    fields = ["modified", kind.date, kind.number, *([kind.total, "vat_amount"] if kind.total else [])]
    row = frappe.db.get_value(doctype, name, fields, as_dict=True) or {}
    face = card.face({"doc_no": row.get(kind.number) or name, "date": str(row.get(kind.date) or "")[:10],
                      **({"total": contracts.money(row.get(kind.total) or 0), "vat": contracts.money(row.get("vat_amount") or 0)}
                         if kind.total else {}),
                      "lines": _lines(doctype, name)})
    marks = card.check(face)
    return {"doc_id": doc_id, "version": str(row.get("modified") or ""), "face": face, "marks": marks["marks"],
            "cells": marks["cells"], "blocking": marks["blocking"], "editable": []}


def review(ctx, doc_ids) -> dict:
    rows = []
    for doc_id in guide_documents._ids(doc_ids):
        found = _target(ctx, doc_id)  # loop-query: 一次引导最多 DOCS_MAX 张，逐张按写账判定同一判据核
        if found:
            rows.append(_review(doc_id, found[0].doctype, found[1]))  # loop-query: 同上，逐张读票面
    return {"rows": rows}


def confirm(ctx, doc_ids, consent) -> dict:
    """直写：逐张走对话推送同一条（带上这段对话：写进本对话账套、过写入计划的门）。``consent`` 由引擎存档。"""
    from pearnly_erp_portal.express import conversation

    docs = []
    with guide_documents._conversation(ctx), conversation.for_session(str(ctx.get("session") or "")):
        for doc_id in guide_documents._ids(doc_ids):
            found = _target(ctx, doc_id)  # loop-query: 一次引导最多 DOCS_MAX 张
            if found is None:
                docs.append({"doc_id": doc_id, "status": guide_documents.HELD, "reason": "not_permitted"})
                continue
            kind, name = found
            docs.append(guide_documents.push_document(ctx, doc_id, f"{kind.prefix}:{name}"))  # loop-query: 逐张推，最多 DOCS_MAX 张
    return {"status": "done", "docs": docs}


def result(ctx, doc_ids) -> dict:
    """每张一行：同采购 / 销售的结果行；还有在写的回 ``wait``（页面过一会儿再取）。"""
    rows, wait = [], False
    for doc_id in guide_documents._ids(doc_ids):
        found = _target(ctx, doc_id)  # loop-query: 一次引导最多 DOCS_MAX 张
        if found is None:
            rows.append({"doc_id": doc_id, "status": guide_documents.FAILED, "reason": "not_permitted"})
            continue
        kind, name = found
        now = frappe.db.get_value(kind.doctype, name, ["ledger_state", pending.KINDS[kind.doctype].number], as_dict=True) or {}  # loop-query: 逐张读单号与状态
        if now.get("ledger_state"):
            row, waits = guide_documents.outcome_row(doc_id, kind, name)  # loop-query: 逐张判写账状态
            wait = wait or waits
        else:
            # 答完重新准备后没有要写的（一天全退、盘点轧差为 0，`push._send` 的 nothing_to_write 清空状态）：已跳过，不是失败
            row = {"doc_id": doc_id, "status": guide_documents.HELD}
        rows.append({**row, "document": name, "doc_no": str(now.get(pending.KINDS[kind.doctype].number) or name)})
    return {"rows": rows, "wait": wait}


__all__ = ["DOCTYPES", "confirm", "result", "review"]
