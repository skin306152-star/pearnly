"""流程用例：Cowork LINE 发票进多仓 Express 账套，一件已有、一件新物料：每件的仓只问一次、题上带品名（D-300，01-02）。

原来「按行追问」先不带品名问一次仓、只记给已有物料那一行，新物料的仓后面又问一遍，看着像同一件问了两遍。
造数据沿用 `cowork_operator_lib`（换成本流程自己的连接名、账套键与公司税号，同 `cowork_express_warehouse`）：01 主仓与 30 分店在用。
在站点里照 LINE 的调法走（`line.ask.arrive` → 按钮 `line.ask.step`），LINE 的回复在脚本里截下、不连 LINE：全部新建 → 不许负库存 →
逐题作答，已有那件选 30、新物料选 01 → 出卡。库里：两件各记各的仓；推送准备的载荷两行各带各的仓码（主仓不带）。
不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import BASE, CLEANUP, LABEL, TAX  # noqa: E402

TITLE = "Cowork LINE 发票进多仓账套，一件已有、一件新物料：每件的仓只问一次、题上带品名（D-300，01-02）"
MY_LABEL = "Flow line warehouse"
MY_TAX = "0994000777117"  # 合成公司的税号（实验室专用）
SELLER_TAX = "0107561000013"  # 编造（同 cowork_line_face_stop）
OLD, NEW = "Ice flow", "Cap flow"


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWLW").replace("flowop", "flowlw")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    return {**lab.python(manifest["site"], _mine(CLEANUP + BASE) + f"""
pool.put_facts(frappe.get_doc("Cowork ERP Connection", conn["name"]), "flowlw", {{
    "reported_warehouses": [{{"code": "01", "name": "Main", "main": "1", "used": "1"}}, {{"code": "30", "name": "Branch", "used": "1"}}],
    "reported_products": [{{"code": "ICE01", "name": {OLD!r}, "kind": "stock"}}],
    "reported_units": [{{"code": "PC", "name": "Piece"}}],
    "reported_customers": [], "reported_suppliers": [],
    "catalog_fingerprint": {{"stcrd_lines": 100, "stcrd_lines_moving_stock": 100, "stock_master_count": 1}}}},  # 永续账套：没声明的行按行问物料
    device="flow", routine=False, now=frappe.utils.now_datetime())
line = lambda name: {{"name": name, "qty": "1", "unit": "Piece", "price": "50", "subtotal": "50"}}
fields = {{"direction": "purchase", "seller_name": "Flow seller", "seller_tax": {SELLER_TAX!r}, "buyer_tax": {MY_TAX!r},
          "buyer_name": "Flow Operator Co", "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01",
          "document_type": "tax_invoice", "doc_kind": "tax_invoice", "invoice_number": "FLOW-LW-{tag}",
          "items": [line({OLD!r}), line({NEW!r})]}}
pages = [{{"page_index": 1, "fields": fields}}]
name = storage.create_recognized(ws, pages, uuid4().hex, source="cowork_line", confidence="high", ai_raw=pages)["name"]
storage.set_push_targets([name], conn["name"], "FLOWLW", "express")
frappe.db.commit()
print(json.dumps({{"connection": conn["name"], "name": name, "uid": "U-flow-lw-" + {tag!r}}}, default=str))
"""), "cases": []}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from unittest import mock
from uuid import uuid4
from pearnly_core import line_session
from pearnly_core.express_rules.push import choices as rules
from pearnly_cowork.connections import service as connections
from pearnly_cowork.history import storage
from pearnly_cowork.line import ask
from pearnly_cowork.push.application import service as application
frappe.set_user("admin@cowork.regression")
frappe.conf.pearnly_cowork_erp_push_enabled = True
name, conn, uid = {params['name']!r}, {params['connection']!r}, {params['uid']!r}
sent = []
grab = lambda to, messages, token="", **kw: sent.extend(messages) or True
messages = ask.arrive(uid, [name], {{"direction": "purchase", "target": "Express", "mode": "", "push": True}})
frappe.db.commit()
asked, card = [], False
with mock.patch("pearnly_core.line.reply_or_push", side_effect=grab):
    for turn in range(14):
        last = messages[-1] if messages else {{}}
        if last.get("type") != "text" or not last.get("quickReply"):
            card = last.get("type") == "flex"
            break
        options = [item["action"] for item in last["quickReply"]["items"]]
        labels, text = [o.get("label") or "" for o in options], last["text"]
        place = any("Branch" in label for label in labels)
        wanted = "Branch" if place and {OLD!r} in text else "Main" if place else ""
        pick = next((o for o in options if wanted and wanted in o["label"]), None) \\
            or next((o for o in options if o["label"] == "Credit"), None) or options[0]
        asked.append({{"text": text, "labels": labels, "place": place, "picked": pick["label"]}})
        sent.clear()
        ask.step(uid, pick["data"], f"flow-token-{{turn}}")
        frappe.db.commit()
        messages = list(sent)
out = {{"asked": asked, "card": card}}
out["kept"] = {{row.subject: row.value for row in frappe.get_all("Cowork Express Choice", filters={{"connection": conn, "kind": "location"}},
                                                             fields=["subject", "value"], limit_page_length=9)}}
subject = lambda item: rules.item_subject("purchase", {SELLER_TAX!r}, "Flow seller", item)
out["subjects"] = [subject({OLD!r}), subject({NEW!r})]
out["open"] = [item["kind"] for item in application.choices_view(name, conn, "FLOWLW")["needed"]]
doc = storage.read(name)
prepared = application.prepare(name, conn, uuid4().hex, doc.record_version, connections.detail(conn)["revision"], "FLOWLW")
row = frappe.get_doc("Cowork Push Record", prepared["name"]) if prepared.get("name") else None
out["prepared"] = {{"status": prepared.get("status"), "reason": prepared.get("reason") or ""}}
out["loccod"] = [item.get("loccod") or "" for item in json.loads(row.payload_json or "{{}}").get("items") or []] if row else None
frappe.db.rollback()
line_session.clear_session(uid)
frappe.db.commit()
print(json.dumps(out, ensure_ascii=False, default=str))
""")
    places = [row["text"] for row in got.get("asked") or [] if row["place"]]
    old, new = got.get("subjects") or ["", ""]
    return [
        {"case": "仓库问两次：已有那件一次、新物料一次，每次题上都带品名", "seen": got.get("asked"),
         "ok": len(places) == 2 and sorted([OLD in text, NEW in text] for text in places) == [[False, True], [True, False]]},
        {"case": "答完出卡，不再有要选的", "seen": [got.get("card"), got.get("open")], "ok": got.get("card") is True and got.get("open") == []},
        {"case": "两件各记各的仓", "seen": got.get("kept"), "ok": got.get("kept") == {old: "30", new: "01"}},
        {"case": "推送载荷两行各带各的仓码（主仓不带）", "seen": [got.get("prepared"), got.get("loccod")],
         "ok": got.get("loccod") == ["30", ""]},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")
