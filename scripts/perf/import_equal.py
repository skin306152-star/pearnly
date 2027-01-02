"""导入改法前后逐字段对照（只在回归实验栈）：同一份故意写乱的表，两版各进一次，落库与报错写成 JSON 供比对，做完删掉自己造的。

    PYTHONPATH=<改前那版的 apps/…> ../env/bin/python import_equal.py erp.regression.localhost --out /tmp/old.json
    ../env/bin/python import_equal.py erp.regression.localhost --out /tmp/new.json --against /tmp/old.json

表里有：全新的、码被占的（在用 / 停用 / 别家公司）、表内重复（大小写、声调、UPC 与 EAN 两种写法）、系统编码手填、网址、负数、字太长、没品名、
没见过的分类、二维码内容。文档名、系统发的编码、时间与操作人按出现先后换成序号再比。
"""
import argparse
import json
import os
import re

if os.environ.get("PEARNLY_REGRESSION_LAB") != "1":
    raise SystemExit("Requires the task-owned regression laboratory")

import frappe  # noqa: E402

from scale_imports import erp_company, sheet, stored  # noqa: E402

TAG = "EQ7"
SKIP = {"name", "creation", "modified", "owner", "modified_by", "count", "item", "product", "request_id", "counted_at", "last_counted_at",
        "last_counted_by", "counted_by", "origin_name", "parent", "posting_time", "last_movement_at", "serial"}


def rows():
    out = [[f"{TAG} ใหม่ {i}", None, f"{TAG}-{i}", f"{TAG}B{i}", "ชิ้น", f"{TAG} หมวด {i % 4}", 10 + i] for i in range(230)]
    odd = [
        [f"{TAG} taken", None, None, f"{TAG}HELD", "ชิ้น", f"{TAG} หมวด 1", 1], [f"{TAG} taken off", None, None, f"{TAG}OFF", "ชิ้น", None, 1],
        [f"{TAG} other co", None, None, f"{TAG}OTHER", "ชิ้น", None, 1],
        [f"{TAG} case a", None, None, f"{TAG}cAsE", "ชิ้น", None, 1], [f"{TAG} case b", None, f"{TAG}CASE", None, "ชิ้น", None, 1],
        [f"{TAG} tone a", None, None, f"{TAG} กข1", "ชิ้น", None, 1], [f"{TAG} tone b", None, None, f"{TAG} ก็ข1", "ชิ้น", None, 1],
        [f"{TAG} upc", None, None, "036000291452", "ชิ้น", None, 1], [f"{TAG} ean", None, None, "0036000291452", "ชิ้น", None, 1],
        [f"{TAG} typed", f"{TAG}CODE", None, None, "ชิ้น", None, 1], [f"{TAG} web", None, None, "https://example.test/x", "ชิ้น", None, 1],
        [f"{TAG} minus", None, None, None, "ชิ้น", None, -5], [f"{TAG} " + "ย" * 320, None, None, f"{TAG}LONG", "ชิ้น", None, 1],
        [f"{TAG} after long", None, None, f"{TAG}LONG", "ชิ้น", None, 1], [f"{TAG} internal", None, "I" * 30, None, "ชิ้น", None, 1],
        [None, None, None, f"{TAG}NONAME", "ชิ้น", None, 1], [f"{TAG} qr", None, None, f"{TAG} 二维码 内容", "ชิ้น", f"{TAG} หมวดใหม่", 1],
        [f"{TAG} no code", None, None, None, None, None, None], [f"{TAG} again", None, f"{TAG}-5", None, "ชิ้น", None, 1],
    ]
    for at, row in enumerate(odd):
        out.insert(3 + at * 11, row)
    return out


def fatal(row) -> bool:
    """盘点表里这几种行会让整张表不进（两版都是，不在这次改的范围）：别家公司占着的码、名称太长、内部编码太长、只差声调的码。"""
    return f"{TAG}OTHER" in (row[3] or "") or len(row[0] or "") > 300 or len(row[2] or "") > 20 or "tone b" in (row[0] or "")


def held():
    """三件占着码的物料：在用、停用、别家公司从账套来的。"""
    from pearnly_erp_portal.products import service

    other = frappe.get_all("ERP Company", filters={"company_name": ["like", "%อื่น%"]}, pluck="name")[0]
    for code in ("HELD", "OFF", "OTHER"):
        service.create_product(product_name=f"{TAG} base {code}", barcode=f"{TAG}{code}", unit="ชิ้น")
    frappe.db.set_value("ERP Product", {"barcode": f"{TAG}OFF"}, "is_active", 0)
    frappe.db.set_value("ERP Product", {"barcode": f"{TAG}OTHER"}, "express_company", other)
    frappe.db.commit()


