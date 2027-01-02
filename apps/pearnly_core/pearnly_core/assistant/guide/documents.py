"""引导的 documents 出题源：按单据办的业务（采购、销售）怎么问、怎么复核、确定之后怎么分叉（多产品共用；约定
「引导式-documents源-约定-11-16」，总设计 2.4 / 2.5）。

两产品、直写 / 代录、点菜单 / 打字**同一套**：

1. 出卡与记答（第 1 期 ``pearnly_guide`` 那张卡，原样搬来，打字路径 ``assistant.guide_tool`` 与引导运行都调这里）：
   :func:`card_for` 按写账前置判定（``write_precheck.api.card``）出题，``write_precheck.guide.build`` 分三档，卡前加「本对话账套」
   与「业务对不上」两题，按本轮语言翻好；:func:`check_answers` 核答案（键在卡上、值在选项里）；:func:`record` 记下
   （账套 ``ledger.choose(by="guide")``，只设本对话、业务题本地判、其余 ``write_precheck.api.record(guided=True)``：卡上没点过的预选不生效）。
2. 引导运行里的一次（``guide.run`` 按声明的 ``source`` 分到这里）：交文件（声明唯一那步 ``file``）→ 产品 ``intake`` 交识别 →
   产品 ``uploads`` 报识别到哪 → 题卡（1）→ 复核（产品 ``review`` / ``edit``，票面形状照 ``write_precheck.review``）→ 确定 →
   结果（产品 ``result``）。阶段由记录现算（:func:`stage`），读的时候不写库（GET 不提交）。
3. 确定（:func:`confirm`）：同意凭证是本人在页面上点的这一下（``guide:<运行>:<版本>``）；放行走写入计划同一份代码
   （``write_plan.from_page``：逐张重算判定、只写判定可写的）；**之后按会话模式分叉**——直写调声明的 ``confirm``（产品提交 / 推送），
   代录交 ``express_operator.api.hand_in``（声明不分叉，总设计 2.5）。

产品函数签名（声明点名，``ctx`` 同引擎）::

    intake(ctx, file_ids) -> {"batches": [..], "refused"?: {文件: 原因码}}
    uploads(ctx, batches) -> {"files": [{batch, state, reason?}], "doc_ids": [..], "wait": bool}
    review(ctx, doc_ids) -> {"rows": [{doc_id, version, face, marks, cells, blocking}],
                             "choices"?: {票面格: {label, options: [{code, name}]}}}   # 从清单里选的格（例：ERP 的部门）；行的 face 带着它才出
    edit(ctx, doc_id, field, value) -> 改后的一行 | {"refused": 原因码}
    confirm(ctx, doc_ids, consent) -> {"status", "docs": [{doc_id, status, reason?, reason_text?}]}
    result(ctx, doc_ids) -> {"rows": [{doc_id, status, docnum?, reason_text?}], "wait": bool}
"""
from __future__ import annotations

import functools
import hashlib
import json
import re
from typing import Any, Dict, List, Mapping

import frappe
from frappe import _

from pearnly_core.assistant import guided
from pearnly_core.express_rules.push import new_item_negallow
from pearnly_core.line_ui import more as line_more
from pearnly_core.write_precheck import api as precheck_api
from pearnly_core.write_precheck import contracts as card_contracts
from pearnly_core.write_precheck import guide
from pearnly_core.write_precheck import review as review_card

FILE_KEY = "documents"          # 声明里交文件那一步的 key（documents 声明只列这一步）
FILES, READING, ASKING, REVIEW = "files", "reading", "asking", "review"
FILL = "fill"                   # 交进来的单先填票面（手工新建的空白票、修改单据）：复核卡就地填好、确定后才出判定卡（:func:`stage`）
NEXT = "next"                   # 填完票面那一下确定：不写，接着出判定卡（`run._confirm_documents` 认它，回到开着的状态）
LEDGER_PREFIX = "ledger|"
COMPANY_NEEDED = "company_needed"   # 交文件时对话还没有公司（拒收码，`guide.refused.company_needed`）
MISMATCH_PREFIX = "business|"
FOLLOW, SKIP = "follow", "skip"
BLOCKING = "blocking"           # 复核里有写不进账本的格（单号空、日期不是日期、金额不是数字）：这一张这次不写
LEDGER_NEEDED = "ledger_needed"  # 产品判「本对话账套未定」的原因码（ERP `express.conversation`、Cowork `write_scope`）：卡上问账套题
CONNECT = "connect"             # 原因要人去连接 / 授权账套（`stop_exits` 归为 company_link 的码，例如没有账套）：页面给连接入口


def in_conversation(fn):
    """引导运行里的一步（``fn(guide_decl, doc, ctx, ...)``）在这次引导的那段对话里做（`assistant.guided.within`）：写账判定与写入
    都按引导口径（没点过的预选不生效、判不出的出题）。页面接口（看卡、作答、改一格、确定、搜索）不是工具调用，不进对话就走网页口径——
    卡上判「可写」不出题，确定后在对话里推送却要人选（11-23 Cowork 直写销售：付款方式、收入科目被跳过）。"""
    @functools.wraps(fn)
    def wrapped(guide_decl, doc, ctx, *args, **kwargs):
        with guided.within(str((ctx or {}).get("session") or "")):
            return fn(guide_decl, doc, ctx, *args, **kwargs)
    return wrapped


class AnswerError(ValueError):
    """答案对不上卡（键不在卡上、值不在选项里）：不记、不占卡，页面可以重答。"""


NOT_ON_CARD, NOT_OFFERED = "answer not on the card", "value not offered"
STALE_ANSWERS = frozenset({NOT_ON_CARD, NOT_OFFERED})   # 卡在出题之后变了才会这样（:func:`answer` 回「卡变了」）


# ── 文字 ─────────────────────────────────────────────────────────────────────


def _text(key: str, params: Mapping[str, Any]) -> str:
    """按本轮语言翻一个引导卡词条；``{label}`` / ``{count}`` 换成参数。没有译文（_() 原样回键）时回空，调用方用兜底。"""
    found = _(key)
    if found == key:
        return ""
    for name, value in (params or {}).items():
        found = found.replace("{" + name + "}", str(value))
    return found


def _option_label(kind, option) -> str:
    """选项上的字。对方档照网页弹窗与 Express 里看到的「编号 · 名称 · 分店」（提问重做 12-16：同税号几个档名称常一样，只写名称
    分不出）；其余有名称写名称，固定值按词条，都没有写编码。"""
    code, name = str(option.get("code") or ""), str(option.get("name") or "")
    if kind == "party" and name and code and code != "__new__":
        branch = str(option.get("branch") or "")
        return " · ".join(part for part in (card_contracts.shown_code(option), name, branch if branch and branch != "00000" else "") if part)
    return name or _text(option.get("label_key") or "", {}) or code


def _option_labels(kind, options) -> None:
    """选项的名字（题目与「已定」同一份翻法，`_option_label`）。"""
    for option in options or ():
        option["label"] = _option_label(kind, option)


def _translate(built: Dict[str, Any]) -> Dict[str, Any]:
    for question in built["questions"]:
        params = question.get("title_params") or {}
        question["title"] = _text(question["title_key"], params) or str(params.get("label") or "")
        if question.get("context"):
            # 题下那一行与原件（提问重做 12-16）：对方 · 数量 × 单价 · 管多久，同 LINE、网页
            from pearnly_core.express_rules.push.question_context import detail, prompt

            question["detail"] = detail(question["context"], str(question.get("kind") or ""), lambda key: _text(key, {}))
            # 描述句（用户 12-17）：卡片左上角放它、取代题名；题名仍留在 ``title``（答过收起那一行用）
            said = prompt(question["context"], lambda key: _text(key, {}))
            if said:
                question["prompt"] = said
            original = str((question["context"].get("doc") or {}).get("original") or "")
            if original:
                question["original"] = {"url": original, "label": _text("intake.nav.original", {})}
        for option in question.get("options") or ():
            option["label"] = _option_label(question.get("kind"), option)
            if not option.get("note"):
                # 说明行：推荐来由 / 这个选项是什么（文字键按顺序，翻得到的第一个）；都没有就不出说明行
                found = next((text for text in (_text(key, {}) for key in option.get("note_keys") or ()) if text), "")
                if found:
                    option["note"] = found
            option.pop("note_keys", None)
    for item in built["decided"]:
        item["source_label"] = _text(item.get("source_key") or "", {})
        # 「已定」的值名称与题目选项同一份翻法（12-18 真机：付款方式「已定」露出原值 credit，题目上是「赊购」）
        _option_labels(item.get("kind"), item.get("options"))
        if not item.get("value_label") and item.get("value"):
            found = next((option for option in item.get("options") or () if option.get("code") == item["value"]), None)
            shown = (found or {}).get("label") or _text(f"guide.option.{item['kind']}.{item['value']}", {})
            if shown and shown != item["value"]:
                item["value_label"] = shown
        item["title"] = _text(item.get("title_key") or f"guide.q.{item['kind']}", {"label": item.get("label") or "",
                                                          "count": len(item.get("docs") or ())}) or item.get("label") or ""
    return built


