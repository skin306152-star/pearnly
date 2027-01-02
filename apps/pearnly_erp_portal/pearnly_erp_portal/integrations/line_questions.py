"""LINE 识别完：一张票要人定的题全部问完才出卡（用户 11-19「所有问题问完 … 然后保存编辑或者取消，一气呵成」；评估
docs/work/2026-11-19-line-ask-all-before-card-评估.md 第 1、3、4、7 节）。

一张票依次：

0. 开头这段：账套组与对方档（同税号在 Express 里有几个客户 / 供应商档时的「客户编号 / 供应商编号」，12-14 用户：它是这张票的
   主档，排在物料之前；同 CC 卡顺序）：共用出题器只出这一段（``line_ask.enqueue(head=True)``），答过的键记在会话 :data:`HEAD`，
   第 2 步整份判定时不再问；没有题直接往下；
1. 每行物料与仓库（`line_items`：全部新建 / 全部只记账 / 逐项、选已有物料打字找、多仓选仓——原来随卡片追问，现在在卡片之前）；
2. 写账前置判定剩下要人定的项（共用出题器 `pearnly_core.write_precheck.line_ask`）：判定是 `express.precheck` 认的
   ``I:<收单记录>``（`express.operator.judged_intake`），与 CC 开始前卡片同一份题、同一套记答（按公司记住）——接 Express 的公司
   是 Express 要人选的项，没接的只有记录自己的（物料、仓库，已在第 1 步定完时不再问）；
3. 出卡（`line_cards.preview`：卡上的仓库、付款、每行标签是答过的值），卡上「保存 / 编辑 / 取消」。

没有题的票直接出卡。一批几张逐张问完、逐张出卡；答题中又来的新票排在后面（会话里的 :data:`WAITING`），一次只问一张，
答案只记给在问的那一张，不串单。

- 任何一题上的「取消」：这张照卡片「取消」的口径作废（`intake.cancel_card`），回「已取消」，接着问排着的下一张。
- 会话（`line_flow` 的 LINE 会话，30 分钟）过期、或中途换成收款：没出卡的票留在共用名单里（`pearnly_core.line_ui.waiting`，12-22；
  原来跟着会话没了，识别费白扣）。之后他在 LINE 里有动作，回话末尾带「还有 N 张」+【继续】（`line_out` → :func:`reminder`），点了、
  或点了旧按钮，就从没出卡的那一张重新开始问、出卡；一张都没有才回「此选项已失效」。
- 出题出错不挡卡：记日志，这张照出卡；卡片「保存」再按同一份判定兜底，题没答完不提交（`intake.save_card`）。
- 主档还在读（12-03 E11-B：判定是「等电脑读主档」时原来整张跳过出题、直接出卡，留到保存时只给「编辑」）：先说「对方 · 单号 / 正在读取
  Express 账套」、不出卡，挂在那本账套主档请求的读完上（`line_receipt.watch`）；读完（或读失败）接着问剩下的题再出卡。每张只等一次，
  第二次照出卡；没被叫醒的，这个人下次在 LINE 里有动作时（传票、答题）放出来照出卡（:data:`READ_FALLBACK`）。
- 要人处理的等待（电脑没开、要更新 CC 桌面版、读失败、没有能写的电脑）：卡前先说那句原因，卡上「保存」照留（ERP 单据保存即入账，
  Express 那边电脑好了自己补写，12-03 B 下半截）。

一次回复最多 5 条（LINE）：排着的卡一次放不下时翻页（「还有 N 张」+【继续】，:func:`_more`），不推送。
"""
import json
import time

import frappe
from frappe import _

import copy

from pearnly_core.write_precheck import line_ask

from pearnly_erp_portal.integrations import intake, line_cards, line_flow, line_items, line_out

WAITING = "intake_wait"   # 会话里排着、还没开始问的票（收单记录名）
READING = "intake_reading"  # 等主档读完再问的票：``{收单记录名: {at, open}}``（每张只等一次）
READ_FALLBACK = 90          # 等了这么久还没被叫醒：这个人下次有动作时放出来照出卡（秒）
READ_KEPT = 30              # 会话里最多记几张等过的票（放出来的旧记号先删）
CARRY = "intake_carry"      # 上一页装不下、留到下一页最前面的那一张的消息（`line_ui.more.fill`）
CARRY_OF = "intake_carry_of"  # 那一张是哪张票（没给本人看过，还算没出卡）
HEAD = "intake_head"        # 开头那段（账套组 + 对方档）已答的题：``{收单记录名: [题的键]}``，整份判定时跳过
# 卡片「保存」时还有题没答、在 LINE 里接着问的票（D-115，:func:`ask_before_save`）：问完不再出卡，就在那一步照常保存
SAVE_AFTER = "intake_save_after"
# 这一次处理里刚存下、在排写账要等回执的那张（``(收单记录, 单据名)``）：只放在 ``frappe.local`` 上，不进会话，每个入口开头清掉
# （:func:`forget_awaiting`）；发回复的那一处照卡片「保存」等回执（`handlers._await`），这一步别的话跟在结果后面一起回
AWAITING = "pearnly_erp_line_saved_await"
# 会话里这几项是识别后的提问：答题中又点菜单重选「ซื้อ / ขาย」、取消重选时不丢（`line_flow.start` / `cancel`）
KEPT = (line_items.ASKING, line_ask.KEY, WAITING, READING, HEAD, CARRY, CARRY_OF, SAVE_AFTER)
# 出题器按钮的 postback 开头（= ``line_ask.ACTION``；字面量：产品地图按它认入口 line:erp:postback:precheck）
PREFIX = "a=precheck&"
STALE = "This option is no longer current"


def is_step(data) -> bool:
    return str(data or "").startswith(PREFIX) and line_ask.is_step(data)


def send(line_user_id, messages, reply_token=""):
    """回给这个人（`line_out`：末尾不是题时重带在问的那道题）；出卡已按一次回复 5 条翻页，超出的兜底由共用层拆开发。
    这一步刚存下一张、要等写账回执（:data:`AWAITING`）：照卡片「保存」等回执回结果（这一步别的话跟着兜底一起回）。"""
    messages = awaited(messages, reply_token)
    if messages:
        line_out.reply_or_push(line_user_id, messages, reply_token)


