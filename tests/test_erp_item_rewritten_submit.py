"""挂着早被改写成另一件的物料的单，从提交到写进账本（12-30 D-271：提交的关 `line_memory.require_picked`、写账的总关 `express.prepare.settle_doubts`）。

真的入账函数（`purchasing.entry._post`、`sales.entry._post`）、真的物料认法与品名记忆、真的拼单据（`push._document`）、真的写账准备、真的回执改
记忆；只替库、附件、库存、编号这些不相干的。替身数据同 `test_erp_item_memory_rewritten`。
"""
import datetime
import json
import sys
import types
import unittest
from decimal import Decimal
from unittest import mock

import test_erp_express_direct as base
import test_erp_item_codes_by_book as books
import test_erp_item_memory_rewritten as memory
from test_erp_express_direct import E, choices, facts
from test_erp_item_memory_rewritten import CO, ERASER, NUT, PARTY, PRODUCT, fake, frappe, line_memory

PURCHASE, SALES = "Purchase Document", "ERP Sales Document"
APP = "pearnly_erp_portal."
LINES = {PURCHASE: "Purchase Line", SALES: "ERP Sales Document Line"}


OTHER = "น็อตทดสอบ B"


def stock(code, name, **more):
    return {"code": code, "name": name, "kind": "stock", "unit": "01", **more}


class Doc(dict):
    """单据：属性就是字段，明细是子表行。"""

    def __init__(self, doctype, **values):
        super().__init__(values)
        self.__dict__.update(doctype=doctype, flags=types.SimpleNamespace())

    def __getattr__(self, key):
        if key.startswith("__"):
            raise AttributeError(key)
        return self.get(key)

    def __setattr__(self, key, value):
        self[key] = value

    def set(self, key, value):
        self[key] = value

    def is_new(self):
        return False

    def append(self, key, row):
        self.setdefault(key, []).append(Doc("row", **row))

    def save(self):
        self["lines"] = [row if isinstance(row, Doc) else Doc("row", **row) for row in self["lines"]]
        total = sum(Decimal(str(row.line_total)) for row in self["lines"])   # 控制器保存时算的合计
        self.update(vat_amount=total * 7 / 100, grand_total=total * 107 / 100)
        for index, row in enumerate(self["lines"], start=1):
            fake.STATE.db.table(LINES[self.doctype])[f"{self.name}-{index}"] = {
                "parent": self.name, "parenttype": self.doctype, "idx": index, "name": f"{self.name}-{index}", **row}


