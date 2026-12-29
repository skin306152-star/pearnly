"""CC 桌面版共用机器通道：写账队列（多产品共用，ADR-025）。

产品把一张单冻结成 Express 载荷交进来（:func:`enqueue`，同一个请求号只建一件），电脑来领（:func:`lease`）、写完回报
（:func:`acknowledge`），每次状态变了经产品声明的 ``job_changed`` 在同一事务里交回产品。线上形状与 Cowork 的领单 / 回执完全
相同（共用的 `wire.queue_contracts`），CC 桌面版写账的代码一行不分叉。

- **谁写**（用户 10-16「谁的活谁的电脑做」，共用纯规则 `wire.route_contracts`）：录入人登录过 CC 的电脑（一个登录记录都没有
  的电脑过渡期谁的都写），够得到这份账套、能写，CC 桌面版支持这张单的载荷版本；发起人的电脑都关着就排队，开机后接着写。
- **同一份账套同时只一件**（站点内写者锁）：领走时把账套键写进 ``writing_key``（唯一），另一台电脑同时领同一份账套的另一件
  会撞唯一约束、跳过；回报 / 收回时清掉。不同站点（Cowork 与 ERP 写同一份账套）之间的互斥在电脑那一侧（账套目录里的锁文件）。
- **每台电脑同时只一件**（CC 桌面版本来就单线程写）。
- **回执口径**与 Cowork 账本同一套（共用的 `wire.ack_rules`）：成功记单号与写后核对；等账套回到排队、不计次数；要人处理转人工；
  普通失败重试到 3 次转人工。
- **租约过期**（领走 120 秒没回报，电脑可能已经写了）：回到排队，但钉在原来那台电脑上，只有它能再领。线上的单据号就是这件的
  编号、每次领都一样，CC 桌面版本机记着「这件写过没有」（`task_journal`），写过的直接回上次的单号、不写第二张。过期也计一次，
  到 3 次转人工（结果不明）。迟到的回执（那台电脑后来才回报）照收。
"""
import json
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import frappe
from frappe import _

from pearnly_core.cc_desktop import books, contracts, devices, documents, products, writer_rule
from pearnly_core.cc_desktop.wire import ack_rules, queue_contracts, report_rules, route_contracts, unknown_rules
from pearnly_core.express_operator import contracts as operator_contracts, written_book
from pearnly_core.express_rules.push import common, desktop_units, new_item_negallow, wire_location

JOB = documents.JOB
OPEN = ("queued", "leased")
DONE = ("success", "manual", "cancelled")
STATUSES = (*OPEN, *DONE)
HEAD_SCAN = 500
FIELDS = ("name", "request_key", "source_doctype", "source_name", "label", "actor", "book_key", "payload_version",
          "status", "route_device", "attempt", "fence", "lease_device", "lease_expires_at", "last_device", "docnum",
          "stage", "reason", "verify_state", "verify_json", "written_by_device", "written_at", "meta_json", "writer", "creation",
          "modified", "cancel_requested")
LOST = "cc_desktop.result_unknown"
VOIDED = "voided"  # 产品说这件不要了（来源单据已作废，`products.still_wanted`），领单前撤掉；同产品作废时撤的原因
DISCONNECTED = "disconnected"  # 产品断开 Express 时撤的原因
OUTDATED = "payload_version_outdated"
NOT_ENTERED = "express.confirmed_not_entered"  # 结果不明、人核对后说没有入账（:func:`resolve`）：这件了结，不再派给任何电脑
ASKED = NOT_ENTERED  # 改问人了（:func:`ask_person`）时记的「要撤」：不再交给电脑；它迟到的回执说没写进去就照「没有入账」了结，不排回去
ANSWERED = "answered"  # ``stage``：结论是人核对后记下的（:func:`resolve`）
AGAIN = "again"        # ``stage``：结果不明重派回原电脑的那一次又丢了（:func:`_pin_lost`）
ASKING = "asking"      # ``stage``：还排着等原电脑核、那台此刻核不了，已经告诉产品改成问人（:func:`sweep`）


def _now():
    return devices.now()


# ── 给产品 ─────────────────────────────────────────────────────────────────────


def maybe_written(row) -> bool:
    """排队中、但账套里可能已经有了：电脑领走后没了回执，钉回原来那台等它核（:func:`_recover`）；人点了重试、
    又回到排队的（:func:`retry`）也算。撤了它再交一件就是第二张：产品的停止 / 撤回都不撤这种（停止改走 :func:`park_lost`）。只认原因、不看钉没钉：钉着一台电脑
    也可能是别的缘故（读文件夹那台、代录归发起人那台）；电脑回了「没写进去、再排」的原因已换掉，不算。"""
    return row.get("status") == "queued" and row.get("reason") == LOST


def park_lost(name, reason="cancelled") -> dict:
    """可能已写进账套的这件（:func:`maybe_written`）人点了停止：不撤（撤了再交就是第二张），也不再派——电脑一上线会先领单，核到没写过
    就接着写了。转人工、结果不明，仍钉在原来那台：迟到的回执照收，人点了重试才回到那台去核。
    同时记下「要撤」（同正在写时要撤、随后没了回执的收尾）：迟到的回执说没写进去就撤掉，不因此又排回去派出去。"""
    doc = frappe.get_doc(JOB, name, for_update=True)
    if not maybe_written(doc.as_dict()):
        frappe.throw(_("cc_desktop.job_busy"))
    doc.update({"status": "manual", "reason": LOST, "lease_expires_at": None, "cancel_requested": str(reason or "cancelled")[:140]})
    documents.persist(doc)
    products.job_changed(view(doc.as_dict()))
    return view(doc.as_dict())


def unknown(row) -> bool:
    """结果不明：账套里可能已经有了、还没核过——排队中等原电脑核的（:func:`maybe_written`），或已转人工的。"""
    return maybe_written(row) or (row.get("status") == "manual" and row.get("reason") == LOST)


def outlet(row, peers=None) -> str:
    """结果不明的这件此刻怎么办（共用 `wire.unknown_rules`，用户 12-24）；不是结果不明的回空串。"""
    if not unknown(row):
        return ""
    if row.get("cancel_requested") in (VOIDED, DISCONNECTED, ASKED):
        return unknown_rules.ASK  # 单据作废了、公司断开了 Express、人这次要写的是另一本账套：不再交给电脑（领单时 `products.still_wanted` 会挡回来），等不来结论，直接问人
    device = row.get("route_device") or ""
    peer = (devices.peers() if peers is None else peers).get(device) if device else None
    return unknown_rules.outlet(able=bool(peer and peer.online) and row.get("book_key") in books.writable(device),
                                lost=row.get("attempt"), stopped=bool(row.get("cancel_requested")), returned=row.get("status") == "queued")


def resolve(name, entered, docnum="") -> dict | None:
    """结果不明的这件，人在账本里核对后记下：``entered`` 真 = 已入账（可带单号）记成功；假 = 没有入账，这件了结、不再派。回这件；锁里看到
    已经不是结果不明的（原电脑刚领走去核、刚有了结论）回 ``None``，不改。

    人答完之后原来那台电脑才说「写成了」的不丢（:func:`acknowledge`）：说过已入账的补上单号；说过没有入账的照实记成功，产品按「单据已不在
    等这件」处理。"""
    doc = frappe.get_doc(JOB, name, for_update=True)
    if not unknown(doc.as_dict()):
        return None
    values = {"lease_device": None, "lease_expires_at": None, "writing_key": None, "cancel_requested": "", "stage": ANSWERED}
    if entered:
        values.update(status="success", reason="", docnum=str(docnum or "").strip()[:40], written_by_device=doc.route_device,
                      written_at=_now())
    else:
        values.update(status="cancelled", reason=NOT_ENTERED)
    doc.update(values)
    documents.persist(doc)
    products.job_changed(view(doc.as_dict()))
    return view(doc.as_dict())


def ask_person(name) -> None:
    """结果不明的这件不再让电脑自己核、直接问人：交回去就会照原来那本账套写，而人这次要写的是另一本（只写对话选中的账套）。"""
    doc = frappe.get_doc(JOB, name, for_update=True)
    if not unknown(doc.as_dict()):
        return
    doc.update({"status": "manual", "attempt": ack_rules.MAX_ATTEMPTS, "cancel_requested": ASKED})
    documents.persist(doc)
    products.job_changed(view(doc.as_dict()))


