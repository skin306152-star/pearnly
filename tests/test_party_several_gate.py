"""同税号几个对方档：所有决定对方的来源都经共用层一处（12-14 用户：「新的一定要压住旧的」）。

架构守卫：
- 全仓产品代码里给写账判定结果 ``applied["party"]`` 赋值的只有共用层 ``choices._decide_party`` 与 ``choices._several_parties``；
  新增一个来源（另写一处定对方）这里就过不了。
- ``_decide_party`` 第一步取 ``several_party_rows``，几个档时先交给 ``_several_parties`` 并返回，之后才是单档的老路。
行为：几个档时账套记忆、公司规则、写法回退、分店号对上、名称相近同时摆着也不定对方；只认这张票自己的答案。

    PYTHONPATH=apps/pearnly_core python3 tests/test_party_several_gate.py
"""
import ast
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.push import choices as C  # noqa: E402

CHOICES = ROOT / "apps/pearnly_core/pearnly_core/express_rules/push/choices.py"
ALLOWED = {(CHOICES, "_decide_party"), (CHOICES, "_several_parties"),
           (CHOICES, "_missing_customer")}  # 没读到客户的票没有税号，谈不上同税号几个档；由 _decide_party 过了那道闸才调（12-23）
RESULT_NAMES = {"applied", "decision_applied"}


