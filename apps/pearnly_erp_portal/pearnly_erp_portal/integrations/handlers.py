"""ERP 的 LINE 事件处理器（通道侧）。

传输层（`pearnly_core.line`）负责验签、幂等与回执；这里只做 ERP 的分派：
绑定 / 解绑、菜单与录单前的选择（`line_flow`）、收单据（`intake`）。
业务口径见 docs/work/2026-09-25-erp-line-intake.md（用户 2026-09-25 定稿）。
"""
from urllib.parse import parse_qs

import frappe
from frappe import _

from pearnly_core import line, line_binding
from pearnly_core.line_ui import menu_card, tutorials
from pearnly_core.write_precheck import line_ask

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.integrations import (intake, line_cards, line_chat_menu, line_collection, line_flow, line_items, line_menu,
                                             line_out, line_questions)

# 解绑指令词是**用户手打的词**，所以按通道语言认，并容错中英泰三套写法：
# 认不出就等于这个功能对用户不存在。日文同 DMS（連携解除，11-08）。
UNBIND_WORDS = ("ยกเลิกการผูก", "ยกเลิกการเชื่อมต่อ", "解绑", "unbind", "連携解除")


def _is_unbind(text: str) -> bool:
    return text.strip().casefold() in {w.casefold() for w in UNBIND_WORDS}


def _display_name(user: str) -> str:
    """LINE 绑定回执里的人：姓名（共用显示名，用户 10-30）。"""
    from pearnly_core.account import names

    return names.display_name(user)


def _bind_with_code(user_id: str, text: str, reply_token: str) -> None:
    """把这条文本当绑定码试一次。认不出就回"码不对"。"""
    consumed = line_binding.consume_bind_code(text, line_user_id=user_id)
    if not consumed:
        line_out.reply(reply_token, [{"type": "text", "text": _("That code is not valid")}])
        return
    # 码是本人在网页上领的，但领码之后 LINE 可能已被管理员取消（团队管理那一勾）。
    if not guard.has("integration.manage", user=consumed["user"]):
        line_out.reply(reply_token, [{"type": "text", "text": _("LINE is not enabled for this account")}])
        return
    profile = line.get_profile(user_id) or {}
    line_binding.bind(user_id, consumed["user"], profile.get("displayName") or "")
    # 绑上就挂按岗位的那套菜单；同一次回复里带上菜单卡（主会话 12-01 Q3：第一个能用卡片的时刻，免费 reply）。
    line_menu.request_sync(user_id)
    bound_text = {"type": "text", "text": _("Bound to {0}").format(_display_name(consumed["user"]))}
    menu = line_chat_menu.card(consumed["user"])
    line_out.reply(reply_token, [bound_text, menu] if menu else [bound_text])


def _receive_document(user_id: str, bound: str, message: dict, reply_token: str) -> None:
    """收到图片/PDF：选好方向与各项的按这组选择留底并排队识别；没选完的先留在会话里，选完接着识别（`line_flow.not_ready`，O1）。"""
    choices = line_flow.choices(user_id)
    if not line_flow.ready(choices):
        _as(bound, line_flow.not_ready, user_id, bound, choices, reply_token, message)
        return
    intake.receive_line(user_id, bound, choices, message, reply_token)


def _as(bound, function, *args):
    """以绑定的这个账号做（webhook 本身是 Guest），做完还原：识别后追问按他查物料、算卡片金额，上传前那几步按他记住选择（12-18）。"""
    previous = frappe.session.user
    try:
        frappe.set_user(bound)
        return function(*args)
    finally:
        frappe.set_user(previous)


