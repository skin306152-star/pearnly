"""流程用例：Cowork 版 CC 对账引导，结果工作簿行数多的同网页转后台（用户 12-22「都按建议」）。

把「当场出」的上限临时配成 0（同网页同一项站点配置 ``pearnly_export_sync_rows``），走法、判定都照 ``cowork_cc_guide_recon_follow``：
对账办完后工作簿排进后台，卡片接着等，做好了结果卡才出文件与追问；答完追问再看也不重放。站点里确有一条排过后台的导出。
"""
from __future__ import annotations

import cowork_cc_guide_recon_follow as base

TITLE = "Cowork 版 CC 对账引导（结果工作簿行数多转后台）：确定 → 对账完、后台出好工作簿 → 结果卡带文件与追问；只放一次"
KEY = "pearnly_export_sync_rows"
steps, judge = base.steps, base.judge


def prepare(lab, manifest):
    params = base.prepare(lab, manifest)
    since = lab.python(manifest["site"], "print(json.dumps({'now': str(frappe.utils.now_datetime())}))")["now"]
    return {**params, "since": since, "before": lab.site_config(manifest["site"], {KEY: 0}).get(KEY)}


def verify(lab, manifest, params, camera_code=None):
    jobs = lab.python(manifest["site"], f"""
print(json.dumps({{"jobs": frappe.get_all("Pearnly Export", filters={{"user": {base.USER!r}, "creation": [">=", {params["since"]!r}],
    "build_method": "pearnly_cowork.reconciliation.income_recon_service.export"}}, pluck="status", limit_page_length=5)}}))
""")["jobs"]
    return [*base.verify(lab, manifest, params, camera_code),
            {"case": "工作簿只排过一次后台、已做完", "seen": jobs, "ok": jobs == ["done"]}]


def cleanup(lab, manifest, params):
    lab.site_config(manifest["site"], {KEY: params.get("before")})
    base.cleanup(lab, manifest, params)
