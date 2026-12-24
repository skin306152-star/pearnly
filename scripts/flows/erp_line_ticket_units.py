"""流程用例：ERP 收单的单位一路核到写账件（12-23 D-38 / D-39 真机：选了非默认单位，账套里仍是 ชิ้น；2 打写成 2 个，都显示成功）。

造数据（只用 new 数据集，公司接了 Express）：账套资料带单位表（ชิ้น / กล่อง / โหล）与一件按 ชิ้น 记的已有物料；收单四种走法各一张——
LINE 保存（`intake.save_card`）、CC 引导卡的提交（`intake.submit_chat`）× 采购、销售：
- 新物料、票面没写单位：答题选**不是默认的**「กล่อง」→ 写账件带 กล、ERP 物料与单据行也是 กล่อง；另一张不答就提交 → 写账停下要人选；
- 已有物料、票面「2 โหล」：问单位（不预选），填换算 12 → 单据行 2 โหล，写账件 24 ชิ้น、单价跟着换，ERP 库存动 24；再来一张不再问；另一张答按 ชิ้น 记 → 2 ชิ้น；
  没答的点保存 → 不入账；
- 物料按箱记、票面按个写（24 ชิ้น，D-97 真机记成 288 箱）：两个「填换算」都写明谁等于几个谁，答「1 กล่อง = 12 ชิ้น」→ 单据行 24 ชิ้น、
  库存动 2 箱、写账件 2 กล่อง @120；25 ชิ้น 换成箱除不尽 → 写账停下，说清哪一行、25 ชิ้น 换成了多少，不写成 2.08；
- 换算取 2.5、0.5（单价除得尽）与 7、0.3333（除不尽）：数量 × 系数、行金额与单据合计一分不差，库存流水按换算后的数量动，进货成本仍等于行金额；
- 单位是谁给的凭来源：没人选过单位的新物料，票面后来真印了「ชิ้น」→ 照写、物料记下来，不再要人选；同一件物料的两张单，一张选了单位，
  另一张的明细行不动、写账件跟着用选的；旧单（行上已抄了默认单位、物料的单位没人写过）→ 停下要人选。
- 物料选了 กล่อง 以后：新单（网页手填、网页识别、采购「修改」）写 24 ชิ้น 被拒、库存不动，LINE / CC 收单先问单位；收银退以前那张小票照原单那次的数量（12-24 预审）。
1. 打开那张没答的销售「编辑」：单位格仍是票面的 โหล，没有被换掉。
cleanup 还原账套资料、作废单、删答案、停用造的物料。
"""
from __future__ import annotations

import base64
import json
import uuid

from erp_lib import JS, void_documents

