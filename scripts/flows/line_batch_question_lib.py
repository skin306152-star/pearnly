"""站点里跑的那一段（`line_batch_question.py` 用）：借 `line_lane_lib.Lab` 模拟 LINE 平台，真的 webhook、真的按人排队、真的会话与出题判定；
只有 LINE 出站、取图、识别是替身。每张图对应一张要问的票（各是一家没见过的对方，前一张的答案不会替后一张答掉）。

格：
- ``two`` / ``four``：同时发 2 张 / 4 张；
- ``later``：第一道题出来以后再发一张（按钮被那张图顶掉了）；
- ``slow``：第一张识别超过回复令牌的时限（兜底「录入中」已回、题进了待取箱、本人没看见），再发的一张先回来；
- ``slow_batch``：同时发 3 张，全都超过时限：都进待取箱，点【查看结果】开始答；
- ``answered``：第一道题在问着，第二张超过时限，它的「排队中」进了待取箱；本人没点【查看结果】、直接点那道题的按钮答完（D-133）。
每格之后从头答到尾：点当前那道题的第一个选项，直到每张都出卡。
"""
import time
from contextlib import ExitStack
from unittest.mock import patch

import frappe


SIZES = {"two": 2, "four": 4, "later": 2, "slow": 2, "slow_batch": 3, "answered": 2}


def build(lane, product, tickets):
    """``tickets(account, count)``：在站点里备这么多张要问的票（Cowork 是识别好的记录名；ERP 不用备）。"""

    class BatchLab(lane.Lab):
        def __init__(self, *args):
            super().__init__(*args)
            self.waiting, self.delays, self.serial = {}, [], 0

        def patches(self, stack):
            super().patches(stack)
            if self.product == "cowork":
                from pearnly_cowork.line import cards

                stack.enter_context(patch.object(cards, "previews", lambda records, *a, **k: [
                    {"type": "flex", "altText": str(record), "contents": {}} for record in records]))

        def pause(self):
            with self.rec.lock:
                delay = self.delays.pop(0) if self.delays else 1
            time.sleep(delay)

        def cowork_submit(self, source, key, **kwargs):
            from pearnly_cowork.line import intake as cw_intake

            with self.rec.lock:
                record = self.waiting[frappe.session.user].pop(0)

            def done():
                with self.ocr_slots:
                    self.pause()
                    cw_intake.announce(source, "saved", [record])

            self.background(done, frappe.session.user)
            return {"state": "queued"}

        def recognise(self, files, billing_reference="", **kwargs):
            self.pause()
            with self.rec.lock:
                self.serial += 1
                number = self.serial
            tag = billing_reference.rsplit(":", 1)[-1][-8:]
            return {"doc_no": "BQ-" + tag, "doc_date": frappe.utils.today(), "doc_kind": "purchase_invoice", "has_vat": 1,
                    "supplier_name": f"batch question supplier {tag}", "lines": [
                        {"item_type": "product", "description": f"batch question item {tag} {number}", "qty": 1, "unit": "ชิ้น",
                         "unit_price": 10, "vat_rate": 7}]}

        def ready(self, line_user, count):
            """这个人的上传前选择已经做完（会话），票已备好。"""
            self.prepare(line_user)
            if self.product != "cowork":
                return
            lane.connect(self.site)
            try:
                from pearnly_core import line_session
                from pearnly_cowork.line import flow

                made = tickets(self.accounts[line_user], count)
                self.waiting[self.accounts[line_user]] = list(made["records"])
                payload = {"target": "express", "direction": "purchase", "connection": made["connection"],
                           "account_set_key": made["account"], "department": "", **{key: "goods" for key in flow.MODE.values()}}
                if not flow.ready(payload):
                    raise RuntimeError("Cowork choices not ready: " + str(flow._pending(payload)))
                line_session.set_session(line_user, flow.STATE, payload, ttl_minutes=30)
                frappe.db.commit()
            finally:
                frappe.destroy()

        def outs(self, line_user):
            tokens = self.tokens_of(line_user)
            with self.rec.lock:
                return [out for out in self.rec.out if out["kind"] == "reply" and out["token"] in tokens
                        or out["kind"] == "push" and out["to"] == line_user]

        def shown(self, line_user, since=0):
            """本人看到的消息，按先后：``{text, asks, data, card}``。"""
            rows = []
            for out in self.outs(line_user)[since:]:
                for message in out["messages"]:
                    items = (message.get("quickReply") or {}).get("items") or []
                    data = [(row.get("action") or {}).get("data") or "" for row in items]
                    rows.append({"text": message.get("text") or "", "card": message.get("type") == "flex",
                                 "data": [value for value in data if value]})
            return rows

        def play(self, line_user, count):
            """从头答到尾：点最后一条消息上的第一个按钮，直到每张都出卡。回每次点完看到的。"""
            seen = []
            for _step in range(count * 6):
                rows = self.shown(line_user)
                if sum(row["card"] for row in rows) >= count or not rows[-1]["data"]:
                    break
                before = len(self.outs(line_user))
                self.deliver([lane.tap_event(self, line_user, rows[-1]["data"][0])])
                self.settle()
                seen.append(self.shown(line_user, before))
            return seen

    return BatchLab


def run(lane, product, site, user, company, tickets):
    from pearnly_core.line_ui import receipt

    lab = build(lane, product, tickets)(product, site, user, company)
    people = {cell: "Ulanelab" + lane.secrets.token_hex(12) for cell in SIZES}
    sizes = SIZES
    results = {}
    with ExitStack() as stack:
        lab.patches(stack)
        try:
            for cell, line_user in people.items():
                lab.ready(line_user, sizes[cell])
            for cell, line_user in people.items():
                count, tap = sizes[cell], None
                if cell in ("two", "four"):
                    lab.burst([line_user], count)
                elif cell == "later":
                    lab.burst([line_user], 1)
                    lab.settle()
                    lab.burst([line_user], 1)
                elif cell == "answered":
                    lab.burst([line_user], 1)
                    lab.settle()
                    tap = lab.shown(line_user)[-1]["data"][0]
                    with patch.object(receipt, "WAIT_SECONDS", 2):
                        lab.delays = [6]
                        lab.burst([line_user], 1)
                        lab.settle()
                elif cell == "slow_batch":
                    with patch.object(receipt, "WAIT_SECONDS", 2):
                        lab.delays = [6] * count
                        lab.burst([line_user], count)
                        lab.settle()
                else:
                    # 第一张识别 6 秒、等 2 秒就回兜底；第二张在兜底之后才发、1 秒就好——它的回复令牌还有效
                    with patch.object(receipt, "WAIT_SECONDS", 2):
                        lab.delays = [6]
                        lab.burst([line_user], 1)
                        lab.settle()
                    lab.burst([line_user], 1)
                lab.settle()
                first = lab.shown(line_user)
                answers = []
                if tap:
                    before = len(lab.outs(line_user))
                    lab.deliver([lane.tap_event(lab, line_user, tap)])
                    lab.settle()
                    answers.append(lab.shown(line_user, before))
                results[cell] = {"first": first, "answers": answers + lab.play(line_user, count),
                                 "cards": sum(row["card"] for row in lab.shown(line_user)),
                                 "pushes": sum(out["kind"] == "push" for out in lab.outs(line_user))}
            results["errors"] = [out.get("error") for out in lab.rec.out if out["kind"].endswith("error")][:3]
        finally:
            lab.cleanup(people.values())
    return results


__all__ = ["run"]
