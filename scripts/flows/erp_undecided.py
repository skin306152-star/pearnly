"""流程用例：ERP 收单上程序定不了的事，写入前交给人；人确认的现 / 赊、税额、客户就是写账件里的（12-23）。

造数据（只用 new 数据集，公司接了 Express；账套资料里一家客户、一家供应商、一个现金客户，编造）：
1. 页面：CC 放进来的采购完整税票没读到买方，点「编辑」打开 → 弹「未读到买方…」、没有预选；选「抵扣」→ 勾上 Tax Invoice、去掉「不可抵扣的
   进项税」那一行；提交 → 写账件税额 7。
2. 服务端（CC 引导、LINE 出卡前、代录开始前同一份判定）：缺买方答「记费用」→ 税 0，同一家下一张照样问；缺客户的税票没选提交不了，选「散客」
   → 记到账套的现金客户，选客户 → 记到它；收据没有客户 → 不问、记到账套的现金客户、不新建；账套里有两个现金客户 → 问一次就记住，缺客户的
   税票直接列这两个、点一个就完；一个都没有 → 不问，写「เงินสด」（用户 12-28）。
3. 六种付款写法（经识别转换）× 采购 / 销售：认得准的照票面，认不准的留着问，写账件单据类型与单据一致。
4. 排队后点已付 / 撤销：写账件跟着变；电脑领走了的不变。
cleanup 还原账套资料、作废单、删答案。不连 Express、不调模型。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_purchase_due_date import CAPTURE  # noqa: E402
from erp_lib import JS, void_documents  # noqa: E402
from written_check_lib import same  # noqa: E402

TITLE = "ERP 收单上程序定不了的（缺买方、缺客户、认不准的付款）写入前问人；人确认的现赊、税额、客户与写账件一致，收付款变了写账件跟着变"
USER = "admin@erp.regression"
TAX = "0105561000097"  # 编造，过校验位
PAY = {"unpaid": "credit", "ไม่ใช่เงินสด": None, "[ ] cash [x] transfer": "cash", "□ เงินสด □ เช็ค □ โอน": None,
       "☑ เงินสด ☐ เครดิต": "cash", "card": "cash"}
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def prepare(lab, manifest):
    tag, company = uuid.uuid4().hex[:6], manifest["company"]
    return lab.python(manifest["site"], f"""
import base64, hashlib, os, uuid
from pearnly_core.cc_desktop import jobs
from pearnly_core.express_rules.push import choices as rules
from pearnly_core.write_precheck import contracts as card
from pearnly_erp_portal.express import book_match, choices, facts, operator, precheck, push, target
from pearnly_erp_portal.integrations import intake
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import entry as buy, recognition
from pearnly_erp_portal.recognition import claude
from pearnly_erp_portal.sales import entry as sell
frappe.set_user({USER!r})
company = {company!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key); backup = path + ".flow-{tag}"
if os.path.exists(path): os.replace(path, backup)
CASH = {{"code": "CASH-1", "name": "เงินสด", "tax_id": "", "branch": ""}}
def book(*extra):
    facts.save(key, {{"version": 2, "customers": [{{"code": "C-UD", "name": "Flow undecided", "tax_id": {TAX!r}, "branch": "00000", "cash": "0"}}, *extra],
        "suppliers": [{{"code": "S-UD", "name": "Flow undecided", "tax_id": {TAX!r}, "branch": "00000"}}], "departments": [], "products": [],
        "facts": {{"accounts": [{{"code": c, "name": c, "type": c[0]}} for c in ("11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00",
                       "11-03-01-00", "21-04-01-00", "51-03-00-00", "21-01-01-00", "11-06-01-00")],
                  "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00", "fallback_acc": "51-03-00-00",
                              "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
                  "catalog": {{"isacc_candidates": [], "fingerprint": {{"stock_master_count": 0}}}}}}}})
book(CASH)
customer = frappe.get_doc({{"doctype": "ERP Customer", "customer_name": "Flow undecided", "tax_id": {TAX!r}, "branch_type": "hq", "is_active": 1,
    "party_type": "company", "express_company": company, "express_code": "C-UD"}}).insert(ignore_permissions=True).name
supplier = frappe.get_doc({{"doctype": "ERP Supplier", "supplier_name": "Flow undecided", "tax_id": {TAX!r}, "branch_type": "head_office",
    "is_active": 1, "express_company": company, "express_code": "S-UD"}}).insert(ignore_permissions=True).name
