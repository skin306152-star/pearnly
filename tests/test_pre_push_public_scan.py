"""共享 pre-push 钩子逐提交跑公开扫描（11-28：四个窗口推任务分支前漏扫，测试账号名、电脑名等推上了公开仓库）。

在临时仓库（本地裸仓当远端）里用真的 `git push` 走 `.githooks/pre-push`：
干净提交放行；带拦截字样的提交被拒并点名该提交；新分支只扫远端还没有的提交；改写历史后的强推同理；
删除分支不扫；main 快进照旧要求 CI 通过（gh 用桩）；本机字典缺失拒绝推送。
拦截样本全是假值，只写进临时字典，不出现在仓库的真实字典里。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FAKE_RULE = r"FAKE-HOST-[0-9]{4}"
FAKE_VALUE = "FAKE-HOST-" + "0042"


class PrePushPublicScan(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        (self.home / ".config" / "pearnly-public-scan").mkdir(parents=True)
        self.dictionary = self.home / ".config" / "pearnly-public-scan" / "dictionary.txt"
        self.dictionary.write_text("# test dictionary\n" + FAKE_RULE + "\n", encoding="utf-8")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text("#!/bin/sh\necho success\n", encoding="utf-8")
        gh.chmod(0o755)
        self.env = {**os.environ, "HOME": str(self.home), "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        self.remote = self.tmp / "remote.git"
        self.repo = self.tmp / "work"
        subprocess.run(["git", "-c", "core.quotepath=off", "init", "-q", "--bare", "-b", "main", str(self.remote)],
                       check=True, env=self.env)
        subprocess.run(["git", "-c", "core.quotepath=off", "init", "-q", "-b", "main", str(self.repo)], check=True, env=self.env)
        self.git("remote", "add", "origin", str(self.remote))
        (self.repo / "scripts").mkdir()
        shutil.copy(ROOT / "scripts" / "public-scan.py", self.repo / "scripts" / "public-scan.py")
        self.git("add", "scripts", hooks=False)
        # History already on the remote is not rescanned, even when it holds a blocked value.
        self.commit("base.txt", f"old {FAKE_VALUE}\n", hooks=False)
        self.git("push", "-q", "origin", "main", hooks=False)
        self.git("config", "core.hooksPath", str(ROOT / ".githooks"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def git(self, *args, hooks=True, check=True):
        prefix = ["git", "-c", "core.quotepath=off", "-c", "user.name=t", "-c", "user.email=t@example.com"]
        if not hooks:
            prefix += ["-c", "core.hooksPath=/dev/null"]
        return subprocess.run([*prefix, *args], cwd=self.repo, env=self.env, capture_output=True, text=True, check=check)

    def commit(self, name, text, hooks=False):
        (self.repo / name).write_text(text, encoding="utf-8")
        self.git("add", name, hooks=hooks)
        self.git("commit", "-q", "-m", f"change {name}", hooks=hooks)
        return self.git("rev-parse", "HEAD").stdout.strip()

    def push(self, *args):
        return self.git("push", "origin", *args, check=False)

    def test_clean_new_branch_passes_and_scans_only_new_commits(self):
        self.git("switch", "-q", "-c", "pearnly/a")
        self.commit("a.txt", "one\n")
        self.commit("b.txt", "two\n")
        result = self.push("pearnly/a")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("public scan: 2 new commit(s), blocked 0.", result.stderr)
        self.commit("c.txt", "three\n")
        result = self.push("pearnly/a")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("public scan: 1 new commit(s), blocked 0.", result.stderr)

    def test_blocked_commit_in_the_middle_refuses_and_names_it(self):
        self.git("switch", "-q", "-c", "pearnly/b")
        self.commit("a.txt", "one\n")
        bad = self.commit("b.txt", f"host = {FAKE_VALUE}\n")
        self.commit("c.txt", "three\n")
        result = self.push("pearnly/b")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"commit {bad[:10]} adds blocked content", result.stderr)
        self.assertIn(f"--commits {bad[:10]}", result.stderr)
        self.assertIn("b.txt:1", result.stderr)
        self.assertNotIn(FAKE_VALUE, result.stderr)  # values are never printed
        self.assertEqual(self.git("ls-remote", "origin", "refs/heads/pearnly/b").stdout, "")
        # A later commit that deletes the value does not clean the history: the push is still refused.
        self.commit("b.txt", "host = placeholder\n")
        self.assertNotEqual(self.push("pearnly/b").returncode, 0)
        # Rewritten without the value, the push goes through.
        self.git("reset", "-q", "--hard", "main")
        self.commit("b.txt", "host = placeholder\n")
        result = self.push("pearnly/b")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_generic_rule_blocks_too(self):
        self.git("switch", "-q", "-c", "pearnly/g")
        self.commit("k.txt", "-----BEGIN RSA " + "PRIVATE KEY-----\n")
        self.assertNotEqual(self.push("pearnly/g").returncode, 0)

    def test_force_push_scans_only_rewritten_commits(self):
        self.git("switch", "-q", "-c", "pearnly/f")
        self.commit("a.txt", "one\n")
        self.commit("b.txt", "two\n")
        self.assertEqual(self.push("pearnly/f").returncode, 0)
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.commit("b.txt", f"two {FAKE_VALUE}\n")
        result = self.push("--force", "pearnly/f")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("adds blocked content", result.stderr)
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.commit("b.txt", "two again\n")
        result = self.push("--force", "pearnly/f")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("public scan: 1 new commit(s), blocked 0.", result.stderr)

    def test_deleting_a_branch_is_not_scanned(self):
        self.git("switch", "-q", "-c", "pearnly/d")
        self.commit("a.txt", "one\n")
        self.assertEqual(self.push("pearnly/d").returncode, 0)
        self.dictionary.unlink()  # a delete needs no scan, so not even the dictionary
        result = self.push("--delete", "pearnly/d")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("public scan", result.stderr)

    def test_main_fast_forward_keeps_ci_check_and_scans_new_commits(self):
        self.git("switch", "-q", "-c", "pearnly/m")
        self.commit("a.txt", "one\n")
        self.assertEqual(self.push("pearnly/m").returncode, 0)
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--ff-only", "pearnly/m", hooks=False)
        result = self.push("main")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("public scan:", result.stderr)  # the commit is already on the remote branch
        # A commit pushed straight to main is scanned as well.
        self.commit("m.txt", f"{FAKE_VALUE}\n")
        result = self.push("main")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("adds blocked content", result.stderr)
        # The CI requirement stays: a failing check refuses main even when the scan is clean.
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.commit("m.txt", "clean\n")
        (self.tmp / "bin" / "gh").write_text("#!/bin/sh\necho failure\n", encoding="utf-8")
        result = self.push("main")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no passing 'architecture-and-offline' run", result.stderr)

    def test_main_delete_and_non_fast_forward_still_refused(self):
        self.assertIn("refusing to delete main", self.push("--delete", "main").stderr)
        self.git("commit", "-q", "--amend", "-m", "rewritten", hooks=False)
        result = self.push("--force", "main")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("main must fast-forward", result.stderr)

    def test_missing_or_empty_dictionary_refuses(self):
        self.git("switch", "-q", "-c", "pearnly/x")
        self.commit("a.txt", "one\n")
        self.dictionary.write_text("# nothing\n", encoding="utf-8")
        result = self.push("pearnly/x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dictionary is missing", result.stderr)
        self.dictionary.unlink()
        self.assertNotEqual(self.push("pearnly/x").returncode, 0)

    def test_branch_without_the_scanner_refuses(self):
        self.git("switch", "-q", "-c", "pearnly/old")
        self.git("rm", "-q", "scripts/public-scan.py", hooks=False)
        self.git("commit", "-q", "-m", "drop scanner", hooks=False)
        result = self.push("pearnly/old")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("scripts/public-scan.py is missing", result.stderr)


if __name__ == "__main__":
    unittest.main()
