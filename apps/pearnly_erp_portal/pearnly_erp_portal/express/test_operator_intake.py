"""ERP 代录放文件（A 批 1，ADR-027 代录完整）：`express.operator` 的 intake / uploads / target 与 ``I:<收单记录>``。

在锁定的 Frappe 运行时里跑（候选离线车道）；不连库、不识别、不写 Express：协作者全换成替身。
- 放文件：只给本人可见的公司；交对话收单（方向留空 = 先按采购读）；回包的 ``name`` 当 batch。
- 识别状态：本人、这家公司的记录；完了带出这个文件里的每张票（``I:``）。别家公司的不回。
- 资料区：本人这家公司这个月等着提交的记录以 ``I:`` 列出。
- 开始前：有定不了物料的行先停（原因写明）；其余按提交时同一份入参判 Express 要选的项；已提交的按提交出的单判。
- 交单：先用网页同一个入账函数提交（只一次），再按代录交提交出的 ERP 单据；提交失败原样回。
- 状态：没提交的算取消；提交了按那张单的写账状态。
"""
import contextlib
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import frappe

from pearnly_erp_portal.express import choices, contracts, operator
from pearnly_erp_portal.integrations import intake

LINE_HISTORY = operator._line_history   # 真的那个：:class:`Base` 里换成了没有历史


def _same(text, *args, **kwargs):
    return text


ROWS = {
    "LI-1": SimpleNamespace(name="LI-1", source="cc", sent_by="buyer@x", company="CO-1", direction="purchase",
                            status="ready", purchase=None, sales_document=None),
    "LI-9": SimpleNamespace(name="LI-9", source="cc", sent_by="other@x", company="CO-1", direction="purchase",
                            status="ready", purchase=None, sales_document=None),
}


class Base(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("pearnly_erp_portal.express.book_match.answer_book", return_value=("BK", True)))   # 答案记在哪一本名下（12-29）
        self.enterContext(patch.object(frappe, "_", _same, create=True))
        self.enterContext(patch.object(operator, "_", _same))
        # 写账判定给写不了的单补单据页同一句（`precheck._said` → `pending.known_label`）：替身里没有翻译缓存
        self.enterContext(patch("pearnly_erp_portal.express.pending._", _same))
        self.enterContext(patch.object(frappe, "session", SimpleNamespace(user="buyer@x"), create=True))
        self.enterContext(patch("pearnly_erp_portal.access.guard.has", return_value=True))
        self.enterContext(patch.object(operator, "_company_ok", side_effect=lambda user, company: company == "CO-1"))
        self.rows = {name: SimpleNamespace(**vars(row)) for name, row in ROWS.items()}
        self.db = Mock(get_value=Mock(side_effect=self.get_value), sql_list=Mock(return_value=[]))
        self.enterContext(patch.object(frappe, "db", self.db, create=True))
        self.enterContext(patch.object(frappe, "clear_messages", create=True))
        self.written = []  # 已写进 Express 的采购单（同票号的候选）
        self.enterContext(patch.object(frappe, "get_all", create=True, side_effect=lambda doctype, **kw: list(self.written)))
        self.enterContext(patch.object(frappe, "throw", side_effect=lambda message, exc=frappe.ValidationError, **kw: (_ for _ in ()).throw(exc(message))))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("External network forbidden")))
        # 收单行推荐取的这家供应商行历史（一次 SQL，`operator._line_history`）：默认没有历史
        self.enterContext(patch.object(operator, "_line_history", return_value={}))
        # 逐张交单的排队锁与看停止（`express_operator.in_turn`）要缓存与站点时间，自己的用例在 tests/test_express_operator_code_cc.py
        self.enterContext(patch("pearnly_core.express_operator.in_turn._turn", lambda company: contextlib.nullcontext()))
        self.enterContext(patch("pearnly_core.express_operator.in_turn._stop_watch", lambda batch: lambda: False))

    def get_value(self, doctype, name, fields=None, as_dict=False, **kwargs):
        if doctype == intake.DOCTYPE:
            return self.rows.get(name)
        if doctype == "Pearnly OCR Work":
            return {"status": "succeeded", "last_code": ""}
        return None


class Intake(Base):
    def test_files_go_to_chat_intake_with_no_direction(self):
        with patch.object(intake, "receive_chat", return_value={"name": "LI-1", "status": "queued"}) as receive:
            self.assertEqual(operator.intake("CO-1", "a.pdf", b"%PDF", "file_1"), {"accepted": True, "name": "LI-1", "status": "queued"})
        self.assertEqual(receive.call_args.kwargs["direction"], "")
        with self.assertRaises(frappe.PermissionError):
            operator.intake("CO-2", "a.pdf", b"%PDF", "file_1")
        self.assertEqual(operator.target("CO-1"), "express")

    def test_uploads_maps_states_and_lists_the_documents_of_the_file(self):
        records = [{"record": "LI-1", "status": "ready", "company": "CO-1", "file_hash": "h", "direction": "purchase",
                    "doc_no": "IV1", "doc_date": "2026-11-03", "party": "A"},
                   {"record": "LI-2", "status": "ready", "company": "CO-1", "file_hash": "h", "direction": "purchase",
                    "doc_no": "IV2", "doc_date": "2026-11-03", "party": "A"},
                   {"record": "LI-5", "status": "queued", "company": "CO-2", "file_hash": "x"}]
        with patch.object(intake, "chat_records", return_value=records):
            found = operator.uploads("CO-1", "2026-11", ["LI-1", "LI-5"])
        self.assertEqual(set(found), {"LI-1"})  # 别家公司的不回
        self.assertEqual(found["LI-1"]["state"], "done")
        self.assertEqual([d["doc_id"] for d in found["LI-1"]["documents"]], ["I:LI-1", "I:LI-2"])

    def test_uploads_tell_reading_ready_confirmed_rejected_and_failed_apart(self):
        """12-04 拼车：引导卡上拒绝了的收单（rejected）原来落成「排队中」，CC 说「还在排队识别」。识别中 / 排队中照实说；识别完的
        这张文件里：等着录的（ready）、已提交的（confirmed，不在等）、拒绝了的（不在等、标已拒绝）；失败照旧带原因。同 Cowork。"""
        records = [{"record": "LI-1", "status": "ready", "company": "CO-1", "file_hash": "h", "direction": "purchase",
                    "doc_no": "IV1", "doc_date": "2026-12-03", "party": "A"},
                   {"record": "LI-2", "status": "confirmed", "company": "CO-1", "file_hash": "h", "direction": "purchase",
                    "doc_no": "IV2", "doc_date": "2026-12-03", "party": "A"},
                   {"record": "LI-3", "status": "rejected", "company": "CO-1", "file_hash": "h", "direction": "purchase",
                    "doc_no": "IV3", "doc_date": "2026-12-03", "party": "A"},
                   {"record": "LI-6", "status": "queued", "company": "CO-1", "file_hash": "r"},
                   {"record": "LI-7", "status": "queued", "company": "CO-1", "file_hash": "q"},
                   {"record": "LI-8", "status": "failed", "company": "CO-1", "file_hash": "f", "reason": "Not a document"},
                   {"record": "LI-9", "status": "rejected", "company": "CO-1", "file_hash": "j", "direction": "purchase",
                    "doc_no": "IV9", "doc_date": "2026-12-04", "party": "B"}]
        works = {"LI-6": "running", "LI-7": "queued"}

        def get_value(doctype, filters, fields=None, as_dict=False, **kwargs):
            if doctype == "Pearnly OCR Work":
                return {"status": works.get(filters["reference"], "succeeded"), "last_code": ""}
            return None

        self.db.get_value.side_effect = get_value
        with patch.object(intake, "chat_records", return_value=records):
            found = operator.uploads("CO-1", "2026-12", ["LI-1", "LI-6", "LI-7", "LI-8", "LI-9"])
        self.assertEqual({batch: found[batch]["state"] for batch in found},
                         {"LI-1": "done", "LI-6": "reading", "LI-7": "queued", "LI-8": "failed", "LI-9": "done"})
        self.assertEqual(found["LI-8"]["message"], "Not a document")
        self.assertEqual([(d["doc_id"], d["waiting"], d.get("rejected", False)) for d in found["LI-1"]["documents"]],
                         [("I:LI-1", True, False), ("I:LI-2", False, False), ("I:LI-3", False, True)])
        self.assertEqual([(d["doc_id"], d["waiting"], d.get("rejected")) for d in found["LI-9"]["documents"]],
                         [("I:LI-9", False, True)])

    def test_sources_list_every_pending_record_put_in_and_mark_other_months(self):
        # 11-10 线上压测 S5b：11 月的代录放了 25 页 8 月的票，资料只列单据日期在本月的，25 张都没出现，CC 让用户「放进系统再说」。
        # 放进来的照样列出，不是本月的带 other_month（票是几月的），由 CC 在对话里说清再问（主会话 11-10）
        rows = [{"record": "LI-1", "status": "ready", "direction": "purchase", "doc_no": "IV1", "doc_date": "2026-11-03",
                 "party": "A", "totals": {"grand_total": "107.00"}},
                {"record": "LI-3", "status": "ready", "direction": "sales", "doc_no": "S1", "doc_date": "2026-08-30"},
                {"record": "LI-4", "status": "queued", "direction": "purchase", "doc_no": "", "doc_date": ""}]
        with patch.object(frappe, "get_all", return_value=["LI-1", "LI-3", "LI-4"]), \
                patch.object(intake, "chat_records", return_value=rows):
            found = operator._intake_rows("CO-1", "2026-11-01", "2026-11-30")
        self.assertEqual([(r["doc_id"], r["total"], r.get("other_month")) for r in found],
                         [("I:LI-1", "107.00", None), ("I:LI-3", "", "2026-08")])


