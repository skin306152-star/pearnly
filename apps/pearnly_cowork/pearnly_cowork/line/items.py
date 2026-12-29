"""LINE 识别后按行追问「存货对照」（11-06 按行选物料与库存，评估 docs/work/2026-11-06-erp-line-item-stock-choice-评估.md 第 15 节 C7）。

上传前不再问整批「服务 / 存货」。识别完、出卡之前（11-19 起卡片最后才发，`line.ask` 编排：先问这里，再问写账前置判定剩下的题），
这张票推往的 Express 账套里有定不了的行（共用写账规则 `choices.resolve` 的
``needed`` 里 ``kind = item`` 且 ``expense``：没声明过账类型、没记过、名字也对不上目录），就先发一条带快捷回复的提问：

  供应商 · 单号 / 新物料：1. … 2. …   [全部新建存货] [全部记费用] [逐项选择] [取消]

「逐项选择」一项一问：[新建存货] [记费用] [选已有存货] [取消]；「选已有存货」：这份账套的存货（库存品与非库存品）不超过 12 件直接列
序号按钮，多于 12 件请打名称或编码找（12-18「超过 12 个才让输入匹配」，共用件 ``line_ui.pick``）。多仓账套（在用的仓 ≥ 2）还没记过默认仓时，
这些行问完（或点了「全部…」）接着问一次仓：快捷回复列在用的仓（照账套顺序，多仓不推荐，用户 12-04；多于 12 个请打仓库名称或编号找），
答案记成这份账套的默认仓（11-08，评估 docs/work/2026-11-07-cowork-express-warehouse-评估.md；一张票一个仓，不逐行问，要分仓去网页复核页改）。
没有要问的行就不单为仓问。答案经推送服务 `save_choices` 记进账套记忆（同复核页、CC 卡片；推送侧经钩子 ``cowork_line_items``），之后推送照它走。
这几题与写账前置判定的存货对照、仓是同一份 ``needed``（`assistant.precheck_source.choice_items`）；留在这里先问，是因为它有「全部新建 /
全部记费用」一次答完整张、「记费用」在大存货表里也有按钮，判定那边逐行一题一问。答完记进账套记忆，判定重算时这些行就是已定、不再问。

一张一张问、答完怎么接（写账前置判定、出卡）、取消（= 卡片「取消」）都在 `line.ask`；这里只出题、认按钮，状态存在交进来的 LINE 会话载荷
``payload[ASKING]`` 里（与上传前的选择同一个会话、同样 30 分钟），由 `line.ask` 存回。

按钮认「哪张票的哪一次提问」（:func:`_stamped`）：每次出题、每列一组可选项都换一个号，按钮带着票名与号。D-42（12-23）：原来只带行号与
第几个，点了上一张票的按钮会把答案记到（或取消）正在问的这张，换了搜索词后点上一组的序号会选成别的存货。
"""
import secrets
from urllib.parse import parse_qs, urlencode

import frappe
from frappe import _

from pearnly_core.line_ui import pick
from pearnly_core.line_ui.labels import fit_lines, typed_number

ASKING = "items"
ACTION = "cowork_item"
MAX_RESULTS = pick.LIMIT  # 唯一定义在共用件 ``line_ui.pick``
ANSWERS_MAX = 15  # 卡上列出的答案最多几行（一张气泡有大小上限）
# :func:`answer` 回的状态：还在问、这张问完了、点了取消、不是当前的按钮
PENDING, DONE, CANCELLED, STALE = "asking", "done", "cancelled", "stale"
# 选了「新建存货」的行接着问「允许负库存」（12-17 用户定：新建的是否允许负库存由人定；是 = 写 Y，否 = 不写、跟账套）。
# 同一会话（同一批票）里同名的只问一次：答过的按规范品名记在会话载荷 ``SEEN``，后面的票同名直接照记
NEG_YES, NEG_NO = "ny", "nn"
SEEN = "items_negallow"


def is_step(data) -> bool:
    return (parse_qs(data or "").get("a") or [""])[0] == ACTION


def ticket_of(data) -> str:
    """按行追问的按钮带着的票名（:func:`_stamped`）；没带回空。"""
    return (parse_qs(data or "").get("n") or [""])[0]


