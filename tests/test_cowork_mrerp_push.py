"""MR.ERP 发票推送：分流 + 核对菜单 + 导入 5 步 + 逐行回执 + 回读 + 结果落定。假 MR.ERP 站点，不连真实系统、不碰数据库。

对照旧线上 `ec2e5c957e6b`：`mrerp_http/routing.py`（方向 / 付款 / 货费分流、匹配闸）、`mrerp_http/adapter.py`
（formupload → uploadexcel → formrdpc → importpc → report；"1" 全成功、纯数字读 report 逐行判、
非数字体整批失败）、`mrerp_http/autocreate.py`（缺客户 / 供应商 / 商品先自建）、
`confirmed_push_reservation` 的结果判定（导入确认发出后异常 = 结果不明）。

有意变化（2026-09-28，修 MR.ERP 假成功）：菜单按导入页选项 + 账套所选（不写死 118 / 125 / 67 / 453）；
受理后在所选菜单列表里回读到才算成功，「已存在」也要回读到；受理了却查不到 = 结果不明。
"""
import contextlib
import io
import pathlib
import re
import socket
import sys
import unittest
from urllib.parse import urlsplit
from datetime import date
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import connection_doubles  # noqa: E402

try:
    import requests
    from openpyxl import Workbook, load_workbook
    from pearnly_core.cc_desktop.wire import ack_rules
    from pearnly_core.mrerp import new_units
    from pearnly_core.mrerp.push.user_data import is_user_data_error
    from pearnly_core.mrerp import account as mrerp_account
    from pearnly_core.mrerp.push import known_parties, routing, transport
    from pearnly_core.mrerp.push.models import MRERPBusinessError
    from pearnly_cowork.push.mrerp import runner
except ImportError as exc:  # 需要 Frappe 环境（bench 的 Python）
    raise unittest.SkipTest(f"needs the Frappe bench environment: {exc}")

known_parties.export_lock = lambda *_args: contextlib.nullcontext(True)  # 这里没有 Redis；锁在 test_mrerp_known_parties
BASE = "https://www.mrerp4sme.com"
PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
LOGIN_PAGE = '<form><input name="txtusers"><input name="txtpasswords"></form>'
TODAY = date(2026, 9, 26)
OWN = "0105559000001"
SUPPLIER = "0105561012345"
CUSTOMER = "0105562055501"
PREVIEW = ('<form id="frmimport1"><input type="hidden" name="idus1" value="15">'
           '<input type="checkbox" name="cbimport[1]" value="1" checked></form>')


def response(url, text="", status=200, content=None):
    r = requests.Response()
    r.url, r.status_code = url, status
    r._content = content if content is not None else text.encode()
    r.encoding = "utf-8"
    return r


