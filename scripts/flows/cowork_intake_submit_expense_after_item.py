"""流程用例：Cowork 录入编辑页「提交」，采购票的物料题答「记费用」才问费用科目（12-22）。

原来：品名在账套里没有的一行，弹窗里「选物料」和「这一行费用还没有对应的科目」两题同时出；物料选了「新建」（成了库存品），科目题
还在、还必填。改后科目题挂条件（`express_rules.push.choices._expense_only`，弹窗用官方 ``depends_on``）：
1. 打开这张，点页头「提交」：弹窗里物料题看得见、科目题看不见，标题只说物料这一件事；
2. 物料选「新建」：科目题仍看不见，点「保存」不会因为它必填被拦（这里只核字段状态，不保存）；
3. 物料改选「记费用」：科目题出来、必填；不选科目点「保存」被官方必填校验拦住，弹窗还开着；关掉弹窗，不保存。

造数据沿用 `cowork_operator_lib`（换成本流程自己的连接名、账套键与公司税号）：账套报的记账画像是永续库存（没声明入账类型的商品行
按行问），一件库存品、名字与票面对不上。verify：这份账套没记下任何物料、科目答案。不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_intake_submit_pick_account import COMPUTER  # noqa: E402
from cowork_operator_lib import BASE, CLEANUP, LABEL, SELLER_TAX, TAX  # noqa: E402
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork 录入编辑页提交：采购票物料题答「记费用」才出费用科目题，选「新建」不出、不必填（12-22）"
MY_LABEL = "Flow intake expense after item"
MY_TAX = "0994000777051"   # 编造（实验室专用号段）
LINE = "Flow unmatched goods"
PRODUCTS = [{"code": "STK01", "name": "Flow stock item", "kind": "stock"}]
ACCOUNTS = [{"code": code, "name": code} for code in ("A", "V", "P", "S", "O", "R", "5300")]
# 永续库存账套的记账指纹：动库存的行占大多数（`posting_profile.classify_inventory_usage`）
FINGERPRINT = {"stock_master_count": 200, "stcrd_lines": 1000, "stcrd_lines_moving_stock": 900}


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWEI").replace("flowop", "flowei").replace(TAX, MY_TAX))


# 登记过的一台电脑报过这份账套（科目表算读到过，不停在「CC 桌面版不在线」）：同 `cowork_intake_submit_pick_account`
_COMPUTER = COMPUTER.split("# 这份账套的部门主档")[0].replace("FLOWPA", "FLOWEI").replace("FLOWPB", "FLOWEJ").replace(
    "f10f0069-000000pa", "f10f0069-000000ea").replace("f10f0069-000000pb", "f10f0069-000000eb").replace("0994000777039", MY_TAX)


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], _mine(CLEANUP + BASE) + _COMPUTER + f"""
row = frappe.get_doc("Cowork ERP Connection", conn["name"])
pool.put_facts(row, "flowei", {{"reported_customers": [], "reported_suppliers": [], "reported_products": {PRODUCTS!r},
                                "reported_accounts": {ACCOUNTS!r}, "catalog_fingerprint": {FINGERPRINT!r}}},
               device="lab", routine=False, now=frappe.utils.now_datetime())
fields = {{"direction": "purchase", "seller_name": "Flow seller", "seller_tax": {SELLER_TAX!r}, "buyer_name": "Flow Operator Co",
          "buyer_tax": {MY_TAX!r}, "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01",
          "document_type": "tax_invoice", "invoice_number": "FLOW-EI-{tag}", "posting_payment_manual": "credit",
          "items": [{{"name": {LINE!r}, "qty": "3.00", "price": "33.33", "subtotal": "100"}}]}}
