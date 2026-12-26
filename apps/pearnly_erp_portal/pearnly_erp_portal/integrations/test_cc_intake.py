"""ERP CC 对话收单（盘点 2026-11-08 P0-2，`integrations.intake` 的 receive_chat / run_chat / chat_records / submit_chat）。

在锁定的 Frappe 运行时里跑（候选离线车道）；不连库、不识别、不发 LINE：协作者全换成替身。
- 收件：要选采购 / 销售、要开单权、公司只认本人可用的；同一个人同一个请求键回原来那条（不重复识别、不重复收费），上次失败的才重来；
  记录来源 cc、按票面对方、默认已付现金（同网页默认）；交共用识别队列（``erp.cc_intake``），队列满落失败。
- 识别：只认对话来的、还在排队的；失败落定失败带原因；成功几张票各一条待提交记录、每行预选物料，计费请求号按记录固定；不回 LINE。
- 提交：只认本人对话来的待提交记录，用网页同一个入账函数（请求号按记录固定，同一张只入一次），来源记 cc；已提交的回原单。
"""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import frappe

from pearnly_erp_portal.integrations import intake


def _same(text, *args, **kwargs):
    return text


class Doc(SimpleNamespace):
    def get(self, key, default=None):
        return getattr(self, key, default)

    def insert(self, **kwargs):
        self.name = self.name if getattr(self, "name", None) else "LI-00001"
        return self

    def reload(self):
        return self

    def save(self, **kwargs):
        return self


class Base(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(frappe, "_", _same, create=True))
        self.enterContext(patch.object(intake, "_", _same))
        self.enterContext(patch.object(frappe, "session", SimpleNamespace(user="buyer@x"), create=True))
        self.enterContext(patch.object(frappe, "local", SimpleNamespace(lang="th"), create=True))
        self.db = Mock(**{"get_value.return_value": None})
        self.enterContext(patch.object(frappe, "db", self.db, create=True))
        self.enterContext(patch.object(frappe, "throw", side_effect=self.reject))
        self.enterContext(patch.object(frappe, "set_user", lambda user: setattr(frappe.session, "user", user)))
        self.require = self.enterContext(patch("pearnly_erp_portal.access.guard.require"))
        self.capabilities = {"purchase.write", "sales.write"}
        self.enterContext(patch("pearnly_erp_portal.access.guard.has", side_effect=lambda capability, user=None: capability in self.capabilities))
        self.enterContext(patch("pearnly_erp_portal.masters.company.document_company", side_effect=lambda company, user=None: company or "CO-1"))
        self.enterContext(patch("pearnly_core.line.reply_or_push", side_effect=AssertionError("no LINE from the chat")))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("External network forbidden")))
        self.drops = []
        self.enterContext(patch.object(intake, "_drop", side_effect=lambda doc, status, reason="": self.drops.append((doc.name, status, reason))))
        # 识别任务的检查点（④ #12，`execution.work.checkpoint`）按一份 Work 存在内存里；记结果整笔重来（`conflicts.retried`）的
        # 两路原生提示在替身里没有 frappe.local.flags
        self.checkpoints = {}
        self.enterContext(patch("pearnly_core.execution.work.checkpoint", side_effect=self._checkpoint))
        self.enterContext(patch("pearnly_core.transaction.conflicts._error_message", return_value=None))
        self.enterContext(patch("pearnly_core.transaction.conflicts._drop_messages"))
        self.enterContext(patch("pearnly_core.transaction.conflicts.time.sleep"))

    def _checkpoint(self, key, state=None, body=None):
        if state is None:
            return self.checkpoints.get(key)
        self.checkpoints[key] = {"state": state, "body": body}
        return self.checkpoints[key]

    @staticmethod
    def reject(message, exception=frappe.ValidationError, **kwargs):
        raise exception(message)


