"""写入前按「这张单写进的那本账套」认主档（`express.book_match`，评估 docs/work/2026-11-30-masters-match-at-write.md）。

在锁定的 Frappe 运行时里跑（候选离线车道）；不连库、不连电脑：库、请求通道、资料文件都换成替身。
- 认：编码 / 条码优先、规范化品名唯一才认，几条都像不认；客户 / 供应商按税号 + 分店唯一；仓库按名称、唯一空白仓认主仓。
- 认领：按「公司 + Express 编码」认已有的（停用的启用），没有就照落库字段补建；读回的 meta 随资料存下。
- 可信：在读、读好没取、读失败、没读过 → 等（按需发起读取）；认不出且资料旧 → 按需重读再定；读回成功仍没有 → 交回新建。
- 开始前现算（`line_items.refresh`）：主档后到也认上；人选过的行不碰；账套也没有 → 仍是新建；跨账套不串；MR.ERP 整读没完不提新建。
- 判定（`operator._intake_precheck`）：主档不可信时整张等读回，不出「新建」题。
"""
import json
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import frappe

from pearnly_erp_portal.express import book_match, masters, operator
from pearnly_erp_portal.integrations import intake, line_items
from pearnly_erp_portal.products import line_memory

BOOK = {"key": "a" * 40, "label": "TEST", "path": "D:/X/TEST", "writers": ["PC-1"]}
OTHER = {"key": "b" * 40, "label": "OTHER", "path": "D:/X/OTHER", "writers": ["PC-1"]}
DATA = {
    "units": [{"code": "01", "name": "ตัว"}],
    "products": [
        {"code": "05-ACER-52X", "name": "ซีดีรอม ACER 52X", "kind": "stock", "unit": "01", "barcode": "885000",
         "prices": ["100"]},
        {"code": "SV-1", "name": "ค่าบริการ", "kind": "non_stock", "unit": "01", "prices": []},
        {"code": "P-1", "name": "Paper", "kind": "stock", "unit": "01", "prices": []},
        {"code": "P-2", "name": "PAPER", "kind": "stock", "unit": "01", "prices": []},
    ],
    "suppliers": [{"code": "S-1", "name": "บริษัท ดิจิตอล จำกัด", "tax_id": "0105555000001", "branch": "00000"},
                  {"code": "S-2", "name": "Twin A", "tax_id": "0105555000002", "branch": "00000"},
                  {"code": "S-3", "name": "Twin B", "tax_id": "0105555000002", "branch": "00000"}],
    "customers": [],
    "warehouses": [{"code": "01", "name": "คลังหลัก"}, {"code": "02", "name": "Shop"}],
    "settings": {"mainloc": "01"},
}


class Base(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(frappe, "local", SimpleNamespace(site="t"), create=True))
        self.enterContext(patch.object(frappe, "session", SimpleNamespace(user="buyer@x"), create=True))
        self.enterContext(patch.object(frappe, "clear_messages", create=True))
        self.saved = {BOOK["key"]: time.time()}
        self.data = {BOOK["key"]: json.loads(json.dumps(DATA))}
        self.enterContext(patch("pearnly_erp_portal.express.facts.saved_at", side_effect=self.saved.get))
        self.enterContext(patch("pearnly_erp_portal.express.facts.load", side_effect=lambda key: self.data.get(key)))
        self.made, self.last, self.reachable = None, None, True
        self.enterContext(patch("pearnly_core.cc_desktop.requests.find", side_effect=lambda kind, key: self.made))
        self.enterContext(patch("pearnly_core.cc_desktop.requests.latest", side_effect=lambda kind, key: self.last))
        self.enterContext(patch("pearnly_core.cc_desktop.requests.waiting",
                                side_effect=lambda kind, key: None if self.reachable else {"reason": "offline"}))
        self.wanted = self.enterContext(patch("pearnly_core.cc_desktop.requests.wanted"))
        self.ensure = self.enterContext(patch.object(masters, "ensure"))


class Find(Base):
    def test_code_barcode_then_a_unique_normalised_name(self):
        data = book_match.data_of(BOOK)
        self.assertEqual(book_match.product_row({"code": "05-ACER-52X"}, data)[0]["code"], "05-ACER-52X")
        self.assertEqual(book_match.product_row({"barcode": "885000"}, data)[0]["code"], "05-ACER-52X")
        self.assertEqual(book_match.product_row({"description": "ซีดีรอม  ACER 52X"}, data)[0]["code"], "05-ACER-52X")

    def test_several_alike_names_are_not_picked(self):
        self.assertEqual(book_match.product_row({"description": "paper"}, book_match.data_of(BOOK)), (None, 2))

    def test_absent_is_absent(self):
        self.assertEqual(book_match.product_row({"description": "Nothing"}, book_match.data_of(BOOK)), (None, 0))

    def test_a_found_row_is_claimed_into_erp_with_its_express_code(self):
        with patch.object(masters, "claim", return_value="PRD-9") as claim, \
                patch("pearnly_erp_portal.products.service.taken", return_value=None):
            found = book_match.product({"description": "ซีดีรอม ACER 52X"}, "CO-1", BOOK)
        self.assertEqual(found, ({"product": "PRD-9", "express_non_stock": False}, 1))
        doctype, company, book, values = claim.call_args.args
        self.assertEqual((doctype, company, book["key"]), (masters.PRODUCT, "CO-1", BOOK["key"]))
        self.assertEqual((values["express_code"], values["express_company"], values["code"], values["barcode"]),
                         ("05-ACER-52X", "CO-1", "05-ACER-52X", "885000"))

    def test_a_non_stock_item_is_record_only(self):
        with patch.object(masters, "claim", return_value="PRD-S"), \
                patch("pearnly_erp_portal.products.service.taken", return_value=None):
            found = book_match.product({"description": "ค่าบริการ"}, "CO-1", BOOK)
        self.assertTrue(found[0]["express_non_stock"])


