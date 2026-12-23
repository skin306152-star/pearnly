#!/usr/bin/env python3
"""测试必须有人跑（主会话 11-08）：`tests/` 下每个 `test_*.py` 与每个 JS 测试（`.cjs` / `.js` / `.mjs`，12-24 加），
以及 `apps/`、`scripts/`（含 `scripts/production/`）下的 `test_*` / `test-*`（12-24 加）要么被 CI 真正执行，要么登记在豁免表并写明原因。

起因：11-08 查出期初报表的测试（test_opening_report）在 main 上 20 个错误却没人知道——它不在任何 CI 步骤里，接口改了没跟。
一清点，431 个测试里有 154 个从来没被 CI 跑过。
12-24 又查出 51 个 `.cjs` 里 6 个、2 个 `.js` 里 1 个从没接进来，其中 5 个早就红了（最早 09-24 起）——那时本检查只看 `test_*.py`。
同一天再清点 `apps/` 与 `scripts/`：25 个没人跑，见 `docs/work/2026-12-24-orphan-tests-apps-scripts.md`。

「被 CI 执行」的口径（与 `docs/work/2026-11-08-orphan-tests.md` 的清点同一套）：
- `.github/workflows/*.yml` 的 run 行、`scripts/ci-candidate-checks.sh` 里点名的（文件名或模块名）；
- JS 测试要在 run 行里写着 `tests/<文件>`（注释行不算）；
- `apps/`、`scripts/` 下的写着路径，或（`apps/`）点分模块名，或（候选检查里拼 `scripts/$script` 的循环）文件名；同样不算注释行。这些在两张表里写仓库相对路径；
- 上面这些 run 行执行的脚本（`scripts/...`）里按路径 `tests/<文件>` 列出的（如 `check-dms-offline.py` 的清单）。
只被别的测试 `import`（借样例数据）不算：它自己的用例没有跑。
另查主入口 `if __name__ == "__main__"` 在文件末尾：写在它后面的测试类，直接执行这个文件时跑不到（12-23 查出 9 个文件漏了 29 条、其中 5 条早已不过）。

两张表（`scripts/tests/`，制表符分隔，`#` 开头为注释）：
- `not-in-ci.tsv`：长期不进 CI 的，每行「文件名<TAB>原因」，原因不能空（例：要传入旧仓固定提交的源码才能跑的迁移对照工具）。
- `orphan-baseline.txt`：清点中、还没处理完的存量，**只许减少**：相对 merge-base 新加的条目判失败；已经被 CI 跑到或文件已删的条目也判失败（要同一提交删掉）。

    python3 scripts/check-test-coverage.py          # 检查（CI 跑）
    python3 scripts/check-test-coverage.py --list   # 列出每个测试由谁执行 / 为何豁免

退出码：0 = 通过；1 = 有没人跑又没登记的测试，或登记过期。只读，不连网络。
"""
from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXEMPT = ROOT / "scripts" / "tests" / "not-in-ci.tsv"
BASELINE = ROOT / "scripts" / "tests" / "orphan-baseline.txt"
CANDIDATE = ROOT / "scripts" / "ci-candidate-checks.sh"


