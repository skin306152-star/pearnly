"""Offline checks for the Thai Revenue Department (RD) lookup parser.

No network, no Frappe: the fixtures are **real responses** captured from
`rdws.rd.go.th` on 2026-09-23 (tax id 0105546015062), so the parser is asserted
against the shape the service actually sends — not the shape we hoped for.

Why this matters: the old project's table only knew `vProvinceName` / `vThumbolName`
tags while the live response uses `vProvince` / `vThambol` / `vAmphur`. Parsing only
the documented shape silently drops the province and district from the address.
"""
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.revenue_department import contracts as rd  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TAX_ID = "0105546015062"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class NormalizeTin(unittest.TestCase):
    def test_keeps_thirteen_digits_and_strips_separators(self):
        self.assertEqual(rd.normalize_tin("0-1055-46015-06-2"), TAX_ID)
        self.assertEqual(rd.normalize_tin(TAX_ID), TAX_ID)

    def test_rejects_wrong_length(self):
        for value in ("", None, "123", "010554601506299", "abcdefghijklm"):
            self.assertEqual(rd.normalize_tin(value), "")


class VatResponse(unittest.TestCase):
    def setUp(self):
        self.fields = rd.raw_fields(fixture("rd_vat_0105546015062.xml"))

    def test_flattens_v_prefixed_fields(self):
        self.assertEqual(self.fields.get("NID"), TAX_ID)
        self.assertEqual(self.fields.get("BranchNumber"), "0")
        self.assertEqual(self.fields.get("HouseNumber"), "14")
        # `anyType` 那种包装不该出现在字段表里。
        self.assertNotIn("anyType", self.fields)

    def test_address_uses_live_tag_names(self):
        """线上返回的是 vProvince / vThambol / vAmphur，不是 *Name —— 两处都不能缺。"""
        address = rd.full_address(self.fields)
        for part in ("14", "รามคำแหง 189", "มีนบุรี", "กรุงเทพมหานคร", "10510"):
            self.assertIn(part, address)

    def test_payload_matches_the_form_fields(self):
        data = rd.vat_payload(self.fields, TAX_ID, "Head Office", "Branch {0}")
        self.assertEqual(data["tax_id"], TAX_ID)
        self.assertEqual(data["name"], "บริษัท ซินเซียร์ไอซ์ จำกัด")
        self.assertEqual(data["branch_no"], 0)
        self.assertEqual(data["branch_label"], "Head Office")
        self.assertEqual(data["province"], "กรุงเทพมหานคร")
        self.assertEqual(data["post_code"], "10510")
        self.assertEqual(data["vat_register_date"], "2546-02-14")
        self.assertTrue(data["address"])

    def test_branch_label_follows_the_branch_number(self):
        branched = dict(self.fields, BranchNumber="00042", NID=TAX_ID)
        data = rd.vat_payload(branched, TAX_ID, "Head Office", "Branch {0}")
        self.assertEqual(data["branch_no"], 42)
        self.assertEqual(data["branch_label"], "Branch 00042")


class TinResponse(unittest.TestCase):
    def test_existing_tax_id_is_valid(self):
        fields = rd.raw_fields(fixture("rd_tin_0105546015062.xml"))
        data = rd.tin_payload(fields, TAX_ID)
        self.assertTrue(data["exists"])
        self.assertTrue(data["valid"])
        self.assertEqual(data["nid"], TAX_ID)

    def test_boolean_words_are_understood(self):
        self.assertTrue(rd.truthy({"IsExist": "Yes"}, "IsExist"))
        self.assertTrue(rd.truthy({"IsExist": "TRUE"}, "IsExist"))
        self.assertFalse(rd.truthy({"IsExist": "No"}, "IsExist"))


class ClientsContract(unittest.TestCase):
    def test_garbage_response_yields_no_fields(self):
        self.assertEqual(rd.raw_fields("<html>503</html>"), {})
        self.assertEqual(rd.raw_fields(""), {})

    def test_blank_marker_dash_is_treated_as_missing(self):
        fields = {"HouseNumber": "-", "Province": "กรุงเทพมหานคร"}
        self.assertEqual(rd.pick(fields, "HouseNumber"), "")
        self.assertEqual(rd.full_address(fields), "กรุงเทพมหานคร")

    def test_request_templates_carry_anonymous_credentials(self):
        vat = rd.VAT_SOAP_TPL.format(tax_id=TAX_ID, branch_no=3)
        self.assertIn("anonymous", vat)
        self.assertIn(f"<vat:TIN>{TAX_ID}</vat:TIN>", vat)
        self.assertIn("<vat:BranchNumber>3</vat:BranchNumber>", vat)
        tin = rd.TIN_SOAP_TPL.format(tax_id=TAX_ID)
        self.assertIn(f"<chec:TIN>{TAX_ID}</chec:TIN>", tin)



