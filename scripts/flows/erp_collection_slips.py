"""流程用例：「销售 → 收款」按日期筛选与下载收款凭证，下载与列表同一范围：收款员只有自己的（用户 12-23）。

页面（收款员；电脑与手机宽度各一遍）：列表上方选收款日期 / 录入日期、填开始与结束两格——同一天只出那一天、录入日期按整天算、
清空后恢复；页头【下载收款凭证】→ 弹窗打开时四格日期都是当天、收款员「全部」，改了收款日期，没动过的录入日期自动清空；按收款日期、
录入日期、收款员各下一次、组合一次，收款员「全部」一次，一条都没有就在弹窗里说、不出包。每个包都解开，图名与内容、汇总表的行数逐一核对。
清单与原来单独的「导出」一样全（用户 12-27）：三张表的列逐列核对，内容逐格核对。列表按状态、日期筛着又搜着单号时，弹窗照样是默认的几格，下到的是当天全部，不是列表上那几条；状态、来源在弹窗里选，选项同列表筛选（用户 12-27）。
另有一天 1200 条（多过原来「导出」当场给的条数）：请求立刻返回、后台做完，三张表一行不少、次序一致。
再有一天只有一条收款、带 1500 张凭证：做完的包一张不少、提示收掉；提示后面若跟了张数，只增不减、总数对（图在本机盘上时不到 2 秒
就做完，看不到张数；01-02 把取图放慢实测过，见 docs/work/2027-01-02-export-progress.md）。
同几天里另有同事录的两笔（带凭证）：页面上的列表、收款员下拉、每个包都没有它们。
之后按各人自己的登录会话真发请求：收款员与只勾了「团队管理」、没勾「看全部记录」的管理员只下得到自己的，点名要同事的一条都没有；主账号与勾了
「看全部记录」的下得到全部，收款员下拉也是全部；每个人下到的与自己列表上看到的是同几条。

数据只给本次（客户码 ``CF<tag>``，日期放在别的流程不用的 2026 年 2 月），`cleanup` 连凭证与导出任务一起删。
"""
from __future__ import annotations

import base64
import io
import json
import re
import sys
import uuid
import zipfile
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collection_lib import COLLECTOR, PIXEL, restore, seed  # noqa: E402
from desk_list import workbook_text  # noqa: E402
from erp_lib import JS  # noqa: E402

TITLE = "收款列表按日期筛选 → 下载收款凭证（三个条件任意组合、只要一天、没有符合的）"
# 同事、主账号、勾了「看全部记录」的、只勾了「团队管理」的管理员（用户 12-23：没勾「看全部记录」也只有自己的）
COLLEAGUE, OWNER, SEES_ALL, MANAGER = ("collector2@erp.regression", "admin@erp.regression", "collector3@erp.regression",
                                       "collector4@erp.regression")
