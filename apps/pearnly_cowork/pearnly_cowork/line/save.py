"""LINE 识别卡片「保存」（用户 11-18）：按钮出不出、点了之后回什么。推送本身在 `push.application.card_save`。

保存之后（用户 11-22，`pearnly_core.line_ui.receipt`）：推出去了先显示 LINE 自带的三个点，推送回执落库（票上的推送状态变了，
``cowork_push_state_changed`` → :func:`pushed`）时用这次的回复令牌回「成功 · Express 单号」/「失败 · 原因」+【编辑】；等不到回
「录入中」+【查看结果】，之后失败 / 结果不明的推送一次（:func:`owed`，12-03 NLT #6）。科目表还在读时同样先三个点，读好了（连接读完，`connections.refresh`）接着保存并回结果；等不到回原来那句
+【编辑】【查看结果】（点了重试保存）。状态词同录入列表（录入中 / 成功 / 失败）。"""
from urllib.parse import urlencode

import frappe
from frappe import _

SAVE_ACTION = "cowork_save"  # 卡片「保存」的 postback（`cards._card` 里写字面量：产品地图按它认入口）
CANCEL_ACTION = "cowork_cancel"  # 卡片「取消」
RESULT_ACTION = "cowork_result"  # 「录入中」后的【查看结果】（a=cowork_result&n=…，用户 11-22）
HISTORY = "Cowork OCR History"


def drop(name) -> None:
    """出卡前的提问里点了「取消」（`line.ask`，用户 11-19）：这张票照卡片「取消」处理（`card_save.cancel`）；回话由调用方发。
    出错记日志、不抛（取消不能把后面排着的票卡住）。"""
    try:
        from pearnly_cowork.push.application import card_save

        card_save.cancel(name)
        frappe.db.commit()
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="Cowork LINE question cancel failed", message=frappe.get_traceback()[-1500:])


def key(name) -> str:
    """LINE 上在等这张票保存结果的键（`pearnly_core.line_ui.receipt`）。"""
    return f"cowork:save:{name}"


def _edit(name) -> dict:
    from pearnly_core.account import line_login

    uri = line_login.entry_url("/desk/pearnly-intake/new/" + name)
    return {"type": "action", "action": {"type": "uri", "label": str(_("Edit"))[:20], "uri": uri}}


def _view(name) -> dict:
    label = str(_("View result"))[:20]
    return {"type": "action", "action": {"type": "postback", "label": label,
                                         "data": urlencode({"a": "cowork_result", "n": name}),  # = RESULT_ACTION（字面量：产品地图按它认入口）
                                         "displayText": label}}


def _stopped(name, text) -> dict:
    return {"type": "text", "text": str(text or "-")[:2000], "quickReply": {"items": [_edit(name)]}}


def _busy(name, cancel=False) -> dict:
    """等锁（1205）或冲突重来用尽（同 ERP 卡片，12-02 取号等锁）：什么都没推，回「失败 · 请稍后重试」+ 快捷回复同一个按钮再交同一张。"""
    label = str(_("Cancel") if cancel else _("Save"))[:20]
    data = urlencode({"a": "cowork_cancel" if cancel else "cowork_save", "n": name})  # = CANCEL_ACTION / SAVE_ACTION
    return {"type": "text", "text": " · ".join((str(_("Failed")), str(_("Please try again later")))),
            "quickReply": {"items": [{"type": "action", "action": {"type": "postback", "label": label,
                                                                    "displayText": label, "data": data}}]}}


def _entering(name, why="") -> dict:
    """「录入中」+【查看结果】（同列表）；``why``：此刻要人处理的原因（电脑离线），另起一行（同 ERP `line_cards.entering`）。"""
    text = "\n".join(part for part in (_("Entering"), why) if part)
    return {"type": "text", "text": text, "quickReply": {"items": [_view(name)]}}