def translated(questions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """卡片之外出的题（代录自己的题）按本轮语言翻好。"""
    return _translate({"questions": questions, "decided": []})["questions"]


def reason_text(code: str) -> str:
    """留下 / 不收的原因码 → 按本轮语言的一句（共用原因表 `guide.reasons.text`）；没有现成说法回空（页面只显示状态，不按码造字）。"""
    from pearnly_core.assistant.guide import reasons

    return reasons.text(code)


# ── 卡前两题 ─────────────────────────────────────────────────────────────────


LEDGER_REFS = 3   # 账套题下面最多写几张票号，其余写「+N」


def ledger_question(session: str, doc_ids: List[str], unsure: List[str] = (), refs: Mapping[str, str] | None = None) -> Dict[str, Any] | None:
    """本对话账套还没定：卡最前面一道「做不做」题（A 线接缝约定，docs/work/2026-11-12-cc-book-identity.md「账套题改由引导卡承担」）。
    候选就是共用层 ``ledger.view`` 那一份（同右栏、同 pearnly_conversation_ledger），不预选；已定、或产品没有本对话账套的不出。
    ``unsure``：产品判成「未定」的那几张——账套是系统自动摆上的、按这几张的日期该用的不是它（`ledger.fits`，D-315）：照样出，答了就是人选的；
    只有其中几张的，题下写出是哪几张（``refs``：单据 → 票号）。"""
    if not session:
        return None
    from pearnly_core.assistant import ledger

    try:
        found = ledger.view(session)
    except frappe.DoesNotExistError:
        return None
    if found.get("current") and not (unsure and found.get("placed")) or not found.get("options"):
        return None
    named = []
    if found.get("current"):
        named = [str((refs or {}).get(doc_id) or "") for doc_id in unsure] if set(unsure) != set(doc_ids) else []
        doc_ids = list(unsure)
    named = [ref for ref in named if ref]
    detail = " · ".join([*named[:LEDGER_REFS], *([f"+{len(named) - LEDGER_REFS}"] if len(named) > LEDGER_REFS else [])])
    options = [{"code": item["id"], "name": item.get("label") or item["id"],
                **({"note": _text("guide.why.covers", {})} if item.get("covers") and _text("guide.why.covers", {}) else {})}
               for item in found["options"]]
    return {"key": LEDGER_PREFIX + session, "kind": "account_set", "group": "book", "tier": "whether",
            "title_key": "guide.q.account_set", "title_params": {"count": len(doc_ids)}, "docs": list(doc_ids),
            "count": len(doc_ids), "options": options, "preselected": "", "remember": False, "free": False, **({"detail": detail} if detail else {})}


def books_answered(given: Mapping[str, Any]) -> List[str]:
    """交来的答案里账套题选的那本（没答回空表）。"""
    rows = given.get("answers") if isinstance(given, Mapping) else None
    return [str(row.get("value") or "") for row in (rows if isinstance(rows, list) else ())
            if isinstance(row, Mapping) and str(row.get("key") or "").startswith(LEDGER_PREFIX)]


def _side(direction: str) -> str:
    return "sales" if direction == "sales" else "purchase" if direction in ("purchase", "expense") else ""


def mismatch_question(found: Dict[str, Any], business: str) -> Dict[str, Any] | None:
    """选了采购却传了销售票（或反过来，评估 6.3 第 2 行）：这几张一道「做不做」类的题，不预选——按票面写入 / 不写入。
    没选业务、收款、或方向判不出的不出。（方案里的「按另一种业务录」要产品能强制改方向，两产品还没有，不出这一项）"""
    if business not in ("purchase", "sales"):
        return None
    docs = [doc for doc, direction in (found.get("directions") or {}).items()
            if _side(direction) and _side(direction) != business]
    if not docs:
        return None
    other = "sales" if business == "purchase" else "purchase"
    params = {"count": len(docs), "label": _text(f"guide.option.direction.{other}", {}) or other}
    return {"key": MISMATCH_PREFIX + other, "kind": "direction", "group": "book", "tier": "whether",
            "title_key": "guide.q.business_mismatch", "title_params": params, "docs": docs, "count": len(docs),
            "options": [{"code": FOLLOW, "label_key": f"guide.option.business.{FOLLOW}"},
                        {"code": SKIP, "label_key": f"guide.option.business.{SKIP}"}],
            "preselected": "", "remember": False, "free": False}


# ── 出卡、核答、记答（打字路径与引导运行共用）────────────────────────────────


def card_for(company: str, doc_ids: List[str], session: str, business: str, hint: str = "",
             mismatch_answered: bool = False, answers=None) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """这批单的引导卡：(判定原样, 翻好的卡)。卡的每题带 ``input: choice``（引擎九种输入之一）。``mismatch_answered``：
    这次引导里「业务对不上」已经答过，不再出。``answers``：卡上的暂答 ``[{key, value, doc_id?}]``（还没交，:func:`assumed_card`）。"""
    with guided.within(session):  # 出题与之后的记答案、开始前判定、写账同一口径（引导口径）
        found = assumed_card(company, doc_ids, hint, answers)
    built = guide.build(found)
    mismatch = None if mismatch_answered else mismatch_question(found, business)
    if mismatch:
        built["questions"].insert(0, mismatch)
        built["counts"]["questions"] += 1
    unsure = [fact for fact in found.get(card_contracts.NOT_WRITABLE) or () if _ledger_needed(fact)]
    book = ledger_question(session, doc_ids, [str(fact.get("doc_id")) for fact in unsure],
                           {str(fact.get("doc_id")): str(fact.get("ref") or "") for fact in unsure})
    if book:
        built["questions"].insert(0, book)
        built["counts"]["questions"] += 1
        # 「未选账套」写不了的事实就是这道题：同一件事卡上只说一次（12-05）
        facts = built.get("facts") or {}
        if facts.get(card_contracts.NOT_WRITABLE):
            facts[card_contracts.NOT_WRITABLE] = [fact for fact in facts[card_contracts.NOT_WRITABLE]
                                                  if not _ledger_needed(fact)]
    _show_recommended(found, built)
    for question in built["questions"]:
        question.setdefault("input", "choice")
    # 写不了、要人去连接账套的（没有账套这类）：卡上给「连接」入口——打字开的卡（`guide_tool`）与引导运行的卡（:func:`view`）
    # 同在这里定，不各判一次（12-05：原来只在引导运行的卡上加，打字开的卡没有）
    connect = connect_reasons(found, doc_ids)
    if connect:
        built["act"], built["act_reasons"] = CONNECT, connect
    return found, _translate(built)


ASSUME_PASSES = 3   # 暂答按依赖逐轮展开的上限：源题 → 依赖题 → 依赖题的依赖题（ERP 物料 → 存货对照 → 允许负库存），再多照交了再出


def assumed_card(company: str, doc_ids: List[str], hint: str = "", answers=None) -> Dict[str, Any]:
    """按卡上的暂答判这批单（车 2「开始前一次判全」，12-18）：先照已记下的判，卡上答了的产品题（账套、业务对不上、代录自己的题不在
    其中）展开到每张单当 ``assume`` 交产品再判，判出新题、新题也答了的再判一轮，直到展开不再变（最多 :data:`ASSUME_PASSES` 轮）。
    带 ``_assume`` 回（同 `write_precheck.api.record` 的 ``assume``：记答案要对着同一张卡核）。暂答不记、不写。"""
    found = first = precheck_api.card(company, doc_ids, hint)
    base = [item["key"] for item in card_contracts.items_of(found)]
    rows = [row for row in answers or () if isinstance(row, Mapping) and not str(row.get("key") or "").startswith(
        (LEDGER_PREFIX, MISMATCH_PREFIX, "operator-"))]
    assume: Dict[str, List[Dict[str, Any]]] = {}
    # 按暂答判就掉出这张卡的单（:func:`_fell_out`）：退回上一轮它还看项时的暂答（``good``，第一轮就掉出的不按暂答判），之后不再展开；
    # 题照那时的样子留在卡上（依赖题的答案让它写不了时，依赖题也还在），答案照收照记
    kept: set = set()
    good: Dict[str, List[Dict[str, Any]]] = {}
    for _pass in range(ASSUME_PASSES if rows else 0):
        keys = {item["key"] for item in card_contracts.items_of(found)}
        expanded, _errors = card_contracts.expand(found, [row for row in rows if str(row.get("key") or "") in keys])
        expanded = {doc_id: [{"kind": item["kind"], "subject": item["subject"], "value": item["value"]} for item in items]
                    for doc_id, items in expanded.items() if items and doc_id not in kept}
        expanded.update({doc_id: good[doc_id] for doc_id in kept if doc_id in good})
        if expanded == assume:
            break
        assume = expanded
        found = precheck_api.card(company, doc_ids, hint, assume) if assume else first
        fell = _fell_out(first, found, rows, assume)
        if fell:
            kept |= fell
            assume = {doc_id: good[doc_id] if doc_id in fell else items for doc_id, items in assume.items()
                      if doc_id not in fell or doc_id in good}
            found = precheck_api.card(company, doc_ids, hint, assume) if assume else first
        good.update({doc_id: items for doc_id, items in assume.items() if doc_id not in fell})
    if assume:
        # 没按暂答时就有的项（:func:`answer` 记「问过」只记它们与真答了的：按暂答才冒出来、这次没答的依赖题下一轮照问，不当问过留下）
        found["_assume"], found["_base"] = assume, base
    return found


def _fell_out(first: Mapping[str, Any], found: Mapping[str, Any], rows: List[Mapping[str, Any]], assume) -> set:
    """按暂答判，就从「看它的项」变成写不了 / 等电脑 / 待核、卡上答过的题跟着撤掉的单（D-111，12-25 真机：没读到供应商的采购票，
    答了仓库就判成写不了、仓库题撤掉，点了甲甲的题消失、点了乙甲又回来，交上去这条答案「对不上此刻的卡」一条不记，永远交不了）。
    这几张不按暂答判：答过的题留在卡上、照记，记下以后正式判出原因，复核卡上按原因留下。按暂答照旧看项的单（依赖题同卡补出）不在内。"""
    stopped = {str(fact.get("doc_id") or "") for state in (card_contracts.NOT_WRITABLE, card_contracts.WAITING, card_contracts.UNKNOWN)
               for fact in found.get(state) or ()}
    shown = {(item["key"], doc_id) for item in card_contracts.items_of(found) for doc_id in item.get("docs") or ()}
    given = {(str(row.get("key") or ""), str(row.get("doc_id") or "")) for row in rows}
    out = set()
    for item in card_contracts.items_of(first):
        for doc_id in item.get("docs") or ():
            if doc_id in assume and doc_id in stopped and (item["key"], doc_id) not in shown \
                    and ((item["key"], "") in given or (item["key"], doc_id) in given):
                out.add(doc_id)
    return out


def _show_recommended(found: Mapping[str, Any], built: Dict[str, Any]) -> None:
    """大列表题（带服务端搜索的物料、科目，``options`` 空）把推荐的那一项放进选项排第一、标推荐（同 LINE 出题 `line_ask`）：
    原来卡上只画「其他」，推荐的「新建」、推荐科目要点开搜索才看得到（12-03 测试机）。不默认选中，要用户点。"""
    items = {item["key"]: item for item in card_contracts.items_of(found)}
    for question in built["questions"]:
        value = str(question.get("preselected") or "")
        if not value or not question.get("search") or value in {str(o.get("code") or "") for o in question.get("options") or ()}:
            continue
        item = items.get(question["key"]) or {}
        shown = guide._option(str(question.get("kind") or ""), {"code": value, "name": item.get("value_label") or "",
                                                                 "recommended": True}, True, str(item.get("source") or ""))
        question["options"] = [shown, *(question.get("options") or ())]


def proposals(found: Mapping[str, Any], docs: List[str]) -> List[Dict[str, str]]:
    """这几张单照预选写的项（预选、没人点；共用契约 `contracts.held_back` 的旧口径照预选判可写：写入计划、代录交单的
    ``agreed_answers``、网页待处理）：``[{key, title, value, label, why}]``，题目、预选值的说法与依据都按本轮语言（同引导卡的
    翻法：推荐项的依据是选项的 ``note``，没有时 ``guide.why.<类>.<来源>`` → ``guide.why.<来源>``）。确认前卡上逐项列出（12-04 ②）。"""
    keep = set(docs or ())
    built = guide.build(found)
    _show_recommended(found, built)
    out = []
    for question in _translate(built)["questions"]:
        value = str(question.get("preselected") or "")
        if question.get("tier") != guide.HOW or not value or not keep & set(question.get("docs") or ()):
            continue
        option = next((row for row in question.get("options") or () if str(row.get("code") or "") == value), {})
        out.append({"key": question["key"], "title": question.get("title") or "", "value": value,
                    "label": str(option.get("label") or value), "why": str(option.get("note") or "")})
    return out


def needs_card(built: Mapping[str, Any]) -> bool:
    return guide.needs_card(built)


def check_answers(card: Mapping[str, Any], answers) -> List[Dict[str, str]]:
    """页面交来的答案 ``[{key, value, doc_id?}]`` 核对卡片：键要在卡上（题或已定项），值要在选项里（有选项且不是搜索的题）。"""
    if isinstance(answers, dict):
        answers = answers.get("answers")
    if not isinstance(answers, list) or len(answers) > card_contracts.MAX_ANSWERS:
        raise AnswerError("answers must be a list")
    by_key = {q["key"]: q for q in card.get("questions") or ()}
    by_key.update({d["key"]: d for d in card.get("decided") or ()})
    out = []
    for answer in answers:
        if not isinstance(answer, dict):
            raise AnswerError("bad answer")
        key, value = str(answer.get("key") or ""), str(answer.get("value") or "").strip()
        item = by_key.get(key)
        if item is None or not value:
            raise AnswerError(NOT_ON_CARD)
        codes = {str(o.get("code") or "") for o in item.get("options") or ()}
        # 带 entry 的选项必须连数一起答「码:数」（数的口径同共用记答 `contracts.entry_answer`）；标了 free 的题收自己填的字
        plain = codes - {str(o.get("code") or "") for o in item.get("options") or () if isinstance(o.get("entry"), Mapping)}
        entered = card_contracts.entry_answer(item.get("options"), value)
        if codes and not item.get("search") and value not in plain and entered is None and not item.get("free"):
            raise AnswerError(NOT_OFFERED)
        row = {"key": key, "value": entered or value}
        if answer.get("doc_id"):
            row["doc_id"] = str(answer["doc_id"])
        # 存货题答「新建」时卡上紧跟的「允许负库存」勾选（12-17）：Y / N 随这一题交（`write_precheck.contracts.expand` 展开）
        tick = new_item_negallow.answered(answer.get(new_item_negallow.KIND))
        if tick and item.get("kind") == "item" and value == card_contracts.NEW_ITEM and not item.get(card_contracts.NO_NEGALLOW):
            row[new_item_negallow.KIND] = tick
        out.append(row)
    return out


def _fitting(card: Mapping[str, Any], answers) -> List[Dict[str, str]]:
    """交来的答案里对得上此刻这张卡的几条（逐条按 :func:`check_answers` 核）；键不在卡上、值不在选项里的跳过，不成形的照抛。"""
    out: List[Dict[str, str]] = []
    for answer in answers if isinstance(answers, list) else ():
        try:
            out += check_answers(card, [answer])
        except AnswerError as error:
            if str(error) not in STALE_ANSWERS:
                raise
    return out


def record(card: Mapping[str, Any], company: str, doc_ids: List[str], rows: List[Dict[str, str]],
           assume=None, doc=None) -> Dict[str, Any]:
    """记下已核过的答案（引导口径）：``{status: answered, answered, writable, held, mismatch?}``；产品那边不收（选过的值在账本里
    刚被删 / 改了）回 ``{status: refused, errors}``，一项都不记。``assume``：出这张卡时按的暂答（:func:`assumed_card` 的 ``_assume``）。
    ``doc``：这张卡的引导运行（打字开的卡没有）。"""
    questions = card.get("questions") or ()
    mismatch = next((q for q in questions if str(q.get("key") or "").startswith(MISMATCH_PREFIX)), None)
    kept_back: List[str] = []
    # 账套题：答了只经 ledger.choose 存进会话（页面上本人点的）；没答或没存上，这批单都留下（写入要先有本对话账套）
    book = next((q for q in questions if str(q.get("key") or "").startswith(LEDGER_PREFIX)), None)
    if book:
        chosen = next((r["value"] for r in rows if r["key"] == book["key"]), "")
        rows = [r for r in rows if r["key"] != book["key"]]
        from pearnly_core.assistant import ledger

        session = book["key"][len(LEDGER_PREFIX):]
        picked = ledger.choose(session, chosen, by="guide") if chosen else {}
        if picked.get("status") != ledger.SET:
            kept_back = list(book.get("docs") or doc_ids)
        elif doc is not None:
            # 引导运行记的那本同一次提交跟着换：这次提交放开了行锁，后面判定出错或同一张卡又交一次时，不当成在别处换了账套而失效（D-315）
            doc.db_set("ledger", picked["ledger"], update_modified=False)
        # 选的账套当场提交：下面交产品记答案要先判卡片，产品「只是看」的回滚会把没提交的账套冲掉（11-19 回滚审计 P1）
        frappe.db.commit()
    answered_mismatch = ""
    if mismatch:
        # 业务不一致那一题是卡自己出的（不在产品判定里）：答「不写入」或没答的那几张留下，答「按票面写入」的照常；不交给产品记
        answered_mismatch = next((r["value"] for r in rows if r["key"] == mismatch["key"]), "")
        if answered_mismatch != FOLLOW:
            kept_back = list(dict.fromkeys([*kept_back, *(mismatch.get("docs") or ())]))
        rows = [r for r in rows if r["key"] != mismatch["key"]]
    found = precheck_api.record(company, doc_ids, rows, guided=True, assume=assume)
    if found.get("errors"):
        return {"status": "refused", "errors": found["errors"]}
    writable = [doc for doc in found.get("writable") or [] if doc not in kept_back]
    held = list(dict.fromkeys([*(found.get("held") or []), *kept_back]))
    out = {"status": "answered", "answered": len(rows) + (1 if book else 0) + (1 if answered_mismatch else 0),
           "writable": writable, "held": held}
    if mismatch:
        out["mismatch"] = answered_mismatch or SKIP
        out["mismatch_docs"] = list(mismatch.get("docs") or ())
    return out


def held_on_card(card: Mapping[str, Any]) -> List[str]:
    """关掉卡片（跳过）时这次都留下的单。"""
    return list(dict.fromkeys(doc for q in card.get("questions") or () for doc in q.get("docs") or ()))


# ── 引导运行里的一次 ───────────────────────────────────────────────────────────


AT = (ASKING, REVIEW, FILL)      # 已有单据交进来时从哪一步接着走（:func:`initial` 的 ``at``）
# 一张卡办几张（同写入计划 DIRECT_MAX：一次判定、一次写入都按它）。多出来的不丢、不拒：这张办完或拒绝后接着开下一张卡
# （:func:`following`，不重新识别、不再扣费），卡上写还有几张（12-22；原来第 201 张起已识别、已扣费却不上卡也不说）
DOCS_MAX = 200
OPERATOR_DOCS_MAX = 1000         # 代录开始前：这个月的完整待录清单（同 `express_operator.api.SOURCES_MAX`）


def initial(doc_ids=None, at: str = ASKING, operator: Mapping[str, Any] | None = None, guessed: bool = False,
            later: List[Mapping[str, Any]] | None = None, chosen: bool = False) -> str:
    """新开一次的 ``documents`` 列：文件、识别批次、问过的题、留下的单、业务题答了什么。

    ``doc_ids``（公开入口，别的引导 / 代录开始前交来已有的单：待处理改票面、收银日汇总建好的票、这个月的待录清单）：不交文件、
    不等识别，从判定（``at=asking``：出题卡）或复核（``at=review``：不出题，题没定的那几张这次留下）接着走；不出「业务对不上」题
    （单据不是这次按菜单交的票）。``at=fill``（单据卡的手工新建、修改）：先在复核卡上填票面（不判定、不写），确定后按
    ``at=asking`` 接着走（出判定卡 → 复核 → 写入）。

    张数不限：一张卡办 :data:`DOCS_MAX` 张，其余接着开。``later``：这张之后还排着的（:func:`following`）。``chosen``：接着办的是人点了业务
    交来的票（:func:`chose_business`）：方向对不上的照样问，不当成已答。

    ``operator``（代录开始前那张卡，`express_operator.guide_start`）：``{task, period}``；单据可以是空的（这个月没有可录的，卡上问月份）。"""
    found = {"files": [], "batches": [], "asked": [], "held": [], "mismatch": ""}
    if doc_ids is not None:
        ids = list(dict.fromkeys(str(doc_id) for doc_id in doc_ids if doc_id))
        if (not ids and not operator) or (operator and len(ids) > OPERATOR_DOCS_MAX) or at not in AT:
            frappe.throw(_("Invalid request"))
        found.update(doc_ids=ids, preset=True, at=at, mismatch=SKIP)
        if chosen:
            found.update(mismatch="", chosen=True)
        if later:
            found["later"] = [dict(item) for item in later]
    if operator:
        found.update(operator={"task": str(operator.get("task") or ""), "period": str(operator.get("period") or "")}, again=[])
    if guessed and doc_ids is None:
        # 输入框交票、没点业务（`guide.composer`）：先按这项业务开、交识别不定方向，识别完按票面方向改投（:func:`route`）
        found["guessed"] = True
    return json.dumps(found)


def handed_ids(value) -> List[str] | None:
    """页面交来的已有单据编号（`api.guide_start` 的 ``doc_ids``，JSON 数组，12-05 对话末尾「需要处理」框）：没给回 None；不是
    非空的字符串数组按请求错误拒。本人能不能写由 :func:`initial` / :func:`check_handed` 核。"""
    if value is None or value == "":
        return None
    try:
        found = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        found = None
    if not isinstance(found, list) or not found or not all(isinstance(item, str) and item.strip() for item in found):
        frappe.throw(_("Invalid request"))
    return [item.strip() for item in found]


def check_handed(company: str, doc_ids: List[str], session: str = "") -> None:
    """交进来的已有单据先核（`run.start` 开运行之前，核不过开着的那次不动）：写账判定只回本人能写、这家公司的单，判定里一张都
    没出现的（不是本人的、不是这家公司的、找不到）拒，抛 ``PermissionError``。已推送 / 等电脑 / 写不了的照开，卡上的事实行说明。
    ``session``：这次引导的对话（判定在对话里做，同出题）。"""
    for start in range(0, len(doc_ids or ()), DOCS_MAX):
        batch = [str(doc_id) for doc_id in doc_ids[start:start + DOCS_MAX]]
        if set(batch) - _seen(company, batch, session):  # loop-query: 一次判定最多 DOCS_MAX 张，按批核
            frappe.throw(_("Not permitted"), frappe.PermissionError)


def _seen(company: str, doc_ids: List[str], session: str) -> set:
    """这几张里写账判定认得的（本人能写、这家公司的单；已推送 / 等电脑 / 写不了的也算）。一次最多 :data:`DOCS_MAX` 张。"""
    with guided.within(session):
        found = precheck_api.card(company, list(doc_ids))
    seen = {str(doc_id) for doc_id in found.get("ready") or ()}
    for item in card_contracts.items_of(found):
        seen.update(str(doc_id) for doc_id in item.get("docs") or ())
    for key in (card_contracts.WAITING, card_contracts.NOT_WRITABLE, card_contracts.UNKNOWN):
        seen.update(str(fact.get("doc_id")) for fact in found.get(key) or () if isinstance(fact, Mapping))
    return seen


def _ids_of(guide_decl: Mapping[str, Any], ctx: Dict[str, Any], st: Mapping[str, Any]) -> tuple[Dict[str, Any] | None, List[str]]:
    """（识别进度，这次的全部单）：别的引导交来的已有单据没有识别进度。混批改投后只算这张卡留下的方向。"""
    uploads = None if st.get("preset") else _uploads(guide_decl, ctx, st)
    ids = [str(item) for item in (st["doc_ids"] if uploads is None else uploads.get("doc_ids") or ()) if item]
    if st.get("only") is not None:
        only = set(st["only"])
        ids = [doc_id for doc_id in ids if doc_id in only]
    return uploads, ids


def _uploads(guide_decl: Mapping[str, Any], ctx: Dict[str, Any], st: Mapping[str, Any]) -> Dict[str, Any]:
    """交的每一份此刻怎样：交进识别的问产品；还没交进去的（``todo``，识别队列满了排着，`guide.feeding`）算排队中；产品没收下的
    列成失败带原因（原来几份里有一份没收下，卡上不说）。"""
    found = dict(_call(guide_decl["uploads"], ctx, st["batches"]) or {}) if st["batches"] else {}
    todo = [str(item) for item in st.get("todo") or ()]
    found["files"] = [*(found.get("files") or ()), *({"batch": item, "state": "queued"} for item in todo),
                      *({"batch": str(item), "state": "failed", "reason": str(reason)}
                        for item, reason in (st.get("refused") or {}).items())]
    found["wait"] = bool(found.get("wait") or todo)
    return found


def following(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    """这张卡办完（或拒绝）后接着开的 ``[{business, doc_ids}]``：这次还没上卡的（一张卡 :data:`DOCS_MAX` 张）、混批改投的另一个方向、
    原来就排着的。已经接着开过的、代录开始前那张（整月清单一张卡）回空。"""
    st = state(doc)
    if st.get("opened") or st.get("operator") or not (st.get("preset") or handed(st)):
        return []
    uploads, ids = _ids_of(guide_decl, ctx, st)
    if uploads is not None and uploads.get("wait"):
        return []   # 还在识别就结束了这张卡：没有出过题的票
    return _after(doc, st, ids)


def _after(doc, st: Mapping[str, Any], ids: List[str]) -> List[Dict[str, Any]]:
    """:func:`following` 的算法（``ids``：这次的全部单）。"""
    try:
        shown = (json.loads(doc.get("result") or "null") or {}).get("docs")
    except (AttributeError, ValueError):
        shown = None
    # 确定过的按确定那一刻卡上的那几张算（期间有单被删、后面的不会顶上来又被当成办过）
    shown = set(shown) if shown else set(ids[:DOCS_MAX])
    rest = [doc_id for doc_id in ids if doc_id not in shown]
    return [*([{"business": str(doc.business), "doc_ids": rest}] if rest else []),
            *([dict(st["next"])] if st.get("next") else []), *(dict(item) for item in st.get("later") or ())]


def still_here(company: str, session: str, queue: List[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """接着开之前：排在最前的那一张卡的票里已不在的（期间删了、不归本人了）去掉，不因为一张不在让其余的都开不了；整张都不在就看
    下一批。后面几批到开它们时再核。"""
    queue = [dict(item) for item in queue]
    while queue:
        ids = [str(doc_id) for doc_id in queue[0].get("doc_ids") or ()]
        batch = ids[:DOCS_MAX]
        seen = _seen(company, batch, session) if batch else set()  # loop-query: 每轮去掉一批，通常一轮
        kept = [doc_id for doc_id in batch if doc_id in seen]
        if kept:
            return [{**queue[0], "doc_ids": [*kept, *ids[DOCS_MAX:]]}, *queue[1:]]
        if ids[DOCS_MAX:]:
            queue[0]["doc_ids"] = ids[DOCS_MAX:]
        else:
            queue.pop(0)
    return []


def opened(doc) -> None:
    """记下后面排着的已经接着开了：这张之后又回到出题、撤回拒绝再办完，不再开一遍。"""
    _save_state(doc, {**state(doc), "opened": True})


def chose_business(doc) -> bool:
    """这张卡办的是人点了业务、交文件识别出来的票（含接着开的）：方向对不上的要问。"""
    st = state(doc)
    return bool(st.get("chosen") or not (st.get("preset") or st.get("guessed")))


def handed(st: Mapping[str, Any]) -> bool:
    """交过文件了：有交进识别的，或识别队列满了还排着的。"""
    return bool(st.get("batches") or st.get("todo"))


def state(doc) -> Dict[str, Any]:
    try:
        found = json.loads(doc.get("documents") or "{}")
    except ValueError:
        found = {}
    return {"files": [], "batches": [], "asked": [], "held": [], "mismatch": "", **(found if isinstance(found, dict) else {})}


def _save_state(doc, value: Mapping[str, Any]) -> None:
    doc.documents = json.dumps(dict(value), ensure_ascii=False, default=str)


def _call(path: str, *args, **kwargs):
    return frappe.get_attr(path)(*args, **kwargs)


def _fingerprint(review_rows: List[Mapping[str, Any]], versions: Mapping[str, str]) -> str:
    """复核时看到的样子（每张票面版本 + 写账判定摘要）：确定时再算一次，不一样就不办、刷新复核卡（别处改过）。"""
    raw = json.dumps({"rows": [[row.get("doc_id"), row.get("version")] for row in review_rows],
                      "judged": dict(sorted(versions.items()))}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def stage(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any], answers=None) -> Dict[str, Any]:
    """这次此刻走到哪（现算，不写库）：``{stage, uploads?, doc_ids, card?, found?, review_docs?, held}``。``answers``：卡上的暂答
    （作答、只看时交来的，:func:`assumed_card`）：按它们判，定了才判得出的题一并在这张卡上。"""
    st = state(doc)
    if not st.get("preset") and not handed(st) and not st.get("refused"):
        return {"stage": FILES, "doc_ids": [], "held": []}
    uploads, all_ids = _ids_of(guide_decl, ctx, st)
    # 一张卡办 DOCS_MAX 张，其余接着开（:func:`following`）；代录开始前那张是整月清单，一张卡
    doc_ids = all_ids if st.get("operator") else all_ids[:DOCS_MAX]
    if uploads is not None:
        if not uploads.get("wait") and not uploads.get("doc_ids"):
            # 交的文件都识别完了、一张能往下走的票都没有（都没识别成 / 读出来不是票据）：回到交文件，卡上照旧列每份的原因，
            # 人可以换一份再交（12-14 实验栈：识别失败后卡片停在「识别中」，没有出口）
            return {"stage": FILES, "uploads": uploads, "doc_ids": [], "held": [], "again": True}
        if uploads.get("wait"):
            return {"stage": READING, "uploads": uploads, "doc_ids": doc_ids, "held": []}
    if st.get("at") == FILL:
        # 先填票面：票面还空着（没有对方、没有明细）判不出写账要定的项，先不判；复核卡列交进来的全部单，确定后才出判定卡
        empty = {"questions": [], "decided": [], "counts": {"questions": 0}, "facts": {"waiting": [], "not_writable": []}}
        return {"stage": REVIEW, "uploads": uploads, "doc_ids": doc_ids, "all_ids": all_ids, "card": empty, "found": {}, "review_docs": doc_ids,
                "held": [], "fill": True}
    held = [doc_id for doc_id in st["held"] if doc_id in doc_ids]
    own: List[Dict[str, Any]] = []
    if doc_ids:
        # 没点业务交的票（guessed）方向按票面定、改投（:func:`route`），不出「业务对不上」那题
        found, built = card_for(ctx["company"], doc_ids, ctx["session"], ctx["business"],
                                mismatch_answered=bool(st.get("mismatch") or st.get("guessed")), answers=answers)
    else:
        found, built = {}, {"questions": [], "decided": [], "counts": {"questions": 0}, "facts": {"waiting": [], "not_writable": []}}
    if st.get("operator"):
        # 代录开始前：这次代录自己的题（再录不录、入没入账、这个月没单时改月份）排最前；还挂着这几题的单这次先不录
        from pearnly_core.express_operator import guide_start

        own = guide_start.questions(ctx, doc_ids, st["operator"], st.get("again") or [], st.get("follow") or [])
        # 代录自己的题在卡片翻译（`card_for`）之后才加进来：同样按本轮语言翻（原来标题显示成单号、选项显示成码）
        own = translated(own)
        built["questions"][:0] = own
        built["counts"]["questions"] = len(built["questions"])
        held = list(dict.fromkeys([*held, *(d for q in own for d in q["docs"])]))
    elif doc_ids:
        # 代录对话里按菜单交的票：票面不是本对话月份的那几张先问照录不照录（P4 11-24；原来确定时交不进任务，整批「请求无效」）
        from pearnly_core.express_operator import guide_start

        task = guide_start.conversation_task(ctx) if ctx.get("mode") != "chat" else None
        # 已写进账本的同一张票：开始前那张卡同一道题（不入账 / 再写一次，用户 12-23 两个入口一致）
        own = [*guide_start.other_month(ctx, doc_ids, task, st.get("follow") or []),
               *guide_start.entered_before(ctx, doc_ids, st.get("again") or [], task["task"])] if task else []
        own += guide_start.unknown_questions(found)  # 上次写入结果不明、那台电脑核不了的：直写、代录同一道题（12-24）
        own = translated(own)
        built["questions"][:0] = own
        built["counts"]["questions"] = len(built["questions"])
        held = list(dict.fromkeys([*held, *(d for q in own for d in q["docs"])]))
    # 还有没问过的题就接着问：记录自己的题（付款、行、仓）定了以后账本那边的题（科目、对方……）才判得出来，会是第二轮新题；
    # 问过、这次没点的题不再追问（第 1 期口径：没点过的那几张这次留下）
    # 本对话账套题例外：账套没定什么都写不了，问过没答 / 没存上也一直挂着，直到选定（12-05：原来问过一次就不再出，卡停在
    # 「未选账套」、没有入口）
    # 几张已入账的总题只是每张那几题的合并问法：有没有没问过的看每张那题，不看它（它的键随剩下哪几张变）
    fresh = [q for q in built["questions"] if (q["key"] not in set(st["asked"]) and q.get("kind") != "operator_again_all")
             or str(q.get("key") or "").startswith(LEDGER_PREFIX)]
    if fresh and (needs_card(built) or built["questions"]) and st.get("at") != REVIEW:
        return {"stage": ASKING, "uploads": uploads, "doc_ids": doc_ids, "all_ids": all_ids, "card": built, "found": found, "held": held}
    writable = [doc_id for doc_id in guide.writable(found, []) if doc_id in doc_ids and doc_id not in held] if found else []
    # 等电脑读账套的单（科目表 / 主档还没读到，`write_precheck` 的 waiting）不算留下：读到后重判、该问的再问（12-03 录制：
    # 3 张都在等科目表时卡上写成「ข้ามแล้ว 3」、不说原因也不再取）
    waiting = [doc_id for doc_id in _fact_docs(found, card_contracts.WAITING) if doc_id in doc_ids and doc_id not in writable]
    # 判成借项 / 贷项单的照样列进复核卡：单据类型那格标着、这一张不写，人改了类型就接着判（用户 12-22「都能改」）；
    # 只是票面缺了供应商、单号、日期这类的同样列进来，缺的那格补上就接着判（12-28 A10，原来只剩一行原因、没有补的地方）
    retype = [doc_id for doc_id in {**_retype(found), **_refill(found)} if doc_id in doc_ids]
    return {"stage": REVIEW, "uploads": uploads, "doc_ids": doc_ids, "all_ids": all_ids, "card": built, "found": found,
            "review_docs": [doc_id for doc_id in doc_ids if doc_id in {*writable, *retype}], "waiting": waiting,
            "entered": _entered_docs(own),
            "held": [doc_id for doc_id in doc_ids if doc_id not in {*writable, *waiting, *retype}]}


def _entered_docs(own: List[Mapping[str, Any]]) -> Dict[str, Dict[str, str]]:
    """代录自己的题里「已入账」那几张（没答再写一次的）→ ``{单: {ref, docnum}}``：留下的行说清是哪张、账本里的单号（D-24）。"""
    return {str(doc_id): {"ref": str((q.get("title_params") or {}).get("label") or ""),
                          "docnum": str((q.get("title_params") or {}).get("docnum") or ""),
                          "reason": str((q.get("title_params") or {}).get("reason") or "")}
            for q in own if q.get("kind") == "operator_again" for doc_id in q.get("docs") or ()}


def _retype(found: Mapping[str, Any]) -> Dict[str, str]:
    """改了单据类型就能写的那几张（产品判定标了 ``fix = doc_type``）→ 那句原因。"""
    return {str(fact.get("doc_id")): str(fact.get("reason_text") or "") or _fact_text(str(fact.get("reason") or ""))
            for fact in (found or {}).get(card_contracts.NOT_WRITABLE) or ()
            if isinstance(fact, Mapping) and fact.get("fix") == card_contracts.FIX_DOC_TYPE}


def _refill(found: Mapping[str, Any]) -> Dict[str, List[str]]:
    """票面补几格就能写的那几张（产品判定标了 ``fix = face``）→ 缺的那几格。"""
    return {str(fact.get("doc_id")): list(fact.get("cells") or ()) for fact in (found or {}).get(card_contracts.NOT_WRITABLE) or ()
            if isinstance(fact, Mapping) and fact.get("fix") == card_contracts.FIX_FACE and fact.get("cells")}


def _marked(rows: List[Dict[str, Any]], found: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """判定说缺的那几格在复核卡上标着、这一张不写（产品的复核行没标的补上：缺的以写账判定为准）。"""
    lacks = _refill(found)
    return [{**row, "blocking": list(dict.fromkeys([*(row.get("blocking") or ()), *lacks[row["doc_id"]]]))}
            if lacks.get(row.get("doc_id")) else row for row in rows]


def route_of(business: str, found: Mapping[str, Any], doc_ids: List[str]) -> Dict[str, Any] | None:
    """没点业务交的这批票（guessed）该怎么分（12-03 用户：直接传票也开引导卡，按票面判采购 / 销售）：
    ``{"switch": 业务}`` 全是另一个方向，这张卡改成那项业务；``{"keep": [这张卡留下的], "next": {"business", "doc_ids"}}``
    混批，另一个方向的排在这张办完后接着开（同一段对话同一时刻只开一张卡）；没有要改的回 None。判不出方向的留在这张卡。"""
    directions = found.get("directions") or {}
    other = [doc_id for doc_id in doc_ids if _side(str(directions.get(doc_id) or "")) not in ("", business)]
    if not other or business not in ("purchase", "sales"):
        return None
    keep = [doc_id for doc_id in doc_ids if doc_id not in set(other)]
    target = "sales" if business == "purchase" else "purchase"
    if not keep:
        return {"switch": target}
    return {"keep": keep, "next": {"business": target, "doc_ids": other}}


@in_conversation
def route(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any]) -> Dict[str, Any] | None:
    """这次（没点业务交的票）此刻要不要改投：识别完、还没改投过才算；``None`` = 不用。只读（落在 `run.reroute`）。"""
    st = state(doc)
    if not st.get("guessed") or st.get("routed") or not st["batches"]:
        return None
    now = stage(guide_decl, doc, ctx)
    if not _route_ready(now):
        return None
    # 先分方向再切批：这张卡没列的那些也判方向（按批），否则后面的销售票会留在采购卡里
    ids = now["all_ids"]
    directions = dict((now.get("found") or {}).get("directions") or {})
    for start in range(DOCS_MAX, len(ids), DOCS_MAX):
        more = precheck_api.card(ctx["company"], ids[start:start + DOCS_MAX])  # loop-query: 一次判定最多 DOCS_MAX 张，按批判
        directions.update(more.get("directions") or {})
    return route_of(str(ctx.get("business") or ""), {"directions": directions}, ids) or {}


def _route_ready(now: Mapping[str, Any]) -> bool:
    """识别完、而且没有在等电脑读账套的票（等着的票判定还没给方向，现在判会把销售票留在采购卡、之后不再分）。只算会自己好的等待：
    电脑没开、要更新这类要人处理的不再自己重取，等它会一直不分（12-03 审查）。"""
    reading = [fact for fact in (now.get("found") or {}).get(card_contracts.WAITING) or ()
               if isinstance(fact, Mapping) and card_contracts.waits_by_itself(fact.get("wait"))]
    return now["stage"] != READING and bool(now["doc_ids"]) and not reading


def routed(doc, found: Mapping[str, Any]) -> None:
    """记下改投结果（`run.reroute` 调）：之后不再判；混批记这张卡留下的与接着开的。"""
    st = state(doc)
    st["routed"] = True
    if found.get("keep") is not None:
        st["only"] = list(found["keep"])
        st["next"] = dict(found["next"])
    _save_state(doc, st)


@in_conversation
def reask_held(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any]) -> bool:
    """复核卡「待选择」那组（这次问过、没答的题留下的票）重新出题：只清这几张的「留下」和覆盖它们的题的「问过」，别的票不动。
    Express 写不了、上次结果不明留下的不在其中（重问也写不了）。回有没有可重问的；改的是 ``doc.documents``，状态与版本由调用方定。"""
    now = stage(guide_decl, doc, ctx)
    if now["stage"] != REVIEW:
        return False
    groups = _held_reasons(now.get("found") or {}, now["held"])
    again = {doc_id for group in groups if group["reason"] == "held" for doc_id in group["docs"]}
    if not again:
        return False
    st = state(doc)
    keys = {str(q.get("key") or "") for q in (now.get("card") or {}).get("questions") or ()
            if again & {str(d) for d in q.get("docs") or ()}}
    st["held"] = [doc_id for doc_id in st["held"] if doc_id not in again]
    st["asked"] = [key for key in st["asked"] if key not in keys]
    # 别的引导交来、从复核接着走（``at=review``）的卡：不去掉就永远算复核，状态改成出题、卡上却不出题
    st.pop("at", None)
    _save_state(doc, st)
    return True


def _fresh_docs(ctx: Dict[str, Any], doc_ids: List[str], seen) -> set:
    """这几张此刻判定要问的题里，有没问过的（键不在 ``seen``）→ 那几张。在这次引导的对话里判（同出题那一刻，:func:`in_conversation`）：
    网页口径判不出只有对话里才问的题。"""
    with guided.within(str(ctx.get("session") or "")):
        _found, built = card_for(ctx["company"], doc_ids, ctx["session"], ctx["business"], mismatch_answered=True)
    return {str(doc_id) for question in built["questions"] if question["key"] not in seen for doc_id in question.get("docs") or ()}


def reask_written(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any], stored: Mapping[str, Any] | None) -> List[str]:
    """直写确定后、写入时才停在要人选的那几张（结果行 ``choose``：Cowork 推送回要选、ERP 后台准备停在要选）回到这张卡出题（车 2，
    12-18）：这次只剩这几张（``only``），问过的题清掉（按此刻判定重出，停下的那一题就在其中），上一次写成 / 留下的记进 ``earlier``、
    结果卡照旧列着。回转回的单；没有要选的回空表（不改）。改的是 ``doc.documents``，状态与版本由调用方定。"""
    stored = dict(stored or {})
    if stored.get("mode") == "operator":
        return []
    found = result(guide_decl, doc, ctx, stored)
    st = state(doc)
    # 转回过的那张再停：此刻判得出没问过的题（先缺导入菜单、读到单位表后又缺单位，12-24 D-70）才再转回；判定出不了新题的照结果卡
    # 列着，不拿同一题来回转（防死循环）
    seen = set(st.get("reasked_keys") or ()) | set(st.get("asked") or ())
    stopped = [str(row["doc_id"]) for row in found.get("rows") or () if row.get("choose")]
    before = [doc_id for doc_id in stopped if doc_id in set(st.get("reasked") or ())]
    fresh = _fresh_docs(ctx, before, seen) if before else set()
    again = [doc_id for doc_id in stopped if doc_id not in before or doc_id in fresh]
    if not again:
        return []
    earlier = st.get("earlier") or {}
    keep = [doc_id for doc_id in (*(earlier.get("write") or ()), *(stored.get("write") or ())) if doc_id not in again]
    st["earlier"] = {"docs": [d for d in dict.fromkeys((*(earlier.get("docs") or ()), *(stored.get("docs") or ())))
                              if d not in again],
                     "write": list(dict.fromkeys(keep)),
                     "held": [item for item in (*(earlier.get("held") or ()), *(stored.get("held") or ()))
                              if str(item.get("doc_id")) not in again]}
    st["only"] = again
    st["reasked"] = list(dict.fromkeys([*(st.get("reasked") or ()), *again]))
    st["reasked_keys"] = sorted(seen)
    st["held"] = [doc_id for doc_id in st.get("held") or () if doc_id not in again]
    st["asked"] = []
    st.pop("at", None)
    _save_state(doc, st)
    return again


@in_conversation
def reject(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any]) -> List[str]:
    """卡上点「拒绝」：这张卡此刻的票（混批只这张卡留下的）交产品标「已拒绝」，这次不入账、待录 / 待处理都不再捞。
    记下真的标了的（撤回用），回它们。产品没点名 ``reject``、还没有票（交文件、识别中）的回空（照旧只结束卡）。"""
    if not guide_decl.get("reject"):
        return []
    ids = list(stage(guide_decl, doc, ctx).get("doc_ids") or ())
    if not ids:
        return []
    made = _call(guide_decl["reject"], ctx, ids) or {}
    done = [str(doc_id) for doc_id in made.get("doc_ids") or () if str(doc_id) in set(ids)]
    _save_state(doc, {**state(doc), "rejected": done})
    return done


def rejected(doc) -> List[str]:
    """这张卡拒绝时标了「已拒绝」、还没撤回的票。"""
    return [str(doc_id) for doc_id in state(doc).get("rejected") or ()]


@in_conversation
def restore(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any]) -> List[str]:
    """撤回拒绝：这张卡标过「已拒绝」的票交产品回到待录（不重识别、不扣费）；产品回撤回了的，清掉记录。没有可撤回的回空。"""
    ids = rejected(doc)
    if not ids or not guide_decl.get("restore"):
        return []
    made = _call(guide_decl["restore"], ctx, ids) or {}
    done = [str(doc_id) for doc_id in made.get("doc_ids") or ()]
    _save_state(doc, {**state(doc), "rejected": [doc_id for doc_id in ids if doc_id not in set(done)]})
    return done


