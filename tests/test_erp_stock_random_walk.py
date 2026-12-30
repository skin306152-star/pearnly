"""ERP 结存跟着现用账套：随机操作序列（12-30，D-270 / D-272 / D-273 / D-277）。

单据提交、改选账套、排写账、写成、结果不明、人答、ERP 作废、系统作废做成 / 没做成、补排、合日汇总、标已处理、读账本、没套用库存的那一轮、换现用账套、
物料换成新档（同码停用、让出编码）、仓库随换本停用、断开重接随机穿插。每一步之后，只要账本自己没有还没读回的变化，
拿同一份账本再对齐一次必须一笔都不用补：当场补的（`stock_keep`）和对齐（`masters._stock`）是同一个数。库与走法借 `test_erp_stock_by_ledger_state`。
"""
import copy
from decimal import Decimal as D
import os
import random
import unittest
from unittest import mock

import test_erp_stock_by_ledger_state as base
import erp_stock_states as T
from test_erp_express_direct import fake, frappe

A, B = T.BOOK, T.OTHER_BOOK
START = {A: "2026-01-01", B: "2026-01-01"}
KINDS = ("采购", "销售", "入库单", "出库单", "调拨", "盘点生成的调整单", "收银小票")


class Walk(base.Sim):
    def setUp(self):
        super().setUp()
        for name in ("link_party", "written_new_party", "written_line_accounts", "link_products"):
            self.patch(self.push, name, lambda *a, **k: None)
        self.patch(frappe, "log_error", lambda *a, **k: None)
        self.patch(self.push, "enabled", lambda company: True)
        from pearnly_erp_portal.express import facts
        self.facts = facts

    def begin(self, led, rng):
        self.fresh(led)
        self.rng, self.tick, self.steps, self.docs, self.own, self.since = rng, 0, [], {}, A, T.SINCE
        self.code, self.now_item, self.gone, self.left = dict(base.CODES), {code: p for p, code in base.CODES.items()}, set(), set()   # ``gone``：让出编码、编码已是另一件的
        self.ledger = {book: {(code, w): D(100) for code in base.CODES.values() for w in base.PLACES} for book in (A, B)}
        self.unread = {A: False, B: False}
        frappe.utils.now_datetime = self.now
        self.patch(self.facts, "load", lambda key: {"products": [{"code": code, "name": f"item {self.now_item[code]}", "unit": "", "kind": "stock"} for code in self.now_item], "names_before": {"products": self.names}})
        self.names = {code: [f"item {p}"] for p, code in base.CODES.items()}
        for p in base.CODES:
            self.table("ERP Product")[p].update(product_name=f"item {p}", barcode="", base_unit="", express_claimed_from=None)
        self.read()

    def now(self):
        self.tick += 1
        return f"2026-12-29 09:00:{self.tick // 1000:02d}.{self.tick % 1000:03d}"

    def apply(self, **kw):   # 流水的时刻跟着走
        with mock.patch.object(T, "T2", self.now()):
            super().apply(**kw)

    def read(self):
        """读回现用账套、对齐。"""
        own = self.own_book.OwnBook(self.own, self.led == "Express", START[self.own])
        self.read_at = self.now()
        self.own_book.note(base.CO, own, self.read_at, left=self.left)
        self.table("DefaultValue")["L"]["defvalue"] = self.own if self.led == "Express" else "-"
        landing = mock.Mock(book_key=self.own if self.led == "Express" else "", own=own, still=lambda code, name, *a: name in self.names[code])
        before = len(self.adjustments())
        with mock.patch.object(self.masters, "now_datetime", lambda: mock.Mock(strftime=lambda _f: f"run{self.now()}")):
            self.masters._stock(base.CO, {code: place for place, code in base.PLACES.items() if place not in self.left},
                                [{"code": code, "loccod": base.PLACES[w], "qty": str(q)} for (code, w), q in self.ledger[self.own].items() if w not in self.left], left=tuple(self.left), landing=landing)
        self.unread[self.own] = False
        return len(self.adjustments()) - before

    def write(self, book, doc, sign=1):
        for p, w, q in doc["lines"]:
            self.ledger[book][self.code[p], w] += sign * q
        self.unread[book] = True

    def row(self, doc):
        return self.table(doc["doctype"])[doc["name"]]

    # ── 动作：能做回 True ──
    def submit(self, kind=None):
        rng, name = self.rng, f"D{len(self.docs)}"
        kind = kind or rng.choice(KINDS)
        doctype, ref, lines, family = T.SHAPES[kind]
        lines = [(self.now_item[base.CODES[p]], "W" if w in self.left else w, q) for p, w, q in lines]
        doc = self.docs[name] = {"name": name, "kind": kind, "doctype": doctype, "lines": lines, "family": family, "wrote": None, "job": 0, "open": False}
        moved = doc["at"] = self.now()
        dated = rng.random() < 0.15
        if family == "till":
            self.table(doctype)[name] = {"name": name, "sold_at": "2025-12-30 10:00:00" if dated else moved, "warehouse": "W", "express_summary": None, "status": "completed"}
        else:
            day = "2025-12-30" if dated else "2026-12-29"
            self.table(doctype)[name] = {"name": name, "company": base.CO, "warehouse": "W", "creation": moved, "owner": "a@x", "status": "submitted", "ledger_state": None, "ledger_reason": "", "ledger_docnum": "",
                                         "ledger_queued_at": None, "ledger_void_state": None, "ledger_void_job": None, "ledger_job": None, "ledger_book": None, "ledger_book_from": None,
                                         "ledger_target": "", "doc_date": day, "posting_date": day}
        for p, w, q in lines:
            self.move(ref, name, p, w, q, moved)
        if family != "till" and rng.random() < 0.85:
            self.queue(doc, rng.choice(("", "", A, B)) if self.led == "Express" else "")
        return f"提交 {name} {kind}{' 去年' if dated else ''} → {self.table(doctype)[name].get('ledger_state')} {self.table(doctype)[name].get('ledger_book')}"

    def queue(self, doc, pinned):
        from pearnly_erp_portal.express import conversation
        from pearnly_erp_portal.mrerp import push as mrerp_push
        mr = self.led == "MR.ERP"
        with mock.patch.object(self.push, "_eligible", lambda *a: True), mock.patch.object(self.push, "link_now", lambda c: None), mock.patch.object(self.push, "mrerp_push", mrerp_push), \
                mock.patch.object(mrerp_push, "handles", lambda c: mr), mock.patch.object(mrerp_push, "_eligible", lambda *a: True), mock.patch.object(mrerp_push, "dispatch", lambda *a: None), \
                mock.patch.object(mrerp_push, "_set", self.push._set), mock.patch.object(self.push.stock_entry, "company_of", lambda *a: base.CO), \
                mock.patch.object(conversation, "pinned", lambda *a: {"status": "set", "key": pinned} if pinned else None), mock.patch.object(frappe, "enqueue", lambda *a, **k: None, create=True):
            self.push.queue(doc["doctype"], doc["name"])
        doc["queued"] = True

    def pick(self, allowed):
        found = [doc for doc in self.docs.values() if doc["family"] != "till" and not doc.get("off") and allowed(doc, self.row(doc))]
        return self.rng.choice(found) if found else None

    def late_queue(self):
        doc = self.pick(lambda d, r: not d.get("queued") and r["status"] == "submitted")
        if doc:
            self.queue(doc, self.rng.choice(("", A, B)) if self.led == "Express" else "")
            return f"补排 {doc['name']} {self.row(doc)['ledger_book']}"

    def prepare(self):
        """准备停下：选定（或改选）了哪本。"""
        doc = self.pick(lambda d, r: r["ledger_state"] in ("queued", "held", "failed") and not d["open"] and r["status"] == "submitted" and not self.push.contracts.landed(r["ledger_state"], r["ledger_reason"], r["ledger_docnum"]))
        if doc:
            book = self.rng.choice((A, B))
            values = {"ledger_state": self.rng.choice(("held", "failed", "queued")), "ledger_reason": "choice_needed:item", "ledger_book": book}
            with self.keep.booked(doc["doctype"], doc["name"], values):
                self.push._set(doc["doctype"], doc["name"], values)
            return f"准备 {doc['name']} 写 {book} {values['ledger_state']}"

    def hand(self):
        """电脑领走。"""
        doc = self.pick(lambda d, r: r["ledger_state"] in ("queued", "held") and r["ledger_book"] and not d["open"] and r["status"] == "submitted" and self.can_go(d) and not self.push.contracts.landed(r["ledger_state"], r["ledger_reason"], r["ledger_docnum"]))
        if doc:
            doc["job"] += 1
            doc["open"], doc["book"] = "leased", self.row(doc)["ledger_book"]
            self.row(doc).update(ledger_state="queued", ledger_reason="", ledger_job=f"J{doc['name']}{doc['job']}")
            return f"领走 {doc['name']} 写 {doc['book']}"

    def job_view(self, doc, status, **more):
        with mock.patch.object(self.push.jobs, "enqueue", self.enqueue), mock.patch.object(self.push.stock_entry, "void_payload", lambda *a: {"payload": {"payload_version": 8}, "book": {"key": doc["book"]}}), \
                mock.patch.object(self.masters, "queue", lambda c: None), mock.patch.object(self.masters, "forget", lambda k: None), mock.patch.object(self.push, "_written_note", lambda *a: ""), \
                mock.patch.object(frappe, "get_doc", lambda *a: mock.Mock()):
            self.push.job_changed({"source_doctype": doc["doctype"], "source_name": doc["name"], "job": self.row(doc)["ledger_job"], "request_key": "erp:x", "docnum": "N1" if status == "success" else "", "status": status, "reason": "", **more})

    def can_go(self, doc):
        """电脑照编码写：编码已给了另一件的、仓已停用的写不进去。"""
        return all(p not in self.gone and w not in self.left for p, w, _q in doc["lines"])

    def day(self):
        """把几张小票合成日汇总。"""
        from pearnly_erp_portal.express import pos_day
        tills = [d for d in self.docs.values() if d["family"] == "till" and self.row(d)["status"] == "completed" and not self.row(d)["express_summary"] and self.row(d)["sold_at"] >= self.since]
        if tills and self.led == "Express":
            name = f"D{len(self.docs)}"
            doc = self.docs[name] = {"name": name, "kind": "日汇总", "doctype": pos_day.DOCTYPE, "lines": [line for d in tills for line in d["lines"]], "family": "pos", "wrote": None, "job": 0, "open": False, "at": self.now()}
            self.table(pos_day.DOCTYPE)[name] = {"name": name, "company": base.CO, "creation": doc["at"], "status": "submitted", "ledger_state": None, "ledger_reason": "", "ledger_docnum": "", "ledger_job": None,
                                                 "ledger_book": None, "ledger_book_from": None, "ledger_target": "", "day": "2026-12-29"}
            for d in tills:
                self.row(d)["express_summary"] = name
            self.queue(doc, self.rng.choice(("", B)))
            return f"合日汇总 {name}：{[d['name'] for d in tills]}"

    def handled(self):
        doc = self.pick(lambda d, r: d["family"] == "pos" and r["ledger_state"] in ("held", "failed") and not d["open"] and r["ledger_reason"] and self.can_go(d) and not d["wrote"])
        if doc:   # 人已在账本里录好、读回过
            book = self.row(doc)["ledger_book"] or self.own
            self.write(book, doc)
            doc["wrote"] = book
            if book == self.own:
                self.read()
            with self.keep.kept(doc["doctype"], doc["name"]):
                self.row(doc).update(ledger_state="handled", ledger_reason="")
            return f"标已处理 {doc['name']} 录在 {book}"

    def item(self):
        """物料换成新的一条档：同码停用，或让出编码（编码还是它的 / 已是另一件）；随后落库。"""
        code = self.rng.choice(sorted(self.now_item))
        old, new = self.now_item[code], f"{code}-{self.tick}"
        away, same = self.rng.random() < 0.6 and self.led == "Express", self.rng.random() < 0.5
        busy = [d["name"] for d in self.docs.values() if d["open"]]
        if busy:
            return None
        self.table("ERP Product")[new] = {**self.table("ERP Product")[old], "name": new, "product_name": f"item {new}", "is_active": 1}
        self.table("ERP Product")[old].update(is_active=0, **({"express_code": None, "express_claimed_from": f"away:{self.own}|{code}"} if away else {}))
        self.now_item[code], self.code[new] = new, code
        if away and not same:
            self.gone.add(old)
            self.names[code] = [f"item {new}"]
        else:
            self.names[code].append(f"item {new}")
        return f"{old} 换成 {new} 让出={away} 编码还是它={same}，补 {self.read()} 笔"

    def place(self):
        """仓 X 在换到的那本里没有：停用，里面的清成 0。"""
        if "X" in self.left or any(d["open"] or d["wrote"] for d in self.docs.values()) or self.rng.random() < 0.7:
            return None
        self.left.add("X")
        self.table("ERP Warehouse")["X"].update(is_active=0)
        return f"仓 X 停用，补 {self.read()} 笔"

    def relink(self):
        """断开再接上：没写的标已断开，从此刻起算。"""
        if any(d["open"] for d in self.docs.values()) or self.rng.random() < 0.7:
            return None
        for doc in self.docs.values():
            row = self.row(doc)
            if row.get("ledger_state") in ("queued", "held", "failed") and not self.push.contracts.landed(row["ledger_state"], row["ledger_reason"], row["ledger_docnum"]):
                row.update(ledger_state="detached", ledger_reason="express.disconnected")
                doc["off"] = True
            elif not doc.get("queued") and doc["family"] != "till":
                doc["off"] = True
        self.since = self.now()
        self.table("ERP Company")[base.CO]["express_linked_at" if self.led == "Express" else "mrerp_linked_at"] = self.since
        return f"断开重接，补 {self.read()} 笔"

    def stale(self):
        """读完之后又有单写进去的那一轮：主档落了、记了已同步，库存没套用。"""
        self.table("ERP Company")[base.CO]["express_synced_at"] = self.now()
        return "库存没套用的一轮"

    def finish(self):
        """回执：写成 / 没写成 / 没有回执（写没写进去不知道）。"""
        doc = next((d for d in self.rng.sample(list(self.docs.values()), len(self.docs)) if d["open"] == "leased"), None)
        if doc:
            how = self.rng.choice(("success", "success", "manual", "lost"))
            if how == "success" or how == "lost" and self.rng.random() < 0.5:
                self.write(doc["book"], doc)
                doc["wrote"] = doc["book"]
            if how == "lost":
                doc["open"] = "lost"
                self.job_view(doc, "manual", reason=T.LOST)
            else:
                doc["open"] = False
                self.job_view(doc, how, reason="" if how == "success" else "ERR_X")
            return f"回执 {doc['name']} {how} 写进={doc['wrote']}"

    def answer(self):
        doc = next((d for d in self.docs.values() if d["open"] == "lost"), None)
        if doc:
            entered = bool(doc["wrote"])
            doc["open"] = False

            def resolve(_job, _entered, _docnum=""):
                self.job_view(doc, "success" if entered else "cancelled", reason="" if entered else self.push.jobs.NOT_ENTERED)
                return {}
            with mock.patch.object(self.push.jobs, "resolve", resolve), mock.patch.object(self.push, "answered", lambda *a: None):
                self.push.resolve_unknown(doc["doctype"], doc["name"], entered)
            return f"人答 {doc['name']} 入账={entered} → {self.row(doc)['ledger_state']} {self.row(doc).get('ledger_void_state')}"

    def void_it(self):
        docs = [d for d in self.docs.values() if self.row(d)["status"] in ("submitted", "completed") and not (d["family"] == "doc" and d["open"] == "leased") and d["family"] != "pos" and not self.row(d).get("express_summary")]
        if docs:
            doc = self.rng.choice(docs)
            row, lines = self.row(doc), doc["lines"]
            if doc["family"] == "doc" and doc["wrote"] and not doc["open"]:   # 采购 / 销售：人先在账本里作废
                self.write(doc["wrote"], doc, -1)
                doc["wrote"] = None
                if self.rng.random() < 0.7:
                    self.read()
            at = self.now()
            doc.setdefault("book", row.get("ledger_book"))
            if doc["family"] == "till":
                with self.keep.kept(doc["doctype"], doc["name"], voided=True):
                    self.reverse(doc["name"], lines, at)
                row["status"] = "void"
                return f"作废小票 {doc['name']}"
            void_payload = self.led == "Express"
            with self.job(status="leased" if doc["open"] == "leased" else "manual" if doc["open"] else "", unknown=doc["open"] == "lost", void_payload=void_payload):
                row["status"] = "void"
                self.reverse(doc["name"], lines, at)
                self.push.void(doc["doctype"], doc["name"])
            return f"作废 {doc['name']} → {row['ledger_state']} {row.get('ledger_void_state')}"

    def void_result(self):
        doc = self.pick(lambda d, r: r.get("ledger_void_state") in ("queued", "held") and d["wrote"] and self.led == "Express" and self.can_go(d))
        if doc:
            status = self.rng.choice(("success", "manual", "queued", "leased"))
            if status == "success":
                self.write(doc["wrote"], doc, -1)
                doc["wrote"] = None
            self.push._void_changed({"source_doctype": doc["doctype"], "source_name": doc["name"], "job": "V", "status": status})
            return f"系统作废 {doc['name']} {status}"

    def switch(self):
        """换现用账套（去年的单、记了另一本的单，算不算跟着变）。"""
        self.own = B if self.own == A else A
        return f"换到 {self.own}，补 {self.read()} 笔"

    def read_it(self):
        return f"读账本，补 {self.read()} 笔"

    def check(self):
        if self.unread[self.own]:
            return
        # 从不写账本的单（没排上写账的、补记的旧小票）交了以后，流水挂在结存里，下次对齐才清：原来就这样，不算当场该补的
        want = {key: qty for key, qty in self.balance().items() if qty}
        for doc in self.docs.values():
            row = self.row(doc)
            if row["status"] in ("submitted", "completed") and doc["at"] > self.read_at and not doc.get("queued") and (doc["family"] != "till" or row["sold_at"] < self.since):
                for p, w, q in doc["lines"]:
                    want[p, w] = want.get((p, w), 0) - q
        kept, unread, read_at = copy.deepcopy(fake.STATE.db.tables), dict(self.unread), self.read_at
        self.read()
        found = self.balance()
        fake.STATE.db.tables, self.unread, self.read_at = kept, unread, read_at
        show = lambda stock: " ".join(f"{p}{w}={float(q):g}" for (p, w), q in sorted(stock.items()))   # noqa: E731
        self.assertEqual({key: float(q) for key, q in want.items() if q}, {key: float(q) for key, q in found.items() if q}, "\n".join(["", *self.steps, f"当场 {show(want)}", f"对齐 {show(found)}"]))

    ACTIONS = ("submit", "submit", "submit", "late_queue", "prepare", "prepare", "hand", "hand", "finish", "finish", "answer", "void_it", "void_it", "void_result", "void_result", "read_it", "switch", "day", "day", "handled", "handled", "item", "place", "relink", "stale")

    def test_any_order_of_events(self):
        first, count = int(os.environ.get("WALK_SEED", "0")), int(os.environ.get("WALKS", "60"))
        done = {}
        for seed in range(first, first + count):
            for led in T.LEDGERS:
                with self.subTest(seed=seed, led=led):
                    self.begin(led, random.Random(f"{seed}{led}"))
                    for _ in range(70):
                        action = self.rng.choice(self.ACTIONS)
                        said = getattr(self, action)()
                        if said:
                            self.steps.append(f"{len(self.steps) + 1}. {said}")
                            done[action] = done.get(action, 0) + 1
                            self.check()
        self.assertEqual(set(done), set(self.ACTIONS))   # 每种动作都真的走到过


for _name in [name for name in dir(base.base.PushModule) if name.startswith("test")]:
    setattr(Walk, _name, None)


if __name__ == "__main__":
    unittest.main()
