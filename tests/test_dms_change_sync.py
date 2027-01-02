"""Zero-I/O tests for the "顺手同步" engine (`adapter/change_sync`).

替身只做三件事：假 frappe、假快照存储（store/manual）、假流水客户端。断言的是
**判断规则**本身：没变化就只花一个请求、点不到记录就整组重读、连不上就停手且
绝不推进水位、读不懂只跳过那一个模块（读不懂太久后台改走整组重读）、并发时不重复干、
以及任何失败都不能冒泡给操作员那一笔。
"""
from __future__ import annotations

import importlib
import itertools
from pathlib import Path
import sys
import time
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_dms"))

from pearnly_dms.client.eventlog_reader import ACTION_DELETE, ACTION_EDIT, HEAD_ROWS
from pearnly_dms.contracts.client_base import DmsClientError

CUSTOMERS = "ลูกค้า"
CARS = "รุ่นรถ"
PROVINCES = "จังหวัด"
ID_CARD = "1103702587460"
# DMS 使用记录点名客户用的是客户代码（车行自编），不是身份证号（2026-10-06 实测）。
CODE = "9112"


def row(seq, module, action=ACTION_EDIT, target=CODE, account="sale02"):
    """2026-10-11 改版后的行形状：每项一个 `<p>`，标识 `<流水号>||`。"""
    def pair(a, b):
        return f"<div><p>{a}</p><p>{b}</p></div>"
    return (f'<div data-val="{seq}||" data-allo="" data-cf=""><div class="detaildata">'
            f'<div>{pair(account, "10.0.0.1")}{pair("25/09/2569", "10:00:00")}</div>'
            f'<div>{pair(module, action)}<div><p>{target}</p></div></div></div></div>')


def _seq(html):
    return int(html.split('data-val="', 1)[1].split("||", 1)[0])


class FakeEventLog:
    """照 2026-10-11 改版后的原生行为：不回总数；`sdtamt=n&sdtpage=p` 从第 (p-1)·n 行起回 n+1 行
    （页与页重叠一行）；不传 `sdtamt` 只回最新一行。

    `rows` 只写"新"的那几行；水位所在那一行（历史）由 `history` 自动补在最后 —— 真实流水里它一直在。
    """

    def __init__(self, modules=None, *, failing=(), history=None, error=None, garbled=(),
                 deep_error=None):
        self.modules = modules or {}
        self.failing = set(failing)
        self.error = error              # `failing` 的模块抛什么（默认传输断开）
        self.garbled = set(garbled)     # 这些模块回来的是我们不认识的结构（对方改版）
        self.deep_error = dict(deep_error or {})   # 只在往回翻（每页 200 行）时抛
        self.history = history
        self.calls = []

    def modules_called(self):
        return [data["ftd"].split("||")[0] for _path, data in self.calls]

    def rows_of(self, module):
        rows = list((self.modules.get(module) or {}).get("rows", []))
        old = (self.history or {}).get(module)
        if old and old not in {_seq(item) for item in rows}:
            rows.append(row(old, module))
        return sorted(rows, key=_seq, reverse=True)

    def _post_text(self, path, data):
        self.calls.append((path, dict(data)))
        module = (data.get("ftd") or "").split("||")[0]
        if module in self.failing:
            raise self.error or RuntimeError("transport down")
        if module in self.garbled:
            # 2026-10-11 那样的改版：回的还是 `dt::`，但一页里是我们不认识的结构。
            return "dt::\t<table><tr><td>991</td><td>" + module + "</td></tr></table>"
        size = int(data.get("sdtamt") or 0)
        if module in self.deep_error and size != HEAD_ROWS:
            raise self.deep_error[module]
        rows = self.rows_of(module)
        page = int(data.get("sdtpage") or 1)
        rows = rows[(page - 1) * size: (page - 1) * size + size + 1]
        return "dt::\t\t\t\t" + "".join(rows) if rows else "ndt::"


class FakeStore:
    DT = "DMS Read Snapshot"
    CHANGE_DATASET = "changes"

    def __init__(self, state=None, *, customers=None, scope="scope-1"):
        self.scope_key = scope
        self.state = state
        self.customers = dict(customers or {})
        self.written = []
        self.verified = []
        self.forgotten = []

    def report_too_large(self, error, endpoint):
        return False

    def scope(self, endpoint, **_kwargs):
        return self.scope_key

    def change_state(self, endpoint):
        return self.state

    def merge_change_state(self, endpoint, incoming, *, base, expected_scope=None):
        self.written.append(incoming)
        self.state = incoming
        return incoming

    code_reads = 0

    def customer_codes(self, endpoint):
        self.code_reads += 1
        return dict(self.customers)

    def verified_customer(self, endpoint, customer_id, fields, *, expected_scope=None):
        self.verified.append((customer_id, fields))

    probed = None

    def probed_customer(self, endpoint, customer_id, fields, *, expected_scope=None):
        """探读只写完整客户组（不进补充层）；替身记在 `verified` 里，断言写法不变。"""
        self.verified.append((customer_id, fields))
        self.probed = (self.probed or []) + [customer_id]
        return True

    def forget_customer(self, endpoint, customer_id, *, expected_scope=None):
        self.forgotten.append(customer_id)
        return True

    max_id = 0
    max_id_reads = 0

    def customer_max_id(self, endpoint):
        self.max_id_reads += 1
        return self.max_id


class FakeManual:
    QUEUE = "dms_sync"
    ACTIVE = {"queued", "running"}

    def __init__(self, *, completed=None, fail=False):
        self.requests = []
        self.completed = dict(completed or {})
        self.statuses = {}      # dataset → {"state", "updated_at"}（与 `manual.status` 同名字段）
        self.status_calls = []
        self.fail = fail

    def request(self, endpoint, dataset, *, reader="authority", params=None, actor=None):
        if self.fail:
            raise RuntimeError("queue unavailable")
        self.requests.append({"dataset": dataset, "reader": reader, "actor": actor})
        self.statuses[dataset] = {"state": "queued", "updated_at": time.time()}
        return {"state": "queued"}

    def status(self, endpoint, dataset, *, reader="authority"):
        self.status_calls.append(dataset)
        return {"state": "idle", "updated_at": 0.0, "completed_at": self.completed.get(dataset, 0),
                **self.statuses.get(dataset, {})}


class FakeCache:
    def __init__(self):
        self.values = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    def get(self, key):
        return self.values.get(key)

    def make_key(self, key):
        return key  # 生产里按站点加前缀；替身原样，键名照旧可断言

    def release(self, key, owner):
        """与 pearnly_core.execution.state.release 同义：值仍是 owner 才删。"""
        if self.values.get(key) == owner:
            self.values.pop(key, None)
            return True
        return False

    def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)