def forget():
    for r in frappe.get_all(choices.CHOICE, filters={{"company": company}}, fields=["name", "subject"]):
        if {TAX!r} in (r.subject or "") or "walkin" in (r.subject or ""): frappe.delete_doc(choices.CHOICE, r.name, ignore_permissions=True, force=True)
    choices.remember(company, "account", rules.item_subject("purchase", {TAX!r}, "Flow undecided", "Flow service"), "51-03-00-00", "Flow service", book=book_match.answer_key(company))
    choices.remember(company, "account", rules.item_subject("purchase", {TAX!r}, "Flow undecided", recognition._vat_line_name()), "51-03-00-00", "VAT", book=book_match.answer_key(company))
    frappe.db.commit()
forget()
DT = {{"purchase": "Purchase Document", "sales": "ERP Sales Document"}}
documents, intakes = [], []
from pearnly_core.tax_documents.amounts import valid_tax_id
OWN = frappe.db.get_value("ERP Company", company, "tax_id") or ""
OWN = OWN if valid_tax_id(OWN) else "0994000777001"
def receive(direction, source="cc", **kw):
    t = uuid.uuid4().hex[:8]
    file = frappe.get_doc({{"doctype": "File", "file_name": "ud-%s.png" % t, "is_private": 1, "content": base64.b64decode({PIXEL!r})}}).insert(ignore_permissions=True)
    them = ({{"buyer_name": "Flow undecided", "buyer_tax_id": {TAX!r}, "party_type": "company", "doc_kind": "receipt", "vat_rate": 7}} if direction == "sales"
            else {{"supplier_name": "Flow undecided", "supplier_tax_id": {TAX!r}, "doc_kind": "purchase_invoice", "doc_no": "UD-" + t,
                  "buyer_name": "Us", "buyer_tax_id": OWN}})
    result = {{"doc_date": frappe.utils.nowdate(), "document_type": "tax_invoice", "has_vat": True, "read_has_vat": True, "price_mode": "exclusive",
              "price_includes_vat": 0, "printed": {{"subtotal": "100", "vat": "7", "total": "107"}}, **them,
              "lines": [{{"item_type": "service", "description": "Flow service", "qty": 1, "unit_price": 100, "vat_rate": 7}}], **kw}}
    if direction == "purchase": recognition._finish(result); result = recognition._against_own(result, OWN)
    chosen = {{"lines": [{{"item_type": "service", "product": None, "new": False, "decided": True}} for _row in result["lines"]]}}
    n = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": direction, "sent_by": {USER!r}, "language": "en", "media_type": "image",
        "company": company, "party": "@doc", "source": source, "session_id": "flow-{tag}", "is_paid": 1, "payment_method": "cash", "source_file": file.file_url,
        "source_file_name": file.name, "file_hash": hashlib.sha256(t.encode()).hexdigest(), "received_at": frappe.utils.now(),
        "line_choices": json.dumps(chosen), "result": json.dumps(result, ensure_ascii=False, default=str)}}).insert(ignore_permissions=True).name
    intakes.append(n); frappe.db.commit(); return n
def items(n): return card.items_of(intake.judged(frappe.get_doc(intake.DOCTYPE, n)))
def asked(n): return [[i["kind"], i.get("value") or "", i.get("source") or ""] for i in items(n)]
def say(n, **values):
    rows = [{{"kind": i["kind"], "subject": i["subject"], "value": values[i["kind"]], "label": i.get("label") or ""}} for i in items(n) if i["kind"] in values]
    precheck.remember(company, {{precheck.INTAKE_PREFIX + ":" + n: rows}}); frappe.db.commit()
def job(direction, name):
    try: push.send(DT[direction], name); frappe.db.commit()
    except Exception as e: frappe.db.rollback(); frappe.clear_messages(); return {{"stop": str(e)[:200]}}
    return now(direction, name)
def now(direction, name):
    row = frappe.db.get_value(DT[direction], name, ["ledger_state", "ledger_reason", "ledger_job", "payment_status", "vat_amount"], as_dict=True)
    p = json.loads(frappe.db.get_value(jobs.JOB, row.ledger_job, "payload") or "{{}}") if row.ledger_job else {{}}
    side = p.get("customer") or p.get("supplier") or {{}}
    return {{"stop": "" if p else str(row.ledger_reason or row.ledger_state), "doctype": p.get("doctype"), "vat": p.get("vat_amount"), "total": p.get("total_amount"), "party": side.get("code"),
            "new": bool(side.get("customer_new")), "unit": row.payment_status, "unit_vat": str(row.vat_amount)}}
