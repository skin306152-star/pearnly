"""流程用例：Cowork 票上程序定不了的事，写入前交给人；人确认的现 / 赊、税额、客户就是写账件里的（12-23 用户：「程序无法100%决定的事，
在写入前一定要交给人」）。

造数据（产品自己的函数，合成账套目录，换成本流程自己的连接名、账套键与税号）：客户表里一家客户。识别好的票各一张：
1. 页面点「提交」——采购完整税票没读到买方：弹「未读到买方…」一题，没有预选；选「抵扣进项税」→ 写账件税额 7。
2. 页面点「提交」——销售完整税票没读到客户：弹「未读到客户…」；选那家客户 → 写账件客户是它、赊销。
3. 服务端逐入口（网页 / LINE / CC / 文件夹任务走的同一个准备函数）：缺买方答「记入费用」税 0，下一张同一家的照样问；读到买方的不问；
   收据、简易税票照旧按散客；六种付款写法 × 采购 / 销售；没人在场的停在「要人选」；LINE 卡与 CC 复核卡写的税额、付款与写账件相同；
   供应商记住赊、一张改成现金推出去，下一张没动过的仍是赊购（销售同）。
4. 同样的票推 MR.ERP：缺买方、缺客户停下；答了分到对的菜单；写明赊而没税号的不变成现销。
不连 Express / MR.ERP、不发 LINE、不调模型。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_mrerp_lib import CLEANUP as MRERP_CLEANUP, SEED as MRERP_SEED, SET as MRERP_SET  # noqa: E402
from cowork_operator_lib import BASE, CLEANUP, LABEL, TAX  # noqa: E402
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402
from written_check_lib import COWORK_WRITTEN, same  # noqa: E402

TITLE = "Cowork 票上程序定不了的（缺买方、缺客户、认不准的付款）写入前问人；人确认的现赊、税额、客户与写账件一致"
MY_LABEL, MY_TAX = "Flow undecided Express", "0994000777060"
SHOP, CLIENT = "0107561000013", "0105546015062"
EMPTY = {"buyer_name": "", "buyer_tax": "", "buyer_branch": ""}
# 付款栏的写法 → 应有的现 / 赊；None = 要问人
PAY = {"unpaid": "credit", "ไม่ใช่เงินสด": None, "[ ] cash [x] transfer": "cash", "□ เงินสด □ เช็ค □ โอน": None,
       "☑ เงินสด ☐ เครดิต": "cash", "card": "cash"}


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWUD").replace("flowop", "flowud").replace(TAX, MY_TAX))


HELP = COWORK_WRITTEN + f"""
from pearnly_core.assistant import guided
from pearnly_core.express_rules.push import choices as rules
from pearnly_cowork.assistant import guide_documents, precheck_source
from pearnly_cowork.line import cards
def ticket(kind, extra, connection=None, key="FLOWUD", target="express", tax={SHOP!r}):
    me, them = ("Flow Operator Co", {MY_TAX!r}), (("Flow shop", tax) if kind == "purchase" else ("Flow client", {CLIENT!r}))
    s, b = (them, me) if kind == "purchase" else (me, them)
    f = {{"direction": kind, "seller_name": s[0], "seller_tax": s[1], "seller_branch": "00000", "buyer_name": b[0], "buyer_tax": b[1],
         "buyer_branch": "00000", "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01", "document_type": "tax_invoice",
         "invoice_number": "UD-" + uuid4().hex[:8], **extra}}
    pages = [{{"page_index": 1, "fields": f}}]
    n = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)["name"]
    storage.set_push_targets([n], connection or conn["name"], key, target)
    frappe.db.commit()
    return n
def asked(n, connection=None, key="FLOWUD"):
    needed = application.choices_view(n, connection or conn["name"], key).get("needed") or []
    frappe.db.rollback()
    return needed
def say(n, kind, value, connection=None, key="FLOWUD"):
    found = [q for q in asked(n, connection, key) if q["kind"] == kind]
    if not found: return False
    application.save_choices(n, connection or conn["name"], key, json.dumps([{{"kind": kind, "subject": q["subject"], "value": value, "label": q.get("label") or ""}} for q in found]))
    frappe.db.commit()
    return True
