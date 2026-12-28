"""写入计划：CC 写账由用户一句话下令开始（用户 11-10，总表二；主会话 11-10 批复，A 线 11-11）。直写与代录、Cowork 与 ERP 同一套。

卡片只做预选、看清、就地改，不放「开始」。写之前 CC 先调 ``pearnly_write_plan``：服务端按完整清单算出这次写哪几张、跳过哪几张及原因、
写进哪家公司哪本账套，记一份计划（`Pearnly Assistant Write Plan`，随对话删），CC 照它一句话复述、问用户可不可以。用户回了话
（录吧 / 可以 / 开始，或带修改），CC 再调 ``pearnly_write_start``，三道保险都在服务端：

1. 复述之后用户确实又说了一句：本对话发出的用户消息数（`sessions.user_turn`）比建计划时多，CC 不能自己替用户确认；
2. 只写看过之后没再改的票：逐张重算写账前置判定（`write_precheck`，与写入同一套判断）的摘要，和建计划时不同的这次不写；
3. 停：建计划之后点过停止 / 说过停止词（`sessions.last_stop`）不放行；直写已开始的计划在停之后不再推剩下的（`permit`）。

计划还记下建计划时的本对话账套（`assistant.ledger`，A 线 11-12 B5）：开始 / 放行时它变了（右栏改了、CC 换了）就不写，回
``ledger_changed``（复述的是 T.8，不能写进 T.9），按新账套重新建计划并复述。

代录：计划的单由服务端定：没点名时是这个任务已交的单，没交过是本对话放进来的票识别出的单，都没有才是这家公司这个月的
完整待录清单（`express_operator.api.waiting`；12-14 J：交过的任务「继续写入」带上整月旧单），开始时内部走代录交单同一条路
（`express_operator.api.hand_in`），页面不能直接开始。直写：开始只把计划标成已开始，CC 接着用本产品的推送工具推这些单，推送工具
先问 `permit`（不在已开始计划里的不推）。计划状态作为本站事件 ``pearnly.write_plan`` 并进对话事件（`feed`）：页面据此在
输入框上方出「录吧」（最新一份是 awaiting 时）。
"""
import hashlib
import json

import frappe
from frappe import _

DOCTYPE = "Pearnly Assistant Write Plan"
SESSION = "Pearnly Assistant Session"
TYPE = "pearnly.write_plan"
AWAITING, STARTED, REPLACED = "awaiting", "started", "replaced"
READY = "ready"  # 工具结果：有要写的（页面据此在输入框上方出「录吧」）
STATUSES = (AWAITING, STARTED, REPLACED)
CHECK_MAX = 200  # 一次交给写账前置判定几张（同 `write_precheck.api.BATCH_MAX`）
DIRECT_MAX = 200  # 直写一份计划最多几张
OPERATOR_MAX = 1000  # 代录一份计划最多几张（这个月的完整待录清单，同 `express_operator.api.SOURCES_MAX`）
SKIPPED_SHOWN = 50  # 回给 CC 的跳过清单最多列几张（其余只给张数）

# 跳过的原因（给模型，不经 _()）
SKIP_GROUP = "moved_to_not_entered"       # 人在卡片上移到了「不入账」
SKIP_LEFT_OUT = "left_out"                # 代录开始前用户在对话里说这次不录（`express_operator.tasks.leave_out`，票本身不动）
SKIP_ENTERED = "already_entered"          # 同一张票已写进账本（代录预检 written；代录列出后被直写写掉的也是这个，带 docnum）
SKIP_HELD = "held"                        # 同一张票已写进账本、开始前卡上那题（不入账 / 再写一次）人还没答，带 docnum
SKIP_LEFT = "no_longer_waiting"           # 代录列出过、已不在待录清单里（没录成 / 已取消 / 在别处排着 / 读不到，带 state）
SKIP_UNKNOWN = "last_write_result_unknown"  # 上次写入结果不明：先让人核对已入账 / 没入账
SKIP_UNDECIDED = "undecided_items"        # 还有没定的项（ask_user 问完、pearnly_precheck_answer 存下后再建计划）
SKIP_WAITING = "waiting_for_computer"     # 等电脑读账套、没有电脑能写（会自己好的）
# 产品照实给的不能写原因原样进 skipped，常见的：没有账套（这家没有能写这张单的账套，A 线 11-12 A9：不归等电脑，等不到）、
# 本对话账套未定（问一次、设好再建计划）、不是本公司的账套、日期不在账套期间里
SKIP_NO_BOOK = "no_account_set"
SKIP_PERIOD_MISMATCH = "account_period_mismatch"  # 单据日期不在那本账套的会计期间里（Express 会拒；Cowork、ERP 同一个码）
SKIP_LEDGER_NEEDED = "ledger_needed"
SKIP_NOT_FOUND = "not_found"              # 不是本人能写的单 / 找不到
SKIP_READ_FAILED = "read_failed"          # 这张单的数据读坏（`express_operator.isolate`）：只跳过它自己，别的照写

