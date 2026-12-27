"""Zero-I/O checks for DMS LINE menu item 6 「คู่มือ」 (tutorial videos, customer Korn 2026-10; since 12-01 the
three products share one flow: feature categories -> numbered videos -> open YouTube, `pearnly_core.line_ui.tutorials`).

Loads the real menu, card, output and rich-menu modules over small stand-ins for Frappe,
the LINE transport and the session store. Nothing sends LINE messages or touches a Site.
"""
from __future__ import annotations

import csv
import importlib
import json
from pathlib import Path
import sys
import types
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps/pearnly_dms/pearnly_dms"
sys.path.insert(0, str(ROOT / "apps/pearnly_dms"))

YOUTUBE = "https://youtu.be/Exx-jFaG9KY"


def catalog(*categories):
    return {"version": 1, "categories": [
        {"cell": cell, "topics": [{"code": code, "title": {lang: f"{lang} {code}" for lang in ("th", "zh", "en", "ja")},
                                   "youtube": url} for code, url in topics]} for cell, topics in categories]}


def data(postback_data):
    return {key: values[0] for key, values in parse_qs(postback_data).items()}


class Isolated(unittest.TestCase):
    """Fresh copies of the Pearnly modules over stand-ins; LINE output is recorded."""

    def setUp(self):
        guard = patch.dict(sys.modules)
        guard.start()
        self.addCleanup(guard.stop)
        for name in list(sys.modules):
            if name in ("frappe", "requests") or name.startswith(("frappe.", "pearnly_core", "pearnly_dms")):
                del sys.modules[name]
        self.conf = {}
        self.frappe = self.stub("frappe", _=lambda text: text, conf=self.conf, flags={},
                                local=types.SimpleNamespace(site="lab.localhost", lang="th"))
        self.frappe.utils = self.stub("frappe.utils", get_url=lambda: "https://tenant.example.test")
        self.stub("requests")
        self.stub("pearnly_core", __path__=[str(ROOT / "apps/pearnly_core/pearnly_core")])  # 共用件（line_ui）用真的
        self.replies, self.pushes = [], []
        self.stub("pearnly_core.line",
                  reply=lambda token, msgs: self.replies.append((token, msgs)) or True,
                  push=lambda to, msgs, **kw: self.pushes.append((to, msgs)) or True,
                  reply_or_push=lambda to, msgs, token="", **kw: self.replies.append((token, msgs)) or True,
                  liff_id=lambda: "")

        @contextmanager
        def line_language(line_user_id="", *, language=None):
            yield language or "th"

        self.stub("pearnly_dms.i18n", t=lambda key, lang=None, **kw: key, line_lang=lambda: "th",
                  LANGUAGES=("th", "en", "zh", "ja"), line_language=line_language)
        self.cards = importlib.import_module("pearnly_dms.line.cards")

    def stub(self, name, **attrs):
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        sys.modules[name] = module
        parent, _, child = name.rpartition(".")
        if parent in sys.modules:
            setattr(sys.modules[parent], child, module)
        return module


class MenuCardTests(Isolated):
    def card_rows(self, **kwargs):
        menu_cards = importlib.import_module("pearnly_dms.menu.menu_cards")
        body = menu_cards.menu_card(**kwargs)["contents"]["body"]["contents"]
        return [row for row in body if row.get("type") == "box" and "action" in row]

    def test_text_menu_gains_row_six_for_everyone(self):
        for can_query in (False, True):
            rows = self.card_rows(can_query=can_query)
            last = rows[-1]
            self.assertEqual(data(last["action"]["data"]), {"action": "menu_manual"})
            texts = [part.get("text") for part in last["contents"] if part.get("type") == "text"]
            self.assertIn("6", texts)
            title = last["contents"][2]["contents"][0]["text"]
            self.assertEqual(title, "dms.card.rich.manual.title")
        self.assertEqual(len(self.card_rows(can_query=True)), 4)  # 1, 2, 5, 6 (3/4 need LIFF)

    def test_every_row_reads_the_rich_menu_subtitle(self):
        """12-10 走查 F1：卡片说明小字与底部六宫格那一格同一个词条（`dms.card.rich.<格>.sub`，富菜单图按它画），不另放一份。"""
        self.conf["pearnly_dms_liff_id"] = "1234-abcd"
        with patch("pearnly_dms.menu.menu_cards.account_action", lambda kind, title: {"type": "uri", "uri": "x"}):
            rows = self.card_rows(can_query=True)
        cells = ("customer", "booking", "portal", "credentials", "query", "manual")
        subs = [row["contents"][2]["contents"][1]["text"] for row in rows]
        self.assertEqual(subs, [f"dms.card.rich.{cell}.sub" for cell in cells])
        # 12-12 用户同意：标题也读六宫格那一格（泰文订车、修改账号密码两项原来与富菜单不同）
        titles = [row["contents"][2]["contents"][0]["text"] for row in rows]
        self.assertEqual(titles, [f"dms.card.rich.{cell}.title" for cell in cells])
        with open(APP / "i18n/messages.tsv", encoding="utf-8") as handle:
            keys = {row[4] for row in csv.reader(handle, delimiter="\t", quoting=csv.QUOTE_NONE) if len(row) >= 5}
        self.assertFalse({key for key in keys if key.startswith("dms.card.TXT_MENU_D")})  # 旧的长说明已删，不会被改回

    def test_row_six_uses_its_shipped_icon(self):
        icon = self.card_rows()[-1]["contents"][0]["contents"][0]
        self.assertEqual(icon["type"], "image")
        self.assertTrue(icon["url"].endswith("/menu-6.png?v=1"))
        art = Path(__file__).resolve().parents[1] / "apps/pearnly_dms/pearnly_dms/public/images/menu"
        self.assertTrue((art / "menu-6.png").is_file())