def _button(label, **params):
    label = str(label)[:20]
    return {"type": "action", "action": {"type": "postback", "label": label, "displayText": label,
                                         "data": urlencode({"a": "cowork_item", **params})}}  # = ACTION（字面量：产品地图按它认入口）


def _message(text, items):
    return {"type": "text", "text": text, "quickReply": {"items": items[:MAX_RESULTS] + [_button(_("Cancel"), v="cancel")]}}


def _stamped(asking, messages, again=False) -> list:
    """给这次提问的按钮（含「取消」）带上票名 ``n`` 与这一次的号 ``q``，号记在 ``asking`` 里；``again``：同一次提问重出，号不变。"""
    if not again or not asking.get("q"):
        asking["q"] = secrets.token_hex(4)
    for message in messages:
        for item in (message.get("quickReply") or {}).get("items") or ():
            item["action"]["data"] += "&" + urlencode({"n": asking["history"], "q": asking["q"]})
    return messages


def _mine(asking, params) -> bool:
    """按钮是不是这张票、这一次提问的；没带号的（这版之前发出去的）不是。"""
    return bool(asking.get("q")) and params.get("n") == asking["history"] and params.get("q") == asking["q"]


# ── 识别完：算这张票要问的行（推送侧经钩子 ``cowork_line_items``，LINE 不导入推送 / 单据域）────────────────


def _side(name):
    paths = frappe.get_hooks("cowork_line_items") or []
    return frappe.get_attr(f"{paths[-1]}.{name}") if paths else None


def rows_of(history) -> list:
    """这张票推往的 Express 账套里定不了的行 ``[{kind, subject, label}]``，多仓账套末尾可跟一项仓库（``kind = location``，带
    ``options``）（推送侧 `push.application.line_items.rows`）。"""
    rows = _side("rows")
    return rows(history) if rows else []


def _title(history) -> str:
    title = _side("title")
    return title(history) if title else ""


def _items(rows) -> list:
    return [row for row in rows if row.get("kind", "item") == "item"]


# 行推荐（推送侧经共用分派 `preselect.propose` 给的，同卡片存货对照题）→ 这里的按钮值
BUTTON_OF = {"__new__": "new", "__expense__": "expense"}


def _first(buttons, value) -> list:
    """推荐的那个按钮排第一（按 postback 里的 ``v``）；没有推荐照原顺序。"""
    if not value:
        return buttons
    wanted = [button for button in buttons if parse_qs(button["action"]["data"]).get("v") == [value]]
    return wanted + [button for button in buttons if button not in wanted]


def _scope(row) -> str:
    """管多久（提问重做 12-16）：存货按「这家对方 × 品名」记 → 此客户 / 此供应商。"""
    if row.get("scope") == "party":
        return _("choice.scope.customer") if row.get("direction") == "sales" else _("choice.scope.supplier")
    return _(f"choice.scope.{row['scope']}") if row.get("scope") in ("ticket", "batch", "book") else ""


def _why(expense) -> str:
    """描述句（用户 12-17，同网页弹窗标题、CC 卡左上角）：进项多一个「记费用」时用说了费用的那一句。"""
    return _("choice.why.item_expense" if expense else "choice.why.item")


def _row_text(row) -> str:
    return " · ".join(part for part in (row["label"], row.get("line") or "") if part)


def first_question(history, rows) -> dict:
    """整张的提问（提问重做 12-16）：对方 · 单号、「选择商品 · 此客户」，新物料列全带数量 × 单价（文字没有按钮个数的限制）；
    「全部记费用」只在每一行都能记费用（进项）时给。不预选。"""
    items = _items(rows)
    ask = " · ".join(part for part in (_("choice.ask.item"), _scope(items[0]) if items else "") if part)
    expense = bool(items) and all(row.get("expense", True) for row in items)
    # 文案第一行是描述句（用户 12-17）
    # 行数没有上限、一条消息的字数有：装不下的写「另有 N 项」（选「逐项选择」时照样一行一行问到）
    text = fit_lines([_why(expense), _title(history), ask, _("cowork.line.items.new")],
                     [f"{index}. {_row_text(row)}" for index, row in enumerate(items, 1)])
    # 推荐排第一个按钮（同 `write_precheck.line_ask`：只是推荐，点了才算）：每行推荐一样标那个「全部…」，不一样推荐「逐项选择」
    from pearnly_core.write_precheck import preselect

    each = preselect.common(BUTTON_OF.get(row.get("preselect") or "", "") for row in _items(rows))
    first = {"new": "all_new", "expense": "all_expense", preselect.MIXED: "each"}.get(each, "")
    return _message(text, _first([
        _button(_("cowork.line.items.allNew"), v="all_new"),
        *([_button(_("cowork.line.items.allExpense"), v="all_expense")] if expense else []),
        _button(_("cowork.line.items.each"), v="each")], first))


