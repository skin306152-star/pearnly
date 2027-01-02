"""LINE 识别完：先把这张票要人定的题问完，最后才出卡（用户 11-19「所有问题问完 … 然后保存编辑或者取消，一气呵成」；评估
``docs/work/2026-11-19-line-ask-all-before-card-评估.md`` 第 1、3、4、7、10 节）。

一张票 = 一条识别记录。推往第三方账本（Express / MR.ERP）的票依次：

0. 开头这段：账套组与对方档（同税号在 Express 里有几个客户 / 供应商档时的「客户编号 / 供应商编号」，12-14 用户：它是这张票的
   主档，先于存货问；同 CC 卡的顺序）：共用出题器只出这一段（``line_ask.enqueue(head=True)``）；没有题直接往下；
1. 按行追问（`line.items`：新物料怎么处理；有「全部新建 / 全部记费用」一次答完整张）；
2. 写账前置判定剩下的题（账套、存货科目组、多仓账套逐行选仓、Express 对应项、现 / 赊……）：共用出题器 `pearnly_core.write_precheck.line_ask`，判定与记答同
   CC 卡片（产品钩子 ``pearnly_write_precheck`` → `assistant.precheck_source`）；票归哪家公司、每题开头那行经
   `assistant.precheck_source.line_ticket`（line → assistant 只经这一个函数）。推荐项排第一个按钮，点了才算。
   归不上公司主档的票，判定先问「写进哪本账套」（选了按那本建 / 认主档），再问剩下的；一本可选的都没有只回一句事实、不出卡；
3. 出卡（`line.cards`，保存 / 编辑 / 取消），卡上列答过的结果。

「仅识别」的票、没有题的票直接出卡（「仅识别」的也进同一个排队，标 ``plain``、不问题，好按页出）。一批几张逐张问完、逐张出卡；答题中又来新票排在后面，答案只记给当前这一张，不串单。
提问里点「取消」= 卡片「取消」（`line.save.drop` → `card_save.cancel`），回「已取消」，接着问排着的下一张。
进度存在本人的 LINE 会话里（与上传前的选择同一个会话、30 分钟，键 :data:`TICKETS` 与两个出题器各自的键）。会话过期、换成别的流程时，
没出卡的票留在共用名单里（`pearnly_core.line_ui.waiting`，12-22，同 ERP）：下次有动作回话末尾带「还有 N 张」+【继续】（:func:`reattach`），
点了、或点了旧按钮，就从没出卡的那一张重新开始问；一张都没有才回「此选项已失效」（票照常在网页列表里）。判定出错的票不问，直接出卡（卡上保存照现有兜底停下回原因）。
LINE 一次回复最多 5 条：排着的卡装到这一页放不下就停，最后一条是「还有 N 张」+【继续】（共用 `pearnly_core.line_ui.more.fill`，同 ERP；
每张按真实条数装，装不下那一张的消息留到下一页最前面，会话里的 ``carry``），点了用那次点击的回复令牌放下一页，不走计费推送（12-18 用户「按不产生额度做，尽量做成触发式」）。有题在等答时停在题上、题是最后一条，
不出【继续】，排着的等答完再出；这时点旧的【继续】回「此选项已失效」并重带这道题。
科目表还在读（12-03 E11-B：判定是「等电脑读科目表」时原来整张跳过出题、直接出卡）：问完时出题器交回 ``waiting``，先说那句原因（产品
已翻好的「正在读取…」）、不出卡，挂在这条连接读完上（`line_receipt.watch`，主题同 `line.save`）；读完接着问剩下的题再出卡。每张只等
一次；没被叫醒的，这个人下次在 LINE 里有动作时放出来照出卡（:data:`READ_FALLBACK`）。
LINE 的快捷回复只挂在最后一条消息上：有题在等答时，这次要发的最后一条不是带按钮的题（旧按钮无效、打了与答题无关的字），
就在后面重带当前这道题（记在票上的 ``prompt``，原样重发、按钮照样有效；ERP 11-19 真机：排队那句把题的按钮顶掉了）。
新票排队时不重发整道题：回一句「排队中」、按钮挂在这句上（12-24 D-74：一次发 4 张，第一道题连出 4 遍）。
"""
import time

import frappe
from frappe import _

from pearnly_core import line, line_session
from pearnly_core.line_ui import more as line_more, question
from pearnly_core.write_precheck import line_ask

from pearnly_cowork.line import flow, items

TICKETS = "tickets"
READ_FALLBACK = 90  # 等科目表等了这么久还没被叫醒：这个人下次有动作时放出来照出卡（秒）
STEP = "a=precheck"  # 共用出题器的按钮（= ``line_ask.ACTION``；字面量：产品地图按它认入口）
PARTY, ITEMS, PRECHECK = "party", "items", "precheck"  # 当前这一张问到哪一段
SENT = ("pending", "success")  # 已推出去的推送状态：不再出卡（卡上「取消」也不动它们，`card_save.KEPT`）
MORE = "more"  # 「还有 N 张」的【继续】（a=cowork_item&v=more&n=剩余张数，:func:`_more`）
# 卡片「保存」时这张还有题没答、在 LINE 里接着问（D-116，:func:`ask_before_save`）：票上标 ``save``，问完不出卡，这一步照卡片「保存」
# 同一条存（`line.save.reply`）。问完的那张只在这一次处理里记在 ``frappe.local`` 上（不进会话），每个入口开头清掉
SAVING = "pearnly_cowork_line_saving"


