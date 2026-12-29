"""LINE 里录单前的几步选择（用户 2026-09-25 定稿，见 docs/work/2026-09-25-erp-line-intake.md）。

点菜单「ซื้อ / ขาย」（或手打 1 / 2 / ซื้อ / ขาย）之后，先问「上传识别 / 手动录入」：手动录入
直接在 LINE 里打开网页端原生的空白新建页（快捷回复的链接按钮，不再多发消息）；上传识别则依次用
**LINE 原生快捷回复按钮**问：公司 →（这家今天同期挂了几本账套、这个会计年度没选过时）账套 → 供应商（采购）/ 客户（销售）→
已付 / 未付 →（已付）付款方式 →
提示上传 PDF 或图片。每一步末尾都有「取消」。每一行对哪件物料、入不入库、放哪个仓，识别完按行预选、只追问定不了的
（`line_items`，11-06 按行选物料与库存；以前在这里整批问「服务 / 库存商品」和仓库）。

公司、供应商 / 客户、仓库可能远多于一屏（快捷回复最多 13 个按钮，按账套自动建公司后一个租户几十家）：放得下就照旧列按钮；
放不下就请用户打名称（模糊匹配）或编号（税号、公司编号、Express 编码，必须准确命中），从匹配结果里点序号（用户 10-24：
「先让用户输入名称，然后系统模糊匹配，列出相匹配，或者输入编号必须命中」，同 Cowork 选账套 `connections/account_search`）。
供应商 / 客户本来就列不全：除了按票面、一般供应商 / 散客和最近用过的几个，随时可以打字找。

选择存在本人的 LINE 会话里（30 分钟），上传的每一张都按这组选择识别、各出一张预览卡。
这里只管问与记；识别、预览卡、入账在 `intake`。权限全部按绑定的这个账号在服务端判。
"""
import re
import secrets
from urllib.parse import parse_qs, urlencode

import frappe
from frappe import _
from frappe.utils import nowdate

from pearnly_core import line, line_session
from pearnly_core.desk import text_search
from pearnly_core.line_ui import held_files, pick
from pearnly_core.line_ui.labels import choice_labels, typed_number, zero_led

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.express import walk_in
from pearnly_erp_portal.masters import access as master_access
from pearnly_erp_portal.masters import company_search, labels as master_labels, search_rules
from pearnly_erp_portal.integrations import line_out

STATE = "erp_intake"
TTL_MINUTES = 30
FROM_DOCUMENT = "@doc"
# 兜底对方（用户 2026-09-25）：销售「散客」、采购「一般供应商」—— 不用票面上的对方信息。
FALLBACK = "@any"
FALLBACK_LABELS = {"purchase": "General supplier", "sales": "Walk-in customer"}
DIRECTIONS = ("purchase", "sales")
# 方向在 LINE 里的叫法（泰文照旧菜单「ซื้อ / ขาย」，其他语言跟手机语言翻译）。
DIRECTION_LABELS = {"purchase": "Buy", "sales": "Sell"}
# 一次最多列几个选项（唯一定义在共用件 ``line_ui.pick``：快捷回复 13 个按钮，留一个给「取消」）。
MAX_CHOICES = pick.LIMIT
PURCHASE_METHODS = ("cash", "transfer", "promptpay", "bank", "cheque", "other")
SALES_METHODS = ("cash", "transfer", "promptpay", "other")


def printed_payment(direction, result) -> dict:
    """票面写明的付款（识别结果的 ``printed_payment``，12-22）→ 单据的 ``is_paid`` / ``payment_method``；票面没写明回空（各入口照原来的
    默认与记住的）。"""
    from pearnly_core.tax_documents import payment_terms

    code = str((result or {}).get("printed_payment") or "")
    if not code:
        return {}
    if code == payment_terms.CREDIT:
        return {"is_paid": 0}
    return {"is_paid": 1, "payment_method": payment_terms.method(code, PURCHASE_METHODS if direction == "purchase" else SALES_METHODS)}
METHOD_LABELS = {"cash": "Cash", "transfer": "Transfer", "promptpay": "PromptPay",
                 "bank": "Bank", "cheque": "Cheque", "other": "Other"}
# 手打也能选方向。用户手打的词不翻译；日文同按钮上的字（仕入 / 売上，11-08）。
# 「1 / 2」（旧线上与菜单等价）12-01 起归卡片编号（`line_chat_menu.chosen`：编号 = 富菜单格子位置，1 采购、2 销售不变）。
DIRECTION_WORDS = {"ซื้อ": "purchase", "purchase": "purchase", "buy": "purchase", "仕入": "purchase",
                   "ขาย": "sales", "sales": "sales", "sell": "sales", "売上": "sales"}
# LINE 按钮最多 20 字：几家都叫「บริษัท …」时截断后只剩「2. บริษัท เดโม่ เทร」，分不清（录制问题 #26）。
# 提问里列出带编号的全名；按钮上去掉这些通用的公司类型词，留下能区分的那段。
_GENERIC_NAME_WORDS = re.compile("|".join(re.escape(word) for word in sorted((
    "ห้างหุ้นส่วนจำกัด", "ห้างหุ้นส่วนสามัญ", "บริษัท", "จำกัด", "(มหาชน)", "มหาชน", "หจก.", "บจก.", "บมจ.",
    "Company Limited", "Co., Ltd.", "Co.,Ltd.", "Co., Ltd", "Limited", "Ltd."), key=len, reverse=True)), re.IGNORECASE)