def run_blocks(path: Path) -> list[str]:
    """工作流里每个 `run:`（单行或 `|` 块）的命令文本。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    blocks, i = [], 0
    while i < len(lines):
        match = re.match(r"\s+run:\s*(\|)?\s*(.*)$", lines[i])
        if not match:
            i += 1
            continue
        if not match.group(1):
            blocks.append(match.group(2))
            i += 1
            continue
        indent, body = len(lines[i]) - len(lines[i].lstrip()), []
        i += 1
        while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
            body.append(lines[i])
            i += 1
        blocks.append("\n".join(body))
    return blocks


TOKEN = re.compile(r"(?<![\w.])(test_\w+)\b")


def names_in(text: str, tests: list[str]) -> set[str]:
    """文本里点名的测试：文件名或模块名，前面不能紧跟字母数字、下划线或 `.`（`pkg.test_x` 是别的包里的同名模块）。
    一遍扫出全部 `test_…` 词再对清单（逐个测试各编一个正则时，四百多个超出 re 的缓存，CI 上要 20 多秒）。"""
    found = {token + ".py" for token in TOKEN.findall(text)}
    return found & set(tests)


JS_PATH = re.compile(r"(?<![\w./-])(?:\./)?tests/([\w.-]+\.(?:cjs|mjs|js))(?![\w.-])")


def is_js(name: str) -> bool:
    return not name.endswith(".py")


def js_in(text: str, tests: list[str]) -> set[str]:
    """命令文本里按路径写着的 JS 测试；整行注释掉的不算在跑。"""
    live = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    return set(JS_PATH.findall(live)) & set(tests)


ELSEWHERE = re.compile(r"test[-_][^/]*\.(?:py|sh|cjs|mjs|js)")


def elsewhere(root: Path) -> list[str]:
    """`tests/` 之外的测试（仓库相对路径）：各处同名的不少，不能只认文件名。"""
    return sorted(path.relative_to(root).as_posix() for folder in ("apps", "scripts") for path in (root / folder).rglob("test*")
                  if ELSEWHERE.fullmatch(path.name) and "node_modules" not in path.parts)


def path_named(text: str, paths: list[str], bare=False) -> set[str]:
    """命令文本点名了哪几个：写着路径；`apps/` 下的写着点分模块名；`bare`（候选检查）时 `scripts/` 下的只写文件名也算。"""
    live = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    words = set(re.findall(r"[\w./-]+", live))
    words |= {word[len("/candidate/"):] for word in words if word.startswith("/candidate/")}
    words |= {word[2:] for word in words if word.startswith("./")}
    found = set()
    for path in paths:
        module = path.split("/", 2)[2][:-3].replace("/", ".") if path.startswith("apps/") and path.endswith(".py") else None
        if path in words or (bare and path.startswith("scripts/") and path.count("/") == 1 and path.split("/")[1] in words) \
                or (module and any(word == module or word.startswith(module + ".") for word in words)):
            found.add(path)
    return found


def executed(root: Path, tests: list[str]) -> dict[str, str]:
    """{测试文件名: 由谁执行}。"""
    sources = [(wf.name, block) for wf in sorted((root / ".github" / "workflows").glob("*.yml")) for block in run_blocks(wf)]
    candidate = root / "scripts" / "ci-candidate-checks.sh"
    if candidate.is_file():
        sources.append((candidate.name, candidate.read_text(encoding="utf-8")))
    out: dict[str, str] = {}
    scripts: set[str] = set()
    outside = [name for name in tests if "/" in name]
    tests = [name for name in tests if "/" not in name]
    for where, text in sources:
        for name in path_named(text, outside, bare=where == candidate.name):
            out.setdefault(name, where)
        for name in names_in(text, tests) | js_in(text, tests):
            out.setdefault(name, where)
        scripts |= set(re.findall(r"(scripts/[\w./-]+\.(?:py|sh|mjs|cjs))", text))
    for script in sorted(scripts):
        path = root / script
        if not path.is_file() or path.name == candidate.name:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for name in tests:
            if not is_js(name) and f"tests/{name}" in text:
                out.setdefault(name, script)
        for name in js_in(text, tests):
            out.setdefault(name, script)
        for name in path_named(text, outside) - {script}:
            out.setdefault(name, script)
    return out


def after_main(source: str) -> list[str]:
    """写在主入口之后的顶层类、函数名：直接执行文件时 `unittest.main()` 已经跑完退出，它们不会被执行。"""
    body = ast.parse(source).body
    entry = next((i for i, node in enumerate(body) if isinstance(node, ast.If) and "__name__" in ast.unparse(node.test)), len(body))
    return [node.name for node in body[entry + 1:] if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))]


def read_exempt(text: str, label: str = "scripts/tests/not-in-ci.tsv") -> tuple[dict[str, str], list[str]]:
    rows, problems = {}, []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        name, _, reason = line.partition("\t")
        if not reason.strip():
            problems.append(f"{label}:{number} {name}：没写原因")
        rows[name.strip()] = reason.strip()
    return rows, problems


def read_baseline(text: str) -> set[str]:
    return {line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")}


def base_text(root: Path, relative: str, base: str) -> str | None:
    """merge-base 上这张表的内容；取不到（浅克隆、没有远端、不是 git 仓库）回 None，只做本地核对。"""
    try:
        merge = subprocess.run(["git", "-c", "core.quotepath=off", "merge-base", base, "HEAD"], cwd=root, capture_output=True, text=True, check=True)
        shown = subprocess.run(["git", "-c", "core.quotepath=off", "show", f"{merge.stdout.strip()}:{relative}"], cwd=root,
                               capture_output=True, text=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    # merge-base 上还没有这张表（本表首次建立的那一批）：不比较
    return shown.stdout if shown.returncode == 0 else None


def check(root: Path = ROOT, base: str = "origin/main") -> tuple[list[str], dict]:
    tests = sorted(path.name for pattern in ("test_*.py", "*.cjs", "*.js", "*.mjs") for path in (root / "tests").glob(pattern)) + elsewhere(root)
    ran = executed(root, tests)
    exempt_path, baseline_path = root / EXEMPT.relative_to(ROOT), root / BASELINE.relative_to(ROOT)
    exempt_label, baseline_label = str(EXEMPT.relative_to(ROOT)), str(BASELINE.relative_to(ROOT))
    exempt, problems = read_exempt(exempt_path.read_text(encoding="utf-8") if exempt_path.is_file() else "", exempt_label)
    baseline = read_baseline(baseline_path.read_text(encoding="utf-8") if baseline_path.is_file() else "")
    for name in tests:
        if name not in ran and name not in exempt and name not in baseline:
            problems.append(f"{name}：没有 CI 步骤执行它——接进 .github/workflows/development.yml（或候选检查），"
                            f"确实不进 CI 的写进 {exempt_label} 并写原因")
        if not name.endswith(".py") or name.startswith("apps/"):  # `apps/` 下的按模块名跑，全部用例都会载入，与主入口位置无关
            continue
        late = after_main((root / (name if "/" in name else "tests/" + name)).read_text(encoding="utf-8"))
        if late:
            problems.append(f"{name}：{', '.join(late)} 写在主入口 if __name__ == \"__main__\" 之后，直接执行时跑不到——把主入口挪到文件末尾")
    for name in sorted(exempt):
        if name not in tests:
            problems.append(f"{exempt_label}：{name} 已不存在，删掉这一行")
        elif name in ran:
            problems.append(f"{exempt_label}：{name} 已由 {ran[name]} 执行，删掉这一行")
    for name in sorted(baseline):
        if name not in tests:
            problems.append(f"{baseline_label}：{name} 已不存在，删掉这一行")
        elif name in ran:
            problems.append(f"{baseline_label}：{name} 已由 {ran[name]} 执行，删掉这一行（基线只许减少）")
        elif name in exempt:
            problems.append(f"{baseline_label}：{name} 已在豁免表，删掉这一行")
    before = base_text(root, baseline_label, base)
    if before is not None:
        added = sorted(baseline - read_baseline(before))
        problems += [f"{baseline_label}：{name} 是新加的——基线只许减少，接进 CI 或写进豁免表" for name in added]
    return problems, {"tests": tests, "ran": ran, "exempt": exempt, "baseline": baseline}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--base", default="origin/main")
    args = parser.parse_args()
    problems, state = check(base=args.base)
    if args.list:
        for name in state["tests"]:
            how = state["ran"].get(name) or (f"豁免：{state['exempt'][name]}" if name in state["exempt"] else
                                              "基线（待清点）" if name in state["baseline"] else "没人跑")
            print(f"{name}\t{how}")
    if problems:
        print(f"测试覆盖闸门：{len(problems)} 处问题", file=sys.stderr)
        for line in problems:
            print("  - " + line, file=sys.stderr)
        return 1
    print(f"测试覆盖闸门：通过（{len(state['tests'])} 个测试：CI 执行 {len(state['ran'])}，豁免 {len(state['exempt'])}，"
          f"待清点基线 {len(state['baseline'])}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
