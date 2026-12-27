"""流程用例：Cowork 连续盘点录入（11-02 起一个框：打字选物料、回车按码认、框内扫码图标开扫码器，扫完自动接下一项）。

每套数据现场上传一份小盘点（两件：一件带条码，一件不带）：
- 输码回车认出那件 → 出录入区、扫码器没开；保存后（按钮叫「继续」）回到框里、不开相机；
- 框里打第二件名称的一段 → 下拉只出本次任务的物料（服务端按页查），选中直接出录入区；保存后同样回到框里；
- 第一件保存前附照片（D-156）：坏的 .jpg 当场退，说的是「无法读取此照片」那句、不是 500；TIFF 收下，保存前显示文件图标加文件名，保存后
  库里是 JPEG；
- 手机宽另走一遍假摄像头：点框内扫码图标 → 读到条码 → 扫码器关、出录入区；点「继续」后扫码器自动再开（跳过刚扫的码），能手动关。
库里每件各一条记录，数量对。
"""
from __future__ import annotations

import base64
import json
import random
import struct
import uuid

from stocktake_lib import CAMERA_ASKS, SCAN, type_code

TITLE = "Cowork 盘点：一个框打字 / 输码 / 扫码，扫完自动接下一项"


def _ean(seed: int) -> str:
    """店内码段（200 开头）的 EAN-13，假摄像头画面用它。"""
    first12 = "200" + str(seed).zfill(9)[-9:]
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(first12))
    return first12 + str((10 - total % 10) % 10)


def _tiff() -> str:
    """一张 8×8 的灰度 TIFF（浏览器显示不了、服务端读得出），base64。"""
    tags = [(256, 8), (257, 8), (258, 8), (259, 1), (262, 1), (273, 122), (277, 1), (278, 8), (279, 64)]
    return base64.b64encode(struct.pack("<2sHIH", b"II", 42, 8, len(tags)) + b"".join(struct.pack("<HHII", tag, 4, 1, value) for tag, value in tags)
                            + struct.pack("<I", 0) + bytes(range(0, 256, 4))).decode()


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    barcode = _ean(random.randint(1, 999999999))
    rows = [(f"CWF{tag}A", f"Flow scan A {tag}", barcode, "pcs", 5), (f"CWF{tag}B", f"Flow typed B {tag}", "", "pcs", 3)]
    out = lab.python(manifest["site"], f"""
import io
from openpyxl import load_workbook
from pearnly_cowork.stocktake import upload
frappe.set_user("admin@cowork.regression")
book = load_workbook(io.BytesIO(upload.template()))
for code, name, barcode, unit, qty in {rows!r}:
    book.active.append([code, name, barcode, unit, qty, "", "Main", "A-1", ""])
data = io.BytesIO(); book.save(data)
task = upload.create("flow entry {tag}", {str(uuid.uuid4())!r}, data.getvalue())
frappe.db.commit()
items = frappe.get_all("Cowork Stocktake Item", filters={{"task": task["id"]}}, fields=["name", "product_code"],
                       limit_page_length=10)
print(json.dumps({{"count": task["id"], "items": {{r.product_code: r.name for r in items}}}}))
""")
    first, second = rows
    return {"count": out["count"], "first": {"code": first[0], "name": first[1], "item": out["items"][first[0]]},
            "second": {"name": second[1], "item": out["items"][second[0]]},
            # 相机那一遍读的码（`run.py` 按 key 找 by_barcode）
            "cases": [{"key": "by_barcode", "scan": barcode}]}


IDLE = ("const idle=async()=>{let q=0;for(let k=0;k<80&&q<2;k++){await new Promise(r=>setTimeout(r,250));q=($.active===0)?q+1:0;}};")
SHOWN = ("const shown=()=>({entry: d.fields_dict.qty.$wrapper.is(':visible'), product_name: d.get_value('product_name')||'', "
         "camera_open: d.fields_dict.video.$wrapper.is(':visible')});")
