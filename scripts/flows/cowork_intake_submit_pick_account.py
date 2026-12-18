"""流程用例：Cowork 录入编辑页「提交」一张没记账套的票（12-15「目录证据无效」修复，重试闭环）。

以前：LINE / CC 传进来没定去向的票、老票，在编辑页点「提交」时空着账套键发到服务端，回「目录证据无效，请刷新后重新选择」，
网页上又没有地方选账套，照做也过不去。现在：点「提交」当场弹「新建录入」同一个弹窗（只摆账套那几排，`account_only`），
选好按「继续」，这一下就推出去；推出去后去向由账本投影抄到票上。关掉弹窗 = 不推、票不变。

造数据同 `cowork_intake_submit`（本流程自己的连接名、账套键 FLOWPA 与公司税号），再登记一台能写这份账套的电脑（关着，
同 `cowork.office-writer`：Express 卡能选、推出去排队等开机）。四张票（都是识别好的进项税票，票上没有账套、录入目标为空）：
1. LINE 传进来、票上记了连接没记账套：提交 → 弹窗（连接锁住、不摆目标卡）→ 选年度 / 账套 → 推出去；
2. 票上连接也没记（老票 / CC 传进来没定去向）：提交 → 弹窗摆 ERP 卡，选 Express → 选账套 → 推出去；
   实验站点有别的流程建的连接，页面里把「主连接」指到本流程的连接（只改这一页的 `intake_targets.state`，产品代码不动）；
3. 打开编辑页后**刷新页面**再提交：同样弹窗、选完推出去（以前靠新上传那一轮的选择，刷新就没了）；
4. 提交 → 弹窗 → 关掉：不建推送记录、票上去向不变。
库里：1–3 各一条推送记录、账套键是 flowpa，票上 push_account_set 记成这份账套；4 没有推送记录、票上仍空。
部门（12-15 主会话定：这个弹窗也出部门格，票自己的进项 / 销项传进去；12-17 用户：不打星号；12-18 用户：有部门 =「不记部门」+ 各部门，
没有部门的账套网页这一格只有「不记部门」并预选）：这份账套造了两个部门（没有用法统计 = 不预填、可不选）；
1 在弹窗里选 FD1 → 票上记 FD1；2 出这一格但不选 → 票上不记部门（照旧口径）；4 选另一份没有部门的账套 FLOWPB → 只有「不记部门」、已选上。
不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import BASE, CLEANUP, LABEL, TAX  # noqa: E402
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork 录入编辑页「提交」没记账套的票：当场弹「新建录入」同一个弹窗选账套、选完这一下推出去，关掉不推；刷新后同样"
MY_LABEL = "Flow intake submit pick account"
MY_TAX = "0994000777039"
CASES = ("line", "bare", "reload", "close")


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWPA").replace("flowop", "flowpa")
            .replace(TAX, MY_TAX))


# 票上没有连接的那几张不会被 CLEANUP 按连接删到：按发票号前缀另删
EXTRA_CLEANUP = '''
def cleanup_bare(tag_prefix="FLOW-PA-"):
    names = frappe.get_all("Cowork OCR History", filters={"invoice_no": ["like", tag_prefix + "%"]}, pluck="name",
                           limit_page_length=50)
    if names:
        frappe.db.delete("Cowork OCR Correction", {"source_history": ["in", names]})
        frappe.db.delete("Cowork OCR History", {"name": ["in", names]})
    frappe.db.commit()
    return len(names)
'''

COMPUTER = '''
from pearnly_cowork.companion import credentials, heartbeat
mapping = {k: conf[k] for k in ("fallback_acc", "vat_input_acc", "ap_acc", "revenue_acc", "vat_output_acc", "ar_acc")}
made = credentials._register_device(conn["name"], "express", "admin@cowork.regression", uuid4().hex, uuid4().hex,
                                    "flow pick " + uuid4().hex[:6], False)
frappe.db.commit()
machine = credentials.authenticate(made["token"])
heartbeat._receive(machine, {"account_set": "FLOWPA", "express_root": "D:\\\\FLOWPA",
    "account_sets": [{"code": "FLOWPA", "name": "Flow operator 69", "path": "FLOWPA", "root": "D:\\\\FLOWPA",
                      "uid": "f10f0069-000000pa", "writable": True, "mapping": mapping, "company": "Flow Operator Co",
                      "tax_id": "0994000777039"},
                     # 没有部门主档的第二份账套（4 号票选它看部门格的空态）
                     {"code": "FLOWPB", "name": "Flow operator 69 B", "path": "FLOWPB", "root": "D:\\\\FLOWPA",
                      "uid": "f10f0069-000000pb", "writable": True, "mapping": mapping, "company": "Flow Operator Co",
                      "tax_id": "0994000777039"}],
    "accounts": [{"code": code} for code in ("A", "V", "P", "S", "O", "R", "5300")],
    "catalog": {"products": [], "customers": [], "suppliers": []}, "max_payload_version": 99})
frappe.db.commit()
# 这份账套的部门主档（同 CC 桌面版读回的样子）：弹窗里「部门」格据此出
from frappe.utils import now_datetime
from pearnly_cowork.connections import pool
pool.put_facts(frappe.get_doc("Cowork ERP Connection", conn["name"]), "FLOWPA",
               {"reported_departments": [{"code": "FD1", "name": "Flow dept 1"}, {"code": "FD2", "name": "Flow dept 2"}]},
               device="", routine=False, now=now_datetime())
# 第二份账套读过、一个部门都没有（4 号票选它：网页那一格只有「不记部门」并预选）
pool.put_facts(frappe.get_doc("Cowork ERP Connection", conn["name"]), "FLOWPB", {"reported_departments": []},
               device="", routine=False, now=now_datetime())
frappe.db.commit()
def bare(number, connection, source):
    """识别好的进项税票：票上没有账套、录入目标为空（LINE / CC 传进来没定去向、老票的样子）；``connection`` 给了才记连接。"""
    fields = {"direction": "purchase", "seller_name": "Flow seller", "seller_tax": "0107561000013", "buyer_tax": "0994000777039",
              "buyer_name": "Flow Operator Co", "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01",
              "document_type": "tax_invoice", "invoice_number": number}
    pages = [{"page_index": 1, "fields": fields}]
    made = storage.create_recognized(ws, pages, uuid4().hex, source=source, confidence="high", ai_raw=pages)
    frappe.db.set_value("Cowork OCR History", made["name"], {"push_connection": connection or "", "push_account_set": "",
                                                           "intake_target": ""}, update_modified=False)
    # 付款方式、费用科目记在账套记忆里（同复核页选过一次），推送准备才不停下等人选
    application.save_choices(made["name"], conn["name"], "FLOWPA", json.dumps([
        {"kind": "payment", "subject": "purchase|0107561000013", "value": "credit", "label": "Flow seller"},
        {"kind": "account", "subject": "purchase|0107561000013", "value": "5300", "label": "Flow seller"}]))
    frappe.db.set_value("Cowork OCR History", made["name"], {"push_connection": connection or "", "push_account_set": ""},
                        update_modified=False)
    frappe.db.commit()
    return made["name"]
'''


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], _mine(CLEANUP) + EXTRA_CLEANUP + "\ncleanup_bare()\n" + _mine(BASE) + COMPUTER + f"""
# 第二条连接（同标签，收尾按标签一起删）：站点上有几条连接时，没记连接的票网页不替人挑，弹窗摆 ERP 卡
connections.configure(ws, "express", uuid4().hex, {MY_LABEL!r}, {{"directions": "purchase"}}, users=["admin@cowork.regression"])
frappe.db.commit()
records = {{
    "line": bare("FLOW-PA-{tag}-1", conn["name"], "cowork_line"),
    "bare": bare("FLOW-PA-{tag}-2", "", "manual"),
    "reload": bare("FLOW-PA-{tag}-3", conn["name"], "cowork_line"),
    "close": bare("FLOW-PA-{tag}-4", conn["name"], "manual"),
}}
print(json.dumps({{"records": records, "connection": conn["name"]}}))
""")
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + EXTRA_CLEANUP + "\nprint(json.dumps({'gone': cleanup(), 'bare': cleanup_bare()}))")


# 弹窗里选这份账套：Express 先年度（数据文件夹）再账套；逐个年度试，直到账套下拉里有 flowpa
PICK = """
const pick_account_set=async(choose_express, dept, which='flowpa')=>{
  await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.year, 20000); await sleep(600);
  const d=cur_dialog; const seen={title: d.title, target_shown: !d.fields_dict.target.$wrapper.hasClass('hidden'),
    direction_shown: !d.fields_dict.direction.df.hidden};
  seen.cards=[...d.fields_dict.target.$wrapper.find('.pearnly-choice-card')].map(e=>e.dataset.value);
  if(choose_express&&seen.target_shown){ d.fields_dict.target.$wrapper.find('.pearnly-choice-card[data-value="express"]').trigger('click'); await sleep(1500); }
  await until(()=>(d.fields_dict.company.df.options||[]).length, 20000);
  for(const group of d.fields_dict.company.df.options){ d.set_value('company', group.value||group); await sleep(500);
    const hit=(d.fields_dict.year.df.options||[]).find(o=>new RegExp(which+'$','i').test(o.value||o)); if(hit){ d.set_value('year', hit.value||hit); break; } }
  await sleep(600); seen.year=d.get_value('year');
  for(let i=0;i<30&&d.fields_dict.department.df.hidden;i++) await sleep(500);
  seen.department_shown=!d.fields_dict.department.df.hidden;
  seen.department_options=(d.fields_dict.department.df.options||[]).map(o=>o.value||o);
  seen.department_reqd=Boolean(d.fields_dict.department.df.reqd);
  if(dept&&seen.department_shown){ d.set_value('department', dept); await sleep(500); }
  seen.department=d.get_value('department')||'';
  seen.continue_enabled=!d.get_primary_btn().prop('disabled'); return seen; };
