"""执行一次自定义工具调用（ADR-019）。

推送线程（`relay`）一看到智能体停下来等工具结果，就在服务端直接执行，不靠页面开着；页面的 `run_tool`
只作兜底。两边共用这里：按调用编号在 `Pearnly Assistant Tool Run` 登记（唯一），同一次调用只执行一遍。
工具里要等别处结论的（例如推送后等写账结果）只在推送线程里等（`may_wait`），别的执行处立刻返回。
工具一律以会话主人的身份执行（权限、租户、套账与数据范围沿用各产品自己的校验）；意外出错也要回一个错误结果，
不能让会话一直停在等待里。

锁与快照（第 11 轮重测 A 段：点「允许」后立刻点停止，停止必报 500 QueryDeadlockError）：站点库是 MariaDB 11.8，
REPEATABLE READ 加快照隔离——一个事务改（或锁定读）一条在它的读快照之后被别处提交改过的行，报 1020（Frappe 抛
QueryDeadlockError），不是等锁。停止的请求一开头读会话行就有了快照，交引擎「打断」要几百毫秒，这期间点「允许」的请求
把那条执行记录抢成 running 并提交；停止再按旧快照找到它「还在等」、去改它，就撞 1020。所以这里改执行记录的几处都先结束
调用方的读快照（调用方此前只读、或每步都已提交），并且：
- 作废（`cancel_waiting`）每条一个短事务，第一句就是 `FOR UPDATE SKIP LOCKED` 的当前读：正被点「允许 / 拒绝」抢占、
  锁着的跳过，不等锁；改过的照当前状态不再算在等；个别仍撞 1020 / 死锁的回滚跳过（推送线程收尾时还会再作废一次）。
- 抢占（`decide`）先结束快照再读、再改；仍撞上就算没抢到（回此刻状态），不报 500。
- 执行（`_finish`）工具自己写的表先提交，再单独一个短事务写执行记录：执行记录的行锁不和工具的锁同时拿着。
各处每次只锁一条执行记录、拿到就提交，推送线程记会话行（`relay`）也是一次一行、锁不到就跳过，彼此没有交叉等待。
"""
import json
from datetime import datetime, timezone

import frappe

from pearnly_core.transaction import snapshot
from frappe import _

from pearnly_core.assistant import ask, contracts, engine, tools, waits
from pearnly_core.transaction import conflicts

TOOL_RUN = "Pearnly Assistant Tool Run"
LANG_TTL = 30 * 86400
WORK_RUNS = 200  # 接续时回看最近这么多次调用，凑工作清单
# 点了「拒绝」交回模型的指令：只给模型读（tool_result 的 instruction），不是界面文案，不经 _()
DENIED_INSTRUCTION = ("The user chose Deny: nothing was done. Say in one short line in the user's language that it was "
                      "not done and what stays as it was; do not mention the system, a confirmation or a refusal. "
                      "Do not try it again unless the user asks.")
# 会话主人已停用时交回模型的结果（`owner_disabled`）：只给模型读，不经 _()（主人已登录不了，对话页也不会再打开）
# 工具不属于这段会话的模式（直写 / 代录，工具声明的 ``modes``）：只给模型读，不经 _()（11-05 测试机：代录会话里 CC 调了直写推送）
WRONG_MODE = {
    # 11-08 生产：CC 把「operator」这类词照着转述给了用户。说明里只写下一步，不给内部名词（工具清单本来就按模式给，这里是兜底）
    "operator": json.dumps({"status": "failed", "reason": "wrong_mode", "instruction":
                            "Not available in this conversation. Documents here are entered by the write plan: make it, "
                            "say it back and start it once the user agrees (pearnly_write_plan, pearnly_write_start). "
                            "Do not name tools, modes or this refusal to the user."}),
    "chat": json.dumps({"status": "failed", "reason": "wrong_mode", "instruction":
                        "Not available in this conversation. Tell the user in plain words what you can do here, without "
                        "naming tools, modes or this refusal."}),
}
SESSION = "Pearnly Assistant Session"
OWNER_DISABLED = json.dumps({"status": "failed", "reason": "user_disabled",
                             "instruction": "The account that owns this conversation is disabled. Do not call tools again."})


