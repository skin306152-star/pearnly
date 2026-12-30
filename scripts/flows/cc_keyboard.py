"""流程用例：CC 对话页 `/assistant` 手机上键盘弹出时输入框露在键盘上方（12-02 iPhone 用户截图：新对话首页点输入框，
键盘弹起后输入框整个被键盘挡住）。

无头 Chrome 弹不出软键盘：步骤带 `height`（`ui_steps.mjs`）在这一步之前把手机视口改矮，模拟键盘弹出后可见区只剩上面那一截
（安卓 `interactive-widget=resizes-content` 的整页变矮；iOS 只缩可见区，CC 的手机外壳按 `lib/viewport.ts` 贴可见区，效果同一）。
高度取 330 与 250（最矮一档）：iPhone 第三方输入法（带候选条）加 Safari 自动填充条时可见区约剩这么多。
新对话首页（问候、公司条、快捷项、输入框）与已有对话两种都量：输入框整块在可见区里、中心点得到它自己、聚焦着；收起后仍在屏内。
另量手机横屏的两种（12-23）：键盘开着从竖屏转过来；引导卡在场、对话停在上面时弹键盘。
"""
from __future__ import annotations

import json
import uuid

from cc_lib import JS

TITLE = "CC 手机键盘：新对话首页与已有对话里，键盘弹出（可见区变矮）后输入框整块露在键盘上方"
READY = "document.readyState === 'complete' && !!document.querySelector('textarea[aria-label]')"
VISIBLE = 330
WIDE, WIDE_H, WIDE_KB = 800, 360, 100  # 手机横屏（三星约 800 × 360，宽 ≥ 768 走电脑布局）与键盘弹出后剩的可见高（12-03 三星 Chrome 实测约 100）
# 手机窄横屏（12-25 三星真机 D-109：显示密度调大后约 710 宽，不到 768、仍走手机布局）：地址栏下整页约 240，键盘弹出后只剩约 60
NARROW, NARROW_H, NARROW_KB = 710, 240, 60
LOW = 250  # 最矮一档（主会话 12-02）：第三方高键盘加自动填充条、小屏手机时可见区可能只剩这么多；底栏放不下时输入框优先

GUIDE = "qa('[data-slot=\"cc-guide-run\"]').pop()"

LIB = (
    "const until=async(f,n=120)=>{for(let k=0;k<n;k++){try{if(f())return true;}catch(e){} await new Promise(r=>setTimeout(r,250));} return false;};"
    "const sleep=ms=>new Promise(r=>setTimeout(r,ms));"
    "const ta=()=>document.querySelector('textarea[aria-label]');"
    # 输入框整块：在可见区里（上沿 ≥ 0、下沿 ≤ 可见区高）、中心点命中输入框本身
    "const measure=()=>{const t=ta(); const box=t?.closest('.cc-composer')||t; if(!box) return {error:'no composer'};"
    " const r=box.getBoundingClientRect(); const h=window.visualViewport?visualViewport.height:innerHeight;"
    " const tr=t.getBoundingClientRect(); const hit=document.elementFromPoint(tr.left+Math.min(tr.width/2,40),tr.top+tr.height/2);"
    " return {top:Math.round(r.top), bottom:Math.round(r.bottom), visible:Math.round(h), focused:document.activeElement===t,"
    " hit:!!hit&&(hit===t||box.contains(hit)), bar:!!document.querySelector('.cc-mtopbar')?.getClientRects().length, menu:!!document.querySelector('[data-slot=\"cc-business-menu\"]')?.getClientRects().length, empty:!document.querySelector('[data-role=\"user\"]'),"
    " clear:r.height>0&&r.top>=-1&&r.bottom<=h+1&&!!hit&&(hit===t||box.contains(hit))};};"
    "const focusIn=async()=>{const t=ta(); t.focus(); t.click(); await sleep(900); return measure();};"
    "const say=async s=>{const t=ta(); Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(t,s);"
    " t.dispatchEvent(new Event('input',{bubbles:true})); await sleep(300); document.querySelector('button[aria-label=\"发送\"]').click();};"
)


def prepare(lab, manifest):
    lab.python(manifest["site"], 'frappe.db.set_value("User", "admin@erp.regression", "language", "zh")\nfrappe.db.commit()\nprint("{}")')
    return {"tag": "kb" + uuid.uuid4().hex[:6], "cases": []}


