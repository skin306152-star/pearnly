"""流程用例：Cowork 版 CC 采购引导推 MR.ERP，买卖双方都不是本公司的税票（12-25 D-113）。

真机现场（第二批 97648d00f，Cowork CC 引导采购，MR.ERP 测试账套，BC-6912-82）：正式税票、买方是别家公司、没写付款。开头已选「采购」，
抵不抵、付款都没问，写入停在「请选择此发票为进项或销项后重新提交」（``ERR_DIRECTION_UNKNOWN``）。两处原因：引导选的业务没写到票上
（票上方向是空的），推 MR.ERP 判不出方向时一题都不出（Express 那边会先问方向）。

造数据：`cowork_mrerp_lib.SEED`（编造的 MR.ERP 连接、账套目录与公司，不带凭据）+ 每个导入页一个已关联菜单；两张识别完成的税票，卖方、
买方都是别家公司（税号过校验位）、没写方向和付款，推送目标是这家公司的 MR.ERP 账套：

- A 张从已有单据交进采购引导（``run.start(doc_ids=…)``，同待处理交单：不经交文件那一步）：页面上题卡先问「采购 / 销售」，点采购后接着问
  抵不抵、付款（不预选），逐题点完 → 复核卡 →「立即录入」→ 结果卡；
- B 张走交文件那一步（产品的 ``uploads`` 钩子，识别任务换成「存好了，识别出 B」，实验栈没有识别）：开头选的「采购」写到票上，推 MR.ERP 的题
  就有抵不抵、付款。

verify：A 张方向按答的写成采购、抵不抵与付款都记下、有推送记录（停的原因不是判不出方向）；B 张方向是采购、要问的题里有抵不抵与付款。
没有凭据，后台导入登录不了 MR.ERP，流程不核真导入。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_cc_guide_docs_lib as docs  # noqa: E402
import cowork_mrerp_lib as mr  # noqa: E402

TITLE = "Cowork CC 采购引导推 MR.ERP：买卖双方都不是本公司的税票先问采购 / 销售，再问抵不抵与付款；交文件时选的采购写到票上（12-25 D-113）"
USER = mr.USER
SELLER_TAX, BUYER_TAX = "0105561000046", "0105524008811"   # 编造（过校验位），都不是本公司
# B 张另一家卖方：付款按卖方记住，同一家的话 A 张答过的付款 B 张不再问
OTHER_SELLER_TAX = "0105561000003"

MENUS = f'''
_one = lambda a: [{{"idmenu": a[0], "label": a[1], "linked": True}}]
mr_connections.observe_mrerp_menus(mr_conn, {mr.SET!r}, {{"impaptran": _one(("68", "ซื้อ")), "impartran": _one(("70", "ขายเชื่อ")),
    "imparse": _one(("80", "ขายสด"))}})
frappe.db.commit()
'''


def _ticket(number, seller_tax=SELLER_TAX):
    return f"""
fields = {{"seller_name": "Flow seller {number}", "seller_tax": {seller_tax!r}, "buyer_tax": {BUYER_TAX!r}, "buyer_name": "บริษัท อื่น จำกัด",
          "subtotal": "100", "vat": "7", "total_amount": "107", "date": frappe.utils.today(), "document_type": "tax_invoice",
          "invoice_number": {number!r}, "items": [{{"name": "Flow paper", "qty": "1", "price": "100", "subtotal": "100"}}]}}
pages = [{{"page_index": 1, "fields": fields}}]
made = storage.create_recognized(_ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)
frappe.db.set_value("Cowork OCR History", made["name"], {{"push_connection": mr_conn, "push_account_set": {mr.SET!r}}})
"""


def prepare(lab, manifest):
    site = manifest["site"]
    lab.python(site, f'frappe.db.set_value("User", {USER!r}, "language", "zh")\nfrappe.db.commit()\nprint("{{}}")')
    tag = "ud" + uuid.uuid4().hex[:6]
    first, second = "FLOW-UD-" + uuid.uuid4().hex[:6].upper(), "FLOW-UE-" + uuid.uuid4().hex[:6].upper()
    try:
        out = lab.python(site, mr.SEED + MENUS + f"""
from uuid import uuid4
from pearnly_cowork.history import storage
from pearnly_cowork.companies import service as company_service
from pearnly_core.assistant import sessions
from pearnly_core.assistant.guide import run
{_ticket(first)}
doc_a = made["name"]
{_ticket(second, OTHER_SELLER_TAX)}
doc_b = made["name"]
frappe.db.commit()
day = frappe.utils.today()
books = company_service.listed_books(company_service.get(mr_company), None)
s = sessions.create(project=mr_company, period=day[:7], ledger=books[0]["identity"])
sid = s["id"]
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": sid}}, "title", {tag!r})
frappe.db.commit()
try:
    started = run.start(sid, "purchase", doc_ids=[doc_a], at="asking")
    frappe.db.commit()
    started = {{"run": started["run"], "status": started["status"], "stage": started.get("stage") or ""}}
except Exception as error:
    frappe.db.rollback()
    started = {{"run": "", "error": repr(error)[:300]}}
print(json.dumps({{"company": mr_company, "connection": mr_conn, "doc": doc_a, "upload_doc": doc_b, "session": sid, "started": started}},
                 default=str))