def _lang_key(conversation: str) -> str:
    return f"pearnly_assistant:lang:{conversation}"


def remember_lang(conversation: str) -> None:
    """用户发消息时记下对话的界面语言：推送线程、引擎回调的后台任务里执行工具没有这个请求，要按它翻译工具结果
    （2026-10-11 测试：后台执行时按站点默认泰文出结果，中文提问被答成泰文）。"""
    from pearnly_core.execution import state as pearnly_state

    if getattr(frappe.local, "lang", None):
        pearnly_state.store().set_value(_lang_key(conversation), frappe.local.lang, expires_in_sec=LANG_TTL)


def remember_turn_language(conversation: str, name: str) -> None:
    """用户这句话判出的语言（`contracts.message_language`）记成这段对话这一轮的语言：工具结果的 ``reply_language`` 跟着它
    （11-10 S6）；判不出给空串，清掉上一轮的，工具结果回到界面语言。记不上（缓存一时不可用）只记一行，消息照发。"""
    try:
        from pearnly_core.execution import state as pearnly_state

        pearnly_state.store().set_value(_turn_key(conversation), str(name or ""), expires_in_sec=LANG_TTL)
    except Exception as err:
        print(f"assistant turn language {conversation}: {type(err).__name__}", flush=True)


def turn_language(conversation: str) -> str:
    """这一轮的语言（`remember_turn_language` 记的）；没记着、读不到回空串（调用方用界面语言）。"""
    try:
        from pearnly_core.execution import state as pearnly_state

        return pearnly_state.store().get_value(_turn_key(conversation), use_local_cache=False) or ""
    except Exception as err:
        print(f"assistant turn language {conversation}: {type(err).__name__}", flush=True)
        return ""


def _turn_key(conversation: str) -> str:
    return _lang_key(conversation) + ":turn"


def conversation_lang(conversation: str) -> str:
    """用户最近一次发消息时对话页的界面语言（`remember_lang` 记的，留 `LANG_TTL`）；没记着给空串。"""
    from pearnly_core.execution import state as pearnly_state

    return pearnly_state.store().get_value(_lang_key(conversation), use_local_cache=False) or ""


def interface_language(conversation: str, user: str | None = None) -> str:
    """CC 回复与侧栏标题用的语言名（`contracts.title_language`）：用户最近一次发消息时对话页的界面语言
    （`remember_lang`）；没记着用会话主人（缺省当前用户）的账号语言；都不认得用英文。"""
    return contracts.title_language(conversation_lang(conversation),
                                    frappe.db.get_value("User", user or frappe.session.user, "language"))


def _use_lang(conversation: str) -> None:
    lang = conversation_lang(conversation) or frappe.db.get_value("User", frappe.session.user, "language")
    if lang:
        from pearnly_core.execution import language

        # Frappe 16 在后台任务里第一次翻译时会按任务用户重设语言：标成已定（`execution.language`）
        language.settle(lang)


def fresh():
    """推送线程一轮里连着执行多次工具，用的是同一个 Frappe 上下文：读过的缓存（`frappe.local.cache`）和数据库快照会一直
    停在第一次读到的样子。每次执行工具、工具里每次重新查进度前都要清掉（2026-10-10 测试：对账 9 秒就做完，工具却一直读到
    「排队中」，智能体在沙箱里 sleep 干等）。"""
    snapshot.fresh("toolrun.fresh")
    cache = getattr(frappe.local, "cache", None)
    if isinstance(cache, dict):
        cache.clear()


def owner_disabled() -> bool:
    """会话主人已停用（User.enabled 为 0）。工具一律以会话主人的身份执行：推送线程（`relay`）与引擎回调（`webhook`）在后台
    `frappe.set_user(主人)` 后执行，不经网页登录那道关，主人被停用后照样会替他执行 —— 每次执行前现读一次（不走缓存）。"""
    return not frappe.db.get_value("User", frappe.session.user, "enabled")