class Receive(Base):
    def setUp(self):
        super().setUp()
        self.inserted = []

        def get_doc(values):
            doc = Doc(**values)
            self.inserted.append(doc)
            return doc

        self.enterContext(patch.object(frappe, "get_doc", side_effect=get_doc))
        self.enterContext(patch.object(intake, "_store", return_value=SimpleNamespace(file_url="/private/files/a.pdf", name="F-1")))
        self.submit = self.enterContext(patch("pearnly_core.execution.work.submit"))
        self.enterContext(patch.object(intake, "now", return_value="2026-11-08 15:00:00"))
        self.touched = self.enterContext(patch.object(intake, "touch"))

    def receive(self, **overrides):
        values = dict(company="CO-1", direction="purchase", filename="bill.pdf", content=b"%PDF", request_key="assistant:file_1",
                      session_id="sesn_1")
        values.update(overrides)
        return intake.receive_chat(**values)

    def test_a_new_attachment_is_queued_as_a_chat_record(self):
        self.assertEqual(self.receive(), {"name": "LI-00001", "status": intake.QUEUED})
        doc = self.inserted[0]
        self.assertEqual((doc.source, doc.session_id, doc.request_key, doc.sent_by, doc.company),
                         ("cc", "sesn_1", "assistant:file_1", "buyer@x", "CO-1"))
        self.assertEqual((doc.party, doc.is_paid, doc.payment_method, doc.media_type), ("@doc", 1, "cash", "pdf"))
        self.require.assert_called_with("purchase.write")
        self.submit.assert_called_once_with("erp.cc_intake", "LI-00001", {"intake": "LI-00001"}, "buyer@x")

    def test_a_file_without_the_conversation_company_is_not_read_or_charged(self):
        # 12-03 #2：不按站点当前公司兜底（原来照常识别扣费，还可能收进别的公司）
        with self.assertRaises(frappe.ValidationError):
            self.receive(company="")
        self.assertEqual(self.inserted, [])
        self.submit.assert_not_called()

    def test_the_same_attachment_is_not_recognised_or_charged_twice(self):
        self.db.get_value.return_value = SimpleNamespace(name="LI-00007", status=intake.READY)
        self.assertEqual(self.receive(), {"name": "LI-00007", "status": intake.READY, "reused": True})
        self.touched.assert_called_once_with("LI-00007", idle_days=1)  # 又交来也算动过，原图的 180 天重新算
        self.assertEqual(self.inserted, [])
        self.submit.assert_not_called()
        self.db.get_value.return_value = SimpleNamespace(name="LI-00007", status=intake.FAILED)
        self.assertEqual(self.receive()["status"], intake.QUEUED)  # 上次失败的才重来
        self.db.get_value.return_value = SimpleNamespace(name="LI-00007", status=intake.REJECTED)
        self.assertEqual(self.receive()["status"], intake.QUEUED)  # 卡上拒绝过的同一份再交：照常识别（同失败）

    def test_no_direction_reads_as_purchase_first_and_a_full_queue_fails_the_record(self):
        self.receive(direction="")
        self.assertEqual((self.inserted[-1].direction, self.inserted[-1].direction_guessed), ("purchase", 1))
        self.capabilities = {"sales.write"}
        self.receive(direction="", request_key="assistant:file_2")
        self.assertEqual((self.inserted[-1].direction, self.inserted[-1].direction_guessed), ("sales", 0))  # 只能开销售单就不猜
        self.capabilities = set()
        with self.assertRaises(frappe.PermissionError):
            self.receive(direction="", request_key="assistant:file_3")
        self.capabilities = {"purchase.write", "sales.write"}
        with self.assertRaises(frappe.ValidationError):
            self.receive(direction="refund")
        from pearnly_core.execution.errors import QueueFull

        self.submit.side_effect = QueueFull()
        self.assertEqual(self.receive()["status"], intake.FAILED)
        self.assertEqual(self.drops[-1][1:], (intake.FAILED, "queue_busy"))


