"""Snapshot-backed intake/editor/booking reads on the isolated native Site.

Reuses the guarded snapshot-store lab fixture. Store, MariaDB/Redis, encrypted
credentials and LINE Session persistence are real. Interactive reads must never
call a login or HTTP. Query refresh alone gets a synthetic authenticated transport
while retaining its real orchestration, parsers, permissions and publish calls.
This proves local integration, not external DMS/LINE acceptance.
"""
import copy
import json
from datetime import datetime, timezone
from pathlib import Path
import runpy
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
import uuid

import frappe
import requests

from pearnly_core import line_binding, line_session
from pearnly_core.line_ui import outbox
from pearnly_dms.adapter import operations
from pearnly_dms.booking.conversation import booking_qa_sync as qa_sync
from pearnly_dms.editor import edit_snapshot
from pearnly_dms.intake import service
from pearnly_dms.masters.master_contract import MasterSyncError, SNAPSHOT_KEYS
from pearnly_dms.query import sales_readback as rb, snapshot_sync
from pearnly_dms.snapshots import store

lab = runpy.run_path(str(Path(__file__).with_name("test-dms-snapshot-store-native.py")))
query_fixture = runpy.run_path(str(Path(__file__).with_name("test-dms-query-snapshots.py")))
PID = "1000000730317"
OTHER_PID = "1000000730325"


def complete_directory():
    masters = {key: [[key + "-1", "TEST", "Synthetic " + key]] for key in (
        "cars", "place_books", "term_sales", "branches", "regis_behalfs", "advisors",
        "source_banks", "cheque_banks", "cashier_banks", "card_banks")}
    masters["prefixes"] = [["prefix-1", "นาย"]]
    masters["company_banks"] = [["bank-1", "TEST", "Synthetic bank", "0000000000", "lab"]]
    masters["employees"] = [{"id": "employee-1", "name": "Synthetic employee"}]
    customer = {"customer_id": "customer-1", "name": "Synthetic Customer", "people_id": PID,
        "tax_id": PID, "cuscode": "TEST-CUSTOMER", "prefix_id": "prefix-1", "phone": "0800000000",
        "house_no": "1", "province_id": "P1", "district_id": "D1", "subdistrict_id": "S1",
        "zipcode_id": "Z1", "province_name": "สมุทรปราการ", "district_name": "เมืองสมุทรปราการ",
        "subdistrict_name": "ปากน้ำ", "zipcode_name": "10270"}
    for suffix in ("_ct", "_sd"):
        customer.update({key + suffix: value for key, value in list(customer.items())
                         if key in ("house_no", "province_id", "district_id", "subdistrict_id", "zipcode_id")})
    return {"masters": masters,
        "paints": {"cars-1": [["paint-1", "TEST", "Synthetic color"]]},
        "geo": {"provinces": {"": [["P0", "Other Province"], ["P1", "สมุทรปราการ"]]},
            "districts": {"P0": [], "P1": [["D0", "Other District"], ["D1", "เมืองสมุทรปราการ"]]},
            "subdistricts": {"D0": [], "D1": [["S0", "ท้ายบ้าน"], ["S1", "ปากน้ำ"]]},
            "zipcodes": {"S0": [["Z0", "10280"]], "S1": [["Z1", "10270"]]}},
        "customers": {"customer-1": customer}}


ADDRESS = {"house_no": "1", "province": "จังหวัดสมุทรปราการ", "district": "อำเภอเมืองสมุทรปราการ",
           "subdistrict": "ตำบลปากน้ำ", "zipcode": "10270"}