def forget_awaiting():
    """清掉这一次处理里要等回执的记号（:data:`AWAITING`）：每个入口开头、出错兜底时调，不让它留到同一进程的下一个事件。"""
    setattr(frappe.local, AWAITING, None)


def awaited(messages, reply_token="") -> list:
    """取走这一次处理里要等回执的那张（:data:`AWAITING`）交 `handlers._await`（这一步别的话跟在结果后面一起回）：等上了回空；
    手里没有回复令牌回要发的消息（兜底那句 + 原来的）。没有要等的原样回。"""
    waiting = getattr(frappe.local, AWAITING, None)
    if not waiting:
        return list(messages or ())
    forget_awaiting()
    from pearnly_erp_portal.integrations import handlers

    name, created = waiting
    return handlers._await(frappe.get_doc(intake.DOCTYPE, name), reply_token, created, then=list(messages or ()))


def _text(text):
    return {"type": "text", "text": text}


# ── 一张票 ───────────────────────────────────────────────────────────────────


def _doc(name):
    return frappe.get_doc(intake.DOCTYPE, name)


def _ready(name):
    """还在等出卡的这张（识别完、没提交没取消、是本人的），或保存以后写账停在「要人选」的那张（:func:`_held_for_choice`）；别的回 None。"""
    doc = _open(name)
    return doc if doc is not None and doc.sent_by == frappe.session.user else None


def _open(name):
    """同 :func:`_ready`，不看是谁的（会话是本人的，读会话那一刻不一定已切成本人）。"""
    if not name or not frappe.db.exists(intake.DOCTYPE, name):
        return None
    doc = _doc(name)
    return doc if doc.status == intake.READY or _held_for_choice(doc) else None


def _held_for_choice(doc) -> bool:
    """卡片「保存」以后已存成单据、写账停在「要人选」、答完能在这里照原来的路径再写的（D-142 / D-138，12-27）：MR.ERP 的导入菜单第一次推送时
    才读得到、对方档要现读才知道是哪几个，出卡前问不出来。归代录的、已交给电脑的不在这里问（同 `precheck.resume` 的范围）。"""
    from pearnly_erp_portal.express import precheck

    doctype, name = line_cards.recorded(doc)
    return doc.status == intake.CONFIRMED and bool(name) and precheck.held_for_choice(doctype, name)


def _card(doc, stop="", result=None, effect=None):
    if result is None:
        doc.reload()
        result = json.loads(doc.result or "{}")
    totals = intake.totals(doc, result)
    return line_cards.preview(doc, result, totals, **({"stop": stop} if stop else {}), **({"effect": effect} if effect else {}))


def cards_of(doc, result=None) -> list:
    """问完的这张出卡：写不进 Express、又没得选的（账套里没有合格的存货科目组，`intake.stopped_reason`）卡底写原因、不放
    「保存」；在等要人处理的（电脑没开、要更新、读失败、没有能写的电脑，`intake.waiting_reason`）先说那句原因、卡上「保存」照留；
    其余照常一张带「保存」的卡。判不出来不挡卡（卡片「保存」再按判定兜底）。"""
    try:
        stop, waiting, effect = intake.card_notes(doc)
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="ERP LINE card check failed", message=frappe.get_traceback()[-1500:])
        stop, waiting, effect = "", "", None
    if stop:
        return [_card(doc, stop, result)]
    card = [_card(doc, **({"result": result} if result is not None else {}), **({"effect": effect} if effect else {}))]
    return [_text(waiting), *card] if waiting else card


def _saving(payload, doc) -> bool:
    return doc.name in (payload.get(SAVE_AFTER) or ())


def _card_or_save(payload, doc) -> list:
    """问完的这张：卡片「保存」时接着问的（:data:`SAVE_AFTER`）不再出卡，就在这一步照卡片「保存」同一条保存，回保存的结果
    （`handlers.saved_now`，与这一步别的消息一起发）；其余照常出卡（:func:`cards_of`）。出卡的地方都经这里，哪条路问完都一样。"""
    if doc.status == intake.CONFIRMED:
        return _write_again(doc)
    if not _saving(payload, doc):
        return cards_of(doc)
    _forget_save(payload, doc.name)
    from pearnly_erp_portal.integrations import handlers

    messages, waiting = handlers.saved_now(doc.name)
    if waiting:
        setattr(frappe.local, AWAITING, waiting)  # 发回复那一处等回执（:func:`send`）
    return messages


def _write_again(doc) -> list:
    """停在「要人选」的单答完了：照原来的写入路径再写（同待处理里答完 `precheck.resume`），这一步的回复等它的结果（同卡片「保存」）。
    放回排队时撞冲突、等锁整笔重来；之后的重写自己会重来（`push.send_answered`），用尽的由每分钟巡检接着写；别的错记日志，回它此刻的结果，点【查看结果】接着看。"""
    from pearnly_core.transaction import conflicts
    from pearnly_erp_portal.express import precheck

    doctype, name = line_cards.recorded(doc)
    frappe.db.commit()  # 刚记下的答案先落库：下面重来时不跟着回滚
    try:
        conflicts.retried(precheck.resume, doc.company, [precheck.doc_id_of(doctype, name)], busy=True)
        frappe.db.commit()
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="ERP LINE write after the answer failed", message=frappe.get_traceback()[-1500:])
        return [line_cards.result(doc, final=True)]
    setattr(frappe.local, AWAITING, (doc.name, name))
    return []


def write_answered(doc) -> bool:
    """停在「要人选」的这张，题已经在别处答完了（网页、CC，或同一家的另一张单答过）：照原来的路径再写，回写了没有（D-151，原来仍回
    「失败 · 待选择」）。写成什么样由发回复的那一处等（:data:`AWAITING`）；出错的不等，照旧回此刻的结果。只在人点了按钮时调：自动回结果
    的几处不调，写了又停在同一处时不会自己来回重写。"""
    from pearnly_erp_portal.express import precheck

    try:
        if doc.sent_by != frappe.session.user or not _held_for_choice(doc) \
                or not line_ask.settled(doc.company, [f"{precheck.INTAKE_PREFIX}:{doc.name}"]):
            return False
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="ERP LINE held question failed", message=frappe.get_traceback()[-1500:])
        return False
    return not _write_again(doc)


