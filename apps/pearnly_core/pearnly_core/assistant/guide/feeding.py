"""单据引导交来的文件怎么交进识别（多产品共用，12-22 限制整改 H2）。

一次交几份不设上限（原来只收前 20 份，多的不说就丢了）。交识别有两个真的约束，都不是「份数」：

- 每份要存原件、走网络，一次网页请求里交不完几十份：当场交 :data:`NOW` 份，其余由后台接着交；
- 识别队列有名额（`execution.budget`：每个商户同时排着的份数）：满了就排着等，腾出来再交，不算这一份失败。

还没交进去的记在这次引导的 ``documents.todo`` 里，卡上算「排队中」（`documents._uploads`）。推进只有 :func:`feed`：交完当场排一次，
没交完的每分钟由 :func:`sweep` 再排（关了页面照样接着交）。用户拒绝、换业务、停止了这次引导就不再交，没交的不扣费。
交识别的请求键是对话文件编号（产品 ``intake``），同一份再交回原来那件：中断后重来不会重复识别、重复扣费。
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Mapping

import frappe

NOW = 20                 # 作答那次请求里当场交几份（一份约一秒，请求超时 120 秒内）；其余后台交
SECONDS = 180            # 后台一趟最多交这么久（队列任务 300 秒超时）；没交完的下一分钟接着
BUSY = ("queue_busy", "queue_full")   # 产品说「识别队列满了」的原因码：排着再交，不算没收下
TRIES = 5                # 一份撞数据库冲突最多试几次；再不行记没成，不一直排着
READ_FAILED = "read_failed"          # 这一份出了意外：共用原因表里的「数据有误」
JOB = "pearnly_core.assistant.guide.feeding.feed"


def hand(guide_decl: Mapping[str, Any], ctx: Dict[str, Any], files: List[str]) -> Dict[str, Any]:
    """把这几份交给产品识别：``{"batches", "refused": {文件: 原因}, "todo": [识别队列满了、还没交进去的]}``。"""
    from pearnly_core.execution import work
    from pearnly_core.execution.errors import Deferred, QueueFull

    frappe.db.commit()   # 登记交出的文件先落库：下面队列满了会回滚
    room = work.room()
    now, todo = files[:room], files[room:]
    if not now:
        return {"batches": [], "refused": {}, "todo": todo}
    try:
        made = frappe.get_attr(guide_decl["intake"])(ctx, now) or {}
    except (QueueFull, Deferred):
        # 交到一半满了 / 识别服务一时连不上：全部留着再交，已经交进去的按文件编号认回原来那件
        frappe.db.rollback()
        if not work.limited():
            _refuse(ctx, files)
            return {"batches": [], "refused": {item: READ_FAILED for item in files}, "todo": []}
        return {"batches": [], "refused": {}, "todo": list(files)}
    refused = {str(item): str(reason) for item, reason in (made.get("refused") or {}).items()}
    busy = [item for item in now if refused.get(item) in BUSY] if work.limited() else []   # 没配名额库的站点等不来：照没收下说原因
    _record(ctx, [item for item in now if item not in refused])
    _refuse(ctx, [item for item in now if item in refused and item not in busy])
    return {"batches": [str(batch) for batch in made.get("batches") or ()],
            "refused": {item: reason for item, reason in refused.items() if item not in busy}, "todo": [*busy, *todo]}


def _record(ctx: Mapping[str, Any], files: List[str]) -> None:
    """代录对话里交的：这次代录任务上的那几行补上识别任务号（同输入框交票的后台，`files.start_sent`；已交过，不会再识别一次）。"""
    from pearnly_core.assistant import files as chat_files, sessions

    if files:
        chat_files.start_handed(sessions.owned(ctx["session"]), files)


def _refuse(ctx: Mapping[str, Any], files: List[str]) -> None:
    """没收下的：在代录任务那几行上记成没成。只记，不再交——卡上已经说这一份没成，后台又交成了就是没人看得到的一次扣费。"""
    if not files:
        return
    from pearnly_core.assistant import sessions

    row = sessions.owned(ctx["session"])
    if row.get("operator_task"):
        from pearnly_core.express_operator import uploads

        uploads.refuse(row["operator_task"], files)


def close(doc, user: str) -> None:
    """这次引导结束了（拒绝、换掉、停止）、还有没交进识别的：排一趟，由 :func:`feed` 在锁里收掉（正交着的那一份交完再收）。"""
    from pearnly_core.assistant.guide import documents
    from pearnly_core.transaction.queue import enqueue_latest

    if documents.state(doc).get("todo"):
        enqueue_latest(JOB, job_id=f"pearnly-guide-feed:{doc.name}", queue="default", enqueue_after_commit=True, run_name=doc.name, user=user)


def queue(run_name: str, user: str) -> None:
    from pearnly_core.transaction.queue import enqueue_once

    enqueue_once(JOB, job_id=f"pearnly-guide-feed:{run_name}", queue="default", enqueue_after_commit=True, run_name=run_name, user=user)


def feed(run_name: str, user: str) -> None:
    """后台：把这次引导还没交进识别的文件一份一份交进去，每交一份记一次；队列满了、到时间了就停，下一分钟再来。"""
    from pearnly_core.assistant.guide import documents, registry, run
    from pearnly_core.execution import language

    frappe.set_user(user)
    lock = frappe.cache.lock(f"{frappe.local.site}:pearnly_guide_feed:{run_name}", timeout=SECONDS + 60)
    if not lock.acquire(blocking=False):
        return   # 上一趟还在交
    try:
        until = time.monotonic() + SECONDS
        while time.monotonic() < until:
            frappe.db.commit()   # 结束读快照：读到用户刚取消、刚换业务的
            doc = frappe.get_doc(run.DOCTYPE, run_name) if frappe.db.exists(run.DOCTYPE, run_name) else None  # loop-query: 每交一份重读一次，读到刚点的取消
            st = documents.state(doc) if doc else {}
            guide_decl = registry.find(doc.business) if doc else None
            if doc and doc.user == user and doc.status not in run.OPEN and st.get("todo"):
                _forget(run_name)
                return
            if not guide_decl or doc.user != user or doc.status not in run.OPEN or not st.get("todo"):
                return
            if st.get("lang"):
                language.settle(st["lang"])   # 产品记失败原因按交文件时的界面语言（同 `composer.hand_in`）
            item = str(st["todo"][0])
            made = _one(guide_decl, {**run._ctx(doc, {}), **({"guessed": True} if st.get("guessed") else {})}, item)  # loop-query: 一次交一份，中断了从下一份接着
            if made["todo"]:
                return   # 满了：排着
            tries = {**(st.get("tries") or {}), item: int((st.get("tries") or {}).get(item) or 0) + 1}
            if made.get("again") and tries[item] >= TRIES:
                _refuse(run._ctx(doc, {}), [item])
                made = {"batches": [], "refused": {item: READ_FAILED}}
            doc = run._locked(run_name)  # loop-query: 每交一份记一次，中断了从下一份接着
            if doc is None:
                return
            st = documents.state(doc)
            if made.get("again"):   # 撞了冲突：排到最后，别的先交
                documents._save_state(doc, {**st, "todo": [*(other for other in st.get("todo") or () if other != item), item], "tries": tries})
                run._save(doc)
                frappe.db.commit()
                continue
            documents._save_state(doc, {**st, "todo": [other for other in st.get("todo") or () if other != item],
                                        "batches": list(dict.fromkeys([*st["batches"], *made["batches"]])),
                                        "refused": {**(st.get("refused") or {}), **made["refused"]}})
            run._save(doc)
            frappe.db.commit()
    finally:
        try:
            lock.release()
        except Exception:  # noqa: BLE001 — 锁到点自己过期了
            pass


def _forget(run_name) -> None:
    """引导已结束，没交进识别的几份不再交（没识别、没扣费）：从这次引导里拿掉——撤回拒绝时不会悄悄又交进去；代录任务上的那几行也拿掉，
    不然一直显示「排队中」、写入计划一直当还在识别。"""
    from pearnly_core.assistant import sessions
    from pearnly_core.assistant.guide import documents, run

    doc = run._locked(run_name)
    st = documents.state(doc) if doc else {}
    files = [str(item) for item in st.get("todo") or ()]
    if not files or doc.status in run.OPEN:
        return   # 这一刻撤回了拒绝：照旧接着交
    row = sessions.owned(doc.session_id)
    if row.get("operator_task"):
        from pearnly_core.express_operator import uploads

        uploads.forget(row["operator_task"], files)
    documents._save_state(doc, {**st, "todo": [], "files": [item for item in st.get("files") or () if item not in set(files)]})
    run._save(doc)
    frappe.db.commit()


def _one(guide_decl, ctx, item) -> Dict[str, Any]:
    from pearnly_core.assistant import guided

    try:
        with guided.within(ctx["session"]):
            return hand(guide_decl, ctx, [item])
    except Exception as error:  # noqa: BLE001 — 这一份读不了 / 出意外：记成没收下（卡上列出来），后面的照交
        from pearnly_core.transaction import conflicts

        frappe.db.rollback()
        if conflicts.is_busy(error) or conflicts.is_conflict(error):
            frappe.clear_messages()
            return {"batches": [], "refused": {}, "todo": [], "again": True}   # 可能已经交上了：再交一次按文件编号认回原来那件，不重复扣费
        frappe.clear_messages()
        frappe.log_error(title="Assistant guide file hand-in failed")
        _refuse(ctx, [item])
        return {"batches": [], "refused": {item: READ_FAILED}, "todo": []}


def sweep() -> None:
    """每分钟：还开着、有文件没交进识别的引导，各排一趟。"""
    from pearnly_core.assistant.guide import run

    waiting = json.dumps({"todo": ["x"]})[1:].split("x")[0]   # 存法里「todo 不空」的样子：``"todo": ["``
    for row in frappe.get_all(run.DOCTYPE, filters={"status": ["in", run.OPEN], "documents": ["like", f"%{waiting}%"]},  # bounded: 正在交文件的引导
                              fields=["name", "user"], limit_page_length=0):
        queue(row.name, row.user)


__all__ = ["BUSY", "JOB", "NOW", "close", "feed", "hand", "queue", "sweep"]
