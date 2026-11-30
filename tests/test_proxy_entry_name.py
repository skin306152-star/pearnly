"""代录旧称守卫：CC 在 Express / MR.ERP 窗口里替人逐张录单的模式，对用户只叫「代录」（用户 2026-11-30：「要统一改成代录，
实操不要再出现」）。四语统一叫法（主会话 11-30 定）：代录 / Proxy entry（任务 proxy entry task）/ บันทึกแทน（任务 งานบันทึกแทน）/
代行入力。记录：docs/work/2026-11-30-rename-handson-to-dailu.md。

旧叫法「实操 / Hands-on / hands-on task / operator task / operator entry / Operator Ledgers / ทำใน Express」不许出现在用户看得到
的地方，基线 0、不设豁免：

  1. 各 App 术语表的四列文案与翻译包的译文列（生成器只合并不删，改了 msgid 的旧行要删干净）；
  2. 代码里交给翻译层的英文 msgid 若带旧称，要有不带旧称的英文译文；
  3. CC 网页文案（i18n.ts 与其余 ts / tsx 的字面量）、CC 桌面版程序文案（i18n.py）、DocType 的 label / description、
     Keycloak 主题、官网源文件；
  4. CC（模型）读到的字符串：工具说明、步骤名、系统提示词等（AST，去掉文档字符串）——模型会照着转述。这里只拦「实操 /
     hands-on / ทำใน Express」：「operator task / operator entry / operator mode」是给模型的内部叫法，提示词另有一句不许这样
     对用户说（express_operator.tasks.thread_note），改它是提示词变量，主会话 11-30 定本次不动。

内部标识不算：键名 op.handsOn、模块 express_operator、DocType 名 Pearnly Express Operator Task、mode 值 operator 都不改，
英文只拦独立成词、与 `_ . / \\ - :` 不相连的写法。界面文案闸门（scripts/check-copy.py）的 R-OPNAME 复用这里的 SHOWN 与 offending。
"""
import ast
import csv
import importlib.util
import json
import os
import pathlib
import re
import unittest
import warnings

unittest.TestCase.maxDiff = None
ROOT = pathlib.Path(__file__).resolve().parents[1]
APPS = sorted(p.parent.parent for p in ROOT.glob("apps/*/*/i18n/messages.tsv"))

_EDGE_L = r"(?<![\w./\\:-])"
_EDGE_R = r"(?![\w./\\:-])"
_CJK_TH = r"实操|ทำใน Express"
# 用户看的文案：连 operator task / entry / ledger / mode 也拦
SHOWN = re.compile(_CJK_TH + "|(?i:" + _EDGE_L + r"(?:hands[- ]on|operator (?:tasks?|entry|entries|ledgers?|mode))" + _EDGE_R + ")")
# 给模型的字符串：operator task / entry / mode 是给模型的内部叫法（见文件头第 4 条）
PROMPT = re.compile(_CJK_TH + "|(?i:" + _EDGE_L + r"hands[- ]on" + _EDGE_R + ")")


def offending(text, pattern=SHOWN):
    """第一处旧称；没有就是 None。"""
    found = pattern.search(text or "")
    return found.group(0) if found else None


def _docstrings(tree) -> set:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None) or []
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                found.add(id(body[0].value))
    return found


