#!/usr/bin/env python3
"""只收 GET 的白名单接口里写了库却不提交（11-30）。

Frappe 的 GET 结束时默认整笔回滚（`frappe.app.sync_database`：只有 POST 等或 ``frappe.local.flags.commit`` 才提交）。GET 接口
（或它往下调的本仓函数）里建记录、改值、删行、建按需请求、排后台任务，页面拿到的是改过的数据，库里却回滚了——10-03 导出
（GET 里建导出任务）、11-30 CC 引导取卡（GET 里请电脑读、落库、取走请求行，卡片转圈 60 秒）都踩过。

判法（启发式，静态）：从每个 ``@frappe.whitelist(methods=["GET"])`` 的函数出发，按本仓的导入关系往下追 :data:`DEPTH` 层函数，
找写库的调用（:data:`WRITES`）；接口自己（或追到的函数）设了 ``frappe.local.flags.commit`` / 调了 ``frappe.db.commit`` 的算已处理。
命中的要么改成 POST、要么在接口里设提交标记，确属误报的登记到 ``scripts/get-writes-baseline.tsv``（存量基线只许减少）。
按声明动态调产品函数的（引导取卡 / 搜索选项，:data:`DYNAMIC`）追不进去，调到它就当会写库；其余跨产品 hooks 分派追不到。

    python3 scripts/check-get-writes.py            # 新增的命中失败
    python3 scripts/check-get-writes.py --list     # 列出全部命中（含基线）
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT / "apps"
BASELINE = ROOT / "scripts" / "get-writes-baseline.tsv"
DEPTH = 5
# 写库的调用：属性名（``x.insert(``、``frappe.db.set_value(`` …）与按需请求 / 后台任务的入口
WRITE_ATTRS = {"insert", "save", "db_insert", "db_update", "db_set", "set_value", "delete_doc", "new_doc",
               "enqueue", "enqueue_doc", "submit", "cancel", "rename_doc"}
WRITE_DOTTED = {"frappe.db.delete", "frappe.db.sql_ddl", "requests.create", "documents.new", "documents.remove",
                "frappe.db.bulk_insert"}
SQL_WRITE = ("insert ", "update ", "delete ", "replace ")
COMMIT_MARKS = {"frappe.db.commit"}
# 按声明动态调产品函数的入口（引导卡的选项函数会请电脑读、落库），静态追不进去：调到它就当会写库
DYNAMIC = {("pearnly_core.assistant.guide.run", "view_of"), ("pearnly_core.assistant.guide.run", "search"),
           ("pearnly_core.assistant.guide.run", "view")}


def _dotted(node) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _module_name(path: Path) -> str:
    rel = path.relative_to(APPS).with_suffix("")
    parts = rel.parts[1:]  # apps/<app>/<pkg>/... → <pkg>....
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


class Index:
    def __init__(self):
        self.modules: dict[str, Path] = {}
        for path in APPS.glob("*/*/**/*.py"):
            if "/tests/" in str(path) or path.name.startswith("test_"):
                continue
            self.modules[_module_name(path)] = path
        self._parsed: dict[str, tuple] = {}

    def parsed(self, module):
        if module not in self._parsed:
            path = self.modules.get(module)
            if path is None:
                self._parsed[module] = (None, {}, {})
            else:
                try:
                    tree = ast.parse(path.read_text(encoding="utf-8"))
                except SyntaxError:
                    tree = None
                funcs = {node.name: node for node in (tree.body if tree else ())
                         if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
                self._parsed[module] = (tree, funcs, self._imports(module, tree))
        return self._parsed[module]

    def _imports(self, module, tree) -> dict:
        """名字 → ("mod", 模块) 或 ("func", 模块, 函数)：模块顶层与函数里的导入一并收（本仓惯用函数里导入）。"""
        found = {}
        for node in ast.walk(tree) if tree else ():
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in self.modules:
                        found[alias.asname or alias.name.split(".")[-1]] = ("mod", alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                base = node.module
                if node.level:
                    base = ".".join(module.split(".")[:-node.level] + ([node.module] if node.module else []))
                for alias in node.names:
                    name = alias.asname or alias.name
                    if f"{base}.{alias.name}" in self.modules:
                        found[name] = ("mod", f"{base}.{alias.name}")
                    elif base in self.modules:
                        found[name] = ("func", base, alias.name)
        return found


def _flags_commit(func) -> bool:
    """这个函数设了 ``frappe.local.flags.commit``（对整个请求生效：成功时提交）。"""
    return any(_dotted(target) == "frappe.local.flags.commit"
               for node in ast.walk(func) if isinstance(node, ast.Assign) for target in node.targets)


def _writes_in(func) -> tuple[list, list, bool]:
    """这个函数体里：写库调用（行号、写法）、往下调的调用（点号名）、有没有提交 / 设提交标记。"""
    writes, calls, commits = [], [], _flags_commit(func)
    for node in ast.walk(func):
        if not isinstance(node, ast.Call):
            continue
        dotted = _dotted(node.func)
        if dotted in COMMIT_MARKS:
            commits = True
        attr = node.func.attr if isinstance(node.func, ast.Attribute) else ""
        # 写进 Redis 的（``frappe.cache.set_value``、``_store().set_value`` / ``pearnly_state.store().set_value``）不是库
        redis = dotted.startswith(("frappe.cache.", "cache.", "self.cache")) or (
            isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Call))
        if dotted in WRITE_DOTTED or (attr in WRITE_ATTRS and not redis):
            writes.append((node.lineno, dotted or attr))
        elif dotted in ("frappe.db.sql",) and node.args and isinstance(node.args[0], ast.Constant) \
                and str(node.args[0].value).strip().lower().startswith(SQL_WRITE):
            writes.append((node.lineno, "frappe.db.sql write"))
        if dotted:
            calls.append(dotted)
    return writes, calls, commits


def scan(index: Index):
    hits = []
    for module, path in sorted(index.modules.items()):
        tree, funcs, _imports = index.parsed(module)
        for name, func in funcs.items():
            if not any(_dotted(getattr(dec, "func", dec)) == "frappe.whitelist" and any(
                    kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple))
                    and [getattr(item, "value", None) for item in kw.value.elts] == ["GET"]
                    for kw in getattr(dec, "keywords", ())) for dec in func.decorator_list):
                continue
            found = _follow(index, module, name, set(), 0)
            if found["writes"] and not found["commits"]:
                hits.append((f"{module}.{name}", found["writes"][0]))
    return hits


def _follow(index, module, name, seen, depth):
    out = {"writes": [], "commits": False}
    key = (module, name)
    if key in seen or depth > DEPTH:
        return out
    seen.add(key)
    _tree, funcs, imports = index.parsed(module)
    func = funcs.get(name)
    if func is None:
        return out
    writes, calls, commits = _writes_in(func)
    if _flags_commit(func):
        out["commits"] = True  # 调用链上设了提交标记：整个请求成功时提交（如 `assistant.api._keep_reads`）
    if commits:
        if depth == 0:
            out["commits"] = True  # 接口自己提交
            return out
        writes = []  # 写库的这一层自己提交了（如 `assistant.push._generate`）
    out["writes"] = [f"{module}:{line} {what}" for line, what in writes]
    for dotted in calls:
        head, _, rest = dotted.partition(".")
        target = None
        if not rest and head in funcs:
            target = (module, head)
        elif not rest and imports.get(head, ("",))[0] == "func":
            target = imports[head][1:]
        elif rest and imports.get(head, ("",))[0] == "mod" and "." not in rest:
            target = (imports[head][1], rest)
        if target and tuple(target) in DYNAMIC:
            out["writes"].append(f"{module}: {target[0]}.{target[1]}（引导选项函数，动态调用）")
        if target:
            deeper = _follow(index, target[0], target[1], seen, depth + 1)
            out["writes"].extend(deeper["writes"])
            out["commits"] = out["commits"] or deeper["commits"]
    return out


def baseline() -> set:
    if not BASELINE.exists():
        return set()
    return {line.split("\t", 1)[0].strip() for line in BASELINE.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    hits = scan(Index())
    known = baseline()
    if args.list:
        for endpoint, first in hits:
            print(f"{endpoint}\t{first}\t{'baseline' if endpoint in known else 'NEW'}")
        return 0
    new = [(endpoint, first) for endpoint, first in hits if endpoint not in known]
    stale = sorted(known - {endpoint for endpoint, _first in hits})
    for endpoint, first in new:
        print(f"FAIL GET 接口写了库却不提交：{endpoint}（{first}）——改成 POST，或在接口里设 frappe.local.flags.commit；误报登记基线")
    for endpoint in stale:
        print(f"FAIL 基线里这一行已不命中，从 {BASELINE.name} 删掉（基线只许减少）：{endpoint}")
    if new or stale:
        return 1
    print(f"ok GET 接口写库：命中 {len(hits)} 处均在基线（{len(known)} 行），新增 0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
