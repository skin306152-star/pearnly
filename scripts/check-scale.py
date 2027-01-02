#!/usr/bin/env python3
"""量大闸门：新入口不走共用做法就报出来（用户 2027-01-01：「清单只许减不许加例外」）。

入口清单由 `scripts/scale/entries.py` 从代码生成，没有人手登记这一步，所以漏不掉。规则都按「入口」认，不按文件计数——
`check-unbounded-queries.py`、`check-loop-queries.py` 拦的是新写的慢查询；这里补的是**新入口调了旧的慢函数**（那边文件计数不变，拦不住）。

| 规则 | 认什么 | 共用做法 |
| --- | --- | --- |
| download | 自己把文件塞进下载响应的函数 | `pearnly_core.exports.service` 的 `deliver` / `give`（大的自动排后台、做完推送） |
| import | 接口在请求里直接解析表格，够不着任何后台任务 | 超过一定行数排后台并给真实进度，照 `inventory/count_import.py` |
| list | 接口两层以内有没上限的取数，又不收分页参数 | `limit_start` / `limit_page_length` 服务端分页（docs/development/architecture.md「列表、选择与搜索」） |
| loop | 接口两层以内有循环查库 | 循环外 `["in", 名单]` 一次取回 |
| job | 后台任务没给任务名，同一件事点几次就叠几趟 | `pearnly_core.transaction.queue.enqueue_once` / `enqueue_latest` |
| unclassified | 归不进十类，也没写明为什么单列 | 在 `scripts/scale/classes.toml` 补归类规则 |

存量在 `scripts/scale/baseline.json`（规则 → 入口）。三条规矩：
1. 不在名单里的新入口犯了规则 → 失败；
2. 名单里已经改好（或已不存在）的还留着 → 失败，用 `--update` 删掉；
3. 名单相对 `origin/main`（或 `--base` / 环境变量 FLOWS_BASE）多出条目 → 失败，手工往里加也过不了。函数搬家（规则与函数名相同、
   旧条目同时消失）不算多出。本闸门没有自己的放行标记；查询确实有界的，照旧在那一行写 `# bounded:` / `# loop-query:` 理由（两道旧闸门管）。
4. 十类预算（`classes.toml` 的 `[class.budget]`）定下来以后只许收紧。

    python3 scripts/check-scale.py             # 检查
    python3 scripts/check-scale.py --update    # 删掉已改好的条目（只减不增）
    python3 scripts/check-scale.py --new       # 列出相对基线提交新增的入口与它们的类（提醒要补三档实测，不判失败）

只读代码得出的「没报」不等于「够快」：秒数由预算测试（`scripts/perf/scale_budget.py`）和待跑表真跑得出。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "scale"))
import entries as scale  # noqa: E402

BASELINE = "scripts/scale/baseline.json"
CLASSES = "scripts/scale/classes.toml"
EXPORT_LAYER = "pearnly_core.exports."
RULES = {
    "download": "自己回文件：改走 pearnly_core.exports.service 的 deliver / give",
    "import": "在请求里直接解析表格：行数多时排后台并给真实进度（照 inventory/count_import.py）",
    "list": "取数没有上限又不收分页参数：用服务端分页（limit_start / limit_page_length）",
    "loop": "循环里查库：循环外按名单一次取回建字典",
    "job": "后台任务没给任务名，会叠着排：用 pearnly_core.transaction.queue.enqueue_once",
    "unclassified": "归不进十类：在 scripts/scale/classes.toml 补归类规则",
}


def violations(found, code) -> dict[str, list[str]]:
    out = {rule: set() for rule in RULES}
    for full, marks in code.own.items():
        if "download" in marks and not full.startswith(EXPORT_LAYER):
            out["download"].add(full)
    for entry in found:
        marks = entry.marks
        if not entry.klass and not entry.rule:
            out["unclassified"].add(entry.id)
        if "job-no-id" in marks:
            out["job"].add(entry.id)
        if entry.kind != "api":
            continue
        if "parse" in marks and "job" not in marks:
            out["import"].add(entry.id)
        if marks.get("unbounded", 99) <= scale.NEAR and "paged" not in marks:
            out["list"].add(entry.id)
        if marks.get("loop-query", 99) <= scale.NEAR:
            out["loop"].add(entry.id)
    return {rule: sorted(names) for rule, names in out.items()}


def _tail(name: str) -> str:
    return name.rpartition(".")[2]


def added(now: dict, before: dict) -> list[tuple[str, str]]:
    """名单比基线多出来的条目；同一规则下同名函数从旧位置搬走的，抵掉一条。"""
    out = []
    for rule, names in now.items():
        old = set(before.get(rule, ()))
        gone = [_tail(n) for n in old - set(names)]
        for name in sorted(set(names) - old):
            if _tail(name) in gone:
                gone.remove(_tail(name))
            else:
                out.append((rule, name))
    return out


def problems(current: dict, listed: dict, before: dict | None) -> list[str]:
    out = []
    for rule in RULES:
        have, known = set(current.get(rule, ())), set(listed.get(rule, ()))
        out += [f"新增［{rule}］{name}\n    {RULES[rule]}" for name in sorted(have - known)]
        out += [f"已改好还留在名单里［{rule}］{name}\n    跑 python3 scripts/check-scale.py --update" for name in sorted(known - have)]
    out += [f"不认识的规则：{rule}" for rule in listed if rule not in RULES]
    if before is not None:
        out += [f"名单多出条目［{rule}］{name}\n    名单只许减不许加：改代码，不改名单" for rule, name in added(listed, before)]
    return out


def loosened(now: dict, before: dict | None) -> list[str]:
    """定下来的预算只许收紧：不许调高秒数、调小数据量、退回草案或删掉。草案随实测改，不管。"""
    current = {c["id"]: c["budget"] for c in now["class"]}
    out = []
    for klass in (before or {}).get("class", ()):
        old, new = klass["budget"], current.get(klass["id"])
        if old["state"] == "set" and (new is None or new["state"] != "set" or new["entry"] != old["entry"]
                                      or new["seconds"] > old["seconds"] or new["size"] < old["size"]):
            out.append(f"第 {klass['id']} 类的预算放宽了（{old['size']} 行 {old['seconds']} 秒）\n    定下来的预算只许收紧")
    return out


def _git(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=ROOT, capture_output=True, text=True)


def base_commit(ref: str) -> str:
    found = _git("merge-base", ref, "HEAD")
    if found.returncode:
        raise SystemExit(f"量大闸门：找不到基线提交 {ref}（{found.stderr.strip()}）——先 git fetch origin，或用 --base 指定")
    return found.stdout.strip()


def at_base(commit: str, path: str, parse):
    """基线提交里的这份文件；那时还没有（第一次引入）就是 None。"""
    shown = _git("show", f"{commit}:{path}")
    return parse(shown.stdout) if shown.returncode == 0 else None


def new_entries(found, commit: str) -> list:
    """相对基线提交新增的入口：把那一版解到临时目录再扫一遍。"""
    with tempfile.TemporaryDirectory(prefix="pearnly-scale-") as folder:
        archive = Path(folder) / "base.tar"
        subprocess.run(["git", "-c", "core.quotepath=off", "archive", "-o", str(archive), commit], cwd=ROOT, check=True)
        tree = Path(folder) / "tree"
        with tarfile.open(archive) as handle:
            handle.extractall(tree, filter="data")
        subprocess.run(["git", "-c", "core.quotepath=off", "init", "-q"], cwd=tree, check=True)
        subprocess.run(["git", "-c", "core.quotepath=off", "add", "-A", "-f"], cwd=tree, check=True)
        before = {e.id for e in scale.collect(tree)[0]}
    return [e for e in found if e.id not in before]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default=os.environ.get("FLOWS_BASE") or "origin/main")
    parser.add_argument("--update", action="store_true")
    parser.add_argument("--new", action="store_true")
    args = parser.parse_args(argv)
    found, code = scale.collect()
    current = violations(found, code)
    path = ROOT / BASELINE
    if args.new:
        names = {c["id"]: c["name"] for c in scale.rules()["class"]}
        fresh = new_entries(found, base_commit(args.base))
        for entry in fresh:
            print(f"{entry.klass or '单列'} {names.get(entry.klass, entry.rule)}\t{entry.id}")
        print(f"新增入口 {len(fresh)} 个：合入小表写上各自三档实测")
        return 0
    commit = base_commit(args.base)
    before = at_base(commit, BASELINE, json.loads)
    if args.update:
        old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        extra = added(current, old) if old is not None else []
        if extra:
            print("名单只许减不许加，这些先改代码：", file=sys.stderr)
            print("\n".join(f"  ［{rule}］{name}" for rule, name in extra), file=sys.stderr)
            return 1
        path.write_text(json.dumps(current, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"名单已写：{sum(map(len, current.values()))} 条")
        return 0
    listed = json.loads(path.read_text(encoding="utf-8"))
    trouble = problems(current, listed, before) + loosened(scale.rules(), at_base(commit, CLASSES, tomllib.loads))
    if trouble:
        print("量大闸门：")
        print("\n".join(trouble))
        return 1
    print(f"量大闸门：通过（入口 {len(found)} 个；存量 " + "、".join(f"{r} {len(n)}" for r, n in listed.items()) + "）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
