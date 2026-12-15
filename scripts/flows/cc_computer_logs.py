"""流程用例：CC 设置 → 连接 → 电脑行「···」→「取日志 ›」→ 用真鼠标点「最近 6 小时」，发出取日志请求（ERP、Cowork 同一组件）。

12-14 问题 E 与 12-14 晚第二车真机：子菜单落在设置弹窗遮罩下面时，页面脚本 dispatchEvent 照样点得到，真人鼠标点不到
（只关掉子菜单、不发请求，键盘可以）。所以这里用无头 Chrome 的真鼠标事件（`ui_steps.mjs` 的 `step.mouse`，浏览器自己做命中测试）：
先点「取日志」（电脑宽度是旁边展开的子菜单，手机宽度是同一块菜单里换页），再点「最近 6 小时」；断言发出了
`{device, hours: 6}` 的取日志请求、设置弹窗还开着、点的那一点最上层就是菜单项。

实验室没有在线的 CC 桌面版：电脑列表接口（产品声明的 connect.computers）在页面里换成一台在线电脑；取日志请求照常发到服务端
（假电脑，服务端回什么不判），只记请求本身。
"""
from __future__ import annotations

TITLE = "CC 设置：取日志子菜单真鼠标点得到"
READY = "document.readyState === 'complete' && !!document.querySelector('textarea[aria-label]')"
DEVICE = "PCD-FLOW-LOGS"
NAME = "FLOW-LOGS-PC"

# 电脑列表换成一台在线电脑；取日志的请求记到 window.__flowLogs（照常发给服务端）
STUB = (
    "if(!window.__flowLogs){ window.__flowLogs=[]; const real=window.fetch.bind(window); "
    "window.fetch=async(input,init={})=>{ const url=String(input&&input.url||input); "
    "if(/\\/api\\/method\\/[^?]*computers(\\?|$)/.test(url) && !(init.method&&init.method!=='GET')) "
    f"return new Response(JSON.stringify({{message:[{{id:{DEVICE!r},device:{NAME!r},adapter:'express',online:true,version:'1.12.27',folders:[],can_remove:true}}]}}),"
    "{status:200,headers:{'Content-Type':'application/json'}}); "
    "if(/logs[^?]*start/.test(url)) window.__flowLogs.push(String(init.body||'')); "
    "return real(input,init); }; } "
)

WAIT = (
    "const until=async(f,n=80)=>{for(let k=0;k<n;k++){try{if(f())return true;}catch(e){} await new Promise(r=>setTimeout(r,250));} return false;};"
    "const shown=e=>!!(e&&e.getClientRects().length);"
    "const press=e=>{const o={bubbles:true,cancelable:true,pointerType:'mouse',isPrimary:true,button:0}; "
    "e.dispatchEvent(new PointerEvent('pointerdown',o)); e.dispatchEvent(new MouseEvent('mousedown',o)); "
    "e.dispatchEvent(new PointerEvent('pointerup',o)); e.dispatchEvent(new MouseEvent('mouseup',o)); e.click();};"
    "const item=t=>[...document.querySelectorAll('[role=menuitem]')].filter(shown).find(e=>e.innerText.trim()===t);"
    "const dialog=()=>[...document.querySelectorAll('[role=dialog]')].find(shown);"
)

# 菜单项正中的视口坐标（给 step.mouse）；没出来 = null
CENTER = ("(()=>{const e=[...document.querySelectorAll('[role=menuitem]')].filter(x=>x.getClientRects().length)"
          ".find(x=>x.innerText.trim()===TEXT); if(!e) return null; const r=e.getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2];})()")


def center(text: str) -> str:
    return CENTER.replace("TEXT", repr(text))


def prepare(lab, manifest):
    return {"cases": []}


WIDTHS = (None, 1024, 900)  # 电脑：默认 1280、窄一点的窗口（子菜单右边放不下、改开在左边，12-14 第二车真机就是开在左下方）


def steps(params, camera_code=None):
    out = []
    for width in WIDTHS:
        tag = f"@{width}" if width else ""
        if width:
            # 手机格不换宽度（desktop_width 只作用于电脑格）：后两轮在手机上跳过，不重复跑
            out.append({"name": f"换窗口宽度{tag}", "desktop_width": width, "js": f"if(innerWidth<768) return {{skipped:true}}; location.reload(); return 1;", "wait_ms": 5000})
            out += [dict(step, name=step["name"] + tag, js=SKIP_PHONE + step["js"],
                         **({"mouse": [dict(m, at=f"(innerWidth<768?null:{m['at']})") for m in step["mouse"]]} if "mouse" in step else {}))
                    for step in _round()]
        else:
            out += _round()
    return out