def write_failed(doc) -> bool:
    """写账失败、确定没写进去的这张，人在 LINE 上又点了卡片「保存」：同单据页【重试】再交一次（`express.api.resend`，D-165；原来只把旧的失败
    再说一遍）。回这张此刻是不是在路上：这次交的，或已经放回排队的（连点两次、放回以后撞锁由每分钟巡检接着写）——结果由调用方照「保存」等。
    结果不明的、没有权限的不动，回假，调用方回此刻的结果。"""
    from pearnly_core.transaction import conflicts
    from pearnly_erp_portal.express import api, contracts as express_contracts

    doctype, name = line_cards.recorded(doc)
    if doc.status != intake.CONFIRMED or not name or doc.sent_by != frappe.session.user:
        return False
    try:
        frappe.db.commit()  # 只读过：结束读视图，撞上电脑领单 / 回执的锁整笔重来
        seen = frappe.db.get_value(doctype, name, list(api.SEEN), as_dict=True) or {}  # 点的这一刻：记在整笔重来的外面
        conflicts.retried(api.resend, doctype, name, seen, busy=True)
        frappe.db.commit()
    except (frappe.PermissionError, frappe.ValidationError):
        frappe.db.rollback()
        frappe.clear_messages()
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="ERP LINE save again failed", message=frappe.get_traceback()[-1500:])
    if frappe.db.get_value(doctype, name, "ledger_state") != express_contracts.QUEUED:
        return False
    setattr(frappe.local, AWAITING, (doc.name, name))
    return True


def ask_held(line_user_id, name):
    """写账停在「要人选」的这张（:func:`_held_for_choice`）：在 LINE 里接着问，回第一道题的消息，答完照原来的路径再写、回结果
    （:func:`_write_again`）。用户「决策在对话里完成」：不用再点一次「保存」，也不用去编辑页找。
    正在问别的票：排到它后面、轮到再问，回 None（调用方照旧回原因 +【编辑】）；会话归别的流程、问不出题、出错（记日志）也回 None。"""
    from pearnly_core import line_session
    from pearnly_erp_portal.express import precheck

    try:
        if not line_user_id or not _held_for_choice(_doc(name)) or _elsewhere(line_user_id):
            return None
        frappe.db.commit()  # 进串行块之前放掉手里的行锁
        with line_session.serialized(line_user_id):
            payload = _session(line_user_id)
            doc = _ready(name)
            if doc is None or doc.status != intake.CONFIRMED:
                return None
            if _busy(payload):
                if _held(payload)[:1] == [name]:
                    return [question] if (question := open_question(line_user_id)) else None
                known = _adopt(line_user_id, payload, [name])
                seen = set(payload.get(WAITING) or ())
                payload[WAITING] = [name, *(row for row in payload.get(WAITING) or () if row != name)]
                _keep(line_user_id, payload, seen, known=known)  # overwrite-ok: 本人串行块内加锁读，_keep 写回前重读并上别人新排的票
                return None
            known = _adopt(line_user_id, payload, [name])
            seen = set(payload.get(WAITING) or ())
            line_ask.stop(payload)
            outcome = line_ask.enqueue(payload, doc.company, [f"{precheck.INTAKE_PREFIX}:{name}"], ref=name, heading=line_items.heading(doc))
            if not line_ask.asking(payload):
                return None  # 只能在编辑页定的：会话不写回
            messages = list(outcome.get("messages") or ())
            return _keep(line_user_id, payload, seen, messages, known)  # overwrite-ok: 本人串行块内加锁读，_keep 写回前重读并上别人新排的票
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="ERP LINE held question failed", message=frappe.get_traceback()[-1500:])
        return None


def _forget_save(payload, name):
    later = [row for row in payload.get(SAVE_AFTER) or () if row != name]
    if later:
        payload[SAVE_AFTER] = later
    else:
        payload.pop(SAVE_AFTER, None)


# ---------------- 主档还在读：读完再问（12-03 E11-B） ----------------


def _read_key(name) -> str:
    return f"erp:intake-read:{name}"


def _read_topic(doc) -> str:
    """这张写进的那本账套主档请求读完时叫醒的主题（`cc_desktop.requests._wake`）；接 MR.ERP 的是那本导入菜单与主档读完
    （`mrerp.choices.read_topic`，D-301）；主档还在整读、定不出账套的回空（不等）。"""
    from pearnly_erp_portal.express import book_match, contracts as express_contracts

    if book_match.mrerp_waiting(doc.company):
        return ""
    if _on_mrerp(doc):
        from pearnly_erp_portal.express import operator
        from pearnly_erp_portal.mrerp import choices

        book = operator._intake_picked(doc.company, doc).get("book") or {}
        return choices.read_topic(book["connection"], book["key"]) if book.get("connection") and book.get("key") else ""
    book = line_items._book(doc, json.loads(doc.result or "{}"))
    return f"cc-request:{express_contracts.MASTERS_REQUEST}{book['key']}" if book and book.get("key") else ""


def _on_mrerp(doc) -> bool:
    from pearnly_erp_portal.mrerp import push as mrerp_push

    return mrerp_push.handles(doc.company)


def _park(payload, doc) -> bool:
    """在等主档读完的这张先不出卡：记进会话、挂在读完上。已等过一次、挂不上的回 False（照出卡）。"""
    from pearnly_core.line_ui import receipt as line_receipt

    seen = payload.setdefault(READING, {})
    if doc.name in seen:
        return False
    for name in [name for name, row in seen.items() if not row.get("open")][:max(0, len(seen) - READ_KEPT)]:
        seen.pop(name)  # 只留最近几张「等过一次」的记号，会话里不一直长（12-03 审查）
    try:
        topic = _read_topic(doc)
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="ERP LINE reading topic failed", message=frappe.get_traceback()[-1500:])
        topic = ""
    if not topic or not line_receipt.watch(_read_key(doc.name), doc.line_user_id, topics=[topic],
                                           resume="pearnly_erp_portal.integrations.line_questions.read_done",
                                           args={"line_user_id": doc.line_user_id, "name": doc.name}):
        return False
    seen[doc.name] = {"at": time.time(), "open": True}
    return True


