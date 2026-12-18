"""DMS text/menu -> real queue guard -> real consumer regression; pinned Frappe.

Run with the candidate Apps installed/mounted in the pinned Frappe runtime:
    env/bin/python /workspace/scripts/test-dms-intake-queue.py

No Site is connected. Database documents, Redis, RQ delivery, DMS service IO and
HTTP are in-memory substitutes. Routing, session/nonce logic, identity checks,
out.enqueue/run_guarded, get_attr resolution, dedup/write/retry workflows, cards
and reply/push accounting execute unchanged. Unexpected SQL or HTTP fails closed.
No real LINE messages, OCR, DMS writes or filesystem writes; nonzero on failure.
This is not a database-concurrency test or external-business acceptance.
"""
from collections import Counter
from contextlib import ExitStack
import copy
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode

import frappe

import dms_wait_fixture
import requests


USER = "queue-regression@example.invalid"
LINE_USER = "U-offline-intake-queue"
PHONE = "000000000"
# A complete card: a new customer needs its title as much as its address (DMS refuses either missing).
CARD = {"people_id": "0000000000000", "name": "Offline Fixture", "prefix_name": "นาย", "address": {}}
GEO = {"province_id": "2", "district_id": "51", "subdistrict_id": "155", "zipcode_id": "116"}
SUCCESS = {"ok": True, "scenario": "none", "geo": {"selected": GEO}, "prefixes": [["17", "นาย"]]}
UNREACHABLE = {"ok": False, "error_code": "ERR_DMS_UNREACHABLE"}
# A same-name DMS record left without ID, code, title or address (ris, 2026-10-29).
LEGACY = {"name": "Offline Fixture", "people_id": "", "cuscode": "", "prefix_id": "", "house_no": "",
          "province_id": "", "district_id": "", "subdistrict_id": "", "zipcode_id": ""}
HOLDER = {"customer_id": "legacy-customer", "cuscode": "", "name": "Offline Fixture", "people_id": "",
          "baseline": LEGACY}


class MemoryDocument(frappe._dict):
    def save(self, **kwargs):
        self.name = self.get("name") or self.get("line_user_id") or f"doc-{len(self._db.rows)}"
        self._db.rows[self.doctype, self.name] = copy.deepcopy(
            {key: value for key, value in self.items() if key not in {"_db", "flags"}}
        )
        return self

    insert = save


class MemoryDatabase:
    """Native document IO boundary, not a replacement for session/identity rules."""
    def __init__(self):
        self.rows = {
            ("User", USER): {"name": USER, "enabled": 1},
            ("DMS Operator", "operator"): {"name": "operator", "user": USER, "status": "active"},
            ("Pearnly LINE Binding", "binding"): {
                "name": "binding", "line_user_id": LINE_USER, "user": USER,
                "status": "active", "modified": "revision-1",
            },
        }

    def matching(self, doctype, filters):
        if isinstance(filters, str):
            filters = {"name": filters}
        return [row for (kind, _), row in self.rows.items() if kind == doctype
                and all(row.get(key) == value for key, value in filters.items())]

    def get_value(self, doctype, filters, fields="name", as_dict=False):
        rows = self.matching(doctype, filters)
        if not rows:
            return None
        row = rows[0]
        if isinstance(fields, str):
            return row.get(fields)
        result = {key: row.get(key) for key in fields}
        return frappe._dict(result) if as_dict else tuple(result.values())

    def exists(self, doctype, filters):
        return bool(self.matching(doctype, filters))

    # The session root's two locked reads (11-28: the version column rides along for the stale-read check)
    LOCKED_READS = (
        "select state, payload, expires_at, modified from `tabPearnly LINE Session` where line_user_id=%s for update",
        "select name, state, payload, expires_at, modified, creation from `tabPearnly LINE Session` "
        "where line_user_id=%s for update",
    )

    def sql(self, query, values, as_dict=False):
        if query not in self.LOCKED_READS:
            raise AssertionError(f"Unexpected SQL: {query}")
        return [frappe._dict(copy.deepcopy(row)) for row in
                self.matching("Pearnly LINE Session", {"line_user_id": values[0]})]

    def set_value(self, doctype, name, values, value=None):
        values = values if isinstance(values, dict) else {values: value}
        self.rows[doctype, name].update(copy.deepcopy(values))

    def delete(self, doctype, filters):
        for row in self.matching(doctype, filters):
            del self.rows[doctype, row["name"]]

    def get_doc(self, doctype, name=None):
        data = copy.deepcopy(doctype if isinstance(doctype, dict) else self.rows[doctype, name])
        return MemoryDocument(**data, flags=frappe._dict(), _db=self)

    def commit(self):
        pass