class SharedLookupTests(unittest.TestCase):
    """共用层查询流程（ERP 录对方档与 CC 税号查询同一套）：用真实响应离线跑一遍，缓存可替换、查不到给原因。"""

    @classmethod
    def setUpClass(cls):
        import types

        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text
        frappe.cache = types.SimpleNamespace(get_value=lambda key: None, set_value=lambda *a, **k: None)
        sys.modules.setdefault("frappe", frappe)
        from pearnly_core.revenue_department import service

        cls.service = service

    def _cache(self):
        store = {}

        class Cache:
            get = staticmethod(lambda tin, branch, kind: store.get((tin, branch, kind)))
            set = staticmethod(lambda tin, branch, kind, payload, ok, error=None:
                               store.__setitem__((tin, branch, kind), {"ok": ok, "data": payload, "cached": True}
                                                 if ok else {"ok": False, "error": error, "cached": True}))
        return Cache(), store

    def test_vat_registered_company_comes_back_with_name_and_address_and_is_cached(self):
        cache, store = self._cache()
        posts = []
        post = lambda url, body: posts.append(url) or fixture("rd_vat_0105546015062.xml")
        first = self.service.lookup("0-1055-46015-06-2", cache=cache, post=post)
        self.assertTrue(first["ok"])
        self.assertEqual(first["data"]["tax_id"], "0105546015062")
        self.assertTrue(first["data"]["name"] and first["data"]["address"])
        again = self.service.lookup("0105546015062", cache=cache, post=post)
        self.assertTrue(again["cached"])
        self.assertEqual(len(posts), 1)

    def test_failures_say_why(self):
        cache, _store = self._cache()
        self.assertEqual(self.service.lookup("123", cache=cache)["error"], "invalid_format")
        self.assertEqual(self.service.lookup("0105546015062", cache=cache, post=lambda u, b: None)["error"],
                         "rd_unreachable")

    # 税局「查不到」的原话在 vmsgerr 里（真实响应里查到时这一格是空的）；原话取自官网税号工具的测试，没有另拿到真的「查不到」响应
    NOT_FOUND = ('<ServiceResult><vNID /><vmsgerr><anyType>ไม่พบข้อมูลที่ต้องการค้นหา &lt;br&gt; Data not found </anyType></vmsgerr>'
                 '</ServiceResult>')

    def _posts(self, vat):
        return lambda url, body: vat if url == rd.VAT_ENDPOINT else fixture("rd_tin_0105546015062.xml")

    def test_only_the_offices_own_words_mean_not_registered(self):
        """12-23：出错信息、维护网页、空回应原来都当成「没登记」并缓存 7 天，公司被悄悄记成「不是增值税登记户」。"""
        cache, store = self._cache()
        found = self.service.lookup(TAX_ID, cache=cache, post=self._posts(self.NOT_FOUND))
        self.assertEqual(found["error"], "not_vat_registered")
        self.assertEqual(store[(TAX_ID, 0, "vat")]["error"], "not_found")
        for name, reply in (("error text", "<r><vNID /><vmsgerr><anyType>System is busy</anyType></vmsgerr></r>"),
                            ("another error field", "<r><vMessageErr>Data not found</vMessageErr></r>"),
                            ("maintenance page", "<html><p>Service Unavailable"), ("empty reply", "<r></r>"),
                            ("found shape without a tax id", "<r><vNID /><vmsgerr /></r>")):
            cache, store = self._cache()
            with self.subTest(name):
                self.assertEqual(self.service.lookup(TAX_ID, cache=cache, post=self._posts(reply)),
                                 {"ok": False, "error": "parse_error"})
                self.assertEqual(store, {})  # 认不出的不进缓存：下次还能问到真的

    def test_an_unanswered_question_is_remembered_only_when_asked_to(self):
        class Failures(dict):
            get = lambda self, tin, branch: dict.get(self, (tin, branch), "")  # noqa: E731
            set = lambda self, tin, branch, error: self.__setitem__((tin, branch), error)  # noqa: E731
        for reply, error in ((None, "rd_unreachable"), ("<r></r>", "parse_error")):
            asked, failures = [], Failures()
            cache, _store = self._cache()
            post = lambda url, body, reply=reply: asked.append(url) or reply
            for _ in range(3):
                self.assertEqual(self.service.lookup(TAX_ID, cache=cache, post=post, failures=failures)["error"], error)
            self.assertEqual(len(asked), 1)
            self.service.lookup(TAX_ID, cache=cache, post=post)  # 人点的「查询」不看这份记忆，真去问
            self.assertEqual(len(asked), 2)
        failures = Failures()
        self.service.lookup(TAX_ID, cache=self._cache()[0], post=self._posts(self.NOT_FOUND), failures=failures)
        self.assertEqual(failures, {})  # 问到了「没登记」不算没问到


if __name__ == "__main__":
    unittest.main()