class ChangeSyncTests(unittest.TestCase):
    def setUp(self):
        self.frappe = types.ModuleType("frappe")
        self.frappe.generate_hash = Mock(side_effect=lambda length=16: "token-" + "x" * length)
        self.cache = FakeCache()
        self.frappe.cache = Mock(return_value=self.cache)
        self.frappe.log_error = Mock()
        self.store = FakeStore()
        self.manual = FakeManual()
        self.modules = patch.dict(sys.modules, {
            "frappe": self.frappe,
            "pearnly_dms.snapshots.store": self.store,
            "pearnly_dms.snapshots.manual": self.manual,
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)
        sys.modules.pop("pearnly_dms.adapter.change_sync", None)
        self.sync = importlib.import_module("pearnly_dms.adapter.change_sync")
        # 锁在不淘汰的状态存储（pearnly_core.execution.state）；替身同一个假缓存
        self.enterContext(patch.object(self.sync, "_state_store", return_value=self.cache))
        self.enterContext(patch.object(self.sync, "_state_release", side_effect=self.cache.release))
        self.read = Mock(return_value={"customer_id": "59", "cuscode": CODE, "people_id": ID_CARD})
        self.enterContext(patch.object(self.sync, "read_customer_complete", self.read))
        # 没有使用记录的表的记号（G5）有自己的用例；其余用例不让它多发请求、多写键。
        self.enterContext(patch.object(self.sync, "UNLOGGED_TABLES", ()))
        # 这些用例测的是"点不出记录就整组重读"本身，与白天/夜里无关：默认不延后（ADR-012）。
        self.defer = self.enterContext(
            patch("pearnly_dms.adapter.live_sync.defer_heavy", return_value=False))

    def baseline(self, **overrides):
        """一个已建好的水位：默认每个模块都是"零事件、水位 1"，可逐个改。"""
        modules = {module: {"seq": 1, "dirty_since": 0}
                   for module, _dataset, _records in self.sync.MODULES}
        modules.update(overrides)
        return {"version": 1, "actor": "Administrator", "seeded_at": 1.0,
                "seed_attempt": 1.0, "next_index": 0, "modules": modules}

    def history_without(self, module):
        """水位所在那一行只对 `module` 不在了（别的模块照常）。"""
        return {name: entry.get("seq") for name, entry in self.store.state["modules"].items()
                if name != module}

    def catch_up(self, log, *, background=False):
        if log.history is None:
            log.history = {module: entry.get("seq") for module, entry in
                           ((self.store.state or {}).get("modules") or {}).items()}
        return self.sync.catch_up("PRIMARY", client=log, background=background)

    def test_unchanged_counts_cost_one_request_per_module(self):
        # 客户组平时的条目带 `pending`（每轮都写回空的），这里照实际的平稳状态建。
        self.store.state = self.baseline(**{module: {"seq": 1, "dirty_since": 0, "pending": {}}
                                            for module, _dataset, per_record in self.sync.MODULES if per_record})
        before_state = dict(self.store.state)
        before = {name: dict(entry) for name, entry in self.store.state["modules"].items()}
        log = FakeEventLog()

        self.catch_up(log, background=True)

        self.assertEqual(len(log.calls), len(self.sync.MODULES))
        self.assertTrue(all(data.get("sdtpage") == "1" for _path, data in log.calls),
                        "没有变化就只读最上面几行，不翻流水")
        self.assertEqual(self.store.verified, [])
        self.assertEqual(self.manual.requests, [])
        self.assertEqual(self.manual.status_calls, [], "平时不读整组重读的状态（不多查一次库）")
        state = self.store.written[-1]
        self.assertEqual(state["next_index"], 0)
        self.assertEqual(set(state), set(before_state) | {"checked_at"}, "写回的状态不多一个键")
        # 逐项和改前比（不能和刚写进去的自己比）：除了检查时刻，什么都不该变，也不多键。
        self.assertEqual(set(state["modules"]), set(before))
        for name, entry in state["modules"].items():
            self.assertEqual({key: value for key, value in entry.items() if key != "checked_at"},
                             before[name], name)

    def test_named_customer_change_is_read_back_per_record(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        self.store.customers[CODE] = "59"
        log = FakeEventLog({CUSTOMERS: {"rows": [row(832, CUSTOMERS)]}})

        self.catch_up(log)

        self.assertEqual(self.store.verified, [("59", {"customer_id": "59", "cuscode": CODE, "people_id": ID_CARD})])
        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual((entry["seq"], entry["dirty_since"]), (832, 0))
        self.assertEqual(self.manual.requests, [], "按记录补上了就不该整组重读")

    def test_new_customer_named_by_its_dealer_code_is_found_and_cached(self):
        """2026-10-06：新增客户 134 在使用记录里是「เพิ่ม | 9112」，缓存里还没有它。"""
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 981, "dirty_since": 0}})
        log = FakeEventLog({CUSTOMERS: {"rows": [row(982, CUSTOMERS, "เพิ่ม", CODE)]}})
        self.read.return_value = {"customer_id": "134", "cuscode": CODE, "people_id": "1310200999112"}
        with patch.object(self.sync, "_search_customer", return_value="134") as search:
            self.catch_up(log)

        search.assert_called_once_with(log, CODE)
        self.assertEqual([cid for cid, _fields in self.store.verified], ["134"])
        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual((entry["seq"], entry["dirty_since"]), (982, 0))
        self.assertEqual(self.manual.requests, [])

    def test_customer_the_read_account_cannot_see_is_retried_not_frozen(self):
        """认不出：挂进 pending 之后每轮再试，水位照常前进，不马上整组重读。"""
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 981, "dirty_since": 0}})
        log = FakeEventLog({CUSTOMERS: {"rows": [row(982, CUSTOMERS, "เพิ่ม", CODE)]}})
        with patch.object(self.sync, "_search_customer", return_value=""), \
                self.assertLogs(self.sync.logger, "WARNING") as logs:
            self.catch_up(log)

        self.assertEqual(self.store.verified, [])
        self.assertTrue(any(CODE in line for line in logs.output))
        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual((entry["seq"], entry["dirty_since"], list(entry["pending"])), (982, 0, [CODE]))
        self.assertEqual(self.manual.requests, [])

    def test_daytime_leaves_a_big_group_read_for_the_night(self):
        """白天点不出记录：客户组只标记待重读、水位推进，不马上登记一个多小时的整组读取。"""
        self.defer.side_effect = lambda dataset: dataset == "customers"
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        log = FakeEventLog({CUSTOMERS: {"rows": [row(832, CUSTOMERS, target="")]}})

        self.catch_up(log)

        self.assertEqual(self.manual.requests, [])
        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual(entry["seq"], 832)
        self.assertGreater(entry["dirty_since"], 0, "留着待重读标记，凌晨全量读完才清")

    def test_change_without_an_identified_record_falls_back_to_a_group_read(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        log = FakeEventLog({CUSTOMERS: {"rows": [row(832, CUSTOMERS, target="")]}})

        self.catch_up(log)

        self.assertEqual([item["dataset"] for item in self.manual.requests], ["customers"])
        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual(entry["seq"], 832, "读到的位置要记下，避免反复翻同一页")
        self.assertEqual(entry["seq"], 832)
        self.assertTrue(entry["dirty_since"], "没真正补上之前，整组重读的义务要一直挂着")

    def test_delete_is_not_guessed_per_record(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        self.store.customers[CODE] = "59"
        log = FakeEventLog({CUSTOMERS: {
                                        "rows": [row(832, CUSTOMERS, ACTION_DELETE)]}})

        self.catch_up(log)

        self.assertEqual(self.read.call_count, 0)
        self.assertEqual(self.store.verified, [])
        self.assertEqual(self.store.forgotten, ["59"],
                         "自己这条 overlay 必须先撤掉，否则整组重读会被它永久毒住")
        self.assertEqual([item["dataset"] for item in self.manual.requests], ["customers"])

    def test_delete_without_a_local_customer_has_nothing_to_forget(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        log = FakeEventLog({CUSTOMERS: {
                                        "rows": [row(832, CUSTOMERS, ACTION_DELETE)]}})

        self.catch_up(log)

        self.assertEqual(self.store.forgotten, [])
        self.assertEqual([item["dataset"] for item in self.manual.requests], ["customers"])

    def test_an_edit_and_a_delete_in_the_same_batch_both_land(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        self.store.customers[CODE] = "59"
        self.store.customers["1000001205453"] = "60"
        log = FakeEventLog({CUSTOMERS: {"rows": [
            row(832, CUSTOMERS, ACTION_EDIT, CODE),
            row(833, CUSTOMERS, ACTION_DELETE, "1000001205453"),
        ]}})

        self.catch_up(log)

        self.assertEqual(self.store.verified[0][0], "59")
        self.assertEqual(self.store.forgotten, ["60"])
        self.assertEqual([item["dataset"] for item in self.manual.requests], ["customers"])

    def test_unreadable_log_stops_without_moving_any_watermark(self):
        # 连不上（传输失败）：与以前完全一样 —— 只花 1 个请求就整轮停手，下一轮仍从它开始。
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        before = {key: dict(value) for key, value in self.store.state["modules"].items()}
        log = FakeEventLog(failing={CUSTOMERS})

        self.catch_up(log)

        written = self.store.written[-1]["modules"]
        self.assertEqual(written[CUSTOMERS], before[CUSTOMERS])
        self.assertEqual(self.manual.requests, [])
        self.assertEqual(log.calls[0][1]["ftd"], CUSTOMERS + "||2", "按模块逐个查，没有全局过滤器")
        self.assertEqual(len(log.calls), 1, "连不上就整轮停手，不去碰后面的模块")
        self.assertEqual(self.store.written[-1]["next_index"], 0, "下一轮仍从它重来")

    def test_only_unreadable_content_skips_a_module(self):
        """白名单：只有"内容读不懂"才跳过；传输失败、非 200、让路给操作员都照旧整轮停手。"""
        from pearnly_dms.adapter.read_priority import ReadDeferred
        errors = (RuntimeError("transport down"),
                  DmsClientError("eventlog/component/showdata.php http=502", "ERR_DMS_TECHNICAL"),
                  ReadDeferred("The DMS account is busy"))
        for error in errors:
            with self.subTest(error=type(error).__name__):
                self.store.state = self.baseline()
                log = FakeEventLog(failing={CUSTOMERS}, error=error)

                self.catch_up(log, background=True)

                state = self.store.written[-1]
                self.assertEqual((len(log.calls), state["next_index"]), (1, 0))
                self.assertNotIn("unreadable_since", state["modules"][CUSTOMERS])
                self.assertEqual(self.manual.requests, [])

    def test_one_unreadable_module_is_skipped_and_the_rest_still_sync(self):
        """#11：客户模块读不懂时，以前整轮停在它上面（28 个模块 0 个处理），一直到凌晨。"""
        now = 1_000_000.0
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0},
                                            CARS: {"seq": 900, "dirty_since": 0}})
        log = FakeEventLog({CARS: {"rows": [row(901, CARS)]}}, garbled={CUSTOMERS})

        with patch.object(self.sync.time, "time", return_value=now):
            self.catch_up(log)   # 后台与操作员顺手同步共用这一段

        self.assertEqual(set(log.modules_called()), {module for module, _d, _r in self.sync.MODULES},
                         "其余 27 个模块照常检查")
        state = self.store.written[-1]
        entry = state["modules"][CUSTOMERS]
        self.assertEqual((entry["seq"], entry["dirty_since"], entry["unreadable_since"]), (831, 0, now),
                         "读不懂的模块水位不动（不当成没变化），只记下从何时起读不懂")
        self.assertEqual(state["next_index"], 0)
        self.assertEqual([item["dataset"] for item in self.manual.requests], ["vehicles"],
                         "后面模块的改动照常处理")

    def test_the_first_unreadable_time_is_kept_across_rounds(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0,
                                                        "unreadable_since": 500.0}})
        self.catch_up(FakeEventLog(garbled={CUSTOMERS}))
        self.assertEqual(self.store.written[-1]["modules"][CUSTOMERS]["unreadable_since"], 500.0)

    def test_two_unreadable_modules_in_a_row_stop_and_rotate_past_them(self):
        """整体改版：每轮只花 2 个请求，停在这两个之后，下一轮接着往后轮（不再永远卡在第一个）。"""
        names = [module for module, _dataset, _records in self.sync.MODULES]
        self.store.state = self.baseline()
        log = FakeEventLog(garbled=set(names))

        self.catch_up(log)

        self.assertEqual(log.modules_called(), names[:2])
        state = self.store.written[-1]
        self.assertEqual(state["next_index"], 2)
        self.assertTrue(all(state["modules"][name].get("unreadable_since") for name in names[:2]))
        self.assertTrue(all("unreadable_since" not in state["modules"][name] for name in names[2:]))

        log.calls.clear()
        self.catch_up(log)
        self.assertEqual(log.modules_called(), names[2:4])
        self.assertEqual(self.store.written[-1]["next_index"], 4)

        for _round in range(len(names) // 2):
            self.catch_up(log)
        modules = self.store.written[-1]["modules"]
        self.assertTrue(all(modules[name].get("unreadable_since") for name in names),
                        "约 14 轮把全部模块都标上")
        self.assertTrue(all(modules[name]["seq"] == 1 for name in names), "水位一个都没动")
        self.assertEqual(self.manual.requests, [])

    def test_a_module_readable_again_clears_the_mark_and_catches_up_from_the_old_watermark(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0,
                                                        "unreadable_since": 500.0}})
        self.store.customers[CODE] = "59"
        log = FakeEventLog({CUSTOMERS: {"rows": [row(832, CUSTOMERS)]}})

        self.catch_up(log)

        self.assertEqual(self.store.verified[-1][0], "59", "停摆期间的改动从旧水位接着补")
        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual(entry["seq"], 832)
        self.assertNotIn("unreadable_since", entry)

    def test_the_mark_is_cleared_even_if_the_catch_up_after_it_fails(self):
        self.store.state = self.baseline(**{CARS: {"seq": 900, "dirty_since": 0,
                                                   "unreadable_since": 500.0}})
        log = FakeEventLog({CARS: {"rows": [row(901, CARS)]}},
                           deep_error={CARS: DmsClientError("http=502", "ERR_DMS_TECHNICAL")})

        self.catch_up(log)

        self.assertEqual(self.store.written[-1]["modules"][CARS], {"seq": 900, "dirty_since": 0},
                         "读得懂了就清标记；翻流水连不上照旧保留旧水位、下一轮重来")

    # ── 往回翻时读不懂 ──────────────────────────────────────────────────
    def test_an_unreadable_older_customer_page_is_incomplete_not_a_frozen_module(self):
        """最新几行读得懂、往回翻的那页里有一行缺账号：以前异常被吞掉，水位永远停在原处、每轮白翻一遍。"""
        self.defer.side_effect = lambda dataset: dataset == "customers"   # 白天
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        rows = [row(seq, CUSTOMERS, target=f"C{seq}") for seq in range(845, 833, -1)]
        rows += [row(833, CUSTOMERS, account=""), row(832, CUSTOMERS)]   # 挤出最新几行之外
        log = FakeEventLog({CUSTOMERS: {"rows": rows}})

        self.catch_up(log)

        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual(entry["seq"], 845, "水位记到此刻最新一行，读不到的那段交整组重读")
        self.assertTrue(entry["dirty_since"])
        self.assertNotIn("unreadable_since", entry)
        self.assertEqual(self.manual.requests, [], "白天客户组的整组重读仍留给凌晨")

        log.calls.clear()
        self.catch_up(log)
        self.assertEqual(log.modules_called().count(CUSTOMERS), 1, "下一轮不再白翻那几页")

    def test_an_unreadable_older_page_of_a_small_group_asks_for_a_group_read(self):
        self.store.state = self.baseline(**{CARS: {"seq": 900, "dirty_since": 0}})
        rows = [row(seq, CARS) for seq in range(915, 902, -1)]
        rows += [row(902, CARS, account=""), row(901, CARS)]
        log = FakeEventLog({CARS: {"rows": rows}})

        self.catch_up(log)

        self.assertEqual([item["dataset"] for item in self.manual.requests], ["vehicles"])
        entry = self.store.written[-1]["modules"][CARS]
        self.assertEqual(entry["seq"], 900, "车辆组照现有规则：整组重读落地前水位不动")
        self.assertTrue(entry["dirty_since"])

    def test_a_page_that_cannot_be_read_once_is_read_again_in_a_small_page(self):
        """ris 订车单 2026-12-21、12-22：整页偶发读不懂，改读小页就补得到，不用等凌晨全量。"""
        self.store.state = self.baseline(**{CARS: {"seq": 900, "dirty_since": 0}})
        log = FakeEventLog({CARS: {"rows": [row(902, CARS), row(901, CARS)]}}, history={CARS: 900})
        whole = log._post_text
        cut = lambda path, data: whole(path, data)[:-40] if data.get("sdtamt") == "200" else whole(path, data)
        limits = self.sync.EventLogLimits()
        with patch.object(log, "_post_text", side_effect=cut), self.assertLogs(self.sync.logger, "WARNING") as logs:
            events, newest, complete = self.sync._new_events(log, CARS, cursor=900, limits=limits, head=902,
                                                             usage=self.sync.eventlog_reader.Usage(limits))

        self.assertEqual(([event.seq for event in events], newest, complete), ([902, 901], 902, True))
        self.assertIn("cut off", logs.output[0])
        self.assertEqual([call[1]["sdtamt"] for call in log.calls], ["200", str(self.sync.REREAD_ROWS)])

    def test_a_small_page_that_misses_the_watermark_is_still_incomplete(self):
        rows = [row(seq, CARS) for seq in range(960, 901, -1)] + [row(901, CARS, account="")]
        log = FakeEventLog({CARS: {"rows": rows}}, history={CARS: 900})
        limits = self.sync.EventLogLimits()
        events, newest, complete = self.sync._new_events(log, CARS, cursor=900, limits=limits, head=960,
                                                         usage=self.sync.eventlog_reader.Usage(limits))

        self.assertEqual((len(events), newest, complete), (self.sync.REREAD_ROWS + 1, 960, False))

    def test_a_transport_failure_on_an_older_page_keeps_the_old_watermark(self):
        self.store.state = self.baseline(**{CARS: {"seq": 900, "dirty_since": 0}})
        log = FakeEventLog({CARS: {"rows": [row(901, CARS)]}},
                           deep_error={CARS: DmsClientError("http=502", "ERR_DMS_TECHNICAL")})

        self.catch_up(log)

        self.assertEqual(self.store.written[-1]["modules"][CARS], {"seq": 900, "dirty_since": 0})
        self.assertEqual(self.manual.requests, [], "连不上不是读不懂：不交整组重读，下一轮重来")

    # ── 读不懂太久：白天同步的后台兜底 ──────────────────────────────────
    def stalled_since(self, since, *datasets):
        datasets = datasets or ("customers", "vehicles", "company", "geo")
        return {module: {"seq": 1, "dirty_since": 0, "unreadable_since": since}
                for module, dataset, _records in self.sync.MODULES if dataset in datasets}

    def everything_garbled(self):
        return FakeEventLog(garbled={module for module, _dataset, _records in self.sync.MODULES})

    def test_a_stall_shorter_than_ten_minutes_asks_for_no_group_read(self):
        now = 1_000_000.0
        self.store.state = self.baseline(**self.stalled_since(now - self.sync.STALL_SECONDS + 1))

        with patch.object(self.sync.time, "time", return_value=now):
            self.catch_up(self.everything_garbled(), background=True)

        self.assertEqual(self.manual.requests, [])
        self.assertEqual(self.manual.status_calls, [])

    def test_a_ten_minute_stall_reads_vehicles_and_company_once_each_never_the_big_groups(self):
        """10-11 那次：整体改版后车辆、公司选项一整天不变；现在每组每小时最多整组重读一次。
        客户、地址按常量排除，与白天/夜里的判断无关（这里 `defer_heavy` 恒为 False）。"""
        now = 1_000_000.0
        self.store.state = self.baseline(**self.stalled_since(now - self.sync.STALL_SECONDS))
        log = self.everything_garbled()

        with patch.object(self.sync.time, "time", return_value=now):
            self.catch_up(log, background=True)

        self.assertEqual(len(log.calls), 2, "整体改版时每轮仍只花 2 个请求")
        self.assertEqual(self.manual.requests, [
            {"dataset": "vehicles", "reader": "authority", "actor": "Administrator"},
            {"dataset": "company", "reader": "authority", "actor": "Administrator"}])

        with patch.object(self.sync.time, "time", return_value=now + 60):
            self.catch_up(log, background=True)
        self.assertEqual(len(self.manual.requests), 2, "已登记（排队中）就不再重复排")

        self.manual.statuses = {"vehicles": {"state": "done", "updated_at": now + 600},
                                "company": {"state": "failed", "updated_at": now + 900}}
        self.manual.completed["vehicles"] = now + 600
        with patch.object(self.sync.time, "time", return_value=now + 600 + self.sync.STALL_REFRESH_SECONDS - 1):
            self.catch_up(log, background=True)
        self.assertEqual(len(self.manual.requests), 2, "一小时内读过、试过都不再排")

        with patch.object(self.sync.time, "time", return_value=now + 900 + self.sync.STALL_REFRESH_SECONDS):
            self.catch_up(log, background=True)
        self.assertEqual([item["dataset"] for item in self.manual.requests[2:]], ["vehicles", "company"],
                         "满一小时仍读不懂：再各排一次")

    def test_a_group_already_being_read_is_not_queued_again(self):
        now = 1_000_000.0
        self.store.state = self.baseline(**self.stalled_since(now - 5000, "vehicles", "company"))
        self.manual.statuses = {"vehicles": {"state": "running", "updated_at": now - 5000},
                                "company": {"state": "queued", "updated_at": now - 5000}}

        with patch.object(self.sync.time, "time", return_value=now):
            self.catch_up(self.everything_garbled(), background=True)

        self.assertEqual(self.manual.requests, [])

    def test_the_big_groups_are_never_read_in_the_day_even_after_a_long_stall(self):
        now = 1_000_000.0
        self.store.state = self.baseline(**self.stalled_since(now - 86400, "customers", "geo"))

        with patch.object(self.sync.time, "time", return_value=now):
            self.catch_up(self.everything_garbled(), background=True)

        self.assertEqual(self.manual.requests, [])
        self.assertEqual(self.manual.status_calls, [])

    def test_the_operator_path_never_adds_a_group_read(self):
        now = 1_000_000.0
        self.store.state = self.baseline(**self.stalled_since(now - 5000))

        with patch.object(self.sync.time, "time", return_value=now):
            self.catch_up(self.everything_garbled())

        self.assertEqual(self.manual.requests, [])
        self.assertEqual(self.manual.status_calls, [])

    def test_the_daytime_round_is_the_one_that_turns_a_stall_into_group_reads(self):
        """`live_sync.pull`（后台每分钟一轮）传 `background=True`，兜底才会发生。"""
        from pearnly_dms.adapter import live_sync
        now = 1_000_000.0
        self.store.state = self.baseline(**self.stalled_since(now - self.sync.STALL_SECONDS))
        log = self.everything_garbled()
        log.history = {}
        operations = types.ModuleType("pearnly_dms.adapter.operations")
        operations.run_logged_in = lambda endpoint, fn, **_kwargs: fn(log, None)

        with patch.dict(sys.modules, {"pearnly_dms.adapter.operations": operations}), \
                patch.object(live_sync, "_admin_account_in_use", return_value=False), \
                patch.object(self.sync.time, "time", return_value=now):
            self.assertEqual(live_sync.pull("PRIMARY"), {"ok": True})

        self.assertEqual([item["dataset"] for item in self.manual.requests], ["vehicles", "company"])

    def test_record_read_failure_is_retried_on_the_next_pull(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        self.store.customers[CODE] = "59"
        self.read.side_effect = RuntimeError("read failed")
        log = FakeEventLog({CUSTOMERS: {"rows": [row(832, CUSTOMERS)]}})

        self.catch_up(log)

        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual((entry["seq"], list(entry["pending"])), (832, [CODE]),
                         "水位前进，这一条挂起下一轮重试")
        self.assertEqual(self.manual.requests, [], "一次读失败不等于要整组重读")

        self.read.side_effect = None
        self.catch_up(log)
        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual(self.store.verified[-1][0], "59", "下一轮补上")
        self.assertEqual(entry["pending"], {})

    def test_readback_identity_mismatch_is_never_written(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        self.store.customers[CODE] = "59"
        self.read.return_value = {"customer_id": "59", "cuscode": "0001", "people_id": ID_CARD}
        log = FakeEventLog({CUSTOMERS: {"rows": [row(832, CUSTOMERS)]}})

        self.catch_up(log)

        self.assertEqual(self.store.verified, [], "读回来的不是这个人就不能写进缓存")
        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual((entry["seq"], list(entry["pending"])), (832, [CODE]), "挂起重试，过期交整组重读")

    def test_truncated_backlog_asks_for_a_group_read(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 1, "dirty_since": 0}})
        self.store.customers[CODE] = "59"
        rows = [row(5000 - index, CUSTOMERS) for index in range(1000)]
        log = FakeEventLog({CUSTOMERS: {"rows": rows}})

        self.catch_up(log)

        self.assertEqual([item["dataset"] for item in self.manual.requests], ["customers"])
        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual(entry["seq"], 5000,
                         "翻到的照常补、水位前进，翻不到的那一段交整组重读")
        self.assertTrue(entry["dirty_since"])
        self.assertEqual(self.read.call_count, 1, "翻到的那批（同一客户）照常补读")

    def test_dirty_dataset_clears_once_the_group_read_actually_landed(self):
        self.store.state = self.baseline(**{CARS: {"seq": 900, "dirty_since": 50.0}})
        self.manual.completed["vehicles"] = 100.0
        log = FakeEventLog({CARS: {"rows": [row(902, CARS)]}})

        self.catch_up(log)

        entry = self.store.written[-1]["modules"][CARS]
        self.assertEqual((entry["seq"], entry["dirty_since"]), (902, 0))
        self.assertEqual(self.manual.requests, [], "已经落地就不用再登记")

    def test_dirty_dataset_is_not_re_requested_inside_the_cooldown(self):
        now = 1_000_000.0
        self.store.state = self.baseline(**{CARS: {"seq": 900, "dirty_since": now}})
        log = FakeEventLog({CARS: {"rows": [row(902, CARS)]}})

        with patch.object(self.sync.time, "time", return_value=now + 5):
            self.catch_up(log)

        self.assertEqual(self.manual.requests, [])
        self.assertEqual(self.store.written[-1]["modules"][CARS]["dirty_since"], now)

    def test_a_held_lock_skips_the_whole_pull(self):
        self.cache.values["dms-changes:scope-1"] = "someone-else"
        log = FakeEventLog()

        self.catch_up(log)

        self.assertEqual(log.calls, [])
        self.assertEqual(self.store.written, [])

    def test_failures_never_reach_the_caller(self):
        self.store.scope = Mock(side_effect=RuntimeError("no credentials"))
        self.catch_up(FakeEventLog())
        self.store.change_state = Mock(side_effect=RuntimeError("db down"))
        self.catch_up(FakeEventLog())

    def test_missing_baseline_is_established_without_applying_anything(self):
        self.store.state = None
        log = FakeEventLog({CUSTOMERS: {"rows": [row(831, CUSTOMERS)]}})

        self.catch_up(log)

        state = self.store.written[-1]
        self.assertTrue(state["seeded_at"])
        self.assertEqual(state["modules"][CUSTOMERS]["seq"], 831)
        self.assertEqual(self.store.verified, [], "建基线不补数据")
        self.assertEqual(self.read.call_count, 0)

    def test_half_built_baseline_is_not_marked_seeded(self):
        self.store.state = None
        log = FakeEventLog({CARS: {"rows": []}}, failing={CARS})

        self.catch_up(log)

        self.assertFalse(self.store.written[-1]["seeded_at"], "没读全就不能算基线，下一轮还得重来")

    def test_group_read_registration_uses_the_service_actor(self):
        self.store.state = self.baseline(**{CARS: {"seq": 900, "dirty_since": 0}})
        log = FakeEventLog({CARS: {"rows": [row(901, CARS)]}})

        self.catch_up(log)

        self.assertEqual(self.manual.requests,
                         [{"dataset": "vehicles", "reader": "authority", "actor": "Administrator"}])

    def test_registration_failure_keeps_the_old_watermark(self):
        self.store.state = self.baseline(**{PROVINCES: {"seq": 800, "dirty_since": 0}})
        self.manual.fail = True
        log = FakeEventLog({PROVINCES: {"rows": [row(801, PROVINCES, target="99")]}})

        self.catch_up(log)

        self.assertEqual(self.store.written[-1]["modules"][PROVINCES]["seq"], 800)

    def test_a_group_waiting_for_the_night_still_takes_new_edits_per_record(self):
        """2026-10-06：待重读期间不再冻结——之后的客户改动照常一分钟内补进缓存。"""
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 500.0}})
        self.store.customers[CODE] = "59"
        log = FakeEventLog({CUSTOMERS: {"rows": [row(832, CUSTOMERS)]}})

        self.catch_up(log)

        self.assertEqual(self.store.verified[-1][0], "59")
        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual((entry["seq"], entry["dirty_since"]), (832, 500.0), "待重读标记留到整组重读落地")
        self.assertEqual(self.manual.requests, [])

    def test_the_landed_group_read_clears_the_mark_and_the_pending_codes(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 500.0,
                                                        "pending": {"OLD-1": 400.0}}})
        self.manual.completed["customers"] = 900.0
        log = FakeEventLog({CUSTOMERS: {"rows": []}})

        self.catch_up(log)

        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual((entry["dirty_since"], entry["pending"]), (0.0, {}))

    def test_a_code_still_unresolved_after_the_window_goes_to_the_night(self):
        now = 1_000_000.0
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0,
            "pending": {CODE: now - self.sync.PENDING_SECONDS - 1}}})
        log = FakeEventLog({CUSTOMERS: {"rows": []}})

        with patch.object(self.sync.time, "time", return_value=now):
            self.catch_up(log)

        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual((entry["dirty_since"], entry["pending"]), (now, {}))
        self.assertEqual([r["dataset"] for r in self.manual.requests], ["customers"])

    def test_customer_group_registration_failure_keeps_the_watermark(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        self.manual.fail = True
        log = FakeEventLog({CUSTOMERS: {"rows": [row(832, CUSTOMERS, target="")]}})

        self.catch_up(log)

        self.assertEqual(self.store.written[-1]["modules"][CUSTOMERS]["seq"], 831, "下一轮从原处重来")

    def test_an_idle_minute_does_not_load_the_customer_cache(self):
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        self.catch_up(FakeEventLog({CUSTOMERS: {"rows": []}}))
        self.assertEqual(self.store.code_reads, 0, "没有改动就不读整份客户缓存（ris 1.5 万位）")

    def test_seed_records_the_current_head_and_applies_nothing(self):
        self.store.state = None
        log = FakeEventLog({CUSTOMERS: {"rows": [row(831, CUSTOMERS)]}})

        result = self.sync._establish_baseline("PRIMARY", client=log, actor="admin@example.test")

        self.assertTrue(result["seeded"])
        state = self.store.written[-1]
        self.assertEqual(state["actor"], "admin@example.test")
        self.assertEqual(state["modules"][CUSTOMERS]["seq"], 831)
        self.assertEqual(self.store.verified, [])

    def test_overlapping_native_pages_yield_each_event_once_but_count_as_incomplete(self):
        # 2026-10-11 起对方每页多给一行、第 2 页从上一页最后一行开始，并且按日期时间排：
        # 翻过第 1 页时同一秒压页边的行可能两页都没出现 —— 照常补翻到的，但算不完整（交整组重读）。
        from pearnly_dms.client.eventlog_reader import EventLogLimits, Usage
        rows = [row(seq, CUSTOMERS, target=f"C{seq}") for seq in range(20, 10, -1)]
        log = FakeEventLog({CUSTOMERS: {"rows": rows}}, history={CUSTOMERS: 10})
        limits = EventLogLimits(page_size=3)

        events, newest, complete = self.sync._new_events(log, CUSTOMERS, cursor=10, limits=limits,
                                                         usage=Usage(limits))

        self.assertEqual([event.seq for event in events], list(range(20, 10, -1)))
        self.assertEqual((newest, complete), (20, False))

    def test_new_events_found_on_the_first_page_are_complete(self):
        from pearnly_dms.client.eventlog_reader import EventLogLimits, Usage
        rows = [row(seq, CUSTOMERS, target=f"C{seq}") for seq in (13, 12, 11)]
        log = FakeEventLog({CUSTOMERS: {"rows": rows}}, history={CUSTOMERS: 10})
        limits = EventLogLimits(page_size=5)

        events, newest, complete = self.sync._new_events(log, CUSTOMERS, cursor=10, limits=limits,
                                                         usage=Usage(limits))

        self.assertEqual(([event.seq for event in events], newest, complete), ([13, 12, 11], 13, True))

    def test_head_older_than_the_watermark_is_unknown(self):
        # 记录被删（对方新增"按日期删除使用记录"）：最新一行比水位还旧 → 整组重读，不当没变化。
        self.store.state = self.baseline(**{CARS: {"seq": 900, "dirty_since": 0}})
        log = FakeEventLog({CARS: {"rows": [row(850, CARS)]}}, history=self.history_without(CARS))

        self.catch_up(log)

        self.assertEqual([item["dataset"] for item in self.manual.requests], ["vehicles"])
        self.assertEqual(self.store.written[-1]["modules"][CARS]["seq"], 850)

    def test_reaching_the_end_without_the_watermark_is_unknown(self):
        # 新事件都在，但水位那一行已经不在了：中间少没少不知道 → 整组重读，能认出的照常补。
        self.store.state = self.baseline(**{CUSTOMERS: {"seq": 831, "dirty_since": 0}})
        self.store.customers[CODE] = "59"
        log = FakeEventLog({CUSTOMERS: {"rows": [row(833, CUSTOMERS), row(832, CUSTOMERS)]}},
                           history=self.history_without(CUSTOMERS))

        self.catch_up(log)

        entry = self.store.written[-1]["modules"][CUSTOMERS]
        self.assertEqual(entry["seq"], 833)
        self.assertTrue(entry["dirty_since"])
        self.assertEqual([item["dataset"] for item in self.manual.requests], ["customers"])
        self.assertEqual(self.store.verified[0][0], "59")


class TimedCache(FakeCache):
    """带过期的假 Redis（时钟由测试拨）。"""

    def __init__(self):
        super().__init__()
        self.now, self.until = 1_000_000.0, {}

    def _sweep(self):
        for key in [key for key, at in self.until.items() if at <= self.now]:
            self.values.pop(key, None)
            self.until.pop(key)

    def set(self, key, value, nx=False, ex=None):
        self._sweep()
        done = super().set(key, value, nx=nx)
        if done and ex:
            self.until[key] = self.now + ex
        return done

    def get(self, key):
        self._sweep()
        return super().get(key)

    def expire(self, key, seconds):
        self.until[key] = self.now + seconds

    def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)
            self.until.pop(key, None)


