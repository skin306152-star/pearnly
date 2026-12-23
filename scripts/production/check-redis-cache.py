#!/usr/bin/env python3
"""部署前看一眼 redis-cache（只读、只报告，不拦部署、不发告警）：用了多少、挤掉多少、命中率、客户端跟踪登记多少。

为什么有它（2026-12-24 登录慢，docs/work/2026-12-24-login-speed.md）：缓存被没用的跟踪登记占满，各站点的缓存被挤掉，久没人登的站点
登录要十几秒；几周里没有一处会显示出来。这几个数一看就知道。

两段用同一个文件：
- 生产机段（``--collect``，或经标准输入 / ``python3 -c`` 执行）：在 redis-cache 容器里只跑 INFO、CONFIG GET、DBSIZE 三条读命令，
  打一行 ``__REDIS {…}``；不列键、不读内容；
- 本机段（``--report <含 __REDIS 行的文件> [--previous <上次的>] [--save <存到>]``）：排表、判「正常 / 要处理」。

退出码：0 报告出来了（不管正常不正常）；2 没有读数。
"""
import argparse
import json
import subprocess
import sys

CONTAINER = "pearnly-production-redis-cache-1"
FIELDS = ("uptime_in_seconds", "used_memory", "maxmemory", "evicted_keys", "keyspace_hits", "keyspace_misses",
          "tracking_total_keys", "tracking_total_items", "tracking_total_prefixes", "tracking_clients")
MIB = 1048576
ITEM_BYTES = 42            # 每条跟踪登记占的内存（Redis 6.2.24 造 450 万条实测 188 MB）
TRACKING_SHARE = 0.10      # 登记占到上限的一成：修好后应接近 0，到这里就是又在累积
FULL = 0.95                # 贴着上限
EVICTED_PER_DAY = 1000     # 贴着上限又一天挤掉这么多：站点缓存留不住（出事时约 1.3 万 / 天）


def collect(container=CONTAINER):
    def cli(*args):
        return subprocess.run(["docker", "exec", container, "redis-cli", *args], capture_output=True, text=True,
                              timeout=20, stdin=subprocess.DEVNULL, check=True).stdout.replace("\r", "")

    info = dict(line.split(":", 1) for line in cli("info").splitlines() if ":" in line)
    facts = {key: int(info[key]) for key in FIELDS if key in info}
    facts["keys"] = int(cli("dbsize").strip())
    facts["tracking_table_max_keys"] = int(cli("config", "get", "tracking-table-max-keys").split()[-1])
    return facts


def load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("__REDIS "):
                    return json.loads(line[len("__REDIS "):])
    except (OSError, ValueError):
        pass
    return None


def since(now, previous):
    """两次读数之间的计数与天数；没有上次，或 Redis 重启过（计数从头来），就按本次启动以来算。"""
    keep = previous and previous["uptime_in_seconds"] < now["uptime_in_seconds"] and previous["evicted_keys"] <= now["evicted_keys"]
    base = previous if keep else {}
    delta = {key: now[key] - base.get(key, 0) for key in ("evicted_keys", "keyspace_hits", "keyspace_misses", "uptime_in_seconds")}
    return ("上次以来" if keep else "启动以来"), delta


def report(now, previous=None):
    """(表的各行, 要处理的话)。"""
    label, delta = since(now, previous)
    days = max(delta["uptime_in_seconds"] / 86400, 1 / 24)
    full = now["used_memory"] / now["maxmemory"] if now["maxmemory"] else 0
    per_day = delta["evicted_keys"] / days
    asked = delta["keyspace_hits"] + delta["keyspace_misses"]
    share = now["tracking_total_items"] * ITEM_BYTES / now["maxmemory"] if now["maxmemory"] else 0
    tracking, evicting = share >= TRACKING_SHARE, full >= FULL and per_day >= EVICTED_PER_DAY
    mark = {True: "要处理", False: "正常"}
    rows = [
        ("已用 / 上限", f"{now['used_memory'] / MIB:.0f} / {now['maxmemory'] / MIB:.0f} MB（{full:.0%}）", mark[evicting],
         f"贴着上限（≥ {FULL:.0%}）且一天挤掉 ≥ {EVICTED_PER_DAY} 个键才算要处理；只是用满、没怎么挤掉是正常的"),
        ("挤掉的键", f"累计 {now['evicted_keys']}；{label} {delta['evicted_keys']}（{days:.1f} 天，每天 {per_day:.0f}）", mark[evicting], "同上"),
        ("命中率", f"{label} {delta['keyspace_hits'] / asked:.1%}" if asked else "没有读", "参考",
         "不单独判：12-24 出事时仍有 90%，看不出问题；明显比上次低再看"),
        ("跟踪登记", f"{now['tracking_total_items']} 条（约 {now['tracking_total_items'] * ITEM_BYTES / MIB:.0f} MB，占上限 {share:.0%}），"
                 f"{now['tracking_total_keys']} 个键、{now['tracking_clients']} 个连接", mark[tracking],
         f"占到上限 {TRACKING_SHARE:.0%} 就要处理"),
        ("键 / 登记表上限", f"{now['keys']} 个 / {now['tracking_table_max_keys']}",
         mark[now["tracking_table_max_keys"] != 1000000], "登记表上限应是默认 1000000（清登记时临时调过，要调回）"),
    ]
    todo = []
    if tracking:
        todo.append("跟踪登记在累积：先查是哪个短命进程没走广播方式（pearnly_core.execution.worker.broadcast_tracking），再清一次登记")
    elif evicting:
        todo.append("登记不多却一直在挤掉键：缓存真的不够用，按 sizing.py 的公式评估调大上限")
    if now["tracking_table_max_keys"] != 1000000:
        todo.append("登记表上限不是默认值：调回 1000000")
    return rows, todo


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--container", default=CONTAINER)
    parser.add_argument("--report")
    parser.add_argument("--previous")
    parser.add_argument("--save")
    args = parser.parse_args(argv)
    if not args.report:
        print("__REDIS " + json.dumps(collect(args.container)))
        return 0
    now = load(args.report)
    if not now:
        print("redis-cache：没读到")
        return 2
    rows, todo = report(now, load(args.previous) if args.previous else None)
    print("| redis-cache | 数 | 判断 | 判据 |\n|---|---|---|---|")
    for row in rows:
        print("| " + " | ".join(row) + " |")
    print("要处理：" + "；".join(todo) if todo else "redis-cache 正常")
    if args.save:
        with open(args.save, "w", encoding="utf-8") as handle:
            handle.write("__REDIS " + json.dumps(now) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