class Run(Base):
    def setUp(self):
        super().setUp()
        self.doc = Doc(name="LI-00001", status=intake.QUEUED, source="cc", direction="purchase", sent_by="buyer@x",
                       company="CO-1", language="th", source_file_name="F-1", result=None)
        self.enterContext(patch.object(frappe, "get_doc", return_value=self.doc))
        self.recogniser = Mock()
        self.enterContext(patch.object(intake, "_recogniser", return_value=self.recogniser))
        self.prepared = []
        self.enterContext(patch("pearnly_erp_portal.integrations.line_items.prepare",
                                side_effect=lambda doc, data, line_user_id=None: self.prepared.append((doc.name, line_user_id))))
        self.enterContext(patch.object(intake, "_sibling", side_effect=lambda doc, data: Doc(name="LI-00002")))

    def test_each_document_in_the_file_becomes_a_pending_record(self):
        self.recogniser.recognise.return_value = {"doc_no": "IV1", "additional": [{"doc_no": "IV2"}]}
        self.assertEqual(intake.run_chat("LI-00001"), {"records": ["LI-00001", "LI-00002"]})
        self.assertEqual(self.doc.status, intake.READY)
        self.assertEqual(json.loads(self.doc.result), {"doc_no": "IV1"})
        kwargs = self.recogniser.recognise.call_args.kwargs
        self.assertEqual((kwargs["billing_reference"], kwargs["company"], kwargs["prefill"]),
                         ("erp.cc_intake:LI-00001", "CO-1", False))
        self.assertEqual(self.prepared, [("LI-00001", None), ("LI-00002", None)])
        self.assertEqual(frappe.session.user, "buyer@x")

    def test_a_guessed_purchase_issued_by_this_company_is_read_again_as_sales(self):
        self.doc.direction_guessed = 1
        purchase, sales = Mock(), Mock()
        purchase.recognise.side_effect = frappe.ValidationError(intake.ISSUED_HERE)
        sales.recognise.return_value = {"doc_no": "SI1"}
        self.enterContext(patch.object(intake, "_recogniser", side_effect=lambda direction: sales if direction == "sales" else purchase))
        self.enterContext(patch.object(frappe, "clear_messages", create=True))
        self.assertEqual(intake.run_chat("LI-00001"), {"records": ["LI-00001"]})
        self.assertEqual(self.doc.direction, "sales")
        self.db.set_value.assert_any_call(intake.DOCTYPE, "LI-00001", {"direction": "sales", "direction_guessed": 0})
        self.assertEqual(sales.recognise.call_args.kwargs["billing_reference"], "erp.cc_intake:LI-00001")
        self.doc.direction, self.doc.direction_guessed, self.doc.status = "purchase", 0, intake.QUEUED
        self.checkpoints.clear()  # 另一条、另一份 Work（检查点按 Work 存）
        self.assertEqual(intake.run_chat("LI-00001"), {"failed": "recognition_failed"})  # 方向是人说的：不改读

    def test_failures_keep_the_reason_and_only_chat_records_run(self):
        self.recogniser.recognise.side_effect = frappe.ValidationError("This is not a purchase or sales document")
        self.assertEqual(intake.run_chat("LI-00001"), {"failed": "recognition_failed"})
        self.assertEqual(self.drops[-1], ("LI-00001", intake.FAILED, "This is not a purchase or sales document"))
        self.doc.source = "line"
        self.doc.status = intake.QUEUED
        self.assertEqual(intake.run_chat("LI-00001"), {"cancelled": "not_queued"})


def _stale_save():
    """Frappe 保存前比对抛的那一种 TimestampMismatchError（`conflicts._stale_save` 按 frappe/model/document.py 的 check_if_latest 认）。"""
    namespace = {"frappe": frappe}
    exec(compile("def check_if_latest():\n    raise frappe.TimestampMismatchError('modified after you opened it')\n",
                 "frappe/model/document.py", "exec"), namespace)
    namespace["check_if_latest"]()