class LiveSyncStallTests(unittest.TestCase):
    """白天同步停了要看得出来（2027-01-02）：以前登录失败、连不上只当返回值，任务仍显示成功。"""

    baseline = ChangeSyncTests.baseline

    def setUp(self):
        ChangeSyncTests.setUp(self)
        from pearnly_dms.adapter import live_sync
        self.live = live_sync
        self.timed = TimedCache()
        self.outcome = {"ok": False, "error_code": "ERR_DMS_UNREACHABLE", "raw_error": "secret body"}
        operations = types.ModuleType("pearnly_dms.adapter.operations")
        operations.run_logged_in = lambda endpoint, fn, **_kwargs: (
            fn(self.log, None) if self.outcome is None else self.outcome)
        self.store.state = self.baseline()
        for item in (patch.dict(sys.modules, {"pearnly_dms.adapter.operations": operations}),
                     patch.object(live_sync, "_admin_account_in_use", return_value=False),
                     patch.object(live_sync.frappe, "cache", Mock(return_value=self.timed), create=True),
                     patch.object(live_sync.time, "time", side_effect=lambda: self.timed.now)):
            self.enterContext(item)

    def rounds(self, minutes):
        """每分钟一轮；回抛出 `LiveSyncStalled` 的那几分钟。"""
        raised = []
        for minute in range(minutes):
            try:
                self.live.pull("PRIMARY")
            except self.live.LiveSyncStalled as error:
                raised.append(minute)
                self.assertNotIn("secret", str(error))
                self.assertIn(self.outcome["error_code"], str(error))
            self.timed.now += 60
        return raised

    def test_a_failed_round_says_its_code_and_a_long_stall_fails_the_job_once(self):
        with self.assertLogs(self.live.logger, "WARNING") as logs:
            self.assertEqual(self.rounds(30), [])
        self.assertEqual(len(logs.output), 30)
        self.assertIn("ERR_DMS_UNREACHABLE", logs.output[0])
        self.assertEqual(self.rounds(300), [0])      # 满半小时那一轮，之后 6 小时内不再报
        self.assertEqual(self.rounds(100), [60])     # 还停着：6 小时后再报一次

    def test_a_good_round_or_a_long_pause_starts_over(self):
        self.rounds(29)
        good, bad = {"ok": True}, self.outcome
        self.outcome = good
        self.assertEqual(self.rounds(1), [])
        self.outcome = bad
        self.assertEqual(self.rounds(30), [])
        self.timed.now += 8 * 3600                   # 夜里不跑：第二天早上的第一次失败不算连着
        self.assertEqual(self.rounds(30), [])

    def test_an_account_taken_over_all_day_is_a_stall_too(self):
        """被顶掉后停 15 分钟才再试：隔着停手时间的几次失败也算连着。"""
        from pearnly_dms.adapter import session_cache
        self.outcome = {"ok": False, "error_code": "ERR_DMS_CONCURRENT_LOGIN"}
        raised = 0
        for _try in range(4):
            raised += len(self.rounds(1))
            self.timed.now += session_cache.KICK_BACKOFF_SECONDS
        self.assertEqual(raised, 1)

    def test_giving_way_is_not_a_failure(self):
        self.outcome = {"ok": False, "error_code": "ERR_DMS_SNAPSHOT_BUSY", "busy": True}
        with self.assertNoLogs(self.live.logger, "WARNING"):
            self.assertEqual(self.rounds(60), [])

    def test_a_log_that_cannot_be_reached_counts_as_a_failed_round(self):
        self.outcome, self.log = None, FakeEventLog(failing=[module for module, *_rest in self.sync.MODULES])
        self.assertEqual(self.live.pull("PRIMARY"), {"ok": False, "error_code": "ERR_DMS_CHANGES_UNREAD"})

    def test_a_broken_cache_never_breaks_the_round(self):
        self.live.frappe.cache.side_effect = RuntimeError("redis down")
        self.assertEqual(self.live.pull("PRIMARY"), self.outcome)


