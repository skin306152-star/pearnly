"""LINE 里「发单据进 ERP」上传前的几步选择（用户 2026-09-26：照 ERP 的新做法）。

点菜单「ส่งเอกสารเข้า ERP」（旧线上与新菜单都是 postback `action=cowork_erp_start`）之后，用 LINE
原生快捷回复按钮依次问：目标 ERP → 账套 → 进项 / 销项 → 入账方式 → 提示发 PDF 或图片。
口径与网页「新建录入」弹窗同一套（`public/desk/intake-choices.js`）：
  · 目标：MR.ERP 要有可用连接，Express 要助手在线，「识别后导出」不要连接；不能选的在问句里列出原因
    （旧线上 `erp_picker_card` 的状态行）；
  · **账套上传前由用户定**（用户 2026-09-27：系统判断不了的由用户选，按用户的选择执行）：快捷回复一次
    最多 12 个选项，放不下几十上百份账套，所以请用户打几个字（公司名、账套名、年度文件夹、税号都认），
    从匹配结果里点序号（`connections/account_search.py`）；另给「上次用的」一键选；目录里只有一份就直接选上；
  · 入账方式以第三方为准：MR.ERP 选付款（现金 / 赊账）；Express 不在上传前选（11-06 起识别后按行追问，`line.items`）；
  · 存货科目组不在上传前问（11-06 起没有整批「存货」）：推送前要用时在网页 / CC 卡片里问一次、存回账套；
  · 识别后导出只选进项 / 销项。
  · 部门（12-15，按批预选，唯一声明 `connections.batch_fields`）：Express 在进项 / 销项之后问；这份账套没有部门主档不问（= 不记）；
    这一方向基本不填部门、且部门主档没变过不问、按「不记部门」录、汇总里写明；主档变了或开始有人填部门就自动恢复问。
每一步末尾都有「取消」。选择存在本人的 LINE 会话里（30 分钟），之后发的每一张都按这组选择识别。
按钮只带序号，值存在会话里（账套键可能很长，postback 有 300 字上限）；只接受当前在问的那一步。
识别后在问的题（`line.ask`，11-19）也存在这个会话里（:data:`ASKING_KEYS`）：重选口径、取消上传前的选择都不打断它们；同一个人的会话
读改写经 `line_session.serialized` 串行（三个产品同一把；识别完的后台任务与 LINE 事件可能同时改）。
"""
import contextvars
import secrets
from urllib.parse import parse_qs, urlencode

import frappe
from frappe import _

from pearnly_core import line, line_session
from pearnly_core.desk import text_search
from pearnly_core.line_ui import held_files, pick
from pearnly_core.line_ui.labels import typed_number

from pearnly_cowork.access import scope

STATE = "cowork_intake"
TTL_MINUTES = 30
START = "action=cowork_erp_start"
RECOGNIZE_ONLY = "none"
TARGETS = ("mrerp", "express")


def _target_word(adapter) -> str:
    """目标 ERP 的叫法：MR.ERP 不翻译；Cowork 的 Express 通道是本地 Express（12-16 本地 / 云端分开叫）。"""
    return "MR.ERP" if adapter == "mrerp" else _("company.connect.expressLocal") if adapter == "express" else ""
DIRECTIONS = ("purchase", "sales")
# Express 不再整批选服务 / 存货：识别后按行追问（`line.items`，11-06 按行选物料，评估 2026-11-06 第 15 节 C7）
MODE = {"mrerp": "payment"}
# 一次最多列几个选项（唯一定义在共用件 ``line_ui.pick``：快捷回复 13 个按钮，留一个给「取消」）。
MAX_CHOICES = pick.LIMIT
# 识别后在问的题（`line.ask` 的票、`line.items` 的按行追问、共用出题器 `write_precheck.line_ask` 的 KEY）：这里的各步不改它们
ASKING_KEYS = ("tickets", "items", "precheck_ask")


# ── 会话 ────────────────────────────────────────────────────────────────────


def choices(line_user_id) -> dict:
    session = line_session.get_session(line_user_id) or {}
    return dict(session.get("payload") or {}) if session.get("state") == STATE else {}


# 只重问、不写会话（:func:`ask_again`）：这时 `_save` / `_clear` 什么都不做，会话保持原样
_READ_ONLY = contextvars.ContextVar("cowork_line_flow_read_only", default=False)