# 键 → (收款日期, 录入时刻, 收款员, Express 单号, 现金, 几张转账凭证, 状态)；单号里的 T 换成本次标记，日期空着的是当天
ROWS = {
    "slip": ("2026-02-10", "2026-02-10 00:00:00", COLLECTOR, "RET1", 0, 1, "written"),
    "cash": ("2026-02-10", "2026-02-10 23:59:59.999999", COLLECTOR, "RET2", 50, 0, "queued"),
    "two": ("2026-02-11", "2026-02-11 00:00:00", COLLECTOR, "RET3", 0, 2, "written"),
    "mixed": ("2026-02-12", "2026-02-12 09:00:00", COLLECTOR, "RET4", 20, 1, "writing"),
    "unwritten": ("2026-02-13", "2026-02-10 12:00:00", COLLECTOR, "", 0, 1, "failed"),
    "today": ("", "", COLLECTOR, "RET8", 0, 1, "written"),
    # 同事的：收款日期与录入日期都落在上面几次下载的条件里
    "theirs": ("2026-02-10", "2026-02-10 08:00:00", COLLEAGUE, "RET5", 0, 1, "written"),
    "theirs two": ("2026-02-11", "2026-02-11 08:00:00", COLLEAGUE, "RET6", 0, 2, "written"),
    "managers": ("2026-02-12", "2026-02-12 08:00:00", MANAGER, "RET7", 0, 1, "written"),
}
SOURCE = {"cash": "web", "mixed": "cc"}  # 其余是 line
SOURCE_WORDS = {"line": "LINE", "web": "网页", "cc": "CC"}
STATUS_SAID = {"written": "成功", "failed": "失败", "queued": "录入中", "writing": "录入中"}
DATED = {key: row for key, row in ROWS.items() if row[0]}  # 落在 ALL_DAYS 里的
OWN = [key for key, row in DATED.items() if row[2] == COLLECTOR]
BULK_DAY, BULK = "2026-02-20", 1200
LONG_DAY, LONG, LONG_STEP = "2026-02-22", 1500, "一条收款很多张凭证"
# 三张表的列（zh）：清单含原「导出」的 16 列（其中「附件」在清单里叫「凭证张数」），另两张与原来一字不差
COLUMNS = {
    "收款汇总": ["Express 单号", "编号", "收款日期", "录入日期", "收款员", "来源", "客户编号", "客户名称", "发票", "现金", "银行转账", "折扣金额", "收款方式", "总计",
              "凭证张数", "文件名", "凭证说明", "状态", "原因", "账套"],
    "发票": ["收款", "发票号码", "发票日期", "未付金额", "金额", "销售员"],
    "付款": ["收款", "前缀", "收款方式", "金额"],
}
ALL_DAYS = {"date_from": "2026-02-10", "date_to": "2026-02-13"}


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    params = {**seed(lab, manifest, tag), "tag": tag}
    made = lab.python(manifest["site"], f"""
import base64
from pearnly_erp_portal.access import menu, rules
from pearnly_erp_portal.team import service as team
for user, roles in (({COLLEAGUE!r}, [rules.COLLECTOR_ROLE, rules.LINE_ROLE]), ({SEES_ALL!r}, [rules.COLLECTOR_ROLE, rules.ALL_RECORDS_ROLE]),
                    ({MANAGER!r}, [rules.COLLECTOR_ROLE, menu.role("team")])):
    frappe.set_user("Administrator")
    if not frappe.db.exists("User", user):
        frappe.get_doc({{"doctype": "User", "email": user, "first_name": user.split("@")[0], "send_welcome_email": 0, "enabled": 1,
                        "language": "zh", "time_zone": "Asia/Bangkok", "user_type": "System User",
                        "roles": [{{"role": "Desk User"}}, *({{"role": role}} for role in roles)]}}).insert(ignore_permissions=True)
    frappe.set_user({OWNER!r})
    team.set_member_roles(user, roles=roles, companies=[{params["company"]!r}])
frappe.set_user("Administrator")
rows, out = json.loads({json.dumps(json.dumps(ROWS))}), {{}}
for index, (key, (day, entered, who, docnum, cash, slips, status)) in enumerate(rows.items()):
    name = "COLSLIP{tag}".upper() + str(index)
    day, entered = day or frappe.utils.nowdate(), entered or frappe.utils.now()
    files = [frappe.get_doc({{"doctype": "File", "file_name": f"{{name}}-{{n}}.png", "is_private": 1,
                             "content": base64.b64decode({PIXEL!r}) + f"{{key}}-{{n}}".encode()}}).insert(ignore_permissions=True).name
             for n in range(1, slips + 1)]
    payments = [{{"prefix": "BB", "code": "05", "type_name": "BBL", "role": "transfer", "amount": 100, "voucher": file}} for file in files]
    total = cash + 100 * slips
    frappe.get_doc({{"doctype": "ERP Collection", "company": {params["company"]!r}, "doc_date": day, "collector": who, "source": {SOURCE!r}.get(key, "line"),
                    "customer": {params["customer"]!r}, "customer_name": "flow slips", "status": status, "draft_version": 1,
                    "docnum": docnum.replace("T", {tag.upper()!r}), "cash": cash, "transfer": 100 * slips, "total": total,
                    "voucher_count": slips, "invoice_summary": "IVFLOW", "payments": payments,
                    "method_summary": "BBL" if slips else "", "book_label": "FLOWBOOK", "reason": "[E_FLOW] raw words" if status == "failed" else "",
                    "invoices": [{{"docnum": "IVFLOW", "invoice_date": "2026-02-01", "remaining": total + 0.5, "amount": total - 1, "salesman": "S1"}},
                                 {{"docnum": "IVFLOW2", "remaining": 1, "amount": 1}}]}}).insert(ignore_permissions=True, set_name=name)
    frappe.db.set_value("ERP Collection", name, {{"creation": entered, "owner": who}}, update_modified=False)  # 录入人就是收款员，同正式建法
    for file in files:
        frappe.db.set_value("File", file, {{"attached_to_doctype": "ERP Collection", "attached_to_name": name}}, update_modified=False)
    out[key] = name
# 量大的一天：直接成批写库
stamp, rows, children = "{BULK_DAY} 10:00:00", [], {{"ERP Collection Invoice": [], "ERP Collection Payment": []}}
for n in range({BULK}):
    name = "COLBULK{tag}".upper() + f"{{n:04}}"
    rows.append((name, stamp, stamp, {OWNER!r}, {OWNER!r}, {params["company"]!r}, "{BULK_DAY}", {OWNER!r}, "web", {params["customer"]!r}, "flow bulk", "written",
                 name, 0.1, 0.2, 0.3, "IVBULK"))
    for doctype, fields in (("ERP Collection Invoice", ("IVBULK", 0.3)), ("ERP Collection Payment", ("BBL", 0.2))):
        children[doctype].append((name + doctype[-7:], stamp, stamp, {OWNER!r}, {OWNER!r}, name, "ERP Collection",
                                  "invoices" if doctype.endswith("Invoice") else "payments", 1, *fields))
base = ["name", "creation", "modified", "owner", "modified_by"]
frappe.db.bulk_insert("ERP Collection", [*base, "company", "doc_date", "collector", "source", "customer", "customer_name", "status", "docnum", "cash",
                                         "transfer", "total", "invoice_summary"], rows)
for doctype, field in (("ERP Collection Invoice", "docnum"), ("ERP Collection Payment", "type_name")):
    frappe.db.bulk_insert(doctype, [*base, "parent", "parenttype", "parentfield", "idx", field, "amount"], children[doctype])
# 凭证很多的一条：凭证各有各的 File，盘上是同一张
name = "COLBULK{tag}S".upper()
one = frappe.get_doc({{"doctype": "File", "file_name": name + ".png", "is_private": 1, "attached_to_doctype": "ERP Collection", "attached_to_name": name,
                      "content": base64.b64decode({PIXEL!r}) + name.encode()}}).insert(ignore_permissions=True)
slips = [one.name, *(f"{{name}}F{{n:04}}" for n in range(1, {LONG}))]
frappe.db.bulk_insert("File", [*base, "file_name", "file_url", "is_private", "file_size", "content_hash", "attached_to_doctype", "attached_to_name"],
                      [(slip, stamp, stamp, {COLLECTOR!r}, {COLLECTOR!r}, one.file_name, one.file_url, 1, one.file_size, one.content_hash, "ERP Collection", name)
                       for slip in slips[1:]])
frappe.db.bulk_insert("ERP Collection", [*base, "company", "doc_date", "collector", "source", "customer", "customer_name", "status", "docnum", "cash",
                                         "transfer", "total", "invoice_summary"],
                      [(name, stamp, stamp, {COLLECTOR!r}, {COLLECTOR!r}, {params["company"]!r}, "{LONG_DAY}", {COLLECTOR!r}, "web", {params["customer"]!r}, "flow long",
                        "written", name, 0, {LONG}, {LONG}, "IVLONG")])
frappe.db.bulk_insert("ERP Collection Payment", [*base, "parent", "parenttype", "parentfield", "idx", "type_name", "role", "amount", "voucher"],
                      [(f"{{name}}P{{n:04}}", stamp, stamp, {COLLECTOR!r}, {COLLECTOR!r}, name, "ERP Collection", "payments", n + 1, "BBL", "transfer", 1, slip)
                       for n, slip in enumerate(slips)])
frappe.db.commit()
print(json.dumps({{"names": out, "collector_name": frappe.utils.get_fullname({COLLECTOR!r}), "exports": frappe.get_all("Pearnly Export", pluck="name", limit_page_length=0)}}))
""")
    return {**params, **made}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
