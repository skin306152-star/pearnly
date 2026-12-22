"""流程用例：首页扣费记录（第一列是日期时间，12-01 用户截图：日期压到第二列）冻结列横滑后盖满整行、日期在格内折行
（共用模块 `desk_list_frozen.py`）。

准备：在实验室计费控制面给本站点的测试租户记三笔扣费（说明分别是长泰文、中等、一个字），新的排在最前：
日期一般折两行，说明三行 / 两行 / 一行，三种行都有。扣费只记在实验室控制面站点（`lab_billing.py` 建的），不碰产品站点数据。
时间钉成宽数字（没有 1），下面再垫九笔：日期格分到的是剩余宽度，右边的计数是两位数（12 / 12）时最窄。以前放不放得下看当时几点几分、
页上有几行，同一份代码时过时不过（12-22 本机五遍 3 过 2 红）；收尾改回当时的时间。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desk_list_frozen as base  # noqa: E402

TITLE = "首页扣费记录：" + base.TITLE
WIDE = "2044-04-04 04:44:"  # 本字体里最宽的几种数字，再接两位秒定先后；最新，排在第一页最前
FILL = 9  # 垫的笔数：加上三笔，计数到两位数
CONTROL = "control.regression.localhost"  # 同 `scripts/regression/lab_init.CONTROL`


def prepare(lab, manifest):
    tenant = lab.python(manifest["site"], 'print(json.dumps({"tenant": frappe.conf.get("pearnly_tenant") or ""}))')["tenant"]
    tag = uuid.uuid4().hex[:6]
    notes = [base.LONG + " " + base.LONG, "ใบกำกับภาษีซื้อ ทดสอบ", "ok"]
    lab.python(CONTROL, f"""
from pearnly_control import billing
for i, note in enumerate(["ok"] * {FILL} + {notes!r}):
    billing.charge({tenant!r}, product="erp", kind="pdf", units=1, reference="flow-frozen-{tag}-" + str(i), description=note)
    frappe.db.set_value("Pearnly Credit Transaction", {{"reference": "flow-frozen-{tag}-" + str(i)}}, "creation", {WIDE!r} + "%02d" % i, update_modified=False)
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")
    # 一样高的行看字体（说明与日期各折几行随字体变，GitHub 机器与本机不同）：这一页只要求两种高矮不一的行
    # 首页扣费一页 20 行，页面滚得动：冻结表头在这一页验（`header`）
    return {"route": "pearnly-home", "tag": tag, "no_even": True, "header": True}


# 每一行的日期都完整放在格子里（出省略号的字，文字范围仍按全长量，会伸出格子）；没冻结、窗口窄时也一样
WHOLE = ("const whole=()=>{const out=rows().map(r=>{const c=r.querySelector('.list-row-col[data-fieldname=\"creation\"]'); const t=c&&text_box(c); const e=c?.getBoundingClientRect();"
         " return {text:(c?.innerText||'').trim(), over:t?Math.round((t.right-e.right)*10)/10:null};}); const h=[...head().querySelectorAll('.list-row-col[data-fieldname]')], r0=[...rows()[0].querySelectorAll('.list-row-col[data-fieldname]')];"
         " const off=h.map((e,i)=>Math.abs(e.getBoundingClientRect().left-r0[i].getBoundingClientRect().left)); const b=box();"
         " return {n:out.length, cut:out.filter(x=>x.over===null||x.over>0.5).slice(0,3), first:out[0], off:Math.max(...off), narrow:Math.min(...h.map(e=>Math.round(e.getBoundingClientRect().width))),"
         " frozen:h.filter(e=>e.classList.contains('pearnly-frozen')).length, room:[b.scrollWidth,b.clientWidth], width:innerWidth};};")


def steps(params, camera_code=None):
    out = base.steps(params, camera_code)
    at = lambda name: next(i for i, step in enumerate(out) if step["name"] == name)
    out.insert(at("最左") + 1, {"name": "日期完整", "js": base.LIB + WHOLE + "return whole();"})
    out.insert(at("改冻结列") + 1, {"name": "冻结后日期完整", "js": base.LIB + WHOLE + "return whole();"})
    return out


def judge(params, results, camera_code=None):
    own = {r["step"]: r.get("value") or {} for r in results if r.get("step") in ("日期完整", "冻结后日期完整")}
    cases = base.judge(params, [r for r in results if r.get("step") not in own], camera_code)
    for name, seen in own.items():
        cases.append({"case": name + "：每一行的日期都放得下、不截断，列头与内容对齐", "seen": seen,
                      "ok": bool(seen.get("n")) and seen.get("cut") == [] and (seen.get("first") or {}).get("text", "").startswith("2044") and (seen.get("off") or 0) <= 1})
    return cases


def cleanup(lab, manifest, params):
    lab.python(CONTROL, f"""
frappe.db.sql("update `tabPearnly Credit Transaction` set creation=modified where reference like %s", ("flow-frozen-{params['tag']}-%",))
frappe.db.commit()
print("{{}}")
""")
    return base.cleanup(lab, manifest, params)


verify = base.verify
