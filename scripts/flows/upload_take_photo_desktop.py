"""流程用例：上传框「拍照」（电脑）—— 相机打不开时给相机权限第 ③ 步的提示（去地址栏开权限），不是框架那句笼统的话。

产品地图 shared.scan.upload.take-photo（11-04 相机入口逐个成行后补的测试；ERP 与 Cowork 共用，这里在 ERP 站点上跑）。
照人的路径：打开框架上传框（`frappe.ui.FileUploader`）→ 点「相机」→ 框架的拍照（`frappe.ui.Capture`）在电脑上开网页相机；
页面里让取相机返回「没有权限」（`NotAllowedError`，同电脑上相机被拒），共用层 `public/desk/scan.js` 改写的 `show_for_desktop`
应当弹出术语表 `common.scan.denied` 那一句，并且**不进站点 Error Log**（11-05 主会话：相机被拒是正常情况，只提示、不上报；
run.py 每格自带的「client errors in Error Log」检查就是这条断言）。只在电脑宽度有意义（手机上「拍照」调手机自己的相机应用）。
之后在地址栏图标里改回「允许」（页面里放一个假的权限状态，变成允许并发出变化）：提示自己收起、拍照的画面出来，不用再点（12-27）。
第二步放回假摄像头再开一次：取景要有画面、在播，点拍照后照片进上传列表（12-27 相机入口加严；不点上传）。
不落库：库里核的是这一遍没有多出上传文件。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import JS  # noqa: E402

TITLE = "上传框拍照（电脑）：相机打不开给第 ③ 步提示，打得开有画面、拍得出照片"


def prepare(lab, manifest):
    files = lab.python(manifest["site"], "print(json.dumps({'files': frappe.db.count('File')}))")["files"]
    return {"files": files, "cases": []}


def steps(params, camera_code=None):
    return [
        {"name": "拍照", "js": JS + """
frappe.set_route('pearnly-products'); await until(()=>pageOf('pearnly-products'), 20000); await idle();
// 电脑上相机被拒：取相机直接返回 NotAllowedError（同浏览器里关了相机权限）
const status = Object.assign(new EventTarget(), {state: 'denied'}), ask = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
navigator.permissions.query = async () => status;
navigator.mediaDevices.getUserMedia = (...a) => status.state === 'granted' ? ask(...a) : Promise.reject(Object.assign(new Error('denied'), {name: 'NotAllowedError'}));
new frappe.ui.FileUploader({allow_multiple: false});
const camera=await until(()=>all('.modal.show button, .modal.show .btn').find(b=>b.textContent.trim()===__('Camera')), 15000);
if(!camera) return {error:'no camera button in the uploader'};
camera.click();
const shown=await until(()=>all('.modal.show .msgprint, .modal.show .modal-body').map(e=>e.textContent.trim()).find(t=>t.includes(__('common.scan.denied'))), 15000);
const texts=all('.modal.show .msgprint').map(e=>e.textContent.trim());
await new Promise(r=>setTimeout(r,600));
status.state='granted'; status.dispatchEvent(new Event('change'));
const video=await until(()=>all('.modal.show video').find(v=>v.videoWidth>0 && v.readyState>=2), 15000);
const left=all('.modal.show .msgprint').map(e=>e.textContent.trim()).filter(Boolean);
return {hint: !!shown, texts, expected: __('common.scan.denied'), carried_on: !!video, left};"""},
        {"name": "打得开", "js": JS + """
delete navigator.mediaDevices.getUserMedia;
document.querySelectorAll('.modal.show .btn-modal-close, .modal.show [data-dismiss=modal]').forEach(b=>b.click()); await new Promise(r=>setTimeout(r,1200));
new frappe.ui.FileUploader({allow_multiple: false});
const camera=await until(()=>all('.modal.show button, .modal.show .btn').filter(b=>b.textContent.trim()===__('Camera')).pop(), 15000);
if(!camera) return {error:'no camera button'};
camera.click();
const v=await until(()=>all('.modal.show video, video').find(e=>e.videoWidth&&e.readyState>=2&&e.clientWidth), 15000);
if(!v) return {error:'no picture', texts: all('.modal.show').map(e=>e.innerText.slice(0,200))};
const t0=v.currentTime; await new Promise(r=>setTimeout(r,700));
const c=document.createElement('canvas');c.width=32;c.height=32;const x=c.getContext('2d');x.drawImage(v,0,0,32,32);
const px=[...x.getImageData(0,0,32,32).data].filter((_,i)=>i%4!==3);const spread=Math.max(...px)-Math.min(...px);
const modal=v.closest('.modal')||document;const btns=[...modal.querySelectorAll('button')].filter(b=>b.offsetWidth).map(b=>b.textContent.trim());
const shot=[...modal.querySelectorAll('button')].filter(b=>b.offsetWidth).find(b=>[__('Take Photo'),__('common.scan.shoot'),__('Capture')].includes(b.textContent.trim()));
const live={w:v.videoWidth,h:v.videoHeight,shown:v.clientWidth*v.clientHeight,playing:v.currentTime>t0,spread};
if(shot) shot.click(); await new Promise(r=>setTimeout(r,1500));
const shownButtons=()=>[...document.querySelectorAll('.modal.show button')].filter(b=>b.offsetWidth);
const look=await until(()=>shownButtons().find(b=>b.textContent.trim()===__('Preview')), 5000); if(look) look.click(); await new Promise(r=>setTimeout(r,1200));
const imgs=all('.modal.show img').filter(i=>i.naturalWidth>50).map(i=>[i.naturalWidth,i.naturalHeight,(i.src||'').slice(0,22)]);
const mid=shownButtons().map(b=>b.textContent.trim());
const send=shownButtons().filter(b=>[__('Submit'),__('Upload'),__('Use Photo')].includes(b.textContent.trim())).pop(); const sent=send?send.textContent.trim():''; if(send) send.click(); await new Promise(r=>setTimeout(r,1500));
const listed=all('.modal.show .file-preview, .modal.show .file-name').map(e=>e.innerText.trim().slice(0,60));
return {...live,btns,clicked:shot?shot.textContent.trim():'',imgs, mid, sent, listed,
 after:[...document.querySelectorAll('.modal.show button')].filter(b=>b.offsetWidth).map(b=>b.textContent.trim())};""", "shot": True},
    ]


def judge(params, results, camera_code=None):
    shown = next((r.get("value") or {} for r in results if r.get("step") == "拍照"), {})
    return [{"case": "相机打不开给第 ③ 步提示（不是笼统报错）", "seen": shown, "ok": bool(shown.get("hint"))},
            {"case": "改回允许后提示收起、相机自己打开", "seen": shown, "ok": bool(shown.get("carried_on")) and not shown.get("left")},
            *(lambda c: [{"case": "打得开时有画面、在播", "seen": c, "ok": bool(c.get("w") and c.get("shown") and c.get("playing") and (c.get("spread") or 0) > 40)},
                         {"case": "拍出一张照片", "seen": {k: c.get(k) for k in ("imgs", "mid", "sent", "listed")}, "ok": bool(c.get("clicked") and c.get("imgs") and c.get("listed"))}])(
                next((r.get("value") or {} for r in results if r.get("step") == "打得开"), {}))]


def verify(lab, manifest, params, camera_code=None):
    files = lab.python(manifest["site"], "print(json.dumps({'files': frappe.db.count('File')}))")["files"]
    return [{"case": "没有多出上传文件", "seen": {"before": params["files"], "after": files}, "ok": files == params["files"]}]
