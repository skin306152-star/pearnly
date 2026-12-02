#!/usr/bin/env python3
"""取号等锁闸门：拦新增的「循环里一条条取号写库、循环内既不提交也不预留号段」（2026-12-02）。

起因：锁定版本 Frappe 的 ``format:XXX-{#####}`` 让 30 个 DocType 共用 ``tabSeries`` 里 ``name=''`` 一行计数器，取号是
``SELECT … FOR UPDATE``、锁到事务提交。主档同步在一个事务里逐笔写上千笔库存流水，全站建单等满 50 秒报 1205（生产 CO-198854 引导调拨；
评估 ``docs/work/2026-12-02-series-lock-评估.md``，复现 ``scripts/regression/series_lock_stress.py``）。

算作「循环里取号」：``for`` / ``while`` 循环体（不含嵌套的函数）里调了 ``apply_movement(``（一笔库存流水一个号）或 ``.insert(``
（新建一条文档）。循环体里同时有下面任一样就算分段了，不拦：

- ``frappe.db.commit(`` / ``db.commit(``（每笔或分段提交）；
- ``.advance(``（共用的分段提交 ``pearnly_core.transaction.segments.Segments``）/ ``_written(``（主档同步落库）；
- ``reserve(``（``express.bulk.reserve`` 先预留号段、立刻提交放锁）。

一张单据的明细（一张单一个事务、按约定不拆）、确实很少的行（固定的几条字典）在循环那一行写 ``# series-ok: 原因``。
存量登记在 ``scripts/series-lock-baseline.json``（按文件计数）：**只许减少不许增加**；修掉一处后用 ``--update`` 降基线。

    python3 scripts/check-series-lock.py            # 检查；有文件超出基线就失败
    python3 scripts/check-series-lock.py --list     # 逐处列出（文件:行）
    python3 scripts/check-series-lock.py --update   # 按当前代码重写基线（只能在减少时用；增加时拒绝）

只读（--update 只写基线文件）；不连网络。
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "scripts" / "series-lock-baseline.json"
SKIP_PARTS = {"node_modules", "tests", "patches", "__pycache__"}
TAKES = {"apply_movement", "insert"}
RELEASES = {"commit", "advance", "_written", "reserve"}
MARKER = "series-ok:"


def _name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _calls(nodes):
    """循环体里的调用名（不进嵌套的函数 / lambda / 类）。"""
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call) and not (_name(node) == "insert" and len(node.args) == 2):
            yield _name(node)  # ``list.insert(i, x)`` 不是建文档
        stack.extend(ast.iter_child_nodes(node))


def python_hits(path: Path) -> list[int]:
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = source.splitlines()
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            continue
        names = set(_calls(node.body))
        if not names & TAKES or names & RELEASES:
            continue
        if MARKER in (lines[node.lineno - 1] if 0 < node.lineno <= len(lines) else ""):
            continue
        hits.append(node.lineno)
    return sorted(hits)


def scan(root: Path = ROOT) -> dict[str, list[int]]:
    found = {}
    for path in sorted((root / "apps").rglob("*.py")):
        if SKIP_PARTS & set(path.relative_to(root).parts) or path.name.startswith("test_"):
            continue
        hits = python_hits(path)
        if hits:
            found[str(path.relative_to(root))] = hits
    return found


def compare(found: dict[str, list[int]], baseline: dict[str, int]) -> list[str]:
    return [f"{file}: {len(hits)} 处（基线 {baseline.get(file, 0)}）：第 {', '.join(map(str, hits))} 行"
            for file, hits in sorted(found.items()) if len(hits) > baseline.get(file, 0)]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--list", action="store_true", help="逐处列出")
    parser.add_argument("--update", action="store_true", help="按当前代码降低基线（不许增加）")
    args = parser.parse_args(argv)
    found = scan()
    baseline = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
    if args.list:
        for file, hits in found.items():
            print(f"{file}: {', '.join(map(str, hits))}")
        return 0
    problems = compare(found, baseline)
    if args.update:
        if problems:
            print("基线只许减少：下面这些超出了，先分段提交 / 预留号段，或写 series-ok 原因", file=sys.stderr)
            print("\n".join(problems), file=sys.stderr)
            return 1
        BASELINE.write_text(json.dumps({file: len(hits) for file, hits in found.items()}, ensure_ascii=False, indent=1,
                                       sort_keys=True) + "\n", encoding="utf-8")
        print(f"基线已更新：{len(found)} 个文件、{sum(map(len, found.values()))} 处")
        return 0
    if problems:
        print("取号等锁闸门：有新增的「循环里逐条取号写库、循环内不提交也不预留号段」（分段提交、bulk.reserve，"
              "或一张单的明细写 series-ok 原因）")
        print("\n".join(problems))
        return 1
    total = sum(map(len, found.values()))
    print(f"取号等锁闸门：通过（存量 {total} 处、{len(found)} 个文件，未超出基线）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
