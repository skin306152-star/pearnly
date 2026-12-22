"""流程用例：上传前缩照片（`desk/photo.js`，Desk 各上传口经 `p.shrink_photo`，手机盘点页同一份）。

一张 4000×3000、EXIF 方向 6（手机竖拍）、四角四种颜色的照片，在页面里缩两次：浏览器原生路径，以及不认
`imageOrientation: "from-image"` 的浏览器（Chrome 111 及更早，Windows 7 / 8 停在 109；线上 12-21，这里让 `createImageBitmap`
照它的报错拒绝）。两次都要缩到 1800×2400 的 JPEG、按方向转正（四角颜色一致）、不往 Error Log 报错。
"""
from __future__ import annotations

import json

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
print(json.dumps({"photo": base64.b64encode(out.getvalue()).decode()}))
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
return {...seen, caught};"""}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "缩两次"), {})
    wanted = {"size": [1800, 2400], "type": "image/jpeg", "corners": ["001", "100", "111", "010"]}
    return [{"case": "浏览器原生路径", "seen": seen.get("native"), "ok": seen.get("native") == wanted},
            {"case": "不认 from-image 的浏览器", "seen": seen.get("old"), "ok": seen.get("old") == wanted},
            {"case": "没有往 Error Log 报错", "seen": seen.get("caught"), "ok": seen.get("caught") == []}]


def verify(lab, manifest, params, camera_code=None):
    return []  # 只在页面里缩，不上传