class Book(Base):
    def company(self, **values):
        row = {"name": "CO-1", "tax_id": "0105555999999", "branch": "00000", "company_name": "Z1",
               "express_enabled": 1, "mrerp_enabled": 0, **values}
        return patch.object(frappe, "db", Mock(get_value=Mock(return_value=frappe._dict(row))), create=True)

    def test_the_book_is_the_one_the_write_goes_to(self):
        with self.company(), patch("pearnly_erp_portal.express.conversation.wanted", return_value=BOOK["key"]), \
                patch("pearnly_erp_portal.express.target.pick", return_value={"book": BOOK, "reason": ""}) as pick:
            self.assertEqual(book_match.book_for("CO-1", "2021-06-15", "S-1"), BOOK)
        self.assertEqual(pick.call_args.args[1:], ("2021-06-15", BOOK["key"]))

    def test_no_express_or_mrerp_has_no_book(self):
        for values in ({"express_enabled": 0}, {"mrerp_enabled": 1}):
            with self.company(**values), patch("pearnly_erp_portal.express.target.pick") as pick:
                self.assertIsNone(book_match.book_for("CO-1"))
            pick.assert_not_called()


class Settle(Base):
    def test_fresh_facts_read_back_fine_are_ready(self):
        self.assertEqual(book_match.settle("CO-1", BOOK), book_match.READY)
        self.ensure.assert_not_called()

    def test_never_read_waits_and_asks_a_computer(self):
        self.saved.clear()
        self.assertEqual(book_match.settle("CO-1", BOOK), book_match.WAITING)
        self.ensure.assert_called_once_with("CO-1", BOOK)

    def test_a_read_in_flight_waits(self):
        self.made = {"status": "leased", "request": "R1"}
        self.assertEqual(book_match.settle("CO-1", BOOK), book_match.WAITING)
        self.wanted.assert_called_once_with(self.made)  # 自动排着的那件提到前面（D-190）

    def test_a_failed_read_is_not_an_empty_book(self):
        """11-30 云端：读成 0 条。新版桌面版缺表回失败码：不可信，等重读，不当「账套里没有」。"""
        self.last = {"status": "failed", "code": "account_tables_missing"}
        self.assertEqual(book_match.settle("CO-1", BOOK), book_match.WAITING)
        self.ensure.assert_called_once()

    def test_a_failed_read_is_asked_again_only_after_a_while(self):
        from datetime import datetime, timedelta

        now = datetime(2026, 11, 30, 21, 0)
        self.enterContext(patch("frappe.utils.now_datetime", return_value=now))
        self.last = {"status": "failed", "requested_at": now - timedelta(minutes=2)}
        self.assertEqual(book_match.settle("CO-1", BOOK), book_match.WAITING)
        self.ensure.assert_not_called()
        self.last = {"status": "failed", "requested_at": now - timedelta(minutes=11)}
        self.assertEqual(book_match.settle("CO-1", BOOK), book_match.WAITING)
        self.ensure.assert_called_once()

    def test_a_done_read_is_stored_before_deciding(self):
        self.made = {"status": "done", "request": "R1"}

        def stored(company, book):
            self.made = None

        self.ensure.side_effect = stored
        self.assertEqual(book_match.settle("CO-1", BOOK), book_match.READY)

    def test_unresolved_on_old_facts_reads_again_on_demand(self):
        self.saved[BOOK["key"]] = time.time() - book_match.FRESH - 5
        self.assertEqual(book_match.settle("CO-1", BOOK), book_match.READY)  # 都认出了：不重读
        self.assertEqual(book_match.settle("CO-1", BOOK, unresolved=True), book_match.WAITING)
        self.ensure.assert_called_once_with("CO-1", BOOK)

    def test_old_facts_without_a_computer_are_used_as_they_are(self):
        self.saved[BOOK["key"]] = time.time() - book_match.FRESH - 5
        self.reachable = False
        self.assertEqual(book_match.settle("CO-1", BOOK, unresolved=True), book_match.READY)


