"""两条「代录排着时那台电脑离线了」流程的共用片段（ERP `cc_operator_computer_gone.py`、Cowork `cowork_operator_computer_gone.py`，D-43）。

造数据时那台电脑刚报到过、算在线；页面开着不动，等它满 3 分钟没报到，服务端说的话变了、编号没变：状态行要自己从「等电脑空闲」
变成「等待电脑 · 名称」，和重新打开看到的一样。

不靠掐时间（12-26）：页面读到第一眼以后改会话标题告诉脚本，脚本才把最近报到拨到快满 3 分钟（:func:`watch`）。原来造数据时就拨好、
只留 40 秒，GitHub 上慢的那份机器打开一格走了 46.9 秒，还没打开就离线了；留得长又会让页面安静超过 60 秒，被页面自己的卡住监视回传。
"""
from __future__ import annotations

import json
import threading

from cc_lib import JS

LEFT = 5  # 秒：页面读到第一眼以后还算在线多久（在线窗口 180 秒，拨到 180 - LEFT 秒前）
SEEN = "flow-seen-online"
WATCH: dict = {}
TITLE_OF = """
print(json.dumps({{"title": frappe.db.get_value("Pearnly Assistant Session", {{"session_id": {session!r}}}, "title")}}))
"""
LINE = ("const line=()=>[...document.querySelectorAll('.aui-thread-root *')].filter(e=>!e.children.length||e.children.length<4)"
        ".map(e=>e.textContent.trim()).filter(t=>/0\\/1/.test(t)).sort((a,b)=>a.length-b.length)[0]||'';")


def watch(lab, manifest, session, doctype, name):
    """等页面读到第一眼（会话标题变成 :data:`SEEN`），再把 ``doctype`` 这一行（那台电脑）的最近报到拨到快满 3 分钟。"""
    site, seen = manifest["site"], {"stop": threading.Event(), "aged": False}
    WATCH[session] = seen

    def run():
        try:
            while not seen["stop"].wait(1):
                if lab.python(site, TITLE_OF.format(session=session))["title"] == SEEN:
                    lab.python(site, f"""
from datetime import datetime, timedelta, timezone
frappe.db.set_value({doctype!r}, {name!r}, "last_seen_at",
                    datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=180 - {LEFT}), update_modified=False)
frappe.db.commit()
print("{{}}")
""")
                    seen["aged"] = True
                    return
        except Exception as error:  # noqa: BLE001 —— 另一条线程里的错记下来，由 verify 报
            seen["error"] = repr(error)[:400]

    seen["thread"] = threading.Thread(target=run, daemon=True)
    seen["thread"].start()


def stop(params):
    seen = WATCH.pop(params.get("session"), None)
    if seen:
        seen["stop"].set()
        seen["thread"].join(60)


def steps(name, params):
    named = "const NAME=" + repr(name) + ";" + LINE
    tell = f"await call('pearnly_core.assistant.api.rename',{{session_id:{json.dumps(params['session'])},title:{json.dumps(SEEN)}}},true); "
    return [
        {"name": "还在线", "shot": True, "file": "1-online", "js": JS + named +
         "await until(()=>line(),160); const got={line: line()}; " + tell + "return got;"},
        {"name": "满三分钟没报到", "shot": True, "file": "2-gone", "js": JS + named +
         "for(let i=0;i<80&&!line().includes(NAME);i++) await sleep(1000); return {line: line()};"},
    ]


def judge(name, results):
    seen = {r.get("step"): r.get("value") or {} for r in results}
    first, gone = seen.get("还在线") or {}, seen.get("满三分钟没报到") or {}
    return [{"case": "打开时那台还在线：状态行有张数、不写在等哪台", "seen": first, "ok": bool(first.get("line")) and name not in first["line"]},
            {"case": "没有刷新：满三分钟没报到后状态行自己写出在等哪台电脑", "seen": gone, "ok": name in (gone.get("line") or "")}]


def verify(params):
    seen = WATCH[params["session"]]
    seen["thread"].join(60)
    seen["stop"].set()
    return [{"case": "脚本：页面读到第一眼以后才拨的时间", "seen": {"aged": seen["aged"], "error": seen.get("error")},
             "ok": seen["aged"] and not seen.get("error")}]