def reading_failures(session_id: str) -> List[Dict[str, Any]]:
    """本人这段对话开着的单据引导里识别失败的文件，与卡片同一份（产品 ``uploads`` 钩子），按原因分组：
    ``[{business, reason, text, count, of}]``；``text`` 是卡上那句（本轮语言），说不出回空。没有开着的、还没交文件的回空表。
    随每条消息交给模型（`contracts.reading_failed_note`）：用户在对话里问「这个文件怎么了」时 CC 照卡上的原因说
    （12-03 拼车：空白页 PDF 识别失败，模型看不到原因，只能叫人看卡片，或凭文件名猜）。"""
    from pearnly_core.assistant.guide import declaration, registry, run

    out: List[Dict[str, Any]] = []
    for name in run._open_runs(session_id):
        doc = frappe.get_doc(run.DOCTYPE, name)  # loop-query: 一段对话同一时刻最多一条开着的引导（_open_runs 有界）
        guide_decl = registry.find(doc.business)
        st = state(doc)
        if not guide_decl or guide_decl.get("source") != declaration.DOCUMENTS or st.get("preset") or not (handed(st) or st.get("refused")):
            continue
        files = list(_uploads(guide_decl, run._ctx(doc, {}), st)["files"])
        groups: Dict[str, Dict[str, Any]] = {}
        for item in files:
            if not isinstance(item, Mapping) or item.get("state") != "failed":
                continue
            code = str(item.get("reason") or "")
            # 与卡片同一取法：产品给了这份的原因句（``reason_text``，例如 ERP 收单记录的「该文件不是采购或销售单据」）照用，
            # 没给才按原因码翻（12-03 窗口 5 复测：卡上是记录原因，交给模型的却是码翻出的「识别失败」）
            text = str(item.get("reason_text") or "").strip() or (_fact_text(code) if code else "")
            group = groups.setdefault(text or code, {"business": doc.business, "reason": code, "text": text, "count": 0,
                                                     "of": len(files)})
            group["count"] += 1
        out.extend(groups.values())
    return out