def _row_question(asking) -> dict:
    row = asking["rows"][asking["i"]]
    if row.get("kind") == "location":
        return _location_question(asking)
    # 逐项那条也写明是哪张票（对方 · 单号）、哪一行（品名 · 数量 × 单价）、问什么（提问重做 12-16）
    ask = " · ".join(part for part in (_("choice.ask.item"), _scope(row)) if part)
    head = "\n".join(part for part in (_why(row.get("expense", True)), _title(asking["history"]), ask,
                                        f"{asking['i'] + 1}/{len(_items(asking['rows']))} · {_row_text(row)}") if part)
    return _message(head, _first([_button(_("cowork.line.items.newOne"), v="new", i=asking["i"]),
                                  *([_button(_("cowork.choice.expenseLine"), v="expense", i=asking["i"])]
                                    if row.get("expense", True) else []),
                                  _button(_("cowork.line.items.pick"), v="pick", i=asking["i"])],
                                 BUTTON_OF.get(row.get("preselect") or "", "")))


def _neg_question(asking) -> dict:
    index = asking["neg"][0]
    # 同提问重做（12-16）的排法：哪张票（对方 · 单号）、问什么、哪一行（品名 · 数量 × 单价）
    head = "\n".join(part for part in (_title(asking["history"]), _("express.item.negallow"),
                                        _row_text(asking["rows"][index])) if part)
    return _message(head, [_button(_("express.item.negallow.yes"), v=NEG_YES, i=index),
                           _button(_("express.item.negallow.no"), v=NEG_NO, i=index)])


def _norm(label) -> str:
    from pearnly_core.express_rules.push.choices import item_norm

    return item_norm(label)


def _negallow_after_new(row) -> bool:
    """这一行选了「新建」要不要接着问「允许负库存」：存货行才问；题上标了 ``no_negallow``（新建的是非库存服务品：销售服务行，
    12-19 真机 B6）不问，同网页 / CC 卡。"""
    from pearnly_core.express_rules.push.new_item_negallow import QUESTION_FLAG

    return row.get("kind", "item") == "item" and not row.get(QUESTION_FLAG)


def _ask_negallow(payload, asking, indexes, then) -> tuple:
    """这几行选了新建存货：逐行问「允许负库存」（同一会话答过同名的照记、不再问），问完照 ``then`` 接着走（``location``：多仓问仓；
    ``next``：逐项选择的下一项）。"""
    asking["neg"], asking["neg_then"] = list(indexes), then
    return _next_negallow(payload, asking)


def _next_negallow(payload, asking) -> tuple:
    from pearnly_core.express_rules.push.new_item_negallow import KIND

    seen = payload.setdefault(SEEN, {})
    known_rows = []  # 同一会话答过同名的：照记，攒起来一次记进账套记忆
    while asking.get("neg"):
        row = asking["rows"][asking["neg"][0]]
        known = seen.get(_norm(row["label"]))
        if not known:
            break
        known_rows.append(({**row, "kind": KIND}, known, _("express.item.negallow") if known == "Y" else ""))
        asking["neg"].pop(0)
    if known_rows:
        _save(asking, known_rows)
    if asking.get("neg"):
        return PENDING, [_neg_question(asking)]
    asking.pop("neg", None)
    if asking.pop("neg_then", "") == "next":
        asking["i"] += 1
        if asking["i"] < len(asking["rows"]):
            return PENDING, [_row_question(asking)]
        return DONE, []
    place = next((index for index, row in enumerate(asking["rows"]) if row.get("kind") == "location"), None)
    if place is not None:  # 多仓账套：接着问一次仓
        asking["i"] = place
        return PENDING, [_location_question(asking)]
    return DONE, []