def report(rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "Worksheet"
    sheet.append(["เลขที่", "วันที่", "หมายเหตุ"])
    for invoice_no, note in rows:
        sheet.append([invoice_no, "2026-09-12", note])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def exported_parties(rows, taxes, *, customer):
    """「导出客户 / 供应商」的表（`master_export.parties` 按列号取）：``rows`` 是列表接口的行，``taxes`` = {编码: (税号, 分店)}。"""
    book, width = Workbook(), 25 if customer else 22
    book.active.append(["head"] * width)
    for _ident, code, name, *_rest in rows:
        book.active.append([code, "", "", name] + [""] * (width - 6) + list(taxes.get(code, ("", ""))))
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# 默认的导入页菜单（照 MR.ERP 测试账套的形态，号是合成的）：采购有一个已关联、一个未关联；销项各一个。
MENUS = {"impaptran": [("67", "ซื้อ-เดิม", False), ("68", "ซื้อ", True)],
         "impartran": [("119", "ขายเชื่อ", True)], "imparse": [("126", "ใบขายเงินสด", True)]}
LISTING = {"impaptran": "aptran", "impartran": "artran", "imparse": "arse"}


# 这家公司的主档（接口按 MR.ERP 源码的键与列位；每张小主档只有一个值 = 不用问，科目表有多个 = 要选过）。
CHART = [[1, "1111-01", "เงินสด"], [2, "1112-01", "เงินฝากธนาคาร"], [3, "1130-01", "ลูกหนี้การค้า"],
         [4, "2120-01", "เจ้าหนี้การค้า"], [5, "5300-01", "ค่าใช้จ่ายเบ็ดเตล็ด"], [6, "4110-01", "รายได้"],
         [7, "1150-30", "สินค้าคงเหลือ"], [8, "5100-01", "ต้นทุนขาย"]]
SMALL = {"txtothcombrh": [[1, "00000", "สำนักงานใหญ่"]], "txtothdept_h": [[1, "D001", "บัญชี"]],
         "txtothsuborder_h": [[1, "00001", "ทั่วไป"]], "txtemp": [[1, "E01", "นาย", "สมชาย ใจดี"]],
         "txtstore[]": [[1, "0001", "คลังหลัก"]], "txtararea": [[1, "000001", "กรุงเทพ"]],
         "txtardelivery": [[1, "000001", "ส่งเอง"]], "txtothcombrhcus": [[1, "00000", "สำนักงานใหญ่"]]}
LISTS = {
    "fabillrev": {k: SMALL[k] for k in ("txtothcombrh", "txtothdept_h", "txtothsuborder_h", "txtemp")},
    "artran": {**SMALL, "txtarmas": [[9, "C0001", "บริษัท", "ลูกค้าเก่า", 9, "C0001", "ลูกค้าเก่า", 2, "สมหญิง ขายเก่ง",
                                      2, "เชียงใหม่", 2, "ไปรษณีย์", 1, "00000", "สำนักงานใหญ่"]]},
    "armas": {**SMALL, "txtrectype": [[1, "C-01", "ลูกหนี้การค้า"]], "txtacfile": CHART, "inpdupdata": []},
    "apmas": {"txtsuptype": [[1, "2-11", "เจ้าหนี้การค้า"]], "txtacfile": CHART,
              "txtothcombrhcus": SMALL["txtothcombrhcus"], "inpdupdata": [[1, "เงินสด", "เงินสด"]]},
    "stktraniss": {"txtstore[]": SMALL["txtstore[]"]},
    "stkmas": {"txtstkgrp": [[1, "01", "สินค้า"]], "txtunit_usell": [[1, "PCS", "ชิ้น"]], "txtacfile_rev": CHART},
}
REFERENCE = "".join(f'<input type="text" name="txtacfile[{i}]" id="txtacfile{i}" value="{code}" readonly>'
                    for i, code in ((2, "1111-01"), (4, "1150-30"), (15, "4110-01"), (17, "4110-01"), (18, "4110-01"),
                                    (21, "5100-01"), (22, "5100-01"), (23, "5100-01"), (24, "5100-01")))
PREFIXES = '<select name="selprefix" id="selprefix"><option value="1">นาย</option><option value="2">บริษัท</option></select>'
# 账套选过的科目（科目表有多个，不会自动定）
CHOSEN = {"ar_account": "1130-01", "ap_account": "2120-01", "bank_account": "1112-01", "expense_account": "5300-01"}


def form_page(options):
    if options is None:
        return '<input type="hidden" name="idus" value="15"><h3>กรุณาป้อนข้อมูล "ตั้งค่าระบบสินค้า"</h3>'
    items = "".join(f'<option value="{v}" data-chklac="{1 if ok else 2}">{label}</option>' for v, label, ok in options)
    return f'<input type="hidden" name="idus" value="15"><select name="selmenu" id="selmenu">{items}</select>'


class FakeMrErp:
    """按路径回页面；记录每次导入落在哪个模块 / 菜单；发票导入的确认结果与落库可配置。

    `lands`：importpc 受理后单据是否真的出现在该菜单列表里；`prefix`：菜单单号前缀；
    `listed`：{菜单: [已有单号]}；`unlinked_listing`：列表页提示未关联日记账的菜单；`menus`：导入页选项。
    """

    def __init__(self, password="fakepw", importpc="1", notes=None, upload_error="", importpc_raises=False,
                 menus=None, lands=True, prefix=None, listed=None, unlinked_listing=(), change_menus_after=None,
                 lists=None, records=None, head="00000", company_tax="", listed_amount="1,070.00", taxes=None, unreadable=()):
        self.password, self.importpc, self.notes = password, importpc, notes
        self.upload_error, self.importpc_raises = upload_error, importpc_raises
        self.menus = dict(MENUS, **(menus or {}))
        self.lands, self.prefix = lands, {"68": "PG", "119": "SI", "126": "SE", **(prefix or {})}
        self.listed = {k: list(v) for k, v in (listed or {}).items()}
        self.unlinked_listing, self.change_menus_after = set(unlinked_listing), change_menus_after
        self.accepted, self.calls, self.uploads = False, [], []
        self.pending, self.session_menu, self.form_opens = {}, None, 0
        self.lists = {k: v for k, v in {**LISTS, **(lists or {})}.items() if v is not None}
        self.files = []
        self.records, self.head = dict(records or {}), head  # {(模块, id): dupdata 回应}；总店分店
        self.company_tax, self.company_reads = company_tax, []  # 本公司分店档案登记的税号；读过哪几个分店 id
        self.listed_amount = listed_amount  # 列表里每张单的金额（写后核对比票面总额，`readback.amount_check`）

        self.taxes, self.unreadable = dict(taxes or {}), set(unreadable)  # 对方档的 {编码: (税号, 分店)}；导不出来的导出模块

    kick = False  # 同一账号在别处登录了：之后每一页都先回 checkuseruse 的被踢提示

    def __call__(self, session, method, url, **kwargs):
        path = url.replace(BASE, "").split("?")[0]
        query = url.split("?", 1)[1] if "?" in url else ""
        self.calls.append((method, path))
        if self.kick and not path.startswith("/login/login") and path not in ("/", "/login/checklogin.php"):
            return response(url, '<script>alert("\\"User\\" ดังกล่าวมีผู้ Login ซ้ำ จะทำการออกจากระบบโดยอัตโนมัติ");'
                                 'location = "../login/logoutkick.php";</script>')
        if path == "/login/checklogin.php":
            session.cookies.set("PHPSESSID", "abc")
            self.accepted = kwargs["data"]["txtpasswords"] == self.password
            return response(url)
        if path == "/login/mainmenu.php":
            return response(url, "<p>menu</p>") if self.accepted else response(BASE + "/login/login.php", LOGIN_PAGE)
        module = path.strip("/").split("/")[0]
        if path.endswith("/formupload.php"):
            if module in LISTING:
                self.form_opens += 1
                if self.change_menus_after and self.form_opens > self.change_menus_after[0]:
                    self.menus.update(self.change_menus_after[1])
                return response(url, form_page(self.menus.get(module)))
            return response(url, '<input type="hidden" name="idus" value="15">')
        if path.endswith("/component/uploadexcel.php"):
            self.uploads.append((module, kwargs["data"]["selmenu"]))
            self.files.append((module, kwargs["files"]["uploadfile"][1]))
            if module in LISTING:
                book = load_workbook(io.BytesIO(kwargs["files"]["uploadfile"][1]))
                sheet = book.worksheets[0]
                self.pending = {"menu": kwargs["data"]["selmenu"],
                                "invoices": [str(r[0].value) for r in sheet.iter_rows(min_row=2) if r[0].value]}
            return response(url, self.upload_error if module in LISTING else "")
        if path.endswith("/formrdpc.php"):
            return response(url, PREVIEW)
        if path.endswith("/component/importpc.php"):
            if module in ("imparmas", "impapmas", "impstkmas"):
                return response(url, "1")  # 主档自建：全部受理
            if self.importpc_raises:
                raise requests.ConnectionError("connection reset after import confirmation")
            if self.lands and self.importpc == "1":
                menu = self.pending["menu"]
                self.listed.setdefault(menu, []).extend(self.prefix.get(menu, "") + i for i in self.pending["invoices"])
            return response(url, self.importpc)
        if path.endswith("/component/expdata.php") and module in ("exparmas", "expapmas"):
            if module in self.unreadable:
                return response(url, '<script>alert("กรุณา Login เข้าสู่ระบบ")</script>')
            rows = (self.lists.get(module[3:]) or {}).get("inpdupdata") or []
            return response(url, content=exported_parties(rows, self.taxes, customer=module == "exparmas"))
        if path.endswith("/component/bshlistboxdata.php") and module in ("exparmas", "expapmas") and module not in self.lists:
            import json  # 导出页自己的编码清单（按编码排好，范围取它的首末）
            rows = (self.lists.get(module[3:]) or {}).get("inpdupdata") or []
            key = "txtarcodebegin" if module == "exparmas" else "txtapcodebegin"
            return response(url, json.dumps({key: [[i, code, code] for i, code in enumerate(sorted(str(r[1]) for r in rows), 1)]}))
        if path.endswith("/component/bshlistboxdata.php"):
            import json
            payload = self.lists.get(module)
            return response(url, json.dumps(payload) if payload is not None else
                            '<script>alert("กรุณา Login เข้าสู่ระบบ")</script>No database selected')
        if path == "/acreffile/acreffileform.php":
            return response(url, REFERENCE)
        if path == "/armas/allform.php":
            return response(url, PREFIXES)
        if path == "/artran/allform.php":
            return response(url, f'<input type="text" name="txtothcombrh" id="txtothcombrh" value="{self.head}" readonly>')
        if path == "/combrh/allform.php":
            self.company_reads.append(query)
            return response(url, '<label>เลขประจำตัวผู้เสียภาษี</label><input type="text" name="txttaxid" '
                                 f'id="txttaxid" size="25" maxlength="40" value="{self.company_tax}">')
        if path.endswith("/component/dupdata.php"):
            import json
            return response(url, json.dumps(self.records.get((module, kwargs["data"]["hiddupdata"]), [])))
        if path.endswith("/component/report.php"):
            return response(url, content=report(self.notes or []))
        if path.endswith("/allview.php"):
            self.session_menu = re.search(r"idmenu=(\d+)", query).group(1)
            if self.session_menu in self.unlinked_listing:
                return response(url, '<h3>กรุณากำหนดการเชื่อมโยง "สมุดรายวัน"</h3>')
            return response(url, '<div id="showdata"></div>')
        if path.endswith("/component/showdata.php"):
            want = kwargs["data"]["searchdataval"]
            rows = [d for d in self.listed.get(self.session_menu, []) if want in d]
            if not rows:
                return response(url, '<p id="nodata">No Data</p>')
            return response(url, "".join(f"<p><span>{d}</span><span>12/09/2569</span><span>ผู้ขาย</span>"
                                         f"<span>{self.listed_amount}</span><span><a></a></span></p>" for d in rows))
        return response(url, "<html></html>")


def flat(hid, direction, **fields):
    base = {"invoice_number": f"INV-{hid}", "date": "2026-09-12", "subtotal": "1000.00", "vat": "70.00",
            "total_amount": "1070.00", "direction": direction,
            "items": [{"name": "กระดาษ A4", "qty": "2", "unit_price": "500.00", "amount": "1000.00"}]}
    base.update(fields)
    return {"id": f"CWH-{hid:0>12}", "invoice_no": base["invoice_number"], "invoice_date": base["date"],
            "total_amount": base["total_amount"], "direction": direction, "fields": base}


def sales(hid="a1", **fields):
    return flat(hid, "sales", seller_name="บริษัท เรา จำกัด", seller_tax=OWN, buyer_name="บริษัท ลูกค้า จำกัด",
                buyer_tax=CUSTOMER, **fields)


def purchase(hid="b1", **fields):
    return flat(hid, "purchase", seller_name="บริษัท ผู้ขาย จำกัด", seller_tax=SUPPLIER, buyer_name="บริษัท เรา จำกัด",
                buyer_tax=OWN, **fields)


def push(site, histories, mappings=None):
    def send(session, method, url, **kwargs):
        r = site(session, method, url, **kwargs)
        for hook in session.hooks["response"]:
            hook(r)
        return r

    with patch.object(requests.Session, "request", autospec=True, side_effect=send), \
            patch.object(socket, "getaddrinfo", return_value=PUBLIC), \
            patch.object(mrerp_account, "account_lock", lambda *a, **k: contextlib.nullcontext(True)):
        importer = transport.MrErpImport(system_url=BASE, username="fakeuser", password="fakepw",
                                         comidyear="15", seldb="1")
        with importer:
            return importer, importer.upload_routed_batch(
                histories, {"_own_tax_id": OWN, "_mrerp_defaults": dict(CHOSEN), **(mappings or {})}, today=TODAY)


def execute(site, histories, on_sent=None):
    def send(session, method, url, **kwargs):
        r = site(session, method, url, **kwargs)
        for hook in session.hooks["response"]:
            hook(r)
        return r

    with patch.object(requests.Session, "request", autospec=True, side_effect=send), \
            patch.object(socket, "getaddrinfo", return_value=PUBLIC), \
            patch.object(mrerp_account, "account_lock", lambda *a, **k: contextlib.nullcontext(True)):
        return runner.execute({"histories": histories, "mappings": {"_own_tax_id": OWN, "_mrerp_defaults": dict(CHOSEN)}},
                              {"account_set": "15:1"}, {"username": "fakeuser", "password": site.password_used},
                              BASE, TODAY, on_sent=on_sent)


class Routing(unittest.TestCase):
    """推什么按票面：用户选的方向与付款、复核改过的货 / 费。"""

    def test_sales_payment_follows_the_user_choice_then_the_invoice(self):
        self.assertEqual(routing.choose_doc_type(sales(posting_payment_manual="cash"), {},
                                                 own_tax_id=OWN, today=TODAY), "sales_cash")
        self.assertEqual(routing.choose_doc_type(sales(posting_payment_manual="credit", payment_method="cash"), {},
                                                 own_tax_id=OWN, today=TODAY), "sales_credit")

    def test_purchase_goods_or_expense_follows_the_review_choice(self):
        self.assertEqual(routing.choose_doc_type(purchase(posting_item_type_manual="goods"), {},
                                                 own_tax_id=OWN, today=TODAY), "purchase")
        self.assertEqual(routing.choose_doc_type(purchase(posting_item_type_manual="expense"), {},
                                                 own_tax_id=OWN, today=TODAY), "purchase_expense")

    def test_only_an_undecidable_direction_stops(self):
        # 方向闸（原「匹配闸」，用户 2026-11-04 改名、只管方向）：没写方向、两边税号都不是这家 → 判不出进项还是销项，停下
        other = flat("c1", None, seller_tax=SUPPLIER, buyer_tax=CUSTOMER)
        self.assertTrue(routing.direction_unsettled(other, other, own_tax_id=OWN, expected_direction="sales"))
        self.assertFalse(routing.direction_unsettled(sales(), sales(), own_tax_id=OWN, expected_direction="sales"))
        # 别家的票写明了方向：照常放行（Express、MR.ERP 都不按本方税号拦）
        declared = flat("c2", "purchase", seller_tax=SUPPLIER, buyer_tax=CUSTOMER)
        self.assertFalse(routing.direction_unsettled(declared, declared, own_tax_id=OWN, expected_direction="purchase"))


class Customer(unittest.TestCase):
    """销项客户（用户 2026-09-26「按票面买方」）：关联客户映射 > 票面买方税号 > 现金客户。"""

    def test_customer_comes_from_the_invoice_buyer_without_a_linked_client(self):
        from pearnly_core.mrerp.push.xlsx.lookups import MRERP_CASH_CUSTOMER, resolve_customer_code

        self.assertEqual(resolve_customer_code(sales(), {}), CUSTOMER)
        walk_in = flat("w1", "sales", seller_tax=OWN)
        self.assertEqual(resolve_customer_code(walk_in, {}), MRERP_CASH_CUSTOMER)
        linked = dict(sales(), client_id="CWC-9")
        mapping = {"clients": [{"erp_type": "mrerp", "client_id": "CWC-9", "erp_code": "C0009"}]}
        self.assertEqual(resolve_customer_code(linked, mapping), "C0009")

    def test_invoice_buyer_is_created_in_mrerp_with_its_tax_id_as_code(self):
        from pearnly_core.mrerp.push import autocreate

        created = []

        class Adapter:
            def create_customers(self, records, mappings):
                created.extend(records)
                return {r["code"]: True for r in records}

        autocreate.provision_customers(Adapter(), [sales(buyer_addr="99 ถนนสุขุมวิท")], {})
        self.assertEqual([(r["code"], r["name"], r["tax_id"], r["address"]) for r in created],
                         [(CUSTOMER, "บริษัท ลูกค้า จำกัด", CUSTOMER, "99 ถนนสุขุมวิท")])


class Import(unittest.TestCase):
    def test_sales_credit_creates_missing_customer_and_product_then_imports(self):
        site = FakeMrErp()
        importer, result = push(site, [sales(posting_payment_manual="credit", client_id="7")])
        invoice_no = routing._gen.derive_mrerp_invoice_no(sales())
        self.assertEqual([s.mrerp_bill_no for s in result.success], ["SI" + invoice_no])  # 回读到的实际单号
        self.assertFalse(result.failed)
        self.assertTrue(importer.import_sent)
        # 客户（imparmas）、商品（impstkmas）先自建，再进销项赊账（impartran / 这家公司唯一已关联的 119）
        self.assertEqual(site.uploads, [("imparmas", ""), ("impstkmas", ""), ("impartran", "119")])

    def test_sales_cash_goes_to_the_cash_module(self):
        site = FakeMrErp()
        _, result = push(site, [sales(posting_payment_manual="cash")],
                         {"products": [{"item_name": "กระดาษ A4", "erp_code": "P-A4"}]})
        self.assertEqual(len(result.success), 1)
        self.assertEqual(site.uploads[-1], ("imparse", "126"))
        self.assertEqual((result.success[0].doc_type, result.success[0].menu), ("sales_cash", "ใบขายเงินสด"))

    def test_purchase_goods_and_expense_use_their_own_chosen_menus(self):
        menus = {"impaptran": [("67", "ซื้อ-เดิม", False), ("68", "ซื้อ", True), ("454", "ซื้อ-ค่าใช้จ่าย", True)]}
        chosen = {"_mrerp_menus": {"purchase": "68", "purchase_expense": "454"}}
        for kind, menu in (("goods", "68"), ("expense", "454")):
            with self.subTest(kind=kind):
                site = FakeMrErp(menus=menus, prefix={"454": "PN"})
                _, result = push(site, [purchase(posting_item_type_manual=kind)], chosen)
                self.assertEqual(len(result.success), 1)
                self.assertEqual(site.uploads[0], ("impapmas", ""))  # 缺供应商先建
                self.assertEqual(site.uploads[-1], ("impaptran", menu))

    def test_single_linked_menu_is_used_without_a_choice(self):
        site = FakeMrErp()  # 采购只有 68 已关联（67 未关联，不能用）
        _, result = push(site, [purchase(posting_item_type_manual="expense")])
        self.assertEqual(len(result.success), 1)
        self.assertEqual(site.uploads[-1], ("impaptran", "68"))

    def test_numeric_reply_reads_the_report_row_by_row(self):
        invoice_no = routing._gen.derive_mrerp_invoice_no(purchase())
        site = FakeMrErp(importpc="2", notes=[(invoice_no, "ไม่พบรหัสสินค้า")])
        _, result = push(site, [purchase()])
        self.assertFalse(result.success)
        self.assertEqual(result.failed[0].reasons, ["ไม่พบรหัสสินค้า"])

    def test_non_numeric_reply_fails_the_whole_batch_honestly(self):
        _, result = push(FakeMrErp(importpc="<script>alert('Error : ')</script>"), [purchase()])
        self.assertFalse(result.success)
        self.assertEqual(result.failed[0].reasons[0], "ERR_MRERP_IMPORT_ERROR")

    def test_upload_rejection_happens_before_the_import_is_sent(self):
        with self.assertRaises(MRERPBusinessError):
            push(FakeMrErp(upload_error="รูปแบบไฟล์ไม่ถูกต้อง"), [purchase()])

    def test_bookkeeping_for_a_client_goes_by_the_companys_own_tax_id(self):
        # T2（2026-10-19）：事务所的工作空间税号不是票上的买卖方；按这家公司在 MR.ERP 登记的税号（总店分店档案）判出进项，
        # 方向闸也认它。以前判不出 → 默认赊销模块 → 方向闸停下（ERR_DIRECTION_UNKNOWN，原 ERR_ACCOUNT_SET_MISMATCH）。
        firm, client = "0107536000188", "0105551234567"  # 事务所工作空间 / 客户公司（校验位都对）
        bill = flat("t2", None, seller_name="บริษัท ผู้ขาย จำกัด", seller_tax=SUPPLIER, buyer_name="บริษัท ลูกค้า จำกัด",
                    buyer_tax=client)
        site = FakeMrErp(company_tax="0-1055-51234-56-7")
        _, result = push(site, [bill], {"_own_tax_id": firm})
        self.assertEqual(site.company_reads, ["id=1&status=vie"])  # 总店 00000 是分店列表里 id 1 那一行
        self.assertEqual((len(result.success), result.failed), (1, []))
        self.assertEqual([module for module, _ in site.uploads if module.startswith("imp")][-1:], ["impaptran"])
        # 这家公司没登记税号：照旧只按工作空间税号，方向判不出，停下问一次
        site = FakeMrErp()
        _, result = push(site, [bill], {"_own_tax_id": firm})
        self.assertEqual(result.failed[0].reasons, [routing.DIRECTION_UNKNOWN_CODE])

    def test_the_company_tax_id_is_not_read_when_every_document_declares_its_direction(self):
        site = FakeMrErp(company_tax="0-1055-51234-56-7")
        push(site, [purchase()])
        self.assertEqual(site.company_reads, [])

    def test_an_undecidable_direction_never_reaches_the_import(self):
        # 票面声明的方向优先于税号锚点（旧版同）：这道闸只在方向没声明、又判不出时起作用。
        site = FakeMrErp()
        other = flat("c1", None, seller_tax=SUPPLIER, buyer_tax=CUSTOMER)
        _, result = push(site, [other])
        self.assertEqual(result.failed[0].reasons, [routing.DIRECTION_UNKNOWN_CODE])
        self.assertFalse([u for u in site.uploads if u[0] in ("impartran", "imparse", "impaptran")])

    def test_another_companys_invoice_with_a_declared_direction_is_imported(self):
        # 用户 2026-11-04（Express 不拦、MR.ERP 不拦，我们就不拦）：买方是别家的进项票写明了方向，照常写进这家公司的账套
        site = FakeMrErp()
        other = flat("c2", "purchase", seller_name="บริษัท ผู้ขาย จำกัด", seller_tax=SUPPLIER,
                     buyer_name="บริษัท อื่น จำกัด", buyer_tax=CUSTOMER)
        _, result = push(site, [other])
        self.assertEqual((len(result.success), result.failed), (1, []))
        self.assertEqual([module for module, _ in site.uploads if module.startswith("imp")][-1:], ["impaptran"])


def sheet_rows(blob, index=0):
    book = load_workbook(io.BytesIO(blob))
    return [[c.value for c in row] for row in book.worksheets[index].iter_rows(min_row=2)]


TEST2019 = ("BOI1", "กร ทดสอบ", "สุพรรณ", "TRUCK1", "1130-03", "2110-01", "5230-01", "04-SER", "03-FIG", "ผน",
            "CODE_NOAP", "1-11", "2-21")


class FakeRedis:
    """不淘汰的状态 Redis 的替身（`execution.state.store`）：会话缓存与被踢标记都存这里，键不带站点前缀。"""

    def __init__(self):
        self.data, self.ttl = {}, {}

    def get(self, name):
        return self.data.get(name)

    def set(self, name, value, ex=None):
        self.data[name], self.ttl[name] = value, ex

    def delete(self, name):
        self.data.pop(name, None)


class _StateRedis(unittest.TestCase):
    def setUp(self):
        from pearnly_core.mrerp import kick_mark as account_kick
        from pearnly_core.mrerp import session_cache

        self.redis = FakeRedis()
        self.kick, self.sessions = account_kick, session_cache
        self.patches = [patch.object(account_kick, "_store", lambda: self.redis),
                        patch.object(session_cache, "_store", lambda: self.redis)]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()

    @staticmethod
    def logins(site):
        return [call for call in site.calls if call == ("POST", "/login/checklogin.php")]

    @staticmethod
    def account():
        from pearnly_core.mrerp.session import lock_key

        return lock_key(BASE, "fakeuser")

    def cached(self):
        return {k: v for k, v in self.redis.data.items() if k.startswith("pearnly:mrerp-session:")}


class SessionReuse(_StateRedis):
    """11-09 风险 7：直写复用已登录的会话，不每推一次就登录（每登录一次都会踢掉用户自己浏览器里同一账号）；过期只重登一次；
    被踢（MR.ERP 的「มีผู้ Login ซ้ำ」）不重登，记「账号在别处登录」，丢掉会话。"""

    def test_the_second_push_reuses_the_session_without_logging_in(self):
        site = FakeMrErp()
        site.password_used = "fakepw"
        self.assertEqual(execute(site, [sales("s1")])["status"], "success")
        self.assertEqual(len(self.logins(site)), 1)
        self.assertEqual(list(self.cached().values()), ["abc"])
        # 第二张换一天：假站点按日期顺序编号，同一天两张会编出同一个号
        self.assertEqual(execute(site, [sales("s2", date="2026-09-13")])["status"], "success")
        self.assertEqual(len(self.logins(site)), 1)  # 第二张没再登录

    def test_an_expired_session_logs_in_once_more(self):
        site = FakeMrErp()
        site.password_used = "fakepw"
        with patch.object(self.sessions, "get", lambda name: "old"):
            out = execute(site, [sales("s3")])
        self.assertEqual(out["status"], "success")
        self.assertEqual(len(self.logins(site)), 1)

    def test_a_kicked_session_stops_without_logging_in_and_is_dropped(self):
        site = FakeMrErp()
        site.password_used = "fakepw"
        execute(site, [sales("s4")])
        self.assertTrue(self.cached())
        site.kick = True  # 会计本人在浏览器里登录了同一账号
        before = len(self.logins(site))
        out = execute(site, [sales("s5")])
        self.assertEqual(out["status"], "failed")
        self.assertTrue(out["reason"].startswith("ERR_MRERP_ACCOUNT_IN_USE"), out["reason"])
        self.assertEqual(len(self.logins(site)), before)  # 不自动重登去抢
        self.assertEqual(self.cached(), {})

    def test_the_session_is_shared_by_both_products_but_only_with_the_same_password(self):
        """同一个 MR.ERP 账号在 Cowork 与 ERP 用同一个会话（各存一份会一边登录踢掉另一边）：键不带站点；
        只填对用户名、密码不同的（别的租户）接不上。"""
        import frappe

        account = self.account()
        with patch.object(frappe.local, "site", "cowork.test", create=True):
            cowork = self.sessions.key(account, "fakeuser")
        with patch.object(frappe.local, "site", "erp.test", create=True):
            erp = self.sessions.key(account, "fakeuser")
        self.assertEqual(cowork, erp)
        self.assertNotEqual(cowork, self.sessions.key(account, "guess"))
        self.assertNotIn("fakeuser", cowork)  # 账号、密码原文不进键名
        self.assertLessEqual(self.sessions.TTL_SECONDS, 24 * 60)


class KickedMark(_StateRedis):
    """11-09 风险 7，主会话定 A：被踢后按账号记标记（服务端、两产品共用、带时间与记录）；有标记时所有自动推送在导入入口快速失败、
    不碰网络，原因 ``ERR_MRERP_ACCOUNT_IN_USE`` 进待处理；只有人点的推送入口清了标记，这次才重新登录。"""

    def kicked_once(self, site):
        site.password_used = "fakepw"
        execute(site, [sales("k1")])
        site.kick = True
        return execute(site, [sales("k2", date="2026-09-13")])

    def test_a_kick_marks_the_account_with_time_site_and_a_record(self):
        import frappe

        site = FakeMrErp()
        with patch.object(frappe.local, "site", "cowork.test", create=True):
            self.kicked_once(site)
        mark = self.kick.state(self.account())
        self.assertTrue(mark and mark["at"])
        self.assertEqual(mark["site"], "cowork.test")
        self.assertEqual([item["event"] for item in mark["history"]], ["kicked"])
        name = next(k for k in self.redis.data if k.startswith("pearnly:mrerp-kicked:"))
        self.assertNotIn("fakeuser", name)
        self.assertTrue(self.redis.ttl[name])  # 状态 Redis 的键都带过期时间

    def test_a_marked_account_fails_fast_without_touching_the_network(self):
        self.kick.mark(self.account())
        site = FakeMrErp()
        site.password_used = "fakepw"
        locks = []

        def no_dns(*args, **kwargs):
            raise AssertionError("resolved the MR.ERP host while the account is marked")

        with patch.object(mrerp_account, "account_lock", lambda *a, **k: locks.append(a) or contextlib.nullcontext(True)), \
                patch.object(requests.Session, "request", autospec=True,
                             side_effect=AssertionError("sent a request while the account is marked")), \
                patch.object(socket, "getaddrinfo", side_effect=no_dns):
            out = runner.execute({"histories": [sales("k3")], "mappings": {"_own_tax_id": OWN}},
                                 {"account_set": "15:1"}, {"username": "fakeuser", "password": "fakepw"}, BASE, TODAY)
        self.assertEqual(out["status"], "failed")  # 没发出导入：确定没写入，进待处理（不是结果不明）
        self.assertTrue(out["reason"].startswith("ERR_MRERP_ACCOUNT_IN_USE"), out["reason"])
        self.assertEqual((site.calls, locks), ([], []))

    def test_clearing_the_mark_lets_the_next_push_log_in_and_keeps_the_record(self):
        site = FakeMrErp()
        self.kicked_once(site)
        site.kick = False  # 会计退出了浏览器里的 MR.ERP
        self.assertTrue(self.kick.clear(self.account()))
        self.assertIsNone(self.kick.state(self.account()))
        before = len(self.logins(site))
        self.assertEqual(execute(site, [sales("k4", date="2026-09-14")])["status"], "success")
        self.assertEqual(len(self.logins(site)), before + 1)
        name = next(k for k in self.redis.data if k.startswith("pearnly:mrerp-kicked:"))
        import json as _json

        self.assertEqual([item["event"] for item in _json.loads(self.redis.data[name])["history"]], ["kicked", "cleared"])
        self.assertFalse(self.kick.clear(self.account()))  # 没标记时清是空操作

    def test_the_mark_is_one_per_account_for_both_products(self):
        import frappe

        with patch.object(frappe.local, "site", "erp.test", create=True):
            self.kick.mark(self.account())
        with patch.object(frappe.local, "site", "cowork.test", create=True):
            self.assertTrue(self.kick.state(self.account()))
        from pearnly_core.mrerp.session import lock_key

        self.assertIsNone(self.kick.state(lock_key(BASE, "someone_else")))


class ManualEntries(unittest.TestCase):
    """人点的推送入口（Cowork 网页推送 / 待处理再推、CC 推送工具）先清标记再推；自动推送（定时巡检、自动推档位、文件夹定时、
    同批后续）不清。"""

    def test_the_web_push_and_the_cc_tool_say_manual_and_automatic_paths_do_not(self):
        """网页推送 / 待处理再推（`api.submit`）与 CC 推送工具（直写）带 ``manual``；定时巡检、自动推档位、文件夹定时不带。"""
        import inspect

        from pearnly_cowork.folder_intake import push as folder_push
        from pearnly_cowork.push.application import api
        from pearnly_cowork.push.automation import sweep

        self.assertIn("manual=True", inspect.getsource(api.submit))
        # 扫描 12-15 起不推（只判、只提议），仍核它判定一张的入口不带 manual
        for automatic in (sweep.one, folder_push, runner.run, runner.dispatch_next, runner.sweep):
            self.assertNotIn("manual", inspect.getsource(automatic), automatic)

    def test_a_manual_mrerp_submit_clears_the_mark_before_the_job_is_queued(self):
        from pearnly_cowork.history import storage
        from pearnly_cowork.push.application import service

        order = []
        doc = type("Doc", (), {"workspace": "W1", "client": "C1"})()
        import types

        # submit 先看这张票是否在 CC 引导卡上拒绝过（12-14）：替身回「没拒绝」
        with patch.object(service.frappe, "db", types.SimpleNamespace(get_value=lambda *a, **k: 0), create=True), \
                patch.object(service, "prepare", lambda *a, **k: {"status": "prepared", "name": "R1", "revision": 1}), \
                patch.object(service.connections, "adapter_of", lambda name: "mrerp"), \
                patch.object(storage, "read", lambda name: doc), \
                patch.object(runner, "release_kick", lambda *a: order.append(("release", a))), \
                patch.object(service, "confirm_server", lambda *a: order.append(("confirm", a[0])) or {"status": "pending"}):
            service.submit("H1", "M1", "k1", 1, 1, manual=True)
            service.submit("H2", "M1", "k2", 1, 1)  # 自动推送：不清
        self.assertEqual(order, [("release", ("M1", "W1", "C1")), ("confirm", "R1"), ("confirm", "R1")])

    def test_an_operator_batch_clears_once_at_start_and_not_per_document(self):
        """代录一批是一次「开始」：开始时按连接清一次；逐张交单（`tools._submit_one` 带 operator）不再清，同批后续被踢照样快速失败。"""
        import inspect

        from pearnly_cowork.assistant import operator_source, tools
        from pearnly_cowork.history import storage

        docs = {name: type("Doc", (), {"push_connection": conn, "workspace": "W1", "client": ""})()
                for name, conn in (("H1", "M1"), ("H2", "M1"), ("H3", "M2"))}
        cleared = []
        with patch.object(storage, "read", lambda name: docs[name]), \
                patch.object(runner, "release_kick", lambda *a: cleared.append(a)):
            operator_source._release_kick(["H1", "H2", "H3"])
        self.assertEqual(cleared, [("M1", "W1", ""), ("M2", "W1", "")])
        self.assertIn("manual=not operator", inspect.getsource(tools._submit_one))

    def test_release_kick_only_touches_mrerp_connections(self):
        """清标记照推送的规矩加锁读连接（替身照真接口：不加锁就抛；11-11 真站点实测原来传 lock=False 被吞成读不到）。"""
        from pearnly_cowork.connections import service as connections
        from pearnly_core.mrerp import kick_mark as account_kick

        cleared = []
        loaded = type("Loaded", (), {"endpoint": {"config": {"system_url": BASE}}})()
        with patch.object(connections, "adapter_of", lambda name: {"M": "mrerp", "E": "express"}[name]), \
                patch.object(connections, "read_for_push", connection_doubles.read_for_push_returning(loaded)), \
                patch.object(connections, "credentials_for_use", lambda value: {"username": "fakeuser"}), \
                patch.object(account_kick, "clear", lambda key: cleared.append(key) or True):
            self.assertFalse(runner.release_kick("E", "W1"))
            self.assertTrue(runner.release_kick("M", "W1"))
        from pearnly_core.mrerp.session import lock_key

        self.assertEqual(cleared, [lock_key(BASE, "fakeuser")])

    def test_the_strict_double_matches_the_real_read_for_push(self):
        """MR.ERP 测试用的连接读取替身（`tests/connection_doubles.py`）与真接口同一签名、同一条「不加锁就抛」，真接口改了这里先红。"""
        import inspect

        import frappe

        from pearnly_cowork.connections import service as connections

        double = connection_doubles.read_for_push_returning(object())
        self.assertEqual(str(inspect.signature(double)), str(inspect.signature(connections.read_for_push)))
        with self.assertRaises(frappe.ValidationError):
            double("C", "W", lock=False)
        with patch.object(connections, "_error", side_effect=frappe.ValidationError("lock_required")) as error:
            with self.assertRaises(frappe.ValidationError):
                connections.read_for_push("C", "W", lock=False)
        error.assert_called_once_with("connection.lock_required")


class ConclusionConflict(unittest.TestCase):
    """④ B6（11-28）：导入发出之后记回执撞冲突（1213 / 保存前比对）只整笔重来记回执那一段，不再导入；回执按 attempt_token / fence
    核对，重来的那次是第一次回执（被回滚的那次什么都没落）。不连库：数据库、领取、凭据、导入换替身。"""

    RECORD = dict(name="CWP-1", status="pending", result_unknown=0, target_json='{"adapter": "mrerp", "account_set": "12:1"}',
                  actor="staff@x", payload_json='{"histories": [], "mappings": {}}', workspace="WS", client="",
                  history="CWH-1", history_version=1, connection="CWEC-MR", account_key="12:1", branch="legacy",
                  binding_generation=0, connection_revision=1)

    def run_record(self, outcome, receipt, exhausted=False):
        import frappe

        row = frappe._dict(self.RECORD)
        db = MagicMock()
        db.get_value.side_effect = lambda doctype, name, fields, as_dict=False: (
            row if isinstance(fields, list) else row.payload_json)
        calls = {"execute": 0, "dispatch_next": []}

        def execute(*args, on_sent=None):
            calls["execute"] += 1
            return outcome

        claim = {"leased": True, "fence": 3, "attempt_token": "tok-3", "payload": {"histories": []}}
        loaded = type("Loaded", (), {"endpoint": {"config": {"system_url": BASE}}})()
        with patch.object(frappe, "db", db), patch.object(runner.ledger, "lease", lambda *a, **k: claim), \
                patch.object(runner.ledger, "trusted_adapter_context", lambda *a, **k: "adapter"), \
                patch.object(runner.ledger, "ack", receipt), patch.object(runner.ledger, "mark_unknown", receipt), \
                patch.object(runner.connections, "read_for_push", lambda *a, **k: loaded), \
                patch.object(runner.connections, "credentials_for_use", lambda value: {"username": "u", "password": "p"}), \
                patch.object(runner, "operator_holds", lambda key: False), patch.object(runner, "execute", execute), \
                patch.object(runner, "dispatch_next", calls["dispatch_next"].append), \
                patch.object(frappe, "set_user", MagicMock()), \
                patch("pearnly_core.transaction.conflicts.time.sleep"), \
                patch("pearnly_core.transaction.conflicts._error_message", return_value=None), \
                patch("pearnly_core.transaction.conflicts._drop_messages"), \
                patch("pearnly_core.transaction.conflicts.ATTEMPTS", 2 if exhausted else 4):
            runner.run("CWP-1")
        return calls, db

    def test_a_push_waits_while_mrerp_cannot_give_its_list(self):
        """A15 第 4 步：不领、不导入，照旧待发送（由每分钟的 `tick` 再排）。"""
        ok = {"status": "success", "docnum": "PG1", "reason": "", "meta": {}}
        with patch.object(runner.mrerp_recheck, "held", return_value=True):
            calls, db = self.run_record(ok, lambda *a, **k: self.fail("no receipt"))
        self.assertEqual((calls["execute"], calls["dispatch_next"]), (0, []))
        db.rollback.assert_called()
        db.commit.assert_not_called()
        with patch.object(runner.mrerp_recheck, "held", return_value=False):
            self.assertEqual(self.run_record(ok, lambda *a, **k: None)[0]["execute"], 1)

    def look_again(self, found, now=None, taken=False):
        """结果不明的自己去找一次（A15，12-28）→ (回执, 看完记的)。``now``：记结论那一刻记录的样子（人可能刚核过）。"""
        import frappe

        row = frappe._dict(self.RECORD, status="manual", result_unknown=1)
        db = MagicMock()
        db.get_value.side_effect = lambda doctype, name, fields, as_dict=False, for_update=False: frappe._dict(row, **(now or {})) if for_update else row
        db.exists.return_value = taken
        receipts, after = [], []
        loaded = type("Loaded", (), {"endpoint": {"config": {"system_url": BASE}}})()
        entry = {"sent": {"number": "IV-1"}, "fence": 3, "token": "tok-3"}
        with patch.object(frappe, "db", db), patch.object(frappe, "set_user", MagicMock()), \
                patch.object(runner.ledger, "trusted_adapter_context", lambda *a, **k: "adapter"), \
                patch.object(runner.ledger, "ack", lambda name, **kw: receipts.append((name, kw["success"], kw["express_docnum"], kw["fence"], kw["attempt_token"]))), \
                patch.object(runner.connections, "read_for_push", lambda *a, **k: loaded), \
                patch.object(runner.connections, "credentials_for_use", lambda value: {"username": "u", "password": "p"}), \
                patch.object(runner, "operator_holds", lambda key: False), patch.object(runner.mrerp_recheck, "due", return_value=entry), \
                patch.object(runner.mrerp_recheck, "look", return_value=found), \
                patch.object(runner.mrerp_recheck, "after", side_effect=lambda _mark, _entry, state: after.append(state)), \
                patch("pearnly_core.transaction.conflicts._error_message", return_value=None):
            runner.look_again("CWP-1")
        return receipts, after

    def test_an_unknown_push_found_in_mrerp_is_receipted_as_this_attempt_s_success(self):
        found = {"state": "found", "docnum": "PGIV-1", "verify": {"state": "ok"}}
        self.assertEqual(self.look_again(found), ([("CWP-1", True, "PGIV-1", 3, "tok-3")], ["found"]))
        self.assertEqual(self.look_again({"state": "absent"}), ([], ["absent"]))
        self.assertEqual(self.look_again(found, taken=True), ([], ["absent"]))                # 这个单号已是另一次推送的
        self.assertEqual(self.look_again(found, now={"result_unknown": 0}), ([], ["found"]))    # 看的时候人核过了：以人的为准

    def flaky(self, times):
        import frappe

        seen = []

        def receipt(name, **kwargs):
            seen.append((name, kwargs["fence"], kwargs["attempt_token"]))
            if len(seen) <= times:
                raise frappe.QueryDeadlockError("1213 Deadlock found when trying to get lock")
            return {"status": "success", "replayed": False}
        return receipt, seen

    def test_a_conflict_on_the_receipt_retries_only_the_receipt(self):
        for outcome in ({"status": "success", "docnum": "PG691128-000001", "meta": {}},
                        {"status": "unknown", "reason": "ERR_IMPORT_SENT_NO_RESULT"},
                        {"status": "failed", "reason": "ERR_NO_SUPPLIER"}):
            with self.subTest(status=outcome["status"]):
                receipt, seen = self.flaky(1)
                calls, db = self.run_record(outcome, receipt)
                self.assertEqual(calls["execute"], 1)  # 导入只发一次
                self.assertEqual(seen, [("CWP-1", 3, "tok-3")] * 2)  # 同一次尝试的 token / fence 回执两次：第一次被整笔回滚
                self.assertEqual(calls["dispatch_next"], ["CWEC-MR"])  # 写者锁放了，接着排同连接下一条
                self.assertGreaterEqual(db.rollback.call_count, 1)

    def test_a_failure_that_never_left_is_receipted_as_a_plain_failure_and_waits_for_the_tick(self):
        """12-26：没发出去的——连不上按普通失败交回执（账本计次再排）、等账号按等账套；都不马上接着排，由每分钟那一轮排。发出过的照旧结果不明。"""
        for outcome, stage in (({"status": "failed", "reason": "ERR_TECHNICAL: x", "again": "retry"}, "failed"),
                               ({"status": "failed", "reason": "ERR_SESSION_LOCK: x", "again": "wait"}, "waiting_lock"),
                               ({"status": "failed", "reason": "ERR_AUTH: x"}, "needs_review")):
            with self.subTest(stage=stage):
                seen = []
                calls, _db = self.run_record(outcome, lambda name, **kw: seen.append((kw["success"], kw["outcome"], kw["error"])))
                self.assertEqual(seen, [(False, stage, outcome["reason"])])
                self.assertEqual(calls["dispatch_next"], ["CWEC-MR"] if stage == "needs_review" else [])

    def test_retries_used_up_keep_the_lease_and_do_not_raise(self):
        receipt, seen = self.flaky(9)
        calls, _db = self.run_record({"status": "success", "docnum": "PG691128-000002", "meta": {}}, receipt, exhausted=True)
        self.assertEqual((calls["execute"], len(seen), calls["dispatch_next"]), (1, 2, []))


class Defaults(unittest.TestCase):
    """导入值按这家公司的主档与账套所选（用户 2026-10-08）：不写 TEST2019 的值；定不下来就停下请人选。"""

    def test_header_and_lines_use_the_company_masters_and_the_customer_record(self):
        site = FakeMrErp()
        mapping = {"clients": [{"erp_type": "mrerp", "client_id": "7", "erp_code": "C0001"}],
                   "products": [{"item_name": "กระดาษ A4", "erp_code": "P-A4"}]}
        _, result = push(site, [dict(sales(posting_payment_manual="credit"), client_id="7")], mapping)
        self.assertEqual(len(result.success), 1)
        blob = dict(site.files)["impartran"]
        head = sheet_rows(blob)[0]
        # 分店 / 部门 / 工作取主档唯一值；员工 / 区域 / 运输取客户档 C0001 的
        self.assertEqual(head[3:7], ["00000", "D001", "00001", "สมหญิง ขายเก่ง"])
        self.assertEqual(head[12:14], ["เชียงใหม่", "ไปรษณีย์"])
        self.assertEqual(sheet_rows(blob, 1)[0][2:5], ["D001", "00001", "0001"])

    def test_nothing_from_test2019_reaches_any_import_file(self):
        for histories in ([sales(posting_payment_manual="credit", client_id="7")],
                          [purchase(posting_item_type_manual="goods")], [purchase(posting_item_type_manual="expense")]):
            site = FakeMrErp(menus={"impaptran": [("68", "ซื้อ", True)]})
            _, result = push(site, histories)
            self.assertEqual(len(result.success), 1, result.failed)
            for module, blob in site.files:
                book = load_workbook(io.BytesIO(blob))
                values = {str(c.value) for ws in book.worksheets for row in ws.iter_rows() for c in row if c.value}
                with self.subTest(module=module):
                    self.assertFalse(values & set(TEST2019), values & set(TEST2019))

    def test_new_customer_and_supplier_get_the_companys_codes(self):
        site = FakeMrErp()
        push(site, [sales(posting_payment_manual="credit", client_id="7")])
        customer = sheet_rows(dict(site.files)["imparmas"])[0]
        self.assertEqual(customer[1:3], ["C-01", "บริษัท"])          # 类型、称谓（按名称前缀）
        self.assertEqual(customer[12], "1130-01")                     # 应收科目（账套所选）
        self.assertEqual(customer[15:18], ["E01", "000001", "000001"])  # 销售员 / 区域 / 运输代码
        self.assertEqual(customer[24], "00000")
        product = sheet_rows(dict(site.files)["impstkmas"])[0]
        self.assertEqual(product[1], "01")
        self.assertEqual(product[10:13], ["PCS", "PCS", "PCS"])
        self.assertEqual(product[20:28], ["4110-01", "4110-01", "4110-01", "5100-01", "5100-01", "5100-01",
                                          "1150-30", "5100-01"])  # 参考科目
        self.assertEqual(product[28], "เงินสด")
        site = FakeMrErp()
        push(site, [purchase(posting_item_type_manual="expense")])
        supplier = sheet_rows(dict(site.files)["impapmas"])[0]
        self.assertEqual((supplier[1], supplier[12]), ("2-11", "2120-01"))
        expense_item = sheet_rows(dict(site.files)["impstkmas"])[0]
        self.assertEqual(set(expense_item[20:28]), {"5300-01"})       # 费用物料 8 科目 = 所选费用科目

    def test_each_new_item_is_created_with_its_own_unit(self):
        """12-23：新的库存物料逐件带单位（推送前判好的在 mappings 里，没判到的认票面单位），不再整批用公司最常用的那个。"""
        lists = {"stkmas": {**LISTS["stkmas"], "txtunit_usell": [[1, "PCS", "ชิ้น"], [2, "BOX", "กล่อง"], [3, "KG", "กิโลกรัม"]]}}
        items = [{"name": name, "unit": unit, "qty": "1", "unit_price": "500.00", "amount": "500.00"}
                 for name, unit in (("Mug", "กล่อง"), ("Cup", ""))]
        chosen = {"_mrerp_new_units": {new_units.product_code("Cup"): "KG"}}
        for direction, make in (("purchase", purchase), ("sales", sales)):
            with self.subTest(direction=direction):
                site = FakeMrErp(lists=lists)
                importer, result = push(site, [make(items=items, posting_payment_manual="credit", posting_item_type_manual="goods")], chosen)
                self.assertEqual(len(result.success), 1, result.failed)
                self.assertEqual([(row[3], row[10], row[11], row[12], row[14]) for row in sheet_rows(dict(site.files)["impstkmas"])],
                                 [("Mug", "BOX", "BOX", "BOX", "BOX"), ("Cup", "KG", "KG", "KG", "KG")])
                known = new_units.known_items(importer.account_defaults.observed["items"])
                self.assertTrue(new_units.is_known("Mug", known) and new_units.is_known("Cup", known))   # 下一张票不再问

    def test_a_new_item_whose_unit_nobody_settled_stops_before_anything_is_imported(self):
        lists = {"stkmas": {**LISTS["stkmas"], "txtunit_usell": [[1, "PCS", "ชิ้น"], [2, "BOX", "กล่อง"]]}}
        site = FakeMrErp(lists=lists)
        importer, result = push(site, [purchase(posting_item_type_manual="goods")])
        self.assertEqual(result.failed[0].reasons, [new_units.STOP])
        self.assertFalse({"impstkmas", "impaptran"} & {module for module, _menu in site.uploads})
        self.assertEqual(ack_rules.error_code(result.failed[0].reasons[0]), ack_rules.UNIT_CHOICE)   # 两产品按它当「要人选」
        self.assertTrue(is_user_data_error(result.failed[0].reasons[0]))                              # 没导入过，不是结果不明
        self.assertEqual((importer.account_defaults.observed["items"], len(importer.account_defaults.observed["unit"])), ("", 2))

    def test_an_expense_purchase_asks_for_the_default_unit_only_when_it_stops_on_it(self):
        lists = {"stkmas": {**LISTS["stkmas"], "txtunit_usell": [[1, "PCS", "ชิ้น"], [2, "BOX", "กล่อง"]]}}
        importer, result = push(FakeMrErp(lists=lists), [purchase(posting_item_type_manual="expense")])
        self.assertEqual(result.failed[0].reasons, ["ERR_MRERP_DEFAULT_CHOICE_REQUIRED"])
        self.assertEqual(importer.account_defaults.observed["expense_unit"], "1")
        importer, result = push(FakeMrErp(lists=lists), [purchase(posting_item_type_manual="expense")],
                                {"_mrerp_defaults": {**CHOSEN, "unit": "BOX"}})
        self.assertEqual((len(result.success), importer.account_defaults.observed.get("expense_unit")), (1, None))

    def test_an_item_mrerp_already_has_is_used_and_never_created_again(self):
        name = "กระดาษ A4"
        for code in ("OLD-7", new_units.product_code(name)):
            with self.subTest(code=code):
                site = FakeMrErp(lists={"stkmas": {**LISTS["stkmas"], "inpdupdata": [[5, code, name]],
                                                   "txtunit_usell": [[1, "PCS", "ชิ้น"], [2, "BOX", "กล่อง"]]}})
                _importer, result = push(site, [purchase(posting_item_type_manual="goods")])
                self.assertEqual(len(result.success), 1, result.failed)
                self.assertNotIn("impstkmas", {module for module, _menu in site.uploads})
                self.assertEqual(sheet_rows(dict(site.files)["impaptran"], 1)[0][1], code)

    def test_cash_receipt_goes_in_the_cash_column_and_bank_receipt_to_the_chosen_bank_account(self):
        mapping = {"products": [{"item_name": "กระดาษ A4", "erp_code": "P-A4"}]}
        for method, cash, slot, account in (("cash", 1070.0, 0, "1111-01"), ("transfer", 0, 1070.0, "1112-01")):
            with self.subTest(method=method):
                site = FakeMrErp()
                push(site, [sales(posting_payment_manual="cash", payment_method=method, payment_status="paid")], mapping)
                head = sheet_rows(dict(site.files)["imparse"])[0]
                self.assertEqual((float(head[15] or 0), head[16], float(head[17] or 0)), (cash, account, slot))
                self.assertEqual((head[18], head[20]), (account, account))

    def test_several_departments_follow_the_mrerp_default_unless_one_was_chosen(self):
        # 不问人：没选过就跟 MR.ERP 网页新建单据的默认（按代码第一条），选过就用选过的
        two = {"fabillrev": {**LISTS["fabillrev"], "txtothdept_h": [[1, "D001", "บัญชี"], [2, "D002", "ขาย"]]}}
        site = FakeMrErp(lists=two)
        _, result = push(site, [purchase()])
        self.assertEqual(len(result.success), 1)
        self.assertEqual(sheet_rows(dict(site.files)["impaptran"])[0][4], "D001")
        site = FakeMrErp(lists=two)
        _, result = push(site, [purchase()], {"_mrerp_defaults": {**CHOSEN, "dept": "D002"}})
        self.assertEqual(len(result.success), 1)
        self.assertEqual(sheet_rows(dict(site.files)["impaptran"])[0][4], "D002")

    def test_a_chosen_value_that_is_gone_stops_and_is_not_replaced(self):
        site = FakeMrErp()
        _, result = push(site, [purchase()], {"_mrerp_defaults": {**CHOSEN, "dept": "D009"}})
        self.assertEqual(result.failed[0].reasons, ["ERR_MRERP_DEFAULT_CHANGED"])
        self.assertFalse(site.uploads)

    def test_unreadable_masters_stop(self):
        site = FakeMrErp(lists={"fabillrev": None})
        _, result = push(site, [purchase()])
        self.assertEqual(result.failed[0].reasons, ["ERR_MRERP_MASTER_UNREADABLE"])
        self.assertFalse(site.uploads)

    def test_new_customer_copies_the_companys_most_common_type_and_account(self):
        # 现有客户 3 个：2 个挂 1130-01，1 个挂 1111-01 → 新客户用 1130-01（MR.ERP「复制现有档案」同源）
        row = lambda account: [1, "C-01", "", 1, "x"] + [""] * 9 + [account]  # noqa: E731
        lists = {"armas": {**LISTS["armas"], "inpdupdata": [[1, "C1", "a"], [2, "C2", "b"], [3, "C3", "c"]]}}
        records = {("armas", "1"): row("1130-01"), ("armas", "2"): row("1130-01"), ("armas", "3"): row("1111-01")}
        site = FakeMrErp(lists=lists, records=records)
        _, result = push(site, [dict(sales(posting_payment_manual="credit"), client_id="7")],
                         {"_mrerp_defaults": {k: v for k, v in CHOSEN.items() if k != "ar_account"}})
        self.assertEqual(len(result.success), 1, result.failed)
        self.assertEqual(sheet_rows(dict(site.files)["imparmas"])[0][12], "1130-01")

    def test_head_office_is_the_branch_when_there_are_several(self):
        lists = {"artran": {**LISTS["artran"], "txtothcombrh": [[1, "00000", "สนญ"], [2, "00001", "สาขา"]]}}
        site = FakeMrErp(lists=lists, head="00001")
        push(site, [dict(sales(posting_payment_manual="credit"), client_id="7")],
             {"clients": [{"erp_type": "mrerp", "client_id": "7", "erp_code": "C0001"}],
              "products": [{"item_name": "กระดาษ A4", "erp_code": "P-A4"}]})
        self.assertEqual(sheet_rows(dict(site.files)["impartran"])[0][3], "00001")

    def test_account_not_chosen_stops_before_creating_the_customer(self):
        site = FakeMrErp()
        _, result = push(site, [sales(posting_payment_manual="credit", client_id="7")],
                         {"_mrerp_defaults": {k: v for k, v in CHOSEN.items() if k != "ar_account"}})
        self.assertEqual(result.failed[0].reasons, ["ERR_MRERP_DEFAULT_CHOICE_REQUIRED"])
        self.assertFalse([u for u in site.uploads if u[0] in ("imparmas", "impartran")])

    def test_master_mismatch_in_the_report_asks_to_choose_again(self):
        invoice_no = routing._gen.derive_mrerp_invoice_no(purchase())
        site = FakeMrErp(importpc="2", notes=[(invoice_no, "ไม่พบข้อมูลแผนก")])
        _, result = push(site, [purchase()])
        self.assertEqual(result.failed[0].reasons, ["ERR_MRERP_DEFAULT_CHANGED", "ไม่พบข้อมูลแผนก"])

    def test_only_an_existing_code_counts_as_created(self):
        self.assertTrue(transport._CODE_EXISTS.search("รหัสสินค้าดังกล่าวมีอยู่ในระบบแล้ว"))
        self.assertTrue(transport._CODE_EXISTS.search("รหัสลูกค้าดังกล่าวมีอยู่ในระบบแล้ว"))
        self.assertFalse(transport._CODE_EXISTS.search("ชื่อสินค้าดังกล่าวมีอยู่ในระบบแล้ว"))

    def test_masters_read_during_the_push_are_returned_for_the_choice_dialog(self):
        site = FakeMrErp()
        site.password_used = "fakepw"
        outcome = execute(site, [purchase()])
        self.assertEqual(outcome["status"], "success", outcome)
        self.assertEqual(outcome["masters"]["dept"], [{"code": "D001", "name": "บัญชี"}])


def supplier_record(account):
    """`apmas/component/dupdata.php` 回应（第 1 列类型、第 14 列科目，`masters.SAMPLE_COLUMNS`）。"""
    return [1, "2-11", "", 1, "x"] + [""] * 9 + [account]


class KnownParty(unittest.TestCase):
    """导入前先认 MR.ERP 里已有的对方档（D-104），走完整条导入。"""

    def site(self, *codes, **more):
        rows = [[i, code, "ผู้ขายเดิม"] for i, code in enumerate(codes, 1)]
        return FakeMrErp(lists={"apmas": {**LISTS["apmas"], "inpdupdata": rows}}, taxes={code: (SUPPLIER, "00000") for code in codes}, **more)

    def test_the_old_record_is_used_and_nothing_is_created(self):
        site = self.site("V001")
        _, result = push(site, [purchase()])
        self.assertEqual((len(result.success), result.failed), (1, []))
        self.assertEqual([module for module, _menu in site.uploads], ["impstkmas", "impaptran"] if any(m == "impstkmas" for m, _ in site.uploads) else ["impaptran"])
        self.assertEqual(sheet_rows(dict(site.files)["impaptran"])[0][8:10], ["V001", "V001"])

    def test_unreadable_or_several_records_stop_before_any_supplier_or_document_is_written(self):
        for site, why in ((self.site("V001", unreadable=("expapmas",)), "ERR_MRERP_MASTER_UNREADABLE"),
                          (self.site("V001", "V002"), known_parties.STOP_TEXT)):
            with self.subTest(why=why):
                importer, result = push(site, [purchase()])
                self.assertEqual(len(result.success), 0)
                self.assertIn(why, result.failed[0].reasons[0])
                self.assertFalse({module for module, _menu in site.uploads} & {"impapmas", "impaptran"})
        self.assertEqual({row["code"] for row in importer.account_defaults.observed["parties"]["suppliers"]}, {"V001", "V002"})

    def test_after_a_stop_the_question_from_the_kept_candidates_is_answered_and_the_next_push_uses_that_record(self):
        importer, result = push(self.site("V001", "V002"), [purchase()])
        self.assertIn(known_parties.STOP_TEXT, result.failed[0].reasons[0])
        kept = importer.account_defaults.observed["parties"]["suppliers"]
        question = known_parties.question(purchase()["fields"], "purchase", kept, {})
        self.assertEqual([option["code"] for option in question["options"]], ["V001", "V002"])
        site = self.site("V001", "V002")
        _, result = push(site, [purchase()], {known_parties.MAPPING: {"answers": {question["record_subject"]: "V002"}}})
        self.assertEqual((len(result.success), result.failed), (1, []))
        self.assertEqual(sheet_rows(dict(site.files)["impaptran"])[0][8:10], ["V002", "V002"])
        self.assertNotIn("impapmas", {module for module, _menu in site.uploads})  # 没有建档

    def test_goods_and_expense_in_one_push_wait_for_a_failing_export_once(self):
        site = self.site("V001", unreadable=("expapmas",), menus={"impaptran": [("68", "ซื้อ", True), ("454", "ซื้อ-ค่าใช้จ่าย", True)]})
        push(site, [purchase("k1", posting_item_type_manual="goods"), purchase("k2", posting_item_type_manual="expense")],
             {"_mrerp_menus": {"purchase": "68", "purchase_expense": "454"}})
        self.assertEqual(sum(path.endswith("/component/expdata.php") for _method, path in site.calls), 1)


class TimeLimit(unittest.TestCase):
    def test_a_download_that_trickles_past_the_limit_is_a_timeout(self):
        from pearnly_core.mrerp import session as sessions

        class Slow(requests.Response):
            def iter_content(self, _size=1, decode_unicode=False):
                for _ in range(50):
                    clock[0] += 5
                    yield b"x"

        clock, sent = [0.0], {}
        slow = Slow()
        slow.url, slow.status_code, slow.raw = BASE + "/e", 200, io.BytesIO()

        def send(_method, _url, **kwargs):
            sent.update(kwargs)
            return slow

        with patch.object(sessions, "public_host", return_value=urlsplit(BASE).hostname):
            one = sessions.MrErpSession(BASE, "u", "p")
        with patch.object(sessions.time, "monotonic", lambda: clock[0]), patch.object(one.http, "request", send):
            with self.assertRaises(sessions.SessionError) as caught:
                one.request("POST", "e", within=60)
            self.assertEqual(caught.exception.code, "ERR_TECHNICAL")
            self.assertEqual((sent["timeout"], sent["stream"], clock[0]), (60, True, 65.0))
            slow._content = False
            self.assertEqual(one.request("POST", "e", within=600).content, b"x" * 50)


class CashPurchase(unittest.TestCase):
    """现购（11-14）：第 9 列「记账用供应商」= 科目是现金类的供应商（MR.ERP 记账时应付那笔贷方取它的科目），第 10 列
    「开票用供应商」= 真实卖家（进项税挂它）。候选先 MR.ERP 初始库自带的 CODE_NOAP、再 เงินสด；科目是参考科目「เงินสด」
    （这里 1111-01）或选过的银行科目（1112-01）才用；都没有就自建 เงินสด；เงินสด 已有但科目不对就停下。"""

    def site(self, rows, records):
        lists = {"apmas": {**LISTS["apmas"], "inpdupdata": rows}}
        return FakeMrErp(lists=lists, records={("apmas", str(i)): supplier_record(a) for i, a in records.items()})

    def header(self, site):
        return sheet_rows(dict(site.files)["impaptran"])[0]

    def test_code_noap_on_the_cash_account_is_the_posting_supplier(self):
        site = self.site([[1, "CODE_NOAP", "ไม่ระบุผู้จำหน่าย"], [2, "เงินสด", "เงินสด"]], {1: "1111-01", 2: "1111-01"})
        _, result = push(site, [purchase(posting_payment_manual="cash")])
        self.assertEqual((len(result.success), result.failed), (1, []))
        self.assertEqual(self.header(site)[8:10], ["CODE_NOAP", SUPPLIER])
        created = [r for m, b in site.files if m == "impapmas" for r in sheet_rows(b)]
        self.assertNotIn("CODE_NOAP", [r[0] for r in created])

    def test_a_chosen_bank_account_also_counts(self):
        site = self.site([[1, "CODE_NOAP", "ไม่ระบุผู้จำหน่าย"]], {1: "1112-01"})
        _, result = push(site, [purchase(posting_payment_manual="cash")])
        self.assertEqual(self.header(site)[8:10], ["CODE_NOAP", SUPPLIER])

    def test_no_cash_supplier_creates_cash_on_the_reference_cash_account(self):
        # CODE_NOAP 被改成应付科目、没有 เงินสด：自建 เงินสด，科目 = 参考科目「เงินสด」（不跟现有档案最常用的应付科目）
        site = self.site([[1, "CODE_NOAP", "ไม่ระบุผู้จำหน่าย"]], {1: "2120-01"})
        _, result = push(site, [purchase(posting_payment_manual="cash")])
        self.assertEqual((len(result.success), result.failed), (1, []))
        created = {r[0]: r for m, b in site.files if m == "impapmas" for r in sheet_rows(b)}
        self.assertEqual(created["เงินสด"][12], "1111-01")
        self.assertEqual(created[SUPPLIER][12], "2120-01")  # 真实卖家照常按选过的应付科目建
        self.assertEqual(self.header(site)[8:10], ["เงินสด", SUPPLIER])

    def test_cash_on_a_payable_account_stops_cash_purchases_only(self):
        site = self.site([[2, "เงินสด", "เงินสด"]], {2: "2120-01"})
        paid, owed = purchase("p1", posting_payment_manual="cash"), purchase("p2", posting_payment_manual="credit")
        _, result = push(site, [paid, owed])
        self.assertEqual([r.reasons for r in result.failed], [["ERR_MRERP_CASH_SUPPLIER_NOT_CASH"]])
        self.assertEqual(len(result.success), 1)
        rows = sheet_rows(dict(site.files)["impaptran"])
        self.assertEqual([r[8:10] for r in rows], [[SUPPLIER, SUPPLIER]])  # 只有赊购那张，第 9、10 列都是卖家
        created = [r[0] for m, b in site.files if m == "impapmas" for r in sheet_rows(b)]
        self.assertNotIn("เงินสด", created)  # 不改、不重建别人的档案

    def test_a_credit_purchase_keeps_the_seller_in_both_columns(self):
        site = self.site([[1, "CODE_NOAP", "ไม่ระบุผู้จำหน่าย"]], {1: "1111-01"})
        _, result = push(site, [purchase(posting_payment_manual="credit")])
        self.assertEqual(self.header(site)[8:10], [SUPPLIER, SUPPLIER])
        self.assertFalse([c for c in site.calls if c[1].endswith("/component/dupdata.php")])  # 没有现购就不读档案


class Menu(unittest.TestCase):
    """菜单定不下来就在导入前停下（不建主档、不上传），原因码原样交给账本；不自动换菜单。"""

    def assert_stopped(self, site, histories, code, mappings=None):
        importer, result = push(site, histories, mappings)
        self.assertFalse(result.success)
        self.assertEqual(result.failed[0].reasons, [code])
        self.assertFalse(importer.import_sent)
        return importer

    def test_several_linked_menus_without_a_choice_ask_first(self):
        from pearnly_core.mrerp import menus as mrerp_menus
        site = FakeMrErp(menus={"impaptran": [("68", "ซื้อ", True), ("454", "ซื้อ-ค่าใช้จ่าย", True)]})
        self.assert_stopped(site, [purchase()], mrerp_menus.CHOICE_REQUIRED)
        self.assertEqual(site.uploads, [])  # 供应商也没建

    def test_chosen_menu_that_is_gone_or_unlinked_stops_instead_of_switching(self):
        from pearnly_core.mrerp import menus as mrerp_menus
        for menus in ([("68", "ซื้อ", True)], [("68", "ซื้อ", True), ("454", "ซื้อ-ค่าใช้จ่าย", False)]):
            with self.subTest(menus=menus):
                site = FakeMrErp(menus={"impaptran": menus})
                self.assert_stopped(site, [purchase()], mrerp_menus.CHANGED,
                                    {"_mrerp_menus": {"purchase": "454", "purchase_expense": "454"}})
                self.assertEqual(site.uploads, [])

    def test_no_linked_menu_or_unreadable_page(self):
        from pearnly_core.mrerp import menus as mrerp_menus
        self.assert_stopped(FakeMrErp(menus={"impaptran": [("67", "ซื้อ", False)]}), [purchase()],
                            mrerp_menus.NOT_LINKED)
        self.assert_stopped(FakeMrErp(menus={"impaptran": None}), [purchase()], mrerp_menus.UNREADABLE)

    def test_menu_unlinked_while_masters_were_created_stops_before_upload(self):
        from pearnly_core.mrerp import menus as mrerp_menus
        # 选账套抓 idus、核对菜单各打开一次导入页；第三次（主档自建之后、上传之前）时 68 已被取消关联。
        site = FakeMrErp(change_menus_after=(2, {"impaptran": [("68", "ซื้อ", False)]}))
        self.assert_stopped(site, [purchase()], mrerp_menus.CHANGED)
        self.assertNotIn("impaptran", [module for module, _ in site.uploads])

    def test_menu_failure_reaches_the_ledger_as_the_bare_code(self):
        from pearnly_core.mrerp import menus as mrerp_menus
        site = FakeMrErp(menus={"impaptran": [("68", "ซื้อ", True), ("454", "ซื้อ-ค่าใช้จ่าย", True)]})
        site.password_used = "fakepw"
        out = execute(site, [purchase()])
        self.assertEqual((out["status"], out["reason"]), ("failed", mrerp_menus.CHOICE_REQUIRED))


class Outcome(unittest.TestCase):
    """落到账本的结果：成功 / 已推过 / 转人工 / 结果不明。"""

    def run_case(self, site, histories, password="fakepw"):
        site.password_used = password
        return execute(site, histories)

    def test_success_carries_the_mrerp_document_number(self):
        out = self.run_case(FakeMrErp(), [purchase()])
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["docnum"], "PG" + routing._gen.derive_mrerp_invoice_no(purchase()))
        self.assertEqual([o["idmenu"] for o in out["menus"]["impaptran"]], ["67", "68"])  # 读到的选项交给调用方存
        # 进了哪类单据、哪个导入菜单记进回执（CC 说得出「赊购（费用），进了 ซื้อ」，2026-10-19）
        self.assertEqual((out["meta"]["doc_type"], out["meta"]["mrerp_menu"]), ("purchase_expense", "ซื้อ"))

    def test_already_existing_number_found_in_the_chosen_menu_is_already_pushed(self):
        invoice_no = routing._gen.derive_mrerp_invoice_no(purchase())
        site = FakeMrErp(importpc="2", notes=[(invoice_no, "เลขที่ดังกล่าวมีอยู่ในระบบแล้ว")],
                         listed={"68": ["PG" + invoice_no]})
        out = self.run_case(site, [purchase()])
        self.assertEqual((out["status"], out["docnum"], out["meta"].get("already_pushed")),
                         ("success", "PG" + invoice_no, True))

    def test_already_existing_number_not_found_in_the_chosen_menu_is_unknown(self):
        invoice_no = routing._gen.derive_mrerp_invoice_no(purchase())
        out = self.run_case(FakeMrErp(importpc="2", notes=[(invoice_no, "เลขที่ดังกล่าวมีอยู่ในระบบแล้ว")]),
                            [purchase()])
        self.assertEqual((out["status"], out["reason"]), ("unknown", transport.READBACK_NOT_FOUND))

    def test_accepted_but_not_listed_is_unknown_not_success(self):
        # MR.ERP 回 "1" 却在所选菜单里查不到（旧版就是在这里记了假成功）。
        out = self.run_case(FakeMrErp(lands=False), [purchase()])
        self.assertEqual((out["status"], out["reason"]), ("unknown", transport.READBACK_NOT_FOUND))

    def test_listing_that_says_the_menu_has_no_journal_is_unknown(self):
        out = self.run_case(FakeMrErp(unlinked_listing={"68"}), [purchase()])
        self.assertEqual((out["status"], out["reason"]), ("unknown", transport.READBACK_NOT_LINKED))

    def test_report_row_accepted_is_still_read_back(self):
        # "2" 路径：report 里空备注的行也要回读；混批另一张失败照旧失败。
        site = FakeMrErp(importpc="2", notes=[(routing._gen.derive_mrerp_invoice_no(purchase()), "")])
        self.assertEqual(self.run_case(site, [purchase()])["status"], "unknown")  # 没落进列表
        site = FakeMrErp(importpc="2", notes=[(routing._gen.derive_mrerp_invoice_no(purchase()), "")],
                         listed={"68": ["PG" + routing._gen.derive_mrerp_invoice_no(purchase())]})
        self.assertEqual(self.run_case(site, [purchase()])["status"], "success")

    def test_definite_failures_before_sending_are_not_unknown(self):
        for site, password, code in ((FakeMrErp(), "wrong", "ERR_AUTH"),
                                     (FakeMrErp(upload_error="ผิดพลาด"), "fakepw", "ERR_BUSINESS")):
            with self.subTest(code=code):
                out = self.run_case(site, [purchase()], password)
                self.assertEqual(out["status"], "failed")
                self.assertTrue(out["reason"].startswith(code))

    def test_an_error_after_the_import_was_sent_is_unknown(self):
        out = self.run_case(FakeMrErp(importpc_raises=True), [purchase()])
        self.assertEqual(out["status"], "unknown")

    def test_what_to_look_for_is_handed_over_before_the_import_leaves(self):
        """发出以后进程被杀的也要找得到（A15）：去哪个菜单、单号、金额、用到的代码、进了哪类单据，在确认导入之前就交出去。"""
        site, kept = FakeMrErp(importpc_raises=True), []
        site.password_used = "fakepw"
        sending = lambda: any(path.endswith("impaptran/component/importpc.php") for _method, path in site.calls)  # noqa: E731
        out = execute(site, [purchase()], on_sent=lambda sent: kept.append((sending(), sent)))
        self.assertEqual((len(kept), kept[0][0], sending()), (1, False, True))
        sent = kept[0][1]
        self.assertEqual((sent["number"], sent["menu"], sent["doc_type"], bool(sent["mrerp_menu"]), bool(sent["total"]), "codes" in sent),
                         (routing._gen.derive_mrerp_invoice_no(purchase()), "68", "purchase_expense", True, True, True))
        self.assertEqual(out["recheck"], sent)


if __name__ == "__main__":
    unittest.main()