# ── 会话 ────────────────────────────────────────────────────────────────────


def choices(line_user_id) -> dict:
    session = line_session.get_session(line_user_id) or {}
    return dict(session.get("payload") or {}) if session.get("state") == STATE else {}


def _save(line_user_id, payload):
    line_session.set_session(line_user_id, STATE, payload, ttl_minutes=TTL_MINUTES)


def keep(line_user_id, payload):
    """又发了一张：选择原样保留，30 分钟重新计时。"""
    _save(line_user_id, payload)


def _questions(line_user_id) -> dict:
    """会话里识别后还在问 / 排着的票（`line_questions.KEPT`）：重选、取消上传前的选择时留着，问完照样出卡（11-19 问完才出卡）。"""
    from pearnly_erp_portal.integrations import line_questions

    previous = choices(line_user_id)
    return {key: previous[key] for key in line_questions.KEPT if previous.get(key)}


def cancel(line_user_id, reply_token):
    """清掉上传前的选择（含先发的、还没识别的文件）；识别后在问的题留着。"""
    kept = _questions(line_user_id)
    if kept:
        _save(line_user_id, kept)
    else:
        line_session.clear_session(line_user_id)
    _text(reply_token, _("Cancelled"))


# ── 消息 ────────────────────────────────────────────────────────────────────


def _button(label, data):
    label = str(label)[:20]
    return {"type": "action", "action": {"type": "postback", "label": label, "data": data,
                                         "displayText": label}}


def _ask(reply_token, text, items, payload):
    """问一步。选项按钮带的是值本身；【取消】没有值，带这一次提问的号（:func:`_turn`），旧那条上的不清正在选的（D-42，12-23）。"""
    items = items[:MAX_CHOICES] + [_button(_("Cancel"), urlencode({"a": "erp", "s": "cancel", "t": payload.get("turn") or ""}))]
    line_out.reply(reply_token, [{"type": "text", "text": text, "quickReply": {"items": items}}])


def _turn(payload):
    payload["turn"] = secrets.token_hex(4)


def _text(reply_token, text):
    line_out.reply(reply_token, [{"type": "text", "text": text}])


def menu(user, reply_token, title=None):
    """回这个账号的菜单卡（`line_chat_menu.card`：项同富菜单、按权限）；一项都没有回「此账号不能发送单据」。``title`` 换掉卡片标题那句：
    还没选类型就发文件、点了方向已失效的旧按钮时是「请先选择类型」（用户 11-25 批；12-01 起同「เมนู」一样回卡片，不再是文字 + 快捷回复）。"""
    from pearnly_erp_portal.integrations import line_chat_menu

    card = line_chat_menu.card(user, title=title)
    line_out.reply(reply_token, [card or {"type": "text", "text": _("This account cannot send documents")}])


def not_ready(line_user_id, user, payload, reply_token, message=None):
    """选择没做完就发了文件：还没选类型 → 标题为「请先选择类型」的菜单卡（:func:`menu`）；已选了方向、后面的题没答完 → 把当前那一题
    连按钮重新问一遍（:func:`_next`，同点按钮那一步），不回别的话（用户 11-25 批）。
    这条文件留在会话里（共用 `line_ui.held_files`，12-14 走查 O1）：选完走到上传那一步直接按这组选择识别，不再请用户重发；
    发了文件就是要上传识别，「上传识别 / 手动录入」那一问不再问。"""
    direction = payload.get("direction")
    if direction in DIRECTIONS and guard.has(direction + ".write", user=user):  # 选过的方向此刻已没权限：同没选类型，按权限出卡
        payload = _hold(line_user_id, payload, message)
        if held_files.has(payload):
            payload["entry"] = "upload"
        # overwrite-ok: 读出的就是刚在锁里写好的这份（held_files.hold），LINE 事件按人串行（line_lane）
        return _next(line_user_id, user, payload, reply_token)
    if not any(guard.has(name + ".write", user=user) for name in (*DIRECTIONS, "collection")):
        return _text(reply_token, _("This account cannot send documents"))  # 只有盘点等：没有可选的类型，不出「请先选择类型」
    if any(guard.has(name + ".write", user=user) for name in DIRECTIONS):
        _hold(line_user_id, payload, message)  # 只有收款的账号不留：收款有自己的会话，留了也用不上
    return menu(user, reply_token, _("Choose a type first"))


def _hold(line_user_id, payload, message):
    """把这条文件记进本人的上传会话，回记好后的选择；会话正归别的流程（如收款）时不留、原样回。"""
    held = held_files.hold(line_user_id, STATE, TTL_MINUTES, message) if message else None
    return held if held is not None else payload


