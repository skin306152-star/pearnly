"""流程用例：LINE 录收款（富菜单第 4 格「收款」，收款第 3 步 11-11）→ 确认卡【编辑】打开的「我的收款」弹窗改草稿 → 回 LINE 放行。

不经真 LINE、不出网、不写 Express：在新开户那套站点里以收款员发模拟 LINE 事件（`collection_lib.line_events`，真实分发与
ERP 处理器），依次走：收款 → 打客户码 → 勾两张发票 → BBL 转账 500 → 发凭证照片 → 再加一种方式 → 现金 1000 → 确认卡。
页面（收款员、手机宽度）：打开旧卡片【编辑】那个地址 `/desk/pearnly-my-collections/<记录>`（11-14 起转到「收款」页那一笔；新卡指
`/desk/pearnly-collections/<记录>`），弹窗里两张发票默认本次收 1000 / 500，
把第一张与现金都改成 900、销售员改成 S2 保存（默认是第一张发票的 S1、部门是单据簿默认 HQ）。库里：草稿版本 2、各张 900 / 500、现金 900。回 LINE：点旧卡片的【确认】（版本 1）不放行、重出
版本 2 的卡；没有收款员岗位的人伪造【确认】被拒；打「ok」放行（同意记成 LINE 事件号、交写账队列）；等写入回「录入中」，
点【撤回】撤回。富菜单：收款员那套是「收款」一格。
"""
from __future__ import annotations

import json
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collection_lib import COLLECTOR, SALES_LINE, line_events, postbacks, restore, seed  # noqa: E402
from erp_lib import JS  # noqa: E402

TITLE = "LINE 录收款 → 我的收款弹窗改草稿 → 回 LINE 放行与撤回"
EXPECTED = ["customer", "invoices", "invoices", "invoices", "method", "amount", "voucher", "more", "method", "amount", "pick",
            "pick", "card"]


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    seeded = seed(lab, manifest, tag)
    first, second = seeded["invoices"]
    single = _single(lab, manifest, seeded, tag)
    fresh = _fresh(lab, manifest, seeded)
    events = [["postback", "a=col&s=start"], ["text", seeded["customer"]],
              ["postback", f"a=col&s=inv&v={first}"], ["postback", f"a=col&s=inv&v={second}"],
              ["postback", "a=col&s=invoices&v=done"], ["postback", "a=col&s=method&v=BB"], ["text", "500"],
              ["image", "flow-voucher"], ["postback", "a=col&s=more&v=method"], ["postback", "a=col&s=method&v=%40cash"],
              ["text", "1,000"]]
    ran = line_events(lab, manifest["site"], events)["events"]
    # 出卡前的收款日期（12-16）：日历打开停在今天、最晚今天；先选明天（不收、再问），再选前一天（这本期间里）
    picker = next((item["action"] for message in ran[-1]["messages"] for item in (message.get("quickReply") or {}).get("items") or ()
                   if item["action"].get("type") == "datetimepicker"), {})
    today = date.fromisoformat(picker.get("initial") or date.today().isoformat())
    earlier = max((today - timedelta(days=1)).isoformat(), picker.get("min") or today.isoformat())
    ran += line_events(lab, manifest["site"], [["pick", (today + timedelta(days=1)).isoformat()], ["pick", earlier]])["events"]
    card = ran[-1]["session"]
    menu = lab.python(manifest["site"], f"""
from pearnly_erp_portal.integrations import line_menu
print(json.dumps({{"variant": line_menu.wanted_variant({COLLECTOR!r}), "sales": line_menu.wanted_variant("sales@erp.regression")}}))
""")
    return {**seeded, "tag": tag, "name": card.get("name") or "", "version": card.get("version"), "menu": menu,
            "steps": [row["step"] for row in ran], "errors": [row["error"] for row in ran if row["error"] or not row["handled"]],
            "card_buttons": postbacks(ran[-1]["messages"]), "cases": [], "single": single, "fresh": fresh,
            "picker": {key: picker.get(key) for key in ("type", "mode", "initial", "max")}, "today": today.isoformat(),
            "earlier": earlier, "future_text": "\n".join(message.get("text", "") for message in ran[-2]["messages"]),
            "card_text": json.dumps(ran[-1]["messages"], ensure_ascii=False)}


