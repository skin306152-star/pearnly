"""以前换账套时 ERP 物料档被改写成另一件，品名记忆还指着它：同名的票不能不出题就认成另一件（12-30 D-271）。

走真的品名记忆（`products.line_memory`）、真的修改记录判法（`products.rewritten`）、真的写账准备，不连库（替身同
`test_erp_express_direct`）。收单那一头在应用自带的 `express/test_book_match.py`、`test_operator_intake.py`，网页物料栏在
`test-entry-choice-ask.cjs`，整笔提交到写账准备在 `test_erp_item_rewritten_submit.py`。
"""
import json
import unittest
from unittest import mock

import test_erp_express_direct as base
import test_erp_item_codes_by_book as books
from test_erp_express_direct import COMPANY, facts, fake, frappe

from pearnly_erp_portal.products import line_memory, line_rules, rewritten

CO = COMPANY["name"]
NUT, ERASER, TAPE, NICKNAME = "น็อตทดสอบ CA2003", "ยางลบทดสอบ PK24B", "เทปทดสอบ TP9", "ชื่อที่ร้านเรียก"
PARTY, OTHER = ({"party_tax": base.SUPPLIER, "party_name": "ACME"}, {"party_tax": base.OWN_TAX, "party_name": "OTHER"})
LONG_AGO, SWITCHED, BEFORE, UPGRADED, AFTER = ("2026-10-01 09:00:00", "2026-12-10 09:00:00", "2026-12-20 09:00:00", "2026-12-30 20:00:00",
                                               "2026-12-31 09:00:00")
PRODUCT, MEMORY = "ERP Product", line_memory.MEMORY


