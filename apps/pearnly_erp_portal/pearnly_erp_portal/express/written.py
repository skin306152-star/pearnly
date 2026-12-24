"""已写进账本、或结果不明的采购 / 销售单，作废与修订（作废重开）前要人确认：账本里那张已经作废（用户 12-24，11-30 评估方案 A）。

采购 / 销售没有原生作废回链（`push.void` 只给出入库类单据排），直接作废，账本里那张还在；修订会再写一张，账本里两张（D-86）。所以
服务端一律先拒，请求带着确认码才放行。人确认后由 :func:`check` 去 Express 只读核一次那张还在不在（CC 桌面版 `express_doc_check`）：还在的
拒；已作废 / 已删的、核不了的（电脑不在线、等不到、MR.ERP、没有单号）按人说的放行，核没核到记在时间线上。确认码签着单据、账本状态、单号、
写账件与核的结果：只对这张单此刻的样子有效，状态一变就要重新确认；作废后单据不能再作废，用过即止。

判据用单据的状态词那一套（`contracts.ledger_word`），另看两样单据上看不出来的：排着但可能已写进的（`jobs.unknown`，单据显示「录入中」），
和电脑此刻正在写 / MR.ERP 正在导入的。后者作废、修订都先拒，等它写完再试（用户 12-24：作废与修订一致）；领走后租约过了、那台电脑又不在线、或写不了这份账套的，
没有人在写了，算结果不明（`jobs.orphaned`），不让人一直等。
还没写进去的、没接账本的不拦。入口都走这里：`purchasing.entry`、`purchasing.service`、`sales.entry`；直接改单据的由 `ledger_guard.void_checked` 兜底。
"""
import hashlib
import hmac

import frappe
from frappe import _

from pearnly_core import ledger_tickets
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.express import contracts
from pearnly_erp_portal.mrerp import contracts as mrerp_contracts

WRITTEN, UNKNOWN, WRITING = "written", "unknown", "writing"
FIELDS = ("ledger_state", "ledger_reason", "ledger_docnum", "ledger_target", "ledger_book")
CHECK_SECONDS = 15  # 最多等电脑几秒：等不到按人说的放行，不挡着人


def _jobs(doctype, name, lock=False) -> list:
    """这张单的写账件（采购 / 销售没有原生作废那一件）。``lock``：加锁读，别人刚收回 / 刚领走的也看得到。"""
    return frappe.db.sql(f"""SELECT name, status, reason, book_key, lease_device, lease_expires_at FROM `tab{jobs.JOB}` WHERE source_doctype = %s AND source_name = %s
        ORDER BY creation{' FOR UPDATE' if lock else ''}""", (doctype, name), as_dict=True)


def _kind(row, found, orphans) -> str:
    state, reason = row.get("ledger_state"), row.get("ledger_reason")
    word = contracts.ledger_word(state, reason)
    if word == contracts.SUCCEEDED or state == contracts.MISMATCH or (state == contracts.HELD and reason == contracts.MOVED_DURING_WRITE):
        return WRITTEN
    if word == contracts.RESULT_UNKNOWN or orphans or any(jobs.unknown(job) for job in found):
        return UNKNOWN
    if any(job.status == "leased" for job in found) or (state == contracts.QUEUED and reason == mrerp_contracts.IMPORTING):
        return WRITING
    return ""


