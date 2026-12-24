#!/usr/bin/env python3
"""部署前看一眼生产机（只读、只报告，不拦部署、不发告警）：redis-cache、交换区与缺内存、备份与改动记录外送、会越攒越多的几样、慢接口。

为什么有它（2026-12-24 登录慢，docs/work/2026-12-24-login-speed.md）：缓存被没用的跟踪登记占满，各站点的缓存被挤掉，久没人登的站点
登录要十几秒；几周里没有一处会显示出来。交换区同样：10-18 定过超 4 GB 就处理，11-04 起多数时候都超了，没人看见。

两段用同一个文件：
- 生产机段（``--collect``，或经标准输入 / ``python3 -c`` 执行）：在 redis-cache 容器里只跑 INFO、CONFIG GET、DBSIZE 三条读命令
  （不列键、不读内容）；其余读 /proc、备份状态文件、文件大小与个数、镜像与卷的个数、nginx 耗时日志（只交回接口名与计数）。打一行 ``__HOST {…}``；
- 本机段（``--report <含 __HOST 行的文件> [--previous <上次的>] [--save <存到>]``）：排表、判「正常 / 注意 / 要处理」。

退出码：0 报告出来了（不管正常不正常）；2 没有读数。
"""
import argparse
import collections
import datetime as dt
import glob
import gzip
import json
import os
import re
import subprocess
import sys
import time

CONTAINER = "pearnly-production-redis-cache-1"
FIELDS = ("uptime_in_seconds", "used_memory", "maxmemory", "evicted_keys", "keyspace_hits", "keyspace_misses",
          "tracking_total_keys", "tracking_total_items", "tracking_total_prefixes", "tracking_clients")
MIB = 1048576
ITEM_BYTES = 42            # 每条跟踪登记占的内存（Redis 6.2.24 造 450 万条实测 188 MB）
TRACKING_SHARE = 0.10      # 登记占到上限的一成：修好后应接近 0，到这里就是又在累积
FULL = 0.95                # 贴着上限
EVICTED_PER_DAY = 1000     # 贴着上限又一天挤掉这么多：站点缓存留不住（出事时约 1.3 万 / 天）
SWAP_GIB = 4               # 用户 10-18 定：交换区超过 4 GB 就处理
BACKUP_HOURS, BINLOG_MINUTES = 26, 20
SHIP_SECONDS, BINLOG_DAYS = 120, 9    # 外送每 5 分钟一次，一次超过 2 分钟就是又在变慢；改动记录留 7 天，超过 9 天就是没在清
DISK, IMAGES, SPARE_VOLUMES, INSTALLERS = 0.7, 15, 50, 6   # 磁盘占比；镜像留最近 10 份加在用的，安装包留 5 版，匿名卷部署时不再留下
SLOW_SECONDS, SLOW_DAYS, SLOW_BUDGET = 3, 7, 40   # 慢接口：超过 3 秒、近 7 天；读日志最多 40 秒，没读完照实说
STATE = "/opt/pearnly/state"
DATABASE = "/var/lib/docker/volumes/pearnly-production_database/_data"
DOWNLOADS = "/var/www/pearnly-downloads/companion/releases"
IMAGE_REPO = "ghcr.io/skin306152-star/pearnly/frappe"
TIMING = "/var/log/nginx/pearnly-timing.log*"
TIMING_LINE = re.compile(r'^(\S+) \S+ (\S+) "(\S+) (\S+)" (\d+) \d+ rt=([\d.]+)')


def redis_facts(container=CONTAINER):
    def cli(*args):
        return subprocess.run(["docker", "exec", container, "redis-cli", *args], capture_output=True, text=True,
                              timeout=20, stdin=subprocess.DEVNULL, check=True).stdout.replace("\r", "")

    info = dict(line.split(":", 1) for line in cli("info").splitlines() if ":" in line)
    facts = {key: int(info[key]) for key in FIELDS if key in info}
    facts["keys"] = int(cli("dbsize").strip())
    facts["tracking_table_max_keys"] = int(cli("config", "get", "tracking-table-max-keys").split()[-1])
    return facts