def submit(direction, n):
    try:
        if not operator.settle_payment(company, n): frappe.db.commit(); return {{"stop": "payment"}}
        frappe.db.commit(); made = intake.submit_chat(n); frappe.db.commit()
    except Exception as e: frappe.db.rollback(); frappe.clear_messages(); return {{"stop": str(e)[:200]}}
    documents.append([DT[direction], made["name"]]); return {{**job(direction, made["name"]), "name": made["name"]}}
out, NONE = {{}}, {{"buyer_name": "", "buyer_tax_id": ""}}
# 缺买方
a, b = receive("purchase", **NONE), receive("purchase", **NONE)
out["buy_asked"] = asked(a); say(a, vat="expense", payment="credit"); out["buy_expense"] = submit("purchase", a); out["buy_next"] = asked(b)
say(b, vat="claim"); out["buy_claim"] = submit("purchase", b)
c = receive("purchase"); out["buy_read"] = [asked(c), submit("purchase", c)]
# 买方是别家公司（D-52）：问这一张
OTHER = {{"buyer_name": "Other company", "buyer_tax_id": "0105561000071"}}
o1, o2 = receive("purchase", **OTHER), receive("purchase", **OTHER)
out["other"] = [asked(o1), (say(o1, vat="claim", payment="credit"), submit("purchase", o1))[1], asked(o2), (say(o2, vat="expense"), submit("purchase", o2))[1]]
# 票上没写付款（用户 12-23 都不预选）：不答不写；答过一次这家不再问
forget(); u1, u2 = receive("purchase"), receive("purchase")
out["unwritten"] = [asked(u1), submit("purchase", u1)]; say(u1, payment="credit"); out["unwritten"] += [submit("purchase", u1), asked(u2), submit("purchase", u2)]
forget(); s1, s2 = receive("sales"), receive("sales"); out["unwritten_sales"] = [asked(s1), submit("sales", s1)]; say(s1, payment="cash")
out["unwritten_sales"] += [submit("sales", s1), asked(s2), submit("sales", s2)]
forget()
out["open"] = receive("purchase", **NONE)
# 缺客户
d = receive("sales", **NONE); out["sell_asked"] = asked(d); say(d, payment="credit"); out["sell_unanswered"] = submit("sales", d)
say(d, party="@any"); out["sell_walk_in"] = submit("sales", d)
e = receive("sales", **NONE); say(e, party=customer, payment="credit"); out["sell_customer"] = submit("sales", e)
f = receive("sales", document_type="receipt", **NONE); out["receipt_asked"] = asked(f); out["receipt"] = submit("sales", f)
book(CASH, {{**CASH, "code": "CASH-2", "name": "ขายสด"}})
g = receive("sales", document_type="receipt", **NONE); say(g, payment="cash"); first = submit("sales", g)
question = json.loads(frappe.db.get_value(DT["sales"], first.get("name"), "ledger_needed") or "[]") if first.get("name") else []
out["two_walk_in"] = [first, [[q["kind"], len(q.get("options") or [])] for q in question]]
if question:
    choices.remember(company, "party", question[0]["subject"], "CASH-2", "", book=book_match.answer_key(company)); frappe.db.commit()
    out["two_walk_in"] += [job("sales", first["name"])]
    h = receive("sales", document_type="receipt", **NONE); say(h, payment="cash"); out["two_walk_in"].append(submit("sales", h))