class CustomerIdProbeTests(unittest.TestCase):
    """12-19：使用记录不点名的新客户（订车单里顺手建的等）按客户编号往后探读带进来。"""

    baseline = ChangeSyncTests.baseline
    catch_up = ChangeSyncTests.catch_up

    def setUp(self):
        ChangeSyncTests.setUp(self)
        self.store.state = self.baseline()
        self.store.max_id = 100
        self.dms = {}   # 编号 → DMS 里这一位的完整客户档
        self.read.side_effect = self.form

    def form(self, client, cid, limits=None):
        if cid in self.dms:
            return self.dms[cid]
        raise DmsClientError("customer form is incomplete", "ERR_DMS_SNAPSHOT_INCOMPLETE")

    def add(self, *cids):
        for cid in cids:
            self.dms[str(cid)] = {"customer_id": str(cid), "cuscode": "C" + str(cid), "people_id": ID_CARD}

    def probed(self):
        return [call.args[1] for call in self.read.call_args_list]

    def test_nothing_new_costs_three_reads_and_keeps_the_position(self):
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual(self.probed(), ["101", "102", "103"])
        self.assertEqual(self.store.verified, [])
        self.assertEqual(self.store.written[-1]["customer_probe"]["next"], 101)

    def test_customers_made_outside_the_customer_module_are_read_in(self):
        self.add(101, 102)
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual([cid for cid, _ in self.store.verified], ["101", "102"])
        self.assertEqual(self.store.written[-1]["customer_probe"]["next"], 103)
        self.assertEqual(self.probed(), ["101", "102", "103", "104", "105"])

    def test_a_skipped_number_does_not_hide_the_ones_after_it(self):
        self.add(102)
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual([cid for cid, _ in self.store.verified], ["102"])
        self.assertEqual(self.store.written[-1]["customer_probe"]["next"], 103)

    def test_at_most_five_a_round_and_the_rest_next_round(self):
        self.add(*range(101, 109))
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual(len(self.store.verified), self.sync.PROBE_MAX)
        self.assertEqual(self.store.written[-1]["customer_probe"]["next"], 106)
        self.store.verified.clear()
        self.read.reset_mock()
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual([cid for cid, _ in self.store.verified], ["106", "107", "108"])
        self.assertEqual(self.store.max_id_reads, 1, "the saved position is used, the snapshot is not reloaded")

    def test_a_form_without_a_customer_code_is_not_a_customer(self):
        self.dms["101"] = {"customer_id": "101", "cuscode": " ", "people_id": ""}
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual(self.store.verified, [])

    def test_the_operator_path_never_probes(self):
        self.add(101)
        self.catch_up(FakeEventLog())
        self.assertEqual(self.probed(), [])
        self.assertNotIn("customer_probe", self.store.written[-1])

    def test_an_unreachable_dms_is_not_probed(self):
        self.add(101)
        self.catch_up(FakeEventLog(failing={m for m, _d, _r in self.sync.MODULES}), background=True)
        self.assertEqual(self.probed(), [])

    def test_no_local_customers_yet_means_no_starting_point(self):
        self.store.max_id = 0
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual(self.probed(), [])
        self.assertNotIn("customer_probe", self.store.written[-1])

    def test_the_round_time_budget_stops_the_probe(self):
        self.add(*range(101, 109))
        clock = itertools.count(0.0, 1.0)   # 每看一次表过一秒：模块轮完前预算就用光了
        with patch.object(self.sync.time, "monotonic", side_effect=lambda: next(clock)):
            self.catch_up(FakeEventLog(), background=True)
        self.assertLess(len(self.store.verified), self.sync.PROBE_MAX)