class Precheck(Base):
    def doc(self, lines=None, warehouse=None, is_paid=1, method="cash", direction="purchase"):
        return SimpleNamespace(name="LI-1", company="CO-1", party=None, direction=direction, is_paid=is_paid, payment_method=method,
                               line_choices=json.dumps({"lines": lines if lines is not None else [{"decided": True, "item_type": "service"}],
                                                        "warehouse": warehouse}),
                               result=json.dumps({"doc_no": "IV1", "supplier_name": "ACME", "lines": [{"description": "Paper A4"}]}))

    def test_the_erp_item_question_offers_the_allow_negative_stock_tick_only_when_writing_express(self):
        """12-18：「新建并入库」下面的「允许负库存」只给写进 Express 的公司；MR.ERP、没接账本的物料题标 ``no_negallow``（卡上不出勾选）。"""
        from pearnly_core.write_precheck import contracts as card
        from pearnly_erp_portal.integrations import line_items

        doc = self.doc(lines=[{"decided": False, "item_type": "goods", "product": None}])
        for express, flagged in ((True, False), (False, True)):
            with patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1"]), \
                    patch.object(line_items, "asks_negallow", return_value=express):
                line = [item for item in operator.intake_items("CO-1", doc, json.loads(doc.result)) if item["kind"] == "item"][0]
            self.assertEqual(bool(line.get(card.NO_NEGALLOW)), flagged)

    def test_the_card_asks_payment_undecided_lines_and_the_warehouse(self):
        doc = self.doc(lines=[{"decided": False, "item_type": "goods", "product": None}])
        with patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1", "WH-2"]):
            items = operator.intake_items("CO-1", doc, json.loads(doc.result))
        payment, line, place = items
        # 付款按「方向 + 对方」一题（几张同一对方的票合成一题）；采购没记住、票面没写：不预选（用户 12-23，盖过
        # 12-04 的兜底「现金」）
        self.assertEqual((payment["kind"], payment["subject"], payment["value"], payment["label"]),
                         ("payment", "erp-intake-pay:purchase|name:ACME", "", "ACME"))
        # 销售读不到付款条件：没记住就不预选，要人定（不再悄悄按「已付、现金」交单）
        sale = SimpleNamespace(**{**vars(doc), "direction": "sales"})
        with patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1", "WH-2"]):
            self.assertEqual(operator.intake_items("CO-1", sale, {"buyer_name": "Big C"})[0]["value"], "")
        self.assertEqual([o["code"] for o in payment["options"]][-1], operator.UNPAID)
        self.assertEqual((line["kind"], line["subject"], line["label"], line["search"], line["value"]),
                         ("item", "erp-intake:LI-1:0", "Paper A4", "own_products", ""))  # 物料题不预选（12-16 必须点一次）
        self.assertEqual((place["kind"], place["subject"], place["value"]), ("location", "erp-intake:LI-1:warehouse", ""))
        # 描述句（12-19，卡左上角 / LINE 第一行）：仓按方向问入哪个仓；付款没写的说「票面没有写明…」；物料题照旧
        self.assertEqual(place["context"], {"why": "choice.why.erp_location_in"})
        self.assertEqual(payment["context"], {"why": "choice.why.payment"})
        self.assertEqual(line["context"]["why"], "choice.why.erp_intake")
        with patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1", "WH-2"]):
            pay, *_rest, out = operator.intake_items("CO-1", sale, {"buyer_name": "Big C"})
        self.assertEqual((pay["context"], out["context"]),
                         ({"why": "choice.why.payment"}, {"why": "choice.why.erp_location_out"}))
        decided = self.doc(lines=[{"decided": True, "item_type": "goods", "product": "P-1"}], warehouse="WH-1", is_paid=0)
        face = {**json.loads(decided.result), "doc_date": "2026-10-02", "due_date": "2026-11-01"}  # 票面赊购 30 天
        items = operator.intake_items("CO-1", decided, face)
        self.assertEqual([(i["kind"], i["value"]) for i in items], [("payment", operator.UNPAID)])  # 定了的行、定了的仓不再问
        with patch("pearnly_erp_portal.express.choices.chosen", return_value="transfer"):
            self.assertEqual(operator.intake_items("CO-1", decided, face)[0]["value"], "transfer")  # 这个对方记住的优先

    def test_a_line_left_open_recommends_the_item_of_that_name(self):
        """D-271：记住的物料早被改写成另一件的行，推荐 ERP 里叫这个名称的那件。"""
        line = {"decided": False, "item_type": "goods", "product": None, "namesake": "P-RIGHT"}
        doc = self.doc(lines=[line])
        with patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1"]):
            asked = [item for item in operator.intake_items("CO-1", doc, json.loads(doc.result)) if item["kind"] == "item"][0]
        self.assertEqual([(option["code"], option.get("hint")) for option in asked["options"]][0], ("P-RIGHT", True))
        self.assertEqual(operator.line_choice("CO-1", "purchase", {}, [(0, "Paper A4", line)])[0][0], "P-RIGHT")
        self.assertEqual(operator.hinted({"namesake": ""}, {"product": "P-1"}), {"product": "P-1"})

    def test_the_item_remembered_before_can_still_be_picked(self):
        """D-271：没有可推荐的时，原来记住的那件列成普通选项，写它现在的名称、不标推荐（旧版期间正常改过名的货，免得顺手新建出重复的）。"""
        for like, listed in (("", True), ("P-RIGHT", False)):
            doc = self.doc(lines=[{"decided": False, "item_type": "goods", "product": None, "namesake": like, "was": "P-OLD"}])
            with self.subTest(like=like), patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1"]), \
                    patch.object(self.db, "get_value", side_effect=lambda doctype, name, field, *a, **k: "Paper A4 new" if doctype == "ERP Product" else None):
                asked = [item for item in operator.intake_items("CO-1", doc, json.loads(doc.result)) if item["kind"] == "item"][0]
            old = [option for option in asked["options"] if option["code"] == "P-OLD"]
            self.assertEqual(old, [{"code": "P-OLD", "ref": "", "name": "Paper A4 new"}] if listed else [])

    def test_history_does_not_recommend_an_item_that_became_another_one(self):
        """以前的单上挂的也是被改写的那件：不按历史推荐它。"""
        rows = [frappe._dict(description="Paper A4", item_type="goods", product="P-CHANGED", product_active=1),
                frappe._dict(description="Pen", item_type="goods", product="P-2", product_active=1)]
        with patch.object(frappe, "db", Mock(sql=Mock(return_value=rows))), \
                patch("pearnly_erp_portal.products.rewritten.suspects", return_value={("Paper A4", "P-CHANGED")}):
            found = LINE_HISTORY("CO-1", "purchase", {"supplier_name": "ACME"}, ["Paper A4", "Pen"])
        self.assertEqual([found[operator.line_key(name)]["product"] for name in ("Paper A4", "Pen")], ["", "P-2"])

    def test_lines_and_the_warehouse_are_preselected_by_the_shared_dispatch(self):
        """12-04 真机（运输费票「ค่าขนส่งสินค้า」）：ERP 物料题只有「新建并入库 · 推荐」和「其他」，没有「只记账」；两个仓都不推荐。
        改经共用分派 `preselect.propose`（同 Cowork 存货对照题）：品名配得上费用科目推荐「只记账」、带依据；这家以前记过的按历史；
        仓库：多仓不推荐（用户 09-24「不要默认仓」）。只标推荐、不勾选。"""
        doc = self.doc(lines=[{"decided": False, "item_type": "goods", "product": None}])
        result = {**json.loads(doc.result), "lines": [{"description": "ค่าขนส่งสินค้า"}]}
        chart = [{"code": "5340-01", "name": "ค่าขนส่ง", "type": "5"}, {"code": "1110-01", "name": "เงินสด", "type": "1"}]
        with patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1", "WH-2"]), \
                patch("pearnly_erp_portal.inventory.warehouses.main_warehouse", return_value="WH-1"), \
                patch.object(operator, "_intake_accounts", return_value=chart):
            _payment, line, place = operator.intake_items("CO-1", doc, result)
            # 12-16 用户「存货题不预选，必须点一次」：品名配得上费用科目也不推荐，「只记账」照样是可点的选项
            self.assertEqual((line["value"], line["source"]), ("", ""))
            self.assertIn(operator.RECORD_ONLY, [option["code"] for option in line["options"]])
            # 多仓不推荐默认仓（用户 09-24「不要默认仓」，主会话 12-04 定 B）；只有一个仓时预选它
            self.assertEqual((place["value"], place["source"]), ("", ""))
            with patch.object(operator, "_line_history", return_value={"ค่าขนส่งสินค้า": {"kind": "goods", "product": "P-9"}}):
                _payment, line, _place = operator.intake_items("CO-1", doc, result)
            self.assertEqual((line["value"], line["source"]), ("", ""))  # 有历史也不预选（12-16）

    def test_a_search_only_item_question_keeps_its_search_and_preselect_for_the_before_start_card(self):
        """11-20 线上代录 H3：卡里有新物料行时，物料题（只能搜，没有选项）交给开始前卡片的 needed 丢了 search 与预选，
        前端只剩「其他」打字，交回的字服务端不认（417「请求无效」）。needed 带上 search、current 与预选的说法。"""
        doc = self.doc(lines=[{"decided": False, "item_type": "goods", "product": None}])
        with patch.object(frappe, "get_doc", return_value=doc), \
                patch.object(intake, "build_payload", return_value={"company": "CO-1"}), \
                patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1", "WH-2"]), \
                patch("pearnly_erp_portal.express.precheck.collect_form", side_effect=frappe.ValidationError("x")), \
                patch.object(operator, "early_found", return_value={"items": [{"kind": "account", "subject": "revenue", "label": "", "options": []}],
                                                                          "result": {"book": {"key": "K1", "label": "2026"}}}):
            row = operator._intake_precheck("CO-1", "I:LI-1")
        # 行、仓还没定就带上写进哪本：等定了才带，同一题的键中途会变，刚点的答案对不上（12-30 复审）
        self.assertEqual(row["precheck"]["target"]["account_set"], "K1")
        # Express 那侧与行、仓无关的题跟在后面一起出（12-22）
        self.assertEqual(row["needed"][-1]["subject"], "revenue")
        self.assertEqual(row["precheck"]["items"][-1]["subject"], "revenue")
        item = next(n for n in row["needed"] if n["kind"] == "item")
        self.assertEqual((item["search"], item["current"]), ("own_products", ""))  # 物料题不预选（12-16）
        # 「新建并入库」「只记账」是固定可点的选项（同 LINE 按行问的按钮，12-04 真机），「选已有」照旧走搜索
        self.assertEqual([option["code"] for option in item["options"]], [operator.card_new(), operator.RECORD_ONLY])
        self.assertNotIn("search", next(n for n in row["needed"] if n["kind"] == "location"))
        from pearnly_erp_portal.express import cc_tools

        self.assertEqual(cc_tools.INTAKE_DOC, operator.INTAKE)  # CC 列「识别好、还没提交」的那几张用同一个单号前缀

    def test_records_of_one_party_share_one_payment_question(self):
        """11-08：24 张同一买方的票，付款问 24 遍；按「方向 + 对方税号」只问一题。"""
        result = {"buyer_name": "บมจ.บิ๊กซี", "buyer_tax_id": "0-1075-36000-63-3"}
        self.assertEqual(operator.payment_subject("sales", result), "erp-intake-pay:sales|0107536000633")
        self.assertEqual(operator.payment_subject("sales", {**result, "doc_no": "IV2"}), operator.payment_subject("sales", result))

    def test_records_whose_party_was_not_read_each_have_their_own_payment_question(self):
        """12-24 审查：几张都没读到供应商的票并成一道付款题，答一次写到每一张上。各出各的，答案只认自己那一张。"""
        from pearnly_core.write_precheck import contracts as card

        doc, asked = self.doc(lines=[{"decided": True}]), []
        doc.direction = "purchase"
        with patch("pearnly_erp_portal.express.choices.chosen", return_value=""):
            for name in ("LI-1", "LI-2"):
                doc.name = name
                asked.append({"doc_id": name, "items": [item for item in operator.intake_items("CO-1", doc, {"document_type": "tax_invoice"})
                                                        if item["kind"] == "payment"]})
        found = [item for group in card.merge(asked)["groups"] for item in group["items"]]
        self.assertEqual([item["docs"] for item in found], [["LI-1"], ["LI-2"]])
        self.assertTrue(all(operator.UNREAD_CUSTOMER in item["subject"] for item in found))

    def test_a_receipt_marked_on_credit_without_a_customer_is_not_a_cash_sale(self):
        """12-24 审查：收据印着「เงินเชื่อ」没写天数、又没读到客户：Cowork 会问，ERP 原来直接按散客现销。读到客户的收据照旧现销。"""
        from pearnly_erp_portal.integrations import intake

        face = {"document_type": "simplified_tax_invoice", "doc_no": "ES-1", "printed_credit": True}
        doc = SimpleNamespace(direction="sales", party="")
        self.assertTrue(intake.customer_missing(doc, face))
        from pearnly_erp_portal.sales import recognition

        self.assertTrue(recognition._structured({"lines": [], "document_type": "receipt", "printed_credit": True})["printed_credit"])
        self.assertEqual(operator.receipt_payment("sales", face), "")
        self.assertFalse(intake.customer_missing(doc, {**face, "printed_credit": False}))
        self.assertEqual(operator.receipt_payment("sales", {**face, "buyer_name": "Pearnly"}), "cash")

    def test_payment_written_on_the_document_is_settled_before_what_was_remembered(self):
        """12-20 真机：老客户按记住的「赊」，票面写明「ชำระโดย: เงินสด」的那张被写成 IV。票面写明的另归一类：记住的赊不盖它、不再问；
        没写明的照旧用记住的；人把写明的改掉过一次，只管这一对方写着同样付款的票。"""
        cash = {"buyer_name": "Pearnly", "buyer_tax_id": "0105531092104", "doc_no": "ES-1", "printed_payment": "cash"}
        plain = {key: value for key, value in cash.items() if key != "printed_payment"}
        memory = {operator.payment_subject("sales", plain): operator.UNPAID}
        doc = self.doc(lines=[{"decided": True}])
        doc.direction = "sales"
        with patch("pearnly_erp_portal.express.choices.chosen", side_effect=lambda company, kind, subject, book=None: memory.get(subject, "")):
            item = operator.intake_items("CO-1", doc, cash)[0]
            self.assertEqual((item["value"], item["source"]), ("cash", "face"))
            item = operator.intake_items("CO-1", doc, plain)[0]
            self.assertEqual((item["value"], item["source"]), (operator.UNPAID, "remembered"))
            for face, want in ((cash, "cash"), ({**plain, "printed_payment": "credit"}, operator.UNPAID),
                               ({**plain, "printed_payment": "cheque"}, "other"), (plain, operator.UNPAID)):  # 销售没有支票
                record = SimpleNamespace(direction="sales", result=json.dumps(face))
                self.assertEqual(operator.remembered_payment("CO-1", record), want, face)
            memory[operator.payment_subject("sales", cash)] = "transfer"
            item = operator.intake_items("CO-1", doc, cash)[0]
            self.assertEqual((item["value"], item["source"]), ("transfer", "remembered"))
        self.assertLessEqual(len(operator.payment_subject("sales", {"buyer_name": "น" * 200, "printed_payment": "cash"})), 140)

    def test_a_sales_receipt_is_a_cash_sale_and_is_not_asked(self):
        """用户 12-23：销售收据直接按现销、不问（CC 对话、代录开录前、引导直写同一个判法）；印着「未付」的照旧要人定。"""
        receipt = {"buyer_name": "Pearnly", "buyer_tax_id": "0105531092104", "doc_no": "ES-1", "document_type": "receipt"}
        doc = self.doc(lines=[{"decided": True}])
        doc.direction = "sales"
        memory = {}
        with patch("pearnly_erp_portal.express.choices.chosen", side_effect=lambda company, kind, subject, book=None: memory.get(subject, "")):
            for kept, face, value, source in (("", receipt, "cash", "face"), (operator.UNPAID, receipt, "cash", "face"), ("transfer", receipt, "transfer", "remembered"),
                                              ("", {**receipt, "document_type": "simplified_tax_invoice"}, "cash", "face"),
                                              ("", {**receipt, "printed_unpaid": True}, "", ""), ("", {**receipt, "document_type": "tax_invoice"}, "", ""),
                                              ("", {**receipt, "buyer_name": "", "buyer_tax_id": ""}, "cash", "face")):
                memory = {operator.payment_subject("sales", face): kept}
                item = operator.intake_items("CO-1", doc, face)[0]
                self.assertEqual((item["kind"], item["value"], item["source"]), ("payment", value, source), (kept, face))
                record = SimpleNamespace(direction="sales", result=json.dumps(face))
                self.assertEqual(operator.remembered_payment("CO-1", record), value, (kept, face))
            memory = {}
            self.assertEqual(operator.remembered_payment("CO-1", SimpleNamespace(direction="purchase", result=json.dumps({"supplier_name": "A", "document_type": "receipt"}))), "")

    def test_payment_is_asked_even_when_express_asks_too(self):
        """11-08 复核（管钱）：Express 那边也要人选（例如同税号几个客户）时，原来只问 Express 那几项，付款没问、交单按默认已付现金。"""
        doc = self.doc()
        legacy = {"doc_id": "I:LI-1", "state": "choose", "needed": [{"kind": "party", "subject": "sales|010", "label": "Big C"}]}
        found = {"result": {"book": {}}, "items": [], "data": None}
        with patch.object(frappe, "get_doc", return_value=doc), \
                patch.object(intake, "build_payload", return_value={"company": "CO-1"}), \
                patch("pearnly_erp_portal.express.precheck.collect_form", return_value=found), \
                patch.object(operator, "legacy_row", return_value=legacy):
            row = operator._intake_precheck("CO-1", "I:LI-1")
        self.assertEqual(row["state"], "choose")
        self.assertEqual([n["kind"] for n in row["needed"]], ["payment", "party"])

    def test_a_payment_answered_on_the_card_is_not_asked_again(self):
        """12-03 测试机2（testerp 线上代码）：开始前卡片答了付款、交回「记下」，刷新又问同一题，换答「转账」也一样——卡片永远到不了
        就绪。记住的付款已定，不再放进 needed；只有预选、没人点过的照问（11-08 管钱）。答案按卡片真实交回的形状走一遍。"""
        doc = self.doc()  # 行已定（服务）、没有仓库题：记录自己的只剩付款
        store = {}
        self.enterContext(patch("pearnly_erp_portal.express.choices.chosen",
                                side_effect=lambda company, kind, subject, book=None: store.get((company, kind, subject))))
        self.enterContext(patch("pearnly_erp_portal.express.choices.remember",
                                side_effect=lambda company, kind, subject, value, label="", book=None: store.update({(company, kind, subject): value})))
        found = {"result": {"book": {}}, "items": [], "data": None}  # Express 那边可写、没有要选的
        self.enterContext(patch.object(frappe, "get_doc", return_value=doc))
        self.enterContext(patch.object(intake, "build_payload", return_value={"company": "CO-1"}))
        self.enterContext(patch("pearnly_erp_portal.express.precheck.collect_form", return_value=found))

        first = operator._intake_precheck("CO-1", "I:LI-1")
        self.assertEqual(first["state"], "choose")  # 没人点过：照问，不预选
        need = first["needed"][0]
        self.assertEqual((need["kind"], need["subject"], need["current"]), ("payment", "erp-intake-pay:purchase|name:ACME", ""))
        for value in ("cash", "transfer"):
            # 卡片交回的（`ask-shared.docAnswers`）：{kind, subject, value, label}，值是选项编码
            rest = operator.apply_intake_answers("CO-1", "LI-1", [
                {"kind": need["kind"], "subject": need["subject"], "value": value, "label": need["label"]}])
            self.assertEqual(rest, [])
            again = operator._intake_precheck("CO-1", "I:LI-1")
            self.assertEqual(again["state"], "ready", value)
            self.assertNotIn("needed", again)
            self.assertEqual(operator.intake_items("CO-1", doc, json.loads(doc.result))[0]["value"], value)

    def test_a_slip_vat_question_is_asked_before_the_card_even_while_express_waits(self):
        """12-03 拼车 E11-B：接了 Express 的公司，判定在等电脑 / 读主档时整张不出题，「抵不抵」留到保存时只给「编辑」。这道题是收单
        自己的：Express 那边等待、写不了时照样出（推荐按这家在 Express 的历史），交判定的入参不再带 ``slip_vat``（不问两遍）；
        答过（按供应商记过）就不问，判定照常如实报等待。"""
        doc = self.doc()
        result = json.loads(doc.result)
        result.update(slip_vat={"document_type": "abb", "vat": "32.92"}, supplier_tax_id="0105551000001")
        doc.result = json.dumps(result)
        waiting = {"result": {"hold": operator.contracts.READING, "book": {}}, "items": [], "data": None}
        with patch.object(frappe, "get_doc", return_value=doc), \
                patch.object(intake, "build_payload", return_value={"company": "CO-1", "slip_vat": {"vat": "32.92"}}), \
                patch("pearnly_erp_portal.express.precheck.collect_form", return_value=waiting) as collect, \
                patch("pearnly_erp_portal.express.choices.chosen", return_value=""), \
                patch("pearnly_erp_portal.express.choices.slip_suggestion", return_value="claim"), \
                patch.object(operator.push, "linked", return_value=True):
            row = operator._intake_precheck("CO-1", "I:LI-1")
            self.assertNotIn("slip_vat", collect.call_args.args[1])
            check = row["precheck"]
            self.assertEqual(check["state"], "check")
            vat = next(item for item in check["items"] if item["kind"] == "vat")
            self.assertEqual((vat["value"], vat["source"], vat["subject"]), ("claim", "history", "purchase|0105551000001"))
            self.assertEqual(vat["context"]["why"], "choice.why.vat")  # 描述句同共用写账规则的 vat 题（12-19）
            with patch("pearnly_erp_portal.express.choices.chosen", return_value="expense"):
                self.assertEqual(operator._intake_precheck("CO-1", "I:LI-1")["precheck"]["state"], "waiting")

    def test_ready_records_are_judged_on_the_same_payload_the_web_form_submits(self):
        doc = self.doc()
        found = {"result": {"book": {}}, "items": [{"kind": "account", "subject": "x"}], "data": None}
        with patch.object(frappe, "get_doc", return_value=doc), \
                patch.object(intake, "build_payload", return_value={"company": "CO-1", "doc_no": "IV1"}) as payload, \
                patch("pearnly_erp_portal.express.precheck.collect_form", return_value=found) as collect:
            row = operator._intake_precheck("CO-1", "I:LI-1")
        payload.assert_called_once_with(doc)
        self.assertEqual(collect.call_args.args[:2], ("Purchase Document", {"company": "CO-1", "doc_no": "IV1", "intake": "LI-1"}))
        self.assertEqual((row["precheck"]["state"], row["precheck"]["ref"], row["precheck"]["party"]), ("check", "IV1", "ACME"))
        self.assertEqual([i["kind"] for i in row["precheck"]["items"]], ["payment", "account"])  # 收单记录的项在前

    def test_a_record_whose_amounts_cannot_be_computed_is_unwritable_alone_not_the_whole_batch(self):
        # 12-14 拼车补验 P5：一张数量 0 的待录单（网页同一算法算不出，`entry._calculate` 包成 ValidationError）让这家公司所有代录
        # 确定都「失败 · 值无效」：只这一张写不了（数据有误）；算得出的照旧往外抛（别的原因不吞）
        doc = self.doc()
        bad = patch("pearnly_erp_portal.express.precheck.collect_form", side_effect=frappe.ValidationError("Invalid value"))
        payload = patch.object(intake, "build_payload", return_value={"company": "CO-1"})
        with patch.object(frappe, "get_doc", return_value=doc), bad, payload, patch.object(intake, "totals", return_value={}):
            row = operator._intake_precheck("CO-1", "I:LI-1")
        self.assertEqual((row["state"], row["reason"]), ("blocked", operator.isolate.READ_FAILED))
        self.assertNotIn("precheck", row)   # 写账判定按 ``reason`` 报写不了（`intake_view`）
        with patch.object(frappe, "get_doc", return_value=doc), bad, payload, \
                patch.object(intake, "totals", return_value={"grand_total": "107.00"}), self.assertRaises(frappe.ValidationError):
            operator._intake_precheck("CO-1", "I:LI-1")

    def test_a_ticket_already_entered_in_express_is_marked_written_and_skipped_unless_entered_again(self):
        # 11-08 生产（Cowork）：代录等着的票被直写写进了真账；ERP 收单记录同样认：同票号、同供应商税号、同金额、已写进 Express
        doc = self.doc()
        self.written = [SimpleNamespace(name="PO-3", supplier_tax_id=" 0105 ", grand_total="107.00", ledger_docnum="RR-9",
                                        ledger_state="written", ledger_reason="")]
        result = json.loads(doc.result)
        result.update(doc_no="IV1", supplier_tax_id="0105")
        doc.result = json.dumps(result)
        with patch.object(frappe, "get_doc", return_value=doc), \
                patch.object(intake, "totals", return_value={"grand_total": 107}):
            row = operator._intake_precheck("CO-1", "I:LI-1")
            self.assertEqual((row["state"], row["docnum"], row["twin"]), ("written", "RR-9", "PO-3"))
            with patch.object(frappe.db, "get_value", side_effect=lambda doctype, name, field=None, **kw:
                              doc.result if field == "result" else self.get_value(doctype, name, field, **kw)), \
                    patch.object(intake, "submit_chat") as chat, patch.object(operator.push, "release_operator"), \
                    patch.object(operator.push, "send", return_value={"status": "queued"}):
                skipped = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
                self.assertEqual(skipped, [{"doc_id": "I:LI-1", "status": "written", "reason": "RR-9"}])
                chat.assert_not_called()
                with patch.object(operator, "_submit_intake", return_value={"doc_id": "I:LI-1", "status": "queued"}) as sub:
                    operator.submit("CO-1", ["I:LI-1"], {"task": "T1", "again": ["I:LI-1"]}, "PC-1")
                sub.assert_called_once()  # 人勾了「再写一次」的照交
            self.written[0].grand_total = "108.00"  # 金额不同：不是同一张
            self.assertEqual(operator.written_twin("CO-1", "purchase", result, lambda: 107), {})
            self.assertEqual(operator.written_twin("CO-1", "sales", result, lambda: 108), {})  # 销售单不判

    def test_the_same_ticket_still_queued_or_unknown_is_asked_about_too(self):
        # D-209：前一张还在排队（含等电脑）、结果不明时，原来只认已写成的，后一张直接写出第二张；停下等人选的不算
        result = {"doc_no": "IV1", "supplier_tax_id": "0105"}
        other = SimpleNamespace(name="PO-3", supplier_tax_id="0105", grand_total="107.00", ledger_docnum="", ledger_state="queued", ledger_reason="")
        seen = []

        def listed(doctype, filters=None, **kw):
            seen.append(filters)
            return [other] if other.ledger_state in filters["ledger_state"][1] else []

        with patch.object(frappe, "get_all", side_effect=listed):
            for state, reason, said in (("queued", "", "already_queued"), ("held", contracts.NO_WRITER, "already_queued"),
                                        ("held", contracts.LOST, "last_write_result_unknown"), ("held", "choice_needed", None)):
                other.ledger_state, other.ledger_reason = state, reason
                self.assertEqual(operator.written_twin("CO-1", "purchase", result, lambda: 107).get("reason"), said)
        self.assertEqual(seen[1]["status"], operator.push.ready(operator.push.PURCHASE))   # 作废了的不会再写，不算

    def test_a_bill_already_made_is_checked_against_its_twin_too(self):
        # 独立审查（D-209）：已经是采购单的从不查，停着的那张再交时写出第二张；它自己不算，点了再写一次的不查
        own = SimpleNamespace(name="PO-1", supplier_tax_id="0105", grand_total="107.00", ledger_docnum="", ledger_state="queued", ledger_reason="")
        twin = SimpleNamespace(name="PO-3", supplier_tax_id="0105", grand_total="107.00", ledger_docnum="RR-9", ledger_state="written", ledger_reason="")
        listed = lambda doctype, filters=None, **kw: [row for row in (own, twin) if row.ledger_state in filters.get("ledger_state", ("", ()))[1]]  # noqa: E731
        face = SimpleNamespace(doc_no="IV1", supplier_tax_id="0105", grand_total="107.00")
        face.get = lambda key, default=None: getattr(face, key, default)
        with patch.object(frappe, "get_all", side_effect=listed), patch.object(operator, "_target", return_value=(operator.push.PURCHASE, "PO-1")), \
                patch.object(self.db, "get_value", side_effect=lambda doctype, name, field=None, **kw: face if isinstance(field, list) else None), \
                patch.object(operator, "_limit", return_value=False), patch.object(operator.push, "recheck_operator", return_value=None), \
                patch.object(operator.push, "release_operator"), patch.object(operator.push, "claim_task"), patch.object(operator.push, "queue"), \
                patch.object(operator.push, "send", return_value={"status": "queued"}) as send:
            self.assertEqual(operator.written("CO-1", ["P:PO-1"]), [{"doc_id": "P:PO-1", "ref": "IV1", "docnum": "RR-9"}])
            [out] = operator.submit("CO-1", ["P:PO-1"], {"task": "T1"}, "PC-1")
            self.assertEqual((out["status"], out["reason"]), ("written", "RR-9"))
            send.assert_not_called()
            operator.submit("CO-1", ["P:PO-1"], {"task": "T1", "again": ["P:PO-1"]}, "PC-1")
            send.assert_called_once()
            with patch.object(operator, "_bills_of", return_value=["PO-3"]):   # 人同意另写的那张不算
                operator.submit("CO-1", ["P:PO-1"], {"task": "T1", "mates": {"P:PO-1": ["P:PO-3"]}}, "PC-1")
                # 补问卡出题与交单同一个判据
                self.assertEqual(operator.written("CO-1", ["P:PO-1"], {"P:PO-1": ["P:PO-3"]}), [])
            self.assertEqual(send.call_count, 2)
            twin.ledger_state = "detached"   # 没有另一张了：它自己排着不算
            self.assertEqual(operator.written("CO-1", ["P:PO-1"]), [])

    def test_answers_kept_on_the_record_survive_a_change_of_account_set(self):
        # D-211：交到一半换了账套，对原来那本答的丢掉；付款、各行物料、仓库、小票税额写在收单记录上，与哪本账套无关，照用
        from pearnly_erp_portal.express import choices

        kept = [{"kind": "item", "subject": operator.INTAKE_SUBJECT + "LI-1:0", "value": "A"}, {"kind": "payment", "subject": operator.INTAKE_PAY + "x", "value": "cash"},
                {"kind": choices.SLIP_VAT, "subject": "y", "value": "1"}]
        given = [*kept, {"kind": "account", "subject": "z", "value": "5100"}, {"kind": "item", "subject": operator.INTAKE_SUBJECT + "LI-2:0", "value": "B"}]
        seen = []
        with patch.object(operator, "_moved", return_value=True), patch.object(operator, "_intake_twin", return_value={}), \
                patch.object(operator, "_submit_intake", side_effect=lambda company, doc_id, answers=None, task="": seen.append(answers) or {"doc_id": doc_id, "status": "failed"}):
            operator.submit("CO-1", [operator.INTAKE + ":LI-1"], {"task": "T1", "book": "A"}, "PC-1", {operator.INTAKE + ":LI-1": given})
        self.assertEqual(seen, [kept])
        self.assertEqual(operator._of_the_record("P:PO-1", given), [])

    def test_two_records_of_the_same_ticket_are_named_alike(self):
        # D-209：同一批里两张相同的票由共用层照这个键认；合计只算票号有重的
        def record(name, number, purchase=None):
            return SimpleNamespace(name=name, purchase=purchase, status="ready",
                                   result=json.dumps({"doc_no": number, "supplier_tax_id": "0105"}))

        records = [record("A", "IV1"), record("B", "IV1"), record("C", "IV2"), record("D", "IV1", "PO-9"), record("E", "IV1")]
        bills = [SimpleNamespace(name=name, doc_no="IV1", supplier_tax_id="0105", grand_total="107.00") for name in ("PO-1", "PO-9")]
        totals = Mock(side_effect=lambda doc, result: {"grand_total": {"A": 107, "B": 108}[doc.name]} if doc.name != "E" else (_ for _ in ()).throw(ValueError("x")))
        with patch.object(frappe, "get_all", side_effect=lambda doctype, **kw: bills if doctype == operator.push.PURCHASE else records), \
                patch.object(frappe, "get_doc", side_effect=lambda doctype, name: SimpleNamespace(name=name)), patch.object(intake, "totals", totals):
            found = operator.tickets("CO-1", ["I:A", "I:B", "I:C", "I:D", "I:E", "P:PO-1", "S:SO-1"])
        self.assertEqual(sorted(found), ["I:A", "I:B", "I:D", "P:PO-1"])   # 已提交的按那张单据认；算不出合计的认不出
        self.assertEqual({found[key]["key"] for key in ("I:A", "I:D", "P:PO-1")}, {found["I:A"]["key"]})
        self.assertEqual((found["I:D"]["doc"], found["P:PO-1"]["doc"]), ("PO-9", "PO-1"))
        self.assertNotEqual(found["I:A"]["key"], found["I:B"]["key"])

    def test_other_peoples_records_are_not_permitted(self):
        self.assertEqual(operator._intake_precheck("CO-1", "I:LI-9")["reason"], "not_permitted")
        self.assertEqual(operator._intake_precheck("CO-2", "I:LI-1")["reason"], "not_permitted")

    def test_line_records_are_judged_but_not_handed_to_the_operator(self):
        """11-19 LINE 出卡前问完：写账判定也认 LINE 收单的记录（本人、这家公司的），代录（预检、交单）仍只认对话来的。"""
        self.rows["LI-7"] = SimpleNamespace(name="LI-7", source="line", sent_by="buyer@x", company="CO-1", direction="purchase",
                                            status="ready", purchase=None, sales_document=None)
        self.rows["LI-8"] = SimpleNamespace(**{**vars(self.rows["LI-7"]), "name": "LI-8", "sent_by": "other@x"})
        self.assertEqual(operator.judged_intake("CO-1", "I:LI-7").name, "LI-7")
        self.assertEqual(operator.judged_intake("CO-1", "I:LI-1").name, "LI-1")
        self.assertIsNone(operator.judged_intake("CO-1", "I:LI-8"))   # 别人发的
        self.assertIsNone(operator.judged_intake("CO-2", "I:LI-7"))   # 别家公司
        self.assertIsNone(operator._intake("CO-1", "I:LI-7"))         # 代录不认
        self.assertEqual(operator._intake_precheck("CO-1", "I:LI-7")["reason"], "not_permitted")

    def test_a_line_record_s_payment_was_chosen_before_upload_and_is_not_asked(self):
        doc = SimpleNamespace(**{**vars(self.doc(is_paid=0, method="")), "source": "line"})
        payment, = operator.intake_items("CO-1", doc, json.loads(doc.result))
        self.assertEqual((payment["value"], payment["source"]), (operator.UNPAID, "remembered"))

    def test_without_express_a_line_record_asks_only_its_own_items(self):
        from pearnly_erp_portal.express import precheck

        row = SimpleNamespace(name="LI-7", source="line", sent_by="buyer@x", company="CO-1", direction="purchase",
                              status="ready", purchase=None, sales_document=None)
        doc = SimpleNamespace(**{**vars(self.doc(lines=[{"decided": False, "item_type": "goods", "product": None}])),
                                 "source": "line"})
        with patch.object(frappe, "get_doc", return_value=doc, create=True), \
                patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1", "WH-2"]):
            view = operator.intake_own_view("CO-1", "I:LI-7", row)
        self.assertEqual((view["state"], view["ref"]), ("check", "IV1"))
        self.assertEqual([(item["kind"], item["source"]) for item in view["items"]],
                         [("payment", "remembered"), ("item", ""), ("location", "")])  # 物料题不预选（12-16）
        row.status = "cancelled"
        self.assertEqual(operator.intake_own_view("CO-1", "I:LI-7", row)["state"], "not_writable")
        # 写账判定：没接 Express 时按「账本 + 对话方式」判、不按来源（11-24）：直写（和 LINE 卡片）给这一份，LINE 的与 CC 对话放进来的
        # 同一判据；代录对话里没有账本可写，报未连接
        modes = {"operator": False}
        with patch.object(precheck, "_company_ok", return_value=True), \
                patch.object(precheck.push, "enabled", return_value=False), \
                patch.object(precheck.mrerp_push, "handles", return_value=False), \
                patch.object(precheck, "_operator_conversation", side_effect=lambda record=None: modes["operator"]), \
                patch.object(precheck, "_collection", return_value=SimpleNamespace(
                    mine=lambda doc_id: False, check=lambda company, ids: {"documents": []})), \
                patch.object(precheck, "target_of", side_effect=lambda company, doc_id: (precheck.INTAKE, row)), \
                patch.object(operator, "intake_own_view", return_value={"doc_id": "I:LI-7", "state": "check", "items": []}):
            for source in ("line", "cc"):
                row.source = source
                self.assertEqual(precheck.check("CO-1", ["I:LI-7"])["documents"], [{"doc_id": "I:LI-7", "state": "check", "items": []}],
                                 source)
            modes["operator"] = True
            self.assertEqual(precheck.check("CO-1", ["I:LI-7"])["documents"][0]["reason"], precheck.contracts.DISCONNECTED)

    def test_on_mr_erp_a_line_record_also_asks_what_mr_erp_needs_with_the_same_judgment(self):
        """11-19：MR.ERP 公司的 LINE 收单记录出卡前也问 MR.ERP 导入前要人定的（同已存单据 `precheck.mrerp_needed`），账套按票面日期选。"""
        from pearnly_erp_portal.express import precheck

        row = SimpleNamespace(name="LI-7", source="line", sent_by="buyer@x", company="CO-1", direction="sales",
                              status="ready", purchase=None, sales_document=None)
        own = {"doc_id": "I:LI-7", "ref": "IV1", "direction": "sales", "state": "check",
               "items": [{"kind": "payment", "subject": "p", "source": "remembered", "value": "cash"}]}
        menu = {"kind": "mrerp_menu", "subject": "sales", "label": "sales", "value": "", "source": "",
                "options": [{"code": "IV", "name": ""}, {"code": "CS", "name": ""}]}
        self.rows["LI-7"] = SimpleNamespace(**vars(row), line_choices=None, result=json.dumps({"doc_date": "2026-11-18"}))
        frappe.db.get_value.side_effect = lambda doctype, name, fields=None, **kw: (
            json.dumps({"doc_date": "2026-11-18"}) if (doctype, fields) == (intake.DOCTYPE, "result") else None)
        picks, bodies, reading = [], [], {}
        unit = {"kind": "unit", "subject": "sales|x|mug", "label": "Mug", "value": "", "source": "", "options": [{"code": "BOX", "name": ""}]}
        book = {"book": {"key": "B1"}, "reason": "", "options": [], "subject": ""}
        with patch.object(operator, "intake_own_view", return_value=own), \
                patch("pearnly_erp_portal.mrerp.push.picked_for", side_effect=lambda company, day: picks.append(day) or book), \
                patch.object(operator, "intake_mrerp_body", side_effect=lambda company, doc: (bodies.append(doc.name), "receipt")), \
                patch.object(precheck, "assumed", return_value=[]), \
                patch.object(precheck, "mrerp_reading", side_effect=lambda company, doctype, picked: dict(reading)), \
                patch.object(frappe, "get_doc", side_effect=lambda doctype, name: self.rows[name]), \
                patch.object(precheck, "mrerp_needed", side_effect=lambda company, doctype, picked, body, kind: [menu, unit]
                             if (doctype, picked, kind) == (precheck.push.SALES, book, "receipt") else None):
            reading.update(state="waiting", reason="collection.mrerp_reading", wait="reading")  # 还没读到过：先读，不出题（D-301）
            unread = operator.intake_mrerp_view("CO-1", "I:LI-7", row)
            self.assertEqual((unread["state"], "items" in unread, picks, bodies), ("waiting", False, ["2026-11-18"], []))
            reading.clear()
            picks.clear()
            view = operator.intake_mrerp_view("CO-1", "I:LI-7", row)
            self.assertEqual(view["target"]["account_set"], "B1")   # 同已存单据：带上写进哪本（12-30）
            # 12-23：哪件 ERP 物料还没答时不问单位；卡上点了「新建」（还没交的暂答）当场出单位题，物料题标成源题
            line = {"kind": "item", "subject": "erp-intake:LI-7:0", "label": "Mug", "source": "", "value": ""}
            own = {**own, "items": [line]}
            with patch.object(operator, "intake_own_view", return_value=own):
                waiting = operator.intake_mrerp_view("CO-1", "I:LI-7", row)
                with patch.object(precheck, "assumed", return_value=[{"kind": "item", "subject": line["subject"], "value": "__new__"}]), \
                        patch.object(operator, "assume_on", return_value=(None, {("item", line["subject"])}, set())) as assume:
                    answered = operator.intake_mrerp_view("CO-1", "I:LI-7", row)
            # 12-24 D-97：收单自己在问这一行按哪个单位记，MR.ERP 的单位题先不出；按暂答定了还换不过去的才接着问
            scoped = []
            ours = {"kind": "unit", "subject": "erp-intake:LI-7:0:unit", "label": "Mug", "source": "", "value": ""}
            with patch.object(operator, "intake_own_view", return_value={**own, "items": [ours]}):
                single = operator.intake_mrerp_view("CO-1", "I:LI-7", row)
                with patch.object(precheck, "assumed", return_value=[{"kind": "unit", "subject": ours["subject"], "value": "per:12"}]), \
                        patch.object(operator, "assume_on", return_value=({"unit": {"own|unit|P": "per:12", unit["subject"]: "per:12"}}, {("unit", ours["subject"])}, set())), \
                        patch.object(choices, "assuming", side_effect=lambda company, values: scoped.append(values) or contextlib.nullcontext()), \
                        patch.object(operator, "_units_after", return_value=[]):
                    follow = operator.intake_mrerp_view("CO-1", "I:LI-7", row)
        self.assertEqual(scoped, [{"unit": {"own|unit|P": "per:12"}}])  # MR.ERP 那道的暂答不当成记住的：答了还留在卡上，才交得出去
        self.assertEqual([item["subject"] for item in single["items"]], [ours["subject"], "sales"])
        self.assertTrue(single["items"][0]["drives"])
        self.assertEqual([item["subject"] for item in follow["items"]], [ours["subject"], "sales", unit["subject"]])
        # 已提交成 ERP 单（写入时停在要选、卡片转回出题，12-24 D-70）：按那张单判，不回「写不了」
        done = SimpleNamespace(**{**vars(row), "status": "confirmed", "sales_document": "SI-1"})
        with patch.object(precheck, "mrerp_view", side_effect=lambda doc_id, doctype, name: {"doc_id": doc_id, "state": "check", "of": (doctype, name)}):
            lookup, frappe.db.get_value.side_effect = frappe.db.get_value.side_effect, lambda *args, **kw: "submitted"
            again = operator.intake_mrerp_view("CO-1", "I:LI-7", done)
            frappe.db.get_value.side_effect = lambda *args, **kw: "void"
            voided = operator.intake_mrerp_view("CO-1", "I:LI-7", done)
            frappe.db.get_value.side_effect = lookup
        self.assertEqual(voided["state"], "not_writable")   # 单子已作废：不当成能写
        self.assertEqual((again["doc_id"], again["state"], again["of"]), ("I:LI-7", "check", (precheck.push.SALES, "SI-1")))
        self.assertEqual([item["kind"] for item in waiting["items"]], ["item", "mrerp_menu"])
        self.assertEqual([item["kind"] for item in answered["items"]], ["item", "mrerp_menu", "unit"])
        self.assertTrue(answered["items"][0]["drives"] and assume.called)
        self.assertEqual(set(picks), {"2026-11-18"})
        self.assertEqual([item["kind"] for item in view["items"]], ["payment", "mrerp_menu", "unit"])
        with patch.object(operator, "intake_own_view", return_value=own), \
                patch("pearnly_erp_portal.mrerp.push.picked_for", return_value={**book, "reason": precheck.contracts.NO_BOOK}):
            self.assertEqual(operator.intake_mrerp_view("CO-1", "I:LI-7", row)["state"], "not_writable")  # 同已存单据
        # 记答：记录自己的写回记录，MR.ERP 那几项按同已存单据的记法、同一本账套记
        saved = []
        answers = [{"kind": "payment", "subject": "erp-intake-pay:sales|1", "value": "cash"},
                   {"kind": "mrerp_menu", "subject": "sales", "value": "IV"}]
        with patch.object(operator, "apply_intake_answers", return_value=answers[1:]) as written, \
                patch("pearnly_erp_portal.mrerp.push.picked_for", return_value=book), \
                patch.object(precheck, "save_mrerp", side_effect=lambda company, doctype, given, seen, name=None, picked=None, body=None:
                             saved.append((doctype, given, name, picked)) or 1), \
                patch.object(frappe, "get_doc", side_effect=lambda doctype, name: self.rows[name]), \
                patch.object(operator, "intake_mrerp_body", return_value=(None, None)), \
                patch.object(precheck, "mrerp_needed", return_value=[menu]) as asks:
            self.assertEqual(operator.remember_intake_mrerp("CO-1", row, answers), 1)
            # 旧卡上两道单位题都答了：收单那道写回后 MR.ERP 不再问的那条跳过，不整批拒；本来就没问过的照旧交给核值那步拒
            both = [{"kind": "unit", "subject": "erp-intake:LI-7:0:unit", "value": "per:12"}, {"kind": "unit", "subject": unit["subject"], "value": "per:12"},
                    {"kind": "unit", "subject": "sales|x|other", "value": "per:12"}]
            written.return_value, asks.side_effect = both[1:], [[menu, unit], [menu]]
            self.assertEqual(operator.remember_intake_mrerp("CO-1", row, both), 1)
            self.assertEqual(saved.pop()[1], both[2:])
            written.reset_mock()
            written.return_value, asks.side_effect = answers[1:], None
            saved.clear()
            self.assertEqual(operator.remember_intake_mrerp("CO-1", row, answers), 1)
        written.assert_called_once_with("CO-1", "LI-7", answers)
        self.assertEqual(saved, [(precheck.push.SALES, answers[1:], None, book)])
        # 写账判定与记答在 MR.ERP 公司走这一支：LINE 收单的、直写对话放进来的同一判据（11-24：原来 CC 对话放进来的一律报
        # express.disconnected，ERP 直写 · MR.ERP 写不进）；代录对话里报「不支持」（代录写的是 Express），不报未连接这种错原因
        modes = {"operator": False}
        with patch.object(precheck, "_company_ok", return_value=True), \
                patch.object(precheck.push, "enabled", return_value=False), \
                patch.object(precheck.mrerp_push, "handles", return_value=True), \
                patch.object(precheck, "_operator_conversation", side_effect=lambda record=None: modes["operator"]), \
                patch.object(precheck, "_collection", return_value=SimpleNamespace(
                    mine=lambda doc_id: False, check=lambda company, ids: {"documents": []})), \
                patch.object(precheck, "target_of", side_effect=lambda company, doc_id: (precheck.INTAKE, row)), \
                patch.object(operator, "intake_mrerp_view", return_value={"doc_id": "I:LI-7", "state": "check", "items": []}), \
                patch.object(operator, "remember_intake", return_value=1) as plain, \
                patch.object(operator, "remember_intake_mrerp", return_value=1) as remembered:
            for source in ("line", "cc"):
                row.source = source
                self.assertEqual(precheck.check("CO-1", ["I:LI-7"])["documents"], [{"doc_id": "I:LI-7", "state": "check", "items": []}],
                                 source)
                self.assertEqual(precheck.remember("CO-1", {"I:LI-7": answers}), {"saved": 1})
            self.assertEqual(remembered.call_count, 2)
            modes["operator"] = True
            self.assertEqual(precheck.check("CO-1", ["I:LI-7"])["documents"],
                             [{"doc_id": "I:LI-7", "state": "not_writable", "reason": precheck.OPERATOR_MRERP}])
            plain.assert_not_called()
        self.assertEqual(remembered.call_args.args[:3], ("CO-1", row, answers))