def _release(payload, names=None) -> list:
    """等主档的票放回排队最前（``names``：读完叫醒的这几张；缺省放等够了 :data:`READ_FALLBACK` 的）。回放出的。"""
    now, out = time.time(), []
    for name, row in (payload.get(READING) or {}).items():
        if row.get("open") and (name in names if names is not None else now - float(row.get("at") or 0) >= READ_FALLBACK):
            row["open"] = False
            out.append(name)
    if out:
        payload[WAITING] = out + [name for name in payload.get(WAITING) or () if name not in out]
    return out


def _reading(doc) -> dict:
    """「对方 · 单号 / 正在读取 Express 账套（接 MR.ERP 的写 MR.ERP）」+【继续】（12-18：读完不推送，点了接着问 / 出卡；还没读完再说一次这句）。"""
    from pearnly_core.line_ui import more as line_more

    return {**_text("\n".join(part for part in (line_items.heading(doc), _("Reading from MR.ERP") if _on_mrerp(doc) else _("express.reason.reading")) if part)),
            "quickReply": line_more.quick_reply(_more_data("r"))}


def _finished(payload, doc) -> list:
    """出题器交回问完的一张：还在等主档读完的先说一句、挂起（:func:`_park`），其余出卡。"""
    return [_reading(doc)] if _park(payload, doc) else cards_of(doc)


def read_done(line_user_id, name):
    """（`line_receipt` 的短任务，按发票人的身份与语言）这张等的主档读完了：放回排队最前，不发（12-18 不推送）——本人点那句
    「正在读取」带的【继续】（或下次有动作）时接着问、出卡。"""
    forget_awaiting()  # 上一个事件出错留下的记号不带进这一步
    from pearnly_core import line_session
    from pearnly_core.line_ui import receipt as line_receipt

    line_receipt.forget(_read_key(name))
    with line_session.serialized(line_user_id):
        payload = line_flow.choices(line_user_id)
        if not payload or not _release(payload, [name]):
            return None
        line_flow.keep(line_user_id, payload)  # overwrite-ok: 本人的串行块里（line_session.serialized）读会话再写回，同 begin
    return None


def _still_reading(payload):
    """还在等主档读完、没放回排队的第一张（点了【继续】但还没读完：再说一次那句）。"""
    for name, row in (payload.get(READING) or {}).items():
        if row.get("open"):
            doc = _ready(name)  # loop-query: 找到第一张就返回；会话里等读取的最多 READ_KEPT 张
            if doc is not None:
                return doc
    return None


def _cancel(name) -> list:
    """「取消」：这张作废（同卡片「取消」）。已入账、已不可用的不动。保存以后停在「要人选」的：单据留着、只是不在这里选了，回它此刻的结果。"""
    doc = _ready(name)
    if doc is not None and doc.status == intake.CONFIRMED:
        return [line_cards.result(doc, final=True)]
    try:
        intake.cancel_card(name)
    except (frappe.ValidationError, frappe.PermissionError):
        frappe.db.rollback()
        frappe.clear_messages()
    return [_text(_("Cancelled"))]


def _session(line_user_id) -> dict:
    """这个人会话里的提问；在问的那张已经不在等处理（从它的卡片上点了「取消」、在网页上提交或删掉了，D-120）时，这道题不算在问：
    原来题还留着，点选项永远回「此选项已失效」再出同一题，后来的票也一直排在它后面。这里只改读出来的这份，由调用方照常写回。"""
    payload = line_flow.choices(line_user_id)
    asked = (payload.get(line_items.ASKING) or {}).get("intake") or ((payload.get(line_ask.KEY) or {}).get("current") or {}).get("ref")
    if asked and _open(asked) is None:
        payload = copy.deepcopy(payload)  # 不动读出来的里层：只读的几处（重带题）也经这里
        payload.pop(line_items.ASKING, None)
        line_ask.stop(payload)
        _forget_head(payload, asked)
        _forget_save(payload, asked)
    return payload


def _busy(payload) -> bool:
    """此刻有一张在问（物料 / 仓库那几步，或写前判定的题）。"""
    return bool((payload.get(line_items.ASKING) or {}).get("intake")) or line_ask.asking(payload)


def _settle(payload, outcome) -> list:
    """出题器的结果 → 消息：问完的出卡、取消的作废，再接它给的下一题 / 重问 / 旧按钮提示。"""
    messages = []
    for row in outcome.get("finished") or ():
        doc = _ready(row.get("ref"))  # loop-query: 一次只问一张，出题器每次最多回一张问完的
        if doc is not None and row.get("head"):
            # 开头那段问完：记下答过的键，接着问物料与仓库，再整份判定
            payload.setdefault(HEAD, {})[doc.name] = [answer.get("key") for answer in row.get("answers") or ()
                                                      if answer.get("key")]
            # overwrite-ok: 这里读出的 doc 只用来出题；同名照记「允许负库存」写回行选择时 line_items._seen_negallow 自己加锁重读再写
            messages += _items(payload, doc)  # loop-query: 同上，最多一张
        elif doc is not None:
            # 主档还在读的照旧挂着等读完；卡片「保存」时接着问的不挂，就此保存（ERP 单据保存即入账，Express 那边读到后自己补写）
            parked = row.get("waiting") and not _saving(payload, doc) and doc.status == intake.READY
            messages += _finished(payload, doc) if parked else _card_or_save(payload, doc)  # loop-query: 同上，最多一张
    for row in outcome.get("cancelled") or ():
        _forget_head(payload, row.get("ref"))
        _forget_save(payload, row.get("ref"))
        messages += _cancel(row.get("ref"))  # loop-query: 一次只问一张，最多取消一张
    return messages + list(outcome.get("messages") or ())