def release(name) -> dict | None:
    """结果不明的这件，人核对后说没做成、要接着做的（库存单的原生作废：同一件重来，电脑先看原单作废了没有，不会作废两次）：不再钉在原来
    那台，从头排。已经不是结果不明的回 ``None``。"""
    doc = frappe.get_doc(JOB, name, for_update=True)
    if not unknown(doc.as_dict()):
        return None
    doc.update({"status": "queued", "attempt": 0, "reason": "", "stage": "", "route_device": None, "cancel_requested": ""})
    documents.persist(doc)
    products.job_changed(view(doc.as_dict()))
    return view(doc.as_dict())


def drop(name, reason="cancelled") -> dict:
    """产品不要这件了（单据作废、断开 Express）：还没写的撤掉（同 :func:`cancel`）；结果不明的（:func:`unknown`）不撤——撤了，Express 里
    那张就没人知道了。停在转人工、结果不明，仍钉在原来那台，不再派；迟到的回执说写成了照记，说没写进去才撤掉（同 :func:`park_lost`）。"""
    doc = frappe.get_doc(JOB, name, for_update=True)
    if not unknown(doc.as_dict()):
        return cancel(name, reason)
    doc.update({"status": "manual", "reason": LOST, "lease_expires_at": None, "cancel_requested": str(reason or "cancelled")[:140]})
    documents.persist(doc)
    products.job_changed(view(doc.as_dict()))
    return view(doc.as_dict())


def view(row) -> dict:
    """一件写账给产品看的样子（不含载荷）。"""
    if row is None:
        return None
    verify, meta = {}, {}
    try:
        verify = json.loads(row.get("verify_json") or "{}")
    except ValueError:
        pass
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except ValueError:
        pass
    from pearnly_core.express_rules.push import address_cut, cost_recalc, ref_numbers
    from pearnly_core.express_rules.push.common import written_codes

    # 直写回执在顶层；代录回执只在 meta.operator.masters 里报随单新建的（11-16 验收，已发出去的版本也认）
    codes = written_codes(meta)
    return {"job": row.get("name"), "request_key": row.get("request_key"), "source_doctype": row.get("source_doctype"),
            "source_name": row.get("source_name"), "actor": row.get("actor"), "book_key": row.get("book_key"),
            "status": row.get("status"), "docnum": row.get("docnum") or "", "stage": row.get("stage") or "",
            "reason": row.get("reason") or "", "verify_state": row.get("verify_state") or "", "verify": verify,
            "attempt": int(row.get("attempt") or 0),
            "maybe_written": maybe_written(row),
            "outlet": outlet(row),  # 结果不明的此刻怎么办（自己在核 / 能重试 / 问人）；别的空串，不多查
            # 正在写时要撤（:func:`request_cancel`）：这一轮写完没写进去就撤掉，写成了照实记成功
            "cancel_requested": row.get("cancel_requested") or "", "device": row.get("written_by_device") or row.get("lease_device")
            or row.get("route_device") or "", "written_at": row.get("written_at"),
            # 电脑写这张单实际用的客户 / 供应商码（新建的、复用的都报）：产品据此把单上的对方档挂上 Express 码
            "party_code": codes["party_code"],
            # 逐行实际用的存货码（直写 {seq, name, code}；代录 {name, code}，按品名对行）：产品据此把随单新建的本地商品挂上 Express 码
            "line_codes": codes["line_codes"],
            # 新建对方档的地址放不下、没写进去的那一截 [{code, rest}]（`express_rules.push.address_cut`，12-22）
            "address_cut": address_cut.of(meta),
            # 票号放不下、缩过写进去的 [{printed, written}]（`express_rules.push.ref_numbers`，12-24）
            "ref_written": ref_numbers.of(meta),
            # 这一笔跟着重算了成本的旧单 {count, docs: [[单号, 原成本, 新成本]]}、没能重算的存货 [{code, from, why}]
            # （`express_rules.push.cost_recalc`，12-26）：回执原样留在 meta_json 里可查，这里带出给写成结果处显示
            "cost_recalculated": cost_recalc.Done.of(meta),
            "cost_not_recalculated": cost_recalc.Left.of(meta),
            # 收款单 RE（载荷 20）：电脑回报的单号与每张发票写后余额 {docnum, invoices: [{docnum, remaining_after}]}，原样带出；别的单为空
            "receipt": _receipt(meta),
            # 这一件新建的主档行（CC 桌面版回执 meta.new_masters，12-05；净化后的 {suppliers / customers / products: [行]}）：产品据此不等
            # 定时读回就并进这份账套的目录（ERP `express.facts.add_new_masters`）；旧版不报是空字典
            "new_masters": report_rules.sanitize_new_masters(meta.get(report_rules.NEW_MASTERS_META)
                                                             if isinstance(meta, dict) else None)}


def _receipt(meta) -> dict:
    """回执 meta 里的 ``receipt``（CC 桌面版 ``dbf_receipt``）；不是对象或没有就是空字典。"""
    value = meta.get("receipt") if isinstance(meta, dict) else None
    return value if isinstance(value, dict) else {}


def find(request_key) -> dict:
    rows = frappe.get_all(JOB, filters={"request_key": request_key}, fields=list(FIELDS), limit=1)
    return view(rows[0]) if rows else None


def find_by_name(name) -> dict:
    rows = frappe.get_all(JOB, filters={"name": name}, fields=list(FIELDS), limit=1)
    return view(rows[0]) if rows else None


# ── 在等 Express 关闭（给各产品显示用，只读；11-12）──────────────────────────────────────────────
# 电脑回报「Express 开着这本账套」的任务：排队中、原因是 `ack_rules.EXPRESS_OPEN`、租约到期栏记着「上次回报 + 歇的秒数」
# （:func:`acknowledge`）。读的时候按上次回报到现在多久算（`ack_rules.waiting_for_express`），不另存标志：被领走、写成、
# 转人工后状态不再是排队中，电脑不再回报则到点过期。查不到的一律当作不在等。

_WAIT_FIELDS = ("name", "book_key", "status", "reason", "lease_expires_at")


def _reported_at(row):
    """这件上次回报「Express 开着」的时刻（没有回 None）。"""
    until = row.get("lease_expires_at")
    return until - timedelta(seconds=ack_rules.EXPRESS_OPEN_REST_SECONDS) if until else None


def _waits(rows, moment) -> dict:
    out = {}
    for row in rows:
        since = _reported_at(row)
        if ack_rules.waiting_for_express(row.get("status"), row.get("reason") or "", since, moment):
            out[row["name"]] = since
    return out


def _wait_view(since) -> dict:
    return {"waiting": since is not None, "since": since.isoformat() + "Z" if since is not None else None}


def express_wait(name, moment=None) -> dict:
    """这件写账此刻是不是在等 Express 关闭 → ``{"waiting": bool, "since": ISO UTC | None}``。"""
    return _wait_view(express_wait_many([name], moment).get(name))


def express_wait_many(names, moment=None) -> dict:
    """``{任务名: 上次回报的时刻}``，只含此刻在等 Express 关闭的那几件（列表用：一次查完，不逐笔查）。"""
    names = sorted({str(name) for name in names or () if name})
    if not names:
        return {}
    rows = frappe.get_all(JOB, filters={"name": ["in", names], "status": "queued", "reason": ["in", [ack_rules.EXPRESS_OPEN, LOST]]},
                          fields=[*_WAIT_FIELDS, "meta_json"], limit_page_length=len(names))
    return _waits(_noted(rows), moment or _now())


def _noted(rows) -> list:
    """结果不明、又在等账套的那几件，原因栏是「结果不明」：在等什么看回执里另记的那一栏（``ack_rules.waiting_reason``，D-228）。"""
    out = []
    for row in rows:
        try:
            meta = json.loads(row.get("meta_json") or "{}")
        except ValueError:
            meta = {}
        out.append({**row, "reason": ack_rules.waiting_reason(row["reason"], meta)})
    return out