def _outcome(name):
    """推出去之后此刻的结果消息：成功 · Express 单号 / 失败 · 原因 +【编辑】；还在录入回 None；没推过回 False。"""
    from pearnly_cowork.push.application import card_save

    found = card_save.outcome(name)
    if found["status"] == "success":
        # 新建的对方档地址没写全：另起一行说明没写进去的是哪一截（同 ERP `line_cards.result`，12-22）
        head = " · ".join(part for part in (_("Succeeded"), found["docnum"]) if part)
        return {"type": "text", "text": "\n".join(part for part in (head, found["reason"]) if part)[:2000]}
    if found["status"] == "failed":
        return _stopped(name, " · ".join(part for part in (_("Failed"), found["reason"]) if part))
    if found["status"] == "unknown":
        # 结果不明：沿用已有词，只给【查看结果】，不给【编辑】（改了再存会重推、可能重复入账）；核对在录入列表 / CC 待处理
        return {"type": "text", "text": _("Result unknown"), "quickReply": {"items": [_view(name)]}}
    if found["status"] == "pending":
        # 能写的电脑都关着：当场回「录入中 · 电脑离线」，不干等到兜底（12-03 B 下半截）；电脑在线的照常等回执
        return _entering(name, found["reason"]) if found.get("reason") else None
    return False


def _save(name, cancel=False):
    """保存（或取消）这张票：回 ``(这次的结果, 要回的消息)``；推出去在等回执时消息是 None。出错照原样回一句、什么都不推。"""
    from pearnly_core.transaction import conflicts

    try:
        from pearnly_cowork.push.application import card_save

        result = card_save.cancel(name) if cancel else card_save.save(name)
    except (frappe.ValidationError, frappe.PermissionError) as error:
        frappe.db.rollback()
        frappe.clear_messages()
        if conflicts.is_busy(error):
            return {}, _busy(name, cancel)  # 等锁试过仍不行回的「请稍后重试」
        return {}, {"type": "text", "text": frappe.utils.strip_html(str(error)) or _("Not permitted")}
    except (conflicts.Exhausted, conflicts.RollbackFailed):
        frappe.db.rollback()
        frappe.clear_messages()
        return {}, _busy(name, cancel)
    except Exception as error:
        if conflicts.is_busy(error):
            frappe.db.rollback()
            frappe.clear_messages()
            return {}, _busy(name, cancel)
        # 意外的错（11-19 真机：一处写错的表名让保存直接抛错、LINE 一句都不回）：记日志，回「失败」，什么都不推
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="Cowork LINE card save failed", message=frappe.get_traceback()[-1500:])
        return {}, {"type": "text", "text": _("Failed")}
    frappe.db.commit()
    if result.get("cancelled"):
        return result, {"type": "text", "text": _("Cancelled")}
    if cancel and result.get("kept"):
        # 取消时这张已推出去 / 结果不明：回它此刻的结果（成功 · 单号 / 结果不明），不说「已保存」；还在录入的同「保存」等回执
        # （回 None：`reply` 先三个点、回执到了回结果，等不到才回「录入中」）。已完成（仅识别）的照旧「已保存」
        now = _outcome(name)
        if now is None or now:
            return result, now
    if result.get("saved") or result.get("kept"):
        return result, {"type": "text", "text": _("Saved")}
    if result.get("wait"):
        return result, {"type": "text", "text": str(result["stop"] or "-")[:2000],
                        "quickReply": {"items": [_edit(name), _view(name)]}}
    if result.get("stop"):
        return result, _stopped(name, result["stop"])
    return result, _outcome(name) or None


def taken_back(name) -> str:
    """这张此刻是不是停在「被人撤回了」：撤掉的那条推送记录名，不是回空串。点「保存」、开始问题时记下，之后变了就是这中间被人撤回的。"""
    from pearnly_cowork.push.application import card_save

    return card_save.outcome(name).get("taken_back") or ""


def _taken_since(name, before):
    """从 ``before``（:func:`taken_back` 当时的值；None = 人此刻点的「保存」，不比）到此刻之间被人撤回了：回要说的那句（已撤回 +【编辑】）；
    没有回 None。"""
    from pearnly_cowork.push.application import card_save

    now = taken_back(name) if before is not None else ""
    return _stopped(name, card_save.outcome(name)["reason"]) if now and now != before else None


