"""Anthropic 文件库里 CC 附件的存量清单（D-130）：默认只列，不删。

背景：CC 对话里传的附件，2026-12-27 以前上传时没有记编号，删对话也没从 Anthropic 删。今后的由产品自己删
（`pearnly_core/assistant/engine_files.py`）；以前留下的用这个脚本看有多少。一把密钥（一个 workspace）是几个租户共用的，
所以按整把密钥列，不按站点。

    ANTHROPIC_API_KEY=… python3 assistant-files.py list --out 清单.tsv
    ANTHROPIC_API_KEY=… python3 assistant-files.py delete --from 清单.tsv --expect <份数>    # 演练：只说这一趟会删几份
    … delete --from 清单.tsv --expect <份数> --limit 200 --yes --audit 记录.jsonl    # 真删，外部写入、不可恢复：先经主会话批准

只读的三类调用：列文件（`GET /v1/files`）、列会话（`GET /v1/sessions`，会话对象自带挂着的文件）。不下载内容、不调模型。
费用：官方文档 Files API「Usage and billing」写明上传、下载、列出、取信息、删除都免费（2026-12-27 查）。
每份判一档：
- ``in-use``：还在的会话（含已归档）挂着它，或挂着同名的文件（会话里挂的是另一个编号的副本，编号对不上时按文件名认，宁可多留）；
- ``output``：智能体产出的文件（可下载），随会话走，不归这里管；
- ``recent``：`--days`（默认 30）天内传的，可能还有人在用；
- ``unused``：其余，没有会话在用。只有这一档写进清单文件，`delete` 也只认它。
`delete` 会先重新列一遍：清单里的每一份此刻仍是 ``unused`` 才删；份数与 ``--expect`` 不同就一份不删。一趟最多 `--limit` 份（默认 200），
同一份清单、同一个 --expect 接着跑，已经没有的跳过；每份先后记进 --audit（只有编号、大小、时间，没有文件名）。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
from collections import Counter

PAGE = 1000
SESSION_PAGE = 100
LIMIT, MAX_LIMIT = 200, 1000  # 一趟删几个；官方约每分钟 500 次
GIVE_UP_AFTER = 3


class Unreliable(RuntimeError):
    """在用名单读得不对：据此判「没人用」会误删。"""


def mounted(client) -> tuple[set, set]:
    """还在的会话挂着的：（文件编号，文件名）。"""
    ids, names, sessions = set(), set(), 0
    for session in client.beta.sessions.list(include_archived=True, limit=SESSION_PAGE):
        sessions += 1
        for resource in session.resources or []:
            if getattr(resource, "type", "") != "file":
                continue
            ids.add(resource.file_id)
            names.add((resource.mount_path or "").rsplit("/", 1)[-1])
    if sessions and not ids:
        raise Unreliable(f"{sessions} 段会话里一个挂着的文件都没读到，会话列表可能没带出文件；不下结论")
    return ids, names


def grade(item, ids, names, cutoff) -> str:
    if item.downloadable:
        return "output"
    if item.id in ids or item.filename in names:
        return "in-use"
    return "recent" if item.created_at >= cutoff else "unused"


def graded(client, days, now=None) -> list:
    """[(档, 文件)]。先列文件再列会话：列文件之后才挂上的也认得出来在用。"""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    files = list(client.files.list(limit=PAGE))
    ids, names = mounted(client)
    cutoff = now - datetime.timedelta(days=days)
    return [(grade(item, ids, names, cutoff), item) for item in files]


def show(rows) -> None:
    count, size = Counter(), Counter()
    for kind, item in rows:
        count[kind] += 1
        size[kind] += item.size_bytes
    for kind in ("in-use", "output", "recent", "unused"):
        print(f"{kind}\t{count[kind]} 份\t{size[kind] / 1048576:.1f} MB")
    print(f"合计\t{len(rows)} 份\t{sum(size.values()) / 1048576:.1f} MB")


def listing(client, days, out) -> int:
    rows = graded(client, days)
    show(rows)
    if out:
        # 只写编号、时间、大小，不写文件名（文件名里常有公司名、单号）
        with open(out, "w", encoding="utf-8") as handle:
            for kind, item in rows:
                if kind == "unused":
                    handle.write(f"{item.id}\t{item.created_at.isoformat()}\t{item.size_bytes}\n")
    return 0


def delete(client, source, expect, days, missing, limit=LIMIT, yes=False, audit=None) -> int:
    with open(source, encoding="utf-8") as handle:
        wanted = [line.split("\t")[0].strip() for line in handle if line.strip()]
    if len(wanted) != expect or len(set(wanted)) != len(wanted):
        print(f"清单里有 {len(wanted)} 份，与 --expect {expect} 不符（或有重复），一份没删", file=sys.stderr)
        return 2
    now = {item.id: (kind, item) for kind, item in graded(client, days)}
    changed = [name for name in wanted if name in now and now[name][0] != "unused"]
    if changed:
        print(f"{len(changed)} 份此刻已经不是 unused，一份没删；重新 list 一次", file=sys.stderr)
        return 2
    left = [name for name in wanted if name in now]
    batch = left[:limit]
    size = sum(now[name][1].size_bytes for name in batch) / 1048576
    print(f"清单 {len(wanted)} 份，已经没有的 {len(wanted) - len(left)} 份；这一趟 {len(batch)} 份、{size:.1f} MB，删完还剩 {len(left) - len(batch)} 份")
    if not yes:
        print("演练：一份没删。真删加 --yes --audit <记录文件>")
        return 0
    if not audit:
        print("真删要给 --audit：逐份记下删了什么，一份没删", file=sys.stderr)
        return 2
    return purge(batch, client.files.delete, missing, audit, lambda name: {"size": now[name][1].size_bytes,
                                                                           "created": now[name][1].created_at.isoformat()})


def purge(names, remove, missing, audit, about) -> int:
    """逐个删，每个先记「要删」再记结果（JSON 行，只追加、当场落盘）；连着 `GIVE_UP_AFTER` 个没删成就停。旧密钥的会话也走这里。"""
    done = gone = failed = streak = 0
    with open(audit, "a", encoding="utf-8") as log:
        def note(name, result, **more):
            at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            log.write(json.dumps({"at": at, "id": name, "result": result, **more}, ensure_ascii=False) + "\n")
            log.flush()
            os.fsync(log.fileno())

        for name in names:
            note(name, "deleting", **about(name))
            try:
                remove(name)
            except missing:
                gone += 1
                note(name, "already-gone")
            except Exception as error:  # noqa: BLE001 — 记下来接着删下一个；连着不成就停
                failed += 1
                streak += 1
                note(name, "failed", error=type(error).__name__, status=getattr(error, "status_code", None))
                if streak >= GIVE_UP_AFTER:
                    print(f"连着 {streak} 个没删成，停下", file=sys.stderr)
                    break
                continue
            else:
                done += 1
                note(name, "deleted")
            streak = 0
    print(f"删了 {done} 个，本来就没有的 {gone} 个，没删成的 {failed} 个；记录在 {audit}")
    return 1 if failed else 0


def limited(value) -> int:
    number = int(value)
    if not 1 <= number <= MAX_LIMIT:
        raise argparse.ArgumentTypeError(f"一趟 1 到 {MAX_LIMIT}")
    return number


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Anthropic 文件库里 CC 附件的存量清单（默认只列）")
    commands = parser.add_subparsers(dest="command")
    for name in ("list", "delete"):
        command = commands.add_parser(name)
        command.add_argument("--days", type=int, default=30, help="这么多天内传的不算没人用")
        if name == "list":
            command.add_argument("--out", help="把 unused 的编号写进这个文件")
        else:
            command.add_argument("--from", dest="source", required=True)
            command.add_argument("--expect", type=int, required=True)
            command.add_argument("--limit", type=limited, default=LIMIT)
            command.add_argument("--yes", action="store_true", help="真删；不带就是演练")
            command.add_argument("--audit", help="逐份记录写到这个文件（只追加）")
    args = parser.parse_args(argv or ["list"])
    import anthropic

    client = anthropic.Anthropic()  # 密钥只从环境变量 ANTHROPIC_API_KEY 读
    if args.command == "delete":
        return delete(client, args.source, args.expect, args.days, anthropic.NotFoundError, args.limit, args.yes, args.audit)
    return listing(client, args.days, args.out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
