"""Zero-I/O regression: every customer "did it change" comparison in DMS uses one normalization.

12-04 ris: a sales rep created a customer whose DMS record already existed (made on the DMS web
page, house number typed as "300/26 " with a trailing space). The card for "the customer already
exists" (`intake.review.build`) compared the raw strings and showed "300/26 → 300/26" as a change.
The dedup path (`intake.customer_diff`) already ignored whitespace; the existing-customer card, the
claim card (`intake.flow._publish_review`) and the booking editor compared raw strings. They now all
use `contracts.customer_merge.comparable`.
"""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_dms"))

# Whitespace, Thai digits and phone separators are how people type into DMS, not a change.
SAME_PAIRS = (
    ("house_no", "300/26 ", "300/26"),
    ("house_no", " 300/26", "300/26"),
    ("name", "อภิรักษ์  อินธิแสง", "อภิรักษ์ อินธิแสง"),
    ("house_no", "๓๐๐/๒๖", "300/26"),
    ("moo", "๑", "1"),
    ("phone", "038-955633", "038955633"),
    ("phone", "081 234 5678", "081-234-5678"),
    ("tel_work", "038-955633", "038955633"),
    ("people_id", "0-1055-49056-36-3", "0105549056363"),
)
REAL_CHANGES = (
    ("house_no", "300/26", "300/27"),
    ("name", "บริษัท แกรนด์ เทค", "บริษัท แกรนด์ เทค (ไทยแลนด์) จำกัด"),
    ("phone", "038-955633", "038-955634"),
    ("moo", "", "1"),
)


class Isolated(unittest.TestCase):
    def setUp(self):
        guard = patch.dict(sys.modules)
        guard.start()
        self.addCleanup(guard.stop)
        for name in list(sys.modules):
            if name == "frappe" or name.startswith(("frappe.", "pearnly_core", "pearnly_dms")):
                del sys.modules[name]
        self.stub("frappe", _=lambda text: text)
        self.stub("pearnly_core", __path__=[])
        self.stub("pearnly_core.line_session")
        self.stub("pearnly_dms.i18n", t=lambda key, lang=None, **kw: key, line_lang=lambda: "th")
        self.stub("pearnly_dms.line.out")
        self.stub("pearnly_dms.line.identity", matches=lambda *a: True)
        self.merge = importlib.import_module("pearnly_dms.contracts.customer_merge")
        self.diff = importlib.import_module("pearnly_dms.intake.customer_diff")
        self.review = importlib.import_module("pearnly_dms.intake.review")

    def stub(self, name, **attrs):
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        sys.modules[name] = module
        return module


class OneComparison(Isolated):
    def test_typing_differences_are_the_same_value(self):
        for key, a, b in SAME_PAIRS:
            with self.subTest(key=key, a=a):
                self.assertTrue(self.merge.same(key, a, b))

    def test_real_changes_stay_changes(self):
        for key, a, b in REAL_CHANGES:
            with self.subTest(key=key, a=a):
                self.assertFalse(self.merge.same(key, a, b))

    def test_dedup_path_and_existing_customer_path_agree(self):
        current = {key: a for key, a, _ in SAME_PAIRS if key != "people_id"}
        incoming = {key: b for key, _, b in SAME_PAIRS if key != "people_id"}
        self.assertEqual(self.diff.diff_customer_fields(current, incoming), [])
        self.assertEqual(self.review.changed_fields(current, incoming), [])


class ExistingCustomerCard(Isolated):
    """`review.build`：建档撞上已有客户时的那张卡。"""

    def build(self, current, desired):
        conflict = {"customer_id": "16105", "current": current, "desired": desired, "conflicts": []}
        with patch.object(self.review.draft, "master_snapshot", return_value=({}, {})), \
                patch.object(self.review.draft, "display_diffs", side_effect=lambda diffs, geo: diffs), \
                patch.object(self.review, "diff_card", return_value={"type": "flex", "diff": True}), \
                patch.object(self.review.cards, "same_customer_card", return_value={"type": "flex", "same": True}):
            return self.review.build("u", {}, conflict, has_admin=True, existing=True)

    def test_trailing_space_in_dms_is_not_a_change(self):
        # As DMS returned it on 12-04: the contact and delivery blocks carry the same hand-typed value.
        current = {"people_id": "0105549056363", "name": "บริษัท ทดสอบ จำกัด", "house_no": "300/26 ",
                   "moo": "1", "phone": "038-955633", "house_no_ct": "300/26 ", "moo_ct": "1",
                   "house_no_sd": "300/26 ", "moo_sd": "1"}
        desired = {"people_id": "0105549056363", "name": "บริษัท ทดสอบ จำกัด", "house_no": "300/26",
                   "moo": "๑", "phone": "038955633"}
        updated, card = self.build(current, desired)
        self.assertEqual(updated["field_diffs"], [])
        self.assertTrue(card.get("same"))

    def test_a_real_change_is_listed_with_the_values_as_typed(self):
        current = {"people_id": "0105549056363", "name": "บริษัท ทดสอบ", "house_no": "300/26 ",
                   "house_no_ct": "300/26 ", "house_no_sd": "300/26 "}
        desired = {"people_id": "0105549056363", "name": "บริษัท ทดสอบ (ไทยแลนด์) จำกัด", "house_no": "300/26"}
        updated, card = self.build(current, desired)
        self.assertEqual(updated["field_diffs"],
                         [{"field": "name", "old": "บริษัท ทดสอบ", "new": "บริษัท ทดสอบ (ไทยแลนด์) จำกัด"}])
        self.assertTrue(card.get("diff"))


class BookingEditor(Isolated):
    """订车编辑页保存：表单提交会 strip，DMS 原值带空格不能算客户资料被改（否则白写一次客户档）。"""

    KEYS = ("people_id", "name", "phone", "house_no", "moo")

    def test_untouched_form_against_hand_typed_dms_values_is_not_an_edit(self):
        original = {"people_id": "0105549056363", "name": "บริษัท  ทดสอบ", "phone": "038-955633",
                    "house_no": "300/26 ", "moo": "๑"}
        submitted = {"people_id": "0105549056363", "name": "บริษัท ทดสอบ", "phone": "038-955633",
                     "house_no": "300/26", "moo": "1"}
        self.assertEqual(self.merge.edited(submitted, original, self.KEYS), {})

    def test_a_real_edit_is_kept_with_the_submitted_value(self):
        original = {"house_no": "300/26 ", "moo": "1"}
        submitted = {"house_no": "300/27", "moo": "1"}
        self.assertEqual(self.merge.edited(submitted, original, ("house_no", "moo")), {"house_no": "300/27"})


class ClaimCard(Isolated):
    """查重命中后认领：DMS 空着、用身份证补上的项照列，已有且只差空格的不列。"""

    def test_gaps_are_listed_and_whitespace_only_values_are_not(self):
        current = {"prefix_id": "", "house_no": "12/7 "}
        gaps = {"prefix_id": "1", "house_no": "12/7"}
        self.assertEqual(self.review.changed_fields(current, gaps),
                         [{"field": "prefix_id", "old": "", "new": "1"}])

    def test_fields_already_on_the_card_are_skipped(self):
        self.assertEqual(self.review.changed_fields({"prefix_id": ""}, {"prefix_id": "1"}, skip={"prefix_id"}), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
