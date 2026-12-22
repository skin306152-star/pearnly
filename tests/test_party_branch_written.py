"""选了同税号的哪个档，写账内容的分店就是那个档的（12-23 夜班真机：销售选了分店档，Express 写成了，LINE 却回「失败 · 核对不一致」）。

CC 桌面版写进税表（ISVAT.ORGNUM）的分店取所选档主档上的，写完拿写账内容里的分店比（`companion/src/companion/write_verify.py`）；
内容里原来是票面的分店，选了别的分店的档就对不上。核对不放松：没挂到选的那个档、税号是别家，照样报。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for name in ("pearnly_core", "pearnly_cowork"):
    sys.path.insert(0, str(ROOT / "apps" / name))
sys.path.insert(0, str(ROOT / "companion" / "src"))

from pearnly_core.express_rules.push import choices, written_check  # noqa: E402

TAX = "0105561000021"
RECORDS = [{"code": "T001", "name": "Twin head", "tax_id": TAX, "branch": "00000"},
           {"code": "T003", "name": "Twin branch", "tax_id": TAX, "branch": "00002"}]
SIDES = (("purchase", "supplier", "seller"), ("sales", "customer", "buyer"))
PRINTED = (("没写分店", "", ""), ("写总部", "00000", "00000"), ("写同一分店", "00002", "00002"), ("写别的分店", "00005", "00005"))


def payload(direction, side, branch, code="T003", records=RECORDS):
    body = {"direction": direction, side: {"code": "", "name": "Twin", "tax_id": TAX, "branch": branch, f"{side}_new": True}, "items": []}
    return choices.apply_to_payload(body, {"party": code}, records)


def receipt(row, fields=()):
    """CC 桌面版写完的回执：税表照所选档的分店写，内容里的分店拿去比（空的不比），同 `write_verify._compare`。"""
    return {"state": "mismatch" if fields else "ok", "fields": list(fields), "party": {"tax_id": row["tax_id"], "branch": row["branch"]}}


def desktop(block, row):
    return receipt(row, ["vat_branch"] if block["branch"] and block["branch"] != row["branch"] else ())


class Branch(unittest.TestCase):
    def test_what_is_written_and_what_is_checked_are_the_chosen_record(self):
        for direction, side, face_side in SIDES:
            for record in RECORDS:
                for label, printed, sent in PRINTED:
                    with self.subTest(direction=direction, record=record["code"], printed=label):
                        body = payload(direction, side, sent, record["code"])
                        block = body[side]
                        self.assertEqual((block["code"], block["branch"], block[f"{side}_new"]), (record["code"], record["branch"], False))
                        face = written_check.face(direction, {f"{face_side}_tax": TAX, f"{face_side}_branch": printed}, body)
                        self.assertEqual(written_check.outcome(desktop(block, record), face)["state"], "ok")

    def test_the_wrong_record_or_another_company_is_still_reported(self):
        for direction, side, face_side in SIDES:
            body = payload(direction, side, "")
            face = written_check.face(direction, {f"{face_side}_tax": TAX}, body)
            self.assertEqual(written_check.outcome(receipt(RECORDS[0]), face)["fields"], ["party_branch"])   # 写到了总部档
            other = {"tax_id": "0105555555555", "branch": "00002"}
            self.assertEqual(written_check.outcome(receipt(other), face)["fields"], ["party_tax"])
            self.assertEqual(written_check.outcome(receipt(RECORDS[1], ["party_code"]), face)["state"], "mismatch")

    def test_the_printed_branch_is_kept_aside_only_when_it_differs(self):
        self.assertEqual(payload("purchase", "supplier", "00005")["supplier"]["face_branch"], "00005")
        self.assertNotIn("face_branch", payload("purchase", "supplier", "00002")["supplier"])

    def test_a_new_record_and_a_record_whose_branch_is_not_known(self):
        body = payload("sales", "customer", "00005", choices.NEW)
        self.assertEqual((body["customer"]["branch"], body["customer"]["customer_new"]), ("00005", True))   # 新建照票面建
        self.assertEqual(payload("sales", "customer", "00005", records=[{"code": "T003"}])["customer"]["branch"], "")   # 没报分店：不拿票面的去比
        self.assertEqual(payload("sales", "customer", "00005", records=None)["customer"]["branch"], "")

    def test_without_a_choice_nothing_changes(self):
        body = {"direction": "sales", "customer": {"code": "", "branch": "00005", "customer_new": True}, "items": []}
        choices.apply_to_payload(body, {}, RECORDS)
        self.assertEqual(body["customer"], {"code": "", "branch": "00005", "customer_new": True})
        self.assertEqual(written_check.face("sales", {"buyer_tax": TAX, "buyer_branch": "00005"}, body), {"tax_id": TAX, "branch": "00005"})


if __name__ == "__main__":
    unittest.main()