def _save(line_user_id, payload):
    """上传前的选择存回会话；识别后在问的题以会话里此刻的为准原样带上（这里的各步不改它们）。"""
    if _READ_ONLY.get():
        return
    with line_session.serialized(line_user_id):
        current = choices(line_user_id)
        payload = {**{key: value for key, value in payload.items() if key not in ASKING_KEYS},
                   **{key: current[key] for key in ASKING_KEYS if key in current}}
        keep(line_user_id, payload)


def keep(line_user_id, payload):
    """整份载荷原样存回会话，30 分钟重新计时（`line.ask` 持锁时用）。"""
    line_session.set_session(line_user_id, STATE, payload, ttl_minutes=TTL_MINUTES)


def ready(payload) -> bool:
    return bool(payload.get("target")) and _pending(payload) == "upload"


# ── 消息 ────────────────────────────────────────────────────────────────────


def _button(label, data):
    label = str(label)[:20]
    return {"type": "action", "action": {"type": "postback", "label": label, "data": data,
                                         "displayText": label}}


def _reply(reply_token, messages):
    box = getattr(frappe.local, "pearnly_cowork_capture", None)
    if box is not None:
        box.extend(messages)  # 读好了接着回的那一次（:func:`resume_accounts`）：交给 `line_receipt` 发
        return
    line.reply(reply_token, messages)


def _text(reply_token, text):
    _reply(reply_token, [{"type": "text", "text": text}])


def _ask(line_user_id, payload, reply_token, text, items):
    """问一步：每次提问换一个号（``turn``），按钮（含「取消」）都带着它，:func:`answer` 只认最新这一次的（D-42：按钮只带第几个，换了搜索词再点
    上一组的序号会选成别的账套，整批进错）。整条问题记进会话 ``asked``：重问时原样再发，按钮与 ``offered`` 对得上。"""
    turn = secrets.token_hex(4)
    items = items[:MAX_CHOICES] + [_button(_("Cancel"), "a=cowork&s=cancel")]
    for item in items:
        item["action"]["data"] += f"&t={turn}"
    message = {"type": "text", "text": text, "quickReply": {"items": items}}
    payload.update(turn=turn, asked=message)
    _save(line_user_id, payload)
    _reply(reply_token, [message])


# ── 各步 ────────────────────────────────────────────────────────────────────


def choosing(payload) -> bool:
    """上传前的选择开了头、还没选完（停在某一步按钮题上）。"""
    return any(key not in ASKING_KEYS and key != held_files.KEY for key in payload) and not ready(payload)


def not_ready(line_user_id, message, reply_token) -> bool:
    """选择没做完就发了文件：这条文件留在会话里（共用 `line_ui.held_files`，12-14 走查 O1），选完走到上传那一步直接按这组选择识别，
    不再请用户重发。已在某一步上 → 把那一步连按钮再问一遍（同 ERP，用户 11-25 批），回 True；还没开始选 → False，调用方照旧请用户点菜单。
    会话正归别的流程时不留。调用方已把会话用户切成绑定的这个账号。"""
    held_files.hold(line_user_id, STATE, TTL_MINUTES, message)
    return ask_again(line_user_id, reply_token)


def ask_again(line_user_id, reply_token) -> bool:
    """停在上传前某一步时，把这一步连按钮再问一遍，不写会话（打「เมนู」、认不出的话回菜单卡后接着带上，真机 12-01）；
    没停在这几步返回 False。调用方已把会话用户切成绑定的这个账号。"""
    payload = choices(line_user_id)
    if not choosing(payload):
        return False
    if payload.get("asked"):
        _reply(reply_token, [payload["asked"]])
        return True
    token = _READ_ONLY.set(True)
    try:
        # overwrite-ok: _READ_ONLY 期间 _save / _clear 不写，只重问（读出的会话只用来出题）
        _next(line_user_id, payload, reply_token)
    finally:
        _READ_ONLY.reset(token)
    return True


def start(line_user_id, reply_token):
    """从头问起（旧会话作废）。调用方已把会话用户切成绑定的这个账号。"""
    # overwrite-ok: 从头问起本来就整份重写；读出的会话只取留着的文件，LINE 事件按人串行（line_lane）
    _next(line_user_id, held_files.carry(choices(line_user_id), {}), reply_token)  # 先发的文件照样留着（O1）


