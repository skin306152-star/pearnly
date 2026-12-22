#!/usr/bin/env python3
"""闸门：搜索框认哪些字段只在各产品的声明里写一次（搜索框字段统一 S5，12-22；评估见 `docs/work/2026-12-22-search-s4s5.md`）。

起因：同一类对象的搜索框各写各的字段，有的认税号、有的不认（12-10 盘点：物料 7 份、单据 8 份）。S1–S4 收进声明后，靠这里防止再分叉：

1. 声明的字段在 DocType 里真有（ERP `masters/search_rules.py`、Cowork `access/search_rules.py`；带点的按 Link 指向的表核）；
2. 自己写的搜索条件——Python 里 ``[列, "like", 变量]``、查询构造器的 ``列.like(变量)``、SQL 里 ``like %(…)s``、把打的字拿去 ``in …casefold()``，
   Desk JS 里 ``…toLowerCase().includes(…)``——必须登记在 `scripts/search-entries.toml` 并写明为什么不走声明；没登记就不过；
3. 登记了但代码里已经没有的，也不过（删掉那一行）。

新页面要搜索：主档用 ``link_search.or_filters`` / ``text_condition``，单据用 ``search_rules.document_filters``，Cowork 用
`access/search_rules.py`；新对象先在声明里加一份字段。登记表只给确实不是「搜这类对象」的写法用，不拿它绕过。

    python3 scripts/check-search-fields.py [--list]
"""
from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "pearnly_core"))  # 声明用到共用的比法（`pearnly_core.desk.text_search`，不依赖框架）
REGISTRY = ROOT / "scripts" / "search-entries.toml"
APPS = ("pearnly_erp_portal", "pearnly_cowork", "pearnly_dms", "pearnly_core", "pearnly_control")
SQL_LIKE = re.compile(r"\blike\s+%(?:\(\w+\))?s", re.I)
NEEDLES = {"needle", "text", "txt", "wanted", "word", "keyword", "typed", "search", "q", "query", "term", "digits"}
ARGS = {"txt", "search", "q", "needle", "keyword"}  # 收着打的字的参数名：内存里比的写法只看这类函数（解析表头、认命令词的不算）
HAYS = {"value", "hay", "haystack", "joined"}
JS_INCLUDES = re.compile(r"toLowerCase\(\)\s*\.includes\(")


def _folded(node) -> bool:
    return any(isinstance(part, ast.Attribute) and part.attr in ("casefold", "lower") for part in ast.walk(node))


def _typed(function) -> bool:
    """这个函数收着打的字：参数名在 :data:`ARGS` 里，或把它存进了 ``needle`` / ``search``（工具参数里取出来的）。"""
    args = {arg.arg for arg in (*function.args.args, *function.args.kwonlyargs)}
    stored = {part.id for part in ast.walk(function) if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store)}
    return bool(args & ARGS or stored & {"needle", "search"})


def _hit(node, folded) -> bool:
    """这一个节点是不是自己写的搜索条件。``folded``：所在函数收着打的字、又有 casefold / lower（内存里比的写法）。
    按前缀找内部键的（``f"{prefix}%"``）不是搜索框，不算。"""
    if isinstance(node, (ast.List, ast.Tuple)):
        for at, item in enumerate(node.elts[:-1]):
            if isinstance(item, ast.Constant) and str(item.value).lower() in ("like", "not like"):
                following = node.elts[at + 1]
                prefix = isinstance(following, ast.JoinedStr) and not (
                    isinstance(following.values[0], ast.Constant) and str(following.values[0].value).startswith("%"))
                return not isinstance(following, ast.Constant) and not prefix
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("like", "not_like") and node.args:
        return not isinstance(node.args[0], ast.Constant)  # 查询构造器的 ``列.like(变量)``
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return bool(SQL_LIKE.search(node.value))
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.In):
        left, right = node.left, node.comparators[0]
        name = next((part.id for part in ast.walk(left) if isinstance(part, ast.Name)), "")
        return folded and name in NEEDLES and (_folded(right) or isinstance(right, ast.Name) and right.id in HAYS)
    return False


def _docstrings(tree) -> set:
    found = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            found.add(id(body[0].value))
    return found


