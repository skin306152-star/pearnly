"""任务看板的引导式产品函数（多产品共用：Cowork 与 ERP 的看板是同一套，评估 docs/work/2026-11-30-cc-erp-parity-docs.md P4；
11-16 起在 Cowork `assistant.guided.work`，11-30 原样抽到这里）。

产品各自声明（ADR-009：``GUIDES`` 纯字面量留在产品 App，点路径指向产品模块上绑好的函数），这里只放函数：
``WorkGuide(package, prefix)`` 绑定产品的看板包（``<package>.api / access / service``，两产品的看板页同一组接口）与术语表前缀
（``<prefix>.work.*``，两产品各有一份同义词条）。共用层不导入任何产品包：包名由产品模块传进来，用时才按名字取。

做什么（建卡 / 改卡 / 移动 / 完成或取消完成 / 评论 / 负责人 / 标签 / 清单 / 附件）→ 看板（默认看板预先定下，可改）→ 列表（建卡、移动时）
→ 卡片（服务端搜索）→ 各字段（改卡：标题、说明、开始、到期日与时间、提醒、重复，都可选，推荐现值）/ 评论正文 → 复核 → 确定。
只转调看板页同一组接口（``boards_list / board_lists / board / card / create / update / move / toggle_done / comment``；附件
``service.attach``，看板页上传同一个）。看板不按公司隔开（用户 11-16）；能看哪块板、能不能改由看板服务按看板成员判（同看板页）。
改卡带上复核时卡片的 ``modified``：别处改过就不覆盖，退回卡片那一步。
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib
import json

import frappe
from frappe import _
from pearnly_core.assistant.guide import reasons

CREATE, UPDATE, MOVE, DONE, COMMENT = "create", "update", "move", "done", "comment"
MEMBERS, LABELS_ACTION, CHECKLIST, ATTACH = "members", "labels", "checklist", "attach"
EDITS = (UPDATE, MEMBERS, LABELS_ACTION, CHECKLIST)   # 走 ``update``、要带 modified 的
FIELDS = ("rename", "description", "start_date", "due_date", "due_time", "reminder", "recurrence")   # rename = 改卡的标题
REMINDERS = ("none", "at_due", "5m", "10m", "15m", "1h", "2h", "1d", "2d")
REPEATS = ("never", "daily", "weekly", "monthly", "yearly")
DRAFT_SEP = "@"


def _answer(ctx, key, default=""):
    return (ctx.get("answers") or {}).get(key) or default


def _only(rows, codes):
    wanted = {str(code) for code in codes}
    return {"options": [row for row in rows if row["code"] in wanted], "more": False}


def _page(rows, txt="", start=0, page_length=20):
    from pearnly_core.desk import text_search

    rows = text_search.pick(rows, txt, lambda row: (f"{row['name']} {row.get('note') or ''}",))
    start, size = max(0, int(start or 0)), max(1, int(page_length or 20))
    return {"options": rows[start:start + size], "more": len(rows) > start + size}


def _fixed(labels, codes):
    rows = [{"code": code, "name": _(label)} for code, label in labels]
    return _only(rows, codes) if codes is not None else {"options": rows, "more": False}


def _checklists(card, values):
    """改后的清单：照现有的清单与项，勾选的标完成、没勾的标未完成（答了「完成的项」才动勾选），再把新的一项加到新清单或第一个清单。"""
    groups = [{"title": group.get("title") or "", "items": [dict(item) for item in group.get("items") or ()]}
              for group in card.get("checklists") or ()]
    if "checked" in values:
        done = set(values["checked"])
        for g, group in enumerate(groups):
            for i, item in enumerate(group["items"]):
                item["done"] = 1 if f"{g}:{i}" in done else 0
    item = str(values.get("new_item") or "").strip()
    if values.get("new_group") or (item and not groups):
        groups.append({"title": str(values.get("new_group") or "").strip(), "items": []})
        target = groups[-1]
    else:
        target = groups[0] if groups else None
    if item and target is not None:
        target["items"].append({"title": item, "done": 0})
    return groups


class _Upload:
    """对话里的文件当成看板页上传的那一个（``service.attach`` 只读 ``filename`` 与 ``stream``）。"""

    def __init__(self, filename, content):
        import io

        self.filename, self.stream = filename, io.BytesIO(content)


@contextlib.contextmanager
def _conversation(ctx):
    before = getattr(frappe.local, "pearnly_assistant", None)
    frappe.local.pearnly_assistant = {**(before or {}), "session_id": str(ctx.get("session") or "")}
    try:
        yield
    finally:
        frappe.local.pearnly_assistant = before


def _line(key, label_key, value, step=None):
    return {"key": key, "label_key": label_key, "value": value, **({"step": step} if step else {})}


class WorkGuide:
    """一个产品的看板引导：``package`` = 产品的看板包（例 ``pearnly_cowork.work``），``prefix`` = 术语表前缀（例 ``cowork``）。"""

    def __init__(self, package: str, prefix: str):
        self.package, self.prefix = package, prefix
        k = f"{prefix}.work"
        self.actions = ((CREATE, f"{k}.card.add"), (UPDATE, "guide.option.work.update"), (MOVE, "guide.option.work.move"),
                        (DONE, "guide.option.work.done"), (COMMENT, f"{k}.comment.label"), (MEMBERS, f"{k}.field.members"),
                        (LABELS_ACTION, f"{k}.field.labels"), (CHECKLIST, f"{k}.field.checklist"),
                        (ATTACH, f"{k}.field.attachments"))
        self.labels = {"title": f"{k}.field.title", "rename": f"{k}.field.title", "description": f"{k}.field.description",
                       "start_date": f"{k}.field.start", "due_date": f"{k}.field.due", "due_time": f"{k}.field.dueTime",
                       "reminder": f"{k}.field.reminder", "recurrence": f"{k}.field.repeat", "content": f"{k}.comment.label",
                       "new_item": f"{k}.field.item", "new_group": f"{k}.field.checklist"}

    def _key(self, rest: str) -> str:
        return f"{self.prefix}.work.{rest}"

    def _module(self, name: str):
        return importlib.import_module(f"{self.package}.{name}")

    def _api(self):
        return self._module("api")

    def allowed(self, user) -> bool:
        """菜单上出不出「任务看板」：有任务看板功能的人（``access.allowed``，看板页同一口径）。"""
        return bool(user) and user != "Guest" and bool(self._module("access").allowed(user))

    def action_options(self, ctx, txt="", start=0, page_length=20, codes=None):
        return _fixed(self.actions, codes)

    def reminder_options(self, ctx, txt="", start=0, page_length=20, codes=None):
        return _fixed([(code, self._key(f"reminder.{code}")) for code in REMINDERS], codes)

    def recurrence_options(self, ctx, txt="", start=0, page_length=20, codes=None):
        return _fixed([(code, self._key(f"repeat.{code}")) for code in REPEATS], codes)

    # ── 看板、列表、卡片 ─────────────────────────────────────────────────────────

    def _boards(self):
        return [{"code": row["name"], "name": row.get("title") or row["name"], "default": bool(row.get("is_default"))}
                for row in self._api().boards_list() or ()]

    def board_options(self, ctx, txt="", start=0, page_length=20, codes=None):
        rows = [{"code": row["code"], "name": row["name"]} for row in self._boards()]
        return _only(rows, codes) if codes is not None else _page(rows, txt, start, page_length)

    def board_default(self, ctx):
        """默认看板（同看板页打开时那一块；进「已定」可改）。"""
        found = next((row for row in self._boards() if row["default"]), None)
        return {"value": found["code"], "value_label": found["name"], "source": "default"} if found else None

    def _board(self, ctx) -> str:
        """这次的看板：答过的，否则后台定下的默认看板（引擎的 ``answers`` 只有答过的，同定时任务 ``_book``）。"""
        return str(_answer(ctx, "board") or (self.board_default(ctx) or {}).get("value") or "")

    def list_options(self, ctx, txt="", start=0, page_length=20, codes=None):
        board = self._board(ctx)
        rows = [{"code": row["name"], "name": row.get("title") or row["name"]} for row in self._api().board_lists(board) or ()]
        return _only(rows, codes) if codes is not None else _page(rows, txt, start, page_length)

    def _board_data(self, ctx) -> dict:
        return self._api().board(self._board(ctx) or None)

    def _cards(self, ctx):
        data = self._board_data(ctx)
        lists = {row.get("name"): row.get("title") for row in data.get("lists") or ()}
        return [{"code": card["name"], "name": card.get("title") or card["name"],
                 **({"note": lists[card["board_list"]]} if lists.get(card.get("board_list")) else {})}
                for card in data.get("cards") or () if not card.get("is_template") and not card.get("archived")]

    def card_options(self, ctx, txt="", start=0, page_length=20, codes=None):
        """这块看板上的卡片（同看板页取的那一份，按标题 / 列表名搜索、分页）；``codes`` 给了按原样核。"""
        rows = self._cards(ctx)
        return _only(rows, codes) if codes is not None else _page(rows, txt, start, page_length)

    def _card(self, ctx) -> dict:
        name = str(_answer(ctx, "card"))
        return self._api().card(name) if name else {}

    def _current(self, ctx, field):
        """改卡时各字段推荐现值（点了才算）。"""
        if _answer(ctx, "action") != UPDATE or not _answer(ctx, "card"):
            return None
        value = self._card(ctx).get(field)
        if value in (None, ""):
            return None
        value = str(value)
        return {"value": value[:5] if field == "due_time" else value, "source": "current"}

    def rename_default(self, ctx):
        return self._current(ctx, "title")

    def description_default(self, ctx):
        return self._current(ctx, "description")

    def start_default(self, ctx):
        return self._current(ctx, "start_date")

    def due_default(self, ctx):
        return self._current(ctx, "due_date")

    def time_default(self, ctx):
        return self._current(ctx, "due_time")

    def reminder_default(self, ctx):
        return self._current(ctx, "reminder")

    def recurrence_default(self, ctx):
        return self._current(ctx, "recurrence")

    # ── 负责人、标签、清单 ──────────────────────────────────────────────────────

    def member_options(self, ctx, txt="", start=0, page_length=20, codes=None):
        """能被分派的人（同看板页卡片「成员」的候选：这块板的成员）；能不能分派由服务再核。"""
        rows = [{"code": row["user"], "name": row.get("name") or row["user"]} for row in self._board_data(ctx).get("members") or ()]
        return _only(rows, codes) if codes is not None else _page(rows, txt, start, page_length)

    def assignees_default(self, ctx):
        found = self._card(ctx).get("assignees") if _answer(ctx, "action") == MEMBERS and _answer(ctx, "card") else None
        return {"value": list(found), "source": "current"} if found else None

    def label_options(self, ctx, txt="", start=0, page_length=20, codes=None):
        rows = [{"code": row["name"], "name": row.get("title") or _(self._key(f"color.{row.get('color')}"))}
                for row in self._board_data(ctx).get("labels") or ()]
        return _only(rows, codes) if codes is not None else _page(rows, txt, start, page_length)

    def labels_default(self, ctx):
        found = self._card(ctx).get("labels") if _answer(ctx, "action") == LABELS_ACTION and _answer(ctx, "card") else None
        return {"value": list(found), "source": "current"} if found else None

    def _items(self, ctx):
        """卡片现有的清单项：码 = ``清单序号:项序号``（同看板页的顺序）。"""
        out = []
        for g, group in enumerate(self._card(ctx).get("checklists") or ()):
            for i, item in enumerate(group.get("items") or ()):
                out.append({"code": f"{g}:{i}", "name": item.get("title") or "", "note": group.get("title") or "",
                            "done": bool(item.get("done"))})
        return out

    def item_options(self, ctx, txt="", start=0, page_length=20, codes=None):
        rows = [{key: row[key] for key in ("code", "name", "note") if row.get(key) not in (None, "")} for row in self._items(ctx)]
        return _only(rows, codes) if codes is not None else _page(rows, txt, start, page_length)

    def checked_default(self, ctx):
        """已勾完成的项推荐现状（点了才算）。"""
        found = [row["code"] for row in self._items(ctx) if row["done"]] if _answer(ctx, "action") == CHECKLIST else []
        return {"value": found, "source": "current"} if found else None

    def files_check(self, ctx, value) -> str:
        """只收本对话里的文件（``assistant.files.attachment``）。"""
        from pearnly_core.assistant import files as chat_files

        with _conversation(ctx):
            for file_id in value or ():
                try:
                    chat_files.attachment(str(file_id))  # loop-query: 一次交的几份（引擎上限 20）
                except (frappe.ValidationError, frappe.DoesNotExistError, frappe.PermissionError):
                    frappe.clear_messages()
                    return self._key("error.file")
        return ""

    # ── 草稿、复核、确定 ────────────────────────────────────────────────────────

    def draft(self, ctx, values) -> dict:
        """改卡：把卡片此刻的 ``modified`` 一起记进草稿号（确定时交给看板服务，别处改过就不覆盖）；建卡没有标题时退回标题。"""
        action = values["action"]
        if action == UPDATE and not any(key in values for key in FIELDS):
            return {"returned": {"rename": {"reason": "guide.fact.work.nothing"}}}
        if action == CHECKLIST and not any(key in values for key in ("checked", "new_item", "new_group")):
            return {"returned": {"checked": {"reason": "guide.fact.work.nothing"}}}
        modified = self._card(ctx).get("modified") if action in EDITS else ""
        digest = hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()[:16]
        return {"draft": DRAFT_SEP.join((action, str(values.get("card") or ""), digest, str(modified or "")))}

    def review(self, ctx, draft) -> dict:
        action = _answer(ctx, "action")
        lines = [_line("action", "guide.step.work.action", _(dict(self.actions).get(action, "")), "action")]
        if action != CREATE:
            found = self._card(ctx)
            lines.append(_line("card", "guide.step.work.card", found.get("title") or _answer(ctx, "card"), "card"))
        if action in (CREATE, MOVE):
            name = next((row["name"] for row in self.list_options(ctx)["options"] if row["code"] == _answer(ctx, "list")), "")
            lines.append(_line("list", self._key("field.list"), name, "list"))
        keys = FIELDS if action == UPDATE else ("title",) if action == CREATE else ("content",) if action == COMMENT \
            else ("new_group", "new_item") if action == CHECKLIST else ()
        for key in keys:
            if _answer(ctx, key):
                lines.append(_line(key, self.labels[key], _answer(ctx, key), key))
        tables = []
        picked = {MEMBERS: ("assignees", self._key("field.members"), self.member_options),
                  LABELS_ACTION: ("label_ids", self._key("field.labels"), self.label_options),
                  CHECKLIST: ("checked", self._key("field.done"), self.item_options)}.get(action)
        if picked and (action != CHECKLIST or "checked" in (ctx.get("answers") or {})):
            key, label, options = picked
            chosen = list(_answer(ctx, key, []))
            names = {row["code"]: row["name"] for row in options(ctx, codes=chosen)["options"]} if chosen else {}
            tables.append({"key": key, "label_key": label, "step": key,
                           "rows": [{"code": code, "name": names.get(code, code), "amount": ""} for code in chosen]})
        if action == ATTACH:
            from pearnly_core.assistant import files as chat_files

            with _conversation(ctx):
                rows = []
                for file_id in _answer(ctx, "files", []):
                    rows.append({"code": file_id, "name": chat_files.attachment(str(file_id))[0], "amount": ""})  # loop-query: 交的几份
            tables.append({"key": "files", "label_key": self._key("field.attachments"), "step": "files", "rows": rows})
        return {"version": draft, "ready": True, "problem": "", "problem_text": "", "lines": lines, "tables": tables, "total": ""}

    def confirm(self, ctx, values, draft, consent) -> dict:
        """转调看板页同一个接口；看板服务拒绝（没权限、别处改过、日期先后不对）退回对应那一步。"""
        api, action = self._api(), values["action"]
        card = str(values.get("card") or "")
        try:
            if action == CREATE:
                api.create(values["title"], values["list"])
                return {"status": "entered", "label": str(values.get("title") or "")}
            if action == UPDATE:
                modified = draft.rsplit(DRAFT_SEP, 1)[-1]
                changes = {("title" if key == "rename" else key): values[key] for key in FIELDS if key in values}
                api.update(card, modified, json.dumps(changes, ensure_ascii=False))
            elif action in (MEMBERS, LABELS_ACTION, CHECKLIST):
                modified = draft.rsplit(DRAFT_SEP, 1)[-1]
                changes = {"assignees": values.get("assignees") or []} if action == MEMBERS else \
                    {"labels": values.get("label_ids") or []} if action == LABELS_ACTION else \
                    {"checklists": _checklists(api.card(card), values)}
                api.update(card, modified, json.dumps(changes, ensure_ascii=False))
            elif action == ATTACH:
                from pearnly_core.assistant import files as chat_files

                service = self._module("service")
                with _conversation(ctx):
                    for file_id in values["files"]:
                        filename, content = chat_files.attachment(str(file_id))  # loop-query: 交的几份，一份一个原生 File
                        service.attach(card, _Upload(filename, content))  # loop-query: 交的几份（引擎上限 20），一份一次
            elif action == MOVE:
                api.move(card, values["list"])
            elif action == DONE:
                api.toggle_done(card)
            else:
                api.comment(card, values["content"])
        except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
            frappe.db.rollback()
            frappe.clear_messages()
            return {"returned": {"card" if action != CREATE else "list": {"reason": "work_refused", "text": reasons.said(error)}}}
        shown = next(iter(self.card_options(ctx, codes=[card])["options"]), {}) if card else {}
        return {"status": "entered", "label": shown.get("name") or ""}   # 卡片标题（结果卡不出内部编号）

