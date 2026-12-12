"""英文界面不露原值（主会话 12-12：出入库查看窗状态标签在英文下显示 void / submitted 算缺陷）。

页面拿原值当 msgid 翻（出入库列表状态列与查看窗状态标签 `__(status)`、库存流水「单据类型」`__(m.kind)`、采购 / 销售 Express 筛选
`__(value)` …）。术语表里这类行以前不带键、英文列就是原值本身，于是英文语言下原样露出。现在这类行带键（键 = 原值），英文列写正式叫法。
"""
import csv
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
RAW = re.compile(r"^[a-z][a-z_]*$")


COWORK = ROOT / "apps/pearnly_cowork/pearnly_cowork"


def glossary(app=APP):
    rows = []
    for line in (app / "i18n/messages.tsv").read_text(encoding="utf-8").splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) >= 4:
            rows.append(parts + [""] * (5 - len(parts)))
    return rows


def package(lang, app=APP):
    with (app / f"translations/{lang}.csv").open(encoding="utf-8") as handle:
        return {row[0]: row[1] for row in csv.reader(handle) if len(row) >= 2}


class RawValuesInEnglish(unittest.TestCase):
    def test_status_values_read_as_words_in_every_language(self):
        expected = {"draft": "Draft", "submitted": "Submitted", "void": "Voided", "completed": "Completed"}
        en = package("en")
        for value, word in expected.items():
            self.assertEqual(en.get(value), word, value)
        for lang, void in (("zh", "已作废"), ("th", "ยกเลิกแล้ว"), ("ja", "取消済み")):
            self.assertEqual(package(lang).get("void"), void)

    def test_movement_kinds_read_as_words_in_english(self):
        en = package("en")
        for value in ("stock_in", "stock_out", "purchase_in", "sale_out", "adjust", "count", "opening",
                      "transfer_in", "transfer_out", "sale", "refund"):
            self.assertTrue(en.get(value) and en[value] != value, value)

    def test_no_row_uses_a_raw_value_as_its_english_text(self):
        # 按类不分产品（主会话 12-12）：ERP 与 Cowork 两张术语表都守
        for app in (APP, COWORK):
            leaking = [row[0] for row in glossary(app) if RAW.match(row[0]) and not row[4]]
            self.assertEqual(leaking, [], f"{app.name}：无键行的英文列是原值，英文界面会原样露出；给这行加键（键 = 原值）并写英文叫法")
            same = [row[4] for row in glossary(app) if row[4] and RAW.match(row[4]) and row[0] == row[4]]
            self.assertEqual(same, [], f"{app.name}：带键行的英文列不能就是原值")

    def test_cowork_states_read_as_words_and_other_languages_are_unchanged(self):
        en = package("en", COWORK)
        for value, word in (("active", "Active"), ("closed", "Closed"), ("recognized", "Recognized"), ("saved", "Saved"),
                            ("held", "Pending Send"), ("keyword", "Search cards")):
            self.assertEqual(en.get(value), word, value)
        self.assertEqual(package("zh", COWORK).get("recognized"), "已识别")
        self.assertEqual(package("ja", COWORK).get("saved"),
                         next(row[3] for row in glossary(COWORK) if row[4] == "saved"))

    def test_raw_value_keys_get_no_english_alias_that_would_override_framework_words(self):
        import importlib.util
        import sys

        sys.path.insert(0, str(ROOT / "scripts"))  # i18n-build 引 i18n_glossary
        spec = importlib.util.spec_from_file_location("i18n_build_under_test", ROOT / "scripts/i18n-build.py")
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        items = [{"key": "image", "msgid": "image", "en": "Image", "zh": "图像", "th": "รูปภาพ", "ja": "画像"},
                 {"key": "trade.lines", "msgid": "trade.lines", "en": "Line Items", "zh": "物料明细", "th": "x", "ja": "y"}]
        self.assertEqual([row["en"] for row in build._aliases(items)], ["Line Items"])


if __name__ == "__main__":
    unittest.main()
