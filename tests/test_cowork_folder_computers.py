"""网页设置里只读的「连接」（`folder_intake.rules.computers`，2026-10-10）：连着的电脑、在不在线、网页可读取的文件夹。

在 bench 的 Python 下运行（需要 frappe 可导入，不连库）。
"""
import json
from types import SimpleNamespace
import unittest
from unittest import mock

import frappe

from pearnly_cowork.folder_intake import rules


def doc(name, adapter):
    return SimpleNamespace(name=name, adapter=adapter, label=adapter.upper())


VIEWS = {
    "C-E": {"label": "OFFICE-PC", "fresh": True, "version": "1.4.0", "roots": [{"id": "r1", "label": r"D:\\Invoices"}]},
    "C-M": {"label": "MR.ERP", "fresh": False, "version": "", "roots": []},
    "C-OLD": {"label": "OLD-PC", "fresh": False, "version": "1.3.20", "roots": []},
}


class Computers(unittest.TestCase):
    def run_computers(self, records, online=(), denied=(), members=None, owners=None, user="me@example.com",
                      manager=False, links=None, reporting=()):
        """``members``：各条连接上的电脑（ADR-021 第 4 批：一台电脑一行）；不给就每条连接一台，在线按 ``online``。"""
        docs = {r["name"]: doc(r["name"], r["adapter"]) for r in records}
        members = members if members is not None else {
            name: {"PC-" + name: {"online": name in online}} for name in docs}

        def connection(name):
            if name in denied:
                raise frappe.PermissionError
            return docs[name]

        with mock.patch.object(rules, "_require") as require, \
                mock.patch.object(rules.connections, "records", return_value=records), \
                mock.patch.object(rules, "_connection", side_effect=connection), \
                mock.patch.object(rules, "_managed_connection", side_effect=lambda name: docs.get(name)), \
                mock.patch.object(rules.readers, "members", side_effect=lambda n: members.get(n, {})), \
                mock.patch.object(rules.devices, "owners", side_effect=lambda names: {
                    name: owner for name, owner in (owners or {}).items() if name in names}), \
                mock.patch.object(rules.devices, "links", side_effect=lambda names: {
                    name: link for name, link in (links or {}).items() if name in names}), \
                mock.patch("pearnly_cowork.companion.credentials.manages", return_value=manager), \
                mock.patch.object(rules.frappe, "session", SimpleNamespace(user=user)), \
                mock.patch.object(rules, "_reader_view",
                                  side_effect=lambda d, device="", peer=None: VIEWS.get(f"{device}|{d.name}", VIEWS[d.name])), \
                mock.patch.object(rules.frappe, "clear_messages"), \
                mock.patch("pearnly_cowork.connections.pool.reporting", side_effect=lambda names: set(reporting)):
            result = rules.computers()
        require.assert_called_once_with()   # 与定时任务页同一判据：录入权限
        return result

    def test_lists_connected_computers_with_status_and_folders(self):
        result = self.run_computers([{"name": "C-E", "adapter": "express", "enabled": 1},
                                     {"name": "C-OLD", "adapter": "mrerp", "enabled": 1}], online={"C-E"})
        self.assertEqual(result, [
            {"adapter": "express", "device": "OFFICE-PC", "online": True, "version": "1.4.0", "folders": [r"D:\\Invoices"],
             "id": "PC-C-E", "connection": "C-E", "can_remove": False, "user": "", "last_seen": "", "link": None,
             "adapters": ["express"]},
            {"adapter": "mrerp", "device": "OLD-PC", "online": False, "version": "1.3.20", "folders": [],
             "id": "PC-C-OLD", "connection": "C-OLD", "can_remove": False, "user": "", "last_seen": "", "link": None,
             "adapters": ["mrerp"]}])

    def test_each_row_says_who_signed_in_last_and_when_it_last_reported(self):
        # 12-16 连接页：同名的几台（同一台电脑的两个 Windows 用户、换过设备密钥）靠这两项分得清；最后报到按 UTC 写成 ISO
        import datetime
        # 取「昨天」而不是写死日期：没报过账本、不在线满 7 天的记录不列（4.10），写死的 12-15 到 12-22 就过了线
        seen = (datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
                - datetime.timedelta(days=1))
        result = self.run_computers([{"name": "C-E", "adapter": "express", "enabled": 1}],
                                    members={"C-E": {"PC1": {"online": False, "user": "a@example.com", "last_seen": seen},
                                                     "PC2": {"online": True}}})
        self.assertEqual([(row["id"], row["user"], row["last_seen"]) for row in result],
                         [("PC1", "a@example.com", seen.strftime("%Y-%m-%dT%H:%M:%SZ")), ("PC2", "", "")])

    def test_one_computer_on_express_and_mrerp_is_one_row_and_dead_records_are_hidden(self):
        """云端 Express 第二阶段 4.10：同一台电脑挂在 Express 与 MR.ERP 两条连接上合成一行（adapters 两种、文件夹并起来）；
        Express 上从没报过账本、不在线满 7 天的死记录不列，报过账本的照列。"""
        import datetime as dt

        old = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(days=8)
        records = [{"name": "C-M", "adapter": "mrerp", "enabled": 1}, {"name": "C-E", "adapter": "express", "enabled": 1}]
        members = {"C-E": {"PC1": {"online": True}, "DEAD": {"online": False, "last_seen": old},
                           "KEPT": {"online": False, "last_seen": old}},
                   "C-M": {"PC1": {"online": False}}}
        views = {**VIEWS, "PC1|C-M": {**VIEWS["C-M"], "label": "OFFICE-PC", "fresh": True, "roots": [{"label": "E:\\Scan"}]},
                 "DEAD|C-E": {**VIEWS["C-E"], "label": "OFFICE-PC"}, "KEPT|C-E": {**VIEWS["C-E"], "label": "ACC-02"}}
        with mock.patch.dict(VIEWS, views):
            result = self.run_computers(records, members=members, reporting={"KEPT"})
        self.assertEqual([(row["id"], row["adapter"], row["adapters"]) for row in result],
                         [("PC1", "express", ["express", "mrerp"]), ("KEPT", "express", ["express"])])
        self.assertEqual(result[0]["folders"], [r"D:\\Invoices", "E:\\Scan"])
        self.assertEqual(result[1]["last_seen"], old.strftime("%Y-%m-%dT%H:%M:%SZ"))

    def test_a_cloud_computer_says_which_computer_it_came_through(self):
        """云端 Express（11-15 评估第 6 节）：经桥连上来的电脑这一行带 ``link``（云端 ``{kind, via, host}``），其余 None。"""
        cloud = {"kind": "cloud", "via": "ACC-01", "host": "z1.tsplus.example"}
        members = {"C-E": {"PC1": {"online": True}, "PC2": {"online": True}}}
        with mock.patch.dict(VIEWS, {"PC2|C-E": {**VIEWS["C-E"], "label": "CLOUD-PC"}}):
            result = self.run_computers([{"name": "C-E", "adapter": "express", "enabled": 1}], members=members,
                                        links={"PC2": cloud})
        self.assertEqual([(row["id"], row["link"]) for row in result], [("PC1", None), ("PC2", cloud)])

    def test_the_owner_or_an_admin_may_remove_a_computer(self):
        """第 6 批「电脑」列表：登记人或管理员才给 ``can_remove``；没挂电脑的旧槽位密钥（不是电脑记录）不给。
        测试环境残留的常驻标记不再列出（ADR-021 第 56 条）。"""
        members = {"C-E": {"PC1": {"online": True, "always_on": True}, "PC2": {"online": False},
                           "KEY-OLD": {"online": False}}}
        views = {**VIEWS, "PC2|C-E": {**VIEWS["C-E"], "label": "ACC-02"}, "KEY-OLD|C-E": {**VIEWS["C-E"], "label": "OLD"}}
        owners = {"PC1": "me@example.com", "PC2": "boss@example.com"}
        records = [{"name": "C-E", "adapter": "express", "enabled": 1}]
        with mock.patch.dict(VIEWS, views):
            mine = self.run_computers(records, members=members, owners=owners)
            boss = self.run_computers(records, members=members, owners=owners, user="admin@example.com", manager=True)
        self.assertEqual([(row["id"], row["can_remove"]) for row in mine],
                         [("KEY-OLD", False), ("PC1", True), ("PC2", False)])
        self.assertFalse(any("always_on" in row for row in mine))
        self.assertEqual([(row["id"], row["can_remove"]) for row in boss],
                         [("KEY-OLD", False), ("PC1", True), ("PC2", True)])

    def test_an_admin_off_the_use_list_still_sees_and_may_remove_the_computers(self):
        """第 6 批审查第 6 条：管理员关掉全所可用、名单里没勾自己，「电脑」列表照样列池里的电脑（同 `records` 的管理口径），
        不然就没人移除得了；不是管理员的照旧只看自己能用的连接。"""
        records = [{"name": "C-E", "adapter": "express", "enabled": 1}]
        members, owners = {"C-E": {"PC1": {"online": True}}}, {"PC1": "me@example.com"}
        boss = self.run_computers(records, members=members, owners=owners, denied={"C-E"}, user="admin@example.com",
                                  manager=True)
        self.assertEqual([(row["id"], row["can_remove"]) for row in boss], [("PC1", True)])
        self.assertEqual(self.run_computers(records, members=members, owners=owners, denied={"C-E"}), [])

    def test_taking_logs_lists_every_enabled_connection_without_asking_who_it_is(self):
        """取电脑日志（`logs_api`，12-23）：核过管理员就列本站启用的连接上的全部电脑，同 ERP。没有角色行的 Administrator 原来按连接逐条
        核人被拒；每一行的样子与「连接」页同一份，已停用的连接不取。停用的账号、不是管理员的照旧拒。"""
        from pearnly_cowork.folder_intake import logs_api

        records = [{"name": "C-E", "adapter": "express", "enabled": 1}]
        members = {"C-E": {"PC1": {"online": True}}}
        page = self.run_computers(records, members=members)
        asked = {}

        def names(doctype, filters=None, **kwargs):
            asked.update(filters)
            return ["C-E"]

        with mock.patch.object(rules.frappe, "get_all", side_effect=names), \
                mock.patch.object(rules.frappe, "get_doc", side_effect=lambda _doctype, name: doc(name, "express")), \
                mock.patch.object(rules.connections, "records", side_effect=AssertionError("asked who it is")), \
                mock.patch.object(rules, "_connection", side_effect=AssertionError("asked who it is")), \
                mock.patch.object(rules.readers, "members", side_effect=lambda name: members[name]), \
                mock.patch.object(rules.devices, "owners", return_value={}), mock.patch.object(rules.devices, "links", return_value={}), \
                mock.patch.object(rules.frappe, "session", SimpleNamespace(user="Administrator")), \
                mock.patch.object(rules, "_reader_view", side_effect=lambda d, device="", peer=None: VIEWS[d.name]):
            self.assertEqual(rules.site_computers(), page)
            self.assertEqual((asked["enabled"], asked["adapter"], asked["client"]), (1, ["in", ["express", "mrerp"]], ["is", "not set"]))
            with mock.patch.object(logs_api.logs, "require_admin", return_value="Administrator"), \
                    mock.patch.object(logs_api.frappe, "db", mock.Mock(get_value=lambda *a: 1)):
                self.assertEqual(logs_api.computers(), page)
            for require, enabled in ((mock.Mock(side_effect=frappe.PermissionError), 1), (mock.Mock(return_value="left@example.com"), 0)):
                with mock.patch.object(logs_api.logs, "require_admin", require), \
                        mock.patch.object(logs_api.frappe, "db", mock.Mock(get_value=lambda *a, on=enabled: on)), \
                        mock.patch.object(logs_api.frappe, "throw", side_effect=lambda _text, kind: (_ for _ in ()).throw(kind())), \
                        mock.patch.object(logs_api, "_", side_effect=str), \
                        self.assertRaises(frappe.PermissionError):
                    logs_api.computers()

    def test_express_online_follows_the_heartbeat_not_the_folder_sync(self):
        result = self.run_computers([{"name": "C-E", "adapter": "express", "enabled": 1}], online=())
        self.assertFalse(result[0]["online"])

    def test_every_computer_of_a_pool_is_its_own_row(self):
        """多台电脑（ADR-021 第 4 批）：同一个 Express 池里两台电脑各一行，各看各的心跳。"""
        views = {**VIEWS, "PC2|C-E": {"label": "ACC-02", "fresh": False, "version": "1.6.0", "roots": []}}
        with mock.patch.dict(VIEWS, views):
            result = self.run_computers([{"name": "C-E", "adapter": "express", "enabled": 1}],
                                        members={"C-E": {"PC1": {"online": True}, "PC2": {"online": False}}})
        self.assertEqual([(row["device"], row["online"]) for row in result], [("OFFICE-PC", True), ("ACC-02", False)])

    def test_a_blocked_update_is_one_more_line_only_when_there_is_one(self):
        # 教程问题第 1 条：CC 桌面版的自动更新被 Windows 拦下 → 这一行多带 update_blocked（版本 + 时刻），网页如实显示一句
        blocked = {"version": "1.5.2", "at": "2026-10-13T11:18:00+00:00"}
        views = {**VIEWS, "C-E": {**VIEWS["C-E"], "update_blocked": blocked}}
        with mock.patch.dict(VIEWS, views):
            result = self.run_computers([{"name": "C-E", "adapter": "express", "enabled": 1},
                                         {"name": "C-OLD", "adapter": "mrerp", "enabled": 1}], online={"C-E"})
        self.assertEqual(result[0]["update_blocked"], blocked)
        self.assertNotIn("update_blocked", result[1])

    def test_reader_view_takes_the_block_from_the_heartbeat_for_express_and_the_sync_for_mrerp(self):
        blocked = {"version": "1.5.2", "at": "2026-10-13T11:18:00Z"}
        shown = {"version": "1.5.2", "at": "2026-10-13T11:18:00+00:00"}

        def view(adapter, report, state):
            peer = {"version": report.get("companion_version")} if adapter == "express" else {}
            with mock.patch.object(rules.readers, "state", return_value=state), \
                    mock.patch.object(rules.devices, "newest_version", return_value=""), \
                    mock.patch.object(rules.agent, "fresh", return_value=True), \
                    mock.patch.object(rules.frappe, "db", SimpleNamespace(get_value=lambda *a, **k: json.dumps(report))):
                return rules._reader_view(doc("C-1", adapter), "PC1", peer)["update_blocked"]

        # Express：以心跳报的为准（文件夹同步那份不算）
        self.assertEqual(view("express", {"update_blocked": blocked, "companion_version": "1.5.1"},
                              {"version": "1.5.1"}), shown)
        self.assertIsNone(view("express", {"companion_version": "1.5.1"},
                               {"version": "1.5.1", "update_blocked": blocked}))
        # 已经手动装上 1.5.2：旧值还没清也不显示
        self.assertIsNone(view("express", {"update_blocked": blocked, "companion_version": "1.5.2"}, {}))
        # MR.ERP 的电脑只读文件夹：以文件夹同步报的为准
        self.assertEqual(view("mrerp", {}, {"version": "1.5.1", "update_blocked": blocked}), shown)
        self.assertIsNone(view("mrerp", {"update_blocked": blocked}, {"version": "1.5.1"}))

    def test_skips_never_connected_disabled_other_and_not_permitted(self):
        result = self.run_computers([{"name": "C-M", "adapter": "mrerp", "enabled": 1},
                                     {"name": "C-E", "adapter": "express", "enabled": 0},
                                     {"name": "C-X", "adapter": "line", "enabled": 1},
                                     {"name": "C-OLD", "adapter": "mrerp", "enabled": 1}], denied={"C-OLD"})
        self.assertEqual(result, [])


if __name__ == "__main__":
    unittest.main()
