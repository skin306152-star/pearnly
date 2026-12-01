"""LINE 聊天里的菜单卡与菜单词（`pearnly_core.line_ui.menu_card`，多产品共用；用户 2026-12-01「和 dms 一样的那种」）。

纯函数，不连库不出网。另核 ERP、Cowork 的菜单卡都经它出、项与文字和底部富菜单只有一份声明（ADR-009；用户 12-01「副菜单和卡片菜单要同步更新」）；
版式与 DMS `menu/menu_cards.py` 同款（DMS 迁到共用件是后续小项）。
"""
import ast
import csv
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
sys.path.insert(0, str(ROOT / "scripts"))

import line_menu_text  # noqa: E402
from pearnly_core.line_ui import menu_card  # noqa: E402

ACTION = {"type": "postback", "data": "a=mode:purchase", "displayText": "Buy", "label": "Buy"}


class MenuWords(unittest.TestCase):
    def test_whole_words_in_every_phone_language(self):
        for word in ("เมนู", " เมนู ", "menu", "MENU", "Menu", "菜单", "菜單", "選單", "メニュー"):
            self.assertTrue(menu_card.is_menu_word(word), word)

    def test_answers_names_typos_and_other_commands_are_not_menu_words(self):
        # 菜单词排在答题之前判：答题时打的名称、关键字（客户「เมนา」）、方向词、DMS 的重来词都不能被吃成菜单。
        # 打错的「เมน」不在这里认，交给兜底（认不出的话回菜单卡），见 ERP / Cowork 的测试
        for word in ("", "เมนูอาหาร ร้านดี", "เมนูของร้าน", "เมนา", "เมน", "เมนB", "menus", "main menu", "菜单栏", "1", "ซื้อ",
                     "ขาย", "เริ่มใหม่", "restart", "สวัสดี", "hello", "เม"):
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


PRODUCTS = {
    # 产品: (App, 富菜单模块, 菜单卡模块, 格子渲染脚本)
    "erp": ("pearnly_erp_portal", "integrations/line_menu.py", "integrations/line_chat_menu.py", "scripts/render-line-menu-tiles.py"),
    "cowork": ("pearnly_cowork", "line/menu.py", "line/chat_menu.py", "scripts/render-cowork-line-menu-tiles.py"),
}


def _assigned_names(path):
    return {target.id for node in ast.parse(path.read_text(encoding="utf-8")).body if isinstance(node, ast.Assign)
            for target in node.targets if isinstance(target, ast.Name)}


def _literal(path, name):
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value) if not isinstance(node.value, ast.Dict) or name != "THEMES" else \
                [key.value for key in node.value.keys]
    raise AssertionError(f"{path} has no {name}")