def _postback(user_id: str, bound, data: str, reply_token: str, event_id: str = "", picked: str = "") -> bool:
    """``picked``：日历按钮（datetimepicker）选的日期，LINE 放在 ``postback.params.date``（收款日期那一步用）。"""
    params = {key: values[0] for key, values in parse_qs(data or "").items()}
    action = params.get("a") or ""
    if not (action.startswith("mode:") or action in ("erp", line_items.ACTION, line_ask.ACTION, line_collection.ACTION,
                                                     line_cards.SAVE_ACTION, line_cards.CANCEL_ACTION, line_cards.RESULT_ACTION,
                                                     tutorials.ACTION)):
        return False
    if not bound:
        line_out.reply(reply_token, [{"type": "text", "text": _("Bind this account first")}])
        return True
    if not guard.has("integration.read", user=bound):
        line_out.reply(reply_token, [{"type": "text", "text": _("LINE is not enabled for this account")}])
        return True
    if action.startswith("mode:"):
        # 富菜单（新旧两套都是 `a=mode:purchase|sales`）与「เมนู」回的按钮。
        _as(bound, line_flow.start, user_id, bound, action[len("mode:"):], reply_token)
    elif action == tutorials.ACTION:
        _tutorial(user_id, bound, data, reply_token)  # 富菜单第 6 格「使用手册」、卡片第 6 行、打「6」，及其分类 / 主题（用户 12-01）
    elif action == line_collection.ACTION:
        # 收款（富菜单第 4 格、「เมนู」里的按钮、收款各步与确认卡）：权限与规则在 `collection.service`
        line_collection.answer(user_id, bound, data, reply_token, event_id, picked=picked)
    elif action == line_cards.SAVE_ACTION:
        _as(bound, _save_card, params.get("n") or "", reply_token)  # 卡片「保存」（用户 11-18）
    elif action == line_cards.CANCEL_ACTION:
        _as(bound, _save_card, params.get("n") or "", reply_token, intake.cancel_card)  # 卡片「取消」（用户 11-19）
    elif action == line_cards.RESULT_ACTION:
        _as(bound, _show_result, params.get("n") or "", reply_token)  # 「录入中」后的【查看结果】（用户 11-22）
    elif action == line_items.ACTION:
        _as(bound, line_items.answer, user_id, bound, data, reply_token)  # 识别后按行追问（11-06 按行选物料与库存）
    elif line_questions.is_step(data):
        # 出卡前问写账前置判定的题（共用出题器，用户 11-19 问完再出卡）
        _as(bound, line_questions.answer, user_id, bound, data, reply_token)
    else:
        # 上传前那几步（公司 / 账套 / 对方 / 付款）同样以绑定的这个账号做：记住的账套记的是他（真机 12-18 记成了 Guest）
        _as(bound, line_flow.answer, user_id, bound, data, reply_token)
    return True


def _tutorial(user_id, bound, data, reply_token):
    """「使用手册」：选功能 → 选主题 → 视频，两步都是文字 + 快捷按钮（共用 `tutorials`，目录在 R2，加视频不部署）。看手册不动会话；
    快捷按钮只挂在最后一条消息上，两步后面都不接重出的题（主会话 12-03）；目录里没有可播内容 → 回主菜单卡（主会话 12-01）。"""
    messages = line_chat_menu.tutorial(data)
    if messages is None:
        _menu_reply(user_id, bound, reply_token, _("Tap the menu to start"))
        return
    line_out.reply(reply_token, messages, question=False)


def _save_card(name, reply_token, act=None):
    """卡片「保存」：提交成功回单号；还有没答的题在 LINE 里接着问、问完照常保存（D-115，`line_questions.ask_before_save`）；LINE 里
    问不了的要人定的项、或提交时报错（缺仓库、按台未登记、非本人…）就不入账，回原因 + 「编辑」。
    ``act`` = ``intake.cancel_card`` 时是卡片「取消」：回「已取消」（已入账的回原单号）。点过取消再点保存同样只回「已取消」。"""
    doc, result, messages = _saved(name, act)
    if result.get("open") and act is None:
        # 还有没答的题（D-115：同一批另一张刚建出这件物料、这张写的单位不同）：照出卡前那套在 LINE 里接着问，问完照常保存；
        # 正在答别的票就排在它后面、回「排队中」（D-124）；问不了的（会话归别的流程）照旧回要定的项 +【编辑】
        from pearnly_erp_portal.integrations import line_questions

        line_user_id = getattr(frappe.local, line_out.USER, None) or doc.line_user_id
        try:
            # overwrite-ok: 这里读出的 doc 只用来取 LINE 用户；接着问那一步按名字重读这张（`line_questions._ready`），写行选择时自己加锁重读
            if line_user_id and line_questions.ask_before_save(line_user_id, name, reply_token):
                return
        except Exception:
            # 接着问出错（同 `intake.run` 出卡前提问出错）：记日志，照旧回要定的项 +【编辑】，不让这一下没有回话
            frappe.db.rollback()
            frappe.clear_messages()
            line_questions.forget_awaiting()
            frappe.log_error(title="ERP LINE save question failed", message=frappe.get_traceback()[-1500:])
    if messages is not None:
        line_out.reply(reply_token, messages)
        return
    _await(doc, reply_token, result.get("name") or "")


