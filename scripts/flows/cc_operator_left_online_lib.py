"""两条「代录排着时那台电脑离线了」流程的共用片段（ERP `cc_operator_computer_gone.py`、Cowork `cowork_operator_computer_gone.py`，D-43）。

造数据时那台电脑刚报到过一会儿、还算在线；页面开着不动，过一阵它满 3 分钟没报到，服务端说的话变了、编号没变：状态行要自己从
「等电脑空闲」变成「等待电脑 · 名称」，和重新打开看到的一样。
"""
from __future__ import annotations

from cc_lib import JS

LEFT = 40  # 秒：打开页面后还算在线多久（在线窗口 180 秒，先把最近报到拨到 180 - LEFT 秒前）
LINE = ("const line=()=>[...document.querySelectorAll('.aui-thread-root *')].filter(e=>!e.children.length||e.children.length<4)"
        ".map(e=>e.textContent.trim()).filter(t=>/0\\/1/.test(t)).sort((a,b)=>a.length-b.length)[0]||'';")


def steps(name):
    named = "const NAME=" + repr(name) + ";" + LINE
    return [
        {"name": "还在线", "shot": True, "file": "1-online", "js": JS + named + "await until(()=>line(),160); return {line: line()};"},
        {"name": "满三分钟没报到", "shot": True, "file": "2-gone", "js": JS + named +
         "for(let i=0;i<80&&!line().includes(NAME);i++) await sleep(1000); return {line: line()};"},
    ]


def judge(name, results):
    seen = {r.get("step"): r.get("value") or {} for r in results}
    first, gone = seen.get("还在线") or {}, seen.get("满三分钟没报到") or {}
    return [{"case": "打开时那台还在线：状态行有张数、不写在等哪台", "seen": first, "ok": bool(first.get("line")) and name not in first["line"]},
            {"case": "没有刷新：满三分钟没报到后状态行自己写出在等哪台电脑", "seen": gone, "ok": name in (gone.get("line") or "")}]