def _clear(line_user_id):
    """清掉上传前的选择；识别后在问的题照常留着（`line.ask`），没有就整个会话删掉。"""
    if _READ_ONLY.get():
        return
    with line_session.serialized(line_user_id):
        asking = {key: value for key, value in choices(line_user_id).items() if key in ASKING_KEYS}
        if asking:
            keep(line_user_id, asking)
        else:
            line_session.clear_session(line_user_id)


def cancel(line_user_id, reply_token):
    _clear(line_user_id)
    _text(reply_token, _("Cancelled"))


def answer(line_user_id, data, reply_token):
    """按钮点回来的一步，只认最新那次提问的（:func:`_ask` 的号；「取消」也一样）；旧的、没带号的不动已选的，回已失效、把当前这一步再问一次。"""
    params = {key: values[0] for key, values in parse_qs(data or "").items()}
    payload = choices(line_user_id)
    if not payload.get("turn") or params.get("t") != payload["turn"]:
        _text(reply_token, _("This option is no longer current"))
        if choosing(payload):
            if payload.get("asked"):
                _reply(reply_token, [payload["asked"]])
            else:  # 这版上线时正选到一半：存着的那一步没有号，重新问一次
                # overwrite-ok: LINE 事件按人串行（line_lane），读出的就是最新的一份
                _next(line_user_id, payload, reply_token)
        return None
    if params.get("s") == "cancel":
        return cancel(line_user_id, reply_token)
    return _choose(line_user_id, payload, params.get("s") or "", params.get("v", ""), reply_token)


def _choose(line_user_id, payload, step, picked, reply_token, note=""):
    """选上这一步此刻列着的第 ``picked`` 个（点的按钮、打的序号）。``note``：打字只对上一项、直接选上的那项名称，写在下一问的第一行。"""
    from pearnly_cowork.connections import batch_fields

    offered = (payload.get("offered") or {}).get(step) or []
    try:
        value = offered[int(picked)]
    except (ValueError, IndexError):
        value = None
    if not payload.get("offered") or step != _pending(payload) or value is None:
        return _text(reply_token, _("This option is no longer current"))
    if step == "target":
        payload = held_files.carry(payload, {"target": value})
        connection = _connections().get(value) if value != RECOGNIZE_ONLY else None
        if connection:
            payload["connection"] = connection["name"]
    elif step == "account":
        labels = (payload.get("offered_labels") or {}).get("account") or []
        index = int(picked)
        payload.update(account_set_key=value, account_label=labels[index] if index < len(labels) else "")
        payload.pop("offered_labels", None)
        _prefetch_account(payload)
    elif step == batch_fields.KIND:
        labels = (payload.get("offered_labels") or {}).get(step) or []
        index = int(picked)
        payload.update(department=value, department_label=labels[index] if index < len(labels) else "")
        payload.pop("offered_labels", None)
        payload.pop("department_view", None)
    else:
        payload[step] = value
    _next(line_user_id, payload, reply_token, note=note)


def _pending(payload):
    from pearnly_cowork.connections import batch_fields

    target = payload.get("target")
    if not target:
        return "target"
    if target != RECOGNIZE_ONLY and not payload.get("account_set_key"):
        return "account"
    if not payload.get("direction"):
        return "direction"
    if target == "express" and batch_fields.KIND not in payload:
        return batch_fields.KIND
    mode = MODE.get(target)
    if mode and not payload.get(mode):
        return mode
    return "upload"


def _next(line_user_id, payload, reply_token, note=""):
    from pearnly_cowork.connections import batch_fields

    picked = note

    while True:
        step = _pending(payload)
        if step == "upload":
            return _upload(line_user_id, payload, reply_token)
        if step == "account":
            if _ask_account(line_user_id, payload, reply_token):
                return
            continue  # 目录里只有一份：已直接选上
        if step == "target":
            options, note = _targets()
        elif step == batch_fields.KIND:
            if _department_settled(payload):  # loop-query: 部门这一步在循环里只判一次（定下就进下一步，不再回到这里）
                continue  # 不出这一格（没有主档）或这份账套跳过（基本不填）：已按规则定下
            if _department_search_only(payload):
                return _ask_department_search(line_user_id, payload, reply_token, note=picked)  # loop-query: 问了就返回，不再循环
            options, note = _department_options(payload), ""
        else:
            options, note = _options(step, payload), ""
        if not options:
            _clear(line_user_id)
            return _text(reply_token, _empty(step, payload))
        # 只有一个可选就直接选上（网页弹窗同一口径）。
        if len(options) == 1 and step == "payment":
            payload[step] = options[0][0]
            continue
        break
    payload["offered"] = {step: [key for key, _label in options]}
    items = [_button(label, urlencode({"a": "cowork", "s": step, "v": index}))
             for index, (_key, label) in enumerate(options[:MAX_CHOICES])]
    question = (picked + "\n" if picked else "") + _QUESTIONS[step]()
    _ask(line_user_id, payload, reply_token, question + ("\n" + note if note else ""), items)


