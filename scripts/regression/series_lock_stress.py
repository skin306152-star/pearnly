"""实验栈压测：主档同步（或一张大单）进行中，同一站点别人建单要等多久（取号等锁，`docs/work/2026-12-02-series-lock-评估.md` 第 16 节）。

锁定版本 Frappe 的 ``format:XXX-{#####}`` 让 30 个 DocType 共用 ``tabSeries`` 里 ``name=''`` 一行；长事务拿着这一行的锁不提交，
全站建单排队，等满 ``innodb_lock_wait_timeout``（站点默认 50 秒）报 1205。本脚本在**自己的实验栈**里复现并量化，修前修后同一组参数：

- ``--scenario sync``（默认）：合成一本大账套（``--warehouses`` 个仓、``--products`` 件库存品，每件在一个仓有结存），
  对一家**新的** LAB 公司跑首次主档同步 ``express.masters.apply``（新建全部仓、物料，每件一笔对齐流水；规模对齐生产 CO-198854：
  2019 件、23 个新仓、1753 笔）。
- ``--scenario bigdoc``：一张 ``--lines`` 行的物料调整单一次过账（一张单一个事务，按约定不拆；20 笔起开始前先预留号段）。
- ``--scenario masters``：没有同步 / 大单，``--users`` 个人在 ``--seconds`` 秒里只同时新建物料与客户，量自动编码撞号（修前有、修后 0）。

同时 ``--users`` 个线程（各自一个数据库连接，等于各自一个人）在**另一家** LAB 公司轮流建：入库、出库、调拨、调整、销售单、采购单、
新建物料（每人用自己的物料与结存行，人与人之间只共用编号计数器）。输出一行 JSON：同步 / 大单耗时，同步前与进行中各类建单的
次数、等待 p50 / p95 / 最大、1205 次数、其它错误。

只在任务自有的实验栈里跑（``PEARNLY_REGRESSION_LAB=1``，站点名以 ``.localhost`` 结尾）。只碰本脚本建的两家 LAB 公司（税号固定），
**跑前跑后都删掉**它们和它们的仓、物料、客户、供应商、单据、流水、结存（``--keep`` 留着查）。不连外网、不读文件、不调识别、
不推 Express（两家 LAB 公司建好就关掉「接 Express」）。bench 容器只有 1G：建单用线程不用进程。

    docker cp scripts/regression/series_lock_stress.py <栈>-bench-1:/tmp/series_lock_stress.py
    docker exec -e PEARNLY_REGRESSION_LAB=1 -w /home/frappe/frappe-bench/sites <栈>-bench-1 \\
        ../env/bin/python /tmp/series_lock_stress.py --site erp.maclab.localhost [--scenario sync|bigdoc] [--users 10]
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import threading
import time

SITES_PATH = "/home/frappe/frappe-bench/sites"
SYNC_TAX, WORK_TAX = "0105599991201", "0105599991202"
KINDS = ("in", "out", "transfer", "adjust", "sales", "purchase", "product")
MASTER_KINDS = ("product", "customer")  # ``--scenario masters``：只同时新建物料 / 客户（自动编码并发撞号，12-02）


def connect(site):
    import frappe

    frappe.init(site=site, sites_path=SITES_PATH)
    frappe.connect()
    frappe.set_user("Administrator")
    return frappe


def book(warehouses, products, seed, parties=0):
    """合成账套：仓 W00..、库存品 P00000..，第 i 件在第 i % 仓数 个仓有 ``seed + i % 7 + 1`` 件（全仓结存同数，没有自身差异）。"""
    qty = [str(seed + i % 7 + 1) for i in range(products)]
    return {
        "customers": [{"code": f"C{i:03d}", "name": f"ลูกค้า LAB {i}", "tax_id": "", "branch": "", "address": "", "phone": ""}
                      for i in range(parties)],
        "suppliers": [{"code": f"S{i:03d}", "name": f"ผู้ขาย LAB {i}", "tax_id": "", "branch": "", "address": "", "phone": ""}
                      for i in range(parties)],
        "products": [{"code": f"P{i:05d}", "name": f"สินค้า LAB {i}", "unit": "01", "sale_unit": "01", "sale_factor": "1",
                      "purchase_unit": "01", "purchase_factor": "1", "prices": ["10"], "kind": "stock", "barcode": "",
                      "balance": qty[i]} for i in range(products)],
        "units": [{"code": "01", "name": "ชิ้น"}],
        "warehouses": [{"code": f"W{w:02d}", "name": f"คลัง LAB {w}"} for w in range(warehouses)],
        "settings": {"mainloc": "W00"},
        "stock": [{"code": f"P{i:05d}", "loccod": f"W{i % warehouses:02d}", "qty": qty[i]} for i in range(products)],
        "mark": f"lab-{seed}"}


def company(frappe, tax, name):
    from pearnly_erp_portal.express import companies

    found = frappe.db.get_value("ERP Company", {"tax_id": tax}, "name")
    if not found:
        found = companies.build(tax, "00000", name)
        frappe.db.commit()
    return found


def unlink(frappe, name):
    """LAB 公司不接 Express：建单、调整都不排推送。"""
    frappe.db.set_value("ERP Company", name, "express_enabled", 0, update_modified=False)
    frappe.db.commit()


def _delete(frappe, doctype, filters):
    """删 ``doctype`` 里符合条件的行和它们的子表行（直接删库，实验栈造的数据）。"""
    names = frappe.get_all(doctype, filters=filters, pluck="name", limit_page_length=0)
    for start in range(0, len(names), 1000):
        chunk = names[start:start + 1000]
        for table in frappe.get_meta(doctype).get_table_fields():
            frappe.db.delete(table.options, {"parent": ["in", chunk], "parenttype": doctype})
        frappe.db.delete(doctype, {"name": ["in", chunk]})
    return len(names)


def cleanup(frappe):
    """删两家 LAB 公司和它们的一切（只认本脚本的固定税号）。"""
    made = frappe.get_all("ERP Company", filters={"tax_id": ["in", [SYNC_TAX, WORK_TAX]]}, pluck="name")
    if not made:
        return 0
    warehouses = frappe.get_all("ERP Warehouse", filters={"company": ["in", made]}, pluck="name", limit_page_length=0)
    removed = 0
    if warehouses:
        for doctype in ("ERP Stock Movement", "ERP Stock Balance", "ERP Stock Entry"):
            removed += _delete(frappe, doctype, {"warehouse": ["in", warehouses]})
    for doctype in ("ERP Sales Document", "Purchase Document"):
        removed += _delete(frappe, doctype, {"company": ["in", made]})
    for doctype in ("ERP Product", "ERP Customer", "ERP Supplier"):
        removed += _delete(frappe, doctype, {"express_company": ["in", made]})
    removed += _delete(frappe, "ERP Product", {"product_name": ["like", "LAB NEW %"]})
    removed += _delete(frappe, "ERP Customer", {"customer_name": ["like", "LAB NEW %"]})
    removed += _delete(frappe, "ERP Warehouse", {"company": ["in", made]})
    removed += _delete(frappe, "ERP Company", {"name": ["in", made]})
    frappe.db.commit()
    return removed


def work_target(frappe, users):
    """建单那家公司：两个仓、每个人一件自己的库存品（各自一行结存）、一个客户、一个供应商。"""
    from pearnly_erp_portal.express import masters

    name = company(frappe, WORK_TAX, "LAB SERIES WORK")
    masters.apply(name, "BOOK-WORK", book(2, users, 100000, parties=1))
    unlink(frappe, name)
    codes = [f"P{i:05d}" for i in range(users)]
    found = dict(frappe.get_all("ERP Product", filters={"express_company": name, "express_code": ["in", codes]},
                                fields=["express_code", "name"], as_list=True))

    def one(doctype, field, value):
        return frappe.db.get_value(doctype, {field: value, "company" if doctype == "ERP Warehouse" else "express_company": name},
                                   "name")

    return {"company": name, "products": [found[code] for code in codes],
            "warehouse": one("ERP Warehouse", "express_code", "W00"), "other": one("ERP Warehouse", "express_code", "W01"),
            "customer": one("ERP Customer", "express_code", "C000"), "supplier": one("ERP Supplier", "express_code", "S000")}


# ── 子进程 ─────────────────────────────────────────────────────────────────


def make(frappe, kind, target, product, serial):
    """建一张 ``kind`` 的单（同网页 / CC 建单走的服务函数）。"""
    from frappe.utils import nowdate

    from pearnly_erp_portal.inventory import documents

    warehouse = target["warehouse"]
    if kind in ("in", "out", "adjust"):
        documents.create_entry(direction=kind, posting_date=nowdate(), warehouse=warehouse,
                               lines=[{"product": product, "qty": 1, "warehouse": warehouse}],
                               purpose={"out": "internal_use", "in": "other"}.get(kind), reason="lab stress", submit=True)
    elif kind == "transfer":
        documents.create_entry(direction="transfer", posting_date=nowdate(), warehouse=warehouse,
                               to_warehouse=target["other"], lines=[{"product": product, "qty": 1}],
                               reason="lab stress", submit=True)
    elif kind == "product":
        from pearnly_erp_portal.products import service

        service.create_product(product_name=f"LAB NEW {serial}")
        frappe.db.commit()
    elif kind == "customer":
        from pearnly_erp_portal.masters import customers

        customers.create_customer(customer_name=f"LAB NEW {serial}")
    else:
        line = {"product": product, "description": "LAB", "qty": 1, "unit_price": 10, "warehouse": warehouse}
        if kind == "sales":
            from pearnly_erp_portal.sales import entry

            payload = {"doc_kind": "receipt", "company": target["company"], "customer": target["customer"],
                       "doc_date": nowdate(), "has_vat": 1, "price_mode": "exclusive", "is_paid": 1, "lines": [line]}
        else:
            from pearnly_erp_portal.purchasing import entry

            payload = {"doc_kind": "purchase_invoice", "company": target["company"], "supplier": target["supplier"],
                       "doc_no": f"LAB-{serial}", "doc_date": nowdate(), "has_vat": 1, "price_mode": "exclusive",
                       "is_paid": 1, "lines": [{**line, "item_type": "goods"}]}
        entry.post(payload, request_id=f"lab-series-{serial}")
        frappe.db.commit()


def child_creators(args):
    """``--users`` 个线程各自连库，轮流按 :data:`KINDS` 建单，直到停止文件出现；每张一行 JSON 写进各自的文件。"""
    target = json.loads(args.target)

    def one(index):
        frappe = connect(args.site)
        from pearnly_erp_portal.masters.company import acting

        product, serial = target["products"][index], 0
        with open(f"{args.stop}.{index}.jsonl", "w") as out, acting(target["company"]):
            kinds = MASTER_KINDS if args.scenario == "masters" else KINDS
            while not os.path.exists(args.stop):
                kind = kinds[(index + serial) % len(kinds)]
                serial += 1
                started_at, started = time.time(), time.monotonic()
                outcome = "ok"
                try:
                    make(frappe, kind, target, product, f"{index}-{serial}-{int(started_at)}")
                except Exception as error:  # noqa: BLE001 — 量的就是失败
                    frappe.db.rollback()
                    outcome = ("1205" if isinstance(error, frappe.QueryTimeoutError)
                               else f"{type(error).__name__}: {str(error)[:80]}")
                out.write(json.dumps({"kind": kind, "start": started_at, "seconds": round(time.monotonic() - started, 3),
                                      "outcome": outcome}) + "\n")
                out.flush()
                time.sleep(0.2)
        frappe.destroy()

    threads = [threading.Thread(target=one, args=(index,)) for index in range(args.users)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def wait_go(args):
    print(json.dumps({"ready": True}), flush=True)
    while not os.path.exists(args.go):
        time.sleep(0.05)


def child_sync(args):
    frappe = connect(args.site)
    from pearnly_erp_portal.express import masters

    name = company(frappe, SYNC_TAX, "LAB SERIES SYNC")
    unlink(frappe, name)
    data = book(args.warehouses, args.products, 1)
    wait_go(args)
    started = time.monotonic()
    counts = masters.apply(name, "BOOK-SYNC", data)
    print(json.dumps({"seconds": round(time.monotonic() - started, 2), "counts": counts}), flush=True)
    frappe.destroy()


def child_bigdoc(args):
    frappe = connect(args.site)
    from frappe.utils import nowdate

    from pearnly_erp_portal.express import masters
    from pearnly_erp_portal.inventory import documents
    from pearnly_erp_portal.masters.company import acting

    name = company(frappe, SYNC_TAX, "LAB SERIES SYNC")
    unlink(frappe, name)
    masters.apply(name, "BOOK-SYNC", book(1, args.lines, 1))
    found = frappe.get_all("ERP Product", filters={"express_company": name, "express_stock": 1}, pluck="name",
                           order_by="creation asc", limit=args.lines)
    warehouse = frappe.db.get_value("ERP Warehouse", {"company": name, "express_code": "W00"}, "name")
    frappe.db.commit()
    wait_go(args)
    started = time.monotonic()
    with acting(name):
        documents.create_entry(direction="adjust", posting_date=nowdate(), warehouse=warehouse,
                               lines=[{"product": product, "qty": 1, "warehouse": warehouse} for product in found],
                               reason="lab big doc", submit=True)
    print(json.dumps({"seconds": round(time.monotonic() - started, 2), "lines": len(found)}), flush=True)
    frappe.destroy()


# ── 主进程 ─────────────────────────────────────────────────────────────────


def spawn(args, role, extra=(), quiet=False):
    return subprocess.Popen([sys.executable, os.path.abspath(__file__), "--site", args.site, "--role", role,
                             "--products", str(args.products), "--warehouses", str(args.warehouses),
                             "--lines", str(args.lines), "--users", str(args.users), "--stop", args.stop, "--go", args.go,
                             "--scenario", args.scenario,
                             *extra], stdout=subprocess.DEVNULL if quiet else subprocess.PIPE, text=True)


def summary(rows):
    seconds = sorted(row["seconds"] for row in rows)

    def pct(p):
        return round(seconds[min(len(seconds) - 1, int(len(seconds) * p))], 3) if seconds else None

    errors = {}
    for row in rows:
        if row["outcome"] != "ok":
            errors[row["outcome"]] = errors.get(row["outcome"], 0) + 1
    return {"count": len(rows), "p50": pct(0.5), "p95": pct(0.95), "max": seconds[-1] if seconds else None,
            "mean": round(statistics.mean(seconds), 3) if seconds else None, "errors": errors}


def by_kind(rows):
    return {kind: summary([row for row in rows if row["kind"] == kind]) for kind in (*KINDS, "customer")
            if any(row["kind"] == kind for row in rows)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", default="erp.maclab.localhost")
    parser.add_argument("--scenario", choices=("sync", "bigdoc", "masters"), default="sync")
    parser.add_argument("--seconds", type=float, default=30.0, help="masters：同时新建持续几秒")
    parser.add_argument("--users", type=int, default=10)
    parser.add_argument("--products", type=int, default=2000)
    parser.add_argument("--warehouses", type=int, default=20)
    parser.add_argument("--lines", type=int, default=1000)
    parser.add_argument("--warmup", type=float, default=5.0, help="建单先跑几秒量基线，再开始同步 / 大单")
    parser.add_argument("--tail", type=float, default=5.0, help="同步 / 大单结束后建单再跑几秒")
    parser.add_argument("--keep", action="store_true", help="跑完不删 LAB 公司（查问题用）")
    parser.add_argument("--role", default="")
    parser.add_argument("--target", default="")
    parser.add_argument("--stop", default="/tmp/series-lock-stress.stop")
    parser.add_argument("--go", default="/tmp/series-lock-stress.go")
    args = parser.parse_args()
    roles = {"creators": child_creators, "sync": child_sync, "bigdoc": child_bigdoc}
    if args.role:
        return roles[args.role](args)
    if os.environ.get("PEARNLY_REGRESSION_LAB") != "1" or not args.site.endswith(".localhost"):
        sys.exit("只在任务自有的实验栈里跑：PEARNLY_REGRESSION_LAB=1，站点名以 .localhost 结尾")
    for path in (args.stop, args.go):
        if os.path.exists(path):
            os.remove(path)
    frappe = connect(args.site)
    cleanup(frappe)
    target = work_target(frappe, args.users)
    wait = int(frappe.db.sql("select @@global.innodb_lock_wait_timeout")[0][0])
    frappe.destroy()

    heavy = spawn(args, args.scenario) if args.scenario != "masters" else None
    if heavy is not None:
        json.loads(heavy.stdout.readline())  # 那一方的资料准备好了（大单先建好物料，不算进去）
    creators = spawn(args, "creators", ("--target", json.dumps(target)), quiet=True)
    time.sleep(args.warmup)
    began = time.time()
    open(args.go, "w").close()
    if heavy is not None:
        lines = heavy.stdout.read().splitlines()
        heavy.wait()
        heavy_result = json.loads(lines[-1]) if lines else {"error": heavy.returncode}
    else:
        time.sleep(args.seconds)
        heavy_result = {"seconds": args.seconds}
    ended = time.time()
    time.sleep(args.tail)
    open(args.stop, "w").close()
    creators.wait(timeout=240)
    rows = []
    for index in range(args.users):
        with open(f"{args.stop}.{index}.jsonl") as found:
            rows.extend(json.loads(line) for line in found if line.startswith("{"))
    # 进行中 = 与同步 / 大单那段有重叠的（含开始前就在等、那段开始后才拿到锁的）；之前 = 那段开始前就做完的
    during = [row for row in rows if row["start"] <= ended and row["start"] + row["seconds"] >= began]
    before = [row for row in rows if row["start"] + row["seconds"] < began]
    if not args.keep:
        frappe = connect(args.site)
        cleanup(frappe)
        frappe.destroy()
    print(json.dumps({"scenario": args.scenario, "users": args.users, "lock_wait_timeout": wait,
                      "products": args.products, "warehouses": args.warehouses, "lines": args.lines,
                      "heavy": heavy_result, "heavy_wall_seconds": round(ended - began, 2),
                      "baseline": summary(before), "during": summary(during), "during_by_kind": by_kind(during)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