def saved_now(name):
    """卡片「保存」时接着问的那张问完了（`line_questions`）：在这一步照卡片「保存」同一条保存。回 ``(要发的消息, 要等的回执)``：
    没接 Express 的、存不了的回消息（出题那一步的回复一起发）；接 Express 的已提交、在排写账，回 ``([], (这张, 单据名))``，由发回复的那一处
    照卡片「保存」等回执（:func:`_await`）。还差题的照旧回要定的项 +【编辑】，不再接着问（问过的已记下，剩下的是 LINE 里问不出来的）。"""
    doc, result, messages = _saved(name)
    return (messages, None) if messages is not None else ([], (doc.name, result.get("name") or ""))


def _saved(name, act=None):
    """保存（或取消）这张：回 ``(这张, 结果, 要发的消息)``；消息是 None = 已提交、在排写账（由调用方等回执或回「录入中」）。"""
    from pearnly_core.transaction import conflicts

    try:
        # 同网页入口（11-28 B ②）：锁卡片之前先结束这次回调开头的读视图（到这里只读过绑定、权限），撞冲突整笔重来；
        # 成功先提交、再回 LINE（回了「已保存 / 已取消」就一定落了库）
        intake.touch(name)  # 点了卡就算动过：没保存成也从此刻重新算原图留多久
        frappe.db.commit()
        # busy：取号等锁 1205 也整笔重来（锁等待缩到 8 秒、最多 3 次，12-02）；卡片请求号 `line-intake:<记录>` 防重
        result = conflicts.retried(act or intake.save_card, name, busy=True)
        frappe.db.commit()
    except (conflicts.Exhausted, conflicts.RollbackFailed):
        # 试了仍不行（12-02 用户认可的三层处理）：什么都没入账、卡片照旧可保存；回「失败 · 请稍后重试」+ 同一个按钮再交同一张
        frappe.db.rollback()
        frappe.clear_messages()
        return None, {}, [line_cards.busy(name, cancel=act is not None)]
    except (frappe.ValidationError, frappe.PermissionError) as error:
        frappe.db.rollback()
        text = frappe.utils.strip_html(str(error) or "") or _("Not permitted")
        frappe.clear_messages()
        doc = frappe.db.exists(intake.DOCTYPE, name) and frappe.get_doc(intake.DOCTYPE, name)
        message = line_cards.stopped(doc, text) if doc and doc.sent_by == frappe.session.user else {"type": "text", "text": text}
        return None, {}, [message]
    except Exception:
        # 意外的错：记日志，回「失败」，什么都不入账（同 Cowork 卡片，11-19 真机）
        frappe.db.rollback()
        frappe.clear_messages()
        frappe.log_error(title="ERP LINE card save failed", message=frappe.get_traceback()[-1500:])
        return None, {}, [{"type": "text", "text": _("Failed")}]
    if result.get("cancelled"):
        return None, result, [{"type": "text", "text": _("Cancelled")}]
    doc = frappe.get_doc(intake.DOCTYPE, name)
    if result.get("needed"):
        return doc, result, [line_cards.stopped(doc, line_cards.needed_text(doc, result["needed"]))]
    message = line_cards.result(doc, result, final=bool(result.get("duplicate")))
    # 没接 Express：提交即成功；再点一次：此刻的状态（停在「要人选」的接着问，答完了的接着写，写账失败的再交一次——点的是「取消」都不写）。接 Express 的在排写账：None
    if message is None or not result.get("duplicate"):
        return doc, result, None if message is None else [message]
    from pearnly_erp_portal.integrations import line_questions

    messages = line_cards.asked_or(doc, message, getattr(frappe.local, line_out.USER, None), tapped=act is None,
                                   again=None if act else lambda: line_cards.result(doc, result, final=True))
    line_questions.forget_awaiting()  # 接着写的由调用方照「保存」等回执
    return doc, result, messages or None