def _upload(line_user_id, payload, reply_token):
    """选完了：存下这组选择；先发的文件按这组选择交识别（O1），没有就请用户上传。"""
    for key in ("offered", "offered_labels", "turn", "asked"):
        payload.pop(key, None)
    held = []
    if _READ_ONLY.get():
        _save(line_user_id, payload)
    else:
        # 读好了接着回（:func:`resume_accounts`）用的是等之前的那份选择：等的时候又发来的文件以会话里此刻的为准补上
        with line_session.serialized(line_user_id):
            held = held_files.take(held_files.merge(payload, choices(line_user_id)))
            _save(line_user_id, payload)
    if held:
        return _receive_held(line_user_id, payload, held, reply_token)  # 不再请用户上传
    # 上传前的拍摄提示照 ERP（用户 2026-09-26）：侧着的照片会读错，不另花识别费去转正。
    return _text(reply_token, summary(payload) + "\n" + _("Please upload a PDF or image") + "\n"
                 + _("For the best reading, photograph the document upright and straight, with the text the right way up and the whole page in frame."))


def _receive_held(line_user_id, payload, held, reply_token):
    """会话里留着的文件逐张交识别（同刚收到时的 `intake.receive`）。会话用户已是绑定的这个账号。"""
    from pearnly_cowork.line import intake

    for message in held:
        try:
            intake.receive(line_user_id=line_user_id, bound=frappe.session.user, message=message,  # loop-query: 留着的最多 20 张（held_files.LIMIT），每张同刚收到时一样排一次
                           reply_token=reply_token, choices=payload)
        except Exception:
            # 同刚收到时（`handlers._document`）：记日志、说没存上，其余几张照常
            frappe.log_error(title="Cowork LINE document queue failed", message=frappe.get_traceback()[-1500:])
            _text(reply_token, _("Could not store this document"))


_QUESTIONS = {
    "target": lambda: _("Choose the destination for these documents"),
    "department": lambda: _("Choose the department"),
    "direction": lambda: _("Purchase or sales?"),
    "payment": lambda: _("Choose the payment method"),
    "posting_kind": lambda: _("Service or stock?"),
}


def _empty(step, payload):
    return _("No ERP is ready to use")


# ── 部门（按批预选，12-15）────────────────────────────────────────────────────


def _department_view(payload):
    """这份账套这一方向的部门格（`batch_fields.view`，同网页 / CC 一份判断）；读不了（连接不可用）当没有。"""
    from pearnly_cowork.connections import batch_fields

    try:
        return batch_fields.view(payload.get("connection"), payload.get("account_set_key"), payload.get("direction"))
    except (frappe.PermissionError, frappe.ValidationError, frappe.DoesNotExistError):
        frappe.clear_messages()
        return batch_fields.judge(None, None, payload.get("direction"))


def _department_settled(payload) -> bool:
    """不用问就定下：没有部门主档 → 不记（空，照旧口径）；基本不填且主档没变 → 「不记部门」（:func:`batch_fields.skip_on_line`）。"""
    from pearnly_cowork.connections import batch_fields

    view = _department_view(payload)
    if view["state"] != batch_fields.SHOWN:
        payload[batch_fields.KIND] = ""
        return True
    if batch_fields.skip_on_line(payload.get("connection"), payload.get("account_set_key"), payload.get("direction"), view,
                                 record=not _READ_ONLY.get()):
        payload[batch_fields.KIND] = batch_fields.NONE
        return True
    payload["department_view"] = {"options": view["options"], "preselect": view["preselect"]}
    return False


def _department_label(option) -> str:
    from pearnly_cowork.connections import batch_fields

    if option["code"] == batch_fields.NONE:
        return _("cowork.department.none")
    return " ".join(part for part in (option["code"], option.get("name") or "") if part)


def _department_ordered(payload):
    """推荐（预填）的排第一，「不记部门」其次，其余照主档顺序。"""
    from pearnly_cowork.connections import batch_fields

    view = payload.get("department_view") or {}
    options = list(view.get("options") or [])
    first = view.get("preselect") or ""
    options.sort(key=lambda option: (option["code"] != first, option["code"] != batch_fields.NONE))
    return options


