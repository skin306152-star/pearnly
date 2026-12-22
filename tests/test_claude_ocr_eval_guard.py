"""评测 / 测试脚本不走生产识别服务（12-15，``scripts/claude-ocr/eval_guard.py``；起因 12-14 回放误经生产 claude-ocr 服务真读 5.19 美元）。
生产服务与评测是同一把密钥，按路拦：带着生产服务地址 / 令牌 / 指纹真读就拒绝，回放一律拿掉。纯离线，不连甲骨文、不花钱。"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "claude-ocr"))
import eval_guard  # noqa: E402


class EvalGuard(unittest.TestCase):
    def test_a_real_read_carrying_the_production_route_is_refused(self):
        for name in eval_guard.PRODUCTION_ROUTE:
            env = {name: "x", "PEARNLY_ANTHROPIC_API_KEY": "sk-ant-eval"}
            with self.assertRaises(eval_guard.ProductionRoute) as caught:
                eval_guard.check(env)
            self.assertEqual(caught.exception.code, 2)
            self.assertIn(name, str(caught.exception))

    def test_the_refusal_names_the_variable_and_how_to_run(self):
        with self.assertRaises(eval_guard.ProductionRoute) as caught:
            eval_guard.check({"PEARNLY_CLAUDE_OCR_TOKEN": "t", "PEARNLY_CLAUDE_OCR_URL": ""})
        text = str(caught.exception)
        self.assertIn("PEARNLY_CLAUDE_OCR_TOKEN is set", text)
        self.assertNotIn("PEARNLY_CLAUDE_OCR_URL", text)  # 空值不算
        self.assertIn("--replay", text)
        self.assertIn("unset PEARNLY_CLAUDE_OCR_TOKEN", text)
        self.assertIn("GATE_DIRECT_KEY_FILE=/opt/pearnly-claude-eval/anthropic.key", text)

    def test_a_direct_read_with_only_a_key_runs(self):
        env = {"PEARNLY_ANTHROPIC_API_KEY": "sk-ant-eval", "PEARNLY_CLAUDE_OCR_URL": "  "}
        self.assertEqual(eval_guard.check(env), [])
        self.assertEqual(env["PEARNLY_ANTHROPIC_API_KEY"], "sk-ant-eval")

    def test_a_replay_drops_the_route_and_the_key(self):
        env = {"PEARNLY_CLAUDE_OCR_URL": "https://127.0.0.1:8443", "PEARNLY_CLAUDE_OCR_TOKEN": "t", "PEARNLY_ANTHROPIC_API_KEY": "sk-ant-x"}
        self.assertEqual(eval_guard.check(env, replay=True), ["PEARNLY_CLAUDE_OCR_URL", "PEARNLY_CLAUDE_OCR_TOKEN"])
        self.assertEqual(env, {"PEARNLY_ANTHROPIC_API_KEY": eval_guard.REPLAY_KEY})

    def test_gate_checks_before_it_reads_anything(self):
        source = (ROOT / "scripts/claude-ocr/gate.py").read_text(encoding="utf-8")
        main = source[source.index("def main():"):]
        self.assertLess(main.index("eval_guard.check(os.environ"), main.index('{"invoices": invoices, "recon": recon}'))
        self.assertNotIn("PEARNLY_CLAUDE_OCR_URL=", source)

    def test_run_gate_refuses_a_real_read_without_the_evaluation_key_before_connecting(self):
        env = {k: v for k, v in os.environ.items() if k != "GATE_DIRECT_KEY_FILE"}
        env["HOME"] = "/nonexistent"  # 万一往下走也连不上甲骨文
        done = subprocess.run(["bash", str(ROOT / "scripts/claude-ocr/run-gate.sh"), "invoices", "--set", "test", "--cap", "1"],
                              env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("GATE_DIRECT_KEY_FILE is not set", done.stderr)
        self.assertIn("--replay", done.stderr)
        self.assertIn("run-gate.sh invoices --set test --cap 1", done.stderr)  # 给出原样参数的正确跑法
        # 回放两种写法（--replay DIR / --replay=DIR）都不要求密钥：不在同步前拒绝（这里只看本地那段的判断，不真连甲骨文）
        sh = (ROOT / "scripts/claude-ocr/run-gate.sh").read_text(encoding="utf-8")
        head = sh[:sh.index("[[ -n \"${GATE_SKIP_SYNC")]
        for form in (["--replay", "/runs/r"], ["--replay=/runs/r"]):
            probe = subprocess.run(["bash", "-c", head.split("set -euo pipefail", 1)[1] + "\necho PASSED", "run-gate.sh",
                                    "invoices", "--set", "test", *form], env=env, capture_output=True, text=True, timeout=30)
            self.assertIn("PASSED", probe.stdout, (form, probe.stderr))
        self.assertNotIn("PEARNLY_CLAUDE_OCR_URL=", sh)
        self.assertIn("scripts/claude-ocr/eval_guard.py", sh)  # 随 gate.py 一起同步到甲骨文


class Budget(unittest.TestCase):
    """12-22：评测把线上共用的余额跑空、线上识别停摆。真读每次调用前核单次与当日上限，余额不足整轮停。"""

    def setUp(self):
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path, self.calls = eval_guard.day_file(folder.name), []

    def call(self, usd=1.0, error=None):
        def run(client, model, kind):
            self.calls.append(model)
            if error:
                raise error
            return {"kind": kind}, {"usd": usd}
        return run

    def test_a_run_stops_at_its_own_cap(self):
        call = eval_guard.Meter(self.path, 2).wrap(self.call())
        self.assertEqual(call(None, "haiku", "voucher"), ({"kind": "voucher"}, {"usd": 1.0}))
        call(None, "opus", "voucher")
        with self.assertRaises(eval_guard.BudgetStop) as caught:
            call(None, "opus", "voucher")
        self.assertEqual((len(self.calls), caught.exception.code, isinstance(caught.exception, Exception)), (2, 3, False))

    def test_the_day_counts_every_window(self):
        eval_guard.Meter(self.path, 99).wrap(self.call(15))(None, "opus", "voucher")
        other = eval_guard.Meter(self.path, 99).wrap(self.call(5))
        other(None, "opus", "voucher")
        with self.assertRaises(eval_guard.BudgetStop) as caught:
            other(None, "opus", "voucher")
        self.assertIn("20.00 USD", str(caught.exception))
        eval_guard.Meter(self.path, 99, 30).wrap(self.call(5))(None, "opus", "voucher")

    def test_a_used_up_balance_stops_everything_at_once(self):
        call = eval_guard.Meter(self.path, 99).wrap(self.call(error=RuntimeError("Your credit balance is too low to access")))
        for _ in range(2):
            with self.assertRaises(eval_guard.BudgetStop):
                call(None, "haiku", "voucher")
        self.assertEqual(len(self.calls), 1)  # 不再逐份试
        with self.assertRaises(RuntimeError):
            eval_guard.Meter(self.path, 99).wrap(self.call(error=RuntimeError("overloaded")))(None, "haiku", "voucher")

    def test_nothing_runs_when_the_minimal_request_fails(self):
        from types import SimpleNamespace

        def refuse(**_kwargs):
            raise RuntimeError("credit balance is too low")
        with self.assertRaises(eval_guard.BudgetStop):
            eval_guard.preflight(SimpleNamespace(messages=SimpleNamespace(create=refuse)), "haiku")
        source = (ROOT / "scripts/claude-ocr/gate.py").read_text(encoding="utf-8")
        main = source[source.index("def main():"):]
        self.assertLess(main.index("eval_guard.preflight("), main.index('{"invoices": invoices, "recon": recon}'))
        self.assertLess(main.index("eval_guard.Meter("), main.index('{"invoices": invoices, "recon": recon}'))


if __name__ == "__main__":
    unittest.main()