def _fact_docs(found: Mapping[str, Any], key: str) -> List[str]:
    return [str(fact.get("doc_id")) for fact in (found or {}).get(key) or () if isinstance(fact, Mapping) and fact.get("doc_id")]


def _reasons(found: Mapping[str, Any], doc_ids: List[str], key: str, code: str) -> List[Dict[str, Any]]:
    """这几张单在判定里的事实（等待 / 写不了 / 结果不明）按原因分组：``[{reason, text, docs}]``；产品给了这一张的原因句（已按本轮
    语言翻好）照用，没给用共用原因表的那句。等待的组另带 ``state``（产品给的等待状态码）与 ``wait``：只有会自己好的（在读、退货原单）
    为真，页面只给这几组转圈、过一会儿再取；要人处理的（电脑没开、要更新、读失败…）只列原因（12-03 B 下半截）。"""
    out: Dict[Any, Dict[str, Any]] = {}
    for fact in (found or {}).get(key) or ():
        doc_id = str(fact.get("doc_id") or "") if isinstance(fact, Mapping) else ""
        if doc_id not in doc_ids:
            continue
        text = str(fact.get("reason_text") or "") or _fact_text(str(fact.get("reason") or "")) or reason_text(code)
        if key != card_contracts.WAITING:
            act = act_of(str(fact.get("reason") or "")) if key == card_contracts.NOT_WRITABLE else ""
            group = out.setdefault((text, act), {"reason": code, "text": text, "docs": [], **({"act": act} if act else {})})
            group["docs"].append(doc_id)
            continue
        wait = str(fact.get("wait") or "")
        by_itself = card_contracts.waits_by_itself(wait)
        group = out.setdefault((text, by_itself), {"reason": code, "text": text, "docs": [], "wait": by_itself,
                                                   **({"state": wait} if wait else {})})
        group["docs"].append(doc_id)
    return list(out.values())