def push(n, connection=None, key="FLOWUD", **kw):
    doc, c = storage.read(n), connection or conn["name"]
    row = application.prepare(n, c, uuid4().hex, doc.record_version, connections.detail(c)["revision"], key, **kw)
    frappe.db.commit()
    return written(row)
def kinds(rows): return [[q["kind"], (q.get("preselect") or {{}}).get("value") or q.get("current") or ""] for q in rows]
"""


def prepare(lab, manifest):
    site = manifest["site"]
    out = lab.python(site, _mine(CLEANUP + BASE) + HELP + f"""
row = frappe.get_doc("Cowork ERP Connection", conn["name"])
def book(*cash):
    pool.put_facts(row, "flowud", {{"reported_customers": [{{"code": "C-1", "name": "Flow client", "tax_id": {CLIENT!r}, "branch": "00000", "cash": "0"}}, *cash],
        "reported_suppliers": [], "reported_products": [], "reported_departments": [],
        "reported_accounts": [{{"code": c, "name": c}} for c in ("A", "V", "P", "S", "O", "R", "5300")]}}, device="lab", routine=False,
        now=frappe.utils.now_datetime())
    frappe.db.commit()
book()
out = {{"connection": conn["name"]}}
def account(n):
    application.save_choices(n, conn["name"], "FLOWUD", json.dumps([{{"kind": "account", "subject": "purchase|" + {SHOP!r}, "value": "5300", "label": ""}}])); frappe.db.commit()
one = ticket("sales", {{}})  # 收入科目记过（CC 里没记过要先问），不是这里要看的
application.save_choices(one, conn["name"], "FLOWUD", json.dumps([{{"kind": "account", "subject": rules.REVENUE_SUBJECT, "value": "S", "label": ""}}])); frappe.db.commit()
credit, empty = {{"posting_payment_manual": "credit"}}, {EMPTY!r}
out["web_buy"] = ticket("purchase", {{**empty, **credit}}); account(out["web_buy"])
out["web_sell"] = ticket("sales", {{**empty, **credit}})
# 缺买方：答记费用；同一家下一张照样问；读到买方的不问
a, b, c = ticket("purchase", {{**empty, **credit}}), ticket("purchase", {{**empty, **credit}}), ticket("purchase", credit)
out["buy_asked"] = kinds(asked(a))
out["buy_unattended"] = push(ticket("purchase", {{**empty, **credit}}), fixed={{"vat": "claim"}}, unattended=True)
say(a, "vat", "expense"); out["buy_expense"], out["buy_next"], out["buy_read"] = push(a), kinds(asked(b)), [kinds(asked(c)), push(c)]
# 买方是别家公司（D-52）：问这一张；本公司的分店不问
other = {{"buyer_name": "Other company", "buyer_tax": "0105561000071", **credit}}
x, y, z = ticket("purchase", other), ticket("purchase", other), ticket("purchase", {{**credit, "buyer_branch": "00003", "buyer_name": "Former name"}})
out["other"] = [kinds(asked(x)), push(ticket("purchase", other), fixed={{"vat": "claim"}}, unattended=True)]
say(x, "vat", "claim"); out["other"] += [push(x), kinds(asked(y))]
say(y, "vat", "expense"); out["other"] += [push(y), kinds(asked(z))]
# 票上没写付款（用户 12-23：税票都不预选、销售和采购一样问）：网页弹窗 / LINE 与待处理 / CC 引导 / 没人在场，采购与销售逐格
out["unwritten"] = {{}}
def shown(n):
    rows = [i.get("value") or "" for i in precheck_source.document(n)["items"] if i["kind"] == "payment"]; frappe.db.rollback(); return rows
for kind in ("purchase", "sales"):
    tax = "0105561000098"
    def blank(**more): return ticket(kind, more, tax=tax)
    if kind == "purchase": application.save_choices(blank(), conn["name"], "FLOWUD", json.dumps([{{"kind": "account", "subject": "purchase|" + tax, "value": "5300", "label": ""}}])); frappe.db.commit()
    n = blank(); cell = {{"web": [q[1] for q in kinds(asked(n)) if q[0] == "payment"], "line": shown(n), "task": push(blank(), fixed={{}}, unattended=True)}}
    with guided.within("flow-undecided"): cell["cc"] = shown(n)
    due = blank(due_date=str(frappe.utils.add_days(period + "-01", 30))); cell["due"] = [q[1] for q in kinds(asked(due)) if q[0] == "payment"]
    for answer in ("cash", "credit"):
        say(n, "payment", answer); cell[answer] = [push(n), [q for q in kinds(asked(blank())) if q[0] == "payment"], push(blank(), fixed={{}}, unattended=True)]
        frappe.db.delete("Cowork Express Choice", {{"connection": conn["name"], "kind": "payment"}}); frappe.db.commit(); n = blank()
    r = blank(document_type="receipt"); cell["receipt"] = [[q[1] for q in kinds(asked(r)) if q[0] == "payment"], shown(r), push(blank(document_type="receipt"), fixed={{}}, unattended=True)]
    out["unwritten"][kind] = cell
