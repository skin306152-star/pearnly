"""DMS LINE 开单差异卡的修改页（`#/dms/editor?...&editor=review`）：选以 DMS 为准 → 保存 → 交接页回到聊天 → 同一张差异卡处理完、结果到本人手里。

LINE 与外部 DMS 都不连：实验室里页面替不了用户发消息，走交接页的回落（`line.page_reply.fallback`），改单由后台任务做。结果：电脑上
推送一次（用户 12-22，推送台账多一条）、待取箱不留；手机上不推送、进本人的待取箱。全选「以 DMS 为准」时不用写 DMS。prepare 造一张开着的差异卡（电话不一致）和它那条投递记录；
verify 等后台做完（实验室没有这条队列的工人就在这里替它跑），核对卡片已完结、「保留 DMS 资料」正好出一次。
"""
import json
import uuid

SENT = ("已发送，请返回聊天", "ส่งแล้ว กรุณากลับไปที่แชท", "Sent. You can go back")
WAITING = ("请在聊天中发送任意消息", "กรุณาส่งข้อความใดก็ได้", "Send any message")


def prepare(lab, manifest):
    record = uuid.uuid4().hex * 2
    out = lab.python(manifest["site"], f"""
from pearnly_dms.booking.conversation import review_fix
from pearnly_dms.line import identity
from pearnly_core.line_ui import outbox
line_user, record = {manifest['line_user_id']!r}, {record!r}
live = identity.current(line_user)
binding = {{"user_id": live["user"], "line_user_id": line_user, "tenant_id": frappe.local.site, "binding_revision": live["binding_revision"]}}
frappe.get_doc({{"doctype": "DMS Booking Delivery", "name": record, "line_user_id": line_user, "nonce": "flow", "booking_no": "BKFLOW", "booking_id": "1",
                "status": "Delivered", "attempt": json.dumps({{"context": {{"binding": binding, "endpoint": {manifest['endpoint']!r}}}}}),
                "next_attempt_at": frappe.utils.now()}}).insert(ignore_permissions=True, set_name=record)
nonce = review_fix.open_card(record, line_user, "BKFLOW", "1", [{{"item": "sum.phone", "sent": "0810000001", "dms": "0810000002",
    "write": {{"txttel": "0810000001"}}, "inputs": [["txttel", "sum.phone"]]}}])
frappe.cache.set_value("pearnly:line:user-language:" + line_user, "zh", expires_in_sec=3600)
_c = outbox._store(); _c.execute_command("DEL", _c.make_key(outbox._BOX + line_user))
mirrored = frappe.db.count("Pearnly Push Log", {{"trigger": "line_mirror", "business_key": line_user}})
frappe.db.commit()
print(json.dumps({{"nonce": nonce, "mirrored_before": mirrored}}))
""")
    return {**out, "record": record, "draft": f"{record}.{out['nonce']}", "line_user_id": manifest["line_user_id"], "cases": []}


