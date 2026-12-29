"""Cowork 部门按批预选（12-15，评估 docs/work/2026-12-15-cowork-dept-preselect-评估.md）。不连库、不依赖 Frappe。

- 唯一声明 `connections.batch_fields`：出不出、选项、预填（不足 20 张 / 基本不填 / 固定一个 / 在变）、LINE 跳过与自动恢复；
- 写账规则：这一批选的经 ``fixed`` 进来，「不记部门」载荷带 ``depcod_none`` 盖 24；码不在主档当没选；
- 部门用法上报的净化；定时任务预设收「不记部门」；钩子只在推往同一份账套时给。
"""
import json
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
APP = ROOT / "apps/pearnly_cowork/pearnly_cowork"

from pearnly_core.cc_desktop.wire import report_rules  # noqa: E402
from pearnly_core.express_rules.push import choices as C  # noqa: E402
from pearnly_core.express_rules.push import common  # noqa: E402
from pearnly_core.express_rules.targets import identity  # noqa: E402


def _load(name, path, modules):
    with mock.patch.dict(sys.modules, modules):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


ROWS = {}
NOTES = {}
POOL = types.SimpleNamespace(BOOK_UID="book_uid", catalog=lambda connection: [],
                             fact_note=lambda c, a, k: NOTES.get((c, a, k), ""),
                             set_fact_note=lambda c, a, k, v: NOTES.__setitem__((c, a, k), v))
WRITES = []
FRAPPE = types.SimpleNamespace(db=types.SimpleNamespace(get_value=lambda doctype, name, fields, as_dict=False: ROWS.get(name),
                                                        set_value=lambda *args, **kwargs: WRITES.append(args)))
TICKETS = {}
STORAGE = types.SimpleNamespace(read=lambda name, for_update=False: TICKETS[name], parse=json.loads)
B = _load("batch_fields_test", APP / "connections/batch_fields.py", {
    "frappe": FRAPPE,
    "pearnly_cowork.connections": types.SimpleNamespace(access=None, pool=POOL),
    "pearnly_cowork.connections.access": types.SimpleNamespace(),
    "pearnly_cowork.connections.pool": POOL,
    "pearnly_core.express_rules.targets.identity": identity})
D = _load("batch_department_test", APP / "push/application/batch_department.py", {
    "frappe": FRAPPE,
    "pearnly_cowork.access": types.SimpleNamespace(scope=types.SimpleNamespace(require=lambda *a: None)),
    "pearnly_cowork.connections": types.SimpleNamespace(batch_fields=B, pool=POOL),
    "pearnly_cowork.connections.batch_fields": B,
    "pearnly_cowork.connections.pool": POOL,
    "pearnly_cowork.history": types.SimpleNamespace(storage=STORAGE),
    "pearnly_cowork.history.storage": STORAGE,
    "pearnly_core.express_rules.targets.identity": identity})
contracts = _load("folder_contracts_dept", APP / "folder_intake/contracts.py", {})

DEPTS = [{"code": "SUTI", "name": "สุธี"}, {"code": "MIN", "name": "มิน"}]


def usage(**kinds):
    return {kind: counts for kind, counts in kinds.items()}