frappe.set_user("Administrator")
from pearnly_core.exports import service
for name in {list(params["names"].values())!r}:
    for file in frappe.get_all("File", filters={{"attached_to_doctype": "ERP Collection", "attached_to_name": name}}, pluck="name"):
        frappe.delete_doc("File", file, ignore_permissions=True, force=True)
    for child in ("ERP Collection Payment", "ERP Collection Invoice"):
        frappe.db.delete(child, {{"parent": name}})
    frappe.db.delete("ERP Collection", {{"name": name}})
for doctype in ("ERP Collection Payment", "ERP Collection Invoice", "ERP Collection"):
    frappe.db.delete("File", {{"attached_to_name": "COLBULK{params["tag"].upper()}S", "name": ["like", "COLBULK%"]}})
    for file in frappe.get_all("File", filters={{"attached_to_name": "COLBULK{params["tag"].upper()}S"}}, pluck="name"):
        frappe.delete_doc("File", file, ignore_permissions=True, force=True)
    frappe.db.delete(doctype, {{"name" if doctype == "ERP Collection" else "parent": ["like", "COLBULK{params["tag"].upper()}%"]}})
# 本次打的包：当作已过期，走产品自己的清理
frappe.db.set_value("Pearnly Export", {{"build_method": "pearnly_erp_portal.collection.vouchers.step"}},
                    "expires_at", "2020-01-01 00:00:00", update_modified=False)
service.sweep()
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")
    restore(lab, manifest, params)


# 页面助手：列表里只看本次的收款（按记录名），不受别的流程留下的收款影响
HELP = JS + """
const P=()=>cur_page.page.page.fields_dict;
const names=async()=>{await sleep(900);await idle();return (cur_page.page.page.pearnly_seen||[]);};
const day=async(control,value)=>{const i=control.$input[0];i.focus();i.value=value;i.dispatchEvent(new Event('change',{bubbles:true}));
  i.blur();control.datepicker&&control.datepicker.hide();await sleep(500);await idle();};
if(!window.__slips){window.__slips=1;window.__lists=[];const f=window.fetch;
  $(document).ajaxComplete((e,x,o)=>{if(/api_collections(\\?|$)/.test(String(o.url).split('&')[0])&&!/limit=1(&|$)/.test(String(o.url)+'&'+String(o.data||'')))
    window.__lists.push(((x.responseJSON||{}).message||{}).items||[]);});}
const last=()=>(window.__lists[window.__lists.length-1]||[]).map(r=>r.name);
const listed=async(fn)=>{const n=window.__lists.length;await fn();await until(()=>window.__lists.length>n,10000);await sleep(300);await idle();return last();};
const open=async()=>{
  const buttons=()=>all('.page-head button, .page-actions button').filter(b=>b.textContent.trim()==='下载收款凭证');
  if(buttons()[0]) buttons()[0].click();
  else {const more=all('.page-head .menu-btn-group button')[0]; if(more) more.click(); await sleep(400);
    const item=all('.menu-btn-group .dropdown-menu a').find(a=>a.textContent.includes('下载收款凭证')); if(!item) return null; item.click();}
  const d=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.entry_from&&cur_dialog,10000); await sleep(700); return d;};
const values=d=>['date_from','date_to','entry_from','entry_to','collector','status','source'].map(f=>d.get_value(f)||'');
// 包做好后页面自动点的下载链接：接住地址，自己取回来看内容
const pack=async(d)=>{const real=HTMLAnchorElement.prototype.click;let href='';
  HTMLAnchorElement.prototype.click=function(){if(/exports\\.api\\.download/.test(this.href)){href=this.href;return;}return real.apply(this,arguments);};
  try{d.get_primary_btn().click();await until(()=>href||(d.display&&all('.modal.show .alert')[0]),60000);}finally{HTMLAnchorElement.prototype.click=real;}
  if(!href) return {said:all('.modal.show .alert').map(e=>e.textContent.trim()).join(' '),open:d.display};
  const r=await fetch(href,{credentials:'same-origin'});const b=new Uint8Array(await r.arrayBuffer());let s='';
  for(let i=0;i<b.length;i+=8192)s+=String.fromCharCode.apply(null,b.subarray(i,i+8192));
  return {status:r.status,name:decodeURIComponent((/filename\\*=UTF-8''([^;]+)/.exec(r.headers.get('Content-Disposition')||'')||[])[1]||''),b64:btoa(s)};};
"""


