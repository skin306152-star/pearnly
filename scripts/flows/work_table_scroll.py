"""流程用例：任务管理「表格」视图与「已归档」弹窗的表（ERP 与 Cowork 同一份页面写法）在手机与电脑上都看全（11-30 手机表格第二步）。

准备：默认看板第一个列表里建 8 张卡（两张名字很长），再建 1 张并归档。
- 表格视图：列与电脑同名同序（7 列 + 看板自定义字段）；手机上表格自己横滑、页面不横滑，长卡名折行不截；点列头排序后行高仍对；
  页面菜单「选择列」：手机默认冻结卡名、电脑不冻结；取消一列、冻一列即时生效；切到看板视图「选择列」收起、回到表格仍记得；恢复默认。
- 「已归档」弹窗（菜单「已归档的项目」）：弹窗里的表也照电脑三列（卡名、列表、归档时间）、表格横滑页面不横滑、不截字；弹窗表不挂选列。
收尾删掉本格的选列设置；卡片留在实验栈（每格新建，名字带随机尾巴）。
"""
from __future__ import annotations

import json
import uuid

from desk_table_scroll import checks, forget, lib, pick_checks

TITLE = "任务管理表格视图与已归档弹窗手机上看全：同列同序、表格横滑、长名折行、选择列（显示 / 冻结）并记住"
PRODUCTS = {"erp": ("ERP Work Board", "ERP Work Column", "pearnly_erp_portal.work.service", "tasks@erp.regression", "pearnly-tasks"),
            "cowork": ("Cowork Work Board", "Cowork Work Column", "pearnly_cowork.work.service", "work@cowork.regression", "pearnly-work")}
SCOPE = "pearnly-work:table"
TABLE = "document.querySelector('.pearnly-work-view[data-view=\"table\"]:not(.hide) .pearnly-work-table .datatable')"
DIALOG = "document.querySelector('.modal.show .datatable')"


def _product(manifest):
    return manifest.get("product") or "erp"


def prepare(lab, manifest):
    board, column, service, user, root = PRODUCTS[_product(manifest)]
    out = lab.python(manifest["site"], f"""
from {service} import create, archive
tag = {uuid.uuid4().hex[:6]!r}
frappe.set_user({user!r})
default = frappe.get_all({board!r}, filters={{"is_default": 1}}, pluck="name", order_by="creation asc", limit_page_length=1)[0]
first = frappe.get_all({column!r}, filters={{"board": default, "archived": 0}}, pluck="name", order_by="position asc", limit_page_length=1)[0]
long = "ตรวจนับสต็อกคลังสินค้าหลักและคลังสาขาย่อยประจำเดือนพร้อมสรุปผลส่งฝ่ายบัญชี"
names = [create(f"{{long}} {{tag}} {{n}}" if n < 2 else f"งาน {{tag}} {{n}}", first)["name"] for n in range(8)]
gone = create(f"เก็บถาวร {{long}} {{tag}}", first)["name"]
archive(gone)
frappe.db.commit()
fields = frappe.get_all({board!r}.replace("Board", "Field"), filters={{"board": default}}, pluck="name", limit_page_length=0) \\
    if frappe.db.exists("DocType", {board!r}.replace("Board", "Field")) else []
print(json.dumps({{"board": default, "list": first, "cards": names, "archived": gone, "fields": len(fields)}}))
""")
    return {**out, "root": root, "cases": []}


def steps(params, camera_code=None):
    root = json.dumps(params["root"])
    go_table = (f"frappe.set_route({root}, 'view', 'table'); for(let k=0;k<80&&frappe.get_route()[2]!=='table';k++) await sleep(250);"
                "await wait_table();")
    T, D = lib(TABLE), lib(DIALOG)
    return [
        {"name": "表格视图", "shot": True, "file": "1-open", "js": T + go_table + "return state();"},
        {"name": "滑到最右", "shot": True, "file": "2-scrolled", "js": T + "await wait_table(); await to_end(); return state();"},
        {"name": "排序", "js": T + "await wait_table(); await to_start(); await sort(1); const s=state(); await unsort(1); return s;"},
        {"name": "选择列", "shot": True, "file": "3-chosen", "js": T + "await wait_table(); await to_start(); return await choose();"},
        # 切到看板视图：「选择列」收起；再回表格视图：仍记得
        {"name": "看板视图", "js": T + f"frappe.set_route({root}); for(let k=0;k<80&&frappe.get_route().length>1;k++) await sleep(250); await sleep(800);"
         "return {has_menu: Boolean(menu_item()&&!menu_item().closest('li.hide, .hide'))};"},
        {"name": "回来还记得", "js": T + go_table + "return state();"},
        {"name": "恢复默认", "js": T + "await wait_table(); return await reset();"},
        # 已归档弹窗（页面菜单「已归档的项目」）里的第一张表（卡片）
        {"name": "已归档弹窗", "shot": True, "file": "4-archived", "js": D +
         "const m=[...(frappe.container?.page?.querySelectorAll('.page-head .dropdown-menu .dropdown-item, .page-head .menu-item')||[])]"
         ".find(e=>(e.textContent||'').trim()==='已归档的项目'); if(!m) return {error:'no archived menu item'}; m.click();"
         "await wait_table(); const s=state(); await to_end(); const e=state(); await to_start(); await sort(0); const o=state(); await unsort(0);"
         "return {opened:s, scrolled:e, ordered:o};"},
        {"name": "关闭", "js": D + "document.querySelector('.modal.show .btn-modal-close, .modal.show [data-dismiss=modal]')?.click(); await sleep(400); return {};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, scrolled, ordered, chosen, board, back, reset = (by.get(k) or {} for k in
                                                              ("表格视图", "滑到最右", "排序", "选择列", "看板视图", "回来还记得", "恢复默认"))
    archived = by.get("已归档弹窗") or {}
    columns = 7 + int(params.get("fields") or 0)
    out = checks("表格视图", opened, scrolled, ordered, columns=columns)
    out += pick_checks("表格视图", opened, scrolled, chosen, back, reset)
    out.append({"case": "切到看板视图「选择列」收起", "seen": board, "ok": board.get("has_menu") is False})
    a_open, a_end, a_sort = (archived.get(k) or {} for k in ("opened", "scrolled", "ordered"))
    out += checks("已归档弹窗", a_open, a_end, a_sort, columns=3)
    out.append({"case": "已归档弹窗的表不冻结（弹窗表不挂选列）", "seen": a_end.get("sticky"), "ok": (a_end.get("sticky") or []) == [] and bool(a_open.get("labels"))})
    return out


def verify(lab, manifest, params, camera_code=None):
    return []


def cleanup(lab, manifest, params):
    forget(lab, manifest, SCOPE)
