"""流程用例：ERP 版 CC「任务管理」引导（直写）真页面：选「添加卡片」→ 看板（默认看板，自动定下）→ 列表 → 标题 → 复核 → 确定 → 结果卡「成功 · 标题」；
看板页上看得到这张卡（卡片所在看板用看板页同一个 `work.service.board` 取数：标题一致、只一张，在第一个列表里）。产品函数与 Cowork 同一份
（共用层 `pearnly_core.assistant.work_guide`）。备数：建一块看板（看板页同一个 `work.boards.create`，带默认列表）。"""
from __future__ import annotations

import erp_cc_guide_form_lib as lib

TITLE = "ERP 版 CC 任务管理引导（直写）：添加卡片 → 复核 → 确定 → 结果卡成功带标题；看板页上看得到这张卡"

EXTRA = """
from pearnly_erp_portal.work import boards
made = boards.create({"title": "Flow board " + company})
extra = {"board": made["name"]}
"""


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, extra=EXTRA, tag_prefix="ewk")
    return {**params, "title": f"flow card {params['tag']}"}


def steps(params, camera_code=None):
    return [*lib.steps_head(params, "work"), lib.answer({"action": "create", "title": params["title"]}),
            lib.confirm(shot="1-result")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, answered, done = (by.get(k) or {} for k in ("点菜单", "作答", "确定"))
    return [
        {"case": "业务菜单有「任务管理」，点了出引导卡、先问操作", "seen": opened,
         "ok": bool(opened.get("clicked")) and opened.get("business") == "work" and opened.get("keys") == ["action"]},
        {"case": "确定 → 结果卡「成功」、名字是卡片标题（不出内部编号）", "seen": {**done, "answered": answered},
         "ok": done.get("status") == "done" and done.get("result") == "entered" and "成功" in (done.get("text") or "")
         and params["title"] in (done.get("text") or "")},
        lib.no_internal_case(done),
    ]


def verify(lab, manifest, params, camera_code=None):
    runs = lib.run_row(lab, manifest, params, "work")
    seen = lab.python(manifest["site"], f"""
from pearnly_erp_portal.work import service
frappe.set_user({lib.USER!r})
# 看板一步是自动定下的（默认看板，页面点法不改它）：按卡片实际所在的看板，用看板页同一个取数看
where = frappe.db.get_value("ERP Work Card", {{"title": {params['title']!r}}}, "board")
data = service.board(where) if where else {{}}
first = (data.get("lists") or [{{}}])[0].get("name")
print(json.dumps([{{"title": card["title"], "first_list": card.get("board_list") == first}}
                  for card in data.get("cards") or () if card.get("title") == {params['title']!r}], default=str))
""")
    return [lib.done_case(runs),
            {"case": "看板页上看得到这张卡（看板页同一个取数：标题一致、只一张、在第一个列表）", "seen": seen,
             "ok": seen == [{"title": params["title"], "first_list": True}]}]


def cleanup(lab, manifest, params):
    """看板表只经看板服务写（on_trash 拒原生删除）：实验栈里按表直接删掉本流程建的卡、列表、标签、看板与成员。"""
    extra = f"""
for card in frappe.get_all("ERP Work Card", filters={{"title": {params.get('title') or '-'!r}}}, pluck="name", limit_page_length=5):
    frappe.db.delete("ERP Work Card", {{"name": card}})
"""
    if params.get("board"):
        extra += f"""
for card in frappe.get_all("ERP Work Card", filters={{"board": {params['board']!r}}}, pluck="name", limit_page_length=50):
    frappe.db.delete("ERP Work Card", {{"name": card}})
frappe.db.delete("ERP Work Column", {{"board": {params['board']!r}}})
frappe.db.delete("ERP Work Label", {{"board": {params['board']!r}}})
frappe.db.delete("ERP Work Board Member", {{"parent": {params['board']!r}}})
frappe.db.delete("ERP Work Board", {{"name": {params['board']!r}}})
"""
    lib.cleanup(lab, manifest, params, extra=extra)