class ManualTests(Isolated):
    def setUp(self):
        super().setUp()
        self.manual = importlib.import_module("pearnly_dms.menu.manual")

    def menu(self):
        return {"type": "flex", "altText": "main menu"}

    def opened(self, cat, cell=""):
        tutorials = importlib.import_module("pearnly_core.line_ui.tutorials")
        with patch.object(tutorials, "load", return_value=cat) as load:
            self.manual.open_manual("tok", self.menu, cell)
        self.assertEqual(load.call_args.args, ("dms",))
        self.assertEqual(load.call_count, 1)
        (token, (message,)), = self.replies[-1:]
        return message

    @staticmethod
    def buttons(message):
        """主题那一步（12-02）：一条文字 + 快捷按钮，点了开 YouTube。"""
        return [item["action"] for item in message["quickReply"]["items"]]

    def test_the_manual_lists_every_video_at_once_without_choosing_a_feature(self):
        """用户 12-02「dms那边功能很少，就做汇总吧，点使用手册，就出现各视频的按钮点击后跳转，就不要功能这一步了」：
        点「คู่มือ」直接回一条文字——按目录顺序连续编号、完整标题——下面每条一个快捷按钮，点了开 YouTube；没地址的不出。"""
        self.assertFalse(self.manual.GROUPED)
        message = self.opened(catalog(("portal", [("setup", "https://youtu.be/w6LfhValnQ8")]),
                                      ("customer", [("customer", YOUTUBE)]), ("booking", [("booking", ""), ("b2", "https://youtu.be/b2")])))
        self.assertEqual(message["text"], "dms.card.TXT_MANUAL_PICK_SUB\n1 th setup\n2 th customer\n3 th b2")
        self.assertEqual(self.buttons(message), [{"type": "uri", "label": "1 th setup", "uri": "https://youtu.be/w6LfhValnQ8"},
                                                 {"type": "uri", "label": "2 th customer", "uri": YOUTUBE},
                                                 {"type": "uri", "label": "3 th b2", "uri": "https://youtu.be/b2"}])
        self.assertEqual(self.pushes, [])

    def test_more_videos_than_quick_reply_buttons_fall_back_to_the_feature_categories(self):
        """LINE 一条消息最多 13 个快捷按钮：全部视频超过 13 条放不下时退回选功能那一步（同 ERP、Cowork：文字 + 快捷按钮，
        不是卡片，12-03），不丢视频。"""
        many = catalog(("customer", [(f"c{n}", f"https://youtu.be/c{n}") for n in range(1, 8)]),
                       ("booking", [(f"b{n}", f"https://youtu.be/b{n}") for n in range(1, 8)]))
        message = self.opened(many)
        self.assertEqual((message["type"], message["text"].split("\n")[0]), ("text", "dms.card.TXT_MENU_PICK_SUB"))
        self.assertEqual([data(action["data"])["item"] for action in self.buttons(message)], ["customer", "booking"])
        self.assertEqual(len(self.buttons(self.opened(many, "booking"))), 7)

    def test_a_category_lists_numbered_videos_with_quick_reply_buttons_that_open_youtube(self):
        """用户 12-02：选了功能回一条文字（编号 + 标题）+ 快捷按钮，同 ERP、Cowork；只有一条也照样出这一步。"""
        message = self.opened(catalog(("customer", [("customer", YOUTUBE), ("more", "https://youtu.be/x")])), "customer")
        self.assertEqual(message["text"], "dms.card.TXT_MANUAL_PICK_SUB\n1 th customer\n2 th more")
        self.assertEqual(self.buttons(message), [{"type": "uri", "label": "1 th customer", "uri": YOUTUBE},
                                                 {"type": "uri", "label": "2 th more", "uri": "https://youtu.be/x"}])

    def test_nothing_to_watch_replies_the_main_menu_and_old_buttons_land_on_all_videos(self):
        self.assertEqual(self.opened({"version": 0, "categories": []}), self.menu())
        self.assertEqual(self.opened(None), self.menu())
        # 10 月旧聊天里的「6.0」按钮（item=setup）不是分类：回全部视频
        message = self.opened(catalog(("customer", [("customer", YOUTUBE)])), "setup")
        self.assertEqual(self.buttons(message), [{"type": "uri", "label": "1 th customer", "uri": YOUTUBE}])

    def test_a_category_of_its_own_is_listed_with_the_rest(self):
        """12-02：目录里不对应菜单项、自带四语名的分类，汇总时照样按目录顺序列进来。"""
        own = {"code": "overview", "name": {lang: f"{lang} overview" for lang in ("th", "zh", "en", "ja")},
               "topics": [{"code": "a", "title": {lang: f"{lang} a" for lang in ("th", "zh", "en", "ja")}, "youtube": YOUTUBE}]}
        cat = catalog(("customer", [("customer", "https://youtu.be/x")]))
        cat["categories"].append(own)
        self.assertEqual([button["uri"] for button in self.buttons(self.opened(cat))], ["https://youtu.be/x", YOUTUBE])
        self.assertEqual(self.buttons(self.opened(cat, "overview"))[0]["uri"], YOUTUBE)

    def test_without_any_catalog_the_three_videos_live_since_october_still_open(self):
        """主会话 12-01：R2 目录从没读到过、读失败又没有好版本时用内置的三条，不比改接前差。"""
        tutorials = importlib.import_module("pearnly_core.line_ui.tutorials")
        with patch.object(tutorials, "load", side_effect=lambda product, builtin=None: builtin):
            self.manual.open_manual("tok", self.menu)
            everything = self.replies[-1][1][0]
            self.manual.open_manual("tok", self.menu, "booking")
            videos = self.replies[-1][1][0]
        self.assertEqual([button["uri"] for button in self.buttons(everything)],
                         ["https://youtu.be/w6LfhValnQ8", "https://youtu.be/Exx-jFaG9KY", "https://youtu.be/YKyLuja5Ldg"])
        self.assertEqual(self.buttons(videos), [{"type": "uri", "label": "1 dms.card.TXT_MANUA",
                                                 "uri": "https://youtu.be/YKyLuja5Ldg"}])
        self.assertIn("1 dms.card.TXT_MANUAL_BOOKING", videos["text"])

    def test_the_builtin_matches_the_catalog_uploaded_to_r2(self):
        import json

        uploaded = json.loads((ROOT / "infrastructure/line-tutorials/dms.json").read_text(encoding="utf-8"))
        got = [(c["cell"], t["code"], t["youtube"]) for c in uploaded["categories"] for t in c["topics"]]
        self.assertEqual(got, [(cell, code, url) for cell, code, _key, url in self.manual.BUILTIN])
        with open(APP / "i18n/messages.tsv", encoding="utf-8") as handle:
            rows = {row[4]: row[:4] for row in csv.reader(handle, delimiter="\t", quoting=csv.QUOTE_NONE) if len(row) >= 5}
        for category, (_cell, _code, key, _url) in zip(uploaded["categories"], self.manual.BUILTIN):
            en, zh, th, ja = rows[key]
            self.assertEqual(category["topics"][0]["title"], {"en": en, "zh": zh, "th": th, "ja": ja}, key)

    def test_no_reply_token_sends_nothing(self):
        tutorials = importlib.import_module("pearnly_core.line_ui.tutorials")
        with patch.object(tutorials, "load", return_value=catalog(("customer", [("customer", YOUTUBE)]))):
            self.manual.open_manual("", self.menu)
        self.assertEqual((self.replies, self.pushes), ([], []))


