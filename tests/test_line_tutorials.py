"""LINE「使用手册」共用件（`pearnly_core.line_ui.tutorials`；用户 2026-12-01）。

纯函数为主，不连库不出网：目录校验、可看筛选、选功能 → 选主题（两步都是文字 + 快捷按钮，主题的按钮打开 YouTube）、读目录的缓存与「上一次好版本」。
12-01 第二版：三个产品统一，点视频一律打开 YouTube，不在 LINE 里播；12-02 晚：两步都不用卡片。
"""
import json
import pathlib
import sys
import types
import unicodedata
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.line_ui import tutorials  # noqa: E402

CELLS = {"collection": {"title": "Record collections"}, "purchase": {"title": "Record purchases"}}
WORDS = {"pick": "Choose an item to continue", "choose_topic": "Choose a topic to play its video"}


def title(text):
    return {"th": "ท " + text, "zh": "中 " + text, "en": text, "ja": "日 " + text}


def topic(code, youtube=True):
    return {"code": code, "title": title(code), "youtube": f"https://youtu.be/{code}" if youtube else ""}


def catalog(*categories):
    return {"version": 1, "categories": [{"cell": cell, "topics": list(topics)} for cell, topics in categories]}


def answer(cell, cat, lang="th"):
    return tutorials.answer(cat, CELLS, cell=cell, lang=lang, words=WORDS)


def buttons(message):
    """两步（12-02 晚）：一条文字消息下面的快捷按钮。"""
    return [item["action"] for item in message["quickReply"]["items"]]


class Problems(unittest.TestCase):
    def test_a_good_catalog_has_no_problems(self):
        self.assertEqual(tutorials.problems(catalog(("collection", [topic("cc"), topic("web", youtube=False)]))), [])

    def test_titles_need_all_four_languages_and_youtube_must_be_an_https_youtube_address(self):
        bad = catalog(("collection", [{"code": "cc", "title": {"th": "x", "en": "x", "zh": "x"}, "youtube": "http://youtu.be/a"},
                                      {"code": "b", "title": title("b"), "youtube": "https://vimeo.com/1"}]))
        found = " ".join(tutorials.problems(bad))
        self.assertIn("title.ja", found)
        self.assertIn("youtube must be an https address", found)
        self.assertIn("youtube must be a youtube.com or youtu.be address", found)

    def test_line_video_fields_are_no_longer_accepted(self):
        """12-01 第二版：不在 LINE 里播，目录里不再有视频文件与封面。"""
        found = " ".join(tutorials.problems(catalog(("collection", [
            {"code": "a", "title": title("a"), "video": "https://x/a.mp4", "preview": "https://x/a.jpg"}]))))
        self.assertIn("unknown field(s) preview, video", found)

    def test_one_youtube_address_per_topic_and_no_repeated_titles_in_a_category(self):
        """用户 12-01「每个视频主题和跳转链接能否一对一」：同一个地址不能登记给两条主题（跨分类也不行）；同一功能下标题不重复。"""
        same = catalog(("collection", [topic("a")]), ("purchase", [{"code": "b", "title": title("b"), "youtube": "https://youtu.be/a"}]))
        self.assertIn("is already used by category 1 topic 1", " ".join(tutorials.problems(same)))
        twin = catalog(("collection", [topic("a"), {"code": "b", "title": title("a"), "youtube": "https://youtu.be/b"}]))
        found = " ".join(tutorials.problems(twin))
        for lang in tutorials.LANGS:
            self.assertIn(f"title.{lang} repeats another topic of this category", found)

    def test_duplicate_codes_cells_and_unknown_cells(self):
        found = " ".join(tutorials.problems(catalog(("collection", [topic("a"), topic("a")]), ("collection", [])),
                                            cells={"purchase"}))
        self.assertIn("code a listed twice", found)
        self.assertIn("cell collection listed twice", found)
        self.assertIn("not a menu cell of this product", found)

    def test_not_a_catalog(self):
        self.assertTrue(tutorials.problems([]))
        self.assertTrue(tutorials.problems({"categories": "x"}))


