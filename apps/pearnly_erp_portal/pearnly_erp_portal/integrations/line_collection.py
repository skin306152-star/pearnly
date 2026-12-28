"""LINE 里录收款（富菜单第 4 格「收款」，评估 docs/work/2026-11-11-collection-receipt-assessment.md §6、§12-1）。

一步一问（LINE 原生快捷回复 + Flex），每一步只认「当前正在问的那一步」，旧按钮点了不生效：

1. 选公司（只有一家时跳过；这家同期两本账套、没选过时接着选一次，按公司 × 会计年度记住，与 ERP 单据同一份记忆，
   `collection.service.choose_book`）→ 2. 打客户编号或名称的一部分（最多列 12 个，多了请再打几个字）→ 3. 勾发票（Flex 列表可多选、
   显示合计；余额已扣别人预留）→ 4. 收款方式（现金 + 这本账套能收钱的转账类型）→ 5. 金额 → 6. 转账发一张凭证照片（每笔一张）
   → 不够时【再加一种方式】【折扣】【下次再收】（下次再收：选哪张留余额、或逐张输入）；超过未收的请重输 → 7. 确认卡
   （公司·账套·客户·各张本次收·方式·折扣·合计）带【确认】【编辑】【撤回】。
   收款方式那一问开头写客户编号 + 名称与勾了的各张（单号 · 日期 · 未收）：客户、发票多半是系统按打的字直接选上的。选好客户以后每一步都有
   【更换客户】【取消】，填金额、等凭证另有【更换方式】（:func:`_back`、:func:`_method_again`）；停在收款方式、金额时打别的客户就换过去，
   数字只当金额（:func:`_type_other_customer`）；「ยกเลิก / 取消」打字也算取消（12-26 真实对话）。
2. 放行：【确认】按钮或打「ยืนยัน / 确认 / ok」（大小写、空格不论）→ `collection.service.release`（卡片展示的版本 + 这次 LINE
   事件号作同意）；卡片之后改过回 ``changed`` 就重出卡片。【编辑】经 `line_login.entry_url` 打开网页原生弹窗（只改这张草稿）。
   卡片有效期照 DMS（共享笔记「卡片有效期规则」A 节）：每张卡一个一次性确认号（`line_session.consume_nonce`），【确认】【撤回】都要它；
   出新卡、重开一笔、取消时旧卡失效、没放行的草稿作废；卡自出卡起 :data:`CARD_MINUTES` 分钟有效；同一张卡再点不回话，其余失效回
   :data:`EXPIRED`。【取消】只认最新那条消息上的（步号 ``turn``）。今天不在这家任何一本账套的期间里时，选公司后先问收款日期（账套跟着日期走）；出确认卡前每笔都再问一次收款日期（LINE 日历，最晚今天、最早这笔账套期间起，12-16 NLT），照选的写。
3. 结果（用户 11-22，`pearnly_core.line_ui.receipt`）：放行后先显示三个点，收款回执落库（`collection.push` → :func:`notify`）时用这次的
   回复令牌回「成功 · RE 号」/「失败 · 原因」（写前被拒退回草稿的，原卡带原因还回）；等不到回「录入中」（带【查看结果】【撤回】）。
   之后只用回复：点【查看结果】或下次进「收款」时告诉（同一笔一次），不推送。选客户、勾完发票时电脑还在读（未收清发票、收款方式）
   同样先三个点，读好了接着回下一步；等不到回原来那句「正在读取」+【刷新】/【查看结果】。

规则、权限、金额全部在 `collection.service`（LINE 只调它，不另写一份）；这里只管问与记。身份是绑定的 ERP 账号。
"""
import contextlib
import functools
import re
import secrets
from decimal import Decimal
from urllib.parse import parse_qs, urlencode

import frappe
from frappe import _

from pearnly_core import line, line_binding, line_session
from pearnly_core.line_ui import pick
from pearnly_core.line_ui import receipt as line_receipt
from pearnly_core.line_ui.labels import choice_labels, typed_number
from pearnly_core.line_ui.labels import more as more_items

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.collection import contracts
from pearnly_erp_portal.integrations import line_out

STATE = "erp_collection"
ACTION = "col"
TTL_MINUTES = 30
# 确认卡（含卡上缺凭证、等补照片那一步）自出卡起的有效期，与 DMS 订车预览一致（`line_session._STATE_TTL_MINUTES`）
CARD_MINUTES = 120
# 卡片失效（被新卡替换、过期、会话没了）统一这一句，与 DMS 同一口径（`dms.card.TXT_EXPIRED`）
EXPIRED = "This item has expired. Please start again."
STALE = "This option is no longer current"
WRITE = "collection.write"
DOCTYPE = "ERP Collection"
CASH = "@cash"
DISCOUNT = "@discount"
OLDEST, EACH = "@oldest", "@each"
MAX_CHOICES = pick.LIMIT  # 一次最多列几个（唯一定义在共用件 ``line_ui.pick``：快捷回复 13 个，留一个给「取消」）
# Flex 发票列表：每张气泡 10 张，一次最多列 50 张（一条 Flex 最多约 50KB，一行约 700 字节）；其余写「另有 N 项」，打单号能勾到
PER_BUBBLE = 10
LISTED = 50
EDIT_ROUTE = "/desk/pearnly-collections/"  # 11-14 起「收款」一页（旧的 pearnly-my-collections/<记录> 仍转过来）
# 打字确认（用户手打的词不翻译；四种语言 + ok）。比较时去掉空白、不分大小写
CONFIRM_WORDS = frozenset(("ยืนยัน", "确认", "確認", "ok", "confirm"))
# 打字取消：同点【取消】（每一步都认；四种语言）
CANCEL_WORDS = frozenset(("ยกเลิก", "取消", "キャンセル", "cancel"))
READ_FAILED = "Could not read the account set"  # 电脑或 MR.ERP 读这位客户的发票失败
SHOWN_INVOICES = 5  # 收款方式那一问开头逐张列几张（单号 · 日期 · 未收），其余写「另有 N 项」；合计那行照全部算
# 回执里这两种「不能收」带每张发票此刻的余额（`collection.push`）；没带余额的（如服务品现金制）照原因说
BALANCE_CODES = contracts.UNCOLLECTABLE  # CC 回的原样小写码（11-14 前写成大写、对不上）
_TOLD_KEY = "pearnly:erp:collection:line-told:"
_USED_KEY = "pearnly:erp:collection:line-used:"     # 已消费的确认号：同卡再点不回话
_PENDING_KEY = "pearnly:erp:collection:line-pending:"  # 「录入中」那条的撤回号（一笔一个）
USED_SECONDS = 86400


def _service():
    from pearnly_erp_portal.collection import service

    return service


# ── 会话 ────────────────────────────────────────────────────────────────────


def payload_of(line_user_id) -> dict:
    found = line_session.get_session(line_user_id) or {}
    payload = dict(found.get("payload") or {}) if found.get("state") == STATE else {}
    frappe.local.pearnly_collection_turn = payload.get("turn") or ""
    return payload


def active(line_user_id) -> bool:
    return bool(payload_of(line_user_id).get("step"))


def _save(line_user_id, payload, ttl_minutes=TTL_MINUTES):
    """存这一步。每存一次换一个步号（``turn``）：【取消】、金额按钮只认最新那条消息上的（:func:`_cancel`、:func:`_this_time`）。"""
    payload["turn"] = secrets.token_hex(4)
    frappe.local.pearnly_collection_turn = payload["turn"]
    line_session.set_session(line_user_id, STATE, payload, ttl_minutes=ttl_minutes)


def _in_turn(function):
    """收款的每个入口（第一个参数是 LINE 用户）都在本人的串行块里读会话、改、写回：连点、补发、群里同时发的一条排在后面，读到的是前一条
    写完的（块里 :func:`payload_of` 是加锁读）。一对一的事件在道里已经持有这把锁（可重入，不多等）；群聊的事件不进道
    （`line_lane.user_of`），当场在各自的网页线程里处理，靠这里排队。"""
    @functools.wraps(function)
    def run(line_user_id, *args, **kwargs):
        with line_session.serialized(line_user_id):
            return function(line_user_id, *args, **kwargs)
    return run


def _clear(line_user_id):
    line_session.clear_session(line_user_id)


@contextlib.contextmanager
def acting(user):
    """webhook 是 Guest：按绑定的这个账号调服务（权限、本人记录都按它判），做完还原。"""
    previous = frappe.session.user
    frappe.set_user(user)
    try:
        yield
    finally:
        frappe.set_user(previous)


@contextlib.contextmanager
def speaking(line_user_id, language=""):
    """后台任务里回给收款员的话用他的语言：webhook 那一刻定下的（`handlers.handle` 按手机上 LINE 的语言），没带就现取
    （`line.user_language`，取不到退回绑定账号的语言、站点语言）。在换身份（:func:`acting`）之后设：后台任务的默认语言是站点语言（泰文），
    不能让它漏到回复里。做完还原。

    锁定版 Frappe 的 ``_()`` 在后台任务里第一次调用时按排任务的会话用户定语言（``frappe.local.job.user``；webhook 排的任务是 Guest →
    站点语言），把这里设的盖掉（11-13 真机取证：凭证后那张卡变泰文）。设语言时同时告诉它这一任务的语言已定（``job.lang_resolved``）。"""
    from pearnly_core.execution import language as job_language

    with job_language.use(language or line.user_language(
            line_user_id, default=frappe.db.get_single_value("System Settings", "language") or "th")) as lang:
        yield lang


# ── 消息 ────────────────────────────────────────────────────────────────────


def _data(step, value="", **extra) -> str:
    return urlencode({"a": ACTION, "s": step, **({"v": value} if value != "" else {}), **extra})


def _button(label, data):
    label = str(label)[:20]
    return {"type": "action", "action": {"type": "postback", "label": label, "data": data, "displayText": label}}


def _cancel():
    return _button(_("Cancel"), _data("cancel", getattr(frappe.local, "pearnly_collection_turn", "") or ""))


def _back() -> list:
    """选好客户以后每一步都带的【更换客户】【取消】（12-26 真机：到了收款方式这步想换客户，只能重发菜单命令从头来）；同【取消】只认最新那条消息上的。"""
    return [_button(_("Change customer"), _data("change", getattr(frappe.local, "pearnly_collection_turn", "") or "")), _cancel()]


def _send(reply_token, messages):
    """回给这个人。后台任务里（:func:`background`）攒到最后用回复令牌发一次，令牌过期了就推送。
    进「收款」时上次之后写成 / 失败的那几笔（:func:`_told_first`）放在这次回复的最前面。"""
    prefix = getattr(frappe.local, "pearnly_collection_prefix", None) or []
    if prefix:
        frappe.local.pearnly_collection_prefix = []
        messages = [*prefix, *messages]
    box = getattr(frappe.local, "pearnly_collection_capture", None)
    if box is not None:
        box.extend(messages)  # 拼「等结果」的回复（:func:`_captured`）：不发，交给 `line_receipt`
        return True
    to = getattr(frappe.local, "pearnly_collection_to", "")
    if to:
        return line_out.reply_or_push(to, messages, reply_token)
    return line_out.reply(reply_token, messages)


@contextlib.contextmanager
def _captured():
    """块里要回给这个人的消息只收下不发（:func:`_send`）：等结果的兜底与结果由 `line_receipt` 用回复令牌发。"""
    previous = getattr(frappe.local, "pearnly_collection_capture", None)
    box = frappe.local.pearnly_collection_capture = []
    try:
        yield box
    finally:
        frappe.local.pearnly_collection_capture = previous


def _resuming() -> bool:
    return bool(getattr(frappe.local, "pearnly_collection_resuming", False))


class _StillReading(Exception):
    """读好了接着回下一步（:func:`resume_step`）时还在读：这次不回，接着等。"""


def _read_key(line_user_id) -> str:
    return f"erp:col-read:{line_user_id}"


def _wait_read(line_user_id, reply_token, topics, step, value, fallback, note=""):
    """电脑还在读（未收清发票、收款方式）：先三个点，读好了接着回这一步的下一问；等不到回 ``fallback`` 原句（用户 11-22）。
    接着回的那一次（:func:`resume_step`）又碰到还在读：不再起一轮，抛 :class:`_StillReading` 接着等。``note``：读好后那条回复最前面要说的话。"""
    if _resuming():
        raise _StillReading()
    with _captured() as messages:
        fallback()
    if not line_receipt.start(_read_key(line_user_id), line_user_id, reply_token, messages,
                              resume="pearnly_erp_portal.integrations.line_collection.resume_step",
                              args={"line_user_id": line_user_id, "step": step, "value": value, **({"note": note} if note else {})},
                              topics=topics):
        return _send(reply_token, messages)
    line_receipt.recheck(_read_key(line_user_id))  # 判「还在读」到登记之间可能已经读好了：接着回的那一步自己判


def _interrupt_wait(line_user_id, payload):
    """等这位客户的未收发票时（``reading``，:func:`_pick_customer`）人又打了字、点了按钮：那一次等待不再回话（不然它的回复会插在后面几步中间）；
    ``reading`` 留着，这一次没有换客户就接着等。已经回过兜底的（卡在人眼前了）去掉 ``reading``，照卡上的来。"""
    if payload.get("reading") and not line_receipt.forget(_read_key(line_user_id)):
        payload.pop("reading")
        line_session.set_session(line_user_id, STATE, payload, ttl_minutes=TTL_MINUTES)  # 不换步号：眼前那张卡的按钮照样认


