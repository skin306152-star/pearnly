#!/usr/bin/env python3
"""发版关卡清单对账与发版预检的单测（12-20 治根：发版关卡只在发版那一刻才跑）。

覆盖：工作流解析；真仓库对账通过；发版工作流多一步 / 改名、deploy.sh 新函数、新工作流没登记、分支推送车道退回 offline、
发版步骤调用合入前没跑的脚本、合入前写的步骤不存在，都要红；预检的全套流程、候选车道、欠账策略判定。
"""
import copy
import hashlib
import importlib.util
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pf = _load("release_preflight", "scripts/release-preflight.py")
gates = _load("check_release_gates", "scripts/check-release-gates.py")

SAMPLE = """name: x
on:
  push:
jobs:
  build:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@abc  # v7
        with:
          persist-credentials: false
      # a comment between steps
      - name: Run the checks
        run: |
          python3 scripts/check-a.py
          # not a step
          - name: also not a step
      - name: "Quoted: name"
        run: node tests/test-b.cjs
  other:
    steps:
      - uses: actions/upload-artifact@def
        name: Upload it
"""


def _reader(overrides):
    def read(path):
        if path in overrides:
            return overrides[path]
        return gates._read(path)
    return read


def _workflows():
    return sorted(f".github/workflows/{p.name}" for p in (ROOT / ".github" / "workflows").glob("*.yml"))


class ParseTest(unittest.TestCase):
    def test_steps_and_keys(self):
        jobs = pf.workflow_steps(SAMPLE)
        self.assertEqual(sorted(jobs), ["build", "other"])
        self.assertEqual([pf.step_key(s) for s in jobs["build"]], ["actions/checkout", "Run the checks", "Quoted: name"])
        self.assertEqual([pf.step_key(s) for s in jobs["other"]], ["Upload it"])
        self.assertIn("scripts/check-a.py", pf.script_refs("\n".join(jobs["build"][1]["body"])))

    def test_refs_and_lanes(self):
        self.assertEqual(pf.script_refs(r"python ../scripts/x.py; powershell -File packaging\release.ps1"),
                         {"scripts/x.py", "packaging/release.ps1"})
        self.assertEqual(pf.push_lane("LANE: ${{ inputs.lane || 'offline' }}"), "offline")
        self.assertEqual(pf.push_lane("no lane input at all"), "offline")
        lanes = pf.candidate_lanes((ROOT / "scripts" / "ci-candidate-checks.sh").read_text(encoding="utf-8"))
        self.assertEqual(lanes["parallel"], {"offline", "flow", "snapshot"})
        self.assertEqual(sorted(pf.deploy_run_steps("step=plan; x\nstep=$product\nstep=readback")), ["plan", "readback"])


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.m = pf.load_manifest()

    def check(self, overrides=None, manifest=None, files=None):
        return gates.problems(manifest or self.m, _reader(overrides or {}), files or _workflows())

    def test_repository_matches(self):
        self.assertEqual(self.check(), [])

    def test_new_release_step_is_red(self):
        path = ".github/workflows/build-production.yml"
        text = gates._read(path).replace("      - name: Static checks before the image build",
                                         "      - name: Brand new release-only check\n        run: python3 scripts/brand-new.py\n"
                                         "      - name: Static checks before the image build")
        found = self.check({path: text})
        self.assertTrue(any("Brand new release-only check" in p and "没登记" in p for p in found), found)

    def test_renamed_step_is_red_both_ways(self):
        path = ".github/workflows/companion-release.yml"
        text = gates._read(path).replace("name: Run the helper tests", "name: Run every helper test")
        found = self.check({path: text})
        self.assertTrue(any("Run every helper test" in p for p in found), found)
        self.assertTrue(any("Run the helper tests" in p and "工作流里没有" in p for p in found), found)

    def test_new_deploy_function_is_red(self):
        path = "scripts/production/deploy.sh"
        text = gates._read(path) + "\nsecret_gate() {\n  true\n}\n"
        found = self.check({path: text})
        self.assertTrue(any("secret_gate" in p for p in found), found)

    def test_unregistered_workflow_is_red(self):
        found = self.check(files=_workflows() + [".github/workflows/release-extra.yml"])
        self.assertTrue(any("release-extra.yml" in p and "没登记" in p for p in found), found)

    def test_push_lane_back_to_offline_is_red(self):
        path = ".github/workflows/candidate-offline.yml"
        text = gates._read(path).replace("inputs.lane || 'parallel'", "inputs.lane || 'offline'")
        found = self.check({path: text})
        self.assertTrue(any("flow 车道合入前没有地方跑" in p for p in found), found)
        self.assertTrue(any("snapshot 车道合入前没有地方跑" in p for p in found), found)

    def test_release_script_not_run_before_merge_is_red(self):
        path = ".github/workflows/build-production.yml"
        text = gates._read(path).replace("run: bash scripts/release-static-checks.sh",
                                         "run: bash scripts/release-static-checks.sh && python3 scripts/only-at-release.py")
        found = self.check({path: text})
        self.assertTrue(any("scripts/only-at-release.py" in p for p in found), found)

    def test_same_script_run_another_way_before_merge_is_red(self):
        """12-26：开发检查经 check-dms-offline.py（带 PYTHONPATH）跑，发版构建裸跑同一个文件，打了发布标记才红。"""
        path = ".github/workflows/build-production.yml"
        bare = "python3 scripts/test-dms-snapshot-reader.py"
        text = gates._read(path).replace("run: bash scripts/release-static-checks.sh", f"run: {bare}")
        found = self.check({path: text})
        self.assertTrue(any(bare in p and "一字不差" in p for p in found), found)
        # 合入前多带一个 PYTHONPATH 也不算同一条命令；真正同一条才放行
        dev = ".github/workflows/development.yml"
        entry = "bash scripts/release-static-checks.sh"
        with_path = gates._read(dev).replace(entry, f"PYTHONPATH=apps/pearnly_core {bare}")
        self.assertTrue(any(bare in p and "一字不差" in p for p in self.check({path: text, dev: with_path})))
        same = gates._read(dev).replace(entry, f"{entry}\n          {bare}")
        self.assertEqual(self.check({path: text, dev: same}), [])

    def test_premerge_step_must_exist(self):
        path = ".github/workflows/companion.yml"
        text = gates._read(path).replace("name: Launch the cloud package in cloud mode", "name: Something else")
        found = self.check({path: text})
        self.assertTrue(any("companion-cloud-package" in p and "Launch the cloud package in cloud mode" in p for p in found), found)

    def test_gate_without_reason_is_red(self):
        m = copy.deepcopy(self.m)
        m["gates"]["production-config"].pop("release_only")
        found = self.check(manifest=m)
        self.assertTrue(any("production-config" in p and "release_only" in p for p in found), found)


    def test_a_waiver_names_the_record_and_the_users_words(self):
        m = copy.deepcopy(self.m)
        m["gates"]["device-records"]["waivers"] = [{"row": "erp.a", "date": "2026-12-23", "sha": "c22f183a7", "device": "三星", "agreed_on": "2026-12-24"}]
        found = self.check(manifest=m)
        self.assertTrue(any("device-records" in p and "quote" in p for p in found), found)


