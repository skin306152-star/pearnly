"""曼谷 00:30（容器 UTC 还在前一天 17:30）时，产品取到的「今天」是站点的今天（12-24）。

时钟在载入任何模块之前排死：``datetime`` 模块里的 ``date`` / ``datetime`` 换成固定时刻、本地时区为 UTC 的子类，所以同一份用例对着
直接取容器时钟的旧代码会不过。要真的 Frappe 与 openpyxl / requests，在运行镜像里跑（`scripts/ci-candidate-checks.sh offline`）；
不连站点、数据库与外网。
"""
import datetime as _dt
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_erp_portal", "pearnly_cowork", "pearnly_dms"):
    sys.path.insert(0, str(ROOT / "apps" / app))

_real, UTC = _dt.datetime, _dt.timezone.utc
CLOCK = {"at": _real(2026, 12, 23, 17, 30, tzinfo=UTC)}


class _Any(type):
    """真的 date / datetime 也算它的实例（C 层造出来的还是原来的类）。"""

    def __instancecheck__(cls, value):
        return isinstance(value, cls.__mro__[1])


class _Date(_dt.date, metaclass=_Any):
    @classmethod
    def today(cls):
        return CLOCK["at"].date()


class _DateTime(_dt.datetime, metaclass=_Any):
    @classmethod
    def now(cls, tz=None):
        return CLOCK["at"].astimezone(tz) if tz else CLOCK["at"].replace(tzinfo=None)

    @classmethod
    def utcnow(cls):
        return CLOCK["at"].replace(tzinfo=None)

    @classmethod
    def today(cls):
        return cls.now()

    @classmethod
    def fromtimestamp(cls, value, tz=None):
        moment = _real.fromtimestamp(value, UTC)
        return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)


import frappe  # noqa: E402  真的 Frappe 先载入，它自己不受影响

_dt.date, _dt.datetime = _Date, _DateTime

from pearnly_core.express_operator import api as operator_api  # noqa: E402
from pearnly_core.mrerp import master_export  # noqa: E402
from pearnly_core.mrerp.push import stock_form  # noqa: E402
from pearnly_core.mrerp.push.xlsx import generator  # noqa: E402
from pearnly_cowork.recon_center import progress  # noqa: E402
from pearnly_dms.booking import booking_payload  # noqa: E402
from pearnly_dms.booking.conversation import booking_qa_pages  # noqa: E402
from pearnly_dms.editor import booking_edit  # noqa: E402
from pearnly_dms.intake import birthday_text  # noqa: E402
from pearnly_dms.masters import master_rows  # noqa: E402
from pearnly_dms.query import query_flow, sales_readback  # noqa: E402
from pearnly_erp_portal.express import masters as ledger_masters  # noqa: E402
from pearnly_erp_portal.recognition import checks, dates  # noqa: E402

TODAY = "2026-12-24"


