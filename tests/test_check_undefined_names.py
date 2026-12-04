"""未定义名闸门（scripts/check-undefined-names.py）：读了整个文件都没定义的名字就拦，别的写法不误报；本仓当前为零。"""
import importlib.util
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("check_undefined_names", ROOT / "scripts/check-undefined-names.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def found(source):
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "sample.py"
        path.write_text(source, encoding="utf-8")
        return [name for _line, name in check.undefined(path)]


class UndefinedNames(unittest.TestCase):
    def test_a_constant_deleted_but_still_read_is_caught(self):
        # 12-04：purchasing.service 的 LIST_FIELDS 被误删后，两个白名单接口一调就 NameError
        self.assertEqual(found("def list_rows():\n    return list(LIST_FIELDS)\n"), ["LIST_FIELDS"])

    def test_everything_defined_somewhere_in_the_file_passes(self):
        source = ("import os\nfrom a.b import c as d\nX = 1\n"
                  "def f(arg, *rest, key=None, **more):\n"
                  "    for i, (j, k) in enumerate([]):\n        pass\n"
                  "    with open(os.devnull) as handle:\n        pass\n"
                  "    try:\n        pass\n    except ValueError as error:\n        pass\n"
                  "    rows = [n for n in range(3) if (m := n)]\n"
                  "    return X, d, arg, rest, key, more, i, j, k, handle, error, rows, m, __file__, len, _\n"
                  "class C:\n    pass\nprint(C, f)\n")
        self.assertEqual(found(source), [])

    def test_a_name_left_in_all_after_its_function_was_deleted_is_caught(self):
        # 12-04：companies.ledger 的 proposals 10-19 已删，__all__ 里还列着
        self.assertEqual(found('def month():\n    pass\n__all__ = ["month", "proposals"]\n'), ["proposals"])
        self.assertEqual(found('X = 1\n__all__ = ("X",)\n__all__ += ["X"]\n'), [])

    def test_star_imports_and_syntax_errors_are_left_to_other_checks(self):
        self.assertEqual(found("from x import *\nprint(anything)\n"), [])
        self.assertEqual(found("def broken(:\n"), [])

    def test_this_repository_has_none(self):
        problems = [(path, line, name) for path in check.files(["apps", "scripts", "tests", "companion"])
                    for line, name in check.undefined(path)]
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