def resume_step(line_user_id, step, value, note=""):
    """（`line_receipt` 的短任务，按收款员的身份与语言）读好了：接着走这一步，用等着的那张令牌回；还在读、或会话已不在这一步什么都不做。
    回 None：回复在这里发，不交回 `line_receipt`——读会话、写会话、回复都在本人的串行块里，同他此刻点的按钮不互相盖；
    等待已经不在了（刚点了别的、刚回过兜底）就整笔退回，会话留在人眼前那条消息上。"""
    key = _read_key(line_user_id)
    with line_session.serialized(line_user_id):
        payload = payload_of(line_user_id)
        if not line_receipt.pending(key) or (payload.get("reading") != value if step == "customer" else payload.get("step") != step):
            return None
        previous = getattr(frappe.local, "pearnly_collection_resuming", False)
        frappe.local.pearnly_collection_resuming = True
        try:
            with _captured() as messages, _guarded(""):
                if step == "customer":
                    _pick_customer(line_user_id, payload, value, "", note=note)
                else:
                    _ANSWERS[step](line_user_id, payload, value, "")
        except _StillReading:
            return None
        finally:
            frappe.local.pearnly_collection_resuming = previous
        if messages and not line_receipt.settle(key, messages):
            frappe.db.rollback()
        else:
            frappe.db.commit()  # 放开串行块之前提交：下一条事件读到的就是这次写的
    return None


@contextlib.contextmanager
def background(line_user_id, reply_token):
    """后台任务里的问答：同一套函数照常回复，消息攒到块结束一次发出（`line.batch`：先用回复令牌，不行再推送）。"""
    previous = getattr(frappe.local, "pearnly_collection_to", "")
    frappe.local.pearnly_collection_to = line_user_id
    try:
        with line.batch(line_user_id, reply_token):
            yield
    finally:
        frappe.local.pearnly_collection_to = previous


def _ask(reply_token, text, items=(), back=False):
    """``back``：客户已选好的那几步，末尾带【更换客户】【取消】（:func:`_back`）；LINE 最多 13 个按钮，选项让出一个位置（正文列着全部编号，打序号照样能选）。"""
    ends = _back() if back else [_cancel()]
    items = list(items)[:MAX_CHOICES + 1 - len(ends)] + ends
    _send(reply_token, [{"type": "text", "text": text, "quickReply": {"items": items}}])


def _text(reply_token, text):
    _send(reply_token, [{"type": "text", "text": text}])


def money(value) -> str:
    from pearnly_erp_portal.collection import texts

    return texts.money(value)


def _amount(value) -> Decimal:
    return contracts.money(value)


def _cash(payload) -> Decimal:
    """会话里记的现金：抵减大于发票时是负数（差额退现金，原生 RE0000034），其余同 :func:`_amount`。"""
    text = str(payload.get("cash") or "").strip()
    return -_amount(text[1:]) if text.startswith("-") else _amount(text or 0)


def _explain(error) -> str:
    from pearnly_erp_portal.collection import texts

    return texts.explain(error)


def _refused(reply_token):
    _text(reply_token, _("This account cannot record collections"))


@contextlib.contextmanager
def _guarded(reply_token):
    """服务端拒了（规则不过、没权限）就照码回一句；其余异常照常抛（webhook 记失败）。"""
    try:
        yield
    except contracts.CollectionError as error:
        _text(reply_token, _explain(error))
    except frappe.PermissionError:
        _refused(reply_token)


# ── 入口 ────────────────────────────────────────────────────────────────────


@_in_turn
def start(line_user_id, user, reply_token):
    """富菜单「收款」/「เมนู」里的收款按钮。"""
    if not guard.has(WRITE, user=user):
        return _refused(reply_token)
    with acting(user), _guarded(reply_token), _told_first(user):
        line_receipt.forget(_read_key(line_user_id))  # 上一笔还在等读回的：不再回话
        _discard(payload_of(line_user_id).get("name"))  # 重开一笔：上一笔没放行的草稿作废，它的卡跟着失效
        rows = _service().companies_for()
        if not rows:
            return _text(reply_token, _("No company is available for this account"))
        payload = {"step": "company", "companies": {row["name"]: row["company_name"] for row in rows}}
        if len(rows) == 1:
            payload["company"] = rows[0]["name"]
            return _after_company(line_user_id, payload, reply_token)
        _save(line_user_id, payload)
        _ask_company(reply_token, payload)


@_in_turn
def answer(line_user_id, user, data, reply_token, event_id="", picked=""):
    """``a=col`` 的按钮点回来。``picked``：日历选的日期（LINE ``postback.params.date``，收款日期那一步）。"""
    params = {key: values[0] for key, values in parse_qs(data or "").items()}
    step, value = params.get("s") or "", params.get("v", "") or (str(picked or "") if params.get("s") == "pick" else "")
    if step == "start":
        return start(line_user_id, user, reply_token)
    if not guard.has(WRITE, user=user):
        return _refused(reply_token)
    with acting(user), _guarded(reply_token):
        if step == "cancel":
            return _cancel_step(line_user_id, value, reply_token)
        if step == "change":
            return _change_customer(line_user_id, value, reply_token)
        if step == "method_again":
            return _change_method(line_user_id, value, reply_token)
        if step == "ok":  # 卡片上的【确认】：只认当前这张卡的一次性确认号
            return _confirm_tap(line_user_id, params, reply_token, event_id)
        if step == "wd":
            return _withdraw_tap(line_user_id, params, reply_token)
        if step == "rt":
            return _retry_tap(line_user_id, params.get("n") or "", reply_token)
        if step == "res":
            return _show_result(params.get("n") or "", reply_token, line_user_id)
        payload = payload_of(line_user_id)
        if not payload.get("step"):
            return _text(reply_token, _(EXPIRED))  # 会话过期 / 已结束：不是「旧步骤」
        _interrupt_wait(line_user_id, payload)
        if step == "customer" and payload["step"] == "invoices" and (
                payload.get("reading") or payload.get("old_read") and value == payload["customer"]):
            return _pick_customer(line_user_id, payload, value, reply_token)  # 等着读时改点另一位；列着上次读到的那张卡下面的【刷新】
        handler = _ANSWERS.get(step)
        if handler is None or _STEP_OF.get(step, step) != payload["step"] or not _this_time(step, params, payload):
            return _stale(line_user_id, payload, reply_token)  # 旧步骤、旧一次提问的按钮：说一句已失效、照当前这一步再问
        handler(line_user_id, payload, value, reply_token)


def _this_time(step, params, payload) -> bool:
    """这个按钮是不是当前这一次提问的（D-42，12-23）。金额按钮只有一个数：逐张填时第 1 张的会填到第 2 张、上一笔的会填进新的一笔，认步号；
    选发票卡一张卡上要连着点好几张、勾一张换一次步号，所以整张卡认这一次选客户的号（``sheet``）。其余几步带的是值本身，不在可选里就不认。"""
    if step in ("amount", "each"):
        return bool(params.get("t")) and params["t"] == payload.get("turn")
    if step in ("inv", "invoices"):
        return bool(params.get("k")) and params["k"] == payload.get("sheet")
    return True


def _cancel_step(line_user_id, turn, reply_token):
    """【取消】只认最新那条消息上的（步号对得上）；取消时这一笔没放行的草稿一并作废。旧消息上的说一句已失效、照当前这一步再问，不动正在录的。"""
    payload = payload_of(line_user_id)
    if not payload.get("step"):
        return _text(reply_token, _(EXPIRED))
    _interrupt_wait(line_user_id, payload)
    if not turn or turn != payload.get("turn"):
        return _stale(line_user_id, payload, reply_token)
    line_receipt.forget(_read_key(line_user_id))
    _discard(payload.get("name"))
    _clear(line_user_id)
    _text(reply_token, _("Cancelled"))


def _change_customer(line_user_id, turn, reply_token):
    """【更换客户】：公司、收款日期（问过的）、账套不变，回到选客户；这一笔勾的发票、方式、金额都不带，没放行的草稿作废。旧消息上的同【取消】。"""
    payload = payload_of(line_user_id)
    if not payload.get("step"):
        return _text(reply_token, _(EXPIRED))
    _interrupt_wait(line_user_id, payload)
    if not turn or turn != payload.get("turn"):
        return _stale(line_user_id, payload, reply_token)
    line_receipt.forget(_read_key(line_user_id))
    _after_company(line_user_id, {key: payload[key] for key in ("company", "companies", "day") if payload.get(key)}, reply_token)
    _discard(payload.get("name"))  # 回到选客户以后才作废：上一行被服务端拒了时，会话还停在这张草稿上


def _change_method(line_user_id, turn, reply_token):
    """【更换方式】（填金额、等凭证那两步）：正在填的这一种不算，回到选收款方式；前面已收的几种还在。填折扣时回到【再加一种方式】那一问。"""
    payload = payload_of(line_user_id)
    if not payload.get("step"):
        return _text(reply_token, _(EXPIRED))
    _interrupt_wait(line_user_id, payload)
    if not turn or turn != payload.get("turn") or payload["step"] not in ("amount", "voucher") or payload.get("name"):
        return _stale(line_user_id, payload, reply_token)
    payload["methods"] = _settled_methods(payload)
    payload.pop("voucher_for", None)
    if payload.pop("pending", "") == DISCOUNT:
        return _after_amounts(line_user_id, payload, reply_token)
    _ask_method(line_user_id, payload, reply_token)


@_in_turn
def text(line_user_id, user, typed, reply_token, event_id="") -> bool:
    """会话停在收款里时收到的文字（客户关键字、金额、确认词）；不在收款里返回 False。"""
    payload = payload_of(line_user_id)
    step = payload.get("step")
    if not step:
        return False
    if not guard.has(WRITE, user=user):
        _refused(reply_token)
        return True
    typed = str(typed or "").strip()
    with acting(user), _guarded(reply_token):
        if _word(typed) in CANCEL_WORDS:
            _cancel_step(line_user_id, payload.get("turn"), reply_token)
            return True
        _interrupt_wait(line_user_id, payload)
        listed = _numbered(payload, step)
        index = typed_number(typed, len(listed))
        if index is not None:
            # 列着序号时打数字＝点第几个按钮（同 `line_flow.typed_number`，12-03 真机：打「5」被当关键字搜）
            _ANSWERS[step](line_user_id, payload, listed[index], reply_token)
            return True
        if step == "card":
            if is_confirm(typed):
                _confirm(line_user_id, payload.get("nonce") or "", payload.get("name") or "", reply_token, event_id)
            else:
                _show_card(line_user_id, payload, _service().card(payload["name"]), reply_token)
        elif step == "company":
            _type_company(line_user_id, payload, typed, reply_token)
        elif step == "book" and len(payload.get("books") or {}) > MAX_CHOICES:
            _type_book(line_user_id, payload, typed, reply_token)
        elif step == "menu" and len(payload.get("menus") or {}) > MAX_CHOICES:
            _type_menu(line_user_id, payload, typed, reply_token)
        elif step == "day":
            _type_day(line_user_id, payload, typed, reply_token)
        elif step == "pick":
            _answer_pick(line_user_id, payload, typed, reply_token)
        elif step == "customer" or payload.get("reading"):  # 还在等这位客户的发票、卡没出：打的字照选客户那步认
            _type_customer(line_user_id, payload, typed, reply_token)
        elif step == "invoices":
            _type_on_invoices(line_user_id, payload, typed, reply_token)
        elif step in ("amount", "each"):
            _type_amount(line_user_id, payload, typed, reply_token)
        elif step == "voucher":
            _ask_voucher(payload, reply_token)
        elif step == "method":
            _type_method(line_user_id, payload, typed, reply_token)
        else:
            # 按钮那几步打了对不上的字：先说找不到，再照这一步问一次（NLT 12-03 #10：原来没有任何提示）
            if typed:
                frappe.local.pearnly_collection_prefix = [
                    *(getattr(frappe.local, "pearnly_collection_prefix", None) or []),
                    {"type": "text", "text": _("No match for “{0}”").format(typed[:40])}]
            _repeat(line_user_id, payload, reply_token)
    return True


def _numbered(payload, step) -> list:
    """这一步此刻列着序号的选项值（按列出的顺序）；这一步没有带序号的列表回 []。"""
    found = payload.get("numbered") or {}
    if found.get("step") == step:
        return list(found.get("keys") or [])  # 打字找出来的那份（选公司）
    if step == "company":
        rows = list(payload.get("companies") or {})
        return rows if len(rows) <= MAX_CHOICES else []
    if step == "book":
        rows = list(payload.get("books") or {})
        return rows if len(rows) <= MAX_CHOICES else []  # 放不下改打字找时没有序号（找出来的那份在上面 ``numbered``）
    if step == "menu":
        rows = list(payload.get("menus") or {})
        return rows if len(rows) <= MAX_CHOICES else []
    if step in ("customer", "method"):
        return list(payload.get("offered") or [])  # 客户：找到的 {编码: 名称}（按列出顺序）；收款方式：列出的几种
    return []


def _word(typed) -> str:
    return re.sub(r"\s+", "", str(typed or "")).casefold()


