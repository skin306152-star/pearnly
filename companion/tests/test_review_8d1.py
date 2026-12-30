import pytest
from test_count_loss_in_window import *   # noqa
from test_count_loss_in_window import _open_book,_do,_write,_entry,_line,_rows
from test_dbf_stock import COGS_ACC, OFFSET_ACC as AP
def st(book): return [(r["STKCOD"].strip(),r["ACCCOD"].strip(),r["TOTBAL"]) for r in _rows(book,"STMAS")]
def other(book):
    """第二件货：照第一件复制一条主档与分仓。"""
    import dbf; from companion import dbf_schema as S
    for t in ("STMAS","STLOC"):
        tb=dbf.Table(str(book/f"{t}.DBF"),codepage=S.CODEPAGE); tb.open(dbf.READ_WRITE)
        src=next(r for r in tb if (r["STKCOD"] or "").strip()==CODE and not dbf.is_deleted(r)); d={n:src[n] for n in tb.field_names}; d["STKCOD"]="ZZ02"; tb.append(d); tb.close()
@pytest.mark.parametrize("dt,acc",[("TK",""),("JU",COGS_ACC),("JU",AP)])
@pytest.mark.parametrize("gain",[300,100,50])
def test_mixed(book,dt,acc,gain):
    _open_book(book,"A",False); other(book); _do(book,IN,"691201",10,1000)
    r=_write(book,_entry(dt,[_line("ZZ02",1,unit_cost=str(gain)),_line(CODE,-1)],docdate_be="691207",**({"account":acc} if acc else {}))); assert r.ok,r.error
    g=lambda:sorted((str(x["ACCNUM"]).strip(),str(x["TRNTYP"]).strip(),float(x["AMOUNT"])) for x in _rows(book,"GLJNLIT",VOUCHER=r.docnum))
    a=g(); late=_do(book,IN,"691203",10,4000); b=g()
    inv=lambda L:round(sum(m if s=="0" else -m for c,s,m in L if c==INVENTORY_ACC),2); bal=round(sum(m if s=="0" else -m for _c,s,m in b),2)
    if dt=="TK": gain=next(x for x in _rows(book,"STCRD",DOCNUM=r.docnum) if x["STKCOD"].strip()=="ZZ02")["XTRNVAL"]   # 盘盈手填的单价不认（12-30 用户同意），照最近进价
    cost=abs([x for x in _rows(book,"STCRD",DOCNUM=r.docnum) if x["STKCOD"].strip()==CODE][0]["XTRNVAL"])
    print("\nCASE",dt,acc,gain,"前",a,"后",b,"盘亏成本",cost,"提示" if stock_recost.NOTE_LEFT in (late.notes or {}) else "")
    assert bal==0 and inv(b)==gain-cost and all(m for *_x,m in b)