class Claim(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(frappe, "local", SimpleNamespace(site="t", site_path="/nonexistent"), create=True))   # 没有各本的对照（`book_records`）
        lock = MagicMock()
        self.enterContext(patch("pearnly_core.execution.state.store", return_value=lock))

    def test_an_existing_code_is_reused_and_reactivated(self):
        db = Mock(get_value=Mock(return_value=0))
        with patch.object(frappe, "db", db, create=True), patch.object(frappe, "get_doc") as get_doc, \
                patch.object(frappe, "get_all", side_effect=lambda doctype, filters=None, **kw:
                             [{"name": "PRD-1", "express_code": "X"}] if filters["express_code"] == "X" else []):
            self.assertEqual(masters.claim(masters.PRODUCT, "CO-1", BOOK, {"express_code": "X"}), "PRD-1")
        get_doc.assert_not_called()
        db.set_value.assert_called_once_with(masters.PRODUCT, "PRD-1", "is_active", 1, update_modified=False)

    def test_a_missing_one_is_built_like_the_sync_builds_it(self):
        doc = MagicMock(name="doc")
        doc.name = "PRD-NEW"
        with patch.object(frappe, "db", Mock(get_value=Mock(return_value=None)), create=True), \
                patch.object(frappe, "get_all", return_value=[]), \
                patch.object(frappe, "get_doc", return_value=doc) as get_doc:
            values = {"express_code": "X", "express_company": "CO-1", "ledger": "express", "product_name": "A",
                      "units": [{"unit_name": "box", "factor": "12"}]}
            self.assertEqual(masters.claim(masters.PRODUCT, "CO-1", BOOK, values), "PRD-NEW")
        record = get_doc.call_args.args[0]
        self.assertEqual((record["express_company"], record["express_code"], record["express_book"], record["origin"]),
                         ("CO-1", "X", "TEST", "express"))
        doc.append.assert_called_once_with("units", {"unit_name": "box", "factor_to_base": 12.0})
        self.assertTrue(doc.flags.express_sync)
        doc.insert.assert_called_once_with(ignore_permissions=True)

    def test_waiting_too_long_for_the_same_claim_is_not_an_error(self):
        from redis.exceptions import LockError

        lock = MagicMock()
        lock.lock.return_value.__enter__.side_effect = LockError("busy")
        with patch("pearnly_core.execution.state.store", return_value=lock):
            self.assertIsNone(masters.claim(masters.PRODUCT, "CO-1", BOOK, {"express_code": "X"}))

    def test_read_meta_is_kept_with_the_facts(self):
        import gzip

        content = gzip.compress(json.dumps({"products": []}).encode())
        meta = {"folder": "TEST", "rows": {"STMAS": 31}, "counts": {"products": 0}, "read_seconds": 3}
        with patch("pearnly_core.cc_desktop.requests.take", return_value=(content, meta)), \
                patch("pearnly_erp_portal.express.facts.save") as save, \
                patch("pearnly_erp_portal.express.facts.load", return_value=None), \
                patch.object(frappe, "db", Mock(get_value=Mock(return_value=None)), create=True), \
                patch.object(frappe, "cache", Mock(get_value=Mock(return_value=None)), create=True):  # 没人点「同步 Express」
            masters._land("CO-1", BOOK, {"request": "R1"}, inline=False)
        self.assertEqual(save.call_args.args[1]["read_meta"],
                         {"folder": "TEST", "rows": {"STMAS": 31}, "counts": {"products": 0}})


class RetireScope(unittest.TestCase):
    """主会话 11-30 定 A：认领自别的账套的档（express_claimed_from）不被现用账套的同步停用；落库按码认到就清空，之后照常；同步来的照旧。"""

    def run_parties(self, book_key, rows):
        current = {
            "CUS-1": frappe._dict(name="CUS-1", customer_name="One", express_code="C-1", express_claimed_from=OTHER["key"]),
            "CUS-2": frappe._dict(name="CUS-2", customer_name="Two", express_code="C-2", express_claimed_from=OTHER["key"]),
            "CUS-3": frappe._dict(name="CUS-3", customer_name="Three", express_code="C-3", express_claimed_from=None),
        }
        upserted = {}
        with patch.object(masters, "_mine", return_value=({"C-1": "CUS-1", "C-2": "CUS-2", "C-3": "CUS-3"},
                                                          ["CUS-1", "CUS-2", "CUS-3"], [], current)), \
                patch.object(masters, "_upsert", side_effect=lambda doctype, name, values, row=None:
                             upserted.__setitem__(name, values) or 1), \
                patch.object(masters, "_insert_new", return_value=0), patch.object(masters, "_rename", return_value=0), \
                patch.object(masters, "_retire", return_value=0) as retire:
            masters._parties(masters.CUSTOMER, "CO-1", "TEST", rows, masters._customer_fields, book_key=book_key)
        return upserted, retire.call_args.args[1]

    def test_a_claimed_record_is_not_retired_by_another_sets_sync(self):
        upserted, retired = self.run_parties(BOOK["key"], [])
        self.assertEqual(retired, ["CUS-3"])  # 同步来的照旧停用；认领自 OTHER 的两条不归 BOOK 管

    def test_found_by_code_in_the_landed_set_clears_the_mark_then_retires_as_usual(self):
        upserted, retired = self.run_parties(BOOK["key"], [{"code": "C-1", "name": "One", "tax_id": "", "branch": ""}])
        self.assertIsNone(upserted["CUS-1"][masters.CLAIMED_FROM])  # 现用账套里也有它：清掉，从此与同步来的一样
        self.assertEqual(retired, ["CUS-3"])
        self.assertTrue(masters._retirable(frappe._dict(express_claimed_from=None), BOOK["key"]))

    def test_the_set_it_was_claimed_from_still_retires_it(self):
        _upserted, retired = self.run_parties(OTHER["key"], [])
        self.assertEqual(retired, ["CUS-1", "CUS-2", "CUS-3"])  # 跨年度 / 同一本里没了：照旧停用

    def test_a_claim_records_the_set_it_came_from(self):
        doc = MagicMock()
        doc.name = "CUS-NEW"
        with patch.object(frappe, "local", SimpleNamespace(site="t"), create=True), \
                patch("pearnly_core.execution.state.store", return_value=MagicMock()), \
                patch.object(frappe, "db", Mock(get_value=Mock(return_value=None)), create=True), \
                patch.object(frappe, "get_all", return_value=[]), \
                patch.object(frappe, "get_doc", return_value=doc) as get_doc:
            masters.claim(masters.CUSTOMER, "CO-1", OTHER, {"express_code": "C-9", "customer_name": "Nine"})
        self.assertEqual(get_doc.call_args.args[0][masters.CLAIMED_FROM], OTHER["key"])


