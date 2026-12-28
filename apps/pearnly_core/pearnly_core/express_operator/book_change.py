"""代录：单子交了一部分，对话的账套又换了（多产品共用，D-211，用户 12-28 定）。

一次交几百张时后台分批接着交、电脑没好的等好了再交；这期间用户在右栏换了账套，剩下的原来直接写进新选的那本、不再确认。现在每一行记着
交它时是哪本（``handed_ledger``），再交之前核一次：不是同一本就停下，并进停下等人的那张卡，问一次「账套」——原来那本 / 现在这本，题上写
原来那本已写几张、还有几张。答原来那本，对话的账套换回去（写哪本始终以对话选的为准）；答现在这本，照新的写，按原来那本答过的不带过去。

经写入计划交的（:data:`tasks.WRITE`）不问：照计划复述过的那本写（`api.hand_in` 的 ``ledger``）。交一批的途中账套钉住（`ledger.held`）：
交到一半换了，这一批仍写进开始时那本，下一批再停。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List

import frappe
from frappe import _

KIND, SUBJECT = "account_set", "@handed"
REASON = "choice_needed:operator_ledger"  # 行上的原因：两产品的原因表都按「要人选」说


def _now(name) -> Dict[str, Any]:
    from pearnly_core.assistant import ledger

    found = ledger.of_task(name) or {}
    return {"id": str(found.get("id") or ""), "names": {item["id"]: item["label"] for item in found.get("options") or ()}}


def _is(company, left, right) -> bool:
    from pearnly_core.assistant import ledger

    return ledger.same(company, left, right)


def changed(doc, rows, now="") -> List[Any]:
    """``rows`` 里交的时候不是此刻这一本的。以前的行没记、此刻没选账套（产品自己会停下说未选账套）的不算。"""
    marked = [row for row in rows if row.get("handed_ledger")]
    now = (now or _now(doc.name)["id"]) if marked else ""
    return [row for row in marked if not _is(doc.company, row.handed_ledger, now)] if now else []


def stop_reason(row, asked=True) -> str:
    """停下的原因；答过（``asked``）又一次停下的换个写法——题面变了（又换了一本、原来那本选不回去），页面要出一张新的卡，不停在已答的那张。"""
    before = str(row.get("reason") or "")
    if row.state != "not_done" or not before.startswith(REASON):
        return REASON
    if not asked:
        return before
    return f"{REASON}:{int(before[len(REASON) + 1:] or 1) + 1}"


def mark(doc, rows, now="") -> None:
    """这几行这次交给了哪本。"""
    now = now or _now(doc.name)["id"]
    for row in rows if now else ():
        row.handed_ledger = now


def _said(doc, old) -> str:
    """原来那本已写几张、还有几张（现成的词）。"""
    from pearnly_core.express_operator import tasks

    same = {book for book in {str(row.get("handed_ledger") or "") for row in doc.get("documents") or []} if book and _is(doc.company, book, old)}
    rows = [row for row in doc.get("documents") or [] if row.get("handed_ledger") in same]
    saved = sum(1 for row in rows if row.state == "saved")
    going = sum(1 for row in rows if row.state in tasks.OPEN_STATES and not tasks._handing(row) and not tasks._waiting(row))
    unknown = sum(1 for row in rows if row.state == "not_done" and row.reason in tasks.UNKNOWN_REASONS)
    left = sum(1 for row in rows if row.state == "not_done") - unknown
    return " · ".join([f"{_('guide.reason.already_entered')} {saved}", *([f"{_('intake.push.pending')} {going}"] if going else []),
                       *([_("operator.end.result_unknown").format(unknown)] if unknown else []), _("line.queue.more").format(left)])


def ask(doc, doc_ids: Iterable[str]) -> List[Dict[str, Any]]:
    """停下等人的那张卡的预检行：换过账套的几张只出这一题（别的题要等定了写哪本才判得出）。没有换过的不在里面。"""
    wanted = set(map(str, doc_ids))
    now = _now(doc.name)
    out = []
    for row in changed(doc, [row for row in doc.get("documents") or [] if row.doc_id in wanted and row.state == "not_done"], now["id"]):
        old = str(row.handed_ledger)
        name = next((label for key, label in now["names"].items() if _is(doc.company, key, old)), "")
        options = [*([{"code": old, "name": name}] if name else []), {"code": now["id"], "name": now["names"].get(now["id"]) or now["id"]}]
        need = {"kind": KIND, "subject": SUBJECT + old, "label": " · ".join(part for part in (name, _said(doc, old)) if part), "current": "", "options": options}
        out.append({"doc_id": row.doc_id, "ref": str(row.get("ref") or ""), "state": "choose", "reason": REASON, "needed": [need]})
    return out


def settle(doc, rows, answers) -> Dict[str, Any]:
    """再交这几行之前：回 ``{"go": 照交的行, "stop": 停下等人答的行, "fresh": 改写进现在这本的行, "answers": 去掉这一题的答案}``。
    答了原来那本的，这里把对话的账套换回去（要还在可选里）。"""
    picked, rest = {}, {}
    for doc_id, given in (answers or {}).items():
        mine = [item for item in given or () if isinstance(item, dict) and item.get("kind") == KIND and str(item.get("subject") or "").startswith(SUBJECT)]
        rest[doc_id] = [item for item in given or () if item not in mine]
        if mine:
            picked[str(doc_id)] = str(mine[-1].get("value") or "")
    now, refused = _now(doc.name)["id"], False
    wanted = next((picked[row.doc_id] for row in rows if picked.get(row.doc_id)), "")
    if wanted and not _is(doc.company, wanted, now):
        # 卡上答的说了算：答的是原来那本，或题开着时右栏又换过。对话的账套跟着换（写哪本始终以对话选的为准）
        from pearnly_core.assistant import ledger

        found = ledger.choose(doc.session_id, wanted, by="guide")
        refused = found.get("status") != ledger.SET
        if not refused:
            now = str(found["ledger"])
            frappe.db.commit()  # 先落定：后面交单途中某一张回滚，不带着把它冲掉
    away = changed(doc, rows, now)
    if refused:  # 答的那本此刻选不了：都停下再问
        away = [*away, *(row for row in rows if picked.get(row.doc_id) and row not in away)]
    fresh = [row for row in away if not refused and picked.get(row.doc_id) and _is(doc.company, picked[row.doc_id], now)]
    stop = [row for row in away if row not in fresh]
    go = [row for row in rows if row not in stop]
    # 此刻没有可用的账套（那本断开了）：仍钉着原来那本，产品照「未连接」停下；交到一半用户选了别的，不写进那一本
    return {"go": go, "stop": stop, "fresh": fresh, "answers": rest, "asked": list(picked),
            "ledger": now or next((str(row.handed_ledger) for row in go if row.get("handed_ledger")), "")}


__all__ = ["KIND", "REASON", "SUBJECT", "ask", "changed", "mark", "settle", "stop_reason"]
