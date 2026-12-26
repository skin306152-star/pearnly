# -*- coding: utf-8 -*-
"""假 Express 加上付款页（12-24 测试机 2 手工走现购录下的样子）：第一次保存前进不去；存完直接 F7 进编辑、翻到付款页（先点了「编辑」再 F7 弹的是备注框），空行双击弹方式名单；
名单按第一位序号弹查找框、回车停到那一行（送字的话第一个字会打两遍）、按「ตกลง」带出「前缀 + 单号」；回车依次到日期、付款额，再回车弹备注框，按「ตกลง」以后付现金才变 0，名单自动再弹一次；现销（12-26 真机）没有备注框，付款额回车后直接再弹名单、付现金已变 0；存盘记方式行、
银行流水。名单里看不出选中哪行。inject：``pay_lands`` = 停到别的方式；``pay_page_shut`` = F7 没反应；``pay_note_shut`` = 备注框不弹；
``pay_save`` = 第二次存盘时：``half`` 只改了单头就弹认不出的框、``dead`` 单头改完 Express 没了、``ignored`` 没存进去、``cash_journal`` 别的都改了、凭证还记在现金上。"""
from __future__ import annotations

from _fake_express import CANCEL, FakeBook, FakeExpress

EDIT = 53505
CASH, ACCOUNT = "1111-00", "1112-01"
METHODS = {"HP": [("01", "QP", "C1"), ("03", "TN", "BB"), ("05", "PA", "")], "HS": [("01", "QR", "C1"), ("03", "TR", "BB"), ("04", "CQ", "")]}
SHAPE = {"HP": ("APTRN", "APRCPCQ", "PAYAMT", "CSHPAY", "CHQPAY"), "HS": ("ARTRN", "ARRCPCQ", "RCVAMT", "CSHRCV", "CHQRCV")}


