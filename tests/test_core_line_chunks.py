"""共用 LINE 发送：一次请求最多 5 个消息对象，超出的每 5 条一次请求，令牌只给第一次（12-18：全仓「超 5 条拆开发」只在共用层，
Cowork `line.ask.send`、ERP `line_out` 不再各写一份）。出卡入口一次放不下已翻页（`line_ui.more`），这里是兜底。

Run with Frappe installed. No Site, Redis or network: HTTP is replaced.
"""
import unittest
from unittest.mock import Mock, patch

from pearnly_core import line
from pearnly_core.line_ui import more


def messages(count):
    return [{"type": "text", "text": str(index)} for index in range(count)]


class Chunks(unittest.TestCase):
    def setUp(self):
        self.replies, self.pushes = [], []
        self.enterContext(patch.object(line, "_post_reply",
                                       side_effect=lambda token, rows: self.replies.append((token, rows)) or (True, 200, "")))
        self.enterContext(patch.object(line, "mirroring", return_value=False))
        self.enterContext(patch.object(line, "_feedback_settle"))
        self.enterContext(patch.object(line, "_count"))
        self.enterContext(patch.object(line, "_lane_sent"))
        self.enterContext(patch.object(line, "_headers", return_value={}))
        self.enterContext(patch.object(line, "_batch", return_value=None))

        def post(url, headers=None, json=None, timeout=None):
            self.pushes.append((dict(headers or {}), json["messages"]))
            return Mock(status_code=200, headers={})

        self.enterContext(patch.object(line.requests, "post", side_effect=post))

    def test_five_or_fewer_go_in_one_reply(self):
        self.assertTrue(line.reply_or_push("U1", messages(5), "tok"))
        self.assertEqual([(token, len(rows)) for token, rows in self.replies], [("tok", 5)])
        self.assertEqual(self.pushes, [])

    def test_more_than_five_reply_the_first_five_and_send_the_rest_in_fives(self):
        self.assertTrue(line.reply_or_push("U1", messages(12), "tok", retry_key="k1"))
        self.assertEqual([(token, len(rows)) for token, rows in self.replies], [("tok", 5)])
        self.assertEqual([len(rows) for _, rows in self.pushes], [5, 2])
        # 去重键只给最后一次请求：同一个键用两次，LINE 会把第二次当成重复
        self.assertEqual([headers.get("X-Line-Retry-Key") for headers, _ in self.pushes], [None, "k1"])
        self.assertEqual([row["text"] for _, rows in self.pushes for row in rows], [str(index) for index in range(5, 12)])

    def test_a_push_of_more_than_five_goes_in_fives(self):
        self.assertTrue(line.push("U1", messages(7)))
        self.assertEqual([len(rows) for _, rows in self.pushes], [5, 2])

    def test_the_paging_helper_leaves_room_for_the_continue_message(self):
        self.assertFalse(more.full(messages(2), 2))  # 2 + 2 + 【继续】= 5
        self.assertTrue(more.full(messages(3), 2))
        self.assertFalse(more.full(messages(3), 1))
        self.assertTrue(more.full(messages(4), 1))
        with patch.object(more, "_", side_effect=lambda text, *a, **k: text):
            message = more.message(3, "a=x&v=more&n=3")
        self.assertEqual(message["text"], "3 more documents")
        self.assertEqual(message["quickReply"]["items"][0]["action"]["data"], "a=x&v=more&n=3")


if __name__ == "__main__":
    unittest.main()
