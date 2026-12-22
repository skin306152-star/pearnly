"""给全员勾「看全部记录」的退路脚本（`grant-all-records.py`）：不连库的检查——给谁勾、默认不写、指纹对不上不写、别的角色一变就整批撤回。
真库上的演练 / 真写在实验栈跑过（记录见 docs/work/2026-12-22-erp-own-records.md）。"""
import contextlib
import io
import json
from pathlib import Path
import runpy
import sys
import types
import unittest
from unittest import mock

script = runpy.run_path(str(Path(__file__).with_name("grant-all-records.py")))
ALL, ADMIN, JOB, OTHER = "ERP All Records", "ERP Admin", "ERP Menu purchase", "Desk User"


class Site:
    """最小站点替身：账号、角色、提交与撤回；``drop`` 模拟保存时框架顺手去掉别的角色。"""

    def __init__(self, drop=False):
        self.users = {"boss@x": [1, {ADMIN, JOB}], "a@x": [1, {JOB, OTHER}], "b@x": [1, {JOB, ALL}], "off@x": [0, {JOB}],
                      "plain@x": [1, {OTHER}]}
        self.saved, self.drop, self.commits, self.log = json.dumps(self._state()), drop, 0, []

    def _state(self):
        return {name: [on, sorted(roles)] for name, (on, roles) in self.users.items()}

    def rollback(self):
        self.users = {name: [on, set(roles)] for name, (on, roles) in json.loads(self.saved).items()}

    def commit(self):
        self.commits += 1
        self.saved = json.dumps(self._state())

    def get_all(self, doctype, filters, fields=None, pluck=None, limit_page_length=None):
        row = lambda **values: types.SimpleNamespace(**values)  # noqa: E731
        if doctype == "User":
            return [row(name=name, enabled=self.users[name][0]) for name in filters["name"][1] if name in self.users]
        wanted = filters.get("parent")
        names = self.users if wanted is None else wanted[1] if isinstance(wanted, list) else [wanted]
        rows = [row(parent=name, role=role) for name in names if name in self.users for role in sorted(self.users[name][1])
                if "role" not in filters or role in filters["role"][1]]
        return [getattr(item, pluck) for item in rows] if pluck else rows

    def get_doc(self, _doctype, name):
        added = []

        def save(ignore_permissions):
            self.users[name][1].update(added)
            if self.drop:
                self.users[name][1].discard(OTHER)

        return types.SimpleNamespace(append=lambda _field, value: added.append(value["role"]), save=save)


class Grant(unittest.TestCase):
    def run_script(self, site, *argv, role_exists=True, product="erp"):
        db = types.SimpleNamespace(exists=lambda *a: role_exists, commit=site.commit, rollback=site.rollback)
        frappe = types.SimpleNamespace(init=lambda **k: None, connect=lambda: None, destroy=lambda: None, set_user=lambda u: None,
                                       clear_cache=lambda: None, conf={"pearnly_product": product}, db=db, get_all=site.get_all,
                                       get_doc=site.get_doc)
        facts = ({JOB, ALL}, (ADMIN, "System Manager"), ALL, lambda user: ALL not in site.users[user][1])
        out = io.StringIO()
        patched = {} if product != "erp" else {"_product": lambda _frappe: facts}
        with mock.patch.dict(sys.modules, {"frappe": frappe}), mock.patch.dict(script["main"].__globals__, patched), \
                contextlib.redirect_stdout(out), mock.patch.object(script["os"], "chdir") as entered:
            code = script["main"](["--site", "s", *argv])
        entered.assert_called_once_with("/home/frappe/frappe-bench/sites")  # 从哪个目录起都能跑（框架按当前目录找日志）
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.startswith("{")]
        return code, {line["list"]: line for line in lines}, out.getvalue()

    def test_the_default_run_lists_and_writes_nothing(self):
        site = Site()
        before = site._state()
        code, lists, text = self.run_script(site)
        self.assertEqual((code, site._state(), site.commits), (0, before, 0))
        self.assertEqual({key: lists["before"][key] for key in ("grant", "held", "admins", "disabled")},
                         {"grant": ["a@x"], "held": ["b@x"], "admins": ["boss@x"], "disabled": ["off@x"]})
        self.assertNotIn("after", lists)
        self.assertIn("没有写库", text)

    def test_execute_needs_the_plan_the_user_saw(self):
        site = Site()
        plan = self.run_script(site)[1]["before"]["plan"]
        self.assertEqual((self.run_script(site, "--execute")[0], site.commits), (2, 0))
        site.users["new@x"] = [1, {JOB}]  # 用户看过名单之后又加了人
        site.commit()
        self.assertEqual((self.run_script(site, "--execute", "--plan", plan)[0], site.commits), (2, 1))
        self.assertNotIn(ALL, site.users["a@x"][1])

    def test_execute_adds_only_this_role_and_a_second_run_has_nothing_left(self):
        site = Site()
        before = site._state()
        code, lists, _text = self.run_script(site, "--execute", "--plan", self.run_script(site)[1]["before"]["plan"])
        self.assertEqual((code, site.commits), (0, 1))
        self.assertEqual((lists["before"]["grant"], lists["after"]["granted"], lists["after"]["held"], lists["after"]["still_own_only"]),
                         (["a@x"], ["a@x"], ["a@x", "b@x"], []))
        self.assertEqual(site._state(), {**before, "a@x": [1, sorted({JOB, OTHER, ALL})]})
        self.assertEqual(self.run_script(site)[1]["before"]["grant"], [])

    def test_any_other_role_changing_takes_the_whole_batch_back(self):
        site = Site(drop=True)
        before, plan = site._state(), self.run_script(site)[1]["before"]["plan"]
        with self.assertRaises(RuntimeError):
            self.run_script(site, "--execute", "--plan", plan)
        self.assertEqual((site._state(), site.commits), (before, 0))

    def test_sites_without_the_role_or_product_are_refused(self):
        self.assertEqual(self.run_script(Site(), role_exists=False)[0], 3)
        with self.assertRaises(SystemExit):
            self.run_script(Site(), product="dms")

    def test_the_script_says_a_real_run_needs_the_users_word(self):
        text = Path(__file__).with_name("grant-all-records.py").read_text(encoding="utf-8")
        self.assertIn("用户点头才能跑", text.split('"""')[1])


if __name__ == "__main__":
    unittest.main()
