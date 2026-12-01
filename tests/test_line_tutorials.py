"""LINE「使用手册」共用件（`pearnly_core.line_ui.tutorials`；用户 2026-12-01）。

纯函数为主，不连库不出网：目录校验、可播筛选、分类卡 → 主题卡 → 视频（+ YouTube 按钮）、读目录的缓存与「上一次好版本」。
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
WORDS = {"manual": "User manual", "pick": "Choose an item to continue", "choose_topic": "Choose a topic to play its video",
         "youtube": "Watch on YouTube"}


def title(text):
    return {"th": "ท " + text, "zh": "中 " + text, "en": text, "ja": "日 " + text}


def topic(code, video=True, youtube=False):
    out = {"code": code, "title": title(code)}
    if video:
        out.update(video=f"https://media.example/{code}.mp4", preview=f"https://media.example/{code}.jpg")
    if youtube:
        out["youtube"] = f"https://youtu.be/{code}"
    return out


def catalog(*categories):
    return {"version": 1, "categories": [{"cell": cell, "topics": list(topics)} for cell, topics in categories]}


def answer(data, cat, lang="th"):
    return tutorials.answer(data, cat, CELLS, lang=lang, words=WORDS, head_icon_url="https://s/head.png")


def rows(message):
    return [row for row in message["contents"]["body"]["contents"][2:] if "action" in row]


class Problems(unittest.TestCase):
    def test_a_good_catalog_has_no_problems(self):
        self.assertEqual(tutorials.problems(catalog(("collection", [topic("cc", youtube=True), topic("web", video=False)]))), [])

    def test_titles_need_all_four_languages_and_addresses_must_be_https(self):
        bad = catalog(("collection", [{"code": "cc", "title": {"th": "x", "en": "x", "zh": "x"},
                                       "video": "http://x/a.mp4", "preview": "https://x/a.jpg"}]))
        found = " ".join(tutorials.problems(bad))
        self.assertIn("title.ja", found)
        self.assertIn("video must be an https address", found)

    def test_video_needs_its_preview_and_youtube_must_be_youtube(self):
        found = " ".join(tutorials.problems(catalog(("collection", [
            {"code": "a", "title": title("a"), "video": "https://x/a.mp4"},
            {"code": "b", "title": title("b"), "youtube": "https://vimeo.com/1"}]))))
        self.assertIn("video and preview go together", found)
        self.assertIn("youtube must be a youtube.com or youtu.be address", found)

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
    def test_nothing_playable_answers_none_so_the_product_replies_its_menu_card(self):
        for cat in (None, {"version": 0, "categories": []}, catalog(("collection", [topic("cc", video=False)]))):
            self.assertIsNone(answer(tutorials.OPEN, cat))

    def test_the_manual_lists_only_categories_with_playable_topics_even_when_there_is_one(self):
        cat = catalog(("purchase", [topic("p", video=False)]), ("collection", [topic("cc")]), ("unknown", [topic("u")]))
        card, = answer(tutorials.OPEN, cat)
        self.assertEqual(card["altText"], "User manual")
        (row,) = rows(card)
        self.assertEqual(row["action"], {"type": "postback", "data": "a=tut&c=collection", "displayText": "Record collections",
                                         "label": "Record collections"})

    def test_a_category_lists_numbered_topics_in_the_viewers_language(self):
        cat = catalog(("collection", [topic("cc"), topic("off", video=False), topic("web"), topic("yt", video=False, youtube=True)]))
        card, = answer("a=tut&c=collection", cat, lang="zh")
        self.assertEqual(card["altText"], "Record collections")
        got = [(row["contents"][1]["text"], row["contents"][2]["contents"][0]["text"], row["action"]) for row in rows(card)]
        self.assertEqual(got[0], ("1", "中 cc", {"type": "postback", "data": "a=tut&c=collection&t=cc",
                                               "displayText": "1 中 cc", "label": "1 中 cc"}))
        self.assertEqual(got[1][:2], ("2", "中 web"))
        # 只有 YouTube 的主题：这一行直接打开 YouTube
        self.assertEqual(got[2], ("3", "中 yt", {"type": "uri", "label": "3 中 yt", "uri": "https://youtu.be/yt"}))

    def test_a_topic_replies_the_line_video_and_a_youtube_button_only_when_given(self):
        cat = catalog(("collection", [topic("cc", youtube=True), topic("web")]))
        video, button = answer("a=tut&c=collection&t=cc", cat, lang="en")
        self.assertEqual(video, {"type": "video", "originalContentUrl": "https://media.example/cc.mp4",
                                 "previewImageUrl": "https://media.example/cc.jpg"})
        action = button["contents"]["footer"]["contents"][0]["action"]
        self.assertEqual(action, {"type": "uri", "label": "Watch on YouTube", "uri": "https://youtu.be/cc"})
        self.assertEqual(answer("a=tut&c=collection&t=web", cat), [{"type": "video",
                                                                       "originalContentUrl": "https://media.example/web.mp4",
                                                                       "previewImageUrl": "https://media.example/web.jpg"}])

    def test_a_stale_category_or_topic_falls_back_to_the_menu(self):
        cat = catalog(("collection", [topic("cc")]))
        self.assertIsNone(answer("a=tut&c=purchase", cat))
        self.assertIsNone(answer("a=tut&c=collection&t=gone", cat))

    def test_is_action(self):
        for data in ("a=tut", "a=tut&c=collection", "a=tut&c=collection&t=cc"):
            self.assertTrue(tutorials.is_action(data), data)
        for data in ("a=tutx", "a=col&s=start", "", None):
            self.assertFalse(tutorials.is_action(data), data)

    def test_labels_fit_line(self):
        long = topic("cc")
        long["title"] = {lang: "ก" * 60 for lang in tutorials.LANGS}
        card, = answer("a=tut&c=collection", catalog(("collection", [long])))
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
