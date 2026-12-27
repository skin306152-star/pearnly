"""流程用例：ERP 部门主档（2026-12-22，公司下面的主档，照 Express 的部门表）。

- 没接账本的公司（老数据）：页头有「新建部门」，新建一个 → 列表里出现、库里记下；同一个代码再建被拒；搜索按代码找得到。
- 接了 Express 的公司（新开户）：部门从账本读回（这里按正式落库函数 `express.masters._departments` 落两个），页头没有「新建部门」，
  打开一行各栏只读、保存键不可点；接口直接新建同样被拒（服务端拦，不靠页面隐藏）。
  12-24（真机 D 项）：单据里的部门、仓库选择框打字后下拉里没有「新建」（没接账本的公司有）；原生接口新建、改名、删除都被拒，
  没接账本时自己建的那条也改不了名、只能停用。仓库同一口径（D-84）：原生接口新建、给自己建的仓改名改编号都被拒。
- 选择框（D-83 尾巴）：部门、仓库、客户、供应商、物料、物料分类、采购分类、收银台、公司、车辆（按台）的下拉里，名称下面那行与末尾的
  筛选说明都不出内部编号；打记录号照样搜得到，选中后框里显示名称、值是那一条的记录号。
"""
from __future__ import annotations

import json
import uuid

TITLE = "ERP 部门主档：自建公司新建 / 查重 / 搜索，接账本的公司只读"
IDLE = ("const idle=async()=>{let q=0;for(let k=0;k<80&&q<2;k++){await new Promise(r=>setTimeout(r,250));q=($.active===0)?q+1:0;}};")
CAPTURE = ("window.__dlgs=window.__dlgs||[];if(!frappe.ui.Dialog.prototype.__cap){const o=frappe.ui.Dialog.prototype.show;"
           "frappe.ui.Dialog.prototype.show=function(){window.__dlgs.push(this);return o.apply(this,arguments)};frappe.ui.Dialog.prototype.__cap=1;}")
API = "pearnly_erp_portal.masters.departments."
CODES = "[...document.querySelectorAll('.result .list-row-container [data-fieldname=\"department_code\"]')].filter(e=>!e.closest('.list-row-head')).map(e=>e.textContent.trim())"
# 真的原生选择框：建一格、打字、等下拉出来，读它的候选（`_list`；动作项的值以 `__link_option` 结尾）
# 原生那行「已按 … 筛选」的说明（`filter_description__link_option`）不是动作，不算
PICKER = ("const pick=async(doctype,text)=>{const box=$('<div>').appendTo(document.body);"
          "const c=frappe.ui.form.make_control({df:{fieldtype:'Link',options:doctype,fieldname:'flow_pick',label:'x'},parent:box,render_input:true});"
          "c.$input.trigger('focus'); c.$input.val(text).trigger('input'); await new Promise(r=>setTimeout(r,1500)); await idle();"
          "const list=(c.awesomplete&&c.awesomplete._list)||[]; const out={rows:list.length,"
          # 露出内部编号的行：说明里带着这一条自己的记录号；标题就是记录号（没开显示名称的主档）；或筛选说明里有 CO-… / WH-… 这类记录号
          " ids:list.filter(i=>String(i.description||'').split(', ').includes(i.value)"
          "||(!String(i.value).endsWith('__link_option')&&(!i.label||i.label===i.value)&&/^[A-Z]+-[\\d-]+$/.test(i.value))||(i.value==='filter_description__link_option'&&/\\b(CO|WH|DEP|CUS|SUP|PRD|SRL)-[\\d-]+/.test(i.html||''))).map(i=>i.description||i.html),"
          " actions:list.map(i=>String(i&&i.value||'')).filter(v=>v.endsWith('__link_option')&&v!=='filter_description__link_option')}; box.remove(); return out;};")
# 按记录号打字：下拉里找得到那一条、标签是名称；选中后值是记录号、框里显示的是名称
BY_ID = ("const by_id=async(doctype,label_field)=>{const row=(await frappe.db.get_list(doctype,{fields:['name',label_field],limit:1}))[0];"
         "if(!row) return {error:'no row'}; const box=$('<div>').appendTo(document.body);"
         "const c=frappe.ui.form.make_control({df:{fieldtype:'Link',options:doctype,fieldname:'flow_pick',label:'x'},parent:box,render_input:true});"
         "c.$input.trigger('focus'); c.$input.val(row.name.toLowerCase()).trigger('input'); await new Promise(r=>setTimeout(r,1500)); await idle();"
         "const list=(c.awesomplete&&c.awesomplete._list)||[]; const hit=list.find(i=>i.value===row.name);"
         "await c.set_value(row.name); await idle(); const out={found:!!hit, label:hit&&hit.label===row[label_field],"
         " value:c.get_value()===row.name, shown:c.$input.val()===row[label_field]}; box.remove(); return out;};")
