"""代录开始前那张卡并进引导（A4，多产品共用；约定「A4-代录开始前题卡-约定-11-16」）。

代录任务还在准备中时，开始前只出一张题卡：开一次 documents 引导运行（``guide.run.start(..., doc_ids=…)``），单据是这家公司这个月
的完整待录清单（资料区、网页 / LINE 进来的、上传过的 ``I:``，同写入计划 `api.waiting` 那份，不看页面加载了几页）。
题由写账前置判定出（开始卡、预选卡、引导卡三张合一，`guide.documents`）；原开始卡上的三样非题内容在这里变成卡上的「做不做」题：

- 同一张票已写进 Express（``written``，默认跳过）：跳过 / 再录一次（答再录一次的进 ``again``，交 `hand_in`）；
- 上次写入结果不明、原来那台电脑核不了的：没有入账 / 已入账（答了走 `products.resolve`）；能核的不问，照常交、由那台去核（12-24）；
- 这个月一张可录的都没有、别的月份有：各月几张（服务端数，`products.elsewhere`）+ 留在这个月；选了月份改任务月份
  （`sessions.move`，同对话上方的月份），按新月份重开这张卡；
- 本人放进这次代录、票面不是任务月份的（资料行带 ``other_month``，P4 11-24）：「票面 X 月 · 本对话 Y 月」——放进本次代录照录（按票面
  日期）/ 这次不录。原来不问就交（ERP）或交不进（Cowork 引导交的文件没记进任务批次，整批「请求无效」）。照录写进本对话账套：
  票面日期不在它的会计期间里时推送停在「期间不符」，不会写进别的账套。

已写进账本的同一张票有两张起，前面加一道总题（用户 12-23「合并和逐张做成可选」）：全部不入账 / 全部再写一次 / 逐张选择，选逐张才
接着出每张一题；只有一张时没有总题（:func:`_again_questions`）。

都不预选（「做不做」类）。月份与张数是服务端数的，卡上的字照它出。
"""
from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Mapping

import frappe
from frappe import _

from pearnly_core.assistant.guide import reasons
from pearnly_core.express_operator import same_ticket

AGAIN_PREFIX = "operator-again|"
AGAIN_ALL_PREFIX = "operator-again-all|"
RESOLVE_PREFIX = "operator-resolve|"
MONTH_KEY = "operator-month"
OTHER_PREFIX = "operator-other|"
FOLLOW = "follow"
AGAIN, SKIP = "again", "skip"
EACH = "each"
ALL = "operator_again_all"  # 总题的类
ENTERED, NOT_ENTERED = "entered", "not_entered"
STAY = "stay"
MONTHS_SHOWN = 3
PAGE = 50
# 总题题下先列几张（票号 · 账本单号），其余写「另有 N 张」：手机一屏放得下题下说明与三个选项；每张的都能在「逐张选择」里看到
AGAIN_LISTED = 5
ENTERED_TITLE, TWIN_TITLE = "guide.q.operator_again", "guide.q.operator_twin"


def _candidates(company: str, period: str) -> List[Dict[str, Any]]:
    """这个月等着录的单（资料分页取全，去掉人移到「不入账」的），按产品的资料顺序。"""
    from pearnly_core.express_operator import api, products

    rows, offset = [], 0
    while True:
        found = products.sources(company, str(period or ""), offset, PAGE)  # loop-query: 资料按页取全，最多 SOURCES_MAX 张
        page = [row for row in found.get("documents") or [] if isinstance(row, dict) and row.get("doc_id")]
        rows += page
        following = found.get("next_offset")
        if not page or following is None or int(following) <= offset or len(rows) > api.SOURCES_MAX:
            break
        offset = int(following)
    rows = list({str(row["doc_id"]): row for row in rows}.values())
    return [row for row in rows if row.get("group") != "skip"]


def _business(rows) -> str:
    """开这次引导用哪份声明（两份产品函数相同）：有采购票按采购，否则销售。只决定卡头的业务名。
    还没有单、本人又没有采购权限的（只勾了销售）按销售开：声明各判各的权限，按采购开会整张卡打不开。"""
    from pearnly_core.assistant.guide import registry

    if rows and all(str(row.get("kind") or row.get("group") or "") == "sales" for row in rows):
        return "sales"
    mine = registry.offered().get("operator", [])
    return "sales" if "purchase" not in mine and "sales" in mine else "purchase"