def scan_python(source) -> dict:
    """``{函数名（顶层的写空串）: 第一处的行号}``。"""
    tree, out = ast.parse(source), {}
    skipped = _docstrings(tree)

    def walk(node, function, folded):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = child.name if not function else function  # 里层函数算外层的
                walk(child, inner, folded or (_typed(child) and _folded(child)))
                continue
            if id(child) not in skipped and _hit(child, folded):
                out.setdefault(function, child.lineno)
            walk(child, function, folded)

    walk(tree, "", False)
    return out


def scan(root=ROOT) -> dict:
    """``{(相对路径, 函数名): 行号}``；JS 按文件算一处（函数名空串）。"""
    out = {}
    for app in APPS:
        base = root / "apps" / app / app
        for path in sorted(base.rglob("*.py")):
            parts = path.relative_to(base).parts
            if path.name.startswith("test_") or "patches" in parts or "tests" in parts:
                continue
            for function, line in scan_python(path.read_text(encoding="utf-8")).items():
                out[(str(path.relative_to(root)), function)] = line
        for path in sorted((base / "public" / "desk").rglob("*.js")):
            source = path.read_text(encoding="utf-8")
            found = JS_INCLUDES.search(source)
            if found:
                out[(str(path.relative_to(root)), "")] = source.count("\n", 0, found.start()) + 1
    return out


def registry_errors(found, groups) -> list:
    """``groups``：登记表的各组 ``{reason, places: ["路径::函数", …]}``。"""
    errors, listed = [], set()
    for group in groups:
        if not str(group.get("reason") or "").strip():
            errors.append(f"登记没写理由：{group.get('places')}")
        for place in group.get("places") or []:
            path, _, function = str(place).partition("::")
            if (path, function) in listed:
                errors.append(f"登记重复：{place}")
            listed.add((path, function))
    errors += [f"自己写了搜索条件、没走字段声明：{path}:{line} {function} —— 改用声明里的取法（见本脚本说明），"
               f"确实不是搜这类对象的写进 {REGISTRY.name} 并说明理由"
               for (path, function), line in sorted(found.items()) if (path, function) not in listed]
    errors += [f"登记的已经不在代码里，删掉这一处：{path}::{function}" for path, function in sorted(listed - set(found))]
    return errors


# ---------------- 声明的字段在 DocType 里真有 ----------------


def _load(path):
    spec = importlib.util.spec_from_file_location(path.parent.parent.name + "_search_rules", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _doctypes(app) -> dict:
    out = {}
    for path in (ROOT / "apps" / app / app).rglob("doctype/*/*.json"):
        meta = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(meta, dict) and meta.get("doctype") == "DocType":
            out[meta["name"]] = {field["fieldname"]: field for field in meta.get("fields") or []}
    return out


def field_errors(declared, doctypes) -> list:
    errors = []
    for doctype, columns in declared.items():
        fields = doctypes.get(doctype)
        if fields is None:
            errors.append(f"声明的单据类型不存在：{doctype}")
            continue
        for column in columns:
            head, _, tail = column.partition(".")
            if head == "name" and not tail:
                continue
            target = doctypes.get(fields.get(head, {}).get("options"), {}) if tail else {}
            if head not in fields or (tail and tail not in target):
                errors.append(f"{doctype} 没有声明的搜索字段 {column}")
    return errors


def declarations() -> list:
    erp = _load(ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/masters/search_rules.py")
    cowork = _load(ROOT / "apps/pearnly_cowork/pearnly_cowork/access/search_rules.py")
    return field_errors({**erp.COLUMNS, **erp.DOCUMENTS}, _doctypes("pearnly_erp_portal")) + field_errors(
        {"Cowork OCR History": (*cowork.DOCUMENT, *cowork.DOCUMENT_TAX), "Cowork Stocktake Task": cowork.STOCKTAKE_TASK,
         "Cowork Stocktake Item": cowork.STOCKTAKE_ITEM}, _doctypes("pearnly_cowork"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true", help="列出找到的每一处")
    args = parser.parse_args(argv)
    found = scan()
    if args.list:
        for (path, function), line in sorted(found.items()):
            print(f"{path}:{line} {function}")
        return 0
    groups = tomllib.loads(REGISTRY.read_text(encoding="utf-8")).get("group") or [] if REGISTRY.is_file() else []
    errors = registry_errors(found, groups) + declarations()
    for error in errors:
        print("FAIL:", error)
    if not errors:
        print(f"Search fields: PASS（登记 {len(found)} 处，都写了理由）")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