def _head(payload, doc):
    """先问开头这段（账套组 + 对方档，12-14）：有题回这一题的消息（这一张成了在问的）；没有、判不了回 None（照往下问）。"""
    from pearnly_erp_portal.express import precheck

    frappe.db.commit()  # 判定只读、判完可能整笔回滚：先把排队的改动落库
    try:
        outcome = line_ask.enqueue(payload, doc.company, [f"{precheck.INTAKE_PREFIX}:{doc.name}"], ref=doc.name,
                                   heading=line_items.heading(doc), head=True)
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="ERP LINE precheck question failed", message=frappe.get_traceback()[-1500:])
        payload.pop(line_ask.KEY, None)
        payload.setdefault(HEAD, {})[doc.name] = None  # 判定出错：物料与仓库照问，之后照出卡（同 `_precheck` 出错）
        return None
    return list(outcome.get("messages") or ()) if line_ask.asking(payload) else None


def _forget_head(payload, name):
    """取出并删掉这张在开头那段答过的键（没有回空元组；开头那段判定出错回 None）；会话里没别的了连键一起删。"""
    heads = payload.get(HEAD) or {}
    asked = heads.pop(name, ())
    if not heads:
        payload.pop(HEAD, None)
    return asked


def _items(payload, doc) -> list:
    """开头那段之后：物料与仓库，没有题再写前判定（没题出卡）。已存成单据的（停在「要人选」）行与仓早已定，只问写账要的。"""
    if doc.status == intake.CONFIRMED:
        return _precheck(payload, doc)
    question = line_items.start(doc, payload)
    return [question] if question else _precheck(payload, doc)


def _precheck(payload, doc) -> list:
    """物料与仓库定完的这张：交共用出题器问写账前置判定剩下的项（开头那段答过的不再问）；没有题回这张的卡。"""
    from pearnly_erp_portal.express import precheck

    asked = _forget_head(payload, doc.name)
    if asked is None:
        return _card_or_save(payload, doc)  # 开头那段判定已出错：不再判，照出卡（卡片「保存」接着问的照常保存，保存那一步再判）
    frappe.db.commit()  # 判定只读、判完可能整笔回滚：先把这张刚定的行与仓落库
    try:
        outcome = line_ask.enqueue(payload, doc.company, [f"{precheck.INTAKE_PREFIX}:{doc.name}"], ref=doc.name,
                                   heading=line_items.heading(doc), asked=asked)
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="ERP LINE precheck question failed", message=frappe.get_traceback()[-1500:])
        payload.pop(line_ask.KEY, None)
        return _card_or_save(payload, doc)
    return _settle(payload, outcome)


def _again(payload) -> list:
    """此刻在问的那道题原样再出一次（带快捷回复）：LINE 只在最后一条消息上挂快捷回复，回了「排队中」或别的话，原来那道题的按钮
    就看不见了（11-19 真机）。物料 / 仓库那几步按这一张、这一步重出（按钮照样认）；写前判定的题用共用出题器现有的出题函数重出
    （这一题的按钮换新的一组，之前那组作废）。"""
    asking = payload.get(line_items.ASKING) or {}
    if asking.get("intake"):
        doc = _ready(asking["intake"])
        question = line_items.current(doc, asking) if doc is not None else None
        return [question] if question else []
    batch = (payload.get(line_ask.KEY) or {}).get("current")
    if batch and batch.get("question"):
        return [line_ask._render(batch, line_ask._default())]
    return []


def open_question(line_user_id):
    """这个 LINE 用户此刻在等答的那道题（`line_out` 在别的消息末尾重带用）；没有回 None。只读：不改会话、不作废已发的按钮——
    物料 / 仓库题按这一张、这一步重出；写前判定的题在会话副本上按同一个序号重出（按钮与已发的那组一样，认同一题），正在等填数的重出
    填数提示，正在显示搜索结果的重出那组结果。"""
    payload = _session(line_user_id)
    asking = payload.get(line_items.ASKING) or {}
    if asking.get("intake"):
        return line_items.current(_doc(asking["intake"]), dict(asking))
    batch = copy.deepcopy((payload.get(line_ask.KEY) or {}).get("current"))
    if not batch or not batch.get("question"):
        return None
    backend = line_ask._default()
    batch["seq"] = int(batch.get("seq") or 0) - 1  # 下面的出题函数会加一：回到会话里的这一题的序号
    entry = batch.get("entry")
    if entry:
        return line_ask._entry_prompt(batch, {"code": entry["code"], "label": entry["label"], "entry": entry["entry"]}, backend)
    shown, codes = list(batch.get("shown") or ()), [option["code"] for option in batch["question"]["options"]]
    if shown and shown != codes:  # 正显示打字搜到的结果：标签已是写给人看的整句（「编码 名称」），原样再出
        rows = [{"code": code, "ref": "", "name": label}
                for code, label in zip(shown, batch.get("shown_labels") or ())]
        return line_ask._results(batch, rows, False, backend)
    return line_ask._render(batch, backend)


# 一次回复最多 5 条（LINE）：排着的卡装到这一页放不下就停，最后一条是「还有 N 张」+【继续】，点了用那次的回复令牌放下一页——
# 不走收费推送（11-30 副本：答题期间排队 ≥ 6 张，答完一次放出超过 5 张卡，多出 1 次 push；主会话 12-03 定这个做法）。
# 怎么装是共用件 `pearnly_core.line_ui.more.fill`（12-18 Cowork 接同一份）：每张按它真实出的条数装（一张卡 1 条；先一句原因再卡
# 2 条，:func:`cards_of`），装不下的那一张的消息留到下一页最前面（会话里的 :data:`CARRY`）。


def _more_data(count) -> str:
    """【继续】的数据（`line_items.answer` 的 ``v=more`` 接住，:func:`more`）。n：还剩几张，每页不同——同一份数据 3 秒内再点会被
    共用层当成连点（`line_lane` 连点一节）。"""
    from urllib.parse import urlencode

    return urlencode({"a": line_items.ACTION, "v": line_items.MORE, "n": count})


# ── 没出卡的名单（会话过期、换成别的流程也不丢，共用 `line_ui.waiting`） ──────────────────────────