def execute(conversation: str, remote: str, call: dict) -> str:
    """执行 `call`（一条 `agent.custom_tool_use` 事件）并把结果交回引擎。返回 done / error / running（别处已在执行）
    / awaiting_approval（要用户在对话里点「允许」，`decide`）。会话主人已停用：不执行、不出卡片，按出错交回（`owner_disabled`）。"""
    use_id = contracts.event_id(call.get("id"))
    # 先结束调用方的读快照（推送线程、页面兜底、引擎回调此前都只读或已提交）：推送线程与页面兜底同时登记同一次调用时，
    # 旧快照里插入撞上对方刚提交的那条会报 1020 而不是重复（同下面按重复处理）
    snapshot.fresh("toolrun.execute")
    gated = tools.needs_approval(call.get("name"), call.get("input"))
    asked = gated  # 要「允许」的工具（被拒时结果带「没问过用户」的标记）
    refused = OWNER_DISABLED if owner_disabled() else (
        _wrong_mode(conversation, call.get("name")) or (_refused_before_card(conversation, call) if gated else None))
    gated = gated and not refused
    tool_input = call.get("input") or {}
    prepared = None
    if gated:
        # 出卡前由服务端准备卡的工具（引导卡 ``pearnly_guide``，`tools.prepare`）：卡存成这次调用的输入；不用问就不出卡、直接交回结果
        try:
            prepared = _prepare_before_card(conversation, call)
        except Exception as exc:  # noqa: BLE001 — 准备卡出错：不出卡，按出错交回模型（同出卡前核对拒绝）
            frappe.db.rollback()
            frappe.clear_messages()
            frappe.log_error(title="Assistant card preparation failed")
            refused, gated = json.dumps({"status": "failed", "reason": type(exc).__name__}), False
        if prepared and "input" in prepared:
            tool_input = prepared["input"]
        elif prepared and "result" in prepared:
            gated = False
    try:
        run = frappe.get_doc({"doctype": TOOL_RUN, "tool_use_id": use_id, "session_id": conversation,
                              "user": frappe.session.user, "tool": call.get("name") or "",
                              "status": "awaiting_approval" if gated else "running",
                              "tool_input": json.dumps(tool_input, ensure_ascii=False, default=str)})
        run.insert(ignore_permissions=True)
        frappe.db.commit()
    except (frappe.DuplicateEntryError, frappe.UniqueValidationError, frappe.QueryDeadlockError):  # conflict-ok: 插入抢占：同号并发插入只会撞唯一键或死锁，插入没有保存前比对
        # 推送线程与页面兜底同时到：唯一字段冲突在 Frappe 里以 UniqueValidationError 抛出并顺手 msgprint，
        # 那条提示要清掉，否则会跟着页面的请求弹到对话页顶上（2026-10-10 测试：「Tool Use ID必须是唯一的」）。
        frappe.db.rollback()
        frappe.clear_messages()
        # 等「允许」的要告诉页面（重开页面也要把按钮补上）；其余在执行或已执行
        waiting = frappe.db.get_value(TOOL_RUN, {"tool_use_id": use_id, "session_id": conversation}, "status")
        return "awaiting_approval" if waiting == "awaiting_approval" else "running"
    if gated:
        return "awaiting_approval"
    if prepared and "result" in prepared:
        # 全部已定、不用问：不出卡，结果照常交回（不是出错）
        text = str(prepared["result"])
        engine.adapter().post(remote, [contracts.tool_result(use_id, _with_language(conversation, text), False)])
        frappe.db.set_value(TOOL_RUN, run.name, {"status": "done", "result": text[:60000]})
        frappe.db.commit()
        _publish_run(conversation, use_id, "done")
        return "done"
    if refused:
        # 出卡片前就核出要拒绝（或会话主人已停用）：不执行工具，把拒绝结果交回模型（按出错），同样留记录。要「允许」的工具结果带上
        # 没问过用户的标记（`tools.not_asked`），对话页重开时才分得清它和点了「允许」后没做成的
        if asked:
            refused = tools.not_asked(refused)
        engine.adapter().post(remote, [contracts.tool_result(use_id, _with_language(conversation, refused, True), True)])
        frappe.db.set_value(TOOL_RUN, run.name, {"status": "error", "result": refused[:60000]})
        frappe.db.commit()
        return "error"
    return _finish(conversation, remote, run.name, use_id, call.get("name"), call.get("input"))