PLAN_NOTE = ("Before writing, say back to the user in one sentence the company, the account set(s) and how many documents "
             "will be written, then list every document in writing one per line: its ref with party, and total and "
             "date when writing gives them (never make one up); never only the count (when count is more than writing lists, add how many "
             "more). If any are skipped, then list every one of them (skipped, skipped_count) one per line: its "
             "ref (with party, date or total when they tell documents apart) and its reason in plain words; never only "
             "count them or say they stay waiting without naming them. If proposed is given, these preselected values "
             "will be written as they are when the user agrees: say each back (title, label) with its reason (why). "
             "Name the company and each account "
             "set exactly as company_title and account_set_title give them, adding nothing to the names (no words from "
             "these notes, no explanation in brackets). Then ask whether to go ahead and "
             "wait for the user's reply. Only after the user answers in a new message call pearnly_write_start with this "
             "plan. If the user changes something (e.g. drop one), make a new plan and say it back again. Never start on "
             "your own, never say anything was written before pearnly_write_start reports it.")
HELD_NOTE = ("skipped documents with reason held were already entered (docnum is the Express number) and the user has not chosen "
             "yet: the card in this conversation asks not to enter or to enter again. Name them, say they wait for that choice, and "
             "never decide for the user.")
HELD_STARTED_NOTE = ("skipped documents with reason already_entered, already_queued or same_ticket have a duplicate that was already entered (docnum is the Express number), is queued "
                     "or is in this same plan. No card asks this now: name them, ask the "
                     "user whether to leave them out or enter them again, and make the plan again with again set to the ones to enter again.")
OTHER_WAITING_NOTE = ("other_waiting_count more documents of this company are waiting this month (other_waiting lists "
                      "the first ones) but are not in this plan: they belong neither to this task nor to the files sent in "
                      "this conversation. Say so in one sentence with the count. Never add them on your own; only if the "
                      "user names some or asks for all of them, make the plan again with documents set to their doc_id.")
UPLOADS_READING_NOTE = ("The files sent in this conversation are still being read, so nothing can be planned yet. Tell "
                        "the user in one sentence and make the plan again once they are read (express_operator_status "
                        "shows each file's state). Never plan the company's other waiting documents instead.")
RETARGETED_NOTE = ("retargeted lists documents that were aimed at another account set of this company and will go into "
                   "this conversation's account set instead: when saying the plan back, list them separately (which "
                   "documents, from which account set to which).")
NO_COMPANY_NOTE = ("This conversation is not filed under a company, so nothing can be written. Ask the user with ask_user "
                   "which company to enter it into, file this conversation under it (pearnly_file_conversation), then "
                   "make the plan again.")
NOTHING_NOTE = ("Nothing can be written now: tell the user in plain words why (skipped, with each reason), without "
                "offering to start.")
OTHER_MONTHS_NOTE = ("Nothing in this operator task's month (period) can be written. other_months lists the other months "
                     "of this company that still have documents waiting and how many (counted by the server; say them as "
                     "given). Tell the user in plain words how many this month has, why (skipped, with each reason, if "
                     "any) and how many each other month has. Then ask with ask_user whether to switch this task to one "
                     "of those months: one option per month, the latest first (at most 3), each label starting with the "
                     "month exactly as YYYY-MM, plus an option to keep this month. If the user picks a month, call "
                     "pearnly_operator_month with it, then make the plan again. Do not offer to start before that.")
NOT_CONFIRMED_NOTE = ("The user has not answered since you said the plan back. Say it back (if you have not) and wait for "
                      "the user's reply; do not call pearnly_write_start again before the user sends a new message.")
STOPPED_NOTE = ("The user stopped after this plan was made. Do not write. If they want to go on, make a new plan and say it "
                "back again.")
CHANGED_NOTE = ("These documents changed after the plan was said back (changed), so they were not written this time: tell "
                "the user, make a new plan for them and say it back again.")
DIRECT_START_NOTE = ("Started: push exactly these documents (documents) now with the push tool, at most 5 per call, in this "
                     "order; report what was written only from the push results. Stop at once if a push says stopped.")
OPERATOR_START_NOTE = "Handed to the computer that enters them; progress shows in this conversation."
# 交过一次的任务再开始（`express_operator.tasks.rehand`）：有的单没交（在排 / 已入账 / 结果不明 / 不在这个任务里），原因逐张在
# handed.skipped；一张都没交时 handed.status 是 nothing_handed_in，不是笼统的「请求无效」（11-30 云端真机循环）
OPERATOR_SKIPPED_NOTE = ("Some documents were not handed in again (handed.skipped, with a reason each: already_queued, "
                         "already_entered, last_write_result_unknown, skipped, cancelled, not_in_task, not_waiting, stopped = the user stopped): tell the "
                         "user which and why in plain words.")
OPERATOR_NOTHING_HANDED_NOTE = ("Nothing was handed in: every document was left out, with a reason each in handed.skipped "
                                "(already_queued, already_entered, last_write_result_unknown, skipped, cancelled, not_in_task, "
                                "not_waiting, stopped = the user stopped). Tell the user exactly that in plain words; do not say it failed for an unknown "
                                "reason and do not make the same plan again.")