def clean():
    for count in frappe.get_all("ERP Stock Count", filters={"title": ["like", f"{TAG}%"]}, pluck="name"):
        for doctype in ("ERP Stock Count Entry", "ERP Stock Count Item"):
            frappe.db.delete(doctype, {"count": count})
        frappe.db.delete("ERP Stock Count", {"name": count})
    for doctype in ("ERP Stock Opening", "ERP Stock Movement", "ERP Stock Balance", "ERP Serial Movement", "ERP Serial No"):
        frappe.db.delete(doctype, {"product": ["like", f"PRD-{TAG}%"]})
    frappe.db.delete("ERP Product", {"name": ["like", f"PRD-{TAG}%"]})
    frappe.db.delete("ERP Product", {"product_name": ["like", f"{TAG}%"]})
    frappe.db.delete("ERP Product Category", {"category_name": ["like", f"{TAG}%"]})
    frappe.db.commit()


def staff():
    """没有成本权限的物料岗导入带参考成本的表：成本按字段权限丢掉；最后一段只剩一行、带分类的也不多出分类。"""
    from pearnly_erp_portal.products import service

    table = [[f"{TAG} staff {i:03d}", f"{TAG}S{i}", "ชิ้น", f"{TAG} หมวดพนักงาน", 77] for i in range(202)]
    frappe.set_user("products@erp.regression")
    try:
        done = service.import_products(sheet(["product_name", "internal_code", "unit", "category", "default_cost"], table))
    finally:
        frappe.set_user("admin@erp.regression")
    found = frappe.get_all("ERP Product", filters={"product_name": ["like", f"{TAG} staff%"]}, fields=["default_cost", "cost_set", "owner", "category"],
                           limit_page_length=0)
    return {"said": [done["created"], done["failed"], sorted(row["error"] for row in done["errors"])], "costs": sorted({(float(r.default_cost), r.cost_set, r.owner) for r in found}),
            "sorts": sorted({frappe.db.get_value("ERP Product Category", r.category, "category_name") for r in found}),
            "every sort": frappe.db.count("ERP Product Category", {"category_name": ["like", "PC-%"]})}


def opening(places):
    """期初：好行、坏行混着预览一次；去掉坏行提交；再原样交一次（应全跳过）。"""
    from pearnly_erp_portal.inventory import opening_batch
    from scale_imports import bare_products

    made = bare_products(60, TAG)
    frappe.db.sql("update `tabERP Product` set product_name = concat(%s, ' ', code) where name in %s", (TAG, [name for name, _code in made]))
    day, place = frappe.utils.nowdate(), {"warehouse": places[1].name, "as_of_date": frappe.utils.nowdate()}
    good = [{"product_code": code, "unit": "ชิ้น", "qty": str(1 + i % 7), "unit_cost": f"{i}.25", **({"warehouse": places[0].warehouse_name} if i % 9 == 0 else {})}
            for i, (_name, code) in enumerate(made[:50])]
    seen = opening_batch.preview(**place, rows=good)
    first = opening_batch.submit(**place, rows=good, review_token=seen["review_token"])
    frappe.db.commit()
    bad = [*good[:3], {**good[4], "qty": "99"}, {"product_code": made[51][1], "qty": "-1", "unit_cost": "1"}, {"product_code": "nobody", "qty": "1", "unit_cost": "1"},
           {"product_code": made[52][1], "qty": "1", "unit_cost": "1"}, {"product_code": made[52][1], "qty": "2", "unit_cost": "1"},
           {"product_code": made[53][1], "qty": "1", "unit_cost": "1", "warehouse": "nowhere"}, {"product_code": made[54][1], "qty": "1", "unit_cost": "1.234"},
           {"product_code": made[55][1], "unit": "box", "qty": "1", "unit_cost": "1"}, {"product_code": made[56][1], "qty": "1", "unit_cost": "1"}]
    mixed = opening_batch.preview(**place, rows=bad)
    again = opening_batch.preview(**place, rows=good)
    second = opening_batch.submit(**place, rows=good, review_token=again["review_token"])
    frappe.db.commit()
    names = [name for name, _code in made]
    return {"mixed": [[row["code"], row["status"], row["error"]] for row in mixed["rows"]], "valid": [seen["valid"], mixed["valid"]], "total": seen["total_value"],
            "first": [first["created"], first["skipped"]], "second": [second["created"], second["skipped"]], "day": day,
            **{doctype: plain(doctype, {"product": ["in", names]}, "product asc, warehouse asc")
               for doctype in ("ERP Stock Opening", "ERP Stock Movement", "ERP Stock Balance")}}


