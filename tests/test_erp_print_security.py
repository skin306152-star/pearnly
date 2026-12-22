"""单据打印的两处越权（验收 10-26）：

- 打印只认库里已有、当前用户读得到的单：原生打印接口收得下页面伪造的整份单据 JSON，不重取就能把别家公司的供应商税号印出来；
- 公司 Logo 只认图片，且是挂在这家公司 Logo 上的，或本人刚上传、没挂到别处的；别人的、挂在别的单据上的私有文件拒收。
- 第二批（主会话 10-26）同一套规则扩到报价 / 销售单、收银小票、交班、盘点：读不到的拒打；采购订单格式只给采购订单、交班只打已交班的；
  客户 / 供应商档只读本单公司或共用档；退货小票只印同一收银台、读得到的原单号。

Run with Frappe installed. No Site, Redis or network: database reads are replaced.
"""
import types
import unittest
from unittest import mock


class Refused(Exception):
    pass


class PrintOnlyStoredReadableDocuments(unittest.TestCase):
    def setUp(self):
        from pearnly_erp_portal.printing import context

        for name, value in (("throw", lambda message, exc=Exception: (_ for _ in ()).throw(exc(message))),
                            ("_", lambda text: text)):
            patcher = mock.patch.object(context.frappe, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_forged_or_unreadable_document_is_refused(self):
        import frappe

        from pearnly_erp_portal.printing import context

        forged = types.SimpleNamespace(doctype=context.PURCHASE, name="PUR-FAKE")
        with mock.patch.object(context.frappe, "db", types.SimpleNamespace(exists=lambda doctype, name: False)):
            with self.assertRaises(frappe.PermissionError):
                context.pearnly_print_context(forged)
        stored = types.SimpleNamespace(doctype=context.PURCHASE, name="PUR-1", has_permission=lambda ptype: False)
        with mock.patch.object(context.frappe, "db", types.SimpleNamespace(exists=lambda doctype, name: True)), \
                mock.patch.object(context.frappe, "get_doc", lambda doctype, name: stored):
            with self.assertRaises(frappe.PermissionError):
                context.pearnly_print_context(types.SimpleNamespace(doctype=context.PURCHASE, name="PUR-1"))
        with self.assertRaises(frappe.PermissionError):
            context.pearnly_print_context(types.SimpleNamespace(doctype="ERP Customer", name="CUS-1"))

    def stored(self, doc):
        from pearnly_erp_portal.printing import context

        return mock.patch.object(context.frappe, "db", types.SimpleNamespace(exists=lambda doctype, name: True)), \
            mock.patch.object(context.frappe, "get_doc", lambda doctype, name: doc)

    def test_only_closed_shifts_print(self):
        import frappe

        from pearnly_erp_portal.printing import context

        shift = types.SimpleNamespace(doctype=context.SHIFT, name="SHIFT-1", status="open", has_permission=lambda ptype: True)
        exists, get_doc = self.stored(shift)
        with exists, get_doc, self.assertRaises(frappe.PermissionError):
            context.pearnly_print_context(types.SimpleNamespace(doctype=context.SHIFT, name="SHIFT-1"))
        for doctype in (context.SALES, context.SALE, context.SHIFT, context.COUNT):
            unreadable = types.SimpleNamespace(doctype=doctype, name="X-1", has_permission=lambda ptype: False)
            exists, get_doc = self.stored(unreadable)
            with exists, get_doc, self.assertRaises(frappe.PermissionError):
                context.pearnly_print_context(types.SimpleNamespace(doctype=doctype, name="X-1"))


    def test_a_draft_transfer_or_adjustment_does_not_print(self):
        import frappe

        from pearnly_erp_portal.printing import context

        for direction in ("transfer", "adjust"):
            for status, allowed in (("draft", False), ("submitted", True), ("void", True)):
                entry = types.SimpleNamespace(doctype=context.STOCK, name="STE-1", direction=direction, status=status,
                                              has_permission=lambda ptype: True)
                exists, get_doc = self.stored(entry)
                with exists, get_doc:
                    if allowed:
                        context.before_print(entry, "before_print", {})
                    else:
                        with self.assertRaises(frappe.PermissionError):
                            context.before_print(entry, "before_print", {})

    def test_refusals_happen_before_the_native_print_renders(self):
        """拒打在原生打印渲染前（`before_print`）判，打印页 / PDF 回 403，不是模板出错的 417（验收 10-27）。"""
        import frappe

        from pearnly_erp_portal.printing import context

        invoice = types.SimpleNamespace(doctype=context.PURCHASE, name="PUR-1", doc_kind="purchase_invoice",
                                        has_permission=lambda ptype: True)
        exists, get_doc = self.stored(invoice)
        with exists, get_doc:
            context.before_print(types.SimpleNamespace(doctype=context.PURCHASE, name="PUR-1"), "before_print", {})
        shift = types.SimpleNamespace(doctype=context.SHIFT, name="SHIFT-1", status="open", has_permission=lambda ptype: True)
        exists, get_doc = self.stored(shift)
        with exists, get_doc, self.assertRaises(frappe.PermissionError):
            context.before_print(types.SimpleNamespace(doctype=context.SHIFT, name="SHIFT-1"), "before_print", {})
        from pearnly_erp_portal import hooks
        for doctype in context.PRINTABLE:
            self.assertEqual(hooks.doc_events[doctype]["before_print"], "pearnly_erp_portal.printing.context.before_print")

    def test_the_stored_copy_is_what_gets_printed(self):
        from pearnly_erp_portal.printing import context

        stored = types.SimpleNamespace(doctype=context.STOCK, name="STE-1", direction="in", has_permission=lambda ptype: True)
        with mock.patch.object(context.frappe, "db", types.SimpleNamespace(exists=lambda doctype, name: True)), \
                mock.patch.object(context.frappe, "get_doc", lambda doctype, name: stored), \
                mock.patch.object(context, "_stock", lambda doc, kind=None: {"printed": doc}):
            self.assertIs(context.pearnly_print_context(types.SimpleNamespace(doctype=context.STOCK, name="STE-1",
                                                                              warehouse="forged"))["printed"], stored)


class CustomersAndSuppliersStayInsideTheCompany(unittest.TestCase):
    """客户 / 供应商档只在属于本单公司或是共用档时读（主会话 10-26 §12-3）；别家公司的档当作没有。"""

    def party(self, row, company="CO-1"):
        import frappe

        from pearnly_erp_portal.printing import context

        with mock.patch.object(context.frappe, "db",
                               types.SimpleNamespace(get_value=lambda doctype, name, fields, as_dict=False: frappe._dict(row))):
            return context._party("ERP Customer", "CUS-1", company, ["tax_id"])

    def test_another_companys_master_is_not_read(self):
        self.assertEqual(self.party({"tax_id": "0105", "express_company": "CO-2"}), {})
        self.assertEqual(self.party({"tax_id": "0105", "express_company": "CO-1"}).tax_id, "0105")
        self.assertEqual(self.party({"tax_id": "0105", "express_company": None}).tax_id, "0105")  # 共用档

    def test_a_return_receipt_prints_the_original_number_only_from_the_same_readable_terminal(self):
        import frappe

        from pearnly_erp_portal.printing import context

        original = types.SimpleNamespace(terminal="T-2", receipt_no="SI-OTHER", has_permission=lambda ptype: True)
        refund = frappe._dict(doctype=context.SALE, name="SALE-2", terminal="T-1", sale_type="refund",
                              return_against="SALE-1", lines=[], payments=[], serials=[], status="completed",
                              receipt_no="SI-2", sold_at="2026-10-26 10:00:00", note="", cashier="")
        with mock.patch.object(context.frappe, "db", types.SimpleNamespace(
                exists=lambda doctype, name: True,
                get_value=lambda *args, **kwargs: frappe._dict(terminal_name="T", company="CO-1"))), \
                mock.patch.object(context.frappe, "get_doc", lambda doctype, name: original), \
                mock.patch.object(context, "header", lambda company: {}), \
                mock.patch.object(context, "fonts_css", lambda: ""), \
                mock.patch.object(context, "_products", lambda names: {}):
            self.assertEqual(context._sale(refund)["original"], "")  # 别的收银台的原单不印号

class IssuedLinesPrintTheirPostedCost(unittest.TestCase):
    """出库类的成本印库存流水里过账时的数，取不到就留空，不印 0.00（12-22）。"""

    def costs(self, direction, lines, moves, status="submitted", visible=True):
        import frappe

        from pearnly_erp_portal.access import guard
        from pearnly_erp_portal.inventory import documents
        from pearnly_erp_portal.printing import context

        asked = []
        doc = frappe._dict(name="STE-1", direction=direction, status=status, warehouse="WH1", lines=[
            frappe._dict({"idx": i, "unit_cost": 0.0, "unit_cost_manual": 0, "warehouse": None, **line}) for i, line in enumerate(lines, start=1)])
        with mock.patch.object(documents.frappe, "get_all", lambda doctype, filters=None, **kwargs: asked.append(filters) or [
                frappe._dict({"warehouse": "WH1", "factor": 1.0, "cost_known": 1, **move}) for move in moves]), \
                mock.patch.object(guard, "cost_visible", lambda *args: visible):
            return context._costs(doc), asked

    def test_an_issue_prints_the_ledger_cost_in_the_line_unit(self):
        from decimal import Decimal

        costs, asked = self.costs("out", [{"product": "P1", "qty": 2.0}, {"product": "P2", "qty": 1.0}, {"product": "P3", "qty": 1.0}], [
            {"product": "P2", "qty": 1.0, "factor": 12.0, "unit_cost": 1.5, "value_delta": 18.0},  # 按箱出，流水单价是每个库存单位的
            {"product": "P1", "qty": 2.0, "unit_cost": 117.5, "value_delta": 235.0},
            {"product": "P3", "qty": 1.0, "cost_known": 0, "unit_cost": 0.0, "value_delta": 0.0}])  # 成本未确立
        self.assertEqual(costs, {1: (Decimal("117.5"), Decimal("-235")), 2: (Decimal("18"), Decimal("-18"))})
        self.assertTrue(all(isinstance(value, Decimal) for pair in costs.values() for value in pair))
        self.assertEqual(asked, [{"ref_type": "stock_entry", "ref_id": "STE-1"}])  # 作废冲回的流水是 ref_type=void，不算

    def test_an_adjustment_takes_increases_from_the_line_and_decreases_from_the_ledger(self):
        from decimal import Decimal

        costs, _asked = self.costs("adjust", [{"product": "P1", "qty": 3.0, "unit_cost": 20.0}, {"product": "P1", "qty": -2.0},
                                              {"product": "P2", "qty": 1.0}, {"product": "P2", "qty": 1.0, "unit_cost_manual": 1}],
                                   [{"product": "P1", "qty": 3.0, "unit_cost": 20.0, "value_delta": 60.0},
                                    {"product": "P1", "qty": -2.0, "unit_cost": 25.0, "value_delta": 50.0}])
        self.assertEqual(costs, {1: (Decimal("20"), Decimal("60")), 2: (Decimal("25"), Decimal("-50")),
                                 4: (Decimal("0"), Decimal("0"))})  # 没填成本的行留空；人填的 0 照印

    def test_drafts_and_people_without_cost_access_get_blanks(self):
        line, move = {"product": "P1", "qty": 1.0}, {"product": "P1", "qty": 1.0, "unit_cost": 5.0, "value_delta": 5.0}
        self.assertEqual(self.costs("out", [line], [move], status="draft"), ({}, []))
        self.assertEqual(self.costs("out", [line], [move], visible=False), ({}, []))
        self.assertEqual(self.costs("in", [line], []), ({}, []))  # 入库没填单价


class ConversationPdfKeepsTheLayout(unittest.TestCase):
    """CC 打印出的 PDF 要套上原生打印页那层 `print-format`：版面样式都写在它下面（12-22：少了它，出来的单没有版式）。"""

    def test_the_html_is_wrapped_like_the_native_print_page(self):
        from pearnly_erp_portal.printing import pdf

        sent = []
        # 两个框架模块整个换掉：真的 `frappe.utils.pdf` 一导入就要写站点日志目录，离线检查里没有
        native = {"frappe.utils.pdf": types.SimpleNamespace(get_pdf=lambda html: sent.append(html) or b"%PDF"),
                  "frappe.www.printview": types.SimpleNamespace(
                      get_html_and_style=lambda *args: {"html": "<p>x</p>", "style": "s{}"})}
        with mock.patch.dict("sys.modules", native):
            self.assertEqual(pdf.format_pdf("ERP Stock Entry", "STE-1", "Pearnly Stock Transfer"), b"%PDF")
        self.assertIn('<div class="print-format"><p>x</p></div>', sent[0])
        self.assertIn("s{}", sent[0])


class CompanyLogoIsOwnedByTheCompany(unittest.TestCase):
    def logo(self, rows, user="u@example.com"):
        from pearnly_erp_portal.masters import company

        attached = []
        doc = types.SimpleNamespace(name="CO-1")
        files = [frappe_dict(row) for row in rows]
        with mock.patch.object(company.frappe, "get_all", lambda doctype, **kwargs: files), \
                mock.patch.object(company.frappe, "db", types.SimpleNamespace(set_value=lambda doctype, name, values: attached.append((name, values)))), \
                mock.patch.object(company.frappe, "session", types.SimpleNamespace(user=user)), \
                mock.patch.object(company, "_", lambda text: text), \
                mock.patch.object(company.frappe, "throw", side_effect=lambda message, *a: (_ for _ in ()).throw(Refused(message))):
            company._attach_logo(doc, "/private/files/logo.png")
        return attached

    def test_only_an_own_fresh_image_or_this_companys_logo_is_accepted(self):
        mine = {"name": "F1", "owner": "u@example.com", "file_name": "logo.png", "is_folder": 0,
                "attached_to_doctype": None, "attached_to_name": None}
        self.assertEqual(self.logo([mine]), [("F1", {"attached_to_doctype": "ERP Company", "attached_to_name": "CO-1",
                                                      "attached_to_field": "logo"})])
        self.assertEqual(self.logo([{**mine, "owner": "x@example.com", "attached_to_doctype": "ERP Company",
                                     "attached_to_name": "CO-1"}]), [])  # 已经挂在这家公司上：照用，不再改挂
        for bad in ({**mine, "owner": "x@example.com"},  # 别人传的
                    {**mine, "attached_to_doctype": "Purchase Document", "attached_to_name": "PUR-9"},  # 挂在别的单据上
                    {**mine, "attached_to_doctype": "ERP Company", "attached_to_name": "CO-2"},  # 别家公司的 Logo
                    {**mine, "file_name": "secret.pdf"}):  # 不是图片
            with self.assertRaises(Refused):
                self.logo([bad])
        with self.assertRaises(Refused):
            self.logo([])

    def test_printing_reads_only_the_file_attached_to_this_company(self):
        from pearnly_erp_portal.printing import context

        asked = []
        with mock.patch.object(context.frappe, "db", types.SimpleNamespace(get_value=lambda doctype, filters, field: asked.append(filters))),\
                mock.patch.object(context.frappe, "get_app_path", lambda *parts: __file__):
            context.logo({"logo": "/private/files/acc-secret.png"}, "CO-1")
        self.assertEqual(asked, [{"file_url": "/private/files/acc-secret.png", "attached_to_doctype": "ERP Company",
                                  "attached_to_name": "CO-1"}])


def frappe_dict(row):
    import frappe

    return frappe._dict(row)


if __name__ == "__main__":
    unittest.main()