class FakeStore:
    def __init__(self, session=None):
        self.session = session
        self.writes = []

    def get_session(self, line_user_id):
        return self.session

    def set_session(self, line_user_id, state, payload):
        self.writes.append((state, payload))
        self.session = {"state": state, "payload": payload}

    def clear_session(self, line_user_id):
        self.writes.append(("cleared", None))


class MenuFlow(Isolated):
    def setUp(self):
        super().setUp()
        self.store = FakeStore()
        self.stub("pearnly_core.line_session", get_session=self.store.get_session,
                  set_session=self.store.set_session, clear_session=self.store.clear_session,
                  verify_nonce=lambda *a: False)
        self.stub("pearnly_dms.booking.conversation.booking_qa", start=Mock())
        self.stub("pearnly_dms.query.query_access", can_query=lambda binding: False)
        self.menu = importlib.import_module("pearnly_dms.menu.menu_flow")

    def tutorials(self, cat):
        tutorials = importlib.import_module("pearnly_core.line_ui.tutorials")
        return patch.object(tutorials, "load", return_value=cat)


class MenuFlowTests(MenuFlow):
    def test_postbacks_open_all_videos_and_a_category_without_touching_the_session(self):
        sess = {"state": "booking_qa", "payload": {"qa": {"step": "place"}}}
        self.store.session = sess
        self.assertIn(self.cards.ACT_MENU_MANUAL, self.menu.MENU_ACTIONS)
        self.assertIn(self.cards.ACT_MANUAL_VIDEO, self.menu.MENU_ACTIONS)
        with self.tutorials(catalog(("booking", [("booking", "https://youtu.be/YKyLuja5Ldg")]))):
            self.menu.handle_postback({"user_id": "u"}, "U1", "tok", self.cards.ACT_MENU_MANUAL, {}, sess)
            self.assertEqual(self.replies[-1][1][0]["quickReply"]["items"][0]["action"]["uri"], "https://youtu.be/YKyLuja5Ldg")
            self.menu.handle_postback({"user_id": "u"}, "U1", "tok2", self.cards.ACT_MANUAL_VIDEO,
                                      {"item": "booking"}, sess)
        self.assertEqual(self.replies[-1][1][0]["quickReply"]["items"][0]["action"]["uri"], "https://youtu.be/YKyLuja5Ldg")
        self.assertEqual(self.store.writes, [], "watching the manual keeps the booking in progress")
        self.assertEqual(self.pushes, [])

    def test_an_empty_catalog_replies_the_main_menu_card(self):
        with self.tutorials({"version": 0, "categories": []}):
            self.menu.handle_postback({"user_id": "u"}, "U1", "tok", self.cards.ACT_MENU_MANUAL, {}, None)
        self.assertEqual(self.replies[-1][1][0]["altText"], "dms.card.TXT_MENU_TITLE")

    def test_typing_six_in_the_menu_opens_the_manual(self):
        self.store.session = {"state": "menu", "payload": {}}
        with self.tutorials(catalog(("customer", [("customer", YOUTUBE)]))):
            self.assertTrue(self.menu.handle_choice({"user_id": "u"}, "U1", "tok", self.store.session, "6"))
        self.assertEqual(self.replies[-1][1][0]["quickReply"]["items"][0]["action"]["uri"], YOUTUBE)
        with self.tutorials(catalog(("customer", [("customer", YOUTUBE)]))):
            self.assertFalse(self.menu.handle_choice({"user_id": "u"}, "U1", "tok", self.store.session, "66"))

    def test_a_number_typed_after_the_manual_means_the_video_not_the_main_menu(self):
        """12-22 真机：6 → 手册列出 1/2/3 → 打「1」进了客户资料。"""
        chosen = self.enterContext(patch.object(self.menu, "_choose"))
        self.store.session = {"state": "menu", "payload": {"phone": "0811111111"}}
        two = catalog(("customer", [("customer", YOUTUBE)]), ("booking", [("booking", "https://youtu.be/YKyLuja5Ldg")]))
        with self.tutorials(two):
            self.menu.handle_choice({"user_id": "u"}, "U1", "t1", self.store.session, "6")
            self.assertTrue(self.menu.handle_choice({"user_id": "u"}, "U1", "t2", self.store.session, "2"))
            self.assertEqual(self.replies[-1], ("t2", [{"type": "text", "text": "2 th booking\nhttps://youtu.be/YKyLuja5Ldg"}]))
            chosen.assert_not_called()
            self.assertEqual(self.store.session["payload"]["phone"], "0811111111")
            # 再开主菜单，序号又是主菜单的
            self.menu.open_menu({"user_id": "u"}, "U1", "t3", self.store.session)
            self.assertNotIn("manual", self.store.session["payload"])
            self.assertTrue(self.menu.handle_choice({"user_id": "u"}, "U1", "t4", self.store.session, "2"))
        chosen.assert_called_once()


