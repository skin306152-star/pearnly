#!/usr/bin/env python3
"""发版关卡清单对账（12-20 治根）：``scripts/release-gates.json`` 与发版路径的文件本身逐项对上，对不上就红。

对账内容（都从文件本身解析，不另抄一份会漂移的列表）：
1. ``.github/workflows/`` 里每个工作流都登记过：发版工作流逐个 job、逐个步骤登记成关卡（gate）或搬运 / 发布 / 收尾（role），
   其余工作流登记用途。多一步、少一步、改了名、新加工作流都红。
2. ``deploy.sh`` 的每个函数、服务器 ``deploy-run.sh`` 的每个 ``step=`` 都登记过。
3. 候选检查：``ci-candidate-checks.sh`` 的车道与清单一致；生产构建跑的车道，分支推送时（candidate-offline.yml）也全跑——
   「凡是发版时会跑的测试，合入前至少有一处会跑」。
4. 每个关卡要么写明合入前在哪跑（那个工作流里真有这一步），要么写明为什么只能发版时跑；判定用到的 GitHub 检查名真实存在。
5. 发版关卡步骤里调用的每个测试 / 检查脚本，合入前的工作流或检查入口里也调用；例外逐个登记在 release_only_scripts 并写原因。
6. 调用的写法也要逐字相同（12-26）：合入前经别的入口或带着 PYTHONPATH 跑同一个脚本，不算跑过发版那条命令。候选车道由第 3 条管。

    python3 scripts/check-release-gates.py      退出码 0 = 对上，1 = 有问题（逐条打印）
"""
from __future__ import annotations

import importlib.util
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("release_preflight", ROOT / "scripts" / "release-preflight.py")
pf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pf)


def _read(path: str) -> str:
    target = ROOT / path
    return target.read_text(encoding="utf-8") if target.is_file() else ""


def script_commands(body: str) -> set:
    """一段 run 里调用本仓脚本的命令：去掉注释行与 ``run:`` 前缀，按 ``&&`` 拆开。"""
    out = set()
    for line in body.splitlines():
        line = line.strip()
        if line.startswith(("#", "- name:", "name:")):
            continue
        line = line.removeprefix("run:").strip()
        out |= {part.strip() for part in line.split("&&") if pf.script_refs(part)}
    return out


