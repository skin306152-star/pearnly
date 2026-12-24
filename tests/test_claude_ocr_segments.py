"""Claude 识别长文件分段读（2026-11-03，``claude_ocr.segments``）：一份文件多少页就读多少页，不截前 8 页。
锁住三条：一定读完（每段至少往后推进一页，段数到上限把剩下的页标出、不静默丢页）；段界的单只留一份（以后一段完整的为准）；
不超过一段的文件与原来一次调用完全相同。纯计算，不调接口、不花钱。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/pearnly_core"))
from pearnly_core.claude_ocr import consensus, engine, segments  # noqa: E402


def doc(page, number, total="107.00", lines=("x",)):
    return {"page": page, "invoice_number": number, "total": total, "subtotal": "100.00" if total else None,
            "vat": "7.00" if total else None, "seller_tax": "0105546015062",
            "lines": [{"description": d, "amount": "1.00"} for d in lines]}


def outcome(*docs, entry="enter", why=(), uncertain=(), usd=0.01):
    return {"read": {"doc_kind": "tax_invoice", "entry": entry, "copy_marking": "none", "documents": list(docs),
                     "uncertain": list(uncertain)},
            "stages": [{"model": engine.HAIKU, "usd": usd, "seconds": 1.0}], "escalated": False, "why": list(why),
            "usd": usd, "seconds": 1.0, "where": "oracle", "settled": [], "why_after": []}


class Reader:
    """按原文件的「单据起始页 → 单号 / 跨几页」模拟模型：每段只报起始页在本段内的单，页号按本段从 1 数。"""

    def __init__(self, starts, long=None):
        self.starts, self.long, self.calls = starts, long or {}, []

    def __call__(self, first, last):
        self.calls.append((first, last))
        docs = [doc(page - first + 1, number) for page, number in sorted(self.starts.items()) if first <= page <= last]
        # 一张单本身超过一段：后面的段第一页上读出同单号的续页（合计印在最后一页）
        for number, (start, end) in self.long.items():
            if start < first <= end:
                docs.insert(0, doc(1, number, total="999.00" if end <= last else None, lines=(f"p{first}",)))
            elif first <= start <= last:
                docs.insert(0, doc(start - first + 1, number, total=None, lines=(f"p{start}",)))
        return outcome(*docs)


class Plan(unittest.TestCase):
    def test_short_files_are_one_call_exactly_as_before(self):
        for total in (1, 5, engine.PAGES_PER_CALL):
            reader = Reader({1: "A"})
            got = segments.read_all(total, reader)
            self.assertEqual(reader.calls, [(1, total)])
            self.assertNotIn("page_total", got)  # 原样返回这一次调用的结果，不加不改

    def test_short_file_result_is_the_same_object(self):
        one = outcome(doc(1, "A"))
        self.assertIs(segments.read_all(3, lambda first, last: one), one)

    def test_twelve_pages_one_invoice_a_page(self):
        reader = Reader({page: f"N{page}" for page in range(1, 13)})
        got = segments.read_all(12, reader)
        self.assertEqual(reader.calls, [(1, 8), (8, 12)])  # 第 8 页那张在第二段重读，只留第二段的
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]], [f"N{p}" for p in range(1, 13)])
        self.assertEqual([d["page"] for d in got["read"]["documents"]], list(range(1, 13)))
        self.assertEqual(got["page_total"], 12)
        self.assertEqual(got["pages_unread"], [])

    def test_each_segment_reports_the_pages_really_read(self):
        """代录卡片识别期间一直「0 / 12 页」（2026-11-06）：每段读完报一次真实已读页数（下一段从第 8 页重读 → 前 7 页读完）；
        只有一段的文件读完才报；报进度出错不影响读。"""
        reports = []
        reader = Reader({page: f"N{page}" for page in range(1, 25)})
        segments.read_all(24, reader, lambda done, total: reports.append((done, total)))
        self.assertEqual(reader.calls, [(1, 8), (8, 15), (15, 22), (22, 24)])
        self.assertEqual(reports, [(7, 24), (14, 24), (21, 24), (24, 24)])  # 最后一段读完也报（12-20 线上停在 63/70）
        reports.clear()
        segments.read_all(None, lambda first, last: {**outcome(doc(1, "N1")), "page_total": 3}, lambda done, total: reports.append((done, total)))
        self.assertEqual(reports, [(3, 3)])

        def broken(done, total):
            raise RuntimeError("socket down")

        got = segments.read_all(12, Reader({page: f"N{page}" for page in range(1, 13)}), broken)
        self.assertEqual(len(got["read"]["documents"]), 12)

    def test_the_page_by_page_rereading_reports_how_many_pages_it_went_through(self):
        """12-20 线上：70 页读完后逐页重读约 9 分钟没有任何进度。开始重读报 0 / n，每重读完一页报一次，直到 n / n。"""
        reports = []
        read = outcome(*(doc(page, f"N{page}") for page in range(1, 6)))
        with mock.patch.object(segments.consensus, "suspect_pages", lambda docs, rules: [2, 4]), \
                mock.patch.object(segments.consensus, "norms", lambda docs: {}), \
                mock.patch.object(segments.consensus, "out_of_order", lambda docs: set()), \
                mock.patch.object(segments.consensus, "hint", lambda rules, old, page: "hint"), \
                mock.patch.object(segments.consensus, "deviations", lambda doc, rules: []), \
                mock.patch.object(segments.consensus, "accept", lambda old, new, rules: False):
            segments.read_all(5, lambda first, last, hint="", strong=False: read,
                              lambda done, total, checking=None: reports.append((done, total, checking)))
        self.assertEqual(reports, [(5, 5, None), (5, 5, (0, 2)), (5, 5, (1, 2)), (5, 5, (2, 2))])

    def test_rereading_pages_that_came_up_short_keeps_the_progress_moving(self):
        """长文件重读时进度会动：张数少的页单独再读与定向重读连着数，只进不退，读完是 n / n。"""
        suspects = [6]  # 补漏以后定向重读的页可能变多（5、6）或一页都不剩
        for after in ([5, 6], [6], []):
            reports, asked = [], []
            counts = {page: 2 if page in (2, 4) else 3 for page in range(1, 8)}
            whole = outcome(*(doc(page, f"N{page}-{n}") for page, count in counts.items() for n in range(count)))
            first_pass = []

            def pages(docs, rules):
                first_pass.append(1)
                return suspects if len(first_pass) == 1 else after

            def read(first, last, hint="", strong=False):
                asked.append((first, last))
                return whole if len(asked) == 1 else outcome(doc(1, "X"))

            with mock.patch.object(segments.consensus, "suspect_pages", pages), \
                    mock.patch.object(segments.consensus, "norms", lambda docs: {}), \
                    mock.patch.object(segments.consensus, "out_of_order", lambda docs: set()), \
                    mock.patch.object(segments.consensus, "hint", lambda rules, old, page: "hint"), \
                    mock.patch.object(segments.consensus, "deviations", lambda doc, rules: []), \
                    mock.patch.object(segments.consensus, "accept", lambda old, new, rules: False):
                segments.read_all(7, read, lambda done, total, checking=None: reports.append((done, total, checking)))
            said = [checking for _done, _total, checking in reports if checking]
            with self.subTest(after=after):
                self.assertEqual(asked[1:3], [(2, 2), (4, 4)])
                self.assertEqual(said[:3], [(0, 3), (1, 3), (2, 3)])  # 每单独再读完一页就动一次
                self.assertEqual(said, sorted(said))
                self.assertEqual(len(said), len(set(said)))
                self.assertEqual(said[-1], (4, 4) if len(after) == 2 else (3, 3))

    def test_bjc_shape_eleven_invoices_one_spanning_pages_nine_and_ten(self):
        """BJC 税票 12 页 11 张：第 9、10 页是同一张单的 1/2、2/2，模型按规则只报一张、记在第 9 页。"""
        starts = {page: f"N{page}" for page in (1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12)}
        reader = Reader(starts)
        got = segments.read_all(12, reader)
        docs = got["read"]["documents"]
        self.assertEqual(len(docs), 11)
        self.assertEqual([d["page"] for d in docs], [1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12])
        self.assertEqual(len({d["invoice_number"] for d in docs}), 11)

    def test_invoice_crossing_the_boundary_is_read_whole_in_the_next_segment(self):
        """第 7–9 页一张单：第一段只看到 7、8 两页（不全），下一段从第 7 页起重读，只留下一段那份。"""
        calls = []

        def read(first, last):
            calls.append((first, last))
            if first == 1:
                return outcome(*[doc(p, f"N{p}") for p in range(1, 7)], doc(7, "N7", total=None, lines=("p7", "p8")))
            return outcome(doc(1, "N7", lines=("p7", "p8", "p9")), *[doc(p - first + 1, f"N{p}") for p in range(10, last + 1)])
        got = segments.read_all(14, read)
        self.assertEqual(calls, [(1, 8), (7, 14)])
        docs = got["read"]["documents"]
        self.assertEqual([d["invoice_number"] for d in docs].count("N7"), 1)
        whole = next(d for d in docs if d["invoice_number"] == "N7")
        self.assertEqual((whole["page"], whole["total"], len(whole["lines"])), (7, "107.00", 3))

    def test_one_invoice_longer_than_a_segment_still_moves_forward(self):
        """一张 20 页的单：每段只认出这一张、都从本段第一页开始 → 下一段从末页的下一页开始，续页按单号并入。"""
        reader = Reader({}, long={"BIG": (1, 20)})
        got = segments.read_all(20, reader)
        self.assertEqual(reader.calls, [(1, 8), (9, 16), (17, 20)])
        [big] = got["read"]["documents"]
        self.assertEqual((big["page"], big["invoice_number"], big["total"]), (1, "BIG", "999.00"))
        self.assertEqual([line["description"] for line in big["lines"]], ["p1", "p9", "p17"])

    def test_invoice_with_attachment_pages_then_new_invoices(self):
        reader = Reader({1: "A", 10: "B", 11: "C"})
        got = segments.read_all(11, reader)
        self.assertEqual(reader.calls, [(1, 8), (9, 11)])
        self.assertEqual([(d["page"], d["invoice_number"]) for d in got["read"]["documents"]], [(1, "A"), (10, "B"), (11, "C")])

    def test_pages_without_invoices(self):
        reader = Reader({})
        got = segments.read_all(17, reader)
        self.assertEqual(reader.calls, [(1, 8), (9, 16), (17, 17)])
        self.assertEqual(got["read"]["documents"], [])

    def test_every_segment_moves_forward_and_the_limit_flags_the_rest(self):
        """最坏情况：每段的最后一张单都从本段第 2 页开始（每段只推进一页）。到段数上限停下，最后一段读到的单留下，
        之后的页标出并报原因。"""
        calls = []

        def stubborn(first, last):
            calls.append((first, last))
            return outcome(doc(1, f"N{first}"), doc(2, f"N{first + 1}"))
        got = segments.read_all(50, stubborn)
        self.assertEqual(len(calls), segments.MAX_SEGMENTS)
        self.assertEqual([first for first, _last in calls], list(range(1, segments.MAX_SEGMENTS + 1)))
        last = calls[-1][1]
        self.assertEqual(got["pages_unread"], list(range(last + 1, 51)))
        self.assertTrue(any("not read" in reason for reason in got["why"]))
        self.assertEqual([d["page"] for d in got["read"]["documents"]], list(range(1, segments.MAX_SEGMENTS + 2)))

    def test_model_pages_out_of_range_count_as_the_first_page(self):
        reader_calls = []

        def read(first, last):
            reader_calls.append((first, last))
            return outcome(doc(99 if first == 1 else 1, f"N{first}"))
        got = segments.read_all(10, read)
        self.assertEqual(reader_calls, [(1, 8), (9, 10)])
        self.assertEqual([d["page"] for d in got["read"]["documents"]], [1, 9])

    def test_a_segment_that_reads_nothing_makes_the_whole_file_unread(self):
        def read(first, last):
            return outcome(doc(1, "A")) if first == 1 else {**outcome(), "read": None}
        got = segments.read_all(12, read)
        self.assertIsNone(got["read"])

    def test_total_learned_from_the_first_answer(self):
        """原件在甲骨文：事先不知道几页，第一段的回复带 ``page_total``。"""
        calls = []

        def read(first, last):
            calls.append((first, last))
            return {**outcome(doc(1, f"N{first}")), "page_total": 12, "page_range": [first, last]}
        got = segments.read_all(None, read)
        self.assertEqual(calls, [(1, 8), (9, 12)])
        self.assertEqual(got["page_total"], 12)
        short = segments.read_all(None, lambda first, last: {**outcome(doc(1, "A")), "page_total": 3})
        self.assertEqual(short["page_total"], 3)


class Merge(unittest.TestCase):
    def test_paths_renumbered_costs_summed_dropped_paths_removed(self):
        first = outcome(doc(1, "A"), doc(8, "B"), why=["documents[1].total missing", "documents[0].date missing"],
                        uncertain=["documents[0].seller_tax", "documents[1].vat"], usd=0.02)
        first["escalated"] = True
        second = outcome(doc(1, "B"), doc(3, "C"), uncertain=["documents[1].seller_tax"], usd=0.03)
        got = segments.merge([(1, 8, first), (8, 10, second)], 10)
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]], ["A", "B", "C"])
        self.assertEqual(got["read"]["uncertain"], ["documents[0].seller_tax", "documents[2].seller_tax"])
        self.assertEqual(got["why"], ["documents[0].date missing"])  # 指向第一段丢掉的 B 的那条去掉
        self.assertEqual((got["usd"], got["seconds"], got["escalated"]), (0.05, 2.0, True))
        self.assertEqual([stage["pages"] for stage in got["stages"]], [[1, 8], [8, 10]])

    def test_entry_and_kind_from_the_first_segment_that_records(self):
        first = outcome(entry="not_invoice")
        first["read"]["doc_kind"] = "statement"
        got = segments.merge([(1, 8, first), (9, 10, outcome(doc(1, "A")))], 10)
        self.assertEqual((got["read"]["entry"], got["read"]["doc_kind"]), ("enter", "tax_invoice"))
        self.assertEqual(got["read"]["documents"][0]["page"], 9)


class Slips:
    """每页几张小票的扫描件：``per_page[页] = 张数``，按 ``engine`` 的新做法模拟一次读法：一次最多写 ``capacity`` 张，写不完就截断——
    只交写完的、``pages_read`` = 被截断那张所在页之前的页数（``engine._trim``）。``lazy``：一次读法正常结束、却只回本段第一页的票
    （12-14 线上 Opus 的样子）；``old_oracle``：旧版甲骨文，截断后升级、只回第一页，不带 ``pages_read``。"""

    def __init__(self, per_page, capacity=1000, lazy=False, old_oracle=False):
        self.per_page, self.capacity, self.lazy, self.old, self.calls = per_page, capacity, lazy, old_oracle, []

    def __call__(self, first, last):
        self.calls.append((first, last))
        slips = [(page, n) for page in range(first, last + 1) for n in range(1, self.per_page.get(page, 0) + 1)]
        cut = len(slips) > self.capacity
        if self.lazy or (cut and self.old):
            slips = [(page, n) for page, n in slips if page == first]
            cut = False
        done = None
        if cut:
            stop = slips[self.capacity][0]
            slips, done = [(page, n) for page, n in slips[:self.capacity] if page < stop], stop - first
        got = outcome(*[doc(page - first + 1, f"S{page}-{n}") for page, n in slips])
        if done is not None:
            got["pages_read"] = done
        return got


def every_slip(per_page):
    return [f"S{page}-{n}" for page in sorted(per_page) for n in range(1, per_page[page] + 1)]


# 12-14 实测的形状：70 页、每页 1–3 张、共 176 张（张数分布，不含票面）
SEVENTY = dict(enumerate([3, 3, 3, 3, 2, 3, 3, 3, 3, 3, 1, 3, 3, 2, 1, 3, 3, 2, 3, 3, 1, 3, 3, 3, 3, 3, 3, 1, 3, 1, 3, 3, 1, 3, 3,
                          1, 3, 3, 1, 3, 3, 2, 3, 3, 1, 3, 3, 3, 3, 2, 3, 3, 1, 3, 1, 3, 1, 3, 3, 3, 3, 1, 3, 2, 3, 2, 3, 3, 3, 2], 1))


class Attribution(unittest.TestCase):
    """逐页着落（2026-12-14，70 页油票漏 109 张）：每一页要么读出了票、要么在看完了它的读法里是续页 / 空白，否则进 ``pages_unread``。"""

    def test_seventy_pages_read_on_after_each_cut(self):
        """一次写不完（每次最多 20 张，一段 8 页约 22 张）：截断处接着读，176 张一张不少、没有页落空、不作废任何一次调用。"""
        self.assertEqual((len(SEVENTY), sum(SEVENTY.values())), (70, 176))
        reader = Slips(SEVENTY, capacity=20)
        got = segments.read_all(70, reader)
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]], every_slip(SEVENTY))
        self.assertEqual(got["pages_unread"], [])
        self.assertLessEqual(sum(last - first + 1 for first, last in reader.calls), 120)

    def test_todays_final_reading_answering_only_page_one(self):
        """12-14 线上那次的真实形状：第 1–8 页这一次读法正常结束，只回第 1 页的 2 张（单号为占位值）。改动前下一段从第 9 页开始，
        第 2–8 页（共 21 张）静默丢掉；现在第 1 页是多票页、后面的页没有着落，从第 2 页接着读。"""
        per_page = {page: count for page, count in SEVENTY.items() if page <= 16}
        calls = []

        def read(first, last):
            calls.append((first, last))
            if first == 1:  # 线上原样：end_turn、2 张、页号都是 1
                return outcome(doc(1, "S1-1"), doc(1, "S1-2"))
            return Slips(per_page)(first, last)
        got = segments.read_all(16, read)
        self.assertEqual(calls[:2], [(1, 8), (2, 9)])
        numbers = [d["invoice_number"] for d in got["read"]["documents"]]
        self.assertEqual([n for n in numbers if not n.startswith("S1-")], [n for n in every_slip(per_page) if not n.startswith("S1-")])
        self.assertEqual(got["pages_unread"], [])
        old = segments.next_first(1, 8, outcome(doc(1, "S1-1"), doc(1, "S1-2"))["read"])
        self.assertEqual(old, 9)  # 不看着落、把整段当读完（改动前的口径）跳到第 9 页

    def test_a_final_reading_that_always_stops_after_its_first_page(self):
        """最后一级读法每次都只回第一页（最坏情况）：每次至少读完一页，读得完的都读出；页数预算用完的页标出，不静默。"""
        reader = Slips(SEVENTY, lazy=True)
        got = segments.read_all(70, reader)
        read_pages = {d["page"] for d in got["read"]["documents"]}
        self.assertEqual(sorted(read_pages | set(got["pages_unread"])), list(range(1, 71)))
        self.assertTrue(got["pages_unread"])
        recounts = len(segments.short_pages(got["read"]["documents"]))  # 读完后张数偏少的页各单独再读一次，不占分段的页数预算
        self.assertLessEqual(sum(last - first + 1 for first, last in reader.calls) - recounts, segments.PAGE_BUDGET)

    def test_old_oracle_still_reads_every_page(self):
        """新站点配旧版甲骨文（截断后升级、只回第一页、不带 ``pages_read``）：多票页规则接着读，慢、贵，但不丢页。"""
        per_page = {page: 3 for page in range(1, 21)}
        got = segments.read_all(20, Slips(per_page, capacity=20, old_oracle=True))
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]], every_slip(per_page))
        self.assertEqual(got["pages_unread"], [])

    def test_one_page_alone_exceeds_one_answer(self):
        """单独一页就超过一次输出量（一页 60 张）：那一页没有着落、标出；前后的页照常读完。"""
        per_page = {1: 2, 2: 2, 3: 60, 4: 2, 5: 2}
        got = segments.read_all(5, Slips(per_page, capacity=20))
        self.assertEqual(got["pages_unread"], [3])
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]],
                         [n for n in every_slip(per_page) if not n.startswith("S3-")])

    def test_a_whole_page_skipped_in_the_middle_of_an_answer(self):
        """回放金标 6701664 实测：一次读法正常结束，却整页漏掉第 1 页的三张、后面的页照读。多票页的文件里第 1 页没有票开始
        → 单独读第 1 页确认，三张补回。"""
        per_page = {1: 3, 2: 4, 3: 1}
        calls = []

        def read(first, last):
            calls.append((first, last))
            if (first, last) == (1, 4):
                return outcome(*[doc(page, f"S{page}-{n}") for page in (2, 3) for n in range(1, per_page[page] + 1)])
            return Slips(per_page)(first, last)
        got = segments.read_all(4, read)
        self.assertEqual(calls[:2], [(1, 4), (1, 1)])
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]], every_slip(per_page))
        self.assertEqual(got["pages_unread"], [])

    def test_any_page_left_out_whole_is_read_alone_and_comes_back(self):
        """整页拿空（12-22）：70 页里任何一页的票在整段读里全漏——只漏一次，或每次整段读都漏——都会接着读 / 单独读这一页补回来。"""
        for page in SEVENTY:
            for always in (False, True):
                slips, dropped = Slips(SEVENTY), []

                def read(first, last):
                    got = slips(first, last)
                    if first != last and first <= page <= last and (always or not dropped):
                        dropped.append(1)
                        got["read"]["documents"] = [d for d in got["read"]["documents"] if d["page"] != page - first + 1]
                    return got
                got = segments.read_all(70, read)
                self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]], every_slip(SEVENTY), (page, always))
                self.assertEqual(got["pages_unread"], [])

    def test_a_cut_answer_that_skipped_a_page_before_the_cut(self):
        """截断的读法里也会整页漏读：第 1–8 页这次写到第 5 页被截断，第 3 页一张没写 → 只认第 1–2 页，从第 3 页接着读。"""
        per_page = {page: 3 for page in range(1, 9)}
        calls = []

        def read(first, last):
            calls.append((first, last))
            if first == 1:
                got = outcome(*[doc(page, f"S{page}-{n}") for page in (1, 2, 4) for n in (1, 2, 3)])
                got["pages_read"] = 4
                return got
            return Slips(per_page)(first, last)
        got = segments.read_all(8, read)
        self.assertEqual(calls, [(1, 8), (2, 8)])
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]], every_slip(per_page))
        self.assertEqual(got["pages_unread"], [])

    def test_cover_and_blank_pages_in_between(self):
        """封面（第 1 页）、中间空白页（第 6、7 页）：看完了它们的读法里没有票 → 有着落，不标读不出。"""
        per_page = {page: 2 for page in (2, 3, 4, 5, 8, 9, 10, 11, 12)}
        got = segments.read_all(12, Slips(per_page))
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]], every_slip(per_page))
        self.assertEqual(got["pages_unread"], [])

    def test_slip_continuing_onto_the_next_page_is_kept_once(self):
        """第 1 页两张、第二张续到第 2 页、第 3 页一张：多票页的文件里第 2 页没有票开始，从第 2 页再读一次确认；
        续页上同单号的单并入，不重复。"""
        reader = Reader({1: "A", 3: "C"}, long={"B": (1, 2)})
        got = segments.read_all(3, reader)
        self.assertEqual(reader.calls, [(1, 3), (2, 3), (3, 3)])  # 第 3 页张数比第 1 页少：单独再读一次，还是一张
        self.assertEqual(sorted(d["invoice_number"] for d in got["read"]["documents"]), ["A", "B", "C"])

    def test_one_invoice_page_then_blank_pages(self):
        """一张单后面跟空白 / 附件页：第一页只有一张，当成续页 / 附件跳过，与改动前一样。"""
        reader = Reader({1: "A", 12: "B"})
        got = segments.read_all(12, reader)
        self.assertEqual(reader.calls, [(1, 8), (9, 12)])
        self.assertEqual(got["pages_unread"], [])

    def test_slips_then_blank_pages_at_the_end_of_the_file(self):
        """末段：多票页后面的页没写票（可能是空白，也可能是读法提前收尾）→ 从下一页接着读一次；真空白就有着落。"""
        reader = Slips({1: 2, 2: 2, 3: 2})
        got = segments.read_all(6, reader)
        self.assertEqual(reader.calls, [(1, 6), (3, 6), (4, 6)])  # 第 3 页重读、第 4 页起没票：看完了就有着落
        self.assertEqual(len(got["read"]["documents"]), 6)
        self.assertEqual(got["pages_unread"], [])

    def test_same_page_slips_continuing_into_the_next_segment_join(self):
        """接着读时第一页的单续到下一页：下一段第一页上同单号的单并入，不重复。"""
        def read(first, last):
            if first == 1:
                return outcome(doc(1, "A"), doc(1, "B", total=None, lines=("p1",)))
            return outcome(doc(1, "B", lines=("p2",)), doc(2, "C"))
        got = segments.read_all(3, read)
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]], ["A", "B", "C"])
        self.assertEqual([line["description"] for line in got["read"]["documents"][1]["lines"]], ["p1", "p2"])

    def test_long_invoice_before_a_slip_page_is_not_read_twice(self):
        """12-14 核查（自造样本 longinv：10 页长单 + 1 页两张小票）：模型把看到的页上的明细都读进一张单。第二段（9–11 页）
        长单读进了第 9、10 页的行，但多票页的规则只认到第 9 页；第三段从第 10 页重读出同单号的续页。续页那几页前一次读法已经
        看过，明细不能再接一遍（改前 10 页 → 11 行里第 10 页那行两遍；ERP 没有下游去重会直接多行）。"""
        def read(first, last):
            docs = []
            if first <= 10:  # 长单：本段看到的第 first–min(10, last) 页每页一行
                pages = range(first, min(10, last) + 1)
                docs.append(doc(1, "L-1", total="999.00" if last >= 10 else None, lines=[f"L p{p}" for p in pages]))
            if first <= 11 <= last:
                docs += [doc(11 - first + 1, "S-1"), doc(11 - first + 1, "S-2")]
            return outcome(*docs)
        calls = []
        got = segments.read_all(11, lambda first, last: (calls.append((first, last)), read(first, last))[1])
        self.assertEqual(calls, [(1, 8), (9, 11), (10, 11), (1, 1)])  # 核查里那份实跑的调用形状，加第 1 页的张数复读
        long = got["read"]["documents"][0]
        self.assertEqual([line["description"] for line in long["lines"]], [f"L p{p}" for p in range(1, 11)])
        self.assertEqual(long["total"], "999.00")
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]], ["L-1", "S-1", "S-2"])
        self.assertEqual(got["pages_unread"], [])

    def test_continuation_reaching_past_what_was_seen_keeps_only_the_new_lines(self):
        """续页一直延续到前一次读法没看到的页：前一次已经看过的那几页的行不再接，之后的行照接。"""
        first_read = outcome(doc(1, "A", total=None, lines=("a1", "a2", "a3")), doc(1, "B"), doc(1, "C"))
        merged = segments.merge([(1, 1, dict(first_read, call_last=2)),
                                 (2, 3, outcome(doc(1, "A", lines=("a2", "a3", "a4"))))], 3)
        self.assertEqual([line["description"] for line in merged["read"]["documents"][0]["lines"]], ["a1", "a2", "a3", "a4"])
        # 前一次读法其实漏了第 2 页（多票页不信后几页的原因）：续页的行对不上已有的末尾，照接，不丢
        missed = segments.merge([(1, 1, dict(outcome(doc(1, "A", total=None, lines=("a1",)), doc(1, "B")), call_last=2)),
                                 (2, 3, outcome(doc(1, "A", lines=("a2", "a3"))))], 3)
        self.assertEqual([line["description"] for line in missed["read"]["documents"][0]["lines"]], ["a1", "a2", "a3"])
        # 前后两段相接、不重叠（前一次没看到续页那页）：照旧整段接上，同名同价的行也不去
        plain = segments.merge([(1, 1, outcome(doc(1, "A", total=None, lines=("x",)))), (2, 2, outcome(doc(1, "A", lines=("x",))))], 2)
        self.assertEqual([line["description"] for line in plain["read"]["documents"][0]["lines"]], ["x", "x"])

    def test_page_budget_flags_the_rest(self):
        """送出的页数到 ``PAGE_BUDGET`` 停下，没读到的页标出（Cowork 读不出、ERP 整份拒收）。"""
        reader = Slips({page: 2 for page in range(1, 301)}, lazy=True)
        got = segments.read_all(300, reader)
        self.assertLessEqual(sum(last - first + 1 for first, last in reader.calls), segments.PAGE_BUDGET)
        read_to = max(d["page"] for d in got["read"]["documents"])
        self.assertEqual(got["pages_unread"], list(range(read_to + 1, 301)))
        self.assertTrue(any("not read" in reason for reason in got["why"]))

    def test_result_gate_flags_pages_outside_every_segment(self):
        """结果闸：合并时逐页对账，不在任何一段读法范围里的页进 ``pages_unread``。"""
        got = segments.merge([(1, 3, outcome(doc(1, "A"))), (6, 8, outcome(doc(1, "B")))], 8)
        self.assertEqual(got["pages_unread"], [4, 5])
        self.assertIn("pages 4-5 were not read (segment limit)", got["why"])
        alone = segments.merge([(1, 3, outcome(doc(1, "A")))], 5)
        self.assertEqual(alone["pages_unread"], [4, 5])

def slip(page, n, buyer="0105546099991", number=None):
    d = doc(page, number or f"TX9A-2611-{page:03d}{n}", total=f"{page}{n}.00")
    d.update(buyer_tax=buyer, seller_tax="0105546015062", date=f"2026-11-{page:02d}")
    return d


class Recount(unittest.TestCase):
    """页内少票（2026-12-22，70 页油票 173 / 176）：一页三张只交了两张，页有着落、号段也看不出，读完后按张数单独再读，漏的补进来。"""

    FILE = {1: 3, 2: 3, 3: 3, 4: 1, 5: 3, 6: 2}

    def read(self, lost, alone=None):
        """整段读漏掉 ``lost`` 里的票，单独读一页时按 ``alone``（没给就全读出来）。"""
        calls = []

        def answer(first, last, hint="", strong=False):
            calls.append((first, last, strong))
            docs = [slip(page, n) for page in range(first, last + 1) for n in range(1, self.FILE.get(page, 0) + 1)]
            if first == last and alone is not None:
                docs = alone(docs)
            elif first != last:
                docs = [d for d in docs if d["invoice_number"] not in lost]
            return outcome(*[dict(d, page=d["page"] - first + 1) for d in docs], uncertain=["documents[7].total"])
        return answer, calls

    def numbers(self, got):
        return [(d["page"], d["invoice_number"][-1]) for d in got["read"]["documents"]]

    ALL = [(page, str(n)) for page, count in FILE.items() for n in range(1, count + 1)]

    def test_a_slip_left_out_of_a_page_is_put_back_in_its_place(self):
        for lost in ({"TX9A-2611-0022"}, {"TX9A-2611-0051", "TX9A-2611-0053"}):
            read, calls = self.read(lost)
            got = segments.read_all(6, read)
            self.assertEqual(self.numbers(got), self.ALL, lost)
            singles = [first for first, last, _strong in calls if first == last]
            self.assertEqual(singles, sorted({4, 6} | {int(n[-2]) for n in lost}))  # 只有张数偏少的页再读，各一次
            self.assertAlmostEqual(got["usd"], 0.01 * len(calls), places=6)

    def test_paths_follow_the_documents_that_moved(self):
        read, _calls = self.read({"TX9A-2611-0011"})
        got = segments.read_all(6, read)
        # 首读里 documents[7] 是第 3 页最后一张（前面漏了一张）；补进来后序号往后挪，仍指同一张
        at = int(got["read"]["uncertain"][0].split("[")[1].split("]")[0])
        self.assertEqual((at, self.numbers(got)[at]), (8, (3, "3")))

    def test_the_same_count_twice_changes_nothing(self):
        read, _calls = self.read(set())
        got = segments.read_all(6, read)
        self.assertEqual(self.numbers(got), self.ALL)

    def test_doubtful_extras_are_not_taken(self):
        bad = {"没有票号": lambda d: dict(d, invoice_number=None), "没有合计": lambda d: dict(d, total=None),
               "别的页已有的票号": lambda d: dict(d, invoice_number="TX9A-2611-0011"),
               "别的卖方": lambda d: dict(d, seller_tax="0105500000001")}
        for why, change in bad.items():
            read, _calls = self.read({"TX9A-2611-0023"}, lambda docs, c=change: [*docs[:2], c(docs[2])] if len(docs) == 3 else docs)
            got = segments.read_all(6, read)
            self.assertEqual([n for p, n in self.numbers(got) if p == 2], ["1", "2"], why)
        read, _calls = self.read({"TX9A-2611-0023"}, lambda docs: [dict(d, invoice_number=f"Z{i}", total=f"9{i}.00")
                                                                    for i, d in enumerate(docs)])
        self.assertEqual([n for p, n in self.numbers(segments.read_all(6, read)) if p == 2], ["1", "2"])  # 原来的票对不回去

    def test_a_page_read_alone_as_not_to_be_entered_adds_nothing(self):
        read, _calls = self.read({"TX9A-2611-0023"})

        def alone_rejected(first, last, **kw):
            got = read(first, last, **kw)
            return dict(got, read=dict(got["read"], entry="not_invoice")) if first == last else got
        self.assertEqual([n for p, n in self.numbers(segments.read_all(6, alone_rejected)) if p == 2], ["1", "2"])

    def test_one_invoice_a_page_never_triggers(self):
        read, calls = self.read(set())
        self.FILE = {page: 1 for page in range(1, 7)}
        segments.read_all(6, read)
        self.assertEqual(calls, [(1, 6, False)])

    def test_a_targeted_reread_that_finds_one_more_is_not_thrown_away(self):
        """买方空着的页定向重读、读出三张（原来两张）：改前张数不同整页丢掉，漏的那张永远补不进来。"""
        docs = [slip(p, n) for p in range(1, 5) for n in (1, 2)] + [slip(5, 1, buyer=None), slip(5, 3, buyer=None)]
        file = {"read": {"entry": "enter", "documents": docs, "uncertain": []}, "stages": [], "usd": 0.1, "seconds": 1.0, "why": []}
        got = segments.reconcile(file, lambda first, last, hint="", strong=False: outcome(slip(5, 1), slip(5, 2), slip(5, 3)))
        page5 = [d for d in got["read"]["documents"] if d["page"] == 5]
        self.assertEqual([d["total"] for d in page5], ["51.00", "52.00", "53.00"])
        self.assertTrue(all(d["buyer_tax"] for d in page5))
        self.assertEqual(got["read"]["uncertain"], [])


OWN, SHOP = "0105546099991", "0105546015062"


def ticket(page, number, total, buyer=None, seller=SHOP):
    return doc(page, number, total=total) | {"seller_tax": seller} | (
        {"buyer_tax": buyer, "buyer_name": "บริษัท ผู้ซื้อ จำกัด", "buyer_branch": "00000"} if buyer else {"buyer_tax": None, "buyer_name": None})


class MissedBuyer(unittest.TestCase):
    """一页三联的真油票单独读 20 遍，5 遍漏买方、4 遍整页全漏（2026-12-23）：靠买方的票印了税额而买方全空 → 那一页单独再读一次，
    读到了才补，别的都不动。"""

    def read(self, first, *again, total=1, own=OWN, kind="fuel_receipt"):
        calls = []

        def part(a, b, **kw):
            calls.append((a, b, kw))
            got = outcome(*first) if len(calls) == 1 else outcome(*again)
            return got | {"read": got["read"] | {"doc_kind": kind}}
        return segments.read_all(total, part, own_tax=own), calls

    LEFT_OUT = (ticket(1, "A1", "10.00", OWN), ticket(1, "A2", "20.00"), ticket(1, "A3", "30.00"))
    WHOLE = (ticket(1, "A1", "10.00", OWN), ticket(1, "B2", "20.00", OWN), ticket(1, "A3", "30.00", OWN))

    def test_the_page_is_read_once_more_and_only_the_buyer_is_filled(self):
        got, calls = self.read(self.LEFT_OUT, *self.WHOLE)
        self.assertEqual(calls, [(1, 1, {}), (1, 1, {"fresh": True})])  # 单页文件：不取回同一个检查点；没有提示、不升级
        docs = got["read"]["documents"]
        self.assertEqual([d["buyer_tax"] for d in docs], [OWN] * 3)
        self.assertEqual([d["buyer_name"] for d in docs][1:], ["บริษัท ผู้ซื้อ จำกัด"] * 2)
        self.assertEqual([d["invoice_number"] for d in docs], ["A1", "A2", "A3"])  # 第二次读成 B2 的不取：原来读出的不动
        self.assertEqual((got["usd"], len(got["stages"])), (0.02, 2))              # 多读的这次照记账
        self.assertEqual(self.LEFT_OUT[1]["buyer_tax"], None)                      # 传进来的（检查点）没被改

    def test_two_readings_that_agree_leave_it_alone(self):
        """一页混着税票和没抬头的小票：再读一次还是没有 = 票上没印，不改、不标定不下来。"""
        got, calls = self.read(self.LEFT_OUT, *self.LEFT_OUT)
        self.assertEqual(len(calls), 2)
        self.assertEqual([d["buyer_tax"] for d in got["read"]["documents"]], [OWN, None, None])
        self.assertFalse(any(segments.UNSETTLED in d for d in got["read"]["documents"]))
        self.assertEqual(got["read"]["uncertain"], [])

    def test_only_our_own_tax_id_is_taken(self):
        other = tuple(dict(d, buyer_tax="0105555555555") for d in self.WHOLE)
        self.assertEqual([d["buyer_tax"] for d in self.read(self.LEFT_OUT, *other)[0]["read"]["documents"]], [OWN, None, None])

    def test_a_page_with_no_buyer_at_all_is_read_again(self):
        """20 遍里 4 遍是整页一张都没读到：没有参照也要再读，单张的票同样。"""
        none = tuple(ticket(1, f"A{n}", f"{n}0.00") for n in (1, 2, 3))
        for first, again in ((none, self.WHOLE), (none[:1], self.WHOLE[:1])):
            got, calls = self.read(first, *again)
            self.assertEqual(len(calls), 2)
            self.assertEqual([d["buyer_tax"] for d in got["read"]["documents"]], [OWN] * len(first))

    def test_only_documents_that_depend_on_the_buyer(self):
        one = (ticket(1, "A1", "10.00"),)
        for kind in ("tax_invoice", "receipt_tax_invoice", "fuel_receipt", "utility", "bill_invoice", "customs_import", "debit_note"):
            self.assertEqual(len(self.read(one, *one, kind=kind)[1]), 2, kind)
        for kind in ("receipt", "transfer_slip", "ecommerce_order", "credit_note", None):
            self.assertEqual(len(self.read(one, *one, kind=kind)[1]), 1, kind)

    def test_a_sales_tax_invoice_without_its_customer_is_read_again(self):
        sold = (ticket(1, "S1", "10.00", seller=OWN),)
        named = (dict(sold[0], buyer_name="คุณ สมชาย"),)
        got, calls = self.read(sold, *named, kind="tax_invoice")
        self.assertEqual((len(calls), got["read"]["documents"][0]["buyer_name"]), (2, "คุณ สมชาย"))
        ours = self.read(sold, dict(sold[0], buyer_tax=OWN, buyer_name="บริษัท"), kind="tax_invoice")[0]
        self.assertEqual((ours["read"]["documents"][0]["buyer_tax"], ours["read"]["documents"][0]["buyer_name"]), (None, None))  # 把卖方读成了买方
        for kind in ("receipt_tax_invoice", "fuel_receipt", "receipt"):  # 门店开给散客，不印客户很常见
            self.assertEqual(len(self.read(sold, *named, kind=kind)[1]), 1, kind)

    def test_nothing_else_triggers_it(self):
        named = [dict(ticket(1, "A2", "20.00"), buyer_name="คุณ สมชาย")]
        noted = [dict(ticket(1, "A2", "20.00"), notes=f"TAX ID {OWN}")]  # 本公司税号写在别的栏：产品规则会认，不用再读
        plain = [dict(ticket(1, "A2", "20.00"), vat=vat) for vat in (None, "0.00")]
        unsold = [dict(ticket(1, "A2", "20.00"), seller_tax=None)]
        beyond = [dict(d, page=7) for d in self.LEFT_OUT]
        for case, first in (("印了名称没印税号", named), ("税号在备注里", noted), ("没印税额", plain), ("卖方税号没读到", unsold),
                            ("页号超出这份文件", beyond), ("都读到了", self.WHOLE)):
            self.assertEqual(len(self.read(first)[1]), 1, case)
        for own in (None, "", "0" * 13, "123"):
            self.assertEqual(len(self.read(self.LEFT_OUT, own=own)[1]), 1, own)

    def pile(self, printed, pages=8, sellers=(SHOP,)):
        """``pages`` 页小票，每页每家一张，首读都没买方；``printed`` 那几页再读能读到。→ 各页再读了没有。"""
        slips = {p: [ticket(p, f"T{p}{i}", f"{p}{i}.00", seller=seller) for i, seller in enumerate(sellers)] for p in range(1, pages + 1)}
        again, said = [], []

        def part(a, b, **kw):
            if kw.get("fresh"):
                again.append(a)
                got = outcome(*[dict(d, page=1, **({"buyer_tax": OWN} if a in printed else {})) for d in slips[a]])
            else:
                got = outcome(*[dict(d, page=p - a + 1) for p in range(a, b + 1) for d in slips[p]])
            return got | {"read": got["read"] | {"doc_kind": "receipt_tax_invoice"}}
        got = segments.read_all(pages, part, lambda done, total, **kw: said.append(kw.get("checking")), own_tax=OWN)
        return again, [d["page"] for d in got["read"]["documents"] if d["buyer_tax"]], said[-1]

    def test_a_seller_that_prints_no_buyer_is_given_up_after_three_pages(self):
        self.assertEqual(self.pile(()), ([1, 2, 3], [], (8, 8)))                      # 进度仍走到头
        self.assertEqual(self.pile((2,)), ([1, 2, 3, 4, 5], [2], (8, 8)))              # 读到过就重新数
        self.assertEqual(self.pile(range(1, 9))[1], list(range(1, 9)))

    def test_giving_up_on_one_seller_does_not_give_up_on_another(self):
        slips = [ticket(p, f"T{p}", f"{p}.00", seller=SHOP if p < 5 else "0105560000007") for p in range(1, 6)]
        again = []

        def part(a, b, **kw):
            if kw.get("fresh"):
                again.append(a)
                return outcome(dict(slips[a - 1], page=1))
            return outcome(*slips)
        segments.read_all(5, part, own_tax=OWN)
        self.assertEqual(again, [1, 2, 3, 5])

    def test_tickets_that_cannot_be_paired_are_not_filled(self):
        """第二次读少了一张、票号又都不同：合计两边都只有一张的才对得上，同额的不猜。"""
        first = (ticket(1, "A0", "5.00", OWN), ticket(1, "A1", "10.00", OWN), ticket(1, "", "20.00"), ticket(1, "", "20.00"), ticket(1, "", "30.00"))
        got, _ = self.read(first, ticket(1, "X", "20.00", OWN), ticket(1, "Y", "30.00", OWN))
        self.assertEqual([d["buyer_tax"] for d in got["read"]["documents"]], [OWN, OWN, None, None, OWN])

    def test_an_unreadable_second_reading_changes_nothing(self):
        def part(a, b, fresh=False):
            return outcome(*self.LEFT_OUT) if not fresh else outcome() | {"read": None}
        self.assertEqual([d["buyer_tax"] for d in segments.read_all(1, part, own_tax=OWN)["read"]["documents"]], [OWN, None, None])

    def test_a_page_short_of_tickets_and_of_buyers_is_read_once(self):
        """同一页既少票又漏买方：一次再读两样都补；定向重读要管的页（同卖方够 5 张、多数有买方）仍归它，不重复读。"""
        whole = {p: [ticket(p, f"T{p}{n}", f"{p}{n}.00", OWN) for n in range(1, 4)] for p in (1, 2)}
        calls = []

        def part(first, last, **kw):
            calls.append((first, last, kw))
            if first != last:
                return outcome(ticket(1, "T11", "11.00", OWN), dict(whole[1][1], buyer_tax=None, buyer_name=None),
                               *[ticket(2, f"T2{n}", f"2{n}.00") for n in range(1, 4)])
            return outcome(*[dict(d, page=1) for d in whole[first]])
        got = segments.read_all(2, part, own_tax=OWN)
        docs = got["read"]["documents"]
        self.assertEqual([d["invoice_number"] for d in docs if d["page"] == 1], ["T11", "T12", "T13"])
        self.assertEqual([c[:2] for c in calls].count((1, 1)), 1)


class TransactionNumber(unittest.TestCase):
    """单号读成收银机的交易流水号（2026-12-24 D-58，三联油票单独读 20 遍里 1 遍三张全错）：流水号嵌着年月日时分秒 → 那一页单独再读一次，
    两次互相印证才换，别的栏不动。下面的号码是编的，样子照真票。"""

    TRAN = ("F33SMP2026103118381447048", "F33SMP20261031213354 68294", "F33SMP2026110102515645515")
    REAL = ("TI52F000001A-2611-000003", "TI52F000001A-2611-000005", "TI52F000001A-2611-000010")

    def slips(self, numbers, notes=("",) * 3, page=1):
        return tuple(dict(ticket(page, number, f"{at + 1}0.00", OWN), notes=note) for at, (number, note) in enumerate(zip(numbers, notes)))

    def read(self, first, again, total=1, kind="fuel_receipt", own=None):
        calls = []

        def part(a, b, **kw):
            calls.append((a, b, kw))
            got = outcome(*(first if len(calls) == 1 else again))
            return got | {"read": got["read"] | {"doc_kind": kind}}
        return segments.read_all(total, part, own_tax=own), calls

    def numbers(self, got):
        return [d["invoice_number"] for d in got["read"]["documents"]]

    def test_what_a_transaction_number_looks_like(self):
        for number in (*self.TRAN, "20241231235959", "POS-25691031183814-1"):
            self.assertTrue(consensus.stamp(number), number)
        for number in (*self.REAL, "", None, "20261031", "IV202610310001", "20261331183814", "20261031250000", "0105536080112", "INV-2026-000123",
                       "RC20261031000123"):  # 最后一个：日期 + 流水
            self.assertEqual(consensus.stamp(number), "", number)

    def test_the_page_is_read_once_more_and_the_numbers_are_replaced(self):
        said_first = [f"Slip on page (print 01/11/2026 01:39:40, {number})." for number in self.REAL]
        said_again = [f"Tran No {number}; POS ID 1A" for number in self.TRAN]
        for first, again in ((self.slips(self.TRAN, said_first), self.slips(self.REAL)), (self.slips(self.TRAN), self.slips(self.REAL, said_again))):
            got, calls = self.read(first, tuple(dict(d, total=d["total"], seller_name="别的写法") for d in again))
            self.assertEqual(calls, [(1, 1, {}), (1, 1, {"fresh": True})])
            self.assertEqual(self.numbers(got), list(self.REAL))
            self.assertEqual([dict(d, invoice_number=None) for d in got["read"]["documents"]], [dict(d, invoice_number=None) for d in first])
            self.assertEqual(first[0]["invoice_number"], self.TRAN[0])  # 传进来的（检查点）没被改

    def test_two_readings_that_agree_leave_it_alone(self):
        got, calls = self.read(self.slips(self.TRAN), self.slips(self.TRAN))
        self.assertEqual((len(calls), self.numbers(got), got["read"]["uncertain"]), (2, list(self.TRAN), []))
        self.assertFalse(any(segments.UNSETTLED in d for d in got["read"]["documents"]))

    def test_a_number_nothing_backs_up_is_marked_not_taken(self):
        got, _calls = self.read(self.slips(self.TRAN), self.slips(self.REAL))
        self.assertEqual(self.numbers(got), list(self.TRAN))
        self.assertEqual([d[segments.UNSETTLED] for d in got["read"]["documents"]], [{"invoice_number": number} for number in self.TRAN])

    def test_documents_that_do_not_line_up_are_left_alone(self):
        said = [f"Tran No {number}" for number in self.TRAN]
        shuffled = self.slips(self.REAL, said)
        self.assertEqual(self.numbers(self.read(self.slips(self.TRAN), (shuffled[2], shuffled[0], shuffled[1]))[0]), list(self.REAL))  # 合计各只一张：认得出
        equal = tuple(dict(d, total="10.00") for d in shuffled)
        self.assertEqual(self.numbers(self.read(self.slips(self.TRAN), equal)[0]), list(self.TRAN))
        other = tuple(dict(d, seller_tax="0105555555555") for d in shuffled)
        self.assertEqual(self.numbers(self.read(self.slips(self.TRAN), other)[0]), list(self.TRAN))

    def test_a_page_already_read_again_for_its_buyer_is_not_read_twice(self):
        first = tuple(dict(d, buyer_tax=None, buyer_name=None) for d in self.slips(self.TRAN))
        got, calls = self.read(first, self.slips(self.REAL, [f"Tran No {number}" for number in self.TRAN]), own=OWN)
        self.assertEqual(len(calls), 2)
        self.assertEqual((self.numbers(got), [d["buyer_tax"] for d in got["read"]["documents"]]), (list(self.REAL), [OWN] * 3))

    def test_what_counts_as_backing(self):
        """印证要说得出身份：流水号后面跟着「Tran No」，或票号首读也看见了、前面不是订单 / 参考号。"""
        tran, real = self.TRAN[0], self.REAL[0]
        for first, again, number, changed in (("", f"Tran No: {tran}", real, True), ("", f"เลขที่รายการ {tran}", real, True),
                                              ("", f"PO {tran}", real, False), (f"PO {real}", "", real, False), (f"Ref. No. {real}", "", real, False),
                                              ("จ่าย 45012 บาท", "", "45012", False), (f"{real}-9", "", real, False), (real, "", real, True)):
            with self.subTest(first=first, again=again, number=number):
                got, _calls = self.read(self.slips((tran,), (first,)), self.slips((number,), (again,)))
                self.assertEqual(self.numbers(got), [number if changed else tran])
                self.assertEqual(segments.UNSETTLED in got["read"]["documents"][0], not changed)

    def test_a_number_that_cannot_be_taken_is_marked(self):
        """再读的票号和别页的相同（正本与副本）、卖方不同、对不准：不换，但标出来，不当成读对了。"""
        said = [f"Tran No {self.TRAN[0]}"]

        def part(a, b, fresh=False, **kw):
            if fresh:
                return outcome(*self.slips((self.REAL[0],), said))
            return outcome(*self.slips((self.REAL[0],)), *self.slips((self.TRAN[0],), page=2))
        docs = segments.read_all(2, part)["read"]["documents"]
        self.assertEqual([d["invoice_number"] for d in docs], [self.REAL[0], self.TRAN[0]])
        self.assertEqual([segments.UNSETTLED in d for d in docs], [False, True])

    def test_one_document_whose_total_is_on_a_later_page(self):
        """两页的一张单：单独再读首页读不到合计，两边都只有一张就是同一张。"""
        first = self.slips(self.TRAN[:1])
        again = tuple(dict(d, total=None) for d in self.slips(self.REAL[:1], [f"Tran No {self.TRAN[0]}"]))
        self.assertEqual(self.numbers(self.read(first, again, total=2)[0]), [self.REAL[0]])

    def test_pages_go_on_being_checked_until_the_same_number_comes_back(self):
        """读得不同、又换不了的页不算「这家的单号本来就长这样」；没读到卖方税号的按名称分开算。"""
        def run(again, seller=lambda page: {}):
            calls = []

            def part(a, b, fresh=False, **kw):
                calls.append(a) if fresh else None
                numbers = {page: f"R202611{page:02d}101010{page}" for page in range(a, b + 1)}
                return outcome(*[dict(ticket(page - a + 1, again(page) if fresh else numbers[page], f"{page}.00", OWN), **seller(page)) for page in numbers])
            got = segments.read_all(5, part)
            return calls, [segments.UNSETTLED in d for d in got["read"]["documents"]]
        self.assertEqual(run(lambda page: f"TX-{page}-0001"), ([1, 2, 3, 4, 5], [True] * 5))
        same = lambda page: f"R202611{page:02d}101010{page}"  # noqa: E731
        self.assertEqual(run(same)[0], [1, 2, 3])
        self.assertEqual(run(same, lambda page: {"seller_tax": None, "seller_name": f"ร้าน {page}"})[0], [1, 2, 3, 4, 5])

    def test_a_stack_mostly_read_as_transaction_numbers_does_not_pull_the_right_ones_back(self):
        """同一家 6 张、多数读成流水号：流水号不当共性，读对的不算偏离；重读多出流水号的不收。"""
        docs = [dict(ticket(page, f"F33SMP202611{page:02d}1838144{page}", f"{page}.00", OWN)) for page in range(1, 6)] + [ticket(6, "TI52F-2611-000006", "6.00", OWN)]
        rules = consensus.norms(docs)
        self.assertIsNone(next(iter(rules.values()))["shape"])
        self.assertEqual(consensus.deviations(docs[5], rules), [])
        self.assertFalse(consensus.accept([docs[5]], [dict(docs[0], total="6.00")], rules))

    def test_a_seller_whose_numbers_really_look_like_this_is_not_read_page_by_page(self):
        calls = []

        def part(a, b, **kw):
            calls.append((a, b, bool(kw)))
            return outcome(*[dict(ticket(page - a + 1, f"R202611{page:02d}101010{page}", f"{page}.00", OWN)) for page in range(a, b + 1)])
        got = segments.read_all(8, part)
        self.assertEqual([a for a, b, again in calls if again], [1, 2, 3])
        self.assertEqual(len(got["read"]["documents"]), 8)

    def test_ordinary_numbers_are_not_read_again(self):
        self.assertEqual(len(self.read(self.slips(self.REAL), ())[1]), 1)


class Consensus(unittest.TestCase):
    """一致性定向重读（2026-12-14）：同卖方多数票的共性（买方税号、票号版式）偏离的票所在页单独重读，对得上才替换，
    否则记不确定；普通文件不触发。"""

    def file(self, *docs):
        return {"read": {"doc_kind": "tax_invoice", "entry": "enter", "copy_marking": "none", "documents": list(docs),
                         "uncertain": []}, "stages": [], "usd": 0.1, "seconds": 1.0, "why": []}

    def test_shape_ignores_digit_counts_but_not_letters(self):
        self.assertEqual(consensus.shape("N9"), consensus.shape("N10"))
        self.assertNotEqual(consensus.shape("TI52F-2611-000154"), consensus.shape("T152F-2611-000154"))
        self.assertNotEqual(consensus.shape("TI52F-2611-000154"), consensus.shape("F33SMP2026112113142744004"))

    def test_buyer_left_out_on_one_page_is_reread_and_replaced(self):
        docs = [slip(p, n) for p in (1, 2, 3) for n in (1, 2)] + [slip(4, 1, buyer=None), slip(4, 2, buyer=None)]
        calls = []

        def read(first, last, hint="", strong=False):
            calls.append((first, last, strong, "buyer" in hint))
            return {**outcome(slip(1, 1), slip(1, 2)), "read": {"entry": "enter", "documents": [slip(4, 2), slip(4, 1)]}}
        got = segments.reconcile(self.file(*docs), read)
        self.assertEqual(calls, [(4, 4, False, True)])
        page4 = [d for d in got["read"]["documents"] if d["page"] == 4]
        self.assertEqual([d["buyer_tax"] for d in page4], ["0105546099991"] * 2)
        self.assertEqual([d["total"] for d in page4], ["41.00", "42.00"])  # 按合计对回原来的位置
        self.assertEqual(got["read"]["uncertain"], [])
        self.assertTrue(all(stage.get("reread") for stage in got["stages"]))

    def test_unresolved_after_opus_is_marked_uncertain_not_guessed(self):
        docs = [slip(p, 1) for p in range(1, 6)] + [slip(6, 1, number="F33SMP2026112113142744004")]
        calls = []

        def read(first, last, hint="", strong=False):
            calls.append(strong)
            return {**outcome(), "read": {"entry": "enter", "documents": [slip(6, 1, number="F33SMP2026112113142744004")]}}
        got = segments.reconcile(self.file(*docs), read)
        self.assertEqual(calls, [False, True])  # 同级不过再 Opus
        self.assertEqual(got["read"]["documents"][5]["invoice_number"], "F33SMP2026112113142744004")  # 原读法保留
        self.assertEqual(got["read"]["uncertain"], ["documents[5].invoice_number"])
        # 定不下来的栏记在票上（栏 → 读出的值），复核按它标出那一格
        self.assertEqual(got["read"]["documents"][5]["unsettled"], {"invoice_number": "F33SMP2026112113142744004"})
        self.assertNotIn("unsettled", got["read"]["documents"][0])

    def test_a_reread_that_changes_the_count_or_totals_is_not_taken(self):
        docs = [slip(p, 1) for p in range(1, 6)] + [slip(6, 1, buyer=None), slip(6, 2, buyer=None)]

        def read(first, last, hint="", strong=False):
            return {**outcome(), "read": {"entry": "enter", "documents": [slip(6, 1)]}}  # 少了一张
        got = segments.reconcile(self.file(*docs), read)
        self.assertIsNone(got["read"]["documents"][5]["buyer_tax"])
        self.assertEqual(got["read"]["uncertain"], ["documents[5].buyer_tax", "documents[6].buyer_tax"])
        self.assertEqual(got["read"]["documents"][6]["unsettled"], {"buyer_tax": ""})

    def test_customer_number_left_out_on_one_page_is_reread_not_borrowed(self):
        """同卖方开给同一买方的票多数印着同一客户编号：空着的那页重读；重读读到才换，仍没有就照实留空（不拿别的票补）。"""
        def with_no(d, no):
            return dict(d, buyer_customer_no=no)
        docs = [with_no(slip(p, 1), "C-0017") for p in range(1, 6)] + [with_no(slip(6, 1), None)]
        rules = consensus.norms(docs)
        self.assertEqual(rules["0105546015062"]["customers"], {"0105546099991": "C-0017"})
        self.assertEqual(consensus.deviations(docs[5], rules), ["buyer_customer_no"])
        self.assertIn("customer number", consensus.hint(rules, docs, 6))
        hints = []

        def found(first, last, hint="", strong=False):
            hints.append(hint)
            return {**outcome(), "read": {"entry": "enter", "documents": [with_no(slip(6, 1), "C-0017")]}}
        got = segments.reconcile(self.file(*docs), found)
        self.assertEqual(got["read"]["documents"][5]["buyer_customer_no"], "C-0017")
        self.assertNotIn("unsettled", got["read"]["documents"][5])

        def blank(first, last, hint="", strong=False):
            return {**outcome(), "read": {"entry": "enter", "documents": [with_no(slip(6, 1), None)]}}
        got = segments.reconcile(self.file(*docs), blank)
        self.assertIsNone(got["read"]["documents"][5]["buyer_customer_no"])  # 照实留空
        self.assertEqual(got["read"]["documents"][5]["unsettled"], {"buyer_customer_no": ""})

    def test_customer_numbers_without_a_majority_or_of_other_buyers_do_not_trigger(self):
        docs = [dict(slip(p, 1), buyer_customer_no=f"C-{p}") for p in range(1, 7)]  # 各不相同：没有多数
        self.assertEqual(consensus.norms(docs)["0105546015062"]["customers"], {})
        other = [dict(slip(p, 1), buyer_customer_no="C-0017") for p in range(1, 6)] + [
            dict(slip(6, 1, buyer="0105546099992"), buyer_customer_no=None)]  # 另一个买方只有一张
        rules = consensus.norms(other)
        self.assertEqual(consensus.deviations(other[5], rules), [])
        self.assertNotIn("customer number", consensus.hint(consensus.norms([slip(p, 1) for p in range(1, 7)]),
                                                           [slip(1, 1)], 1))

    def test_out_of_order_and_repeated_serials_in_a_rising_number_run(self):
        docs = [slip(p, 1) for p in range(1, 7)]
        self.assertEqual(consensus.out_of_order(docs), set())
        docs[3] = slip(4, 1, number="TX9A-2611-0091")  # 读错一位：比后面的号还大
        self.assertEqual(consensus.out_of_order(docs), {3})
        docs[3] = slip(4, 1, number="TX9A-2611-0051")  # 与下一张同号
        self.assertEqual(consensus.out_of_order(docs), {3, 4})
        shuffled = [slip(p, 1) for p in (5, 1, 6, 2, 4, 3)]
        for page, d in enumerate(shuffled, 1):
            d["page"] = page  # 文件本来就不按号排：不校验
        self.assertEqual(consensus.out_of_order(shuffled), set())
        self.assertEqual(consensus.out_of_order(docs[:4]), set())  # 不够 MIN_GROUP 张

    def test_a_number_out_of_order_is_reread_and_replaced_when_the_order_comes_right(self):
        docs = [slip(p, 1) for p in range(1, 7)]
        docs[3] = slip(4, 1, number="TX9A-2611-0091")
        calls = []

        def read(first, last, hint="", strong=False):
            calls.append((first, strong))
            return {**outcome(), "read": {"entry": "enter", "documents": [slip(4, 1)]}}
        got = segments.reconcile(self.file(*docs), read)
        self.assertEqual(calls, [(4, False)])
        self.assertEqual(got["read"]["documents"][3]["invoice_number"], "TX9A-2611-0041")
        self.assertEqual(got["read"]["uncertain"], [])

    def test_a_number_still_out_of_order_after_opus_is_left_and_marked(self):
        docs = [slip(p, 1) for p in range(1, 7)]
        docs[3] = slip(4, 1, number="TX9A-2611-0091")
        calls = []

        def read(first, last, hint="", strong=False):
            calls.append(strong)
            return {**outcome(), "read": {"entry": "enter", "documents": [slip(4, 1, number="TX9A-2611-0091")]}}
        got = segments.reconcile(self.file(*docs), read)
        self.assertEqual(calls, [False, True])
        self.assertEqual(got["read"]["documents"][3]["invoice_number"], "TX9A-2611-0091")
        self.assertEqual(got["read"]["documents"][3]["unsettled"], {"invoice_number": "TX9A-2611-0091"})
        self.assertEqual(got["read"]["uncertain"], ["documents[3].invoice_number"])

    def test_a_right_number_repeated_by_a_misread_on_a_later_page_is_not_marked_once_that_page_is_fixed(self):
        docs = [slip(p, 1) for p in range(1, 7)]
        docs[4] = slip(5, 1, number="TX9A-2611-0031")  # 第 5 页读成第 3 页的号：两张重号
        calls = []

        def read(first, last, hint="", strong=False):
            calls.append((first, strong))
            return {**outcome(), "read": {"entry": "enter", "documents": [slip(first, 1)]}}
        got = segments.reconcile(self.file(*docs), read)
        self.assertEqual(got["read"]["documents"][4]["invoice_number"], "TX9A-2611-0051")
        self.assertNotIn("unsettled", got["read"]["documents"][2])  # 第 3 页读对的号不标
        self.assertEqual(got["read"]["uncertain"], [])

    def test_documents_without_a_date_stay_out_of_the_order_check(self):
        docs = [slip(p, 1) for p in range(1, 7)]
        for d in docs:
            d["date"] = "2026-11-%02d" % d["page"]
        docs.insert(0, dict(slip(9, 1), page=1, date=None))  # 没读到日期、号最大
        self.assertEqual(consensus.out_of_order(docs), set())

    def test_ordinary_files_are_left_alone(self):
        def read(first, last, hint="", strong=False):
            raise AssertionError("no reread")
        few = self.file(*[slip(p, 1) for p in range(1, 5)], slip(5, 1, buyer=None))  # 只有 5 张、多数有买方：照样触发
        self.assertRaises(AssertionError, segments.reconcile, few, read)
        four = self.file(*[slip(p, 1) for p in range(1, 4)], slip(4, 1, buyer=None))  # 不够 5 张
        self.assertIs(segments.reconcile(four, read), four)
        mixed = self.file(*[slip(p, 1, buyer=None if p % 2 else "0105546099991") for p in range(1, 9)])  # 买方没有多数
        self.assertIs(segments.reconcile(mixed, read), mixed)
        lengths = self.file(*[slip(p, 1, number=f"INV-{7 + p}") for p in range(1, 8)])  # INV-9 与 INV-10 同版式
        self.assertIs(segments.reconcile(lengths, read), lengths)

class CancelledMark(unittest.TestCase):
    """印着作废的单照常读（用户 12-15）：作废只是一个内部标记 ``marked_cancelled``，跨段续页、一致性重读都不丢。"""

    def test_prompt_no_longer_rejects_cancelled_documents(self):
        from pearnly_core.claude_ocr import spec
        not_invoice = next(line for line in spec.VOUCHER_SYSTEM.splitlines() if line.startswith('- "not_invoice"'))
        self.assertNotIn("cancel", not_invoice.lower())
        self.assertNotIn("ยกเลิก", not_invoice)
        self.assertNotIn("cancelled document", spec.VOUCHER_SYSTEM)
        self.assertIn("marked_cancelled", spec.VOUCHER_SYSTEM)
        self.assertIn(spec.CANCELLED, spec.DOCUMENT["required"])
        self.assertEqual(spec.DOCUMENT["properties"][spec.CANCELLED], {"type": "boolean"})

    def test_a_continuation_page_with_the_stamp_marks_the_whole_invoice(self):
        first = dict(doc(1, "IV-1", total=None), marked_cancelled=False)
        more = dict(doc(1, "IV-1"), marked_cancelled=True)
        segments._continue(first, more)
        self.assertIs(first["marked_cancelled"], True)
        unmarked = dict(doc(1, "IV-2", total=None), marked_cancelled=True)
        segments._continue(unmarked, dict(doc(1, "IV-2"), marked_cancelled=False))
        self.assertIs(unmarked["marked_cancelled"], True)

    def test_a_reread_keeps_the_mark(self):
        old = [dict(doc(3, "IV-3"), marked_cancelled=True)]
        out = segments._put(old, [0], [dict(doc(1, "IV-3"), marked_cancelled=False)], 3)
        self.assertIs(out[0]["marked_cancelled"], True)
        self.assertEqual(out[0]["page"], 3)

    def test_either_reading_marks_it_when_readings_are_combined(self):
        from pearnly_core.claude_ocr import rules
        haiku = outcome(dict(doc(1, "IV-4", total="999.00"), marked_cancelled=False))["read"]
        opus = outcome(dict(doc(1, "IV-4"), marked_cancelled=True))["read"]
        merged = engine.combine(haiku, opus, rules.voucher_problems(haiku, 1))
        self.assertIsNot(merged, opus)  # 按字段合并的那条路
        self.assertEqual(merged["documents"][0]["total"], "107.00")
        self.assertIs(merged["documents"][0]["marked_cancelled"], True)


if __name__ == "__main__":
    unittest.main()