def reply(name, reply_token, cancel=False, ask=True, before=None):
    """postback 入口：推出去了先三个点、等回执回结果（见模块说明）；停下回原因 + 快捷回复「编辑」。``cancel``：卡片「取消」。
    ``before``：保存前接着问题的，开始问时的 :func:`taken_back`——答题途中别人推了又撤回的不替他再推（D-172，同 ERP）。"""
    from pearnly_core import line
    from pearnly_core.line_ui import receipt as line_receipt

    taken = None if cancel else _taken_since(name, before)
    if taken:
        line.reply(reply_token, [taken])
        return
    before = "" if cancel else taken_back(name)
    result, message = _save(name, cancel)
    if result.get("open") and not cancel and ask and _asked(name, reply_token):
        return  # 还要人选：在 LINE 里接着问，问完照这里存（D-116）
    if message is not None and not result.get("wait"):
        # 推送当场就停在「要人选」的（没有等回执）：同样接着问（:func:`_asked_or`）
        line.reply(reply_token, [message] if cancel or not ask or result.get("open") else _asked_or(name, _line_user(), message))
        return
    fallback = [message] if message is not None else [_entering(name)]
    topics = [f"cowork:refresh:{result['connection']}"] if result.get("wait") and result.get("connection") else []
    started = line_receipt.start(key(name), _line_user(), reply_token, fallback,
                                 resume="pearnly_cowork.line.save.resume", owed="pearnly_cowork.line.save.owed",
                                 # 在等科目表的带上等的人：读好以后判出还要人选，续办（:func:`resume`）在 LINE 里接着问
                                 # 推出去的同样带上：停在「要人选」的接着问（:func:`_asked_or`）
                                 # 点「保存」以后被人撤回的，续办不再推（``before``）
                                 args={"name": name, "to": _line_user(), "before": before}, topics=topics)
    if not started:
        line.reply(reply_token, fallback)
        return
    if result.get("wait"):
        line_receipt.recheck(key(name))  # 判「在等科目表」到登记之间可能已经读好了：续办（:func:`resume`）自己判
        return

    def arrived():
        """交单到这里之间回执已经到了：当场回结果。"""
        now = _outcome(name)
        return _asked_or(name, _line_user(), now) if now else None

    line_receipt.recheck(key(name), arrived)


def _asked(name, reply_token) -> bool:
    """卡片「保存」判出还要人选（`card_save` 的 ``open``）：照出卡前那套在 LINE 里接着问（`line.ask.ask_before_save`），问完再存；
    正在答别的票就排在它后面、回「排队中」（D-124）；问不了（出卡前那套问不出题）、出错（记日志）回 False，照旧回「需要选择」+【编辑】。"""
    from pearnly_cowork.line import ask

    try:
        return ask.ask_before_save(_line_user(), name, reply_token)
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        ask.forget_saving()
        frappe.log_error(title="Cowork LINE save question failed", message=frappe.get_traceback()[-1500:])
        return False


def _line_user() -> str:
    """这次 webhook 事件的 LINE 用户（`handlers.handle` 开的 ``line.batch`` 记着收件人）。"""
    return (getattr(frappe.local, "pearnly_line_batch", None) or {}).get("to") or ""


def resume(name, to="", before=""):
    """（`line_receipt` 的短任务，按发单人的身份与语言）推送回执到了、或科目表读好了：推出去了回结果（还在录入回 None 接着等）；
    还没推（在等科目表）就接着保存，停下回原因，又在等回 None。读好以后判出还要人选（``open``）：同点「保存」，在 LINE 里接着问
    （`line.ask.questions_on_save`，题用等着的那张回复令牌回；``to``：等的人），问不了才回原因 +【编辑】（D-116）。
    点「保存」以后推出去、又被人撤回的（票上清回「没推」，和在等科目表的看着一样）：回「已撤回」，不替他再推（``before``，D-172）。"""
    now = _outcome(name)
    if now:
        return _asked_or(name, to, now)
    if now is None:
        return None
    taken = _taken_since(name, before)
    if taken:
        return [taken]
    result, message = _save(name)
    if result.get("wait") or message is None:
        return None
    if result.get("open") and to:
        asked = _questions(name, to)
        if asked:
            return asked
    return [message]