class StaleDoc(Doc):
    """``conflicts`` 次保存先撞保存前比对，撞了退回上次存下的样子（同整笔回滚）。"""

    def __init__(self, conflicts=0, **values):
        super().__init__(**values)
        self.__dict__["_left"], self.__dict__["_kept"] = conflicts, dict(values)

    def save(self, **kwargs):
        if self._left:
            self.__dict__["_left"] -= 1
            self.__dict__.update(self._kept)
            _stale_save()
        self.__dict__["_kept"] = {k: v for k, v in self.__dict__.items() if not k.startswith("_")}
        return self


class RunConflict(Base):
    """④ #12（CC 对话收单同 LINE）：识别期间另一路改过这条，记结果撞保存前比对只重来记结果那段：识别、扣费只一次；用尽按队列稍后
    再来，重跑从检查点取回；识别期间被取消不改回。"""

    def setUp(self):
        super().setUp()
        self.calls = []
        self.recogniser = Mock()
        self.recogniser.recognise.side_effect = lambda files, **kw: self.calls.append(kw["billing_reference"]) or {"doc_no": "IV1"}
        self.enterContext(patch.object(intake, "_recogniser", return_value=self.recogniser))
        self.enterContext(patch("pearnly_erp_portal.integrations.line_items.prepare"))

    def use(self, conflicts):
        self.doc = StaleDoc(conflicts, name="LI-00001", status=intake.QUEUED, source="cc", direction="purchase",
                            sent_by="buyer@x", company="CO-1", language="th", source_file_name="F-1", result=None)
        self.locks = []
        self.enterContext(patch.object(frappe, "get_doc", side_effect=lambda *a, **kw: self.locks.append(
            kw.get("for_update", False)) or self.doc))
        return self.doc

    def test_a_stale_save_after_recognition_records_the_result_without_recognising_again(self):
        doc = self.use(1)
        self.assertEqual(intake.run_chat("LI-00001"), {"records": ["LI-00001"]})
        self.assertEqual((doc.status, json.loads(doc.result), self.calls), (intake.READY, {"doc_no": "IV1"},
                                                                             ["erp.cc_intake:LI-00001"]))
        self.assertTrue(self.locks and all(self.locks), self.locks)  # 开头判状态与记结果都加锁读

    def test_exhausted_record_defers_and_the_rerun_takes_the_checkpoint(self):
        from pearnly_core.execution.errors import Deferred
        from pearnly_core.transaction import conflicts

        doc = self.use(conflicts.ATTEMPTS)
        with self.assertRaises(Deferred):
            intake.run_chat("LI-00001")
        self.assertEqual(doc.status, intake.QUEUED)
        self.assertEqual(intake.run_chat("LI-00001"), {"records": ["LI-00001"]})
        self.assertEqual((doc.status, len(self.calls)), (intake.READY, 1))

    def test_a_record_cancelled_during_recognition_is_not_turned_back_to_ready(self):
        doc = self.use(0)

        def cancelled_meanwhile(files, **kw):
            doc.status = intake.CANCELLED
            return {"doc_no": "IV1"}

        self.recogniser.recognise.side_effect = cancelled_meanwhile
        self.assertEqual(intake.run_chat("LI-00001"), {"cancelled": "not_queued"})
        self.assertEqual((doc.status, doc.result), (intake.CANCELLED, None))