# 有两个现金客户，缺客户的税票：直接列这两个、没有「散客」；点一个就写得下去、不再问，之后的收据也照它；点普通客户不记
forget(); k1, k2 = receive("sales", **NONE), receive("sales", **NONE)
offered = lambda n: [[r["code"] for r in i.get("options") or []] for i in items(n) if i["kind"] == "party"]
out["one_tap"] = [offered(k1)]; say(k1, party=customer, payment="credit"); out["one_tap"] += [submit("sales", k1), offered(k2)]
say(k2, party="@any:CASH-2", payment="credit"); out["one_tap"] += [submit("sales", k2)]
r = receive("sales", document_type="receipt", **NONE); out["one_tap"] += [submit("sales", r), offered(receive("sales", **NONE))]
# 同一张卡上两张票点了不同的现金客户：各写各的，按账套记住的是先点的
forget(); m1, m2 = receive("sales", **NONE), receive("sales", **NONE)
rows = lambda n, code: [{{"kind": i["kind"], "subject": i["subject"], "value": code if i["kind"] == "party" else "credit", "label": ""}} for i in items(n)]
precheck.remember(company, {{precheck.INTAKE_PREFIX + ":" + m1: rows(m1, "@any:CASH-1"), precheck.INTAKE_PREFIX + ":" + m2: rows(m2, "@any:CASH-2")}}); frappe.db.commit()
r = receive("sales", document_type="receipt", **NONE); out["two_on_a_card"] = [submit("sales", n) for n in (m1, m2, r)]
# 记住的是 CASH-1；另一张点 CASH-2 后从网页编辑页提交（客户没动）：写 CASH-2，编辑页客户栏里就是它
k3 = receive("sales", **NONE); forget(); choices.remember(company, "party", f"sales|walkin|{{key}}", "CASH-1", "", book=book_match.answer_key(company)); frappe.db.commit()
say(k3, party="@any", payment="credit"); k4 = receive("sales", **NONE); forget()
say(k4, party="@any:CASH-2", payment="credit"); choices.remember(company, "party", f"sales|walkin|{{key}}", "CASH-1", "", book=book_match.answer_key(company)); frappe.db.commit()
page = intake.build_payload(frappe.get_doc(intake.DOCTYPE, k4)); made = intake.submit(k4, page, pick_party=True); frappe.db.commit()
documents.append([DT["sales"], made["name"]]); out["edit_page"] = [submit("sales", k3), frappe.db.get_value("ERP Customer", page.get("customer"), "express_code"), job("sales", made["name"])]
# 同一张卡上：税票点 CASH-1，收据明确答「散客记到」CASH-2：两样都收得下，按账套记住的是明确答的
forget(); q1, q2 = receive("sales", **NONE), receive("sales", document_type="receipt", **NONE)
rows = lambda n, code: [{{"kind": i["kind"], "subject": i["subject"], "value": code if i["kind"] == "party" else "credit", "label": ""}} for i in items(n) if i["kind"] in ("party", "payment") and not i.get("value")]
try:
    precheck.remember(company, {{precheck.INTAKE_PREFIX + ":" + q1: rows(q1, "@any:CASH-1"), precheck.INTAKE_PREFIX + ":" + q2: rows(q2, "CASH-2")}}); frappe.db.commit()
    out["mixed_card"] = [submit("sales", q1), submit("sales", q2), choices.chosen(company, "party", f"sales|walkin|{{key}}", book_match.answer_key(company))]
except Exception as e: frappe.db.rollback(); frappe.clear_messages(); out["mixed_card"] = [str(e)[:300]]
# 散客单上写的名字就是账套里的一个客户（泰文站的「ลูกค้าทั่วไป」）：散客本来就记到它，不列现金客户；ERP 里也有这个客户档
general = intake._fallback_name("sales"); forget(); book(CASH, {{**CASH, "code": "CASH-2", "name": "ขายสด"}}, {{**CASH, "code": "GEN-9", "name": general}})
twin = frappe.get_doc({{"doctype": "ERP Customer", "customer_name": general, "party_type": "person", "is_active": 1, "express_company": company, "express_code": "GEN-9"}}).insert(ignore_permissions=True).name
x1 = receive("sales", **NONE); codes = offered(x1); say(x1, party=codes[0][-1], payment="credit"); out["general"] = [general, codes, submit("sales", x1)]
frappe.delete_doc("ERP Customer", twin, ignore_permissions=True, force=True) if not frappe.db.exists(DT["sales"], {{"customer": twin}}) else frappe.db.set_value("ERP Customer", twin, {{"is_active": 0, "express_code": None}})
frappe.db.commit()
# 一个现金客户都没有：不问，写「เงินสด」（电脑端没有就建）
forget(); book(); z = receive("sales", document_type="receipt", **NONE); out["no_cash_customer"] = [asked(z), submit("sales", z)]
z = receive("sales", **NONE); say(z, party="@any", payment="credit"); out["no_cash_customer"] += [submit("sales", z)]
# 拿不准有没有（用户 12-28）：以前的现销记在一个普通客户上 → 问一次，它排第一、只标推荐；旧版 CC 没报现销张数 → 问、不推荐
hinted = lambda i: [i.get("value") or "", [[r["code"], bool(r.get("hint")), bool(r.get("note"))] for r in i.get("options") or []][:1]]
out["unsure"] = []
for extra in ({{"cash": "12"}}, {{}}):
    forget(); book({{"code": "U-1", "name": "Usual", "tax_id": "", "branch": "", **extra}})
    if not extra: facts.save(key, {{**facts.load(key), "customers": [{{k: v for k, v in row.items() if k != "cash"}} for row in facts.load(key)["customers"]]}})
    n = receive("sales", document_type="receipt", **NONE); say(n, payment="cash"); made = submit("sales", n); doc_id = precheck.doc_id_of(DT["sales"], made["name"])
    found = [i for i in card.items_of(card.merge(precheck.check(company, [doc_id])["documents"])) if i["kind"] == "party"]
    out["unsure"].append([made.get("party"), [hinted(i) for i in found]])
    precheck.remember(company, {{doc_id: [{{"kind": "party", "subject": found[0]["subject"], "value": "U-1", "label": ""}}]}}); frappe.db.commit()
    out["unsure"][-1].append(job("sales", made["name"]).get("party"))
