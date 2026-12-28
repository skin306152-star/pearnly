"""代录 Express 的对话工具（多产品共用，对话框甲，主会话 10-29 审定）：实操任务页底部的对话里，智能体用这两个工具查进度、
交代跳过 / 重做。产品在自己的 ``hooks.py`` 的 ``pearnly_assistant_tools`` 里列上 ``pearnly_core.express_operator.tools.TOOLS``。

- 只认本人、本站产品里的任务（``tasks._own``），公司还要过产品的权限；别人的、别的公司的一律「找不到」。
- 不新增写账能力：跳过、重做只记在任务上，由执行的那台电脑的 CC 页面照桥上已有的控制去做（``tasks.push_control``）；
  要人选的项不经模型，人在任务页点选项卡片（``api.task_answer``）。
- 单据按任务里的顺序编号（第 1 张起），人说「第 2 张」时智能体照 ``express_operator_status`` 回的编号对上。
"""
import json

import frappe
from frappe import _

from pearnly_core.express_operator import tasks


def _numbered(view: dict) -> list:
    return [{"n": index, **row} for index, row in enumerate(view.get("documents") or [], start=1)]


def _worded(row: dict) -> dict:
    """没录成的原因给模型的是产品给的那句话（``products.reason_text``，按当前语言），码放 ``reason_code``（测试机1 11-12：模型把
    choice_needed:account_set 原样说给用户）；产品给不出话、或话就是原文的照原样。"""
    from pearnly_core.express_operator import feed, products

    raw = str(row.get("reason") or "")
    text = products.reason_text(raw) if raw else ""
    code = feed.model_reason(raw) if raw.startswith("[OPERATOR_") else raw
    if text and text != raw:
        return {**row, "reason": text, "reason_code": code}
    return {**row, "reason": code} if raw else row


def status(tool_input) -> str:
    """任务的真实进度（以站点为准：先收尾一次）：各张的编号、状态、Express 单号、没录的原因。"""
    name = str((tool_input or {}).get("task") or "")
    view = tasks.read(name)
    if view["status"] not in ("preparing",) + tasks.FINAL:
        view = tasks.settle(name)
    docs = [_worded(row) for row in _numbered(view)]
    counts: dict = {}
    for row in docs:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    out = {"task": view["name"], "company": view["company_title"] or view["company"], "period": view["period"],
           "status": view["status"], "computer": _waits_for(view), "counts": counts, "documents": docs}
    if view["status"] == "preparing":
        out["next"] = NEXT_PREPARING  # 11-08 生产：CC 只说了「准备中、没有单据」，没说要人做什么
        out.update(_preparing(view))
    elif view["status"] == "attention":
        out["next"] = NEXT_ATTENTION
    if view["status"] in ("preparing", "queued"):
        # 任务主人此刻没有能写的电脑（未连接 / 够不到账套 / 只有同事的在线 / 关着）：给模型单据页同一句，照话告诉用户（11-16 H 组）
        from pearnly_core.express_operator import products

        missing = products.computer_words(view["company"], tasks._user())
        if missing:
            out["no_computer"] = missing
    return json.dumps(out, ensure_ascii=False, default=str)


def _waits_for(view) -> str:
    """任务钉的那台电脑此刻关着时它的名称（给模型说「在等哪台」）；在线、没钉回空串。设备号不给模型。"""
    from pearnly_core.express_operator import products

    if not view.get("computer") or view.get("status") not in ("queued", "running"):
        return ""
    return products.waiting_on(view["company"], tasks._user(), view["computer"])


def _controlled(view, action, wanted) -> dict:
    from pearnly_core.transaction import conflicts

    # 撞上后台正在存同一个任务：整笔重来，同页面那几个写入口（`api._fresh`）。先提交，前面已记下的不随重来丢掉
    frappe.db.commit()
    return {**conflicts.attempt(tasks.push_control, view["name"], action, wanted), "computer": _waits_for(view)}


WAITING_SHOWN = 20  # 准备中给模型的待录单最多这么多张（总数另给）
DOC_KEYS = ("doc_id", "kind", "date", "party", "ref", "total", "other_month")


