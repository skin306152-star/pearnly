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
        self.held = []
        self.enterContext(patch.object(line, "_hold", side_effect=lambda to, rows: self.held.append(list(rows)) or True))

    def test_five_or_fewer_go_in_one_reply(self):
        self.assertTrue(line.reply_or_push("U1", messages(5), "tok"))
        self.assertEqual([(token, len(rows)) for token, rows in self.replies], [("tok", 5)])
        self.assertEqual(self.pushes, [])

    def test_more_than_five_reply_the_first_five_and_hold_the_rest(self):
        """12-18 起不推：第一次请求用令牌回前 5 条，其余进本人的待取箱。"""
        self.assertTrue(line.reply_or_push("U1", messages(12), "tok", retry_key="k1"))
        self.assertEqual([(token, len(rows)) for token, rows in self.replies], [("tok", 5)])
        self.assertEqual(self.pushes, [])
        self.assertEqual([row["text"] for rows in self.held for row in rows], [str(index) for index in range(5, 12)])

    def test_an_allowed_push_of_more_than_five_goes_in_fives(self):
        """登记的推送例外照推：每 5 条一次请求，去重键只给最后一次（同一个键用两次，LINE 会把第二次当成重复）。"""
        self.assertTrue(line.push("U1", messages(7), retry_key="k1", allow="saved-result-late"))
        self.assertEqual([len(rows) for _, rows in self.pushes], [5, 2])
        self.assertEqual([headers.get("X-Line-Retry-Key") for headers, _ in self.pushes], [None, "k1"])

    def test_a_push_outside_the_allowed_list_is_held(self):
        self.assertTrue(line.push("U1", messages(7)))
        self.assertEqual(self.pushes, [])
        self.assertEqual([len(rows) for rows in self.held], [7])

    def page(self, sizes, carry=None, question_at=None):
        """排着的几张，每张出 ``sizes[i]`` 条（``question_at``：第几张出的是题）。回 (这一页, carry, 剩下几张)。"""
        queue, asking = list(range(len(sizes))), [False]

        def start_next():
            index = queue.pop(0)
            asking[0] = index == question_at
            return [{"type": "text", "text": f"{index}.{part}"} for part in range(sizes[index])]

        with patch.object(more, "_", side_effect=lambda text, *a, **k: text):
            page, carry = more.fill([], start_next, lambda: asking[0], lambda: len(queue),
                                    lambda count: f"a=x&v=more&n={count}", carry)
        return page, carry, len(queue)

    def test_pages_are_filled_by_real_message_counts(self):
        page, carry, left = self.page([1] * 7)
        self.assertEqual([m["text"] for m in page], ["0.0", "1.0", "2.0", "3.0", "{0} more documents".format(3)])
        self.assertEqual(page[-1]["quickReply"]["items"][0]["action"]["data"], "a=x&v=more&n=3")
        self.assertEqual((carry, left), (None, 3))
        page, carry, left = self.page([1, 1, 1, 2, 1])  # 第 4 张两条装不下：整张留到下一页
        self.assertEqual([m["text"] for m in page[:3]], ["0.0", "1.0", "2.0"])
        self.assertEqual(page[3]["text"], "{0} more documents".format(2))
        self.assertEqual([m["text"] for m in carry], ["3.0", "3.1"])
        self.assertEqual(left, 1)
        page, carry, left = self.page([1, 1], carry=[{"type": "text", "text": "c"}] * 2)  # 留下的先出
        self.assertEqual([m["text"] for m in page], ["c", "c", "0.0", "1.0"])
        self.assertEqual((carry, left), (None, 0))
        page, carry, left = self.page([1, 1, 1, 1, 1], question_at=2)  # 停在题上：题是最后一条，没有【继续】
        self.assertEqual([m["text"] for m in page], ["0.0", "1.0", "2.0"])
        self.assertEqual(left, 2)
        with patch.object(more, "_", side_effect=lambda text, *a, **k: text):  # 已以【继续】收尾的一页（写回前又并进新票再装）：原样不动
            ended = [{"type": "text", "text": "x"}] * 4 + [more.message(3, "a=x&v=more&n=3")]
            self.assertEqual(more.fill(ended, lambda: [{"type": "text"}], lambda: False, lambda: 2, str), (ended, None))
        self.assertTrue(all(len(self.page(sizes)[0]) <= more.LIMIT for sizes in ([2] * 6, [1, 2] * 4, [2, 1] * 4)))

if __name__ == "__main__":
    unittest.main()
