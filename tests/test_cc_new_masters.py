"""写成回执带回的新建主档行（CC 桌面版 ``meta.new_masters``，12-05）在服务端并进账套资料的目录：同名 / 相似判定不等定时读回。

- 共用层纯规则（`cc_desktop.wire.report_rules`）：净化只留带编码的目录行；合并按编码、已有的码不动（读回为准）、没读过的目录不建、
  同一份回执再来幂等；
- ERP 账套资料（`express.facts`）：并进的行另存一键，只在换成 ``reported_*`` 时并进；下一次读回整份存下就换掉、不重复；共用通道的
  视图（`cc_desktop.jobs.view`）带出净化后的行，ERP 收回执处（`express.desktop.job_changed`）并进；并进后写账规则立刻看得到。
Cowork 池那一侧在 `test_cowork_express_account_sets.py`（同一份内存替身）。
"""
import json
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "apps/pearnly_core"), str(ROOT / "apps/pearnly_erp_portal")]

import cc_desktop_fake as fake  # noqa: E402

frappe = fake.install()

from pearnly_core.cc_desktop import jobs  # noqa: E402
from pearnly_core.cc_desktop.wire import report_rules as R  # noqa: E402
from pearnly_core.express_rules.push import choices as C  # noqa: E402
from pearnly_erp_portal.express import desktop, facts  # noqa: E402

KEY = "a" * 40
SUPPLIERS = [{"code": "S01", "name": "สยามค้าไม้", "tax_id": "0105555000011", "branch": "00000", "srv": "0"}]
NEW = {"suppliers": [{"code": "S02", "name": "สยามค้าไม้ใหม่", "tax_id": "0105555000099", "branch": "00003"}],
       "customers": [{"code": "C09", "name": "ร้านลูกค้าใหม่", "tax_id": "", "branch": "00000"}],
       "products": [{"code": "P9", "name": "น้ำแข็งใหม่", "kind": "stock"}]}


class Rules(unittest.TestCase):
    def test_only_coded_catalog_rows_survive(self):
        raw = {"suppliers": [{"code": "S1", "name": "A", "tax_id": "1", "branch": "00000", "x": "drop"}, {"name": "no code"}],
               "products": "bad", "other": [{"code": "Z"}]}
        self.assertEqual(R.sanitize_new_masters(raw),
                         {"suppliers": [{"code": "S1", "name": "A", "tax_id": "1", "branch": "00000"}]})
        self.assertEqual(R.sanitize_new_masters(None), {})
        self.assertEqual([side for side, _ in R.NEW_MASTER_LISTS], ["suppliers", "customers", "products", "units"])

    def test_merge_adds_only_new_codes_and_never_starts_an_unread_list(self):
        current = [{"code": "S01", "name": "old", "srv": "0"}]
        merged = R.merge_new_rows(current, [{"code": "S01", "name": "new"}, {"code": "S02", "name": "b"},
                                            {"code": "S02", "name": "b again"}])
        # 追加的行带「回执并进」的标（人选新建时算否掉的候选不算它，12-05）；读回的那一行不动、不带标
        self.assertEqual(merged, [{"code": "S01", "name": "old", "srv": "0"}, {"code": "S02", "name": "b", "written": "1"}])
        self.assertEqual(R.WRITTEN_ROW, "written")
        self.assertIsNone(R.merge_new_rows(merged, [{"code": "S02", "name": "b"}]))  # 同一份再来：没有要加的
        self.assertIsNone(R.merge_new_rows(None, [{"code": "S02"}]))  # 没读过：不建
        self.assertEqual(current, [{"code": "S01", "name": "old", "srv": "0"}])  # 不改传入的