def is_step(data) -> bool:
    """出卡前提问的按钮：共用出题器的（a=precheck）与按行追问的（a=cowork_item）。"""
    return line_ask.is_step(data) or items.is_step(data)


def _state(payload) -> dict:
    state = payload.get(TICKETS)
    if not isinstance(state, dict):
        state = payload[TICKETS] = {"current": None, "queue": []}
    state.setdefault("current", None)
    state.setdefault("queue", [])
    state.setdefault("reading", [])
    return state


def _read_key(name) -> str:
    return f"cowork:ticket-read:{name}"


def _connection(name) -> str:
    """这张票推往的连接（科目表读完按连接叫醒，同 `line.save`）。"""
    from pearnly_cowork.line import save

    return str(frappe.db.get_value(save.HISTORY, name, "push_connection") or "")


def _park(payload, ticket, facts, messages) -> bool:
    """问完时这张还在等科目表读完：先说那句原因、不出卡，挂在这条连接读完上。已等过一次、挂不上的回 False（照出卡）。"""
    from pearnly_core.line_ui import receipt as line_receipt

    state = _state(payload)
    to = state.get("to") or ""
    if ticket.get("read_once") or not to:
        return False
    from pearnly_cowork.connections import mrerp_warm

    connection = _connection(ticket["name"])
    if not connection or not line_receipt.watch(_read_key(ticket["name"]), to, topics=[f"cowork:refresh:{connection}", mrerp_warm.read_topic(connection)],
                                                 resume="pearnly_cowork.line.ask.read_done",
                                                 args={"line_user_id": to, "name": ticket["name"]}):
        return False
    ticket["read_once"], ticket["read_at"] = True, time.time()
    state["reading"].append(ticket)
    said = next((str(fact.get("reason") or "") for fact in facts if fact.get("reason")), "")
    if said:
        ticket["said"] = said[:2000]
        messages.append(_reading(state, said))
    return True


def _reading(state, said) -> dict:
    """等读取的那句 +【继续】（12-18：读完不推送，点了接着问 / 出卡；还没读完再说一次这句）。"""
    return {"type": "text", "text": said[:2000], "quickReply": line_more.quick_reply(_more_data(f"r{len(state['reading'])}"))}


def _release(payload, names=None) -> list:
    """等科目表的票放回排队最前（``names``：读完叫醒的这几张；缺省放等够了 :data:`READ_FALLBACK` 的）。回放出的票名。"""
    state = _state(payload)
    now = time.time()
    out = [ticket for ticket in state["reading"]
           if (ticket["name"] in names if names is not None else now - float(ticket.get("read_at") or 0) >= READ_FALLBACK)]
    if out:
        state["reading"] = [ticket for ticket in state["reading"] if ticket not in out]
        state["queue"] = out + state["queue"]
    return [ticket["name"] for ticket in out]


def read_done(line_user_id, name):
    """（`line_receipt` 的短任务，按发票人的身份与语言）这张等的科目表读完了：放回排队最前，不发（12-18 不推送）——本人点那句
    「正在读取…」带的【继续】（或下次有动作）时接着问、出卡。"""
    from pearnly_core.line_ui import receipt as line_receipt

    line_receipt.forget(_read_key(name))
    with line_session.serialized(line_user_id):
        payload = flow.choices(line_user_id)
        if not payload:
            return None
        if not _release(payload, [name]):
            return None
        flow.keep(line_user_id, payload)  # overwrite-ok: 本人的串行块里（line_session.serialized）读会话再写回，同 arrive
    return None


def send(line_user_id, messages, reply_token=""):
    """回给这个人：出卡已按一次回复 5 条翻页（:func:`_run`）；万一超出，由共用层每 5 条一次请求兜底（`pearnly_core.line`）。"""
    if not messages:
        return
    line.reply_or_push(line_user_id, messages, reply_token)


def _is_more(data) -> bool:
    from urllib.parse import parse_qs

    return items.is_step(data) and (parse_qs(data or "").get("v") or [""])[0] == MORE


def _more_data(count) -> str:
    """【继续】的数据。n：还剩几张，每页的数据不同——同一份数据 3 秒内再点会被共用层当成连点（`line_lane`）。"""
    from urllib.parse import urlencode

    return urlencode({"a": items.ACTION, "v": MORE, "n": count})


def _next(payload) -> list:
    """排着的下一张开始，回它这次要出的消息（卡 / 第一题 / 等读取的那句）。"""
    out = []
    state = _state(payload)
    ticket = state["queue"].pop(0)
    if ticket.get("save") and not _open([ticket]):
        return out  # 卡片「保存」排进来的（D-124），排着的时候从卡片上取消、在网页上推送或删掉了：卡在人眼前，不再问。没出过卡的照旧出卡
    state["carry_of"] = _entry(ticket)  # 这一页装不下它时（``carry``）知道是哪张，还算没出卡
    _start(payload, ticket, out)
    return out


