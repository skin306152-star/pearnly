"""LINE 等结果的叫醒用例共用（不是流程，不登记）：真站点真库里，用第二条数据库连接把「结论落库」摆到等待登记的前后各个时刻（D-198）。

- ``before``：发三个点那几百毫秒里结论已提交——落库时还没人在等，叫不醒；要靠登记之后再看一眼。
- ``between``：结论已写、叫醒看过一眼（没人在等）、还没提交，这时登记等待并再看一眼——看到的还是旧的；要靠提交之后才叫醒。
- ``after``：登记好了结论才写（对照）。

计时线程换成不走的：人能收到的只有真结果，收不到就等于真机上干等到第 55 秒。LINE 的回复截下，不出网；叫醒排的短任务照真的那样另起一条连接跑。
"""
RACE = """
import threading
from unittest import mock
from pearnly_core.line_ui import receipt as line_receipt
line_receipt.Timer = lambda seconds, function: type("T", (), {"daemon": True, "start": lambda self: None})()
SITE = frappe.local.site
frappe.local.lang = "zh"
replies, jobs, broken = [], [], []
def second(run):
    def body():
        frappe.init(site=SITE, sites_path=".")
        frappe.connect()
        try:
            run()
        except Exception:
            broken.append(frappe.get_traceback()[-900:])
        finally:
            frappe.destroy()
    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    return thread
def enqueue(method, **kwargs):
    for key in ("queue", "job_id", "deduplicate", "timeout"):
        kwargs.pop(key, None)
    wanted = str(method).startswith("pearnly_core.line_ui.receipt.") or str(method).endswith("line_collection.notify")
    job = lambda: jobs.append((method, kwargs)) if wanted else None
    frappe.db.after_commit.add(job) if kwargs.pop("enqueue_after_commit", False) else job()
grab = lambda messages: replies.append([m.get("text") or m.get("type") for m in messages or [] if isinstance(m, dict)]) or True
def race(when, wait, land):
    del replies[:], jobs[:]
    # 上一轮没人取走的等待会替这一轮叫醒（真机上 70 秒后才过期）：每一轮从干净的开始
    store = line_receipt._store()
    for left in list(store.scan_iter(match=store.make_key("pearnly:line:receipt") + b"*")):
        store.delete(left)
    staged, go, threads, done = threading.Event(), threading.Event(), [], []
    def work():
        ran = list(jobs)
        del jobs[:]
        for method, kwargs in ran:
            thread = second(lambda: (frappe.get_attr(method)(**kwargs), frappe.db.commit()))
            thread.join(30)
        return len(ran)
    def writer():
        try:
            land()
        finally:
            staged.set()
        if when == "between":
            go.wait(30)
        frappe.db.commit()
    def loading(*args, **kwargs):
        if when != "after" and not threads:
            threads.append(second(writer))
            if when == "before":
                threads[0].join(30)
                done.append(work())  # 短任务也抢在登记之前跑完
            else:
                staged.wait(30)
        return True
    with mock.patch("pearnly_core.line.start_loading", side_effect=loading), mock.patch("frappe.enqueue", side_effect=enqueue), \\
            mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: grab(messages)), \\
            mock.patch("pearnly_core.line.reply_or_push", side_effect=lambda to, messages, token="", **kw: grab(messages)), \\
            mock.patch("pearnly_core.line.push", side_effect=lambda to, messages, **kw: grab(messages)):
        wait()
        frappe.db.commit()
        go.set()
        if when == "after":
            threads.append(second(writer))
        threads[0].join(30)
        done.append(work())
    return {"when": when, "replies": list(replies), "jobs": sum(done)}
"""
TIMES = ("before", "between", "after")


def told_once(rows, wrong=()):
    """每个时刻都当场回了一次、只一次，而且不是「录入中」那句兜底。"""
    return bool(rows) and all(len(row["replies"]) == 1 and row["replies"][0] and row["replies"][0][0] not in wrong for row in rows)
