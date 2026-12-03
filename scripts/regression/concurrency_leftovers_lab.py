"""实验栈实测 12-03 #9–#11（`docs/work/2026-12-03-concurrency-leftovers.md`）。只在本机实验栈跑（站点名带 ``maclab`` / ``regression``），
真 Frappe、真 MariaDB、真 Redis / RQ，多线程各一条数据库连接。跑完删掉自己造的数据、还原默认标记。任何一项不过退出码非 0。

    docker exec -i -w /home/frappe/frappe-bench/sites <栈>-bench-1 /home/frappe/frappe-bench/env/bin/python - <站点> \\
        < scripts/regression/concurrency_leftovers_lab.py

1. #11 默认收银台：10 个线程同时对一家还没有收银台的新公司 ``ensure_default`` 并提交 → 只有 1 台默认、10 个线程拿到同一台；5 轮。
2. #11 默认公司：先把现有默认公司取消默认（模拟「没有默认」），10 个线程同时 ``ensure_default`` → 只有 1 家默认；再两线程同时插入
   默认公司 → 后插的撞唯一键（库里仍只有 1 家默认）。还原原来的默认公司。
3. #9 去重排队：让 RQ 的 ``Job.delete`` 先删掉旧任务的状态哈希（= 旧任务刚好过期那一刻），原生 ``frappe.enqueue(deduplicate=True)``
   抛 ``InvalidJobOperation``（复现），``enqueue_once`` 补排上、任务排在队里。
4. #10 收款占用：本账套 1 笔占用中的收款（IV-LAB 收 600）+ 别家账套 12000 行同号明细（建得更晚）→ 旧读法（只读前 10000 行）少算成 0，
   新读法算出 600。
"""
import sys
import threading
import time
import uuid

import frappe

SITE = sys.argv[1] if len(sys.argv) > 1 else "erp.maclab.localhost"
if "maclab" not in SITE and "regression" not in SITE:
    sys.exit("只在本机实验栈跑")
TAG = "LAB-" + uuid.uuid4().hex[:6].upper()
FAILED = []


def connect():
    frappe.init(site=SITE, sites_path=".")
    frappe.connect()
    frappe.set_user("Administrator")


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)
    if not ok:
        FAILED.append(name)


