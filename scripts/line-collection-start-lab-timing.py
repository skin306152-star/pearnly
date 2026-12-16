"""实验栈计时（12-16）：点富菜单「收款」（postback ``a=col&s=start``）这一步从进道到回复发出各段多久。

在本机回归实验室 bench 容器里跑（站点须是 ``*.regression.localhost``，收款员与公司由流程 ``erp.line.collection`` 备好）：

    docker exec -i -w /home/frappe/frappe-bench/sites <栈>-bench-1 ../env/bin/python - <站点> <旧版 line.py 路径|-> < scripts/line-collection-start-lab-timing.py

走真实的道（``line_lane.store`` → ``start`` 当场排空 → ``line._dispatch_with_feedback`` → ERP 处理器 → ``line_collection.start``）。
LINE 出站（profile、三个点、回复）换成替身：每个请求按 ``LATENCY`` 秒睡一下再回 200，不出网、不发真消息。
每种情况跑 ``ROUNDS`` 遍取中位数：语言缓存冷（一小时过了）/ 热；``old`` 用第二个参数给的旧版 line.py 里的三个点与语言函数。
只建、只删自己的测试数据（LINE 号 ``Utiming…`` 的事件行、道、会话、语言缓存）。末行打印 ``RESULT {...}``。
"""
import ast
import json
import statistics
import sys
import time
import types

import frappe

SITES = "/home/frappe/frappe-bench/sites"
COLLECTOR = "collector@erp.regression"
LATENCY = 0.55  # 按 12-16 线上数据反推的 LINE 接口来回：冷点击 1.74 秒 = 问语言 0.55 + 0.6 秒计时发三个点（0.55 落地）+ 回复 0.55；热点击 0.6 秒
ROUNDS = 5
LINE_USER = "Utiming" + "0" * 26