def _single(lab, manifest, seeded, tag) -> dict:
    """这位客户只有一张未收时（用户 12-22 真机）：打名称、点按钮、打发票号三种进法都不出选发票卡，直接问收款方式；打名称那次走到确认卡。
    跑完把第二张发票放回（后面照两张走）；这里出的那张草稿由下一次「收款」作废。"""
    site, code, first = manifest["site"], seeded["customer"], seeded["invoices"][0]
    kept = lab.python(site, f"""
from pearnly_erp_portal.collection import snapshot
rows = [{{"docnum": row.docnum, "rectyp": row.rectyp, "docdat": str(row.doc_date), "customer": row.customer, "salesman": row.salesman or "",
         "department": row.department or "", "net": str(row.net), "received": str(row.received), "remaining": str(row.remaining)}}
        for row in snapshot.rows({seeded["book"]!r}, {code!r})]
snapshot.replace({seeded["company"]!r}, {seeded["book"]!r}, [row for row in rows if row["docnum"] == {first!r}],
                 frappe.utils.now_datetime().isoformat(), customer={code!r})
frappe.db.commit()
print(json.dumps(rows, default=str))
""")
    try:
        ways = {"name": [["text", f"collect {tag}"], ["postback", "a=col&s=method&v=%40cash"], ["text", "1000"], ["pick", date.today().isoformat()]],
                "button": [["postback", f"a=col&s=customer&v={code}"]], "invoice": [["text", first.lower()]]}
        out = {}
        for way, events in ways.items():
            ran = line_events(lab, site, [["postback", "a=col&s=start"], *events])["events"]
            out[way] = {"steps": [row["step"] for row in ran], "errors": [row["error"] for row in ran if row["error"]],
                        "picked": ran[1]["session"].get("picked"), "text": (ran[1]["messages"] or [{}])[-1].get("text", "")}
        # 停在收款方式这步（12-26）：打金额不当客户找、打没有的客户说没有这位客户，都照这一步再问；点【更换客户】回到选客户，再打字取消
        ran = line_events(lab, site, [["postback", "a=col&s=start"], ["text", code], ["text", "5,625.00"], ["text", f"zz-{tag}-none"]])["events"]
        ran += line_events(lab, site, [["postback", "a=col&s=change&v=" + str(ran[-1]["session"].get("turn") or "")], ["text", "ยกเลิก"]])["events"]
        out["back"] = {"steps": [row["step"] for row in ran], "errors": [row["error"] for row in ran if row["error"]],
                       "texts": ["\n".join(message.get("text", "") for message in row["messages"]) for row in ran],
                       "ends": [[item["action"].get("label") for item in ((row["messages"] or [{}])[-1].get("quickReply") or {}).get("items") or []][-2:]
                                for row in ran]}
        return out
    finally:
        lab.python(site, f"""
from pearnly_erp_portal.collection import snapshot
snapshot.replace({seeded["company"]!r}, {seeded["book"]!r}, json.loads({json.dumps(kept, ensure_ascii=False)!r}),
                 frappe.utils.now_datetime().isoformat(), customer={code!r})
frappe.db.commit()
print("{{}}")
""")


def _rows(lab, seeded, site) -> list:
    """这位客户此刻快照里的行（按读回的写法，可再落回去）。"""
    return lab.python(site, f"""
from pearnly_erp_portal.collection import snapshot
print(json.dumps([{{"docnum": row.docnum, "rectyp": row.rectyp, "docdat": str(row.doc_date), "customer": row.customer, "salesman": row.salesman or "",
                   "department": row.department or "", "net": str(row.net), "received": str(row.received), "remaining": str(row.remaining)}}
                  for row in snapshot.rows({seeded["book"]!r}, {seeded["customer"]!r})], default=str))
""")


def _land(seeded, rows) -> str:
    """站点里跑的一行：电脑按这位客户读回了 ``rows``。"""
    return (f"snapshot.replace({seeded['company']!r}, {seeded['book']!r}, json.loads({json.dumps(rows, ensure_ascii=False)!r}), "
            f"frappe.utils.now_datetime().isoformat(), customer={seeded['customer']!r}); frappe.db.commit()")


