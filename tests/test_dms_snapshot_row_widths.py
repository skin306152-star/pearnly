"""Zero-I/O guard: every reader of the DMS session snapshot sees the columns it reads.

LINE booking steps read master rows from the session snapshot (`build_snapshot` /
`snapshot_rows`), which keeps only the first N columns of each master. When N is
smaller than a column a reader uses, the reader silently gets "" forever: on
2026-12-11 ris, car rows kept 3 columns, `car_manuyear` (column 13) always read
empty and every car asked for a model year, even when the car master had one.

Three checks:
1. probe: each registered reader is run on a recording row; the highest column it
   touches must be below the snapshot width of the master it is fed.
2. same answer: each reader gives the same result on the snapshot row as on the
   full DMS row.
3. pinned consumers: the files that read the session snapshot are listed here, so a
   new reader has to be registered below before this test passes.
"""
from __future__ import annotations

import importlib
from pathlib import Path
import re
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps/pearnly_dms/pearnly_dms"
sys.path.insert(0, str(ROOT / "apps/pearnly_dms"))

FULL_WIDTH = 40

# Files that read master rows out of the LINE booking session snapshot. Adding a file
# here means its row readers are registered in `readers()` below.
SNAPSHOT_CONSUMERS = {
    "booking/booking_car_details.py",
    "booking/booking_ledger.py",  # version / captured_at only, no row columns
    "booking/conversation/booking_qa.py",
    "booking/conversation/booking_qa_pages.py",
    "booking/conversation/booking_qa_start.py",
    "booking/conversation/booking_qa_sync.py",
    "booking/conversation/booking_qa_transfer.py",
    "editor/booking_edit.py",  # stores a fresh snapshot; its pickers read live rows
    "masters/master_contract.py",
}
_CONSUMER_PATTERN = re.compile(
    r"master_snapshot\"|snapshot_rows\(|paint_snapshots|booking_qa_sync\.masters\(|booking_qa_sync\.paints\("
    r"|\bmasters\((?:tenant_id, )?line_user_id"
)


class ProbeRow(list):
    """A master row that remembers the highest column read from it."""

    def __init__(self, values):
        super().__init__(values)
        self.highest = -1

    def __getitem__(self, index):
        if isinstance(index, slice):
            stop = len(self) if index.stop is None else index.stop
            self.highest = max(self.highest, stop - 1)
        elif isinstance(index, int):
            self.highest = max(self.highest, index if index >= 0 else len(self) + index)
        return super().__getitem__(index)

    def __iter__(self):
        self.highest = len(self) - 1
        return super().__iter__()


def full_row(row_id="1"):
    """A DMS row with a distinct, non-empty value in every column."""
    return [row_id] + [f"v{index}" for index in range(1, FULL_WIDTH)]


class SnapshotRowWidthTests(unittest.TestCase):
    def setUp(self):
        guard = patch.dict(sys.modules)
        guard.start()
        self.addCleanup(guard.stop)
        for name in list(sys.modules):
            if name == "frappe" or name.startswith(("frappe.", "pearnly_core", "pearnly_dms")):
                del sys.modules[name]
        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text
        sys.modules["frappe"] = frappe
        cards = types.ModuleType("pearnly_dms.line.cards")
        cards._kv_row = lambda label, value: (label, value)
        cards._t = lambda key: key
        sys.modules["pearnly_dms.line.cards"] = cards
        self.contract = importlib.import_module("pearnly_dms.masters.master_contract")

    def readers(self):
        """Master key → the functions that read its rows from the session snapshot."""
        rows = importlib.import_module("pearnly_dms.masters.master_rows")
        util = importlib.import_module("pearnly_dms.booking.conversation.qa_util")
        banks = importlib.import_module("pearnly_dms.masters.company_banks")
        details = importlib.import_module("pearnly_dms.booking.booking_car_details")

        def spec_card(row):
            # The review card finds the chosen car in the snapshot and reads its spec columns.
            return details.rows({"answers": {"car": {"id": row[0]}},
                                 "master_snapshot": {"rows": {"cars": [row]}}})

        names = (util.row_name, util.norm_row)
        bank_readers = (
            banks.company_bank_label,
            banks.bank_row_name,
            lambda row: banks.company_bank_payment_extra(row, {}),
            lambda row: str(row[2] or row[1]),  # booking_qa_transfer: channel bank name
        )
        out = {
            "cars": (rows.car_manuyear, util.car_label, util.car_display,
                     lambda row: util.car_matches(row, "v2"), *names, spec_card),
            "place_books": names,
            "term_sales": names,
            "regis_behalfs": names,
            "company_banks": bank_readers,
            "paints": names,
        }
        for key in self.contract.CHANNEL_BANK_KEYS:
            out[key] = bank_readers
        return out

    def snapshot_row(self, key, row):
        """The row as a LINE step sees it: through `build_snapshot` / `snapshot_rows`."""
        if key == "paints":
            return self.contract.build_paint_snapshot("1", [row])["rows"][0]
        masters = {name: [full_row()] for name in self.contract.SNAPSHOT_KEYS}
        masters[key] = [row]
        snapshot = self.contract.build_snapshot(masters)
        return self.contract.snapshot_rows(snapshot, key)[0]

    def test_every_reader_column_is_kept_in_the_snapshot(self):
        for key, functions in self.readers().items():
            width = self.contract.snapshot_row_width(key)
            for function in functions:
                with self.subTest(key=key, reader=getattr(function, "__name__", repr(function))):
                    probe = ProbeRow(full_row())
                    function(probe)
                    self.assertLess(probe.highest, width,
                                    f"{key} rows keep {width} columns but a reader reads column {probe.highest}")

    def test_every_reader_answers_the_same_on_the_snapshot_row(self):
        for key, functions in self.readers().items():
            snapped = self.snapshot_row(key, full_row())
            for function in functions:
                with self.subTest(key=key, reader=getattr(function, "__name__", repr(function))):
                    self.assertEqual(function(snapped), function(full_row()))

    def test_the_car_year_survives_the_snapshot(self):
        rows = importlib.import_module("pearnly_dms.masters.master_rows")
        car = ["7", "VUF30", "Hilux"] + [""] * 14
        car[rows.CAR_MANUYEAR_COLUMN] = "2026"
        self.assertEqual(rows.car_manuyear(self.snapshot_row("cars", car)), "2026")
        self.assertGreater(rows.CAR_ROW_WIDTH, rows.CAR_MANUYEAR_COLUMN)
        self.assertTrue(all(index < rows.CAR_ROW_WIDTH for index, _ in rows.CAR_DETAIL_COLUMNS))

    def test_the_snapshot_readers_are_all_registered(self):
        found = {
            str(path.relative_to(APP))
            for path in APP.rglob("*.py")
            if _CONSUMER_PATTERN.search(path.read_text(encoding="utf-8"))
        }
        self.assertEqual(
            found, SNAPSHOT_CONSUMERS,
            "a file started (or stopped) reading the LINE booking session snapshot: register the columns "
            "its row readers use in tests/test_dms_snapshot_row_widths.py (readers + SNAPSHOT_CONSUMERS) "
            "and keep that many columns in master_contract._ROW_WIDTHS",
        )


if __name__ == "__main__":
    unittest.main()