class FakeGitHub(pf.GitHub):
    def __init__(self, statuses=None, checks=None):
        super().__init__()
        self._statuses, self._checks = statuses or {}, checks or {}

    def statuses(self, sha, context):
        return list(self._statuses.get(sha, []))

    def check_runs(self, sha):
        return list(self._checks.get(sha, []))

    def runs(self, workflow, sha, extra=""):
        return []


class JudgeTest(unittest.TestCase):
    def preflight(self, gh):
        return pf.Preflight("HEAD", gh)

    def test_flows_all(self):
        head = pf.git("rev-parse", "HEAD").strip()
        ok = self.preflight(FakeGitHub({head: [{"state": "success", "description": "all flows; 284 flows; 677/677"}]}))
        self.assertEqual(ok.j_flows_all({})[0], pf.SAT)
        red = self.preflight(FakeGitHub({head: [{"state": "failure", "description": "all flows; 673/677"}]}))
        self.assertEqual(red.j_flows_all({})[0], pf.MISS)
        changed_only = self.preflight(FakeGitHub({head: [{"state": "success", "description": "changed flows; 12 flows"}]}))
        status, note = changed_only.j_flows_all({})
        self.assertIn(status, (pf.MISS, pf.INHERIT))

    def test_a_failed_device_record_blocks_the_release_until_a_newer_pass_or_the_user_agrees(self):
        """任何入口最新一条是「不通过」都拦，不管这次改没改到；放行只对写明的那一条有效；认不出的记录、一条都读不到都不当成没事。"""
        bad = "真机记录 | erp.a | 2026-12-23 | c22f183a7 | 测试机 1 | 不通过：数量记错"
        waiver = {"row": "erp.a", "date": "2026-12-23", "sha": "c22f183a7", "device": "测试机 1", "quote": "先上，下一批修", "agreed_on": "2026-12-24"}
        mine = self.preflight(FakeGitHub())
        real_git, real_rows = pf.git, pf.map_rows

        def judged(*lines, waivers=()):
            pf.git = lambda *args, **kw: "".join(f"{mine.sha}:docs/work/a.md:{n}:{line}\n" for n, line in enumerate(lines, 1)) \
                if args[0] == "grep" else real_git(*args, **kw)
            pf.map_rows = lambda ref: {"erp.a", "erp.b"}
            return mine.j_device_records({"waivers": list(waivers)})
        try:
            status, note = judged(bad)
            self.assertEqual(status, pf.MISS)
            self.assertIn("erp.a（docs/work/a.md:1，2026-12-23 测试机 1：数量记错）", note)
            newer = bad.replace("12-23", "12-24")
            self.assertEqual(judged(bad, newer.replace("不通过：数量记错", "通过"))[0], pf.SAT)
            self.assertEqual(judged(bad, newer.replace("不通过：数量记错", "没测到：手机不在"))[0], pf.MISS)
            status, note = judged(bad, waivers=[waiver])
            self.assertEqual(status, pf.SAT)
            self.assertIn("先上，下一批修", note)
            self.assertEqual(judged(bad, newer, waivers=[waiver])[0], pf.MISS, "同意的是那一条，新的不通过要重新问")
            status, note = judged(bad.replace("测试机 1 | 不通过：数量记错", "三星 | 不通过：白屏"), bad, waivers=[waiver])
            self.assertEqual(status, pf.MISS, "同一天同一版另一台设备的不通过没有同意过")
            self.assertIn("白屏", note)
            self.assertEqual(judged(bad.replace("12-23", "12-20"), bad, waivers=[waiver])[0], pf.MISS, "更早那条也没了结")
            good = bad.replace("不通过：数量记错", "通过")
            self.assertEqual(judged(good, bad.replace("erp.a", "erp.gone"))[0], pf.SAT, "名字不在地图里的管不到")
            status, note = judged(good, "真机记录 | erp.b | 2026-12-23 | 见小表 | 三星 | 不通过：白屏")
            self.assertEqual(status, pf.MISS)
            self.assertIn("docs/work/a.md:2（erp.b）", note)
            self.assertEqual(judged()[0], pf.UNKNOWN)
        finally:
            pf.git, pf.map_rows = real_git, real_rows
        self.assertGreater(len(pf.map_rows("HEAD")), 100)
        gate = pf.load_manifest()["gates"]["device-records"]
        self.assertEqual(pf.products_of(gate), ["server", "companion"], "发服务端、发 CC 都要过")

    def test_a_registered_limit_blocks_the_release_until_its_entry_is_removed(self):
        """读被判提交里的登记：有条目红并逐条列出、空表绿、写错或整份删掉红；工作树里改了不算。"""
        import json

        mine = self.preflight(FakeGitHub())
        one = {"name": "a-b", "summary": "数量会差", "registered": "2026-12-24", "cleared_by": "另一件"}
        real, asked = pf.show, []

        def judged(rows, raw=None):
            pf.show = lambda ref, path: asked.append((ref, path)) or (raw if raw is not None else json.dumps({"blockers": rows}))
            return mine.j_release_blockers({})
        try:
            status, note = judged([one, {**one, "name": "c"}])
            self.assertEqual(status, pf.MISS)
            self.assertIn("还有 2 条", note)
            self.assertIn("a-b：数量会差（2026-12-24 登记，由 另一件 收掉）", note)
            self.assertIn("c：数量会差", note)
            self.assertEqual(set(asked), {(mine.sha, "scripts/release-blockers.json")})
            self.assertEqual(judged([])[0], pf.SAT)
            for rows, word in (([{**one, "summary": " "}], "缺 summary"), ([{**one, "registered": "24/12"}], "登记日期"),
                               ([{**one, "registered": "20261224"}], "登记日期"), ([{**one, "name": "A b"}], "短名只用"),
                               ([one, one], "短名重复"), ([{**one, "closed": True}], "多出 closed"), (["x"], "不是对象"), ({}, "缺 blockers")):
                status, note = judged(rows)
                self.assertEqual(status, pf.MISS, rows)
                self.assertIn(word, note)
            self.assertIn("不是合法 JSON", judged(None, "{")[1])
            status, note = judged(None, "")
            self.assertEqual(status, pf.MISS, "整份删掉不能当成没有限制")
        finally:
            pf.show = real
        rows, bad = pf.release_blockers((ROOT / "scripts/release-blockers.json").read_text(encoding="utf-8"))
        self.assertEqual(bad, [], "仓库里的登记格式要对；有没有条目不在这里管，合入不拦")
        self.assertEqual(pf.products_of(pf.load_manifest()["gates"]["release-blockers"]), ["server", "companion"])

    def test_candidate_lane_from_branch_check(self):
        head = pf.git("rev-parse", "HEAD").strip()
        run = {"name": "candidate (parallel)", "conclusion": "success", "completed_at": "2026-12-20T00:00:00Z"}
        gh = FakeGitHub(checks={head: [run]})
        self.assertEqual(self.preflight(gh).j_candidate_lane({"lane": "flow"})[0], pf.SAT)
        only_offline = dict(run, name="candidate (offline)")
        gh = FakeGitHub(checks={head: [only_offline]})
        status, note = self.preflight(gh).j_candidate_lane({"lane": "snapshot"})
        self.assertEqual(status, pf.MISS, note)

    def ocr(self, records, *, now="new", released="old", **registry):
        """识别代码在本提交、上一个发布标记上的内容号与登记表都给定，判识别真读评测这一关。"""
        reg = {"paths": ["a", "b"], "evals": {"slip-buyer": "小票", "load": "压测"}, "records": records, **registry}
        real = pf.show, pf.tree_of, pf.Preflight.previous_release
        try:
            pf.show = lambda ref, path: json.dumps(reg) if path == pf.OCR_EVALS else real[0](ref, path)
            pf.tree_of = lambda ref, path: released if ref == "rel" else now
            pf.Preflight.previous_release = lambda _self: "rel"
            check = self.preflight(FakeGitHub())
            marks = {tree: hashlib.sha256(f"a {tree}\nb {tree}".encode()).hexdigest()[:16] for tree in (now, released)}
            for row in records:
                row["fingerprint"] = marks.get(row["fingerprint"], row["fingerprint"])
            return check.judge("ocr-paid-evals")
        finally:
            pf.show, pf.tree_of, pf.Preflight.previous_release = real

    WAIVED = {"status": "waived", "by": "用户", "date": "2026-12-23", "quote": "先过", "scope": "这一批", "todo": "待测待补"}

    def test_ocr_unchanged_since_the_release_is_inherited(self):
        self.assertEqual(self.ocr([], now="same", released="same")[0], pf.INHERIT)

    def test_ocr_changed_without_a_record_is_red(self):
        status, note = self.ocr([])
        self.assertEqual(status, pf.MISS)
        self.assertIn("小票", note)
        self.assertIn("压测", note)
        one = [{"eval": "load", "fingerprint": "new", "status": "passed", "evidence": "150/150"}]
        status, note = self.ocr(one)
        self.assertEqual(status, pf.MISS)
        self.assertNotIn("压测", note)

    def test_ocr_changed_with_results_is_satisfied(self):
        rows = [{"eval": key, "fingerprint": "new", "status": "passed", "evidence": "记录 x"} for key in ("slip-buyer", "load")]
        self.assertEqual(self.ocr(rows)[0], pf.SAT)
        self.assertEqual(self.ocr([{**row, "evidence": ""} for row in rows])[0], pf.MISS)  # 只写「过了」不算

    def test_ocr_a_failed_result_is_red_and_says_so(self):
        rows = [{**self.WAIVED, "eval": "load", "fingerprint": "new"},
                {"eval": "slip-buyer", "fingerprint": "new", "status": "failed", "evidence": "3 遍里 1 遍漏读"}]
        status, note = self.ocr(rows)
        self.assertEqual(status, pf.MISS)
        self.assertIn("跑过、没过**：3 遍里 1 遍漏读", note)
        self.assertEqual(self.ocr(rows, now="new", released="new")[0], pf.MISS)  # 代码没再动也不能当可沿用

    def test_ocr_a_failed_result_someone_accepted_still_says_failed(self):
        who = {key: self.WAIVED[key] for key in pf.WAIVER_FIELDS}
        rows = lambda mark, **more: [{**self.WAIVED, "eval": "load", "fingerprint": mark},
                                     {"eval": "slip-buyer", "fingerprint": mark, "status": "failed", "evidence": "漏 2 张", "accepted": who, **more}]
        status, note = self.ocr(rows("new"))
        self.assertEqual(status, pf.WAIVED)
        self.assertIn("跑过、没过；用户 2026-12-23 知情、先过", note)
        self.assertIn("漏 2 张", note)
        self.assertEqual(self.ocr(rows("old"))[0], pf.MISS)                      # 识别代码又改了：失效
        self.assertEqual(self.ocr(rows("new", evidence=""))[0], pf.MISS)         # 没写结果不能放
        for field in pf.WAIVER_FIELDS:
            self.assertEqual(self.ocr(rows("new", accepted={**who, field: ""}))[0], pf.MISS, field)

    def test_ocr_waiver_shows_who_and_when_and_dies_with_the_code(self):
        rows = lambda mark: [{**self.WAIVED, "eval": key, "fingerprint": mark} for key in ("slip-buyer", "load")]
        status, note = self.ocr(rows("new"))
        self.assertEqual(status, pf.WAIVED)
        self.assertIn("已豁免（用户 2026-12-23）", note)
        self.assertEqual(self.ocr(rows("new"), now="new", released="new")[0], pf.WAIVED)  # 上线以后没补测，仍显示
        self.assertEqual(self.ocr(rows("old"))[0], pf.MISS)   # 识别代码又改了：失效
        self.assertEqual(self.ocr(rows(""))[0], pf.MISS)      # 没绑定代码
        for field in pf.WAIVER_FIELDS:                        # 少写一栏都不算
            self.assertEqual(self.ocr([{**row, field: ""} for row in rows("new")])[0], pf.MISS, field)

    def test_ocr_registry_missing_is_red(self):
        for broken in ({"evals": None}, {"evals": {}}, {"paths": []}):   # 清空清单不能当成都过了
            self.assertEqual(self.ocr([], released="new", **broken)[0], pf.MISS, broken)
        self.assertEqual(self.ocr([], now="", released="")[0], pf.MISS)  # 登记的代码路径不存在（搬了家）

    def test_the_registered_waivers_are_complete(self):
        reg = json.loads((ROOT / pf.OCR_EVALS).read_text(encoding="utf-8"))
        for row in reg["records"]:
            self.assertIn(row["eval"], reg["evals"])
            need = pf.WAIVER_FIELDS if row["status"] == "waived" else ("evidence",)
            self.assertTrue(all(row.get(field) for field in need), row)
        self.assertEqual([path for path in reg["paths"] if not (ROOT / path).exists()], [])

    def test_a_waiver_is_printed_apart_and_does_not_block(self):
        gate = {"product": "server", "title": "识别", "remedy": "补测", "duration": "x", "needs": "y"}
        text = pf.render(self.preflight(FakeGitHub()), [("g", gate, pf.WAIVED, "压测 已豁免（用户 2026-12-23）")])
        self.assertIn("**已豁免（待补）**", text)
        self.assertIn("已豁免、没测过或没过（写进部署记录）：压测", text)
        self.assertIn("结论：可发", text)

    def test_the_native_cost_result_counts_only_for_its_own_source_with_every_part_large_enough_and_explained(self):
        module = pf.load_script("express-native-cost")
        parts = {part: {"same": least, "unexplained": 0} for part, least in module.LEAST.items()}
        good = {"tree": "t1", "rules": "r1", "day": "2026-12-30", "parts": parts}
        self.assertTrue(module.verdict(json.dumps(good), "t1", "r1")[0])
        self.assertFalse(module.verdict(json.dumps(good), "t1", "r2")[0], "脚本或例外清单改过，旧结果不算数")
        for text, tree in ((None, "t1"), ("", "t1"), ("{}", "t1"), (json.dumps(good), "t2"),
                           *((json.dumps({**good, "parts": {**parts, part: {**parts[part], **bad}}}), "t1")
                             for part in parts for bad in ({"same": module.LEAST[part] - 1}, {"unexplained": 1}))):
            self.assertFalse(module.verdict(text, tree, "r1")[0], (text, tree))
        listed = json.loads((ROOT / "companion" / "native_cost_known.json").read_text(encoding="utf-8"))
        self.assertEqual(set(listed) - set(module.REASONS), set())
        self.assertTrue(all(len(one) == 12 and int(one, 16) >= 0 for hashes in listed.values() for one in hashes), "例外只记哈希，不写单号")

    def test_debt_policy(self):
        real = pf.matrix_status
        try:
            pf.matrix_status = lambda ref, results=None: (pf.MISS, "0/127 格作数", 39)
            for policy, code in (("", 0), ("debt", 0), ("block:50", 0), ("block:10", 1)):
                os.environ["RELEASE_MATRIX_POLICY"] = policy
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(pf.debt_report(), code, policy)
                self.assertIn("发版欠账", out.getvalue())
            pf.matrix_status = lambda ref, results=None: (pf.SAT, "127/127 格通过", 0)
            os.environ["RELEASE_MATRIX_POLICY"] = "block:0"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(pf.debt_report(), 0)
        finally:
            pf.matrix_status = real
            os.environ.pop("RELEASE_MATRIX_POLICY", None)


if __name__ == "__main__":
    os.environ.pop("GITHUB_STEP_SUMMARY", None)
    result = unittest.main(exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
