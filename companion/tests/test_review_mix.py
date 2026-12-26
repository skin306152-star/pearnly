"""第三批集成窗口审混单认行修正时压的随机单（12-26）：两件货，调整 / 盘点 / 领用混着增减，各补录 3 次。每一步断言：凭证存货与总货值
的差没有变，每张凭证借贷平，没有 0.00 行。默认每种计价 6 组；``MIX_SEEDS=40`` 放大。"""
import os, random, pytest
from companion import stock_recost
from test_count_loss_in_window import CODE, acct, book   # noqa: F401
from test_stock_location import INVENTORY_ACC
from test_review_8d1 import other,_open_book,_do,_write,_entry,_line,_rows
from test_dbf_stock import COGS_ACC, OFFSET_ACC as AP
from test_stock_location import _sell,_sale,_item
def nums(book):
    t=0; V={}
    for r in _rows(book,"GLJNLIT"):
        m=float(r["AMOUNT"] or 0)*(1 if str(r["TRNTYP"]).strip()=="0" else -1); v=str(r["VOUCHER"]).strip(); V[v]=round(V.get(v,0)+m,2)
        assert float(r["AMOUNT"] or 0)>0,r
        if str(r["ACCNUM"]).strip()==INVENTORY_ACC: t+=m
    return round(t,2), round(sum(r["TOTVAL"] for r in _rows(book,"STMAS") if r["STKCOD"].strip() in(CODE,"ZZ02")),2), [v for v,x in V.items() if x]
@pytest.mark.parametrize("m",["A","F"])
@pytest.mark.parametrize("s",range(int(os.environ.get("MIX_SEEDS") or 6)))
def test_random_mixed(book,m,s):
    R=random.Random(s); _open_book(book,m,False); other(book); hist=[]; stats=[0,0]
    if m=="F":
        pass
    def put(day,late=False):
        k=R.random(); q=lambda:R.randint(1,6); c=lambda:R.choice([CODE,"ZZ02"]); u=lambda:str(R.choice([30,50,100,333,400]))
        if k<.4: ls=[_line(CODE,q(),unit_cost=u()),_line("ZZ02",q(),unit_cost=u())]; dt,a="JU",AP
        elif k<.75: ls=[_line(CODE,R.choice([-1,1])*q()),_line("ZZ02",R.choice([-1,1])*q())]; ls=[_line(x["code"] if "code" in x else CODE,1) if False else x for x in ls]; dt,a=R.choice([("JU",COGS_ACC),("JU",AP),("TK","")])
        else: ls=[_line(CODE,q()),_line("ZZ02",q())]; dt,a="OU",COGS_ACC
        r=_write(book,_entry(dt,ls,docdate_be=day,**({"account":a} if a else {}))); hist.append((day,dt,a,r.ok,str(r.error)[:80])); return r
    assert _write(book,_entry("JU",[_line(CODE,20,unit_cost="100"),_line("ZZ02",20,unit_cost="70")],docdate_be="691201",account=AP)).ok
    for d in range(4,14): put(f"6912{d:02d}")
    a=nums(book)
    for _ in range(3):
        b0=nums(book); r=put(f"6912{R.randint(2,12):02d}",True); b=nums(book)
        if r.ok:
            left=stock_recost.NOTE_LEFT in (r.notes or {}); stats[left]+=1
            assert not b[2] and abs((b[0]-b[1])-(b0[0]-b0[1]))<.03,(s,b0,b,left,hist[-3:],r.notes)
    print("\nCASE",m,s,"重算",stats[0],"提示",stats[1],a)