def _preparing(view: dict) -> dict:
    """还没开始的任务：这次代录待录的单（产品 ``sources``，同写入计划取的那份清单的前几张）与对话里放进来的每一份此刻识别到哪
    （``uploads.read``，同页面上传卡片）。11-16 H3：CC 只看得到「还没录」，不知道票已放进来、已识别，叫用户去别的页面上传。"""
    from pearnly_core.express_operator import listed, products, uploads

    found = products.sources(view["company"], view.get("period") or "", 0, WAITING_SHOWN)
    rows = [row for row in found.get("documents") or [] if isinstance(row, dict) and row.get("doc_id")]
    dropped = set(_left_out(view["name"]))
    read = uploads.read(view["name"]).get("uploads") or []
    # 这段对话里交的票识别出的单（12-03 窗口 5：一批里有旧挂单时，CC 把旧挂单的日期说成用户刚交那张的）：标出来，模型据此分清
    here = {str(doc.get("doc_id")) for row in read for doc in row.get("documents") or [] if isinstance(doc, dict) and doc.get("doc_id")}
    waiting = [{**{key: row[key] for key in DOC_KEYS if row.get(key) not in (None, "")},
                **({"sent_here": True} if str(row["doc_id"]) in here else {})}
               for row in rows if row.get("group") != "skip" and str(row["doc_id"]) not in dropped]
    # 这次列出过、之后被直写写进账本的单：照实给出（已入账 · 单号），开始时跳过；不说成「没有了」（主会话 11-24）
    snapshot = listed.remember(view["name"], view["company"], rows)
    gone = listed.gone(view["company"], snapshot, [row["doc_id"] for row in rows], period=view.get("period") or "")
    entered = [{key: row[key] for key in ("doc_id", "ref", "party", "docnum") if row.get(key)} for row in gone if row["state"] == "saved"]
    left = [{key: row[key] for key in ("doc_id", "ref", "party", "state") if row.get(key)} for row in gone if row["state"] != "saved"]
    sent = [{"filename": row.get("filename") or "", "state": row.get("state") or "",
             "documents": [{key: doc[key] for key in ("doc_id", "ref", "party", "date") if doc.get(key)}
                           for doc in row.get("documents") or [] if isinstance(doc, dict)]}
            for row in read]
    out = {"waiting": waiting, "waiting_total": max(0, int(found.get("total") or len(waiting)) - len(dropped)), "uploads": sent}
    if dropped:
        # 用户说这次不录的（`tasks.leave_out`）：单列出来，CC 能照实复述「这几张这次不录」
        known = {str(row["doc_id"]): row for row in rows}
        out["left_out"] = [{"doc_id": doc_id, **{key: known[doc_id][key] for key in ("ref", "party", "date")
                                                 if doc_id in known and known[doc_id].get(key)}} for doc_id in sorted(dropped)]
    if entered:
        out["entered"] = entered
    if left:
        out["left"] = left
    return out


# 状态之外给模型的下一步（只给模型读，不是界面文案）：不提内部名词
NEXT_PREPARING = ("Nothing has been entered yet. waiting lists the documents waiting for this company this month (files the "
                  "user put in this conversation are recognized here and appear there once read; uploads shows each file's "
                  "state), so never send the user elsewhere to upload. Documents marked sent_here came from files sent in "
                  "this conversation; the others were already waiting for this month. When any are sent_here, the write "
                  "plan takes only those; the others only if the user names them or asks for all. When you mention a document's date, amount or party, name "
                  "which document it is (ref or party) and never give one document's details as another's. When the user wants them entered: settle the open questions, "
                  "make the write plan (pearnly_write_plan), say it back in one sentence and start it (pearnly_write_start) "
                  "only after the user agrees in a new message. entered lists documents from this task's list that were "
                  "entered in Express another way in the meantime (docnum is the Express number): they are already entered "
                  "and the task skips them; say so with the number, never that they disappeared. left lists documents from this "
                  "task's list that are no longer waiting for another reason (state: not_done, cancelled, queued elsewhere, "
                  "or unknown): say what state each is in; the task does not enter them. left_out lists documents the user "
                  "said not to enter this time (express_operator_control skip before the start): the write plan leaves them "
                  "out; redo (retry) puts one back.")