# 客户很多、只有一个名称像现金客户的：题走搜索，排最前，搜得到标准的现金客户、没有「新建」；经真的作答接口记下，照它写
forget(); book(*[{{"code": "B-%03d" % i, "name": "Big %d" % i, "tax_id": "", "branch": "", "cash": "5" if i == 7 else "0"}} for i in range(30)], {{"code": "Z-1", "name": "เงินสดหน้าร้าน", "tax_id": "", "branch": ""}})
w = receive("sales", document_type="receipt", **NONE); say(w, payment="cash"); wide = submit("sales", w); doc_id = precheck.doc_id_of(DT["sales"], wide["name"])
party = next((i for i in card.items_of(card.merge(precheck.check(company, [doc_id])["documents"])) if i["kind"] == "party"), {{}})
rows = precheck.search(company, doc_id, party.get("search") or "parties", "เงินสด", 0, 20)["options"]
allrows = precheck.search(company, doc_id, party.get("search") or "parties", "", 0, 50)["options"]
precheck.remember(company, {{doc_id: [{{"kind": "party", "subject": party.get("subject"), "value": "เงินสด", "label": ""}}]}}); frappe.db.commit()
out["wide"] = [party.get("search"), sorted(r["code"] for r in rows), [r["code"] for r in allrows][:1], "__new__" in [r["code"] for r in allrows], job("sales", wide["name"]), hinted(party)]
forget(); book(CASH)
# 只读到税号、没读到名字：认得出的照挂，认不出的问
out["tax_only"] = [asked(receive("sales", buyer_name="")), asked(receive("sales", buyer_name="", buyer_tax_id="0105546015062"))]
# 付款写法：经识别转换
out["pay"] = {{}}
for direction in ("purchase", "sales"):
    for text in {list(PAY)!r}:
        forget()
        raw = claude.to_raw({{"doc_kind": "tax_invoice"}}, {{"payment_method": text, "date": frappe.utils.nowdate(), "seller_tax": {TAX!r}, "buyer_tax": "0994000777001", "lines": []}}, direction)
        n = receive(direction, **({{"printed_payment": raw["printed_payment"]}} if raw.get("printed_payment") else {{}}))
        q = [i for i in asked(n) if i[0] == "payment"]
        if q and q[0][2] not in ("face", "remembered"): say(n, payment="cash")
        out["pay"][direction + "|" + text] = [q, submit(direction, n)]
# 排队后收付款
out["paid_later"] = {{}}
for direction, m in (("purchase", buy), ("sales", sell)):
    forget(); n = receive(direction); say(n, payment="credit"); first = submit(direction, n); name = first["name"]
    m.payment(name, paid=1, method="cash"); frappe.db.commit(); after = job(direction, name)
    m.payment(name, paid=0); frappe.db.commit(); back = job(direction, name)
    frappe.db.set_value(jobs.JOB, frappe.db.get_value(DT[direction], name, "ledger_job"), "status", "leased"); frappe.db.commit()
    m.payment(name, paid=1, method="cash"); frappe.db.commit(); taken = now(direction, name)
    frappe.db.set_value(jobs.JOB, frappe.db.get_value(DT[direction], name, "ledger_job"), "status", "queued"); m.payment(name, paid=0); frappe.db.commit()
    out["paid_later"][direction] = [first, after, back, taken]
forget()
claimed = frappe.get_all("ERP Customer", filters={{"express_company": company, "express_code": ["in", ["CASH-1", "CASH-2"]]}}, pluck="name")  # 点现金客户时认领出来的
print(json.dumps({{"intakes": intakes, "documents": documents, "masters": [["ERP Customer", customer], ["ERP Supplier", supplier], *[["ERP Customer", name] for name in claimed]], "company": company,
                  "path": path, "backup": backup, **out}}, default=str))
