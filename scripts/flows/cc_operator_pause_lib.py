"""代录中途自动暂停再继续（12-24，代录清单 P-15）：执行电脑锁屏、有人在用电脑时 CC 桌面版自己暂停，回来后自己接着录。

只有执行电脑自己的 CC 窗口知道「为什么暂停」：页面每 3 秒读一次桥，把进度写进状态行。这里在页面脚本之前注入一个假桥（``PRELOAD``），
步骤里换它报的状态：在录 → 锁屏 → 回来接着录 → 有人在用 → 又锁屏 → 录第二张。每换一次，状态行要跟着换、不刷新；停止键一直能点。
假桥同真的一样来一张才加一张（录第一张时只有一张），共几张要沿用服务端的。
任务与两张单同 `cc_operator_stopping_lib`（第一张电脑领走正在录，第二张排着）。真的锁屏与桌面版自己的暂停在这里验不了。
"""
from __future__ import annotations

import json

import cc_operator_stopping_lib as base
from cc_lib import JS

ERP, COWORK = base.ERP, base.COWORK
LOCKED, IN_USE = "电脑已锁屏", "电脑正在使用"
# 没有 members：不让页面拿这个假桥去登记电脑
PRELOAD = ("window.qt={webChannelTransport:{}}; window.__batches=[]; window.__calls=[]; "
           "const none={connect(){},disconnect(){}}; "
           "window.tomoDesktop={changed:none,done:none, state:(cb)=>cb(JSON.stringify({version:'flow',features:['operator']})), "
           "call:(method,args,cb)=>{ if(method!=='operator_state') window.__calls.push([method,JSON.parse(args)]); "
           "cb(JSON.stringify(method==='operator_state'?{ok:true,batches:window.__batches}:{ok:true})); }};")


def prepare(lab, manifest, product):
    return base.prepare(lab, manifest, product)


def steps(params, camera_code=None):
    docs = json.dumps([params["hand"], params["rest"]])
    look = (JS + "const line=()=>q('[data-slot=\"cc-run-indicator\"]')?.innerText.trim()||''; "
            "const report=(status,reason,done)=>{window.__batches=[{id:" + json.dumps(params["task"]) + ",status,reason,"
            "docs:" + docs + ".slice(0,done+1).map((doc_id,i)=>({doc_id,status:i<done?'saved':i===done?'entering':'pending'}))}];}; "
            "const see=async(has,not)=>{const seen=await until(()=>line().includes(has)&&!not.some(w=>line().includes(w)),40); "
            "return {seen: !!seen, line: line(), stop: !!q('[data-stop]')&&!q('[data-stop]').disabled};}; ")
    both = json.dumps([LOCKED, IN_USE], ensure_ascii=False)
    return [
        {"name": "在录", "js": look + "await until(()=>q('[data-slot=\"cc-run-indicator\"]'),160); report('running','',0); "
         f"await sleep(4000); return see('第 1/2 张',{both});"},
        {"name": "锁屏", "shot": True, "file": "1-locked", "js": look + f"report('paused','screen_locked',0); return see('{LOCKED}',[]);"},
        {"name": "回来接着录", "shot": True, "file": "2-back", "js": look + f"report('running','',0); return see('第 1/2 张',{both});"},
        {"name": "有人在用", "js": look + f"report('paused','user_active',0); return see('{IN_USE}',['{LOCKED}']);"},
        {"name": "又锁屏", "js": look + f"report('paused','screen_locked',0); return see('{LOCKED}',['{IN_USE}']);"},
        {"name": "录第二张", "shot": True, "file": "3-second", "js": look + f"report('running','',1); const got=await see('第 2/2 张',{both}); "
         "return {...got, calls: window.__calls.filter(c=>c[0]==='operator_control').map(c=>c[1].action)};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    says = {"在录": "写第 1/2 张", "锁屏": "写电脑已锁屏", "回来接着录": "暂停的话没了，仍是第 1/2 张", "有人在用": "写电脑正在使用",
            "又锁屏": "同一个原因再来一次也写", "录第二张": "写第 2/2 张、没有暂停的话"}
    out = [{"case": f"{step}：状态行{text}，停止键能点", "seen": by.get(step),
            "ok": bool((by.get(step) or {}).get("seen")) and bool((by.get(step) or {}).get("stop"))} for step, text in says.items()]
    return out + [{"case": "暂停、继续都不当成停止或跳过交给电脑", "seen": by.get("录第二张", {}).get("calls"),
                   "ok": by.get("录第二张", {}).get("calls") == []}]


def verify(lab, manifest, params, camera_code=None):
    seen = base.WATCH[params["task"]]
    seen["stop"].set()
    seen["thread"].join(60)
    found = lab.python(manifest["site"], f"""
row = frappe.get_doc("Pearnly Express Operator Task", {params["task"]!r})
print(json.dumps({{"status": row.status, "docs": [[d.doc_id.split(":")[-1], d.state] for d in row.documents]}}))
""")
    return [{"case": "任务还在进行，两张单都没被动过", "seen": {**found, "asked": seen.get("asked"), "error": seen.get("error")},
             "ok": found["status"] == "running" and found["docs"] == [[params["hand"], "queued"], [params["rest"], "queued"]]
             and not seen.get("asked") and not seen.get("error")}]


cleanup = base.cleanup