class CustomerCountSignalTests(unittest.TestCase):
    """12-19 G2：客户总数每轮 1 个请求，和「上一轮 + 探读到的」比，分出有人被删、新编号跳得太远。"""

    baseline = ChangeSyncTests.baseline
    catch_up = ChangeSyncTests.catch_up
    form = CustomerIdProbeTests.form
    add = CustomerIdProbeTests.add

    def setUp(self):
        ChangeSyncTests.setUp(self)
        self.store.max_id = 100
        self.dms = {}
        self.read.side_effect = self.form
        self.count = self.enterContext(patch.object(self.sync, "customer_count", return_value=50))

    def run_with(self, last, **probe):
        self.store.state = {**self.baseline(), "customer_probe": {"next": 101, "count": last, **probe}}
        self.catch_up(FakeEventLog(), background=True)
        return self.store.written[-1]

    def test_the_first_round_only_remembers_the_count(self):
        self.store.state = self.baseline()
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual(self.store.written[-1]["customer_probe"]["count"], 50)
        self.assertEqual(self.manual.requests, [])

    def test_new_customers_read_by_the_probe_explain_the_growth(self):
        self.add(101, 102)
        state = self.run_with(48)
        self.assertNotIn("wide", state["customer_probe"])
        self.assertEqual(state["modules"][CUSTOMERS]["dirty_since"], 0)

    def test_growth_the_probe_did_not_find_scans_on_across_rounds(self):
        state = self.run_with(49)
        self.assertTrue(state["customer_probe"]["wide"])
        self.read.reset_mock()
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual(len(self.read.call_args_list), self.sync.PROBE_MISSES + self.sync.PROBE_SCAN_ROUND)
        self.assertEqual(self.store.written[-1]["customer_probe"]["scan"], 101 + 3 + 10)

    def test_a_new_number_past_a_run_of_empty_ones_is_found(self):
        """DMS-TEST 12-19：新客户 152 前面 136–151 全是空号。"""
        self.add(118)
        self.run_with(50, wide=True, owed=1, owed_since=time.time())   # 上一轮已多出 1 位没读到
        self.assertEqual(self.store.verified, [], "first round scans 104–113")
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual([cid for cid, _ in self.store.verified], ["118"])
        state = self.store.written[-1]
        self.assertEqual(state["customer_probe"]["next"], 119)
        self.assertNotIn("wide", state["customer_probe"])
        self.assertEqual(state["modules"][CUSTOMERS]["dirty_since"], 0)

    def test_fewer_customers_marks_the_customer_group_for_the_night(self):
        self.defer.side_effect = lambda dataset: dataset == "customers"
        state = self.run_with(51)
        self.assertGreater(state["modules"][CUSTOMERS]["dirty_since"], 0)
        self.assertEqual(self.manual.requests, [], "the customer group is still read at night only")

    def test_an_unreadable_count_keeps_the_last_one(self):
        self.count.side_effect = DmsClientError("invalid customer count", "ERR_DMS_SNAPSHOT_INCOMPLETE")
        state = self.run_with(48)
        self.assertEqual(state["customer_probe"]["count"], 48)
        self.assertEqual(state["modules"][CUSTOMERS]["dirty_since"], 0)


