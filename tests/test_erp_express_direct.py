"""ERP 当前台、Express 当账本，CC 桌面版直连 ERP（ADR-025）：ERP 这一侧不连库的检查（共用通道的表用内存替身）。

- ERP 单 → 写账规则读的票面（`express.contracts.checked` / `pages`）：方向、现 / 赊、对方档码、逐行存货码与仓库、货 / 服务；
- 准备载荷（`express.prepare`）走共用的 Express 写账规则（`pearnly_core.express_rules`，与 Cowork 推送同一份）：采购未付 RR、
  销售已收 HS，对方档 / 存货照码写、带仓库的载荷 4、分录借贷平；
- 停下的几种：本公司没有账套、主档还没读过（请电脑读一次）、同期两份账套（在 ERP 里选一次、记住复用）、服务类进项要选费用科目；
- 写账规则的按码直落：票面给了对方档码就不问，明细行给了存货码 / 仓库码就照码写，OCR 的票行为不变；
- ERP 侧主档落库与库存对齐的纯规则。
"""
from decimal import Decimal
import contextlib
import json
import pathlib
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "apps/pearnly_core"), str(ROOT / "apps/pearnly_erp_portal")]

import cc_desktop_fake as fake  # noqa: E402

frappe = fake.install()

from pearnly_core.cc_desktop import books, contracts as channel  # noqa: E402
from pearnly_core.express_rules.push import choices as C  # noqa: E402
from pearnly_core.express_rules.push import common  # noqa: E402
from pearnly_erp_portal.express import choices, contracts as E, facts, prepare  # noqa: E402

OWN, SUPPLIER = "0105551234567", "0105536080112"
OWN_TAX = "0105549038811"
PATH = r"C:\PearnlyExpress\70EXP\T9NIEX12"
MAPPING = {"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
           "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}
ACCOUNTS = [{"code": code, "name": code, "type": code[0]} for code in
            ("11-01-01-00", "11-02-01-00", "11-04-01-00", "52-08-00-00", *MAPPING.values())]
SUPPLIERS = [{"code": "B004", "name": "BANGCHAK", "tax_id": SUPPLIER, "branch": "00000"},
             {"code": "B005", "name": "BANGCHAK (สาขา 2)", "tax_id": SUPPLIER, "branch": "00000"}]
CUSTOMERS = [{"code": "C01", "name": "ร้านป้าแดง", "tax_id": "", "branch": "00000"}]
PRODUCTS = [{"code": "ICE-01", "name": "น้ำแข็งแพ็ค", "kind": "stock"}, {"code": "ICE-02", "name": "อื่น", "kind": "stock"}]


def doc(**override):
    body = {"version": 1, "ref": "PUR-2026-00012@20261023101010000000", "direction": "purchase", "date": "2026-10-20",
            "number": "IV-889", "company": {"tax_id": OWN, "branch": "00012"}, "paid": False, "has_vat": True,
            # 同税号两个供应商档（B004 / B005）：单上的码是网页表单里人选的（``picked``，`push.form_document`）才算这张票的答案；
            # 存下的单上挂着的码不算（12-14，旧单可能是旧规则挂的），见 `PinnedCodes`
            "currency": "THB", "party": {"code": "B004", "name": "BANGCHAK", "tax_id": SUPPLIER, "branch": "00000",
                                         "picked": True},
            "subtotal": "300.00", "vat": "21.00", "total": "321.00",
            "items": [{"name": "น้ำแข็งแพ็ค", "code": "ICE-01", "unit": "ถุง", "qty": "10", "price": "20", "amount": "200.00",
                       "loccod": "02", "stock": True},
                      {"name": "น้ำแข็งอื่น", "code": "ICE-02", "unit": "ถุง", "qty": "5", "price": "20", "amount": "100.00",
                       "loccod": "02", "stock": True}]}
    body.update(override)
    return body


def book(path=PATH, uid="vsn:1/2", start="2026-01-01", end="2026-12-31"):
    return {"code": "T9", "name": "นิภา", "company": "นิภา เอ็กเช้นจ์", "tax_id": OWN, "branch": "00012", "path": path,
            "root": r"C:\PearnlyExpress\70EXP", "row": 3, "writable": True, "uid": uid, "period_start": start,
            "period_end": end, "mapping": MAPPING}


COMPANY = {"name": "CO-00001", "company_name": "นิภา", "tax_id": OWN, "branch": "00012"}


def the_book() -> str:
    """只报了一本账套的场景：那一本的键（答案都记在某一本名下，12-29）。"""
    key, = {row["book_key"] for row in fake.STATE.db.table(books.BOOK).values()}
    return key


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        fake.reset(self.tmp.name)
        frappe.session.user = "staff@x"
        self.reads = []

    def tearDown(self):
        self.tmp.cleanup()

    def computer(self, rows):
        books.replace("PCD-0123456789abcdef0123", rows, None)
        return [channel.book_key(channel.book_identity(row["path"], row["uid"])) for row in rows]

    def masters(self, key, **extra):
        data = {"version": 2, "customers": CUSTOMERS, "suppliers": SUPPLIERS, "products": PRODUCTS,
                "departments": [], "warehouses": [{"code": code, "name": code} for code in ("01", "02")], "facts": {"accounts": ACCOUNTS, "mapping": MAPPING,
                                             "catalog": {"isacc_candidates": []}}}
        data.update(extra)
        facts.save(key, data)

    def prepare(self, body):
        return prepare.prepare(body, COMPANY, lambda company, chosen: self.reads.append(chosen["key"]))


class Prepare(Base):
    def test_a_pack_unit_carries_the_erp_factor_and_needs_a_cc_desktop_that_knows_it(self):
        """验收 10-25：包装单位按 1 写进 Express。ERP 单据行带上自己的换算率，载荷盖 7（1.12.3 测试包认 6 却没有换算，诚实拒收）。"""
        key, = self.computer([book()])
        self.masters(key)
        body = doc()
        body["items"][0].update(unit="ลัง", qty="1", factor="12")
        payload = self.prepare(body)["payload"]
        self.assertEqual([(item.get("unit"), item.get("qty"), item.get("factor")) for item in payload["items"]],
                         [("ลัง", "1.00", "12"), ("ถุง", "5.00", None)])
        self.assertEqual(payload["payload_version"], 7)

    def test_a_new_item_with_a_pack_set_in_the_erp_is_handed_over_in_its_base_unit(self):
        """12-23 D-61：电脑新建物料只认行上的单位、系数写 1，按箱交会建成以箱为库存单位、结存 2。换成基本单位的数量，行金额不变。"""
        key, = self.computer([book()])
        units = [{"code": "กล", "name": "กล่อง"}, {"code": "อน", "name": "อัน"}]
        ready = {"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": [{"code": "ST01", "desc": "Stock", "fit": True}]}}
        self.masters(key, units=units, facts=ready)
        for direction in ("purchase", "sales"):
            with self.subTest(direction=direction):
                body = doc(**({"direction": "sales", "party": {"code": "C01", "name": "ร้านป้าแดง", "tax_id": "", "branch": ""}}
                              if direction == "sales" else {}))
                amount = body["items"][0]["amount"]
                body["items"][0].update(name="Pack item", code="", unit="กล่อง", qty="2", factor="0.3333",
                                        stock_pack={"unit": "อัน", "factor": "0.3333"})
                for need in self.prepare(body).get("needed") or []:
                    if need["kind"] == "item":
                        choices.remember(COMPANY["name"], "item", need["subject"], C.NEW, book=the_book())
                result = self.prepare(body)
                self.assertNotIn("hold", result, result)
                item = result["payload"]["items"][0]
                # 换算率取原数（0.3333，不是两位小数的 0.33）；不带换算率、不带只给服务端用的键
                self.assertEqual((item["unit"], item["qty"], item["amount"]), ("อัน", "0.6666", amount))
                self.assertFalse({"factor", "stock_pack", "unit_code"} & set(item), item)

    def test_the_unit_asked_for_a_new_item_with_a_pack_is_its_base_unit(self):
        key, = self.computer([book()])
        self.masters(key, units=[{"code": "กล", "name": "กล่อง"}, {"code": "ชน", "name": "ชิ้น"}], facts={
            "accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": [{"code": "ST01", "desc": "Stock", "fit": True}]}})
        body = doc()
        body["items"][0].update(name="Pack item", code="", unit="กล่อง", qty="2", factor="12", stock_pack={"unit": "箱", "factor": "12"})
        subject = next(need["subject"] for need in self.prepare(body)["needed"] if need["kind"] == "unit")  # กล่อง 账套有，ก้อน 没有
        choices.remember(COMPANY["name"], "item", subject, C.NEW, book=the_book())
        choices.remember(COMPANY["name"], "unit", subject, "ชน", book=the_book())
        question, = self.prepare(body)["needed"]   # 选的不是 箱：1 箱 = 几 ชิ้น 要人填，不照抄
        choices.remember(COMPANY["name"], "unit", question["subject"], "factor:2", book=the_book())
        item = self.prepare(body)["payload"]["items"][0]
        self.assertEqual((item["unit_code"], item["qty"], item.get("factor")), ("ชน", "48", None))

    def test_a_line_matched_to_an_item_of_the_books_keeps_its_pack(self):
        """名字对得上、或人选了账套已有的物料：不换，电脑按那件物料自己的单位写。"""
        key, = self.computer([book()])
        self.masters(key)
        name = PRODUCTS[0]["name"]
        body = doc()
        body["items"][0].update(name=name, code="", unit="กล่อง", qty="2", factor="12", stock_pack={"unit": "อัน", "factor": "12"})
        item = self.prepare(body)["payload"]["items"][0]
        self.assertEqual((item["unit"], Decimal(item["qty"]), Decimal(item["factor"])), ("กล่อง", 2, 12))
        self.assertNotIn("stock_pack", item)

    def test_a_warehouse_code_the_book_no_longer_has_is_asked_and_the_answer_is_used(self):
        """12-22：行上带的仓码账套里没有了，原来答了仓库也被旧码盖过（直写 ERR_LOCATION、代录录到仓格才停）。"""
        key, = self.computer([book()])
        rows = [{"code": "01", "name": "main", "main": "1", "used": "1"}, {"code": "03", "name": "third", "used": "1"}]
        self.masters(key)
        from pearnly_erp_portal.express import facts
        real = facts.reported
        with mock.patch.object(facts, "reported", lambda data: {**real(data), "reported_warehouses": rows}):
            result = self.prepare(doc())
            self.assertEqual({item["kind"] for item in result.get("needed") or []}, {"location"}, result)
        # 不出仓库题的账套（在用的仓不到两个）：旧码留着让写账停下，不清空后悄悄写进主仓
        kept = prepare._current_codes([{"fields": {"items": [{"posting_kind": "service", "code": "", "loccod": "02"}]}}],
                                      {"reported_warehouses": rows[:1]})
        self.assertEqual(kept[0]["fields"]["items"][0]["loccod"], "02")
        kept = prepare._current_codes([{"fields": {"items": [{"posting_kind": "service", "code": "", "loccod": "02"}]}}],
                                      {"reported_warehouses": [*rows, {"code": "02"}]})
        self.assertEqual(kept[0]["fields"]["items"][0]["loccod"], "02")  # 仓库表里有的（没在用也算）不动

    def test_purchase_and_sales_payloads_from_the_shared_rules(self):
        key, = self.computer([book()])
        self.masters(key)
        result = self.prepare(doc())
        self.assertNotIn("hold", result, result)
        payload = result["payload"]
        self.assertEqual((payload["direction"], payload["doctype"], payload["supplier"]["code"]), ("purchase", "RR", "B004"))
        self.assertEqual([(item.get("code"), item.get("loccod")) for item in payload["items"]],
                         [("ICE-01", "02"), ("ICE-02", "02")])
        self.assertEqual(payload["payload_version"], 4)
        self.assertEqual((payload["account_dir"], payload["account_set"]), (PATH, PATH))
        lines = payload["lines"]
        debit = sum(Decimal(line["amount"]) for line in lines if line["side"] == "D")
        credit = sum(Decimal(line["amount"]) for line in lines if line["side"] == "C")
        self.assertEqual((debit, credit), (Decimal("321.00"), Decimal("321.00")))
        self.assertEqual(result["book"]["key"], key)
        sales = self.prepare(doc(direction="sales", paid=True,
                                 party={"code": "C01", "name": "ร้านป้าแดง", "tax_id": "", "branch": ""}))
        self.assertNotIn("hold", sales, sales)
        self.assertEqual((sales["payload"]["doctype"], sales["payload"]["customer"]["code"]), ("HS", "C01"))

    def test_a_new_stock_item_without_a_unit_is_asked_with_the_item_and_written_with_the_chosen_code(self):
        """12-22 用户「让人选一次」：票面没写单位的新物料，物料题与单位题一次问完；选了带 ``unit_code``，电脑以单位拦下的也能当场选。"""
        key, = self.computer([book()])
        self.masters(key, units=[{"code": "ชน", "name": "ชิ้น"}, {"code": "กล", "name": "กล่อง"}], facts={
            "accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": [{"code": "ST01", "desc": "Stock", "fit": True}]}})
        body = doc()
        body["items"][0].update(name="กระสอบ", code="", unit="")
        asked = self.prepare(body)
        self.assertEqual([q["kind"] for q in asked["needed"]], ["item", "unit"])
        subject = asked["needed"][0]["subject"]
        self.assertEqual(asked["needed"][1]["when"], {"kind": "item", "subject": subject, "value": C.NEW})
        choices.remember(COMPANY["name"], "item", subject, C.NEW, book=the_book())
        self.assertEqual([q["kind"] for q in prepare.units_asked(self.prepare(body))], ["unit"])
        choices.remember(COMPANY["name"], "unit", subject, "กล", book=the_book())
        result = self.prepare(body)
        self.assertNotIn("hold", result, result)
        self.assertEqual([item.get("unit_code") for item in result["payload"]["items"]], ["กล", None])
        self.assertEqual(prepare.units_asked(self.prepare(body)), [])

    def test_the_department_on_the_document_goes_to_express(self):
        """12-22：单头选的部门写成 ``depcod``；人清空了预填的明确不记；没带、或账套里没有这个码的都不带，照旧由单据簿默认定。"""
        key, = self.computer([book()])
        self.masters(key, departments=[{"code": "01", "name": "ขาย"}])
        got = lambda **extra: self.prepare(doc(**extra))["payload"]  # noqa: E731
        self.assertEqual(got(department="01")["depcod"], "01")
        self.assertEqual(got(direction="sales", paid=True, department="01",
                             party={"code": "C01", "name": "ร้านป้าแดง", "tax_id": "", "branch": ""})["depcod"], "01")
        cleared = got(department="__none__")
        self.assertEqual((cleared.get("depcod"), cleared["depcod_none"], cleared["payload_version"]), (None, True, 24))
        for payload in (got(), got(department="99")):
            self.assertFalse({"depcod", "depcod_none"} & set(payload))
            self.assertEqual(payload["payload_version"], 4, "没选部门：载荷与以前一样")

    def test_default_accounts_follow_whichever_was_read_later(self):
        """12-18：ISINFO 的 6 个默认科目，读回资料（盯守见 ISINFO 变就重读）比账套行（CC 扫描名单，最长 24 小时重扫）新就用读回的；
        旧资料没有读回时刻、或扫描名单后来又变过，以账套行为准；缺的键互相补。"""
        from datetime import datetime
        books.replace("PCD-0123456789abcdef0123", [book()], datetime(2026, 12, 18, 3, 0))
        key = channel.book_key(channel.book_identity(PATH, "vsn:1/2"))
        changed = {**MAPPING, "revenue_acc": "4199"}
        changed.pop("ap_acc")
        data = {"facts": {"mapping": changed}}
        listed = books.find(key)
        self.assertEqual(prepare._config(listed, data, "CO")["revenue_acc"], MAPPING["revenue_acc"])  # 旧资料：账套行为准
        data[facts.READ_AT] = "2026-12-18T03:05:00"
        config = prepare._config(listed, data, "CO")
        self.assertEqual((config["revenue_acc"], config["ap_acc"]), ("4199", MAPPING["ap_acc"]))
        data[facts.READ_AT] = "2026-12-18T02:55:00"  # 读回之后扫描名单又变过
        self.assertEqual(prepare._config(listed, data, "CO")["revenue_acc"], MAPPING["revenue_acc"])
        # 集成 12-19 真机：read_at 的真实写法——CC 桌面版读主档自带的 ``…Z``（12-18 前存下的资料只有它）、别的时区写法；
        # 库里 seen_at 是不带时区的 UTC。都不许抛 can't compare offset-naive and offset-aware，早晚照同一时间轴判
        for raw, later in (("2026-12-18T03:05:00Z", True), ("2026-12-18T10:05:00+07:00", True),
                           ("2026-12-18T09:55:00+07:00", False), ("2026-12-18T03:00:00Z", False),
                           ("2026-12-18T03:00:00.000001+00:00", True), ("2026-12-18T03:05:00.123456", True)):
            data[facts.READ_AT] = raw
            self.assertEqual(prepare._config(listed, data, "CO")["revenue_acc"], "4199" if later else MAPPING["revenue_acc"], raw)

    def test_unit_numbers_reach_the_payload_line_and_need_a_cc_desktop_that_writes_them(self):
        """按台号码（评估 2026-11-02）：ERP 行上拼好的说明经共用写账规则原样到载荷那一行，载荷盖 17；没有号码的行不带这一键。"""
        key, = self.computer([book()])
        self.masters(key)
        body = doc()
        body["items"][0]["remarks"] = ["เลขตัวถัง MP1TFR41JTG032993", "เลขเครื่อง FUK575 สี ELG"]
        payload = self.prepare(body)["payload"]
        self.assertEqual([item.get("remarks") for item in payload["items"]],
                         [["เลขตัวถัง MP1TFR41JTG032993", "เลขเครื่อง FUK575 สี ELG"], None])
        self.assertEqual(payload["payload_version"], common.REMARKS_PAYLOAD_VERSION)
        self.assertEqual(self.prepare(doc())["payload"]["payload_version"], 4)

    def test_an_exempt_document_keeps_the_vat_rate_on_its_head(self):
        """验收 10-30（express-rules-vat 窗口指出）：整单免税的单原生仍记税率 7（语料 158 本：明细全是免税行的进货 VATRAT 7 的
        4,822 张 / 0 的 256 张，销货 427,970 张 / 48 张），原来按「税额 > 0」给了 0。有免税行就照记税率；不收增值税、也没有
        免税行的单仍记 0。"""
        key, = self.computer([book()])
        self.masters(key)
        exempt = [{**item, "vat_exempt": True} for item in doc()["items"]]
        whole = self.prepare(doc(vat="0.00", total="300.00", items=exempt))["payload"]
        self.assertEqual((whole["vat_rate"], whole["payload_version"]), (7.0, 12))
        sales = self.prepare(doc(direction="sales", paid=True, vat="0.00", total="300.00", items=exempt,
                                 party={"code": "C01", "name": "ร้านป้าแดง", "tax_id": "", "branch": ""}))["payload"]
        self.assertEqual(sales["vat_rate"], 7.0)
        plain = self.prepare(doc(has_vat=False, vat="0.00", total="300.00"))["payload"]
        self.assertEqual(plain["vat_rate"], 0.0)
        mixed = [doc()["items"][0], {**doc()["items"][1], "vat_exempt": True}]
        self.assertEqual(self.prepare(doc(vat="14.00", total="314.00", items=mixed))["payload"]["vat_rate"], 7.0)

    def test_holds_until_the_computer_has_read_the_masters(self):
        from pearnly_core.cc_desktop import requests

        self.assertEqual(self.prepare(doc())["hold"], E.NO_BOOK)  # 本公司没有一份账套被 CC 报过
        key, = self.computer([book()])
        with mock.patch.object(requests, "waiting", lambda kind, book_key, **kw: None):
            self.assertEqual(self.prepare(doc())["hold"], E.READING)
        self.assertEqual(self.reads, [key])  # 请电脑读一次主档
        self.masters(key)
        self.assertIn("payload", self.prepare(doc()))

    def test_masters_not_read_say_what_they_wait_for(self):
        """主档没读到、此刻也没有电脑在读：电脑没开 / 要更新 / 没有一台够得到 / 刚读失败分开报（12-03 B 下半截）。"""
        from pearnly_core.cc_desktop import requests

        self.computer([book()])
        for reason, hold in (("offline", E.MASTERS_OFFLINE), ("missing", E.MASTERS_OFFLINE),
                             ("update_needed", E.MASTERS_UPDATE), ("unreachable", E.NO_WRITER)):
            with mock.patch.object(requests, "waiting", lambda kind, book_key, **kw: {"reason": reason}):
                self.assertEqual(self.prepare(doc())["hold"], hold, reason)
        from pearnly_erp_portal.express import book_match

        with mock.patch.object(requests, "waiting", lambda kind, book_key, **kw: None), \
                mock.patch.object(book_match, "_recently", lambda last: True):
            self.assertEqual(self.prepare(doc())["hold"], E.MASTERS_FAILED)

    def test_two_account_sets_for_the_same_year_are_chosen_once(self):
        first, second = self.computer([book(), book(path=r"C:\PearnlyExpress\70EXP\T9COPY", uid="vsn:1/9")])
        for key in (first, second):
            self.masters(key)
        held = self.prepare(doc())
        self.assertEqual(held["hold"], "choice_needed:account_set")
        needed, = held["needed"]
        self.assertEqual(sorted(option["code"] for option in needed["options"]), sorted([first, second]))
        # 选项写明位置（同名的副本与真账只有位置不同）
        self.assertEqual(sorted(option["name"] for option in needed["options"]),
                         sorted(["นิภา · " + PATH, r"นิภา · C:\PearnlyExpress\70EXP\T9COPY"]))
        choices.remember(COMPANY["name"], needed["kind"], needed["subject"], second)   # 问的是用哪本
        result = self.prepare(doc())
        self.assertEqual(result["book"]["key"], second)
        self.assertEqual(result["payload"]["account_dir"], r"C:\PearnlyExpress\70EXP\T9COPY")

    def test_a_service_purchase_asks_for_the_expense_account(self):
        key, = self.computer([book()])
        self.masters(key)
        service = [{"name": "ค่าขนส่ง", "code": "", "unit": "", "qty": "1", "price": "300", "amount": "300.00",
                    "loccod": "", "stock": False}]
        held = self.prepare(doc(items=service))
        self.assertEqual(held["hold"], "choice_needed:account")
        needed, = held["needed"]
        choices.remember(COMPANY["name"], "account", needed["subject"], "52-08-00-00", book=the_book())
        payload = self.prepare(doc(items=service))["payload"]
        self.assertIn("52-08-00-00", [line["acc"] for line in payload["lines"] if line["side"] == "D"])

    def test_a_service_item_that_is_an_express_account_keeps_its_own_account(self):
        # 10-24 验收问题 24：同一供应商记住了电费科目，再开一张维修费（明细认出 Express 费用类物料 5320-02），被记成了电费
        key, = self.computer([book()])
        self.masters(key, facts={"accounts": [*ACCOUNTS, *({"code": code, "name": code, "type": "5"}
                                                           for code in ("53-30-02-00", "53-20-02-00"))],
                                 "mapping": MAPPING, "catalog": {"isacc_candidates": []}})
        repair = [{"name": "ค่าซ่อมแซมโกดัง", "code": "53-20-02-00", "unit": "", "qty": "1", "price": "200",
                   "amount": "200.00", "loccod": "", "stock": False},
                  {"name": "ค่าขนส่ง", "code": "", "unit": "", "qty": "1", "price": "100", "amount": "100.00",
                   "loccod": "", "stock": False}]
        held = self.prepare(doc(items=repair))
        self.assertEqual(held["hold"], "choice_needed:account")   # 认不出物料的那一行照旧要选费用科目
        needed, = held["needed"]
        choices.remember(COMPANY["name"], "account", needed["subject"], "53-30-02-00", book=the_book())   # 这家记住的是电费
        payload = self.prepare(doc(items=repair))["payload"]
        debits = {line["acc"]: line["amount"] for line in payload["lines"] if line["side"] == "D"}
        self.assertEqual((debits["53-20-02-00"], debits["53-30-02-00"]), ("200.00", "100.00"))   # 维修记维修，运费记记住的
        self.assertEqual([(item["item_mode"], item.get("account")) for item in payload["items"]],
                         [("direct_account", "53-20-02-00"), ("direct_account", None)])
        only = self.prepare(doc(items=repair[:1], subtotal="200.00", vat="14.00", total="214.00"))
        self.assertNotIn("hold", only, only)   # 都认出了：不问、不套用记住的电费
        self.assertEqual([line["acc"] for line in only["payload"]["lines"] if line["side"] == "D"][0], "53-20-02-00")
        sales = self.prepare(doc(direction="sales", paid=True, items=repair[:1], subtotal="200.00", vat="14.00",
                                 total="214.00", party={"code": "C01", "name": "ร้านป้าแดง", "tax_id": "", "branch": ""}))
        self.assertIn("53-20-02-00", [line["acc"] for line in sales["payload"]["lines"] if line["side"] == "C"])

    def test_a_line_code_no_longer_in_the_book_is_chosen_again(self):
        key, = self.computer([book()])
        self.masters(key)
        body = doc()
        body["items"][0].update(code="ICE\xa0OLD", name="น้ำแข็งซอง")  # ERP 商品上记的码，账套里已经没有
        held = self.prepare(body)
        self.assertEqual(held["hold"], "choice_needed:item")  # 不把认不出的码交给电脑
        needed, = held["needed"]
        choices.remember(COMPANY["name"], "item", needed["subject"], "ICE-01", book=the_book())
        payload = self.prepare(body)["payload"]
        self.assertEqual([item.get("loccod") for item in payload["items"]], ["02", "02"])
        self.assertEqual(payload["items"][1]["code"], "ICE-02")

    def test_the_expense_accounts_come_first_without_hiding_the_rest(self):
        accounts = facts.reported({"facts": {"accounts": ACCOUNTS}})["reported_accounts"]
        codes = [row["code"] for row in facts.accounts_first(accounts, "purchase|" + SUPPLIER)]
        self.assertEqual(sorted(codes), sorted(row["code"] for row in ACCOUNTS))  # 进项也可能记资产：不筛
        self.assertEqual(codes[:2], ["52-08-00-00", "51-03-00-00"])
        self.assertEqual(facts.accounts_first([{"code": "52-01"}, {"code": "41-01"}], "sales|x")[0]["code"], "41-01")

    def test_a_new_supplier_or_customer_takes_the_whole_address_of_the_document(self):
        """D-112：ERP 单随单新建的供应商 / 客户，地址整段交给 Express（原来写账件里是空的，新档地址三栏全空）；长的不在服务端截断。"""
        key, = self.computer([book()])
        self.masters(key)
        address = "99/9 หมู่ 9 ถนนทดสอบยาวมาก แขวงทดสอบ เขตทดสอบ " * 4 + "กรุงเทพมหานคร 10110"
        new_tax = "0105561000046"
        body = doc(party={"code": "", "name": "ร้านใหม่ทดสอบ", "tax_id": new_tax, "branch": "00000", "address": address, "phone": "02-000-0000"})
        payload = self.prepare(E.document(ref=body["ref"], direction="purchase", doc_date=body["date"], number=body["number"], company=body["company"],
                                          party=body["party"], paid=False, has_vat=True, total="321.00", vat="21.00",
                                          lines=[{**item, "amount": item["amount"]} for item in body["items"]]))["payload"]
        self.assertEqual((payload["supplier"]["tax_id"], payload["supplier"]["address"]), (new_tax, address.strip()))
        self.assertGreater(len(payload["supplier"]["address"]), 120)
        sold = self.prepare(doc(direction="sales", paid=True, party={"code": "", "name": "ลูกค้าใหม่", "tax_id": new_tax, "branch": "00000",
                                                                     "address": address}))["payload"]
        self.assertEqual(sold["customer"]["address"], address.strip())

    def test_a_party_turned_away_by_the_computer_is_chosen_from_the_existing_records(self):
        from pearnly_erp_portal.express import prepare as P
        key, = self.computer([book()])
        self.masters(key)
        needed, = P.party_needed(doc(party={"code": "", "name": "BANGCHAK PETROLEUM", "tax_id": SUPPLIER, "branch": "00000"}),
                                 COMPANY)
        self.assertEqual(needed["kind"], "party")
        self.assertNotIn("existing_only", needed)  # 现成档之外也能选新建（10-24 验收：真是新客户被误判时）
        self.assertEqual([option["code"] for option in needed["options"]], ["B004", "B005"])  # 同税号的现成档
        key = needed.get("record_subject") or needed["subject"]  # 同税号几个档：答案记在这张票上（12-14 每批必选）
        choices.remember(COMPANY["name"], "party", key, "B005", book=the_book())
        payload = self.prepare(doc(party={"code": "", "name": "BANGCHAK PETROLEUM", "tax_id": SUPPLIER,
                                          "branch": "00000"}))["payload"]
        # 照选的写，名称与税号用那条档登记的（10-24 验收：ISVAT 税号空、名称是手输的）
        self.assertEqual((payload["supplier"]["code"], payload["supplier"]["name"], payload["supplier"]["tax_id"]),
                         ("B005", "BANGCHAK (สาขา 2)", SUPPLIER))
        choices.remember(COMPANY["name"], "party", key, C.NEW, book=the_book())
        payload = self.prepare(doc(party={"code": "", "name": "BANGCHAK PETROLEUM", "tax_id": SUPPLIER,
                                          "branch": "00000"}))["payload"]
        self.assertTrue(payload["supplier"]["confirmed_new"])  # 选新建：电脑不再按疑似重复拦

    def test_a_chosen_existing_party_writes_its_registered_name_and_tax(self):
        from pearnly_erp_portal.express import prepare as P
        data = {"customers": [{"code": "CPMMMM338", "name": "สันติชัย ยี่สุ่น", "tax_id": "1769900186992", "branch": "00000"}]}
        payload = {"direction": "sales", "customer": {"code": "CPMMMM338", "name": "สันติชัย ยี่สุ่น.", "tax_id": "",
                                                      "customer_new": False}}
        self.assertEqual(P.master_party(payload, data)["customer"], {"code": "CPMMMM338", "name": "สันติชัย ยี่สุ่น",
                                                                     "tax_id": "1769900186992", "customer_new": False})
        fresh = {"direction": "sales", "customer": {"code": "", "name": "ใหม่", "customer_new": True}}
        self.assertEqual(P.master_party(fresh, data), fresh)  # 新建的不动

    def test_a_customer_without_a_tax_id_keeps_the_one_printed_on_the_ticket(self):
        """12-27 三星（用户同意按缺陷修）：票上有买方税号、没有名称，人选了没登记税号的客户：写账件的买方税号原来是空的，销项税表缺税号。
        档上没有的保留票面的；档上有的（哪怕与票面不同）用档上的；现金客户、散客不带。认对方、答案的键不受它影响。"""
        from pearnly_erp_portal.express import contracts

        printed, other = "0105561000054", "0105561116001"
        key, = self.computer([book()])
        self.masters(key, customers=[
            {"code": "L003", "name": "ลูกค้า ก", "tax_id": "", "branch": "00000"}, {"code": "L004", "name": "ลูกค้า ข", "tax_id": other, "branch": "00000"},
            {"code": "CASH", "name": "ขายสด", "tax_id": "", "branch": "00000"}])
        for code, name, tax, wanted in (("L003", "ลูกค้า ก", "", printed), ("L004", "ลูกค้า ข", other, other), ("CASH", "ขายสด", "", "")):
            party = {"code": code, "name": name, "tax_id": tax, "branch": "00000", "printed_tax": printed}
            built = contracts.document(ref="S1", direction="sales", doc_date="2026-10-20", number="IV1", company={"tax_id": OWN, "branch": "00012"}, party=party,
                                       paid=False, has_vat=True, total="107.00", vat="7.00",
                                       lines=[{"name": "ค่าบริการ", "code": "", "unit": "", "qty": 1, "amount": "100.00", "stock": False}])
            self.assertEqual(built["party"].get("printed_tax", ""), printed if wanted == printed else "", code)
            self.assertEqual(contracts.pages(built)[0]["fields"]["buyer_tax"], tax, code)
            choices.remember(COMPANY["name"], "account", choices.choice_rules.REVENUE_SUBJECT, "4100", book=the_book())
            for need in self.prepare(built).get("needed") or []:  # 服务行挂不挂物料：与本题无关，先答掉
                self.assertEqual(need["kind"], "item", need)
                choices.remember(COMPANY["name"], "item", need["subject"], C.NEW, book=the_book())
            result = self.prepare(built)
            block = (result.get("payload") or {}).get("customer")
            self.assertTrue(block, (code, result))
            self.assertEqual((block["code"], block.get("tax_id") or ""), (code, wanted), code)

    def test_an_unfit_stock_group_is_chosen_once_and_written_with_the_choice(self):
        # 10-23 第 3 轮：电脑按账套里挂得最多的组建库存品被判据拦下 → 在 ERP 里从合格的组里选一次，再写时带上
        from pearnly_erp_portal.express import prepare as P
        key, = self.computer([book()])
        groups = [{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True},
                  {"code": "ST01", "desc": "อุปกรณ์", "inv_acc": "14-01-03-00", "fit": False}]
        self.masters(key, facts={"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": groups}})
        needed, = P.group_needed(doc(), COMPANY)
        self.assertEqual((needed["kind"], [option["code"] for option in needed["options"]]), ("stock_group", ["DM"]))
        choices.remember(COMPANY["name"], needed["kind"], needed["subject"], "DM", book=the_book())
        self.assertEqual(self.prepare(doc())["payload"]["stock_acccod"], "DM")

    def test_a_book_with_stock_items_decides_the_group_for_new_items_before_the_computer_does(self):
        """11-16 真机 H5：账套里已有库存品时，以前不判组、交给 CC 桌面版按众数选，众数组 ST01（办公设备）写到一半才拦、
        单据上只剩「重试」。现在证明不了挂得最多的组合格时（`stock_acc_group.new_item_group`，心跳没报库存品总数也算证明不了），
        同零库存品账套一份合格名单：合格的只有一个就直接带它，两个以上开始前问一次（同一题、同一记法）。"""
        from pearnly_erp_portal.express import contracts as K
        key, = self.computer([book()])
        new = [{"name": "D1116 H5 Item", "code": "", "unit": "ถุง", "qty": "3", "price": "100", "amount": "300.00",
                "loccod": "02", "stock": True}]
        one = [{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True},
               {"code": "ST01", "desc": "อุปกรณ์", "inv_acc": "14-01-03-00", "fit": False}]
        self.masters(key, facts={"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": one}})
        item, = self.prepare(doc(items=new))["needed"]  # 新物料先答「新建」（H5 当时选的）
        choices.remember(COMPANY["name"], item["kind"], item["subject"], C.NEW, book=the_book())
        self.assertEqual(self.prepare(doc(items=new))["payload"]["stock_acccod"], "DM")
        two = one + [{"code": "P002", "desc": "สินค้า", "inv_acc": "11-04-02-00", "fit": True}]
        self.masters(key, facts={"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": two}})
        held = self.prepare(doc(items=new))
        self.assertEqual(held["hold"], K.CHOICE + ":stock_group")
        self.assertEqual([option["code"] for option in held["needed"][0]["options"]], ["DM", "P002"])
        choices.remember(COMPANY["name"], held["needed"][0]["kind"], held["needed"][0]["subject"], "P002", book=the_book())
        self.assertEqual(self.prepare(doc(items=new))["payload"]["stock_acccod"], "P002")

    def test_a_sale_that_creates_stock_items_decides_the_group_before_the_computer_does_too(self):
        """12-01 真机 testerp：LINE 销售「全部新建并出库」，开始前没问组，保存约 28 秒后电脑才停「请先为此账套选择存货科目组」。
        销售的库存行（``stock_sale``）同进货一样在 Express 里新建库存品，同一判据、同一题、同一记法：合格一个直接带，两个以上开始前问一次，
        记住后下一张销售单不再问、直接带上。"""
        from pearnly_erp_portal.express import contracts as K
        key, = self.computer([book()])
        new = [{"name": "D1201 Sale Item", "code": "", "unit": "ถุง", "qty": "3", "price": "100", "amount": "300.00",
                "loccod": "02", "stock": True}]
        sale = dict(direction="sales", paid=True, items=new)
        one = [{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True},
               {"code": "ST01", "desc": "อุปกรณ์", "inv_acc": "14-01-03-00", "fit": False}]
        self.masters(key, facts={"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": one}})
        item, = self.prepare(doc(**sale))["needed"]  # 新物料先答「新建」（全部新建并出库）
        choices.remember(COMPANY["name"], item["kind"], item["subject"], C.NEW, book=the_book())
        payload = self.prepare(doc(**sale))["payload"]
        self.assertEqual([row["item_mode"] for row in payload["items"]], ["stock_sale"])
        self.assertEqual(payload["stock_acccod"], "DM")
        two = one + [{"code": "P002", "desc": "สินค้า", "inv_acc": "11-04-02-00", "fit": True}]
        self.masters(key, facts={"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": two}})
        held = self.prepare(doc(**sale))
        self.assertEqual(held["hold"], K.CHOICE + ":stock_group")
        self.assertEqual([option["code"] for option in held["needed"][0]["options"]], ["DM", "P002"])
        choices.remember(COMPANY["name"], held["needed"][0]["kind"], held["needed"][0]["subject"], "P002", book=the_book())
        self.assertEqual(self.prepare(doc(**sale))["payload"]["stock_acccod"], "P002")
        second = dict(sale, ref="SAL-2026-00013@20261201101010000000", number="IV-890")
        self.assertEqual(self.prepare(doc(**second))["payload"]["stock_acccod"], "P002")  # 第二张不再问

    def test_service_vat_basis_is_asked_only_when_the_books_history_cannot_decide(self):
        """10-29：赊购单服务品的进项税口径按这本账套的历史（CC 随供应商主档报的 ``srv``）定；这家两种都有才问一次，
        按「这本账套 × 这家供应商」记在公司名下，再准备时写进载荷 ``srv_vattyp``（载荷 13）。电脑写时才拦下的（主档是旧的），
        在单据上问同一项。"""
        from pearnly_core.express_rules.push import service_vat as V
        from pearnly_erp_portal.express import prepare as P
        key, = self.computer([book()])
        service = [{"name": "ค่าขนส่ง", "code": "52-08-00-00", "unit": "", "qty": "1", "price": "300", "amount": "300.00",
                    "loccod": "", "stock": False}]
        self.masters(key, suppliers=[{**SUPPLIERS[0], "srv": "2"}, {**SUPPLIERS[1], "srv": "0"}])
        payload = self.prepare(doc(items=service))["payload"]
        self.assertNotIn(V.PAYLOAD_KEY, payload)  # 历史定得了：CC 写时照历史，不问
        self.masters(key, suppliers=[{**SUPPLIERS[0], "srv": "12"}, {**SUPPLIERS[1], "srv": "0"}])
        held = self.prepare(doc(items=service))
        self.assertEqual(held["hold"], "choice_needed:" + V.KIND)
        needed, = held["needed"]
        self.assertTrue(needed["subject"].startswith(key + "|"))
        self.assertEqual(P.service_vat_needed(doc(items=service), COMPANY)[0]["subject"], needed["subject"])
        choices.remember(COMPANY["name"], V.KIND, needed["subject"], "cash_basis", book=the_book())
        payload = self.prepare(doc(items=service))["payload"]
        self.assertEqual((payload[V.PAYLOAD_KEY], payload["payload_version"] >= V.PAYLOAD_VERSION), ("2", True))
        self.assertNotIn(V.PAYLOAD_KEY, self.prepare(doc(items=service, paid=True))["payload"])  # 现购单恒 1，不问不带
        self.assertIn(V.CHOICE_CODE, P.SERVICE_VAT_CODES)

    def test_bad_documents_fail(self):
        key, = self.computer([book()])
        self.masters(key)
        for body, code in ((doc(total="999"), "express.amount_invalid"),
                           (doc(subtotal="250.00", total="271.00"), "express.items_mismatch"),
                           (doc(date="2026-13-01"), "express.date_invalid"),
                           (doc(company={"tax_id": "123", "branch": ""}), E.NO_TAX)):
            self.assertEqual(self.prepare(body), {"failed": code})


class PinnedCodes(unittest.TestCase):
    def test_party_and_item_codes_are_taken_without_asking(self):
        fields = E.pages(E.checked(doc()))[0]["fields"]
        config = {"reported_suppliers": SUPPLIERS, "reported_products": PRODUCTS}
        result = C.resolve(fields, direction="purchase", posting_kind=None, config=config, remembered={})
        self.assertEqual(result["needed"], [])
        self.assertEqual(result["applied"]["party"], "B004")
        stored = {key: value for key, value in fields.items() if key != "party_picked"}
        # 存下的单上挂着的码（不是表单里刚选的）：同税号两个档时不算答案，照样问（12-14 主会话：旧单可能是旧规则挂的）
        self.assertIn("party", [item["kind"] for item in C.resolve(stored, direction="purchase", posting_kind=None,
                                                                    config=config, remembered={})["needed"]])
        ocr = {**fields, "party_code": "", "party_picked": False}  # OCR 的票（没有 party_code）同税号两个档照旧要人选
        self.assertIn("party", [item["kind"] for item in C.resolve(ocr, direction="purchase", posting_kind=None,
                                                                    config=config, remembered={})["needed"]])

    def test_ocr_lines_unchanged(self):
        fields = {"items": [{"name": "น้ำแข็ง", "qty": "2", "price": "50", "subtotal": "100"}]}
        detail = common.extract_line_items(fields, Decimal("100"), item_mode="stock_item")
        self.assertEqual(set(detail["items"][0]), {"name", "qty", "unit", "unit_price", "amount", "item_mode"})
        self.assertEqual(common.finalize_payload({"items": detail["items"]})["payload_version"], 1)


class PurchaseWithoutANumber(Base):
    def test_it_is_written_with_the_number_left_empty(self):
        # 12-22 用户定，同 Cowork：收据没填供应商发票号，Express 的发票号栏留空；填了照写
        key, = self.computer([book()])
        self.masters(key)
        slip = dict(has_vat=False, vat="0.00", total="300.00")
        for more, written in (({"number": "PE-1", "unnumbered": True}, ""), ({"number": "IV-1"}, "IV-1")):
            result = self.prepare(doc(**slip, **more))
            self.assertNotIn("hold", result, result)
            self.assertEqual(result["payload"]["ref_no"], written)
        # 含税的（完整税票）没有号照旧停；页面上提交前就要求填
        self.assertEqual(self.prepare(doc(number="PE-1", unnumbered=True))["hold"], "low_confidence:invoice_no_missing")


class ErpSide(unittest.TestCase):
    def test_document_spreads_lines_to_base(self):
        body = E.document(ref="SD-00001", direction="sales", doc_date="2026-10-20", number="SD-00001",
                          company={"tax_id": OWN, "branch": ""}, party={"code": "C01", "name": "ลูกค้า"},
                          paid=True, has_vat=True, total="321.00", vat="21.00",
                          lines=[{"name": "A", "code": "ICE-01", "qty": 10, "amount": "214.00", "loccod": "02",
                                  "stock": True},
                                 {"name": "B", "code": "", "qty": 1, "amount": "107.00", "loccod": "02", "stock": False}])
        self.assertEqual([item["amount"] for item in body["items"]], ["200.00", "100.00"])
        self.assertEqual(body["items"][1]["loccod"], "")  # 非库存行不带仓库
        fields = E.pages(E.checked(body))[0]["fields"]
        self.assertEqual((fields["seller_tax"], fields["payment_status"], fields["items"][0]["posting_kind"]),
                         (OWN, "paid", "stock"))

    def test_a_purchase_without_a_supplier_number_leaves_the_express_number_empty(self):
        # 12-22 用户定，同 Cowork：采购单没填供应商发票号，不拿我方单号冒充；含税的提交前就要求填（`purchasing.entry`）
        def body(**more):
            return E.document(ref="PUR-1@x", direction="purchase", doc_date="2026-10-20", number="PE-1", company={"tax_id": OWN, "branch": ""},
                              party={"code": "S01", "name": "ผู้ขาย"}, paid=False, has_vat=False, total="120.00", vat="0",
                              lines=[{"name": "A", "qty": 1, "amount": "120.00"}], **more)
        fields = lambda found: E.pages(E.checked(found))[0]["fields"]  # noqa: E731
        plain, blank, intake = fields(body()), fields(body(unnumbered=True)), fields(body(unnumbered=True, ticket="LI-9"))
        self.assertEqual((plain["invoice_number"], "ticket_key" in plain), ("PE-1", False))
        self.assertEqual((blank["invoice_number"], blank["ticket_key"]), ("", "PE-1"))
        self.assertEqual((intake["invoice_number"], intake["ticket_key"]), ("", "LI-9"))
        self.assertEqual(body(unnumbered=True)["number"], "PE-1")  # MR.ERP 的发票号必填，照旧用我方单号
        # 答过的「选哪个档」还认得：键与留空以前一样
        from pearnly_core.express_rules.push import choices as rules
        self.assertEqual(rules.party_document_subject(plain, "purchase"), rules.party_document_subject(blank, "purchase"))

    def test_unit_numbers_become_line_remarks_express_can_hold(self):
        """汽车一台两条（标签照的三项连同标签放一条超过 50 字节）；手机电器按 S/N 装满一条再换；空的项不写；再长也折行不截断。"""
        car = [{"serial_no": "MP1TFR41JTG032993", "secondary_no": "FUK575", "color": "ELG"},
               {"serial_no": "MP1TFR41JTG032994", "secondary_no": "", "color": ""}]
        self.assertEqual(E.unit_remarks(car, "vehicle"), ["เลขตัวถัง MP1TFR41JTG032993", "เลขเครื่อง FUK575 สี ELG",
                                                          "เลขตัวถัง MP1TFR41JTG032994"])
        phones = [{"serial_no": f"35294809465{n:04d}", "secondary_no": "", "color": ""} for n in range(3)]
        self.assertEqual(E.unit_remarks(phones, "device"), ["S/N 352948094650000  352948094650001",  # 15 位 IMEI 一条两个
                                                            "S/N 352948094650002"])
        serials = [{"serial_no": f"NPB20185066{n}S", "secondary_no": "", "color": ""} for n in range(4)]
        self.assertEqual(E.unit_remarks(serials, "device"), ["S/N NPB201850660S  NPB201850661S  NPB201850662S",
                                                             "S/N NPB201850663S"])
        self.assertEqual(E.unit_remarks([{"serial_no": "A1", "secondary_no": "B2", "color": "ดำ"}], "device"), ["S/N A1/B2 ดำ"])
        long = E.unit_remarks([{"serial_no": "", "secondary_no": "E" * 40, "color": "C" * 20}], "vehicle")
        self.assertEqual(("".join(long), [len(text) <= E.REMARK_WIDTH for text in long]),
                         (f"เลขเครื่อง {'E' * 40} สี {'C' * 20}", [True, True]))
        self.assertEqual(E.unit_remarks([{"serial_no": " ", "secondary_no": "", "color": ""}], "vehicle"), [])

    def test_unit_remarks_ride_the_document_to_the_page(self):
        body = E.document(ref="SD-00002", direction="sales", doc_date="2026-11-02", number="SD-00002",
                          company={"tax_id": OWN, "branch": ""}, party={"code": "C01", "name": "ลูกค้า"},
                          paid=True, has_vat=False, total="900000.00", vat="0",
                          lines=[{"name": "UPG20", "code": "UPG20", "qty": 1, "amount": "900000.00", "loccod": "01",
                                  "stock": True, "remarks": ["เลขตัวถัง MP1TFR41JTG032993"]},
                                 {"name": "ฟรี", "code": "", "qty": 0, "amount": "0", "stock": False,
                                  "remarks": ["dropped with its zero line"]}])
        self.assertEqual([item.get("remarks") for item in body["items"]], [["เลขตัวถัง MP1TFR41JTG032993"]])
        fields = E.pages(E.checked(body))[0]["fields"]
        self.assertEqual(fields["items"][0]["remarks"], ["เลขตัวถัง MP1TFR41JTG032993"])

    def test_a_stock_line_without_an_express_code_still_names_its_warehouse(self):
        # 出入库第一期（10-25）：随单新建的物料也按这一行的仓写、建 STLOC 行（原来不带仓库码、落主仓，核载荷还拒「无码带仓」）
        body = E.document(ref="PD-00001", direction="purchase", doc_date="2026-10-20", number="PD-00001",
                          company={"tax_id": OWN, "branch": ""}, party={"code": "S01", "name": "ผู้ขาย"},
                          paid=False, has_vat=False, total="120.00", vat="0",
                          lines=[{"name": "น้ำแข็งบด", "code": "", "qty": 6, "amount": "120.00", "loccod": "02",
                                  "stock": True}])
        self.assertEqual((body["items"][0]["code"], body["items"][0]["loccod"]), ("", "02"))
        fields = E.pages(E.checked(body))[0]["fields"]
        self.assertEqual((fields["items"][0]["loccod"], fields["items"][0]["posting_kind"]), ("02", "stock"))

    def test_master_rows_and_stock_targets(self):
        units = E.unit_names({"units": [{"code": "01", "name": "ชิ้น"}, {"code": "02", "name": "กล่อง"}]})
        item = E.product({"code": "ICE-01", "name": "น้ำแข็ง", "kind": "stock", "unit": "01", "sale_unit": "02",
                          "sale_factor": "12", "purchase_unit": "01", "purchase_factor": "1",
                          "prices": ["35.00", "0", "0", "0", "0"]}, units)
        self.assertEqual((item["base_unit"], item["unit"], item["price"]), ("ชิ้น", "กล่อง", "35.00"))
        targets = E.stock_targets([{"code": "ICE-01", "loccod": "01", "qty": "50"}], {("ICE-01", "01"): Decimal("-3")})
        self.assertEqual(targets, {("ICE-01", "01"): Decimal("47")})

    def test_reported_facts_use_the_shared_sanitizers(self):
        reported = facts.reported({"customers": CUSTOMERS, "suppliers": SUPPLIERS, "products": PRODUCTS,
                                   "departments": [{"code": "SUTI", "name": "ขาย"}],
                                   "facts": {"accounts": ACCOUNTS, "catalog": {"isacc_candidates": []}}})
        self.assertEqual(reported["reported_suppliers"][0], SUPPLIERS[0])
        self.assertEqual(len(reported["reported_accounts"]), len(ACCOUNTS))
        self.assertEqual(reported["reported_stock_acc_groups"], [])
        self.assertNotIn("reported_accounts", facts.reported({"customers": []}))  # 旧版没有科目表：不当成「没有科目」
        self.assertEqual(json.loads(json.dumps(facts.mapping({"facts": {"mapping": {**MAPPING, "x": "1"}}}))), MAPPING)


class MasterSync(Base):
    """主档落进 ERP（`express.masters`）：一条 ERP 档一次只给一行 Express 档；旧版读成普通空格的编码认回原来那条。"""

    def setUp(self):
        super().setUp()
        import types
        from unittest import mock
        utils = types.ModuleType("frappe.utils")
        import datetime as dt
        utils.nowdate = lambda: "2026-10-23"
        utils.now_datetime = lambda: dt.datetime(2026, 10, 23, 12, 1)
        stubs = {"frappe.utils": utils}
        for name in ("pearnly_erp_portal.express.push", "pearnly_erp_portal.express.target",
                     "pearnly_erp_portal.inventory", "pearnly_erp_portal.inventory.contracts",
                     "pearnly_erp_portal.inventory.stock"):
            stubs[name] = types.ModuleType(name)
        patcher = mock.patch.dict(sys.modules, stubs)
        patcher.start()
        self.addCleanup(patcher.stop)
        sys.modules.pop("pearnly_erp_portal.express.masters", None)
        self.addCleanup(sys.modules.pop, "pearnly_erp_portal.express.masters", None)
        from pearnly_erp_portal.express import masters
        self.sync = masters
        # 内存替身没有 tabSeries / 多行 INSERT：新建的行照逐条那条退路建（批量写与逐条写逐字段一致由
        # scripts/erp-masters-bulk-lab-verify.py 在实验栈真库上核）
        self.bulk_calls = []

        def insert_new(doctype, records, one):
            self.bulk_calls.append((doctype, len(records)))
            return sum(one(values) for values in records)

        bulk_patch = mock.patch.object(masters.bulk, "insert_new", insert_new)
        bulk_patch.start()
        self.addCleanup(bulk_patch.stop)
        store = {}

        class Cache:
            lock = fake.Turn

            def hset(self, name, key, value):
                store.setdefault(name, {})[key] = value

            def hkeys(self, name):
                return list(store.get(name, {}))

            def hdel(self, name, key):
                store.get(name, {}).pop(key, None)

            def delete_value(self, name):
                store.pop(name, None)

            def get_value(self, name):
                return store.get(name)

            def set_value(self, name, value, expires_in_sec=None):
                store[name] = value

        frappe.cache = Cache()
        self.cache = store
        frappe.clear_messages = lambda: None
        frappe.log_error = lambda **kw: self.fail(kw)
        frappe.get_traceback = lambda: ""
        counter = iter(range(100, 999))

        class Named:
            def autoname(self, doc):
                doc["name"] = doc.get("name") or f"SUP-{next(counter)}"

            before_insert = validate = lambda self, doc: None

        fake.STATE.controllers["ERP Supplier"] = Named()

    def supplier(self, **values):
        doc = frappe.get_doc({"doctype": "ERP Supplier", "is_active": 1, **values})
        doc.insert()
        return doc["name"]

    def test_a_second_sync_reads_no_unchanged_record(self):
        # 10-23 生产：逐条 get_doc 比对，几千条要几分钟。现有值一次取出，没变的行不读出、不保存
        from unittest import mock
        rows = [{"code": f"V{i:03d}", "name": f"ผู้ขาย {i}", "tax_id": "", "branch": "00000"} for i in range(30)]
        self.assertEqual(self.sync._parties("ERP Supplier", "CO-1", "T.9", rows, self.sync._supplier_fields), 30)
        with mock.patch.object(frappe, "get_doc", side_effect=AssertionError("unchanged rows must not be read")):
            self.assertEqual(self.sync._parties("ERP Supplier", "CO-1", "T.9", rows, self.sync._supplier_fields), 0)
        rows[3] = {**rows[3], "name": "ผู้ขาย ใหม่"}
        self.assertEqual(self.sync._parties("ERP Supplier", "CO-1", "T.9", rows, self.sync._supplier_fields), 1)

    def test_the_prefix_joins_the_name_and_a_first_full_name_sync_only_rewrites_the_name_column(self):
        # 11-15：CC 桌面版只报 CUSNAM / SUPNAM，带称谓的对方在 ERP 只显示短名。1.12.22 起另报 PRENAM：显示名 = 前缀 + 核心名；
        # 已同步的档第一次改成全名（一本账套八九成档带前缀）只改名称这一列，不读出整份、不 save（不留修改记录）
        from unittest import mock
        old = [{"code": f"V{i:03d}", "name": f"ทดสอบ {i}", "tax_id": "", "branch": "00000"} for i in range(4)]
        self.assertEqual(self.sync._parties("ERP Supplier", "CO-1", "T.9", old, self.sync._supplier_fields), 4)
        new = [{**row, "prename": "ร้าน" if i % 2 else ""} for i, row in enumerate(old)]
        with mock.patch.object(frappe, "get_doc", side_effect=AssertionError("a rename must not read or save the row")):
            self.assertEqual(self.sync._parties("ERP Supplier", "CO-1", "T.9", new, self.sync._supplier_fields), 2)
            self.assertEqual(self.sync._parties("ERP Supplier", "CO-1", "T.9", new, self.sync._supplier_fields), 0)
        names = sorted(row["supplier_name"] for row in fake.STATE.db.table("ERP Supplier").values())
        self.assertEqual(names, ["ทดสอบ 0", "ทดสอบ 2", "ร้าน ทดสอบ 1", "ร้าน ทดสอบ 3"])
        self.assertEqual(len(fake.STATE.db.table("ERP Supplier")), 4)  # 按编码认档，没有一条当成新的

    def test_a_name_that_differs_only_by_spaces_is_kept_as_written(self):
        # 人在 ERP 建的「ร้านลีฟทดสอบ 1115」推进 Express 成 PRENAM ร้าน + 核心名；同步回来不改成「ร้าน ลีฟทดสอบ 1115」
        made = self.supplier(supplier_name="ร้านลีฟทดสอบ 1115", express_code="S9", express_company="CO-1",
                             branch_type="head_office")
        rows = [{"code": "S9", "name": "ลีฟทดสอบ 1115", "prename": "ร้าน", "tax_id": "", "branch": "00000"}]
        self.sync._parties("ERP Supplier", "CO-1", "T.9", rows, self.sync._supplier_fields)
        self.assertEqual(fake.STATE.db.table("ERP Supplier")[made]["supplier_name"], "ร้านลีฟทดสอบ 1115")

    def test_a_code_of_another_ledger_never_rewrites_the_record_into_another_company(self):
        """12-27 D-139：公司换了账本，两边都有 S001、却是两家。原来同步按编码认领，把旧档整条改写成另一家，挂着它的旧单对方跟着变。"""
        one, two = "0105536000315", "0105558000001"
        made = self.supplier(supplier_name="บริษัท เอ จำกัด", tax_id=one, express_code="S001", express_company="CO-1", ledger="express",
                             branch_type="head_office")
        table = fake.STATE.db.table("ERP Supplier")
        for ledger, tax, name in (("mrerp", two, "บี จำกัด"), ("mrerp", "", "บี จำกัด")):
            rows = [{"code": "S001", "name": name, "tax_id": tax, "branch": "00000"}]
            self.sync._parties("ERP Supplier", "CO-1", "T.9", rows, self.sync._supplier_fields, ledger)
            self.assertEqual((table[made]["supplier_name"], table[made]["tax_id"], table[made]["is_active"]), ("บริษัท เอ จำกัด", one, 0))
            self.assertEqual(len(table), 2)  # 另建一条，再同步一次也还是这一条
        [other] = [key for key in table if key != made]
        self.assertEqual([table[other][field] for field in ("express_code", "ledger", "is_active")], ["S001", "mrerp", 1])
        # 换回来：认回原来那条、重新启用，另一条停用
        rows = [{"code": "S001", "name": "เอ จำกัด", "prename": "บริษัท", "tax_id": one, "branch": "00000"}]
        self.sync._parties("ERP Supplier", "CO-1", "T.9", rows, self.sync._supplier_fields)
        self.assertEqual((table[made]["is_active"], table[other]["is_active"], len(table)), (1, 0, 2))

    def test_the_same_party_in_the_new_ledger_keeps_its_record(self):
        """换账本后编码相同、又是同一家（税号相同，或比不出税号而名称相同）：照旧认回那一条。同一本账里改税号、改名也照旧更新。"""
        one, two = "0105536000315", "0105558000001"
        cases = ((one, "เอ", "mrerp", one, "เอ (ใหม่)"), ("", "เอ", "mrerp", one, "เอ"), (one, "เอ", "mrerp", "", "เอ"),
                 (one, "เอ", "express", two, "เอ"), (one, "เอ", "express", one, "ซี"), ("", "เอ", "express", two, "ซี"), (None, "เอ", "", one, "เอ"))
        for number, (old_tax, old_name, ledger, tax, name) in enumerate(cases):
            company = f"CO-{number}"
            made = self.supplier(supplier_name=old_name, tax_id=old_tax, express_code="S001", express_company=company, ledger="express",
                                 branch_type="head_office")
            rows = [{"code": "S001", "name": name, "tax_id": tax, "branch": "00000"}]
            self.sync._parties("ERP Supplier", company, "T.9", rows, self.sync._supplier_fields, ledger or None)
            mine = {key: row for key, row in fake.STATE.db.table("ERP Supplier").items() if row["express_company"] == company}
            self.assertEqual((list(mine), mine[made]["supplier_name"], mine[made]["is_active"]), ([made], name, 1), (number, ledger))
        # 同一本账里编码换给了税号、名称都不同的另一家：不改写原来那条
        made = self.supplier(supplier_name="เอ", tax_id=one, express_code="S001", express_company="CO-9", ledger="express", branch_type="head_office")
        self.sync._parties("ERP Supplier", "CO-9", "T.9", [{"code": "S001", "name": "ซี", "tax_id": two, "branch": "00000"}], self.sync._supplier_fields)
        self.assertEqual(fake.STATE.db.table("ERP Supplier")[made]["supplier_name"], "เอ")

    def test_a_record_claimed_before_the_write_is_not_the_other_ledgers(self):
        """写入前按账套认领（`claim`）：同码的旧档是另一家时不重新启用它，另建一条。"""
        one, two = "0105536000315", "0105558000001"
        made = self.supplier(supplier_name="เอ", tax_id=one, express_code="S001", express_company="CO-1", ledger="mrerp", is_active=0,
                             branch_type="head_office")
        same = {"supplier_name": "เอ", "tax_id": one, "express_code": "S001", "express_company": "CO-1", "ledger": "express", "is_active": 1}
        self.assertNotEqual(self.sync._claim_locked("ERP Supplier", "CO-1", {}, {**same, "supplier_name": "บี", "tax_id": two}, "S001"), made)
        self.assertEqual(fake.STATE.db.table("ERP Supplier")[made]["is_active"], 0)
        self.assertEqual(self.sync._claim_locked("ERP Supplier", "CO-1", {}, same, "S001"), made)

    def goods(self):
        """物料表：新建的有名字，没有单位表。"""
        real, products = frappe.db.sql, __import__("pearnly_erp_portal.products.service", fromlist=["service"])
        for patcher in (mock.patch.object(frappe.db, "sql", lambda query, *a, **k: [] if "tabERP Product Unit" in query else real(query, *a, **k)),
                        mock.patch.object(products, "taken", lambda *a, **k: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        fake.STATE.controllers["ERP Product"] = fake.STATE.controllers["ERP Supplier"]
        return fake.STATE.db.table("ERP Product")

    def test_a_claim_from_one_book_is_not_the_other_books_record_with_the_same_code(self):
        """D-257：几本账套里同一个编码是不同的家 / 不同的物料。认领时没税号的比名称；物料另建一条不带编码的，写账时按名称找。只有一本的照旧认编码。"""
        table = fake.STATE.db.table("ERP Supplier")
        here = {"supplier_name": "เอ", "tax_id": "", "express_code": "S001", "express_company": "CO-1", "ledger": "express", "is_active": 1}
        made = self.supplier(**here, branch_type="head_office")
        goods = self.goods()
        goods["PRD-1"] = {"name": "PRD-1", "product_name": "ตะไบ TK01", "express_code": "PN00090", "express_company": "CO-1", "is_active": 1, "creation": "1"}
        wrench = {"product_name": "ประแจ LV27A", "express_code": "PN00090", "express_company": "CO-1", "ledger": "express", "is_active": 1}
        there = {"key": "k-there", "label": "TEST"}
        with mock.patch.object(self.sync.book_codes, "several", lambda row: False):
            self.assertEqual(self.sync._claim_locked("ERP Supplier", "CO-1", there, {**here, "supplier_name": "บี"}, "S001"), made)
            self.assertEqual(self.sync._claim_locked("ERP Product", "CO-1", there, wrench, "PN00090"), "PRD-1")
        with mock.patch.object(self.sync.book_codes, "several", lambda row: True):
            self.assertEqual(self.sync._claim_locked("ERP Supplier", "CO-1", there, dict(here), "S001"), made)
            other = self.sync._claim_locked("ERP Supplier", "CO-1", there, {**here, "supplier_name": "บี"}, "S001")
            self.assertNotEqual(other, made)
            self.assertEqual((table[other]["express_code"], table[other]["express_claimed_from"]), ("S001", "k-there"))
            self.assertEqual(self.sync._claim_locked("ERP Product", "CO-1", there, {**wrench, "product_name": "ตะไบ  TK01"}, "PN00090"), "PRD-1")
            apart = self.sync._claim_locked("ERP Product", "CO-1", there, wrench, "PN00090")
            self.assertNotEqual(apart, "PRD-1")
            self.assertEqual((goods[apart]["product_name"], goods[apart].get("express_code"), goods[apart]["express_company"]), ("ประแจ LV27A", None, "CO-1"))
            self.assertEqual(goods["PRD-1"]["product_name"], "ตะไบ TK01")
            # 每次预选都会再认一次：接着用上面那件，不再建（票面写法差一点也是它）
            self.assertEqual(self.sync._claim_locked("ERP Product", "CO-1", there, {**wrench, "product_name": "ประแจ LV-27A"}, "PN00090"), apart)
            self.assertNotEqual(self.sync._claim_locked("ERP Product", "CO-1", {"key": "k-third"}, wrench, "PN00090"), apart)
        # 只有别的那本认领来的那一家时，现用那本同码的另建一条，不拿它改写
        alone = self.supplier(**{**here, "express_company": "CO-7", "supplier_name": "บี", "express_claimed_from": "k-there"}, branch_type="head_office")
        self.sync._parties("ERP Supplier", "CO-7", "T.9", [{"code": "S001", "name": "เอ", "tax_id": "", "branch": "00000"}], self.sync._supplier_fields, book_key="k-here")
        self.assertEqual(table[alone]["supplier_name"], "บี")
        self.assertEqual(sorted(row["supplier_name"] for row in table.values() if row["express_company"] == "CO-7"), ["บี", "เอ"])
        # 现用那本同步：别的那本认领来的那一家不改写、不停用，这本的照旧认回
        self.sync._parties("ERP Supplier", "CO-1", "T.9", [{"code": "S001", "name": "เอ", "tax_id": "", "branch": "00000"}], self.sync._supplier_fields,
                           book_key="k-here")
        self.assertEqual([(table[name]["supplier_name"], table[name]["is_active"]) for name in (made, other)], [("เอ", 1), ("บี", 1)])

    def test_the_current_books_sync_does_not_turn_the_other_books_item_into_its_own(self):
        """D-257：别的那本先认领来的 PN00090，现用那本后来也有了 PN00090、是另一件：那一件不改写、不停用，编码让给现用那本的新档。"""
        goods = self.goods()
        # 从现用这本来的，在账本里改了名：照旧更新它，不另建
        goods["PRD-0"] = {"name": "PRD-0", "product_name": "ชื่อเดิม", "express_code": "PN00090", "express_company": "CO-1", "is_active": 1, "ledger": "express", "creation": "1"}
        self.sync._products("CO-1", "T.9", {"products": [{"code": "PN00090", "name": "ชื่อใหม่", "kind": "stock"}], "units": []}, book_key="k-here")
        self.assertEqual([(row["product_name"], row["express_code"]) for row in goods.values()], [("ชื่อใหม่", "PN00090")])
        for case, title, kept in (("another", "ประแจ LV27A", True), ("same", "ตะไบ TK01", False)):
            with self.subTest(case=case):
                goods.clear()
                goods["PRD-1"] = {"name": "PRD-1", "product_name": title, "express_code": "PN00090", "express_company": "CO-1", "is_active": 1,
                                  "express_claimed_from": "k-there", "ledger": "express", "creation": "1"}
                self.sync._products("CO-1", "T.9", {"products": [{"code": "PN00090", "name": "ตะไบ TK01", "kind": "stock"}], "units": []}, book_key="k-here")
                self.assertEqual((goods["PRD-1"]["product_name"], goods["PRD-1"]["is_active"]), (title, 1))
                self.assertEqual(goods["PRD-1"].get("express_code"), None if kept else "PN00090")
                self.assertEqual([row["product_name"] for row in goods.values() if row.get("express_code") == "PN00090"], ["ตะไบ TK01"])
                self.assertEqual(len(goods), 2 if kept else 1)

    def test_what_a_person_typed_on_an_erp_record_is_not_wiped_by_an_empty_ledger_cell(self):
        """D-189（12-28 真机）：ERP 里建的供应商、客户填了电话、地址，写进 Express（新档不带电话）后同步回来被空的盖掉。账本里有的照账本；
        从 Express 同步来的档照旧完全照账本（10-22：账本清空了，这里也清空）。"""
        for doctype, name, phone, fields in (("ERP Supplier", "supplier_name", "phone", self.sync._supplier_fields),
                                             ("ERP Customer", "customer_name", "contact_phone", self.sync._customer_fields)):
            table = fake.STATE.db.table(doctype)
            for ledger in ("express", "mrerp"):
                table.clear()
                base = {"is_active": 1, "branch_type": "head_office" if phone == "phone" else None, "party_type": "person", "express_company": "CO-1", "ledger": ledger}
                table["MINE"] = {**base, "name": "MINE", name: "ร้านเอ", phone: "02-111-2828", "address": "99/28", "express_code": "S1"}
                table["SYNCED"] = {**base, "name": "SYNCED", name: "ร้านบี", phone: "02-1", "address": "1", "express_code": "S2", "express_book": "T.9"}
                empty = [{"code": code, "name": label, "tax_id": "", "branch": "00000"} for code, label in (("S1", "ร้านเอ"), ("S2", "ร้านบี"))]
                self.sync._parties(doctype, "CO-1", "T.9", empty, fields, ledger)
                seen = {key: (row.get(phone) or "", row.get("address") or "") for key, row in table.items()}
                self.assertEqual(seen, {"MINE": ("02-111-2828", "99/28"), "SYNCED": ("", "")}, (doctype, ledger))
                self.assertEqual(self.sync._parties(doctype, "CO-1", "T.9", empty, fields, ledger), 0)  # 再同步一次不当成有改动
                self.sync._parties(doctype, "CO-1", "T.9", [{**empty[0], "phone": "02-9", "address": "7"}, empty[1]], fields, ledger)
                self.assertEqual((table["MINE"][phone], table["MINE"]["address"]), ("02-9", "7"))

    def test_a_barcode_typed_in_erp_is_not_wiped_by_an_item_without_one(self):
        """D-189 同类：ERP 里建的物料有条码，随单新建到 Express 时不带；同步回来留着。从 Express 同步来的物料照旧跟着清空。"""
        import types
        from unittest import mock
        table = fake.STATE.db.table("ERP Product")
        table.clear()
        base = {"is_active": 1, "ledger": "express", "express_company": "CO-1", "base_unit": "ชิ้น", "unit": "ชิ้น", "unit_price": 0, "price_set": 0,
                "express_stock": 1, "units": []}
        table["MINE"] = {**base, "name": "MINE", "code": "P1", "product_name": "a", "barcode": "8850001", "express_code": "P1"}
        table["SYNCED"] = {**base, "name": "SYNCED", "code": "P2", "product_name": "b", "barcode": "8850002", "express_code": "P2", "express_book": "T.9"}
        rows = [{"code": "P1", "name": "a"}, {"code": "P2", "name": "b"}]
        written = {}
        service = types.ModuleType("pearnly_erp_portal.products.service")
        service.taken = lambda *a, **k: True
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.products.service": service}), \
                mock.patch.object(sys.modules.get("pearnly_erp_portal.products") or __import__("pearnly_erp_portal.products", fromlist=["x"]), "service", service, create=True), \
                mock.patch.object(frappe.db, "sql", lambda *a, **k: [], create=True), \
                mock.patch.object(self.sync, "_upsert", lambda doctype, name, values, current=None: written.update({name: values}) or 0):
            self.sync._products("CO-1", "T.9", {"products": rows, "units": []})
            self.assertEqual(("barcode" in written["MINE"], written["SYNCED"]["barcode"]), (False, None))
            self.sync._products("CO-1", "T.9", {"products": [{**rows[0], "barcode": "777"}, rows[1]], "units": []})
            self.assertEqual(written["MINE"]["barcode"], "777")  # 账本里有的照账本
            # 账本里这个条码挂在另一件上：不留，让给它（留着的话那一件永远拿不到，扫出来是错的物料）
            self.sync._products("CO-1", "T.9", {"products": [rows[0], {**rows[1], "barcode": "8850001"}], "units": []})
            self.assertEqual(written["MINE"]["barcode"], None)

    def test_a_local_record_is_claimed_by_its_full_or_its_core_name(self):
        short = self.supplier(supplier_name="ลีฟ", branch_type="head_office")
        full = self.supplier(supplier_name="บริษัท เอ จำกัด", branch_type="head_office")
        rows = [{"code": "S1", "name": "ลีฟ", "prename": "ร้าน", "tax_id": "", "branch": "00000"},
                {"code": "S2", "name": "เอ จำกัด", "prename": "บริษัท", "tax_id": "", "branch": "00000"}]
        self.sync._parties("ERP Supplier", "CO-1", "T.9", rows, self.sync._supplier_fields)
        table = fake.STATE.db.table("ERP Supplier")
        self.assertEqual((table[short]["express_code"], table[short]["supplier_name"]), ("S1", "ร้าน ลีฟ"))
        self.assertEqual((table[full]["express_code"], table[full]["supplier_name"]), ("S2", "บริษัท เอ จำกัด"))
        self.assertEqual(len(table), 2)

    def test_a_book_change_rewrites_nothing_and_new_rows_go_through_the_bulk_path(self):
        # 11-13 生产 testerp CO-00146：现用账套从「T.8 …」换成「9.…」，一万多条客户因档上的 express_book 不同全部重写。
        # 档上的 express_book 只在新建时记、不比对；新建的行走批量写，已有的行不走
        rows = [{"code": f"V{i:03d}", "name": f"ผู้ขาย {i}", "tax_id": "", "branch": "00000"} for i in range(5)]
        self.assertEqual(self.sync._parties("ERP Supplier", "CO-1", "T.8 old", rows, self.sync._supplier_fields), 5)
        self.assertEqual(self.bulk_calls, [("ERP Supplier", 5)])
        with mock.patch.object(frappe, "get_doc", side_effect=AssertionError("a book change must not rewrite rows")):
            self.assertEqual(self.sync._parties("ERP Supplier", "CO-1", "9. new", rows, self.sync._supplier_fields), 0)
        books = {row.get("express_book") for row in fake.STATE.db.table("ERP Supplier").values()}
        self.assertEqual(books, {"T.8 old"})
        self.assertEqual(self.bulk_calls, [("ERP Supplier", 5)])
        self.assertNotIn("express_book", self.sync.SYNC_FIELDS)

    def test_sync_jobs_take_the_masters_lane_once_the_bench_lists_it(self):
        conf = getattr(frappe, "conf", None)
        self.addCleanup(setattr, frappe, "conf", conf)
        frappe.conf = {"workers": {"erp_masters": {"timeout": 3900}}}
        self.assertEqual(self.sync.lane(), "erp_masters")
        frappe.conf = {"workers": {}}
        self.assertEqual(self.sync.lane(), "long")  # 没登记的 bench（旧测试栈）退回 long，不排进没人取的队列

    def test_manual_sync_only_starts_and_the_job_records_what_happened(self):
        # 手动同步：请求里只发起读取、排后台任务，不等不落库；任务做完（或出错）结果记在公司上并推给发起人
        from unittest import mock
        fake.STATE.db.table("ERP Company")["CO-1"] = {"name": "CO-1", "tax_id": OWN, "branch": "00012"}
        frappe.session.user = "admin@x"
        queued, pushed = [], []
        book_row = {"key": "a" * 40, "path": PATH, "label": "T.9"}
        made = {"request": "R1", "status": "done"}
        with mock.patch.object(self.sync.target, "current", lambda row, day: book_row, create=True), \
                mock.patch.object(self.sync, "requests", mock.Mock(find=lambda kind, key: made)), \
                mock.patch.object(frappe, "enqueue", lambda *a, **kw: queued.append(kw), create=True):
            self.assertEqual(self.sync.start("CO-1"), {"state": "reading", "book": book_row, "made": made})
        self.assertEqual(queued[0]["company"], "CO-1")  # 读好了也不在请求里落库
        self.assertEqual(list(self.cache["erp-express-sync-notify:CO-1"]), ["admin@x"])  # 自动那件做完也推给本人
        self.assertEqual(fake.STATE.db.table("ERP Company")["CO-1"]["express_sync_state"], "reading")
        self.assertTrue(self.cache.pop("erp-express-dirty:CO-1"))  # 点之前就读好的那件不算这次请的：落完再读一轮（12-22）；下面只看出错怎么记
        errors = []
        with mock.patch.object(self.sync, "_sync_once", side_effect=RuntimeError("disk full")), \
                mock.patch.object(frappe, "log_error", lambda **kw: errors.append(kw), create=True), \
                mock.patch.object(frappe, "publish_realtime", lambda event, data, **kw: pushed.append((event, data, kw)),
                                  create=True):
            result = self.sync.sync("CO-1")
        company = fake.STATE.db.table("ERP Company")["CO-1"]
        self.assertEqual((result["state"], company["express_sync_state"]), ("failed", "failed"))
        self.assertIn("disk full", company["express_sync_note"])  # 不静默：原因记在公司上、另记 Error Log
        self.assertEqual(len(errors), 1)
        self.assertEqual((pushed[0][0], pushed[0][1]["state"], pushed[0][2]["user"]),
                         ("pearnly_erp_express_sync", "failed", "admin@x"))

    def test_a_failed_masters_read_records_the_computers_that_read_it(self):
        # 用户 12-14：公司页「同步失败」后面带上试过的电脑名；电脑都读坏了才停（换台由共用读通道做，见 test_cc_desktop_channel）
        from unittest import mock
        fake.STATE.db.table("ERP Company")["CO-1"] = {"name": "CO-1", "tax_id": OWN, "branch": "00012"}
        book_row = {"key": "a" * 40, "path": PATH, "label": "T.9"}
        last = {"request": "R1", "status": "failed", "code": "account_unreadable", "device": "PCD-2", "tried": ["PCD-1"]}
        labels = {"PCD-1": "OFFICE-1", "PCD-2": "OFFICE-2"}
        with mock.patch.object(self.sync.target, "current", lambda row, day: book_row, create=True), \
                mock.patch.object(self.sync, "requests", mock.Mock(find=lambda kind, key: None, latest=lambda kind, key: last)), \
                mock.patch("pearnly_core.cc_desktop.devices.label", lambda name: labels[name]):
            found = self.sync._request("CO-1")
            self.sync._record("CO-1", found)
        company = fake.STATE.db.table("ERP Company")["CO-1"]
        self.assertEqual((company["express_sync_state"], company["express_sync_note"], company["express_sync_computers"]),
                         ("failed", "account_unreadable", "OFFICE-1, OFFICE-2"))
        self.sync._record("CO-1", {"state": "reading"})
        self.assertIsNone(fake.STATE.db.table("ERP Company")["CO-1"]["express_sync_computers"])
        js = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/company.js").read_text(encoding="utf-8")
        self.assertIn("express.express_sync_computers ? ` · ${express.express_sync_computers}`", js)
        # 12-16 真机：账套被独占读不成时页面露原码「account_busy · 电脑名」——电脑端原因码用已有词条（同 Cowork 读回卡）
        for code, key in (("account_busy", "operator.report.reason.account_busy"),
                          ("account_unreadable", "operator.report.reason.account_set_unavailable"),
                          ("account_unreachable", "operator.report.reason.account_set_unavailable"),
                          ("account_tables_missing", "operator.report.reason.account_set_unavailable")):
            self.assertIn(f'{code}: "{key}"', js.split("const SYNC_NOTES = {", 1)[1].split("};", 1)[0])

    def test_a_chosen_book_read_by_the_computer_lands_when_preparing(self):
        # 10-23 第 3 轮：同期几份账套时人选的那份不是主档同步读的那份，读好了也没人落地，单据一直「正在读取」
        import gzip
        import types
        from unittest import mock
        key = "af714e1f" + "0" * 32
        data = {"version": 2, "customers": CUSTOMERS, "suppliers": SUPPLIERS, "products": PRODUCTS}
        dropped = []
        done = types.SimpleNamespace(find=lambda kind, request_key: {"request": "R1", "status": "done"},
                                     result=lambda name: (gzip.compress(json.dumps(data).encode()), {}),
                                     take=lambda name: dropped.append(name) or (gzip.compress(json.dumps(data).encode()), {}),
                                     drop=dropped.append, waiting=lambda *a: None, create=lambda *a, **k: None)
        fake.STATE.db.table("ERP Company")["CO-1"] = {"name": "CO-1", "tax_id": OWN, "branch": "00012"}
        with mock.patch.object(self.sync, "requests", done), \
                mock.patch.object(self.sync.target, "current", lambda row, day: {"key": "f" * 40}, create=True):
            self.sync.ensure("CO-1", {"key": key, "label": "T.9", "path": PATH})
        self.assertEqual(facts.load(key)["suppliers"], SUPPLIERS)  # 账套资料落地，下一次准备就有
        self.assertEqual(dropped, ["R1"])
        self.assertEqual(fake.STATE.db.table("ERP Supplier"), {})  # 不是这家公司现用的那份：不落进 ERP 主档
        # 是现用的那份：准备可能在网页请求里，这里只排后台任务落库
        queued = []
        with mock.patch.object(self.sync, "requests", done), \
                mock.patch.object(self.sync.target, "current", lambda row, day: {"key": key}, create=True), \
                mock.patch.object(frappe, "enqueue", lambda method, **kw: queued.append((method, kw)), create=True):
            self.sync.ensure("CO-1", {"key": key, "label": "T.9", "path": PATH})
        self.assertEqual([(method, kw["book_key"]) for method, kw in queued],
                         [("pearnly_erp_portal.express.masters.land", key)])
        self.assertEqual(fake.STATE.db.table("ERP Supplier"), {})

    def test_a_read_book_no_company_uses_is_read_again_and_only_stored(self):
        # 12-18 账套盯守范围：读过、非现用的那本报主档变了，请电脑重读；读回只存成账套资料，不落 ERP 主档
        import gzip
        import types
        from unittest import mock
        from pearnly_core.cc_desktop import books as cc_books
        key = "af714e1f" + "2" * 32
        book = {"key": key, "label": "T.8", "path": PATH, "root": ""}
        data = {"version": 2, "customers": CUSTOMERS, "suppliers": SUPPLIERS, "products": PRODUCTS}
        state = {"made": None}
        created, dropped = [], []
        fake_requests = types.SimpleNamespace(
            find=lambda kind, request_key: state["made"], waiting=lambda *a: None,
            create=lambda kind, request_key, params, **kw: created.append((request_key, params, kw["book_key"])),
            result=lambda name: (gzip.compress(json.dumps(data).encode()), {}), drop=dropped.append,
            take=lambda name: dropped.append(name) or (gzip.compress(json.dumps(data).encode()), {}))
        with mock.patch.object(self.sync, "requests", fake_requests), \
                mock.patch.object(cc_books, "find", lambda found_key: book if found_key == key else None):
            self.assertEqual(self.sync.refresh(key), self.sync.READING)
            self.assertEqual(created, [("erp_masters:" + key, {"account_set": PATH, "account_root": ""}, key)])
            state["made"] = {"request": "R3", "status": "leased"}   # 在读：记一笔，存完再读一轮
            self.assertEqual(self.sync.refresh(key), self.sync.READING)
            self.assertEqual(len(created), 1)
            state["made"] = {"request": "R3", "status": "done"}
            self.sync.store(key)
        self.assertEqual(facts.load(key)["suppliers"], SUPPLIERS)
        self.assertTrue(facts.exists(key))
        self.assertEqual(dropped, ["R3", "R3"])                    # 存下取走一次；再读一轮把同一件（变动前）作废
        self.assertEqual(len(created), 2)
        self.assertEqual(fake.STATE.db.table("ERP Supplier"), {})  # 不落 ERP 主档
        self.assertFalse(facts.exists("not-a-key"))

    def test_a_read_another_path_already_took_uses_the_facts_it_saved(self):
        """集成 12-19 审查：写账准备（`ensure` → `_land`）与非现用账套的后台存资料（`store`）同时取同一件读好的结果——后到的那路
        排他取件取不到（`requests.take` 回 None），改用前一路刚存下的账套资料，不当成读失败、也不清掉资料。"""
        key = "af714e1f" + "1" * 32
        saved = {"version": 2, "customers": CUSTOMERS, "suppliers": SUPPLIERS, "products": PRODUCTS}
        facts.save(key, saved)
        gone = types.SimpleNamespace(take=lambda name: None)
        from unittest import mock
        with mock.patch.object(self.sync, "requests", gone):
            self.assertEqual(self.sync._store({"key": key}, {"request": "R9", "status": "done"})["suppliers"], SUPPLIERS)
        self.assertEqual(facts.load(key)["suppliers"], SUPPLIERS)

    def test_a_read_with_an_empty_chart_neither_replaces_the_facts_nor_lands(self):
        # 12-14 erpcowork（Cowork 同类）：一次读回「成功」但科目表 0 条，整份盖掉好的账套资料。ERP 落库还会把同步来的客户、供应商、
        # 物料都当成 Express 里没有了而停用：空科目表的一次读不存、不落，原来那份照用，请求作废、下次同步重读
        import gzip
        import types
        from unittest import mock
        key = "af714e1f" + "1" * 32
        good = {"version": 2, "customers": CUSTOMERS, "suppliers": SUPPLIERS, "products": PRODUCTS,
                "facts": {"accounts": [{"code": "4100", "name": "Sales"}]}}
        facts.save(key, good)
        empty = {"version": 2, "customers": [], "suppliers": [], "products": [], "facts": {"accounts": []}}
        dropped = []
        done = types.SimpleNamespace(find=lambda kind, request_key: {"request": "R2", "status": "done"},
                                     result=lambda name: (gzip.compress(json.dumps(empty).encode()), {}),
                                     take=lambda name: dropped.append(name) or (gzip.compress(json.dumps(empty).encode()), {}),
                                     drop=dropped.append, waiting=lambda *a: None, create=lambda *a, **k: None)
        fake.STATE.db.table("ERP Company")["CO-1"] = {"name": "CO-1", "tax_id": OWN, "branch": "00012"}
        landed = []
        with mock.patch.object(self.sync, "requests", done), \
                mock.patch.object(self.sync, "apply", lambda *a, **k: landed.append(a) or {}), \
                mock.patch.object(self.sync.target, "current", lambda row, day: {"key": key}, create=True):
            found = self.sync._land("CO-1", {"key": key, "label": "T.9", "path": PATH}, {"request": "R2", "status": "done"})
        self.assertEqual(found, {"state": "masters_invalid"})
        self.assertEqual((facts.load(key)["suppliers"], landed, dropped), (SUPPLIERS, [], ["R2"]))
        self.assertTrue(self.sync.empty_chart(empty))
        self.assertFalse(self.sync.empty_chart(good))
        self.assertFalse(self.sync.empty_chart({"customers": []}))   # 旧版不带科目表的照旧

    def read_back(self, key, read, meta=None, hours=0, request="R7"):
        """这份账套读回 ``read``（离第一次 ``hours`` 小时）→ 存下的那份。"""
        import copy
        import gzip
        from datetime import datetime, timedelta
        from unittest import mock
        from pearnly_core.cc_desktop import devices
        taken = types.SimpleNamespace(take=lambda name: (gzip.compress(json.dumps(copy.deepcopy(read)).encode()), meta))
        with mock.patch.object(self.sync, "requests", taken), \
                mock.patch.object(devices, "now", lambda: datetime(2026, 12, 20, 3) + timedelta(hours=hours)):
            return self.sync._store({"key": key}, {"request": request, "status": "done"})

    ACCOUNTS_READ = {"accounts": [{"code": "4100", "name": "Sales"}]}

    def test_a_table_that_went_empty_keeps_the_last_one_instead_of_retiring_it(self):
        # 12-20：读取那一刻表文件不在（Express 整理账套时换文件），CC 桌面版当缺表给 []；科目表不空照样存、落库时同步来的档全停用。
        # 原来那份里不空、这次空的几张先沿用上次（记着各自第一次读到空的时刻），其余照新的；原来就空的照空、各仓结存照新的
        key = "af714e1f" + "3" * 32
        warehouses, groups = [{"code": "01", "name": "Main"}], [{"code": "ST01", "fit": True}]
        facts.save(key, {"version": 2, "customers": CUSTOMERS, "suppliers": SUPPLIERS, "products": PRODUCTS,
                         "warehouses": warehouses, "departments": [], "salesmen": [{"code": "S1"}],
                         "stock": [{"code": "ICE-01", "loc": "01", "qty": "5"}],
                         "facts": {**self.ACCOUNTS_READ, "catalog": {"isacc_candidates": groups}},
                         facts.WRITTEN: {"customers": [{"code": "C99", "name": "Written"}],
                                         "suppliers": [{"code": "S99", "name": "Written"}]}})
        read = {"version": 2, "customers": [], "suppliers": SUPPLIERS[:1], "products": [], "warehouses": [],
                "departments": [], "salesmen": [], "stock": [],
                "facts": {**self.ACCOUNTS_READ, "catalog": {"isacc_candidates": []}}}
        stored = self.read_back(key, read, {"folder": "T9", "counts": {"customers": 0}})
        self.assertEqual((stored["customers"], stored["products"], stored["warehouses"]), (CUSTOMERS, PRODUCTS, warehouses))
        self.assertEqual((stored["suppliers"], stored["departments"], stored["stock"]), (SUPPLIERS[:1], [], []))
        self.assertEqual((stored["salesmen"], stored["facts"]["catalog"]["isacc_candidates"]), ([{"code": "S1"}], groups))
        saved = facts.load(key)
        self.assertEqual(saved["customers"], CUSTOMERS)
        # 沿用的那张连同写成回执带回的新建行一起留；读回了的那张照旧以读回为准
        self.assertEqual(saved[facts.WRITTEN], {"customers": [{"code": "C99", "name": "Written"}]})
        self.assertEqual((saved["read_meta"]["folder"], saved["read_meta"]["counts"]), ("T9", {"customers": 0}))
        self.assertEqual(sorted(saved["read_meta"]["empty_since"]),
                         ["customers", "isacc_candidates", "products", "salesmen", "warehouses"])
        # 下一次读回不空：照常换成那份、不再计时
        back = {**read, "customers": [{"code": "C02", "name": "New", "tax_id": "", "branch": "00000"}]}
        self.assertEqual(self.read_back(key, back, hours=1)["customers"][0]["code"], "C02")
        self.assertNotIn("customers", facts.load(key)["read_meta"]["empty_since"])

    def test_departments_read_back_empty_keep_the_last_list_unless_the_code_table_was_read(self):
        # 部门（`masters._departments` 按读回的清单停用账本里没有了的）：代码表这次没读出来（部门、仓库、单位同出一张表，都空）
        # 先沿用上次那份，落库时一条不停用；仓库读到了 = 代码表读到了，部门的空就是真的没有了
        key = "af714e1f" + "9" * 32
        departments, warehouses = [{"code": "00", "name": "HQ"}, {"code": "SALE", "name": "Sales"}], [{"code": "01", "name": "Main"}]
        full = {"version": 2, "customers": CUSTOMERS, "suppliers": SUPPLIERS, "products": PRODUCTS, "warehouses": warehouses,
                "departments": departments, "facts": self.ACCOUNTS_READ}
        self.read_back(key, full)
        unread = self.read_back(key, {**full, "departments": [], "warehouses": []}, hours=1)
        self.assertEqual((unread["departments"], unread["warehouses"]), (departments, warehouses))
        self.assertIn("departments", facts.load(key)["read_meta"]["empty_since"])
        self.assertEqual(self.read_back(key, {**full, "departments": []}, hours=2)["departments"], [])

    def test_a_table_that_stays_empty_for_a_day_is_cleared_for_real(self):
        # 账套里真把这几类删光了：连续读空满一天照落（ERP 每天至少整读一次），不会一直停在旧的
        key = "af714e1f" + "4" * 32
        full = {"version": 2, "customers": CUSTOMERS, "suppliers": SUPPLIERS, "products": PRODUCTS, "facts": self.ACCOUNTS_READ}
        emptied = {**full, "suppliers": []}
        self.read_back(key, full)
        self.assertEqual(self.read_back(key, emptied, hours=1)["suppliers"], SUPPLIERS)
        self.assertEqual(self.read_back(key, emptied, hours=24)["suppliers"], SUPPLIERS)   # 差一小时
        stored = self.read_back(key, emptied, hours=25)
        self.assertEqual((stored["suppliers"], stored["customers"]), ([], CUSTOMERS))
        self.assertNotIn("empty_since", facts.load(key).get("read_meta") or {})
        self.assertEqual(self.read_back(key, emptied, hours=26)["suppliers"], [])

    def test_a_read_someone_asked_for_by_hand_lands_what_it_finds_once(self):
        # 用户 12-22：人点「同步 Express」当场生效，同 Cowork「重新读取」；只认读回的那一次，读回空科目表（没读出来）的不算
        from unittest import mock
        key = "af714e1f" + "6" * 32
        fake.STATE.db.table("ERP Company")["CO-1"] = {"name": "CO-1", "tax_id": OWN, "branch": "00012"}
        book_row = {"key": key, "path": PATH, "label": "T.9"}
        full = {"version": 2, "customers": CUSTOMERS, "suppliers": SUPPLIERS, "products": PRODUCTS, "facts": self.ACCOUNTS_READ}
        emptied = {**full, "suppliers": [], "products": []}
        def click(waiting=None, made=None):
            with mock.patch.object(self.sync.target, "current", lambda row, day: book_row, create=True), \
                    mock.patch.object(self.sync, "requests", mock.Mock(find=lambda kind, wanted: made, waiting=lambda kind, wanted: waiting)), \
                    mock.patch.object(frappe, "enqueue", lambda *a, **kw: None, create=True):
                return self.sync.start("CO-1")["state"]
        self.read_back(key, full)
        self.assertEqual(self.read_back(key, emptied, hours=1)["suppliers"], SUPPLIERS)              # 自动读的：先沿用
        self.assertEqual(click(made={"request": "R7", "status": "requested"}), "reading")
        self.assertIsNone(self.read_back(key, {**emptied, "facts": {"accounts": []}}, hours=1))      # 没读出来：留给真读回的那次
        stored = self.read_back(key, emptied, hours=1)
        self.assertEqual((stored["suppliers"], stored["products"], stored["customers"]), ([], [], CUSTOMERS))
        self.assertNotIn("empty_since", facts.load(key).get("read_meta") or {})
        self.read_back(key, full, hours=2)
        self.assertEqual(self.read_back(key, emptied, hours=3)["suppliers"], SUPPLIERS)              # 点一次只管一次
        self.assertEqual(click(waiting={"reason": "offline"}), "offline")                            # 电脑没开：开了读回来照落
        self.assertEqual(self.read_back(key, emptied, hours=3)["suppliers"], [])
        # 点之前电脑已经在读的那件不算：它照自动读的落，落完再排一轮，那一轮才当场生效
        self.read_back(key, full, hours=4)
        self.cache.pop("erp-express-dirty:CO-1", None)
        self.assertEqual(click(made={"request": "R7", "status": "leased"}), "reading")
        self.assertTrue(self.cache.get("erp-express-dirty:CO-1"))
        self.assertEqual(self.read_back(key, emptied, hours=4)["suppliers"], SUPPLIERS)
        self.assertEqual(self.read_back(key, emptied, hours=4, request="R8")["suppliers"], [])
        self.read_back(key, full, hours=4)
        self.assertEqual(click(waiting={"reason": "update_needed"}), "outdated")                     # 读不了：不留到以后
        self.assertEqual(self.read_back(key, emptied, hours=5)["suppliers"], SUPPLIERS)

    def test_one_class_of_the_code_table_read_back_proves_the_others_empty(self):
        # 单位、仓库、部门同出 ISTAB 一次读：单位读到了，部门的空就是真空，当场照落
        key = "af714e1f" + "5" * 32
        full = {"version": 2, "customers": CUSTOMERS, "units": [{"code": "PC"}], "warehouses": [{"code": "01"}],
                "departments": [{"code": "BKK"}], "facts": self.ACCOUNTS_READ}
        self.read_back(key, full)
        self.assertEqual(self.read_back(key, {**full, "departments": []}, hours=1)["departments"], [])
        self.read_back(key, full, hours=2)
        gone = self.read_back(key, {**full, "units": [], "warehouses": [], "departments": []}, hours=3)
        self.assertEqual((gone["units"], gone["warehouses"], gone["departments"]),
                         (full["units"], full["warehouses"], full["departments"]))

    def test_local_records_are_claimed_only_when_the_tenant_has_one_company(self):
        # 10-24 审查：几家公司时本地档认领进一家，就从别家的列表、选择里消失了
        local = self.supplier(supplier_name="ปตท", tax_id="0107544000108", branch_type="head_office")
        rows = [{"code": "P01", "name": "ปตท", "tax_id": "0107544000108", "branch": "00000"}]
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "is_active": 1}
        table["CO-2"] = {"name": "CO-2", "is_active": 1}
        self.sync._parties("ERP Supplier", "CO-1", "T.9", rows, self.sync._supplier_fields)
        suppliers = fake.STATE.db.table("ERP Supplier")
        self.assertFalse(suppliers[local].get("express_company"))  # 本地档留给各家
        self.assertEqual([row["express_code"] for row in suppliers.values() if row.get("express_company") == "CO-1"],
                         ["P01"])

    def test_a_code_twice_in_the_book_is_one_record_and_old_copies_are_retired(self):
        # 10-24 测试机：Express 客户表里同一个编码两行，ERP 每同步一次多建一条（一家累积到 14 条）
        rows = [{"code": "C1", "name": "หนึ่ง", "tax_id": "", "branch": "00000"},
                {"code": "C1", "name": "หนึ่ง (ซ้ำ)", "tax_id": "", "branch": "00000"},
                {"code": "C 2", "name": "สอง", "tax_id": "", "branch": "00000"},
                {"code": "C\xa02", "name": "สอง (อีกรหัส)", "tax_id": "", "branch": "00000"}]  # 只差空格写法：两件
        old = self.supplier(supplier_name="หนึ่ง", express_code="C1", express_company="CO-1")
        extra = self.supplier(supplier_name="หนึ่ง", express_code="C1", express_company="CO-1")
        self.sync._parties("ERP Supplier", "CO-1", "T.9", rows, self.sync._supplier_fields)
        self.sync._parties("ERP Supplier", "CO-1", "T.9", rows, self.sync._supplier_fields)
        table = fake.STATE.db.table("ERP Supplier")
        active = sorted((row["express_code"], row["name"]) for row in table.values() if row.get("is_active"))
        self.assertEqual([code for code, _name in active], ["C 2", "C1", "C\xa02"])
        self.assertIn(("C1", old), active)  # 认最早的那条，单据里引用的不变
        self.assertEqual(table[extra]["is_active"], 0)

    def test_automatic_syncs_start_a_few_at_a_time_and_land_what_was_read(self):
        # 10-23：上百家公司自动建好后一起排同步。后台进程不空等电脑；同时只发起几家（电脑一本一本读，排多了等过领取时限）
        from unittest import mock
        table = fake.STATE.db.table("ERP Company")
        table["CO-0"] = {"name": "CO-0", "is_active": 1, "express_sync_state": "reading"}
        for i in range(1, 6):
            table[f"CO-{i}"] = {"name": f"CO-{i}", "is_active": 1, "express_sync_state": "ready"}
            self.sync.queue(f"CO-{i}")
        self.assertEqual({table[f"CO-{i}"]["express_sync_state"] for i in range(1, 6)}, {"queued"})
        started, queued = [], []

        def request(company, fresh=False):
            if company == "CO-0":
                return {"state": "reading", "made": {"status": "done"}}
            started.append(company)
            return {"state": "reading", "made": {"status": "requested"}}

        with mock.patch.object(self.sync, "_request", request), mock.patch.object(self.sync, "OPEN_READS", 3), \
                mock.patch.object(frappe, "enqueue", lambda method, **kw: queued.append(kw), create=True):
            self.sync.advance()
        self.assertEqual([(kw["company"], kw["wait"]) for kw in queued], [("CO-0", 0)])  # 读好的排落库，不再等
        self.assertEqual(started, ["CO-1", "CO-2", "CO-3"])
        self.assertEqual([table[f"CO-{i}"]["express_sync_state"] for i in range(1, 6)],
                         ["reading", "reading", "reading", "queued", "queued"])
        self.sync.queue("CO-1")  # 已经在读的不打回排队
        self.assertEqual(table["CO-1"]["express_sync_state"], "reading")
        table["CO-0"]["express_sync_state"] = "syncing"  # 正在落库的：不打回排队（打断的由 advance 收回）
        self.sync.queue("CO-0")
        self.assertEqual(table["CO-0"]["express_sync_state"], "syncing")

    def test_stock_is_not_applied_when_a_write_landed_after_the_read_started(self):
        """验收 10-26：读主档开始之后这份账套又有写账回执（写入或作废），读到的结存和 ERP 此刻不在同一时刻，套用会差那张单的数量。
        这一轮库存不套用、再排一轮；主档照落。"""
        from unittest import mock
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "is_active": 1, "express_sync_state": "reading", "express_pos_from": "2026-10-01"}
        applied, receipts = [], []

        def get_all(doctype, filters=None, limit=None, **kw):
            self.assertEqual(doctype, "Pearnly CC Job")
            self.assertEqual((filters["book_key"], filters["status"], filters["written_at"][0]), ("BK", "success", ">="))
            return receipts

        with mock.patch.object(frappe, "get_all", side_effect=get_all):
            self.assertFalse(self.sync._stock_stale("BK", "2026-10-26 00:24:00"))
            receipts.append("JOB-1")
            self.assertTrue(self.sync._stock_stale("BK", "2026-10-26 00:24:00"))
            self.assertFalse(self.sync._stock_stale("BK", ""))  # 没有读的时刻（旧数据）照旧套用
        for stale, expected in ((True, "stale"), (False, 3)):
            with mock.patch.object(self.sync, "_parties", lambda *a: 0), mock.patch.object(self.sync, "_products", lambda *a: 0), \
                    mock.patch.object(self.sync, "_warehouses", lambda *a: ({}, 0)), \
                    mock.patch.object(self.sync, "_stock", lambda *a: applied.append(1) or 3), \
                    mock.patch.object(self.sync, "_profile", lambda *a: {}), \
                    mock.patch.object(frappe.db, "commit", lambda: None, create=True):
                counts = self.sync.apply("CO-1", "T9", {"products": [], "stock": []}, stale=stale)
            self.assertEqual(counts["stock"], expected)
        self.assertEqual(applied, [1])
        table["CO-1"]["express_sync_state"] = "ready"
        self.sync._requeue_if_stale("CO-1", {"state": "ready", "stock": "stale"})  # 再排一轮，读写完之后的
        self.assertEqual(table["CO-1"]["express_sync_state"], "queued")

    def test_the_link_time_is_written_by_the_first_landing_while_checked(self):
        """接上时刻（主会话 11-01）：勾着「接 Express」、第一次落库那一刻记（收银起始日随它）；再落库不改；没勾的不记（断开时在读的
        同步落进来也不算重新接上）；断开清空后（`masters.company.disconnect_express`）下一次落库重记。"""
        import datetime as dt
        from unittest import mock
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "is_active": 1, "express_enabled": 0, "express_linked_at": None}
        clock = [dt.datetime(2026, 10, 23, 12, 1)]

        def land():
            with mock.patch.object(self.sync, "_parties", lambda *a: 0), mock.patch.object(self.sync, "_products", lambda *a: 0), \
                    mock.patch.object(self.sync, "_warehouses", lambda *a: ({}, 0)), \
                    mock.patch.object(self.sync, "_stock", lambda *a: 0), mock.patch.object(self.sync, "_profile", lambda *a: {}), \
                    mock.patch.object(self.sync, "now_datetime", lambda: clock[0]), \
                    mock.patch.object(self.sync.push, "requeue_unmapped", lambda company: 0, create=True), \
                    mock.patch.object(frappe.db, "commit", lambda: None, create=True):
                self.sync.apply("CO-1", "T9", {"products": [], "stock": []})
            return table["CO-1"].get("express_linked_at"), table["CO-1"].get("express_pos_from")

        self.assertEqual(land(), (None, None))  # 没勾
        table["CO-1"]["express_enabled"] = 1
        self.assertEqual(land(), (dt.datetime(2026, 10, 23, 12, 1), "2026-10-23"))
        clock[0] = dt.datetime(2026, 10, 30, 8, 0)
        self.assertEqual(land()[0], dt.datetime(2026, 10, 23, 12, 1))  # 再落库不改
        table["CO-1"]["express_linked_at"] = None  # 断开清空、又勾上
        self.assertEqual(land()[0], dt.datetime(2026, 10, 30, 8, 0))

    def test_a_failed_read_is_recorded_once_and_a_cut_off_landing_is_queued_again(self):
        # 10-24 审查：电脑读失败的请求每分钟重发、一直算「读取中」占名额；落库被重启打断的一直停在「同步中」
        import types
        from unittest import mock
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "tax_id": OWN, "branch": "00012", "is_active": 1, "express_sync_state": "reading"}
        table["CO-2"] = {"name": "CO-2", "tax_id": OWN, "branch": "00012", "is_active": 1, "express_sync_state": "syncing"}
        table["CO-3"] = {"name": "CO-3", "tax_id": OWN, "branch": "00012", "is_active": 1, "express_sync_state": "syncing"}
        made = []
        stub = types.SimpleNamespace(find=lambda kind, key: None, waiting=lambda kind, key: None,
                                     latest=lambda kind, key: {"status": "failed", "code": "account_tables_missing"},
                                     create=lambda kind, key, params, **kw: made.append(key) or {"status": "requested"})
        with mock.patch.object(self.sync, "requests", stub), \
                mock.patch.object(self.sync, "_landing", lambda company: company == "CO-3"), \
                mock.patch.object(self.sync.target, "current", lambda row, day: {"key": "k1", "path": PATH, "label": "T.9"},
                                  create=True):
            self.sync.advance()
            self.assertEqual((table["CO-1"]["express_sync_state"], table["CO-1"]["express_sync_note"]),
                             ("failed", "account_tables_missing"))  # 不重发，原因记在公司上
            self.assertEqual(table["CO-2"]["express_sync_state"], "reading")  # 打断的收回、重新发起读取
            self.assertEqual(table["CO-3"]["express_sync_state"], "syncing")  # 还在落的不动
            self.assertEqual(made, ["erp_masters:k1"])
            self.sync.queue("CO-1")  # 新一轮（每小时兜底 / 改动）照样重发
            self.sync.advance()
        self.assertEqual(table["CO-1"]["express_sync_state"], "reading")

    def test_an_offline_company_is_queued_again_when_a_computer_is_back(self):
        # 10-24 验收：读取中电脑下线一直「读取中」；电脑回来后一直显示「未连接」
        import datetime as dt
        import types
        from unittest import mock
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "tax_id": OWN, "branch": "00012", "is_active": 1, "express_sync_state": "reading"}
        table["CO-2"] = {"name": "CO-2", "tax_id": OWN, "branch": "00012", "is_active": 1, "express_sync_state": "offline"}
        online = {"value": False}
        stub = types.SimpleNamespace(find=lambda kind, key: {"status": "requested"}, latest=lambda kind, key: None,
                                     waiting=lambda kind, key: None if online["value"] else {"reason": "offline"},
                                     create=lambda *a, **kw: {"status": "requested"})
        with mock.patch.object(self.sync, "requests", stub), \
                mock.patch.object(self.sync, "now_datetime", lambda: dt.datetime(2026, 10, 24, 14, 25)), \
                mock.patch.object(self.sync.target, "current", lambda row, day: {"key": "k1", "path": PATH, "label": "T.9"},
                                  create=True):
            self.sync.advance()
            self.assertEqual([table[c]["express_sync_state"] for c in ("CO-1", "CO-2")], ["offline", "offline"])
            online["value"] = True
            self.cache.pop("erp-express-offline-check", None)  # 隔了几分钟（缓存过期）
            self.sync.advance()
        self.assertEqual([table[c]["express_sync_state"] for c in ("CO-1", "CO-2")], ["reading", "reading"])

    def test_a_read_from_before_a_write_is_dropped(self):
        # 10-24 验收：写单后马上同步用了写单前读好的主档，把刚挂上码的客户停用了
        import types
        from unittest import mock
        dropped = []
        stub = types.SimpleNamespace(find=lambda kind, key: {"request": "R9", "status": "done"} if key == "erp_masters:k1" else None,
                                     drop=dropped.append)
        with mock.patch.object(self.sync, "requests", stub):
            self.sync.forget("k1")
            self.sync.forget("k2")
            self.sync.forget("")
        self.assertEqual(dropped, ["R9"])

    def test_only_a_changed_mark_or_a_new_book_starts_a_full_sync(self):
        # Express 主档有改动 ERP 自动跟上：每 10 分钟请电脑看一眼主档表的文件属性，变了 / 换了新年度账套才整套读
        import gzip
        import types
        from unittest import mock
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "express_mark": "m1", "express_book": "T.9", "express_sync_state": "ready"}
        table["CO-2"] = {"name": "CO-2", "express_mark": "m2", "express_book": "T.9", "express_sync_state": "ready"}
        table["CO-3"] = {"name": "CO-3", "express_mark": "m3", "express_book": "T.8", "express_sync_state": "ready"}
        marks = {"k1": "m1", "k2": "m2-new", "k3": "m3"}
        made = []
        stub = types.SimpleNamespace(
            find=lambda kind, key: {"request": key, "status": "done"},
            result=lambda name: (gzip.compress(json.dumps({"mark": marks[name.split(":")[1]]}).encode()), {}),
            drop=lambda name: None, waiting=lambda kind, key: None,
            create=lambda kind, key, params, **kw: made.append((kind, key)))
        rows = [types.SimpleNamespace(name=f"CO-{i}") for i in (1, 2, 3)]
        with mock.patch.object(self.sync, "requests", stub), \
                mock.patch.object(self.sync, "linked_companies", lambda: rows), \
                mock.patch.object(self.sync.target, "current",
                                  lambda row, day: {"key": "k" + row.name[-1], "label": "T.9", "path": PATH}, create=True), \
                mock.patch.object(self.sync.target, "masters_choice", lambda row, day: None, create=True):
            self.sync.check_marks()
        self.assertEqual([table[f"CO-{i}"]["express_sync_state"] for i in (1, 2, 3)], ["ready", "queued", "queued"])
        self.assertEqual(made, [("express_marks", "erp_marks:k1"), ("express_marks", "erp_marks:k2"),
                                ("express_marks", "erp_marks:k3")])

    def test_a_reported_change_reads_now_and_a_change_while_reading_reads_once_more(self):
        # 11-22 即时同步：CC 桌面版报现用账套变了，不等 10 分钟看标记那轮，当场发起读取；在读时又报变了，落完再读一轮
        import types
        from unittest import mock
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "express_sync_state": "ready", "is_active": 1}
        made = []
        found = {"state": "reading", "book": {"key": "k1"}, "made": {"status": "requested"}}
        with mock.patch.object(self.sync, "_request", lambda company, fresh=False: made.append((company, fresh)) or found):
            self.assertEqual(self.sync.kick("CO-1"), "reading")
            self.assertEqual(made, [("CO-1", True)])
            self.assertEqual(table["CO-1"]["express_sync_state"], "reading")
            self.assertEqual(self.sync.kick("CO-1"), "reading")  # 在读：不再发，只记读完再来
        self.assertEqual(len(made), 1)
        self.assertTrue(self.cache.get(self.sync.DIRTY_KEY + "CO-1"))
        with mock.patch.object(self.sync, "_sync_once", lambda company: {"state": "ready"}), \
                mock.patch.object(self.sync, "_next", lambda: None):
            self.sync.sync("CO-1")
        self.assertEqual(table["CO-1"]["express_sync_state"], "queued")
        self.assertIsNone(self.cache.get(self.sync.DIRTY_KEY + "CO-1"))
        del types

    def test_a_change_reported_while_a_read_fails_reads_once_more_after_the_failure(self):
        # 12-17 D6：账套服务器断开那一刻报的「全部」排的读必失败；重连后的「全部」赶上它还在读，只记了「读完再来一轮」。
        # 每分钟推进收到这次失败时也消费这笔、再排一次（只一次）；再失败没有新记号就停在失败，不空转
        from unittest import mock
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "express_sync_state": "reading", "is_active": 1}
        self.cache[self.sync.DIRTY_KEY + "CO-1"] = 1
        failed = {"state": "account_unreachable"}
        with mock.patch.object(self.sync, "_request", lambda company, fresh=False: failed), \
                mock.patch.object(self.sync, "_checked", lambda: None):
            self.sync.advance()
        self.assertEqual(table["CO-1"]["express_sync_state"], "queued")
        self.assertIsNone(self.cache.get(self.sync.DIRTY_KEY + "CO-1"))
        # 再排的那次也失败、期间没有新的变化：停在失败
        table["CO-1"]["express_sync_state"] = "reading"
        with mock.patch.object(self.sync, "_request", lambda company, fresh=False: failed), \
                mock.patch.object(self.sync, "_checked", lambda: None):
            self.sync.advance()
        self.assertEqual(table["CO-1"]["express_sync_state"], "failed")

    def test_a_change_mark_waits_when_no_computer_can_read_the_book(self):
        # 够得到的电脑都不在线：排了也发不出去，记号留着，电脑回来时每分钟推进自己排回队里
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "express_sync_state": "reading", "is_active": 1}
        self.cache[self.sync.DIRTY_KEY + "CO-1"] = 1
        self.sync._record("CO-1", {"state": "offline"})
        self.sync._requeue_if_dirty("CO-1", {"state": "offline"})
        self.assertEqual(table["CO-1"]["express_sync_state"], "offline")
        self.assertTrue(self.cache.get(self.sync.DIRTY_KEY + "CO-1"))

    def test_reported_changes_queue_when_enough_companies_are_reading(self):
        from unittest import mock
        table = fake.STATE.db.table("ERP Company")
        for i in range(self.sync.OPEN_READS):
            table[f"CO-R{i}"] = {"name": f"CO-R{i}", "express_sync_state": "reading", "is_active": 1}
        table["CO-1"] = {"name": "CO-1", "express_sync_state": "ready", "is_active": 1}
        with mock.patch.object(self.sync, "_request", lambda *a, **k: self.fail("should wait for advance")):
            self.assertEqual(self.sync.kick("CO-1"), "queued")
        self.assertEqual(table["CO-1"]["express_sync_state"], "queued")

    def test_check_at_use_asks_now_and_the_next_minute_compares(self):
        # 用时再核（不阻塞）：现在就请电脑看标记；每分钟 advance 比上，变了排同步（不等 10 分钟那轮）
        import gzip
        import types
        from unittest import mock
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "tax_id": "0105500000009", "branch": "00000", "is_active": 1,
                         "express_mark": "m1", "express_book": "T.9", "express_sync_state": "ready"}
        status = {"value": None}
        made = []
        stub = types.SimpleNamespace(
            find=lambda kind, key: {"request": key, "status": status["value"]} if status["value"] else None,
            result=lambda name: (gzip.compress(json.dumps({"mark": "m2"}).encode()), {}),
            drop=lambda name: None, waiting=lambda kind, key: None,
            create=lambda kind, key, params, **kw: made.append((kind, key)))
        with mock.patch.object(self.sync, "requests", stub), \
                mock.patch.object(self.sync.push, "linked", lambda company: True, create=True), \
                mock.patch.object(self.sync.target, "current",
                                  lambda row, day: {"key": "k1", "label": "T.9", "path": PATH}, create=True), \
                mock.patch.object(self.sync.target, "masters_choice", lambda row, day: None, create=True):
            self.sync.check_soon("CO-1")
            self.assertEqual(made, [("express_marks", "erp_marks:k1")])
            self.assertIn("CO-1", self.cache.get(self.sync.CHECKING_KEY))
            status["value"] = "requested"
            self.sync._checked()  # 还没读好：留着
            self.assertEqual(table["CO-1"]["express_sync_state"], "ready")
            status["value"] = "done"
            self.sync._checked()
        self.assertEqual(table["CO-1"]["express_sync_state"], "queued")
        self.assertEqual(len(made), 1)  # 比完不再自己发下一次（10 分钟那轮照常）

    def test_the_hourly_sync_only_takes_old_computers_and_stale_companies(self):
        import datetime as dt
        import types
        from unittest import mock
        now = dt.datetime(2026, 10, 23, 12, 0)
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "express_mark": "m", "express_synced_at": now - dt.timedelta(hours=2)}
        table["CO-2"] = {"name": "CO-2", "express_mark": None, "express_synced_at": now - dt.timedelta(hours=2)}
        table["CO-3"] = {"name": "CO-3", "express_mark": "m", "express_synced_at": now - dt.timedelta(hours=30)}
        rows = [types.SimpleNamespace(name=f"CO-{i}") for i in (1, 2, 3)]
        with mock.patch.object(self.sync, "linked_companies", lambda: rows), \
                mock.patch.object(self.sync, "now_datetime", lambda: now):
            self.sync.sync_all()
        self.assertEqual([table[f"CO-{i}"].get("express_sync_state") for i in (1, 2, 3)], [None, "queued", "queued"])

    def test_the_company_name_address_and_phone_follow_the_book(self):
        """主会话 10-26：接了 Express 的公司，名称、地址、电话以 Express 为准（打印抬头取自这里），同步时覆盖；账套里空的不动。"""
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"] = {"name": "CO-1", "company_name": "นิภา", "address": "", "phone": "02-111"}
        settings = {"address": "99 ถ.สุขุมวิท กรุงเทพฯ", "phone": "02-999"}
        self.assertEqual(self.sync._profile("CO-1", settings, "นิภา เอ็กเช้นจ์"),
                         {"company_name": "นิภา เอ็กเช้นจ์", "address": "99 ถ.สุขุมวิท กรุงเทพฯ", "phone": "02-999"})
        self.assertEqual(self.sync._profile("CO-1", {}), {})
        table["CO-1"].update(address="99 ถ.สุขุมวิท กรุงเทพฯ", phone="02-999")
        self.assertEqual(self.sync._profile("CO-1", settings, "นิภา"), {})  # 一样的不重写

    def test_a_linked_company_keeps_its_express_name_address_and_phone(self):
        """主会话 10-26：接了 Express 的公司（有 express_book）在 ERP 里改名称、地址、电话被拦；没接的照常改；同步自己写入放行。"""
        from pearnly_erp_portal.express import locks

        class Doc(dict):
            doctype = "ERP Company"
            flags = None

            def __init__(self, before, **now):
                super().__init__(now)
                self.before = before
                self.flags = type("F", (), {"express_sync": False})()

            def get(self, key, default=None):
                return dict.get(self, key, default)

            def is_new(self):
                return False

            def get_doc_before_save(self):
                return self.before

        linked = {"express_book": "BK", "company_name": "นิภา", "address": "A", "phone": "1", "logo": ""}
        with self.assertRaises(Exception):
            locks.guard(Doc(linked, **{**linked, "company_name": "แก้ชื่อ"}))
        locks.guard(Doc(linked, **{**linked, "logo": "/private/files/logo.png"}))  # Logo 不是 Express 的字段：照常改
        local = {"express_book": "", "company_name": "นิภา", "address": "A", "phone": "1"}
        locks.guard(Doc(local, **{**local, "company_name": "แก้ชื่อ"}))  # 没接 Express：照常改

    def test_one_erp_supplier_is_claimed_once_and_a_spaced_code_is_taken_back(self):
        loose = self.supplier(supplier_name="ชาญ ฟู้ด", express_code="ชาญ ฟู้ด", express_company="CO-00127")
        free = self.supplier(supplier_name="วิริยะประกันภัย", tax_id="0107555000139", branch_type="head_office")
        rows = [{"code": "ชาญ\xa0ฟู้ด", "name": "ชาญ ฟู้ด", "tax_id": "", "branch": "00000"},
                {"code": "V002", "name": "วิริยะประกันภัย (ไม่ใช้)", "tax_id": "0107555000139", "branch": "00000"},
                {"code": "V004", "name": "วิริยะประกันภัย", "tax_id": "0107555000139", "branch": "00000"}]
        self.sync._parties("ERP Supplier", "CO-00127", "T.9", rows, self.sync._supplier_fields)
        table = fake.STATE.db.table("ERP Supplier")
        self.assertEqual(table[loose]["express_code"], "ชาญ\xa0ฟู้ด")  # 原来那条改成正确编码，不另建、不停用
        self.assertEqual(table[loose]["is_active"], 1)
        codes = sorted(row["express_code"] for row in table.values())
        self.assertEqual(codes, sorted(["ชาญ\xa0ฟู้ด", "V002", "V004"]))  # V002 没被 V004 顶掉
        self.assertEqual(table[free]["express_code"], "V002")


class CompanyMasters(Base):
    """识别 / 提交时认档（`masters.selection`）：本公司从 Express 同步来的优先，其次没挂 Express 的，别家公司的不认；
    销售按读出的买方税号认客户（10-23 验收：客户、商品在 Express 里建了重复档）。"""

    def setUp(self):
        super().setUp()
        from pearnly_erp_portal.masters import selection
        self.selection = selection
        counter = iter(range(100, 999))

        class Named:
            def autoname(self, doc):
                doc["name"] = doc.get("name") or f"X-{next(counter)}"

            before_insert = validate = lambda self, doc: None

        for doctype in ("ERP Customer", "ERP Product"):
            fake.STATE.controllers[doctype] = Named()

    def row(self, doctype, **values):
        doc = frappe.get_doc({"doctype": doctype, "is_active": 1, **values})
        doc.insert()
        return doc["name"]

    def test_products_of_this_company_come_first_and_other_companies_are_not_taken(self):
        mine = self.row("ERP Product", product_name="น้ำแข็งแพ็ค", express_code="น้ำแข็งแพ็ค", express_company="CO-00127")
        loose = self.row("ERP Product", product_name="น้ำแข็งแพ็ค", code="PN00002")
        self.row("ERP Product", product_name="น้ำแข็งแพ็ค", express_code="ICE-01", express_company="CO-00078")
        self.assertEqual(self.selection.match_product("น้ำแข็งแพ็ค", "CO-00127"), (mine, 1))
        self.assertEqual(self.selection.match_product("น้ำแข็งแพ็ค", "CO-00999"), (loose, 1))  # 没接 Express 的公司
        self.assertEqual(self.selection.match_product("น้ำแข็งแพ็ค")[1], 3)  # 不给公司：照旧全认，交人选
        # 本公司同名几条：编码就是品名的那条优先（Express 常拿品名当编码）
        self.row("ERP Product", product_name="น้ำแข็งแพ็ค", express_code="ICE-PACK", express_company="CO-00127")
        self.assertEqual(self.selection.match_product("น้ำแข็งแพ็ค", "CO-00127"), (mine, 1))

    def test_a_customer_is_found_by_the_buyer_tax_id_before_the_misread_name(self):
        head = self.row("ERP Customer", customer_name="บิ๊กซี (สำนักงานใหญ่)", tax_id="0107536000633", branch_type="hq",
                        express_code="BIG C", express_company="CO-00127")
        self.row("ERP Customer", customer_name="บิ๊กซี สาขา 2", tax_id="0107536000633", branch_type="branch",
                 branch_no="00002", express_code="BIG C2", express_company="CO-00127")
        found = self.selection.match_party("customer", "กิจยาคีน", tax_id="0107536000633", branch_type="hq",
                                           company="CO-00127", ambiguous="none")
        self.assertEqual(found, head)
        both = self.selection.match_party("customer", "x", tax_id="0107536000633", company="CO-00127", ambiguous="none")
        self.assertIsNone(both)  # 几条都像：不预选，交人选

    def test_a_record_of_the_same_name_with_another_tax_id_is_not_taken(self):
        """读到税号、按税号认不到时按名称认（销售）：同名却登记着另一个税号的档可能是另一家，不挂（12-27 D-139）。"""
        self.row("ERP Customer", customer_name="สมชาย", tax_id="0105558000001", express_code="S001", express_company="CO-1")
        ask = lambda **more: self.selection.match_party("customer", "สมชาย", company="CO-1", **more)  # noqa: E731
        self.assertIsNone(ask(not_tax="0105536000315"))
        self.assertTrue(ask(not_tax="0105558000001"))
        self.assertTrue(ask(not_tax=None))
        blank = self.row("ERP Customer", customer_name="สมชาย", tax_id=None, express_code="S002", express_company="CO-1")
        self.assertEqual(ask(not_tax="0105536000315"), blank)

    def test_an_answer_given_before_beats_the_record_used_last(self):
        """几个同名、没有税号的档：这一家以前答过「新建」或选过哪个，照答的，不自动挂最近用过的那个（12-27 D-140）。"""
        from pearnly_erp_portal.express import choices
        for kind, doctype, title, used_by in (("supplier", "ERP Supplier", "supplier_name", "Purchase Document"),
                                              ("customer", "ERP Customer", "customer_name", "ERP Sales Document")):
            fake.STATE.controllers[doctype] = fake.STATE.controllers[used_by] = fake.STATE.controllers["ERP Customer"]
            one, two = (self.row(doctype, **{title: "ร้านเอ"}, express_code=code, express_company="CO-1") for code in ("V001", "V002"))
            self.row(used_by, **{kind: one}, company="CO-1", status="submitted")
            subject = f"{'sales' if kind == 'customer' else 'purchase'}|name:ร้านเอ|00000|ร้านเอ"
            ask = lambda: self.selection.match_party(kind, "ร้านเอ", company="CO-1")  # noqa: B023,E731
            answered = lambda value: mock.patch.object(choices, "chosen_many",  # noqa: E731
                                                       lambda company, _kind, subjects, book: {key: value if key == subject else "" for key in subjects})  # noqa: B023
            self.assertEqual(ask(), one)  # 没答过：最近用过的
            with answered("V002"):
                self.assertEqual(ask(), two)
            with answered("GONE"):
                self.assertEqual(ask(), one)
            with answered("__new__"):
                self.assertIsNone(ask())  # 由提交随单新建
                made = self.row(doctype, **{title: "ร้านเอ"}, express_company="CO-1")
                self.assertEqual(ask(), made)  # 已经随单建出、还没写成的那条接着用

    def test_of_several_records_with_one_tax_id_none_is_picked(self):
        fake.STATE.controllers["ERP Supplier"] = fake.STATE.controllers["ERP Customer"]
        fake.STATE.controllers["Purchase Document"] = fake.STATE.controllers["ERP Customer"]
        tax = "0107555000139"
        self.row("ERP Supplier", supplier_name="วิริยะประกันภัย (ไม่ใช้)", tax_id=tax, branch_type="head_office",
                 express_code="V002", express_company="CO-00127")
        used = self.row("ERP Supplier", supplier_name="วิริยะประกันภัย จำกัด มหาชน", tax_id=tax,
                        branch_type="head_office", express_code="วิริยะ", express_company="CO-00127")
        self.row("Purchase Document", supplier=used, company="CO-00127", status="submitted")
        found = self.selection.match_party("supplier", "บริษัท วิริยะประกันภัย จำกัด (มหาชน)", tax_id=tax,
                                           branch_type="head_office", company="CO-00127", ambiguous="none")
        # 12-14 起同税号几条不挑「最近在单据上用过的那条」（那是猜：生产把一个分店的档套到别的分店），交写账时按票面记号问
        self.assertIsNone(found)
        self.assertTrue(self.selection.several_by_tax("supplier", tax, company="CO-00127"))
        self.assertTrue(used)

    def test_an_erp_customer_made_earlier_for_an_ambiguous_tax_id_is_reused(self):
        tax = "0105541034263"
        for code, branch in (("ม005", "00020"), ("โบว์ลิ่ง01", "00020")):
            self.row("ERP Customer", customer_name="เมเจอร์ โบว์ล " + code, tax_id=tax, branch_type="branch",
                     branch_no=branch, express_code=code, express_company="CO-00127")
        self.assertIsNone(self.selection.match_party("customer", "บริษัท เมเจอร์ โบว์ล กรุ๊ป จำกัด", tax_id=tax,
                                                     branch_type="branch", branch_no="00020", company="CO-00127",
                                                     ambiguous="none"))
        self.assertIsNone(self.selection.unlinked_party("customer", tax, branch_type="branch", branch_no="00020"))
        made = self.row("ERP Customer", customer_name="บริษัท เมเจอร์ โบว์ล กรุ๊ป จำกัด", tax_id=tax,
                        branch_type="branch", branch_no="00020")
        self.assertEqual(self.selection.unlinked_party("customer", tax, branch_type="branch", branch_no="00020"), made)

    def test_the_web_form_must_pick_one_of_several_records_under_one_tax_id(self):
        # 12-14：网页表单提交（``pick``）同税号几个档必须在客户 / 供应商栏选一个，不再建 / 用不挂码的本地档；LINE / CC 不受影响
        tax = "0105541034263"
        for code in ("ม005", "ม006"):
            self.row("ERP Customer", customer_name="เมเจอร์ โบว์ล", tax_id=tax, branch_type="branch", branch_no="000" + code[-2:],
                     express_code=code, express_company="CO-00127")
        with self.assertRaises(Exception):
            self.selection.require_pick("customer", tax, "เมเจอร์ โบว์ล", company="CO-00127")
        self.selection.require_pick("customer", "0105500000001", "x", company="CO-00127")  # 一个都没有：照旧
        self.selection.require_pick("customer", "", "x", company="CO-00127")  # 没读出税号：照旧
        one = "0105500000002"
        self.row("ERP Customer", customer_name="หนึ่ง", tax_id=one, express_code="C1", express_company="CO-00127")
        self.selection.require_pick("customer", one, "หนึ่ง", company="CO-00127")  # 只有一个：照旧自动配
        self.assertFalse(self.selection.several_by_tax("customer", one, company="CO-00127"))

    def test_a_ticket_unit_is_never_swapped_for_the_unit_of_the_matched_product(self):
        import types
        ice = types.SimpleNamespace(base_unit="กิโลกรัม", unit="กิโลกรัม",
                                    units=[types.SimpleNamespace(unit_name="กระสอบ")])
        # 票面读的单位商品没有：照票面留着，由 `stock.resolve_factor` 核（12-23 D-39：换成商品的单位、数量不变，2 打写成了 2 个）
        self.assertEqual(self.selection.own_unit(ice, "ถุง"), "ถุง")
        self.assertEqual(self.selection.own_unit(ice, " กระ สอบ"), "กระสอบ")  # 同一个单位的另一种写法：写成商品的
        self.assertEqual(self.selection.own_unit(ice, "กระสอบ"), "กระสอบ")
        self.assertEqual(self.selection.own_unit(ice, ""), "กิโลกรัม")
        # 12-22：明细单位格的选项同一份——基本单位在前、不重复、空的不列
        self.assertEqual(self.selection.units_of(ice), ["กิโลกรัม", "กระสอบ"])
        self.assertEqual(self.selection.units_of(types.SimpleNamespace(base_unit="", unit="", units=None)), [])

    def test_the_unit_options_follow_the_document_permissions_and_the_company(self):
        import types
        from unittest import mock
        S = self.selection
        doc = types.SimpleNamespace(base_unit="pc", unit="pc", units=[types.SimpleNamespace(unit_name="box")])
        def ask(owner, can=True, found=True):
            row = [{"name": "P1", "express_company": owner}] if found else []
            with mock.patch.object(S.guard, "has", lambda capability, **k: can, create=True), \
                    mock.patch.object(S.frappe, "get_all", lambda *a, **k: row), \
                    mock.patch.object(S.frappe, "get_doc", lambda *a, **k: doc), \
                    mock.patch.object(S.companies, "allowed_companies", lambda *a: ["CO-1"], create=True):
                return S.api_units("P1")
        self.assertEqual(ask(""), ["pc", "box"])
        self.assertEqual(ask("CO-1"), ["pc", "box"])
        for bad in ({"owner": "CO-2"}, {"owner": "", "can": False}, {"owner": "", "found": False}):
            with self.assertRaises(Exception):
                ask(**bad)

    def test_buyer_tax_and_branch_from_the_reading(self):
        from pearnly_erp_portal.sales import contracts as sales
        self.assertEqual(sales.buyer_tax("0-1075-36000-63-3"), "0107536000633")
        self.assertEqual(sales.buyer_tax("0107536000634"), "")  # 校验位不对不认
        self.assertEqual((sales.branch_no("สาขา 12"), sales.branch_no(""), sales.branch_no("00000")), ("00012", None, "00000"))



class AutoCompanies(Base):
    """CC 桌面版报来的账套 → ERP 公司（`express.companies`）。"""

    def test_books_are_grouped_by_tax_and_branch_and_the_latest_name_is_taken(self):
        from pearnly_erp_portal.express import companies
        rows = [{"company": "นิภา 2568", "tax_id": OWN, "branch": "12", "period_end": "2025-12-31"},
                {"company": "นิภา เอ็กเช้นจ์", "tax_id": OWN, "branch": "00012", "period_end": "2026-12-31"},
                {"company": "สาขาใหญ่", "tax_id": OWN, "branch": "", "period_end": "2026-12-31"},
                {"company": "ไม่มีเลขภาษี", "tax_id": "", "branch": "", "period_end": "2026-12-31"},
                {"company": "เลขผิด", "tax_id": "12345", "branch": "", "period_end": "2026-12-31"}]
        found = companies.groups(rows)
        self.assertEqual(found, {(OWN, "00012"): "นิภา เอ็กเช้นจ์", (OWN, "00000"): "สาขาใหญ่"})  # 没有效税号的不建
        existing = [{"name": "CO-1", "tax_id": OWN, "branch": "00000"}]
        self.assertEqual(companies.missing(found, existing), [(OWN, "00012", "นิภา เอ็กเช้นจ์")])

    def test_masters_are_read_from_the_latest_book_when_this_year_has_none(self):
        # 10-24 测试机：按账套自动建的公司里有只剩往年账套的；主档按公司认，读最近一年的，不报「没有账套」
        from pearnly_erp_portal.express import target
        old, older = self.computer([book(path=PATH + "-68", uid="vsn:1/68", start="2025-01-01", end="2025-12-31"),
                                    book(path=PATH + "-67", uid="vsn:1/67", start="2024-01-01", end="2024-12-31")])
        self.assertEqual(target.current(COMPANY, "2026-10-23")["key"], old)
        self.assertEqual(target.pick(COMPANY, "2026-10-23")["reason"], E.NO_BOOK)  # 今年的单照旧没有账套可写
        self.assertEqual(target.current(COMPANY, "2024-05-01")["key"], older)

    def test_masters_ask_once_when_two_books_cover_today(self):
        # 11-15：同期两份（如 C 盘副本与 S 盘年度文件夹）没选过时，主档同步不再默认读第一份，停下等人在公司页选一次；
        # 选的记在写单同一份记忆里（按公司 × 会计年度），之后主档、写单都用它
        from pearnly_erp_portal.express import choices, target
        copy, real = self.computer([book(path=PATH + "-copy", uid="vsn:1/copy", start="2026-01-01", end="2026-12-31"),
                                    book(path=PATH + "-real", uid="vsn:1/real", start="2026-01-01", end="2026-12-31")])
        asked = target.masters_choice(COMPANY, "2026-10-23")
        self.assertEqual(sorted(item["code"] for item in asked["options"]), sorted([copy, real]))
        choices.remember(COMPANY["name"], choices.ACCOUNT_SET, asked["subject"], real, "real")
        self.assertIsNone(target.masters_choice(COMPANY, "2026-10-23"))
        self.assertEqual(target.current(COMPANY, "2026-10-23")["key"], real)
        self.assertEqual(target.pick(COMPANY, "2026-10-23")["book"]["key"], real)

    def test_one_book_needs_no_choice(self):
        from pearnly_erp_portal.express import target
        self.computer([book(path=PATH + "-real", uid="vsn:1/real", start="2026-01-01", end="2026-12-31")])
        self.assertIsNone(target.masters_choice(COMPANY, "2026-10-23"))

    def test_only_connected_computers_that_report_the_chosen_roots_count(self):
        # 1.12.17 以前报位置下全部账套（同一台电脑连着 Cowork 时含事务所别的客户）、断开后名单还留着：照它们建会把别的客户建进来
        from pearnly_erp_portal.express import companies
        devices = [{"name": "PCD-new", "token_digest": "x", "companion_version": "1.12.17"},
                   {"name": "PCD-old", "token_digest": "x", "companion_version": "1.12.16"},
                   {"name": "PCD-left", "token_digest": None, "companion_version": "1.12.3"},
                   {"name": "PCD-retired", "token_digest": "x", "retired_at": "2026-10-23", "companion_version": "1.13.0"}]
        self.assertEqual(companies.scoped(devices), ["PCD-new"])


class MasterIsolation(unittest.TestCase):
    """主档按公司隔离（`masters.access`）：Express 同步来的档只在当前公司列得出，本地档各家都能用。"""

    def setUp(self):
        from unittest import mock
        from pearnly_erp_portal.masters import access
        self.access = access
        patches = [mock.patch.object(access.company, "active_company", lambda user=None: "CO-A", create=True),
                   mock.patch.object(access, "company_allowed", lambda name, user=None: name in ("CO-A", "CO-B")),
                   mock.patch.object(frappe.db, "escape", lambda value: f"'{value}'", create=True)]
        from pearnly_erp_portal.express import live
        self.touched = []
        patches.append(mock.patch.object(live, "touch", self.touched.append))
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_lists_show_local_records_and_the_current_company_only(self):
        self.addCleanup(lambda: self.assertEqual(self.touched, ["CO-A"]))  # 用时再核（11-22）：按当前公司，管理员不算
        self.assertEqual(self.access.master_query("ERP Supplier", "staff@x"),
                         "(`tabERP Supplier`.`express_company` is null or `tabERP Supplier`.`express_company` = '' "
                         "or `tabERP Supplier`.`express_company` = 'CO-A')")  # 不包 ifnull，索引用得上
        self.assertEqual(self.access.master_query("ERP Supplier", "Administrator"), "")

    def test_a_record_opens_for_a_company_the_user_may_use(self):
        allowed = self.access.master_permission
        # 锁定版本的 Frappe 把钩子回 None 当成不允许（`has_controller_permissions`），放行要回 True
        self.assertIs(allowed({"express_company": ""}, user="staff@x"), True)       # 本地档：照角色权限
        self.assertIs(allowed({"express_company": "CO-B"}, user="staff@x"), True)   # 能用的另一家：旧单的链接打得开
        self.assertIs(allowed({"express_company": "CO-Z"}, user="staff@x"), False)


class PushModule(Base):
    def setUp(self):
        super().setUp()
        import types
        from unittest import mock
        utils = types.ModuleType("frappe.utils")
        utils.nowdate = lambda: "2026-10-24"
        utils.now_datetime = lambda: __import__("datetime").datetime(2026, 10, 24, 10, 0)  # MR.ERP 开着时每分钟巡检也调 `mrerp.push.poll`（要真时刻）
        patcher = mock.patch.dict(sys.modules, {"frappe.utils": utils})
        patcher.start()
        self.addCleanup(patcher.stop)
        sys.modules.pop("pearnly_erp_portal.express.push", None)
        self.addCleanup(sys.modules.pop, "pearnly_erp_portal.express.push", None)
        from pearnly_erp_portal.express import push
        self.push = push
        # 单据所属的公司勾着「接 Express」、已接上（`push.enabled` / `linked_at`）；断开的情形在 LinkStates 里单独测
        fake.STATE.db.table("ERP Company")["CO-1"] = {"name": "CO-1", "express_enabled": 1,
                                                      "express_linked_at": "2026-10-01 00:00:00"}


class PartyAccount(PushModule):
    def test_cc_remembers_a_supplier_s_expense_account_checked_against_the_account_set(self):
        """欠账 B52：用户在 CC 里说「这家的单记到某科目」（`erp_party_account_save` → `api.remember_party_account`）。科目码按这张单
        所在账套报来的科目表核过才记，记在单据上「选一次」同一个归类键上：之后这家的服务类进项不再停下问科目。销售单、账套里
        没有的码不记。"""
        utils = sys.modules["frappe.utils"]
        for name, value in (("now", lambda: "2026-10-24 00:00:00"), ("flt", lambda v, *a: float(v or 0)),
                            ("cint", lambda v: int(v or 0)), ("getdate", lambda v=None: v), ("add_days", lambda d, n: d)):
            setattr(utils, name, getattr(utils, name, value))
        sys.modules.pop("pearnly_erp_portal.express.api", None)
        self.addCleanup(sys.modules.pop, "pearnly_erp_portal.express.api", None)
        from pearnly_erp_portal.express import api
        key, = self.computer([book()])
        self.masters(key)
        fake.STATE.db.table("ERP Company")[COMPANY["name"]] = dict(COMPANY)
        row = types.SimpleNamespace(company=COMPANY["name"], doc_date="2026-10-20", supplier=None, supplier_name="BANGCHAK",
                                    supplier_tax_id=SUPPLIER, supplier_branch_no="00000")
        service = [{"name": "ค่าขนส่ง", "code": "", "unit": "", "qty": "1", "price": "300", "amount": "300.00",
                    "loccod": "", "stock": False}]
        self.assertEqual(self.prepare(doc(items=service))["hold"], "choice_needed:account")
        # 这家对方按品名记过的（写成后按行记下的，12-10）：人说「这家的单记到某科目」时一并改成它，不再盖过这一句
        line_key = C.item_subject("purchase", SUPPLIER, "BANGCHAK", "ค่าขนส่ง")
        choices.remember(COMPANY["name"], "account", line_key, "53-30-02-00", book=the_book())
        with mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            missing = api.remember_party_account("Purchase Document", row, "99-99-99-99")
            sales = api.remember_party_account("ERP Sales Document", row, "52-08-00-00")
            saved = api.remember_party_account("Purchase Document", row, " 52-08-00-00 ")
        self.assertEqual(choices.chosen(COMPANY["name"], "account", line_key, the_book()), "52-08-00-00")
        self.assertEqual(missing["status"], "not_saved")
        self.assertTrue(missing["reason"].startswith("account_not_in_book"))
        self.assertTrue(sales["reason"].startswith("purchase_only"))
        self.assertEqual((saved["status"], saved["account"], saved["subject"]),
                         ("saved", "52-08-00-00", C.supplier_subject("purchase", SUPPLIER, "BANGCHAK")))
        payload = self.prepare(doc(items=service))["payload"]
        self.assertIn("52-08-00-00", [line["acc"] for line in payload["lines"] if line["side"] == "D"])


class Row(dict):
    """单据 / 明细行的替身：属性和 `.get` 都能取（同 Frappe Document）。"""
    __getattr__ = dict.get


class MixedRatePurchase(PushModule):
    """验收复核测试包 e2（10-26）：采购单逐行定税率，有的行 0。0 税率的行标免税，CC 桌面版写价含税的现购时不摊税给它（原生 107 / 50、
    免税行 VATCOD '0'）；载荷盖 11，旧版 CC 诚实拒收。整张无税的单不标。"""

    def lines(self, *rates, has_vat=0):
        import types

        doc = types.SimpleNamespace(has_vat=has_vat, lines=[Row(product=None, warehouse=None, description=f"L{index}", unit="ถุง", qty=1,
                                               line_total=100, vat_rate=rate, item_type="service")
                                           for index, rate in enumerate(rates)])
        return self.push._lines(self.push.PURCHASE, doc)

    def test_zero_rate_lines_of_a_taxed_purchase_are_marked_exempt(self):
        self.assertEqual([bool(line.get("vat_exempt")) for line in self.lines(7, 0)], [False, True])
        self.assertEqual([bool(line.get("vat_exempt")) for line in self.lines(0, 0)], [False, False])  # 整张无税：不标
        self.assertEqual([bool(line.get("vat_exempt")) for line in self.lines(7, 7)], [False, False])
        self.assertEqual(common.finalize_payload({"items": [{"name": "A", "vat_exempt": True}]})["payload_version"], 11)

    def test_a_whole_exempt_purchase_is_marked_like_the_native_books(self):
        """主会话 10-29（语料 158 本）：勾了税务发票、全是 0% 的采购单是整单免税，原生价格类型 1 / 2、明细 VATCOD '0'、
        单头 AMTRAT0 全额，不是无税（FLGVAT 0）。每行标免税、带零税额栏，载荷盖 12（旧版 CC 照无税写，诚实拒收）；
        没勾税务发票的照旧不标。"""
        self.assertEqual([bool(line.get("vat_exempt")) for line in self.lines(0, 0, has_vat=1)], [True, True])
        self.assertEqual([bool(line.get("vat_exempt")) for line in self.lines(0, 0, has_vat=0)], [False, False])
        self.assertEqual(self.push.vat_fields({"subtotal": "150.00"}, Decimal("150")), {"AMT01": "0.00", "AMTRAT0": "150.00"})
        exempt = [{"name": "A", "vat_exempt": True}]
        version = lambda **kw: common.finalize_payload({"items": list(exempt), **kw})["payload_version"]  # noqa: E731
        self.assertEqual(version(doctype="RR", direction="purchase", vat_amount="0.00"), 12)
        self.assertEqual(version(doctype="HP", vat_amount="0"), 12)
        self.assertEqual(version(doctype="RR", direction="purchase", vat_amount="7.00"), 11)  # 混合税率照旧
        self.assertEqual(version(doctype="HS", direction="sales", vat_amount="0.00"), 11)  # 销货早已照原生写
        # 进项税记录：AMT01 只记应税部分、免税部分记 AMTRAT0（同原生 HP67012204）；没有免税额不带
        self.assertEqual(self.push.vat_fields({"subtotal": "150.00"}, Decimal("50")), {"AMT01": "100.00", "AMTRAT0": "50.00"})
        self.assertEqual(self.push.vat_fields({"subtotal": "150.00"}, Decimal("0")), {})
        # 有整单折扣（验收复核 e3）：免税额取折后的计税基数——应税 100 + 免税 50、整单折扣 15 → 税前 135、税 6.30；
        # AMT01 90、AMTRAT0 45（两栏相加 = 税前，AMT01 × 7% = 税额）；原来按折前行额算成 85 / 50
        doc = Row(calculation_version=4, has_vat=1, price_mode="exclusive", discount_total=15, rounding=0,
                  lines=[Row(qty=1, unit_price=100, vat_rate=7, line_total=100), Row(qty=1, unit_price=50, vat_rate=0, line_total=50)])
        fields = self.push.vat_fields({"subtotal": "135.00"}, self.push._exempt_base(doc))
        self.assertEqual(fields, {"AMT01": "90.00", "AMTRAT0": "45.00"})
        self.assertEqual(Decimal(fields["AMT01"]) + Decimal(fields["AMTRAT0"]), Decimal("135.00"))
        self.assertEqual((Decimal(fields["AMT01"]) * Decimal("0.07")).quantize(Decimal("0.01")), Decimal("6.30"))
        old = Row(calculation_version=1, lines=[Row(line_total=100, vat_rate=7), Row(line_total=50, vat_rate=0)])
        self.assertEqual(self.push._exempt_base(old), Decimal("50"))  # 很早的单：照行金额


class LineStockKinds(PushModule):
    """11-06 按行选物料与库存（评估 4.4）：动不动库存按行。Express 存货但这一行只记账 → 非库存行、不带存货码；销售没码的行看
    行上的出库勾选（以前有物料就出库）；采购没码照旧看入库勾选；Express 非库存品照它的码写非库存。"""

    def setUp(self):
        super().setUp()
        fake.STATE.db.table("ERP Product").update({
            "P-STOCK": {"name": "P-STOCK", "product_name": "ICE", "express_code": "ICE-01", "express_stock": 1},
            "P-LOCAL": {"name": "P-LOCAL", "product_name": "LOCAL", "express_code": "", "express_stock": 0},
            "P-FREIGHT": {"name": "P-FREIGHT", "product_name": "FREIGHT", "express_code": "S01", "express_stock": 0}})
        from pearnly_erp_portal.products import ticket_units

        patcher = mock.patch.object(ticket_units, "default_unit", lambda: "ชิ้น")  # 假 frappe 没有 get_meta
        patcher.start()
        self.addCleanup(patcher.stop)

    def lines(self, doctype, *rows):
        import types

        doc = types.SimpleNamespace(has_vat=1, lines=[Row(product=product, item_type=kind, warehouse=None, description=product or "X",
                                                          unit="ถุง", qty=1, line_total=100, vat_rate=7)
                                                      for product, kind in rows])
        return [(line["stock"], line["code"]) for line in self.push._lines(doctype, doc)]

    def test_an_express_stock_item_recorded_only_is_a_non_stock_line_without_its_code(self):
        self.assertEqual(self.lines(self.push.PURCHASE, ("P-STOCK", "goods"), ("P-STOCK", "service")),
                         [(True, "ICE-01"), (False, "")])

    def test_sales_lines_follow_the_stock_out_mark(self):
        self.assertEqual(self.lines(self.push.SALES, ("P-LOCAL", "goods"), ("P-LOCAL", "service"), (None, "goods")),
                         [(True, ""), (False, ""), (False, "")])

    def test_purchase_lines_without_a_code_follow_the_stock_in_mark(self):
        self.assertEqual(self.lines(self.push.PURCHASE, ("P-LOCAL", "goods"), ("P-LOCAL", "service")), [(True, ""), (False, "")])

    def test_an_express_non_stock_item_keeps_its_code(self):
        self.assertEqual(self.lines(self.push.SALES, ("P-FREIGHT", "goods"), ("P-FREIGHT", "service")),
                         [(False, "S01"), (False, "S01")])

    def test_a_mixed_document_is_payload_19(self):
        items = [{"name": "ICE", "code": "ICE-01", "item_mode": "stock_item"}, {"name": "FREIGHT", "item_mode": "non_stock_item"}]
        self.assertEqual(common.finalize_payload({"items": items})["payload_version"], 19)


class UnitRemarks(PushModule):
    """按台号码（评估 2026-11-02）：单据 ``serials`` 子表按明细行号挂到那一行，按商品的号码种类拼成附加说明；没有台的行不带。"""

    def test_the_units_of_a_line_become_its_remarks(self):
        products = fake.STATE.db.table("ERP Product")
        products["P-CAR"] = {"name": "P-CAR", "product_name": "UPG20", "express_code": "UPG20", "express_stock": 1,
                             "serial_kind": "vehicle"}
        products["P-PHONE"] = {"name": "P-PHONE", "product_name": "A15", "express_code": "A15", "express_stock": 1,
                               "serial_kind": "device"}
        line = lambda product: Row(product=product, warehouse=None, description=product, unit="คัน", qty=1,  # noqa: E731
                                   line_total=100, vat_rate=7, item_type="goods")
        doc = Row(has_vat=1, lines=[line("P-PHONE"), line("P-CAR"), line(None)],
                  serials=[Row(line_no=2, serial_no="MP1TFR41JTG032993", secondary_no="FUK575", color="ELG"),
                           Row(line_no=1, serial_no="352948094653751", secondary_no="", color="")])
        self.assertEqual([item.get("remarks") for item in self.push._lines(self.push.SALES, doc)],
                         [["S/N 352948094653751"], ["เลขตัวถัง MP1TFR41JTG032993", "เลขเครื่อง FUK575 สี ELG"], None])


class PurchaseSalesVoid(PushModule):
    """采购单 / 销售单放行排队后在 ERP 作废（主会话 11-13 查出：线上会把作废单照入队时冻结的载荷写进 Express、ERP 还记「已写入」；
    「修改」作废原单时原单和新单两张都写）：作废时撤掉排队中 / 转人工的写账件、清账本栏；电脑已领走撤不了的，写完回执到了不记成
    干净的「已写入」，转人工、原因写明「作废后写进了 Express」（采购、销售没有 Express 原生作废载荷，要人在 Express 里处理）。"""

    def setUp(self):
        super().setUp()
        self.cancelled, self.lost = [], False

    def queued(self, doctype, status="submitted", job_status="queued"):
        table = fake.STATE.db.table(doctype)
        table["D-1"] = {"name": "D-1", "creation": "2026-10-25 10:00:00", "owner": "a@x", "status": status,
                        "ledger_state": "queued", "ledger_docnum": "", "ledger_job": "J1", "ledger_reason": ""}
        self.job_status = job_status
        return table

    def run_void(self, doctype):
        from unittest import mock
        with mock.patch.object(self.push.jobs, "find_by_name", lambda name: {"job": name, "status": self.job_status}), \
                mock.patch.object(self.push.jobs, "drop", lambda name, reason: self.cancelled.append((name, reason)) or {
                    "status": "manual" if self.lost else "cancelled"}):
            self.push.void(doctype, "D-1")

    def test_voiding_a_queued_purchase_or_sales_document_cancels_its_write(self):
        for doctype in ("Purchase Document", "ERP Sales Document"):
            self.cancelled.clear()
            table = self.queued(doctype, status="void")
            self.run_void(doctype)
            self.assertEqual(self.cancelled, [("J1", "voided")], doctype)
            self.assertEqual((table["D-1"]["ledger_state"], table["D-1"]["ledger_job"]), (None, None), doctype)

    def test_voiding_what_may_already_be_in_express_keeps_the_job_until_it_is_known(self):
        """12-23：电脑领走后没了回执（结果不明）时作废：不撤、账本栏不清（清了，Express 里那张就没人知道）；迟到的回执说写成了 → 作废后写进了、
        单号留着；说没写进去（件被撤掉）才清。"""
        from unittest import mock
        self.lost = True
        for doctype in ("Purchase Document", "ERP Sales Document"):
            for receipt, want in (("success", ("held", self.push.contracts.VOIDED_AFTER_WRITE, "J1", "HP-9")),
                                  ("cancelled", (None, "", None, ""))):
                table = self.queued(doctype, status="void")
                table["D-1"].update(ledger_state="held", ledger_reason=self.push.jobs.LOST)
                self.run_void(doctype)
                self.assertEqual((table["D-1"]["ledger_state"], table["D-1"]["ledger_reason"], table["D-1"]["ledger_job"]),
                                 ("held", self.push.jobs.LOST, "J1"), doctype)
                with mock.patch.object(self.push, "company_of", lambda doctype, name: ""):
                    self.push.job_changed({"source_doctype": doctype, "source_name": "D-1", "status": receipt, "job": "J1",
                                           "docnum": "HP-9" if receipt == "success" else "", "reason": ""})
                self.assertEqual((table["D-1"]["ledger_state"], table["D-1"]["ledger_reason"], table["D-1"]["ledger_job"],
                                  table["D-1"]["ledger_docnum"]), want, (doctype, receipt))

    def test_voiding_a_late_write_keeps_the_ledger_columns(self):
        # 迟到写成转人工的采购 / 销售单作废：确实写进了 Express，同已写入——账本栏不清（不当成「没写过」），采购 / 销售没有原生作废载荷
        for doctype in ("Purchase Document", "ERP Sales Document"):
            self.cancelled.clear()
            table = self.queued(doctype, status="void")
            table["D-1"].update(ledger_state="held", ledger_reason=self.push.contracts.MOVED_DURING_WRITE,
                                ledger_docnum="HP-OLD", ledger_job="J1")
            self.job_status = "success"
            self.run_void(doctype)
            self.assertEqual((table["D-1"]["ledger_state"], table["D-1"]["ledger_docnum"], table["D-1"]["ledger_job"]),
                             ("held", "HP-OLD", "J1"), doctype)

    def test_a_job_already_taken_is_left_and_its_receipt_is_not_a_clean_write(self):
        from unittest import mock
        table = self.queued("Purchase Document", status="void", job_status="leased")
        self.run_void("Purchase Document")
        self.assertEqual(self.cancelled, [])  # 电脑正在写：撤不了
        self.assertEqual(table["D-1"]["ledger_job"], "J1")
        with mock.patch.object(self.push, "company_of", lambda doctype, name: ""):
            self.push.job_changed({"source_doctype": "Purchase Document", "source_name": "D-1", "status": "success",
                                   "job": "J1", "docnum": "HP691025-001"})
        self.assertEqual(table["D-1"]["ledger_state"], "held")
        self.assertEqual(table["D-1"]["ledger_reason"], self.push.contracts.VOIDED_AFTER_WRITE)
        self.assertEqual(table["D-1"]["ledger_docnum"], "HP691025-001")  # 单号如实留着，人去 Express 里处理

    def test_the_web_void_and_amend_paths_call_it(self):
        import pathlib
        root = pathlib.Path(__file__).resolve().parents[1] / "apps/pearnly_erp_portal/pearnly_erp_portal"
        purchase = (root / "purchasing/entry.py").read_text(encoding="utf-8")
        sales = (root / "sales/entry.py").read_text(encoding="utf-8")
        cancel = purchase[purchase.index("def _cancel("):purchase.index("def cancel(")]
        self.assertIn('express_push.void("Purchase Document"', cancel)  # 「修改」作废原单也走 _cancel
        sales_cancel = sales[sales.index("def cancel("):sales.index("def payment(")]
        self.assertIn('express_push.void("ERP Sales Document"', sales_cancel)


class VoidedSourceGuard(PushModule):
    """领单前兜底（11-13）：来源单据已作废的写账件不再交给电脑（`desktop.still_wanted` → `push.still_wanted`），作废原单那一件照写；
    旧单（非 v2）在 `service.set_status` 作废也撤写账件。"""

    def test_a_voided_source_is_not_wanted_but_its_void_job_is(self):
        for doctype in ("Purchase Document", "ERP Sales Document", "ERP Stock Entry"):
            table = fake.STATE.db.table(doctype)
            table["D-9"] = {"name": "D-9", "status": "void"}
            self.assertFalse(self.push.still_wanted({"source_doctype": doctype, "source_name": "D-9",
                                                     "request_key": "erp:D-9"}), doctype)
            table["D-9"]["status"] = "submitted"
            self.assertTrue(self.push.still_wanted({"source_doctype": doctype, "source_name": "D-9",
                                                    "request_key": "erp:D-9"}), doctype)
        table = fake.STATE.db.table("ERP Stock Entry")
        table["D-9"]["status"] = "void"
        self.assertTrue(self.push.still_wanted({"source_doctype": "ERP Stock Entry", "source_name": "D-9",
                                                "request_key": self.push.stock_entry.VOID_REQUEST + "D-9"}))
        self.assertTrue(self.push.still_wanted({"source_doctype": "ERP Collection", "source_name": "C-1"}))

    def test_the_cancel_of_a_voided_source_clears_the_ledger_columns(self):
        # 领单前撤掉的那件回到产品：单据已作废，账本栏清空（同作废时撤），不记成「失败」
        table = fake.STATE.db.table("Purchase Document")
        table["D-8"] = {"name": "D-8", "status": "void", "ledger_state": "queued", "ledger_job": "J8",
                        "ledger_docnum": "", "ledger_reason": ""}
        self.push.job_changed({"source_doctype": "Purchase Document", "source_name": "D-8", "status": "cancelled",
                               "reason": "voided", "job": "J8", "request_key": "erp:D-8"})
        self.assertEqual((table["D-8"]["ledger_state"], table["D-8"]["ledger_job"], table["D-8"]["ledger_reason"]),
                         (None, None, ""))

    def test_the_old_status_path_and_the_hook_are_wired(self):
        import pathlib
        root = pathlib.Path(__file__).resolve().parents[1] / "apps/pearnly_erp_portal/pearnly_erp_portal"
        service = (root / "purchasing/service.py").read_text(encoding="utf-8")
        body = service[service.index("def set_status("):service.index("def _post_stock(")]
        self.assertIn('express_push.void("Purchase Document", doc.name)', body)
        self.assertLess(body.index("doc.save()"), body.index('express_push.void("Purchase Document"'))
        hooks = (root / "hooks.py").read_text(encoding="utf-8")
        self.assertIn('"still_wanted": "pearnly_erp_portal.express.desktop.still_wanted"', hooks)


class StockVoid(PushModule):
    """B 段 ①：已写进 Express 的出入库单在 ERP 作废 → 排一件作废原单；回执记在作废栏上，写入时的单号和状态不动。"""

    def setUp(self):
        super().setUp()
        self.docs = fake.STATE.db.table("ERP Stock Entry")
        self.enqueued = []

        import datetime as dt
        frappe.utils.get_datetime = lambda value: dt.datetime.fromisoformat(str(value))

    def written(self, **extra):
        self.docs["SE-1"] = {"name": "SE-1", "creation": "2026-10-25 10:00:00", "owner": "a@x", "ledger_state": "written",
                             "ledger_docnum": "OU691025-001", "ledger_void_job": None, **extra}

    def test_a_written_entry_queues_a_void_and_the_receipt_marks_it_cancelled(self):
        from unittest import mock
        from pearnly_erp_portal.express import stock_entry
        self.written()
        with mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                mock.patch.object(stock_entry, "void_payload",
                                  lambda name, company: {"payload": {"payload_version": 8, "action": "void"}, "book": {"key": "BK"}}), \
                mock.patch.object(self.push.jobs, "enqueue", lambda **kw: self.enqueued.append(kw) or {"job": "J9"}):
            self.push.void("ERP Stock Entry", "SE-1")
            self.push.void("ERP Stock Entry", "SE-1")  # 已排过：不再排
        self.assertEqual(len(self.enqueued), 1)
        self.assertTrue(self.enqueued[0]["request_key"].startswith(stock_entry.VOID_REQUEST))
        self.assertEqual((self.docs["SE-1"]["ledger_void_state"], self.docs["SE-1"]["ledger_void_job"]), ("queued", "J9"))
        self.push.job_changed({"source_doctype": "ERP Stock Entry", "source_name": "SE-1", "status": "success", "job": "J9",
                               "request_key": self.enqueued[0]["request_key"], "docnum": "OU691025-001"})
        self.assertEqual(self.docs["SE-1"]["ledger_void_state"], "voided")
        self.assertEqual((self.docs["SE-1"]["ledger_state"], self.docs["SE-1"]["ledger_docnum"]), ("written", "OU691025-001"))
        self.push.job_changed({"source_doctype": "ERP Stock Entry", "source_name": "SE-1", "status": "manual", "job": "J9",
                               "request_key": self.enqueued[0]["request_key"], "reason": "[VOID_DOCUMENT_CHANGED] x"})
        self.assertEqual((self.docs["SE-1"]["ledger_void_state"], self.docs["SE-1"]["ledger_void_reason"]),
                         ("held", "[VOID_DOCUMENT_CHANGED] x"))

    def test_voiding_before_the_computer_wrote_it_cancels_the_queued_job(self):
        from unittest import mock
        self.written(ledger_state="queued", ledger_docnum="", ledger_job="J1")
        cancelled = []
        with mock.patch.object(self.push.jobs, "find_by_name", lambda name: {"job": name, "status": "queued"}), \
                mock.patch.object(self.push.jobs, "drop", lambda name, reason: cancelled.append((name, reason)) or {"status": "cancelled"}):
            self.push.void("ERP Stock Entry", "SE-1")
        self.assertEqual(cancelled, [("J1", "voided")])
        self.assertEqual((self.docs["SE-1"]["ledger_state"], self.docs["SE-1"]["ledger_job"]), (None, None))

    def test_a_write_that_lands_after_the_void_is_voided_at_once(self):
        """电脑正在写（领走了撤不了）时 ERP 作废：写完的回执一到就排作废原单。"""
        from unittest import mock
        self.written(ledger_state="queued", ledger_docnum="", ledger_job="J1", status="void")
        calls = []
        with mock.patch.object(self.push, "_void", lambda doctype, name: calls.append(name)), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: None):
            self.push.job_changed({"source_doctype": "ERP Stock Entry", "source_name": "SE-1", "status": "success",
                                   "job": "J1", "request_key": "erp:stock:SE-1@x", "docnum": "OU691025-002"})
        self.assertEqual(calls, ["SE-1"])
        self.assertEqual(self.docs["SE-1"]["ledger_docnum"], "OU691025-002")

    def test_a_late_write_held_for_a_person_is_voided_as_written(self):
        """迟到写成转人工（停下、单号在单据上，确实写进了 Express）的出入库单作废：照已写入排作废原单，账本栏不清（11-28 ④）。"""
        from unittest import mock
        from pearnly_erp_portal.express import stock_entry
        self.written(ledger_state="held", ledger_reason=self.push.contracts.MOVED_DURING_WRITE)
        with mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                mock.patch.object(stock_entry, "void_payload",
                                  lambda name, company: {"payload": {"payload_version": 8, "action": "void"}, "book": {"key": "BK"}}), \
                mock.patch.object(self.push.jobs, "enqueue", lambda **kw: self.enqueued.append(kw) or {"job": "J9"}):
            self.push.void("ERP Stock Entry", "SE-1")
        self.assertEqual(len(self.enqueued), 1)
        self.assertEqual((self.docs["SE-1"]["ledger_state"], self.docs["SE-1"]["ledger_docnum"], self.docs["SE-1"]["ledger_void_state"]),
                         ("held", "OU691025-001", "queued"))

    def test_an_entry_never_written_is_only_voided_in_erp(self):
        from unittest import mock
        self.written(ledger_state="held", ledger_docnum="")
        with mock.patch.object(self.push.jobs, "enqueue", lambda **kw: self.enqueued.append(kw) or {"job": "J9"}):
            self.push.void("ERP Stock Entry", "SE-1")
        self.assertEqual(self.enqueued, [])
        self.assertFalse(self.docs["SE-1"].get("ledger_void_state"))

    def test_an_entry_from_a_count_sent_to_express_cannot_be_voided_on_its_own(self):
        """盘点整份轧差写一张 TK，它生成的单不逐张写：盘点进了写 Express 就不让单独作废（验收 10-25），没进的照常作废。"""
        from unittest import mock
        import types
        utils = sys.modules["frappe.utils"]
        if not hasattr(utils, "now"):
            utils.now = lambda: "2026-10-25 10:00:00"
        from pearnly_erp_portal.inventory import documents
        entry = types.SimpleNamespace(name="AD-1", status="submitted", direction="out", ref_type="count", ref_id="STC-1",
                                      warehouse="W1")
        entry.get = lambda key, default=None: getattr(entry, key, default)
        reversed_ = []
        for count_state, blocked in (("written", True), ("queued", True), (None, False)):
            with mock.patch.object(documents.guard, "require", lambda *a, **k: None), \
                    mock.patch.object(documents.frappe.db, "sql", lambda *a, **k: None, create=True), \
                    mock.patch.object(documents, "_get", lambda name: entry), \
                    mock.patch.object(documents.frappe.db, "get_value", lambda doctype, name, field: count_state, create=True), \
                    mock.patch.object(documents.stock, "reverse_movements", lambda **kw: reversed_.append(kw["ref_id"])), \
                    mock.patch.object(documents.warehouses, "company_of", lambda w: "CO-1"), \
                    mock.patch.object(documents.access, "write_entry", lambda doc, action: None), \
                    mock.patch.object(self.push, "void", lambda doctype, name: None), \
                    mock.patch.object(documents.frappe.db, "commit", lambda: None, create=True):
                entry.status = "submitted"
                if blocked:
                    with self.assertRaises(Exception) as raised:
                        documents.void_entry("AD-1")
                    self.assertIn("stock.countEntryVoid", str(raised.exception))
                else:
                    documents.void_entry("AD-1")
        self.assertEqual(reversed_, ["AD-1"])


class LinkStates(PushModule):
    """「接 Express」状态 × 各入口（评估 docs/work/2026-11-01-express-link-states-评估.md 1 节总表，主会话 11-01 审定）：
    写不写只看公司勾着「接 Express」、有接上时刻，且单据开始时刻（盘点 = 开盘点，其余 = 建单，采购「修改」沿原单）不早于它；
    不看此刻 CC 桌面版报没报账套（提交时正好没报的照排，停在没有账套等它回来）；断开优先（撤下、标已断开、不再写）。"""

    LINKED = "2026-10-20 00:00:00"
    BEFORE, AFTER = "2026-10-19 09:00:00", "2026-10-21 09:00:00"

    def setUp(self):
        super().setUp()
        self.link_fixture()

    def link_fixture(self):
        import datetime as dt
        utils = sys.modules["frappe.utils"]
        utils.get_datetime = lambda value: value if isinstance(value, dt.datetime) else dt.datetime.fromisoformat(str(value))
        utils.now_datetime = lambda: dt.datetime(2026, 10, 24, 10, 0)
        patcher = mock.patch.object(frappe, "utils", utils, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.enqueued = []
        for target, value in ((frappe, "enqueue"), (frappe, "publish_realtime")):
            patcher = mock.patch.object(target, value, lambda *a, **kw: self.enqueued.append(kw), create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(frappe.db, "commit", lambda: None, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        fake.STATE.db.table("ERP Warehouse").update({"W1": {"name": "W1", "company": "CO-1"},
                                                     "W9": {"name": "W9", "company": "CO-9"}})
        fake.STATE.db.table("ERP Company")["CO-9"] = {"name": "CO-9", "express_enabled": 1,
                                                      "express_linked_at": self.LINKED}
        masters = types.ModuleType("pearnly_erp_portal.express.masters")  # 主档同步不在这里测：准备时的读取、写成后的同步
        masters.ensure = masters.forget = masters.queue = lambda *a, **k: None
        patcher = mock.patch.dict(sys.modules, {"pearnly_erp_portal.express.masters": masters})
        patcher.start()
        self.addCleanup(patcher.stop)

    def company(self, enabled=1, linked_at=LINKED):
        fake.STATE.db.table("ERP Company")["CO-1"].update(express_enabled=enabled, express_linked_at=linked_at)

    def documents(self, created):
        """五种单各一张，建单 / 开盘点在 ``created``，都已到「可以写了」的状态。"""
        db = fake.STATE.db
        db.table("Purchase Document")["PUR-1"] = {"name": "PUR-1", "status": "submitted", "doc_kind": "purchase_invoice",
                                                  "company": "CO-1", "creation": created}
        db.table("ERP Sales Document")["SD-1"] = {"name": "SD-1", "status": "submitted", "doc_kind": "receipt",
                                                  "company": "CO-1", "creation": created}
        db.table("ERP Stock Entry")["SE-1"] = {"name": "SE-1", "status": "submitted", "direction": "in", "ref_type": None,
                                               "warehouse": "W1", "creation": created}
        db.table("ERP Stock Count")["STC-1"] = {"name": "STC-1", "status": "Posted", "warehouse": "W1", "creation": created}
        db.table("ERP POS Day Summary")["PDS-1"] = {"name": "PDS-1", "status": "submitted", "company": "CO-1",
                                                    "creation": created}
        return {"Purchase Document": "PUR-1", "ERP Sales Document": "SD-1", "ERP Stock Entry": "SE-1",
                "ERP Stock Count": "STC-1", "ERP POS Day Summary": "PDS-1"}

    def test_documents_of_a_conversation_with_a_chosen_book_are_written_before_the_first_sync(self):
        """D-268（12-29 真机）：公司勾了「接 Express」、主档还没落过库（同期几本没选过现用的，同步停着）。在选好账套的对话 / 代录里建的单照排，
        从这一刻起算接上；原来单建了、什么状态都没有，代录只报失败、不说原因。对话开始以前就有的单、没选账套的、网页的照旧不写。"""
        company = fake.STATE.db.table("ERP Company")["CO-1"]
        conversation, masters = self.push.conversation, sys.modules["pearnly_erp_portal.express.masters"]
        for begun, created, wanted in (("2026-10-21 08:00:00", self.AFTER, "queued"), ("2026-10-22 08:00:00", self.AFTER, None), (None, self.AFTER, None)):
            with self.subTest(begun=begun):
                self.company(linked_at=None)
                company.pop("express_pos_from", None)
                synced = []
                with mock.patch.object(conversation, "began", lambda row, task=None: begun), mock.patch.object(masters, "queue", synced.append):  # noqa: B023
                    self.assertEqual(set(self.queued(created).values()), {wanted})
                    self.assertEqual(bool(self.push.owner("CO-1", created)), bool(wanted))
                self.assertEqual((str(company["express_linked_at"] or "")[:19], company.get("express_pos_from")), ("2026-10-24 10:00:00", "2026-10-24") if wanted else ("", None))   # 记的是此刻，不拨回到那张单：以前的小票不会跟着补写
                self.assertEqual(synced, ["CO-1"] if wanted else [])
        # 接上时刻已经有了、比单晚：同一段对话里开始的照写，先点后建的那张、重新选过一次账套都不影响先建的
        with mock.patch.object(conversation, "began", lambda row, task=None: "2026-10-21 08:00:00"):
            self.company(linked_at="2026-10-23 00:00:00")
            self.assertEqual(set(self.queued(self.AFTER).values()), {"queued"})
            self.assertEqual(set(self.queued(self.BEFORE).values()), {None})
        self.company(enabled=0, linked_at=None)   # 没勾「接 Express」：对话里也不写
        with mock.patch.object(conversation, "began", lambda row, task=None: "2026-10-01 00:00:00"):
            self.assertEqual(set(self.queued(self.AFTER).values()), {None})

    def test_a_correction_of_the_document_that_made_the_link_is_written_too(self):
        """12-30 复审：接上时刻是对话里第一张单提交时记的，晚于它建单；之后在网页「修改」它出的新单照写（提交前也照问），原单写成、写失败、
        还排着都一样。断开又重新接上以后，断开前排过的那张的「修改」不写。"""
        table, masters = fake.STATE.db.table("Purchase Document"), sys.modules["pearnly_erp_portal.express.masters"]
        for state in ("written", "failed", "held", None):
            for linked_again, wanted in ((None, "queued"), ("2026-10-25 00:00:00", None)):
                with self.subTest(state=state, linked_again=linked_again), mock.patch.object(masters, "queue", lambda company: None):
                    self.company(linked_at=None)
                    with mock.patch.object(self.push.conversation, "began", lambda row, task=None: "2026-10-21 08:00:00"):
                        self.assertEqual(self.queued(self.AFTER)["Purchase Document"], "queued")
                    table["PUR-1"].update(status="void", ledger_state=state)
                    if linked_again:
                        self.company(linked_at=linked_again)
                    for name, source in (("PUR-2", "PUR-1"), ("PUR-3", "PUR-2")):   # 再修改一次也照写
                        table[name] = {**{key: value for key, value in table["PUR-1"].items() if not key.startswith("ledger_")},
                                       "name": name, "status": "submitted", "corrected_from": source, "creation": "2026-10-26 09:00:00"}
                        self.assertEqual(self.push.counts_from("CO-1", self.push.started("Purchase Document", source)), bool(wanted))
                        self.push.queue("Purchase Document", name)
                        self.assertEqual(table[name].get("ledger_state"), wanted)

    def test_choosing_the_book_counts_as_connected_from_then_on(self):
        """人选定了账套（公司页、LINE、对话选择器）：之后的单就写，不等主档第一次落库；已接上的、没勾的不动。"""
        company, masters = fake.STATE.db.table("ERP Company")["CO-1"], sys.modules["pearnly_erp_portal.express.masters"]
        for enabled, before, after in ((1, None, "2026-10-24 10:00:00"), (1, self.LINKED, self.LINKED), (0, None, "")):
            with self.subTest(enabled=enabled, before=before), mock.patch.object(masters, "queue", lambda company: None):
                self.company(enabled=enabled, linked_at=before)
                self.push.link_now("CO-1")
                self.assertEqual(str(company["express_linked_at"] or ""), after)
        for path, call in (("express/masters.py", "def choose_book"), ("express/book_choice.py", "def choose("), ("masters/cc_projects.py", "def remember_ledger")):
            body = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal" / path).read_text(encoding="utf-8").split(call, 1)[1].split("\ndef ", 1)[0]
            self.assertIn("push.link_now(", body, path)

    def queued(self, created):
        """每种单 :func:`push.queue` 后的状态。"""
        out = {}
        for doctype, name in self.documents(created).items():
            self.push.queue(doctype, name)
            out[doctype] = fake.STATE.db.table(doctype)[name].get("ledger_state")
        return out

    def test_unchecked_or_never_linked_companies_write_nothing(self):
        """① 没勾；② 勾了但还没接上（CC 桌面版还没报账套、或报了还没第一次同步落库：没有接上时刻）：哪种单都不排。"""
        for enabled, linked_at in ((0, self.LINKED), (0, None), (1, None)):
            self.company(enabled, linked_at)
            self.assertEqual(set(self.queued(self.AFTER).values()), {None}, (enabled, linked_at))
        self.assertEqual(self.enqueued, [])
        self.assertFalse(self.push.started_linked("Purchase Document", "PUR-1"))
        self.assertIsNone(self.push.linked_at("CO-1"))

    def test_documents_started_after_the_link_are_queued_without_looking_at_the_computer(self):
        """③ 接上：五种单都排（排进后台准备）。判据不看此刻 CC 桌面版报没报账套（④c：提交时正好没报的也排，原来永久漏写）。"""
        self.company()
        with mock.patch.object(self.push, "connected", side_effect=AssertionError("must not look at the books")):
            self.assertEqual(set(self.queued(self.AFTER).values()), {"queued"})
        self.assertEqual(len(self.enqueued), 5)
        self.assertTrue(self.push.started_linked("ERP Stock Count", "STC-1"))

    def test_the_minute_retry_leaves_a_document_waiting_in_a_hands_on_task_to_that_task(self):
        """每分钟那一轮（`poll`）只重试直写停下的单：交给代录、在任务里等电脑的那张不按直写推（原来会被当成直写写进去，
        串了模式），改为叫醒那个任务再按代录交一次（共用层 `tasks.wake_waiting`）。"""
        F = ledger_columns()
        self.company()
        self.documents(self.AFTER)
        self.push.queue("Purchase Document", "PUR-1")
        row = fake.STATE.db.table("Purchase Document")["PUR-1"]
        row.update({F["state"]: "held", F["reason"]: E.NO_BOOK, F["job"]: None})
        from pearnly_core.express_operator import tasks
        from pearnly_erp_portal.express import operator

        sent, woken = [], []
        with mock.patch.object(operator, "waiting_targets", lambda: {("Purchase Document", "PUR-1")}), \
                mock.patch.object(tasks, "wake_waiting", lambda: woken.append(1)), \
                mock.patch.object(self.push, "send", lambda doctype, name, operator=None, **kw: sent.append(name)):
            self.push.poll()
        self.assertEqual((sent, woken), ([], [1]))
        with mock.patch.object(operator, "waiting_targets", lambda: set()), \
                mock.patch.object(tasks, "wake_waiting", lambda: None), \
                mock.patch.object(self.push, "send", lambda doctype, name, operator=None, **kw: sent.append(name)):
            self.push.poll()
        self.assertEqual(sent, ["PUR-1"])  # 不归代录的照旧每分钟再试

    def test_the_minute_poll_gives_up_a_document_that_turned_to_a_choice_after_it_was_listed(self):
        """11-28 B ③b：巡检用普通读列出「排队中」的单，逐张交时单已被别的路径转成要人选（答案已记住）：按锁内现值放弃，
        不准备、不排件；人工「再写一次」、答题后的 resume 不带巡检标记，照原路径往下准备。"""
        F = ledger_columns()
        self.company()
        self.documents(self.AFTER)
        self.push.queue("Purchase Document", "PUR-1")
        row = fake.STATE.db.table("Purchase Document")["PUR-1"]
        row.update({F["state"]: "queued", F["reason"]: "", F["job"]: None})
        from pearnly_core.express_operator import tasks
        from pearnly_erp_portal.express import operator

        real, seen, queued = self.push.send, {}, []

        def turned(doctype, name, operator=None, **kw):
            if name == "PUR-1":
                row.update({F["state"]: "held", F["reason"]: "choice_needed:account"})  # 列出之后、拿锁之前
            seen[name] = real(doctype, name, operator=operator, **kw)
            return seen[name]

        with mock.patch.object(operator, "waiting_targets", lambda: set()), \
                mock.patch.object(tasks, "wake_waiting", lambda: None), \
                mock.patch.object(self.push, "send", turned), \
                mock.patch.object(self.push.jobs, "enqueue", lambda **kw: queued.append(kw) or {"job": "J9"}):
            self.push.poll()
        self.assertEqual(seen["PUR-1"]["status"], "skipped")
        self.assertEqual((row[F["state"]], row[F["reason"]], row[F["job"]]), ("held", "choice_needed:account", None))
        self.assertFalse([kw for kw in queued if kw.get("source_name") == "PUR-1"])
        # 人工「再写一次」/ 答题后的 resume：不带巡检标记，越过这道判断照常准备
        prepared = []
        with mock.patch.object(self.push, "document", lambda doctype, name: prepared.append(name) or {"skip": True}):
            again = self.push.send("Purchase Document", "PUR-1")
        self.assertEqual(prepared, ["PUR-1"])  # 走到了准备那一步
        self.assertNotEqual((again or {}).get("status"), "skipped")

    def test_the_minute_round_reaches_a_document_behind_any_number_of_ones_held_for_a_person(self):
        """12-22 限制整改 H4：原来每类只取最旧的 100 张再逐张跳过，要人处理的旧单一直占着，后面等电脑的单永远「等待中」。
        到点停下的，下一轮从停下的那张接着，不从最旧的重来。"""
        F = ledger_columns()
        self.company()
        table = fake.STATE.db.table("Purchase Document")
        for index in range(150):
            table[f"H-{index:03d}"] = {"name": f"H-{index:03d}", "status": "submitted", "company": "CO-1", "creation": self.AFTER,
                                       F["state"]: "held", F["reason"]: "choice_needed:account", F["job"]: None}
        for index in range(130):
            table[f"Q-{index:03d}"] = {"name": f"Q-{index:03d}", "status": "submitted", "company": "CO-1", "creation": self.AFTER,
                                       F["state"]: "held", F["reason"]: E.NO_BOOK, F["job"]: None}
        from pearnly_core.express_operator import tasks
        from pearnly_erp_portal.express import operator

        kept = {}
        cache = types.SimpleNamespace(get_value=kept.get, delete_value=lambda key: kept.pop(key, None),
                                      set_value=lambda key, value, expires_in_sec=None: kept.__setitem__(key, value))
        sent, clock = [], [0.0]

        def send(doctype, name, operator=None, **kw):
            sent.append(name)
            clock[0] += 1

        with mock.patch.object(operator, "waiting_targets", lambda: set()), mock.patch.object(tasks, "wake_waiting", lambda: None), \
                mock.patch.object(self.push, "send", send), mock.patch.object(frappe, "cache", cache, create=True), \
                mock.patch.object(self.push.time, "monotonic", lambda: clock[0]):
            kinds = len(self.push.DIRECTIONS)
            with mock.patch.object(self.push, "POLL_SECONDS", 1000 * kinds):
                self.push.poll()
            self.assertEqual(sorted(sent), [f"Q-{index:03d}" for index in range(130)])
            self.assertEqual(kept, {})
            sent.clear()
            with mock.patch.object(self.push, "POLL_SECONDS", 70 * kinds):
                self.push.poll()
                self.assertEqual(len(sent), 70)
                self.push.poll()
            self.assertEqual(set(sent), {f"Q-{index:03d}" for index in range(130)})  # 两轮合起来一张不漏
            # 一类积压很多时，别的类这一轮照样轮到；名单变化当场重判的也有时限（在报名单的那次请求里）
            fake.STATE.db.table("ERP Sales Document")["SD-9"] = {
                "name": "SD-9", "status": "submitted", "company": "CO-1", "creation": self.AFTER,
                F["state"]: "held", F["reason"]: E.NO_BOOK, F["job"]: None}
            sent.clear()
            with mock.patch.object(self.push, "POLL_SECONDS", 5 * kinds):
                self.push.poll()
            self.assertIn("SD-9", sent)
            sent.clear()
            self.push.rejudge_no_book()
            self.assertEqual(len(sent), self.push.REJUDGE_SECONDS)

    def test_a_lock_wait_on_one_document_does_not_stop_the_minute_round(self):
        """12-03 取号等锁 ⑥：每分钟那一轮里一张撞上等锁超时（1205）或冲突：只回滚这一张、下一分钟再交；这一轮照常往下走
        （代录叫醒、MR.ERP 巡检照跑）。别的错误照旧抛。"""
        F = ledger_columns()
        self.company()
        self.documents(self.AFTER)
        for doctype, name in (("Purchase Document", "PUR-1"), ("ERP Sales Document", "SD-1")):
            self.push.queue(doctype, name)
            fake.STATE.db.table(doctype)[name].update({F["state"]: "held", F["reason"]: E.NO_BOOK, F["job"]: None})
        row = fake.STATE.db.table("Purchase Document")["PUR-1"]
        from pearnly_core.express_operator import tasks
        from pearnly_erp_portal.express import operator

        timeout = type("QueryTimeoutError", (Exception,), {})
        frappe.QueryTimeoutError = timeout
        self.addCleanup(delattr, frappe, "QueryTimeoutError")
        self.enterContext(mock.patch.object(frappe, "clear_messages", lambda: None, create=True))
        woken, sent = [], []

        def busy(doctype, name, operator=None, **kw):
            if name == "PUR-1":
                raise timeout("Lock wait timeout exceeded")
            sent.append(name)

        with mock.patch.object(operator, "waiting_targets", lambda: set()), \
                mock.patch.object(tasks, "wake_waiting", lambda: woken.append(1)), \
                mock.patch.object(self.push, "send", busy):
            self.push.poll()  # 不抛
        self.assertEqual((sent, woken), (["SD-1"], [1]))  # 后面的单照常交，代录照常叫醒
        self.assertEqual((row[F["state"]], row[F["reason"]], row[F["job"]]), ("held", E.NO_BOOK, None))  # 还停在原处，下一分钟再交

        def broken(doctype, name, operator=None, **kw):
            raise KeyError("not a lock wait")

        with mock.patch.object(operator, "waiting_targets", lambda: set()), \
                mock.patch.object(tasks, "wake_waiting", lambda: None), \
                mock.patch.object(self.push, "send", broken), self.assertRaises(KeyError):
            self.push.poll()

    def test_a_change_of_the_book_list_rejudges_only_documents_held_for_no_book(self):
        """12-04 testerp：准备时这家一本账套都没连（停在「没有账套」），之后账套报上来了却一直停着（测试环境调度停、巡检不跑；生产也要
        等下一分钟），待处理那句按此刻名单列期间、读起来自相矛盾。名单一变（`companies.announce`）就把停在「没有账套」的单当场再准备
        一次；别的停下原因不碰；交给代录的不碰；一张撞等锁不连累别的。"""
        F = ledger_columns()
        self.company()
        self.documents(self.AFTER)
        for doctype, name, reason in (("Purchase Document", "PUR-1", E.NO_BOOK), ("ERP Sales Document", "SD-1", E.NO_BOOK),
                                      ("ERP Stock Entry", "SE-1", "choice_needed:account")):
            self.push.queue(doctype, name)
            fake.STATE.db.table(doctype)[name].update({F["state"]: "held", F["reason"]: reason, F["job"]: None})
        from pearnly_erp_portal.express import operator

        timeout = type("QueryTimeoutError", (Exception,), {})
        frappe.QueryTimeoutError = timeout
        self.addCleanup(delattr, frappe, "QueryTimeoutError")
        self.enterContext(mock.patch.object(frappe, "clear_messages", lambda: None, create=True))
        sent = []

        def send(doctype, name, operator=None, **kw):
            sent.append(name)
            if name == "SD-1":  # 先轮到的这一类里撞等锁：只回滚它，后面那类照常
                raise timeout("Lock wait timeout exceeded")

        with mock.patch.object(operator, "waiting_targets", lambda: set()), mock.patch.object(self.push, "send", send):
            self.push.rejudge_no_book()
        self.assertEqual(sorted(sent), ["PUR-1", "SD-1"])  # 只看「没有账套」的（SE-1 停在要人选，不碰）；撞等锁那张不连累别的
        sent.clear()
        with mock.patch.object(operator, "waiting_targets", lambda: {("ERP Sales Document", "SD-1")}), \
                mock.patch.object(self.push, "send", lambda doctype, name, operator=None, **kw: sent.append(name)):
            self.push.rejudge_no_book()
        self.assertEqual(sent, ["PUR-1"])  # 交给代录、在任务里等电脑的不按直写推

    def test_the_minute_poll_still_sends_what_it_should(self):
        """同一道判断不挡巡检该交的：排队中没有件、停在会自己好的原因上的照常交。"""
        self.assertTrue(self.push._polled(Row(ledger_state="queued", ledger_reason="", ledger_job=None)))
        self.assertTrue(self.push._polled(Row(ledger_state="held", ledger_reason=E.NO_BOOK, ledger_job=None)))
        self.assertFalse(self.push._polled(Row(ledger_state="held", ledger_reason="choice_needed:account", ledger_job=None)))
        self.assertFalse(self.push._polled(Row(ledger_state="queued", ledger_reason="", ledger_job="J1")))

    def test_documents_started_before_the_link_are_never_written(self):
        """④a：开始早于接上时刻（草稿接上前建、接上后提交；接上前开盘点、接上后过账）：不写，也不补。"""
        self.company()
        self.assertEqual(set(self.queued(self.BEFORE).values()), {None})
        self.assertEqual(self.enqueued, [])
        self.push.poll()  # 每分钟那一轮也不会捡起它们
        self.assertEqual(self.enqueued, [])

    def test_kinds_that_never_go_to_express_stay_out(self):
        self.company()
        self.documents(self.AFTER)
        fake.STATE.db.table("ERP Sales Document")["SD-1"]["doc_kind"] = "quotation"
        fake.STATE.db.table("ERP Stock Entry")["SE-1"]["ref_type"] = "count"  # 盘点生成的单：整份盘点写一张 TK
        for doctype, name in (("ERP Sales Document", "SD-1"), ("ERP Stock Entry", "SE-1")):
            self.push.queue(doctype, name)
            self.assertIsNone(fake.STATE.db.table(doctype)[name].get("ledger_state"))

    def test_an_amended_purchase_keeps_the_start_of_the_first_document(self):
        """采购「修改」= 作废原单 + 提交新单：新单沿 ``corrected_from`` 取最早那张的开始时刻。接上前的旧单改了也不推（原单会计可能
        已手录进 Express）；接上后开始的单改了照推。"""
        self.company()
        table = fake.STATE.db.table("Purchase Document")
        for name, created, corrected in (("PUR-OLD", self.BEFORE, None), ("PUR-A1", self.AFTER, "PUR-OLD"),
                                         ("PUR-A2", self.AFTER, "PUR-A1"), ("PUR-NEW", self.AFTER, None),
                                         ("PUR-N1", "2026-10-22 09:00:00", "PUR-NEW")):
            table[name] = {"name": name, "status": "submitted", "doc_kind": "goods", "company": "CO-1", "creation": created,
                           "corrected_from": corrected}
        self.assertEqual(str(self.push.started("Purchase Document", "PUR-A2")), self.BEFORE)
        for name, state in (("PUR-A2", None), ("PUR-N1", "queued")):
            self.push.queue("Purchase Document", name)
            self.assertEqual(table[name].get("ledger_state"), state, name)
        table["PUR-LOOP"] = {"name": "PUR-LOOP", "creation": self.AFTER, "corrected_from": "PUR-LOOP"}  # 坏数据成环：不死循环
        self.assertEqual(str(self.push.started("Purchase Document", "PUR-LOOP")), self.AFTER)

    def test_masters_made_with_a_document_belong_to_the_company_only_if_it_started_linked(self):
        """随单 / 盘点里新建的客户、供应商、商品：单据开始时已接上才归这家公司（写进去后挂码），否则是各家共用的本地档。
        盘点按开盘点那一刻：开盘点没接、中途接上，盘点里建的物料仍是本地档（这份盘点也不写 TK）。"""
        self.company()
        self.assertEqual(self.push.owner("CO-1", self.AFTER), "CO-1")
        self.assertIsNone(self.push.owner("CO-1", self.BEFORE))
        self.assertEqual(self.push.owner("CO-1", None), "CO-1")  # 新单：开始时刻就是此刻
        self.company(linked_at=None)
        self.assertIsNone(self.push.owner("CO-1", None))
        self.assertIsNone(self.push.owner(None, self.AFTER))
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/inventory/count.py").read_text(encoding="utf-8")
        self.assertIn('"express_company": express_push.owner(company, task.creation)', source)
        for path, owner in (("purchasing/entry.py", "express_push.owner(company, started)"),
                            ("sales/entry.py", "express_push.owner(company, started)")):
            self.assertIn(owner, (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal" / path).read_text(encoding="utf-8"))

    def test_a_document_queued_while_the_computer_is_away_waits_and_is_written_when_it_returns(self):
        """④c：提交时 CC 桌面版没报账套 → 照排，准备时停在「没有账套」（会自己好的原因）；每分钟再试，电脑回来就交进写账队列。"""
        self.company()
        self.documents(self.AFTER)
        self.push.queue("Purchase Document", "PUR-1")
        row = fake.STATE.db.table("Purchase Document")["PUR-1"]
        self.assertEqual(row["ledger_state"], "queued")
        results = iter([{"hold": E.NO_BOOK}, {"payload": {"payload_version": 4}, "book": {"key": "BK"}}])
        made = []
        with mock.patch.object(self.push, "document", lambda doctype, name: {"ref": "PUR-1@x", "number": "IV-1"}), \
                mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                mock.patch.object(self.push.prepare, "prepare", lambda *a, **k: next(results)), \
                mock.patch.object(self.push, "actor_of", lambda *a: "a@x"), \
                mock.patch.object(self.push.jobs, "of_source", lambda *a: []), \
                mock.patch.object(self.push.jobs, "enqueue", lambda **kw: made.append(kw) or {"job": "J1"}):
            self.push.send("Purchase Document", "PUR-1")
            self.assertEqual((row["ledger_state"], row["ledger_reason"]), ("held", E.NO_BOOK))
            # A 线 11-12 A9：「没有账套」不算等电脑（判定、计划如实报），每分钟那一轮仍再看（电脑报了账套就接着写）
            self.assertIn(E.NO_BOOK, E.POLL_REASONS)
            self.assertNotIn(E.NO_BOOK, E.RETRY_REASONS)
            self.push.poll()
        self.assertEqual((len(made), row["ledger_job"]), (1, "J1"))

    def test_every_kind_written_notes_the_book_of_that_year(self):
        """D-309：五种单与收款，直写、代录都从同一处收回执；写成的记下这家这一年写的是哪本。没写成的、作废那一件不记。"""
        from pearnly_erp_portal.express import desktop, own_book, stock_entry
        self.company()
        documents = {**self.documents(self.AFTER), "ERP Collection": "REC-1"}
        fake.STATE.db.table("ERP Collection")["REC-1"] = {"name": "REC-1", "company": "CO-1", "doc_date": "2026-10-24", "status": "writing"}
        for doctype, name in documents.items():
            if doctype != "ERP Collection":
                fake.STATE.db.table(doctype)[name][own_book.DATES[doctype]] = "2026-10-24"
            view = {"source_doctype": doctype, "source_name": name, "book_key": "B1", "status": "success", "request_key": f"{name}@x"}
            for change, noted in (({}, [("CO-1", "B1", "2026-10-24")]), ({"status": "manual"}, []), ({"status": "queued"}, []),
                                  ({"request_key": stock_entry.VOID_REQUEST + name}, [] if doctype != "ERP Collection" else [("CO-1", "B1", "2026-10-24")])):
                with self.subTest(doctype=doctype, **change), mock.patch.object(self.push.target, "wrote") as wrote:
                    desktop._note_book({**view, **change})
                    self.assertEqual([tuple(str(item) for item in call.args) for call in wrote.call_args_list], noted)

    def test_a_document_waiting_for_the_chosen_book_is_written_into_it_alone(self):
        """D-213（主会话 12-28）：账套服务器夜里关着，LINE 进来的单停着等选过的那本；早上它回来了自动写进它。剩下的那本、从没选过的绝不自动写。"""
        self.company()
        self.documents(self.AFTER)
        self.push.queue("Purchase Document", "PUR-1")
        row = fake.STATE.db.table("Purchase Document")["PUR-1"]
        writers = {"writers": ["PC"], "label": "x", "path": "x"}
        left, chosen, made, prepared, picked = {"key": "LEFT", **writers}, {"key": "CHOSEN", **writers}, [], [], {}
        away = {"book": None, "reason": E.SEVERAL_BOOKS, "asks": "away", "options": [{"code": "LEFT", "name": "x"}], "subject": "year:2026-01-01"}

        def prepare(*_args, **_kw):
            prepared.append(picked["now"]["reason"])
            return {"hold": self.push.target.hold_of(picked["now"]), "needed": [{"kind": "account_set"}]} if picked["now"]["book"] is None \
                else {"payload": {"payload_version": 4}, "book": picked["now"]["book"]}

        with mock.patch.object(self.push, "document", lambda doctype, name: {"ref": "PUR-1@x", "number": "IV-1", "date": "2026-10-24"}), \
                mock.patch.object(self.push, "_company", lambda name: COMPANY), mock.patch.object(self.push.prepare, "prepare", prepare), \
                mock.patch.object(self.push.target, "pick", lambda *a, **k: picked["now"]), \
                mock.patch.object(self.push, "actor_of", lambda *a: "a@x"), mock.patch.object(self.push.jobs, "of_source", lambda *a: []), \
                mock.patch.object(self.push.jobs, "enqueue", lambda **kw: made.append(kw) or {"job": "J1"}):
            picked["now"] = away
            self.push.send("Purchase Document", "PUR-1")
            self.assertEqual((row["ledger_state"], row["ledger_reason"]), ("held", E.BOOK_AWAY))
            asked = row["ledger_needed"]
            for _minute in range(3):
                self.push.poll()
                self.push.rejudge_no_book()
            self.assertEqual((made, len(prepared), row["ledger_needed"]), ([], 1, asked))   # 还没回来：不动，题留着给人答
            picked["now"] = {"book": left, "reason": ""}            # 选择被人删了、只剩一本：不自己写，转成等人答
            self.push.poll()
            self.assertEqual((made, row["ledger_reason"], row["ledger_needed"]), ([], "choice_needed:account_set", asked))
            picked["now"] = {"book": chosen, "reason": "", "recalled": True}
            self.push.poll()
            self.assertEqual(made, [])                               # 等人答的（含从没选过的）不接
            row["ledger_reason"] = E.BOOK_AWAY
            self.push.rejudge_no_book()                              # 名单一报上来就写，不等下一分钟
        self.assertEqual((len(made), row["ledger_job"], row["ledger_book"]), (1, "J1", "CHOSEN"))

    def test_a_document_waiting_for_the_chosen_book_is_not_asked_about_in_line(self):
        """独立审查：存完马上又问账套、占着 LINE 会话，后面发来的票出不了卡。等着的不问；别的要人选的照旧接着问。"""
        from pearnly_erp_portal.express import pending, precheck
        rows = fake.STATE.db.table("Purchase Document")
        away = json.dumps([{"kind": "account_set"}])
        for reason, more, asked in ((E.BOOK_AWAY, {}, False), ("choice_needed:account_set", {}, True), ("choice_needed:mrerp", {"ledger_awaits_set": 1}, False),
                                    ("choice_needed:mrerp", {"ledger_awaits_set": 0}, True)):
            rows["PUR-W"] = {"name": "PUR-W", "company": "CO-1", "ledger_state": "held", "ledger_reason": reason, "ledger_needed": away, "ledger_job": None, **more}
            with self.subTest(reason=reason, more=more), mock.patch.object(precheck.push, "operator_owned", lambda *a: False):
                self.assertIs(precheck.held_for_choice("Purchase Document", "PUR-W"), asked)
        self.assertEqual(E.ledger_word("held", E.BOOK_AWAY), "Entering")
        self.assertEqual(pending.reason_code("held", E.BOOK_AWAY), "choice_needed")      # 待处理里照样能改选

    def test_two_preparations_of_one_document_never_queue_a_second_job_or_write_back_a_stale_stop(self):
        """11-16 管钱缺陷（验收首跑 PDS-2026-00798）：同一张单的两次准备交错——后台那次在答题前算出「停下、要问」、晚落库，
        把答题后那次写下的账套盖空、要问的项写回；按此刻件数现算请求号时还排出第二件（#2）、写两次账。现在：开头行锁读
        （for_update），写回前锁内重读账本栏、变了就放弃；锁里仍见没撤销的件就接回它、不再排；请求号按撤过的件编号。"""
        self.company()
        self.documents(self.AFTER)
        self.push.queue("Purchase Document", "PUR-1")
        row = fake.STATE.db.table("Purchase Document")["PUR-1"]
        locked, made, earlier = [], [], []
        real_get = frappe.db.get_value

        def get_value(doctype, name, fields="name", as_dict=False, for_update=False):
            if doctype == "Purchase Document" and for_update:
                locked.append(name)
            return real_get(doctype, name, fields, as_dict=as_dict, for_update=for_update)

        outcome = {"payload": {"payload_version": 4}, "book": {"key": "BK"}}
        prepared = lambda *a, **k: outcome
        with mock.patch.object(self.push, "document", lambda doctype, name: {"ref": "PUR-1@x", "number": "IV-1"}), \
                mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                mock.patch.object(frappe.db, "get_value", get_value), \
                mock.patch.object(self.push, "actor_of", lambda *a: "a@x"), \
                mock.patch.object(self.push.jobs, "of_source", lambda *a: list(earlier)), \
                mock.patch.object(self.push.jobs, "enqueue", lambda **kw: made.append(kw) or {"job": f"J{len(made)}"}), \
                mock.patch.object(self.push.prepare, "prepare", lambda *a, **k: prepared()):
            # 另一次准备已排了一件（锁里看得到它，单据上的 ledger_job 还没写上）：不再排，接回那一件
            earlier[:] = [{"job": "J0", "status": "queued", "request_key": "erp:purchase:PUR-1@x"}]
            self.assertEqual(self.push.send("Purchase Document", "PUR-1"), {"status": "already_queued"})
            self.assertEqual((made, row["ledger_job"]), ([], "J0"))
            self.assertIn("PUR-1", locked)  # 开头就是行锁读
            # 准备途中有人答了题、另一次准备已排件（账本栏变了）：放弃这次的结论，不写回、不排
            row.update(ledger_job=None, ledger_state="held", ledger_reason="choice_needed:vat_registered",
                       ledger_needed='[{"kind": "vat_registered"}]', ledger_book=None)
            earlier[:] = []
            def answered_meanwhile():
                row.update(ledger_job="J9", ledger_state="queued", ledger_reason="", ledger_needed=None, ledger_book="BK")
                return {"hold": "choice_needed:vat_registered", "needed": [{"kind": "vat_registered"}]}
            prepared = answered_meanwhile
            self.assertEqual(self.push.send("Purchase Document", "PUR-1")["status"], "already_queued")
            self.assertEqual((made, row["ledger_job"], row["ledger_book"], row["ledger_needed"]), ([], "J9", "BK", None))
            # 用户「再写一次」撤了旧件后再交：请求号按撤过的件编号 #2（不按此刻件数现算出又一件）
            row.update(ledger_job=None, ledger_state="queued", ledger_reason="", ledger_needed=None)
            earlier[:] = [{"job": "J9", "status": "cancelled", "request_key": "erp:purchase:PUR-1@x"}]
            prepared = lambda *a, **k: outcome
            self.assertEqual(self.push.send("Purchase Document", "PUR-1"), {"status": "sent"})
            self.assertEqual([kw["request_key"] for kw in made], ["erp:purchase:PUR-1@x#2"])

    def detach_fixture(self):
        db = fake.STATE.db
        rows = {"SE-Q": ("queued", "J1"), "SE-H": ("held", None), "SE-M": ("held", "J2"), "SE-L": ("queued", "J3"),
                "SE-W": ("written", "J4")}
        for name, (state, job) in rows.items():
            db.table("ERP Stock Entry")[name] = {"name": name, "status": "submitted", "warehouse": "W1",
                                                 "creation": self.AFTER, "ledger_state": state, "ledger_job": job,
                                                 "ledger_reason": "x", "ledger_docnum": "OU-1" if state == "written" else ""}
        db.table("ERP Stock Entry")["SE-OTHER"] = {"name": "SE-OTHER", "status": "submitted", "warehouse": "W9",
                                                   "creation": self.AFTER, "ledger_state": "queued", "ledger_job": None}
        db.table("Purchase Document")["PUR-H"] = {"name": "PUR-H", "status": "submitted", "company": "CO-1",
                                                  "creation": self.AFTER, "ledger_state": "held", "ledger_job": None}
        return {"J1": "queued", "J2": "manual", "J3": "leased", "J4": "done"}

    def test_disconnecting_withdraws_what_is_not_written_and_marks_it_detached(self):
        """④b / 断开优先：断开时这家公司排队中、停下的单撤掉还没被电脑领走的写账件，单据照实标「已断开」（不清空、页面看得见）；
        电脑正在写的撤不了，结果回来：写成了记写入，没写成标已断开。已写进去的、别家公司的不动。"""
        self.company()
        statuses = self.detach_fixture()
        # 原来写进 MR.ERP 的（结果不明、等账号）：确定没写进去的标 MR.ERP 自己的已断开；结果不明、正在导入的不动
        mrerp = {"PUR-MU": "mrerp.result_unknown: ERR_TECHNICAL", "PUR-MI": "mrerp.importing", "PUR-MQ": "mrerp.account_busy", "PUR-ML": "mrerp.login_missing"}
        for name, reason in mrerp.items():
            fake.STATE.db.table("Purchase Document")[name] = {
                "name": name, "status": "submitted", "company": "CO-1", "creation": self.AFTER, "ledger_target": "mrerp",
                "ledger_state": "held" if name in ("PUR-MU", "PUR-ML") else "queued", "ledger_job": None, "ledger_reason": reason}
        cancelled, stopping = [], []
        with mock.patch.object(self.push.jobs, "find_by_name", lambda name: {"job": name, "status": statuses[name]}), \
                mock.patch.object(self.push.jobs, "drop", lambda name, reason: cancelled.append((name, reason)) or {"status": "cancelled"}), \
                mock.patch.object(self.push.jobs, "request_cancel", lambda name, reason: stopping.append((name, reason))):
            self.company(enabled=0, linked_at=None)
            self.assertEqual(self.push.detach("CO-1"), 6)
        purchases = fake.STATE.db.table("Purchase Document")
        gone = (E.DETACHED, "mrerp.disconnected")
        self.assertEqual({name: (purchases[name]["ledger_state"], purchases[name]["ledger_reason"]) for name in mrerp},
                         {"PUR-MU": ("held", mrerp["PUR-MU"]), "PUR-MI": ("queued", mrerp["PUR-MI"]), "PUR-MQ": gone, "PUR-ML": gone})
        self.assertEqual(stopping, [("J3", "disconnected")])  # 正在写的记「要撤」：这一轮没写进去就不再派
        self.assertEqual(sorted(cancelled), [("J1", "disconnected"), ("J2", "disconnected")])
        table = fake.STATE.db.table("ERP Stock Entry")
        state = lambda doctype, name: (fake.STATE.db.table(doctype)[name]["ledger_state"],  # noqa: E731
                                       fake.STATE.db.table(doctype)[name].get("ledger_reason"))
        for name in ("SE-Q", "SE-H", "SE-M"):
            self.assertEqual(state("ERP Stock Entry", name), (E.DETACHED, E.DISCONNECTED), name)
        self.assertEqual(state("Purchase Document", "PUR-H"), (E.DETACHED, E.DISCONNECTED))
        self.assertEqual(table["SE-L"]["ledger_state"], "queued")  # 电脑正在写：等结果
        self.assertEqual(table["SE-W"]["ledger_state"], "written")
        self.assertEqual(table["SE-OTHER"]["ledger_state"], "queued")
        with mock.patch.object(self.push, "link_party", lambda *a: None), \
                mock.patch.object(self.push, "link_products", lambda *a: None):
            self.push.job_changed({"source_doctype": "ERP Stock Entry", "source_name": "SE-L", "status": "manual",
                                   "job": "J3", "request_key": "erp:stock:SE-L@x", "reason": "[PERIOD_LOCKED] x"})
        self.assertEqual(state("ERP Stock Entry", "SE-L"), (E.DETACHED, E.DISCONNECTED))
        table["SE-L"]["ledger_state"] = "queued"
        with mock.patch.object(self.push, "link_party", lambda *a: None), \
                mock.patch.object(self.push, "link_products", lambda *a: None):
            self.push.job_changed({"source_doctype": "ERP Stock Entry", "source_name": "SE-L", "status": "success",
                                   "job": "J3", "request_key": "erp:stock:SE-L@x", "docnum": "OU-9"})
        self.assertEqual((table["SE-L"]["ledger_state"], table["SE-L"]["ledger_docnum"]), ("written", "OU-9"))

    def test_disconnecting_leaves_what_may_already_be_in_express_as_result_unknown(self):
        """12-23：断开时有一件结果不明（可能已写进去）：不撤，单据停在「结果不明」，不标已断开；迟到的回执说写成了照记单号，说没写进去
        （件被撤掉）才标已断开。"""
        self.company()
        statuses = self.detach_fixture()
        lost = {"source_doctype": "ERP Stock Entry", "source_name": "SE-Q", "status": "manual", "job": "J1",
                "request_key": "erp:stock:SE-Q@x", "reason": self.push.jobs.LOST}

        def drop(name, reason):
            if name != "J1":
                return {"status": "cancelled"}
            self.push.job_changed(lost)  # 共用通道在同一事务里交来
            return lost

        row = fake.STATE.db.table("ERP Stock Entry")["SE-Q"]
        with mock.patch.object(self.push.jobs, "find_by_name", lambda name: {"job": name, "status": statuses[name]}), \
                mock.patch.object(self.push.jobs, "drop", drop), \
                mock.patch.object(self.push.jobs, "request_cancel", lambda name, reason: None), \
                mock.patch.object(self.push, "link_party", lambda *a: None), \
                mock.patch.object(self.push, "link_products", lambda *a: None):
            self.company(enabled=0, linked_at=None)
            self.assertEqual(self.push.detach("CO-1"), 3)
            self.assertEqual((row["ledger_state"], row["ledger_reason"], row["ledger_job"]), ("held", self.push.jobs.LOST, "J1"))
            self.push.job_changed({**lost, "status": "cancelled", "reason": "disconnected"})
            self.assertEqual((row["ledger_state"], row["ledger_reason"]), (E.DETACHED, E.DISCONNECTED))
            row.update(ledger_state="held", ledger_reason=self.push.jobs.LOST)
            self.push.job_changed({**lost, "status": "success", "reason": "", "docnum": "OU-7"})
            self.assertEqual((row["ledger_state"], row["ledger_docnum"]), ("written", "OU-7"))

    def test_after_disconnecting_send_poll_answer_retry_and_mark_handled_write_nothing(self):
        """断开后 send / poll / answer / retry / mark_handled 都复核勾选：不再准备、不再交进写账队列（原来照写，评估 4.a 反证 4）。"""
        self.company(enabled=0, linked_at=None)
        table = fake.STATE.db.table("Purchase Document")
        table["PUR-1"] = {"name": "PUR-1", "status": "submitted", "company": "CO-1", "creation": self.AFTER,
                          "ledger_state": "queued", "ledger_job": None, "ledger_reason": ""}
        with mock.patch.object(self.push.prepare, "prepare", side_effect=AssertionError("must not prepare")), \
                mock.patch.object(self.push.jobs, "enqueue", side_effect=AssertionError("must not queue")):
            self.push.poll()
        self.assertEqual((table["PUR-1"]["ledger_state"], table["PUR-1"]["ledger_reason"]), (E.DETACHED, E.DISCONNECTED))
        utils = sys.modules["frappe.utils"]
        for name, value in (("now", lambda: "2026-10-24 00:00:00"), ("flt", lambda v, *a: float(v or 0)),
                            ("cint", lambda v: int(v or 0)), ("getdate", lambda v=None: v), ("add_days", lambda d, n: d)):
            setattr(utils, name, getattr(utils, name, value))
        from pearnly_erp_portal.express import api
        row = types.SimpleNamespace(name="PDS-1", company="CO-1", ledger_state="held", ledger_job=None,
                                    ledger_void_state=None, ledger_book=None, ledger_docnum="", ledger_reason="x",
                                    ledger_needed=None, get=lambda key: None)
        with mock.patch.object(api, "_document", lambda doctype, name, write=False: row), \
                mock.patch.object(api.push, "send", side_effect=AssertionError("must not send")):
            for call in (lambda: api.answer("ERP POS Day Summary", "PDS-1", "[]"),
                         lambda: api.retry("ERP POS Day Summary", "PDS-1"),
                         lambda: api.mark_handled("ERP POS Day Summary", "PDS-1", reason="x")):
                with self.assertRaises(frappe.PermissionError):
                    call()
            view = api._view("ERP POS Day Summary", row)
        self.assertEqual((view["state"], view["can_answer"], view["can_retry"], view["can_mark_handled"]),
                         ("held", False, False, False))

    def test_a_written_entry_voided_after_disconnecting_still_voids_in_express(self):
        """④d：已写进 Express 的出入库单断开后在 ERP 作废，照样排 Express 作废原单（那张单确实在 Express 里）。"""
        self.company(enabled=0, linked_at=None)
        fake.STATE.db.table("ERP Stock Entry")["SE-1"] = {"name": "SE-1", "creation": "2026-10-25 10:00:00", "owner": "a@x",
                                                          "warehouse": "W1", "ledger_state": "written",
                                                          "ledger_docnum": "OU691025-001", "ledger_void_job": None}
        made = []
        with mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                mock.patch.object(self.push.stock_entry, "void_payload",
                                  lambda name, company: {"payload": {"payload_version": 8}, "book": {"key": "BK"}}), \
                mock.patch.object(self.push.jobs, "enqueue", lambda **kw: made.append(kw) or {"job": "J9"}):
            self.push.void("ERP Stock Entry", "SE-1")
        self.assertEqual((len(made), fake.STATE.db.table("ERP Stock Entry")["SE-1"]["ledger_void_state"]), (1, "queued"))

    def test_the_form_cannot_toggle_the_link_and_disconnect_clears_the_link_time(self):
        """公司接入重做第 2 批（11-14）：「接 Express」不再由表单勾，来源决定是否互通——新建 / 改公司交来的 express_enabled 一律不收；
        断开只走「断开」（清接上时刻、撤单），之后重新接上只走「从连接添加」（`cc_service.create`），落库那一刻重记接上时刻。"""
        from pearnly_erp_portal.masters import company as companies
        table = fake.STATE.db.table("ERP Company")
        self.company()
        table["CO-1"].update(company_name="CO", tax_id=OWN, branch="00012", vat_registered="yes", express_enabled=1,
                             express_linked_at=self.LINKED)
        detached, synced = [], []
        masters = sys.modules["pearnly_erp_portal.express.masters"]
        with mock.patch.object(companies.guard, "require", lambda *a: None), \
                mock.patch.object(companies, "document_company", lambda name: name), \
                mock.patch.object(self.push, "detach", lambda name: detached.append(name)), \
                mock.patch.object(self.push, "connected", lambda name: True), \
                mock.patch.object(masters, "queue", synced.append), \
                mock.patch.dict(sys.modules, {"pearnly_erp_portal.express.push": self.push}):
            with self.assertRaises(frappe.PermissionError):
                companies.update_company("CO-1", express_enabled=0)  # 表单交来要改它的：明确拒绝
            companies.update_company("CO-1", express_enabled=1)  # 与现状相同（旧页面整份交回）：照旧忽略
            self.assertEqual((table["CO-1"]["express_enabled"], table["CO-1"]["express_linked_at"], detached, synced),
                             (1, self.LINKED, [], []))
            companies.disconnect_express("CO-1")
            self.assertEqual((table["CO-1"]["express_enabled"], table["CO-1"]["express_linked_at"], detached),
                             (0, None, ["CO-1"]))
            with self.assertRaises(frappe.PermissionError):
                companies.update_company("CO-1", express_enabled=1)  # 断开后也不能靠表单接回
            self.assertEqual((table["CO-1"]["express_enabled"], synced), (0, []))

    OTHER = "0105536080112"

    def identity_fixture(self, **row):
        """两家公司的账套都报上来了；CO-1 从自己那家同步过主档。回 (自己那本, 另一家那本) 的键。"""
        from pearnly_erp_portal.express import locks, target
        from pearnly_erp_portal.masters import company as companies
        self.company()
        mine = {**book(), "label": "T9"}
        theirs = {**book(path=r"C:\PearnlyExpress\70EXP\OTHER", uid="vsn:1/9"), "company": "อีกบริษัท", "name": "OTHER", "tax_id": self.OTHER,
                  "branch": "00000"}
        keys = self.computer([mine, theirs])
        label = books.find(keys[0])["label"]
        table = fake.STATE.db.table("ERP Company")
        table["CO-1"].update({"company_name": mine["company"], "tax_id": OWN, "branch": "00012", "vat_registered": "yes",
                              "express_enabled": 1, "express_linked_at": self.LINKED, "express_book": label, **row})

        class Controller:
            @staticmethod
            def validate(doc):
                before = fake.Doc("ERP Company", dict(table["CO-1"]), new=False)
                object.__setattr__(doc, "get_doc_before_save", lambda: before)
                doc.flags.express_sync = None
                locks.guard(doc)

        for patcher in (mock.patch.dict(fake.STATE.controllers, {"ERP Company": Controller}),
                        mock.patch.object(companies.guard, "require", lambda *a: None),
                        mock.patch.object(companies, "_rd_vat", lambda tax: "yes"),
                        mock.patch.object(companies, "document_company", lambda name: name)):
            patcher.start()
            self.addCleanup(patcher.stop)
        return companies, locks, target, table, keys

    def test_a_synced_company_cannot_be_moved_to_another_companys_books_by_its_tax_id(self):
        """D-152：账套按税号 + 分店认，改这两格会认到另一家的账套（主档被改写、没写的单写进别家的账）：同步过的公司（断开的也算）拒绝。"""
        for state in ({}, {"express_enabled": 0, "express_linked_at": None}):
            companies, locks, target, table, (mine, _theirs) = self.identity_fixture(**state)
            for change in ({"tax_id": self.OTHER, "branch": ""}, {"tax_id": self.OTHER, "branch": "00000"}, {"branch": "00000"}, {"branch": ""}, {"tax_id": ""}):
                with self.subTest(state=state, change=change), self.assertRaises(frappe.ValidationError):
                    companies.update_company("CO-1", **change)
            self.assertEqual([item["key"] for item in target.books_of(table["CO-1"])], [mine])
            self.assertTrue(locks.identity_locked(table["CO-1"]))
            companies.update_company("CO-1", branch="12", short_name="N")  # 同一个分店换个写法、改别的格照常
            self.assertEqual((table["CO-1"]["branch"], table["CO-1"]["short_name"]), ("12", "N"))

    def test_the_tax_id_follows_when_express_itself_changed_it(self):
        """账套自己更正了税号 / 分店：同一本现在登记在新的税号下，公司跟着改放行；分店没填的补上也放行。"""
        companies, locks, target, table, (mine, _theirs) = self.identity_fixture()
        self.computer([{**book(), "label": "T9", "tax_id": self.OTHER, "branch": "00000"}])
        self.assertFalse(locks.identity_locked(table["CO-1"]))
        companies.update_company("CO-1", tax_id=self.OTHER, branch="00000")
        self.assertEqual([item["key"] for item in target.books_of(table["CO-1"])], [mine])
        companies, locks, target, table, (mine, _theirs) = self.identity_fixture(branch="")
        companies.update_company("CO-1", branch="00012")
        self.assertEqual([item["key"] for item in target.books_of(table["CO-1"])], [mine])

    def test_a_company_that_left_express_can_change_its_tax_id_once_the_books_are_gone(self):
        for enabled, free in ((0, True), (1, False)):
            companies, locks, _target, table, _keys = self.identity_fixture(express_enabled=enabled, express_linked_at=self.LINKED if enabled else None)
            self.computer([])
            with self.subTest(enabled=enabled):
                if free:
                    companies.update_company("CO-1", tax_id=self.OTHER, branch="00000")
                    self.assertEqual(table["CO-1"]["tax_id"], self.OTHER)
                else:
                    with self.assertRaises(frappe.ValidationError):
                        companies.update_company("CO-1", tax_id=self.OTHER, branch="00000")

    def test_the_tax_id_stays_free_without_express_books_behind_it(self):
        """没同步过的、账本是 MR.ERP 的（按公司标识认账套，不按税号）：照旧能改。"""
        for state in ({"express_book": ""}, {"express_enabled": 0, "express_linked_at": None, "mrerp_connection": "MC-1"}):
            with self.subTest(state=state):
                companies, locks, _target, table, _keys = self.identity_fixture(**state)
                self.assertFalse(locks.identity_locked(table["CO-1"]))
                companies.update_company("CO-1", tax_id=self.OTHER, branch="00000")
                self.assertEqual(table["CO-1"]["tax_id"], self.OTHER)

    def test_the_company_page_names_local_or_cloud_express_by_the_books(self):
        """公司页那一节分「本地 Express / 云端 Express」（12-16）：这家公司的账套全由云端那份报来才是云端，否则本地。"""
        table = fake.STATE.db.table("ERP Company")
        self.company()
        table["CO-1"].update(tax_id=OWN, branch="00012")
        for found, expected in (([], "local"), ([{"source": "cloud"}], "cloud"),
                                ([{"source": "cloud"}, {"source": "local"}], "local")):
            with self.subTest(found=found), mock.patch.object(self.push.books, "for_company", lambda *a, **k: found):
                self.assertEqual(self.push.source("CO-1"), expected)
        self.assertEqual(self.push.source("CO-X"), "local")
        page = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/company.js").read_text(encoding="utf-8")
        self.assertIn('data.express_source === "cloud" ? "company.connect.expressCloud" : "company.connect.expressLocal"', page)

    def test_the_cashier_day_takes_only_receipts_sold_after_the_link(self):
        """收银日汇总 / 退货单只收接上时刻之后卖 / 退的小票（原来按第一次同步那天整天算，断开后重新接上会把断开期间的补写进去，
        评估 4.a 反证 1）；每晚只轮到勾着、有接上时刻的公司（不看此刻 CC 桌面版报没报账套）。"""
        from pearnly_erp_portal.express import pos_day
        for scope in (pos_day._RECEIPTS, pos_day._REFUNDS):
            self.assertIn("c.express_enabled = 1 AND c.express_linked_at IS NOT NULL AND s.sold_at >= c.express_linked_at",
                          scope)
            self.assertNotIn("express_pos_from", scope)
        self.company()
        fake.STATE.db.table("ERP Company")["CO-1"]["is_active"] = 1
        fake.STATE.db.table("ERP Company")["CO-2"] = {"name": "CO-2", "is_active": 1, "express_enabled": 1}
        fake.STATE.db.table("ERP Company")["CO-3"] = {"name": "CO-3", "is_active": 1, "express_enabled": 0,
                                                      "express_linked_at": self.LINKED}
        self.assertEqual([row.name for row in pos_day.linked_companies()], ["CO-1"])

    def test_printing_follows_the_document_not_the_company_at_print_time(self):
        """销售单标题按单据自己的 Express 状态（排上 / 写成 → 送货单），不按打印时公司接没接；已断开、从没排上的打非税收据。"""
        self.assertEqual([E.in_express(state) for state in (None, "", "queued", "held", "written", "detached")],
                         [False, False, True, True, True, False])
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/printing/context.py").read_text(encoding="utf-8")
        self.assertIn('express_contracts.in_express(doc.get("ledger_state"))', source)
        self.assertNotIn("push.linked(doc.company)", source)


def ledger_columns():
    """单据上账本栏的实际列名：改列后是通用的 ``ledger_*``（评估 2026-11-02 §12 第 6 条），改列前是 ``express_*``（DocType 里
    还有旧列就是改列前）。下面「链接状态四条规则」那组用例在改列前后同一份用例跑，结论比对同一张表。"""
    meta = json.loads((ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/pearnly_erp_portal/doctype/purchase_document/"
                       "purchase_document.json").read_text(encoding="utf-8"))
    prefix = "express_" if any(field["fieldname"] == "express_state" for field in meta["fields"]) else "ledger_"
    return {key: prefix + key for key in ("state", "docnum", "reason", "job", "book", "needed", "void_state",
                                          "void_reason", "void_job")}


# 改列前（main 9be471c5，express_*）跑出的结论；改列后同一组输入必须得到同一张表（链接状态四条规则语义不变）
LINK_RULES_GOLDEN = {'amended|PUR-A2': None,
 'amended|PUR-N1': 'queued',
 'detached|poll': ['detached', 'express.disconnected'],
 'detach|PUR-H': ['detached', 'express.disconnected', None],
 'detach|SE-H': ['detached', 'express.disconnected', None],
 'detach|SE-L': ['queued', 'x', None],
 'detach|SE-M': ['detached', 'express.disconnected', None],
 'detach|SE-OTHER': ['queued', None, None],
 'detach|SE-Q': ['detached', 'express.disconnected', None],
 'detach|SE-W': ['written', 'x', None],
 'detach|cancelled': [['J1', 'disconnected'], ['J2', 'disconnected']],
 'detach|count': 4,
 'detach|leased_manual': ['detached', 'express.disconnected', 'J3'],
 'detach|leased_success': ['written', 'OU-9', ''],
 'no_book|poll': ['queued', 'express.cc_desktop_not_connected', 'J1', 'BK'],
 'no_book|send': ['held', 'express.account_set_missing', None],
 'queue|0|False|after|ERP POS Day Summary': None,
 'queue|0|False|after|ERP Sales Document': None,
 'queue|0|False|after|ERP Stock Count': None,
 'queue|0|False|after|ERP Stock Entry': None,
 'queue|0|False|after|Purchase Document': None,
 'queue|0|False|before|ERP POS Day Summary': None,
 'queue|0|False|before|ERP Sales Document': None,
 'queue|0|False|before|ERP Stock Count': None,
 'queue|0|False|before|ERP Stock Entry': None,
 'queue|0|False|before|Purchase Document': None,
 'queue|0|True|after|ERP POS Day Summary': None,
 'queue|0|True|after|ERP Sales Document': None,
 'queue|0|True|after|ERP Stock Count': None,
 'queue|0|True|after|ERP Stock Entry': None,
 'queue|0|True|after|Purchase Document': None,
 'queue|0|True|before|ERP POS Day Summary': None,
 'queue|0|True|before|ERP Sales Document': None,
 'queue|0|True|before|ERP Stock Count': None,
 'queue|0|True|before|ERP Stock Entry': None,
 'queue|0|True|before|Purchase Document': None,
 'queue|1|False|after|ERP POS Day Summary': None,
 'queue|1|False|after|ERP Sales Document': None,
 'queue|1|False|after|ERP Stock Count': None,
 'queue|1|False|after|ERP Stock Entry': None,
 'queue|1|False|after|Purchase Document': None,
 'queue|1|False|before|ERP POS Day Summary': None,
 'queue|1|False|before|ERP Sales Document': None,
 'queue|1|False|before|ERP Stock Count': None,
 'queue|1|False|before|ERP Stock Entry': None,
 'queue|1|False|before|Purchase Document': None,
 'queue|1|True|after|ERP POS Day Summary': 'queued',
 'queue|1|True|after|ERP Sales Document': 'queued',
 'queue|1|True|after|ERP Stock Count': 'queued',
 'queue|1|True|after|ERP Stock Entry': 'queued',
 'queue|1|True|after|Purchase Document': 'queued',
 'queue|1|True|before|ERP POS Day Summary': None,
 'queue|1|True|before|ERP Sales Document': None,
 'queue|1|True|before|ERP Stock Count': None,
 'queue|1|True|before|ERP Stock Entry': None,
 'queue|1|True|before|Purchase Document': None,
 'void|held': [0, None, None, None],
 'void|queued': [0, None, None, None],
 'void|written': [1, 'written', 'queued', 'J9']}


class StaleJobReceipt(PushModule):
    """④（主会话 11-28）：写账回执只认单据上现在那件（``ledger_job``）。被换掉的旧件写成的回执晚到：不盖现在那件，Express 单号
    留在单据上、转人工（结果不明 + 原因码，同 MR.ERP 记结论遇到意外状态那种）；现在那件写成了、而单据已不在等它的结果，同样转人工。
    转人工之后再交 / 巡检 / 领单都不再写第二张；两张单号都在写账件表里各件自己的那一行，单据上的 ``ledger_job`` 指着记下单号的那件。"""

    JOB = "Pearnly CC Job"
    LINKED = LinkStates.LINKED

    def setUp(self):
        super().setUp()
        LinkStates.link_fixture(self)
        self.errors = []
        for target, name, value in ((frappe, "log_error", lambda **kw: self.errors.append(kw)),
                                    (self.push, "link_party", lambda *a: None), (self.push, "link_products", lambda *a: None),
                                    (self.push, "_follow_up", lambda *a: None)):
            patcher = mock.patch.object(target, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        # 共用通道的回执 / 领单兜底接回 ERP（同 hooks ``pearnly_cc_desktop``）：撤件、领单时都走真的 `jobs`
        # 时间线评论（原生 ``add_comment``，同「已在 Express 手工处理」）与它的四语词条：按术语表的英文那一列取
        glossary = (pathlib.Path(__file__).resolve().parents[1]
                    / "apps/pearnly_erp_portal/pearnly_erp_portal/i18n/messages.tsv").read_text(encoding="utf-8")
        english = {line.split("\t")[4]: line.split("\t")[0] for line in glossary.splitlines()[1:]
                   if line.count("\t") >= 4 and line.split("\t")[4]}
        self.comments = []
        real_get_doc = frappe.get_doc

        def get_doc(doctype, name=None, **kw):
            if doctype == "Purchase Document":
                return types.SimpleNamespace(add_comment=lambda kind, text: self.comments.append((kind, text)))
            return real_get_doc(doctype, name, **kw)
        for target, name, value in ((frappe, "get_doc", get_doc), (self.push, "_", lambda key: english.get(key, key))):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        fake.STATE.hooks["pearnly_cc_desktop"] = {"job_changed": "erp.job_changed", "still_wanted": "erp.still_wanted"}
        fake.STATE.attrs.update({"erp.job_changed": self.push.job_changed, "erp.still_wanted": self.push.still_wanted})
        fake.STATE.db.table("Purchase Document")["PUR-1"] = {
            "name": "PUR-1", "status": "submitted", "company": "CO-1", "owner": "a@x", "creation": LinkStates.AFTER,
            "ledger_state": "queued", "ledger_job": "J2", "ledger_docnum": "", "ledger_reason": "", "ledger_book": "BK",
            "ledger_needed": None}
        # 旧件 J1 早先被领走（之后被换掉，单据记上了 J2）；现在那件 J2 排着
        self.job("J1", "leased", "erp:purchase:PUR-1@x", creation="2026-10-24 09:00:00")
        self.job("J2", "queued", "erp:purchase:PUR-1@x#2", creation="2026-10-24 09:30:00")

    def job(self, name, status, key, creation, **extra):
        fake.STATE.db.table(self.JOB)[name] = {
            "name": name, "request_key": key, "source_doctype": "Purchase Document", "source_name": "PUR-1",
            "actor": "a@x", "book_key": "BK", "payload": "{}", "payload_version": 4, "status": status, "attempt": 0,
            "fence": 1, "docnum": "", "reason": "", "creation": creation, **extra}

    def landed(self, name, docnum):
        """电脑回报这件写成了（`jobs.acknowledge` 记成功后交回产品的那一份）。"""
        fake.STATE.db.table(self.JOB)[name].update(status="success", docnum=docnum, lease_device=None)
        self.push.job_changed(self.push.jobs.find_by_name(name))

    @property
    def row(self):
        return fake.STATE.db.table("Purchase Document")["PUR-1"]

    def assert_no_second_write(self):
        """转人工之后：再交（网页再写一次 / CC 推送 / 代录都经 `send`）、巡检都不再排件；领单前兜底不交排着的那件。"""
        before = sorted(fake.STATE.db.table(self.JOB))
        with mock.patch.object(self.push.prepare, "prepare", side_effect=AssertionError("must not prepare")), \
                mock.patch.object(self.push.jobs, "enqueue", side_effect=AssertionError("must not queue")):
            self.assertEqual(self.push.send("Purchase Document", "PUR-1")["status"], "already_queued")
            self.push.poll()
        self.assertEqual(sorted(fake.STATE.db.table(self.JOB)), before)
        self.assertFalse(self.push.release_operator("Purchase Document", "PUR-1"))
        # 网页「再写一次」、选一次都不收（单据记着写成的那件，不是转人工的件）；页面不给这两个按钮；写账前判定说已在写账件里
        utils = sys.modules["frappe.utils"]
        for name, value in (("now", lambda: "2026-10-24 00:00:00"), ("flt", lambda v, *a: float(v or 0)),
                            ("cint", lambda v: int(v or 0)), ("getdate", lambda v=None: v), ("add_days", lambda d, n: d)):
            setattr(utils, name, getattr(utils, name, value))
        from pearnly_erp_portal.express import api, precheck
        row = types.SimpleNamespace(**{"ledger_void_state": None, "ledger_target": None, **self.row}, get=self.row.get)
        with mock.patch.object(api, "_document", lambda doctype, name, write=False: row), \
                mock.patch.object(api.push, "send", side_effect=AssertionError("must not send")), \
                mock.patch.object(api.jobs, "cancel", side_effect=AssertionError("must not cancel")), \
                mock.patch.object(api.jobs, "retry", side_effect=AssertionError("must not retry")):
            for call in (lambda: api.retry("Purchase Document", "PUR-1"),
                         lambda: api.answer("Purchase Document", "PUR-1", '[{"kind": "party", "subject": "x", "value": "B004"}]')):
                self.assertTrue(call()["late"])  # 什么都没做，回此刻的样子（D-186）
            view = api._view("Purchase Document", row)
        self.assertEqual((view["state"], view["docnum"], view["can_answer"], view["can_retry"]),
                         (E.HELD, self.row["ledger_docnum"], False, False))
        self.assertEqual(precheck.document_view("P:PUR-1", "Purchase Document", "PUR-1", found={})["state"],
                         precheck.card.NOT_WRITABLE)  # 已写进：不再判、不再写，也不进「核对已入账 / 没入账」那一档
        for name, row in fake.STATE.db.table(self.JOB).items():
            if row["status"] == "queued":
                self.assertFalse(self.push.still_wanted(self.push.jobs.find_by_name(name)), name)
        self.assertEqual((self.row["ledger_state"], self.row["ledger_reason"]), (E.HELD, E.MOVED_DURING_WRITE))

    def test_a_late_write_of_a_replaced_job_holds_the_document_and_keeps_both_numbers(self):
        self.landed("J1", "HP-OLD")
        # 现在那件（J2）的状态不被盖成「已写入」；旧件写进 Express 的单号留在单据上、转人工（结果不明的码，页面只写状态）
        self.assertEqual((self.row["ledger_state"], self.row["ledger_reason"], self.row["ledger_docnum"], self.row["ledger_job"]),
                         (E.HELD, E.MOVED_DURING_WRITE, "HP-OLD", "J1"))
        self.assertTrue(E.MOVED_DURING_WRITE.startswith(self.push.jobs.LOST))
        self.assertEqual(fake.STATE.db.table(self.JOB)["J2"]["status"], "queued")  # 回执本身不动现在那件
        self.assertEqual(len(self.errors), 1)
        self.assertIn("HP-OLD", self.errors[0]["message"])
        # 时间线记一条：旧件写进 Express 的单号（现在那件还没写）
        self.assertEqual(self.comments, [("Comment", "Written to Express by an earlier entry: HP-OLD")])
        self.assert_no_second_write()
        # 电脑来领 J2：领单前兜底撤掉它（单据记的不是它），回执回到单据不改转人工的结论
        self.assertFalse(self.push.still_wanted(self.push.jobs.find_by_name("J2")))
        self.push.jobs.cancel("J2", self.push.jobs.VOIDED)  # 同 `jobs._claim` 里兜底说不要了的那一支
        self.assertEqual(fake.STATE.db.table(self.JOB)["J2"]["status"], "cancelled")
        self.assertEqual((self.row["ledger_state"], self.row["ledger_docnum"], self.row["ledger_job"]), (E.HELD, "HP-OLD", "J1"))
        self.assert_no_second_write()

    def test_when_the_current_job_also_lands_both_numbers_stay_apart(self):
        fake.STATE.db.table(self.JOB)["J2"].update(status="leased", lease_device="PC-1")  # 现在那件已被领走：撤不了
        self.landed("J1", "HP-OLD")
        self.landed("J2", "HP-NEW")
        jobs_of = {job["job"]: job["docnum"] for job in self.push.jobs.of_source("Purchase Document", "PUR-1")}
        self.assertEqual(jobs_of, {"J1": "HP-OLD", "J2": "HP-NEW"})  # 写账件表里各件记着自己的单号
        # 单据：仍转人工，记最后写成的那件与它的单号；旧件那张在 J1 那一行（与错误日志）
        self.assertEqual((self.row["ledger_state"], self.row["ledger_reason"], self.row["ledger_job"], self.row["ledger_docnum"]),
                         (E.HELD, E.MOVED_DURING_WRITE, "J2", "HP-NEW"))
        self.assertEqual(len(self.errors), 2)
        self.assertEqual(self.comments, [("Comment", "Written to Express by an earlier entry: HP-OLD"),
                                         ("Comment", "Written to Express twice: earlier HP-OLD, current HP-NEW")])
        self.assertIn("HP-OLD", self.errors[1]["message"])
        self.assertIn("HP-NEW", self.errors[1]["message"])
        self.assert_no_second_write()

    def test_other_news_of_a_replaced_job_does_not_overwrite_the_current_one(self):
        # 旧件租约到期收回（排队、结果不明）、转人工、被撤：都不是现在那件，单据照旧记着 J2
        for status, reason in (("queued", self.push.jobs.LOST), ("manual", self.push.jobs.LOST), ("cancelled", "replaced")):
            fake.STATE.db.table(self.JOB)["J1"].update(status=status, reason=reason)
            self.push.job_changed(self.push.jobs.find_by_name("J1"))
            self.assertEqual((self.row["ledger_state"], self.row["ledger_job"], self.row["ledger_reason"]), ("queued", "J2", ""),
                             status)
        fake.STATE.db.table(self.JOB)["J1"].update(status="queued", reason=self.push.jobs.LOST)
        self.assertFalse(self.push.still_wanted(self.push.jobs.find_by_name("J1")))  # 旧件不再交给电脑
        self.assertTrue(self.push.still_wanted(self.push.jobs.find_by_name("J2")))   # 现在那件照写
        self.assertEqual(self.errors, [])

    def test_the_current_job_landing_after_the_document_moved_on_is_held(self):
        cases = [("failed", "replaced", ""), ("detached", E.DISCONNECTED, ""), ("handled", "", ""), (None, "", ""),
                 ("written", "", "HP-OTHER")]
        for state, reason, docnum in cases:
            self.errors.clear()
            self.row.update(ledger_state=state, ledger_reason=reason, ledger_docnum=docnum, ledger_job="J2")
            fake.STATE.db.table(self.JOB)["J2"].update(status="leased", docnum="")
            self.landed("J2", "HP-NEW")
            self.assertEqual((self.row["ledger_state"], self.row["ledger_reason"], self.row["ledger_docnum"], self.row["ledger_job"]),
                             (E.HELD, E.MOVED_DURING_WRITE, "HP-NEW", "J2"), state)
            self.assertEqual(len(self.errors), 1, state)
            self.assertEqual(self.comments[-1], ("Comment", "Written to Express twice: earlier HP-OTHER, current HP-NEW"
                                                 if docnum else "Written to Express after the document changed: HP-NEW"), state)
            self.assert_no_second_write()

    def test_the_current_job_landing_while_awaited_is_recorded_as_before(self):
        # 排队中 / 写入中、这件自己转人工（结果不明、代录半截）之后补报写成了：照实记已写入（不转人工）
        for state, reason in (("queued", ""), ("queued", "express.waiting_computer:PC-1"), ("held", self.push.jobs.LOST),
                              ("held", "[OPERATOR_HELD] x")):
            self.row.update(ledger_state=state, ledger_reason=reason, ledger_docnum="", ledger_job="J2")
            fake.STATE.db.table(self.JOB)["J2"].update(status="leased", docnum="")
            self.landed("J2", "HP-NEW")
            self.assertEqual((self.row["ledger_state"], self.row["ledger_reason"], self.row["ledger_docnum"], self.row["ledger_job"]),
                             (E.WRITTEN, "", "HP-NEW", "J2"), (state, reason))
        self.assertEqual(self.errors, [])
        # 刚交进队列那一次（单据还没记上件）照旧算现在那件
        self.row.update(ledger_state="queued", ledger_job=None)
        self.push.job_changed(self.push.jobs.find_by_name("J1") | {"status": "queued", "docnum": ""})
        self.assertEqual((self.row["ledger_state"], self.row["ledger_job"]), ("queued", "J1"))

    def test_a_late_write_of_a_replaced_job_on_a_voided_document_follows_the_void_rule(self):
        self.row.update(status="void")
        self.landed("J1", "HP-OLD")
        self.assertEqual((self.row["ledger_state"], self.row["ledger_reason"], self.row["ledger_docnum"]),
                         (E.HELD, E.VOIDED_AFTER_WRITE, "HP-OLD"))
        self.assertEqual(self.comments, [])  # 作废的照「写进去后作废」，不另记

    def test_result_unknown_is_said_as_result_unknown_and_a_late_write_as_written(self):
        """原因怎么说（主会话 11-28）：共用通道收回后转人工（``LOST``）说列车那句「结果未确认，请先在 Express 中核对…」；迟到写成转人工
        说「已写进 Express，需人工处理」，写账前判定把它归「写不了·已写入」（不进「核对已入账 / 没入账」那一档，那个出口对它走不通）。"""
        from pearnly_erp_portal.express import pending, precheck
        self.assertEqual(E.LOST, self.push.jobs.LOST)
        self.assertTrue(E.MOVED_DURING_WRITE.startswith(E.LOST))
        self.assertEqual(pending.reason_label(E.HELD, self.push.jobs.LOST), "express.reason.resultUnknown")
        self.assertEqual(pending.reason_label(E.HELD, E.MOVED_DURING_WRITE), "express.reason.writtenNeedsHandling")
        self.assertEqual(pending.REASONS[E.MOVED_DURING_WRITE], "express.reason.writtenNeedsHandling")
        self.assertFalse(E.result_unknown(E.HELD, E.VOIDED_AFTER_WRITE))
        self.assertEqual(pending.reason_label(E.HELD, "some.other_code"), "Pending")  # 别的小写码照旧只说状态
        # 库存不足逐件带物料与仓（12-02 线上：LINE 只说「Express 库存不足」）；品名带空格的新物料整段保留
        short = "[STOCK_INSUFFICIENT] not enough stock in Express (negative stock not allowed): A1@01 need 1 have 0, ice tube@all need 3 have 0 new"
        self.assertEqual(pending.reason_label(E.FAILED, short).splitlines(),
                         ["express.reason.stockInsufficient", "express.reason.stockShort", "express.reason.stockShort"])
        self.assertEqual([row["item"] for row in __import__("pearnly_core.express_rules.push.common", fromlist=["x"])
                          .shortages_in_text(short)], ["A1", "ice tube"])
        self.assertEqual(pending.stock_shortages("[PERIOD_LOCKED] closed"), [])
        self.landed("J1", "HP-OLD")
        view = precheck.document_view("P:PUR-1", "Purchase Document", "PUR-1", found={})
        self.assertEqual((view["state"], view["reason"]), (precheck.card.NOT_WRITABLE, precheck.WRITTEN))

    def test_result_unknown_is_its_own_status_word_and_a_late_write_shows_in_it_without_rewrite_exits(self):
        """「结果不明」单列成状态（用户 11-28）。判据两个：`contracts.result_unknown`（真正的结果不明：Express 收回后转人工、MR.ERP
        导入结果不明，出口是核对）与 `contracts.shown_unknown`（状态词与筛选档：再加迟到写成 ``MOVED_DURING_WRITE``——已写进 Express，
        说「失败」会让人重录变两张，主会话 11-28）。迟到写成保留自己那句原因与单号，三入口都没有会再写一次的出口：LINE 只给【查看
        结果】不给【编辑】，网页弹窗不给「再写一次」（接口也拒），CC 列单不带核对标记、不再推。"""
        from pearnly_erp_portal.express import cc_tools, pending
        stub = types.ModuleType("pearnly_erp_portal.integrations.line_flow")  # LINE 收发（要 requests）这里用不到
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.line_flow": stub}):
            sys.modules.pop("pearnly_erp_portal.integrations.line_cards", None)
            from pearnly_erp_portal.integrations import line_cards
        self.addCleanup(sys.modules.pop, "pearnly_erp_portal.integrations.line_cards", None)
        unknown = (self.push.jobs.LOST, "mrerp.result_unknown: ERR_IMPORT_INTERRUPTED",
                   "mrerp.result_unknown: ERR_MOVED_DURING_IMPORT")
        for reason in (*unknown, E.MOVED_DURING_WRITE):
            self.assertTrue(E.shown_unknown(E.HELD, reason), reason)
            self.assertEqual(E.ledger_word(E.HELD, reason), E.RESULT_UNKNOWN, reason)
            self.assertTrue(E.ledger_settled(E.HELD, reason))
            self.assertEqual(pending.reason_code(E.HELD, reason), "manual")  # 待处理粗分照停下
        for reason in unknown:
            self.assertTrue(E.result_unknown(E.HELD, reason), reason)
        self.assertFalse(E.result_unknown(E.HELD, E.MOVED_DURING_WRITE))  # 判据与真正的结果不明分开（不出「核对」）
        self.assertFalse(E.shown_unknown(E.QUEUED, self.push.jobs.LOST))  # 只管停下的
        self.assertFalse(E.shown_unknown(E.HELD, E.VOIDED_AFTER_WRITE))
        desk = (pathlib.Path(__file__).resolve().parents[1]
                / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/transactions.js").read_text(encoding="utf-8")
        self.assertIn('const UNKNOWN_REASONS = ["%s"];' % '", "'.join(E.UNKNOWN_REASONS), desk)
        self.assertIn('p.shown_unknown(state, reason) ? __("Result unknown")', desk)
        fake.STATE.db.table("Purchase Document")["PUR-1"]["system_no"] = "PE-1"
        listed = {}
        for reason in (self.push.jobs.LOST, E.MOVED_DURING_WRITE):
            self.row.update(ledger_state=E.HELD, ledger_reason=reason, ledger_docnum="HP-OLD", ledger_job="J1")
            fake.STATE.db.table(self.JOB)["J1"].update(status="success", docnum="HP-OLD")
            with mock.patch.object(line_cards, "_", lambda key: key), \
                    mock.patch.object(line_cards, "editor_link", lambda doc: "https://x/edit"):
                reply = line_cards.result(types.SimpleNamespace(direction="purchase", name="LI-1", get=lambda key: "PUR-1"))
            listed[reason] = (reply, cc_tools._list_row(cc_tools.KINDS["purchase"], fake._Row(
                {**self.row, "doc_date": "2026-10-24", "supplier_name": "x", "grand_total": 1})))
        reply, row = listed[self.push.jobs.LOST]
        self.assertTrue(reply["text"].startswith("Result unknown · express.reason.resultUnknown"), reply)
        self.assertTrue(row.get("result_unknown"), row)
        reply, row = listed[E.MOVED_DURING_WRITE]
        self.assertEqual(reply["text"], "Result unknown · express.reason.writtenNeedsHandling · HP-OLD")
        actions = [item["action"]["data"] for item in reply["quickReply"]["items"]]
        self.assertEqual(len(actions), 1)
        self.assertIn("a=erp_result", actions[0])  # 只有【查看结果】，没有【编辑】
        self.assertFalse(row.get("result_unknown"), row)  # 不出「核对」
        self.assertTrue(row.get("needs_person"), row)
        self.assertFalse(row.get("push_again"), row)

    def test_a_written_document_says_which_part_of_an_address_or_number_did_not_fit(self):
        """新建的供应商地址放不下 Express 的栏位（12-22）、票号缩过（12-24）：单照样是写成，LINE 结果、CC 结果与网页弹窗都说出没写进去的那一截；没有的不多一个字。"""
        from pearnly_erp_portal.express import api, cc_tools
        stub = types.ModuleType("pearnly_erp_portal.integrations.line_flow")
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.integrations.line_flow": stub}):
            sys.modules.pop("pearnly_erp_portal.integrations.line_cards", None)
            from pearnly_erp_portal.integrations import line_cards
        self.addCleanup(sys.modules.pop, "pearnly_erp_portal.integrations.line_cards", None)
        self.row.update(ledger_state=E.WRITTEN, ledger_reason="", ledger_docnum="RR-1", ledger_job="J1")
        said, number = "S9: Bangkok", "G0012-69-0045871: G0012690045871"
        cut, ref = {"address_cut": {"S9": "Bangkok"}}, {"ref_written": {"G0012-69-0045871": "G0012690045871"}}
        for meta, note, found in (({"notes": cut}, said, {"address_cut": said}), ({"notes": ref}, number, {"ref_written": number}),
                                  ({"notes": {**cut, **ref}}, number + "\n" + said, {"ref_written": number, "address_cut": said}),
                                  ({}, "", {})):
            fake.STATE.db.table(self.JOB)["J1"].update(status="success", docnum="RR-1", meta_json=json.dumps(meta))
            words = lambda key: "{0}: {1}" if key in ("push.address_cut", "push.ref_written") else key  # noqa: E731
            with mock.patch.object(line_cards, "_", words), mock.patch.object(api, "_", words), mock.patch.object(cc_tools, "_", words), \
                    mock.patch.object(api.push, "enabled", lambda company: True), mock.patch.object(api.guard, "has", lambda capability: True):
                reply = line_cards.result(types.SimpleNamespace(direction="purchase", name="LI-1", get=lambda key: "PUR-1"))
                view = api._view("Purchase Document", fake._Row({**self.row, "company": "CO-1", "day": None}))
                outcome = cc_tools._written_notes(E.WRITTEN, fake._Row(self.row))
            self.assertEqual(reply["text"], "\n".join(part for part in ("Succeeded · RR-1", note) if part))
            self.assertEqual((view["state"], view["reason_text"]), (E.WRITTEN, note))
            self.assertEqual(outcome, found)

    def test_a_late_write_on_a_pos_day_keeps_the_handled_exit_but_not_write_again(self):
        """收银日汇总停在迟到写成：只留「已在 Express 手工处理」，不给「再写一次」（接口也拒：再写就是第二张，主会话 11-28）。"""
        utils = sys.modules["frappe.utils"]
        for name, value in (("now", lambda: "2026-10-24 00:00:00"), ("flt", lambda v, *a: float(v or 0)),
                            ("cint", lambda v: int(v or 0)), ("getdate", lambda v=None: v), ("add_days", lambda d, n: d)):
            setattr(utils, name, getattr(utils, name, value))
        from pearnly_erp_portal.express import api
        row = types.SimpleNamespace(name="PDS-1", company="CO-1", ledger_state="held", ledger_job=None,
                                    ledger_void_state=None, ledger_book=None, ledger_docnum="HS-OLD",
                                    ledger_reason=E.MOVED_DURING_WRITE, ledger_needed=None, day=None,
                                    vat_whole_document=0, get=lambda key: getattr(row, key, None))
        with mock.patch.object(api, "_document", lambda doctype, name, write=False: row), \
                mock.patch.object(api.push, "enabled", lambda company: True), \
                mock.patch.object(api.guard, "has", lambda capability: True), \
                mock.patch.object(api.push, "send", side_effect=AssertionError("must not send")), \
                mock.patch.object(api.jobs, "retry", side_effect=AssertionError("must not retry")):
            self.assertTrue(api.retry("ERP POS Day Summary", "PDS-1")["late"])
            view = api._view("ERP POS Day Summary", row)
        self.assertEqual((view["can_retry"], view["can_mark_handled"], view["docnum"]), (False, True, "HS-OLD"))


class LinkRulesUnchanged(PushModule):
    """账本栏改成通用列（评估 2026-11-02 §12.1 #6）不改「接 Express」四条规则：①② 不排、③ 排且不看此刻电脑、④a 开始早于
    接上时刻不排不补（采购「修改」沿原单）、④b 断开优先（撤下标已断开，正在写的看结果）、④c 没报账套停下等、④d 断开后作废
    已写的照排。同一组输入在改列前后各跑一遍，把结论收成一张与列名无关的表比对（`LINK_RULES_GOLDEN`）。"""

    LINKED, BEFORE, AFTER = LinkStates.LINKED, LinkStates.BEFORE, LinkStates.AFTER

    def setUp(self):
        super().setUp()
        LinkStates.link_fixture(self)  # 同一套替身（同 LinkStates）

    company = LinkStates.company
    documents = LinkStates.documents

    def outcome(self):
        F = ledger_columns()
        out = {}
        # ①②③④a：四种公司状态 × 开始早于 / 晚于接上 × 五种单
        for enabled, linked_at in ((0, self.LINKED), (0, None), (1, None), (1, self.LINKED)):
            for label, created in (("before", self.BEFORE), ("after", self.AFTER)):
                fake.reset(self.tmp.name)
                self.setUp_tables()
                self.company(enabled, linked_at)
                for doctype, name in self.documents(created).items():
                    self.push.queue(doctype, name)
                    out[f"queue|{enabled}|{bool(linked_at)}|{label}|{doctype}"] = \
                        fake.STATE.db.table(doctype)[name].get(F["state"])
        # 采购「修改」沿原单的开始时刻
        fake.reset(self.tmp.name)
        self.setUp_tables()
        self.company()
        table = fake.STATE.db.table("Purchase Document")
        for name, created, corrected in (("PUR-OLD", self.BEFORE, None), ("PUR-A1", self.AFTER, "PUR-OLD"),
                                         ("PUR-A2", self.AFTER, "PUR-A1"), ("PUR-NEW", self.AFTER, None),
                                         ("PUR-N1", "2026-10-22 09:00:00", "PUR-NEW")):
            table[name] = {"name": name, "status": "submitted", "doc_kind": "goods", "company": "CO-1",
                           "creation": created, "corrected_from": corrected}
        for name in ("PUR-A2", "PUR-N1"):
            self.push.queue("Purchase Document", name)
            out[f"amended|{name}"] = table[name].get(F["state"])
        # ④c：没报账套 → 停在没有账套，每分钟再试，电脑回来交进写账队列
        fake.reset(self.tmp.name)
        self.setUp_tables()
        self.company()
        self.documents(self.AFTER)
        self.push.queue("Purchase Document", "PUR-1")
        row = fake.STATE.db.table("Purchase Document")["PUR-1"]
        results = iter([{"hold": E.NO_BOOK}, {"payload": {"payload_version": 4}, "book": {"key": "BK"}}])
        with mock.patch.object(self.push, "document", lambda doctype, name: {"ref": "PUR-1@x", "number": "IV-1"}), \
                mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                mock.patch.object(self.push.prepare, "prepare", lambda *a, **k: next(results)), \
                mock.patch.object(self.push, "actor_of", lambda *a: "a@x"), \
                mock.patch.object(self.push.jobs, "of_source", lambda *a: []), \
                mock.patch.object(self.push.jobs, "enqueue", lambda **kw: {"job": "J1"}):
            self.push.send("Purchase Document", "PUR-1")
            out["no_book|send"] = [row.get(F["state"]), row.get(F["reason"]), row.get(F["job"])]
            self.push.poll()
            out["no_book|poll"] = [row.get(F["state"]), row.get(F["reason"]), row.get(F["job"]), row.get(F["book"])]
        # ④b：断开优先
        fake.reset(self.tmp.name)
        self.setUp_tables()
        self.company()
        db = fake.STATE.db
        for name, (state, job) in {"SE-Q": ("queued", "J1"), "SE-H": ("held", None), "SE-M": ("held", "J2"),
                                   "SE-L": ("queued", "J3"), "SE-W": ("written", "J4")}.items():
            db.table("ERP Stock Entry")[name] = {"name": name, "status": "submitted", "warehouse": "W1",
                                                 "creation": self.AFTER, F["state"]: state, F["job"]: job,
                                                 F["reason"]: "x", F["docnum"]: "OU-1" if state == "written" else ""}
        db.table("ERP Stock Entry")["SE-OTHER"] = {"name": "SE-OTHER", "status": "submitted", "warehouse": "W9",
                                                   "creation": self.AFTER, F["state"]: "queued", F["job"]: None}
        db.table("Purchase Document")["PUR-H"] = {"name": "PUR-H", "status": "submitted", "company": "CO-1",
                                                  "creation": self.AFTER, F["state"]: "held", F["job"]: None}
        statuses = {"J1": "queued", "J2": "manual", "J3": "leased", "J4": "done"}
        cancelled = []
        with mock.patch.object(self.push.jobs, "find_by_name", lambda name: {"job": name, "status": statuses[name]}), \
                mock.patch.object(self.push.jobs, "drop", lambda name, reason: cancelled.append([name, reason]) or {"status": "cancelled"}), \
                mock.patch.object(self.push.jobs, "request_cancel", lambda name, reason: None):
            self.company(enabled=0, linked_at=None)
            out["detach|count"] = self.push.detach("CO-1")
        out["detach|cancelled"] = sorted(cancelled)
        for doctype, name in (("ERP Stock Entry", "SE-Q"), ("ERP Stock Entry", "SE-H"), ("ERP Stock Entry", "SE-M"),
                              ("ERP Stock Entry", "SE-L"), ("ERP Stock Entry", "SE-W"), ("ERP Stock Entry", "SE-OTHER"),
                              ("Purchase Document", "PUR-H")):
            got = db.table(doctype)[name]
            out[f"detach|{name}"] = [got.get(F["state"]), got.get(F["reason"]), got.get(F["needed"])]
        with mock.patch.object(self.push, "link_party", lambda *a: None), \
                mock.patch.object(self.push, "link_products", lambda *a: None):
            self.push.job_changed({"source_doctype": "ERP Stock Entry", "source_name": "SE-L", "status": "manual",
                                   "job": "J3", "request_key": "erp:stock:SE-L@x", "reason": "[PERIOD_LOCKED] x"})
            got = db.table("ERP Stock Entry")["SE-L"]
            out["detach|leased_manual"] = [got.get(F["state"]), got.get(F["reason"]), got.get(F["job"])]
            got[F["state"]] = "queued"
            self.push.job_changed({"source_doctype": "ERP Stock Entry", "source_name": "SE-L", "status": "success",
                                   "job": "J3", "request_key": "erp:stock:SE-L@x", "docnum": "OU-9"})
            out["detach|leased_success"] = [got.get(F["state"]), got.get(F["docnum"]), got.get(F["reason"])]
        # 断开后每分钟那一轮不写，照实标已断开
        fake.reset(self.tmp.name)
        self.setUp_tables()
        self.company(enabled=0, linked_at=None)
        fake.STATE.db.table("Purchase Document")["PUR-1"] = {"name": "PUR-1", "status": "submitted", "company": "CO-1",
                                                             "creation": self.AFTER, F["state"]: "queued", F["job"]: None,
                                                  F["reason"]: ""}
        with mock.patch.object(self.push.prepare, "prepare", side_effect=AssertionError("must not prepare")):
            self.push.poll()
        got = fake.STATE.db.table("Purchase Document")["PUR-1"]
        out["detached|poll"] = [got.get(F["state"]), got.get(F["reason"])]
        # ④d：断开后作废已写的出入库单照排 Express 作废；没写成的只在 ERP 作废
        for state, docnum in (("written", "OU691025-001"), ("held", ""), ("queued", "")):
            fake.reset(self.tmp.name)
            self.setUp_tables()
            self.company(enabled=0, linked_at=None)
            fake.STATE.db.table("ERP Stock Entry")["SE-1"] = {
                "name": "SE-1", "creation": "2026-10-25 10:00:00", "owner": "a@x", "warehouse": "W1",
                F["state"]: state, F["docnum"]: docnum, F["void_job"]: None, F["job"]: None}
            made = []
            with mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                    mock.patch.object(self.push.stock_entry, "void_payload",
                                      lambda name, company: {"payload": {"payload_version": 8}, "book": {"key": "BK"}}), \
                    mock.patch.object(self.push.jobs, "enqueue", lambda **kw: made.append(kw) or {"job": "J9"}):
                self.push.void("ERP Stock Entry", "SE-1")
            got = fake.STATE.db.table("ERP Stock Entry")["SE-1"]
            out[f"void|{state}"] = [len(made), got.get(F["state"]), got.get(F["void_state"]), got.get(F["void_job"])]
        return out

    def setUp_tables(self):
        fake.STATE.db.table("ERP Company")["CO-1"] = {"name": "CO-1", "express_enabled": 1,
                                                      "express_linked_at": "2026-10-01 00:00:00"}
        fake.STATE.db.table("ERP Company")["CO-9"] = {"name": "CO-9", "express_enabled": 1,
                                                      "express_linked_at": self.LINKED}
        fake.STATE.db.table("ERP Warehouse").update({"W1": {"name": "W1", "company": "CO-1"},
                                                     "W9": {"name": "W9", "company": "CO-9"}})

    def test_the_four_link_rules_reach_the_same_conclusions_before_and_after_the_columns_change(self):
        got = json.loads(json.dumps(self.outcome(), default=str))
        if LINK_RULES_GOLDEN is None:
            print(json.dumps(got, ensure_ascii=False, sort_keys=True))
            self.skipTest("golden not recorded")
        self.assertEqual(got, LINK_RULES_GOLDEN)


class LedgerColumnsPatch(unittest.TestCase):
    """补丁 v1_24（评估 2026-11-02 §12 第 6 条）：五种单的 ``express_*`` 抄到通用的 ``ledger_*``、记 ``ledger_target = express``；
    从没排进过 Express 的单不动；只抄还没抄过的（重跑不拿旧值盖新状态）；存着的视图改列名；回退把新列抄回旧列、清标记重跑。
    SQL 在内存 SQLite 上真跑（同一条 UPDATE，反引号与 COALESCE 两边都认）。"""

    DOCTYPES = ("Purchase Document", "ERP Sales Document", "ERP Stock Entry", "ERP Stock Count", "ERP POS Day Summary")
    NAMES = ("state", "docnum", "reason", "sent_at", "job", "book", "needed")
    VOIDS = ("void_state", "void_reason", "void_job")

    def setUp(self):
        import sqlite3
        self.conn = sqlite3.connect(":memory:")
        for doctype in self.DOCTYPES:
            names = self.NAMES + (self.VOIDS if doctype == "ERP Stock Entry" else ())
            columns = ["name TEXT PRIMARY KEY"] + [f"{prefix}_{name} TEXT" for prefix in ("express", "ledger")
                                                   for name in names] + ["ledger_target TEXT"]
            self.conn.execute(f"CREATE TABLE `tab{doctype}` ({', '.join(columns)})")
        self.conn.execute("CREATE TABLE `tabPatch Log` (patch TEXT)")
        self.conn.execute("CREATE TABLE `__UserSettings` (user TEXT, doctype TEXT, data TEXT)")
        self.cache = {}
        self.conn.execute("INSERT INTO `tabPatch Log` VALUES ('pearnly_erp_portal.patches.v1_24_ledger_state')")
        self.renamed = []
        db = types.SimpleNamespace(
            table_exists=lambda doctype, **kw: bool(self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = ?", (f"tab{doctype}",)).fetchone()),
            get_tables=lambda **kw: [row[0] for row in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")],
            has_column=lambda doctype, column: column in [row[1] for row in self.conn.execute(
                f"PRAGMA table_info(`tab{doctype}`)")],
            sql=self.sql,
            delete=lambda doctype, filters: self.conn.execute(f"DELETE FROM `tab{doctype}` WHERE patch = ?",
                                                              (filters["patch"],)),
            commit=lambda: None)
        helpers = types.ModuleType("frappe.model.utils.rename_field")
        for name in ("update_reports", "update_users_report_view_settings", "update_property_setters"):
            setattr(helpers, name, lambda doctype, old, new, name=name: self.renamed.append((name, doctype, old, new)))
        cache = types.SimpleNamespace(hgetall=lambda name: dict(self.cache),
                                      hdel=lambda name, key: self.cache.pop(key, None))
        for patcher in (mock.patch.object(frappe, "db", db), mock.patch.object(frappe, "cache", cache, create=True),
                        mock.patch.object(frappe, "safe_decode", lambda value: value, create=True),
                        mock.patch.dict(sys.modules, {"frappe.model": types.ModuleType("frappe.model"),
                                                      "frappe.model.utils": types.ModuleType("frappe.model.utils"),
                                                      "frappe.model.utils.rename_field": helpers})):
            patcher.start()
            self.addCleanup(patcher.stop)
        sys.modules.pop("pearnly_erp_portal.patches.v1_24_ledger_state", None)
        from pearnly_erp_portal.patches import v1_24_ledger_state as patch
        self.patch = patch

    def sql(self, query, values=(), as_dict=False):
        cursor = self.conn.execute(query.replace("%s", "?"), tuple(values))
        rows = cursor.fetchall()
        if not as_dict:
            return rows
        names = [column[0] for column in cursor.description]
        return [types.SimpleNamespace(**dict(zip(names, row))) for row in rows]

    def put(self, doctype, name, **values):
        columns = ["name", *values]
        self.conn.execute(f"INSERT INTO `tab{doctype}` ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                          (name, *values.values()))

    def row(self, doctype, name):
        cursor = self.conn.execute(f"SELECT * FROM `tab{doctype}` WHERE name = ?", (name,))
        return dict(zip([column[0] for column in cursor.description], cursor.fetchone()))

    def fixture(self):
        self.put("Purchase Document", "PUR-W", express_state="written", express_docnum="RR6901-001", express_job="J1",
                 express_book="BK", express_sent_at="2026-10-24 10:00:00")
        self.put("Purchase Document", "PUR-H", express_state="held", express_reason="choice_needed:account",
                 express_needed='[{"kind": "account"}]', express_book="BK")
        self.put("Purchase Document", "PUR-NEVER")
        self.put("ERP Sales Document", "SD-D", express_state="detached", express_reason="express.disconnected")
        self.put("ERP Stock Entry", "SE-V", express_state="written", express_docnum="OU-1", express_job="J2",
                 express_void_state="queued", express_void_job="J3", express_void_reason="")
        self.put("ERP Stock Entry", "SE-SENT", express_sent_at="2026-10-25 08:00:00")  # 只有送出时刻也算排进过
        self.put("ERP Stock Count", "STC-1", express_state="queued")
        self.put("ERP POS Day Summary", "PDS-1", express_state="handled")

    def test_old_columns_are_copied_and_marked_express(self):
        self.fixture()
        self.patch.execute()
        written = self.row("Purchase Document", "PUR-W")
        self.assertEqual({key: written[key] for key in written if key.startswith("ledger_")},
                         {"ledger_state": "written", "ledger_docnum": "RR6901-001", "ledger_reason": None,
                          "ledger_sent_at": "2026-10-24 10:00:00", "ledger_job": "J1", "ledger_book": "BK",
                          "ledger_needed": None, "ledger_target": "express"})
        held = self.row("Purchase Document", "PUR-H")
        self.assertEqual((held["ledger_state"], held["ledger_reason"], held["ledger_needed"], held["ledger_target"]),
                         ("held", "choice_needed:account", '[{"kind": "account"}]', "express"))
        never = self.row("Purchase Document", "PUR-NEVER")
        self.assertEqual((never["ledger_state"], never["ledger_target"]), (None, None))  # 没排进过账本：账本留空
        voided = self.row("ERP Stock Entry", "SE-V")
        self.assertEqual((voided["ledger_void_state"], voided["ledger_void_job"], voided["ledger_docnum"]),
                         ("queued", "J3", "OU-1"))
        self.assertEqual(self.row("ERP Stock Entry", "SE-SENT")["ledger_target"], "express")
        for doctype, name, state in (("ERP Sales Document", "SD-D", "detached"), ("ERP Stock Count", "STC-1", "queued"),
                                     ("ERP POS Day Summary", "PDS-1", "handled")):
            self.assertEqual((self.row(doctype, name)["ledger_state"], self.row(doctype, name)["ledger_target"]),
                             (state, "express"))
        # 存着的视图：每种单每一列 + 栏名都照 Frappe rename_field 的四个函数改
        self.assertIn(("update_reports", "ERP Stock Entry", "express_void_state", "ledger_void_state"), self.renamed)
        self.assertIn(("update_property_setters", "ERP Stock Count", "express_section", "ledger_section"), self.renamed)
        self.assertNotIn(("update_reports", "Purchase Document", "express_void_state", "ledger_void_state"), self.renamed)

    SETTINGS = ('{"Report": {"fields": [["express_state", "Purchase Document"], ["express_docnum", "Purchase Document"], '
                '["name", "Purchase Document"]], "order_by": "`tabPurchase Document`.`express_sent_at` desc"}, '
                '"List": {"filters": [["Purchase Document", "express_state", "=", "held", false]]}}')

    def test_saved_personal_views_follow_the_new_column_names_in_one_go(self):
        """个人列表 / 报表视图（筛选、报表列、排序）里的旧列名一次换掉；别的单据、别的键不动。Frappe 的 `update_user_settings`
        连着调会把整份设置清空（实验栈实测），所以补丁自己换。缓存里还没落库的这种单的设置先清掉（空值不写回库）。"""
        self.conn.execute("INSERT INTO `__UserSettings` VALUES ('a@x', 'Purchase Document', ?)", (self.SETTINGS,))
        self.conn.execute("INSERT INTO `__UserSettings` VALUES ('a@x', 'ERP Customer', '{\"List\": {\"express_state\": 1}}')")
        self.cache.update({"Purchase Document::a@x": None, "ERP Customer::a@x": "{}"})
        self.patch.execute()
        rows = dict(self.conn.execute("SELECT doctype, data FROM `__UserSettings`").fetchall())
        self.assertEqual(json.loads(rows["Purchase Document"]),
                         {"Report": {"fields": [["ledger_state", "Purchase Document"], ["ledger_docnum", "Purchase Document"],
                                                ["name", "Purchase Document"]],
                                     "order_by": "`tabPurchase Document`.`ledger_sent_at` desc"},
                          "List": {"filters": [["Purchase Document", "ledger_state", "=", "held", False]]}})
        self.assertEqual(rows["ERP Customer"], '{"List": {"express_state": 1}}')
        self.assertEqual(self.cache, {"ERP Customer::a@x": "{}"})
        self.patch.rollback()
        rows = dict(self.conn.execute("SELECT doctype, data FROM `__UserSettings`").fetchall())
        self.assertEqual(json.loads(rows["Purchase Document"]), json.loads(self.SETTINGS))

    def test_rerunning_never_overwrites_newer_ledger_values(self):
        self.fixture()
        self.patch.execute()
        first = {doctype: [self.row(doctype, name) for (name,) in self.conn.execute(f"SELECT name FROM `tab{doctype}`")]
                 for doctype in self.DOCTYPES}
        self.patch.execute()  # 重跑：什么都不变
        self.assertEqual(first, {doctype: [self.row(doctype, name) for (name,) in
                                           self.conn.execute(f"SELECT name FROM `tab{doctype}`")]
                                 for doctype in self.DOCTYPES})
        # 改列后代码在新列上往前走了（排队中 → 写成）；旧列还是旧值。再跑也不拿旧值盖回去
        self.conn.execute("UPDATE `tabERP Stock Count` SET ledger_state = 'written', ledger_docnum = 'TK-1' WHERE name = 'STC-1'")
        # 改列后才排上的单：旧列是空的、排队时就记了账本
        self.put("Purchase Document", "PUR-NEW", ledger_state="queued", ledger_target="express")
        self.patch.execute()
        self.assertEqual((self.row("ERP Stock Count", "STC-1")["ledger_state"],
                          self.row("ERP Stock Count", "STC-1")["ledger_docnum"]), ("written", "TK-1"))
        self.assertEqual(self.row("Purchase Document", "PUR-NEW")["ledger_state"], "queued")

    def test_a_site_without_the_new_columns_or_table_is_skipped(self):
        self.conn.execute("DROP TABLE `tabERP POS Day Summary`")
        self.conn.execute("CREATE TABLE `tabERP POS Day Summary` (name TEXT, express_state TEXT)")  # 同步还没加新列
        self.conn.execute("DROP TABLE `tabERP Stock Count`")
        self.put("ERP POS Day Summary", "PDS-1", express_state="written")
        self.patch.execute()
        self.assertEqual(self.row("ERP POS Day Summary", "PDS-1"), {"name": "PDS-1", "express_state": "written"})

    def test_rollback_copies_back_and_lets_the_patch_run_again(self):
        self.fixture()
        self.patch.execute()
        self.conn.execute("UPDATE `tabERP Stock Count` SET ledger_state = 'written', ledger_docnum = 'TK-1' WHERE name = 'STC-1'")
        self.patch.rollback()
        count = self.row("ERP Stock Count", "STC-1")
        self.assertEqual((count["express_state"], count["express_docnum"], count["ledger_target"]), ("written", "TK-1", None))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM `tabPatch Log`").fetchone()[0], 0)
        self.assertIn(("update_reports", "Purchase Document", "ledger_state", "express_state"), self.renamed)
        # 旧镜像上又往前走了一步，再升级时补丁重跑、重新抄
        self.conn.execute("UPDATE `tabPurchase Document` SET express_state = 'written', express_docnum = 'RR-2' WHERE name = 'PUR-H'")
        self.patch.execute()
        held = self.row("Purchase Document", "PUR-H")
        self.assertEqual((held["ledger_state"], held["ledger_docnum"], held["ledger_target"]), ("written", "RR-2", "express"))

    def test_registered_after_the_model_sync(self):
        text = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/patches.txt").read_text(encoding="utf-8")
        self.assertGreater(text.index("pearnly_erp_portal.patches.v1_24_ledger_state"), text.index("[post_model_sync]"))


class LedgerFields(unittest.TestCase):
    """单据上的账本栏是通用列（评估 2026-11-02 §12 第 6 条）：五种单 ``ledger_*`` 与原来的 ``express_*`` 同类型、同选项、同标签
    （界面上列名、筛选名、导出表头不变），另有不进导出的 ``ledger_target``；ERP 代码、流程、冒烟里不再读写旧列（只剩迁移补丁）。"""

    DOCTYPES = {"purchase_document": False, "erp_sales_document": False, "erp_stock_entry": True,
                "erp_stock_count": False, "erp_pos_day_summary": False}
    LABELS = {"ledger_section": "Express", "ledger_state": "Express Status", "ledger_docnum": "Express No.",
              "ledger_reason": "Express Note", "ledger_sent_at": "Express Sent At", "ledger_job": "Express Job",
              "ledger_book": "Express Account Set", "ledger_needed": "Express Choices Needed"}
    VOID_LABELS = {"ledger_void_state": "Express Void", "ledger_void_reason": "Express Void Reason",
                   "ledger_void_job": "Express Void Job"}
    OLD = re.compile(r"\bexpress_(state|docnum|reason|sent_at|job|needed|void_state|void_reason|void_job)\b")

    def meta(self, slug):
        return json.loads((ROOT / f"apps/pearnly_erp_portal/pearnly_erp_portal/pearnly_erp_portal/doctype/{slug}/{slug}.json")
                          .read_text(encoding="utf-8"))

    def test_each_document_has_the_general_columns_with_the_old_labels(self):
        for slug, voids in self.DOCTYPES.items():
            meta = self.meta(slug)
            fields = {field["fieldname"]: field for field in meta["fields"]}
            expected = {**self.LABELS, **(self.VOID_LABELS if voids else {})}
            self.assertEqual({name: fields[name]["label"] for name in expected if name in fields}, expected, slug)
            self.assertEqual([name for name in fields if self.OLD.match(name) or name in ("express_book", "express_section")],
                             [], slug)
            self.assertEqual([name for name in meta["field_order"] if "express" in name], [], slug)
            state = fields["ledger_state"]
            self.assertEqual((state["fieldtype"], state.get("in_standard_filter"), state.get("read_only")), ("Select", 1, 1))
            self.assertIn("\ndetached", state["options"])
            self.assertEqual((fields["ledger_docnum"].get("search_index"), fields["ledger_job"].get("search_index")), (1, 1))
            target = fields["ledger_target"]
            self.assertEqual((target["fieldtype"], target["options"], target.get("hidden"), target.get("no_copy")),
                             ("Select", "\nexpress\nmrerp", 1, 1), slug)
            order = meta["field_order"]
            self.assertEqual(order.index("ledger_target"), max(order.index(name) for name in expected) + 1, slug)
        self.assertIn("\nhandled", {f["fieldname"]: f for f in self.meta("erp_pos_day_summary")["fields"]}["ledger_state"]
                      ["options"])

    def test_exports_leave_out_the_ledger_target(self):
        for path in ("purchasing/output.py", "sales/output.py"):
            source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal" / path).read_text(encoding="utf-8")
            self.assertIn('"ledger_target", "ledger_awaits_set", "ledger_queued_at")]]', source, path)  # 两个都是内部标记（后者 D-174）

    def test_queueing_records_the_express_ledger(self):
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/push.py").read_text(encoding="utf-8")
        queue = source.split("\ndef queue(", 1)[1].split("\ndef ", 1)[0]
        self.assertIn('"ledger_target": contracts.LEDGER_EXPRESS', queue)
        self.assertEqual(E.LEDGER_EXPRESS, "express")

    def test_nothing_reads_the_old_express_columns_any_more(self):
        roots = [ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal", ROOT / "scripts/flows", ROOT / "scripts/smoke"]
        allowed = {"v1_22_express_linked_at.py", "v1_24_ledger_state.py"}  # 迁移补丁：读改列前的旧列
        found = []
        for root in roots:
            for path in sorted(root.rglob("*")):
                if path.suffix not in (".py", ".js") or path.name in allowed:
                    continue
                for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                    if self.OLD.search(line):
                        found.append(f"{path.relative_to(ROOT)}:{number}")
        self.assertEqual(found, [])


class PendingKinds(PushModule):
    def test_pending_covers_every_document_that_writes_a_ledger_with_the_same_permissions(self):
        """ERP 版 CC 的待处理补齐收银日汇总、出入库、盘点：种类 = 写账本的单据（`push.DIRECTIONS`），「可以写了」的状态同
        `push.ready`，读权限同单据上 Express 弹窗（`api.CAPABILITIES`）。"""
        utils = sys.modules["frappe.utils"]
        for name, value in (("now", lambda: "2026-10-24 00:00:00"), ("flt", lambda v, *a: float(v or 0)),
                            ("cint", lambda v: int(v or 0)), ("getdate", lambda v=None: v), ("add_days", lambda d, n: d)):
            setattr(utils, name, getattr(utils, name, value))
        from pearnly_erp_portal.express import api, pending
        push = self.push
        self.assertEqual(set(pending.KINDS), set(push.DIRECTIONS))
        for doctype, kind in pending.KINDS.items():
            self.assertEqual((kind.ready, kind.capability), (push.ready(doctype), api.CAPABILITIES[doctype][0]), doctype)
            self.assertEqual(kind.by_warehouse, doctype in (push.STOCK, push.COUNT), doctype)
        self.assertEqual(set(pending.STOCK_ROUTES), {"in", "out", "transfer", "adjust"})  # 物料调整（岳父 11-06）


class LinkedAtBackfill(unittest.TestCase):
    """补丁 v1_22：已接上（勾着、落过库）的公司按第一次同步的证据回填接上时刻 —— 收银起始日 00:00 与已排进 / 写进 Express 的单
    最早的建单时刻取早的（已写过、正在排队的单都不早于它，行为不变）；都查不到记补丁时刻；只填空值。"""

    def test_backfill_takes_the_earliest_evidence(self):
        import datetime as dt
        utils = types.ModuleType("frappe.utils")
        utils.get_datetime = lambda value: value if isinstance(value, dt.datetime) else dt.datetime.fromisoformat(str(value))
        utils.now_datetime = lambda: dt.datetime(2026, 11, 2, 1, 0)
        companies = [{"name": "CO-A", "express_pos_from": "2026-10-10", "express_book": "T9"},
                     {"name": "CO-B", "express_pos_from": "2026-10-10", "express_book": "T9"},
                     {"name": "CO-C", "express_pos_from": None, "express_book": "T9"}]
        earliest = {("CO-A", "ERP Stock Entry"): dt.datetime(2026, 10, 9, 13, 0), ("CO-B", "Purchase Document"): "2026-10-12 09:00:00"}
        written = {}

        def sql(query, values=None, as_dict=False):
            if "FROM `tabERP Company`" in query:
                self.assertIn("express_enabled = 1 AND express_linked_at IS NULL", query)
                return [types.SimpleNamespace(**row) for row in companies]
            doctype = query.split("FROM `tab", 1)[1].split("`", 1)[0]
            return [(earliest.get((values[0], doctype)),)]

        db = types.SimpleNamespace(has_column=lambda doctype, column: True, table_exists=lambda doctype: True, sql=sql,
                                   set_value=lambda doctype, name, field, value, update_modified=True: written.update({name: value}),
                                   commit=lambda: None)
        with mock.patch.dict(sys.modules, {"frappe.utils": utils}), mock.patch.object(frappe, "db", db), \
                mock.patch("builtins.print"):
            sys.modules.pop("pearnly_erp_portal.patches.v1_22_express_linked_at", None)
            from pearnly_erp_portal.patches import v1_22_express_linked_at as patch
            patch.execute()
        sys.modules.pop("pearnly_erp_portal.patches.v1_22_express_linked_at", None)
        self.assertEqual(written, {"CO-A": dt.datetime(2026, 10, 9, 13, 0), "CO-B": dt.datetime(2026, 10, 10, 0, 0),
                                   "CO-C": dt.datetime(2026, 11, 2, 1, 0)})


class PosDaySend(PushModule):
    """同一天的退货冲减后（主会话 10-25）：一天全退什么都不写；冲成负数停下交人，原因 ``express.pos_net_negative``。"""

    def test_an_empty_day_writes_nothing_and_a_negative_day_is_held(self):
        from unittest import mock
        docs = fake.STATE.db.table("ERP POS Day Summary")
        for body, state, reason in (({"ref": "x", "items": [], "empty": True}, None, ""),
                                    ({"ref": "x", "items": [], "net_negative": True}, "held", "express.pos_net_negative")):
            docs["PDS-1"] = {"name": "PDS-1", "creation": "2026-10-25 01:20:00", "status": "submitted", "owner": "a@x",
                             "ledger_state": "queued", "ledger_job": None, "ledger_reason": ""}
            with mock.patch.object(self.push, "document", lambda doctype, name, body=body: body), \
                    mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                    mock.patch.object(self.push.prepare, "prepare", side_effect=AssertionError("must not prepare")), \
                    mock.patch.object(frappe.db, "commit", lambda: None, create=True):
                self.push.send("ERP POS Day Summary", "PDS-1")
            self.assertEqual((docs["PDS-1"]["ledger_state"], docs["PDS-1"]["ledger_reason"]), (state, reason))

    def test_vat_fields_ride_on_the_payload_with_version_nine(self):
        from unittest import mock
        docs = fake.STATE.db.table("ERP POS Day Summary")
        docs["PDS-1"] = {"name": "PDS-1", "creation": "2026-10-25 01:20:00", "status": "submitted", "owner": "a@x",
                         "ledger_state": "queued", "ledger_job": None, "ledger_reason": ""}
        body = {"ref": "PDS-1@x", "number": "SI-1-3", "items": [{"code": "A"}], "vat_fields": {"AMT01": "100.00"}}
        seen, queued = [], []

        def prepared(doc, company, ensure):
            seen.append(dict(doc))
            return {"payload": {"payload_version": 4, "doctype": "HS"}, "book": {"key": "BK"}}

        with mock.patch.object(self.push, "document", lambda doctype, name: dict(body)), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                mock.patch.object(self.push.prepare, "prepare", side_effect=prepared), \
                mock.patch.object(self.push, "actor_of", lambda doctype, row, book: "a@x"), \
                mock.patch.object(self.push.jobs, "of_source", lambda doctype, name: []), \
                mock.patch.object(self.push.jobs, "enqueue", lambda **kw: queued.append(kw) or {"job": "J1"}), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            self.push.send("ERP POS Day Summary", "PDS-1")
        self.assertNotIn("vat_fields", seen[0])  # 不交给共用写账规则，准备好后才放进载荷
        self.assertEqual((queued[0]["payload"]["vat_fields"], queued[0]["payload_version"]), ({"AMT01": "100.00"}, 9))

class UnmappedWarehouse(PushModule):
    """多仓闭环 P0（G15）：单上的仓在 Express 里没有对应仓库（主档同步读过、仍没有仓库码）：不写进 Express 主仓，停下交人
    ``express.warehouse_unmapped``；主档还没读到时照旧先等读（读到才知道有没有码）。"""

    def test_a_quantity_express_cannot_hold_stops_every_way_of_preparing(self):
        """25 个、一箱 12 个（D-97）：判定卡、代录预检、写入都经同一步，准备好了也不写；还有要选的照旧先问。"""
        from unittest import mock

        why = "ERR_EXPRESS_LINE_QTY_UNIT:1|25|ชิ้น|2.083333|กล่อง|Water"
        for prepared, wanted in (({"payload": {"items": []}, "book": {"key": "BK"}}, {"failed": why, "book": {"key": "BK"}}),
                                 ({"hold": E.CHOICE, "needed": []}, {"hold": E.CHOICE, "needed": []})):
            with mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                    mock.patch.object(self.push.prepare, "prepare", lambda doc, company, ensure, result=prepared: result):
                result, _vat, _unmapped = self.push._prepare_body("Purchase Document", "CO-1", {"items": [], self.push.UNFIT_KEY: why})
            self.assertEqual(result, wanted)
        line = types.SimpleNamespace(product="P-1", unit="ชิ้น", qty="25")
        with mock.patch.object(frappe.db, "get_value", lambda *a, **k: {"base_unit": "กล่อง"}, create=True):
            for qty, wanted in ((E.d("2"), {}), (E.d(25) / E.d(12), {self.push.UNFIT_KEY: why})):
                self.assertEqual(self.push._unfit([line], [{"stock": True, "qty": qty, "code": "", "name": "Water"}]), wanted)

    def test_a_warehouse_without_an_express_code_is_held_after_the_masters_are_read(self):
        from unittest import mock
        self.assertEqual(E.unmapped({"WH-1": "01", "WH-2": "", "WH-3": None, "": ""}), ["WH-2", "WH-3"])
        docs = fake.STATE.db.table("ERP POS Day Summary")
        body = {"ref": "PDS-1@x", "number": "SI-1-3", "items": [{"code": "A"}], "unmapped_warehouses": ["WH-2"]}
        for prepared, state, reason in (({"hold": E.READING, "book": {"key": "BK"}}, "held", E.READING),
                                        ({"payload": {"payload_version": 4}, "book": {"key": "BK"}}, "held", E.WAREHOUSE_UNMAPPED)):
            docs["PDS-1"] = {"name": "PDS-1", "creation": "2026-10-25 01:20:00", "status": "submitted", "owner": "a@x",
                             "ledger_state": "queued", "ledger_job": None, "ledger_reason": ""}
            seen = []
            with mock.patch.object(self.push, "document", lambda doctype, name: dict(body)), \
                    mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                    mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                    mock.patch.object(self.push.prepare, "prepare", lambda doc, company, ensure, result=prepared: seen.append(doc) or result), \
                    mock.patch.object(self.push.jobs, "enqueue", side_effect=AssertionError("must not queue")), \
                    mock.patch.object(frappe, "publish_realtime", lambda *a, **k: None, create=True), \
                    mock.patch.object(frappe.db, "commit", lambda: None, create=True):
                self.push.send("ERP POS Day Summary", "PDS-1")
            self.assertNotIn("unmapped_warehouses", seen[0])  # 不交给共用写账规则
            self.assertEqual((docs["PDS-1"]["ledger_state"], docs["PDS-1"]["ledger_reason"]), (state, reason))

    def test_unmapped_documents_go_back_to_the_queue_when_the_company_is_synced(self):
        """验收复核 P0 / P1（多仓闭环 P1）：主档同步之后（可能刚认领了新仓库码），这家公司停在 warehouse_unmapped 的单重新排队，
        下一分钟 `poll` 再交（仍没码再停）；别家公司、别的原因、已作废的不动。公司条件在查询里：别家停着 100 张以上更早的单，
        这家照样排得上（原来先取最早的 100 张再逐张判公司，会漏）；超过一批的取到空为止。出入库单按仓所属公司。"""
        from unittest import mock
        docs = fake.STATE.db.table("ERP POS Day Summary")
        for index in range(130):  # 别家更早停着的一大批
            docs[f"OTHER-{index}"] = {"name": f"OTHER-{index}", "company": "CO-2", "status": "submitted", "modified": f"2026-10-01 {index:05d}",
                                      "ledger_state": "held", "ledger_reason": E.WAREHOUSE_UNMAPPED}
        for index in range(105):  # 这家超过一批
            docs[f"MINE-{index}"] = {"name": f"MINE-{index}", "company": "CO-1", "status": "submitted", "modified": f"2026-10-20 {index:05d}",
                                     "ledger_state": "held", "ledger_reason": E.WAREHOUSE_UNMAPPED}
        docs["READING"] = {"name": "READING", "company": "CO-1", "status": "submitted", "ledger_state": "held", "ledger_reason": E.READING}
        docs["VOID"] = {"name": "VOID", "company": "CO-1", "status": "void", "ledger_state": "held", "ledger_reason": E.WAREHOUSE_UNMAPPED}
        entries = fake.STATE.db.table("ERP Stock Entry")
        entries["STE-1"] = {"name": "STE-1", "warehouse": "WH-1", "status": "submitted", "ledger_state": "held",
                            "ledger_reason": E.WAREHOUSE_UNMAPPED}
        entries["STE-2"] = {"name": "STE-2", "warehouse": "WH-9", "status": "submitted", "ledger_state": "held",
                            "ledger_reason": E.WAREHOUSE_UNMAPPED}
        from pearnly_erp_portal.inventory import warehouses
        with mock.patch.object(warehouses, "names_of", lambda company=None, include_inactive=True: ["WH-1"] if company == "CO-1" else ["WH-9"]):
            self.assertEqual(self.push.requeue_unmapped("CO-1"), 106)
        state = lambda table, name: (table[name]["ledger_state"], table[name]["ledger_reason"])
        self.assertTrue(all(state(docs, f"MINE-{index}") == ("queued", "") for index in range(105)))
        self.assertTrue(all(state(docs, f"OTHER-{index}") == ("held", E.WAREHOUSE_UNMAPPED) for index in range(130)))
        self.assertEqual([state(docs, "READING"), state(docs, "VOID"), state(entries, "STE-1"), state(entries, "STE-2")],
                         [("held", E.READING), ("held", E.WAREHOUSE_UNMAPPED), ("queued", ""), ("held", E.WAREHOUSE_UNMAPPED)])

    def test_an_operator_document_is_pinned_and_belongs_to_the_person_who_started_it(self):
        """12-22 真机：同一本账套挂两台，代录单落到另一台——入队时钉在发起的那台（共用 `jobs.pin`），归点开始的人；直写不钉、归开单人。"""
        from unittest import mock
        docs, queued = fake.STATE.db.table(self.push.PURCHASE), []
        body = {"ref": "PI-1@x", "number": "PI-1", "items": [], "unmapped_warehouses": []}
        payload = {"payload_version": 16, "direction": "purchase"}

        def enqueue(**values):
            queued.append((values["actor"], values["route_device"], values["payload_version"]))
            return {"job": "J1"}

        pins = []
        with mock.patch.object(self.push, "document", lambda doctype, name: dict(body)), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                mock.patch.object(self.push.prepare, "prepare", lambda doc, company, ensure: {"payload": dict(payload), "book": {"key": "BK"}}), \
                mock.patch.object(self.push.jobs, "enqueue", enqueue), \
                mock.patch.object(self.push.jobs, "of_source", lambda doctype, name: []), \
                mock.patch.object(self.push.jobs, "pin", lambda actor, key, chosen="", version=1: pins.append(
                    (actor, key, chosen, version)) or (None if chosen == "NONE" else "D-1"), create=True), \
                mock.patch.object(self.push.jobs, "waiting_computer", lambda job: "OFFICE-PC"), \
                mock.patch.object(self.push, "idle_note", lambda actor, company, key: ""), \
                mock.patch.object(self.push.choices, "operator_form", lambda *a: ""), \
                mock.patch.object(self.push.choices, "operator_dialogs", lambda *a: {}), \
                mock.patch.object(self.push, "operator_pay_route", lambda *a: ""), \
                mock.patch.object(self.push.conversation, "pinned", lambda row, task=None: {"status": "set", "key": "BK"}), \
                mock.patch.object(frappe.session, "user", "starter@x"), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            for operator in ({"id": "b1", "index": 1, "total": 1, "computer": "D-0"}, None):
                docs["PI-1"] = {"name": "PI-1", "creation": "2026-10-25 01:20:00", "status": self.push.ready(self.push.PURCHASE),
                                "owner": "a@x", "ledger_state": "queued", "ledger_job": None, "ledger_reason": ""}
                out = self.push.send(self.push.PURCHASE, "PI-1", operator=operator)
                self.assertEqual(out, {"status": "sent", "computer": "D-1"} if operator else {"status": "sent"})
                self.assertEqual(docs["PI-1"]["ledger_reason"] or "", E.waiting_computer("OFFICE-PC") if operator else "")
            # 他自己的电脑没有一台能写这份账套：停下说明，不排件、不落到同事那儿
            docs["PI-1"].update(ledger_state="queued", ledger_job=None, ledger_reason="")
            self.assertEqual(self.push.send(self.push.PURCHASE, "PI-1", operator={"id": "b1", "index": 1, "total": 1, "computer": "NONE"}),
                             {"status": "held", "reason": E.NO_WRITER})
            self.assertEqual((docs["PI-1"]["ledger_state"], docs["PI-1"]["ledger_job"]), ("held", None))
            # 队列里其实还有没撤销的件：先接回它，不说没有能写的电脑
            docs["PI-1"].update(ledger_state="queued", ledger_job=None, ledger_reason="")
            with mock.patch.object(self.push.jobs, "of_source", lambda doctype, name: [{"job": "J0", "status": "queued", "request_key": "k"}]):
                self.assertEqual(self.push.send(self.push.PURCHASE, "PI-1", operator={"id": "b1", "index": 1, "total": 1, "computer": "NONE"}),
                                 {"status": "already_queued"})
            self.assertEqual((docs["PI-1"]["ledger_state"], docs["PI-1"]["ledger_job"]), ("queued", "J0"))
        # 钉的电脑断开了、转人工的件：没人会自己再交，不能算「录入中」
        state = self.push._state({"status": "manual", "reason": E.NO_WRITER})
        self.assertEqual((state, E.ledger_word(state, E.NO_WRITER)), (E.FAILED, E.NOT_DONE))
        self.assertEqual(self.push._state({"status": "manual", "reason": "ERR_X"}), E.HELD)
        self.assertEqual(pins.pop(), ("starter@x", "BK", "NONE", 16))
        self.assertEqual(pins, [("starter@x", "BK", "D-0", 16)])
        self.assertEqual(queued, [("starter@x", "D-1", 16), ("a@x", "", 16)])

    def test_operator_documents_stop_the_same_way(self):
        """代录（CC「代录」里交的）同样受「仓库没有 Express 码就停」约束，不排写账件；交单结论回「停下」和原因（主会话 10-27 定）。"""
        from unittest import mock
        docs = fake.STATE.db.table(self.push.PURCHASE)
        docs["PI-1"] = {"name": "PI-1", "creation": "2026-10-25 01:20:00", "status": self.push.ready(self.push.PURCHASE),
                        "owner": "a@x", "ledger_state": "queued", "ledger_job": None, "ledger_reason": ""}
        body = {"ref": "PI-1@x", "number": "PI-1", "items": [{"code": "A"}], "unmapped_warehouses": ["WH-2"]}
        with mock.patch.object(self.push, "document", lambda doctype, name: dict(body)), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                mock.patch.object(self.push, "_company", lambda name: COMPANY), \
                mock.patch.object(self.push.prepare, "prepare", lambda doc, company, ensure:
                                  {"payload": {"payload_version": 4}, "book": {"key": "BK"}}), \
                mock.patch.object(self.push.jobs, "enqueue", side_effect=AssertionError("must not queue")), \
                mock.patch.object(self.push.conversation, "pinned", lambda row, task=None: {"status": "set", "key": "BK"}), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            result = self.push.send(self.push.PURCHASE, "PI-1", operator={"id": "b1", "index": 1, "total": 1})
        self.assertEqual(result, {"status": "held", "reason": E.WAREHOUSE_UNMAPPED})
        self.assertEqual((docs["PI-1"]["ledger_state"], docs["PI-1"]["ledger_reason"]), ("held", E.WAREHOUSE_UNMAPPED))


class OperatorStopRest(PushModule):
    """D-176：代录任务里没轮到交的单，原来就停在「没有能写的电脑」（电脑好了每分钟那一轮会按直写写）：停止代录要把它标成已停止。"""

    def test_a_document_that_would_write_itself_later_is_marked_when_the_task_stops(self):
        from pearnly_erp_portal.express import operator

        docs = fake.STATE.db.table(self.push.PURCHASE)
        for state, reason in (("held", E.NO_WRITER), ("queued", ""), ("held", E.NO_BOOK)):
            docs["PI-1"] = {"name": "PI-1", "status": self.push.ready(self.push.PURCHASE), "owner": "a@x", "ledger_state": state, "ledger_job": None, "ledger_reason": reason}
            polled = lambda: self.push._polled(types.SimpleNamespace(**docs["PI-1"]))  # noqa: E731
            self.assertTrue(polled(), reason)
            with mock.patch.object(operator, "_target", lambda company, doc_id: (self.push.PURCHASE, "PI-1")):
                self.assertEqual(operator.withdraw("CO-1", ["P:PI-1"]), {"P:PI-1": "withdrawn"})
            self.assertFalse(polled(), reason)
            with mock.patch.object(self.push.jobs, "of_source", lambda *a: []), \
                    mock.patch.object(self.push, "document", side_effect=AssertionError("must not prepare")):
                self.assertEqual(self.push.send(self.push.PURCHASE, "PI-1")["status"], "held")   # 晚到的后台直写也不接


class OperatorStopMany(PushModule):
    """D-176 独立审查：停止时几百张一起来。会自己写的一次标下来；本来就不会自己写的（要人选、票面对不上、仓没对应……）原样留着，题目与原因不抹掉。"""

    def test_only_what_would_write_itself_is_marked_and_the_rest_keeps_its_question(self):
        from pearnly_erp_portal.express import operator, withdraw as withdrawing

        docs = fake.STATE.db.table(self.push.PURCHASE)
        ready = self.push.ready(self.push.PURCHASE)
        before = {"NW": ("held", E.NO_WRITER), "Q": ("queued", ""), "NB": ("held", E.NO_BOOK), "ASK": ("held", "choice_needed:account"),
                  "PRINT": ("held", E.PRINTED_TOTAL_MISMATCH), "WH": ("held", E.WAREHOUSE_UNMAPPED), "FAIL": ("failed", "x"), "DONE": ("written", "")}
        for name, (state, reason) in before.items():
            docs[name] = {"name": name, "status": ready, "company": "CO-1", "ledger_state": state, "ledger_reason": reason, "ledger_job": None,
                          "ledger_needed": "[1]" if name == "ASK" else None}
        docs["VOID"] = {**docs["NW"], "name": "VOID", "status": "void"}
        docs["JOB"] = {**docs["Q"], "name": "JOB", "ledger_job": "J1"}
        pulled = []
        with mock.patch.object(operator, "_target", lambda company, doc_id: (self.push.PURCHASE, doc_id[2:])), \
                mock.patch.object(withdrawing, "pull_back", lambda doctype, name, reason, operator=False, task="": pulled.append(name) or "writing"):
            out = operator.withdraw("CO-1", ["P:" + name for name in docs])
        self.assertEqual(pulled, ["JOB"])                                             # 有写账件的才逐张锁
        # 仓没对应的也标：主档一认到同名仓就自动重排（`push.requeue_unmapped`），等于会自己写
        self.assertEqual({name for name, row in docs.items() if row["ledger_reason"] == "[OPERATOR_STOPPED]"}, {"NW", "Q", "NB", "WH"})
        self.assertEqual({name: (docs[name]["ledger_state"], docs[name]["ledger_reason"]) for name in ("ASK", "PRINT", "FAIL", "DONE")},
                         {name: before[name] for name in ("ASK", "PRINT", "FAIL", "DONE")})
        self.assertEqual((docs["ASK"]["ledger_needed"], docs["VOID"]["ledger_reason"]), ("[1]", E.NO_WRITER))
        self.assertEqual({name: out["P:" + name] for name in docs}, {**{name: "withdrawn" for name in docs}, "JOB": "writing", "DONE": "settled", "FAIL": "settled"})


class OperatorStop(PushModule):
    """12-22 真机（testerp RR0000657）：等电脑时点停止，电脑一上线照样录进账套。停止当场撤掉没被领走的写账件，每分钟那一轮也不再交。"""

    def test_a_job_another_task_handed_in_is_left_alone(self):
        """D-176 复审：写账件是 B 任务交的，停 A 不撤它（A 里照记已停止）；结果不明的也不转。自己交的照撤，没给任务号的照旧。"""
        self.live = {"T-B"}
        for reason in ("", self.push.jobs.LOST):
            job = {"status": "queued", "request_key": self.push.OPERATOR_KEY + "T-B:PI-1", "reason": reason}
            out, doc, asked = self.stop({"ledger_state": "queued", "ledger_job": "J1"}, job, task="T-A")
            self.assertEqual((out, asked, doc["ledger_state"], doc["ledger_job"]), ("withdrawn", [], "queued", "J1"))
        self.live.clear()                                # B 已收尾 / 失效，A 接手原样再排的（结果不明，号里仍是 B）：归 A，照停
        out, _doc, asked = self.stop({"ledger_state": "queued", "ledger_job": "J1"}, job, task="T-A")
        self.assertEqual((out, asked), ("settled", ["park J1 [OPERATOR_STOPPED]"]))
        for task in ("T-B", ""):
            out, _doc, asked = self.stop({"ledger_state": "queued", "ledger_job": "J1"}, {"status": "queued", "request_key": self.push.OPERATOR_KEY + "T-B:PI-1"}, task=task)
            self.assertEqual((out, asked), ("withdrawn", ["J1"]))

    def stop(self, doc, job=None, task=""):
        from pearnly_erp_portal.express import operator
        docs = fake.STATE.db.table(self.push.PURCHASE)
        docs["PI-1"] = {"name": "PI-1", "status": self.push.ready(self.push.PURCHASE), "owner": "a@x", "ledger_reason": "", **doc}
        class Row(dict):
            __getattr__ = dict.get

        rows = {"J1": dict(job or {})}
        real, asked = frappe.db.get_value, []

        def get_value(doctype, name, *args, **kw):
            if doctype == operator.jobs.JOB:
                return Row(**{"reason": "", **rows[name]})
            return real(doctype, name, *args, **kw)

        def cancel(name, reason="cancelled"):
            asked.append(name)
            self.assertEqual(reason, "[OPERATOR_STOPPED]")  # 电脑没写成就撤掉时，单据上也记「已停止」、可以继续
            if rows[name]["status"] == "queued":
                rows[name]["status"] = "cancelled"
            return dict(rows[name])

        with mock.patch.object(frappe.db, "get_value", get_value), \
                mock.patch.object(operator.jobs, "request_cancel", cancel), \
                mock.patch.object(operator.jobs, "park_lost", lambda name, reason: asked.append("park %s %s" % (name, reason))), \
                mock.patch("pearnly_core.express_operator.tasks.running", lambda name: name in getattr(self, "live", ())), \
                mock.patch.object(operator, "_target", lambda company, doc_id: (self.push.PURCHASE, "PI-1")):
            return operator.withdraw("CO-1", ["P:PI-1"], task=task)["P:PI-1"], docs["PI-1"], asked

    def test_a_job_no_computer_has_taken_is_withdrawn_and_nothing_sends_it_again(self):
        key = self.push.OPERATOR_KEY + "b1:PI-1"
        out, doc, asked = self.stop({"ledger_state": "queued", "ledger_job": "J1"}, {"status": "queued", "request_key": key})
        self.assertEqual((out, asked), ("withdrawn", ["J1"]))
        self.assertEqual((doc["ledger_state"], doc["ledger_job"], doc["ledger_reason"]), ("held", None, "[OPERATOR_STOPPED]"))
        self.assertNotIn(doc["ledger_reason"], E.POLL_REASONS)

    def test_a_stopped_document_handed_in_again_still_uses_the_record_chosen_for_it(self):
        """选过的对方档按这张单的我方单号记（12-22）：停止只动写账状态，单号、对方都不变，重交时同一个键、不再问。"""
        face = {"system_no": "PI2612-0001", "doc_no": "IV-9", "supplier_name": "BANGCHAK", "supplier_tax_id": SUPPLIER}
        out, doc, _asked = self.stop({"ledger_state": "queued", "ledger_job": "J1", **face},
                                     {"status": "queued", "request_key": self.push.OPERATOR_KEY + "b1:PI-1"})
        self.assertEqual(out, "withdrawn")
        self.assertEqual({key: doc[key] for key in face}, face)

        def key(row):
            body = E.document(ref="PI-1", direction="purchase", doc_date="2026-12-22", number=row["doc_no"], company={"tax_id": OWN},
                              party={"name": row["supplier_name"], "tax_id": row["supplier_tax_id"]}, paid=False, has_vat=False, total=30,
                              vat=0, lines=[{"name": "x", "qty": 1, "amount": 30}], ticket=row["system_no"])
            return C.party_document_subject(E.pages(body)[0]["fields"], "purchase")

        self.assertEqual(key(doc), key(face))
        self.assertNotEqual(key(doc), key({**face, "system_no": "PI2612-0002"}))

    def test_a_document_still_waiting_for_a_computer_is_not_left_for_the_minute_poll_to_write_directly(self):
        out, doc, _asked = self.stop({"ledger_state": "held", "ledger_job": None, "ledger_reason": E.NO_WRITER})
        self.assertEqual((out, doc["ledger_reason"]), ("withdrawn", "[OPERATOR_STOPPED]"))

    def test_a_job_that_may_already_be_written_is_not_taken_back(self):
        """电脑领走后没了回执、钉回原来那台（排队中、结果不明）：Express 里可能已有，撤了再「继续」会录出第二张；照排着，电脑
        一上线又接着录。转成结果不明、不再派。"""
        key = self.push.OPERATOR_KEY + "b1:PI-1"
        # 人点过重试的同样（`cc_desktop.jobs.retry` 留着原因）
        for job in ({"status": "queued", "request_key": key, "reason": self.push.jobs.LOST},):
            out, doc, asked = self.stop({"ledger_state": "queued", "ledger_job": "J1"}, job)
            self.assertEqual((out, asked, doc["ledger_state"], doc["ledger_job"]), ("settled", ["park J1 [OPERATOR_STOPPED]"], "queued", "J1"))
        # 只是钉着一台电脑的照撤，领走过、因 Express 开着退回排队的也一样：没写进去
        for reason, fence in (("", 0), ("ACCOUNT_BUSY_LOCKED", 1)):
            out, _doc, asked = self.stop({"ledger_state": "queued", "ledger_job": "J1"},
                                         {"status": "queued", "request_key": key, "route_device": "PC-1", "reason": reason, "fence": fence})
            self.assertEqual((out, asked), ("withdrawn", ["J1"]))
        # 还排着的（没点停止）再交一次：还是那一件，不另交
        fake.STATE.db.table(self.push.PURCHASE)["PI-1"].update(ledger_state="queued", ledger_job="J1")
        with mock.patch.object(self.push.jobs, "find_by_name", lambda name: {"job": name, **job}), \
                mock.patch.object(self.push.jobs, "of_source", lambda *a: [{"job": "J1", **job}]), \
                mock.patch.object(self.push.jobs, "enqueue", side_effect=AssertionError("must not queue a second one"), create=True):
            self.assertEqual(self.push.recheck_operator(self.push.PURCHASE, "PI-1"), "")
            self.assertFalse(self.push.release_operator(self.push.PURCHASE, "PI-1"))
            self.assertEqual(self.push.send(self.push.PURCHASE, "PI-1", operator={"id": "b1"}), {"status": "already_queued"})

    def test_continuing_one_whose_result_is_unknown_sends_the_same_job_back_to_its_computer(self):
        """正在录时点停止、电脑随后断开：那一件转人工、结果不明。点「继续」/ 重录原样再排、钉回原电脑去核，不撤旧件另交一件；那台核不了的
        不排，回要问人的那个码（12-24）。"""
        docs = fake.STATE.db.table(self.push.PURCHASE)
        docs["PI-1"] = {"name": "PI-1", "ledger_state": "held", "ledger_job": "J1", "ledger_reason": E.LOST}
        job, sent = {"job": "J1", "status": "manual", "request_key": self.push.OPERATOR_KEY + "b1:PI-1", "reason": self.push.jobs.LOST}, []
        with mock.patch.object(self.push.jobs, "find_by_name", lambda name: {**job, "outlet": outlet}), \
                mock.patch.object(self.push.jobs, "retry", lambda name: sent.append(name)), \
                mock.patch.object(self.push.jobs, "cancel", side_effect=AssertionError("must not cancel")):
            outlet = "recheck"
            self.assertEqual(self.push.recheck_operator(self.push.PURCHASE, "PI-1"), "")
            outlet = "ask"  # 那台电脑关着 / 移除：没有电脑能核，不排，问人
            self.assertEqual(self.push.recheck_operator(self.push.PURCHASE, "PI-1"), "push.result_unknown")
            held, job, outlet = job, {**job, "status": "queued"}, "checking"  # 已经等着它核：不用再交
            self.assertEqual(self.push.recheck_operator(self.push.PURCHASE, "PI-1"), "")
            job, outlet = held, "recheck"
            for other in ({"reason": "[OPERATOR_SCREEN_LOCKED] x"}, {"request_key": "erp:purchase:PI-1"}, {"status": "leased"}):
                held, job = job, {**job, **other}
                self.assertIsNone(self.push.recheck_operator(self.push.PURCHASE, "PI-1"), other)
                job = held
            # 对话里现在选的是另一本账套：不交回去（会照原来那本写），这一件改成问人；还是那一本的照旧交回
            job, asked = {**job, "book_key": "book-a"}, []
            docs["PI-1"]["company"] = "CO-A"
            with mock.patch.object(self.push.jobs, "ask_person", lambda name: asked.append(name)):
                for picked, said in (("book-b", "push.result_unknown"), ("book-a", "")):
                    with mock.patch.object(self.push.conversation, "pinned", lambda company, picked=picked: {"key": picked}):
                        self.assertEqual(self.push.recheck_operator(self.push.PURCHASE, "PI-1"), said)
            self.assertEqual(asked, ["J1"])
        self.assertEqual(sent, ["J1", "J1"])

    def test_a_persons_answer_reaches_the_document_and_a_late_receipt_is_kept(self):
        """用户 12-24：原来那台电脑核不了的问人。已入账记已写入；没有入账停下、能从头再写；那台电脑后来才说写成了的不丢。"""
        jobs, docs = self.push.jobs, fake.STATE.db.table(self.push.PURCHASE)
        view = {"job": "J1", "source_doctype": self.push.PURCHASE, "source_name": "PI-1", "status": "queued", "reason": jobs.LOST, "docnum": ""}
        said = []

        def put(**row):
            docs["PI-1"] = {"name": "PI-1", "status": "submitted", "company": "CO-1", "ledger_state": "queued", "ledger_job": "J1",
                            "ledger_reason": "", "ledger_docnum": "", **row}

        with mock.patch.object(self.push, "answered", lambda *a: said.append(a)), mock.patch.object(self.push, "enabled", lambda company: True), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                mock.patch.object(self.push, "_follow_up", lambda *a: None), \
                mock.patch.object(self.push, "_hold_written", lambda doctype, name, row, got: said.append(("held", got["docnum"]))):
            put()
            self.push.job_changed({**view, "outlet": "checking"})
            self.assertEqual(docs["PI-1"]["ledger_state"], "queued")                                   # 等着它核：录入中
            self.push.job_changed({**view, "outlet": "ask"})
            self.assertEqual((docs["PI-1"]["ledger_state"], docs["PI-1"]["ledger_reason"]), ("held", jobs.LOST))  # 它核不了：结果不明
            no = {**view, "status": "cancelled", "reason": jobs.NOT_ENTERED}
            with mock.patch.object(jobs, "resolve", lambda name, entered, docnum: self.push.job_changed(no) or no):
                self.assertTrue(self.push.resolve_unknown(self.push.PURCHASE, "PI-1", False))
            self.assertEqual((docs["PI-1"]["ledger_state"], docs["PI-1"]["ledger_reason"], docs["PI-1"]["ledger_job"]),
                             ("held", jobs.NOT_ENTERED, None))
            with mock.patch.object(jobs, "resolve", lambda *a: None):
                self.assertFalse(self.push.resolve_unknown(self.push.PURCHASE, "PI-1", False))         # 已经了结：不改
            self.assertEqual(len(said), 1)
            put(ledger_state="queued", ledger_job="J2")                                                # 又推了一次，那台才说写成了：转人工，不盖新的
            self.push.job_changed({**view, "status": "success", "reason": "", "docnum": "RR9", "answered": True})
            self.assertEqual(said[-1], ("held", "RR9"))

    def test_what_the_computer_is_writing_or_has_finished_is_left_to_it(self):
        key = self.push.OPERATOR_KEY + "b1:PI-1"
        out, doc, asked = self.stop({"ledger_state": "queued", "ledger_job": "J1"}, {"status": "leased", "request_key": key})
        self.assertEqual((out, asked, doc["ledger_state"]), ("writing", ["J1"], "queued"))
        for job in ({"status": "manual", "request_key": key}, {"status": "queued", "request_key": "erp:purchase:PI-1"}):
            out, doc, asked = self.stop({"ledger_state": "held", "ledger_job": "J1", "ledger_reason": "lost"}, job)
            self.assertEqual((out, asked, doc["ledger_reason"]), ("settled", [], "lost"))


class DirectWithdraw(PushModule):
    """用户 12-22「都按建议」：等电脑时撤回，ERP 直写补上，与代录停止同一段（`withdraw.pull_back`）；撤回后不再写，点【重试】才从头写。"""

    KEY = "erp:purchase:PI-1"

    def setUp(self):
        super().setUp()
        sys.modules.pop("pearnly_erp_portal.express.withdraw", None)
        self.addCleanup(sys.modules.pop, "pearnly_erp_portal.express.withdraw", None)
        from pearnly_erp_portal.express import withdraw
        self.withdraw = withdraw
        self.docs = fake.STATE.db.table(self.push.PURCHASE)
        self.rows, self.asked = {}, []
        real = frappe.db.get_value

        class Row(dict):
            __getattr__ = dict.get

        def get_value(doctype, name, *args, **kw):
            if doctype == self.push.jobs.JOB:
                self.taken(name)
                return Row({"reason": "", **self.rows[name]})
            return real(doctype, name, *args, **kw)

        def request_cancel(name, reason="cancelled"):
            self.asked.append((name, reason))
            row = self.rows[name]
            if row["status"] == "queued":
                row["status"] = "cancelled"
            else:
                row["cancel_requested"] = reason
            return dict(row)

        self.taken = lambda name: None  # 锁件那一刻别人做了什么
        self.enterContext(mock.patch.object(frappe.db, "get_value", get_value))
        self.enterContext(mock.patch.object(self.push.jobs, "request_cancel", request_cancel))

    def put(self, state="queued", job=None, reason="", **doc):
        self.docs["PI-1"] = {"name": "PI-1", "status": self.push.ready(self.push.PURCHASE), "owner": "a@x", "ledger_state": state,
                             "ledger_job": "J1" if job else None, "ledger_reason": reason, **doc}
        if job:
            self.rows["J1"] = {"request_key": self.KEY, **job}

    def pull(self):
        return self.withdraw.pull_back(self.push.PURCHASE, "PI-1", E.WITHDRAWN)

    def test_a_queued_job_is_taken_back_and_nothing_writes_it_until_retry(self):
        self.put(job={"status": "queued"}, reason=E.OFFLINE)
        self.assertEqual(self.pull(), "withdrawn")
        doc = self.docs["PI-1"]
        self.assertEqual((self.asked, doc["ledger_state"], doc["ledger_job"], doc["ledger_reason"]),
                         ([("J1", E.WITHDRAWN)], "held", None, E.WITHDRAWN))
        self.assertEqual(E.ledger_word("held", E.WITHDRAWN), "Failed")
        self.assertNotIn(E.WITHDRAWN, E.POLL_REASONS)                        # 每分钟那一轮不接
        self.assertEqual(self.pull(), "withdrawn")                           # 再撤一次同一结果
        self.assertEqual(len(self.asked), 1)
        with mock.patch.object(self.push.jobs, "of_source", lambda *a: []), \
                mock.patch.object(self.push, "document", side_effect=AssertionError("must not prepare")):
            self.assertEqual(self.push.send(self.push.PURCHASE, "PI-1"), {"status": "held", "reason": E.WITHDRAWN})  # 晚到的后台准备
        self.assertTrue(self.withdraw.release(self.push.PURCHASE, "PI-1"))
        self.assertEqual((doc["ledger_state"], doc["ledger_job"], doc["ledger_reason"]), ("queued", None, ""))
        self.assertFalse(self.withdraw.release(self.push.PURCHASE, "PI-1"))  # 连点两次：第二次不动

    def test_a_push_that_met_the_withdrawal_s_lock_does_not_bring_it_back(self):
        """D-172 同类：CC 对话推这张撞上撤回正拿着的锁、整笔回滚，随后标回排队（`push.requeue`）：撤回已经落库，不许盖回去让巡检写进账套；
        没人撤回的照旧标回排队中。"""
        self.put("queued")
        self.assertTrue(self.push.requeue(self.push.PURCHASE, "PI-1"))
        self.assertEqual(self.pull(), "withdrawn")
        self.assertFalse(self.push.requeue(self.push.PURCHASE, "PI-1"))
        doc = self.docs["PI-1"]
        self.assertEqual((doc["ledger_state"], doc["ledger_reason"], self.push._polled(types.SimpleNamespace(**doc))), ("held", E.WITHDRAWN, False))
        doc["ledger_reason"] = "[OPERATOR_STOPPED]"                          # 代录点了停止的同样不接
        self.assertFalse(self.push.requeue(self.push.PURCHASE, "PI-1"))
        for reason in ("choice_needed:account", E.NO_WRITER, ""):            # 没人撤的照旧
            self.put("held", reason=reason)
            self.assertTrue(self.push.requeue(self.push.PURCHASE, "PI-1"), reason)

    def test_waiting_without_a_job_yet_is_taken_back_too(self):
        for state, reason in (("queued", ""), ("held", E.NO_WRITER), ("held", E.NO_BOOK)):
            self.put(state, reason=reason)
            self.assertEqual((self.pull(), self.docs["PI-1"]["ledger_reason"]), ("withdrawn", E.WITHDRAWN), (state, reason))

    def test_what_a_computer_is_writing_is_marked_and_what_has_a_result_is_left(self):
        self.put(job={"status": "leased"})
        self.assertEqual((self.pull(), self.docs["PI-1"]["ledger_state"]), ("writing", "queued"))
        self.assertEqual(self.rows["J1"]["cancel_requested"], E.WITHDRAWN)   # 没写成时按这个原因撤掉，单据显示已取消
        self.put("failed", job={"status": "cancelled"}, reason=E.WITHDRAWN)  # 写着时撤成的那种
        self.assertEqual(self.pull(), "withdrawn")
        self.assertTrue(self.withdraw.can_retry(self.push.PURCHASE, self.docs["PI-1"], {"status": "cancelled"}))
        for state, job, reason in (("written", {"status": "success"}, ""), ("held", {"status": "manual"}, E.LOST),
                                   ("held", None, "choice_needed:account"), (None, None, "")):
            self.put(state, job=job, reason=reason)
            before = dict(self.docs["PI-1"])
            self.assertEqual((self.pull(), self.docs["PI-1"]), ("settled", before), (state, reason))

    def test_a_job_that_may_already_be_written_is_not_taken_back(self):
        """电脑领走后没了回执、钉回原来那台（排队中、结果不明）：Express 里可能已有，撤了再重试就是第二张；代录停止同一段。"""
        self.put(job={"status": "queued", "reason": self.push.jobs.LOST}, reason=E.waiting_computer("PC-1"))
        before = dict(self.docs["PI-1"])
        self.assertEqual((self.pull(), self.asked, self.docs["PI-1"]), ("settled", [], before))
        self.rows["J1"]["request_key"] = self.push.OPERATOR_KEY + "b1:PI-1"
        with mock.patch.object(self.push.jobs, "park_lost") as park:  # 代录停止：不撤，转成结果不明、不再派
            self.assertEqual(self.withdraw.pull_back(self.push.PURCHASE, "PI-1", "[OPERATOR_STOPPED]", operator=True), "settled")
        park.assert_called_once_with("J1", "[OPERATOR_STOPPED]")
        job = {"status": "queued", "request_key": self.KEY, "reason": self.push.jobs.LOST, "maybe_written": True}
        self.assertEqual(self.withdraw.shown(self.push.PURCHASE, before, job), {"can_withdraw": False, "withdrawing": False})

    def test_a_late_send_does_not_write_what_was_stopped(self):
        """代录停止了的，积压到这时才跑的后台直写也不接（原来只认「撤回」）；人在对话里明确再推先放回排队，撤回了的不从这里放。"""
        doc = lambda: self.docs["PI-1"]  # noqa: E731
        for reason in ("[OPERATOR_STOPPED]", E.WITHDRAWN):
            self.put("held", reason=reason)
            with mock.patch.object(self.push.jobs, "of_source", lambda *a: []), \
                    mock.patch.object(self.push, "document", side_effect=AssertionError("must not prepare")):
                self.assertEqual(self.push.send(self.push.PURCHASE, "PI-1"), {"status": "held", "reason": reason})
            self.assertEqual(self.push.release_stopped(self.push.PURCHASE, "PI-1"), reason != E.WITHDRAWN)
            self.assertEqual(doc()["ledger_state"], "held" if reason == E.WITHDRAWN else "queued")
        self.assertFalse(self.push.release_stopped(self.push.PURCHASE, "PI-1"))

    def test_a_document_waiting_its_turn_in_an_operator_task_is_stopped_there(self):
        """代录任务里排着、还没轮到交的（单据上还没记任务号）：这里撤了，轮到时代录照样录进账套——不给撤，到任务里停止。"""
        from pearnly_core.express_operator import tasks
        class Row(dict):
            __getattr__ = dict.get

        for job in (None, {"status": "queued"}):
            self.put(job=job)
            before, seen = dict(self.docs["PI-1"]), dict(job, request_key=self.KEY) if job else None
            with mock.patch.object(tasks, "awaits", lambda ids: "P:PI-1" in ids):
                self.assertEqual((self.pull(), self.asked, self.docs["PI-1"]), ("settled", [], before))
                self.assertFalse(self.withdraw.shown(self.push.PURCHASE, Row(before), seen)["can_withdraw"])
            with mock.patch.object(tasks, "awaits", lambda ids: "P:PI-2" in ids):
                self.assertTrue(self.withdraw.shown(self.push.PURCHASE, Row(before), seen)["can_withdraw"])
                self.assertEqual(self.pull(), "withdrawn")

    def test_the_operator_s_documents_are_stopped_there_not_here(self):
        self.put(job={"status": "queued", "request_key": self.push.OPERATOR_KEY + "b1:PI-1"})
        self.assertEqual((self.pull(), self.asked), ("settled", []))
        self.put("held", reason=E.NO_WRITER, ledger_task="T1")
        with mock.patch.object(self.push, "task_open", lambda task: task == "T1"):
            self.assertEqual(self.pull(), "settled")

    def test_a_computer_that_takes_it_first_wins(self):
        """撤回读到「排队中」、等锁时电脑领走了：锁里按最新状态判，记「撤回中」，不当撤成了。"""
        self.put(job={"status": "queued"})
        self.taken = lambda name: self.rows[name].update(status="leased")
        self.assertEqual((self.pull(), self.docs["PI-1"]["ledger_state"]), ("writing", "queued"))

    def test_the_cc_tool_reports_every_document_over_the_limit_as_not_done(self):
        """对话里一次给了超过上限的单：做前 20 张，多出来的逐张回没做（同 `cowork_withdraw_push`），不悄悄切掉。"""
        import json
        import types
        taken, kind = [], types.SimpleNamespace(doctype=self.push.PURCHASE, number="", party="")
        api = types.ModuleType("pearnly_erp_portal.express.api")
        api.withdraw = lambda doctype, name: taken.append(name) or {}
        import pearnly_erp_portal.express as package
        names = [f"P:PI-{n}" for n in range(1, 23)]
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.express.api": api}), \
                mock.patch.object(package, "api", api, create=True), \
                mock.patch.object(self.withdraw, "_found", lambda document, _input: (kind, document[2:], {}, None)):
            out = json.loads(self.withdraw.withdraw_push({"documents": [*names, names[0]]}))["results"]
        self.assertEqual([item["document"] for item in out], names)
        self.assertEqual(taken, [name[2:] for name in names[:20]])
        self.assertEqual({item["status"] for item in out[:20]}, {"withdrawn"})
        self.assertEqual([(item["status"], item["reason"]) for item in out[20:]], [("not_withdrawn", "too_many")] * 2)

    def test_a_job_queued_while_withdrawing_is_the_one_taken_back(self):
        """撤回开头还没有件、锁到单据时后台刚排上：撤那一件，不留一件在队里。"""
        self.put()
        self.rows["J1"] = {"request_key": self.KEY, "status": "queued"}
        real = frappe.db.get_value

        def late(doctype, name, fields, *args, **kw):
            found = real(doctype, name, fields, *args, **kw)
            if doctype == self.push.PURCHASE and fields == "ledger_job":
                self.docs["PI-1"]["ledger_job"] = "J1"
            return found

        with mock.patch.object(frappe.db, "get_value", late):
            self.assertEqual(self.pull(), "withdrawn")
        self.assertEqual((self.rows["J1"]["status"], self.docs["PI-1"]["ledger_job"]), ("cancelled", None))

    def test_what_the_dialog_offers(self):
        class Row(dict):
            __getattr__ = dict.get

        shown = lambda job: self.withdraw.shown(self.push.PURCHASE, Row(self.docs["PI-1"]), job)  # noqa: E731
        self.put(job={"status": "queued"})
        job = {"status": "queued", "request_key": self.KEY}
        self.assertEqual(shown(job), {"can_withdraw": True, "withdrawing": False})
        self.assertEqual(shown({**job, "status": "leased", "cancel_requested": E.WITHDRAWN}), {"can_withdraw": False, "withdrawing": True})
        self.assertFalse(shown({**job, "request_key": self.push.OPERATOR_KEY + "b1"})["can_withdraw"])
        self.assertFalse(shown({**job, "status": "success"})["can_withdraw"])
        self.put("held", reason=E.WITHDRAWN)
        self.assertFalse(shown(None)["can_withdraw"])
        self.put("held", reason=E.NO_WRITER)
        self.assertTrue(shown(None)["can_withdraw"])


class OperatorExclusion(PushModule):
    """主会话 10-27：交给代录、还没录成的单（最近一件写账请求号带 ``erp:operator:``、不是 success / cancelled）直写不接，「再写一次」
    也不改成直写；代录再录时先撤掉停在转人工的那一件、单据回到排队，再按代录交。"""

    def jobs(self, *found):
        from unittest import mock
        return mock.patch.object(self.push.jobs, "of_source", lambda doctype, name: list(found))

    def test_a_document_owned_by_the_operator_is_never_sent_directly(self):
        from unittest import mock
        owned = {"job": "J1", "request_key": "erp:operator:b1:PI-1@x", "status": "manual"}
        with self.jobs(owned), mock.patch.object(frappe.db, "get_value", side_effect=AssertionError("must not prepare"),
                                                 create=True):
            self.assertEqual(self.push.send(self.push.PURCHASE, "PI-1"), {"status": "held", "reason": E.OPERATOR_OWNED})
        for released in ({**owned, "status": "success"}, {**owned, "status": "cancelled"},
                         {"job": "J2", "request_key": "erp:purchase:PI-1@x", "status": "manual"}):
            with self.jobs(released):
                self.assertFalse(self.push.operator_owned(self.push.PURCHASE, "PI-1"))
        with self.jobs():
            self.assertFalse(self.push.operator_owned(self.push.PURCHASE, "PI-1"))

    def test_the_operator_takes_back_a_held_operator_document_before_sending_it_again(self):
        from unittest import mock
        docs = fake.STATE.db.table(self.push.PURCHASE)
        docs["PI-1"] = {"name": "PI-1", "ledger_state": "failed", "ledger_job": "J1", "ledger_reason": "x"}
        held = {"job": "J1", "request_key": "erp:operator:b1:PI-1@x", "status": "manual"}
        cancelled = []
        with mock.patch.object(self.push.jobs, "find_by_name", lambda name: dict(held)), \
                mock.patch.object(self.push.jobs, "cancel", lambda name, reason: cancelled.append((name, reason))):
            self.assertTrue(self.push.release_operator(self.push.PURCHASE, "PI-1"))
        self.assertEqual(cancelled, [("J1", "replaced")])
        self.assertEqual((docs["PI-1"]["ledger_state"], docs["PI-1"]["ledger_job"]), ("queued", None))
        # 停止时电脑正拿着、没写成就撤掉的那件（12-22）：不用再撤，单据回到排队，「继续」才交得出去
        docs["PI-1"].update(ledger_state="failed", ledger_job="J1")
        with mock.patch.object(self.push.jobs, "find_by_name", lambda name: {**held, "status": "cancelled"}), \
                mock.patch.object(self.push.jobs, "cancel", side_effect=AssertionError("must not cancel")):
            self.assertTrue(self.push.release_operator(self.push.PURCHASE, "PI-1"))
        self.assertEqual((docs["PI-1"]["ledger_state"], docs["PI-1"]["ledger_job"]), ("queued", None))
        for other in ({**held, "request_key": "erp:purchase:PI-1@x"}, {**held, "status": "leased"}):
            docs["PI-1"].update(ledger_state="failed", ledger_job="J1")
            with mock.patch.object(self.push.jobs, "find_by_name", lambda name, job=other: dict(job)), \
                    mock.patch.object(self.push.jobs, "cancel", side_effect=AssertionError("must not cancel")):
                self.assertFalse(self.push.release_operator(self.push.PURCHASE, "PI-1"))

    def test_retry_on_the_document_page_refuses_an_operator_job(self):
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/api.py").read_text(encoding="utf-8")
        start = source.index("def retry(")
        end = source.find("\ndef ", start)
        retry = source[start:end if end > 0 else len(source)]
        guard = retry.index("push.OPERATOR_KEY")
        self.assertLess(guard, retry.index('jobs.cancel(job["job"], "replaced")'))  # 撤旧件、按直写重交之前就挡住


class OperatorPrecheck(PushModule):
    """主会话 10-27（必修 ①）：代录预检走写账准备（与直写同一条路 `push._prepare_body`，不写单据、不排写账件）：要人选的连同可选值
    一次列出、准备不了的写明原因；开录时先把预检里人定的按单据页同一套核对记下，再交代录。没声明预检的产品：全部当可录。
    11-05 起经写账前置判定（`express.precheck.collect_document`）一次收齐，回包形状不变，每张另带 ``precheck``。"""

    def setUp(self):
        super().setUp()
        sys.modules.pop("pearnly_erp_portal.express.operator", None)
        self.addCleanup(sys.modules.pop, "pearnly_erp_portal.express.operator", None)
        from pearnly_erp_portal.express import operator, precheck
        self.operator = operator
        for patch in (mock.patch.object(self.push, "document", lambda doctype, name: {"name": name}),
                      mock.patch.object(precheck.printed, "hold", lambda doctype, name: None),
                      mock.patch.object(precheck.push, "_company", lambda name: {"name": name, "tax_id": OWN}),
                      mock.patch.object(precheck, "document_view", lambda doc_id, doctype, name, found=None:
                                        {"doc_id": doc_id, "state": "check", "items": found["items"]})):
            patch.start()
            self.addCleanup(patch.stop)

    def prepared(self, prepare):
        """`push._prepare_body` 的替身：按单据名（替身单据内容里带着）回准备结论。"""
        return mock.patch.object(self.push, "_prepare_body",
                                 lambda doctype, company, body: (prepare(doctype, body["name"]), None, None))

    def run_precheck(self, results, job=None):
        from unittest import mock
        from pearnly_erp_portal.express import api

        docs = fake.STATE.db.table(self.push.PURCHASE)
        for name in results:
            docs[name] = {"name": name, "ledger_job": job}
        with mock.patch.object(self.operator.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.operator.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                self.prepared(lambda doctype, name: results[name]), \
                mock.patch.object(api, "_options", lambda item, data: [{"code": "B9", "name": "LED"}]), \
                mock.patch.object(self.operator.jobs, "find_by_name", lambda name: None):
            return {row["doc_id"]: row for row in self.operator.precheck("CO-1", [f"P:{n}" for n in results])["documents"]}

    def test_each_document_is_prepared_like_a_direct_write_and_choices_are_asked_once(self):
        found = self.run_precheck({
            "PI-1": {"payload": {"payload_version": 4}, "book": {"key": "BK"}},
            "PI-2": {"hold": E.CHOICE + ":item", "needed": [{"kind": "item", "subject": "x|bulb", "label": "LED 9W"}],
                     "book": {}},
            "PI-3": {"hold": E.READING},
            "PI-4": {"failed": E.NO_BOOK},
            "PI-5": {"hold": E.WAREHOUSE_UNMAPPED, "book": {"key": "BK"}}})
        self.assertEqual({k: v["state"] for k, v in found.items()},
                         {"P:PI-1": "ready", "P:PI-2": "choose", "P:PI-3": "waiting", "P:PI-4": "blocked",
                          "P:PI-5": "blocked"})
        self.assertEqual(found["P:PI-2"]["needed"][0]["options"], [{"code": "B9", "name": "LED"}])
        self.assertEqual(found["P:PI-5"]["reason"], E.WAREHOUSE_UNMAPPED)

    def test_the_list_follows_the_tasks_company_not_the_users_active_one(self):
        # 10-29 测试机：单据列表的权限条件只认本人「当前公司」，任务选了别的公司时一张都取不到。按任务的公司取，可见公司、记录范围自己守
        from unittest import mock
        seen = []
        rows = [Row(name="PI-1", doc_date="2026-10-20", grand_total=1070, system_no="PE-1", supplier_name="S",
                    ledger_reason="choice_needed:account", ledger_job=None),
                Row(name="PI-2", doc_date="2026-10-21", grand_total=900000, system_no="PE-2", supplier_name="ISUZU",
                    ledger_reason="choice_needed:account", ledger_job=None)]
        # 带按台号码的单照样列出（12-22：原来悄悄漏掉），开始前说明录不了的原因
        with mock.patch.object(frappe.db, "sql_list", lambda query, values: ["PI-2"] if "ERP Line Serial" in query else [],
                               create=True), \
                mock.patch.object(self.operator, "_company_ok", lambda user, company: company == "CO-9"), \
                mock.patch.object(self.operator.guard, "has", lambda capability, user=None: capability == "purchase.write"), \
                mock.patch.object(self.operator.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {"owner": "a@x"}), \
                mock.patch.object(frappe, "get_all", lambda doctype, **kw: [] if doctype == "ERP LINE Intake"  # 代录放文件的待提交记录（A 批 1）：这里没有
                                  else (seen.append(kw["filters"]) or rows), create=True), \
                mock.patch.object(frappe, "get_list", side_effect=AssertionError("must not use the list permission"),
                                  create=True), \
                mock.patch.object(frappe, "session", types.SimpleNamespace(user="a@x"), create=True):
            out = self.operator.sources("CO-9", "2026-10", 0, 50)
            self.assertEqual(self.operator.sources("CO-1", "2026-10", 0, 50),
                             {"documents": [], "next_offset": None, "total": 0})
        self.assertEqual([d["doc_id"] for d in out["documents"]], ["P:PI-1", "P:PI-2"])
        self.assertEqual(out["total"], 2)  # 资料一行写「资料 N 张」用（同 Cowork）
        self.assertNotIn("moves", out["documents"][0])  # ERP 不声明改分组：资料区的单不能拖（共用层补成空）
        self.assertEqual((seen[0]["company"], seen[0]["owner"]), ("CO-9", "a@x"))  # 员工只看本人录入的

    def test_other_months_are_counted_with_the_same_rule_as_the_list(self):
        """A 线 11-15：代录这个月没有可录的单时，CC 要说清别的月份各有几张（11-13 测试机1：6 月的单放在 10 月的代录对话里只回「0 张」）。
        与资料区同一套判据（公司可见、开单权、员工只看本人的），只换日期：这个月之前、之后各查一次。"""
        from unittest import mock
        seen = []
        older = [Row(name="PI-6", doc_date="2026-06-03", grand_total=100, system_no="PE-6", supplier_name="S",
                     ledger_reason="", ledger_job=None),
                 Row(name="PI-7", doc_date="2026-06-20", grand_total=100, system_no="PE-7", supplier_name="S",
                     ledger_reason="", ledger_job=None),
                 Row(name="PI-8", doc_date="2026-05-02", grand_total=100, system_no="PE-8", supplier_name="S",
                     ledger_reason="", ledger_job=None)]
        newer = [Row(name="PI-9", doc_date="2026-11-01", grand_total=100, system_no="PE-9", supplier_name="S",
                     ledger_reason="", ledger_job=None)]

        def get_all(doctype, **kw):
            seen.append(kw["filters"])
            return older if kw["filters"]["doc_date"][0] == "<" else newer

        with mock.patch.object(frappe.db, "sql_list", lambda query, values: ["PI-8"] if "ERP Line Serial" in query else [],
                               create=True), \
                mock.patch.object(self.operator, "_company_ok", lambda user, company: company == "CO-9"), \
                mock.patch.object(self.operator.guard, "has", lambda capability, user=None: capability == "purchase.write"), \
                mock.patch.object(self.operator.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {"owner": "a@x"}), \
                mock.patch.object(frappe, "get_all", get_all, create=True), \
                mock.patch.object(frappe, "session", types.SimpleNamespace(user="a@x"), create=True):
            self.assertEqual(self.operator.elsewhere("CO-9", "2026-10"),
                             [{"month": "2026-11", "count": 1}, {"month": "2026-06", "count": 2},
                              {"month": "2026-05", "count": 1}])  # PI-8 带按台号码：照样数，换到那个月会说明原因
            self.assertEqual(self.operator.elsewhere("CO-1", "2026-10"), [])  # 不是本人可见的公司
        self.assertEqual([f["doc_date"] for f in seen], [["<", "2026-10-01"], [">", "2026-10-31"]])
        self.assertTrue(all(f["company"] == "CO-9" and f["owner"] == "a@x" for f in seen))

    def test_a_document_with_unit_numbers_says_why_and_is_never_handed_in(self):
        """12-22 代录对照直写 G-07：带车架号 / 序列号的单代录录不了：预检说原因、不出题；直接交来也不排写账件，单子不动，别的照交。"""
        from unittest import mock
        from pearnly_core.express_operator import limits

        sent = []
        with mock.patch.object(frappe.db, "sql_list", lambda query, values: ["PI-2"] if "PI-2" in values[1] else [], create=True):
            found = self.run_precheck({"PI-1": {"payload": {"payload_version": 4}, "book": {"key": "BK"}},
                                       "PI-2": {"payload": {"payload_version": 17}, "book": {"key": "BK"}}})
            self.assertEqual((found["P:PI-1"]["state"], found["P:PI-2"]["state"]), ("ready", "blocked"))
            self.assertEqual((found["P:PI-2"]["reason"], "needed" in found["P:PI-2"]), (limits.SERIAL_UNITS, False))
            with mock.patch.object(self.operator.guard, "has", lambda capability, user=None: True), \
                    mock.patch.object(self.operator.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                    mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                    mock.patch.object(self.push, "release_operator", lambda doctype, name: sent.append(("release", name))), \
                    mock.patch.object(self.push, "send", lambda doctype, name, operator=None, **kw: sent.append(("send", name))
                                      or {"status": "sent"}), \
                    mock.patch.object(frappe.db, "commit", lambda: None, create=True):
                out = self.operator.submit("CO-1", ["P:PI-2", "P:PI-1"], {"id": "b1", "total": 2}, "")
        self.assertEqual(out[0], {"doc_id": "P:PI-2", "status": "failed", "reason": limits.SERIAL_UNITS})
        self.assertEqual(out[1]["status"], "sent")
        self.assertEqual(sent, [("release", "PI-1"), ("send", "PI-1")])

    def test_a_document_already_queued_elsewhere_is_not_offered(self):
        found = self.run_precheck({"PI-1": {"payload": {}, "book": {}}}, job="J9")
        self.assertEqual((found["P:PI-1"]["state"], found["P:PI-1"]["reason"]), ("blocked", "already_queued"))

    def test_the_answers_are_remembered_before_the_operator_gets_the_document(self):
        from unittest import mock
        from pearnly_erp_portal.express import api, choices

        calls = []
        needed = {"hold": E.CHOICE + ":item", "needed": [{"kind": "item", "subject": "x|bulb", "label": "LED 9W"}], "book": {}}
        with mock.patch.object(self.operator.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.operator.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                self.prepared(lambda doctype, name: needed), \
                mock.patch.object(api, "_options", lambda item, data: [{"code": C.NEW, "name": ""}]), \
                mock.patch.object(choices, "remember", lambda *args, **more: calls.append(("remember",) + args)), \
                mock.patch.object(self.push, "release_operator", lambda doctype, name: calls.append(("release", name))), \
                mock.patch.object(self.push, "send", lambda doctype, name, operator=None, **kw: calls.append(
                    ("send", name, operator["id"])) or {"status": "sent"}), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            out = self.operator.submit("CO-1", ["P:PI-1"], {"id": "b1", "total": 1}, "",
                                       {"P:PI-1": [{"kind": "item", "subject": "x|bulb", "value": C.NEW}]})
        self.assertEqual(out, [{"doc_id": "P:PI-1", "status": "sent", "reason": ""}])
        self.assertEqual([c[0] for c in calls], ["remember", "release", "send"])
        self.assertEqual(calls[0][1:4], ("CO-1", "item", "x|bulb"))
        with mock.patch.object(self.operator.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.operator.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                self.prepared(lambda doctype, name: needed), \
                mock.patch.object(api, "_options", lambda item, data: [{"code": "B9", "name": ""}]):
            with self.assertRaises(frappe.ValidationError):  # 不是这一项能选的值：不记、不交
                self.operator.submit("CO-1", ["P:PI-1"], {"id": "b1", "total": 1}, "",
                                     {"P:PI-1": [{"kind": "item", "subject": "x|bulb", "value": "ZZ"}]})

    def test_a_document_waiting_for_the_computer_goes_back_to_the_task_as_waiting(self):
        """线上 11-10（Cowork 代录同一类）：交单时主档还在读 / 没有电脑能写，写账准备停在「过一会儿自己会好」的原因
        （`RETRY_REASONS`）。交回共用层的是 waiting_for_cc（任务排着等电脑），不是「未完成」；别的停下照旧。「没有账套」不是等电脑
        （A 线 11-12 A9：如实报，不永远等）。"""
        from unittest import mock

        held = iter([{"status": "held", "reason": E.READING}, {"status": "held", "reason": E.NO_BOOK},
                     {"status": "held", "reason": E.WAREHOUSE_UNMAPPED}])
        with mock.patch.object(self.operator.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.operator.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                mock.patch.object(self.push, "release_operator", lambda doctype, name: None), \
                mock.patch.object(self.push, "send", lambda doctype, name, operator=None, **kw: next(held)):
            out = self.operator.submit("CO-1", ["P:PI-1", "P:PI-2", "P:PI-3"], {"id": "b1", "total": 3}, "", {})
        self.assertEqual([(row["status"], row["reason"]) for row in out],
                         [("waiting_for_cc", E.READING), ("held", E.NO_BOOK), ("held", E.WAREHOUSE_UNMAPPED)])

    def test_a_document_with_broken_data_fails_alone_and_the_others_are_still_handed_in(self):
        """12-04 真机：待录里一张 E9 修复前留下的旧坏单（数量存成 abc）算合计时抛 InvalidOperation，整次开始失败、同批的好单也
        交不出去。逐张隔离：坏的那张回滚、记错误日志、原因 read_failed，前后的好单照交。"""
        import decimal
        from unittest import mock

        def send(doctype, name, operator=None, **kw):
            if name == "PI-2":
                decimal.Decimal("abc")  # 同真机：数量 abc 算合计
            return {"status": "sent"}

        logged, rolled = [], []
        with mock.patch.object(self.operator.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.operator.guard, "scope_filters", lambda user=None: {}), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                mock.patch.object(self.push, "release_operator", lambda doctype, name: None), \
                mock.patch.object(self.push, "send", send), \
                mock.patch.object(frappe, "log_error", lambda **kw: logged.append(kw.get("title")), create=True), \
                mock.patch.object(frappe, "get_traceback", lambda *a, **k: "tb", create=True), \
                mock.patch.object(frappe, "clear_messages", lambda: None, create=True), \
                mock.patch.object(frappe.db, "rollback", lambda *a, **k: rolled.append(1), create=True):
            out = self.operator.submit("CO-1", ["P:PI-1", "P:PI-2", "P:PI-3"], {"id": "b1", "total": 3}, "", {})
        self.assertEqual([(row["doc_id"], row["status"], row["reason"]) for row in out],
                         [("P:PI-1", "sent", ""), ("P:PI-2", "failed", "read_failed"), ("P:PI-3", "sent", "")])
        self.assertEqual(len(logged), 1)
        self.assertIn("P:PI-2", logged[0])
        self.assertEqual(rolled, [1])

    def test_a_question_shared_by_several_documents_is_remembered_once_and_all_are_sent(self):
        """10-30 实机：三张同问「这家公司这一年用哪套账」，前端每张都带同一个答案；记下第一张后后面两张不再问，原来整批报
        「请求无效」，而第一张已经交出去了。改为不再问的项跳过，三张都交。"""
        from unittest import mock
        from pearnly_erp_portal.express import api, choices

        calls, remembered = [], set()
        ask = {"kind": "account_set", "subject": "year:2026-01-01", "label": "TEST"}

        def prepare(doctype, name):
            return {"book": {}} if ask["subject"] in remembered else {"hold": E.CHOICE + ":account_set", "needed": [ask], "book": {}}

        answer = [{"kind": "account_set", "subject": "year:2026-01-01", "value": "BK1"}]
        with mock.patch.object(self.operator.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.operator.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                self.prepared(prepare), \
                mock.patch.object(api, "_options", lambda item, data: [{"code": "BK1", "name": "TEST"}]), \
                mock.patch.object(choices, "remember", lambda company, kind, subject, *rest, **more: remembered.add(subject) or
                                  calls.append(("remember", subject))), \
                mock.patch.object(choices, "chosen", lambda company, kind, subject, book=None: "BK1" if subject in remembered else ""), \
                mock.patch.object(self.push, "release_operator", lambda doctype, name: None), \
                mock.patch.object(self.push, "send", lambda doctype, name, operator=None, **kw: calls.append(("send", name))
                                  or {"status": "sent"}), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            out = self.operator.submit("CO-1", ["P:PI-1", "P:PI-2", "P:PI-3"], {"id": "b1", "total": 3}, "",
                                       {f"P:PI-{i}": answer for i in (1, 2, 3)})
        self.assertEqual([row["status"] for row in out], ["sent"] * 3)
        self.assertEqual(calls, [("remember", "year:2026-01-01"), ("send", "PI-1"), ("send", "PI-2"), ("send", "PI-3")])

    def test_a_product_without_upload_or_regroup_says_unsupported(self):
        from pearnly_core.express_operator import products

        fake.STATE.hooks.pop(products.HOOK, None)
        self.assertEqual(products.intake("CO-1", "a.pdf", b"x", "k"), {"accepted": False, "code": "unsupported"})
        self.assertEqual(products.regroup("CO-1", "P:1", "sales"), {"ok": False, "reason": "unsupported"})

    def test_after_a_restart_the_site_says_where_each_document_stands(self):
        # CC 重启后恢复出来的任务以站点为准收尾：已写入 / 排着写账件 / 停住 / 没排或撤回 / 别家的单
        rows = {"PI-1": {"ledger_state": "written", "ledger_docnum": "RR0000005", "ledger_reason": "", "ledger_job": "J1",
                         "system_no": "PE-1", "supplier_name": "ISUZU"},
                "PI-2": {"ledger_state": "queued", "ledger_docnum": "", "ledger_reason": "", "ledger_job": "J2"},
                "PI-3": {"ledger_state": "held", "ledger_docnum": "", "ledger_reason": "express.warehouse_unmapped",
                         "ledger_job": None},
                "PI-4": {"ledger_state": None, "ledger_docnum": "", "ledger_reason": "", "ledger_job": None}}
        with mock.patch.object(self.operator.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(self.operator.guard, "scope_filters", lambda doctype=None, user=None, field="owner": {}), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-2" if name == "PI-5" else "CO-1"), \
                mock.patch.object(frappe.db, "get_value", lambda doctype, name, fields, as_dict=False:
                                  types.SimpleNamespace(**rows[name]), create=True):
            out = self.operator.status("CO-1", ["P:PI-1", "P:PI-2", "P:PI-3", "P:PI-4", "P:PI-5"])
            for waits, waiting, blocker in (({"J2": "P:PI-1"}, "held_before", {"doc_id": "P:PI-1", "ref": "PE-1", "party": "ISUZU"}),
                                            ({"J2": ""}, "account_busy", None), ({"J2": "P:PI-5"}, "account_busy", None), ({}, None, None)):
                # D-16：前面一张停在半路、Express 留着等人（写明是哪张）/ 人自己开着账套 / 占着的那张不是这家的
                with mock.patch.object(self.operator.jobs, "held_by_many", lambda names, waits=waits: waits):
                    row = self.operator.status("CO-1", ["P:PI-2"])[0]
                self.assertEqual((row["state"], row.get("waiting"), row.get("blocked_by")), ("queued", waiting, blocker))
        self.assertEqual([(r["state"], r["docnum"], r["reason"]) for r in out],
                         [("saved", "RR0000005", ""), ("queued", "", ""), ("not_done", "", "express.warehouse_unmapped"),
                          ("cancelled", "", ""), ("unknown", "", "")])
        # 单号与对方一起回（同 Cowork）：CC 重启后页面把单据写成「单号 · 对方」；没有单号的用单据名
        self.assertEqual([(r.get("ref"), r.get("party")) for r in out],
                         [("PE-1", "ISUZU"), ("PI-2", ""), ("PI-3", ""), ("PI-4", ""), (None, None)])
        from pearnly_core.express_operator import products

        fake.STATE.hooks.pop(products.HOOK, None)  # 没声明的产品：一律 unknown，页面照旧按排队显示、不收尾
        self.assertEqual([r["state"] for r in products.status("CO-1", ["P:1"])], ["unknown"])

    def test_a_product_without_a_precheck_treats_every_document_as_ready(self):
        from pearnly_core.express_operator import products

        fake.STATE.hooks.pop(products.HOOK, None)
        self.assertEqual(products.precheck("CO-1", ["P:1", "S:2"]),
                         {"documents": [{"doc_id": "P:1", "state": "ready"}, {"doc_id": "S:2", "state": "ready"}]})


class PosDayExits(PushModule):
    """B3b 验收复核（主会话 10-26）：收银日汇总 / 退货单停住（定不了、跨年、原单是手工处理的、电脑转人工）不能永远卡着：
    「再写一次」按此刻内容重新准备，「已在 Express 手工处理」标 handled、撤掉挂着的写账件；没停住的单不给这两个出口。"""

    def run_exit(self, action, row, job=None, reason="ปิดใน Express แล้ว", now=None):
        """``now``：加锁再读时单上的值，默认和页面看到的一样。结果里的 ``self.seen`` 是接口回的。"""
        import types
        from unittest import mock

        utils = sys.modules["frappe.utils"]
        for name, value in (("now", lambda: "2026-10-24 00:00:00"), ("flt", lambda v, *a: float(v or 0)),
                            ("cint", lambda v: int(v or 0)), ("getdate", lambda v=None: v), ("add_days", lambda d, n: d)):
            setattr(utils, name, getattr(utils, name, value))
        from pearnly_erp_portal.express import api
        writes, cancelled, sent, comments = {}, [], [], []
        self.comments = comments
        doc = types.SimpleNamespace(name="PDS-1", company="CO-1", ledger_job="J1" if job else None, ledger_void_state=None,
                                    get=lambda key: None, **row)
        with mock.patch.object(api, "_document", lambda doctype, name, write=False: doc), \
                mock.patch.object(api, "_view", lambda doctype, row: {"view": 1}), \
                mock.patch.object(frappe.db, "get_value", lambda kind, *a, _real=frappe.db.get_value, **k: {"ledger_state": doc.ledger_state, "ledger_job": doc.ledger_job, **(now or {})}
                                  if kind == "ERP POS Day Summary" else _real(kind, *a, **k)), \
                mock.patch.object(frappe.db, "rollback", lambda: None, create=True), \
                mock.patch.object(api.jobs, "find_by_name", lambda name: job), \
                mock.patch.object(api.jobs, "cancel", lambda name, reason: cancelled.append((name, reason))), \
                mock.patch.object(api.push, "send", lambda doctype, name: sent.append(name)), \
                mock.patch.object(frappe.db, "set_value", lambda doctype, name, values, update_modified=False:
                                  writes.update(values), create=True), \
                mock.patch.object(frappe, "get_doc", lambda doctype, name: types.SimpleNamespace(
                    add_comment=lambda kind, text: comments.append((kind, text))), create=True), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            self.seen = getattr(api, action)("ERP POS Day Summary", "PDS-1", **({"reason": reason} if action == "mark_handled" else {}))
        return writes, cancelled, sent

    def test_a_held_summary_can_be_retried_or_marked_handled(self):
        writes, cancelled, sent = self.run_exit("retry", {"ledger_state": "held"})
        self.assertEqual((writes["ledger_state"], sent), ("queued", ["PDS-1"]))  # 按此刻内容重新准备
        writes, cancelled, sent = self.run_exit("mark_handled", {"ledger_state": "held"})
        self.assertEqual((writes["ledger_state"], writes["ledger_job"], cancelled, sent), ("handled", None, [], []))
        self.assertEqual(self.comments, [("Comment", "express.state.handled: ปิดใน Express แล้ว")])  # 时间线留一条：谁、何时、原因
        with self.assertRaises(Exception):
            self.run_exit("mark_handled", {"ledger_state": "held"}, reason="  ")  # 不写原因不能标
        cancelled_job = {"job": "J0", "status": "cancelled", "reason": "replaced"}
        writes, _cancelled, sent = self.run_exit("retry", {"ledger_state": "failed"}, cancelled_job)
        self.assertEqual((writes["ledger_state"], sent), ("queued", ["PDS-1"]))  # 写账件已撤销的失败单也能再写一次
        job = {"job": "J1", "status": "manual", "reason": "x"}
        writes, cancelled, _sent = self.run_exit("mark_handled", {"ledger_state": "queued"}, job)  # 电脑转了人工
        self.assertEqual((writes["ledger_state"], cancelled), ("handled", [("J1", "replaced")]))
        # 迟到写成转人工的（单据记着写成的那件，11-28 ④）、或记着已撤的件：没有要撤的，照标；不去撤写成 / 已撤的件（共用通道会拒）
        for job in ({"job": "J1", "status": "success", "reason": ""}, {"job": "J1", "status": "cancelled", "reason": "replaced"}):
            writes, cancelled, _sent = self.run_exit(
                "mark_handled", {"ledger_state": "held", "ledger_reason": E.MOVED_DURING_WRITE}, job)
            self.assertEqual((writes["ledger_state"], writes["ledger_job"], cancelled), ("handled", None, []), job["status"])

    def test_a_summary_that_is_not_stuck_gets_no_exit(self):
        for row, job in (({"ledger_state": "written"}, None), ({"ledger_state": "queued"}, {"job": "J1", "status": "leased"})):
            self.assertEqual((self.run_exit("mark_handled", row, job), self.seen), (({}, [], []), {"view": 1, "late": True}))  # D-186：回此刻的样子，什么都没动

    def test_a_summary_queued_again_meanwhile_is_not_marked_handled(self):
        """看过之后每分钟那一轮又排上一件、或写成了：不盖成「已手工处理」。"""
        for now in ({"ledger_state": "queued", "ledger_job": "J2"}, {"ledger_state": "written", "ledger_job": "J2"}, {"ledger_state": "queued"}):
            self.assertEqual((self.run_exit("mark_handled", {"ledger_state": "held"}, now=now), self.seen, self.comments),
                             (({}, [], []), {"view": 1, "late": True}, []), now)


class WriterAtClaim(PushModule):
    """用户 11-17 定稿（两产品同一条，替代 11-16 排队时换人的 ``office_actor``）：写账件一律归开单人本人（收银日汇总的建单人是系统、
    只用手机的销售员、收款员也一样）；谁的电脑写在领单那一刻判（`cc_desktop.jobs`）。这里守产品那一半：能替写的人 = 签发有效、对这家公司
    有权限（:func:`push.may_write`）；状态（`push.writers_of`）把能替他写的电脑算进来，同事那台在线就不说离线 / 未连接。"""

    def peers(self, **devices_):
        import types
        return {name: types.SimpleNamespace(users=frozenset(users), online=online, payload_version=None, index_pending=None,
                                            targets=None) for name, (users, online) in devices_.items()}

    def patched(self, peers, reach, allowed):
        from contextlib import ExitStack
        from unittest import mock
        stack = ExitStack()
        for target in (self.push.jobs.devices, self.push.devices):
            stack.enter_context(mock.patch.object(target, "peers", lambda: peers))
        for target in (self.push.jobs.books, self.push.books):
            stack.enter_context(mock.patch.object(target, "reachers", lambda keys: reach))
        stack.enter_context(mock.patch.object(self.push.devices, "issuer_valid", lambda user: user != "gone@x"))
        stack.enter_context(mock.patch.object(self.push.companies, "allowed_companies", allowed))
        return stack

    def test_every_document_kind_stays_with_its_submitter(self):
        import types
        for owner in ("Administrator", "b@x", "col@x"):
            for doctype in (self.push.SALES, self.push.PURCHASE, self.push.STOCK, self.push.COUNT, self.push.POS_DAY):
                self.assertEqual(self.push.actor_of(doctype, types.SimpleNamespace(name="D-1", owner=owner), "BK"), owner)
        text = (pathlib.Path(__file__).resolve().parents[1] / "apps/pearnly_erp_portal/pearnly_erp_portal/collection/push.py").read_text()
        self.assertIn("actor=doc.collector,", text)  # 收款：归收款员本人

    def test_who_may_stand_in_is_a_valid_member_of_that_company(self):
        with self.patched({}, {}, lambda user: ["CO-1"] if user != "other@x" else ["CO-9"]):
            self.assertTrue(self.push.may_write("a@x", "CO-1"))
            self.assertFalse(self.push.may_write("other@x", "CO-1"))  # 别家公司的人
            self.assertFalse(self.push.may_write("gone@x", "CO-1"))   # 签发失效（离职、不能连 CC）
            self.assertFalse(self.push.may_write("a@x", ""))

    def test_a_colleagues_computer_that_may_stand_in_counts_for_the_status(self):
        peers = self.peers(**{"PC-OFFICE": (["a@x"], True), "PC-OTHER-CO": (["z@y"], True)})
        reach = {"BK": ["PC-OFFICE"]}
        allowed = lambda user: ["CO-1"] if user != "z@y" else ["CO-9"]  # noqa: E731
        with self.patched(peers, reach, allowed):
            self.assertEqual(self.push.writers_of("b@x", "CO-1", "BK")["state"], "ok")  # 只用手机的 B：办公室 A 那台在线
            peers["PC-OFFICE"].online = False
            self.assertEqual(self.push.writers_of("b@x", "CO-1", "BK")["state"], "offline")  # 都关着：排队，谁先上线谁写
            peers["PC-OFFICE"].online = True
            reach["BK"] = []  # 能替写的电脑够不到这本账套
            self.assertEqual(self.push.writers_of("b@x", "CO-1", "BK")["state"], "unreachable")
        with self.patched(peers, {"BK": ["PC-OFFICE"]}, lambda user: []):  # 没有人对这家公司有权限：一台都不算
            self.assertEqual(self.push.writers_of("b@x", "CO-1", "BK")["state"], "missing")

    def test_a_job_pinned_to_a_computer_that_is_off_says_which_computer_it_waits_for(self):
        """11-25 两台电脑实测：领走后那台失联、收回时钉回它；同公司另一台在线时 writers 报 ok，页面只写「录入中」。现在排队原因先看
        钉住的那台（`jobs.waiting_computer`）：原因栏「express.waiting_computer:<电脑名>」，单据页 / 列表 / CC 对话 / LINE 写
        「等待电脑 · 名称」；没钉照旧按 writers。"""
        import types
        from unittest import mock
        from pearnly_erp_portal.express import contracts as E, pending
        row = types.SimpleNamespace(name="SD-1", owner="b@x", ledger_book="BK", ledger_job="J1", get=lambda key: "J1")
        peers = self.peers(**{"PC-OFFICE": (["a@x"], True)})
        with self.patched(peers, {"BK": ["PC-OFFICE"]}, lambda user: ["CO-1"]), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"):
            with mock.patch.object(self.push.jobs, "waiting_computer", lambda name: "DESKTOP-TEST02"):
                note = self.push._queued_note(self.push.SALES, row)
            self.assertEqual(note, "express.waiting_computer:DESKTOP-TEST02")
            with mock.patch.object(self.push.jobs, "waiting_computer", lambda name: None):
                self.assertEqual(self.push._queued_note(self.push.SALES, row), "")  # 没钉：办公室那台在线，照旧不写原因
            with mock.patch.object(self.push.jobs, "waiting_computer", lambda name: ""):
                self.assertEqual(self.push._queued_note(self.push.SALES, row), E.WAITING_COMPUTER)  # 钉着、名称取不到
        self.assertEqual(E.waiting_computer_of(note), "DESKTOP-TEST02")
        self.assertEqual(E.waiting_computer("  PC  of\nA "), "express.waiting_computer:PC of A")
        self.assertEqual(E.waiting_computer(""), E.WAITING_COMPUTER)
        self.assertEqual(E.waiting_computer_of(E.WAITING_COMPUTER), "")
        self.assertIsNone(E.waiting_computer_of(E.OFFLINE))
        self.assertIsNone(E.waiting_computer_of(""))
        odd = E.waiting_computer("PC:ห้องบัญชี | <b>&")                       # 名称里有冒号、竖线、尖括号：照存，只认前缀
        self.assertEqual(E.waiting_computer_of(odd), "PC:ห้องบัญชี | <b>&")
        self.assertEqual(pending.reason_label(E.QUEUED, odd), "Waiting for computer · PC:ห้องบัญชี | <b>&")
        self.assertEqual(pending.reason_label(E.QUEUED, E.WAITING_COMPUTER), "Waiting for computer")
        self.assertEqual(pending.reason_label(E.QUEUED, note), "Waiting for computer · DESKTOP-TEST02")
        self.assertEqual(E.ledger_word(E.QUEUED, note), "Entering")              # 状态词不变
        self.assertFalse(E.ledger_settled(E.QUEUED, note))                       # LINE 接着等
        desk = (pathlib.Path(__file__).resolve().parents[1]
                / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/transactions.js").read_text(encoding="utf-8")
        self.assertIn('const WAITING_COMPUTER = "express.waiting_computer";', desk)
        self.assertIn('if (text === WAITING_COMPUTER) return __("Waiting for computer");', desk)
        self.assertIn('__("Waiting for computer")', desk)
        self.assertIn("p.waiting_computer(reason)", desk)          # 列表悬浮
        self.assertIn('info.state === "queued" ? p.waiting_computer(info.reason)', desk)  # 单据页 Express 弹窗原因栏

    def test_waiting_for_computer_is_worded_exactly_as_the_cc_page_in_four_languages(self):
        """守门（主会话 11-25）：单据页 / 列表 / CC 对话 / LINE 的「等待电脑」是 ERP 服务端词条，CC 网页代录进度的是前端
        ``folderWaiting``——两套词条系统各一份，四语必须逐字相同，一边改了另一边要跟着改。"""
        import re
        root = pathlib.Path(__file__).resolve().parents[1]
        glossary = (root / "apps/pearnly_erp_portal/pearnly_erp_portal/i18n/messages.tsv").read_text(encoding="utf-8")
        header = glossary.splitlines()[0].split("\t")[:4]
        self.assertEqual(header, ["en", "zh", "th", "ja"])
        rows = [line.split("\t")[:4] for line in glossary.splitlines() if line.startswith("Waiting for computer\t")]
        self.assertEqual(len(rows), 1)
        server = dict(zip(header, rows[0]))
        page = (root / "frontend/assistant/src/i18n.ts").read_text(encoding="utf-8")
        # 前端四个语言块的顺序：en、zh、th、ja（每块各一句 folderWaiting）
        front = re.findall(r'folderWaiting: "([^"]*)"', page)
        self.assertEqual(len(front), 4)
        self.assertEqual(dict(zip(["en", "zh", "th", "ja"], front)), server)
        for lang, word in server.items():
            csv = (root / f"apps/pearnly_erp_portal/pearnly_erp_portal/translations/{lang}.csv").read_text(encoding="utf-8")
            with self.subTest(lang=lang):
                self.assertIn(f"Waiting for computer,{word}", csv)                 # 翻译包按术语表生成过

    def test_a_collectors_job_is_written_by_the_office_computer_while_hers_is_off(self):
        # 11-13 的 not_yours（收款员自己的电脑关着就只等她的）按 11-17 定稿作废：办公室同事那台在线就由它写
        peers = self.peers(**{"PC-COL": (["col@x"], False), "PC-OFFICE": (["office@x"], True)})
        with self.patched(peers, {"BK": ["PC-COL", "PC-OFFICE"]}, lambda user: ["CO-1"]):
            self.assertEqual(self.push.writers_of("col@x", "CO-1", "BK")["state"], "ok")
            self.assertEqual(self.push.jobs.writers("col@x", "BK")["state"], "offline")  # 不给替写资格时只算她自己的


class LinkParty(PushModule):
    """写进 Express 后把单上随手建的对方档挂上电脑实际用的码（10-24 验收：同步回来又多一条、还对各家公司都可见）。"""

    def setUp(self):
        super().setUp()
        self.docs = fake.STATE.db.table("ERP Sales Document")
        self.parties = fake.STATE.db.table("ERP Customer")

    def test_a_new_customer_takes_the_code_the_computer_used(self):
        self.parties["CUS-1"] = {"name": "CUS-1", "customer_name": "ประกิจ", "express_company": "CO-1", "is_active": 1}
        self.docs["SD-1"] = {"name": "SD-1", "customer": "CUS-1", "company": "CO-1"}
        self.push.link_party("ERP Sales Document", "SD-1", "CO-1", "ป001")
        self.assertEqual((self.parties["CUS-1"]["express_company"], self.parties["CUS-1"]["express_code"]), ("CO-1", "ป001"))

    def test_a_chosen_existing_record_takes_over_and_the_throwaway_is_retired(self):
        self.parties["CUS-1"] = {"name": "CUS-1", "customer_name": "สันติชัย.", "express_company": "CO-1", "is_active": 1}
        self.parties["CUS-9"] = {"name": "CUS-9", "customer_name": "สันติชัย", "express_company": "CO-1",
                                 "express_code": "CPMMMM338", "is_active": 1}
        self.docs["SD-1"] = {"name": "SD-1", "customer": "CUS-1", "company": "CO-1"}
        self.push.link_party("ERP Sales Document", "SD-1", "CO-1", "CPMMMM338")
        self.assertEqual((self.docs["SD-1"]["customer"], self.parties["CUS-1"]["is_active"]), ("CUS-9", 0))

    def test_a_record_of_the_other_ledger_with_the_same_code_is_not_the_one(self):
        """换过账本：回执带回的编码与旧账本同步来的某档相同，单据不改指它；手建的那条挂上编码并记来源（12-27 D-139）。"""
        self.parties["CUS-1"] = {"name": "CUS-1", "customer_name": "ก", "express_company": "CO-1", "is_active": 1}
        self.parties["CUS-9"] = {"name": "CUS-9", "customer_name": "ข", "express_company": "CO-1", "express_code": "S001", "ledger": "mrerp",
                                 "is_active": 1}
        self.docs["SD-1"] = {"name": "SD-1", "customer": "CUS-1", "company": "CO-1"}
        self.push.link_party("ERP Sales Document", "SD-1", "CO-1", "S001")
        self.assertEqual((self.docs["SD-1"]["customer"], self.parties["CUS-1"]["express_code"], self.parties["CUS-1"]["ledger"]),
                         ("CUS-1", "S001", "express"))

    def test_a_record_of_the_other_book_with_the_same_code_is_not_the_one(self):
        """D-257：一家公司几本账套，写成的那本里 S001 是另一家：单据不改指它，手建的那条挂上编码并记是哪一本的；同一家的照旧改指。"""
        for name, moved in (("ข", False), ("ก", True)):
            with self.subTest(name=name), mock.patch.object(self.push.book_codes, "several", lambda row: True):
                self.parties["CUS-1"] = {"name": "CUS-1", "customer_name": "ก", "express_company": "CO-1", "is_active": 1}
                self.parties["CUS-9"] = {"name": "CUS-9", "customer_name": name, "express_company": "CO-1", "express_code": "S001", "is_active": 1}
                self.docs["SD-1"] = {"name": "SD-1", "customer": "CUS-1", "company": "CO-1"}
                self.push.link_party("ERP Sales Document", "SD-1", "CO-1", "S001", "express", "k-there")
                self.assertEqual(self.docs["SD-1"]["customer"], "CUS-9" if moved else "CUS-1")
                self.assertEqual((self.parties["CUS-1"].get("express_code"), self.parties["CUS-1"].get("express_claimed_from")),
                                 (None, None) if moved else ("S001", "k-there"))

    def test_the_code_of_the_other_ledger_is_not_sent(self):
        """单上挂的档是从另一种账本同步来的：编码不交，两个方向同一条；没记来源的照旧交（12-27 D-139）。"""
        for doctype, title in ((self.push.SALES, "customer_name"), (self.push.PURCHASE, "supplier_name")):
            for origin, now, sent in (("express", "mrerp", ""), ("mrerp", "express", ""), ("mrerp", "mrerp", "S001"), ("express", "express", "S001"),
                                      ("", "mrerp", "S001"), (None, "express", "S001")):
                row = {"express_code": "S001", "ledger": origin, title: "ก", "tax_id": "0105536000315"}
                found = self.push.party_of(doctype, row, "ก", ledger=now)
                self.assertEqual((found["code"], found.get("code_tax")), (sent, "0105536000315" if sent else None), (doctype, origin, now))

    def test_answers_given_before_the_ledger_changed_do_not_count(self):
        """「选过的对方」按公司记、不分账本：换账本以前答的不算（12-27 D-139）；换之后答的、没换过账本的照旧。"""
        from pearnly_erp_portal.express import choices
        table, company = fake.STATE.db.table(choices.CHOICE), fake.STATE.db.table("ERP Company")["CO-1"]
        for subject, at in (("purchase|name:a|00000|a", "2026-09-30 00:00:00"), ("purchase|name:b|00000|b", "2026-10-02 00:00:00")):
            name = choices._name("CO-1", "party", subject)
            table[name] = {"name": name, "company": "CO-1", "kind": "party", "subject": subject, "value": "S001", "modified": at}
        subjects = [row["subject"] for row in table.values()]
        for state, kept in (({}, subjects), ({"mrerp_connection": "C1"}, subjects[1:]),
                            ({"express_enabled": 0, "mrerp_enabled": 1, "mrerp_linked_at": "2026-10-01 00:00:00"}, subjects[1:])):
            company.update(state)
            self.assertEqual({key for key, value in choices.chosen_many("CO-1", "party", subjects, "").items() if value}, set(kept), state)
            self.assertEqual(set(choices.remembered("CO-1", "").get("party") or {}), set(kept), state)
            self.assertEqual([subject for subject in subjects if choices.chosen("CO-1", "party", subject, "")], list(kept), state)

    def test_reconnecting_the_same_ledger_keeps_the_answers(self):
        """D-147：断开再连同一本账，接上时刻重记，答过的对方照旧算数（MR.ERP、Express 同一条）；真换成另一种账本的不算，换回来又算。"""
        from pearnly_erp_portal.express import choices
        company = fake.STATE.db.table("ERP Company")["CO-1"]
        subject, other = "purchase|name:a|00000|a", "purchase|name:b|00000|b"
        table = fake.STATE.db.table(choices.CHOICE)
        off = {"express_enabled": 0, "express_linked_at": None, "mrerp_enabled": 0, "mrerp_linked_at": None, "mrerp_connection": "C1"}

        def seen(key=subject):
            return (choices.chosen("CO-1", "party", key, ""), choices.chosen_many("CO-1", "party", [key], "")[key],
                    (choices.remembered("CO-1", "").get("party") or {}).get(key, ""))

        for now, back in (({"mrerp_enabled": 1}, "mrerp_linked_at"), ({"express_enabled": 1}, "express_linked_at")):
            other_one = {"express_enabled": 1} if back == "mrerp_linked_at" else {"mrerp_enabled": 1}
            table.clear()
            company.update({**off, **now, back: "2026-10-01 00:00:00"})
            choices.remember("CO-1", "party", subject, "S001", book="")
            table[choices._name("CO-1", "party", subject)]["modified"] = "2026-10-02 00:00:00"
            company.update({**off, **now, back: "2026-10-20 00:00:00"})  # 断开、过几天又连上同一本
            self.assertEqual(seen(), ("S001",) * 3, back)
            company.update({**off, **other_one, "express_linked_at": "2026-10-25 00:00:00", "mrerp_linked_at": "2026-10-25 00:00:00"})
            self.assertEqual(seen(), ("",) * 3, back)
            choices.remember("CO-1", "party", other, "S009", book="")
            company.update({**off, **now, back: "2026-10-30 00:00:00"})
            self.assertEqual((seen(), seen(other)), (("S001",) * 3, ("",) * 3), back)

    def test_the_code_made_for_a_new_party_belongs_to_the_ledger_that_made_it(self):
        """「新建」写成后换成实际编码（`choices.replace`）：记成写它的那本账的。"""
        from pearnly_erp_portal.express import choices
        company = fake.STATE.db.table("ERP Company")["CO-1"]
        company.update({"express_enabled": 0, "mrerp_enabled": 1, "mrerp_connection": "C1", "mrerp_linked_at": "2026-10-01 00:00:00"})
        subject = "purchase|name:a|00000|a"
        name = choices._name("CO-1", "party", subject)
        fake.STATE.db.table(choices.CHOICE)[name] = {"name": name, "company": "CO-1", "kind": "party", "subject": subject, "value": C.NEW,
                                                     "ledger": "express", "modified": "2026-09-01 00:00:00"}
        self.assertFalse(choices.replace("CO-1", "party", subject, C.NEW, "V-7", "mrerp", ""))   # 另一种账本名下答的「新建」：不是它写的
        rows = fake.STATE.db.table(choices.CHOICE)
        for ledger in ("mrerp", None):                                                       # 没记账本的旧答案照改
            rows[name].update(value=C.NEW, ledger=ledger)
            self.assertTrue(choices.replace("CO-1", "party", subject, C.NEW, "V-7", "mrerp", ""))
            self.assertEqual((choices.chosen("CO-1", "party", subject, ""), rows[name]["ledger"]), ("V-7", "mrerp"))

    def test_a_receipt_that_comes_after_the_company_changed_its_ledger(self):
        """D-170：写的时候接着一种账本，写成的回执到时公司已换成另一种：「新建」换成的编码记在写成的那种名下，新账本里照旧要答；
        随单新建的对方档不挂那个编码。两个方向。"""
        from pearnly_erp_portal.express import choices
        company = fake.STATE.db.table("ERP Company")["CO-1"]
        rows, subject = fake.STATE.db.table(choices.CHOICE), "sales|name:a|00000|a"
        name = choices._name("CO-1", "party", subject)
        for wrote, now in (("express", "mrerp"), ("mrerp", "express")):
            company.update({"express_enabled": int(now == "express"), "mrerp_enabled": int(now == "mrerp"), "mrerp_connection": "C1",
                            "mrerp_linked_at": "2026-10-01 00:00:00", "express_linked_at": "2026-10-01 00:00:00"})
            rows[name] = {"name": name, "company": "CO-1", "kind": "party", "subject": subject, "value": C.NEW, "ledger": wrote, "modified": "2026-10-20 00:00:00"}
            self.parties["CUS-1"] = {"name": "CUS-1", "customer_name": "a", "express_company": "CO-1", "is_active": 1}
            self.docs["SD-1"] = {"name": "SD-1", "customer": "CUS-1", "company": "CO-1"}
            with mock.patch.object(self.push.mrerp_push, "handles", lambda _company: now == "mrerp"):
                self.assertTrue(choices.replace("CO-1", "party", subject, C.NEW, "V-7", wrote, ""))
                self.push.link_party("ERP Sales Document", "SD-1", "CO-1", "V-7", wrote)
                with mock.patch.object(self.push, "_product_lines", side_effect=AssertionError("must not link")):
                    self.push.link_products("ERP Sales Document", "SD-1", "CO-1", [{"seq": 1, "code": "P1", "name": "x"}], (), wrote)
            self.assertEqual((rows[name]["value"], rows[name]["ledger"], choices.chosen("CO-1", "party", subject, "")), ("V-7", wrote, ""), wrote)
            self.assertFalse(self.parties["CUS-1"].get("express_code"), wrote)

    def test_a_receipt_after_only_disconnecting_still_leaves_its_code(self):
        """D-170：只断开、还没接别的（之后会接回同一本）：晚到的回执照挂，记在写成的那种账本名下，接回来不另建同名的。两个方向。"""
        company = fake.STATE.db.table("ERP Company")["CO-1"]
        company.update({"express_enabled": 0, "mrerp_enabled": 0, "mrerp_connection": "C1"})
        for wrote in ("mrerp", "express"):
            self.parties["CUS-1"] = {"name": "CUS-1", "customer_name": "a", "express_company": "CO-1", "is_active": 1}
            self.docs["SD-1"] = {"name": "SD-1", "customer": "CUS-1", "company": "CO-1"}
            self.push.link_party("ERP Sales Document", "SD-1", "CO-1", "V-7", wrote)
            self.assertEqual((self.parties["CUS-1"]["express_code"], self.parties["CUS-1"]["ledger"]), ("V-7", wrote))

    def test_an_answer_that_meets_someone_elses_keeps_the_ledger_it_was_given_for(self):
        """两人同一刻答同一题（后到的改成它的值，`transaction.keyed`）与「答案带账本种类」（D-147）、晚到的回执（D-170）合在一起：后到的那份
        也记着答时接的账本，换账本以前那张单的回执改不动它。"""
        from pearnly_erp_portal.express import choices
        company = fake.STATE.db.table("ERP Company")["CO-1"]
        company.update({"express_enabled": 0, "mrerp_enabled": 1, "mrerp_connection": "C1", "mrerp_linked_at": "2026-10-01 00:00:00"})
        rows, subject = fake.STATE.db.table(choices.CHOICE), "purchase|name:b|00000|b"
        name = choices._name("CO-1", "party", subject)

        def beaten(change):
            # 先到的那份（换账本以前答的）刚提交：第一次新建撞上，退回这一步按已有的改
            rows[name] = {"name": name, "company": "CO-1", "kind": "party", "subject": subject, "value": "S-1", "ledger": "express",
                          "modified": "2026-09-01 00:00:00"}
            return change(True)

        with mock.patch.object(choices.keyed, "write", beaten):
            choices.remember("CO-1", "party", subject, C.NEW, book="")
        self.assertEqual((rows[name]["value"], rows[name]["ledger"]), (C.NEW, "mrerp"))
        self.assertFalse(choices.replace("CO-1", "party", subject, C.NEW, "V-9", "express", ""))
        self.assertEqual(choices.chosen("CO-1", "party", subject, ""), C.NEW)
        self.assertTrue(choices.replace("CO-1", "party", subject, C.NEW, "PG-9", "mrerp", ""))

    def test_a_local_record_other_companies_use_stays_shared(self):
        self.parties["CUS-1"] = {"name": "CUS-1", "customer_name": "เงินสด", "is_active": 1}
        self.docs["SD-1"] = {"name": "SD-1", "customer": "CUS-1", "company": "CO-1"}
        self.docs["SD-2"] = {"name": "SD-2", "customer": "CUS-1", "company": "CO-2"}
        self.push.link_party("ERP Sales Document", "SD-1", "CO-1", "C01")
        self.assertFalse(self.parties["CUS-1"].get("express_code"))

class LinkProducts(PushModule):
    """写进 Express 后把随单自动建的本地商品挂上电脑实际用的存货码（10-24：几家公司的租户同步按新码又建一条同名档）。"""

    def setUp(self):
        super().setUp()
        self.products = fake.STATE.db.table("ERP Product")
        self.lines = fake.STATE.db.table("Purchase Line")
        self.products["PRD-1"] = {"name": "PRD-1", "product_name": "น้ำแข็งก้อน", "is_active": 1}
        self.lines["L1"] = {"name": "L1", "parent": "PUR-1", "parenttype": "Purchase Document", "idx": 1,
                            "product": None, "description": "ค่าขนส่ง"}
        self.lines["L2"] = {"name": "L2", "parent": "PUR-1", "parenttype": "Purchase Document", "idx": 2,
                            "product": "PRD-1", "description": "น้ำแข็งก้อน"}

    def link(self, codes, created=()):
        self.push.link_products("Purchase Document", "PUR-1", "CO-1", codes, created)
        return self.products["PRD-1"].get("express_company"), self.products["PRD-1"].get("express_code")

    def test_the_new_local_product_takes_the_code_the_computer_made(self):
        self.assertEqual(self.link([{"seq": 1, "name": "ค่าขนส่ง", "code": "5330-02"},
                                    {"seq": 2, "name": "น้ำแข็งก้อน", "code": "ST-0099"}]), ("CO-1", "ST-0099"))
        # 电脑按库存行建的存货：码与「是库存品」一起挂，下一张单照旧是库存行（12-14 拼车 C2-P2：只挂码时第二张被当成费用品问科目）
        self.assertEqual(self.products["PRD-1"].get("express_stock"), 1)

    def test_an_operator_code_is_matched_by_the_items_own_name_too(self):
        """代录回执没有行序号；几本账套的公司行上写的可能是 ERP 物料的名称，不是票面的（D-257）。"""
        self.lines["L2"]["description"] = "ค่าของตามบิล"
        self.assertEqual(self.link([{"name": "น้ำแข็งก้อน", "code": "ST-0099"}]), ("CO-1", "ST-0099"))

    def test_a_code_made_in_one_of_several_books_says_which(self):
        for several in (True, False):
            with self.subTest(several=several), mock.patch.object(self.push.book_codes, "several", lambda row: several):
                self.products["PRD-1"] = {"name": "PRD-1", "product_name": "น้ำแข็งก้อน", "is_active": 1}
                self.push.link_products("Purchase Document", "PUR-1", "CO-1", [{"seq": 2, "name": "น้ำแข็งก้อน", "code": "ST-0099"}], (), "express", "k-there")
                self.assertEqual((self.products["PRD-1"]["express_code"], self.products["PRD-1"].get("express_claimed_from")),
                                 ("ST-0099", "k-there" if several else None))

    def test_a_code_already_mapped_stays_and_the_line_points_at_it(self):
        """写进的是 ERP 早有的那件：编码留在它身上，这一行改指它，随单新建的停用（12-30）。"""
        self.products["PRD-9"] = {"name": "PRD-9", "product_name": "น้ำแข็ง", "express_company": "CO-1",
                                  "express_code": "ST-0099", "is_active": 1}
        queued = []
        with mock.patch.object(sys.modules["frappe"], "enqueue", lambda method, **given: queued.append((method, given["gone"], given["stays"])), create=True):
            self.assertIsNone(self.link([{"seq": 2, "name": "น้ำแข็งก้อน", "code": "ST-0099"}])[1])
        self.assertEqual((self.lines["L2"]["product"], self.products["PRD-1"]["is_active"], self.products["PRD-9"]["express_code"]), ("PRD-9", 0, "ST-0099"))
        self.assertEqual(queued, [("pearnly_erp_portal.products.stock_card.merged", "PRD-1", "PRD-9")])  # 图由后台带过去（01-02）

    def test_other_documents_of_the_same_company_do_not_keep_the_code_away(self):
        """第一张写成之前同一家公司已经用这件新物料开了几张单（采购、销售、收银、出入库都算）：随单新建出来的照样挂码；别家公司用过的
        各家共用，不挂（12-24 D-71：原来只认「只被这一张单用过」的，主档同步又建一件同名的）。对到的是账套原有的存货时单位可能不同，
        别的单也用着就照旧不挂。"""
        table = fake.STATE.db.table
        table("ERP Warehouse").update({"W1": {"name": "W1", "company": "CO-1"}, "W9": {"name": "W9", "company": "CO-2"}})
        codes = [{"seq": 2, "name": "น้ำแข็งก้อน", "code": "ST-0099"}]
        uses = {"Purchase Line": ("Purchase Document", "company", "CO-1", "CO-2"), "ERP Sales Document Line": ("ERP Sales Document", "company", "CO-1", "CO-2"),
                "ERP Sale Line": ("ERP Sale", "warehouse", "W1", "W9"), "ERP Stock Entry Line": ("ERP Stock Entry", "warehouse", "W1", "W9")}
        table("Purchase Document")["PUR-1"] = {"name": "PUR-1", "company": "CO-1"}
        for lines, (doctype, field, ours, theirs) in uses.items():
            for value, linked in ((ours, ("CO-1", "ST-0099")), (theirs, (None, None))):
                with self.subTest(lines=lines, value=value):
                    self.products["PRD-1"] = {"name": "PRD-1", "product_name": "น้ำแข็งก้อน", "is_active": 1}
                    table(doctype)["DOC-2"] = {"name": "DOC-2", field: value}
                    table(lines)["L9"] = {"name": "L9", "parent": "DOC-2", "parenttype": doctype, "idx": 1, "product": "PRD-1", "description": "น้ำแข็งก้อน"}
                    self.assertEqual(self.link(codes, {"ST-0099"}), linked)
                    table(lines).pop("L9")
                    table(doctype).pop("DOC-2")
        table("Purchase Document")["DOC-2"] = {"name": "DOC-2", "company": "CO-1"}
        table("Purchase Line")["L9"] = {"name": "L9", "parent": "DOC-2", "parenttype": "Purchase Document", "idx": 1, "product": "PRD-1", "description": "น้ำแข็งก้อน"}
        self.products["PRD-1"] = {"name": "PRD-1", "product_name": "น้ำแข็งก้อน", "is_active": 1}
        self.assertEqual(self.link(codes), (None, None))  # 账套原有的存货
        table("Purchase Line").pop("L9")
        for place in ("ERP Stock Movement", "ERP Stock Count Entry", "ERP Stock Count Item", "ERP Stock Opening"):
            for warehouse, linked in (("W1", ("CO-1", "ST-0099")), ("W9", (None, None))):
                with self.subTest(place=place, warehouse=warehouse):
                    self.products["PRD-1"] = {"name": "PRD-1", "product_name": "น้ำแข็งก้อน", "is_active": 1}
                    table(place)["U1"] = {"name": "U1", "product": "PRD-1", "warehouse": warehouse}
                    self.assertEqual(self.link(codes, {"ST-0099"}), linked)
                    table(place).pop("U1")

    def test_an_operator_code_without_a_line_number_is_matched_by_the_line_name(self):
        """代录回执只报随单新建的存货 {name, code}、没有序号（`common.written_codes`，11-16 验收）：按品名认，品名唯一的那一行才挂；
        同名两行挂着不同的物料认不准、不挂。"""
        self.assertEqual(self.link([{"name": "อื่น", "code": "ST-0099"}]), (None, None))
        self.assertEqual(self.link([{"name": "น้ำแข็งก้อน", "code": "ST-0099"}]), ("CO-1", "ST-0099"))
        self.products["PRD-1"].pop("express_code")
        self.products["PRD-1"].pop("express_company")
        self.lines["L3"] = {"name": "L3", "parent": "PUR-1", "parenttype": "Purchase Document", "idx": 3,
                            "product": "PRD-2", "description": "น้ำแข็งก้อน"}
        self.products["PRD-2"] = {"name": "PRD-2", "product_name": "น้ำแข็งก้อน", "is_active": 1}
        self.assertEqual(self.link([{"name": "น้ำแข็งก้อน", "code": "ST-0099"}]), (None, None))
        self.lines["L3"]["product"] = "PRD-1"   # 两行就是同一件（同名的只建一件，12-30）：认得准
        self.assertEqual(self.link([{"name": "น้ำแข็งก้อน", "code": "ST-0099"}]), ("CO-1", "ST-0099"))

    def test_a_name_the_ledger_cannot_spell_still_takes_its_code(self):
        """账本只写得下泰文码页的字、最多 50 个：回执里的品名是删过、截过的（中文整个没了）。按行序号对上，品名两边都换成账本的样子再比
        （12-24 预审：原来拿单据上的原文比，中日文品名永远挂不上码，主档同步另建一件同名的）。"""
        for printed, reported in (("日本酒", ""), ("สาเก 日本酒 720ml", "สาเก  720ml"), ("น" * 60, "น" * 50)):
            with self.subTest(printed=printed):
                self.products["PRD-1"] = {"name": "PRD-1", "product_name": printed, "is_active": 1}
                self.lines["L2"]["description"] = printed
                self.assertEqual(self.link([{"seq": 2, "name": reported, "code": "ST-0099"}]), ("CO-1", "ST-0099"))
        self.products["PRD-1"] = {"name": "PRD-1", "product_name": "日本酒", "is_active": 1}
        self.lines["L2"]["description"] = "日本酒"
        self.assertEqual(self.link([{"name": "", "code": "ST-0099"}]), (None, None))  # 代录回执没有序号、品名又没了：认不准，不挂
        self.assertEqual(self.link([{"name": "日本酒", "code": "ST-0099"}]), ("CO-1", "ST-0099"))  # MR.ERP 收得下原文：照原文认

    def test_two_names_the_ledger_spells_the_same_are_not_told_apart(self):
        self.lines["L1"].update(product="PRD-2", description="สาเก")
        self.products["PRD-2"] = {"name": "PRD-2", "product_name": "สาเก", "is_active": 1}
        self.products["PRD-1"]["product_name"] = self.lines["L2"]["description"] = "สาเก 日本酒"
        self.assertEqual(self.link([{"name": "สาเก", "code": "ST-0099"}]), (None, None))
        self.assertIsNone(self.products["PRD-2"].get("express_code"))

    def test_the_unit_someone_picked_goes_back_by_line_whatever_the_name_is(self):
        """人选的单位按行写回（写账件一行对单据一行）；写账件里的品名已去掉泰文码页写不下的字，不能拿它和单据原文比（12-24 预审）。"""
        from unittest import mock
        for printed, sent in (("日本酒", ""), ("สาเก 日本酒", "สาเก "), ("น้ำแข็งก้อน", "น้ำแข็งก้อน")):
            with self.subTest(printed=printed), \
                    mock.patch.object(self.push.contracts, "unit_names", lambda data: {"กล": "กล่อง"}), \
                    mock.patch.object(self.push.facts, "load", lambda key: {}), \
                    mock.patch.object(self.push.ticket_units, "default_unit", lambda: "ชิ้น"):
                self.products["PRD-1"] = {"name": "PRD-1", "product_name": printed, "base_unit": "ชิ้น", "unit": "", "is_active": 1}
                self.lines["L2"].update(description=printed, unit="")
                self.push.adopt_units("Purchase Document", "PUR-1", {"items": [{"name": "ค่าขนส่ง"}, {"name": sent, "unit_code": "กล"}]},
                                      {"key": "B"})
                self.assertEqual([self.products["PRD-1"]["unit"], self.products["PRD-1"]["base_unit"], self.lines["L2"]["unit"]],
                                 ["กล่อง"] * 3)

    def test_a_line_that_does_not_line_up_is_left_alone(self):
        self.assertEqual(self.link([{"seq": 2, "name": "อื่น", "code": "ST-0099"}]), (None, None))
        self.assertEqual(self.link([{"seq": 3, "name": "น้ำแข็งก้อน", "code": "ST-0099"}]), (None, None))
        self.assertEqual(self.link(None), (None, None))


    def test_stock_documents_count_and_pos_day_link_the_codes_the_computer_used(self):
        """多仓闭环 P3x：出入库单、盘点（按交给电脑的明细序号）、收银日汇总（按品名）写进去后同样挂码；这几种单只看这件商品有没有在
        别家公司的仓里动过库存（收银卖的本地商品必然被别的小票用过）。"""
        from unittest import mock
        fake.STATE.db.table("ERP Warehouse").update({"W1": {"name": "W1", "company": "CO-1"},
                                                     "W9": {"name": "W9", "company": "CO-2"}})
        moves = fake.STATE.db.table("ERP Stock Movement")
        lines = {"lines": [{"product": "PRD-2", "name": "ถ่าน"}, {"product": "PRD-1", "name": "น้ำแข็งก้อน"}]}
        codes = [{"seq": 2, "name": "น้ำแข็งก้อน", "code": "ST-0099"}]
        for doctype, patch in (("ERP Stock Entry", mock.patch.object(self.push.stock_entry, "document", lambda name, ref: lines)),
                               ("ERP Stock Count", mock.patch.object(self.push.stock_entry, "count_document", lambda name, ref: lines)),
                               ("ERP POS Day Summary", mock.patch.object(frappe.db, "sql", lambda *a, **k: [
                                   Row(product="PRD-1", product_name="น้ำแข็งก้อน")], create=True))):
            self.products["PRD-1"] = {"name": "PRD-1", "product_name": "น้ำแข็งก้อน", "is_active": 1}
            moves.clear()
            moves["M1"] = {"name": "M1", "product": "PRD-1", "warehouse": "W1"}  # 这家公司自己的仓里卖过：照挂
            with patch:
                self.push.link_products(doctype, "DOC-1", "CO-1", codes)
            self.assertEqual(self.products["PRD-1"].get("express_code"), "ST-0099", doctype)
            self.products["PRD-1"] = {"name": "PRD-1", "product_name": "น้ำแข็งก้อน", "is_active": 1}
            moves["M2"] = {"name": "M2", "product": "PRD-1", "warehouse": "W9"}  # 别家公司的仓也动过：各家共用，不挂
            with patch:
                self.push.link_products(doctype, "DOC-1", "CO-1", codes)
            self.assertIsNone(self.products["PRD-1"].get("express_code"), doctype)
        self.assertIsNone(self.push._product_lines("ERP Something", "X"))

    def test_a_product_made_for_this_company_without_a_code_takes_it(self):
        """接上时盘点里新建的物料已归这家公司（还没有码）：写进去后照样挂上电脑建的码；归别家公司的不动。"""
        self.products["PRD-1"]["express_company"] = "CO-1"
        self.assertEqual(self.link([{"seq": 2, "name": "น้ำแข็งก้อน", "code": "ST-0099"}]), ("CO-1", "ST-0099"))
        self.products["PRD-1"] = {"name": "PRD-1", "product_name": "น้ำแข็งก้อน", "express_company": "CO-2", "is_active": 1}
        self.assertEqual(self.link([{"seq": 2, "name": "น้ำแข็งก้อน", "code": "ST-0099"}]), ("CO-2", None))

class PurchaseFromOwnCompany(unittest.TestCase):
    """采购页上传本公司开出的单据拒收（用户 10-24「采购页上传收据拒收」）：卖方税号 = 本公司、分店相同或没印分店。"""

    def test_a_document_sold_by_this_company_is_not_a_purchase(self):
        from pearnly_erp_portal.recognition import checks
        ours = {"supplier_tax_id": "0105549038811", "supplier_branch_type": "branch", "supplier_branch_no": "1",
                "buyer_tax_id": "0105536080112"}
        self.assertTrue(checks.issued_by(ours, OWN_TAX))  # 本公司 00001 分店开给第三方：仍是本公司开出的（10-24 验收）
        self.assertTrue(checks.issued_by({**ours, "buyer_tax_id": ""}, OWN_TAX))  # 买方没税号的收据
        self.assertFalse(checks.issued_by({**ours, "buyer_tax_id": OWN_TAX}, OWN_TAX))  # 分店之间调拨：照常是进项
        self.assertFalse(checks.issued_by({**ours, "supplier_tax_id": SUPPLIER}, OWN_TAX))
        self.assertFalse(checks.issued_by(ours, ""))  # 公司没税号：判不出，不拒



class ServiceLinesTakeNoWarehouse(unittest.TestCase):
    """10-24 验收问题 22：多仓、没有收银台的公司开费用单，关联了服务物料的行提交报「请选择仓库」，表单上又没有仓库栏。
    服务 / 费用行不进出库，不取仓；货物行照旧按收银台 → 唯一仓 → 报错定仓。"""

    def test_a_service_line_with_a_product_needs_no_warehouse(self):
        from types import SimpleNamespace
        from unittest import mock

        from pearnly_erp_portal.inventory import positions

        product = SimpleNamespace(is_active=1)
        with mock.patch.object(positions.frappe.db, "get_value", return_value=product), \
                mock.patch.object(positions.warehouses, "receiving", side_effect=AssertionError("asked for a warehouse")):
            line = positions.prepare({"product": "PRD-68362", "item_type": "service", "qty": 1}, company="CO-42069")
        self.assertNotIn("warehouse", line)
        self.assertEqual(positions.saved({"product": "PRD-68362", "item_type": "service"}, company="CO-42069"),
                         {"warehouse": None})
        with mock.patch.object(positions.frappe.db, "get_value", return_value=product), \
                mock.patch.object(positions.warehouses, "receiving", return_value="WH-68368") as receiving:
            goods = positions.prepare({"product": "PRD-1", "item_type": "goods", "qty": 1}, company="CO-42069")
        self.assertEqual(goods["warehouse"], "WH-68368")
        receiving.assert_called_once()




class StockAlignment(MasterSync):
    """出入库第一期（10-25）：对齐目标算全部还没进 Express 的 ERP 变动；调整只到仓库（11-19）；Express 自己对不上的存货不抹、进差异清单。"""

    def test_pending_counts_only_moves_of_documents_started_after_the_link(self):
        """主会话 11-01（库存对齐统一口径）：只叠加开始时刻不早于接上时刻、还没写成的单；更早开始的一律不叠加，接上后 ERP 结存以
        Express 为准。原来接上前的出入库 / 盘点 / 小票永久叠加，采购 / 销售 / 期初却被覆盖（评估 4.a 反证 3）。"""
        import types
        sync = self.sync
        sync.stock.MOVEMENT = "ERP Stock Movement"
        since = "2026-10-20 00:00:00"
        sync.push.linked_at = lambda company: since if company == "CO-1" else None
        sync.push.VOIDED = "voided"
        before, after = "2026-10-19 10:00:00", "2026-10-21 10:00:00"
        moves = [
            # (ref_type, ref_id, product, warehouse, qty, 流水时刻)
            ("purchase", "PUR-1", "P1", "W1", 10, after),          # 采购单已写进 Express：不算
            ("purchase", "PUR-2", "P1", "W1", 4, after),           # 接上之后开始、排队中：算
            ("purchase", "PUR-F", "P1", "W1", 3, after),           # 接上之后开始、写失败：算（还没写成）
            ("purchase", "PUR-1ST", "P1", "W1", 100, before),      # 接上时刻就是它提交时记的、流水早一刹那：算（12-30）
            ("purchase", "PUR-1STF", "P1", "W1", 200, before),     # 同上，写失败了：算
            ("purchase", "PUR-CUT", "P1", "W1", 400, before),      # 断开前写失败、之后重新接上：不算（12-30 复审：原来一直多算）
            ("count", "SC-1ST", "P1", "W1", 1000, before),         # 盘点同一条规则
            ("count", "SC-CUT", "P1", "W1", 2000, before),
            ("purchase", "PUR-OLD", "P1", "W1", 8, after),         # 草稿接上前建、接上后提交：开始早于接上，不写也不算
            ("ERP Sales Document", "SD-1", "P1", "W1", -3, after),  # 销售记录停下：算
            ("stock_entry", "SE-1", "P1", "W2", 7, after),          # 出入库单排队中：算
            ("stock_entry", "SE-2", "P1", "W2", -4, after),         # 已写进 Express：不算
            ("stock_entry", "SE-3", "P1", "W2", -6, after),         # 已写进去、又在 Express 作废完：原单不算
            ("void", "SE-3", "P1", "W2", 6, after),                 # 它的冲销 Express 里也有了：不算（验收 10-25）
            ("stock_entry", "SE-4", "P1", "W2", -2, after),         # 已写进去、作废还在排队：原单不算
            ("void", "SE-4", "P1", "W2", 2, after),                 # 冲销 Express 里还没有：算
            ("stock_entry", "SE-OLD", "P1", "W2", 9, before),       # 接上前的出入库单：不算（原来永久叠加）
            ("stock_entry", "SE-OLD2", "P1", "W2", 11, after),      # 草稿接上前建、接上后提交：不算
            ("stock_entry", "SE-D", "P1", "W2", 12, after),         # 断开时撤下的（已断开）：不算
            ("count", "SC-1", "P1", "W1", -1, after),               # 排队中的盘点生成的单：算
            ("count", "SC-2", "P1", "W1", 2, after),                # 盘点已整份写进 Express：不算
            ("count", "SC-OLD", "P1", "W1", 5, before),             # 接上前过账的盘点：不算
            ("void", "PUR-1", "P1", "W1", -10, after),              # 采购写进去之后在 ERP 作废：以账本为准，不算（12-30 D-270，原来算）
            ("void", "PUR-OLD", "P1", "W1", -8, after),             # 接上前开始的单作废：原单不算，冲销也不算
            ("sale", "RCPT-1", "P1", "W1", -2, after),              # 接上之后卖、还没汇总：算
            ("refund", "RCPT-2", "P1", "W1", 1, after),
            ("sale", "RCPT-9", "P1", "W1", -5, after),              # 在已写进 Express 的日汇总里：不算（B3a）
            ("sale", "RCPT-OLD", "P1", "W1", -7, before),           # 接上前卖的：不算（原来永久叠加）
            ("sale", "RCPT-V", "P1", "W1", -4, after),              # 接上后卖、又作废：原单与冲销都算，正好抵消
            ("void", "RCPT-V", "P1", "W1", 4, after),
            (None, None, "P1", "W1", 5, after),                     # 没有来源（从不写进 Express）：接上之后的算
            (None, None, "P1", "W1", 30, before),                   # 接上前的：不算
            ("express_sync", None, "P1", "W1", 99, after),          # 同步调整本身：不算
            ("opening", "OP-1", "P1", "W1", 50, after),             # 期初：不算
            ("sale", "RCPT-3", "P2", "W1", -6, after),              # 不是这家公司 Express 来的品：不管
        ]
        docs = {
            "Purchase Document": [("PUR-1", "written", None), ("PUR-2", "queued", None), ("PUR-F", "failed", None),
                                  ("PUR-OLD", None, None), ("PUR-1ST", "queued", None, since), ("PUR-1STF", "failed", None, since),
                                  ("PUR-CUT", "failed", None, before)],
            "ERP Sales Document": [("SD-1", "held", None)],
            "ERP Stock Entry": [("SE-1", "queued", None), ("SE-2", "written", None), ("SE-3", "written", "voided"),
                                ("SE-4", "written", "queued"), ("SE-OLD", None, None), ("SE-OLD2", None, None),
                                ("SE-D", "detached", None)],
            "ERP Stock Count": [("STC-1", "queued", None), ("STC-2", "written", None), ("STC-OLD", None, None),
                                ("STC-1ST", "held", None, since), ("STC-CUT", "failed", None, before)],
        }
        count_entries = {"STC-1": ["SC-1"], "STC-2": ["SC-2"], "STC-OLD": ["SC-OLD"], "STC-1ST": ["SC-1ST"], "STC-CUT": ["SC-CUT"]}
        receipts = {"RCPT-1": (after, None), "RCPT-2": (after, None), "RCPT-9": (after, "written"),
                    "RCPT-OLD": (before, None), "RCPT-V": (after, None), "RCPT-3": (after, None)}

        def matches(value, condition):
            if isinstance(condition, list):
                op, wanted = condition
                return {"in": lambda: value in wanted, "not in": lambda: value not in wanted, "!=": lambda: value != wanted,
                        ">=": lambda: value >= wanted, "=": lambda: value == wanted}[op]()
            return value == condition

        def get_all(doctype, filters=None, fields=None, pluck=None, group_by=None, **kw):
            if doctype == "ERP Stock Movement":
                rows = [dict(zip(("ref_type", "ref_id", "product", "warehouse", "qty", "creation"), m)) for m in moves]
                for field, op, value in filters:
                    rows = [r for r in rows if r[field] is not None and matches(r[field], [op, value])]
                keys = [part.strip() for part in group_by.split(",")]
                out = {}
                for r in rows:
                    k = tuple(r[f] for f in keys)
                    out[k] = out.get(k, 0) + r["qty"]
                return [types.SimpleNamespace(**dict(zip(keys, k)), qty=v) for k, v in out.items()]
            if doctype == "ERP Stock Entry" and filters.get("ref_type") == "count":
                return [entry for count in filters["ref_id"][1] for entry in count_entries[count]]
            if doctype == "ERP Warehouse":
                return ["W1"]
            names = []
            for name, state, void_state, *queued in docs[doctype]:
                row = {"name": name, "ledger_queued_at": queued[0] if queued else None, "ledger_state": state or "", "ledger_void_state": void_state or "",
                       "company": "CO-1", "warehouse": "W1"}
                if all(matches(row[field], value) for field, value in filters.items()):
                    names.append(name if pluck else type("Row", (dict,), {"__getattr__": dict.get})(row))
            return names

        def sql(query, values=None, as_dict=False):
            self.assertIn("tabERP POS Day Summary", query)
            self.assertEqual((values["sales"], values["written"]), (("sale", "refund"), ("written", "mismatch", "handled")))
            out = {}
            for ref_type, ref_id, product, warehouse, qty, created in moves:
                sold = receipts.get(ref_id)
                if ref_type not in values["sales"] or not sold or sold[0] < values["since"] or created < values["since"] \
                        or (sold[1] or "") in values["written"] or product not in values["products"]:
                    continue
                out[(ref_id, product, warehouse)] = out.get((ref_id, product, warehouse), 0) + qty
            return [types.SimpleNamespace(ref_id=k[0], product=k[1], warehouse=k[2], qty=v) for k, v in out.items()]

        with mock.patch.object(sync.frappe, "get_all", side_effect=get_all), \
                mock.patch.object(sync.frappe.utils, "get_datetime", lambda value: value, create=True), \
                mock.patch.object(sync.frappe.db, "sql", side_effect=sql):
            pending = sync._pending("CO-1", {"ICE-01": "P1"}, {"01": "W1", "02": "W2"})
            self.assertEqual(sync._pending("CO-2", {"ICE-01": "P1"}, {"01": "W1"}), {})  # 没接上：不叠加
            self.assertEqual(sync._pending("CO-1", {"ICE-01": "P0"}, {"01": "W1", "02": "W2"}, {"P0": "ICE-01", "P1": "ICE-01"}), pending)  # 同码另一条身上的也算（D-260）
        self.assertEqual(pending, {("ICE-01", "01"): Decimal(4 + 3 - 3 - 1 - 2 + 1 - 4 + 4 + 5 + 100 + 200 + 1000),
                                   ("ICE-01", "02"): Decimal(7 + 2)})

    def test_express_own_mismatch_is_listed_and_not_aligned(self):
        sync = self.sync
        products = [{"code": "ICE-01", "name": "น้ำแข็ง", "kind": "stock", "balance": "12"},
                    {"code": "ICE-02", "name": "น้ำแข็งบด", "kind": "stock", "balance": "5"},
                    {"code": "FEE", "name": "ค่าส่ง", "kind": "non_stock", "balance": "3"},
                    {"code": "OLD", "name": "รุ่นเก่า", "kind": "stock"}]  # 旧版 CC 桌面版不交 balance：不核
        stock = [{"code": "ICE-01", "loccod": "01", "qty": "7"}, {"code": "ICE-01", "loccod": "02", "qty": "5"},
                 {"code": "ICE-02", "loccod": "01", "qty": "3"}, {"code": "OLD", "loccod": "01", "qty": "9"}]
        diffs = sync.stock_differences(products, stock)
        self.assertEqual(diffs, {"ICE-02": (Decimal(3), Decimal(5))})
        self.assertEqual(json.loads(sync._differences_json(products, diffs)),
                         [{"code": "ICE-02", "name": "น้ำแข็งบด", "locations": "3", "balance": "5"}])
        self.assertIsNone(sync._differences_json(products, {}))

    def test_adjustments_go_to_the_warehouse_only(self):
        """库存只到仓库（11-19 取消仓位）：对齐调整写到「物料 × 仓库」，不再找默认仓位 / 原仓位。"""
        import types
        sync = self.sync
        sync.stock.BALANCE = "ERP Stock Balance"
        calls = []

        def get_all(doctype, filters=None, fields=None, **kw):
            if doctype == sync.PRODUCT:
                self.assertNotIn("default_location", fields)
                return [] if filters.get("is_active") == 0 else [types.SimpleNamespace(name="P1", express_code="ICE-01", is_active=1)]
            self.assertNotIn("location", fields)
            return [types.SimpleNamespace(product="P1", warehouse="W1", qty_on_hand=2)]

        with mock.patch.object(sync.frappe, "get_all", side_effect=get_all), \
                mock.patch.object(sync, "_pending", return_value={}), \
                mock.patch.object(sync.stock_contracts, "ADJUST", "adjust", create=True), \
                mock.patch.object(sync.stock, "apply_movement", side_effect=lambda **kw: calls.append(kw), create=True):
            moved = sync._stock("CO-1", {"01": "W1"}, [{"code": "ICE-01", "loccod": "01", "qty": "5"}])
        self.assertEqual(moved, 1)
        self.assertEqual((calls[0]["product"], calls[0]["warehouse"], calls[0]["qty"]), ("P1", "W1", 3.0))
        self.assertNotIn("location", calls[0])
        self.assertFalse(hasattr(sync, "_place"))


class StockEntries(Base):
    """出入库第一期 B 段：出入库单 / 盘点调整 → Express 库存单（载荷 6，CC 桌面版 dbf_stock）。"""

    def setUp(self):
        super().setUp()
        import types
        utils = types.ModuleType("frappe.utils")
        utils.nowdate = lambda: "2026-10-24"
        utils.now_datetime = lambda: __import__("datetime").datetime(2026, 10, 24, 10, 0)  # MR.ERP 开着时每分钟巡检也调 `mrerp.push.poll`（要真时刻）
        import datetime as dt
        utils.getdate = lambda value: dt.date.fromisoformat(str(value)[:10])
        patcher = mock.patch.dict(sys.modules, {"frappe.utils": utils})
        patcher.start()
        self.addCleanup(patcher.stop)
        frappe.utils = utils
        from pearnly_erp_portal.express import stock_entry
        from pearnly_erp_portal.products import ticket_units
        patcher = mock.patch.object(ticket_units, "default_unit", lambda: "ชิ้น")  # 假 frappe 没有 get_meta
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stock = stock_entry

    def body(self, **override):
        body = {"ref": "SE-0001@20261020101010000000", "direction": "stock", "doctype": "OU", "date": "2026-10-20",
                "number": "IS2569-000001", "remark": "เบิกใช้ในสำนักงาน", "loccod": "01",
                "lines": [{"code": "ICE-01", "name": "น้ำแข็งแพ็ค", "qty": "2", "unit": "ถุง", "loccod": "02"}]}
        body.update(override)
        return body

    def test_kinds_and_what_is_not_written(self):
        kind, eligible = self.stock.kind, self.stock.eligible
        self.assertEqual(kind({"direction": "out"}), "OU")
        self.assertEqual(kind({"direction": "in"}), "JU")
        self.assertEqual(kind({"direction": "out", "ref_type": "count"}), "TK")
        self.assertEqual(kind({"direction": "transfer"}), "RL")
        self.assertTrue(eligible({"status": "submitted", "ref_type": None}))
        self.assertFalse(eligible({"status": "submitted", "ref_type": "purchase"}))  # 采购自动入库：采购单已写进去
        self.assertFalse(eligible({"status": "draft"}))
        self.assertEqual(self.stock.be_date("2026-10-20"), "691020")

    def test_a_ready_payload_names_the_book_the_lines_and_the_version(self):
        key = self.computer([book()])[0]
        self.masters(key)
        result = self.stock.prepare(self.body(), COMPANY, lambda company, chosen: self.reads.append(chosen["key"]))
        payload = result["payload"]
        self.assertEqual((payload["payload_version"], payload["direction"], payload["doctype"]), (6, "stock", "OU"))
        self.assertEqual((payload["docdate_be"], payload["ref_no"], payload["remark"]), ("691020", "IS2569-000001",
                                                                                         "เบิกใช้ในสำนักงาน"))
        self.assertEqual(payload["account_dir"], PATH)
        self.assertEqual(payload["account_set"], PATH)
        self.assertEqual(payload["items"], self.body()["lines"])
        self.assertTrue(payload["respect_period_lock"])
        self.assertEqual(result["book"]["key"], key)

    def test_the_department_goes_on_every_stock_document_and_a_transfer_needs_payload_29(self):
        key = self.computer([book()])[0]
        self.masters(key, departments=[{"code": "01", "name": "ขาย"}])
        got = lambda **extra: self.stock.prepare(self.body(**extra), COMPANY, lambda company, chosen: None)["payload"]  # noqa: E731
        for doctype in ("OU", "JU", "TK"):
            payload = got(doctype=doctype, department="01")
            self.assertEqual((payload["depcod"], payload["payload_version"]), ("01", 6))
        cleared = got(department="__none__")
        self.assertEqual((cleared.get("depcod"), cleared["depcod_none"], cleared["payload_version"]), (None, True, 6))
        self.assertFalse({"depcod", "depcod_none"} & set(got()))
        self.assertNotIn("depcod", got(department="99"), "这份账套里没有的不带")
        move = {"doctype": "RL", "loccod": "01", "to_loccod": "02"}
        payload = got(**move, department="01")
        self.assertEqual((payload["depcod"], payload["payload_version"]), ("01", 29))
        self.assertEqual(got(**move)["payload_version"], self.stock.TRANSFER_PAYLOAD_VERSION, "没选部门的调拨照旧，旧版也能写")
        self.assertEqual(got(**move, department="__none__")["payload_version"], self.stock.TRANSFER_PAYLOAD_VERSION)

    def test_holds_until_the_masters_are_read_and_asks_once_between_two_books(self):
        key = self.computer([book()])[0]
        from pearnly_core.cc_desktop import requests

        with mock.patch.object(requests, "waiting", lambda kind, book_key, **kw: None):
            result = self.stock.prepare(self.body(), COMPANY, lambda company, chosen: self.reads.append(chosen["key"]))
        self.assertEqual(result["hold"], E.READING)
        self.assertEqual(self.reads, [key])
        self.computer([book(), book(path=r"S:\2569\EXP69\69NIEX12", uid="vsn:9/9")])
        result = self.stock.prepare(self.body(), COMPANY, lambda company, chosen: None)
        self.assertEqual(result["hold"], E.CHOICE + ":" + choices.ACCOUNT_SET)

    def converted(self, rows, product=None, book_pack=False, count=False, **head):
        """物料按箱记，票面单位 → 几箱由 ``rows`` 给：``[(数量, 单位, 换算率)]``。回 ``(单, 问过单位的次数)``。"""
        import types
        from pearnly_erp_portal.products import ticket_units

        lines = [types.SimpleNamespace(product="P1", qty=qty, unit=unit, unit_cost=0, warehouse=None) for qty, unit, _factor in rows]
        factors = {unit: E.d(factor) for _qty, unit, factor in rows}
        Doc = type("Doc", (dict,), {"__getattr__": dict.get, "__setattr__": dict.__setitem__})
        doc = Doc(**{"direction": "out", "ref_type": None, "lines": lines, "warehouse": "W1", "posting_date": "2026-10-20",
                     "doc_no": "IS-1", "name": "SE-1", "reason": "", **head})
        values = {("ERP Product", "P1"): product or {"product_name": "Water", "express_code": "W-01", "base_unit": "กล่อง"},
                  ("ERP Warehouse", "W1"): "01"}
        asked = []
        with mock.patch.object(frappe, "get_doc", lambda doctype, name: doc, create=True), \
                mock.patch.object(frappe.db, "get_value", lambda doctype, name, fields=None, as_dict=False: values.get((doctype, name))), \
                mock.patch.object(frappe, "get_all", lambda doctype, **kw: [types.SimpleNamespace(name="SE-1", posting_date="2026-10-20")], create=True), \
                mock.patch.object(self.stock, "base_unit", lambda name, row, unit, **kw: ("กล่อง", factors[unit])), \
                mock.patch.object(self.stock, "company_of", lambda name: "CO-1"), \
                mock.patch.object(ticket_units, "book_pack", lambda name, unit: book_pack), \
                mock.patch.object(ticket_units, "sent_unit", lambda row, unit, *rest: asked.append(unit) or ""):
            return (self.stock.count_document if count else self.stock.document)("SE-1", "SE-1@x"), asked

    def test_a_quantity_express_cannot_hold_stops_the_stock_document(self):
        """D-97：出入库、调拨看每一行（换算率放得下也核换成的数）；调整与盘点看轧差后的合计；账本自己的包装不看。"""
        twelfth, key = E.d(1) / E.d(12), self.stock.UNFIT_KEY
        for rows, wanted in (([(24, "ชิ้น", twelfth)], None), ([(25, "ชิ้น", twelfth)], "1|25|ชิ้น|2.083333|กล่อง|Water"),
                             ([("3.5", "ชิ้น", "0.0625")], "1|3.5|ชิ้น|0.21875|กล่อง|Water")):
            body, _asked = self.converted(rows)
            self.assertEqual((body.get(key) or ":").partition(":")[2] or None, wanted, rows)
        self.assertNotIn(key, self.converted([("3.5", "ชิ้น", "0.0625")], book_pack=True)[0])
        split = [(-5, "ชิ้น", twelfth), (-7, "ชิ้น", twelfth)]
        body, _asked = self.converted(split, direction="adjust")
        self.assertEqual(([line["qty"] for line in body["lines"]], body.get(key)), (["-1"], None))
        body, _asked = self.converted([(-1, "ชิ้น", "0.083333"), (-23, "ชิ้น", "0.083333")], direction="adjust")  # 流水留六位的换算率
        self.assertEqual(([line["qty"] for line in body["lines"]], body.get(key)), (["-2"], None))
        body, _asked = self.converted([(-5, "ชิ้น", twelfth)], direction="adjust")
        self.assertTrue(body[key].endswith("|กล่อง|Water"))
        for rows, stops in (([(12, "ชิ้น", twelfth)], False), ([(1, "ชิ้น", twelfth)], True)):
            body, _asked = self.converted(rows, count=True, ref_type="count")
            self.assertEqual(key in body, stops, body)

    def test_an_answered_conversion_of_a_new_item_does_not_ask_its_unit_again(self):
        new = {"product_name": "Water", "express_code": "", "base_unit": "กล่อง"}
        body, asked = self.converted([(24, "ชิ้น", E.d(1) / E.d(12))], product=new)
        self.assertEqual((body["lines"][0]["unit"], body["lines"][0]["qty"], asked), ("กล่อง", "2", []))
        self.assertEqual(self.converted([(2, "กล่อง", 1)], product=new)[1], ["กล่อง"])

    def test_document_signs_count_issues_and_passes_the_cost_of_increases(self):
        import types
        lines = [types.SimpleNamespace(product="P1", qty=3, unit="ถุง", unit_cost=0, warehouse=None),
                 types.SimpleNamespace(product="P1", qty=1, unit="ถุง", unit_cost=12, warehouse="W2")]
        Doc = type("Doc", (dict,), {"__getattr__": dict.get, "__setattr__": dict.__setitem__})
        doc = Doc(direction="out", ref_type="count", lines=lines, warehouse="W1", posting_date="2026-10-20",
                  doc_no="AD2569-000001", name="SE-1", reason="")
        values = {("ERP Product", "P1"): {"product_name": "น้ำแข็ง", "express_code": "ICE-01", "base_unit": "ถุง"},
                  ("ERP Warehouse", "W1"): "01", ("ERP Warehouse", "W2"): "02"}
        with mock.patch.object(frappe, "get_doc", lambda doctype, name: doc, create=True), \
                mock.patch.object(frappe.db, "get_value", lambda doctype, name, fields=None, as_dict=False:
                                  values.get((doctype, name))):
            body = self.stock.document("SE-1", "SE-1@x")
        self.assertEqual(body["doctype"], "TK")
        self.assertEqual([(line["qty"], line["loccod"], line.get("unit_cost")) for line in body["lines"]],
                         [("-3", "01", None), ("-1", "02", None)])  # 盘点出库：数量记负，减少的不带成本
        doc.direction, doc.ref_type = "in", None
        with mock.patch.object(frappe, "get_doc", lambda doctype, name: doc, create=True), \
                mock.patch.object(frappe.db, "get_value", lambda doctype, name, fields=None, as_dict=False:
                                  values.get((doctype, name))):
            body = self.stock.document("SE-1", "SE-1@x")
        self.assertEqual(body["doctype"], "JU")
        self.assertEqual([(line["qty"], line.get("unit_cost")) for line in body["lines"]], [("3", None), ("1", "12")])
        self.assertNotIn("unmapped_warehouses", body)
        # 多仓闭环 P0（G15）：行上的仓在 Express 里没有仓库码 → 列出来，`push.send` 停下交人，不写进 Express 主仓
        values[("ERP Warehouse", "W2")] = ""
        with mock.patch.object(frappe, "get_doc", lambda doctype, name: doc, create=True), \
                mock.patch.object(frappe.db, "get_value", lambda doctype, name, fields=None, as_dict=False:
                                  values.get((doctype, name))):
            body = self.stock.document("SE-1", "SE-1@x")
        self.assertEqual(body["unmapped_warehouses"], ["W2"])

    def test_a_transfer_is_a_native_rl_with_both_locations_and_no_cost(self):
        """多仓闭环 P2：调拨 → RL，行上带调出仓码、单头另带调入仓码、不带价；任一个仓没有 Express 码就列出来停下交人。"""
        import types
        lines = [types.SimpleNamespace(product="P1", qty=2, unit="ถุง", unit_cost=None, warehouse="W1")]
        Doc = type("Doc", (dict,), {"__getattr__": dict.get, "__setattr__": dict.__setitem__})
        doc = Doc(direction="transfer", ref_type=None, lines=lines, warehouse="W1", to_warehouse="W2",
                  posting_date="2026-10-30", doc_no="TF2569-000001", name="SE-9", reason="ย้ายไปสาขา")
        values = {("ERP Product", "P1"): {"product_name": "น้ำแข็ง", "express_code": "ICE-01", "base_unit": "ถุง"},
                  ("ERP Warehouse", "W1"): "01", ("ERP Warehouse", "W2"): "02"}

        def document():
            with mock.patch.object(frappe, "get_doc", lambda doctype, name: doc, create=True), \
                    mock.patch.object(frappe.db, "get_value", lambda doctype, name, fields=None, as_dict=False:
                                      values.get((doctype, name))):
                return self.stock.document("SE-9", "SE-9@x")

        self.assertEqual(self.stock.kind({"direction": "transfer"}), "RL")
        body = document()
        self.assertEqual((body["doctype"], body["loccod"], body["to_loccod"]), ("RL", "01", "02"))
        self.assertEqual(body["lines"], [{"code": "ICE-01", "name": "น้ำแข็ง", "qty": "2", "unit": "ถุง", "loccod": "01",
                                          "product": "P1"}])  # ERP 商品只在服务端用（选存货、回填编码），进载荷前去掉
        self.assertNotIn("unmapped_warehouses", body)
        key = self.computer([book()])[0]
        self.masters(key)
        payload = self.stock.prepare(body, COMPANY, lambda company, chosen: None)["payload"]
        self.assertEqual((payload["payload_version"], payload["doctype"], payload["loccod"], payload["to_loccod"]),
                         (self.stock.TRANSFER_PAYLOAD_VERSION, "RL", "01", "02"))
        self.assertNotIn("account", payload)  # RL 不过账，不问科目
        values[("ERP Warehouse", "W2")] = ""
        self.assertEqual(document()["unmapped_warehouses"], ["W2"])

    def test_a_transfer_holds_only_when_the_computer_reported_no_rl_book(self):
        key = self.computer([book()])[0]
        body = self.body(doctype="RL", to_loccod="02", loccod="01")
        self.masters(key, facts={"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": []},
                                 "stock_books": {"OU": "53-01"}, "stock_books_checked": ["JU", "OU", "RL", "TK"]})
        self.assertEqual(self.stock.prepare(body, COMPANY, lambda company, chosen: None)["hold"], E.NO_STOCK_BOOK)
        # 旧版 CC 没报核过哪些单别：交给电脑核（电脑没有 RL 簿回 JOURNAL_BOOK_NOT_FOUND）
        self.masters(key, facts={"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": []},
                                 "stock_books": {"OU": "53-01"}})
        self.assertIn("payload", self.stock.prepare(body, COMPANY, lambda company, chosen: None))

    def test_a_stock_entry_with_a_pack_unit_needs_payload_seven(self):
        """验收 10-25：出入库单自己拼载荷，包装单位的行带 factor 时原来仍盖 6，1.12.3 测试包会收下按 1 写。"""
        key = self.computer([book()])[0]
        self.masters(key)
        body = self.body()
        body["lines"][0].update(unit="ลัง", factor="12")
        payload = self.stock.prepare(body, COMPANY, lambda company, chosen: None)["payload"]
        self.assertEqual(payload["payload_version"], 7)
        self.assertEqual(self.stock.prepare(self.body(), COMPANY, lambda company, chosen: None)["payload"]["payload_version"], 6)

    def test_a_pack_receipt_reaches_an_older_desktop_in_pieces(self):
        """D-49：旧版把入库的数量换成个数、成本却照每箱的记，存货价值多记；交单时按电脑的新旧给。出库不换。"""
        from pearnly_core.express_rules.push import desktop_units

        self.masters(self.computer([book()])[0], products=[{"code": "ICE-01", "name": "น้ำแข็งแพ็ค", "kind": "stock", "unit": "01"}])
        body = self.body(doctype="JU", receipt=True)
        body["lines"][0].update(unit="ลัง", factor="12", unit_cost="120")
        payload = self.stock.prepare(body, COMPANY, lambda company, chosen: None)["payload"]
        old, new = (desktop_units.for_desktop(payload, version)["items"][0] for version in (27, 28))
        self.assertEqual((old["qty"], old["unit"], old["unit_cost"], old.get("factor")), ("24", "01", "10", None))
        self.assertEqual(new, body["lines"][0])
        issue = self.body()
        issue["lines"][0].update(unit="ลัง", factor="12")
        self.assertNotIn(desktop_units.BASE_UNIT, self.stock.prepare(issue, COMPANY, lambda company, chosen: None)["payload"]["items"][0])

    def test_a_count_nets_its_entries_into_one_count_document(self):
        """验收 10-25：盘点按库位逐笔开单（−100、+60、+40）原来各写一张 TK；现在整份盘点按「存货 × Express 仓」轧差写一张，净 0 不写。"""
        import types
        Doc = type("Doc", (dict,), {"__getattr__": dict.get, "__setattr__": dict.__setitem__})

        def entry(name, direction, product, qty, location, cost=0):
            line = types.SimpleNamespace(product=product, qty=qty, unit="ถุง", unit_cost=cost, warehouse=None, location=location)
            return Doc(direction=direction, ref_type="count", lines=[line], warehouse="W1", posting_date="2026-10-25",
                       doc_no=name, name=name, reason="")

        docs = {"E1": entry("E1", "out", "P1", 100, "A"), "E2": entry("E2", "in", "P1", 60, "B", 10),
                "E3": entry("E3", "in", "P1", 40, "C", 10), "E4": entry("E4", "out", "P2", 2, "A"),
                "E5": entry("E5", "in", "P3", 3, "A", 8)}
        values = {("ERP Product", "P1"): {"product_name": "น้ำแข็ง", "express_code": "ICE-01", "base_unit": "ถุง"},
                  ("ERP Product", "P2"): {"product_name": "น้ำแข็งบด", "express_code": "ICE-02", "base_unit": "ถุง"},
                  ("ERP Product", "P3"): {"product_name": "ถ่าน", "express_code": "CH-01", "base_unit": "ถุง"},
                  ("ERP Warehouse", "W1"): "01",
                  ("ERP Stock Count", "STC-1"): {"title": "ตรวจนับ ต.ค.", "warehouse": "W1"}}
        rows = [types.SimpleNamespace(name=name, posting_date="2026-10-25") for name in docs]
        with mock.patch.object(frappe, "get_doc", lambda doctype, name: docs[name], create=True), \
                mock.patch.object(frappe, "get_all", lambda *a, **k: rows, create=True), \
                mock.patch.object(frappe.db, "get_value", lambda doctype, name, fields=None, as_dict=False:
                                  values.get((doctype, name))):
            body = self.stock.count_document("STC-1", "STC-1@x")
        self.assertEqual((body["doctype"], body["number"], body["remark"], body["loccod"]), ("TK", "STC-1", "ตรวจนับ ต.ค.", "01"))
        self.assertEqual(body["lines"], [
            {"code": "ICE-02", "name": "น้ำแข็งบด", "qty": "-2", "unit": "ถุง", "loccod": "01", "product": "P2"},
            {"code": "CH-01", "name": "ถ่าน", "qty": "3", "unit": "ถุง", "loccod": "01", "product": "P3"}])  # 盘盈不带 ERP 估值，按 Express 均价取

    def new_item(self, **override):
        line = {"code": "", "name": "น้ำแข็งหลอด", "qty": "4", "unit": "ถุง", "loccod": "02", "product": "PRD-9"}
        line.update(override)
        return line

    def prepared(self, body):
        return self.stock.prepare(body, COMPANY, lambda company, chosen: None)

    def test_a_product_express_does_not_have_is_asked_once_and_new_marks_the_line(self):
        """多仓闭环 P3x（G14）：行上没有 Express 编码、账套里也没有同名存货 → 按 ERP 商品问一次（选现有或新建）；选新建的行标
        ``new_ok``、载荷盖 15（旧版 CC 诚实拒收），选现有的带那个码照旧 6；ERP 商品不进载荷。"""
        key = self.computer([book()])[0]
        self.masters(key)
        for doctype, extra in (("OU", {}), ("RL", {"to_loccod": "03"})):
            fake.STATE.db.table(choices.CHOICE).clear()
            body = self.body(doctype=doctype, lines=[self.new_item(), self.new_item(qty="1")], **extra)
            result = self.prepared(body)
            self.assertEqual(result["hold"], E.CHOICE + ":item")
            self.assertEqual(result["needed"], [{"kind": "item", "subject": "stock|PRD-9", "label": "น้ำแข็งหลอด",
                                                 "current": ""}])  # 同一件商品两行只问一次
            choices.remember(COMPANY["name"], "item", "stock|PRD-9", C.NEW, book=the_book())
            payload = self.prepared(self.body(doctype=doctype, lines=[self.new_item()], **extra))["payload"]
            self.assertEqual(payload["payload_version"], self.stock.NEW_ITEM_PAYLOAD_VERSION)
            self.assertEqual(payload["items"], [{"code": "", "name": "น้ำแข็งหลอด", "qty": "4", "unit": "ถุง", "loccod": "02",
                                                 "new_ok": True}])
            choices.remember(COMPANY["name"], "item", "stock|PRD-9", "ICE-02", book=the_book())
            payload = self.prepared(self.body(doctype=doctype, lines=[self.new_item()], **extra))["payload"]
            self.assertEqual(payload["payload_version"], 6 if doctype == "OU" else self.stock.TRANSFER_PAYLOAD_VERSION)
            self.assertEqual(payload["items"][0]["code"], "ICE-02")
            self.assertNotIn("new_ok", payload["items"][0])

    def test_a_new_item_with_a_pack_is_received_in_its_base_unit(self):
        """12-23 D-61：1 箱 = 12 个的新物料入 2 箱、每箱 100：交 24 个、每个 8.3333333333；选了账套现有的照原来带换算率交。"""
        key = self.computer([book()])[0]
        self.masters(key, units=[{"code": "กล", "name": "กล่อง"}, {"code": "อน", "name": "อัน"}])
        line = {"qty": "2", "unit": "กล่อง", "factor": "12", "unit_cost": "100", "stock_pack": {"unit": "อัน", "factor": "12"}}
        choices.remember(COMPANY["name"], "item", "stock|PRD-9", C.NEW, book=the_book())
        payload = self.prepared(self.body(doctype="OU", lines=[self.new_item(**line)]))["payload"]
        self.assertEqual(payload["items"], [{"code": "", "name": "น้ำแข็งหลอด", "qty": "24", "unit": "อัน", "loccod": "02", "new_ok": True,
                                             "unit_cost": "8.3333333333"}])
        self.assertEqual(payload["payload_version"], self.stock.NEW_ITEM_PAYLOAD_VERSION)
        choices.remember(COMPANY["name"], "item", "stock|PRD-9", "ICE-02", book=the_book())
        item = self.prepared(self.body(doctype="OU", lines=[self.new_item(**line)]))["payload"]["items"][0]
        self.assertEqual((item["code"], item["qty"], item["factor"], item["unit_cost"], "stock_pack" in item), ("ICE-02", "2", "12", "100", False))

    def test_a_new_item_carries_the_allow_negative_stock_answer_and_the_payload_goes_to_25(self):
        """12-17：选新建的行，这件商品答过「允许负库存」就带 ``negallow``、载荷盖 25；没答（默认跟账套）不带键、照旧 15。"""
        key = self.computer([book()])[0]
        self.masters(key)
        choices.remember(COMPANY["name"], "item", "stock|PRD-9", C.NEW, book=the_book())
        choices.remember(COMPANY["name"], "negallow", "stock|PRD-9", "Y", book=the_book())
        payload = self.prepared(self.body(doctype="OU", lines=[self.new_item()]))["payload"]
        self.assertEqual(payload["items"][0]["negallow"], "Y")
        self.assertEqual(payload["payload_version"], self.stock.STOCK_NEGALLOW_PAYLOAD_VERSION)
        fake.STATE.db.table(choices.CHOICE).clear()
        choices.remember(COMPANY["name"], "item", "stock|PRD-9", C.NEW, book=the_book())
        payload = self.prepared(self.body(doctype="OU", lines=[self.new_item()]))["payload"]
        self.assertNotIn("negallow", payload["items"][0])
        self.assertEqual(payload["payload_version"], self.stock.NEW_ITEM_PAYLOAD_VERSION)

    def test_a_new_item_whose_unit_is_not_in_the_unit_table_is_made_with_its_unit(self):
        """用户 12-30：单位表里没有的，连单位一起建（同采购 / 销售），出库、入库 / 调整、仓间调拨同一处。"""
        key = self.computer([book()])[0]
        self.masters(key, units=[{"code": "ชน", "name": "ชิ้น"}, {"code": "กล", "name": "กล่อง"}])
        asked = self.prepared(self.body(doctype="OU", lines=[self.new_item()]))
        self.assertEqual([q["kind"] for q in asked["needed"]], ["item"])
        choices.remember(COMPANY["name"], "item", "stock|PRD-9", C.NEW, book=the_book())
        for doctype, extra in (("OU", {}), ("PI", {}), ("RL", {"to_loccod": "03"})):
            payload = self.prepared(self.body(doctype=doctype, lines=[self.new_item()], **extra))["payload"]
            self.assertEqual((payload["items"][0]["unit"], payload["items"][0]["unit_new"], payload["items"][0]["qty"], payload["payload_version"]), ("ถุง", True, "4", 32), doctype)
        line = self.prepared(self.body(doctype="OU", lines=[self.new_item(unit="ชิ้น")]))["payload"]["items"][0]
        self.assertEqual((line["unit"], "unit_new" in line), ("ชิ้น", False))

    def test_a_new_item_whose_unit_cannot_be_made_is_asked_for_one_and_converted(self):
        """12-22 用户「让人选一次」：选的单位码放在行上 ``unit``（电脑按码认）；票面写的是另一个单位，数量按人填的换算记。"""
        key = self.computer([book()])[0]
        self.masters(key, units=[{"code": "ชน", "name": "ชิ้น"}, {"code": "กล", "name": "กล่อง"}])
        asked = self.prepared(self.body(doctype="OU", lines=[self.new_item(unit="箱")]))
        self.assertEqual([(q["kind"], q.get("when", {}).get("value")) for q in asked["needed"]], [("item", None), ("unit", C.NEW)])
        choices.remember(COMPANY["name"], "item", "stock|PRD-9", C.NEW, book=the_book())
        asked = self.prepared(self.body(doctype="OU", lines=[self.new_item(unit="箱")]))
        self.assertEqual((asked["hold"], [row["code"] for row in asked["needed"][0]["options"]]), (E.CHOICE + ":unit", ["ชน", "กล"]))
        choices.remember(COMPANY["name"], "unit", "stock|PRD-9", "ชน", book=the_book())
        question, = self.prepared(self.body(doctype="OU", lines=[self.new_item(unit="箱")]))["needed"]
        choices.remember(COMPANY["name"], "unit", question["subject"], "factor:6", book=the_book())
        item = self.prepared(self.body(doctype="OU", lines=[self.new_item(unit="箱")]))["payload"]["items"][0]
        self.assertEqual((item["unit"], item["qty"]), ("ชน", "24"))
        choices.remember(COMPANY["name"], "unit", question["subject"], "per:12", book=the_book())   # 1 ÷ 12 Express 存不下：停下说哪一行
        self.assertIn("ERR_EXPRESS_LINE_QTY_UNIT", self.prepared(self.body(doctype="OU", lines=[self.new_item(unit="箱", qty="1")]))["failed"])
        self.assertEqual(self.prepared(self.body(doctype="OU", lines=[self.new_item(unit="")]))["payload"]["items"][0]["unit"], "ชน")   # 没写单位的：就是选的那个

    def test_a_name_that_only_matches_without_punctuation_carries_the_item_code(self):
        key = self.computer([book()])[0]
        self.masters(key, products=[{"code": "ICE-09", "name": "น้ำแข็ง (หลอด)", "kind": "stock"}], units=[{"code": "ชน"}])
        payload = self.prepared(self.body(doctype="OU", lines=[self.new_item(name="น้ำแข็ง หลอด")]))["payload"]
        self.assertEqual(payload["items"][0]["code"], "ICE-09")

    def test_a_same_name_item_or_a_code_on_the_line_is_not_asked(self):
        key = self.computer([book()])[0]
        self.masters(key)
        lines = [self.new_item(name="น้ำแข็งแพ็ค"), self.new_item(code="ICE-01", product="PRD-1")]
        payload = self.prepared(self.body(lines=lines))["payload"]
        self.assertEqual(payload["payload_version"], 6)  # 同名：电脑照名认；行上带码：照码写
        self.assertEqual([item["code"] for item in payload["items"]], ["", "ICE-01"])
        # 记住的码在这份账套里已经没有了：再问一次，带上原来的值
        choices.remember(COMPANY["name"], "item", "stock|PRD-9", "GONE-01", book=the_book())
        result = self.prepared(self.body(lines=[self.new_item()]))
        self.assertEqual(result["needed"][0]["current"], "GONE-01")

    def test_new_items_carry_the_stock_group_chosen_for_the_book(self):
        """新建存货挂的存货科目组同采购：这份账套选过就带 ``stock_acccod``（只在有新建行时带），没选过不带。"""
        key = self.computer([book()])[0]
        self.masters(key)
        choices.remember(COMPANY["name"], "item", "stock|PRD-9", C.NEW, book=the_book())
        payload = self.prepared(self.body(lines=[self.new_item()]))["payload"]
        self.assertNotIn("stock_acccod", payload)
        choices.remember(COMPANY["name"], choices.STOCK_GROUP, key, "ST02", book=the_book())
        payload = self.prepared(self.body(lines=[self.new_item()]))["payload"]
        self.assertNotIn("stock_acccod", payload)  # 11-22：选过的组不在这份账套的合格名单里，当没选过
        groups = [{"acccod": "ST02", "fit": True, "used_by": 3}]
        self.masters(key, facts={"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": groups}})
        for doctype, extra in (("JU", {}), ("RL", {"to_loccod": "03"})):
            payload = self.prepared(self.body(doctype=doctype, lines=[self.new_item()], **extra))["payload"]
            self.assertEqual(payload["stock_acccod"], "ST02", doctype)
        payload = self.prepared(self.body(lines=[self.new_item(code="ICE-01", product="PRD-1")]))["payload"]
        self.assertNotIn("stock_acccod", payload)  # 没有要新建的：不带

    def test_without_the_item_list_a_count_with_new_items_still_holds(self):
        """存货表没读到（定不了同名）：盘点当场新建的商品照旧停在 item_unmapped；出入库照旧交品名给电脑认。"""
        key = self.computer([book()])[0]
        self.masters(key, products=None)
        body = self.body(doctype="TK", lines=[self.new_item()], unmapped_items=["น้ำแข็งหลอด"])
        self.assertEqual(self.prepared(body)["hold"], E.ITEM_UNMAPPED)
        payload = self.prepared(self.body(lines=[self.new_item()]))["payload"]
        self.assertEqual((payload["payload_version"], payload["items"][0]["code"]), (6, ""))
        # 读到了：盘点同样问一次，不再停在 item_unmapped
        self.masters(key)
        self.assertEqual(self.prepared(body)["hold"], E.CHOICE + ":item")

    def test_the_form_asks_for_the_lines_before_submit(self):
        values = {("ERP Product", "PRD-9"): {"product_name": "น้ำแข็งหลอด", "express_code": ""}}
        with mock.patch.object(frappe.db, "get_value", lambda doctype, name, fields=None, as_dict=False:
                               Row(values[(doctype, name)]) if (doctype, name) in values else None):
            body = self.stock.form_body({"direction": "out", "posting_date": "2026-10-20",
                                         "lines": [{"product": "PRD-9", "qty": 1}, {"product": ""}, "x"]})
        self.assertEqual(body["lines"], [{"code": "", "name": "น้ำแข็งหลอด", "product": "PRD-9"}])
        key = self.computer([book()])[0]
        self.masters(key)
        self.assertEqual(self.prepared(body)["needed"][0]["subject"], "stock|PRD-9")

    def test_a_pack_unit_is_written_in_the_stock_unit(self):
        """验收 10-25：行上选「ลัง（= 12 ถุง）」时原来按 1 写进 Express；现在照行上单位交、带上 ERP 的换算率 12（CC 按 Express 主档的
        包装单位照原生记法写，认不出时按它换成库存单位）；盘点轧差用的库存单位口径是 36 ถุง、单位成本 10。"""
        import types
        lines = [types.SimpleNamespace(product="P1", qty=3, unit="ลัง", unit_cost=120, warehouse=None)]
        Doc = type("Doc", (dict,), {"__getattr__": dict.get, "__setattr__": dict.__setitem__})
        doc = Doc(direction="in", ref_type=None, lines=lines, warehouse="W1", posting_date="2026-10-20",
                  doc_no="IR2569-000001", name="SE-2", reason="")

        def value(doctype, name, fields=None, as_dict=False):
            if doctype == "ERP Product Unit":
                return {"ลัง": 12.0}.get(name["unit_name"])
            return {("ERP Product", "P1"): {"product_name": "น้ำแข็ง", "express_code": "ICE-01", "base_unit": "ถุง"},
                    ("ERP Warehouse", "W1"): "01"}.get((doctype, name))

        with mock.patch.object(frappe, "get_doc", lambda doctype, name: doc, create=True), \
                mock.patch.object(self.stock, "company_of", side_effect=lambda name, doctype=self.stock.DOCTYPE: self.assertEqual(
                    doctype, self.stock.DOCTYPE)), \
                mock.patch.object(frappe.db, "get_value", value):  # 单别（OU / JU…）不是表名
            body = self.stock.document("SE-2", "SE-2@x")
            base = self.stock.document("SE-2", "SE-2@x", base=True)
            lines[0].unit = "แพ็ค"
            with self.assertRaises(Exception):
                self.stock.document("SE-2", "SE-2@x")  # 商品单位表里没有的单位：同 ERP 流水，报错不猜
        self.assertEqual(body["lines"], [{"code": "ICE-01", "name": "น้ำแข็ง", "qty": "3", "unit": "ลัง", "loccod": "01",
                                          "product": "P1", "factor": "12", "unit_cost": "120"}])
        # 接着走完：这张真单据拼出的载荷带着记号，旧版领到的是个数与每个的成本（D-49）
        from pearnly_core.express_rules.push import desktop_units

        self.masters(self.computer([book()])[0], products=[{"code": "ICE-01", "name": "น้ำแข็ง", "kind": "stock", "unit": "01"}])
        payload = self.stock.prepare(body, COMPANY, lambda company, chosen: None)["payload"]
        sent = desktop_units.for_desktop(payload, 27)["items"][0]
        self.assertEqual((payload["doctype"], sent["qty"], sent["unit"], sent["unit_cost"]), ("JU", "36", "01", "10"))
        self.assertEqual(base["lines"], [{"code": "ICE-01", "name": "น้ำแข็ง", "qty": "36", "unit": "ถุง", "loccod": "01",
                                          "product": "P1", "unit_cost": "10"}])


    def test_a_void_names_the_written_book_the_docnum_and_the_codes_the_computer_used(self):
        """B 段 ①：作废已写进 Express 的出入库单 → 载荷 8（照 Express 原生作废原单），账套就是写入时那份，逐行带电脑实际用的码。"""
        import types
        from pearnly_core.cc_desktop import jobs

        key = self.computer([book()])[0]
        lines = [types.SimpleNamespace(product="P1", qty=2, unit="ถุง", unit_cost=0, warehouse=None)]
        Doc = type("Doc", (dict,), {"__getattr__": dict.get, "__setattr__": dict.__setitem__})
        doc = Doc(direction="out", ref_type=None, lines=lines, warehouse="W1", posting_date="2026-10-20",
                  doc_no="IS2569-000001", name="SE-1", reason="", ledger_docnum="OU691020-001", ledger_book=key,
                  ledger_job="J1")
        values = {("ERP Product", "P1"): {"product_name": "น้ำแข็ง", "express_code": "", "base_unit": "ถุง"},
                  ("ERP Warehouse", "W1"): "01"}
        with mock.patch.object(frappe, "get_doc", lambda doctype, name: doc, create=True), \
                mock.patch.object(frappe.db, "get_value", lambda doctype, name, fields=None, as_dict=False:
                                  values.get((doctype, name))), \
                mock.patch.object(jobs, "find_by_name", lambda name: {"line_codes": [{"seq": 1, "code": "ICE-01"}]}):
            result = self.stock.void_payload("SE-1", COMPANY)
            doc.ledger_book = "another-book"
            moved = self.stock.void_payload("SE-1", COMPANY)
        payload = result["payload"]
        self.assertEqual((payload["payload_version"], payload["action"], payload["doctype"], payload["docnum"]),
                         (8, "void", "OU", "OU691020-001"))
        self.assertEqual(payload["items"], [{"seq": 1, "code": "ICE-01", "loccod": "01", "qty": "2"}])
        self.assertEqual(result["book"]["key"], key)
        self.assertTrue(payload["respect_period_lock"])
        self.assertEqual(moved, {"hold": E.NO_BOOK})  # 写入时那份账套不在了：不另找一份作废

    def masters_with_books(self, key, stock_books):
        self.masters(key, facts={"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": []},
                                 "stock_books": stock_books})

    def test_a_default_account_that_cannot_be_posted_is_chosen_once_per_company(self):
        """10-25 离线回归：6 本账套（ASIAFC / TUCL）ISRUN 的默认科目不在科目表里 → 停下让人选一次科目，按公司记住。"""
        key = self.computer([book()])[0]
        self.masters_with_books(key, {"OU": "5320-03", "JU": "", "TK": "52-08-00-00"})
        ensure = lambda company, chosen: None  # noqa: E731
        for doctype in ("OU", "JU"):  # 不在科目表里 / 没有默认科目
            result = self.stock.prepare(self.body(doctype=doctype), COMPANY, ensure)
            self.assertEqual(result["hold"], E.CHOICE + ":account")
            self.assertEqual(result["needed"][0]["subject"], f"stock:{doctype}")
        result = self.stock.prepare(self.body(doctype="TK"), COMPANY, ensure)  # 默认科目能记账：不问、不带科目
        self.assertNotIn("account", result["payload"])
        choices.remember(COMPANY["name"], "account", "stock:OU", "52-08-00-00", "", book=the_book())
        result = self.stock.prepare(self.body(doctype="OU"), COMPANY, ensure)
        self.assertEqual(result["payload"]["account"], "52-08-00-00")
        # 11-22：记住的科目这份账套的科目表里已经没有了 → 当没记过：默认科目也不能记账，重新出题
        choices.remember(COMPANY["name"], "account", "stock:OU", "99-99-99-99", "", book=the_book())
        result = self.stock.prepare(self.body(doctype="OU"), COMPANY, ensure)
        self.assertEqual(result["hold"], E.CHOICE + ":account")
        # 默认科目能记账的单别：记住的科目不在表里时按默认写，不带记住的
        choices.remember(COMPANY["name"], "account", "stock:TK", "99-99-99-99", "", book=the_book())
        result = self.stock.prepare(self.body(doctype="TK"), COMPANY, ensure)
        self.assertNotIn("account", result["payload"])

    def test_an_older_cc_desktop_without_stock_books_is_not_asked(self):
        key = self.computer([book()])[0]
        self.masters(key)
        result = self.stock.prepare(self.body(), COMPANY, lambda company, chosen: None)
        self.assertIn("payload", result)
        self.assertNotIn("account", result["payload"])



class PosDaySummaries(Base):
    """出入库第一期 B3a：收银小票按天合成现销日汇总（载荷 3 的 POS 日汇总，共用约定 `express_rules.contracts.pos`）。"""

    def setUp(self):
        super().setUp()
        from pearnly_erp_portal.express import pos_day
        self.pos_day = pos_day

    def day_doc(self, payments):
        body = doc(direction="sales", paid=True, number="R0001-R0003",
                   party={"code": "C01", "name": "ร้านป้าแดง", "tax_id": "", "branch": "00000"})
        body["pos"] = {"first": "R0001", "last": "R0003", "count": 3, "payments": payments}
        return body

    def test_a_line_express_cannot_hold_is_converted_or_stops_the_day(self):
        from pearnly_erp_portal.products import ticket_units

        def line(qty, factor):
            return {"name": "Water", "code": "W-01", "unit": "ชิ้น", "qty": E.d(qty), "stock": True, "base": "กล่อง", "product": "P1", "factor": str(factor)}

        with mock.patch.object(ticket_units, "book_pack", lambda product, unit: False):
            rows = [line(24, "0.083333"), line(2, "0.25")]
            self.assertEqual(self.pos_day._unfit(rows), "")
            self.assertEqual([(row["qty"], row["unit"], row.get("factor")) for row in rows], [("2", "กล่อง", None), (E.d(2), "ชิ้น", "0.25")])
            self.assertTrue(self.pos_day._unfit([line("3.5", "0.0625")]).endswith(":1|3.5|ชิ้น|0.21875|กล่อง|Water"))
        with mock.patch.object(ticket_units, "book_pack", lambda product, unit: True):
            self.assertEqual(self.pos_day._unfit([line("3.5", "0.0625")]), "")

    def test_payments_take_the_change_off_cash_and_add_up_to_the_total(self):
        D = Decimal
        self.assertEqual(self.pos_day.payments_of(D("1070"), {"promptpay": D("300"), "card": D("0")}),
                         [("เงินสด", D("770")), ("พร้อมเพย์", D("300"))])
        self.assertEqual(self.pos_day.payments_of(D("500"), {}), [("เงินสด", D("500"))])
        self.assertEqual(self.pos_day.payments_of(D("200"), {"transfer": D("200")}), [("โอนเงิน", D("200"))])

    def test_the_page_carries_the_day_facts_and_each_non_cash_method_asks_for_its_account_once(self):
        key = self.computer([book()])[0]
        self.masters(key)
        body = self.day_doc([["เงินสด", "221.00"], ["พร้อมเพย์", "100.00"]])
        page = E.pages(E.checked(body))[0]
        self.assertEqual(page["_extraction_audit"]["pos"]["count"], 3)
        result = self.prepare(body)
        self.assertEqual(result["hold"], E.CHOICE + ":receipt")
        self.assertEqual(result["needed"][0]["label"], "พร้อมเพย์")
        choices.remember(COMPANY["name"], "receipt", result["needed"][0]["subject"], "11-02-01-00", "", book=the_book())
        result = self.prepare(body)
        payload = result["payload"]
        self.assertGreaterEqual(payload["payload_version"], 3)  # 带仓库码的明细是 4，CC 认 4 就认 3
        self.assertEqual(payload["pos"]["transfers"], [{"acc": "11-02-01-00", "amount": "100.00", "label": "พร้อมเพย์"}])
        self.assertEqual((payload["pos"]["first"], payload["pos"]["last"], payload["pos"]["count"]), ("R0001", "R0003", 3))

    def test_a_new_item_sold_at_the_till_without_a_usable_unit_is_asked_for_one(self):
        """12-22：收银日汇总走销售这条规则，新商品定不了单位同样先选一次，选了载荷带 ``unit_code``。"""
        key = self.computer([book()])[0]
        self.masters(key, units=[{"code": "ชน", "name": "ชิ้น"}, {"code": "กล", "name": "กล่อง"}], facts={
            "accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": [{"code": "ST01", "desc": "Stock", "fit": True}]}})
        body = self.day_doc([["เงินสด", "321.00"]])
        body["items"][0].update(name="กระสอบ", code="", unit="")
        asked = self.prepare(body)
        self.assertEqual([q["kind"] for q in asked["needed"]], ["item", "unit"])
        subject = asked["needed"][0]["subject"]
        choices.remember(COMPANY["name"], "item", subject, C.NEW, book=the_book())
        self.assertEqual([q["subject"] for q in prepare.units_asked(self.prepare(body))], [subject])
        choices.remember(COMPANY["name"], "unit", subject, "ชน", book=the_book())
        self.assertEqual([item.get("unit_code") for item in self.prepare(body)["payload"]["items"]], ["ชน", None])

    def test_a_refund_summary_asks_for_the_returns_account_once_and_becomes_an_sr(self):
        """B3b：退货日汇总交给共用写账规则：主页面带 refund 块（`pos_contract.refund_audit`），先问一次退货科目（按公司记住），
        记住后出退货单 SR、挂原 HS，载荷第 10 版（旧版 CC 诚实拒收）。"""
        key = self.computer([book()])[0]
        self.masters(key)
        body = self.day_doc([["เงินสด", "321.00"]])
        body["refund"] = {"against": "HS0000039", "against_total": "500.00"}
        page = E.pages(E.checked(body))[0]
        self.assertEqual(page["_extraction_audit"]["refund"], {"against": "HS0000039", "against_total": "500.00"})
        result = self.prepare(body)
        self.assertEqual(result["hold"], E.CHOICE + ":refund")
        choices.remember(COMPANY["name"], "refund", result["needed"][0]["subject"], ACCOUNTS[0]["code"], "", book=the_book())
        payload = self.prepare(body)["payload"]
        self.assertEqual(payload["doctype"], "SR")
        self.assertEqual((payload["refund"]["against"], payload["refund"]["cntyp"], payload["refund"]["retstk"]),
                         ("HS0000039", 3, "Y"))
        self.assertGreaterEqual(payload["payload_version"], 10)

    def test_the_reference_of_a_day_fits_express_with_erp_receipt_numbers(self):
        """实验栈冒烟 10-25：ERP 收银票号 13 字（SI2569-000006），「首-尾」27 字超过 Express 参考号 15 字节被 CC 拦下；
        日汇总改用共用约定的 `day_ref`（同 Cowork 的 POS 导入）。"""
        import datetime
        import inspect

        from pearnly_core.express_rules.contracts import pos

        day = datetime.date(2026, 10, 25)
        self.assertEqual(pos.day_ref("SI2569-000006", "SI2569-000007", day), "SI2569-000006-7")
        self.assertEqual(pos.day_ref("SI2569-000006", "SI2569-000006", day), "SI2569-000006")
        self.assertEqual(pos.day_ref("SI2569-000006", "SI2569-000123", day), "ABB691025")
        self.assertIn("pos_contract.day_ref(", inspect.getsource(self.pos_day.document))

    def test_the_receiving_account_choice_lists_the_account_set_accounts_assets_first(self):
        """实验栈冒烟 10-25：日汇总停在「选收款科目」时，ERP 弹窗那一项没有可选值（kind receipt 没对到科目表）。"""
        from pearnly_erp_portal.express import api

        key = self.computer([book()])[0]
        self.masters(key)
        item = {"kind": "receipt", "subject": "pos|พร้อมเพย์", "label": "พร้อมเพย์"}
        options = api._options(item, facts.load(key))
        self.assertEqual(sorted(row["code"] for row in options), sorted(row["code"] for row in ACCOUNTS))
        self.assertTrue(options[0]["code"].startswith("1"), options[:3])

    def test_a_receipt_is_in_at_most_one_summary_and_late_receipts_only_go_into_the_follow_up(self):
        """主会话 10-25：同一张小票最多进一张汇总。同一批票重复触发汇总不生成第二张；晚到的离线票只进补单（seq 2）。"""
        import types
        receipts = [{"name": "S1", "day": "2026-10-24", "summary": "", "total": 20}, {"name": "S2", "day": "2026-10-24", "summary": "", "total": 30}]
        made, deleted, queued = [], [], []

        class Doc(dict):
            __getattr__ = dict.get

            def insert(self, ignore_permissions=False):
                self["name"] = f"PDS-{len(made) + 1}"
                made.append(self["name"])

        def sql(query, values=None, as_dict=False):
            if query.lstrip().startswith("UPDATE"):
                for r in receipts:
                    if not r["summary"] and r["name"] in values[1]:
                        r["summary"] = values[0]
                return None
            if "COUNT(*) FROM" in query:  # 这家公司这天这个单别已经有几张（补单序号）
                return [[len(made)]]
            mine = [r for r in receipts if r["summary"] == values[1]]
            return [types.SimpleNamespace(receipts=len(mine), count=len(mine), total=sum(r["total"] for r in mine), vat=0)]

        def sql_list(query, values):
            if isinstance(values, dict):  # 选这天还没汇总的票
                return [r["name"] for r in receipts if not r["summary"] and r["day"] == values["day"]]
            return [r["name"] for r in receipts if r["summary"] == values[0]]

        from pearnly_erp_portal.express import push as push_module
        with mock.patch.object(frappe, "get_doc", lambda body: Doc(body), create=True), \
                mock.patch.object(frappe.db, "sql", side_effect=sql), \
                mock.patch.object(frappe.db, "sql_list", side_effect=sql_list, create=True), \
                mock.patch.object(frappe.db, "set_value", lambda *a, **k: None), \
                mock.patch.object(frappe, "delete_doc", lambda doctype, name, **k: deleted.append(name), create=True), \
                mock.patch.object(push_module, "queue", lambda doctype, name: queued.append(name)):
            first = self.pos_day.summarize("CO-1", "2026-10-24")
            again = self.pos_day.summarize("CO-1", "2026-10-24")  # 同一批票再触发：一张都不剩，不生成第二张
            receipts.append({"name": "S3", "day": "2026-10-24", "summary": "", "total": 5})  # 晚到的离线票
            late = self.pos_day.summarize("CO-1", "2026-10-24")
        self.assertEqual((first, again, late), ("PDS-1", None, "PDS-2"))  # 一张都不剩时不建空单
        self.assertEqual(deleted, [])
        self.assertEqual(queued, ["PDS-1", "PDS-2"])
        self.assertEqual({r["name"]: r["summary"] for r in receipts}, {"S1": "PDS-1", "S2": "PDS-1", "S3": "PDS-2"})

    def test_net_day_drops_zero_rows_skips_a_fully_refunded_day_and_stops_on_negatives(self):
        """共用约定 `net_day`（主会话 10-25，ERP 日汇总与 Cowork POS 导入同一处定）。"""
        from pearnly_core.express_rules.contracts import pos
        D = Decimal
        net = pos.net_day(D("70"), [("เงินสด", D("70")), ("พร้อมเพย์", D("0"))],
                          [{"code": "A", "qty": D("1"), "amount": D("70")}, {"code": "B", "qty": D("0"), "amount": D("0")}])
        self.assertEqual((net.payments, [line["code"] for line in net.items]), ((("เงินสด", D("70")),), ["A"]))
        self.assertIsNone(pos.net_day(D("0"), [("เงินสด", D("0"))], [{"qty": D("0"), "amount": D("0")}]))
        for gross, paid, items, code in (
                (D("-10"), [("เงินสด", D("-10"))], [], pos.DAY_NOT_POSITIVE),
                (D("0"), [("เงินสด", D("30")), ("พร้อมเพย์", D("-30"))], [], pos.DAY_NOT_POSITIVE),
                (D("50"), [("เงินสด", D("80")), ("พร้อมเพย์", D("-30"))], [], pos.PAYMENT_NEGATIVE),
                (D("50"), [("เงินสด", D("50"))], [{"qty": D("-1"), "amount": D("0")}, {"qty": D("2"), "amount": D("50")}],
                 pos.ITEMS_NOT_POSITIVE)):
            with self.assertRaises(pos.NetError) as raised:
                pos.net_day(gross, paid, items)
            self.assertEqual(raised.exception.code, code)
        net = pos.net_day(D("20"), [("เงินสด", D("-80")), ("พร้อมเพย์", D("100"))])  # 现金退款多过现金收款：现金可以为负
        self.assertEqual(net.payments, (("เงินสด", D("-80")), ("พร้อมเพย์", D("100"))))

    def summary_body(self, lines, paid, total, vat="0", registered="yes", exempt="0", kind=None, against=None,
                     cross_year=False, exempt_mode="split", units=(), product=None):
        """同一天的退货并进日汇总后 `pos_day.document` 的结果（行与收款已按退货记负数求和，见 `_SIGN`；行金额是税前）。
        ``kind="SR"``：退货日汇总（照正数求和），``against`` 是原 HS 的 (Express 状态, Express 单号, 含税合计)。"""
        import types
        D = Decimal
        summary = types.SimpleNamespace(company="CO-1", day="2026-10-24", first_receipt="SI-1", last_receipt="SI-2",
                                        sales_count=2, doc_kind=kind, against="PDS-0" if against else None)
        refreshed = []

        def get_value(doctype, name, fields=None, as_dict=False):
            if doctype == self.pos_day.DOCTYPE and name == "PDS-0":
                state, docnum, grand = against
                return types.SimpleNamespace(ledger_state=state, ledger_docnum=docnum, grand_total=D(grand), day="2026-10-24")
            if doctype == self.pos_day.DOCTYPE:
                return summary
            if doctype == "ERP Company":
                return {"tax_id": OWN, "branch": "00012"}
            if doctype == "ERP Product":
                return {"product_name": name, "express_code": name, "express_stock": 1, "base_unit": "ถุง", "unit": "ถุง",
                        "serial_kind": "device", **(product or {})}
            return "01"

        def sql(query, values=None, as_dict=False):
            if "tabERP Line Serial" in query:  # 小票上登记的台（按台号码）：(品, 小票类型, 主号)
                return [types.SimpleNamespace(product=product, warehouse="W1", unit="ถุง", sale_type=sale_type,
                                              serial_no=number, secondary_no="", color="") for product, sale_type, number in units]
            if kind == "SR":  # 退货日汇总全是退货小票，照正数求和
                self.assertNotIn("CASE WHEN", query)
            else:
                self.assertIn("CASE WHEN s.sale_type = 'refund' THEN -1 ELSE 1 END", query)
            if "s.vat_amount" in query:
                return [types.SimpleNamespace(total=D(total), vat=D(vat))]
            if "tabERP Sale Payment" in query:
                return [types.SimpleNamespace(method=method, amount=D(amount)) for method, amount in paid]
            return [types.SimpleNamespace(product=line[0], warehouse="W1", unit="ถุง", qty=D(line[1]), amount=D(line[2]),
                                          vat=D(line[3] if len(line) > 3 else "1"),  # 第 4 项是这行拆出的税额，"0" = 免税
                                          gross=D(line[2]) + D(line[3] if len(line) > 3 else "1"))
                    for line in lines]

        with mock.patch.object(frappe.db, "get_value", side_effect=get_value, create=True), \
                mock.patch.object(frappe.db, "sql", side_effect=sql), \
                mock.patch.object(frappe.db, "sql_list", lambda q, v: ["SI-1", "SI-2"], create=True), \
                mock.patch.object(frappe.db, "set_value", lambda *a, **k: None), \
                mock.patch.object(self.pos_day.companies, "vat_registered", lambda company, lookup=False: registered), \
                mock.patch.object(self.pos_day.receipt_vat, "refresh", lambda names: refreshed.append(list(names))), \
                mock.patch.object(self.pos_day.receipt_vat, "exempt_total", lambda names: D(exempt)), \
                mock.patch.object(self.pos_day, "_cross_year", lambda company, first, second, recorded="", original="": cross_year), \
                mock.patch.object(self.pos_day, "_exempt_mode", lambda company, day, recorded="": (exempt_mode, {})), \
                mock.patch.object(self.pos_day, "_book_path", lambda company, day, original="": r"C:\Books\T8ACME"), \
                mock.patch.object(frappe, "utils", types.SimpleNamespace(getdate=lambda value: __import__("datetime").date(2026, 10, 24)),
                                  create=True):
            body = self.pos_day.document("PDS-1", "PDS-1@x")
        if registered and "hold" not in body:
            self.assertEqual(refreshed, [["SI-1", "SI-2"]])  # 写之前按公司此刻的状态重算小票税额
        return body

    def test_an_item_whose_unit_nobody_wrote_goes_without_a_unit_so_the_summary_waits_for_a_person(self):
        """夜间日汇总没人在场（主会话 12-23 定，接受）：物料没有 Express 码、单位没人写过，小票行上的只是抄来的系统默认单位 → 交空单位，
        写账规则停下请人选一次（12-22「没单位不猜」）；「照写」只指票面单位与物料单位对不上。选过的、有码的照行上的单位。"""
        from pearnly_erp_portal.products import ticket_units

        made = {"express_code": None, "express_stock": 0, "unit": None}
        with mock.patch.object(ticket_units, "default_unit", return_value="ถุง"), \
                mock.patch.object(frappe.db, "exists", lambda *a, **k: None, create=True):
            units = [self.summary_body([("A", "1", "100")], [], "101", vat="1", product=product)["items"][0]["unit"]
                     for product in (made, {**made, "unit": "ถุง"}, {**made, "base_unit": "กล่อง", "unit": "กล่อง"}, None)]
        self.assertEqual(units, ["", "ถุง", "ถุง", "ถุง"])

    def test_a_new_item_sold_by_the_pack_goes_with_its_base_unit(self):
        """收银按箱卖、Express 还没有的物料（12-23 D-61）：带上基本单位与换算率，随单新建时按它换。"""
        from pearnly_erp_portal.products import ticket_units

        made = {"express_code": None, "express_stock": 0, "base_unit": "อัน", "unit": "อัน"}
        with mock.patch.object(ticket_units, "default_unit", return_value="ชิ้น"), \
                mock.patch.object(self.pos_day.stock_entry, "base_unit", lambda *a, **k: ("อัน", Decimal(12))):
            new = self.summary_body([("A", "2", "100")], [], "101", vat="1", product=made)["items"][0]
            known = self.summary_body([("A", "2", "100")], [], "101", vat="1")["items"][0]
        self.assertEqual((new["factor"], new["stock_pack"]), ("12", {"unit": "อัน", "factor": "12"}))
        self.assertEqual((known["factor"], "stock_pack" in known), ("12", False))

    def test_the_units_sold_that_day_hang_under_their_line_without_those_returned_the_same_day(self):
        """按台号码（评估 2026-11-02）：日汇总合并行下挂当天卖出的台，同一天退回的去掉；退货日汇总挂退回的台。"""
        units = [("A", "sale", "352948094650001"), ("A", "sale", "352948094650002"), ("A", "refund", "352948094650002"),
                 ("B", "sale", "X1")]
        body = self.summary_body([("A", "1", "100"), ("B", "1", "50")], [], "157", vat="7", units=units)
        self.assertEqual([item.get("remarks") for item in body["items"]], [["S/N 352948094650001"], ["S/N X1"]])
        refund = self.summary_body([("A", "1", "93.46")], [], "100", vat="6.54", kind="SR",
                                   against=("written", "HS0000039", "200"), units=[("A", "refund", "352948094650002")])
        self.assertEqual(refund["items"][0].get("remarks"), ["S/N 352948094650002"])

    def test_same_day_refunds_net_into_the_day_summary(self):
        """主会话 10-25：同一天卖、同一天退的退货冲进当天日汇总。部分退照净额写；一天全退整张不写；退货的付款方式和原单不同
        时按方式各自冲（非现金冲成负数停下交人，现金可以为负）。"""
        # 部分退：A 卖 3 退 1、B 全退（这一行不写）；PromptPay 收 100、退 0，现金 = 合计 − 非现金
        body = self.summary_body([("A", "2", "60"), ("B", "0", "0")], [("promptpay", "40")], "60")
        self.assertEqual([(line["code"], line["qty"], line["amount"]) for line in body["items"]], [("A", "2", "60.00")])
        self.assertEqual(body["pos"]["payments"], [["เงินสด", "20.00"], ["พร้อมเพย์", "40.00"]])
        self.assertEqual(body["pos"]["count"], 2)
        # 一天全退：什么都不写（推送把它记成「不用写」）
        self.assertEqual(self.summary_body([("A", "0", "0")], [("promptpay", "0")], "0"), {"ref": "PDS-1@x", "items": [], "empty": True})
        # 原单 PromptPay、退货退现金：PromptPay 照收的、现金为负（合计为正就照写）
        body = self.summary_body([("A", "1", "50")], [("promptpay", "100")], "50")
        self.assertEqual(body["pos"]["payments"], [["เงินสด", "-50.00"], ["พร้อมเพย์", "100.00"]])
        # 原单现金、退货退到 PromptPay：PromptPay 冲成负数 → 停下交人
        self.assertEqual(self.summary_body([("A", "1", "50")], [("promptpay", "-50")], "50"),
                         {"ref": "PDS-1@x", "items": [], "net_negative": True})
        # 晚到的同日退货单独成一张补单：整张为负 → 停下交人
        self.assertTrue(self.summary_body([("A", "-1", "-50")], [], "-50").get("net_negative"))

    def test_a_refund_after_the_day_summary_becomes_a_credit_note_against_that_hs(self):
        """B3b（10-26）：原小票已进 HS 之后的退货写成退货单 SR：照正数记，挂原 HS 的 Express 单号与合计；原 HS 还没写进
        Express 先等（每分钟再看）。"""
        waiting = self.summary_body([("A", "1", "93.46")], [], "100", vat="6.54", kind="SR", against=("queued", "", "200"))
        self.assertEqual(waiting, {"ref": "PDS-1@x", "hold": "express.pos_refund_waiting"})
        self.assertIn("express.pos_refund_waiting", E.RETRY_REASONS)
        body = self.summary_body([("A", "1", "93.46")], [("promptpay", "40")], "100", vat="6.54", kind="SR",
                                 against=("written", "HS0000039", "200"))
        self.assertEqual(body["refund"], {"against": "HS0000039", "against_total": "200.00"})
        self.assertEqual([(line["code"], line["qty"], line["amount"]) for line in body["items"]], [("A", "1", "93.46")])
        self.assertEqual(body["pos"]["payments"], [["เงินสด", "60.00"], ["พร้อมเพย์", "40.00"]])  # 退给客户的钱，正数
        self.assertEqual((body["total"], body["vat"]), ("100.00", "6.54"))

    def test_a_refund_summary_matches_its_original_on_the_taxable_base_and_stops_on_open_questions(self):
        """B3b 验收复核（主会话 10-26）：混有免税商品的退货单与原 HS 同一套规则只记应税部分（退货小票的免税净额 `exempt_total`
        记负数，退货单里要照正数扣）；原 HS 与退货在不同年度账套时实录前停人工；原 HS 是人手工处理的，退货单也停下手工处理。"""
        written = ("written", "HS0000039", "157")
        body = self.summary_body([("A", "1", "100"), ("B", "1", "50", "0")], [], "157", vat="7", exempt="-50", kind="SR",
                                 against=written)
        self.assertEqual(body["vat_fields"], {"AMT01": "100.00", "AMTRAT0": "50.00"})  # 卖应税 107 + 免税 50 次日全退：SR 同原 HS
        # 免税行标出来，CC 桌面版摊各行含税额时不摊税给它（实验栈实测 10-26：原来摊成 104.67 / 52.33）
        self.assertEqual([bool(item.get("vat_exempt")) for item in body["items"]], [False, True])
        # 原 HS 在上一年度的账套：不停人工，照 Express 原生写（主会话 10-26，B3b 实录点 ②），退货块标 cross_year
        body = self.summary_body([("A", "1", "100")], [], "107", vat="7", kind="SR", against=written, cross_year=True)
        self.assertNotIn("hold", body)
        # 带原 HS 所在的账套位置：新年度账套没有现金客户档时 CC 桌面版从这里复制（同 Express 年度结转）
        self.assertEqual(body["refund"], {"against": "HS0000039", "against_total": "157.00", "cross_year": True,
                                          "against_book": r"C:\Books\T8ACME"})
        held = self.summary_body([("A", "1", "100")], [], "107", vat="7", kind="SR", against=("handled", "", "157"))
        self.assertEqual(held["hold"], "express.pos_refund_original_manual")

    def test_refunds_after_the_day_summary_are_grouped_by_the_original_hs(self):
        """B3b：同一天卖、同一天退、原小票还没汇总的退货照旧并进 HS；原小票已进 HS 的退货（跨天的、晚到的）按 (退货那天, 原 HS)
        合成退货日汇总（单别 SR、挂原 HS），SR 的原单号只能挂一张原单。"""
        import inspect
        source = inspect.getsource(self.pos_day)
        self.assertIn("AND COALESCE(o.express_summary, '') = ''))", source)  # 并进 HS 的同日退货：原小票还没汇总
        self.assertIn("COALESCE(o.express_summary, '') != ''", source)  # 进 SR 的：原小票已在某张 HS
        self.assertIn("GROUP BY DATE(s.sold_at), o.express_summary", source)
        made, queued = [], []

        class Doc(dict):
            __getattr__ = dict.get

            def insert(self, ignore_permissions=False):
                self["name"] = f"PDS-{len(made) + 1}"
                made.append(dict(self))

        import types
        from pearnly_erp_portal.express import push as push_module
        with mock.patch.object(frappe, "get_doc", lambda body: Doc(body), create=True), \
                mock.patch.object(frappe.db, "sql", side_effect=lambda q, v=None, as_dict=False: (
                    [[0]] if "COUNT(*) FROM" in q else None if q.lstrip().startswith("UPDATE") else
                    [types.SimpleNamespace(receipts=2, count=2, total=150, vat=0)])), \
                mock.patch.object(frappe.db, "sql_list", lambda q, v: ["R1", "R2"], create=True), \
                mock.patch.object(frappe.db, "set_value", lambda *a, **k: None), \
                mock.patch.object(push_module, "queue", lambda doctype, name: queued.append(name)):
            name = self.pos_day.summarize_refunds("CO-1", "2026-10-25", "PDS-7")
        self.assertEqual((made[0]["doc_kind"], made[0]["against"], made[0]["day"]), ("SR", "PDS-7", "2026-10-25"))
        self.assertEqual(queued, [name])

    def test_receipts_split_vat_line_by_line_and_the_day_adds_the_lines_up(self):
        """主会话 10-25：标价含税。增值税登记户按小票每一行拆（商品勾了「คิด VAT」才拆 7/107，免税为 0），整单折扣按行摊，
        应收合计不变；退货按原行比例；日汇总合计各行税额、明细交税前；还不知道是不是登记户就停下问一次。"""
        from pearnly_erp_portal.cashier import contracts as cashier
        D = Decimal
        # 含免税商品：107（应税）+ 50（免税）→ 只有应税那行 7
        self.assertEqual(cashier.line_vats([D("107"), D("50")], [True, False]), [D("7.00"), D("0")])
        # 整单折扣 15.70 按行金额摊：应税行摊 10.70 → (107 − 10.70) × 7/107 = 6.30
        self.assertEqual(cashier.line_vats([D("107"), D("50")], [True, False], D("15.70")), [D("6.30"), D("0")])
        self.assertEqual(cashier.included_vat(D("100")), D("6.54"))
        # 退货按原行：原行 3 件税 21，退 1 件 → 7
        self.assertEqual(cashier.refund_line_vat(D("21"), D("3"), D("1")), D("7.00"))
        self.assertEqual(cashier.refund_line_vat(D("0"), D("3"), D("1")), D("0.00"))
        # 日汇总：合计 157、税 7（各行之和），明细是各行税前额；带税写
        body = self.summary_body([("A", "1", "100"), ("B", "1", "50")], [], "157", vat="7")
        self.assertEqual((body["vat"], body["total"], body["has_vat"]), ("7.00", "157.00", True))
        self.assertEqual([line["amount"] for line in body["items"]], ["100.00", "50.00"])
        self.assertNotIn("vat_fields", body)  # 交进来的行没有免税的：应税基数照整张税前
        # 混有免税商品（免税行净额 50）：销项税记录 AMT01 只记应税部分，免税部分记 AMTRAT0（验收实录第 10 条，Express 原生写法）；
        # 免税行标出来，CC 桌面版明细记 VATCOD '0'、单头记 AMTRAT0
        mixed = [("A", "1", "100"), ("B", "1", "50", "0")]
        body = self.summary_body(mixed, [], "157", vat="7", exempt="50")
        self.assertEqual(body["vat_fields"], {"AMT01": "100.00", "AMTRAT0": "50.00"})
        self.assertEqual([bool(item.get("vat_exempt")) for item in body["items"]], [False, True])
        # 有整单折扣（复核 10-26）：应税 107 + 免税 50、折 15.70，收银小票按含税额摊折扣，免税净额 45.00、税 6.30；明细两组各自摊，
        # 免税行 45.00 = AMTRAT0、应税行 90.00 = AMT01（原来统一按比例摊成 44.79 / 90.21，与销项税记录对不上）
        body = self.summary_body([("A", "1", "100.70"), ("B", "1", "50", "0")], [], "141.30", vat="6.30", exempt="45.00")
        self.assertEqual([line["amount"] for line in body["items"]], ["90.00", "45.00"])
        self.assertEqual(body["vat_fields"], {"AMT01": "90.00", "AMTRAT0": "45.00"})
        # 账套没开逐行 VAT、这家公司还没定：停下问一次（按商品免税拆开写 / 照账套整张计税），记住复用
        held = self.summary_body(mixed, [], "157", vat="7", exempt="50", exempt_mode=None)
        self.assertEqual(held["hold"], "choice_needed:exempt_mode")
        self.assertEqual([option["code"] for option in held["needed"][0]["options"]], ["split", "whole"])
        # 选了照账套整张计税（主会话 10-26 选 A）：同 Express 没开逐行 VAT 的账套，整张按含税价倒算 157 × 7/107 = 10.27、税前 146.73
        # （原生 HS0000041），合计不变；不拆、明细不标免税
        body = self.summary_body([("A", "1", "100", "7"), ("B", "1", "50", "0")], [], "157", vat="7", exempt="50", exempt_mode="whole")
        self.assertNotIn("vat_fields", body)
        self.assertFalse(any(item.get("vat_exempt") for item in body["items"]))
        self.assertEqual((body["vat"], body["total"], body["subtotal"]), ("10.27", "157.00", "146.73"))
        # 各行税前 = 收银小票含税额 107 / 50 × 100/107（同原生整张计税），CC 桌面版摊回的含税额就是 107 / 50
        self.assertEqual([line["amount"] for line in body["items"]], ["100.00", "46.73"])
        # 整张计税下全是免税商品的一天：不倒算出税，照免税写（原生对全免税的单不计税）
        body = self.summary_body([("B", "1", "50", "0")], [], "50", vat="0", exempt="50", exempt_mode="whole")
        self.assertEqual((body["vat"], body["has_vat"]), ("0.00", False))
        self.assertNotIn("vat_fields", body)
        # 整张计税下全是应税商品的一天：没有免税、不问，税额照小票 107 × 7/107 = 7.00
        for mode in (None, "whole"):
            body = self.summary_body([("A", "1", "107")], [], "107", vat="7", exempt_mode=mode)
            self.assertNotIn("hold", body)
            self.assertEqual((body["vat"], body["total"], body["has_vat"]), ("7.00", "107.00", True))
            self.assertNotIn("vat_fields", body)
        # 整张都是免税的（登记户）：也带金额栏，AMT01 0、AMTRAT0 全额（同原生 SR002100392），CC 桌面版照样写销项税记录
        body = self.summary_body([("B", "1", "50", "0")], [], "50", vat="0", exempt="50")
        self.assertEqual((body["vat_fields"], body["has_vat"]), ({"AMT01": "0.00", "AMTRAT0": "50.00"}, False))
        # 不是登记户：小票税额全是 0，日汇总不带税
        body = self.summary_body([("A", "1", "107", "0")], [], "107", vat="0", registered="no")
        self.assertEqual((body["vat"], body["has_vat"]), ("0.00", False))
        self.assertNotIn("vat_fields", body)  # 非登记户：没有免税这回事，不标
        self.assertFalse(any(item.get("vat_exempt") for item in body["items"]))
        # 还不知道：停下，在单据上问一次「该公司是增值税登记户吗」
        held = self.summary_body([("A", "1", "107")], [], "107", registered="")
        self.assertEqual(held["hold"], "choice_needed:vat_registered")
        self.assertEqual([option["code"] for option in held["needed"][0]["options"]], ["yes", "no"])

    def test_the_exempt_mode_follows_the_book_and_is_asked_once_when_line_vat_is_off(self):
        """主会话 10-26：账套开了逐行 VAT（ISINFO.VAT_INITEM = Y）或电脑还没回报这一项（旧版 CC）→ 拆开写；没开的按公司问一次、记住复用。"""
        import types
        from pearnly_erp_portal.express import choices, facts, push, target
        remembered = {}
        for initem, chosen, want in ((None, None, "split"), ("Y", None, "split"), ("", None, None), ("N", "whole", "whole"),
                                     ("", "split", "split")):
            remembered.clear()
            if chosen:
                remembered[("CO-1", "exempt_mode", "company")] = chosen
            with mock.patch.object(push, "_company", lambda name: types.SimpleNamespace(name=name), create=True), \
                    mock.patch.object(target, "pick", lambda row, day, wanted=None: {"book": {"key": "BK"}}), \
                    mock.patch.object(facts, "load", lambda key: {"facts": {} if initem is None else {"vat_initem": initem}}), \
                    mock.patch.object(choices, "chosen", lambda company, kind, subject, book: remembered.get((company, kind, subject), "") if book == "BK" else ""):
                self.assertEqual(self.pos_day._exempt_mode("CO-1", "2026-10-24")[0] or None, want, (initem, chosen))

    def test_the_vat_status_comes_from_the_revenue_department_and_is_unknown_on_any_failure(self):
        """查到 VAT 登记 → 是；其余都记「未知」，走单据上问一次，不挡建公司和写单（主会话 10-26）。税号存在没登记的也不替人记「不是」
        （主会话 12-23）。按总店查，同公司页的「查询」，不看公司的分店号。"""
        import types
        utils = sys.modules.setdefault("frappe.utils", types.ModuleType("frappe.utils"))  # 替身没有的两个工具补上（只读不改）
        for name in ("add_days", "now_datetime"):
            if not hasattr(utils, name):
                setattr(utils, name, lambda *a: None)
        from pearnly_core.revenue_department import service as core
        from pearnly_erp_portal.masters import company as companies, rd
        for result, state in (({"ok": True, "data": {}}, "yes"), ({"ok": False, "error": "not_vat_registered"}, ""),
                              ({"ok": False, "error": "rd_unreachable"}, ""), ({"ok": False, "error": "not_found"}, "")):
            asked = []
            with mock.patch.object(core, "lookup", lambda *a, result=result, **k: asked.append(a) or result), \
                    mock.patch.object(rd, "_DocTypeCache", lambda: None):
                self.assertEqual(companies._rd_vat("0105545112901"), state)
            self.assertEqual(asked, [("0105545112901",)])
        with mock.patch.object(rd, "lookup", side_effect=TimeoutError("rd")), \
                mock.patch.object(frappe, "log_error", lambda **k: None, create=True), \
                mock.patch.object(frappe, "get_traceback", lambda: "tb", create=True):
            self.assertEqual(companies._rd_vat("0105545112901", network=True), "")
        self.assertEqual(companies._rd_vat(""), "")

    def test_what_a_person_chose_while_the_office_was_asked_stays(self):
        """问税务局那几秒里有人在公司页选了「不是」或改了税号：查回来的「是」不盖上去。"""
        companies = self.pos_day.companies
        row = lambda state, tax_id="0105545112901": types.SimpleNamespace(vat_registered=state, tax_id=tax_id)  # noqa: E731
        for after, want, saved in ((row(""), "yes", 1), (row("no"), "no", 0), (row("", "0105546015062"), "", 0), (None, "", 0)):
            wrote = []
            with mock.patch.object(frappe.db, "get_value", lambda *a, for_update=False, **k: after if for_update else row(""), create=True), \
                    mock.patch.object(frappe.db, "set_value", lambda *a, **k: wrote.append(a), create=True), \
                    mock.patch.object(companies, "_rd_vat", lambda tax_id, network=False: "yes"), \
                    mock.patch.object(companies, "_vat_changed", lambda company: None):
                self.assertEqual(companies.vat_registered("CO-1", lookup=True), want)
            self.assertEqual(len(wrote), saved)

    def test_an_upgrade_drops_the_old_not_found_answers_only(self):
        """旧版误存的「查不到」升级时清掉，查到了的留着：不然人点「查询」核对，读到的还是旧的错结果。"""
        from pearnly_erp_portal.patches import v1_39_drop_failed_tax_lookups as patch

        for there, want in ((True, [("ERP Tax Lookup Cache", {"is_success": 0})]), (False, [])):
            deleted = []
            with mock.patch.object(frappe.db, "table_exists", lambda table: there, create=True), \
                    mock.patch.object(frappe.db, "delete", lambda table, filters: deleted.append((table, filters)), create=True):
                patch.execute()
            self.assertEqual(deleted, want)

    def test_the_tax_office_is_asked_at_night_and_never_while_someone_waits(self):
        """12-23：准备日汇总时当场问税务局，连不上时点一次提交要等 40 秒。单据准备只看记着的，每晚合成前才去问。"""
        companies, asked = self.pos_day.companies, []
        with mock.patch.object(companies, "vat_registered", lambda company, lookup=False: asked.append(lookup) or ""), \
                mock.patch.object(frappe.db, "get_value", lambda *a, **k: types.SimpleNamespace(company="CO-1", doc_kind="HS"), create=True), \
                mock.patch("pearnly_erp_portal.express.conversation.recorded", lambda row: ""):
            self.assertEqual(self.pos_day.document("PDS-1", "x")["hold"], "choice_needed:vat_registered")
        self.assertEqual(asked, [False])
        for days, groups, want in ((["2026-10-24"], [], [("CO-1", True), "2026-10-24"]), ([], [], []),
                                   ([], [types.SimpleNamespace(day="2026-10-25", against="PDS-7")], [("CO-1", True), "PDS-7"])):
            done = []
            with mock.patch.object(self.pos_day, "linked_companies", lambda: [types.SimpleNamespace(name="CO-1")]), \
                    mock.patch.object(self.pos_day, "pending_days", lambda company, today: days), \
                    mock.patch.object(self.pos_day, "refund_groups", lambda company, today: groups), \
                    mock.patch.object(companies, "vat_registered", lambda company, lookup=False: done.append((company, lookup))), \
                    mock.patch.object(self.pos_day, "summarize", lambda company, day: done.append(day)), \
                    mock.patch.object(self.pos_day, "summarize_refunds", lambda company, day, against: done.append(against)), \
                    mock.patch.object(frappe.utils, "nowdate", lambda: "2026-10-26", create=True), \
                    mock.patch.object(frappe.db, "commit", lambda: None, create=True):
                self.pos_day.nightly()
            self.assertEqual(done, want)
        # 税务局连不上、一家一家等满：到时候就不再问，后面的公司照样当晚合成
        clock, done = iter([0, 0, 59, 60, 60]), []
        with mock.patch.object(self.pos_day, "time", types.SimpleNamespace(monotonic=lambda: next(clock))), \
                mock.patch.object(self.pos_day, "linked_companies", lambda: [types.SimpleNamespace(name=f"CO-{n}") for n in range(1, 5)]), \
                mock.patch.object(self.pos_day, "pending_days", lambda company, today: ["2026-10-24"]), \
                mock.patch.object(self.pos_day, "refund_groups", lambda company, today: []), \
                mock.patch.object(companies, "vat_registered", lambda company, lookup=False: done.append("ask " + company)), \
                mock.patch.object(self.pos_day, "summarize", lambda company, day: done.append(company)), \
                mock.patch.object(frappe.utils, "nowdate", lambda: "2026-10-26", create=True), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            self.pos_day.nightly()
        self.assertEqual(done, ["ask CO-1", "CO-1", "ask CO-2", "CO-2", "CO-3", "CO-4"])

    def test_a_non_vat_company_keeps_every_receipt_line_at_zero(self):
        from pearnly_erp_portal.cashier import vat
        lines = [{"product": "P1", "line_total": Decimal("107")}]
        with mock.patch.object(vat.companies, "vat_registered", lambda company, lookup=False: "no"):
            self.assertEqual(vat.sale_line_vats("CO-1", lines), [Decimal(0)])
        with mock.patch.object(vat.companies, "vat_registered", lambda company, lookup=False: "yes"), \
                mock.patch.object(vat, "_taxable", lambda products: {"P1": True}):
            self.assertEqual(vat.sale_line_vats("CO-1", lines), [Decimal("7.00")])

    def test_an_ordinary_sale_carries_no_day_facts(self):
        page = E.pages(E.checked(doc(direction="sales", paid=True)))[0]
        self.assertNotIn("_extraction_audit", page)



class PrintedTotal(PushModule):
    """2026-11-03「CC 通用疑难处理」ERP 侧护栏：识别来的采购 / 销售单（单上有识别标记 ``ocr_review``）票面合计没有、或与单据
    合计对不上，Express 直写、代录交单、代录预检都停下进待处理，不准备、不排写账件（缺页的单明细不全，单据合计自洽却不完整，
    原来照写进 Express）。手工录的单、上线前的老单没有标记，照旧；票面合计印的是扣了预扣税的实付额也算对上。"""

    MARK = '{"codes":["total_missing"],"total":null}'

    def document(self, doctype=None, **extra):
        doctype = doctype or self.push.PURCHASE
        docs = fake.STATE.db.table(doctype)
        docs["PI-1"] = {"name": "PI-1", "creation": "2026-11-03 09:00:00", "status": self.push.ready(doctype),
                        "owner": "a@x", "company": "CO-1", "ledger_state": "queued", "ledger_job": None,
                        "ledger_reason": "", "grand_total": 41589.83, "net_payable": 41589.83, **extra}
        return docs["PI-1"]

    def send(self, doctype=None, operator=None):
        from unittest import mock
        with mock.patch.object(self.push, "document", side_effect=AssertionError("must not build")), \
                mock.patch.object(self.push.prepare, "prepare", side_effect=AssertionError("must not prepare")), \
                mock.patch.object(self.push.jobs, "enqueue", side_effect=AssertionError("must not queue")), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            return self.push.send(doctype or self.push.PURCHASE, "PI-1", operator=operator)

    def test_a_due_date_alone_does_not_make_a_manual_document_a_recognised_one(self):
        from pearnly_erp_portal.express import printed

        for review, want in ((None, False), ("", False), ('{"due":"2027-01-14"}', False), (self.MARK, True), ("bad", True),
                             ('{"codes":[],"total":1,"due":"2027-01-14"}', True)):
            self.assertEqual(printed.recognised(review), want, review)

    def test_the_due_date_goes_down_only_when_the_document_or_a_person_gave_it(self):
        """采购网页表单的到期日有按设置带出的默认：票面写了或人填了（标记 ``due``，提交时由 ``due_given`` 换成）才下发，改过的以改后的为准；销售单没有默认，有就用。"""
        mark = json.dumps({"codes": [], "due": "2027-01-14"})
        sales, purchase = self.push.SALES, self.push.PURCHASE
        for doctype, doc, want in ((sales, {"due_date": "2027-01-14"}, "2027-01-14"), (sales, {}, ""),
                                   (purchase, {"due_date": "2026-12-15"}, ""), (purchase, {"ocr_review": mark}, ""),
                                   (purchase, {"due_date": "2027-01-20", "ocr_review": mark}, "2027-01-20"),
                                   (purchase, {"due_date": "2027-01-14", "source": "line"}, ""),  # LINE 单在网页打开：默认值
                                   (purchase, {"due_date": "2027-01-14", "due_given": 1}, "2027-01-14"),
                                   (purchase, {"due_date": "2027-01-14", "due_given": 0}, ""),
                                   (purchase, {"due_date": "2027-01-14", "ocr_review": "bad"}, "")):
            self.assertEqual(self.push.due_of(doctype, doc), want, doc)

    def test_the_printed_credit_days_never_go_to_a_party_shared_by_many(self):
        """「一般供应商」「散客」是好多家共用的档：不能记某一张票上印的账期（12-24）。"""
        review = '{"codes":[],"total":107.0,"printed_credit_days":30}'
        with mock.patch.object(self.push, "_", lambda text, lang=None: text):
            for party, want in (({"name": "บริษัท ทดสอบ จำกัด"}, 30), ({"name": "General supplier"}, 0), ({"name": "Walk-in customer"}, 0),
                                ({"name": "A", "walk_in": True}, 0)):
                self.assertEqual(self.push._term_days(review, party), want, party)
            self.assertEqual(self.push._term_days('{"due":"2027-01-14"}', {"name": "A"}), 0)

    def test_the_pure_rule(self):
        hold = E.printed_hold
        self.assertIsNone(hold(False, None, 100))                      # 手工单 / 老单：不核对
        self.assertEqual(hold(True, None, 100), E.PRINTED_TOTAL_MISSING)
        self.assertEqual(hold(True, 0, 100), E.PRINTED_TOTAL_MISSING)  # 金额栏空着存成 0
        self.assertEqual(hold(True, "44372.47", "41589.83"), E.PRINTED_TOTAL_MISMATCH)
        self.assertIsNone(hold(True, "107.00", Decimal("107.005")))     # 容差同识别核对
        self.assertIsNone(hold(True, 104, 107, net_payable=104))       # 票面印的是扣预扣税后的实付额
        self.assertEqual(hold(True, 105, 107, net_payable=104), E.PRINTED_TOTAL_MISMATCH)

    def test_a_tax_invoice_on_which_only_the_total_was_read_is_held_until_someone_settles_its_vat(self):
        """D-51：正式税票只读到总额，Cowork 停下交人，ERP 原来按没有税写进账本。两个产品同一判据（`tax_documents.ledger_guard`）。"""
        import json
        from pearnly_erp_portal.express import printed
        from pearnly_erp_portal.recognition import checks
        only = {"printed": {"total": 107}, "voucher_kind": "tax_invoice", "document_type": "tax_invoice"}
        for result, held in ((only, True), ({**only, "voucher_kind": "receipt_tax_invoice"}, True), ({**only, "voucher_kind": "bill_invoice"}, False),
                             ({"printed": {"total": 107}}, False), ({**only, "voucher_kind": "receipt_tax_invoice", "document_type": "simplified_tax_invoice"}, False), ({**only, "printed": {"total": 107, "subtotal": 107}}, False),
                             ({**only, "printed": {"total": 107, "vat": 7}}, False)):
            marks = checks.marks(result)
            self.assertEqual(printed.vat_unread(marks["ocr_review"]), held, result)
            for doctype in (self.push.PURCHASE, self.push.SALES):
                self.document(doctype, **marks, grand_total=107, vat_amount=0)
                self.assertEqual(printed.hold(doctype, "PI-1"), E.PRINTED_VAT_MISSING if held else None, (doctype, result))
                self.document(doctype, **marks, grand_total=107, vat_amount=7)  # 人补了税额
                self.assertIsNone(printed.hold(doctype, "PI-1"), (doctype, result))
        review = checks.marks({**only, "printed_due": "2026-12-31"})["ocr_review"]
        self.assertEqual(json.loads(printed.vat_seen(review)), {"codes": [], "total": 107.0, "due": "2026-12-31"})
        for same in (None, "", "bad", self.MARK):
            self.assertEqual(printed.vat_seen(same), same)

    def test_only_the_confirmation_on_the_document_page_lets_it_through(self):
        from unittest import mock
        from pearnly_erp_portal.express import printed
        review = '{"codes":[],"total":107.0,"vat_unread":true}'
        row = self.document(ocr_review=review, printed_total=170, grand_total=107, vat_amount=0, ledger_state="held", ledger_reason=E.PRINTED_TOTAL_MISMATCH)
        with mock.patch.object(self.push, "send") as sent, mock.patch.object(frappe.db, "commit", lambda: None, create=True), \
                mock.patch.object(frappe, "get_doc", mock.MagicMock()), mock.patch.object(frappe, "as_json", str, create=True):
            printed.set_total(self.push.PURCHASE, "PI-1", 107)  # 改正合计不算确认没有税
            self.assertEqual(printed.hold(self.push.PURCHASE, "PI-1"), E.PRINTED_VAT_MISSING)
            row.update(ledger_state="held", ledger_reason=E.PRINTED_VAT_MISSING)
            printed.set_total(self.push.PURCHASE, "PI-1", 107, without_vat=True)
            self.assertIsNone(printed.hold(self.push.PURCHASE, "PI-1"))
            self.assertEqual(sent.call_count, 2)

    def test_a_recognized_document_without_its_printed_total_is_held_before_express(self):
        """BJC 第 7 页那张（缺第 2 页）：票面合计没读到，ERP 按已有明细算出 41,589.83，原来照写进 Express。"""
        row = self.document(ocr_review=self.MARK, printed_total=0)
        self.assertEqual(self.send(), {"status": "held", "reason": E.PRINTED_TOTAL_MISSING})
        self.assertEqual((row["ledger_state"], row["ledger_reason"]), ("held", E.PRINTED_TOTAL_MISSING))
        self.assertTrue(E.needs_person(row["ledger_state"], row["ledger_reason"]))  # 进待处理，不每分钟自己再试

    def test_a_printed_total_that_differs_from_the_document_is_held_for_direct_and_operator_writes(self):
        for doctype in (self.push.PURCHASE, self.push.SALES):
            for operator in (None, {"id": "b1", "index": 1, "total": 1}):
                row = self.document(doctype, ocr_review=self.MARK, printed_total=44372.47)
                self.assertEqual(self.send(doctype, operator), {"status": "held", "reason": E.PRINTED_TOTAL_MISMATCH})
                self.assertEqual(row["ledger_reason"], E.PRINTED_TOTAL_MISMATCH, (doctype, operator))

    def test_operator_precheck_reports_the_hold_without_preparing(self):
        from unittest import mock
        self.document(ocr_review=self.MARK, printed_total=44372.47)
        with mock.patch.object(self.push, "_prepare_body", side_effect=AssertionError("must not prepare")):
            self.assertEqual(self.push.prepare_only(self.push.PURCHASE, "PI-1"), {"hold": E.PRINTED_TOTAL_MISMATCH})

    def test_matching_totals_and_unmarked_documents_still_write(self):
        from unittest import mock
        for extra in ({"ocr_review": self.MARK, "printed_total": 41589.83}, {"printed_total": 0},
                      {"ocr_review": None, "printed_total": 99}):
            self.document(**extra)
            made = []
            with mock.patch.object(self.push, "document", lambda doctype, name: {"ref": "PI-1@x", "number": "PI-1"}), \
                    mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                    mock.patch.object(self.push, "_prepare_body", lambda doctype, company, body:
                                      ({"payload": {"payload_version": 4}, "book": {"key": "BK"}}, None, None)), \
                    mock.patch.object(self.push, "actor_of", lambda *a: "a@x"), \
                    mock.patch.object(self.push.jobs, "of_source", lambda *a: []), \
                    mock.patch.object(self.push.jobs, "enqueue", lambda **kw: made.append(kw) or {"job": "J1"}), \
                    mock.patch.object(frappe.db, "commit", lambda: None, create=True):
                self.assertEqual(self.push.send(self.push.PURCHASE, "PI-1"), {"status": "sent"}, extra)
            self.assertEqual(len(made), 1, extra)

    def test_a_filled_in_conversion_express_cannot_hold_stops_before_the_queue(self):
        """2.5 × 0.3333 = 0.83325（D-48 / D-50）：不舍入、不排写账件，单上写明数量无效。"""
        from unittest import mock
        row = self.document(printed_total=0)
        line = {"qty": "2.5", "unit": "กล่อง", "factor": "0.3333", "amount": "20.00", "item_mode": "stock_item"}
        with mock.patch.object(self.push, "document", lambda doctype, name: {"ref": "PI-1@x", "number": "PI-1"}), \
                mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                mock.patch.object(self.push, "_prepare_body", lambda doctype, company, body:
                                  ({"payload": {"payload_version": 7, "items": [line]}, "book": {"key": "BK"}}, None, None)), \
                mock.patch.object(self.push, "adopt_units", lambda *a: None), \
                mock.patch.object(self.push, "_told_lines", lambda *a: {0: ("ชิ้น", Decimal("0.3333"))}), \
                mock.patch.object(self.push.jobs, "enqueue", side_effect=AssertionError("must not queue")), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            self.assertEqual(self.push.send(self.push.PURCHASE, "PI-1")["status"], "failed")
        self.assertEqual(row["ledger_state"], E.FAILED)
        self.assertIn("INVALID_QUANTITY", row["ledger_reason"])

    def test_a_quantity_that_does_not_fit_says_which_line_whoever_notices_first(self):
        """换不尽的行：写账规则先看见（只说小数太多）也好、准备好了也好，单上留的都是说得出哪一行的那句（D-97 × D-50）。"""
        import sys
        from unittest import mock
        from pearnly_core.express_rules.push import desktop_units
        why = "ERR_EXPRESS_LINE_QTY_UNIT:1|25|ชิ้น|2.083333|กล่อง|Water"
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.express.masters": mock.MagicMock()}):
            for found, wanted in (({"hold": desktop_units.FINE_QTY, "book": {"key": "BK"}}, {"failed": why, "book": {"key": "BK"}}),
                                  ({"payload": {}, "book": {}}, {"failed": why, "book": {}}), ({"hold": "no_book"}, {"hold": "no_book"})):
                with mock.patch.object(self.push.prepare, "prepare", lambda *a, found=found: found):
                    self.assertEqual(self.push._prepare_body(self.push.PURCHASE, None, {self.push.UNFIT_KEY: why})[0], wanted)

    def test_the_hold_reasons_have_words_on_the_document_and_in_pending(self):
        from pearnly_erp_portal.express import pending
        js = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/transactions.js").read_text(encoding="utf-8")
        words = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/i18n/messages.tsv").read_text(encoding="utf-8")
        for code in (E.PRINTED_TOTAL_MISSING, E.PRINTED_TOTAL_MISMATCH, E.PRINTED_VAT_MISSING):
            key = pending.REASONS[code]
            self.assertIn(f'"{code}": "{key}"', js)
            self.assertIn(f"\t{key}\n", words)


class PrintedTotalRecognition(unittest.TestCase):
    """识别结果落到单据上的两栏（`recognition.checks.marks`）：网页识别、LINE 卡片建单、LINE 页面提交都带上；采购 / 销售入账接收。"""

    def test_marks_keep_the_read_total_and_review_codes(self):
        from pearnly_erp_portal.recognition import checks
        marks = checks.marks({"printed": {"subtotal": "38869.00", "vat": "2720.83", "total": None},
                              "review": ["total_missing"]})
        self.assertEqual(marks["printed_total"], None)
        self.assertEqual(json.loads(marks["ocr_review"]), {"codes": ["total_missing"], "total": None})
        self.assertEqual(checks.marks({"printed": {"total": "1,070.00"}})["printed_total"], 1070.0)
        kept = json.loads(checks.marks({}, read=("ร้าน ก", "0105546015062"))["ocr_review"])["party"]
        self.assertEqual(kept, {"read_name": "ร้าน ก", "read_tax": "0105546015062"})
        self.assertNotIn("party", json.loads(checks.marks({}, read=(None, ""))["ocr_review"]))

    def test_every_recognition_path_carries_the_marks_and_entry_accepts_them(self):
        base = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
        read = lambda path: (base / path).read_text(encoding="utf-8")
        self.assertIn("result.update(marks(result))", read("purchasing/recognition.py"))
        self.assertIn("**marks(result)}", read("sales/recognition.py"))
        intake = read("integrations/intake.py")
        # LINE 卡片建单：采购、销售都带识别标记（CC 里手工新建的票没有文件、没识别，不带：P3 11-30）；认指纹不认原图，
        # 原图满 180 天清掉后照样核票面合计（12-26）
        self.assertIn("marks = _recogniser(doc.direction).marks(result) if recognized(doc) else {}", intake)
        self.assertEqual(intake.count("**marks)"), 2)
        self.assertIn('payload["ocr_review"] = _recogniser(doc.direction).marks(', intake)  # 页面提交：服务端补标记
        for path in ("purchasing/entry.py", "sales/entry.py"):
            head = read(path).split("HEAD_FIELDS = (", 1)[1].split(")", 1)[0]
            self.assertIn('"printed_total"', head, path)
            self.assertIn('"ocr_review"', head, path)
        for slug in ("purchase_document", "erp_sales_document"):
            meta = json.loads(read(f"pearnly_erp_portal/doctype/{slug}/{slug}.json"))
            fields = {field["fieldname"]: field for field in meta["fields"]}
            self.assertEqual((fields["printed_total"]["fieldtype"], fields["printed_total"].get("read_only")), ("Currency", None))
            self.assertEqual((fields["ocr_review"].get("hidden"), fields["ocr_review"].get("read_only")), (1, 1))
            self.assertEqual(meta.get("track_changes"), 1, slug)  # 谁、何时改了票面合计查版本记录


class ExpressWaiting(PushModule):
    """排队中的单此刻在等 Express 关闭（有人开着这本账套，11-12）：网页列表的这一页与单据的 Express 弹窗多带只读的
    ``ledger_waiting`` / ``waiting``（读的时候算，`cc_desktop.jobs.express_wait_many`，一次查完）；单据上的 ``ledger_reason``
    不写（排队中时照旧是空的）。"""

    def setUp(self):
        super().setUp()
        # 这里第一次导入的 ERP 模块（`express.api` 及它带进来的）用完就卸掉：它们按导入时的 frappe.utils 替身绑定函数，
        # 留着会改变后面的测试类看到的模块
        before = set(sys.modules)

        def unload():
            for name in sorted(set(sys.modules) - before, reverse=True):
                if name.startswith("pearnly_erp_portal."):
                    parent, _dot, child = name.rpartition(".")
                    sys.modules.pop(name)
                    if getattr(sys.modules.get(parent), child, None) is not None:
                        delattr(sys.modules[parent], child)
        self.addCleanup(unload)

    def job(self, name, *, status="queued", reason="ACCOUNT_BUSY_LOCKED", ago=10):
        from datetime import timedelta
        from pearnly_core.cc_desktop import devices, documents
        from pearnly_core.cc_desktop.wire import ack_rules
        fake.STATE.db.table(documents.JOB)[name] = {
            "name": name, "status": status, "reason": reason, "book_key": "B",
            "lease_expires_at": devices.now() - timedelta(seconds=ago)
            + timedelta(seconds=ack_rules.EXPRESS_OPEN_REST_SECONDS)}

    def documents(self):
        from pearnly_core.cc_desktop.wire import ack_rules
        table = fake.STATE.db.table("Purchase Document")
        for name, state, job in (("PUR-1", "queued", "J1"), ("PUR-2", "queued", "J2"), ("PUR-3", "queued", None),
                                 ("PUR-4", "held", "J4"), ("PUR-5", "queued", "J5"), ("PUR-6", "written", "J6")):
            table[name] = {"name": name, "ledger_state": state, "ledger_job": job, "ledger_reason": ""}
        self.job("J1")
        self.job("J2", ago=ack_rules.EXPRESS_OPEN_SHOWN_SECONDS + 1)   # 电脑 90 秒没再回报：回到普通的排队中
        self.job("J4", status="manual")
        self.job("J5", reason="")                                       # 别的等待（另一台电脑在写）不算
        self.job("J6", status="success")
        return [Row(name=name, ledger_state=row["ledger_state"]) for name, row in table.items()]

    def test_a_page_of_documents_is_marked_in_one_go(self):
        from pearnly_erp_portal.express import waiting
        rows = self.documents()
        asked = []
        real = frappe.get_all
        with mock.patch.object(frappe, "get_all", lambda doctype, **kw: asked.append(doctype) or real(doctype, **kw)):
            self.assertIs(waiting.mark("Purchase Document", rows), rows)
        self.assertEqual({row["name"]: row.get("ledger_waiting") for row in rows},
                         {"PUR-1": "express_open", "PUR-2": None, "PUR-3": None, "PUR-4": None, "PUR-5": None,
                          "PUR-6": None})
        # 这一页排队中的单一次、写账件两次（在等 Express 关闭的、写着时要撤的 12-22），不随张数变
        self.assertEqual(asked, ["Purchase Document", "Pearnly CC Job", "Pearnly CC Job"])
        self.assertTrue(all("ledger_job" not in row for row in rows))       # 任务名不带给页面
        self.assertEqual(fake.STATE.db.table("Purchase Document")["PUR-1"]["ledger_reason"], "")   # 单据上不写原因
        # 这一页没有排队中的单：不查
        asked.clear()
        with mock.patch.object(frappe, "get_all", lambda doctype, **kw: asked.append(doctype) or real(doctype, **kw)):
            waiting.mark("Purchase Document", [Row(name="PUR-4", ledger_state="held"), Row(name="POS-1")])
            waiting.mark("Purchase Document", [])
        self.assertEqual(asked, [])

    def test_receipts_are_marked_by_their_day_summary(self):
        from pearnly_erp_portal.express import waiting
        fake.STATE.db.table("ERP POS Day Summary")["PDS-1"] = {"name": "PDS-1", "ledger_state": "queued",
                                                               "ledger_job": "J1"}
        self.job("J1")
        rows = [Row(name="POS-1", express_summary="PDS-1", ledger_state="queued"),
                Row(name="POS-2", express_summary="PDS-1", ledger_state="queued"),
                Row(name="POS-3", express_summary="", ledger_state="")]
        waiting.mark("ERP POS Day Summary", rows, key="express_summary")
        self.assertEqual([row.get("ledger_waiting") for row in rows], ["express_open", "express_open", None])

    def api(self):
        utils = sys.modules["frappe.utils"]
        for name, value in (("now", lambda: "2026-10-24 00:00:00"), ("flt", lambda v, *a: float(v or 0)),
                            ("cint", lambda v: int(v or 0)), ("getdate", lambda v=None: v), ("add_days", lambda d, n: d)):
            setattr(utils, name, getattr(utils, name, value))
        from pearnly_erp_portal.express import api
        return api

    def view(self, **values):
        api = self.api()
        base = {"name": "PUR-1", "company": "CO-1", "ledger_state": "queued", "ledger_job": "J1", "ledger_book": None,
                "ledger_docnum": "", "ledger_reason": "", "ledger_needed": None}
        row = Row({**base, **values})
        with mock.patch.object(api.guard, "has", lambda capability, user=None: True):
            return api._view(values.pop("doctype", "Purchase Document"), row)

    def test_the_express_dialog_says_the_document_waits_for_express(self):
        from pearnly_core.cc_desktop.wire import ack_rules
        self.job("J1")
        view = self.view()
        self.assertEqual((view["state"], view["waiting"], view["reason"]), ("queued", "express_open", ""))
        self.assertEqual((view["can_answer"], view["can_retry"]), (False, False))
        self.job("J1", ago=ack_rules.EXPRESS_OPEN_SHOWN_SECONDS + 1)
        self.assertEqual(self.view()["waiting"], "")           # 过期：普通的排队中
        self.job("J1", status="leased")
        self.assertEqual(self.view()["waiting"], "")           # 被领走在写
        self.job("J1")
        self.assertEqual(self.view(ledger_state="held")["waiting"], "")   # 单已经不是排队中
        self.assertEqual(self.view(ledger_job=None)["waiting"], "")

    def test_a_void_waiting_for_express_says_so_too(self):
        # 已写进 Express 又在 ERP 作废的出入库单：Express 作废原单那一件在等 Express 关闭
        self.job("JV")
        view = self.view(doctype="ERP Stock Entry", ledger_state="written", ledger_docnum="OU1", ledger_job="J0",
                         ledger_void_state="queued", ledger_void_job="JV", ledger_void_reason="")
        self.assertEqual((view["void"], view["waiting"]), ("queued", "express_open"))
        view = self.view(doctype="ERP Stock Entry", ledger_state="written", ledger_docnum="OU1", ledger_job="J0",
                         ledger_void_state="held", ledger_void_job="JV", ledger_void_reason="x")
        self.assertEqual(view["waiting"], "")

    def test_a_disconnected_company_is_not_waiting(self):
        self.job("J1")
        fake.STATE.db.table("ERP Company")["CO-1"]["express_enabled"] = 0
        self.assertEqual(self.view()["waiting"], "")

    def test_the_dialog_takes_its_ledger_from_the_document_then_the_company(self):
        """B13（11-14）：同一个账本弹窗按账本来源取文案与调用；来源 = 单据记的账本，没记过看公司（`mrerp.push.handles`）。"""
        api = self.api()
        with mock.patch.object(api.mrerp_push, "handles", lambda company: True):
            self.assertEqual(api.doc_ledger(Row(company="CO-1", ledger_target="mrerp")), "mrerp")
            self.assertEqual(api.doc_ledger(Row(company="CO-1", ledger_target="")), "mrerp")
            self.assertEqual(api.doc_ledger(Row(company="CO-1", ledger_target="express")), "express")
        with mock.patch.object(api.mrerp_push, "handles", lambda company: False):  # 开关关着 / 公司不是 MR.ERP 账本
            self.assertEqual(api.doc_ledger(Row(company="CO-1", ledger_target="mrerp")), "express")
            # 结果停在 MR.ERP 那边的：公司后来改接 Express、断开了，也按 MR.ERP 问人核对（D-182）
            self.assertEqual(api.doc_ledger(Row(company="CO-1", ledger_target="mrerp", ledger_state=E.HELD, ledger_reason="mrerp.result_unknown: X")), "mrerp")
            for state in (E.WRITTEN, E.MISMATCH):  # 写进去了的：单号仍是 MR.ERP 的
                self.assertEqual(api.doc_ledger(Row(company="CO-1", ledger_target="mrerp", ledger_state=state, ledger_docnum="PG1")), "mrerp")
            view = self.view(ledger_target="mrerp", ledger_job=None, ledger_state=E.HELD, ledger_reason="mrerp.result_unknown: X")
            self.assertEqual((view["ledger"], view["can_check"], view["can_retry"]), ("mrerp", True, False))
            self.assertEqual(api.doc_ledger(Row(company="CO-1")), "express")

    def mrerp_view(self, **values):
        api = self.api()
        with mock.patch.object(api.mrerp_push, "handles", lambda company: True):
            return self.view(ledger_target="mrerp", ledger_job=None, **values)

    def test_an_mrerp_document_gets_the_same_dialog_exits(self):
        menu = [{"kind": "mrerp_menu", "subject": "purchase", "options": [{"code": "68", "name": "ซื้อ"}]},
                {"kind": "mrerp_default", "subject": "ap_account", "options": [{"code": "2120-03", "name": "เจ้าหนี้"}]}]
        view = self.mrerp_view(ledger_state="held", ledger_reason="choice_needed:mrerp", ledger_needed=json.dumps(menu))
        self.assertEqual((view["ledger"], view["can_answer"], view["can_retry"]), ("mrerp", True, False))
        self.assertEqual([item["label"] for item in view["needed"]], ["mrerp.menu.purchase", "mrerp.default.ap_account"])
        view = self.mrerp_view(ledger_state="failed", ledger_reason="ERR_MRERP_CASH_SUPPLIER_NOT_CASH")
        self.assertEqual((view["needed"], view["can_answer"], view["can_retry"]), ([], False, True))
        self.assertTrue(self.mrerp_view(ledger_state="held", ledger_reason="mrerp.login_missing")["can_retry"])
        for state, reason in (("held", "mrerp.result_unknown: ERR_TECHNICAL"), ("queued", "mrerp.importing"),
                              ("written", ""), ("mismatch", "")):
            view = self.mrerp_view(ledger_state=state, ledger_reason=reason, ledger_docnum="PG691114-1")
            self.assertEqual((view["can_answer"], view["can_retry"], view["docnum"]), (False, False, "PG691114-1"), state)

    def test_only_ones_own_document_is_opened_by_the_posting_dialog(self):
        """只看自己的人（用户 12-15）知道单号也看不到、动不了同事单据的写账情况：看、选、再写、改票面合计、标处理都经 `_document`。"""
        api = self.api()
        row = {"name": "PUR-1", "company": "CO-1", "owner": "b@x", "doc_date": "2026-12-01"}

        def get_value(doctype, name, fields, as_dict=False):
            return Row({key: row.get(key) for key in fields})

        def throw(message, exc=Exception):
            raise exc(message)

        with mock.patch.object(api.guard, "require", lambda capability: None), mock.patch.object(api.frappe.db, "get_value", get_value), \
                mock.patch.object(api.frappe, "throw", throw), mock.patch.object(api.push, "company_of", lambda d, n: "CO-1"), \
                mock.patch.object(api.companies, "allowed_companies", lambda user=None: ["CO-1"]):
            with mock.patch.object(api.guard, "scope_filters", lambda doctype: {"owner": "a@x"}, create=True):
                for write in (False, True):
                    with self.assertRaises(api.frappe.PermissionError):
                        api._document("Purchase Document", "PUR-1", write=write)
            for mine in ({"owner": "b@x"}, {}):  # 本人的、看全部的
                with mock.patch.object(api.guard, "scope_filters", lambda doctype, mine=mine: mine, create=True):
                    self.assertEqual(api._document("Purchase Document", "PUR-1")["name"], "PUR-1")

    def test_a_day_summary_is_only_for_people_who_see_all_receipts(self):
        """收银日汇总是全天合计：只看自己小票的收银员，待处理清单、CC 取单、答题核对、单据页弹窗四处都拿不到、动不了；自己小票上点
        「Express」只给状态。看全部的人（主账号、勾了「看全部记录」）四处都照旧。"""
        api = self.api()
        from pearnly_core.desk import own_records
        from pearnly_erp_portal.express import cc_tools, pending, precheck

        day, sale = api.push.POS_DAY, api.pos_day.SALE
        row = {"name": "PDS-1", "company": "CO-1", "owner": "Administrator", "day": "2026-12-01", "status": "submitted",
               "ledger_state": "held", "ledger_reason": "express.pos_net_negative", "grand_total": 900}
        receipts = [("PDS-1", "mine@x"), ("PDS-1", "other@x")]
        asked = []

        def get_value(doctype, name, fields, as_dict=False):
            return Row({key: row.get(key) for key in fields}) if as_dict else row.get(fields)

        def get_all(doctype, filters=None, **kwargs):
            asked.append(filters)
            return [] if filters.get("name") == "" else [Row({**{key: row.get(key) for key in kwargs["fields"]}, "modified": ""})]

        def exists(doctype, filters):
            return doctype == sale and any(filters["express_summary"] == name and filters.get("cashier", who) == who for name, who in receipts)

        def throw(message, exc=Exception):
            raise exc(message)

        def four(user):
            api.frappe.session.user = user
            listed = [item["name"] for item in pending._ledger_rows(day, companies=["CO-1"], user=user)]
            try:
                opened = api._document(day, "PDS-1", write=True)["name"]
            except api.frappe.PermissionError:
                opened = None
            fetched = cc_tools._row(cc_tools.KINDS["pos_day"], "PDS-1")
            return listed, bool(fetched), precheck.resolve_target("CO-1", "D:PDS-1"), opened

        before = api.frappe.session.user
        self.addCleanup(lambda: setattr(api.frappe.session, "user", before))
        with mock.patch.object(own_records, "own_only", lambda doctype, user=None, ptype="read", admin_roles=():
                               doctype == sale and (user or api.frappe.session.user) not in ("boss@x", "all@x")), \
                mock.patch.object(api.guard, "require", lambda capability: None), \
                mock.patch.object(api.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(api.guard, "_is_superuser", lambda user=None: False), \
                mock.patch.object(api.frappe.db, "get_value", get_value), mock.patch.object(api.frappe.db, "exists", exists, create=True), \
                mock.patch.object(api.frappe, "get_all", get_all, create=True), mock.patch.object(api.frappe, "throw", throw), \
                mock.patch.object(api.frappe, "clear_messages", lambda: None, create=True), \
                mock.patch.object(cc_tools, "_pos_off", lambda kind, name: False), \
                mock.patch.object(api.push, "company_of", lambda d, n: "CO-1"), mock.patch.object(api, "doc_ledger", lambda found: "express"), \
                mock.patch.object(api.companies, "allowed_companies", lambda user=None: ["CO-1"]):
            for user in ("mine@x", "nobody@x"):
                self.assertEqual(four(user), ([], False, None, None), user)
            for user in ("boss@x", "all@x"):
                self.assertEqual(four(user), (["PDS-1"], True, (day, "PDS-1"), "PDS-1"), user)
            api.frappe.session.user = "mine@x"
            shown = api.document_express(day, "PDS-1")
            self.assertEqual((shown["state"], shown["reason"], shown["ledger"]), ("held", "express.pos_net_negative", "express"))
            self.assertEqual((shown["needed"], shown["can_answer"], shown["can_retry"], shown["can_mark_handled"]), ([], False, False, False))
            for act in (lambda: api.retry(day, "PDS-1"), lambda: api.answer(day, "PDS-1", "[]"), lambda: api.mark_handled(day, "PDS-1", "x")):
                with self.assertRaises(api.frappe.PermissionError):
                    act()
            api.frappe.session.user = "nobody@x"  # 这天没有自己的小票：状态也不给
            with self.assertRaises(api.frappe.PermissionError):
                api.document_express(day, "PDS-1")

    def test_a_document_without_an_mrerp_account_set_can_be_taken_back_in_the_dialog(self):
        """D-174：弹窗给现有的【撤回】；撤回后停在已取消、给【重试】。别的停法照旧不给、点了也拒。"""
        api = self.api()
        row = Row(name="PUR-1", company="CO-1", status="submitted", ledger_target="mrerp", ledger_state="held", ledger_reason=E.NO_BOOK,
                  ledger_docnum="", ledger_needed=None, ledger_job=None, ledger_book=None)

        def take_back(doctype, name):
            row.update(ledger_reason=E.WITHDRAWN)
            return True

        with mock.patch.object(api.mrerp_push, "handles", lambda company: True), mock.patch.object(api, "_document", lambda d, n, write=False: row), \
                mock.patch.object(api.guard, "has", lambda capability, user=None: True), mock.patch.object(api, "_vat_missing", lambda d, r: False), \
                mock.patch.object(api.pending, "reason_label", lambda state, reason: reason), mock.patch.object(api.frappe.db, "commit", lambda: None, create=True), \
                mock.patch("pearnly_core.transaction.conflicts.retried", lambda f, *a, busy=False: f(*a)):
            self.assertEqual((api._mrerp_view("Purchase Document", row)["can_withdraw"], api._mrerp_view("Purchase Document", row)["can_retry"]), (True, True))
            with mock.patch.object(api.mrerp_push, "take_back", take_back):
                view = api.withdraw("Purchase Document", "PUR-1")
            self.assertEqual((view["reason"], view["can_withdraw"], view["can_retry"], view["withdrawing"]), (E.WITHDRAWN, False, True, False))
            row.update(ledger_reason="ERR_X", ledger_state="failed")
            self.assertFalse(api._mrerp_view("Purchase Document", row)["can_withdraw"])
            with mock.patch.object(api.mrerp_push, "take_back", lambda d, n: False):
                view = api.withdraw("Purchase Document", "PUR-1")
            self.assertEqual((view["late"], view["state"], view["reason"]), (True, "failed", "ERR_X"))

    def test_mrerp_retry_and_answer_go_to_the_mrerp_import(self):
        api = self.api()
        failed = Row(name="PUR-1", company="CO-1", ledger_target="mrerp", ledger_state="failed", ledger_reason="ERR_X",
                     ledger_docnum="", ledger_needed=None, ledger_job=None, ledger_book=None)
        sent, answered = [], []
        with mock.patch.object(api.mrerp_push, "handles", lambda company: True), \
                mock.patch.object(api, "_document", lambda doctype, name, write=False: failed), \
                mock.patch.object(api.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(api.mrerp_push, "send", lambda d, n, manual=False: sent.append((d, n, manual))), \
                mock.patch.object(api.mrerp_push, "answer", lambda d, n, a, _document=None: answered.append(a) or True), \
                mock.patch.object(api.frappe, "parse_json", json.loads, create=True):
            api.retry("Purchase Document", "PUR-1")
            self.assertEqual(sent, [("Purchase Document", "PUR-1", True)])  # 人点的：清被踢标记
            api.answer("Purchase Document", "PUR-1", json.dumps([{"kind": "mrerp_menu", "subject": "purchase", "value": "68"}]))
            self.assertEqual(answered, [[{"kind": "mrerp_menu", "subject": "purchase", "value": "68"}]])
            failed["ledger_reason"] = "mrerp.result_unknown: ERR_TECHNICAL"  # 结果不明：可能已写进去，不再推
            view = api.retry("Purchase Document", "PUR-1")
            self.assertEqual((len(sent), view["late"], view["reason"]), (1, True, "mrerp.result_unknown: ERR_TECHNICAL"))
            api.mrerp_push.answer = lambda d, n, a, _document=None: None  # 别人先答掉（D-186）：回此刻的样子；不认得的照旧拒
            self.assertTrue(api.answer("Purchase Document", "PUR-1", "[{}]")["late"])
            api.mrerp_push.answer = lambda d, n, a, _document=None: False
            with self.assertRaises(Exception):
                api.answer("Purchase Document", "PUR-1", "[{}]")

    def test_save_on_line_sends_again_only_what_certainly_was_not_written(self):
        """D-165：LINE 上再点「保存」= 单据页【重试】，加上写之前就停下、从没交给电脑的；可能写进去了的、写成过的、要人选的、归代录的、
        还在路上的一律不交。两种账本、采购销售同一条。"""
        api = self.api()
        lost = self.push.jobs.LOST
        base = {"name": "PUR-1", "company": "CO-1", "status": "submitted", "ledger_target": "express", "ledger_state": "failed", "ledger_reason": "x",
                "ledger_docnum": "", "ledger_needed": None, "ledger_job": None, "ledger_book": None}
        manual = {"job": "J1", "status": "manual", "reason": "[E1] x"}
        choice = json.dumps([{"kind": "mrerp_menu", "subject": "purchase"}])
        cases = (
            ("电脑写失败", {"ledger_job": "J1"}, manual, "prepare"),
            ("撤回了的", {"ledger_state": "held", "ledger_reason": E.WITHDRAWN}, None, "prepare"),
            ("没交给电脑就停下", {"ledger_state": "held", "ledger_reason": E.PRINTED_TOTAL_MISMATCH}, None, "prepare"),
            ("准备时就失败", {}, None, "prepare"),
            ("那件已撤", {"ledger_job": "J1"}, {"job": "J1", "status": "cancelled", "reason": "replaced"}, "prepare"),
            ("结果不明", {"ledger_state": "held", "ledger_reason": lost, "ledger_job": "J1"}, {**manual, "reason": lost}, ""),
            ("件上不明、单上没跟上", {"ledger_job": "J1"}, {**manual, "reason": lost}, ""),
            ("迟到写成", {"ledger_state": "held", "ledger_reason": E.MOVED_DURING_WRITE}, None, ""),
            ("写完才作废", {"ledger_state": "held", "ledger_reason": E.VOIDED_AFTER_WRITE}, None, ""),
            ("记着账本单号", {"ledger_docnum": "PR1"}, None, ""),
            ("以前写成过一件", {}, {"job": "J0", "status": "success"}, ""),
            ("名下还有没撤的件", {}, {"job": "J0", "status": "queued"}, ""),
            ("写到一半没撤干净", {"ledger_job": "J1"}, {**manual, "reason": "[WRITE_UNDO_INCOMPLETE] x"}, ""),
            ("没撤干净、件已不在单上", {"ledger_reason": "[WRITE_UNDO_INCOMPLETE] x"}, None, ""),
            ("电脑拦下要选对方档", {"ledger_job": "J1"}, {**manual, "blocked": True}, ""),
            ("对话里没定账套", {"ledger_state": "held", "ledger_reason": "ledger_needed"}, None, ""),
            ("公司已换成 Express", {"ledger_target": "mrerp", "moved": True}, None, ""),
            ("代录停止、件已撤", {"ledger_state": "held", "ledger_reason": "[OPERATOR_STOPPED]"},
             {"job": "J1", "status": "cancelled", "request_key": self.push.OPERATOR_KEY + "b1:PUR-1"}, ""),
            ("代录停止、还没轮到就停的（没有件）", {"ledger_state": "held", "ledger_reason": "[OPERATOR_STOPPED]"}, None, ""),
            ("代录任务还开着", {"ledger_state": "held", "ledger_reason": E.PRINTED_TOTAL_MISMATCH, "task": "T1"}, None, ""),
            ("金额核对不一致", {"ledger_state": "mismatch"}, None, ""),
            ("写成了", {"ledger_state": "written"}, None, ""),
            ("还在排队", {"ledger_state": "queued", "ledger_reason": ""}, None, ""),
            ("自己会再试", {"ledger_state": "held", "ledger_reason": E.NO_WRITER}, None, ""),
            ("已断开", {"ledger_state": "detached", "ledger_reason": E.DISCONNECTED}, None, ""),
            ("要人选", {"ledger_state": "held", "ledger_reason": "choice_needed:account"}, None, ""),
            ("归代录", {"ledger_job": "J1"}, {**manual, "request_key": self.push.OPERATOR_KEY + "b1:PUR-1"}, ""),
            ("单据已作废", {"status": "void"}, None, ""),
            ("MR.ERP 失败", {"ledger_target": "mrerp", "ledger_reason": "ERR_MRERP_ACCOUNT_IN_USE"}, None, "mrerp"),
            ("MR.ERP 核对过没有入账", {"ledger_target": "mrerp", "ledger_state": "held", "ledger_reason": "mrerp.confirmed_not_entered"}, None, "mrerp"),
            ("MR.ERP 结果不明", {"ledger_target": "mrerp", "ledger_state": "held", "ledger_reason": "mrerp.result_unknown: ERR_TECHNICAL"}, None, ""),
            ("MR.ERP 要人选", {"ledger_target": "mrerp", "ledger_state": "held", "ledger_reason": "choice_needed:mrerp", "ledger_needed": choice}, None, ""),
            ("MR.ERP 写完才作废", {"ledger_target": "mrerp", "ledger_state": "held", "ledger_reason": "mrerp.voided_after_write", "ledger_docnum": "PG1"}, None, ""),
        )
        for doctype in ("Purchase Document", "ERP Sales Document"):
            for title, values, job, wanted in cases:
                done, row = [], Row({**base, **values})
                with self.subTest(doctype=doctype, case=title), mock.patch.object(api, "_document", lambda d, n, write=False: row if write else None), \
                        mock.patch.object(api.jobs, "find_by_name", lambda name: job), mock.patch.object(api.jobs, "of_source", lambda d, n: [job] if job else []), \
                        mock.patch.object(api.push.jobs, "of_source", lambda d, n: [job] if job else []), \
                        mock.patch.object(api.push, "enabled", lambda company: True), \
                        mock.patch.object(api.mrerp_push, "handles", lambda company: not values.get("moved")), \
                        mock.patch.object(api.frappe.db, "get_value", lambda *a, **k: values.get("task")), mock.patch.object(api.push, "task_open", bool), \
                        mock.patch.object(api, "_party_blocked", lambda d, r, found: [1] if found and found.get("blocked") else []), \
                        mock.patch.object(api, "retry", side_effect=AssertionError("must not retry")), mock.patch.object(api.jobs, "cancel", lambda *a: None), \
                        mock.patch.object(api.push, "requeue_failed", lambda d, n, seen, job=None: seen is row), \
                        mock.patch.object(api.push, "send_answered", lambda d, n: done.append("prepare")), \
                        mock.patch.object(api.mrerp_push, "send", lambda d, n, manual=False: done.append("mrerp" if manual else "bad") or {"status": "sent"}):
                    self.assertEqual((api.resend(doctype, "PUR-1"), done), (bool(wanted), [wanted] if wanted else []))

    def test_saving_again_never_writes_what_was_taken_back_while_it_was_going_out(self):
        """独立审查（12-28）：放回排队已提交，接着交件时撞锁；这一刻别人撤回了：外层整笔重来不许再把它放回去写。连点两次同理：
        第二下读的是旧样子，第一下交出去的已被撤回，也不许放回。"""
        api = self.api()

        class Busy(Exception):
            pass

        for stale in (False, True):
            store = {"name": "PUR-1", "company": "CO-1", "status": "submitted", "ledger_target": "express", "ledger_state": "failed", "ledger_reason": "[E1] x",
                     "ledger_docnum": "", "ledger_needed": None, "ledger_job": "J1", "ledger_book": None}
            old, job, tried = Row(dict(store)), {"job": "J1", "status": "manual", "reason": "[E1] x", "request_key": ""}, []

            def take_back():
                store.update(ledger_state="held", ledger_reason=E.WITHDRAWN, ledger_job=None)

            def send(doctype, name, **_more):
                tried.append(store["ledger_state"])
                if len(tried) > 1:
                    return {"status": "sent"}
                take_back()
                raise Busy

            def send_answered(doctype, name):
                try:
                    return send(doctype, name)
                except Busy:
                    return {"status": "queued"}

            with mock.patch.object(api, "_document", lambda d, n, write=False: old if stale else Row(dict(store))), mock.patch.object(api, "_view", lambda *a: {}), \
                    mock.patch.object(api.jobs, "find_by_name", lambda name: dict(job) if name else None), \
                    mock.patch.object(api.jobs, "of_source", lambda d, n: [dict(job)]), mock.patch.object(api.push.jobs, "of_source", lambda d, n: [dict(job)]), \
                    mock.patch.object(api.jobs, "cancel", lambda name, reason: job.update(status="cancelled")), \
                    mock.patch.object(api.push, "enabled", lambda company: True), mock.patch.object(api.mrerp_push, "handles", lambda company: False), \
                    mock.patch.object(api, "_party_blocked", lambda *a: []), \
                    mock.patch.object(api.frappe.db, "get_value", lambda doctype, name, fields, **k: Row(dict(store)) if isinstance(fields, list) else None), \
                    mock.patch.object(api.push, "_set", lambda d, n, values: store.update(values)), \
                    mock.patch.object(api.push, "send", send), mock.patch.object(api.push, "send_answered", send_answered):
                if stale:
                    take_back()
                for _attempt in range(2):   # 同 `line_questions.write_failed`：撞锁整笔重来
                    try:
                        api.resend("Purchase Document", "PUR-1")
                        break
                    except Busy:
                        continue
            self.assertEqual((store["ledger_state"], store["ledger_reason"], len(tried)), ("held", E.WITHDRAWN, 0 if stale else 1), stale)

    def test_answering_starts_over_when_keeping_the_answer_meets_a_deadlock(self):
        """D-184（12-28，真库三人同时答）：记答案、放回排队那一步撞上死锁，整笔重来；重写只交一次。放回以后撞的不从头来（不会被当成不用答了）。"""
        api = self.api()
        from pearnly_core.transaction import conflicts
        Deadlock = type("QueryDeadlockError", (Exception,), {})
        question = json.dumps([{"kind": "party", "subject": "purchase|x", "options": [{"code": "V1", "name": "a"}]}])
        row = Row({"name": "PUR-1", "company": "CO-1", "ledger_state": "held", "ledger_job": None, "ledger_book": "BK", "ledger_docnum": "",
                   "ledger_reason": "choice_needed:party", "ledger_needed": question, "ledger_target": "express", "status": "submitted"})
        for broken in ("remember", "requeue"):
            tried, sent = {"remember": 0, "requeue": 0}, []

            def step(name, result=None):
                def run(*_args, **_kwargs):
                    tried[name] += 1
                    if name == "remember":
                        self.assertEqual(_kwargs["book"], "BK")   # 记在停下时选中的那本名下（12-29）
                    if name == broken and tried[name] == 1:
                        raise Deadlock("1213")
                    return result
                return run

            with mock.patch.object(api, "_document", lambda d, n, write=False: row), mock.patch.object(api.mrerp_push, "handles", lambda company: False), \
                    mock.patch.object(api.push, "enabled", lambda company: True), mock.patch.object(api, "_party_blocked", lambda *a: []), \
                    mock.patch.object(api, "_options", lambda item, data: item["options"]), mock.patch.object(api, "_view", lambda *a: {"seen": 1}), \
                    mock.patch.object(api.choices, "remember", step("remember")), mock.patch.object(api.push, "requeue_answered", step("requeue", True)), \
                    mock.patch.object(api.push, "send_answered", lambda d, n: sent.append(n)), \
                    mock.patch.object(conflicts.frappe, "QueryDeadlockError", Deadlock, create=True), mock.patch.object(conflicts.time, "sleep", lambda s: None), \
                    mock.patch.object(conflicts.frappe.db, "rollback", lambda: None, create=True):
                self.assertEqual(api.answer("Purchase Document", "PUR-1", [{"kind": "party", "subject": "purchase|x", "value": "V1"}]), {"seen": 1})
            self.assertEqual((tried["remember"], sent), (2, ["PUR-1"]), broken)
        # 重来的这一会儿别人已经答掉了：不说没有权限，照此刻的样子显示，也不再交一次
        rows = iter([row, row, Row({**row, "ledger_state": "queued", "ledger_reason": "", "ledger_needed": None})])
        with mock.patch.object(api, "_document", lambda d, n, write=False: next(rows, row)), mock.patch.object(api.mrerp_push, "handles", lambda company: False), \
                mock.patch.object(api.push, "enabled", lambda company: True), mock.patch.object(api, "_party_blocked", lambda *a: []), \
                mock.patch.object(api, "_options", lambda item, data: item["options"]), mock.patch.object(api, "_view", lambda *a: {"seen": 1}), \
                mock.patch.object(api.choices, "remember", side_effect=Deadlock("1213")), \
                mock.patch.object(api.push, "send_answered", side_effect=AssertionError("already on its way")), \
                mock.patch.object(conflicts.frappe, "QueryDeadlockError", Deadlock, create=True), mock.patch.object(conflicts.time, "sleep", lambda s: None), \
                mock.patch.object(conflicts.frappe.db, "rollback", lambda: None, create=True):
            self.assertEqual(api.answer("Purchase Document", "PUR-1", [{"kind": "party", "subject": "purchase|x", "value": "V1"}]), {"seen": 1, "late": True})

    def test_whoever_answers_a_moment_late_sees_the_document_not_a_refusal(self):
        """D-186（12-28 真机 3/3）：没撞锁、单纯晚一步——单已放回排队、写成了、换了别的题：回单据此刻的样子（``late``），不记、不交。没有权限的照旧拒。"""
        api = self.api()
        question = json.dumps([{"kind": "party", "subject": "purchase|x", "options": [{"code": "V1", "name": "a"}]}])
        base = {"name": "PUR-1", "company": "CO-1", "ledger_state": "held", "ledger_job": None, "ledger_book": None, "ledger_docnum": "",
                "ledger_reason": "choice_needed:party", "ledger_needed": question, "ledger_target": "express", "status": "submitted"}
        given = [{"kind": "party", "subject": "purchase|x", "value": "V1"}]
        with mock.patch.object(api.mrerp_push, "handles", lambda company: False), mock.patch.object(api.push, "enabled", lambda company: True), \
                mock.patch.object(api, "_party_blocked", lambda *a: []), mock.patch.object(api, "_options", lambda item, data: item["options"]), \
                mock.patch.object(api, "_view", lambda d, row: {"state": row["ledger_state"]}), \
                mock.patch.object(api.jobs, "find_by_name", lambda name: {"job": name, "status": "success"}), \
                mock.patch.object(api.choices, "remember", side_effect=AssertionError("must not be remembered")), \
                mock.patch.object(api.push, "send_answered", side_effect=AssertionError("already on its way")):
            for now in ({"ledger_state": "queued", "ledger_reason": "", "ledger_needed": None}, {"ledger_state": "written", "ledger_reason": "", "ledger_job": "J1"},
                        {"ledger_needed": question.replace("party", "account")}, {"ledger_reason": E.WAREHOUSE_UNMAPPED, "ledger_needed": None}):
                with mock.patch.object(api, "_document", lambda d, n, write=False: Row({**base, **now})):
                    self.assertEqual(api.answer("Purchase Document", "PUR-1", given), {"state": now.get("ledger_state", "held"), "late": True}, now)

            def refused(*_args, **_kwargs):
                raise PermissionError("Not Permitted")

            with mock.patch.object(api, "_document", refused), self.assertRaises(PermissionError):
                api.answer("Purchase Document", "PUR-1", given)

    def test_an_old_question_of_mrerp_is_not_answered_for_express(self):
        """D-171：停在 MR.ERP 的题、公司已改接 Express、巡检还没标的那一会儿：单据页不再给这些题，硬答也不记，标已断开。"""
        api = self.api()
        question = json.dumps([{"kind": "party", "subject": "purchase|x", "options": [{"code": "V1", "name": "a"}]}])
        row = Row({"name": "PUR-1", "company": "CO-1", "ledger_state": "held", "ledger_job": None, "ledger_book": None, "ledger_docnum": "",
                   "ledger_reason": "choice_needed:mrerp", "ledger_needed": question, "ledger_target": "mrerp", "status": "submitted"})
        left = []
        with mock.patch.object(api, "_document", lambda d, n, write=False: row), mock.patch.object(api.mrerp_push, "handles", lambda company: False), \
                mock.patch.object(api.push, "enabled", lambda company: True), mock.patch.object(api.guard, "has", lambda capability, user=None: True), \
                mock.patch.object(api.mrerp_push, "left_behind", lambda d, n: left.append(n) or True), \
                mock.patch.object(api.choices, "remember", side_effect=AssertionError("must not be remembered")):
            view = api.answer("Purchase Document", "PUR-1", json.dumps([{"kind": "party", "subject": "purchase|x", "value": "V1"}]))
        self.assertEqual((left, view["needed"], view["can_answer"]), (["PUR-1"], [], False))

    def test_saving_again_does_nothing_once_the_document_changed_since_the_tap(self):
        """重来的那一遍重新读到的单，与点的时候不一样了（被撤回、别处交了……）：两种账本都不动。点的时候就是撤回了的：照交。"""
        api = self.api()
        base = {"name": "PUR-1", "company": "CO-1", "status": "submitted", "ledger_state": "failed", "ledger_reason": "x", "ledger_docnum": "",
                "ledger_needed": None, "ledger_job": None, "ledger_book": None}
        withdrawn = {"ledger_state": "held", "ledger_reason": E.WITHDRAWN}
        for ledger in ("express", "mrerp"):
            for was, now, wanted in (({}, {}, True), ({}, withdrawn, False), (withdrawn, withdrawn, True), ({"ledger_job": "J1"}, {}, False)):
                done, row = [], Row({**base, **now, "ledger_target": ledger})
                with mock.patch.object(api, "_document", lambda d, n, write=False: row), mock.patch.object(api.jobs, "find_by_name", lambda name: None), \
                        mock.patch.object(api.jobs, "of_source", lambda d, n: []), mock.patch.object(api.push, "enabled", lambda company: True), \
                        mock.patch.object(api.mrerp_push, "handles", lambda company: ledger == "mrerp"), mock.patch.object(api.push, "task_open", bool), \
                        mock.patch.object(api.frappe.db, "get_value", lambda *a, **k: None), mock.patch.object(api.push, "requeue_failed", lambda *a: True), \
                        mock.patch.object(api.push, "send_answered", lambda d, n: done.append("sent")), \
                        mock.patch.object(api.mrerp_push, "send", lambda d, n, manual=False: done.append("sent") or {"status": "sent"}):
                    self.assertEqual((api.resend("Purchase Document", "PUR-1", Row({**base, **was})), bool(done)), (wanted, wanted), (ledger, was, now))

    def test_putting_a_failed_document_back_checks_it_again_under_the_lock(self):
        """点的时候看到的样子与锁内的一比，状态、原因、写账件有一样不同就不放回：读完、加锁之前别人推了又撤回，件号同样是空的
        （12-28 独立审查）。撤旧件要在比过之后：撤件会当场把「已撤」写回单据，先撤就对不上了；锁的次序仍是先写账件、再单据。"""
        seen = Row(ledger_state="failed", ledger_reason="x", ledger_job=None)
        with_job = Row(ledger_state="failed", ledger_reason="x", ledger_job="J1")
        for was, now, job, wanted in (
                (seen, {}, None, True), (seen, {"ledger_reason": None}, None, False), (with_job, {}, "J1", True), (with_job, {"ledger_job": "J2"}, "J1", False),
                (seen, {"ledger_state": "held", "ledger_reason": E.WITHDRAWN}, None, False), (seen, {"ledger_state": "queued", "ledger_reason": ""}, None, False),
                (Row(ledger_state="held", ledger_reason=E.WITHDRAWN, ledger_job=None), {}, None, True),
                (seen, {"status": "void"}, None, False), (seen, {"ledger_docnum": "PR1"}, None, False)):
            wrote, steps = [], []

            def get_value(doctype, name, fields, was=was, now=now, **k):
                steps.append("doc" if isinstance(fields, list) else "job")
                return Row(**{"status": "submitted", **was, **now}) if isinstance(fields, list) else "manual"

            with mock.patch.object(self.push.frappe.db, "get_value", get_value), \
                    mock.patch.object(self.push.jobs, "cancel", lambda name, reason: steps.append("cancel")), \
                    mock.patch.object(self.push, "_set", lambda d, n, values: wrote.append(values)):
                self.assertEqual(self.push.requeue_failed("Purchase Document", "PUR-1", was, job), wanted, (was, now, job))
            self.assertEqual([values["ledger_state"] for values in wrote], ["queued"] if wanted else [])
            self.assertEqual(steps, [*(["job"] if job else []), "doc", *(["cancel"] if job and wanted else [])])

    def test_what_was_written_says_which_ledger_wrote_it(self):
        """D-170：回执与 MR.ERP 写成后各自说清是哪种账本写的，不按公司此刻接的；公司已改接别的，MR.ERP 那边的单位、物料代码也不写回来。"""
        doctype = "Purchase Document"
        fake.STATE.db.table(doctype)["PUR-1"] = {"name": "PUR-1", "company": "CO-1", "status": "submitted", "ledger_state": "queued", "ledger_job": "J1",
                                                 "ledger_docnum": "", "ledger_reason": ""}
        self.api()   # 备好 `frappe.utils` 的那几个时间函数
        said = []
        note = lambda what: (lambda *a: said.append((what, next(one for one in a if one in ("express", "mrerp")))))  # noqa: E731
        with contextlib.ExitStack() as stack:
            for name in ("link_party", "link_products"):
                stack.enter_context(mock.patch.object(self.push, name, note(name)))
            stack.enter_context(mock.patch.object(self.push.choices, "replace", note("replace")))
            stack.enter_context(mock.patch.object(self.push.choices, "locked_values", lambda *a: {"s": C.NEW}))
            stack.enter_context(mock.patch.object(self.push.choice_rules, "written_new_party", lambda *a: [("s", "V-7")]))
            stack.enter_context(mock.patch.object(self.push, "written_line_accounts", lambda *a: None))
            from pearnly_erp_portal.express import masters
            for name in ("forget", "queue"):
                stack.enter_context(mock.patch.object(masters, name, lambda *a: None))
            fake.STATE.db.table(self.push.jobs.JOB)["J1"] = {"name": "J1", "payload": "{}"}
            self.push.job_changed({"source_doctype": doctype, "source_name": "PUR-1", "status": "success", "job": "J1", "request_key": "erp:purchase:PUR-1@x",
                                   "docnum": "RR1", "party_code": "V-7"})
            self.assertEqual(said, [("link_party", "express"), ("replace", "express"), ("link_products", "express")])
            stack.enter_context(mock.patch.object(self.push, "adopt_units", lambda *a: said.append(("units", ""))))
            stack.enter_context(mock.patch.object(self.push, "_product_lines", lambda *a: []))
            stack.enter_context(mock.patch.object(self.push.mrerp_push.choices, "observed", lambda *a: {}))
            from pearnly_core.mrerp.push import known_parties

            stack.enter_context(mock.patch.object(known_parties, "written_new", lambda *a: ["s"]))
            company = fake.STATE.db.table("ERP Company")["CO-1"]
            for express, linked in ((0, [("units", ""), ("link_products", "mrerp")]), (1, [])):
                company.update(express_enabled=express, mrerp_enabled=1 - express)
                said.clear()
                self.push.link_mrerp(doctype, "PUR-1", "CO-1", {"party": "V-7", "items": []}, {"company": {}}, {})
                self.assertEqual(said, [("link_party", "mrerp"), ("replace", "mrerp"), *linked], express)

    def test_every_list_entry_marks_its_page(self):
        """采购、销售、出入库 / 调拨、收银小票四个列表接口都给这一页补 ``ledger_waiting``（导出与合计不走这里）。"""
        import ast
        erp = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
        wanted = {"purchasing/api.py": {"api_purchase_records": 'waiting.mark("Purchase Document"'},
                  "sales/api.py": {"api_sales_records": 'waiting.mark("ERP Sales Document"'},
                  "inventory/api.py": {"api_list_stock_entries": 'waiting.mark("ERP Stock Entry"'},
                  "cashier/api.py": {"api_list_sales": 'waiting.mark("ERP POS Day Summary"'}}
        for path, functions in wanted.items():
            source = (erp / path).read_text(encoding="utf-8")
            bodies = {node.name: ast.get_source_segment(source, node) for node in ast.parse(source).body
                      if isinstance(node, ast.FunctionDef)}
            for name, call in functions.items():
                self.assertIn(call, bodies[name], f"{path}:{name}")
        cashier = (erp / "cashier/api.py").read_text(encoding="utf-8")
        # 收银台里的「本班销售」没有 Express 一栏（`api_current_sales`）：不问
        self.assertEqual(cashier.count('key="express_summary"'), 1)
        # 导出、合计取数（`records.rows` / `list_entries` 本身）不补：只有列表这一页问
        for path in ("purchasing/records.py", "sales/records.py", "inventory/documents.py", "cashier/sales.py"):
            self.assertNotIn("waiting", (erp / path).read_text(encoding="utf-8"), path)



class ItemOptionsListServicesWhenAsked(PushModule):
    """ERP 选一次的存货题（`api._options`）：题上带 ``non_stock``（销售服务行 12-18、没声明过账类型的行）时库存品与非库存品都列，
    选得到已有的服务物料；不带的照旧只列库存品。"""

    def test_options(self):
        # 这次导入带进来的模块（连同挂在上级包上的属性）与补的 frappe.utils 名字测完都拿掉：后面的用例重新导入、补自己的值，
        # 不沿用这里绑定的 ``now``
        before = set(sys.modules)

        def drop():
            for name in set(sys.modules) - before:
                module = sys.modules.pop(name, None)
                parent, _dot, child = name.rpartition(".")
                if parent in sys.modules and getattr(sys.modules[parent], child, None) is module:
                    delattr(sys.modules[parent], child)

        self.addCleanup(drop)
        utils = sys.modules["frappe.utils"]
        for name, value in (("now", lambda: "2026-10-24 00:00:00"), ("flt", lambda v, *a: float(v or 0)),
                            ("cint", lambda v: int(v or 0)), ("getdate", lambda v=None: v), ("add_days", lambda d, n: d)):
            if not hasattr(utils, name):
                setattr(utils, name, value)
                self.addCleanup(delattr, utils, name)
        sys.modules.pop("pearnly_erp_portal.express.api", None)
        from pearnly_erp_portal.express import api

        reported = {"reported_products": [{"code": "ICE01", "name": "น้ำแข็ง", "kind": "stock"},
                                          {"code": "SRV01", "name": "ค่าติดตั้ง", "kind": "non_stock"}]}
        with mock.patch.object(api.facts, "reported", lambda data: reported):
            codes = lambda item: [row["code"] for row in api._options(item, {})]  # noqa: E731
            self.assertEqual(codes({"kind": "item", "subject": "s"}), ["ICE01", C.NEW])
            self.assertEqual(codes({"kind": "item", "subject": "s", "non_stock": True}), ["ICE01", "SRV01", C.NEW])


def _holds(condition, row) -> bool:
    """按 Frappe 16.33 查询引擎的口径解释一条（嵌套）条件：``!=`` / ``not in`` / ``not like`` 对空值按 ``IFNULL(列, '')``。"""
    if condition and isinstance(condition[0], (list, tuple)):
        result = _holds(condition[0], row)
        for index in range(1, len(condition), 2):
            right = _holds(condition[index + 1], row)
            result = (result and right) if condition[index] == "and" else (result or right)
        return result
    field, operator, value = condition
    text = row.get(field) or ""

    def like(pattern):
        expression = "".join(".*" if char == "%" else "." if char == "_" else re.escape(char)
                             for char in pattern.replace("\\_", "\0")).replace("\0", "_")
        return re.fullmatch(expression, text, flags=re.DOTALL) is not None

    return {"=": lambda: text == value, "!=": lambda: text != value, "in": lambda: text in value,
            "not in": lambda: text not in value, "like": lambda: like(value), "not like": lambda: not like(value),
            "is": lambda: (text != "") == (value == "set")}[operator]()


class LedgerWordFilter(unittest.TestCase):
    """单据列表「Express 状态」筛选（11-28：结果不明单列成状态）：每一档换成的原生嵌套条件与格子上的状态词（`ledger_word`）
    逐个账本状态 × 停下原因同一口径；没接 Express 的单不属于任何一档、「不等于」把它算进去；认不得的档丢掉。"""

    REASONS = ("", *E.AUTO_RETRY_REASONS, E.LOST, E.MOVED_DURING_WRITE, "mrerp.result_unknown: ERR_IMPORT_INTERRUPTED",
               "mrerp.result_unknown: ERR_MOVED_DURING_IMPORT", E.VOIDED_AFTER_WRITE, "choice_needed:party",
               "ccXdesktop.result_unknown", "[PERIOD_LOCKED] closed", "express.reason.mismatch")

    def rows(self):
        for state in ("", *E.STATES, E.HANDLED):
            for reason in self.REASONS:
                yield {"ledger_state": state, "ledger_reason": reason}

    def test_each_word_selects_exactly_the_documents_showing_it(self):
        for word in E.FILTER_WORDS:
            group, blank = E.ledger_word_filter(word)
            self.assertFalse(blank)
            for row in self.rows():
                shown = E.ledger_word(row["ledger_state"], row["ledger_reason"]) if row["ledger_state"] else ""
                self.assertEqual(_holds(group, row), shown == word, (word, row))

    def test_not_equal_and_lists_follow_native_semantics(self):
        group, blank = E.ledger_word_filter(conditions=[["Purchase Document", E.LEDGER_WORD_FIELD, "!=", E.SUCCEEDED]])
        self.assertTrue(blank)
        for row in self.rows():
            shown = E.ledger_word(row["ledger_state"], row["ledger_reason"]) if row["ledger_state"] else ""
            self.assertEqual(_holds(group, row), shown != E.SUCCEEDED, row)
        group, blank = E.ledger_word_filter(conditions=json.dumps(
            [["Purchase Document", E.LEDGER_WORD_FIELD, "in", [E.RESULT_UNKNOWN, E.NOT_DONE]]]))
        self.assertFalse(blank)
        for row in self.rows():
            shown = E.ledger_word(row["ledger_state"], row["ledger_reason"]) if row["ledger_state"] else ""
            self.assertEqual(_holds(group, row), shown in (E.RESULT_UNKNOWN, E.NOT_DONE), row)
        self.assertEqual(E.ledger_word_filter("Nope", [["x", E.LEDGER_WORD_FIELD, "like", "%a%"]]), (None, True))
        self.assertEqual(E.ledger_word_filter(conditions=[["Purchase Document", "status", "=", "draft"]]), (None, True))

    def test_the_group_joins_the_list_filters_as_native_nested_filters(self):
        group, _blank = E.ledger_word_filter(E.RESULT_UNKNOWN)
        base = [["company", "=", "CO-1"], ["Purchase Line", "category", "in", ["A"]]]
        joined = E.with_ledger_words(base, group)
        self.assertEqual(joined[:4], [base[0], "and", base[1], "and"])
        self.assertIs(joined[4], group)
        self.assertEqual(E.with_ledger_words(base, None), base)
        self.assertEqual(E.with_ledger_words([], group), [group])
        self.assertTrue(all(like.endswith("%") and "\\_" in like for like in E._UNKNOWN_LIKE))

    def test_the_shared_list_filter_lets_a_declared_virtual_field_take_a_value(self):
        # 官方控件见 ``is_virtual`` 就把输入框置灰（11-28 实验站浏览器实测：「Express 状态」选了字段、值框点不动）：
        # 共用 list.js 只对页面在 filter_fields 里声明的字段，交给筛选的副本去掉这个标记
        root = pathlib.Path(__file__).resolve().parents[1]
        source = (root / "apps/pearnly_core/pearnly_core/public/desk/list.js").read_text(encoding="utf-8")
        self.assertIn(".map(df => (df.is_virtual ? {...df, is_virtual: 0} : df))", source)
        for page in ("purchase.js", "sales.js", "stock-entry.js"):
            text = (root / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk" / page).read_text(encoding="utf-8")
            self.assertIn('fieldname: "ledger_word", label: __("Express Status"), fieldtype: "Select"', text, page)


class ExportsSkipVirtualFields(unittest.TestCase):
    """采购 / 销售导出按 DocType 字段列表出列（`purchasing.output._columns`、`sales.output._columns`）：不落库的虚字段（``is_virtual``，
    列表「Express 状态」筛选用的 ``ledger_word``）不进导出——它没有存的值，表头又与真实的 ``ledger_state``（Express 状态）重名
    （11-30 train-1130 回归实验室 erp.exports 四格全红）。用两张单据真实的 DocType 定义算列。"""

    def columns(self, module, folder, child_folders=()):
        import importlib

        root = pathlib.Path(__file__).resolve().parents[1] / "apps/pearnly_erp_portal/pearnly_erp_portal/pearnly_erp_portal/doctype"
        metas = {}
        for name in (folder, *child_folders):
            data = json.loads((root / name / f"{name}.json").read_text(encoding="utf-8"))
            fields = [frappe_dict(field) for field in data["fields"]]
            metas[data["name"]] = types.SimpleNamespace(fields=fields)
        output = importlib.import_module(module)
        with mock.patch.object(output.frappe, "get_meta", lambda doctype: metas[doctype], create=True):
            return {doctype: output._columns(doctype) for doctype in metas}

    def assert_clean(self, found):
        for doctype, columns in found.items():
            keys = [key for key, label in columns]
            labels = [label for key, label in columns]
            self.assertNotIn("ledger_word", keys, doctype)
            state = dict(columns).get("ledger_state")
            if state:  # 「Express 状态」表头只一列（采购原有的金额小计重名不归这里）
                self.assertEqual(labels.count(state), 1, (doctype, state))

    def test_purchase_export_has_no_virtual_column_and_no_repeated_header(self):
        found = self.columns("pearnly_erp_portal.purchasing.output", "purchase_document")
        self.assertIn("ledger_state", [key for key, label in found["Purchase Document"]])  # 真实状态列照旧在
        self.assert_clean(found)

    def test_sales_export_has_no_virtual_column_and_no_repeated_header(self):
        found = self.columns("pearnly_erp_portal.sales.output", "erp_sales_document")
        self.assertIn("ledger_state", [key for key, label in found["ERP Sales Document"]])
        self.assert_clean(found)


def frappe_dict(values):
    """DocType JSON 里的一个字段 → 带 ``.get`` 与属性访问的对象（同 Frappe 的 DocField）。"""
    return types.SimpleNamespace(**values, get=lambda key, default=None: values.get(key, default))


class LedgerGuardSkipsVirtualFields(unittest.TestCase):
    """保存时把账本栏按加锁读回填（`ledger_guard.keep_current`）不读不落库的虚字段：``ledger_word`` 没有列，读了整次保存报
    1054（11-28 实验栈：采购 / 销售 / 出入库的保存全挂）。三张单据 DocType 的 ``ledger_*`` 虚字段与 ``keep_current`` 读的列不相交。"""

    def test_keep_current_reads_only_stored_ledger_columns(self):
        from pearnly_erp_portal.express import ledger_guard
        root = pathlib.Path(__file__).resolve().parents[1] / "apps/pearnly_erp_portal/pearnly_erp_portal/pearnly_erp_portal/doctype"
        for doctype in ("purchase_document", "erp_sales_document", "erp_stock_entry"):
            data = json.loads((root / doctype / f"{doctype}.json").read_text(encoding="utf-8"))
            dfs = [types.SimpleNamespace(**field, get=lambda key, field=field: field.get(key)) for field in data["fields"]]
            virtual = {df.fieldname for df in dfs if df.get("is_virtual") and df.fieldname.startswith("ledger_")}
            self.assertIn("ledger_word", virtual, doctype)
            asked = []
            doc = types.SimpleNamespace(doctype=data["name"], name="D-1", is_new=lambda: False, flags={},
                                        meta=types.SimpleNamespace(fields=dfs, has_field=lambda name: False), set=lambda *a: None)
            with mock.patch.object(ledger_guard.frappe.db, "get_value",
                                   lambda doctype, name, fields, **kw: asked.extend(fields) or None, create=True):
                ledger_guard.keep_current(doc)
            self.assertTrue(asked, doctype)
            self.assertFalse(virtual & set(asked), (doctype, virtual & set(asked)))


if __name__ == "__main__":
    unittest.main()