# 原生筛选弹层：条件与值都经它自己的控件（同 `desk_list_one_day`）
PICK = r"""
const page_root=route=>[...document.querySelectorAll('.page-container')].find(e=>e.getAttribute('data-page-route')===route);
const filter_button=route=>[...(page_root(route)?.querySelectorAll('.filter-selector .filter-button:not(.filter-toggle)')||[])].find(e=>e.offsetParent);
const pick_filter=async(route,doctype,field,condition,value)=>{filter_button(route).click(); await until(()=>document.querySelector('.filter-popover .filter-edit-area, .filter-popover .filter-box'));
  await sleep(300); const f=window.fltr.filters.at(-1); f.set_field(doctype,field); f.filter_edit_area.find('.condition').val(condition).trigger('change'); await sleep(300);
  await f.field.set_value(value); await sleep(300); document.body.dispatchEvent(new MouseEvent('mousedown',{bubbles:true})); await sleep(900); await idle();};
const clear_filter=async route=>{const x=[...page_root(route).querySelectorAll('.filter-selector .filter-x-button')].find(e=>e.offsetParent); if(x) x.click(); await sleep(900); await idle();};
"""


def _download(changes):
    return HELP + f"""
const d=await open(); if(!d) return {{error:'no dialog'}};
for (const f of ['date_from','date_to','entry_from','entry_to']) await d.set_value(f,'');
for (const [f,v] of Object.entries({json.dumps(changes)})) await d.set_value(f,v);
await sleep(300); const sent=values(d); const out=await pack(d); if(d.display) d.hide(); await sleep(400); return {{sent,...out}};"""


PACKS = {
    "按收款日期一天": ({"date_from": "2026-02-10", "date_to": "2026-02-10"}, ["slip", "cash"]),
    "按录入日期一天": ({"entry_from": "2026-02-10", "entry_to": "2026-02-10"}, ["slip", "cash", "unwritten"]),
    "收款员全部": (ALL_DAYS, OWN),
    "按收款员": ({"collector": COLLECTOR, **ALL_DAYS}, OWN),
    "三样组合": ({"date_from": "2026-02-10", "date_to": "2026-02-12", "entry_from": "2026-02-10", "entry_to": "2026-02-11",
              "collector": COLLECTOR}, ["slip", "cash", "two"]),
    "按状态": ({"status": "failed", **ALL_DAYS}, ["unwritten"]),
    "按状态录入中": ({"status": "queued", **ALL_DAYS}, ["cash", "mixed"]),  # 待写入、写入中是同一个词，两种都要
    "按来源": ({"source": "web", **ALL_DAYS}, ["cash"]),
    "状态与来源一起": ({"status": "queued", "source": "cc", **ALL_DAYS}, ["mixed"]),
}


def _narrowed(params) -> list:
    """列表按状态与日期筛着、又搜着单号时打开弹窗：每一格仍是默认的，一格不改直接下，下到的是当天全部；最后都清掉。弹窗开着截一张图。"""
    number = ROWS["two"][3].replace("T", params["tag"].upper())
    return [
        {"name": "列表筛着时打开弹窗", "js": HELP + PICK + f"""
frappe.set_route('pearnly-collections'); await until(()=>pageOf('pearnly-collections')&&P().q&&filter_button('pearnly-collections'), 25000); await idle(); await sleep(800);
await clear_filter('pearnly-collections'); await pick_filter('pearnly-collections','ERP Collection','status','!=','failed');
await listed(()=>day(P().date_from,'2026-02-11')); await listed(()=>day(P().date_to,'2026-02-11')); await listed(()=>day(P().q,{json.dumps(number)}));
await sleep(1000); await idle(); const rows=last();
const head=()=>$(cur_page.page).find('.result [data-sort-by="customer_name"]').first(); await listed(()=>head().trigger('click')); window.__slip_head=head;
const d=await open(); if(!d) return {{error:'no dialog'}};
const words=f=>d.fields_dict[f].df.options.map(o=>o.label);
return {{today:frappe.datetime.get_today(),sent:values(d),rows,words:[words('status'),words('source')],
  wide:document.documentElement.scrollWidth<=window.innerWidth+1}};""", "shot": True},
        {"name": NARROWED, "js": HELP + PICK + """
const d=window.cur_dialog; if(!d||!d.display) return {error:'no dialog'};
const out=await pack(d); if(d.display) d.hide(); await sleep(500);
await listed(()=>day(P().q,'')); await listed(()=>day(P().date_from,'')); await listed(()=>day(P().date_to,'')); await clear_filter('pearnly-collections'); for(let k=0;k<2;k++) await listed(()=>window.__slip_head().trigger('click')); return out;"""},
    ]


NARROWED = "列表筛着时直接下载"


