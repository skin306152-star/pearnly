"""没生成票的原图留 180 天（用户 12-26）在真 ERP 站点上走一遍：识别成了没提交 / 拒绝没撤回的收单，传了没挂单的附件。

清理一份一个事务、自己提交，所以只造自己的行，结束时按编号删掉。存放处是替身，不连外部、不调模型。
用法（bench 容器、站点目录下）：../env/bin/python <本脚本> <站点>
"""
import json
import sys
import uuid
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

MADE = []
DELETED = []


def age(doctype, name, days):
    when = now_datetime() - timedelta(days=days)
    frappe.db.sql(f"UPDATE `tab{doctype}` SET creation=%s, modified=%s WHERE name=%s", (when, when, name))


def upload(days, **fields):
    """一份原件层的登记文件（真 File，盘上有登记）。"""
    from pearnly_core.originals import registered

    original = "ERO-" + uuid.uuid4().hex + uuid.uuid4().hex[:16]
    file = registered.create(original, "bill.jpg", {"ref": f"oracle://{frappe.local.site}/originals/{original}.jpg#" + "a" * 64,
                             "meta": {"sha256": "a" * 64, "page_count": 1, "kind": "image", "byte_size": 10}}, **fields)
    age("File", file.name, days)
    MADE.append(("File", file.name))
    return file.name


def intake(days, status="ready", source="cc", file=None, result=None, company=None, **values):
    from pearnly_erp_portal.integrations import intake as module

    file = file or upload(days)
    doc = frappe.get_doc({"doctype": module.DOCTYPE, "name": "T-" + uuid.uuid4().hex[:10], "status": status, "source": source,
                          "direction": "purchase", "sent_by": frappe.session.user, "company": company, "source_file_name": file,
                          "source_file": frappe.db.get_value("File", file, "file_url"), "file_hash": "b" * 64,
                          "party": "", "result": json.dumps(result or {"lines": []}), **values})
    doc.db_insert()
    age(module.DOCTYPE, doc.name, days)
    MADE.append((module.DOCTYPE, doc.name))
    return doc.name, file


def exists(file):
    return bool(frappe.db.exists("File", file))


def sweep():
    from pearnly_core.originals import store
    from pearnly_erp_portal.integrations import retention

    with patch.object(store, "delete", side_effect=lambda refs: DELETED.extend(refs)):
        return retention.sweep()


def intakes(company):
    from pearnly_core.execution.errors import Deferred
    from pearnly_core.originals import registered, retention as rules, store
    from pearnly_erp_portal.express import guide_documents
    from pearnly_erp_portal.integrations import intake as module, retention

    before, after = intake(179, company=company), intake(181, company=company, request_key="ret-" + uuid.uuid4().hex)
    rejected = intake(181, "rejected", company=company)
    confirmed = intake(181, "confirmed", company=company)
    extra = upload(181)
    web = intake(181, source="web", company=company, result={"lines": [], "web_files": [extra]})
    shared_file = upload(181)
    copied = registered.copy(shared_file)
    MADE.append(("File", copied.name))
    shared = intake(181, file=shared_file, company=company)
    opened, clicked = intake(181, source="line", company=company), intake(181, source="line", company=company)
    restored, reused = intake(181, "rejected", company=company), intake(181, company=company, request_key="ret-" + uuid.uuid4().hex)
    frappe.db.commit()

    # 任何动静都从此刻重新算：打开编辑、点卡、撤回拒绝、同一附件再交（不重新识别）
    module.open_for_edit(opened[0])
    module.touch(clicked[0])
    ctx = {"company": company, "business": "purchase"}
    assert guide_documents.restore(ctx, ["I:" + restored[0]])["doc_ids"], "restore did not take"
    key = frappe.db.get_value(module.DOCTYPE, reused[0], "request_key")
    assert module.receive_chat(company=company, direction="purchase", filename="bill.jpg", content=b"x",
                               request_key=key) == {"name": reused[0], "status": "ready", "reused": True}
    frappe.db.commit()

    cutoff = rules.cutoff()
    # 选出来之后、删之前有人点了编辑：锁住重判，不删
    raced = intake(181, source="line", company=company)
    frappe.db.commit()
    assert raced[0] in retention._stale(cutoff)
    module.open_for_edit(raced[0])
    frappe.db.commit()
    assert not retention.drop_images(raced[0], cutoff)

    with patch.object(store, "delete", side_effect=Deferred("oracle_unreachable", 10)):
        retention.sweep()
    assert exists(after[1]) and frappe.db.get_value(module.DOCTYPE, after[0], "source_file_name") == after[1]

    sweep()
    for name, file in (after, rejected, web, shared):
        row = frappe.db.get_value(module.DOCTYPE, name, ["source_file", "source_file_name", "file_hash", "result"], as_dict=True)
        assert row and not exists(file), name
        assert not row.source_file and not row.source_file_name and row.file_hash and "web_files" not in row.result, row
    assert not exists(extra)
    assert exists(copied.name) and not any(registered.entry(copied)["ref"] == ref for ref in DELETED), "a shared original went away"
    for name, file in (before, confirmed, opened, clicked, restored, reused, raced):
        assert exists(file) and frappe.db.get_value(module.DOCTYPE, name, "source_file_name") == file, name

    # 原图没了的：同一附件再交认得出、不重新识别；编辑页照开、没有附件；撤回照旧；仍当识别来的票核票面合计
    key = frappe.db.get_value(module.DOCTYPE, after[0], "request_key")
    assert module.receive_chat(company=company, direction="purchase", filename="bill.jpg", content=b"x",
                               request_key=key)["reused"] is True
    assert module.open_for_edit(after[0])["doc"]["attachments"] == []
    assert guide_documents.restore(ctx, ["I:" + rejected[0]])["doc_ids"]
    assert module.recognized(frappe.get_doc(module.DOCTYPE, after[0]))
    frappe.db.commit()


