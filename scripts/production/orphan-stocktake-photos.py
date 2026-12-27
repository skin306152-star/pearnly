#!/usr/bin/env python3
"""以前删盘点任务时留下的照片（D-130 第 8 项的存量）：先数，再按清单删。默认只数。

2026-12-27 以前删盘点任务只删了记录，挂在记录上的 File 与字节留了下来（ERP、Cowork 都有）；今后的由产品自己删
（`pearnly_core/originals/attached.py`）。只认一种：挂在盘点记录名下、而那条记录已经不在的 File，且挂上超过 `SETTLED_DAYS` 天。

在产品的 web 容器里对单个站点跑（只进 web 容器，不 exec 进数据库；经主会话）：

    env/bin/python …/orphan-stocktake-photos.py --site <站点>                       # 只数：多少张、多大
    … --site <站点> --out /tmp/清单.tsv                                             # 只读，另写清单（只有 File 编号、大小、时间）
    … --site <站点> --from /tmp/清单.tsv --expect <张数>                            # 演练
    … --site <站点> --from /tmp/清单.tsv --expect <张数> --limit 200 --yes --audit /tmp/记录.jsonl    # 真删，不可恢复

真删逐张走框架的删除（`delete_doc`，与产品今后删照片同一条路：别的 File 还用着同一份字节的，字节留着；存在原件服务器的那份随后删），
一张一提交、一张两条记录；清单里有一张此刻已经有主就一张不删。中断后用同一份清单接着跑，已经没有的跳过。全在自己的服务器上，没有费用。
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

ENTRIES = {"erp": "ERP Stock Count Entry", "cowork": "Cowork Stocktake Entry"}
SETTLED_DAYS = 1


def _beside(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), Path(__file__).resolve().parent / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def orphans(frappe, entry) -> dict:
    """{File 编号: 行}：挂在 ``entry`` 这种记录名下、记录已经不在的。"""
    cutoff = frappe.utils.add_days(frappe.utils.now_datetime(), -SETTLED_DAYS)
    rows = frappe.db.sql(f"""SELECT f.name, f.file_size, f.creation, f.attached_to_name FROM `tabFile` f
        LEFT JOIN `tab{entry}` e ON e.name = f.attached_to_name
        WHERE f.attached_to_doctype = %s AND COALESCE(f.attached_to_name, '') <> '' AND e.name IS NULL AND f.creation < %s
        ORDER BY f.creation, f.name""", (entry, cutoff), as_dict=True)
    return {row.name: row for row in rows}


def show(rows, site) -> None:
    size = sum(int(row.file_size or 0) for row in rows.values()) / 1048576
    dates = sorted(str(row.creation)[:10] for row in rows.values())
    print(f"{site}\t{len(rows)} 张\t{size:.1f} MB\t{len({row.attached_to_name for row in rows.values()})} 条已删的记录"
          + (f"\t{dates[0]} 到 {dates[-1]}" if dates else ""))


def remover(frappe):
    def remove(name):
        try:
            frappe.delete_doc("File", name, ignore_permissions=True, force=True, delete_permanently=True, ignore_missing=False)
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            raise
    return remove


def run(frappe, args, purge) -> int:
    entry = ENTRIES.get(str(frappe.conf.get("pearnly_product") or ""))
    if not entry:
        print(f"{args.site}\t没有盘点")
        return 0
    found = orphans(frappe, entry)
    if not args.source:
        show(found, args.site)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.writelines(f"{row.name}\t{row.file_size or 0}\t{row.creation}\n" for row in found.values())
        return 0
    with open(args.source, encoding="utf-8") as handle:
        wanted = [line.split("\t")[0].strip() for line in handle if line.strip()]
    if len(wanted) != args.expect or len(set(wanted)) != len(wanted):
        print(f"清单里有 {len(wanted)} 张，与 --expect {args.expect} 不符（或有重复），一张没删", file=sys.stderr)
        return 2
    there = set(frappe.get_all("File", filters={"name": ["in", wanted]}, pluck="name", limit_page_length=0)) if wanted else set()
    changed = there - set(found)
    if changed:
        print(f"{len(changed)} 张此刻已经不是没主的，一张没删；重新出清单", file=sys.stderr)
        return 2
    left = [name for name in wanted if name in there]
    batch = left[:args.limit]
    print(f"清单 {len(wanted)} 张，已经没有的 {len(wanted) - len(left)} 张；这一趟 {len(batch)} 张，删完还剩 {len(left) - len(batch)} 张")
    if not args.yes:
        print("演练：一张没删。真删加 --yes --audit <记录文件>")
        return 0
    if not args.audit:
        print("真删要给 --audit，一张没删", file=sys.stderr)
        return 2
    return purge(batch, remover(frappe), frappe.DoesNotExistError, args.audit, lambda name: {
        "size": int(found[name].file_size or 0), "created": str(found[name].creation), "entry": found[name].attached_to_name})


def main(argv=None) -> int:
    files = _beside("assistant-files")
    parser = argparse.ArgumentParser(description="以前删盘点任务留下的照片（默认只数）")
    parser.add_argument("--site", required=True)
    parser.add_argument("--out")
    parser.add_argument("--from", dest="source")
    parser.add_argument("--expect", type=int)
    parser.add_argument("--limit", type=files.limited, default=files.LIMIT)
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--audit")
    args = parser.parse_args(argv)
    if args.source and args.expect is None:
        parser.error("--from 要带 --expect")
    # 进站点会换当前目录：先把相对路径定下来
    for name in ("out", "source", "audit"):
        if getattr(args, name):
            setattr(args, name, str(Path(getattr(args, name)).resolve()))
    frappe = _beside("bench_site").start(args.site)
    try:
        return run(frappe, args, files.purge)
    finally:
        frappe.db.rollback()
        frappe.destroy()


if __name__ == "__main__":
    sys.exit(main())