class Judge(unittest.TestCase):
    def test_no_master_hides_the_field_everywhere(self):
        for departments in (None, []):
            view = B.judge(departments, None, "sales")
            self.assertEqual((view["state"], view["options"]), (B.HIDDEN, []))

    def test_master_appears_with_no_department_first_and_no_preselect_when_usage_unknown(self):
        view = B.judge(DEPTS, None, "sales")
        self.assertEqual(view["state"], B.SHOWN)
        self.assertEqual([row["code"] for row in view["options"]], [B.NONE, "SUTI", "MIN"])
        self.assertEqual((view["preselect"], view["required"], view["unused"]), ("", False, False))
        # 不足 20 张：同样不预填、可不选
        few = B.judge(DEPTS, usage(IV={"SUTI": 19}), "sales")
        self.assertEqual((few["preselect"], few["required"]), ("", False))

    def test_basically_unused_preselects_no_department(self):
        view = B.judge(DEPTS, usage(IV={"": 95, "SUTI": 5}, HS={"": 10}), "sales")
        self.assertEqual((view["preselect"], view["required"], view["unused"]), (B.NONE, True, True))

    def test_one_fixed_department_is_preselected_by_direction(self):
        # 69SINCER 实况：销货 96% SUTI，进货另用 MIN
        found = usage(IV={"SUTI": 3046, "": 137}, RR={"MIN": 400}, HP={"MIN": 30})
        self.assertEqual(B.judge(DEPTS, found, "sales")["preselect"], "SUTI")
        self.assertEqual(B.judge(DEPTS, found, "purchase")["preselect"], "MIN")

    def test_varying_departments_have_no_preselect_and_must_be_chosen(self):
        view = B.judge(DEPTS, usage(IV={"SUTI": 50, "MIN": 50}), "sales")
        self.assertEqual((view["preselect"], view["required"], view["unused"]), ("", True, False))

    def test_a_fixed_code_no_longer_in_the_master_is_not_preselected(self):
        view = B.judge([{"code": "MIN", "name": ""}], usage(IV={"GONE": 100}), "sales")
        self.assertEqual(view["preselect"], "")

    def test_valid_only_accepts_offered_values(self):
        view = B.judge(DEPTS, None, "purchase")
        self.assertEqual([B.valid(view, value) for value in ("SUTI", B.NONE, "FAKE", "")], ["SUTI", B.NONE, "", ""])


class LineSkip(unittest.TestCase):
    UNUSED = usage(RR={"": 100})

    def test_unused_is_skipped_until_the_master_changes(self):
        view = B.judge(DEPTS, self.UNUSED, "purchase")
        self.assertTrue(B.line_skip(view, ""))                    # 第一次：跳过（调用方记下基准）
        self.assertTrue(B.line_skip(view, view["fingerprint"]))   # 主档没变：照旧跳过
        for changed in (DEPTS + [{"code": "NEW", "name": ""}],    # 新增
                        [{"code": "SUTI", "name": "改名"}, DEPTS[1]],  # 改名
                        DEPTS[:1]):                               # 删除
            after = B.judge(changed, self.UNUSED, "purchase")
            self.assertFalse(B.line_skip(after, view["fingerprint"]), changed)

    def test_once_departments_start_being_filled_the_step_returns(self):
        view = B.judge(DEPTS, usage(RR={"": 50, "SUTI": 50}), "purchase")
        self.assertFalse(B.line_skip(view, B.fingerprint(DEPTS)))

    def test_used_or_hidden_are_never_skipped(self):
        self.assertFalse(B.line_skip(B.judge(DEPTS, usage(RR={"SUTI": 100}), "purchase"), ""))
        self.assertFalse(B.line_skip(B.judge(None, self.UNUSED, "purchase"), ""))

    def test_the_baseline_is_kept_on_the_account_set_facts_and_only_recorded_once(self):
        NOTES.clear()
        view = B.judge(DEPTS, self.UNUSED, "purchase")
        self.assertTrue(B.skip_on_line("C1", "S1", "purchase", view, record=False))
        self.assertEqual(NOTES, {})                                   # 只重问那一次不记
        self.assertTrue(B.skip_on_line("C1", "S1", "purchase", view))
        self.assertEqual(NOTES, {("C1", "S1", B.BASELINE_NOTE + "purchase"): view["fingerprint"]})
        changed = B.judge(DEPTS + [{"code": "NEW", "name": ""}], self.UNUSED, "purchase")
        self.assertFalse(B.skip_on_line("C1", "S1", "purchase", changed))  # 主档变了：恢复出这一步，基准不改
        self.assertEqual(NOTES[("C1", "S1", B.BASELINE_NOTE + "purchase")], view["fingerprint"])

    def test_directions_are_judged_separately(self):
        found = usage(RR={"": 100}, IV={"SUTI": 100})
        self.assertTrue(B.line_skip(B.judge(DEPTS, found, "purchase"), ""))
        self.assertFalse(B.line_skip(B.judge(DEPTS, found, "sales"), ""))