def is_confirm(typed) -> bool:
    return _word(typed) in CONFIRM_WORDS


_MONEY_MARKS = re.compile(r"[\s,./\-+฿]|บาท|baht|thb|泰铢|バーツ|元|円")


def _numeral(typed) -> bool:
    """打的是数字（可带千分位、小数点、「บาท」这类单位）：当金额看，不拿去搜客户。"""
    return _MONEY_MARKS.sub("", str(typed or "").casefold()).isdigit()


# ── 公司 ────────────────────────────────────────────────────────────────────


def _ask_company(reply_token, payload, note=""):
    from pearnly_erp_portal.integrations.line_flow import short_name

    rows = list(payload["companies"].items())
    text = pick.ask(_("Choose the company"), _("Type the company name, tax ID or account set to find it"),
                    [label for _key, label in rows], note=note)
    if not pick.listable(len(rows)):
        return _ask(reply_token, text)
    labels = choice_labels([short_name(label) for _key, label in rows])
    _ask(reply_token, text, [_button(text, _data("company", key)) for text, (key, _label) in zip(labels, rows)])


def _pick_company(line_user_id, payload, value, reply_token, note=""):
    if value not in payload.get("companies", {}):
        return _text(reply_token, _("This option is no longer current"))
    payload["company"] = value
    payload.pop("numbered", None)
    _after_company(line_user_id, payload, reply_token, note=note)


def _after_company(line_user_id, payload, reply_token, note="", day_note=""):
    """公司定了：今天（或已选的收款日期）不在这家任何一本账套的期间里，先问收款日期（`service.day_options`，账套跟着日期走）；
    这一天的账套定得下来就去找客户；同期两本、没选过先选一次（A10，11-12）。"""
    # ``note``：回显刚选的（公司名），挂在下一步的问句上；``day_note``：只挂在「再问收款日期」上（打的日期认不出 / 在期间外）
    service = _service()
    asked_day = service.day_options(payload["company"], payload.get("day"))
    if asked_day:
        payload.update(step="day", periods=asked_day["periods"])  # 全部期间都写进问句；按钮放得下 12 个（`_ask_day`）
        payload.pop("day", None)
        _save(line_user_id, payload)
        return _ask_day(reply_token, payload, day_note or note)
    payload.pop("periods", None)
    asked = service.book_options(payload["company"], payload.get("day"))
    if asked:
        rows = asked["options"]  # 不截断：放不下 12 个就请打字找（`_ask_book`，主会话 12-18）
        payload.update(step="book", books={row["code"]: row["name"] for row in rows},
                       book_short={row["code"]: row.get("short") or row["name"] for row in rows})
        _save(line_user_id, payload)
        return _ask_book(reply_token, payload, note=note)
    payload.pop("books", None)
    payload.pop("book_short", None)
    menu = service.menu_options(payload["company"], payload.get("day"))
    if menu:
        # 账本是 MR.ERP、收款导入菜单不止一个已关联的：选一次记住（同账套那一步的按钮选法，`service.choose_menu`）
        rows = menu["options"]  # 不截断：放不下 12 个就请打字找（`_ask_menu`，主会话 12-18）
        payload.update(step="menu", menus={row["code"]: row["name"] for row in rows})
        _save(line_user_id, payload)
        return _ask_menu(reply_token, payload, note=note)
    payload.pop("menus", None)
    payload.update(step="customer")
    _save(line_user_id, payload)
    _ask_customer(reply_token, note=note, line_user_id=line_user_id, payload=payload)
    service.warm(payload["company"], payload.get("day"))  # 先回问句再预热：整本读回请求排给电脑，选好客户时多半已读好


# ── 收款日期（今天不在任何一本账套的期间里时）──────────────────────────────────


def _ask_day(reply_token, payload, note=""):
    """问收款日期：列出各本可录的期间；快捷回复是各本本年段的最后一天（日期 + 账套短名），也可以直接打日期。"""
    from pearnly_erp_portal.collection import texts
    from pearnly_erp_portal.integrations.line_cards import _be_date

    rows = payload.get("periods") or []
    lines = [note] if note else []
    lines += [_("Choose the collection date"), texts.periods_text(rows, _be_date)]  # 佛历日 / 月 / 年，同卡片；打字也认这种写法
    if not pick.listable(len(rows)):
        # 期间多于按钮放得下的：问句里照列全部，按钮给最近的 12 段，并明说可以打日期（不悄悄截断，主会话 12-18）；
        # 例子照 `service.parse_day` 认的佛历「日/月/年」
        lines.append(_("Type the date, e.g. 31/12/2569"))
        rows = rows[-MAX_CHOICES:]
    _ask(reply_token, "\n".join(lines),
         [_button(f"{_be_date(row['last'])} {row.get('short') or ''}".strip()[:20], _data("day", row["last"])) for row in rows])


def _answer_day(line_user_id, payload, value, reply_token):
    payload["day"] = value
    _after_company(line_user_id, payload, reply_token)


def _type_day(line_user_id, payload, typed, reply_token):
    day = _service().parse_day(typed)
    if not day:
        return _ask_day(reply_token, payload, note=_("No match for “{0}”").format(typed[:40]))
    payload["day"] = day
    _after_company(line_user_id, payload, reply_token, day_note=_("No match for “{0}”").format(typed[:40]))


# ── 账套（同期两本时）───────────────────────────────────────────────────────


def _ask_book(reply_token, payload, note=""):
    """同名的副本与真账只有位置不同：列表写全「名称 · 位置」，按钮放序号与短名（账套目录名，撞了带年度；`service._with_short`）。"""
    rows = list(payload["books"].items())
    # 第二行照 `_type_book` 实际认的字段（显示名「名称 · 位置」、账套键、目录名）
    text = pick.ask(_("Choose the account set"), _("Type the account set name or folder name to find it"),
                    [label for _key, label in rows], note=note)
    if not pick.listable(len(rows)):
        return _ask(reply_token, text)
    labels = [str(index) for index in range(1, len(rows) + 1)]  # 按钮只放序号，区分靠问句里的编号全名（同 Cowork 账套步，真机 12-18）
    _ask(reply_token, text,
         [_button(text, _data("book", key)) for text, (key, _label) in zip(labels, rows)])


def _type_book(line_user_id, payload, typed, reply_token):
    """账套多于 12 本时打名称里的字找（同选公司 `_type_company`、LINE 采购 / 销售选账套）：目录名 / 账套键整串命中或只找到一本就选上。"""
    from pearnly_erp_portal.integrations import line_flow

    short = payload.get("book_short") or {}
    labels = payload["books"]
    rows = [(code, label, [code, short.get(code) or ""]) for code, label in labels.items()]
    exact, found = line_flow.match(rows, typed)
    if exact:
        return _answer_book(line_user_id, payload, exact, reply_token)
    if line_flow.certain(rows, typed):
        return _answer_book(line_user_id, payload, found[0][0], reply_token)
    if not found:
        return _ask_book(reply_token, payload, note=_("No match for “{0}”").format(typed[:40]))
    total, more, found = len(found), len(found) > MAX_CHOICES, found[:MAX_CHOICES]
    payload["numbered"] = {"step": "book", "keys": [key for key, _label in found]}  # 打序号选（`_numbered`）
    _save(line_user_id, payload)
    _ask(reply_token, _found(total, [label for _key, label in found], more, line_flow.similar(rows, typed)),
         [_button(str(index), _data("book", key)) for index, (key, _label) in enumerate(found, 1)])  # 账套只放序号（同上）


def _answer_book(line_user_id, payload, value, reply_token):
    if value not in (payload.get("books") or {}):
        return _text(reply_token, _("This option is no longer current"))
    _service().choose_book(payload["company"], value, payload.get("day"))
    payload.pop("numbered", None)
    _after_company(line_user_id, payload, reply_token)


def _ask_menu(reply_token, payload, note=""):
    rows = list(payload["menus"].items())
    # 第二行照 `_type_menu` 实际认的字段（菜单代码、名称）
    text = pick.ask(_("Choose the MR.ERP collection menu"), _("Type the menu name or code to find it"),
                    [label for _key, label in rows], note=note)
    if not pick.listable(len(rows)):
        return _ask(reply_token, text)
    labels = choice_labels([label for _key, label in rows])
    _ask(reply_token, text,
         [_button(text, _data("menu", key)) for text, (key, _label) in zip(labels, rows)])


def _type_menu(line_user_id, payload, typed, reply_token):
    """导入菜单多于 12 个时打名称里的字找（同账套 `_type_book`）：代码整串命中或只找到一个就选上。"""
    from pearnly_erp_portal.integrations import line_flow

    labels = payload["menus"]
    rows = [(code, label, [code]) for code, label in labels.items()]
    exact, found = line_flow.match(rows, typed)
    if exact:
        return _answer_menu(line_user_id, payload, exact, reply_token)
    if line_flow.certain(rows, typed):
        return _answer_menu(line_user_id, payload, found[0][0], reply_token)
    if not found:
        return _ask_menu(reply_token, payload, note=_("No match for “{0}”").format(typed[:40]))
    total, more, found = len(found), len(found) > MAX_CHOICES, found[:MAX_CHOICES]
    payload["numbered"] = {"step": "menu", "keys": [key for key, _label in found]}  # 打序号选（`_numbered`）
    _save(line_user_id, payload)
    _ask(reply_token, _found(total, [label for _key, label in found], more, line_flow.similar(rows, typed)),
         [_button(text, _data("menu", key)) for text, (key, _label) in zip(choice_labels([label for _key, label in found]), found)])


def _answer_menu(line_user_id, payload, value, reply_token):
    if value not in (payload.get("menus") or {}):
        return _text(reply_token, _("This option is no longer current"))
    _service().choose_menu(payload["company"], value, payload.get("day"))
    payload.pop("numbered", None)
    _after_company(line_user_id, payload, reply_token)


def _type_company(line_user_id, payload, typed, reply_token):
    from pearnly_erp_portal.integrations import line_flow

    # 与采购 / 销售选公司同一份（`line_flow.match`）：名称、税号、账套目录名等，不分大小写包含（11-15 真机：按税号找不到）
    rows = line_flow.company_rows(payload["companies"])
    exact, found = line_flow.match(rows, typed)
    labels = payload["companies"]
    # 打字选中的（税号、账套名、名称唯一命中）：下一问的第一行是选中的那家，点按钮的有按钮字可看（11-15 真机）
    if exact:
        return _pick_company(line_user_id, payload, exact, reply_token, note=labels.get(exact) or "")
    found = [(key, labels.get(key) or label) for key, label in found]
    if line_flow.certain(rows, typed):
        return _pick_company(line_user_id, payload, found[0][0], reply_token, note=found[0][1])
    if not found:
        return _ask_company(reply_token, payload, note=_("No match for “{0}”").format(typed[:40]))
    # 结果太多：先列前 12 个（`match` 已按名称相同 / 开头相同排在前）可点，末行再请多打几个字（同共用层
    # `write_precheck.line_ask`，NLT 12-03 #11）
    total, more, found = len(found), len(found) > MAX_CHOICES, found[:MAX_CHOICES]
    payload["numbered"] = {"step": "company", "keys": [key for key, _label in found]}  # 打序号选（`_numbered`）
    _save(line_user_id, payload)
    _ask(reply_token, _found(total, [label for _key, label in found], more, line_flow.similar(rows, typed)),  # 抬头写找到的总数
         [_button(text, _data("company", key)) for text, (key, _label) in zip(choice_labels([label for _key, label in found]), found)])


# ── 客户 ────────────────────────────────────────────────────────────────────


def _found(total, labels, more, near=False) -> str:
    """打字找到的：「找到 N 个」+ 前 12 个编号，还有更多时末行请多输入几个字（共用件 ``line_ui.pick``）。"""
    return pick.results(_("Found {0}. Tap the number to choose:").format(total), labels, more,
                        _("Too many matches; type a few more letters to narrow it down"), note=_(pick.SIMILAR) if near else "")


def _ask_customer(reply_token, note="", line_user_id=None, payload=None):
    """问客户：先取这家公司的客户 13 位判多少（同打字找的 `service.customers`，空词 = 全部，服务端分页）——不超过 12 位直接列序号按钮，
    多于 12 位请打字找（12-18「超过 12 个才让输入匹配」）。第二行照 `service.customers` 实际认的字段（名称、编号、税号、电话，对不上时按单号）。"""
    first = _("Choose the customer")
    second = _("Type the customer name, code, tax ID, phone or document number to find it")
    items = []
    if payload is not None and line_user_id:
        found = _service().customers(payload["company"], "", limit=pick.LIMIT + 1)
        if found["items"] and pick.listable(max(len(found["items"]), int(found.get("total") or 0))):
            items = found["items"]
    if not items:
        return _ask(reply_token, pick.ask(first, second, count=pick.LIMIT + 1, note=note))
    offered = {row["code"]: row["name"] for row in items}  # 打序号选（`_numbered`）、点按钮核对（`_pick_customer`）
    if list((payload.get("offered") or {}).items()) != list(offered.items()):  # 重问同一份（`ask_again`）不另存、不换步号
        payload["offered"] = offered
        _save(line_user_id, payload)
    _ask(reply_token, pick.ask(first, second, [f"{row['code']} {row['name']}" for row in items], note=note),
         [_button(text, _data("customer", row["code"])) for text, row in zip(choice_labels([row["name"] for row in items]), items)])


