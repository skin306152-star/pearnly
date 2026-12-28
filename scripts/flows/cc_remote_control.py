"""流程用例：CC 远程控制（ADR-030）从连上电脑、扫码绑定，到点「进入桌面」、电脑交回连接信息、退出（ERP、Cowork 同一份）。

手机宽度：页面里另扮一台电脑，用登记拿到的机器密钥走真的机器通道（心跳、领按需请求、交回结果，不带网页会话）。
先答「没启用」，手机上要说原因、给重试；再照电脑端的做法封一份连接信息交回，手机解得开、站点记下「连上了」；然后退出。
电脑宽度：页面脚本之前注入假的桌面版桥，走被控端那一页：没启用 → 启用 → 出二维码；二维码的票发得出来。
再控制另一台：盖满窗口的那一屏自己带着窗口那一条，拖动、最小化、关闭都到得了桌面端（D-212）。

实验室没有中转与被控组件，画面、手势、文件、终端走不到（登记在 not_flows.toml），由本机演练与 Windows 实机验。
"""
from __future__ import annotations

TITLE = "CC 远程控制：绑定、连接、退出"
READY = "document.readyState === 'complete' && !!document.querySelector('textarea[aria-label]')"
KEY = "f" * 43
NAME = "FLOW-REMOTE-PC"
OTHER = "FLOW-REMOTE-B"
RELAY = "https://relay.invalid"
DOCTYPES = ("Pearnly Remote Session", "Pearnly Remote Link")

# 出过哪些轻提示（约 2.6 秒自己消失，等步骤去看时早没了）：页面一开始就记着。两种宽度都装
# 假的桌面版桥，只在电脑宽度装：远程控制没启用，点了启用就算装好
# 按浏览器标识认手机：这段在页面刚开始时跑，那时手机的 viewport 还没生效，innerWidth 是 980（12-27 量过），会把手机也当成电脑
PRELOAD = (
    "window.__toasts=[]; new MutationObserver(()=>{const t=document.querySelector('.cc-toast')?.innerText; if(t&&!window.__toasts.includes(t)) window.__toasts.push(t);}).observe(document,{childList:true,subtree:true}); "
    "if(!/Android|iPhone/.test(navigator.userAgent)){ let on=false; const ears={changed:[],done:[]}; const sig=n=>({connect:f=>ears[n].push(f),disconnect:f=>{ears[n]=ears[n].filter(x=>x!==f);}}); "
    "window.qt={webChannelTransport:{}}; window.tomoDesktop={changed:sig('changed'),done:sig('done'),"
    f"state:cb=>cb(JSON.stringify({{version:'1.13.0',site:location.hostname,express_roots:[],members:[],autostart:true,hotkey:true,update:{{state:'',version:''}},features:['devices','sites','remote_control','remote_view'],device:{{key:{KEY!r},name:{NAME!r}}},window:{{frameless:true}}}})),"
    "call:(method,args,cb)=>{ if(method==='remote_state') return cb(JSON.stringify({ok:true,status:on?'on':'off',version:on?'1.0.0':'',update:'',active:null})); "
    "if(method==='remote_enable'){ cb(JSON.stringify({ok:true,job:'flow-remote'})); setTimeout(()=>{on=true; ears.done.forEach(f=>f('flow-remote',JSON.stringify({ok:true}))); ears.changed.forEach(f=>f());},300); return; } "
    "if(method==='window') (window.__acts??=[]).push(JSON.parse(args).action); cb(JSON.stringify({ok:true})); }}; }"
)