def units(places):
    """按台期初登记：撞商品码、表内重复、已登记过的各报什么；好的一份登记后的台与动作。"""
    from pearnly_erp_portal.inventory import contracts, serials
    from scale_imports import bare_products
    from seed_big_company import insert

    out = []
    name = bare_products(61, f"{TAG}U")[60][0]
    now, user = frappe.utils.now(), frappe.session.user
    insert("tabERP Stock Balance", ["name", "creation", "modified", "owner", "modified_by", "docstatus", "product", "warehouse", "qty_on_hand",
                                    "cost_known", "unit_cost", "value", "last_movement_at"],
           [[contracts.position_name("BAL", name, place.name), now, now, user, user, 0, name, place.name, 20, 1, 5, 100, now] for place in places[:2]])
    sheet_of = lambda: [{"serial_no": f"{TAG}v{i:03d}", "secondary_no": f"{TAG}E{i}" if i % 3 else "", "color": "แดง",  # noqa: E731
                         "warehouse": places[i % 2].warehouse_name} for i in range(40)]
    for change in ({"serial_no": f"{TAG}U-00001"}, {"serial_no": f"{TAG}V007"}, {"secondary_no": f"{TAG}e5"}, {"warehouse": "nowhere"}, {"serial_no": ""}, {}):
        rows = sheet_of()
        rows[9].update(change)
        try:
            out.append(serials.turn_on(name, rows, "vehicle")["registered"])
            frappe.db.commit()
        except frappe.ValidationError as error:
            out.append(str(error))
            frappe.db.rollback()
    found = plain("ERP Serial No", {"product": name}, "serial_no asc")
    moves = frappe.db.sql("""select s.serial_no, m.action, m.ref_type, m.posting_date, m.reversed, m.prev_status from `tabERP Serial Movement` m
        join `tabERP Serial No` s on s.name = m.serial where m.product = %s order by s.serial_no""", name)
    return {"said": out, "units": found, "moves": [[str(x) for x in row] for row in moves],
            "product": frappe.db.get_value("ERP Product", name, ["track_serial", "serial_kind"])}


def plain(doctype, filters, order):
    found = []
    for row in frappe.get_all(doctype, filters=filters, fields=["*"], order_by=order, limit_page_length=0):
        found.append({key: str(value) for key, value in row.items() if key not in SKIP and value not in (None, "")})
    return found


def steady(data):
    """系统发的编码、分类单号按第一次出现的先后换成序号。"""
    seen = {}
    for row in [*data["products"], *data["count products"]]:  # 搜索列里拼着文档名与系统编码（去了连字符）
        row["search_key"] = re.sub(r"^PRD\d+|^P\d{6,}$", "#", row.get("search_key", ""), flags=re.M)
    return re.sub(r"P-\d{6,}|PRD-\d+|PC-\d+|STC-\d+", lambda hit: seen.setdefault(hit[0], f"#{len(seen)}"), json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("site")
    parser.add_argument("--out", required=True)
    parser.add_argument("--against")
    args = parser.parse_args()
    frappe.init(site=args.site, sites_path="/home/frappe/frappe-bench/sites")
    frappe.connect()
    frappe.set_user("admin@erp.regression")
    data = {}
    try:
        _company, places = erp_company()
        from pearnly_erp_portal.inventory import api, count as counts
        from pearnly_erp_portal.products import service

        clean()
        held()
        name = stored("eq.xlsx", sheet(["product_name", "code", "internal_code", "code_value", "unit", "category", "unit_price"], rows()))
        data["import"] = service.import_products(frappe.get_doc("File", {"file_url": name}).get_content(encodings=()))
        # 行号有意不同：改前报的是「第几条好行」，改后是表里的真实行号；先后也按行号排了。这里比报了哪几句
        data["import"]["errors"] = sorted(row["error"] for row in data["import"]["errors"])
        data["products"] = plain("ERP Product", {"product_name": ["like", f"{TAG}%"]}, "product_name asc, barcode asc")
        clean()
        held()
        table = [[row[1], row[2], row[0], row[3], row[4], row[5], 5, 4 + i % 3, places[0].warehouse_name] for i, row in enumerate(rows())
                 if not fatal(row)]
        name = stored("eqc.xlsx", sheet(["product_code", "internal_code", "product_name", "barcode", "unit", "category", "book_qty", "counted_qty",
                                         "warehouse"], table))
        parsed, problems = api._stock_rows(name)
        task = counts.create_count(title=f"{TAG} count", warehouse=places[0].name, snapshot=False)
        data["count"] = {**counts.apply_import(count=task["name"], rows=parsed), "parsed": problems}
        frappe.db.commit()
        data["count products"] = plain("ERP Product", {"product_name": ["like", f"{TAG}%"]}, "product_name asc, barcode asc")
        data["lines"] = plain("ERP Stock Count Item", {"count": task["name"]}, "product_name asc, code asc, barcode asc")
        data["entries"] = plain("ERP Stock Count Entry", {"count": task["name"]}, "qty asc")
        data["staff"] = staff()
        data["opening"], data["units"] = opening(places), units(places)
    finally:
        frappe.db.rollback()
        clean()
        frappe.destroy()
    text = steady(data)
    with open(args.out, "w", encoding="utf-8") as handle:
        handle.write(text)
    print("ROWS", {key: len(value) for key, value in data.items()}, {k: v for k, v in data["import"].items() if k != "errors"},
          {k: v for k, v in data["count"].items() if isinstance(v, int)}, "problems", len(data["count"]["problems"]))
    if args.against:
        import difflib

        before = open(args.against, encoding="utf-8").read().splitlines()
        diff = [line for line in difflib.unified_diff(before, text.splitlines(), lineterm="", n=1)]
        print("EQUAL" if not diff else "DIFF\n" + "\n".join(diff[:120]))


if __name__ == "__main__":
    main()