def forget(conversation: str) -> None:
    """删对话时一起删（用户 12-26）。还在跑、挂着等的照删：工具照常做完，只是没地方记；挂着的不再交回。"""
    if conversation:
        frappe.db.delete(TOOL_RUN, {"session_id": conversation})


PRUNE_BATCH = 500
PRUNE_ROUNDS = 20


def prune() -> None:
    """每天：对话已经不在、一天没动过的执行记录删掉（以前删对话没带走的，和删完之后迟到的调用又写进来的）。删不完明天接着删。"""
    cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), days=-1)
    for _round in range(PRUNE_ROUNDS):
        frappe.db.commit()
        gone = frappe.db.sql(  # loop-query: 分批，最多 PRUNE_ROUNDS 批
            f"""SELECT t.name FROM `tab{TOOL_RUN}` t LEFT JOIN `tab{SESSION}` s ON s.session_id = t.session_id
            WHERE s.name IS NULL AND t.modified < %s LIMIT {PRUNE_BATCH}""", (cutoff,), pluck=True)
        if gone:
            frappe.db.delete(TOOL_RUN, {"name": ("in", gone)})  # loop-query: 同上
        frappe.db.commit()
        if len(gone) < PRUNE_BATCH:
            return


def session_mode(conversation: str) -> str:
    """这段会话是代录（挂着代录任务）还是直写（同 `sessions` 列表里的 mode）。"""
    return "operator" if frappe.db.get_value(SESSION, {"session_id": conversation}, "operator_task") else "chat"


def _wrong_mode(conversation: str, name) -> str | None:
    """工具声明了 ``modes`` 而这段会话的模式不在其中：不出卡片、不执行，拒绝结果交回模型（服务端拦，不靠提示词）。"""
    mode = session_mode(conversation)
    return None if tools.mode_allowed(name, mode) else WRONG_MODE[mode]


def _refused_before_card(conversation: str, call: dict) -> str | None:
    """要「允许」的调用出卡片前的核对（`tools.refusal`），同卡片预览按这段对话现算（产品工具缺省取本对话挂的公司等）。"""
    before = getattr(frappe.local, "pearnly_assistant", None)
    frappe.local.pearnly_assistant = {**(before or {}), "session_id": conversation}
    try:
        # 撞 1020 / 1213（产品核对里加锁读连接行时心跳刚改过它）整笔回滚重来：这里在 `execute` 开头回滚之后、插执行记录之前，只读，
        # 重来不丢任何写入、不重发任何东西（11-16，conflicts.retried）
        return conflicts.retried(tools.refusal, call.get("name"), call.get("input"))
    finally:
        frappe.local.pearnly_assistant = before


GUIDE_TOOL = "pearnly_guide"  # 引导卡（`guide_tool.TOOL`）


def _prepare_before_card(conversation: str, call: dict) -> dict | None:
    """出卡前准备卡（`tools.prepare`），同 :func:`_refused_before_card` 按这段对话现算（共用规则在 CC 对话里走引导口径）。"""
    if not tools.prepares(call.get("name")):
        return None
    before = getattr(frappe.local, "pearnly_assistant", None)
    frappe.local.pearnly_assistant = {**(before or {}), "session_id": conversation}
    _use_lang(conversation)  # 卡上的题目、选项、说明由服务端按这段对话的语言出（同工具执行，`_finish`）
    try:
        # 出卡前准备（引导卡：写账前置判定 `write_precheck.card`，Cowork 推送准备里加锁读连接行）撞 1020 / 1213 整笔回滚重来：
        # 只读、在插执行记录之前，重来不丢写入、不重发（11-16 实验栈与 11-08 生产同一类；网页那条 `write_precheck.api.check` 已有重试）
        return conflicts.retried(tools.prepare, call.get("name"), call.get("input"))
    finally:
        frappe.local.pearnly_assistant = before