# 经官方上传框交一张：回框里显示的字（收下了框会自己关，回空串）
PHOTOS = """const until=async(f,ms)=>{const t=Date.now();for(;;){const v=f();if(v)return v;if(Date.now()-t>ms)return null;await new Promise(r=>setTimeout(r,200));}};
const send=async(name,type,bytes)=>{const box=d.fields_dict.photos.$wrapper; box.find('> button').last().trigger('click');
  const up=await until(()=>[...document.querySelectorAll('.modal.show')].find(m=>m.querySelector('.file-uploader input[type=file]')),15000); if(!up) return 'no uploader';
  const dt=new DataTransfer(); dt.items.add(new File([bytes],name,{type})); const file=up.querySelector('.file-uploader input[type=file]'); file.files=dt.files; file.dispatchEvent(new Event('change',{bubbles:true}));
  const go=await until(()=>[...up.querySelectorAll('.btn-primary')].find(b=>b.offsetParent&&!b.disabled),10000); if(!go) return 'no upload button';
  await new Promise(r=>setTimeout(r,400)); go.click();
  const said=await until(()=>!up.classList.contains('show')?'closed':(up.querySelector('.file-error, .alert-danger, .text-danger')||{}).innerText,20000);
  if(said==='closed') return ''; const all=up.innerText; $(up).modal('hide'); await new Promise(r=>setTimeout(r,700)); return all||'nothing said';};
const broken=await send('broken.jpg','image/jpeg',new Uint8Array(300).fill(7));
const scan=await send('scan.tif','image/tiff',Uint8Array.from(atob(TIFF),c=>c.charCodeAt(0)));
const host=d.fields_dict.photos.$wrapper[0]; await until(()=>host.querySelector('.pearnly-photo-file'),8000);
const tile=host.querySelector('.pearnly-photo-file'), size=tile&&tile.getBoundingClientRect();
const photos={broken, scan, images: host.querySelectorAll('.pearnly-count-photo img').length, tile: tile&&tile.innerText.trim(), icon: !!(tile&&tile.querySelector('svg')), size: size&&[size.width,size.height]};"""
SAVE = ("d.set_value('qty', QTY); await new Promise(r=>setTimeout(r,300)); d.get_primary_btn().trigger('click'); "
        "await new Promise(r=>setTimeout(r,300)); await idle(); await new Promise(r=>setTimeout(r,800)); "
        "const camera_after=d.fields_dict.video.$wrapper.is(':visible'); "
        "if (camera_after) d.fields_dict.close_camera.$input.trigger('click'); await new Promise(r=>setTimeout(r,300)); "
        "return {...seen, saved: true, camera_after, focus_code: document.activeElement === d.fields_dict.code.input, "
        "camera_closed: !d.fields_dict.video.$wrapper.is(':visible'), button: d.get_primary_btn().text().trim(), "
        "camera_asks: " + CAMERA_ASKS + "};")


def steps(params, camera_code=None):
    start = {"name": "开始盘点", "js": IDLE + "const btn=()=>[...document.querySelectorAll('.page-head .primary-action, .page-head .btn-primary')].find(e=>e.offsetParent); "
             "for(let k=0;k<80&&!btn();k++) await new Promise(r=>setTimeout(r,250)); const b=btn(); if(!b) return {error:'no start button'}; b.click(); "
             "for(let k=0;k<80&&!(window.cur_dialog&&cur_dialog.fields_dict.code);k++) await new Promise(r=>setTimeout(r,250)); await idle(); "
             "const d=cur_dialog; return {camera_open: d.fields_dict.video.$wrapper.is(':visible'), "
             "scan_icon: d.fields_dict.code.$wrapper.find('.pearnly-link-scan').length};"}
    head = IDLE + "const d=cur_dialog; if(!d||!d.fields_dict.code) return {error:'no stocktake dialog'};" + SHOWN
    if camera_code:
        return [start, {"name": "扫码", "js": head + SCAN
                        + "for (let k=0;k<80 && !d.fields_dict.qty.$wrapper.is(':visible');k++) await new Promise(r=>setTimeout(r,250)); await idle();"
                        "const seen=shown();" + SAVE.replace("QTY", "4")}]
    return [start,
            {"name": "输码", "js": head + type_code(json.dumps(params["first"]["code"])) + "await idle();"
             "for (let k=0;k<40 && !d.fields_dict.qty.$wrapper.is(':visible');k++) await new Promise(r=>setTimeout(r,250));"
             + PHOTOS.replace("TIFF", json.dumps(_tiff())) + "const seen={...shown(), photos};" + SAVE.replace("QTY", "2")},
            {"name": "打字选物料", "js": head + "const c=d.fields_dict.code; c.$input.trigger('focus');"
             f"c.$input.val({json.dumps(params['second']['name'][:12])}); c.input.dispatchEvent(new Event('input', {{bubbles: true}}));"
             "for (let k=0;k<40 && !(c.awesomplete && c.awesomplete.ul && c.awesomplete.ul.children.length);k++) await new Promise(r=>setTimeout(r,250));"
             "const items=[...(c.awesomplete?.ul?.children||[])].map(li=>(li.innerText||'').trim());"
             f"const hit=[...(c.awesomplete?.ul?.children||[])].find(li=>(li.innerText||'').includes({json.dumps(params['second']['name'])}));"
             "if (hit) hit.click();"
             "for (let k=0;k<40 && !d.fields_dict.qty.$wrapper.is(':visible');k++) await new Promise(r=>setTimeout(r,250)); await idle();"
             "const seen={...shown(), items};" + SAVE.replace("QTY", "1")}]


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    opened = by.get("开始盘点") or {}
    checks = [{"case": "the dialog opens with the box and its scan icon, camera closed", "seen": opened,
               "ok": opened.get("scan_icon") == 1 and opened.get("camera_open") is False}]
    if camera_code:
        seen = by.get("扫码") or {}
        checks += [{"case": "a scanned product shows its fields and the scanner closes", "seen": seen,
                    "ok": seen.get("entry") is True and seen.get("product_name") == params["first"]["name"] and seen.get("camera_open") is False},
                   {"case": "continue reopens the scanner and it can be closed", "seen": seen,
                    "ok": seen.get("camera_after") is True and seen.get("camera_closed") is True},
                   {"case": "continue reuses the camera, it is not asked for again", "seen": seen.get("camera_asks"),
                    "ok": seen.get("camera_asks") == 1}]
        return checks
    for step, name in (("输码", params["first"]["name"]), ("打字选物料", params["second"]["name"])):
        seen = by.get(step) or {}
        checks += [{"case": f"{step}: the product shows its fields, camera stays closed", "seen": seen,
                    "ok": seen.get("entry") is True and seen.get("product_name") == name and seen.get("camera_open") is False},
                   {"case": f"{step}: continue goes back to the box without the camera", "seen": seen,
                    "ok": seen.get("camera_after") is False and seen.get("focus_code") is True}]
    photos = (by.get("输码") or {}).get("photos") or {}
    checks += [{"case": "a broken jpg is refused with the sentence that says what to do, not a 500", "seen": photos.get("broken"),
                "ok": "JPEG" in (photos.get("broken") or "") and "500" not in photos["broken"]},
               {"case": "a TIFF is taken and shown as a file icon with its name before saving", "seen": photos,
                "ok": photos.get("scan") == "" and photos.get("images") == 0 and str(photos.get("tile") or "").startswith("scan")
                and photos.get("icon") is True and photos.get("size") == [88, 88]}]
    items = (by.get("打字选物料") or {}).get("items") or []
    checks.append({"case": "typing lists only products of this count", "seen": items,
                   "ok": bool(items) and all(params["second"]["name"][:12] in item or "Flow" in item for item in items)
                   and any(params["second"]["name"] in item for item in items)})
    return checks


