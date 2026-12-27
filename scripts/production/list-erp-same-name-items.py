"""只读清单：ERP 站点里同一家公司「随单新建」出来的同名物料（D-153，12-28）。

背景：一张采购和一张销售同一瞬间各交一张同一个新品名，原来可能各建一件；已经多出来的不自动合并，用这个脚本列出来给人看。
列的是：名称相同（不分大小写、空格；差一个点、横线算两件）、同一家公司的单建出来的两件及以上；条码都有且不同的不算。每件带单号、建档
时刻、账本编码、被几行单据用着、各仓结存合计。``gap_seconds`` 是组里相邻两件最近的间隔：几秒以内的多半是同时提交，隔得久的可能是人选
了「新建」。只判线索，不是结论。

在 ERP 的 web 容器里对单个站点跑（只进 web 容器，不 exec 进数据库；事务设成只读，不写库）：

    env/bin/python /opt/pearnly/deploy-src/scripts/production/list-erp-same-name-items.py --site testerp.pearnly.com [--within 600]

输出一行 JSON：``{site, groups, items: [[{name, code, ...}]]}``；``--within`` 只列相邻间隔不超过这么多秒的组。"""
from __future__ import annotations

import argparse
import json

ORIGINS = {"purchase": "Purchase Document", "sales": "ERP Sales Document"}


def plain(text) -> str:
    return " ".join(str(text or "").replace("\xa0", " ").split()).casefold()


def groups(rows, within=0) -> list:
    """``rows`` = ``[{name, title, company, barcode, created}]`` → ``[(间隔秒, [行…])]``，间隔短的在前。纯函数。"""
    by = {}
    for row in rows:
        by.setdefault((row["company"], plain(row["title"])), []).append(row)
    out = []
    for (_company, title), same in by.items():
        codes = [str(row.get("barcode") or "").strip() for row in same]
        if not title or len(same) < 2 or (all(codes) and len(set(codes)) == len(codes)):
            continue
        same.sort(key=lambda row: row["created"])
        gap = min((later["created"] - earlier["created"]).total_seconds() for earlier, later in zip(same, same[1:]))
        if not within or gap <= within:
            out.append((round(gap, 1), same))
    return sorted(out, key=lambda pair: pair[0])


def collect(frappe) -> list:
    found = frappe.get_all("ERP Product", filters={"origin": ["in", list(ORIGINS)], "is_active": 1}, limit_page_length=0,
                           fields=["name", "product_name", "code", "barcode", "creation", "express_company", "express_code", "origin", "origin_name"])
    company = {}
    for origin, doctype in ORIGINS.items():
        names = sorted({row.origin_name for row in found if row.origin == origin and row.origin_name})
        for start in range(0, len(names), 500):
            company.update({(origin, row.name): row.company for row in frappe.get_all(
                doctype, filters={"name": ["in", names[start:start + 500]]}, fields=["name", "company"], limit_page_length=500)})
    return [{"name": row.name, "title": row.product_name, "code": row.code, "barcode": row.barcode, "created": row.creation,
             "company": row.express_company or company.get((row.origin, row.origin_name)) or "", "ledger_code": row.express_code or "",
             "made_by": row.origin_name or ""} for row in found]


def used(frappe, names) -> tuple:
    """``({物料: 被几行单据用着}, {物料: 各仓结存合计})``。"""
    lines, stock = {}, {}
    if names:
        for table in ("Purchase Line", "ERP Sales Document Line", "ERP Sale Line", "ERP Stock Entry Line"):
            for name, count in frappe.db.sql(f"select product, count(*) from `tab{table}` where product in %s group by product", (tuple(names),)):
                lines[name] = lines.get(name, 0) + int(count)
        from pearnly_erp_portal.inventory import stock as stock_rules

        stock = {name: str(qty) for name, qty in frappe.db.sql(
            f"select product, sum(qty_base) from `tab{stock_rules.MOVEMENT}` where product in %s group by product", (tuple(names),))}
    return lines, stock


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--site", required=True)
    parser.add_argument("--within", type=int, default=0)
    parser.add_argument("--sites-path", default="/home/frappe/frappe-bench/sites")
    args = parser.parse_args(argv)
    import bench_site

    frappe = bench_site.start(args.site, args.sites_path)
    try:
        frappe.db.sql("set session max_statement_time = 20")
        frappe.db.sql("set session transaction read only")
        frappe.db.rollback()  # 从下一个事务起只读
        found = groups(collect(frappe), args.within)
        lines, stock = used(frappe, [row["name"] for _gap, same in found for row in same])
        print(json.dumps({"site": args.site, "groups": len(found), "items": [
            {"gap_seconds": gap, "rows": [{**row, "lines": lines.get(row["name"], 0), "stock": stock.get(row["name"], "0")} for row in same]}
            for gap, same in found]}, ensure_ascii=False, default=str))
    finally:
        frappe.db.rollback()  # 只读：不留任何写
        frappe.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