def _held(payload) -> list:
    """会话里此刻还没出卡的票，按先后：在问的、上一页装不下的、排着的、等主档读完的。"""
    current = (payload.get(line_ask.KEY) or {}).get("current") or {}
    names = [(payload.get(line_items.ASKING) or {}).get("intake"), current.get("ref"),
             payload.get(CARRY_OF) if payload.get(CARRY) else None, *(payload.get(WAITING) or ()),
             *(name for name, row in (payload.get(READING) or {}).items() if row.get("open"))]
    return list(dict.fromkeys(name for name in names if name))


def _elsewhere(line_user_id) -> bool:
    """会话此刻归别的流程（收款）：不动它。"""
    from pearnly_core import line_session

    state = (line_session.get_session(line_user_id) or {}).get("state")
    return bool(state) and state != line_flow.STATE


def _adopt(line_user_id, payload, done=()) -> set:
    """名单里有、会话里没有的（上一次会话过期 / 被收款换掉时留下的）接到排队最后；已处理掉的不接。``done``：这一步刚问完 / 取消的，
    已从会话拿下、名单还没写回。回这次从名单读到的全部票名（:func:`_keep` 写回时只动读到过的）。"""
    from pearnly_core.line_ui import waiting

    held = {*_held(payload), *done}
    listed = [row["name"] for row in waiting.listed(line_flow.STATE, line_user_id)]
    names = [name for name in listed if name not in held and _ready(name) is not None]  # loop-query: 本人发了没出卡的几张，平常没有
    if names:
        payload[WAITING] = list(payload.get(WAITING) or ()) + names
    return set(listed)


def reminder(line_user_id):
    """有没出卡的票、此刻又没在问也没在办别的流程：「还有 N 张」+【继续】；没有回 None。`line_out` 接在回话最后。只读。"""
    from pearnly_core.line_ui import more as line_more, waiting

    rows = waiting.listed(line_flow.STATE, line_user_id)
    if not rows or _elsewhere(line_user_id) or _busy(_session(line_user_id)):
        return None
    left = frappe.db.count(intake.DOCTYPE, {"name": ["in", [row["name"] for row in rows]], "status": intake.READY})
    return line_more.message(left, _more_data(left)) if left else None


def more(line_user_id, reply_token):
    """点了「还有 N 张」的【继续】：放下一页（同 :func:`_drive`）；会话过期了的从名单接回来；没有排着的了（已放完）回「此选项已失效」。"""
    forget_awaiting()  # 上一个事件出错留下的记号不带进这一步
    from pearnly_core import line_session

    with line_session.serialized(line_user_id):
        payload = _session(line_user_id)
        known = set() if _elsewhere(line_user_id) else _adopt(line_user_id, payload)
        reading = _still_reading(payload) if payload and not _busy(payload) and not (
            payload.get(WAITING) or payload.get(CARRY)) else None
        if reading is not None:
            messages = [_reading(reading)]  # 等读取那句的【继续】：还没读完，再说一次
        elif not payload or not (payload.get(WAITING) or payload.get(CARRY)) or _busy(payload):
            messages = [_text(_(STALE))] + (_again(payload) if payload and _busy(payload) else [])
        else:
            seen = set(payload.get(WAITING) or ())
            # 读与写都在这个人的串行块里（同 `begin`）；写回前再并上别人刚排进来的（:func:`_keep`）
            messages = _keep(line_user_id, payload, seen, _drive(payload), known)  # overwrite-ok: 本人串行块内加锁读，_keep 写回前重读并上别人新排的票
    send(line_user_id, messages, reply_token)


def _start_next(payload) -> list:
    """排着的下一张开始：先账套组与对方档，再物料与仓库，再写前判定；没有题就出卡（问完要保存的照常保存）。回它这次要出的消息。"""
    name = payload[WAITING].pop(0)
    doc = _ready(name)
    if doc is None:
        _forget_save(payload, name)  # 排着的时候从卡片上取消、在网页上提交了
        return []
    payload[CARRY_OF] = doc.name  # 这一页装不下它时（:data:`CARRY`）知道是哪张
    if doc.status == intake.READY and intake.lacking(doc):
        return _card_or_save(payload, doc)  # 缺供应商、单号，答什么都存不了：不问，直接出写着原因的卡（D-134，同 Cowork `line.ask`）
    if doc.status == intake.READY:
        line_items.adopt(doc, payload)  # 这一批刚在 LINE 里选过的仓沿用
    return _head(payload, doc) or _items(payload, doc)


def _drive(payload, messages=()) -> list:
    """没有在问的：排着的（先上一页留下的 :data:`CARRY`）逐张开始，直到有一张在问或排空；一次回复装不下的停住，后面接「还有 N 张」
    （共用 `line_ui.more.fill`）。"""
    from pearnly_core.line_ui import more as line_more

    _release(payload)  # 等主档等够了还没被叫醒的：照出卡（这个人此刻在 LINE 里有动作）
    if _busy(payload):
        return list(messages)
    # 刚存下一张要等回执的（:data:`AWAITING`）：它的结果 / 兜底排在这一页最前面（`handlers._await`），装页时先占一条（``None``），不让末尾那条被截掉
    room = [None] if getattr(frappe.local, AWAITING, None) else []

    def start():
        """一次回复只等得了一张的回执：已有一张在等，下一张又是问完要保存的（D-124）就停在这里，点【继续】再开始它。"""
        if not getattr(frappe.local, AWAITING, None):
            messages = _start_next(payload)  # overwrite-ok: 读改写收单在 `_start_next`（基线登记的存量），这里只转交它出的消息
            return [None, *messages] if getattr(frappe.local, AWAITING, None) else messages
        if payload[WAITING][0] in (payload.get(SAVE_AFTER) or ()) and _ready(payload[WAITING][0]) is not None:
            return [line_more.message(len(payload[WAITING]), _more_data(len(payload[WAITING])))]
        return _start_next(payload)  # overwrite-ok: 同上

    # overwrite-ok: 读改写收单在 `_start_next`（基线登记的存量）；这里只按页转交它出的消息
    messages, carry = line_more.fill([*room, *messages], start, lambda: _busy(payload),  # loop-query: 一个文件里的几张票逐张开始，遇到要问的就停
                                     lambda: len(payload.get(WAITING) or ()), _more_data, payload.pop(CARRY, None))
    messages = [message for message in messages if message is not None]
    if carry is not None:
        payload[CARRY] = carry
    else:
        payload.pop(CARRY_OF, None)
    if not payload.get(WAITING):
        payload.pop(WAITING, None)
    return messages


