"""心跳不再每分钟重写整份上报记录（2026-10-07），多台电脑后更不写连接配置（ADR-021 第 2 批）。

小助手每分钟报到一次；以前每次都把连接这一行（含几百 KB 的上报记录）整行写回，全量进数据库日志。报到时间只记在密钥行。
第 2 批起账套名单进可达行、主档进账套资料，连接的上报记录只剩当前上报那把密钥的绑定、版本与被拦的更新：内容没变、
上报的密钥没变就不写连接这一行；名单、主档变了也只写它们自己的行。不连库、不依赖 Frappe（`cowork_pool_fake`）。
"""
import importlib.util
import json
import pathlib
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import cowork_pool_fake as fake  # noqa: E402

fake.install()

from pearnly_cowork.connections import access, collector, model, pool, snapshots, state  # noqa: E402
from pearnly_cowork.connections.reports import plan_report  # noqa: E402
from pearnly_cowork.targets.projection import normalize_projection  # noqa: E402

BOOK = r"C:\EXP\BOOK"
SETS = [{"code": "BOOK", "path": BOOK, "root": r"C:\EXP", "writable": True}]
NOW = datetime(2026, 10, 7, 4, 0)


def heartbeat(**extra):
    return {"account_set": BOOK, "account_sets": SETS, "accounts": [{"code": "1100"}], "companion_version": "1.5.1",
            **extra}


class ReportWrites(unittest.TestCase):
    def setUp(self):
        fake.DB.clear()
        self.doc = fake.Doc(doctype="Cowork ERP Connection", name="CONN", workspace="W", client="", adapter="express",
                            enabled=1, binding_generation=0, record_revision=1, projection_heads="{}",
                            config_json=model.dumps({"account_set": BOOK, "express_root": r"C:\EXP"}),
                            report_credential="CRED", report_generation=1,
                            report_json=model.dumps({"agent_last_seen_at": "2026-10-07T03:59:00+00:00",
                                                     "reported_account_sets": SETS,
                                                     "account_sets_seen_at": "2026-10-07T03:59:00+00:00"}))
        fake.DB.docs["Cowork ERP Connection"] = {"CONN": self.doc}
        self.writes = []
        original = access.write

        def write(doc):
            # 只数上报记录这一列的写入（目录指针 `projection_heads` 变了另写，见下面 SnapshotHeads）
            if doc.get("doctype") == "Cowork ERP Connection" and doc.report_json != self.last:
                self.writes.append(doc.report_json)
                self.last = doc.report_json
            return original(doc)

        self.last = self.doc.report_json

        access.write = write
        self.addCleanup(setattr, access, "write", original)
        self.pc = fake.Computer(self.doc, "PC")

    def report(self, body, minute=0, **kwargs):
        return self.pc.report(body, NOW + timedelta(minutes=minute), **kwargs)

    def test_unchanged_reports_do_not_rewrite_the_connection(self):
        self.report(heartbeat())
        self.assertEqual(len(self.writes), 1)  # 升级后第一拍：去掉旧时间戳与旧名单，写一次
        stored = json.loads(self.doc.report_json)
        # 第 3 批：上报绑定与版本也不再记在连接行上（证据 v2 不绑密钥，版本属于各台电脑）
        self.assertEqual(set(stored), set())
        for minute in range(1, 6):
            self.report(heartbeat(), minute)
        self.assertEqual(len(self.writes), 1)  # 之后每分钟内容相同：一行都不写

    def test_changed_masters_go_to_the_account_sets_facts_not_the_connection(self):
        self.report(heartbeat())
        self.report(heartbeat(accounts=[{"code": "1100"}, {"code": "2100"}]), 1)
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(len(pool.facts("CONN", BOOK)["reported_accounts"]), 2)
        # 换了上报的密钥（同一台电脑重新配对）、另一台电脑轮流上报：连接这一行都不写（第 2 批审查 9b）
        self.pc.credential, self.pc.generation = "CRED-NEW", 3
        self.report(heartbeat(), 2)
        other = fake.Computer(self.doc, "PC-2", credential="CRED-2")
        for minute in (3, 4, 5):
            (other if minute % 2 else self.pc).report(heartbeat(companion_version="1.6.0" if minute % 2 else "1.5.1"),
                                                      NOW + timedelta(minutes=minute))
        self.assertEqual(len(self.writes), 1)
        self.assertEqual((self.doc.report_credential, self.doc.report_generation), ("CRED", 1))

    def test_heartbeats_never_rewrite_the_configuration(self):
        before = (self.doc.config_json, self.doc.record_revision)
        self.report(heartbeat(account_set=r"C:\EXP\OTHER", mapping={"revenue_acc": "4999"}))
        self.assertEqual((self.doc.config_json, self.doc.record_revision), before)
        self.assertEqual(self.pc.state["revenue_acc"], "4999")  # 记在这台电脑上（服务端在电脑行，`devices.record_report`）

    def test_an_unchanged_heartbeat_keeps_the_catalog_and_writes_nothing(self):
        """心跳瘦身（2026-10-08）：小助手只报「账套名单没变」时，可达行与目录原样保留，不发目录观测，连接这一行也不写。"""
        self.report(heartbeat())
        published = len(fake.DB.rows("Cowork ERP Snapshot"))
        slim = plan_report({"account_set": BOOK, "account_sets_unchanged": True}, {}, NOW.replace(tzinfo=timezone.utc))
        self.assertEqual((slim.observations, slim.account_sets), ([], None))
        for minute in range(1, 4):
            self.report({"account_set": BOOK, "account_sets_unchanged": True, "companion_version": "1.5.1"}, minute)
        self.assertEqual(list(pool.local_paths("CONN", "PC")), [BOOK.lower()])
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(len(fake.DB.rows("Cowork ERP Snapshot")), published)

    def test_going_offline_does_not_rewrite_the_connection(self):
        # 下线记在这把密钥的报到时间上（`credentials.record_seen(offline=True)`），连接行不写
        self.report(heartbeat())
        self.report({"offline": True}, 1)
        self.report({"offline": True}, 2)
        self.assertEqual(len(self.writes), 1)