class Answer(unittest.TestCase):
    def test_nothing_to_watch_answers_none_so_the_product_replies_its_menu_card(self):
        for cat in (None, {"version": 0, "categories": []}, catalog(("collection", [topic("cc", youtube=False)]))):
            self.assertIsNone(answer("", cat))

    def test_the_manual_lists_only_categories_with_videos_even_when_there_is_one(self):
        """用户 12-02 晚：点「使用手册」回一条文字（现成那句 + 逐行「编号 功能名」）+ 快捷按钮，没有卡片；只有一个功能也出这一步。"""
        cat = catalog(("purchase", [topic("p", youtube=False)]), ("collection", [topic("cc")]), ("unknown", [topic("u")]))
        message, = answer("", cat)
        self.assertEqual((message["type"], message["text"]), ("text", "Choose an item to continue\n1 Record collections"))
        self.assertEqual(message["quickReply"]["items"],
                         [{"type": "action", "action": {"type": "postback", "data": "a=tut&c=collection",
                                                       "displayText": "Record collections", "label": "1 Record collections"}}])

    def test_every_feature_gets_a_numbered_line_and_button_in_catalog_order(self):
        cat = catalog(("purchase", [topic("p")]), ("collection", [topic("cc")]))
        message, = answer("", cat)
        self.assertEqual(message["text"], "Choose an item to continue\n1 Record purchases\n2 Record collections")
        self.assertEqual([(a["data"], a["label"]) for a in buttons(message)],
                         [("a=tut&c=purchase", "1 Record purchases"), ("a=tut&c=collection", "2 Record collections")])

    def test_a_product_can_use_its_own_postback_for_a_category(self):
        message, = tutorials.answer(catalog(("collection", [topic("cc")])), CELLS, lang="th", words=WORDS,
                                    data_of=lambda cell: f"action=manual_video&item={cell}")
        self.assertEqual(buttons(message)[0]["data"], "action=manual_video&item=collection")

    def test_more_than_thirteen_features_with_videos_cannot_be_uploaded(self):
        """选功能那一步也是快捷按钮（最多 13 个）：有可看视频的功能超过 13 个，校验不过；没地址的功能不算。"""
        many = {"version": 1, "categories": [own(f"f{n}", [topic(f"t{n}")]) for n in range(1, 14)]
                + [own("off", [topic("off", youtube=False)])]}
        self.assertEqual(tutorials.problems(many), [])
        many["categories"].append(own("f14", [topic("t14")]))
        self.assertEqual(tutorials.problems(many), ["at most 13 categories with a youtube address (one quick reply button each)"])
        self.assertIsNone(answer("", many))

    def test_a_category_replies_numbered_titles_with_quick_reply_buttons_that_open_youtube(self):
        """用户 12-02「选收款后，出现 1，2，3，视频主题名字，点击后跳转，用快捷按钮」：一条文字（现成那句 + 逐行编号与完整标题），
        快捷按钮是 URI 动作，点了直接开 YouTube；没地址的主题不出、编号不跳。"""
        cat = catalog(("collection", [topic("cc"), topic("off", youtube=False), topic("web")]))
        message, = answer("collection", cat, lang="zh")
        self.assertEqual(message["type"], "text")
        self.assertEqual(message["text"], "Choose a topic to play its video\n1 中 cc\n2 中 web")
        self.assertEqual(message["quickReply"]["items"],
                         [{"type": "action", "action": {"type": "uri", "label": "1 中 cc", "uri": "https://youtu.be/cc"}},
                          {"type": "action", "action": {"type": "uri", "label": "2 中 web", "uri": "https://youtu.be/web"}}])

    def test_the_nth_button_opens_the_nth_topics_own_address(self):
        topics = [topic(f"t{n}") for n in range(1, 14)]
        message, = answer("collection", catalog(("collection", topics)))
        self.assertEqual([action["uri"] for action in buttons(message)], [t["youtube"] for t in topics])
        self.assertEqual([action["label"].split(" ")[0] for action in buttons(message)], [str(n) for n in range(1, 14)])
        self.assertLessEqual(len(buttons(message)), tutorials.QUICK_MAX)

    def test_a_product_that_does_not_group_lists_every_video_at_once(self):
        """产品自己声明不分功能（`grouped=False`，DMS 12-02）：打开使用手册直接回全部可看的视频，按目录顺序连续编号；
        点某个分类（旧按钮）照样只出该分类；全部超过 13 条时出选功能那一步（文字 + 快捷按钮），不丢视频。"""
        cat = catalog(("purchase", [topic("p1"), topic("off", youtube=False)]), ("collection", [topic("cc"), topic("web")]))
        message, = tutorials.answer(cat, CELLS, lang="en", words=WORDS, grouped=False)
        self.assertEqual(message["text"], "Choose a topic to play its video\n1 p1\n2 cc\n3 web")
        self.assertEqual([action["uri"] for action in buttons(message)],
                         ["https://youtu.be/p1", "https://youtu.be/cc", "https://youtu.be/web"])
        only, = tutorials.answer(cat, CELLS, cell="collection", lang="en", words=WORDS, grouped=False)
        self.assertEqual([action["label"] for action in buttons(only)], ["1 cc", "2 web"])
        many = catalog(("purchase", [topic(f"p{n}") for n in range(1, 8)]), ("collection", [topic(f"c{n}") for n in range(1, 8)]))
        features, = tutorials.answer(many, CELLS, lang="en", words=WORDS, grouped=False)
        self.assertEqual(features["text"], "Choose an item to continue\n1 Record purchases\n2 Record collections")
        grouped, = tutorials.answer(cat, CELLS, lang="en", words=WORDS)          # 默认分功能（ERP、Cowork）
        self.assertEqual([a["data"] for a in buttons(grouped)], ["a=tut&c=purchase", "a=tut&c=collection"])

    def test_a_typed_number_is_the_nth_line_of_the_list(self):
        """三个产品打序号同一套（用户 12-22）：视频回名称 + 链接，选功能那一步回那个功能的 postback；不是序号、超出列表不认。"""
        cat = catalog(("purchase", [topic("p")]), ("collection", [topic("cc"), topic("web")]))
        videos = answer("collection", cat, lang="zh")
        self.assertEqual(tutorials.link_message(tutorials.by_number(videos, " 2 ")),
                         {"type": "text", "text": "2 中 web\nhttps://youtu.be/web"})
        self.assertEqual(tutorials.by_number(answer("", cat), "2")["data"], "a=tut&c=collection")
        for typed in ("0", "3", "๑", "-1", "", "web"):
            self.assertIsNone(tutorials.by_number(videos, typed), typed)
        self.assertIsNone(tutorials.by_number(None, "1"))

    def test_more_than_thirteen_videos_in_one_feature_cannot_be_uploaded(self):
        """LINE 一条消息最多 13 个快捷按钮：一个功能下可看的超过 13 条，校验不过（上传脚本拦），不会有视频悄悄不显示；
        没地址的不算。"""
        ok = catalog(("collection", [topic(f"t{n}") for n in range(1, 14)] + [topic("off", youtube=False)]))
        self.assertEqual(tutorials.problems(ok), [])
        found = tutorials.problems(catalog(("collection", [topic(f"t{n}") for n in range(1, 15)])))
        self.assertEqual(found, ["category 1: at most 13 topics with a youtube address (one quick reply button each)"])
        self.assertIsNone(answer("collection", catalog(("collection", [topic(f"t{n}") for n in range(1, 15)]))))

    def test_a_stale_category_falls_back(self):
        self.assertIsNone(answer("purchase", catalog(("collection", [topic("cc")]))))

    def test_is_action_and_chosen_cell(self):
        for data in ("a=tut", "a=tut&c=collection"):
            self.assertTrue(tutorials.is_action(data), data)
        for data in ("a=tutx", "a=col&s=start", "", None):
            self.assertFalse(tutorials.is_action(data), data)
        self.assertEqual((tutorials.chosen_cell("a=tut"), tutorials.chosen_cell("a=tut&c=collection")), ("", "collection"))

    def test_labels_fit_line_and_keep_the_full_title_in_the_text(self):
        long = topic("cc")
        long["title"] = {lang: "ก" * 60 for lang in tutorials.LANGS}
        message, = answer("collection", catalog(("collection", [long])))
        self.assertEqual(buttons(message)[0]["label"], "1 " + "ก" * 18)
        self.assertIn("1 " + "ก" * 60, message["text"])

    def test_labels_are_not_cut_inside_a_thai_character(self):
        """泰文上下标元音、声调是组合符：第 20 字落在组合符上时连它的底字一起退掉，不留半个字。"""
        self.assertEqual(tutorials.label_of("1 รับชำระหนี้ผ่าน LINE"), "1 รับชำระหนี้ผ่าน LI")
        text = "1 " + "ก" * 17 + "กี้"            # 第 20 字是「ี」（组合符）
        self.assertEqual(tutorials.label_of(text), "1 " + "ก" * 17)
        self.assertEqual(tutorials.label_of("\u0e34" * 25), "\u0e34" * 20)  # 全是组合符也不给空标签
        for cut in ("2 รับชำระหนี้บนเว็บ Pearnly ERP", "3 รับชำระหนี้ด้วย CC", "1 ตั้งค่าครั้งแรก"):
            label = tutorials.label_of(cut)
            self.assertLessEqual(len(label), 20)
            self.assertFalse(len(label) < len(cut) and unicodedata.category(cut[len(label)]).startswith("M")
                             and not label.endswith(" "), cut)


