"""第三批集成窗口审调拨重算时压的随机单（12-26）：分仓计价、两个仓、两件货，期初后 9 天混着入库、出库、调拨，再补录 3 张入库或
调拨，部分补录的入库再作废。每一步断言：凭证存货 = 总货值，各仓货值、数量相加 = 主档，调出调入两行货值相等；作废后库存卡逐行
回到补录前。先进先出的期初用小批次（批太大一次重算都不会触发）。默认每种计价 6 组；``TR_SEEDS=35`` 放大。"""
import os, random, pytest
from account_rules_fixture import seed
from companion import stock_recost
from test_transfer_recost import CODE, acct, book   # noqa: F401
from test_transfer_recost import _open_book,_chain,_rows,_write,_entry,_line,_move,_transfer,_moved_line,_stloc
from test_stock_location import INVENTORY_ACC
from test_dbf_stock import COGS_ACC, OFFSET_ACC as AP
def setup(book,m):
    import dbf; from companion import dbf_schema as S
    _open_book(book,m,True); seed(book,"ISRUN",[{"DOCTYP":"RL","PREFIX":"RL","DOCNUM":"0000001","JNLTYP":""}])
    if _stloc(book,CODE,"02") is None: seed(book,"STLOC",[{"STKCOD":CODE,"LOCCOD":"02"}])
    _chain(book,CODE,"02",MLOTNUM="",MREMBAL=0.0,MREMVAL=0.0,LOCVAL=0.0,LOCBAL=0.0,BEGBAL=0.0,BEGVAL=0.0)
    for t in ("STMAS","STLOC"):
        tb=dbf.Table(str(book/f"{t}.DBF"),codepage=S.CODEPAGE); tb.open(dbf.READ_WRITE)
        for d in [{n:r[n] for n in tb.field_names} for r in tb if (r["STKCOD"] or "").strip()==CODE and not dbf.is_deleted(r)]: d["STKCOD"]="ZZ02"; tb.append(d)
        tb.close()
def nums(book):
    gl=0
    for r in _rows(book,"GLJNLIT"):
        if str(r["ACCNUM"]).strip()==INVENTORY_ACC: gl+=float(r["AMOUNT"] or 0)*(1 if str(r["TRNTYP"]).strip()=="0" else -1)
    out=[round(gl-sum(r["TOTVAL"] for r in _rows(book,"STMAS") if r["STKCOD"].strip() in(CODE,"ZZ02")),2)]
    for c in (CODE,"ZZ02"):
        m=_rows(book,"STMAS",STKCOD=c)[0]; L=[_stloc(book,c,x) for x in("01","02")]
        out+= [round(m["TOTVAL"]-sum(x["LOCVAL"] for x in L),2), round(m["TOTBAL"]-sum(x["LOCBAL"] for x in L),2)]
    return out
def cards(book): return sorted((r["STKCOD"].strip(),str(r["LOCCOD"]).strip(),str(r["DOCNUM"]).strip(),str(r["SEQNUM"]).strip(),round(r["XTRNVAL"],2),round(r["MREMVAL"],2),r["MREMBAL"],str(r["MLOTNUM"]).strip()) for r in _rows(book,"STCRD"))
def pairs(book):
    P={}
    for r in _rows(book,"STCRD"):
        if str(r["DOCNUM"]).startswith("RL"): P.setdefault((str(r["DOCNUM"]).strip(),str(r["SEQNUM"]).strip()),[]).append(round(abs(r["XTRNVAL"]),2))
    return [k for k,v in P.items() if len(v)==2 and abs(v[0]-v[1])>.011]
@pytest.mark.parametrize("m",["A","F"])
@pytest.mark.parametrize("s",range(int(os.environ.get("TR_SEEDS") or 6)))
def test_rand(book,m,s):
    from test_dbf_void import _void
    R=random.Random(1000+s); setup(book,m); n=[0,0,0]
    def put(day,kinds=("in","out","tr")):
        k=R.choice(kinds); loc=R.choice(["01","02"]); q=lambda:R.randint(1,4); u=lambda:str(R.choice([30,50,100,333,400]))
        if k=="tr": return k,_move(book,_transfer([_moved_line(CODE,q()),_moved_line("ZZ02",q())],docdate_be=day,**({"loccod":loc} if False else {})))
        if k=="in": return k,_write(book,_entry("JU",[_line(CODE,q()+2,unit_cost=u(),loccod=loc),_line("ZZ02",q()+2,unit_cost=u(),loccod=loc)],docdate_be=day,account=AP,loccod=loc))
        return k,_write(book,_entry("OU",[_line(CODE,q(),loccod=loc),_line("ZZ02",q(),loccod=loc)],docdate_be=day,loccod=loc))
    for l in("01","02"):
        for d,qq,uu in (("691201",25 if m=="A" else 3,100),("691202",0 if m=="A" else 4,150),("691203",0 if m=="A" else 20,310)):
            if qq: assert _write(book,_entry("JU",[_line(CODE,qq,unit_cost=str(uu),loccod=l),_line("ZZ02",qq,unit_cost=str(uu-30),loccod=l)],docdate_be=d,account=AP,loccod=l)).ok
    for d in range(4,13): k,r=put(f"6912{d:02d}"); assert r.ok,(k,r.error)
    b0=nums(book); assert max(map(abs,b0))<.03,("底子不平",b0); assert not pairs(book)
    for _ in range(3):
        c0=cards(book); k,r=put(f"6912{R.randint(2,10):02d}",("in","tr","tr")); assert r.ok,r.error
        left=stock_recost.NOTE_LEFT in (r.notes or {}); done=stock_recost.NOTE_DONE in (r.notes or {}); n[0]+=done; n[1]+=left; b=nums(book)
        assert max(map(abs,b))<.05 and (left or not pairs(book)),(k,b,left,pairs(book),r.notes)
        if k=="in" and not left and R.random()<.6:
            rows=[x for x in _rows(book,"STCRD",DOCNUM=r.docnum)]; v=_void(book,r.docnum,"JU",[{"seq":i+1,"code":x["STKCOD"].strip(),"loccod":str(x["LOCCOD"]).strip(),"qty":str(int(x["TRNQTY"]))} for i,x in enumerate(rows)])
            if v.ok: n[2]+=1; assert cards(book)==c0,[(a,b) for a,b in zip(c0,cards(book)) if a!=b][:4]; assert max(map(abs,nums(book)))<.05
    print("\nCASE",m,s,"重算",n[0],"提示",n[1],"作废还原",n[2])
