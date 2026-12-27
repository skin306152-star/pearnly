"""MR.ERP 销售单写成以后，把票面税号补进还没登记税号的客户档（A8，用户 12-27 夜定）。不连网：假的 MR.ERP 页面照源码
`armas/{allview,allform,allupdate}.php`、`component/{showdata,dupdata}.php` 的样子出，保存照它整张覆盖。

    python3 tests/test_mrerp_party_tax.py
"""
import html
import json
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
try:
    import requests  # noqa: F401
except ModuleNotFoundError:
    sys.modules["requests"] = types.ModuleType("requests")
try:
    from pearnly_core import session_lock  # noqa: F401
except ModuleNotFoundError:
    lock = types.ModuleType("pearnly_core.session_lock")
    lock.SessionLockUnavailable = type("SessionLockUnavailable", (RuntimeError,), {})
    sys.modules["pearnly_core.session_lock"] = lock

from pearnly_core.mrerp.push import known_parties, party_tax as P  # noqa: E402

TAX, OTHER = "0105546015062", "0105548082417"
MAIN = '<a href="../armas/allview.php?idmenu=12"><span>ลูกค้า</span></a>'
# 表单的格 → 资料（dupdata）里的位置
TEXTS = {"txtaddr1": 5, "txtaddr2": 6, "txtaddr3": 7, "txtaddr4": 8, "txtzipcode": 9, "txttel": 10, "txtemail": 11, "txtcountry": 12, "txtcontact": 17,
         "txttopcode": 18, "txtdiscount": 19, "txtcreditamt": 20, "txtrankcode": 21, "txtcurrcode": 22, "txttaxid": 23}


def customer(tax="-", name="ทดสอบ & ลูก", **more):
    record = [3, "1-11", "ลูกหนี้", 2, name, 'ถนน "ก" 1', "ชั้น 2", "", "", "10110", "02-1", "a@b.co", "TH", 55, "1130-03", "ลูกหนี้การค้า", 1, "คุณ ก",
              "30", "0.00", "150000.00", "1", "1.00", tax, 7, "00000", "สนญ", "บรรทัด 1\r\nบรรทัด 2", 4, "กร", "กร", "ใจดี", 5, "สุพรรณ", "สุพรรณบุรี", 6,
              "TRUCK1", "รถ"]
    for at, value in more.items():
        record[int(at[1:])] = value
    return record


class Server:
    """一个客户 ``C-1``（记录号 41）。``edit``：有没有编辑权限；``lose``：保存时丢掉哪一格。"""

    def __init__(self, record, edit=True, lose=None, extra=()):
        self.records, self.edit, self.lose, self.calls = {"41": ["C-1", record], **dict(extra)}, edit, lose, []

    def __call__(self, method, path, data=None, params=None, headers=None):
        self.calls.append((method, path.split("?")[0].rsplit("/", 1)[-1]))
        return types.SimpleNamespace(text=getattr(self, "_" + path.split("?")[0].rsplit("/", 1)[-1][:-4])(path, data or {}))

    def _allview(self, path, _data):
        assert path == "armas/allview.php?idmenu=12", path
        return "<html></html>"

    def _showdata(self, _path, data):
        rows = [(ident, code, record) for ident, (code, record) in self.records.items() if data["searchdataval"] in code or data["searchdataval"] in record[4]]
        return "".join(f"<p>\n<span>{html.escape(code)}</span><span>x</span><span><a></a><span class='showura'></span></span>"
                       f'<span><a href="allform.php?id={ident}&status=vie"></a></span>'
                       + (f'<span><a href="allform.php?id={ident}&status=edt"></a></span>' if self.edit else "") + "</p>" for ident, code, record in rows) \
            or '<p id="nodata">No Data</p>'

    def _dupdata(self, _path, data):
        return json.dumps(self.records[data["hiddupdata"]][1])

    def _allform(self, path, _data):
        ident = path.split("id=")[1].split("&")[0]
        code, r = self.records[ident]
        e = lambda value: html.escape(str(value))  # noqa: E731
        shown = {"id": ident, "txtarcode": code, "txtname": r[4], **{key: r[at] for key, at in TEXTS.items()}, "txtcreditamt": "150,000.00",
                 "rectypeval": r[0], "txtrectype": r[1], "acfileval": r[13], "txtacfile": r[14], "empval": r[28], "txtemp": r[29], "arareaval": r[32],
                 "txtararea": r[33], "ardeliveryval": r[35], "txtardelivery": r[36], "othcombrhcusval": r[24], "txtothcombrhcus": r[25]}
        inputs = "".join(f'<input type="{"hidden" if key.endswith("val") or key == "id" else "text"}" name="{key}" value="{e(value)}">'
                         for key, value in shown.items())
        select = lambda key, at: f'<select name="{key}">' + "".join(  # noqa: E731
            f'<option value="{n}"{" selected" if n == r[at] else ""}>p{n}</option>' for n in (1, 2, 3)) + "</select>"
        return (f'<select name="selreporttype"><option value="9">x</option></select><form name="frm" action="allupdate.php">{inputs}'
                f'<input type="button" name="btnrectypeclear" value="C">{select("selprefix", 3)}{select("selprefixct", 16)}'
                f'<textarea name="txtdesc">{e(r[27])}</textarea></form>')

    def _allupdate(self, _path, data):
        code, r = self.records[data["id"]]
        get = lambda key: "" if key == self.lose else data.get(key, "")  # noqa: E731  少交一格就被清空，同 MR.ERP
        for key, at in {**TEXTS, "txtname": 4}.items():
            r[at] = get(key).replace(",", "") if key in ("txtdiscount", "txtcreditamt", "txtcurrcode") else get(key)
        for key, at in {"rectypeval": 0, "selprefix": 3, "acfileval": 13, "selprefixct": 16, "othcombrhcusval": 24, "empval": 28, "arareaval": 32,
                        "ardeliveryval": 35}.items():
            r[at] = int(get(key) or 0)
        r[27] = get("txtdesc")
        return "Edit Success"