# ── 入口 ─────────────────────────────────────────────────────────────────────


def _keep(line_user_id, payload, seen, messages=(), known=()) -> list:
    """写回会话前再读一次，并上别人刚排进来的票（``seen`` 外的，`begin` 交进来的）再写：一次发几张、几张同时识别完时，
    读会话与写回之间有人排进来，原来整份写回就把它盖掉了，那张一直不出（12-03 拼车 E9，第 2 张 LI-231194 停在待出卡）。
    此刻没在问的，并进来的接着开始（同 :func:`_drive`）。回补出的消息。"""
    messages = list(messages)
    fresh = line_flow.choices(line_user_id)
    known = {*known, *_held(fresh)}  # 这一步经手过的：从名单读到的、原来就在会话里的
    mine = list(payload.get(WAITING) or [])
    extra = [name for name in fresh.get(WAITING) or [] if name not in seen and name not in mine]
    if extra:
        payload[WAITING] = mine + extra
        if not _busy(payload):
            messages = _drive(payload, messages)  # overwrite-ok: messages 是发给 LINE 的消息，不写回收单
    line_flow.keep(line_user_id, payload)  # overwrite-ok: 调用方都在本人串行块内；刚重读并上了别人新排的票，其余键以本次为准
    from pearnly_core.line_ui import waiting

    waiting.save(line_flow.STATE, line_user_id, [{"name": name} for name in _held(payload)], known)
    return messages


def _queued(line_user_id) -> list:
    """正在答别的票、这张排在后面：回一句「排队中」，在问的那道题的按钮挂在这一句上（快捷回复只挂在最后一条上）；不再整段重发题目——
    一次发 5 张时同一道题连出 5 遍（12-03 拼车 E9）。共用 `question.queued`（同 Cowork，12-24）：题按同一个序号重出，已发的、还在
    待取箱里的那组按钮都照样认。"""
    from pearnly_core.line_ui import question

    asked = open_question(line_user_id)
    return (question.queued(line_user_id, asked) if (asked or {}).get("quickReply")
            else [_text(question.queued_text()), *([asked] if asked else [])])


def begin(line_user_id, names):
    """识别完的几张票（`intake.run`）：回这次要发的消息（卡 / 第一题；正在问别的就排在后面、回「排队中」）。
    会话已过期或已换成别的流程（收款）回 None：调用方照旧直接出卡（卡片「保存」照判定兜底）。

    整段在这个人的串行块里（`line_session.serialized`，与 LINE 事件、别的票识别完同一把锁；调用方进块前已提交）：块里读会话是
    加锁读，`_precheck` 中途提交放掉行锁也没人能插进来改会话，两张票同时识别完、识别完时本人正在答题，都不会互相整份盖掉
    （④ 第二期 L6）。锁到点（超 60 秒）后别人改过，写回时照旧报保存前比对，调用方降级直接出卡，不静默盖掉。"""
    forget_awaiting()  # 上一个事件出错留下的记号不带进这一步
    from pearnly_core import line_session

    with line_session.serialized(line_user_id):
        payload = _session(line_user_id)
        if not payload:
            return None
        waiting = list(payload.get(WAITING) or [])
        if not waiting and not _busy(payload):
            # 新的一批：上一批答过的物料不再沿用（`line_items.BATCH_ITEMS` 只管同一批，code-review 12-03：留在会话里会把几天后的票
            # 照旧答案定下、不再问）
            payload.pop(line_items.BATCH_ITEMS, None)
        payload[WAITING] = waiting + [name for name in names if name not in waiting]
        known = _adopt(line_user_id, payload)
        seen = set(payload[WAITING])
        messages = _drive(payload)
        if not messages and _busy(payload):
            messages = _queued(line_user_id)  # 正在答别的票：这张排在后面
        # overwrite-ok: messages 是发给 LINE 的消息，不写回收单；手里没有回复令牌，刚存下要等回执的兜底那句一起交调用方发
        return awaited(_keep(line_user_id, payload, seen, messages, known))


def after_items(line_user_id, payload, reply_token, doc=None, cancelled=None):
    """`line_items` 问完一张（``doc``）：接着问写前判定，问完出卡；在物料 / 仓库那几步点了「取消」（``cancelled``）：这张作废。
    然后接排着的下一张。"""
    forget_awaiting()  # 上一个事件出错留下的记号不带进这一步
    known = _adopt(line_user_id, payload, [row.name for row in (doc, cancelled) if row is not None])
    seen = set(payload.get(WAITING) or [])
    if doc is not None:
        messages = _precheck(payload, doc)
    else:
        if cancelled is not None:
            _forget_head(payload, cancelled.name)
            _forget_save(payload, cancelled.name)
        messages = _cancel(cancelled.name) if cancelled is not None else [_text(_("Cancelled"))]
    # overwrite-ok: 回给 LINE 的消息，不写回收单
    send(line_user_id, _keep(line_user_id, payload, seen, _drive(payload, messages), known), reply_token)


def _after(line_user_id, payload, outcome, reply_token):
    forget_awaiting()  # 上一个事件出错留下的记号不带进这一步
    known = _adopt(line_user_id, payload, [row.get("ref") for key in ("finished", "cancelled") for row in outcome.get(key) or ()])
    seen = set(payload.get(WAITING) or [])
    # overwrite-ok: 回给 LINE 的消息，不写回收单
    send(line_user_id, _keep(line_user_id, payload, seen, _drive(payload, _settle(payload, outcome)), known), reply_token)


