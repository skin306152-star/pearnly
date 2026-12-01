"""盘点录入弹窗（ERP / Cowork 同一个）的页面操作片段（11-02 起一个框：打字选物料、回车按码认、框内扫码图标开扫码器）。

页面步骤里弹窗变量叫 `d`。
"""
from __future__ import annotations


def type_code(code_js: str) -> str:
    """框里填一个码回车（扫码枪 / 手打编码），`code_js` 是 JS 表达式（已 json.dumps 的字符串）。"""
    return (f"d.fields_dict.code.$input.val({code_js}); "
            "d.fields_dict.code.input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true})); "
            "await new Promise(r=>setTimeout(r,300));")


# 数页面要了几次相机（`getUserMedia`）：「继续」在同一路相机上恢复，不再要（LINE 每次要都会再问权限，11-03）
COUNT_CAMERA = ("if(!window.__pearnly_asks){window.__pearnly_asks=0;const md=navigator.mediaDevices;const o=md.getUserMedia.bind(md);"
                "md.getUserMedia=(...a)=>{window.__pearnly_asks++;return o(...a);};}")
CAMERA_ASKS = "window.__pearnly_asks||0"
# 点框内右侧的扫码图标开扫码器（先装上计数）
SCAN = COUNT_CAMERA + "d.fields_dict.code.$wrapper.find('.pearnly-link-scan').trigger('click');"
# 弹窗里有没有那颗扫码图标
HAS_SCAN = "d.fields_dict.code.$wrapper.find('.pearnly-link-scan').length"


# ── 第二颗按钮（连续盘点叫「完成」）先保存再走（用户 12-01「任何时候点完成都保存」）：ERP / Cowork 两条流程同一套步骤 ──
_IDLE = ("const idle=async()=>{let q=0;for(let k=0;k<80&&q<2;k++){await new Promise(r=>setTimeout(r,250));q=($.active===0)?q+1:0;}};"
         "const wait=async ok=>{for(let k=0;k<80&&!ok();k++) await new Promise(r=>setTimeout(r,250));};")
# 点页头「开始盘点」开连续录入弹窗（站点刚迁移完第一次很慢：等按钮出来）
_OPEN = ("const btn=()=>[...document.querySelectorAll('.page-head .primary-action, .page-head .btn-primary')].find(e=>e.offsetParent);"
         "await wait(()=>btn()); const b=btn(); if(!b) return {error:'no start button'}; b.click();"
         "await wait(()=>window.cur_dialog&&cur_dialog.fields_dict.code&&cur_dialog.$wrapper.is(':visible')); await idle();"
         "const d=cur_dialog; if(!d||!d.fields_dict.code) return {error:'no stocktake dialog'};")
_FIND = ("await idle(); await wait(()=>d.fields_dict.qty.$wrapper.is(':visible')); await idle();")
_DONE = ("const label=d.get_secondary_btn().text().trim(); d.get_secondary_btn().trigger('click');"
         "await new Promise(r=>setTimeout(r,500)); await idle(); await new Promise(r=>setTimeout(r,500));")
_STATE = ("open: d.$wrapper.is(':visible'), prompt: $('.modal.show .msgprint').filter(':visible').length,"
          "entry: d.fields_dict.qty.$wrapper.is(':visible')")


def done_steps(code: str) -> list[dict]:
    """三步：空白点「完成」直接走；认出物料不填数量点「完成」停住出原生提示、点右上角关闭能走；填数量点「完成」存好再走。"""
    code_js = __import__("json").dumps(code)
    return [
        {"name": "空白点完成", "js": _IDLE + _OPEN + _DONE + "return {label, " + _STATE + "};"},
        {"name": "数量空点完成", "js": _IDLE + _OPEN + type_code(code_js) + _FIND
         + "d.fields_dict.qty.$input.val(''); " + _DONE
         + "const stopped={label, " + _STATE + "}; frappe.msg_dialog?.hide(); await new Promise(r=>setTimeout(r,400));"
         "d.$wrapper.find('.modal-header .btn-modal-close').trigger('click'); await new Promise(r=>setTimeout(r,500)); await idle();"
         "return {...stopped, closed_by_x: !d.$wrapper.is(':visible')};"},
        {"name": "填数量点完成", "js": _IDLE + _OPEN + type_code(code_js) + _FIND
         + "await d.set_value('qty', 3); await new Promise(r=>setTimeout(r,300));" + _DONE
         + "await wait(()=>!d.$wrapper.is(':visible')); return {label, " + _STATE + "};"},
    ]


def done_judge(results) -> list[dict]:
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    blank, empty, filled = by.get("空白点完成") or {}, by.get("数量空点完成") or {}, by.get("填数量点完成") or {}
    return [
        {"case": "nothing scanned: done leaves at once", "seen": blank, "ok": blank.get("open") is False and not blank.get("prompt")},
        {"case": "product found, no quantity: done stays with the native prompt", "seen": empty,
         "ok": empty.get("open") is True and empty.get("entry") is True and bool(empty.get("prompt"))},
        {"case": "the close button still leaves without saving", "seen": empty, "ok": empty.get("closed_by_x") is True},
        {"case": "quantity filled: done saves and leaves", "seen": filled, "ok": filled.get("open") is False and not filled.get("prompt")},
    ]