class Party(Base):
    def test_a_unique_tax_and_branch_is_claimed(self):
        with patch.object(book_match, "book_for", return_value=BOOK), \
                patch.object(masters, "claim", return_value="SUP-1") as claim:
            self.assertEqual(book_match.party("supplier", "CO-1", "0105555000001", "", "2021-06-15"), "SUP-1")
        values = claim.call_args.args[3]
        self.assertEqual((values["express_code"], values["tax_id"], values["express_company"]),
                         ("S-1", "0105555000001", "CO-1"))

    def test_several_with_one_tax_are_left_to_the_existing_question(self):
        with patch.object(book_match, "book_for", return_value=BOOK), patch.object(masters, "claim") as claim:
            self.assertIsNone(book_match.party("supplier", "CO-1", "0105555000002", "00000"))
        claim.assert_not_called()

    def test_another_book_is_never_searched(self):
        with patch.object(book_match, "book_for", return_value=OTHER), patch.object(masters, "claim") as claim:
            self.assertIsNone(book_match.party("supplier", "CO-1", "0105555000001", ""))
        claim.assert_not_called()


class CollectionCustomers(Base):
    """收款选客户（11-30 云端 8b 为空）：按收款写进的那本账套已读回的客户表列、认编码、取名称；没有资料照旧查 ERP。"""

    def setUp(self):
        super().setUp()
        self.data[BOOK["key"]]["customers"] = [
            {"code": "C-2", "name": "ร้าน ข้าวหอม", "tax_id": "0105555000009", "branch": "00000", "phone": "081-234-5678"},
            {"code": "C-1", "name": "Acme Rice", "tax_id": "", "branch": "", "phone": ""},
            {"code": "C 3", "name": "Spaced", "tax_id": "", "branch": "", "phone": ""}]
        from pearnly_erp_portal.collection import service

        self.service = service
        self.enterContext(patch.object(service.guard, "require"))
        self.enterContext(patch.object(service, "_company"))
        self.book_for = self.enterContext(patch.object(book_match, "book_for", return_value=BOOK))

    def test_the_list_comes_from_the_written_book(self):
        found = self.service.customers("CO-1")
        self.assertEqual(([row["code"] for row in found["items"]], found["total"]), (["C 3", "C-1", "C-2"], 3))
        self.assertEqual([row["code"] for row in self.service.customers("CO-1", "ข้าว")["items"]], ["C-2"])
        self.assertEqual([row["code"] for row in self.service.customers("CO-1", "0812345678")["items"]], ["C-2"])

    def test_codes_and_names_follow_the_same_book(self):
        self.assertEqual(self.service.customer_code("CO-1", "C-1"), "C-1")
        self.assertEqual(self.service.customer_code("CO-1", "C\xa03"), "C 3")
        self.assertEqual(self.service._customer_name("CO-1", "C-2"), "ร้าน ข้าวหอม")
        with self.assertRaises(self.service.contracts.CollectionError):
            self.service.customer_code("CO-1", "NOPE")

    def test_without_a_read_book_the_erp_ledger_customers_are_used(self):
        self.book_for.return_value = None
        with patch("pearnly_erp_portal.masters.link_search.page", return_value=([], 0)) as page:
            self.assertEqual(self.service.customers("CO-1"), {"items": [], "total": 0, "certain": False, "similar": False})
        page.assert_called_once()


