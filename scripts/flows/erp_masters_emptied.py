"""流程用例：ERP 整读 Express 主档「有 → 空」是没读出来还是真清空（12-20 / 12-22，`pearnly_core.ledger_sync.emptied_masters`）。

造数据同 `erp_company_masters_reconnect_reread`（一台在线电脑、一份账套、一家接 Express 的公司，不经页面）。请读走真实发起处
（`masters.kick`），结果按电脑交回的形状存好，再由主档同步取件落库：
- 完整一份落库；下一份客户 / 供应商 / 物料 / 仓库都是空 → 已同步的档都还启用，采购单选供应商的搜索照样搜得到；
- 供应商第一次读空满一天后再读回仍是空 → 供应商停用、搜不到，其余照旧；
- 再读回完整 → 重新启用；
- 人点「同步 Express」（`masters.start`）请的那次读回供应商是空的 → 当场停用；之后再读回完整 → 重新启用（用户 12-22，同 Cowork）。
用完删掉造的数据。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_company_masters_reconnect_reread import cleanup as _cleanup, prepare as _prepare  # noqa: E402

TITLE = "ERP 主档「有 → 空」：一次读空不停用同步来的档、照样选得到；连续读空满一天才停用，读回来再启用；人点「同步 Express」当场生效"
KINDS = ("Customer", "Supplier", "Product", "Warehouse")


def prepare(lab, manifest):
    return _prepare(lab, manifest)


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
import gzip
from datetime import timedelta
from pearnly_core.cc_desktop import devices, documents, store
from pearnly_erp_portal.express import facts, masters
company, book, tag = {params['company']!r}, "reco-{params['tag']}", {params['tag']!r}
real = frappe.generate_hash(length=40)   # 账套资料的键要 40 位十六进制
frappe.db.set_value(documents.BOOK, {{"book_key": book}}, "book_key", real); frappe.db.commit()
book = real
party = lambda code, name: {{"code": code, "name": name + " " + tag, "tax_id": "", "branch": "00000", "address": "", "phone": "", "payterm": "0"}}
full = {{"version": 2, "settings": {{"mainloc": "01"}}, "customers": [party("C1", "Customer")], "suppliers": [party("S1", "Supplier")],
         "products": [{{"code": "P1", "name": "Item " + tag, "kind": "stock", "unit": "PC", "balance": "0"}}],
         "units": [{{"code": "PC", "name": "PC"}}], "warehouses": [{{"code": "01", "name": "Main " + tag}}], "departments": [], "stock": [],
         "facts": {{"accounts": [{{"code": "4100", "name": "Sales"}}]}}}}
masters.enqueue = lambda *args, **more: None   # 落库由下面的 `_sync_once` 做，不让实验栈的后台任务同时来取
def read(data, by_hand=False):
    (masters.start if by_hand else masters.kick)(company); frappe.db.commit()
    name = frappe.get_all(documents.REQUEST, filters={{"book_key": book, "status": ["in", ["requested", "leased"]]}}, pluck="name", limit=1)[0]
    store.write(name, 0, gzip.compress(json.dumps(data).encode()))
    frappe.db.set_value(documents.REQUEST, name, {{"status": "done", "completed_at": devices.now(), "meta_json": "{{}}"}})
    frappe.db.commit()
    result = masters._sync_once(company); masters._record(company, result); frappe.db.commit()
    return result.get("state")
def seen():
    from frappe.desk.search import search_link
    out = {{kind: frappe.db.count("ERP " + kind, {{"express_code": ["is", "set"], "is_active": 1, "company" if kind == "Warehouse" else
                                                "express_company": company}}) for kind in {KINDS!r}}}
    out["found"] = len(search_link("ERP Supplier", "Supplier " + tag, filters={{"is_active": 1}}) or [])
    return out
out = {{"states": []}}
out["states"].append(read(full)); out["full"] = seen()
gone = {{**full, "customers": [], "suppliers": [], "products": [], "units": [], "warehouses": []}}
out["states"].append(read(gone)); out["broken"] = seen()
kept = facts.load(book); out["since"] = sorted((kept.get(facts.READ_META) or {{}}).get("empty_since") or {{}})
kept[facts.READ_META]["empty_since"]["suppliers"] = (devices.now() - timedelta(hours=25)).isoformat(timespec="seconds")
facts.save(book, kept)
out["states"].append(read({{**full, "suppliers": []}})); out["emptied"] = seen()
out["states"].append(read(full)); out["back"] = seen()
out["states"].append(read({{**full, "suppliers": []}}, by_hand=True)); out["by_hand"] = seen()
out["states"].append(read(full)); out["again"] = seen()
for doctype in ("ERP Customer", "ERP Supplier", "ERP Product"):
    frappe.db.delete(doctype, {{"express_company": company}})
frappe.db.delete("Pearnly CC Request", {{"book_key": book}})
frappe.db.commit()
print(json.dumps(out, default=str))
""")
    whole = {**{kind: 1 for kind in KINDS}, "found": 1}
    return [
        {"case": "完整一份落库，选得到", "saved": got, "ok": got["full"] == whole and got["states"] == ["ready"] * 6},
        {"case": "四张一起读空：档都还启用、选得到，记下各自第一次读空的时刻", "saved": got,
         "ok": got["broken"] == whole and got["since"] == ["customers", "products", "suppliers", "units", "warehouses"]},
        {"case": "供应商连续读空满一天：停用、搜不到，其余照旧", "saved": got, "ok": got["emptied"] == {**whole, "Supplier": 0, "found": 0}},
        {"case": "再读回来：重新启用", "saved": got, "ok": got["back"] == whole},
        {"case": "人点「同步 Express」读回供应商是空的：当场停用、搜不到，其余照旧；再读回来重新启用", "saved": got,
         "ok": got["by_hand"] == {**whole, "Supplier": 0, "found": 0} and got["again"] == whole},
    ]


def cleanup(lab, manifest, params):
    _cleanup(lab, manifest, params)
