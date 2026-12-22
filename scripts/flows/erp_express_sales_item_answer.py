"""流程用例：ERP 销售票答物料题，选了什么写账就用什么（12-23 夜间真机：LINE 销售「只记账」的行，选非库存品回「请求无效」，选库存品
没用上、账套里另建了一件）。

同一张账套资料（30 件库存品、30 件非库存品，物料题走搜索），三个入口各答一遍「只记账」的行，都走到写账内容（`push.prepare_only`，
不写 Express、不识别、不调模型）：
- 网页提交前（`api.preflight`，页面用的 ``paged=1``）→ `sales.entry.post`；
- CC 引导卡（`write_precheck.api.card` 出题、`record(guided=True)` 记答案）→ `intake.submit_chat`；
- LINE 出题器（`write_precheck.line_ask`：打编码、点找到的那个）→ `intake.save_card`。
每个入口：打库存品的编码找不到；「新建」点得到；选非库存品能记下，写账内容那一行带的就是它的编码。
另外：网页交库存品被拒、不记；一张「出库」的行（票上新物料）选库存品，写账内容是出库行、带它的编码。

实验栈没有真电脑读账套：临时放一份账套资料（`express.facts`），cleanup 还原；建的单作废、答案删掉。只用 new 数据集（接了 Express）。
"""
from __future__ import annotations

import base64
import uuid

from erp_lib import void_documents