class CountFollowUpTests(CustomerCountSignalTests):
    """审查 12-19：读满上限 / 放宽后的下一轮读到欠着的那几位，不能被当成「有人被删」。"""

    def test_the_round_after_a_capped_one_is_not_a_deletion(self):
        self.add(*range(101, 109))
        self.count.return_value = 58
        self.store.state = {**self.baseline(), "customer_probe": {"next": 101, "count": 50}}
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual(self.store.written[-1]["customer_probe"]["owed"], 3)
        self.catch_up(FakeEventLog(), background=True)
        state = self.store.written[-1]
        self.assertEqual(state["modules"][CUSTOMERS]["dirty_since"], 0)
        self.assertNotIn("owed", state["customer_probe"])
        self.assertEqual(len(self.store.verified), 8)

    def test_the_round_that_finds_the_far_number_is_not_a_deletion(self):
        self.add(108)
        self.count.return_value = 50
        self.store.state = {**self.baseline(), "customer_probe": {"next": 101, "count": 50, "owed": 1,
                                                                 "owed_since": time.time(), "wide": True}}
        self.dms.pop("108", None)
        self.add(105)
        self.catch_up(FakeEventLog(), background=True)
        state = self.store.written[-1]
        self.assertEqual([cid for cid, _ in self.store.verified], ["105"])
        self.assertEqual(state["modules"][CUSTOMERS]["dirty_since"], 0)
        self.assertNotIn("wide", state["customer_probe"])

    def test_growth_never_found_stops_widening_after_half_an_hour(self):
        self.defer.side_effect = lambda dataset: dataset == "customers"
        self.store.state = {**self.baseline(), "customer_probe": {
            "next": 101, "count": 49, "owed": 1, "owed_since": time.time() - self.sync.PENDING_SECONDS - 1}}
        self.catch_up(FakeEventLog(), background=True)
        state = self.store.written[-1]
        self.assertNotIn("wide", state["customer_probe"])
        self.assertGreater(state["modules"][CUSTOMERS]["dirty_since"], 0)

    def test_probed_customers_never_go_into_the_overlays(self):
        self.add(101)
        self.run_with(49)
        self.assertEqual(self.store.probed, ["101"])