def _receive_held(line_user_id, user, payload, reply_token) -> bool:
    """走到上传那一步时把会话里留着的文件逐张交识别（同刚收到时的 `intake.receive_line`）；没有留着的 → False。"""
    held = held_files.take(payload)
    if not held:
        return False
    from pearnly_erp_portal.integrations import intake

    _save(line_user_id, payload)
    for message in held:
        intake.receive_line(line_user_id, user, payload, message, reply_token)  # loop-query: 留着的最多 20 张（held_files.LIMIT），每张同刚收到时一样排一次
    return True


# ── 各步 ────────────────────────────────────────────────────────────────────


def start(line_user_id, user, direction, reply_token):
    if direction not in DIRECTIONS or not guard.has(direction + ".write", user=user):
        return _text(reply_token, _("This account cannot send documents"))
    from pearnly_erp_portal.masters import company

    previous = choices(line_user_id)
    payload = held_files.carry(previous, {"direction": direction, **_questions(line_user_id)})
    if held_files.has(payload):
        payload["entry"] = "upload"  # 先发了文件：就是上传识别，不问「上传识别 / 手动录入」（O1）
    allowed = company.allowed_companies(user)
    if not allowed:
        return _text(reply_token, _("No company is available for this account"))
    if len(allowed) == 1:
        payload["company"] = allowed[0]
    _next(line_user_id, user, payload, reply_token)


def answer(line_user_id, user, data, reply_token):
    """快捷回复按钮点回来的一步。只接受「当前正在问的那一步」，旧按钮点了不生效。"""
    params = {key: values[0] for key, values in parse_qs(data).items()}
    step, value = params.get("s"), params.get("v", "")
    payload = choices(line_user_id)
    if step == "cancel":
        if payload.get("turn") and params.get("t") == payload["turn"]:
            return cancel(line_user_id, reply_token)
        _text(reply_token, _("This option is no longer current"))
        if choosing(payload) and guard.has(payload["direction"] + ".write", user=user):
            _next(line_user_id, user, payload, reply_token)  # 当前这一步再问一次（这版上线时正选到一半的，存着的也没有号）
        return None
    if not payload.get("direction"):
        return menu(user, reply_token, _("Choose a type first"))  # 方向已失效（会话过期）的旧按钮：同没选类型
    if step != _pending(payload):
        return _text(reply_token, _("This option is no longer current"))
    options = {key for key, _label in _options(step, payload, user)}
    offered = set((payload.get("offered") or {}).get(step) or [])  # 打字找出来点的
    if value not in options and value not in offered:
        if step == "party":  # 现金客户那几项会变（别人刚定了、账套资料变了）：照此刻的选项再问一次，不留人在没有按钮的地方
            payload.pop("offered", None)  # 上次打字找出来的那份名单不再算序号
            return _next(line_user_id, user, payload, reply_token, note=_("This option is no longer current"))
        return _text(reply_token, _("This option is no longer current"))
    typed = (payload.pop("offered", None) or {}).get("typed") if value in offered else ""
    if step == "entry":
        payload["entry"] = value
    elif step == "paid":
        payload["is_paid"] = int(value == "1")
        if not payload["is_paid"]:
            payload["payment_method"] = ""
    elif step == "method":
        payload["payment_method"] = value
    else:
        _take(payload, step, value, user)
        if step == "company" and typed:
            _named_book(payload, typed, user)  # 打账套名找出几家、再点了其中一家（真机 12-18 第 5 步）
    # 点按钮选的公司：按钮上已有公司名，第一行不重写；只有同期几本时写「公司名 · 那本」，看得出写进哪本（12-19）
    note = company_line(value, payload.get("book") or "") if step == "company" and _several_books(value) else ""
    _next(line_user_id, user, payload, reply_token, note=note)


def _take(payload, step, value, user):
    """选上公司 / 账套 / 供应商 / 客户（按钮、打序号、打编号命中同一处）。账套选了记进「公司 × 会计年度」那份记忆（`express.book_choice`），
    识别后按票面日期挑到这个年度时直接用这本、不再问。"""
    if step == "book":
        from pearnly_erp_portal.express import book_choice

        if not guard.has(payload["direction"] + ".write", user=user):
            frappe.throw(_("This account cannot send documents"))
        book_choice.choose(payload["company"], value, nowdate())
        payload["book"] = value
        return
    if step == "party" and value.startswith(walk_in.PREFIX):
        # 这时还没有票：先记点的是哪一个，识别完按票实际写进的那本账套落成客户档（`walk_in.settle_intake`）
        payload["party_label"] = next((label for key, label in _fixed_parties(payload) if key == value), "")
    payload[step] = value


def _today_book(payload):
    """上传前还没有票面日期：按今天该写的那本（同 :func:`_prepare_books`）。"""
    from pearnly_erp_portal.express import book_match

    return book_match.book_for(payload["company"], nowdate())


def _fixed_parties(payload) -> list:
    """「选择客户 / 供应商」最前面固定的几项：按票面、散客 / 一般供应商。账套里有几个现金客户、还没定记哪个的，直接列那几个
    （`express.walk_in`，用户 12-28：选了散客不再问一次）。"""
    label = _(FALLBACK_LABELS[payload["direction"]])
    cash = walk_in.options(payload["company"], _today_book(payload), label) if payload["direction"] == "sales" else []
    return [(FROM_DOCUMENT, _("From the document")),
            *([(row["code"], f"{row['ref']} {row['name']}".strip()) for row in cash] or [(FALLBACK, label)])]


