"""站点里跑的那一段（`line_group_ignored.py` 用）：借 `line_lane_lib.Lab` 模拟 LINE 平台，真的 webhook、真的按人排队、真的产品处理器；
只在回归实验室的站点上用。识别、LINE 出站、DMS 写入换成记录器（零费用、不出网）。
"""
import secrets
import time
import types
from contextlib import ExitStack
from unittest.mock import patch

import frappe

TEXT = "เมนู"
# 各产品富菜单第一格 / 菜单 1 的按钮
TAP = {"erp": "a=mode:purchase", "cowork": "action=cowork_erp_start", "dms": "action=menu_customer"}
HELD = "GROUP-LAB-HELD"  # 本人待取箱里预放的一条：群里说话不能把它放出去


def lab_class(lane):
    class Lab(lane["Lab"]):
        def patches(self, stack):
            if self.product != "dms":
                return super().patches(stack)
            from pearnly_core import line
            from pearnly_dms.line import out

            fake = types.SimpleNamespace(post=self.rec.post, get=self.rec.get, request=self.rec.request,
                                         RequestException=line.requests.RequestException,
                                         exceptions=line.requests.exceptions, Session=line.requests.Session)
            for name, value in (("requests", fake), ("verify_signature", lambda body, sig: sig == lane["SIGNATURE"]),
                                ("can_send", lambda: True), ("mirroring", lambda: False), ("_headers", lambda: {}),
                                ("get_profile", lambda user_id: {}), ("user_language", lambda user_id, default=None: "th")):
                stack.enter_context(patch.object(line, name, value))
            # 后台任务（识别身份证等）只记名字，不排
            stack.enter_context(patch.object(out, "enqueue", lambda job, fn, *args, **kwargs: self.rec.billing.append(job)))

        def event(self, who, kind, body):
            source = {"user": {}, "group": {"groupId": "Clanelab"}, "room": {"roomId": "Rlanelab"}}[kind]
            event = {"mode": "active", "timestamp": int(time.time() * 1000), "webhookEventId": "lanelab-" + secrets.token_hex(8),
                     "replyToken": "rt-" + secrets.token_hex(8), "source": {"type": kind, "userId": who, **source},
                     "deliveryContext": {"isRedelivery": False}, **body}
            self.events_sent[event["webhookEventId"]] = (who, kind)
            self.reply_tokens[event["webhookEventId"]] = event["replyToken"]
            return event

        def inside(self, work):
            lane["connect"](self.site)
            try:
                found = work()
                frappe.db.commit()
                return found
            finally:
                frappe.destroy()

        def say(self, who, kind, body) -> dict:
            """发一条，等处理完：回了什么、计了几次费、会话变没变、落没落事件行。"""
            from pearnly_core import line_session

            read = lambda: self.inside(lambda: line_session.get_session(who))  # noqa: E731
            before = read()
            with self.rec.lock:
                self.rec.out.clear()
                self.rec.billing.clear()
            loading = self.rec.loading
            event = self.event(who, kind, body)
            answered = self.deliver([event])
            self.settle()
            rows = self.inside(lambda: frappe.db.count("Pearnly LINE Event", {"event_id": event["webhookEventId"]}))
            return {"answered": answered, "sent": len(self.rec.out), "charged": len(self.rec.billing),
                    "loading": self.rec.loading - loading, "session_changed": read() != before, "rows": rows,
                    "errors": [o.get("error") for o in self.rec.out if o["kind"].endswith("error")][:1],
                    "held_sent": HELD in str([o.get("messages") for o in self.rec.out])}

    return Lab


def run(lane, product, site, user, company, line_user) -> dict:
    """每种来源（群聊、多人聊天）发文字、图片、按钮：什么都没发生；再从一对一发同样三条：照常（也证明前面不是替身没接上）。"""
    lab = lab_class(lane)(product, site, user, company)
    who = line_user or "Ulanelab" + secrets.token_hex(12)
    image = lambda: {"type": "message", "message": {"type": "image", "id": str(time.time_ns())}}  # noqa: E731
    text = {"type": "message", "message": {"type": "text", "id": "lanelab", "text": TEXT}}
    tap = {"type": "postback", "postback": {"data": TAP[product]}}
    results = {}
    with ExitStack() as stack:
        lab.patches(stack)
        try:
            if product == "dms":
                # 数据集里绑好的操作员；会话停在收身份证
                from pearnly_core import line_session

                lab.inside(lambda: line_session.set_session(who, "collecting", {"mode": "booking"}))
            else:
                lab.prepare(who)
            from pearnly_core.line_ui import outbox

            lab.inside(lambda: outbox.hold(who, [{"type": "text", "text": HELD}]))
            quiet = {"answered": {"ok": True}, "sent": 0, "charged": 0, "loading": 0, "session_changed": False, "rows": 0,
                     "errors": [], "held_sent": False}
            for kind in ("group", "room"):
                for name, body in (("text", text), ("image", image()), ("button", tap)):
                    seen = lab.say(who, kind, body)
                    results[f"{kind} {name}: nothing happens"] = {**seen, "ok": seen == quiet}
            # 会话还停在能收图的那一步，所以先发图
            seen = lab.say(who, "user", image())
            results["one-to-one image: taken once"] = {**seen, "ok": seen["charged"] == 1 and seen["rows"] == 1 and not seen["errors"]}
            seen = lab.say(who, "user", tap)
            results["one-to-one button: answered"] = {**seen, "ok": seen["sent"] == 1 and seen["rows"] == 1 and not seen["errors"]}
            told = seen["held_sent"]
            seen = lab.say(who, "user", text)
            results["one-to-one text: answered"] = {**seen, "ok": seen["sent"] == 1 and seen["rows"] == 1 and not seen["errors"]}
            results["one-to-one gives back what was held"] = {"ok": told or seen["held_sent"]}
        finally:
            if product == "dms":
                def wipe():
                    frappe.db.delete("Pearnly LINE Session", {"line_user_id": who})
                    frappe.db.delete("Pearnly LINE Lane", {"line_user_id": who})
                    frappe.db.sql("delete from `tabPearnly LINE Event` where event_id like 'lanelab-%%'")

                lab.inside(wipe)
            else:
                lab.cleanup([who])
    return results
