"""`erp_express_answer_concurrency` 用的一个独立进程（容器里跑）：连好库、报到、等齐了一起动手，回一行 JSON。不是流程，不登记。

用法：python <本文件> <站点> <干什么> <JSON 参数> <报到文件> <开始文件>
"""
import json
import os
import sys
import time
import traceback

ADMIN, PURCHASE = "admin@erp.regression", "Purchase Document"


def web_answer(doc, answers, **_kw):
    """单据页「选一次」的接口。"""
    from pearnly_erp_portal.express import api

    row = api.answer(PURCHASE, doc, json.dumps(answers))
    return {"state": (row or {}).get("state") if isinstance(row, dict) else None}


def pending_answer(doc, keyed, company, **_kw):
    """网页「待处理」里答完接着写（`write_precheck.api.answer(resume=1)`）。"""
    from pearnly_core.write_precheck import api

    out = api.answer(company, json.dumps(["P:" + doc]), json.dumps(keyed), resume=1)
    return {"results": out.get("results"), "errors": out.get("errors")}


def line_answer(doc, keyed, company, **_kw):
    """LINE 里答完：先记下、提交，再照 `line_questions._write_again` 那样重写（撞冲突、等锁整笔重来）。"""
    import frappe
    from pearnly_core.transaction import conflicts
    from pearnly_core.write_precheck import api
    from pearnly_erp_portal.express import precheck

    api.record(company, ["P:" + doc], keyed, guided=True)
    frappe.db.commit()
    return {"results": conflicts.retried(precheck.resume, company, ["P:" + doc], busy=True)}


def several(docs, seed, **kw):
    """一个人连着答好几张：每张各是一次请求，撞了记下接着答下一张。"""
    import random

    import frappe

    order, out = list(docs), []
    random.Random(seed).shuffle(order)
    for at, item in enumerate(order):
        try:
            (web_answer if (at + seed) % 2 else pending_answer)(**{**kw, **item})
            frappe.db.commit()
            out.append([item["doc"], "ok"])
        except Exception as error:  # noqa: BLE001 — 记下是哪一种，由流程判
            frappe.db.rollback()
            frappe.clear_messages()
            out.append([item["doc"], type(error).__name__])
    return out


def poll(rounds=1, **_kw):
    """每分钟巡检那一轮。"""
    import frappe
    from pearnly_erp_portal.express import push

    for _ in range(rounds):
        push.poll()
        frappe.db.commit()
    return {}


def void(doc, **_kw):
    from pearnly_erp_portal.express import written
    from pearnly_erp_portal.purchasing import entry

    entry.cancel(doc, "flow", written.confirm(PURCHASE, doc))
    return {}


def _waiting(frappe):
    """此刻停在行锁上的连接数（全库；跑的时候没有别的流程）。"""
    return int(frappe.db.sql("SHOW GLOBAL STATUS LIKE 'Innodb_row_lock_current_waits'")[0][1])


def hold_rewrite(doc, seconds, **_kw):
    """答题那边放回「排队中」、提交之后，抢在它重写之前锁住这张单 ``seconds`` 秒（重写等锁超时 1205）。

    两条连接：第一条先锁着单；等答题的停在这把锁上，第二条排在它后面；放开第一条，答题的改完提交，锁就轮到第二条。"""
    import threading

    import frappe

    lock = "SELECT ledger_state, ledger_job FROM `tabPurchase Document` WHERE name = %s FOR UPDATE"
    frappe.db.sql(lock, (doc,))
    got = {}
    site, sites = frappe.local.site, frappe.local.sites_path

    def second():
        frappe.init(site, sites_path=sites)
        frappe.connect()
        got["seen"] = [str(value) for value in frappe.db.sql(lock, (doc,))[0]]
        time.sleep(seconds)
        frappe.db.rollback()
        frappe.destroy()

    until = time.time() + 60
    while _waiting(frappe) < 1 and time.time() < until:
        time.sleep(0.05)
    thread = threading.Thread(target=second)
    thread.start()
    while _waiting(frappe) < 2 and time.time() < until:
        time.sleep(0.05)
    frappe.db.rollback()
    thread.join()
    return got


def deadlock_rewrite(doc, request_key, **_kw):
    """让重写成为死锁的牺牲者（1213）：先占住它要排的那件的请求号（没提交），等它拿着单据的锁停在这上面，再去锁那张单。"""
    import frappe

    for number in range(400):  # 改得多的一方不当牺牲者
        frappe.db.sql("INSERT INTO `tabDeleted Document` (name, creation, modified) VALUES (%s, NOW(), NOW())", (f"flow-weight-{doc}-{number}",))
    columns = [row[0] for row in frappe.db.sql("SHOW COLUMNS FROM `tabPearnly CC Job`")]
    sample = frappe.db.sql("SELECT * FROM `tabPearnly CC Job` LIMIT 1", as_dict=True)[0]
    sample.update(name=f"flow-lock-{doc}"[:140], request_key=request_key, source_name="flow-lock")
    names = [column for column in columns if sample.get(column) is not None]
    frappe.db.sql(f"INSERT INTO `tabPearnly CC Job` ({', '.join('`' + n + '`' for n in names)}) VALUES ({', '.join(['%s'] * len(names))})", tuple(sample[n] for n in names))
    until = time.time() + 60
    while _waiting(frappe) < 1 and time.time() < until:
        time.sleep(0.05)
    waited = _waiting(frappe)
    try:
        frappe.db.sql("SELECT name FROM `tabPurchase Document` WHERE name = %s FOR UPDATE", (doc,))
        mine = "won"
    except Exception as error:  # noqa: BLE001
        mine = type(error).__name__
    frappe.db.rollback()
    return {"waited": waited, "mine": mine}


JOBS = {row.__name__: row for row in (web_answer, pending_answer, line_answer, several, poll, void, hold_rewrite, deadlock_rewrite)}


def main():
    site, what, args, ready, go = sys.argv[1:6]
    import frappe

    args = json.loads(args)
    wait = args.pop("lock_wait", None)
    frappe.init(site, sites_path=".")
    frappe.connect()
    frappe.set_user(ADMIN)
    from pearnly_core.write_precheck import api  # noqa: F401 — 先加载好，等齐后只剩动手
    from pearnly_erp_portal.express import api as express_api, precheck, push  # noqa: F401
    from pearnly_erp_portal.purchasing import entry  # noqa: F401

    if wait:
        frappe.db.sql("SET SESSION innodb_lock_wait_timeout = %s", (int(wait),))
    frappe.db.rollback()
    open(ready, "w").close()
    until = time.time() + 120
    while not os.path.exists(go) and time.time() < until:
        time.sleep(0.01)
    began = time.time()
    try:
        out = {"ok": True, "out": JOBS[what](**args)}
        frappe.db.commit()
    except Exception as error:  # noqa: BLE001 — 同网页请求：整笔回滚，把是哪一种错带回去
        where = [frame.name for frame in traceback.extract_tb(error.__traceback__)]
        frappe.db.rollback()
        out = {"ok": False, "error": type(error).__name__, "text": str(error)[:200], "where": where[-14:]}
    out["seconds"] = round(time.time() - began, 1)
    frappe.destroy()
    print("RESULT " + json.dumps(out, default=str), flush=True)


if __name__ == "__main__":
    main()
