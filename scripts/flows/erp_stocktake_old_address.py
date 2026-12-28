"""流程用例：旧的 LINE 手机盘点页地址 `/stocktake` 转到产品的盘点页（那一页 12-28 按用户决定删掉，存过旧地址的人不能看到 404）。

已登录：打开 `/stocktake`，停在盘点列表页，能看到盘点。没登录：旧地址 302 到 LINE 链接的共用入口，再到统一登录，登录后要回的是盘点页；
302 不是 301（浏览器会永久记住 301）。原来那一页的免登录接口已经不在。
"""
from __future__ import annotations

import subprocess
from urllib.parse import unquote

TITLE = "ERP 盘点：旧地址 /stocktake 转到盘点页"
PAGE = "/desk/pearnly-stock-count"


def prepare(lab, manifest):
    return {"cases": []}


def steps(params, camera_code=None):
    return [{"name": "打开旧地址", "js":
             "for(let k=0;k<80&&!(window.cur_page||document.querySelector('.page-head .primary-action'));k++) await new Promise(r=>setTimeout(r,250));"
             "for(let k=0;k<80&&![...document.querySelectorAll('.page-head .primary-action')].some(e=>e.offsetParent);k++) await new Promise(r=>setTimeout(r,250));"
             "return {path: location.pathname, route: frappe.get_route_str(), action: ($('.page-head .primary-action:visible').text()||'').trim()};", "shot": True}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "打开旧地址"), {})
    return [{"case": "the old address opens the product's stock count page", "seen": seen,
             "ok": seen.get("path") == PAGE and seen.get("route") == "pearnly-stock-count" and bool(seen.get("action"))}]


def answer(site, port, path):
    """不带登录打开一个地址，不跟跳转：(状态码, 跳去哪)。"""
    out = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code} %{redirect_url}", "-H", f"Host: {site}", f"http://127.0.0.1:{port}{path}"],
                         capture_output=True, text=True, timeout=60).stdout
    code, _, target = out.partition(" ")
    return int(code or 0), "/" + target.split("/", 3)[3] if target.count("/") >= 3 else target


def verify(lab, manifest, params, camera_code=None):
    import os

    port = os.environ.get("REGRESSION_LAB_PORT", "18771")
    code, first = answer(manifest["site"], port, "/stocktake")
    then_code, then = answer(manifest["site"], port, first) if first else (0, "")
    last_code, last = answer(manifest["site"], port, then) if then else (0, "")
    gone, _ = answer(manifest["site"], port, "/api/method/pearnly_erp_portal.inventory.line_mobile.api_line_stocktake_config")
    return [{"case": "signed out: a temporary redirect to the shared LINE entry", "saved": [code, first],
             "ok": code == 302 and "line_login.enter" in first and unquote(first).endswith("to=" + PAGE)},
            {"case": "signed out: then to the sign-in, coming back to the stock count page", "saved": [then_code, then, last_code, last],
             "ok": then_code == 302 and then == PAGE and last_code == 302 and "begin_login" in last and PAGE in unquote(last)},
            {"case": "the old page's open endpoints are gone", "saved": gone, "ok": gone >= 400}]
