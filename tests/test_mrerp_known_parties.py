"""导入 MR.ERP 前先认已有的对方档，认不出才新建（D-104，12-25）。不连库、不连网：假的列表 / 资料 / 导出。

    python3 tests/test_mrerp_known_parties.py
"""
import contextlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
try:
    import requests  # noqa: F401
except ModuleNotFoundError:  # 只有标准库的本机：会话模块载入时要这个名字，用不到
    sys.modules["requests"] = types.ModuleType("requests")

try:
    from pearnly_core import session_lock
except ModuleNotFoundError:  # 本机没有 frappe：只用它的「拿不到锁」这个错
    session_lock = types.ModuleType("pearnly_core.session_lock")
    session_lock.SessionLockUnavailable = type("SessionLockUnavailable", (RuntimeError,), {})
    sys.modules["pearnly_core.session_lock"] = session_lock

from pearnly_core.express_rules.push import choices as rules  # noqa: E402
from pearnly_core.mrerp import master_export, masters, session_cache  # noqa: E402
from pearnly_core.mrerp.push import autocreate, known_parties as K, used_codes  # noqa: E402
from pearnly_core.mrerp.push.models import MRERPAuthError, MRERPTechnicalError  # noqa: E402
from pearnly_core.mrerp.push.xlsx import lookups, purchase  # noqa: E402

TAX, OTHER, THIRD = "0105546015062", "0105548082417", "0105561077332"
OLD = {"code": "V001", "name": "ทดสอบ จำกัด", "tax_id": TAX, "branch": "00000"}


class Store(dict):
    def set(self, name, value, ex=None):
        self[name] = value
        self.ttl = ex


class Reader:
    locked = False
    """列表与逐份资料；``gone``：哪一步读不到。"""

    def __init__(self, rows, gone=()):
        self.rows, self.gone, self.records, self.exports = rows, gone, 0, 0

    def listbox(self, _module):
        return None if "list" in self.gone else {"txtacfile": [], **({"inpdupdata": [[i, r["code"], r["name"]] for i, r in enumerate(self.rows, 1)]}
                                                                     if self.rows else {})}

    def record(self, _module, ident):
        self.records += 1
        if "record" in self.gone:
            return None
        row = self.rows[int(ident) - 1]
        return [""] * 4 + [row["name"]] + [""] * 18 + [row["tax_id"], 1, row["branch"], ""]

    def request(self, _method, path, data=None, **kw):
        assert self.locked, "exported without the lock"
        if path.endswith("/component/bshlistboxdata.php"):  # 导出页自己的编码清单：按编码排好（范围取它的首末）
            assert kw["headers"]["Referer"].endswith("/login/mainmenu.php"), kw
            key = "txtarcodebegin" if path.startswith("exparmas") else "txtapcodebegin"
            codes = sorted(row["code"] for row in self.rows)
            return types.SimpleNamespace(text=json.dumps({key: [[i, code, code] for i, code in enumerate(codes, 1)]}))
        assert kw == {"within": K.EXPORT_SECONDS, "headers": {"Referer": "/login/mainmenu.php"}}, kw  # 导出有硬时限、带来源页
        if "timeout" in self.gone or "refused" in self.gone or "auth" in self.gone:
            error = MRERPAuthError("expired") if "auth" in self.gone else MRERPTechnicalError("Timeout")
            error.temporary = "timeout" in self.gone  # 断线、超时、5xx 在出错处标成临时（`session.SessionError`）
            raise error
        assert path.endswith("/component/expdata.php"), path
        self.exports += 1
        if "export" in self.gone:
            return types.SimpleNamespace(content=b"<script>alert('login')</script>")
        self.asked = data
        return types.SimpleNamespace(content=self.rows)


def ticket(direction="purchase", name="บริษัท ทดสอบ จำกัด", tax=TAX, branch="00000", key="T-1", **more):
    side = "seller" if direction == "purchase" else "buyer"
    fields = {f"{side}_name": name, f"{side}_tax": tax, f"{side}_branch": branch, "ticket_key": key}
    return {"id": key, "direction": direction, "invoice_date": "2026-12-15", "fields": fields, **more}


