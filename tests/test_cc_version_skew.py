#!/usr/bin/env python3
"""新服务端 + 线上旧版 CC 桌面版过渡期检查（scripts/check-cc-version-skew.py）的单测。

用仓库历史里真实的两个点：线上 1.12.27 的发版提交 197814a22（认到载荷 23）与 12-12 发布标记 af7519e1f（服务端最高盖 23），
以及本提交（服务端已会盖 24 / 25 / 26）。
"""
import copy
import importlib.util
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("cc_version_skew", ROOT / "scripts" / "check-cc-version-skew.py")
skew = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(skew)

LIVE_12727 = {"version": "1.12.27", "source_sha": "197814a22a9f743713f1eb35e32db730efc0a009", "accepted": {}}
RELEASE_1212 = "af7519e1feeccf51c98c7fabdf7f3d6c27828008"


def _have(sha):
    return bool(skew.git("cat-file", "-t", sha, check=False).strip())


@unittest.skipUnless(_have(LIVE_12727["source_sha"]) and _have(RELEASE_1212), "需要完整历史（CI 的 checkout 是 fetch-depth 0）")
class SkewTest(unittest.TestCase):
    def test_live_contract_parsed(self):
        self.assertEqual(max(skew.cc_supported(LIVE_12727["source_sha"])), 23)
        self.assertIn("negallow", skew.guided_keys(LIVE_12727["source_sha"], skew.CONTRACT)["line"])

    def test_server_versions_found_everywhere(self):
        found = skew.server_versions("HEAD")
        for version in (4, 6, 16, 20, 21, 26):
            self.assertIn(version, found, version)
        self.assertFalse(any(skew._is_test(path) for rows in found.values() for path, _ in rows))

    def test_old_release_had_no_gap(self):
        self.assertEqual(skew.skew(RELEASE_1212, LIVE_12727)["gaps"], [])

    def test_this_batch_gap_and_acceptance(self):
        result = skew.skew("HEAD", LIVE_12727)
        gaps = {g["version"]: g for g in result["gaps"]}
        self.assertTrue({24, 25, 26} <= set(gaps), sorted(gaps))
        self.assertTrue(any("common.py" in site for site in gaps[26]["sites"]), gaps[26]["sites"])
        reg = copy.deepcopy(LIVE_12727)
        reg["accepted"] = {str(v): "先发 CC 1.12.49" for v in gaps}
        self.assertTrue(all(g["accepted"] for g in skew.skew("HEAD", reg)["gaps"]))
        text = "\n".join(skew.render(result))
        self.assertIn("载荷 26", text)
        self.assertIn("未登记处置", text)

    def test_registry_is_checked(self):
        self.assertEqual(skew.registry_problems(LIVE_12727), [])
        wrong = dict(LIVE_12727, version="1.12.49")
        self.assertTrue(skew.registry_problems(wrong))
        self.assertTrue(skew.registry_problems(dict(LIVE_12727, source_sha="197814a22")))
        self.assertTrue(skew.registry_problems(dict(LIVE_12727, accepted={"x": "y"})))

    def test_repository_registry_is_valid(self):
        self.assertEqual(skew.registry_problems(skew.load_registry()), [])

    def test_report_mode_never_blocks(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(skew.main(["--report"]), 0)


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