# 产品给的原因有两种：已按本轮语言翻好的一句（Cowork：科目表在读 / 电脑没开……），或原因码（ERP：express.no_writer、no_account_set）
_REASON_CODE = re.compile(r"^[a-z0-9_.:,-]+$")


def _fact_text(reason: str) -> str:
    """事实里的原因 → 卡上那一句：翻好的句子照用；原因码按共用原因表（``guide.reason.<码>``，码带产品前缀的取最后一段）翻，
    表里没有回空（调用方退回这一组的那句），不把码给人看。"""
    if not reason or not _REASON_CODE.match(reason):
        return reason
    code = reason.rsplit(".", 1)[-1]
    # 带细节的码（``currency_not_thb:usd``，`doc_sanity`）：按冒号前的码查（12-05 同类核对）
    return reason_text(reason) or reason_text(code) or reason_text(code.partition(":")[0])


def _code_of(reason: str) -> str:
    """产品给的原因码（带产品前缀的取最后一段）；已翻好的句子回空。"""
    reason = str(reason or "")
    return reason.rsplit(".", 1)[-1] if reason and _REASON_CODE.match(reason) else ""


def _ledger_needed(fact) -> bool:
    return isinstance(fact, Mapping) and _code_of(str(fact.get("reason") or "")) == LEDGER_NEEDED


def act_of(reason: str) -> str:
    """原因要人去做的那一件有没有现成入口：没有账套、账套属于别家 / 断开这类（`stop_exits` 归为 ``company_link``）→
    :data:`CONNECT`（页面给设置里的「连接」）；其余回空。"""
    from pearnly_core.assistant import stop_exits

    reason = str(reason or "")
    found = stop_exits.of(reason) or (stop_exits.of(_code_of(reason)) if _code_of(reason) else None) or {}
    return CONNECT if found.get("tell") == "stop.act.company_link" else ""


def connect_reasons(found: Mapping[str, Any], doc_ids: List[str]) -> List[Dict[str, Any]]:
    """这几张里写不了、要人去连接账套的（:func:`act_of`），按原因分组（同复核卡 ``held_reasons`` 那几行：``{reason, text, docs,
    act}``，``text`` 已按本轮语言翻好）；没有回 []。"""
    return [group for group in _reasons(found or {}, list(doc_ids or ()), card_contracts.NOT_WRITABLE, "not_writable")
            if group.get("act") == CONNECT]


