"""流程用例：Cowork 版 CC 采购引导，票上没读到供应商时在复核卡上直接补（A10，12-28；同 ERP `erp_cc_guide_fill_missing`）。造数据同
`cowork_cc_guide_docs_lib`，只是卖方名称、税号清空。应有状态：复核卡标着缺供应商、不能写入（原来没标，点了写入才失败）；补上以后能写入，
推送的是补的供应商。不连 Express、不调模型。"""
from __future__ import annotations

from unittest import mock

import cowork_cc_guide_docs_lib as lib
from cc_guide_review_lines_lib import answer_questions, edit_review, read_review

TITLE = "Cowork 版 CC 采购引导：缺供应商的票在复核卡上补上 → 能写入（A10）"
BUSINESS = "purchase"
EXTRA = """
_plain = guided_doc
def guided_doc(business, number, **_more):
    name = _plain(business, number)
    pages = json.loads(frappe.db.get_value("Cowork OCR History", name, "pages"))
    pages[0]["fields"].update(seller_name="", seller_tax="")
    frappe.db.set_value("Cowork OCR History", name, {"pages": json.dumps(pages), "seller_name": "", "seller_tax": ""})
    frappe.db.commit()
    return name
"""


def prepare(lab, manifest):
    with mock.patch.object(lib, "_seed_code", lambda seed=lib._seed_code: seed() + EXTRA):
        params = lib.prepare(lab, manifest, BUSINESS)
    return {**params, "party": "Flow filled " + params["number"][-6:]}


def steps(params, camera_code=None):
    found = lib.steps(params, camera_code)
    return [found[0], answer_questions("补之前的题"), read_review("补之前"),
            edit_review("补供应商", [["fill", "party_name", params["party"]]], shot="1a-party"), answer_questions("题卡"), read_review("补之后")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    before, filled, asked, after = (by.get(k) or {} for k in ("补之前", "补供应商", "题卡", "补之后"))
    return [
        {"case": "复核卡列着这张票、供应商那格标着，不能写入", "seen": before,
         "ok": [d.get("blocking") for d in before.get("docs") or []] == [True] and before.get("enabled") is False},
        # 补上就接着问这家供应商的科目：复核卡换成题卡，那一格已不在页面上；填的值由 `verify` 按落库核
        {"case": "补上供应商", "seen": filled, "ok": all(row.get("ok") for row in filled.get("did") or [{}]) or (filled.get("review") is False and bool(asked.get("asked")))},
        {"case": "接着的题没有卡住", "seen": asked, "ok": not asked.get("stuck") and bool(asked.get("review"))},
        {"case": "不再挡写入", "seen": after, "ok": [d.get("blocking") for d in after.get("docs") or []] == [False] and bool(after.get("enabled"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
fields = json.loads(frappe.db.get_value("Cowork OCR History", {params['doc']!r}, "pages"))[0]["fields"]
from pearnly_cowork.push.application import service
from pearnly_cowork.history import storage
frappe.set_user({lib.USER!r})
print(json.dumps({{"seller": fields.get("seller_name"), "stop": service.face_stop(storage.read({params['doc']!r}))}}, default=str))
""")
    return [{"case": "补的供应商存住，票面不再停", "seen": out, "ok": out == {"seller": params["party"], "stop": ""}}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params)
