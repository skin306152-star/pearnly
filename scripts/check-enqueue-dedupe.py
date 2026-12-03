#!/usr/bin/env python3
"""按任务名去重排后台任务一律经共用层 `pearnly_core.transaction.queue.enqueue_once`（12-03 #9）。

锁定版本的 ``frappe.enqueue(deduplicate=True)`` 撞上同名旧任务刚过期会抛 ``InvalidJobOperation``、这次没排上；``enqueue_once``
接住这一个异常补排。这里数 ``apps/`` 下每个 .py 文件里直接写的 ``deduplicate=True``（共用函数本身除外），超出基线
`scripts/enqueue-dedupe-baseline.json` 就失败；存量（任务名每次不同撞不上、或有每分钟 / 每小时兜底，11-28 逐处分类见
`docs/work/2026-12-03-concurrency-leftovers.md`）只许减少。``--update`` 只在减少时改写基线。

    python3 scripts/check-enqueue-dedupe.py [--update]
"""
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
BASELINE = ROOT / "scripts/enqueue-dedupe-baseline.json"
SHARED = "apps/pearnly_core/pearnly_core/transaction/queue.py"
PATTERN = re.compile(r"\bdeduplicate\s*=\s*True\b")


def counts(root=ROOT) -> dict:
    found = {}
    for path in sorted((root / "apps").rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        if relative == SHARED or "/test_" in relative:
            continue
        number = sum(1 for line in path.read_text(encoding="utf-8").splitlines()
                     if PATTERN.search(line) and not line.lstrip().startswith("#"))
        if number:
            found[relative] = number
    return found


def compare(found, baseline) -> list:
    return [f"{path}: 基线 {baseline.get(path, 0)} → 现在 {number}" for path, number in sorted(found.items())
            if number > baseline.get(path, 0)]


def main(argv) -> int:
    found = counts()
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    over = compare(found, baseline)
    if over:
        print("直接写 deduplicate=True 超出基线——改用 pearnly_core.transaction.queue.enqueue_once（撞上旧任务刚过期会补排）：",
              file=sys.stderr)
        for line in over:
            print("  " + line, file=sys.stderr)
        return 1
    if "--update" in argv and found != baseline:
        BASELINE.write_text(json.dumps(found, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"去重排队：直接写 {sum(found.values())} 处（基线 {sum(baseline.values())}）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
