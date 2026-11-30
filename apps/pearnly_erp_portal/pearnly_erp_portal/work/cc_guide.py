"""ERP 版 CC 的引导声明：任务管理（看板，评估 docs/work/2026-11-30-cc-erp-parity-docs.md P4）。ADR-009：产品自己声明；``GUIDES`` 是纯字面量，
闸门按源码读。产品函数是共用层 `pearnly_core.assistant.work_guide`（Cowork 看板引导同一份），这里只绑 ERP 的看板包
`pearnly_erp_portal.work` 与 ``erp.work.*`` 词条；只转调看板页同一组接口（`work.api`），权限由看板服务判（菜单 ``allowed`` 同看板页
`work.access.allowed`，能力码 tasks.use）。看板不按公司隔开、不写账本，三种账本的公司都给；只直写（代录不做看板，11-14）。
"""
from __future__ import annotations

from pearnly_core.assistant.work_guide import WorkGuide

_GUIDE = WorkGuide("pearnly_erp_portal.work", "erp")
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
     "allowed": "pearnly_erp_portal.work.cc_guide.allowed",
     "opening_key": "guide.open.work", "source": "form", "writes": True,
     "steps": [
         {"key": "action", "input": "choice", "rule": "always", "options": "pearnly_erp_portal.work.cc_guide.action_options"},
         {"key": "board", "input": "choice", "rule": "auto", "after": ["action"],
          "options": "pearnly_erp_portal.work.cc_guide.board_options", "default": "pearnly_erp_portal.work.cc_guide.board_default"},
         {"key": "list", "input": "choice", "rule": "always", "after": ["board"], "when": {"key": "action", "in": ["create", "move"]},
          "options": "pearnly_erp_portal.work.cc_guide.list_options"},
         {"key": "card", "input": "choice", "rule": "always", "search": True, "after": ["board"],
          "when": {"key": "action", "in": ["update", "move", "done", "comment", "members", "labels", "checklist", "attach"]},
          "options": "pearnly_erp_portal.work.cc_guide.card_options"},
         {"key": "title", "input": "text", "rule": "always", "after": ["list"], "when": {"key": "action", "value": "create"}},
         {"key": "rename", "input": "text", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "default": "pearnly_erp_portal.work.cc_guide.rename_default"},
         {"key": "description", "input": "text", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "default": "pearnly_erp_portal.work.cc_guide.description_default"},
         {"key": "start_date", "input": "date", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "default": "pearnly_erp_portal.work.cc_guide.start_default"},
         {"key": "due_date", "input": "date", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "default": "pearnly_erp_portal.work.cc_guide.due_default"},
         {"key": "due_time", "input": "time", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "default": "pearnly_erp_portal.work.cc_guide.time_default"},
         {"key": "reminder", "input": "choice", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "options": "pearnly_erp_portal.work.cc_guide.reminder_options",
          "default": "pearnly_erp_portal.work.cc_guide.reminder_default"},
         {"key": "recurrence", "input": "choice", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "update"}, "options": "pearnly_erp_portal.work.cc_guide.recurrence_options",
          "default": "pearnly_erp_portal.work.cc_guide.recurrence_default"},
         {"key": "assignees", "input": "multi", "rule": "always", "search": True, "after": ["card"],
          "when": {"key": "action", "value": "members"}, "options": "pearnly_erp_portal.work.cc_guide.member_options",
          "default": "pearnly_erp_portal.work.cc_guide.assignees_default"},
         {"key": "label_ids", "input": "multi", "rule": "always", "after": ["card"], "when": {"key": "action", "value": "labels"},
          "options": "pearnly_erp_portal.work.cc_guide.label_options", "default": "pearnly_erp_portal.work.cc_guide.labels_default"},
         {"key": "checked", "input": "multi", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "checklist"}, "options": "pearnly_erp_portal.work.cc_guide.item_options",
          "default": "pearnly_erp_portal.work.cc_guide.checked_default"},
         {"key": "new_item", "input": "text", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "checklist"}},
         {"key": "new_group", "input": "text", "rule": "always", "required": False, "after": ["card"],
          "when": {"key": "action", "value": "checklist"}},
         {"key": "files", "input": "file", "rule": "always", "after": ["card"], "when": {"key": "action", "value": "attach"},
          "check": "pearnly_erp_portal.work.cc_guide.files_check"},
         {"key": "content", "input": "text", "rule": "always", "after": ["action"], "when": {"key": "action", "value": "comment"}},
     ],
     "draft": "pearnly_erp_portal.work.cc_guide.draft", "review": "pearnly_erp_portal.work.cc_guide.review",
     "confirm": "pearnly_erp_portal.work.cc_guide.confirm", "result": "pearnly_core.assistant.guide.form_result.result",
     "tool": "erp_work_board"},
]