def _prepare_books(payload):
    """选好公司后看这家今天要不要先问账套（`express.book_choice.question`）：要问就把可选的几本记进会话（之后按会话里的问）；
    不用问什么都不记（一本、没有、已选过、没接账本）。"""
    if not payload.get("company") or payload.get("books"):
        return
    from pearnly_erp_portal.express import book_choice

    asked = book_choice.question(payload["company"], nowdate())
    if asked:
        payload["books"] = {row["code"]: row["name"] for row in asked["options"]}
        payload["book_short"] = {row["code"]: row.get("short") or row["name"] for row in asked["options"]}


def _pending(payload):
    """还差哪一步。"""
    if payload.get("entry") != "upload":
        return "entry"
    if not payload.get("company"):
        return "company"
    if payload.get("books") and not payload.get("book"):
        return "book"
    if "party" not in payload:
        return "party"
    if "is_paid" not in payload:
        return "paid"
    if payload["is_paid"] and not payload.get("payment_method"):
        return "method"
    return "upload"


def choosing(payload) -> bool:
    """上传前的选择开了头、还没选完（停在某一步按钮题上）。"""
    return bool(payload.get("direction")) and not ready(payload)


def ask_again(line_user_id, user):
    """停在上传前某一步时，这一步连按钮再问一遍的消息（不写会话、不发送），由调用方放进同一次回复；没停在这几步、方向已没权限 → []。
    打「เมนู」、认不出的话回菜单卡后接着带上（真机 12-01：识别后的题有 `line_out` 重带，这几步原来没有）。"""
    payload = choices(line_user_id)
    if not choosing(payload) or not guard.has(payload["direction"] + ".write", user=user):
        return []
    with line_out.collecting() as messages:
        # overwrite-ok: save=False，只重问不写会话（读出的会话只用来出题）
        _next(line_user_id, user, payload, "", save=False)
    return messages


def _next(line_user_id, user, payload, reply_token, note="", save=True):
    """问下一步；``note``（打字找没找到时的那句）放在问题前面，按钮照这一步原来的给。``save=False``：只重问，不写会话。"""
    _prepare_books(payload)
    step = _pending(payload)
    if save and step == "upload":
        payload.pop("turn", None)  # 选完了：前面几步上的【取消】都已失效
    if save and step == "upload" and _receive_held(line_user_id, user, payload, reply_token):
        return  # 先发的文件已按这组选择交识别：不再请用户上传（O1）
    if save:
        if step != "upload":
            _turn(payload)
        _save(line_user_id, payload)
    if step == "upload":
        # 上传前的拍摄提示（用户 2026-09-26）：侧着的照片会读错商品名，不另花识别费去转正。
        return _text(reply_token, summary(payload) + "\n" + _("Please upload a PDF or image") + "\n"
                     + _("For the best reading, photograph the document upright and straight, with the text the right way up and the whole page in frame."))
    options = _options(step, payload, user)
    if step in SEARCHED and not pick.listable(len(options)):
        return _ask_search(reply_token, step, payload, user, note=note)
    numbered = step in ("company", "book", "party")
    if step == "entry":
        # 手动录入是链接按钮：点了直接打开网页端原生空白新建页，不回 webhook、不多发消息。
        # 与卡片「编辑」、菜单「盘点」同一个入口：LINE 里未登录时用绑定的 LINE 免密登录。
        from pearnly_core.account import line_login

        root = "pearnly-purchase" if payload["direction"] == "purchase" else "pearnly-sales"
        manual = {"type": "action", "action": {"type": "uri", "label": str(_("Enter manually"))[:20],
                  "uri": line_login.entry_url(f"/desk/{root}/new?entry=manual")}}
        return _ask(reply_token, _QUESTIONS[step](payload),
                    [_button(label, urlencode({"a": "erp", "s": step, "v": key})) for key, label in options]
                    + [manual], payload)
    if step == "book":
        # 账套按钮只放序号（同 Cowork 账套步）：同名副本只差位置，20 字的按钮放不下，区分靠问句里的编号全名（真机 12-18）
        texts = [str(index) for index in range(1, len(options) + 1)]
    else:
        texts = choice_labels([short_name(label) for _key, label in options]) if numbered else [label for _key, label in options]
    items = [_button(text, urlencode({"a": "erp", "s": step, "v": key})) for text, (key, _label) in zip(texts, options)]
    question = pick.ask(_QUESTIONS[step](payload), "", [label for _key, label in options], note=note, listed=numbered)
    if step == "party" and _more_parties(payload, sum(not key.startswith("@") for key, _label in options)):
        question += "\n" + _SEARCH_PROMPTS["party"](payload)  # 列出的只是最近用过的几个：随时可以打字找
    _ask(reply_token, question, items, payload)


# ── 打字找（选项放不下一屏时）────────────────────────────────────────────────────