""")


def cleanup(lab, manifest, params):
    made = params.get("documents") or []
    extra = lab.python(manifest["site"], f"""
rows = frappe.get_all("ERP LINE Intake", filters={{"name": {params.get("open")!r}}}, pluck="purchase") if {params.get("open")!r} else []
print(json.dumps({{"rows": [row for row in rows if row]}}))
""")["rows"]
    for doctype in ("ERP Sales Document", "Purchase Document"):
        void_documents(lab, manifest["site"], [name for kind, name in made if kind == doctype] + (extra if doctype == "Purchase Document" else []), doctype)
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import book_match, choices
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if backup and os.path.exists(backup): os.replace(backup, path)
for name in {params.get("intakes") or []!r}:
    if frappe.db.exists(intake.DOCTYPE, name) and frappe.db.get_value(intake.DOCTYPE, name, "status") == intake.READY:
        frappe.delete_doc(intake.DOCTYPE, name, ignore_permissions=True, force=True)
for row in frappe.get_all(choices.CHOICE, filters={{"company": {params.get("company")!r}}}, fields=["name", "subject"]):
    if {TAX!r} in (row.subject or "") or "walkin" in (row.subject or ""): frappe.delete_doc(choices.CHOICE, row.name, ignore_permissions=True, force=True)
for doctype, name in {params.get("masters") or []!r}:
    if frappe.db.exists(doctype, name): frappe.db.set_value(doctype, name, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    return [{"name": "编辑打开", "shot": True, "file": "1-buyer", "js": JS + CAPTURE + f"""
frappe.set_route('pearnly-purchase', 'line', {json.dumps(params['open'])});
const d=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.choice&&cur_dialog, 30000);
if(!d) return {{error:'no question'}};
await sleep(400);
const seen={{title:d.title, before:d.get_value('choice')||'', options:(d.fields_dict.choice.df.options||[]).map(o=>o.value),
  fits:d.$wrapper.find('.modal-dialog')[0].getBoundingClientRect().right<=innerWidth+1}};
return seen;"""}, {"name": "答抵扣", "shot": True, "file": "2-claimed", "js": JS + """
const d=window.cur_dialog; if(!d||!d.display) return {error:'no question'};
await d.set_value('choice','claim'); d.get_primary_btn().click(); await until(()=>!d.display, 20000); await idle(); await sleep(1500);
const text=document.querySelector('.page-container:not([style*="display: none"])')?.innerText||'';
return {extra_line:text.includes('ภาษีซื้อที่ขอคืนไม่ได้')||[...document.querySelectorAll('input')].some(i=>i.value==='ภาษีซื้อที่ขอคืนไม่ได้'),
  ticked:[...document.querySelectorAll('[data-fieldname="has_vat"] input[type=checkbox]')].some(i=>i.checked)};"""}, {"name": "提交", "js": JS + """
