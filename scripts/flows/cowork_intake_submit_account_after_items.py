"""流程用例：Cowork 录入编辑页「提交」，整单一题的费用科目等全部物料题答完才问（用户 12-22：费用科目题都等物料题答完）。

简易税票的费用科目按整家供应商问一题，说不清对哪一行。这张票声明走库存，三行里一行记过「记费用」，另两行的物料还没选：科目一定要问，
原来却和两道物料题一起出来、还必填。改后条件写成等几题（`express_rules.push.choices._after_items` 的 ``subjects``，已有费用行时不挑答案），
弹窗用官方 ``depends_on``：
1. 点「提交」：两道物料题看得见，科目题看不见、不必填；
2. 只答第一题：还有一题没答，科目题仍不出；
3. 两题都答完：科目题出来、必填；
4. 第一题清空：科目题又收起。关掉弹窗，不保存。

备数、造数据的底子同 `cowork_intake_submit_expense_after_item`（换成本流程自己的连接名、账套键与公司税号）。
verify：这份账套只有备数记的那一条，没多记。不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import cowork_intake_submit_expense_after_item as base
from desk_list import ACTION
from erp_lib import JS, js_value

TITLE = "Cowork 录入编辑页提交：整单一题的费用科目等全部物料题答完才出（12-22）"
MY_TAX = "0994000777052"   # 编造（实验室专用号段）
LINES = ["Flow kept expense", "Flow unmatched one", "Flow unmatched two"]   # 第一行备数时记成「记费用」


REMEMBER = f"""
from pearnly_core.express_rules.push import choices as push_choices
from pearnly_cowork.push import choices as choice_store
choice_store.record(conn["name"], "flowek", "item", push_choices.item_subject("purchase", {base.SELLER_TAX!r}, "Flow seller", {LINES[0]!r}),
                    push_choices.EXPENSE, {LINES[0]!r})
"""


class _Mine:
    """把底子流程送进站点的脚本换成本流程自己的连接名、账套键与税号，票换成两行的简易税票。"""

    def __init__(self, lab):
        self.lab = lab

    def python(self, site, code):
        for old, new in ((base.MY_LABEL, "Flow intake account after items"), ("FLOWEI", "FLOWEK"), ("flowei", "flowek"),
                         ("FLOWEJ", "FLOWEL"), ("f10f0069-000000e", "f10f0069-000000f"), (base.MY_TAX, MY_TAX), ("FLOW-EI-", "FLOW-EK-"),
                         ('"document_type": "tax_invoice"', '"document_type": "simplified_tax_invoice", "posting_kind": "stock"'),
                         ("\npages = [{", "\n" + REMEMBER + "\npages = [{"),
                         (f'[{{"name": {base.LINE!r}, "qty": "3.00", "price": "33.33", "subtotal": "100"}}]',
                          repr([{"name": name, "qty": "1", "price": "50", "subtotal": "50"} for name in LINES]))):
            code = code.replace(old, new)
        return self.lab.python(site, code)


def prepare(lab, manifest):
    return base.prepare(_Mine(lab), manifest)


def cleanup(lab, manifest, params):
    base.cleanup(_Mine(lab), manifest, params)


HELP = base.DIALOG + """
const items_of=d=>fields_of(d).filter(f=>f.options.includes('__expense__'));
const seen=d=>({items: items_of(d).map(f=>({value: f.value, shown: f.shown})), account: account_of(d)});
"""


def steps(params, camera_code=None):
    record = js_value(params["ticket"])
    choose = lambda at, value: JS + HELP + f"""
const dialog=window.__account_after; if(!dialog||!dialog.display) return {{error:'no choice dialog'}};
await dialog.set_value(items_of(dialog)[{at}].name, {js_value(value)}); await sleep(600); return seen(dialog);"""
    return [
        {"name": "点提交", "shot": True, "file": "1-items-only", "js": JS + ACTION + HELP + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button'}};
const dialog=await until(()=>cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict&&cur_dialog, 30000);
if(!dialog) return {{via, error:'no choice dialog'}};
window.__account_after=dialog; await sleep(500); return {{via, ...seen(dialog)}};"""},
        {"name": "只答第一题", "shot": True, "file": "2-one-answered", "js": choose(0, "__new__")},
        {"name": "两题都答完", "shot": True, "file": "3-all-answered", "js": choose(1, "__new__")},
        {"name": "第一题清空", "shot": True, "file": "4-cleared", "js": choose(0, "")},
        {"name": "关掉", "js": JS + "const d=window.__account_after; d?.hide(); await sleep(300); return {closed: !d?.display};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    account = lambda step: ((by.get(step) or {}).get("account") or {})
    state = lambda step: (bool(account(step).get("shown")), bool(account(step).get("reqd")))
    items = lambda step: (by.get(step) or {}).get("items") or []
    return [
        {"case": "点「提交」：两道物料题都看得见，科目题没出、不必填", "seen": by.get("点提交"),
         "ok": len(items("点提交")) == 2 and all(row.get("shown") for row in items("点提交")) and bool(account("点提交")) and state("点提交") == (False, False)},
        {"case": "只答第一题：还有一题没答，科目题不出", "seen": by.get("只答第一题"),
         "ok": [row.get("value") for row in items("只答第一题")] == ["__new__", ""] and state("只答第一题") == (False, False)},
        {"case": "两题都答完：已有一行记费用，科目题出来、必填", "seen": by.get("两题都答完"), "ok": state("两题都答完") == (True, True)},
        {"case": "第一题清空：科目题收起、不必填", "seen": by.get("第一题清空"),
         "ok": bool(items("第一题清空")) and state("第一题清空") == (False, False)},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = base.verify(lab, manifest, params, camera_code)[0].get("saved") or []
    return [{"case": "没保存：只有备数记的那一条，没多记物料、科目答案", "saved": got,
             "ok": [(row["kind"], row["value"]) for row in got] == [("item", "__expense__")]}]