class IntakeQueue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Frappe translation DB/cache is IO. Product Thai CSV/card rendering stays real.
        translate = patch.object(frappe, "_", lambda text, *args, **kwargs: text)
        translate.start()
        cls.addClassCleanup(translate.stop)
        from pearnly_core import line, line_session
        from pearnly_dms.line import handlers, out, cards
        from pearnly_dms.intake import flow
        cls.line, cls.store, cls.handlers, cls.out, cls.cards, cls.flow = (
            line, line_session, handlers, out, cards, flow)
        cls.real_lookup = staticmethod(flow.dms_intake.recognize_lookup)

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.db, self.jobs, self.http, self.counts = MemoryDatabase(), [], [], Counter()
        self.reply_status = 200
        frappe.local.site = "offline-queue.test"
        frappe.local.lang = "th"
        frappe.local.flags = frappe._dict(in_uninstall=False, in_install=False)
        frappe.local.conf = frappe._dict(
            host_name="https://offline.invalid", pearnly_line_channel_access_token="unused-offline")

        def replace(owner, name, *args, **kwargs):
            return self.stack.enter_context(patch.object(owner, name, *args, **kwargs))

        replace(frappe, "db", new=self.db)
        replace(frappe, "get_doc", side_effect=lambda *a, **kw: self.db.get_doc(*a, **kw))
        replace(frappe, "new_doc", side_effect=lambda kind: self.db.get_doc({"doctype": kind}))
        replace(frappe, "get_installed_apps", return_value=["frappe", "pearnly_core", "pearnly_dms"])
        replace(frappe.utils, "now", return_value="2026-09-24 10:00:00")
        # Session expiry comparisons use the same deterministic clock as writes.
        datetime_reader = frappe.utils.get_datetime
        replace(frappe.utils, "get_datetime", side_effect=lambda value=None:
                datetime_reader(value or "2026-09-24 10:00:00"))
        replace(frappe, "log_error")
        cache = Mock()
        cache.make_key.side_effect = lambda key: key
        cache.hincrby.side_effect = lambda key, field, value: self.counts.update({field.partition("|")[2]: value})
        replace(frappe, "cache", return_value=cache)
        # 同一个人的串行块（`line_session.serialized`，Redis 锁）：离线单线程，锁总能拿到
        lock = Mock()
        lock.acquire.return_value = True
        replace(self.store.pearnly_state, "store", return_value=Mock(make_key=lambda key: key, lock=Mock(return_value=lock)))
        dms_wait_fixture.install(self.stack.enter_context)  # LINE 等结果的在等 / 存档放内存（11-23 共用件）
        replace(frappe, "enqueue", side_effect=lambda method, **kwargs: self.jobs.append((method, copy.deepcopy(kwargs))))
        replace(requests.sessions.Session, "request", side_effect=AssertionError("Unexpected external HTTP"))
        replace(requests, "post", side_effect=self.http_post)
        # 待取箱（12-18 不推送：没有令牌的回话存着，本人下次有动作时回）：放内存
        self.held = []
        replace(self.line, "_hold", side_effect=lambda to, messages: self.counts.update({"push_held": 1})
                or self.held.append((to, copy.deepcopy(list(messages)))) or True)
        self.lookup = replace(self.flow.dms_intake, "recognize_lookup", return_value=copy.deepcopy(SUCCESS))
        self.push_fields = replace(self.flow.dms_intake, "push_idcard_fields", return_value={
            "success": True, "customer_id": "offline-customer", "mode": "create"})
        replace(self.flow._id_ocr, "recent_dms_customer_ids_by_tail", return_value=[])
        replace(self.flow._id_ocr, "resolve_dms_endpoint", return_value={"name": "offline-endpoint"})

    def http_post(self, url, *, json, **kwargs):
        allowed = {"https://api.line.me/v2/bot/message/reply", "https://api.line.me/v2/bot/message/push",
                   "https://api.line.me/v2/bot/chat/loading/start"}
        if url not in allowed:
            raise AssertionError(f"Unexpected external URL: {url}")
        self.http.append((url, copy.deepcopy(json)))
        status = self.reply_status if url.endswith("/reply") else 200
        return Mock(status_code=status, text="offline transport fixture", headers={})

    def fixture(self, state="collecting", *, phone=False, mode="customer"):
        payload = {"id_card": CARD, "id_card_mid": "offline-image", "endpoint_id": "offline-endpoint",
                   "mode": mode}
        if phone:
            payload["phone"] = PHONE
        self.store.set_session(LINE_USER, state, payload)

    def event(self, *, text=None, action=None, token="reply-initial", **values):
        event = {"source": {"userId": LINE_USER}, "replyToken": token}
        if action is None:
            event.update(type="message", message={"type": "text", "text": text})
        else:
            event.update(type="postback", postback={"data": urlencode({"action": action, **values})})
        self.assertTrue(self.handlers.handle(event))

    def worker(self):
        self.assertEqual(len(self.jobs), 1)
        method, kwargs = self.jobs.pop(0)
        self.assertEqual(method, "pearnly_dms.line.out.run_guarded")
        self.assertEqual(kwargs["queue"], "long")
        self.assertEqual(kwargs["arguments"]["binding"]["binding_revision"], "revision-1")
        # Both dotted paths are resolved by native Frappe; no lambda consumer.
        return frappe.get_attr(method)(target=kwargs["target"], arguments=kwargs["arguments"])

    def messages(self):
        return [(url.rsplit("/", 1)[-1], body) for url, body in self.http if "/message/" in url]

    def assert_review(self, token, mode="customer"):
        sess = self.store.get_session(LINE_USER)
        self.assertEqual(sess["state"], "reviewing")
        self.assertEqual(sess["payload"]["mode"], mode)
        self.assertEqual(sess["payload"]["phone"], PHONE)
        self.assertTrue(sess["payload"]["nonce"])
        kind, body = self.messages()[-1]
        self.assertEqual((kind, body["replyToken"]), ("reply", token))
        self.assertEqual(body["messages"][0]["type"], "flex")

    def test_phone_entry_reaches_real_guard_consumer_and_free_reply(self):
        self.fixture()
        self.event(text=PHONE)
        self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
        self.assert_review("reply-initial")
        self.lookup.assert_called_once()
        self.assertEqual(self.lookup.call_args.kwargs["attempt"], 1)
        self.assertEqual(self.counts, {"reply_ok": 1})

    def test_duplicate_delivery_does_not_repeat_lookup_or_result(self):
        self.fixture()
        self.event(text=PHONE)
        self.flow.run_dedup({"user_id": USER, "binding_revision": "revision-1"},
                            LINE_USER, CARD, PHONE, "offline-endpoint", reply_token="duplicate")
        self.assertFalse(self.jobs)
        self.lookup.assert_called_once()
        self.assertEqual(len(self.messages()), 1)

    def test_menu_text_and_postback_with_complete_material_run_consumer(self):
        for choice, mode in (("1", "customer"), ("2", "booking")):
            for entry in ("text", "postback"):
                with self.subTest(choice=choice, entry=entry):
                    self.fixture("menu", phone=True)
                    token = f"reply-menu-{choice}-{entry}"
                    if entry == "text":
                        self.event(text=choice, token=token)
                    else:
                        action = self.cards.ACT_MENU_CUSTOMER if choice == "1" else self.cards.ACT_MENU_BOOKING
                        self.event(action=action, token=token)
                    self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
                    self.assert_review(token, mode)
        self.assertEqual(self.lookup.call_count, 4)
        self.assertEqual(self.counts, {"reply_ok": 4})

    def test_rejected_reply_is_held_for_view_result_and_not_pushed(self):
        # 等结果的动作全程只回复（用户 11-22，同 ERP / Cowork 共用件）：被拒时结果存着等【查看结果】，不推送
        self.fixture()
        self.reply_status = 400
        self.event(text=PHONE)
        self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
        self.assertEqual([kind for kind, _ in self.messages()], ["reply"])
        self.assertEqual(self.counts, {"reply_rejected": 1})

    def test_missing_reply_token_waits_in_the_outbox_instead_of_pushing(self):
        # 12-18 用户「按不产生额度做」：没有令牌不推送，进本人的待取箱，下次有动作时用那次的令牌回
        self.fixture()
        self.event(text=PHONE, token="")
        self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
        self.assertEqual(self.messages(), [])
        self.assertEqual([to for to, _ in self.held], [LINE_USER])
        self.assertEqual(self.counts, {"push_held": 1})

    def test_retry_button_runs_cached_dedup_with_new_token_and_attempt(self):
        self.fixture()
        self.lookup.side_effect = [UNREACHABLE, SUCCESS]
        self.event(text=PHONE)
        self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
        self.assertEqual(self.store.get_session(LINE_USER)["payload"]["dms_retry"]["attempt"], 1)
        self.assertIn("quickReply", self.messages()[-1][1]["messages"][0])
        self.event(action=self.cards.ACT_RETRY, token="reply-retry")
        self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
        self.assert_review("reply-retry")
        self.assertEqual([call.kwargs["attempt"] for call in self.lookup.call_args_list], [1, 2])
        self.assertEqual(self.counts, {"reply_ok": 2})

    def test_three_failed_attempts_stop_retry_and_fourth_click_does_not_enqueue(self):
        self.fixture()
        self.lookup.return_value = UNREACHABLE
        self.event(text=PHONE)
        self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
        for attempt in (2, 3):
            self.event(action=self.cards.ACT_RETRY, token=f"reply-retry-{attempt}")
            self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
        self.assertNotIn("dms_retry", self.store.get_session(LINE_USER)["payload"])
        self.assertNotIn("quickReply", self.messages()[-1][1]["messages"][0])
        self.assertEqual(self.messages()[-1][1]["replyToken"], "reply-retry-3")
        self.event(action=self.cards.ACT_RETRY, token="reply-stale-retry")
        self.assertFalse(self.jobs)
        self.assertEqual([call.kwargs["attempt"] for call in self.lookup.call_args_list], [1, 2, 3])

    def test_nonretryable_lookup_failure_uses_original_reply_without_retry_button(self):
        self.fixture()
        self.lookup.return_value = {"ok": False, "error_code": "ERR_DMS_ADMIN_AUTH"}
        self.event(text=PHONE)
        self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
        self.assertNotIn("dms_retry", self.store.get_session(LINE_USER)["payload"])
        self.assertNotIn("quickReply", self.messages()[-1][1]["messages"][0])
        self.assertEqual(self.messages()[-1][1]["replyToken"], "reply-initial")

    def test_revoked_or_rebound_identity_cancels_already_queued_work(self):
        for mutation in ("unbind", "rebind", "disable-user", "disable-operator"):
            with self.subTest(mutation=mutation):
                self.db = MemoryDatabase()
                frappe.db = self.db
                self.fixture(phone=True)
                # A persisted pre-upgrade job must still reject a revoked binding.
                self.jobs.append(("pearnly_dms.line.out.run_guarded", {
                    "queue": "long", "target": "pearnly_dms.intake.flow.run_dedup",
                    "arguments": {"binding": {"user_id": USER, "binding_revision": "revision-1"},
                        "line_user_id": LINE_USER, "id_card": CARD, "phone": PHONE,
                        "endpoint_id": "offline-endpoint", "reply_token": "old-job"}}))
                if mutation == "unbind":
                    self.db.rows["Pearnly LINE Binding", "binding"]["status"] = "unbound"
                elif mutation == "rebind":
                    self.db.rows["Pearnly LINE Binding", "binding"]["modified"] = "revision-2"
                elif mutation == "disable-user":
                    self.db.rows["User", USER]["enabled"] = 0
                else:
                    self.db.rows["DMS Operator", "operator"]["status"] = "disabled"
                self.assertEqual(self.worker(), {"cancelled": "binding_changed"})
        self.lookup.assert_not_called()
        self.assertFalse(self.messages())

    def test_binding_revoked_during_lookup_cannot_publish_stale_result(self):
        self.fixture()
        def revoke(*args, **kwargs):
            self.db.rows["Pearnly LINE Binding", "binding"]["status"] = "unbound"
            return SUCCESS
        self.lookup.side_effect = revoke
        self.event(text=PHONE)
        self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
        self.assertEqual(self.store.get_session(LINE_USER)["state"], "collecting")
        self.assertFalse(self.messages())

    def test_session_changed_during_lookup_cannot_publish_stale_result(self):
        self.fixture()
        def choose_another_flow(*args, **kwargs):
            self.store.set_session(LINE_USER, "menu", {})
            return SUCCESS
        self.lookup.side_effect = choose_another_flow
        self.event(text=PHONE)
        self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
        self.assertEqual(self.store.get_session(LINE_USER), {"state": "menu", "payload": {}})
        self.assertFalse(self.messages())

    def review_for_write(self, kind):
        self.fixture()
        self.event(text=PHONE)
        self.assertFalse(self.jobs)  # Cache-only reads run synchronously.
        payload = self.store.get_session(LINE_USER)["payload"]
        if kind == "update":
            payload.update(customer_id="offline-customer", field_diffs=[
                {"field": "phone", "old": "0000000000", "new": PHONE}])
            self.store.set_session(LINE_USER, "reviewing", payload)
        self.event(action=self.cards.ACT_CREATE if kind == "create" else self.cards.ACT_UPDATE,
                   nonce=payload["nonce"], token="reply-confirm")
        self.assertEqual(self.jobs[0][1]["target"], f"pearnly_dms.intake.flow.write_{kind}")
        return payload["nonce"]

    def test_incomplete_address_keeps_nonce_and_real_edit_link_without_write(self):
        actions = (self.cards.ACT_CREATE, self.cards.ACT_UPDATE)
        for field in GEO:
            for action in actions:
                with self.subTest(field=field, action=action):
                    self.jobs.clear()
                    payload = {"nonce": "needs-address", "draft": {**GEO, field: ""},
                               "scenario": "exact_diff"}
                    self.store.set_session(LINE_USER, "reviewing", payload)
                    before = self.store.get_session(LINE_USER)
                    self.event(action=action, nonce="needs-address", token="reply-needs-address")
                    self.assertFalse(self.jobs)
                    self.push_fields.assert_not_called()
                    self.assertEqual(self.store.get_session(LINE_USER), before)
                    kind, body = self.messages()[-1]
                    self.assertEqual((kind, body["replyToken"]), ("reply", "reply-needs-address"))
                    card = body["messages"][0]
                    # 文案 + LINE 原生快捷按钮，不出卡片（用户 2026-10-06）。
                    self.assertEqual(card["type"], "text")
                    button = card["quickReply"]["items"][0]["action"]
                    self.assertEqual(button["type"], "uri")
                    self.assertIn("needs-address", button["uri"])
                    self.assertIn("editor=customer", button["uri"])
                    # 话术**必须说清是"地址没选全"**：2026-09-25 实测里那条
                    # "所选项目已不在主档"让操作员以为 DMS 把数据删了。
                    self.assertIn(
                        self.flow.dms_intake.friendly("ERR_DMS_ADDRESS_INCOMPLETE", lang="th"),
                        str(card))
                    self.assertNotIn(
                        self.flow.dms_intake.friendly("ERR_DMS_MASTER_UNMATCHED", lang="th"),
                        str(card))

    def review_similar(self, prefixes=(("17", "นาย"),)):
        """The card after the phone: one same-name legacy candidate (the LINE similar-customer step)."""
        self.fixture()
        self.lookup.return_value = {**copy.deepcopy(SUCCESS), "scenario": "similar",
                                    "prefixes": [list(row) for row in prefixes],
                                    "candidates": [copy.deepcopy(HOLDER)]}
        self.event(text=PHONE)
        return self.store.get_session(LINE_USER)["payload"]

    def quick_actions(self, message):
        return [item["action"] for item in message["quickReply"]["items"]]

    def claim_card(self, payload, token="reply-pick"):
        """Tap candidate 1: the lookup compares the ID card with that record (``claim``), nothing is written."""
        self.lookup.return_value = {
            **copy.deepcopy(SUCCESS), "scenario": "exact", "prefixes": self.lookup.return_value["prefixes"],
            "match": {"found": True, "customer_id": "legacy-customer", "current_fields": copy.deepcopy(LEGACY)},
            "field_diffs": [{"field": "people_id", "old": "", "new": CARD["people_id"]}]
            + [{"field": key, "old": "", "new": value} for key, value in GEO.items()]}
        self.event(action=self.cards.ACT_PICK, nonce=payload["nonce"], cid="legacy-customer", token=token)
        self.assertFalse(self.jobs)
        self.push_fields.assert_not_called()
        self.assertEqual(self.lookup.call_args.kwargs["claim"],
                         {"customer_id": "legacy-customer", "fields": LEGACY})
        return self.store.get_session(LINE_USER)

    def test_picking_a_legacy_record_shows_its_master_card_and_only_update_writes(self):
        payload = self.review_similar()
        sess = self.claim_card(payload)
        review = sess["payload"]
        # 2026-10-29: tapping a candidate wrote DMS at once; the master card comes first now.
        self.assertEqual((sess["state"], review["scenario"], review["customer_id"], review["customer_baseline"]),
                         ("reviewing", "exact_diff", "legacy-customer", LEGACY))
        self.assertNotEqual(review["nonce"], payload["nonce"])
        self.assertEqual([d["field"] for d in review["field_diffs"]],
                         ["people_id", *GEO, "prefix_id"])  # what the update will write, title included
        kind, body = self.messages()[-1]
        self.assertEqual((kind, body["replyToken"], body["messages"][0]["type"]), ("reply", "reply-pick", "flex"))
        self.push_fields.return_value = {"success": True, "customer_id": "legacy-customer", "mode": "overwrite"}
        self.event(action=self.cards.ACT_UPDATE, nonce=review["nonce"], token="reply-update")
        self.assertEqual(self.jobs[0][1]["target"], "pearnly_dms.intake.flow.write_update")
        self.worker()
        kwargs = self.push_fields.call_args.kwargs
        self.assertEqual((kwargs["mode"], kwargs["customer_id"], kwargs["baseline"]),
                         ("overwrite", "legacy-customer", LEGACY))
        # Before 2026-10-29 only ID number + name were sent and DMS's form check refused the claim.
        self.assertEqual(kwargs["fields"], {"people_id": CARD["people_id"], "name": CARD["name"],
                                            "prefix_id": "17", **GEO})

    def test_choosing_new_customer_shows_the_new_customer_card_and_only_save_writes(self):
        payload = self.review_similar()
        message = self.messages()[-1][1]["messages"][0]
        new = self.quick_actions(message)[-1]
        self.assertEqual(parse_qs(new["data"]), {"action": [self.cards.ACT_CHOOSE_NEW], "nonce": [payload["nonce"]]})
        self.event(action=self.cards.ACT_CHOOSE_NEW, nonce=payload["nonce"], token="reply-new")
        self.assertFalse(self.jobs)
        self.push_fields.assert_not_called()
        sess = self.store.get_session(LINE_USER)
        self.assertEqual((sess["state"], sess["payload"]["scenario"]), ("reviewing", "none"))
        self.assertNotIn("candidates", sess["payload"])
        self.assertEqual(sess["payload"]["draft"], payload["draft"])
        kind, body = self.messages()[-1]
        self.assertEqual((kind, body["replyToken"], body["messages"][0]["type"]), ("reply", "reply-new", "flex"))
        self.event(action=self.cards.ACT_CHOOSE_NEW, nonce=payload["nonce"], token="reply-stale")  # old card
        self.assertEqual(self.messages()[-1][1]["messages"], [{"type": "text", "text": self.cards.TXT_EXPIRED}])
        self.event(action=self.cards.ACT_CREATE, nonce=sess["payload"]["nonce"], token="reply-save")
        self.assertEqual(self.jobs[0][1]["target"], "pearnly_dms.intake.flow.write_create")

    def test_claim_that_cannot_be_filled_opens_the_edit_page_without_writing(self):
        payload = self.review_similar(prefixes=())  # the card's title is not on the DMS masters
        review = self.claim_card(payload)["payload"]
        before = self.store.get_session(LINE_USER)
        self.event(action=self.cards.ACT_UPDATE, nonce=review["nonce"], token="reply-update")
        self.assertFalse(self.jobs)
        self.push_fields.assert_not_called()
        self.assertEqual(self.store.get_session(LINE_USER), before)  # nonce kept for the edit page
        kind, body = self.messages()[-1]
        self.assertEqual((kind, body["replyToken"]), ("reply", "reply-update"))
        message = body["messages"][0]
        self.assertEqual(message["text"], self.flow.dms_intake.friendly("ERR_DMS_PREFIX_MISSING", lang="th"))
        [button] = self.quick_actions(message)
        self.assertEqual(button["type"], "uri")
        self.assertIn(review["nonce"], button["uri"])
        self.assertIn("editor=customer", button["uri"])

    def test_name_refused_by_dms_lists_the_same_name_holders_and_claiming_one_writes(self):
        self.push_fields.return_value = {"success": False, "error_code": "ERR_DMS_CUSTOMER_NAME_TAKEN",
                                         "response_body": {"submitted": False, "rejected": True,
                                                           "name_taken": {"candidates": [HOLDER]}}}
        self.review_for_write("create")
        self.worker()
        sess = self.store.get_session(LINE_USER)
        self.assertEqual((sess["state"], sess["payload"]["scenario"], sess["payload"]["candidates"]),
                         ("reviewing", "similar", [HOLDER]))
        nonce = sess["payload"]["nonce"]
        self.assertTrue(nonce)
        kind, body = self.messages()[-1]
        self.assertEqual((kind, body["replyToken"]), ("reply", "reply-confirm"))
        message = body["messages"][0]
        notice = self.flow.dms_intake.friendly("ERR_DMS_CUSTOMER_NAME_TAKEN", lang="th")
        self.assertEqual(message["text"].splitlines(), [notice, "1. — · Offline Fixture"])
        pick, edit = self.quick_actions(message)
        self.assertEqual(parse_qs(pick["data"]), {"action": [self.cards.ACT_PICK], "nonce": [nonce],
                                                  "cid": ["legacy-customer"]})
        self.assertEqual(edit["type"], "uri")  # a different person of the same name: rename it there
        self.assertNotIn(self.flow.dms_intake.friendly("ERR_DMS_CUSTOMER_SAVE", lang="th"), str(body))
        # Candidate 1 goes through the same master card as the similar-customer list.
        self.push_fields.reset_mock()
        review = self.claim_card(sess["payload"])["payload"]
        self.push_fields.return_value = {"success": True, "customer_id": "legacy-customer", "mode": "overwrite"}
        self.event(action=self.cards.ACT_UPDATE, nonce=review["nonce"], token="reply-update")
        self.worker()
        kwargs = self.push_fields.call_args.kwargs
        self.assertEqual((kwargs["customer_id"], kwargs["fields"]["prefix_id"]), ("legacy-customer", "17"))

    def test_name_refusal_without_readable_holders_still_says_so(self):
        self.push_fields.return_value = {"success": False, "error_code": "ERR_DMS_CUSTOMER_NAME_TAKEN",
                                         "response_body": {"name_taken": {"candidates": []}}}
        self.review_for_write("create")
        self.worker()
        message = self.messages()[-1][1]["messages"][0]
        self.assertEqual(message["text"], self.flow.dms_intake.friendly("ERR_DMS_CUSTOMER_NAME_TAKEN", lang="th"))
        self.assertEqual([action["type"] for action in self.quick_actions(message)], ["uri"])

    def test_write_stopped_for_a_missing_title_returns_to_the_edit_page(self):
        for code in ("ERR_DMS_PREFIX_MISSING", "ERR_DMS_ADDRESS_INCOMPLETE"):
            with self.subTest(code=code):
                self.push_fields.reset_mock()
                self.push_fields.return_value = {"success": False, "error_code": code,
                                                 "response_body": {"raw_error": "requires an explicit selection"}}
                self.review_for_write("update")  # no baseline on the card: the form check stops it instead
                self.worker()
                sess = self.store.get_session(LINE_USER)
                self.assertEqual(sess["state"], "reviewing")
                message = self.messages()[-1][1]["messages"][0]
                self.assertEqual(message["text"], self.flow.dms_intake.friendly(code, lang="th"))
                [button] = self.quick_actions(message)
                self.assertIn(sess["payload"]["nonce"], button["uri"])
                self.assertNotIn(self.flow.dms_intake.friendly("ERR_DMS_MASTER_UNMATCHED", lang="th"), str(message))

    def test_incomplete_address_stale_nonce_is_rejected_without_edit_ticket(self):
        self.store.set_session(LINE_USER, "reviewing", {"nonce": "current", "draft": {}})
        self.event(action=self.cards.ACT_CREATE, nonce="stale")
        self.assertFalse(self.jobs)
        self.assertEqual(self.messages()[-1][1]["messages"], [{"type": "text", "text": self.cards.TXT_EXPIRED}])
        self.assertEqual(self.store.get_session(LINE_USER)["payload"]["nonce"], "current")

    def test_phone_only_update_still_requires_unmatched_ocr_address_review(self):
        for action in (self.cards.ACT_UPDATE,):
            with self.subTest(action=action):
                payload = {"nonce": "phone-only", "customer_id": "offline-customer",
                    "scenario": "exact_diff",
                    "draft": {**GEO, "phone": PHONE, "subdistrict_id": "", "zipcode_id": ""},
                    "field_diffs": [{"field": "phone", "old": "0000000000", "new": PHONE}],
                    "id_card": {"address": {"subdistrict": "ปากน้ำ", "zipcode": "10270"}}}
                self.store.set_session(LINE_USER, "reviewing", payload)
                before = self.store.get_session(LINE_USER)
                self.event(action=action, nonce="phone-only", token="reply-phone-only")
                self.assertFalse(self.jobs)
                self.push_fields.assert_not_called()
                self.assertEqual(self.store.get_session(LINE_USER), before)
                kind, body = self.messages()[-1]
                self.assertEqual((kind, body["replyToken"]), ("reply", "reply-phone-only"))
                self.assertEqual(body["messages"][0]["type"], "text")
                button = body["messages"][0]["quickReply"]["items"][0]["action"]
                self.assertEqual(button["type"], "uri")
                self.assertIn("phone-only", button["uri"])

    def test_missing_catalog_name_reaches_review_and_edit_through_real_lookup(self):
        from pearnly_dms.snapshots import store as snapshots
        geo = {"provinces": {"": [["2", "สมุทรปราการ"]]},
               "districts": {"2": [["51", "เมืองสมุทรปราการ"]]},
               "subdistricts": {"51": [["158", "ท้ายบ้าน"], ["155", "เทศบาลนครสมุทรปราการ"]]},
               "zipcodes": {"158": [], "155": []}}
        cached_groups = {"geo": geo, "customers": {"prefixes": [["17", "นาย"]], "customers": {}}}
        cache_reads = []
        def cached(endpoint, dataset, **kwargs):
            self.assertIn(dataset, cached_groups, "Intake must only use customers and address data")
            cache_reads.append(dataset)
            return {"data": copy.deepcopy(cached_groups[dataset]), "as_of": 100,
                    "completed_at": 110, "generation": "local-" + dataset, "stale": False}
        self.fixture()
        sess = self.store.get_session(LINE_USER)
        source = {"province": "สมุทรปราการ", "district": "เมืองสมุทรปราการ",
                  "subdistrict": "ปากน้ำ", "zipcode": "10270", "house_no": "45"}
        sess["payload"]["id_card"]["address"] = source
        self.store.set_session(LINE_USER, "collecting", sess["payload"])
        self.lookup.side_effect = self.real_lookup
        with patch.object(snapshots, "read", side_effect=cached), \
             patch.object(self.flow.dms_intake, "run_logged_in", side_effect=AssertionError("cache read logged in")):
            self.event(text=PHONE)
            self.assertFalse(self.jobs)
        self.assertEqual(set(cache_reads), {"customers", "geo"})
        current = self.store.get_session(LINE_USER)
        self.assertEqual(current["state"], "reviewing")
        payload = current["payload"]
        self.assertEqual(payload["id_card"]["address"], source)
        self.assertEqual(payload["draft"]["district_id"], "51")
        self.assertEqual(payload["draft"]["subdistrict_id"], "")
        self.assertEqual(payload["draft"]["zipcode_id"], "")
        self.assertNotIn("ท้ายบ้าน", payload["summary"]["address"])
        self.assertNotIn("10280", payload["summary"]["address"])
        self.event(action=self.cards.ACT_CREATE, nonce=payload["nonce"])
        self.assertFalse(self.jobs)
        self.assertEqual(self.store.get_session(LINE_USER), current)

    def test_customer_editor_can_complete_missing_address_then_rotate_nonce(self):
        from pearnly_dms.editor import customer_edit
        from pearnly_dms.editor import booking_edit

        complete = {**GEO, "prefix_id": "17", "people_id": "1000000888697", "name": "Offline Fixture",
                    "phone": PHONE, "birthday_be": "01/01/2530", "house_no": "45"}
        snapshot = {"prefixes": [["17", "นาย"]], "geo": {
            "provinces": [["2", "สมุทรปราการ"]], "districts": [["51", "เมืองสมุทรปราการ"]],
            "subdistricts": [["155", "เทศบาลนครสมุทรปราการ"]], "zipcodes": [["116", "10270"]]}}
        self.store.set_session(LINE_USER, "reviewing", {"nonce": "needs-address", "mode": "customer",
            "endpoint_id": "offline-endpoint", "draft": {**complete, "subdistrict_id": "", "zipcode_id": ""}})
        with patch.object(customer_edit, "resolve_dms_endpoint", return_value={"name": "offline-endpoint"}), \
             patch.object(booking_edit, "read_edit_snapshot", return_value=snapshot), \
             patch.object(customer_edit, "recognize_lookup", return_value=copy.deepcopy(SUCCESS)) as lookup, \
             patch.object(customer_edit.draft, "has_admin_creds", return_value=False):
            loaded = customer_edit.load(LINE_USER, "needs-address")
            self.assertFalse(loaded["form"]["customer"].get("subdistrict_id"))
            for field in GEO:
                with self.subTest(missing=field):
                    with self.assertRaises(booking_edit.DmsBookingEditError) as exc:
                        customer_edit.save(LINE_USER, "needs-address", {"customer": {**complete, field: ""}})
                    self.assertEqual(exc.exception.code, f"dms_booking.invalid_{field}")
                    self.assertEqual(self.store.get_session(LINE_USER)["payload"]["nonce"], "needs-address")
            nonce = customer_edit.save(LINE_USER, "needs-address", {"customer": complete})
            self.assertNotEqual(nonce, "needs-address")
            current = self.store.get_session(LINE_USER)["payload"]
            self.assertTrue(current["customer_edited"])
            self.assertEqual({key: current["draft"][key] for key in GEO}, GEO)
            self.assertEqual(lookup.call_args.kwargs["ocr_address"]["subdistrict_name"], "เทศบาลนครสมุทรปราการ")
            self.push_fields.assert_not_called()

    def test_existing_customer_editor_fills_from_master_not_first_options_then_saves(self):
        from pearnly_dms.editor import customer_edit, edit_snapshot

        complete = {**GEO, "prefix_id": "17", "prefix_name": "นาย", "people_id": "1000000888697",
                    "name": "Offline Fixture", "phone": PHONE, "birthday_be": "01/01/2530",
                    "house_no": "45", "province_name": "สมุทรปราการ", "district_name": "เมืองสมุทรปราการ",
                    "subdistrict_name": "เทศบาลนครสมุทรปราการ", "zipcode_name": "10270"}
        catalog = {"provinces": [["9", "กรุงเทพมหานคร"], ["2", "สมุทรปราการ"]],
                   "districts": [["99", "Other district"], ["51", "เมืองสมุทรปราการ"]],
                   "subdistricts": [["158", "ท้ายบ้าน"], ["155", "เทศบาลนครสมุทรปราการ"]],
                   "zipcodes": [["115", "10280"], ["116", "10270"]]}
        parents = {"provinces": "", "districts": "2", "subdistricts": "51", "zipcodes": "155"}
        def list_geo(level, parent):
            self.assertEqual(parent, parents[level])
            return catalog[level]
        client = Mock(read_customer=Mock(return_value=complete), list_geo=Mock(side_effect=list_geo),\
                      masters=Mock(return_value={"prefixes": [["17", "นาย"]]}),\
                      list_prefixes=Mock(return_value=[["17", "นาย"]]), metadata=Mock(return_value={}))
        def authenticated(endpoint, fn, **kwargs):
            self.assertTrue(kwargs["authoritative_read"])
            return fn(client, None)
        # Legacy customer material can lack address IDs without asserting a different OCR address.
        self.store.set_session(LINE_USER, "reviewing", {"nonce": "old-customer", "mode": "customer",
            "endpoint_id": "offline-endpoint", "customer_id": "offline-customer",
            "draft": {"people_id": complete["people_id"], "province_id": "2", "district_id": "51",
                      "subdistrict_id": "", "zipcode_id": ""}})
        result = {"ok": True, "scenario": "exact", "match": {
            "customer_id": "offline-customer", "current_fields": complete}}
        with patch.object(customer_edit, "resolve_dms_endpoint", return_value={"name": "offline-endpoint"}), \
             patch.object(edit_snapshot, "Directory", return_value=client), \
             patch.object(customer_edit, "recognize_lookup", return_value=result) as lookup, \
             patch.object(customer_edit.draft, "has_admin_creds", return_value=False):
            loaded = customer_edit.load(LINE_USER, "old-customer")
            form = loaded["form"]["customer"]
            client.read_customer.assert_called_once_with("offline-customer")
            self.assertEqual({key: form[key] for key in GEO}, GEO)
            self.assertEqual(form["zipcode"], "10270")
            self.assertEqual(loaded["geo"]["subdistricts"][0]["id"], "158")
            self.assertNotEqual(form["subdistrict_id"], loaded["geo"]["subdistricts"][0]["id"])
            nonce = customer_edit.save(LINE_USER, "old-customer", {"customer": form})
            self.assertNotEqual(nonce, "old-customer")
            saved = self.store.get_session(LINE_USER)["payload"]
            self.assertEqual(saved["customer_id"], "offline-customer")
            self.assertEqual({key: saved["draft"][key] for key in GEO}, GEO)
            self.assertEqual(lookup.call_args.kwargs["ocr_address"]["subdistrict_name"], complete["subdistrict_name"])
            self.assertEqual(client.list_geo.call_count, 8)  # load and save each read the selected parent chain.
            self.push_fields.assert_not_called()

    def test_ocr_unmatched_old_customer_address_stays_empty_then_manual_selection_saves(self):
        from pearnly_dms.editor import customer_edit, edit_snapshot

        old = {**GEO, "subdistrict_id": "158", "zipcode_id": "115", "prefix_id": "17",
               "prefix_name": "นาย", "people_id": "1000000888697", "name": "Offline Fixture",
               "phone": PHONE, "birthday_be": "01/01/2530", "house_no": "45", "building": "Old building",
               "province_name": "สมุทรปราการ", "district_name": "เมืองสมุทรปราการ",
               "subdistrict_name": "ท้ายบ้าน", "zipcode_name": "10280"}
        catalog = {"provinces": [["2", "สมุทรปราการ"]], "districts": [["51", "เมืองสมุทรปราการ"]],
                   "subdistricts": [["158", "ท้ายบ้าน"], ["155", "เทศบาลนครสมุทรปราการ"]],
                   "zipcodes": [["116", "10270"]]}
        parents = {"provinces": "", "districts": "2", "subdistricts": "51", "zipcodes": "155"}
        def list_geo(level, parent):
            self.assertEqual(parent, parents[level])  # Never hydrate old/incorrect subdistrict 158.
            return catalog[level]
        client = Mock(read_customer=Mock(return_value=old), list_geo=Mock(side_effect=list_geo),\
                      masters=Mock(return_value={"prefixes": [["17", "นาย"]]}),\
                      list_prefixes=Mock(return_value=[["17", "นาย"]]), metadata=Mock(return_value={}))
        def authenticated(endpoint, fn, **kwargs):
            self.assertTrue(kwargs["authoritative_read"])
            return fn(client, None)
        self.store.set_session(LINE_USER, "reviewing", {"nonce": "ocr-unmatched", "mode": "customer",
            "endpoint_id": "offline-endpoint", "customer_id": "offline-customer",
            "id_card": {"address": {"subdistrict": "ปากน้ำ", "zipcode": "10270"}},
            "draft": {"people_id": old["people_id"], "province_id": "2", "district_id": "51",
                      "subdistrict_id": "", "zipcode_id": ""}})
        result = {"ok": True, "scenario": "exact", "match": {
            "customer_id": "offline-customer", "current_fields": old}}
        with patch.object(customer_edit, "resolve_dms_endpoint", return_value={"name": "offline-endpoint"}), \
             patch.object(edit_snapshot, "Directory", return_value=client), \
             patch.object(customer_edit, "recognize_lookup", return_value=result) as lookup, \
             patch.object(customer_edit.draft, "has_admin_creds", return_value=True):
            loaded = customer_edit.load(LINE_USER, "ocr-unmatched")
            form = loaded["form"]["customer"]
            self.assertEqual((form["province_id"], form["district_id"]), ("2", "51"))
            for key in ("subdistrict_id", "subdistrict_name", "zipcode_id", "zipcode"):
                self.assertEqual(form[key], "")
            self.assertEqual((form["name"], form["building"]), (old["name"], "Old building"))
            self.assertNotIn("zipcodes", loaded["geo"])
            self.assertEqual(client.list_geo.call_count, 3)
            with self.assertRaises(customer_edit.editor.DmsBookingEditError):
                customer_edit.save(LINE_USER, "ocr-unmatched", {"customer": form})
            self.assertEqual(self.store.get_session(LINE_USER)["payload"]["nonce"], "ocr-unmatched")
            form.update(subdistrict_id="155", zipcode_id="116")  # Explicit user selection, not aliasing.
            nonce = customer_edit.save(LINE_USER, "ocr-unmatched", {"customer": form})
            self.assertNotEqual(nonce, "ocr-unmatched")
            saved = self.store.get_session(LINE_USER)["payload"]
            self.assertTrue(saved["customer_edited"])
            self.assertEqual({key: saved["draft"][key] for key in GEO}, GEO)
            self.assertEqual(saved["draft"]["zipcode"], "10270")
            self.assertEqual(lookup.call_args.kwargs["ocr_address"]["subdistrict_name"], "เทศบาลนครสมุทรปราการ")
            self.assertEqual(self.held[-1][1][0]["type"], "flex")  # 编辑页回落：新卡进待取箱，不推送（12-18）
            self.push_fields.assert_not_called()

    def test_preserve_empty_geo_is_opt_in_and_clears_each_descendant(self):
        from pearnly_dms.editor.edit_snapshot import GEO_FIELDS, _merge_customer_defaults, geo_levels

        old = {**GEO, "building": "Old building"}
        for index, (key, _) in enumerate(GEO_FIELDS):
            with self.subTest(level=key):
                incoming = {**GEO, key: "", "building": ""}
                default = _merge_customer_defaults(incoming, old)
                self.assertEqual({field: default[field] for field in GEO}, GEO)
                guarded = _merge_customer_defaults(incoming, old, preserve_empty_geo=True)
                self.assertEqual(guarded["building"], "Old building")
                for id_field, name_field in GEO_FIELDS[index:]:
                    self.assertEqual((guarded[id_field], guarded[name_field]), ("", ""))
                self.assertEqual(len(geo_levels(guarded)), index + 1)

    def test_create_and_update_confirm_run_real_consumer_and_nonce_is_single_use(self):
        for kind in ("create", "update"):
            with self.subTest(kind=kind):
                self.push_fields.reset_mock()
                self.push_fields.return_value = {"success": True, "customer_id": "offline-customer",
                                                 "mode": "create" if kind == "create" else "overwrite"}
                logs_before = len(self.db.matching("Pearnly Push Log", {}))
                nonce = self.review_for_write(kind)
                self.worker()
                self.push_fields.assert_called_once()
                self.assertEqual(self.push_fields.call_args.kwargs["attempt"], 1)
                self.assertIsNone(self.store.get_session(LINE_USER))
                logs = self.db.matching("Pearnly Push Log", {})
                self.assertEqual(len(logs), logs_before + 1)
                log = logs[-1]
                self.assertEqual((log["actor"], log["endpoint"], log["status"], log["business_key"]),
                                 (USER, "offline-endpoint", "success", "offline-customer"))
                # Only the receipt leaves, in one free reply (no paid push); the extra
                # completion notice after a successful save was dropped (user 2026-09-27).
                self.assertEqual(self.messages()[-1][0], "reply")
                self.assertEqual(self.messages()[-1][1]["replyToken"], "reply-confirm")
                self.assertEqual(len(self.messages()[-1][1]["messages"]), 1)
                self.assertNotIn("push", [kind for kind, _ in self.messages()])
                self.event(action=self.cards.ACT_CREATE if kind == "create" else self.cards.ACT_UPDATE,
                           nonce=nonce, token="reply-repeated-confirm")
                self.assertFalse(self.jobs)
                self.push_fields.assert_called_once()
                self.assertEqual(len(self.db.matching("Pearnly Push Log", {})), logs_before + 1)

    def test_create_and_update_retry_execute_real_writer_with_new_token(self):
        for kind in ("create", "update"):
            with self.subTest(kind=kind):
                self.push_fields.reset_mock()
                self.push_fields.side_effect = [
                    {"success": False, "error_code": "ERR_DMS_UNREACHABLE"},
                    {"success": True, "customer_id": "offline-customer"},
                ]
                self.review_for_write(kind)
                self.worker()
                marker = self.store.get_session(LINE_USER)["payload"]["dms_retry"]
                self.assertEqual((marker["kind"], marker["attempt"]), (kind, 1))
                self.assertEqual(self.messages()[-1][1]["replyToken"], "reply-confirm")
                self.event(action=self.cards.ACT_RETRY, token="reply-write-retry")
                self.worker()
                self.assertIsNone(self.store.get_session(LINE_USER))
                self.assertEqual([call.kwargs["attempt"] for call in self.push_fields.call_args_list], [1, 2])
                self.assertEqual(self.messages()[-1][1]["replyToken"], "reply-write-retry")
                self.assertEqual(len(self.messages()[-1][1]["messages"]), 1)

    def test_create_and_update_admin_auth_failure_keeps_free_reply_without_retry(self):
        for kind in ("create", "update"):
            with self.subTest(kind=kind):
                self.push_fields.reset_mock()
                self.push_fields.return_value = {"success": False, "error_code": "ERR_DMS_ADMIN_AUTH"}
                self.review_for_write(kind)
                before = len(self.messages())
                self.worker()
                self.push_fields.assert_called_once()
                messages = self.messages()[before:]
                self.assertEqual(len(messages), 1)
                self.assertEqual(messages[0][0], "reply")
                self.assertEqual(messages[0][1]["replyToken"], "reply-confirm")
                self.assertEqual(messages[0][1]["messages"], [
                    {"type": "text", "text": self.cards.TXT_ADMIN_AUTH_FAIL}])
                session = self.store.get_session(LINE_USER)
                self.assertEqual(session["state"], "reviewing")
                self.assertNotIn("dms_retry", session["payload"])
                self.assertFalse(self.jobs)
                logs = self.db.matching("Pearnly Push Log", {})
                self.assertEqual(logs[-1]["status"], "failed")
                self.assertEqual(logs[-1]["error_msg"], "ERR_DMS_ADMIN_AUTH")
                self.assertEqual((logs[-1]["actor"], logs[-1]["endpoint"], logs[-1]["business_key"]),
                                 (USER, "offline-endpoint", ""))

    def unconfirmed(self):
        from pearnly_dms.line.errors import friendly
        return {"ok": False, "success": False, "error_code": "ERR_DMS_CUSTOMER_UNCONFIRMED",
                "error_friendly": friendly("ERR_DMS_CUSTOMER_UNCONFIRMED"), "customer_write_log": "CW-offline",
                "response_body": {"submitted": True, "retry_safe": False}}

    def test_unconfirmed_write_offers_a_check_that_reruns_the_same_request_without_using_up_retries(self):
        # Old bug: "unconfirmed" was a dead end with no button; the customer stayed blocked.
        for kind in ("create", "update"):
            with self.subTest(kind=kind):
                self.push_fields.reset_mock()
                self.push_fields.side_effect = [self.unconfirmed() for _ in range(4)] + [
                    {"ok": True, "success": True, "customer_id": "offline-customer", "cuscode": "C-1",
                     "mode": kind, "recovered": True, "customer_write_log": "CW-offline"}]
                self.review_for_write(kind)
                self.worker()
                for click in range(1, 5):
                    marker = self.store.get_session(LINE_USER)["payload"]["dms_retry"]
                    self.assertEqual((marker["kind"], marker["attempt"], marker["check_only"]), (kind, 1, True))
                    message = self.messages()[-1][1]["messages"][0]
                    self.assertIn("quickReply", message)  # never the third-time "contact admin" dead end
                    self.assertEqual(message["text"], self.flow.dms_intake.friendly(
                        "ERR_DMS_CUSTOMER_UNCONFIRMED", lang="th"))
                    self.event(action=self.cards.ACT_RETRY, token=f"reply-check-{click}")
                    self.worker()
                self.assertIsNone(self.store.get_session(LINE_USER))
                calls = self.push_fields.call_args_list
                self.assertEqual({call.kwargs["request_id"] for call in calls}, {calls[0].kwargs["request_id"]})
                self.assertEqual([call.kwargs["attempt"] for call in calls], [1] * 5)
                self.assertEqual(self.messages()[-1][1]["replyToken"], "reply-check-4")
                self.assertIn("C-1", self.messages()[-1][1]["messages"][0]["text"])

    def test_check_that_finds_nothing_written_reopens_a_fresh_confirmation(self):
        for kind in ("create", "update"):
            with self.subTest(kind=kind):
                self.push_fields.reset_mock()
                self.lookup.reset_mock()
                self.push_fields.side_effect = [self.unconfirmed(), {
                    **self.unconfirmed(), "error_code": "ERR_DMS_CUSTOMER_SAVE", "reconciled": "not_written"}]
                first = self.review_for_write(kind)
                self.worker()
                self.event(action=self.cards.ACT_RETRY, token="reply-check")
                self.worker()
                session = self.store.get_session(LINE_USER)
                self.assertEqual(session["state"], "reviewing")
                self.assertNotEqual(session["payload"]["nonce"], first)
                self.assertNotIn("dms_retry", session["payload"])
                self.assertEqual(session["payload"]["phone"], PHONE)
                self.assertEqual(self.lookup.call_count, 2)  # cache-only dedup again, no new OCR
                self.assertEqual(self.messages()[-1][1]["replyToken"], "reply-check")
                self.assertEqual(self.messages()[-1][1]["messages"][0]["type"], "flex")
                self.assertEqual(self.push_fields.call_count, 2)
                # Writing again needs the operator's new confirmation: a new request.
                self.event(action=self.cards.ACT_CREATE, nonce=session["payload"]["nonce"], token="reply-again")
                self.assertEqual(self.jobs[0][1]["target"], "pearnly_dms.intake.flow.write_create")
                self.assertEqual(self.jobs.pop()[1]["arguments"]["payload"]["nonce"],
                                 session["payload"]["nonce"])
                self.store.clear_session(LINE_USER)

    def test_revoked_binding_cancels_queued_write_retry_without_second_write(self):
        self.push_fields.return_value = {"success": False, "error_code": "ERR_DMS_UNREACHABLE"}
        self.review_for_write("create")
        self.worker()
        self.event(action=self.cards.ACT_RETRY, token="reply-write-retry")
        sent_before_revoke = len(self.messages())
        self.db.rows["Pearnly LINE Binding", "binding"]["status"] = "unbound"
        self.assertEqual(self.worker(), {"cancelled": "binding_changed"})
        self.push_fields.assert_called_once()
        self.assertEqual(len(self.messages()), sent_before_revoke)