def cancel_requested_many(names) -> set:
    """``names`` 里写着时要撤（:func:`request_cancel`）、还没了结的那几件（列表显示「撤回中」：一次查完）。"""
    names = sorted({str(name) for name in names or () if name})
    if not names:
        return set()
    return set(frappe.get_all(JOB, filters={"name": ["in", names], "status": ["in", list(OPEN)], "cancel_requested": ["is", "set"]},
                              pluck="name", limit_page_length=len(names)))


def held_by_many(names, moment=None) -> dict:
    """``{任务名: 占着这本账套的那张单}``，只含所在账套此刻在等 Express 的那几件：代录停在半路、Express 留着等人的，回那张单在产品里的
    编号（回执 ``meta.operator.held.doc``）；说不出是哪张（人自己开着 Express、旧版 CC）回空串。

    按账套判：一本账套每次只派排头那一件去问，后面几件自己从不回报。排头每 30 秒领一次再放回，领着的那一两秒照它上一次的回执算，
    不来回变。"""
    from pearnly_core.express_rules.push.common import operator_held_by

    names = sorted({str(name) for name in names or () if name})
    if not names:
        return {}
    books_of = {row["name"]: row["book_key"] for row in frappe.get_all(
        JOB, filters={"name": ["in", names], "status": ["in", list(OPEN)]}, fields=["name", "book_key"], limit_page_length=len(names))}
    if not books_of:
        return {}
    asked = []
    for status in ({"status": "queued", "reason": ["in", [ack_rules.EXPRESS_OPEN, LOST]]}, {"status": "leased"}):
        asked += frappe.get_all(JOB, filters={"book_key": ["in", sorted(set(books_of.values()))], **status},  # loop-query: 固定两轮，排队中与领取中各一次
                                fields=[*_WAIT_FIELDS, "meta_json"], order_by="lease_expires_at desc", limit_page_length=HEAD_SCAN)
    moment, held = moment or _now(), {}
    for row in asked:
        try:
            meta = json.loads(row.get("meta_json") or "{}")
        except ValueError:
            meta = {}
        holder = operator_held_by(meta)
        # 录到一半又在等账套的排头，原因栏是「结果不明」：在等什么看回执里另记的那一栏
        if _waits([{**row, "reason": ack_rules.waiting_reason(row["reason"], meta)}], moment) or (holder and row["status"] == "leased"):
            held[row["book_key"]] = held.get(row["book_key"]) or holder
    return {name: held[key] for name, key in books_of.items() if key in held}


def book_express_wait(book_key, moment=None) -> dict:
    """这本账套此刻有没有任何一件在等 Express 关闭 → ``{"waiting": bool, "since": ISO UTC | None}``（取最近一次回报）。"""
    if not book_key:
        return _wait_view(None)
    rows = frappe.get_all(JOB, filters={"book_key": book_key, "status": "queued", "reason": ["in", [ack_rules.EXPRESS_OPEN, LOST]]},
                          fields=[*_WAIT_FIELDS, "meta_json"], order_by="lease_expires_at desc", limit_page_length=20)
    found = _waits(_noted(rows), moment or _now())
    return _wait_view(max(found.values(), default=None))


def of_source(source_doctype, source_name) -> list:
    rows = frappe.get_all(JOB, filters={"source_doctype": source_doctype, "source_name": source_name},
                          fields=list(FIELDS), order_by="creation asc")
    return [view(row) for row in rows]  # loop-query: 只有结果不明的件才查电脑（`outlet`），别的不查


def pin(actor, book_key, *, chosen="", version=1) -> str | None:
    """代录这件钉哪台电脑（共用 ``route_contracts.pin``，两产品同一份判定）：``actor`` 自己的电脑（发起的那台 → 在线的 → 都关着等他
    上次录单的那台）；他登记过电脑却没有一台能写这份账套回 ``None``；没登记过电脑回空串（照直写在领单时判）。``chosen``：这个任务已钉过的。"""
    peers = devices.peers()
    own = route_contracts.registered(actor, peers)
    last = frappe.get_all(JOB, filters={"last_device": ["in", own], "actor": actor}, pluck="last_device", order_by="modified desc",
                          limit_page_length=1) if len(own) > 1 else []
    reachers = (books.reachers([book_key]) or {}).get(book_key) or ()
    if not CLOUD_OPERATES:
        reachers = [name for name in reachers if name in peers and not peers[name].cloud]  # 代录不做云端（12-22）
    return route_contracts.pin(actor, reachers, peers,
                               origin=devices.origin(actor, peers), chosen=chosen, last=(last or [""])[0], version=version)


def has_computer(user) -> bool:
    """``user`` 名下登记过电脑没有（在上面登录过 CC、没移除）。"""
    return bool(route_contracts.registered(user, devices.peers()))


CLOUD_OPERATES = operator_contracts.operable(operator_contracts.LEDGER_CLOUD)  # 代录做不做云端 Express（全平台一处定，12-22 不做）


def _kept(doc):
    """回到排队 / 转人工时留着的钉：代录的单一直归那台（没录成的重来也在它那儿，12-22）；别的单谁的电脑能写都行。"""
    return doc.route_device if doc.route_device and operator_contracts.is_operator(doc.payload) else None


NO_WRITER = "express.no_writer"  # 「没有能写入该账套的电脑」（ERP 单据页、任务都认这个原因码）


def release_pins(device) -> int:
    """这台电脑断开了（:func:`devices.leave`）：钉在它上面、还在排队的代录件转人工、说明没有能写的电脑（同 Cowork 电脑退役
    `push.native.service.release_route`），不然一直等它；也不放开给别人的电脑（代录要占用那台的 Express）——人再点重试时钉他自己的
    另一台。结果不明的不动（可能已写进账套，只认原来那台）。回转了几件。"""
    count = 0
    for name in frappe.get_all(JOB, filters={"route_device": device, "status": "queued"},  # bounded: 一台电脑上还排着的代录件
                               pluck="name", limit_page_length=0):
        doc = frappe.get_doc(JOB, name, for_update=True)  # loop-query: 同上，逐件加锁改
        if doc.status != "queued" or doc.route_device != device or doc.reason == LOST or not _kept(doc):
            continue
        doc.update({"status": "manual", "reason": NO_WRITER, "stage": "needs_review", "route_device": None})
        documents.persist(doc)
        products.job_changed(view(doc.as_dict()))  # loop-query: 只有结果不明的件才查电脑（`outlet`），别的不查
        count += 1
    return count


def enqueue(*, source_doctype, source_name, request_key, actor, book_key, payload, payload_version=1, label="", route_device=""):
    """交一件写账（调用方的事务里）。同一个请求号已经交过就回那一件（不重建、不改载荷）。``route_device``：只由这台写（代录，:func:`pin`）。"""
    request_key = contracts.text(request_key, maximum=140)
    found = find(request_key)
    if found is not None:
        return found
    if not isinstance(payload, dict) or not book_key or not actor:
        frappe.throw(_("cc_desktop.job_invalid"))
    name = str(uuid.uuid4())
    documents.new(JOB, name, {
        "request_key": request_key, "source_doctype": source_doctype, "source_name": source_name,
        "label": str(label or "")[:140], "actor": actor, "book_key": book_key,
        "payload": json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str),
        "payload_version": int(payload_version or 1), "route_device": route_device or None,
        "status": "queued", "attempt": 0, "fence": 0})
    row = frappe.get_all(JOB, filters={"name": name}, fields=list(FIELDS))[0]
    products.job_changed(view(row))
    return view(row)


def cancel(name, reason="cancelled") -> dict:
    """撤掉一件还没写的（排队中、转人工的）：领走的不能撤（电脑正在写）。"""
    doc = frappe.get_doc(JOB, name, for_update=True)
    if doc.status not in ("queued", "manual"):
        frappe.throw(_("cc_desktop.job_busy"))
    doc.update({"status": "cancelled", "reason": reason, "route_device": None})
    documents.persist(doc)
    products.job_changed(view(doc.as_dict()))
    return view(doc.as_dict())


