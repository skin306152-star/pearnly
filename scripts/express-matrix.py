#!/usr/bin/env python3
"""CC 读写 Express 账套的覆盖矩阵（ADR-029）：登记表 ``companion/express_matrix.json``，结果 ``companion/express_matrix_results.json``。

    python3 scripts/express-matrix.py cells                       # 列出全部格子（类型 × 套件、入口 × 套件、说明格）
    python3 scripts/express-matrix.py record --suite b62 --tree <源码树哈希> --summary res/summary-*.log --results res/*.jsonl
    python3 scripts/express-matrix.py record --suite biga_run --tree <哈希> --drive drv-B10.jsonl drv-B2.jsonl
    python3 scripts/express-matrix.py record --suite biga --scenario multi_pc --tree <哈希> --drive drv-M1.jsonl drv-M2.jsonl --verify verify-M.jsonl
    python3 scripts/express-matrix.py check [--tree <哈希>]         # 发版闸门：每格都有绑定本次源码树的通过记录，缺一格 / 红一格即失败

源码树哈希 = ``git rev-parse HEAD:companion/src``（只看产品代码；登记表、结果、测试脚本改动不影响）。
判定规则（每格）：
- small / b62 / nlt68 / multi_wh（真 runner 回归，``express-shared-write-regression.py``）：该类型在该语料 0 失败、至少 1 本 ok
  （small 要求每本都 ok）；回归本身已含新旧逐字节、索引 = 重建、撤回、CALSTA、不整表读、文件读层计量不超预算。
- biga_*（全条件极端驱动 ``live_drive``）：每张都写成、读取层计量 0 超预算、0 退回整表读、单张耗时 ≤ ``budget.seconds``，
  且实测读到的表 ⊆ 这个类型 / 入口登记的 ``tables``（多读一张未登记的表即红）。
- 只读入口（biga_read）：同上，按入口记；登记了 ``copy_seconds`` / ``decode_seconds`` 的（整表内容型）另按驱动记下的 meta 判这两项。说明格（kind = note）只需登记表里写明理由，不记结果。
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "companion" / "express_matrix.json"
RESULTS = ROOT / "companion" / "express_matrix_results.json"


def load(path: Path = REGISTRY) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def cells(reg: dict) -> list:
    out = []
    for name, spec in reg["types"].items():
        for suite in reg["type_suites"]:
            if suite == "multi_wh" and not spec.get("stock"):
                continue
            out.append({"id": f"{name}|{suite}", "kind": "type", "name": name, "suite": suite})
    for name, spec in reg["entries"].items():
        if spec["kind"] == "read":
            out.append({"id": f"{name}|biga_read", "kind": "entry", "name": name, "suite": "biga_read"})
        elif spec["kind"] == "background":
            out.append({"id": f"{name}|biga_background", "kind": "entry", "name": name, "suite": "biga_background"})
    for name, spec in reg.get("scenarios", {}).items():
        out.append({"id": f"{name}|{spec['suite']}", "kind": spec.get("kind", "scenario"), "name": name, "suite": spec["suite"]})
    return out


def tree_hash() -> str:
    return subprocess.run(["git", "-c", "core.quotepath=off", "rev-parse", "HEAD:companion/src"], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout.strip()


def _results() -> dict:
    return json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {"cells": {}}


def _save(results: dict) -> None:
    RESULTS.write_text(json.dumps(results, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def _put(results, cell_id, tree, ok, evidence, detail):
    results["cells"][cell_id] = {"tree": tree, "pass": bool(ok), "evidence": evidence, "detail": detail,
                                 "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


VARIANT_SUITES = ("small", "b62", "nlt68", "biga_upgrade", "biga_first", "biga_run")   # 变体要一起跑的套；多仓格只从 b62 里挑几本看原类型


def _summary_lines(paths):
    """回归 summary 日志：「类型 套件 {"ok": n, "fail": n, "skip": n} sec=…」→ {类型: 计数}（同一类型后出现的覆盖先出现的）。"""
    out = {}
    for path in paths:
        for line in Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines():
            parts = line.split(" ", 2)
            if len(parts) == 3 and parts[2].startswith("{"):
                try:
                    counts = json.loads(parts[2].split("} ")[0] + "}")
                except ValueError:
                    continue
                out.setdefault(parts[0], {"ok": 0, "fail": 0, "skip": 0})
                for key in ("ok", "fail", "skip"):
                    out[parts[0]][key] += int(counts.get(key, 0))
    return out


def record_regression(reg, results, suite, tree, summaries, expected_fail):
    counts = _summary_lines(summaries)
    for name in reg["types"]:
        if f"{name}|{suite}" not in {c["id"] for c in cells(reg)}:
            continue
        got = counts.get(name)
        if got is None:
            continue
        allowed = expected_fail.get(name, 0)
        ok = got["fail"] <= allowed and got["ok"] >= 1 and (suite != "small" or got["skip"] == 0)
        for variant, rule in reg.get("variants", {}).get(name, {}).items():   # 变体没跑、有红、整套一本都没写成，这一格都不过
            found = counts.get(variant) or {"ok": 0, "fail": 0, "skip": 0}
            got = {**got, "variants": {**got.get("variants", {}), variant: found}}
            same = sum(found.values()) == sum(got[state] for state in ("ok", "fail", "skip")) > 0   # 与原类型跑的本数一样
            ok = ok and same and found["fail"] == 0 and (found["ok"] >= 1 or suite not in rule["written_in"])
        _put(results, f"{name}|{suite}", tree, ok, ",".join(str(p) for p in summaries), got)


def _drive_rows(paths):
    rows = []
    for path in paths:
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("{"):
                rows.append(json.loads(line))
    return rows


def _tables(reads: dict) -> set:
    return {key.split("@", 1)[0] for key in (reads or {})}


def record_drive(reg, results, suite, tree, paths, alias, first_only=False):
    by_type, ran = {}, set()
    owner = {variant: name for name, names in reg.get("variants", {}).items() for variant in names}
    for row in _drive_rows(paths):
        if first_only and row.get("i") not in (0, None):
            continue
        ran.add(row["type"])
        by_type.setdefault(alias.get(row["type"], owner.get(row["type"], row["type"])), []).append(row)
    for name, rows in by_type.items():
        spec = reg["types"].get(name) or reg["entries"].get(name)
        if spec is None:
            continue
        limit = spec.get("seconds", reg["budget"]["seconds"])   # 只读入口按自己的请求租约
        declared = set(spec.get("tables", []))
        variants = {}
        problems = [f"variant {variant} not run" for variant in reg.get("variants", {}).get(name, []) if variant not in ran]
        for variant, rule in reg.get("variants", {}).get(name, {}).items():
            mine, proof = [row for row in rows if row["type"] == variant], rule["reads"]
            variants[variant] = len(mine)
            if "biga" not in rule["written_in"] and mine and all(row.get("state") == "skip" for row in mine):
                rows = [row for row in rows if row["type"] != variant]   # 这套大账套上没有这种货：跑过、挑不到，不算不过
                continue
            if mine and suite == "biga_run" and len(mine) < 2:
                problems.append(f"variant {variant} written {len(mine)} time(s) in the run of several")
            problems += [f"variant {variant} #{row.get('i')} did not get there: {sorted(set(proof) - _tables(row.get('reads')))} not read"
                         for row in mine if row.get("ok") and set(proof) - _tables(row.get("reads"))]
        problems += [f"{note or 'plain'} read not run" for note in spec.get("needs", []) if note not in {row.get("note") or "" for row in rows}]   # 同一入口要分几种情形各读一次
        if all(row["type"] in owner for row in rows):
            problems.append("only variants were run")
        for row in rows:
            if row.get("state") == "skip":
                problems.append(f"skip {row.get('why')}")
                continue
            if not row.get("ok"):
                problems.append(f"#{row.get('i')} not written {row.get('code')} {str(row.get('error'))[:80]}")
            if row.get("skipped") or row["type"] in owner and row.get("ok") and "skipped" not in row:   # 没有这一栏 = 旧驱动写的，说不清写没写
                problems.append(f"#{row.get('i')} taken for a document written before, nothing was written")
            if row.get("over_budget"):
                problems.append(f"#{row.get('i')} over budget {row['over_budget']}")
            if row.get("whole_reads"):
                problems.append(f"#{row.get('i')} whole reads {row['whole_reads']}")
            if (row.get("sec") or 0) > limit:
                problems.append(f"#{row.get('i')} {row['sec']} s > {limit} s")
            for key in ("copy_seconds", "decode_seconds"):   # 整表内容型只读入口：复制、解码分开实测，各有上限（ADR-029）
                if key in spec:
                    got = (row.get("meta") or {}).get(key)
                    if got is None:
                        problems.append(f"#{row.get('i')} no {key} in meta")
                    elif got > spec[key]:
                        problems.append(f"#{row.get('i')} {key} {got} > {spec[key]}")
            extra = _tables(row.get("reads")) - declared
            if extra:
                problems.append(f"#{row.get('i')} undeclared tables {sorted(extra)}")
        detail = {"docs": len(rows), "variants": variants, "sec": [row.get("sec") for row in rows], "problems": problems,
                  "copy_decode": [[(row.get("meta") or {}).get(k) for k in ("copy_seconds", "copy_mb", "decode_seconds")]
                                  for row in rows if spec.get("copy_seconds") is not None],
                  "max_reads": max([max([c["reads"] for c in (row.get("reads") or {}).values()] or [0]) for row in rows] or [0])}
        _put(results, f"{name}|{suite}", tree, not problems and rows, ",".join(str(p) for p in paths), detail)


def record_multi_pc(reg, results, tree, paths, verify_paths):
    """两台电脑同账套（``multi_pc|biga``）：两台各自的驱动结果（同一本 BIGN，类型 sales）全部写成、0 超预算、0 退回整表读、单张耗时
    ≤ ``budget.seconds``，两台合起来单号不重复；写后核对（``verify`` 行：账套里每个单号恰好一行未删单头、索引 = 重建）0 问题。"""
    rows = [dict(row, _from=Path(str(path)).stem) for path in paths for row in _drive_rows([path]) if row.get("state") != "skip"]
    problems, seen = [], {}
    machines = {row["_from"] for row in rows}
    for row in rows:
        tag = f"{row['_from']}#{row.get('i')}"
        if not row.get("ok"):
            problems.append(f"{tag} not written {row.get('code')}")
        if row.get("over_budget") or row.get("whole_reads"):
            problems.append(f"{tag} over budget {row.get('over_budget') or row.get('whole_reads')}")
        if (row.get("sec") or 0) > reg["budget"]["seconds"]:
            problems.append(f"{tag} {row['sec']} s")
        if row.get("docnum"):
            if row["docnum"] in seen:
                problems.append(f"{row['docnum']} written twice ({seen[row['docnum']]}, {tag})")
            seen[row["docnum"]] = tag
    checks = [row for row in _drive_rows(verify_paths) if row.get("type") == "verify"]
    for row in checks:
        problems += [f"verify {item}" for item in row.get("problems", [])]
    ok = bool(rows) and len(machines) >= 2 and bool(checks) and not problems
    if len(machines) < 2:
        problems.append("needs drive results from two machines")
    if not checks:
        problems.append("no verify result")
    _put(results, "multi_pc|biga", tree, ok, ",".join(str(p) for p in [*paths, *verify_paths]),
         {"docs": len(rows), "docnums": len(seen), "problems": problems[:20]})


def record_background(reg, results, tree, paths, purpose="repair", entry="repair_check"):
    """后台入口（补齐查漏）：BIGA 每次写单期间，登记用途 ``#repair`` 下每张表的读次数都 ≤ 预算，且至少有一次真的跑过。"""
    worst, seen, problems = 0, 0, []
    for row in _drive_rows(paths):
        mine = {k: c for k, c in (row.get("reads") or {}).items() if k.endswith("#" + purpose)}
        if mine:
            seen += 1
        for key, cell in mine.items():
            worst = max(worst, cell["reads"])
            if cell["reads"] > reg["budget"]["reads"]:
                problems.append(f"{row.get('type')}#{row.get('i')} {key} {cell['reads']} reads")
    _put(results, f"{entry}|biga_background", tree, seen and not problems, ",".join(str(p) for p in paths),
         {"docs_with_repair_reads": seen, "max_reads": worst, "problems": problems[:20]})