frappe.local.lang = "en"
def texts(x):
    if isinstance(x, dict):
        return ([x["text"]] if x.get("type") == "text" and isinstance(x.get("text"), str) else []) + [t for v in x.values() for t in texts(v)]
    return [t for v in x for t in texts(v)] if isinstance(x, list) else []
def line_card(n):
    # 出卡前那一次判定带来的（`line.ask._final`）与卡上写的
    from pearnly_cowork.line import ask
    found = texts(ask._card({{"name": n, "card": {{"target": "Express"}}}})); frappe.db.rollback()
    return {{k: found[found.index(k) + 1] for k in ("VAT", "Payment method") if k in found}}
def cc_face(n, business):
    face = guide_documents.review({{"business": business}}, [n])["rows"][0]["face"]; frappe.db.rollback(); return face["vat"]
d = ticket("purchase", {{**empty, **credit}}); out["cards_before"] = [cc_face(d, "purchase")]
say(d, "vat", "expense"); out["cards"] = [line_card(d), cc_face(d, "purchase"), push(d)]
# 缺客户
e = ticket("sales", {{**empty, **credit}}); out["sell_asked"] = kinds(asked(e)); out["sell_unattended"] = push(ticket("sales", {{**empty, **credit}}), fixed={{}}, unattended=True)
say(e, "party", rules.WALK_IN_CODE); out["sell_cash_customer"] = push(e)
# 散客：账套里没有散客档，不问、照标准新建「เงินสด」（用户 12-28，两个产品一样）；没人在场也写得下去
w = ticket("sales", {{**empty, "document_type": "receipt"}})
out["walk_in_asked"] = kinds(asked(w))
out["walk_in"] = [push(w), *[push(ticket("sales", {{**empty, "document_type": kind}}), fixed={{}}, unattended=True) for kind in ("receipt", "simplified_tax_invoice")]]
# 拿不准有没有（用户 12-28）：以前的现销记在一个普通客户上 → 问一次，它排第一、只标推荐，没人在场不替人写；答了照写
book({{"code": "U-1", "name": "Usual", "tax_id": "", "branch": "", "cash": "12"}})
u = ticket("sales", {{**empty, "document_type": "receipt"}}); q = [item for item in asked(u) if item["kind"] == "party"]
out["unsure"] = [[[r["code"], bool(r.get("hint"))] for r in q[0]["options"]] if q else [], (q[0].get("preselect") or {{}}).get("value", "") if q else None,
    push(ticket("sales", {{**empty, "document_type": "receipt"}}), fixed={{}}, unattended=True)]
say(u, "party", "U-1"); out["unsure"].append(push(u)); frappe.db.delete("Cowork Express Choice", {{"connection": conn["name"], "kind": "party"}})
# 有几个现金客户：没读到客户的税票上排在最前，点普通客户只管这一张；点一个现金客户就完成并按账套记住，之后的收据照它写、不问
book({{"code": "K-1", "name": "ขายสด", "tax_id": "", "branch": ""}}, {{"code": "K-2", "name": "ลูกค้าเงินสด", "tax_id": "", "branch": ""}})
sold, receipt = [ticket("sales", {{**empty, **credit}}) for _ in range(3)], lambda: ticket("sales", {{**empty, "document_type": "receipt"}})
out["several"] = {{"offered": [[r["code"] for r in q["options"]][:2] for q in asked(sold[0])],
    "searched": [r["code"] for r in precheck_source.search("", sold[0], "parties", "", 0, 20)["options"]][:2], "receipt": push(receipt(), fixed={{}}, unattended=True)}}; frappe.db.rollback()
