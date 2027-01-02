#!/usr/bin/env python3
"""把存在生产本机的旧物料图片搬进原件层（2027-01-02 起新传的都在原件层，这里只管以前的几张）。默认只列。

在 ERP 的 web 容器里对单个站点跑（经主会话）：

    env/bin/python …/move-item-images.py --site <站点>                         # 只列：哪几件、多大
    … --site <站点> --expect <张数> --apply                                   # 真搬；张数与此刻对不上就一张不动

一张一提交：交原件层存（字节原样，不重压）→ 从存放处取回核 sha256 一致 → 物料指到新的那条 → 删本机旧的那条。核不一致、存放处连不上的
这张不动、接着搬下一张；已经搬过的不再列出，可以重跑。只搬挂在物料名下的当前图，外链不碰。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import uuid

DOCTYPE, FIELD = "ERP Product", "image_url"


def pending(frappe, registered) -> list:
    """物料当前图里存在本机的：``[File 行]``。"""
    rows = frappe.db.sql(f"""SELECT f.name, f.file_name, f.file_url, f.file_size, p.name AS product FROM `tab{DOCTYPE}` p
        JOIN `tabFile` f ON f.attached_to_doctype = %s AND f.attached_to_name = p.name AND f.file_url = p.{FIELD}
            AND IFNULL(f.attached_to_field, '') IN ('', %s)
        WHERE p.{FIELD} LIKE '/%%' ORDER BY p.name, f.creation""", (DOCTYPE, FIELD), as_dict=True)
    first = {}
    for row in rows:
        if not registered.NAME.fullmatch(row.file_name or ""):
            first.setdefault(row.product, row)
    return list(first.values())


def move(frappe, registered, row) -> None:
    now = frappe.db.get_value(DOCTYPE, row.product, FIELD, for_update=True)
    if now != row.file_url:
        raise RuntimeError("这期间换过图，没动")
    content = registered.content(row.name)
    stored = registered.put("ERO-" + (uuid.uuid4().hex + uuid.uuid4().hex)[:48], row.file_name, content, photo=True,
                            attached_to_doctype=DOCTYPE, attached_to_name=row.product, attached_to_field=FIELD)
    if stored is None or isinstance(stored, dict):
        raise RuntimeError(f"存放处没收：{stored}")
    if hashlib.sha256(registered.content(stored)).hexdigest() != hashlib.sha256(content).hexdigest():
        raise RuntimeError("取回来与原来不一致")
    frappe.db.set_value(DOCTYPE, row.product, FIELD, stored.file_url, update_modified=False)
    frappe.delete_doc("File", row.name, ignore_permissions=True, delete_permanently=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", required=True)
    parser.add_argument("--expect", type=int)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    from bench_site import start

    frappe = start(args.site)
    try:
        from pearnly_core.originals import registered, store

        rows = pending(frappe, registered)
        print(f"{args.site}\t存在本机的物料图片 {len(rows)} 张\t{sum(int(row.file_size or 0) for row in rows) / 1048576:.1f} MB")
        for row in rows:
            print(f"  {row.product}\t{int(row.file_size or 0)}")
        if not args.apply:
            return 0
        if args.expect != len(rows) or store.where() == store.LOCAL:
            print(f"此刻 {len(rows)} 张，--expect {args.expect}；存放处 {store.where()}：一张没动")
            return 2
        failed = 0
        for row in rows:
            try:
                move(frappe, registered, row)  # loop-query: 一张一个事务
                frappe.db.commit()
                print(f"搬好 {row.product}")
            except Exception as error:  # noqa: BLE001 — 说清是哪张，接着搬下一张
                frappe.db.rollback()
                failed += 1
                print(f"没搬 {row.product}: {type(error).__name__} {error}")
        print(f"剩 {len(pending(frappe, registered))} 张")
        return 1 if failed else 0
    finally:
        frappe.db.rollback()
        frappe.destroy()


if __name__ == "__main__":
    sys.exit(main())