TITLE = "ERP 收单的单位：新物料选的非默认单位、已有物料填的换算，LINE 与 CC、采购与销售都一路带到写账件与库存；没答不入账"
USER = "admin@erp.regression"
PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
TAX = "0105561000089"  # 编造


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company") in (None, company))
    return lab.python(manifest["site"], f"""
import base64, hashlib, os, threading, time, uuid
from pearnly_core.cc_desktop import jobs
from pearnly_core.express_rules.push import pack_lines
from pearnly_core.write_precheck import contracts as card
from pearnly_erp_portal.cashier import sales as pos, shifts, terminals
from pearnly_erp_portal.express import choices, facts, precheck, push, target
from pearnly_erp_portal.integrations import intake
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import entry as buying
from pearnly_erp_portal.sales import entry as selling
frappe.set_user({USER!r})
company = {company!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-{tag}"
if os.path.exists(path):
    os.replace(path, backup)
code = "FU-{tag}".upper()
facts.save(key, {{"version": 2, "customers": [{{"code": "C-FU", "name": "Flow unit party", "tax_id": {TAX!r}, "branch": "00000"}}],
    "suppliers": [{{"code": "S-FU", "name": "Flow unit party", "tax_id": {TAX!r}, "branch": "00000"}}], "departments": [],
    "units": [{{"code": "ชน", "name": "ชิ้น"}}, {{"code": "กล", "name": "กล่อง"}}, {{"code": "หล", "name": "โหล"}}],
    "products": [{{"code": code, "name": "Flow known {tag}", "kind": "stock", "unit": "ชน", "balance": "500", "std_cost": "1"}},
                 {{"code": code + "B", "name": "Flow boxed {tag}", "kind": "stock", "unit": "กล", "balance": "500", "std_cost": "1"}}],
    "facts": {{"accounts": [{{"code": c, "name": c, "type": c[0]}} for c in (
                   "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                   "51-03-00-00", "21-01-01-00", "11-06-01-00")],
              "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                          "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
              "catalog": {{"isacc_candidates": [{{"code": "DM", "desc": "DM", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}}],
                         "fingerprint": {{"stock_master_count": 1}}}}}}}})
known = frappe.get_doc({{"doctype": "ERP Product", "product_name": "Flow known {tag}", "code": code, "unit": "ชิ้น", "base_unit": "ชิ้น",
    "express_company": company, "express_code": code, "express_stock": 1, "is_active": 1}}).insert(ignore_permissions=True).name
boxed = frappe.get_doc({{"doctype": "ERP Product", "product_name": "Flow boxed {tag}", "code": code + "B", "unit": "กล่อง", "base_unit": "กล่อง",
    "express_company": company, "express_code": code + "B", "express_stock": 1, "is_active": 1}}).insert(ignore_permissions=True).name
DT = {{"purchase": "Purchase Document", "sales": "ERP Sales Document"}}
LINE = {{"purchase": push.LINES["Purchase Document"], "sales": push.LINES["ERP Sales Document"]}}
intakes, documents, products, out = [], [], [known, boxed], {{}}

def receive(direction, source, label, unit, product=None, qty=2):
    ref = uuid.uuid4().hex[:8]
    file = frappe.get_doc({{"doctype": "File", "file_name": f"unit-{{ref}}.png", "is_private": 1,
        "content": base64.b64decode({base64.b64encode(PIXEL).decode()!r})}}).insert(ignore_permissions=True)
    party = ({{"buyer_name": "Flow unit party", "buyer_tax_id": {TAX!r}, "party_type": "company", "doc_kind": "receipt", "vat_rate": 7}}
             if direction == "sales" else {{"supplier_name": "Flow unit party", "supplier_tax_id": {TAX!r}, "doc_kind": "purchase_invoice",
                                          "doc_no": "FU-" + ref}})
    line = {{"item_type": "goods", "description": label, "qty": qty, "unit_price": 10, "vat_rate": 7, **({{"unit": unit}} if unit else {{}})}}
    chosen = {{"warehouse": {warehouse!r}, "payment_decided": True,
              "lines": [{{"item_type": "goods", "product": product, "new": not product, "decided": True}}]}}
    name = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": direction, "sent_by": {USER!r},
        "language": "zh", "media_type": "image", "company": company, "party": "@doc", "source": source, "is_paid": 0, "payment_method": "",
        **({{"line_user_id": "U-flow-" + ref}} if source == intake.SOURCE_LINE else {{"session_id": "flow-" + ref}}),
        "source_file": file.file_url, "source_file_name": file.name, "file_hash": hashlib.sha256(ref.encode()).hexdigest(),
        "received_at": frappe.utils.now(), "line_choices": json.dumps(chosen),
        "result": json.dumps({{"doc_date": frappe.utils.nowdate(), "has_vat": 1, "printed": {{"total": round(qty * 10.7, 2)}}, **party, "lines": [line]}},
                             ensure_ascii=False)}}).insert(ignore_permissions=True).name
    frappe.db.commit()
    intakes.append(name)
    return name

def answer(name, unit, only=None):
    asked = []
    for _ in range(6):
        doc = frappe.get_doc(intake.DOCTYPE, name)
        found = intake.judged(doc)
        if not intake.unanswered(doc, found):
            break
        rows = []
        for item in card.items_of(found):
            if only and item["kind"] != only:
                continue
            codes = [option.get("code") for option in item.get("options") or []]
            asked.append([item["kind"], item.get("value") or "", codes if item["kind"] == "unit" else len(codes)])
            value = unit if item["kind"] == "unit" else item.get("value") or ("__new__" if item["kind"] == "item" else (codes or [""])[0])
            rows.append({{"kind": item["kind"], "subject": item["subject"], "value": value, "label": item.get("label") or ""}})
        precheck.remember(company, {{precheck.INTAKE_PREFIX + ":" + name: rows}})
        frappe.db.commit()
    return asked

def books(name):
    # 这张单的库存流水：[单位数量, 换算率, 基本单位数量, 成本变动]
    rows = frappe.get_all("ERP Stock Movement", filters={{"ref_id": name}}, fields=["qty", "factor", "qty_base", "value_delta"], limit=2)
    return [[abs(float(value or 0)) for value in (row.qty, row.factor, row.qty_base, row.value_delta)] for row in rows]

def ready(direction, name):
    # 再准备一次写账：[停下的原因, 单位, 单位码]
    got = push.prepare_only(DT[direction], name)
    item = ((got.get("payload") or {{}}).get("items") or [{{}}])[0]
    return [str(got.get("hold") or got.get("failed") or ""), item.get("unit") or "", item.get("unit_code") or ""]

def moved(product):
    return float(frappe.db.sql("select sum(qty_base) from `tabERP Stock Movement` where product=%s", product)[0][0] or 0)

def hand_in(direction, name):
    source = frappe.db.get_value(intake.DOCTYPE, name, "source")
    before = moved(known)
    try:
        saved = intake.submit_chat(name) if source == intake.SOURCE_CC else intake.save_card(name)
        frappe.db.commit()
    except frappe.ValidationError as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return {{"refused": str(error)[:200]}}
    if not saved.get("name"):
        return {{"needed": [item.get("kind") for item in saved.get("needed") or []]}}
    documents.append([DT[direction], saved["name"]])
    push.send(DT[direction], saved["name"])
    frappe.db.commit()
    row = frappe.db.get_value(DT[direction], saved["name"], ["ledger_reason", "ledger_job"], as_dict=True)
    payload = json.loads(frappe.db.get_value(jobs.JOB, row.ledger_job, "payload") or "{{}}") if row.ledger_job else {{}}
    line = frappe.get_all(LINE[direction], filters={{"parent": saved["name"]}}, fields=["product", "unit", "qty"], limit=1)[0]
    if line.product != known:
        products.append(line.product)
    item = (payload.get("items") or [{{}}])[0]
    if "base_unit" in item:  # Express 已有的物料带换算率交，由领单的电脑换（D-45）：照同一个算法换好再比，说的是账上记的个数
        item = pack_lines.in_base(item, frappe.db.get_value("ERP Product", line.product, "base_unit"), item["factor"])
    return {{"price": [item.get("unit_price"), item.get("amount")], "reason": row.ledger_reason, "sent": [item.get("unit"), item.get("unit_code"), item.get("factor"), item.get("qty")],
            "line": [line.unit, float(line.qty)], "item": frappe.db.get_value("ERP Product", line.product, ["unit", "base_unit"]),
            "moved": abs(moved(known) - before), "name": saved["name"], "books": books(saved["name"]),
            "total": float(frappe.db.get_value(DT[direction], saved["name"], "grand_total") or 0),
            "vat": float(frappe.db.get_value(DT[direction], saved["name"], "vat_amount") or 0)}}

def unanswered(direction, label, product=None):
    # 没人选单位就入了账的单（网页提交、旧客户端）：同一份拼单、同一个入账函数，不经收单那道「没答不收」
    name = receive(direction, intake.SOURCE_CC, label, "", product)
    answer(name, "", only="item")  # 「新建」答了，单位没人选
    post = (selling if direction == "sales" else buying).post
    saved = post(intake.build_payload(frappe.get_doc(intake.DOCTYPE, name)), request_id="flow-unit-" + uuid.uuid4().hex[:10], allow_duplicate=True)["name"]
    frappe.db.commit()
    documents.append([DT[direction], saved])
    line = frappe.get_all(LINE[direction], filters={{"parent": saved}}, fields=["product", "unit"], limit=1)[0]
    products.append(line.product)
    return {{"name": saved, "product": line.product, "line": [line.unit or ""]}}

def former(direction, product, original=None, named=False):
    # 单位已经选成 กล่อง 的物料，单据行写着以前那个默认单位 ชิ้น × 24：[拒绝的话, 库存动了几个]。``named``：网页识别——行上没选物料，提交时按品名认
    name, before = receive(direction, intake.SOURCE_CC, "Flow former " + uuid.uuid4().hex[:6], "", product), moved(product)
    answer(name, "", only="item")
    payload = intake.build_payload(frappe.get_doc(intake.DOCTYPE, name))
    for line in payload["lines"]:
        line.pop("unit_read", None)
        line.update(unit="ชิ้น", qty=24, product=None if named else product)
        if named:
            line["description"] = frappe.db.get_value("ERP Product", product, "product_name")
    if original:
        was = frappe.get_all("ERP Stock Movement", filters={{"ref_id": original}}, fields=["name", "qty_base"], limit=1)[0]
        frappe.db.set_value("ERP Stock Movement", was.name, "unit", "ชิ้น", update_modified=False)  # 以前提交的单流水上写着默认单位
    args = {{"amended_from": original}} if original else {{}}
    try:
        saved = (selling if direction == "sales" else buying).post(payload, request_id="flow-former-" + uuid.uuid4().hex[:10], allow_duplicate=True, **args)["name"]
        frappe.db.commit()
        documents.append([DT[direction], saved])
        return ["", abs(moved(product) - before)]
    except frappe.ValidationError as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return [str(error)[:200], abs(moved(product) - before)]

def refunded():
    # 收银：物料还没人选单位时卖了 3 ชิ้น，后来选了 กล่อง；退这张小票退回 3 个，新卖一张 ชิ้น 被拒
    product = frappe.get_doc({{"doctype": "ERP Product", "product_name": "Flow till {tag}", "code": "FT{tag}", "base_unit": "ชิ้น", "is_active": 1}}).insert(ignore_permissions=True).name
    products.append(product)
    till = terminals.create_terminal(terminal_name="Flow till {tag}", warehouse={warehouse!r}, company=company)["name"]
    shift = shifts.open_shift(terminal=till, opening_float=0)["name"]
    sell = lambda: pos.create_sale(lines=[{{"product": product, "qty": 3, "unit": "ชิ้น", "unit_price": 10}}], payments=[{{"method": "cash", "amount": 30}}],
                                   shift=shift, terminal=till, client_uuid=uuid.uuid4().hex)["name"]
    sale = sell()
    frappe.db.set_value("ERP Product", product, {{"unit": "กล่อง", "base_unit": "กล่อง"}})
    frappe.db.commit()
    before, seen = moved(product), []
    back = pos.refund(sale, payments=[{{"method": "cash", "amount": 30}}], client_uuid=uuid.uuid4().hex)["name"]
    frappe.db.commit()
    seen = [before, moved(product)]
    try:
        sell()
        seen.append("sold")
    except frappe.ValidationError as error:
        frappe.clear_messages()
        seen.append(str(error)[:200])
    frappe.db.rollback()
    for name in (back, sale):
        pos.void_sale(name, reason="flow cleanup")
    shifts.close_shift(shift, counted={{"cash": 0}})
    frappe.db.set_value("ERP POS Terminal", till, "is_active", 0)
    frappe.db.commit()
    return seen

def forget():
    for item in (known, boxed):
        frappe.db.delete(choices.CHOICE, {{"company": company, "kind": "unit", "subject": ["like", "own|unit|" + item + "|%"]}})
    frappe.db.commit()

for direction in ("purchase", "sales"):
    for source in (intake.SOURCE_LINE, intake.SOURCE_CC):
        row = {{}}
        name = receive(direction, source, "Flow new " + uuid.uuid4().hex[:6], "")
        row["new_asked"], row["new"] = answer(name, "กล"), hand_in(direction, name)
        forget()
        name = receive(direction, source, "Flow known {tag}", "โหล", known)
        row["dozen_asked"], row["dozen"] = answer(name, "factor:12"), hand_in(direction, name)
        name = receive(direction, source, "Flow known {tag}", "โหล", known)
        row["again_asked"], row["again"] = answer(name, "factor:99"), hand_in(direction, name)
        late = documents[-1]
        forget()
        name = receive(direction, source, "Flow known {tag}", "โหล", known)
        # 过账以后记住的换算被删：写账件仍按过账那次的 12
        kept = (push.prepare_only(*late).get("payload") or {{}}).get("items") or [{{}}]
        row["late"] = [kept[0].get("unit"), kept[0].get("factor")]
        row["piece_asked"], row["piece"] = answer(name, "ชิ้น"), hand_in(direction, name)
        forget()
        name = receive(direction, source, "Flow known {tag}", "โหล", known)
        row["silent"] = hand_in(direction, name)
        if direction == "sales" and source == intake.SOURCE_LINE:
            opened = name
        for factor in ("2.5", "7", "0.5", "0.3333"):
            packed = receive(direction, source, "Flow known {tag}", "โหล", known)
            answer(packed, "factor:" + factor)
            row["x" + factor] = hand_in(direction, packed)
            forget()
        name = receive(direction, source, "Flow boxed {tag}", "ชิ้น", boxed, 24)
        shown = next((item for item in card.items_of(intake.judged(frappe.get_doc(intake.DOCTYPE, name))) if item["kind"] == "unit"), {{}})
        row["boxed_names"] = [option.get("name") for option in shown.get("options") or [] if option.get("entry")]
        answer(name, "per:12")
        row["boxed"] = hand_in(direction, name)
        name = receive(direction, source, "Flow boxed {tag}", "ชิ้น", boxed, 25)
        row["odd_asked"], row["odd"] = answer(name, "per:12"), hand_in(direction, name)
        forget()
        name = receive(direction, source, "Flow boxed {tag}", "ชิ้น", boxed, 2)
        answer(name, "factor:1")  # 1 个对 1 个也是答过：写账前不再问第二遍
        row["one"] = hand_in(direction, name)
        forget()
        name = receive(direction, source, "Flow boxed {tag}", "ชิ้น", boxed, 18)
        answer(name, "per:16")    # 18 ÷ 16 = 1.125：四位小数放得下，一位不舍
        row["third"] = hand_in(direction, name)
        forget()
        name = receive(direction, source, "Flow boxed {tag}", "ชิ้น", boxed, 20)
        answer(name, "per:32")    # 1/32 放不下四位小数、换成的 0.625 放得下：交换好的数量，不取两位
        row["fine"] = hand_in(direction, name)
        forget()
        # 单位凭来源：新物料两张都没写单位、都没人选；第一张选了，第二张的明细行不动
        label = "Flow blank " + uuid.uuid4().hex[:6]
        first = unanswered(direction, label)
        second = unanswered(direction, label, first["product"])
        row["blank"] = [first, second, ready(direction, first["name"])]
        lines = LINE[direction]
        copied = frappe.get_all(lines, filters={{"parent": first["name"]}}, pluck="name", limit=1)[0]
        frappe.db.set_value(lines, copied, "unit", "ชิ้น", update_modified=False)  # 以前提交的单：行上抄了默认单位
        row["old"] = ready(direction, first["name"])
        frappe.db.set_value(lines, copied, "unit", "", update_modified=False)
        push.adopt_units(DT[direction], first["name"], {{"items": [{{"name": label, "unit_code": "กล"}}]}},
                         target.pick(push._company(company), frappe.utils.nowdate())["book"])
        # 写回还没提交：另一个连接交另一张单，不许等这边的锁（原来按物料更新整张明细表，别人要等到超时）
        waited = {{}}
        def other():
            frappe.init(site); frappe.connect(); frappe.set_user({USER!r})
            try:
                companies.set_active_company(company)
                frappe.db.sql("set session innodb_lock_wait_timeout=5")
                started = time.monotonic()
                waited["name"] = unanswered(direction, "Flow other " + uuid.uuid4().hex[:6])["name"]
                waited["seconds"] = round(time.monotonic() - started, 1)
            except Exception as error:
                waited["error"] = str(error)[:200]
            finally:
                frappe.destroy()
        site, thread = frappe.local.site, threading.Thread(target=other)
        thread.start(); thread.join(60)
        row["waited"] = waited
        row["adopted"] = [frappe.get_all(lines, filters={{"parent": one["name"]}}, pluck="unit", limit=1)[0] for one in (first, second)] \
            + [ready(direction, second["name"])[1]]
        copied = frappe.get_all(lines, filters={{"parent": second["name"]}}, pluck="name", limit=1)[0]
        frappe.db.set_value(lines, copied, "unit", "ชิ้น", update_modified=False)
        frappe.db.set_value("ERP Stock Movement", {{"ref_id": second["name"]}}, "unit", "ชิ้น", update_modified=False)
        row["old_after"] = ready(direction, second["name"])[1]
        # 选了单位以后又开新单写 24 ชิ้น（网页提交）：这件物料没有 ชิ้น 了，不许当成 24 กล่อง 入账（12-24 预审）
        row["new_piece"] = former(direction, first["product"])
        row["named_piece"] = former(direction, first["product"], named=True)
        # LINE / CC 收单同一张票：先问按哪个单位，没答不入账
        printed = receive(direction, source, label, "ชิ้น", first["product"])
        answer(printed, "", only="item")
        due = [item["kind"] for item in card.items_of(intake.judged(frappe.get_doc(intake.DOCTYPE, printed)))]  # 卡上此刻要人答的
        row["asked_piece"] = [due, hand_in(direction, printed)]
        if direction == "purchase":  # 采购「修改」以前那张（行上是 ชิ้น）：说不清是不是同一个单位，也交给人改
            row["amended"] = former(direction, first["product"], first["name"])
        label = "Flow printed " + uuid.uuid4().hex[:6]
        made = unanswered(direction, label)["product"]
        row["printed"] = [hand_in(direction, receive(direction, source, label, "ชิ้น", made)), frappe.db.get_value("ERP Product", made, "unit")]
        out[direction + "/" + source] = row
till = refunded()
print(json.dumps({{"till": till, "company": company, "path": path, "backup": backup, "known": known, "intakes": intakes, "documents": documents,
                  "products": products, "open": opened, "rows": out}}, default=str, ensure_ascii=False))
""")