class SnapshotHeads(unittest.TestCase):
    def test_the_same_catalog_does_not_rewrite_the_connection(self):
        plan = plan_report(heartbeat(), {}, NOW.replace(tzinfo=timezone.utc))
        normalized = normalize_projection(plan.observations[0])
        doc = fake.Doc(name="CONN", adapter="express", record_revision=1, binding_generation=0,
                       workspace="W", client="", projection_heads="{}")
        current = fake.Doc(name="SNAP", connection="CONN", connection_revision=1, projection_revision=4,
                           content_hash=model.fingerprint([normalized.source_hash, model.preparation(None)]))
        writes = []
        original_write, original_read = snapshots.access.write, snapshots.state.read
        snapshots.access.write, snapshots.state.read = writes.append, lambda *a, **k: current
        try:
            _kind, _key, head_key = state.scope(None, "express")  # 例行心跳的目录挂在端点上
            doc.projection_heads = model.dumps({head_key: {"snapshot_id": "SNAP", "revision": 4,
                                                           "request_id": None, "status": "fresh"}})
            result = snapshots.publish(doc, normalized)
            self.assertEqual((result["published"], writes), (False, []))  # 同一份目录：不建快照、不写连接
            doc.projection_heads = model.dumps({head_key: {"snapshot_id": "SNAP", "revision": 4,
                                                           "request_id": None, "status": "pending"}})
            snapshots.publish(doc, normalized)
            self.assertEqual(writes, [doc])  # 指针状态变了才写一次
        finally:
            snapshots.access.write, snapshots.state.read = original_write, original_read