def _grid(content) -> dict:
    """xlsx → ``{表名: [[格子, …], …]}``，空格是空串（只用标准库；openpyxl 3.1.5 的文字直接写在格子里）。"""
    tag = lambda node: node.tag.rsplit("}", 1)[-1]  # noqa: E731
    out = {}
    with zipfile.ZipFile(io.BytesIO(content)) as book:
        read = lambda name: ElementTree.fromstring(book.read(name))  # noqa: E731
        titles = [node.get("name") for node in read("xl/workbook.xml").iter() if tag(node) == "sheet"]
        for number, title in enumerate(titles, 1):
            rows = out[title] = []
            for line in read(f"xl/worksheets/sheet{number}.xml").iter():
                if tag(line) != "row":
                    continue
                cells = {}
                for cell in line:
                    value = "".join(node.text or "" for node in cell.iter() if tag(node) in ("v", "t"))
                    at = 0
                    for letter in re.match("[A-Z]+", cell.get("r")).group():
                        at = at * 26 + ord(letter) - 64
                    cells[at] = value
                rows.append([cells.get(at, "") for at in range(1, max(cells, default=0) + 1)])
    return out


def _sheets(content, params, keys) -> list:
    """三张表的列与这几条的内容对不上的地方（空的就是全对）。"""
    grid, wrong = _grid(content), []
    if list(grid) != list(COLUMNS):
        return [["sheets", list(grid)]]
    pad = lambda line, title: line + [""] * (len(COLUMNS[title]) - len(line))  # noqa: E731
    lines = {}
    for title, columns in COLUMNS.items():
        start = next((n for n, line in enumerate(grid[title]) if line[:len(columns)] == columns), None)
        if start is None:
            wrong.append([title, "columns", max(grid[title], key=len, default=[])])
            continue
        lines[title] = [dict(enumerate(pad(line, title))) for line in grid[title][start + 1:]]
    if wrong:
        return wrong
    number = lambda text: float(text or 0)  # noqa: E731
    for key in keys:
        name = params["names"][key]
        _day, _entered, _who, docnum, cash, slips, status = ROWS[key]
        total = cash + 100 * slips
        row = next((line for line in lines["收款汇总"] if line[1] == name), {})
        got = {COLUMNS["收款汇总"][at]: value for at, value in row.items()}
        want = {"Express 单号": docnum.replace("T", params["tag"].upper()), "来源": SOURCE_WORDS[SOURCE.get(key, "line")], "客户编号": params["customer"], "客户名称": "flow slips", "发票": "IVFLOW",
                "收款方式": "BBL" if slips else "", "账套": "FLOWBOOK", "状态": STATUS_SAID[status]}
        wrong += [[key, column, got.get(column)] for column, value in want.items() if got.get(column) != value]
        wrong += [[key, column, got.get(column)] for column, value in (("现金", cash), ("银行转账", 100 * slips), ("总计", total), ("凭证张数", slips))
                  if number(got.get(column)) != value]
        # 原因是给人看的话，不是电脑回的原文
        if bool(got.get("原因")) != (status == "failed") or "raw" in str(got.get("原因")):
            wrong.append([key, "原因", got.get("原因")])
        invoices = [[line[1], bool(line[2]), number(line[3]), number(line[4]), line[5]] for line in lines["发票"] if line[0] == name]
        if invoices != [["IVFLOW", True, total + 0.5, total - 1, "S1"], ["IVFLOW2", False, 1, 1, ""]]:
            wrong.append([key, "发票", invoices])
        methods = [[line[1], line[2], number(line[3])] for line in lines["付款"] if line[0] == name]
        if methods != [["BB", "BBL", 100]] * slips:
            wrong.append([key, "付款", methods])
    others = {name for key, name in params["names"].items() if key not in keys}
    return wrong + [[title, "not asked for", line[0]] for title in ("发票", "付款") for line in lines[title] if line[0] in others]


def steps(params, camera_code=None):
    return [
        {"name": "列表筛选", "js": HELP + """
frappe.set_route('pearnly-collections');
await until(()=>pageOf('pearnly-collections')&&P().date_from, 25000); await idle(); await sleep(800);
const f=P(), out={};
await listed(()=>day(f.date_from,'2026-02-10')); out.day=await listed(()=>day(f.date_to,'2026-02-10'));
out.entry=await listed(()=>f.date_basis.set_value('entry'));
out.until=await listed(()=>day(f.date_from,''));
const n=window.__lists.length; await day(f.date_to,''); await until(()=>window.__lists.length>n,5000);
out.reloaded=window.__lists.length>n; out.empty=[f.date_from.get_value()||'',f.date_to.get_value()||''];
await listed(()=>f.date_basis.set_value('date'));
out.wide=document.documentElement.scrollWidth<=window.innerWidth+1; return out;""", "shot": True},
        {"name": "页头有哪些操作", "js": HELP + """
const more=all('.page-head .menu-btn-group > button')[0]; if(more){more.click(); await sleep(400);}
const out={actions:all('.page-head button, .page-actions button, .page-head .menu-btn-group .dropdown-item').map(e=>e.textContent.trim().replace(/\\s+/g,' ')).filter(Boolean)};
if(more){more.click(); await sleep(300);} return out;"""},
        {"name": "弹窗默认与自动清空", "js": HELP + """
const d=await open(); if(!d) return {error:'no dialog'};
const today=frappe.datetime.get_today(), first=values(d);
const people=c=>(c.df.options||[]).map(o=>o.value??o).filter(v=>v&&v!=='all'), staff=[people(d.fields_dict.collector),people(P().collector)];
await day(d.fields_dict.date_from,'2026-02-10'); await sleep(400); const moved=values(d);
await day(d.fields_dict.entry_from,'2026-02-09'); await sleep(400); const both=values(d);
const wide=document.documentElement.scrollWidth<=window.innerWidth+1; d.hide(); await sleep(400);
return {today,first,moved,both,wide,staff};""", "shot": True},
        *({"name": name, "js": _download(changes)} for name, (changes, _keys) in PACKS.items()),
        {"name": LONG_STEP, "js": HELP + f"""
const d=await open(); if(!d) return {{error:'no dialog'}};
for (const [f,v] of Object.entries({{entry_from:'',entry_to:'',date_from:'{LONG_DAY}',date_to:'{LONG_DAY}'}})) await d.set_value(f,v);
await sleep(300); const real=HTMLAnchorElement.prototype.click, said=[]; let href='';
const look=()=>{{const s=(all('#alert-container .alert-message').map(e=>e.textContent.trim()).find(s=>s.includes('正在准备文件'))||''); if(s&&said[said.length-1]!==s) said.push(s);}};
const timer=setInterval(look,200);
HTMLAnchorElement.prototype.click=function(){{if(/exports\\.api\\.download/.test(this.href)){{href=this.href;return;}}return real.apply(this,arguments);}};
try{{d.get_primary_btn().click();await until(()=>href,75000);}}finally{{HTMLAnchorElement.prototype.click=real;clearInterval(timer);}}
if(!href) return {{said,error:'no file'}};
const b=new DataView(await (await fetch(href,{{credentials:'same-origin'}})).arrayBuffer()); let at=b.byteLength-22; while(at>0&&b.getUint32(at,true)!==0x06054b50) at--;
await sleep(500); return {{said,inside:b.getUint16(at+10,true),left:all('#alert-container .alert-message').filter(e=>e.textContent.includes('正在准备文件')).length}};"""},
        {"name": "没有符合的", "js": _download({"date_from": "2020-01-01", "date_to": "2020-01-01"})},
        *_narrowed(params),
    ]


