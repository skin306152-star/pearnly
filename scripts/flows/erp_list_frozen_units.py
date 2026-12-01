"""流程用例：弹窗里的共用列表——物料「按台记录」弹窗（`products.js` open_units，`p.list` 嵌在弹窗里，手机上默认冻结第一列）
冻结列横滑后盖满整行、不漏字（共用模块 `desk_list_frozen.py`；只跑手机宽度：弹窗里的列表电脑上不冻结、也没有「选择列」）。

准备：公司临时改成按台管理（车，`lab.set_fields` 记原值、这一格结束还原），建一件物料入库 3 台并开按台，三台的号码 / 副号：
短号 + 长泰文颜色（别的列折行）、17 位车架号 + 短颜色（第一列折行）、短号 + 短颜色（全一行）。
页面：物料列表搜这件 → 点开 → 弹窗「按台记录」→ 量那个弹窗里的列表。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desk_list_frozen as base  # noqa: E402
from erp_lib import company as dataset_company  # noqa: E402

TITLE = "ERP 物料「按台记录」弹窗：" + base.TITLE


def prepare(lab, manifest):
    company = dataset_company(manifest)
    lab.set_fields(manifest["site"], "ERP Company", company, {"company_type": "vehicle"})
    tag = uuid.uuid4().hex[:5].upper()
    name = "รถกระบะ " + tag.lower()
    # 副号与商品的码同一个命名空间、最长 40：长泰文放在颜色（最长 60）
    units = [("A" + tag, "E" + tag + "1", base.LONG), (("MR0" + tag + "9876543210")[:17], "E" + tag + "2", "ดำ"), ("B" + tag, "E" + tag + "3", "เทา")]
    # 再加 9 台短号：弹窗要比屏幕高、滚得动，才验得了冻结表头（12-01）
    units += [("C" + tag + str(n), "F" + tag + str(n), "ขาว") for n in range(9)]
    made = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import documents, serials
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service as products
company = {company!r}
frappe.set_user("admin@erp.regression")
companies.set_active_company(company)
house = frappe.get_all("ERP Warehouse", filters={{"company": company, "is_active": 1}}, pluck="name", order_by="creation asc", limit_page_length=1)[0]
product = products.create_product(product_name={name!r}, unit="คัน", unit_price=100, default_cost=10)["name"]
frappe.db.commit()
documents.create_entry(direction="in", posting_date=frappe.utils.nowdate(), warehouse=house, submit=True,
                       lines=[{{"product": product, "qty": {len(units)}, "unit": "คัน", "unit_cost": 10}}])
frappe.db.commit()
serials.turn_on(product, units=[{{"serial_no": no, "secondary_no": second, "color": color, "warehouse": house}} for no, second, color in {units!r}],
                kind="vehicle")
frappe.db.commit()
print(json.dumps({{"product": product}}))
""")
    # 物料列表搜这件 → 点开（原生行点击打开编辑弹窗）→ 弹窗里的「按台记录」→ 那个弹窗里的列表作为量的范围
    open_units = ("const field=n=>frappe.container.page&&frappe.container.page.page&&frappe.container.page.page.fields_dict[n];"
                  "for(let k=0;k<80&&!field('search');k++) await pause(250);"
                  f"await field('search').set_value({json.dumps(name)}); await pause(800); await idle();"
                  f"let link=null; for(let k=0;k<80&&!(link=document.querySelector('a[data-product-row={made['product']}]'));k++) await pause(250);"
                  "link?.click(); let action=null; const label=__('serial.units');"
                  "for(let k=0;k<80&&!(action=[...document.querySelectorAll('.modal.show .modal-footer button, .modal.show .custom-actions button')].find(b=>(b.innerText||'').trim()===label));k++) await pause(250);"
                  "action?.click(); let modal=null;"
                  "for(let k=0;k<80&&!(modal=[...document.querySelectorAll('.modal.show')].find(m=>m.querySelector('.frappe-list .list-row-container .list-row:not(.list-row-head)')));k++) await pause(250);"
                  "if(modal){modal.setAttribute('data-frozen-root','1'); window.__frozen_root='[data-frozen-root]';} await idle(); await pause(800);")
    return {"route": "", "open": open_units, **made}


steps, judge, verify, cleanup = base.steps, base.judge, base.verify, base.cleanup