def loose(company):
    from pearnly_core.originals import registered
    from pearnly_erp_portal.integrations import retention

    old, young = upload(181), upload(179)
    attached = upload(181, attached_to_doctype="ERP Company", attached_to_name=company)
    voucher = upload(181)
    payment = frappe.get_doc({"doctype": "ERP Collection Payment", "name": uuid.uuid4().hex, "voucher": voucher,
                              "parent": "ret", "parenttype": "ERP Collection", "parentfield": "payments"})
    payment.db_insert()
    MADE.append(("ERP Collection Payment", payment.name))
    held = intake(10, company=company, file=upload(181))[1]
    extra = upload(181)
    intake(10, source="web", company=company, result={"lines": [], "web_files": [extra]})
    local = frappe.get_doc({"doctype": "File", "file_name": uuid.uuid4().hex + ".txt", "is_private": 1,
                            "content": uuid.uuid4().hex}).insert(ignore_permissions=True)
    age("File", local.name, 181)
    MADE.append(("File", local.name))
    frappe.db.commit()
    sweep()
    assert not exists(old)
    for label, file in (("179 days", young), ("attached", attached), ("voucher", voucher), ("intake", held),
                        ("web batch", extra), ("on this server", local.name)):
        assert exists(file), label
        if label != "on this server":
            assert registered.entry(file)["ref"] not in DELETED, f"{label}: the record stayed but its image is gone"
    # 每条判据都真的在挡：拿掉「收单结果里记着」，那份就会被删
    with patch.object(retention, "_batch_files", return_value=set()):
        sweep()
    assert not exists(extra)
    assert sweep() == 0


def main(site):
    frappe.init(site=site)
    frappe.connect()
    try:
        frappe.set_user(next(name for name in frappe.get_all("User", pluck="name") if name.startswith("admin@")))
        made = frappe.get_doc({"doctype": "ERP Company", "company_name": "RET " + uuid.uuid4().hex[:6]}).insert(ignore_permissions=True)
        frappe.db.commit()
        for check in (intakes, loose):
            check(made.name)
            print("ok", check.__name__)
        print("RESULT: PASS")
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        for doctype, name in reversed(MADE):
            if doctype == "File" and frappe.db.exists("File", name):
                frappe.db.delete("File", {"name": name})
            else:
                frappe.db.delete(doctype, {"name": name})
        frappe.db.commit()
        frappe.destroy()


if __name__ == "__main__":
    main(sys.argv[1])
