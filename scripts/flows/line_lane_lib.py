"""实验栈实证（11-28，LINE 按用户一条道）：同一个 LINE 用户几乎同时发来多条事件时，每条都收下、都有结果、顺序稳定。

在本机实验栈（maclab，站点 ``*.maclab.localhost``）的 bench 容器里跑，一个进程模拟 LINE 平台：

- 每个 webhook 请求一个线程、各自的 Frappe 上下文与数据库连接（同 gunicorn gthread 的请求线程），签名验过之后调真实的
  ``pearnly_core.line.webhook``，回应之后跑请求的 ``after_response`` 回调（修后：在这里起道的排空线程，与线上同一段代码）；
- LINE 出站（回复 / 推送 / 三个点）与取图换成记录器，识别换成假引擎（睡 1–3 秒、记计费参考号，零费用），识别队列换成
  本进程里 2 路并发的线程（同线上 ocr 池的并发度），不排进栈里真正的 ocr worker；
- 只建、只删自己的测试数据（LINE 用户 ``Ulanelab…``、绑定、会话、收单记录、事件行）。

    docker exec -i <栈>-erp-bench-1 /home/frappe/frappe-bench/env/bin/python - erp erp.maclab.localhost <账号> <公司> [--images 10] < scripts/flows/line_lane_lib.py
    docker exec -i <栈>-cowork-bench-1 /home/frappe/frappe-bench/env/bin/python - cowork cowork.maclab.localhost <账号> [--images 10] < 同上

回归实验室里由流程 `erp.line.lane` / `cowork.line.lane`（`scripts/flows/line_lane_burst.py`）照同样的跑法调它。
ERP 这一格要先把这家公司的「接 Express」关掉（识别后不去问 Express 的题，只看收件与出卡）：流程里由 `lab.set_fields` 改、跑完还原；单跑时自己改、自己还原。
修前（没有道的源码）与修后各跑一次。末行打印 ``RESULT {...}``，每格 ``ok`` 为真才算通过（退出码 0）。

格：① 同一个人同时发 10 张（ERP 途中点第一张卡上的「取消」）：10 条收单、10 个计费参考号各一次、10 张卡、收单按发送序、
没有「Could not store」、没有 failed 事件、推送 0；② 重投同一事件：不多一条、不多扣；③ 两个人同时各发 10 张：各自同 ①；
④（只在有道的源码上）线程死在半路：没回复过的那条推一次「请稍后重试」、回复过的不推，后面排着的由扫描接走、只处理一次；
⑦（Cowork，12-18）一份原件识别出 7 张（仅识别）：按页回、点【继续】出完，7 张卡、每次 ≤5 条、推送 0。⑤（ERP）会话停在等转账凭证，凭证图与【取消】同时到：会话保持已取消、刚存的凭证删掉（第二期 L8）。⑥（12-16 连点）同一个人
2.1 / 2.2 秒间隔连点同一个按钮三下只回第一下、隔 20 秒再点照常回，0.8 秒双击另一个按钮只回一次（同 ① 的同时 10 张都收下）。① 另记跑格期间新增的
「识别完出题撞了、降级直接出卡」错误日志（第二期 L6），应为 0。DMS 身份证 × 手机号（第二期）实验栈上没有 DMS 站点，只有离线单测。
"""
import glob
import json
import os
import random
import secrets
import sys
import threading
import time
import traceback
import types
from contextlib import ExitStack
from datetime import timedelta
from unittest.mock import patch

import frappe

SITES = "/home/frappe/frappe-bench/sites"
SIGNATURE = "lab-signature"
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


class Recorder:
    def __init__(self):
        self.lock = threading.Lock()
        self.out, self.billing, self.loading = [], [], 0

    def post(self, url, headers=None, json=None, timeout=None, **kwargs):
        with self.lock:
            if url.endswith("/chat/loading/start"):
                self.loading += 1
            else:
                kind = "reply" if url.endswith("/reply") else "push" if url.endswith("/push") else url
                self.out.append({"kind": kind, "at": time.time(), "to": (json or {}).get("to"),
                                 "token": (json or {}).get("replyToken"), "messages": (json or {}).get("messages") or []})
        return _Response()

    def get(self, *args, **kwargs):
        return _Response(content=PNG)

    def request(self, method, url, **kwargs):
        return self.post(url, **kwargs) if method.upper() == "POST" else self.get(url, **kwargs)


class _Response:
    status_code = 200

    def __init__(self, content=b"{}"):
        self.content, self.text, self.headers = content, content.decode("latin1"), {}

    def json(self):
        return {}

    def iter_content(self, size=None):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class AfterResponse(list):
    def add(self, fn):
        self.append(fn)


def connect(site):
    if not site.endswith((".maclab.localhost", ".regression.localhost")):
        raise SystemExit("lab sites only")
    os.chdir(SITES)
    frappe.init(site=site, sites_path=SITES, force=True)
    frappe.connect()