class Fill(unittest.TestCase):
    def fill(self, server, name="บริษัท ทดสอบ & ลูก จำกัด", main=MAIN):
        return P.fill(server, "http://mrerp", main, "C-1", name, TAX)

    def test_only_the_tax_id_changes(self):
        for empty in ("-", "", " "):
            server = Server(customer(empty), extra={"42": ["C-10", customer(OTHER, "คนอื่น")]})
            self.assertEqual(self.fill(server), "filled", repr(empty))
            self.assertEqual(server.records["41"][1], customer(TAX))
            self.assertEqual(server.records["42"][1], customer(OTHER, "คนอื่น"))

    def test_what_is_registered_or_not_the_same_customer_is_left_alone(self):
        for record, name in ((customer(OTHER), "ทดสอบ & ลูก"), (customer("ต่างชาติ"), "ทดสอบ & ลูก"), (customer(), "คนละเจ้า"),
                             (customer(name="เงินสดหน้าร้าน"), "เงินสดหน้าร้าน"), (customer(a5=""), "ทดสอบ & ลูก")):   # 最后一种：必填的地址空着，网页自己也存不了
            server, before = Server([*record]), [*record]
            self.assertEqual(self.fill(server, name), "skipped", (record, name))
            self.assertEqual(server.records["41"][1], before)
            self.assertNotIn(("POST", "allupdate.php"), server.calls)

    def test_without_the_right_to_edit_nothing_is_opened(self):
        server = Server(customer(), edit=False)
        self.assertEqual(self.fill(server), "skipped")
        self.assertNotIn(("GET", "allform.php"), server.calls)
        server = Server(customer())
        self.assertEqual((self.fill(server, main="<html></html>"), server.calls), ("skipped", []))

    def test_a_field_that_did_not_survive_the_save_is_reported(self):
        self.assertEqual(self.fill(Server(customer(), lose="txttel")), "unverified")


class AfterSale(unittest.TestCase):
    def after(self, directory=None, answer="filled", **more):
        asked = []
        importer = types.SimpleNamespace(_parties=directory, fill_customer_tax=lambda *given: asked.append(given) or answer)
        history = {known_parties.PICKED: "C-1", "fields": {"buyer_name": "ABC", "buyer_tax": "", "buyer_tax_printed": TAX}, **more}
        return P.after_sale(importer, history, {}), asked

    def test_which_tickets_are_looked_at(self):
        self.assertEqual(self.after(), ("filled", [("C-1", "ABC", TAX)]))
        for more in ({known_parties.PICKED: ""}, {"fields": {"buyer_name": "ABC", "buyer_tax_printed": "0105546015063"}},  # 新建的档；校验位不对
                     {"fields": {"buyer_name": "ABC", "buyer_tax": TAX}},   # 产品没另放：那份档本来就有税号，不为它多发请求
                     {"fields": {"buyer_name": "ABC"}}, {"fields": {"buyer_name": "ลูกค้าทั่วไป", "buyer_tax": TAX}}):
            self.assertEqual(self.after(**more), ("", []), more)

    def test_a_tax_id_someone_else_already_has_is_not_given_to_a_second_customer(self):
        forgotten = []
        rows = [{"code": "C-1", "name": "ABC", "tax_id": "-", "branch": ""}]
        directory = types.SimpleNamespace(loaded=lambda side: rows, forget=forgotten.append)
        self.assertEqual(self.after(directory)[0], "filled")
        self.assertEqual(forgotten, ["customers"])     # 存着的名录作废：下一张票按税号认得到它
        self.assertEqual(self.after(directory, fields={"buyer_name": "ABC", "buyer_tax": TAX})[0], "filled")   # Cowork：票面税号就在 buyer_tax
        rows[0]["tax_id"] = OTHER
        self.assertEqual(self.after(directory), ("", []))
        rows[0]["tax_id"] = ""
        rows.append({"code": "C-2", "name": "ABC 2", "tax_id": TAX, "branch": "00001"})
        self.assertEqual(self.after(directory), ("", []))

    def test_an_error_never_reaches_the_document(self):
        def broken(*_given):
            raise RuntimeError("timeout")

        history = {known_parties.PICKED: "C-1", "fields": {"buyer_name": "ABC", "buyer_tax_printed": TAX}}
        with self.assertLogs("pearnly_core.mrerp.push.party_tax", "ERROR"):
            self.assertEqual(P.after_sale(types.SimpleNamespace(_parties=None, fill_customer_tax=broken), history, {}), "")


if __name__ == "__main__":
    unittest.main()