# ── 没出卡的名单（会话过期、换成别的流程也不丢，共用 `line_ui.waiting`，同 ERP `line_questions`） ────────────


def _entry(ticket) -> dict:
    """名单里记的一张：重新开始问、出卡要的那几样（答到一半的不记，重来）。"""
    return {"name": ticket["name"], "card": ticket.get("card") or {}, **({"plain": True} if ticket.get("plain") else {})}


def _held(payload) -> list:
    """会话里此刻还没出卡的，按先后：在问的、上一页装不下的、排着的、等科目表读完的。"""
    state = payload.get(TICKETS) or {}
    rows = [state.get("current"), state.get("carry_of") if state.get("carry") else None,
            *(state.get("queue") or ()), *(state.get("reading") or ())]
    return list({row["name"]: _entry(row) for row in reversed(rows) if row}.values())[::-1]


def _open(rows) -> list:
    """名单里还等着处理的：没删、没完成、没推出去。"""
    from pearnly_cowork.line import save

    if not rows:
        return []
    found = {row.name for row in frappe.get_all(save.HISTORY, filters={"name": ["in", [row["name"] for row in rows]], "staged": 1},
                                                fields=["name", "last_push_status"], limit_page_length=len(rows))
             if (row.last_push_status or "") not in SENT}
    return [row for row in rows if row["name"] in found]


def _session(line_user_id) -> dict:
    """这个人会话里的提问；在问的那张已经不在等处理（从它的卡片上点了「取消」、在网页上推送或删掉了，D-120）时，这道题不算在问：
    原来题还留着，点选项回「此选项已失效」再出同一题，后来的票也一直排在它后面。这里只改读出来的这份，由调用方照常写回。"""
    payload = flow.choices(line_user_id)
    current = (payload.get(TICKETS) or {}).get("current")
    if current and not _open([current]):
        payload[TICKETS] = {**payload[TICKETS], "current": None}  # 不动读出来的里层：只读的几处（重带题）也经这里
        line_ask.stop(payload)
        payload.pop(items.ASKING, None)
    return payload


def _asked_last(line_user_id) -> str:
    """会话里最后在问的那张（票名），不管它此刻还等不等处理；没有回空。在 :func:`_session` 之前读。"""
    return ((flow.choices(line_user_id).get(TICKETS) or {}).get("current") or {}).get("name") or ""


def _sent_elsewhere(name, queued=False) -> list:
    """原来在问的那张已在别处答完、推出去了（网页、CC）：晚到的一点回它此刻的结果（成功 · 单号 / 录入中），不说「此选项已失效」——人会以为
    没存、再传一遍（D-186 的 Cowork 一半，12-28 三星 LINE）。没推出去的（取消、删掉了）回空，照旧说已失效。
    只管点按钮的：打的数字同时是菜单卡上的编号，分不开。``queued``：后面还排着票，「录入中」不带【查看结果】——一页以按钮收尾，排着的就出不来
    （`line_ui.more.fill`）。只读。"""
    from pearnly_cowork.line import save

    if (frappe.db.get_value(save.HISTORY, name, "last_push_status") or "") not in SENT:
        return []
    said = save._outcome(name) or save._entering(name)
    return [{key: value for key, value in said.items() if key != "quickReply"} if queued else said]


def _elsewhere(line_user_id) -> bool:
    """会话此刻归别的流程：不动它。"""
    state = (line_session.get_session(line_user_id) or {}).get("state")
    return bool(state) and state != flow.STATE


def _adopt(line_user_id, payload) -> tuple:
    """名单里有、会话里没有的（上一次会话过期 / 被别的流程换掉时留下的）接到排队最后。回 ``(接了没有, 这次从名单读到的全部票名)``
    （后者给 :func:`_keep`：写回时只动读到过的）。"""
    from pearnly_core.line_ui import waiting

    if _elsewhere(line_user_id):
        return False, set()
    held = {row["name"] for row in _held(payload)}
    listed = waiting.listed(flow.STATE, line_user_id)
    rows = _open([row for row in listed if row["name"] not in held])
    _state(payload)["queue"].extend({**_entry(row), "answers": []} for row in rows)
    return bool(rows), {row["name"] for row in listed}


def _keep(line_user_id, payload, known=()) -> None:
    """会话存好，名单跟着写成此刻还没出卡的那几张。"""
    from pearnly_core.line_ui import waiting

    known = {*known, *(row["name"] for row in _held(flow.choices(line_user_id)))}  # 经手过的：从名单读到的、原来就在会话里的
    flow.keep(line_user_id, payload)  # overwrite-ok: 调用方都在本人串行块里读的会话
    waiting.save(flow.STATE, line_user_id, _held(payload), known)


def _reminder(line_user_id):
    """有没出卡的票、此刻没在问也没在办别的流程：「还有 N 张」+【继续】；没有回 None。只读。"""
    from pearnly_core.line_ui import waiting

    rows = waiting.listed(flow.STATE, line_user_id)
    left = len(_open(rows)) if rows and not _elsewhere(line_user_id) else 0
    return line_more.message(left, _more_data(left)) if left else None