def steps(params, camera_code=None):
    wait = "const until=async(f,n=80)=>{for(let k=0;k<n;k++){const v=f();if(v)return v;await new Promise(r=>setTimeout(r,250));}return null;};"
    return [
        {"name": "打开修改页", "js": wait +
         "const item=await until(()=>document.querySelector('.pn-review-item'),160); if(!item)return {error:document.body.innerText.slice(0,200)};"
         "return {opened:true,text:item.innerText,typed:(item.querySelector('input')||{}).value||''};", "shot": True},
        {"name": "选以 DMS 为准", "js": wait +
         "document.querySelectorAll('.pn-review-choice button')[1].click(); await new Promise(r=>setTimeout(r,300));"
         "return {value:document.querySelector('.pn-review-value').innerText.trim(),inputs:document.querySelectorAll('.pn-review-grid input').length};"},
        {"name": "保存", "js": wait +
         "setTimeout(()=>document.querySelector('.pn-review-actions button[type=submit]').click(),50); return {clicked:true};", "wait_ms": 8000},
        {"name": "回到聊天交接页", "js": wait +
         "await until(()=>location.pathname.startsWith('/liff/dms-booking'),80); await new Promise(r=>setTimeout(r,2000));"
         "return {handoff: location.pathname.startsWith('/liff/dms-booking'), phone: /Android|iPhone|iPad|iPod/.test(navigator.userAgent||''), text: document.body.innerText.trim().slice(0,200)};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    opened, picked, back = by.get("打开修改页", {}), by.get("选以 DMS 为准", {}), by.get("回到聊天交接页", {})
    params["phone"] = back.get("phone")  # 手机与电脑送回聊天的方式不同，`verify` 按它判
    return [
        {"case": "the page lists the one difference with the confirmed value ready to edit", "seen": opened,
         "ok": opened.get("opened") is True and opened.get("typed") == "0810000001"},
        {"case": "choosing DMS shows the DMS value and nothing to type", "seen": picked,
         "ok": picked.get("value") == "0810000002" and picked.get("inputs") == 0},
        {"case": "saving hands back to the chat page without an error", "seen": back,
         "ok": back.get("handoff") is True and "dms." not in back.get("text", "dms.")
         and any(word in back.get("text", "") for word in (WAITING if back.get("phone") else SENT))},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
import time
from pearnly_core.line_ui import outbox
from pearnly_dms.booking import delivery
from pearnly_dms.booking.conversation import review_fix
from pearnly_dms.line import cards, out
from pearnly_dms import i18n
line_user, record = {params['line_user_id']!r}, {params['record']!r}
def status():
    return str((review_fix._state().get_value(review_fix._CARD + record, use_local_cache=False) and review_fix._load(record) or {{}}).get("status"))
for _ in range(20):
    frappe.local.cache.clear()
    if status() == review_fix.DONE:
        break
    time.sleep(0.5)
saved = status()
if saved == review_fix.WORKING:
    binding = json.loads(delivery.record(record).attempt)["context"]["binding"]
    out.run_guarded("pearnly_dms.booking.conversation.review_fix.apply", {{"binding": binding, "line_user_id": line_user, "record": record,
        "nonce": {params['nonce']!r}, "choices": {{"sum.phone": {{"use": "dms"}}}}, "reply_token": ""}})
    frappe.local.cache.clear()
_c = outbox._store(); _full = _c.make_key(outbox._BOX + line_user)
held = [(outbox._entry(raw) or {{}}).get("messages") for raw in (_c.execute_command("LRANGE", _full, 0, -1) or ())]
_c.execute_command("DEL", _full)
with i18n.line_language(line_user, language="zh"):
    kept = str(cards.TXT_REVIEW_KEPT)
pushes = frappe.get_all("Pearnly Push Log", filters={{"trigger": "line_mirror", "business_key": line_user}}, order_by="creation desc",
                        limit_page_length=1, pluck="response_body")
frappe.delete_doc("DMS Booking Delivery", record, ignore_permissions=True, force=True)
frappe.db.commit()
print(json.dumps({{"after_save": saved, "status": status(), "held": held, "kept": kept, "pushed": json.loads(pushes[0]).get("messages") if pushes else None,
    "mirrored_after": frappe.db.count("Pearnly Push Log", {{"trigger": "line_mirror", "business_key": line_user}})}}, ensure_ascii=False))
""")
    words, count = [{"type": "text", "text": got["kept"]}], got["mirrored_after"] - params["mirrored_before"]
    return [
        {"case": "the save took this card and it is finished", "saved": {k: got[k] for k in ("after_save", "status")},
         "ok": got["after_save"] in ("working", "done") and got["status"] == "done"},
        {"case": "on a phone the result waits once and nothing is pushed; on a computer it is pushed exactly once and nothing waits",
         "saved": [got["held"], got["pushed"], params["mirrored_before"], got["mirrored_after"]],
         "ok": (got["held"] == [words] and count == 0) if params.get("phone") else (got["held"] == [] and count == 1 and got["pushed"] == words)},
    ]
