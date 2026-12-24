#!/usr/bin/env python3
"""MR.ERP 里同一家有几个档的（D-104，只读、离线）：输入从 MR.ERP 导出的客户表 / 供应商表（xlsx），按「税号 + 分店」分组，
列出不止一个编码的组。不连站点、不改任何档；输出只有条数与编码，不打印名称、地址。

导入前先认已有档之前，老账套里编码不是税号的那一家，导入会另建一个编码 = 税号的档；那一个多半是我们建的，标 ``*``。
这些重复档不自动合并：留着的话这个税号以后每张票都会问选哪个档，要在 MR.ERP 里删掉多的那个（已知限制）。

    python3 scripts/mrerp-duplicate-parties.py --customers 客户.xlsx --suppliers 供应商.xlsx
    python3 scripts/mrerp-duplicate-parties.py --suppliers 供应商.xlsx --json

退出码：0 没有重复，1 有重复，2 文件读不了。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import types
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
try:
    import requests  # noqa: F401
except ModuleNotFoundError:  # 只解析文件，用不到网络；会话模块载入时要这个名字
    sys.modules["requests"] = types.ModuleType("requests")

from pearnly_core.mrerp import master_export  # noqa: E402


def groups(rows: list) -> list:
    """``[{code, tax_id, branch}]`` → 不止一个编码的组 ``[{"codes": [...], "ours": [...]}]``（按组里第一个编码排）。没有 13 位税号的不分组。"""
    found = defaultdict(list)
    for row in rows:
        tax = re.sub(r"\D", "", str(row.get("tax_id") or ""))
        if len(tax) != 13:
            continue
        branch = re.sub(r"\D", "", str(row.get("branch") or "")).zfill(5)[-5:]
        found[(tax, branch)].append(str(row["code"]).strip())
    out = []
    for (tax, _branch), codes in found.items():
        codes = sorted(set(codes))
        if len(codes) > 1:
            out.append({"codes": codes, "ours": [code for code in codes if code == tax]})
    return sorted(out, key=lambda group: group["codes"][0])


def read(path: Path, *, customer: bool) -> list:
    return master_export.parties(master_export.xlsx_rows(path.read_bytes()), customer=customer)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="MR.ERP 导出表里同税号同分店有几个编码的（只读、离线）")
    parser.add_argument("--customers", type=Path, help="导出的客户表（exparmas，xlsx）")
    parser.add_argument("--suppliers", type=Path, help="导出的供应商表（expapmas，xlsx）")
    parser.add_argument("--json", action="store_true", help="按 JSON 输出")
    args = parser.parse_args(argv)
    if not (args.customers or args.suppliers):
        parser.error("至少给一张导出表")
    report = {}
    for side, path in (("customers", args.customers), ("suppliers", args.suppliers)):
        if path is None:
            continue
        try:
            rows = read(path, customer=side == "customers")
        except (OSError, master_export.ExportError) as exc:
            print(f"{side}: 读不了 {path.name}（{type(exc).__name__}）", file=sys.stderr)
            return 2
        found = groups(rows)
        report[side] = {"records": len(rows), "groups": len(found), "extra": sum(len(group["codes"]) - 1 for group in found), "found": found}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        for side, item in report.items():
            print(f"{side}: 共 {item['records']} 个档，同税号同分店有几个编码的 {item['groups']} 组，多出 {item['extra']} 个")
            for group in item["found"]:
                print("  " + "  ".join(code + ("*" if code in group["ours"] else "") for code in group["codes"]))
        print("* = 编码就是税号（多半是导入时自建的）")
    return 1 if any(item["groups"] for item in report.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