def _prompted(state, messages) -> list:
    """有题在等答：记下这次发出的最后一道题（带按钮的那条）；最后一条不是带按钮的题就重带当前这道题。"""
    ticket = state.get("current")
    if not ticket:
        return messages
    asked = [message for message in messages if isinstance(message, dict) and message.get("quickReply")]
    if asked:
        ticket["prompt"] = asked[-1]
    if ticket.get("prompt") and not (messages and messages[-1].get("quickReply")):
        messages.append(ticket["prompt"])
    return messages


def reattach(line_user_id) -> None:
    """统一出口（`handlers.handle` 的 ``line.batch`` 块结束前）：这次要回给这个人的消息里，最后一条不是带按钮的题、而他有题在等答
    （新物料段或写账判定段），就在末尾重带当前这道题（记在票上的 ``prompt``，原样重发、按钮照样有效）。回复本身就是那道题不重复。
    读传输层攒着的这一批（`pearnly_core.line.batch`，不改共用层）；没开批、没消息、没题在等答都不动。读不到会话不挡回复。"""
    pending = line._collects(to=line_user_id)
    if pending is None or not pending.get("messages"):
        return
    last = pending["messages"][-1]
    if question.asks(last) or pending.pop("own_buttons", None):  # 【编辑】这种只打开网页的不算题；使用手册的按钮要留在最后
        return
    try:
        prompt = ((_session(line_user_id).get(TICKETS) or {}).get("current") or {}).get("prompt")
        if not prompt and len(pending["messages"]) < line_more.LIMIT:
            prompt = _reminder(line_user_id)
    except Exception:
        frappe.clear_messages()
        return
    if isinstance(prompt, dict) and prompt.get("quickReply"):
        pending["messages"].append(prompt)


def with_question(line_user_id, messages) -> list:
    """（hooks ``pearnly_line_open_question``，`pearnly_core.line_ui.question`）不经 webhook 的后台结果（保存后的推送结论、识别结果）
    末尾重带当前这道题；没有题、但还有没出卡的票就带「还有 N 张」+【继续】，同 :func:`reattach`（12-22 三星真机：结果回来后题的按钮没了）。"""
    prompt = ((_session(line_user_id).get(TICKETS) or {}).get("current") or {}).get("prompt") or _reminder(line_user_id)
    return [*messages, prompt] if isinstance(prompt, dict) and prompt.get("quickReply") else list(messages)


def _final(ticket) -> dict:
    """题都问完、出卡前再判一次：``hold`` = 一定录不了的那句现有原因（票面推之前必停，12-22；账套里一个合格的存货科目组都没有，11-19）；``payment`` =
    这张按什么付款方式录（答过的 / 记住的，12-22）。判不了回空（照常出卡，保存时照现有兜底）。"""
    try:
        from pearnly_cowork.assistant import precheck_source

        return precheck_source.line_ticket(ticket["name"], finished=True)
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="Cowork LINE card check failed", message=frappe.get_traceback()[-1500:])
        return {}


def _card(ticket) -> list:
    """出卡（带答过的结果）；一定录不了的票卡底写那句原因、不放「保存」。"""
    from pearnly_cowork.line import cards

    found = _final(ticket)
    hold, payment = str(found.get("hold") or ""), found.get("payment")
    card = {**ticket["card"], **({"payment": payment} if payment else {}), **({"vat_expensed": True} if found.get("vat_expensed") else {}),
            **({"effect": found["effect"]} if found.get("effect") else {})}
    return cards.previews([ticket["name"]], card, {ticket["name"]: ticket.get("answers") or []},
                                 held={ticket["name"]: hold} if hold else None)


def _finish(ticket, messages) -> None:
    """问完的这张：卡片「保存」时接着问的（票上 ``save``）不出卡，记成这一步要存的（:data:`SAVING`，由 :func:`step` 照卡片「保存」存）；
    其余照常出卡（:func:`_card`）。出卡的地方都经这里。"""
    if ticket.get("save"):
        setattr(frappe.local, SAVING, ticket)
        return
    messages.extend(_card(ticket))


def _saving():
    return getattr(frappe.local, SAVING, None)


def forget_saving():
    """清掉这一次处理里要存的那张（:data:`SAVING`）：每个入口开头、出错兜底时调，不让它留到同一进程的下一个事件。"""
    setattr(frappe.local, SAVING, None)


def _cancel(ticket) -> list:
    from pearnly_cowork.line import save

    save.drop(ticket["name"])
    return [{"type": "text", "text": _("Cancelled")}]


# ── 一张票的几段 ──────────────────────────────────────────────────────────────


