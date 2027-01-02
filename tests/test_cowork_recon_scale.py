"""银行对账量大时的三处改法与改前逐项相同：刷卡净额、合计匹配按天找（对照这里留的直写版），结果页直接照工作簿画（对照存成文件再读回来）。"""
import io
import random
import sys
import time
import unittest
from datetime import date, timedelta
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "pearnly_cowork"))

from pearnly_cowork.reconciliation import bank_card_fee as fees  # noqa: E402
from pearnly_cowork.reconciliation import bank_groups as groups  # noqa: E402
from pearnly_cowork.reconciliation.bank_matching import BankReconRow  # noqa: E402

START = date(2026, 6, 1)


def rows(seed, count, days=30):
    """单边的行：三成对账单、三成总账、一成刷卡净额与毛额成对、一成一笔对几笔。"""
    rnd, out = random.Random(seed), []

    def stmt(day, amount):
        out.append(BankReconRow(match_status="stmt_deposit_only" if amount > 0 else "stmt_withdrawal_only", match_layer=None, stmt_date=day,
                                stmt_deposit=max(amount, 0.0), stmt_withdrawal=max(-amount, 0.0)))

    def gl(day, amount):
        out.append(BankReconRow(match_status="gl_debit_only" if amount > 0 else "gl_credit_only", match_layer=None, gl_date=day,
                                gl_debit=max(amount, 0.0), gl_credit=max(-amount, 0.0)))

    while len(out) < count:
        day, amount, kind = START + timedelta(days=rnd.randrange(days)), round(rnd.uniform(50, 9000), 2), rnd.random()
        if kind < 0.35:
            stmt(day, amount * rnd.choice((1, -1)))
        elif kind < 0.7:
            gl(day, amount * rnd.choice((1, -1)))
        elif kind < 0.85:
            slips = [round(rnd.uniform(50, 9000), 2) for _ in range(rnd.randint(1, 3))]
            for slip in slips:
                gl(day, slip)
            stmt(day + timedelta(days=rnd.randint(0, 3)), round(sum(slip - fees.fee(slip, 1.95, True) for slip in slips), 2))
        else:
            parts = [round(rnd.uniform(50, 900), 2) for _ in range(rnd.randint(2, 4))]
            one, many = (stmt, gl) if rnd.random() < 0.5 else (gl, stmt)
            lonely = START + timedelta(days=days + 10 + 9 * len(out))
            for part in parts:
                many(lonely, part)
            one(lonely + timedelta(days=rnd.randint(0, 2)), round(sum(parts), 2))
    rnd.shuffle(out)
    return out


def plain_pairings(results, rate):
    """直写版：每笔到账把全部刷卡行翻一遍（改前的写法）。"""
    used, out = set(), []
    for stmt in sorted(fees._stmt_only(results), key=lambda row: row.stmt_date):
        by_day = {}
        for slip in fees._gl_only(results):
            if id(slip) not in used and 0 <= (stmt.stmt_date - slip.gl_date).days <= fees.WINDOW_DAYS:
                by_day.setdefault(slip.gl_date, []).append(slip)
        found = []
        for slips in by_day.values():
            for count in range(1, min(fees.MAX_SLIPS, len(slips)) + 1):
                if count > 1 and len(slips) > fees.BUSY_DAY:
                    break
                for combo in combinations(slips, count):
                    gross = round(sum(slip.gl_debit for slip in combo), 2)
                    for vat in (True, False):
                        charged = round(sum(fees.fee(slip.gl_debit, rate, vat) for slip in combo), 2)
                        if abs(round(gross - charged, 2) - stmt.stmt_deposit) <= fees.SLIP_TOLERANCE * count:
                            found.append((combo, vat))
                            break
        if len(found) == 1:
            used.update(id(slip) for slip in found[0][0])
            out.append((stmt, *found[0]))
    return out


def plain_side(anchors, others, anchor_net, anchor_day, other_net, other_day, used):
    """直写版：每一笔、每个窗口把另一边翻一遍（改前的写法）。"""
    out = []
    for anchor in sorted(anchors, key=anchor_day):
        target = anchor_net(anchor)
        if id(anchor) in used or not target:
            continue
        hits = []
        for start, end in groups._windows(anchor_day(anchor)):
            inside = [row for row in others if id(row) not in used and start <= other_day(row) <= end]
            same = [row for row in inside if (other_net(row) > 0) == (target > 0)]
            for members in (same, inside):
                if 2 <= len(members) <= groups.MAX_ROWS and abs(round(sum(other_net(row) for row in members), 2) - target) <= groups.TOLERANCE:
                    key = frozenset(id(row) for row in members)
                    if all(key != found[0] for found in hits):
                        hits.append((key, members, start, end))
        if len(hits) == 1:
            _key, members, start, end = hits[0]
            used |= {id(anchor), *(id(row) for row in members)}
            out.append({"anchor": anchor, "members": members, "start": start, "end": end})
    return out


def plain_groups(results):
    stmt = [row for row in results if row.match_status in groups.STMT_ONLY]
    gl = [row for row in results if row.match_status in groups.GL_ONLY]
    used, mine, theirs = set(), (groups._stmt_net, lambda row: row.stmt_date), (groups._gl_net, lambda row: row.gl_date)
    first = plain_side(stmt, gl, *mine, *theirs, used)
    return [{"side": "stmt", **one} for one in first] + [{"side": "gl", **one} for one in plain_side(gl, stmt, *theirs, *mine, used)]


