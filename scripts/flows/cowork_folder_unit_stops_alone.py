"""流程用例：定时任务一批里夹一张票面单位对不上的：只停它一张进待处理，前后几张照写；答了换算后同一张票续写
（用户 12-30「把能进的进了，要定的进待处理，不耽误其它的」）。

造数据沿用 `cowork_party_queue_lib`（一台电脑，心跳、领单、回执都走真实入口），推送走定时任务自己的 `folder_intake.push.push_one`，补选走
待处理页的 `assistant.pending_api.answer`。账套里一件库存品按 ชิ้น 记、没有别的包装；三张进项票写 ชิ้น、โหล、ชิ้น，各带一行运费（科目按任务默认：没有费用行的商品单自动推只出提议，不是这里要核的）；存货默认处理设成「新建」（账本里已有同名那件，电脑会写进它，单位照样要问）。没有页面步骤，用完删掉。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import CLEANUP, SELLER_TAX, SUBJECT, TAX  # noqa: E402
from cowork_party_queue_lib import QUEUE, SINGLE, cleanup_code  # noqa: E402

TITLE = "Cowork 定时任务：一批夹一张票面单位对不上的，只停那一张进待处理，其余照写；答了换算同一张续写（12-30）"
NAME = "Flow item kept in pieces"
PRODUCTS = [{"code": "STK01", "name": NAME, "kind": "stock", "unit": "ชน"}]
UNITS = [{"code": "ชน", "name": "ชิ้น"}, {"code": "หล", "name": "โหล"}]


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    return lab.python(manifest["site"], CLEANUP + QUEUE + f"""
from pearnly_cowork.assistant import pending_api
from pearnly_cowork.companies import pending
from pearnly_cowork.folder_intake import push as folder_push
year = period[:4]
beat(mine["machine"], companion_version="1.12.80", account_sets=[{{"code": "FLOWOP", "name": "Flow operator 69", "path": "FLOWOP", "root": "D:\\FLOWOP",
     "uid": "f10f0069-00000001", "writable": True, "mapping": mapping, "company": "Flow Operator Co", "tax_id": {TAX!r}, "branch": "00000",
     "period_start": year + "-01-01", "period_end": year + "-12-31"}}], catalog={{"products": {PRODUCTS!r}, "units": {UNITS!r}, "customers": [], "suppliers": {SINGLE!r},
     "isacc_candidates": [{{"code": "ST01", "desc": "Stock", "fit": True, "used_by": 1}}]}})
owner = "intake@cowork.regression"
frappe.set_user(owner)
printed = {{}}   # 这几张没有原件文件：自动推的核对要在原文里找到票号、日期、税号、金额，把票面文字给它
from pearnly_cowork.history import text_layer
text_layer.pages = lambda doc: printed.get(doc.name)
def ticket(number, unit, qty):
    goods = f"{{qty * 120}}.00"
    net, vat, total = f"{{qty * 120 + 60}}.00", f"{{qty * 8.4 + 4.2:.2f}}", f"{{qty * 128.4 + 64.2:.2f}}"
    fields = {{"direction": "purchase", "seller_name": "Flow seller", "seller_tax": {SELLER_TAX!r}, "buyer_tax": {TAX!r},
              "buyer_name": "Flow Operator Co", "subtotal": net, "vat": vat, "total_amount": total, "date": period + "-01",
              "document_type": "tax_invoice", "invoice_number": number,
              "items": [{{"name": {NAME!r}, "qty": str(qty), "unit": unit, "price": "120", "subtotal": goods, "posting_kind": "stock"}},
                        {{"name": "ค่าขนส่ง", "qty": "1", "price": "60", "subtotal": "60", "posting_kind": "service"}}]}}
    pages = [{{"page_index": 1, "fields": fields}}]
    made = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)
    day = period + "-01"
    printed[made["name"]] = ["ใบกำกับภาษี/ใบส่งของ TAX INVOICE " + number + " วันที่ 01/" + day[5:7] + "/" + day[:4] + " Flow seller เลขประจำตัวผู้เสียภาษี {SELLER_TAX}"
                             " ลูกค้า Flow Operator Co {TAX} {NAME} " + str(qty) + " " + unit + " 120.00 " + goods + " ค่าขนส่ง 1 60.00 60.00 มูลค่าสินค้า " + net + " ภาษีมูลค่าเพิ่ม 7% " + vat + " รวมทั้งสิ้น " + total + " เครดิต"]
    storage.set_push_targets([made["name"]], conn["name"], "FLOWOP", "express")
    app_service.save_choices(made["name"], conn["name"], "FLOWOP", _json.dumps([
        {{"kind": "payment", "subject": {SUBJECT!r}, "value": "credit", "label": "Flow seller"}}]))
    frappe.db.commit()
    return made["name"]