class Siblings(Base):
    """一个文件里几张票（多页 PDF）：拆出来的每张和第一张同样是对话来的那一种（A 线 11-10 实验栈 ERP 代录 24 页 PDF：拆出的 23 条
    来源落成默认的 LINE，对话资料列表只认 cc，只看到第 1 张、另 23 张跑进 LINE 收单）。请求键只归第一条（同一附件再交回原来那条）。"""

    def test_a_sibling_from_a_chat_file_stays_a_chat_record_of_the_same_conversation(self):
        made = []

        def get_doc(values):
            made.append(dict(values))
            return Doc(**values)

        self.enterContext(patch.object(frappe, "get_doc", side_effect=get_doc))
        self.enterContext(patch("pearnly_core.originals.registered.copy",
                                return_value=SimpleNamespace(file_url="/private/files/copy.pdf", name="F-2")))
        first = Doc(name="LI-00001", status=intake.READY, source=intake.SOURCE_CC, session_id="sesn_1", request_key="upl_1",
                    direction="sales", direction_guessed=1, sent_by="buyer@x", company="CO-1", language="th", source_file_name="F-1",
                    file_hash="h1", line_user_id=None)
        intake._sibling(first, {"doc_no": "IV2"})
        self.assertEqual((made[0]["source"], made[0]["session_id"]), (intake.SOURCE_CC, "sesn_1"))
        self.assertNotIn("request_key", made[0])
        self.assertEqual((made[0]["file_hash"], made[0]["company"], made[0]["direction"]), ("h1", "CO-1", "sales"))
        self.assertEqual(made[0]["direction_guessed"], first.get("direction_guessed"))
        # LINE 来的照旧是 LINE
        made.clear()
        intake._sibling(Doc(**{**vars(first), "source": intake.SOURCE_LINE, "session_id": None}), {"doc_no": "IV3"})
        self.assertEqual(made[0]["source"], intake.SOURCE_LINE)


    def test_chat_records_list_the_split_ones_but_not_an_earlier_upload_of_the_same_file(self):
        """12-14 拼车补验 P3：同一张图再传一次，结果卡多一行早已提交的旧票「待选择 · 已跳过」——兄弟记录只按指纹找，把以前那次上传也
        列进来了。兄弟 = 指纹相同且收单时刻相同（拆出的随第一条）。"""
        shared = {"status": intake.FAILED, "direction": "purchase", "company": "CO-1", "file_hash": "h1", "error": "", "result": "{}"}
        rows = {"LI-9": {**shared, "name": "LI-9", "received_at": "2026-12-14 17:00:00"},
                "LI-10": {**shared, "name": "LI-10", "received_at": "2026-12-14 17:00:00"},
                "LI-3": {**shared, "name": "LI-3", "received_at": "2026-12-14 16:30:00", "status": intake.CONFIRMED,
                         "purchase": "PD-3"}}

        def get_all(doctype, filters=None, fields=None, pluck=None, **kwargs):
            names = [name for name, row in rows.items()
                     if ("name" not in filters or filters["name"][0] != "in" or name in filters["name"][1])
                     and ("name" not in filters or filters["name"][0] != "not in" or name not in filters["name"][1])
                     and ("file_hash" not in filters or row["file_hash"] in filters["file_hash"][1])]
            return names if pluck else [frappe._dict(rows[name]) for name in names]

        self.enterContext(patch.object(frappe, "get_all", side_effect=get_all))
        self.assertEqual([row["record"] for row in intake.chat_records(["LI-9"])], ["LI-9", "LI-10"])
        # 12-22 限制整改 H3：点名几条就回几条（原来截到 50 条，代录待录清单第 51 张起悄悄漏录），一条不落、按点名的顺序
        rows.update({f"M-{n:03d}": {**shared, "name": f"M-{n:03d}", "file_hash": f"f{n}", "received_at": "2026-12-20 09:00:00"}
                     for n in range(260)})
        names = [f"M-{n:03d}" for n in range(260)]
        self.assertEqual([row["record"] for row in intake.chat_records(names)], names)
        self.assertEqual(intake.chat_records([]), [])

    def test_every_intake_field_is_either_shared_with_the_first_record_or_its_own(self):
        meta = json.loads((Path(intake.__file__).parents[1] / "pearnly_erp_portal" / "doctype" / "erp_line_intake"
                           / "erp_line_intake.json").read_text(encoding="utf-8"))
        fields = {f["fieldname"] for f in meta["fields"] if f["fieldtype"] not in ("Section Break", "Column Break", "Tab Break")}
        self.assertFalse(set(intake.SIBLING_SHARED) & set(intake.SIBLING_OWN))
        self.assertEqual(fields - set(intake.SIBLING_SHARED) - set(intake.SIBLING_OWN), set())  # 新加的栏要归一类