def _department_options(payload):
    """部门不超过 12 项（含「不记部门」）：直接列成按钮，标签按 20 字截（LINE 上限）。"""
    from pearnly_cowork.connections import batch_fields

    options = _department_ordered(payload)
    labels = [_department_label(option) for option in options]
    payload["offered_labels"] = {batch_fields.KIND: labels}
    return [(option["code"], label) for option, label in zip(options, labels)]


def _department_search_only(payload) -> bool:
    return not pick.listable(len((payload.get("department_view") or {}).get("options") or ()))  # 含「不记部门」（占名额）


def _ask_department_search(line_user_id, payload, reply_token, note=""):
    """部门多于 12 项：请用户打几个字找；按钮只给推荐项与「不记部门」。"""
    from pearnly_cowork.connections import batch_fields

    options = [option for option in _department_ordered(payload)[:2]
               if option["code"] in ((payload.get("department_view") or {}).get("preselect"), batch_fields.NONE)]
    labels = [_department_label(option) for option in options]
    payload["offered"] = {batch_fields.KIND: [option["code"] for option in options]}
    payload["offered_labels"] = {batch_fields.KIND: labels}
    # 第二行照这一步实际能搜的字段（:func:`_search_department`：部门编码、名称）
    text = pick.ask(_("Choose the department"), _("Type the department name or code to find it"),
                    count=len(_department_ordered(payload)), note=note)
    _ask(line_user_id, payload, reply_token, text, [_button(label, urlencode({"a": "cowork", "s": batch_fields.KIND, "v": index}))
                                         for index, label in enumerate(labels)])


def _search_department(line_user_id, payload, text, reply_token) -> bool:
    """在「部门」这一步收到的文字：列出代码或名称含这几个字的部门，按序号点选。"""
    from pearnly_cowork.connections import batch_fields

    offered = (payload.get("offered") or {}).get(batch_fields.KIND) or []
    index = typed_number(text, len(offered), offered)
    if index is not None:
        _choose(line_user_id, payload, batch_fields.KIND, index, reply_token)
        return True
    words = str(text or "").strip()
    hits = text_search.found([option for option in _department_ordered(payload) if option["code"] != batch_fields.NONE], words,
                             lambda option: (option["code"], option.get("name")))
    found = [hit.row for hit in hits]
    if not found:
        _ask_department_search(line_user_id, payload, reply_token,
                               note=_("No department matches “{0}”").format(str(text)[:40]))
        return True
    total, more, found = len(found), len(found) > MAX_RESULTS, found[:MAX_RESULTS]
    labels = [_department_label(option) for option in found]
    payload["offered"] = {batch_fields.KIND: [option["code"] for option in found]}
    payload["offered_labels"] = {batch_fields.KIND: labels}
    if text_search.only(hits) and (pick.sure(words) or words.casefold() == str(found[0]["code"]).casefold()):  # 只对上一个：直接选上（用户 12-22：结果唯一不再让人点）
        _choose(line_user_id, payload, batch_fields.KIND, 0, reply_token, note=labels[0])
        return True
    # 抬头写「找到 N 个部门」（12-17 真机：共用账套那条写成「个账套」，用户同意改）
    text = pick.results(_("Found {0} departments. Tap the number to choose:").format(total), labels, more,
                        _("Too many matches; type a few more letters to narrow it down"), note=_(pick.SIMILAR) if text_search.similar(hits) else "")
    _ask(line_user_id, payload, reply_token, text, [_button(str(index + 1), urlencode({"a": "cowork", "s": batch_fields.KIND, "v": index}))
                                         for index in range(len(found))])
    return True


# ── 账套：打字找 ────────────────────────────────────────────────────────────

# LINE 选择的统一规则（用户 10-24，ERP 同）：选项不超过 12 个直接列按钮、不出关键字提示；超过 12 个先请用户打名称关键字
# （提示里不提编号，整串编号照样认），再在当前账套里找：找到不超过 12 个列序号按钮，超过 12 个请多打几个字，没找到说没找到再问；
# 上次用过的一开始就给按钮。按钮最多 12 个，另加「取消」。
MAX_RESULTS = MAX_CHOICES