def record_books(reg, results, suite, tree, paths, books):
    """多仓格：b62 回归逐本结果里只看多仓账套（``books``）：0 失败、至少 1 本 ok。"""
    wanted = {b.strip() for b in books if b.strip()}
    for path in paths:
        name = Path(path).name.split("-books62")[0]
        if f"{name}|{suite}" not in {c["id"] for c in cells(reg)}:
            continue
        rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines() if line.startswith("{")]
        mine = [r for r in rows if Path(str(r.get("book", ""))).name in wanted]
        allowed = reg.get("expected_fail", {}).get("b62", {}).get(name, 0)
        fails = [Path(str(r.get("book"))).name for r in mine if r.get("state") == "fail"]
        oks = [Path(str(r.get("book"))).name for r in mine if r.get("state") == "ok"]
        _put(results, f"{name}|{suite}", tree, len(fails) <= allowed and oks, path, {"ok": oks, "fail": fails})


def check(reg, results, tree) -> list:
    missing = []
    for cell in cells(reg):
        if cell["kind"] == "note":
            continue
        got = results["cells"].get(cell["id"])
        if got is None:
            missing.append(f"{cell['id']}: no result")
        elif got["tree"] != tree:
            missing.append(f"{cell['id']}: result is for {got['tree'][:12]}, not {tree[:12]}")
        elif cell["suite"] in VARIANT_SUITES and set(reg.get("variants", {}).get(cell["name"], {})) - set((got.get("detail") or {}).get("variants") or {}):
            missing.append(f"{cell['id']}: recorded without the variants of this type")   # 变体登记之前记的，同一棵源码树也不作数
        elif not got["pass"]:
            missing.append(f"{cell['id']}: red {json.dumps(got.get('detail'), ensure_ascii=False)[:200]}")
    return missing