class OldCatalogs(unittest.TestCase):
    """旧的账套目录只留被顶下去 7 天以内的（12-24，`snapshots.trim`）。"""

    NOW = datetime(2026, 12, 24, 4, 0)
    ENDPOINT = ("endpoint", "@endpoint")

    def setUp(self):
        fake.DB.clear()
        self.doc = self.connection("CONN")

    def connection(self, name, heads="{}"):
        doc = fake.Doc(doctype="Cowork ERP Connection", name=name, workspace="W", client="", adapter="express", enabled=1,
                       binding_generation=0, record_revision=1, projection_heads=heads)
        fake.DB.docs.setdefault("Cowork ERP Connection", {})[name] = doc
        return doc

    def saved(self, name, days_ago, scope=ENDPOINT, connection="CONN", revision=1):
        fake.DB.docs.setdefault("Cowork ERP Snapshot", {})[name] = fake.Doc(
            doctype="Cowork ERP Snapshot", name=name, connection=connection, connection_revision=1, scope_kind=scope[0],
            scope_key=scope[1], projection_revision=revision, content_hash=name,
            installed_at=self.NOW - timedelta(days=days_ago))

    def point(self, *names):
        self.doc.projection_heads = model.dumps({name: {"snapshot_id": name, "revision": 1} for name in names})

    def left(self):
        return sorted(fake.DB.docs["Cowork ERP Snapshot"])

    def test_only_those_replaced_for_seven_days_go(self):
        for name, days in (("a", 30), ("b", 20), ("c", 6), ("d", 1)):
            self.saved(name, days)
        self.point("d")
        self.assertEqual(snapshots.trim(self.doc, now=self.NOW), 1)
        self.assertEqual(self.left(), ["b", "c", "d"])  # b 到 6 天前才被顶下去，还在 7 天里

    def test_the_pointed_one_and_the_last_of_each_scope_stay_however_old(self):
        book = ("account_set", "x")
        self.saved("pointed", 90)
        self.saved("newer", 80)
        self.saved("gone", 90, scope=book)
        self.saved("last", 80, scope=book)  # 改过配置、指针清空了：这个范围只剩它
        self.saved("other", 90, connection="CONN-2")
        self.saved("other-2", 80, connection="CONN-2")
        self.point("pointed")
        self.assertEqual(snapshots.trim(self.doc, now=self.NOW), 1)
        self.assertEqual(self.left(), ["last", "newer", "other", "other-2", "pointed"])

    def test_an_unreadable_pointer_deletes_nothing(self):
        self.saved("a", 90)
        self.saved("b", 80)
        self.doc.projection_heads = '{"x": "b"}'
        self.assertEqual(snapshots.trim(self.doc, now=self.NOW), 0)
        self.assertEqual(self.left(), ["a", "b"])

    def test_storing_a_new_catalog_collects_the_old_ones(self):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.NOW = now
        for name, days in (("a", 30), ("b", 20), ("c", 9)):
            self.saved(name, days)
        _kind, _key, head_key = state.scope(None, "express")
        self.doc.projection_heads = model.dumps({head_key: {"snapshot_id": "c", "revision": 1}})
        plan = plan_report(heartbeat(), {}, now.replace(tzinfo=timezone.utc))
        first = snapshots.publish(self.doc, normalize_projection(plan.observations[0]))
        self.assertEqual(self.left(), sorted([first["snapshot_id"], "c"]))  # c 刚被顶下去，留
        again = snapshots.publish(self.doc, normalize_projection(plan.observations[0]))
        self.assertEqual((again["published"], len(self.left())), (False, 2))

    def test_the_patch_collects_the_backlog_in_batches_and_reruns_clean(self):
        spec = importlib.util.spec_from_file_location("old_snapshots_patch", fake.APP / "pearnly_cowork" / "patches"
                                                      / "v0_0_35_old_directory_snapshots.py")
        patch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(patch)
        self.NOW = datetime.now(timezone.utc).replace(tzinfo=None)
        total = snapshots.TRIM_BATCH * 2 + 10
        for index in range(total):
            self.saved(f"s{index:03}", 200 - index, revision=index)
        self.point(f"s{total - 1:03}")
        self.connection("BROKEN", heads="{not json")
        self.saved("x", 90, connection="BROKEN")
        self.saved("y", 80, connection="BROKEN")
        commits, errors = [], []
        frappe = types.SimpleNamespace(
            get_all=lambda *a, **k: ["BROKEN", "CONN"], get_traceback=lambda: "", log_error=lambda **k: errors.append(k),
            db=types.SimpleNamespace(commit=lambda: commits.append(len(self.left())), rollback=lambda: None))
        patch.frappe = frappe
        patch.execute()
        self.assertEqual(self.left(), [f"s{total - 1:03}", "x", "y"])  # 指针坏了的那条连接一份不删
        self.assertEqual(len(errors), 1)
        self.assertEqual(commits[1:4], [total - 50 + 2, total - 100 + 2, 3])
        commits.clear()
        patch.execute()
        self.assertEqual(set(commits), {3})


if __name__ == "__main__":
    unittest.main()