class NoSessionMenuTests(MenuFlow):
    """D-173（12-28 三星真机）：没有进行中的登记时，照屏上卡片的编号打字，怎么打都是又出一张菜单。经文本入口 `text_router.route` 走。"""

    def setUp(self):
        super().setUp()
        for name, attrs in (("pearnly_dms.intake.phone_text", {"extract_phone": lambda text: ""}),
                            ("pearnly_dms.line.page_reply", {"route": lambda *a: False}),
                            ("pearnly_dms.booking.conversation.qa_cards", {}),
                            ("pearnly_dms.intake.ask_missing", {"asking": lambda sess: False}),
                            ("pearnly_dms.query.query_flow", {"handle_text": lambda *a: False, "open_query": Mock()}),
                            ("pearnly_dms.intake.scan", {"prompt": lambda text: {"type": "text", "text": text}})):
            self.stub(name, **attrs)
        self.liff = True
        self.enterContext(patch.object(self.menu.menu_cards, "account_action", self.link))
        self.router = importlib.import_module("pearnly_dms.line.text_router")

    def link(self, kind, label):
        return {"type": "uri", "label": str(label), "uri": "https://liff.line.me/x?action=" + kind} if self.liff else None

    def say(self, text):
        self.replies.clear()
        self.router.route({"user_id": "u", "tenant_id": "t"}, "U1", "tok", text)
        return [message for _token, messages in self.replies for message in messages]

    def test_a_number_typed_after_the_card_opens_that_item(self):
        for number, mode in (("1", "customer"), ("2", "booking")):
            self.store.session = None
            self.assertEqual([m["type"] for m in self.say(number)], ["flex"])              # 第一次：还没有菜单，出卡
            said = self.say(number)
            self.assertEqual([m["text"] for m in said], ["dms.card.TXT_MENU_SEND_CARD"])   # 照卡上的编号再打：进去了
            self.assertEqual((self.store.session["state"], self.store.session["payload"]["mode"]), ("collecting", mode))

    def test_words_nobody_knows_bring_the_card_again_not_a_scan_button_that_is_refused(self):
        """停在菜单、还没选做哪件事：认不出的话再出菜单卡。原来回「请发身份证…」带「扫身份证」按钮，可上传只收正在收料的会话
        （`intake.scan.store_upload`），点了拍完必报已过期。"""
        prompt = self.enterContext(patch.object(sys.modules["pearnly_dms.intake.scan"], "prompt", Mock()))
        for payload in ({}, {"phone": "0811111111"}, {"manual": "all"}):
            self.store.session = {"state": "menu", "payload": dict(payload)}
            self.assertEqual([m["type"] for m in self.say("abc")], ["flex"], payload)
            self.assertEqual(self.store.session["state"], "menu")
            self.assertEqual(self.store.session["payload"].get("phone"), payload.get("phone"))   # 已输的号留着
        prompt.assert_not_called()

    def test_items_that_open_a_page_answer_with_that_item_only(self):
        """3 进入 DMS、4 修改账号密码要点了才能打开网页：回只有这一项的卡，同 ERP / Cowork；没配好打不开的不回这张卡。"""
        for number, action, other in (("3", "action=portal", "action=credentials"), ("4", "action=credentials", "action=portal")):
            self.store.session = {"state": "menu", "payload": {"phone": "0811111111"}}
            card = json.dumps(self.say(number))
            self.assertIn(action, card)
            for gone in (other, self.cards.ACT_MENU_CUSTOMER, self.cards.ACT_MENU_MANUAL):
                self.assertNotIn(gone, card)
            self.assertEqual(self.store.session, {"state": "menu", "payload": {"phone": "0811111111"}})
        self.liff = False
        self.assertFalse(self.menu.handle_choice({"user_id": "u"}, "U1", "tok", self.store.session, "3"))

    def test_the_manual_opened_from_an_old_card_takes_the_number_typed_next(self):
        two = catalog(("customer", [("customer", YOUTUBE)]), ("booking", [("booking", "https://youtu.be/YKyLuja5Ldg")]))
        with self.tutorials(two):
            self.menu.handle_postback({"user_id": "u"}, "U1", "tok", self.cards.ACT_MENU_MANUAL, {}, None)
            self.assertIn("https://youtu.be/YKyLuja5Ldg", self.say("2")[0].get("text", ""))