class Base(base.PushModule, memory.Base):
    def setUp(self):
        super().setUp()
        utils = sys.modules["frappe.utils"]
        for name, value in (("getdate", lambda value=None: value), ("now", lambda: memory.AFTER), ("flt", lambda value, *a: float(value or 0)),
                            ("cint", lambda value: int(value or 0)), ("get_datetime", lambda value=None: value), ("add_days", lambda day, n: day)):
            setattr(utils, name, value)
        frappe.utils = utils
        self.entries = {}
        stubs = {APP + name: types.ModuleType(APP + name) for name in ("purchasing.files", "sales.files", "purchasing.recognition", "recognition.payment")}
        for module in stubs.values():
            module.evidence_hash = module.bind = module.copy_evidence = module.require = module.remember = lambda *a, **k: None
            module.fit_slip = lambda payload, company: payload
        self.enterContext(mock.patch.dict(sys.modules, stubs))
        for name in ("purchasing", "sales", "recognition"):
            package = __import__(APP + name, fromlist=["x"])
            for full, module in stubs.items():
                if full.startswith(APP + name + "."):
                    self.enterContext(mock.patch.object(package, full.rsplit(".", 1)[1], module, create=True))
        for doctype, name in ((PURCHASE, "purchasing.entry"), (SALES, "sales.entry")):
            sys.modules.pop(APP + name, None)
            self.addCleanup(sys.modules.pop, APP + name, None)
            self.entries[doctype] = entry = __import__(APP + name, fromlist=["x"])
            for target, attribute, value in (
                    (entry.guard, "require", lambda *a: None), (entry.companies, "document_company", lambda company: company or CO),
                    (entry.written, "require", lambda *a: None), (entry.numbering, "allocate", lambda **k: "NO-1"),
                    (entry.serials, "set_doc_serials", lambda *a: None), (entry.serials, "line_serials", lambda doc: {}),
                    (entry.positions, "header", lambda *a, **k: {"warehouse": "WH-01"}),
                    (entry.positions, "prepare", lambda row, place, company=None: {**row, "warehouse": "WH-01"}),
                    (entry.positions, "saved", lambda row, company=None: {"warehouse": "WH-01"}), (entry.stock, "apply_lines", lambda **k: None),
                    (entry.stock, "reverse_movements", lambda **k: None), (entry.warehouses, "receiving", lambda *a, **k: "WH-01"),
                    (entry.document_department, "settle", lambda *a, **k: {}), (entry.access, "get_document", lambda name, **k: self.docs[name])):
                self.enterContext(mock.patch.object(target, attribute, value, create=True))
        purchase = self.entries[PURCHASE]
        self.enterContext(mock.patch.object(purchase.settings, "read_settings", lambda: {"base_currency": "THB", "dedupe_block": 0, "default_vat_rate": 7}))
        self.enterContext(mock.patch.object(purchase, "_supplier", lambda payload, *a: ("SUP-1", PARTY["party_name"])))
        self.enterContext(mock.patch.object(self.entries[SALES], "_buyer", lambda payload, *a: ("CUS-1", PARTY["party_name"])))
        for name in ("fill", "learn"):
            self.enterContext(mock.patch.object(purchase.category_memory, name, lambda *a: None))
        self.docs, get_doc = {}, frappe.get_doc

        def one(doctype, name=None, **kw):
            if doctype in (PURCHASE, SALES):
                return self.docs[name]
            found = get_doc(doctype, name, **kw)
            if doctype == PRODUCT and not isinstance(doctype, dict):
                found["units"] = []
            return found
        self.enterContext(mock.patch.object(frappe, "get_doc", one))
        self.enterContext(mock.patch.object(frappe, "new_doc", lambda doctype: self.fresh(doctype)))
        fake.STATE.db.table("ERP Supplier")["SUP-1"] = {"name": "SUP-1", "supplier_name": "ACME", "tax_id": PARTY["party_tax"], "express_code": "S01", "branch_no": ""}
        fake.STATE.db.table("ERP Customer")["CUS-1"] = {"name": "CUS-1", "customer_name": "ACME", "tax_id": PARTY["party_tax"], "express_code": "C01", "branch_no": ""}
        supplier = {"code": "S01", "name": "ACME", "tax_id": PARTY["party_tax"], "branch": "00000"}
        self.now_book = {**books.THERE, "suppliers": [supplier], "customers": [{**supplier, "code": "C01"}],
                         "units": [{"code": "01", "name": "ชิ้น"}, {"code": "02", "name": "โหล"}, {"code": "03", "name": "กล่อง"}],
                         "products": [stock("PN1", ERASER), stock("PN2", NUT), stock("PN7", OTHER)]}
        self.masters(self.there, **self.now_book)
        self.product("PRD-OLD", ERASER, "PN1", express_stock=1, unit="ชิ้น", base_unit="ชิ้น", barcode="885")
        fake.STATE.db.table(PRODUCT)["PRD-OLD"]["code"] = "PN1"

    def fresh(self, doctype, name=""):
        name = name or f"PD-{len(self.docs) + 1}"
        self.docs[name] = Doc(doctype, name=name, status="draft", creation=datetime.datetime(2026, 12, 31, 9, 0))
        fake.STATE.db.table(doctype)[name] = {"name": name, "company": CO, "creation": self.docs[name].creation}
        return self.docs[name]

    def pack(self):
        """单上那件在 ERP 里定着 1 打 = 12 个。"""
        self.enterContext(mock.patch.object(self.push.stock_entry, "base_unit", lambda product, row, unit, **kw: ("ชิ้น", 12 if unit == "โหล" else 1)))

    def line(self, product="PRD-OLD", **more):
        return {"description": NUT, "product": product, "item_type": "goods", "qty": 2, "unit": "ชิ้น", "unit_price": 50, "vat_rate": 7, "vat_applicable": 1, **more}

    def old(self, *lines, doctype=PURCHASE):
        """换上新版以前就提交了、还没写进账本的单。"""
        doc = self.fresh(doctype)
        doc.update(company=CO, status="submitted", creation=datetime.datetime(2026, 12, 20, 9, 0), doc_date="2026-01-15", doc_no="INV-1", has_vat=1, is_paid=0,
                   supplier="SUP-1", customer="CUS-1", supplier_tax_id=PARTY["party_tax"], supplier_name="ACME", buyer_name="ACME", payments=[],
                   currency="THB", system_no="NO-1", lines=[{**line, "line_total": Decimal(100), "warehouse": "WH-01"} for line in lines])
        doc.save()
        fake.STATE.db.table(doctype)[doc.name]["creation"] = doc.creation
        return doc

    def answer(self, question, value):
        choices.remember(CO, question["kind"], question["subject"], value, "", book=self.there)

    def submit(self, *lines, doctype=PURCHASE, amended_from=None):
        payload = {"company": CO, "doc_date": "2026-01-15", "doc_no": "INV-1", "has_vat": 1, "is_paid": 0, "supplier_tax_id": PARTY["party_tax"], "vat_rate": 7,
                   "customer": "CUS-1", "buyer_name": PARTY["party_name"], "lines": [dict(line) for line in lines]}
        extra = (amended_from,) if doctype == PURCHASE else ()
        done = self.entries[doctype]._post(payload, "R", "F", None, *extra)
        name = done["name"] if isinstance(done, dict) else done.name
        return self.docs[name]

    def prepared(self, doc):
        """写账准备：写进现用那本。"""
        return self.into(self.there, self.push._document(doc.doctype, doc.name))

    def item(self, doc):
        result = self.prepared(doc)
        self.assertIn("payload", result, result)
        return result["payload"]["items"][0]

    def asked(self, doc, kind="item"):
        result = self.prepared(doc)
        self.assertEqual(result.get("hold"), f"{E.CHOICE}:{kind}", result)
        return result["needed"][0]