def _expected(params, keys):
    """这几条应有的图：文件名 → 内容尾巴。"""
    out = {}
    for key in keys:
        _day, _entered, _who, docnum, _cash, slips, _status = ROWS[key]
        stem = docnum.replace("T", params["tag"].upper()) or params["names"][key]
        for number in range(1, slips + 1):
            out[f"{stem}-{number}.png" if slips > 1 else f"{stem}.png"] = f"{key}-{number}"
    return out


def judge(params, results, camera_code=None):
    seen = {r.get("step"): r.get("value") or {} for r in results}
    names = params["names"]
    listed, dialog = seen.get("列表筛选", {}), seen.get("弹窗默认与自动清空", {})
    mine = lambda rows: sorted(key for key, name in names.items() if name in (rows or []))  # noqa: E731
    today = dialog.get("today")
    actions = seen.get("页头有哪些操作", {}).get("actions") or []
    checks = [
        {"case": "the page offers the slips download and column choice, no separate export", "seen": actions,  # 导出 12-26 用户定删掉
         "ok": all(any(word in action for action in actions) for word in ("下载收款凭证", "选择列")) and not any("导出" in action for action in actions)},
        {"case": "one collection day lists exactly that day", "seen": listed.get("day"), "ok": mine(listed.get("day")) == ["cash", "slip"]},
        {"case": "one entry day is the whole day in site time, from midnight to the last moment", "seen": listed.get("entry"),
         "ok": mine(listed.get("entry")) == ["cash", "slip", "unwritten"]},
        {"case": "clearing a date box reloads the list", "seen": {k: listed.get(k) for k in ("reloaded", "empty")},
         "ok": listed.get("reloaded") is True and listed.get("empty") == ["", ""]},
        {"case": "the dialog opens on today with every collector, status and source", "seen": dialog.get("first"),
         "ok": bool(today) and dialog.get("first") == [today] * 4 + ["all"] * 3},
        {"case": "changing one kind of date empties the untouched other kind, and filling it again keeps both",
         "seen": {k: dialog.get(k) for k in ("moved", "both")},
         "ok": dialog.get("moved") == ["2026-02-10", today, "", "", *["all"] * 3] and dialog.get("both") == ["2026-02-10", today, "2026-02-09", "", *["all"] * 3]},
        {"case": "both collector boxes offer only the collector", "seen": dialog.get("staff"), "ok": dialog.get("staff") == [[COLLECTOR]] * 2},
        {"case": "the page and the dialog fit the screen width", "seen": [listed.get("wide"), dialog.get("wide")],
         "ok": listed.get("wide") is True and dialog.get("wide") is True},
    ]
    narrowed = seen.get("列表筛着时打开弹窗", {})
    checks += [
        {"case": "with the list narrowed by status, days and a search, the dialog still opens on its defaults", "seen": {k: narrowed.get(k) for k in ("sent", "rows", "wide")},
         "ok": mine(narrowed.get("rows")) == ["two"] and narrowed.get("sent") == [narrowed.get("today")] * 4 + ["all"] * 3 and narrowed.get("wide") is True},
        {"case": "the dialog offers the statuses and sources of the list, each word once", "seen": narrowed.get("words"),
         "ok": narrowed.get("words") == [["全部", "草稿", "录入中", "成功", "失败", "结果不明", "已取消"], ["全部", "LINE", "CC", "网页"]]},
    ]
    for step, keys in {**{step: keys for step, (_changes, keys) in PACKS.items()}, NARROWED: ["today"]}.items():
        got, detail, ok = seen.get(step, {}), {}, False
        try:
            pack = zipfile.ZipFile(io.BytesIO(base64.b64decode(got.get("b64") or "")))
            inside = [name.split("/", 1)[1] for name in pack.namelist()]
            folder = pack.namelist()[0].split("/", 1)[0]
            pictures = {name: pack.read(f"{folder}/{name}") for name in inside[1:]}
            want = _expected(params, keys)
            _titles, text = workbook_text(base64.b64encode(pack.read(pack.namelist()[0])).decode())
            rows = sorted(key for key, name in names.items() if name in text)
            wrong = _sheets(pack.read(pack.namelist()[0]), params, keys)
            detail = {"zip": got.get("name"), "inside": inside, "rows": rows, "wrong": wrong[:6]}
            others = [name for name in pictures if re.match(rf"(RE|COLSLIP){params['tag']}", name, re.I) and name not in want]
            ok = (got.get("status") == 200 and got.get("name") == folder + ".zip" and inside[0] == "00_收款汇总.xlsx" and rows == sorted(keys)
                  and not wrong and not others and all(pictures.get(name, b"").endswith(tail.encode()) for name, tail in want.items())
                  and all(name in text for name in want) and params["collector_name"] in text)  # 下载人是点的人，不是后台身份
        except Exception as error:  # noqa: BLE001 - 打不开、少东西都是不通过
            detail = {**{k: v for k, v in got.items() if k != "b64"}, "unreadable": repr(error)[:200]}
        checks.append({"case": f"archive: {step}", "seen": detail, "ok": ok})
    long = seen.get(LONG_STEP, {})
    counts = [tuple(int(part.replace(",", "")) for part in found.groups()) for found in
              (re.fullmatch(r"正在准备文件 ([\d,]+) / ([\d,]+)", text) for text in long.get("said") or []) if found]
    checks.append({"case": f"{LONG} slips: every slip is in the archive and the notice goes away; a count beside it only goes up", "seen": long,
                   "ok": bool(long.get("said")) and counts == sorted(counts) and {total for _done, total in counts} <= {LONG}
                   and long.get("inside") == LONG + 1 and long.get("left") == 0})
    nothing = seen.get("没有符合的", {})
    checks.append({"case": "nothing matching is said in the dialog, which stays open, and no archive is made",
                   "seen": {k: v for k, v in nothing.items() if k != "b64"},
                   "ok": "没有可显示的内容" in str(nothing.get("said")) and nothing.get("open") is True and not nothing.get("b64")})
    return checks