class BookingQuickCreateTests(unittest.TestCase):
    """12-19 DMS-TEST 实测：订车单里快速建客只记在「ใบจอง」，动作「เพิ่ม [ลูกค้า]」、标识是客户代码。"""

    baseline = ChangeSyncTests.baseline
    catch_up = ChangeSyncTests.catch_up

    def setUp(self):
        ChangeSyncTests.setUp(self)

    def test_a_customer_made_on_a_booking_is_read_in_by_its_code(self):
        self.store.state = self.baseline(**{"ใบจอง": {"seq": 1214, "dirty_since": 0}})
        log = FakeEventLog({"ใบจอง": {"rows": [row(1215, "ใบจอง", "เพิ่ม [ลูกค้า]", CODE)]}})
        with patch.object(self.sync, "_search_customer", return_value="152") as search:
            self.catch_up(log)
        search.assert_called_once_with(log, CODE)
        self.assertEqual([cid for cid, _ in self.store.verified], ["152"])
        entry = self.store.written[-1]["modules"]["ใบจอง"]
        self.assertEqual((entry["seq"], entry["dirty_since"]), (1215, 0))

    def test_booking_rows_of_the_booking_itself_are_ignored(self):
        self.store.state = self.baseline(**{"ใบจอง": {"seq": 1194, "dirty_since": 0}})
        log = FakeEventLog({"ใบจอง": {"rows": [row(1196, "ใบจอง", "ยกเลิก", "BK000002612000002"),
                                              row(1195, "ใบจอง", "เพิ่ม", "BK000002612000002")]}})
        with patch.object(self.sync, "_search_customer") as search:
            self.catch_up(log)
        search.assert_not_called()
        self.assertEqual(self.store.code_reads, 0, "booking rows of its own never load the customer cache")
        self.assertEqual(self.store.verified, [])
        self.assertEqual(self.manual.requests, [], "a booking of its own never asks for a customer group read")
        entry = self.store.written[-1]["modules"]["ใบจอง"]
        self.assertEqual((entry["seq"], entry["dirty_since"]), (1196, 0))

    def test_the_booking_setting_module_rereads_the_company_group(self):
        self.store.state = self.baseline(**{"ตั้งค่าใบจอง": {"seq": 278, "dirty_since": 0}})
        self.catch_up(FakeEventLog({"ตั้งค่าใบจอง": {"rows": [row(279, "ตั้งค่าใบจอง", "แก้ไข", "ซ่อนราคารายการของแถม")]}}))
        self.assertEqual([r["dataset"] for r in self.manual.requests], ["company"])



def _stub_enqueue_once(test):
    """`pearnly_core.transaction.queue.enqueue_once` 的替身：照原样转给假 frappe 的 enqueue（带去重）。"""
    queue = types.ModuleType("pearnly_core.transaction.queue")
    queue.enqueue_once = lambda method, *, job_id, **kw: test.frappe.enqueue(method, job_id=job_id,
                                                                              deduplicate=True, **kw)
    core, transaction = types.ModuleType("pearnly_core"), types.ModuleType("pearnly_core.transaction")
    core.__path__, transaction.__path__ = [], []
    test.enterContext(patch.dict(sys.modules, {"pearnly_core": sys.modules.get("pearnly_core", core),
                                               "pearnly_core.transaction": transaction,
                                               "pearnly_core.transaction.queue": queue}))


class CustomerAuxTests(unittest.TestCase):
    """12-19 G4：称谓、客户分店模块白天一有新记录，就另排一个只读这几张小表的后台任务。"""

    baseline = ChangeSyncTests.baseline
    catch_up = ChangeSyncTests.catch_up

    def setUp(self):
        ChangeSyncTests.setUp(self)
        self.frappe.enqueue = Mock()
        _stub_enqueue_once(self)
        self.defer.side_effect = lambda dataset: dataset == "customers"

    def test_a_new_prefix_queues_the_small_table_read_and_keeps_the_night_fallback(self):
        self.store.state = self.baseline(**{"คำนำหน้านาม": {"seq": 5, "dirty_since": 0}})
        self.catch_up(FakeEventLog({"คำนำหน้านาม": {"rows": [row(6, "คำนำหน้านาม", "เพิ่ม", "นาย")]}}))
        [call] = self.frappe.enqueue.call_args_list
        self.assertEqual(call.args[0], "pearnly_dms.adapter.snapshot_sync.refresh_customer_aux")
        self.assertTrue(call.kwargs["deduplicate"])
        self.assertGreater(self.store.written[-1]["modules"]["คำนำหน้านาม"]["dirty_since"], 0)

    def test_a_second_change_the_same_day_queues_it_again_but_an_idle_minute_does_not(self):
        self.store.state = self.baseline(**{"คำนำหน้านาม": {"seq": 5, "dirty_since": 0}})
        self.catch_up(FakeEventLog({"คำนำหน้านาม": {"rows": [row(6, "คำนำหน้านาม", "เพิ่ม", "นาย")]}}))
        log = FakeEventLog({"คำนำหน้านาม": {"rows": [row(6, "คำนำหน้านาม", "เพิ่ม", "นาย")]}})
        self.catch_up(log)
        self.assertEqual(self.frappe.enqueue.call_count, 1, "nothing new: not queued again")
        self.catch_up(FakeEventLog({"คำนำหน้านาม": {"rows": [row(7, "คำนำหน้านาม", "แก้ไข", "นาง"),
                                                              row(6, "คำนำหน้านาม", "เพิ่ม", "นาย")]}}))
        self.assertEqual(self.frappe.enqueue.call_count, 2)
        self.assertEqual(self.store.written[-1]["modules"]["คำนำหน้านาม"]["aux_seq"], 7)

    def test_other_modules_do_not_queue_it(self):
        self.store.state = self.baseline(**{CARS: {"seq": 5, "dirty_since": 0}})
        self.catch_up(FakeEventLog({CARS: {"rows": [row(6, CARS, "เพิ่ม", "X1")]}}))
        self.frappe.enqueue.assert_not_called()