class Gate(Base):
    """换上新版以前就提交、还没写进账本的单。"""

    def test_the_item_is_always_asked_about(self):
        """账本里有票面同名的也要问，只标推荐；原来那件也列在前面。"""
        for doctype in (PURCHASE, SALES):
            with self.subTest(doctype=doctype):
                doc = self.old(self.line(), doctype=doctype)
                question = self.asked(doc)
                self.assertEqual((question["label"], question["first"], question["same"], question["current"]), (NUT, ["PN2", "PN1"], "PN2", ""))
                self.answer(question, "PN7")
                item = self.item(doc)
                self.assertEqual((item["code"], item["qty"]), ("PN7", "2.00"))

    def test_the_item_already_on_the_document_keeps_its_pack(self):
        """答的就是单上那件（正常改过名的）：编码与单位换算照旧，2 打 = 24。"""
        self.pack()
        doc = self.old(self.line(unit="โหล"))
        self.answer(self.asked(doc), "PN1")
        item = self.item(doc)
        self.assertEqual((item["code"], item["qty"], item["unit"], item["factor"]), ("PN1", "2.00", "โหล", "12"))

    def test_another_item_without_that_unit_asks_for_the_unit(self):
        """必改（三审）：答了另一件，票面的打不是它的单位：不在 CC 对话里也要问，不照数写成 2 个。"""
        self.pack()
        doc = self.old(self.line(unit="โหล"))
        self.answer(self.asked(doc), "PN7")
        question = self.asked(doc, "unit")
        self.assertIn("01", [option["code"] for option in question["options"]])
        self.answer(question, "factor:12")
        item = self.item(doc)
        self.assertEqual((item["code"], item["qty"], item["unit"], item["factor"]), ("PN7", "2.00", "โหล", "12"))

    def test_the_questions_are_answered_on_the_document(self):
        """单据页弹窗（不在 CC 对话里）真的答得下去：先物料、再单位（填 1 打 = 12）。"""
        from pearnly_erp_portal.express import api

        self.pack()
        doc = self.old(self.line(unit="โหล"))

        def answer(value):
            result = self.prepared(doc)
            row = fake._Row(name=doc.name, company=CO, day="2026-01-15", ledger_state="held", ledger_job=None, ledger_book=self.there, ledger_target="express",
                            ledger_needed=json.dumps(result["needed"], ensure_ascii=False))
            question = result["needed"][0]
            with mock.patch.object(api, "_document", return_value=row), mock.patch.object(api, "_require_enabled"), mock.patch.object(api, "_saved", return_value=True), \
                    mock.patch.object(api, "_party_blocked", return_value=[]), mock.patch.object(self.push, "document", lambda *a: {**self.push._document(*a), E.CONVERSATION_BOOK: self.there}), \
                    mock.patch.object(self.push, "company_of", return_value=CO):
                self.assertTrue(api._record(PURCHASE, doc.name, [{"kind": question["kind"], "subject": question["subject"], "value": value}]))
            return api._options(question, facts.load(self.there))
        options = answer("PN7")
        self.assertEqual([(row["code"], row.get("hint")) for row in options[:3]], [("PN2", "name"), ("PN1", None), ("PN7", None)])
        self.assertEqual(options[-1]["code"], "__new__")
        answer("factor:12")
        self.assertEqual((self.item(doc)["code"], self.item(doc)["factor"]), ("PN7", "12"))

    def test_another_item_that_has_the_unit_is_written_with_its_own_pack(self):
        self.pack()
        self.masters(self.there, **{**self.now_book, "products": [stock("PN1", ERASER), stock("PN7", OTHER, purchase_unit="02", purchase_factor="10")]})
        doc = self.old(self.line(unit="โหล"))
        self.answer(self.asked(doc), "PN7")
        item = self.item(doc)
        self.assertEqual((item["code"], item["qty"], item["unit"], item.get("factor")), ("PN7", "2.00", "โหล", None))   # 电脑按账本里它自己的 10 换

    def test_a_book_whose_units_were_not_read_back_waits(self):
        self.pack()
        self.masters(self.there, **{**self.now_book, "units": None})
        doc = self.old(self.line(unit="โหล"))
        self.answer(self.asked(doc), "PN7")
        self.assertEqual(self.prepared(doc)["hold"], E.MASTERS_UPDATE)

    def test_a_new_item_does_not_take_the_old_pack(self):
        self.pack()
        doc = self.old(self.line(unit="โหล"))
        self.answer(self.asked(doc), "__new__")
        result = self.prepared(doc)
        item = ((result.get("payload") or {}).get("items") or [{}])[0]
        self.assertNotIn(item.get("code"), ("PN1", "PN2", "PN7"))
        self.assertIsNone(item.get("factor"))

    def test_an_answer_that_is_no_item_here_is_asked_again(self):
        doc = self.old(self.line())
        question = self.asked(doc)
        for value in ("__expense__", "PN-GONE"):
            self.answer(question, value)
            self.asked(doc)

    def test_two_lines_of_one_name_are_asked_about_once(self):
        self.product("PRD-7", OTHER, "PN7", express_stock=1, unit="ชิ้น", base_unit="ชิ้น")
        doc = self.old(self.line(), self.line("PRD-7"), self.line())
        result = self.prepared(doc)
        self.assertEqual(len(result["needed"]), 1)
        self.answer(result["needed"][0], "PN2")
        self.assertEqual([item["code"] for item in self.prepared(doc)["payload"]["items"]], ["PN2", "PN7", "PN2"])   # 没被改写的那行不受影响

    def test_only_one_book(self):
        self.computer([base.book(path=books.OTHER, uid="vsn:9/9")])
        doc = self.old(self.line())
        self.answer(self.asked(doc), "PN1")
        self.assertEqual(self.item(doc)["code"], "PN1")

    def test_a_record_only_line_without_a_code_is_not_asked_about(self):
        self.assertNotEqual(self.prepared(self.old(self.line(item_type="service"))).get("hold"), E.CHOICE + ":item")

    def test_what_is_in_the_ledger_and_what_goes_to_mrerp_is_left_alone(self):
        """MR.ERP 没有「选择物料」题：照原来的编码写，不拿掉。"""
        doc = self.old(self.line())
        self.assertTrue(self.push.doubtful_lines(doc))
        for state in ("written", "mismatch", "handled"):
            doc.ledger_state = state
            self.assertEqual(self.push.doubtful_lines(doc), set())
        doc.ledger_state = "queued"
        from pearnly_erp_portal.mrerp import contracts as mrerp

        with mock.patch.object(self.push.mrerp_push, "handles", return_value=True), mock.patch.object(self.push, "_unit_tables", return_value={}):
            body = self.push._document(PURCHASE, doc.name)
        self.assertEqual(mrerp.products(body, {"PN1"}), [{"item_name": NUT, "erp_code": "PN1"}])