class Warehouse(Base):
    def rows(self, own, others):
        return patch.object(frappe, "get_all", create=True, return_value=[frappe._dict(row) for row in [own, *others]])

    def db(self, own, code=None):
        values = {}

        def get_value(doctype, name, fields, **kw):
            if fields == "express_code":
                return code
            return frappe._dict(own)

        return patch.object(frappe, "db", Mock(get_value=Mock(side_effect=get_value),
                                                set_value=Mock(side_effect=lambda *a, **k: values.update(a=a))),
                            create=True), values

    def test_a_mapped_warehouse_keeps_its_code(self):
        patcher, _values = self.db({}, code="03")
        with patcher, patch.object(book_match, "book_for") as book_for:
            self.assertEqual(book_match.warehouse_code("WH-1"), "03")
        book_for.assert_not_called()

    def test_by_name_then_the_only_unmapped_one_is_the_main_location(self):
        own = {"name": "WH-1", "company": "CO-1", "warehouse_name": "shop", "express_code": None}
        patcher, values = self.db(own)
        with patcher, self.rows(own, []), patch.object(book_match, "book_for", return_value=BOOK):
            self.assertEqual(book_match.warehouse_code("WH-1"), "02")
        own = {**own, "warehouse_name": "Main"}
        patcher, values = self.db(own)
        with patcher, self.rows(own, []), patch.object(book_match, "book_for", return_value=BOOK):
            self.assertEqual(book_match.warehouse_code("WH-1"), "01")
        self.assertEqual(values["a"][2]["express_code"], "01")

    def test_two_unmapped_and_no_name_match_stay_unmapped(self):
        own = {"name": "WH-1", "company": "CO-1", "warehouse_name": "Back", "express_code": None}
        patcher, _values = self.db(own)
        with patcher, self.rows(own, [{"name": "WH-2", "warehouse_name": "Front", "express_code": None}]), \
                patch.object(book_match, "book_for", return_value=BOOK):
            self.assertEqual(book_match.warehouse_code("WH-1"), "")


class LatestTie(unittest.TestCase):
    """没有账套覆盖今天、期间最晚的两本并列（11-30 云端：DAT 空模板与 TEST 同为 2021）：同一个「同期几份问一次、记住」。"""

    ROW = {"name": "CO-1", "tax_id": "0105555999999", "branch": "00000"}
    DAT = {"key": "d" * 40, "label": "DAT", "path": "X/DAT", "period_start": "2021-01-01", "period_end": "2021-12-31",
           "writable": True, "writers": ["PC"]}
    TEST = {**DAT, "key": "e" * 40, "label": "TEST", "path": "X/TEST"}
    OLD = {**DAT, "key": "f" * 40, "label": "OLD", "path": "X/OLD", "period_start": "2013-01-01", "period_end": "2013-12-31"}

    def setUp(self):
        from pearnly_erp_portal.express import target

        self.target = target
        self.every = [self.DAT, self.TEST, self.OLD]
        self.chosen = None
        self.enterContext(patch.object(target, "candidates", return_value=[]))
        self.enterContext(patch.object(target, "books_of", side_effect=lambda row: list(self.every)))
        self.enterContext(patch.object(target.choices, "chosen", side_effect=lambda *a: self.chosen))
        self.enterContext(patch.object(target.choices, "years_chosen", return_value=[]))
        self.enterContext(patch.object(target.choices, "years_written", return_value=[]))

    def test_a_tie_is_asked_once_and_nothing_is_current_until_chosen(self):
        asked = self.target.masters_choice(self.ROW, "2026-11-30")
        self.assertEqual([item["code"] for item in asked["options"]], [self.DAT["key"], self.TEST["key"]])
        self.assertEqual(asked["subject"], "year:2021-01-01")
        self.assertIsNone(self.target.current(self.ROW, "2026-11-30"))  # 没选：不落库、不停用

    def test_once_chosen_that_one_is_current(self):
        self.chosen = self.TEST["key"]
        self.assertIsNone(self.target.masters_choice(self.ROW, "2026-11-30"))
        self.assertEqual(self.target.current(self.ROW, "2026-11-30")["key"], self.TEST["key"])

    def test_the_company_page_choice_is_what_current_reads(self):
        """真机复验场景（Z1）：公司页选 TEST（`masters.choose_book`）→ 记在同一个 ACCOUNT_SET 归类键下 → current 读到 TEST。"""
        store = {}
        self.target.choices.chosen.side_effect = lambda company, kind, subject, book=None: store.get((company, kind, subject))
        db = Mock(get_value=Mock(return_value=frappe._dict(self.ROW)))
        with patch.object(frappe, "db", db, create=True), patch("frappe.utils.nowdate", return_value="2026-11-30"), \
                patch.object(masters, "nowdate", return_value="2026-11-30"), patch.object(masters, "queue"), \
                patch.object(masters.push, "link_now") as linked, \
                patch.object(self.target.choices, "remember",
                             side_effect=lambda company, kind, subject, value, label="": store.__setitem__((company, kind, subject), value)):
            self.assertEqual(masters.choose_book("CO-1", self.TEST["key"]), {"state": masters.QUEUED})
        self.assertEqual(store, {("CO-1", "account_set", "year:2021-01-01"): self.TEST["key"]})
        linked.assert_called_once_with("CO-1")   # 从此算接上（D-268）
        self.assertEqual(self.target.current(self.ROW, "2026-11-30")["key"], self.TEST["key"])
        self.assertIsNone(self.target.masters_choice(self.ROW, "2026-11-30"))

    def test_a_single_latest_one_is_taken_as_before(self):
        self.every = [self.TEST, self.OLD]
        self.assertIsNone(self.target.masters_choice(self.ROW, "2026-11-30"))
        self.assertEqual(self.target.current(self.ROW, "2026-11-30")["key"], self.TEST["key"])