class PostbackRoutingTests(Isolated):
    def test_manual_postbacks_reach_the_menu_layer(self):
        self.stub("pearnly_core.line_session", get_session=lambda uid: None)
        for name in ("pearnly_dms.intake.draft", "pearnly_dms.intake.service", "pearnly_dms.ocr.ocr_review",
                     "pearnly_dms.ocr.ocr_service", "pearnly_dms.ocr.timing", "pearnly_dms.line.out",
                     "pearnly_dms.line.identity", "pearnly_dms.config.pacing"):
            self.stub(name)
        sys.modules["pearnly_dms.line.identity"].matches = lambda *a: True
        sys.modules["pearnly_dms.ocr.timing"].traced = lambda name: (lambda function: function)
        self.stub("pearnly_dms.booking.conversation.booking_flow", BOOKING_ACTIONS=frozenset())
        self.stub("pearnly_dms.query.query_flow", QUERY_ACTIONS=frozenset())
        menu = self.stub("pearnly_dms.menu.menu_flow", handle_postback=Mock(),
                         MENU_ACTIONS=frozenset({self.cards.ACT_MENU_MANUAL, self.cards.ACT_MANUAL_VIDEO}))
        flow = importlib.import_module("pearnly_dms.intake.flow")
        flow.handle_postback({"user_id": "u"}, "U1", "tok", {"data": "action=manual_video&item=setup"})
        args = menu.handle_postback.call_args.args
        self.assertEqual((args[3], args[4]), ("manual_video", {"action": "manual_video", "item": "setup"}))


