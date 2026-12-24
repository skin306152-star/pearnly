"""单据打印（领料单、收货单，岳父样板 1:1；第二批采购订单、报价 / 销售单、收银小票、交班小结、盘点，主会话 10-26 审定）：
纯规则与版面渲染，不连库。

- 每页 10 行、续页序号接着往下、页码；没有明细也出一页空表；
- 数量 / 金额 / 日期写法（公历 日/月/年）；
- 领料单用途勾选（内部领用打「ใช้งานภายใน」，报损 / 其他打「อื่นๆ」写原因）、收货单仓库勾选（主仓打「คลังหลัก」，其余「อื่นๆ」写仓库名）；
- 作废单才有「已作废」水印；ERP 没有的栏位留空，不冒充。
"""
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/pearnly_erp_portal"), str(ROOT / "apps/pearnly_core")]

from pearnly_erp_portal.printing import contracts as C  # noqa: E402

try:  # 版面渲染要 jinja2：生产镜像里有（候选检查跑），开发检查的裸 Python 没有就只跑纯规则
    import jinja2
except ImportError:
    jinja2 = None
ENV = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROOT / "apps/pearnly_erp_portal"))) if jinja2 else None
COMPANY = {"name": "บริษัท ตัวอย่าง จำกัด", "address": "1 ถ.สุขุมวิท", "phone": "02-000-0000", "email": "a@b.co",
           "logo": "data:image/png;base64,AA=="}


def render(name, **ctx):
    return ENV.get_template(f"pearnly_erp_portal/printing/templates/{name}.html").render(ctx=ctx)


def rows(count):
    return [{"code": f"P{i}", "name": f"สินค้า {i}", "unit": "ชิ้น", "qty": str(i), "price": "1.00", "amount": "1.00"}
            for i in range(1, count + 1)]


class FontSurvivesThePdfPipeline(unittest.TestCase):
    """Frappe 出 PDF 前用 `scrub_urls` 展开地址，会给「冒号后紧跟 url(」补 ` !important`；补在 @font-face 的 src 上字体就作废、
    回落 Loma（10-26 实测）。内嵌字体的 src 要原样过这一步。要 Frappe：生产镜像里跑（候选检查），开发检查跳过。"""

    def test_the_embedded_font_src_is_left_valid(self):
        try:
            import frappe
            from frappe.utils import data
        except ImportError:
            self.skipTest("Frappe not installed")
        from unittest import mock

        from pearnly_erp_portal.printing import context

        with mock.patch.object(data, "get_url", lambda *args, **kwargs: "https://erp.example"), \
                mock.patch.object(context.frappe, "get_app_path",
                                  lambda app, *parts: str(ROOT / "apps" / app / app / pathlib.Path(*parts))):
            css = context.fonts_css()
            scrubbed = frappe.utils.scrub_urls(css)
        self.assertEqual(css.count("url(data:font/ttf;base64,"), 2)  # Regular + Bold
        self.assertEqual(scrubbed, css)
        self.assertNotIn("!important", scrubbed)


class Rules(unittest.TestCase):
    def test_pages_hold_ten_rows_each_and_fill_the_blank_slots(self):
        pages = C.pages(rows(13))
        self.assertEqual([len(page) for page in pages], [10, 10])
        self.assertEqual(pages[1][2]["no"], 13)
        self.assertIsNone(pages[1][3])

    def test_the_bundled_print_font_and_logo_ship_with_the_app(self):
        # 打印字体随 App 分发（开源授权），`context.fonts_css` 按 `<家族>-Regular/Bold.ttf` 找；Logo 用正式品牌包的矢量 lockup
        public = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public"
        fonts = sorted(path.name for path in (public / "fonts/print").glob("*.ttf"))
        self.assertTrue(any(name.endswith("-Regular.ttf") for name in fonts), fonts)
        self.assertTrue(any(name.endswith("-Bold.ttf") for name in fonts), fonts)
        for name in fonts:
            self.assertIn(b"Open Font License", (public / "fonts/print" / name).read_bytes())
        self.assertIn(b"<svg", (public / "images/print/pearnly-logo.svg").read_bytes()[:200])
        self.assertEqual(C.pages([]), [[None] * 10])

    def test_numbers_and_dates_print_like_the_template(self):
        self.assertEqual((C.money("1234.5"), C.money(None), C.money("")), ("1,234.50", "", ""))
        self.assertEqual((C.qty("3.000"), C.qty("2.50"), C.qty("1500")), ("3", "2.5", "1,500"))
        self.assertEqual(C.day("2026-10-25"), "25/10/2026")  # 公历，不换佛历

    def test_issue_purpose_and_warehouse_ticks(self):
        self.assertEqual(C.issue_purpose("internal_use", "x"),
                         {"checked": {"internal": True, "production": False, "sales": False, "other": False}, "other_text": ""})
        self.assertEqual(C.issue_purpose("damage", "แตก")["other_text"], "แตก")
        self.assertFalse(any(C.issue_purpose("", "")["checked"].values()))
        self.assertEqual(C.warehouse_check(True, "Main"), {"main": True, "other": False, "other_text": ""})
        self.assertEqual(C.warehouse_check(False, "คลัง B"), {"main": False, "other": True, "other_text": "คลัง B"})


