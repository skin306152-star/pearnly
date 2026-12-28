"""流程用例：LINE 扫身份证取景页，相机先被拒、再改回「允许」（12-27）。

页面脚本跑之前放一个假的权限状态（`PRELOAD`）：起初「不允许」，取相机返回 `NotAllowedError`；之后变成「允许」并发出变化，
同人在地址栏的图标里打开开关。被拒时应当说去哪里打开（各扫码页同一句）和原来的出路（回聊天发照片）；允许后应当自己开相机、出取景提示，不用回聊天重新进。只读页面，不传照片、不写库。
"""
from __future__ import annotations

TITLE = "DMS 扫身份证：改回允许后自己开相机"
PRELOAD = (
    "(()=>{const s=Object.assign(new EventTarget(),{state:'denied'});window.__camera=s;navigator.permissions.query=async()=>s;"
    "const ask=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);window.__asks=0;"
    "navigator.mediaDevices.getUserMedia=(...a)=>{window.__asks++;return s.state==='granted'?ask(...a)"
    ":Promise.reject(new DOMException('denied','NotAllowedError'));};})()"
)
READY = "!!document.querySelector('.pn-scan')"


def prepare(lab, manifest):
    return {"cases": []}


def steps(params, camera_code=None):
    return [
        {"name": "先拒后允许", "js":
         "const until=async(f)=>{for(let k=0;k<60;k++){const v=f();if(v)return v;await new Promise(r=>setTimeout(r,250));}return null;};"
         "const tip=()=>(document.querySelector('.pn-scan-tip')||{}).innerText||'';"
         "const live=()=>{const v=document.querySelector('.pn-scan-video');return v&&v.srcObject&&v.videoWidth>0;};"
         "const refused=await until(()=>window.__asks===1&&tip());const early=!!live();"
         "const all=()=>[...document.querySelectorAll('.pn-scan-tip')].map(e=>e.innerText.trim());"
         "const said=await until(()=>all().length===2&&all())||all();"
         "const bag=((await (await fetch('/api/method/pearnly_core.browser_text.browser_text?keys='+encodeURIComponent(JSON.stringify("
         "['common.scan.denied','common.scan.denied_android','common.scan.denied_ios','dms.edit.scanNoCamera'])))).json())||{}).message||{};"
         "const known=(text,start)=>Object.keys(bag).find(k=>k.startsWith(start)&&Object.values(bag[k]).includes(text))||'';"
         "const guide=known(said[0],'common.scan.denied'),other=known(said[1],'dms.edit.scanNoCamera');"
         "await new Promise(r=>setTimeout(r,500));"
         "window.__camera.state='granted';window.__camera.dispatchEvent(new Event('change'));"
         "const on=!!(await until(live));await new Promise(r=>setTimeout(r,500));"
         "return {refused, said, guide, other, early, on, left: all().length, asks: window.__asks, tip: tip()};", "shot": True},
    ]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "先拒后允许"), {})
    return [
        {"case": "the refused camera is said on the page", "seen": seen, "ok": bool(seen.get("refused")) and not seen.get("early")},
        {"case": "the page says where to turn the camera on, and the chat as the other way", "seen": seen,
         "ok": bool(seen.get("guide")) and bool(seen.get("other")) and seen.get("left") == 1},
        {"case": "allowing the camera opens it once by itself", "seen": seen,
         "ok": bool(seen.get("on")) and seen.get("asks") == 2 and seen.get("tip") != seen.get("refused")},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []
