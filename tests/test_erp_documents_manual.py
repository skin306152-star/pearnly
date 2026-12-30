"""CC 里手工新建采购 / 销售、修改采购单（评估 docs/work/2026-11-30-cc-erp-parity-docs.md P3，主会话 11-30）的离线检查。

断言的是应有状态（不连库，Frappe 与网页函数用替身，`integrations.intake` / `line_items` / `purchasing.amendment` 用真的）：

- 手工新建：一条没有文件的待提交记录（来源 cc、本人、这家公司、单据日期今天、销售先显示将分配的单号），付款同网页新建默认
  「已付、现金」；提交时不带附件、不带识别标记（同网页手工录入），走网页同一个入账函数。
- 修改：记录记着原单，票面从原单来（每行记着来自原单第几行），原单每行已定的物料 / 只记账、付款、仓库照原单记成已定；提交的载荷 =
  原单网页表单等价载荷只覆盖复核卡上改过的格（行上的物料、分类、预扣税、仓库、折扣不丢），删的行不带，加的行按卡上的选择补；
  改了对方不再挂原来的供应商档；`entry.post(amended_from=原单)`；提交那一刻原单写进了账本的不改。

    python3 tests/test_erp_documents_manual.py
"""
import importlib.util
import json
import sys
import types
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ERP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
STATE = {}