# 在容器里按各人的登录会话真发请求（同浏览器走的那一层）：下拉、列表、下载，包等后台做完再取回来解开
REQUESTS = """
import io, time, zipfile
import requests
from openpyxl import load_workbook
def send(sid, method, post=None, **params):
    head = {"Host": SITE, "Cookie": "sid=" + sid, "Accept": "application/json"}
    return requests.request("POST" if post is not None else "GET", "http://127.0.0.1:8000/api/method/" + method, data=post, params=params, headers=head, timeout=120)
def ask(sid, params, bulk=False):
    began = time.time()
    got = send(sid, API + "api_collection_slips_download", {"params": json.dumps(params)})
    if got.status_code != 200:
        return got.status_code
    if got.json()["message"].get("export_empty"):  # 一条都没有：不出包，弹窗里说（`exports.service.EMPTY`）
        return "empty"
    asked = round(time.time() - began, 1)
    job, until = got.json()["message"]["export_job"], time.time() + 180
    while time.time() < until:
        state = send(sid, "pearnly_core.exports.api.status", job=job).json()["message"]
        if state["status"] in ("done", "failed"):
            break
        time.sleep(1)
    if state["status"] != "done":
        return state
    got = send(sid, "pearnly_core.exports.api.download", job=job)
    if got.status_code != 200:
        return got.status_code
    pack = zipfile.ZipFile(io.BytesIO(got.content))
    names = pack.namelist()
    book = load_workbook(io.BytesIO(pack.read(names[0])))
    cells = {str(cell) for line in book.active.iter_rows(values_only=True) for cell in line}
    lines = [[line[0] for line in sheet.iter_rows(min_row=2, values_only=True)] for sheet in book.worksheets[1:]]
    if bulk:
        every = [line for line in book.active.iter_rows(values_only=True) if str(line[1]).startswith("COLBULK")]
        return {"asked in": asked, "list": [line[1] for line in every] == BULK, "lines": [some == BULK for some in lines],
                "total": [line[10] for line in book.active.iter_rows(max_row=12, values_only=True) if line[7] == "总计"]}
    return {"rows": sorted(key for key, name in NAMES.items() if name in cells), "pictures": sorted(name.split("/", 1)[1] for name in names[1:]),
            "invoices": sorted({key for key, name in NAMES.items() if name in lines[0]}), "methods": sorted({key for key, name in NAMES.items() if name in lines[1]}),
            "pack": job}
out = {}
for who, sid in SIDS.items():
    people = send(sid, API + "api_collection_collectors")
    listed = send(sid, API + "api_collections", params=json.dumps(DAYS), limit=500)
    out[who] = {"people": sorted(row["value"] for row in people.json()["message"]) if people.status_code == 200 else people.status_code,
                "listed": sorted(NAMES_BACK[row["name"]] for row in listed.json()["message"]["items"] if row["name"] in NAMES_BACK)
                          if listed.status_code == 200 else listed.status_code,
                "all": ask(sid, DAYS), "unseen": ask(sid, {**DAYS, "q": "zzz", "conditions": [["status", "=", "failed"]]}),
                "unknown": [ask(sid, {**DAYS, key: value}) for key, value in (("status", "nope"), ("source", ["line", "nope"]))], "colleague": ask(sid, {**DAYS, "collector": COLLEAGUE})}
pack = out["sees all"]["all"].get("pack") if isinstance(out["sees all"]["all"], dict) else ""
out["others"] = {who: send(sid, "pearnly_core.exports.api.download", job=pack).status_code for who, sid in SIDS.items()}
out["bulk"] = ask(SIDS["owner"], {"date_from": BULK_DAY, "date_to": BULK_DAY}, bulk=True)
print(json.dumps(out))
"""


