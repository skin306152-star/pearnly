"""流程用例：勾了「看全部记录」的对账岗位打开银行对账列表——自己的和同事的都在，同事那份的结果与导出都拿得到（用户 12-15：默认只看自己的，
勾了看全部）。与 `cowork_recon_tasks.py`（没勾的）同一套步骤，只是能看到的份数与同事那份的判法相反。新开户两边都是空的。
"""
from __future__ import annotations

import cowork_recon_tasks as mine

TITLE = "Cowork 对账中心：勾了看全部记录，列表有同事建的、结果拿得到"


def prepare(lab, manifest):
    params = mine.prepare(lab, manifest)
    return {**params, "total": params["stored"]}


steps, verify = mine.steps, mine.verify


def judge(params, results, camera_code=None):
    seen = next((r.get("value") for r in results if r.get("step") == "任务列表"), None) or {}
    kept = [check for check in mine.judge(params, results, camera_code) if not check["case"].startswith("a colleague's")]
    return kept + mine.judge_others(params, seen, visible=True)