def decide(conversation: str, remote: str, use_id: str, allow: bool, answers=None) -> str:
    """用户在对话里对一次要授权的工具调用点了「允许 / 拒绝」：允许就以本人身份执行，拒绝就告诉智能体没得到同意。
    只认本对话、本人、还在等的那一次；授权只管这一次调用，不延续到下一次。

    通用提问工具 ``ask_user``（`ask`）：「允许」带着 ``answers``（卡片上的作答），不执行工具，答案就是结果；关掉卡片（拒绝）每题算跳过。
    答案对不上题目抛 `ask.AnswerError`（先核、再抢占，答错不占掉这张卡片）。"""
    # 先结束请求开头的读快照（`sessions.confirm` 此前只读）：同一刻点了停止、刚被作废的这一条，按旧快照还「在等」，
    # 一改就撞 1020（见文件头）
    snapshot.fresh("toolrun.decide")
    name = frappe.db.get_value(TOOL_RUN, {"tool_use_id": use_id, "session_id": conversation,
                                          "user": frappe.session.user, "status": "awaiting_approval"}, "name")
    if not name:
        return "not_waiting"
    asked = None
    tool_name = frappe.db.get_value(TOOL_RUN, name, "tool")
    if tool_name == ask.TOOL:
        tool_input = json.loads(frappe.db.get_value(TOOL_RUN, name, "tool_input") or "{}")
        asked = ask.result(tool_input, answers) if allow else ask.skipped(tool_input)
    elif tool_name == GUIDE_TOOL:
        from pearnly_core.assistant import guide_tool  # 用到时才导入（它连着写账判定那一串）

        # 引导卡（`guide_tool`）：先核答案（对不上卡抛 ask.AnswerError，不占掉卡片）；抢到这张卡之后才记（见下）
        guide_input = json.loads(frappe.db.get_value(TOOL_RUN, name, "tool_input") or "{}")
        guide_rows = guide_tool.check(guide_input, answers) if allow else None
    # 抢占：同一次点击重复到达、两个页面同时点，只有一个能把状态从等待改走。只锁这一条、改完马上提交（作废那边锁着时
    # 它是一条一个短事务，等不了多久；它见到这条被锁就跳过，不会反过来等这里）
    # 同时改 modified：增量补拉按「锚点之后改过的」带回执行记录（`sessions._run_rows`）
    try:
        frappe.db.sql(f"UPDATE `tab{TOOL_RUN}` SET status=%s, modified=%s WHERE name=%s AND status='awaiting_approval'",
                      ("running" if allow else "denied", frappe.utils.now(), name))
        claimed = frappe.db._cursor.rowcount == 1
        frappe.db.commit()
    except frappe.QueryDeadlockError:  # conflict-ok: 带条件的 UPDATE 抢占（rowcount 判输赢），没有保存前比对
        # 读到之后、改之前别处刚改过它（作废、别的页面点了）：算没抢到，调用方回此刻的状态
        frappe.db.rollback()
        return "not_waiting"
    if not claimed:
        return "not_waiting"
    if tool_name == GUIDE_TOOL:
        from pearnly_core.assistant import guide_tool

        # 记答案按这段对话现算（共用规则在 CC 对话里走引导口径）
        before = getattr(frappe.local, "pearnly_assistant", None)
        frappe.local.pearnly_assistant = {**(before or {}), "session_id": conversation}
        try:
            # 记答案（写账前置判定的记住，产品里可能加锁读连接行）撞 1020 / 1213 整笔回滚重来：「抢到这次作答」已在上面提交，
            # 回滚的只是这次还没提交的记答案；推送等提交后的动作随回滚一起清掉（`db.rollback` 重置 after_commit），不会重发
            asked = conflicts.retried(guide_tool.result, guide_input, guide_rows) if allow else guide_tool.skipped(guide_input)
        finally:
            frappe.local.pearnly_assistant = before
    if asked is not None:
        # 提问卡片答完（或关掉）：答案落进执行记录（重开、换设备照它定下卡片），经 user.custom_tool_result 交回模型
        frappe.db.set_value(TOOL_RUN, name, {"status": "done", "result": asked[:60000]})
        frappe.db.commit()
        _publish_run(conversation, use_id, "done")
        _hand_back(conversation, remote, use_id, asked, False)
        return "done"
    _announce(conversation, use_id, allow)
    if not allow:
        # 带上 status: denied（不随语言变）：对话页重开时照它认出这一步被拒绝、没做，步骤不写成做完的说法（第 8 轮测试机）。
        # message 是步骤详情里给用户看的（术语表，按用户语言）；给模型的指令另放 instruction，不经 _()，对话页不显示（step-detail）
        text = json.dumps({"status": "denied", "message": _("assistant.tool.declined"),
                           "instruction": DENIED_INSTRUCTION}, ensure_ascii=False)
        frappe.db.set_value(TOOL_RUN, name, "result", text)
        frappe.db.commit()
        _publish_run(conversation, use_id, "denied")
        _hand_back(conversation, remote, use_id, text, False)
        return "denied"
    run = frappe.db.get_value(TOOL_RUN, name, ["tool", "tool_input"], as_dict=True)
    return _finish(conversation, remote, name, use_id, run.tool, json.loads(run.tool_input or "{}"))