class Lab:
    def __init__(self, product, site, user, company):
        self.product, self.site, self.user, self.company = product, site, user, company
        self.rec = Recorder()
        self.ocr_slots = threading.BoundedSemaphore(2)
        self.ocr_threads, self.events_sent, self.reply_tokens, self.accounts = [], {}, {}, {}
        self.jobs, self.people = set(), {}
        self.records_per_file = 1  # Cowork 假识别一份原件出几张票（格 7 翻页：一个 PDF 出 7 张）

    # ── 替身 ────────────────────────────────────────────────────────────────
    def patches(self, stack):
        from pearnly_core import line
        from pearnly_core.execution import work

        fake = types.SimpleNamespace(post=self.rec.post, get=self.rec.get, request=self.rec.request,
                                     RequestException=line.requests.RequestException,
                                     exceptions=line.requests.exceptions, Session=line.requests.Session)
        stack.enter_context(patch.object(line, "requests", fake))
        stack.enter_context(patch.object(line, "verify_signature", lambda body, sig: sig == SIGNATURE))
        stack.enter_context(patch.object(line, "can_send", lambda: True))
        stack.enter_context(patch.object(line, "mirroring", lambda: False))
        stack.enter_context(patch.object(line, "_headers", lambda: {"Authorization": "Bearer lab"}))
        stack.enter_context(patch.object(line, "get_profile", lambda user_id: {}))
        stack.enter_context(patch.object(line, "user_language", lambda user_id, default=None: "th"))
        stack.enter_context(patch.object(line, "download_message_content", lambda message_id, **kw: PNG))
        stack.enter_context(patch.object(work, "submit", self.submit))
        if self.product == "erp":
            from pearnly_erp_portal.integrations import intake

            stack.enter_context(patch.object(intake, "_recogniser", lambda direction: self))
            from pearnly_erp_portal.products import line_rules

            real_decide = line_rules.decide

            def decide(**kwargs):
                # 服务行识别只是推荐、仍要人点（12-05 c609aa900）；本流程测排队不测按行追问：当这家对方点过一次「只记账」已记住
                if kwargs.get("recognised") == line_rules.SERVICE and not kwargs.get("remembered"):
                    kwargs["remembered"] = {"item_type": line_rules.SERVICE}
                return real_decide(**kwargs)

            stack.enter_context(patch.object(line_rules, "decide", decide))
        else:
            from pearnly_cowork.files import service as originals
            from pearnly_cowork.line import cards, intake as cw_intake
            from pearnly_cowork.ocr.execution import service as recognition

            real_enqueue = frappe.enqueue

            def enqueue(method, **kwargs):
                if method != "pearnly_cowork.line.intake.store":
                    return real_enqueue(method, **kwargs)
                job = kwargs.get("job_id")
                with self.rec.lock:  # 同 RQ 的 deduplicate：同一个任务号只排一次
                    if job in self.jobs:
                        return None
                    self.jobs.add(job)
                for key in ("queue", "enqueue_after_commit", "deduplicate", "job_id"):
                    kwargs.pop(key, None)
                self.background(lambda: cw_intake.store(**kwargs), "Guest")

            stack.enter_context(patch.object(cw_intake.frappe, "enqueue", enqueue))
            stack.enter_context(patch.object(originals, "create",
                                             lambda workspace, filename, content, key: {"name": "lanelab-src-" + key}))
            stack.enter_context(patch.object(recognition, "submit", self.cowork_submit))
            stack.enter_context(patch.object(cards, "previews", lambda records, card=None: [
                {"type": "flex", "altText": str(record), "contents": {}} for record in records]))

    def recognise(self, files, billing_reference="", **kwargs):
        """假识别：睡 1–3 秒、记一次计费参考号，回一张只有服务行的采购票（服务行按「已记住只记账」，不触发按行追问）。"""
        time.sleep(random.uniform(1, 3))
        with self.rec.lock:
            self.rec.billing.append(billing_reference)
        tag = billing_reference.rsplit(":", 1)[-1]
        return {"doc_no": "LANE-" + tag[-6:], "doc_date": "2026-11-28", "doc_kind": "purchase_invoice", "has_vat": 1,
                "supplier_name": "lane lab supplier",
                "lines": [{"item_type": "service", "description": "lane lab service", "qty": 1, "unit_price": 10,
                           "vat_rate": 7}]}

    def background(self, fn, user):
        """后台任务替身：本进程里起线程跑（同 short 队列的任务，自建自关上下文）。"""
        def job():
            connect(self.site)
            try:
                frappe.set_user(user)
                fn()
                frappe.db.commit()
            except Exception:
                frappe.db.rollback()
                with self.rec.lock:
                    self.rec.out.append({"kind": "job-error", "error": traceback.format_exc()[-800:]})
            finally:
                frappe.destroy()

        thread = threading.Thread(target=job)
        thread.start()
        self.ocr_threads.append(thread)

    def cowork_submit(self, source, key, **kwargs):
        """Cowork 受理识别替身：记一次参考号；2 路并发睡 1–3 秒后按识别完成回调（同 `cowork_ocr_recognized`）。"""
        from pearnly_cowork.line import intake as cw_intake

        with self.rec.lock:
            self.rec.billing.append(key)

        def done():
            with self.ocr_slots:
                time.sleep(random.uniform(1, 3))
                cw_intake.announce(source, "saved", ["lanelab-record-" + key] + [
                    f"lanelab-record-{key}-{index}" for index in range(1, self.records_per_file)])

        self.background(done, frappe.session.user)
        return {"state": "queued"}

    def submit(self, kind, name, payload, user, **kwargs):
        """识别队列：本进程 2 路并发跑登记的识别入口（同线上 ocr 池），不进栈里真正的 ocr worker。"""
        from pearnly_core.execution import work

        def job():
            with self.ocr_slots:
                connect(self.site)
                try:
                    frappe.set_user(user)
                    frappe.get_attr(work.handler(kind))(**payload)
                    frappe.db.commit()
                except Exception:
                    frappe.db.rollback()
                    with self.rec.lock:
                        self.rec.out.append({"kind": "ocr-error", "error": traceback.format_exc()[-800:]})
                finally:
                    frappe.destroy()

        thread = threading.Thread(target=job)
        thread.start()
        self.ocr_threads.append(thread)
        return {"name": name}

    # ── 准备 / 清理 ─────────────────────────────────────────────────────────
    def prepare(self, line_user):
        from pearnly_core import line_binding, line_session

        connect(self.site)
        try:
            # 一个本地账号只绑一个 LINE 号（绑新的会收回旧的）：每个测试 LINE 号一个临时账号，角色同基准账号，跑完删掉
            account = "lanelab-" + line_user[-8:].lower() + "@maclab.test"
            roles = [r for r in frappe.get_roles(self.user) if r not in ("All", "Guest", "Administrator")]
            # 团队管理里「LINE」那一勾（基准岗位账号不一定开了，如回归实验室的采购 / 录入岗位）：每个测试账号都开
            if self.product == "erp":
                from pearnly_erp_portal.access.rules import LINE_ROLE
            else:
                from pearnly_cowork.access.menu import LINE_ROLE
            roles = roles + [LINE_ROLE] * (LINE_ROLE not in roles)
            frappe.get_doc({"doctype": "User", "email": account, "first_name": "lanelab", "send_welcome_email": 0,
                            "user_type": "System User", "language": "th",
                            "roles": [{"role": role} for role in roles]}).insert(ignore_permissions=True)
            self.accounts[line_user] = account
            line_binding.bind(line_user, account, "lane lab")
            if self.product == "erp":
                from pearnly_erp_portal.integrations import line_flow

                payload = {"direction": "purchase", "entry": "upload", "company": self.company, "party": "@doc", "is_paid": 1,
                           "payment_method": "cash", "item_kind": "service"}
                if not line_flow.ready(payload):
                    raise SystemExit("ERP choices not ready, next step: " + str(line_flow._pending(payload)))
                line_session.set_session(line_user, line_flow.STATE, payload, ttl_minutes=30)
            else:
                from pearnly_cowork.line import flow as cw_flow

                payload = {"target": cw_flow.RECOGNIZE_ONLY, "direction": "purchase"}
                if not cw_flow.ready(payload):
                    raise SystemExit("Cowork choices not ready, next step: " + str(cw_flow._pending(payload)))
                line_session.set_session(line_user, cw_flow.STATE, payload, ttl_minutes=30)
            frappe.db.commit()
        finally:
            frappe.destroy()

    def cleanup(self, users):
        connect(self.site)
        try:
            for line_user in users:
                frappe.db.delete("Pearnly LINE Session", {"line_user_id": line_user})
                frappe.db.delete("Pearnly LINE Binding", {"line_user_id": line_user})
                if self.product == "erp":
                    frappe.db.delete("ERP LINE Intake", {"line_user_id": line_user})
                frappe.db.sql("delete from `tabPearnly LINE Event` where event_id like %s", ("lanelab-%",))
                if frappe.db.table_exists("Pearnly LINE Lane"):
                    frappe.db.delete("Pearnly LINE Lane", {"line_user_id": line_user})
            frappe.db.commit()
            for account in self.accounts.values():
                try:
                    frappe.delete_doc("User", account, force=True, ignore_permissions=True)
                    frappe.db.commit()
                except Exception:  # noqa: BLE001 —— 删不掉（被别的记录引用）就停用
                    frappe.db.rollback()
                    frappe.db.set_value("User", account, "enabled", 0)
                    frappe.db.commit()
        finally:
            frappe.destroy()

    # ── 投递 ────────────────────────────────────────────────────────────────
    def deliver(self, events, start_gate=None):
        """一个 webhook 请求：签名验过 → 真实 webhook → 回应之后跑 after_response（修后在这里起道的线程）。"""
        from pearnly_core import line
        from werkzeug.wrappers import Request

        if start_gate:
            start_gate.wait()
        connect(self.site)
        try:
            frappe.set_user("Guest")
            body = json.dumps({"events": events}).encode()
            request = Request.from_values(method="POST", data=body, headers={"X-Line-Signature": SIGNATURE},
                                          content_type="application/json")
            request.after_response = AfterResponse()
            frappe.local.request = request
            frappe.local.response = frappe._dict()
            result = line.webhook()
            frappe.db.commit()
            for callback in request.after_response:
                callback()
            return result
        except Exception:
            frappe.db.rollback()
            with self.rec.lock:
                self.rec.out.append({"kind": "webhook-error", "error": traceback.format_exc()[-800:]})
        finally:
            frappe.destroy()

    def image(self, line_user, index, ts):
        # LINE 的消息号全局唯一：同一时刻两个人的第 i 张也不同号（按人加一段）
        who = self.people.setdefault(line_user, len(self.people))
        mid = "%d%02d%06d" % (int(ts), who, index)
        event = {"type": "message", "mode": "active", "timestamp": int(ts * 1000) + index,
                 "webhookEventId": "lanelab-" + secrets.token_hex(8), "replyToken": "rt-" + secrets.token_hex(8),
                 "source": {"type": "user", "userId": line_user},
                 "message": {"type": "image", "id": mid}, "deliveryContext": {"isRedelivery": False}}
        self.events_sent[event["webhookEventId"]] = (line_user, mid)
        self.reply_tokens[event["webhookEventId"]] = event["replyToken"]
        return event

    def burst(self, line_users, count):
        """每个用户同时发 ``count`` 张：每张一个 webhook 请求、同一时刻放行。"""
        gate = threading.Event()
        threads, ts = [], time.time()
        for line_user in line_users:
            for index in range(count):
                event = self.image(line_user, index, ts)
                threads.append(threading.Thread(target=self.deliver, args=([event], gate)))
        for thread in threads:
            thread.start()
        gate.set()
        for thread in threads:
            thread.join(120)

    def settle(self, timeout=150):
        """等道排空、识别跑完、卡片发完。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            for thread in list(self.ocr_threads):
                thread.join(0.2)
            alive = [t for t in threading.enumerate() if t.name == "pearnly-line-lane"] + \
                    [t for t in self.ocr_threads if t.is_alive()]
            if not alive:
                time.sleep(1)
                if not [t for t in threading.enumerate() if t.name == "pearnly-line-lane"] and \
                        not [t for t in self.ocr_threads if t.is_alive()]:
                    return True
            time.sleep(0.5)
        return False

    # ── 读结果 ──────────────────────────────────────────────────────────────
    def outcome(self, line_user, sent):
        connect(self.site)
        try:
            intakes = frappe.get_all("ERP LINE Intake", filters={"line_user_id": line_user},
                                     fields=["name", "line_message_id", "status", "creation"], order_by="creation asc",
                                     limit_page_length=100) if self.product == "erp" else []
            events = frappe.db.sql("select event_id, status, detail from `tabPearnly LINE Event` where event_id in %s",
                                   (tuple(e for e, (u, _m) in self.events_sent.items() if u == line_user) or ("-",),),
                                   as_dict=True)
            frappe.local.lang = "th"
            lost_text = frappe._("Could not store this document")
        finally:
            frappe.destroy()
        texts, cards, pushes = [], 0, 0
        for out in self.rec.out:
            if out["kind"] not in ("reply", "push"):
                continue
            mine = out["kind"] == "push" and out["to"] == line_user or out["kind"] == "reply" and \
                out["token"] in self.tokens_of(line_user)
            if not mine:
                continue
            pushes += out["kind"] == "push"
            for message in out["messages"]:
                if message.get("type") == "flex":
                    cards += 1
                elif message.get("type") == "text":
                    texts.append(message.get("text"))
        if self.product == "erp":
            billing = [ref for ref in self.rec.billing if ref.rsplit(":", 1)[-1] in {i["name"] for i in intakes}]
            order = [i["line_message_id"] for i in intakes]
        else:
            mids = {m for _e, (u, m) in self.events_sent.items() if u == line_user}
            billing = [ref for ref in self.rec.billing if ref.split(":", 1)[-1] in mids]
            intakes = [None] * len(set(billing))
            order = []
        result = {
            "intakes": len(intakes), "billing": len(billing), "billing_unique": len(set(billing)), "cards": cards,
            "pushes": pushes, "order_by_send": order == sorted(order),
            "failed_events": [e["event_id"] for e in events if e["status"] in ("failed", "expired")],
            "could_not_store": sum(t in (lost_text, "Could not store this document") for t in texts),
            "errors": [o.get("error") for o in self.rec.out if o["kind"].endswith("error")][:2],
            "texts": sorted(set(t for t in texts if t))[:6],
        }
        result["ok"] = (result["intakes"] == sent and result["billing_unique"] == sent == result["billing"]
                        and result["cards"] == sent and not result["failed_events"] and not result["could_not_store"]
                        and result["pushes"] == 0 and result["order_by_send"] and not result["errors"])
        return result

    def tokens_of(self, line_user):
        return {self.reply_tokens[e] for e, (u, _m) in self.events_sent.items() if u == line_user}


def frappe_now(site) -> str:
    connect(site)
    try:
        return frappe.utils.now()
    finally:
        frappe.destroy()


CONNECTION_WAIT = 5  # 秒：后台任务的连接几十到几百毫秒就还，真漏的不会自己走


def _connection_rows() -> list:
    """这个站点的库此刻的连接（不算查它这一个）：``[编号, 来自, 命令, 毫秒, 在做什么]``。"""
    frappe.db.rollback()
    return [list(row) for row in frappe.db.sql(
        "select id, host, command, round(time_ms), left(ifnull(info, ''), 120) from information_schema.processlist "
        "where db=%s and id<>connection_id()", (frappe.conf.db_name,))]


def _connection_owner(host) -> tuple:
    """连接这头是本容器的哪个进程：``(进程号, 命令行)``；找不到（刚关、不是本容器的）回 ``(0, "")``。"""
    try:
        port = int(str(host).rsplit(":", 1)[1])
        inode = next((row.split()[9] for row in open("/proc/net/tcp").read().splitlines()[1:]
                      if int(row.split()[1].split(":")[1], 16) == port), "0")
    except (IndexError, ValueError, OSError):
        return 0, ""
    for fd in glob.glob("/proc/[0-9]*/fd/*") if inode != "0" else ():
        try:
            if os.readlink(fd) == f"socket:[{inode}]":
                pid = int(fd.split("/")[2])
                with open(f"/proc/{pid}/cmdline") as line:
                    return pid, line.read().replace("\0", " ").strip()[:160]
        except OSError:
            continue
    return 0, ""


def connections(site) -> dict:
    """这个站点的库此刻有几个连接（不算查它这一个）。同站点的后台任务进程正好在跑一件时也连着（流程自己建的 6 个账号每个都让 Frappe 排一件
    「建联系人」，D-59）：多了先记下是谁的，再等 :data:`CONNECTION_WAIT` 秒，还在的才算没还。回 ``{"left": 还在的条数, "seen": [[谁, 在做什么, 多久后没了]]}``。"""
    connect(site)
    try:
        started, first = time.time(), _connection_rows()
        seen = {row[0]: [*_connection_owner(row[1]), *row[2:], None] for row in first}
        left = set(seen)
        while left and time.time() - started < CONNECTION_WAIT:
            time.sleep(0.02)
            now = {row[0] for row in _connection_rows()}
            for gone in left - now:
                seen[gone][-1] = round((time.time() - started) * 1000)
            left &= now
        return {"left": len(left), "seen": list(seen.values())}
    finally:
        frappe.destroy()


def _card_cancel(lab, line_user):
    """这个人收到的第一张卡上「取消」按钮的 postback 数据（等卡到，最多 60 秒）。"""
    deadline = time.time() + 60
    tokens = lab.tokens_of(line_user)
    while time.time() < deadline:
        with lab.rec.lock:
            outs = list(lab.rec.out)
        for out in outs:
            if out.get("kind") in ("reply", "push") and (out.get("token") in tokens or out.get("to") == line_user):
                for message in out["messages"]:
                    if message.get("type") != "flex":
                        continue
                    found = [d for d in _postbacks(message) if "cancel" in d.lower()]
                    if found:
                        return found[0]
        time.sleep(0.3)
    return ""


def _postbacks(node):
    if isinstance(node, dict):
        action = node.get("action") if isinstance(node.get("action"), dict) else None
        if action and action.get("type") == "postback" and action.get("data"):
            yield action["data"]
        for value in node.values():
            yield from _postbacks(value)
    elif isinstance(node, list):
        for value in node:
            yield from _postbacks(value)


def burst_with_tap(lab, line_user, count):
    """格 1：同一个人同时发 count 张；第一张卡到了以后，余下的一半与「点卡片上的取消」同时到。"""
    ts, half = time.time(), count // 2
    first = [lab.image(line_user, i, ts) for i in range(half)]
    gate = threading.Event()
    threads = [threading.Thread(target=lab.deliver, args=([event], gate)) for event in first]
    for thread in threads:
        thread.start()
    gate.set()
    data = _card_cancel(lab, line_user)
    second = [lab.image(line_user, i, ts) for i in range(half, count)]
    tap = {"type": "postback", "mode": "active", "timestamp": int(time.time() * 1000),
           "webhookEventId": "lanelab-" + secrets.token_hex(8), "replyToken": "rt-" + secrets.token_hex(8),
           "source": {"type": "user", "userId": line_user}, "postback": {"data": data}}
    lab.events_sent[tap["webhookEventId"]] = (line_user, "tap")
    lab.reply_tokens[tap["webhookEventId"]] = tap["replyToken"]
    gate2 = threading.Event()
    more = [threading.Thread(target=lab.deliver, args=([event], gate2)) for event in second + ([tap] if data else [])]
    for thread in more:
        thread.start()
    gate2.set()
    for thread in threads + more:
        thread.join(120)
    return {"tap_data": data, "tap_token": tap["replyToken"]}


def _held_texts(line_user) -> list:
    """本人待取箱里存着的文字（`pearnly_core.line_ui.outbox`，按先后）。"""
    from pearnly_core.line_ui import outbox

    client = outbox._store()
    rows = client.execute_command("LRANGE", client.make_key(outbox._BOX + line_user), 0, -1) or ()
    return [message.get("text") for raw in rows for message in (json.loads(raw).get("messages") or ())
            if isinstance(message, dict)]


def interrupted_cell(lab, line_user):
    """格 4（只在有道的源码上）：进程被回收、线程死在半路——没回复过的那条告诉本人一次，回复过的不打扰，
    后面排着的由扫描接走、只处理一次。"""
    from pearnly_core.line_lane import lane

    connect(lab.site)
    try:
        past = lane.utcnow() - timedelta(seconds=lane.LEASE_SECONDS + 30)
        frappe.get_doc({"doctype": lane.LANE, "line_user_id": line_user}).insert(ignore_permissions=True,
                                                                                 ignore_if_duplicate=True)
        frappe.db.set_value(lane.LANE, line_user, {"holder": "dead-worker", "lease_until": past})
        ts = time.time() - 40
        names = {}
        for key, status in (("silent", "processing"), ("answered", "processing"), ("waiting", "queued")):
            event = lab.image(line_user, len(names), ts + len(names))
            lane.store(event, line_user, lane.utcnow() - timedelta(seconds=40 - len(names)))
            if status == "processing":
                frappe.db.set_value(lane.EVENT, event["webhookEventId"],
                                    {"status": "processing", "lease_until": past, "attempts": 1})
            names[key] = event["webhookEventId"]
        frappe.db.commit()
        lane._mark_for(names["answered"])()
        lab.lane_runs = 0
        real_enqueue = frappe.enqueue

        def enqueue(method, **kwargs):
            if method != "pearnly_core.line_lane.lane.run":
                return real_enqueue(method, **kwargs)
            lab.lane_runs += 1
            lab.background(lambda: lane.run(kwargs["line_user_id"]), "Guest")

        with patch.object(lane.frappe, "enqueue", enqueue):
            lane.sweep()
            frappe.db.commit()
            lab.settle()
    finally:
        frappe.destroy()
    connect(lab.site)
    try:
        rows = {key: frappe.db.get_value(lane.EVENT, name, ["status", "replied", "attempts"], as_dict=True)
                for key, name in names.items()}
        intakes = frappe.db.count("ERP LINE Intake", {"line_user_id": line_user}) if lab.product == "erp" else None
        held = _held_texts(line_user)
    finally:
        frappe.destroy()
    pushes = [o for o in lab.rec.out if o.get("kind") == "push" and o.get("to") == line_user]
    result = {"rows": rows, "pushes": [m.get("text") for o in pushes for m in o["messages"]], "lane_runs": lab.lane_runs,
              "intakes": intakes, "held": held}
    # 12-18 不推送：没回复过的那条「请稍后重试」（按本人 LINE 的语言）进本人的待取箱（下次有动作时回），只一条；回复过的不打扰
    result["ok"] = (rows["silent"]["status"] == "failed" and not rows["silent"]["replied"]
                    and rows["answered"]["status"] == "failed" and rows["answered"]["replied"]
                    and rows["waiting"]["status"] == "done" and rows["waiting"]["attempts"] == 1
                    and not pushes and len(held) == 1 and (intakes in (None, 1)))
    return result


def question_failures(site, since) -> int:
    """跑格期间新增的「识别完出题撞了、降级直接出卡」错误日志（④ 第二期 L6：两张同时识别完 / 识别完时本人在答题）。"""
    connect(site)
    try:
        return frappe.db.count("Error Log", {"method": "ERP LINE item question failed", "creation": (">=", since)})
    finally:
        frappe.destroy()


def voucher_cancel_cell(lab, line_user):
    """格 5（ERP，④ 第二期 L8）：会话停在「等转账凭证」，凭证图与【取消】同时到；后台取图慢 2 秒。
    修后：会话保持已取消，刚存的凭证删掉、不回话；修前：后台按取图前读到的会话把流程写回来、凭证挂上。"""
    from pearnly_core import line, line_session
    from pearnly_erp_portal.integrations import line_collection

    account = lab.accounts[line_user]
    connect(lab.site)
    try:
        # 这一格走收款：账号要勾「收款」（基准岗位账号不一定有，如回归实验室的采购岗位；没勾时取消与凭证都被拒，测不到）
        from pearnly_erp_portal.access.rules import COLLECTOR_ROLE

        frappe.get_doc("User", account).add_roles(COLLECTOR_ROLE)
        line_session.set_session(line_user, line_collection.STATE, {
            "step": "voucher", "voucher_for": "BB", "turn": "lanelab1", "company": lab.company,
            "methods": [{"prefix": "BB", "amount": "100.00"}]}, ttl_minutes=30)
        files_before = frappe.db.count("File", {"owner": account})
        frappe.db.commit()
    finally:
        frappe.destroy()
    real_enqueue, real_download = frappe.enqueue, line.download_message_content

    def enqueue(method, **kwargs):
        if method != "pearnly_erp_portal.integrations.line_collection.store_voucher":
            return real_enqueue(method, **kwargs)
        for key in ("queue", "enqueue_after_commit"):
            kwargs.pop(key, None)
        lab.background(lambda: line_collection.store_voucher(**kwargs), "Guest")

    def slow(message_id, **kw):
        time.sleep(2)
        return PNG

    ts = time.time()
    photo = lab.image(line_user, 0, ts)
    tap = {"type": "postback", "mode": "active", "timestamp": int(ts * 1000) + 500,
           "webhookEventId": "lanelab-" + secrets.token_hex(8), "replyToken": "rt-" + secrets.token_hex(8),
           "source": {"type": "user", "userId": line_user}, "postback": {"data": "a=col&s=cancel&v=lanelab1"}}
    lab.events_sent[tap["webhookEventId"]] = (line_user, "tap")
    lab.reply_tokens[tap["webhookEventId"]] = tap["replyToken"]
    with patch.object(frappe, "enqueue", enqueue), patch.object(line, "download_message_content", slow):
        lab.deliver([photo])
        time.sleep(0.5)  # 取图正在进行
        lab.deliver([tap])
        lab.settle()
    connect(lab.site)
    try:
        session = line_session.get_session(line_user)
        files_after = frappe.db.count("File", {"owner": account})
    finally:
        frappe.destroy()
    result = {"session": session, "files_added": files_after - files_before,
              "errors": [o.get("error") for o in lab.rec.out if o["kind"].endswith("error")][:2]}
    tokens = lab.tokens_of(line_user)
    result["texts"] = [m.get("text") for o in lab.rec.out if o["kind"] in ("reply", "push")
                       and (o.get("to") == line_user or o.get("token") in tokens)
                       for m in o["messages"] if m.get("type") == "text"][:4]
    result["ok"] = (not (session or {}).get("payload", {}).get("step")) and result["files_added"] == 0 and not result["errors"]
    return result


# 12-16 线上实测：LINE 把事件投到我们要 1.6–1.7 秒。实验栈里事件当场投到，点下时刻按这段往前推，才是线上那样的先后
LINE_DELIVERY_SECONDS = 1.7


def tap_event(lab, line_user, data):
    tap = {"type": "postback", "mode": "active", "timestamp": int((time.time() - LINE_DELIVERY_SECONDS) * 1000),
           "webhookEventId": "lanelab-" + secrets.token_hex(8), "replyToken": "rt-" + secrets.token_hex(8),
           "source": {"type": "user", "userId": line_user}, "postback": {"data": data}}
    lab.events_sent[tap["webhookEventId"]] = (line_user, "tap")
    lab.reply_tokens[tap["webhookEventId"]] = tap["replyToken"]
    return tap


def repeat_cell(lab, line_user, data, gaps, expect):
    """格 6（12-16 连点）：同一个人按 ``gaps``（秒）间隔连点同一个按钮，每下一个 webhook 请求、点下时刻是真实时刻；
    点下时刻按线上 LINE 投递耗时往前推（:data:`LINE_DELIVERY_SECONDS`）。``expect`` 是每一下该不该回话。另看事件行：没回的那几下记 ignored（repeat），回了的 done。"""
    from pearnly_core.line_lane import lane

    taps = []
    for gap in [0] + list(gaps):
        time.sleep(gap)
        tap = tap_event(lab, line_user, data)
        taps.append(tap)
        lab.deliver([tap])
    lab.settle()
    answered = []
    for tap in taps:
        answered.append(any(o.get("kind") == "reply" and o.get("token") == tap["replyToken"] for o in lab.rec.out))
    connect(lab.site)
    try:
        rows = [frappe.db.get_value(lane.EVENT, t["webhookEventId"], ["status", "detail"], as_dict=True) or {}
                for t in taps]
    finally:
        frappe.destroy()
    statuses = [(row.get("status"), row.get("detail") or "") for row in rows]
    wanted = [("done", "") if yes else ("ignored", "repeat") for yes in expect]
    return {"data": data, "gaps": gaps, "answered": answered, "rows": statuses,
            "ok": answered == list(expect) and statuses == wanted}


def _continue_data(message) -> str:
    for item in (message.get("quickReply") or {}).get("items") or ():
        data = (item.get("action") or {}).get("data") or ""
        if "v=more" in data:
            return data
    return ""


def paging_cell(lab, line_user, records=7):
    """格 7（Cowork，12-18 不推送）：一份原件识别出 7 张票（「仅识别」）：第一页用上传那次的令牌回、≤5 条，末条「还有 N 张」+【继续】；
    点【继续】用那次点击的令牌出下一页，直到出完。7 张卡都到、每次回复 ≤5 条、推送 0。"""
    lab.records_per_file = records
    try:
        lab.burst([line_user], 1)
        lab.settle()
    finally:
        lab.records_per_file = 1
    taps = []
    for _page in range(records):  # 最多点这么多下（防死循环）
        mine = [o for o in lab.rec.out if o.get("kind") == "reply" and o.get("token") in lab.tokens_of(line_user)]
        data = _continue_data(mine[-1]["messages"][-1]) if mine and mine[-1]["messages"] else ""
        if not data:
            break
        tap = tap_event(lab, line_user, data)
        taps.append(data)
        lab.deliver([tap])
        lab.settle()
    outs = [o for o in lab.rec.out if o.get("kind") in ("reply", "push")
            and (o.get("to") == line_user or o.get("token") in lab.tokens_of(line_user))]
    cards = sum(m.get("type") == "flex" for o in outs for m in o["messages"])
    pushes = sum(o["kind"] == "push" for o in outs)
    sizes = [len(o["messages"]) for o in outs]
    return {"cards": cards, "pushes": pushes, "sizes": sizes, "taps": taps,
            "ok": cards == records and pushes == 0 and bool(taps) and max(sizes or [0]) <= 5}


def main(argv):
    results = run(argv)
    print("RESULT " + json.dumps(results, ensure_ascii=False, default=str))
    return 0 if all(v.get("ok") for v in results.values()) else 1


def run(argv) -> dict:
    product, site, user = argv[0], argv[1], argv[2]
    company = argv[3] if len(argv) > 3 and not argv[3].startswith("--") else ""
    count = int(argv[argv.index("--images") + 1]) if "--images" in argv else 10
    lab = Lab(product, site, user, company)
    results = {}
    with ExitStack() as stack:
        lab.patches(stack)
        users = ["Ulanelab" + secrets.token_hex(12) for _ in range(6)]
        try:
            for line_user in users:
                lab.prepare(line_user)
            # 格 1：同一个人同时发 count 张，途中点第一张卡上的「取消」
            started_at = frappe_now(site)
            before = connections(site)
            tap = burst_with_tap(lab, users[0], count) if product == "erp" else None
            if tap is None:
                lab.burst([users[0]], count)
            lab.settle()
            one = lab.outcome(users[0], count)
            # 道的排空线程、模拟请求、识别线程都自建自关连接：跑完没有多出不还的
            one["connections"] = {"before": before, "after": connections(site)}
            one["ok"] = one["ok"] and one["connections"]["after"]["left"] <= one["connections"]["before"]["left"]
            if tap is not None:
                answered = [m.get("text") for o in lab.rec.out if o.get("kind") == "reply"
                            and o.get("token") == tap["tap_token"] for m in o["messages"]]
                one["tap"] = {"data": tap["tap_data"], "answer": answered}
                one["ok"] = one["ok"] and bool(tap["tap_data"]) and bool(answered)
            if product == "erp":
                one["question_failures"] = question_failures(site, started_at)
                one["ok"] = one["ok"] and one["question_failures"] == 0
            results["same_user_burst"] = one
            # 格 2：重投同一事件（LINE 补发）：不多一条收单、不多扣一次
            first = next(e for e, (u, m) in lab.events_sent.items() if u == users[0] and m != "tap")
            replay = {"type": "message", "webhookEventId": first, "timestamp": int(time.time() * 1000),
                      "replyToken": "rt-replay", "source": {"type": "user", "userId": users[0]},
                      "message": {"type": "image", "id": lab.events_sent[first][1]},
                      "deliveryContext": {"isRedelivery": True}}
            lab.deliver([replay])
            lab.settle()
            again = lab.outcome(users[0], count)
            results["redelivery"] = {"intakes": again["intakes"], "billing": again["billing"],
                                     "ok": again["intakes"] == count and again["billing"] == count}
            # 格 3：两个不同的人同时连发，互不阻塞
            started = time.time()
            lab.burst(users[1:3], count)
            lab.settle()
            two = {u[-6:]: lab.outcome(u, count) for u in users[1:3]}
            results["two_users"] = {"seconds": round(time.time() - started, 1), "each": two,
                                    "ok": all(r["ok"] for r in two.values())}
            if product == "erp":
                results["voucher_vs_cancel"] = voucher_cancel_cell(lab, users[4])
            else:
                # 格 7（12-18）：一份原件识别出 7 张，翻页出完、不推送
                results["paging"] = paging_cell(lab, users[5])
            # 格 6（12-16）：连点同一个按钮——2.1 / 2.2 秒内三下只回第一下，隔 20 秒再点照常回；取消 0.8 秒双击只回一次
            menu = "a=col&s=start" if product == "erp" else "a=work"
            results["repeat_taps"] = repeat_cell(lab, users[4], menu, [2.1, 2.2, 20], [True, False, False, True])
            cancel = "a=col&s=cancel&v=lanelab" if product == "erp" else "a=cowork&s=cancel"
            results["double_cancel"] = repeat_cell(lab, users[4], cancel, [0.8], [True, False])
            # 格 4：线程中断后扫描接走（修前的源码没有道，不跑）
            connect(site)
            try:
                has_lane = bool(frappe.db.table_exists("Pearnly LINE Lane"))
            finally:
                frappe.destroy()
            if has_lane:
                results["interrupted"] = interrupted_cell(lab, users[3])
        except Exception:
            results["crash"] = {"ok": False, "error": traceback.format_exc()[-1500:]}
        finally:
            lab.cleanup(users)
    return results


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