pages = [{{"page_index": 1, "fields": fields}}]
made = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)
storage.set_push_targets([made["name"]], conn["name"], "FLOWEI", "express")
frappe.db.commit()
print(json.dumps({{"connection": conn["name"], "ticket": made["name"]}}, default=str))
""")
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")


DIALOG = """
const fields_of=d=>Object.values(d.fields_dict).filter(f=>/^c\\d+$/.test(f.df.fieldname||'')).map(f=>({name: f.df.fieldname, label: f.df.label,
  value: f.get_value?.()||'', shown: !!(f.$wrapper&&f.$wrapper.is(':visible')), reqd: !!f.df.reqd,
  options: (f.df.options||[]).map?.(o=>typeof o==='string'?o:o.value)||[]}));
const item_of=d=>fields_of(d).find(f=>f.options.includes('__expense__'));
const account_of=d=>fields_of(d).find(f=>f.options.includes('5300'));
"""


def steps(params, camera_code=None):
    record = js_value(params["ticket"])
    choose = lambda value: JS + DIALOG + f"""
const dialog=window.__expense_item; if(!dialog||!dialog.display) return {{error:'no choice dialog'}};
await dialog.set_value(item_of(dialog).name, {js_value(value)}); await sleep(600);
return {{item: item_of(dialog), account: account_of(dialog)}};"""
    return [
        {"name": "点提交", "shot": True, "file": "1-item-only", "js": JS + ACTION + DIALOG + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button'}};
const dialog=await until(()=>cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict&&cur_dialog, 30000);
if(!dialog) return {{via, error:'no choice dialog'}};
window.__expense_item=dialog; await sleep(500);
return {{via, title: dialog.title||'', want: __('choice.why.item_expense'), item: item_of(dialog), account: account_of(dialog), fields: fields_of(dialog)}};"""},
        {"name": "选新建", "shot": True, "file": "2-new", "js": choose("__new__")},
        {"name": "选记费用", "shot": True, "file": "3-expense", "js": choose("__expense__")},
        {"name": "不选科目保存", "shot": True, "file": "4-required", "js": JS + DIALOG + """
const dialog=window.__expense_item; const account=account_of(dialog);
await dialog.set_value(account.name, ''); await sleep(300);
dialog.get_primary_btn().click(); await sleep(1200);
const out={open: !!dialog.display, account: account_of(dialog)};
all('.modal.show .btn-modal-close').forEach(b=>b.click()); await sleep(300); dialog.hide(); await sleep(300);
return out;"""},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    first, new, expense, saved = (by.get(k) or {} for k in ("点提交", "选新建", "选记费用", "不选科目保存"))
    shown = lambda step: (step.get("account") or {}).get("shown")
    reqd = lambda step: (step.get("account") or {}).get("reqd")
    return [
        {"case": "点「提交」：只看见物料题（数量写 3 不写 3.00），科目题没出；标题就是物料那一句", "seen": first,
         "ok": bool((first.get("item") or {}).get("shown")) and bool(first.get("account")) and not shown(first) and not reqd(first)
         and first.get("title") == first.get("want") and "3 ×" in (first.get("item") or {}).get("label", "")},
        {"case": "物料选「新建」：科目题仍不出、不必填", "seen": new,
         "ok": (new.get("item") or {}).get("value") == "__new__" and not shown(new) and not reqd(new)},
        {"case": "物料选「记费用」：科目题出来、必填", "seen": expense,
         "ok": (expense.get("item") or {}).get("value") == "__expense__" and bool(shown(expense)) and bool(reqd(expense))},
        {"case": "科目没选点「保存」：官方必填校验拦住，弹窗还开着", "seen": saved, "ok": bool(saved.get("open"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Cowork Express Choice", filters={{"connection": {params['connection']!r}, "kind": ["in", ["item", "account"]]}},
                      fields=["kind", "subject", "value"], limit_page_length=20)
print(json.dumps({{"rows": rows}}, default=str))
""")
    return [{"case": "没保存：这份账套没记下物料、科目答案", "saved": got.get("rows"), "ok": not got.get("rows")}]
