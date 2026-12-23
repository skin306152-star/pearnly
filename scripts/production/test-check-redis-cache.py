#!/usr/bin/env python3
"""部署前 redis-cache 读数（check-redis-cache.py）：判据、增量、没读到；离线，不连 Redis。"""
import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("check_redis_cache", HERE / "check-redis-cache.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

# 2026-12-24 线上的读数；登记条数当时没读，按 240 MB 折算
BAD = {"uptime_in_seconds": 2638334, "used_memory": 267527128, "maxmemory": 268435456, "evicted_keys": 404024,
       "keyspace_hits": 71064394, "keyspace_misses": 8130474, "tracking_total_keys": 300, "tracking_total_items": 6000000,
       "tracking_total_prefixes": 0, "tracking_clients": 40, "keys": 1400, "tracking_table_max_keys": 1000000}
GOOD = {**BAD, "used_memory": 30 * check.MIB, "tracking_total_items": 2000}


class RedisCache(unittest.TestCase):
    def verdicts(self, now, previous=None):
        rows, todo = check.report(now, previous)
        return {row[0]: row[2] for row in rows}, todo

    def test_the_state_that_made_sign_in_slow_is_flagged_and_names_the_registrations(self):
        marks, todo = self.verdicts(BAD)
        self.assertEqual((marks["已用 / 上限"], marks["挤掉的键"], marks["跟踪登记"]), ("要处理",) * 3)
        self.assertEqual(len(todo), 1)
        self.assertIn("跟踪登记在累积", todo[0])

    def test_after_the_clean_up_it_is_normal_even_though_the_total_evicted_stays_high(self):
        marks, todo = self.verdicts({**GOOD, "uptime_in_seconds": BAD["uptime_in_seconds"] + 86400}, BAD)
        self.assertEqual(todo, [])
        self.assertNotIn("要处理", marks.values())

    def test_full_without_evictions_is_normal_and_full_with_them_asks_for_more_room(self):
        later = {**GOOD, "used_memory": BAD["used_memory"], "uptime_in_seconds": BAD["uptime_in_seconds"] + 86400}
        self.assertEqual(self.verdicts(later, BAD)[1], [])
        _marks, todo = self.verdicts({**later, "evicted_keys": BAD["evicted_keys"] + 5000}, BAD)
        self.assertIn("调大上限", todo[0])

    def test_a_limit_left_lowered_is_flagged(self):
        self.assertIn("调回 1000000", self.verdicts({**GOOD, "tracking_table_max_keys": 1})[1][0])

    def test_a_restarted_redis_counts_from_its_start(self):
        label, delta = check.since({**GOOD, "uptime_in_seconds": 3600, "evicted_keys": 5}, BAD)
        self.assertEqual((label, delta["evicted_keys"]), ("启动以来", 5))

    def test_report_reads_saves_and_never_blocks(self):
        with tempfile.TemporaryDirectory() as folder:
            facts, saved = Path(folder, "now.txt"), Path(folder, "last.txt")
            facts.write_text("别的行\n__REDIS " + json.dumps(BAD) + "\n", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(check.main(["--report", str(facts), "--previous", str(saved), "--save", str(saved)]), 0)
                self.assertEqual(check.main(["--report", str(Path(folder, "none"))]), 2)
            self.assertIn("要处理", out.getvalue())
            self.assertEqual(check.load(saved), BAD)

    def test_collect_only_runs_three_read_commands(self):
        seen = []

        def run(command, **_kwargs):
            seen.append(command[4:])
            text = {"info": "".join(f"{k}:{BAD[k]}\r\n" for k in check.FIELDS), "dbsize": "1400\r\n",
                    "config": "tracking-table-max-keys\r\n1000000\r\n"}[command[4]]
            return subprocess.CompletedProcess(command, 0, text, "")

        with patch.object(check.subprocess, "run", run):
            self.assertEqual(check.collect(), BAD)
        self.assertEqual(seen, [["info"], ["dbsize"], ["config", "get", "tracking-table-max-keys"]])


if __name__ == "__main__":
    unittest.main()