def _held_reasons(found: Mapping[str, Any], held: List[str], entered: Mapping[str, Mapping[str, str]] | None = None) -> List[Dict[str, Any]]:
    """复核卡上留下的单为什么留下（按原因分组，页面一行一个原因带张数）：Express 也写不了、上次结果不明，其余是这次没答的题。
    「未选账套」写不了的归进没答的题（「待选择」，点了重新出账套题，12-05）；要人去连接账套的组带 ``act``（:data:`CONNECT`）。``entered``（:func:`_entered_docs`）：
    已写进账本的同一张票每张一行「票号 · 待选择 · 单号」（状态词不换，只说清是哪张，主会话 12-23），照旧能点开重新选。"""
    asking = {str(fact.get("doc_id")) for fact in (found or {}).get(card_contracts.NOT_WRITABLE) or () if _ledger_needed(fact)}
    told_here = [doc_id for doc_id in held if doc_id not in asking]
    groups = [*_reasons(found, told_here, card_contracts.NOT_WRITABLE, "not_writable"),
              *_reasons(found, told_here, card_contracts.UNKNOWN, "last_write_result_unknown")]
    told = {doc_id for group in groups for doc_id in group["docs"]}
    for doc_id in held:
        if doc_id in (entered or {}) and doc_id not in told:
            seen = entered[doc_id]
            told.add(doc_id)
            groups.append({"reason": "held", "docs": [doc_id], "text": " · ".join(
                part for part in (seen.get("ref"), reason_text("held"), seen.get("docnum") or reason_text(seen.get("reason") or "")) if part)})
    rest = [doc_id for doc_id in held if doc_id not in told]
    if rest:
        groups.append({"reason": "held", "text": reason_text("held"), "docs": rest})
    return groups


def _facts(found: Mapping[str, Any]) -> Dict[str, Any]:
    return _fact_lines({key: list(found.get(key) or ()) for key in (card_contracts.WAITING, card_contracts.NOT_WRITABLE)
                        if found.get(key)})


# 事实类别 → 产品没给原因句时用的那句（共用原因表）
FACT_CODES = {card_contracts.WAITING: "waiting_for_computer", card_contracts.NOT_WRITABLE: "not_writable",
              card_contracts.UNKNOWN: "last_write_result_unknown"}


def _fact_lines(facts: Mapping[str, Any]) -> Dict[str, List[str]]:
    """给页面的事实行（``card.facts`` / ``review.facts``）：约定是「带原因的那句、已翻译」的文字（`lib/guide-run.ts`），产品判定给的是
    ``{doc_id, reason, ref, party}`` 这样的事实——原样交出去，页面把对象当文字渲染、整页崩（12-04 拼车 O2：问账套那张卡上同时有一张
    「没有账套」写不了的单）。这里拼成「单号 · 原因」一句；已经是文字的照用；空的不出。"""
    out: Dict[str, List[str]] = {}
    for key, items in (facts or {}).items():
        lines: List[str] = []
        for item in items or ():
            if isinstance(item, Mapping):
                reason = str(item.get("reason_text") or "") or _fact_text(str(item.get("reason") or "")) \
                    or reason_text(FACT_CODES.get(key, "held"))
                line = " · ".join(part for part in (str(item.get("ref") or item.get("doc_id") or ""), reason) if part)
            else:
                line = str(item or "").strip()
            if line and line not in lines:
                lines.append(line)
        if lines:
            out[key] = lines
    return out


def _with_reason(item: Mapping[str, Any]) -> Dict[str, Any]:
    """识别行：产品只给了原因码的补上那一句（共用原因表；12-03 #2 卡上只剩「失败」、不说为什么），翻不出的不造字。"""
    item = dict(item)
    if item.get("reason") and not item.get("reason_text"):
        text = _fact_text(str(item["reason"]))
        if text:
            item["reason_text"] = text
    return item


@in_conversation
def view(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any]) -> Dict[str, Any]:
    """给页面的那一段（``guide.run.view`` 并进去）：交文件 / 识别中 / 题卡 / 复核。"""
    now = stage(guide_decl, doc, ctx)
    out: Dict[str, Any] = {"stage": now["stage"]}
    st = state(doc)
    if st.get("guessed") and not st.get("routed") and _route_ready(now):
        out["reroute"] = True   # 没点业务交的票识别完了：页面随即调一次 `guide_reroute` 按票面方向改投（GET 不写库）
    operator = state(doc).get("operator")
    if operator:
        from pearnly_core.express_operator import guide_start

        out["operator"] = guide_start.card_head(ctx, now["doc_ids"], operator)
    if now.get("all_ids") and not operator and not st.get("opened"):
        more = sum(len(item.get("doc_ids") or ()) for item in _after(doc, st, now["all_ids"]))
        if more:
            out["later"] = {"count": more, "text": line_more.text(more)}   # 这张办完接着开的：「还有 N 张」
    if now["stage"] == FILES:
        if now.get("uploads"):
            # 交过的都没识别成：每份的原因照旧列在卡上（页面识别那一行），下面接着交文件
            out["uploads"] = {"files": [_with_reason(item) for item in now["uploads"].get("files") or ()], "wait": False}
        out["card"] = {"version": 2, "source": "documents", "ready": False, "decided": [],
                       "questions": [{"key": FILE_KEY, "input": "file", "rule": "always", "tier": "how", "required": True,
                                      "title_key": guide_decl["opening_key"]}]}
        if not str(ctx.get("company") or "").strip():
            # 对话还没有公司：交了也不收（:func:`answer`），卡上先说出来（输入框交的票在后台被拒时，卡上原来什么都不说）
            out["refused"] = {FILE_KEY: {"code": COMPANY_NEEDED, "text": _text("guide.refused." + COMPANY_NEEDED, {})}}
        return out
    if now.get("uploads"):
        out["uploads"] = {"files": [_with_reason(item) for item in now["uploads"].get("files") or ()],
                          "wait": bool(now["uploads"].get("wait"))}
    if now["stage"] == READING:
        out["card"] = {"version": 2, "source": "documents", "ready": False, "decided": [], "questions": [], "wait": True}
        return out
    facts = _facts(now.get("found") or {})
    if now["stage"] == ASKING:
        out["card"] = {**now["card"], "version": 2, "source": "documents", "ready": False}
        if now["card"].get("facts"):
            out["card"]["facts"] = _fact_lines(now["card"]["facts"])  # 事实对象 → 一句话（见 :func:`_fact_lines`）
        # 卡上有没有账套这类写不了的：``act``（页面在事实行下给「连接」入口）由出卡那一处（:func:`card_for`）定，打字开的卡同一份
        return out
    reviewed = (_call(guide_decl["review"], ctx, now["review_docs"]) or {}) if now["review_docs"] else {}
    rows = _marked(reviewed.get("rows") or [], now.get("found") or {})
    _card, versions = _judge(ctx["company"], now["review_docs"]) if not now.get("fill") else ({}, {})
    found = now.get("found") or {}
    why = _retype(found)   # 判成借项 / 贷项单的那几张：为什么不写，说在「单据类型」那一格下面
    rows = [{**row, "doc_type": {**row["doc_type"], "reason": why[row["doc_id"]]}}
            if row.get("doc_type") and why.get(row.get("doc_id")) else row for row in rows]
    rows = _written_as(rows, found, operating=bool(operator) or ctx.get("mode") == "operator")
    waiting = _reasons(found, now.get("waiting") or [], card_contracts.WAITING, "waiting_for_computer")
    out["review"] = {"rows": rows, "held": now["held"], "seen": _fingerprint(rows, versions),
                     "ready": any(not row.get("blocking") for row in rows), **({"facts": facts} if facts else {}),
                     # 留下的按原因一行一个；等电脑读账套的单另列、带 wait（页面过一会儿再取，读到了这一批再判、该问的出题）
                     "held_reasons": _held_reasons(found, now["held"], now.get("entered")),
                     **({"waiting": waiting} if waiting else {}),
                     **({"wait": True} if any(group["wait"] for group in waiting) else {}),
                     **({"choices": reviewed["choices"]} if reviewed.get("choices") else {}),
                     **({"fill": True} if now.get("fill") else {})}
    return out


def _written_as(rows: List[Dict[str, Any]], found: Mapping[str, Any], operating: bool = False) -> List[Dict[str, Any]]:
    """复核卡每张带上「会怎么写进账本」的几行 ``effect: {head, lines?}``（`express_rules.push.effect`，两产品同一份）；判定没出写账件的不带。"""
    from pearnly_core.express_rules.push import effect

    out = []
    for row in rows:
        item = (found.get("effects") or {}).get(row.get("doc_id"))
        shown = effect.rows(effect.operated(item) if operating else item, row.get("direction") or "", _,
                            [line.get("description") for line in (row.get("face") or {}).get("lines") or ()]) if item else {}
        out.append({**row, "effect": shown} if shown.get("head") else row)
    return out


def _judge(company: str, doc_ids: List[str]):
    if not doc_ids:
        return {}, {}
    from pearnly_core.assistant import write_plan

    return write_plan._judge(company, list(doc_ids))


