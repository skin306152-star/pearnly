#!/usr/bin/env python3
"""发版预检（12-20 治根：发版关卡只在发版那一刻才跑，合入时没人知道已经欠账）。

清单只有一份：``scripts/release-gates.json``，登记部署服务端（build-production.yml → stage-production.yml → deploy.sh →
服务器 deploy-run.sh）与发 CC 正式版（companion-release.yml）路径上每一步、每个函数；``scripts/check-release-gates.py``
解析这几份文件本身对账，谁加了发版关卡没登记就红。本脚本按清单对给定提交逐项判：

  已满足 / 未满足 / 可沿用（之前的结果对本提交仍成立）/ 只能发版时才知道 / 查不到（离线或 GitHub 读不到）/ 已豁免（没测或没过，
  有人定了先发、待补：只有识别真读评测一关有，登记在 ``scripts/release-ocr-evals.json``，识别代码一改就失效）

    python3 scripts/release-preflight.py [--ref <提交>] [--products server,companion] [--as-of <UTC 时间>] [--offline]
        退出码 0 = 可发（只剩「只能发版时才知道」与「已豁免」）；1 = 有未满足；3 = 没有未满足但有查不到
    python3 scripts/release-preflight.py --debt
        分支检查用：只报 CC 发版矩阵欠账（不连网）。RELEASE_MATRIX_POLICY=debt（默认，只报告）
        或 block:<N>（companion/src 自上次全格通过以来改了超过 N 个提交即失败）

``--as-of`` 只认那个时刻以前的 GitHub 结果（检查、提交状态、工作流运行），用来回放「当时预检会说什么」。
只读：读 git 与 GitHub（gh api），不连生产、不连测试机、不触发任何运行。
"""
from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "scripts" / "release-gates.json"
BLOCKERS = "scripts/release-blockers.json"
BLOCKER_KEYS = ("name", "summary", "registered", "cleared_by")

SAT, MISS, INHERIT, RELEASE, UNKNOWN, WAIVED = "已满足", "未满足", "可沿用", "只能发版时才知道", "查不到", "已豁免"
ORDER = {MISS: 0, UNKNOWN: 1, INHERIT: 2, RELEASE: 3, SAT: 4, WAIVED: 5}
OCR_EVALS = "scripts/release-ocr-evals.json"
WAIVER_FIELDS = ("by", "date", "quote", "scope", "todo")  # 豁免要写全：谁定的、哪天、原话、范围、怎么补
# 镜像定义：这些改了，生产镜像才会变（分支与候选检查都用线上镜像挂源码，测不到这一层）
IMAGE_INPUT_PREFIXES = ("infrastructure/images/",)
IMAGE_INPUT_NAMES = ("Dockerfile*", "*.Dockerfile", "requirements*.txt", "package-lock.json", "pyproject.toml", "*.lock")
# 候选检查与这些路径无关：只改它们的提交可以沿用之前的候选结果
CANDIDATE_IRRELEVANT = ("docs/", "companion/")


# ---------------------------------------------------------------- 解析（check-release-gates.py 共用）

def load_manifest(path: Path = MANIFEST) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _value(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return text


def step_key(step: dict) -> str:
    if step.get("name"):
        return step["name"]
    uses = (step.get("uses") or "").split("#", 1)[0].strip()
    return uses.split("@", 1)[0]


def workflow_steps(text: str) -> dict:
    """GitHub 工作流 → {job: [{"name", "uses", "body"}]}。只认本仓工作流的写法（两格缩进、steps 是列表），不依赖 PyYAML。"""
    jobs: dict = {}
    in_jobs = False
    job = None
    steps_indent = item_indent = None
    cur = None
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0:
            in_jobs = raw.startswith("jobs:")
            job = None
            continue
        if not in_jobs:
            continue
        if indent == 2 and re.match(r"^[\w-]+:\s*$", stripped):
            job = stripped[:-1]
            jobs[job] = []
            steps_indent = item_indent = cur = None
            continue
        if job is None:
            continue
        if steps_indent is None:
            if re.match(r"^steps:\s*$", stripped):
                steps_indent = indent
            continue
        if indent <= steps_indent:
            steps_indent = item_indent = cur = None
            if re.match(r"^steps:\s*$", stripped):
                steps_indent = indent
            continue
        if stripped.startswith("#") and cur is None:
            continue
        if item_indent is None and stripped.startswith("- "):
            item_indent = indent
        if indent == item_indent and stripped.startswith("- "):
            cur = {"name": None, "uses": None, "body": []}
            jobs[job].append(cur)
            m = re.match(r"^([\w-]+):\s*(.*)$", stripped[2:])
            if m and m.group(1) in ("name", "uses"):
                cur[m.group(1)] = _value(m.group(2))
            cur["body"].append(stripped[2:])
            continue
        if cur is None:
            continue
        if item_indent is not None and indent == item_indent + 2:
            m = re.match(r"^([\w-]+):\s*(.*)$", stripped)
            if m and m.group(1) in ("name", "uses") and cur[m.group(1)] is None:
                cur[m.group(1)] = _value(m.group(2))
        cur["body"].append(raw)
    return jobs


def step_names(text: str) -> set:
    return {step_key(s) for steps in workflow_steps(text).values() for s in steps}


def shell_functions(text: str) -> list:
    return re.findall(r"^([A-Za-z_][A-Za-z0-9_]*)\(\)\s*\{", text, flags=re.M)


def deploy_run_steps(text: str) -> set:
    return set(re.findall(r"\bstep=([a-z][a-z-]*)\b", text))


def candidate_lanes(text: str) -> dict:
    """ci-candidate-checks.sh → {车道: 实际跑的车道集合}；parallel 展开成它并行起的那几条。"""
    lanes = {name: {name} for name in shell_functions(text) if name in ("offline", "flow", "snapshot")}
    m = re.search(r"local lanes=\(([^)]*)\)", text)
    if m:
        lanes["parallel"] = set(m.group(1).split())
    return lanes


def push_lane(candidate_workflow: str) -> str:
    """candidate-offline.yml 在分支推送时跑哪条车道（没写默认就是 offline，12-20 以前的写法）。"""
    m = re.search(r"inputs\.lane \|\| '(\w+)'", candidate_workflow)
    return m.group(1) if m else "offline"


def script_refs(text: str) -> set:
    text = text.replace("\\", "/")
    out = set()
    for m in re.finditer(r"(?:\.\./)?((?:scripts|tests|packaging)/[\w./-]+\.(?:py|cjs|js|mjs|sh|ps1))", text):
        out.add(m.group(1))
    return out


# ---------------------------------------------------------------- git / GitHub

def git(*args, check=True) -> str:
    out = subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(ROOT), *args], capture_output=True, text=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {out.stderr.strip()}")
    return out.stdout if out.returncode == 0 else ""