NEXT_ATTENTION = ("Some documents need the user: the cards in this conversation ask what is missing (one question covers "
                  "every document that needs the same answer). Point the user to them; do not ask the same thing again.")


def _left_out(name) -> list:
    return tasks.left_out(frappe._dict(left_out=frappe.db.get_value(
        tasks.DOCTYPE, {"name": str(name), "owner": tasks._user()}, "left_out")))


def _leave_out(view: dict, action: str, keys) -> dict:
    """还没开始的任务（12-03 拼车 O2：开始前想跳过哪张都「请求无效」）：按此刻这家这个月的待录清单认单号（doc_id 或票号），
    跳过的记进任务（`tasks.leave_out`），写入计划与交单都不含它；重做拿回来。认不出的照实回 ``not_waiting``，不笼统拒。"""
    from pearnly_core.express_operator import api

    if action not in tasks.CONTROL_ACTIONS:
        frappe.throw(_("Invalid request"))
    rows = [row for row in api.source_rows(view["company"], view.get("period") or "") if row.get("group") != "skip"]
    by_id = {str(row["doc_id"]) for row in rows}
    by_ref: dict = {}
    for row in rows:
        if row.get("ref"):
            by_ref.setdefault(str(row["ref"]).strip(), []).append(str(row["doc_id"]))
    known = {*_left_out(view["name"]), *(tasks.refused(view["name"]) if action == "retry" else ())}  # 重做：相同的票答过「不入账」的也能拿回
    wanted, unknown, several = [], [], {}
    for item in keys or []:
        key = str(item).strip()
        found = [key] if key in by_id or key in known else by_ref.get(key) or []
        if action == "retry":
            found = [doc_id for doc_id in found if doc_id in known]  # 只拿回这次说过不录的
        if len(found) > 1:
            several[key] = found  # 同一票号好几张（不同对方）：不猜，交回让 CC 问是哪张
        elif found:
            wanted.append(found[0])
        else:
            unknown.append(key)
    out: dict = {"status": "not_waiting"} if not wanted else {
        "status": "left_out" if action == "skip" else "put_back", **tasks.leave_out(view["name"], action, wanted)}
    if unknown:
        out["not_waiting"] = unknown
    if several:
        out["several"] = several
    out["note"] = LEAVE_OUT_NOTE
    return out


LEAVE_OUT_NOTE = ("The task has not started. left_out is every document the user said not to enter this time; the write plan "
                  "leaves them out (the documents themselves are unchanged and stay waiting for later). not_waiting lists "
                  "what is not in this company's waiting list for the month (for redo: not left out): tell the user exactly which, do "
                  "not guess. several maps a document number shared by more than one document to their doc_id: ask the "
                  "user which one, then call again with its doc_id. "
                  "If a write plan was already said back, make it again before starting.")


def control(tool_input) -> str:
    """跳过 / 重做这个任务里的几张（按编号或单据编号）：已交给电脑的记下，交给执行的电脑去做；还没开始的记在任务上，写入计划
    不含它（``_leave_out``）。"""
    values = tool_input or {}
    name, action = str(values.get("task") or ""), str(values.get("action") or "")
    view = tasks.read(name)
    if view["status"] == "preparing":
        return json.dumps(_leave_out(view, action, values.get("documents")), ensure_ascii=False, default=str)
    docs = _numbered(view)
    by_n = {row["n"]: row["doc_id"] for row in docs}
    by_id = {row["doc_id"] for row in docs}
    wanted, outside = [], []
    for item in values.get("documents") or []:
        key = str(item).strip()
        if key.isdigit() and int(key) in by_n:
            wanted.append(by_n[int(key)])
        elif key in by_id:
            wanted.append(key)
        else:
            outside.append(key)
    if not outside:
        return json.dumps(_controlled(view, action, wanted), ensure_ascii=False, default=str)
    # 不在这个任务里的单（12-03 拼车：开始前说过不录的票，任务结束后在同一对话说「那张也录」→ 请求无效、让用户找团队）：
    # 不抛错，照实回哪些还在这家这个月的待录清单里（票本身没动），由 CC 说清楚、请用户新开一段代录去录
    still = _still_waiting(view, outside)
    if action == "retry" and still:
        tasks.put_back(name, [row["doc_id"] for row in still])  # 开始前说过不录的：拿回，下一份写入计划会列它
    out = {"status": "not_in_task", "not_in_task": outside, "still_waiting": still, "note": NOT_IN_TASK_NOTE}
    if wanted:
        out.update(_controlled(view, action, wanted))
    return json.dumps(out, ensure_ascii=False, default=str)


