"""代录里先停下等人处理的那张，不因为别的单迟到的回执补成已入账就从开着的页面上消失（12-24 批二共用层预审第 1 条）。

第一张停在要人处理（一张卡）→ 第二张电脑领走后没回执、记成结果不明，两张并成一张新卡 → 第二张迟到的回执到了、补上单号。卡上只剩第一张，
服务端列回的是最早那张卡的编号；原来页面因为「后面还有一张也含它的卡」让位，而后面那张已经收掉了：【重试】没有，刷新才回来。

全程不刷新，最后才刷新比一遍。页面看到哪一步，用会话标题告诉脚本再走下一步，不靠掐时间。造数据与清理借 `cc_operator_left_lib`
（ERP 真采购单、中文页面；Cowork 销售票、泰文页面），电脑那一半按产品自己的回执路径走。
"""
from __future__ import annotations

import json
import threading

import cc_operator_left_lib as left
from cc_lib import JS

ERP, COWORK = left.ERP, left.COWORK
ALONE, BOTH = "flow-seen-one", "flow-seen-two"
TITLE_OF = """
print(json.dumps({{"title": frappe.db.get_value("Pearnly Assistant Session", {{"session_id": {session!r}}}, "title")}}))
"""
LOSE = {ERP: """
from pearnly_core.cc_desktop import jobs
frappe.db.set_value("Pearnly CC Job", {job!r}, {{"status": "manual", "reason": jobs.LOST}}, update_modified=False)
jobs.products.job_changed(jobs.find_by_name({job!r}))
frappe.db.commit()
print("{{}}")
""", COWORK: """
import sys
sys.path.insert(0, "/workspace/scripts/regression")
import cowork_receipt
claim = cowork_receipt.lease({job!r}, hours_ago=1)
cowork_receipt.lost({job!r})
print(json.dumps(claim))
"""}
LAND = {ERP: left.ENTER[ERP], COWORK: """
import sys
sys.path.insert(0, "/workspace/scripts/regression")
import cowork_receipt
print(json.dumps(cowork_receipt.written({job!r}, {claim!r}, {docnum!r})))
"""}


def prepare(lab, manifest, product):
    site = manifest["site"]
    params = left.seed(lab, manifest, product, False)
    if product == COWORK:  # 第一张还在电脑手上：先停在要人处理
        lab.python(site, left.HOLD[product].format(job=params["hand"], claim=params["claim"], why=left.HUMAN))
    seen = {"stop": threading.Event()}
    left.WATCH[params["task"]] = seen  # 收尾同 `cc_operator_left_lib.cleanup`

    def reached(mark):
        while not seen["stop"].wait(1):
            if lab.python(site, TITLE_OF.format(session=params["session"]))["title"] == mark:
                return True
        return False

    def run():
        try:
            if not reached(ALONE):
                return
            job = left.look(lab, site, params)["live"][-1]
            claim = lab.python(site, LOSE[product].format(job=job))
            if reached(BOTH):
                lab.python(site, LAND[product].format(job=job, claim=claim, docnum=left.DOCNUM))
        except Exception as error:  # noqa: BLE001 —— 另一条线程里的错记下来，由 verify 报
            seen["error"] = repr(error)[:400]

    seen["thread"] = threading.Thread(target=run, daemon=True)
    seen["thread"].start()
    return params


VIEW = (left.VIEW + "const asks=()=>qa('div[data-slot=\"cc-askq\"]').filter(seen).length; "
        "const onCard=()=>new Set(qa('[data-slot=\"cc-op-choose\"] [data-doc]').filter(seen).map(e=>e.dataset.doc)).size; "
        "const all=()=>({...now(), asks: asks(), listed: onCard()}); ")


def steps(params, camera_code=None):
    entered = f"text().includes({json.dumps(left.DOCNUM)})"
    tell = lambda mark: (f"await call('pearnly_core.assistant.api.rename',{{session_id:{json.dumps(params['session'])},"  # noqa: E731
                         f"title:{json.dumps(mark)}}},true); ")
    return [
        {"name": "第一张等人处理", "shot": True, "file": "1-one", "js": JS + VIEW +
         "window.__late=true; await until(()=>count('cc-op-retry')===1,160); await sleep(1500); const got=all(); " + tell(ALONE) + "return got;"},
        {"name": "第二张结果不明", "shot": True, "file": "2-both", "js": JS + VIEW +
         "await until(()=>asks()===1||onCard()===2,240); await sleep(1500); const got=all(); " + tell(BOTH) + "return got;"},
        {"name": "第二张补成已入账", "shot": True, "file": "3-late", "js": JS + VIEW +
         f"const hit=await until(()=>{entered},240); await until(()=>count('cc-op-retry')&&!now().stop,60); await sleep(1500); "
         "return {hit, same: !!window.__late, ...all()};"},
        {"name": "刷新", "wait_ms": 6000, "js": "setTimeout(()=>location.reload(),0); return true;"},
        {"name": "刷新后", "shot": True, "file": "4-reloaded", "js": JS + VIEW +
         f"await until(()=>{entered}&&count('cc-op-retry'),160); await sleep(1500); return {{fresh: !window.__late, ...all()}};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    one, both, late, again = (by.get(k) or {} for k in ("第一张等人处理", "第二张结果不明", "第二张补成已入账", "刷新后"))
    waiting = lambda s: s.get("retry") == 1 and s.get("listed") == 1 and not s.get("asks") and not s.get("resume") and not s.get("stop")  # noqa: E731
    return [
        {"case": "第一张停下：一张卡、一个【重试】，第二张还在录", "seen": one, "ok": one.get("retry") == 1 and one.get("listed") == 1 and not one.get("asks")},
        {"case": "第二张结果不明：两张并成一张卡，只有一张待答卡（Cowork 先问结果不明那张，ERP 列两张、一个【重试】）", "seen": both,
         "ok": (both.get("asks") == 1 and not both.get("retry")) if params["product"] == COWORK
         else both.get("listed") == 2 and both.get("retry") == 1 and not both.get("asks")},
        {"case": "第二张迟到的回执补成已入账，没刷新：第一张的「需要处理」还在，一个【重试】", "seen": late,
         "ok": bool(late.get("hit")) and bool(late.get("same")) and waiting(late)},
        {"case": "刷新后一样", "seen": again, "ok": bool(again.get("fresh")) and waiting(again)},
    ]


def verify(lab, manifest, params, camera_code=None):
    seen = left.WATCH[params["task"]]
    seen["thread"].join(60)
    seen["stop"].set()
    got = left.look(lab, manifest["site"], params)
    return [{"case": "第二张只有一件写账、记成已入账带单号", "seen": {**got, "error": seen.get("error")},
             "ok": not seen.get("error") and got["state"] == "saved" and got["docnum"] == left.DOCNUM
             and [status for _name, status in got["jobs"]] == ["success"]}]


cleanup = left.cleanup
