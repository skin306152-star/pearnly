"""流程用例：上传前缩照片（`desk/photo.js`，Desk 各上传口经 `p.shrink_photo`，手机盘点页同一份）。

一张 4000×3000、EXIF 方向 6（手机竖拍）、四角四种颜色的照片，在页面里缩两次：浏览器原生路径，以及不认
`imageOrientation: "from-image"` 的浏览器（Chrome 111 及更早，Windows 7 / 8 停在 109；线上 12-21，这里让 `createImageBitmap`
照它的报错拒绝）。两次都要缩到 1800×2400 的 JPEG、按方向转正（四角颜色一致）、不往 Error Log 报错。

再到入库（明细行的物料图片，上限 1024）、采购、销售新建页的上传框里各放一张没超过尺寸、名字写成 .png 的 JPEG（框架手机「拍照」交来的就是这样，D-185）点上传：
实验站没配存放处，页面里把直传三步接住当它配了，两步交给服务端的名字都要是 .jpg；直传的字节不变，只有库存卡一律重压、变小（01-02）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from upload_phone_camera import HELP  # noqa: E402

CARD = "入库库存卡"
FORMS = [("pearnly-stock-in", CARD), ("pearnly-purchase", "采购"), ("pearnly-sales", "销售")]
TITLE = "上传前缩照片：新旧浏览器都缩到 2400、按拍摄方向转正"


def prepare(lab, manifest):
    return lab.python(manifest["site"], """
import base64, io
from PIL import Image
picture = Image.new("RGB", (4000, 3000), (255, 0, 0))
for box, color in (((2000, 0, 4000, 1500), (0, 255, 0)), ((0, 1500, 2000, 3000), (0, 0, 255)), ((2000, 1500, 4000, 3000), (255, 255, 255))):
    picture.paste(color, box)
exif = Image.Exif(); exif[274] = 6
out = io.BytesIO(); picture.save(out, "JPEG", quality=30, exif=exif)
small = io.BytesIO(); picture.resize((800, 600)).save(small, "JPEG", quality=60)
print(json.dumps({"photo": base64.b64encode(out.getvalue()).decode(), "small": base64.b64encode(small.getvalue()).decode()}))
""")


def steps(params, camera_code=None):
    return [{"name": "缩两次", "js": f"const photo={json.dumps(params['photo'])};" + """
const bytes=Uint8Array.from(atob(photo), c=>c.charCodeAt(0)), native=window.createImageBitmap, seen={}, caught=[], report=window.pearnlyCaught;
window.pearnlyCaught=error=>caught.push(String(error));
for (const mode of ['native','old']) {
  if (mode==='old') window.createImageBitmap=(file, options)=>options?.imageOrientation==='from-image'
    ? Promise.reject(new TypeError("The provided value 'from-image' is not a valid enum value of type ImageOrientation.")) : native.call(window, file, options);
  const small=await frappe.pearnly.shrink_photo(new File([bytes], 'IMG_1.jpg', {type:'image/jpeg'}));
  window.createImageBitmap=native;
  const bitmap=await createImageBitmap(small), canvas=document.createElement('canvas'), context=canvas.getContext('2d');
  canvas.width=bitmap.width; canvas.height=bitmap.height; context.drawImage(bitmap,0,0);
  const at=(x,y)=>[...context.getImageData(Math.floor(bitmap.width*x), Math.floor(bitmap.height*y), 1, 1).data].slice(0,3).map(n=>n>128?1:0).join('');
  seen[mode]={size:[bitmap.width,bitmap.height], type:small.type, corners:[at(.1,.1),at(.9,.1),at(.1,.9),at(.9,.9)]};
}
window.pearnlyCaught=report;
return {...seen, caught};"""}] + [{"name": label, "js": HELP + f"const small={json.dumps(params['small'])}, route={json.dumps(route)};" + """
frappe.set_route(route); await until(()=>pageOf(route),20000); await idle(); await sleep(600); frappe.set_route(route,'new');
await until(()=>frappe.get_route()[1]==='new',20000); await idle(); await sleep(1200); const page=pageOf(route); if(!page) return {error:'page did not open'};
const manual=all('input[type=checkbox], input[type=radio]',page)[1]; if(route!=='pearnly-stock-in'&&manual&&!manual.checked){manual.click(); await idle(); await sleep(1000);}
const button=await openUploader(page); if(!button) return {error:'no attachment button opened the uploader'};
const bytes=Uint8Array.from(atob(small), c=>c.charCodeAt(0)), seen={button, names:[], put:null}, real=window.fetch;
const reply=message=>new Response(JSON.stringify({message}),{status:200,headers:{'Content-Type':'application/json'}});
window.fetch=async(url,options={})=>{ const text=String(url);
  if(/_upload_begin$/.test(text)){seen.names.push(options.body.get('filename'));return reply({direct:1,url:'/flow-direct-put',headers:{}});}
  if(text==='/flow-direct-put'){seen.put=options.body.size;return new Response('',{status:200});}
  if(/_upload_finish$/.test(text)){seen.names.push(options.body.get('filename'));return new Response(JSON.stringify({}),{status:417,headers:{'Content-Type':'application/json'}});}
  return real(url,options); };
try {
  const input=all('.modal.show input[type=file]').pop()||[...document.querySelectorAll('.modal.show input[type=file]')].pop(), pack=new DataTransfer();
  pack.items.add(new File([bytes],'capture_1.png',{type:'image/png'})); input.files=pack.files; input.dispatchEvent(new Event('change',{bubbles:true}));
  await until(()=>all('.modal.show .file-preview').length,8000); await sleep(400);
  const send=all('.modal.show .btn-modal-primary').pop(); if(send) send.click(); await until(()=>seen.names.length>1,10000);
} finally { window.fetch=real; }
await sleep(500); while(document.querySelector('.modal.show')){const n=document.querySelectorAll('.modal.show').length;await closeTop();if(document.querySelectorAll('.modal.show').length>=n)break;}
return {...seen, size:bytes.length};""", "shot": True} for route, label in FORMS]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "缩两次"), {})
    wanted = {"size": [1800, 2400], "type": "image/jpeg", "corners": ["001", "100", "111", "010"]}
    return [{"case": "浏览器原生路径", "seen": seen.get("native"), "ok": seen.get("native") == wanted},
            {"case": "不认 from-image 的浏览器", "seen": seen.get("old"), "ok": seen.get("old") == wanted},
            {"case": "没有往 Error Log 报错", "seen": seen.get("caught"), "ok": seen.get("caught") == []},
            *({"case": f"{label}：名字写成 .png 的 JPEG，直传两步交的都是 .jpg、" + ("重压变小" if label == CARD else "字节不变"), "seen": shown,
               "ok": shown.get("names") == ["capture_1.jpg"] * 2 and bool(shown.get("size"))
               and (0 < (shown.get("put") or 0) < shown["size"] if label == CARD else shown.get("put") == shown["size"])}
              for label, shown in ((label, next((r.get("value") or {} for r in results if r.get("step") == label), {})) for _route, label in FORMS))]


def verify(lab, manifest, params, camera_code=None):
    return []  # 只在页面里缩；直传三步由页面接住，没有真的存