def _fresh(lab, manifest, seeded) -> dict:
    """D-123（12-26 真机）：上次读到的只有第一张，账套里又开了第二张。``read``：等到电脑读完（按请求主题叫醒的真路径）再出卡，两张都在；
    ``late``：等不到；``offline``：电脑没连——后两种列上次读到的那张、写明原因与时刻、不替人选。跑完快照回到两张。"""
    site, code = manifest["site"], seeded["customer"]
    kept = _rows(lab, seeded, site)
    first = [row for row in kept if row["docnum"] == seeded["invoices"][0]]
    done = f"""
def finished():
    now["state"] = snapshot.READY
    {_land(seeded, kept)}
    line_receipt.wake_topic("cc-request:" + snapshot.request_key({seeded["book"]!r}, {code!r}))
line_receipt.Timer = lambda seconds, function: types.SimpleNamespace(daemon=True, start=finished)
"""
    out = {}
    try:
        for way, state, extra in (("late", "reading", ""), ("offline", "offline", ""), ("read", "reading", done)):
            ran = line_events(lab, site, [["postback", "a=col&s=start"], ["text", code]], extra=f"""
{_land(seeded, first)}
now = {{"state": {state!r}}}
snapshot.request = lambda *args, **kwargs: now["state"]
{extra}""")["events"][-1]
            quick = ((ran["messages"] or [{}])[-1].get("quickReply") or {}).get("items") or []
            out[way] = {"step": ran["step"], "error": ran["error"], "order": ran["session"].get("order"), "picked": ran["session"].get("picked"),
                        "replies": len(ran["messages"]), "buttons": [item["action"].get("label") for item in quick],
                        "text": json.dumps(ran["messages"], ensure_ascii=False)}
        return out
    finally:
        lab.python(site, f"""
from pearnly_erp_portal.collection import snapshot
{_land(seeded, kept)}
print("{{}}")
""")


def cleanup(lab, manifest, params):
    restore(lab, manifest, params)


