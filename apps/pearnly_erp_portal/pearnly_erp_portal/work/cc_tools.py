"""ERP 版 CC 的任务看板只读工具（评估 docs/work/2026-11-30-cc-erp-parity-docs.md P4）：看一块看板的列表与卡片要点、按关键词找卡片，
只转调看板页同一组接口（`work.api.board / search`，能看哪块板由看板服务按成员判）。建卡、改卡、移动、评论一律走「任务管理」引导卡
（`work.cc_guide`，共用层 `pearnly_core.assistant.work_guide`），这里不写。
"""
import json

import frappe

CARDS_SHOWN = 100


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def board(tool_input) -> str:
    """一块看板（不给就是默认看板）：各列表与卡片要点（标题、列表、到期、完成），最多 100 张；给了 keyword 只列搜到的
    （看板页筛选区同一个 `search`：标题、说明、评论、清单项、字段值，至少 2 个字）。"""
    from pearnly_erp_portal.work import api

    chosen = str(tool_input.get("board") or "") or None
    try:
        data = api.board(chosen)
        keyword = str(tool_input.get("keyword") or "").strip()
        found = set(api.search(keyword, (data.get("board") or {}).get("name") or chosen)) if keyword else None
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
        frappe.clear_messages()
        return _json({"error": str(error)[:300]})
    lists = {row.get("name"): row.get("title") for row in data.get("lists") or ()}
    cards = [card for card in data.get("cards") or () if not card.get("is_template") and not card.get("archived")
             and (found is None or card.get("name") in found)]
    return _json({"board": (data.get("board") or {}).get("title") or "",
                  "boards": [{"id": row.get("name"), "title": row.get("title")} for row in data.get("boards") or ()],
                  "lists": [{"id": row.get("name"), "title": row.get("title")} for row in data.get("lists") or ()],
                  "cards_total": len(cards),
                  "cards": [{"id": card.get("name"), "title": card.get("title"), "list": lists.get(card.get("board_list")),
                             "due": card.get("due_date"), "done": bool(card.get("completed"))} for card in cards[:CARDS_SHOWN]]})


TOOLS = [
    {"name": "erp_work_board", "label": "Viewed a task board",
     "description": "One task board the user can see (the default board when board is left out): the boards to choose from, "
                    "its lists and its cards with title, list, due date and whether done (up to 100). keyword (at least 2 "
                    "characters) keeps only cards whose title, description, comments, checklist items or field values match. "
                    "Read only: to add, change, move, complete or comment on a card, open the task management card with "
                    "pearnly_guide.",
     "input_schema": {"type": "object", "properties": {"board": {"type": "string"}, "keyword": {"type": "string"}}},
     "handler": "pearnly_erp_portal.work.cc_tools.board"},
]

STEP_NAMES = {"erp_work_board": "Viewing a task board"}