def _account_rows(payload):
    """这条连接能选的账套（服务端存着的目录，按本人权限读）。"""
    from pearnly_cowork.connections import service
    from pearnly_cowork.connections import account_search

    data = service.targets(payload["connection"])
    return account_search.usable(payload["target"], data.get("account_sets") or [])


def _last_used(payload, rows):
    """本人在这条连接上最近一次用的账套（还在目录里、还能选才算）。"""
    keys = {str(row.get("source_id")) for row in rows}
    for key in frappe.get_all("Cowork OCR History", filters={
            "owner": frappe.session.user, "push_connection": payload["connection"], "push_account_set": ["!=", ""]},
            pluck="push_account_set", order_by="creation desc", limit=20):
        if key in keys:
            return key
    return ""


def _offer(payload, keys, labels):
    """此刻列着的几本；:func:`_ask` 连同问题一起存。"""
    payload["offered"] = {"account": keys}
    payload["offered_labels"] = {"account": labels}


def _left_over(payload, row) -> bool:
    """这条连接只剩这一份，而这家今年选过的是另一份、那份不见了（按今天看，`companies.automation.day_books`，D-222）：不替人直接选上。"""
    from pearnly_cowork.connections import service

    if payload.get("target") != "express":
        return False
    # 选账套用的目录（`targets`）不带会计期间、分店号，按日期选不出来：取带这些的那一份
    catalog = service.account_set_facts(payload["connection"]).get("account_sets") or []
    full = next((item for item in catalog if item.get("source_id") == row.get("source_id")), None)
    for path in (frappe.get_hooks("cowork_push_day_books") or ()) if full else ():
        found = frappe.get_attr(path)(payload["connection"], full, frappe.utils.nowdate(), catalog)
        if found is not None:
            return len(found) > 1
    return False


def _ask_account(line_user_id, payload, reply_token, note="") -> bool:
    """请用户打字找账套；只有一份就直接选上（返回 False，接着问下一步），选过的是另一份的照样列出来请人点（:func:`_left_over`）。"""
    from pearnly_cowork.connections import account_search

    rows = _account_rows(payload)
    if not rows and _READ_ONLY.get():
        return True  # 只重问（`ask_again`）：目录还没读到就不重问这一步，不请电脑读、不起等结果
    if not rows:
        if getattr(frappe.local, "pearnly_cowork_capture", None) is not None:
            raise _StillReading()
        _clear(line_user_id)
        _request_directory(payload)
        _wait_accounts(line_user_id, payload, reply_token)
        return True
    if len(rows) == 1 and not _left_over(payload, rows[0]):
        payload.update(account_set_key=str(rows[0]["source_id"]), account_label=account_search.label(payload["target"], rows[0]))
        if not _READ_ONLY.get():
            _prefetch_account(payload)
        return False
    # 第二行照这一步实际能搜的字段（`account_search.search`：公司名、税号、账套名 / 年度文件夹 / 公司代码，同 ERP 选公司那句）
    first, second = _("Choose the account set"), _("Type the company name, tax ID or account set to find it")
    if pick.listable(len(rows)):
        # 不超过 12 份：直接列出来按序号点，不用打字（打了字没找到也照这样再列一次）
        labels = account_search.labels(payload["target"], rows)  # 仍同名的带位置（同 CC 账套下拉）
        _offer(payload, [str(row["source_id"]) for row in rows], labels)
        _ask(line_user_id, payload, reply_token, pick.ask(first, second, labels, note=note),
             [_button(str(index + 1), urlencode({"a": "cowork", "s": "account", "v": index})) for index in range(len(rows))])
        return True
    last = _last_used(payload, rows)
    last_label = next((account_search.label(payload["target"], row) for row in rows
                       if str(row.get("source_id")) == last), "")
    _offer(payload, [last] if last else [], [last_label] if last else [])
    items = [_button(_("Last used"), urlencode({"a": "cowork", "s": "account", "v": 0}))] if last else []
    _ask(line_user_id, payload, reply_token, pick.ask(first, second, count=len(rows), note=note,
                               extra=[f"{_('Last used')}: {last_label}"] if last else []), items)
    return True


