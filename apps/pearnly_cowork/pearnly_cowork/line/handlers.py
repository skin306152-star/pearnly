"""Cowork 的 LINE 事件处理器（通道侧）。

传输层 `pearnly_core.line` 负责验签、幂等与回执；这里只做分派：绑定 / 解绑、
「发单据进 ERP」的选择（`flow`）、收单据（`intake`）、识别后出卡前的提问（`ask`：按钮 a=precheck / a=cowork_item，答题中打的字），
菜单跟着权限与手机语言走（`menu`）。
盘点在富菜单上直接打开网页端盘点页，不经过这里；工作协调要重新设计，还没有入口（用户 2026-09-26）。
"""
import frappe
from frappe import _

from pearnly_core import line, line_binding
from pearnly_core.line_ui import menu_card, tutorials

from pearnly_cowork.line import binding, chat_menu, flow, intake, menu

# 解绑词是用户手打的，按中英泰日四套写法都认（与 ERP 同一组）。
UNBIND_WORDS = ("ยกเลิกการผูก", "ยกเลิกการเชื่อมต่อ", "解绑", "unbind", "連携解除")


def _reply(reply_token: str, text: str) -> None:
    line.reply(reply_token, [{"type": "text", "text": text}])


def _bind_with_code(user_id: str, text: str, reply_token: str) -> None:
    consumed = line_binding.consume_bind_code(text, line_user_id=user_id)
    if not consumed:
        _reply(reply_token, _("That code is not valid"))
        return
    # 码是本人在网页上领的，领码之后 LINE 可能已被管理员取消（团队管理那一勾）。
    if not binding.enabled(consumed["user"]):
        _reply(reply_token, _("LINE is not enabled for this account"))
        return
    profile = line.get_profile(user_id) or {}
    line_binding.bind(user_id, consumed["user"], profile.get("displayName") or "")
    menu.request_sync(user_id)
    from pearnly_core.account.names import display_name

    # 姓名（10-30），没填过就是用户名；同一次回复带上菜单卡（主会话 12-01 Q3）
    bound_text = {"type": "text", "text": _("Bound to {0}").format(display_name(consumed["user"]))}
    card = chat_menu.card(consumed["user"])
    line.reply(reply_token, [bound_text, card] if card else [bound_text])


def _menu_card(user_id, bound, reply_token, fallback):
    """回这个账号的菜单卡（项同富菜单、按权限）；一项都没有回 ``fallback`` 那句。会话不动：停在上传前某一步按钮题时，卡后把那一步
    连按钮再问一遍（真机 12-01）；识别后在等答的题由 `ask.reattach` 重带在最后。同一次回复（`line.batch`）。"""
    card = chat_menu.card(bound)
    line.reply(reply_token, [card or {"type": "text", "text": fallback}])
    if flow.allowed(bound):
        _as(bound, lambda: flow.ask_again(user_id, reply_token))


def _tutorial(user_id, bound, data, reply_token):
    """「使用手册」：选功能 → 选主题 → 视频，两步都是文字 + 快捷按钮（共用 `tutorials`，目录在 R2，加视频不部署）。看手册不动会话；
    快捷按钮只挂在最后一条消息上，两步后面都不接重出的题（主会话 12-03；`ask.reattach` 见最后一条带快捷按钮也不重带）；
    目录里没有可播内容 → 回主菜单卡（主会话 12-01）。"""
    messages = chat_menu.tutorial(data)
    if messages is None:
        _menu_card(user_id, bound, reply_token, _("Tap the menu to start"))
        return
    line.reply(reply_token, messages)
    pending = line._collects(to=user_id)
    if pending is not None:
        pending["own_buttons"] = True  # `ask.reattach`：手册的按钮（含只打开 YouTube 的）留在最后一条，这次不重带题
    tutorials.remember_shown(user_id, tutorials.chosen_cell(data))  # 接着打的序号认这张列表（:func:`_manual_number`）


def _manual_number(user_id, bound, shown, text, reply_token) -> bool:
    """刚出的是手册列表、打了序号：视频回那一条的名称与链接，功能 = 点那个功能（用户 12-22：三个产品打序号同一套，共用 `tutorials`）。
    序号不在列表里不认，照旧往下走。"""
    if not text.isdigit():
        return False
    action = tutorials.by_number(chat_menu.tutorial(tutorials.open_data(shown)), text)
    if not action:
        return False
    if action.get("uri"):
        line.reply(reply_token, [tutorials.link_message(action)])
        tutorials.remember_shown(user_id, shown)
    else:
        _tutorial(user_id, bound, action["data"], reply_token)
    return True


