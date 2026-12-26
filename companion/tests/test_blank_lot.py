import test_sample_jy as T, pytest
from test_dbf_stock import book, _set_row  # noqa
from test_stock_location import acct  # noqa
@pytest.mark.parametrize("old", ["", "-", "B/F"])
@pytest.mark.parametrize("kind", ["IV", "OU"])
@pytest.mark.parametrize("bp", [False, True])
def test_old_rows(book, old, kind, bp):
    T._open_book(book, "F", bp); d = T._so(book, "691205", 8) if kind == "IV" else T._write(book, T._entry("OU", [T._line(T.CODE, 8)], docdate_be="691205")).docnum
    print("\n@@ 写的批号", kind, repr(T._rows(book, "STCRD", DOCNUM=d)[0]["MLOTNUM"].strip())); _set_row(book, "STCRD", "DOCNUM", d, MLOTNUM=old)
    T._in(book, "691210", 10, 2000.0); assert T._card(book, d)[0] == 1600.0 and T._master(book) == (2.0, 400.0, 2.0, 400.0)