def search(line_user_id, text, reply_token) -> bool:
    """在「账套」这一步收到的文字＝关键词：列出匹配的账套，按序号点选。不在这一步返回 False。"""
    from pearnly_cowork.connections import batch_fields

    from pearnly_cowork.connections import account_search

    payload = choices(line_user_id)
    if payload.get("target") and _pending(payload) == batch_fields.KIND and payload.get("department_view"):
        return _search_department(line_user_id, payload, text, reply_token)
    if not payload.get("target") or _pending(payload) != "account":
        return False
    index = typed_number(text, len((payload.get("offered") or {}).get("account") or []))
    if index is not None:
        # 列着序号时打数字＝点第几个按钮（共用 `line_ui.labels.typed_number`，12-03 真机：打数字被当关键字搜）
        _choose(line_user_id, payload, "account", index, reply_token)
        return True
    rows = _account_rows(payload)
    found = account_search.search(payload["target"], rows, text)
    if not found:
        _ask_account(line_user_id, payload, reply_token, note=_("No account set matches “{0}”").format(text[:40]))
        return True
    # 结果太多：先列前 12 个可点，末行再请多打几个字（同共用层 `write_precheck.line_ask`，NLT 12-03 #11）
    total, more, found = len(found), len(found) > MAX_RESULTS, found[:MAX_RESULTS]
    _offer(payload, [row["value"] for row in found], [row["label"] for row in found])
    typed = text
    if pick.sure(text) and account_search.certain(payload["target"], rows, text):  # 只对上一份：直接选上（用户 12-22：结果唯一不再让人点）
        _choose(line_user_id, payload, "account", 0, reply_token, note=found[0]["label"])
        return True
    text = pick.results(_("Found {0}. Tap the number to choose:").format(total),  # 抬头写找到的总数
                        [row["label"] for row in found], more, _("Too many matches; type a few more letters to narrow it down"),
                        note=_(pick.SIMILAR) if account_search.similar(payload["target"], rows, typed) else "")
    items = [_button(str(index + 1), urlencode({"a": "cowork", "s": "account", "v": index}))
             for index in range(len(found))]
    _ask(line_user_id, payload, reply_token, text, items)
    return True


def _prefetch_account(payload):
    """选定 Express 账套就让助手读这份账套的主档，推送前的库存检查才有它的资料（与网页同一个刷新）。"""
    if payload.get("target") != "express":
        return
    from pearnly_cowork.connections import service

    try:
        # 已经在读、刚读过就不再排，也不打断正在读的（与网页、CC 同一个入口）
        service.ensure_account_masters(payload["connection"], payload["account_set_key"])
    except frappe.ValidationError:
        pass


class _StillReading(Exception):
    """读好了接着回（:func:`resume_accounts`）时目录还是空的：这次不回，接着等。"""


def _wait_accounts(line_user_id, payload, reply_token):
    """这家 ERP 的账套目录还没读到（已请电脑读）：先三个点，读好了接着问账套；等不到回原来那句 +【查看结果】（点了从菜单重来，
    用户 11-22，`pearnly_core.line_ui.receipt`）。"""
    from pearnly_core.line_ui import receipt as line_receipt

    label = str(_("View result"))[:20]
    fallback = [{"type": "text", "text": _("Reading the company list from the ERP. Tap the menu again in a moment."),
                 "quickReply": {"items": [{"type": "action", "action": {
                     "type": "postback", "label": label, "data": START, "displayText": label}}]}}]
    if not line_receipt.start(f"cowork:accounts:{line_user_id}", line_user_id, reply_token, fallback,
                              resume="pearnly_cowork.line.flow.resume_accounts",
                              args={"line_user_id": line_user_id, "payload": payload},
                              topics=[f"cowork:refresh:{payload.get('connection') or ''}"]):
        line.reply(reply_token, fallback)
        return
    line_receipt.recheck(f"cowork:accounts:{line_user_id}")  # 判「目录还是空的」到登记之间可能已经读好了


def resume_accounts(line_user_id, payload):
    """（`line_receipt` 的短任务，按发单人的身份与语言）连接读完了：目录有了就接着问账套（或直接选上、问下一步），回那些消息；
    还是空的回 None 接着等。"""
    previous = getattr(frappe.local, "pearnly_cowork_capture", None)
    box = frappe.local.pearnly_cowork_capture = []
    try:
        _next(line_user_id, dict(payload or {}), "")
    except _StillReading:
        return None
    finally:
        frappe.local.pearnly_cowork_capture = previous
    return box or None


def _request_directory(payload):
    """服务端还没有这家 ERP 的账套目录：申请读一次（与网页同一个刷新），读到后再点菜单就有了。"""
    from uuid import uuid4

    from pearnly_cowork.connections import service

    try:
        service.request_refresh(payload["connection"], str(uuid4()))
    except frappe.ValidationError:
        pass


