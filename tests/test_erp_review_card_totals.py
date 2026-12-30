"""ERP 复核卡上改过的数能照改的写进账本（D-23）：从就地改一格走到写账载荷，金额规则全用真的。

断言的是应有状态（不连库；`express.guide_documents` / `integrations.intake` / `purchasing.recognition` / `purchasing.amendment` /
`purchasing.amounts` / `sales.contracts` / `recognition.checks` / `express.contracts` 都是真文件，只有取单、主档是替身）：
- 识别对得上票面的票，改数量 / 单价、加行、删行后提交：写账前的票面合计核对放行，载荷的税前、税额、合计、每行金额等于改后的数；
- 没改过的照原数写；没人改过而合计却不同的照旧停；确认之后单据合计又变的照旧停；
- 识别就对不上的票（读错、缺页）：复核卡标出票面合计、给一格改、这一张先不写；改了别的数仍对不上照旧停，改对了才写；
- 小票「抵不抵」在改数之后重算，改过的数不被票面折回去；
- CC 里修改识别来的采购单：改明细后同一口径，不再停在「没有票面合计」；
- 网页表单与 LINE「编辑」页：改了数照旧核，把票面合计一起改对就写得进。

    python3 tests/test_erp_review_card_totals.py
"""
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ERP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))


class Doc(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value

    def save(self, ignore_permissions=False):
        pass


def _module(name, **attrs):
    module = sys.modules.get(name) or types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    parent, _dot, leaf = name.rpartition(".")
    if parent in sys.modules:
        setattr(sys.modules[parent], leaf, module)
    return module


def _throw(message, exc=ValueError):
    raise exc(message)


frappe = _module("frappe", _=lambda text, lang=None: text, throw=_throw, PermissionError=PermissionError, clear_messages=lambda: None,
                 DoesNotExistError=LookupError, ValidationError=ValueError, session=types.SimpleNamespace(user="u@x"),
                 whitelist=lambda *a, **k: (lambda f: f), local=types.SimpleNamespace(lang="th"))
frappe.__path__ = []
frappe.db = types.SimpleNamespace(get_value=lambda *a, **k: None, exists=lambda *a, **k: False,
                                  get_single_value=lambda *a, **k: "th", commit=lambda: None)
_module("frappe.utils", add_to_date=None, now=lambda: "2026-12-23 10:00:00", now_datetime=None, nowdate=lambda: "2026-12-23")
for name in ("pearnly_erp_portal", *(f"pearnly_erp_portal.{part}" for part in (
        "access", "integrations", "purchasing", "sales", "express", "masters", "recognition", "products", "numbering", "inventory"))):
    _module(name).__path__ = [str(ERP / name.partition(".")[2])]
_module("pearnly_erp_portal.access.guard", require=lambda capability: None, has=lambda capability, user=None: True)
for name in ("purchasing.files", "sales.files", "sales.access", "recognition.billing", "recognition.originals", "recognition.policy",
             "integrations.line_cards", "integrations.line_out"):
    _module(f"pearnly_erp_portal.{name}")
_module("pearnly_erp_portal.integrations.line_flow", FALLBACK="__fallback__", FROM_DOCUMENT="__document__", FALLBACK_LABELS={},
        MAX_CHOICES=10)
import pearnly_core  # noqa: E402

_module("pearnly_core.line")
_module("pearnly_core.line_binding")
_module("pearnly_core.originals").__path__ = []
_module("pearnly_core.originals.registered")
_module("pearnly_core.originals.rules", recognition_type=None, UPLOAD_MAX_BYTES=1)
_module("pearnly_erp_portal.integrations.line_items", mark_chosen=lambda doc, lines: None, settle_new=lambda doc, value: [], received=lambda doc: "",
        choices_of=lambda doc: json.loads(doc.get("line_choices") or "null"),
        chosen_line=lambda found: {**{key: found.get(key) for key in ("item_type", "product", "decided")}, "new": False},
        _party=lambda doc, result: ("", ""), _place=lambda doc, value, payload: None)
_module("pearnly_erp_portal.products.line_memory",
        suggest=lambda row, **kw: {"item_type": "service", "product": None, "decided": False})
SLIP = {"answer": ""}
_module("pearnly_erp_portal.express.choices", SLIP_CHOICE="slip_vat", slip_answer=lambda company, result, ticket="", session_id="": SLIP["answer"])


def _load(name):
    path = ERP / (name.replace(".", "/") + ".py")
    spec = importlib.util.spec_from_file_location("pearnly_erp_portal." + name, path)
    module = importlib.util.module_from_spec(spec)
    _module("pearnly_erp_portal." + name, **{})
    sys.modules["pearnly_erp_portal." + name] = module
    parent, _dot, leaf = ("pearnly_erp_portal." + name).rpartition(".")
    setattr(sys.modules[parent], leaf, module)
    spec.loader.exec_module(module)
    return module


for _name in ("masters.contracts", "recognition.checks", "recognition.dates", "purchasing.amounts", "purchasing.contracts", "sales.contracts"):
    _load(_name)
contracts = _load("express.contracts")
purchase_amounts = sys.modules["pearnly_erp_portal.purchasing.amounts"]
sales_contracts = sys.modules["pearnly_erp_portal.sales.contracts"]
recognition = _load("purchasing.recognition")
sales_recognition = _load("sales.recognition")
sales_recognition._customer = lambda result, company: ""


def _purchase_totals(payload):
    """`purchasing.entry._calculate` 同一次调用。"""
    return purchase_amounts.calculate(payload.get("lines"), has_vat=payload.get("has_vat", True) not in (False, 0),
                                      price_mode=payload.get("price_mode") or "exclusive", discount_total=payload.get("discount_total", 0),
                                      rounding=payload.get("rounding", 0), discount_before_vat=True, vat_from_total=True)


def _sales_totals(payload):
    """`sales.entry._calculate` 同一次调用。"""
    return sales_contracts.compute_totals(payload["lines"], vat_rate=payload.get("vat_rate") if payload.get("has_vat") else 0,
                                          header_discount_amount=payload.get("header_discount") or 0,
                                          price_includes_vat=bool(payload.get("price_includes_vat")))


_module("pearnly_erp_portal.purchasing.entry", preview=_purchase_totals, LINE_FIELDS=(
    "item_type", "product", "description", "qty", "unit", "unit_price", "discount", "vat_rate", "wht_rate", "warehouse", "new_item"))
_module("pearnly_erp_portal.sales.entry", preview=_sales_totals)
RECORDS = {}
_module("pearnly_erp_portal.purchasing.records", get=lambda name: RECORDS[name])
amendment = _load("purchasing.amendment")
intake = _load("integrations.intake")
G = _load("express.guide_documents")

TAX = "0105536000000"


def purchase(total=192.60, lines=None, **extra):
    """识别完的一张采购票（`purchasing.recognition` 出口的形状）：180 + 7% = 192.60。"""
    result = {"doc_no": "A5-6912-2311", "doc_date": "2026-12-23", "supplier_name": "ZA5B", "has_vat": True, "price_mode": "exclusive",
              "printed": {"subtotal": 180, "discount": None, "vat": 12.60, "total": total},
              "lines": lines or [{"description": "น้ำมัน", "qty": 1, "unit_price": 180, "vat_rate": 7, "item_type": "service"}], **extra}
    return {**result, "review": recognition.review(result)}


def sale(**extra):
    result = {"doc_no": "SL-1", "doc_date": "2026-12-23", "buyer_name": "ท001", "has_vat": True, "vat_rate": 7, "price_includes_vat": False,
              "printed": {"subtotal": 200, "vat": 14, "total": 214}, "lines": [{"description": "ปูน", "qty": 2, "unit_price": 100}], **extra}
    return {**result, "review": sales_recognition.review(result)}


class Base(unittest.TestCase):
    def setUp(self):
        SLIP["answer"] = ""
        RECORDS.clear()

    def open(self, result, direction="purchase", **extra):
        self.doc = Doc(name="LI-1", status="ready", direction=direction, company="CO-1", source="cc", sent_by="u@x", modified="t",
                       source_file_name="a.pdf", source_file="F-1", is_paid=0, payment_method="cash", result=json.dumps(result),
                       line_choices=json.dumps({"lines": [{"item_type": "service", "decided": True} for _ in result["lines"]]}), **extra)
        G._record = lambda ctx, doc_id: self.doc
        intake._owned = lambda name, lock=False: self.doc
        intake._file_name = lambda doc: doc.get("source_file")
        return G._row("I:LI-1", self.doc)

    def edit(self, field, value):
        return G.edit({}, "I:LI-1", field, value)

    def written(self):
        """提交 → 写账前核对 → 写账载荷：回 (停下的原因, 载荷票面)。"""
        payload = intake.build_payload(self.doc)
        found = (_purchase_totals if self.doc.direction == "purchase" else _sales_totals)(payload)
        stop = contracts.printed_hold(bool(payload.get("ocr_review")), payload.get("printed_total"), found["grand_total"],
                                      found.get("net_payable"), contracts.confirmed_total(payload.get("ocr_review")))
        if stop:
            return stop, None
        body = contracts.document(
            ref="PI-1", direction=self.doc.direction, doc_date=payload["doc_date"], number="N1", company={"tax_id": TAX},
            party={"name": "x"}, paid=False, has_vat=bool(payload.get("has_vat", True)), total=found["grand_total"], vat=found["vat_amount"],
            lines=[{"name": row["description"], "qty": row["qty"], "amount": row["line_total"]} for row in
                   [{**line, **total} for line, total in zip(payload["lines"], found["lines"])]])
        return None, contracts.pages(contracts.checked(body))[0]["fields"]

    def amounts(self):
        stop, fields = self.written()
        self.assertIsNone(stop)
        return fields["subtotal"], fields["vat"], fields["total_amount"], [(row["qty"], row["subtotal"]) for row in fields["items"]]


class Consistent(Base):
    def test_untouched_is_written_as_read(self):
        row = self.open(purchase())
        self.assertEqual((row["blocking"], "printed_total" in row["face"]), ([], False))
        self.assertEqual(self.amounts(), ("180.00", "12.60", "192.60", [("1", "180.00")]))

    def test_changed_quantity_and_price_are_written_as_changed(self):
        """真机那张：1 × 180 改成 2 × 95，卡上 203.30。"""
        self.open(purchase())
        self.edit("lines.0.qty", "2")
        self.assertEqual(self.amounts(), ("360.00", "25.20", "385.20", [("2", "360.00")]))
        row = self.edit("lines.0.unit_price", "95")
        self.assertEqual((row["face"]["total"], row["blocking"], "printed_total" in row["face"]), ("203.30", [], False))
        self.assertEqual(self.amounts(), ("190.00", "13.30", "203.30", [("2", "190.00")]))

    def test_changing_back_and_removing_every_line_first(self):
        self.open(purchase())
        self.edit("lines.0.qty", "2")
        self.edit("lines.0.qty", "1")
        self.assertEqual(self.amounts()[2], "192.60")
        self.edit("lines.0.remove", "")
        self.edit("lines.add", "")
        self.edit("lines.0.description", "ค่าขนส่ง")
        self.edit("lines.0.unit_price", "300")
        self.assertEqual(self.amounts(), ("300.00", "21.00", "321.00", [("1", "300.00")]))

    def test_added_and_removed_lines(self):
        self.open(purchase())
        self.edit("lines.add", "")
        self.edit("lines.1.description", "ค่าขนส่ง")
        self.edit("lines.1.unit_price", "20")
        self.assertEqual(self.amounts(), ("200.00", "14.00", "214.00", [("1", "180.00"), ("1", "20.00")]))
        self.edit("lines.0.remove", "")
        self.assertEqual(self.amounts(), ("20.00", "1.40", "21.40", [("1", "20.00")]))

    def test_sales_follow_the_same_rule(self):
        self.open(sale(), "sales")
        self.assertEqual(self.amounts(), ("200.00", "14.00", "214.00", [("2", "200.00")]))
        self.edit("lines.0.qty", "3")
        self.assertEqual(self.amounts(), ("300.00", "21.00", "321.00", [("3", "300.00")]))

    def test_a_changed_name_or_number_does_not_loosen_the_check(self):
        self.open(purchase())
        self.edit("doc_no", "X-1")
        self.edit("lines.0.description", "ดีเซล")
        self.assertNotIn("confirmed", json.loads(intake.build_payload(self.doc)["ocr_review"]))

    def test_a_total_nobody_changed_is_still_held(self):
        self.open(purchase())
        result = json.loads(self.doc.result)
        result["lines"][0]["qty"] = 2      # 不经复核卡的改动（拼单出错这类）
        self.doc.result = json.dumps(result)
        self.assertEqual(self.written()[0], contracts.PRINTED_TOTAL_MISMATCH)

    def test_a_total_that_moves_after_the_person_confirmed_is_held(self):
        self.open(purchase())
        self.edit("lines.0.qty", "2")
        result = json.loads(self.doc.result)
        result["lines"][0]["unit_price"] = 150
        self.doc.result = json.dumps(result)
        self.assertEqual(self.written()[0], contracts.PRINTED_TOTAL_MISMATCH)


class Misread(Base):
    """识别就对不上：票面 1,070，读到的明细只有 180（缺页）。"""

    def test_the_card_marks_it_and_offers_the_printed_total(self):
        row = self.open(purchase(total=1070))
        self.assertEqual((row["face"]["printed_total"], row["cells"].get("printed_total"), row["blocking"]),
                         ("1070.00", "amount", ["printed_total"]))
        self.assertIn("printed_total", row["editable"])
        self.assertIn("amount", row["marks"])
        self.assertEqual(self.written()[0], contracts.PRINTED_TOTAL_MISMATCH)

    def test_editing_one_line_does_not_let_a_short_document_through(self):
        self.open(purchase(total=1070))
        row = self.edit("lines.0.qty", "2")
        self.assertEqual(row["blocking"], ["printed_total"])
        self.assertEqual(self.written()[0], contracts.PRINTED_TOTAL_MISMATCH)

    def test_filling_the_missing_line_or_the_printed_total_lets_it_through(self):
        self.open(purchase(total=1070))
        self.edit("lines.add", "")
        self.edit("lines.1.description", "หน้า 2")
        row = self.edit("lines.1.unit_price", "820")
        self.assertEqual(row["blocking"], [])
        self.assertEqual(self.amounts()[2], "1070.00")
        self.edit("lines.0.qty", "2")     # 补齐之后再改的数同样算人确认的
        self.assertEqual(self.amounts()[2], "1262.60")

        self.open(purchase(total=1070))
        row = self.edit("printed_total", "192.60")
        self.assertEqual((row["blocking"], row["face"]["printed_total"]), ([], "192.60"))
        self.assertEqual(self.amounts()[2], "192.60")
        review = json.loads(intake.build_payload(self.doc)["ocr_review"])
        self.assertEqual(review["total"], 1070)     # 识别读到的留着，与人改的分得清

    def test_a_missing_printed_total_is_offered_and_a_bad_value_refused(self):
        row = self.open(purchase(total=None))
        self.assertEqual((row["face"]["printed_total"], row["blocking"]), ("", ["printed_total"]))
        self.assertTrue(row["blocking_text"]["printed_total"])   # 为什么写不了：单据页现成那句（没有票面合计）
        for value in ("abc", "0", ""):
            self.assertEqual(self.edit("printed_total", value), {"refused": "amount_invalid"})
        self.assertEqual(self.written()[0], contracts.PRINTED_TOTAL_MISSING)


class Slip(Base):
    """小票「抵不抵」在提交时按答案重算：改过的数不能被票面折回去。"""

    def slip(self, printed, lines, **extra):
        result = {"doc_no": "R-1", "doc_date": "2026-12-23", "supplier_name": "7-11", "supplier_tax_id": TAX, "document_type": "receipt",
                  "read_has_vat": True, "has_vat": True, "printed": printed, "lines": lines, **extra}
        recognition._finish(result)
        return {**result, "review": recognition.review(result)}

    def test_an_inclusive_slip_keeps_the_changed_quantity_for_both_answers(self):
        line = {"description": "กาแฟ", "qty": 1, "unit_price": 107, "vat_rate": 7}
        for answer, expected in (("claim", ("200.00", "14.00", "214.00")), ("expense", ("214.00", "0.00", "214.00"))):
            SLIP["answer"] = answer
            self.open(self.slip({"subtotal": 100, "vat": 7, "total": 107}, [dict(line)], price_mode="inclusive"))
            self.edit("lines.0.qty", "2")
            self.assertEqual(self.amounts()[:3], expected, answer)

    def test_an_exclusive_slip_keeps_its_vat_in_the_cost(self):
        SLIP["answer"] = "expense"
        self.open(self.slip({"subtotal": 100, "vat": 7, "total": 107}, [{"description": "อาหาร", "qty": 1, "unit_price": 100, "vat_rate": 7}]))
        self.assertEqual(self.amounts()[2], "107.00")
        row = self.edit("lines.0.qty", "2")
        self.assertEqual([line["amount"] for line in row["face"]["lines"]], ["200", "7.0"])   # 税那一行卡上看得见，照卡上的写
        self.assertEqual(self.amounts()[2], "207.00")
        self.edit("lines.1.unit_price", "14")
        self.assertEqual(self.amounts(), ("214.00", "0.00", "214.00", [("2", "200.00"), ("1", "14.00")]))
        SLIP["answer"] = "claim"          # 回去改答案：税记进项，那一行不要了，合计不变
        self.assertEqual(self.amounts(), ("200.00", "14.00", "214.00", [("2", "200.00")]))

    def test_the_withholding_found_when_the_vat_is_claimed_reaches_the_changed_line(self):
        """票面 100 + 7 − 预扣 3 = 104，行上读成 wht_rate 0：选抵之后才认得出 3%，改过的行也要带上。"""
        self.open(self.slip({"subtotal": 100, "vat": 7, "total": 104}, [
            {"description": "บริการ", "qty": 1, "unit_price": 100, "vat_rate": 7, "wht_rate": 0}], price_mode="exclusive"))
        SLIP["answer"] = "claim"
        self.edit("lines.0.qty", "2")
        payload = intake.build_payload(self.doc)
        self.assertEqual([row["wht_rate"] for row in payload["lines"]], [3.0])
        self.assertEqual(float(_purchase_totals(payload)["net_payable"]), 208.0)
        self.assertIsNone(self.written()[0])

    def test_a_line_added_to_an_exclusive_slip_keeps_its_own_choice(self):
        """税那一行留在最后，新行加在它前面：选抵、税那一行去掉后，每行的选择不错位（错位会把入库的行记成服务）。"""
        self.open(self.slip({"subtotal": 100, "vat": 7, "total": 107}, [{"description": "อาหาร", "qty": 1, "unit_price": 100, "vat_rate": 7}]))
        intake.line_items.choices_of = lambda doc: json.loads(doc.line_choices)
        self.edit("lines.add", "")
        chosen = json.loads(self.doc.line_choices)
        self.assertEqual([bool(line) for line in chosen["lines"]], [True, False, True])
        chosen["lines"][1] = {"item_type": "goods", "product": "PRD-1", "decided": True}
        self.doc.line_choices = json.dumps(chosen)
        self.edit("lines.1.description", "น้ำ")
        self.edit("lines.1.unit_price", "10")
        for answer, types_ in (("claim", ["service", "goods"]), ("expense", ["service", "goods", "service"])):
            SLIP["answer"] = answer
            self.assertEqual([row["item_type"] for row in intake.build_payload(self.doc)["lines"]], types_, answer)

    def test_the_vat_line_added_by_a_later_answer_follows_the_changed_quantity(self):
        SLIP["answer"] = "claim"
        slip = self.slip({"subtotal": 100, "vat": 7, "total": 107}, [{"description": "อาหาร", "qty": 1, "unit_price": 100, "vat_rate": 7}],
                         vat_choice="claim")
        self.assertEqual(len(slip["lines"]), 1)
        self.open(slip)
        self.edit("lines.0.qty", "2")
        SLIP["answer"] = "expense"
        self.assertEqual(self.amounts(), ("214.00", "0.00", "214.00", [("2", "200.00"), ("1", "14.00")]))


class Amend(Base):
    """CC 里修改识别来的采购单。"""

    def amend(self, **extra):
        RECORDS["PD-8"] = {"name": "PD-8", "company": "CO-1", "doc_no": "IV8", "doc_date": "2026-12-20", "supplier_name": "S", "has_vat": 1,
                           "price_mode": "exclusive", "printed_total": 192.6, "ocr_review": '{"codes":[],"total":192.6}',
                           "lines": [{"item_type": "service", "description": "a", "qty": 1.0, "unit_price": 180.0, "vat_rate": 7}], **extra}
        face = amendment.face(amendment.form_payload("PD-8"))
        return self._open_amend(face)

    def _open_amend(self, face):
        self.open(face)
        self.doc.update(source_file_name=None, source_file=None, amends="PD-8")
        return G._row("I:LI-1", self.doc)

    def test_changed_lines_are_written_as_changed(self):
        self.assertEqual(self.amend()["blocking"], [])
        self.edit("lines.0.qty", "3")
        self.assertEqual(self.amounts(), ("540.00", "37.80", "577.80", [("3", "540.00")]))

    def test_a_second_amend_keeps_what_was_confirmed_before(self):
        row = self.amend(ocr_review='{"codes":[],"total":192.6,"confirmed":385.2}',
                         lines=[{"item_type": "service", "description": "a", "qty": 2.0, "unit_price": 180.0, "vat_rate": 7}])
        self.assertEqual(row["blocking"], [])
        self.assertEqual(self.amounts()[2], "385.20")

    def test_a_changed_due_date_is_not_put_back_by_the_old_marks(self):
        """复核卡上改过的到期日（第二批）与票面合计、人确认的合计（D-23）存在同一份标记里：改哪样都不丢另一样。"""
        self.amend(ocr_review='{"codes":[],"total":192.6,"due":"2027-01-14"}', due_date="2027-01-14")
        face = amendment.face(amendment.form_payload("PD-8"))
        for due in ("2027-02-01", ""):
            out = amendment.payload("PD-8", {**face, "printed_due": due, "confirmed_total": 577.8}, None)
            want = {"codes": [], "total": 192.6, "confirmed": 577.8, **({"due": due} if due else {})}
            self.assertEqual((out["due_date"], json.loads(out["ocr_review"])), (due or None, want))

    def test_a_typed_document_with_only_a_due_date_is_not_checked_as_a_recognised_one(self):
        row = self.amend(ocr_review='{"due":"2027-01-14"}', due_date="2027-01-14", printed_total=None)
        self.assertEqual(row["blocking"], [])
        self.assertNotIn("recognized", amendment.face(amendment.form_payload("PD-8")))

    def test_a_document_that_never_added_up_still_needs_its_printed_total(self):
        self.assertEqual(self.amend(printed_total=1070)["blocking"], ["printed_total"])
        self.edit("lines.0.qty", "3")
        self.assertEqual(self.written()[0], contracts.PRINTED_TOTAL_MISMATCH)
        self.assertEqual(self.edit("printed_total", "577.80")["blocking"], [])
        self.assertEqual(self.amounts()[2], "577.80")

    def test_an_earlier_confirmation_does_not_cover_a_later_mismatch(self):
        """确认过 385.20 的单后来在别处改成 540 停下：再在 CC 里改一格不算人确认过那段差额。"""
        self.assertEqual(self.amend(ocr_review='{"codes":[],"total":192.6,"confirmed":385.2}', lines=[
            {"item_type": "service", "description": "a", "qty": 3.0, "unit_price": 180.0, "vat_rate": 7}])["blocking"], ["printed_total"])
        self.assertEqual(self.edit("lines.0.qty", "4")["blocking"], ["printed_total"])
        self.assertEqual(self.written()[0], contracts.PRINTED_TOTAL_MISMATCH)

    def test_a_hand_entered_document_is_not_checked(self):
        row = self.amend(ocr_review=None, printed_total=0)
        self.assertEqual((row["blocking"], "printed_total" in row["face"]), ([], False))
        self.edit("lines.0.qty", "3")
        self.assertEqual(self.amounts()[2], "577.80")


class EditPages(Base):
    """网页表单与 LINE「编辑」页不走「改过就放行」：页面上本来就有「票面合计」一栏。改了数没改它照旧停，改对了就写得进。"""

    def page(self, direction, **changed):
        """`integrations.intake.submit` 的提交：页面上的内容 + 服务端按这张卡补的识别标记。"""
        form = intake.build_payload(self.doc)
        form["lines"][0].update(changed.pop("line"))
        form.update(changed)
        found = (_purchase_totals if direction == "purchase" else _sales_totals)(form)
        return contracts.printed_hold(True, form["printed_total"], found["grand_total"], found.get("net_payable"),
                                      contracts.confirmed_total(form["ocr_review"])), float(found["grand_total"])

    def test_a_changed_quantity_goes_through_once_the_printed_total_is_changed_too(self):
        for direction, result, total in (("purchase", purchase(), 385.2), ("sales", sale(), 428.0)):
            with self.subTest(direction=direction):
                self.open(result, direction)
                line = {"qty": 4 if direction == "sales" else 2}
                self.assertEqual(self.page(direction, line=line), (contracts.PRINTED_TOTAL_MISMATCH, total))
                self.assertEqual(self.page(direction, line=line, printed_total=total), (None, total))


if __name__ == "__main__":
    unittest.main()
