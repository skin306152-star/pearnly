#!/usr/bin/env python3
"""部署前生产机状态（check-host-state.py）：判据、增量、没读到、不带出文件名；离线。"""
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
spec = importlib.util.spec_from_file_location("check_host_state", HERE / "check-host-state.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

# 2026-12-24 线上的读数；登记条数当时没读，按 240 MB 折算
BAD = {"uptime_in_seconds": 2638334, "used_memory": 267527128, "maxmemory": 268435456, "evicted_keys": 404024,
       "keyspace_hits": 71064394, "keyspace_misses": 8130474, "tracking_total_keys": 300, "tracking_total_items": 6000000,
       "tracking_total_prefixes": 0, "tracking_clients": 40, "keys": 1400, "tracking_table_max_keys": 1000000}
GOOD = {**BAD, "used_memory": 30 * check.MIB, "tracking_total_items": 2000}
# 2026-12-24 线上的读数
GROWN = {"binlogs": 19600, "binlog_bytes": 37878 * check.MIB, "binlog_days": 82.8, "tables": [["tabCowork ERP Snapshot", 517 * check.MIB]],
         "disk_used": 88 * 1024 ** 3, "disk_total": 473 * 1024 ** 3, "images": 97, "volumes": 1087, "spare_volumes": 1053,
         "installers": 40, "installer_bytes": 6 * 1024 ** 3}
WHOLE = {"redis": BAD, "memory": {"swap_used": 7 * 1024 ** 3, "swap_total": 16 * 1024 ** 3, "available": 23 * 1024 ** 3,
                                  "stalled_seconds": 848, "up_seconds": 2638334},
         "backup": {"status": "ok", "at": "2026-12-23T17:00:00Z", "age_minutes": 60},
         "binlog": {"status": "failed", "at": "2026-12-23T17:55:00Z", "age_minutes": 5}, "growth": GROWN, "slow": {"whole": True, "top": []}}


class HostState(unittest.TestCase):
    def verdicts(self, now, previous=None):
        rows, todo = check.redis_report(now, previous)
        return {row[0]: row[2] for row in rows}, todo

    def test_the_state_that_made_sign_in_slow_is_flagged_and_names_the_registrations(self):
        marks, todo = self.verdicts(BAD)
        self.assertEqual((marks["缓存 已用 / 上限"], marks["缓存 挤掉的键"], marks["缓存 跟踪登记"]), ("要处理",) * 3)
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
            facts.write_text("别的行\n__HOST " + json.dumps(WHOLE) + "\n", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(check.main(["--report", str(facts), "--previous", str(saved), "--save", str(saved)]), 0)
                self.assertEqual(check.main(["--report", str(Path(folder, "none"))]), 2)
            self.assertIn("要处理", out.getvalue())
            self.assertEqual(check.load(saved), WHOLE)

    def test_collect_only_runs_three_read_commands(self):
        seen = []

        def run(command, **_kwargs):
            seen.append(command[4:])
            text = {"info": "".join(f"{k}:{BAD[k]}\r\n" for k in check.FIELDS), "dbsize": "1400\r\n",
                    "config": "tracking-table-max-keys\r\n1000000\r\n"}[command[4]]
            return subprocess.CompletedProcess(command, 0, text, "")

        with patch.object(check.subprocess, "run", run):
            self.assertEqual(check.redis_facts(), BAD)
        self.assertEqual(seen, [["info"], ["dbsize"], ["config", "get", "tracking-table-max-keys"]])

    def test_swap_backup_and_binlog_only_ask_to_look(self):
        rows, todo = check.report(WHOLE)
        marks = {row[0]: row[2] for row in rows}
        self.assertEqual((marks["交换区"], marks["最近一次备份"], marks["改动记录外送"]), ("注意", "正常", "注意"))
        self.assertTrue(any("交换区用了 7.0 GB" in text for text in todo))
        late = {**WHOLE, "backup": {**WHOLE["backup"], "age_minutes": 27 * 60}}
        self.assertEqual({row[0]: row[2] for row in check.report(late)[0]}["最近一次备份"], "注意")

    def test_things_that_only_grow_are_flagged_until_they_are_cleaned(self):
        marks = {row[0]: row[2] for row in check.report(WHOLE)[0]}
        names = ("数据库改动记录", "产品镜像", "没人用的卷", "CC 安装包")
        self.assertEqual([marks[name] for name in names], ["注意"] * 4)
        self.assertEqual(marks["磁盘"], "正常")
        clean = {**GROWN, "binlog_days": 7.0, "images": 11, "spare_volumes": 2, "installers": 5}
        slow_ship = {"status": "ok", "at": "2026-12-23T17:55:00Z", "age_minutes": 5, "seconds": 205}
        marks = {row[0]: row[2] for row in check.report({**WHOLE, "growth": clean, "binlog": slow_ship})[0]}
        self.assertEqual([marks[name] for name in names], ["正常"] * 4)
        self.assertEqual((marks["改动记录外送"], marks["改动记录外送 用时"]), ("正常", "注意"))

    def test_growth_counts_log_files_without_their_index_and_names_only_tables(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder, "data")
            (data / "_site").mkdir(parents=True)
            for name, days in (("binlog.000001", 8), ("binlog.000002", 1), ("binlog.000001.idx", 30), ("binlog.index", 30)):
                (data / name).write_bytes(b"x" * 10)
                check.os.utime(data / name, (1_766_500_000 - days * 86400,) * 2)
            (data / "_site/tabERP@0020Customer.ibd").write_bytes(b"x" * 30)
            (data / "_site/other.ibd").write_bytes(b"x" * 90)
            release = Path(folder, "releases/1.2.3/abc")
            release.mkdir(parents=True)
            (release / "CC-Setup.exe").write_bytes(b"x" * 7)
            with patch.object(check.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "a\nb\na\n", "")):
                found = check.growth_facts(str(data), str(Path(folder, "releases")), now=1_766_500_000)
        self.assertEqual((found["binlogs"], found["binlog_bytes"], found["binlog_days"]), (2, 20, 8.0))
        self.assertEqual((found["tables"], found["images"]), ([["tabERP Customer", 30]], 2))
        self.assertEqual((found["installers"], found["installer_bytes"]), (1, 7))

    def test_one_part_that_cannot_be_read_does_not_lose_the_others(self):
        with patch.object(check, "redis_facts", side_effect=OSError), patch.object(check, "memory_facts", return_value=WHOLE["memory"]), \
                patch.object(check, "last_run", return_value=WHOLE["backup"]), patch.object(check, "slow_facts", return_value=WHOLE["slow"]), \
                patch.object(check, "growth_facts", return_value=GROWN):
            facts = check.collect()
        self.assertEqual(facts["redis"], {"unread": "OSError"})
        rows, todo = check.report(facts)
        self.assertIn(("最近一次备份", "正常"), {(row[0], row[2]) for row in rows})
        self.assertIn("redis 没读到", todo)

    def test_slow_requests_name_only_methods_of_formal_sites_in_the_last_seven_days(self):
        now = 1_766_500_000
        stamp = lambda days: check.dt.datetime.fromtimestamp(now - days * 86400, check.dt.timezone.utc).isoformat()
        line = lambda days, host, uri, seconds: f'{stamp(days)} 1.2.3.4 {host} "GET {uri}" 200 10 rt={seconds} urt={seconds}'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "pearnly-timing.log")
            path.write_text("\n".join([
                line(1, "mrerp.pearnly.com", "/api/method/a.b.c", 9.5), line(1, "mrerp.pearnly.com", "/desk/pearnly-home", 8),
                line(2, "mrerp.pearnly.com", "/desk/x", 7), line(1, "mrerp.pearnly.com", "/files/customer-name.pdf", 6),
                line(1, "testerp.pearnly.com", "/api/method/only.on.test", 9), line(9, "mrerp.pearnly.com", "/api/method/too.old", 9),
                line(1, "mrerp.pearnly.com", "/assets/a.js", 9), "坏行"]) + "\n", encoding="utf-8")
            check.os.utime(path, (now, now))
            found = check.slow_facts(str(path), now=now)
        self.assertEqual([(row["name"], row["slow"]) for row in found["top"]], [("/desk", 2), ("a.b.c", 1), ("其他", 1)])
        self.assertNotIn("customer-name", json.dumps(found, ensure_ascii=False))

    def test_last_run_keeps_only_status_and_age(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "backup-last.json").write_text('{"at":"2026-12-23T17:00:00Z","status":"ok","bytes":1}')
            found = check.last_run("backup-last.json", folder, now=check.dt.datetime(2026, 12, 23, 18, tzinfo=check.dt.timezone.utc).timestamp())
        self.assertEqual(found, {"status": "ok", "at": "2026-12-23T17:00:00Z", "age_minutes": 60})


if __name__ == "__main__":
    unittest.main()
