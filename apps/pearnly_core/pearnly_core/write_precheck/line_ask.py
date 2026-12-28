"""LINE 里问写账前置判定的题（多产品共用：ERP、Cowork 各自接；评估 ``docs/work/2026-11-19-line-ask-all-before-card-评估.md`` 第 3、10 节）。

识别完一张票，出卡之前把这张票此刻要人定的项在 LINE 里一题一题问完。题目、选项、预选、推荐、四语文字与 CC 引导式同一份
（``write_precheck.api.card`` → ``guide.build``），答案经 ``api.record(guided=True)`` 按公司记住（同 CC 卡片）；这里只做两件事：
把一题渲染成 LINE 消息、把点选 / 打字推进到下一题。卡、回复、会话的存取都在产品。

- **题型**（「选一个」统一口径见共用件 ``line_ui.pick``）：选项 ≤ 12 个：「选择 X」+ 快捷回复；超过 12 个（12-18 起，原来 13–20 个
  列编号、超过 20 个第 21 个以后选不到）：「选择 X」+「输入…查找」，按钮只留推荐项，打的字在这一题的全部候选里按编码、名称匹配
  （:data:`CANDIDATES`），不截断；搜索类（``search``：对方、存货、科目）：预选值作第一个按钮 + 「输入…查找」→ 打字走 ``search``
  （服务端分页）。打字找到的 ≤ 12 个列编号 + 快捷回复，多于 12 个列前 12 个、末行请多输入几个字。
- **推荐**：推荐项排第一个按钮，只是推荐，点了才算；「做不做」类不预选——都照 ``guide`` 现有的分档，这里不另判。
- **按钮**：标签 ≤ 20 字（长名截短、全名写在正文编号列表里），快捷回复最多 13 个（含「取消」）。postback 带动作、这一批的标识、
  当前题的序号与键、候选值的序号（不带值本身）；不是当前这一批、这一题的旧按钮点了无效。
- **一批**：一张票（产品判定认的单号，一张票可以有几个单号）问完回 ``finished``，产品接着出卡；答题中又来新票，新票排在后面
  （``queued``），答案只记给当前这一批的单号，不串到别的票上。取消只停当前这一批（回 ``cancelled``），接着问排着的下一批。
- **会话**：存在产品给的 LINE 会话载荷 ``payload[KEY]`` 里（每次调用后由产品存回；会话 30 分钟过期同现有，过期后旧按钮自然无效）。
  键与 ERP ``line_items`` / Cowork ``line.items`` 的 ``items`` 不同。

要另填数的题也在 LINE 问完（主会话 11-19「不许有 LINE 问不了、只能进编辑页」）：点了带 ``entry`` 的选项（单位「填换算」、出库成本
「填单位成本」）接着请用户直接打数字，按识别数字那套规整（``tax_documents.amounts.money``：逗号、฿、括号负数），照 ``entry`` 的下限核
（``contracts.entry_number``，共用记答与 CC 引导卡同用），读不懂 / 不在范围当场再问；答案交「码:数」（同 CC 引导卡与
``express_rules.push.book_questions`` 的 ``factor:`` / ``given:``）。可自己填的题（``free``）打的字原样作答（同 CC 引导卡「其他」）。
只有既没选项、不能搜、也不能自己填（或 ``entry`` 不是数字）的题才问不了，记进 ``left``。结果不明、写不了、等电脑的单不是题，也不问。
问完（没有题）时这一批里有在等电脑读主档的单（等待事实 ``wait`` 为 ``reading``，会自己好），交回的 ``finished`` 带 ``waiting``（这些等待
事实）：主档读回后可能还有题（物料、科目、抵不抵…），产品可先不出卡、等读完再交一次（12-03 E11-B / B 下半截）；要人处理的等待不带。

每个对外函数回一个结果 ``{status, messages, finished, cancelled}``：产品先按 ``finished`` 逐张出卡、处理 ``cancelled``，再发 ``messages``
（下一题、重问、旧按钮无效的提示）。``status``：``asking``（有题在等答）/ ``idle``（没有在问的）/ ``queued``（新票排在后面）/
``stale``（不是当前的按钮）。

本模块不导入 Frappe：取卡、记答、搜索、权限、翻译经 ``backend``（缺省 :mod:`line_backend`，测试换替身）。
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import parse_qs, urlencode

from pearnly_core.desk import text_search
from pearnly_core.line_ui import pick
from pearnly_core.line_ui.labels import QUICK_LABEL_MAX, choice_labels
from pearnly_core.write_precheck import contracts as c
from pearnly_core.write_precheck import guide

KEY = "precheck_ask"             # 产品 LINE 会话载荷里的键
ACTION = "precheck"              # postback ``a=``
MAX_CHOICES = pick.LIMIT         # 一次最多列几个（唯一定义在 ``line_ui.pick``：快捷回复 13 个，留一个给「取消」）
# 按账套选一次、账套里的单共用的设置（MR.ERP 导入菜单、主档默认值）：出题之后这一题不用问了，人点的照记（:func:`_answer`，D-136）
SETTING_KINDS = ("mrerp_menu", "mrerp_default")
HEAD_KINDS = ("party", "new_party")  # ``enqueue(head=True)`` 先问的：账套组（:data:`c.BOOK`）+ 对方档与新建对方（12-14）
CANDIDATES = "candidates"        # 搜索只在这一题自己的候选里（选项超过 12 个的题，12-14 同税号几个对方档起、12-18 推广），不走服务端
DATA_MAX = 300                   # LINE postback data 上限（字节）
TEXT_MAX = 100                   # 打字搜索最多取几个字（同 ``api.search``）

ASKING, IDLE, QUEUED, STALE = "asking", "idle", "queued", "stale"

# 文字（键 / 英文原文 msgid，按本轮语言翻）
SEARCH_PROMPT = "guide.line.search"  # 没有按类的那句时：名称或编码（候选内匹配认编码、名称）
# 第二行「输入…查找」按这一题实际能搜的字段：服务端搜索按产品的搜索类型（对方认编码、名称、税号、分店号：ERP
# ``express.precheck.search_rows``、Cowork ``assistant.precheck_source.search``；存货、科目认编码或名称）
SEARCH_PROMPTS = {"parties": "guide.line.search.party", "own_customers": "guide.line.search.party",
                  "customers_only": "guide.line.search.party", "products": "guide.line.search.item",
                  "products_all": "guide.line.search.item", "products_service": "guide.line.search.item",
                  "accounts": "guide.line.search.account"}
# 候选内匹配（:data:`CANDIDATES`，认编码与名称）按题目类
POOL_PROMPTS = {"item": "guide.line.search.item", "account": "guide.line.search.account", "refund": "guide.line.search.account",
                "receipt": "guide.line.search.account", "cash_account": "guide.line.search.account",
                "location": "guide.line.search.location", "unit": "guide.line.search.unit", "account_set": "guide.line.search.accountSet",
                "current_book": "guide.line.search.accountSet", "stock_group": "guide.line.search.stockGroup",
                "mrerp_menu": "guide.line.search.mrerpMenu"}
CHOOSE = "guide.line.choose"     # 第一行「选择 {label}」（只用于下面这些「从候选里选一个」的题；其余题目照原样）
CHOOSE_KINDS = frozenset({"party", "item", "account", "refund", "receipt", "cash_account", "location", "unit", "account_set",
                          "current_book", "department", "stock_group", "mrerp_menu", "payment", "pay_method"})
NUMBER_PROMPT = "guide.line.number"
NUMBER_ABOVE = "guide.line.numberAbove"
OTHER_PROMPT = "guide.line.other"
STALE_TEXT = "This option is no longer current"
NO_MATCH = "No match for “{0}”"
TOO_MANY = "Too many matches; type a few more letters to narrow it down"
CANCEL = "Cancel"


# ── 结果 ─────────────────────────────────────────────────────────────────────


def _outcome(state: Dict[str, Any], messages=(), finished=(), cancelled=(), status: str = "") -> Dict[str, Any]:
    return {"status": status or (ASKING if state.get("current") else IDLE), "messages": list(messages),
            "finished": list(finished), "cancelled": list(cancelled)}


def _summary(batch: Mapping[str, Any]) -> Dict[str, Any]:
    """交回产品的一批：``{id, ref, company, doc_ids, answers, left, waiting?}``；``answers`` 每项 ``{key, kind, title, label, value,
    value_label}``（卡上显示答过的结果用）；``waiting``：最后一次判定里在等电脑读主档的等待事实（见模块说明）；``head``：这是开头那段
    （:func:`enqueue` 的 ``head``），产品接着问自己的追问、再整份判定。"""
    return {"id": batch["id"], "ref": batch.get("ref"), "company": batch["company"], "doc_ids": list(batch["doc_ids"]),
            "answers": list(batch.get("answers") or ()), "left": list(batch.get("left") or ()),
            **({"waiting": list(batch["reading"])} if batch.get("reading") else {}), **({"head": True} if batch.get("head") else {})}


def _reading(card: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """判定里在等电脑读主档的单（等待事实 ``wait`` 明说是 ``reading``；没细分的、要人处理的不算）。"""
    return [dict(fact) for fact in card.get("waiting") or () if fact.get("wait") == c.WAIT_READING]


# ── 会话 ─────────────────────────────────────────────────────────────────────


def _state(payload: Dict[str, Any]) -> Dict[str, Any]:
    state = payload.get(KEY)
    if not isinstance(state, dict):
        state = payload[KEY] = {"current": None, "queue": []}
    state.setdefault("current", None)
    state.setdefault("queue", [])
    return state


def asking(payload: Mapping[str, Any]) -> bool:
    """这个 LINE 用户此刻有没有题在等答（产品据此决定打字交给 :func:`text` 还是走自己的流程）。"""
    state = (payload or {}).get(KEY)
    return bool(isinstance(state, dict) and state.get("current"))


def pending(payload: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """在问的这一批与排着的几批（``{id, ref, company, doc_ids}``），产品要整个放弃时用。"""
    state = (payload or {}).get(KEY)
    if not isinstance(state, dict):
        return []
    rows = ([state["current"]] if state.get("current") else []) + list(state.get("queue") or ())
    return [_summary(row) for row in rows]


def stop(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """放弃全部（在问的与排着的），回被放弃的几批；之后旧按钮都无效。"""
    dropped = pending(payload)
    payload.pop(KEY, None)
    return dropped


def is_step(data) -> bool:
    return (parse_qs(data or "").get("a") or [""])[0] == ACTION


# ── 出题 ─────────────────────────────────────────────────────────────────────


def _say(backend, key: str, params: Optional[Mapping[str, Any]] = None) -> str:
    """一个词条按本轮语言；``{label}`` / ``{count}`` 换成参数。没有译文（翻译原样回键）回空。"""
    found = str(backend.text(key) or "")
    if found == key:
        return ""
    for name, value in (params or {}).items():
        found = found.replace("{" + name + "}", str(value))
    return found


def askable(question: Mapping[str, Any], item: Optional[Mapping[str, Any]] = None) -> bool:
    """LINE 里能问的题：有选项、能搜或能自己填；要另填的数（``entry``，选项上或判定卡同一项的选项上）只认数字。"""
    if any(entry.get("input", "number") != "number" for entry in _entries(question, item or {}).values()):
        return False
    return bool(question.get("options") or question.get("search") or question.get("free"))


def number(entry: Mapping[str, Any], typed) -> Optional[str]:
    """用户打的数 → 交答案用的数字串（``1,234.50`` → ``1234.50``、``฿100`` → ``100``）；读不懂、不是有限数、不合 ``entry`` 的下限
    （``min_exclusive`` 大于、``min`` 不小于）回 None。与共用记答、CC 引导卡同一条（``contracts.entry_number``）。"""
    return c.entry_number(entry, typed)


def _entries(question: Mapping[str, Any], item: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    """选项码 → 要另填的数（``entry``）。``guide.build`` 出题时不带选项上的 ``entry``，按判定卡上同一项的选项补回。"""
    found = {}
    for option in [*(item.get("options") or ()), *(question.get("options") or ())]:
        if isinstance(option, Mapping) and isinstance(option.get("entry"), Mapping):
            found[str(option.get("code") or "")] = dict(option["entry"])
    return found


def _coded(option: Mapping[str, Any]) -> bool:
    """主档选项（对方档、存货、科目）带编码：同名的几条只能靠编码分（11-19 真机：两件「น้ำแข็งหลอด」按钮一模一样）。写哪个编码、
    哪些不写同 CC 卡片（``contracts.shown_code``，D-135）。"""
    return bool(option.get("name") and c.shown_code(option) and not str(option.get("code") or "").startswith("__"))


def option_words(option: Mapping[str, Any]) -> str:
    """打字搜到的一条：「编码 名称」；编码与名称相同的（现金客户「เงินสด」、按名称认的客户）只写一次。"""
    return f"{c.shown_code(option)} {option['name']}" if _coded(option) else str(option.get("name") or option.get("code") or "")


def _refs(item: Mapping[str, Any]) -> Dict[str, str]:
    """选项码 → 写给人看的编码（``ref``）。``guide.build`` 出题时不带选项上的 ``ref``，按判定卡上同一项的选项补回（同 :func:`_entries`）。"""
    return {str(option.get("code") or ""): str(option["ref"] or "") for option in item.get("options") or ()
            if isinstance(option, Mapping) and "ref" in option}


def _snapshot(question: Mapping[str, Any], item: Mapping[str, Any], backend) -> Dict[str, Any]:
    """一题存进会话的样子（按本轮语言翻好）：``{key, kind, title, label, docs, search, options: [{code, label}]}``。
    推荐项照 guide 排第一；搜索题的预选值不在选项里时补成第一个（名称取判定给的 ``value_label``）。"""
    params = question.get("title_params") or {}
    entries, refs = _entries(question, item), _refs(item)
    raw = [{**option, "ref": refs[option["code"]]} if option.get("code") in refs else option for option in question.get("options") or ()]

    def label_of(option: Mapping[str, Any]) -> str:
        if question.get("kind") == "party" and _coded(option):
            # 对方档照 Express 里看到的「代码 · 名称」（12-14：同税号几个档名称常一样）；放不下按钮时照下面的编号列表
            return f"{c.shown_code(option)} · {option['name']}"
        return str(option.get("name") or _say(backend, option.get("label_key") or "") or option.get("code") or "")

    options = [{"code": str(option.get("code") or ""), "label": label_of(option),
                **({"full": option_words(option)} if _coded(option) else {}),
                **({"ref": option["ref"]} if "ref" in option else {}),
                **({"entry": entries[option.get("code")]} if option.get("code") in entries else {})}
               for option in raw]
    preselected = str(question.get("preselected") or "")
    if preselected and question.get("search") and preselected not in {option["code"] for option in options}:
        # 名称取判定给的 ``value_label``；没有名称的（「新建」）按选项同一规则取词条，不露原码（12-02 真机按钮「__new__」）
        shown = guide._option(str(question.get("kind") or ""), {"code": preselected, "name": item.get("value_label") or ""}, False)
        options.insert(0, {"code": preselected, "label": label_of(shown)})
    title = _say(backend, question.get("title_key") or "", params) or str(params.get("label") or "")
    label = str(params.get("label") or "")
    if not pick.listable(len(options)) and not question.get("search") and not question.get("free"):
        # 选项超过 12 个（12-14 同税号几个对方档起；12-18 推广到所有选项题，原来 13–20 个列编号、超过 20 个截断）：不列候选，
        # 按钮只留推荐项（占名额，同 ``line_ui.pick``），打的字在这一题的全部候选里匹配（编码、名称），不跳网页、不截断
        fixed = [options[0]] if raw and (raw[0].get("recommended") or raw[0].get("hint")) else []
        return {"key": question["key"], "kind": question.get("kind") or "", "subject": str(item.get("subject") or ""), "title": title,
                "label": "" if label == title else label, "docs": list(question.get("docs") or ()), "search": CANDIDATES,
                "free": False, "options": fixed, "detail": _detail(question, backend), "prompt": _prompt(question, backend),
                "titled": _titled(question),
                "pool": [{**option, "label": str(source.get("name") or option["label"])} for option, source in zip(options, raw)]}
    free = bool(question.get("free"))
    if free and not pick.listable(len(options)):
        # 可自填的题选项超过 12 个：列前 12 个（编号 + 按钮），其余不往正文堆（正文有 5000 字上限，堆满会被截掉）；打的字先在全部选项里
        # 按编码 / 名称对上（:func:`text`），对不上才原样作答——第 13 个以后照样选得到，不截断
        return {"key": question["key"], "kind": question.get("kind") or "", "subject": str(item.get("subject") or ""), "title": title,
                "label": "" if label == title else label, "docs": list(question.get("docs") or ()), "search": "",
                "free": True, "options": options[:pick.LIMIT], "pool": options, "detail": _detail(question, backend),
                "prompt": _prompt(question, backend), "titled": _titled(question)}
    return {"key": question["key"], "kind": question.get("kind") or "", "subject": str(item.get("subject") or ""), "title": title,
            "label": "" if label == title else label, "docs": list(question.get("docs") or ()), "detail": _detail(question, backend),
            "prompt": _prompt(question, backend), "titled": _titled(question),
            "search": str(question.get("search") or ""), "free": free, "options": options}


def _titled(question: Mapping[str, Any]) -> bool:
    """题目已是「选择 X」（提问重做 12-16 的 ``choice.ask.*``）：第一行照题目，不再套 :data:`CHOOSE`（否则成「选择选择商品」）。"""
    return str(question.get("title_key") or "").startswith("choice.ask.")


def _detail(question: Mapping[str, Any], backend) -> str:
    """题下一行（提问重做 12-16）：对方 · 这一行「数量 × 单价」· 管多久，同各入口（`question_context.detail`）。"""
    from pearnly_core.express_rules.push.question_context import detail

    shown = detail(question.get("context"), str(question.get("kind") or ""), lambda key: _say(backend, key))
    # 按 Express 历史推荐、不替人选的那一项（``hint``）：按钮上放不下依据，把产品给的那一句写在题下（D-199）
    hinted = [f"{option_words(option)} · {option['note']}" for option in question.get("options") or () if option.get("hint") and option.get("note")]
    return "\n".join(line for line in (shown, *hinted[:1]) if line)


def _prompt(question: Mapping[str, Any], backend) -> str:
    """描述句（用户 12-17）：为什么问 + 请做什么，放文案第一行（同网页弹窗标题、CC 卡左上角，`question_context.prompt`）。"""
    from pearnly_core.express_rules.push.question_context import prompt

    return prompt(question.get("context"), lambda key: _say(backend, key))


def _next(card: Mapping[str, Any], batch: Dict[str, Any], backend) -> Optional[Dict[str, Any]]:
    """这批单此刻还要问的第一题（判定重算后的卡 ``card``）：跳过这一批答过的、问不了的（记进 ``left``）、条件不成立的（``when``）。"""
    built = guide.build(card)
    items = {item["key"]: item for item in c.items_of(card)}
    answered = [{"key": row["key"], "value": row["value"]} for row in batch.get("answers") or ()]
    done = {row["key"] for row in answered} | set(batch.get("asked") or ())
    head = batch.get("head")
    for question in built["questions"]:
        if question["key"] in done or question["key"] in batch["left"]:
            continue
        if head and question.get("group") != c.BOOK and question.get("kind") not in HEAD_KINDS:
            continue  # 只问开头这段（账套组 + 对方档，同 CC 卡的顺序，12-14）：其余留给产品自己的追问之后的整份判定
        if not c.applies(question, items, answered):
            continue
        if not askable(question, items.get(question["key"]) or {}):
            batch["left"].append(question["key"])
            continue
        return _snapshot(question, items.get(question["key"]) or {}, backend)
    return None


def _data(batch: Mapping[str, Any], **params) -> str:
    data = urlencode({"a": "precheck", "b": batch["id"], "n": batch["seq"], **params})  # = ACTION（字面量）
    if len(data.encode("utf-8")) > DATA_MAX:
        raise ValueError("postback data too long")
    return data


def _button(label: str, data: str) -> Dict[str, Any]:
    label = str(label)[:QUICK_LABEL_MAX]
    return {"type": "action", "action": {"type": "postback", "label": label, "displayText": label, "data": data}}


def _message(batch: Mapping[str, Any], lines: List[str], choices: List[Dict[str, str]], backend) -> Dict[str, Any]:
    """一条文字题：正文 + 快捷回复（前 12 个选项 + 取消）。名称放不下按钮（超过 20 字）或选项超过 12 个时正文列编号全名、按钮用编号短名。"""
    labels = [choice["label"] for choice in choices]
    numbered = (len(choices) > MAX_CHOICES or any(len(label) > QUICK_LABEL_MAX for label in labels)
                or len(set(labels)) < len(labels))  # 同名的几条按钮分不开：正文列编号「编码 名称」，按钮用编号
    if numbered:
        twins = {label for label in labels if labels.count(label) > 1}  # 只有同名的才带编码（账套等编码是路径，不往正文写）
        lines = lines + [f"{index}. {choice.get('full') if choice['label'] in twins and choice.get('full') else choice['label']}"
                         for index, choice in enumerate(choices, 1)]
        shown = choice_labels(labels[:MAX_CHOICES])
    else:
        shown = labels
    batch["numbered"] = numbered
    items = [_button(text, _data(batch, q=batch["question"]["key"], k=index)) for index, text in enumerate(shown)]
    items.append(_button(backend.text(CANCEL), _data(batch, c=1)))
    return {"type": "text", "text": "\n".join(line for line in lines if line)[:5000], "quickReply": {"items": items}}


def _render(batch: Dict[str, Any], backend) -> Dict[str, Any]:
    """当前这一题的消息（每出一次题序号加一，之前的按钮作废）。"""
    batch["seq"] = int(batch.get("seq") or 0) + 1
    batch.pop("entry", None)
    question = batch["question"]
    batch["shown"] = [option["code"] for option in question["options"]]
    batch["shown_labels"] = [option["label"] for option in question["options"]]
    batch["found"] = False
    batch["typing"] = question["search"] == CANDIDATES  # 只列着推荐项（不带编号）：打的数字是编码 / 名称，不当序号
    lines = [question.get("prompt") or "", batch.get("heading") or "", _first_line(question, backend), question["label"],
             question.get("detail") or ""]
    if question["search"]:
        lines.append(_search_line(question, backend))
    elif question.get("free"):
        if question.get("pool"):  # 只列了前 12 个：明说可以打字找其余的（同一套「输入…查找」句），不悄悄截断
            lines.append(_search_line({**question, "search": CANDIDATES}, backend))
        lines.append(_say(backend, OTHER_PROMPT))
    return _message(batch, lines, question["options"], backend)


def _first_line(question: Mapping[str, Any], backend) -> str:
    """第一行：「从候选里选一个」的题写「选择 X」（:data:`CHOOSE`，没有译文照题目原样），其余照题目。"""
    if question.get("kind") in CHOOSE_KINDS and question["title"] and not question.get("titled"):
        return _say(backend, CHOOSE, {"label": question["title"]}) or question["title"]
    return question["title"]


def _search_line(question: Mapping[str, Any], backend) -> str:
    """第二行「输入…查找」：按这一题实际能搜的字段（服务端搜索按搜索类型、候选内匹配按题目类），没有按类的那句用通用句。"""
    key = (POOL_PROMPTS.get(str(question.get("kind") or "")) if question["search"] == CANDIDATES
           else SEARCH_PROMPTS.get(str(question["search"])))
    return (_say(backend, key) if key else "") or _say(backend, SEARCH_PROMPT)


def _entry_prompt(batch: Dict[str, Any], option: Mapping[str, Any], backend) -> Dict[str, Any]:
    """点了要另填数的选项：请用户直接打数字（有下限的写上下限）。这时只认打的数与「取消」，之前的按钮作废。"""
    batch["seq"] = int(batch.get("seq") or 0) + 1
    batch["entry"] = {"code": option["code"], "label": option["label"], "entry": dict(option["entry"])}
    batch["shown"], batch["shown_labels"], batch["numbered"] = [], [], False
    question, entry = batch["question"], option["entry"]
    above = entry.get("min_exclusive")
    prompt = _say(backend, NUMBER_ABOVE).replace("{0}", str(above)) if above not in (None, "") else ""
    lines = [batch.get("heading") or "", question["title"], question["label"], option["label"],
             prompt or _say(backend, NUMBER_PROMPT)]
    return _message(batch, lines, [], backend)


def _results(batch: Dict[str, Any], rows: List[Dict[str, str]], more: bool, backend, near=False) -> Dict[str, Any]:
    """打字搜到的结果：编号「编码 名称」+ 快捷回复；还有更多时加一句缩小范围。"""
    batch["seq"] = int(batch.get("seq") or 0) + 1
    choices = [{"code": row["code"], "label": option_words(row)} for row in rows]
    batch["shown"] = [choice["code"] for choice in choices]
    batch["shown_labels"] = [choice["label"] for choice in choices]
    batch["typing"], batch["found"] = False, True  # 搜出来的列表：正文带编号，打编号就是选
    question = batch["question"]
    text = pick.results("\n".join(line for line in (question.get("prompt") or "", batch.get("heading") or "", _first_line(question, backend),
                                                 question["label"], question.get("detail") or "") if line),
                        [choice["label"] for choice in choices], more, backend.text(TOO_MANY),
                        note=backend.text(pick.SIMILAR) if near else "")
    return _message(batch, [text], [{"code": choice["code"], "label": str(index)} for index, choice in enumerate(choices, 1)],
                    backend)


# ── 一批的开始与结束 ──────────────────────────────────────────────────────────


def _batch(company, doc_ids, ref, heading, backend, head=False, asked=()) -> Dict[str, Any]:
    ids = list(dict.fromkeys(str(doc_id) for doc_id in doc_ids or () if doc_id))
    if not ids or len(ids) > 200:
        raise ValueError("doc_ids")
    return {"id": backend.token(), "company": str(company or ""), "doc_ids": ids, "ref": ref, "heading": str(heading or ""),
            "answers": [], "left": [], "seq": 0, **({"head": True} if head else {}),
            **({"asked": [str(key) for key in asked]} if asked else {})}


def _first(batch: Dict[str, Any], user, backend) -> Optional[Dict[str, Any]]:
    """这一批此刻要问的第一题（没有回 None）。不能对这家公司写账的人不问。"""
    if not backend.allowed(user, batch["company"]):
        return None
    card = backend.card(batch["company"], batch["doc_ids"])
    batch["reading"] = _reading(card)
    return _next(card, batch, backend)


def settled(company, doc_ids, user=None, backend=None) -> bool:
    """这几张票此刻一题都不剩（要人定的都定了，也不在等电脑、不是写不了）：产品据此不问、直接接着写（D-151）。不能对这家公司写账的人回假。"""
    backend = backend or _default()
    ids = [str(doc_id) for doc_id in doc_ids or () if doc_id]
    if not ids or not backend.allowed(user or backend.user(), str(company or "")):
        return False
    return set(ids) <= set(backend.card(str(company or ""), ids).get("ready") or ())


def _advance(state: Dict[str, Any], user, backend, finished: List, cancelled: List, messages: List) -> Dict[str, Any]:
    """当前这一批结束后：排着的下一批逐个开始，有题的出第一题，没题的直接算问完。"""
    state["current"] = None
    while state["queue"] and not state["current"]:
        batch = state["queue"].pop(0)
        question = _first(batch, user, backend)
        if question is None:
            finished.append(_summary(batch))
            continue
        batch["question"] = question
        state["current"] = batch
        messages.append(_render(batch, backend))
    return _outcome(state, messages, finished, cancelled)


def enqueue(payload: Dict[str, Any], company: str, doc_ids, ref: Any = None, heading: str = "", user=None,
            backend=None, head=False, asked=()) -> Dict[str, Any]:
    """识别完一张票交进来：``doc_ids`` 是产品判定认的单号，``ref`` 原样带回（产品认是哪张票），``heading`` 每题开头那行（对方 · 单号）。
    ``head``：只问开头这段——账套组与对方档（同 CC 卡的顺序：账套 → 采购 / 销售组第一题对方档）；产品识别完先问它、再问自己的
    存货 / 物料追问，最后整份判定（12-14 用户：对方档是这张票的主档，排在存货之前）。``asked``：这几张票在前一段已答的题的键，
    整份判定时不再问（同一批里靠本批已答跳过，分两段问时要带过来）。

    没题：回 ``finished``（这一张直接出卡）；没在问别的：回第一题（``asking``）；正在问别的：排在后面（``queued``），轮到时再按那时的
    判定出题（前一张记住的答案可能让它不用再问）。"""
    backend = backend or _default()
    user = user or backend.user()
    state = _state(payload)
    batch = _batch(company, doc_ids, ref, heading, backend, head, asked)
    question = _first(batch, user, backend)
    if question is None:
        return _outcome(state, finished=[_summary(batch)])
    if state.get("current"):
        state["queue"].append(batch)
        return _outcome(state, status=QUEUED)
    batch["question"] = question
    state["current"] = batch
    return _outcome(state, [_render(batch, backend)])


# ── 作答 ─────────────────────────────────────────────────────────────────────


def _choose(state: Dict[str, Any], index: int, user, backend) -> Dict[str, Any]:
    """选中当前显示的第 ``index`` 个（从 0 起）：要另填数的选项先请用户打数字，其余直接作答。"""
    batch = state["current"]
    return _take(state, batch["shown"][index], batch["shown_labels"][index], user, backend)


def _take(state: Dict[str, Any], code: str, label: str, user, backend) -> Dict[str, Any]:
    """选中码 ``code``（按钮、编号或候选内唯一对上）：要另填数的选项（列着的或候选里的）先请用户打数字，其余直接作答。"""
    batch = state["current"]
    question = batch["question"]
    option = next((option for option in [*question["options"], *(question.get("pool") or ())] if option["code"] == code), None)
    if option is not None and option.get("entry"):
        return _outcome(state, [_entry_prompt(batch, option, backend)])
    return _answer(state, code, label, user, backend)


def _answer(state: Dict[str, Any], code: str, label: str, user, backend) -> Dict[str, Any]:
    """交 ``record``（``code`` 是选项码、「码:数」或自己填的字）；答错回原因并重问这一题；答对接下一题，这批问完接下一批。

    出题之后这一题从判定里没了（后台读回了主档、别处定了，D-136）：不再拿旧题重问——怎么答都是「已失效」。按账套选一次的设置
    （:data:`SETTING_KINDS`）人点的照记，不让自动取的那个悄悄顶掉；其余说一句已失效，照重判后的接着问 / 问完。"""
    batch = state["current"]
    question = batch["question"]
    found = backend.record(batch["company"], batch["doc_ids"], [{"key": question["key"], "value": code}])
    if found.get("refused") or found.get("errors"):
        reason = str(found.get("refused") or "") or backend.text(STALE_TEXT)
        fresh = found if found.get("errors") else backend.card(batch["company"], batch["doc_ids"])
        gone = question["key"] not in {item["key"] for item in c.items_of(fresh)}
        if gone and question["kind"] in SETTING_KINDS and question.get("subject"):
            found = backend.record_setting(batch["company"], batch["doc_ids"], question, code)
        if found.get("refused") or found.get("errors"):
            return _again(state, reason, fresh, gone, user, backend)
    batch["answers"].append({"key": question["key"], "kind": question["kind"], "title": question["title"],
                             "label": question["label"], "value": code, "value_label": label})
    batch["reading"] = _reading(found)
    following = _next(found, batch, backend)
    if following is not None:
        batch["question"] = following
        return _outcome(state, [_render(batch, backend)])
    return _advance(state, user, backend, [_summary(batch)], [], [])


def _again(state: Dict[str, Any], reason: str, fresh: Mapping[str, Any], gone: bool, user, backend) -> Dict[str, Any]:
    """没记下：先回原因。这一题还在（``fresh`` 是重判后的卡）就照此刻的选项重问；没了（``gone``）接着问剩下的，没有剩下的就算问完。"""
    batch = state["current"]
    said = {"type": "text", "text": reason}
    question = _next(fresh, batch, backend)
    if gone and question is None:
        batch["reading"] = _reading(fresh)
        return _advance(state, user, backend, [_summary(batch)], [], [said])
    if question is not None and (gone or question["key"] == batch["question"]["key"]):
        batch["question"] = question
    return _outcome(state, [said, _render(batch, backend)])


def _current(state: Dict[str, Any], params: Mapping[str, str], user, backend) -> Optional[Dict[str, Any]]:
    batch = state.get("current")
    if not batch or params.get("b") != batch["id"] or not backend.allowed(user, batch["company"]):
        return None
    return batch


def postback(payload: Dict[str, Any], data: str, user=None, backend=None) -> Dict[str, Any]:
    """快捷回复点回来：只认当前这一批（``b``）的当前这一题（``n`` 序号、``q`` 键）；「取消」认这一批即可。"""
    backend = backend or _default()
    user = user or backend.user()
    state = _state(payload)
    params = {key: values[0] for key, values in parse_qs(data or "").items()}
    batch = _current(state, params, user, backend)
    stale = _outcome(state, [{"type": "text", "text": backend.text(STALE_TEXT)}], status=STALE)
    if batch is None or params.get("a") != ACTION:
        return stale
    if params.get("c"):
        return _advance(state, user, backend, [], [_summary(batch)], [])
    if params.get("n") != str(batch.get("seq")) or params.get("q") != batch["question"]["key"]:
        return stale
    try:
        index = int(params.get("k", ""))
    except ValueError:
        return stale
    if not 0 <= index < len(batch.get("shown") or ()):
        return stale
    return _choose(state, index, user, backend)


def text(payload: Dict[str, Any], message: str, user=None, backend=None) -> Optional[Dict[str, Any]]:
    """答题中收到的文字：打编号 = 选正文列出的那一个；搜索题打名称或编码 = 去搜（服务端分页）；别的回没找到并重问。
    没有题在等答回 None（产品照自己的流程处理）。"""
    if not asking(payload):
        return None
    backend = backend or _default()
    user = user or backend.user()
    state = _state(payload)
    batch = state["current"]
    if not backend.allowed(user, batch["company"]):
        return None
    wanted = " ".join(str(message or "").split())[:TEXT_MAX]
    question = batch["question"]
    entry = batch.get("entry")
    if entry:
        found = number(entry["entry"], wanted)
        if found is None:  # 读不懂 / 不在范围：当场再问这个数
            option = {"code": entry["code"], "label": entry["label"], "entry": entry["entry"]}
            return _outcome(state, [_entry_prompt(batch, option, backend)])
        return _answer(state, f"{entry['code']}:{found}", f"{entry['label']} {found}", user, backend)
    shown = batch.get("shown") or []
    # 按钮没带编号、又请人打编码的搜索题（对方档，按历史推荐的那一个是按钮）：打的数字是编码，不当序号；「001」这种，带编号的、搜出来的列表里
    # 也不是序号
    coded = question.get("search") and question.get("kind") == "party" and (
        wanted.startswith("0") or not batch.get("found") and not batch.get("numbered"))
    if (wanted.isdigit() and 1 <= int(wanted) <= len(shown) and not batch.get("typing") and not coded
            and (batch.get("numbered") or not question.get("free"))):
        return _choose(state, int(wanted) - 1, user, backend)
    if question.get("free") and wanted and question.get("pool"):
        # 选项多于 12 个的可自填题：打的字先在全部选项里按编码 / 名称完全对上（不分大小写），对上就是那个选项
        folded = wanted.casefold()
        hit = [row for row in question["pool"]
               if folded in {str(row.get(field) or "").casefold() for field in ("code", "ref", "label", "full")}]
        if len(hit) == 1:
            return _take(state, hit[0]["code"], hit[0]["label"], user, backend)
    if question.get("free") and wanted:  # 可自己填的题：打的字原样作答（同 CC 引导卡「其他」）
        return _answer(state, wanted[:c.VALUE_MAX], wanted[:c.VALUE_MAX], user, backend)
    if question["search"] == CANDIDATES and wanted:
        hits = text_search.found(question.get("pool") or (), wanted, lambda row: (row.get("code"), row.get("ref"), row.get("label"), row.get("full")))
        rows = [{"code": hit.row["code"], "name": hit.row["label"], **({"ref": hit.row["ref"]} if "ref" in hit.row else {})} for hit in hits]
        if text_search.only(hits) and (pick.sure(wanted) or wanted.casefold() in (str(rows[0]["code"]).casefold(), c.shown_code(rows[0]).casefold())):  # 唯一对上就选上
            return _take(state, rows[0]["code"], rows[0]["name"], user, backend)
        if rows:  # 多于 12 个：列前 12 个、末行请多输入几个字（候选全在，打得更准就找得到，不截断）
            return _outcome(state, [_results(batch, rows[:MAX_CHOICES], len(rows) > MAX_CHOICES, backend, text_search.similar(hits))])
    elif question["search"] and wanted:
        doc_id = (question["docs"] or batch["doc_ids"])[0]
        found = backend.search(batch["company"], doc_id, question["search"], wanted, 0, MAX_CHOICES)
        rows = [row for row in found.get("options") or () if row.get("code")][:MAX_CHOICES]
        if rows:
            return _outcome(state, [_results(batch, rows, bool(found.get("more")), backend, bool(found.get("similar")))])
    miss = {"type": "text", "text": backend.text(NO_MATCH).replace("{0}", wanted[:40])}
    return _outcome(state, [miss, _render(batch, backend)])


def _default():
    from pearnly_core.write_precheck import line_backend

    return line_backend.BACKEND


__all__ = ["ACTION", "ASKING", "HEAD_KINDS", "DATA_MAX", "IDLE", "KEY", "MAX_CHOICES", "QUEUED", "STALE", "askable", "asking", "enqueue", "is_step",
           "number", "pending", "postback", "settled", "stop", "text"]
