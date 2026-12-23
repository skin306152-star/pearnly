"""Zero-I/O regression: a new DMS customer whose ID card left a DMS-required field unread is asked for it in the LINE chat.

12-01 ris: the card showed no address, the salesperson was sent to the edit page and could not pick the province there.
User rule: ask in the chat only for fields DMS itself requires (customer / booking form checks), one at a time, fixed wording,
then show the new-customer card; the edit page stays as the last resort (offered on a "type again" reply).
"""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_dms"))

PROVINCES = [["22", "ศรีสะเกษ"], ["12", "ระยอง"]]
TREE = {
    ("districts", "22"): [["289", "พยุห์"], ["290", "เมืองศรีสะเกษ"]],
    ("districts", "12"): [["100", "เมืองระยอง"]],
    ("subdistricts", "289"): [["2267", "โนนเพ็ก"]],
    ("subdistricts", "290"): [["3000", "โพธิ์"]],
    ("subdistricts", "100"): [["5001", "โพธิ์"]],
    ("zipcodes", "2267"): [["2257", "33230"]],
    ("zipcodes", "3000"): [["1", "33000"], ["9", "33001"]],
    ("zipcodes", "5001"): [["2", "21000"]],
}
PREFIXES = [["7", "นางสาว"], ["3", "นาย"], ["9", "ดร."], ["5", "นาง"]]


class Directory:
    def list_geo(self, level, parent=""):
        return list(PROVINCES) if level == "provinces" else list(TREE.get((level, str(parent)), []))

    def list_prefixes(self):
        return list(PREFIXES)


class Store:
    def __init__(self):
        self.written = []

    def verify_nonce(self, sess, nonce, state=None):
        return (sess or {}).get("payload", {}).get("nonce") == nonce and (state is None or sess.get("state") == state)

    def replace_session_snapshot(self, line_user_id, expected, state, payload):
        self.written.append((state, payload))
        return True


class Isolated(unittest.TestCase):
    def setUp(self):
        guard = patch.dict(sys.modules)
        guard.start()
        self.addCleanup(guard.stop)
        for name in list(sys.modules):
            if name == "frappe" or name.startswith(("frappe.", "pearnly_core", "pearnly_dms")):
                del sys.modules[name]
        self.stub("frappe", _=lambda text: text)
        self.stub("pearnly_core", __path__=[str(ROOT / "apps/pearnly_core/pearnly_core")])
        self.store = Store()
        self.stub("pearnly_core.line_session", verify_nonce=self.store.verify_nonce,
                  replace_session_snapshot=self.store.replace_session_snapshot)
        self.stub("pearnly_dms.i18n", t=lambda key, lang=None, **kw: key.rsplit(".", 1)[-1], line_lang=lambda: "th")
        self.birthday = importlib.import_module("pearnly_dms.intake.birthday_text")
        self.address = importlib.import_module("pearnly_dms.intake.address_text")
        self.ask = importlib.import_module("pearnly_dms.intake.ask_missing")
        self.cards = importlib.import_module("pearnly_dms.line.cards")
        self.ask._directory = lambda payload, user_id: Directory()
        self.cards._edit_button = lambda nonce: {"action": {"type": "postback", "label": "แก้ไข", "data": f"action=edit&nonce={nonce}"}}

    def stub(self, name, **attrs):
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        sys.modules[name] = module
        return module


class Birthday(Isolated):
    def test_every_way_a_salesperson_types_it_reads_day_first_in_the_buddhist_year(self):
        for text in ("10/08/2536", "10-8-2536", "10.08.2536", "10 ส.ค. 2536", "10 สิงหาคม 2536", "10 Aug 1993",
                     "10 august 1993", "10ส.ค.2536", "10 / 8 / 2536"):
            self.assertEqual(self.birthday.parse_birthday(text), "10/08/2536", text)

    def test_impossible_or_non_dates_are_asked_again(self):
        for text in ("31/02/2536", "29/02/2544", "hello", "08/10/93", "0812345678", "", "10 xyz 2536"):
            self.assertIsNone(self.birthday.parse_birthday(text), text)
        self.assertEqual(self.birthday.parse_birthday("29/02/2543"), "29/02/2543")

    def test_a_birth_date_after_today_is_asked_again(self):
        from datetime import date
        today = date(2026, 12, 1)
        self.assertIsNone(self.birthday.parse_birthday("02/12/2569", today=today))
        self.assertIsNone(self.birthday.parse_birthday("10/08/2596", today=today))
        self.assertEqual(self.birthday.parse_birthday("01/12/2569", today=today), "01/12/2569")