def memory_facts(meminfo="/proc/meminfo", pressure="/proc/pressure/memory"):
    kib = {line.split(":")[0]: int(line.split()[1]) for line in open(meminfo, encoding="ascii")}
    stalled = re.search(r"^some .*total=(\d+)", open(pressure, encoding="ascii").read(), re.M)
    return {"swap_used": (kib["SwapTotal"] - kib["SwapFree"]) * 1024, "swap_total": kib["SwapTotal"] * 1024,
            "available": kib["MemAvailable"] * 1024, "stalled_seconds": round(int(stalled[1]) / 1e6),
            "up_seconds": round(float(open("/proc/uptime", encoding="ascii").read().split()[0])) if os.path.exists("/proc/uptime") else 0}


def last_run(name, state=STATE, now=None):
    """备份 / 改动记录外送最近一次：状态与多久以前（只取这两样，不带别的字段）。"""
    with open(os.path.join(state, name), encoding="utf-8") as handle:
        row = json.load(handle)
    at = dt.datetime.fromisoformat(str(row["at"]).replace("Z", "+00:00"))
    return {"status": str(row.get("status")), "at": str(row["at"]),
            "age_minutes": round(((now or time.time()) - at.timestamp()) / 60),
            **({"seconds": row["seconds"]} if "seconds" in row else {})}


def growth_facts(database=DATABASE, downloads=DOWNLOADS, now=None):
    """只增不减的那几样（12-24 查出改动记录 83 天没清、镜像与匿名卷从没删）：只读文件大小与个数，不连数据库、不出站点名。"""
    def count(*args):
        return len(set(subprocess.run(["docker", *args], capture_output=True, text=True, timeout=30,
                                      stdin=subprocess.DEVNULL, check=True).stdout.split()))

    logs = [os.stat(path) for path in glob.glob(database + "/binlog.[0-9]*") if not path.endswith(".idx")]
    tables = sorted(((os.path.getsize(path), os.path.basename(path)[:-4].replace("@0020", " "))
                     for path in glob.glob(database + "/*/tab*.ibd")), reverse=True)[:5]
    disk = os.statvfs("/")
    return {"binlogs": len(logs), "binlog_bytes": sum(one.st_size for one in logs),
            "binlog_days": round(((now or time.time()) - min(one.st_mtime for one in logs)) / 86400, 1) if logs else None,
            "tables": [[name, size] for size, name in tables],
            "disk_used": (disk.f_blocks - disk.f_bfree) * disk.f_frsize, "disk_total": disk.f_blocks * disk.f_frsize,
            "images": count("image", "ls", "--no-trunc", "-q", IMAGE_REPO),
            "volumes": count("volume", "ls", "-q"), "spare_volumes": count("volume", "ls", "-q", "-f", "dangling=true"),
            "installers": len(glob.glob(downloads + "/*/")),
            "installer_bytes": sum(os.path.getsize(path) for path in glob.glob(downloads + "/*/*/*"))}


def endpoint(uri):
    """只出接口名；别的路径可能带文件名或单号，一律归类。"""
    method = re.match(r"/api/method/([\w.]+)", uri)
    return method[1] if method else "/desk" if uri == "/desk" or uri.startswith("/desk/") else "其他"