class Answers(Base):
    def setUp(self):
        super().setUp()
        self.saved = {}
        self.db.set_value.side_effect = lambda doctype, name, values: self.saved.update(values)
        self.db.exists.side_effect = lambda doctype, name: name == "P-1"
        self.doc = SimpleNamespace(name="LI-1", direction="purchase", result=json.dumps({"supplier_name": "ACME"}),
                                   line_choices=json.dumps({"lines": [{"decided": False, "item_type": "goods"},
                                                                      {"decided": False, "item_type": "goods"}], "warehouse": None}))
        self.remembered = []
        self.enterContext(patch("pearnly_erp_portal.express.choices.remember",
                                side_effect=lambda *args, **more: self.remembered.append(args)))
        self.enterContext(patch.object(frappe, "get_doc", return_value=self.doc))
        self.enterContext(patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1"]))

    def test_answers_are_written_back_and_express_answers_pass_through(self):
        express = {"kind": "account", "subject": "Paper", "value": "53-01"}
        rest = operator.apply_intake_answers("CO-1", "LI-1", [
            {"kind": "payment", "subject": "erp-intake-pay:purchase|name:ACME", "value": operator.UNPAID, "label": "ACME"},
            {"kind": "item", "subject": "erp-intake:LI-1:0", "value": "P-1"},
            {"kind": "item", "subject": "erp-intake:LI-1:1", "value": operator.RECORD_ONLY},
            {"kind": "location", "subject": "erp-intake:LI-1:warehouse", "value": "WH-1"}, express])
        self.assertEqual(rest, [express])
        self.assertEqual(self.saved["is_paid"], 0)
        self.assertTrue(json.loads(self.saved["line_choices"])["payment_decided"])
        # 按对方记住，同一对方下一张预选它
        self.assertEqual(self.remembered, [("CO-1", operator.PAYMENT_KIND, "erp-intake-pay:purchase|name:ACME", operator.UNPAID, "ACME")])
        chosen = json.loads(self.saved["line_choices"])
        self.assertEqual([(l["item_type"], l["product"], l["decided"]) for l in chosen["lines"]],
                         [("goods", "P-1", True), ("service", None, True)])
        self.assertEqual(chosen["warehouse"], "WH-1")

    def test_an_erp_item_answer_also_settles_the_express_item_of_the_same_line(self):
        """评估 12-10 第 13 节 ④（答一次两份都写）：「ERP 物料」答了「新建并入库」/「只记账」，同一行账本那边的存货对照记忆一并写上
        （键同共用写账规则 `choices.item_subject`），之后账本那边不再问同一行；写入计划交来的预选（``remember`` 为假）不记。"""
        from pearnly_core.express_rules.push import choices as rules

        self.doc = SimpleNamespace(name="LI-1", company="CO-1", party=None, sent_by="buyer@x", direction="purchase",
                                   result=json.dumps({"supplier_name": "ACME", "supplier_tax_id": "0105555000011",
                                                      "lines": [{"description": "Paper A4"}, {"description": "Freight"}]}),
                                   line_choices=json.dumps({"lines": [{"decided": False, "item_type": "goods"},
                                                                      {"decided": False, "item_type": "goods"}],
                                                            "warehouse": "WH-1"}))
        self.enterContext(patch.object(frappe, "get_doc", return_value=self.doc))
        operator.apply_intake_answers("CO-1", "LI-1", [
            {"kind": "item", "subject": "erp-intake:LI-1:0", "value": operator.card_new()},
            {"kind": "item", "subject": "erp-intake:LI-1:1", "value": operator.RECORD_ONLY}])
        items = [(args[1], args[2], args[3]) for args in self.remembered if args[1] == "item"]
        self.assertEqual(items, [("item", rules.item_subject("purchase", "0105555000011", "ACME", "Paper A4"), rules.NEW),
                                 ("item", rules.item_subject("purchase", "0105555000011", "ACME", "Freight"), rules.EXPENSE)])
        self.remembered.clear()
        operator.apply_intake_answers("CO-1", "LI-1", [
            {"kind": "item", "subject": "erp-intake:LI-1:0", "value": operator.card_new(), "remember": False}])
        self.assertEqual([args for args in self.remembered if args[1] == "item"], [])

    def test_the_allow_negative_stock_tick_of_a_new_line_is_written_to_the_line_and_the_express_memory(self):
        """12-17：「新建并入库」下面那个勾选随这一行交来（``negallow`` Y / N）：写进收单行选择，同时记进 Express 物料记忆（同存货题
        归类键）；没答新建的行带它整批拒。"""
        from pearnly_core.express_rules.push import choices as rules

        self.doc = SimpleNamespace(name="LI-1", company="CO-1", party=None, sent_by="buyer@x", direction="purchase",
                                   result=json.dumps({"supplier_name": "ACME", "supplier_tax_id": "0105555000011",
                                                      "lines": [{"description": "Paper A4"}]}),
                                   line_choices=json.dumps({"lines": [{"decided": False, "item_type": "goods"}], "warehouse": "WH-1"}))
        self.enterContext(patch.object(frappe, "get_doc", return_value=self.doc))
        from pearnly_erp_portal.integrations import line_items

        express = {"CO-1": True}
        self.enterContext(patch.object(line_items, "asks_negallow", side_effect=lambda company: express.get(company, False)))
        operator.apply_intake_answers("CO-1", "LI-1", [
            {"kind": "item", "subject": "erp-intake:LI-1:0", "value": operator.card_new()},
            {"kind": "negallow", "subject": "erp-intake:LI-1:0", "value": "Y"}])
        self.assertEqual(json.loads(self.saved["line_choices"])["lines"][0]["negallow"], "Y")
        ticks = [(args[1], args[2], args[3]) for args in self.remembered if args[1] == "negallow"]
        self.assertEqual(ticks, [("negallow", rules.item_subject("purchase", "0105555000011", "ACME", "Paper A4"), "Y")])
        self.doc.line_choices = json.dumps({"lines": [{"decided": False, "item_type": "goods"}], "warehouse": "WH-1"})
        with self.assertRaises(frappe.ValidationError):
            operator.apply_intake_answers("CO-1", "LI-1", [
                {"kind": "item", "subject": "erp-intake:LI-1:0", "value": operator.RECORD_ONLY},
                {"kind": "negallow", "subject": "erp-intake:LI-1:0", "value": "Y"}])
        # 12-18：不写 Express 的公司（MR.ERP、没接账本）物料上没有这一项：带它整批拒
        express["CO-1"] = False
        self.doc.line_choices = json.dumps({"lines": [{"decided": False, "item_type": "goods"}], "warehouse": "WH-1"})
        with self.assertRaises(frappe.ValidationError):
            operator.apply_intake_answers("CO-1", "LI-1", [
                {"kind": "item", "subject": "erp-intake:LI-1:0", "value": operator.card_new()},
                {"kind": "negallow", "subject": "erp-intake:LI-1:0", "value": "Y"}])

    def test_the_express_item_question_of_a_line_still_asked_as_erp_item_waits(self):
        asked = [{"kind": "item", "subject": "erp-intake:LI-1:0", "label": "Paper  A4"}]
        express = [{"kind": "item", "subject": "purchase|0105555000011|papera4", "label": "Paper A4"},
                   {"kind": "item", "subject": "purchase|0105555000011|ink", "label": "Ink"},
                   {"kind": "account", "subject": "purchase|0105555000011", "label": "ACME"}]
        self.assertEqual([item["label"] for item in operator.same_line_once(asked, express)], ["Ink", "ACME"])
        # 新物料的单位跟着那一行的物料题一起先不出（12-22）；按暂答已定成新建的照出
        paper, ink = express[0]["subject"], express[1]["subject"]
        units = [{"kind": "unit", "subject": subject, "label": "unit", "when": {"kind": "item", "subject": subject, "value": "__new__"}}
                 for subject in (paper, ink)]
        self.assertEqual([item["subject"] for item in operator.same_line_once(asked, [*express, *units]) if item["kind"] == "unit"], [ink])
        told = operator.same_line_once(asked, [*express, *units], {"item": {paper: "__new__"}})
        self.assertEqual([item["subject"] for item in told if item["kind"] == "unit"], [paper, ink])

    def test_a_remembered_warehouse_of_the_stock_lines_is_used_when_none_was_chosen(self):
        """评估 12-10 第 15 节：入库行都记过同一个仓（同一对方同一品名上次的仓）→ 照用，不再问；有一行没记过 / 各行不同 → 照问。"""
        from pearnly_erp_portal.integrations import line_items

        doc = SimpleNamespace(name="LI-1", company="CO-1", party=None, direction="purchase",
                              result=json.dumps({"supplier_name": "ACME", "lines": [{"description": "A"}, {"description": "B"}]}))
        value = {"lines": [{"item_type": "goods", "decided": True}, {"item_type": "service", "decided": True}], "warehouse": None}
        with patch("pearnly_erp_portal.products.line_memory.remembered_warehouse", return_value="WH-2"):
            line_items.place(doc, value)
        self.assertEqual(value["warehouse"], "WH-2")
        value = {"lines": [{"item_type": "goods", "decided": True}, {"item_type": "goods", "decided": True}], "warehouse": None}
        with patch("pearnly_erp_portal.products.line_memory.remembered_warehouse", side_effect=["WH-2", "WH-3"]):
            line_items.place(doc, value)
        self.assertIsNone(value["warehouse"])

    def test_a_submitted_stock_line_remembers_its_warehouse_and_a_service_line_does_not(self):
        from pearnly_erp_portal.products import line_memory

        stored = {}
        self.db.exists.side_effect = lambda doctype, name: True
        self.db.set_value.side_effect = lambda doctype, name, values, **kw: stored.update({values["item_name"]: values})
        line_memory.learn("CO-1", "purchase", "0105555000011", "ACME", [
            {"description": "Paper A4", "item_type": "goods", "product": "P-1", "warehouse": "WH-2"},
            {"description": "Freight", "item_type": "service", "warehouse": "WH-2"}], "PE-1")
        self.assertEqual((stored["Paper A4"]["warehouse"], stored["Freight"]["warehouse"]), ("WH-2", None))

    def test_values_not_offered_are_refused(self):
        for answer in ({"kind": "payment", "subject": "erp-intake-pay:purchase|name:ACME", "value": "bitcoin"},
                       {"kind": "item", "subject": "erp-intake:LI-1:0", "value": "P-unknown"},
                       {"kind": "item", "subject": "erp-intake:LI-1:7", "value": "P-1"},
                       {"kind": "location", "subject": "erp-intake:LI-1:warehouse", "value": "WH-elsewhere"}):
            with self.assertRaises(frappe.ValidationError):
                operator.apply_intake_answers("CO-1", "LI-1", [answer])

    def test_search_lists_own_products_with_new_and_record_only_first(self):
        rows = [{"name": "P-1", "code": "A1", "product_name": "Paper"}]
        with patch("pearnly_erp_portal.products.service.list_products", return_value=rows), \
                patch("pearnly_erp_portal.masters.company.acting") as acting:
            found = operator.intake_search("CO-1", "I:LI-1", "own_products", "", 0, 20)
        acting.assert_called_once_with("CO-1")
        self.assertEqual([o["code"] for o in found["options"]], [operator.card_new(), operator.RECORD_ONLY, "P-1"])
        with self.assertRaises(frappe.PermissionError):
            operator.intake_search("CO-1", "I:LI-9", "own_products")


class Submit(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(operator, "apply_intake_answers", side_effect=lambda company, name, answers: list(answers or [])))
        self.choices = {"lines": [{"decided": True}], "payment_decided": True}
        self.db.get_value.side_effect = self.record
        # 单位还没定的那几张（`operator.unit_left`，读整份记录与物料）：默认都定了
        self.unit_open = False
        self.enterContext(patch.object(operator, "unit_left", side_effect=lambda company, doc: self.unit_open))
        self.enterContext(patch.object(frappe, "get_doc", side_effect=lambda doctype, name=None, **kw: SimpleNamespace(name=name), create=True))

    def record(self, doctype, name, fields=None, as_dict=False, **kw):
        if isinstance(fields, list) and "line_choices" in fields:
            return SimpleNamespace(line_choices=json.dumps(self.choices), direction="sales",
                                   result=json.dumps({"buyer_name": "Big C", "buyer_tax_id": "0107536000633"}))
        if fields == "line_choices":  # settle_payment 写回前加锁重读的那一列
            return json.dumps(self.choices)
        return self.get_value(doctype, name, fields, as_dict)

    def test_unanswered_lines_hold_the_record(self):
        self.choices = {"lines": [{"decided": False}], "payment_decided": True}
        with patch.object(intake, "submit_chat") as chat:
            results = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
        self.assertEqual(results, [{"doc_id": "I:LI-1", "status": "failed", "reason": operator.UNDECIDED_LINES_TEXT}])
        chat.assert_not_called()

    def test_a_unit_that_is_not_settled_stops_as_a_choice_instead_of_failing_on_submit(self):
        """D-106：同一批前一张刚建出的物料，单位和这张写的不一样：停在要人选（对话里当场出补问卡），不拿去撞「单位未定义」。"""
        self.unit_open = True
        with patch.object(intake, "submit_chat") as chat:
            results = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
        self.assertEqual(results, [{"doc_id": "I:LI-1", "status": "failed", "reason": "choice_needed:unit"}])
        chat.assert_not_called()

    def test_payment_nobody_chose_holds_the_record_instead_of_paid_cash(self):
        """11-08 复核（管钱）：销售付款没人定、这个对方没记过（销售读不到付款条件）：停下要人定，不按默认「已付、现金」提交
        （赊销票会记成已付）。这个对方记住过的照记住的提交。"""
        self.choices = {"lines": [{"decided": True}]}
        with patch.object(intake, "submit_chat") as chat, \
                patch("pearnly_erp_portal.express.choices.chosen", return_value=""):
            results = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
        self.assertEqual(results, [{"doc_id": "I:LI-1", "status": "failed", "reason": operator.NO_PAYMENT_TEXT}])
        chat.assert_not_called()
        written = []
        self.db.set_value.side_effect = lambda doctype, name, values: written.append(values)
        with patch.object(intake, "submit_chat", side_effect=frappe.ValidationError("stop here")), \
                patch("pearnly_erp_portal.express.choices.chosen", return_value=operator.UNPAID):
            operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
        # 记住的「未付」写回记录（同时记成已定）后才提交
        self.assertEqual([(values["is_paid"], json.loads(values["line_choices"])["payment_decided"]) for values in written],
                         [(0, True)])

    def test_payment_written_on_the_document_is_written_without_asking(self):
        self.choices = {"lines": [{"decided": True}]}
        self.db.get_value.side_effect = lambda doctype, name, fields=None, as_dict=False, **kw: (
            SimpleNamespace(line_choices=json.dumps(self.choices), direction="sales",
                            result=json.dumps({"buyer_name": "Pearnly", "buyer_tax_id": "0105531092104", "printed_payment": "cash"}))
            if isinstance(fields, list) and "line_choices" in fields else self.record(doctype, name, fields, as_dict))
        written = []
        self.db.set_value.side_effect = lambda doctype, name, values: written.append(values)
        with patch.object(intake, "submit_chat", side_effect=frappe.ValidationError("stop here")), \
                patch("pearnly_erp_portal.express.choices.chosen", return_value=""):
            operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
        self.assertEqual([(values["is_paid"], values["payment_method"]) for values in written], [(1, "cash")])

    def test_a_purchase_preselect_nobody_clicked_is_not_written(self):
        """主会话 11-16「卡上没点过的预选不生效」：采购按票面能推出预选（没有到期日 = 已付、现金），但没人点过、这个对方也没记过：
        这一张留下要人定，不再按预选提交（直写、代录同一个判法 `settle_payment`）。"""
        self.choices = {"lines": [{"decided": True}]}
        self.db.get_value.side_effect = lambda doctype, name, fields=None, as_dict=False, **kw: (
            SimpleNamespace(line_choices=json.dumps(self.choices), direction="purchase",
                            result=json.dumps({"supplier_name": "ISUZU", "doc_date": "2026-11-01"}))
            if isinstance(fields, list) and "line_choices" in fields else self.get_value(doctype, name, fields, as_dict))
        with patch.object(intake, "submit_chat") as chat, \
                patch("pearnly_erp_portal.express.choices.chosen", return_value=""):
            results = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
        self.assertEqual(results, [{"doc_id": "I:LI-1", "status": "failed", "reason": operator.NO_PAYMENT_TEXT}])
        chat.assert_not_called()

    def test_submitted_once_then_handed_to_the_operator(self):
        def submit_chat(name):
            self.rows[name].purchase, self.rows[name].status = "PO-7", "confirmed"
            return {"name": "PO-7"}

        with patch.object(intake, "submit_chat", side_effect=submit_chat) as chat, \
                patch.object(operator.push, "release_operator"), \
                patch.object(operator.push, "send", return_value={"status": "queued"}) as send, \
                patch.object(operator, "_remember") as remember:
            express = [{"kind": "account", "subject": "Paper", "value": "53-01"}]
            results = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1", {"I:LI-1": express})
            operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
        remember.assert_called_once_with("CO-1", "Purchase Document", "PO-7", express)  # Express 的项记到提交出的单据上
        self.assertEqual(results, [{"doc_id": "I:LI-1", "status": "queued", "reason": ""}])
        self.assertEqual(chat.call_count, 1)  # 第二次已提交过，不再提交
        self.assertEqual(send.call_args.args[:2], ("Purchase Document", "PO-7"))

    def test_a_lock_wait_while_handing_in_waits_for_the_next_round_instead_of_failing_the_batch(self):
        """12-03 取号等锁 ⑥：建单取号或交单撞上等锁超时（1205）/ 冲突：这一张照「等电脑」排着（每分钟那一轮叫醒任务再交），
        不报错、不连累同批后面几张；开始前卡片答的（行选择、付款）在建单前已落库，叫醒再交不带答案也不丢。"""
        from pearnly_core.express_operator.tasks import WAITING_FOR_CC

        timeout = type("QueryTimeoutError", (Exception,), {})
        frappe.QueryTimeoutError = timeout
        self.addCleanup(delattr, frappe, "QueryTimeoutError")
        commits = []
        with patch.object(intake, "submit_chat", side_effect=timeout("Lock wait timeout exceeded")), \
                patch.object(frappe.db, "commit", side_effect=lambda: commits.append(1)):
            results = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
        self.assertEqual(results, [{"doc_id": "I:LI-1", "status": WAITING_FOR_CC, "reason": ""}])
        self.assertTrue(commits)  # 建单之前答案已落库

        def submit_chat(name):
            self.rows[name].purchase, self.rows[name].status = "PO-7", "confirmed"
            return {"name": "PO-7"}

        with patch.object(intake, "submit_chat", side_effect=submit_chat), \
                patch.object(operator.push, "release_operator"), patch.object(operator.push, "claim_task"), \
                patch.object(operator.push, "send", side_effect=timeout("Lock wait timeout exceeded")):
            results = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
        self.assertEqual(results, [{"doc_id": "I:LI-1", "status": WAITING_FOR_CC, "reason": ""}])

    def test_a_refused_submission_comes_back_as_failed(self):
        with patch.object(intake, "submit_chat", side_effect=frappe.ValidationError("Supplier is required")):
            results = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
        self.assertEqual(results, [{"doc_id": "I:LI-1", "status": "failed", "reason": "Supplier is required"}])

    def test_status_of_records(self):
        with patch.object(intake, "chat_records", return_value=[{"record": "LI-1", "doc_no": "IV-9", "party": "ISUZU"}]):
            row = operator.status("CO-1", ["I:LI-1"])[0]
        # 没提交：单号、对方按识别出的（CC 重启后页面写成「单号 · 对方」，同 Cowork）
        self.assertEqual((row["state"], row["ref"], row["party"]), ("cancelled", "IV-9", "ISUZU"))
        self.rows["LI-1"].purchase = "PO-7"
        self.db.get_value.side_effect = lambda doctype, name, fields=None, as_dict=False, **kw: (
            self.rows.get(name) if doctype == intake.DOCTYPE else
            SimpleNamespace(ledger_state=operator.contracts.WRITTEN, ledger_docnum="RR001", ledger_reason="", ledger_job="J1",
                            system_no="PE-7", supplier_name="ISUZU"))
        row = operator.status("CO-1", ["I:LI-1"])[0]
        self.assertEqual((row["state"], row["docnum"], row["ref"], row["party"]), ("saved", "RR001", "PE-7", "ISUZU"))
        # 代录保存途中停住：未完成的单多显示 Express 里留下的半截单号（写账件回执 meta.operator.partial），只加单号
        meta = '{"operator": {"partial": {"docnum": "RR0000045", "missing": ["total"]}}}'
        self.db.get_value.side_effect = lambda doctype, name, fields=None, as_dict=False, **kw: (
            self.rows.get(name) if doctype == intake.DOCTYPE else
            SimpleNamespace(ledger_state=operator.contracts.HELD, ledger_docnum="", ledger_reason="partial_saved",
                            ledger_job="J2", system_no="PE-7", supplier_name="ISUZU"))
        jobs = [SimpleNamespace(name="J2", status="manual", meta_json=meta)]
        with patch.object(frappe, "get_all", create=True, side_effect=lambda doctype, **kw: jobs):  # 循环外一次取回
            row = operator.status("CO-1", ["I:LI-1"])[0]
        self.assertEqual((row["state"], row["docnum"], row["reason"]), ("not_done", "RR0000045", "partial_saved"))
        self.assertEqual(row["left"]["docnum"], "RR0000045")  # 停下等人的那条回执对空单头怎么说（D-19）


if __name__ == "__main__":
    unittest.main()


class AgreedPlanSettlesTheRecord(Base):
    """契约一致（11-30 云端真机 DG-TEST-2106-01）：共用契约判可写的收单记录，按写入计划交来的预选（用户同意了复述的计划，
    `assistant.write_plan.agreed_answers` = `contracts.expand(card, contracts.defaults(card))`、只用这一次）交单时，产品不能再因
    「行没定 / 付款没定」拒收。原来：行物料「新建」、付款「现金」只是预选，计划照预选判可写，开录判「部分行未选物料」整张不交。"""

    def setUp(self):
        super().setUp()
        self.record_doc = SimpleNamespace(
            name="LI-1", company="CO-1", party=None, sent_by="buyer@x", direction="purchase", source="cc", is_paid=0, payment_method="",
            line_choices=json.dumps({"lines": [{"item_type": "goods", "product": None, "decided": False, "new": False}],
                                     "warehouse": None}),
            result=json.dumps({"supplier_name": "Digital", "supplier_tax_id": "0105500000001", "doc_date": "2021-06-15",
                               "lines": [{"description": "ACER 52X"}]}))
        self.enterContext(patch.object(frappe, "get_doc", create=True, side_effect=lambda *a, **kw: self.record_doc))
        self.db.set_value.side_effect = self.set_value
        self.db.get_value.side_effect = self.record
        self.enterContext(patch("pearnly_erp_portal.express.choices.chosen", return_value=""))
        self.enterContext(patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1"]))
        self.enterContext(patch.object(frappe.db, "commit", create=True))

    def set_value(self, doctype, name, values, *args, **kwargs):
        if isinstance(values, dict) and "line_choices" in values:
            self.record_doc.line_choices = values["line_choices"]
        if isinstance(values, dict) and "is_paid" in values:
            self.record_doc.is_paid = values["is_paid"]

    def record(self, doctype, name, fields=None, as_dict=False, **kw):
        if isinstance(fields, list) and "line_choices" in fields:
            return SimpleNamespace(line_choices=self.record_doc.line_choices, direction="purchase",
                                   result=self.record_doc.result)
        if fields == "line_choices":
            return self.record_doc.line_choices
        return self.get_value(doctype, name, fields, as_dict)

    def test_the_proposals_a_plan_hands_in_settle_lines_payment_and_warehouse(self):
        from pearnly_core.write_precheck import contracts as card_contracts

        items = operator.intake_items("CO-1", self.record_doc, json.loads(self.record_doc.result))
        card = card_contracts.merge([{"doc_id": "I:LI-1", "state": "check", "items": items}])
        # 物料题（12-16）、付款题（用户 12-23）不预选：人在卡上点了「新建并入库」「现金」，其余照预选
        line, payment = (next(item for item in card_contracts.items_of(card) if item["kind"] == kind) for kind in ("item", "payment"))
        answers = [*card_contracts.defaults(card), {"key": line["key"], "value": operator.card_new()}]
        self.assertEqual(card_contracts.writable(card, answers), [])  # 付款没点：这张不写
        answers.append({"key": payment["key"], "value": "cash"})
        self.assertIn("I:LI-1", card_contracts.writable(card, answers))
        expanded, errors = card_contracts.expand(card, answers)
        self.assertEqual(errors, [])
        given = [{**row, "remember": False} for row in expanded["I:LI-1"]]  # 同写入计划交的：只用这一次
        self.assertEqual({row["kind"] for row in given}, {"payment", "item", "location"})
        with patch.object(intake, "submit_chat", side_effect=frappe.ValidationError("stop here")) as chat, \
                patch("pearnly_erp_portal.express.choices.remember") as remember:
            results = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1", {"I:LI-1": given})
        chat.assert_called_once()  # 过了「行没定 / 付款没定」两道底线，走到网页同一个入账函数
        self.assertEqual(results, [{"doc_id": "I:LI-1", "status": "failed", "reason": "stop here"}])
        remember.assert_not_called()  # 预选不按对方记住
        chosen = json.loads(self.record_doc.line_choices)
        self.assertTrue(chosen["lines"][0]["decided"] and chosen["lines"][0]["new"])
        self.assertTrue(chosen["payment_decided"])
        self.assertEqual(chosen["warehouse"], "WH-1")

    def test_a_stock_line_without_a_warehouse_on_a_multi_warehouse_company_is_held(self):
        # 12-05 真机 HP691205-009：多仓公司新物料选「新建并入库」、卡上没问仓，交单后按主仓写了。没仓不交，留下等人选仓
        from pearnly_core.write_precheck import contracts as card_contracts

        items = operator.intake_items("CO-1", self.record_doc, json.loads(self.record_doc.result))
        card = card_contracts.merge([{"doc_id": "I:LI-1", "state": "check", "items": items}])
        line = next(item for item in card_contracts.items_of(card) if item["kind"] == "item")  # 物料题不预选：人点了新建并入库
        expanded, _errors = card_contracts.expand(card, [*card_contracts.defaults(card),
                                                         {"key": line["key"], "value": operator.card_new()}])
        given = [{**row, "remember": False} for row in expanded["I:LI-1"] if row["kind"] != "location"]
        with patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1", "WH-2"]), \
                patch.object(intake, "submit_chat") as chat:
            results = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1", {"I:LI-1": given})
        self.assertEqual(results, [{"doc_id": "I:LI-1", "status": "failed", "reason": operator.NO_WAREHOUSE_TEXT}])
        chat.assert_not_called()

    def test_an_undecided_line_recommended_record_only_still_brings_the_warehouse(self):
        # 12-05 真机 R8T-1205-08：推荐只记账的未定行（行上类型记成服务）人可改选新建并入库，卡片不会为仓再出一轮：同一轮问仓
        self.record_doc.line_choices = json.dumps({"lines": [{"item_type": "service", "product": None, "decided": False,
                                                              "new": False}], "warehouse": None})
        with patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1", "WH-2"]):
            items = operator.intake_items("CO-1", self.record_doc, json.loads(self.record_doc.result))
        self.assertIn("location", [item["kind"] for item in items])
        self.record_doc.line_choices = json.dumps({"lines": [{"item_type": "service", "product": None, "decided": True,
                                                              "new": False}], "warehouse": None})
        with patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1", "WH-2"]):
            items = operator.intake_items("CO-1", self.record_doc, json.loads(self.record_doc.result))
        self.assertNotIn("location", [item["kind"] for item in items])  # 定成只记账的不问仓

    def test_without_the_agreed_proposals_the_record_is_still_held(self):
        # 没有写入计划同意过（不交预选）：照旧「行没定」留下，不悄悄按预选提交（主会话 11-16「点了才算」）
        with patch.object(intake, "submit_chat") as chat:
            results = operator.submit("CO-1", ["I:LI-1"], {"task": "T1"}, "PC-1")
        self.assertEqual(results, [{"doc_id": "I:LI-1", "status": "failed", "reason": operator.UNDECIDED_LINES_TEXT}])
        chat.assert_not_called()


class _Record(SimpleNamespace):
    """内存里的收单记录（同 Frappe 文档：``update`` 改字段）。"""

    def update(self, values):
        for field, value in values.items():
            setattr(self, field, value)


class ShownEffectIsWhatIsWritten(Base):
    """D-105（12-25 真机，第二批 97648d00f）：供应商记住的是「赊账」、票面没写付款，复核卡「会怎么写进 Express」写「现金」，写进去是赊购。
    收单记录这时还是初值「已付、现金」，记住的付款提交前（`settle_payment`）才写回记录。卡上的判定与提交后的写入必须出自同一份值：
    同一张单，卡上显示的写账件 = 提交时写回记录后拼出的写账件。三种来源：按对方记住的（赊 / 现金以外的方式）、票面写明的、人在卡上改过的。"""

    FACE = {"supplier_name": "V001 Co", "supplier_tax_id": "0105500000001", "doc_no": "BE-1", "doc_date": "2026-12-25",
            "lines": [{"description": "Paper A4"}]}

    def setUp(self):
        super().setUp()
        self.doc = None
        self.memory = {}
        self.enterContext(patch.object(frappe, "get_doc", create=True, side_effect=lambda *a, **kw: self.doc))
        self.enterContext(patch("pearnly_erp_portal.express.choices.chosen",
                                side_effect=lambda company, kind, subject, book=None: self.memory.get(subject, "")))
        self.enterContext(patch("pearnly_erp_portal.inventory.warehouses.names_of", return_value=["WH-1"]))
        self.enterContext(patch("pearnly_erp_portal.integrations.line_items.refresh", return_value=""))
        self.enterContext(patch.object(operator, "_slip_item", return_value=[]))
        # 网页同一个入参只取付款两列（其余与这件无关）；写账准备把它原样当写账件，「会怎么写进 Express」照写账件说付款
        self.enterContext(patch.object(intake, "build_payload", side_effect=lambda doc: {
            "company": doc.company, "is_paid": int(bool(doc.is_paid)), "payment_method": doc.payment_method or "cash"}))
        self.enterContext(patch("pearnly_erp_portal.express.precheck.collect_form", side_effect=self.collect))
        self.enterContext(patch("pearnly_core.express_rules.push.effect.effect", side_effect=lambda payload, names: dict(payload)))
        self.enterContext(patch("pearnly_erp_portal.express.facts.reported", return_value={}))
        self.db.set_value.side_effect = self.set_value

    @staticmethod
    def collect(doctype, payload, company, given=None):
        written = {"paid": payload["is_paid"], "method": payload["payment_method"] if payload["is_paid"] else ""}
        return {"result": {"payload": written, "book": {}}, "items": [], "data": {}}

    def record(self, face, chosen=None, is_paid=1, method="cash", source="cc"):
        # CC 对话放进来的票：没写明付款的先存着「已付、现金」（`integrations.intake`），不算数
        self.doc = _Record(name="LI-1", company="CO-1", party=None, sent_by="buyer@x", direction="purchase", source=source,
                                   is_paid=is_paid, payment_method=method, status="ready", purchase=None, sales_document=None,
                                   line_choices=json.dumps({"lines": [{"decided": True, "item_type": "service"}], "warehouse": None,
                                                            **(chosen or {})}),
                                   result=json.dumps(face))
        self.rows["LI-1"] = SimpleNamespace(**{key: getattr(self.doc, key) for key in (
            "name", "source", "sent_by", "company", "direction", "status", "purchase", "sales_document")})

    def get_value(self, doctype, name, fields=None, as_dict=False, **kwargs):
        if doctype == intake.DOCTYPE and fields == "line_choices":
            return self.doc.line_choices
        if doctype == intake.DOCTYPE and isinstance(fields, list) and "result" in fields:
            return self.doc
        return super().get_value(doctype, name, fields, as_dict, **kwargs)

    def set_value(self, doctype, name, values, *args, **kwargs):
        for field, value in values.items():
            setattr(self.doc, field, value)

    def shown(self, answers=()):
        with patch("pearnly_erp_portal.express.precheck.assumed", return_value=list(answers)):
            return operator._intake_precheck("CO-1", "I:LI-1", twins=False, judged=True)["precheck"].get("effect")

    def submitted(self, answers=()):
        """提交那一刻：卡上答的写回记录（同 `apply_intake_answers` 的付款一支），再 `settle_payment`，按记录拼写账件。"""
        pay = operator.payment_subject("purchase", json.loads(self.doc.result), self.doc.name)
        for answer in answers:
            if answer["kind"] == "payment" and answer["subject"] == pay:
                self.set_value(intake.DOCTYPE, "LI-1", {**operator.payment_values("purchase", answer["value"]), "line_choices": json.dumps(
                    {**json.loads(self.doc.line_choices), "payment_decided": True})})
        self.assertTrue(operator.settle_payment("CO-1", "LI-1"))
        return self.collect(operator.push.PURCHASE, intake.build_payload(self.doc), "CO-1")["result"]["payload"]

    def test_a_remembered_credit_is_shown_as_credit(self):
        self.memory = {operator.payment_subject("purchase", self.FACE): operator.UNPAID}
        self.record(self.FACE)
        shown = self.shown()
        self.assertEqual(shown, {"paid": 0, "method": ""})  # 原来：{"paid": 1, "method": "cash"}
        self.assertEqual(shown, self.submitted())
        self.assertEqual((self.doc.is_paid, json.loads(self.doc.line_choices)["payment_decided"]), (0, True))

    def test_a_remembered_method_is_shown_as_that_method(self):
        for method in ("cash", "transfer"):
            self.memory = {operator.payment_subject("purchase", self.FACE): method}
            self.record(self.FACE, is_paid=0, method="")
            shown = self.shown()
            self.assertEqual(shown, {"paid": 1, "method": method})
            self.assertEqual(shown, self.submitted())

    def test_a_payment_printed_on_the_ticket_is_shown_as_printed(self):
        face = {**self.FACE, "printed_payment": "credit"}
        self.memory = {}
        self.record(face)
        shown = self.shown()
        self.assertEqual(shown, {"paid": 0, "method": ""})
        self.assertEqual(shown, self.submitted())

    def test_a_payment_the_person_changed_on_the_card_wins_over_the_remembered_one(self):
        self.memory = {operator.payment_subject("purchase", self.FACE): operator.UNPAID}
        self.record(self.FACE)
        answers = [{"kind": "payment", "subject": operator.payment_subject("purchase", self.FACE, "LI-1"), "value": "transfer"}]
        shown = self.shown(answers)
        self.assertEqual(shown, {"paid": 1, "method": "transfer"})
        self.assertEqual(shown, self.submitted(answers))

    def test_judging_does_not_touch_the_record(self):
        self.memory = {operator.payment_subject("purchase", self.FACE): operator.UNPAID}
        self.record(self.FACE)
        self.shown()
        self.assertEqual((self.doc.is_paid, self.doc.payment_method), (1, "cash"))  # 判定只在副本上套，记录照旧
        self.assertNotIn("payment_decided", json.loads(self.doc.line_choices))
        self.db.set_value.assert_not_called()

    def test_a_line_record_keeps_what_was_chosen_in_line(self):
        # LINE 收单：付款上传前在 LINE 里选过（`intake_items` 当已定），记住的不盖它；卡上与提交同一个判法
        self.memory = {operator.payment_subject("purchase", self.FACE): operator.UNPAID}
        self.record(self.FACE, is_paid=1, method="transfer", source=operator.SOURCE_LINE)
        self.assertEqual(operator.pending_payment("CO-1", self.doc), {})
        self.assertTrue(operator.settle_payment("CO-1", "LI-1", self.doc))
        self.assertEqual((self.doc.is_paid, self.doc.payment_method), (1, "transfer"))


    def test_a_remembered_value_this_direction_cannot_write_is_left_undecided(self):
        # 判定不因记忆里的旧值整张报「请求无效」：当没定，提交照旧要人定（不写回）
        self.record(self.FACE)
        with patch.object(operator, "remembered_payment", return_value="cheque-old"):
            self.assertEqual(operator.pending_payment("CO-1", self.doc), {})
            self.assertFalse(operator.settle_payment("CO-1", "LI-1", self.doc))
        self.db.set_value.assert_not_called()
