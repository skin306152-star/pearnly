"""流程用例：Cowork 版 CC「预扣税申报表」引导，本对话公司的主档和账本都没有税号：点开就写原因，不出月份题（12-24）。

造数据同 `cowork_cc_guide_form_lib`，只是账套目录与主档都不带税号。页面上（不经模型）：业务菜单点预扣税 → 直接是没办成的结果卡、写原因，
没有可答的题；业务菜单还在，能重开。库里：没有出草稿。原来：月份题下面写这句原因，选了月份交上去又被拒。
账本里有税号、主档没补上的：照常往下走，见 `cowork_cc_guide_wht`。
"""
from __future__ import annotations

from unittest import mock

import cowork_cc_guide_form_lib as lib
from cc_lib import JS

TITLE = "Cowork 版 CC 预扣税引导：公司和账本都没有税号时点开就写原因，不出月份题、不出草稿"


def prepare(lab, manifest):
    bare = lib.seed().replace(f'"tax_id": {lib.ledger.MY_TAX!r}', '"tax_id": ""')
    with mock.patch.object(lib, "seed", lambda: bare):
        return lib.prepare(lab, manifest, "", "wht")


def steps(params, camera_code=None):
    return [lib.open_conversation(params),
            {"name": "点菜单", "shot": True, "file": "1-stopped", "js": JS + lib.HELP +
             "await until(()=>menuRow(),160); const {label, via}=await pickBusiness('wht'); "
             "await until(()=>result()||card()?.querySelector('[data-slot=\"cc-guide-question\"]'),160); await sleep(1200); "
             "return {label, clicked: !!via, business: card()?.dataset.business||'', "
             "questions: [...document.querySelectorAll('[data-slot=\"cc-guide-question\"]')].map(x=>x.dataset.key), menu: !!menuRow(), "
             "card: card()?.innerText||'', ...readResult()};"}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "点菜单"), {})
    return [
        {"case": "点预扣税：直接是没办成的结果卡，写着税号的原因，没有可答的题", "seen": seen,
         "ok": bool(seen.get("clicked")) and seen.get("status") == "failed" and seen.get("result") == "failed" and "请先在账本的公司资料中填写" in seen.get("text", "")
         and seen.get("questions") == []},
        {"case": "没有开着的引导：业务菜单还在，补好以后能重开", "seen": seen.get("menu"), "ok": bool(seen.get("menu"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
runs = frappe.get_all("Pearnly Assistant Guide Run", filters={{"session_id": {params['session']!r}, "business": "wht"}}, fields=["status"], limit_page_length=3)
print(json.dumps({{"runs": runs, "tax": frappe.db.get_value("Cowork Company", {params['company']!r}, "tax_id") or "",
                  "drafts": frappe.db.count("Cowork Tax Draft", {{"kind": "withholding", "company_tax_id": ""}})}}, default=str))
""")
    return [{"case": "引导运行结束（failed），主档确实没有税号，没有草稿", "seen": out,
             "ok": [r.get("status") for r in out.get("runs") or []] == ["failed"] and not out.get("tax") and out.get("drafts") == 0}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params)
