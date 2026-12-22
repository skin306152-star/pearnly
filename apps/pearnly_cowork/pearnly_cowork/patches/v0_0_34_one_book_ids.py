"""同一本账合成一本（12-23，评估 ``docs/work/2026-12-23-cowork-one-book.md``）：账套编号从按（连接，账套键）算换成按登记的文件号算
（`companies.identity.book_id`；11-12 起该是这样，读目录时漏了文件号，存下的一直是前一种）。把存着的编号换成同一本现在的编号：
对话选定的账套、写入计划记的账套、引导记录的账套，与还开着的引导里「账套」那一题的答案。

对照表按各条 Express 连接此刻的账套目录算（与 `connections.service.account_set_facts` 读的是同一版，换出来的就是选择器列的那个编号）：
旧 = 不带文件号的编号，和 11-12 以前的「连接|键」。目录里没有文件号的、对照表里没有的原样不动（以后电脑报了文件号，读时由
`companies.provider.is_book` 认）。不改最后修改时间。重跑无副作用：换过的值不在对照表的旧编号里。
"""
import json

import frappe

from pearnly_cowork.companies import identity, provider
from pearnly_cowork.connections import model, state

GUIDE = "Pearnly Assistant Guide Run"
OPEN = ("asking", "reviewing")  # 同 `pearnly_core.assistant.guide.run.OPEN`；已结束的引导不再按答案做事
FIELDS = (("Pearnly Assistant Session", "project_ledger"), ("Pearnly Assistant Write Plan", "ledger"), (GUIDE, "ledger"))
ANSWERS = ("answers", "reopened")


def renamed() -> dict:
    """``{旧编号: 现在的编号}``：各条 Express 连接此刻目录里带文件号的账套。"""
    out = {}
    _kind, _key, head_key = state.scope(None)
    for row in frappe.get_all(state.CONNECTION, filters={"adapter": "express"}, fields=["name", "projection_heads"],  # bounded: 本租户的连接（每台电脑一条）
                              limit_page_length=0):
        head = (model.parse(row.projection_heads or "{}") or {}).get(head_key) or {}
        body = frappe.db.get_value(state.SNAPSHOT, head["snapshot_id"], "body") if head.get("snapshot_id") else None  # loop-query: 每条连接一份目录
        for item in (model.parse(body or "{}") or {}).get("account_sets") or []:
            book = identity.book("express", row.name, item)
            before = identity.book_id(row.name, book["key"])
            if book["key"] and book["identity"] != before:
                out[before] = out[provider.ledger_id(row.name, book["key"])] = book["identity"]
    return out


def _swapped(value, names):
    """一份答案里等于旧编号的字换成现在的编号，其余原样。"""
    if isinstance(value, str):
        return names.get(value, value)
    if isinstance(value, list):
        return [_swapped(item, names) for item in value]
    if isinstance(value, dict):
        return {key: _swapped(item, names) for key, item in value.items()}
    return value


def execute():
    names = renamed()
    if not names:
        return
    for doctype, field in FIELDS:
        for old in frappe.get_all(doctype, filters={field: ["is", "set"]}, pluck=field, distinct=True, order_by=field, limit_page_length=0):
            if old in names:
                frappe.db.set_value(doctype, {field: old}, field, names[old], update_modified=False)  # loop-query: 每个旧编号一次，按值整批改
    for row in frappe.get_all(GUIDE, filters={"status": ["in", OPEN]}, fields=["name", *ANSWERS], limit_page_length=0):
        changed = {}
        for field in ANSWERS:
            try:
                value = json.loads(row.get(field) or "null")
            except ValueError:
                continue
            swapped = _swapped(value, names)
            if swapped != value:
                changed[field] = json.dumps(swapped, ensure_ascii=False)
        if changed:
            frappe.db.set_value(GUIDE, row.name, changed, update_modified=False)  # loop-query: 只有答案里带账套的开着的引导