# 卡片（提问卡、「允许 / 拒绝」卡）挂着时用户没点卡片、直接在输入框里发了消息（`sessions.send`）：随那条消息带给模型的一句。
# 只给模型读，不经 _()
TYPED_INSTEAD_NOTE = (
    "Before this message a card was waiting for the user (a question card or an Allow / Deny card). They did not answer "
    "or allow it; they typed this message instead, so the waiting step was cancelled and nothing was run. Read this "
    "message as their reply to that card: do not ask the same question again unless the message leaves it open, and "
    "do not retry the cancelled step unless they ask.")


def waiting(conversation: str) -> bool:
    """本人这段对话此刻有没有卡片在等（提问卡、「允许 / 拒绝」卡，执行记录 awaiting_approval）。只读一次，不提交不回滚
    （发消息的请求此前可能已有没提交的写入：代录会话第一句开远端会话、接续新一段）。"""
    return any(run.user == frappe.session.user for run in frappe.db.sql(
        f"SELECT name, tool_use_id, user FROM `tab{TOOL_RUN}` WHERE session_id=%s AND status='awaiting_approval'",
        (conversation,), as_dict=True))


def waiting_tools(conversation: str) -> set:
    """本人这段对话此刻在等的卡片是哪几种工具（``ask_user`` 是提问卡，其余是「允许 / 拒绝」卡）。只读。"""
    return {run.tool for run in frappe.db.sql(
        f"SELECT tool, user FROM `tab{TOOL_RUN}` WHERE session_id=%s AND status='awaiting_approval'",
        (conversation,), as_dict=True) if run.user == frappe.session.user}


def cancel_waiting(conversation: str) -> int:
    """这一轮已经结束（点了停止、出错收尾、会话终止）：本对话还在等「允许」的调用都标成 cancelled。引擎不再等这些结果，
    别的设备上没刷新的旧卡片事后点「允许」也不会执行（`decide` 只认 awaiting_approval）。返回改了几条。
    改成了的推执行记录（`_publish_run`），别的设备上还挂着的卡片当场写「已取消」。

    只处理此刻真在等的（见文件头「锁与快照」）：先结束调用方的读快照（`sessions.interrupt` 此前只读、推送线程每步都已
    提交），读出候选后每条一个短事务——第一句 `FOR UPDATE SKIP LOCKED` 当前读：同一刻正被点「允许 / 拒绝」抢占、锁着的
    跳过（归那边），已不在等的不算；个别仍撞 1020 / 死锁的回滚跳过。不等锁，也不会让调用方报错。"""
    snapshot.fresh("toolrun.cancel_waiting")
    runs = frappe.db.sql(f"SELECT name, tool_use_id, user FROM `tab{TOOL_RUN}` WHERE session_id=%s "
                         "AND status='awaiting_approval'", (conversation,), as_dict=True)
    snapshot.fresh("toolrun.cancel_waiting")  # 候选读完就结束这份快照：下面每条从当前读开始
    changed = []
    now = frappe.utils.now() if runs else None
    for run in runs:
        try:
            free = frappe.db.sql(f"SELECT name FROM `tab{TOOL_RUN}` WHERE name=%s AND status='awaiting_approval' "
                                 "FOR UPDATE SKIP LOCKED", (run.name,))
            hit = False
            if free:
                frappe.db.sql(f"UPDATE `tab{TOOL_RUN}` SET status='cancelled', modified=%s "
                              "WHERE name=%s AND status='awaiting_approval'", (now, run.name))
                hit = frappe.db._cursor.rowcount == 1
            frappe.db.commit()
        except frappe.QueryDeadlockError:  # conflict-ok: 带条件的 UPDATE 抢占（rowcount 判输赢），没有保存前比对
            frappe.db.rollback()
            continue
        if hit:
            changed.append(run)
    for run in changed:
        _publish_run(conversation, run.tool_use_id, "cancelled", run.user)
    # 挂着等后台结论的（`waits`）同样作废：引擎不再等它，之后那件事结束了也不再交回
    return len(changed) + waits.quietly("Assistant wait cancel failed", waits.cancel, conversation)