def request_cancel(name, reason="cancelled") -> dict:
    """要撤这件（12-03 NLT #8：正在写入的撤不了，退回排队歇 30 秒又被派出去，人实际上撤不回）：还没领走的（排队中、转人工）当场
    撤（同 :func:`cancel`）；电脑正在写的记下「要撤」——这一轮回执没写进去要再排（等账套、普通失败）就撤掉、不再派，写成了照实记成功，
    转人工的照实记转人工（产品按自己的撤回规则收尾）；
    领单时遇到要撤的直接撤（:func:`_claim`）。领走后没回执、结果不明的（租约过期 / 重发）照旧结果不明：可能已写进去，不能当撤了。
    已了结的（成功、撤掉）原样回。"""
    doc = frappe.get_doc(JOB, name, for_update=True)
    if doc.status in ("queued", "manual"):
        return drop(name, reason)  # 调用方看到「正在写」之后刚被收回的（结果不明）不撤
    if doc.status == "leased" and not doc.cancel_requested:
        doc.cancel_requested = str(reason or "cancelled")[:140]
        documents.persist(doc)
    return view(doc.as_dict())


def retry(name) -> dict:
    """转人工的再排一次（人看过、处理好了）：从头计次数，结果不明的仍钉在原来那台电脑上、原因也留着
    （那台核过之前还是可能已写，:func:`maybe_written`；迟到的回执照收）。之前要撤的作罢（人要再写）。"""
    doc = frappe.get_doc(JOB, name, for_update=True)
    if doc.status != "manual":
        frappe.throw(_("cc_desktop.job_busy"))
    pinned = doc.route_device if doc.reason == LOST else _kept(doc)
    doc.update({"status": "queued", "attempt": 0, "reason": LOST if doc.reason == LOST else "", "stage": "", "route_device": pinned, "cancel_requested": ""})
    documents.persist(doc)
    products.job_changed(view(doc.as_dict()))
    return view(doc.as_dict())


def writers(actor, book_key, eligible=None) -> dict:
    """``actor`` 交到 ``book_key`` 的单此刻有没有电脑写：``{state, devices}``（用户 11-17 定稿，两产品同一条）。能写的电脑 =
    他自己登录过 CC 的、加上别人的电脑里有一位登录人 ``eligible(用户)`` 为真的（产品判：此刻对这家公司有权限、签发有效；
    不给 = 只算他自己的），都要够得到这份账套。state（共用 ``route_contracts.writer_status``，换成原来的名字）：``ok``（有一台在线：
    推了就写）、``offline``（都关着：排队，谁先上线谁写）、``unreachable``（有电脑、没有一台能写这本）、``missing``（他自己和能替他写
    的人一台登录过 CC 的电脑都没有，界面写「CC 桌面版未连接」）。"""
    peers = devices.peers()
    check = eligible or (lambda user: False)
    mine = {name for name, peer in peers.items() if route_contracts.serves(peer.users, actor)}
    helpers = {name for name, peer in peers.items() if name not in mine
               and any(user != actor and check(user) for user in peer.users or ())}
    reach = set((books.reachers([book_key]) or {}).get(book_key) or ()) if (mine or helpers) else set()
    able = sorted(name for name in mine | helpers if name in reach)
    status = route_contracts.writer_status(online=any(peers[name].online for name in able), writers_known=bool(able),
                                           computers=bool(mine or helpers))
    return {"state": WRITER_STATES[status], "devices": able}


WRITER_STATES = {route_contracts.WRITER_CONNECTED: "ok", route_contracts.WRITER_OFFLINE: "offline",
                 route_contracts.WRITER_NO_WRITER: "unreachable", route_contracts.WRITER_MISSING: "missing",
                 route_contracts.WRITER_NEEDS_UPDATE: "ok"}


def waiting_computer(name, moment=None):
    """这件写账此刻在等哪一台电脑（只读，给各产品显示「等待电脑 · 名称」）：排队中、钉在一台电脑上（领走后那台失联、收回时
    钉回它，:func:`_recover`；定时任务钉在读文件夹的那台），而那台此刻不在线 → 回那台的名称（连接页上显示的那个，
    ``device_label``；没有名称回空串，页面只写「等待电脑」）；没钉、那台在线、那台已移除、查不到 → ``None``（不在等哪一台）。
    11-25 两台电脑实测：钉在关着的原电脑上时，同公司另一台在线，`writers` 报 ok，页面只写「录入中」，看不出在等那台。"""
    row = frappe.db.get_value(JOB, name, ["status", "route_device"], as_dict=True) if name else None
    if not row or row.status != "queued" or not row.route_device:
        return None
    return offline_label(row.route_device, moment)


def offline_label(name, moment=None):
    """这台电脑此刻不在线 → 它的名称（没有名称回空串）；在线、已移除、查不到 → ``None``。"""
    device = frappe.db.get_value(documents.DEVICE, name,
                                 ["device_label", "last_seen_at", "token_digest", "retired_at"], as_dict=True)
    if not device or device.retired_at:
        return None
    if device.token_digest and contracts.online(device.last_seen_at, moment or _now()):
        return None
    return str(device.device_label or "")


def waiting_on(actor, book_keys) -> list:
    """``actor`` 的活此刻在等的电脑名称：他自己登录过 CC、够得到这几本里任一本、此刻不在线的电脑（同事的不算，谁的活谁的电脑做）；
    他有在线的就回空（不在等）。代录排队时页面写「等待电脑 · 名称」（A 线 11-12）。"""
    keys = [key for key in book_keys or () if key]
    if not keys:
        return []
    peers = devices.peers()
    reach = {name for names in (books.reachers(keys) or {}).values() for name in names or ()}
    able = [name for name, peer in peers.items() if name in reach and route_contracts.serves(peer.users, actor)]
    if any(peers[name].online for name in able):
        return []
    return sorted(devices.label(name) for name in able)


# ── 电脑领单 ───────────────────────────────────────────────────────────────────


def _pin_lost(doc):
    """领走的这件结果不明：回到排队、钉在领它的那台电脑上，计一次；到 3 次转人工（租约过期 :func:`_recover`，电脑回执说可能录到一半
    :func:`acknowledge`，同一套）。"""
    attempt = int(doc.attempt or 0) + 1
    values = {"lease_device": None, "lease_expires_at": None, "writing_key": None, "attempt": attempt,
              "route_device": doc.lease_device, "reason": LOST, "stage": AGAIN if doc.reason == LOST else ""}
    # 写着时要撤的（:func:`request_cancel`）不再派：结果不明转人工（可能已写进去，不能当撤了，也不再写一次）
    values["status"] = "manual" if attempt >= ack_rules.MAX_ATTEMPTS or doc.cancel_requested else "queued"
    doc.update(values)
    documents.persist(doc)
    products.job_changed(view(doc.as_dict()))


def _recover(moment, device):
    """领走后过了租约还没回报的：回到排队、钉在原来那台电脑上（它本机记着写没写过），计一次；到 3 次转人工。

    领它的电脑还在线（按需请求线程常来报到，与写账线分开跑）就续租约、不收回：代录一张单可以合法地超过租约（人用 Express 时
    暂停、开表单 / 保存等得久，ADR-021 11-02 修订）。来领的这台自己手上的在 :func:`_redeliver` 里处理。"""
    online = None
    for name in frappe.get_all(JOB, filters={"status": "leased", "lease_expires_at": ["<=", moment]}, pluck="name"):
        doc = frappe.get_doc(JOB, name, for_update=True)
        if doc.status != "leased" or not doc.lease_expires_at or doc.lease_expires_at > moment or doc.lease_device == device:
            continue
        online = devices.peers() if online is None else online
        if (online.get(doc.lease_device) or route_contracts.Peer()).online:
            doc.lease_expires_at = moment + timedelta(seconds=ack_rules.LEASE_SECONDS)
            documents.persist(doc)
            continue
        _pin_lost(doc)  # loop-query: 只有结果不明的件才查电脑（`outlet`），别的不查