class Submitted(Base):
    """换上新版以后提交的单：可疑的一定由人选过，写账不再核。"""

    def test_a_later_ticket_does_not_undo_what_was_picked(self):
        """必改（三审）：人选过的，后一张同名票选了别的，前一张照旧写它选的；同单两行同名各选各的。"""
        self.product("PRD-7", OTHER, "PN7", express_stock=1, unit="ชิ้น", base_unit="ชิ้น")
        for doctype in (PURCHASE, SALES):
            with self.subTest(doctype=doctype):
                first = self.submit(self.line(item_chosen=1), doctype=doctype)
                two = self.submit(self.line(item_chosen=1), self.line("PRD-7"), doctype=doctype)
                self.assertEqual(self.item(first)["code"], "PN1")
                self.assertEqual([item["code"] for item in self.prepared(two)["payload"]["items"]], ["PN1", "PN7"])

    def test_nothing_in_doubt_gets_in_without_a_pick(self):
        for doctype, direction in ((PURCHASE, "purchase"), (SALES, "sales")):
            self.remember(direction=direction)
            for line in (self.line(), {**self.line(None), "item_type": None}):   # 旧页面 / 接口带着交来的、提交时现配的
                with self.subTest(doctype=doctype, line=line), self.assertRaises(frappe.ValidationError):
                    self.submit(line, doctype=doctype)