def start(task_name: str) -> Dict[str, Any]:
    """代录任务准备中：开（或重开）这次开始前的那张卡。本人、任务还在准备中才开。回引导运行的样子。"""
    from pearnly_core.assistant.guide import run
    from pearnly_core.express_operator import api, tasks

    task = tasks.read(task_name)
    if task.get("status") != "preparing":
        frappe.throw(_("Invalid request"))
    rows = _candidates(task["company"], task.get("period") or "")
    if len(rows) > api.SOURCES_MAX:
        api.too_many()
    return run.start(str(task.get("session_id") or ""), _business(rows), doc_ids=[str(row["doc_id"]) for row in rows],
                     at="asking", operator={"task": task_name, "period": str(task.get("period") or "")})


def _precheck(company: str, doc_ids: List[str]) -> List[Dict[str, Any]]:
    from pearnly_core.express_operator import products

    return _each(doc_ids, lambda ids: products.precheck(company, ids).get("documents") or [], "operator.precheck")


def _each(doc_ids: List[str], read, where: str) -> List[Dict[str, Any]]:
    """按批问产品；一张单数据读坏只少它自己这几题（同 `api.waiting`），不让整张卡打不开——它写不写得了由写账判定说。"""
    from pearnly_core.express_operator import api, isolate

    out = []
    for start_at in range(0, len(doc_ids), api.BATCH_MAX):
        found, _broken = isolate.each(read, doc_ids[start_at:start_at + api.BATCH_MAX], where)  # loop-query: 按批问，最多 SOURCES_MAX 张
        out += [doc for doc in found if isinstance(doc, dict)]
    return out


def _whether(key: str, kind: str, docs: List[str], options: List[Dict[str, Any]], params: Mapping[str, Any]) -> Dict[str, Any]:
    return {"key": key, "kind": kind, "group": "book", "tier": "whether", "input": "choice", "title_key": f"guide.q.{kind}",
            "title_params": dict(params), "docs": list(docs), "count": len(docs), "options": options, "preselected": "",
            "remember": False, "free": False}


def questions(ctx: Mapping[str, Any], doc_ids: List[str], operator: Mapping[str, Any], again: List[str],
              follow=()) -> List[Dict[str, Any]]:
    """卡上这次代录自己的题（放在写账判定的题前面）：没有单时问月份；写过的问再录不录；结果不明的问入没入账。"""
    from pearnly_core.express_operator import api, products, tasks

    company = str(ctx.get("company") or "")
    if not doc_ids:
        months = products.elsewhere(company, operator.get("period") or "")[:MONTHS_SHOWN]
        if not months:
            return []
        options = [{"code": item["month"], "name": f"{item['month']} · {item['count']}"} for item in months]
        options.append({"code": STAY, "label_key": "guide.option.operator_month.stay"})
        return [_whether(MONTH_KEY, "operator_month", [], options, {"count": sum(item["count"] for item in months)})]
    found = _precheck(company, doc_ids)
    out = [*other_month(ctx, doc_ids, operator, follow),
           *_again_questions([doc for doc in same_ticket.marked(found, same_ticket.repeats(
               company, doc_ids, again, task=str(operator.get("task") or ""), out=same_ticket.settled(found), first=lambda: api._own(operator.get("task"))))
                              if doc.get("state") == "written" and str(doc.get("doc_id") or "") not in again])]
    for doc in found:
        doc_id = str(doc.get("doc_id") or "")
        label = str(doc.get("ref") or doc_id)
        if doc.get("state") == "blocked" and doc.get("reason") == tasks.RESULT_UNKNOWN:
            out.append(_unknown_question(doc_id, label))
    return out


def _unknown_question(doc_id: str, label: str) -> Dict[str, Any]:
    return _whether(RESOLVE_PREFIX + doc_id, "operator_resolve", [doc_id],
                    [{"code": ENTERED, "label_key": "guide.option.operator_resolve.entered"},
                     {"code": NOT_ENTERED, "label_key": "guide.option.operator_resolve.not_entered"}], {"label": label})