class AddressAnswer(Isolated):
    def match(self, text):
        return [(p["subdistrict_name"], p["district_name"]) for p in
                self.address.match_answer(text, PROVINCES, Directory().list_geo)]

    def test_prefixed_unprefixed_and_long_forms_find_the_same_subdistrict(self):
        for text in ("ต.โนนเพ็ก อ.พยุห์ จ.ศรีสะเกษ", "โนนเพ็ก พยุห์ ศรีสะเกษ", "ตำบลโนนเพ็ก อำเภอพยุห์ จังหวัดศรีสะเกษ 33230",
                     "ต.โนนเพ็ด อ.พยุห์"):
            self.assertEqual(self.match(text), [("โนนเพ็ก", "พยุห์")], text)

    def test_ambiguous_names_list_every_match_and_a_postcode_narrows_them(self):
        self.assertEqual(sorted(self.match("โพธิ์")), [("โพธิ์", "เมืองระยอง"), ("โพธิ์", "เมืองศรีสะเกษ")])
        self.assertEqual(self.match("โพธิ์ 21000"), [("โพธิ์", "เมืองระยอง")])
        self.assertEqual(self.match("xyz"), [])

    def test_button_labels_stay_within_line_limit_and_distinct(self):
        paths = self.address.match_answer("โพธิ์", PROVINCES, Directory().list_geo)
        labels = [self.address.button_label(p) for p in paths]
        self.assertTrue(all(len(label) <= 20 for label in labels))
        self.assertEqual(len(set(labels)), len(labels))


