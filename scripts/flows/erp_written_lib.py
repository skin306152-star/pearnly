"""流程用例共用：已写进账本、或结果不明的采购 / 销售单，作废与修订先确认（用户 12-24；`express.written`）。不是流程，不登记。

``erp_purchase_actions``、``erp_sales_actions`` 借用：:func:`mark` 把 prepare 建好的四张单摆成写账后的样子（实验栈没有真 Express，账本栏直接写），
:data:`WARN` 是页面上看、点那个确认框的片段，:func:`probe` 站点级核三条直连路径。四张：

- ``written``：已写进、有单号。
- ``unknown``：结果不明，已转人工。
- ``entering``：单据显示「录入中」，它的写账件却是结果不明（原来修订会放行、写出第二张）。
- ``writing``：电脑领走了、正在写（租约没到期）。作废、修订都稍后再试（用户 12-24）。
"""
from __future__ import annotations

NUMBER = "FLOWDOC-1"
REFUSED = ("unknown", "entering", "writing")
# 等确认框（原生 `frappe.warn`）→ {title, body, buttons}；`press(文字)` 点它、等它关上
WARN = ("const warn=async()=>{const d=await until(()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible')&&cur_dialog.$wrapper.find('.frappe-confirm-message')[0]&&cur_dialog, 8000);"
        "return d?{title:(d.title||'').trim(), body:d.$wrapper.find('.frappe-confirm-message').text().trim(),"
        " buttons:d.$wrapper.find('.standard-actions button').toArray().filter(vis).map(b=>b.innerText.trim())}:null;};"
        "const press=async(label)=>{const d=cur_dialog; const b=d.$wrapper.find('.standard-actions button').toArray().filter(vis).find(e=>e.innerText.trim()===label);"
        "if(!b) return false; b.click(); await until(()=>!d.$wrapper.is(':visible'), 8000); await idle(); await sleep(300); return true;};"
        "const words={first:__('express.written.voidFirst',['Express','" + NUMBER + "']), unknown:__('express.reason.resultUnknown'),"
        " voided:__('express.written.voided'), checked:__('express.written.checked'), cancel:__('Cancel'), later:__('Please try again later')};"
        "const told=async()=>{const text=await until(()=>msg(), 8000); await sleep(300); const boxes=all('.modal.show').length; if(frappe.msg_dialog) frappe.msg_dialog.hide(); await idle(); await sleep(400); return {text, boxes, left: all('.modal.show').length};};")


def mark(lab, site, doctype, docs):
    """``docs``：``{written, unknown, entering, writing}`` → 单据名。"""
    return lab.python(site, f"""
from pearnly_core.cc_desktop import documents, jobs
docs, made = {docs!r}, {{}}
for key, state in (("entering", {{"status": "manual", "reason": jobs.LOST}}),
                   ("writing", {{"status": "leased", "reason": "", "lease_expires_at": frappe.utils.add_to_date(jobs._now(), hours=1)}})):
    made[key] = job = frappe.generate_hash(length=32)
    documents.new(jobs.JOB, job, {{"request_key": "flow-written:" + job, "source_doctype": {doctype!r}, "source_name": docs[key],
                  "actor": "Administrator", "book_key": "flow-written", "payload": "{{}}", "payload_version": 1, "attempt": 1, "fence": 1, **state}})
for key, values in (("written", {{"ledger_state": "written", "ledger_docnum": {NUMBER!r}, "ledger_reason": ""}}),
                    ("unknown", {{"ledger_state": "held", "ledger_docnum": "", "ledger_reason": jobs.LOST}}),
                    ("entering", {{"ledger_state": "queued", "ledger_docnum": "", "ledger_reason": "", "ledger_job": made["entering"]}}),
                    ("writing", {{"ledger_state": "queued", "ledger_docnum": "", "ledger_reason": "", "ledger_job": made["writing"]}})):
    frappe.db.set_value({doctype!r}, docs[key], values, update_modified=False)
frappe.db.commit()
print(json.dumps({{"jobs": list(made.values())}}))
""")


def clean(lab, site, doctype, docs, made):
    """写账件收掉、账本栏清空（``void_documents`` 之前叫：作废不再被拦）。"""
    lab.python(site, f"""
for job in {made!r}:
    frappe.db.set_value("Pearnly CC Job", job, {{"status": "cancelled", "lease_expires_at": None}}, update_modified=False)
for name in {list(docs.values())!r}:
    frappe.db.set_value({doctype!r}, name, {{"ledger_state": None, "ledger_docnum": "", "ledger_reason": "", "ledger_job": None}}, update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def probe(lab, site, doctype, user, docs, cancel, amend=""):
    """不带确认直连：作废接口、直接保存成作废（采购再加修订）→ 都被拒、单据没变。``cancel`` / ``amend``：拿 ``name`` 调接口的一行 Python。"""
    return lab.python(site, f"""
frappe.set_user({user!r})
out = {{}}
def attempt(label, fn):
    try:
        fn()
        frappe.db.commit()
        out[label] = "accepted"
    except (frappe.ValidationError, frappe.PermissionError) as error:
        frappe.db.rollback()
        out[label] = "refused: " + str(error)[:120]
def save(name):
    doc = frappe.get_doc({doctype!r}, name)
    doc.flags.purchase_action = doc.flags.sales_action = doc.flags.ignore_permissions = True
    doc.status = "void"
    doc.save()
for key in {REFUSED!r}:
    name = {docs!r}[key]
    attempt(key + " cancel", lambda: {cancel})
    attempt(key + " save", lambda: save(name))
    {f'attempt(key + " amend", lambda: {amend})' if amend else 'pass'}
    out[key + " status"] = frappe.db.get_value({doctype!r}, name, "status")
frappe.set_user("Administrator")
out["notes"] = frappe.get_all("Comment", filters={{"reference_doctype": {doctype!r}, "reference_name": {docs["written"]!r}, "comment_type": "Comment"}},
                              pluck="content")
print(json.dumps(out, default=str))
""")


def waits(seen) -> dict:
    """电脑正在写的那张点「作废」：只弹一句请稍后再试，不出确认、不问原因，关掉后什么也没留下。"""
    text, words = " ".join(str(seen.get("text") or "").split()), seen.get("words") or {}
    return {"case": "while the computer is writing it, void says to try again later and asks nothing", "seen": seen,
            "ok": bool(words) and words["later"] in text and seen.get("boxes") == 1 and seen.get("left") == 0}


def refused(got, amend=False) -> bool:
    kinds = ("cancel", "save") + (("amend",) if amend else ())
    return all(str(got.get(f"{key} {kind}")).startswith("refused") for key in REFUSED for kind in kinds) \
        and all(got.get(f"{key} status") == "submitted" for key in REFUSED)
