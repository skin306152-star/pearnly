#!/usr/bin/env python3
"""只读：识别任务表 `Pearnly OCR Work` 与断点表里，空间花在哪（D-130 第 3 项，只量不改）。

盘点只知道整张表约 1.8 GB，不知道是哪种状态、哪个字段、还是删过之后留在表里的空洞。每个站点打印：
- `__TABLE <站点> <表> <数据 MB> <索引 MB> <空洞 MB>`：库自己的统计（近似值；空洞 = 已删、表还没还给磁盘的）；
- `__WORK <站点> <状态> <多久没动> <行数> <arguments MB> <checkpoints MB>`；
- `__CKPT <站点> <所属任务状态> <断点状态> <行数> <body MB>`。
不打印内容、不打印单据名。

生产机上跑（经主会话，放在没人用的钟点：要把大字段整个读一遍）：python3 measure-ocr-work.py [容器…]
只进各产品 web 容器，会话只读；一条查询最多 60 秒，到点那一条报超时、别的照出。
"""
import subprocess
import sys

WEB = "pearnly-production-{}-web-1"
PRODUCTS = ("erp", "cowork", "dms")
MB = "ROUND(COALESCE(SUM({}), 0) / 1048576, 1)"
AGE = """CASE WHEN COALESCE({0}next_run, {0}modified) >= UTC_TIMESTAMP() - INTERVAL 7 DAY THEN '7d'
 WHEN COALESCE({0}next_run, {0}modified) >= UTC_TIMESTAMP() - INTERVAL 30 DAY THEN '30d' ELSE 'older' END"""
QUERIES = {
    "__TABLE": """SELECT REPLACE(TABLE_NAME, ' ', '_'), ROUND(DATA_LENGTH / 1048576, 1), ROUND(INDEX_LENGTH / 1048576, 1),
 ROUND(DATA_FREE / 1048576, 1) FROM information_schema.TABLES
 WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN ('tabPearnly OCR Work', 'tabPearnly OCR Checkpoint')""",
    "__WORK": f"""SELECT status, {AGE.format('')} AS age, COUNT(*), {MB.format('LENGTH(arguments)')}, {MB.format('LENGTH(checkpoints)')}
 FROM `tabPearnly OCR Work` GROUP BY status, age ORDER BY status, age""",
    "__CKPT": f"""SELECT COALESCE(w.status, 'no-work'), COALESCE(NULLIF(c.state, ''), '-'), COUNT(*), {MB.format('LENGTH(c.body)')}
 FROM `tabPearnly OCR Checkpoint` c LEFT JOIN `tabPearnly OCR Work` w ON w.name = c.work GROUP BY 1, 2 ORDER BY 1, 2""",
}
READER = r'''
import json, os, sys
os.chdir("/home/frappe/frappe-bench/sites")
import frappe
for site in sorted(os.listdir(".")):
    if not os.path.isfile(os.path.join(site, "site_config.json")):
        continue
    try:
        frappe.init(site=site, sites_path=".")
        frappe.connect()
        frappe.db.sql("SET SESSION TRANSACTION READ ONLY")
        frappe.db.sql("SET SESSION max_statement_time = 60")
        frappe.db.rollback()
        if not frappe.db.sql("SHOW TABLES LIKE 'tabPearnly OCR Checkpoint'"):
            continue
        for label, query in json.loads(sys.argv[1]).items():
            try:
                for row in frappe.db.sql(query):
                    print(label, site, *row)
            except Exception as error:
                print(label, site, "出错", type(error).__name__)
            frappe.db.rollback()
    except Exception as error:
        print("__TABLE", site, "出错", type(error).__name__)
    finally:
        frappe.destroy()
'''


def main(containers) -> int:
    import json

    failed = 0
    for name in containers:
        done = subprocess.run(["docker", "exec", "-w", "/home/frappe/frappe-bench", name, "env/bin/python", "-c", READER,
                               json.dumps(QUERIES)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=1800)
        lines = [line for line in done.stdout.splitlines() if line.startswith(tuple(QUERIES))]
        if done.returncode:
            failed = 1
            lines.append(f"__TABLE {name} 出错 没读到")
        print("\n".join(lines))
    return failed


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:] or [WEB.format(product) for product in PRODUCTS]))
