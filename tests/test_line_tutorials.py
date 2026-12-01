"""LINE「使用手册」共用件（`pearnly_core.line_ui.tutorials`；用户 2026-12-01）。

纯函数为主，不连库不出网：目录校验、可看筛选、分类卡 → 主题卡（每行打开 YouTube）、读目录的缓存与「上一次好版本」。
12-01 第二版：三个产品统一，点视频一律打开 YouTube，不在 LINE 里播。
"""
import json
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.line_ui import menu_card, tutorials  # noqa: E402

THEME = menu_card.theme("#2F6FCB", "#D3E2F6")
CELLS = {"collection": {"title": "Record collections", "icon_url": "https://s/col.png", "theme": THEME},
         "purchase": {"title": "Record purchases", "icon_url": "https://s/pur.png", "theme": THEME}}
WORDS = {"manual": "User manual", "pick": "Choose an item to continue", "choose_topic": "Choose a topic to play its video"}


def title(text):
    return {"th": "ท " + text, "zh": "中 " + text, "en": text, "ja": "日 " + text}


def topic(code, youtube=True):
    return {"code": code, "title": title(code), "youtube": f"https://youtu.be/{code}" if youtube else ""}


def catalog(*categories):
    return {"version": 1, "categories": [{"cell": cell, "topics": list(topics)} for cell, topics in categories]}


def answer(cell, cat, lang="th"):
    return tutorials.answer(cat, CELLS, cell=cell, lang=lang, words=WORDS, head_icon_url="https://s/head.png")


def rows(message):
    return [row for row in message["contents"]["body"]["contents"][2:] if "action" in row]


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
        cat = catalog(("purchase", [topic("p", youtube=False)]), ("collection", [topic("cc")]), ("unknown", [topic("u")]))
        card, = answer("", cat)
        self.assertEqual(card["altText"], "User manual")
        (row,) = rows(card)
        self.assertEqual(row["action"], {"type": "postback", "data": "a=tut&c=collection", "displayText": "Record collections",
                                         "label": "Record collections"})

    def test_a_product_can_use_its_own_postback_for_a_category(self):
        card, = tutorials.answer(catalog(("collection", [topic("cc")])), CELLS, lang="th", words=WORDS,
                                 data_of=lambda cell: f"action=manual_video&item={cell}")
        self.assertEqual(rows(card)[0]["action"]["data"], "action=manual_video&item=collection")

    def test_a_category_lists_numbered_videos_in_the_viewers_language_that_open_youtube(self):
        cat = catalog(("collection", [topic("cc"), topic("off", youtube=False), topic("web")]))
        card, = answer("collection", cat, lang="zh")
        self.assertEqual(card["altText"], "Record collections")
        got = [(row["contents"][1]["text"], row["contents"][2]["contents"][0]["text"], row["action"]) for row in rows(card)]
        self.assertEqual(got, [("1", "中 cc", {"type": "uri", "label": "1 中 cc", "uri": "https://youtu.be/cc"}),
                               ("2", "中 web", {"type": "uri", "label": "2 中 web", "uri": "https://youtu.be/web"})])

    def test_a_stale_category_falls_back(self):
        self.assertIsNone(answer("purchase", catalog(("collection", [topic("cc")]))))

    def test_is_action_and_chosen_cell(self):
        for data in ("a=tut", "a=tut&c=collection"):
            self.assertTrue(tutorials.is_action(data), data)
        for data in ("a=tutx", "a=col&s=start", "", None):
            self.assertFalse(tutorials.is_action(data), data)
        self.assertEqual((tutorials.chosen_cell("a=tut"), tutorials.chosen_cell("a=tut&c=collection")), ("", "collection"))

    def test_labels_fit_line(self):
        long = topic("cc")
        long["title"] = {lang: "ก" * 60 for lang in tutorials.LANGS}
        card, = answer("collection", catalog(("collection", [long])))
        self.assertLessEqual(len(rows(card)[0]["action"]["label"]), 20)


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

    def test_an_unreadable_catalog_uses_the_last_good_copy_or_nothing(self):
        self.assertIsNone(tutorials.load("erp", lambda product: None))
        good = catalog(("collection", [topic("cc")]))
        self.store["pearnly:line-tutorials:erp:good"] = json.dumps(good)
        self.assertEqual(tutorials.load("erp", lambda product: None), good)

    def test_a_missing_catalog_does_not_wipe_the_last_good_copy(self):
        good = catalog(("collection", [topic("cc")]))
        self.store["pearnly:line-tutorials:erp:good"] = json.dumps(good)
        self.assertEqual(tutorials.load("erp", lambda product: {"version": 0, "categories": []}), good)
        self.assertEqual(tutorials.load("erp", lambda product: {"version": 0, "categories": []}), good)  # 缓存里也是好版本
        self.assertEqual(json.loads(self.store["pearnly:line-tutorials:erp:good"]), good)

    def test_fetch_rejects_a_broken_catalog_and_treats_a_missing_one_as_empty(self):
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
            self.assertEqual(tutorials._fetch("erp"), {"version": 0, "categories": []})
        self.assertEqual(get.call_args.args[0], "https://media.pearnly.com/line-tutorials/erp.json")
        with mock.patch.object(requests, "get", return_value=response(200, {"categories": [{"cell": "x"}]})):
            self.assertIsNone(tutorials._fetch("erp"))
        with mock.patch.object(requests, "get", side_effect=requests.ConnectionError("down")):
            self.assertIsNone(tutorials._fetch("erp"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