class RichMenuAndCardStayInStep(unittest.TestCase):
    """用户 2026-12-01：「以后副菜单和卡片菜单要同步更新」。富菜单（副菜单）与聊天菜单卡只有一份声明：富菜单模块的
    FUNCTIONS（哪些格、顺序）+ TEXT（标题、说明词条）+ wanted_variant（按权限显示哪些）。格子图由渲染脚本按 TEXT 画并记下画了什么
    （tiles/text.json），卡片在运行时读同一份 TEXT、取同一格的动作。只改一边（只改词条没重画格子、卡片另写一套项或文字、加了格没画图）就红。"""

    def test_one_declaration_lists_the_cells_and_their_wording(self):
        for product, (app, menu, _card, _render) in PRODUCTS.items():
            functions, text = line_menu_text.declared(ROOT / "apps" / app / app / menu)
            self.assertEqual(set(text), set(functions), product)
            words = line_menu_text.glossary(ROOT / "apps" / app / app / "i18n/messages.tsv")
            for title, subtitle in text.values():
                for msgid in (title, subtitle):
                    self.assertTrue(all((words.get(msgid) or {}).get(lang) for lang in line_menu_text.LANGS),
                                    f"{product}: {msgid!r} needs all four languages in messages.tsv")

    def test_the_tiles_were_drawn_from_the_current_declaration_and_glossary(self):
        for product, (app, menu, _card, _render) in PRODUCTS.items():
            base = ROOT / "apps" / app / app
            functions, text = line_menu_text.declared(base / menu)
            tiles = base / "public/images/line-menu/tiles"
            manifest = json.loads((tiles / line_menu_text.MANIFEST).read_text(encoding="utf-8"))
            expected = line_menu_text.wording(text, line_menu_text.glossary(base / "i18n/messages.tsv"))
            self.assertEqual(manifest["wording"], expected, f"{product}: wording changed but the rich-menu tiles were not "
                                                            f"re-rendered (run the tile script, see its docstring)")
            # 卡片运行时 `_()` 读的是生成的翻译包：同一 msgid 的译文必须与格子图上画的一样
            for lang in ("th", "zh", "ja"):
                with open(base / f"translations/{lang}.csv", encoding="utf-8") as handle:
                    packed = {row[0]: row[1] for row in csv.reader(handle) if len(row) >= 2}
                for name, (title, subtitle) in text.items():
                    self.assertEqual([packed.get(title), packed.get(subtitle)], expected[name][lang], (product, name, lang))
            self.assertEqual(manifest["tiles"], line_menu_text.tile_hashes(tiles, functions),
                             f"{product}: tile images differ from what the tile script drew (re-render, do not edit or revert tiles alone)")
            for name in functions:
                for lang in line_menu_text.LANGS:
                    self.assertTrue((base / "public/images/line-menu/tiles" / f"{name}-{lang}.png").is_file(), (name, lang))
                self.assertTrue((base / "public/images/line-menu/card" / f"{name}.png").is_file(), name)

    def test_the_card_has_no_cells_or_wording_of_its_own(self):
        for product, (app, menu, card, _render) in PRODUCTS.items():
            base = ROOT / "apps" / app / app
            functions, _text = line_menu_text.declared(base / menu)
            path = base / card
            source = path.read_text(encoding="utf-8")
            self.assertFalse({"FUNCTIONS", "TEXT", "LABELS", "ITEMS"} & _assigned_names(path), f"{product}: card declares its own cells")
            module = pathlib.Path(menu).stem
            for needle in (f"{module}.wanted_variant(user)", f"{module}.payload(variant", f"{module}.FUNCTIONS",
                           f"{module}.TEXT[name][0]", f"{module}.TEXT[name][1]", "menu_card.card("):
                self.assertIn(needle, source, f"{product}: {needle}")
            self.assertEqual(set(_literal(path, "THEMES")), set(functions), f"{product}: a colour for every cell")

    def test_the_tile_renderers_read_the_declaration(self):
        for product, (app, menu, _card, render) in PRODUCTS.items():
            functions, _text = line_menu_text.declared(ROOT / "apps" / app / app / menu)
            source = (ROOT / render).read_text(encoding="utf-8")
            self.assertIn(f'line_menu_text.declared(ROOT / "{menu}")', source, product)
            self.assertIn("line_menu_text.write_manifest(", source, product)
            style = "STYLE" if product == "erp" else "CELLS"
            self.assertEqual(set(_literal(ROOT / render, style)), set(functions), product)


class Callers(unittest.TestCase):
    """ERP、Cowork 的菜单词与版式都经共用件，不再各自留一份菜单词表，也不再有「文字 + 快捷回复」的菜单回法。"""

    def test_products_use_the_shared_card_and_words(self):
        for path in ("apps/pearnly_erp_portal/pearnly_erp_portal/integrations/handlers.py",
                     "apps/pearnly_cowork/pearnly_cowork/line/handlers.py"):
            source = (ROOT / path).read_text(encoding="utf-8")
            self.assertIn("menu_card.is_menu_word(text)", source, path)
            self.assertNotIn("MENU_WORDS", source, path)
        for path in ("apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_flow.py",
                     "apps/pearnly_cowork/pearnly_cowork/line/flow.py"):
            source = (ROOT / path).read_text(encoding="utf-8")
            self.assertNotIn("MENU_WORDS", source, path)
            self.assertNotIn('"Choose what to', source, path)  # 菜单的问话 + 快捷回复按钮那一版已删（12-01）


if __name__ == "__main__":
    unittest.main(verbosity=2)