def is_ancestor(older: str, newer: str) -> bool:
    return subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(ROOT), "merge-base", "--is-ancestor", older, newer],
                          capture_output=True).returncode == 0


def show(ref: str, path: str) -> str:
    return git("show", f"{ref}:{path}", check=False)


def tree_of(ref: str, path: str) -> str:
    return git("rev-parse", f"{ref}:{path}", check=False).strip()


def _when(text):
    if not text:
        return None
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


class GitHub:
    def __init__(self, as_of=None, offline=False):
        self.as_of, self.offline = as_of, offline
        self.cache: dict = {}
        self.failed = []

    def api(self, path: str):
        if self.offline:
            return None
        if path not in self.cache:
            out = subprocess.run(["gh", "api", path], cwd=ROOT, capture_output=True, text=True)
            if out.returncode != 0:
                self.failed.append(path)
                self.cache[path] = None
            else:
                self.cache[path] = json.loads(out.stdout or "null")
        return self.cache[path]

    def _before(self, when) -> bool:
        return self.as_of is None or (when is not None and when <= self.as_of)

    def check_runs(self, sha: str):
        data = self.api(f"repos/{{owner}}/{{repo}}/commits/{sha}/check-runs?per_page=100")
        if data is None:
            return None
        runs = [r for r in data.get("check_runs", []) if r.get("status") == "completed" and self._before(_when(r.get("completed_at")))]
        return sorted(runs, key=lambda r: r.get("completed_at") or "", reverse=True)

    def statuses(self, sha: str, context: str):
        data = self.api(f"repos/{{owner}}/{{repo}}/commits/{sha}/statuses?per_page=100")
        if data is None:
            return None
        rows = [s for s in data if s.get("context") == context and self._before(_when(s.get("created_at")))]
        return sorted(rows, key=lambda s: s.get("created_at") or "", reverse=True)

    def runs(self, workflow: str, sha: str, extra: str = ""):
        data = self.api(f"repos/{{owner}}/{{repo}}/actions/workflows/{workflow}/runs?head_sha={sha}&per_page=20{extra}")
        if data is None:
            return None
        rows = [r for r in data.get("workflow_runs", []) if r.get("status") == "completed" and self._before(_when(r.get("updated_at")))]
        return sorted(rows, key=lambda r: r.get("created_at") or "", reverse=True)

    def run_steps(self, run_id) -> dict:
        data = self.api(f"repos/{{owner}}/{{repo}}/actions/runs/{run_id}/jobs?per_page=50")
        if data is None:
            return {}
        return {s["name"]: s.get("conclusion") for job in data.get("jobs", []) for s in job.get("steps", [])}

    def failed_lanes(self, run_id) -> set:
        if self.offline:
            return set()
        out = subprocess.run(["gh", "run", "view", str(run_id), "--log-failed"], cwd=ROOT, capture_output=True, text=True)
        return set(re.findall(r"candidate check lane '(\w+)' failed", out.stdout))


# ---------------------------------------------------------------- 判定

