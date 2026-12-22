"""对账失败给用户的提示：一时的系统问题、数据问题、程序错误各说各的。离线：不连站点。"""
import unittest
from unittest.mock import Mock, patch

import frappe

from pearnly_cowork.recon_center import jobs


class FailureText(unittest.TestCase):
	def text(self, error):
		with patch.object(jobs.frappe, "_", side_effect=lambda key: key):
			return jobs._failure_text(error, lambda error: f"data: {error}")

	def test_a_passing_database_problem_says_busy_and_try_later(self):
		for error in (frappe.QueryTimeoutError("lock"), frappe.QueryDeadlockError("deadlock"), ConnectionError("redis"),
				TimeoutError("slow")):
			self.assertEqual(self.text(error), "reconciliation.system_busy")

	def test_too_many_files_says_how_many_are_allowed(self):
		# 限制整改 M34（12-22）：201 份原来回「请上传两份文件」
		sides = {"left": [("r.pdf", b"x")], "right": [(f"{n}.jpg", b"x") for n in range(jobs.MAX_FILES)]}
		with patch.object(jobs, "_", side_effect=lambda key: key + " {0}"), patch.dict(jobs.KINDS, {"vat": Mock()}), \
				patch.object(jobs.scope, "default_workspace", return_value="WS1"), \
				patch.object(jobs.frappe, "throw", side_effect=lambda text: (_ for _ in ()).throw(ValueError(text))):
			with self.assertRaisesRegex(ValueError, f"reconciliation.files_too_many {jobs.MAX_FILES}"):
				jobs.start("vat", "", sides)

	def test_a_data_problem_says_what_is_wrong(self):
		self.assertEqual(self.text(frappe.ValidationError("bad file")), "data: bad file")
		self.assertEqual(self.text(ValueError("bad value")), "data: bad value")

	def test_a_program_error_is_not_called_busy(self):
		# 2026-10-02 多人压测 B08-01：TypeError 被说成「系统繁忙、稍后重试」，重试照样失败。
		for error in (TypeError("unsupported operand"), KeyError("rows"), AttributeError("balance")):
			self.assertEqual(self.text(error), "reconciliation.program_error")


if __name__ == "__main__":
	unittest.main()
