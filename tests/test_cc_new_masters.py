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
        self.assertEqual([side for side, _ in R.NEW_MASTER_LISTS], ["suppliers", "customers", "products"])

    def test_merge_adds_only_new_codes_and_never_starts_an_unread_list(self):
        current = [{"code": "S01", "name": "old", "srv": "0"}]
        merged = R.merge_new_rows(current, [{"code": "S01", "name": "new"}, {"code": "S02", "name": "b"},
                                            {"code": "S02", "name": "b again"}])
        self.assertEqual(merged, [{"code": "S01", "name": "old", "srv": "0"}, {"code": "S02", "name": "b"}])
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
        self.assertEqual(reported["reported_customers"], [{"code": "C09", "name": "ร้านลูกค้าใหม่", "branch": "00000"}])  # 同读回净化
        self.assertEqual(reported["reported_products"], NEW["products"])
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

    def test_the_rules_see_a_just_created_party_before_the_next_read(self):
        """真机 12-04：刚新建的供应商还没读回，同名的下一张出卡前判不出；并进以后引导式照「有同名档」出题（选已有或新建）。"""
        self.read()
        fields = {"seller_name": "สยามค้าไม้ใหม่", "seller_tax": "", "seller_branch": ""}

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
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.express.push": push}), \
                mock.patch.object(package, "push", push, create=True):
            desktop.job_changed(view)
            desktop.job_changed({**view, "book_key": "not-a-book"})  # 不是 ERP 的账套键：不并、不出错
        self.assertEqual(push.job_changed.call_count, 2)
        self.assertEqual([row["code"] for row in facts.reported(facts.load(KEY))["reported_suppliers"]], ["S01", "S02"])


if __name__ == "__main__":
    unittest.main()