class Billing(unittest.TestCase):
    """主会话 11-08（A 批 1 合入前）：CC 对话 / 代录放文件的识别与网页同一个识别函数、同一套按页计费；一条收单记录只扣一次。
    同一份上传（同一个请求键：重试、刷新、重复提交）不重读不重扣（``Receive.test_the_same_attachment_is_not_recognised_or_charged_twice``）；
    另放一次同内容的文件是一次新上传，照常识别、照常扣费（用户 10-02 定，同网页与 Cowork）。"""

    def test_the_web_recognition_and_its_page_billing_are_used(self):
        from pearnly_erp_portal.purchasing import recognition as purchase
        from pearnly_erp_portal.sales import recognition as sales

        self.assertIs(intake._recogniser("purchase"), purchase)  # 网页采购页「识别」调的就是它
        self.assertIs(intake._recogniser("sales"), sales)
        for module in (purchase, sales):
            text = Path(module.__file__).read_text(encoding="utf-8")
            self.assertIn("units = billing.pages(images)", text)  # 按物理页计
            # 识别成功才报账：不是单据的在扣费前拒收
            self.assertLess(text.index("This is not a purchase or sales document"), text.index("billing.charge("))
        text = Path(purchase.__file__).read_text(encoding="utf-8")
        # 方向猜成采购、票是本公司开出的：采购那遍在扣费前拒收，改按销售读的那遍才扣（租户只付一次）
        self.assertLess(text.index("issued by this company, not a purchase document"), text.index("billing.charge("))
        source = Path(intake.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count('billing_reference=CC_OCR_KIND + ":" + doc.name'), 2)  # 两遍同一个报账号

    def test_pages_count_like_the_web(self):
        from pearnly_erp_portal.recognition import billing, inputs

        with patch.object(inputs, "pdf_page_count", return_value=3):
            self.assertEqual(billing.pages([(b"%PDF", "application/pdf"), (b"img", "image/jpeg")]), 4)

    def test_the_same_record_is_charged_once(self):
        from pearnly_core import billing_client
        from pearnly_erp_portal.recognition import billing

        with patch.object(billing_client, "charge", return_value={"ok": True}) as charge:
            billing.charge(2, "erp.cc_intake:LI-1", "ERP purchase recognition")
        # 报账号按记录固定：重试同一个号，控制面同一个 reference 只扣一次（`recognition.billing` 文件头）
        self.assertEqual(charge.call_args.kwargs["reference"], "erp.cc_intake:LI-1")
        self.assertEqual(charge.call_args.args[:3], ("erp", "pdf", 2))


class Submit(Base):
    def setUp(self):
        super().setUp()
        self.doc = Doc(name="LI-00001", status=intake.READY, source="cc", direction="purchase", sent_by="buyer@x",
                       purchase=None, sales_document=None)
        self.enterContext(patch.object(intake, "_owned", return_value=self.doc))
        self.enterContext(patch.object(intake, "build_payload", return_value={"company": "CO-1", "source": "line"}))
        self.post = self.enterContext(patch("pearnly_erp_portal.purchasing.entry.post", return_value={"name": "PO-1"}))

    def test_submits_through_the_web_entry_function_once(self):
        self.assertEqual(intake.submit_chat("LI-00001"), {"name": "PO-1"})
        payload = self.post.call_args.args[0]
        self.assertEqual(payload["source"], "cc")
        self.assertEqual(self.post.call_args.kwargs["request_id"], "cc-intake:LI-00001")
        self.assertTrue(self.post.call_args.kwargs["allow_duplicate"])
        self.doc.status, self.doc.purchase = intake.CONFIRMED, "PO-1"
        self.assertEqual(intake.submit_chat("LI-00001"), {"name": "PO-1", "duplicate": True})
        self.assertEqual(self.post.call_count, 1)

    def test_only_chat_records_that_are_ready(self):
        self.doc.source = "line"
        with self.assertRaises(frappe.PermissionError):
            intake.submit_chat("LI-00001")
        self.doc.source, self.doc.status = "cc", intake.FAILED
        with self.assertRaises(frappe.DoesNotExistError):
            intake.submit_chat("LI-00001")