def handle(event: dict) -> bool:
    """返回 True 表示这个事件由 Cowork 处理了。回话用这个人手机上 LINE 的语言。"""
    if frappe.conf.get("pearnly_product") != "cowork":
        return False
    user_id = (event.get("source") or {}).get("userId") or ""
    if not user_id:
        return False
    previous = getattr(frappe.local, "lang", None)
    frappe.local.lang = line.user_language(user_id)
    menu.ensure(user_id, frappe.local.lang)
    try:
        # 统一出口：这次反应里回给这个人的消息攒到最后一次发出；有题在等答时末尾重带当前这道题（`ask.reattach`，11-19：
        # 点另一张卡的保存 / 取消等回复成了最后一条，题的快捷回复就看不见了）
        with line.batch(user_id, event.get("replyToken") or ""):
            handled = _handle(event, user_id)
            from pearnly_cowork.line import ask

            ask.reattach(user_id)
        return handled
    finally:
        frappe.local.lang = previous


def _as(user, work):
    """签名过的 webhook 仍是 Guest 请求：业务动作按绑定的这个账号做（不用 Administrator），做完还原。"""
    previous = frappe.session.user
    try:
        frappe.set_user(user)
        return work()
    finally:
        frappe.set_user(previous)


def _usable(bound, reply_token) -> bool:
    """已绑定、LINE 开着、有录入权限；否则回一句原因。"""
    if not bound:
        _reply(reply_token, _("Bind this account first"))
    elif not binding.enabled(bound):
        _reply(reply_token, _("LINE is not enabled for this account"))
    elif not flow.allowed(bound):
        _reply(reply_token, _("This account cannot send documents"))
    else:
        return True
    return False


def _postback(user_id, bound, data, reply_token) -> bool:
    if data.startswith("a=work"):
        # 旧菜单的「ประสานงาน」：工作协调要重新设计，还没开放（用户 2026-09-26）。
        _reply(reply_token, _("This channel is not open yet"))
        return True
    from pearnly_cowork.line import ask, save

    if tutorials.is_action(data):
        # 富菜单第 6 格「使用手册」、卡片第 6 行、打「6」，及其分类 / 主题（用户 12-01）：已绑定、开了 LINE 的人都能看，不要录入权限
        if not bound:
            _reply(reply_token, _("Bind this account first"))
        elif not binding.enabled(bound):
            _reply(reply_token, _("LINE is not enabled for this account"))
        else:
            _tutorial(user_id, bound, data, reply_token)
        return True
    if data.startswith("a=" + save.RESULT_ACTION + "&"):
        # 「录入中」后的【查看结果】（用户 11-22）：发单本人的这张此刻的状态
        if _usable(bound, reply_token):
            from urllib.parse import parse_qs

            name = (parse_qs(data).get("n") or [""])[0]
            _as(bound, lambda: save.show(name, reply_token))
        return True
    if data.startswith(("a=" + save.SAVE_ACTION + "&", "a=" + save.CANCEL_ACTION + "&")):
        # 卡片「保存」（用户 11-18）：直接推送这张票
        if _usable(bound, reply_token):
            from urllib.parse import parse_qs

            name = (parse_qs(data).get("n") or [""])[0]
            cancel = data.startswith("a=" + save.CANCEL_ACTION + "&")
            _as(bound, lambda: save.reply(name, reply_token, cancel=cancel))
        return True
    if ask.is_step(data):
        # 识别后、出卡前的提问（11-19）：按行追问存货对照（a=cowork_item）与写账前置判定的题（共用出题器 a=precheck）
        if _usable(bound, reply_token):
            _as(bound, lambda: ask.step(user_id, data, reply_token))
        return True
    if not (flow.is_start(data) or flow.is_step(data)):
        return False
    if _usable(bound, reply_token):
        if flow.is_start(data):
            _as(bound, lambda: flow.start(user_id, reply_token))
        else:
            _as(bound, lambda: flow.answer(user_id, data, reply_token))
    return True