def _option_label(option) -> str:
    return " ".join(part for part in (option.get("code"), option.get("name")) if part)


def _location_question(asking) -> dict:
    """问仓：列在用的仓（照账套顺序、不推荐），点一个记成这份账套的默认仓；多于 12 个请打仓库名称或编号找（:func:`search`）。"""
    options = asking["rows"][asking["i"]].get("options") or []
    note = "\n".join(part for part in (_("choice.why.location"), _title(asking["history"])) if part)  # 提问重做（12-16）的描述句与单据行
    text = pick.ask(_("choice.ask.location"), _("Type the warehouse name or code to find it"),
                    [_option_label(row) for row in options], note=note)
    if not pick.listable(len(options)):
        asking["search"] = True  # 打的字在这几个仓里找（编号、名称）
        return _message(text, [])
    return _message(text, [_button(_option_label(row), v="loc", i=asking["i"], k=index) for index, row in enumerate(options)])


def _pick_question(asking) -> dict:
    """点了「选已有存货」：先取这份账套的存货 13 件判多少——不超过 12 件直接列序号按钮，多于 12 件请打名称或编码找。"""
    asking["search"] = True
    find = _side("search")
    line = asking["rows"][asking["i"]]
    options = [row for row in (find(asking["history"], "", MAX_RESULTS + 1, line) if find else []) if row.get("code")]
    first, second = _("Choose the item"), _("Type the item name or code to find it")
    if not options or not pick.listable(len(options)):
        asking.pop("offered", None)
        asking.pop("offered_labels", None)
        return _message(pick.ask(first, second, count=MAX_RESULTS + 1), [])
    asking["offered"] = [row["code"] for row in options]
    asking["offered_labels"] = [_option_label(row) for row in options]
    return _message(pick.ask(first, second, asking["offered_labels"]),
                    [_button(str(index), v="o", i=asking["i"], k=index - 1) for index in range(1, len(options) + 1)])


def start(payload, history) -> dict | None:
    """开始问这一张：有定不了的行就记进会话载荷、回第一条提问；没有回 None（不问）。"""
    rows = rows_of(history)
    if not rows:
        return None
    payload[ASKING] = {"history": history, "rows": rows, "i": None, "answers": []}
    return _stamped(payload[ASKING], [first_question(history, rows)])[0]


def renew(payload) -> list:
    """按钮点回来不认时：这次提问还没有号（这版上线时正答到一半，存着的题按钮都没带号）就把当前这一项重新出一次；有号的由 `line.ask`
    原样重带在问的那道题，回空。"""
    asking = payload.get(ASKING)
    if not asking or not asking.get("rows") or asking.get("q"):
        return []
    for key in ("search", "offered", "offered_labels"):  # 正列着找到的存货：回到这一项开头
        asking.pop(key, None)
    question = (_neg_question(asking) if asking.get("neg") else first_question(asking["history"], asking["rows"])
                if asking.get("i") is None else _row_question(asking))
    return _stamped(asking, [question])


def finish(payload) -> list:
    """这一张问完（或取消）：从会话里拿掉，回答过的结果 ``[{label, value}]``（卡上列出）。"""
    return list((payload.pop(ASKING, None) or {}).get("answers") or ())


def active(payload) -> bool:
    return bool((payload.get(ASKING) or {}).get("rows"))


# ── 作答 ─────────────────────────────────────────────────────────────────────


def _stale():
    return STALE, [{"type": "text", "text": _("This option is no longer current")}]


def _save(asking, answers):
    """记进这张票推往的账套的记忆（同复核页「要选的项」）：``answers`` = ``[(row, value, 卡上显示的值)]``。"""
    _side("save")(asking["history"], [{"kind": row.get("kind", "item"), "subject": row["subject"], "value": value,
                                       "label": row["label"]} for row, value, _shown in answers])
    shown = asking.setdefault("answers", [])
    for row, _value, text in answers:
        if text and len(shown) < ANSWERS_MAX:
            shown.append({"label": str(row["label"] or _("Warehouse")), "value": str(text)})