def _announce(conversation: str, use_id: str, allow: bool) -> None:
    """回答落库后马上推给会话主人自己的房间（`contracts.answer_event`），不等工具执行完：别的设备上开着同一段对话的卡片
    1–2 秒内换成点完的样子（第 10 轮 C22）。推不出去不影响这次回答，那边照旧等结果或补拉。"""
    try:
        event = contracts.answer_event(use_id, allow, datetime.now(timezone.utc).isoformat())
        frappe.publish_realtime(contracts.REALTIME_EVENT, {"session_id": conversation, "event": event},
                                user=frappe.session.user)
    except Exception as err:
        print(f"assistant answer {conversation}: {type(err).__name__}", flush=True)


def _publish_run(conversation: str, use_id: str, status: str, user: str | None = None, settled: bool = False,
                 waiting: bool = False) -> None:
    """执行记录的状态变了（执行完 / 出错、拒绝、作废，`contracts.tool_run_event`）：推给会话主人自己的房间，开着这段对话的
    设备当场按本站记录定下那张卡（第 11 轮 A 段）。推不出去不影响主流程：那边重开、补拉时随事件并进来（`sessions.events`）。"""
    try:
        event = contracts.tool_run_event(use_id, status, datetime.now(timezone.utc).isoformat(), settled=settled,
                                         waiting=waiting)
        frappe.publish_realtime(contracts.REALTIME_EVENT, {"session_id": conversation, "event": event},
                                user=user or frappe.session.user)
    except Exception as err:
        print(f"assistant tool run {conversation}: {type(err).__name__}", flush=True)


def _with_language(conversation: str, text: str, is_error: bool = False) -> str:
    """交回模型的结果最前面带上界面语言（`contracts.reply_language`）：CC 在几次工具之间写的话也按它说，不照抄结果里的英文提示
    （10-19 lab）。语言读不到（缓存、库一时不可用）就原样交回：结果不能因此交不回去。"""
    try:
        language = turn_language(conversation) or interface_language(conversation)
    except Exception as err:
        print(f"assistant tool result language {conversation}: {type(err).__name__}", flush=True)
        return text
    return contracts.reply_language(text, language, is_error)


def _hand_back(conversation: str, remote: str, use_id: str, text: str, is_error: bool) -> None:
    """把这次调用的结果交回引擎。执行记录已经先落库：交不回去（多半是这一轮已被停止，引擎已代发中断结果、不再收这次的结果）
    不再抛给调用方——工具确实执行过，点「允许」的请求不报 500、卡片照本站记录写（第 11 轮 A2）。只记类型，内容不进日志。"""
    try:
        engine.adapter().post(remote, [contracts.tool_result(use_id, _with_language(conversation, text, is_error), is_error)])
    except Exception as err:
        print(f"assistant tool result {conversation}: {type(err).__name__}", flush=True)


def _input(text) -> dict:
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def work_list(conversation: str) -> str:
    """这段对话（全部分段，记录按对话编号登记）调用过的工具与关键参数，新 → 旧：接续新上下文时带给智能体
    （`contracts.work_list`），它才知道在做什么、要最新结果时再调一次。"""
    runs = frappe.get_all(TOOL_RUN, filters={"session_id": conversation, "user": frappe.session.user},
                          fields=["tool", "tool_input", "status"], order_by="creation desc", limit=WORK_RUNS)
    return contracts.work_list({"tool": run.get("tool"), "input": _input(run.get("tool_input")),
                                "status": run.get("status")} for run in runs)


