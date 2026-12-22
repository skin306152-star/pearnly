"""流程用例：Cowork 录入编辑页「提交」，多仓账套：选了物料，同一个弹窗里当场补出仓库题；改「记费用」换成科目题；存完不再弹第二个（12-22 W8）。

原来：弹窗先只问物料，存了以后再弹一个问仓库 / 科目。改后物料一选就把暂答交服务端按写账规则再判一遍（`push.application.service.choices_picked`、
共用排法 `choice-dialog.js` 的 ``follow``），同 CC 引导卡：
1. 点「提交」：只看见物料题，标题就是它那一句；
2. 选「记费用」：同一个弹窗里科目题出来，没有仓库题；
3. 改选账套里那件：科目题收起，仓库题出来，两个仓都在、不预选；库里什么都没记；
4. 不选仓就点「保存」：官方必填校验拦住；
5. 选 30 保存：物料、仓库一起记下，不再弹第二个要选的弹窗。

备数、造数据的底子同 `cowork_intake_submit_expense_after_item`（换成本流程自己的连接名、账套键与公司税号），另报两个在用的仓。
verify：这份账套只记下这一行的物料与仓库。不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import cowork_intake_submit_expense_after_item as base
from erp_lib import JS, js_value

TITLE = "Cowork 录入编辑页提交：选了物料，仓库题 / 科目题在同一个弹窗里当场补出，存完不弹第二个（12-22 W8）"
MY_TAX = "0994000777053"   # 编造（实验室专用号段）
WAREHOUSES = [{"code": "01", "name": "Main", "main": "1", "used": "1"}, {"code": "30", "name": "Branch", "used": "1"}]


class _Mine:
    def __init__(self, lab):
        self.lab = lab

    def python(self, site, code):
        for old, new in ((base.MY_LABEL, "Flow intake item follow"), ("FLOWEI", "FLOWEM"), ("flowei", "flowem"), ("FLOWEJ", "FLOWEN"),
                         ("f10f0069-000000e", "f10f0069-0000010"), (base.MY_TAX, MY_TAX), ("FLOW-EI-", "FLOW-EM-"),
                         ('"reported_customers": [], ', f'"reported_customers": [], "reported_warehouses": {WAREHOUSES!r}, ')):
            code = code.replace(old, new)
        return self.lab.python(site, code)


def prepare(lab, manifest):
    return base.prepare(_Mine(lab), manifest)


def cleanup(lab, manifest, params):
    base.cleanup(_Mine(lab), manifest, params)


HELP = base.DIALOG + """
const place_of=d=>fields_of(d).find(f=>f.options.includes('30'));
const seen=d=>({title: d.title||'', item: item_of(d), account: account_of(d)||null, place: place_of(d)||null, open: !!d.display,
  heads: all('.section-head', d.$wrapper[0]).filter(x=>x.offsetParent).map(x=>x.innerText.trim())});
"""


def steps(params, camera_code=None):
    opened = base.steps(params)[0]
    choose = lambda value: JS + HELP + f"""
const dialog=window.__expense_item; if(!dialog||!dialog.display) return {{error:'no choice dialog'}};
await dialog.set_value(item_of(dialog).name, {js_value(value)}); await idle(); await sleep(1500); return seen(dialog);"""
    return [
        opened,
        {"name": "选记费用", "shot": True, "file": "2-expense", "js": choose("__expense__")},
        {"name": "改选已有物料", "shot": True, "file": "3-warehouse", "js": choose("STK01")},
        {"name": "不选仓保存", "js": JS + HELP + """
const dialog=window.__expense_item; dialog.get_primary_btn().click(); await sleep(1200);
const out=seen(dialog); all('.modal.show .btn-modal-close').filter(b=>!dialog.$wrapper[0].contains(b)).forEach(b=>b.click()); await sleep(400); return out;"""},
        {"name": "选仓保存", "shot": True, "file": "5-saved", "js": JS + HELP + """
const dialog=window.__expense_item; await dialog.set_value(place_of(dialog).name, '30'); await sleep(300);
dialog.get_primary_btn().click(); await until(()=>!dialog.display, 15000); await sleep(2500); await idle();
const next=cur_dialog&&cur_dialog!==dialog&&cur_dialog.display&&fields_of(cur_dialog).length?fields_of(cur_dialog):null;
const out={open: !!dialog.display, next}; if(cur_dialog&&cur_dialog.display) cur_dialog.hide(); await sleep(300); return out;"""},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    first, expense, stock, blocked, saved = (by.get(k) or {} for k in ("点提交", "选记费用", "改选已有物料", "不选仓保存", "选仓保存"))
    shown = lambda step, key: bool((step.get(key) or {}).get("shown"))
    names = [field.get("label") for field in first.get("fields") or [] if field.get("shown")]
    return [
        {"case": "点「提交」：只看见物料这一题，标题就是它那一句", "seen": first,
         "ok": len(names) == 1 and shown(first, "item") and first.get("title") == first.get("want")},
        {"case": "选「记费用」：同一个弹窗里科目题出来、必填，没有仓库题", "seen": expense,
         "ok": shown(expense, "account") and bool(expense["account"].get("reqd")) and not shown(expense, "place")
         and expense["item"].get("value") == "__expense__"},
        {"case": "改选账套里那件：科目题收起，仓库题出来、必填，两个仓都在、不预选", "seen": stock,
         "ok": not shown(stock, "account") and not (stock.get("account") or {}).get("reqd") and shown(stock, "place")
         and bool(stock["place"].get("reqd")) and not stock["place"].get("value") and {"01", "30"} <= set(stock["place"].get("options") or [])
         and stock["item"].get("value") == "STK01"},
        {"case": "不选仓点「保存」：官方必填校验拦住，弹窗还开着", "seen": blocked, "ok": bool(blocked.get("open"))},
        {"case": "选仓保存：弹窗收起，不再弹第二个要选的弹窗", "seen": saved, "ok": saved.get("open") is False and saved.get("next") is None},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Cowork Express Choice", filters={{"connection": {params['connection']!r}, "kind": ["in", ["item", "account", "location"]]}},
                      fields=["kind", "subject", "value"], order_by="kind", limit_page_length=20)
print(json.dumps({{"rows": rows}}, default=str))
""").get("rows") or []
    return [{"case": "只记下这一行的物料与仓库，中途改掉的「记费用」没记", "saved": got,
             "ok": [(row["kind"], row["value"]) for row in got] == [("item", "STK01"), ("location", "30")]}]