# 直接打原生接口看服务端收不收：不走 frappe.call，它遇到 403 的全局处理会把页面带走，后面的步骤就断了（12-24 夜）
NATIVE = ("const native=(method,args)=>fetch('/api/method/'+method,{method:'POST',credentials:'same-origin',"
          "headers:{'Content-Type':'application/json','Accept':'application/json','X-Frappe-CSRF-Token':frappe.csrf_token},"
          "body:JSON.stringify(args)}).then(r=>r.ok,()=>false);")
# 从点开这一页到列表加载完，每一帧看一次右上角有没有「新建」（D-127：接了账本的公司先画出来、列表回来才收掉，闪一下）。
# 先离开这一页、丢掉建好的页面，再打开就是第一次打开的样子。STALE：启动数据改回「没接账本」（刚接上、没刷新过页面，D-154）
WATCH = ("frappe.set_route('pearnly-home'); await new Promise(r=>setTimeout(r,800)); await idle();"
         "$(frappe.pages['pearnly-departments']).remove(); delete frappe.pages['pearnly-departments'];"
         "let seen=0,frames=0,on=true; const look=()=>{const b=frappe.pages['pearnly-departments']?.page?.btn_primary; frames++;"
         " if(b&&b.is(':visible')) seen++; if(on) requestAnimationFrame(look);}; look();"
         "frappe.set_route('pearnly-departments'); for(let k=0;k<80&&!document.querySelector('.page-container[data-page-route=\"pearnly-departments\"] .list-row-container');k++) await new Promise(r=>setTimeout(r,250));"
         "await idle(); on=false; return {seen, frames, listed: !!document.querySelector('.page-container[data-page-route=\"pearnly-departments\"] .list-row-container')};")
STALE = ("const row=frappe.pearnly.current_company(), was={departments_managed:row.departments_managed, warehouses_ledger:row.warehouses_ledger};"
         "const stale=()=>Object.assign(row,{departments_managed:false, warehouses_ledger:''});")


def watch(route) -> str:
    return WATCH.replace("pearnly-departments", route)


PRIMARY = "(()=>{const b=frappe.pages['pearnly-departments'].page.btn_primary;return !!(b&&b.is(':visible'));})()"


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    tag = uuid.uuid4().hex[:3].upper()
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import masters, push
from pearnly_erp_portal.masters import company as companies
frappe.set_user("admin@erp.regression")
companies.set_active_company({company!r})
linked = bool(push.linked({company!r}))
synced = []
if linked:
    masters._departments({company!r}, "FLOW", {{"departments": [{{"code": "F1", "name": "ฝ่ายขาย", "short": "ขาย"}},
                                                               {{"code": "F2", "name": "ฝ่ายบัญชี", "short": "บัญชี"}}]}})
    frappe.db.commit()
    synced = ["F1", "F2"]
    # 没接账本时自己建、账本里没有的那一条（同步自己写才建得出来）
    if not frappe.db.exists("ERP Department", {{"company": {company!r}, "department_code": "OWN1"}}):
        own = frappe.get_doc({{"doctype": "ERP Department", "company": {company!r}, "department_code": "OWN1",
                              "department_name": "Built before the books"}})
        own.flags.express_sync = True
        own.insert(ignore_permissions=True)
        frappe.db.commit()
    # 仓库同样留一个没接账本时自己建的（停用着，不进别的流程的仓库清单）
    if not frappe.db.exists("ERP Warehouse", {{"company": {company!r}, "warehouse_name": "OWNWH"}}):
        own = frappe.get_doc({{"doctype": "ERP Warehouse", "company": {company!r}, "warehouse_name": "OWNWH", "is_active": 0}})
        own.flags.express_sync = True
        own.insert(ignore_permissions=True)
        frappe.db.commit()