class Changed(Base):
    """「修改」旧单。"""

    def opened(self, doc):
        data = {**doc, "lines": [dict(row) for row in doc.lines]}
        line_memory.mark_doubtful(data)
        return data["lines"][0]

    def test_typing_the_printed_name_again_does_not_bring_the_other_item_back(self):
        """物料栏空着、手打原名提交；行上以前留着橡皮的编码、条码，会按它们认回去。"""
        doc = self.old(self.line(code="PN1", barcode="885"))
        row = self.opened(doc)
        self.assertEqual(row[line_memory.PICK], 1)
        find = lambda field, value, company: "PRD-OLD" if value in ("PN1", "885") else None  # noqa: E731
        self.product("PRD-NEW", NUT, "PN2", express_stock=1, unit="ชิ้น", base_unit="ชิ้น")
        with mock.patch(APP + "products.service.find", find):
            new = self.submit({**self.line(None), "code": row["code"], "barcode": row["barcode"]}, amended_from=doc.name)
        self.assertEqual(new.lines[0].product, "PRD-NEW")

    def test_handed_back_as_it_was_it_is_refused(self):
        doc = self.old(self.line())
        with self.assertRaises(frappe.ValidationError):
            self.submit(self.line(), amended_from=doc.name)
        new = self.submit(self.line(item_chosen=1), amended_from=doc.name)
        self.assertEqual(self.item(new)["code"], "PN1")
        again = self.submit(self.line(), amended_from=new.name)   # 再改新版里那张：挂着的就是人选过的
        self.assertEqual(self.item(again)["code"], "PN1")

    def test_what_a_person_picks_on_the_card_wins_over_the_original(self):
        from pearnly_erp_portal.purchasing import amendment

        original = {"doc_no": "1", "doc_date": "2026-01-15", "supplier_name": "ACME", "lines": [self.line(code="PN1", barcode="885", category="CAT")]}
        with mock.patch.object(amendment, "form_payload", return_value=original):
            face = amendment.face(original)
            line = lambda **choice: amendment.payload("OLD-1", face, {"lines": [{"item_type": "goods", "decided": True, **choice}]}, "2026-12-31")["lines"][0]  # noqa: E731
            picked = line(product="PRD-NEW", picked=True)
            self.assertEqual((picked["product"], picked["item_chosen"], picked.get("code"), picked.get("barcode"), picked["category"]), ("PRD-NEW", 1, None, None, "CAT"))
            made = line(product=None, new=True, picked=True)
            self.assertEqual((made.get("product"), made["new_item"]), (None, "2026-12-31"))
            self.assertEqual(line(product="PRD-OLD"), original["lines"][0])   # 没在卡上选过的照原单


