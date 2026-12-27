"""流程用例：手机上传框「摄像头」——打开相机又取消，页面不被挤坏、填的还在；相机没开起来时说去哪里打开（D-157、D-158，三星 Chrome）。

框架手机拍照（`frappe.ui.Capture.show_for_mobile`）往页面里加一个调相机的文件框，取消时不删、又没真的藏起来，整页被它挤窄。
照人的路径：打开入库 / 出库 / 采购 / 销售新建页，先填一格 → 点附件按钮出上传框 → 点「摄像头」→ 在相机里按返回，连着三次 → 关掉上传框：
正文宽度与位置不变、页面里没留下东西、填的还在。相机开了马上按返回也算开过。再试没开起来的（页面一直看得见）：点了马上回「取消」（系统权限被永久拒绝）、
授权框开了一阵才点「不允许」（D-180），都给 `common.scan.photo_denied` 那一句。
系统的选文件框无头浏览器开不出来：页面里把文件框的 `click` 换成记下来，由这里替它回「取消」或「选好了」。不上传、不保存，库里核没有多出文件。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import JS  # noqa: E402

TITLE = "手机上传框「摄像头」：取消不挤坏页面，相机没开起来给指引"
HELP = JS + """
const picker=[];if(!HTMLInputElement.prototype.__held){const click=HTMLInputElement.prototype.click;HTMLInputElement.prototype.__held=true;window.__picker=[];
  HTMLInputElement.prototype.click=function(){if(this.type==='file'&&this.hasAttribute('capture')){window.__picker.push(this);return;}return click.call(this);};}
const cover=on=>{Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>on?'hidden':'visible'});document.dispatchEvent(new Event('visibilitychange'));};
const cameraButton=()=>all('.modal.show .btn-file-upload').find(b=>b.textContent.trim()===__('Camera'));
const closeTop=async()=>{const m=[...document.querySelectorAll('.modal.show')].pop();if(m)(m.querySelector('.btn-modal-close')||m.querySelector('[data-dismiss=modal]')).click();await sleep(700);};
// 按附件那类按钮一个个点，点出上传框的那个就是入口
const openUploader=async(root)=>{for(const tab of [null,...all('.form-tabs .nav-link, .nav-tabs .nav-link, [role=tab]',root)]){if(tab){tab.click();await sleep(500);}const found=await openHere(root);if(found)return found;}return '';};
const openHere=async(root)=>{const words=/แนบ|ไฟล์|อัปโหลด|หลักฐาน|รูป|附件|文件|上传|凭证|照片|attach|upload|file|slip|photo/i;
  for(const b of all('button, .btn, a.btn',root).filter(b=>words.test(b.textContent+' '+(b.getAttribute('data-fieldname')||'')+' '+(b.title||'')))){const before=document.querySelectorAll('.modal.show').length;
    b.click();if(await until(cameraButton,2500))return b.textContent.trim()||b.getAttribute('data-fieldname');while(document.querySelectorAll('.modal.show').length>before)await closeTop();}return '';};
const place=el=>{const r=el.getBoundingClientRect();return [Math.round(r.left),Math.round(r.width)];};
const left=()=>[...document.body.children].filter(e=>e.matches('input[type=file]')).map(e=>getComputedStyle(e).display);
const tryCamera=async(page,button)=>{
  const at0=place(page),rounds=[];for(let k=0;k<3;k++){const n=window.__picker.length;cameraButton().click();await until(()=>window.__picker.length>n,4000);const input=window.__picker.at(-1);
    cover(true);await sleep(k?900:150);cover(false);input.dispatchEvent(new Event('cancel',{bubbles:true}));await sleep(300);rounds.push({asked:window.__picker.length-n,left:left().length,hint:all('.modal.show .msgprint').length});}
  const n=window.__picker.length;cameraButton().click();await until(()=>window.__picker.length>n,4000);const shown=left();window.__picker.at(-1).dispatchEvent(new Event('cancel',{bubbles:true}));
  const hint=async()=>{const text=await until(()=>all('.modal.show .msgprint').map(e=>e.textContent.trim()).find(Boolean),4000)||'';if(text){const box=[...document.querySelectorAll('.modal.show')].find(m=>m.querySelector('.msgprint'));(box.querySelector('.btn-modal-close')||box.querySelector('[data-dismiss=modal]')).click();await sleep(700);}return text;};
  const said=await hint(),m=window.__picker.length;await sleep(1100);cameraButton().click();await until(()=>window.__picker.length>m,4000);await sleep(2200);window.__picker.at(-1).dispatchEvent(new Event('cancel',{bubbles:true}));const slow=await hint();
  await closeTop();return {button,at0,at1:place(page),rounds,shown,said,slow,want:__('common.scan.photo_denied'),left:left().length};};