def _type_customer(line_user_id, payload, typed, reply_token, switching=False):
    """打字找客户。``switching``：停在选发票卡上打的（已有一位客户、可能勾过），只有编号打全或打发票号才直接换人，其余列出来点。"""
    if not typed:
        return _ask_customer(reply_token, line_user_id=line_user_id, payload=payload)
    found = _service().customers(payload["company"], typed, limit=MAX_CHOICES)
    items = found["items"]
    # 打的是发票号：点名的那几张记下来，选定客户后先勾上（:func:`_pick_customer`）
    payload["named"] = {code: _named(typed, docnums) for code, docnums in (found.get("invoices") or {}).items()}
    exact = [row for row in items if str(row["code"]).casefold() == typed.casefold()]
    # 编号打全，或（名称、税号、电话、发票号）只对上一位：直接选上，不列只有一项的单子（同选公司）
    if len(exact) == 1 or (len(items) == 1 and (found.get("invoices") or (found.get("certain") and pick.sure(typed) and not switching))):
        return _pick_customer(line_user_id, payload, (exact or items)[0]["code"], reply_token)
    if not items:
        if payload.get("reading"):  # 等着读上一位的发票时打的、没找到：说一句，接着等
            return _pick_customer(line_user_id, payload, payload["reading"], reply_token, note=_("No match for “{0}”").format(typed[:40]))
        return _ask_customer(reply_token, note=_("No match for “{0}”").format(typed[:40]), line_user_id=line_user_id, payload=payload)
    payload.pop("reading", None)
    # 选发票那步打了别的客户（:func:`_type_on_invoices`）：回到选客户；勾过的留着，点回这位客户还在（:func:`_pick_customer`）
    payload["step"] = "customer"
    payload["offered"] = {row["code"]: row["name"] for row in items}
    _save(line_user_id, payload)
    # 结果太多：先列前 12 个可点，末行再请多打几个字（同共用层 `write_precheck.line_ask`，NLT 12-03 #11）
    _ask(reply_token, _found(max(len(items), int(found.get("total") or 0)), [f"{row['code']} {row['name']}" for row in items],
                             int(found.get("total") or 0) > len(items), found.get("similar")),
         [_button(text, _data("customer", row["code"])) for text, row in zip(choice_labels([row["name"] for row in items]), items)])


def _named(typed, docnums) -> list:
    """打的发票号点名了哪几张：打全的都算；只打了一段的，只对上一张才算。"""
    words = set(typed.casefold().split())
    return [docnum for docnum in docnums if docnum.casefold() in words] or (list(docnums) if len(docnums) == 1 else [])


def _pick_customer(line_user_id, payload, value, reply_token, note=""):
    """客户定了（打字、点按钮、打序号、打发票号都走这里）：只有一张未收的发票就直接选上、问收款方式；否则出选发票卡，打发票号点名的先勾上。

    先等电脑（或 MR.ERP）按这位客户读完再出（D-123，同网页与 CC）：读好前显示 LINE 自带的三个点，读好了用同一张回复令牌回。等不到、电脑没连、
    要更新、读失败时照列上次读到的，卡上写明原因与读取时刻（``old_read``），这份可能不全，只剩一张也不替人选。"""
    service = _service()
    if value not in (payload.get("offered") or {}) and not service.customers(payload["company"], value, limit=1)["items"]:
        return _text(reply_token, _("This option is no longer current"))
    # 叫醒的是「读失败」：不再请电脑重读（会一直失败到等待到头），照读失败列上次的
    failed = _resuming() and service.read_failed(payload["company"], value, payload.get("day"))
    found = service.open_invoices(payload["company"], value, payload.get("day"), refresh=not failed)
    state = "failed" if failed else found.get("refresh")
    waiting = state == "reading"
    if waiting and _resuming():
        raise _StillReading()
    name = (payload.get("offered") or {}).get(value) or next(
        (row["name"] for row in service.customers(payload["company"], value, limit=MAX_CHOICES)["items"]
         if row["code"] == value), value)
    payload.pop("offered", None)
    payload.pop("reading", None)
    if waiting:
        payload["reading"] = value
        # 这次回复前面要说的（点了旧按钮：选项已失效）跟着走：读好了、等不到都要说
        said = [message["text"] for message in getattr(frappe.local, "pearnly_collection_prefix", None) or [] if message.get("text")]
        frappe.local.pearnly_collection_prefix = []
        note = "\n".join([*said, *([note] if note else [])])
    payload["old_read"] = {} if state == "ready" else {"state": state, "at": found.get("read_at") or ""}
    kept = list(payload.get("picked") or []) if value == payload.get("customer") else []  # 点回同一位客户：勾过的还在
    payload.update(customer=value, customer_name=name, sheet=secrets.token_hex(4), direct="", picked=[], cash="0", methods=[], allocation=None,
                   due={row["docnum"]: row["available"] for row in found["items"]},
                   dates={row["docnum"]: row["doc_date"] for row in found["items"]},
                   # 抵减单（减项 / 定金，从合计里扣，列在发票下面）：单号 → 类型
                   kinds={row["docnum"]: row["rectyp"] for row in found["items"]
                          if contracts.is_offset(row.get("rectyp"))},
                   order=[row["docnum"] for row in found["items"]])
    wanted = [*kept, *((payload.get("named") or {}).get(value) or [])]
    payload["picked"] = [docnum for docnum in payload["order"] if docnum in wanted]
    if not payload["order"]:
        payload["step"] = "customer"
        _save(line_user_id, payload)
        if waiting:
            # 先三个点，读好了接着出发票列表；等不到回「正在读取」（按账本说 MR.ERP / Express）+【刷新】
            return _wait_read(line_user_id, reply_token, service.reading_topics(payload["company"], payload.get("day"), value),
                              "customer", value, lambda: _ask(reply_token, "\n".join([*([note] if note else []), service.reading_text(payload["company"])]),
                                                              [_button(_("Refresh"), _data("customer", value))]), note=note)
        if state == "offline":  # 读不到不是「没有」：照实说电脑没连
            return _ask_customer(reply_token, note=_("No computer connected"), line_user_id=line_user_id, payload=payload)
        if state == "outdated":
            return _ask_customer(reply_token, note=_("CC Desktop needs an update"), line_user_id=line_user_id, payload=payload)
        if state == "failed":
            return _ask_customer(reply_token, note=_(READ_FAILED), line_user_id=line_user_id, payload=payload)
        # 带上是哪一位：打一段名称只对上一位时是系统选上的，名字没在前面出现过
        return _ask_customer(reply_token, note=f"{name}\n{_('No open invoices')}", line_user_id=line_user_id, payload=payload)
    payload["step"] = "invoices"
    if waiting:
        _save(line_user_id, payload)
        return _wait_read(line_user_id, reply_token, service.reading_topics(payload["company"], payload.get("day"), value),
                          "customer", value, lambda: _show_invoices(payload, reply_token, note=note), note=note)
    payload.pop("named", None)
    only = payload["order"][0] if len(payload["order"]) == 1 else ""
    # 三种出卡由人点：列的是上次读到的（可能少了刚开的）；只剩抵减单（不能单独收）；勾过 / 点名的那张已不在、剩下的是另一张（不替人换成没说过的那张）
    if only and not payload["old_read"] and not _is_offset(payload, only) and (not wanted or only in wanted):
        # 只有一张未收的发票：不出只有一项的选发票卡、不用再点【下一步】（用户 12-18、12-22 真机）；客户与单号写在下一问的第一行
        # （:func:`_status_line`）和确认卡上，金额在确认卡【编辑】里还能改，【取消】重来
        payload.update(picked=[only], direct=only)
        _save(line_user_id, payload)
        if note:  # 从建草稿那一步退回来的原因（:func:`_draft`）
            frappe.local.pearnly_collection_prefix = [*(getattr(frappe.local, "pearnly_collection_prefix", None) or []),
                                                      {"type": "text", "text": note}]
        try:
            return _answer_invoices_done(line_user_id, payload, "", reply_token)
        except _StillReading:
            # 正在接着回「客户」这一步（:func:`resume_step`），收款方式却还在读：这一次等的不是它，接不上——出卡，那张已勾好，点【下一步】
            return _show_invoices(payload, reply_token)
    _save(line_user_id, payload)
    _show_invoices(payload, reply_token, note=note)


def _answer_customer(line_user_id, payload, value, reply_token):
    _pick_customer(line_user_id, payload, value, reply_token)


# ── 发票（多选）─────────────────────────────────────────────────────────────


def _is_offset(payload, docnum) -> bool:
    return docnum in (payload.get("kinds") or {})


def _signed(payload, docnum, value) -> Decimal:
    """抵减单记负数（合计 = 发票 − 抵减）。"""
    return -_amount(value) if _is_offset(payload, docnum) else _amount(value)


def _picked_total(payload) -> Decimal:
    return sum((_signed(payload, docnum, payload["due"][docnum]) for docnum in payload.get("picked") or []), contracts.ZERO)


def _picked_invoices(payload) -> list:
    return [docnum for docnum in payload.get("picked") or [] if not _is_offset(payload, docnum)]


def _full(payload, docnums) -> list:
    return [{"docnum": docnum, "amount": payload["due"][docnum]} for docnum in docnums]


def _show_invoices(payload, reply_token, note=""):
    from pearnly_erp_portal.integrations import line_collection_cards as cards

    again = [_button(_("Refresh"), _data("customer", payload["customer"]))] if payload.get("old_read") else []
    messages = [{**cards.invoices(payload), "quickReply": {"items": [*again, *_back()]}}]
    if note:
        messages.insert(0, {"type": "text", "text": note})
    _send(reply_token, messages)


def old_read_text(payload) -> str:
    """列的是上次读到的发票时卡上那一行：为什么不是刚读的 · 上次读取时刻（佛历日期 时:分）；刚读回的回空串。"""
    found = payload.get("old_read") or {}
    if not found:
        return ""
    from pearnly_erp_portal.integrations.line_cards import _be_date

    reason = {"offline": _("No computer connected"), "outdated": _("CC Desktop needs an update"),
              "reading": _service().reading_text(payload["company"])}.get(found.get("state")) or _(READ_FAILED)
    at = str(found.get("at") or "")
    return " · ".join(part for part in (reason, _("Last read {0}").format(f"{_be_date(at)} {at[11:16]}") if at else "") if part)


def _answer_invoice(line_user_id, payload, value, reply_token):
    if value not in payload.get("due", {}):
        return _stale(line_user_id, payload, reply_token)
    picked = list(payload.get("picked") or [])
    if value in picked:
        picked.remove(value)
    elif len(picked) >= contracts.MAX_INVOICES:  # 当场说，不等到出确认卡才拒；勾上的都要列在卡上，再多这张卡也发不出去
        return _show_invoices(payload, reply_token, note=_explain(contracts.CollectionError(contracts.INVOICES_TOO_MANY)))
    else:
        picked.append(value)
    payload["picked"] = [docnum for docnum in payload["order"] if docnum in picked]
    _save(line_user_id, payload)
    _show_invoices(payload, reply_token)


def _type_on_invoices(line_user_id, payload, typed, reply_token):
    """停在选发票这步打的字（NLT 12-03 #10：原来只把同一张卡原样再发一次）：列表里的单号 → 勾上 / 取消这张；否则同选客户那步
    找客户（编号、名称、税号、发票号），对上别的客户就换过去；都对不上，卡上面说找不到。"""
    wanted, order = typed.casefold(), payload.get("order") or []
    docnum = next((docnum for docnum in order if docnum.casefold() == wanted), None)
    if docnum is None and len(wanted) >= _service().INVOICE_PART_MIN:  # 单号的一段（同客户栏按发票号找）：只对上一张才算
        parts = [docnum for docnum in order if wanted in docnum.casefold()]
        docnum = parts[0] if len(parts) == 1 else None
    if docnum:
        return _answer_invoice(line_user_id, payload, docnum, reply_token)
    found = _service().customers(payload["company"], typed, limit=MAX_CHOICES) if typed else {"items": []}
    codes = [row["code"] for row in found["items"]]
    if not codes:
        return _show_invoices(payload, reply_token, note=_("No match for “{0}”").format(typed[:40]))
    if codes == [payload.get("customer")]:  # 还是这位客户：勾的不动
        return _show_invoices(payload, reply_token)
    _type_customer(line_user_id, payload, typed, reply_token, switching=True)


READING_CODES = ("express.masters_reading", "collection.mrerp_reading")  # 主档还在读（Express / MR.ERP）


def _answer_invoices_done(line_user_id, payload, value, reply_token):
    if not _picked_invoices(payload):
        return _show_invoices(payload, reply_token, note=_("Choose at least one invoice"))
    total = _picked_total(payload)
    payload.update(cash="0", methods=[], allocation=None)
    if total <= 0:
        # 抵减正好抵平：不收钱、不问方式（原生净额 0 的 RE）；抵减大于发票：差额退现金（原生 RE0000034，现金记负数），也不问方式
        payload.update(cash=contracts.text(total), allocation=_full(payload, payload["picked"]))
        return _draft(line_user_id, payload, reply_token)
    try:
        _ask_method(line_user_id, payload, reply_token)
    except contracts.CollectionError as error:
        if error.code not in READING_CODES:
            raise
        # 收款方式要的主档电脑还在读：先三个点，读好了接着问收款方式；等不到回「正在读取」+【查看结果】（点了接着出这一步）
        _wait_read(line_user_id, reply_token, _service().reading_topics(payload["company"], payload.get("day")), "invoices", "",
                   lambda: _send(reply_token, [{"type": "text", "text": _explain(error), "quickReply": {"items": [
                       _button(_("View result"), _data("invoices", k=payload.get("sheet") or "")), *_back()]}}]))