def orphaned(row, peers=None) -> bool:
    """领走的这件租约已过，领它的电脑又不在线、或这会儿写不了这份账套（:func:`_redeliver` 因此不重发给它，:func:`_recover` 又因它在线
    给续着）：没有人在写了，写没写进去不知道。:func:`_recover` 还要等别的电脑来领单才收回，只有一台电脑时没人触发。产品按这个判
    （D-86：不然「正在写」一直等不完）。"""
    if row.get("status") != "leased" or not row.get("lease_expires_at") or row.get("lease_expires_at") > _now():
        return False
    device = row.get("lease_device")
    return not ((devices.peers() if peers is None else peers).get(device) or route_contracts.Peer()).online or row.get("book_key") not in books.writable(device)


def recover_orphan(name) -> None:
    """收回一件 :func:`orphaned` 的（同 :func:`_recover` 收的那一下：结果不明、钉在原来那台）；加锁后已经不是了的不动。"""
    doc = frappe.get_doc(JOB, name, for_update=True)
    if orphaned(doc.as_dict()):
        _pin_lost(doc)


def sweep() -> int:
    """（每分钟，挂在产品已有的那一轮里）没有别的电脑来领单时也往下走：领走后没人在写了的（:func:`orphaned`）收回成结果不明；还排着等
    原电脑核、那台此刻核不了的，告诉产品改成问人（一次）。没有这两种件时只有一条按状态索引的查询。逐件提交，撞锁的下一分钟再看。"""
    from pearnly_core.transaction import conflicts

    rows = frappe.db.sql(f"""SELECT {', '.join(FIELDS)} FROM `tab{JOB}` WHERE status IN ('leased', 'queued')
        AND ((status = 'leased' AND lease_expires_at <= %s) OR (status = 'queued' AND reason = %s AND IFNULL(stage, '') <> %s))
        ORDER BY creation, name""", (_now(), LOST, ASKING), as_dict=True)  # bounded: 开着的写账件
    if not rows:
        return 0
    peers, count = devices.peers(), 0
    for row in rows:
        lost = row.status == "leased"
        if not (orphaned(row, peers) if lost else outlet(row, peers) == unknown_rules.ASK):  # loop-query: 只有租约已过、等原电脑核的几件
            continue
        try:
            if lost:
                recover_orphan(row.name)  # loop-query: 只有租约已过、等原电脑核的几件
            else:
                doc = frappe.get_doc(JOB, row.name, for_update=True)  # loop-query: 只有核不了的那几件，逐件加锁改
                if maybe_written(doc.as_dict()) and outlet(doc.as_dict(), peers) == unknown_rules.ASK:  # loop-query: 只有租约已过、等原电脑核的几件
                    doc.stage = ASKING
                    documents.persist(doc)
                    products.job_changed(view(doc.as_dict()))  # loop-query: 只有结果不明的件才查电脑（`outlet`），别的不查
            frappe.db.commit()
            count += 1
        except Exception as error:  # noqa: BLE001 —— 一件坏的不拖停后面几件与这一轮别的事
            frappe.db.rollback()
            frappe.clear_messages()
            if not (conflicts.is_busy(error) or conflicts.is_conflict(error)):
                frappe.log_error(title="Lost Express write could not be taken back", message=f"{row.name}\n{frappe.get_traceback()[-1500:]}")
                frappe.db.commit()
    return count


def _redeliver(context, moment):
    """这台电脑「领取中」的一件它又来领单：写账线单线程、做完才再领，来领就说明手上那件丢了（CC 被结束 / 重启、看门狗重启写账线、
    回执没送到）。照到期收回同样计一次（到 3 次转人工），不等租约到期，直接重发给它（新 fence、同一个编号，本机记着写没写过）；
    这份账套这会儿够不到就先不动。"""
    rows = frappe.get_all(JOB, filters={"status": "leased", "lease_device": context.device}, pluck="name",
                          order_by="creation asc", limit_page_length=5)
    if not rows:
        return []
    reach = books.writable(context.device)
    for name in rows:
        doc = frappe.get_doc(JOB, name, for_update=True)
        if doc.status != "leased" or doc.lease_device != context.device or doc.book_key not in reach:
            continue
        attempt = int(doc.attempt or 0) + 1
        if _stays_on_first(doc, context.device):  # loop-query: 这台手上丢了的那一件。换过账套、这一版 CC 会录进第一本：不重发，问人（D-252）
            attempt = ack_rules.MAX_ATTEMPTS
        if attempt >= ack_rules.MAX_ATTEMPTS or doc.cancel_requested:  # 要撤的不重发：结果不明转人工（同 :func:`_recover`）
            doc.update({"status": "manual", "lease_device": None, "lease_expires_at": None, "writing_key": None,
                        "attempt": attempt, "route_device": context.device, "reason": LOST,
                        "stage": AGAIN if doc.reason == LOST else ""})
            documents.persist(doc)
            products.job_changed(view(doc.as_dict()))  # loop-query: 只有结果不明的件才查电脑（`outlet`），别的不查
            continue
        # 上一次写没写进去不知道：原因同收回的一样记结果不明，这一次它没核就回的（`ack_rules.unchecked`）不当没写进去（D-228）
        doc.update({"attempt": attempt, "fence": int(doc.fence or 0) + 1, "reason": LOST,
                    "lease_expires_at": moment + timedelta(seconds=ack_rules.LEASE_SECONDS)})
        documents.persist(doc)
        products.job_changed(view(doc.as_dict()))  # loop-query: 只有结果不明的件才查电脑（`outlet`），别的不查
        peers = devices.peers()
        return [_job(doc, reach[doc.book_key], route_contracts.Job(doc.name, doc.book_key, doc.actor,
                                                                    int(doc.payload_version or 1), doc.route_device or ""),
                     peers.get(context.device))]
    return []


def _job(doc, spelling, job, peer):
    payload = wire_location.localize(json.loads(doc.payload or "{}"), path=spelling.path, root=spelling.root,
                                     row=spelling.row, uid=spelling.uid)
    # 带换算的行按这台电脑的新旧交（D-45）：只改交出去的这一份，存着的不动
    payload = desktop_units.for_desktop(payload, (peer or route_contracts.Peer()).payload_version)
    # 代录钉的是执行的那台、不是定时任务：电脑前照旧可能有人
    attended = route_contracts.attended(job._replace(route_device="") if operator_contracts.is_operator(payload) else job, peer)
    # 推的人在哪段对话里推的（只在他登录过这台电脑时给，CC 桌面版 1.12.23 ⑨：一批没录成的通知点开回到那段对话；
    # 记法同 ERP 推送工具 `push_followup.note_origin("erp", "<单据类型>:<单号>")`）
    # 只是顺带的可选信息：取不到只记日志、照常交单
    try:
        from pearnly_core.assistant import push_followup

        session = push_followup.origin_session("erp", f"{doc.source_doctype}:{doc.source_name}",
                                               (peer or route_contracts.Peer()).users) if doc.source_name else ""
    except Exception:
        frappe.log_error(title="Push origin lookup failed")
        session = ""
    return queue_contracts.job(doc.name, {"history": doc.source_name or "", "invoice_no": doc.label or None,
                                          "frozen_payload": payload}, attended, session=session or None)


def _busy(device, moment):
    return bool(frappe.db.sql(f"""SELECT name FROM `tab{JOB}` WHERE lease_device = %s AND status = 'leased'
        AND lease_expires_at > %s LIMIT 1""", (device, moment)))