@in_conversation
def answer(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any], given: Mapping[str, Any]) -> Dict[str, Any]:
    """作答（锁着这一行调）：交文件 ``{"documents": [文件 id]}`` 或题卡 ``{"answers": [{key, value, doc_id?}]}``。
    回 ``{}`` = 收下；``{"refused": {键: 原因}}`` = 不收。改的是 ``doc.documents``，版本由调用方 +1、存。"""
    st = state(doc)
    if FILE_KEY in given:
        files = [str(item) for item in given.get(FILE_KEY) or () if item]
        if not files or not guide_decl.get("intake") or (handed(st) and not stage(guide_decl, doc, ctx).get("again")):
            # 已交过、还在识别或已往下走的不再收；交过的都没识别成的（:func:`stage` 的 ``again``）可以换一份再交
            return {"refused": {FILE_KEY: "not offered"}}
        if not str(ctx.get("company") or "").strip():
            # 对话还没有公司（12-03 #2：从单据页返回后新对话丢了公司）：不交识别。原来产品按站点当前公司兜底，照常识别、照常扣费，
            # 还可能把票收进别的公司
            return {"refused": {FILE_KEY: COMPANY_NEEDED}}
        from pearnly_core.assistant import files as chat_files, sessions
        from pearnly_core.assistant.guide import feeding, registry

        row = sessions.owned(ctx["session"])
        refused = registry.operator_refusal("operator" if row.get("operator_task") else "chat", ctx["company"], ctx["session"])
        if refused:
            # 早先开着的卡：这家公司的账本不能代录，不收文件、不识别、不扣费，卡上说原因（12-22）
            return {"refused": {FILE_KEY: {"code": refused, "text": _fact_text(refused)}}}
        # ``guided``：交识别由这里按顺序交，不另排后台（同一份两边同时交，ERP 收单按请求键查重不加锁，会各建一条）
        chat_files.commit(row, files, via="guide", guided=files)
        # 当场交前几份，其余由后台接着交（一份要存原件、走网络，一次请求里交不完几十份）；识别队列满了的也排着，不算没收下
        made = feeding.hand(guide_decl, {**ctx, **({"guessed": True} if st.get("guessed") else {})}, files[:feeding.NOW])
        todo = [*made["todo"], *files[feeding.NOW:]]
        if not made["batches"] and not todo:
            # 一份都没收下：卡上说产品给的原因（读不了的文件等；原因码按共用原因表翻，翻不出不造字）
            reasons = [_fact_text(str(reason)) for reason in (made.get("refused") or {}).values()]
            text = next((reason for reason in reasons if reason), "")
            return {"refused": {FILE_KEY: {"code": "not accepted", "text": text} if text else "not accepted"},
                    "detail": made.get("refused") or {}}
        kept = {key: value for key, value in st.items() if key not in ("refused", "todo")}   # 换一份再交：上次那几份的拒收不留
        _save_state(doc, {**kept, "files": files, "batches": list(made["batches"]), **({"todo": todo, "lang": getattr(frappe.local, "lang", None) or ""} if todo else {}),
                          **({"refused": made["refused"]} if made.get("refused") else {})})
        if todo:
            feeding.queue(doc.name, str(doc.user or ""))
        return {}
    # 按交来的答案判这张卡（车 2，12-18）：源题答了才判得出的题是页面就地补出来的（:func:`peek`），核答案要对着同一张卡
    now = stage(guide_decl, doc, ctx, answers=_answer_rows(given.get("answers")))
    if now["stage"] != ASKING:
        # 卡是每次现算的：出题到作答之间判定变了（账套资料读到 / 电脑状态变了……），此刻已不在出题。不是人答错了：回「卡变了」，
        # 引擎加版本推事件，页面换成此刻的卡接着走（12-14 erpcowork：原来回拒收、卡原样、按钮点了不动也不说原因）
        return {"changed": "stage"}
    stale = ""
    try:
        rows = check_answers(now["card"], given.get("answers") or [])
    except AnswerError as error:
        if str(error) not in STALE_ANSWERS:
            return {"refused": {"answers": str(error)}}   # 请求本身不成形（不是列表、单条不是对象）：照旧拒收
        # 交来的答案有几条对不上此刻重算的卡（题键 / 选项变了）：同上，页面换新卡。对得上的几条照记（人答过的不丢、新卡上不再问），
        # 对不上的一条都不记、不当问过、不因它留下单，新卡上照此刻的样子再问（12-20 真机：一条对不上就整卡清空，已答的部门跟着丢）
        stale = str(error)
        try:
            rows = _fitting(now["card"], given.get("answers") or [])
        except AnswerError as malformed:
            return {"refused": {"answers": str(malformed)}}
        if not rows:
            return {"changed": stale}
    extra: Dict[str, Any] = {"again": [], "held": [], "follow": []}
    note = lambda: None
    if st.get("operator"):
        from pearnly_core.express_operator import guide_start

        mine = guide_start.one_by_one([row for row in rows if guide_start.own(row["key"])], now["card"].get("questions") or [])
        rows = [row for row in rows if not guide_start.own(row["key"])]
        extra = guide_start.apply(ctx, mine, st["operator"])
        # 卡上这次代录自己的题到此落定（已入账 / 没有入账走产品核对、改月份），提交后再进写账判定（11-25）：这几笔是人对 Express 现状的
        # 回答，独立成立；下面 `record` 的判定是只读的，Cowork 判定开头结束读快照（`transaction.snapshot.require_clean`），没提交就拒
        # （PendingWrites，答「已入账」整张卡失败），改了月份的也接着按新月份重开卡进判定（`run._answer_documents`）
        frappe.db.commit()
        if extra.get("month"):
            return {"restart": True}  # 改了月份：按新月份重开这张卡（引擎重开）
    elif any(row["key"].startswith("operator-") for row in rows):
        # 不是开始前那张卡：别月、已入账、结果不明那几题（:func:`stage`），照开始卡同一个落法
        from pearnly_core.express_operator import guide_start

        mine = guide_start.one_by_one([row for row in rows if guide_start.own(row["key"])], now["card"].get("questions") or [])
        rows = [row for row in rows if not guide_start.own(row["key"])]
        task = guide_start.conversation_task(ctx)
        if task or any(row["key"].startswith(guide_start.RESOLVE_PREFIX) for row in mine):
            extra = guide_start.apply(ctx, mine, task or {})
            frappe.db.commit()  # 核对的结论独立成立，先落库（同上：下面 `record` 的判定只读，见到没提交的写会拒）
            # 答案收下以后再记到任务上
            note = lambda: guide_start.note_entered(task, mine)
    card = {**now["card"], "questions": [q for q in now["card"].get("questions") or ()
                                          if not str(q.get("key") or "").startswith(("operator-", ))]}
    found = record(card, ctx["company"], now["doc_ids"], rows, assume=(now.get("found") or {}).get("_assume"), doc=doc) \
        if now["doc_ids"] else {"status": "answered", "held": []}
    if found["status"] == "refused":
        # 产品按此刻的卡核答案不收（`contracts.expand`：题键不在卡上、值不在选项里……）：也是卡在出题之后变了，同上换新卡重答
        codes = sorted({str(error.get("code") or "") for error in found["errors"] if isinstance(error, Mapping)})
        return {"changed": "record:" + ",".join(codes)}
    base = (now.get("found") or {}).get("_base")
    answered = {row["key"] for row in rows}
    if stale:
        note()
        # 只记下了对得上的几条：问过的只添它们，留下的只添代录自己题落下的（别的题、对不上的那几条在新卡上照问）
        _save_state(doc, {**st, "asked": list(dict.fromkeys([*st["asked"], *answered])),
                          "held": list(dict.fromkeys([*st["held"], *extra["held"]])),
                          "follow": list(dict.fromkeys([*(st.get("follow") or []), *(extra.get("follow") or [])])),
                          "again": list(dict.fromkeys([*(st.get("again") or []), *extra["again"]])),
                          # 「业务对不上」那题没在记下的几条里：不当答了（`record` 没答按不写入算，这里不能把它落成已答）
                          "mismatch": (found.get("mismatch") if any(str(key).startswith(MISMATCH_PREFIX) for key in answered)
                                       else "") or st.get("mismatch")})
        return {"changed": stale}
    asked = list(dict.fromkeys([*st["asked"], *(q["key"] for q in now["card"].get("questions") or ()
                                                if not _not_reached(q, rows)
                                                and (base is None or q["key"] in answered or q["key"] in base
                                                     or str(q["key"]).startswith((LEDGER_PREFIX, MISMATCH_PREFIX, "operator-"))))]))
    note()
    _save_state(doc, {**st, "asked": asked, "held": list(dict.fromkeys([*found["held"], *extra["held"]])),
                      "follow": list(dict.fromkeys([*(st.get("follow") or []), *(extra.get("follow") or [])])),
                      "again": list(dict.fromkeys([*(st.get("again") or []), *extra["again"]])),
                      "mismatch": found.get("mismatch") or st.get("mismatch")})
    return {}


def _not_reached(question: Mapping[str, Any], rows: List[Mapping[str, Any]]) -> bool:
    """这一题挂着条件（``when``），它等的题没答完、或答成了别的值：卡上没出过，不算问过（12-22：物料题选了已有的非库存物料，重判后仍要定
    费用科目，下一轮照问；记成问过就再也不出，票被留下）。"""
    when = question.get("when") or {}
    waits = card_contracts.when_keys(when)
    given = {str(row.get("key") or ""): str(row.get("value") or "") for row in rows}
    values = [given.get(key, "") for key in waits]
    return any(values) and not card_contracts.when_holds(when, values)


def _answer_rows(answers) -> List[Dict[str, str]]:
    """页面交来的答案里成形的那几条（``{key, value, doc_id?}``）；不成形的留给 :func:`check_answers` 拒。"""
    if not isinstance(answers, list):
        return []
    return [{"key": str(row.get("key") or ""), "value": str(row.get("value") or "").strip(),
             **({"doc_id": str(row["doc_id"])} if row.get("doc_id") else {})}
            for row in answers[:card_contracts.MAX_ANSWERS] if isinstance(row, Mapping) and row.get("key") and row.get("value")]


@in_conversation
def peek(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any], given: Mapping[str, Any]) -> Dict[str, Any]:
    """CC 引导卡上点了一道源题、还没交（车 2「开始前一次判全」，12-18）：按卡上此刻的暂答判一次，回此刻该有的整张题卡（同 :func:`view`
    出题那一段的 ``card``），页面把新出现的题就地插在后面、已作废的题连同答案拿掉，不提交、不换卡。

    严格只看（`write_precheck.peek.only_look`）：不落任何记录、不请电脑读（资料没读到的照「在等」判，正式出卡那次照旧会请）、
    结束整笔回滚；权限与正式判定同一套。此刻已不在出题（判定变了）回 ``{"changed": "stage"}``，页面按正常取卡重画。"""
    from pearnly_core.write_precheck import peek as only

    with only.only_look():
        now = stage(guide_decl, doc, ctx, answers=_answer_rows((given or {}).get("answers")))
        if now["stage"] != ASKING:
            return {"changed": "stage"}
        card = {**now["card"], "version": 2, "source": "documents", "ready": False}
        if now["card"].get("facts"):
            card["facts"] = _fact_lines(now["card"]["facts"])
        return {"card": json.loads(json.dumps(card, default=str))}


@in_conversation
def edit(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any], doc_id: str, field: str, value: Any) -> Dict[str, Any]:
    """复核卡就地改一格（锁着这一行调）：只收复核里列着的票；产品写回自己的单。回产品给的这一行或 ``{"refused": 码}``。
    加一行 / 删一行（`write_precheck.review.line_op`）之后这次转成先填票面（:data:`FILL`）：新行还没填完就会判出新题（物料、入不入账），
    不在人填到一半时跳回题卡；填完点「确定」再出判定卡（P3 11-30）。改一格照旧留在复核。"""
    now = stage(guide_decl, doc, ctx)
    if now["stage"] != REVIEW or str(doc_id) not in now["review_docs"] or not guide_decl.get("edit"):
        return {"refused": "not offered"}   # 只办交来的单的业务（``handed``）没有改票面
    found = _call(guide_decl["edit"], ctx, str(doc_id), str(field or ""), value) or {}
    if not found.get("refused") and review_card.line_op(field)[0]:
        _save_state(doc, {**state(doc), "at": FILL})
    elif not found.get("refused") and str(field or "") == review_card.DOC_TYPE and str(doc_id) in _retype(now.get("found") or {}):
        _judge_afresh(guide_decl, doc, ctx, str(doc_id))
    elif not found.get("refused") and not now.get("fill") and str(doc_id) in _refill(now.get("found") or {}) \
            and str(doc_id) not in _refill(stage(guide_decl, doc, ctx).get("found") or {}):
        _judge_afresh(guide_decl, doc, ctx, str(doc_id))   # 缺的都补齐了：从头判它，该问的题照出；还缺着的留在复核里接着填
    return found


def _judge_afresh(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any], doc_id: str) -> None:
    """判成借项 / 贷项的这张改了类型：从头判它。前面因为写不了留下的不算数；它的题按归类键可能同别的票是同一题、已问过，照样再出
    （:func:`reask_held` 同一做法）；写不了的票判不出方向，「业务对不上」那题没包括它，此刻对不上就再问一次。"""
    st = state(doc)
    st["held"] = [item for item in st["held"] if item != doc_id]
    st.pop("at", None)
    _save_state(doc, st)
    now = stage(guide_decl, doc, ctx)
    keys = {str(q.get("key") or "") for q in (now.get("card") or {}).get("questions") or () if doc_id in (q.get("docs") or ())}
    side = _side(str(((now.get("found") or {}).get("directions") or {}).get(doc_id) or ""))
    if st.get("mismatch") and side and side != ctx.get("business"):
        st["mismatch"] = ""
        st["asked"] = [key for key in st["asked"] if not str(key).startswith(MISMATCH_PREFIX)]
    st["asked"] = [key for key in st["asked"] if key not in keys]
    _save_state(doc, st)