class PayExpress(FakeExpress):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.book.update({"APRCPCQ": [], "ARRCPCQ": [], "BKTRN": [], "GLJNLIT": []})
        self.page = None      # 付款页：{"row": 选中的方式, "at": 光标在第几格, "done": 备注确认了, "typed": 名单里敲的}
        self.edited = False   # 编辑的是一张存过的单
        self.keys_sent, self.edits, self.finds = [], 0, 0

    def _row(self):
        table = SHAPE[self.form][0]
        return next(r for r in self.book[table] if r["DOCNUM"] == self.head[self.docnum_label()].strip())

    def _save(self):
        if not self.edited:
            super()._save()
            if not self.editing and self.form in SHAPE and self.head.get(self.docnum_label()):
                row = self._row()
                row.update({SHAPE[self.form][3]: row["NETAMT"], SHAPE[self.form][4]: 0.0, "CHQPAS": 0.0})
                self.book["GLJNLIT"].append({"_row": len(self.book["GLJNLIT"]), "_del": False, "VOUCHER": row["DOCNUM"], "ACCNUM": CASH, "AMOUNT": row["NETAMT"]})
            return
        how = self.inject.pop("pay_save", "")
        if how == "ignored" or not (self.page or {}).get("done"):
            self.editing, self.edited, self.page = False, False, None
            return
        row, (_table, lines, amount, cash, other) = self._row(), SHAPE[self.form]
        row.update({cash: 0.0, other: row["NETAMT"], "CHQPAS": row["NETAMT"]})
        if how == "dead":
            self.alive = False
            return
        if how == "half":
            self.dialog("odd", "ExpressI", "ข้อความที่ไม่รู้จักระหว่างบันทึก", buttons=("ตกลง", "ยกเลิก"))
            return
        _code, prefix, bank = self.page["row"]
        self.book[lines].append({"_row": len(self.book[lines]), "_del": False, "RCPNUM": row["DOCNUM"], "CHQNUM": f"{prefix}{row['DOCNUM']}", amount: row["NETAMT"]})
        if bank:
            self.book["BKTRN"].append({"_row": len(self.book["BKTRN"]), "_del": False, "VOUCHER": row["DOCNUM"], "BNKACC": bank, "NETAMT": row["NETAMT"]})
        if how != "cash_journal":
            line = next(r for r in self.book["GLJNLIT"] if r["VOUCHER"] == row["DOCNUM"] and not r["_del"])
            line["_del"] = True
            self.book["GLJNLIT"].append({**line, "_row": len(self.book["GLJNLIT"]), "_del": False, "ACCNUM": ACCOUNT})
        self.editing, self.edited, self.page = False, False, None

    def _command(self, cmd):
        if cmd == EDIT and not self.editing and not self.dialogs:
            self.editing = self.edited = True
            self.edits += 1
            self.focus = ("head", self.labels()[0])
        elif cmd == CANCEL and self.edited and not self.dialogs:
            self.dialog("1312", "Message#. 1312", "กรุณายืนยัน เพื่อยกเลิกการเพิ่มหรือแก้ไข", buttons=("ตกลง", "ยกเลิก"))
        else:
            super()._command(cmd)

    def _press(self, d, button):
        if d["name"] == "methods":
            self.dialogs.remove(d)
            if button == "ตกลง" and not self.page["row"]:
                code = self.inject.pop("pay_lands", None) or self.page["typed"]
                self.page.update(row=next((m for m in METHODS[self.form] if m[0] == code), METHODS[self.form][0]), at=1)  # 没找到：停在第一行
        elif d["name"] == "search":
            self.dialogs.remove(d)
        elif d["name"] == "note":
            self.dialogs.remove(d)
            if not self.page:
                return
            self.page["done"] = True
            self._methods()
        elif d["name"] == "1312" and self.edited:
            self.dialogs.remove(d)
            if button == "ตกลง":
                self.editing, self.edited, self.page = False, False, None
        else:
            super()._press(d, button)

    def _search(self, text):
        """名单上的查找框：没有标题，字就是敲进去的。"""
        if self.dialogs[-1]["name"] != "search":
            self.page["typed"] = ""
            self.dialog("search", "", "", buttons=("ตกลง", "ยกเลิก"))
        self.page["typed"] += text
        self.dialogs[-1]["text"] = self.page["typed"]

    def _methods(self):
        self.page["typed"] = ""
        self.dialog("methods", "", "รหัส รายละเอียด ค้นหา", buttons=("ตกลง", "ยกเลิก", "ค้นหา"))

    def _key_token(self, token):
        self.keys_sent.append(token)
        if token == "{F7}":
            if self.edited:
                self.dialog("note", "ป้อนรายละเอียดเพิ่มเติม", "หมายเหตุ", buttons=("ตกลง",))
            elif not self.editing and self.form and not self.dialogs and not self.inject.get("pay_page_shut"):
                self.editing = self.edited = True
                self.edits += 1
                self.page = {"row": None, "at": 0, "done": False, "typed": ""}
        elif self.page and self.dialogs and self.dialogs[-1]["name"] == "methods" and len(token) == 1:
            self._search(token * 2)
        elif self.page and self.dialogs and self.dialogs[-1]["name"] == "search":
            if token == "{ENTER}":
                self.dialogs.pop()
            elif len(token) == 1:
                self._search(token)
        elif self.page and token == "{ENTER}" and not self.dialogs and self.page["row"]:
            if self.page["at"] < 3:
                self.page["at"] += 1
            elif self.form == "HS":
                self.page["done"] = True
                self._methods()
            elif not self.inject.get("pay_note_shut"):
                self.dialog("note", "ป้อนรายละเอียดเพิ่มเติม", "หมายเหตุ", buttons=("ตกลง",))
        else:
            super()._key_token(token)

    def windows(self):
        out = super().windows()
        return out[:1] + out[:0:-1]  # 真机最上面的在前

    def focus_info(self):
        if self.dialogs and self.dialogs[-1]["name"] == "search":
            return {"hwnd": 6100, "cls": "Edit", "text": self.page["typed"].ljust(20), "rect": [455, 595, 643, 618]}
        if self.page and not self.dialogs:
            at, row = self.page["at"], self.page["row"]
            if not at:
                return {"hwnd": 0, "cls": "", "text": "", "rect": None}
            text = f"{row[1]}{self.head[self.docnum_label()].strip()}" if at == 1 else ""
            return {"hwnd": 6000, "cls": "Edit", "text": text, "rect": [100 * at, 500, 100 * at + 90, 528]}
        return super().focus_info()

    def fields(self):
        out = super().fields()
        if self.page:
            total = self._row()["NETAMT"]
            values = (0, 0, total, 0) if self.page["done"] else (0, total, 0, 0)
            out += [{"hwnd": 7000 + n, "cls": "Edit", "rect": [300 + 150 * n, 440, 420 + 150 * n, 468], "text": f"{v:,.2f}", "label": ""} for n, v in enumerate(values)]
        return out

    def totals(self):
        if self.edited and not self.grid:
            row = self._row()
            from companion.express_operator.draft import money
            return {"net": money(row["NETVAL"]), "vat": money(row["VATAMT"]), "total": money(row["NETAMT"]), "shown": money(row["NETVAL"])}
        return super().totals()

    def do(self, a):
        if a["do"] == "grid_click" and self.page:
            if a.get("double") and not self.dialogs and not self.page["row"]:
                self._methods()
            return {"xy": [210, 471]}
        if a["do"] == "press":
            self.keys_sent.append(a["text"])
            self._search(a["text"])
            return {}
        if a["do"] == "find_document":
            self.finds += 1
        return super().do(a)


class PayBook(FakeBook):
    TABLES = ("APTRN", "ARTRN", "STCRD", "ISVAT", "GLJNL", "APRCPCQ", "ARRCPCQ", "BKTRN", "GLJNLIT")

    def counts(self, tables=TABLES):
        return super().counts(tables)