SEARCHED = ("company", "book", "party")
# LINE 选择的统一规则（用户 10-24，Cowork 同）：选项不超过 12 个直接列按钮、不出关键字提示；超过 12 个先请用户打名称关键字
# （提示里不提编号，整串编号照样认），再在当前公司里找：找到不超过 12 个列序号按钮，超过 12 个请多打几个字，没找到说没找到再问；
# 当前公司、上次用过的一开始就给按钮。按钮最多 12 个，另加「取消」。
MAX_RESULTS = MAX_CHOICES
# 第二行只列这一步实际能搜的字段（:func:`_searchable` + :func:`match`）：公司认名称、简称、编号、税号、账套目录名与键；账套认显示名、
# 账套键、目录名；对方先按 `link_search` 查名称、账本编码、税号、电话（`masters.search_rules`）；仓库认名称、编号、Express 仓库码
_SEARCH_PROMPTS = {
    "company": lambda p: _("Type the company name, tax ID or account set to find it"),
    "book": lambda p: _("Type the account set name or folder name to find it"),
    "party": lambda p: (_("Type the supplier name, code, tax ID or phone to find it") if p["direction"] == "purchase"
                        else _("Type the customer name, code, tax ID or phone to find it")),
    "warehouse": lambda p: _("Type the warehouse name or code to find it"),
}


def _ask_search(reply_token, step, payload, user, note=""):
    """请用户打名称里的关键字（用户 10-24：「先输入关键词再按匹配词列出内容」，提示里不要编号——谁知道编号；
    整串编号照样认，只是不要求）；当前公司（选公司时）给一个按钮直接点。"""
    text = pick.ask(_QUESTIONS[step](payload), _SEARCH_PROMPTS[step](payload), count=pick.LIMIT + 1, note=note)
    items = []
    if step == "company":
        from pearnly_erp_portal.masters import company

        try:
            current = company.active_company(user)
        except frappe.PermissionError:
            current = None
        if current:
            label = frappe.db.get_value("ERP Company", current, "company_name") or current
            items.append(_button(short_name(label), urlencode({"a": "erp", "s": step, "v": current})))
    _ask(reply_token, text, items, payload)


def _listed(step, payload, user) -> list:
    """这一步此刻列着序号的选项值：打字找出来的那份（``offered``），否则按钮题全部列出时的选项（放不下改成打字找时没有序号）。"""
    offered = (payload.get("offered") or {}).get(step)
    if offered:
        return list(offered)
    options = _options(step, payload, user)
    return [key for key, _label in options] if len(options) <= MAX_CHOICES else []


def search(line_user_id, user, text, reply_token) -> bool:
    """会话停在公司 / 供应商 / 客户 / 仓库这一步时收到的文字＝名称或编号：编号准确命中就直接选上；名称按模糊匹配列出，按序号点。
    不在这几步返回 False（交给菜单词等其余处理）。"""
    payload = choices(line_user_id)
    step = _pending(payload) if payload.get("direction") and payload.get("entry") == "upload" else ""
    if step not in SEARCHED or not str(text or "").strip():
        return False
    # 只有一两位数字才可能是序号，才去取此刻列着的选项；名称、税号、编号照旧直接找，不多查一次选项
    listed = _listed(step, payload, user) if typed_number(text, 99) is not None else []
    index = None if by_code(step, payload, user, text) else typed_number(text, len(listed))  # 列着序号时打数字＝点第几个（共用 `line_ui.labels.typed_number`）
    if index is not None:
        # 打序号＝点第几个按钮：同点按钮一样选上（`answer`），下一问的第一行是选中的那家
        named = {key: label for key, label in _options(step, payload, user)} if step == "party" else {}  # 选了现金客户，这几项就不再列
        _take(payload, step, listed[index], user)
        offered = payload.pop("offered", None) or {}
        if step == "company" and offered.get("typed") and listed[index] in (offered.get(step) or ()):
            _named_book(payload, offered["typed"], user)  # 打账套名找出几家、再打序号选了其中一家（真机 12-18 第 5 步）
        label = (offered.get("names") or {}).get(listed[index]) or named.get(listed[index]) or next(
            (label for key, label in _options(step, payload, user) if key == listed[index]), "")
        if not label and step == "company":
            label = frappe.db.get_value("ERP Company", listed[index], "company_name") or ""
        if step == "company":
            label = with_book(label, listed[index], payload.get("book") or "")  # 同期几本时带写进的那本
        _next(line_user_id, user, payload, reply_token, note=label)
        return True
    rows = _searchable(step, payload, user, str(text or "").strip())
    exact, found = match(rows, text)
    if not exact and certain(rows, text):
        exact = found[0][0]  # 只对上一项：直接选上，不列只有一项的单子（同收款 `line_collection`，用户 12-22）；下一问第一行写着是哪一项
    if exact:
        _take(payload, step, exact, user)
        payload.pop("offered", None)
        note = next((row[1] for row in rows if row[0] == exact), "")
        if step == "company":
            _named_book(payload, text, user)
            note = with_book(note, exact, payload.get("book") or "")  # 同期几本时带写进的那本
        # 打税号 / 编号直接命中：下一问的第一行是选中的那家（点按钮的有按钮字可看，打字的没有，11-15 真机）
        _next(line_user_id, user, payload, reply_token, note=note)
        return True
    if not found:
        # 没找到：照这一步原来的问法与按钮再问一次（供应商 / 客户那几个最近用过的按钮还在，验收 10-24）
        _next(line_user_id, user, payload, reply_token, note=_("No match for “{0}”").format(str(text).strip()[:40]))
        return True
    # 结果太多：先列前 12 个（`match` 已按名称相同 / 开头相同排在前）可点，末行再请多打几个字（同共用层
    # `write_precheck.line_ask`，NLT 12-03 #11）
    near = similar(rows, text)
    total, more, found = len(found), len(found) > MAX_RESULTS, found[:MAX_RESULTS]
    # 列出的名称也记下：打序号选上时下一问第一行写这家（12-03 拼车真机 #8：找出来的对方不在按钮选项里，首行是空的）
    payload["offered"] = {step: [key for key, _label in found], "names": {key: label for key, label in found},
                          "typed": str(text or "").strip()[:80]}  # 打的字（选公司时可能是账套名，选了那家后据此直接定账套）
    _turn(payload)
    _save(line_user_id, payload)
    text = pick.results(_("Found {0}. Tap the number to choose:").format(total),  # 抬头写找到的总数（拼车真机：对上 31 个写成 12）
                        [label for _key, label in found], more, _("Too many matches; type a few more letters to narrow it down"),
                        note=_(pick.SIMILAR) if near else "")
    texts = ([str(index) for index in range(1, len(found) + 1)] if step == "book"  # 账套只放序号（同上）
             else choice_labels([short_name(label) for _key, label in found]))
    items = [_button(label, urlencode({"a": "erp", "s": step, "v": key})) for label, (key, _label) in zip(texts, found)]
    _ask(reply_token, text, items, payload)
    return True


