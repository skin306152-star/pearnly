"""推送记录此刻是不是在等 Express 关闭（给列表、详情、CC 对话显示现成那句 ``intake.error.ACCOUNT_BUSY_LOCKED``；只读，11-12）。

电脑回报「Express 开着这本账套」的记录：排队中（``pending``）、原因是 ``ack_rules.EXPRESS_OPEN``、``updated_at`` 是那次回报的时刻
（`push.native.service.ack`）。读的时候按上次回报到现在多久算（``ack_rules.waiting_for_express``），不抄到票的失败原因栏
（那一栏在十来处被当作「失败 / 停下」的标志）、不另存：被领走、写成、转人工后状态不再是排队中，电脑不再回报则到点过期。
"""
import json
from datetime import datetime, timezone

import frappe

from pearnly_core.cc_desktop.wire import ack_rules

RECORD = "Cowork Push Record"
ATTEMPT = "Cowork Push Attempt"
CODE = ack_rules.EXPRESS_OPEN
HELD_SCAN = 200  # 一次最多看多少条在等 / 领着的（每本账套同一时刻只有一两条）
SHOWN = "express_open"  # 票的只读字段 ``push_waiting`` 的值：网页据此显示 ``intake.error.ACCOUNT_BUSY_LOCKED``


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def many(names, moment=None) -> dict:
    """``{推送记录名: 上次回报的时刻}``，只含此刻在等 Express 关闭的那几条（一次查完，不逐条查）。"""
    names = sorted({str(name) for name in names or () if name})
    if not names:
        return {}
    rows = frappe.get_all(RECORD, filters={"name": ["in", names], "status": "pending", "reason": CODE},
                          fields=["name", "status", "reason", "updated_at"], limit_page_length=len(names))
    moment = moment or _now()
    return {row["name"]: row["updated_at"] for row in rows
            if ack_rules.waiting_for_express(row["status"], row["reason"] or "", row["updated_at"], moment)}


def _meta(text) -> dict:
    """存下的回执 JSON 里的 meta；没有或读不懂的回空字典。"""
    try:
        response = json.loads(text or "{}")
    except (TypeError, ValueError):
        return {}
    meta = response.get("meta") if isinstance(response, dict) else None
    return meta if isinstance(meta, dict) else {}


def held_by(names, moment=None) -> dict:
    """``{推送记录名: 占着这本账套的那张票}``，只含所在账套此刻在等 Express 的那几条：代录停在半路、Express 留着等人的回那张票的编号，
    说不出是哪张（人自己开着 Express、旧版 CC）回空串。按账套判：一本账套每次只派排头那一条去问，后面几条自己从不回报；排头领着的那一两秒
    照它上一次的回执算（同 ERP 的 `cc_desktop.jobs.held_by_many`）。"""
    from pearnly_core.express_rules.push.common import STAGE_WAITING_LOCK, operator_held_by

    names = sorted({str(name) for name in names or () if name})
    if not names:
        return {}
    books_of = {row["name"]: (row["connection"], row["account_key"]) for row in frappe.get_all(
        RECORD, filters={"name": ["in", names], "status": ["in", ["pending", "leased"]]},
        fields=["name", "connection", "account_key"], limit_page_length=len(names)) if row["account_key"]}
    if not books_of:
        return {}
    where = {"connection": ["in", sorted({key[0] for key in books_of.values()})],
             "account_key": ["in", sorted({key[1] for key in books_of.values()})]}
    asked, unknown = [], {}
    for status in ({"status": "pending", "reason": CODE}, {"status": "leased"}, {"status": "manual", "result_unknown": 1}):
        asked += frappe.get_all(RECORD, filters={**where, **status}, order_by="updated_at desc", limit_page_length=HELD_SCAN,  # loop-query: 固定三轮，排队中、领取中、结果不明各一次
                                fields=["name", "connection", "account_key", "status", "reason", "updated_at", "response_json"])
    moment, held = moment or _now(), {}
    # 录到一半又在等账套的那条是「结果不明」，在等什么记在那一次尝试的回执里（`push.native.service.ack`）；又领去问的一两秒也看它
    records = [row["name"] for row in asked if row["status"] in ("manual", "leased")]
    if records:
        for attempt in frappe.get_all(ATTEMPT, filters={"push_record": ["in", records], "status": "unknown",
                                                        "outcome": STAGE_WAITING_LOCK}, order_by="completed_at desc",
                                      fields=["push_record", "completed_at", "response_json"], limit_page_length=HELD_SCAN):
            unknown.setdefault(attempt["push_record"], attempt)
    for row in asked:
        meta = _meta(row["response_json"])
        waiting = ack_rules.waiting_for_express(row["status"], row["reason"] or "", row["updated_at"], moment)
        last = unknown.get(row["name"])
        told = _meta(last["response_json"]) if last else {}
        if last and ack_rules.waiting_for_express("pending", ack_rules.waiting_reason("", told), last["completed_at"], moment):
            meta, waiting = told, True
        holder, key = operator_held_by(meta), (row["connection"], row["account_key"])
        if waiting or (holder and row["status"] == "leased"):
            held[key] = held.get(key) or holder
    return {name: held[key] for name, key in books_of.items() if key in held}


def mark(rows, moment=None):
    """票的行（带 ``last_push_status`` / ``last_push_record``，录入列表的一页、详情的一张）：此刻在等 Express 关闭的多带只读的
    ``push_waiting``；别的行不带。只问「录入中」的那几张、一次查完；票上存的状态与失败原因栏都不动。"""
    pending = [row for row in rows or () if row.get("last_push_status") == "pending" and row.get("last_push_record")]
    waiting = many([row.get("last_push_record") for row in pending], moment) if pending else {}
    for row in pending:
        if row.get("last_push_record") in waiting:
            row["push_waiting"] = SHOWN
    return rows


def one(name, moment=None) -> bool:
    return bool(name) and name in many([name], moment)


def account(connection, account_key, moment=None) -> bool:
    """这条连接的这本账套此刻有没有任何一条在等 Express 关闭。"""
    if not connection or not account_key:
        return False
    rows = frappe.get_all(RECORD, filters={"connection": connection, "account_key": account_key, "status": "pending",
                                           "reason": CODE},
                          fields=["name", "status", "reason", "updated_at"], order_by="updated_at desc", limit_page_length=1)
    moment = moment or _now()
    return any(ack_rules.waiting_for_express(row["status"], row["reason"] or "", row["updated_at"], moment) for row in rows)