def cleanup(lab, manifest, params):
    for doctype in ("ERP Sales Document", "Purchase Document"):
        void_documents(lab, manifest["site"], [name for kind, name in params.get("documents") or [] if kind == doctype], doctype)
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import choices
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if backup and os.path.exists(backup):
    os.replace(backup, path)
for name in {params.get("intakes") or []!r}:
    if frappe.db.exists(intake.DOCTYPE, name) and frappe.db.get_value(intake.DOCTYPE, name, "status") == intake.READY:
        frappe.delete_doc(intake.DOCTYPE, name, ignore_permissions=True, force=True)
for row in frappe.get_all(choices.CHOICE, filters={{"company": {params.get("company")!r}}}, fields=["name", "subject"]):
    if {TAX!r} in (row.subject or "") or "own|unit|{params.get("known") or "-"}|" in (row.subject or ""):
        frappe.delete_doc(choices.CHOICE, row.name, ignore_permissions=True, force=True)
for name in {params.get("products") or []!r}:
    frappe.db.set_value("ERP Product", name, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    capture = ("window.__fgs=window.__fgs||[];if(!frappe.ui.FieldGroup.prototype.__cap){const o=frappe.ui.FieldGroup.prototype.make;"
               "frappe.ui.FieldGroup.prototype.make=function(){window.__fgs.push(this);return o.apply(this,arguments)};"
               "frappe.ui.FieldGroup.prototype.__cap=1;}")
    return [{"name": "编辑打开", "shot": True, "file": "1-edit", "js": JS + capture + f"""
frappe.set_route('pearnly-sales', 'line', {json.dumps(params['open'])});
const form=await until(()=>(window.__fgs||[]).find(f=>f.fields_dict&&f.fields_dict.unit&&f.fields_dict.product&&f.get_value('product')
  &&(f.wrapper.jquery?f.wrapper[0]:f.wrapper).isConnected), 30000);
if(!form) return {{error: 'no line'}};
await idle(); await sleep(1500);
return {{unit: form.get_value('unit')||'', shown: form.fields_dict.unit.$input?form.fields_dict.unit.$input.val():'', qty: Number(form.get_value('qty')||0)}};"""}]


def judge(params, results, camera_code=None):
    out = []
    for where, row in (params.get("rows") or {}).items():
        new, dozen, again, piece = row["new"], row["dozen"], row["again"], row["piece"]
        units = [asked for asked in row["dozen_asked"] if asked[0] == "unit"]
        out += [
            {"case": f"{where} 新物料没写单位：选的 กล่อง 带进写账件，ERP 物料与单据行也是它", "seen": [row["new_asked"], new],
             "ok": new.get("sent", [])[1:2] == ["กล"] and new.get("line", [""])[0] == "กล่อง" and new.get("item") == ["กล่อง", "กล่อง"]},
            {"case": f"{where} 已有物料、票面 โหล：问一次单位，不预选，选项是物料的单位与填换算", "seen": row["dozen_asked"],
             "ok": len(units) == 1 and not units[0][1] and units[0][2] == ["ชิ้น", "per", "factor"]},
            {"case": f"{where} 按箱记的物料、票面 24 ชิ้น：两个填换算都写明谁等于几个谁", "seen": row["boxed_names"],
             "ok": row["boxed_names"] == ["1 กล่อง = ? ชิ้น", "1 ชิ้น = ? กล่อง"]},
            {"case": f"{where} 答 1 กล่อง = 12 ชิ้น：单据行 24 ชิ้น，写账件 2 กล่อง @120，库存动 2，金额不变", "seen": row["boxed"],
             "ok": row["boxed"].get("sent") == ["กล่อง", None, None, "2"] and row["boxed"].get("price") == ["120.0000", "240.00"]
             and row["boxed"].get("line") == ["ชิ้น", 24.0] and [row["boxed"]["books"][0][0], row["boxed"]["books"][0][2]] == [24.0, 2.0]},
            {"case": f"{where} 25 ชิ้น 换成箱除不尽：不再问，写账停下，原因带行号、票面数与换成的数", "seen": [row["odd_asked"], row["odd"]],
             "ok": not [asked for asked in row["odd_asked"] if asked[0] == "unit"] and str(row["odd"].get("reason") or "").startswith("ERR_EXPRESS_LINE_QTY_UNIT:1|25|ชิ้น|2.083333|กล่อง|Flow boxed")
             and row["odd"].get("sent") == [None, None, None, None]},
            {"case": f"{where} 答 1 ชิ้น = 1 กล่อง：写账件 2 กล่อง，不再问第二遍", "seen": row["one"],
             "ok": row["one"].get("sent") == ["กล่อง", None, None, "2.00"] and not str(row["one"].get("reason") or "").startswith("ERR_") and row["one"]["books"][0][2] == 2.0},
            {"case": f"{where} 18 ชิ้น、1 กล่อง = 16 ชิ้น：ERP 库存与写账件同是 1.125 กล่อง", "seen": row["third"],
             "ok": row["third"].get("sent") == ["กล่อง", None, None, "1.125"] and row["third"]["books"][0][2] == 1.125},
            {"case": f"{where} 20 ชิ้น、1 กล่อง = 32 ชิ้น：ERP 库存与写账件同是 0.625 กล่อง", "seen": row["fine"],
             "ok": row["fine"].get("sent") == ["กล่อง", None, None, "0.625"] and row["fine"]["books"][0][2] == 0.625},
            {"case": f"{where} 填换算 12：单据行仍是 2 โหล，写账件 24 ชิ้น，库存动 24", "seen": dozen,
             "ok": dozen.get("sent") == ["ชิ้น", None, None, "24"] and dozen.get("line") == ["โหล", 2.0] and dozen.get("moved") == 24.0},
            {"case": f"{where} 写账件的单价跟着换、行金额不变", "seen": dozen.get("price"), "ok": dozen.get("price") == ["0.8333", "20.00"]},
            {"case": f"{where} 同一件同一单位再来一张：不再问，照填过的写", "seen": [row["again_asked"], again],
             "ok": not [asked for asked in row["again_asked"] if asked[0] == "unit"] and again.get("sent") == dozen.get("sent")},
            {"case": f"{where} 过账后删了记住的换算，再准备写账仍是 12", "seen": row["late"], "ok": row["late"] == ["โหล", "12.00"]},
            {"case": f"{where} 选按 ชิ้น 记：写账件 2 ชิ้น，库存动 2", "seen": piece,
             "ok": piece.get("sent") == ["ชิ้น", None, None, "2.00"] and piece.get("moved") == 2.0},
            {"case": f"{where} 没答就交：不入账", "seen": row["silent"],
             "ok": row["silent"].get("needed") == ["unit"] or "โหล" in str(row["silent"].get("refused") or "")},
            {"case": f"{where} 票面没写、没人选过的单位：不入账本，行上留空", "seen": row["blank"], "ok": all(
                one.get("line", ["-"])[0] == "" for one in row["blank"][:2]) and row["blank"][2][0].startswith("choice_needed") and row["blank"][2][1:] == ["", ""]},
            {"case": f"{where} 旧单行上抄了默认单位：照样当没写，不拿它写账", "seen": row["old"], "ok": row["old"][0].startswith("choice_needed") and row["old"][1:] == ["", ""]},
            {"case": f"{where} 一张单选了单位：只改这张单的行，另一张的行不动、写账件用选的", "seen": row["adopted"],
             "ok": row["adopted"][0] == "กล่อง" and row["adopted"][1] == "" and row["adopted"][2] in ("กล่อง", "กล")},
            {"case": f"{where} 写回单位还没提交时，别人交另一张单不等、不报错", "seen": row["waited"],
             "ok": bool(row["waited"].get("name")) and not row["waited"].get("error")},
            {"case": f"{where} 另一张是抄了默认单位的旧单：写账件也用选的", "seen": row["old_after"], "ok": row["old_after"] in ("กล่อง", "กล")},
            {"case": f"{where} 选了 กล่อง 以后新单写 24 ชิ้น：说没有这个单位，不当成 24 กล่อง 动库存", "seen": row["new_piece"],
             "ok": "ชิ้น" in row["new_piece"][0] and row["new_piece"][1] == 0},
            {"case": f"{where} 网页识别的行（按品名认出这件物料）写 24 ชิ้น：同样被拒", "seen": row["named_piece"],
             "ok": "ชิ้น" in row["named_piece"][0] and row["named_piece"][1] == 0},
            {"case": f"{where} 收单票面印着 ชิ้น：先问单位，没答不入账", "seen": row["asked_piece"],
             "ok": "unit" in row["asked_piece"][0] and (row["asked_piece"][1].get("needed") == ["unit"] or "ชิ้น" in str(row["asked_piece"][1].get("refused") or ""))},
            *([{"case": f"{where} 采购「修改」以前那张、仍写 ชิ้น：被拒，原单与库存都不动", "seen": row["amended"],
                "ok": "ชิ้น" in row["amended"][0] and row["amended"][1] == 0}]
              if "amended" in row else []),
            {"case": f"{where} 票面真印了 ชิ้น：照写，物料记下来", "seen": row["printed"],
             "ok": row["printed"][0].get("line", [""])[0] == "ชิ้น" and row["printed"][0].get("sent", [""])[0] == "ชิ้น" and row["printed"][1] == "ชิ้น"},
        ]
        for factor, qty, price in (("2.5", 5.0, "4.0000"), ("7", 14.0, "1.4286"), ("0.5", 1.0, "20.0000"), ("0.3333", 0.6666, "30.0030")):
            got = row["x" + factor]
            cost = [20.0] if where.startswith("purchase") else [got.get("books", [[0, 0, 0, 0]])[0][3]]
            out += [{"case": f"{where} 换算 {factor}：数量 × 系数、单价跟着换，行金额、税与合计一分不差，库存按换算后动", "seen": got,
                     "ok": float((got.get("sent") or [0, 0, 0, 0])[3] or 0) == qty and got.get("price") == [price, "20.00"]
                     and [got.get("vat"), got.get("total")] == [1.4, 21.4] and got.get("books") == [[2.0, float(factor), qty, *cost]]}]
    till = params.get("till") or ["", "", ""]
    out.append({"case": "收银：选单位以前卖的 3 ชิ้น 退回来正好 3 个，新卖一张 ชิ้น 被拒", "seen": till,
                "ok": till[0] == -3.0 and till[1] == 0.0 and "ชิ้น" in str(till[2])})
    shown = next((r.get("value") or {} for r in results if r.get("step") == "编辑打开"), {})
    out.append({"case": "没答的那张「编辑」打开：单位格仍是票面的 โหล", "seen": shown,
                "ok": shown.get("unit") == "โหล" and shown.get("shown") == "โหล" and shown.get("qty") == 2})
    return out


def verify(lab, manifest, params, camera_code=None):
    return []  # 入账与写账任务在 prepare 里做、judge 里核；页面只打开不提交