def race(count, work):
    """``count`` 个线程各一条连接，同一刻开始做 ``work()`` 并提交；回各线程的结果（出错回 ``error:...``）。"""
    barrier, out = threading.Barrier(count), [None] * count

    def run(index):
        connect()
        try:
            barrier.wait()
            out[index] = work()
            frappe.db.commit()
        except Exception as error:  # noqa: BLE001
            frappe.db.rollback()
            out[index] = f"error:{type(error).__name__}:{str(error)[:80]}"
        finally:
            frappe.destroy()

    threads = [threading.Thread(target=run, args=(index,)) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return out


def terminals():
    from pearnly_erp_portal.cashier import terminals as module

    for round_ in range(5):
        connect()
        company = frappe.get_doc({"doctype": "ERP Company", "company_name": f"{TAG} T{round_}", "is_active": 1,
                                  "is_default": 0}).insert(ignore_permissions=True).name
        frappe.db.commit()
        frappe.destroy()
        got = race(10, lambda: module.ensure_default(company))
        connect()
        defaults = frappe.get_all("ERP POS Terminal", filters={"company": company, "is_default": 1}, pluck="name")
        total = frappe.db.count("ERP POS Terminal", {"company": company})
        frappe.destroy()
        check(f"#11 默认收银台第 {round_ + 1} 轮：10 线程只建 1 台", len(defaults) == 1 and total == 1 and set(got) == set(defaults),
              f"默认 {defaults}，共 {total} 台，线程拿到 {sorted(set(map(str, got)))}")


def companies():
    from pearnly_erp_portal.masters import company as module

    connect()
    before = frappe.get_all("ERP Company", filters={"is_default": 1}, fields=["name", "default_key"])
    for row in before:
        frappe.db.set_value("ERP Company", row.name, {"is_default": 0, "default_key": None}, update_modified=False)
    frappe.db.commit()
    frappe.destroy()
    try:
        got = race(10, module.ensure_default)
        connect()
        defaults = frappe.get_all("ERP Company", filters={"is_default": 1}, pluck="name")
        frappe.destroy()
        check("#11 默认公司：没有默认时 10 线程同时取，只有 1 家默认", len(defaults) == 1 and set(got) == set(defaults),
              f"默认 {defaults}，线程拿到 {sorted(set(map(str, got)))}")
        made = race(2, lambda: frappe.get_doc({"doctype": "ERP Company", "company_name": f"{TAG} C{uuid.uuid4().hex[:4]}",
                                                "is_active": 1, "is_default": 1}).insert(ignore_permissions=True).name)
        connect()
        defaults = frappe.get_all("ERP Company", filters={"is_default": 1}, pluck="name")
        frappe.destroy()
        refused = [item for item in made if str(item).startswith("error:")]
        check("#11 默认公司：两线程同时插入默认公司，后插的撞唯一键", len(defaults) == 1 and len(refused) <= 1,
              f"结果 {made}，默认 {defaults}")
    finally:
        connect()
        for name in frappe.get_all("ERP Company", filters={"company_name": ["like", f"{TAG}%"]}, pluck="name"):
            for terminal in frappe.get_all("ERP POS Terminal", filters={"company": name}, pluck="name"):
                frappe.delete_doc("ERP POS Terminal", terminal, ignore_permissions=True, force=True)
            for warehouse in frappe.get_all("ERP Warehouse", filters={"company": name}, pluck="name"):
                frappe.delete_doc("ERP Warehouse", warehouse, ignore_permissions=True, force=True)
            frappe.delete_doc("ERP Company", name, ignore_permissions=True, force=True)
        for row in frappe.get_all("ERP Company", filters={"is_default": 1}, pluck="name"):
            frappe.db.set_value("ERP Company", row, {"is_default": 0, "default_key": None}, update_modified=False)
        for row in before:
            frappe.db.set_value("ERP Company", row.name, {"is_default": 1, "default_key": "default"}, update_modified=False)
        frappe.db.commit()
        restored = frappe.get_all("ERP Company", filters={"is_default": 1}, pluck="name")
        frappe.destroy()
        check("#11 默认公司还原", restored == [row.name for row in before], f"{restored}")


def dedupe():
    from rq.exceptions import InvalidJobOperation
    from rq.job import Job

    from pearnly_core.transaction import queue
    from frappe.utils.background_jobs import create_job_id, get_job

    connect()
    job_id = f"{TAG}-dedupe"
    frappe.enqueue("frappe.ping", queue="short", job_id=job_id, deduplicate=True)
    real = create_job_id(job_id)
    for _ in range(60):  # 等它跑完（worker 在跑）
        job = get_job(job_id)
        if job and job.get_status(refresh=True) in ("finished", "failed"):
            break
        time.sleep(1)
    original = Job.delete

    def expired_then_delete(self, *args, **kwargs):
        self.connection.delete(self.key)  # 旧任务的状态哈希此刻刚好过期
        return original(self, *args, **kwargs)

    Job.delete = expired_then_delete
    try:
        try:
            frappe.enqueue("frappe.ping", queue="short", job_id=job_id, deduplicate=True)
            reproduced = False
        except InvalidJobOperation:
            reproduced = True
        check("#9 复现：原生去重排队撞上刚过期的旧任务抛 InvalidJobOperation", reproduced)
        # 再造一次「旧任务已结束」：重新排一件、等它跑完
        frappe.enqueue("frappe.ping", queue="short", job_id=job_id)
        Job.delete = original
        for _ in range(60):
            job = get_job(job_id)
            if job and job.get_status(refresh=True) in ("finished", "failed"):
                break
            time.sleep(1)
        Job.delete = expired_then_delete
        queue.enqueue_once("frappe.ping", queue="short", job_id=job_id)
        Job.delete = original
        job = get_job(job_id)
        status = job.get_status(refresh=True) if job else None
        check("#9 enqueue_once 补排上", job is not None and status in ("queued", "started", "finished"), f"状态 {status}")
    finally:
        Job.delete = original
        frappe.destroy()
    print("INFO job id", real, flush=True)


def reservations():
    from pearnly_erp_portal.collection import contracts, service

    connect()
    book, other = f"{TAG}-BOOK", f"{TAG}-OTHER"
    company = frappe.db.get_value("ERP Company", {"is_default": 1}, "name")
    mine = f"{TAG}-MINE"
    now = frappe.utils.now_datetime()

    def head(name, book_key):
        frappe.db.sql("""insert into `tabERP Collection` (name, company, doc_date, status, book_key, creation, modified,
                owner, modified_by, docstatus) values (%s, %s, %s, %s, %s, %s, %s, 'Administrator', 'Administrator', 0)""",
                      (name, company, now.date(), contracts.RESERVING[0], book_key, now, now))

    def line(name, parent, amount, at):
        frappe.db.sql("""insert into `tabERP Collection Invoice` (name, parent, parenttype, parentfield, idx, docnum, amount,
                creation, modified, owner, modified_by, docstatus) values (%s, %s, 'ERP Collection', 'invoices', 1, 'IV-LAB',
                %s, %s, %s, 'Administrator', 'Administrator', 0)""", (name, parent, amount, at, at))

    try:
        head(mine, book)
        line(f"{TAG}-L0", mine, 600, now)
        later = frappe.utils.add_to_date(now, seconds=5)
        rows = 12000
        for start in range(0, rows, 500):
            values = []
            for index in range(start, min(start + 500, rows)):
                values.append((f"{TAG}-O{index}", f"{TAG}-H{index % 300}", 1, later, later))
            frappe.db.bulk_insert("ERP Collection Invoice", ["name", "parent", "amount", "creation", "modified"], values)
        frappe.db.sql(f"""update `tabERP Collection Invoice` set parenttype = 'ERP Collection', parentfield = 'invoices',
                idx = 1, docnum = 'IV-LAB' where name like %s""", (f"{TAG}-O%",))
        for index in range(300):
            head(f"{TAG}-H{index}", other)
        frappe.db.commit()
        old_lines = frappe.get_all("ERP Collection Invoice", filters={"parenttype": "ERP Collection", "docnum": ["in", ["IV-LAB"]]},
                                   fields=["parent", "amount"], limit_page_length=contracts.MAX_INVOICES * 200)
        old = sum(float(row.amount) for row in old_lines if row.parent == mine)
        check("#10 复现：旧读法只读前 10000 行，本账套那笔被挤掉", old == 0, f"旧读法算出 {old}")
        new = service.reserved(book, ["IV-LAB"])
        check("#10 新读法：本账套占用 600", new == {"IV-LAB": contracts.money("600")}, f"{new}")
        check("#10 新读法：别家账套照算 12000", service.reserved(other, ["IV-LAB"]) == {"IV-LAB": contracts.money("12000")})
    finally:
        frappe.db.sql("delete from `tabERP Collection Invoice` where name like %s", (f"{TAG}-%",))
        frappe.db.sql("delete from `tabERP Collection` where name like %s", (f"{TAG}-%",))
        frappe.db.commit()
        frappe.destroy()


for step in (terminals, companies, dedupe, reservations):
    try:
        step()
    except Exception as error:  # noqa: BLE001
        check(step.__name__ + " 出错", False, f"{type(error).__name__}: {error}")
print("RESULT " + ("FAIL " + ", ".join(FAILED) if FAILED else "PASS"), flush=True)
sys.exit(1 if FAILED else 0)