def ask_before_save(line_user_id, name, reply_token) -> bool:
    """卡片「保存」时这张还有没答的题（D-115，12-25 真机：同一批两张票同一个新品名、单位不同，第二张保存时只回「单位 · 品名」+【编辑】，
    不说要做什么）：照出卡前同一套接着问（开头那段 → 物料与仓库 → 写账前置判定剩下的，共用出题器），问完就在那一步保存
    （:func:`_card_or_save`）；一道题都问不出（只能在编辑页定的）也在这里再存一次，回保存那一步的话（照旧是要定的项 +【编辑】）。
    正在问别的票（D-124）：这张排到在问的那张后面、记着问完要保存，回「排队中」+ 当前这道题的按钮，轮到它再接着问；在问的就是这张，再出
    这道题。回 False：不在这里问（会话归别的流程、这张已不可保存），调用方照旧回原因 +【编辑】。
    会话已过期的接着开一段（只放这几项提问，不带上传前的几步）。"""
    forget_awaiting()  # 上一个事件出错留下的记号不带进这一步
    from pearnly_core import line_session

    if _elsewhere(line_user_id):
        return False
    with line_session.serialized(line_user_id):
        payload = _session(line_user_id)
        doc = _ready(name)
        if doc is None:
            return False
        busy = _busy(payload)
        if busy and _held(payload)[:1] == [name]:
            question = open_question(line_user_id)
            if question:
                send(line_user_id, [question], reply_token)
            return bool(question)
        known = _adopt(line_user_id, payload, [name])
        payload[WAITING] = [row for row in payload.get(WAITING) or () if row != name]
        if not payload[WAITING]:
            payload.pop(WAITING, None)
        _forget_save(payload, name)
        payload[SAVE_AFTER] = [*(payload.get(SAVE_AFTER) or ()), name]
        seen = set(payload.get(WAITING) or ())
        if busy:
            payload[WAITING] = [name, *(payload.get(WAITING) or ())]
            # overwrite-ok: 同下，本人串行块内加锁读，_keep 写回前重读并上别人新排的票
            send(line_user_id, _keep(line_user_id, payload, seen, _queued(line_user_id), known), reply_token)
            return True
        # overwrite-ok: 这里读出的 doc 只用来出题（同 `_start_next`）；写行选择时 line_items 自己加锁重读再写
        messages = _head(payload, doc) or _items(payload, doc)
        # overwrite-ok: 本人串行块内加锁读，_keep 写回前重读并上别人新排的票
        send(line_user_id, _keep(line_user_id, payload, seen, messages, known), reply_token)
        return True


def _done_elsewhere(line_user_id):
    """在问的那张已存成单、题已在别处答完（网页、别人先点）：回它此刻的结果；别的回 None（D-186，原来只说「该选项已失效」）。只读。"""
    payload = line_flow.choices(line_user_id)
    asked = (payload.get(line_items.ASKING) or {}).get("intake") or ((payload.get(line_ask.KEY) or {}).get("current") or {}).get("ref")
    if not asked or not frappe.db.exists(intake.DOCTYPE, asked):
        return None
    doc = _doc(asked)
    if doc.status != intake.CONFIRMED or doc.sent_by != frappe.session.user or _held_for_choice(doc):
        return None
    return line_cards.result(doc, final=True)


def told_elsewhere(line_user_id, reply_token) -> bool:
    """在问的那张已在别处答完：回它的结果、接着问排着的，回 True；不是回 False、什么都不做。物料与仓库那几步
    （`line_items.answer`）、出题器的按钮都经这里；打的数字不管：它同时是菜单卡上的编号，分不开。"""
    done = _done_elsewhere(line_user_id)
    if not done:
        return False
    payload = _session(line_user_id)
    if payload:
        if _held(payload):  # 后面还排着票：结果不带按钮——一页以按钮收尾，排着的就出不来（`line_ui.more.fill`）
            done = {key: value for key, value in done.items() if key != "quickReply"}
        _after(line_user_id, payload, {"messages": [done]}, reply_token)  # overwrite-ok: 回给 LINE 的消息，不写回收单
    else:
        send(line_user_id, [done], reply_token)
    return True


def answer(line_user_id, user, data, reply_token):
    """出题器的按钮点回来（``a=precheck``）：只认在问的这一张、这一题（出题器判）；这张已在别处答完的回它的结果，排着的接着问；会话过期了
    从没出卡的那一张重新开始问（:func:`more`），一张都没有回「此选项已失效」。"""
    if told_elsewhere(line_user_id, reply_token):
        return None
    payload = _session(line_user_id)
    if not payload:
        return more(line_user_id, reply_token)
    _after(line_user_id, payload, line_ask.postback(payload, data, user=user), reply_token)


def text(line_user_id, user, text, reply_token) -> bool:
    """有题在等答时收到的文字。写前判定的题：打编号选、搜索题打名称或编码找，别的回没找到并重问（出题器判）；物料 / 仓库那几步
    （打名称找物料、找仓库已由 `line_items.search` 先认）：打的字与答题无关，重发这道题（不回「请点击下方菜单开始」，11-19 真机）。
    没题在等答、正在重选上传前的几步、打的是「ซื้อ / ขาย」这类开始词时返回 False，交给别的流程（菜单词在调用方之前已认）。"""
    payload = _session(line_user_id)
    wanted = str(text or "").strip()
    if not _busy(payload) or not wanted:
        return False
    if payload.get("direction") and not line_flow.ready(payload):
        return False  # 答题中又点菜单重选上传前的几步：打的字是给那几步的
    if not wanted.isdigit() and wanted.casefold() in line_flow.DIRECTION_WORDS:
        return False
    if not line_ask.asking(payload):
        messages = _again(payload)
        if not messages:
            return False
        line_flow.keep(line_user_id, payload)
        send(line_user_id, messages, reply_token)
        return True
    outcome = line_ask.text(payload, wanted, user=user)
    if outcome is None:
        return False
    _after(line_user_id, payload, outcome, reply_token)
    return True


__all__ = ["CARRY", "HEAD", "KEPT", "PREFIX", "WAITING", "after_items", "answer", "ask_held", "awaited", "begin", "cards_of", "is_step", "open_question", "send", "text", "write_answered", "write_failed"]