def _named_book(payload, text, user):
    """选公司时打的是这家同期几本里某一本的目录名 / 账套键：用户已经点名了这本，直接当选定记住，不再问（主会话 12-18）。
    这家已经记住了同期的另一本时也一样换成打的这本、照「问一次记住」换记忆（12-19 真机：记住 TEST 时打 TEST2 照写进了 TEST）；
    打的字同时命中几本、或一本都没命中，照旧不动。"""
    from pearnly_erp_portal.express import book_choice

    _prepare_books(payload)
    books, short, current = payload.get("books") or {}, payload.get("book_short") or {}, payload.get("book") or ""
    if not books and payload.get("company"):
        same = book_choice.same_period(payload["company"], nowdate()) or {}
        books = {row["code"]: row["name"] for row in same.get("options") or ()}
        short = {row["code"]: row["short"] for row in same.get("options") or ()}
        current = current or same.get("chosen") or ""
    wanted = str(text or "").strip().casefold()
    # 认这本的键、按钮短名、目录名（全名「名称 · 位置」里位置的最后一段；短名撞名时带了年度或换成全名，目录名照样认）
    hit = [code for code, label in books.items()
           if wanted and wanted in {code.casefold(), str(short.get(code) or "").casefold(),
                                    str(label).rsplit(" · ", 1)[-1].replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1].casefold()}]
    if len(hit) == 1 and hit[0] != current:
        _take(payload, "book", hit[0], user)


def _several_books(company) -> bool:
    from pearnly_erp_portal.express import book_choice

    return bool(company and book_choice.same_period(company, nowdate()))


def company_line(company, book="", day=None) -> str:
    """选完公司后写这家的那一行：公司名；这家这一天（``day``，缺省今天）同期挂不止一本时后面带这次写进的那本的短名（``book``
    给了用它，否则用记住的），看得出写进哪本（12-19）。同期只有一本、跨年几本照旧只写公司名。采购 / 销售上传前的几问、汇总行、
    识别后的预览卡（`line_cards`）同一个出处。"""
    name = frappe.db.get_value("ERP Company", company, "company_name") or company or ""
    return with_book(name, company, book, day)


def with_book(label, company, book="", day=None) -> str:
    """``label``（这家公司的显示名）后面按 :func:`company_line` 的规则带上写进的那本（同期只有一本原样回）。"""
    from pearnly_erp_portal.express import book_choice

    short = book_choice.short_of(company, str(day or nowdate())[:10], book) if company else ""
    return " · ".join(part for part in (label, short) if part)


def find(step, payload, user, text):
    """``(准确命中的那一项或 None, [(值, 名称)] 模糊匹配)``，规则见 :func:`match`。"""
    return match(_searchable(step, payload, user, str(text or "").strip()), text)


def by_code(step, payload, user, text) -> bool:
    """列着序号时打「01」：正好是一个供应商 / 客户 / 仓库的编码，按编码认、不当序号（`line_ui.labels.zero_led`）。"""
    return step in ("party", "warehouse") and bool(zero_led(text)) and bool(find(step, payload, user, zero_led(text))[0])


def similar_to(step, payload, user, text) -> bool:
    """:func:`find` 列出的是不是都靠容错字才对上（:func:`similar`）。"""
    return similar(_searchable(step, payload, user, str(text or "").strip()), text)