def _party_writes(path):
    """这个文件里给 ``applied["party"]`` 赋值（含 ``applied.update(party=…)``、``applied.setdefault("party", …)``）的函数名。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []

    def visit(node, owner):
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else owner
            targets = []
            if isinstance(child, ast.Assign):
                targets = child.targets
            elif isinstance(child, (ast.AugAssign, ast.AnnAssign)):
                targets = [child.target]
            for target in targets:
                if (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                        and target.value.id in RESULT_NAMES and isinstance(target.slice, ast.Constant)
                        and target.slice.value == "party"):
                    found.append(name)
            if (isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
                    and isinstance(child.func.value, ast.Name) and child.func.value.id in RESULT_NAMES):
                if child.func.attr == "update" and any(k.arg == "party" for k in child.keywords):
                    found.append(name)
                if child.func.attr == "setdefault" and child.args and isinstance(child.args[0], ast.Constant) \
                        and child.args[0].value == "party":
                    found.append(name)
            visit(child, name)

    visit(tree, "<module>")
    return found


class OneGate(unittest.TestCase):
    def test_only_the_shared_gate_sets_the_party(self):
        offenders = []
        for path in sorted((ROOT / "apps").rglob("*.py")):
            if "/tests/" in str(path) or path.name.startswith("test_"):
                continue
            for owner in _party_writes(path):
                if (path, owner) not in ALLOWED:
                    offenders.append(f"{path.relative_to(ROOT)}:{owner}")
        self.assertEqual(offenders, [], "对方档只能在 choices._decide_party / _several_parties 定（先过 several_party_rows）")

    def test_the_gate_runs_first(self):
        tree = ast.parse(CHOICES.read_text(encoding="utf-8"))
        func = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_decide_party")
        calls = [node.func.id for node in ast.walk(func) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)]
        self.assertIn("several_party_rows", calls)
        gate = next(index for index, stmt in enumerate(func.body)
                    if isinstance(stmt, ast.If) and "_several_parties" in ast.dump(stmt))
        before = [stmt for stmt in func.body[:gate] if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant))]
        self.assertFalse([stmt for stmt in before if "applied" in ast.dump(stmt) or "chosen" in ast.dump(stmt)],
                         "几个档的判断之前不许读记忆或定对方")
        self.assertIsInstance(func.body[gate].body[-1], ast.Return)
        resolve = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "resolve")
        self.assertIn("_decide_party", [node.func.id for node in ast.walk(resolve)
                                        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)])


TAX = "0100000000001"
PARTIES = [{"code": "C-1", "name": "Sample Mart (Branch A)", "tax_id": TAX, "branch": "00000"},
           {"code": "C-2", "name": "Sample Mart (Branch B)", "tax_id": TAX, "branch": "00000"},
           {"code": "C-3", "name": "Sample Mart Supercentre", "tax_id": "0100000000002", "branch": "00000"}]
CONFIG = {"reported_customers": PARTIES}


def sale(**extra):
    return {"buyer_name": "Sample Mart Supercenter", "buyer_tax": TAX, "buyer_branch": "00000", "invoice_number": "INV-1",
            "payment_status": "unpaid", **extra}


class EverySourceAtOnce(unittest.TestCase):
    def test_no_source_decides_the_party_when_several_records_share_the_tax_id(self):
        memory = {"party": {C.party_subject("sales", TAX, "00000", "Sample Mart Supercenter"): "C-1",   # 账套记忆 / 公司规则同键
                            C.party_subject("sales", TAX, "00000", "Sample Mart Supercentre"): "C-1",   # 写法回退
                            C.mark_subject("sales", TAX, C.MARK_GROUP + "-"): "C-2"}}                  # 一批并题的键（不存）
        result = C.resolve(sale(buyer_branch_text="สาขา 00000"), direction="sales", posting_kind="service", config=CONFIG,
                           remembered=memory)
        self.assertNotIn("party", result["applied"])
        party = [item for item in result["needed"] if item["kind"] == "party"]
        self.assertEqual([row["code"] for row in party[0]["options"]], ["C-1", "C-2"])
        self.assertEqual(party[0]["current"], "")

    def test_this_documents_answer_and_a_party_picked_in_the_form_are_the_only_ways(self):
        own = C.party_document_subject(sale(), "sales")
        self.assertEqual(C.resolve(sale(), direction="sales", posting_kind="service", config=CONFIG,
                                   remembered={"party": {own: "C-2"}})["applied"]["party"], "C-2")
        # 提交前的表单里人在客户栏刚选的（``party_picked``）：就是这张票的答案
        self.assertEqual(C.resolve(sale(party_code="C-1", party_picked=True), direction="sales", posting_kind="service",
                                   config=CONFIG, remembered={})["applied"]["party"], "C-1")
        # 存下的单上挂着的码（上线前的旧单可能是旧规则挂的）：不认，照样出题（12-14 主会话）
        for fields in (sale(party_code="C-1"), sale(party_code="C-3", party_picked=True)):
            result = C.resolve(fields, direction="sales", posting_kind="service", config=CONFIG, remembered={})
            self.assertNotIn("party", result["applied"])
            self.assertIn("party", [item["kind"] for item in result["needed"]])


class EachTicketKeepsItsOwnAnswer(unittest.TestCase):
    """12-22：答案按这一张单记（键里用这张票自己的记录名），有没有票号都一样。"""

    def test_each_ticket_without_a_number_keeps_its_own_answer(self):
        one, two = (C.ticket_fields(sale(invoice_number=empty), name) for empty, name in (("", "CWH-1"), (None, "CWH-2")))
        own = [C.party_document_subject(fields, "sales") for fields in (one, two)]
        self.assertEqual(len(set(own)), 2)
        self.assertTrue(all(C.is_document_subject(subject) for subject in own))
        self.assertEqual(own[0], C.party_document_subject(C.ticket_fields(sale(invoice_number=" "), "CWH-1"), "sales"))

    def test_the_same_ticket_sent_again_asks_again(self):
        # 用户 12-14：同税号几个档每批必选、不预选、不记忆——同一个票号再传一次也不沿用上一张的答案
        first, again = (C.party_document_subject(C.ticket_fields(sale(invoice_number="R-1"), name), "sales") for name in ("CWH-1", "CWH-2"))
        self.assertNotEqual(first, again)

    def test_the_ticket_itself_is_not_changed(self):
        fields = sale(invoice_number="")
        C.ticket_fields(fields, "CWH-1")
        self.assertNotIn("ticket_key", fields)  # 票面本身不动（不会存回去、不进写账载荷）


class SimilarNameOtherTax(unittest.TestCase):
    """12-14 真机 P8：票面 คาร์ไฟว์（税号 …317）账套里没有这个税号的档，名称相近的 ค025 คาร์ไฟร์ 税号 …309（别家）却排第一、按分店
    预选成「税号和分店都对得上」，选了就写到错的供应商。税号（校验位对）不同的档不进候选、不预选；只剩它们时照新建（带 confirmed_new）。"""

    TAX, OTHER = "0105550000317", "0105550000309"
    NAME, SIMILAR = "บริษัท คาร์ไฟว์ จำกัด", "คาร์ไฟร์ จำกัด"

    def config(self, *rows):
        return {"reported_suppliers": [{"code": code, "name": name, "tax_id": tax, "branch": "00000"} for code, name, tax in rows]}

    def purchase(self, tax=None):
        return {"seller_name": self.NAME, "seller_tax": tax or self.TAX, "seller_branch": "00000", "payment_status": "unpaid",
                "document_type": "tax_invoice", "vat": "7.00", "total_amount": "107.00"}

    def test_a_similar_name_with_another_tax_id_is_not_a_candidate_and_the_party_is_new(self):
        result = C.resolve(self.purchase(), direction="purchase", posting_kind="service",
                           config=self.config(("ค025", self.SIMILAR, self.OTHER)), remembered={})
        self.assertEqual(result["applied"]["party"], C.NEW)
        self.assertFalse([item for item in result["needed"] if item["kind"] == "party"])
        payload = {"direction": "purchase", "supplier": {"code": "", "supplier_new": True}, "payload_version": 1}
        C.apply_to_payload(payload, result["applied"])
        self.assertTrue(payload["supplier"]["confirmed_new"])

    def test_a_similar_name_without_a_tax_id_is_asked_without_a_preselect(self):
        from pearnly_core.write_precheck import preselect
        result = C.resolve(self.purchase(), direction="purchase", posting_kind="service",
                           config=self.config(("ค025", self.SIMILAR, self.OTHER), ("ค026", self.SIMILAR, "")),
                           remembered={})
        party = next(item for item in result["needed"] if item["kind"] == "party")
        self.assertEqual([row["code"] for row in party["options"]], ["ค026", C.NEW])
        self.assertTrue(party["similar"])
        self.assertEqual(preselect.propose(party, branch="00000"), ("", "", ""))

    def test_a_remembered_party_or_rule_with_another_tax_id_is_not_used(self):
        """真机 P8 那次人选错一次，记忆里 ``…313`` 记成了 ค025（…309 的档）：记住的值、写法不同的回退、公司规则都不认别家的档。"""
        config = self.config(("ค025", self.SIMILAR, self.OTHER))
        for memory in ({C.party_subject("purchase", self.TAX, "00000", self.NAME): "ค025"},
                       {C.party_subject("purchase", self.TAX, "00000", "คาร์ไฟว์ ซัพพลาย"): "ค025"}):
            result = C.resolve(self.purchase(), direction="purchase", posting_kind="service", config=config,
                               remembered={"party": memory})
            self.assertEqual(result["applied"]["party"], C.NEW)
        # 档上没有税号的照旧认（是不是同一家人已判过）
        config = self.config(("ค026", self.SIMILAR, ""))
        result = C.resolve(self.purchase(), direction="purchase", posting_kind="service", config=config,
                           remembered={"party": {C.party_subject("purchase", self.TAX, "00000", self.NAME): "ค026"}})
        self.assertEqual(result["applied"]["party"], "ค026")

    def test_a_tax_id_that_fails_its_check_digit_keeps_the_name_candidates(self):
        misread = "0105550000310"
        result = C.resolve(self.purchase(misread), direction="purchase", posting_kind="service",
                           config=self.config(("ค025", self.SIMILAR, self.OTHER)), remembered={})
        party = next(item for item in result["needed"] if item["kind"] == "party")
        self.assertEqual([row["code"] for row in party["options"]], ["ค025", C.NEW])

    def test_the_refused_party_question_leaves_other_tax_ids_out(self):
        config = self.config(("ค025", self.SIMILAR, self.OTHER), ("ค026", self.SIMILAR, ""))
        question = C.refused_party_question(self.purchase(), "purchase", config, {}, [])
        self.assertEqual([row["code"] for row in question["options"]], ["ค026", C.NEW])
        self.assertTrue(question["similar"])
        same = C.refused_party_question(self.purchase(), "purchase", self.config(("ค027", self.NAME, self.TAX)), {}, [])
        self.assertNotIn("similar", same)


class StaleSubjects(unittest.TestCase):
    def test_the_taxes_and_subjects_to_drop(self):
        several = C.several_party_taxes({**CONFIG, "reported_suppliers": [
            {"code": "S-1", "tax_id": TAX}, {"code": "S-2", "tax_id": "0100000000009"}]})
        self.assertEqual(several, {"sales": {TAX}, "purchase": set()})
        self.assertTrue(C.stale_party_subject(C.party_subject("sales", TAX, "00000", "Any"), several))
        self.assertFalse(C.stale_party_subject(C.party_subject("purchase", TAX, "00000", "Any"), several))
        self.assertFalse(C.stale_party_subject(C.party_document_subject(sale(), "sales"), several))
        self.assertFalse(C.stale_party_subject(C.party_subject("sales", "0100000000002", "00000", "Any"), several))
        self.assertEqual(C.several_party_taxes({}), {"sales": set(), "purchase": set()})


if __name__ == "__main__":
    unittest.main()