def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("cells")
    r = sub.add_parser("record")
    r.add_argument("--suite", required=True)
    r.add_argument("--tree", required=True)
    r.add_argument("--summary", nargs="*", default=[])
    r.add_argument("--drive", nargs="*", default=[])
    r.add_argument("--alias", nargs="*", default=[], help="驱动类型名=登记名，例 refund_live=refund")
    r.add_argument("--expected-fail", nargs="*", default=[], help="类型=本数（登记表 expected_fail 里写明原因的）")
    r.add_argument("--first-only", action="store_true", help="驱动结果只取每类第一张（biga_first）")
    r.add_argument("--books", default="", help="多仓账套名单文件（multi_wh）")
    r.add_argument("--results", nargs="*", default=[], help="回归逐本结果 jsonl（multi_wh）")
    r.add_argument("--scenario", default="", help="场景格：multi_pc（--drive 两台的驱动结果，--verify 写后核对）")
    r.add_argument("--verify", nargs="*", default=[], help="写后核对结果 jsonl（multi_pc）")
    c = sub.add_parser("check")
    c.add_argument("--tree", default="")
    a = p.parse_args()
    reg = load()
    if a.cmd == "cells":
        for cell in cells(reg):
            print(cell["id"])
        print(f"{len(cells(reg))} cells", file=sys.stderr)
        return 0
    results = _results()
    if a.cmd == "record":
        paths = [x for pattern in a.summary for x in sorted(glob.glob(pattern))]
        if paths:
            expected = {k: int(v) for k, v in (item.split("=", 1) for item in a.expected_fail)}
            expected.update({k: int(v) for k, v in reg.get("expected_fail", {}).get(a.suite, {}).items()})
            record_regression(reg, results, a.suite, a.tree, paths, expected)
        drives = [x for pattern in a.drive for x in sorted(glob.glob(pattern))]
        if a.scenario == "multi_pc":
            record_multi_pc(reg, results, a.tree, drives, [x for pattern in a.verify for x in sorted(glob.glob(pattern))])
            _save(results)
            return 0
        if drives and a.suite != "biga_background":
            record_drive(reg, results, a.suite, a.tree, drives, dict(item.split("=", 1) for item in a.alias), a.first_only)
        if drives and a.suite == "biga_background":
            record_background(reg, results, a.tree, drives)
        per_book = [x for pattern in a.results for x in sorted(glob.glob(pattern))]
        if per_book and a.books:
            record_books(reg, results, a.suite, a.tree, per_book, Path(a.books).read_text(encoding="utf-8").splitlines())
        _save(results)
        return 0
    tree = a.tree or tree_hash()
    missing = check(reg, results, tree)
    for line in missing:
        print(line)
    total = len([c for c in cells(reg) if c["kind"] != "note"])
    print(f"{total - len(missing)}/{total} cells pass for companion/src {tree[:12]}")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
