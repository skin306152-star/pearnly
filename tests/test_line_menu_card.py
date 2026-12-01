"""LINE 聊天里的菜单卡与菜单词（`pearnly_core.line_ui.menu_card`，多产品共用；用户 2026-12-01「和 dms 一样的那种」）。

纯函数，不连库不出网。另核 ERP、Cowork 的菜单卡都经它出、各自只声明项（ADR-009），不再各写一份菜单词表；
版式与 DMS `menu/menu_cards.py` 同款（DMS 迁到共用件是后续小项）。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.line_ui import menu_card  # noqa: E402

ACTION = {"type": "postback", "data": "a=mode:purchase", "displayText": "Buy", "label": "Buy"}


class MenuWords(unittest.TestCase):
    def test_whole_words_in_every_phone_language(self):
        for word in ("เมนู", " เมนู ", "menu", "MENU", "Menu", "菜单", "菜單", "選單", "メニュー"):
            self.assertTrue(menu_card.is_menu_word(word), word)

    def test_short_thai_typos_like_dms(self):
        for word in ("เมน", "เมนB", "เมนูู"):
            self.assertTrue(menu_card.is_menu_word(word), word)

    def test_answers_names_and_other_commands_are_not_menu_words(self):
        # 答题时打的名称、关键字，方向词、DMS 的重来词都不能被吃成菜单
        for word in ("", "เมนูอาหาร ร้านดี", "เมนูของร้าน", "menus", "main menu", "菜单栏", "1", "ซื้อ", "ขาย",
                     "เริ่มใหม่", "restart", "สวัสดี", "hello", "เม"):
            self.assertFalse(menu_card.is_menu_word(word), word)


class Card(unittest.TestCase):
    def row(self, **extra):
        return menu_card.item(icon_url="https://t.example/i.png?v=1", theme=menu_card.THEME_GREEN, title="Buy",
                              action=ACTION, **extra)

    def test_title_only_row_is_one_tappable_line_with_icon_and_arrow(self):
        row = self.row()
        self.assertEqual(row["action"], ACTION)
        disc, texts, arrow = row["contents"]
        self.assertEqual(disc["contents"][0]["url"], "https://t.example/i.png?v=1")
        self.assertEqual(disc["backgroundColor"], menu_card.THEME_GREEN["soft"])
        self.assertEqual([text["text"] for text in texts["contents"]], ["Buy"])
        self.assertEqual((arrow["text"], arrow["color"]), ("›", menu_card.THEME_GREEN["accent"]))
        self.assertEqual(row["borderColor"], menu_card.THEME_GREEN["border"])

    def test_description_and_number_are_drawn_only_when_given(self):
        row = self.row(desc="Receive documents", num="1")
        disc, number, texts, _arrow = row["contents"]
        self.assertEqual(number["text"], "1")
        self.assertEqual([text["text"] for text in texts["contents"]], ["Buy", "Receive documents"])

    def test_a_row_without_action_has_no_arrow(self):
        row = menu_card.item(icon_url="u", theme=menu_card.THEME_BLUE, title="x", action=None)
        self.assertNotIn("action", row)
        self.assertEqual(len(row["contents"]), 2)

    def test_card_is_one_flex_bubble_with_head_separator_rows_and_optional_hint(self):
        rows = [self.row(), self.row()]
        card = menu_card.card(alt_text="ERP menu", title="Choose what to record", items=rows)
        self.assertEqual((card["type"], card["altText"], card["contents"]["type"]), ("flex", "ERP menu", "bubble"))
        head, separator, *items = card["contents"]["body"]["contents"]
        self.assertEqual(separator["type"], "separator")
        self.assertEqual(items, rows)
        self.assertEqual([text["text"] for text in head["contents"][0]["contents"]], ["Choose what to record"])
        with_hint = menu_card.card(alt_text="a", title="t", subtitle="s", hint="Type menu", items=rows,
                                   head_icon_url="https://t.example/h.png")
        head, *_rest, hint = with_hint["contents"]["body"]["contents"]
        self.assertEqual(hint["text"], "Type menu")
        self.assertEqual(head["contents"][0]["contents"][0]["url"], "https://t.example/h.png")
        self.assertEqual([text["text"] for text in head["contents"][1]["contents"]], ["t", "s"])

    def test_alt_text_fits_line(self):
        card = menu_card.card(alt_text="x" * 500, title="t", items=[])
        self.assertEqual(len(card["altText"]), menu_card.ALT_TEXT_MAX)


class Callers(unittest.TestCase):
    """ERP、Cowork 只声明项，菜单词与版式都经共用件；不再各自留一份菜单词表。"""

    def test_products_use_the_shared_card_and_words(self):
        for path in ("apps/pearnly_erp_portal/pearnly_erp_portal/integrations/handlers.py",
                     "apps/pearnly_cowork/pearnly_cowork/line/handlers.py"):
            source = (ROOT / path).read_text(encoding="utf-8")
            self.assertIn("menu_card.is_menu_word(text)", source, path)
            self.assertNotIn("MENU_WORDS", source, path)
        for path in ("apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_chat_menu.py",
                     "apps/pearnly_cowork/pearnly_cowork/line/chat_menu.py"):
            source = (ROOT / path).read_text(encoding="utf-8")
            self.assertIn("menu_card.card(", source, path)
            self.assertIn(".wanted_variant(user)", source, path)  # 项与判据同富菜单
            self.assertIn('.payload(variant, ', source, path)     # 动作取自富菜单那一格
        for path in ("apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_flow.py",
                     "apps/pearnly_cowork/pearnly_cowork/line/flow.py"):
            self.assertNotIn("MENU_WORDS", (ROOT / path).read_text(encoding="utf-8"), path)

    def test_card_icons_exist_for_every_rich_menu_function(self):
        for app, names in (("pearnly_erp_portal", ("purchase", "sales", "stocktake", "collection")),
                           ("pearnly_cowork", ("intake", "stocktake", "work"))):
            for name in names:
                icon = ROOT / "apps" / app / app / "public/images/line-menu/card" / f"{name}.png"
                self.assertTrue(icon.is_file(), icon)


if __name__ == "__main__":
    unittest.main(verbosity=2)