class UnloggedTableTests(unittest.TestCase):
    """12-19 G5：使用记录里没有模块的表，隔 10 分钟看一次记号（总数 / 单表摘要），变了重读那一组。"""

    baseline = ChangeSyncTests.baseline
    catch_up = ChangeSyncTests.catch_up

    def setUp(self):
        ChangeSyncTests.setUp(self)
        self.frappe.enqueue = Mock()
        _stub_enqueue_once(self)
        self.enterContext(patch.object(self.sync, "UNLOGGED_TABLES",
                                       (("vehicles", ("cargear",)), ("customer_aux", ("cusbank",)))))
        self.marks = {"vehicles": {"cargear": "n:4"}, "customer_aux": {"cusbank": "n:9"}}
        by_kinds = {("cargear",): "vehicles", ("cusbank",): "customer_aux"}
        self.enterContext(patch.object(self.sync, "table_marks",
                                       side_effect=lambda client, kinds: dict(self.marks[by_kinds[tuple(kinds)]])))

    def run_with(self, unlogged):
        self.store.state = {**self.baseline(), **({"unlogged": unlogged} if unlogged else {})}
        self.catch_up(FakeEventLog(), background=True)
        return self.store.written[-1].get("unlogged")

    def test_the_first_look_only_remembers(self):
        out = self.run_with(None)
        self.assertEqual(out["marks"], {"cargear": "n:4", "cusbank": "n:9"})
        self.assertEqual(self.manual.requests, [])
        self.frappe.enqueue.assert_not_called()

    def test_a_changed_count_rereads_its_group(self):
        self.run_with({"checked_at": 0, "marks": {"cargear": "n:3", "cusbank": "n:9"}})
        self.assertEqual([r["dataset"] for r in self.manual.requests], ["vehicles"])
        self.frappe.enqueue.assert_not_called()

    def test_a_changed_customer_bank_table_rereads_both_groups_that_hold_it(self):
        """12-20：cusbank 客户组小表存目录本身，公司组四张付款银行下拉也读它——两组都要重读。"""
        out = self.run_with({"checked_at": 0, "marks": {"cargear": "n:4", "cusbank": "n:8"}})
        self.assertEqual([r["dataset"] for r in self.manual.requests], ["company"])
        self.assertEqual(self.frappe.enqueue.call_args.args[0], "pearnly_dms.adapter.snapshot_sync.refresh_customer_aux")
        self.assertEqual(out["marks"]["cusbank"], "n:9")

    def test_an_unchanged_customer_bank_table_reads_nothing_more(self):
        out = self.run_with({"checked_at": 0, "marks": {"cargear": "n:4", "cusbank": "n:9"}})
        self.assertEqual(self.manual.requests, [])
        self.frappe.enqueue.assert_not_called()
        self.assertEqual(out["marks"], {"cargear": "n:4", "cusbank": "n:9"})

    def test_other_tables_do_not_spread_to_the_company_group(self):
        self.run_with({"checked_at": 0, "marks": {"cargear": "n:3", "cusbank": "n:9"}})
        self.assertEqual([r["dataset"] for r in self.manual.requests], ["vehicles"])

    def test_a_company_reread_that_cannot_be_queued_keeps_the_old_mark(self):
        """公司组登记不上：保留旧记号，下一轮还看得出「变了」再排一次，不丢这次改动。"""
        self.manual.fail = True
        out = self.run_with({"checked_at": 0, "marks": {"cargear": "n:4", "cusbank": "n:8"}})
        self.assertEqual(out["marks"]["cusbank"], "n:8")
        self.frappe.enqueue.assert_called_once()   # 另一组照排，不因公司组失败而少排

    def test_a_small_table_read_that_cannot_be_queued_keeps_the_old_mark(self):
        self.frappe.enqueue.side_effect = RuntimeError("queue unavailable")
        out = self.run_with({"checked_at": 0, "marks": {"cargear": "n:4", "cusbank": "n:8"}})
        self.assertEqual(out["marks"]["cusbank"], "n:8")
        self.assertEqual([r["dataset"] for r in self.manual.requests], ["company"])

    def test_a_vehicle_reread_that_cannot_be_queued_keeps_the_old_mark(self):
        self.manual.fail = True
        out = self.run_with({"checked_at": 0, "marks": {"cargear": "n:3", "cusbank": "n:9"}})
        self.assertEqual(out["marks"]["cargear"], "n:3")

    def test_inside_ten_minutes_nothing_is_read(self):
        self.store.state = {**self.baseline(), "unlogged": {"checked_at": time.time(), "marks": {"cargear": "n:1"}}}
        self.catch_up(FakeEventLog(), background=True)
        self.assertEqual(self.store.written[-1]["unlogged"]["marks"], {"cargear": "n:1"})
        self.assertEqual(self.manual.requests, [])

    def test_the_operator_path_never_reads_them(self):
        self.store.state = self.baseline()
        self.catch_up(FakeEventLog())
        self.assertNotIn("unlogged", self.store.written[-1])

    def test_an_unreadable_group_keeps_its_old_marks(self):
        self.marks["vehicles"] = None
        out = self.run_with({"checked_at": 0, "marks": {"cargear": "n:3", "cusbank": "n:9"}})
        self.assertEqual(out["marks"]["cargear"], "n:3")
        self.assertEqual(self.manual.requests, [])


class UnloggedTableGroupTests(unittest.TestCase):
    """同类核对（12-20）：没有使用记录的表登记在它真正所在的那一组；别的组另存的副本登记在 `UNLOGGED_ALSO`。"""

    def setUp(self):
        ChangeSyncTests.setUp(self)

    def test_each_unlogged_table_sits_in_the_group_its_catalogue_says(self):
        from pearnly_dms.client.catalogue_schema import REGISTRY as VEHICLES
        from pearnly_dms.client.company_catalogue_schema import REGISTRY

        home = {kind: spec["dataset"] for kind, spec in {**VEHICLES, **REGISTRY}.items()}
        for dataset, kinds in self._real():
            for kind in kinds:
                self.assertEqual(home[kind], dataset, kind)

    def test_the_customer_bank_copy_in_the_company_group_is_registered(self):
        """公司组的四张付款银行下拉读的是 cusbank：少登记这一条，白天增删就只更新客户组那一份。"""
        self.assertIn("company", self.sync.UNLOGGED_ALSO["cusbank"])
        valid = {dataset for dataset, _ in self._real()}
        for kind, targets in self.sync.UNLOGGED_ALSO.items():
            self.assertTrue(set(targets) <= valid, kind)
            self.assertNotIn(dict((k, d) for d, ks in self._real() for k in ks)[kind], targets, kind)

    def _real(self):
        """`UNLOGGED_TABLES` 的真实值（共用的 setUp 把它换成了空元组）。"""
        import ast
        import inspect
        source = inspect.getsource(self.sync)
        node = next(n for n in ast.parse(source).body if isinstance(n, ast.Assign)
                    and getattr(n.targets[0], "id", "") == "UNLOGGED_TABLES")
        return ast.literal_eval(node.value)


class TableMarkTests(unittest.TestCase):
    """`change_sync.table_marks`：每张表 1 个请求；列表表比第 1 页内容（改名也看得出），单表比表单现有值。"""

    PAGE = ('dt::\t<div data-val="1" onclick="ctllistdata(1)"><div class="detaildata"><div><p>A</p><p>%s</p></div></div></div>'
            '<div data-val="2" onclick="ctllistdata(2)"><div class="detaildata"><div><p>B</p><p>เกียร์ออโต้</p></div></div></div>')

    def setUp(self):
        ChangeSyncTests.setUp(self)

    def mark(self, body, kind="cargear"):
        client = Mock()
        client._post_text.return_value = body
        client._parse_form_defaults = lambda page: {"cbhidefreebiesprice": "1" if "checked" in page else ""}
        return self.sync.table_marks(client, (kind,))[kind], client

    def test_a_list_table_mark_is_one_request_for_its_first_page(self):
        mark, client = self.mark(self.PAGE % "ธรรมดา")
        self.assertTrue(mark.startswith("p:2:"))
        client._post_text.assert_called_once_with("cargear/component/showdata.php",
            {"sd": "", "ftd": "1", "selcolsort": "1", "selcolsorttype": "1", "sdtamt": "100", "sdtpage": "1"})

    def test_a_rename_changes_the_mark_though_the_count_does_not(self):
        """DMS-TEST 12-19：cargear 改名不进使用记录、总数不变。"""
        self.assertNotEqual(self.mark(self.PAGE % "ธรรมดา")[0], self.mark(self.PAGE % "ธรรมดา แก้")[0])
        self.assertEqual(self.mark(self.PAGE % "ธรรมดา")[0], self.mark(self.PAGE % "ธรรมดา")[0])

    def test_an_empty_table_is_its_own_mark(self):
        self.assertEqual(self.mark("ndt::")[0], "p:0")

    def test_a_single_record_table_is_marked_by_its_values(self):
        on = self.mark('<form id="frm"><input name="cbhidefreebiesprice" checked></form>', "setcbc")[0]
        off = self.mark('<form id="frm"><input name="cbhidefreebiesprice"></form>', "setcbc")[0]
        self.assertTrue(on.startswith("h:"))
        self.assertNotEqual(on, off)

    def test_anything_else_is_not_a_mark(self):
        for body in ("err::x", "<html>login</html>"):
            with self.assertRaises(DmsClientError):
                self.mark(body)
        with self.assertRaises(DmsClientError):
            self.mark("<html>login</html>", "setcbc")


if __name__ == "__main__":
    unittest.main()