@unittest.skipUnless(jinja2, "jinja2 not installed (runs in the candidate checks on the production image)")
class Layout(unittest.TestCase):
    def issue(self, **over):
        ctx = {"company": COMPANY, "number": "IS-1",
               "date": "25/10/2026", "remarks": "เบิก", "void": False, "pages": C.pages(rows(2)), "page_count": 1,
               "warehouse": "Main", "purpose": C.issue_purpose("internal_use", "")}
        ctx.update(over)
        return render("goods_issue", **ctx)

    def test_a_narrow_screen_fits_the_whole_sheet_and_the_paper_rules_stay(self):
        """手机预览整页缩到屏宽（12-23）：缩放只写在 `@media screen` 里；纸向与边距（PDF 生成器读的那几条）照旧。"""
        for html, width in ((self.issue(), "11.69"), (render("stock_count", company=COMPANY, number="C-1", date="", pages=[], page_count=0), "8.27")):
            screen = html.split("@media screen {", 1)[1].split("</style>", 1)[0]
            self.assertIn("zoom: var(--pp-fit, 1)", screen)
            self.assertEqual(html.count("zoom:"), 1)
            self.assertIn(f"width: {width}in;", screen)
            self.assertIn(f"(({width} + 14 / 25.4) * 96)", html)
            self.assertIn("margin-left: 7mm; margin-right: 7mm;", html.split("@media screen", 1)[0])

    def test_the_issue_slip_carries_the_template_labels_and_the_data(self):
        html = self.issue()
        for text in ("ใบเบิกสินค้า", "GOODS ISSUE SLIP", "IS-1", "25/10/2026", "1 / 1", "ฝ่ายที่เบิก", "ใบสั่งผลิต (MO)",
                     "จำนวนที่ขอเบิก", "Request Qty", "ผู้เบิก", "Requested by", "ผู้รับสินค้า", "Received by", "P2", "บริษัท ตัวอย่าง จำกัด"):
            self.assertIn(text, html)
        self.assertEqual(html.count("&#10003;"), 1)  # 只勾「ใช้งานภายใน」
        self.assertNotIn("VOIDED", html)
        self.assertIn("ยกเลิก / VOIDED", self.issue(void=True))  # 用户 11-28「统一已作废」
        self.assertIn("@font-face", self.issue(fonts_css="@font-face {}"))

    def test_more_than_ten_lines_continue_on_the_next_page(self):
        html = self.issue(pages=C.pages(rows(13)), page_count=2)
        self.assertEqual(html.count('class="pp-page'), 2)
        self.assertIn("2 / 2", html)
        self.assertIn(">13<", html)

    def test_the_receipt_note_fills_the_supplier_and_ticks_the_main_warehouse(self):
        html = render("goods_receipt", company=COMPANY, number="IR-1",
                      date="25/10/2026", remarks="", void=False, pages=C.pages(rows(1)), page_count=1, warehouse="Main",
                      supplier={"code": "S1", "name": "ผู้ขาย", "address": "ที่อยู่", "phone": "02", "email": "", "tax_id": "0105"},
                      warehouse_check=C.warehouse_check(True, "Main"))
        for text in ("ใบรับสินค้า", "GOODS RECEIPT NOTE", "วันที่รับสินค้า", "ข้อมูลผู้ขาย / Supplier", "ใบส่งของ (DO No.)",
                     "PO Qty", "DO Qty", "Receive Qty", "ผู้ตรวจสอบ", "Checked by", "ผู้ขาย / ผู้ส่งมอบ", "S1", "0105"):
            self.assertIn(text, html)
        self.assertEqual(html.count("&#10003;"), 1)  # 只勾「คลังหลัก」