# 交单了但任务主人此刻没有能写的电脑（未连接 / 够不到账套 / 只有同事的在线 / 关着）：不说「已交给电脑」，照这句告诉用户（11-16 H 组）
OPERATOR_NO_COMPUTER_NOTE = ("Queued, but no computer of the user can enter them now: {reason}. Tell the user exactly that in "
                             "plain words; do not say they were handed to a computer. They are entered once that is fixed.")
LEDGER_CHANGED_NOTE = ("This conversation's account set changed after the plan was said back (now {label}), so nothing was "
                       "written. Make a new plan, which writes into the account set the conversation has now, and say it "
                       "back again.")


def _precheck():
    """写账前置判定（共用层）：(契约, 产品接法)。用到时才导入（会话读写导入本模块，读事件时不碰判定）。"""
    from pearnly_core.write_precheck import contracts, products

    return contracts, products


# ── 对话 ─────────────────────────────────────────────────────────────────────
def _session_id() -> str:
    return str((getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id") or "")


def _conversation(session_id: str | None = None) -> dict:
    """本人这段对话（工具在对话里执行时取当前对话）：``{name, session_id, operator_task, project, period}``。"""
    sid = str(session_id or _session_id())
    row = frappe.db.get_value(SESSION, {"session_id": sid, "user": frappe.session.user} if sid else {"name": ""},
                              ["name", "session_id", "operator_task", "project", "period"], as_dict=True)
    if not row:
        frappe.throw(_("Conversation not found"), frappe.DoesNotExistError)
    return row


def _turn(row) -> int:
    from pearnly_core.assistant import sessions

    return sessions.user_turn(row.session_id)


def _stopped_at(row):
    from pearnly_core.assistant import sessions

    return sessions.last_stop(row.session_id)


def _ledger(row) -> tuple[str, str]:
    """这段对话此刻的本对话账套 (编号, 名称)；产品没有、没挂公司、未定回 ("", "")。"""
    from pearnly_core.assistant import ledger

    found = ledger.of_session(row.session_id) or {}
    if found.get("status") != "set":
        return "", ""
    return str(found.get("id") or ""), str(found.get("label") or "")


def _same_ledger(project, now, planned) -> bool:
    """此刻的本对话账套与计划记的是不是同一本（旧编号经 provider 映射后再比，账套身份跨电脑 A 线 11-12）。"""
    from pearnly_core.assistant import ledger

    return ledger.same(project or "", now, str(planned or ""))


# ── 判定与版本 ───────────────────────────────────────────────────────────────
def _version(doc) -> str:
    """一张单此刻的写账判定摘要：票面、分组、答案、写入目标变了，判定结果就变（版本不同）。"""
    raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _judge(company: str, doc_ids: list) -> tuple[dict, dict]:
    """这批单的写账前置判定：(合并后的卡片, ``{doc_id: 版本}``)。产品只回本人能写的单。"""
    from pearnly_core.express_operator import isolate

    precheck, precheck_products = _precheck()
    documents, broken = [], []
    for start in range(0, len(doc_ids), CHECK_MAX):
        # 一张单数据读坏只跳过它自己（`isolate`，12-04 真机：一张数量是 abc 的旧单让整份计划建不出来），原因 read_failed
        found, bad = isolate.each(lambda ids: precheck_products.check(company, ids).get("documents") or [],
                                  doc_ids[start:start + CHECK_MAX], "write_plan.check")
        documents += [doc for doc in found if isinstance(doc, dict) and doc.get("doc_id")]
        broken += bad
    versions = {str(doc["doc_id"]): _version(doc) for doc in documents}
    card = precheck.merge(documents)
    if broken:
        card = {**card, "read_failed": broken}
    # 每张单的单号与对方（产品判定里带的）：跳过的单在计划卡上按它列出（12-04 真机：未选账套那张只显示「单据」）
    described = {str(doc["doc_id"]): {key: str(doc[key]) for key in ("ref", "party") if doc.get(key)} for doc in documents}
    described = {doc_id: found for doc_id, found in described.items() if found}
    if described:
        card = {**card, "described": described}
    # 改投（A 线 11-12）：产品按「目标 = 本对话账套」判，原来指着同公司另一本的单逐张带 {from, to}（票上原目标不动）
    moved = [{"document": str(doc["doc_id"]), "from": doc["retargeted"].get("from"), "to": doc["retargeted"].get("to")}
             for doc in documents if isinstance(doc.get("retargeted"), dict)]
    return ({**card, "retargeted": moved} if moved else card), versions


def _sorted_out(card: dict, doc_ids: list, versions: dict) -> tuple[list, list]:
    """(照写的单 ``[doc_id]``，跳过的单 ``[{doc_id, reason, detail?}]``)，顺序同 ``doc_ids``。"""
    precheck, _products = _precheck()
    writable = set(precheck.writable(card))
    reasons = {}
    for key, reason in ((precheck.UNKNOWN, SKIP_UNKNOWN), (precheck.WAITING, SKIP_WAITING)):
        for fact in card.get(key) or ():
            reasons[str(fact.get("doc_id"))] = {"reason": reason}
    for fact in card.get(precheck.NOT_WRITABLE) or ():
        reasons[str(fact.get("doc_id"))] = {"reason": str(fact.get("reason") or "not_writable")}
    for doc_id in precheck.held_back(card):
        reasons.setdefault(str(doc_id), {"reason": SKIP_UNDECIDED})
    for doc_id in card.get("read_failed") or ():
        reasons[str(doc_id)] = {"reason": SKIP_READ_FAILED}
    write, skip = [], []
    for doc_id in doc_ids:
        if doc_id in writable:
            write.append(doc_id)
        else:
            skip.append({"doc_id": doc_id, **reasons.get(doc_id, {"reason": SKIP_NOT_FOUND if doc_id not in versions
                                                                   else SKIP_UNDECIDED})})
    return write, skip


# ── 计划 ─────────────────────────────────────────────────────────────────────
def _mode_and_company(row, tool_input) -> tuple[str, str, str, str]:
    """(模式, 公司, 代录任务号, 月份)。代录按任务的公司与月份；直写按本对话挂的公司（没挂公司照 P0 拒）。"""
    if row.operator_task:
        from pearnly_core.express_operator import tasks

        task = tasks.read(row.operator_task)
        return "operator", str(task["company"]), str(row.operator_task), str(task.get("period") or "")
    return "direct", str(row.project or ""), "", ""


def _targets(card: dict, write: list) -> list:
    return [{key: target.get(key) for key in ("connection_title", "account_set", "account_set_title", "count")
             if target.get(key) not in (None, "")} for target in card.get("targets") or ()] if write else []


def _known(card: dict, details: dict) -> dict:
    """每张单给人看的单号、对方、日期、金额：代录按待录清单（四项齐），产品判定里带的单号、对方补没有的（直写只有这两项）。"""
    known = {doc_id: dict(found) for doc_id, found in (card.get("described") or {}).items()}
    for doc_id, found in (details or {}).items():
        known[doc_id] = {**known.get(doc_id, {}), **found}
    return known


def _shown(skipped, described=None) -> list:
    """回给 CC 与页面的跳过清单（前 ``SKIPPED_SHOWN`` 张）：每张带按本轮语言的原因句 ``reason_text``（共用原因表
    `guide.reasons`，表里没有的留空、页面按码出字）。计划卡据此逐张列出跳过的单号与原因，不靠模型复述（12-04 真机）。"""
    from pearnly_core.assistant.guide import reasons

    shown = []
    for item in skipped[:SKIPPED_SHOWN]:
        # 不管跳过原因（本次不录、未选账套、等电脑、写不了……）都从同一份补全单号、对方、日期、金额（`_known`）
        item = {**(described or {}).get(str(item.get("doc_id")), {}), **item}
        said = item.get("reason_text") or reasons.text(str(item.get("reason") or ""))
        shown.append({**item, "reason_text": said} if said else item)
    return shown


def _proposed(card: dict, write: list) -> list:
    """照写的单里预选、没人点的项（同意计划 = 照这些预选写，直写照共用契约放行、代录经 :func:`agreed_answers` 交下去）：
    题目、预选值与依据（按本轮语言，`guide.documents.proposals`），计划卡逐项列出，不靠模型复述（12-04 ②）。"""
    from pearnly_core.assistant.guide import documents

    return documents.proposals(card, write)[:SKIPPED_SHOWN] if card and write else []


def make(tool_input) -> dict:
    """建一份计划（同一对话里没开始的旧计划作废），回给 CC 的内容见 `PLAN_NOTE`。"""
    tool_input = tool_input or {}
    row = _conversation()
    mode, company, task, period = _mode_and_company(row, tool_input)
    if not company:
        return {"status": "no_company", "note": NO_COMPANY_NOTE}  # P0：直写对话没挂公司不写（先问录到哪家、挂上）
    _contracts, precheck_products = _precheck()
    if not precheck_products.allowed(frappe.session.user, company):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    skipped_first, again = [], []
    other_waiting: dict = {}  # 代录：这次没点名、不在本任务 / 本对话里的这家这个月其余待录单（只报，不写）
    details = {}  # 代录：每张单的单号、对方、日期、金额（待录清单那一处出），所有跳过的单按它补全
    if mode == "operator":
        from pearnly_core.express_operator import api as operator_api

        # 开始前卡上答了「再写一次」的 + 用户在对话里说的
        again = list(dict.fromkeys([*operator_api.again_of(task), *(str(doc_id) for doc_id in tool_input.get("again") or () if doc_id)]))
        only = {str(doc_id) for doc_id in tool_input.get("documents") or () if doc_id}
        own, reading = (set(), False) if only else _own_documents(task)
        doc_ids, _groups, held = operator_api.waiting(company, period, again, task=task, details=details, among=only or None)
        if own or reading:
            # 没点名时只写这段代录自己的单（12-14 J：交过的任务里一张卡住，对话说「继续写入」，计划带上这家整月挂着的 6 张旧单、
            # 只说「共 7 张」）：已交给任务的单，没交过就是本对话放进来的票识别出的单。整月别的待录单不写、也不列成跳过，
            # 只给张数与前几张（other_waiting），CC 照实说一句；用户点名或说全部再带 documents 重建。
            others = [doc_id for doc_id in doc_ids if doc_id not in own]
            if others:
                other_waiting = {"count": len(others), "documents": [{"doc_id": doc_id, **details.get(doc_id, {})}
                                                                     for doc_id in others[:SKIPPED_SHOWN]]}
            held = [item for item in held if str(item.get("doc_id")) in own]
            doc_ids = [doc_id for doc_id in doc_ids if doc_id in own]
        elif only:
            # 只写这几张（12-03：任务开始后用户说「那张也录」，CC 问过、用户同意现在录，只录那几张；清单外的照旧不写）。
            # 其余还在待录的照「本次不录」列进跳过（同用户说不录，主会话 12-04 定），本来就跳过的照各自原因留着：卡与实际一致，
            # 这次不写的一张都不悄悄消失（12-04 真机：只带一张建计划，卡上「已跳过 1」、CC 嘴上说 11 张不录）
            # 任务开始后才有的情形：已在这个任务里的单由任务自己在录，不算「本次不录」、不列（审查：否则在录的单显示成不入账）
            from pearnly_core.express_operator import tasks as operator_tasks

            in_task = {str(row.get("doc_id")) for row in operator_tasks.read(task).get("documents") or [] if row.get("doc_id")}
            held += [{"doc_id": doc_id, "reason": SKIP_LEFT_OUT} for doc_id in doc_ids if doc_id not in only and doc_id not in in_task]
            doc_ids = [doc_id for doc_id in doc_ids if doc_id in only]
        again = [doc_id for doc_id in again if doc_id in doc_ids]
        skipped_first = held
    else:
        doc_ids = list(dict.fromkeys(str(doc_id) for doc_id in tool_input.get("documents") or () if doc_id))
        if not doc_ids:
            frappe.throw(_("Invalid request"))
        if len(doc_ids) > DIRECT_MAX:
            return {"status": "too_many", "plan": "", "count": len(doc_ids), "max": DIRECT_MAX, "note": TOO_MANY_NOTE}
    card, versions = _judge(company, doc_ids) if doc_ids else ({}, {})
    write, skipped = _sorted_out(card, doc_ids, versions)
    skipped = skipped_first + skipped
    _replace_open(row.session_id)
    if not write:
        # 做不了：不存计划（没有可开始的，页面不出「录吧」），旧的没开始的已作废
        out = {"plan": "", "company": company, "company_title": str(card.get("company_title") or ""), "account_sets": [],
               "count": 0, "documents": [], "skipped_count": len(skipped), "skipped": _shown(skipped, _known(card, details)),
               "status": "nothing_to_write", "note": NOTHING_NOTE}
        if mode == "operator" and not doc_ids and not tool_input.get("documents") and reading:
            out["note"] = UPLOADS_READING_NOTE  # 本对话放的票还在识别：不退回整月，等识别完再建（审查 12-14）
        elif other_waiting:
            out.update(other_waiting_count=other_waiting["count"], other_waiting=other_waiting["documents"],
                       note=NOTHING_NOTE + " " + OTHER_WAITING_NOTE)
        held_note = _held_note(mode, task, skipped, bool(tool_input.get("documents")))
        if held_note:
            out["note"] += " " + held_note
        if mode == "operator" and not other_waiting:
            from pearnly_core.express_operator import products

            # 这个月没有可录的、别的月份有：说清各月几张、问要不要改这次代录的月份（11-13 测试机1：6 月的单放在 10 月的
            # 代录对话里，只回「0 张」不说原因）
            months = products.elsewhere(company, period)
            if months:
                out.update(period=period, other_months=months, note=OTHER_MONTHS_NOTE)
        return out
    doc = frappe.get_doc({"doctype": DOCTYPE, "session_id": row.session_id, "user": frappe.session.user, "mode": mode,
                          "company": company, "operator_task": task, "ledger": _ledger(row)[0],
                          "user_turn": _turn(row), "status": AWAITING,
                          "documents": json.dumps([{"doc_id": doc_id, "version": versions[doc_id], **({"again": True} if doc_id in again else {})}
                                                  for doc_id in write]),
                          "skipped": json.dumps(skipped, ensure_ascii=False)}).insert(ignore_permissions=True)
    _announce(doc)
    known = _known(card, details)
    out = {"plan": doc.name, "company": company, "company_title": str(card.get("company_title") or ""),
           "account_sets": _targets(card, write), "count": len(write), "documents": write,
           # 这次要写的每一张（单号、对方、日期、金额）：计划卡逐张列出、CC 逐张复述，不只给张数（12-14 J）
           "writing": [{"doc_id": doc_id, **known.get(doc_id, {})} for doc_id in write[:SKIPPED_SHOWN]],
           "skipped_count": len(skipped), "skipped": _shown(skipped, known)}
    notes = [PLAN_NOTE]
    held_note = _held_note(mode, task, skipped, bool(tool_input.get("documents")))
    if held_note:
        notes.append(held_note)
    if other_waiting:
        out.update(other_waiting_count=other_waiting["count"], other_waiting=other_waiting["documents"])
        notes.append(OTHER_WAITING_NOTE)
    proposed = _proposed(card, write)
    if proposed:
        out["proposed"] = proposed
    moved = [item for item in card.get("retargeted") or () if item.get("document") in write]
    if moved:
        out["retargeted"] = moved[:SKIPPED_SHOWN]
    # 工具结果的状态与 B 线「录吧」的约定（主会话 11-11）：有要写的回 ready，做不了回 nothing_to_write（带原因）；计划表里自己记 awaiting
    if moved:
        notes.append(RETARGETED_NOTE)
    return {**out, "status": READY, "note": " ".join(notes)}


def _own_documents(task: str) -> tuple[set, bool]:
    """代录任务自己的单：已交给任务的（`tasks.read` 的 documents）；还没交过时，本对话放进来的票识别出的单（`uploads.read`，同
    `express_operator_status` 的 sent_here）。回 ``(单, 本对话放了票但还一张没识别出)``：后者为真时不退回整月（审查 12-14：
    票还在识别时说「录吧」，计划又带上整月旧单）。都没有（代录页开的整月任务、对话里没放票）回 ``(空, False)``：照整月待录清单
    （11-11 原口径）。"""
    from pearnly_core.express_operator import tasks as operator_tasks, uploads

    handed = {str(row.get("doc_id")) for row in operator_tasks.read(task).get("documents") or [] if row.get("doc_id")}
    if handed:
        return handed, False
    sent = uploads.read(task).get("uploads") or []
    found = {str(doc.get("doc_id")) for row in sent for doc in row.get("documents") or []
             if isinstance(doc, dict) and doc.get("doc_id")}
    return found, bool(sent) and not found


def _held_note(mode, task, skipped, named=False) -> str:
    """「已入账 / 重复」的怎么请用户选：准备中的在开始前卡上选；任务开始以后没有卡出这一题，由 CC 问了再建一次计划。``named``：用户点名要写的，答过不入账也再问一次。没有这样的单回空。"""
    reasons = {str(item.get("reason") or "") for item in skipped}
    if SKIP_HELD in reasons:
        return HELD_NOTE
    if mode != "operator" or not reasons & {"already_entered", "already_queued", "same_ticket"}:
        return ""
    from pearnly_core.express_operator import tasks as operator_tasks

    return "" if not named and operator_tasks.read(task).get("status") in (None, "", "preparing") else HELD_STARTED_NOTE


def _replace_open(session_id: str) -> None:
    for name in frappe.get_all(DOCTYPE, filters={"session_id": session_id, "status": AWAITING}, pluck="name",
                               limit_page_length=50):
        frappe.db.set_value(DOCTYPE, name, "status", REPLACED, update_modified=True)
        _announce(frappe.get_doc(DOCTYPE, name))


def _own_plan(name, row) -> "frappe.model.document.Document":
    doc = frappe.get_doc(DOCTYPE, str(name or "")) if name and frappe.db.exists(DOCTYPE, str(name)) else None
    if not doc or doc.session_id != row.session_id or doc.user != frappe.session.user:
        frappe.throw(_("Invalid request"))
    return doc


def start(tool_input) -> dict:
    """按计划开始（见文件头三道保险）。"""
    tool_input = tool_input or {}
    since = frappe.utils.now_datetime()  # 查停止之前取：下面逐张核对要几秒，这段时间里点的停止也是对这一次的（D-223）
    row = _conversation()
    doc = _own_plan(tool_input.get("plan"), row)
    if doc.status != AWAITING:
        return {"status": "not_awaiting", "plan": doc.name, "plan_status": doc.status,
                "note": "This plan is not waiting to start. Make a new plan and say it back again."}
    if _turn(row) <= int(doc.user_turn or 0):
        return {"status": "not_confirmed", "plan": doc.name, "note": NOT_CONFIRMED_NOTE}
    stopped = _stopped_at(row)
    if stopped and doc.creation and frappe.utils.get_datetime(stopped) >= _to_utc(doc.creation):
        return {"status": "stopped", "plan": doc.name, "note": STOPPED_NOTE}
    ledger_now, label = _ledger(row)
    if not _same_ledger(doc.company, ledger_now, getattr(doc, "ledger", "")):
        # B5：复述时的账套不是此刻的了：不写，这份计划作废（页面的「录吧」随之消失）
        doc.db_set({"status": REPLACED}, update_modified=True)
        _announce(doc)
        return {"status": "ledger_changed", "plan": doc.name,
                "note": LEDGER_CHANGED_NOTE.format(label=label or "not decided yet")}
    planned = [item for item in json.loads(doc.documents or "[]") if isinstance(item, dict) and item.get("doc_id")]
    ids = [str(item["doc_id"]) for item in planned]
    card, versions = _judge(doc.company, ids) if ids else ({}, {})
    still, _skipped = _sorted_out(card, ids, versions)
    still = set(still)
    write = [item["doc_id"] for item in planned if item["doc_id"] in still and versions.get(item["doc_id"]) == item["version"]]
    changed = [doc_id for doc_id in ids if doc_id not in write]
    doc.db_set({"status": STARTED, "started_at": frappe.utils.now_datetime(),
                "started": json.dumps(write)}, update_modified=True)
    # 先提交「已开始」再交单：产品交单途中会回滚当前事务重读（Cowork `operator_source.submit`），没提交的状态会被一起回滚，
    # 任务交出去了、计划却还在等用户点头、「录吧」不消失（11-11 真模型场景代录那遍撞出）
    frappe.db.commit()
    _announce(doc)
    out = {"status": "started", "plan": doc.name, "count": len(write), "documents": write}
    if changed:
        out.update(changed=changed, changed_note=CHANGED_NOTE)
    if not write:
        return {**out, "status": "nothing_to_write", "note": CHANGED_NOTE}
    if doc.mode == "operator":
        from pearnly_core.express_operator import api as operator_api

        again = [item["doc_id"] for item in planned if item.get("again") and item["doc_id"] in write]
        handed = operator_api.hand_in(doc.company, doc.operator_task, write, again=again,
                                      answers=agreed_answers(card, write), book=ledger_now, since=since)
        if handed.get("status") == operator_api.NOTHING_HANDED_IN:
            return {**out, "handed": handed, "note": OPERATOR_NOTHING_HANDED_NOTE}
        from pearnly_core.express_operator import products

        computer = products.computer_words(doc.company, frappe.session.user)
        note = OPERATOR_NO_COMPUTER_NOTE.format(reason=computer) if computer else OPERATOR_START_NOTE
        if handed.get("skipped"):
            note += " " + OPERATOR_SKIPPED_NOTE
        return {**out, "handed": handed, "note": note, **({"no_computer": computer} if computer else {})}
    return {**out, "note": DIRECT_START_NOTE}


# 整家公司一个口径、不随单据变的预选：照预选写进去了就按预选记住（= `write_precheck.api.KEPT_PROPOSALS`，单测核两处一致；
# 不从那里导入：会话读写导入本模块时不带起判定层）
TOO_MANY_NOTE = (f"No plan was made: one plan holds at most {DIRECT_MAX} documents. Make a plan with the first {DIRECT_MAX}, say it "
                 "back, and after it is written make the next plan with the rest. Tell the user how many are left each time.")

KEPT_PROPOSALS = ("goods_posting",)

def agreed_answers(card: dict, write: list) -> dict:
    """计划复述过、用户同意的预选值，当作人定的答案交给代录（``{doc_id: [{kind, subject, value, label, remember}]}``）。

    11-30 云端真机：ERP 收单记录的行物料「新建并入库」、付款「现金」只是预选，计划按共用契约照预选判可写、复述给用户，
    用户点「写入」后产品开录却判「未定」整张不交——同一个「预选算不算定」两边口径相反。用户在新消息里同意了复述的计划，
    就是对这些预选的确认（同 LINE「ยืนยัน」一键照预选确认，`contracts.defaults`），交单时一并交下去，产品照人点的记下。
    只用在这一次（不按对方 / 公司记住），除了整家公司一个口径的项（:data:`KEPT_PROPOSALS`，同 `write_precheck.api.record`）。"""
    contracts, _products = _precheck()
    expanded, _errors = contracts.expand(card, contracts.defaults(card))
    keep = set(write)
    return {doc_id: [{**row, "remember": bool(row.get("remember")) and row.get("kind") in KEPT_PROPOSALS}
                     for row in rows]
            for doc_id, rows in expanded.items() if doc_id in keep and rows}


def from_page(session_id: str, company: str, doc_ids: list, consent: str) -> dict:
    """引导运行页面上点「确定」（``guide.documents.confirm``）：同意凭证是本人在页面上点的这一下（``guide:<运行>:<版本>``），
    代替三道保险里「复述之后用户又说了一句」；另两道照旧由同一份代码执行——逐张重算写账判定（只写此刻可写的）、停过不放行
    （引擎点确定前已核）、本对话账套记进计划（之后推送门 `permit` 照它核）。直写：计划直接是已开始，推送工具 / 产品提交照
    `permit` 放行；代录：调用方按本次的单交 `hand_in`（不取整月待录清单）。回
    ``{status: started, plan, mode, operator_task, documents, skipped, ledger}``；一张都写不了回 ``nothing_to_write``（不存计划）。"""
    consent = str(consent or "")
    if not consent.startswith("guide:"):
        frappe.throw(_("Invalid request"))
    row = _conversation(session_id)
    mode, planned_company, task, _period = _mode_and_company(row, {})
    if not company or planned_company != company:
        frappe.throw(_("Invalid request"))
    _contracts, precheck_products = _precheck()
    if not precheck_products.allowed(frappe.session.user, company):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    ids = list(dict.fromkeys(str(doc_id) for doc_id in doc_ids or () if doc_id))
    if not ids or len(ids) > (OPERATOR_MAX if mode == "operator" else DIRECT_MAX):
        frappe.throw(_("Invalid request"))
    ledger_now = _ledger(row)[0]  # 判之前取：判的途中换了账套，计划记的仍是人看到的那一本，推送门 `permit` 会拦
    card, versions = _judge(company, ids)
    write, skipped = _sorted_out(card, ids, versions)
    _replace_open(row.session_id)
    if not write:
        return {"status": "nothing_to_write", "plan": "", "mode": mode, "operator_task": task, "documents": [],
                "skipped": skipped}
    doc = frappe.get_doc({"doctype": DOCTYPE, "session_id": row.session_id, "user": frappe.session.user, "mode": mode,
                          "company": company, "operator_task": task, "ledger": ledger_now,
                          "user_turn": _turn(row), "status": STARTED, "started_at": frappe.utils.now_datetime(),
                          "consent": consent,
                          "documents": json.dumps([{"doc_id": doc_id, "version": versions[doc_id]} for doc_id in write]),
                          "skipped": json.dumps(skipped, ensure_ascii=False),
                          "started": json.dumps(write)}).insert(ignore_permissions=True)
    # 先提交「已开始」再交单 / 推送（同 :func:`start`：产品交单途中会回滚当前事务重读）
    frappe.db.commit()
    _announce(doc)
    return {"status": STARTED, "plan": doc.name, "mode": mode, "operator_task": task, "documents": write,
            "skipped": skipped, "ledger": ledger_now}


def _to_utc(moment):
    """表里的时刻（站点时区的裸时间）→ UTC 的裸时间（同 `sessions.last_stop` 记法）。"""
    from datetime import timezone
    from zoneinfo import ZoneInfo

    value = frappe.utils.get_datetime(moment)
    return value.replace(tzinfo=ZoneInfo(frappe.utils.get_system_timezone())).astimezone(timezone.utc).replace(tzinfo=None)


# ── 直写推送工具的门 ─────────────────────────────────────────────────────────
def permit(doc_ids) -> tuple[list, dict]:
    """直写推送工具推之前问：(这次可以推的, ``{doc_id: 原因}``)。只有在 CC 对话里执行时才管（网页待处理、定时任务不经这里）。
    可以推 = 在本对话最近一份已开始的计划里，且开始之后没停过。"""
    sid = _session_id()
    ids = [str(doc_id) for doc_id in doc_ids or () if doc_id]
    if not sid:
        return ids, {}
    row = _conversation(sid)
    found = frappe.get_all(DOCTYPE, filters={"session_id": sid, "status": STARTED},
                           fields=["name", "started", "started_at", "ledger"], order_by="started_at desc",
                           limit_page_length=1)
    if not found:
        return [], {doc_id: "not_started" for doc_id in ids}
    plan = found[0]
    stopped = _stopped_at(row)
    if stopped and plan.started_at and frappe.utils.get_datetime(stopped) >= _to_utc(plan.started_at):
        return [], {doc_id: "stopped" for doc_id in ids}
    if not _same_ledger(row.project, _ledger(row)[0], getattr(plan, "ledger", "")):
        return [], {doc_id: "ledger_changed" for doc_id in ids}  # B5：开始之后换了本对话账套
    allowed = set(json.loads(plan.started or "[]"))
    return [doc_id for doc_id in ids if doc_id in allowed], {doc_id: "not_in_plan" for doc_id in ids if doc_id not in allowed}


PERMIT_NOTES = {
    "not_started": ("Nothing was pushed: writing starts only from a plan the user agreed to. Call pearnly_write_plan, say "
                    "it back in one sentence and wait for the user's reply, then pearnly_write_start."),
    "not_in_plan": ("Not pushed: this document is not in the plan the user agreed to. Make a new plan that includes it "
                    "and say it back again."),
    "stopped": "Not pushed: the user stopped. Tell the user how many were written before the stop and which were not.",
    "ledger_changed": ("Not pushed: this conversation's account set changed after the plan started. Make a new plan, "
                       "which writes into the account set the conversation has now, and say it back again."),
}


# ── 事件 ─────────────────────────────────────────────────────────────────────
def event(doc) -> dict:
    """一份计划 → 本站事件（编号带状态：同一份计划状态变了是新的一条，页面按编号去重）。"""
    count = len(json.loads(doc.documents or "[]"))
    return {"id": f"pplan_{doc.name}_{doc.status}", "type": TYPE, "plan": doc.name, "status": doc.status, "count": count,
            "processed_at": _iso(doc.modified)}


def _iso(moment) -> str:
    return _to_utc(moment).isoformat(timespec="milliseconds") + "Z" if moment else ""


def _announce(doc) -> None:
    from pearnly_core.assistant import contracts

    try:
        frappe.publish_realtime(contracts.REALTIME_EVENT, {"session_id": doc.session_id, "event": event(doc)},
                                user=doc.user, after_commit=True)
    except Exception:
        pass


def feed(session_id: str, since=None) -> list:
    """这段对话的计划事件（整段时全部，增量时锚点之后改过的）；只给本人。读不出不挡取事件。"""
    try:
        filters = {"session_id": session_id, "user": frappe.session.user}
        if since is not None:
            filters["modified"] = [">=", since]
        rows = frappe.get_all(DOCTYPE, filters=filters, fields=["name", "status", "documents", "modified"],
                              order_by="modified asc", limit_page_length=50)
        return [event(row) for row in rows]
    except Exception:
        frappe.log_error(title="Assistant write plan feed failed")
        return []


def forget(session_id: str) -> None:
    """删对话时一起删。"""
    frappe.db.delete(DOCTYPE, {"session_id": session_id})


# ── 工具 ─────────────────────────────────────────────────────────────────────
def tool_plan(tool_input) -> str:
    return json.dumps(make(tool_input), ensure_ascii=False, default=str)


def tool_start(tool_input) -> str:
    return json.dumps(start(tool_input), ensure_ascii=False, default=str)