"""


READY = """
await until(()=>window.frappe&&frappe.pearnly&&frappe.pearnly.intake_targets&&frappe.pearnly.intake_create, 40000); await idle();
"""


def _open(record):
    return READY + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
"""


def _after(record):
    return f"""
await sleep(800); await until(()=>!document.querySelector('.freeze-message-container'), 40000); await idle(); await sleep(800);
const said=[...document.querySelectorAll('.modal.show .msgprint')].map(e=>e.innerText.trim()).filter(Boolean).join(' / ');
frappe.msg_dialog?.hide?.(); await sleep(300);
const detail=await call('pearnly_cowork.history.api.detail', {{name: {record}}}, 'GET');
return {{via, seen, said, push: detail&&{{status: detail.last_push_status, reason: detail.last_push_reason, record: detail.last_push_record||'',
  account: detail.push_account_set||''}}}};"""


def _submit_and_pick(record, choose_express=False, dept=""):
    return PICK + f"""
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button', head: all('.page-head button').map(b=>b.innerText.trim())}};
const seen=await pick_account_set({str(choose_express).lower()}, {dept!r});
cur_dialog.get_primary_btn().click();
""" + _after(record)


def steps(params, camera_code=None):
    records = {key: js_value(value) for key, value in params["records"].items()}
    connection = js_value(params["connection"])
    # 票上没连接的那张：实验站点有别的流程建的连接，把这一页的「主连接」指到本流程的连接（只改页面里的取数，产品代码不动）
    main_is_mine = f"""
const _state_pa=frappe.pearnly.intake_targets.state;
frappe.pearnly.intake_targets.state=(fixed)=>_state_pa(fixed||{{express: {connection}}});
"""
    return [
        {"name": "LINE 传进来、只记了连接", "shot": True, "file": "1-line", "js": JS + ACTION + _open(records["line"])
         + _submit_and_pick(records["line"], dept="FD1")},
        {"name": "连接也没记", "shot": True, "file": "2-bare", "js": JS + ACTION + _open(records["bare"]) + main_is_mine
         + _submit_and_pick(records["bare"], choose_express=True)},
        # 刷新会打断正在跑的脚本：一步打开后安排刷新，下一步等刷新完的页面就绪再提交（本页没有新上传那一轮的选择）
        {"name": "打开后刷新页面", "shot": False, "file": "3-reload-open", "js": JS + ACTION + _open(records["reload"])
         + "setTimeout(()=>location.reload(), 50); return {reloading: true};", "wait_ms": 6000},
        {"name": "刷新页面后再提交", "shot": True, "file": "3-reload", "js": JS + ACTION + READY + f"""
await until(()=>frappe.get_route()[2]==={records['reload']}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 40000);
await idle(); await sleep(800);
const fresh=!frappe.pearnly.intake_choice;
""" + _submit_and_pick(records["reload"]).replace("const seen=await pick_account_set(false, '');",
                                               "const seen={...await pick_account_set(false, ''), fresh};")},
        {"name": "弹窗关掉", "shot": True, "file": "4-close", "js": JS + ACTION + _open(records["close"]) + PICK + f"""
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button'}};
await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.year, 20000); await sleep(600);
await sleep(600);
const seen={{title: cur_dialog.title, ...await pick_account_set(false, '', 'flowpb')}}; cur_dialog.hide();
""" + _after(records["close"])},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    line, bare, reload, close = (by.get(name) or {} for name in
                                 ("LINE 传进来、只记了连接", "连接也没记", "刷新页面后再提交", "弹窗关掉"))
    pushed = lambda got: bool((got.get("push") or {}).get("record")) and (got.get("push") or {}).get("account", "").lower() == "flowpa"
    no_refresh_text = lambda got: "evidence" not in str(got.get("said")) and "目录证据" not in str(got.get("said"))
    return [
        {"case": "只记了连接：弹窗锁住连接、不摆目标卡和进项 / 销项，选完「继续」可点", "seen": line.get("seen"),
         "ok": (line.get("seen") or {}).get("target_shown") is False and (line.get("seen") or {}).get("direction_shown") is False
         and bool((line.get("seen") or {}).get("continue_enabled"))},
        {"case": "只记了连接：弹窗按票上的进项出部门格，选项是「不记部门」+ 这份账套的部门、不打星号，选了 FD1",
         "seen": line.get("seen"), "ok": (line.get("seen") or {}).get("department_shown") is True
         and (line.get("seen") or {}).get("department_options") == ["__none__", "FD1", "FD2"]
         and (line.get("seen") or {}).get("department_reqd") is False
         and (line.get("seen") or {}).get("department") == "FD1"},
        {"case": "连接也没记：选 Express 和账套后同样出部门格，没有用法统计时不预填、不选也能「继续」",
         "seen": bare.get("seen"), "ok": (bare.get("seen") or {}).get("department_shown") is True
         and not (bare.get("seen") or {}).get("department") and bool((bare.get("seen") or {}).get("continue_enabled"))},
        {"case": "账套没有部门（FLOWPB）：部门格照样出、只有「不记部门」且已选上，「继续」可点",
         "seen": close.get("seen"), "ok": (close.get("seen") or {}).get("department_shown") is True
         and (close.get("seen") or {}).get("department_options") == ["__none__"]
         and (close.get("seen") or {}).get("department") == "__none__"
         and bool((close.get("seen") or {}).get("continue_enabled"))},
        {"case": "只记了连接：选完这一下推出去，票上记成这份账套，没有「目录证据无效」", "seen": line,
         "ok": pushed(line) and no_refresh_text(line)},
        # 造数据建了第二条连接：没记连接的票网页不替人挑，弹窗摆 ERP 卡（不含仅识别）
        {"case": "连接也没记：几条连接时弹窗摆 ERP 卡、不含仅识别，选 Express 和账套后推出去", "seen": bare,
         "ok": (bare.get("seen") or {}).get("target_shown") is True and "none" not in ((bare.get("seen") or {}).get("cards") or [])
         and pushed(bare) and no_refresh_text(bare)},
        {"case": "刷新页面后再提交：同样弹窗、选完推出去", "seen": reload, "ok": pushed(reload) and no_refresh_text(reload)},
        {"case": "弹窗关掉：不推，票上没有推送记录、去向仍空", "seen": close,
         "ok": bool(close.get("via")) and not (close.get("push") or {}).get("record") and not (close.get("push") or {}).get("account")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
records = {params['records']!r}
out = {{}}
for key, name in records.items():
    rows = frappe.get_all("Cowork Push Record", filters={{"history": name}}, fields=["name", "status", "account_key", "connection"])
    doc = frappe.db.get_value("Cowork OCR History", name, ["push_connection", "push_account_set", "push_department"], as_dict=True) or {{}}
    out[key] = {{"rows": rows, "ticket": doc}}
print(json.dumps(out, default=str))
""")
    want = params["connection"]
    good = lambda key: (len(got[key]["rows"]) == 1 and (got[key]["rows"][0]["account_key"] or "").lower() == "flowpa"
                        and got[key]["rows"][0]["connection"] == want
                        and (got[key]["ticket"].get("push_account_set") or "").lower() == "flowpa")
    checks = [{"case": f"{key}：一条推送记录、推往本流程连接的 flowpa，票上去向记成它", "saved": got[key], "ok": good(key)}
              for key in ("line", "bare", "reload")]
    checks.append({"case": "line：弹窗里选的部门 FD1 记在票上（推送时按它写）；bare 留空，票上不记部门（用户 12-17：留空 = 不记部门）",
                   "saved": [got["line"], got["bare"]],
                   "ok": got["line"]["ticket"].get("push_department") == "FD1" and not got["bare"]["ticket"].get("push_department")})
    checks.append({"case": "close：没有推送记录、票上去向仍空", "saved": got["close"],
                   "ok": not got["close"]["rows"] and not got["close"]["ticket"].get("push_account_set")})
    cleanup(lab, manifest, params)
    return checks