say(sold[0], "party", "C-1"); out["several"].update(customer=push(sold[0]), still=kinds(asked(receipt())))
say(sold[1], "party", "K-2"); out["several"].update(cash=push(sold[1]), next=[kinds(asked(receipt())), push(receipt(), fixed={{}}, unattended=True)], again=kinds(asked(sold[2])))
say(sold[2], "party", "K-1"); out["several"].update(other=push(sold[2]), kept=push(receipt(), fixed={{}}, unattended=True))
frappe.db.delete("Cowork Express Choice", {{"connection": conn["name"], "kind": "party"}}); book()
# 付款写法：不问的直接推，问的答现金再推；卡上的付款与写进去的相同
out["pay"] = {{}}
for kind in ("purchase", "sales"):
    for number, text in enumerate({list(PAY)!r}):
        n = ticket(kind, {{"payment_method": text}}, tax="01055610000" + str(10 + number) if kind == "purchase" else None)
        if kind == "purchase":
            application.save_choices(n, conn["name"], "FLOWUD", json.dumps([{{"kind": "account", "subject": "purchase|01055610000" + str(10 + number), "value": "5300", "label": ""}}])); frappe.db.commit()
        q = [x[0] for x in kinds(asked(n))]
        if "payment" in q: say(n, "payment", "cash")
        out["pay"][kind + "|" + text] = [q, line_card(n).get("Payment method"), push(n)]
        frappe.db.delete("Cowork Express Choice", {{"connection": conn["name"], "kind": "payment"}}); frappe.db.commit()
# 单张改动不带偏记住的
from pearnly_cowork.history import api as history_api
out["memory"] = {{}}
for kind, tax in (("purchase", {SHOP!r}), ("sales", {CLIENT!r})):
    n = ticket(kind, {{}}); subject = kind + "|" + tax
    application.save_choices(n, conn["name"], "FLOWUD", json.dumps([{{"kind": "payment", "subject": subject, "value": "credit", "label": ""}}])); frappe.db.commit()
    n = ticket(kind, {{}}); doc = storage.read(n); pages = json.loads(doc.pages); pages[0]["fields"]["posting_payment_manual"] = "cash"
    history_api.save(n, json.dumps(pages), str(doc.record_version)); frappe.db.commit()
    changed, after = push(n), push(ticket(kind, {{}}))
    n = ticket(kind, {{}})
    with guided.within("flow-undecided"):
        precheck_source.remember(company["id"], {{n: [{{"kind": "payment", "subject": "document:" + n, "value": "cash", "document": True}}]}}); frappe.db.commit()
        single = push(n)
    out["memory"][kind] = [changed, after, single, push(ticket(kind, {{}}))]
print(json.dumps(out, default=str))
""")
    mrerp = lab.python(site, MRERP_SEED + """
from uuid import uuid4
from pearnly_cowork.access import scope
from pearnly_cowork.connections import service as connections
from pearnly_cowork.history import storage
from pearnly_cowork.push.application import service as application
ws, period, conn = scope.existing_workspace(), frappe.utils.today()[:7], {"name": mr_conn}
""" + HELP + f"""
out, K = {{}}, {MRERP_SET!r}
def one(kind, extra): return ticket(kind, extra, mr_conn, K, "mrerp")
empty = {EMPTY!r}
for answer in ("claim", "expense"):
    n = one("purchase", {{**empty, "posting_payment_manual": "credit"}}); q = kinds(asked(n, mr_conn, K)); stop = push(n, mr_conn, K)
    say(n, "vat", answer, mr_conn, K); out["buy_" + answer] = [q, stop, push(n, mr_conn, K)]
one("sales", {{}})
sold = {{**empty, "posting_payment_manual": "credit"}}
n = one("sales", sold); q, stop = kinds(asked(n, mr_conn, K)), push(n, mr_conn, K)
say(n, "party", {CLIENT!r}, mr_conn, K); out["sell"] = [q, stop, push(n, mr_conn, K)]
# 点进去就弹的那张（停在要选择）；打一个没出现过的客户名称
n = one("sales", sold); push(n, mr_conn, K); out["web"] = n
n = one("sales", sold); asked(n, mr_conn, K)
found = precheck_source.search("", n, "parties", "ร้านใหม่ ทดลอง", 0, 20)["options"]; frappe.db.rollback()
if found: say(n, "party", found[-1]["code"], mr_conn, K)
out["typed"] = [found, push(n, mr_conn, K)]
out["pay"] = []
for kind in ("purchase", "sales"):
    n = one(kind, {{}}); q, stop = [row for row in kinds(asked(n, mr_conn, K)) if row[0] == "payment"], push(n, mr_conn, K); say(n, "payment", "credit", mr_conn, K); say(n, "vat", "claim", mr_conn, K)
    out["pay"].append([q, stop, push(n, mr_conn, K), [row for row in kinds(asked(one(kind, {{}}), mr_conn, K)) if row[0] == "payment"]])