class WebExtras(Base):
    """网页上传识别一页多票（12-03 用户批「每张都录」）：第 2 张起各落一条待提交记录（来源 web，同 LINE / CC 每张一条），
    原件复制登记、同批其余原件记在 ``web_files``，每行预选；提交照网页记「识别」来源。"""

    def setUp(self):
        super().setUp()
        self.made = []

        def get_doc(values):
            self.made.append(dict(values))
            return Doc(**values, name=f"LI-{len(self.made):05d}")

        self.enterContext(patch.object(frappe, "get_doc", side_effect=get_doc))
        copies = iter(range(1, 100))
        self.enterContext(patch("pearnly_core.originals.registered.copy",
                                side_effect=lambda name: SimpleNamespace(file_url=f"/private/files/{name}-c.pdf",
                                                                         name=f"{name}-C{next(copies)}")))
        self.enterContext(patch("pearnly_core.originals.registered.filename", side_effect=lambda file: f"{getattr(file, 'name', file)}.pdf"))
        self.enterContext(patch("pearnly_core.originals.registered.sha256", side_effect=lambda file: "ab" * 32))
        self.enterContext(patch.object(intake, "now", return_value="2026-12-03 10:00:00"))
        self.prepared = self.enterContext(patch.object(intake.line_items, "prepare"))
        self.filled = self.enterContext(patch("pearnly_erp_portal.purchasing.category_memory.fill"))
        self.enterContext(patch("pearnly_erp_portal.purchasing.category_memory.matched_supplier", return_value="SUP-1"))

    def test_each_extra_document_becomes_its_own_pending_record(self):
        extras = [{"doc_no": "IV2", "supplier_name": "A", "lines": []}, {"doc_no": "IV3", "supplier_name": "B", "lines": []}]
        attachments = [{"file": "F1", "kind": "bill"}, {"file": "F2", "kind": "bill"}, {"file": "N1", "kind": "other"}]
        out = intake.keep_web(direction="purchase", company="CO-1", attachments=attachments, extras=extras)
        self.assertEqual([row["doc_no"] for row in out], ["IV2", "IV3"])
        self.assertEqual([row["party"] for row in out], ["A", "B"])
        self.assertEqual({row["source"] for row in self.made}, {intake.SOURCE_WEB})
        self.assertEqual({row["status"] for row in self.made}, {intake.READY})
        self.assertEqual({(row["sent_by"], row["company"], row["direction"]) for row in self.made}, {("buyer@x", "CO-1", "purchase")})
        # 每条各自一份复制登记：第一份当源文件，其余记在 web_files；不是票据的附件不带
        self.assertTrue(self.made[0]["source_file_name"].startswith("F1-"))
        first = json.loads(self.made[0]["result"])
        self.assertEqual(len(first["web_files"]), 1)
        self.assertTrue(first["web_files"][0].startswith("F2-"))
        self.assertNotEqual(self.made[0]["source_file_name"], self.made[1]["source_file_name"])
        # 有源文件的记录必带指纹（`ERP LINE Intake.validate`；12-03 拼车 E7 #1 漏了它，24MB 四页 PDF 整次识别失败）
        self.assertEqual({row.get("file_hash") for row in self.made}, {"ab" * 32})
        self.assertEqual(self.prepared.call_count, 2)
        self.assertEqual(self.filled.call_count, 2)  # 采购：分类按记忆预填，同网页第一张
        self.require.assert_any_call("purchase.write")

    def test_the_split_ones_do_not_count_as_duplicates_of_the_first(self):
        """12-03 拼车 E7 F4：拆出来的草稿先提交，回到第一张表单提交不该被同一原件的指纹当成重复（只认网页拆出来的那几张）。"""
        with patch.object(frappe, "get_all", return_value=["SD-2"]) as found:
            self.assertEqual(intake.split_documents("sales", ["SD-1", "SD-2"]), {"SD-2"})
        self.assertEqual(found.call_args.kwargs["filters"],
                         {"source": intake.SOURCE_WEB, "direction": "sales", "sales_document": ["in", ["SD-1", "SD-2"]]})
        with patch.object(frappe, "get_all", return_value=[]) as found:
            intake.split_documents("purchase", ["PD-1"])
        self.assertEqual(found.call_args.kwargs["pluck"], "purchase")
        self.assertEqual(intake.split_documents("sales", []), set())
        for path in ("purchasing/entry.py", "sales/entry.py"):  # 两处按指纹查重都去掉拆出来的
            text = (Path(intake.__file__).resolve().parents[1] / path).read_text(encoding="utf-8")
            self.assertEqual(text.count("duplicates = _not_split(frappe.get_all("), 2, path)

    def test_nothing_extra_or_no_bill_makes_nothing(self):
        self.assertEqual(intake.keep_web(direction="sales", company="CO-1", attachments=[{"file": "F1"}], extras=[]), [])
        self.assertEqual(intake.keep_web(direction="sales", company="CO-1", attachments=[{"file": "N1", "kind": "other"}],
                                         extras=[{"doc_no": "IV2"}]), [])
        self.assertEqual(self.made, [])

    def test_a_web_record_is_submitted_as_recognised_on_the_web(self):
        doc = Doc(name="LI-00009", status=intake.READY, source=intake.SOURCE_WEB, direction="purchase", sent_by="buyer@x",
                  company="CO-1", purchase=None, sales_document=None, source_file_name="F1-C1", result="{}")
        self.enterContext(patch.object(intake, "_owned", return_value=doc))
        self.enterContext(patch("pearnly_erp_portal.purchasing.recognition.marks", return_value={"ocr_review": "[]"}))
        post = self.enterContext(patch("pearnly_erp_portal.purchasing.entry.post", return_value={"name": "PO-9"}))
        intake.submit("LI-00009", {"attachments": [{"file": "F2-C2", "kind": "bill"}]})
        payload = post.call_args.args[0]
        self.assertEqual(payload["source"], "ocr")
        self.assertEqual([row["file"] for row in payload["attachments"]], ["F1-C1", "F2-C2"])
        self.assertEqual(post.call_args.kwargs["request_id"], "line-intake:LI-00009")