class RichMenuTests(Isolated):
    def setUp(self):
        super().setUp()
        self.stub("pearnly_core.line_binding")
        self.stub("pearnly_dms.query.query_access", can_query=lambda binding: False)
        self.stub("pearnly_dms.menu.links", account_action=lambda kind, label: {
            "type": "uri", "label": str(label), "uri": "https://liff.line.me/x?action=" + kind,
            "altUri": {"desktop": "https://x"}})
        self.rich = importlib.import_module("pearnly_dms.menu.rich_menu")

    def test_query_menu_fills_its_sixth_cell_with_the_manual(self):
        areas = self.rich.payload(query=True)["areas"]
        self.assertEqual(len(areas), 6)
        last = areas[-1]
        self.assertEqual(last["action"], {"type": "postback", "label": "dms.card.TXT_MENU_ITEM6"[:20],
                                          "data": "action=menu_manual"})
        self.assertEqual(last["bounds"], {"x": 1666, "y": 843, "width": 834, "height": 843})

    def test_basic_menu_ends_with_a_wide_manual_card(self):
        areas = self.rich.payload(query=False)["areas"]
        self.assertEqual([a["bounds"]["width"] for a in areas], [833, 833, 834, 1250, 1250])
        self.assertEqual(areas[-1]["action"]["data"], "action=menu_manual")
        self.assertEqual(areas[-1]["bounds"], {"x": 1250, "y": 843, "width": 1250, "height": 843})
        self.assertNotIn("menu_query", str(areas))


class GlossaryTests(unittest.TestCase):
    KEYS = ("TXT_MENU_ITEM6", "TXT_MANUAL_PICK", "TXT_MANUAL_PICK_SUB", "rich.manual.title", "rich.manual.sub")

    def test_every_new_text_has_four_languages(self):
        with open(APP / "i18n/messages.tsv", encoding="utf-8") as handle:
            rows = {row[4]: row[:4] for row in csv.reader(handle, delimiter="\t", quoting=csv.QUOTE_NONE)
                    if len(row) >= 5}
        for key in self.KEYS:
            values = rows.get("dms.card." + key)
            self.assertIsNotNone(values, key)
            self.assertTrue(all(value.strip() for value in values), key)
        self.assertEqual(rows["dms.card.TXT_MENU_ITEM6"][2], "คู่มือ")
        # 12-01 起视频在 YouTube：「暂未上线」与 6.x 快捷按钮的词条已删；三条标题留作内置目录的标题
        self.assertFalse([key for key in rows if key.startswith(("dms.manual.quick.", "dms.card.TXT_MANUAL_NOT_READY"))])
        for code in ("setup", "customer", "booking"):
            self.assertIn("dms.card.TXT_MANUAL_" + code.upper(), rows)


if __name__ == "__main__":
    unittest.main(verbosity=2)