def last_answers(conversation: str) -> list[str] | None:
    """本人在这段对话里最近一张提问卡（``ask_user``）上选的与打的字（`ask.picked`）；最近那张还没答、被关掉（每题跳过）、
    或这段对话没出过提问卡回 None。给「只认用户自己选的」那几处核对用（`sessions.file_chosen`），CC 自己说的不算。"""
    runs = frappe.get_all(TOOL_RUN, filters={"session_id": conversation, "user": frappe.session.user, "tool": ask.TOOL},
                          fields=["status", "result"], order_by="creation desc", limit=1)
    if not runs or runs[0].get("status") != "done":
        return None
    return ask.picked(runs[0].get("result")) or None


def may_wait() -> bool:
    """这次执行能不能在工具里有界地等一会儿别处的结论（例如推送后等写账结果，用户 2026-10-13 第 9 条）：只有推送线程
    （`relay`）能等 —— 那是本轮对话专有、以等网络为主的线程，等着不占别人的名额。网页请求（页面兜底 `run_tool`、点「允许」）
    占的是网页进程的请求线程，引擎回调排的后台任务（`webhook`）占的是 long 队列的进程，都是全站共用的，工具要立刻返回。"""
    return getattr(frappe.local, "request", None) is None and getattr(frappe.local, "job", None) is None


def _finish(conversation, remote, run_name, use_id, tool, tool_input) -> str:
    # 工具要用到的对话信息（例如取本对话的附件原件，`files.attachment`）、能不能等（`may_wait`）与这次调用的编号（当场等时按它
    # 报进度，`waits.report`）；工具函数本身只收模型给的参数。
    frappe.local.pearnly_assistant = {"session_id": conversation, "may_wait": may_wait(), "tool_use_id": use_id}
    fresh()
    _use_lang(conversation)
    wait = None
    try:
        # 点「允许」之后、执行之前主人被停用了（或推送线程、引擎回调替已停用的主人执行）：不执行，按出错交回
        text, is_error = (OWNER_DISABLED, True) if owner_disabled() else tools.run(tool, tool_input)
        wait = None if is_error else waits.requested()
    except Exception:
        frappe.db.rollback()
        frappe.log_error(title="Assistant tool failed")
        text, is_error = _("The tool failed. Try again later."), True
    finally:
        frappe.local.pearnly_assistant = None
    status = "error" if is_error else "done"
    # 工具自己写的先提交，执行记录另起一个短事务写：这一条的行锁不和工具拿着的锁同时持有（见文件头「锁与快照」）
    frappe.db.commit()
    if wait:
        # 工具要等后台的事有结论再交（`waits`，例如识别还没完）：执行记录照旧 running、记下等什么，这次不交回引擎；
        # 那件事结束、用户又发消息、到上限、点停止时由 `waits` 交回或作废。结果文本先存着，必须交回时就交它。
        frappe.db.set_value(TOOL_RUN, run_name, "result", text[:60000])
        waits.hold(run_name, remote, wait)
        frappe.db.commit()
        # 挂着：模型这时不在工作，对话页算空闲（只显示发送、状态行照常显示进度），推给它当场换过来
        _publish_run(conversation, use_id, "running", waiting=True)
        waits.announce(run_name)
        return "running"
    # 留记录：谁（user）、何时（modified）、调了什么（tool / tool_input）、结果（result，含改后的状态）。先落库、推给对话页，
    # 再交回引擎：执行过就以本站记录为准，交回失败（这一轮已被停止）也不丢（第 11 轮 A2：工具已执行，记录却一直停在 running）
    frappe.db.set_value(TOOL_RUN, run_name, {"status": status, "result": text[:60000]})
    frappe.db.commit()
    _publish_run(conversation, use_id, status)
    _hand_back(conversation, remote, use_id, text, is_error)
    return status