SKIP_PHONE = "if(innerWidth<768) return {skipped:true}; "


def _round():
    return [
        {"name": "打开设置 → 连接 → 电脑行「···」", "js": STUB + WAIT +
         "const gear=[...document.querySelectorAll('[data-slot=\"cc-settings-button\"]')].find(shown); "
         "if(gear){ gear.click(); } else { const me=[...document.querySelectorAll('[data-slot=\"cc-drawer-foot\"] button')].find(shown); "
         "if(!me) return {error:'no settings entry'}; press(me); await until(()=>item('设置'),20); press(item('设置')); } "
         "if(!await until(()=>dialog(),40)) return {error:'settings not opened'}; "
         "const nav=[...dialog().querySelectorAll('nav button')].find(b=>b.innerText.trim()==='连接'); if(!nav) return {error:'no 连接'}; nav.click(); "
         f"if(!await until(()=>[...dialog().querySelectorAll('.cc-settings-row')].some(r=>r.innerText.includes({NAME!r})),60)) return {{error:'no computer row'}}; "
         f"const row=[...dialog().querySelectorAll('.cc-settings-row')].find(r=>r.innerText.includes({NAME!r})); "
         "const more=row.querySelector('button[aria-label=\"更多\"]'); if(!more) return {error:'no more button'}; press(more); "
         "return {menu: await until(()=>item('取日志'),20)};"},
        # 真鼠标点「取日志」：电脑宽度旁边展开子菜单，手机宽度换页
        {"name": "鼠标点「取日志」", "mouse": [{"at": center("取日志"), "click": True}], "js": WAIT +
         "const opened=await until(()=>item('最近 6 小时'),20); const sub=item('最近 6 小时'); "
         "const box=e=>{ let n=e; while(n&&n.parentElement&&!(n.parentElement===document.body)) n=n.parentElement; return n; }; "
         "const z=e=>e?getComputedStyle(box(e)).zIndex:''; "
         "let hit=false; if(sub){ const r=sub.getBoundingClientRect(); const top=document.elementFromPoint(r.left+r.width/2, r.top+r.height/2); hit=!!(top&&sub.contains(top)); } "
         "const overlay=[...document.querySelectorAll('.cc-overlay')].find(shown); "
         "const side=sub&&sub.closest('[data-side]')?sub.closest('[data-side]').dataset.side:''; "
         "return {opened, hit, side, width: innerWidth, sub_layer: z(sub), menu_layer: z(item('取日志')), overlay_layer: overlay?getComputedStyle(overlay).zIndex:''};"},
        {"name": "鼠标点「最近 6 小时」", "mouse": [{"at": center("最近 6 小时"), "click": True}], "js": WAIT +
         "await until(()=>window.__flowLogs.length,20); "
         "return {sent: window.__flowLogs, settings_open: !!dialog(), submenu_left: !!item('最近 6 小时')};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    checks = []
    for width in WIDTHS:
        tag = f"@{width}" if width else ""
        opened, hover, picked = (by.get(k + tag) or {} for k in ("打开设置 → 连接 → 电脑行「···」", "鼠标点「取日志」", "鼠标点「最近 6 小时」"))
        if opened.get("skipped"):
            continue  # 手机格只跑默认宽度这一轮
        sent = [body.replace(" ", "") for body in picked.get("sent") or []]
        asked = any(f'"device":"{DEVICE}"' in body and '"hours":6' in body for body in sent)
        checks += [
            {"case": f"电脑行「···」菜单里有「取日志」{tag}", "seen": opened, "ok": bool(opened.get("menu"))},
            {"case": f"真鼠标点「取日志」出子菜单，子菜单在最上层（点得到）{tag}", "seen": hover, "ok": bool(hover.get("opened")) and bool(hover.get("hit"))},
            {"case": f"真鼠标点「最近 6 小时」发出取日志请求（这台电脑、6 小时），设置弹窗没关{tag}", "seen": picked,
             "ok": asked and bool(picked.get("settings_open"))},
        ]
    return checks


def verify(lab, manifest, params, camera_code=None):
    return []  # 只看页面发出的请求；实验室没有真电脑，服务端回什么不判、库里不落东西
