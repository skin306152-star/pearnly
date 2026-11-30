"""scripts/check-get-writes.py：只收 GET 的接口写了库却不提交（11-30）。判写库、判提交、Redis 不算写库、写库那层自己提交算已处理；
全仓当前命中都在基线里（基线只许减少）。

    python3 tests/test_check_get_writes.py
"""
import ast
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_get_writes", ROOT / "scripts/check-get-writes.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def first_function(source):
    return next(node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef))


class CheckGetWrites(unittest.TestCase):
    def test_db_writes_count_and_redis_writes_do_not(self):
        writes, _calls, commits = check._writes_in(first_function(
            "def f():\n    frappe.db.set_value('X', 'a', 'b', 1)\n    _store().set_value('k', 1)\n"
            "    frappe.cache.set_value('k', 1)\n    doc.insert()\n"))
        self.assertEqual([what for _line, what in writes], ["frappe.db.set_value", "doc.insert"])
        self.assertFalse(commits)

    def test_the_commit_flag_and_commit_count_as_handled(self):
        for body in ("    frappe.local.flags.commit = True\n", "    frappe.db.commit()\n"):
            _writes, _calls, commits = check._writes_in(first_function("def f():\n    doc.save()\n" + body))
            self.assertTrue(commits, body)

    def test_the_card_gets_of_the_guide_commit(self):
        # 引导取卡 / 搜索的 GET 由接口设提交标记（选项函数是按声明动态调的，静态追不到）
        index = check.Index()
        for name in ("guide_card", "guide_view", "guide_search"):
            self.assertTrue(check._follow(index, "pearnly_core.assistant.api", name, set(), 0)["commits"], name)
        # 读事件不整请求提交：要留的那两样由 `sessions._remember_context` 自己提交（基线里登记为误报）
        self.assertFalse(check._follow(index, "pearnly_core.assistant.api", "events", set(), 0)["commits"])
        # 取卡 / 搜索会调到引导的选项函数（动态，静态追不进去）：当作会写库，所以少了提交标记就会被拦
        for name in ("guide_view", "guide_search"):
            self.assertTrue(check._follow(index, "pearnly_core.assistant.api", name, set(), 0)["writes"], name)

    def test_the_whole_repo_has_no_new_hit(self):
        result = subprocess.run([sys.executable, str(ROOT / "scripts/check-get-writes.py")], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