out["named"] = push(one("sales", {{"buyer_tax": "", "payment_method": "เครดิต 30 วัน"}}), mr_conn, K)
out["walk_in"] = push(one("sales", {{**empty, "document_type": "receipt"}}), mr_conn, K)
print(json.dumps(out, default=str))
""")
    return {**out, "mrerp": mrerp, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + MRERP_CLEANUP + "\nmr_cleanup()\nprint(json.dumps(cleanup()))")


def _submit(record):
    return JS + ACTION + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {js_value(record)});
await until(()=>frappe.get_route()[2]==={js_value(record)}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
if(!await action(__('Submit'))) return {{error:'no Submit button'}};
const d=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.c0&&cur_dialog, 25000);
if(!d) return {{error:'no question', text: document.querySelector('.modal.show')?.innerText||''}};
await sleep(400);
const field=d.fields_dict.c0, seen={{title: d.title, before: d.get_value('c0')||'', options: (field.df.options||[]).map(o=>o.value===undefined?o:o.value),
  fits: d.$wrapper.find('.modal-dialog')[0].getBoundingClientRect().right<=innerWidth+1}};
return seen;"""


def _answer(pick):
    return JS + f"""
const d=window.cur_dialog; if(!d||!d.display) return {{error:'no question'}};
await d.set_value('c0', {js_value(pick)}); await sleep(300);
d.get_primary_btn().click();
await until(()=>!d.display, 20000); await until(()=>!document.querySelector('.freeze-message-container'), 30000); await idle(); await sleep(800);
return {{}};"""


def _entry(record):
    return JS + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {js_value(record)});