class StockMoves(unittest.TestCase):
    """调拨单、物料调整单（12-22）：四种语言、每页 10 行、作废水印；没有样板，同第一批风格。"""

    def test_the_print_language_falls_back_to_thai(self):
        self.assertEqual([C.print_language(lang) for lang in ("zh", "zh-CN", "en-US", "ja", "th", "fr", "", None)],
                         ["zh", "zh", "en", "ja", "th", "th", "th", "th"])

    def lines(self, *values, warehouse=lambda i: "01 · A", unit="ชิ้น", cost="10"):
        return [{**row, "value": value, "qty": C.signed(value), "unit": unit, "warehouse": warehouse(i), "price": "10.00" if value > 0 else "",
                 "amount": C.money(value * 10) if value > 0 else "", "cost_total": C.d(cost) * value if value > 0 and cost else None}
                for i, (row, value) in enumerate(zip(rows(len(values)), values))]

    def slip(self, kind, lang="th", lines=None, **over):
        ctx = {"kind": kind, "lang": lang, "company": COMPANY, "number": "TF-1", "date": "22/12/2026", "remarks": "R-NOTE", "void": False,
               "currency": "THB", "express_no": "", "page_count": 1}
        if kind == "transfer":
            lines = lines or rows(2)
            ctx.update(pages=C.pages(lines), from_warehouse="01 · A", to_warehouse="02 · B",
                       signs=["issued", "approved", "received"])
        else:
            ctx.update(pages=C.adjust_pages(C.adjust_sections(lines or self.lines(5, -2))), warehouses=["01 · A"], count="", signs=["prepared", "checked", "approved"])
        ctx.update(over)
        return render("stock_move", **ctx)

    def test_an_adjustment_is_cut_into_what_went_up_and_what_went_down(self):
        up, down = C.adjust_sections(self.lines(5, -2, 3, -1, warehouse=lambda i: "B" if i in (0, 3) else "A"))
        self.assertEqual([(row["name"], row["no"], row["qty"]) for row in up["rows"]], [("สินค้า 1", 1, "+5"), ("สินค้า 3", 2, "+3")])
        self.assertEqual([(row["name"], row["no"], row["qty"]) for row in down["rows"]], [("สินค้า 4", 3, "-1"), ("สินค้า 2", 4, "-2")])  # 同仓排一起
        self.assertEqual((up["count"], up["qty"], up["amount"]), (2, "+8 ชิ้น", "80.00"))
        self.assertEqual((down["count"], down["qty"], down["amount"]), (2, "-3 ชิ้น", ""))  # 有行没有成本不合计金额
        self.assertEqual([section["key"] for section in C.adjust_sections(self.lines(-1))], ["decrease"])

    def test_totals_are_left_out_when_they_would_mislead(self):
        mixed = self.lines(5) + self.lines(2, unit="กก.")
        self.assertEqual(C.adjust_sections(mixed)[0]["qty"], "")  # 单位不同不合计数量
        self.assertEqual(C.adjust_sections(self.lines(5) + self.lines(2, cost=None))[0]["amount"], "")  # 有一行没有成本不合计金额

    def test_sections_carry_over_pages_with_their_heading(self):
        for up in range(0, 25):
            for down in range(0, 25):
                if not up + down:
                    continue
                pages = C.adjust_pages(C.adjust_sections(self.lines(*[1] * up, *[-1] * down)))
                self.assertTrue(all(10 <= len(page) <= 11 for page in pages[-1:]))
                self.assertTrue(all(None not in page and 9 <= len(page) <= 11 for page in pages[:-1]))  # 中间的页不留空行
                kept = [[line for line in page if line] for page in pages]
                self.assertEqual([line["no"] for page in kept for line in page if line["line"] == "item"], list(range(1, up + down + 1)))
                for page in kept:
                    self.assertEqual(page[0]["line"], "head")          # 每页开头都看得出是哪一段
                    self.assertNotEqual(page[-1]["line"], "head")      # 段标题不落在页尾
                    self.assertNotIn(("head", "total"), list(zip([line["line"] for line in page], [line["line"] for line in page[1:]])))  # 小计不单独翻页
                self.assertEqual(sum(line["line"] == "total" for page in kept for line in page), bool(up) + bool(down))

    @unittest.skipUnless(jinja2, "jinja2 not installed (runs in the candidate checks on the production image)")
    def test_every_word_has_the_four_languages(self):
        words = ENV.get_template("pearnly_erp_portal/printing/templates/_stock_labels.html").module.WORDS
        for key, word in words.items():
            self.assertEqual(set(word), set(C.PRINT_LANGUAGES), key)
            self.assertTrue(all(word.values()), key)

    @unittest.skipUnless(jinja2, "jinja2 not installed (runs in the candidate checks on the production image)")
    def test_both_slips_in_each_language(self):
        expected = {"transfer": {"th": ("ใบโอนย้ายสินค้า", "คลังต้นทาง", "ผู้จ่ายสินค้า"), "zh": ("调拨单", "调出仓库", "发货人"),
                                 "ja": ("移動伝票", "移動元倉庫", "出庫者"), "en": ("STOCK TRANSFER", "From Warehouse", "Issued by")},
                    "adjust": {"th": ("ใบปรับปรุงสินค้า", "เพิ่ม / Increase", "ลด / Decrease", "ผู้จัดทำ"),
                               "zh": ("物料调整单", "增加 / Increase", "减少 / Decrease", "单位成本", "制单人"),
                               "ja": ("商品調整伝票", "単位原価", "作成者"), "en": ("PRODUCT ADJUSTMENT", "Unit Cost (THB)", "Prepared by")}}
        for kind, languages in expected.items():
            for lang, texts in languages.items():
                html = self.slip(kind, lang)
                for text in (*texts, "TF-1", "22/12/2026", "01 · A", "P2", "R-NOTE"):
                    self.assertIn(text, html, (kind, lang))
                self.assertNotIn("VOIDED", html)
                self.assertIn("VOIDED", self.slip(kind, lang, void=True))
                if lang != "th":  # 别的语言不混进泰文栏名
                    self.assertNotIn("วันที่", html, (kind, lang))
                    self.assertNotIn("เลขที่", html, (kind, lang))
                self.assertIn("EX-9", self.slip(kind, lang, express_no="EX-9"))
        self.assertNotIn("条明细", self.slip("transfer", "zh"))  # 不做汇总卡片（用户 12-22）；调整单只有两段各自的小计
        self.assertEqual(self.slip("adjust", "zh").count("条明细"), 2)
        self.assertNotIn("ต้นทุน", self.slip("transfer"))  # 调拨不印成本

    @unittest.skipUnless(jinja2, "jinja2 not installed (runs in the candidate checks on the production image)")
    def test_more_than_ten_lines_continue_and_the_note_prints_once(self):
        html = self.slip("transfer", lines=rows(23), page_count=3)
        self.assertEqual(html.count('class="pp-page'), 3)
        self.assertIn(">23<", html)
        self.assertEqual(html.count("R-NOTE"), 1)

    @unittest.skipUnless(jinja2, "jinja2 not installed (runs in the candidate checks on the production image)")
    def test_unit_numbers_print_under_the_line_and_data_is_escaped(self):
        lines = [{**rows(1)[0], "name": "<b>x</b>", "sub": C.vehicle_lines([{"serial_no": "VIN1", "secondary_no": "ENG1", "color": "แดง"}])}]
        adjusted = [{**self.lines(1)[0], **lines[0], "qty": "+1"}]
        for html in (self.slip("transfer", "zh", lines=lines), self.slip("adjust", "zh", lines=adjusted)):
            for text in ("车架号 VIN1", "发动机号 ENG1", "颜色 แดง", "&lt;b&gt;x"):
                self.assertIn(text, html)

    @unittest.skipUnless(jinja2, "jinja2 not installed (runs in the candidate checks on the production image)")
    def test_the_reason_boxes_are_ticked_by_hand_except_for_a_count(self):
        html = self.slip("transfer", "zh")
        for text in ("调拨原因 (Transfer Reason)", "补货", "调仓", "退回", "其他", "参考单号 (Reference No.)"):
            self.assertIn(text, html)
        self.assertNotIn("&#10003;", html)
        self.assertNotIn("&#10003;", self.slip("adjust", "zh"))  # 手工调整：原因留给人勾
        html = self.slip("adjust", "zh", count="นับสิ้นปี")
        self.assertIn('&#10003;</span>盘点差异', html)
        self.assertEqual(html.count("&#10003;"), 1)
        for text in ("来源盘点 (Stock Count)", "นับสิ้นปี", "调整原因 (Adjustment Reason)", "报损"):
            self.assertIn(text, html)

    @unittest.skipUnless(jinja2, "jinja2 not installed (runs in the candidate checks on the production image)")
    def test_the_warehouse_column_shows_only_when_lines_differ(self):
        self.assertEqual(self.slip("adjust", "zh").count("<th "), 7)
        self.assertEqual(self.slip("adjust", "zh", warehouses=["01 · A", "02 · B"]).count("<th "), 8)