# ── 收款方式与金额 ───────────────────────────────────────────────────────────


def _paid(payload) -> Decimal:
    return _cash(payload) + sum((_amount(row["amount"]) for row in payload.get("methods") or []),
                                                   contracts.ZERO)


def _rest(payload) -> Decimal:
    return _picked_total(payload) - _paid(payload)


def _catalog(payload) -> dict:
    found = payload.get("catalog")
    if found is None:
        found = payload["catalog"] = _service().methods(payload["company"], payload.get("day"))
    return found


def _unused(payload) -> list:
    """还能加的方式：``[(值, 名称)]``（现金一次、每种转账一次）。"""
    found, used = _catalog(payload), {row["prefix"] for row in payload.get("methods") or []}
    if found.get("single") and (_cash(payload) or any(
            row.get("role") == contracts.TRANSFER for row in payload.get("methods") or [])):
        return []  # 账本是 MR.ERP：一笔只收一种钱（现金或一个银行），选过就不再加；折扣另算
    out = [(CASH, _("Cash"))] if found.get("cash") and not _cash(payload) else []
    return out + [(row["prefix"], row.get("label") or row["name"]) for row in found.get("transfers") or []
                  if row["prefix"] not in used]


def _status_line(payload, detail=False) -> str:
    """一问的开头。还没录过钱时写明是哪位客户（编号 + 名称），``detail`` 再列勾了哪几张（单号 · 日期 · 未收）——客户、发票多半是系统按打的字
    直接选上的，看一眼就能认（用户 12-26）；录过一种以后只写已收与未收。"""
    picked = payload.get("picked") or []
    lines = []
    if not _paid(payload):
        lines.append(f"{payload['customer']} {payload.get('customer_name') or ''}".strip())
        if detail:
            lines += [_invoice_line(payload, docnum) for docnum in picked[:SHOWN_INVOICES]]
            if len(picked) > SHOWN_INVOICES:
                lines.append(more_items(len(picked) - SHOWN_INVOICES))
    lines.append(_("{0} selected · total {1}").format(len(picked), money(_picked_total(payload))))
    if _paid(payload):
        lines.append(_("Received {0} · due {1}").format(money(_paid(payload)), money(_rest(payload))))
    return "\n".join(lines)


def _invoice_line(payload, docnum) -> str:
    """一张发票：单号 · 日期（佛历，同选发票卡）· 未收；抵减单标类型、金额带负号。"""
    from pearnly_erp_portal.integrations.line_cards import _be_date
    from pearnly_erp_portal.integrations.line_collection_cards import _kind

    kind = _kind((payload.get("kinds") or {}).get(docnum))
    due = ("-" if kind else "") + money(payload["due"][docnum])
    return " · ".join(part for part in (docnum, kind, _be_date((payload.get("dates") or {}).get(docnum)), _("Due {0}").format(due)) if part)


def _ask_method(line_user_id, payload, reply_token, note=""):
    options = _unused(payload)
    payload.update(step="method", offered=[key for key, _label in options])
    _save(line_user_id, payload)
    if not options:
        return _ask(reply_token, _("This collection method is not available"), back=True)
    if len(options) == 1:  # 只有一种能选：不问，直接问金额（问句里写着是哪一种）
        return _answer_method(line_user_id, payload, options[0][0], reply_token)
    lines = [note] if note else []
    lines += [_status_line(payload, detail=True), _("Choose the collection method")]
    lines += [f"{index}. {label}" for index, (_key, label) in enumerate(options, 1)]
    _ask(reply_token, "\n".join(lines),
         [_button(text, _data("method", key)) for text, (key, _label) in zip(choice_labels([label for _key, label in options]), options)],
         back=True)


def _type_method(line_user_id, payload, typed, reply_token):
    """停在收款方式这步打的字：是列出的某一种方式的名称就选它；不是方式的，当成要换客户去找（:func:`_type_other_customer`）；
    打的是数字（多半先打了金额）不去找，照这一步再问。"""
    from pearnly_erp_portal.integrations import line_flow

    offered = payload.get("offered") or []
    if len(_word(typed)) > 1 and not _numeral(typed):
        rows = [(key, label, []) for key, label in _unused(payload) if key in offered]
        _exact, found = line_flow.match(rows, typed)
        if line_flow.certain(rows, typed):
            return _answer_method(line_user_id, payload, found[0][0], reply_token)
        if not found:
            asked = _type_other_customer(line_user_id, payload, typed, reply_token)
            if asked is not None:
                return _ask_method(line_user_id, payload, reply_token, note=asked)
            return None
    _ask_method(line_user_id, payload, reply_token)


def _type_other_customer(line_user_id, payload, typed, reply_token):
    """客户已选好、还没录过钱时打的字对上别的客户：换过去（同选发票那步，规则在 :func:`_type_customer`），已回话，回 None。没换的回要说的
    那一句（空串＝不用说），由调用方照当前这一步再问。

    录过一种方式、附过凭证以后不凭打字换（那些会跟着丢），用【更换客户】；数字、确认词不当客户找。"""
    if _paid(payload) or payload.get("methods"):
        return _("No match for “{0}”").format(typed[:40])
    if not typed or _numeral(typed) or is_confirm(typed):
        return ""
    codes = [row["code"] for row in _service().customers(payload["company"], typed, limit=MAX_CHOICES)["items"]]
    if not codes:
        return _("No customer matches “{0}”").format(typed[:40])
    if codes == [payload.get("customer")]:
        return ""
    for key in ("pending", "offered"):  # ``offered`` 在收款方式那步记的是方式，不是客户
        payload.pop(key, None)
    # 客户、发票都是系统直接选上的（没勾过）：只对上一位就直接换；自己勾过发票的、只打了两三个字的，列出来点
    _type_customer(line_user_id, payload, typed, reply_token, switching=not payload.get("direct") or len(_word(typed)) < 4)
    return None


def _answer_method(line_user_id, payload, value, reply_token):
    if value not in (payload.get("offered") or []):
        return _stale(line_user_id, payload, reply_token)
    payload.pop("offered", None)
    payload.update(step="amount", pending=value)
    _save(line_user_id, payload)
    _ask_amount(payload, reply_token)


def _pending_name(payload) -> str:
    pending = payload.get("pending")
    if pending == CASH:
        return _("Cash")
    if pending == DISCOUNT:
        return _("Discount")
    return next((row.get("label") or row["name"] for row in _catalog(payload).get("transfers") or []
                 if row["prefix"] == pending), pending)


def _settled_methods(payload) -> list:
    """已经定下的几种；正在等凭证的那一种不算（还没附上）。"""
    waiting = payload.get("voucher_for") if payload.get("step") == "voucher" else ""
    return [row for row in payload.get("methods") or [] if not waiting or row["prefix"] != waiting]


def _method_again(payload) -> list:
    """填金额、等凭证那两步的【更换方式】：不止一种可选时才有（折扣：回【再加一种方式】那一问）。"""
    if payload.get("pending") != DISCOUNT and len(_unused({**payload, "methods": _settled_methods(payload)})) < 2:
        return []
    return [_button(_("Change method"), _data("method_again", payload.get("turn") or ""))]


def _ask_amount(payload, reply_token, note=""):
    rest = money(_rest(payload))
    # 只有一种收款方式时没问过方式：发票明细写在这一问
    lines = [note] if note else [_status_line(payload, detail=len(_unused(payload)) < 2)]
    if payload.get("pending") == DISCOUNT:
        lines.append(_("Enter the discount amount"))
    else:
        lines.append(_("Enter the amount for {0}").format(_pending_name(payload)))
    _ask(reply_token, "\n".join(lines), [_button(rest, _data("amount", rest.replace(",", ""), t=payload.get("turn") or "")), *_method_again(payload)],
         back=True)


def _type_amount(line_user_id, payload, typed, reply_token):
    if payload["step"] == "each":
        return _each_amount(line_user_id, payload, typed, reply_token)
    try:
        amount = contracts.money(typed, allow_zero=False)
    except contracts.CollectionError:
        # 不是金额：可能是要换客户（:func:`_type_other_customer`）；没换成就照旧请他填金额
        if _type_other_customer(line_user_id, payload, typed, reply_token) is None:
            return None
        return _ask_amount(payload, reply_token, note=_("Enter a valid amount"))
    rest = _rest(payload)
    if amount > rest:
        return _ask_amount(payload, reply_token,
                           note=_("More than the amount due {0}. Enter the amount again").format(money(rest)))
    pending = payload.pop("pending", "")
    if pending == CASH:
        payload["cash"] = contracts.text(amount)
    elif pending == DISCOUNT:
        payload["methods"].append({"prefix": _catalog(payload)["discount"]["prefix"], "amount": contracts.text(amount),
                                   "role": contracts.DISCOUNT, "voucher": ""})
    else:
        payload["methods"].append({"prefix": pending, "amount": contracts.text(amount), "role": contracts.TRANSFER,
                                   "voucher": ""})
        payload.update(step="voucher", voucher_for=pending)
        _save(line_user_id, payload)
        return _ask_voucher(payload, reply_token)
    _after_amounts(line_user_id, payload, reply_token)


def _answer_amount(line_user_id, payload, value, reply_token):
    _type_amount(line_user_id, payload, value, reply_token)


def _after_amounts(line_user_id, payload, reply_token):
    """收到的够了就建草稿出卡；不够问【再加一种方式】【折扣】【下次再收】。"""
    rest = _rest(payload)
    if rest == 0:
        payload["allocation"] = [{"docnum": docnum, "amount": payload["due"][docnum]} for docnum in payload["picked"]]
        return _draft(line_user_id, payload, reply_token)
    options = []
    if _unused(payload):
        options.append(_button(_("Add a method"), _data("more", "method")))
    if _catalog(payload).get("discount") and not any(row.get("role") == contracts.DISCOUNT
                                                       for row in payload["methods"]):
        options.append(_button(_("Discount"), _data("more", "discount")))
    options.append(_button(_("Collect later"), _data("more", "later")))
    payload["step"] = "more"
    _save(line_user_id, payload)
    _ask(reply_token, _status_line(payload), options, back=True)


def _answer_more(line_user_id, payload, value, reply_token):
    if value == "method":
        return _ask_method(line_user_id, payload, reply_token)
    if value == "discount" and _catalog(payload).get("discount"):
        payload.update(step="amount", pending=DISCOUNT)
        _save(line_user_id, payload)
        return _ask_amount(payload, reply_token)
    if value == "later":
        return _ask_split(line_user_id, payload, reply_token)
    _stale(line_user_id, payload, reply_token)


# ── 部分收款：哪张留余额 ─────────────────────────────────────────────────────


def _ask_split(line_user_id, payload, reply_token):
    picked, paid = _picked_invoices(payload), _paid(payload)
    offsets = [docnum for docnum in payload["picked"] if _is_offset(payload, docnum)]
    credit = -sum((_signed(payload, docnum, payload["due"][docnum]) for docnum in offsets), contracts.ZERO)
    if len(picked) == 1:  # 勾了的抵减单整张抵（主会话 11-28：自动分配不动抵减行），发票收「收到的 + 抵减」
        payload["allocation"] = [{"docnum": picked[0], "amount": contracts.text(paid + credit)}, *_full(payload, offsets)]
        return _draft(line_user_id, payload, reply_token)
    total = _picked_total(payload)
    # 留余额的那张：其余收满后还要收到钱（> 0）
    keeps = [docnum for docnum in picked if total - _amount(payload["due"][docnum]) < paid]
    options = [_button(_("Oldest first"), _data("split", OLDEST))]
    if len(keeps) <= MAX_CHOICES - 3:  # 另有【从最早的开始】【逐张输入】【更换客户】（【取消】不占）
        options += [_button(docnum, _data("split", docnum)) for docnum in keeps]
    options.append(_button(_("Enter each"), _data("split", EACH)))
    payload.update(step="split", offered=[OLDEST, EACH, *keeps])
    _save(line_user_id, payload)
    _ask(reply_token, _status_line(payload) + "\n" + _("Which invoice keeps the balance?"), options, back=True)


