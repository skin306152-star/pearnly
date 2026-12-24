"""取号等锁各入口的第二、三层（12-02 用户认可的闭环：系统先自己等 / 再试，仍不行才提示，用原来那个按钮再交、不重填、只出一张；
后台的照「录入中」由系统下一轮自己再交）。`docs/work/2026-12-02-series-lock.md` ⑤⑥。

- LINE 卡片（ERP / Cowork）：「保存」/「取消」撞上等锁试过仍不行 → 「失败 · 请稍后重试」+ 快捷回复同一个按钮（同一张卡、同一个请求号）。
- Cowork 自动推（每 5 分钟扫描）：1205 / 冲突不记 failed，判定清回空，下一轮再判再推（`tests/test_cowork_da_tiers.py` 有行为断言）。

只读源码 + 把回复函数单独拿出来跑（替身 ``_``），不连库。

    python3 tests/test_series_lock_entries.py
"""
import ast
import pathlib
import unittest
from urllib.parse import parse_qs, urlencode

ROOT = pathlib.Path(__file__).resolve().parents[1]
ERP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
COWORK = ROOT / "apps/pearnly_cowork/pearnly_cowork"


def function(path, name):
    source = path.read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(source, node)
    raise AssertionError(f"{name} not in {path}")


def _run(path, name):
    scope = {"_": lambda text, *a, **k: text, "urlencode": urlencode}
    exec(function(path, name), scope)  # noqa: S102 — 仓库里自己的一个纯函数
    return scope[name]


class LineCardsAnswerTryAgainWithTheSameButton(unittest.TestCase):
    def check(self, message, action, label, name):
        self.assertEqual(message["text"], "Failed · Please try again later")  # 现成词条（核心词表四语都有），不新增文案
        [item] = message["quickReply"]["items"]
        self.assertEqual(item["action"]["type"], "postback")
        self.assertEqual((item["action"]["label"], item["action"]["displayText"]), (label, label))
        self.assertEqual(parse_qs(item["action"]["data"]), {"a": [action], "n": [name]})

    def test_erp_save_and_cancel(self):
        busy = _run(ERP / "integrations/line_cards.py", "busy")
        self.check(busy("LI-1"), "erp_save", "Save", "LI-1")
        self.check(busy("LI-1", cancel=True), "erp_cancel", "Cancel", "LI-1")

    def test_cowork_save_and_cancel(self):
        busy = _run(COWORK / "line/save.py", "_busy")
        self.check(busy("CWH-1"), "cowork_save", "Save", "CWH-1")
        self.check(busy("CWH-1", cancel=True), "cowork_cancel", "Cancel", "CWH-1")

    def test_the_buttons_are_the_ones_on_the_card(self):
        """快捷回复与卡片上的按钮是同一个动作（产品地图按字面量认入口）。"""
        cards = (ERP / "integrations/line_cards.py").read_text(encoding="utf-8")
        self.assertIn('urlencode({"a": "erp_save", "n": doc.name})', cards)
        self.assertIn('urlencode({"a": "erp_cancel", "n": doc.name})', cards)
        cowork = (COWORK / "line/cards.py").read_text(encoding="utf-8")
        self.assertIn('urlencode({"a": "cowork_save", "n": record.name})', cowork)
        self.assertIn('urlencode({"a": "cowork_cancel", "n": record.name})', cowork)


class LineSaveWaitsAndRetriesFirst(unittest.TestCase):
    def test_erp_card_save_retries_lock_waits_then_answers_with_the_button(self):
        # 存与回复拆开后（D-115：卡片「保存」时接着问、问完在那一步存，同一条存）整笔重来在 `_saved` 里，`_save_card` 经它存
        self.assertIn("_saved(name, act)", function(ERP / "integrations/handlers.py", "_save_card"))
        save = function(ERP / "integrations/handlers.py", "_saved")
        self.assertIn("conflicts.retried(act or intake.save_card, name, busy=True)", save)  # 第一层：等锁整笔重来
        exhausted = save.split("except (conflicts.Exhausted, conflicts.RollbackFailed):", 1)[1].split("except ", 1)[0]
        self.assertIn("frappe.db.rollback()", exhausted)  # 第三层：什么都没入账
        self.assertIn("line_cards.busy(name, cancel=act is not None)", exhausted)
        # 用尽先于「意外的错」接住：不再只回一句 Failed
        self.assertLess(save.index("conflicts.Exhausted"), save.index("except Exception"))

    def test_cowork_card_save_answers_with_the_button_on_a_lock_wait(self):
        save = function(COWORK / "line/save.py", "_save")
        self.assertIn("except (conflicts.Exhausted, conflicts.RollbackFailed):", save)
        unexpected = save.split("except Exception as error:", 1)[1]
        self.assertLess(unexpected.index("conflicts.is_busy(error)"), unexpected.index("log_error"))
        self.assertEqual(save.count("_busy(name, cancel)"), 3)


class ConversationDirectWriteStaysEntering(unittest.TestCase):
    def test_cc_push_hands_a_lock_wait_to_the_next_poll(self):
        push_one = function(ERP / "express/cc_tools.py", "_push_one")
        self.assertIn("if conflicts.is_busy(error) or conflicts.is_conflict(error):", push_one)
        self.assertIn("return {\"document\": document, **_later(kind, name)}", push_one)
        requeue = function(ERP / "express/push.py", "requeue")
        self.assertIn("for_update=True", requeue)  # 锁内按现值
        self.assertIn("not in contracts.OPEN_STATES or row.get(\"ledger_job\")", requeue)
        self.assertIn('_set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_reason": ""})', requeue)
        polled = function(ERP / "express/push.py", "_polled")  # 巡检认「排队中、没有件」
        self.assertIn("not row.ledger_job and (row.ledger_state == contracts.QUEUED", polled)


class AutomaticPushTriesAgainNextRound(unittest.TestCase):
    def test_the_sweep_does_not_mark_a_lock_wait_failed(self):
        run = function(COWORK / "push/automation/sweep.py", "run")
        self.assertLess(run.index("if _busy(error):"), run.index('_mark(row, "failed")'))
        later = function(COWORK / "push/automation/sweep.py", "_later")
        self.assertIn('record_assessment(row.name, cls="", tier="", reasons="", checked_at=None)', later)


if __name__ == "__main__":
    unittest.main()
