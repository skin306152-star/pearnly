"""只增不减的几处清理（D-130）在真站点上走一遍：盘点照片随任务删、请电脑读账套的请求留期、DMS 查询结果留期、临时文件永久删。

清理自己提交，所以只造自己的行，结束时按编号删掉；不连外部。按站点的产品跑对应的几段。
用法（bench 容器、站点目录下）：../env/bin/python <本脚本> <站点>
"""
import importlib.util
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import frappe

MADE = []


def put(doctype, days=0, **values):
    """直接写库造一行（绕过业务校验），时间都拨到 ``days`` 天前（UTC）。"""
    doc = frappe.get_doc({"doctype": doctype, "name": values.pop("name", None) or "GC-" + uuid.uuid4().hex, **values})
    doc.db_insert()
    when = utc(days)
    frappe.db.sql(f"UPDATE `tab{doctype}` SET creation=%s, modified=%s WHERE name=%s", (when, when, doc.name))
    MADE.append((doctype, doc.name))
    return doc.name


def utc(days=0):
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)


def photo(doctype, name):
    file = frappe.get_doc({"doctype": "File", "file_name": f"gc-{uuid.uuid4().hex}.txt", "is_private": 1,
                           "content": uuid.uuid4().hex}).insert(ignore_permissions=True)
    frappe.db.set_value("File", file.name, {"attached_to_doctype": doctype, "attached_to_name": name})
    MADE.append(("File", file.name))
    return file.name, file.get_full_path()


def left(doctype, names):
    return set(frappe.get_all(doctype, filters={"name": ["in", list(names)]}, pluck="name", limit_page_length=0))


def photos(parent, entry, link, make, delete):
    """删任务：它的照片（File 与字节）一起没了、不进「已删除文档」；别的任务的一张不少；回滚了什么都不动；没排上的每天补删。"""
    from pearnly_core.originals import attached

    jobs = []
    enqueue = lambda method, **kw: jobs.append((method, kw))  # noqa: E731

    def task(count):
        name = make()
        out = []
        for _n in range(count):
            row = put(entry, **{link: name}, **({"workspace": frappe.db.get_value(parent, name, "workspace")} if link == "task" else {}))
            out.append((row, photo(entry, row)))
        frappe.db.commit()
        return name, out

    gone, mine = task(3)
    other, kept = task(2)
    files = [file for _row, (file, _path) in mine]
    with patch.object(frappe, "enqueue", enqueue):
        delete(gone)
        frappe.db.rollback()
        assert frappe.db.exists(parent, gone) and not [j for j in jobs if j[0] == attached.JOB], "a rolled back deletion did something"
        assert {frappe.db.get_value("File", file, "attached_to_doctype") for file in files} == {entry}
        delete(gone)
        frappe.db.commit()
    found = [kw for method, kw in jobs if method == attached.JOB]
    assert found == [{"queue": "long", "timeout": attached.JOB_TIMEOUT, "doctype": parent, "name": gone}], found
    attached.clear(parent, gone)
    assert not left("File", files) and not [p for _r, (_f, p) in mine if os.path.exists(p)], "photos of the deleted count are still there"
    assert not frappe.db.count("Deleted Document", {"deleted_doctype": "File", "deleted_name": ["in", files]})
    attached.clear(parent, other)  # 任务还在：不动
    attached.sweep(parent)
    assert left("File", [f for _r, (f, _p) in kept]) == {f for _r, (f, _p) in kept}

    def down(method, **kw):  # 只让我们这一件排不上（框架删单据自己也排任务）
        if method == attached.JOB:
            raise ConnectionError("redis")

    with patch.object(frappe, "enqueue", down):
        delete(other)
        frappe.db.commit()
    assert not frappe.db.exists(parent, other)
    attached.sweep(parent)
    assert not left("File", [f for _r, (f, _p) in kept]), "the daily round did not pick the photos up"


def erp():
    from pearnly_erp_portal.inventory import count

    company = put("ERP Company", company_name="gc", is_active=1)
    warehouse = put("ERP Warehouse", company=company, warehouse_name="gc", is_active=1)
    frappe.db.commit()
    frappe.set_user("admin@erp.regression")  # 删盘点按真账号的岗位与公司核

    def make():
        return put(count.COUNT, title="gc", status="Active", warehouse=warehouse)

    photos(count.COUNT, count.ENTRY, "count", make, count.delete_count)
    # 等着后台删的照片挂在已删的任务名下：别人在原生文件列表里列不出来
    from pearnly_erp_portal.access import files

    name, _path = photo(count.COUNT, "GC-gone-" + uuid.uuid4().hex)
    user = next(u for u in frappe.get_all("Has Role", filters={"role": "ERP Admin", "parenttype": "User"}, pluck="parent") if u != "Administrator")
    assert frappe.db.count("File", {"name": name}) == 1
    assert not frappe.db.sql(f"select name from `tabFile` where name=%s and {files.file_query(user).replace('%', '%%')}", (name,))
    count.clear_deleted_photos()


