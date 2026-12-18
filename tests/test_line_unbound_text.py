"""未绑定的人在 LINE 里发普通文字：回「请先绑定」，只有像绑定码（6 位）的才去核码（12-16 真机：解绑后照常发消息回了「绑定码无效」）。

三个产品（ERP / Cowork / DMS）的 LINE 入口同一处：判据只在 `pearnly_core.line_binding.looks_like_code` 一份。
回复都走事件带来的 replyToken（reply），不用 push。

Run with Frappe installed (candidate image). No Site, database, LINE, Redis or network.
"""
import unittest
from unittest.mock import MagicMock, patch

import frappe  # noqa: F401  （候选镜像里才有）

from pearnly_core import line_binding


def _same(text, *args, **kwargs):
    return text


class LooksLikeCode(unittest.TestCase):
    def test_shape(self):
        for text in ("123456", " 012345 ", "ab12cd"):
            self.assertTrue(line_binding.looks_like_code(text), text)
        # 6 位字母数字以外一律不是码：泰文、中文、中间带空格、长短不对、全角数字
        for text in ("", "hello", "สวัสดี", "你好", "12345", "1234567", "12 456", "เมนู", "１２３４５６", "12345６"):
            self.assertFalse(line_binding.looks_like_code(text), text)

    def test_a_real_code_is_looked_up_trimmed_and_upper_case_as_before(self):
        """真绑定码的大小写、前后空格照原核码逻辑：去空格、转大写后按码查（与改前同一处理）。"""
        store = MagicMock(**{"make_key.return_value": "k", "eval.return_value": 1})
        db = MagicMock(**{"sql.return_value": [], "get_value.return_value": 1})
        for typed, looked_up in ((" ab12cd ", "AB12CD"), ("012345\n", "012345"), ("Ab12Cd", "AB12CD")):
            with patch.object(line_binding.pearnly_state, "store", return_value=store), \
                    patch.object(line_binding.frappe, "db", db, create=True):
                self.assertIsNone(line_binding.consume_bind_code(typed, line_user_id="U1"))
            self.assertEqual(db.sql.call_args.args[1], (looked_up,), typed)

    def test_consume_skips_non_codes_without_touching_the_store(self):
        with patch.object(line_binding.pearnly_state, "store", side_effect=AssertionError("store touched")):
            self.assertIsNone(line_binding.consume_bind_code("hello", line_user_id="U1"))


class Products(unittest.TestCase):
    def setUp(self):
        self.replies = []
        self.consumed = []
        self.enterContext(patch("pearnly_core.line.reply",
                                side_effect=lambda token, messages, **kw: self.replies.append((token, messages)) or True))
        self.enterContext(patch.object(line_binding, "user_of", return_value=None))
        self.enterContext(patch.object(line_binding, "consume_bind_code",
                                       side_effect=lambda code, **kw: self.consumed.append(code)))

    def _text(self):
        token, messages = self.replies[-1]
        self.assertEqual(token, "tok")  # reply，不是 push
        return messages[0]["text"]

    def test_erp(self):
        from pearnly_erp_portal.integrations import handlers, line_out

        self.enterContext(patch.object(handlers, "_", _same))
        self.enterContext(patch.object(line_out, "reply",
                                       side_effect=lambda token, messages, **kw: self.replies.append((token, messages))))
        event = {"type": "message", "replyToken": "tok", "source": {"userId": "U1"}}
        handlers._handle(dict(event, message={"type": "text", "text": "hello"}))
        self.assertEqual((self._text(), self.consumed), ("Bind this account first", []))
        handlers._handle(dict(event, message={"type": "text", "text": "123456"}))
        self.assertEqual((self._text(), self.consumed), ("That code is not valid", ["123456"]))
        handlers._handle(dict(event, message={"type": "text", "text": "你好"}))
        self.assertEqual((self._text(), self.consumed), ("Bind this account first", ["123456"]))

    def test_cowork(self):
        from pearnly_cowork.line import handlers

        self.enterContext(patch.object(handlers, "_", _same))
        event = {"type": "message", "replyToken": "tok"}
        handlers._handle(dict(event, message={"type": "text", "text": "สวัสดีครับ"}), "U1")
        self.assertEqual((self._text(), self.consumed), ("Bind this account first", []))
        handlers._handle(dict(event, message={"type": "text", "text": "ab12cd"}), "U1")
        self.assertEqual((self._text(), self.consumed), ("That code is not valid", ["ab12cd"]))

    def test_dms(self):
        from pearnly_dms.line import cards, handlers

        handlers._handle_text("U1", "hello", "tok")
        self.assertEqual((self._text(), self.consumed), (cards.MSG_BIND_NEED, []))
        handlers._handle_text("U1", "123456", "tok")
        self.assertEqual((self._text(), self.consumed), (cards.MSG_BIND_BAD_CODE, ["123456"]))


if __name__ == "__main__":
    unittest.main()
