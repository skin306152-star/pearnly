"""交给电脑做的活派给哪台（用户 12-14「我在这台电脑操作，和其它电脑有什么关系？不是全以这台电脑的操作读写为主吗？」）：
共用纯规则 `pearnly_core.cc_desktop.wire.route_contracts` 的统一顺序。

- 发起的这台（提交人此刻在用的对话页开在哪台 CC 的窗口里：心跳报的页面编号）够得到、在线就先给它；
- 否则提交人名下其他在线的电脑；名下都不在线才由公司里能替他做的电脑做（11-17 口径不变）；
- 一台做失败（读失败 / 读回空 / 领了超时 / 写的普通失败）先让给没试过、在线的别的电脑；全部试过才停；
- 让最多 15 秒：让的那台一直没来，谁来谁做，不因让而卡住；
- 黏住的那台（主档索引没重建）不让；结果不明钉回原电脑（防重写）由通道守，规则里定时任务、钉住的单不让。

通道上用模拟电脑走真实领取 / 交回接口的场景测试在：ERP `test_cc_desktop_channel.DeviceRouting`、Cowork 按需读
`test_cowork_companion_requests.DeviceRoutingTests`、Cowork 读账套资料 `test_cowork_any_set_catalog.DeviceRouting`。
"""
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
from pearnly_core.cc_desktop.wire import route_contracts as rc  # noqa: E402

NOW = datetime(2026, 12, 14, 6, 0, 0)
ME, OTHER = "acc@x", "other@x"
HERE, MINE, COLLEAGUE = "PC-HERE", "PC-MINE", "PC-COLLEAGUE"


def peers(**online):
    """三台：HERE、MINE 都是 ME 登录过的（一人多机），COLLEAGUE 是同事的；HERE 的对话页编号 page-here。"""
    found = {HERE: rc.Peer(users=frozenset({ME}), online=True, page="page-here"),
             MINE: rc.Peer(users=frozenset({ME}), online=True, page="page-mine"),
             COLLEAGUE: rc.Peer(users=frozenset({OTHER}), online=True, page="page-colleague")}
    return {name: peer._replace(online=online.get(name, peer.online)) for name, peer in found.items()}


class Origin(unittest.TestCase):
    def test_the_computer_whose_window_shows_the_page_is_the_origin(self):
        self.assertEqual(rc.origin(ME, "page-here", peers()), HERE)
        self.assertEqual(rc.origin(ME, "page-mine", peers()), MINE)

    def test_no_origin_from_a_browser_or_a_colleagues_window_or_an_unknown_page(self):
        self.assertEqual(rc.origin(ME, "", peers()), "")                 # 浏览器 / 手机 / LINE：没有在用的 CC 页面
        self.assertEqual(rc.origin(ME, "page-browser", peers()), "")     # 页面不在任何一台 CC 的窗口里
        self.assertEqual(rc.origin(ME, "page-colleague", peers()), "")   # 同事那台的页面：不是他的电脑
        legacy = {**peers(), "PC-OLD": rc.Peer(users=frozenset(), online=True, page="page-old")}
        self.assertEqual(rc.origin(ME, "page-old", legacy), "")          # 没有登录记录的旧电脑不算「他在用的这台」

    def test_heartbeat_page_is_stored_only_when_it_looks_like_a_page_id(self):
        self.assertEqual(rc.stored_page("abc123-Xy_9"), "abc123-Xy_9")
        self.assertEqual(rc.stored_page(""), "")              # 这台此刻没有开着的对话页：清掉
        self.assertEqual(rc.stored_page("a b"), "")
        self.assertIsNone(rc.stored_page(None))               # 旧版不报：不动
        self.assertIsNone(rc.stored_page(123))

    def test_why_an_update_is_on_hold_is_a_version_and_a_known_reason(self):
        self.assertEqual(rc.stored_hold("1.12.50:account_busy"), "1.12.50:account_busy")
        self.assertEqual(rc.stored_hold(""), "")              # 没在等：清掉
        for other in (None, 5, "1.12.50", "1.12.50:D:/BOOK", "x:account_busy"):
            self.assertIsNone(rc.stored_hold(other), other)   # 旧版不报、认不出的：不动