class Hook(unittest.TestCase):
    def test_batch_department_only_for_the_same_connection_and_account_set(self):
        ROWS["H1"] = types.SimpleNamespace(push_connection="C1", push_account_set=r"S:\69EXP\69SINCER",
                                           push_department="SUTI", get=lambda key, default=None: "SUTI" if key == "push_department" else None)
        self.assertEqual(D.fixed_for("H1", "C1", r"s:/69exp/69sincer/"), {"department": "SUTI"})
        self.assertEqual(D.fixed_for("H1", "C1", r"S:\69EXP\OTHER"), {})
        self.assertEqual(D.fixed_for("H1", "C2", r"S:\69EXP\69SINCER"), {})
        # D-210：对话选的是 B、票上去向还是 A，部门是按 B 选的：推往 B 才用（几条连接上的几处都算），推往票上的 A 不用
        places = json.dumps([["C1", r"S:\69EXP\B"], ["C9", r"Z:\B"]])
        ROWS["H3"] = types.SimpleNamespace(push_connection="C1", push_account_set=r"S:\69EXP\A", push_department="SUTI",
                                           get=lambda key, default=None: {"push_department": "SUTI", "push_department_book": places}.get(key))
        self.assertEqual([D.fixed_for("H3", *place) for place in (("C1", r"s:/69exp/b/"), ("C9", r"Z:\B"), ("C1", r"S:\69EXP\A"), ("C2", r"S:\69EXP\B"))],
                         [{"department": "SUTI"}, {"department": "SUTI"}, {}, {}])
        # 选完以后另一台电脑才用另一条连接报上同一本，又恰好挑它写：按账套的文件号认得出是同一本，部门照带；文件号不同、没报文件号的不猜（12-29）
        rows = {"C1": [{"source_id": r"S:\69EXP\B", "attributes": {"book_uid": "U-B"}}, {"source_id": r"S:\69EXP\A", "attributes": {"book_uid": "U-A"}}],
                "C9": [], "C5": [{"source_id": r"\\SRV\69EXP\B", "attributes": {"book_uid": "u-b"}}, {"source_id": r"X:\OTHER", "attributes": {}}]}
        with mock.patch.object(POOL, "catalog", lambda connection: rows.get(connection, [])):
            self.assertEqual([D.fixed_for("H3", *place) for place in (("C5", r"\\srv\69exp\b"), ("C5", r"X:\OTHER"), ("C1", r"S:\69EXP\A"), ("C7", r"S:\69EXP\B"))],
                             [{"department": "SUTI"}, {}, {}, {}])
        ROWS["H2"] = None
        self.assertEqual(D.fixed_for("H2", "C1", r"S:\69EXP\69SINCER"), {})