def _still_waiting(view: dict, keys) -> list:
    """``keys``（单号或票号）里此刻还在这家这个月待录清单里的：``[{doc_id, ref, party}]``。读不到清单回空（照「不在任务里」说）。"""
    from pearnly_core.express_operator import api

    try:
        rows = [row for row in api.source_rows(view["company"], view.get("period") or "") if row.get("group") != "skip"]
    except frappe.ValidationError:
        return []
    wanted = {str(key) for key in keys}
    return [{key: row[key] for key in ("doc_id", "ref", "party") if row.get(key)} for row in rows
            if str(row["doc_id"]) in wanted or str(row.get("ref") or "").strip() in wanted]


NOT_IN_TASK_NOTE = ("not_in_task lists documents that are not part of this task (for example ones the user said not to "
                    "enter before it started). still_waiting are those of them still waiting to be entered for this "
                    "company and month: they were not entered and are unchanged. Tell the user so in plain words and ask "
                    "in one sentence whether to enter them now. If the user says yes, make the write plan here with "
                    "pearnly_write_plan documents set to their doc_id, say it back and start it after the user agrees, as "
                    "usual. Never say the request was invalid and never send the user elsewhere.")


TOOLS = [
    {"name": "express_operator_status", "modes": ["operator"],
     "label": "Checked the proxy entry task",
     "description": "Read the Express entry task this conversation belongs to: overall status, computer (the one computer that "
                    "enters it, named only while it is off and the task waits for it), "
                    "and every document numbered from 1 in task order with its state (queued, saved, not_done, cancelled, "
                    "skipped), the Express document number once saved, and the reason it was not entered (in the user's words; reason_code is for you only). Use it to answer "
                    "questions such as how many were entered today or why document 2 was not entered. task is the id given "
                    "in the express_task note. next, when present, is what the user has to do now: tell them in plain "
                    "words. Before the task starts it also gives waiting (the documents it will enter, waiting_total in all) "
                    "and uploads (each file put in this conversation and what it was read as). no_computer, when present, "
                    "says why no computer of the user can enter them now (not connected, offline, ...): tell the user in "
                    "those words and never say they were handed to a computer.",
     "input_schema": {"type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"]},
     "handler": "pearnly_core.express_operator.tools.status"},
    {"name": "express_operator_control", "modes": ["operator"],
     "label": "Updated the proxy entry task",
     "description": "Skip or redo documents of the Express entry task this conversation belongs to. action skip leaves "
                    "the documents out of this run; action redo (retry) enters them again. documents are the numbers from "
                    "express_operator_status (1, 2, ...) or their doc_id. The computer doing the task carries it out when it "
                    "is online; say so if it is not. Before the task starts, documents are the doc_id (or document number) "
                    "from waiting: skip keeps them out of the write plan this time, redo puts them back. Only call it when "
                    "the user asked for it.",
     "input_schema": {"type": "object", "properties": {
         "task": {"type": "string"},
         "action": {"type": "string", "enum": list(tasks.CONTROL_ACTIONS)},
         "documents": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
         "required": ["task", "action", "documents"]},
     "handler": "pearnly_core.express_operator.tools.control"},
]

STEP_NAMES = {
    "express_operator_status": "Checking the proxy entry task",
    "express_operator_control": "Updating the proxy entry task",
}
