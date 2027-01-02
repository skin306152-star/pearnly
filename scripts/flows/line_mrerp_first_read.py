"""流程用例：LINE 上第一张写进某本 MR.ERP 账套的票，那本的导入菜单与主档还没读到过（D-301，01-02）：先读、读完再问，出卡前问完；原来出卡前
一题不问，保存以后才一项一项停。ERP 与 Cowork 共用这一个模块（登记表里各一行）。

造数据沿用 `line_mrerp_setting`，再把读到过的清空，只留收款那一页菜单与「允许负库存」（同测试租户真实那本：收过款、没录过单据）。
1. 照识别完的调法进来：回「正在读取 MR.ERP」+【继续】，不出卡；读取只排了一次（在脚本里截下，不连 MR.ERP）；
2. 模拟读取任务做完（存回、按主题叫醒要接着跑的那一步），点【继续】：问应付科目；
3. 另一张同样的情形、读取失败：不再等，点【继续】照出卡或照问别的，不会一直说在读。
LINE 的回复在脚本里截下，不发 LINE、不调模型。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_mrerp_lib as mr  # noqa: E402
import erp_cc_guide_mrerp_lib as base  # noqa: E402
import line_mrerp_setting as setting  # noqa: E402

TITLE = "LINE 上第一张写进某本 MR.ERP 账套的票：先读导入菜单与主档，读完再问，出卡前问完（01-02 D-301）"

prepare, steps, judge, cleanup = setting.prepare, setting.steps, setting.judge, setting.cleanup

QUEUE = """
RECEIPTS = {"impfarev": [{"idmenu": "9", "label": "รับชำระหนี้", "linked": True}]}
queued = []
def catch():
    import pearnly_core.transaction.queue as queue
    real = queue.enqueue_once
    return mock.patch.object(queue, "enqueue_once", side_effect=lambda method, **kw: queued.append(method) if method.endswith(
        ("mrerp.choices.run_read", "mrerp_menu_reader.run")) else real(method, **kw))
"""


def verify(lab, manifest, params, camera_code=None):
    uid, connection = params["uid"], params["connection"]
    if params.get("cowork"):
        run = f"""
from pearnly_cowork.connections import service as connections
from pearnly_cowork.line import ask
frappe.set_user({mr.USER!r})
CONN, KEY = {connection!r}, {mr.SET!r}
def unread():
    frappe.db.set_value("Cowork ERP Connection", CONN, {{"mrerp_menu_options": None, "mrerp_master_options": None}}, update_modified=False)
    connections.observe_mrerp_menus(CONN, KEY, RECEIPTS)
    connections.observe_mrerp_masters(CONN, KEY, {{"stock_negative": "1"}})
    frappe.db.commit()
def read(error=None):
    connections.observe_mrerp_menus(CONN, KEY, None if error else MR_PAGES, error=error)
    connections.observe_mrerp_masters(CONN, KEY, None if error else MR_FIELDS, error=error)
    frappe.db.commit()
def arrive():
    return ask.arrive({uid!r}, [{params['ticket']!r}], {{"push": 1, "direction": "purchase", "target": "MR.ERP", "mode": ""}})
done = lambda: ask.read_done({uid!r}, {params['ticket']!r})
go = lambda data: ask.step({uid!r}, data, "t1")
"""
    else:
        run = f"""
from pearnly_core import line_session
from pearnly_erp_portal.integrations import line_flow, line_out, line_questions
from pearnly_erp_portal.mrerp import choices as mr_choices
frappe.set_user({base.USER!r})
setattr(frappe.local, line_out.USER, {uid!r})
CONN, KEY = {connection!r}, {base.SET!r}
def unread():
    frappe.db.set_value(mr_choices.connections.CONNECTION, CONN, {{"menu_options": None, "master_options": None}}, update_modified=False)
    mr_choices.observe(CONN, KEY, RECEIPTS, {{"stock_negative": "1"}})
    frappe.db.commit()
def read(error=None):
    mr_choices.observe(CONN, KEY, None if error else MR_PAGES, None if error else MR_FIELDS, error=error)
    frappe.db.commit()
def arrive():
    line_session.set_session({uid!r}, line_flow.STATE, {{"direction": "purchase", "entry": "upload", "company": {params['company']!r}, "party": "@doc",
                             "is_paid": 0, "payment_method": ""}}, ttl_minutes=30)
    frappe.db.commit()
    return line_questions.begin({uid!r}, [{params['intake']!r}])
done = lambda: line_questions.read_done({uid!r}, {params['intake']!r})
go = lambda data: line_questions.answer({uid!r}, {base.USER!r}, data, "t1")
"""
    got = lab.python(manifest["site"], setting.CHART + setting.SEEN + QUEUE + run + f"""
from pearnly_core import line_session
from pearnly_core.line_ui import receipt
watched = []
real_watch = receipt.watch
def watch(key, to, **kw):
    watched.append(list(kw.get("topics") or ()))
    return real_watch(key, to, **kw)
def tried(error=None):
    unread()
    queued.clear(); sent.clear(); watched.clear()
    first = shown(arrive()); frappe.db.commit()
    count = len(queued)
    read(error); done(); frappe.db.commit()
    buttons = first[-1]["data"] if first else []
    if buttons:
        go(buttons[0]); frappe.db.commit()
    return {{"first": first, "queued": count, "topics": [topic for row in watched for topic in row], "then": shown(sent[-1] if sent else [])}}
one, two, three = line()
with one, two, three, catch(), mock.patch.object(receipt, "watch", side_effect=watch):
    ok = tried()
    line_session.clear_session({uid!r}); frappe.db.commit()
    failed = tried("ERR_LOGIN")
print(json.dumps({{"ok": ok, "failed": failed}}, ensure_ascii=False, default=str))
""")
    ok, failed = got["ok"], got["failed"]
    first, then, after = ok["first"], ok["then"], failed["then"]
    return [
        {"case": "还没读到过：先回「正在读取 MR.ERP」+【继续】，不出卡；读取排上了", "seen": first,
         "ok": len(first) == 1 and "正在读取 MR.ERP" in first[0]["text"] and bool(first[0]["data"]) and not first[0]["card"] and ok["queued"] >= 1},
        {"case": "挂在这份账套读完的主题上", "seen": ok["topics"], "ok": any("mrerp-masters" in topic for topic in ok["topics"])},
        {"case": "读完点【继续】：问应付科目", "seen": then, "ok": bool(then) and "应付科目" in then[-1]["text"] and bool(then[-1]["data"])},
        {"case": "读失败的不再等：点【继续】往下走，不再说在读", "seen": after,
         "ok": bool(after) and not any("正在读取" in row["text"] for row in after) and bool(after[-1]["card"] or after[-1]["data"])},
    ]