def steps(params, camera_code=None):
    # 11-14 真机：旧卡【编辑】整页打开旧地址，外壳把它当成不是本产品的页、换回首页。流程按真的进法走：登记里的 start 是
    # LINE 卡片同一个入口 `line_login.enter?to=/desk/pearnly-my-collections/<记录>`（已登录直接整页跳过去），这里不再在页面里切路由
    # 先截一张：收款日期框打开日历（LINE 选的那天、今天以后不能选，12-16）；设了 PEARNLY_FLOWS_SHOTS 才截
    return [{"name": "看收款日期", "shot": True, "file": "edit-date", "js": JS + """
const dialog=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.invoice_0&&cur_dialog, 25000);
if(!dialog) return {error:'no dialog', msg: msg()};
await idle();
const control=dialog.fields_dict.doc_date; control.$input.trigger('focus'); control.$input.trigger('click'); await sleep(900);
return {open: !!document.querySelector('.datepicker.active')};"""},
            {"name": "改草稿", "js": JS + f"""
window.cur_dialog?.fields_dict?.doc_date?.datepicker?.hide(); document.activeElement?.blur(); await sleep(300);
const dialog=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.invoice_0&&cur_dialog, 25000);
if(!dialog) return {{error:'no dialog', msg: msg()}};
await idle();
const before={{invoices:[dialog.get_value('invoice_0'), dialog.get_value('invoice_1')], cash: dialog.get_value('cash'),
              methods: Object.keys(dialog.fields_dict).filter(k=>k.startsWith('method_')).map(k=>dialog.fields_dict[k].df.label),
              salesman: dialog.get_value('salesman'), department: dialog.get_value('department'),
              day: dialog.get_value('doc_date'), max_day: dialog.fields_dict.doc_date.df.max_date
                && frappe.datetime.obj_to_str(dialog.fields_dict.doc_date.df.max_date)}};
await dialog.set_value('invoice_0', 900); await dialog.set_value('cash', 900); await dialog.set_value('salesman', 'S2'); await sleep(300);
dialog.get_primary_btn().click();
const closed=await until(()=>!dialog.display, 20000); await idle();
return {{before, closed: !!closed, msg: msg(), route: frappe.get_route(), path: location.pathname}};"""}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "改草稿"), {})
    before = seen.get("before") or {}
    single = {way: row for way, row in params["single"].items() if way != "back"}
    fresh = params["fresh"]
    back, party, first = params["single"]["back"], f"{params['customer']} flow collect {params['tag']}", params["invoices"][0]
    return [
        {"case": "a customer with one open invoice goes straight to the method question however chosen, then to the card",
         "seen": single, "ok": single["name"]["steps"] == ["customer", "method", "amount", "pick", "card"]
         and all(row["steps"][:2] == ["customer", "method"] and row["picked"] == params["invoices"][:1] and not row["errors"]
                 and row["text"].split("\n")[:2] == [party, f"{first} · 01/10/2569 · 未收 1,000.00"] for row in single.values())},
        {"case": "at the method step an amount or an unknown customer asks the step again, and change customer goes back", "seen": back,
         "ok": back["steps"] == ["customer", "method", "method", "method", "customer", ""] and not back["errors"]
         and all(back["ends"][at] == ["更换客户", "取消"] for at in (1, 2, 3)) and back["texts"][2].split("\n")[0] == party
         and back["texts"][3].split("\n")[0] == f"没有找到客户「zz-{params['tag']}-none」" and back["texts"][5] == "已取消"},
        {"case": "the invoice card waits for the read and has the invoice issued since the last one", "seen": fresh["read"],
         "ok": fresh["read"]["order"] == params["invoices"] and not fresh["read"]["picked"] and fresh["read"]["replies"] == 1
         and "上次读取" not in fresh["read"]["text"] and fresh["read"]["buttons"] == ["更换客户", "取消"] and not fresh["read"]["error"]},
        {"case": "when it cannot be read the last read is listed with the reason and time, and nothing is picked",
         "seen": {way: fresh[way] for way in ("late", "offline")},
         "ok": all(row["step"] == "invoices" and row["order"] == params["invoices"][:1] and not row["picked"] and not row["error"]
                   and row["replies"] == 1 and row["buttons"] == ["刷新", "更换客户", "取消"] for row in (fresh["late"], fresh["offline"]))
         and "正在读取 Express · 上次读取 " in fresh["late"]["text"] and "未连接电脑 · 上次读取 " in fresh["offline"]["text"]},
        {"case": "every LINE step was answered in order", "seen": {"steps": params["steps"], "errors": params["errors"]},
         "ok": params["steps"] == EXPECTED and not params["errors"]},
        {"case": "before the card the calendar opens on today and stops at today; tomorrow is asked again",
         "seen": {k: params.get(k) for k in ("picker", "today", "future_text")},
         "ok": "选择收款日期" in params["future_text"] and params["picker"] == {"type": "datetimepicker", "mode": "date", "initial": params["today"], "max": params["today"]}
         and "收款日期不能晚于今天" in params["future_text"]},
        {"case": "the card shows the picked earlier date", "seen": params["earlier"],
         "ok": "/".join(reversed(params["earlier"].split("-")))[:6] in params["card_text"]},
        {"case": "the card has confirm and withdraw for version 1",
         "seen": params["card_buttons"], "ok": any("s=ok" in d and "ver=1" in d and "k=" in d for d in params["card_buttons"])
         and any("s=wd" in d and "k=" in d for d in params["card_buttons"])},
        {"case": "the collector's menu has the collection tile and sales has none", "seen": params["menu"],
         "ok": params["menu"].get("variant") == "collection" and "collection" not in params["menu"].get("sales", "")},
        {"case": "the edit dialog shows the draft amounts", "seen": before,
         "ok": before.get("invoices") == [1000, 500] and before.get("cash") == 1000 and len(before.get("methods") or []) == 3
         and before.get("salesman") == "S1" and before.get("department") == params["department"]},
        {"case": "the edit dialog shows the picked date and its calendar stops at today",
         "seen": {k: before.get(k) for k in ("day", "max_day")},
         "ok": before.get("day") == params["earlier"] and before.get("max_day") == params["today"]},
        {"case": "saved", "seen": {k: seen.get(k) for k in ("closed", "msg", "error")}, "ok": bool(seen.get("closed"))},
        {"case": "the old edit address opened the record on the collections page (not the home page)",
         "seen": {k: seen.get(k) for k in ("route", "path", "error")},
         "ok": (seen.get("route") or [None])[0] == "pearnly-collections" and seen.get("path", "").startswith("/desk/pearnly-collections/")},
    ]