def _answer_split(line_user_id, payload, value, reply_token):
    if value not in (payload.get("offered") or []):
        return _stale(line_user_id, payload, reply_token)
    payload.pop("offered", None)
    picked, paid = _picked_invoices(payload), _paid(payload)
    offsets = [docnum for docnum in payload["picked"] if _is_offset(payload, docnum)]
    credit = -sum((_signed(payload, docnum, payload["due"][docnum]) for docnum in offsets), contracts.ZERO)
    if value == EACH:
        payload.update(step="each", each={}, at=0)
        _save(line_user_id, payload)
        return _ask_each(payload, reply_token)
    if value == OLDEST:
        rows = [{"docnum": docnum, "doc_date": payload["dates"].get(docnum) or "", "available": payload["due"][docnum],
                 "rectyp": (payload.get("kinds") or {}).get(docnum, "")} for docnum in payload["picked"]]
        allocation = contracts.allocate(rows, paid)
    else:
        others = [{"docnum": docnum, "amount": _amount(payload["due"][docnum])} for docnum in picked if docnum != value]
        allocation = [*others, *_full(payload, offsets),
                      {"docnum": value, "amount": paid + credit - sum((row["amount"] for row in others), contracts.ZERO)}]
    payload["allocation"] = [{"docnum": row["docnum"], "amount": contracts.text(row["amount"])} for row in allocation]
    _draft(line_user_id, payload, reply_token)


def _ask_each(payload, reply_token, note=""):
    docnum = payload["picked"][payload["at"]]
    due = _amount(payload["due"][docnum])
    left = _paid(payload) - sum((_signed(payload, key, value) for key, value in payload["each"].items()), contracts.ZERO)
    choices = [money(value) for value in sorted({due, max(contracts.ZERO, min(due, left)), contracts.ZERO}, reverse=True)]
    lines = [note] if note else [_("Received {0} · due {1}").format(money(_paid(payload)), money(_rest(payload)))]
    from pearnly_erp_portal.integrations.line_collection_cards import _kind

    kind = _kind((payload.get("kinds") or {}).get(docnum))  # 抵减单标类型，金额照填正数（从合计里扣）
    lines += [" · ".join(part for part in (docnum, kind, _("Due {0}").format(money(due))) if part),
              _("Enter the amount for {0}").format(docnum)]
    _ask(reply_token, "\n".join(lines), [_button(value, _data("each", value.replace(",", ""), t=payload.get("turn") or "")) for value in choices],
         back=True)


def _each_amount(line_user_id, payload, typed, reply_token):
    docnum = payload["picked"][payload["at"]]
    try:
        amount = contracts.money(typed)
    except contracts.CollectionError:
        return _ask_each(payload, reply_token, note=_("Enter a valid amount"))
    due = _amount(payload["due"][docnum])
    if amount > due:
        return _ask_each(payload, reply_token,
                         note=_("More than the amount due {0}. Enter the amount again").format(money(due)))
    payload["each"][docnum] = contracts.text(amount)
    payload["at"] += 1
    if payload["at"] < len(payload["picked"]):
        _save(line_user_id, payload)
        return _ask_each(payload, reply_token)
    entered = sum((_signed(payload, key, value) for key, value in payload["each"].items()), contracts.ZERO)
    if entered != _paid(payload) or not entered:
        payload.update(each={}, at=0)
        _save(line_user_id, payload)
        return _ask_each(payload, reply_token, note=_("Total {0} does not match {1}").format(
            money(entered), money(_paid(payload))))
    payload["allocation"] = [{"docnum": key, "amount": value} for key, value in payload["each"].items()
                             if _amount(value) > 0]
    payload.pop("each", None)
    payload.pop("at", None)
    _draft(line_user_id, payload, reply_token)


def _answer_each(line_user_id, payload, value, reply_token):
    _each_amount(line_user_id, payload, value, reply_token)


# ── 凭证 ────────────────────────────────────────────────────────────────────


def _ask_voucher(payload, reply_token):
    # 已经出过草稿的（卡上缺凭证）：方式在草稿里，要改用确认卡的【编辑】，这里只留【更换客户】【取消】
    _ask(reply_token, _("Send a photo of the transfer slip"), [] if payload.get("name") else _method_again(payload), back=True)


def wants_voucher(line_user_id) -> bool:
    return payload_of(line_user_id).get("step") == "voucher"


@_in_turn
def receive_voucher(line_user_id, user, message, reply_token):
    """会话停在「发转账凭证」时收到的图片 / PDF：webhook 里不下载（LINE 取图慢，回调里同步下载会被 LINE 断开），
    排后台取图、存凭证，再用这次的回复令牌接着问下一步。"""
    if not guard.has(WRITE, user=user):
        return _refused(reply_token)
    payload = payload_of(line_user_id)
    kind = message.get("type") or ""
    filename = message.get("fileName") or f"line-{message.get('id') or 'voucher'}.{'jpg' if kind == 'image' else 'pdf'}"
    from pearnly_core.line_ui import outbox, receipt as line_receipt

    # 取图、存凭证常超过回复令牌的有效期：先三个点，55 秒还没好用这次的令牌回「录入中」+【查看结果】，好了还在等就回、兜底回过进
    # 本人的待取箱（用户 12-18：不推送）
    key = _voucher_key(message.get("id") or "")
    if not line_receipt.start(key, line_user_id, reply_token, outbox.waiting_messages(), expect=True):
        line.start_loading(line_user_id, 30)
    frappe.enqueue("pearnly_erp_portal.integrations.line_collection.store_voucher", queue="short",
                   enqueue_after_commit=True, line_user_id=line_user_id, user=user, message_id=message.get("id") or "",
                   filename=filename, prefix=payload.get("voucher_for") or "", reply_token=reply_token,
                   language=getattr(frappe.local, "lang", None) or "", receipt_key=key)


def _voucher_key(message_id) -> str:
    return f"erp:voucher:{message_id}" if message_id else ""


def store_voucher(line_user_id, user, message_id, filename, prefix, reply_token="", language="", receipt_key=""):
    """（后台）从 LINE 取凭证、按绑定的账号存成私有凭证（`service.store_voucher`），挂到正在等凭证的那种转账上。
    回话用的令牌：还在等（``receipt_key``）就取那次的；兜底已回过就没有令牌，回话进本人的待取箱（12-18 不推送）。"""
    from pearnly_core.line_ui import receipt as line_receipt

    if line_binding.user_of(line_user_id) != user:
        line_receipt.claim(receipt_key, line_user_id)
        return
    with acting(user), speaking(line_user_id, language) as language:
        payload = payload_of(line_user_id)
        if payload.get("step") != "voucher" or payload.get("voucher_for") != prefix:
            return _slip_taken(line_user_id, prefix, line_receipt.claim(receipt_key, line_user_id))
        try:
            content = line.download_message_content(message_id)
            stored = _service().store_voucher(filename, content) if content else None
        except Exception:
            frappe.db.rollback()
            frappe.log_error(title="ERP LINE collection voucher failed", message=frappe.get_traceback()[-1500:])
            stored = None
        frappe.local.lang = language  # 存原件的那一段不许把回复的语言带偏（11-13 真机：凭证后那条变泰文）
        if receipt_key:
            reply_token = line_receipt.claim(receipt_key, line_user_id)
        if not stored:
            return line_out.reply_or_push(line_user_id, [{"type": "text", "text": _("Could not store this document")}],
                                      reply_token)
        # 取图、存凭证（外部动作）期间本人可能点了取消、换了一笔：先把存好的凭证提交，再进这个人的串行块加锁重读，
        # 还在等这一笔的凭证才挂上去；已经过去了就删掉刚存的凭证、不回话，不按旧会话把取消的流程写活（④ 第二期 L8）
        frappe.db.commit()
        with line_session.serialized(line_user_id):
            payload = payload_of(line_user_id)
            if payload.get("step") != "voucher" or payload.get("voucher_for") != prefix:
                frappe.delete_doc("File", stored["file"], ignore_permissions=True, force=True)
                frappe.db.commit()
                return _slip_taken(line_user_id, prefix, reply_token)
            return _attach_voucher(line_user_id, payload, prefix, stored, reply_token)


def _slip_taken(line_user_id, prefix, reply_token):
    """等凭证那一步已经过去。这种转账刚附过凭证（连发了两张照片）：以第一张为准，说一声、再问一遍当前这一步（12-22，原来第二张删掉不说）；
    取消了、换了一笔的不说。重问会写会话（重出确认卡）：进本人的串行块里重读一次再做，同他此刻点的按钮不互相盖。"""
    with line_session.serialized(line_user_id), background(line_user_id, reply_token), _guarded(reply_token):
        payload = payload_of(line_user_id)
        attached = payload.get("methods") or ()
        if payload.get("name"):  # 已经出了确认卡：看这笔草稿
            attached = _service().card(payload["name"]).get("methods") or ()
        if not payload.get("step") or not any(row["prefix"] == prefix and row.get("voucher") for row in attached):
            return
        # 说明放在重问的那一条前面一起发：LINE 的快捷按钮只跟最后一条
        frappe.local.pearnly_collection_prefix = [{"type": "text", "text": _(
            "A transfer slip is already attached and the first photo is used. To use another one, cancel and start again.")}]
        try:
            _repeat(line_user_id, payload, reply_token)  # overwrite-ok: 本人串行块里读的会话（块里是加锁读）
        finally:
            frappe.local.pearnly_collection_prefix = []


def _attach_voucher(line_user_id, payload, prefix, stored, reply_token):
    """（串行块里）把刚存好的凭证挂到正在等它的那种转账上，接着问下一步。"""
    with background(line_user_id, reply_token), _guarded(reply_token):
        if payload.get("name"):  # 卡片上缺凭证：补进草稿
            found = _service().card(payload["name"])
            frappe.db.commit()  # 凭证文件已存：先提交，补进草稿撞冲突整笔重来时不把它一起回滚
            card = _service().set_voucher_retried(payload["name"], found["version"], prefix, stored["file"], busy_result=True)
            if card.get("status") == _service().BUSY:
                return _text(reply_token, _("Please try again later"))
            return _show_card(line_user_id, payload, card, reply_token)
        for row in payload["methods"]:
            if row["prefix"] == prefix and not row.get("voucher"):
                row["voucher"] = stored["file"]
        payload.pop("voucher_for", None)
        _after_amounts(line_user_id, payload, reply_token)


# ── 草稿与确认卡 ─────────────────────────────────────────────────────────────


def _draft_methods(payload) -> list:
    return [{"prefix": row["prefix"], "amount": row["amount"], "voucher": row.get("voucher") or ""}
            for row in payload["methods"]]


def _draft(line_user_id, payload, reply_token):
    """金额、方式、凭证都齐了：先问收款日期（:func:`_ask_pick`，每笔都问），选好才建草稿出卡。"""
    if not payload.get("pick_day"):
        return _ask_pick(line_user_id, payload, reply_token)
    try:
        card = _service().create_draft(payload["company"], payload["customer"], payload["allocation"],
                                       cash=payload.get("cash") or 0, methods=_draft_methods(payload), source="line",
                                       doc_date=payload["pick_day"], book=payload.get("pick_book") or None, chosen=True)
    except contracts.CollectionError as error:
        # 别人刚收了同一张、余额变了：从发票那一步按此刻的余额重来（日期下次出卡前再问）
        payload.pop("pick_day", None)
        return _pick_customer(line_user_id, payload, payload["customer"], reply_token, note=_explain(error))
    _show_card(line_user_id, payload, card, reply_token)


# ── 收款日期（出确认卡前，每笔都问；12-16 NLT：发完凭证后弹日历选，可以选以前的，以所选为准）─────────────────


def _ask_pick(line_user_id, payload, reply_token, note=""):
    """问收款日期：LINE 原生日历（打开停在今天或已选的那天，最晚今天，最早这笔账套期间起——发票已按这本列出，`service.day_range`），
    也可以打日期（佛历 D/M/YYYY 或 YYYY-MM-DD）。确认卡上写出所选日期，【แก้ไข】里还能改。"""
    found = _service().day_range(payload["company"], payload.get("day") or None)
    # 这本没报期间（范围是空的）：日历只限不晚于今天，账套照日期定（`create_draft` 不带 ``book``，同 11-15 的判法）
    ranged = bool(found["start"] and found["end"])
    today = frappe.utils.nowdate()
    payload.update(step="pick", pick_book=found["book"] if ranged else "", pick_start=found["start"] if ranged else "",
                   pick_end=found["end"] if ranged else today)
    _save(line_user_id, payload)
    lines = [note] if note else []
    # 只问「收款日期」：可选范围由日历本身限定，不另写会计期间（用户 12-18 真机：「突然出现个会计期间给我看懵了」）
    lines += [_("Choose the collection date")]
    picker = {"type": "datetimepicker", "label": str(_("Pick a date"))[:20], "data": _data("pick"), "mode": "date",
              "initial": found["initial"] if ranged else min(str(payload.get("day") or today)[:10], today),
              "max": payload["pick_end"], **({"min": found["start"]} if ranged else {})}
    _ask(reply_token, "\n".join(lines), [{"type": "action", "action": picker}], back=True)


def _answer_pick(line_user_id, payload, value, reply_token):
    """日历选回来的（``postback.params.date``）或打的日期：在这笔账套的范围里、不晚于今天才往下建草稿，否则说原因再问。"""
    service = _service()
    day = service.parse_day(value)
    if day and day > frappe.utils.nowdate():
        return _ask_pick(line_user_id, payload, reply_token,
                         note=_explain(contracts.CollectionError(service.DAY_FUTURE)))
    if not day or not (payload.get("pick_start") or day) <= day <= (payload.get("pick_end") or day):
        return _ask_pick(line_user_id, payload, reply_token, note=_("No match for “{0}”").format(str(value or "")[:40]))
    payload["pick_day"] = day
    _draft(line_user_id, payload, reply_token)