def answer(payload, data) -> tuple:
    """快捷回复点回来的一步 → ``(状态, 要回的消息)``。只认当前在问的这一张、这一次提问（:func:`_mine`，「取消」也一样）；旧按钮回「这个选项已经
    不是当前的」，什么都不记。"""
    params = {key: values[0] for key, values in parse_qs(data or "").items()}
    asking = payload.get(ASKING)
    if not asking or not asking.get("rows") or not _mine(asking, params):
        return _stale()
    return _taken(payload, asking, params)


def _taken(payload, asking, params) -> tuple:
    """认下的一个回答（点的按钮、打的序号）：记下，接着问的那道题换新号。"""
    status, messages = _answer(payload, asking, params)
    return status, _stamped(asking, messages) if status == PENDING else messages


def _answer(payload, asking, params) -> tuple:
    from pearnly_core.express_rules.push.choices import EXPENSE, NEW

    value = params.get("v") or ""
    if value == "cancel":
        return CANCELLED, []
    if asking.get("neg") or value in (NEG_YES, NEG_NO):
        return _negallow_answer(payload, asking, params, value)
    rows, current = asking["rows"], asking.get("i")
    if value in ("all_new", "all_expense", "each"):
        if current is not None:
            return _stale()
        if value == "each":
            asking["i"] = 0
            return PENDING, [_row_question(asking)]
        shown = _("cowork.line.items.newOne") if value == "all_new" else _("cowork.choice.expenseLine")
        _save(asking, [(row, NEW if value == "all_new" else EXPENSE, shown) for row in _items(rows)])
        new_rows = [index for index, row in enumerate(rows) if _negallow_after_new(row)] if value == "all_new" else []
        return _ask_negallow(payload, asking, new_rows, "location")
    if current is None or str(params.get("i", "")) != str(current):
        return _stale()
    row = rows[current]
    if value == "pick" and row.get("kind", "item") == "item":
        return PENDING, [_pick_question(asking)]
    if value == "new" and row.get("kind", "item") == "item":
        _save(asking, [(row, NEW, _("cowork.line.items.newOne"))])
        for key in ("search", "offered", "offered_labels"):  # 这一行定了：搜索那一步收起（同 :func:`_answered`），不串到下一行
            asking.pop(key, None)
        return _ask_negallow(payload, asking, [current] if _negallow_after_new(row) else [], "next")
    if value == "expense" and row.get("kind", "item") == "item":
        return _answered(asking, EXPENSE, _("cowork.choice.expenseLine"))
    if value == "loc" and row.get("kind") == "location":
        options = row.get("options") or []
        try:
            picked = options[int(params.get("k", ""))]
        except (ValueError, IndexError, KeyError):
            return _stale()
        return _answered(asking, picked["code"], _option_label(picked))
    if value == "o":
        offered, labels = asking.get("offered") or [], asking.get("offered_labels") or []
        try:
            index = int(params.get("k", ""))
            code = offered[index]
        except (ValueError, IndexError):
            return _stale()
        return _answered(asking, code, labels[index] if index < len(labels) else code)
    return _stale()


def _negallow_answer(payload, asking, params, value) -> tuple:
    """「允许负库存」那一题的按钮：只认当前在问的那一行。是 = 记 Y（写进 Express），否 = 记 N（不写、跟账套）。"""
    from pearnly_core.express_rules.push.new_item_negallow import KIND, NO, YES

    queue = asking.get("neg") or []
    if value not in (NEG_YES, NEG_NO) or not queue or str(params.get("i", "")) != str(queue[0]):
        return _stale()
    row = asking["rows"][queue[0]]
    answer = YES if value == NEG_YES else NO
    _save(asking, [({**row, "kind": KIND}, answer, _("express.item.negallow") if answer == YES else "")])
    payload.setdefault(SEEN, {})[_norm(row["label"])] = answer
    queue.pop(0)
    return _next_negallow(payload, asking)


def _answered(asking, value, shown):
    _save(asking, [(asking["rows"][asking["i"]], value, shown)])
    asking.pop("search", None)
    asking.pop("offered", None)
    asking.pop("offered_labels", None)
    asking["i"] += 1
    if asking["i"] < len(asking["rows"]):
        return PENDING, [_row_question(asking)]
    return DONE, []


def typed(payload, text) -> tuple | None:
    """这一步列着序号（找到的存货、要选的仓）时打的数字＝点此刻这一组的第几个按钮，回法同 :func:`answer`；不是序号回 None。"""
    params = _typed_choice(payload, text)
    return _taken(payload, payload[ASKING], params) if params else None