TITLE = "ERP 销售票答物料题：非库存品 / 库存品各一遍，网页、CC 引导卡、LINE 选了哪件写账就是哪件"
USER = "admin@erp.regression"
PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
TAX = "0105561000089"  # 编造


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company") in (None, company))
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return lab.python(manifest["site"], f"""
import base64, hashlib, os
from pearnly_core.write_precheck import api as card_api, contracts as card, guide, line_ask
from pearnly_erp_portal.express import api, choices, facts, precheck, push, target
from pearnly_erp_portal.integrations import intake
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.sales import entry as sales_entry

frappe.set_user({USER!r})
companies.set_active_company({company!r})
company, warehouse, tag, tax = {company!r}, {warehouse!r}, {tag!r}, {TAX!r}
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-" + tag
if os.path.exists(path):
    os.replace(path, backup)
STOCK, SERVICE = "STK05-" + tag, "SRV05-" + tag
products = [{{"code": f"STK{{n:02d}}-{{tag}}", "name": f"Flow stock {{n:02d}}", "kind": "stock"}} for n in range(1, 31)]
products += [{{"code": f"SRV{{n:02d}}-{{tag}}", "name": f"Flow service {{n:02d}}", "kind": "non_stock"}} for n in range(1, 31)]
facts.save(key, {{"version": 2, "customers": [{{"code": "C-" + tag, "name": "Flow buyer", "tax_id": tax, "branch": "00000"}}],
    "suppliers": [], "departments": [], "products": products,
    "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                   "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                   "51-03-00-00", "21-01-01-00", "11-06-01-00")],
              "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                          "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
              "catalog": {{"isacc_candidates": [{{"code": "DM", "desc": "Goods", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}}],
                          "fingerprint": {{"stock_master_count": 30}}}}}}}})
frappe.db.commit()
out, documents, intakes = {{}}, [], []

def written(name):
    documents.append(name)
    frappe.db.commit()
    found = push.prepare_only(push.SALES, name)
    lines = [{{k: row.get(k) for k in ("item_mode", "item_choice", "code")}} for row in (found.get("payload") or {{}}).get("items") or []]
    return {{"doc": name, "hold": found.get("hold") or found.get("failed") or "", "lines": lines}}

def other(row):
    return row.get("value") or row.get("current") or next((o.get("code") for o in row.get("options") or [] if o.get("code")), "")

# ── 网页提交前 ──
def web(kind, label, wanted):
    form = {{"company": company, "doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "source": "web", "doc_kind": "receipt",
            "buyer_name": "Flow buyer", "buyer_tax_id": tax, "party_type": "company", "is_paid": 0, "paid_amount": 0, "warehouse": warehouse,
            "lines": [{{"item_type": kind, "description": label, "qty": 1, "unit": "ชิ้น", "unit_price": 30, "vat_applicable": 1,
                       **({{"warehouse": warehouse}} if kind == "goods" else {{}})}}]}}
    seen, answers = {{"error": ""}}, None
    for _ in range(6):
        try:
            needed = api.preflight(push.SALES, json.dumps(form), json.dumps(answers) if answers else None, paged=1)["needed"]
        except frappe.ValidationError as error:
            frappe.db.rollback()
            frappe.clear_messages()
            return {{**seen, "error": str(error)}}
        if not needed:
            break
        for row in needed:
            if row["kind"] == "item":
                from pearnly_core.write_precheck import choice_pages
                find = lambda text: [r["code"] for r in choice_pages.options(row["choice_token"], text)["options"]]
                seen.update(asked=row["subject"], shown=[o["code"] for o in row["options"]], stock=find(STOCK), service=find(SERVICE))
        answers = [{{"kind": row["kind"], "subject": row["subject"], "value": wanted if row["kind"] == "item" else other(row)}} for row in needed]
    made = sales_entry.post(form, request_id="flow-item-" + tag + label, allow_duplicate=True)
    return {{**seen, "left": len(needed), **written(made["name"])}}

out["refused"] = web("service", "Web refused " + tag, STOCK)
out["refused"]["kept"] = [row.value for row in frappe.get_all(choices.CHOICE, filters={{"company": company, "kind": "item",
                          "subject": ["like", f"%web%refused%{{tag}}%"]}}, fields=["value"])]
out["web"] = web("service", "Web " + tag, SERVICE)
out["goods"] = web("goods", "Goods " + tag, STOCK)

# ── 收单记录（CC 对话放进来的、LINE 发来的），行都已定成只记账 ──
def receive(which, source):
    content = base64.b64decode({base64.b64encode(PIXEL).decode()!r})
    file = frappe.get_doc({{"doctype": "File", "file_name": f"item-{{which}}-{{tag}}.png", "is_private": 1, "content": content}}).insert(ignore_permissions=True)
    result = {{"doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "printed": {{"total": 32.1}}, "doc_kind": "receipt",
              "buyer_name": "Flow buyer", "buyer_tax_id": tax, "party_type": "company",
              "lines": [{{"item_type": "service", "description": f"{{which}} {{tag}}", "qty": 1, "unit_price": 30, "vat_rate": 7}}]}}
    chosen = {{"warehouse": warehouse, "payment_decided": True, "lines": [{{"item_type": "service", "product": None, "new": False, "decided": True}}]}}
    name = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "sales", "sent_by": {USER!r},
        "line_user_id": f"U-item-{{which}}-{{tag}}", "language": "zh", "media_type": "image", "company": company, "party": "@doc",
        "source": source, "is_paid": 0, "payment_method": "", "source_file": file.file_url, "source_file_name": file.name,
        "file_hash": hashlib.sha256(f"{{which}}-{{tag}}".encode()).hexdigest(), "received_at": frappe.utils.now(),
        "line_choices": json.dumps(chosen), "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True).name
    intakes.append(name)
    frappe.db.commit()
    return name

cc = receive("cc", intake.SOURCE_CC)
doc_id = precheck.INTAKE_PREFIX + ":" + cc
seen = {{"refused": []}}
for _ in range(6):
    asked = guide.build(card_api.card(company, [doc_id]))["questions"]
    if not asked:
        break
    answers = []
    for row in asked:
        if row["kind"] == "item":
            find = lambda text: [r["code"] for r in card_api.search(company, doc_id, row["search"], text)["options"]]
            seen.update(asked=row["key"], shown=[o["code"] for o in row["options"]], stock=find(STOCK), service=find(SERVICE))
        answers.append({{"key": row["key"], "value": SERVICE if row["kind"] == "item" else row.get("preselected") or row["options"][0]["code"]}})
    try:
        card_api.record(company, [doc_id], answers, guided=True)
    except frappe.ValidationError as error:
        seen["refused"].append(str(error))
        frappe.db.rollback()
        frappe.clear_messages()
        break
    frappe.db.commit()
saved = intake.submit_chat(cc)
out["cc"] = {{**seen, "left": len(asked), "error": "; ".join(seen["refused"]), **(written(saved["name"]) if saved.get("name") else {{"hold": json.dumps(saved, default=str)[:300], "lines": []}})}}

line = receive("line", "line")
talk, seen = {{}}, {{"error": ""}}
step = line_ask.enqueue(talk, company, [precheck.INTAKE_PREFIX + ":" + line], ref=line)
buttons = lambda found: (found["messages"][-1].get("quickReply") or {{}}).get("items") or []
for _ in range(12):
    if not line_ask.asking(talk):
        break
    question = talk[line_ask.KEY]["current"]["question"]
    if question["kind"] == "item":
        if seen.get("tapped"):
            seen["error"] = "asked again after the tap"
            break
        seen.update(asked=question["key"], shown=[o["code"] for o in question["options"]])
        line_ask.text(talk, STOCK)
        seen["stock"] = [code for code in talk[line_ask.KEY]["current"].get("shown") or [] if code == STOCK]
        step = line_ask.text(talk, SERVICE)
        seen["service"] = list(talk[line_ask.KEY]["current"].get("shown") or [])
        seen["tapped"] = True
    step = line_ask.postback(talk, buttons(step)[0]["action"]["data"])
    frappe.db.commit()
left = line_ask.asking(talk)
saved = intake.save_card(line)
out["line"] = {{**seen, "left": int(bool(left)), **(written(saved["name"]) if saved.get("name") else {{"hold": json.dumps(saved, default=str)[:300], "lines": []}})}}
frappe.db.commit()
print(json.dumps({{**out, "company": company, "path": path, "backup": backup, "documents": documents, "intakes": intakes,
                  "STOCK": STOCK, "SERVICE": SERVICE, "tag": tag}}, default=str))
""")


