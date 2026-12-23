"""测试覆盖闸门（`scripts/check-test-coverage.py`）自己的测试：在临时仓库里摆出各种情况，看它拦不拦。"""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_test_coverage", ROOT / "scripts" / "check-test-coverage.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

WORKFLOW = """name: Development checks
jobs:
  checks:
    steps:
      - name: one
        run: python3 tests/test_direct.py
      - name: block
        run: |
          python3 scripts/check-lane.py
          node tests/other.cjs
"""


class Coverage(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        for folder in (".github/workflows", "tests", "scripts/tests"):
            (self.root / folder).mkdir(parents=True)
        (self.root / ".github/workflows/development.yml").write_text(WORKFLOW)
        (self.root / "scripts/ci-candidate-checks.sh").write_text('offline_py "$IMAGE" /candidate/tests/test_candidate.py\n')
        (self.root / "scripts/check-lane.py").write_text('TESTS = ["tests/test_via_script.py"]\n')
        for name in ("test_direct.py", "test_candidate.py", "test_via_script.py"):
            self.touch(name)

    def touch(self, name, text="import unittest\n"):
        (self.root / "tests" / name).write_text(text)

    def tables(self, exempt="", baseline=""):
        (self.root / "scripts/tests/not-in-ci.tsv").write_text(exempt)
        (self.root / "scripts/tests/orphan-baseline.txt").write_text(baseline)

    def check(self, base="origin/main"):
        return gate.check(self.root, base=base)

    def test_workflow_candidate_and_listed_script_count_as_run(self):
        self.tables()
        problems, state = self.check()
        self.assertEqual(problems, [])
        self.assertEqual(state["ran"], {"test_direct.py": "development.yml", "test_candidate.py": "ci-candidate-checks.sh",
                                        "test_via_script.py": "scripts/check-lane.py"})

    def test_a_new_test_nobody_runs_is_blocked(self):
        self.tables()
        self.touch("test_forgotten.py")
        problems, _ = self.check()
        self.assertEqual(len(problems), 1)
        self.assertIn("test_forgotten.py", problems[0])

    def test_imported_only_does_not_count(self):
        """被别的测试 import 借样例不算执行：它自己的用例没有跑。"""
        self.tables()
        self.touch("test_helper.py")
        self.touch("test_direct.py", "from test_helper import SAMPLE\n")
        problems, _ = self.check()
        self.assertTrue(any("test_helper.py" in line for line in problems))

    def test_a_js_test_must_be_named_by_a_step(self):
        """12-24：6 个 .cjs、1 个 .js 从没接进 CI，5 个红了没人知道。"""
        self.tables()
        for name in ("other.cjs", "test-forgotten.cjs", "test_old_page.js", "test-module.mjs"):
            self.touch(name, "")
        problems, state = self.check()
        self.assertEqual(state["ran"].get("other.cjs"), "development.yml")
        for name in ("test-forgotten.cjs", "test_old_page.js", "test-module.mjs"):
            self.assertEqual(sum(line.startswith(name + "：没有 CI 步骤执行它") for line in problems), 1, name)
        self.assertEqual(len(problems), 3)

    def test_a_js_test_commented_out_or_only_part_of_another_name_is_not_run(self):
        self.tables()
        self.touch("other.cjs", "")
        self.touch("test-a.cjs", "")
        flow = self.root / ".github/workflows/development.yml"
        for line in ("          # node tests/test-a.cjs\n", "          node tests/test-a.cjs.bak\n", "          node old/tests/test-a.cjs\n"):
            flow.write_text(WORKFLOW + line)
            self.assertTrue(any(problem.startswith("test-a.cjs") for problem in self.check()[0]), line)
        flow.write_text(WORKFLOW + "          node --test tests/test-a.cjs\n")
        self.assertEqual(self.check()[0], [])

    def test_tests_under_apps_and_scripts_must_be_run_too(self):
        """12-24：apps/ 与 scripts/ 下 25 个没人跑。同名文件各算各的；认路径、点分模块名、候选检查里的文件名。"""
        named = {"apps/core/core/pay/test_history.py": "core.pay.test_history", "scripts/production/test-gate.sh": "bash scripts/production/test-gate.sh",
                 "scripts/test-lab.py": 'for script in lab-init.py test-lab.py; do run "/workspace/scripts/$script"; done'}
        lost = ["apps/other/other/pay/test_history.py", "apps/core/core/pay/test_history_more.py", "scripts/production/test-lab.py", "scripts/test-old.cjs"]
        for path in [*named, *lost]:
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("")
        (self.root / ".github/workflows/development.yml").write_text(WORKFLOW + "          bash scripts/production/test-gate.sh\n")
        candidate = self.root / "scripts/ci-candidate-checks.sh"
        candidate.write_text(candidate.read_text() + named["scripts/test-lab.py"] + "\noffline_py -m unittest core.pay.test_history.Rules\n# test-old.cjs scripts/test-old.cjs\n")
        self.touch("other.cjs", "")
        self.tables()
        problems, state = self.check()
        self.assertEqual({path for path in state["ran"] if "/" in path}, set(named))
        self.assertEqual(sorted(line.split("：")[0] for line in problems), sorted(lost))
        self.tables(exempt="".join(f"{path}\t要真实站点\n" for path in lost))
        self.assertEqual(self.check()[0], [])

    def test_exemption_needs_a_reason_and_must_stay_true(self):
        self.touch("test_tool.py")
        self.tables(exempt="test_tool.py\t\n")
        self.assertTrue(any("没写原因" in line for line in self.check()[0]))
        self.tables(exempt="test_tool.py\t要旧仓源码\ntest_direct.py\t多余\ntest_gone.py\t已删\n")
        problems = self.check()[0]
        self.assertTrue(any("test_direct.py" in line and "删掉这一行" in line for line in problems))
        self.assertTrue(any("test_gone.py" in line and "已不存在" in line for line in problems))
        self.assertFalse(any("test_tool.py" in line for line in problems))

    def test_baseline_only_shrinks(self):
        self.touch("test_old.py")
        self.touch("test_other.py")
        self.tables(baseline="# comment\ntest_old.py\n")
        git = lambda *args: subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=self.root, check=True, capture_output=True)  # noqa: E731
        git("init", "-q")
        git("-c", "user.email=t@example.com", "-c", "user.name=t", "add", "-A")
        git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "base")
        git("tag", "base")
        self.assertEqual([line for line in self.check("base")[0] if "test_old.py" in line], [])
        self.tables(baseline="test_old.py\ntest_other.py\n")
        self.assertTrue(any("test_other.py" in line and "新加" in line for line in self.check("base")[0]))
        # 已经被 CI 跑到的还留在基线：要删掉
        self.tables(baseline="test_old.py\ntest_direct.py\n")
        self.assertTrue(any("test_direct.py" in line and "基线只许减少" in line for line in self.check("base")[0]))

    def test_nothing_is_written_after_the_main_entry(self):
        self.tables()
        entry = 'if __name__ == "__main__":\n    unittest.main()\n'
        self.touch("test_direct.py", "import unittest\n\n\n" + entry + "\n\nclass Late(unittest.TestCase):\n    pass\n")
        self.assertTrue(any("test_direct.py" in line and "Late" in line for line in self.check()[0]))
        self.touch("test_direct.py", "import unittest\n\n\nclass Fine(unittest.TestCase):\n    pass\n\n\n" + entry)
        self.assertEqual([line for line in self.check()[0] if "Fine" in line], [])

    def test_this_repository_passes(self):
        problems, state = gate.check(ROOT)
        self.assertEqual(problems, [])
        self.assertIn("test_check_test_coverage.py", state["ran"])


if __name__ == "__main__":
    unittest.main()