def python_strings(path):
    """文件里的字符串常量（行号, 文字），不含文档字符串与注释。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            yield node.lineno, node.value


LITERAL = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|`(?:[^`\\]|\\.)*`')


def ts_literals(path):
    src = path.read_text(encoding="utf-8")
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"(?m)^\s*//.*$", "", src)
    return [match.group(0)[1:-1] for match in LITERAL.finditer(src)]


class Glossaries(unittest.TestCase):
    def test_glossaries_show_only_the_new_name(self):
        bad = []
        for app in APPS:
            path = app / "i18n" / "messages.tsv"
            with path.open(encoding="utf-8", newline="") as handle:
                for line, row in enumerate(csv.DictReader(handle, delimiter="\t"), start=2):
                    for lang in ("en", "zh", "th", "ja"):
                        hit = offending(row.get(lang) or "")
                        if hit:
                            bad.append(f"{path.relative_to(ROOT)}:{line} {lang} «{hit}»")
        self.assertEqual(bad, [], "术语表里有代录旧称：代录 / Proxy entry / บันทึกแทน / 代行入力")

    def test_translation_packs_have_no_leftover_old_rows(self):
        bad = []
        for app in APPS:
            for path in sorted((app / "translations").glob("*.csv")):
                with path.open(encoding="utf-8", newline="") as handle:
                    for row in csv.reader(handle):
                        if len(row) >= 2 and offending(row[1]):
                            bad.append(f"{path.relative_to(ROOT)} {row[0][:60]!r} «{offending(row[1])}»")
        self.assertEqual(bad, [], "翻译包里有带代录旧称的行：按 msgid 从四个 CSV 删掉残留行再生成")

    def test_old_named_msgids_are_shown_with_the_new_name(self):
        spec = importlib.util.spec_from_file_location("check_i18n", ROOT / "scripts/check-i18n.py")
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)
            msgids = {msgid: sorted(files)[0] for msgid, files in check.english_msgids().items()}
        shown = {}
        for app in APPS:
            with (app / "translations" / "en.csv").open(encoding="utf-8", newline="") as handle:
                for row in csv.reader(handle):
                    if len(row) >= 2 and row[0]:
                        shown.setdefault(row[0], []).append(row[1])
        bad = [f"{where}: {msgid!r} → {shown.get(msgid) or '没有英文译文'}"
               for msgid, where in sorted(msgids.items())
               if offending(msgid) and (not shown.get(msgid) or any(offending(text) for text in shown[msgid]))]
        self.assertEqual(bad, [], "带代录旧称的 msgid 要有不带旧称的英文译文")


class Surfaces(unittest.TestCase):
    def test_cc_page_copy(self):
        bad = []
        for base, dirs, files in os.walk(ROOT / "frontend"):
            dirs[:] = [d for d in dirs if d not in ("node_modules", "dist")]
            for name in sorted(files):
                if name.endswith((".ts", ".tsx", ".vue")):
                    path = pathlib.Path(base) / name
                    bad += [f"{path.relative_to(ROOT)} «{hit}» {text[:60]!r}" for text in ts_literals(path)
                            for hit in [offending(text)] if hit]
        self.assertEqual(bad, [])

    def test_cc_desktop_texts(self):
        path = ROOT / "companion/src/companion/i18n.py"
        bad = [f"i18n.py:{line} «{hit}»" for line, text in python_strings(path) for hit in [offending(text)] if hit]
        self.assertEqual(bad, [])

    def test_doctype_labels_and_descriptions(self):
        bad = []
        for path in sorted(ROOT.glob("apps/*/*/*/doctype/*/*.json")):
            doc = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict) or doc.get("doctype") != "DocType":
                continue
            items = [("", doc)] + [(f.get("fieldname", ""), f) for f in doc.get("fields") or [] if isinstance(f, dict)]
            for owner, item in items:
                for key in ("label", "description"):
                    hit = offending(str(item.get(key) or ""))
                    if hit:
                        bad.append(f"{path.relative_to(ROOT)} {owner}.{key} «{hit}»")
        self.assertEqual(bad, [])

    def test_keycloak_and_website(self):
        paths = sorted(ROOT.glob("infrastructure/keycloak/themes/*/*/messages/*.properties"))
        website = ROOT / "website"
        paths += sorted(website.glob("*.py")) + sorted(website.glob("*/*.html")) + sorted(website.glob("static/*.js"))
        bad = [f"{path.relative_to(ROOT)}:{n} «{hit}»" for path in paths
               for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
               for hit in [offending(line)] if hit]
        self.assertEqual(bad, [])


class WhatCcReads(unittest.TestCase):
    def test_model_facing_strings(self):
        # 产品与共用层的全部 Python 字符串常量（去掉文档字符串）：工具说明、步骤名、系统提示词、随消息带的说明都在里面
        bad = []
        for path in sorted(ROOT.glob("apps/*/*/**/*.py")):
            bad += [f"{path.relative_to(ROOT)}:{line} «{hit}» {text[:60]!r}" for line, text in python_strings(path)
                    for hit in [offending(text, PROMPT)] if hit]
        self.assertEqual(bad, [], "CC 读到旧称会照着转述；写 proxy entry")


class Guard(unittest.TestCase):
    def test_it_catches_the_old_names(self):
        for text in ("查看了实操任务", "MR.ERP 账套暂不支持实操", "Hands-on", "Checked the hands-on task",
                     "This operator task has expired.", "Operator Ledgers", "in an Express operator entry",
                     "งานทำใน Express", "ทำใน Express"):
            self.assertTrue(offending(text), text)
        for text in ("代录", "Proxy entry", "บันทึกแทน", "代行入力", "express_operator.api.task_list", "op.handsOn",
                     "operator_targets", "DMS Operator", "Operator Roster",
                     "แก้ไขใน Express", "Operator"):
            self.assertIsNone(offending(text), text)
        self.assertIsNone(offending("operator task", PROMPT))
        self.assertTrue(offending("hands-on entry", PROMPT))


if __name__ == "__main__":
    unittest.main()