class Case(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        for patch in (mock.patch.object(session_cache, "_store", lambda: self.store),
                      mock.patch.object(master_export, "xlsx_rows", self._xlsx)):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def _xlsx(content):
        if isinstance(content, bytes):
            raise master_export.ExportError(masters.UNREADABLE, "not an xlsx")
        customer = [[r["code"], "", "", r["name"], *[""] * 19, r["tax_id"], r["branch"]] for r in content]
        return [["head"], *customer]

    def directory(self, reader, side="customers"):
        return K.Directory(reader, reader.request, lambda s: "k:" + s, lambda _side: self.lock(reader))

    @staticmethod
    @contextlib.contextmanager
    def lock(reader):
        if "lock" in reader.gone:
            raise session_lock.SessionLockUnavailable("busy")
        reader.locked = True
        try:
            yield True
        finally:
            reader.locked = False


class Directory(Case):
    """名录怎么取：第一次整份导，之后只看列表，多几个逐份补，满一天再导。"""

    def test_the_first_push_exports_once_and_later_ones_only_read_the_list(self):
        rows = [dict(OLD), {"code": "V002", "name": "B", "tax_id": OTHER, "branch": "00001"}]
        first = Reader(rows)
        self.assertEqual(self.directory(first).rows("customers"), rows)
        self.assertEqual((first.exports, first.records, first.asked), (1, 0, {"txtarcodebegin": "V001", "txtarcodeend": "V002"}))
        self.assertLessEqual(self.store.ttl, K.KEEP_SECONDS)
        again = Reader(rows)
        self.assertEqual(self.directory(again).rows("customers"), rows)
        self.assertEqual((again.exports, again.records), (0, 0))
        more = Reader([*rows, {"code": "V003", "name": "C", "tax_id": THIRD, "branch": "00000"}])
        self.assertEqual(self.directory(more).rows("customers")[-1], {"code": "V003", "name": "C", "tax_id": THIRD, "branch": "00000"})
        self.assertEqual((more.exports, more.records), (0, 1))
        renamed = Reader([{**OLD, "name": "ชื่อใหม่", "tax_id": THIRD}, *more.rows[1:]])  # 改过名的重读，税号也跟着新的
        self.assertEqual(self.directory(renamed).rows("customers")[0]["tax_id"], THIRD)
        self.assertEqual((renamed.exports, renamed.records), (0, 1))

    def test_the_export_range_comes_from_the_export_list_not_the_record_order(self):
        """列表接口按记录号排，首末不一定是编码的首末（老账套后建的档编码可能更小）：范围取导出页自己的编码清单（同 `master_export`）。"""
        rows = [{"code": "S0500", "name": "A", "tax_id": TAX, "branch": "00000"}, {"code": "S0100", "name": "B", "tax_id": OTHER, "branch": "00000"}]
        reader = Reader(rows)
        self.assertEqual(self.directory(reader).rows("customers"), rows)
        self.assertEqual(reader.asked, {"txtarcodebegin": "S0100", "txtarcodeend": "S0500"})

    def test_a_day_later_or_after_many_changes_it_exports_again(self):
        rows = [dict(OLD)]
        self.directory(Reader(rows)).rows("customers")
        with mock.patch.object(K.time, "time", return_value=K.time.time() + K.KEEP_SECONDS + 1):
            late = Reader(rows)
            self.directory(late).rows("customers")
            self.assertEqual(late.exports, 1)
        many = Reader(rows + [{"code": f"N{i:03}", "name": f"N{i}", "tax_id": "", "branch": "00000"} for i in range(K.FEW + 1)])
        self.directory(many).rows("customers")
        self.assertEqual((many.exports, many.records), (1, 0))

    def test_filling_in_a_few_does_not_make_the_stored_copy_live_longer(self):
        self.directory(Reader([dict(OLD)])).rows("customers")
        half = K.time.time() + K.KEEP_SECONDS / 2
        with mock.patch.object(K.time, "time", return_value=half):
            self.directory(Reader([dict(OLD), {"code": "V002", "name": "B", "tax_id": "", "branch": ""}])).rows("customers")
        self.assertLessEqual(self.store.ttl, K.KEEP_SECONDS / 2 + 1)

    def test_another_account_password_or_book_never_shares_the_stored_copy(self):
        names = {K.cache_name(*args) for args in (("http://a", "u", "p", "1:1", "customers"), ("http://a", "u", "q", "1:1", "customers"),
                                                  ("http://a", "v", "p", "1:1", "customers"), ("http://a", "u", "p", "1:2", "customers"),
                                                  ("http://a", "u", "p", "1:1", "suppliers"))}
        self.assertEqual(len(names), 5)
        self.assertFalse(any("p" == part for name in names for part in name.split(":")))

    def test_a_full_read_of_the_masters_leaves_the_copy_behind(self):
        K.remember_read("http://a", "u", "p", "1:1", {"customers": [[1, "V001", OLD["name"]]]}, {"customers": [dict(OLD)]})
        reader = Reader([dict(OLD)])
        directory = K.Directory(reader, reader.request, lambda side: K.cache_name("http://a", "u", "p", "1:1", side), lambda _side: self.lock(reader))
        self.assertEqual(directory.rows("customers"), [OLD])
        self.assertEqual((reader.exports, reader.records), (0, 0))

    def test_a_lost_session_is_told_as_such_and_one_push_waits_for_a_failing_export_once(self):
        with self.assertRaises(MRERPAuthError):
            self.directory(Reader([dict(OLD)], gone=("auth",))).rows("customers")
        slow = Reader([dict(OLD)], gone=("export",))
        directory = self.directory(slow)
        self.assertEqual([directory.rows("customers"), directory.rows("customers"), slow.exports], [None, None, 1])

    def test_an_empty_book_is_not_the_same_as_an_unreadable_one(self):
        self.assertEqual(self.directory(Reader([])).rows("customers"), [])
        for gone in ("list", "export", "refused"):
            self.store.clear()
            self.assertIsNone(self.directory(Reader([dict(OLD)], gone=(gone,))).rows("customers"), gone)
        for gone, kind in (("timeout", MRERPTechnicalError), ("lock", session_lock.SessionLockUnavailable)):  # 断线、等不到别人导完：往上抛，
            self.store.clear()                                                                                # 自动再试 / 接着排队，也不当成没有
            with self.assertRaises(kind):
                self.directory(Reader([dict(OLD)], gone=(gone,))).rows("customers")
        self.store.clear()
        self.directory(Reader([dict(OLD)])).rows("customers")
        self.assertIsNone(self.directory(Reader([dict(OLD), {"code": "X", "name": "X", "tax_id": "", "branch": ""}], gone=("record",))).rows("customers"))


class Party(Case):
    """这张票挂哪个档（采购、销售同一套）。"""

    def settle(self, rows, history, answers=None, gone=()):
        direction = history["direction"]
        mappings = {K.MAPPING: {"answers": answers or {}}}
        derived = autocreate.derived_party_code(history, mappings, sales=direction == "sales")
        self.assertTrue(derived)
        with mock.patch.object(K.Directory, "rows", lambda _self, _side: None if gone else [dict(row) for row in rows]):
            reason, asked = K.settle(history, mappings, direction, K.Directory(None, None, None, None), derived)
        code = lookups.resolve_customer_code(history, mappings) if direction == "sales" else purchase._supplier_code(history, mappings)
        return reason, history.get(K.PICKED), asked, code

    def both(self, **more):
        return [ticket(direction, **more) for direction in ("purchase", "sales")]

    def test_unreadable_always_stops_and_never_creates(self):
        """硬规矩：读不到不等于没有。停下、不记编码、不建档。"""
        for history in self.both():
            self.assertEqual(self.settle([], history, gone=True)[:3], (masters.UNREADABLE, None, []))
        text = (ROOT / "apps/pearnly_core/pearnly_core/mrerp/push/transport.py").read_text(encoding="utf-8")
        ready = text[text.index("def ready_rows("):text.index("def _known_parties(")]
        for create in ("provision_customers(self", "provision_suppliers(self"):  # 停下的不会走到建档（真走一遍在 test_mrerp_known_parties_import）
            self.assertLess(ready.index("self._known_parties("), ready.index(create))

    def test_the_same_tax_and_branch_uses_the_record_whatever_its_code(self):
        for history in self.both():
            reason, picked, group, code = self.settle([OLD, {**OLD, "code": "V9", "tax_id": OTHER, "name": "อื่น"}], history)
            self.assertEqual((reason, picked, code, [row["code"] for row in group]), ("", "V001", "V001", ["V001"]))  # 只交回这一组
            created = []
            adapter = types.SimpleNamespace(module=types.SimpleNamespace(doc_type=""), create_suppliers=lambda rows, m: created.append(rows),
                                            create_customers=lambda rows, m: created.append(rows) or {})
            (autocreate.provision_suppliers if history["direction"] == "purchase" else autocreate.provision_customers)(adapter, [history], {})
            self.assertEqual(created, [])
            self.assertEqual(used_codes.of(history, {})["party"], "V001")  # 写成后挂回自己主档的也是它

    def test_several_records_of_one_tax_ask_on_every_ticket_and_take_only_this_tickets_answer(self):
        rows = [OLD, {**OLD, "code": TAX}]
        for history in self.both():
            direction = history["direction"]
            reason, picked, asked, _code = self.settle(rows, history)
            self.assertEqual((reason.split("]")[0], picked), ("[CUSTOMER_BRANCH_AMBIGUOUS" if direction == "sales" else "[SUPPLIER_BRANCH_AMBIGUOUS", None))
            self.assertEqual({row["code"] for row in asked}, {"V001", TAX})
            _found, question = rules.party_in_book(history["fields"], direction, rows, {})
            self.assertEqual(question["kind"], "party")
            answers = {question["record_subject"]: "V001"}
            self.assertEqual(self.settle(rows, ticket(direction), answers)[1], "V001")
            self.assertIsNone(self.settle(rows, ticket(direction, key="T-2"), answers)[1])  # 下一张照样问
            self.assertTrue(self.settle(rows, ticket(direction, key="T-2"), answers)[0])
            family = {rules.party_subject(direction, TAX, "00000", history["fields"]["seller_name" if direction == "purchase" else "buyer_name"]): "V001"}
            self.assertTrue(self.settle(rows, ticket(direction), family)[0])  # 按这一家记住的不算

    def test_the_same_tax_at_another_branch_asks(self):
        for history in self.both(branch="00007"):
            self.assertTrue(self.settle([OLD], history)[0])

    def test_no_tax_and_exactly_the_same_name_uses_it_and_two_of_them_ask(self):
        row = {**OLD, "tax_id": ""}
        for direction, more in (("purchase", {}), ("sales", {"client_id": "CL-1"})):
            self.assertEqual(self.settle([row], ticket(direction, tax="", **more))[1], "V001")
            reason, picked, asked, _code = self.settle([row, {**row, "code": "V002"}], ticket(direction, tax="", **more))
            self.assertIn("DUP_SUSPECTED", reason)
            self.assertEqual((picked, len(asked)), (None, 2))

    def test_the_same_name_with_another_tax_asks(self):
        for history in self.both():
            reason, picked, _asked, _code = self.settle([{**OLD, "tax_id": OTHER}], history)
            self.assertIn("DUP_SUSPECTED", reason)
            self.assertIsNone(picked)

    def test_nobody_like_it_is_created_as_before(self):
        for history in self.both():
            self.assertEqual(self.settle([{**OLD, "code": "V9", "name": "คนละเจ้า", "tax_id": OTHER}], history), ("", None, [], TAX))

    def test_a_code_already_taken_by_someone_else_asks(self):
        for history in self.both():
            reason, picked, _asked, _code = self.settle([{**OLD, "code": TAX, "name": "คนละเจ้า", "tax_id": OTHER}], history)
            self.assertIn("DUP_SUSPECTED", reason)
            self.assertIsNone(picked)

    def test_the_question_before_the_import_is_the_one_the_import_stops_on_and_its_answer_is_taken(self):
        """产品回来出题（按停下时存回的候选）与导入那一步同一个判法：每种停下的情形都出得了题，答了导入就挂那个档，不再停、不建。"""
        taken = {**OLD, "code": TAX, "name": "คนละเจ้า", "tax_id": OTHER}
        cases = [([OLD, {**OLD, "code": TAX}], {}), ([OLD], {"branch": "00007"}), ([{**OLD, "tax_id": OTHER}], {}), ([taken], {}),
                 ([{**OLD, "tax_id": ""}, {**OLD, "tax_id": "", "code": "V002"}], {"tax": ""})]
        for rows, face in cases:
            for direction in ("purchase", "sales"):
                history = ticket(direction, **face, **({"client_id": "CL-1"} if direction == "sales" else {}))
                reason, _picked, asked, _code = self.settle(rows, history)
                question = K.question(history["fields"], direction, asked, {})
                self.assertTrue(reason and question, (rows, face, direction))
                self.assertEqual({o["code"] for o in question["options"]} - {rules.NEW}, {row["code"] for row in asked})
                answers = {question.get("record_subject") or question["subject"]: asked[0]["code"]}
                self.assertIsNone(K.question(history["fields"], direction, asked, answers))
                history = ticket(direction, **face, **({"client_id": "CL-1"} if direction == "sales" else {}))
                self.assertEqual(self.settle(rows, history, answers)[:2], ("", asked[0]["code"]), (rows, face, direction))
        self.assertIsNone(K.question(ticket()["fields"], "purchase", [], {}))  # 没有存回的候选：不出题（导入那一步现读）

    def test_new_is_taken_as_new_and_never_goes_back_to_the_record_just_turned_down(self):
        """答了「新建」：同名异税号的那个、几个同名里的第一个都是人刚否掉的，不许又挂回去（12-26 审查）；建出来以后认建出来的那个。"""
        same_name = ([{**OLD, "tax_id": OTHER}], {}, TAX)
        two = ([{**OLD, "tax_id": ""}, {**OLD, "tax_id": "", "code": "V002"}], {"tax": ""}, None)
        for rows, face, _code in (same_name, two):
            for direction in ("purchase", "sales"):
                more = {"client_id": "CL-1"} if direction == "sales" else {}
                history = ticket(direction, **face, **more)
                question = K.question(history["fields"], direction, rows, {})
                answers = {question.get("record_subject") or question["subject"]: rules.NEW}
                derived = autocreate.derived_party_code(history, {}, sales=direction == "sales")
                reason, picked, _asked, _code = self.settle(rows, ticket(direction, **face, **more), answers)
                self.assertEqual((reason, picked), ("", None), (direction, face))   # 不停、不挂，交后面新建
                made = {**OLD, "code": derived, "tax_id": face.get("tax", TAX)}
                self.assertEqual(self.settle([*rows, made], ticket(direction, **face, **more), answers)[:2], ("", derived), (direction, face))

    def test_a_record_picked_on_the_document_wins_over_an_earlier_new(self):
        """几个同名、没有税号的档，这一家以前答过「新建」；这张单上人已经选定其中一个（带着它的编码）：用选定的那个，不去新建、也不挂自建的
        那个（12-27 审查）。"""
        rows = [{**OLD, "tax_id": ""}, {**OLD, "tax_id": "", "code": "V002"}]
        for direction in ("purchase", "sales"):
            more = {"client_id": "CL-1"} if direction == "sales" else {}
            asked = K.question(ticket(direction, tax="", **more)["fields"], direction, rows, {})
            answers = {asked["subject"]: rules.NEW}
            for picked in ("V001", "V002"):
                history = ticket(direction, tax="", **more)
                history["fields"].update(party_code=picked, party_picked=True)
                self.assertEqual(self.settle(rows, history, answers)[:2], ("", picked), (direction, picked))
            other = ticket(direction, tax="", **more)  # 编码不在名录里的不算选定：照答过的新建
            other["fields"]["party_code"] = "EXP-7"
            self.assertEqual(self.settle(rows, other, answers)[:2], ("", None), direction)

    def test_a_record_the_system_attached_does_not_override_an_earlier_new(self):
        """同上，但单上的档是系统按同名自动挂的（没有人选过）：照这一家答过的「新建」，不记到自动挂的那个（D-140）。人在存下的单上选过的
        （记成这张票自己的答案）照旧用选的。"""
        rows = [{**OLD, "tax_id": ""}, {**OLD, "tax_id": "", "code": "V002"}]
        for direction in ("purchase", "sales"):
            more = {"client_id": "CL-1"} if direction == "sales" else {}
            asked = K.question(ticket(direction, tax="", **more)["fields"], direction, rows, {})
            answers = {asked["subject"]: rules.NEW}
            history = ticket(direction, tax="", **more)
            history["fields"]["party_code"] = "V001"
            own = rules.party_document_subject(history["fields"], direction)
            self.assertEqual(self.settle(rows, history, answers)[:2], ("", None), direction)
            history = ticket(direction, tax="", **more)
            history["fields"]["party_code"] = "V001"
            self.assertEqual(self.settle(rows, history, {**answers, own: "V001"})[:2], ("", "V001"), direction)
            history = ticket(direction, tax="", **more)
            history["fields"]["party_code"] = "V001"
            self.assertEqual(self.settle(rows, history)[:2], ("", "V001"), direction)  # 没答过的照旧用挂着的
            history = ticket(direction, tax="", **more)
            history["fields"]["party_code"] = "V001"
            self.assertEqual(self.settle(rows, history, {asked["subject"]: "V002"})[:2], ("", "V002"), direction)  # 答过选哪个的同样

    def test_the_same_code_with_another_tax_is_another_party(self):
        """单上带着编码，名录里这个编码却是税号不同的另一家（公司换了账本、编码被别家用了）：不认这个编码（D-139）。"""
        for direction in ("purchase", "sales"):
            def told(**more):
                history = ticket(direction)
                history["fields"].update(party_code="S001", **more)
                return history
            stranger = {"code": "S001", "name": "คนละเจ้า", "tax_id": OTHER, "branch": "00000"}
            for face in ({}, {"party_code_tax": TAX}, {"party_code_tax": TAX, "party_picked": True}):
                self.assertEqual(self.settle([stranger], told(**face))[:2], ("", None), (direction, face))          # 没有这一家：新建
                self.assertEqual(self.settle([stranger, OLD], told(**face))[:2], ("", "V001"), (direction, face))  # 有：用同税号的那个
            reason, picked, asked, _code = self.settle([{**stranger, "name": OLD["name"]}], told())  # 同名异税号：要人定，答过一次不再问
            self.assertIn("DUP_SUSPECTED", reason)
            self.assertIsNone(picked)
            question = K.question(told()["fields"], direction, asked, {})
            self.assertEqual(self.settle([{**stranger, "name": OLD["name"]}], told(), {question["subject"]: "S001"})[:2], ("", "S001"))
            # 人在单上选定的就是名录里这一家（档上税号一致），只是票面税号不同：照人选的
            self.assertEqual(self.settle([stranger], told(party_code_tax=OTHER, party_picked=True))[:2], ("", "S001"), direction)
            # 分不出是不是人选的（编码确实指着单上挂的那一家，只是票面税号不同）：要人定，答案只管这一张
            face = told(party_code_tax=OTHER)["fields"]
            for rows, listed in (([stranger], {"S001"}), ([stranger, OLD], {"S001", "V001"})):
                question = K.question(face, direction, rows, {})
                self.assertEqual({option["code"] for option in question["options"]}, {*listed, rules.NEW})
                self.assertEqual(question["subject"], rules.party_document_subject(face, direction))
                for answer in listed:
                    self.assertEqual(self.settle(rows, told(party_code_tax=OTHER), {question["subject"]: answer})[:2], ("", answer), (direction, answer))
            self.assertEqual(self.settle([stranger], told(party_code_tax=OTHER), {question["subject"]: rules.NEW})[:2], ("", None), direction)
            # 比不出来的照旧认编码：档上没有税号、旧的 10 位税号、票面没有税号
            for tax in ("", "3015460150"):
                self.assertEqual(self.settle([{**stranger, "tax_id": tax}], told())[:2], ("", "S001"), (direction, tax))
            untaxed = ticket(direction, tax="", **({"client_id": "CL-1"} if direction == "sales" else {}))
            untaxed["fields"]["party_code"] = "S001"
            self.assertEqual(self.settle([stranger], untaxed)[:2], ("", "S001"), direction)

    def test_a_code_settled_by_the_product_is_checked_against_the_tax_in_the_book(self):
        """产品按同步来的主档已定了编码，这一刻要写的那本里同一个编码是另一家（同期两本账套、主档还没跟上）：不挂（D-139）。只多读那一份资料。"""
        for direction, side in (("purchase", "suppliers"), ("sales", "customers")):
            for tax, want in ((TAX, "S001"), (OTHER, None), ("", "S001")):
                self.store.clear()
                history = ticket(direction)
                history["fields"]["party_code"] = "S001"
                reader = Reader([{"code": "S001", "name": "คนละเจ้า", "tax_id": tax, "branch": "00000"}])
                told = K.frozen(history["fields"], direction, {}, "S001", TAX)
                with mock.patch.object(K.Directory, "_export", lambda me, _side, _listed: me.reader.request("POST", "/component/expdata.php", within=K.EXPORT_SECONDS,
                                       headers={"Referer": "/login/mainmenu.php"}).content), self.lock(reader):
                    reason, _rows = K.settle(history, {K.MAPPING: told}, direction, self.directory(reader, side), TAX)
                self.assertEqual((reason, history.get(K.PICKED)), ("", want), (direction, tax))
                self.assertEqual((reader.records, reader.exports), (1, 0 if want else 1), (direction, tax))
            gone = Reader([{"code": "S001", "name": "x", "tax_id": TAX, "branch": ""}], gone=("record",))
            history = ticket(direction)
            self.assertEqual(K.settle(history, {K.MAPPING: K.frozen(history["fields"], direction, {}, "S001", TAX)}, direction,
                                      self.directory(gone, side), TAX)[0], masters.UNREADABLE)

    def test_a_record_whose_name_carries_the_title_is_the_same_name(self):
        """人手工建的档把「บริษัท …」写进名称栏、没填税号：同一家，挂它，不另建一个（12-26 审查）。经真的名录取。"""
        for title in ("บริษัท ", "หจก.", "ร้าน"):
            for direction, more in (("purchase", {}), ("sales", {"client_id": "CL-1"})):
                for tax in (TAX, ""):
                    self.store.clear()
                    history = ticket(direction, tax=tax, **more)
                    reader = Reader([{**OLD, "tax_id": "", "name": title + OLD["name"]}])
                    derived = autocreate.derived_party_code(history, {}, sales=direction == "sales")
                    reason, _rows = K.settle(history, {K.MAPPING: {"answers": {}}}, direction, self.directory(reader), derived)
                    self.assertEqual((reason, history.get(K.PICKED)), ("", "V001"), (title, direction, tax))

    def test_the_question_of_a_taken_code_does_not_wipe_the_answer_before_it(self):
        """自建的编码被别家占着、又有名称相近的档：先答「新建」、再答占着编码的那个，两题各记各的，答完就走，不来回问（12-26 审查）。"""
        rows = [{**OLD, "code": TAX, "name": "คนละเจ้า", "tax_id": OTHER}, {**OLD, "code": "B1", "name": OLD["name"] + "ก", "tax_id": ""}]
        for direction in ("purchase", "sales"):
            answers = {}
            for want in (rules.NEW, TAX):
                question = K.question(ticket(direction)["fields"], direction, rows, answers)
                self.assertIsNotNone(question, (direction, want))
                self.assertIn(want, {option["code"] for option in question["options"]})
                answers[question.get("record_subject") or question["subject"]] = want
            self.assertEqual(len(answers), 2)
            self.assertIsNone(K.question(ticket(direction)["fields"], direction, rows, answers))
            self.assertEqual(self.settle(rows, ticket(direction), answers)[:2], ("", TAX))
            self.assertTrue(self.settle(rows, ticket(direction, key="T-2"), answers)[0])   # 挂别家编码只管这一张，下一张照样问

    def test_a_code_from_another_ledger_on_the_document_is_not_used(self):
        for history in self.both():
            history["fields"]["party_code"] = "EXP-7"
            self.assertEqual(self.settle([], history)[1], None)
            history = ticket(history["direction"])
            history["fields"]["party_code"] = "V001"
            self.assertEqual(self.settle([OLD], history)[1], "V001")

    def test_tickets_without_a_party_are_left_to_the_cash_records(self):
        self.assertEqual(autocreate.derived_party_code(ticket("sales", name="", tax=""), {}, sales=True), "")
        self.assertEqual(autocreate.derived_party_code(ticket("purchase", name="", tax=""), {}, sales=False), "")
        mapped = {"suppliers": [{"seller_tax": TAX, "erp_code": "MAP1"}], "clients": [{"erp_type": "mrerp", "client_id": "CL-1", "erp_code": "MAP2"}]}
        self.assertEqual(autocreate.derived_party_code(ticket("purchase"), mapped, sales=False), "")
        self.assertEqual(autocreate.derived_party_code(ticket("sales", client_id="CL-1"), mapped, sales=True), "")


class Contract(unittest.TestCase):
    def test_the_key_on_the_ticket_and_the_kept_answers(self):
        self.assertEqual(lookups.PARTY_PICKED, K.PICKED)
        fields = ticket()["fields"]
        own, family = rules.party_document_subject(fields, "purchase"), rules.party_subject("purchase", TAX, "00000", fields["seller_name"])
        other = rules.party_document_subject({**fields, "ticket_key": "T-9"}, "purchase")
        kept = K.frozen(fields, "purchase", {own: "A", family: "B", other: "C", "purchase|" + OTHER + "|00000|x": "D"})
        self.assertEqual(kept["answers"], {own: "A", family: "B"})
        json.dumps(kept)

    def test_a_new_customer_record_takes_the_tax_printed_on_the_ticket(self):
        """所选客户没有税号、票面有（12-27）：随单新建的档填票面的税号，编码与认对方照旧。"""
        history = ticket("sales", tax="", client_id="CL-1")
        history["fields"]["buyer_tax_printed"] = TAX
        self.assertEqual({key: autocreate._buyer_from_history(history)[key] for key in ("code", "tax_id")}, {"code": "CCL-1", "tax_id": TAX})
        self.assertEqual(autocreate._buyer_from_history(ticket("sales", tax=OTHER, client_id="CL-1"))["tax_id"], OTHER)

    def test_the_code_made_by_new_takes_the_place_of_new(self):
        """按「新建」写成后，这一家记的「新建」改成实际用的编码；人在单上选的、只答给这一张的不改（12-27 D-140）。"""
        fields = ticket(tax="")["fields"]
        own, family = rules.party_document_subject(fields, "purchase"), rules.party_subject("purchase", "", "00000", fields["seller_name"])
        told = lambda **more: {"fields": {**fields, **more.pop("face", {})}, "answers": {family: rules.NEW, **more.pop("answers", {})}, **more}  # noqa: E731
        self.assertEqual(K.written_new(told(), "purchase", "N1"), [family])
        self.assertEqual(K.written_new(told(face={"party_code": "V001"}), "purchase", "N1"), [family])
        for found, code in ((told(), ""), (told(code="N1"), "N1"), (told(face={"party_code": "V001", "party_picked": True}), "V001"),
                            (told(answers={own: "V001"}), "V001"), ({}, "N1"), (told(answers={family: "V9"}), "V9")):
            self.assertEqual(K.written_new(found, "purchase", code), [], found)

    def test_the_candidates_are_kept_by_side_and_only_the_latest(self):
        raw = masters.observe(None, "1:1", {masters.PARTIES: {"suppliers": [dict(OLD)]}}, at="t")
        raw = masters.observe(raw, "1:1", {masters.PARTIES: {"suppliers": [{**OLD, "name": "ใหม่"}], "customers": [dict(OLD)]}}, at="t")
        found = masters.observed_for(raw, "1:1")[masters.PARTIES]
        self.assertEqual(([row["name"] for row in found["suppliers"]], len(found["customers"])), (["ใหม่"], 1))

    def test_a_fresh_read_of_a_group_replaces_it_and_old_candidates_are_not_asked(self):
        """MR.ERP 里删掉多的那个档之后：下一次现读交回这一组只剩一个，整组盖掉，回来就不再问；存了一天以上的候选不拿来出题。"""
        from datetime import datetime, timedelta

        fields, group = ticket()["fields"], K.group_key(ticket()["fields"], "purchase")
        two = K.related(fields, "purchase", [OLD, {**OLD, "code": TAX}, {**OLD, "code": "X", "name": "อื่น", "tax_id": OTHER}], None, TAX)
        self.assertEqual(([row["code"] for row in two], {row["group"] for row in two}), (["V001", TAX], {group}))
        other = {"code": "Z1", "name": "ซี", "tax_id": THIRD, "branch": "00000", "group": "purchase|" + THIRD}
        raw = masters.observe(None, "1:1", {masters.PARTIES: {"suppliers": [*two, other]}}, at="2026-12-25T09:00:00")
        raw = masters.observe(raw, "1:1", {masters.PARTIES: {"suppliers": K.related(fields, "purchase", [OLD], None, TAX)}}, at="2026-12-25T10:00:00")
        rows = masters.observed_for(raw, "1:1")[masters.PARTIES]["suppliers"]
        self.assertEqual(sorted(row["code"] for row in rows), ["V001", "Z1"])
        now = datetime(2026, 12, 25, 12)
        self.assertIsNone(K.question(fields, "purchase", K.kept(rows, now), {}))
        self.assertEqual([row["code"] for row in K.kept(rows, now + timedelta(hours=21, minutes=30))], ["V001"])
        self.assertEqual(K.kept(rows, now + timedelta(days=2)), [])
        self.assertEqual(K.kept([{"code": "A"}], now), [])  # 没记时刻的不认


if __name__ == "__main__":
    unittest.main()
