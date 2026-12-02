"""物料自动编码的自用计数器在真实站点上的核对（12-02 取号等锁，`products.service._allocate_code` / `express.bulk.counter_aside`）。

模拟「已有租户第一次用」：计数器那一行（``tabSeries`` 的 ``pearnly-product-code``）先删掉；站点里先放一件手工录的更大编码
（现有最大 P- 号 + 500）和一件别的格式的旧编码（``P00012``）。然后：

1. 第一次发号 = 手工那件 + 1（从已有最大号接上，旧格式不算号）；
2. 再发一次 = 再 + 1；十个线程同时各发 20 个，200 个全不同、都大于手工那件、都没被占用；
3. 只读预览不占号（预览两次一样，计数器不动）。

只在任务自有的实验栈里跑（``PEARNLY_REGRESSION_LAB=1``，站点名以 ``.localhost`` 结尾）；只删 / 建本脚本自己的两件物料，计数器那一行
跑完留着（实验栈用完整套 reset）。

    docker cp scripts/regression/product_code_counter_check.py <栈>-bench-1:/tmp/pcc.py
    docker exec -e PEARNLY_REGRESSION_LAB=1 -w /home/frappe/frappe-bench/sites <栈>-bench-1 ../env/bin/python /tmp/pcc.py erp.maclab.localhost

线上已有租户的只读核实（不写、不建计数器行；由主会话排）：每个 ERP 站点各一句
``select count(*), max(cast(substring(code, 3) as unsigned)) from `tabERP Product` where code regexp '^P-[0-9]+$'`` 与
``select current from tabSeries where name = 'pearnly-product-code'``（应为没有这一行）：第一次发号就是那个最大值 + 1，
再核 ``select code from `tabERP Product` where code like 'P-%' and code not regexp '^P-[0-9]+$'`` 的怪形状编码不会是 ``P-`` 加六位数字。
"""
import os
import sys
import threading

SITE = sys.argv[1] if len(sys.argv) > 1 else "erp.maclab.localhost"
MANUAL_NAME, OLD_NAME = "LAB CODE MANUAL", "LAB CODE OLD"


def connect():
    import frappe

    frappe.init(site=SITE, sites_path="/home/frappe/frappe-bench/sites")
    frappe.connect()
    frappe.set_user("Administrator")
    return frappe


def largest(frappe):
    row = frappe.db.sql("select max(cast(substring(code, 3) as unsigned)) from `tabERP Product` where code regexp '^P-[0-9]+$'")
    return int(row[0][0] or 0)


def main():
    if os.environ.get("PEARNLY_REGRESSION_LAB") != "1" or not SITE.endswith(".localhost"):
        sys.exit("只在任务自有的实验栈里跑：PEARNLY_REGRESSION_LAB=1，站点名以 .localhost 结尾")
    frappe = connect()
    from pearnly_erp_portal.products import contracts, service

    for name in (MANUAL_NAME, OLD_NAME):
        for product in frappe.get_all("ERP Product", filters={"product_name": name}, pluck="name"):
            frappe.delete_doc("ERP Product", product, force=True, ignore_permissions=True)
    frappe.db.sql("delete from `tabSeries` where name = %s", (service.CODE_COUNTER,))
    manual = largest(frappe) + 500
    service.create_product(product_name=MANUAL_NAME, code=contracts.code_of(manual))
    service.create_product(product_name=OLD_NAME, code="P00012")
    frappe.db.commit()

    failures = []
    preview = service._allocate_code(take=False), service._allocate_code(take=False)
    if preview[0] != preview[1] or frappe.db.sql("select 1 from tabSeries where name = %s", (service.CODE_COUNTER,)):
        failures.append(f"preview took a number: {preview}")
    first, second = service._allocate_code(), service._allocate_code()
    if (first, second) != (contracts.code_of(manual + 1), contracts.code_of(manual + 2)):
        failures.append(f"first use did not continue from the largest: manual {manual}, got {first}, {second}")
    frappe.destroy()

    taken = []

    def one():
        frappe = connect()
        from pearnly_erp_portal.products import service as product_service

        for _ in range(20):
            taken.append(product_service._allocate_code())
            frappe.db.rollback()
        frappe.destroy()

    threads = [threading.Thread(target=one) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    frappe = connect()
    if len(set(taken)) != len(taken) or min(contracts.code_number(code) for code in taken) <= manual + 2:
        failures.append(f"concurrent codes collide or fall back: {len(taken)} taken, {len(set(taken))} distinct")
    used = frappe.get_all("ERP Product", filters={"code": ["in", taken]}, pluck="code")
    if used:
        failures.append(f"handed out codes already in use: {used[:5]}")
    for name in (MANUAL_NAME, OLD_NAME):
        for product in frappe.get_all("ERP Product", filters={"product_name": name}, pluck="name"):
            frappe.delete_doc("ERP Product", product, force=True, ignore_permissions=True)
    frappe.db.commit()
    print("product code counter:", "FAIL" if failures else "ok", f"(manual {manual}, first {first}, {len(taken)} concurrent)")
    for failure in failures:
        print(" -", failure)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
