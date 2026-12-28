"""流程用例：ERP 盘点记录里撤销一笔（原来只有旧的 LINE 手机盘点页那条流程在测，那一页 12-28 删了）。

同一件先记两笔（3、4），点明细里的物料名开记录弹窗：撤销 4 → 这一行实盘回到 3、仍算已盘；再撤销 3 → 这一行回到未盘，页头「已盘点」减一。
库里两笔都还在、都标作废，不影响别的行。全程在页面上点。
"""
from __future__ import annotations

import json

from erp_stocktake_done_saves import prepare as prepare_count

TITLE = "ERP 盘点：记录弹窗里撤销一笔，实盘与已盘点跟着回落"
WAIT = ("const until=async(f)=>{for(let k=0;k<80;k++){try{const v=f();if(v)return v;}catch(e){} await new Promise(r=>setTimeout(r,250));}return null;};"
        "const idle=async()=>{let q=0;for(let k=0;k<80&&q<2;k++){await new Promise(r=>setTimeout(r,250));q=($.active===0)?q+1:0;}};"
        # 页头进度（「进行中 · 已盘点 x / y · 差异 z」）取 x；手机上框架把它收成一个圆点，字在提示里
        "const head=()=>{const e=[...document.querySelectorAll('.page-head .indicator-pill')].find(x=>x.offsetParent);const m=[e&&e.textContent,e&&e.getAttribute('title'),e&&e.dataset.originalTitle].join(' ').match(/(\\d+)\\s*\\/\\s*(\\d+)/);return m?Number(m[1]):null;};")


def prepare(lab, manifest):
    params = prepare_count(lab, manifest)
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import count
frappe.set_user("stock@erp.regression")
for qty in (3, 4):
    count.add_entry(count={params['count']!r}, product={params['product']!r}, qty=qty, warehouse={params['warehouse']!r}, request_id="undo-%s-" % qty + frappe.generate_hash(length=8))
frappe.db.commit()
item = frappe.db.get_value("ERP Stock Count Item", {{"count": {params['count']!r}, "product": {params['product']!r}}}, ["name", "counted_qty"], as_dict=True)
print(json.dumps({{"item": item.name, "start_qty": float(item.counted_qty)}}))
""")
    return {**params, **out, "cases": []}


def undo(params, qty):
    """开这件的记录弹窗，点数量是 `qty` 那一笔的撤销，确认。"""
    return (WAIT + f"const link=await until(()=>document.querySelector('[data-count-row={json.dumps(params['item'])}]'));"
            "if(!link) return {error:'count row not listed'}; const before=head(); link.click();"
            "const d=await until(()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible')&&cur_dialog.$wrapper.find('[data-void-count-entry]').length&&cur_dialog);"
            "if(!d) return {error:'no records with an undo button'}; await idle();"
            "const button=[...d.$wrapper[0].querySelectorAll('[data-void-count-entry]')].find(b=>[...b.closest('.dt-row').querySelectorAll('.dt-cell')]"
            f".some(c=>c.textContent.trim()==={json.dumps(str(qty))}));"
            "if(!button) return {error:'no undo button for this quantity'}; const box=button.getBoundingClientRect(); button.click();"
            "const ask=await until(()=>cur_dialog!==d&&cur_dialog.$wrapper.is(':visible')&&cur_dialog); if(!ask) return {error:'no confirmation'};"
            "await new Promise(r=>setTimeout(r,500)); ask.get_primary_btn().trigger('click'); await until(()=>!d.$wrapper.is(':visible')); await idle();"
            "await new Promise(r=>setTimeout(r,500)); return {before, after: head(), button_width: Math.round(box.width)};")


def steps(params, camera_code=None):
    return [{"name": "撤销第二笔", "js": undo(params, 4), "shot": True}, {"name": "撤销第一笔", "js": undo(params, 3), "shot": True}]


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    one, two = by.get("撤销第二笔") or {}, by.get("撤销第一笔") or {}
    return [{"case": "two entries add up before anything is undone", "seen": params["start_qty"], "ok": params["start_qty"] == 7.0},
            {"case": "undoing one of two entries keeps the line counted", "seen": one,
             "ok": one.get("before") is not None and one.get("after") == one.get("before")},
            {"case": "undoing the last entry takes the line out of the counted number in the header", "seen": two,
             "ok": two.get("before") is not None and two.get("after") == two["before"] - 1}]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("ERP Stock Count Entry", filters={{"count": {params['count']!r}}}, fields=["qty", "voided"], order_by="qty asc", limit_page_length=20)
item = frappe.db.get_value("ERP Stock Count Item", {params['item']!r}, ["counted", "counted_qty"], as_dict=True)
print(json.dumps({{"rows": [[float(r.qty), int(r.voided)] for r in rows], "counted": int(item.counted or 0), "qty": float(item.counted_qty or 0)}}))
""")
    return [{"case": "both entries are kept and marked undone, the line is uncounted again", "saved": got,
             "ok": got == {"rows": [[3.0, 1], [4.0, 1]], "counted": 0, "qty": 0.0}}]