def _heads(keys, device, peer, moment=None, since=None):
    """各份账套里**这台电脑能写的**排在最前的那件（按交进来的先后）；有一件正在写的账套不算（等它写完）。

    只在归这台写的单里取排头（录入人在这台电脑上登录过 CC，或钉在这台电脑上的单；`route_contracts.owns`），同 Cowork
    `companion.queue_heads`；``since``（站点时区、库里排队时刻的写法，:func:`_since`）不为空时还看那之后排的别人的单（替写）。验收 10-25：原来每份账套不分是谁的单只取最前一件，那件的录入人名下没有电脑时，同一份账套
    后面所有人的单都领不到（CC 一直在领、30 分钟 126 次全是空）。"""
    marks = ", ".join(["%s"] * len(keys))
    taken = {row[0] for row in frappe.db.sql(f"""SELECT DISTINCT book_key FROM `tab{JOB}`
        WHERE status = 'leased' AND book_key IN ({marks})""", tuple(keys))}
    users = sorted({user for user in peer.users or () if user})
    mine = f"(route_device = %s OR (IFNULL(route_device, '') = ''{' AND actor IN (' + ', '.join(['%s'] * len(users)) + ')' if users else ''}))"
    args = [*keys, device, *users]
    if since is not None:
        # 这台上有人能替别人写（用户 11-17 定稿）：再看切换时刻之后排的别人的单（旧件闸，`writer_rule`）；定时任务（钉在别的电脑上的）照旧不看。
        # 切换前排的别人的件不进排头，不挡这本账套后面的新件
        mine = f"({mine} OR (IFNULL(route_device, '') = '' AND creation >= %s{' AND payload NOT LIKE %s' if peer.cloud and not CLOUD_OPERATES else ''}))"
        args.append(since)
        if peer.cloud and not CLOUD_OPERATES:
            args.append(operator_contracts.OPERATOR_LIKE)  # 云端那台不替人做代录（12-22 代录不含云端）；钉在它上面的旧件照旧由它收尾
    rows = frappe.db.sql(f"""SELECT name, actor, book_key, payload_version, route_device, reason, lease_expires_at, source_doctype,
        source_name, creation, modified, last_device FROM `tab{JOB}`
        WHERE status = 'queued' AND book_key IN ({marks}) AND {mine} ORDER BY creation, name LIMIT {HEAD_SCAN}""",
                         tuple(args), as_dict=True)
    heads, seen = [], set(taken)
    for row in rows:  # 每份账套取第一条（同 `route_contracts.heads`，这里的键叫 book_key）
        if row.book_key in seen:
            continue
        if not route_contracts.owns(device, peer, row.actor, row.route_device or "") and not (
                since is not None and not row.route_device and _open(row.creation)):
            continue
        seen.add(row.book_key)
        if ((ack_rules.rests(row.reason) or row.reason == LOST) and moment is not None and row.lease_expires_at
                and row.lease_expires_at > moment):
            continue  # 这本账套的排头在等账套（Express 开着 / 别的电脑在写 / 暂时够不到）、还没歇够：整本先不派（后面的单也等它），看别的账套
        heads.append(row)
        if len(heads) >= route_contracts.MAX_HEADS:
            break
    return heads


def _refuse(doc, reason):
    """领单时发现派不出去（没有够新的电脑、提交人此刻不能交单）：转人工。可能已写进去的（:func:`maybe_written`）原因仍记结果不明、
    仍钉在原来那台：换成别的原因，人再点重试就撤旧件另交一件，写出第二张（12-24）。"""
    lost = maybe_written(doc.as_dict())
    doc.update({"status": "manual", "reason": LOST if lost else reason, "stage": "needs_review"})
    if lost:
        doc.attempt = ack_rules.MAX_ATTEMPTS  # 派不出去、那台也就核不了：问人，不让【重试】一直绕回这里（12-24）
    documents.persist(doc)
    products.job_changed(view(doc.as_dict()))


def _first_book(device):
    """``任务号 → 这台电脑领过的、这个代录任务最早那件写账件是哪本账套``（`express_operator.written_book`，D-252）。"""
    def earliest(task):
        rows = frappe.get_all(JOB, filters={"last_device": device, "creation": [">", _now() - timedelta(seconds=written_book.KEEP_SECONDS)],
                                            "payload": ["like", f'%"{task}"%']}, fields=["payload", "book_key as book"],
                              order_by="creation asc", limit_page_length=written_book.EARLIER_MAX)
        return written_book.earliest_of(rows, task)
    return earliest


def _stays_on_first(doc, device) -> bool:
    return written_book.stays_on_first(doc.payload, device, doc.book_key, devices.reported_of(device), _first_book(device))


def _claim(context, request, moment):
    reach = books.writable(context.device)
    if not reach:
        return []
    peers = devices.peers()
    me = peers.get(context.device) or route_contracts.Peer()
    peers[context.device] = me._replace(online=True)
    # 这台上登录过 CC 的人里可能有人替别人写（用户 11-17 定稿，产品声明 ``stand_in``）：排头再看切换时刻之后排的别人的单
    helping = bool(me.users) and products.stand_in_enabled()
    heads = _heads(sorted(reach), context.device, me, moment, since=_since() if helping else None)
    if not heads:
        return []
    reachers = books.reachers([head.book_key for head in heads])
    for head in heads:
        job = route_contracts.Job(head.name, head.book_key, head.actor, int(head.payload_version or 1),
                                  head.route_device or "")
        # 替这件写记谁：这台的登录人里此刻能替提交人写的（产品判），添加提交人的那位排前（Frappe 原生 User.owner，主会话 11-19）；
        # 旧件闸：切换时刻之前排的件不替（领单时再核一次）
        helper = _helper(me.users, head) if helping and head.actor not in (me.users or ()) and _open(head.creation) else ""  # loop-query: 每份账套一件排头（至多 MAX_HEADS），领到一件就返回
        # 发起的这台先写、这台刚写失败过先让给提交人别的在线电脑（用户 12-14，共用 `route_contracts.yields`，最多让 15 秒）
        decision = route_contracts.decide(context.device, job, reachers.get(head.book_key) or [], peers,
                                          route_contracts.Account(), moment, stand_in=helper,
                                          origin=devices.origin(head.actor, peers), tried=_tried(head),
                                          waited=_waited(head, moment))
        if not decision.take and decision.reason != route_contracts.NEEDS_UPDATE:
            continue
        try:
            doc = frappe.get_doc(JOB, head.name, for_update=True)
        except frappe.QueryDeadlockError:  # conflict-ok: 领单加锁读本身的 1020，输了空手回去、下一轮再领；这一段不保存，关隔离后读到最新
            # 两台电脑同时来领同一件（替写后同一件有几台能领）：排头是旧快照读到的，另一台刚领走并提交，这里加锁读撞「记录已变」
            # （MariaDB 1020）。库已把这次领单的整个事务回滚（保存点也不在了，流程 erp.writer-at-claim 实测）：这件归那台，
            # 这次空手回去、不报错，电脑下一轮再来领（报到时刻随下一轮再记）
            frappe.db.rollback()
            return []
        if doc.status != "queued":
            continue
        if not decision.take or _stays_on_first(doc, context.device):  # loop-query: 只对要领的这一件
            # 归这张单、够得到它的电脑没有一台支持这个载荷版本：等不来，转人工（与 Cowork 同一个原因码）。代录任务换了账套、这一版 CC 却仍会
            # 录进第一本的（D-252）同样请人更新
            _refuse(doc, OUTDATED)  # loop-query: 只有结果不明的件才查电脑（`outlet`），别的不查
            continue
        # 提交人此刻还能交单（签发有效）；替写的由替写人签（产品已核他有权限），提交人只要账号没停用（收银日汇总由系统建、
        # 收款员不在电脑上登录 CC，用户 11-17 定稿：任何成员的单都能写）
        if not (devices.issuer_valid(doc.actor) if decision.route != route_contracts.STAND_IN else _enabled(doc.actor)):  # loop-query: 同上，只对要领的这一件
            _refuse(doc, "cc_desktop.actor_not_allowed")  # loop-query: 只有结果不明的件才查电脑（`outlet`），别的不查
            continue
        if (doc.cancel_requested and doc.reason != LOST) or not products.still_wanted(view(doc.as_dict())):  # loop-query: 只有结果不明的件才查电脑（`outlet`），别的不查
            # 领单前兜底（11-13）：来源单据排队后作废、撤写账件那一步没接上的路径，也不交给电脑写；写着时要撤的（:func:`request_cancel`）同
            if unknown(doc.as_dict()):  # 单据不要了、可能已写进去的：不派也不撤，停在结果不明
                drop(doc.name, doc.cancel_requested or VOIDED)  # loop-query: 每份账套一件排头（至多 MAX_HEADS），少见
                continue
            doc.update({"status": "cancelled", "reason": doc.cancel_requested or VOIDED, "route_device": None})
            documents.persist(doc)
            products.job_changed(view(doc.as_dict()))  # loop-query: 只有结果不明的件才查电脑（`outlet`），别的不查
            continue
        point = "pcc_lease_" + uuid.uuid4().hex
        frappe.db.savepoint(point)
        try:
            # 替写的记下是谁（只作记录与排查，单上的提交人 actor 不变）；本人的电脑写的清空
            doc.update({"status": "leased", "lease_device": context.device, "last_device": context.device,
                        "lease_expires_at": moment + timedelta(seconds=ack_rules.LEASE_SECONDS),
                        "writing_key": doc.book_key, "fence": int(doc.fence or 0) + 1, "stage": "",
                        "writer": helper if decision.route == route_contracts.STAND_IN else None})
            documents.persist(doc)
        except frappe.UniqueValidationError:
            # 同一份账套另一件刚被别的电脑领走（写者锁）：这份账套等它写完，看下一份
            frappe.db.rollback(save_point=point)
            continue
        products.job_changed(view(doc.as_dict()))  # loop-query: 只有结果不明的件才查电脑（`outlet`），别的不查
        written_book.handed(doc.payload, context.device, doc.book_key, reach[doc.book_key].path)
        return [_job(doc, reach[doc.book_key], job, peers.get(context.device))]
    return []