def _asked_or(name, to, message) -> list:
    """要回的结果；推送停在「要人选」的（例如 MR.ERP 里有同名的对方、要现读才知道，D-138，12-27），直接换成那道题：不用再点一次「保存」。
    问完照原来的「保存」再推（`line.ask`）；问不了的照旧回原因 +【编辑】。正在答别的票：先回这一句结果，题排到它后面。"""
    from pearnly_cowork.line import ask
    from pearnly_cowork.push.application import card_save

    if not to or not card_save.outcome(name).get("choice"):
        return [message]
    busy = ask.asking(to) not in ("", name)
    asked = _questions(name, to)
    return [message] if busy or not asked else asked


def _questions(name, to):
    """等科目表读好以后、或推送停下以后判出还要人选：接着问的第一道题（`line.ask.questions_on_save`）；问不了、出错（记日志）回 None。"""
    from pearnly_cowork.line import ask

    try:
        return ask.questions_on_save(to, name)
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        ask.forget_saving()
        frappe.log_error(title="Cowork LINE save question failed", message=frappe.get_traceback()[-1500:])
        return None


def _answered(name) -> bool:
    """推送停在「要人选」、题已经在别处答完了（网页、CC，或同一家的另一张票答过）：点【查看结果】照「保存」接着推（同 ERP，D-151）。
    只在人点了按钮时看，自动回结果的几处不看：推了又停在同一处时不会自己来回重推。"""
    from pearnly_core.write_precheck import line_ask
    from pearnly_cowork.assistant import precheck_source
    from pearnly_cowork.push.application import card_save

    if not card_save.outcome(name).get("choice"):
        return False
    try:
        found = precheck_source.line_ticket(name)
        return not found.get("refused") and bool(found.get("company")) and line_ask.settled(found["company"], [name])
    except Exception:
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="Cowork LINE save question failed", message=frappe.get_traceback()[-1500:])
        return False


def owed(name, to=""):
    """（`line_receipt.resume_owed` 的短任务，按发单人的身份与语言）回过兜底「录入中」之后推送有了结论：失败、结果不明回要推送的
    结果（12-03 NLT #6：只看到「录入中」以为已入账）；成功回 ``[]``（不推，点【查看结果】看得到）；还没结论回 None。"""
    from pearnly_cowork.push.application import card_save

    status = card_save.outcome(name)["status"]
    if status in ("failed", "unknown"):
        return _asked_or(name, to, _outcome(name))
    if status == "success":
        message = _outcome(name)
        return {"hold": [message]} if message else []  # 成功不推（12-18）：进本人的待取箱，下次在 LINE 里有动作时告诉
    return None


def pushed(history) -> None:
    """推送状态变了（``cowork_push_state_changed``，推送事务里）：LINE 上有人在等这张的结果就叫醒，提交后回结果。"""
    from pearnly_core.line_ui import receipt as line_receipt

    line_receipt.wake(key(history))


def show(name, reply_token) -> None:
    """【查看结果】：发单本人的这张此刻的状态（同录入列表的状态词）；还没推出去的、停在「要人选」而题已答完的（:func:`_answered`）照「保存」重试；
    被人撤回了的只说已撤回，要推点【编辑】或卡片「保存」（D-172）。"""
    from pearnly_core import line

    if frappe.db.get_value(HISTORY, name, "owner") != frappe.session.user:
        line.reply(reply_token, [{"type": "text", "text": _("Not permitted")}])
        return
    now = _outcome(name)
    taken = _taken_since(name, "") if now is False else None
    if taken:
        line.reply(reply_token, [taken])
        return
    if now is False or now and _answered(name):
        return reply(name, reply_token)
    if now:
        from pearnly_core.line_ui import receipt as line_receipt

        line_receipt.drop_owed(key(name))  # 有了结论、这次回复告诉了：不再推送（12-03 NLT #6）
    line.reply(reply_token, _asked_or(name, _line_user(), now) if now else [_entering(name)])