class Doc(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value

    def insert(self, ignore_permissions=False):
        self["name"] = f"LI-{len(STATE['inserted']) + 1}"
        STATE["inserted"].append(self)
        return self


def _module(name, **attrs):
    module = sys.modules.get(name) or types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


def _throw(message, exc=ValueError):
    raise exc(message)


frappe = _module("frappe", _=lambda text, lang=None: text, throw=_throw, PermissionError=PermissionError,
                 DoesNotExistError=LookupError, ValidationError=ValueError, session=types.SimpleNamespace(user="u@x"),
                 local=types.SimpleNamespace(lang="th"), generate_hash=lambda length=10: "h" * length,
                 get_doc=lambda values, *args, **kwargs: Doc(values) if isinstance(values, dict) else STATE["records"][args[0]])
frappe.__path__ = []
frappe.db = types.SimpleNamespace(set_value=lambda doctype, name, values, *a, **k: STATE["set"].append((name, values)),
                                  get_value=lambda *a, **k: None, commit=lambda: None)
_module("frappe.utils", add_to_date=None, now=lambda: "2026-11-30 10:00:00", now_datetime=None, nowdate=lambda: "2026-11-30")
_module("pearnly_core")
_module("pearnly_core.line")
_module("pearnly_core.line_binding")
_module("pearnly_core.line_ui")
_module("pearnly_core.line_ui.labels", typed_number=lambda text, count: None, 
        fit_lines=lambda head, rows: "\n".join([*(line for line in head if line), *rows]))   # line_items 只在 LINE 打字选项时用
_pick = importlib.util.spec_from_file_location("pearnly_core.line_ui.pick", ROOT / "apps/pearnly_core/pearnly_core/line_ui/pick.py")
sys.modules["pearnly_core.line_ui.pick"] = importlib.util.module_from_spec(_pick)  # 共用件「选一个」是纯函数：照真的读
_pick.loader.exec_module(sys.modules["pearnly_core.line_ui.pick"])
_module("pearnly_core.desk")
_search = importlib.util.spec_from_file_location("pearnly_core.desk.text_search", ROOT / "apps/pearnly_core/pearnly_core/desk/text_search.py")
sys.modules["pearnly_core.desk.text_search"] = sys.modules["pearnly_core.desk"].text_search = importlib.util.module_from_spec(_search)  # 同上，纯函数
_search.loader.exec_module(sys.modules["pearnly_core.desk.text_search"])
_module("pearnly_core.originals")
_module("pearnly_core.originals.rules", UPLOAD_MAX_BYTES=1)
for name in ("pearnly_erp_portal", "pearnly_erp_portal.integrations", "pearnly_erp_portal.products", "pearnly_erp_portal.purchasing",
             "pearnly_erp_portal.express", "pearnly_erp_portal.masters", "pearnly_erp_portal.numbering"):
    _module(name).__path__ = []
_module("pearnly_erp_portal.express.walk_in", settle_intake=lambda doc, result: None)
_module("pearnly_erp_portal.access", guard=_module("pearnly_erp_portal.access.guard", require=lambda capability: STATE["required"].append(capability),
                                                     has=lambda capability: True))
_module("pearnly_erp_portal.integrations.line_cards", _money=lambda value: f"{float(value):,.2f}",
        _number=lambda value: f"{float(value):g}")
_module("pearnly_erp_portal.integrations.line_out")
_module("pearnly_erp_portal.integrations.line_flow", MAX_CHOICES=10, FALLBACK="__fallback__", FROM_DOCUMENT="__document__",
        FALLBACK_LABELS={}, choices=lambda user: {})
_module("pearnly_erp_portal.products.line_rules", GOODS="goods")
_module("pearnly_erp_portal.products.rewritten", in_old=lambda doc, pairs=None: {(row.get("description"), row.get("product")) for row in doc.get("lines") or ()
                                                                                 if row.get("description") in STATE.get("changed", ())})
_module("pearnly_erp_portal.products.line_memory", CHOSEN="item_chosen", PICK="pick_item", namesake=lambda name, company: "",
        suggest=lambda row, **kw: STATE["suggested"].append((row["description"], kw["party_name"])) or
        {"item_type": "goods", "product": "PRD-" + row["description"], "decided": False})
_module("pearnly_erp_portal.masters.company", document_company=lambda company: company or "CO-1")
_module("pearnly_erp_portal.numbering.service", preview=lambda direction, on=None: "SI2611-0007")
_module("pearnly_erp_portal.inventory").__path__ = []
_module("pearnly_erp_portal.inventory.warehouses", prefill_for=lambda direction, company, user=None: {"warehouse": "WH-1"})


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


line_items = _load("pearnly_erp_portal.integrations.line_items", ERP / "integrations/line_items.py")
sys.modules["pearnly_erp_portal.integrations"].line_items = line_items
ORIGINAL = {"name": "PD-8", "company": "CO-1", "doc_no": "IV8", "doc_date": "2026-11-06", "supplier": "SUP-1", "supplier_name": "Seller Q",
            "supplier_tax_id": "9999999999994", "supplier_branch_no": "00000", "supplier_branch_type": "head_office",
            "supplier_address": "addr", "is_paid": 1, "payment_method": "transfer", "has_vat": 1, "price_mode": "exclusive",
            "currency": "THB", "fx_rate": 1, "source": "web", "warehouse": "WH-2", "status": "submitted", "system_no": "PO-9",
            "lines": [{"item_type": "goods", "product": "PRD-A", "description": "Rice", "qty": 2.0, "unit": "bag", "unit_price": 50.0,
                       "discount": 5.0, "vat_rate": 7, "wht_rate": 3, "category": "CAT-1", "warehouse": "WH-2", "idx": 1},
                      {"item_type": "service", "description": "Freight", "qty": 1.0, "unit_price": 30.0, "vat_rate": 7,
                       "category": "CAT-2", "idx": 2}]}
_module("pearnly_erp_portal.purchasing.records", get=lambda name: STATE["reads"].append(name) or json.loads(json.dumps(ORIGINAL)))
_module("pearnly_erp_portal.purchasing.entry", LINE_FIELDS=("item_type", "product", "product_ref", "description", "code", "barcode",
                                                            "qty", "unit", "unit_price", "discount", "vat_rate", "wht_rate", "category",
                                                            "subcategory", "warehouse", "new_item"),
        post=lambda payload, **kw: STATE["posted"].append((payload, kw)) or {"name": "PD-NEW"})
_module("pearnly_erp_portal.purchasing.recognition", HEADER_FIELDS=("doc_no", "doc_date", "supplier_name"),
        tidy_numbers=lambda result: result, marks=lambda result: {"printed_total": None, "ocr_review": "{}"},
        with_vat_choice=lambda result, answer: result, SLIP_VAT="slip_vat", VAT_CHOICE="vat_choice")
# 小票税额抵不抵（12-03 main）：手工新建没答过、不按供应商记住
_module("pearnly_erp_portal.express.choices", SLIP_CHOICE="slip_vat", slip_answer=lambda company, result, ticket="", session_id="": "")
sys.modules["pearnly_erp_portal.express"].choices = sys.modules["pearnly_erp_portal.express.choices"]
_module("pearnly_erp_portal.express.guide_pending", amendable=lambda name: STATE["amendable"])
# 网页入口的整笔重来（替身原样调；真的先提交结束读视图）
_module("pearnly_erp_portal.purchasing.api", _fresh=lambda function, *args, **kwargs: STATE["fresh"].append(function) or function(*args, **kwargs))
sys.modules["pearnly_core"].__path__ = [str(ROOT / "apps/pearnly_core/pearnly_core")]
_module("pearnly_erp_portal.recognition")
sys.modules["pearnly_erp_portal.recognition"].dates = _load("pearnly_erp_portal.recognition.dates", ERP / "recognition/dates.py")
# 识别来的单修改时按票面合计的口径取标记：两份口径都是真文件
for _part, _name in (("express", "contracts"), ("express", "printed"), ("recognition", "checks")):
    setattr(sys.modules[f"pearnly_erp_portal.{_part}"], _name,
            _load(f"pearnly_erp_portal.{_part}.{_name}", ERP / _part / f"{_name}.py"))
amendment = _load("pearnly_erp_portal.purchasing.amendment", ERP / "purchasing/amendment.py")
sys.modules["pearnly_erp_portal.purchasing"].amendment = amendment
intake = _load("pearnly_erp_portal.integrations.intake", ERP / "integrations/intake.py")


class Base(unittest.TestCase):
    def setUp(self):
        STATE.clear()
        STATE.update(inserted=[], required=[], suggested=[], set=[], reads=[], posted=[], amendable=True, records={}, fresh=[])
        intake._owned = lambda name, lock=False: STATE["records"][name]

    def record(self, made):
        doc = Doc(STATE["inserted"][-1])
        STATE["records"][made["name"]] = doc
        return doc


class New(Base):
    def test_a_blank_ticket_has_no_file_today_as_its_date_and_web_payment_defaults(self):
        made = intake.receive_blank(company="CO-1", direction="purchase", session_id="S1")
        doc = self.record(made)
        self.assertEqual((doc.status, doc.source, doc.sent_by, doc.company, doc.session_id, doc.direction), ("ready", "cc", "u@x", "CO-1",
                                                                                                         "S1", "purchase"))
        self.assertEqual((doc.is_paid, doc.payment_method, doc.get("source_file_name")), (1, "cash", None))
        self.assertEqual(json.loads(doc.result), {"doc_no": "", "doc_date": "2026-11-30", "lines": []})
        self.assertEqual(STATE["required"], ["purchase.write"])
        sales = self.record(intake.receive_blank(company="CO-1", direction="sales"))
        self.assertEqual(json.loads(sales.result)["doc_no"], "SI2611-0007")     # 同网页新建表单显示将分配的号
        # 税同网页新建销售表单的默认：含增值税 7%、价格不含税（12-04 真机：不带时按 0 税率写进 Express）
        self.assertEqual({key: json.loads(sales.result)[key] for key in ("has_vat", "vat_rate", "price_includes_vat")},
                         {"has_vat": 1, "vat_rate": 7, "price_includes_vat": 0})
        self.assertRaises(ValueError, intake.receive_blank, company="CO-1", direction="stock")

    def test_a_blank_ticket_posts_without_attachments_or_recognition_marks(self):
        doc = self.record(intake.receive_blank(company="CO-1", direction="purchase"))
        doc.result = json.dumps({"doc_no": "IV1", "doc_date": "2026-11-30", "supplier_name": "Shop",
                                 "lines": [{"description": "Pen", "qty": "2", "unit_price": "10"}]})
        doc.line_choices = json.dumps({"lines": [{"item_type": "service", "decided": True}], "warehouse": None})
        intake.submit_chat(doc.name)
        payload, kw = STATE["posted"][-1]
        self.assertEqual((payload["attachments"], payload["source"], kw.get("amended_from")), ([], "cc", None))
        self.assertNotIn("ocr_review", payload)
        self.assertEqual(payload["lines"][0]["item_type"], "service")


class Amend(Base):
    def made(self):
        return self.record(intake.receive_amend(name="PD-8", session_id="S1"))

    def test_the_amend_record_starts_from_the_original_with_its_choices_decided(self):
        doc = self.made()
        self.assertEqual((doc.amends, doc.direction, doc.company, doc.is_paid, doc.payment_method), ("PD-8", "purchase", "CO-1", 1,
                                                                                                     "transfer"))
        face = json.loads(doc.result)
        self.assertEqual((face["doc_no"], face["supplier_name"], face["doc_date"]), ("IV8", "Seller Q", "2026-11-06"))
        self.assertEqual([(line["description"], line["qty"], line["src"]) for line in face["lines"]], [("Rice", "2", 0), ("Freight", "1", 1)])
        self.assertEqual([(line.get("unit_shown"), line.get("unit")) for line in face["lines"]], [("bag", None), (None, None)])   # 单位只给卡片看：叫 unit 会多问一道不作数的单位题
        chosen = json.loads(doc.line_choices)
        self.assertEqual((chosen["payment_decided"], chosen["warehouse"]), (True, "WH-2"))
        self.assertTrue(all(line["decided"] for line in chosen["lines"]))

    def test_nothing_changed_posts_the_original_form_payload_with_amended_from(self):
        doc = self.made()
        intake.submit_chat(doc.name)
        payload, kw = STATE["posted"][-1]
        self.assertEqual((kw["amended_from"], kw["request_id"], kw["allow_duplicate"], kw["fresh"]), ("PD-8", f"cc-intake:{doc.name}", True, True))
        self.assertEqual(len(STATE["fresh"]), 1)        # 同网页「修改」：经入口的整笔重来、拿锁后结束读视图
        base = amendment.form_payload("PD-8")
        self.assertEqual(payload, {**base, "company": "CO-1"})
        self.assertEqual((payload["source"], payload["supplier"], payload["payment_method"]), ("web", "SUP-1", "transfer"))   # 来源沿用原单
        self.assertEqual(payload["lines"][0], {"item_type": "goods", "product": "PRD-A", "description": "Rice", "qty": 2.0, "unit": "bag",
                                               "unit_price": 50.0, "discount": 5.0, "vat_rate": 7, "wht_rate": 3, "category": "CAT-1",
                                               "warehouse": "WH-2"})

    def test_a_line_whose_item_became_another_one_is_asked_about_and_the_answer_used(self):
        """D-271：原单挂的物料早被改写成另一件：卡上问，不记成已定；人选的盖过原单挂的那件。"""
        STATE["changed"] = ("Rice",)
        self.addCleanup(STATE.pop, "changed")
        doc = self.made()
        value = line_items.choices_of(doc)
        self.assertEqual(value["lines"][0], {"item_type": "goods", "product": None, "decided": False, "new": False, "was": "PRD-A", "namesake": ""})
        self.assertTrue(value["lines"][1]["decided"])   # 别的行照原单
        value["lines"][0].update(product="PRD-B", decided=True, picked=True)
        doc.line_choices = json.dumps(value)
        with mock.patch.object(intake, "_ticket_units", lambda lines, *a: lines):   # 单位换算另有用例
            line = intake.build_payload(doc)["lines"][0]
        self.assertEqual((line["product"], line["item_chosen"], line["qty"], line["warehouse"]), ("PRD-B", 1, 2.0, "WH-2"))

    def test_only_cells_changed_on_the_card_are_overridden(self):
        doc = self.made()
        face = json.loads(doc.result)
        face["doc_no"] = "IV8-A"
        face["lines"][0]["qty"] = "3.00"
        face["lines"][1]["unit_price"] = "30"                 # 同值不同写法：不算改
        del face["lines"][1]
        face["lines"].append({"description": "Bag", "qty": "1", "unit_price": "4"})
        doc.result = json.dumps(face)
        doc.line_choices = json.dumps({**json.loads(doc.line_choices),
                                       "lines": [json.loads(doc.line_choices)["lines"][0], {"item_type": "goods", "new": True, "decided": True}]})
        intake.submit_chat(doc.name)
        payload, _kw = STATE["posted"][-1]
        self.assertEqual((payload["doc_no"], payload["supplier"], payload["doc_date"]), ("IV8-A", "SUP-1", "2026-11-06"))
        rice, bag = payload["lines"]
        self.assertEqual((rice["qty"], rice["unit_price"], rice["product"], rice["category"], rice["wht_rate"], rice["warehouse"]),
                         ("3.00", 50.0, "PRD-A", "CAT-1", 3, "WH-2"))          # 物料、分类、预扣税、仓库没丢
        self.assertEqual(bag, {"description": "Bag", "qty": "1", "unit_price": "4", "item_type": "goods", "new_item": 1, "warehouse": "WH-2"})

    def test_changed_lines_drop_the_totals_fixed_on_the_original(self):
        # code-review：原单手工改过合计 / 带票面合计，明细改了以后这些对不上，按行重算（网页修改表单里人看得见、能改，CC 卡上没有）
        fixed = {"amount_override": 1, "override_subtotal": 100, "override_discount": 0, "override_vat": 7, "override_grand": 107,
                 "printed_total": 107}
        ORIGINAL.update(fixed)
        self.addCleanup(lambda: [ORIGINAL.pop(key) for key in fixed])
        doc = self.made()
        self.assertEqual({key: intake.build_payload(doc).get(key) for key in fixed}, fixed)   # 明细没动：原样带上
        face = json.loads(doc.result)
        face["lines"][0]["qty"] = "3"
        doc.result = json.dumps(face)
        payload = intake.build_payload(doc)
        self.assertEqual([key for key in fixed if key in payload], [])

    def test_picking_another_item_keeps_the_totals_fixed_on_the_original(self):
        """只重新选了挂哪件物料、金额没动：人改过的合计、票面合计照留（审查 12-30）。"""
        fixed = {"amount_override": 1, "override_vat": 7, "override_grand": 107, "printed_total": 107}
        ORIGINAL.update(fixed)
        self.addCleanup(lambda: [ORIGINAL.pop(key) for key in fixed])
        doc = self.made()
        value = json.loads(doc.line_choices)
        value["lines"][0] = {**value["lines"][0], "product": "PRD-2", "item_type": "goods", "new": False, "decided": True, "picked": True}
        doc.line_choices = json.dumps(value)
        with mock.patch.object(intake, "_ticket_units", lambda lines, *a: lines):   # 单位换算另有用例
            payload = intake.build_payload(doc)
        self.assertEqual(({key: payload.get(key) for key in fixed}, payload["lines"][0]["product"]), (fixed, "PRD-2"))

    def test_the_due_date_on_the_card_starts_from_the_original_and_a_change_goes_into_the_new_document(self):
        """复核卡的「到期日」（12-22）：原单票面写了的带出来；表单按设置带出的默认不当成票面写的；改了的写进新单并记进标记。"""
        ORIGINAL.update(due_date="2026-12-06")
        self.addCleanup(lambda: [ORIGINAL.pop(key, None) for key in ("due_date", "ocr_review")])
        self.assertEqual(json.loads(self.made().result)["printed_due"], "")          # 只是默认
        ORIGINAL.update(ocr_review='{"codes":["x"],"total":1,"due":"2026-12-06"}')
        doc = self.made()
        self.assertEqual(json.loads(doc.result)["printed_due"], "2026-12-06")
        self.assertEqual(intake.build_payload(doc)["ocr_review"], ORIGINAL["ocr_review"])  # 没动：原样
        for value, due in (("2027-01-05", "2027-01-05"), ("", None)):
            face = {**json.loads(doc.result), "printed_due": value}
            payload = intake.build_payload(doc, face)
            self.assertEqual(payload.get("due_date"), due)
            self.assertEqual(json.loads(payload["ocr_review"]).get("due"), due)
            self.assertEqual(json.loads(payload["ocr_review"])["codes"], ["x"])
            self.assertEqual(amendment.due_of(payload), due or "")
        ORIGINAL.pop("ocr_review")
        payload = intake.build_payload(doc, {**json.loads(self.made().result), "printed_due": "2027-01-05"})
        self.assertEqual((payload["ocr_review"], amendment.due_of(payload)), ('{"due":"2027-01-05"}', "2027-01-05"))

    def test_a_number_written_differently_is_a_change_but_a_quantity_is_not(self):
        doc = self.made()
        face = json.loads(doc.result)
        face["doc_no"] = "0IV8"
        face["lines"][0]["qty"] = "2.00"
        doc.result = json.dumps(face)
        payload = intake.build_payload(doc)
        self.assertEqual((payload["doc_no"], payload["lines"][0]["qty"]), ("0IV8", 2.0))
        self.assertFalse(amendment._same("0012", "12"))
        self.assertTrue(amendment._same("2", "2.00", numeric=True))

    def test_changing_the_party_no_longer_keeps_the_old_supplier(self):
        doc = self.made()
        face = json.loads(doc.result)
        face.update(supplier_name="Seller R", supplier_tax_id="9999999999995", supplier_branch_no="00002")
        doc.result = json.dumps(face)
        payload = intake.build_payload(doc)
        self.assertNotIn("supplier", payload)
        self.assertEqual((payload["supplier_name"], payload["supplier_tax_id"], payload["supplier_branch_type"]),
                         ("Seller R", "9999999999995", "branch"))

    def test_an_original_written_to_the_ledger_meanwhile_is_not_amended(self):
        doc = self.made()
        STATE["amendable"] = False
        self.assertRaises(ValueError, intake.submit_chat, doc.name)
        self.assertEqual(STATE["posted"], [])




class LineRecommendation(unittest.TestCase):
    """12-04：LINE 按行追问（`integrations/line_items._question`）按共用分派的行推荐把推荐按钮排第一（同卡片「ERP 物料」题，
    `express.operator.line_choice`）；每行一样排那个「全部…」，不一样排「逐项选择」，有的行没推荐不改顺序。分派与「一批推荐」的
    判法本身在 tests/test_preselect_parity.py / test_write_precheck.py 核；这里换成按行给定的推荐。"""

    def setUp(self):
        self.recs = {}
        operator = _module("pearnly_erp_portal.express.operator",
                           line_choice=lambda company, direction, result, rows: {index: (self.recs.get(index, ""), "", "")
                                                                                for index, _name, _line in rows})
        sys.modules["pearnly_erp_portal.express"].operator = operator
        seen = lambda values: (lambda found: "" if not found or "" in found else found[0] if len(set(found)) == 1 else "*")(
            [str(value or "") for value in values])
        _module("pearnly_core.write_precheck").__path__ = []
        _module("pearnly_core.write_precheck.preselect", common=seen, MIXED="*")
        self.doc = types.SimpleNamespace(name="LI-1", company="CO-1", direction="purchase", party="", line_choices=json.dumps(
            {"lines": [{"item_type": "goods", "product": None, "decided": False},
                       {"item_type": "goods", "product": None, "decided": False}], "warehouse": None}),
            result=json.dumps({"doc_no": "IV1", "supplier_name": "ACME",
                               "lines": [{"description": "ค่าขนส่ง"}, {"description": "ค่าขนส่ง 2"}]}))

    def values(self, message):
        from urllib.parse import parse_qs

        return [parse_qs(row["action"]["data"]).get("v", [""])[0] for row in message["quickReply"]["items"]]

    def test_recommended_buttons_come_first(self):
        self.recs = {0: "@record", 1: "@record"}
        self.assertEqual(self.values(line_items._question(self.doc, {"step": "rows"})), ["all_none", "all_new", "each", "cancel"])
        self.assertEqual(self.values(line_items._question(self.doc, {"step": "row", "i": 1})), ["none", "new", "pick", "cancel"])
        self.recs = {0: "@record", 1: "__new__"}
        self.assertEqual(self.values(line_items._question(self.doc, {"step": "rows"})), ["each", "all_new", "all_none", "cancel"])
        self.recs = {0: "@record"}
        self.assertEqual(self.values(line_items._question(self.doc, {"step": "rows"})), ["all_new", "all_none", "each", "cancel"])
        self.recs = {0: "P-9", 1: "P-9"}  # 推荐已有物料：排「选已有物料」
        self.assertEqual(self.values(line_items._question(self.doc, {"step": "row", "i": 0}))[0], "pick")

    def test_a_new_goods_line_is_asked_allow_negative_stock_before_the_warehouse_once_per_name(self):
        """12-17：选了新建并动库存的行，物料都定完后、问仓之前逐行问「允许负库存」（是 = Y，否 = N 不写）；同一会话答过同名照记。"""
        lines = [{"item_type": "goods", "product": None, "decided": True, "new": True},
                 {"item_type": "service", "product": None, "decided": True, "new": False}]
        value = {"lines": lines, "warehouse": None}
        express = mock.patch.object(line_items, "asks_negallow", side_effect=lambda company: company == self.doc.company)
        express.start()
        self.addCleanup(express.stop)
        self.assertEqual(line_items._pending(value, self.doc.company), "negallow")
        self.assertEqual(line_items._negallow_rows(value, self.doc.company), [0])  # 只记账的行不问
        # 12-18：接 MR.ERP、没接账本的公司物料上没有这一项：不问，直接到仓
        self.assertEqual(line_items._negallow_rows(value, "CO-MRERP"), [])
        self.assertEqual(line_items._pending(value, "CO-MRERP"), "warehouse")
        self.doc.line_choices = json.dumps(value)
        question = line_items._question(self.doc, {"step": "negallow"})
        self.assertEqual(question["text"].splitlines()[-2:], ["express.item.negallow", "1. ค่าขนส่ง"])
        self.assertEqual(self.values(question), ["ny", "nn", "cancel"])
        lines[0]["negallow"] = "N"
        self.assertEqual(line_items._pending(value, self.doc.company), "warehouse")
        lines[0].pop("negallow")
        written = []
        with mock.patch.object(line_items, "_set_negallow", side_effect=lambda doc, payload, index, answer: written.append((index, answer))), \
                mock.patch.object(line_items, "_norm", side_effect=lambda label: label), \
                mock.patch.object(line_items, "_locked_doc", return_value=self.doc):
            line_items._seen_negallow(self.doc, {line_items.NEGALLOW_SEEN: {"ค่าขนส่ง": "Y"}})
            line_items._seen_negallow(self.doc, {line_items.NEGALLOW_SEEN: {"อื่น": "Y"}})
        self.assertEqual(written, [(0, "Y")])


if __name__ == "__main__":
    unittest.main()