def _party(payload, ticket, messages) -> bool:
    """先问开头这段（账套组 + 对方档，12-14）：有题回 True（这一张成了当前在问的）；没有、判不了、归不上公司回 False（照往下问）。"""
    try:
        from pearnly_cowork.assistant import precheck_source

        found = precheck_source.line_ticket(ticket["name"])
        if found.get("hold"):
            ticket["stopped"] = True  # 票面推之前必停（借项 / 贷项单、外币、缺总额……，12-22）：不问题，直接出带原因的卡
            return False
        if found.get("refused") or not found.get("company"):
            return False  # 没有可写的账套 / 归不上公司：整份判定那一段照现有说法处理
        outcome = line_ask.enqueue(payload, found["company"], [ticket["name"]], ref=ticket["name"],
                                   heading=found.get("heading") or "", head=True)
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="Cowork LINE precheck question failed", message=frappe.get_traceback()[-1500:])
        line_ask.stop(payload)
        ticket["failed"] = True  # 判定出错：按行追问照问，之后不再判定、照出卡（同下面 `_precheck` 出错）
        return False
    if not line_ask.asking(payload):
        return False  # 没有对方档题
    state = _state(payload)
    ticket["stage"] = PARTY
    state["current"] = ticket
    messages.extend(outcome.get("messages") or ())
    return True


def _precheck(payload, ticket, messages) -> bool:
    """写账前置判定剩下的题：有题回 True（这一张成了当前在问的）；没题、判不了、归不上公司直接出卡，回 False。"""
    state = _state(payload)
    state["current"] = ticket
    ticket["stage"] = PRECHECK
    outcome = None
    if ticket.get("failed"):
        state["current"] = None
        _finish(ticket, messages)
        return False
    try:
        from pearnly_cowork.assistant import precheck_source

        found = precheck_source.line_ticket(ticket["name"])
        if found.get("refused"):
            # 一本可写的账套都没有：只回这一句事实，不出带「保存」的卡（票照常在网页列表里）
            state["current"] = None
            messages.append({"type": "text", "text": str(found["refused"])[:2000]})
            return False
        if found.get("company"):
            outcome = line_ask.enqueue(payload, found["company"], [ticket["name"]], ref=ticket["name"],
                                       heading=found.get("heading") or "", asked=ticket.get("asked") or ())
    except Exception:
        # 判定出错不能吞掉卡片：这一张不问、照出卡（保存时照现有兜底）
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="Cowork LINE precheck question failed", message=frappe.get_traceback()[-1500:])
        line_ask.stop(payload)
    if outcome is None:
        state["current"] = None
        _finish(ticket, messages)
        return False
    return _settle(payload, outcome, messages)


def _settle(payload, outcome, messages) -> bool:
    """出题器交回的结果：问完的出卡（带答过的结果）、取消的作废，再接它要发的消息（下一题、重问、旧按钮无效）。回还在不在问这一张。"""
    state = _state(payload)
    ticket = state.get("current")
    party_done = None
    for row in outcome.get("finished") or ():
        if ticket and row.get("ref") == ticket["name"]:
            ticket.setdefault("answers", []).extend(
                {"label": " · ".join(part for part in (answer.get("title"), answer.get("label")) if part),
                 "value": answer.get("value_label") or answer.get("value")}
                for answer in row.get("answers") or ())
            if ticket.get("stage") == PARTY:
                ticket["asked"] = [answer.get("key") for answer in row.get("answers") or () if answer.get("key")]
                party_done, state["current"] = ticket, None  # 账套组与对方档问完：接着按行追问、再整份判定（下面，先发出题器的消息）
                ticket = None
                continue
            # 在等科目表的照旧挂着等读完；卡片「保存」时接着问的不挂（保存那一条自己等科目表读好再推，`line.save`）
            parked = not ticket.get("save") and row.get("waiting") and _park(payload, ticket, row["waiting"], messages)  # loop-query: 只认当前这一张，最多一张
            if not parked:
                _finish(ticket, messages)  # loop-query: 只认 ref 对上的当前这一张，每次最多一张
            state["current"] = ticket = None
    for row in outcome.get("cancelled") or ():
        if ticket and row.get("ref") == ticket["name"]:
            messages.extend(_cancel(ticket))  # loop-query: 只认 ref 对上的当前这一张，每次最多一张
            state["current"] = ticket = None
    messages.extend(outcome.get("messages") or ())
    if party_done:
        _rest(payload, party_done, messages)
    return bool(state.get("current"))


def _start(payload, ticket, messages) -> bool:
    """开始问一张：先问账套组与对方档，再按行追问，没有再问写账前置判定。回这一张是不是在等答。「仅识别」的直接出卡。"""
    if ticket.get("plain"):
        from pearnly_cowork.line import cards

        messages.extend(cards.previews([ticket["name"]], ticket["card"]))
        return False
    if _party(payload, ticket, messages):
        return True
    if ticket.get("stopped"):
        _finish(ticket, messages)
        return False
    return _rest(payload, ticket, messages)


def _rest(payload, ticket, messages) -> bool:
    """账套组与对方档之后：先按行追问，没有再问写账前置判定。回这一张是不是在等答。"""
    try:
        question = items.start(payload, ticket["name"])
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="Cowork LINE item question failed", message=frappe.get_traceback()[-1500:])
        question = None
    if question:
        ticket["stage"] = ITEMS
        _state(payload)["current"] = ticket
        messages.append(question)
        return True
    return _precheck(payload, ticket, messages)