def match(rows, text):
    """LINE 里按打的字找一项（选公司、供应商 / 客户、仓库、账套；收款选公司同一份，`line_collection._type_company`）。

    ``rows`` 是 ``[(值, 名称, [编号…])]``，可带第 4 项 ``[其余可搜的值…]``（不当整串编号）。编号（税号、公司编号、账套目录名 / 账套键、
    Express 编码、仓库编码）整串相同（不分大小写；13 位数字按税号比）就是准确命中；否则按共用规则（`text_search`）列出，像的在前。
    只对上一项时能不能直接选上另由 :func:`certain` 判。"""
    wanted = str(text or "").strip()
    digits = re.sub(r"\D", "", wanted)
    exact = [(key, label) for key, label, codes, *_others in rows
             if any(code and (code.casefold() == wanted.casefold() or (len(digits) == 13 and code == digits)) for code in codes)]
    if len(exact) == 1:
        return exact[0][0], []
    if exact:
        return None, exact  # 同一税号几家（不同分店）：列出来点
    return None, [(row[0], row[1]) for row in text_search.pick(rows, wanted, _cells) if wanted]


def _cells(row) -> list:
    """一项里可搜的几个值（`text_search.found`）：名称在前。"""
    _key, label, codes, *others = row
    return [label, *codes, *(others[0] if others else ())]


def certain(rows, text) -> bool:
    """打的字只对上一项、且不靠容错字和去声调（`text_search.only`），也不是一两位数字（多半是打错的序号）：能替人直接选上。"""
    return pick.sure(text) and text_search.only(text_search.found(rows, text, _cells)) is not None


def similar(rows, text) -> bool:
    """列出来的都是名称相近、没有一项真对得上的（`text_search.similar`）。"""
    return text_search.similar(text_search.found(rows, text, _cells))


def company_rows(names):
    """``[(公司, 名称, [编号…])]``：这几家公司可按名称、简称、公司编号、税号、账套目录名与账套键找（采购 / 销售 / 收款选公司同一份）。
    同名几家（不同分店）名称后带分店号。"""
    from pearnly_core.cc_desktop import books

    rows = frappe.get_all("ERP Company", filters={"name": ["in", list(names) or [""]]},
                          fields=["name", "company_name", "short_name", "tax_id", "branch"])
    out = []
    for row, label in zip(rows, company_labels(rows)):
        codes, years = [row.name, row.short_name or "", row.tax_id or ""], []
        for item in books.for_company(row.tax_id, row.branch) if row.tax_id else []:  # loop-query: 本人可用的几家公司，打字找公司时一次
            path = str(item.get("path") or "").replace("/", "\\").rstrip("\\")
            codes += [path.rsplit("\\", 1)[-1], str(item.get("key") or "")]
            years += company_search.years(item.get("period_end"))
        # 分店号、年度只认模糊命中（同一个分店号、年度好几家都有，不当整串编号）；字段同全部公司搜索框（`masters.company_search`）
        out.append((row.name, label, [code for code in dict.fromkeys(codes) if code], [row.branch or "", *years]))
    return out


def company_labels(rows) -> list:
    """公司的列表名称，同名的几家补分店号（`masters.labels.company_labels`；按钮上的短名相同也算同名）。"""
    return master_labels.company_labels(rows, key=short_name)


def party_labels(rows, title="title") -> list:
    """供应商 / 客户的列表名称，同名的几条补税号 / 分店号 / 账本编码（`masters.labels.party_labels`；短名相同也算同名）。"""
    return master_labels.party_labels(rows, title, key=short_name)


def _searchable(step, payload, user, text):
    """``[(值, 名称, [编号…])]``：这一步能选的全部（供应商 / 客户按关键词先在库里筛一遍，主档几万条不全读）。"""
    if step == "company":
        from pearnly_erp_portal.masters import company

        return company_rows(company.allowed_companies(user))
    if step == "book":
        short = payload.get("book_short") or {}
        return [(code, label, [code, short.get(code) or ""]) for code, label in (payload.get("books") or {}).items()]
    if step == "warehouse":
        # 仓库按名称、手填编号、Express 仓库码、记录号都认（字段同全部仓库搜索框 `search_rules`）；一家公司的仓是有界小表
        columns = search_rules.fields(search_rules.WAREHOUSE)
        rows = frappe.get_all("ERP Warehouse", filters={"company": payload["company"], "is_active": 1},
                              fields=list(columns))
        return [(row.name, row.warehouse_name or row.name, [str(row.get(column) or "") for column in columns
                                                            if column != "warehouse_name"]) for row in rows]
    from pearnly_erp_portal.masters import link_search

    master = "ERP Supplier" if payload["direction"] == "purchase" else "ERP Customer"
    rows = link_search.rows(master, payload["company"], text, limit=200, filters={"is_active": 1})
    # 第 4 项：其余可搜的列（电话、简称、分店、联系人、邮箱……，`search_rules`）只用来认模糊命中，不当整串编号直接选上
    # （S3 12-14：库里按电话 / 简称找到的几条原来在 :func:`match` 里又被筛掉，只剩名称、编码、税号认得）
    others = [column for column in search_rules.fields(master) if column not in (search_rules.TITLES[master], "express_code", "tax_id")]
    return [(row.name, label, [row.express_code or "", row.tax_id or ""], [row.title, *(str(row.get(column) or "") for column in others)])
            for row, label in zip(rows, party_labels(rows))]