def hold(doctype, name, lock=False) -> dict | None:
    """这张单作废 / 修订前要不要确认：不要回 ``None``；要就回 ``{kind, ledger, docnum, book, message, facts, orphans}``（正在写的没有 ``facts``；
    ``orphans``：没人在写、还记着被领走的写账件）。"""
    row = frappe.db.get_value(doctype, name, list(FIELDS), as_dict=True, for_update=lock)
    if not row or not row.ledger_state:
        return None
    found = _jobs(doctype, name, lock)
    orphans = [job.name for job in found if jobs.orphaned(job)]  # loop-query: 一张单的写账件，只有正被领走又过了租约的才查
    kind = _kind(row, found, orphans)
    if not kind:
        return None
    ledger = "MR.ERP" if row.ledger_target == mrerp_contracts.LEDGER_MRERP else "Express"
    docnum = row.ledger_docnum or ""
    if kind == WRITTEN:
        message = _("express.written.voidFirst").format(ledger, docnum) if docnum else _("express.written.voidFirstNoNumber").format(ledger)
    elif kind == UNKNOWN:
        message = _("mrerp.reason.resultUnknown" if ledger == "MR.ERP" else "express.reason.resultUnknown")
    else:
        return {"kind": kind, "ledger": ledger, "docnum": "", "book": "", "message": _("Please try again later"), "facts": "", "orphans": []}
    # 只取会变的事实；写账件的状态变了（例如原来那台电脑核过、写成了）也要重新确认
    facts = [doctype, name, kind, docnum, *(f"{job.name}:{job.status}:{job.reason or ''}" for job in found)]
    return {"kind": kind, "ledger": ledger, "docnum": docnum, "book": row.ledger_book or "", "message": message, "facts": "|".join(facts), "orphans": orphans}


def _sign(facts, result) -> str:
    from frappe.utils.password import get_encryption_key

    return f"{result}:" + hmac.new(get_encryption_key().encode(), f"erp-ledger-voided|{result}|{facts}".encode(), hashlib.sha256).hexdigest()


def _result(held, confirm) -> str:
    """确认码对得上这张单此刻的样子 → 当时核的结果（gone / unknown）；对不上回空串。"""
    result = confirm.partition(":")[0] if isinstance(confirm, str) else ""
    good = result in (ledger_tickets.GONE, ledger_tickets.UNKNOWN) and hmac.compare_digest(_sign(held["facts"], result).encode(), confirm.encode())
    return result if good else ""


def ask(doctype, name, confirmed=None) -> dict:
    """页面问：要不要确认。不用（或刚确认过、样子没变）回空。"""
    held = hold(doctype, name)
    if not held or (held["facts"] and _result(held, confirmed)):
        return {}
    return {key: held[key] for key in ("kind", "ledger", "message")}


def confirm(doctype, name, result=ledger_tickets.UNKNOWN) -> str:
    """这张单此刻的确认码（不用确认的回空串）。"""
    held = hold(doctype, name)
    return _sign(held["facts"], result) if held and held["facts"] else ""


def check(doctype, name) -> str:
    """人说账本里那张已经作废：核一次，回确认码；还在的拒。会提交当前事务（要让电脑看得到请求），只给接口调。"""
    held = hold(doctype, name)
    if not held or not held["facts"]:
        return ""
    state = ledger_tickets.UNKNOWN
    if held["kind"] == WRITTEN and held["ledger"] == "Express" and held["docnum"] and held["book"]:
        direction = "purchase" if doctype == "Purchase Document" else "sales"
        state = ledger_tickets.check_present("", held["book"], [{"doc_id": name, "docnum": held["docnum"], "direction": direction}],
                                             wait=CHECK_SECONDS)[name]["state"]
    if state == ledger_tickets.PRESENT:
        frappe.throw(_("express.written.stillThere").format(held["ledger"], held["docnum"]))
    return _sign(held["facts"], state)  # 核的这会儿单据变了的，码对不上，作废时照样拒


def require(doc, confirm=None) -> None:
    """作废 / 修订 ``doc`` 前核一次，调用方已锁着它。电脑正在写的拒；要确认而没带对确认码的拒；带对了记一条时间线。"""
    held = hold(doc.doctype, doc.name, lock=True)
    if held:
        result = _result(held, confirm) if held["facts"] else ""  # 正在写的没有确认码可带，一律拒
        if not result:
            frappe.throw(held["message"])
        word = "express.written.confirmedChecked" if held["kind"] == UNKNOWN else \
            "express.written.foundVoided" if result == ledger_tickets.GONE else "express.written.confirmedVoid"
        doc.add_comment("Comment", _(word).format(held["ledger"], held["docnum"]).strip())
        for name in held["orphans"]:  # 先收回成结果不明：领着不放的话，作废撤不到它，那台电脑开机后又接着写
            jobs.recover_orphan(name)  # loop-query: 同上，一张单至多一两件
    doc.flags.ledger_void_checked = True