def _run(payload, messages, saves=True) -> list:
    """当前没有在问的：排着的票（先上一页留下的 ``carry``）逐张开始，有题的出第一题、停在这一张；没题的直接出卡。一次回复装不下
    的停住，末尾接「还有 N 张」+【继续】（共用 `line_ui.more.fill`）。

    ``saves``：调用方会照卡片「保存」存这一步问完的那张（:func:`_saved`，只有 :func:`step` 与 :func:`text`）。卡片「保存」排进来的
    （票上 ``save``，D-124）轮到时一道题都不剩：这一步还没有别的话就记成要存的、停在它上面（一个回复令牌只等得了一张的回执）；
    有别的话、或调用方不存（:func:`arrive`）就出它的卡，不丢。"""
    state = _state(payload)
    if _saving():
        return _prompted(state, messages)  # 这一步刚问完一张、要照卡片「保存」存：排着的留到下一次动作（「还有 N 张」随保存结果带上）
    _release(payload)  # 等科目表等够了还没被叫醒的：照出卡（这个人此刻在 LINE 里有动作）
    if not state.get("current"):
        line_ask.stop(payload)  # 不该有残留的提问（例如上一张出错时）
        payload.pop(items.ASKING, None)
    said = [bool(messages or state.get("carry"))]

    def start():
        out = _next(payload)
        ticket = _saving()
        if ticket and (said[0] or not saves):
            forget_saving()
            out += _card(ticket)
        said[0] = said[0] or bool(out)
        return out

    if not state.get("current"):
        page, carry = line_more.fill(messages, start, lambda: bool(state.get("current") or _saving()),  # loop-query: 一次上传的几张票，有题即停、逐张出卡
                                     lambda: len(state["queue"]), _more_data, state.pop("carry", None))
        messages[:] = page
        if carry is not None:
            state["carry"] = carry
        else:
            state.pop("carry_of", None)
    return _prompted(state, messages)


def _names(state) -> set:
    """此刻排着的与在问的票（收单记录名）。"""
    current = state.get("current") or {}
    return {ticket.get("name") for ticket in state["queue"]} | ({current.get("name")} if current else set())


def _merged(line_user_id, payload, seen, messages, saves=True) -> None:
    """写回会话前再读一次，并上别人刚排进来的票（``seen`` 外的，`arrive` 交进来的）：一次发几张、几张同时识别完时，读会话与
    写回之间有人排进来，整份写回会把它盖掉、那张一直不出卡（同 ERP 12-03 拼车 E9）。此刻没在问的，并进来的接着开始。"""
    state = _state(payload)
    mine = _names(state)
    fresh = _state(flow.choices(line_user_id))["queue"]
    extra = [ticket for ticket in fresh if ticket.get("name") not in seen and ticket.get("name") not in mine]
    if extra:
        state["queue"].extend(extra)
        if not state.get("current"):
            _run(payload, messages, saves)


# ── 对外入口 ──────────────────────────────────────────────────────────────────


def arrive(line_user_id, records, pending) -> list:
    """识别完一份（`intake.announce`：已切成绑定的这个账号、按本人的语言）：回这次要发的消息。``pending`` 是上传时记下的这次选择。"""
    from pearnly_cowork.line import cards

    forget_saving()  # 上一个事件出错留下的记号不带进这一步
    card = {key: pending.get(key) for key in ("direction", "target", "mode")}
    plain = not pending.get("push")
    if plain and len(records) <= line_more.LIMIT and not _queued(line_user_id):
        return cards.previews(records, card)  # 「仅识别」一次放得下、前面也没排着的：直接出卡，不动会话
    with line_session.serialized(line_user_id):
        payload = _session(line_user_id)
        state = _state(payload)
        state["to"] = line_user_id
        state["queue"].extend({"name": name, "card": card, "answers": [], **({"plain": True} if plain else {})}
                              for name in records)
        _adopted, known = _adopt(line_user_id, payload)
        seen = _names(state)
        open_prompt = (state.get("current") or {}).get("prompt")
        messages = [] if state.get("current") else _run(payload, [], saves=False)
        _merged(line_user_id, payload, seen, messages, saves=False)
        # 正在问别的：新票排在后面，只回「排队中」、当前这道题的按钮挂在这句上（共用 `question.queued`，同 ERP；D-74）
        messages = question.queued(line_user_id, open_prompt) if open_prompt else _prompted(state, messages)
        _keep(line_user_id, payload, known)
    return messages


def _queued(line_user_id) -> bool:
    """这个人此刻有没有排着没出的票（有就排在后面，按页出，保持先后）。有题在等答不算：一次放得下的「仅识别」卡照旧直接出。"""
    state = flow.choices(line_user_id).get(TICKETS) or {}
    return bool(state.get("queue") or state.get("carry"))


def touch(line_user_id):
    """又发了一张（webhook 里）：会话原样保留、30 分钟重新计时；按此刻会话里的存，不覆盖后台刚改过的题。"""
    with line_session.serialized(line_user_id):
        payload = flow.choices(line_user_id)
        if payload:
            flow.keep(line_user_id, payload)