if __name__ == "__main__":
    unittest.main()


class StoreUnreadable(unittest.TestCase):
    """12-03 窗口 5：坏 PDF 存原件时 Frappe 查脚本（pypdf）读坏，原来整次交文件 500；改为按读不了拒收，别的错误原样抛。"""

    def _insert_raising(self, exc):
        return SimpleNamespace(insert=Mock(side_effect=exc))

    def test_an_unreadable_pdf_is_refused_and_other_errors_pass_through(self):
        # 翻译、拒收提示要站点上下文：同本文件别的用例换成替身（拒收照原样抛 ValidationError，带那句话）
        self.enterContext(patch.object(intake, "_", _same))
        thrown = []

        def refuse(message, *args, **kwargs):
            thrown.append(message)
            raise frappe.ValidationError(message)

        self.enterContext(patch.object(frappe, "throw", side_effect=refuse))
        broken = type("PdfStreamError", (Exception,), {"__module__": "pypdf.errors"})
        with patch("pearnly_core.originals.registered.put", return_value=None), \
                patch.object(frappe, "get_doc", return_value=self._insert_raising(broken("Stream has ended unexpectedly"))):
            with self.assertRaises(frappe.ValidationError):
                intake._store(b"%PDF-1.4 broken", "bad.pdf")
        self.assertEqual(thrown, ["This file cannot be read"])
        with patch("pearnly_core.originals.registered.put", return_value=None), \
                patch.object(frappe, "get_doc", return_value=self._insert_raising(RuntimeError("disk full"))):
            with self.assertRaises(RuntimeError):
                intake._store(b"%PDF-1.4", "ok.pdf")
