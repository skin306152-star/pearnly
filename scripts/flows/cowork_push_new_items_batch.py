"""流程用例：Cowork 同一批两张都新建库存品，第 1 张写成、电脑重读主档（存货科目组「N 个商品在用」加 1）后，第 2 张照样领走写成
（12-23 D-29：第 2 张停在「推送目标已变更」）。采购、销售 × 直写、代录四格；另一格科目组真没了，照旧停。

造数据、准备、确认、领单、回执都走推送账本自己的函数（同复核页选「新建」、选仓库后提交的那一条路）；电脑是实验栈的合成写入端，
不连 Express、不调模型。没有页面步骤；cleanup 按连接删掉造的数据。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import BASE, CLEANUP, TAX  # noqa: E402

TITLE = "Cowork 同一批两张都新建库存品：前一张写成、主档重读后，后一张照样领走写成（采购 / 销售、直写 / 代录）；科目组没了照旧停"
CASES = [(kind, mode) for kind in ("purchase", "sales") for mode in ("direct", "operator")]

SEED = r'''
import copy
book = frappe.get_doc("Cowork ERP Connection", conn["name"])
FACTS = {"reported_customers": [], "reported_suppliers": [], "reported_departments": [],
    "reported_products": [{"code": "P001", "name": "Old item", "kind": "stock"}],
    "reported_warehouses": [{"code": "01", "name": "Main", "main": "1", "used": "1"}, {"code": "02", "name": "Second", "used": "1"}],
    "reported_accounts": [{"code": c, "name": c} for c in ("A", "V", "P", "S", "O", "R", "1140")],
    "reported_stock_acc_groups": [{"acccod": "1140", "stock_acc": "1140", "fit": True, "used_by": 5}]}
def read(change=None):
    """电脑按账套重读一次主档。"""
    facts = copy.deepcopy(FACTS)
    if change:
        change(facts)
    pool.put_facts(book, "flowop", facts, device="lab", routine=False, now=frappe.utils.now_datetime())
    frappe.db.commit()
def made(kind, item):
    them, us = {"name": "Flow other " + kind, "tax": "0107561000013"}, {"name": "Flow Operator Co", "tax": conf_tax}
    seller, buyer = (them, us) if kind == "purchase" else (us, them)
    fields = {"direction": kind, "seller_name": seller["name"], "seller_tax": seller["tax"], "buyer_name": buyer["name"], "buyer_tax": buyer["tax"],
              "subtotal": "100", "vat": "7", "total_amount": "107", "date": frappe.utils.today(), "document_type": "tax_invoice",
              "invoice_number": "NI-" + uuid4().hex[:8], "posting_kind": "stock",
              "items": [{"name": item, "qty": "1", "price": "100", "subtotal": "100", "unit": "PC", "posting_kind": "stock"}]}
    pages = [{"page_index": 1, "fields": fields}]
    name = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)["name"]
    storage.set_push_targets([name], conn["name"], "FLOWOP", "express")
    frappe.db.commit()
    application.save_choices(name, conn["name"], "FLOWOP", json.dumps(
        [{"kind": "payment", "subject": kind + "|" + them["tax"], "value": "credit", "label": them["name"]}]))
    for _ in range(4):
        needed = [q for q in application.choices_view(name, conn["name"], "FLOWOP")["needed"] if not q.get("current")]
        if not needed:
            break
        pick = {"item": "__new__", "location": "01"}
        application.save_choices(name, conn["name"], "FLOWOP", json.dumps([{"kind": q["kind"], "subject": q["subject"],
            "value": pick.get(q["kind"]) or q["options"][0]["code"], "label": q.get("label") or ""} for q in needed]))
        frappe.db.commit()
    return name
computer = native.trusted_adapter_context(conn["name"], "synthetic-writer", device="lab-pc", version="1.12.62")
def queued(name, mode):
    operator = {"id": "flow", "index": 1, "total": 2, "doc": name, "company": company["id"]} if mode == "operator" else None
    record = prepared(name, operator=operator)
    row = frappe.get_doc("Cowork Push Record", record)
    if row.status == "prepared":
        native.confirm(record, context=context_of(record), expected_revision=int(row.revision), request_key=uuid4().hex)
        frappe.db.commit()
    return record
def written(record, code, item):
    """电脑领走、写成、回执带回新建的物料；领不走回原因。"""
    try:
        got = native.lease(record, context=context_of(record), adapter=computer)
    except native.DispatchRejected as error:
        frappe.db.rollback()
        return error.code
    if not got["leased"]:
        frappe.db.rollback()
        return got.get("reason") or "not leased"
    native.ack(record, context=context_of(record), adapter=computer, fence=got["fence"], attempt_token=got["attempt_token"], success=True,
               line_modes=[],
               meta={"new_masters": {"products": [{"code": code, "name": item, "kind": "stock"}]}})
    frappe.db.commit()
    return frappe.db.get_value("Cowork Push Record", record, "status")
'''


def prepare(lab, manifest):
    out = {}
    for kind, mode in CASES:
        out[f"{kind}.{mode}"] = lab.python(manifest["site"], CLEANUP + BASE + f"""
conf_tax = {TAX!r}
""" + SEED + f"""
read()
first, second = queued(made({kind!r}, "Flow new A"), {mode!r}), queued(made({kind!r}, "Flow new B"), {mode!r})
payload = json.loads(frappe.db.get_value("Cowork Push Record", second, "payload_json"))
one = written(first, "N001", "Flow new A")
def more(facts):
    facts["reported_stock_acc_groups"][0]["used_by"] = 6
    facts["reported_products"].append({{"code": "N001", "name": "Flow new A", "kind": "stock"}})
read(more)
two = written(second, "N002", "Flow new B")
third = queued(made({kind!r}, "Flow new C"), {mode!r})
read(lambda facts: facts.update(reported_stock_acc_groups=[]))
print(json.dumps({{"stock_acccod": payload.get("stock_acccod"), "entry_mode": payload.get("entry_mode") or "", "first": one, "second": two,
                  "gone": written(third, "N003", "Flow new C")}}))
""")
    return {"results": out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], CLEANUP + "\nprint(json.dumps(cleanup()))\n")


def steps(params, camera_code=None):
    return []  # 没有页面：准备到回执在 prepare 里走完，verify 判


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    out = []
    for kind, mode in CASES:
        got = params["results"][f"{kind}.{mode}"]
        out.append({"case": f"{kind} · {mode}：两张都新建库存品，第 1 张写成、主档重读后第 2 张也写成", "saved": got,
                    "ok": got["stock_acccod"] == "1140" and (got["entry_mode"] == "operator") == (mode == "operator")
                    and (got["first"], got["second"]) == ("success", "success")})
        out.append({"case": f"{kind} · {mode}：存货科目组真没了，照旧停「推送目标已变更」", "saved": got["gone"],
                    "ok": got["gone"] == "push.native_target_changed"})
    return out