def steps(params, camera_code=None):
    text = json.dumps(params["tag"] + " 键盘")
    return [
        {"name": "新对话首页", "js": LIB + "await until(()=>ta()); await sleep(800); return measure();"},
        {"name": "首页键盘弹出", "height": VISIBLE, "shot": True, "file": "1-welcome-keyboard", "js": LIB + "return await focusIn();"},
        {"name": "首页矮键盘", "height": LOW, "shot": True, "file": "1b-welcome-low", "js": LIB + "return await focusIn();"},
        {"name": "首页键盘收起", "height": 0, "js": LIB + "ta().blur(); await sleep(800); return measure();"},
        # 手机横屏：宽 ≥ 768 走电脑布局（问候与输入框一起居中）；键盘弹出后可见区只剩一百多像素
        {"name": "横屏首页", "width": WIDE, "height": WIDE_H, "js": LIB + "await sleep(800); return measure();"},
        {"name": "横屏首页键盘弹出", "height": WIDE_KB, "shot": True, "file": "3-wide-welcome-keyboard", "js": LIB + "return await focusIn();"},
        {"name": "横屏首页键盘收起", "height": WIDE_H, "js": LIB + "ta().blur(); await sleep(800); return measure();"},
        {"name": "窄横屏首页", "width": NARROW, "height": NARROW_H, "js": LIB + "await sleep(800); return measure();"},
        {"name": "窄横屏首页键盘弹出", "height": NARROW_KB, "shot": True, "file": "7-narrow-welcome-keyboard", "js": LIB + "return await focusIn();"},
        {"name": "窄横屏首页键盘收起", "height": NARROW_H, "js": LIB + "ta().blur(); await sleep(800); return measure();"},
        {"name": "竖屏回来", "width": 390, "height": 0, "js": LIB + "await sleep(800); return measure();"},
        {"name": "发一句", "js": LIB + f"await say({text}); await until(()=>!!document.querySelector('[data-role=\"user\"]'),80);"
         "await until(()=>!document.querySelector('button[aria-label=\"停止\"]'),120); await sleep(800); return measure();"},
        {"name": "对话键盘弹出", "height": VISIBLE, "shot": True, "file": "2-thread-keyboard", "js": LIB + "return await focusIn();"},
        {"name": "对话矮键盘", "height": LOW, "shot": True, "file": "2b-thread-low", "js": LIB + "return await focusIn();"},
        {"name": "对话键盘收起", "height": 0, "js": LIB + "ta().blur(); await sleep(800); return measure();"},
        # 先转横屏、等布局换完再弹键盘：手机与电脑布局各有自己的输入框，换布局那一刻聚焦，聚焦的是要被换掉的那个（12-29 偶发红）
        {"name": "横屏对话", "width": WIDE, "height": WIDE_H, "js": LIB + "await sleep(800); return measure();"},
        {"name": "横屏对话键盘弹出", "height": WIDE_KB, "shot": True, "file": "4-wide-thread-keyboard", "js": LIB + "return await focusIn();"},
        {"name": "横屏对话键盘收起", "height": WIDE_H, "js": LIB + "ta().blur(); await sleep(800); return measure();"},
        {"name": "窄横屏对话", "width": NARROW, "height": NARROW_H, "js": LIB + "await sleep(800); return measure();"},
        {"name": "窄横屏对话键盘弹出", "height": NARROW_KB, "shot": True, "file": "8-narrow-thread-keyboard", "js": LIB + "return await focusIn();"},
        {"name": "窄横屏对话键盘收起", "height": NARROW_H, "js": LIB + "ta().blur(); await sleep(800); return measure();"},
        {"name": "竖屏对话", "width": 390, "height": 0, "js": LIB + "await sleep(800); return measure();"},
        {"name": "竖屏对话键盘再弹出", "height": VISIBLE, "js": LIB + "return await focusIn();"},
        # 键盘开着转屏：横屏换成电脑布局、输入框重建，不再聚焦，只看露没露出来
        {"name": "键盘开着转横屏", "width": WIDE, "height": WIDE_KB, "shot": True, "file": "5-turned-with-keyboard", "js": LIB + "await sleep(900); return measure();"},
        {"name": "开收款引导卡", "height": WIDE_H, "js": JS + "await sleep(800); await until(()=>menuRow(),120); const picked=await pickBusiness('collection'); "
         f"const card=()=>{GUIDE}; await until(()=>card()?.dataset.status==='asking',120); await sleep(800); return {{picked, status: card()?.dataset.status||''}};"},
        {"name": "引导卡横屏键盘弹出", "height": WIDE_KB, "shot": True, "file": "6-guide-keyboard", "js": LIB +
         "document.querySelector('[data-slot=\"aui_thread-viewport\"]')?.scrollTo({top:0,behavior:'instant'}); return await focusIn();"},
        {"name": "窄横屏引导卡", "width": NARROW, "height": NARROW_H, "js": LIB + "ta().blur(); await sleep(800); return measure();"},
        {"name": "窄横屏引导卡键盘弹出", "height": NARROW_KB, "shot": True, "file": "9-narrow-guide-keyboard", "js": LIB +
         "document.querySelector('[data-slot=\"aui_thread-viewport\"]')?.scrollTo({top:0,behavior:'instant'}); return await focusIn();"},
        {"name": "窄横屏引导卡键盘收起", "height": NARROW_H, "js": LIB + "ta().blur(); await sleep(800); return measure();"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    welcome, thread = by.get("首页键盘弹出") or {}, by.get("对话键盘弹出") or {}
    low_w, low_t = by.get("首页矮键盘") or {}, by.get("对话矮键盘") or {}
    return [
        {"case": f"可见区最矮一档（{LOW}）：首页与对话里输入框都整块露在键盘上方、点得到（放不下时输入框优先）",
         "seen": {"welcome": low_w, "thread": low_t}, "ok": all(v.get("clear") and v.get("focused") for v in (low_w, low_t))},
        {"case": f"新对话首页：键盘弹出（可见区 {VISIBLE}）后输入框整块露在键盘上方、点得到、聚焦着",
         "seen": welcome, "ok": bool(welcome.get("empty")) and bool(welcome.get("clear")) and bool(welcome.get("focused"))},
        {"case": f"已有对话：键盘弹出（可见区 {VISIBLE}）后输入框整块露在键盘上方、点得到、聚焦着",
         "seen": thread, "ok": thread.get("empty") is False and bool(thread.get("clear")) and bool(thread.get("focused"))},
        {"case": "可见区 330 时快捷项照常在；最矮一档收起快捷项（输入框优先）；键盘收起后快捷项回来",
         "seen": {k: (by.get(k) or {}).get("menu") for k in ("新对话首页", "首页键盘弹出", "首页矮键盘", "首页键盘收起")},
         "ok": all((by.get(k) or {}).get("menu") for k in ("新对话首页", "首页键盘弹出", "首页键盘收起")) and (by.get("首页矮键盘") or {}).get("menu") is False},
        {"case": f"手机横屏（{WIDE} 宽走电脑布局）：键盘弹出（可见区 {WIDE_KB}）后首页与对话里输入框整块露在键盘上方、点得到、聚焦着；收起后仍在屏内",
         "seen": {k: by.get(k) for k in ("横屏首页键盘弹出", "横屏首页键盘收起", "横屏对话键盘弹出", "横屏对话键盘收起")},
         "ok": all((by.get(k) or {}).get("clear") and (by.get(k) or {}).get("focused") for k in ("横屏首页键盘弹出", "横屏对话键盘弹出"))
         and all((by.get(k) or {}).get("clear") for k in ("横屏首页键盘收起", "横屏对话键盘收起"))
         and bool((by.get("横屏首页键盘收起") or {}).get("menu"))},
        {"case": f"手机横屏（可见区 {WIDE_KB}）：键盘开着从竖屏转过来，输入框整块露出、点得到，快捷项收起",
         "seen": by.get("键盘开着转横屏"), "ok": bool((by.get("键盘开着转横屏") or {}).get("clear")) and (by.get("键盘开着转横屏") or {}).get("menu") is False},
        {"case": f"手机横屏（可见区 {WIDE_KB}）：引导卡在场、对话停在上面时弹键盘，输入框整块露出、点得到、聚焦着",
         "seen": {k: by.get(k) for k in ("开收款引导卡", "引导卡横屏键盘弹出")},
         "ok": (by.get("开收款引导卡") or {}).get("status") == "asking"
         and all((by.get("引导卡横屏键盘弹出") or {}).get(k) for k in ("clear", "focused"))},
        {"case": f"手机窄横屏（{NARROW} 宽仍走手机布局，D-109）：键盘弹出（可见区 {NARROW_KB}）后新对话首页、已有对话、引导卡在场三种，"
                 "输入框都整块露在键盘上方、点得到、聚焦着；键盘收起后顶栏回来、输入框仍在屏内",
         "seen": {k: by.get(k) for k in ("窄横屏首页键盘弹出", "窄横屏对话键盘弹出", "窄横屏引导卡键盘弹出",
                                          "窄横屏首页键盘收起", "窄横屏对话键盘收起", "窄横屏引导卡键盘收起")},
         "ok": all((by.get(k) or {}).get("clear") and (by.get(k) or {}).get("focused")
                   for k in ("窄横屏首页键盘弹出", "窄横屏对话键盘弹出", "窄横屏引导卡键盘弹出"))
         and all((by.get(k) or {}).get("clear") and (by.get(k) or {}).get("bar")
                 for k in ("窄横屏首页键盘收起", "窄横屏对话键盘收起", "窄横屏引导卡键盘收起"))},
        {"case": "键盘收起后输入框仍在屏内",
         "seen": {k: by.get(k) for k in ("首页键盘收起", "对话键盘收起")},
         "ok": all((by.get(k) or {}).get("clear") for k in ("首页键盘收起", "对话键盘收起"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []


def cleanup(lab, manifest, params):
    # 删掉这一格发的那段对话（标题含 tag）
    lab.python(manifest["site"], f"""
for name in frappe.get_all("Pearnly Assistant Session", filters={{"user": "admin@erp.regression", "title": ["like", "%{params['tag']}%"]}}, pluck="name", limit_page_length=5):
    frappe.delete_doc("Pearnly Assistant Session", name, ignore_permissions=True, force=True)
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")