def _show_card(line_user_id, payload, card, reply_token, note=""):
    """出确认卡：每张卡一个新的一次性确认号（`line_session` 同 DMS 预览卡），旧卡当场失效；会话里原来那笔是另一张草稿时，那张草稿作废。"""
    from pearnly_erp_portal.integrations import line_collection_cards as cards

    _discard(payload_of(line_user_id).get("name"), keep=card["name"])
    state = {"step": "card", "company": card["company"], "customer": card["customer"], "name": card["name"],
             "version": card["version"], "nonce": secrets.token_urlsafe(9),
             "issued": frappe.utils.now_datetime().isoformat(sep=" ")}
    if card.get("problem") == contracts.VOUCHER_MISSING:
        state.update(step="voucher", voucher_for=(card.get("detail") or {}).get("prefix") or "")
    _save(line_user_id, state, ttl_minutes=CARD_MINUTES)
    messages = [cards.confirm(card, edit_url=edit_url(card["name"]), nonce=state["nonce"])]
    if state["step"] == "voucher":
        # 缺转账凭证：先只要照片，收到后（`store_voucher` 补进草稿）才出确认卡——卡发出后不再追问（用户 11-19「问完再出卡」）
        messages = [{"type": "text", "text": _("Send a photo of the transfer slip"), "quickReply": {"items": _back()}}]
    elif card.get("problem"):
        messages.insert(0, {"type": "text", "text": _explain(contracts.CollectionError(card["problem"],
                                                                                         card.get("detail")))})
    if note:
        messages.insert(0, {"type": "text", "text": note})
    _send(reply_token, messages)


def _discard(name, keep=None):
    """这一笔没放行的草稿作废（被新卡替换、重开一笔、取消、卡片过期）。已放行的、别人的、不存在的不动。"""
    if not name or name == keep:
        return
    with contextlib.suppress(contracts.CollectionError, frappe.PermissionError):
        _service().discard_draft(name)


def edit_url(name) -> str:
    from pearnly_core.account import line_login

    return line_login.entry_url(EDIT_ROUTE + name)


# 菜单卡后重问时不重问的两步：要等电脑读数据（`_wait_read` 用这次的回复令牌接着回），拼不进菜单卡那一次回复
_NOT_ASKED_AGAIN = ("more", "split")


@_in_turn
def ask_again(line_user_id, user) -> list:
    """收款停在某一步时，这一步再问一遍的消息（不发送，调用方拼进菜单卡后的同一次回复，真机 12-01：答题中打「เมนู」后这道题要重新出现）。
    同点了旧步骤的按钮（:func:`_repeat`，确认卡、收款方式那几步照它重出一张）。没在收款里、没有收款岗位、停在要等读数据的两步
    （``_NOT_ASKED_AGAIN``）→ []；出错只记日志，不挡菜单卡。"""
    payload = payload_of(line_user_id)
    if payload.get("reading") and not line_receipt.pending(_read_key(line_user_id)):
        payload.pop("reading")  # 已回过兜底：卡在人眼前，照出
    if not payload.get("step") or payload.get("reading") or payload["step"] in _NOT_ASKED_AGAIN or not guard.has(WRITE, user=user):
        return []
    try:
        with acting(user), line_out.collecting() as messages:
            # overwrite-ok: 同点旧步骤的按钮那条现有处理（_repeat），重出当前这一步
            _repeat(line_user_id, payload, "")
        return messages
    except Exception:
        frappe.log_error(title="ERP LINE collection ask again failed", message=frappe.get_traceback()[-1500:])
        return []


def _stale(line_user_id, payload, reply_token):
    """点了旧消息上的按钮：先说这个选项已失效（同采购、销售 `line_flow.answer`），再照当前这一步问；放在同一次回复里。"""
    frappe.local.pearnly_collection_prefix = [*(getattr(frappe.local, "pearnly_collection_prefix", None) or []),
                                              {"type": "text", "text": _(STALE)}]
    return _repeat(line_user_id, payload, reply_token)


def _repeat(line_user_id, payload, reply_token):
    """照当前这一步再问一次（停在按钮那几步时打了别的字、点了旧步骤的按钮）。"""
    step = payload["step"]
    if payload.get("reading"):  # 还在等这位客户的发票：接着等，不出上次读到的
        return _pick_customer(line_user_id, payload, payload["reading"], reply_token)
    if step == "company":
        return _ask_company(reply_token, payload)
    if step == "customer":
        return _ask_customer(reply_token, line_user_id=line_user_id, payload=payload)
    if step in ("amount",) and payload.get("pending"):
        return _ask_amount(payload, reply_token)
    if step == "each":
        return _ask_each(payload, reply_token)
    if step == "voucher":
        return _ask_voucher(payload, reply_token) if not payload.get("name") else _show_card(
            line_user_id, payload, _service().card(payload["name"]), reply_token)
    if step == "card":
        return _show_card(line_user_id, payload, _service().card(payload["name"]), reply_token)
    if step == "book":
        return _ask_book(reply_token, payload)
    if step == "menu":
        return _ask_menu(reply_token, payload)
    if step == "day":
        return _ask_day(reply_token, payload)
    if step == "pick":
        return _ask_pick(line_user_id, payload, reply_token)
    if step == "invoices":
        if not payload.get("sheet"):  # 这版上线时正停在这张卡上的：卡上的按钮都没有号
            payload["sheet"] = secrets.token_hex(4)
            _save(line_user_id, payload)
        return _show_invoices(payload, reply_token)
    if step == "method":
        return _ask_method(line_user_id, payload, reply_token)
    if step == "more":
        return _after_amounts(line_user_id, payload, reply_token)
    if step == "split":
        return _ask_split(line_user_id, payload, reply_token)
    _text(reply_token, _(STALE))


# ── 放行、撤回、结果 ─────────────────────────────────────────────────────────


def _store():
    return _state()


def _used(nonce) -> bool:
    store = _store()
    return bool(nonce and store.get(store.make_key(_USED_KEY + nonce)))


def _consume(line_user_id, nonce, name) -> dict | None:
    """消费当前卡的确认号（`line_session.consume_nonce`，原子；同一个号第二次一定对不上）。回卡片那一步的会话，对不上回 None。"""
    if not nonce:
        return None
    current = line_session.get_session(line_user_id)
    if not line_session.verify_nonce(current, nonce, STATE) or (current.get("payload") or {}).get("name") != name:
        return None  # 号对得上但单号对不上（伪造）：不消费，当前卡照样有效
    claimed = line_session.consume_nonce(line_user_id, STATE, nonce)
    if claimed is None:
        return None
    store = _store()
    store.set(store.make_key(_USED_KEY + nonce), "1", ex=USED_SECONDS)
    return claimed


def _expired_card(claimed) -> bool:
    issued = claimed.get("issued")
    if not issued:
        return True
    age = frappe.utils.now_datetime() - frappe.utils.get_datetime(issued)
    return age.total_seconds() > CARD_MINUTES * 60


def _stale_card(line_user_id, nonce, name, reply_token):
    """点的不是当前卡：同一张卡已经点过（处理中 / 已处理）不回话——但点过【取消】的回「单号 · 已取消」（11-19 真机：取消后再点
    【保存】没有任何回复，用户口径是保存要回「已取消」）；被新卡替换、过期、会话没了回「已过期」。
    会话里已经不是这一笔（过期了、或已换成别的）时，这张卡的草稿作废；会话正停在同一笔的新卡上则不动它。"""
    if _used(nonce):
        found = frappe.db.get_value(DOCTYPE, name, ["name", "status", "collector"], as_dict=True) if name else None
        if found and found.status == contracts.WITHDRAWN and found.collector == frappe.session.user:
            return _text(reply_token, _status_text(found))
        return None
    # 只作废自己录的：主账号与勾了「看全部记录」的人能改别人的草稿，但点的是自己 LINE 里没有的卡（别人的、伪造的），不动那一笔
    if payload_of(line_user_id).get("name") != name and frappe.db.get_value(DOCTYPE, name, "collector") == frappe.session.user:
        _discard(name)
    return _text(reply_token, _(EXPIRED))


def _confirm_tap(line_user_id, params, reply_token, event_id):
    _confirm(line_user_id, params.get("k") or "", params.get("n") or "", reply_token, event_id)


def _confirm(line_user_id, nonce, name, reply_token, event_id):
    claimed = _consume(line_user_id, nonce, name)
    if claimed is None:
        return _stale_card(line_user_id, nonce, name, reply_token)
    if claimed.get("step") != "card":
        return _text(reply_token, _(EXPIRED))
    if _expired_card(claimed):
        _discard(name)
        _clear(line_user_id)
        return _text(reply_token, _(EXPIRED))
    _release(line_user_id, name, claimed.get("version"), reply_token, event_id)


def _release(line_user_id, name, version, reply_token, event_id):
    # 确认号已消费（`_consume` 写了会话）：先提交，放行撞冲突整笔重来时不把它一起回滚（`service.release_retried`）
    frappe.db.commit()
    result = _service().release_retried(name, version, "line:" + str(event_id or ""), busy_result=True)
    status = result["status"]
    if status == _service().BUSY:  # 重来用尽：重出确认卡（新确认号）带「请稍后重试」，只回这一次
        return _show_card(line_user_id, payload_of(line_user_id), _service().card(name), reply_token,
                          note=_("Please try again later"))
    if status == "changed":
        found = payload_of(line_user_id)
        return _show_card(line_user_id, found, _service().card(name), reply_token,
                          note=_("The collection changed. Check it again"))
    if status == "not_draft":
        if payload_of(line_user_id).get("name") == name:
            _clear(line_user_id)
        return _text(reply_token, _status_text(result["card"]))
    if status == "invalid":
        card = _service().card(name)
        code, detail = result.get("code"), result.get("detail") or {}
        available = detail.get("available") if isinstance(detail, dict) else None
        if code == contracts.OVER_COLLECTED and isinstance(available, dict):
            # 11-12 三星实测：别的收款员刚收了同一张——照实说「已被收款」与每张此刻的余额，不说「请重新输入」
            note = "\n".join([_("Already collected. Current balance:")]
                             + [f"{docnum} {money(value)}" for docnum, value in available.items()])
        else:
            note = _explain(contracts.CollectionError(code, detail))
        if card.get("problem") == code:  # 同一个原因只说一遍
            if code == contracts.VOUCHER_MISSING:
                note = ""  # 缺凭证由卡片接着要照片（步骤跟着走），不另说
            else:
                card = {**card, "problem": ""}
        return _show_card(line_user_id, payload_of(line_user_id), card, reply_token, note=note)
    if payload_of(line_user_id).get("name") == name:
        _clear(line_user_id)
    _await_result(line_user_id, name, reply_token)


def _retry_tap(line_user_id, name, reply_token):
    """失败那条上的【重试】：原来这一笔再写一次（`service.retry`），等结果同放行。已经不是失败的（点了两下、网页上先点了、撤回了）回此刻
    的状态；别的收款已收了同一张等再写不了的，按放行的说法回原因（`_guarded`）。"""
    frappe.db.commit()  # 之前只读过；重来时整笔回滚不带别的
    service = _service()
    before = service.status(name)
    if not before.get("resendable"):
        return _show_result(name, reply_token, line_user_id)
    if service.retry_retried(name, busy_result=True).get("status") == service.BUSY:
        return _text(reply_token, _("Please try again later"))
    _untold(name, before)
    _await_result(line_user_id, name, reply_token)


def _await_result(line_user_id, name, reply_token):
    """放行、重试之后等结果。"""
    _pending_on(name)
    # 先三个点，收款回执落库时（:func:`notify`）回结果；等不到回「录入中」+【查看结果】【撤回】（用户 11-22）
    view = _service().status(name)
    if _settled(view):  # 放行时就有了结论（没有账套等）：当场回
        claim(name, view)
        return _send(reply_token, _result_messages(view))
    fallback = _result_messages(view)
    if not line_receipt.start(_receipt_key(name), line_user_id, reply_token, fallback,
                              resume="pearnly_erp_portal.integrations.line_collection.resume_release",
                              owed="pearnly_erp_portal.integrations.line_collection.owed_release",
                              args={"name": name, "line_user_id": line_user_id}):
        return _send(reply_token, fallback)
    line_receipt.recheck(_receipt_key(name), lambda: resume_release(name, line_user_id))


def _withdraw_tap(line_user_id, params, reply_token):
    """【撤回】只认当前卡（会话里的确认号），或这一笔「录入中」那条上的撤回号；别的旧卡回「已过期」，不动正在录的。"""
    name, nonce = params.get("n") or "", params.get("k") or ""
    if params.get("p"):
        if not nonce or nonce != _pending_of(name):
            return None if _used(nonce) else _text(reply_token, _(EXPIRED))
        _store().set(_store().make_key(_USED_KEY + nonce), "1", ex=USED_SECONDS)
        _pending_off(name)
        return _withdraw_reply(name, line_user_id, reply_token, _service().withdraw(name))
    claimed = _consume(line_user_id, nonce, name)
    if claimed is None:
        return _stale_card(line_user_id, nonce, name, reply_token)
    view = _service().withdraw(name)
    _clear(line_user_id)
    _withdraw_reply(name, line_user_id, reply_token, view)


