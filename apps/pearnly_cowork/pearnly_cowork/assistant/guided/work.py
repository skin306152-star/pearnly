"""Cowork 任务看板的引导式（CC 对话里点「任务看板」，总表 CW-D-WK；评估 docs/work/2026-11-16-cc-guided-settings-评估.md）。

``GUIDES`` 是纯字面量（闸门按源码读）。产品函数 11-30 抽到共用层 `pearnly_core.assistant.work_guide`（ERP 看板同一份，评估
docs/work/2026-11-30-cc-erp-parity-docs.md P4），这里只绑 Cowork 的看板包 `pearnly_cowork.work` 与 ``cowork.work.*`` 词条，行为不变。
只转调看板页同一组接口（`work.api`），CC 工具 ``cowork_work_*`` 也是这一组。看板不按公司隔开（用户 11-16）。
"""
from __future__ import annotations

from pearnly_core.assistant.work_guide import WorkGuide

_GUIDE = WorkGuide("pearnly_cowork.work", "cowork")
allowed = _GUIDE.allowed
action_options = _GUIDE.action_options
board_options = _GUIDE.board_options
board_default = _GUIDE.board_default
list_options = _GUIDE.list_options
card_options = _GUIDE.card_options
rename_default = _GUIDE.rename_default
description_default = _GUIDE.description_default
start_default = _GUIDE.start_default
due_default = _GUIDE.due_default
time_default = _GUIDE.time_default
reminder_options = _GUIDE.reminder_options
reminder_default = _GUIDE.reminder_default
recurrence_options = _GUIDE.recurrence_options
recurrence_default = _GUIDE.recurrence_default
member_options = _GUIDE.member_options
assignees_default = _GUIDE.assignees_default
label_options = _GUIDE.label_options
labels_default = _GUIDE.labels_default
item_options = _GUIDE.item_options
checked_default = _GUIDE.checked_default
files_check = _GUIDE.files_check
draft = _GUIDE.draft
review = _GUIDE.review
confirm = _GUIDE.confirm


GUIDES = [
    {"id": "work", "label_key": "guide.business.work", "icon": "kanban", "order": 90,
     "modes": ["chat"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_cowork.assistant.guided.work.allowed",
     "opening_key": "guide.open.work", "source": "form", "writes": True,
     "steps": [
         {"key": "action", "input": "choice", "rule": "always", "options": "pearnly_cowork.assistant.guided.work.action_options"},
         {"key": "board", "input": "choice", "rule": "auto", "after": ["action"],
          "options": "pearnly_cowork.assistant.guided.work.board_options", "default": "pearnly_cowork.assistant.guided.work.board_default"},
         {"key": "list", "input": "choice", "rule": "always", "after": ["board"], "when": {"key": "action", "in": ["create", "move"]},
          "options": "pearnly_cowork.assistant.guided.work.list_options"},
         {"key": "card", "input": "choice", "rule": "always", "search": True, "after": ["board"],
          "when": {"key": "action", "in": ["update", "move", "done", "comment", "members", "labels", "checklist", "attach"]},
          "options": "pearnly_cowork.assistant.guided.work.card_options"},
         {"key": "title", "input": "text", "rule": "always", "after": ["list"], "when": {"key": "action", "value": "create"}},
         {"key": "rename", "input": "text", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "default": "pearnly_cowork.assistant.guided.work.rename_default"},
         {"key": "description", "input": "text", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "default": "pearnly_cowork.assistant.guided.work.description_default"},
         {"key": "start_date", "input": "date", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "default": "pearnly_cowork.assistant.guided.work.start_default"},
         {"key": "due_date", "input": "date", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "default": "pearnly_cowork.assistant.guided.work.due_default"},
         {"key": "due_time", "input": "time", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "default": "pearnly_cowork.assistant.guided.work.time_default"},
         {"key": "reminder", "input": "choice", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "options": "pearnly_cowork.assistant.guided.work.reminder_options",
          "default": "pearnly_cowork.assistant.guided.work.reminder_default"},
         {"key": "recurrence", "input": "choice", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "options": "pearnly_cowork.assistant.guided.work.recurrence_options",
          "default": "pearnly_cowork.assistant.guided.work.recurrence_default"},
         {"key": "assignees", "input": "multi", "rule": "always", "search": True, "after": ["card"],
          "when": {"key": "action", "value": "members"}, "options": "pearnly_cowork.assistant.guided.work.member_options",
          "default": "pearnly_cowork.assistant.guided.work.assignees_default"},
         {"key": "label_ids", "input": "multi", "rule": "always", "after": ["card"], "when": {"key": "action", "value": "labels"},
          "options": "pearnly_cowork.assistant.guided.work.label_options", "default": "pearnly_cowork.assistant.guided.work.labels_default"},
         {"key": "checked", "input": "multi", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "checklist"}, "options": "pearnly_cowork.assistant.guided.work.item_options",
          "default": "pearnly_cowork.assistant.guided.work.checked_default"},
         {"key": "new_item", "input": "text", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "checklist"}},
         {"key": "new_group", "input": "text", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "checklist"}},
         {"key": "files", "input": "file", "rule": "always", "after": ["card"], "when": {"key": "action", "value": "attach"},
          "check": "pearnly_cowork.assistant.guided.work.files_check"},
         {"key": "content", "input": "text", "rule": "always", "after": ["action"], "when": {"key": "action", "value": "comment"}},
     ],
     "draft": "pearnly_cowork.assistant.guided.work.draft", "review": "pearnly_cowork.assistant.guided.work.review",
     "confirm": "pearnly_cowork.assistant.guided.work.confirm", "result": "pearnly_core.assistant.guide.form_result.result",
     "tool": "cowork_work_update_card"},
]