# ── 选项 ────────────────────────────────────────────────────────────────────


def _connections():
    """本人能用的连接（与网页同一个接口，按当前会话用户判），每种目标只认主连接（最早建、启用、不挂客户，
    `connections.service.main_connections`；与电脑登记、网页、CC 同一条，ADR-021）。"""
    from pearnly_cowork.connections import service

    rows = service.records(None, limit=100) or []
    return {adapter: row for adapter in service.MAIN_ADAPTERS if (row := service.main_of(rows, adapter))}


def _state(adapter, connection):
    """这条通道现在能不能选、为什么不能（判据与网页 `targets.js` 的 `ready` / `describe` 相同）。"""
    if not connection:
        return False, _("connect.state.notConnected")
    if not connection.get("enabled"):
        return False, _("connect.state.disabled")
    if adapter == "express":
        from pearnly_cowork.companion import pool

        # 池里有能写的电脑就能选（关着也排队，开机后写，D4，ADR-021）；一台都没有才不能选：池里有电脑、却没有一台能写
        # （只读文件夹的成员、登记人已失权）说「没有能写的电脑」，一台电脑都没有仍说「未连接电脑」（第 6 批）
        try:
            found = pool.for_user(connection["name"])
        except (frappe.PermissionError, frappe.DoesNotExistError):
            frappe.clear_messages()
            found = {}
        if not found.get("writers_known"):
            return False, _("intake.agent.state.noWriter" if found.get("computers") else "intake.agent.state.missing")
    return True, ""


def _targets():
    connections = _connections()
    options, lines = [], []
    for adapter in TARGETS:
        label = _target_word(adapter)
        ok, reason = _state(adapter, connections.get(adapter))
        if ok:
            options.append((adapter, label))
        else:
            lines.append(f"• {label}: {reason}")
    options.append((RECOGNIZE_ONLY, _("intake.target.recognizeOnly")))
    return options, "\n".join(lines)


def _options(step, payload):
    if step == "direction":
        return [("purchase", _("intake.dir.purchase")), ("sales", _("intake.dir.sales"))]
    if step == "payment":
        # MR.ERP 进项、销项都可选现金 / 赊账（11-14 起现购照写，按现金供应商记账）。
        return [("cash", _("Cash")), ("credit", _("Credit"))]
    if step == "posting_kind":
        return [("service", _("Service")), ("stock", _("Stock"))]
    return []


def target_name(payload) -> str:
    """只是目标 ERP 的名字（卡片上账套另起一行，取票上记的）。"""
    return _target_word(payload.get("target")) or _("intake.target.recognizeOnly")


def target_label(payload) -> str:
    """目标 ERP · 账套（识别后导出只有目标）。"""
    parts = [_target_word(payload.get("target")) or _("intake.target.recognizeOnly")]
    if payload.get("target") != RECOGNIZE_ONLY and payload.get("account_label"):
        parts.append(payload["account_label"])
    return " · ".join(parts)


def mode_label(payload) -> str:
    labels = {"cash": _("Cash"), "credit": _("Credit"), "service": _("Service"), "stock": _("Stock")}
    value = payload.get(MODE.get(payload.get("target")) or "")
    return labels.get(value, value or "")


def department_label(payload) -> str:
    """汇总里的部门（这一批选的，或跳过时的「不记部门」）；这一格没出（没有主档）回空串。"""
    from pearnly_cowork.connections import batch_fields

    value = str(payload.get(batch_fields.KIND) or "")
    if not value:
        return ""
    name = _("cowork.department.none") if value == batch_fields.NONE else (payload.get("department_label") or value)
    return f"{_('cowork.choice.department')}: {name}"


def summary(payload) -> str:
    """一行说清楚这次按什么录：目标 · 账套 · 进项 / 销项 · 入账方式 · 部门。"""
    parts = [target_label(payload), dict(_options("direction", payload)).get(payload.get("direction"), ""),
             mode_label(payload), department_label(payload)]
    return " · ".join(part for part in parts if part)


def is_start(data) -> bool:
    params = {key: values[0] for key, values in parse_qs(data or "").items()}
    return params.get("action") == "cowork_erp_start"


def is_step(data) -> bool:
    return (parse_qs(data or "").get("a") or [""])[0] == "cowork"


def allowed(user) -> bool:
    return scope.allowed("intake", user)
