"""采购列表 / 单张白名单接口（`purchasing.api.api_list_purchases` / `api_get_purchase`）能调通、回约定的列。

10-09 46fe0003c 改报错翻译时误删了 `purchasing.service.LIST_FIELDS`，两个接口从那以后一调就 NameError，没有测试发现
（12-04 真机拼车第 6 任发现）。替身只换框架与权限、公司；被测的是真的 service 与 api。
"""
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "apps" / "pearnly_erp_portal"))
sys.path.insert(0, str(ROOT / "apps" / "pearnly_core"))

CALLS = []


def _install():
    frappe = types.ModuleType("frappe")
    frappe._ = lambda text: text
    frappe.session = types.SimpleNamespace(user="a@x")
    frappe.whitelist = lambda *args, **kwargs: (lambda fn: fn)
    frappe.get_list = lambda doctype, **kwargs: CALLS.append((doctype, kwargs)) or [{"name": "PI-1"}]
    utils = types.ModuleType("frappe.utils")
    utils.now = lambda: "2026-12-04 00:00:00"
    utils.nowdate = lambda: "2026-12-04"
    utils.cint = lambda value: int(value or 0)
    utils.flt = lambda value, *args: float(value or 0)
    utils.getdate = lambda value: value
    frappe.utils = utils
    sys.modules.setdefault("frappe", frappe)
    sys.modules.setdefault("frappe.utils", utils)
    return sys.modules["frappe"]


frappe = _install()
from pearnly_erp_portal.purchasing import api, service  # noqa: E402


class PurchaseApi(unittest.TestCase):
    def setUp(self):
        CALLS.clear()
        for name, value in (("require", lambda *args, **kwargs: None),):
            patcher = mock.patch.object(service.guard, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(service, "_purchase_query", lambda **kwargs: ({"company": "CO-1"}, None))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(service.frappe, "get_list",
                                    lambda doctype, **kwargs: CALLS.append((doctype, kwargs)) or [{"name": "PI-1"}])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_list_endpoint_returns_the_list_columns(self):
        self.assertEqual(api.api_list_purchases(limit="20", start="0"), [{"name": "PI-1"}])
        doctype, kwargs = CALLS[-1]
        self.assertEqual(doctype, "Purchase Document")
        self.assertEqual(kwargs["fields"], list(service.LIST_FIELDS))
        self.assertIn("payment_status", kwargs["fields"])
        self.assertEqual((kwargs["limit_start"], kwargs["limit_page_length"]), (0, 20))

    def test_the_single_document_endpoint_returns_the_list_columns_and_lines(self):
        doc = types.SimpleNamespace(get=lambda field, default=None: {"name": "PI-1", "company": "CO-1", "lines": [],
                                                                     "grand_total": 107}.get(field, default))
        with mock.patch.object(service, "_get", return_value=doc):
            data = api.api_get_purchase(name="PI-1")
        self.assertEqual({field for field in service.LIST_FIELDS} - set(data), set())
        self.assertEqual((data["name"], data["grand_total"], data["lines"]), ("PI-1", 107, []))


if __name__ == "__main__":
    unittest.main()
