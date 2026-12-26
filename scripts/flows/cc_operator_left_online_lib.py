"""两条「代录排着时那台电脑离线了」流程的共用片段（ERP `cc_operator_computer_gone.py`、Cowork `cowork_operator_computer_gone.py`，D-43）。

造数据时那台电脑刚报到过一会儿、还算在线；页面开着不动，过一阵它满 3 分钟没报到，服务端说的话变了、编号没变：状态行要自己从
「等电脑空闲」变成「等待电脑 · 名称」，和重新打开看到的一样。
"""
from __future__ import annotations

from cc_lib import JS

LEFT = 90  # 秒：备完数据后还算在线多久（在线窗口 180 秒，先把最近报到拨到 180 - LEFT 秒前）。要容得下打开页面、读到第一眼；
# 原来 40 秒，GitHub 上慢的那份机器一格走了 46.9 秒，没打开完就离线了（12-25）
GONE_WAIT = LEFT + 40  # 秒：第二步最多等状态行自己变多久，比 LEFT 多出页面下一次读到的时间
LINE = ("const line=()=>[...document.querySelectorAll('.aui-thread-root *')].filter(e=>!e.children.length||e.children.length<4)"
        ".map(e=>e.textContent.trim()).filter(t=>/0\\/1/.test(t)).sort((a,b)=>a.length-b.length)[0]||'';")


def steps(name):
    named = "const NAME=" + repr(name) + ";" + LINE
    return [
        {"name": "还在线", "shot": True, "file": "1-online", "js": JS + named + "await until(()=>line(),160); return {line: line()};"},
        {"name": "满三分钟没报到", "shot": True, "file": "2-gone", "js": JS + named +
         f"for(let i=0;i<{GONE_WAIT}&&!line().includes(NAME);i++) await sleep(1000); " + "return {line: line()};"},
    ]


def judge(name, results):
    seen = {r.get("step"): r.get("value") or {} for r in results}
    first, gone = seen.get("还在线") or {}, seen.get("满三分钟没报到") or {}
    return [{"case": "打开时那台还在线：状态行有张数、不写在等哪台", "seen": first, "ok": bool(first.get("line")) and name not in first["line"]},
            {"case": "没有刷新：满三分钟没报到后状态行自己写出在等哪台电脑", "seen": gone, "ok": name in (gone.get("line") or "")}]