LIB = (
    "const until=async(f,n=80)=>{for(let k=0;k<n;k++){try{const v=await f(); if(v)return v;}catch(e){} await new Promise(r=>setTimeout(r,250));} return null;};"
    "const shown=e=>!!(e&&e.getClientRects().length); const text=t=>document.body.innerText.includes(t);"
    "const button=t=>[...document.querySelectorAll('button,[role=menuitem]')].filter(shown).find(e=>(e.innerText.trim()||e.getAttribute('aria-label')||'')===t);"
    "const press=e=>{const o={bubbles:true,cancelable:true,pointerType:'mouse',isPrimary:true,button:0}; e.dispatchEvent(new PointerEvent('pointerdown',o)); e.dispatchEvent(new PointerEvent('pointerup',o)); e.click();};"
    "const post=async(path,body,headers={},credentials='same-origin')=>{const r=await fetch(path,{method:'POST',credentials,headers:{'Content-Type':'application/json',...headers},body:JSON.stringify(body)}); const got=await r.json().catch(()=>({})); if(!r.ok) throw new Error(path+' '+r.status+' '+JSON.stringify(got).slice(0,300)); return got.message??got;};"
    "const site=(method,body)=>post('/api/method/'+method,body,{'X-Frappe-CSRF-Token':window.csrf_token});"
    "const machine=(path,body)=>post(path,body,{Authorization:'Bearer '+sessionStorage.flowRemote},'omit');"
)

# 电脑这一边：等到一件「开」的请求（「关」的照样答完），怎么答由 `reply(params)` 定
COMPUTER = (
    "const b64=b=>btoa(String.fromCharCode(...new Uint8Array(b))), raw=t=>Uint8Array.from(atob(t),c=>c.charCodeAt(0));"
    "const answer=reply=>until(async()=>{ const got=(await machine(PATHS.next,{version:'1.13.0',kinds:['remote_control'],device:NAME})).request; if(!got) return null; "
    "const ident={request:got.id,handle:got.handle}; const said=got.params.action==='open'?await reply(got.params):{ok:true,text:'{}'}; "
    "if(!said.ok){ await machine(PATHS.complete,{...ident,ok:false,code:said.code}); return got.params; } "
    "const bytes=new TextEncoder().encode(said.text), digest=[...new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))].map(x=>x.toString(16).padStart(2,'0')).join(''); "
    "await machine(PATHS.complete,{...ident,ok:true,offset:0,content:b64(bytes),final:true,size:bytes.length,sha256:digest,meta:{}}); return got.params.action==='open'?got.params:null; },60);"
    # 同 companion remote_control/seal.py：P-256 ECDH、HKDF-SHA256、AES-256-GCM
    "const seal=async p=>{ const text=new TextEncoder(), mine=await crypto.subtle.generateKey({name:'ECDH',namedCurve:'P-256'},false,['deriveBits']); "
    "const theirs=await crypto.subtle.importKey('raw',raw(p.key),{name:'ECDH',namedCurve:'P-256'},false,[]); "
    "const secret=await crypto.subtle.importKey('raw',await crypto.subtle.deriveBits({name:'ECDH',public:theirs},mine.privateKey,256),'HKDF',false,['deriveKey']); "
    "const key=await crypto.subtle.deriveKey({name:'HKDF',hash:'SHA-256',salt:text.encode(p.session),info:text.encode('pearnly-remote-v1')},secret,{name:'AES-GCM',length:256},false,['encrypt']); "
    "const nonce=crypto.getRandomValues(new Uint8Array(12)); const data=await crypto.subtle.encrypt({name:'AES-GCM',iv:nonce,additionalData:text.encode(p.session)},key,text.encode(JSON.stringify({ticket:'flow',pin:'flow-pin-000'}))); "
    "return {ok:true,text:JSON.stringify({v:1,key:b64(await crypto.subtle.exportKey('raw',mine.publicKey)),nonce:b64(nonce),data:b64(data)})}; };"
)
PHONE = "if(innerWidth>=768) return {skipped:true}; "
DESK = "if(innerWidth<768) return {skipped:true}; "


def prepare(lab, manifest):
    cowork = manifest["site"].startswith("cowork")
    before = lab.site_config(manifest["site"], {"pearnly_remote_relay_url": RELAY, "pearnly_remote_relay_token": "flow-remote-master-key-0123"})
    machine = "/api/method/pearnly_cowork.companion." if cowork else "/api/method/pearnly_core.cc_desktop.machine."
    return {"before": before, "cowork": cowork, "paths": {
        "register": "pearnly_cowork.companion.api.register" if cowork else "pearnly_core.cc_desktop.api.register",
        "beat": machine + ("heartbeat.report" if cowork else "heartbeat"),
        "next": machine + ("request_api.next_request" if cowork else "next_request"),
        "complete": machine + ("request_api.complete_request" if cowork else "complete_request")}}


