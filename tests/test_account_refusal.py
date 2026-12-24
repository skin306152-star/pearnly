"""「科目不能记账」两句（`express_rules.push.account_refusal`，用户 12-11 / 12-14 定）：自己选的 / 账套设置的分开说、带科目代码；
原文的写法对着 CC 桌面版源码核，Cowork 网页列表的同一套认法对着服务端核。纯函数。

    python3 tests/test_account_refusal.py
"""
import csv
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
from pearnly_core.express_rules.push import account_refusal as r  # noqa: E402

ROWS = list(csv.DictReader((ROOT / "apps/pearnly_core/pearnly_core/i18n/messages.tsv").open(encoding="utf-8"), delimiter="\t",
                           quoting=csv.QUOTE_NONE))
WORDS = {row["key"]: row for row in ROWS if row.get("key")}
SETTINGS = {
    "deferred input VAT account '1155-02' (ISINFO.ACCNUM28) is not postable": "未到期进项税科目 1155-02 在 Express 中不能记账，请在 Express 中改为可记账的科目",
    "deferred output VAT account '2135-02' (ISINFO.ACCNUM27) is not postable": "未到期销项税科目 2135-02 在 Express 中不能记账，请在 Express 中改为可记账的科目",
    "deferred input VAT account '' (ISINFO.ACCNUM28) is not postable": "未到期进项税科目 在 Express 中不能记账，请在 Express 中改为可记账的科目",
    "the cash account of this account set '1111-01' is not postable": "现金科目 1111-01 在 Express 中不能记账，请在 Express 中改为可记账的科目",
    "payment method 'TR': account '1112-01' is not postable": "付款方式科目 1112-01 在 Express 中不能记账，请在 Express 中改为可记账的科目",
    "customer 'C001' has no receivable account and ISINFO.ACCNUM02 is empty": "应收科目 在 Express 中不能记账，请在 Express 中改为可记账的科目",
}
CHOSEN = ["cash account '11-01' is not a postable account", "receiving account '11-01' is not a postable account",
          "OU account '11-01' is not a postable account"]


def said(text, lang="zh"):
    return r.account_refusal(text, lambda key: WORDS[key][lang])


class Words(unittest.TestCase):
    def test_an_account_from_the_ledger_settings_names_its_use_and_code(self):
        for raw, wanted in SETTINGS.items():
            self.assertEqual(said(f"[{r.CODE}] {raw}"), wanted)

    def test_an_account_the_user_chose_asks_for_another(self):
        for raw in CHOSEN:
            self.assertEqual(said(f"[{r.CODE}] {raw}"), "所选科目 11-01 在 Express 中不能记账，请另选科目")

    def test_a_payment_method_changed_in_express_asks_to_submit_again(self):
        self.assertEqual(said(f"[{r.CODE}] payment method 'TR': its account changed"), "付款方式 TR 在 Express 中的科目已变更，请重新提交")

    def test_four_languages_carry_the_code(self):
        for lang in ("en", "zh", "th", "ja"):
            for raw in (CHOSEN[0], next(iter(SETTINGS))):
                text = said(f"[{r.CODE}] {raw}", lang)
                self.assertRegex(text, r"11-01|1155-02")
                self.assertNotIn("{", text)

    def test_anything_else_is_left_to_the_product(self):
        for raw in ("", None, f"[{r.CODE}]", f"[{r.CODE}] something new", "[STOCK_INSUFFICIENT] cash account '1' is not a postable account"):
            self.assertEqual(said(raw), "")


class DeployedVersions(unittest.TestCase):
    """线上在跑的 CC 桌面版 1.12.27（197814a22）与 1.12.49（a24afe6d8）回报的原文，两版一样；改本仓源码也不许丢掉这些写法。"""

    REPORTED = [*SETTINGS, *CHOSEN, "customer 'ก001' has no receivable account and ISINFO.ACCNUM01 is empty",
                "receiving account '11-02-01-00' is not a postable account", "PU account '51-01' is not a postable account"]

    def test_every_sentence_they_report_is_recognised(self):
        for raw in self.REPORTED:
            text = said(f"[{r.CODE}] {raw}", "th")
            self.assertTrue(text, raw)
            self.assertNotIn(raw, text)

    def test_a_blank_or_missing_code_falls_back(self):
        for raw in ("cash account '' is not a postable account", "receiving account None is not a postable account"):
            self.assertEqual(said(f"[{r.CODE}] {raw}"), "")

    def test_the_thai_names_are_the_ones_in_the_express_chart(self):
        self.assertEqual(WORDS["express.account.use.deferred_input_vat"]["th"], "ภาษีซื้อ-ยังไม่ถึงกำหนด")
        self.assertEqual(WORDS["express.account.use.deferred_output_vat"]["th"], "ภาษีขาย-รอเรียกเก็บ")


class Contracts(unittest.TestCase):
    def test_the_desktop_still_writes_these_sentences(self):
        source = "".join((ROOT / "companion/src/companion" / name).read_text(encoding="utf-8")
                         for name in ("dbf_writer.py", "dbf_sales.py", "dbf_receipt.py", "dbf_stock.py", "guided.py", "pos_journal.py"))
        for piece in ("deferred input VAT account {deferred_vat!r}", "deferred output VAT account {deferred_vat!r}",
                      "has no receivable account and", "cash account {cash!r} is not a postable account",
                      "receiving account {row.get('acc')!r} is not a postable account", "account {account!r} is not a postable account"):
            self.assertIn(piece, source)

    def test_the_cowork_list_reads_the_same_sentences(self):
        page = (ROOT / "apps/pearnly_cowork/pearnly_cowork/public/desk/intake-upload.js").read_text(encoding="utf-8")
        for use, pattern in r.SETTINGS:
            self.assertRegex(page, re.escape(f'["{use}", /{pattern.pattern}/]'))
        self.assertIn(f"/{r.CHOSEN.pattern}/", page)
        self.assertIn(f"/{r.CHANGED.pattern}/", page)
        self.assertIn(f'__("{r.CHANGED_KEY}"', page)
        self.assertIn(f'__("{r.SETTING_KEY}"', page)
        self.assertIn(f'__("{r.CHOSEN_KEY}"', page)


if __name__ == "__main__":
    unittest.main()