def ids(found):
    return [(id(stmt), [id(slip) for slip in combo], vat) for stmt, combo, vat in found]


class SameAsBefore(unittest.TestCase):
    def test_card_fee_pairs_are_the_same_rows_in_the_same_order(self):
        paired = 0
        for seed in range(40):
            data = rows(seed, 120 if seed % 2 else 40, days=30 if seed % 4 else 3)
            for rate in (0.5, 1.95, 3.5, 10.0):
                want = plain_pairings(data, rate)
                self.assertEqual(ids(fees.pairings(data, rate)), ids(want), (seed, rate))
                paired += len(want)
        self.assertGreater(paired, 50)

    def test_group_totals_are_the_same_groups(self):
        seen = 0
        for seed in range(60):
            data = rows(seed, 90, days=30 if seed % 3 else 4)
            want = plain_groups(data)
            as_ids = lambda found: [(g["side"], id(g["anchor"]), [id(row) for row in g["members"]], g["start"], g["end"]) for g in found]  # noqa: E731
            self.assertEqual(as_ids(groups.suspected_groups(data)), as_ids(want), seed)
            seen += len(want)
        self.assertGreater(seen, 50)

    def test_four_thousand_unmatched_rows_are_judged_within_seconds(self):
        data = rows(7, 4000)
        started = time.perf_counter()
        fees.suggest(data)
        groups.suspected_groups(data)
        self.assertLess(time.perf_counter() - started, 15)


class SamePage(unittest.TestCase):
    """结果页照工作簿画 = 存成 xlsx 再读回来画。"""

    def both(self, kind, make, inputs):
        from openpyxl import load_workbook
        from pearnly_cowork.recon_center import sheets

        direct = sheets._render(kind, make(False), inputs)
        stored = sheets._render(kind, load_workbook(io.BytesIO(make(True))), inputs)
        self.assertEqual(direct, stored)
        self.assertTrue(any(row["c"] for sheet in direct["sheets"] for row in sheet["rows"]))

    def test_bank(self):
        from pearnly_cowork.reconciliation.bank_matching import BankReconSummary
        from pearnly_cowork.reconciliation.export.workbook import workbook

        data = rows(3, 80)
        for index, row in enumerate(data):
            row.stmt_desc, row.gl_desc, row.stmt_balance, row.gl_balance = f"แถว {index}", f"บัญชี {index}", 1000.0 + index, 0.5 * index
            row.stmt_balance_ok, row.stmt_confidence = (True, False, None)[index % 3], ("high", "medium", "low")[index % 3]
            if index % 4 == 0:
                row.match_status, row.match_layer, row.date_diff_days = "matched", 1 + index % 3, 0
        for lang in ("zh", "th"):
            self.both("bank", lambda save: workbook(data, BankReconSummary(), lang=lang, save=save), {"statement": [], "gl": []})  # noqa: B023

    def test_vat(self):
        from pearnly_cowork.reconciliation.export.vat_check_workbook import build_excel

        invoices = [{"invoice_no": f"INV-{i}", "buyer_name": f"ผู้ซื้อ {i}", "buyer_tax_id": "0105561000013", "invoice_date": "2026-06-01",
                     "amount_pre_vat": 100.0 * i, "vat_amount": 7.0 * i, "total_amount": 107.0 * i, "filename": "a.pdf"} for i in range(1, 30)]
        report = [{"report_invoice_no": f"INV-{i}", "report_buyer_name": f"ผู้ซื้อ {i}", "report_buyer_tax_id": "0105561000013",
                   "report_date": "2026-06-01", "report_amount_pre_vat": 100.0 * i + (i % 5 == 0), "report_vat_amount": 7.0 * i,
                   "report_amount": 107.0 * i} for i in range(3, 33)]
        self.both("vat", lambda save: build_excel(invoices, report, "บริษัท", "0105561000021", 2026, 6, "zh", save=save)[0],
                  {"invoices": invoices, "report_rows": report})


    def test_income(self):
        from pearnly_cowork.reconciliation.export.income_workbook import export_gl_vat_excel
        from pearnly_cowork.reconciliation.income_vat import GlVatSummary, ReconRow

        data = [ReconRow(f"INV-{i}", "2026-06-01", f"ลูกค้า {i}", 100.0 * i, None if i % 7 == 0 else 100.0 * i + (i % 5 == 0),
                         None if i % 7 == 0 else float(i % 5 == 0), "4110-01") for i in range(1, 40)]
        summary = GlVatSummary(1000.0, 10.0, -5.0, 3.0, -2.0, 1006.0, vat_only_positive_items=[
            {"doc_no": "INV-7", "date": "2026-06-01", "name": "ลูกค้า 7", "amount": 3.0}])
        vat = [{"doc_no": row.doc_no, "date": row.date, "customer_name": row.customer_name, "vat_amount": row.vat_amount} for row in data]
        self.both("income", lambda save: export_gl_vat_excel(data, summary, lang="zh", save=save), {"vat": vat})


if __name__ == "__main__":
    unittest.main()