def slow_facts(pattern=TIMING, now=None, budget=SLOW_BUDGET):
    now, began = now or time.time(), time.monotonic()
    times, whole = collections.defaultdict(list), True
    for path in sorted(glob.glob(pattern), key=os.path.getmtime, reverse=True):
        if now - os.path.getmtime(path) > (SLOW_DAYS + 1) * 86400:
            continue
        with (gzip.open if path.endswith(".gz") else open)(path, "rt", errors="replace") as handle:
            for number, line in enumerate(handle):
                if number % 5000 == 0 and time.monotonic() - began > budget:
                    whole = False
                    break
                found = TIMING_LINE.match(line)
                if not found or found[4].startswith(("/assets", "/socket.io")) or found[2].startswith("test"):
                    continue
                if now - dt.datetime.fromisoformat(found[1]).timestamp() <= SLOW_DAYS * 86400:
                    times[endpoint(found[4])].append(float(found[6]))
        if not whole:
            break
    rows = [{"name": name, "slow": sum(value > SLOW_SECONDS for value in values), "all": len(values),
             "middle": sorted(values)[len(values) // 2], "longest": max(values)} for name, values in times.items()]
    return {"whole": whole, "top": sorted((row for row in rows if row["slow"]), key=lambda row: -row["slow"])[:5]}


def collect(container=CONTAINER):
    """每一项各读各的，读不到只空那一项。"""
    facts = {}
    for name, read in (("redis", lambda: redis_facts(container)), ("memory", memory_facts),
                       ("backup", lambda: last_run("backup-last.json")), ("binlog", lambda: last_run("binlog-ship-last.json")),
                       ("growth", growth_facts), ("slow", slow_facts)):
        try:
            facts[name] = read()
        except Exception as error:  # noqa: BLE001  只报告的检查，不因一项读不到就全没了
            facts[name] = {"unread": type(error).__name__}
    return facts


def load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("__HOST "):
                    return json.loads(line[len("__HOST "):])
    except (OSError, ValueError):
        pass
    return None


def since(now, previous):
    """两次读数之间的计数与天数；没有上次，或 Redis 重启过（计数从头来），就按本次启动以来算。"""
    keep = previous and previous["uptime_in_seconds"] < now["uptime_in_seconds"] and previous["evicted_keys"] <= now["evicted_keys"]
    base = previous if keep else {}
    delta = {key: now[key] - base.get(key, 0) for key in ("evicted_keys", "keyspace_hits", "keyspace_misses", "uptime_in_seconds")}
    return ("上次以来" if keep else "启动以来"), delta


def redis_report(now, previous=None):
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
        ("缓存 已用 / 上限", f"{now['used_memory'] / MIB:.0f} / {now['maxmemory'] / MIB:.0f} MB（{full:.0%}）", mark[evicting],
         f"贴着上限（≥ {FULL:.0%}）且一天挤掉 ≥ {EVICTED_PER_DAY} 个键才算要处理；只是用满、没怎么挤掉是正常的"),
        ("缓存 挤掉的键", f"累计 {now['evicted_keys']}；{label} {delta['evicted_keys']}（{days:.1f} 天，每天 {per_day:.0f}）", mark[evicting], "同上"),
        ("缓存 命中率", f"{label} {delta['keyspace_hits'] / asked:.1%}" if asked else "没有读", "参考",
         "不单独判：12-24 出事时仍有 90%，看不出问题；明显比上次低再看"),
        ("缓存 跟踪登记", f"{now['tracking_total_items']} 条（约 {now['tracking_total_items'] * ITEM_BYTES / MIB:.0f} MB，占上限 {share:.0%}），"
                 f"{now['tracking_total_keys']} 个键、{now['tracking_clients']} 个连接", mark[tracking],
         f"占到上限 {TRACKING_SHARE:.0%} 就要处理"),
        ("缓存 键 / 登记表上限", f"{now['keys']} 个 / {now['tracking_table_max_keys']}",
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


def report(facts, previous=None):
    """整张表：[(项, 数, 判断, 判据)] 与要处理 / 注意的话。读不到的那项写「没读到」。"""
    rows, todo = [], []

    def part(name, build):
        found = facts.get(name) or {"unread": "没有这一项"}
        if "unread" in found:
            rows.append((name, "没读到（" + found["unread"] + "）", "注意", ""))
            todo.append(name + " 没读到")
            return
        build(found)

    def note(bad, text):
        if bad:
            todo.append(text)
        return "注意" if bad else "正常"

    def redis(found):
        last = (previous or {}).get("redis") or {}
        more, act = redis_report(found, last if "unread" not in last and last else None)
        rows.extend(more)
        todo.extend(act)

    def memory(found):
        used = found["swap_used"] / 1024 ** 3
        rows.append(("交换区", f"{used:.1f} / {found['swap_total'] / 1024 ** 3:.0f} GB，空闲可用内存 {found['available'] / 1024 ** 3:.1f} GB",
                     note(used > SWAP_GIB, f"交换区用了 {used:.1f} GB"), f"超过 {SWAP_GIB} GB（用户 10-18 定）"))
        rows.append(("缺内存停顿", f"开机 {found['up_seconds'] / 86400:.0f} 天累计 {found['stalled_seconds']} 秒", "参考", "比上次多很多再看"))

    def ran(title, limit, unit, minutes):
        def build(found):
            bad = found["status"] != "ok" or found["age_minutes"] > limit * minutes
            rows.append((title, f"{found['at']}，{found['status']}，{found['age_minutes'] / minutes:.0f} {unit}前",
                         note(bad, f"{title}：{found['status']}，{found['age_minutes'] / minutes:.0f} {unit}前"), f"不是 ok 或超过 {limit} {unit}"))
        return build

    def shipped(found):
        ran("改动记录外送", BINLOG_MINUTES, "分钟", 1)(found)
        seconds = found.get("seconds")
        if seconds is not None:
            rows.append(("改动记录外送 用时", f"{seconds} 秒", note(seconds > SHIP_SECONDS, f"改动记录外送一次要 {seconds} 秒"), f"超过 {SHIP_SECONDS} 秒"))

    def growth(found):
        gib = lambda size: f"{size / 1024 ** 3:.1f} GB"
        disk, days = found["disk_used"] / found["disk_total"], found["binlog_days"]
        rows.append(("磁盘", f"{gib(found['disk_used'])} / {gib(found['disk_total'])}（{disk:.0%}）", note(disk >= DISK, f"磁盘用了 {disk:.0%}"), f"到 {DISK:.0%}"))
        rows.append(("数据库改动记录", f"{found['binlogs']} 份，{gib(found['binlog_bytes'])}，最老 {days} 天" if days is not None else "一份也没有",
                     note(days is None or days > BINLOG_DAYS, "改动记录没有按 7 天清" if days else "没有数据库改动记录"), f"最老超过 {BINLOG_DAYS} 天"))
        for title, number, limit, text in (
                ("产品镜像", found["images"], IMAGES, f"{found['images']} 份"),
                ("没人用的卷", found["spare_volumes"], SPARE_VOLUMES, f"{found['spare_volumes']} 个（一共 {found['volumes']} 个）"),
                ("CC 安装包", found["installers"], INSTALLERS, f"{found['installers']} 版，{gib(found['installer_bytes'])}")):
            rows.append((title, text, note(number > limit, f"{title} {text}"), f"超过 {limit}"))
        rows.append(("最大的 5 张表", "；".join(f"{name} {size / MIB:.0f} MB" for name, size in found["tables"]) or "没有", "参考", "看哪一张比上次大很多"))

    def slow(found):
        part_only = "" if found["whole"] else "（日志没读完，数偏少）"
        rows.append((f"近 {SLOW_DAYS} 天正式站超过 {SLOW_SECONDS} 秒最多的接口" + part_only, "；".join(
            f"{row['name']} {row['slow']} 次（共 {row['all']}，中位 {row['middle']:.1f}、最长 {row['longest']:.1f} 秒）" for row in found["top"]) or "没有",
            "参考", "看哪一个新冒出来"))

    part("redis", redis)
    part("memory", memory)
    part("backup", ran("最近一次备份", BACKUP_HOURS, "小时", 60))
    part("binlog", shipped)
    part("growth", growth)
    part("slow", slow)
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
        print("__HOST " + json.dumps(collect(args.container)))
        return 0
    now = load(args.report)
    if not now:
        print("生产机状态：没读到")
        return 2
    rows, todo = report(now, load(args.previous) if args.previous else None)
    print("| 项 | 数 | 判断 | 判据 |\n|---|---|---|---|")
    for row in rows:
        print("| " + " | ".join(row) + " |")
    print("要看：" + "；".join(todo) if todo else "都正常")
    if args.save:
        with open(args.save, "w", encoding="utf-8") as handle:
            handle.write("__HOST " + json.dumps(now) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