def step(line_user_id, data, reply_token):
    """出卡前提问的按钮点回来。卡片「保存」时接着问的那张问完了（:data:`SAVING`）：不出卡，照卡片「保存」同一条存（:func:`_saved`）。"""
    forget_saving()  # 上一个事件出错留下的记号不带进这一步
    with line_session.serialized(line_user_id):
        asked = _asked_last(line_user_id)
        payload = _session(line_user_id)
        existed = bool(payload)
        adopted, known = _adopt(line_user_id, payload)
        existed = existed or adopted
        state = _state(payload)
        state["to"] = line_user_id
        seen = _names(state)
        ticket = state.get("current")
        messages = (_sent_elsewhere(asked, bool(_held(payload)))
                    if asked and not ticket and (line_ask.is_step(data) or items.ticket_of(data) == asked) else [])
        if messages:
            pass  # 在问的那张已在别处推出去：回它的结果，下面 `_run` 接着排着的
        elif adopted and not ticket:
            pass  # 会话过期后点的旧按钮：下面 `_run` 从没出卡的那一张重新开始
        elif line_ask.is_step(data):
            _settle(payload, line_ask.postback(payload, data), messages)
        elif _is_more(data):
            # 「还有 N 张」/ 等读取那句的【继续】：没有在问的、还有排着的，下面 `_run` 放下一页；还在读（没排着的）再说一次那句 +【继续】；
            # 有题在等答（重带这道题）、已放完、会话过期都已失效
            if ticket or not (state["queue"] or state.get("carry")):
                said = next((str(row.get("said") or "") for row in state.get("reading") or () if row.get("said")), "")
                messages.append(_reading(state, said) if said and not ticket
                                else {"type": "text", "text": _("This option is no longer current")})
        elif ticket and ticket.get("stage") == ITEMS:
            _items_answer(payload, state, ticket, items.answer(payload, data), messages)
        else:
            messages.append({"type": "text", "text": _("This option is no longer current")})
        if not state.get("current"):
            _run(payload, messages)
        if existed:
            _merged(line_user_id, payload, seen, messages)
        _prompted(state, messages)
        if existed:
            _keep(line_user_id, payload, known)
    _saved(line_user_id, messages, reply_token)


def _saved(line_user_id, messages, reply_token):
    """回这一步的话；这一步刚问完卡片「保存」时接着问的那张（:data:`SAVING`）：没有别的话要回就照卡片「保存」存（`line.save.reply`：
    推出去先三个点、等回执回结果，等不到回「录入中」并记欠条，同点「保存」），有别的话要回（少见）就照旧出它的卡（人再点一次保存），
    不和等回执抢同一个回复令牌。"""
    ticket = _saving()
    forget_saving()
    if ticket and not messages:
        from pearnly_cowork.line import save

        # 问过的已记下：这一次保存不再接着问（还差的是 LINE 里问不出来的，照旧回原因 +【编辑】；同 ERP `handlers.saved_now`）
        # ``before``：开始问以后别人推了又撤回的不替他再推（D-172）；没记的（上线前问着的）按没撤回过比：此刻停在撤回就不推，人再点「保存」才推
        save.reply(ticket["name"], reply_token, ask=False, before=ticket.get("before") or "")
        return
    if ticket:
        messages = [*messages, *_card(ticket)]
    send(line_user_id, messages, reply_token)


def _card_of(name) -> dict:
    """保存时接着问的那张的卡片抬头（出卡时那几样已不在会话里）：按票上记的去向重算目标 ERP、入账方式（同 `line.intake._remember`；
    票上的几样经 `push.application.line_items.card_head` 取，line 不直接读识别记录）。"""
    head = items._side("card_head")(name) if items._side("card_head") else {}
    choices = {"target": head.get("target") or "", "payment": head.get("payment") or ""}
    return {"direction": head.get("direction") or "", "target": flow.target_name(choices), "mode": flow.mode_label(choices)}


def asking(line_user_id) -> str:
    """这个人此刻在答哪一张的题（票名）；没有回空。只读。"""
    return ((_session(line_user_id).get(TICKETS) or {}).get("current") or {}).get("name") or ""


def ask_before_save(line_user_id, name, reply_token) -> bool:
    """卡片「保存」时这张还有要人选的（D-116，同 ERP D-115：原来只回「需要选择」+【编辑】，不说选什么）：照出卡前同一套接着问
    （开头那段 → 按行追问 → 写账前置判定剩下的），问完照卡片「保存」存（:func:`step` → :func:`_saved`）。
    正在问别的票：排到它后面、回「排队中」（D-124，:func:`questions_on_save`）。
    回 False：不在这里问（会话归别的流程、出卡前那套问不出题——只能在编辑页定的），调用方照旧回原因 +【编辑】。
    会话已过期的接着开一段（只放这张的提问）。"""
    messages = questions_on_save(line_user_id, name)
    if messages is None:
        return False
    send(line_user_id, messages, reply_token)
    return True


