# -*- coding: utf-8 -*-
"""代录现购 / 现销用哪种付款方式（载荷 30，12-24）：开录前按账套重新认、存完读账套核对。样子照 12-24 手工录的原生单 HP0000093（转账、挂户头）、
HS0000015（转账、没挂户头）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from companion.express_operator import book as B
from companion.express_operator import payment
from companion.express_operator.draft import Draft, Line, from_payload
from test_pay_method import BANK, CASH, OTHER, _bought, _sold, _way, book  # noqa: F401
from test_stock_location import acct  # noqa: F401


def _paid(kind, prefix="", bank=""):
    return Draft(doc_id="D1", doc_type=kind, date="2026-12-24", party_code="V001", ref_no="A-1", lines=[Line(item_code="TK1", qty="1", unit_price="100")],
                 pay_prefix=prefix, pay_bank=bank)


def _rows(draft, *, cash=0, other=None, lines=None, banked=(), docnum="HP0000093"):
    """一张存完的单在账套里的样子；``lines`` 方式行 [(编号, 金额)]，``banked`` 银行流水 [(户头, 金额)]。"""
    total = draft.totals()["total"]
    other = total - cash if other is None else other
    purchase = draft.doc_type == "HP"
    names = ("CSHPAY", "CHQPAY", "PAYAMT") if purchase else ("CSHRCV", "CHQRCV", "RCVAMT")
    head = {"DOCNUM": docnum, "NETAMT": total, names[0]: cash, names[1]: other, "CHQPAS": other}
    lines = [(f"TN{docnum}", total)] if lines is None else lines
    return head, {"APRCPCQ" if purchase else "ARRCPCQ": [{"RCPNUM": docnum, "CHQNUM": number, names[2]: amount} for number, amount in lines],
                  "BKTRN": [{"VOUCHER": docnum, "BNKACC": bank, "NETAMT": amount} for bank, amount in banked], "GLJNLIT": []}


@pytest.mark.parametrize("kind", ["HP", "HS"])
def test_a_document_paid_by_the_chosen_method_is_right(kind):
    draft = _paid(kind, "TN", "BB")
    total = draft.totals()["total"]
    head, rows = _rows(draft, banked=[("BB", total)])
    assert payment.problems(draft, head, rows) == []
    plain = _paid(kind, "TN")  # 没挂户头：不该有银行流水
    assert payment.problems(plain, *_rows(plain)) == []


@pytest.mark.parametrize("kind", ["HP", "HS"])
def test_what_is_wrong_is_named(kind):
    draft = _paid(kind, "TN", "BB")
    total = draft.totals()["total"]
    good = [("BB", total)]
    for made, names in (({"cash": total, "lines": [], "banked": []}, {"CSHPAY", "CSHRCV", "CHQPAY", "CHQRCV", "CHQPAS", "method", "bank"}),  # 存成了付现金
                        ({"lines": [("SA1", total)], "banked": good}, {"method"}),                                                        # 选错了方式
                        ({"lines": [("TNHP0000093", total)] * 2, "banked": good}, {"method"}), ({"lines": [("TNXHP0000093"[:12], total)], "banked": good}, {"method"}),
                        ({"lines": [("TNHP0000093", 1)], "banked": good}, {"method"}),
                        ({"banked": [("KB", total)]}, {"bank"}), ({"banked": []}, {"bank"})):
        found = {name for name, _want, _got in payment.problems(draft, *_rows(draft, **made))}
        assert found and found <= names, (made, found)


def test_cash_documents_are_not_looked_at():
    draft = _paid("HP")
    head, rows = _rows(draft, cash=draft.totals()["total"], lines=[])
    assert payment.problems(draft, head, rows) == [] and payment.tables(draft, B.DOC_TABLES) == B.DOC_TABLES
    assert set(payment.tables(_paid("HP", "TN"), B.DOC_TABLES)) == {*B.DOC_TABLES, "APRCPCQ", "ARRCPCQ", "BKTRN", "GLJNLIT"}
    # 选了付款方式、要看的表没读到：不能说对（D-265；以前当成没问题，付款方式记错也查不出来），也不说成「记的是付现金」
    paid = _paid("HP", "TN")
    assert payment.problems(paid, head, {}) == [("unread", "APRCPCQ, BKTRN, GLJNLIT", "")]
    good, rows = _rows(paid)
    assert payment.problems(paid, good, rows) == []
    for name in ("APRCPCQ", "BKTRN", "GLJNLIT"):
        assert payment.problems(paid, good, {key: value for key, value in rows.items() if key != name}) == [("unread", name, "")]
    assert not payment.recorded_as_cash(paid, head, {})


def test_a_document_saved_as_cash_is_not_finished():
    """存成付现金、方式还没改过去：不算录完，缺的一项报 ``payment``，不重录第二张。"""
    draft = _paid("HP", "TN")
    head, rows = _rows(draft, cash=draft.totals()["total"], lines=[])
    head.update({"SUPCOD": draft.party_code, "DOCDAT": draft.day, "REFNUM": draft.ref_no, "DOCSTAT": "N"})
    rows["APTRN"] = [head]
    found = B.find_saved(draft, rows)
    assert found["docnum"] == "" and found["partial"] == [{"docnum": "HP0000093", "missing": [B.GAP_PAYMENT], "cash": True}]
    head.update(CSHPAY=0)  # 改了一半：不说成「记的是付现金」
    assert B.find_saved(draft, rows)["partial"] == [{"docnum": "HP0000093", "missing": [B.GAP_PAYMENT]}]
    head.update(CSHPAY=0, CHQPAY=head["NETAMT"], CHQPAS=head["NETAMT"])
    rows["APRCPCQ"] = [{"RCPNUM": "HP0000093", "CHQNUM": "TNHP0000093", "PAYAMT": head["NETAMT"]}]
    assert B.find_saved(draft, rows)["docnum"] == "HP0000093"  # 人改完了：认得出已录成


def test_the_method_is_checked_against_the_book_before_anything_is_opened(book):  # noqa: F811
    for prefix, account, bank, seq in (("TN", BANK, "BB", "03"), ("TA", OTHER, "", "04")):
        payload, refused = payment.settle(book, _bought(**_way(prefix, account)))
        draft = from_payload("D1", payload)
        assert refused is None and (draft.pay_prefix, draft.pay_bank, draft.pay_seq) == (prefix, bank, seq)
    _payload, refused = payment.settle(book, _bought(**_way("TN", OTHER)))
    assert refused[0] == "ACCOUNT_NOT_POSTABLE" and "its account is now" in refused[1]
    plain = _bought()
    assert payment.settle(book, plain) == (plain, None) and from_payload("D1", plain).pay_prefix == ""


def test_a_bank_account_method_of_a_kind_not_walked_through_is_refused_before_anything_is_opened(book, monkeypatch):  # noqa: F811
    """挂银行户头的方式多写一行银行流水：配方 ``banked`` 里没有的单种不开 Express、不录；有的照录（现购、现销 12-27 起都开）。"""
    from companion.express_operator import recipe as R

    payload = _sold(**_way("TR", BANK))
    assert payment.settle(book, payload)[1] is None
    page = R.load().payment_page
    monkeypatch.setitem(page, "banked", frozenset({"HP"}))
    monkeypatch.setattr(R, "load", lambda _page=page: type("Recipe", (), {"payment_page": _page}))
    same, refused = payment.settle(book, payload)
    assert same is payload and refused[0] == "OPERATOR_UNSUPPORTED" and "bank account" in refused[1]
    for given in (_sold(**_way("CQ", OTHER)), _bought(**_way("TN", BANK))):
        assert payment.settle(book, given)[1] is None


def test_the_takeover_may_not_touch_the_payment_tab():
    from companion.express_operator.engine import Engine

    for text in ("F7", "f7", "ctrl+F7", "Alt+A", "alt a"):
        assert payment.is_payment_key(text), text
        with pytest.raises(ValueError, match="payment tab"):
            Engine.member(_Quiet(), "key", {"text": text})
    for text in ("F8", "Return", "Tab", "alt+s", "a", "ctrl+a", "Down"):
        assert not payment.is_payment_key(text), text


class _Quiet:
    """只看按键收不收：动作不许发出去。"""

    def _no_choice_box(self):
        pass

    def act(self, *args, **kwargs):
        raise AssertionError("the key was sent")


def test_the_recipe_and_the_fixed_steps_do_not_use_those_keys():
    from pathlib import Path

    folder = Path(payment.__file__).parent
    for path in [*folder.glob("*.py"), *(folder / "recipes").glob("*.json")]:
        if path.name not in ("payment.py", "payment_page.py"):
            text = path.read_text(encoding="utf-8")
            assert "{F7}" not in text and "%a" not in text and "alt+a" not in text.lower(), path.name


def test_a_sequence_number_two_methods_share_is_refused(book):  # noqa: F811
    """真账套里 DOCCOD 有重复的：名单里敲它停不准，不开 Express。"""
    from account_rules_fixture import seed

    seed(book, "ISRUN", [{"DOCTYP": "ZP", "DOCCOD": "03", "PREFIX": "ZX", "ACCNUM01": OTHER}])
    payload = _bought(**_way("TN", BANK))
    same, refused = payment.settle(book, payload)
    assert same is payload and refused[0] == "OPERATOR_UNSUPPORTED" and "sequence number" in refused[1]


def test_the_journal_has_to_follow_the_method_and_balance():
    draft = _paid("HP", "TN")
    draft.pay_account = BANK
    total = draft.totals()["total"]
    head, rows = _rows(draft)

    def lines(*given):
        rows["GLJNLIT"] = [{"VOUCHER": "HP0000093", "ACCNUM": account, "TRNTYP": side, "AMOUNT": amount} for account, side, amount in given]
        return [name for name, _want, _got in payment.problems(draft, head, rows)]

    goods = ("5101", "0", total)
    assert lines(goods, (BANK, "1", total)) == []
    assert lines(goods, (OTHER, "1", total)) == ["journal"]                                       # 还贷现金
    assert lines(goods, (OTHER, "1", total), (BANK, "1", total)) == ["journal_balance"]           # 新行记上了、旧行没删


def test_a_method_on_the_cash_account_itself_is_told_apart_by_the_header(book):  # noqa: F811
    """方式的科目就是账套现金科目（97 本真账套里 86 本有）：凭证两种记法一样，刚存成付现金时已经在它上面，不能当成改了一半。"""
    from account_rules_fixture import seed

    seed(book, "ISRUN", [{"DOCTYP": "ZP", "DOCCOD": "09", "PREFIX": "C1", "ACCNUM01": CASH}])
    for prefix, account, same in (("C1", CASH, True), ("TN", BANK, False)):
        payload, refused = payment.settle(book, _bought(**_way(prefix, account)))
        assert refused is None and from_payload("D1", payload).pay_is_cash is same
    draft = _paid("HP", "C1")
    draft.pay_account, draft.pay_is_cash = CASH, True
    total = draft.totals()["total"]
    journal = [{"VOUCHER": "HP0000093", "ACCNUM": account, "TRNTYP": side, "AMOUNT": total} for account, side in (("5101", "0"), (CASH, "1"))]
    head, rows = _rows(draft, cash=total, lines=[])
    rows["GLJNLIT"] = journal
    assert payment.recorded_as_cash(draft, head, rows) and "method" in [name for name, _want, _got in payment.problems(draft, head, rows)]
    head, rows = _rows(draft, lines=[("C1HP0000093", total)])
    rows["GLJNLIT"] = journal
    assert payment.problems(draft, head, rows) == [] and not payment.recorded_as_cash(draft, head, rows)


def test_a_book_without_the_newer_columns_is_not_judged_wrong():
    draft = _paid("HP", "TN")
    head, rows = _rows(draft)
    head.pop("CHQPAS")
    assert payment.problems(draft, head, rows) == []
    cash, none = _rows(draft, cash=draft.totals()["total"], lines=[])
    cash.pop("CHQPAS")
    assert payment.recorded_as_cash(draft, cash, none)


def test_a_payment_table_another_program_holds_does_not_stop_other_documents(monkeypatch, tmp_path):
    from companion import dbf_schema as S

    for name in ("APTRN", "BKTRN"):
        (tmp_path / f"{name}.DBF").write_bytes(b"\x03" + bytes(3) + (5).to_bytes(4, "little") + bytes(24))
    real = S.open_raw
    monkeypatch.setattr(S, "open_raw", lambda path, *a, **k: (_ for _ in ()).throw(PermissionError()) if "BKTRN" in str(path) else real(path, *a, **k))
    reader = B.DbfBook(tmp_path)
    assert reader.counts() == {"APTRN": 5}
    monkeypatch.setattr(S, "open_raw", lambda path, *a, **k: (_ for _ in ()).throw(PermissionError()))
    with pytest.raises(PermissionError):
        reader.counts()
    seen = []
    monkeypatch.setattr(B.DbfBook, "rows_since", lambda self, since, tables=(): seen.append(set(tables)) or {})
    B.state_of(_paid("HP"), reader, {})
    B.state_of(_paid("HP", "TN"), reader, {})
    assert "BKTRN" not in seen[0] and {"BKTRN", "APRCPCQ"} <= seen[1]


EVERY = ("APTRN", "ARTRN", "STCRD", "ISVAT", "GLJNL", "APRCPCQ", "ARRCPCQ", "BKTRN", "GLJNLIT")


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    """九张表各 5 行；``ledger.held`` 里的表打不开（``ledger.until`` 次等待之后放开）；``ledger.waits`` 等过几秒，``ledger.read`` 读了哪些行。"""
    import types

    import dbf

    from companion import dbf_schema as S

    for name in EVERY:
        table = dbf.Table(str(tmp_path / f"{name}.DBF"), "DOCNUM C(15)", codepage="cp874", dbf_type="vfp")
        table.open(dbf.READ_WRITE)
        for row in range(5):
            table.append((f"{name}{row}",))
        table.close()
    made = types.SimpleNamespace(held=set(), until=None, waits=[], read=[])

    def sleep(seconds):
        made.waits.append(seconds)
        if made.until is not None and len(made.waits) >= made.until:
            made.held.clear()

    real, tail = S.open_raw, B.DbfBook._tail
    monkeypatch.setattr(S, "open_raw", lambda path, *a, **k: (_ for _ in ()).throw(PermissionError(13, "held")) if Path(path).stem in made.held else real(path, *a, **k))
    monkeypatch.setattr(B.DbfBook, "_tail", lambda self, name, start: made.read.append((name, start)) or tail(self, name, start))
    made.book = B.DbfBook(tmp_path, sleep=sleep)
    return made


@pytest.mark.parametrize("table", ["GLJNLIT", "APRCPCQ", "BKTRN", "APTRN", "GLJNL"])
def test_a_table_held_at_the_start_is_waited_for_and_counted(ledger, table):
    # D-265：开录前那一刻恰好打不开，以前付款方式的几张不报、少记，存完从头整读；别的表直接停下交人
    ledger.held, ledger.until = {table}, 2
    counts = B.opening_counts(ledger.book, _paid("HP", "TN"))
    assert counts == dict.fromkeys(EVERY, 5) and ledger.waits == [3.0, 10.0]


@pytest.mark.parametrize("table", ["GLJNLIT", "APTRN"])
def test_a_table_that_stays_held_means_the_document_is_not_started(ledger, table):
    from companion.account_write_lock import Busy

    ledger.held = {table}
    with pytest.raises(Busy) as caught:
        B.opening_counts(ledger.book, _paid("HP", "TN"))
    assert ledger.waits == [3.0, 10.0] and caught.value.express_open


def test_a_ledger_that_cannot_be_reached_is_not_said_to_be_open_in_express(ledger, monkeypatch):
    from companion.account_write_lock import Busy

    monkeypatch.setattr(B.DbfBook, "counts", lambda self, tables=(): (_ for _ in ()).throw(FileNotFoundError(2, "gone")))
    with pytest.raises(Busy) as caught:
        B.opening_counts(ledger.book, _paid("HP"))
    assert not caught.value.express_open


@pytest.mark.parametrize("opened, code", [(True, "ACCOUNT_BUSY_LOCKED"), (False, "ACCOUNT_SET_UNREACHABLE")])
def test_waiting_is_reported_with_a_code_the_server_rests_on(opened, code):
    # 别的码服务端不歇、不计次：同一张约一秒多就再派来，一直占着写账线（ack_rules.REST_CODES）
    import types

    from companion import worker

    sent = []
    qc = types.SimpleNamespace(ack_failure=lambda *a, **k: sent.append(k))
    task = types.SimpleNamespace(id="t1", payload={}, invoice_no="")
    result = {"status": "waiting", "reason": "account_busy", "express_open": opened, "unreachable": not opened, "meta": {"batch": "b1"}}
    assert worker._ack_operator(types.SimpleNamespace(ui_lang="th"), qc, task, result, {"operator": {"batch": "b1"}}) == "waiting_lock"
    assert [(k["error_code"], k["outcome"]) for k in sent] == [(code, "waiting_lock")]


def test_a_payment_table_held_does_not_hold_a_document_that_never_reads_it(ledger):
    ledger.held = {"GLJNLIT"}
    counts = B.opening_counts(ledger.book, _paid("HP"))
    assert "GLJNLIT" not in counts and counts["APTRN"] == 5 and ledger.waits == []


def test_rows_after_an_unknown_start_are_never_read_from_the_first_one(ledger):
    paid = _paid("HP", "TN")
    since = {name: 3 for name in EVERY if name != "GLJNLIT"}
    with pytest.raises(B.Uncounted):
        B.state_of(paid, ledger.book, since)
    assert ledger.read == []
    B.state_of(paid, ledger.book, {**since, "GLJNLIT": 3})
    assert {start for _name, start in ledger.read} == {3} and {name for name, _start in ledger.read} == set(EVERY)
    ledger.read.clear()
    B.state_of(_paid("HP"), ledger.book, since)   # 没选付款方式的不看它，少了也照读
    assert "GLJNLIT" not in {name for name, _start in ledger.read}
    assert len(ledger.book.rows_since({}, ["APTRN"])["APTRN"]) == 5   # 有意从头读的（预检看整张主档）照旧


LEFT_BEHIND = "HP0000106"   # 12-26 真机那张的单号：代录由 Express 自己编号


def _left(account, *, head="C", line=False, number="TNHP0000106"):
    """直写一张挂户头的现购，单号换成 Express 编的，再改成在 Express 里作废后的样子：``line`` 方式行还在不在，``number`` 流水行的编号。"""
    import dbf

    from companion import dbf_schema as S
    from test_stock_location import _buy

    written = _buy(account, _bought(**_way("TN", BANK)))
    assert written.ok, written.error
    for name, key, change in (("APTRN", "DOCNUM", {"DOCSTAT": head}), ("BKTRN", "VOUCHER", {"CHQNUM": number}), ("APRCPCQ", "RCPNUM", {} if line else None)):
        table = dbf.Table(str(account / f"{name}.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        for row in S.live_rows(table):
            if str(row[key] or "").strip() == written.docnum:
                dbf.write(row, **{key: LEFT_BEHIND, **(change or {})})
                if change is None:
                    dbf.delete(row)
        table.close()
    return LEFT_BEHIND


def _bank(account, docnum):
    import dbf

    from companion import dbf_schema as S

    table = dbf.Table(str(account / "BKTRN.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return [(dbf.is_deleted(row), str(row["CHQNUM"]).strip(), float(row["AMOUNT"])) for row in table if str(row["VOUCHER"] or "").strip() == docnum]
    finally:
        table.close()


def test_the_bank_line_left_by_a_half_saved_document_voided_in_express_is_taken_off_as_express_does(book):  # noqa: F811
    docnum = _left(book)
    (gone, number, amount), = _bank(book, docnum)
    assert not gone
    assert payment.clear_left_bank_line(B.DbfBook(book), "HP", docnum)
    assert _bank(book, docnum) == [(True, "*" + number[1:], amount)]          # 真机 HP0000099、HP0000105 作废后的样子
    assert not payment.clear_left_bank_line(B.DbfBook(book), "HP", docnum)    # 再来一次没有可收的


@pytest.mark.parametrize("left", [{"head": "N"}, {"line": True}, {"number": "TNHP9999999"}], ids=["still in effect", "method line kept", "another number"])
def test_a_bank_line_that_is_not_surely_left_over_is_not_touched(book, left):  # noqa: F811
    docnum = _left(book, **left)
    before = _bank(book, docnum)
    assert not payment.clear_left_bank_line(B.DbfBook(book), "HP", docnum) and _bank(book, docnum) == before