def _await(doc, reply_token, created="", then=()):
    """接 Express 的公司提交后在排写账：先三个点，写账回执到了（`express.push._set` 叫醒）回结果；等不到回「录入中」+【查看结果】
    （`pearnly_core.line_ui.receipt`，用户 11-22）；回了兜底记欠条，之后没写成的推一次（12-03 NLT #6）。``then``：同一步里接着要发的话
    （卡片「保存」时接着问、问完存的那一步排着的下一张，`line_questions`）：跟在结果 / 兜底后面一起回（题在最后，按钮照样挂得上）。
    回还要由调用方发的消息：手里没有回复令牌时（识别完那一刻，`line_questions.begin`）等不了，兜底那句交调用方一起发。"""
    from pearnly_core.line_ui import receipt as line_receipt
    from pearnly_erp_portal.express import pending

    then = list(then or ())
    fallback = [line_cards.entering(doc), *then]
    if not reply_token:
        return fallback
    doctype, name = line_cards.recorded(doc, created)  # 提交刚回的单据名：与回执叫醒的键（`express.push._set`）同一张单
    key = pending.line_key(doctype, name)
    started = line_receipt.start(key, getattr(frappe.local, line_out.USER, None) or doc.line_user_id, reply_token,
                                 fallback, resume="pearnly_erp_portal.integrations.line_cards.resume",
                                 owed="pearnly_erp_portal.integrations.line_cards.owed",
                                 args={"intake": doc.name, "name": name, **({"then": then} if then else {})})
    if not started:
        line_out.reply(reply_token, fallback)
        return []

    def arrived():
        """交单到这里之间回执已经到了：当场回结果（停在「要人选」的接着问）。"""
        message = line_cards.result(doc, name=name)
        if message is None:
            return None
        doc.reload()  # 提交刚把单据名记到这张上
        return [*line_cards.asked_or(doc, message, getattr(frappe.local, line_out.USER, None)), *then]

    line_receipt.recheck(key, arrived)
    return []


def _show_result(name, reply_token):
    """【查看结果】：本人的这张此刻的状态（同网页列表的状态词）；还没提交的照「保存」处理。"""
    doc = frappe.db.exists(intake.DOCTYPE, name) and frappe.get_doc(intake.DOCTYPE, name)
    if not doc or doc.sent_by != frappe.session.user:
        line_out.reply(reply_token, [{"type": "text", "text": _("Not permitted")}])
        return
    if not line_cards.recorded(doc)[1]:
        return _save_card(name, reply_token)
    message = line_cards.result(doc)  # 还在录入回 None
    if message is None:
        message = line_cards.result(doc, final=True)
    else:
        # 有了结论、这次回复告诉了：回过兜底的欠条销掉，不再推送（12-03 NLT #6）
        from pearnly_core.line_ui import receipt as line_receipt
        from pearnly_erp_portal.express import pending

        line_receipt.drop_owed(pending.line_key(*line_cards.recorded(doc)))
    from pearnly_erp_portal.integrations import line_questions

    line_questions.forget_awaiting()
    messages = line_cards.asked_or(doc, message, getattr(frappe.local, line_out.USER, None), tapped=True) \
        or line_questions.awaited([], reply_token)  # 题已在别处答完、接着写了：照「保存」等回执
    if messages:
        line_out.reply(reply_token, messages)


def handle(event: dict) -> bool:
    """ERP 处理入口。返回 True 表示这个事件由 ERP 处理了。

    回给这个人的话、按钮都用他手机上 LINE 的语言（用户 2026-09-26），处理完还原。"""
    user_id = (event.get("source") or {}).get("userId") or ""
    previous = getattr(frappe.local, "lang", None)
    if user_id:
        frappe.local.lang = line.user_language(user_id, default=intake.channel_language())
        line_menu.ensure(user_id, frappe.local.lang)
    try:
        # 这次事件的回复末尾重带此人在等答的题（`line_out`）；回给本人的话攒到最后一次发出，回话前面先补上本人待取箱里的
        # （`pearnly_core.line.batch` 退出时，同 Cowork / DMS 的 webhook，12-18 主会话：三产品放出时机一致）
        with line_out.receiving(user_id), line.batch(user_id, event.get("replyToken") or ""):
            return _handle(event)
    finally:
        frappe.local.lang = previous


