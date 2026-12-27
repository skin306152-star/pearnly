#!/usr/bin/env python3
"""备份按时没有（每周维护报告的一项；只读、不发邮件、不常驻）：近几天每日备份在不在、几点传完，改动记录有没有断过，
有没有哪天突然小很多。

2026-11-01 起告警邮件停了（用户定），「当天备份在不在、改动记录是否按时」原来随 `infrastructure/oracle-watch/watch.py` 的邮件一起查，
也就没人看了。用户 2026-12-27 定：补回来，结果进每周维护报告。存储桶留 14 / 15 天，一周看一次也能把每一天都补查到。

    python3 scripts/production/backup-report.py              # 本机 gcloud 登录，只列对象名、大小、时间，不下载
    python3 scripts/production/backup-report.py --from 对象.json [--now 2026-12-26T10:30:00+07:00]   # 用列好的结果，不联网

退出码：0 报告出来了（不管正常不正常）；2 没读到。
"""
import argparse
import datetime as dt
import json
import subprocess
import sys

BUCKET = "pearnly-backups-sg"
BANGKOK = dt.timezone(dt.timedelta(hours=7))
DAILY_DUE_HOUR = 3          # 曼谷 02:00 开始、几分钟传完；与 oracle-watch 同一口径
BINLOG_GAP_MINUTES = 20     # 每 5 分钟传一次；与 oracle-watch 同一口径
SHRUNK = 0.3                # 比前一份小三成以上：可能是清过数据，也可能是少备了，要有人看一眼
NEEDED = ("manifest.json", "SHA256SUMS", "secrets.tar.gz.enc")
READ_TIMEOUT = 180


def listed(bucket=BUCKET):
    done = subprocess.run(["gcloud", "storage", "ls", "--json", "--recursive", f"gs://{bucket}/"], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=READ_TIMEOUT, check=True)
    return json.loads(done.stdout)


def objects(raw):
    """gcloud 的输出 → [(对象名, 字节, 传完的时刻)]。"""
    out = []
    for item in raw:
        if item.get("type") != "cloud_object":
            continue
        meta = item["metadata"]
        out.append((meta["name"], int(meta["size"]), dt.datetime.fromisoformat(meta["timeCreated"].replace("Z", "+00:00"))))
    return out


def due_days(now, days):
    """此刻应当已经有的最近 ``days`` 份每日备份的曼谷日期，旧到新。"""
    here = now.astimezone(BANGKOK)
    last = here.date() if here.hour >= DAILY_DUE_HOUR else here.date() - dt.timedelta(days=1)
    return [last - dt.timedelta(days=back) for back in reversed(range(days))]


def copy_row(prefix, day, rows):
    """一份每日 / 每周备份：[份数与大小, 判断]。"""
    mine = {name.rsplit("/", 1)[-1]: (size, at) for name, size, at in rows if name.startswith(f"{prefix}/{day}/")}
    if not mine:
        return "没有", "缺"
    finished = max(at for _size, at in mine.values()).astimezone(BANGKOK)
    databases = sum(name.startswith("db-") for name in mine)
    text = (f"{databases} 个库、{sum(name.startswith('files-') for name in mine)} 个文件包、"
            f"{sum(size for size, _at in mine.values()) / 1048576:.0f} MB，{finished:%m-%d %H:%M} 传完")
    missing = [name for name in NEEDED if name not in mine] + ([] if databases else ["db-*"])
    empty = sorted(name for name, (size, _at) in mine.items() if not size)
    if missing or empty:
        return text, "不完整：" + "、".join([f"缺 {name}" for name in missing] + [f"{name} 是空的" for name in empty])
    due = dt.datetime.combine(day, dt.time(DAILY_DUE_HOUR), BANGKOK)
    return text, "正常" if finished <= due else f"晚了（应在 {DAILY_DUE_HOUR:02d}:00 前）"


def shrunk(day, rows):
    """每日备份比前一天小很多时说一句，并点出小得最多的那个文件；前一天没有就不比。"""
    def sizes(when):
        return {name.rsplit("/", 1)[-1]: size for name, size, _at in rows if name.startswith(f"daily/{when}/")}

    before, now = sizes(day - dt.timedelta(days=1)), sizes(day)
    total = sum(before.values())
    if not before or not now or sum(now.values()) >= total * (1 - SHRUNK):
        return ""
    most = max(before, key=lambda name: before[name] - now.get(name, 0))
    return (f"比前一天小 {1 - sum(now.values()) / total:.0%}，主要是 {most} 从 {before[most] / 1048576:.1f} 到 {now.get(most, 0) / 1048576:.1f} MB")


def gaps(rows, start, now):
    """改动记录在 [start, now] 里相邻两份隔得太久的几段（头尾也算）：[(从, 到)]。"""
    times = sorted(at for name, _size, at in rows if name.startswith("binlog/") and start <= at <= now)
    points = [start, *times, now]
    limit = dt.timedelta(minutes=BINLOG_GAP_MINUTES)
    return [(a, b) for a, b in zip(points, points[1:]) if b - a > limit], times


def report(rows, now, days=7):
    """(表的各行, 要看的话)。"""
    table, todo = [], []
    for prefix, title, wanted in (("daily", "每日备份", due_days(now, days)),
                                  ("weekly", "每周备份", [day for day in due_days(now, max(days, 7)) if day.isoweekday() == 7])):
        for day in wanted:
            text, verdict = copy_row(prefix, day, rows)
            smaller = shrunk(day, rows) if prefix == "daily" else ""
            if smaller:
                verdict = smaller if verdict == "正常" else f"{verdict}；{smaller}"
            table.append((f"{title} {day}", text, verdict))
            if verdict != "正常":
                todo.append(f"{title} {day}：{verdict}")
    start = now - dt.timedelta(days=days)
    broken, times = gaps(rows, start, now)
    longest = max((b - a for a, b in zip([start, *times], [*times, now])), default=now - start)
    clock = lambda at: f"{at.astimezone(BANGKOK):%m-%d %H:%M}"  # noqa: E731
    table.append((f"改动记录 近 {days} 天", f"{len(times)} 份，最新 {clock(times[-1]) if times else '没有'}，相邻最长隔 "
                  f"{longest.total_seconds() / 60:.0f} 分钟", f"断过 {len(broken)} 段" if broken else "正常"))
    for a, b in broken[:5]:
        todo.append(f"改动记录 {clock(a)} 到 {clock(b)} 没有新的一份")
    if len(broken) > 5:
        todo.append(f"改动记录另有 {len(broken) - 5} 段")
    return table, todo


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="source")
    parser.add_argument("--now")
    parser.add_argument("--save", help="把列出来的原样存一份，之后可以用 --from 再看")
    parser.add_argument("--days", type=int, default=7, choices=range(1, 14), metavar="1-13")
    args = parser.parse_args(argv)
    now = dt.datetime.fromisoformat(args.now) if args.now else dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        parser.error("--now 要带时区")
    try:
        if args.source:
            with open(args.source, encoding="utf-8") as handle:
                rows = objects(json.load(handle))
        else:
            raw = listed()
            if args.save:
                with open(args.save, "w", encoding="utf-8") as handle:
                    json.dump(raw, handle)
            rows = objects(raw)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"备份：没读到（{type(error).__name__}）")
        return 2
    if not rows:
        print("备份：没读到（存储桶列出来是空的）")
        return 2
    table, todo = report(rows, now, args.days)
    print("备份：" + ("；".join(todo) if todo else f"近 {args.days} 天都按时"))
    print("\n| 项 | 数 | 判断 |\n|---|---|---|")
    for row in table:
        print("| " + " | ".join(row) + " |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