@in_conversation
def confirm(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any], consent: str, seen: str | None = None) -> Dict[str, Any]:
    """确定之后（引擎已核过本人、版本、功能、停止；锁着这一行、已落下「已确定」）：

    1. 复核看到的样子此刻还在（``seen``，页面带回来的复核指纹；不一样回 ``{"outcome": "changed"}``，引擎刷新复核卡）；
    2. 写入计划放行（``write_plan.from_page``，逐张重算判定，只写可写的；账套变了不写）；
    3. 按会话模式分叉：直写调声明的 ``confirm``，代录交 ``hand_in``。

    回存进运行记录的结果：``{status, docs, write, held: [{doc_id, reason}], plan, mode}``。"""
    from pearnly_core.assistant import write_plan

    since = frappe.utils.now_datetime()  # 下面逐张核对要几秒，这段时间里点的停止也是对这一次的（D-223）
    now = stage(guide_decl, doc, ctx)
    if now["stage"] != REVIEW:
        return {"outcome": "refused"}
    rows = _marked((_call(guide_decl["review"], ctx, now["review_docs"]) or {}).get("rows") or [], now.get("found") or {}) if now["review_docs"] else []
    _card, versions = _judge(ctx["company"], now["review_docs"]) if not now.get("fill") else ({}, {})
    if seen is not None and str(seen) != _fingerprint(rows, versions):
        return {"outcome": "changed"}
    if now.get("fill"):
        # 票面填好了：不写，转成从判定接着走（出判定卡 → 复核 → 写入）；一张能写的都没有（单号、日期还空着）不放过去
        if not rows or all(row.get("blocking") for row in rows):   # 写不进账本的那几张照旧在写入时留下
            return {"outcome": "refused"}
        _save_state(doc, {**state(doc), "at": ASKING})
        return {"outcome": NEXT}
    # 复核里有写不进账本的格的这次不写；产品没给票面的（例如代录里已经是 ERP 单据的 P: / S:，票面在单据上）照写
    blocked = [row["doc_id"] for row in rows if row.get("blocking")]
    docs = [doc_id for doc_id in now["review_docs"] if doc_id not in blocked]
    retype = _retype(now.get("found") or {})
    why = {row["doc_id"]: review_card.blocked_text(row, frappe._, getattr(frappe.local, "lang", "")) for row in rows if row.get("blocking")}
    why.update({doc_id: text for doc_id, text in retype.items() if text})
    held = [{"doc_id": doc_id, "reason": BLOCKING, **({"reason_text": why[doc_id]} if why.get(doc_id) else {})}
            for doc_id in blocked]
    entered = now.get("entered") or {}
    # 留下的按复核卡上那一行的原因记（写不了 / 结果不明 / 待选择，带已翻好的那句）：原来一律记「待选择」，写不了的（已入账、
    # 缺单号…）在结果卡上也成了「待选择 · 已跳过」（12-14 拼车补验 P3）
    held += [{"doc_id": doc_id, "reason": group["reason"], **({"reason_text": group["text"]} if group.get("text") else {})}
             for group in _held_reasons(now.get("found") or {}, [d for d in now["held"] if d not in entered]) for doc_id in group["docs"]]
    held += [{"doc_id": doc_id, "reason": entered[doc_id].get("reason") or "already_entered", **({"docnum": entered[doc_id]["docnum"]} if entered[doc_id]["docnum"] else {})}
             for doc_id in now["held"] if doc_id in entered]
    held += [{"doc_id": doc_id, "reason": "waiting_for_computer"} for doc_id in now.get("waiting") or ()]
    if not docs:
        return {"status": "nothing_to_write", "docs": now["doc_ids"], "write": [], "held": held}
    plan = write_plan.from_page(ctx["session"], ctx["company"], docs, consent)
    if plan.get("status") != write_plan.STARTED:
        return {"status": plan.get("status") or "failed", "docs": now["doc_ids"], "write": [], "held": held,
                **({"reason": plan["reason"]} if plan.get("reason") else {})}
    held += [{"doc_id": item["doc_id"], "reason": item.get("reason") or "skipped",
              **({"docnum": item["docnum"]} if item.get("docnum") else {})} for item in plan.get("skipped") or ()]
    write = list(plan.get("documents") or ())
    out = {"status": "started", "docs": now["doc_ids"], "write": write, "held": held, "plan": plan["plan"],
           "mode": plan["mode"]}
    if not write:
        return {**out, "status": "nothing_to_write"}
    if plan["mode"] == "operator":
        from pearnly_core.express_operator import api as operator_api

        again = [doc_id for doc_id in state(doc).get("again") or () if doc_id in write]
        out["handed"] = operator_api.hand_in(ctx["company"], plan["operator_task"], write, again=again, book=plan.get("ledger"), since=since)
    else:
        out["confirmed"] = _call(guide_decl["confirm"], ctx, write, consent)
    return out


@in_conversation
def result(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any], stored: Mapping[str, Any] | None) -> Dict[str, Any]:
    """结果卡：这次交出去的每张向产品要写账状态（已入账带单号 / 在写 / 没成带原因）；留下的按确定时记的原因；
    还有在写的 ``wait``（页面过一会儿再取）。顺序同识别出的票。"""
    stored = dict(stored or {})
    earlier = (state(doc).get("earlier") or {}) if doc is not None else {}
    # 写入后要选、转回出题又确定过一次（:func:`reask_written`）：上一次写成 / 留下的那几张照旧列在同一张结果卡上
    docs = list(dict.fromkeys(str(item) for item in (*(earlier.get("docs") or ()), *(stored.get("docs") or ())) if item))
    write = list(dict.fromkeys(str(item) for item in (*(earlier.get("write") or ()), *(stored.get("write") or ())) if item))
    stored["held"] = [*(earlier.get("held") or ()), *(stored.get("held") or ())]
    found = (_call(guide_decl["result"], ctx, write) or {}) if write else {}
    rows = {str(row.get("doc_id")): dict(row) for row in found.get("rows") or () if row.get("doc_id") in write}
    behind = _handing(stored)
    for doc_id in behind & set(rows):
        # 代录一次交几百张：后面几批由后台接着交，还没轮到的是排队，不是「已跳过」
        rows[doc_id] = {"doc_id": doc_id, "status": "queued"}
    for item in stored.get("held") or ():
        rows.setdefault(str(item["doc_id"]), {"doc_id": str(item["doc_id"]), "status": "held",
                                               "reason": str(item.get("reason") or ""),
                                               **({"reason_text": str(item["reason_text"])} if item.get("reason_text") else {})})
    told = _told(stored)
    _name_held(guide_decl, ctx, rows, write)
    for doc_id, docnum in _entered_as(stored).items():
        if rows.get(doc_id, {}).get("status") == "held":
            rows[doc_id].setdefault("docnum", docnum)   # 跳过的是账本里的哪一张（D-24）
    for row in rows.values():
        status, said = told.get(str(row.get("doc_id") or ""), ("", "")) \
            if row.get("status") == "held" and not row.get("reason_text") else ("", "")
        if said:
            # 确定那一刻产品说的原因（提交被网页同一个入账函数拒了、开录前留下……）：结果是事后按记录现状重推的，提交回滚后推不出
            # 真正的原因（12-14 线上实测：单位不符被拒，卡上只写「已跳过」），产品此刻说不出原因时用确定时那一句；产品此刻有原因
            # 的（之后重交过、停在别的原因上）以现状为准。被拒的是「失败」（结果卡状态词 op.doc.notDone，同代录块的「失败」），要人选的才是「已跳过」
            row["reason_text"] = said
            if status == "failed":
                row["status"] = "failed"
        elif not row.get("reason_text") and row.get("reason"):
            text = reason_text(str(row["reason"]))
            if text:
                row["reason_text"] = text
    if stored.get("mode") == "operator" and doc is not None:
        # 代录的单有了结论：照任务的单据行说，和上面的步骤行、收尾那句同一个来源（D-35；产品只说得出「单据在代录中」）。
        # 产品已说写进账本、或在别处（单据页）又排上了的不改：任务的行等回执才更新，会比产品旧
        from pearnly_core.express_operator import feed

        for doc_id, seen in feed.outcomes(doc.session_id, write).items():
            row = rows.get(doc_id)
            if row and row.get("status") not in ("entered", "queued"):
                for key in ("reason", "reason_code", "reason_text", "wait"):
                    row.pop(key, None)
                row.update(seen)
    out = {"status": stored.get("status") or "", "rows": [rows[doc_id] for doc_id in docs if doc_id in rows],
           "wait": bool(found.get("wait") or behind)}
    if stored.get("mode") != "operator" and any(row.get("choose") for row in out["rows"]):
        out["reask"] = True   # 直写写入后有要选的：页面随即调 ``guide_reask`` 让这张卡转回出题（代录的归代录补问卡）
    # 写入计划没建成（确定时 ``reason``）：整次的原因也带上，页面在逐张那几行上面显示
    text = reason_text(str(stored.get("reason") or "")) if stored.get("reason") else ""
    return {**out, "reason_text": text} if text else out


def _handing(stored: Mapping[str, Any]) -> set:
    """代录交单时排着由后台接着交的（`express_operator.tasks.HANDING_IN`）里，此刻还没交出去的。"""
    results = ((stored.get("handed") or {}) if isinstance(stored.get("handed"), Mapping) else {}).get("results") or ()
    late = [str(item.get("doc_id")) for item in results if isinstance(item, Mapping) and item.get("status") == "handing_in"]
    if not late:
        return set()
    from pearnly_core.express_operator import tasks

    return tasks.handing(str(stored["handed"].get("batch") or ""), late)


_CODE = re.compile(r"[a-z][a-z0-9]*(?:[_.:,-][a-z0-9]+)+")


def _said(reason: Any, text: Any = "") -> str:
    """产品给的一句原因：有 ``reason_text`` 照用；``reason`` 在共用原因表里有词条的按表翻；形如原因码（带下划线等分隔的小写串）
    而表里没有的回空（不把码上卡）；其余是产品给的一句话（`frappe.throw` 原文），照用。"""
    text = str(text or "").strip()
    if text:
        return text
    reason = str(reason or "").strip()
    return reason_text(reason) or ("" if _CODE.fullmatch(reason) else reason)


def _name_held(guide_decl, ctx, rows, write) -> None:
    """确定时就留下的那几张（没交出去）：行上也写用户认得的单号，向产品要同一份结果、只取票号与账本单号（原来只写「单据」，D-24）。"""
    nameless = [doc_id for doc_id, row in rows.items() if doc_id not in write and not row.get("doc_no")]
    if not nameless or not guide_decl.get("result"):
        return
    for row in (_call(guide_decl["result"], ctx, nameless) or {}).get("rows") or ():
        if str(row.get("doc_id")) in nameless:
            rows[str(row["doc_id"])].update({key: row[key] for key in ("doc_no", "docnum") if row.get(key)})


def _entered_as(stored: Mapping[str, Any]) -> Dict[str, str]:
    """同一张票已写进账本、这次跳过的 → 那张在账本里的单号（写入计划与代录交单的 ``skipped`` 都带 ``docnum``）。"""
    handed = stored.get("handed") if isinstance(stored.get("handed"), Mapping) else {}
    return {str(item["doc_id"]): str(item["docnum"]) for item in (*(stored.get("held") or ()), *(handed.get("skipped") or ()))
            if isinstance(item, Mapping) and item.get("doc_id") and item.get("docnum")}


def _told(stored: Mapping[str, Any]) -> Dict[str, tuple]:
    """确定那一刻产品对没交出去的单说的 ``{单: (状态, 一句)}``：直写是声明 ``confirm`` 回的 ``docs``（``held`` 留下要人定 /
    ``failed`` 提交被拒），代录是 ``hand_in`` 回的 ``results`` 里开录前就没交成的（``failed``）与 ``skipped`` 里没交的（``held``）。交出去的（在写、已入账）不在里面。"""
    told: Dict[str, tuple] = {}
    confirmed = stored.get("confirmed") if isinstance(stored.get("confirmed"), Mapping) else {}
    for item in confirmed.get("docs") or ():
        if isinstance(item, Mapping) and str(item.get("status") or "") not in ("queued", "entered"):
            text = _said(item.get("reason"), item.get("reason_text"))
            if text and item.get("doc_id"):
                told[str(item["doc_id"])] = (str(item.get("status") or ""), text)
    handed = stored.get("handed") if isinstance(stored.get("handed"), Mapping) else {}
    for item in handed.get("results") or ():
        if isinstance(item, Mapping) and str(item.get("status") or "") == "failed":
            text = _said(item.get("reason"), item.get("reason_text"))
            if text and item.get("doc_id"):
                told[str(item["doc_id"])] = ("failed", text)
    # 代录交单时没交的（同一张票已写进账本、结果不明、不在待录清单里…）：照「已跳过」，带交单时的原因（12-14 拼车补验 P4：
    # 只写「已跳过」不说为什么）
    for item in handed.get("skipped") or ():
        if isinstance(item, Mapping) and item.get("doc_id") and str(item["doc_id"]) not in told:
            text = _said(item.get("reason"), item.get("reason_text"))
            if text:
                told[str(item["doc_id"])] = ("held", text)
    return told


@in_conversation
def search(guide_decl: Mapping[str, Any], doc, ctx: Dict[str, Any], key: str, txt: str = "", start: int = 0,
           page_length: int = 20) -> Dict[str, Any]:
    """题卡上带服务端搜索的那一题（科目、物料、对方）翻页 / 搜索：转写账判定的搜索（同第 1 期卡）。"""
    now = stage(guide_decl, doc, ctx)
    question = next((q for q in (now.get("card") or {}).get("questions") or () if q.get("key") == key and q.get("search")), None)
    if now["stage"] != ASKING or question is None:
        frappe.throw(_("Invalid request"))
    found = precheck_api.search(ctx["company"], (question.get("docs") or [""])[0], question["search"], txt, start, page_length)
    return found if isinstance(found, dict) else {"options": list(found or ())}


__all__ = ["ASKING", "AnswerError", "COMPANY_NEEDED", "assumed_card", "peek", "reask_held", "reask_written", "reject", "rejected", "restore", "route", "route_of", "routed", "FILES", "FILE_KEY", "FILL", "FOLLOW", "NEXT", "LEDGER_PREFIX", "MISMATCH_PREFIX", "READING", "REVIEW",
           "SKIP", "answer", "card_for", "check_answers", "confirm", "edit", "following", "handed", "held_on_card", "initial", "opened", "still_here", "ledger_question",
           "mismatch_question", "needs_card", "record", "result", "search", "stage", "state", "view"]