class Flow(Isolated):
    COMPLETE = {"prefix_id": "3", "province_id": "22", "district_id": "289", "subdistrict_id": "2267",
                "zipcode_id": "2257", "house_no": "12", "birthday_be": "10/08/2536", "people_id": "1", "name": "x"}

    def session(self, payload):
        return {"state": "reviewing", "payload": payload}

    def test_required_list_is_the_dms_form_one_and_nothing_else_is_asked(self):
        self.assertEqual(self.ask.missing(self.COMPLETE), [])
        self.assertEqual(self.ask.missing({**self.COMPLETE, "moo": "", "soi": "", "road": ""}), [])
        blank = {k: "" for k in self.COMPLETE}
        self.assertEqual(self.ask.missing(blank), ["prefix_id", "address", "house_no", "birthday_be"])

    def test_complete_draft_shows_the_card_without_a_question(self):
        payload, question = self.ask.begin({"draft": dict(self.COMPLETE), "nonce": "n0"}, "u")
        self.assertIsNone(question)
        self.assertNotIn("ask", payload)

    def test_a_card_without_an_address_is_asked_and_completed_in_the_chat(self):
        d = {**self.COMPLETE, "province_id": "", "district_id": "", "subdistrict_id": "", "zipcode_id": ""}
        payload, question = self.ask.begin({"draft": d, "nonce": "n0", "endpoint_id": "EP"}, "u")
        self.assertEqual(question["text"], "TXT_ASK_ADDRESS")
        self.assertNotIn("quickReply", question)          # first ask: no buttons
        self.assertEqual(payload["nonce"], "n0")          # nonce kept when the caller owns it
        reply = self.ask.answer({"user_id": "u"}, "L", self.session(payload), "ต.โนนเพ็ก อ.พยุห์ จ.ศรีสะเกษ")
        state, written = self.store.written[-1]
        self.assertEqual(state, "reviewing")
        self.assertNotIn("ask", written)
        self.assertEqual(written["draft"]["zipcode_id"], "2257")   # the only postcode of that subdistrict
        self.assertEqual(written["summary"]["address"], "12 ต.โนนเพ็ก อ.พยุห์ จ.ศรีสะเกษ 33230")
        self.assertEqual(reply["type"], "flex")           # the new-customer card

    def test_unmatched_answer_is_asked_again_with_the_edit_button(self):
        d = {**self.COMPLETE, "province_id": ""}
        payload, _ = self.ask.begin({"draft": d, "nonce": "n0"}, "u")
        reply = self.ask.answer({"user_id": "u"}, "L", self.session(payload), "xyz")
        self.assertEqual(reply["text"], "TXT_ADDRESS_NOT_FOUND")
        self.assertEqual([i["action"]["label"] for i in reply["quickReply"]["items"]], ["แก้ไข"])
        self.assertNotEqual(self.store.written[-1][1]["nonce"], "n0")

    def test_ambiguous_address_offers_buttons_and_a_button_settles_it(self):
        d = {**self.COMPLETE, "province_id": "", "zipcode_id": ""}
        payload, _ = self.ask.begin({"draft": d, "nonce": "n0"}, "u")
        reply = self.ask.answer({"user_id": "u"}, "L", self.session(payload), "โพธิ์")
        self.assertEqual(reply["text"], "TXT_PICK_SUBDISTRICT")
        asking = self.store.written[-1][1]
        item = next(i for i in reply["quickReply"]["items"] if "เมืองศรีสะ" in i["action"]["label"])
        data = {k: v[0] for k, v in parse_qs(item["action"]["data"]).items()}
        reply = self.ask.answer({"user_id": "u"}, "L", self.session(asking), data["v"], field=data["f"], nonce=data["nonce"])
        self.assertEqual(reply["text"], "TXT_PICK_ZIPCODE")       # that subdistrict has two postcodes
        self.assertEqual([i["action"]["label"] for i in reply["quickReply"]["items"]], ["33000", "33001"])

    def test_a_one_letter_typo_is_never_settled_without_a_tap(self):
        d = {**self.COMPLETE, "province_id": "", "district_id": "", "subdistrict_id": "", "zipcode_id": ""}
        payload, _ = self.ask.begin({"draft": d, "nonce": "n0"}, "u")
        reply = self.ask.answer({"user_id": "u"}, "L", self.session(payload), "ต.โนนเพ็ด อ.พยุห์")
        self.assertEqual(reply["text"], "TXT_PICK_SUBDISTRICT")
        self.assertEqual([i["action"]["label"] for i in reply["quickReply"]["items"]], ["ต.โนนเพ็ก อ.พยุห์"])
        self.assertEqual(self.store.written[-1][1]["draft"]["subdistrict_id"], "")   # not settled by the typo
        item = reply["quickReply"]["items"][0]
        data = {k: v[0] for k, v in parse_qs(item["action"]["data"]).items()}
        reply = self.ask.answer({"user_id": "u"}, "L", self.session(self.store.written[-1][1]), data["v"],
                                field=data["f"], nonce=data["nonce"])
        self.assertEqual(self.store.written[-1][1]["draft"]["subdistrict_id"], "2267")
        self.assertEqual(reply["type"], "flex")

    def test_order_and_every_field_kind(self):
        blank = {**self.COMPLETE, "prefix_id": "", "house_no": "", "birthday_be": ""}
        payload, question = self.ask.begin({"draft": blank, "nonce": "n0"}, "u")
        self.assertEqual(question["text"], "TXT_ASK_PREFIX")
        self.assertEqual([i["action"]["label"] for i in question["quickReply"]["items"]][:3], ["นาย", "นาง", "นางสาว"])
        reply = self.ask.answer({"user_id": "u"}, "L", self.session(payload), "นาย")
        self.assertEqual(reply["text"], "TXT_ASK_HOUSE_NO")
        reply = self.ask.answer({"user_id": "u"}, "L", self.session(self.store.written[-1][1]), "99/1")
        self.assertEqual(reply["text"], "TXT_ASK_BIRTHDAY")
        reply = self.ask.answer({"user_id": "u"}, "L", self.session(self.store.written[-1][1]), "31/02/2536")
        self.assertEqual(reply["text"], "TXT_BIRTHDAY_AGAIN")
        reply = self.ask.answer({"user_id": "u"}, "L", self.session(self.store.written[-1][1]), "10 ส.ค. 2536")
        final = self.store.written[-1][1]["draft"]
        self.assertEqual((final["prefix_id"], final["house_no"], final["birthday_be"]), ("3", "99/1", "10/08/2536"))
        self.assertEqual(reply["type"], "flex")

    def test_stale_button_is_expired_and_writes_nothing(self):
        payload, question = self.ask.begin({"draft": {**self.COMPLETE, "prefix_id": ""}, "nonce": "n0"}, "u")
        before = len(self.store.written)
        reply = self.ask.answer({"user_id": "u"}, "L", self.session(payload), "3", field="prefix_id", nonce="old")
        self.assertEqual(reply["text"], "TXT_EXPIRED")
        self.assertEqual(len(self.store.written), before)

    def test_a_snapshot_that_cannot_be_read_still_sends_the_card(self):
        def broken(payload, user_id):
            raise RuntimeError("snapshot pending")
        self.ask._directory = broken
        payload, question = self.ask.begin({"draft": {**self.COMPLETE, "house_no": ""}, "nonce": "n0"}, "u")
        self.assertIsNone(question)
        self.assertNotIn("ask", payload)
        reply = self.ask.answer({"user_id": "u"}, "L", self.session({"draft": {}, "ask": {"field": "house_no"}, "nonce": "n"}), "1")
        self.assertEqual(reply["text"], "TXT_LOOKUP_FAIL")

    def test_a_subdistrict_without_postcodes_is_not_asked_to_pick_one(self):
        TREE[("subdistricts", "100")].append(["5002", "ไม่มีรหัส"])
        self.addCleanup(TREE[("subdistricts", "100")].pop)
        d = {**self.COMPLETE, "province_id": "12", "district_id": "100", "subdistrict_id": "5002", "zipcode_id": ""}
        payload, question = self.ask.begin({"draft": d, "nonce": "n0"}, "u")
        self.assertEqual(question["type"], "flex")

    def test_not_asking_is_left_to_the_other_routes(self):
        self.assertIsNone(self.ask.answer({"user_id": "u"}, "L", self.session({"draft": {}}), "x"))
        self.assertFalse(self.ask.asking({"state": "collecting", "payload": {"ask": {"field": "house_no"}}}))


if __name__ == "__main__":
    unittest.main()
