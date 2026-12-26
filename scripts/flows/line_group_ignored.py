"""流程用例：官方号被拉进群聊 / 多人聊天后，绑定的人在里面打字、发图、点按钮，系统什么都不做（用户 12-26「群聊一律不处理」）。

ERP、Cowork、DMS 共用这一个模块（登记表里各一行）。站点里的那一段在 `line_group_ignored_lib.py`：调真实的 webhook 与产品处理器，
出站、识别、DMS 写入换记录器。每种来源断言：没回话、没计费、没三个点、会话不变、不落事件行、待取箱里的不放出去；
接着从一对一发同样三条，照常处理。页面这一步只打开首页，结果全在站点里。
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).parent
TITLE = "LINE 群聊里的消息一律不处理，一对一照常"
USERS = {"erp": "purchase@erp.regression", "cowork": "intake@cowork.regression"}


def prepare(lab, manifest):
    product = manifest.get("product") or ("cowork" if "cowork" in str(manifest.get("site") or "") else "erp")
    company = (manifest.get("company") or (manifest.get("companies") or [""])[0]) if product == "erp" else ""
    return {"product": product, "site": manifest["site"], "company": company,
            "user": USERS.get(product) or manifest["operator"], "line_user": manifest.get("line_user_id") or ""}


def steps(params, camera_code=None):
    return [{"name": "打开首页", "js": "return location.pathname;"}]


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    if params["company"]:
        # 识别后不去问 Express 的题（只看收不收、回不回）：经实验室改，这一格结束时还原
        lab.set_fields(params["site"], "ERP Company", params["company"], {"express_enabled": 0})
    lane, mine = ((HERE / name).read_text(encoding="utf-8") for name in ("line_lane_lib.py", "line_group_ignored_lib.py"))
    argv = [params[key] for key in ("product", "site", "user", "company", "line_user")]
    results = lab.python(params["site"], f"""
lane, mine = {{'__name__': 'line_lane_lib'}}, {{'__name__': 'line_group_ignored_lib'}}
exec(compile({lane!r}, 'line_lane_lib.py', 'exec'), lane)
exec(compile({mine!r}, 'line_group_ignored_lib.py', 'exec'), mine)
print(json.dumps(mine['run'](lane, *{argv!r}), ensure_ascii=False, default=str))
""")
    return [{"case": name, "seen": seen, "ok": bool(seen.get("ok"))} for name, seen in results.items()] or [
        {"case": "the group flow ran", "seen": results, "ok": False}]


def cleanup(lab, manifest, params):
    return None