class ExistingCustomerName(unittest.TestCase):
    """建档时撞上已有客户：姓名与查重直接命中走同一条规则（用户 2026-10-06 定）。"""

    def build(self, current_name, card_name):
        from pearnly_dms.intake import review

        conflict = {"customer_id": "134", "current": {"name": current_name, "people_id": "1310200999112"},
                    "desired": {"name": card_name, "people_id": "1310200999112"}, "conflicts": []}
        with patch.object(review.draft, "master_snapshot", return_value=({}, {})), \
                patch.object(review.draft, "display_diffs", side_effect=lambda diffs, geo: diffs), \
                patch.object(review, "diff_card", return_value={"type": "flex"}), \
                patch.object(review.cards, "same_customer_card", return_value={"type": "flex"}):
            updated, _card = review.build("u", {}, conflict, has_admin=True, existing=True)
        return updated

    def test_one_letter_apart_keeps_the_dms_spelling_and_shows_no_name_change(self):
        updated = self.build("อิศราถรณ์ ทดสอบดี", "อริศราภรณ์ ทดสอบดี")
        self.assertNotIn("name", [diff["field"] for diff in updated["field_diffs"]])
        self.assertEqual(updated["write_fields"]["name"], "อิศราถรณ์ ทดสอบดี")

    def test_a_really_different_name_is_still_offered_as_a_change(self):
        updated = self.build("สมศรี ใจดี", "สมศรี แสนสุข")
        self.assertIn({"field": "name", "old": "สมศรี ใจดี", "new": "สมศรี แสนสุข"}, updated["field_diffs"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