""")
    except Exception:
        lab.python(site, mr.CLEANUP + 'mr_cleanup()\nprint("{}")')
        raise
    return {**out, "business": "purchase", "number": first, "tag": tag, "run": (out.get("started") or {}).get("run") or "", "cases": []}


steps = docs.steps


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    asked, review, done = (by.get(k) or {} for k in ("题卡", "复核", "确定"))
    titles = [item.get("title") or "" for item in asked.get("asked") or []]
    return [
        {"case": "题卡先问采购 / 销售，再问抵不抵与付款（原来一题不出），逐题点完没有卡住", "seen": asked,
         "ok": asked.get("business") == "purchase" and not asked.get("stuck") and len(titles) >= 3
         and (asked.get("asked") or [{}])[0].get("picked") == "采购"},
        {"case": "复核卡只有这一张、「立即录入」能点", "seen": review,
         "ok": [d.get("doc") for d in review.get("docs") or []] == [params["doc"]] and bool(review.get("enabled"))},
        {"case": "点「立即录入」出结果卡（没有凭据，不说已写入）", "seen": done,
         "ok": bool(done.get("clicked")) and [r.get("doc") for r in done.get("rows") or []] == [params["doc"]]
         and all(r.get("status") != "entered" for r in done.get("rows") or [])},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_cowork.assistant import guide_documents
from pearnly_cowork.connections import service as connections
from pearnly_cowork.history import storage
from pearnly_cowork.ocr.execution import service as ocr
from pearnly_cowork.push import choices as store
from pearnly_cowork.push.application import service
frappe.set_user({USER!r})
a, b, conn = {params['doc']!r}, {params['upload_doc']!r}, {params['connection']!r}

def direction(name):
    pages = json.loads(frappe.db.get_value("Cowork OCR History", name, "pages") or "[]")
    return [str((page.get("fields") or {{}}).get("direction") or "") for page in pages]

records = frappe.get_all("Cowork Push Record", filters={{"history": a}}, fields=["status", "reason"], limit_page_length=5)
a_state = frappe.db.get_value("Cowork OCR History", a, ["last_push_status", "last_push_reason"], as_dict=True)
remembered = store.remembered(conn, {mr.SET!r})
# B 张：交文件那一步（只把这一份的识别任务换成「存好了，识别出 B」，在这个进程里；判哪几张认不出方向走真的 `operator_source.uploads`）
before_b = direction(b)
ocr.detail = lambda batch: {{"state": "saved", "history_records": [b]}}
found = guide_documents.uploads({{"business": "purchase", "company": {params['company']!r}, "session": {params['session']!r}}}, ["P-B"])
doc = storage.read(b)
loaded = connections.read_for_push(doc.push_connection, doc.workspace, doc.client, lock=True)
view = service.mrerp_choices_view(doc, loaded, doc.push_account_set)
frappe.db.rollback()
print(json.dumps({{"a_direction": direction(a), "a_state": a_state, "records": records, "remembered": remembered,
    "before_b": before_b, "after_b": direction(b), "b_ids": found.get("doc_ids"),
    "b_view": {{"direction": view.get("direction"), "kinds": sorted(item.get("kind") for item in view.get("needed") or [])}}}}, default=str))
""")
    kinds = (got.get("b_view") or {}).get("kinds") or []
    state = got.get("a_state") or {}
    return [
        {"case": "A 张方向按卡上答的写成采购；抵不抵、付款都记在这份账套的选择里", "saved": got,
         "ok": got.get("a_direction") and got["a_direction"][0] == "purchase"
         and bool((got.get("remembered") or {}).get("vat")) and bool((got.get("remembered") or {}).get("payment"))},
        {"case": "A 张交出去了：有推送记录，停的原因不是判不出进销项", "saved": {"state": state, "records": got.get("records")},
         "ok": bool(got.get("records")) and "DIRECTION_UNKNOWN" not in str(state.get("last_push_reason") or "")
         and all("DIRECTION_UNKNOWN" not in str(row.get("reason") or "") for row in got.get("records") or [])},
        {"case": "B 张交文件时选的采购写到票上（原来空着），推 MR.ERP 的题有抵不抵与付款", "saved": got,
         "ok": got.get("before_b") == [""] and (got.get("after_b") or [""])[0] == "purchase" and got.get("b_ids") == [params["upload_doc"]]
         and (got.get("b_view") or {}).get("direction") == "purchase" and "vat" in kinds and "payment" in kinds},
    ]


def cleanup(lab, manifest, params):
    """同 `cowork_cc_guide_mrerp_docs_lib.cleanup`：删这家公司的对话、公司、连接与票。"""
    company = params.get("company") or "none"
    lab.python(manifest["site"], mr.CLEANUP + f"""
from pearnly_core.assistant import sessions
frappe.set_user({USER!r})
for sid in frappe.get_all("Pearnly Assistant Session", filters={{"user": {USER!r}, "project": {company!r}}},
                          pluck="session_id", limit_page_length=20):
    sessions.delete(sid)
mr_cleanup()
frappe.db.delete("Cowork Push Writer Lock", {{"account_key": "", "holder": ["is", "not set"]}})
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")
