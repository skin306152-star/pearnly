"""代录：这次要写的单里，同一张票有两张、或另一张还没写完（多产品共用，D-209）。

「同一张票已写进账本」由产品按自己的判据找（``written`` 钩子、预检的 ``written``），它看得见的只有已经交进写账队列的。两种看不见：这次一起写的
几张里另一张还没交；另一张在代录任务里等电脑、等后台接着交，还没到产品的队列。这里补这两种，判据仍是产品那一份（``tickets`` 钩子给每张单一个键，
键相同就是同一张票），问法也是同一道题（不入账 / 再写一次，`guide_start._again_questions`）。只读。

同一张票的几张里排最前面的那张（这段对话自己的在前，再按编号）不用问（还能写、没说不入账的里面），别的每张都要人说过：说「再写一次」的写，没说的问。交单那一刻才撞见另一张
（别处刚写成、排队的先写成了）的，不悄悄跳过，停下进「需要处理」卡，问同一题（:func:`ask`）。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List

import frappe

from pearnly_core.express_operator.contracts import QUEUED, STANDING, TWICE, UNKNOWN

def _waiting_elsewhere(company: str, task: str) -> List[str]:
    """开着的代录任务里还没到产品队列的单（等电脑、等后台接着交），这家公司、与 ``task`` 写同一本账套的；哪一本说不出的也算。"""
    from pearnly_core.express_operator import tasks

    items = tasks.waiting_documents()
    if not items:
        return []
    mine = set(frappe.get_all(tasks.DOCTYPE, filters={"name": ["in", sorted({item["task"] for item in items})],  # bounded: 开着的代录任务
                                                      "company": company, "product": tasks.site_product()}, pluck="name", limit_page_length=0))
    book = tasks._ledger_id(task) if task else ""
    other = {name for name in mine if name != task and book and tasks._ledger_id(name) not in ("", book)}  # loop-query: 这家公司开着的几个任务
    return [str(item["doc_id"]) for item in items if item["task"] in mine - other]


def _named(company, doc_ids) -> Dict[str, Dict[str, str]]:
    from pearnly_core.express_operator import products

    return products.tickets(company, doc_ids) if len(doc_ids) > 1 and products.names_tickets() else {}


def repeats(company: str, doc_ids: Iterable[str], again=(), skipped=(), task: str = "", among=None, out=(), first=None) -> Dict[str, Dict[str, str]]:
    """``doc_ids`` 里要问的：另有一张相同、那张还没写完，``{单: {"ref", "reason"}}``。``again`` / ``skipped``：说了再写一次 / 不入账的。
    ``out``：产品已说写过或写不了的，不当最前面那张。``among``：这次点名只写这几张，别的不比。``first``：回这段对话自己的单（有相同的才取），
    排在整月待录的前面——计划没点名时只写它们。"""
    wanted = [str(doc_id) for doc_id in dict.fromkeys(doc_ids) if among is None or doc_id in among]
    ahead = _waiting_elsewhere(company, task) if wanted else []
    named = _named(company, list(dict.fromkeys([*ahead, *wanted])))
    groups: Dict[str, List[str]] = {}
    for doc_id in wanted:
        if doc_id in named:
            groups.setdefault(named[doc_id]["key"], []).append(doc_id)
    waits: Dict[str, List[str]] = {}
    for doc_id in ahead:
        if doc_id in named:
            waits.setdefault(named[doc_id]["key"], []).append(doc_id)
    again, skipped, gone, own, found = set(again or ()), set(skipped or ()), set(out or ()), None, {}
    for key, docs in groups.items():
        if len(docs) < 2 and not waits.get(key):
            continue
        if own is None:
            own = set(first() or ()) if first else set()
        docs = sorted(docs, key=lambda doc_id: (doc_id not in own, doc_id))  # 次序固定，不随传进来的：引导卡、待录清单、交单的次序不一样，各算各的会把没问过的那张当成要问的
        # 已在排的那张早就定了写；别的里最前面还能写的那张不用问，说不入账的不占这个位置
        open_ones = [doc_id for doc_id in docs if doc_id in waits.get(key, ())]
        lead = next((doc_id for doc_id in docs if doc_id not in skipped and doc_id not in gone), None) if not waits.get(key) else None
        for doc_id in docs:
            others = lead is not None and lead != doc_id or any(other != doc_id for other in waits.get(key, ()))
            same_doc = named[doc_id].get("doc") and any(named[o].get("doc") == named[doc_id]["doc"] for o in ([lead] if lead else waits.get(key, ())) if o != doc_id)
            if doc_id in again or doc_id in open_ones or not others or same_doc:
                continue
            found[doc_id] = {"ref": named[doc_id]["ref"], "reason": QUEUED if waits.get(key) else TWICE}
    return found


def settled(documents) -> set:
    """产品已说写过、或写不了的那几张。"""
    return {str(doc.get("doc_id")) for doc in documents if isinstance(doc, dict) and doc.get("state") in ("written", "blocked")}


def marked(documents: List[Any], found: Dict[str, Dict[str, str]]) -> List[Any]:
    """预检的结果里把 :func:`repeats` 找到的标成 ``written``（带原因）；产品已经标了的、写不了的照产品说的。"""
    return [{"doc_id": doc["doc_id"], "docnum": "", "state": "written", **found[str(doc["doc_id"])]}
            if isinstance(doc, dict) and str(doc.get("doc_id") or "") in found and doc.get("state") not in ("written", "blocked") else doc
            for doc in documents]


def mates(company: str, doc_ids: Iterable[str], again: Iterable[str]) -> Dict[str, List[str]]:
    """没答过「再写一次」的单 → 任务里与它相同、人说了再写一次的那几张：``{单: [相同的单]}``，交单时查重不把它们当另一张（那几张本来就是
    人同意另写的，先交的进了队列，前面这张不能反被当成重复）。别处写成的不在里面，照旧停下问。"""
    again, ids = {str(doc_id) for doc_id in again or ()}, [str(doc_id) for doc_id in dict.fromkeys(doc_ids)]
    named = _named(company, ids) if again & set(ids) else {}
    agreed: Dict[str, List[str]] = {}
    for doc_id in ids:
        if doc_id in again and doc_id in named:
            agreed.setdefault(named[doc_id]["key"], []).append(doc_id)
    return {doc_id: agreed[named[doc_id]["key"]] for doc_id in ids if doc_id not in again and doc_id in named and named[doc_id]["key"] in agreed}


KIND = "operator_again"
ASK = "choice_needed:" + KIND  # 行上的原因：两产品的原因表都按「要人选」说
SKIP, AGAIN = "skip", "again"


def standing(doc) -> str:
    """另一张此刻怎样，一句：账本里的单号 / 排队中 / 结果不明。"""
    from pearnly_core.assistant.guide import reasons

    reason = str(doc.get("reason") or "")
    if reason == TWICE:
        return ""
    return reasons.text(reason) if reason in STANDING else " · ".join(part for part in (reasons.text("already_entered"), str(doc.get("docnum") or "")) if part)


def ask(company: str, doc, documents: List[Any], mates=None) -> List[Any]:
    """「需要处理」卡的预检行：交单时撞见另一张的那几张（:data:`ASK`）加上这一题，按此刻的情形重新核；另一张没写成了的不问，照常再交。"""
    from pearnly_core.express_operator import products

    stopped = {row.doc_id for row in doc.get("documents") or [] if row.state == "not_done" and row.reason == ASK}
    ids = [str(item["doc_id"]) for item in documents if isinstance(item, dict) and str(item.get("doc_id")) in stopped]
    found = {str(row["doc_id"]): row for row in products.written(company, ids, mates)} if ids else {}
    out = []
    for item in documents:
        twin = found.get(str(item.get("doc_id"))) if isinstance(item, dict) else None
        if not twin:
            out.append(item)
            continue
        need = {"kind": KIND, "subject": str(twin["doc_id"]), "label": " · ".join(part for part in (str(twin.get("ref") or ""), standing(twin)) if part), "current": "",
                "options": [{"code": SKIP, "name": frappe._("guide.option.operator_again.skip")}, {"code": AGAIN, "name": frappe._("guide.option.operator_again.again")}]}
        out.append({"doc_id": item["doc_id"], "ref": str(twin.get("ref") or ""), "state": "choose", "reason": ASK, "needed": [need]})
    return out


def take(answers) -> tuple:
    """把这一题的答案取出来（产品不认它）：``(其余答案, {单: skip / again})``。"""
    rest, picked = {}, {}
    for doc_id, given in (answers or {}).items():
        mine = [item for item in given or () if isinstance(item, dict) and item.get("kind") == KIND]
        rest[doc_id] = [item for item in given or () if item not in mine]
        if mine and mine[-1].get("value") in (SKIP, AGAIN):
            picked[str(doc_id)] = str(mine[-1]["value"])
    return rest, picked


__all__ = ["AGAIN", "ASK", "KIND", "QUEUED", "SKIP", "STANDING", "TWICE", "UNKNOWN", "ask", "marked", "mates", "repeats", "settled", "standing", "take"]