class Preflight:
    def __init__(self, ref: str, gh: GitHub, manifest=None, matrix_results=None):
        self.ref = ref
        self.sha = git("rev-parse", f"{ref}^{{commit}}").strip()
        self.short = self.sha[:9]
        self.gh = gh
        self.m = manifest or load_manifest()
        self.matrix_results = matrix_results
        self._release_runs: dict = {}

    # 某个发版工作流在这个提交上实际跑过的结果（最权威）：{步骤名: 结论}
    def release_evidence(self, workflow_path: str):
        if workflow_path in self._release_runs:
            return self._release_runs[workflow_path]
        runs = self.gh.runs(Path(workflow_path).name, self.sha)
        result = None
        if runs:
            run = runs[0]
            result = {"id": run["id"], "conclusion": run.get("conclusion"), "steps": self.gh.run_steps(run["id"]),
                      "at": run.get("created_at")}
        self._release_runs[workflow_path] = result
        return result

    def release_steps_of(self, gate_id: str):
        for wf, spec in self.m["workflows"].items():
            for job, steps in spec["steps"].items():
                for key, entry in steps.items():
                    if gate_id in entry.get("gate", []):
                        yield wf, key

    def from_release_run(self, gate_id: str):
        """发版工作流在这个提交上跑过、而且跑到了这个关卡的步骤：照它的结论判。"""
        verdicts = []
        for wf, key in self.release_steps_of(gate_id):
            ev = self.release_evidence(wf)
            if not ev or key not in ev["steps"]:
                continue
            verdicts.append((wf, key, ev, ev["steps"][key]))
        concluded = [v for v in verdicts if v[3] in ("success", "failure")]
        if not concluded:
            return None
        bad = [v for v in concluded if v[3] == "failure"]
        wf, key, ev, _ = (bad or concluded)[0]
        name = Path(wf).name
        if bad:
            return MISS, f"{name} 运行 {ev['id']}（{ev['at']}）这一步失败：{key}"
        return SAT, f"{name} 运行 {ev['id']}（{ev['at']}）已通过"

    def inherit_walk(self, paths, predicate, limit=60):
        """往回沿首父链找：paths 下的内容与本提交一模一样、并且 predicate(提交) 成立的最近一个提交。"""
        mine = [tree_of(self.sha, p) for p in paths]
        for commit in git("rev-list", "--first-parent", f"--max-count={limit}", self.sha).split():
            if [tree_of(commit, p) for p in paths] != mine:
                return None
            got = predicate(commit)
            if got:
                return commit, got
        return None

    def previous_release(self):
        """上一个发布标记（release-*）所指的提交：在本提交之前、--as-of 之前打的（不连网）。"""
        rows = git("for-each-ref", "--sort=-creatordate", "--format=%(objectname) %(*objectname) %(creatordate:iso-strict)",
                   "refs/tags/release-*").splitlines()
        for row in rows:
            parts = row.split()
            commit = parts[1] if len(parts) == 3 else parts[0]
            when = _when(parts[-1])
            if commit == self.sha or (self.gh.as_of and when and when > self.gh.as_of):
                continue
            if is_ancestor(commit, self.sha):
                return commit
        return None

    def latest_check(self, sha, name=None, prefix=None):
        runs = self.gh.check_runs(sha)
        if runs is None:
            return None
        for run in runs:
            if (name and run["name"] == name) or (prefix and run["name"].startswith(prefix)):
                return run
        return False

    # -- 各判定
    def j_release_blockers(self, gate):
        """带着已知限制的提交不许发版：读被判提交里的登记，不读工作树的。"""
        rows, bad = release_blockers(show(self.sha, BLOCKERS))
        if bad:
            return MISS, "登记格式不对：" + "；".join(bad)
        if rows:
            return MISS, f"还有 {len(rows)} 条没收掉：" + "；".join(
                f"{row['name']}：{row['summary']}（{row['registered']} 登记，由 {row['cleared_by']} 收掉）" for row in rows)
        return SAT, "没有登记未收掉的限制"

    def j_check_run(self, gate):
        run = self.latest_check(self.sha, name=gate["check_run"])
        if run is None:
            return UNKNOWN, "读不到 GitHub 检查"
        if run is False:
            return MISS, f"这个提交没跑过 {gate['check_run']}"
        if run["conclusion"] == "success":
            return SAT, f"{gate['check_run']} 通过（{run['completed_at']}）"
        return MISS, f"{gate['check_run']} 结论 {run['conclusion']}（{run['completed_at']}）"

    def j_check_run_prefix(self, gate):
        prefix = gate["check_run"]

        def ok(commit):
            run = self.latest_check(commit, prefix=prefix)
            return run and run["conclusion"] == "success" and run
        if self.gh.offline:
            return UNKNOWN, "离线"
        here = ok(self.sha)
        if here:
            return SAT, f"Flows 分份在本提交上构建过前端（{here['completed_at']}）"
        found = self.inherit_walk(["frontend"], ok)
        if found:
            return INHERIT, f"frontend/ 与 {found[0][:9]} 相同，那次 Flows 构建过"
        return MISS, "这个提交的前端没在任何检查里构建过"

    def j_image_inputs(self, gate):
        base = self.previous_release()
        if base is None:
            return RELEASE, "找不到上一个发布标记，镜像定义改没改未知"
        changed = git("diff", "--name-only", f"{base}..{self.sha}", check=False).split()
        hits = [p for p in changed if not p.startswith("companion/") and (p.startswith(IMAGE_INPUT_PREFIXES)
                or any(fnmatch.fnmatch(p.rsplit("/", 1)[-1], pat) for pat in IMAGE_INPUT_NAMES))]
        if hits:
            return RELEASE, f"自上一个发布标记 {base[:9]} 以来镜像定义改了：" + "、".join(hits[:8])
        return RELEASE, f"自上一个发布标记 {base[:9]} 以来镜像定义没改（风险低）"

    def j_candidate_lane(self, gate):
        lane = gate["lane"]
        ev = self.release_evidence(".github/workflows/build-production.yml")
        key = "Verify the candidate in parallel (offline checks, DMS flow lab, DMS snapshot lab)"
        if ev and ev["steps"].get(key) in ("success", "failure"):
            if ev["steps"][key] == "success":
                return SAT, f"生产构建 {ev['id']} 的候选检查通过"
            failed = self.gh.failed_lanes(ev["id"])
            if lane in failed:
                return MISS, f"生产构建 {ev['id']}（{ev['at']}）里 {lane} 车道红"
            if failed:
                return SAT, f"生产构建 {ev['id']} 里这条车道过了（红的是 {'、'.join(sorted(failed))}）"
            return UNKNOWN, f"生产构建 {ev['id']} 候选检查失败，读不出是哪条车道"
        if self.gh.offline:
            return UNKNOWN, "离线"

        def ran(commit):
            runs = self.gh.check_runs(commit) or []
            for run in runs:
                m = re.match(r"^candidate(?: \((\w+)\))?$", run["name"])
                if not m:
                    continue
                lane_set = m.group(1) or push_lane(show(commit, ".github/workflows/candidate-offline.yml"))
                covered = candidate_lanes(show(commit, "scripts/ci-candidate-checks.sh")).get(lane_set, {lane_set})
                if lane in covered:
                    return run
            return None
        here = ran(self.sha)
        if here:
            if here["conclusion"] == "success":
                return SAT, f"分支候选检查跑过 {lane} 车道（{here['completed_at']}）"
            return MISS, f"分支候选检查 {lane} 车道结论 {here['conclusion']}"
        # 之后只改了文档或 CC 桌面版：沿用最近一次跑过这条车道的结果
        for commit in git("rev-list", "--first-parent", "--max-count=40", f"{self.sha}~1").split():
            changed = git("diff", "--name-only", f"{commit}..{self.sha}").split()
            if any(not p.startswith(CANDIDATE_IRRELEVANT) and not p.endswith(".md") for p in changed):
                break
            run = ran(commit)
            if run and run["conclusion"] == "success":
                return INHERIT, f"沿用 {commit[:9]} 的 {lane} 车道（之后只改了文档 / CC 桌面版）"
        lanes_on_push = candidate_lanes(show(self.sha, "scripts/ci-candidate-checks.sh")).get(
            push_lane(show(self.sha, ".github/workflows/candidate-offline.yml")), set())
        if lane not in lanes_on_push:
            return MISS, f"这个提交的分支候选检查只跑 {'、'.join(sorted(lanes_on_push)) or '无'} 车道，{lane} 车道合入前没有任何地方跑过"
        return MISS, f"这个提交没跑过 {lane} 车道"

    def j_flows_all(self, gate):
        rows = self.gh.statuses(self.sha, "pearnly/flows")
        if rows is None:
            return UNKNOWN, "读不到 GitHub 提交状态"
        top = rows[0] if rows else None
        if top and top["state"] == "success" and str(top.get("description", "")).startswith("all flows"):
            return SAT, top["description"][:90]
        if top and top["state"] in ("failure", "error"):
            return MISS, f"pearnly/flows {top['state']}：{top.get('description', '')[:90]}"
        if top and top["state"] == "pending":
            return MISS, f"全套还在跑：{top.get('description', '')[:60]}"
        spec = importlib.util.spec_from_file_location("flows_inherit", ROOT / "scripts" / "production" / "flows_inherit.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def status_of(commit):
            got = self.gh.statuses(commit, "pearnly/flows") or []
            return (got[0]["state"], got[0].get("description", "")) if got else None
        ancestors = git("rev-list", "--first-parent", f"--max-count={mod.LOOKBACK}", f"{self.sha}~1").split()
        ok, note = mod.decide(self.sha, ancestors, status_of,
                              lambda base: git("diff", "--name-only", f"{base}..{self.sha}").split())
        if ok:
            return INHERIT, note[:160]
        extra = f"（本提交只有：{top.get('description', '')[:50]}）" if top else ""
        return MISS, "要跑全套" + extra + "：" + note[:140]

    def j_release_only(self, gate):
        return RELEASE, gate.get("release_only", "")

    def j_companion_identity(self, gate):
        version = re.search(r'VERSION\s*=\s*"([^"]+)"', show(self.sha, "companion/src/companion/version.py") or "")
        if not version:
            return MISS, "读不到 companion/src/companion/version.py"
        ver = version.group(1)
        tagged = git("rev-parse", "-q", "--verify", f"refs/tags/companion-v{ver}^{{commit}}", check=False).strip()
        if tagged and tagged != self.sha:
            return MISS, f"版本 {ver} 已经有标签 companion-v{ver}（{tagged[:9]}），要升版本号"
        on_main = is_ancestor(self.sha, "origin/main")
        return (SAT if on_main else RELEASE), f"版本 {ver}" + ("，已在 main 上" if on_main else "，合入 main 后才能发")

    def j_express_matrix(self, gate):
        status, note, _ = matrix_status(self.sha, self.matrix_results)
        return status, note

    def j_native_cost(self, gate):
        """库存成本与 Express 原生记录的对照：结果文件要是这棵 companion/src 跑出来的，且三份都够数、没有没解释的不一致。"""
        module = load_script("express-native-cost")
        passed, note = module.verdict(show(self.sha, "companion/native_cost_results.json"), tree_of(self.sha, "companion/src"), module.rules(self.sha))
        return (SAT if passed else MISS), note

    def j_companion_check_run(self, gate):
        need = gate.get("requires_step")

        def ok(commit):
            if need and need["step"] not in step_names(show(commit, need["workflow"])):
                return None
            run = self.latest_check(commit, name=gate["check_run"])
            return run and run["conclusion"] == "success" and run
        if self.gh.offline:
            return UNKNOWN, "离线"
        if need and need["step"] not in step_names(show(self.sha, need["workflow"])):
            return MISS, f"这个提交的 {Path(need['workflow']).name} 还没有「{need['step']}」，合入前没有任何地方跑过"
        here = ok(self.sha)
        if here:
            return SAT, f"Companion checks 通过（{here['completed_at']}）"
        found = self.inherit_walk(["companion", ".github/workflows/companion.yml"], ok)
        if found:
            return INHERIT, f"companion/ 与 {found[0][:9]} 相同，那次 Companion checks 通过"
        return MISS, "这棵 companion/ 没有通过的 Companion checks"

    def j_cc_version_skew(self, gate):
        spec = importlib.util.spec_from_file_location("cc_version_skew", ROOT / "scripts" / "check-cc-version-skew.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        reg = json.loads(show(self.sha, "scripts/release-live-cc.json") or "null") or mod.load_registry()
        result = mod.skew(self.sha, reg)
        open_gaps = [g for g in result["gaps"] if not g["accepted"]]
        head = f"线上 CC {result['live']} 最高认 {result['supported_max']}"
        if open_gaps or result["keys"]:
            parts = [f"载荷 {g['version']}（{g['consts'][0][1]}）" for g in open_gaps]
            parts += [f"{block} 键 {'、'.join(keys)}" for block, keys in result["keys"].items()]
            return MISS, f"{head}；部署服务端后、CC 发版前会被拒收（转人工）且没登记处置：" + "、".join(parts)
        if result["gaps"]:
            return SAT, f"{head}；差距已登记处置：" + "；".join(f"{g['version']} {g['accepted']}" for g in result["gaps"])
        return SAT, f"{head}；本提交服务端会盖的版本它都认"

    def j_originals_disk(self, gate):
        """存原件的那台盘用了多少（只读 SSH 一条 df）：到 70% 写明该定怎么扩，到 85% 那台已经在停收图片，不过。"""
        key = Path.home() / ".ssh" / "oracle_free"
        if self.gh.offline or self.gh.as_of or not key.exists():
            return RELEASE, "没有连那台的钥匙，或这次只判离线的"
        host = re.search(r"ubuntu@[0-9.]+", show(self.sha, "scripts/claude-ocr/deploy.sh") or "")
        try:
            got = subprocess.run(["ssh", "-i", str(key), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host.group(0), "df --output=pcent /opt/pearnly-originals | tail -1"],
                                 capture_output=True, text=True, timeout=30) if host else None
        except subprocess.TimeoutExpired:
            got = None
        used = re.search(r"(\d+)%", got.stdout) if got and got.returncode == 0 else None
        if not used:
            return UNKNOWN, "连不上存原件的那台"
        return disk_verdict(int(used.group(1)))

    def j_device_records(self, gate):
        """要发的提交上，地图里任何入口最新一条真机记录是「不通过」就不过，不管这次改没改到（主会话 12-23）；用户同意带着上的写在 gate["waivers"]。"""
        check = load_script("check-product-map")
        found = git("grep", "-n", "-I", "真机记录", self.sha, "--", "docs/work/*.md", check=False).splitlines()
        lines = (line.split(":", 3)[1:] for line in found)
        entries, unread = check.records_in((name, int(number), text) for name, number, text in lines)
        rows = map_rows(self.sha)
        if not entries or not rows:   # 一条都没读到不当成没有不通过
            return UNKNOWN, "读不到这个提交的真机记录或产品地图"
        commits = check.TestedCommits({}, None)
        entries = {row: items for row, items in entries.items() if row in rows}
        waived = [w for w in gate.get("waivers") or [] if any(waives(w, row, item) for row, items in entries.items() for item in items)]
        # 同意过的那几条拿掉再判：同一天别的设备上、或更早还没了结的「不通过」照样拦
        left = {row: [item for item in items if not any(waives(w, row, item) for w in waived)] for row, items in entries.items()}
        failed = check.failing(left, commits)
        open_rows = [f"{row}（{item['file']}:{item['line']}，{item['date']} {item['device']}：{item['reason']}）" for row, item in failed.items()]
        if open_rows or unread:
            parts = [f"{len(open_rows)} 个入口最新一条真机记录是「不通过」：" + "；".join(open_rows)] if open_rows else []
            return MISS, "；".join(parts + ([f"{len(unread)} 条真机记录认不出：" + "；".join(u.split(" —— ")[0].removeprefix("真机记录认不出：") for u in unread)] if unread else []))
        note = "地图里没有入口的最新一条真机记录是「不通过」"
        if waived:
            note = "用户同意带着上：" + "；".join(f"{w['row']}（{w['agreed_on']}「{w['quote']}」）" for w in waived)
        return SAT, note

    def ocr_fingerprint(self, sha, paths) -> str:
        return hashlib.sha256("\n".join(f"{path} {tree_of(sha, path)}" for path in sorted(paths)).encode()).hexdigest()[:16]

    def j_ocr_paid_evals(self, gate):
        """识别改动要花钱的两项评测：指纹对得上的登记说了算（过 / 豁免）；没登记的，识别代码与上一个发布标记相同才可沿用。
        豁免先于「可沿用」判：上线之后识别代码没再动，没补测的仍显示出来，不会悄悄不见。"""
        try:
            reg = json.loads(show(self.sha, OCR_EVALS))
            paths, evals, records = list(reg["paths"]), dict(reg["evals"]), list(reg["records"])
        except (ValueError, KeyError, TypeError):
            return MISS, f"读不到 {OCR_EVALS}"
        gone = [path for path in paths if not tree_of(self.sha, path)]
        if not paths or not evals or gone:
            return MISS, f"{OCR_EVALS} 写得不对：" + ("这些路径不存在 " + "、".join(gone) if gone else "paths / evals 是空的")
        mine = self.ocr_fingerprint(self.sha, paths)
        held = {row.get("eval"): row for row in records if row.get("fingerprint") == mine}
        full = lambda who: isinstance(who, dict) and all(str(who.get(field) or "").strip() for field in WAIVER_FIELDS)
        passed, waived, open_ = [], [], []
        for key, title in evals.items():
            row = held.get(key) or {}
            if row.get("status") == "passed" and row.get("evidence"):
                passed.append(f"{title}：{row['evidence']}")
            elif row.get("status") == "waived" and full(row):
                waived.append(f"{title} —— **已豁免（{row['by']} {row['date']}）**，{row['todo']}；原话「{row['quote']}」；范围：{row['scope']}")
            elif row.get("status") == "failed" and row.get("evidence") and full(row.get("accepted")):
                yes = row["accepted"]
                waived.append(f"{title} —— **跑过、没过；{yes['by']} {yes['date']} 知情、先过**，{yes['todo']}；结果：{row['evidence']}；"
                              f"原话「{yes['quote']}」；范围：{yes['scope']}")
            elif row.get("status") == "failed":
                open_.append(f"{title}（**跑过、没过**：{row.get('evidence') or '没写结果'}）")
            else:
                open_.append(title + ("（登记没写全，不算）" if row else ""))
        if open_:
            before = self.previous_release()
            if not held and before and self.ocr_fingerprint(before, paths) == mine:
                return INHERIT, f"识别代码与上一个发布标记 {before[:9]} 相同（指纹 {mine}）"
            return MISS, f"识别代码改了（指纹 {mine}），没过，或没有结果也没有豁免：" + "、".join(open_)
        if waived:
            return WAIVED, "；".join(waived + passed)
        return SAT, f"指纹 {mine}；" + "；".join(passed)

    def judge(self, gate_id: str):
        gate = self.m["gates"][gate_id]
        # 候选车道自己读生产构建（按车道分开判）；其余先看发版工作流在这个提交上的实际结论
        got = None if gate["judge"] == "candidate_lane" else self.from_release_run(gate_id)
        if got and got[0] == MISS:
            return got
        mine = getattr(self, "j_" + gate["judge"])(gate)
        if got and mine[0] != SAT and gate["judge"] not in ("express_matrix", "native_cost"):
            return got
        return mine


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def map_rows(ref: str) -> set:
    """这个提交的产品地图里全部行 id。"""
    names = git("ls-tree", "--name-only", ref, "scripts/impact/product-map/").split()
    return {row["id"] for name in names if name.endswith(".toml")
            for row in tomllib.loads(show(ref, name) or "").get("row", []) if isinstance(row, dict) and row.get("id")}


WAIVER_KEYS = ("row", "date", "sha", "device", "quote", "agreed_on")


def waives(waiver: dict, row: str, item: dict) -> bool:
    """放行只对写明的那一条「不通过」有效（行、日期、被测提交、设备都对上）：别的设备、之后又记的要重新问用户。"""
    return item["result"] == "不通过" and row == waiver.get("row") and all(waiver.get(key) == item[key] for key in ("date", "sha", "device"))


def release_blockers(text: str | None) -> tuple:
    """登记的「没收掉不许发版」→ ``(条目, 格式问题)``。文件没了、读不懂、多栏少栏都算格式问题：不能靠删文件或写错放行。"""
    if not text:
        return [], [f"这个提交里没有 {BLOCKERS}（一条都没有也要留着空表）"]
    try:
        data = json.loads(text)
    except ValueError as error:
        return [], [f"{BLOCKERS} 不是合法 JSON：{error}"]
    rows = data.get("blockers") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return [], [f"{BLOCKERS} 缺 blockers 列表"]
    out, bad, seen = [], [], set()
    for at, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            bad.append(f"第 {at} 条不是对象")
            continue
        where = f"第 {at} 条（{row.get('name') or '没有短名'}）"
        lacking = [key for key in BLOCKER_KEYS if not isinstance(row.get(key), str) or not row[key].strip()]
        extra = sorted(set(row) - set(BLOCKER_KEYS))
        if lacking:
            bad.append(f"{where}缺 {'、'.join(lacking)}")
        if extra:
            bad.append(f"{where}多出 {'、'.join(extra)}（收掉了就整条删，没有「已收」标记）")
        if "name" not in lacking:
            if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", row["name"]):
                bad.append(f"{where}短名只用小写英文、数字、连字符")
            if row["name"] in seen:
                bad.append(f"{where}短名重复")
            seen.add(row["name"])
        if "registered" not in lacking:
            try:
                ok = dt.date.fromisoformat(row["registered"]).isoformat() == row["registered"]
            except ValueError:
                ok = False
            if not ok:
                bad.append(f"{where}登记日期要写成 2026-12-24 这样")
        out.append(row)
    return out, bad


def products_of(gate: dict) -> list:
    """关卡管哪个产品的发版：一个，或都管（列表）。"""
    return gate["product"] if isinstance(gate["product"], list) else [gate["product"]]


def matrix_status(ref: str, results_ref=None):
    """CC 发版矩阵在 ref 的 companion/src 上还剩几格作数：(状态, 说明, 欠账提交数或 None)。"""
    spec = importlib.util.spec_from_file_location("express_matrix", ROOT / "scripts" / "express-matrix.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    registry = show(ref, "companion/express_matrix.json")
    if not registry:
        return SAT, "这个提交还没有发版矩阵（ADR-029 之前）", 0
    reg = json.loads(registry)
    raw = show(results_ref or ref, "companion/express_matrix_results.json") if not (results_ref and Path(results_ref).is_file()) \
        else Path(results_ref).read_text(encoding="utf-8")
    results = json.loads(raw) if raw else {"cells": {}}
    tree = tree_of(ref, "companion/src")
    missing = mod.check(reg, results, tree)
    total = len([c for c in mod.cells(reg) if c["kind"] != "note"])
    passed = total - len(missing)
    if not missing:
        return SAT, f"{passed}/{total} 格通过，绑定本提交源码树 {tree[:12]}", 0
    trees = Counter(c["tree"] for c in results["cells"].values() if c.get("pass"))
    debt, base = None, None
    if trees:
        base_tree = trees.most_common(1)[0][0]
        commits = git("log", "--format=%H", "-n", "400", ref, "--", "companion/src").split()
        for i, commit in enumerate(commits):
            if tree_of(commit, "companion/src") == base_tree:
                debt, base = i, commit
                break
        if debt is None:
            debt = len(commits)
    since = f"；结果绑定的源码树 {base_tree[:12]}" + (f"（{base[:9]}）之后 companion/src 又改了 {debt} 个提交" if base else
                                                   f"，往回 {debt} 个提交里找不到") if trees else ""
    return MISS, f"{passed}/{total} 格作数，{len(missing)} 格不属于本提交源码树 {tree[:12]}{since}", debt


# ---------------------------------------------------------------- 输出

def disk_verdict(used: int) -> tuple:
    if used >= 85:
        return MISS, f"盘用了 {used}%：到 85% 起停收库存卡与物料图片"
    return SAT, f"盘用了 {used}%" + ("，**到 70% 了：找负责人定怎么扩**" if used >= 70 else "")


def render(pf: Preflight, rows) -> str:
    head = f"发版预检：{pf.ref}（{pf.short}）" + (f"，只认 {pf.gh.as_of.isoformat()} 以前的结果" if pf.gh.as_of else "")
    lines = [head, ""]
    product_name = {"server": "服务端", "companion": "CC 桌面版"}
    for product in ("server", "companion"):
        mine = [r for r in rows if product in products_of(r[1])]
        if not mine:
            continue
        lines.append(f"## {product_name[product]}")
        lines.append("| 关卡 | 状态 | 依据 | 怎么补 | 要多久 | 需要什么 |")
        lines.append("|---|---|---|---|---|---|")
        for gate_id, gate, status, note in mine:
            fix = "" if status in (SAT, INHERIT) else gate.get("remedy", "")
            took = "" if status in (SAT, INHERIT) else gate.get("duration", "")
            need = "" if status in (SAT, INHERIT) else gate.get("needs", "")
            shown = f"**{status}（待补）**" if status == WAIVED else status
            lines.append(f"| {gate['title']} | {shown} | {note} | {fix} | {took} | {need} |".replace("\n", " "))
        lines.append("")
    count = Counter(r[2] for r in rows)
    lines.append("合计：" + "，".join(f"{k} {count[k]}" for k in (SAT, INHERIT, WAIVED, MISS, UNKNOWN, RELEASE) if count[k]))
    if pf.gh.failed:
        lines.append("GitHub 读不到的：" + "、".join(pf.gh.failed[:5]))
    verdict = "可发" if not count[MISS] and not count[UNKNOWN] else ("不可发：有未满足" if count[MISS] else "待定：有查不到")
    for _id, gate, status, note in rows:
        if status == WAIVED:
            lines.append(f"已豁免、没测过或没过（写进部署记录）：{note}")
    lines.append(f"结论：{verdict}（「只能发版时才知道」的项不拦，发版时由工作流 / deploy.sh 判）")
    return "\n".join(lines)


def debt_report() -> int:
    """分支检查用：CC 发版矩阵欠账，只读 git，不连网。"""
    status, note, debt = matrix_status("HEAD")
    policy = os.environ.get("RELEASE_MATRIX_POLICY", "").strip() or "debt"
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if status == SAT:
        print(f"发版矩阵：{note}")
        return 0
    got = re.search(r"(\d+)/(\d+) 格作数", note)
    stale = f"{int(got.group(2)) - int(got.group(1))}/{got.group(2)}" if got else "?"
    text = f"发版矩阵 {stale} 格过期（发版欠账）：{note}。合入不拦（默认 debt），发 CC 正式版前必须补：companion/src 冻结后、申请合入前开跑，回归 65 格在 GitHub（cc-matrix.yml，约 32 分钟）、62 格在两台测试机（约 2 小时）同时跑 + 退回演练约 1–1.5 小时。"
    print(f"::warning title=发版欠账::{text}")
    print(text)
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"### 发版欠账\n\n{text}\n\n策略：`RELEASE_MATRIX_POLICY={policy}`\n")
    m = re.fullmatch(r"block:(\d+)", policy)
    if m and debt is not None and debt > int(m.group(1)):
        print(f"策略 {policy}：companion/src 自上次全格通过以来已改 {debt} 个提交，超过 {m.group(1)}，先补矩阵再合入")
        return 1
    if policy != "debt" and not m:
        print(f"不认识的 RELEASE_MATRIX_POLICY={policy}（只认 debt 或 block:<N>），按 debt 处理")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="发版预检：按 scripts/release-gates.json 逐项判这个提交能不能发")
    p.add_argument("--ref", default="HEAD")
    p.add_argument("--products", default="server,companion")
    p.add_argument("--as-of", default="", help="只认这个 UTC 时刻以前的 GitHub 结果，例 2026-12-20T10:40:00Z")
    p.add_argument("--offline", action="store_true", help="不读 GitHub，只判 git 里能判的")
    p.add_argument("--matrix-results", default="", help="发版矩阵结果从另一个提交 / 分支或文件读（矩阵窗口还没合入时）")
    p.add_argument("--debt", action="store_true", help="分支检查用：只报 CC 发版矩阵欠账")
    a = p.parse_args(argv)
    if a.debt:
        return debt_report()
    as_of = _when(a.as_of) if a.as_of else None
    pf = Preflight(a.ref, GitHub(as_of, a.offline), matrix_results=a.matrix_results or None)
    wanted = {x.strip() for x in a.products.split(",") if x.strip()}
    rows = []
    for gate_id, gate in pf.m["gates"].items():
        if not wanted & set(products_of(gate)):
            continue
        status, note = pf.judge(gate_id)
        rows.append((gate_id, gate, status, note))
    print(render(pf, rows))
    statuses = {r[2] for r in rows}
    return 1 if MISS in statuses else 3 if UNKNOWN in statuses else 0


if __name__ == "__main__":
    sys.exit(main())