def questions_on_save(line_user_id, name):
    """同 :func:`ask_before_save`，只回要发的消息（这张的第一道题），由调用方发；问不了回 None。也给等科目表读完再存的那一步用
    （`line.save.resume`：结果用等着的那张回复令牌回）。

    正在问别的票（D-124）：这张排到它后面、票上留着 ``save``，回「排队中」+ 当前这道题的按钮，轮到它再接着问；在问的就是这张，再出这道题。"""
    from pearnly_cowork.line import save

    forget_saving()
    if not line_user_id or _elsewhere(line_user_id):
        return None
    with line_session.serialized(line_user_id):
        payload = _session(line_user_id)
        state = _state(payload)
        current = state.get("current") or {}
        if current and not current.get("prompt"):
            return None
        if current.get("name") == name:
            current["before"] = save.taken_back(name)  # 人又点了一次「保存」：从此刻算起
            _keep(line_user_id, payload)  # overwrite-ok: 本人的串行块里（line_session.serialized）读会话再写回，同 arrive / step
            return [current["prompt"]]
        _adopted, known = _adopt(line_user_id, payload)
        state["to"] = line_user_id
        # 这张在会话里的别的副本（排着的、等科目表读完的、上一页装不下留着的）都拿掉：问完存了，不再出一张卡或从头再问
        state["queue"] = [row for row in state["queue"] if row.get("name") != name]
        state["reading"] = [row for row in state["reading"] if row.get("name") != name]
        if (state.get("carry_of") or {}).get("name") == name:
            state.pop("carry", None)
            state.pop("carry_of", None)
        ticket = {"name": name, "card": _card_of(name), "answers": [], "save": True, "before": save.taken_back(name)}
        if current:
            state["queue"].insert(0, ticket)
            _keep(line_user_id, payload, known)  # overwrite-ok: 本人的串行块里（line_session.serialized）读会话再写回，同 arrive / step
            return question.queued(line_user_id, current["prompt"])
        # 同 :func:`_run` 开始前：没有在问的就不该有残留的提问（例如上一张出错时），免得这张排在别人的题后面
        line_ask.stop(payload)
        payload.pop(items.ASKING, None)
        messages = []
        asking = _start(payload, ticket, messages)
        if not asking or _saving():
            forget_saving()
            return None  # 问不出题：会话不写回
        _prompted(state, messages)
        _keep(line_user_id, payload, known)  # overwrite-ok: 本人的串行块里（line_session.serialized）读会话再写回，同 arrive / step
    return messages


def _items_answer(payload, state, ticket, answered, messages):
    """按行追问的一个回答 ``(状态, 消息)``（点按钮 `items.answer`，或列着序号时打的数字 `items.typed`）：问完了接着出卡前判定，点了取消就取消
    这张；不认的旧按钮后面重带当前这道题（:func:`_prompted`）。"""
    status, replies = answered
    messages.extend(replies)
    if status == items.STALE:
        messages.extend(items.renew(payload))
    if status == items.DONE:
        ticket.setdefault("answers", []).extend(items.finish(payload))
        _precheck(payload, ticket, messages)
    elif status == items.CANCELLED:
        items.finish(payload)
        messages.extend(_cancel(ticket))
        state["current"] = None


def text(line_user_id, message, reply_token) -> bool:
    """答题中打的字：按行追问「选已有存货」那一步是找存货，出题器在等答时是打编号 / 搜索（对不上回没找到、重问这一题）；按行追问的
    其余各步打了与答题无关的字，重发当前这道题。没有题在等答回 False（交给别的处理）。菜单词、解绑词在调用方之前已接走。
    卡片「保存」时接着问的那张答完了：同 :func:`step`，照卡片「保存」存（:func:`_saved`）。"""
    forget_saving()  # 上一个事件出错留下的记号不带进这一步
    with line_session.serialized(line_user_id):
        payload = _session(line_user_id)
        state = _state(payload)
        state["to"] = line_user_id
        seen = _names(state)
        ticket = state.get("current") or {}
        messages = []
        if ticket.get("stage") == ITEMS:
            answered = items.typed(payload, message)
            if answered:
                _items_answer(payload, state, ticket, answered, messages)  # 列着序号时打数字＝点那个按钮
                if not state.get("current"):
                    _run(payload, messages)
            else:
                messages.extend(items.search(payload, message) or [])  # 不在找存货这一步：下面重带当前这道题
        elif ticket.get("stage") in (PARTY, PRECHECK) and line_ask.asking(payload):
            outcome = line_ask.text(payload, message)
            if outcome is None:
                return False
            _settle(payload, outcome, messages)
            if not state.get("current"):
                _run(payload, messages)
        else:
            return False
        _merged(line_user_id, payload, seen, messages)
        _prompted(state, messages)
        _keep(line_user_id, payload)
    _saved(line_user_id, messages, reply_token)
    return True


__all__ = ["ITEMS", "PARTY", "PRECHECK", "READ_FALLBACK", "SAVING", "STEP", "TICKETS", "arrive", "ask_before_save", "asking", "forget_saving", "is_step",
           "questions_on_save", "read_done", "reattach", "send", "step", "text", "touch", "with_question"]