def verify(lab, manifest, params, camera_code=None):
    site, name = manifest["site"], params["name"]
    saved = _record(lab, site, name)
    # 旧卡（网页改草稿之前出的那张）上的【确认】：带那张卡的一次性确认号（11-13 起【确认】【撤回】都要它）
    old_ok = next((data for data in params["card_buttons"] if "s=ok" in data), f"a=col&s=ok&n={name}&ver=1")
    ran = line_events(lab, site, [["postback", old_ok],
                                  ["postback", f"a=col&s=ok&n={name}&ver=2", SALES_LINE],
                                  ["text", " OK "]])["events"]
    released = _record(lab, site, name)
    pending = ran[-1]["messages"]
    withdraw = [data for data in postbacks(pending) if "s=wd" in data]
    after = line_events(lab, site, [["postback", withdraw[0]]])["events"] if withdraw else []
    withdrawn = _record(lab, site, name)
    return [
        {"case": "the dialog saved version 2 with the new amounts", "seen": saved,
         "ok": saved["version"] == 2 and saved["invoices"] == {params["invoices"][0]: "900.00", params["invoices"][1]: "500.00"}
         and saved["cash"] == "900.00" and saved["status"] == "draft" and saved["salesman"] == "S2"},
        {"case": "the old card's confirm shows the new card instead of releasing", "seen": postbacks(ran[0]["messages"]),
         "ok": any(f"n={name}" in d and "ver=2" in d for d in postbacks(ran[0]["messages"])) and ran[0]["step"] == "card"},
        {"case": "someone without the collector post cannot confirm it", "seen": ran[1]["messages"][:1],
         "ok": ran[1]["handled"] and not ran[1]["error"]},
        {"case": "the picked earlier date is kept from the draft to the write payload",
         "seen": {k: released.get(k) for k in ("doc_date", "date_chosen", "payload_date")},
         "ok": saved["doc_date"] == params["earlier"] and saved["date_chosen"] == 1 and released["doc_date"] == params["earlier"]
         and released["payload_date"] == params["earlier"]},
        {"case": "typed ok released the shown version with the LINE event as consent", "seen": released,
         "ok": released["status"] == "queued" and released["consent"].startswith("line:flowevt") and bool(released["job"])},
        {"case": "the write payload names the edited salesman and the default department (not left to CC)",
         "seen": released["payload"], "ok": released["payload"].get("salesman") == "S2"
         and released["payload"].get("department") == params["department"] and bool(params["department"])},
        {"case": "the pending reply offers withdraw and withdrawing cancels the write", "seen": {"withdraw": withdraw, **withdrawn},
         "ok": bool(withdraw) and bool(after) and withdrawn["status"] == "withdrawn" and withdrawn["job_status"] == "cancelled"},
    ]


def _record(lab, site, name):
    return lab.python(site, f"""
doc = frappe.get_doc("ERP Collection", {name!r})
job = frappe.db.get_value("Pearnly CC Job", doc.job, ["status", "payload"], as_dict=True) if doc.job else None
payload = json.loads(job.payload or "{{}}") if job else {{}}
print(json.dumps({{"status": doc.status, "version": int(doc.draft_version or 0), "cash": "%.2f" % (doc.cash or 0),
                  "doc_date": str(doc.doc_date or ""), "date_chosen": int(doc.date_chosen or 0), "payload_date": str(payload.get("doc_date") or ""),
                  "invoices": {{row.docnum: "%.2f" % row.amount for row in doc.invoices}}, "consent": doc.consent_ref or "",
                  "job": doc.job or "", "job_status": job.status if job else "", "salesman": doc.salesman or "",
                  "payload": {{key: payload.get(key) for key in ("salesman", "department", "direction", "payload_version")}}}}))
""")