class SiteToday(unittest.TestCase):
    def setUp(self):
        self.at(2026, 12, 24, 0, 30)
        seam = mock.patch.object(frappe, "get_system_settings", lambda key: {"time_zone": "Asia/Bangkok"}[key])
        seam.start()
        self.addCleanup(seam.stop)

    def at(self, *bangkok):
        CLOCK["at"] = _real(*bangkok, tzinfo=UTC) - _dt.timedelta(hours=7)

    def test_the_mrerp_stock_report_runs_up_to_today(self):
        """结存报表截止日：取成昨天，凌晨同步会漏掉当天的单。"""
        seen = []
        reader = mock.Mock()
        reader.export.return_value = ([], 0)
        reader.listbox.return_value = {}
        reader.stock.side_effect = lambda day: seen.append(str(day)) or ([], [])
        with mock.patch.object(master_export, "_Reader", return_value=reader):
            try:
                master_export.read_session(mock.Mock())
            except Exception:  # noqa: BLE001 — 只看交给结存报表的日子
                if not seen:
                    raise
        self.assertEqual(seen, [TODAY])

    def test_a_sale_just_written_to_mrerp_is_not_put_back_into_the_erp_stock(self):
        self.assertEqual(self.aligned(7), [])

    def test_a_purchase_just_written_to_mrerp_is_not_taken_out_of_the_erp_stock(self):
        self.assertEqual(self.aligned(13), [])

    def aligned(self, left):
        """原来 10 件，00:30 卖掉 / 买进 3 件（剩 ``left``）、已写进 MR.ERP（不再算「还没写进去的」），写成后顺带整读对齐结存。报表按截止日出数：截到昨天还是 10 件，
        ERP 就被拉回 10 件；截到今天是 ``left`` 件，不动。回对齐时做的调整数。"""
        posted = []

        def call(reader, method, path, data=None, **kwargs):
            if data:
                posted.append(data["txtstkmasdate"])
            return mock.Mock(text='<select name="selstktypebegin"><option value="1"></select>', content=b"")

        def report(content):
            return [["P1", "สินค้า", "ชิ้น"], ["     คลัง W1 หลัก", "", "", str(left) if posted[-1] == "24/12/2569" else "10"]]

        lists = {"txtstorebegin": [["1", "W1", "หลัก"]], "txtstkmasbegin": [["9", "P1", "สินค้า"]]}
        with mock.patch.multiple(master_export._Reader, _call=call, listbox=lambda reader, path: lists,
                                 departments=lambda reader: None, stock_negative=lambda reader: ""), \
                mock.patch.multiple(master_export, EXPORTS={}, xlsx_rows=report, units=lambda rows: []), \
                mock.patch.object(master_export.new_units, "item_marks", return_value={}):
            facts, _stats = master_export.read_session(mock.Mock())
        moved = []
        rows = {ledger_masters.PRODUCT: [frappe._dict(name="ITEM", express_code="P1")],
                ledger_masters.stock.BALANCE: [frappe._dict(product="ITEM", warehouse="WH", qty_on_hand=left)]}
        with mock.patch.object(ledger_masters.frappe, "get_all", side_effect=lambda doctype, **kw: rows[doctype]), \
                mock.patch.object(ledger_masters, "_pending", return_value={}), \
                mock.patch.object(ledger_masters, "nowdate", return_value=TODAY), \
                mock.patch.object(ledger_masters, "now_datetime", return_value=_real(2026, 12, 24, 0, 30)), \
                mock.patch.object(ledger_masters.stock, "apply_movement", side_effect=lambda **kw: moved.append(kw["qty"])), \
                mock.patch("pearnly_core.transaction.segments.Segments"):
            ledger_masters._stock("C", {"W1": "WH"}, facts["stock"])
        return moved

    def test_the_mrerp_stock_form_judges_the_period_by_today(self):
        """单据最早能录几天前的：取成昨天，比 MR.ERP 自己多放一天。"""
        given = []
        with mock.patch.object(stock_form, "_run", lambda *args: given.append(str(args[-1])) or {}), \
                mock.patch.object(stock_form, "check", return_value=""), \
                mock.patch("pearnly_core.mrerp.account.use"):
            stock_form.execute({"kind": next(iter(stock_form.MODULES))}, {"account_set": "1:1"}, {}, "https://example.invalid")
        self.assertEqual(given, [TODAY])

    def test_a_number_made_for_a_ticket_without_a_date_carries_today(self):
        number = generator.derive_mrerp_invoice_no({"id": "a1b2c3d4"})
        self.assertIn("691224", number)
        self.assertIn("_20261224_", generator.make_filename("sales_credit", "a1b2c3d4"))

    def test_the_dms_ranking_covers_the_site_month_and_year(self):
        self.assertEqual(sales_readback._period_default(), ("01/12/2569", "24/12/2569"))
        self.assertEqual(self.ranking("month"), ("01/12/2569", "24/12/2569"))
        self.at(2027, 1, 1, 0, 30)  # 元旦凌晨：容器还在去年 12 月
        self.assertEqual(sales_readback._period_default(), ("01/01/2570", "01/01/2570"))
        self.assertEqual(self.ranking("month"), ("01/01/2570", "01/01/2570"))
        self.assertEqual(self.ranking("year"), ("01/01/2570", "01/01/2570"))

    def ranking(self, period):
        with mock.patch.object(query_flow, "_begin_top") as begin:
            query_flow._pick_top_period({}, "U1", "R1", {"payload": {}}, {"period": period})
        return begin.call_args.kwargs["date_from"], begin.call_args.kwargs["date_to"]

    def test_the_dms_delivery_date_starts_today(self):
        """LINE 日期选择器最早今天；网页改单不收昨天；没逐问时的默认交车日从今天起算。"""
        asked = []
        with mock.patch.object(booking_qa_pages.qa_cards, "ask_date", side_effect=lambda day: asked.append(str(day))):
            booking_qa_pages.static_question("date", {})
        self.assertEqual(asked, [TODAY])
        self.assertEqual(self.edited("23/12/2569"), "dms_booking.invalid_delivery")
        self.assertNotEqual(self.edited("24/12/2569"), "dms_booking.invalid_delivery")
        ref = mock.Mock()
        payload = booking_payload.payload_from_refs(mock.Mock(delivery_days=7), advisor=ref, car=ref, paint=ref, place=ref,
                                                    term=ref, org=mock.Mock(), regis=ref)
        self.assertEqual((payload.doc_date_be, payload.delivery_date_be), ("24/12/2569", "31/12/2569"))

    def edited(self, delivery):
        """网页改单保存：交车日期那一关之前的主档都给上，回原因码；过了那一关（后面不跑）回空串。"""
        car = {"id": "C1"}
        fakes = dict(_review=lambda *a: ({}, {"qa": {"customer_edit_form": {}}}, {}), _customer=dict, _snapshot=lambda *a, **k: {},
                     _masters=lambda snapshot: {}, edited=lambda *a: {}, _customer_master_labels=lambda *a: {},
                     _pick=lambda *a: dict(car), find_row=lambda *a: ["P1"], car_display=lambda *a: "", car_manuyear=lambda row: "",
                     _snapshot_paints=lambda *a: [])
        with mock.patch.multiple(booking_edit, **fakes), \
                mock.patch.object(booking_edit.qa_cards, "_fallback_summary", side_effect=KeyboardInterrupt), \
                self.assertRaises((booking_edit.DmsBookingEditError, KeyboardInterrupt)) as stopped:
            booking_edit.save("U1", "N1", {"customer": {"name": "X"}, "answers": {"car_id": "C1", "paint_id": "P1",
                                                                              "delivery_date_be": delivery}})
        return "" if isinstance(stopped.exception, KeyboardInterrupt) else str(stopped.exception)

    def test_years_turn_with_the_site(self):
        self.at(2027, 1, 1, 0, 30)
        self.assertEqual(master_rows.valid_manuyear("2028"), "2028")  # 当年 + 1
        self.assertEqual(birthday_text.parse_birthday("01/01/2570"), "01/01/2570")  # 今天出生
        self.assertEqual(progress._plain_date("2028-01-01"), "2028-01-01")

    def test_the_erp_recognition_window_moves_with_the_site_day(self):
        self.assertEqual(checks.date_issues("2026-12-25"), [])
        self.assertEqual(checks.date_issues("2026-12-26"), ["date_future"])
        self.assertEqual(dates.printed("25/12/26"), "2026-12-25")

    def test_a_scheduled_operator_start_is_stored_in_site_time(self):
        epoch = _real(2026, 12, 24, 13, 0, tzinfo=UTC).timestamp()  # 曼谷 20:00
        tasks = mock.Mock(ALREADY=(), view=lambda doc: {"period": "2026-12"}, expired=lambda doc: False)
        tasks.computer_of.return_value = ""
        tasks.stopped_after.return_value = False
        tasks.first_batch.side_effect = lambda doc_ids: (doc_ids, [])
        locked = mock.Mock(company="C", status="preparing")
        with mock.patch.object(operator_api, "tasks", tasks), mock.patch.object(operator_api, "_require"), \
                mock.patch.object(operator_api.frappe, "get_doc", return_value=locked):
            operator_api.start("C", ["D1"], start_at=epoch, task="T1",
                               admitted={"first": (["D1"], {}, []), "results": [{"doc_id": "D1", "status": "queued"}]})
        self.assertEqual(str(tasks.attach.call_args.args[-1]), "2026-12-24 20:00:00")


if __name__ == "__main__":
    unittest.main(verbosity=2)
