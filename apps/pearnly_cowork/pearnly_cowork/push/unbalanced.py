"""写入时段内 Express 有别人的单存成借贷不平（CC 桌面版写完核对写入时段内新存的凭证，随回执 ``notes.express_unbalanced`` 带回，
`common.sanitize_push_meta` 留作推送记录回执的 ``meta.express_unbalanced``）：Cowork 所有展示写入结果的地方照实说同一句
（`direct_push.unbalanced_note`）。只读推送记录的回执，不改推送本身。"""
from __future__ import annotations

import json

import frappe

from pearnly_core.assistant import direct_push
from pearnly_core.express_rules.push.common import unbalanced_vouchers

RECORD = "Cowork Push Record"
NAMES_MAX = 200  # 一页票 / 一次引导结果最多查几条推送记录


def note_of(response) -> str:
    """推送记录的回执（``response_json`` 已解析或原文）→ 那一句；没有回空。"""
    if isinstance(response, str):
        try:
            response = json.loads(response or "{}")
        except ValueError:
            return ""
    meta = response.get("meta") if isinstance(response, dict) else None
    return direct_push.unbalanced_note(unbalanced_vouchers(meta))


def notes(records) -> dict:
    """这几条推送成功的记录各自那一句（一次查完）：``{记录名: 那一句}``，没有的不回。"""
    names = list(dict.fromkeys(str(name) for name in records or () if name))[:NAMES_MAX]
    if not names:
        return {}
    rows = frappe.get_all(RECORD, filters={"name": ["in", names], "status": "success"}, fields=["name", "response_json"],
                          limit_page_length=len(names))
    found = {row.name: note_of(row.response_json) for row in rows}
    return {name: text for name, text in found.items() if text}


def mark(rows):
    """票的行（录入列表的一页、详情的一张，`history.push_state.marked` 的钩子）：推送成功、回执带借贷不平的多带只读的
    ``push_unbalanced``（那一句，网页复核页的提示条用）。"""
    done = [row for row in rows or () if row.get("last_push_status") == "success" and row.get("last_push_record")]
    found = notes([row.get("last_push_record") for row in done]) if done else {}
    for row in done:
        if found.get(row.get("last_push_record")):
            row["push_unbalanced"] = found[row["last_push_record"]]
    return rows