const d=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.c0&&cur_dialog, 25000);
if(!d) return {{error:'no question'}};
await sleep(400);
await d.set_value('c0', 'ร้านใหม่ ทดลอง'); await sleep(300);
const seen={{kept: d.get_value('c0'), options: (d.fields_dict.c0.df.options||[]).map(o=>o.value===undefined?o:o.value)}};
d.hide(); await sleep(500);
return seen;"""


def steps(params, camera_code=None):
    return [{"name": "缺买方", "shot": True, "file": "1-buyer", "js": _submit(params["web_buy"])},
            {"name": "答抵扣", "js": _answer("claim")},
            {"name": "缺客户", "shot": True, "file": "2-customer", "js": _submit(params["web_sell"])},
            {"name": "答客户", "js": _answer("C-1")},
            {"name": "MR.ERP 点进去就弹题", "shot": True, "file": "3-mrerp-entry", "js": _entry(params["mrerp"]["web"])}]


def judge(params, results, camera_code=None):
    seen = {r.get("step"): r.get("value") or {} for r in results}
    buy, sell = seen.get("缺买方") or {}, seen.get("缺客户") or {}
    p, m = params, params["mrerp"]
    cases = [
        {"case": "页面：缺买方弹题、没有预选、两个选项", "seen": buy,
         "ok": buy.get("before") == "" and {"claim", "expense"} <= set(buy.get("options") or []) and buy.get("fits") is True and bool(buy.get("title"))},
        {"case": "页面：缺客户弹题、没有预选、没有「新建」，现金客户在里面", "seen": sell,
         "ok": sell.get("before") == "" and {"C-1", "เงินสด"} <= set(sell.get("options") or []) and "__new__" not in (sell.get("options") or [])},
        {"case": "缺买方：问且不预选；答记费用税 0；同一家下一张照样问；读到买方的不问、抵 7", "seen": [p["buy_asked"], p["buy_expense"], p["buy_next"], p["buy_read"]],
         "ok": p["buy_asked"] == [["vat", ""]] and same(p["buy_expense"], payment="credit", vat=0) and p["buy_next"] == [["vat", ""]]
         and p["buy_read"][0] == [] and same(p["buy_read"][1], payment="credit", vat=7)},
        {"case": "买方是别家公司：问且不预选，没人在场停下（任务预设不套用）；抵 7、记费用 0，下一张照样问；本公司分店、改过名的不问", "seen": p["other"],
         "ok": p["other"][0] == [["vat", ""]] and p["other"][1] == {"stop": "choice_needed:vat"} and same(p["other"][2], payment="credit", vat=7)
         and p["other"][3] == [["vat", ""]] and same(p["other"][4], payment="credit", vat=0) and p["other"][5] == []},
        *({"case": f"{kind} 税票没写付款：网页、LINE / 待处理、CC 都问且不预选，没人在场停下；到期日更晚的推荐赊", "seen": cell,
           "ok": cell["web"] == cell["line"] == cell["cc"] == [""] and "payment" in str(cell["task"].get("stop")) and cell["due"] == ["credit"]}
          for kind, cell in p["unwritten"].items()),
        *({"case": f"{kind} 税票没写付款：答{answer} → 写账件单据类型跟着；同一家下一张不再问，没人在场也照记住的写", "seen": cell[answer],
           "ok": same(cell[answer][0], payment=answer) and cell[answer][1] == [] and same(cell[answer][2], payment=answer)}
          for kind, cell in p["unwritten"].items() for answer in ("cash", "credit")),
        {"case": "收据没写付款：销售不问、写现销；采购照旧推荐现金", "seen": [cell["receipt"] for cell in p["unwritten"].values()],
         "ok": p["unwritten"]["sales"]["receipt"][0] == [] and same(p["unwritten"]["sales"]["receipt"][2], payment="cash")
         and p["unwritten"]["purchase"]["receipt"][1] == ["cash"]},
        {"case": "没人在场：缺买方（任务设了小票预设也一样）、缺客户都停在要人选", "seen": [p["buy_unattended"], p["sell_unattended"]],
         "ok": p["buy_unattended"] == {"stop": "choice_needed:vat"} and p["sell_unattended"] == {"stop": "choice_needed:party"}},
        {"case": "卡上的税额、付款 = 写账件的（答记费用后 LINE 卡、CC 复核卡都是 0.00）", "seen": [p["cards_before"], p["cards"]],
         "ok": float(p["cards_before"][0]) == 7 and p["cards"][0].get("VAT") == "0.00" and p["cards"][0].get("Payment method") == "Credit"
         and p["cards"][1] == "0.00" and same(p["cards"][2], payment="credit", vat=0)},
        {"case": "缺客户：问且不预选；人选现金客户 → 记到它、仍是赊销", "seen": [p["sell_asked"], p["sell_cash_customer"]],
         "ok": p["sell_asked"] == [["party", ""]] and same(p["sell_cash_customer"], payment="credit", vat=7, party="เงินสด")},
        {"case": "收据、简易税票没有客户：账套里没有散客档，不问、没人在场也照写，记到新建的标准现金客户、现销（用户 12-28）", "seen": [p["walk_in_asked"], p["walk_in"]],
         "ok": p["walk_in_asked"] == [] and len(p["walk_in"]) == 3 and all(same(row, payment="cash", party="เงินสด") for row in p["walk_in"])},
        {"case": "有几个现金客户：缺客户的税票上排最前（搜索也是），没人在场的收据停下", "seen": p["several"],
         "ok": p["several"]["offered"] == [["K-1", "K-2"]] and p["several"]["searched"] == ["K-1", "K-2"] and p["several"]["receipt"] == {"stop": "choice_needed:party"}},
        {"case": "拿不准有没有现金客户：问一次，现销最多的排第一、只标推荐不选中；没人在场不替人写；答了照写", "seen": p["unsure"],
         "ok": p["unsure"][:2] == [[["U-1", True], ["C-1", False], ["เงินสด", False]], ""] and p["unsure"][2] == {"stop": "choice_needed:party"} and same(p["unsure"][3], party="U-1", payment="cash")},
        {"case": "点普通客户只管这一张，收据照旧要问；点一个现金客户就完成并记住，之后的收据照它写、不问，没读到客户的税票照旧每张问", "seen": p["several"],
         "ok": same(p["several"]["customer"], party="C-1") and p["several"]["still"] == [["party", ""]] and same(p["several"]["cash"], party="K-2", payment="credit")
         and p["several"]["next"][0] == [] and same(p["several"]["next"][1], party="K-2", payment="cash") and p["several"]["again"] == [["party", ""]]},
        {"case": "已经记住 K-2 以后，另一张税票点 K-1：只管那一张，记住的不变", "seen": p["several"],
         "ok": same(p["several"]["other"], party="K-1") and same(p["several"]["kept"], party="K-2")},
    ]
    for key, (asked, card, got) in p["pay"].items():
        text = key.split("|", 1)[1]
        want = PAY[text]
        cases.append({"case": f"付款写法 {key}：{'问人' if want is None else want}，卡上与写账件一致", "seen": [asked, card, got],
                      "ok": ("payment" in asked) == (want is None) and same(got, payment=want or "cash")
                      and (card == "Credit") == (want == "credit") and bool(card) and card != "-"})
    for kind, rows in p["memory"].items():
        cases.append({"case": f"{kind}：记住赊 → 一张改现金只改这一张，之后没动过的仍是赊、来源是记住的；CC 只改这一张同样", "seen": rows,
                      "ok": [same(row, payment=want) for row, want in zip(rows, ("cash", "credit", "cash", "credit"))] == [True] * 4
                      and rows[1].get("src") == "remembered" and rows[0].get("src") == "manual"})
    cases += [
        {"case": "MR.ERP 缺买方：问、没答停下；抵 → 采购，记费用 → 采购费用", "seen": [m["buy_claim"], m["buy_expense"]],
         "ok": all(row[0] == [["vat", ""]] and row[1] == {"stop": "choice_needed:vat"} for row in (m["buy_claim"], m["buy_expense"]))
         and m["buy_claim"][2].get("menu") == ["purchase"] and m["buy_expense"][2].get("menu") == ["purchase_expense"]},
        {"case": "MR.ERP 缺客户：问、没答停下；选了客户 → 赊销、记到它", "seen": m["sell"],
         "ok": m["sell"][0] == [["party", ""]] and m["sell"][1] == {"stop": "choice_needed:party"}
         and (m["sell"][2].get("menu"), m["sell"][2].get("party")) == (["sales_credit"], CLIENT)},
        {"case": "MR.ERP 停在要选择的票点进去就弹题，能打没出现过的客户名称", "seen": seen.get("MR.ERP 点进去就弹题") or {},
         "ok": (seen.get("MR.ERP 点进去就弹题") or {}).get("kept") == "ร้านใหม่ ทดลอง"},
        {"case": "MR.ERP 客户没出现过：搜索给出打的名称，选了按它建客户、仍是赊销", "seen": m["typed"],
         "ok": [row["name"] for row in m["typed"][0]] == ["ร้านใหม่ ทดลอง"] and m["typed"][1].get("menu") == ["sales_credit"]},
        {"case": "MR.ERP 没写付款又没选过：采购、销售都停下问、不预选；答过按对方记住", "seen": m["pay"],
         "ok": all(q == [["payment", ""]] and "payment" in str(stop.get("stop")) and done.get("menu") and later == [] for q, stop, done, later in m["pay"])},
        {"case": "MR.ERP 有名字没税号、写明赊 30 天：赊销，不变成现销", "seen": m["named"], "ok": m["named"].get("menu") == ["sales_credit"]},
        {"case": "MR.ERP 收据散客：照旧现销", "seen": m["walk_in"], "ok": m["walk_in"].get("menu") == ["sales_cash"]},
    ]
    return cases


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], COWORK_WRITTEN + f"""
out = {{}}
for key, name in (("buy", {params['web_buy']!r}), ("sell", {params['web_sell']!r})):
    rows = frappe.get_all("Cowork Push Record", filters={{"history": name}}, fields=["name", "status", "reason"], order_by="creation desc", limit_page_length=1)
    out[key] = written(rows[0]) if rows else {{"stop": "no record"}}
print(json.dumps(out, default=str))
""")
    return [{"case": "页面选「抵扣进项税」→ 写账件税额 7、赊购", "saved": got["buy"], "ok": same(got["buy"], payment="credit", vat=7)},
            {"case": "页面选客户 → 写账件客户是它、赊销", "saved": got["sell"], "ok": same(got["sell"], payment="credit", vat=7, party="C-1")}]