class ConversationPin(unittest.TestCase):
    """11-30 云端真机：对话挂的就是这家、却解析不出本对话账套时不退回按日期选（开始卡问账套、推荐现用的空模板）。"""

    def pinned(self, project, found, express):
        from pearnly_erp_portal.express import conversation

        with patch.object(conversation, "_conversation_of", return_value=(project, found)), \
                patch.object(frappe, "db", Mock(get_value=Mock(return_value=express)), create=True):
            return conversation.pinned({"name": "CO-1"}, task="TK1")

    def test_unresolved_in_its_own_conversation_is_undecided_not_by_date(self):
        self.assertEqual(self.pinned("CO-1", None, 1)["status"], "needed")
        self.assertEqual(self.pinned("CO-1", None, 1)["key"], "")

    def test_other_companies_and_companies_without_express_keep_the_date(self):
        self.assertIsNone(self.pinned("CO-2", None, 1))
        self.assertIsNone(self.pinned("CO-1", None, 0))

    def test_a_set_ledger_is_used(self):
        self.assertEqual(self.pinned("CO-1", {"status": "set", "id": "K", "label": "TEST"}, 1)["key"], "K")


class Matched(unittest.TestCase):
    def test_the_book_is_asked_only_when_erp_has_nothing(self):
        ledger = Mock(return_value=({"product": "PRD-9", "express_non_stock": False}, 1))
        with patch("pearnly_erp_portal.products.service.find", return_value=None), \
                patch("pearnly_erp_portal.masters.selection.match_product", return_value=(None, 0)):
            self.assertEqual(line_memory.matched({"description": "A"}, "CO-1", "purchase", ledger)[0]["product"], "PRD-9")
        with patch("pearnly_erp_portal.products.service.find", return_value=None), \
                patch("pearnly_erp_portal.masters.selection.match_product", return_value=(None, 2)):
            self.assertEqual(line_memory.matched({"description": "A"}, "CO-1", "purchase", ledger), (None, 2))
        ledger.assert_called_once()


def _doc(lines, **values):
    result = {"doc_date": "2021-06-15", "supplier_name": "ดิจิตอล",
              "lines": [{"description": "ซีดีรอม ACER 52X"}, {"description": "Brand new thing"}]}
    return SimpleNamespace(name="LI-1", company="CO-1", direction="purchase", session_id="S-1", party="",
                           line_choices=json.dumps({"lines": lines, "warehouse": None}), result=json.dumps(result),
                           **values)


OPEN = {"item_type": "goods", "product": None, "decided": False, "new": False}


