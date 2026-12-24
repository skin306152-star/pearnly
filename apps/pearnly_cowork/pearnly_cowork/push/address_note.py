"""写成了、有内容没能原样写进 Express 的票（票号缩过、新建的对方档地址没写全）：录入列表、详情与 LINE 结果带上那句说明（只读，12-22、12-24；
规则见 `express_rules.push.written_notes`）。"""
import json

import frappe
from frappe import _

from pearnly_core.express_rules.push import written_notes

RECORD = "Cowork Push Record"


def many(names) -> dict:
    """``{推送记录名: 给人看的那句}``，只含有说明的；一次查完，只读回执里带这两键的（绝大多数没有）。"""
    names = sorted({str(name) for name in names or () if name})
    if not names:
        return {}
    rows = frappe.get_all(RECORD, filters={"name": ["in", names], "status": "success"},
                          or_filters=[["response_json", "like", f'%"{key}"%'] for key in written_notes.METAS],
                          fields=["name", "response_json"], limit_page_length=len(names))
    found = {row["name"]: written_notes.text(meta_of(row["response_json"]), _) for row in rows}
    return {name: text for name, text in found.items() if text}


def meta_of(response) -> dict:
    """一条推送记录存的回执（JSON 文本或已解开的）里的 ``meta``；解不开的回空。"""
    try:
        response = json.loads(response or "{}") if isinstance(response, str) else response
    except ValueError:
        return {}
    meta = response.get("meta") if isinstance(response, dict) else None
    return meta if isinstance(meta, dict) else {}


def mark(rows):
    """票的行（录入列表的一页、详情的一张）：有说明的多带只读的 ``push_note``；别的行不带，票上存的都不动。"""
    done = [row for row in rows or () if row.get("last_push_status") == "success" and row.get("last_push_record")]
    notes = many([row.get("last_push_record") for row in done]) if done else {}
    for row in done:
        if row.get("last_push_record") in notes:
            row["push_note"] = notes[row["last_push_record"]]
    return rows
