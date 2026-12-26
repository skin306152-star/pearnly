"""没生成票的原件留 180 天（用户 12-26）在真 Cowork 站点上走一遍：哪些删、哪些不删、存放处连不上、同时有人在用。

清理一份一个事务、自己提交，所以不能整段回滚：只造自己前缀的行，结束时按编号删掉。存放处（甲骨文 / 谷歌）是替身，不连外部、
不调模型。退出码非 0 = 有断言失败。用法（bench 容器、站点目录下）：../env/bin/python <本脚本> <站点>
"""
import os
import sys
import uuid
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

MADE = []


def put(doctype, days, **values):
    """直接写库造一行（绕过业务校验），创建与改动时间都拨到 ``days`` 天前。"""
    doc = frappe.get_doc({"doctype": doctype, "name": values.pop("name", None) or uuid.uuid4().hex, **values})
    doc.db_insert()
    age(doctype, doc.name, days)
    MADE.append((doctype, doc.name))
    return doc.name


def age(doctype, name, days):
    when = now_datetime() - timedelta(days=days)
    frappe.db.sql(f"UPDATE `tab{doctype}` SET creation=%s, modified=%s WHERE name=%s", (when, when, name))


def source(days, ref="oracle"):
    name = "CWS-" + uuid.uuid4().hex + uuid.uuid4().hex[:16]
    where = {"oracle": f"oracle://{frappe.local.site}/originals/{name}.pdf#" + "a" * 64,
             "gcs": f"gs://bucket/{frappe.local.site}/originals/{name}.pdf#7"}[ref]
    return put("Cowork Source File", days, name=name, filename="t.pdf", kind="pdf", page_count=1, byte_size=10,
               sha256="a" * 64, storage_url=where, request_key=name[4:])


def batch(original, phase, days, work=None, billing="not_due", work_days=None):
    task = work and put("Pearnly OCR Work", days if work_days is None else work_days, product="cowork", kind="cowork.invoice",
                        reference=original, user="Administrator", status=work)
    return put("Cowork OCR Batch", days, source_file=original, phase=phase, billing_state=billing, work_name=task or "gone")


def cases(days):
    """(该删的, 不该删的)：各种情况各一份。"""
    gone, kept = {}, {}
    for phase, work in (("admitted", "failed"), ("recognizing", "failed"), ("recognizing", "uncertain"),
                        ("recognized", "failed"), ("admitted", "cancelled")):
        gone[f"{phase}/{work}"] = original = source(days)
        batch(original, phase, days, work)
    gone["not an invoice"] = source(days, "gcs")
    batch(gone["not an invoice"], "not_invoice", days, "succeeded", "not_billable")
    gone["never handed in"] = source(days)
    gone["invoices deleted"] = source(days)
    batch(gone["invoices deleted"], "saved", days, "succeeded", "charged")
    gone["folder file finished"] = source(days)
    put("Cowork Folder Intake File", days, source_file=gone["folder file finished"], state="failed")

    kept["has an invoice"] = source(days)
    batch(kept["has an invoice"], "saved", days, "succeeded", "charged")
    put("Cowork OCR History", days, source_file=kept["has an invoice"])
    for label, link in (("certificate by original", "source_file"), ("certificate by batch", "batch")):
        kept[label] = source(days)
        key = batch(kept[label], "not_invoice", days, "succeeded", "not_billable")
        put("Cowork WHT Certificate", days, certificate_key=uuid.uuid4().hex, **{link: kept[label] if link == "source_file" else key})
    for work in ("queued", "running", "deferred"):
        kept["still " + work] = source(days)
        batch(kept["still " + work], "recognizing", days, work)
    kept["charge not settled"] = source(days)
    batch(kept["charge not settled"], "saved", days, "succeeded", "pending")
    kept["work row missing"] = source(days)
    batch(kept["work row missing"], "recognizing", days)
    kept["folder file under way"] = source(days)
    put("Cowork Folder Intake File", days, source_file=kept["folder file under way"], state="source_ready")
    kept["recognition moved lately"] = source(days)
    batch(kept["recognition moved lately"], "not_invoice", 10, "succeeded", "not_billable")
    kept["work failed lately"] = source(days)
    batch(kept["work failed lately"], "recognizing", days, "failed", work_days=10)
    return gone, kept


def there(names):
    return set(frappe.get_all("Cowork Source File", filters={"name": ["in", list(names)]}, pluck="name"))


# 判据里的每一条 → 拿掉之后会误删的那份：少了哪条，这里当场红
CLAUSES = {
    "s.modified < %(cutoff)s": "179 days",
    "NOT EXISTS (SELECT 1 FROM `tabCowork OCR History` h WHERE h.source_file = s.name)": "has an invoice",
    "NOT EXISTS (SELECT 1 FROM `tabCowork WHT Certificate` c WHERE c.source_file = s.name)": "certificate by original",
    "NOT EXISTS (SELECT 1 FROM `tabCowork WHT Certificate` c WHERE c.batch = b.name)": "certificate by batch",
    "f.state NOT IN %(finished)s": "folder file under way",
    "b.modified < %(cutoff)s": "recognition moved lately",
    "IFNULL(b.billing_state, '') != 'pending'": "charge not settled",
    "w.status IN %(settled)s": "still running",
    "w.modified < %(cutoff)s": "work failed lately",
}