def _handle(event: dict) -> bool:
    etype = event.get("type")
    source = event.get("source") or {}
    user_id = source.get("userId") or ""
    reply_token = event.get("replyToken") or ""
    if not user_id:
        return False

    if etype == "follow":
        line_out.reply(reply_token, [{"type": "text", "text": _("Send the code from the ERP page to bind")}])
        return True

    if etype == "unfollow":
        line_binding.unbind(user_id)
        line_menu.request_sync(user_id)
        return True

    bound = line_binding.user_of(user_id)
    if etype == "postback":
        postback = event.get("postback") or {}
        return _postback(user_id, bound, postback.get("data") or "", reply_token, event.get("webhookEventId") or "",
                         picked=str((postback.get("params") or {}).get("date") or ""))
    if etype != "message":
        return False
    message = event.get("message") or {}
    text = (message.get("text") or "").strip()

    if message.get("type") in ("image", "file"):
        if not bound:
            line_out.reply(reply_token, [{"type": "text", "text": _("Bind this account first")}])
        elif not guard.has("integration.read", user=bound):
            line_out.reply(reply_token, [{"type": "text", "text": _("LINE is not enabled for this account")}])
        elif line_collection.wants_voucher(user_id):
            line_collection.receive_voucher(user_id, bound, message, reply_token)  # 收款里等的转账凭证
        else:
            _receive_document(user_id, bound, message, reply_token)
        return True

    if message.get("type") != "text":
        line_out.reply(reply_token, [{"type": "text", "text": _("This channel is not open yet")}])
        return True

    if _is_unbind(text):
        if bound:
            line_binding.unbind(user_id)
            line_menu.request_sync(user_id)
            line_out.reply(reply_token, [{"type": "text", "text": _("Unbound")}])
        else:
            line_out.reply(reply_token, [{"type": "text", "text": _("Bind this account first")}])
        return True

    if not bound:
        if line_binding.looks_like_code(text):
            _bind_with_code(user_id, text, reply_token)
        else:
            line_out.reply(reply_token, [{"type": "text", "text": _("Bind this account first")}])
        return True

    if not guard.has("integration.read", user=bound):
        line_out.reply(reply_token, [{"type": "text", "text": _("LINE is not enabled for this account")}])
        return True
    if menu_card.is_menu_word(text):
        _menu_reply(user_id, bound, reply_token, _("This account cannot send documents"))
        return True
    if line_collection.text(user_id, bound, text, reply_token, event.get("webhookEventId") or ""):
        return True  # 正在录收款：打的字是客户关键字、金额或确认词（在「1 / 2」选方向之前认）
    if _as(bound, line_items.search, user_id, bound, text, reply_token):
        return True  # 正停在识别后追问的「选已有物料 / 仓库」：打的字是名称或编码
    if _as(bound, line_questions.text, user_id, bound, text, reply_token):
        return True  # 正在答出卡前的写前判定题：打的字是编号、名称或编码（菜单词、「ซื้อ / ขาย」不在这里认）
    if _as(bound, line_flow.search, user_id, bound, text, reply_token):
        return True  # 正停在选公司 / 供应商 / 客户 / 仓库：打的字是名称或编号
    picked = None if line_flow.choosing(line_flow.choices(user_id)) else line_chat_menu.chosen(bound, text)  # 上传前的选择没做完：打的数字是给那一步的，不当卡片编号
    if picked:
        # 打卡片上的编号（= 富菜单格子位置）或某一格的字（标题、旧叫法，用户 12-01）：同点那一格。开网页的项回只有这一行的卡
        name, action = picked
        if action["type"] == "postback":
            # overwrite-ok: 上面读会话只用来判断打的数字是不是卡片编号；这里同点该按钮，那一步自己重新读会话再写，不写回读出的值
            return _postback(user_id, bound, action["data"], reply_token, event.get("webhookEventId") or "")
        line_out.reply(reply_token, [line_chat_menu.card(bound, only=name)])
        return True
    direction = line_flow.DIRECTION_WORDS.get(text.casefold())
    if direction:
        _as(bound, line_flow.start, user_id, bound, direction, reply_token)
        return True
    # 上面谁都没认领（答题中的字都已被各自的处理器接走）：回菜单卡，同 DMS 无会话时认不出的话（12-01）
    _menu_reply(user_id, bound, reply_token, _("Tap the menu to start"))
    return True


def _menu_reply(user_id, bound, reply_token, fallback):
    """回菜单卡（项同富菜单、按权限；一项都没有回 ``fallback`` 那句）。答题中调出菜单卡，卡后把当前这道题重新出一次（真机 12-01）：
    上传前那几步（`line_flow.ask_again`，不写会话）、收款各步（`line_collection.ask_again`，同点旧步骤按钮）在这里接上；
    识别后的物料 / 仓库 / 写前判定题由 `line_out` 重带在最后。同一次回复。"""
    menu = line_chat_menu.card(bound)
    # 两种上传前 / 收款的会话互斥（同一个 LINE 用户一份会话），最多一种有题
    again = _as(bound, line_flow.ask_again, user_id, bound) + line_collection.ask_again(user_id, bound)
    line_out.reply(reply_token, [menu or {"type": "text", "text": fallback}] + again)