def main(site, old_path):
    if not site.endswith(".regression.localhost"):
        raise SystemExit("lab sites only")
    frappe.init(site=site, sites_path=SITES)
    frappe.connect()
    from pearnly_core import line, line_binding, line_session
    from pearnly_core.line_lane import lane
    from pearnly_erp_portal.integrations import line_collection

    calls = []
    t0 = [0.0]

    class Response:
        status_code, text, content, headers = 200, "{}", b"{}", {}

        def __init__(self, url):
            self.url = url

        def json(self):
            return {"displayName": "timing", "language": "th"} if "profile" in self.url else {}

    def send(url, *args, **kwargs):
        start = time.perf_counter()
        time.sleep(LATENCY)
        calls.append((url.rsplit("/", 1)[-1] if "profile" not in url else "profile",
                      round(start - t0[0], 3), round(time.perf_counter() - t0[0], 3)))
        return Response(url)

    line.requests = types.SimpleNamespace(post=send, get=send, request=lambda m, url, *a, **k: send(url),
                                          RequestException=Exception, exceptions=line.requests.exceptions)
    line._headers = lambda: {"Authorization": "Bearer timing"}
    line.can_send = lambda: True
    line.mirroring = lambda: False
    line_binding.user_of = lambda uid: COLLECTOR if uid == LINE_USER else None
    real_binding_of = line_binding.binding_of
    line_binding.binding_of = lambda uid: (frappe._dict(user=COLLECTOR, line_user_id=uid, status="active")
                                           if uid == LINE_USER else real_binding_of(uid))
    queued = []
    from pearnly_core.transaction import queue

    queue.enqueue_once = lambda method, job_id, **kw: queued.append(method)

    marks = {}

    def timed(owner, name, label):
        real = getattr(owner, name)

        def wrapper(*args, **kwargs):
            start = time.perf_counter()
            try:
                return real(*args, **kwargs)
            finally:
                marks[label] = marks.get(label, 0.0) + time.perf_counter() - start
        setattr(owner, name, wrapper)

    timed(line, "user_language", "user_language")
    timed(line_collection, "_service", "service")
    timed(line_collection, "_told_first", "told_first(enter)")
    timed(line_collection, "_after_company", "after_company")
    timed(line_collection, "_ask_company", "ask_company")
    timed(line_collection, "_discard", "discard")

    new_funcs = {name: getattr(line, name) for name in ("_feedback_begin", "_feedback_settle", "user_language")}
    old_funcs = {}
    if old_path != "-":
        source = open(old_path, encoding="utf-8").read()
        tree = ast.parse(source)
        wanted = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                  and node.name in ("_feedback_begin", "_feedback_settle", "user_language")]
        namespace = dict(line.__dict__)
        exec(compile(ast.Module(body=wanted, type_ignores=[]), "line_main.py", "exec"), namespace)
        old_funcs = {node.name: namespace[node.name] for node in wanted}

    def use(funcs):
        for name, fn in funcs.items():
            setattr(line, name, fn)
        timed(line, "user_language", "user_language")

    def one(cold):
        frappe.db.delete(lane.EVENT, {"line_user_id": LINE_USER})
        frappe.db.delete(lane.LANE, {"line_user_id": LINE_USER})
        line_session.clear_session(LINE_USER)
        frappe.cache.delete_value("pearnly:line:user-language:" + LINE_USER)
        if cold:
            frappe.cache.set_value("pearnly:line:user-language-known:" + LINE_USER, "th", expires_in_sec=600)
        frappe.cache.execute_command("DEL", frappe.cache.make_key(lane.REPEAT_PREFIX + LINE_USER)) \
            if hasattr(lane, "REPEAT_PREFIX") else None
        if not cold:
            frappe.cache.set_value("pearnly:line:user-language:" + LINE_USER, "th", expires_in_sec=600)
        frappe.db.commit()
        calls.clear()
        marks.clear()
        event = {"type": "postback", "webhookEventId": "timing-" + frappe.generate_hash(length=12),
                 "timestamp": int(time.time() * 1000), "replyToken": "timing-token",
                 "source": {"type": "user", "userId": LINE_USER}, "postback": {"data": "a=col&s=start"}}
        lane.store(event, LINE_USER)
        frappe.db.commit()
        t0[0] = time.perf_counter()
        lane.start(LINE_USER)  # 没有请求：当场排空（同线上排空线程里的那一段）
        total = time.perf_counter() - t0[0]
        reply = [c for c in calls if c[0] == "reply"]
        loading = [c for c in calls if c[0] == "start"]
        return {"total": round(total, 3), "reply_sent_at": reply[0][2] if reply else None,
                "loading_at": loading[0][1] if loading else None,
                "profile": any(c[0] == "profile" for c in calls),
                **{k: round(v, 3) for k, v in marks.items()}}

    result = {"latency": LATENCY, "rounds": ROUNDS}
    variants = [("new", new_funcs)] + ([("old", old_funcs)] if old_funcs else [])
    try:
        for variant, funcs in variants:
            use(funcs)
            for cold in (True, False):
                one(cold)  # 预热（导入、编译模板）
                runs = [one(cold) for _ in range(ROUNDS)]
                keys = sorted({k for r in runs for k in r if isinstance(r[k], (int, float)) and not isinstance(r[k], bool)})
                result[f"{variant}/{'cold' if cold else 'warm'}"] = {
                    **{k: statistics.median([r[k] for r in runs if r.get(k) is not None]) for k in keys
                       if any(r.get(k) is not None for r in runs)},
                    "profile_asked": sum(r["profile"] for r in runs)}
            # 处理器内部（LINE 替身不睡）：分出代码本身的耗时
        globals()["LATENCY"] = 0.0
        use(new_funcs)
        runs = [one(False) for _ in range(ROUNDS)]
        result["internal_no_line_latency"] = {k: statistics.median([r[k] for r in runs if r.get(k) is not None])
                                              for k in runs[0] if isinstance(runs[0][k], float)}
    finally:
        frappe.db.delete(lane.EVENT, {"line_user_id": LINE_USER})
        frappe.db.delete(lane.LANE, {"line_user_id": LINE_USER})
        line_session.clear_session(LINE_USER)
        frappe.db.commit()
        frappe.destroy()
    print("RESULT " + json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "-")