def short_name(label) -> str:
    """按钮上的名字：去掉通用的公司类型词（全名在提问里）；去完什么都不剩就用原名。"""
    text = " ".join(_GENERIC_NAME_WORDS.sub(" ", str(label)).split())
    return text or str(label)


_QUESTIONS = {
    "entry": lambda p: _("Upload a document or enter it manually?"),
    "company": lambda p: _("Choose the company"),
    "book": lambda p: _("Choose the account set"),
    "party": lambda p: _("Choose the supplier") if p["direction"] == "purchase" else _("Choose the customer"),
    "paid": lambda p: _("Paid or unpaid?"),
    "method": lambda p: _("Choose the payment method"),
}


def _options(step, payload, user):
    from pearnly_erp_portal.masters import company

    if step == "entry":
        return [("upload", _("Upload and recognise"))]
    if step == "company":
        allowed = company.allowed_companies(user)
        rows = frappe.get_all("ERP Company", filters={"name": ["in", allowed or [""]]},
                              fields=["name", "company_name", "tax_id", "branch"], order_by="is_default desc, company_name asc")
        return [(row.name, label) for row, label in zip(rows, company_labels(rows))]
    if step == "book":
        return list((payload.get("books") or {}).items())
    if step == "party":
        fixed = _fixed_parties(payload)
        return fixed + recent_parties(payload, MAX_CHOICES - len(fixed))
    if step == "paid":
        return [("1", _("Paid")), ("0", _("Unpaid"))]
    if step == "method":
        methods = PURCHASE_METHODS if payload["direction"] == "purchase" else SALES_METHODS
        return [(key, _(METHOD_LABELS[key])) for key in methods]
    return []


def _more_parties(payload, shown) -> bool:
    """这家公司能选的供应商 / 客户比按钮里列出的多（多了才提示打字找；不多就全在按钮里了）。"""
    master = "ERP Supplier" if payload["direction"] == "purchase" else "ERP Customer"
    scope, values = master_access.scope_sql(payload["company"])
    count = frappe.db.sql(f"""select count(*) from `tab{master}` where is_active = 1 and {scope}""", values)[0][0]
    return int(count or 0) > shown


def recent_parties(payload, limit):
    """这家公司最近用过的供应商 / 客户（按最近单据），不够再补启用的主档。"""
    if payload["direction"] == "purchase":
        doctype, field, master, title = "Purchase Document", "supplier", "ERP Supplier", "supplier_name"
    else:
        doctype, field, master, title = "ERP Sales Document", "customer", "ERP Customer", "customer_name"
    recent = frappe.db.sql(f"""select `{field}` from `tab{doctype}`
        where company=%s and status!='void' and ifnull(`{field}`, '')!=''
        group by `{field}` order by max(modified) desc limit %s""",
        (payload["company"], limit), pluck=True)
    company = payload["company"]
    row_of = lambda name: (frappe.db.get_value(master, name, ["is_active", master_access.OWNER], as_dict=True)  # noqa: E731
                           or frappe._dict())
    names = [name for name in recent
             if row_of(name).is_active and master_access.usable(row_of(name).get(master_access.OWNER), company)]
    if len(names) < limit:
        # 不够再补这家公司该用的启用主档（本公司 Express 的 + 本地档；别家公司的不列，主档按公司隔离）
        scope, values = master_access.scope_sql(company)
        names += frappe.db.sql(f"""select name from `tab{master}` where is_active = 1 and name not in %(names)s
            and {scope} order by modified desc limit %(limit)s""",
            {"names": tuple(names) or ("",), "limit": limit - len(names), **values}, pluck=True)
    found = {row.name: row for row in frappe.get_all(master, filters={"name": ["in", names or [""]]},
                                                      fields=["name", title, "tax_id", "branch_type", "branch_no", "express_code"])}
    rows = [found.get(name) or {"name": name} for name in names]
    return list(zip(names, party_labels(rows, title)))


def summary(payload) -> str:
    """一行说清楚这次按什么录：公司 · 供应商 · 已付（方式）。"""
    parts = [company_line(payload.get("company"), payload.get("book") or "") if payload.get("company") else ""]
    party = payload.get("party")
    if party == FALLBACK:
        parts.append(_(FALLBACK_LABELS[payload["direction"]]))
    elif str(party or "").startswith(walk_in.PREFIX):
        parts.append(payload.get("party_label") or _(FALLBACK_LABELS[payload["direction"]]))
    elif party and party != FROM_DOCUMENT:
        master = "ERP Supplier" if payload["direction"] == "purchase" else "ERP Customer"
        title = "supplier_name" if payload["direction"] == "purchase" else "customer_name"
        parts.append(frappe.db.get_value(master, party, title) or party)
    else:
        parts.append(_("From the document"))
    paid = _("Paid") if payload.get("is_paid") else _("Unpaid")
    if payload.get("is_paid") and payload.get("payment_method"):
        paid += f" ({_(METHOD_LABELS.get(payload['payment_method'], 'Other'))})"
    parts.append(paid)
    head = _(DIRECTION_LABELS[payload["direction"]])
    return head + " · " + " · ".join(part for part in parts if part)


def ready(payload) -> bool:
    return bool(payload.get("direction")) and _pending(payload) == "upload"
