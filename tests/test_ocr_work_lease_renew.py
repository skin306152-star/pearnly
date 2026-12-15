"""长文件分段读的过程中续租（12-14 识别第三车）：每写一次检查点（每读完一段）就把这份工作单的租约往后推，
免得巡检把还在读的任务当成死掉的再派一次（两份并行读同一份、重复付费，后存的以权限错误收场）。"""
import ast
import unittest
from pathlib import Path

WORK = Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/execution/work.py"


class LeaseRenewal(unittest.TestCase):
    def test_writing_a_checkpoint_extends_the_running_lease(self):
        tree = ast.parse(WORK.read_text(encoding="utf-8"))
        fn = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "checkpoint")
        source = ast.get_source_segment(WORK.read_text(encoding="utf-8"), fn)
        self.assertIn("SET lease_until=%s WHERE name=%s AND status='running'", source)
        self.assertIn("JOB_TIMEOUT + 60", source)
        # 续租在提交之前（同一次提交写进去）
        self.assertLess(source.index("lease_until"), source.rindex("frappe.db.commit()"))


if __name__ == "__main__":
    unittest.main()
