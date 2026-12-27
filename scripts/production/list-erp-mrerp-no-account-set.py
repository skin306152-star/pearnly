"""只读清单：ERP 站点里停在「没有账套」的 MR.ERP 单（D-174，12-28）：部署前看有多少张存量。

背景：这些单在列表里显示「录入中」，其实没人再看。修复上线以后，新停下的单等账套补上会自己写进 MR.ERP；上线前就停着的不会自动写
（可能早有人手工录过，写了就是第二张，而且撤不回），要人在单据页点【重试】。用这个脚本把存量列给人看，由人决定哪些要补写。

在 ERP 的 web 容器里对单个站点跑（只进 web 容器，不 exec 进数据库；事务设成只读，不写库）：

    env/bin/python /opt/pearnly/deploy-src/scripts/production/list-erp-mrerp-no-account-set.py --site testerp.pearnly.com

输出一行 JSON：``{site, total, companies: [{company, doctype, count, first, last, has_account_set, numbers}]}``。日期是单据日期；
``has_account_set`` 是其中此刻已经有账套的张数（点【重试】就会写）；``numbers`` 是单号。不列对方、金额、明细。"""
from __future__ import annotations

import argparse
import json


def summarize(rows) -> list:
    """``rows`` = ``[{company, doctype, name, date, ready}]`` → 按公司、单据类型归拢，张数多的在前。纯函数。"""
    by = {}
    for row in rows:
        by.setdefault((str(row["company"] or ""), row["doctype"]), []).append(row)
    out = []
    for (company, doctype), same in by.items():
        dates = sorted(str(row["date"])[:10] for row in same if row.get("date"))
        out.append({"company": company, "doctype": doctype, "count": len(same), "first": dates[0] if dates else "", "last": dates[-1] if dates else "",
                    "has_account_set": sum(1 for row in same if row.get("ready")), "numbers": sorted(row["name"] for row in same)})
    return sorted(out, key=lambda item: (-item["count"], item["company"], item["doctype"]))


def collect(frappe) -> list:
    from pearnly_erp_portal.express import contracts as express_contracts
    from pearnly_erp_portal.mrerp import catalog, contracts, push

    seen, rows = {}, []
    for doctype in push.DIRECTIONS:
        filters = {"ledger_target": contracts.LEDGER_MRERP, "ledger_state": express_contracts.HELD, "ledger_reason": express_contracts.NO_BOOK,
                   "status": "submitted"}
        if frappe.db.has_column(doctype, "ledger_awaits_set"):
            filters["ledger_awaits_set"] = 0  # 上线以后再跑：只列存量
        for found in frappe.get_all(doctype, filters=filters, fields=["name"], limit_page_length=0):
            row = push._row(doctype, found.name, ["company", "doc_date"])
            key = (row.company, str(row.doc_date or "")[:10])
            if key not in seen:
                seen[key] = bool(row.company and push.handles(row.company) and catalog.pick(row.company, key[1])["reason"] != express_contracts.NO_BOOK)
            rows.append({"company": row.company, "doctype": doctype, "name": found.name, "date": key[1], "ready": seen[key]})
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--site", required=True)
    parser.add_argument("--sites-path", default="/home/frappe/frappe-bench/sites")
    args = parser.parse_args(argv)
    import bench_site

    frappe = bench_site.start(args.site, args.sites_path)
    try:
        frappe.db.sql("set session max_statement_time = 20")
        frappe.db.sql("set session transaction read only")
        frappe.db.rollback()  # 从下一个事务起只读
        rows = collect(frappe)
        print(json.dumps({"site": args.site, "total": len(rows), "companies": summarize(rows)}, ensure_ascii=False, default=str))
    finally:
        frappe.db.rollback()  # 只读：不留任何写
        frappe.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