class Receipt(Base):
    def landed(self, doc, code):
        """真的 `job_changed`：写成的回执到了。"""
        fake.STATE.db.table(doc.doctype)[doc.name].update(status="submitted", company=CO, ledger_state="queued", ledger_job="J1", ledger_docnum="", ledger_reason="")
        with mock.patch.object(self.push, "_used_elsewhere", lambda *a: False), mock.patch.object(self.push, "_follow_up", lambda *a: None), \
                mock.patch.object(self.push, "enabled", return_value=True), mock.patch.object(self.push, "_set", lambda *a: None), \
                mock.patch(APP + "express.masters.queue", lambda *a: None), mock.patch(APP + "express.masters.forget", lambda *a: None):
            self.push.job_changed({"source_doctype": doc.doctype, "source_name": doc.name, "status": "success", "job": "J1", "docnum": "RR1",
                                   "book_key": self.there, "line_codes": [{"seq": 1, "code": code, "name": NUT}]})
        return fake.STATE.db.table(PRODUCT)["PRD-OLD"]["express_code"]

    def test_the_written_code_is_not_hung_on_the_item_that_changed(self):
        """换本时让出了编码的那件（D-260）身上没有码：旧单写进去的是别的，回执的码不能挂给它，不然它又被改写一次。"""
        fake.STATE.db.table(PRODUCT)["PRD-OLD"]["express_code"] = None
        doc = self.old(self.line())
        self.answer(self.asked(doc), "PN7")
        self.assertEqual(self.item(doc)["code"], "PN7")
        self.assertIsNone(self.landed(doc, "PN7"))
        self.assertEqual(self.landed(self.submit(self.line(item_chosen=1)), "PN9"), "PN9")   # 新版里人选定就是它的，照旧挂


# 只借准备，不把别处的用例再跑一遍
for _name in [name for name in dir(Base) if name.startswith("test")]:
    setattr(Base, _name, None)

if __name__ == "__main__":
    unittest.main()