def _withdraw_reply(name, line_user_id, reply_token, view):
    """撤回的回话：当场撤成的回「已撤回」；电脑正在写、记了「撤回中」的（12-03 NLT #8）先三个点，这一轮回执落库（`notify`）就用同一张
    令牌回结论——「已撤回」或写成了的「成功 · RE 号」；等不到回「撤回中」，之后有了结论推送一次（:func:`owed_withdraw`，12-04 真机：
    只回过「撤回中」，之后一直没有下文）。"""
    if not view.get("withdrawing") or not line_user_id:
        return _text(reply_token, _status_text(view))
    if not line_receipt.start(_receipt_key(name), line_user_id, reply_token, [{"type": "text", "text": _status_text(view)}],
                              resume="pearnly_erp_portal.integrations.line_collection.resume_withdraw",
                              owed="pearnly_erp_portal.integrations.line_collection.owed_withdraw",
                              args={"name": name, "line_user_id": line_user_id}):
        return _text(reply_token, _status_text(view))
    line_receipt.recheck(_receipt_key(name), lambda: resume_withdraw(name, line_user_id))


def resume_withdraw(name, line_user_id):
    """（`line_receipt` 的短任务）撤回中的这一轮有了结论：回「已撤回」或「成功 · RE 号」（记作告诉过）；还没有回 None 接着等。"""
    view = _read(name)
    if view["status"] not in FINAL:
        return None
    claim(name, view)
    return _result_messages(view)


def owed_withdraw(name, line_user_id):
    """（`line_receipt.resume_owed` 的短任务）回过「撤回中」之后有了结论：推送一次（已撤回 / 写成了 / 失败；本人在等撤回的下文，
    这种撤回很少）；还没结论回 None。"""
    view = _read(name)
    if view["status"] not in FINAL:
        return None
    claim(name, view)
    messages = _result_messages(view)
    # 失败推送一次（登记的例外，12-18 用户定）；已撤回 / 写成不推，进本人的待取箱，下次在 LINE 里有动作时告诉
    return messages if view["status"] == contracts.FAILED else {"hold": messages}


def _pending_on(name):
    store = _store()
    store.set(store.make_key(_PENDING_KEY + name), secrets.token_urlsafe(9), ex=7 * 86400)


def _pending_of(name) -> str:
    store = _store()
    found = store.get(store.make_key(_PENDING_KEY + name)) if name else None
    return found.decode() if isinstance(found, bytes) else str(found or "")


def _pending_off(name):
    store = _store()
    store.delete(store.make_key(_PENDING_KEY + name))


def _status_text(view) -> str:
    """一笔此刻的状态（状态词同网页「收款」页，`contracts.status_word`，用户 11-22）：成功 · RE 号、失败 · 原因，其余「记录号 · 状态」。"""
    status = view.get("status") or ""
    if status == contracts.WRITTEN:
        return f"{_(contracts.status_word(status))} · {view.get('docnum') or ''}"
    if contracts.result_unknown(status, view.get("reason")):
        # 结果不明（写没写进去不知道）：不说失败，原因是先去账本核对那句（同网页「收款」页，主会话 11-25）
        from pearnly_erp_portal.collection import texts

        return f"{_(contracts.RESULT_UNKNOWN)} · {texts.reason(view.get('reason'))}"
    if status == contracts.FAILED:
        return _failed_text(view)
    return f"{view.get('name') or ''} · {_(contracts.status_word(status, withdrawing=view.get('withdrawing')))}"


def _failed_text(view) -> str:
    from pearnly_core.cc_desktop.wire import ack_rules

    reason = str(view.get("reason") or "")
    mrerp = view.get("ledger") == "mrerp"
    if reason == "express.account_set_missing" and view.get("company"):
        from pearnly_erp_portal.collection import texts

        if mrerp:
            from pearnly_erp_portal.collection import mrerp as ledger

            return _not_written(view, ledger.no_book_text(view["company"], view.get("doc_date")))
        return _not_written(view, texts.no_book(view["company"], view.get("doc_date")))
    if ack_rules.error_code(reason) in BALANCE_CODES and view.get("balances"):
        lines = [_("Already collected. Current balance:")]
        lines += [f"{docnum} {money(value)}" for docnum, value in (view.get("balances") or {}).items()]
        return _not_written(view, "\n".join(lines))
    from pearnly_erp_portal.collection import texts

    return _not_written(view, texts.reason(reason) or view.get("status"))


def _not_written(view, why) -> str:
    """没写成的那句：状态词「失败 · 原因」（Express、MR.ERP 同一句，用户 11-22）。"""
    return f"{_(contracts.status_word(contracts.FAILED))} · {why}"


def _result_messages(view) -> list:
    status = view.get("status")
    head = f"{view.get('customer_name') or ''} · {money(view.get('total'))}"
    if status in (contracts.WRITTEN, contracts.FAILED, contracts.WITHDRAWN):
        # 失败、确定没写进去的：给【重试】，原来这一笔再写一次、不用重填（12-26）
        again = {"quickReply": {"items": [_button(_("Retry"), _data("rt", n=view["name"]))]}} if view.get("resendable") else {}
        return [{"type": "text", "text": _status_text(view) + "\n" + head, **again}]
    # 还没写成：录入中（同网页的状态词）；没被电脑领走前可撤回。这本账套此刻在等 Express 关闭就带上现成那句（只在这条回复里，
    # 不另推送；当天第一笔放行时电脑还没去试，不知道）
    waiting = view.get("status") == contracts.QUEUED and _service().express_waiting(view["name"])
    word = _(contracts.status_word(view.get("status"), withdrawing=view.get("withdrawing")))  # 录入中 / 撤回中
    lines = [word, *([_("express.error.ACCOUNT_BUSY_LOCKED")] if waiting else []), head]
    items = [_button(_("View result"), _data("res", n=view["name"]))]
    token = _pending_of(view["name"])
    if token and view.get("status") in contracts.WITHDRAWABLE and not view.get("withdrawing") and not (
            view.get("ledger") == "mrerp" and view.get("status") == contracts.WRITING):  # MR.ERP 写入中撤不了（`mrerp.withdraw`）
        items.append(_button(_("Withdraw"), _data("wd", n=view["name"], p=1, k=token)))
    return [{"type": "text", "text": "\n".join(lines), "quickReply": {"items": items}}]


FINAL = (contracts.WRITTEN, contracts.FAILED, contracts.WITHDRAWN)


def _state():
    from pearnly_core.execution import state as pearnly_state

    return pearnly_state.store()


def _receipt_key(name) -> str:
    return f"erp:col:{name}"


def _told_key(name, view) -> str:
    key = f"{_TOLD_KEY}{name}:{view.get('status')}:{view.get('docnum') or ''}:{view.get('job') or ''}"
    if view.get("returned"):
        key += f":v{view.get('version')}"  # 退回草稿每次版本不同：第二次被拒照样还回
    return _state().make_key(key)


def claim(name, view) -> bool:
    """同一个结果只告诉一次（后台等结果的回复与回执后的推送谁先到谁发）。"""
    return bool(_state().set(_told_key(name, view), "1", nx=True, ex=7 * 86400))


def _untold(name, view):
    """重试过的：上一次的失败不算告诉过这一次的，再失败照样告诉。"""
    _state().delete(_told_key(name, view))


def _read(name) -> dict:
    frappe.db.commit()  # 结束本事务，读到回执刚提交的状态
    return _service().status(name)


def resume_release(name, line_user_id):
    """（`line_receipt` 的短任务，按收款员的身份与语言）收款回执到了：有结论就回结果（写前被拒的原卡带原因还回），记作告诉过；
    还没写成回 None 接着等。"""
    view = _read(name)
    if not _settled(view):
        return None
    claim(name, view)
    if view.get("returned"):
        with _captured() as messages:
            _return_card(line_user_id, view)
        return messages
    return _result_messages(view)


def owed_release(name, line_user_id):
    """（`line_receipt.resume_owed` 的短任务，按收款员的身份与语言）回过兜底「录入中」之后有了结论：失败、结果不明、写前被拒退回草稿
    的回要推送的消息（记作告诉过）；写成、撤回的回 ``[]``（不推，下次进「收款」或点【查看结果】时告诉）；还没结论回 None。
    已经用别的方式告诉过（点了【查看结果】、进入时列了）的那几处都销了欠条，不会走到这里。"""
    view = _read(name)
    if not _settled(view):
        return None
    if not (view.get("returned") or view["status"] == contracts.FAILED):
        return []
    claim(name, view)  # 记作告诉过（进「收款」不再列）；欠条还在就说明还没用别的方式告诉过（那几处都销欠条）
    if view.get("returned"):
        with _captured() as messages:
            _return_card(line_user_id, view)
        return messages
    return _result_messages(view)


def _settled(view) -> bool:
    """有了结论：写成 / 失败 / 撤回，或写前被电脑拒、退回了草稿（:func:`_return_card`）。"""
    return view["status"] in FINAL or bool(view.get("returned"))


def _return_card(line_user_id, view, reply_token=""):
    """写前被电脑拒（一行没写）：原卡带原因还回（卡片有效期规则 A9）——新确认号、旧卡失效，同普通出卡（`_show_card`）。
    这个人正在 LINE 里录另一笔（会话停在别的步骤）：不打断，只说原因；这笔草稿在网页「收款」页、CC 对话里照样能改了再放行。"""
    name = view["name"]
    note = _failed_text(view)
    _pending_off(name)  # 「录入中」上的撤回号作废：这笔回到了草稿，撤回走新卡
    current = payload_of(line_user_id)
    previous = getattr(frappe.local, "pearnly_collection_to", "")
    frappe.local.pearnly_collection_to = line_user_id
    try:
        if current.get("step") and current.get("name") != name:
            return _send(reply_token, [{"type": "text", "text": note}])
        _show_card(line_user_id, {**current, "company": view["company"], "customer": view["customer"]},
                   _service().card(name), reply_token, note=note)
    finally:
        frappe.local.pearnly_collection_to = previous


def notify(name):
    """（回执提交之后的短任务，`collection.push._tell`）LINE 录的这笔有人在等结果（放行后三个点还在）：按收款员的身份与语言回结果
    （:func:`resume_release`，`line_receipt.resume`）。已回过兜底「录入中」的：失败、结果不明、退回草稿**推送**一次（:func:`owed_release`，
    12-03 NLT #6：收款员只看到「录入中」以为已入账）；写成的不推，点【查看结果】或下次进「收款」时用回复告诉（:func:`_show_result`、
    :func:`_told_first`）。"""
    key = _receipt_key(name)
    if line_receipt.pending(key):
        line_receipt.resume(key)
    else:
        line_receipt.resume_owed(key)


def _show_result(name, reply_token, line_user_id=""):
    """「录入中」上的【查看结果】：用回复给此刻的状态 / RE 号（写前被拒的原卡带原因还回）；已了结的记作告诉过。"""
    view = _service().status(name)
    if view["status"] in FINAL or view.get("returned"):
        claim(name, view)
        line_receipt.drop_owed(_receipt_key(name))  # 这次回复告诉了：不再推送
    if view.get("returned") and line_user_id:
        return _return_card(line_user_id, view, reply_token)
    _send(reply_token, _result_messages(view))


UNSEEN_DAYS = 7
UNSEEN_MAX = 10


def _unseen(user) -> list:
    """这位收款员 LINE 录的、放行后 :data:`UNSEEN_DAYS` 天内写成 / 失败、还没告诉过的几笔（新的在前），告诉一次就记下。"""
    since = frappe.utils.add_days(frappe.utils.now_datetime(), -UNSEEN_DAYS)
    names = frappe.get_all(DOCTYPE, filters={"collector": user, "source": "line",
                                             "status": ["in", [contracts.WRITTEN, contracts.FAILED]],
                                             "confirmed_at": [">", since]},
                           pluck="name", order_by="confirmed_at desc", limit_page_length=UNSEEN_MAX)
    out = []
    for name in names:
        view = _service().status(name)
        if view["status"] in (contracts.WRITTEN, contracts.FAILED) and claim(name, view):
            line_receipt.drop_owed(_receipt_key(name))  # loop-query: 最多 UNSEEN_MAX 笔；这次回复告诉了，不再推送
            out.append(_status_text(view) + "\n" + f"{view.get('customer_name') or ''} · {money(view.get('total'))}")  # loop-query: 最多 UNSEEN_MAX 笔
    return [{"type": "text", "text": "\n\n".join(out)[:4900]}] if out else []


@contextlib.contextmanager
def _told_first(user):
    """进「收款」：上次之后写成 / 失败、还没告诉过的放进这次回复的最前面（不另推送）。"""
    frappe.local.pearnly_collection_prefix = _unseen(user)
    try:
        yield
    finally:
        frappe.local.pearnly_collection_prefix = []


# 按钮的步名 → 会话停在的那一步（勾发票的每一下都停在「发票」这一步）
_STEP_OF = {"inv": "invoices"}

_ANSWERS = {
    "company": _pick_company,
    "book": _answer_book,
    "menu": _answer_menu,
    "day": _answer_day,
    "pick": _answer_pick,
    "customer": _answer_customer,
    "inv": _answer_invoice,
    "invoices": _answer_invoices_done,
    "method": _answer_method,
    "amount": _answer_amount,
    "more": _answer_more,
    "split": _answer_split,
    "each": _answer_each,
}
