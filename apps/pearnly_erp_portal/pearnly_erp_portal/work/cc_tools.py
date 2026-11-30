"""ERP 版 CC 的任务看板只读工具（评估 docs/work/2026-11-30-cc-erp-parity-docs.md P4）：看一块看板的列表与卡片要点（``erp_work_board``）、按关键词找卡片
（``erp_work_search``），工具模板同 Cowork ``cowork_work_board / cowork_work_search``；只转调看板页同一组接口（`work.api.board / search`，能看哪块板由看板服务按成员判）。建卡、改卡、移动、评论一律走「任务管理」引导卡
（`work.cc_guide`，共用层 `pearnly_core.assistant.work_guide`），这里不写。
"""
import json

import frappe

CARDS_SHOWN = 100
REFUSED = (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _refused(error) -> str:
    frappe.clear_messages()
    return _json({"error": str(error)[:300]})


def board(tool_input) -> str:
    """一块看板（不给就是默认看板）：各列表与卡片要点（标题、列表、到期、完成），最多 100 张；``mine`` 只留分派给本人的（同 Cowork
    ``cowork_work_board``）。"""
    from pearnly_erp_portal.work import api

    try:
        data = api.board(str(tool_input.get("board") or "") or None)
    except REFUSED as error:
        return _refused(error)
    lists = {row.get("name"): row.get("title") for row in data.get("lists") or ()}
    cards = [card for card in data.get("cards") or () if not card.get("is_template") and not card.get("archived")]
    if tool_input.get("mine"):
        cards = [card for card in cards if frappe.session.user in (card.get("assignees") or ())]
    return _json({"board": (data.get("board") or {}).get("title") or "",
                  "boards": [{"id": row.get("name"), "title": row.get("title")} for row in data.get("boards") or ()],
                  "lists": [{"id": row.get("name"), "title": row.get("title")} for row in data.get("lists") or ()],
                  "cards_total": len(cards),
                  "cards": [{"id": card.get("name"), "title": card.get("title"), "list": lists.get(card.get("board_list")),
                             "due": card.get("due_date"), "done": bool(card.get("completed"))} for card in cards[:CARDS_SHOWN]]})


def search(tool_input) -> str:
    """按关键词找卡片（看板页筛选区同一个 `search`：标题、说明、评论、清单项、字段值，至少 2 个字；同 Cowork ``cowork_work_search``）。"""
    from pearnly_erp_portal.work import api

    try:
        return _json({"cards": api.search(str(tool_input.get("keyword") or ""), tool_input.get("board") or None)})
    except REFUSED as error:
        return _refused(error)


TOOLS = [
    {"name": "erp_work_board", "label": "Viewed a task board",
     "description": "One task board the user can see (the default board when board is left out): the boards to choose from, "
                    "its lists and its cards with title, list, due date and whether done (up to 100). mine true keeps only "
                    "cards assigned to the user. Read only: to add, change, move, complete or comment on a card, open the task "
                    "management card with pearnly_guide.",
     "input_schema": {"type": "object", "properties": {"board": {"type": "string"}, "mine": {"type": "boolean"}}, "required": []},
     "handler": "pearnly_erp_portal.work.cc_tools.board"},
    {"name": "erp_work_search", "label": "Searched tasks",
     "description": "Search task cards by keyword (title, description, comments, checklist items, field values; at least 2 characters). Read only.",
     "input_schema": {"type": "object", "properties": {"keyword": {"type": "string"}, "board": {"type": "string"}}, "required": ["keyword"]},
     "handler": "pearnly_erp_portal.work.cc_tools.search"},
]

STEP_NAMES = {"erp_work_board": "Viewing a task board", "erp_work_search": "Searching tasks"}