class SubmitPickAccount(unittest.TestCase):
    """编辑页提交没记账套的票：「新建录入」同一弹窗的「只选账套」也出部门格（12-15 主会话定），选的部门连同去向记到票上。"""

    SET = r"S:\69EXP\69SINCER"

    def setUp(self):
        WRITES.clear()
        TICKETS.clear()
        TICKETS["N1"] = types.SimpleNamespace(name="N1", push_connection=None, push_account_set=None)
        TICKETS["N2"] = types.SimpleNamespace(name="N2", push_connection="C1", push_account_set=r"S:\69EXP\OTHER")
        TICKETS["N3"] = types.SimpleNamespace(name="N3", push_connection="C1", push_account_set=r"s:/69exp/69sincer/")
        self.view = mock.patch.object(B, "view", lambda c, a, d: B.judge(DEPTS, None, d))
        self.view.start()
        self.addCleanup(self.view.stop)

    def test_the_chosen_department_and_target_go_on_tickets_without_another_account_set(self):
        self.assertEqual(D.choose_for(["N1", "N2", "N3", "N1"], "C1", self.SET, "purchase", "SUTI"), 2)
        self.assertEqual([(row[1], row[2]["push_department"]) for row in WRITES], [("N1", "SUTI"), ("N3", "SUTI")])
        self.assertEqual(WRITES[0][2]["push_connection"], "C1")
        self.assertEqual(WRITES[0][2]["push_account_set"], self.SET)
        # 记上之后推往同一连接、同一账套时钩子按它给
        ROWS["N1"] = types.SimpleNamespace(push_connection="C1", push_account_set=self.SET, push_department="SUTI",
                                           get=lambda key, default=None: "SUTI" if key == "push_department" else None)
        self.assertEqual(D.fixed_for("N1", "C1", self.SET), {"department": "SUTI"})

    def test_no_department_is_a_valid_choice_and_values_off_the_list_are_dropped(self):
        self.assertEqual(D.choose_for(["N1"], "C1", self.SET, "sales", B.NONE), 1)
        self.assertEqual(WRITES[-1][2]["push_department"], B.NONE)
        WRITES.clear()
        self.assertEqual(D.choose_for(["N1"], "C1", self.SET, "purchase", "FORGED"), 0)
        self.assertEqual(D.choose_for(["N1"], "C1", "", "purchase", "SUTI"), 0)
        self.assertEqual(WRITES, [])

    def test_the_web_dialog_passes_the_ticket_direction_and_records_the_department(self):
        upload = (APP / "public/desk/intake-upload.js").read_text(encoding="utf-8")
        choices = (APP / "public/desk/intake-choices.js").read_text(encoding="utf-8")
        self.assertIn("direction: direction || null, on_close: () => resolve(null)", upload)
        self.assertIn('const key = `${target.connection?.name || ""}\\n${direction || ""}`;', upload)
        self.assertIn('p.call(PUSH + "choose_batch_department"', upload)
        self.assertIn('if (account_only?.direction) picked.direction = account_only.direction === "sales" ? "sales" : "purchase";',
                      choices)
        # 部门格不打星号、不挡「继续」（用户 12-17）；「不记部门」显示翻好的名称；没有部门时只有它并预选（12-18）
        self.assertNotIn("department_view?.required", choices)
        self.assertNotIn('"department", "reqd"', choices)
        self.assertNotIn("No Data", choices)
        targets = (APP / "public/desk/targets.js").read_text(encoding="utf-8")
        self.assertIn('label: row.code === DEPARTMENT_NONE ? __("cowork.department.none")', targets)
        self.assertIn("const options = view?.options?.length ? view.options : [{code: DEPARTMENT_NONE}];", targets)

    def test_one_rule_for_every_entry_with_and_without_departments(self):
        # 用户 12-18：「这个套账有部门就有选项部门+不记部门；这个套账无部门网页就只默认选项不记部门，其它入口无部门的不出选择」
        for web in (True, False):
            self.assertEqual([row["code"] for row in B.offered(DEPTS, web=web)], [B.NONE, "SUTI", "MIN"])
        for departments in (None, []):
            self.assertEqual(B.offered(departments, web=True), [{"code": B.NONE}])
            self.assertEqual(B.offered(departments, web=False), [])  # LINE、CC 各卡、CC 定时任务页：不出这一格
            self.assertEqual(B.judge(departments, None, "purchase")["state"], B.HIDDEN)  # LINE、CC 卡读它：不问

    def test_the_web_dialog_lists_none_and_the_masters_and_preselects_by_direction(self):
        empty = B.dialog(B.judge([], None, "purchase"))
        self.assertEqual(empty, {"state": B.SHOWN, "options": [{"code": B.NONE}], "preselect": B.NONE, "required": False})
        # 还没读到部门主档：可能有部门，只列「不记部门」、不预选（预选了读回后会按「不记部门」写、要求载荷 24 版）
        unread = B.dialog(B.judge(None, None, "purchase"))
        self.assertEqual((unread["options"], unread["preselect"]), ([{"code": B.NONE}], ""))
        shown = B.dialog(B.judge(DEPTS, None, "purchase"))
        self.assertEqual([row["code"] for row in shown["options"]], [B.NONE, "SUTI", "MIN"])
        self.assertEqual((shown["required"], shown["preselect"]), (False, ""))
        unused = B.dialog(B.judge(DEPTS, usage(RR={"": 30}), "purchase"))
        self.assertEqual((unused["preselect"], unused["required"]), (B.NONE, False))
        self.assertEqual(B.dialog(B.judge(DEPTS, usage(IV={"MIN": 30}), "sales"))["preselect"], "MIN")  # 按进 / 销分别判
        self.assertEqual(B.dialog(B.judge(DEPTS, usage(IV={"MIN": 30}), "purchase"))["preselect"], "")