print(json.dumps({{"linked": linked, "synced": synced}}))
""")
    return {**out, "company": company, "code": "D" + tag, "name": "แผนกทดสอบ " + tag, "cases": []}


def steps(params, camera_code=None):
    code, name = json.dumps(params["code"]), json.dumps(params["name"])
    create = (f"const made=await new Promise(done=>frappe.call({{method:'{API}api_create_department', type:'POST',"
              f" args:{{company:frappe.boot.pearnly_company, department_code:{code}, department_name:{name}}},"
              " callback:r=>done({ok:true, name:(r.message||{}).name}), error:r=>done({ok:false})}));")
    if params["linked"]:
        first = json.dumps(params["synced"][0])
        return [
            {"name": "页面", "js": IDLE + CAPTURE + f"await idle(); return {{primary: {PRIMARY}, codes: {CODES}}};"},
            {"name": "从打开到加载完", "js": IDLE + WATCH},
            {"name": "启动数据是旧的 · 部门", "js": IDLE + STALE + "stale(); " + WATCH},
            {"name": "启动数据是旧的 · 仓库", "js": IDLE + STALE + "stale(); " + watch("pearnly-warehouses")},
            {"name": "启动数据是旧的 · 选择框新建仓库", "js": IDLE + STALE + "stale(); const n=window.__dlgs.length;"
             "const d=await frappe.pearnly.link_editors['ERP Warehouse']({}); await idle();"
             "const out={message:(d&&d.$wrapper?d.$wrapper.text():'').trim().length>0, form: window.__dlgs.slice(n).some(x=>x.fields_dict.warehouse_name),"
             " ledger: frappe.pearnly.warehouse_ledger()===was.warehouses_ledger};"
             "await new Promise(r=>setTimeout(r,600)); d&&d.hide&&d.hide(); Object.assign(row,was);"
             "frappe.set_route('pearnly-departments'); await new Promise(r=>setTimeout(r,800)); await idle(); return out;"},
            {"name": "打开读回的部门", "js": IDLE +
             f"const cell=[...document.querySelectorAll('.result .list-row-container [data-fieldname=\"department_code\"]')].find(e=>e.textContent.trim()==={first});"
             "if(!cell) return {error:'synced row not found'}; const n=window.__dlgs.length; (cell.querySelector('a')||cell).click();"
             "for(let k=0;k<40&&window.__dlgs.length===n;k++) await new Promise(r=>setTimeout(r,250));"
             "const d=window.__dlgs[window.__dlgs.length-1]; if(!d||!d.fields_dict.department_code) return {error:'no department dialog'};"
             "const out={read_only:['department_code','department_name','name_alt','short_name','is_active'].every(f=>!!d.fields_dict[f].df.read_only),"
             " save_disabled: !!d.get_primary_btn().prop('disabled')}; d.hide(); return out;"},
            {"name": "选择框新建", "js": IDLE + "const n=window.__dlgs.length; const d=await frappe.pearnly.link_editors['ERP Department']({}); await idle();"
             "const out={message:(d&&d.$wrapper?d.$wrapper.text():'').trim().length>0, form: window.__dlgs.slice(n).some(x=>x.fields_dict.department_code)};"
             "await new Promise(r=>setTimeout(r,600)); d&&d.hide&&d.hide(); return out;"},
            {"name": "接口新建", "js": IDLE + create + "return made;"},
            {"name": "选择框下拉", "js": IDLE + PICKER + "return {can: frappe.pearnly.link_can_create('ERP Department'),"
             " department: await pick('ERP Department','F'), warehouse: await pick('ERP Warehouse',''),"
             " customer: await pick('ERP Customer',''), supplier: await pick('ERP Supplier',''), product: await pick('ERP Product',''),"
             " product_category: await pick('ERP Product Category',''), purchase_category: await pick('ERP Purchase Category',''),"
             " terminal: await pick('ERP POS Terminal',''), company: await pick('ERP Company',''), serial: await pick('ERP Serial No','')};"},
            {"name": "按记录号选", "js": IDLE + BY_ID + "return {department: await by_id('ERP Department','department_name')};"},
            {"name": "仓库原生接口", "js": IDLE + NATIVE +
             "const own=(await frappe.db.get_value('ERP Warehouse',{company:frappe.boot.pearnly_company,warehouse_name:'OWNWH'},'name')).message.name;"
             "const set=(fieldname,value)=>native('frappe.client.set_value',{doctype:'ERP Warehouse',name:own,fieldname,value});"
             "const add=doc=>native('frappe.client.insert',{doc:{doctype:'ERP Warehouse',company:frappe.boot.pearnly_company,warehouse_name:'ZZWH',is_active:1,...doc}});"
             "return {insert: await add({}), forged: await add({flags:{express_sync:1,company_setup:1}}), rename: await set('warehouse_name','renamed'),"
             " recode: await set('warehouse_code','ZZ'), note: await set('note','kept')};"},
            {"name": "原生接口", "js": IDLE + NATIVE +
             "const find=async code=>(await frappe.db.get_value('ERP Department',{company:frappe.boot.pearnly_company,department_code:code},'name')).message.name;"
             f"const synced=await find({first}), own=await find('OWN1');"
             "return {insert: await native('frappe.client.insert',{doc:{doctype:'ERP Department',company:frappe.boot.pearnly_company,department_code:'ZZ9',department_name:'x'}}),"
             " rename_synced: await native('frappe.client.set_value',{doctype:'ERP Department',name:synced,fieldname:'department_name',value:'renamed'}),"
             " rename_own: await native('frappe.client.set_value',{doctype:'ERP Department',name:own,fieldname:'department_name',value:'renamed'}),"
             " recode_own: await native('frappe.client.set_value',{doctype:'ERP Department',name:own,fieldname:'department_code',value:'OWN2'}),"
             " delete_synced: await native('frappe.client.delete',{doctype:'ERP Department',name:synced}),"
             " delete_own: await native('frappe.client.delete',{doctype:'ERP Department',name:own}),"
             " retire_own: await native('frappe.client.set_value',{doctype:'ERP Department',name:own,fieldname:'is_active',value:0})};"},
        ]
    return [
        {"name": "页面", "js": IDLE + CAPTURE + f"await idle(); return {{primary: {PRIMARY}, codes: {CODES}}};"},
        {"name": "新建部门", "js": IDLE +
         "const n=window.__dlgs.length; frappe.pages['pearnly-departments'].page.btn_primary.trigger('click');"
         "for(let k=0;k<40&&window.__dlgs.length===n;k++) await new Promise(r=>setTimeout(r,250));"
         "const d=window.__dlgs[window.__dlgs.length-1]; if(!d||!d.fields_dict.department_code) return {error:'no department dialog'};"
         "await new Promise(r=>setTimeout(r,600));"  # 淡入动画没完时原生弹窗不理会关闭（脚本比人快）
         f"await d.set_value('department_code', {code}); await d.set_value('department_name', {name});"
         "d.get_primary_btn().trigger('click'); for(let k=0;k<40&&d.$wrapper.is(':visible');k++) await new Promise(r=>setTimeout(r,250)); await idle();"
         f"return {{closed: !d.$wrapper.is(':visible'), codes: {CODES}}};"},
        {"name": "搜索", "js": IDLE +
         f"const q=frappe.pages['pearnly-departments'].page.fields_dict.q; await q.set_value({code}); await new Promise(r=>setTimeout(r,600)); await idle();"
         f"const found={CODES}; await q.set_value(''); await idle(); return {{codes: found}};"},
        {"name": "接口新建", "js": IDLE + create + "return made;"},
        {"name": "仓库页", "js": IDLE + watch("pearnly-warehouses").replace("return {seen,", "return {primary: !!frappe.pages['pearnly-warehouses'].page.btn_primary?.is(':visible'), seen,")
         .replace("await idle(); on=false;", "await idle(); await new Promise(r=>setTimeout(r,500)); on=false;")},
        {"name": "选择框下拉", "js": IDLE + PICKER + "return {can: frappe.pearnly.link_can_create('ERP Department'),"
         f" department: await pick('ERP Department',{code})}};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    page, again = by.get("页面", {}), by.get("接口新建", {})
    if params["linked"]:
        opened = by.get("打开读回的部门", {})
        return [
            {"case": "no New button, synced rows listed", "seen": page,
             "ok": page.get("primary") is False and set(params["synced"]) <= set(page.get("codes") or [])},
            {"case": "the New button never shows while the page loads", "seen": by.get("从打开到加载完"),
             "ok": by.get("从打开到加载完", {}).get("listed") is True and by.get("从打开到加载完", {}).get("frames", 0) > 5
             and by.get("从打开到加载完", {}).get("seen") == 0},
            *[{"case": f"just linked, page not reloaded: {step} never shows New", "seen": by.get("启动数据是旧的 · " + step),
               "ok": by.get("启动数据是旧的 · " + step, {}).get("listed") is True and by.get("启动数据是旧的 · " + step, {}).get("frames", 0) > 5
               and by.get("启动数据是旧的 · " + step, {}).get("seen") == 0} for step in ("部门", "仓库")],
            {"case": "just linked, page not reloaded: New warehouse from a picker says where to create it", "seen": by.get("启动数据是旧的 · 选择框新建仓库"),
             "ok": by.get("启动数据是旧的 · 选择框新建仓库") == {"message": True, "form": False, "ledger": True}},
            {"case": "synced department is read-only", "seen": opened,
             "ok": opened.get("read_only") is True and opened.get("save_disabled") is True},
            {"case": "New from a picker says where to create it, no form", "seen": by.get("选择框新建"),
             "ok": by.get("选择框新建") == {"message": True, "form": False}},
            {"case": "server refuses a new department", "seen": again, "ok": again.get("ok") is False},
            {"case": "pickers list rows but offer no New (department, warehouse)", "seen": by.get("选择框下拉"),
             "ok": by.get("选择框下拉", {}).get("can") is False
             and all((by.get("选择框下拉", {}).get(kind) or {}).get("rows", 0) > 0
                     and (by.get("选择框下拉", {}).get(kind) or {}).get("actions") == [] for kind in ("department", "warehouse"))},
            {"case": "pickers never show an internal record number", "seen": by.get("选择框下拉"),
             "ok": all((by.get("选择框下拉", {}).get(kind) or {}).get("ids") == []
                       for kind in ("department", "warehouse", "customer", "supplier", "product", "product_category",
                                    "purchase_category", "terminal", "company", "serial"))},
            {"case": "typing a record number finds it; the box shows the name and keeps the record", "seen": by.get("按记录号选"),
             "ok": (by.get("按记录号选") or {}).get("department") == {"found": True, "label": True, "value": True, "shown": True}},
            {"case": "native insert and rename of a warehouse refused; its note can change", "seen": by.get("仓库原生接口"),
             "ok": by.get("仓库原生接口") == {"insert": False, "forged": False, "rename": False, "recode": False, "note": True}},
            {"case": "native insert, rename and delete refused; retiring an own row allowed", "seen": by.get("原生接口"),
             "ok": by.get("原生接口") == {"insert": False, "rename_synced": False, "rename_own": False, "recode_own": False,
                                       "delete_synced": False, "delete_own": False, "retire_own": True}},
        ]
    made, found = by.get("新建部门", {}), by.get("搜索", {})
    return [
        {"case": "New button shown", "seen": page, "ok": page.get("primary") is True},
        {"case": "created and listed", "seen": made, "ok": made.get("closed") is True and params["code"] in (made.get("codes") or [])},
        {"case": "found by code", "seen": found, "ok": found.get("codes") == [params["code"]]},
        {"case": "same code refused", "seen": again, "ok": again.get("ok") is False},
        {"case": "the warehouse page still offers New", "seen": by.get("仓库页"),
         "ok": by.get("仓库页", {}).get("listed") is True and by.get("仓库页", {}).get("primary") is True},
        {"case": "picker offers New", "seen": by.get("选择框下拉"),
         "ok": by.get("选择框下拉", {}).get("can") is True
         and (by.get("选择框下拉", {}).get("department") or {}).get("actions") == ["pearnly_create__link_option"]},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("ERP Department", filters={{"company": {params['company']!r}, "department_code": {params['code']!r}}},
                      fields=["department_name", "is_active", "ledger"])
synced = frappe.get_all("ERP Department", filters={{"company": {params['company']!r}, "express_code": ["in", {params['synced']!r} or [""]]}},
                        fields=["department_code", "department_name", "ledger", "short_name", "is_active"], order_by="department_code asc")
own = frappe.get_all("ERP Department", filters={{"company": {params['company']!r}, "department_code": ["in", ["OWN1", "OWN2", "ZZ9"]]}},
                     fields=["department_code", "department_name", "is_active"])
stores = frappe.get_all("ERP Warehouse", filters={{"company": {params['company']!r}, "warehouse_name": ["in", ["OWNWH", "ZZWH", "renamed"]]}},
                        fields=["warehouse_name", "warehouse_code"])
print(json.dumps({{"rows": rows, "synced": synced, "own": own, "stores": stores}}))
""")
    if params["linked"]:
        return [{"case": "nothing created, synced rows kept", "saved": got,
                 "ok": got["rows"] == [] and [r["department_code"] for r in got["synced"]] == params["synced"]
                 and all(r["ledger"] == "express" and r["is_active"] == 1 and r["short_name"] for r in got["synced"])
                 and "renamed" not in [r["department_name"] for r in got["synced"]]
                 and [(row["warehouse_name"], row["warehouse_code"] or "") for row in got["stores"]] == [("OWNWH", "")]
                 and got["own"] == [{"department_code": "OWN1", "department_name": "Built before the books", "is_active": 0}]}]
    return [{"case": "exactly one row saved", "saved": got,
             "ok": len(got["rows"]) == 1 and got["rows"][0]["department_name"] == params["name"]
             and got["rows"][0]["is_active"] == 1 and not got["rows"][0]["ledger"]}]