class Base(books.Books, base.Base):
    """旧的那本 PN1 是螺母；换到现用这本以后 PN1 是橡皮，螺母这本里没有。旧版因此把 PRD-OLD 从螺母改写成橡皮，之后又照旧记忆自动带出过。"""

    def setUp(self):
        super().setUp()
        self.two_books()
        self.masters(self.here, **{**books.HERE, "products": [{"code": "PN1", "name": NUT, "kind": "stock", "unit": "ชิ้น"}]})
        self.masters(self.there, **{**books.THERE, "products": [{"code": "PN1", "name": ERASER, "kind": "stock", "unit": "ชิ้น"}]})
        fake.STATE.db.table(PRODUCT).clear()
        self.product("PRD-OLD", ERASER, "PN1", express_stock=1, unit="ชิ้น", base_unit="ชิ้น")
        fake.STATE.db.table("Patch Log")["P1"] = {"name": "P1", "patch": rewritten.STOPPED_BY, "creation": UPGRADED}
        self.renamed("PRD-OLD", NUT, ERASER)
        self.now = AFTER
        real, put = frappe.db.set_value, frappe.get_doc

        def set_value(doctype, name, field, value=None, update_modified=True):
            real(doctype, name, field, value, update_modified)
            if doctype == MEMORY and update_modified:
                fake.STATE.db.table(MEMORY)[name]["modified"] = self.now

        def get_doc(values, name=None, **kw):
            if isinstance(values, dict) and values.get("doctype") == MEMORY:
                row = {**values, "name": line_memory.memory_name(values["company"], values["subject"]), "modified": self.now}
                return mock.Mock(insert=lambda **_kw: fake.STATE.db.table(MEMORY).__setitem__(row["name"], row))
            return put(values, name, **kw)
        for target, name, value in ((frappe.db, "set_value", set_value), (frappe, "get_doc", get_doc)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def renamed(self, product, before, after, when=SWITCHED, data=None):
        rows = fake.STATE.db.table("Version")
        rows[f"V{len(rows)}"] = {"name": f"V{len(rows)}", "ref_doctype": PRODUCT, "docname": product, "creation": when,
                                 "data": data or json.dumps({"changed": [["unit_price", 0, 5], ["product_name", before, after]]}, ensure_ascii=False)}

    def remember(self, description=NUT, product="PRD-OLD", when=BEFORE, direction="purchase", party=PARTY, **more):
        """旧版记下的：``when`` 是最近一次提交的时刻，改写以后还在自动带出、照样刷新。"""
        self.now = when
        self.learn(description, product, direction=direction, party=party, **more)
        self.now = AFTER

    def learn(self, description=NUT, product="PRD-OLD", item_type="goods", direction="purchase", party=PARTY):
        line_memory.learn(CO, direction, party["party_tax"], party["party_name"], [{"description": description, "product": product, "item_type": item_type}],
                          "DOC-1")

    def suggest(self, description=NUT, direction="purchase", party=PARTY, **line):
        return line_memory.suggest({"description": description, "qty": 1, "unit": "ชิ้น", **line}, company=CO, direction=direction, **party)

    def asked(self, *args, **how):
        found = self.suggest(*args, **how)
        self.assertEqual((found["product"], found["decided"]), (None, False), found)
        return found

    def kept(self, *args, product="PRD-OLD", **how):
        found = self.suggest(*args, **how)
        self.assertEqual((found["product"], found["decided"]), (product, True), found)


class Asked(Base):
    def test_the_ticket_is_not_taken_for_the_other_item(self):
        for direction in ("purchase", "sales"):
            with self.subTest(direction=direction):
                self.remember(direction=direction)
                self.asked(direction=direction)

    def test_the_same_with_one_book_with_mrerp_or_with_no_ledger(self):
        """判法不看账套：旧的那本撤掉了只剩一本、改接 MR.ERP、断开了，一样。"""
        self.remember()
        self.computer([base.book(path=books.OTHER, uid="vsn:9/9")])
        self.asked()
        for values in ({"express_enabled": 0}, {"express_enabled": 0, "mrerp_enabled": 1}):
            fake.STATE.db.table("ERP Company")[CO] = {**COMPANY, **values}
            self.asked()

    def test_a_name_only_the_shop_uses(self):
        """店里的叫法原来对着螺母，哪本账套里都没有这个名称。"""
        self.remember(NICKNAME)
        self.asked(NICKNAME)

    def test_switched_twice(self):
        """又换了一本，再改写成第三件；改回原来那件的，名称对得上就不问。"""
        self.renamed("PRD-OLD", ERASER, TAPE, BEFORE)
        fake.STATE.db.table(PRODUCT)["PRD-OLD"]["product_name"] = TAPE
        self.remember()
        self.asked()
        fake.STATE.db.table(PRODUCT)["PRD-OLD"]["product_name"] = NUT
        self.kept()

    def test_a_party_the_old_version_passed_the_wrong_answer_on_to(self):
        """旧版照「各家一致」自动带给新对方，那条记忆是改写以后才建的：不能因为建得晚就算数。"""
        self.remember(party=OTHER)
        self.asked(party=OTHER)
        self.asked(party={"party_tax": "", "party_name": "ร้านใหม่"})   # 没记过的对方，照各家一致

    def test_a_record_only_line_kept_on_that_item(self):
        self.remember(item_type="service")
        self.asked()

    def test_the_item_pointed_at_is_never_the_one_that_changed(self):
        self.remember()
        fake.STATE.db.table(PRODUCT)["PRD-OLD"]["code"] = "PN1"
        found = self.asked(code="PN1")   # 票面编码正好指着被改写的那件
        self.assertEqual((found["namesake"], found["was"]), ("", "PRD-OLD"))   # 不推荐，但照样可以选
        self.product("PRD-NEW", NUT, "PN2", express_stock=1)
        self.assertEqual(self.asked(code="PN1")["namesake"], "PRD-NEW")

    def test_a_web_form_gets_the_line_open(self):
        self.remember()
        lines = [{"description": NUT, "qty": 1, "unit": "ชิ้น"}, {"description": ""}, {"description": "ของใหม่", "qty": 1}]
        found = line_memory.fill(lines, company=CO, direction="purchase", **PARTY)
        self.assertEqual((lines[0].get("product"), lines[0][line_memory.PICK], found[1]), (None, 1, None))
        self.assertNotIn(line_memory.PICK, lines[2])   # 没见过的品名照旧：新建
        record_only = [{"description": NUT, "item_type": "service"}]
        line_memory.fill(record_only, company=CO, direction="purchase", **PARTY)
        self.assertEqual((record_only[0].get("product"), record_only[0].get(line_memory.PICK)), (None, None))   # 只记账的不带物料也能交，不必选
        with self.assertRaises(frappe.ValidationError):
            line_memory.require_picked(lines)   # 没有地方问的调用方：不替人认

    def test_a_document_opened_again_leaves_that_line_open(self):
        def opened(created):
            doc = {"creation": created, "lines": [
                {"description": NUT, "product": "PRD-OLD", "code": "PN1", "barcode": "885"}, {"description": ERASER, "product": "PRD-OLD", "code": "PN1"},
                {"description": NUT, "product": None, "code": "PRINTED"}]}
            line_memory.mark_doubtful(doc)
            return doc["lines"]
        lines = opened(BEFORE)
        self.assertEqual([line.get(line_memory.PICK) for line in lines], [1, None, None])
        # 编码、条码也是橡皮的：留着的话手打原名提交又按它认回去；别的行不动
        self.assertEqual([(line.get("code"), line.get("barcode")) for line in lines], [(None, None), ("PN1", None), ("PRINTED", None)])
        self.assertNotIn(line_memory.PICK, opened(AFTER)[0])   # 新版里建的单，挂着的就是人选过的


class AskedOnce(Base):
    def test_a_person_s_answer_counts_from_then_on(self):
        self.product("PRD-NEW", NUT, "PN2", express_stock=1)
        for product in ("PRD-OLD", "PRD-NEW"):   # 有意选橡皮、选回螺母
            with self.subTest(product=product):
                self.remember()
                self.asked()
                self.learn(product=product)
                for _ticket in range(3):
                    self.kept(product=product)
                self.kept(party={"party_tax": "", "party_name": "ร้านใหม่"}, product=product)   # 没记过的对方跟着已答过的

    def test_another_party_s_answer_does_not_speak_for_this_one(self):
        self.remember()
        self.learn(party=OTHER)
        self.kept(party=OTHER)
        self.asked()

    def test_the_answer_is_for_that_item(self):
        """另一家答过的是别的物料：各家不一致，不套。"""
        self.product("PRD-NEW", NUT, "PN2", express_stock=1)
        self.remember()
        self.learn(party=OTHER, product="PRD-NEW")
        self.asked()

    def test_an_answer_naming_another_item_does_not_settle_this_one(self):
        """「各家一致」只看前 20 家：排在后面那家答的是别的物料，不能当成这一件答过。"""
        self.product("PRD-NEW", NUT, "PN2", express_stock=1)
        for n in range(20):
            self.remember(party={"party_tax": "", "party_name": f"ร้าน {n}"})
        for row in fake.STATE.db.table(MEMORY).values():
            row["creation"] = LONG_AGO
        self.learn(party=OTHER, product="PRD-NEW")
        for row in fake.STATE.db.table(MEMORY).values():
            row.setdefault("creation", AFTER)
        self.asked(party={"party_tax": "", "party_name": "ร้านใหม่"})

    def refused(self, lines, *documents):
        with self.assertRaises(frappe.ValidationError):
            line_memory.require_picked(lines, *documents)

    def test_a_document_is_only_taken_when_a_person_picked_the_item(self):
        """提交那一刻的关：可疑的物料没有人选过的记号就不收。所以新版里记下的都作数、提交的单写账时不用再核。"""
        line = lambda **more: {"description": NUT, "product": "PRD-OLD", **more}  # noqa: E731
        self.refused([line()])
        self.refused([line(item_chosen=0)])
        picked = [line(item_chosen=1), {"description": ERASER, "product": "PRD-OLD"}, {"description": NUT, "product": None}]
        line_memory.require_picked(picked)
        self.assertNotIn(line_memory.CHOSEN, picked[0])
        old, new = ({"creation": when, "lines": [line()]} for when in (BEFORE, AFTER))
        self.refused([line()], old)            # 「修改」旧单、旧草稿原样交回
        line_memory.require_picked([line()], new, None)   # 新版里建的单，原来挂着的就是人选过的
        self.learn(product="PRD-OLD")   # 上新版以后有人就这个叫法选过它：下一张不再问，提交也照收（审查 12-30：原来每张都拒）
        line_memory.require_picked([line()], company=CO, direction="purchase")
        self.refused([line()])
        fake.STATE.db.table("Version").clear()
        line_memory.require_picked([line()])   # 没改过名的不管

class LeftAlone(Base):
    def test_no_rename_on_record(self):
        for case in ("none", "unreadable", "only spaces", "another item", "after the upgrade"):
            with self.subTest(case=case):
                fake.STATE.db.table("Version").clear()
                if case == "unreadable":
                    self.renamed("PRD-OLD", "", "", data='{"changed": [["product_name"')
                elif case == "only spaces":
                    self.renamed("PRD-OLD", "ยางลบทดสอบ  PK24B", ERASER)
                elif case == "another item":
                    self.renamed("PRD-X", NUT, ERASER)
                elif case == "after the upgrade":
                    self.renamed("PRD-OLD", NUT, ERASER, AFTER)   # 新版只在同一件改名时才改
                self.remember(NICKNAME)
                self.kept(NICKNAME)

    def test_the_item_carries_the_printed_name(self):
        self.remember(ERASER)
        self.kept(ERASER)

    def test_an_item_made_in_the_erp(self):
        fake.STATE.db.table(PRODUCT)["PRD-OLD"]["express_company"] = None
        self.remember()
        self.kept()

    def test_a_service_remembered_without_an_item(self):
        self.remember(product=None, item_type="service")
        self.assertEqual((self.suggest()["item_type"], self.suggest()["decided"]), ("service", True))

    def test_a_site_that_never_ran_the_old_version(self):
        """新装的站点安装时就记下全部迁移，改名都在那之后；连这条记录都没有的，也不问。"""
        self.remember()
        fake.STATE.db.table("Patch Log")["P1"]["creation"] = LONG_AGO
        self.kept()
        fake.STATE.db.table("Patch Log").clear()
        self.kept()

    def test_what_a_person_put_on_the_line_stays(self):
        self.remember()
        found = line_memory.suggest({"description": NUT, "product": "PRD-OLD"}, company=CO, direction="purchase", **PARTY)
        self.assertEqual((found["product"], found["source"]), ("PRD-OLD", line_rules.USER))


class Cost(Base):
    def looked_up(self, lines):
        asked = []
        real, one = frappe.get_all, frappe.db.get_value
        with mock.patch.object(frappe, "get_all", side_effect=lambda doctype, *a, **k: asked.append(doctype) or real(doctype, *a, **k)), \
                mock.patch.object(frappe.db, "get_value", side_effect=lambda doctype, *a, **k: asked.append(doctype) or one(doctype, *a, **k)), \
                mock.patch.object(facts, "_load", side_effect=AssertionError("read an account set")):
            found = line_memory.fill(lines, company=CO, direction="purchase", **PARTY)
        return found, asked

    def test_a_long_ticket_looks_up_the_items_and_the_renames_once(self):
        lines = [{"description": f"{NUT} {n}", "qty": 1} for n in range(60)]
        for n, line in enumerate(lines):
            self.product(f"P{n}", f"{ERASER} {n}", f"C{n}")
            self.renamed(f"P{n}", line["description"], f"{ERASER} {n}")
            self.remember(line["description"], f"P{n}")
        found, asked = self.looked_up(lines)
        self.assertEqual({row["decided"] for row in found}, {False})
        self.assertEqual((asked.count("Version"), asked.count("Patch Log")), (1, 1))

    def test_names_that_match_look_up_no_renames(self):
        self.remember(ERASER)
        _found, asked = self.looked_up([{"description": ERASER, "qty": 1}])
        self.assertNotIn("Version", asked)

    def test_looking_writes_nothing(self):
        self.remember()
        kept = lambda: {table: rows for table, rows in fake.STATE.db.snapshot().items() if rows}  # noqa: E731
        before = kept()
        self.asked()
        self.assertEqual(kept(), before)


class WithoutThis(Base):
    """照旧认成橡皮的票，写账前的编码核对（D-257 `book_codes.settle`）兜不兜得住。"""

    def test_into_the_book_in_use_it_is_written_as_the_other_item(self):
        result = self.into(self.there, self.ticket(said=NUT, name=ERASER, code="PN1", loccod="01", unit="ชิ้น"))
        self.assertEqual((result.get("hold"), result["payload"]["items"][0]["code"]), (None, "PN1"), result)   # 这本里 PN1 是橡皮：兜不住

    def test_into_the_original_book_it_comes_out_right(self):
        result = self.into(self.here, self.ticket(said=NUT, name=ERASER, code="PN1", loccod="01", unit="ชิ้น"))
        self.assertEqual((result.get("hold"), result["payload"]["items"][0]["code"]), (None, "PN1"), result)   # 这本里 PN1 正是螺母


if __name__ == "__main__":
    unittest.main()
