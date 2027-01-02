#!/usr/bin/env python3
"""恢复演练里核一遍原件：各站的登记都找得到原件吗、有没有没人认的原件、盘用了多少。只读、只报，不删任何东西。

原件（票据、库存卡、物料图片）只存在这一台（``/opt/pearnly-originals``），每日备份里只有登记：登记文件在各站的文件包里，
Cowork 的另存在 ``Cowork Source File.storage_url``。演练把两样都恢复出来了，这里拿来对目录。

    check_originals.py collect <解开的文件包目录> >> 登记.tsv            # 一个站一次：登记文件名、对象名
    check_originals.py report <原件目录> <登记.tsv> <库里还在的登记名> <Cowork 引用> <备份时刻，Unix 秒>

- 缺：库里还在、原件却没有的登记。先删后备份之间的时间差不算：只认恢复到最新那一刻、库里仍在的登记；
- 多：没有任何登记认、且满 :data:`SETTLED_DAYS` 天的原件（传了没确认就关掉页面的）。没进备份的站（测试站）不核。
"""
import re
import shutil
import sys
import time
from pathlib import Path

PREFIX = b"PEARNLY-ORIGINAL\x00"
REF = re.compile(r"oracle://([a-z0-9.-]+/originals/(?:CWS|ERO)-[0-9a-f]{48}\.[a-z0-9]{2,5})#[0-9a-f]{64}")
SETTLED_DAYS = 7
WARN_PERCENT = 70


def collect(folder):
    for path in sorted(Path(folder).rglob("*.bin")):
        raw = path.read_bytes() if path.is_file() and path.stat().st_size < 65536 else b""
        found = REF.search(raw.decode("utf-8", "replace")) if raw.startswith(PREFIX) else None
        if found:
            yield path.name, found.group(1)


def compare(root, registered, live, direct, taken, now):
    """回 ``(核了几条登记, 缺的, 多的, 核了哪几个站)``。``registered``：{登记文件名: 对象名}；``live``：库里还在的登记文件名。"""
    wanted = {name for file, name in registered.items() if file in live} | set(direct)
    known = set(registered.values()) | set(direct)
    sites = {name.split("/", 1)[0] for name in known}
    missing = sorted(name for name in wanted if not (Path(root) / name).is_file())
    extra = []
    for site in sorted(sites):
        for path in sorted((Path(root) / site / "originals").glob("*")):
            name = f"{site}/originals/{path.name}"
            settled = min(taken, now - SETTLED_DAYS * 86400)
            if name not in known and path.is_file() and path.stat().st_mtime < settled:
                extra.append(name)
    return len(wanted), missing, extra, sorted(sites)


def lines(path):
    return [line.rstrip("\n") for line in open(path, encoding="utf-8") if line.strip()]


def report(root, registered, live, direct, taken):
    pairs = dict(line.split("\t", 1) for line in lines(registered))
    refs = [found.group(1) for found in map(REF.search, lines(direct)) if found]
    checked, missing, extra, sites = compare(root, pairs, {Path(line).name for line in lines(live)}, refs, int(taken), time.time())
    print(f"  {len(sites)} 个站的登记 {checked} 条：缺原件 {len(missing)} 个，没人认的 {len(extra)} 个" + ("  ← 检查" if missing else ""))
    for label, names in (("缺", missing), ("没人认", extra)):
        for name in names[:10]:
            print(f"    {label} {name}")
    usage = shutil.disk_usage(root)
    used = usage.used * 100 / (usage.used + usage.free)
    print(f"  盘用了 {used:.0f}%，剩 {usage.free / 1e9:.0f} GB" + (f"  ← 到 {WARN_PERCENT}%，该找负责人定怎么扩" if used >= WARN_PERCENT else ""))


if __name__ == "__main__":
    if sys.argv[1:2] == ["collect"] and len(sys.argv) == 3:
        for file, name in collect(sys.argv[2]):
            print(f"{file}\t{name}")
    elif sys.argv[1:2] == ["report"] and len(sys.argv) == 7:
        report(*sys.argv[2:])
    else:
        sys.exit(__doc__)
