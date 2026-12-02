"""取号等锁闸门（scripts/check-series-lock.py）：认得出循环里逐条取号写库且循环内不提交 / 不预留号段，series-ok 标记豁免，
基线只许减少；主档同步的库存对齐与仓库新建已分段（12-02，docs/work/2026-12-02-series-lock-评估.md）。"""
import importlib.util
import json
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("check_series_lock", ROOT / "scripts/check-series-lock.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class SeriesLock(unittest.TestCase):
    def repo(self, files):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = pathlib.Path(folder.name)
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return root

    def test_loops_that_take_numbers_without_releasing_are_caught(self):
        root = self.repo({"apps/a/a/service.py": (
            "def sync(rows):\n"
            "    for row in rows:\n"                         # 2: 逐笔流水、不提交 → 拦
            "        stock.apply_movement(product=row)\n"
            "    for row in rows:\n"                         # 4: 逐条新建、每条提交 → 过
            "        frappe.get_doc(row).insert()\n"
            "        frappe.db.commit()\n"
            "    for row in rows:\n"                         # 7: 分段提交 → 过
            "        stock.apply_movement(product=row)\n"
            "        segment.advance()\n"
            "    for chunk in rows:\n"                       # 10: 先预留号段 → 过
            "        names = bulk.reserve('X', 5)\n"
            "        frappe.get_doc(chunk).insert()\n"
            "    for line in rows:  # series-ok: one document's lines\n"
            "        stock.apply_movement(product=line)\n"
            "    while rows:\n"                              # 15: 逐条新建 → 拦
            "        rows.pop().insert()\n"
            "    for row in rows:\n"                         # 17: list.insert(i, x) 不是建文档 → 过
            "        out.insert(0, row)\n"
            "    for row in rows:\n"                         # 19: 嵌套函数里的不算
            "        def later():\n"
            "            stock.apply_movement(product=row)\n"),
            "apps/a/a/test_flow.py": "for r in rows:\n    stock.apply_movement(product=r)\n",
            "apps/a/a/tests/x.py": "for r in rows:\n    stock.apply_movement(product=r)\n"})
        self.assertEqual(check.python_hits(root / "apps/a/a/service.py"), [2, 15])
        self.assertEqual(check.scan(root), {"apps/a/a/service.py": [2, 15]})

    def test_the_baseline_may_only_shrink(self):
        found = {"apps/a.py": [3, 9], "apps/b.py": [1]}
        self.assertEqual(check.compare(found, {"apps/a.py": 2, "apps/b.py": 1}), [])
        self.assertEqual(len(check.compare(found, {"apps/a.py": 1, "apps/b.py": 1})), 1)
        self.assertEqual(len(check.compare(found, {"apps/a.py": 2})), 1)

    def test_the_repository_is_within_its_baseline_and_the_master_sync_is_segmented(self):
        found = check.scan()
        baseline = json.loads(check.BASELINE.read_text(encoding="utf-8"))
        self.assertEqual(check.compare(found, baseline), [])
        masters = "apps/pearnly_erp_portal/pearnly_erp_portal/express/masters.py"
        self.assertNotIn(masters, found)        # 库存对齐分段提交
        self.assertNotIn(masters, baseline)     # 不靠基线放行
        stock = "apps/pearnly_erp_portal/pearnly_erp_portal/inventory/stock.py"
        self.assertNotIn(stock, found)          # 一张单的明细写明 series-ok


if __name__ == "__main__":
    unittest.main()
