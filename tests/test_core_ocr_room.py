"""识别还能排几份（`execution.work.room`）：满了、暂停、名额库一时连不上都按没有名额（等着）；名额库没配的站点等不来，照交由受理说出原因。"""
import ast
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/execution/work.py"


class Deferred(Exception):
    pass


class RedisError(Exception):
    pass


def room(*, conf=None, store=True, site=0, everyone=0, active=0, client=None):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in ("limited", "room")]

    class Client:
        def zcount(self, key, _low, _high):
            return site if key.endswith(":me") else everyone

    conf = {**({"pearnly_ocr_budget_redis": "redis://x"} if store else {}), **(conf or {})}
    settings = types.SimpleNamespace(get=conf.get, maintenance_mode=conf.get("maintenance_mode"))
    scope = {
        "frappe": types.SimpleNamespace(conf=settings, db=types.SimpleNamespace(count=lambda *_a: active)),
        "budget": types.SimpleNamespace(config=lambda: {"tenant_pending": 50, "pending": 300}, PREFIX="p:", tenant=lambda: "me",
                                        redis=client or Client),
        "utcnow": lambda: datetime(2026, 12, 23), "timezone": timezone, "Deferred": Deferred, "RedisError": RedisError,
        "DT": "Work", "ACTIVE": ("queued",),
    }
    exec(compile(tree, str(SOURCE), "exec"), scope)
    return scope["room"]()


class RoomTests(unittest.TestCase):
    def test_what_is_taken_is_left_out(self):
        self.assertEqual(room(), 50)
        self.assertEqual(room(site=20, active=30), 20)
        self.assertEqual(room(everyone=290), 10)
        self.assertEqual(room(site=60), 0)

    def test_paused_or_unreachable_waits(self):
        def down():
            class Client:
                def zcount(self, *_a):
                    raise RedisError
            return Client()

        self.assertEqual(room(conf={"pearnly_ocr_paused": 1}), 0)
        self.assertEqual(room(conf={"maintenance_mode": 1}), 0)
        self.assertEqual(room(client=down), 0)

    def test_a_site_without_the_budget_store_is_handed_in_and_told_why(self):
        def missing():
            raise Deferred("capacity_not_configured")

        self.assertEqual(room(store=False, client=missing), 50)


if __name__ == "__main__":
    unittest.main()