def problems(manifest: dict, read=_read, workflow_files=None) -> list:
    out = []
    gates = manifest["gates"]
    used = Counter()

    def gate_refs(where, entry):
        if "gate" not in entry and "role" not in entry:
            out.append(f"{where}：没写 gate 也没写 role")
        for gate in entry.get("gate", []):
            if gate not in gates:
                out.append(f"{where}：指向不存在的关卡 {gate}")
            used[gate] += 1

    # 1. 工作流全部登记；发版工作流逐步对账
    release = manifest["workflows"]
    other = manifest.get("other_workflows", {})
    if workflow_files is None:
        workflow_files = sorted(f".github/workflows/{p.name}" for p in (ROOT / ".github" / "workflows").glob("*.yml"))
    for path in workflow_files:
        if path not in release and path not in other:
            out.append(f"{path}：工作流没登记（发版工作流登进 workflows 并逐步登记，其余登进 other_workflows 写用途）")
    for path in list(release) + list(other):
        if path not in workflow_files:
            out.append(f"{path}：清单里有，仓库里没有这个工作流")
    script_bodies = []
    for path, spec in release.items():
        jobs = pf.workflow_steps(read(path))
        for job in set(jobs) | set(spec["steps"]):
            if job not in jobs:
                out.append(f"{path}：清单里有 job {job}，工作流里没有")
                continue
            if job not in spec["steps"]:
                out.append(f"{path}：job {job} 没登记")
                continue
            listed = spec["steps"][job]
            seen = []
            for step in jobs[job]:
                key = pf.step_key(step)
                seen.append(key)
                if key not in listed:
                    out.append(f"{path} · {job}：步骤「{key}」没登记（是发版关卡就登记 gate 并写合入前在哪跑，否则登记 role）")
                    continue
                if "gate" in listed[key]:
                    script_bodies.append((f"{path} · {key}", "\n".join(step["body"])))
            for key, entry in listed.items():
                gate_refs(f"{path} · {job} · {key}", entry)
                if key not in seen:
                    out.append(f"{path} · {job}：清单里有步骤「{key}」，工作流里没有（改名或删了就同步清单）")

    # 2. deploy.sh 函数、deploy-run.sh 步骤
    dep = manifest["deploy_functions"]
    found = pf.shell_functions(read(dep["script"]))
    for name in sorted(set(found) - set(dep["functions"])):
        out.append(f"{dep['script']}：函数 {name} 没登记（是部署关卡就登记 gate，否则 role）")
    for name in sorted(set(dep["functions"]) - set(found)):
        out.append(f"{dep['script']}：清单里有函数 {name}，脚本里没有")
    for name, entry in dep["functions"].items():
        gate_refs(f"{dep['script']} · {name}", entry)
    run = manifest["deploy_run_steps"]
    found = pf.deploy_run_steps(read(run["script"]))
    for name in sorted(found - set(run["steps"])):
        out.append(f"{run['script']}：步骤 step={name} 没登记")
    for name in sorted(set(run["steps"]) - found):
        out.append(f"{run['script']}：清单里有步骤 {name}，脚本里没有")
    for name, entry in run["steps"].items():
        gate_refs(f"{run['script']} · {name}", entry)

    # 3. 候选车道：发版跑的车道，分支推送时也全跑
    cand = manifest["candidate_lanes"]
    lanes = pf.candidate_lanes(read(cand["script"]))
    real = {k for k in lanes if k != "parallel"}
    if real != set(cand["lanes"]):
        out.append(f"{cand['script']}：车道 {sorted(real)} 与清单 {sorted(cand['lanes'])} 不一致")
    for lane, entry in cand["lanes"].items():
        if entry["gate"] not in gates:
            out.append(f"车道 {lane}：指向不存在的关卡 {entry['gate']}")
    release_lanes = lanes.get(cand["release_runs"], set())
    if f"ci-candidate-checks.sh {cand['release_runs']}" not in read(".github/workflows/build-production.yml"):
        out.append(f"build-production.yml 不再跑 ci-candidate-checks.sh {cand['release_runs']}，同步清单 release_runs")
    pushed = pf.push_lane(read(cand["premerge_workflow"]))
    pushed_lanes = lanes.get(pushed, {pushed})
    for lane in sorted(release_lanes - pushed_lanes):
        out.append(f"{cand['premerge_workflow']}：分支推送只跑 {pushed} 车道，发版构建跑的 {lane} 车道合入前没有地方跑（推送默认车道改成 parallel）")

    # 4. 关卡：合入前在哪跑 / 为什么只能发版时跑；判定用的检查名存在
    for gate_id, gate in gates.items():
        if not used[gate_id] and gate_id not in {e["gate"] for e in cand["lanes"].values()} and not gate.get("standalone"):
            out.append(f"关卡 {gate_id}：没有任何步骤或函数指向它（多余就删）")
        if not hasattr(pf.Preflight, "j_" + gate.get("judge", "")):
            out.append(f"关卡 {gate_id}：判定 {gate.get('judge')} 在 release-preflight.py 里没有实现")
        premerge = gate.get("premerge") or []
        if not premerge and not gate.get("release_only"):
            out.append(f"关卡 {gate_id}：既没写合入前在哪跑（premerge），也没写为什么只能发版时跑（release_only）")
        for item in premerge:
            if "lane" in item:
                if item["lane"] not in pushed_lanes:
                    out.append(f"关卡 {gate_id}：合入前车道 {item['lane']} 分支推送时不跑")
            elif item["step"] not in pf.step_names(read(item["workflow"])):
                out.append(f"关卡 {gate_id}：合入前写的「{item['step']}」在 {item['workflow']} 里没有")
        name = gate.get("check_run")
        if name:
            texts = [read(p) for p in workflow_files]
            if not any(f"\n  {name.strip()}:" in t or f"name: {name}" in t for t in texts):
                out.append(f"关卡 {gate_id}：判定用的 GitHub 检查名「{name}」在工作流里找不到（job 改名了就同步清单）")
        for waiver in gate.get("waivers") or []:
            lacking = [key for key in pf.WAIVER_KEYS if not str(waiver.get(key) or "").strip()]
            if lacking:
                out.append(f"关卡 {gate_id}：放行 {waiver.get('row') or '?'} 缺 {'、'.join(lacking)}（要写明是哪一条记录、用户原话与日期）")
        for key in ("title", "product", "remedy", "duration", "needs"):
            if not gate.get(key):
                out.append(f"关卡 {gate_id}：缺 {key}")

    # 5. 发版关卡步骤里调用的脚本，合入前也调用
    premerge_text = "\n".join(read(p) for p in manifest["premerge_sources"])
    if release_lanes <= pushed_lanes:
        premerge_text += "\n" + read(cand["script"])
    premerge_refs = pf.script_refs(premerge_text)
    allowed = manifest.get("release_only_scripts", {})
    for where, body in script_bodies:
        for ref in sorted(pf.script_refs(body)):
            if ref not in premerge_refs and ref not in allowed:
                out.append(f"{where}：发版时调用 {ref}，合入前没有任何工作流或检查入口调用（加进合入前的检查，或登记 release_only_scripts 写原因）")

    # 6. 写法逐字相同：同一个脚本换了入口或环境，合入前绿不代表发版时绿
    premerge_commands = set()
    for path in manifest["premerge_sources"]:
        if path.endswith(".yml"):
            for steps in pf.workflow_steps(read(path)).values():
                for step in steps:
                    premerge_commands |= script_commands("\n".join(step["body"]))
    for where, body in script_bodies:
        for command in sorted(script_commands(body) - premerge_commands):
            refs = pf.script_refs(command)
            if cand["script"] in refs or refs <= set(allowed) or not refs <= premerge_refs:
                continue
            out.append(f"{where}：发版时跑「{command}」，合入前的工作流里没有一字不差的同一条命令（两边共用一个脚本入口）")
    for ref in allowed:
        if not (ROOT / ref).is_file() and read(ref) == "":
            out.append(f"release_only_scripts：{ref} 不存在")
    return out


def main() -> int:
    found = problems(pf.load_manifest())
    for line in found:
        print(line)
    print(f"发版关卡清单对账：{'通过' if not found else f'{len(found)} 处对不上'}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
