"""流程用例：Cowork 版 CC 先选公司（`cc_company_first_lib`，用户 12-02 / 12-22 定）：没选公司没有菜单；加票先弹选择公司、选好接着开卡；
老对话点「公司」选一家就挂上、菜单出来。造数据同 Cowork 表单引导，另造一家公司（多家不预选）。不调模型、没有真识别。"""
from __future__ import annotations

import cc_company_first_lib as first
import cc_guide_composer_lib as composer
import cowork_cc_guide_form_lib as form

TITLE = "Cowork 版 CC 先选公司：没选没有菜单；加票先弹选择公司、票不用重传；老对话点「公司」选好就挂上（电脑 / 手机）"
USER = form.USER
steps, judge, verify = first.steps, first.judge, lambda lab, manifest, params, camera_code=None: first.rows(lab, manifest, params)


def prepare(lab, manifest):
    made = form.prepare(lab, manifest, tag_prefix="cf", extra="""
other = frappe.copy_doc(frappe.get_doc("Cowork Company", company["id"]))
other.title = "Flow second company"
for field in other.meta.get("fields"):
    if field.unique and other.get(field.fieldname):
        other.set(field.fieldname, frappe.generate_hash(length=20))
other.name = None
other.insert(ignore_permissions=True, set_name="CF-" + frappe.generate_hash(length=10))
old = sessions.create()
frappe.db.set_value("Pearnly Assistant Session", {"session_id": old["id"]}, "title", "cf-old")
frappe.db.commit()
extra = {"other": other.name, "old": old["id"], "title": frappe.db.get_value("Cowork Company", company["id"], "title")}
""")
    params = {**made, "user": USER, "file": f"{made['tag']}.png"}
    try:
        return {**params, **composer.configure(lab, manifest)}
    except Exception:
        cleanup(lab, manifest, params)
        raise


def cleanup(lab, manifest, params):
    composer.cleanup(lab, manifest, params)
    return form.cleanup(lab, manifest, params, extra=f"""
if {params.get('old') or ''!r} and frappe.db.exists("Pearnly Assistant Session", {{"session_id": {params.get('old') or ''!r}}}):
    sessions.delete({params.get('old') or ''!r})
frappe.db.delete("Cowork Company", {{"name": {params.get('other') or ''!r}}})
""")