"""
FORMS = [("pearnly-stock-in", "入库"), ("pearnly-stock-out", "出库"), ("pearnly-purchase", "采购"), ("pearnly-sales", "销售")]


def prepare(lab, manifest):
    return {"files": lab.python(manifest["site"], "print(json.dumps({'n': frappe.db.count('File')}))")["n"], "cases": []}


def steps(params, camera_code=None):
    return [{"name": label, "js": HELP + f"""
frappe.set_route('{route}'); await until(()=>pageOf('{route}'),20000); await idle(); await sleep(600); frappe.set_route('{route}','new');
await until(()=>frappe.get_route()[1]==='new',20000); await idle(); await sleep(1200); const page=pageOf('{route}'); if(!page) return {{error:'page did not open'}};
// 采购、销售新建先选录入方式：默认「上传识别」（实验室没配识别），改选「手动录入」才有普通附件
const manual=all('input[type=checkbox], input[type=radio]',page)[1]; if(['pearnly-purchase','pearnly-sales'].includes('{route}')&&manual&&!manual.checked){{manual.click(); await idle(); await sleep(1000);}}
const note=all('textarea, input[type=text]',page).filter(e=>!e.readOnly&&!e.disabled&&!e.value&&!e.closest('.awesomplete, .link-field, .grid-row, .search-bar')).pop(); if(note) setInput(note,'keep me');
const button=await openUploader(page); if(!button) return {{error:'no attachment button opened the uploader'}};
const seen=await tryCamera(page,button); return {{...seen, kept: note?note.value:null}};""", "shot": True} for route, label in FORMS]


def check(name, seen):
    rounds = seen.get("rounds") or []
    return [
        {"case": f"{name}：相机里取消三次，页面没被挤、没留下东西", "seen": {k: seen.get(k) for k in ("button", "at0", "at1", "rounds", "left")},
         "ok": len(rounds) == 3 and all(r["asked"] == 1 and r["left"] == 0 and not r["hint"] for r in rounds) and seen.get("at0") == seen.get("at1") and seen.get("left") == 0},
        {"case": f"{name}：相机没开起来，说去哪里打开", "seen": {k: seen.get(k) for k in ("said", "slow", "want", "shown")},
         "ok": bool(seen.get("want")) and seen["want"] in (seen.get("said") or "") and seen["want"] in (seen.get("slow") or "") and seen.get("shown") == ["none"]},
    ]


def judge(params, results, camera_code=None):
    out = []
    for r in results:
        seen = r.get("value") or {}
        if isinstance(seen, dict) and seen.get("button") is not None:
            out += check(r["step"], seen)
            out.append({"case": f"{r['step']}：填的还在", "seen": seen.get("kept"), "ok": seen.get("kept") == "keep me"})
    return out or [{"case": "nothing was tried", "seen": results, "ok": False}]


def verify(lab, manifest, params, camera_code=None):
    now = lab.python(manifest["site"], "print(json.dumps({'n': frappe.db.count('File')}))")["n"]
    return [{"case": "没有多出文件", "seen": [params["files"], now], "ok": now == params["files"]}]