class SecondBatchRules(unittest.TestCase):
    """第二批（主会话 10-26 §12 定）：税票口径写死、分店写法、车号行、盲盘、热敏纸长。取数层只给键，泰英文字在 `_labels.html`。"""

    def test_titles_never_claim_a_tax_invoice(self):
        self.assertEqual((C.sales_title("quotation", True), C.sales_title("receipt", True), C.sales_title("receipt", False)),
                         ("quotation", "delivery", "receipt"))  # 接了 Express：税票在 Express 出，ERP 打送货单
        self.assertEqual((C.pos_title("sale"), C.pos_title("refund")), ("pos_sale", "pos_refund"))
        labels = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/printing/templates/_labels.html").read_text(encoding="utf-8")
        self.assertNotIn("ใบกำกับภาษี", labels)
        for key in C.TITLE_KEYS:
            self.assertIn(f'"{key}": (', labels)

    def test_branches_vehicles_and_count_modes(self):
        self.assertEqual((C.branch_text("head_office"), C.branch_text("hq"), C.branch_text("branch", "00003"),
                          C.branch_text("", "")), ({"head": True}, {"head": True}, {"no": "00003"}, {}))
        self.assertEqual((C.company_branch("0"), C.company_branch("2"), C.company_branch("")),
                         ({"head": True}, {"no": "00002"}, {}))
        self.assertEqual(C.vehicle_lines([{"serial_no": "MR1", "secondary_no": "", "color": "แดง"}, {"serial_no": ""}]),
                         [{"serial_no": "MR1", "secondary_no": "", "color": "แดง"}])
        self.assertEqual((C.count_mode("Active"), C.count_mode("Posted"), C.count_mode("Closed")),
                         ("sheet", "result", "result"))
        # 进行中的核对表只给有库存管理权的人；结束后一律结果表（用户 10-29 批复 #1）
        self.assertEqual((C.count_mode("Active", "check", True), C.count_mode("Active", "check", False),
                          C.count_mode("Posted", "check", False)), ("check", "sheet", "result"))

    def test_count_rows_filter_by_only_and_warehouse(self):
        from pearnly_erp_portal.inventory import contracts as S

        rows = [{"name": "a", "counted": 0, "difference": 0, "warehouse": "W1", "location": "A1"},
                {"name": "b", "counted": 1, "difference": 0, "warehouse": "W1", "location": "A2"},
                {"name": "c", "counted": 1, "difference": -2, "warehouse": "W2", "location": "A1"},
                {"name": "d", "counted": 1, "difference": 0.0004, "warehouse": "W1", "location": ""}]
        names = lambda **kw: [row["name"] for row in S.count_rows(rows, **kw)]
        self.assertEqual(names(), ["a", "b", "c", "d"])
        self.assertEqual(names(only="uncounted"), ["a"])
        self.assertEqual(names(only="differences"), ["c"])  # 四舍到 3 位：0.0004 不算差异
        self.assertEqual(names(warehouse="W1"), ["a", "b", "d"])
        self.assertEqual(names(only="counted", warehouse="W1"), ["b", "d"])
        with self.assertRaises(TypeError):
            names(location="A1")  # 账面只到仓库（11-19）：盘点打印 / 导出不再按仓位筛

    def test_stock_status_and_the_by_product_view(self):
        """多仓闭环 P4：这一行没货是缺货；有货时低库存按这件物料的公司合计比。按物料合计：数量、金额相加，有一处成本未确立
        或没有成本权限就留空；状态按公司合计。"""
        from pearnly_erp_portal.inventory import contracts as S

        self.assertEqual([S.stock_status(0, 9, 5), S.stock_status(3, 9, 5), S.stock_status(3, 4, 5), S.stock_status(3, 4, 0)],
                         ["out", "ok", "low", "ok"])
        rows = [{"product": "P1", "product_name": "น้ำแข็ง", "code": "A1", "barcode": "885", "unit": "ถุง", "min_stock": 5,
                 "company_qty": 4, "qty_on_hand": 3, "value": 30, "cost_known": True, "unit_cost": 10,
                 "warehouse": "W1", "warehouse_name": "หน้าร้าน", "location": "A"},
                {"product": "P2", "product_name": "ถ่าน", "min_stock": 0, "company_qty": 2, "qty_on_hand": 2, "value": None,
                 "cost_known": False, "unit_cost": None, "warehouse": "W1", "location": ""},
                {"product": "P1", "product_name": "น้ำแข็ง", "min_stock": 5, "company_qty": 4, "qty_on_hand": 1, "value": 14,
                 "cost_known": True, "unit_cost": 14, "warehouse": "W2", "location": ""}]
        merged = S.product_rows(rows, cost_visible=True)
        self.assertEqual([(row["name"], row["qty_on_hand"], row["value"], row["unit_cost"], row["status"], row["warehouse"])
                          for row in merged],
                         [("P1", 4.0, 44.0, 11.0, "low", None), ("P2", 2.0, None, None, "ok", None)])
        self.assertFalse(any("location" in row for row in merged))
        self.assertEqual([row["value"] for row in S.product_rows(rows, cost_visible=False)], [None, None])
        self.assertEqual(S.product_rows([{**rows[1], "company_qty": 0, "qty_on_hand": 0}], cost_visible=True)[0]["status"], "out")
        self.assertLess(C.thermal_height_mm(3, 2), C.thermal_height_mm(30, 2))