class Rules(unittest.TestCase):
    CONFIG = {"reported_departments": DEPTS}

    def _resolve(self, fixed=None, remembered=None):
        fields = {"seller_name": "A", "seller_tax": "", "posting_payment_manual": "credit"}
        return C.resolve(fields, direction="purchase", posting_kind="service", config=self.CONFIG,
                         remembered=remembered or {}, account_resolved=True, fixed=fixed)

    def test_batch_department_beats_the_old_account_memory(self):
        result = self._resolve({"department": "MIN"}, {"department": {"*": "SUTI"}})
        self.assertEqual(result["applied"]["department"], "MIN")
        payload = C.apply_to_payload({"direction": "purchase", "supplier": {}, "items": []}, result["applied"])
        self.assertEqual((payload["depcod"], payload["payload_version"]), ("MIN", 2))

    def test_no_department_writes_explicitly_empty_and_bumps_the_version(self):
        result = self._resolve({"department": C.DEPARTMENT_NONE}, {"department": {"*": "SUTI"}})
        self.assertNotIn("department", result["applied"])
        payload = C.apply_to_payload({"direction": "purchase", "supplier": {}, "items": []}, result["applied"])
        self.assertTrue(payload["depcod_none"])
        self.assertNotIn("depcod", payload)
        self.assertEqual(payload["payload_version"], common.DEPARTMENT_NONE_PAYLOAD_VERSION)

    def test_no_departments_at_all_writes_no_department_without_the_newer_payload(self):
        # 用户 12-18：账套一个部门都没有，写入自动不记部门；网页那一格预选的「不记部门」不要求载荷 24 版（旧版 CC 桌面版照写）
        fields = {"seller_name": "A", "seller_tax": "", "posting_payment_manual": "credit"}
        for config in ({"reported_departments": []}, {}):
            result = C.resolve(fields, direction="purchase", posting_kind="service", config=config, remembered={},
                               account_resolved=True, fixed={"department": C.DEPARTMENT_NONE})
            self.assertNotIn("department_none", result["applied"])
            self.assertNotIn("department", result["applied"])
            payload = C.apply_to_payload({"direction": "purchase", "supplier": {}, "items": []}, result["applied"])
            self.assertNotIn("depcod_none", payload)
            self.assertNotIn("depcod", payload)
            self.assertLess(payload.get("payload_version", 1), common.DEPARTMENT_NONE_PAYLOAD_VERSION)

    def test_a_remembered_none_is_not_a_batch_choice(self):
        # 只有这一批（fixed）选的「不记部门」才算；账套记忆里不会有、有也不当真
        result = self._resolve(None, {"department": {"*": C.DEPARTMENT_NONE}})
        self.assertNotIn("department_none", result["applied"])

    def test_a_code_gone_from_the_master_falls_back_to_the_old_rule(self):
        result = self._resolve({"department": "GONE"})
        self.assertNotIn("department", result["applied"])
        self.assertEqual(result["needed"], [])

    def test_without_a_batch_choice_the_old_rule_holds(self):
        self.assertEqual(self._resolve(None, {"department": {"*": "SUTI"}})["applied"]["department"], "SUTI")
        self.assertNotIn("department", self._resolve(None, {})["applied"])


class Usage(unittest.TestCase):
    def test_sanitize_keeps_four_kinds_and_counts(self):
        found = report_rules.sanitize_department_usage({
            "IV": {"SUTI": "3046", "": 137, "X" * 21: 5, "BAD": "x", "ZERO": 0}, "RE": {"SUTI": 9}, "RR": "nope"})
        self.assertEqual(found, {"IV": {"SUTI": 3046, "": 137}})
        self.assertEqual(report_rules.sanitize_department_usage(None), {})


class FolderPreset(unittest.TestCase):
    def test_the_folder_contract_spells_no_department_the_same(self):
        self.assertEqual(contracts.DEPARTMENT_NONE, C.DEPARTMENT_NONE)

    def test_no_department_is_not_kept_for_a_book_without_departments(self):
        # 12-18：读过、一个部门都没有时网页那一格自动选上的「不记部门」不存进任务（以后加了部门照旧口径，不一直按不记部门写）
        self.assertEqual(contracts.defaults({"department": "__none__"}, direction="purchase", posting_kind="service",
                                            departments=set()), {})
        self.assertEqual(contracts.defaults({"department": "__none__"}, direction="purchase", posting_kind="service",
                                            departments={"SUTI"}), {"department": "__none__"})

    def test_no_department_is_always_a_valid_preset(self):
        found = contracts.defaults({"department": C.DEPARTMENT_NONE}, direction="purchase", posting_kind="service",
                                   departments={"SUTI"})
        self.assertEqual(found, {"department": C.DEPARTMENT_NONE})
        with self.assertRaises(contracts.ContractError):
            contracts.defaults({"department": "FAKE"}, direction="purchase", posting_kind="service", departments={"SUTI"})


if __name__ == "__main__":
    unittest.main()