def steps(params, camera_code=None):
    return []  # 全在站点里核：三个入口都走页面 / LINE 用的同一个服务端出口；弹窗怎么点由 erp.express.choice-search 覆盖


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    stock, service = params["STOCK"], params["SERVICE"]
    out = []
    for key, label in (("web", "web form"), ("cc", "CC guide card"), ("line", "LINE question")):
        found = params.get(key) or {}
        out += [
            {"case": f"{label}: a record-only line lists service items only; typing a stock item's code finds nothing",
             "seen": {k: found.get(k) for k in ("asked", "stock", "service")},
             "ok": bool(found.get("asked")) and found.get("stock") == [] and found.get("service") == [service]},
            {"case": f"{label}: creating a new item is offered next to the search", "seen": found.get("shown"),
             "ok": "__new__" in (found.get("shown") or [])},
            {"case": f"{label}: the service item picked is saved and is the code on the written line",
             "seen": {k: found.get(k) for k in ("error", "left", "hold", "lines")},
             "ok": not found.get("error") and not found.get("left") and not found.get("hold")
             and found.get("lines") == [{"item_mode": "non_stock_item", "item_choice": "code", "code": service}]},
        ]
    refused, goods = params.get("refused") or {}, params.get("goods") or {}
    return out + [
        {"case": "a stock item sent for a record-only line is refused and nothing is kept", "seen": refused,
         "ok": bool(refused.get("error")) and refused.get("kept") == [] and not refused.get("doc")},
        {"case": "a line that ships goods: the stock item picked is the code on the stock line", "seen": goods,
         "ok": not goods.get("error") and not goods.get("hold") and [(row["item_mode"], row["code"]) for row in goods.get("lines") or []]
         == [("stock_sale", stock)]},
    ]


def cleanup(lab, manifest, params):
    """账套资料还原、建的单作废、没提交的收单记录与答案删掉。成功、失败、超时都跑。"""
    void_documents(lab, manifest["site"], params.get("documents") or [], doctype="ERP Sales Document")
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import choices
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
for name in {params.get("intakes") or []!r}:
    if frappe.db.get_value(intake.DOCTYPE, name, "status") == intake.READY:
        frappe.delete_doc(intake.DOCTYPE, name, ignore_permissions=True, force=True)
for row in frappe.get_all(choices.CHOICE, filters={{"company": {params.get("company")!r}, "subject": ["like", "%{TAX}%"]}}, pluck="name"):
    frappe.delete_doc(choices.CHOICE, row, ignore_permissions=True, force=True)
frappe.db.commit()
print("{{}}")
""")