// 这条收单的付款没人定过：付款一栏空着，选已付、现金才能提交（用户 12-23；空着被拦见流程 erp.web.payment）
const form=(window.__fgs||[]).filter(f=>f.fields_dict&&f.fields_dict.payment_choice&&vis(f.fields_dict.payment_choice.$wrapper[0])).pop();
const choose=async(key,value)=>{if(!form) return null; const was=form.get_value(key)||''; await form.set_value(key,value); await sleep(900); return was;};
const blank=[await choose('payment_choice','paid'), await choose('payment_method','cash')];
if(blank.some(v=>v!=='')) return {error:'payment was not left blank '+JSON.stringify(blank)};
const b=all('.page-head .primary-action, .page-head .btn-primary').find(e=>e.innerText.trim()===__('Submit')); if(!b) return {error:'no Submit'};
b.click(); const left=await until(()=>frappe.get_route()[1]!=='line', 40000); await idle(); await sleep(600);
return {went: frappe.get_route().join('/'), dialog: window.cur_dialog&&cur_dialog.display?cur_dialog.$wrapper.text().trim().slice(0,200):''};"""}]


def judge(params, results, camera_code=None):
    seen = {key: value for r in results if r.get("step") in ("编辑打开", "答抵扣") for key, value in (r.get("value") or {}).items()}
    p = params
    vat_asked = lambda rows: [row for row in rows if row[0] == "vat"]  # noqa: E731
    cases = [
        {"case": "编辑打开缺买方的收单：弹题、没有预选；选抵扣 → 勾上 Tax Invoice、没有「不可抵扣」那一行", "seen": seen,
         "ok": seen.get("before") == "" and {"claim", "expense"} <= set(seen.get("options") or []) and seen.get("fits") is True
         and seen.get("ticked") is True and seen.get("extra_line") is False},
        {"case": "缺买方：问、不预选；记费用 → 税 0；同一家下一张照样问；抵 → 税 7", "seen": [p["buy_asked"], p["buy_expense"], p["buy_next"], p["buy_claim"]],
         "ok": vat_asked(p["buy_asked"]) == [["vat", "", ""]] and same(p["buy_expense"], payment="credit", vat=0)
         and vat_asked(p["buy_next"]) == [["vat", "", ""]] and same(p["buy_claim"], payment="credit", vat=7)},
        {"case": "买方是别家公司：问、不预选；抵 → 税 7；下一张照样问；记费用 → 税 0", "seen": p["other"],
         "ok": vat_asked(p["other"][0]) == [["vat", "", ""]] and same(p["other"][1], payment="credit", vat=7)
         and vat_asked(p["other"][2]) == [["vat", "", ""]] and same(p["other"][3], payment="credit", vat=0)},
        {"case": "票上没写付款：问、不预选、不答不写；答过一次，同一家下一张不再问、照记住的写", "seen": p["unwritten"],
         "ok": ["payment", "", ""] in p["unwritten"][0] and bool(p["unwritten"][1].get("stop")) and same(p["unwritten"][2], payment="credit")
         and ["payment", "credit", "remembered"] in p["unwritten"][3] and same(p["unwritten"][4], payment="credit")},
        {"case": "销售税票没写付款：问、不预选、不答不写；答现金 → HS；同一家下一张不再问", "seen": p["unwritten_sales"],
         "ok": ["payment", "", ""] in p["unwritten_sales"][0] and bool(p["unwritten_sales"][1].get("stop")) and same(p["unwritten_sales"][2], payment="cash")
         and ["payment", "cash", "remembered"] in p["unwritten_sales"][3] and same(p["unwritten_sales"][4], payment="cash")},
        {"case": "读到买方的不问抵不抵", "seen": p["buy_read"], "ok": vat_asked(p["buy_read"][0]) == []},
        {"case": "缺客户的税票：问、不预选；没选提交不了；选散客 → 账套的现金客户", "seen": [p["sell_asked"], p["sell_unanswered"], p["sell_walk_in"]],
         "ok": ["party", "", ""] in p["sell_asked"] and bool(p["sell_unanswered"].get("stop"))
         and same(p["sell_walk_in"], payment="credit", vat=7, party="CASH-1") and p["sell_walk_in"].get("new") is False},
        {"case": "缺客户选了客户 → 写账件客户是它", "seen": p["sell_customer"], "ok": same(p["sell_customer"], payment="credit", party="C-UD")},
        {"case": "收据没有客户：不问客户、不问付款，直接现销（用户 12-23），不沿用上一张没读到客户的税票答的；记到账套的现金客户、不新建", "seen": [p["receipt_asked"], p["receipt"]],
         "ok": ["payment", "cash", "face"] in p["receipt_asked"] and not [row for row in p["receipt_asked"] if row[0] == "party"] and same(p["receipt"], payment="cash", party="CASH-1") and p["receipt"].get("new") is False},
        {"case": "账套里有两个现金客户：问一次、之后照用", "seen": p["two_walk_in"],
         "ok": len(p["two_walk_in"]) == 4 and p["two_walk_in"][1] == [["party", 3]] and all(row.get("party") == "CASH-2" for row in p["two_walk_in"][2:])},
        {"case": "有两个现金客户、税票没读到客户：直接列这两个；点普通客户只管这一张；点一个现金客户就写得下去，之后不再问记到哪个（用户 12-28）", "seen": p["one_tap"],
         "ok": p["one_tap"][0] == p["one_tap"][2] == [["@any:CASH-1", "@any:CASH-2"]] and same(p["one_tap"][1], party="C-UD") and same(p["one_tap"][3], party="CASH-2", payment="credit")
         and same(p["one_tap"][4], party="CASH-2", payment="cash") and p["one_tap"][5] == [["@any"]]},
        {"case": "同一张卡上两张票点了不同的现金客户：各写各的，之后的收据照先点的", "seen": p["two_on_a_card"],
         "ok": [row.get("party") for row in p["two_on_a_card"]] == ["CASH-1", "CASH-2", "CASH-1"]},
        {"case": "点了 CASH-2 再从网页编辑页提交：编辑页客户栏就是它，写的也是它，不按账套记住的 CASH-1；点「散客」的照记住的", "seen": p["edit_page"],
         "ok": p["edit_page"][0].get("party") == "CASH-1" and p["edit_page"][1] == "CASH-2" and p["edit_page"][2].get("party") == "CASH-2"},
        {"case": "同一张卡上税票点 CASH-1、收据明确答 CASH-2：都收得下，各写各的，按账套记住明确答的", "seen": p["mixed_card"],
         "ok": len(p["mixed_card"]) == 3 and [p["mixed_card"][0].get("party"), p["mixed_card"][1].get("party"), p["mixed_card"][2]] == ["CASH-1", "CASH-2", "CASH-2"]},
        {"case": "散客单上写的名字就是账套里的一个客户：只列「散客」，写到那个客户", "seen": p["general"],
         "ok": p["general"][1] == [["@any"]] and p["general"][2].get("party") == "GEN-9"},
        {"case": "一个现金客户都没有：收据不问、税票点「散客」也不再问，都写标准的「เงินสด」", "seen": p["no_cash_customer"],
         "ok": not [row for row in p["no_cash_customer"][0] if row[0] == "party"] and same(p["no_cash_customer"][1], party="เงินสด", payment="cash")
         and same(p["no_cash_customer"][2], party="เงินสด", payment="credit")},
        {"case": "客户很多、只有名称像的：不排最前，搜得到标准的现金客户、没有「新建」，答了照它写", "seen": p["wide"],
         "ok": p["wide"][0] == "customers_only" and p["wide"][1] == sorted(["Z-1", "เงินสด"]) and p["wide"][2] == ["B-000"] and p["wide"][3] is False
         and p["wide"][4].get("party") == "เงินสด" and p["wide"][5] == ["", [["B-007", True, True]]]},
        {"case": "拿不准有没有现金客户：问一次，现销最多的排第一、只标推荐不选中；没有历史只问；答了照写", "seen": p["unsure"],
         "ok": [row[1:] for row in p["unsure"]] == [[[["", [["U-1", True, True]]]], "U-1"], [[["", [["C-UD", False, False]]]], "U-1"]]},
        {"case": "只读到客户税号：认得出的不问，认不出的问客户", "seen": p["tax_only"],
         "ok": not [r for r in p["tax_only"][0] if r[0] == "party"] and ["party", "", ""] in p["tax_only"][1]},
    ]
    for key, (question, got) in p["pay"].items():
        want = PAY[key.split("|", 1)[1]]
        face = bool(question) and question[0][2] == "face"
        cases.append({"case": f"付款写法 {key}：{'问人' if want is None else '照票面 ' + want}，写账件与单据一致", "seen": [question, got],
                      "ok": face == (want is not None) and same(got, payment=want or "cash")
                      and got.get("unit") == ("paid" if (want or "cash") == "cash" else "unpaid")})
    for direction, (first, after, back, taken) in p["paid_later"].items():
        cases.append({"case": f"{direction}：排队后点已付 → 写账件变现；撤销 → 变赊；电脑领走了的不变", "seen": [first, after, back, taken],
                      "ok": same(first, payment="credit") and same(after, payment="cash") and same(back, payment="credit") and same(taken, payment="credit")})
    return cases


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.express import push
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
name = frappe.db.get_value(intake.DOCTYPE, {params["open"]!r}, "purchase")
if name:
    push.send("Purchase Document", name); frappe.db.commit()
row = frappe.db.get_value("Purchase Document", name, ["ledger_job", "ledger_reason", "payment_status", "vat_amount"], as_dict=True) if name else frappe._dict()
p = json.loads(frappe.db.get_value(jobs.JOB, row.ledger_job, "payload") or "{{}}") if row.get("ledger_job") else {{}}
print(json.dumps({{"name": name, "doctype": p.get("doctype"), "vat": p.get("vat_amount"), "unit": row.get("payment_status"), "unit_vat": str(row.get("vat_amount")),
                  "stop": "" if p else str(row.get("ledger_reason") or "not submitted")}}))
""")
    return [{"case": "页面选抵扣后提交 → 单据税额 7、已付，写账件现购、税额 7", "saved": got,
             "ok": same(got, payment="cash", vat=7) and got.get("unit") == "paid" and float(got.get("unit_vat") or 0) == 7}]
