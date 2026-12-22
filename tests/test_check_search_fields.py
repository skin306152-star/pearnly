"""搜索字段闸门（S5 12-22）：自己写搜索条件的要登记，声明的字段要真有。"""
import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-search-fields.py"
spec = importlib.util.spec_from_file_location("check_search_fields", SCRIPT)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class Scan(unittest.TestCase):
    def found(self, source):
        return set(check.scan_python(source))

    def test_a_hand_written_search_is_found_in_each_shape(self):
        self.assertEqual(self.found('def a(q):\n    return [[f, "like", f"%{q}%"] for f in ("x", "y")]\n'), {"a"})
        self.assertEqual(self.found('def a(q):\n    return {"x": ["like", "%" + q + "%"]}\n'), {"a"})
        self.assertEqual(self.found('def a(q):\n    return sql("select 1 where x LIKE %(q)s", {"q": q})\n'), {"a"})
        self.assertEqual(self.found('def a(q):\n    return frappe.qb.from_(t).where(t.name.like(f"%{q}%"))\n'), {"a"})
        self.assertEqual(self.found('def a(rows, txt):\n    text = txt.casefold()\n'
                                    '    return [r for r in rows if text in r["name"].casefold()]\n'), {"a"})
        self.assertEqual(self.found('def a(ask):\n    needle = ask.get("search").lower()\n'
                                    '    return [r for r in rows if needle in f"{r}".lower()]\n'), {"a"})

    def test_an_inner_function_counts_as_the_outer_one(self):
        self.assertEqual(self.found('def outer(q):\n    def inner():\n        return [["x", "like", q]]\n    return inner\n'), {"outer"})

    def test_what_is_not_a_search_box_is_left_alone(self):
        self.assertEqual(self.found('"""where x like %s"""\ndef a(prefix):\n    "like %s"\n'
                                    '    return {"subject": ["like", f"{prefix}%"], "note": ["like", "CW-%"]}\n'), set())
        self.assertEqual(self.found('def header(cell, text):\n    return text in cell.casefold()\n'), set())
        self.assertEqual(self.found('def a(q):\n    return search_rules.document_filters("ERP Sale", q)\n'), set())


class Registry(unittest.TestCase):
    def test_unlisted_stale_repeated_and_unexplained_places_fail(self):
        found = {("a.py", "one"): 3, ("b.js", ""): 9}
        good = [{"reason": "why", "places": ["a.py::one", "b.js::"]}]
        self.assertEqual(check.registry_errors(found, good), [])
        self.assertIn("a.py:3 one", check.registry_errors(found, [{"reason": "why", "places": ["b.js::"]}])[0])
        self.assertIn("已经不在代码里", check.registry_errors({}, [{"reason": "why", "places": ["a.py::one"]}])[0])
        self.assertIn("没写理由", check.registry_errors(found, [{"reason": " ", "places": ["a.py::one", "b.js::"]}])[0])
        self.assertIn("重复", check.registry_errors(found, [*good, *good])[0])


class Fields(unittest.TestCase):
    def test_a_declared_field_must_exist_also_through_a_link(self):
        doctypes = {"Sale": {"no": {}, "customer": {"options": "Customer"}}, "Customer": {"tax_id": {}}}
        self.assertEqual(check.field_errors({"Sale": ("name", "no", "customer.tax_id")}, doctypes), [])
        self.assertEqual(len(check.field_errors({"Sale": ("gone", "customer.gone", "no.tax_id"), "Lost": ()}, doctypes)), 4)

    def test_the_repository_passes(self):
        self.assertEqual(check.main([]), 0)


if __name__ == "__main__":
    unittest.main()