def originals():
    from pearnly_core.execution.errors import Deferred
    from pearnly_core.originals import gcs, oracle, retention
    from pearnly_cowork.files import retention as cowork

    gone, kept = cases(181)
    kept["179 days"] = source(179)
    frappe.db.commit()
    cutoff = retention.cutoff()

    chosen = set(cowork._expired(cutoff))
    assert set(gone.values()) <= chosen, {label for label, name in gone.items() if name not in chosen}
    assert not chosen & set(kept.values()), {label for label, name in kept.items() if name in chosen}
    for clause, label in CLAUSES.items():
        assert cowork.EXPIRED.count(clause) == 1, clause
        loosened = cowork.EXPIRED.replace(clause, "0" if clause.startswith("f.state") else "1")
        with patch.object(cowork, "EXPIRED", loosened):
            assert (kept[label] in cowork._expired(cutoff)), f"case {label!r} does not guard: {clause}"

    # 存放处连不上：整轮停、一份都不少
    down = patch.object(oracle, "delete", side_effect=Deferred("oracle_unreachable", 10))
    with down as called, patch.object(gcs, "delete_prefix"):
        cowork.sweep()
        assert called.call_count == 1, called.call_count
    oracle_gone = {name for label, name in gone.items() if label != "not an invoice"}
    assert there(oracle_gone) == oracle_gone, "a record went away although the original could not be deleted"

    # 对方答了错误码的只跳过那一份，后面的照删；一轮只记一条日志
    import requests

    tried, before = [], frappe.db.count("Error Log")

    def refuse_first(names):
        tried.append(names[0])
        if len(tried) == 1:
            raise requests.HTTPError("403")

    with patch.object(oracle, "delete", side_effect=refuse_first), patch.object(gcs, "delete_prefix"), \
            patch.object(retention, "DAILY", 1):
        assert cowork.sweep() == 1 and len(tried) == 2, tried
    assert frappe.db.count("Error Log") == before + 1

    # 锁住之后重判：选出来之后才落了票的不删
    late = source(181)
    frappe.db.commit()
    assert late in cowork._expired(cutoff)
    put("Cowork OCR History", 0, source_file=late)
    frappe.db.commit()
    assert not cowork.drop(late, cutoff)
    kept["invoice arrived meanwhile"] = late

    # 每天最多这么多份
    with patch.object(oracle, "delete"), patch.object(gcs, "delete_prefix"), patch.object(retention, "DAILY", 2):
        assert cowork.sweep() == 2
    removed = []
    with patch.object(oracle, "delete", side_effect=lambda names: removed.extend(names)), \
            patch.object(gcs, "delete_prefix", side_effect=lambda bucket, prefix: removed.append(prefix)):
        cowork.sweep()
        assert not there(gone.values()), {label for label, name in gone.items() if name in there([name])}
        assert there(kept.values()) == set(kept.values()), {label for label, name in kept.items() if not there([name])}
        assert removed and not any(name in path for path in removed for name in kept.values()), removed
        assert not frappe.get_all("Cowork OCR Batch", filters={"source_file": ["in", list(gone.values())]})
        assert frappe.db.count("Pearnly OCR Work", {"reference": ["in", list(gone.values())]}) >= 6, "the receipts stay"
        assert cowork.sweep() == 0, "a second run has nothing to do"

    # 存在服务器磁盘上的（没配存放处的老站点）：文件一起删
    from pearnly_cowork.access import scope
    from pearnly_cowork.files import service

    admin = next(name for name in frappe.get_all("User", pluck="name") if name.startswith("admin@"))
    frappe.set_user(admin)
    local = service.create(scope.default_workspace(), "a.txt.csv", b"a,b\n1,2\n" + uuid.uuid4().hex.encode(), uuid.uuid4().hex)["name"]
    frappe.set_user("Administrator")
    MADE.append(("Cowork Source File", local))
    path = frappe.get_site_path(*frappe.db.get_value("Cowork Source File", local, "storage_url").strip("/").split("/"))
    age("Cowork Source File", local, 181)
    frappe.db.commit()
    assert os.path.exists(path)
    cowork.sweep()
    assert not there([local]) and not os.path.exists(path)
    assert not frappe.get_all("File", filters={"attached_to_name": local})


def main(site):
    frappe.init(site=site)
    frappe.connect()
    try:
        originals()
        print("RESULT: PASS")
    finally:
        frappe.db.rollback()
        for doctype, name in MADE:
            frappe.db.delete(doctype, {"name": name})
        frappe.db.commit()
        frappe.destroy()


if __name__ == "__main__":
    main(sys.argv[1])