rule = frappe._dict(name="flow-unit-rule", connection=conn["name"], account_set_key="flowop", posting_kind="", direction="purchase",
                    defaults_json='{{"item": "__new__", "payment": "credit", "account": "5300"}}', company="", reader_device=mine["device"], creation=frappe.utils.now_datetime())
names = [ticket(f"FLOW-FU-{{at}}-{tag}", unit, qty) for at, (unit, qty) in enumerate((("ชิ้น", 2), ("โหล", 2), ("ชิ้น", 3)), 1)]
def ledger(name):
    row = frappe.db.get_value("Cowork OCR History", name, ["last_push_status", "last_push_reason", "last_push_record", "auto_class", "auto_reasons"], as_dict=True)
    items = _json.loads(frappe.db.get_value("Cowork Push Record", row.last_push_record or "", "payload_json") or "{{}}").get("items") or [{{}}]
    return {{"judged": [row.auto_class, row.auto_reasons], "status": row.last_push_status, "reason": row.last_push_reason, "line": [items[0].get(key) for key in ("qty", "unit", "factor", "amount")]}}
def written():
    taken, handles = take(mine["machine"])
    for handle in handles:
        transport.acknowledge(receipt_auth.authenticate(tokens[mine["machine"].credential_id], handle), {{"log_id": handle, "result": "success"}})
        frappe.db.commit()
    return taken
seen = {{"names": names}}
seen["pushed"] = [folder_push.push_one(frappe._dict(name="flow-unit-" + name, filename="bill.pdf", reader_device=mine["device"]), rule, name) for name in names]
frappe.db.commit()
frappe.set_user("Administrator")
seen["taken"] = [name for _turn in names for name in written()]
seen["batch"] = [ledger(name) for name in names]
frappe.set_user(owner)
row = frappe.get_all("Cowork OCR History", filters={{"name": names[1]}}, fields=["*"])[0]
seen["pending"] = [pending.classify(row, "2020-01-01"), pending.choice_kinds(row.last_push_reason)]
asked = app_service.choices_view(names[1], conn["name"], "FLOWOP")["needed"]
frappe.db.rollback()
seen["asked"] = [[item["kind"], [option["code"] for option in item.get("options") or []]] for item in asked]
seen["answered"] = pending_api.answer(names[1], _json.dumps([{{"kind": item["kind"], "subject": item["subject"], "value": {{"unit": "factor:12", "account": "5300"}}[item["kind"]],
                                                             "label": item.get("label") or ""}} for item in asked]))
frappe.db.commit()
frappe.set_user("Administrator")
seen["taken_after"] = written()
seen["after"] = ledger(names[1])
print(_json.dumps(seen, default=str))
""")


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    names, batch = params["names"], params["batch"]
    return [
        {"case": "三张只停中间那一张，停在「要人选单位」", "seen": params["pushed"],
         "ok": [row.get("status") for row in params["pushed"]] == ["sent", "held", "sent"] and params["pushed"][1].get("reason") == "choice_needed:unit"},
        {"case": "其余两张电脑领走写成，停下的没交出去", "seen": [params["taken"], batch],
         "ok": sorted(params["taken"]) == sorted([names[0], names[2]]) and [row["status"] or "" for row in batch] == ["success", "", "success"]},
        {"case": "停下的在待处理里标「要人选」、种类是单位，题里能填换算", "seen": [params["pending"], params["asked"]],
         "ok": params["pending"] == ["choice_needed", ["unit"]] and params["asked"][0] == ["unit", ["ชน", "per", "factor"]]},
        {"case": "在待处理里答 1 โหล = 12 ชิ้น（这里的任务没存进库，科目默认带不过来，一起答）：同一张票续写，带换算，写成", "seen": [params["answered"], params["taken_after"], params["after"]],
         "ok": params["answered"].get("status") == "sent" and params["taken_after"] == [names[1]] and params["after"]["status"] == "success"
         and params["after"]["line"][2] == "12" and params["after"]["line"][3] == "240.00"},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], cleanup_code())
