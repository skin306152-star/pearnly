"""引导卡：由后台出题的一张卡（CC 引导式录入第 1 期，多产品共用，纯函数；评估 ``docs/work/2026-11-12-cc-guided-entry.md`` 6.2、12 节）。

输入是 :func:`contracts.merge` 合成的卡片（产品按 ``express_rules.push.choices.resolve(guided=True)`` 逐张判好、交给 ``merge``），
输出是页面直接渲染、直接作答的题目；模型不出业务题、不拼选项、不映射编码。

三档（用户 11-12 批准）：

- **已定**（:data:`contracts.DECIDED` 状态、且不是「做不做」类）：不问，收进 ``decided``（「已定 N 项」可展开改）；
- **怎么录**（:data:`HOW`）：推荐项排第一、标 ``recommended``、``preselected`` 给值，但**要用户点了才算**；
- **做不做**（:data:`WHETHER`，:data:`WHETHER_KINDS`）：不预选、不标推荐，必须明选；后台给了值也照问。

「卡上没点过的预选项不生效」：:func:`held_back` / :func:`writable` 把没答的 HOW 题与 OPEN 题同样算留下（共用的
``contracts.held_back`` 是「预选没答照写」的旧口径，LINE 一键确认、网页待处理仍用它）。

文字由服务端按本轮语言出：这里每题给 ``title_key`` + ``title_params``、每个固定值选项给 ``label_key``，接口层按产品术语表翻译
（同一组键四语齐全）；选项是主档（对方档、存货、科目、仓）的照带 ``name``。

不依赖 Frappe、不读库、不做 IO。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping

from pearnly_core.write_precheck import contracts as c

DECIDED, HOW, WHETHER = "decided", "how", "whether"
TIERS = (DECIDED, HOW, WHETHER)
# 「做不做」：录不录、按哪种业务录、写哪本账套、明细对不上怎么录、出库没有成本基础怎么录（覆盖表 D-2 不预选）
WHETHER_KINDS = frozenset({"document_policy", "direction", "account_set", "current_book", "detail", "cost_basis"})
NEW_OPTION_KEY = "guide.option.new"
# 允许用户在「其他」里自己填的题（卡上每题末尾那一行「其他」只在这些题出）：值不是从主档里选的（例：出库没有成本基础时填单位成本）。
# 选项来自主档、不许自造的题（对方、物料、科目、仓……）不出
FREE_KINDS = c.FREE_KINDS  # 定义在 contracts（共用记答 expand 也认自填值）
VERSION = 1


def tier_of(item: Mapping[str, Any]) -> str:
    if item.get("kind") in WHETHER_KINDS:
        return WHETHER
    return DECIDED if item.get("state") == c.DECIDED else HOW


def _option(kind: str, option: Mapping[str, Any], recommend: bool, source: str = "", ledger: str = "") -> Dict[str, Any]:
    """一个选项。说明行（卡上选项名下面那行灰字）：产品给了 ``note`` 照带；没给时给文字键，接口层按本轮语言翻、翻得到的第一个用上——
    推荐项是推荐来由（``guide.why.<类>.<来源>`` → ``guide.why.<来源>``），其余是这个选项是什么（``guide.desc.<类>.<码>``）。
    「新建」说的是建在哪个账本里：账本不是 Express 的（``ledger``）用它自己那一句 ``guide.desc.<类>.__new__.<账本>``，没有那一句就不出说明行。"""
    code = str(option.get("code") or "")
    out: Dict[str, Any] = {"code": code}
    if recommend and option.get("recommended"):
        out["recommended"] = True
    if option.get("hint"):
        out["hint"] = True  # 历史推荐：只标「推荐」、不选中（用户 12-17 存货题「保留推荐但不预选」）
    if not option.get("note"):
        keys = [f"guide.why.{kind}.{source}", f"guide.why.{source}"] if out.get("recommended") and source else []
        keys.append(f"guide.desc.{kind}.{code}.{ledger}" if ledger and code == c.NEW_ITEM else f"guide.desc.{kind}.{code}")
        out["note_keys"] = keys
    for field in ("name", "branch", "note"):
        if option.get(field):
            out[field] = option[field]
    if isinstance(option.get("entry"), Mapping):
        out["entry"] = dict(option["entry"])  # 选它还要填一个数（填换算、填单位成本）：页面出一格数字，交「码:数」
    if code == "__new__":
        out["label_key"] = NEW_OPTION_KEY
    elif not option.get("name"):
        out["label_key"] = f"guide.option.{kind}.{code}"
    return out


def _title_key(item: Mapping[str, Any]) -> str:
    """题目的词条：对方档按方向叫 Express 的栏名「客户编号 / 供应商编号」（12-14 用户同意），其余 ``guide.q.<类>``。"""
    if item.get("kind") == "party":
        return "guide.q.customer" if item.get("direction") == "sales" or str(item.get("subject") or "").startswith("sales|") \
            else "guide.q.supplier"
    if item.get("kind") == "pay_method":
        return "choice.ask.payment"  # 账套里的哪种付款方式（12-24 D-56）：与网页弹窗同一个题名
    return f"guide.q.{item['kind']}"


# 有题目上下文时题名用的词条（`choice.ask.<类>`，四语在共用层术语表；ERP 的存货叫物料 ``erp_item``）
ASK_TITLES = frozenset({"customer", "supplier", "item", "erp_item", "account", "payment", "location", "unit", "department", "receipt"})


def _question(item: Mapping[str, Any]) -> Dict[str, Any]:
    tier = tier_of(item)
    recommend = tier == HOW
    options = [_option(item["kind"], option, recommend, str(item.get("source") or ""), str(item.get(c.LEDGER) or "")) for option in item.get("options") or ()]
    if not recommend:
        # 「做不做」：照原顺序列，不把后台给的值顶到第一个
        order = {str(option.get("code") or ""): index for index, option in enumerate(item.get("options") or ())}
        options.sort(key=lambda option: order.get(option["code"], 0))
    question = {"key": item["key"], "kind": item["kind"], "group": item["group"], "tier": tier,
                "title_key": item.get("title_key") or _title_key(item), "title_params": {"label": c.shown_label(item),
                                                                       "count": len(item.get("docs") or ())},
                "docs": list(item.get("docs") or ()), "count": len(item.get("docs") or ()),
                "options": options, "preselected": item.get("value") or "" if recommend else "",
                "remember": bool(item.get("remember")), "free": item["kind"] in FREE_KINDS}
    if item.get("search"):
        question["search"] = item["search"]
    if item.get(c.NO_NEGALLOW):
        question[c.NO_NEGALLOW] = True  # 「新建」下面不出「允许负库存」（MR.ERP、没接账本，12-18）
    if item.get("when"):
        question["when"] = dict(item["when"])
    context = item.get("context")
    if context:
        # 哪张票、哪一行、问什么、管多久（提问重做 12-16）：题名直说「选择商品 / 客户 / 供应商…」（产品自己给了标题的照它），
        # 其余几格交各入口照摆
        question["context"] = dict(context)
        if not item.get("title_key") and context.get("ask") in ASK_TITLES:
            question["title_key"] = f"choice.ask.{context['ask']}"
    if item.get("drives"):
        question["drives"] = True
    return question


def _after_what_they_need(questions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """带 ``when`` 的题排在它等的那题（等几题的，最后那题）后面（卡片按组内状态排，带预选的科目题会排到还没定的物料题前面）；
    其余顺序不动。"""
    keys = {question["key"] for question in questions}
    needs = {question["key"]: {key for key in c.when_keys(question.get("when")) if key in keys and key != question["key"]}
             for question in questions}
    out: List[Dict[str, Any]] = []
    done: set = set()
    todo = [question for question in questions if not needs[question["key"]]][::-1]
    while todo:
        question = todo.pop()
        out.append(question)
        done.add(question["key"])
        todo.extend([other for other in questions if question["key"] in needs[other["key"]] and needs[other["key"]] <= done][::-1])
    return out if len(out) == len(questions) else questions   # 互相等的（产品写错）照原样


def build(card: Mapping[str, Any]) -> Dict[str, Any]:
    """卡片 → 引导卡 ``{version, questions, decided, facts, targets, counts}``。

    ``questions`` 照卡片的分组与组内顺序（未定 → 预选），每题 ``{key, kind, group, tier, title_key, title_params, docs, count,
    options, preselected, remember, search?, when?}``；``decided`` 每项 ``{key, kind, group, label, value, value_label, source,
    source_key}``；``facts`` 是结果不明 / 写不了 / 等电脑的单（只列事实，不出题）。"""
    questions: List[Dict[str, Any]] = []
    decided: List[Dict[str, Any]] = []
    for item in c.items_of(card):
        if tier_of(item) == DECIDED:
            decided.append({"key": item["key"], "kind": item["kind"], "group": item["group"], "label": item.get("label") or "",
                            "value": item.get("value") or "", "value_label": item.get("value_label") or "",
                            "source": item.get("source") or "", "source_key": f"guide.source.{item.get('source') or ''}",
                            "docs": list(item.get("docs") or ()),
                            # 「已定 N 项」展开可改：有小列表的带上选项（同题目的选项写法，不标推荐）
                            **({"options": [_option(item["kind"], option, False) for option in item["options"]]}
                               if item.get("options") else {})})
        else:
            questions.append(_question(item))
    questions = _after_what_they_need(questions)
    return {"version": VERSION, "questions": questions, "decided": decided,
            "facts": {"unknown": list(card.get("unknown") or ()), "not_writable": list(card.get("not_writable") or ()),
                      "waiting": list(card.get("waiting") or ())},
            "targets": list(card.get("targets") or ()),
            "counts": {"questions": len(questions), "decided": len(decided)}}


def needs_card(guide: Mapping[str, Any]) -> bool:
    """要不要投引导卡：有题，或有结果不明的单（要人核对）。全部已定就不出卡。"""
    return bool(guide.get("questions")) or bool((guide.get("facts") or {}).get("unknown"))


def _answered(answers) -> set:
    return {(str(a.get("key") or ""), str(a.get("doc_id") or "").strip()) for a in answers or ()
            if isinstance(a, Mapping) and str(a.get("value") or "").strip()}


def held_back(card: Mapping[str, Any], answers: Iterable[Mapping[str, Any]] = ()) -> List[str]:
    """引导卡口径：没答的题（未定、预选、「做不做」类都算）它的单留下；已定（非「做不做」类）不用答。"""
    answers = list(answers or ())
    answered = _answered(answers)
    by_key = {item["key"]: item for item in c.items_of(card)}
    held: List[str] = []
    for item in c.items_of(card):
        if tier_of(item) == DECIDED or (item["key"], "") in answered or not c.applies(item, by_key, answers):
            continue
        held.extend(doc_id for doc_id in item["docs"] if doc_id not in held and (item["key"], doc_id) not in answered)
    return held


def writable(card: Mapping[str, Any], answers: Iterable[Mapping[str, Any]] = ()) -> List[str]:
    """答完这些后照写的单（判过的单去掉留下的）。"""
    held = set(held_back(card, answers))
    docs: List[str] = list(card.get("ready") or ())
    for item in c.items_of(card):
        docs.extend(doc_id for doc_id in item["docs"] if doc_id not in docs)
    return [doc_id for doc_id in docs if doc_id not in held]


__all__ = ["DECIDED", "FREE_KINDS", "HOW", "NEW_OPTION_KEY", "TIERS", "VERSION", "WHETHER", "WHETHER_KINDS", "build", "held_back",
           "needs_card", "tier_of", "writable"]
