#!/usr/bin/env python3
"""库存卡、物料图片超出张数的有几件，要清就清（规则见 `pearnly_erp_portal/products/photo_retention.py`）。默认只数。

发版前后各跑一次；每天的清理跑过之后应为 0，连续两天不为 0 就是没清成（看 Error Log）。在 ERP 的 web 容器里对单个站点跑（经主会话）：

    env/bin/python …/count-photo-over-limit.py --site <站点>            # 只数：超出的物料几件、共多几张
    … --site <站点> --list                                             # 只读，另列每件多几张
    … --site <站点> --expect <件数> --apply                             # 真清，不可恢复；件数与此刻对不上就一件不动

真清走产品平时的同一个 `trim`，一件一提交，可以重跑。
"""
from __future__ import annotations

import argparse
import sys


def show(site, found) -> None:
    print(f"{site}\t库存卡超出 {sum(1 for row in found.values() if row['cards'])} 件 {sum(row['cards'] for row in found.values())} 张"
          f"\t物料图片超出 {sum(1 for row in found.values() if row['images'])} 件 {sum(row['images'] for row in found.values())} 张")


def apply(frappe, retention, found) -> int:
    failed = 0
    for product in sorted(found):
        try:
            retention.trim(product)  # loop-query: 一件一个事务
            frappe.db.commit()
        except Exception as error:  # noqa: BLE001 — 说清是哪件，接着清下一件
            frappe.db.rollback()
            failed += 1
            print(f"没清成 {product}: {type(error).__name__} {error}")
    return failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", required=True)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--expect", type=int)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    from bench_site import start

    frappe = start(args.site)
    try:
        from pearnly_erp_portal.products import photo_retention as retention

        found = retention.over_limit()
        show(args.site, found)
        if args.list:
            for product, row in sorted(found.items()):
                print(f"{product}\t库存卡 {row['cards']}\t物料图片 {row['images']}")
        if not args.apply:
            return 0
        if args.expect != len(found):
            print(f"此刻 {len(found)} 件，与 --expect {args.expect} 对不上：一件没动")
            return 2
        failed = apply(frappe, retention, found)
        show(args.site, retention.over_limit())
        return 1 if failed else 0
    finally:
        frappe.db.rollback()
        frappe.destroy()


if __name__ == "__main__":
    sys.exit(main())