@unittest.skipIf(jinja2 is None, "jinja2 not installed")
class SecondBatchLayouts(unittest.TestCase):
    def trade(self, **over):
        ctx = {"kind": "receipt", "company": COMPANY, "number": "SI-1", "date": "26/10/2026", "remarks": "ส่งของ",
               "void": False, "currency": "THB", "title": C.sales_title("receipt", False),
               "pages": C.pages([{**rows(1)[0], "discount": "", "sub": [{"serial_no": "MR1", "secondary_no": "E9", "color": ""}]}]),
               "page_count": 1,
               "party": {"code": "", "name": "ลูกค้า", "address": "ที่อยู่", "phone": "02", "tax_id": "0105", "branch": {"no": "00003"}},
               "info": [("payment", {"method": "cash"}), ("paid_date", "26/10/2026")],
               "totals": [{"key": "subtotal", "value": "1.00"}, {"key": "grand_total", "value": "1.07"}],
               "signs": ["delivered", "received", "collected"]}
        ctx.update(over)
        return render("trade", **ctx)

    def test_sales_slip_prints_customer_tax_id_branch_vehicle_and_totals(self):
        html = self.trade()
        for text in ("ใบเสร็จรับเงิน", "RECEIPT", "ข้อมูลลูกค้า / Customer", "0105", "สาขา 00003", "เลขตัวถัง MR1",
                     "เลขเครื่อง E9", "เงินสด / Cash", "จำนวนเงินรวมทั้งสิ้น / Grand Total", "1.07", "ผู้รับเงิน", "SI-1"):
            self.assertIn(text, html)
        self.assertNotIn("ใบกำกับภาษี", html)
        self.assertIn("ใบส่งของ", self.trade(title="delivery"))
        self.assertNotIn("order", C.TITLE_KEYS)  # 采购订单 10-28 删掉（用户：「采购订单删掉吧」）
        self.assertIn("ยกเลิก / VOIDED", self.trade(void=True))

    def thermal(self, **over):
        ctx = {"kind": "pos", "company": {**COMPANY, "branch": {"head": True}, "tax_id": "0115"}, "fonts_css": "",
               "number": "SI-9", "date": "26/10/2026", "time": "10:42", "terminal": "หน้าร้าน 1", "cashier": "A",
               "void": False, "title": C.pos_title("sale"), "refund": False, "original": "", "remarks": "",
               "rows": [{"name": "สินค้า", "qty": "2", "unit": "ชิ้น", "price": "10.00", "discount": "", "amount": "20.00",
                         "sub": []}],
               "totals": [{"key": "pos_total", "value": "20.00"}], "vat": "1.31",
               "payments": [{"method": "cash", "amount": "100.00"}], "change": "80.00", "paper_mm": 150}
        ctx.update(over)
        return render("thermal", **ctx)

    def test_pos_receipt_and_return_are_80mm_and_not_tax_invoices(self):
        html = self.thermal()
        for text in ("page-width: 80mm", "page-height: 150mm", "ใบเสร็จรับเงิน", "SI-9", "สำนักงานใหญ่",
                     "เลขประจำตัวผู้เสียภาษี 0115", "เงินสด / Cash", "เงินทอน / Change", "80.00", "1.31"):
            self.assertIn(text, html)
        self.assertNotIn("ใบกำกับภาษี", html)
        self.assertNotIn("ขอบคุณ", html)  # 页眉页脚只印公司抬头资料，不加感谢语（§12-7）
        returned = self.thermal(refund=True, title=C.pos_title("refund"), original="SI-8", remarks="ชำรุด")
        for text in ("ใบรับคืนสินค้า", "RETURN RECEIPT", "SI-8", "ชำรุด"):
            self.assertIn(text, returned)

    def test_shift_summary(self):
        html = self.thermal(kind="shift", title="shift", opened="26/10/2026 08:00", closed="26/10/2026 17:05",
                            counts={"sales": 3, "refunds": 1}, totals=[{"key": "net", "value": "476.00"}],
                            methods=[{"method": "cash", "value": "903.00"}],
                            cash=[{"key": "difference", "value": "-10.00"}],
                            balances=[{"method": "promptpay", "expected": "1,890.50", "counted": "1,880.50",
                                       "difference": "-10.00"}])
        for text in ("สรุปการปิดกะ", "ยอดสุทธิ / Net", "476.00", "เงินสด / Cash", "903.00", "ส่วนต่าง / Difference",
                     "พร้อมเพย์", "1,880.50", "ผู้ตรวจสอบ"):
            self.assertIn(text, html)

    def test_goods_slips_print_the_internal_code_first(self):
        """收货单 / 领料单编码列：内部编码 → Express 编码 → 系统编码（用户 10-29 批复）。"""
        self.assertEqual(C.goods_code({"internal_code": "EX-1", "express_code": "E1", "code": "P-1"}), "EX-1")
        self.assertEqual(C.goods_code({"internal_code": "", "express_code": "E1", "code": "P-1"}), "E1")
        self.assertEqual(C.goods_code({"code": "P-1"}), "P-1")
        self.assertEqual(C.goods_code(None), "")

    def count(self, mode, rows_):
        return render("stock_count", company=COMPANY, number="STC-1", date="26/10/2026", remarks="", fonts_css="",
                      mode=mode, title="count_sheet" if mode == "sheet" else "count_result", warehouse="คลังหลัก",
                      count_title="ต.ค.", item_total=len(rows_), counted_total=0, difference_total=0,
                      pages=C.pages(rows_, C.COUNT_ROWS_PER_PAGE), page_count=1)

    def test_count_sheet_is_blind_and_the_result_shows_book_counted_difference(self):
        sheet = self.count("sheet", [{"code": "P1", "name": "สินค้า", "unit": "ชิ้น", "location": "A-01"}])
        self.assertNotIn("Book Qty", sheet)  # 盲盘：点数表不印账面数（§12-5）
        self.assertIn("ใบตรวจนับสินค้า", sheet)
        self.assertIn("A4 portrait", sheet)
        result = self.count("result", [{"code": "P1", "name": "สินค้า", "unit": "ชิ้น", "location": "A-01", "book": "6",
                                        "counted": "4", "difference": "-2"}])
        for text in ("ผลการตรวจนับ", "Book Qty", "Counted", "Difference", ">-2<"):
            self.assertIn(text, result)
        self.assertEqual(self.count("sheet", [{"code": f"P{i}"} for i in range(30)]).count('class="pp-page'), 2)