def _local_tz():
    return ZoneInfo(frappe.utils.get_system_timezone())


def _tried(head) -> tuple:
    """这件刚在哪台写失败过（普通失败回到排队、没写进去，`acknowledge`）：等账套（`ack_rules.rests`，整本账套的事，换台也一样）、
    结果不明（钉回原电脑，防重写）不算。"""
    reason = head.get("reason") or ""
    if not head.get("last_device") or not reason or reason == LOST or ack_rules.rests(reason):
        return ()
    return (head.last_device,)


def _waited(head, moment) -> float:
    """这件可以领了多少秒（排队或回到排队那一刻起，库里 ``modified`` 是站点时区）：按 UTC 比 ``moment``。读不出当很久（不让）。"""
    at = head.get("modified") or head.get("creation")
    if not isinstance(at, datetime):
        return float(route_contracts.PREFER_SECONDS)
    at = at.replace(tzinfo=_local_tz()) if at.tzinfo is None else at
    return (moment.replace(tzinfo=timezone.utc) - at.astimezone(timezone.utc)).total_seconds()


def _since():
    """旧件闸（`writer_rule`）换成库里排队时刻（``creation``，站点时区）的写法：没配回最早，配了读不出回最晚（一件都不替）。"""
    moment = datetime.strptime(route_contracts.db_time(writer_rule.current()), "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=timezone.utc)
    if moment.year in (1970, 9999):
        return moment.replace(tzinfo=None)
    return moment.astimezone(_local_tz()).replace(tzinfo=None)


def _open(creation) -> bool:
    """这件（``creation`` 站点时区）能不能由别人的电脑替写（共用 ``route_contracts.stand_in_open``，按 UTC 比）。"""
    if not isinstance(creation, datetime):
        return False
    at = creation.replace(tzinfo=_local_tz()) if creation.tzinfo is None else creation
    return route_contracts.stand_in_open(at, writer_rule.current())


def _enabled(user) -> bool:
    return user == "Administrator" or bool(user and frappe.db.get_value("User", user, "enabled"))


def _helper(users, head) -> str:
    """这台电脑替 ``head`` 的提交人写时记谁（共用 ``route_contracts.pick_user``）：不是提交人、产品认可此刻能替这件写的登录人；
    添加提交人的那位排前（谁建的这个用户，Frappe 原生 ``User.owner``，主会话 11-19），取不到按用户名。只在几台都在线时排先后。"""
    inviter = (frappe.db.get_value("User", head.actor, "owner") or "") if head.actor else ""
    job = {"source_doctype": head.source_doctype, "source_name": head.source_name, "actor": head.actor, "book_key": head.book_key}
    return route_contracts.pick_user(users, lambda user: user != head.actor and products.stand_in(user, job), inviter)


def lease(context, body) -> dict:
    request = queue_contracts.lease_request(body)
    del request
    context = devices.revalidate(context)
    moment = _now()
    jobs = _redeliver(context, moment)
    _recover(moment, context.device)
    devices.touch(context)
    if not jobs:
        jobs = [] if _busy(context.device, moment) else _claim(context, {}, moment)
    from pearnly_core.cc_desktop import operator_controls, request_wake, rescan

    # 网页要这台整份重扫账套（`rescan`，ERP「从连接添加」的刷新）：随领单回复带下去，同 Cowork 的 master_refresh；
    # 刚建了这台够得到的按需请求（`request_wake`）：带 requests_waiting，电脑马上去领；
    # 对话里对这台留着等人的代录单做的选择（`operator_controls`，1.12.23 起）：带下去由电脑核框后点
    return queue_contracts.lease_response(jobs, rescan.command(context.device), request_wake.take(context.device),
                                          operator_controls.take(context.device, devices.version_of(context.device)))


# ── 电脑回报 ───────────────────────────────────────────────────────────────────


def _verify(meta, payload=None):
    """CC 桌面版回的推后核对 ``verify``；另拿回执新建的物料行比载荷要的「允许负库存」（`new_item_negallow.mark_verify`，12-17）。"""
    verify = (meta or {}).get("verify") if isinstance(meta, dict) else None
    if not isinstance(verify, dict):
        return "", ""
    verify = new_item_negallow.mark_verify(verify, payload, report_rules.sanitize_new_masters(
        meta.get(report_rules.NEW_MASTERS_META)))
    state = str(verify.get("state") or "")[:20]
    return state, json.dumps(verify, ensure_ascii=False, sort_keys=True)[:10000]


def _payload_of(doc) -> dict:
    try:
        payload = json.loads(doc.payload or "{}")
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _reply(doc, stage, replayed=False, wire=None):
    """``wire``：回给电脑的状态另给（要撤的件这边记撤掉，电脑照这一轮本来的结论收尾：`queue_contracts` 里没有撤掉这一种）。"""
    status = wire or {"queued": "pending", "leased": "pending"}.get(doc.status, doc.status)
    return queue_contracts.ack_response({
        "response_body": {"meta": {"stage": stage}}, "status": status, "replayed": replayed,
        "external_docnum": doc.docnum or None, "wire_attempt": max(1, int(doc.attempt or 0)),
        "result_unknown": False, "reason": doc.reason or ""})


def _stored_meta(request):
    """回执的 meta 加上逐行回执里的存货码（CC 每行报 seq / name / stkcod，见 companion ``dbf_detail.line_mode``）。"""
    meta = dict(request["meta"] or {})
    codes = [{"seq": row["seq"], "name": str(row.get("name") or "")[:140], "code": str(row["stkcod"]).strip()[:40]}
             for row in request["line_modes"] or []
             if isinstance(row.get("seq"), int) and str(row.get("stkcod") or "").strip()]
    if codes:
        meta["line_codes"] = codes
    return meta


# 回执 meta 存进写账件的上限（字符）：超了截断会成坏 JSON、整份 meta 都读不出来
META_JSON_LIMIT = 200000


def _meta_json(meta) -> str:
    """回执 meta → 存进写账件的 JSON。这一件新建的主档行（``new_masters``，12-05）先净化（每张表限量）；整份仍超长时先去掉它再存
    ——它只是让目录早一点看见刚建的档，下一次定时读回本来就会带上；其余 meta（单号核对、逐行存货码、收款结果等）不丢。"""
    meta = dict(meta or {})
    if report_rules.NEW_MASTERS_META in meta:
        clean = report_rules.sanitize_new_masters(meta[report_rules.NEW_MASTERS_META])
        if clean:
            meta[report_rules.NEW_MASTERS_META] = clean
        else:
            meta.pop(report_rules.NEW_MASTERS_META)
    text = json.dumps(meta, ensure_ascii=False, sort_keys=True)
    if len(text) > META_JSON_LIMIT and report_rules.NEW_MASTERS_META in meta:
        meta.pop(report_rules.NEW_MASTERS_META)
        text = json.dumps(meta, ensure_ascii=False, sort_keys=True)
    return text[:META_JSON_LIMIT]


def _lost_once(doc) -> bool:
    """已收回、总共只丢过一次的：迟到的回执说的就是丢的那一次，它说没写进去就是没写进去。领着的（重派回来的）、丢过不止一次的、交回去
    重试过的、已经改问人的都不算——分不出它说的是哪一次。"""
    return doc.status != "leased" and int(doc.attempt or 0) == 1 and not doc.stage


def _late_partial(doc, request, success) -> bool:
    """代录 held（11-14）：这件按「未完成 + 半截单号」收过回执，人在 Express 里答完框、单存完后，同一台电脑用同一件补报「已写入
    + 那个单号」。只收这一种（``common.late_partial_success``）。"""
    from pearnly_core.express_rules.push.common import late_partial_success

    try:
        stored = json.loads(doc.meta_json or "{}")
    except ValueError:
        return False
    return late_partial_success(success, doc.status, stored, request["express_docnum"])


def _misplaced(doc, request, told, answered, device) -> dict:
    """代录报写成了、录进的却是另一本（`express_operator.written_book`，D-252）：要写的那本里没有它。不记成功：结果不明、直接问人，不再交给电脑
    （它会照本机记的再报一次成功）。人已经核对过的照人说的。实际录进哪本、单号留在回执里，另记一条错误日志，那张要人去作废。"""
    where = written_book.noted(told, request["express_docnum"], doc.book_key, lambda path: books.canonical(device, path),
                               lambda: books.spelling(device, doc.book_key) is not None)
    frappe.log_error(title="Express operator document written into another account set",
                     message=f"{doc.name} {doc.source_doctype}:{doc.source_name} wanted {doc.book_key} wrote {where['book'] or '?'} docnum {where['docnum'] or '-'}")
    if not answered:
        doc.update({"status": "manual", "reason": LOST, "stage": "", "attempt": ack_rules.MAX_ATTEMPTS, "route_device": doc.lease_device or doc.route_device,
                    "lease_device": None, "lease_expires_at": None, "writing_key": None,
                    "meta_json": _meta_json({**_stored_meta(request), written_book.ELSEWHERE: where})})
        documents.persist(doc)
        products.job_changed(view(doc.as_dict()))
    return _reply(doc, "success", wire="success") if request["result"] == "success" else _reply(doc, "needs_review", wire="manual")   # 电脑照它这一轮的结论收尾：不重录、不再报


def acknowledge(context, body) -> dict:
    request = queue_contracts.ack_request(body)
    context = devices.revalidate(context)
    found = frappe.db.sql(f"SELECT name FROM `tab{JOB}` WHERE name = %s FOR UPDATE", (request["log_id"],))
    if not found:
        raise frappe.AuthenticationError
    doc = frappe.get_doc(JOB, found[0][0])
    success = request["result"] == "success"
    answered = doc.stage == ANSWERED and (doc.written_by_device or doc.route_device) == context.device  # 人核对后记下的，原来那台才回报
    if answered and not success:
        # 它说没写进去：人说的为准（已入账的不改；没有入账的一致）。回给电脑照它这一轮的结论收尾
        transition = ack_rules.acknowledgement(branch="legacy", attempt=int(doc.attempt or 0), success=False,
                                               outcome=request["outcome"], error=request["error"])
        return _reply(doc, transition.stage, wire=transition.status)
    if doc.status == "success" and not answered:
        # 同一件已经记成功（回执重发）：照原样回，不再改
        if doc.written_by_device != context.device:
            raise frappe.AuthenticationError
        return _reply(doc, "success", replayed=True)
    mine = answered or (doc.status == "leased" and doc.lease_device == context.device) or (
        doc.status in ("queued", "manual") and doc.reason == LOST and doc.route_device == context.device) or (
        doc.last_device == context.device and _late_partial(doc, request, success))
    if not mine:
        # 不是这台电脑领的、已经交给别人的：这次回执不算（电脑丢掉它）
        raise frappe.AuthenticationError
    told = common.sanitize_push_meta(request["meta"]) or {}   # 先净化再认：说不全的 ``written_in`` 不算（同 Cowork）
    if written_book.misplaced(told, doc.payload, context.device, doc.book_key, lambda path: books.canonical(context.device, path),
                              _first_book(context.device)) if success else written_book.kept_out(told, doc.payload):
        return _misplaced(doc, request, told, answered, context.device)
    transition = ack_rules.acknowledgement(branch="legacy", attempt=int(doc.attempt or 0), success=success,
                                           outcome=request["outcome"], error=request["error"])
    # 直写说「账套里可能已经有这张」（A14，12-27，``meta.maybe_written``）：同下面代录那种收法。电脑回要人处理的（撤不了、认不清）
    # 每次计一次、满 ``MAX_ATTEMPTS`` 转人工问人；电脑按「等账套」回的（上次的写入程序还在跑 = 账套正忙）歇一会儿再派、不计次、
    # 仍只回原电脑，等多少次由电脑数（``worker.BUSY_MAX_WAITS``），数满了它改回要人处理
    # 上一次就结果不明、重派回来它还没核就回的（D-228），同一种收法
    half = (common.direct_maybe_written(success, request["meta"]) or common.operator_maybe_written(success, request["meta"])
            or (doc.reason == LOST and not _lost_once(doc) and ack_rules.unchecked(
                success, transition.stage, request["error"], operator=operator_contracts.is_operator(doc.payload),
                version=devices.version_of(context.device))))
    if half and (doc.status != "leased" or doc.cancel_requested or not ack_rules.rests(transition.reason)):
        # 代录录到一半断了（12-22）：不放开给别的电脑。已经按结果不明收过的（回执重发、人点了停止）不再动
        if doc.status == "leased":
            doc.update({"stage": transition.stage, "meta_json": _meta_json(_stored_meta(request))})
            _pin_lost(doc)
        return _reply(doc, transition.stage, wire=transition.status)
    values = {"lease_device": None, "lease_expires_at": None, "writing_key": None, "stage": transition.stage,
              "meta_json": _meta_json(_stored_meta(request))}
    if transition.status == "success":
        state, verify = _verify(request["meta"], _payload_of(doc))
        values.update(status="success", docnum=str(request["express_docnum"] or "")[:40], reason="",
                      verify_state=state, verify_json=verify, written_by_device=context.device,
                      written_at=_now(), route_device=None)
    elif transition.status == "pending":
        # 等账套 / 普通失败重试：没写进去（CC 桌面版失败整单回滚），谁的电脑能写都行；代录的仍归钉的那台（:func:`_kept`）
        # 代录录到一半的（``half``）在等账套：照样歇、不计次数，但仍是结果不明、钉在原电脑
        values.update(status="queued", attempt=transition.attempt, reason=LOST if half else transition.reason or "",
                      route_device=context.device if half else _kept(doc))
        if half:
            values["meta_json"] = _meta_json({**_stored_meta(request), ack_rules.WAITING_FOR: transition.reason})
        if ack_rules.rests(transition.reason):
            # 这本账套此刻写不了（Express 开着 / 别的电脑在写 / 暂时够不到，`ack_rules.REST_CODES`）：歇一会儿再派（排队中的记录借
            # 租约到期栏记「这之前不派」，同一个时钟；`_heads` 据此跳过整本）。不歇的话 CC 桌面版处理过一件就立刻再领，约 1.5 秒一次
            values["lease_expires_at"] = _now() + timedelta(seconds=ack_rules.EXPRESS_OPEN_REST_SECONDS)
    else:
        values.update(status="manual", attempt=transition.attempt, reason=transition.reason or transition.stage,
                      route_device=_kept(doc))
    wire = None
    if doc.cancel_requested and values.get("status") == "queued":
        wire = "pending"
        # 写着时要撤（:func:`request_cancel`）、这一轮没写进去要再排（等账套、普通失败整单回滚）：撤掉，不再派（12-03 NLT #8）。
        # 写成的照实记成功；转人工的照实记转人工（失败的原因要人看见，产品按自己的撤回规则处理）
        values.update(status="cancelled", reason=doc.cancel_requested, route_device=None, lease_expires_at=None)
    doc.update(values)
    documents.persist(doc)
    # ``answered``：之前的结论是人核对后记下的（:func:`resolve`），这次是原来那台电脑的真回执，产品照它更正单号
    products.job_changed({**view(doc.as_dict()), **({"answered": True} if answered else {})})
    return _reply(doc, transition.stage, wire=wire)