def unknown_questions(found: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """不是开始前那张卡（直写引导、代录对话里按菜单处理的单）：判定里上次写入结果不明、原来那台电脑核不了的，出开始前卡同一道题
    （用户 12-24 各入口一个做法）。能核的产品不给这个原因，照常往下走、由那台去核。"""
    from pearnly_core.write_precheck import contracts as card

    facts = [fact for fact in found.get(card.UNKNOWN) or () if isinstance(fact, Mapping) and fact.get("doc_id")]
    if not facts:
        return []
    from pearnly_core.express_operator import tasks

    return [_unknown_question(str(fact["doc_id"]), str(fact.get("ref") or fact["doc_id"])) for fact in facts
            if fact.get("reason") == tasks.RESULT_UNKNOWN]


def _again_questions(docs: List[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """已写进账本的几张怎么问（两个入口都经这里）：一张照旧一题；两张起前面加总题，每张那题等总题答「逐张选择」才出（``when``）。
    总题的键带这几张票的指纹：出题到作答之间又多一张，旧的「全部」对不上此刻的卡、不收，不会算到人没看见的那张头上。"""
    each = [_again_question(doc) for doc in docs]
    if len(each) < 2:
        return each
    ids = [question["docs"][0] for question in each]
    key = AGAIN_ALL_PREFIX + hashlib.sha256("\n".join(sorted(ids)).encode("utf-8")).hexdigest()[:20]
    named = [" · ".join(part for part in (q["title_params"]["label"], q["detail"]) if part) for q in each[:AGAIN_LISTED]]
    more = len(each) - len(named)
    if more:
        named.append(_("guide.more_documents").format(more))
    whole = _whether(key, ALL, ids,
                     [{"code": SKIP, "label_key": "guide.option.operator_again_all.skip"},
                      {"code": AGAIN, "label_key": "guide.option.operator_again_all.again"},
                      {"code": EACH, "label_key": "guide.option.operator_again_all.each"}],
                     {"label": "、".join(named)})
    if any(question["title_key"] != ENTERED_TITLE for question in each):
        whole["title_key"] = TWIN_TITLE
    return [whole, *({**question, "when": {"key": key, "value": EACH}} for question in each)]


def one_by_one(rows: List[Mapping[str, str]], questions: List[Mapping[str, Any]]) -> List[Dict[str, str]]:
    """总题的答案摊成每张的答案（之后全照每张那题落）：答「全部…」的按题上的单逐张填、随它交来的每张答案不算；答「逐张选择」、
    或没答总题的，每张照各自交来的。"""
    whole = {str(q["key"]): list(q.get("docs") or ()) for q in questions if q.get("kind") == ALL}
    picked = next((row for row in rows if row["key"] in whole), None)
    rest = [dict(row) for row in rows if row["key"] not in whole]
    if picked is None or picked["value"] == EACH:
        return rest
    return [*(row for row in rest if not row["key"].startswith(AGAIN_PREFIX)),
            *({"key": AGAIN_PREFIX + doc_id, "value": picked["value"]} for doc_id in whole[picked["key"]])]


def note_entered(task: Mapping[str, Any] | None, rows: List[Mapping[str, str]]) -> None:
    """对话交票的引导卡上答了「已入账」的几张，也记到还没开始的代录任务上：引导卡办完，同一段对话的开始前卡不再问同几张。"""
    from pearnly_core.express_operator import tasks

    chosen = {row["key"][len(AGAIN_PREFIX):]: row["value"] for row in rows if row["key"].startswith(AGAIN_PREFIX)}
    if task and chosen and tasks.read(task["task"]).get("status") == "preparing":
        tasks.choose_entered(task["task"], chosen)


def _again_question(doc: Mapping[str, Any]) -> Dict[str, Any]:
    """另一张还没写完的（``reason``，`same_ticket`）标题写「重复单据」，题下写那张此刻怎样。同一张票已写进账本：「已入账」——不入账 / 再写一次，每张一题、不预选。题下说清是哪张：票号 · 账本里那张的单号（D-24）。"""
    doc_id, ref, docnum = (str(doc.get(key) or "") for key in ("doc_id", "ref", "docnum"))
    found = _whether(AGAIN_PREFIX + doc_id, "operator_again", [doc_id],
                     [{"code": SKIP, "label_key": "guide.option.operator_again.skip"},
                      {"code": AGAIN, "label_key": "guide.option.operator_again.again"}],
                     {"label": ref or doc_id, "docnum": docnum})
    reason = str(doc.get("reason") or "")
    if reason in same_ticket.STANDING:
        found["title_key"], found["title_params"]["reason"] = TWIN_TITLE, reason
        return {**found, "detail": "" if reason == same_ticket.TWICE else reasons.text(reason)}
    return {**found, "detail": docnum}  # 页面在题下写「票号 · 单号」（票号即 ``label``）


def entered_before(ctx: Mapping[str, Any], doc_ids: List[str], again: List[str], task: str = "", skipped=(), first=None) -> List[Dict[str, Any]]:
    """在代录对话里交的票（不是开始前那张卡）：同一张票已写进账本的，出开始前卡那同一道题（用户 12-23：「也问一句，两个入口保持一致」）。
    ``again``：这次已答了再写一次的，不再问。只问产品「是不是已写进账本」（`products.written`），不做整套预检：取卡、作答都要经这里。"""
    from pearnly_core.express_operator import api, products

    company, wanted = str(ctx.get("company") or ""), [doc_id for doc_id in doc_ids if doc_id not in {*(again or ()), *skipped}]
    found = _each(wanted, lambda ids: products.written(company, ids), "operator.written")
    known = {str(doc.get("doc_id") or "") for doc in found}
    twice = same_ticket.repeats(company, doc_ids, again, skipped, task, out=known, first=first or (lambda: api._own(task)))  # 答过的也要在场：第三张要看得见前两张
    order = {doc_id: at for at, doc_id in enumerate(wanted)}
    found += [{"doc_id": doc_id, **twin} for doc_id, twin in twice.items() if doc_id in wanted and doc_id not in known]
    return _again_questions(sorted(found, key=lambda doc: order.get(str(doc.get("doc_id") or ""), len(order))))


def listed_entered(task: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """待录清单的开始前卡（`api.entered_questions`）：这个任务这个月整份清单里已写进账本、还没答的，出对话交票那同一道题。
    用户在对话里说了这次不录的不问。题已按本轮语言翻好。"""
    from pearnly_core.assistant.guide import documents
    from pearnly_core.express_operator import api, tasks

    company = str(task.get("company") or "")
    left, chosen = tasks.left_out(frappe._dict(left_out=task.get("left_out"))), tasks.entered_choices(task.get("name")) or {}
    wanted = [str(row["doc_id"]) for row in _candidates(company, str(task.get("period") or "")) if str(row["doc_id"]) not in left]
    found = entered_before({"company": company}, wanted, [d for d in wanted if chosen.get(d) == AGAIN], str(task.get("name") or ""),
                           [d for d in wanted if chosen.get(d) == SKIP], lambda: api._own(task.get("name"))) if wanted else []
    return documents.translated(found)


def other_month(ctx: Mapping[str, Any], doc_ids: List[str], operator: Mapping[str, Any], follow=()) -> List[Dict[str, Any]]:
    """这次的单里票面不是任务月份的（资料行带 ``other_month``）：每张一题「票面 X 月 · 本对话 Y 月」，照录 / 本次不录，不预选、不记住。
    ``follow``：这次已答了照录的（运行状态里记着），不再问。"""
    wanted = set(doc_ids) - set(follow or ())
    if not wanted:
        return []
    period = str(operator.get("period") or "")
    rows = [row for row in _candidates(str(ctx.get("company") or ""), period)
            if row.get("other_month") and str(row["doc_id"]) in wanted]
    return [_whether(OTHER_PREFIX + str(row["doc_id"]), "operator_other", [str(row["doc_id"])],
                     [{"code": FOLLOW, "label_key": "guide.option.operator_other.follow"},
                      {"code": SKIP, "label_key": "guide.option.operator_other.skip"}],
                     {"label": str(row.get("ref") or row["doc_id"]), "month": str(row["other_month"]), "period": period})
            for row in rows]


def conversation_task(ctx: Mapping[str, Any]) -> Dict[str, str] | None:
    """这次引导开在代录对话里、又不是开始前那张卡（按菜单交的票）：``{task, period}``，同开始卡的 ``operator``；不是代录对话回 None。"""
    from pearnly_core.assistant import sessions

    if not ctx.get("session"):
        return None
    task = (sessions.owned(str(ctx["session"])) or {}).get("operator_task")
    return {"task": str(task), "period": str(ctx.get("period") or "")} if task else None


def own(key: str) -> bool:
    return key == MONTH_KEY or key.startswith((AGAIN_PREFIX, AGAIN_ALL_PREFIX, RESOLVE_PREFIX, OTHER_PREFIX))


def apply(ctx: Mapping[str, Any], rows: List[Dict[str, str]], operator: Mapping[str, Any]) -> Dict[str, Any]:
    """落下卡上这几题的答案（不交给写账判定）：``{again: [加进再录的单], held: [这次不录的单], follow: [别月照录的单], month?: 新月份}``。
    已入账 / 没有入账走产品的核对（`products.resolve`，权限由它核：直写的人不一定能代录）；月份走 `sessions.move`（同对话上方的月份，任务跟着改）。"""
    from pearnly_core.assistant import sessions
    from pearnly_core.express_operator import products

    company = str(ctx.get("company") or "")
    out: Dict[str, Any] = {"again": [], "held": [], "follow": []}
    month = next((row["value"] for row in rows if row["key"] == MONTH_KEY), "")  # 一张卡至多一道月份题
    if month and month != STAY and month in {item["month"] for item in products.elsewhere(company, operator.get("period") or "")}:
        found = frappe.db.get_value(sessions.SESSION, {"session_id": ctx["session"], "user": frappe.session.user},
                                    ["project", "project_scope"], as_dict=True) or {}
        out["month"] = sessions.move(ctx["session"], found.get("project") or "", period=month,
                                     scope=found.get("project_scope") or "")["period"]
        return out
    for row in rows:
        key, value = row["key"], row["value"]
        if key.startswith(AGAIN_PREFIX):
            doc_id = key[len(AGAIN_PREFIX):]
            out["again" if value == AGAIN else "held"].append(doc_id)
        elif key.startswith(OTHER_PREFIX):
            # 照录的记进运行状态（不再问、照交）；本次不录的这次留下
            out["follow" if value == FOLLOW else "held"].append(key[len(OTHER_PREFIX):])
        elif key.startswith(RESOLVE_PREFIX):
            doc_id = key[len(RESOLVE_PREFIX):]
            if value in (ENTERED, NOT_ENTERED):
                products.resolve(company, doc_id, value == ENTERED)  # loop-query: 卡上答了几张就标几张（结果不明的单很少）
            if value == ENTERED:
                out["held"].append(doc_id)
    return out


def card_head(ctx: Mapping[str, Any], doc_ids: List[str], operator: Mapping[str, Any]) -> Dict[str, Any]:
    """卡头（不是题）：写进哪家 · 哪本账套 · 哪台电脑（同开始卡 `writeLine` 的口径，按任务会话的本对话账套）、没电脑能写时那句。"""
    from pearnly_core.express_operator import api, products

    company = str(ctx.get("company") or "")
    found = api.precheck(company, doc_ids[:api.BATCH_MAX], task=str(operator.get("task") or "")) if doc_ids else {"targets": []}
    words = products.computer_words(company, frappe.session.user)
    return {"targets": list(found.get("targets") or ()), **({"computer": words} if words else {})}


__all__ = ["AGAIN", "AGAIN_ALL_PREFIX", "AGAIN_PREFIX", "ALL", "EACH", "ENTERED", "MONTH_KEY", "NOT_ENTERED", "RESOLVE_PREFIX", "SKIP", "STAY", "apply", "card_head",
           "entered_before", "listed_entered", "note_entered", "one_by_one", "own", "questions", "start", "unknown_questions"]