class Refresh(Base):
    def setUp(self):
        super().setUp()
        self.stored = {}
        self.enterContext(patch.object(line_items, "_save_choices", side_effect=self.stored.__setitem__))
        self.enterContext(patch.object(line_items, "_stored", side_effect=lambda name: json.dumps(self.stored.get(name))))
        self.enterContext(patch.object(line_items, "_party", return_value=("", "ดิจิตอล")))
        self.enterContext(patch.object(line_items, "_place"))
        self.enterContext(patch.object(book_match, "mrerp_waiting", return_value=False))
        self.enterContext(patch.object(line_items, "_book", return_value=BOOK))
        self.enterContext(patch.object(frappe, "db", Mock(get_value=Mock(side_effect=self.get_value)), create=True))
        self.enterContext(patch("pearnly_erp_portal.products.rewritten.in_old", return_value=set()))   # 没有改过名的物料
        self.enterContext(patch.object(line_memory, "remembered", return_value=None))
        self.enterContext(patch.object(line_memory, "agreed", return_value=None))
        self.enterContext(patch("pearnly_erp_portal.products.service.find", return_value=None))
        self.enterContext(patch("pearnly_erp_portal.products.service.taken", return_value=None))
        self.enterContext(patch("pearnly_erp_portal.masters.selection.match_product", return_value=(None, 0)))
        self.enterContext(patch.object(masters, "claim", side_effect=lambda doctype, company, book, values:
                                       "PRD-" + values["express_code"]))

    def get_value(self, doctype, name, *args, **kwargs):
        if doctype == intake.DOCTYPE:
            return json.dumps(self.current)
        return None

    def run_refresh(self, lines):
        self.current = {"lines": lines, "warehouse": None}
        doc = _doc(lines)
        return line_items.refresh(doc), self.stored.get("LI-1")

    def test_in_the_book_not_in_erp_is_not_offered_as_new(self):
        waiting, saved = self.run_refresh([dict(OPEN), dict(OPEN)])
        self.assertEqual(waiting, "")  # 第二行账套里也没有（资料刚读回）：照旧交回新建
        self.assertEqual(saved["lines"][0], {**OPEN, "product": "PRD-05-ACER-52X", "decided": True})
        self.assertFalse(saved["lines"][1]["decided"])

    def test_a_remembered_item_that_became_another_one_leaves_the_line_open(self):
        """D-271：记住的物料早被改写成另一件：识别时、写入前再认时都不定，等人选；账套里认不认得出这个名称，照没见过的品名一样等读回。"""
        doc = _doc([])
        with patch.object(line_memory, "remembered", return_value={"product": "PRD-OLD", "item_type": "goods"}), \
                patch.object(line_memory, "_answers", return_value=[]), \
                patch("pearnly_erp_portal.products.rewritten.find", side_effect=lambda pairs: (set(pairs), "2026-12-30 20:00:00")):
            lines = line_items.prepare(doc, {**json.loads(doc.result), "lines": [{"description": "ซีดีรอม ACER 52X"}, "?"]})["lines"]
            self.assertEqual(lines, [{**OPEN, "namesake": "", "was": "PRD-OLD"}, None])
            waiting, saved = self.run_refresh(lines)
            self.assertEqual((waiting, saved["lines"]), ("", lines))
            self.saved[BOOK["key"]] = time.time() - book_match.FRESH - 5
            self.assertEqual(self.run_refresh(lines)[0], book_match.READING)

    def test_only_what_a_person_answered_is_handed_in_as_chosen(self):
        """题上答的、LINE 同一批沿用的答案，交单时带「人选的」记号（D-271，入账那一头没有记号的可疑物料不收）；自动带出的不带。"""
        with patch.object(line_items, "remember_express_items"), patch.object(line_items, "_subjects", return_value=["K1", "K2"]):
            doc = _doc([{**OPEN, "decided": True, "product": "PRD-1"}, dict(OPEN)])
            line_items._set_rows(doc, {}, [1], item_type="goods", product="PRD-2", new=False)
            rows = [{"description": "ซีดีรอม ACER 52X", "product": "PRD-1"}, {"description": "Brand new thing", "product": "PRD-2"},
                    {"description": "Brand new thing", "product": "PRD-9"}]
            line_items.mark_chosen(doc, rows)
            self.assertEqual([row.get(line_memory.CHOSEN) for row in rows], [None, 1, None])
            doc = _doc([dict(OPEN), dict(OPEN)])
            line_items.adopt(doc, {line_items.BATCH_ITEMS: {"K1": {"item_type": "goods", "product": None, "new": True}}})
            self.assertTrue(line_items.choices_of(doc)["lines"][0][line_items.PICKED])

    def test_a_ticket_read_before_the_upgrade_is_asked_about_again(self):
        """D-271：升级前识别、还没提交的票，自动带出的物料早被改写成另一件：写入前再认时改回没定，人答过的不动；只看的那一次不写。"""
        auto, told = ({**OPEN, "decided": True, "product": "PRD-OLD", **more} for more in ({}, {line_items.PICKED: True}))
        reopened = {**auto, "product": None, "decided": False, "was": "PRD-OLD", "namesake": ""}
        with patch("pearnly_erp_portal.products.rewritten.in_old", side_effect=lambda doc, pairs: {("ซีดีรอม ACER 52X", "PRD-OLD")} & set(pairs)), \
                patch.object(line_items, "_rematch", return_value=False):
            _waiting, saved = self.run_refresh([dict(auto), dict(told)])
            self.assertEqual(saved["lines"], [reopened, told])
            self.stored.clear()
            self.current = {"lines": [dict(told)], "warehouse": None}   # 卡上刚答的：不盖
            line_items.refresh(_doc([dict(auto)]))
            self.assertEqual(self.stored["LI-1"]["lines"], [told])
            self.stored.clear()
            with patch("pearnly_core.write_precheck.peek.active", return_value=True):
                doc = _doc([dict(auto)])
                line_items.refresh(doc)
            self.assertEqual((self.stored, line_items.choices_of(doc)["lines"]), ({}, [reopened]))

    def test_line_offers_the_item_remembered_before(self):
        """D-271：LINE 按行问时也列原来记住的那件，按钮写它现在的名称；点了就是它，算人答的。"""
        row = {**OPEN, "namesake": "", "was": "PRD-OLD"}
        doc = _doc([row])
        frappe.db.get_value.side_effect = lambda doctype, name, field=None, *a, **k: "ยางลบ" if field == "product_name" else frappe._dict()
        with patch.object(line_items, "_recommended", return_value={}), patch.object(line_items, "_", side_effect=lambda text: text):
            asked = line_items._question(doc, {"step": "row", "i": 0, "q": "Q", "intake": "LI-1"})
        button = [item["action"] for item in asked["quickReply"]["items"] if "v=was" in item["action"]["data"]][0]
        self.assertEqual(button["label"], "ยางลบ")
        payload = {line_items.ASKING: {"step": "row", "i": 0, "q": "Q", "intake": "LI-1"}}
        with patch.object(line_items, "_current", return_value=(payload, doc)), patch.object(line_items, "_advance") as after, \
                patch.object(line_items, "remember_express_items"), patch.object(line_items, "_subjects", return_value=["K1"]):
            line_items.answer("U", "u", button["data"], "T")
        after.assert_called_once()
        chosen = line_items.choices_of(doc)["lines"][0]
        self.assertEqual((chosen["product"], chosen["decided"], chosen[line_items.PICKED]), ("PRD-OLD", True, True))
        self.assertIsNone(line_items.offered_before({**row, "namesake": "PRD-NEW"}))   # 有可推荐的就不列

    def test_masters_arriving_later_are_matched_at_the_next_check(self):
        self.saved.clear()
        waiting, saved = self.run_refresh([dict(OPEN)])
        self.assertEqual((waiting, saved), (book_match.READING, None))  # 没读回：等，不提新建
        self.saved[BOOK["key"]] = time.time()
        waiting, saved = self.run_refresh([dict(OPEN)])
        self.assertEqual((waiting, saved["lines"][0]["product"]), ("", "PRD-05-ACER-52X"))

    def test_a_read_in_flight_does_not_hold_back_a_row_the_facts_already_know(self):
        self.made = {"status": "leased", "request": "R1"}
        waiting, saved = self.run_refresh([dict(OPEN)])
        self.assertEqual((waiting, saved["lines"][0]["product"]), ("", "PRD-05-ACER-52X"))
        waiting, _saved = self.run_refresh([dict(OPEN), dict(OPEN)])
        self.assertEqual(waiting, book_match.READING)  # 第二行认不出、又在读：等读回再定，不提新建

    def test_rows_found_are_kept_even_while_waiting_for_the_rest(self):
        self.saved[BOOK["key"]] = time.time() - book_match.FRESH - 5
        waiting, saved = self.run_refresh([dict(OPEN), dict(OPEN)])
        self.assertEqual((waiting, saved["lines"][0]["product"]), (book_match.READING, "PRD-05-ACER-52X"))

    def test_a_row_the_user_chose_is_left_alone(self):
        mine = {"item_type": "goods", "product": None, "decided": True, "new": True}  # 第一行账套里有，但人已选了新建
        waiting, saved = self.run_refresh([mine, dict(OPEN)])
        self.assertEqual((waiting, saved), ("", None))  # 不重认、不写回

    def test_a_card_answer_arriving_meanwhile_wins(self):
        """写回前加锁重读：人刚在卡上定了这一行（新建），认出的不盖它。"""
        lines = [dict(OPEN)]
        self.current = {"lines": [{**OPEN, "decided": True, "new": True}], "warehouse": None}
        line_items.refresh(_doc(lines))
        self.assertTrue(self.stored["LI-1"]["lines"][0]["new"])

    def test_old_facts_and_still_unknown_reads_again_before_offering_new(self):
        self.saved[BOOK["key"]] = time.time() - book_match.FRESH - 5
        waiting, _saved = self.run_refresh([dict(OPEN), dict(OPEN)])
        self.assertEqual(waiting, book_match.READING)
        self.ensure.assert_called_once_with("CO-1", BOOK)

    def test_another_book_does_not_leak_in(self):
        with patch.object(line_items, "_book", return_value=OTHER):
            self.saved[OTHER["key"]] = time.time()
            self.data[OTHER["key"]] = {"products": []}
            waiting, saved = self.run_refresh([dict(OPEN)])
        self.assertEqual((waiting, saved), ("", None))  # 本单账套里没有：不去别的账套找，照旧新建

    def test_mrerp_still_reading_waits(self):
        with patch.object(book_match, "mrerp_waiting", return_value=True):
            waiting, saved = self.run_refresh([dict(OPEN)])
        self.assertEqual((waiting, saved), (book_match.MRERP_READING, None))

    def test_nothing_open_does_nothing(self):
        with patch.object(book_match, "settle") as settle:
            self.assertEqual(self.run_refresh([{**OPEN, "decided": True, "product": "P"}]), ("", None))
        settle.assert_not_called()


class Precheck(unittest.TestCase):
    def test_while_the_masters_are_not_trusted_the_record_waits_and_new_is_not_offered(self):
        row = SimpleNamespace(name="LI-1", source="cc", sent_by="buyer@x", company="CO-1", direction="purchase",
                              status="ready", purchase=None, sales_document=None)
        doc = _doc([dict(OPEN)], is_paid=1, payment_method="cash")
        with patch.object(operator, "_intake", return_value=row), \
                patch.object(frappe, "get_doc", return_value=doc), \
                patch.object(line_items, "refresh", return_value=book_match.READING), \
                patch.object(operator, "intake_found") as found, \
                patch.object(operator, "intake_items", return_value=[]), \
                patch.object(operator, "written_twin", return_value={}), \
                patch.object(operator, "_", side_effect=lambda text: text):
            result = operator._intake_precheck("CO-1", "I:LI-1")
        found.assert_not_called()
        self.assertEqual((result["state"], result["reason"]), ("waiting", book_match.READING))
        self.assertEqual(result["precheck"]["state"], "waiting")
        self.assertNotIn("items", result["precheck"])


if __name__ == "__main__":
    unittest.main()
