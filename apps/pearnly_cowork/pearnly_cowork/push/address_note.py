"""写成了、新建的对方档地址没写全的票：录入列表、详情与 LINE 结果带上那句说明（只读，12-22；规则见 `express_rules.push.address_cut`）。"""
import json

import frappe
from frappe import _

from pearnly_core.express_rules.push import address_cut

RECORD = "Cowork Push Record"


def many(names) -> dict:
    """``{推送记录名: 给人看的那句}``，只含有没写全的；一次查完，只读回执里带这一键的（绝大多数没有）。"""
    names = sorted({str(name) for name in names or () if name})
    if not names:
        return {}
    rows = frappe.get_all(RECORD, filters={"name": ["in", names], "status": "success",
                                           "response_json": ["like", f'%"{address_cut.META}"%']},
                          fields=["name", "response_json"], limit_page_length=len(names))
    found = {row["name"]: address_cut.text(rows_of(row["response_json"]), _) for row in rows}
    return {name: text for name, text in found.items() if text}


def rows_of(response) -> list:
    """一条推送记录存的回执（JSON 文本或已解开的）→ ``[{code, rest}]``。"""
    try:
        response = json.loads(response or "{}") if isinstance(response, str) else response
    except ValueError:
        return []
    return address_cut.of(response.get("meta")) if isinstance(response, dict) else []


def mark(rows):
    """票的行（录入列表的一页、详情的一张）：有没写全的多带只读的 ``push_note``；别的行不带，票上存的都不动。"""
    done = [row for row in rows or () if row.get("last_push_status") == "success" and row.get("last_push_record")]
    notes = many([row.get("last_push_record") for row in done]) if done else {}
    for row in done:
        if row.get("last_push_record") in notes:
            row["push_note"] = notes[row["last_push_record"]]
    return rows
