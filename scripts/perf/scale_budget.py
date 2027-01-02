"""十类预算测试（骨架）：每类一条，写在 `scripts/scale/classes.toml` 的 `[class.budget]`。在实验栈网页容器里跑。

    ../env/bin/python /workspace/scripts/perf/scale_budget.py <站点> --user <账号> [--company CO-…] [--class 4]

- 写了 `method` 的直接调着量（同 `measure.py`：预热一遍、取其余最慢的，每次回滚）；先数 `counted` 那张表，不到 `size` 行就是「没跑到」。
- 没写 `method` 的报「没跑到：还没有跑法」。没跑到不算通过：退出码 2。
- `state = "draft"` 的预算只报数、不判红（数还没真跑过）；`"set"` 的超了退出码 1。
"""
from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path

CLASSES = Path(__file__).resolve().parents[1] / "scale" / "classes.toml"
PASS, FAIL, DRAFT, NOT_RUN = "通过", "不通过", "草案（只报数）", "没跑到"


def budgets(path: Path = CLASSES) -> list[dict]:
    return [{**klass["budget"], "class": klass["id"], "name": klass["name"]} for klass in
            tomllib.loads(path.read_text(encoding="utf-8"))["class"]]


def judge(budget: dict, seconds: float | None, size: int | None = None) -> tuple[str, str]:
    """（结果，说明）。没有秒数、或数据没到档位，都不算跑过。"""
    if seconds is None:
        return NOT_RUN, "还没有跑法" if not budget.get("method") else "没量到"
    if size is not None and size < budget["size"]:
        return NOT_RUN, f"数据只有 {size} 行，要 {budget['size']} 行"
    text = f"{seconds:.2f} 秒，预算 {budget['seconds']} 秒"
    if budget["state"] != "set":
        return DRAFT, text
    return (PASS if seconds <= budget["seconds"] else FAIL), text


def exit_code(results: list[str]) -> int:
    return 1 if FAIL in results else 2 if NOT_RUN in results else 0


def run(budget: dict, measure, count) -> tuple[str, str]:
    if not budget.get("method"):
        return judge(budget, None)
    size = count(budget["counted"]) if budget.get("counted") else None
    if size is not None and size < budget["size"]:
        return judge(budget, 0.0, size)
    return judge(budget, measure(budget["method"], budget.get("kwargs") or {})["ms"] / 1000, size)


def main(argv=None) -> int:
    import frappe
    from measure import measure

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("site")
    parser.add_argument("--user", default="Administrator")
    parser.add_argument("--company")
    parser.add_argument("--class", dest="only", type=int)
    args = parser.parse_args(argv)
    frappe.init(site=args.site, sites_path="/home/frappe/frappe-bench/sites")
    frappe.connect()
    results, previous = [], None
    try:
        if args.company:
            previous = frappe.defaults.get_user_default("company", args.user) or ""
            frappe.defaults.set_user_default("company", args.company, args.user)
            frappe.db.commit()
        frappe.set_user(args.user)
        for budget in budgets():
            if args.only and budget["class"] != args.only:
                continue
            result, note = run(budget, measure, frappe.db.count)
            results.append(result)
            print("BUDGET " + json.dumps({"class": budget["class"], "case": budget["case"], "result": result, "note": note},
                                         ensure_ascii=False))
    finally:
        if previous is not None:
            frappe.set_user("Administrator")
            frappe.defaults.set_user_default("company", previous or None, args.user)
            frappe.db.commit()
        frappe.destroy()
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
