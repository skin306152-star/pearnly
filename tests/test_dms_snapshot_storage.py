"""Snapshot storage codec: compression round-trip, legacy rows, bound semantics.

2026-09-25 lesson: the rayong tenant's 15,135-customer snapshot was 22MB in one
row; `mariadb-dump` dropped the connection while backing it up and blocked two
releases, and reading it needed 800MB+ of memory. Large fields are compressed
now, but rows written before the change must still read.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_dms"))
sys.path.insert(0, str(ROOT / "apps"))

# `store` 模块顶层 `import frappe`，还牵到 pearnly_core 的凭据/锁工具。这里只测
# 编解码两个纯函数，所以给它们最小替身 —— 与 test_dms_connection_snapshots 同一手法。
fake_frappe = types.ModuleType("frappe")
fake_frappe._ = lambda text: text
fake_frappe.session = types.SimpleNamespace(user="admin@example.test")
fake_frappe.db = Mock()
fake_frappe.cache = Mock()
fake_frappe.conf = Mock()
fake_frappe.throw = Mock()
fake_frappe.PermissionError = PermissionError
fake_frappe.ValidationError = ValueError

core_endpoints = types.ModuleType("pearnly_core.endpoints")
core_endpoints.read_password = lambda *a, **k: ""
core_endpoints._quiet_decrypt = lambda: __import__("contextlib").nullcontext()
core_lock = types.ModuleType("pearnly_core.session_lock")
core_lock.dms_login_key = lambda url, user: f"{url}|{user}"
core_lock.account_lock = Mock()
core_lock.SessionLockUnavailable = RuntimeError
core = types.ModuleType("pearnly_core")

with patch.dict(sys.modules, {
    "frappe": fake_frappe,
    "pearnly_core": core,
    "pearnly_core.endpoints": core_endpoints,
    "pearnly_core.session_lock": core_lock,
}):
    from pearnly_dms.contracts.client_base import DmsClientError
    from pearnly_dms.snapshots import store


class SnapshotStorageTests(unittest.TestCase):
    def test_round_trip_is_lossless(self):
        data = {"customers": {str(i): {"fields": {"txtname": "customer %d" % i}} for i in range(500)}}
        stored = store._dump_big(data)
        self.assertTrue(stored.startswith(store._GZ), "large fields carry the compression marker")
        self.assertEqual(store._load_big(stored), data)

    def test_compression_actually_shrinks_a_large_snapshot(self):
        data = {"customers": {str(i): {"fields": {"id": "1103702587460", "name": "synthetic name",
                                                  "addr": "250/75 synthetic road, bangkok"}}
                              for i in range(2000)}}
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        stored = store._dump_big(data)
        self.assertLess(len(stored), len(raw.encode("utf-8")) / 2,
                        "without real shrinkage a backup is still dragged down by one huge row")

    def test_rows_written_before_the_change_still_read(self):
        plain = json.dumps({"customers": {"1": {"fields": {}}}}, ensure_ascii=False)
        self.assertFalse(plain.startswith(store._GZ))
        self.assertEqual(store._load_big(plain), {"customers": {"1": {"fields": {}}}})
        self.assertIsNone(store._load_big(""))
        self.assertIsNone(store._load_big(None))

    def test_bound_applies_to_the_bytes_that_land_in_the_row(self):
        # 12-22：按落库的字节算（MariaDB 一个包 64M，一行三格）。以前按压缩前 24MB 算，1.5 万客户就用到 92%。
        self.assertLess(3 * store.MAX_STORED_BYTES, 64 * 1024 * 1024)
        import random

        rng = random.Random(1)
        with patch.object(store, "MAX_STORED_BYTES", 64 * 1024):
            store._dump_big({"blob": "x" * (200 * 1024)})   # 压缩后很小：照收
            noise = {"blob": "".join(rng.choice("0123456789abcdef") for _ in range(200 * 1024))}
            with self.assertRaises(DmsClientError) as raised:
                store._dump_big(noise)
        self.assertEqual(raised.exception.error_code, "ERR_DMS_SNAPSHOT_TOO_LARGE")

    def test_the_most_customers_the_reader_accepts_fit_in_one_field(self):
        # 读取端的防呆阀放行多少位，存储就要放得下多少位（每位约 1.5KB，姓名证号电话地址各不相同）
        import random

        from pearnly_dms.client.snapshot_reader import SnapshotLimits

        rng = random.Random(7)
        thai = "กขคงจฉชซญดตถทธนบปผฝพฟภมยรลวศษสหอ"
        word = lambda n: "".join(rng.choice(thai) for _ in range(n))
        fields = [f"txt{name}" for name in "code name surname people tel mobile line addr moo soi road sub dist prov zip birth job note bank acc".split()]
        customers = {str(i): {**{field: "" for field in fields}, "cuscode": f"C{i:06d}", "name": word(12), "surname": word(16),
                              "people_id": str(rng.randrange(10 ** 12, 10 ** 13)), "tel": str(rng.randrange(10 ** 9)),
                              "addr": word(40), "acc": str(rng.randrange(10 ** 10)), "pad": "0" * 700}
                     for i in range(SnapshotLimits().max_customers)}
        self.assertGreater(len(json.dumps(customers, ensure_ascii=False).encode()), 24 * 1024 * 1024)
        store._dump_big({"customers": customers})

    def test_a_full_snapshot_is_reported_once_a_day_and_other_failures_are_not(self):
        cache = Mock(get_value=Mock(side_effect=[None, 1]))
        with patch.object(store.frappe, "cache", cache), patch.object(store.frappe, "log_error", create=True) as logged, \
                patch.object(store, "endpoint_name", side_effect=str):
            full = DmsClientError("full", store.TOO_LARGE)
            self.assertTrue(store.report_too_large(full, "EP"))
            self.assertTrue(store.report_too_large(full, "EP"))
            self.assertFalse(store.report_too_large(DmsClientError("x", "ERR_AUTH"), "EP"))
            self.assertFalse(store.report_too_large(ValueError("x"), "EP"))
        self.assertEqual(logged.call_count, 1)
        self.assertTrue(logged.call_args.kwargs["defer_insert"])


class FakeCacheDatabase:
    """`store._cache_connection` 里那条私有连接：按名字存行，记下每次 UPDATE。"""

    def __init__(self, rows):
        self.rows = rows
        self.updates = []

    def sql(self, query, values=None, as_dict=False):
        if query.startswith("SELECT payload"):
            row = self.rows.get(values)
            return [types.SimpleNamespace(payload=row)] if row is not None else []
        if query.startswith("UPDATE"):
            payload, generation, name = values
            self.rows[name] = payload
            self.updates.append(name)
            return []
        raise AssertionError(query)


class CustomerAuxAndProbeTests(unittest.TestCase):
    """12-19：客户组小表单独换（G4）、客户编号探读的起点与位置合并（G1）。"""

    def setUp(self):
        self.enterContext(patch.object(store, "scope", return_value="k"))

    def connection(self, database):
        from contextlib import contextmanager

        @contextmanager
        def open_():
            yield database
        return patch.object(store, "_cache_connection", open_)

    def test_only_the_small_tables_and_the_prefix_list_are_replaced(self):
        customers = {"customers": {"7": {"name": "x"}}, "prefixes": [["1", "old"]],
                     "catalogues": {"prefix": {"1": {"fields": {"txtprefixname": "old"}}}, "car": {"9": {}}}}
        index = {"index": {"7": {}}, "prefixes": [["1", "old"]]}
        database = FakeCacheDatabase({store._name("k", "customers"): store._dump_big(customers),
                                      store._name("k", "customer_index"): store._dump_big(index)})
        catalogues = {"prefix": {"1": {"fields": {"txtprefixname": "นาย"}}, "2": {"fields": {"txtprefixname": "นาง"}}},
                      "branchcus": {}, "cusbank": {}}
        with self.connection(database):
            replaced = store.replace_customer_aux("EP", catalogues, expected_scope="k")
        self.assertEqual(replaced, ["customers", "customer_index"])
        after = store._load_big(database.rows[store._name("k", "customers")])
        self.assertEqual(after["prefixes"], [["1", "นาย"], ["2", "นาง"]])
        self.assertEqual(after["customers"], {"7": {"name": "x"}}, "customer data untouched")
        self.assertEqual(after["catalogues"]["car"], {"9": {}})
        self.assertEqual(store._load_big(database.rows[store._name("k", "customer_index")])["prefixes"][1], ["2", "นาง"])

    def test_an_empty_prefix_table_replaces_nothing(self):
        database = FakeCacheDatabase({})
        with self.connection(database), self.assertRaises(store.SnapshotUnavailable):
            store.replace_customer_aux("EP", {"prefix": {}})
        self.assertEqual(database.updates, [])

    def test_a_dataset_not_yet_published_is_skipped(self):
        database = FakeCacheDatabase({store._name("k", "customer_index"): store._dump_big({"index": {}, "prefixes": []})})
        with self.connection(database):
            replaced = store.replace_customer_aux("EP", {"prefix": {"1": {"fields": {"txtprefixname": "นาย"}}}})
        self.assertEqual(replaced, ["customer_index"])

    def test_the_probe_position_only_moves_forward_when_two_writers_meet(self):
        merged = store._furthest({"modules": {}, "customer_probe": {"next": 120}},
                                 {"modules": {}, "customer_probe": {"next": 110, "count": 5}})
        self.assertEqual(merged["customer_probe"]["next"], 120)

    def test_the_probe_starts_after_the_full_scan_not_after_an_overlay(self):
        """审查 12-19：补充层里更大的编号不能当起点，否则中间没读到的那几位被跳过。"""
        fake_frappe.db.get_value = Mock(return_value=store._dump_big({"customers": {"98": {}, "99": {}, "x": {}}}))
        with patch.object(store, "overlay_customer_ids", return_value=("105",)):
            self.assertEqual(store.customer_max_id("EP"), 99)

    def test_a_probed_customer_goes_into_the_full_group_only(self):
        name = store._name("k", "customers")
        database = FakeCacheDatabase({name: store._dump_big({"customers": {"99": {}}})})
        with self.connection(database):
            self.assertTrue(store.probed_customer("EP", "100", {"cuscode": "C100"}, expected_scope="k"))
        self.assertEqual(store._load_big(database.rows[name])["customers"]["100"],
                         {"cuscode": "C100", "customer_id": "100"})
        self.assertEqual(database.updates, [name], "the overlays column is never written")

    def test_no_full_group_means_nothing_is_written(self):
        with self.connection(FakeCacheDatabase({})):
            self.assertFalse(store.probed_customer("EP", "100", {"cuscode": "C100"}))

if __name__ == "__main__":
    unittest.main()