def _typed_choice(payload, text) -> dict | None:
    asking = payload.get(ASKING) or {}
    current = asking.get("i")
    if current is None or not asking.get("rows"):
        return None
    if asking.get("search") and asking.get("offered"):
        index = typed_number(text, len(asking["offered"]), asking["offered"])
        return None if index is None else {"v": "o", "i": str(current), "k": str(index)}
    row = asking["rows"][current]
    if row.get("kind") == "location" and not asking.get("search"):  # 仓多于 12 个时没列序号：打的数字是编号，交 :func:`search`
        index = typed_number(text, len(row.get("options") or []), [option.get("code") for option in row.get("options") or []])
        return None if index is None else {"v": "loc", "i": str(current), "k": str(index)}
    return None


def search(payload, text) -> list | None:
    """在「选已有存货」这一步收到的文字＝名称或编码：在这份账套的存货里找（库存品与非库存品），回列序号按钮的消息。
    不在这一步回 None（交给别的处理）。"""
    asking = payload.get(ASKING) or {}
    if not asking.get("search") or asking.get("i") is None or not str(text or "").strip():
        return None
    return _stamped(asking, _found(asking, text))


def _found(asking, text) -> list:
    wanted = str(text).strip()
    row = asking["rows"][asking["i"]]
    if row.get("kind") == "location":
        return _search_location(asking, row, wanted)
    find = _side("search")
    options = [found for found in (find(asking["history"], wanted[:60], MAX_RESULTS + 1, row) if find else [])
               if found.get("code")]
    if not options:
        asking.pop("offered", None)  # 上一组已不在眼前：接着打的数字不再当它的序号
        return [{"type": "text", "text": _("No match for “{0}”").format(wanted[:40])}, _row_question(asking)]
    # 结果太多：先列前 12 个可点，末行再请多打几个字（同共用层 `write_precheck.line_ask`，NLT 12-03 #11）
    more, options = len(options) > MAX_RESULTS, options[:MAX_RESULTS]
    asking["offered"] = [row["code"] for row in options]
    asking["offered_labels"] = [_option_label(row) for row in options]
    # 抬头写找到的总数：只多取了一件（12 + 1）、不知道总数时写「12+」
    # 抬头「找到 N 个物料」（用户 12-18 同意；原来借用账套搜索那条写成「个账套」）
    text = pick.results(_("Found {0} items. Tap the number to choose:").format(f"{len(options)}+" if more else len(options)),
                        asking["offered_labels"], more, _("Too many matches; type a few more letters to narrow it down"),
                        note=_(pick.SIMILAR) if all(row.get("similar") for row in options) else "")
    return [_message(text, [_button(str(index), v="o", i=asking["i"], k=index - 1)
                                         for index in range(1, len(options) + 1)])]


def _search_location(asking, row, wanted) -> list:
    """仓多于 12 个时打的字：在这几个仓里按编号、名称找（共用规则 `text_search`），找到的列序号按钮（回传同找到的存货 ``o``，点了才算）。"""
    from pearnly_core.desk import text_search

    hits = text_search.found(row.get("options") or (), wanted, lambda option: (option.get("code"), option.get("name")))
    found = [hit.row for hit in hits]
    if not found:
        asking.pop("offered", None)
        return [{"type": "text", "text": _("No match for “{0}”").format(wanted[:40])}, _location_question(asking)]
    total, more, found = len(found), len(found) > MAX_RESULTS, found[:MAX_RESULTS]
    asking["offered"] = [option["code"] for option in found]
    asking["offered_labels"] = [_option_label(option) for option in found]
    text = pick.results(_("Found {0} warehouses. Tap the number to choose:").format(total), asking["offered_labels"], more,
                        _("Too many matches; type a few more letters to narrow it down"), note=_(pick.SIMILAR) if text_search.similar(hits) else "")
    return [_message(text, [_button(str(index), v="o", i=asking["i"], k=index - 1) for index in range(1, len(found) + 1)])]


__all__ = ["ACTION", "ASKING", "CANCELLED", "DONE", "PENDING", "STALE", "active", "answer", "finish", "first_question", "is_step",
           "renew", "rows_of", "search", "start", "typed"]