class NativeSnapshotReads(lab["SnapshotLabCase"]):
    def setUp(self):
        super().setUp()
        self.line_id = "SNAPSHOT-READS-" + uuid.uuid4().hex
        self.logins = []
        for module in (service, operations, rb, snapshot_sync):
            if hasattr(module, "run_logged_in"):
                self.enterContext(patch.object(module, "run_logged_in", self.no_login))
        self.drop_outbox()

    def tearDown(self):
        frappe.set_user("Administrator")
        if line_binding.binding_of(self.line_id):
            line_binding.unbind(self.line_id)
        line_session.clear_session(self.line_id)
        self.drop_outbox()
        frappe.db.commit()
        super().tearDown()
        self.assertEqual(self.logins, [], "Interactive read attempted an external login")

    def drop_outbox(self):
        client = outbox._store()
        client.execute_command("DEL", client.make_key(outbox._BOX + self.line_id))

    def held(self):
        """This person's real LINE outbox (native Redis), read without taking anything out."""
        client = outbox._store()
        rows = client.execute_command("LRANGE", client.make_key(outbox._BOX + self.line_id), 0, -1) or ()
        return [outbox._entry(raw) for raw in rows]

    def no_http(self, url, **kwargs):
        raise AssertionError("LINE no longer pushes outside line.PUSH_ALLOWED (12-18): " + url)

    def no_login(self, *args, **kwargs):
        self.logins.append(True)
        raise AssertionError("Interactive snapshot reads must not log into DMS")

    def seed(self, data=None, *, age=15, geo_age=3600):
        data = copy.deepcopy(complete_directory() if data is None else data)
        geo = data.pop("geo")
        self.publish(geo, start=time.time() - geo_age, dataset="geo")
        stamp = time.time() - age
        self.publish({"masters": {"cars": data["masters"]["cars"]}, "paints": data["paints"],
                      "catalogues": {"fixture": {}}}, start=stamp, dataset="vehicles")
        self.publish({"masters": {key: value for key, value in data["masters"].items()
                                  if key not in {"cars", "prefixes"}}, "catalogues": {"fixture": {}}},
                     start=stamp, dataset="company")
        self.publish({"customers": data["customers"], "prefixes": data["masters"]["prefixes"]},
                     start=stamp, dataset="customers")
        frappe.db.commit()
        from pearnly_dms.snapshots.directory import Directory
        view = Directory(self.endpoint)
        view.read_customer("customer-1")
        customer_metadata = view.metadata()
        view.masters()
        return {**customer_metadata, "master_generation": view.metadata()["generation"],
                "paint_generation": view.loaded["vehicles"]["generation"]}

    def lookup(self, *, people_id=PID, name="Synthetic Customer", address=None):
        return service.recognize_lookup(self.endpoint, people_id=people_id, name=name,
            ocr_address=ADDRESS if address is None else address, phone="0800000000")

    def persist(self, tenant, line_id, qa):
        self.assertEqual(tenant, frappe.local.site)
        self.assertEqual(line_id, self.line_id)
        line_session.set_session(line_id, "booking_qa", {"qa": qa})

    def qa(self):
        return {"endpoint_id": self.endpoint, "answers": {"car": {"id": "cars-1", "label": "saved"},
            "date": "30/09/2569"}, "master_snapshot": {"rows": {"cars": [["forged-old", "old"]]}}}

    def master(self, qa, key):
        return qa_sync.masters(frappe.local.site, self.line_id, qa, key, persist=self.persist)

    def paints(self, qa):
        return qa_sync.paints(frappe.local.site, self.line_id, qa, persist=self.persist)

    def test_lookup_fields_and_geo_share_real_complete_generation(self):
        snapshot = self.seed()
        result = self.lookup()
        self.assertTrue(result["ok"])
        self.assertEqual(result["scenario"], "exact")
        self.assertEqual(result["match"]["customer_id"], "customer-1")
        self.assertEqual(result["snapshot"]["generation"], snapshot["generation"])
        self.assertEqual(result["snapshot"]["as_of"], snapshot["as_of"])
        self.assertGreater(snapshot["as_of"] - result["snapshot"]["geo_as_of"], 3500)
        self.assertFalse(result["snapshot"]["geo_stale"])
        self.assertEqual(result["geo"]["selected"], {"province_id": "P1", "district_id": "D1",
            "subdistrict_id": "S1", "zipcode_id": "Z1"})
        fields = service.customer_fields(self.endpoint, customer_id="customer-1")
        self.assertTrue(fields["ok"])
        self.assertEqual(fields["current_fields"]["people_id"], PID)
        self.assertEqual(service.geo_options(self.endpoint, level="zipcodes", parent_id="S1"),
                         {"ok": True, "options": [["Z1", "10270"]]})

    def test_absent_customer_differs_from_selected_missing_customer(self):
        self.seed()
        result = self.lookup(people_id=OTHER_PID, name="No matching name")
        self.assertTrue(result["ok"])
        self.assertEqual(result["scenario"], "none")
        self.assertFalse(result["match"]["found"])
        missing = service.customer_fields(self.endpoint, customer_id="missing")
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error_code"], "ERR_DMS_CUSTOMER_LOOKUP")

    def test_duplicate_identity_refuses_automatic_match(self):
        data = complete_directory()
        data["customers"]["customer-2"] = {**data["customers"]["customer-1"], "customer_id": "customer-2"}
        self.seed(data)
        result = self.lookup()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "ERR_DMS_CUSTOMER_LOOKUP")

    def test_cold_is_pending_but_old_good_manual_cache_still_reads_with_age(self):
        for result in (self.lookup(), service.customer_fields(self.endpoint, customer_id="customer-1"),
                       service.geo_options(self.endpoint, level="provinces")):
            self.assertFalse(result["ok"])
            self.assertEqual(result["error_code"], "ERR_DMS_SNAPSHOT_PENDING")
        with self.assertRaises(store.SnapshotUnavailable):
            edit_snapshot.read_edit_snapshot(self.endpoint)
        with self.assertRaises(MasterSyncError) as caught:
            self.master(self.qa(), "cars")
        self.assertEqual(caught.exception.code, "ERR_DMS_SNAPSHOT_PENDING")
        self.seed(age=1900)
        result = self.lookup()
        self.assertTrue(result["ok"])
        self.assertTrue(result["snapshot"]["stale"])
        self.assertEqual(self.master(self.qa(), "cars")[0][0], "cars-1")

    def test_unmatched_and_ambiguous_address_never_choose_first_option(self):
        self.seed()
        result = self.lookup(address={**ADDRESS, "subdistrict": "Unknown Town"})
        self.assertTrue(result["ok"])
        selected = result["geo"]["selected"]
        self.assertEqual(selected["district_id"], "D1")
        self.assertEqual(selected["subdistrict_id"], "")
        self.assertEqual(selected["zipcode_id"], "")
        data = complete_directory()
        data["geo"]["subdistricts"]["D1"].append(["S2", "ปากน้ำ"])
        data["geo"]["zipcodes"]["S2"] = []
        self.seed(data, age=0)
        self.assertEqual(self.lookup()["geo"]["selected"]["subdistrict_id"], "")
        result = self.lookup(address={**ADDRESS, "province": "Unknown Province"})
        self.assertEqual(set(result["geo"]["selected"].values()), {""})

    def test_editor_projects_same_generation_and_preserves_explicit_empty_geo(self):
        snapshot = self.seed()
        draft = {"people_id": PID, "province_id": "P1", "district_id": "D1",
                 "subdistrict_id": "", "zipcode_id": ""}
        result = edit_snapshot.read_edit_snapshot(self.endpoint, car_ids=["cars-1"],
            customer=draft, customer_id="customer-1", preserve_empty_geo=True)
        self.assertEqual(result["snapshot"]["generation"], snapshot["master_generation"])
        self.assertEqual(result["snapshot"]["as_of"], snapshot["as_of"])
        self.assertEqual(result["resolved_customer"]["subdistrict_id"], "")
        self.assertEqual(result["resolved_customer"]["zipcode_id"], "")
        self.assertNotIn("zipcodes", result["geo"])
        self.assertEqual(result["paints"]["cars-1"][0][0], "paint-1")
        normal = edit_snapshot.read_edit_snapshot(self.endpoint, customer=draft, customer_id="customer-1")
        self.assertEqual(normal["resolved_customer"]["subdistrict_id"], "S1")

    def test_editor_cannot_fill_from_different_identity(self):
        self.seed()
        from pearnly_dms.contracts.client_base import DmsClientError
        with self.assertRaises(DmsClientError) as caught:
            edit_snapshot.read_edit_snapshot(self.endpoint, customer_id="customer-1", customer={"people_id": OTHER_PID})
        self.assertEqual(caught.exception.error_code, "ERR_DMS_CUSTOMER_LOOKUP")

    def customer_only_editor(self):
        """Only two real published groups; binding/session/CAS are native."""
        data = complete_directory()
        customer = {**data["customers"]["customer-1"], "birthday_be": "01/01/2540"}
        self.publish({"customers": {"customer-1": customer}, "prefixes": data["masters"]["prefixes"]},
                     dataset="customers")
        self.publish(data["geo"], dataset="geo")
        frappe.db.commit()
        line_binding.bind(self.line_id, self.users[0], "Synthetic customer editor")
        line_session.set_session(self.line_id, "reviewing", {"nonce": "customer-editor-before",
            "endpoint_id": self.endpoint, "customer_id": "customer-1", "mode": "customer", "draft": customer})
        frappe.db.commit()
        return customer

    def test_customer_editor_native_load_save_needs_only_customer_and_geo(self):
        # Since 12-18 a card that has no reply token is not pushed (it is not in
        # line.PUSH_ALLOWED): it waits in the person's real outbox until their
        # next LINE action. Exactly one new card, carrying the new nonce, and no HTTP.
        from pearnly_dms.editor import booking_edit, customer_edit
        customer = self.customer_only_editor()
        with patch.object(requests, "post", self.no_http), patch.object(store, "read", wraps=store.read) as reads:
            loaded = customer_edit.load(self.line_id, "customer-editor-before")
            self.assertEqual(loaded["form"]["customer"]["people_id"], PID)
            self.assertEqual(set(loaded["masters"]), {"prefixes"})
            nonce = customer_edit.save(self.line_id, "customer-editor-before", {"customer": customer})
            self.assertNotEqual(nonce, "customer-editor-before")
            self.assertEqual({call.args[1] for call in reads.call_args_list}, {"customers", "geo"})
            frappe.db.commit()
            self.assertEqual(line_session.get_session(self.line_id)["payload"]["nonce"], nonce)
            with self.assertRaises(booking_edit.DmsBookingEditError) as expired:
                customer_edit.load(self.line_id, "customer-editor-before")
            self.assertEqual(expired.exception.code, "dms_booking.expired")
            held = self.held()
            self.assertEqual(len(held), 1)
            self.assertEqual(len(held[0]["messages"]), 1)
            card = json.dumps(held[0]["messages"])
            self.assertIn(nonce, card)
            self.assertNotIn("customer-editor-before", card)
            # No web list shows this card, so it waits the long term (90 days since 12-26), not the seven days of a listed one.
            self.assertAlmostEqual(held[0]["until"], time.time() + outbox.LASTING_SECONDS, delta=120)
        self.unavailable("ERR_DMS_SNAPSHOT_PENDING", store.read, self.endpoint, "vehicles")
        self.unavailable("ERR_DMS_SNAPSHOT_PENDING", store.read, self.endpoint, "company")
        # Booking retains its wider contract; fixing customer edit cannot make
        # a booking without vehicle/company data appear valid.
        with self.assertRaises(booking_edit.DmsBookingEditError) as missing:
            booking_edit._snapshot(self.endpoint, customer=customer)
        self.assertEqual(missing.exception.code, "dms.err.ERR_DMS_SNAPSHOT_PENDING")

    def test_customer_editor_native_undeliverable_card_restores_old_card_nonce(self):
        # The card is not delivered when the outbox cannot hold it either (its
        # Redis store fails). Then the save must fail and the old card's nonce
        # and draft come back, so the person is never left with neither card.
        from pearnly_dms.editor import booking_edit, customer_edit
        customer = self.customer_only_editor()
        before = copy.deepcopy(line_session.get_session(self.line_id))
        stores = []
        def broken_store():
            stores.append(True)
            raise ConnectionError("synthetic outbox store failure")
        with patch.object(requests, "post", self.no_http), patch.object(outbox, "_store", broken_store):
            with self.assertRaises(booking_edit.DmsBookingEditError) as error:
                customer_edit.save(self.line_id, "customer-editor-before", {"customer": customer})
        self.assertEqual(error.exception.code, "dms_booking.preview_send_failed")
        self.assertEqual(len(stores), 1)  # the real outbox.hold was the delivery that failed
        frappe.db.commit()
        restored = line_session.get_session(self.line_id)
        self.assertEqual((restored["state"], restored["payload"]), (before["state"], before["payload"]))
        self.assertEqual(customer_edit.load(self.line_id, "customer-editor-before")["form"]["customer"]["people_id"], PID)
        self.assertEqual(self.held(), [])

    def test_all_booking_master_and_paint_steps_use_real_store_and_session(self):
        self.seed()
        qa = self.qa()
        answers = copy.deepcopy(qa["answers"])
        for key in SNAPSHOT_KEYS:
            with self.subTest(key=key):
                self.assertEqual(self.master(qa, key)[0][0], complete_directory()["masters"][key][0][0])
        self.assertEqual(self.paints(qa), [["paint-1", "TEST", "Synthetic color"]])
        saved = line_session.get_session(self.line_id)
        self.assertEqual(saved["state"], "booking_qa")
        self.assertEqual(saved["payload"]["qa"]["answers"], answers)
        self.assertEqual(saved["payload"]["qa"]["master_snapshot"]["rows"]["cars"][0][0], "cars-1")

    def test_missing_colour_cannot_fallback_to_saved_qa_colour(self):
        data = complete_directory()
        del data["paints"]["cars-1"]
        self.seed(data)
        qa = self.qa()
        qa["paint_snapshots"] = {"cars-1": {"rows": [["stale-paint", "stale"]]}}
        with self.assertRaises(MasterSyncError) as caught:
            self.paints(qa)
        self.assertEqual(caught.exception.code, "ERR_DMS_MASTER_CHANGED")

    def test_saved_qa_does_not_bypass_changed_credentials_or_disabled_owner(self):
        self.seed()
        qa = self.qa()
        self.master(qa, "cars")
        self.paints(qa)
        endpoint = frappe.get_doc("Pearnly ERP Endpoint", self.endpoint)
        # 换了账号才是另一份资料；只改密码不换（用户 2026-09-27，缓存键不含密码）。
        endpoint.admin_username = "snapshot-other-admin-" + uuid.uuid4().hex[:8]
        endpoint.save(ignore_permissions=True)
        for read in (lambda: self.master(qa, "cars"), lambda: self.paints(qa)):
            with self.assertRaises(MasterSyncError) as caught:
                read()
            self.assertEqual(caught.exception.code, "ERR_DMS_SNAPSHOT_PENDING")
        frappe.db.set_value("User", self.users[0], "enabled", 0)
        with self.assertRaises(MasterSyncError) as caught:
            self.master(qa, "cars")
        self.assertEqual(caught.exception.code, "ERR_NO_CREDS")

    def test_same_generation_never_restamps_qa_master_or_paint_age(self):
        snapshot = self.seed(age=60)
        qa = self.qa()
        self.master(qa, "cars")
        self.paints(qa)
        captured = datetime.fromtimestamp(snapshot["as_of"], timezone.utc).isoformat(timespec="seconds")
        for value, expected in ((qa["master_snapshot"], snapshot["master_generation"]),
                                (qa["paint_snapshots"]["cars-1"], snapshot["paint_generation"])):
            self.assertEqual(value["captured_at"], captured)
            self.assertEqual(value["source_generation"], expected)
        before = copy.deepcopy(qa)
        self.master(qa, "cars")
        self.paints(qa)
        self.assertEqual(qa, before)

    def test_geo_age_is_independent_of_business_generation_and_warns_without_login(self):
        self.seed(geo_age=2 * 86400)
        result = self.lookup()
        self.assertTrue(result["ok"])
        self.assertFalse(result["snapshot"]["stale"])
        self.assertTrue(result["snapshot"]["geo_stale"])
        frappe.db.delete(store.DT, {"name": store._name(self.key(), "geo")})
        self.publish(complete_directory()["geo"], start=time.time() - 4 * 86400, dataset="geo")
        result = self.lookup()
        self.assertTrue(result["ok"])
        self.assertTrue(result["snapshot"]["geo_stale"])
        # Old address data cannot disable unrelated car/paint choices.
        self.assertEqual(self.master(self.qa(), "cars")[0][0], "cars-1")

    def _manual_query(self, authenticated):
        """Real request, serialized RQ job and execute_job; only DMS IO is fake.

        Remove only this exact token's job. Foreign queue entries, including
        native installation work, must survive unchanged.
        """
        from frappe.utils.background_jobs import get_queue
        from pearnly_core import line_binding
        from pearnly_dms.snapshots import manual

        queue = get_queue(manual.QUEUE)
        baseline, jobs = set(queue.get_job_ids()), []
        line_binding.bind(self.line_id, self.users[0], "Synthetic manual query")
        binding = line_binding.binding_of(self.line_id)
        conditions = rb.query_parameters(field="customer", query="MATCH", status="active")
        dataset = rb.query_dataset(conditions)
        self.key(reader="sales")
        params = {**conditions, "_binding": {"user_id": self.users[0], "line_user_id": self.line_id,
                  "binding_revision": str(binding.modified)}}
        try:
            request = manual.request(self.endpoint, dataset, reader="sales", params=params, actor=self.users[0])
            for job_id in set(queue.get_job_ids()) - baseline:
                job = queue.fetch_job(job_id)
                self.assertEqual(job.func_name, "frappe.utils.background_jobs.execute_job")
                self.assertEqual(job.kwargs.get("site"), lab["SITE"])
                self.assertEqual(job.kwargs.get("method"), "pearnly_dms.snapshots.manual.execute")
                self.assertEqual(job.kwargs.get("kwargs", {}).get("request_id"), request["request_id"])
                self.assertEqual(job.kwargs["kwargs"].get("endpoint"), self.endpoint)
                jobs.append(job_id)
            self.assertEqual(len(jobs), 1)
            frappe.db.commit()
            job = queue.fetch_job(jobs[0])
            queue.remove(job.id)
            frappe.destroy()
            # Reloaded Job arguments crossed Redis serialization. perform calls
            # the real Frappe execute_job and the registered manual consumer.
            with patch.object(snapshot_sync, "run_logged_in", authenticated):
                result = job.perform()
            lab["connect"]()
            if result.get("ok"):
                status = manual.status(self.endpoint, dataset, reader="sales")
                self.assertEqual(status["state"], "succeeded")
                self.assertEqual(status["count"], 2)
            return result, dataset
        finally:
            if not getattr(frappe.local, "site", None):
                lab["connect"]()
            for job_id in jobs:
                job = queue.fetch_job(job_id)
                if job:
                    self.assertEqual(job.kwargs.get("method"), "pearnly_dms.snapshots.manual.execute")
                    self.assertEqual(job.kwargs["kwargs"].get("endpoint"), self.endpoint)
                    self.assertEqual(job.kwargs["kwargs"].get("request_id"), request["request_id"])
                    queue.remove(job_id)
                    job.delete()
            line_binding.unbind(self.line_id)
            self.assertTrue(baseline.issubset(set(queue.get_job_ids())))

    def test_query_refresh_to_native_store_then_local_reads_and_revoke(self):
        calls = []
        client = query_fixture["NativeClient"]()
        adapter = query_fixture["adapter"]()
        self.key(reader="sales")
        def authenticated(endpoint, callback, **kwargs):
            self.assertEqual(endpoint, self.endpoint)
            # 操作员自己按出来的那一次查询：做完顺手把使用记录里的增量补回缓存。
            self.assertEqual(kwargs, {"authoritative_read": False, "background": True,
                                      "read_only_batch": True, "catch_up": True})
            calls.append(endpoint)
            return callback(client, adapter)
        result, dataset = self._manual_query(authenticated)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(calls), 1)
        # 任务开始读时给发起人放 LINE 原生加载动画（不发等待文字）
        self.loading_calls.assert_any_call(self.line_id, 60)
        read = rb.fetch_sales_records(self.users[0], field="customer", query="MATCH", status="active")
        self.assertTrue(read["ok"], read)
        self.assertEqual([row["id"] for row in read["rows"]], ["2", "0"])
        self.assertEqual(store.read(self.endpoint, dataset, reader="sales")["data"]["params"],
                         rb.query_parameters(field="customer", query="MATCH", status="active"))
        self.assertFalse(rb.fetch_sales_records(self.users[0], field="customer", query="different")["ok"])
        self.assertFalse(rb.fetch_sales_records(self.users[1])["ok"])
        operator = frappe.get_doc("DMS Operator", self.users[0])
        operator.can_query_dms = 0
        operator.save(ignore_permissions=True)
        rejected = rb.fetch_sales_records(self.users[0])
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["error_code"], "ERR_DMS_QUERY_FORBIDDEN")

    def test_query_credentials_changed_during_capture_prevent_publication(self):
        self.key(reader="sales")
        def authenticated(endpoint, callback, **kwargs):
            result = callback(query_fixture["NativeClient"](), query_fixture["adapter"]())
            operator = frappe.get_doc("DMS Operator", self.users[0])
            operator.dms_password = self.password + "-changed-during-io"
            operator.save(ignore_permissions=True)
            return result
        result, dataset = self._manual_query(authenticated)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error_code"], "ERR_DMS_SNAPSHOT_SCOPE_CHANGED")
        self.unavailable("ERR_DMS_SNAPSHOT_PENDING", store.read, self.endpoint, dataset, reader="sales")

    def test_separate_connection_revocation_during_capture_is_not_hidden_by_rr(self):
        for action, expected in (("revoke", "ERR_DMS_QUERY_FORBIDDEN"),
                                 ("account", "ERR_DMS_SNAPSHOT_SCOPE_CHANGED")):
            with self.subTest(action=action):
                operator = frappe.get_doc("DMS Operator", self.users[0])
                operator.can_query_dms = 1
                operator.save(ignore_permissions=True)
                frappe.db.commit()
                key = self.key(reader="sales")
                dataset = rb.query_dataset(rb.query_parameters(field="customer", query="MATCH", status="active"))
                self.publish({"ok": True, "sentinel": "old generation"},
                             dataset=dataset, reader="sales")
                frappe.db.commit()
                name = store._name(key, dataset)
                before = frappe.db.get_value(store.DT, name, ["generation", "payload"])
                def authenticated(endpoint, callback, **kwargs):
                    result = callback(query_fixture["NativeClient"](), query_fixture["adapter"]())
                    child = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--mutate",
                        self.users[0], endpoint, action], capture_output=True, text=True, timeout=20)
                    self.assertEqual(child.returncode, 0, child.stderr[-1500:])
                    self.assertEqual(child.stdout.strip(), "MUTATED_SYNTHETIC_FIXTURE")
                    return result
                result, actual_dataset = self._manual_query(authenticated)
                self.assertEqual(actual_dataset, dataset)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["error_code"], expected)
                self.assertEqual(frappe.db.get_value(store.DT, name, ["generation", "payload"]), before)
                # Registration may retain its private capacity guard row, but
                # no unrequested sales/ranking payload is collected.
                self.assertEqual(frappe.get_all(store.DT,
                    filters={"scope_key": key, "generation": ["!=", ""]}, pluck="name"), [name])


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--mutate":
        with patch.object(requests.sessions.Session, "request", lab["deny_http"]):
            lab["connect"]()
            user, endpoint, action = sys.argv[2:]
            if not (user.startswith("snapshot-") and user.endswith("@example.invalid")
                    and frappe.db.get_value("Pearnly ERP Endpoint", endpoint, "owner_user") == user):
                raise RuntimeError("Refusing a non-owned synthetic identity")
            if action == "revoke":
                doc = frappe.get_doc("DMS Operator", user)
                doc.can_query_dms = 0
            elif action == "account":
                doc = frappe.get_doc("Pearnly ERP Endpoint", endpoint)
                doc.username = "fake-concurrent-account-" + uuid.uuid4().hex[:8]
            else:
                raise RuntimeError("Unknown fixture mutation")
            doc.save(ignore_permissions=True)
            frappe.db.commit()
            frappe.destroy()
            assert not lab["HTTP_ATTEMPTS"]
            print("MUTATED_SYNTHETIC_FIXTURE")
    else:
        unittest.main(verbosity=2)