def steps(params, camera_code=None):
    import json

    head = LIB + f"const PATHS={json.dumps(params['paths'])}, KEY={KEY!r}, NAME={NAME!r}; "
    express = ",express:true" if params["cowork"] else ""
    return [
        {"name": "电脑连上站点", "wait_ms": 500, "js": head +
         f"const made=await site(PATHS.register,{{request_key:'flow-remote-'+Date.now(),device_key:KEY,device_name:NAME,rekey:true{express}}}); sessionStorage.flowRemote=made.token||''; "
         "await machine(PATHS.beat,{account_sets:[],companion_version:'1.13.0',max_payload_version:1,device:NAME}); return {token:!!made.token,status:made.status||''};"},
        {"name": "手机打开码里的网址", "wait_ms": 6000, "js": PHONE + head +
         "const made=await site('pearnly_core.remote.api.ticket',{device_key:KEY}); setTimeout(()=>location.assign('/assistant?view=remote&openExternalBrowser=1#bind='+made.ticket),50); return {ticket:/^rcb_/.test(made.ticket)};"},
        {"name": "我的设备里有这台、改名", "js": PHONE + head +
         "const page=await until(()=>button('进入桌面')&&document.querySelector('[data-slot=\"cc-remote-computer\"]')); if(!page) return {error:'not linked: '+document.body.innerText.slice(0,200)}; "
         "const online=page.innerText.includes('在线'), clean=!location.hash.includes('bind='), told=window.__toasts.some(t=>t.startsWith('已添加')), gone=!!await until(()=>!document.querySelector('.cc-toast')); "
         "press([...document.querySelectorAll('[data-slot=\"cc-remote-computer\"] button[aria-label=\"更多\"]')].find(shown)); press(await until(()=>button('重命名'))); "
         "const field=await until(()=>document.querySelector('[data-slot=\"cc-remote-naming\"] input')); Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(field,'บัญชี ชั้น 2'); field.dispatchEvent(new Event('input',{bubbles:true})); "
         "press(await until(()=>{const b=button('保存'); return b&&!b.disabled&&b;})); return {online,clean,told,gone,renamed:!!await until(()=>[...document.querySelectorAll('h1')].some(e=>e.innerText.includes('บัญชี ชั้น 2')))};"},
        {"name": "电脑没启用：说原因", "js": PHONE + head + COMPUTER +
         "press(button('进入桌面')); const asked=await answer(async()=>({ok:false,code:'remote_off'})); "
         "return {asked:!!asked, key_hidden:!!asked&&!JSON.stringify(asked).includes('flow-remote-master-key'), pass:!!asked&&/^p1\\./.test(asked.relay.token), said:!!await until(()=>text('电脑上未启用远程控制')), retry:!!button('重试')};"},
        {"name": "重试：交回连接信息，再退出", "js": PHONE + head + COMPUTER +
         "press(button('重试')); const asked=await answer(seal); "
         "const connected=!!await until(async()=>(await site('pearnly_core.remote.api.computer',{device_key:KEY})).active,40); "
         "press(await until(()=>button('退出控制')||button('关闭'))); return {asked:!!asked,connected,left:!!await until(()=>!document.querySelector('.cc-remote-screen'))};"},
        {"name": "电脑那一页：启用后出二维码", "js": DESK + head +
         "const nav=await until(()=>document.querySelector('[data-slot=\"cc-nav-remote\"]')); if(!nav) return {error:'no entry'}; press(nav); "
         "const off=!!await until(()=>button('启用')); press(button('启用')); const code=!!await until(()=>document.querySelector('[data-slot=\"cc-remote-code\"][data-state=\"ready\"] svg')); "
         "const empty=text('尚未添加到任何账号')||!!document.querySelector('[data-slot=\"cc-remote-account\"]'); "
         # 别处添加、移除：这一页开着不动也要跟着变（D-219）；实验室没有实时推送时靠 30 秒一次的补取，等 40 秒
         "const linked=await site('pearnly_core.remote.api.bind',{ticket:(await site('pearnly_core.remote.api.ticket',{device_key:KEY})).ticket}); const listed=!!await until(()=>text('可以连接')&&!text('尚未添加到任何账号')); "
         "await site('pearnly_core.remote.api.remove',{computer:linked.computer}); return {off,code,empty,listed,removed:!!await until(()=>text('尚未添加到任何账号'),160)};"},
        {"name": "电脑控制另一台：窗口那一条还在", "js": DESK + head +
         f"const key='g'.repeat(43), other={OTHER!r}; const made=await site(PATHS.register,{{request_key:'flow-remote-b-'+Date.now(),device_key:key,device_name:other,rekey:true{express}}}); sessionStorage.flowRemote=made.token||''; "
         "await machine(PATHS.beat,{account_sets:[],companion_version:'1.13.0',max_payload_version:1,device:other}); "
         "await site('pearnly_core.remote.api.bind',{ticket:(await site('pearnly_core.remote.api.ticket',{device_key:key})).ticket}); document.dispatchEvent(new Event('visibilitychange')); "
         "press(await until(()=>[...document.querySelectorAll('[data-computer]')].find(e=>e.innerText.includes(other)))); press(await until(()=>button('进入桌面'))); "
         "const bar=await until(()=>document.querySelector('.cc-remote-screen [data-slot=\"cc-remote-window-bar\"]')); if(!bar) return {error:'no window bar: '+document.body.innerText.slice(0,200)}; "
         "const box=bar.getBoundingClientRect(), top=box.top===0&&Math.abs(box.width-innerWidth)<1, free=document.elementFromPoint(20,20)?.closest('[data-slot=\"cc-remote-window-bar\"],.cc-remote-bar')!=null, below=(await until(()=>document.querySelector('.cc-remote-main'))).getBoundingClientRect().top>=box.height; "
         "window.__acts=[]; const hit=[...bar.querySelectorAll('.cc-winbtn')].every(b=>{const r=b.getBoundingClientRect(); return b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));}); "
         "bar.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,button:0,detail:1})); bar.querySelector('.cc-winbtn').click(); bar.querySelector('.cc-winbtn[data-close]').click(); "
         "const acts=!!await until(()=>['move','minimize','close'].every(a=>window.__acts.includes(a))); "
         "press(await until(()=>button('退出')||button('关闭')||[...document.querySelectorAll('.cc-remote-bar button')][0])); return {top,free,below,hit,acts,left:!!await until(()=>!document.querySelector('.cc-remote-screen'))};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    checks = []
    for name in ("电脑连上站点", "手机打开码里的网址", "我的设备里有这台、改名", "电脑没启用：说原因", "重试：交回连接信息，再退出", "电脑那一页：启用后出二维码", "电脑控制另一台：窗口那一条还在"):
        seen = by.get(name) or {}
        if seen.get("skipped"):
            continue
        ok = bool(seen.get("token")) if name == "电脑连上站点" else bool(seen) and all(value is True for value in seen.values())
        checks.append({"case": name, "seen": seen, "ok": ok})
    return checks


def verify(lab, manifest, params, camera_code=None):
    """手机那一格：绑定带着改过的名字，两次连接都结束了，第二次真连上过。"""
    rows = lab.python(manifest["site"], f"""
print(json.dumps({{"phones": frappe.get_all({DOCTYPES[1]!r}, pluck="alias"),
                  "sessions": [[row.status, bool(row.connected_at), row.end_reason] for row in frappe.get_all({DOCTYPES[0]!r}, fields=["status", "connected_at", "end_reason"], order_by="requested_at")]}}))
""")
    if not any(rows["phones"]):
        return []  # 电脑那一格不改名，也没有电脑来答；手机那一格改名没成在步骤里就判不过
    return [{"case": "绑定与两次连接的记录", "seen": rows, "ok": rows["phones"] == ["บัญชี ชั้น 2"] and
             rows["sessions"] == [["ended", False, "remote_off"], ["ended", True, "ended_on_phone"]]}]


def cleanup(lab, manifest, params):
    lab.site_config(manifest["site"], params["before"])
    lab.python(manifest["site"], f"""
for doctype in {DOCTYPES!r}:
    frappe.db.delete(doctype)
frappe.db.commit()
print("{{}}")
""")