def verify(lab, manifest, params, camera_code=None):
    rows = lab.python(manifest["site"], f"""
rows = frappe.get_all("Cowork Stocktake Entry", filters={{"task": {params['count']!r}, "voided": 0}}, fields=["item", "quantity"],
                      limit_page_length=20)
print(json.dumps([{{"item": r.item, "qty": float(r.quantity)}} for r in rows]))
""")
    expect = {params["first"]["item"]: 4.0} if camera_code else {params["first"]["item"]: 2.0, params["second"]["item"]: 1.0}
    got = {r["item"]: r["qty"] for r in rows}
    # 录入框的物料查询：没有盘点权限的岗位查不到；有权限的只回本任务的行
    guard = lab.python(manifest["site"], f"""
from pearnly_cowork.stocktake import desk_api
out = {{}}
for user in ("work@cowork.regression", "stocktake@cowork.regression"):
    frappe.set_user(user)
    try:
        out[user] = [row[0] for row in desk_api.api_stock_count_item_search("Cowork Stocktake Item", "", "name", 0, 10,
                                                                         {{"count": {params['count']!r}}})]
    except frappe.PermissionError:
        out[user] = "denied"
print(json.dumps(out))
""")
    mine = {params["first"]["item"], params["second"]["item"]}
    kept = lab.python(manifest["site"], f"""
entries = frappe.get_all("Cowork Stocktake Entry", filters={{"task": {params['count']!r}, "voided": 0}}, pluck="name", limit_page_length=20)
files = [frappe.get_doc("File", name) for name in frappe.get_all("File", filters={{"attached_to_doctype": "Cowork Stocktake Entry", "attached_to_name": ["in", entries]}}, pluck="name")]
print(json.dumps([[f.file_name.rsplit(".", 1)[1], open(f.get_full_path(), "rb").read(3).hex()] for f in files]))
""")
    return [{"case": "the TIFF is kept as one JPEG", "saved": kept, "ok": kept == ([] if camera_code else [["jpg", "ffd8ff"]])},
            {"case": "each counted product saved once with its quantity", "saved": rows, "ok": got == expect and len(rows) == len(expect)},
            {"case": "item search refused without stocktake rights, only this count's rows with them", "saved": guard,
             "ok": guard.get("work@cowork.regression") == "denied" and set(guard.get("stocktake@cowork.regression") or []) == mine}]