def own(code, topics, label=None):
    """不对应菜单格、自带四语名的分类（用户 12-02：如 ERP「仓库与库存」、Cowork「银行对账」）。"""
    return {"code": code, "name": title(label or code), "topics": list(topics)}


class OwnCategories(unittest.TestCase):
    """目录里不对应菜单格的分类：自带四语名，选功能那一步用它的名称；校验与菜单格分类同一套。"""

    def cat(self, *categories):
        return {"version": 1, "categories": [c if isinstance(c, dict) else {"cell": c[0], "topics": list(c[1])}
                                             for c in categories]}

    def test_a_category_of_its_own_is_valid_with_code_and_four_language_names(self):
        self.assertEqual(tutorials.problems(self.cat(own("warehouse", [topic("w")]), ("collection", [topic("cc")])),
                                            set(CELLS)), [])

    def test_its_name_needs_all_four_languages_and_must_not_repeat(self):
        broken = own("warehouse", [topic("w")])
        del broken["name"]["ja"]
        found = " ".join(tutorials.problems(self.cat(broken, own("team", [topic("t")], label="same"),
                                                     own("pos", [topic("p")], label="same"))))
        self.assertIn("category 1: name.ja must be", found)
        self.assertIn("category 3: name.th repeats another category", found)

    def test_cell_and_code_cannot_be_mixed_and_code_cannot_shadow_a_menu_cell(self):
        mixed = own("warehouse", [topic("w")])
        mixed["cell"] = "collection"
        found = " ".join(tutorials.problems(self.cat(mixed, own("purchase", [topic("p")]), own("bad code", [topic("b")]),
                                                     own("team", [topic("t")]), own("team", [topic("u")], label="team2")),
                                            set(CELLS)))
        self.assertIn("category 1: use either cell", found)
        self.assertIn("category 2: code purchase is a menu cell of this product", found)
        self.assertIn("category 3: code must be", found)
        self.assertIn("category 5: code team listed twice", found)

    def test_unknown_category_fields_and_one_address_per_topic_across_both_kinds(self):
        extra = own("warehouse", [topic("w")])
        extra["icon"] = "x"
        found = " ".join(tutorials.problems(self.cat(extra, ("collection", [topic("w")]))))
        self.assertIn("unknown field(s) icon", found)
        self.assertIn("youtube https://youtu.be/w is already used by category 1 topic 1", found)

    def test_the_manual_lists_both_kinds_in_catalog_order_by_their_names(self):
        cat = self.cat(own("warehouse", [topic("w")], label="Warehouses"), ("collection", [topic("cc")]),
                       own("empty", [topic("e", youtube=False)]))
        message, = tutorials.answer(cat, CELLS, lang="zh", words=WORDS)
        self.assertEqual(message["text"], "Choose an item to continue\n1 中 Warehouses\n2 Record collections")
        self.assertEqual(buttons(message), [
            {"type": "postback", "data": "a=tut&c=warehouse", "displayText": "中 Warehouses", "label": "1 中 Warehouses"},
            {"type": "postback", "data": "a=tut&c=collection", "displayText": "Record collections",
             "label": "2 Record collections"}])

    def test_its_topics_open_their_videos(self):
        cat = self.cat(own("warehouse", [topic("w1"), topic("w2")], label="Warehouses"))
        message, = tutorials.answer(cat, CELLS, cell="warehouse", lang="ja", words=WORDS)
        self.assertEqual([action["uri"] for action in buttons(message)], ["https://youtu.be/w1", "https://youtu.be/w2"])