def _document(user_id, bound, message, reply_token):
    if not _usable(bound, reply_token):
        return
    choices = flow.choices(user_id)
    if not flow.ready(choices):
        # 文件先留在会话里，选完接着识别（O1）；已在某一步上就把那一步再问一遍
        if _as(bound, lambda: flow.not_ready(user_id, message, reply_token)):
            return
        # 引号里是富菜单第 1 格的标题，取同一份声明（`menu.TEXT`），改名不再漏改这一句（用户 12-01）
        _reply(reply_token, _("Tap {0} in the menu first").format(_(menu.TEXT["intake"][0])))
        return
    try:
        _as(bound, lambda: intake.receive(line_user_id=user_id, bound=bound, message=message,
                                          reply_token=reply_token, choices=choices))
    except Exception:
        frappe.log_error(title="Cowork LINE document queue failed", message=frappe.get_traceback()[-1500:])
        _reply(reply_token, _("Could not store this document"))


def _handle(event: dict, user_id: str) -> bool:
    etype = event.get("type")
    reply_token = event.get("replyToken") or ""
    shown = tutorials.take_shown(user_id)  # 上一件事是看手册：打的序号认那张列表；这一件不是打序号就作罢
    if etype == "follow":
        _reply(reply_token, _("Send the code from the Cowork page to bind"))
        return True
    if etype == "unfollow":
        line_binding.unbind(user_id)
        menu.request_sync(user_id)
        return True
    bound = line_binding.user_of(user_id)
    if etype == "postback":
        return _postback(user_id, bound, (event.get("postback") or {}).get("data") or "", reply_token)
    if etype != "message":
        return False
    message = event.get("message") or {}
    if message.get("type") in ("image", "file"):
        _document(user_id, bound, message, reply_token)
        return True
    text = (message.get("text") or "").strip() if message.get("type") == "text" else ""
    if text and text.casefold() in {word.casefold() for word in UNBIND_WORDS}:
        if bound:
            line_binding.unbind(user_id)
            menu.request_sync(user_id)
            _reply(reply_token, _("LINE unbound"))
        else:
            _reply(reply_token, _("Bind this account first"))
        return True
    if not bound:
        if line_binding.looks_like_code(text):
            _bind_with_code(user_id, text, reply_token)
        else:
            _reply(reply_token, _("Bind this account first"))
        return True
    if not binding.enabled(bound):
        _reply(reply_token, _("LINE is not enabled for this account"))
        return True
    if menu_card.is_menu_word(text):
        _menu_card(user_id, bound, reply_token, _("This account cannot send documents"))
        return True
    # 正在选账套：打的字就是找账套的关键词（用户 2026-09-27）。只在重新点了菜单、停在选账套这一步时接，否则交给下面
    if text and flow.allowed(bound) and _as(bound, lambda: flow.search(user_id, text, reply_token)):
        return True
    # 出卡前的提问在等答：「选已有存货」打的是存货关键词（11-06），出题器的题打编号或名称 / 编码（11-19）；没在问就不接
    from pearnly_cowork.line import ask

    if text and flow.allowed(bound) and _as(bound, lambda: ask.text(user_id, text, reply_token)):
        return True
    if not text:
        _reply(reply_token, _("Tap the menu to start"))  # 贴图、位置等：照旧一句（同 ERP 不对这些回卡）
        return True
    choosing = flow.choosing(flow.choices(user_id))
    if shown is not None and not choosing and _manual_number(user_id, bound, shown, text, reply_token):
        return True
    picked = None if choosing else chat_menu.chosen(bound, text)  # 上传前的选择没做完：打的数字是给那一步的，不当卡片编号
    if picked:
        # 打卡片上的编号（= 富菜单格子位置）或某一格的字（标题、旧叫法，用户 12-01）：同点那一格。开网页的项回只有这一行的卡
        name, action = picked
        if action["type"] == "postback":
            # overwrite-ok: 上面读会话只用来判断打的数字是不是卡片编号；这里同点该按钮，那一步自己重新读会话再写，不写回读出的值
            return _postback(user_id, bound, action["data"], reply_token)
        line.reply(reply_token, [chat_menu.card(bound, only=name)])
        return True
    # 上面谁都没认领（答题中的字都已被各自的处理器接走）：回菜单卡，同 DMS 无会话时认不出的话（12-01）
    _menu_card(user_id, bound, reply_token, _("Tap the menu to start"))
    return True
