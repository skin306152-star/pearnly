#!/usr/bin/env python3
"""业务上的「今天 / 现在」只许从 `pearnly_core.site_time`（或 `frappe.utils` 的 nowdate / now_datetime）取，不许直接取容器时钟。

容器时钟是 UTC，站点是曼谷：00:00–07:00 之间 ``date.today()`` 还是昨天（12-24 查出 MR.ERP 结存截止日、DMS 排行期间与交车日期都会取错）。

拦的写法（`apps/` 下除测试外的 Python）：
- ``date.today()`` / ``datetime.today()`` / 不带时区的 ``datetime.now()`` / ``datetime.utcnow()``；
- 不带时区的 ``fromtimestamp``、``time.localtime`` / ``time.ctime`` / 不给时刻的 ``time.strftime``；
- 自己写时区的 ``datetime.now(ZoneInfo(...))``（写死曼谷也算：同一件事只许一处定义）；
- 从 UTC 时刻直接截日期或加 7 小时：``datetime.now(timezone.utc).date()``、``datetime.now(timezone.utc) + timedelta(hours=…)``；
- 包了一层再截日期：``_now().date()``、``now_utc().date()``、``now.date()``（各模块的 ``_now`` / ``now`` 是存库用的 UTC 时刻）。
存库的 UTC 时刻 ``datetime.now(timezone.utc)`` 与耗时计算（``time.time`` / ``monotonic``）不拦。

确有理由的登记在 `ALLOWED`（文件、那一行的特征文字、理由）；登记了却找不到的也算失败。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = "apps/pearnly_core/pearnly_core/site_time/__init__.py"
_BILLING = "计费的月份与当天固定按曼谷（计费约定，docs/p4/24-billing-base.md），不随租户站点时区"
ALLOWED = {
    ("apps/pearnly_control/pearnly_control/billing.py", 'strftime("%Y-%m")'): _BILLING,
    ("apps/pearnly_control/pearnly_control/billing.py", 'strftime("%Y-%m-%d")'): _BILLING,
    ("apps/pearnly_core/pearnly_core/billing_www.py", "timedelta(hours=7)).date()"): _BILLING,
}


def _names(tree):
    """本文件里 datetime / time 各东西叫什么：别名 → ``datetime`` / ``datetime.date`` / ``time.strftime`` 这样的全名。"""
    known = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            known.update({a.asname or a.name: a.name for a in node.names if a.name in ("datetime", "time")})
        elif isinstance(node, ast.ImportFrom) and node.module in ("datetime", "time"):
            known.update({a.asname or a.name: f"{node.module}.{a.name}" for a in node.names})
    return known


def _full(node, known):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name) or node.id not in known:
        return ""
    return ".".join([known[node.id], *reversed(parts)])


def _is_utc(node, known):
    return _full(node, known) in ("datetime.timezone.utc", "datetime.UTC")


def _utc_now(node, known):
    return (isinstance(node, ast.Call) and _full(node.func, known) == "datetime.datetime.now"
            and len(node.args) == 1 and _is_utc(node.args[0], known))


_STAMPS = ("_now", "now", "_utc_now", "utcnow", "now_utc")


def _stamp(node):
    """``now`` 或 ``_now()`` / ``ledger.now_utc()``：各模块自己的 UTC 时刻（`site_time.now()` 除外）。"""
    if isinstance(node, ast.Name):
        return node.id == "now"
    if not isinstance(node, ast.Call):
        return False
    if isinstance(node.func, ast.Attribute):
        return node.func.attr in _STAMPS and getattr(node.func.value, "id", "") != "site_time"
    return isinstance(node.func, ast.Name) and node.func.id in _STAMPS


def findings(source: str):
    """→ ``[(行号, 写法)]``。"""
    tree = ast.parse(source)
    known, found = _names(tree), []
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            name = _full(node, known)
            if name in ("datetime.date.today", "datetime.datetime.today", "datetime.datetime.utcnow"):
                found.append((node.lineno, name))
            elif name == "datetime.datetime.now" and id(node) not in called:
                found.append((node.lineno, name))  # 当函数传出去，调用时不带时区
        if isinstance(node, ast.Call):
            name = _full(node.func, known)
            given = [*node.args, *(k.value for k in node.keywords)]
            if name == "datetime.datetime.now" and not (given and _is_utc(given[0], known)):
                found.append((node.lineno, name))
            elif name == "datetime.datetime.fromtimestamp" and len(given) < 2 or name == "datetime.date.fromtimestamp":
                found.append((node.lineno, name))
            elif name in ("time.localtime", "time.ctime") or name == "time.strftime" and len(given) < 2:
                found.append((node.lineno, name))
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "date" and _utc_now(node.func.value, known):
                found.append((node.lineno, "datetime.now(utc).date"))
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "date" and _stamp(node.func.value):
                found.append((node.lineno, "UTC 时刻的 .date()"))
        elif isinstance(node, ast.BinOp) and _utc_now(node.left, known) and isinstance(node.right, ast.Call) \
                and _full(node.right.func, known) == "datetime.timedelta" \
                and [k.arg for k in node.right.keywords] == ["hours"] \
                and isinstance(node.right.keywords[0].value, ast.Constant):
            found.append((node.lineno, "datetime.now(utc) + timedelta(hours)"))
    return sorted(set(found))


def scan(root=ROOT, allowed=None):
    allowed = ALLOWED if allowed is None else allowed
    errors, used = [], set()
    for path in sorted((root / "apps").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel == HOME:
            continue
        if path.name.startswith("test_") or "/tests/" in rel or "node_modules" in rel:
            continue
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for number, name in findings(source):
            hit = next((key for key in allowed if key[0] == rel and key[1] in lines[number - 1]), None)
            if hit:
                used.add(hit)
                continue
            errors.append(f"{rel}:{number}: {name} 不许直接用：业务上的今天 / 现在从 pearnly_core.site_time 取（容器时钟是 UTC）")
    errors += [f"{key[0]}: 登记的「{key[1]}」已经没有了，删掉登记" for key in allowed if key not in used]
    return errors


def main():
    errors = scan()
    for line in errors:
        print("FAIL", line)
    print(f"container-clock: {len(errors)} 处，登记 {len(ALLOWED)} 处")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