def cowork():
    from pearnly_cowork.connections import access, model, refresh, service, state
    from pearnly_cowork.stocktake import upload

    workspace = access.default_workspace()
    frappe.set_user("admin@cowork.regression")
    photos(upload.TASK, upload.ENTRY, "task", lambda: put(upload.TASK, name=str(uuid.uuid4()), title="gc", status="active", workspace=workspace),
           lambda name: upload.delete([name]))
    frappe.set_user("Administrator")
    upload.clear_deleted_photos()

    def request(connection, days, status, **values):
        key = "GC-" + uuid.uuid4().hex
        return put(state.REFRESH, days, name=key, record_key=key, connection=connection, workspace=workspace, adapter="express",
                   scope_kind="account_set", scope_key="x", status=status, requested_at=utc(days), started_at=utc(days),
                   completed_at=None if status in ("requested", "leased") else utc(days), **values)

    head, broken = "GC-" + uuid.uuid4().hex, "GC-" + uuid.uuid4().hex
    put(state.CONNECTION, name=head, record_key=head, workspace=workspace, adapter="express", label="gc", enabled=1, record_revision=1,
        config_json="{}", allowed_users="[]")
    put(state.CONNECTION, name=broken, record_key=broken, workspace=workspace, adapter="express", label="gc", enabled=1, projection_heads="[1]")
    pointed = request(head, 90, "succeeded")
    frappe.db.set_value(state.CONNECTION, head, "projection_heads", json.dumps({"k": {"request_id": pointed, "status": "fresh"}}))
    old = [request(head, 31, "succeeded"), request(head, 40, "failed"), request(head, 40, "superseded")]
    stay = [pointed, request(head, 29, "succeeded"), request(head, 90, "requested"), request(head, 90, "leased"), request(broken, 90, "failed")]
    frappe.db.commit()
    with patch.object(refresh, "PRUNE_BATCH", 2):  # 分批
        refresh.prune()
    assert not left(state.REFRESH, old) and left(state.REFRESH, stay) == set(stay)
    refresh.prune()
    assert left(state.REFRESH, stay) == set(stay)

    # 请求号只留最近 KEEP_ALIASES 个；号指着的请求过期删了，同一个号再来按新的一次处理，不报错
    from pearnly_cowork.connections import refresh as leases

    with patch.object(access, "require_connection", lambda doc, **kw: "Administrator"), patch.object(leases, "expire", lambda *a, **k: None):
        stale = {model.request_identity(frappe.local.site, "Administrator", "refresh:" + head, "k0"): {"request_id": old[0], "request_hash": "h"},
                 **{f"old{n}": {"request_id": old[0], "request_hash": "h"} for n in range(300)}}
        frappe.db.set_value(state.CONNECTION, head, "refresh_request_aliases", json.dumps(stale))
        first = service.request_refresh(head, "k0")
        again = service.request_refresh(head, "k0")
        assert first["request_id"] == again["request_id"] != old[0]
        MADE.append((state.REFRESH, first["request_id"]))
        aliases = json.loads(frappe.db.get_value(state.CONNECTION, head, "refresh_request_aliases"))
        assert len(aliases) == model.KEEP_ALIASES and [v for v in aliases.values() if v["request_id"] == first["request_id"]]
        for n in range(1, model.KEEP_ALIASES + 5):
            service.request_refresh(head, f"k{n}")
        aliases = json.loads(frappe.db.get_value(state.CONNECTION, head, "refresh_request_aliases"))
        assert len(aliases) == model.KEEP_ALIASES and not [key for key in aliases if key.startswith("old")]
    frappe.db.commit()

    # 对账临时原件：删了不在「已删除文档」里另留一份
    from pearnly_cowork.recon_center import storage

    name, path = photo(None, None)
    frappe.db.commit()
    storage.delete(name)
    frappe.db.commit()
    assert not os.path.exists(path) and not frappe.db.exists("Deleted Document", {"deleted_doctype": "File", "deleted_name": name})


def dms():
    from pearnly_dms.query import stock_files
    from pearnly_dms.snapshots import store

    def snapshot(dataset, days):
        return put(store.DT, days, scope_key="gc-" + uuid.uuid4().hex, dataset=dataset, payload="x", generation="1")

    old = [snapshot("query." + uuid.uuid4().hex, 8) for _n in range(5)] + [snapshot("query.capabilities", 30)]
    stay = [snapshot("query." + uuid.uuid4().hex, 6), snapshot("customers", 400), snapshot("geo", 400), snapshot("sales_query", 400),
            snapshot("queryx", 400)]
    frappe.db.commit()
    with patch.object(store, "PRUNE_BATCH", 2), patch.object(store, "PRUNE_ROUNDS", 2):
        assert store.prune_queries() == 4  # 一趟有上限
    store.prune_queries()
    assert not left(store.DT, old) and left(store.DT, stay) == set(stay)

    name, _path = photo(None, None)
    frappe.db.sql("UPDATE `tabFile` SET file_name=%s, creation=%s WHERE name=%s", (stock_files._PREFIX + "gc.xlsx", utc(3), name))
    frappe.db.commit()
    stock_files.purge_expired()
    assert not frappe.db.exists("File", name)
    assert not frappe.db.exists("Deleted Document", {"deleted_doctype": "File", "deleted_name": name})


def measure():
    """量法脚本的几条 SQL 在真库上读得通。"""
    source = Path(__file__).resolve().parent / "production/measure-ocr-work.py"
    spec = importlib.util.spec_from_file_location("measure_ocr_work", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert len(frappe.db.sql(module.QUERIES["__TABLE"])) == 2
    for query in module.QUERIES.values():
        frappe.db.sql(query)


def main(site):
    frappe.init(site=site)
    frappe.connect()
    frappe.set_user("Administrator")
    try:
        {"erp": erp, "cowork": cowork, "dms": dms}[frappe.conf.pearnly_product]()
        measure()
        print("RESULT: PASS")
    finally:
        frappe.db.rollback()
        for doctype, name in MADE:
            frappe.db.delete(doctype, {"name": name})
        frappe.db.commit()
        frappe.destroy()


if __name__ == "__main__":
    main(sys.argv[1])