class ErpFacts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        fake.reset(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def read(self, suppliers=SUPPLIERS, **extra):
        facts.save(KEY, {"version": 2, "customers": [], "suppliers": suppliers, "products": [], "departments": [], **extra})

    def test_new_rows_reach_the_reported_catalog_once(self):
        self.read()
        self.assertEqual(facts.add_new_masters(KEY, NEW), 3)
        self.assertEqual(facts.add_new_masters(KEY, NEW), 0)  # 回执重发：幂等
        reported = facts.reported(facts.load(KEY))
        self.assertEqual([row["code"] for row in reported["reported_suppliers"]], ["S01", "S02"])
        self.assertEqual(reported["reported_suppliers"][0]["srv"], "0")  # 读回的那一行不动
        self.assertEqual(reported["reported_customers"], [{"code": "C09", "name": "ร้านลูกค้าใหม่", "branch": "00000",
                                                           "written": "1"}])  # 同读回净化，带「回执并进」的标
        self.assertEqual(reported["reported_products"], [{**row, "written": "1"} for row in NEW["products"]])
        self.assertEqual(facts.load(KEY)["suppliers"], SUPPLIERS)  # 落进 ERP 主档用的读回那几张不变

    def test_the_next_routine_read_replaces_them_without_duplicates(self):
        self.read()
        facts.add_new_masters(KEY, NEW)
        self.read(suppliers=SUPPLIERS + [{"code": "S02", "name": "สยามค้าไม้ใหม่", "tax_id": "0105555000099",
                                          "branch": "00003", "srv": "0"}])
        reported = facts.reported(facts.load(KEY))
        self.assertEqual([row["code"] for row in reported["reported_suppliers"]], ["S01", "S02"])
        self.assertEqual(reported["reported_suppliers"][1]["srv"], "0")  # 读回为准
        self.assertNotIn(facts.WRITTEN, facts.load(KEY))

    def test_an_unread_book_or_list_is_left_alone(self):
        self.assertEqual(facts.add_new_masters(KEY, NEW), 0)
        self.assertIsNone(facts.load(KEY))
        facts.save(KEY, {"customers": [], "products": []})  # 旧版不报供应商
        self.assertEqual(facts.add_new_masters(KEY, NEW), 2)
        self.assertEqual(facts.reported(facts.load(KEY))["reported_suppliers"], [])

    def test_a_chart_the_old_desktop_cut_is_marked(self):
        """审查 12-22：ERP 的科目表与 Cowork 出自同一个探读（3000 条就停），没报全也要认得出，记过的科目不当成已删。"""
        for count, extra, cut in ((3000, {}, True), (2999, {}, False), (3000, {"accounts_truncated": False}, False)):
            found = facts.reported({"facts": {"accounts": [{"code": str(n)} for n in range(count)], **extra}})
            self.assertEqual(found["reported_accounts_incomplete"], cut)
            self.assertEqual(C.incomplete(found, "reported_accounts"), cut)

    def test_the_rules_see_a_just_created_party_before_the_next_read(self):
        """真机 12-04：刚新建的供应商还没读回，同名的下一张出卡前判不出；并进以后引导式照「有同名档」出题（选已有或新建）。"""
        self.read()
        # 名称相近、不完全相同（完全同名桌面版直接用那条档、规则不问，`choices.suspected_duplicates`）
        fields = {"seller_name": "สยามค้าไม้ใหม", "seller_tax": "", "seller_branch": ""}

        def needed():
            config = facts.reported(facts.load(KEY))
            found = C.resolve(fields, direction="purchase", posting_kind=None, config=config, remembered={}, guided=True)
            return [item for item in found["needed"] if item["kind"] == "party"]

        self.assertEqual(needed(), [])
        facts.add_new_masters(KEY, NEW)
        party, = needed()
        self.assertEqual([option["code"] for option in party["options"]], ["S02", C.NEW])

    def test_the_channel_view_carries_the_rows_and_erp_merges_them_on_the_receipt(self):
        self.read()
        meta = {"party_code": "S02", R.NEW_MASTERS_META: {**NEW, "products": [{"code": "P9", "name": "x", "kind": "stock",
                                                                               "junk": "1"}]}}
        view = jobs.view({"name": "J1", "book_key": KEY, "status": "success", "meta_json": json.dumps(meta)})
        self.assertEqual(view["new_masters"]["products"], [{"code": "P9", "name": "x", "kind": "stock"}])
        self.assertEqual(jobs.view({"name": "J0", "meta_json": "{}"})["new_masters"], {})  # 旧版不报
        import pearnly_erp_portal.express as package

        push = types.SimpleNamespace(job_changed=mock.Mock())
        logged = mock.Mock()
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.express.push": push}), \
                mock.patch.object(package, "push", push, create=True), \
                mock.patch.object(frappe, "log_error", logged, create=True), \
                mock.patch.object(frappe, "get_traceback", lambda: "trace", create=True):
            desktop.job_changed(view)
            self.assertEqual(logged.call_count, 0)
            desktop.job_changed({**view, "book_key": "not-a-book"})  # 不是 ERP 的账套键：不并、记日志，回执照常
            self.assertEqual(logged.call_count, 1)
            # 并目录出任何错（不只 ValueError）都只记日志，不挡回执本身（12-05）
            with mock.patch.object(facts, "add_new_masters", side_effect=OSError("disk")):
                desktop.job_changed(view)
            self.assertEqual(logged.call_count, 2)
            # 数据库冲突照常往外交给整笔重来
            with mock.patch.object(facts, "add_new_masters", side_effect=frappe.QueryDeadlockError()):
                with self.assertRaises(frappe.QueryDeadlockError):
                    desktop.job_changed(view)
        self.assertEqual(push.job_changed.call_count, 3)
        self.assertEqual([row["code"] for row in facts.reported(facts.load(KEY))["reported_suppliers"]], ["S01", "S02"])

    def test_receipt_meta_drops_new_masters_rather_than_losing_the_whole_meta(self):
        """ERP 存回执 meta 有长度上限，超了截断成坏 JSON 整份读不出：新建主档行先净化限量，整份仍超长就先去掉它（12-05）。"""
        rows = [{"code": f"P{n}", "name": "ก" * 190, "kind": "stock", "junk": "x"} for n in range(600)]
        meta = {"party_code": "S1", "line_codes": [{"seq": 1, "code": "P0"}], R.NEW_MASTERS_META: {"products": rows}}
        with mock.patch.object(jobs, "META_JSON_LIMIT", 60000):
            stored = json.loads(jobs._meta_json(meta))
        self.assertNotIn(R.NEW_MASTERS_META, stored)
        self.assertEqual((stored["party_code"], stored["line_codes"]), ("S1", [{"seq": 1, "code": "P0"}]))
        stored = json.loads(jobs._meta_json(meta))  # 默认上限放得下：净化、限 500 行
        self.assertEqual(len(stored[R.NEW_MASTERS_META]["products"]), R.MAX_NEW_MASTERS)
        self.assertNotIn("junk", stored[R.NEW_MASTERS_META]["products"][0])
        self.assertNotIn(R.NEW_MASTERS_META, json.loads(jobs._meta_json({R.NEW_MASTERS_META: {"products": [{"name": "x"}]}})))
        self.assertEqual(json.loads(jobs._meta_json({"a": 1})), {"a": 1})


class RejectedParties(unittest.TestCase):
    """人选「新建」对方时随对方块带上人否掉的候选（``rejected_codes``，12-05）：CC 桌面版确认新建找「已建的这一条」时不认它们。"""

    READ = [{"code": "S01", "name": "บริษัท สยามค้าไม้ จำกัด", "tax_id": "0105555000011", "branch": "00000"},
            {"code": "S05", "name": "สยามค้าไม้", "tax_id": "0105555000011", "branch": "00003"},
            {"code": "N01", "name": "ร้านไม่มีเลข", "tax_id": "", "branch": "00000"},
            {"code": "N02", "name": "ร้าน ไม่มี เลข", "tax_id": "0105555000077", "branch": "00000"}]

    def test_candidates_are_the_read_rows_of_the_same_identity(self):
        self.assertEqual(C.rejected_parties(self.READ, "0105555000011", "อะไรก็ได้"), ["S01", "S05"])
        self.assertEqual(C.rejected_parties(self.READ, "", "ร้านไม่มีเลข"), ["N01", "N02"])
        self.assertEqual(C.rejected_parties(self.READ, "0105555000099", "สยามค้าไม้"), [])
        self.assertEqual(C.rejected_parties(None, "0105555000011", "x"), [])  # 目录没读过：电脑按最低限度规则

    def test_rows_merged_from_a_receipt_are_not_rejected(self):
        """回执并进来的行（带标）是人选新建之后才建的：同一对方第二张要认它，不算否掉的。"""
        merged = R.merge_new_rows(self.READ, [{"code": "S09", "name": "สยามค้าไม้", "tax_id": "0105555000011",
                                               "branch": "00000"}])
        self.assertEqual(C.rejected_parties(merged, "0105555000011", "สยามค้าไม้"), ["S01", "S05"])
        facts.save(KEY, {"suppliers": self.READ, "customers": [], "products": []})
        facts.add_new_masters(KEY, {"suppliers": [{"code": "S09", "name": "สยามค้าไม้", "tax_id": "0105555000011",
                                                   "branch": "00000"}]})
        reported = facts.reported(facts.load(KEY))["reported_suppliers"]
        self.assertEqual([row["code"] for row in reported], ["S01", "S05", "N01", "N02", "S09"])
        self.assertEqual(C.rejected_parties(reported, "0105555000011", "x"), ["S01", "S05"])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        fake.reset(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_new_party_block_carries_them(self):
        payload = {"direction": "purchase", "supplier": {"code": "", "name": "สยามค้าไม้", "tax_id": "0105555000011",
                                                         "supplier_new": True}}
        C.apply_to_payload(payload, {"party": C.NEW}, self.READ)
        self.assertEqual(payload["supplier"]["rejected_codes"], ["S01", "S05"])
        self.assertTrue(payload["supplier"]["confirmed_new"])
        # 选了现成档不带；没有候选不带这一键（载荷与以前逐字相同）
        chosen = {"direction": "purchase", "supplier": {"code": "", "name": "x", "tax_id": "0105555000011"}}
        C.apply_to_payload(chosen, {"party": "S01"}, self.READ)
        self.assertNotIn("rejected_codes", chosen["supplier"])
        fresh = {"direction": "sales", "customer": {"code": "", "name": "ใหม่จริง", "tax_id": ""}}
        C.apply_to_payload(fresh, {"party": C.NEW}, self.READ)
        self.assertNotIn("rejected_codes", fresh["customer"])

    def test_both_mappers_hand_the_catalog_over(self):
        """进项、销项映射器都按这份账套已上报的对方档目录带（ERP 与 Cowork 共用映射器，两边一起带）。"""
        from datetime import date

        from pearnly_core.express_rules.push.mapper import build_express_payload
        from pearnly_core.express_rules.push.sales_mapper import build_express_sales_payload

        history = {"id": "h1", "invoice_date": "2026-01-15", "invoice_no": "INV-1", "total_amount": "1070.00",
                   "fields": {"seller_name": "สยามค้าไม้", "seller_tax": "0105555000011", "subtotal": "1000.00",
                              "vat": "70.00", "invoice_number": "INV-1", "buyer_name": "ร้านไม่มีเลข", "buyer_tax": "",
                              "items": [{"name": "ไม้", "qty": "1", "price": "1000", "subtotal": "1000.00"}]}}
        config = {"account_set": "DATAT", "fallback_acc": "51-03-00-00", "vat_input_acc": "11-05-04-01",
                  "ap_acc": "21-02-01-00", "revenue_acc": "41-01-00-00", "vat_output_acc": "11-05-04-02",
                  "ar_acc": "11-02-01-00", "reported_suppliers": self.READ, "reported_customers": self.READ,
                  "choices": {"party": C.NEW}}
        bought = build_express_payload(history, config=config, today=date(2026, 9, 21))
        self.assertTrue(bought.ok, bought.reason)
        self.assertEqual(bought.payload["supplier"]["rejected_codes"], ["S01", "S05"])
        sold = build_express_sales_payload(history, config=config, today=date(2026, 9, 21))
        self.assertTrue(sold.ok, sold.reason)
        self.assertEqual(sold.payload["customer"]["rejected_codes"], ["N01", "N02"])


if __name__ == "__main__":
    unittest.main()