@unittest.skipUnless(jinja2, "jinja2 not installed (runs in the candidate checks on the production image)")
class PrintLanguage(unittest.TestCase):
    """12-22 用户定：内部单据跟打印人的界面语言走，下面小字英文；对外的单固定泰文 + 英文。"""

    THAI = re.compile("[\u0e00-\u0e7f]+")
    PLAIN = {"company": {**COMPANY, "name": "ACME", "address": "1 Road", "branch": {"head": True}, "tax_id": "0105"}, "number": "N-1",
             "date": "22/12/2026", "remarks": "note", "void": True, "currency": "THB", "page_count": 1, "warehouse": "Main"}
    LINES = [{"code": "P1", "name": "Pipe", "unit": "pc", "qty": "1", "price": "1.00", "amount": "1.00"}]

    def internal(self, lang):
        shift = {"kind": "shift", "title": "shift", "void": False, "opened": "o", "closed": "c", "cashier": "k", "counts": {"sales": 3, "refunds": 1},
                 "totals": [{"key": key, "value": "1"} for key in ("sales", "refunds", "net")],
                 "methods": [{"method": key, "value": "1"} for key in ("cash", "promptpay", "card", "transfer", "bank", "cheque", "other", "coupon")],
                 "cash": [{"key": key, "value": "1"} for key in ("opening_float", "expected_cash", "counted_cash", "difference")],
                 "balances": [{"method": "transfer", "expected": "1", "counted": "1", "difference": "0"}]}
        ctx = {**self.PLAIN, **({"lang": lang} if lang else {})}
        yield "issue", render("goods_issue", **ctx, pages=C.pages(self.LINES), purpose=C.issue_purpose("damage", "x"))
        yield "receipt", render("goods_receipt", **ctx, pages=C.pages(self.LINES), warehouse_check=C.warehouse_check(False, "B"),
                                supplier={"code": "S1", "name": "S", "address": "", "phone": "", "email": "", "tax_id": ""})
        for mode, title in (("sheet", "count_sheet"), ("result", "count_result"), ("check", "count_check")):
            yield title, render("stock_count", **ctx, mode=mode, title=title, count_title="Oct", item_total=1, counted_total=1,
                                difference_total=0, pages=C.pages(self.LINES, C.COUNT_ROWS_PER_PAGE))
        for branch in ({"head": True}, {"no": "00002"}):
            yield "shift", render("thermal", **{**ctx, **shift, "company": {**ctx["company"], "branch": branch}})

    def test_internal_slips_print_in_the_language_of_who_prints_them(self):
        titles = {"zh": {"issue": "出库单", "receipt": "入库单", "count_sheet": "盘点表", "count_result": "盘点结果", "count_check": "盘点核对表",
                         "shift": "交班小结"},
                  "ja": {"issue": "出庫伝票", "receipt": "入庫伝票", "count_sheet": "棚卸表", "count_result": "棚卸結果", "count_check": "棚卸確認表",
                         "shift": "シフト集計"},
                  "en": {"issue": "GOODS ISSUE SLIP", "receipt": "GOODS RECEIPT NOTE", "count_sheet": "STOCK COUNT SHEET",
                         "count_result": "STOCK COUNT RESULT", "count_check": "STOCK COUNT CHECK", "shift": "SHIFT SUMMARY"}}
        for lang, wanted in titles.items():
            for kind, html in self.internal(lang):
                self.assertIn(wanted[kind], html, (lang, kind))
                self.assertEqual(self.THAI.findall(html), [], (lang, kind))
                self.assertNotIn(" /  ", html)
        english = dict(self.internal("en"))
        self.assertIn("Amount (THB)", english["issue"])  # 币种跟着主文字
        self.assertEqual(english["issue"].count("GOODS ISSUE SLIP"), 1)  # 英文界面不重复小字

    def test_the_thai_slips_are_what_they_were(self):
        # 泰文界面是岳父样板那一版：给不给语言都一样，也不带别的语言的字体样式
        for (kind, plain), (_kind, thai) in zip(self.internal(None), self.internal("th")):
            self.assertEqual(plain, thai, kind)
            self.assertNotIn("WenQuanYi", thai)

    def test_every_word_has_the_other_three_languages(self):
        words = ENV.get_template("pearnly_erp_portal/printing/templates/_slip_words.html").module.SLIP_WORDS
        for thai, word in words.items():
            self.assertTrue(all(word.get(lang) for lang in ("en", "zh", "ja")), thai)
            self.assertFalse(any(self.THAI.search(word[lang]) for lang in ("en", "zh", "ja")), thai)

    def test_what_the_other_party_sees_stays_thai_and_english(self):
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/printing/context.py").read_text(encoding="utf-8")
        body = lambda name: source.split(f"def {name}(", 1)[1].split("\ndef ", 1)[0]  # noqa: E731
        for name in ("_sales", "_sale"):
            self.assertNotIn("lang", body(name), name)
        for name in ("_stock", "_stock_move", "_purchase", "_shift", "_count"):
            self.assertIn("lang=_lang()", body(name), name)


if __name__ == "__main__":
    unittest.main()
