"""CC 右侧栏「记住的选择」不出内部名的页面脚本与判据（D-76，12-24），ERP（`cc_remembered_names`）与 Cowork
（`cowork_cc_remembered_names`）同一份：打开挂了公司的对话，中文、泰文、日文各读一遍这张卡，标题与内容都是人看得懂的字，
没有内部键（带竖线的归类键、`__new__`、英文代号）；该有的几句在。"""
from __future__ import annotations

import json
import re

from cc_lib import JS

LANGS = ("zh", "th", "ja")
# 内部写法：归类键的竖线与 name:、__标记__、全小写带下划线或单独出现的英文代号
RAW = re.compile(r"\||name:|__|\b[a-z]+_[a-z_]+\b|\b(?:company|split|whole|purchase|sales|revenue|accrual|claim|yes|no)\b")
CARD = "q('[data-slot=\"cc-company-choices\"]')"


def steps(params, camera_code=None):
    out = []
    for lang in LANGS:
        out += [
            {"name": f"换语言 {lang}", "wait_ms": 6000, "js": JS +
             "const r=await fetch('/api/method/pearnly_core.account.preferences.set_language',{method:'POST',headers:{'Content-Type':'application/json',"
             f"'X-Frappe-CSRF-Token':window.csrf_token||''}},body:JSON.stringify({{language:{json.dumps(lang)}}})}}); "
             f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return r.status;"},
            {"name": f"清单 {lang}", "shot": True, "file": lang, "js": JS +
             f"await until(()=>{CARD}?.querySelector('[data-slot=\"cc-choice\"]'),240); await sleep(800); const c={CARD}; if(!c) return {{error:'no card'}}; c.scrollIntoView(); "
             "return {titles: [...c.querySelectorAll('.cc-subheading')].map(e=>e.innerText.trim()), "
             "rows: [...c.querySelectorAll('[data-slot=\"cc-choice-row\"]')].map(e=>e.innerText.trim().split(/\\n+/).map(x=>x.trim()).filter(Boolean))};"},
        ]
    return out


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    out = []
    for lang in LANGS:
        seen = by.get(f"清单 {lang}") or {}
        titles, rows = seen.get("titles") or [], seen.get("rows") or []
        raw = [text for text in [*titles, *(cell for row in rows for cell in row)] if RAW.search(text)]
        out.append({"case": f"{lang}：标题与内容没有内部名", "seen": raw or titles, "ok": bool(titles) and len(rows) >= params["count"] and not raw})
        missing = [text for text in params["expect"][lang] if text not in [*titles, *(cell for row in rows for cell in row)]]
        out.append({"case": f"{lang}：写的是出题时的说法", "seen": missing or params["expect"][lang], "ok": not missing})
    return out