class Load(unittest.TestCase):
    """读 R2 目录：缓存 10 分钟；读不到用上一次好版本；从没读到过不出内容。"""

    def setUp(self):
        self.store = {}
        cache = types.SimpleNamespace(get_value=self.store.get,
                                      set_value=lambda key, value, expires_in_sec=None: self.store.__setitem__(key, value))
        self.enterContext(mock.patch.dict(sys.modules, {"frappe": types.SimpleNamespace(cache=cache)}))

    def test_a_good_read_is_cached_and_kept_as_the_last_good_copy(self):
        good = catalog(("collection", [topic("cc")]))
        fetch = mock.Mock(return_value=good)
        self.assertEqual(tutorials.load("erp", fetch), good)
        self.assertEqual(tutorials.load("erp", fetch), good)
        fetch.assert_called_once_with("erp")
        self.assertEqual(json.loads(self.store["pearnly:line-tutorials:erp:good"]), good)

    def test_an_unreadable_catalog_uses_the_last_good_copy_then_the_products_builtin_then_nothing(self):
        """主会话 12-01：读不到（还没上传、网络、超时、格式不对）用上一次好版本；没有好版本用产品内置（DMS 线上已在用的三条）；
        读到了以 R2 为准。"""
        builtin = catalog(("customer", [topic("builtin")]))
        self.assertIsNone(tutorials.load("erp", lambda product: None))
        self.store.clear()
        self.assertEqual(tutorials.load("dms", lambda product: None, builtin=builtin), builtin)
        self.store.clear()
        good = catalog(("collection", [topic("cc")]))
        self.store["pearnly:line-tutorials:dms:good"] = json.dumps(good)
        self.assertEqual(tutorials.load("dms", lambda product: None, builtin=builtin), good)
        self.store.clear()
        fresh = catalog(("booking", [topic("r2")]))
        self.assertEqual(tutorials.load("dms", lambda product: fresh, builtin=builtin), fresh)

    def test_after_a_failed_read_the_next_taps_do_not_wait_on_r2_again(self):
        fetch = mock.Mock(return_value=None)
        tutorials.load("erp", fetch)
        tutorials.load("erp", fetch)
        fetch.assert_called_once_with("erp")
        self.assertEqual(tutorials.FETCH_TIMEOUT, 2)   # webhook 里读：慢就放弃，不把整个回复拖没

    def test_fetch_rejects_a_broken_catalog_and_treats_a_missing_one_as_unreadable(self):
        # 不依赖本机装没装 requests：换成同形状的假模块（只用到 get 与两个异常类）
        class RequestException(Exception):
            pass

        class ConnectionError(RequestException):  # noqa: A001
            pass

        requests = types.SimpleNamespace(get=None, RequestException=RequestException, ConnectionError=ConnectionError)
        self.enterContext(mock.patch.dict(sys.modules, {"requests": requests}))

        def response(status, body):
            return types.SimpleNamespace(status_code=status, json=lambda: body)

        with mock.patch.object(requests, "get", return_value=response(404, None)) as get:
            self.assertIsNone(tutorials._fetch("erp"))
        self.assertEqual(get.call_args.args[0], "https://media.pearnly.com/line-tutorials/erp.json")
        self.assertEqual(get.call_args.kwargs["timeout"], 2)
        with mock.patch.object(requests, "get", return_value=response(200, {"categories": [{"cell": "x"}]})):
            self.assertIsNone(tutorials._fetch("erp"))
        with mock.patch.object(requests, "get", side_effect=requests.ConnectionError("down")):
            self.assertIsNone(tutorials._fetch("erp"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