class Yields(unittest.TestCase):
    def test_another_computer_waits_for_the_origin_up_to_fifteen_seconds(self):
        self.assertEqual(rc.yields(MINE, origin=HERE, better=[HERE], waited=0), rc.ORIGIN)
        self.assertEqual(rc.yields(MINE, origin=HERE, better=[HERE], waited=rc.PREFER_SECONDS - 0.1), rc.ORIGIN)
        self.assertEqual(rc.yields(MINE, origin=HERE, better=[HERE], waited=rc.PREFER_SECONDS), "")
        self.assertEqual(rc.yields(HERE, origin=HERE, better=[MINE], waited=0), "")     # 它自己就是发起的这台

    def test_no_waiting_for_an_origin_that_is_offline_or_cannot_do_it_or_failed_it(self):
        self.assertEqual(rc.yields(MINE, origin=HERE, better=[], waited=0), "")          # 离线 / 够不到：不在 better 里
        self.assertEqual(rc.yields(MINE, origin=HERE, tried=[HERE], better=[HERE], waited=0), "")  # 它刚失败过

    def test_a_computer_that_failed_it_gives_way_to_an_untried_one(self):
        self.assertEqual(rc.yields(HERE, tried=[HERE], better=[MINE], waited=0), rc.TRIED)
        self.assertEqual(rc.yields(HERE, tried=[HERE, MINE], better=[MINE], waited=0), "")  # 别的也试过：还是它
        self.assertEqual(rc.yields(HERE, tried=[HERE], better=[], waited=0), "")
        self.assertEqual(rc.yields(HERE, tried=[HERE], better=[MINE], waited=rc.PREFER_SECONDS), "")

    def test_the_order_is_origin_then_own_then_everyone_else(self):
        self.assertEqual(rc.order([COLLEAGUE, MINE, HERE], origin=HERE, own=[HERE, MINE]), [HERE, MINE, COLLEAGUE])
        self.assertEqual(rc.order([COLLEAGUE, MINE], origin="", own=[MINE]), [MINE, COLLEAGUE])

    def test_tried_computers_are_kept_as_a_sorted_list(self):
        stored = rc.with_tried("", HERE)
        self.assertEqual(rc.tried_of(stored), {HERE})
        self.assertEqual(rc.tried_of(rc.with_tried(stored, MINE)), {HERE, MINE})
        self.assertEqual(rc.tried_of("not json"), frozenset())
        self.assertEqual(rc.tried_of('{"a": 1}'), frozenset())

    def test_a_next_try_needs_an_untried_online_candidate(self):
        self.assertTrue(rc.next_try([HERE, MINE], [HERE], peers()))
        self.assertFalse(rc.next_try([HERE, MINE], [HERE], peers(**{MINE: False})))
        self.assertFalse(rc.next_try([HERE, MINE], [HERE, MINE], peers()))
        self.assertFalse(rc.next_try([], [], peers()))


class Decide(unittest.TestCase):
    def job(self, **kw):
        return rc.Job("J1", "book", kw.pop("actor", ME), kw.pop("payload_version", 1), kw.pop("route_device", ""), **kw)

    def decide(self, device, job=None, *, reachers=(HERE, MINE, COLLEAGUE), table=None, account=rc.Account(), **kw):
        return rc.decide(device, job or self.job(), list(reachers), table or peers(), account, NOW, **kw)

    def test_without_the_new_arguments_nothing_changes(self):
        # 旧调用（不给 waited）：名下的电脑谁先来谁写，同以前
        self.assertTrue(self.decide(MINE).take)
        self.assertTrue(self.decide(HERE).take)

    def test_the_users_other_computer_waits_while_the_one_he_is_at_can_write(self):
        self.assertEqual(self.decide(MINE, origin=HERE, waited=0), rc.Decision(False, reason=rc.ORIGIN))
        self.assertEqual(self.decide(HERE, origin=HERE, waited=0), rc.Decision(True, rc.OWN))
        self.assertTrue(self.decide(MINE, origin=HERE, waited=rc.PREFER_SECONDS).take)   # 15 秒没来：别的接

    def test_the_origin_offline_or_unable_does_not_hold_anything_up(self):
        self.assertTrue(self.decide(MINE, origin=HERE, waited=0, table=peers(**{HERE: False})).take)
        self.assertTrue(self.decide(MINE, origin=HERE, waited=0, reachers=(MINE, COLLEAGUE)).take)  # 够不到这本
        old = peers()
        old[HERE] = old[HERE]._replace(payload_version=1)
        self.assertTrue(self.decide(MINE, self.job(payload_version=3), origin=HERE, waited=0, table=old).take)

    def test_a_colleague_still_stands_in_only_when_none_of_the_users_computers_is_online(self):
        # 11-17 口径不变：提交人名下有在线、够得到的电脑就不替
        self.assertEqual(self.decide(COLLEAGUE, stand_in=OTHER, origin=HERE, waited=0).reason, rc.NOT_MINE)
        table = peers(**{HERE: False, MINE: False})
        self.assertEqual(self.decide(COLLEAGUE, stand_in=OTHER, origin=HERE, waited=0, table=table),
                         rc.Decision(True, rc.STAND_IN))

    def test_a_computer_that_just_failed_the_job_lets_the_users_other_computer_take_it(self):
        self.assertEqual(self.decide(HERE, tried=[HERE], waited=0), rc.Decision(False, reason=rc.TRIED))
        self.assertTrue(self.decide(MINE, tried=[HERE], waited=0).take)
        self.assertTrue(self.decide(HERE, tried=[HERE], waited=0, table=peers(**{MINE: False})).take)  # 没别的：它再来

    def test_a_folder_task_and_a_sticky_computer_never_give_way(self):
        folder = self.job(route_device=MINE)
        self.assertEqual(self.decide(MINE, folder, origin=HERE, waited=0), rc.Decision(True, rc.READER))
        sticky = rc.Account(uid="", last_writer=MINE, last_written_at=NOW - timedelta(seconds=5))
        self.assertEqual(self.decide(MINE, origin=HERE, waited=0, account=sticky), rc.Decision(True, rc.STICKY))
        self.assertEqual(self.decide(HERE, origin=HERE, waited=0, account=sticky).reason, rc.STUCK)


if __name__ == "__main__":
    unittest.main()