def _people(lab, manifest, params) -> list:
    """每种人下到的 = 自己列表上看到的：收款员、没勾「看全部记录」的管理员只有自己的；主账号、勾了的是全部。"""
    site, users = manifest["site"], {"collector": COLLECTOR, "colleague": COLLEAGUE, "manager": MANAGER, "sees all": SEES_ALL, "owner": OWNER,
                                     "purchase": "purchase@erp.regression"}
    sids = {who: lab.session(site, user) for who, user in users.items()}
    known = {"SITE": site, "API": "pearnly_erp_portal.collection.api.", "SIDS": sids, "NAMES": params["names"], "DAYS": ALL_DAYS, "COLLEAGUE": COLLEAGUE, "BULK_DAY": BULK_DAY,
             "BULK": [f"COLBULK{params['tag']}".upper() + f"{n:04}" for n in range(BULK)],
             "NAMES_BACK": {name: key for key, name in params["names"].items()}}
    try:
        seen = lab.python(site, "\n".join(f"{key} = {value!r}" for key, value in known.items()) + REQUESTS)
    finally:
        for who, user in users.items():
            lab.drop(site, user, sids[who])
    checks = []
    for who, user in users.items():
        got = {key: {k: v for k, v in value.items() if k != "pack"} if isinstance(value, dict) else value for key, value in seen[who].items()}
        unknown = got.pop("unknown")
        if who == "purchase":
            checks.append({"case": "someone without collections gets none of it", "seen": got, "ok": set(map(str, got.values())) == {"403"}})
            continue
        whole = who in ("sees all", "owner")
        keys = sorted(key for key, row in DATED.items() if whole or row[2] == user)
        pack = lambda some: {"rows": sorted(some), "pictures": sorted(_expected(params, some)),
                             "invoices": sorted(some), "methods": sorted(key for key in some if ROWS[key][5])}  # noqa: E731
        theirs = [key for key, row in ROWS.items() if row[2] == COLLEAGUE]
        people = set(got["people"]) if isinstance(got["people"], list) else set()
        checks += [
            {"case": f"{who}: the archive has {'every collector' if whole else 'only their own'}, the same as their list",
             "seen": {k: got[k] for k in ("listed", "all")}, "ok": got["listed"] == keys and got["all"] == pack(keys)},
            {"case": f"{who}: a search or list condition sent along changes nothing, a status or source that is not offered is refused",
             "seen": [got["unseen"], unknown], "ok": got["unseen"] == pack(keys) and unknown == [417, 417]},
            {"case": f"{who}: asking for the colleague by name {'gives the colleague' if whole or user == COLLEAGUE else 'gives nothing'}",
             "seen": got["colleague"], "ok": got["colleague"] == (pack(theirs) if whole or user == COLLEAGUE else "empty")},
            {"case": f"{who}: the collector box offers {'everyone' if whole else 'only themselves'}", "seen": got["people"],
             "ok": {COLLECTOR, COLLEAGUE, MANAGER} <= people if whole else people == {user}},
        ]
    others, bulk = seen["others"], seen["bulk"]
    checks.append({"case": f"{BULK} collections: the request returns at once, the background job writes every line of all three sheets in order, and the total is exact",
                   "seen": bulk, "ok": isinstance(bulk, dict) and bulk.pop("asked in", 99) < 10
                   and bulk == {"list": True, "lines": [True, True], "total": [360]}})
    return checks + [{"case": "an archive with everyone's slips is only for the person who asked for it", "seen": others,
                      "ok": others.pop("sees all") == 200 and set(others.values()) == {403}}]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.collection import api, records
new = [row for row in frappe.get_all("Pearnly Export", fields=["name", "user", "status"], limit_page_length=0) if row.name not in {params["exports"]!r}]
frappe.set_user("purchase@erp.regression")
refused = {{}}
# 打好的包只有发起的人能取：同公司另一个能看收款的人、没有收款权限的人、没登录的，拿着同一个任务号都取不到
from pearnly_core.exports import api as exports
for user in ("admin@erp.regression", "purchase@erp.regression", "Guest"):
    frappe.set_user(user)
    for call in (exports.status, exports.download):
        try:
            call(new[0].name if new else ""); refused[f"{{user}} {{call.__name__}}"] = "allowed"
        except frappe.PermissionError:
            refused[f"{{user}} {{call.__name__}}"] = "refused"
frappe.set_user("purchase@erp.regression")
for key, call in (("download", lambda: api.api_collection_slips_download({{}})), ("collectors", api.api_collection_collectors),
                  ("count", lambda: records.total({{}}))):
    try:
        call(); refused[key] = "allowed"
    except frappe.PermissionError:
        refused[key] = "refused"
frappe.db.rollback()
print(json.dumps({{"jobs": [[row.user, row.status] for row in new], "refused": refused}}))
""")
    return _people(lab, manifest, params) + [
        {"case": "one finished job per archive, the collector's own, none for the empty choice", "seen": out["jobs"],
         "ok": out["jobs"] == [[COLLECTOR, "done"]] * (len(PACKS) + 2)},
        {"case": "someone without collections cannot list collectors, count or download, and nobody else gets a finished archive by its number", "seen": out["refused"],
         "ok": set(out["refused"].values()) == {"refused"}},
    ]
