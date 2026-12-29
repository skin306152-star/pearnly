#!/usr/bin/env python3
"""CC 发版矩阵的回归格（small / b62 / nlt68，multi_wh 从 b62 取）在 GitHub 的 Windows 机器上分份并行跑（``.github/workflows/cc-matrix.yml``）。

账套副本是客户真实数据、仓库公开，所以：
- 语料逐本打包、AES-256-GCM 加密后才离开本机（``pack``），放私有存储；对象名是内容摘要，账套名只在加密的清单里；
- 机器上的日志只打类型与计数（账套名、单号、报错原文都不打），逐本结果加密后才作产物（``run``）；
- 密钥与存储凭据不传给回归子进程；机器上出任何异常只打步骤名与异常类型，不打内容与回溯（``run_quietly``）；
- 存储上的语料只在 GitHub 用完即销毁的机器上解开；打包、合并、比对会打出账套名，不许在 Actions 里跑；密钥文件不许放进仓库。

判定不在机器上做：一份跑完只说明这份的结果收齐。``merge`` 在本机解密、核对「每个类型 × 每本账套恰好一条、源码树与语料一致」，写成与测试机
同名同格式的 ``summary-*.log`` 与 ``<类型>-<套>.jsonl``，再交给 ``express-matrix.py record / check``。缺一条就不写。

    python3 scripts/express-matrix-ci.py keygen --key-file <密钥>
    python  scripts/express-matrix-ci.py pack --root <_sw1203> --out <加密语料目录> --key-file <密钥>        # 测试机上
    python  scripts/express-matrix-ci.py run --corpus <目录 | s3://桶/前缀> --shard 0/12 --lanes 3 --work <目录> --out shard-0.bin
    python3 scripts/express-matrix-ci.py merge --corpus-manifest <manifest.bin> --out <结果目录> --key-file <密钥> shard-*.bin
    python3 scripts/express-matrix-ci.py compare <测试机结果目录> <GitHub 结果目录>                         # 逐类型、逐本比
    python  scripts/express-matrix-ci.py selftest                                                        # 合成数据，不需要密钥与语料
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGINS = ROOT / "scripts" / "express_regression_types"
REGRESSION = ROOT / "scripts" / "express-shared-write-regression.py"
KEY_ENV = "CC_MATRIX_KEY"
SECRET_ENV = (KEY_ENV, "R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")
STORE_ENV = ("R2_ACCOUNT_ID", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")
STORE_ERRORS = ("InvalidAccessKeyId", "SignatureDoesNotMatch", "AccessDenied", "NoSuchBucket", "NoSuchKey", "(400)", "(401)", "(403)", "(404)")
MANIFEST = "manifest.bin"
# 套名 → 语料根下的（目录, 账套名匹配）；与测试机的 intreg 脚本一致。类型对这些套全做
SETS = {"books": ("books", "*"), "books_real": ("int/books_real", "*"), "books62": ("books62", "T*"), "nl68": ("nl68", "ro")}
SUITE_SETS = {"small": ("books", "books_real"), "b62": ("books62",), "nlt68": ("nl68",)}


def matrix_types() -> list:
    """登记的类型，加上各类的变体（D-261）：变体当一种单独的类型跑，判格时并回原来那一格（``express-matrix.py``）。"""
    registry = json.loads((ROOT / "companion" / "express_matrix.json").read_text(encoding="utf-8"))
    return sorted([*registry["types"], *(v for names in registry.get("variants", {}).values() for v in names)])


def tree_hash() -> str:
    return subprocess.run(["git", "-c", "core.quotepath=off", "rev-parse", "HEAD:companion/src"], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout.strip()


# ── 加密 ────────────────────────────────────────────────────────────────────────────────────


def read_key(key_file: str = "") -> bytes:
    text = Path(key_file).expanduser().read_text(encoding="ascii") if key_file else os.environ.get(KEY_ENV, "")
    key = base64.b64decode(text.strip() or "", validate=True)
    if len(key) != 32:
        raise SystemExit(f"no usable key: pass --key-file or set {KEY_ENV} (32 bytes, base64)")
    return key


def seal(key: bytes, name: str, data: bytes) -> bytes:
    """对象名进附加认证数据：两个对象对调也解不开。"""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, name.encode())


def unseal(key: bytes, name: str, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(key).decrypt(data[:12], data[12:], name.encode())


# ── 语料 ────────────────────────────────────────────────────────────────────────────────────


def book_digest(folder: Path) -> str:
    total = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        with open(path, "rb") as fh:
            total.update(f"{path.relative_to(folder).as_posix()}\0{hashlib.file_digest(fh, 'sha256').hexdigest()}\n".encode())
    return total.hexdigest()


def pack(root: Path, out: Path, key: bytes) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    books = []
    for name, (folder, pattern) in SETS.items():
        for book in sorted(p for p in (root / folder).glob(pattern) if p.is_dir()):
            digest = book_digest(book)
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tar:
                tar.add(book, arcname=book.name)
            obj = f"{hashlib.sha256(f'{name}/{book.name}/{digest}'.encode()).hexdigest()}.bin"
            (out / obj).write_bytes(seal(key, obj, buf.getvalue()))
            size = sum(p.stat().st_size for p in book.rglob("*") if p.is_file())
            books.append({"set": name, "book": book.name, "object": obj, "digest": digest, "bytes": size})
    missing = [name for name in SETS if name not in {b["set"] for b in books}]
    if missing:
        raise SystemExit(f"no books found for {missing} under the corpus root")
    corpus_id = hashlib.sha256("\n".join(sorted(b["object"] for b in books)).encode()).hexdigest()
    manifest = {"corpus": corpus_id, "books": books}
    (out / MANIFEST).write_bytes(seal(key, MANIFEST, json.dumps(manifest).encode()))
    return manifest


class Reportable(Exception):
    """只由本文件的固定词组成的报错，可以原样打到公开日志。"""


def fetch(corpus: str, name: str, folder: Path) -> bytes:
    if not corpus.startswith("s3://"):
        return (Path(corpus) / name).read_bytes()
    empty = [n for n in STORE_ENV if not os.environ.get(n)]
    if empty:   # 12-22 第一次跑：密钥名在、值是空的
        raise Reportable(f"empty settings: {', '.join(empty)}")
    target = folder / name
    done = subprocess.run(["aws", "s3", "cp", f"{corpus.rstrip('/')}/{name}", str(target), "--only-show-errors", "--endpoint-url",
                           f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"], capture_output=True, text=True, errors="replace")
    if done.returncode:
        found = [code for code in STORE_ERRORS if code in done.stderr]
        raise Reportable(f"download failed: {' '.join(found) or 'unknown'}")
    data = target.read_bytes()
    target.unlink()
    return data


def load_manifest(key: bytes, data: bytes) -> dict:
    return json.loads(unseal(key, MANIFEST, data))


# ── 切分 ────────────────────────────────────────────────────────────────────────────────────


def cost(size: int) -> float:
    """一格一本的大致耗时（只用来分得均匀）：起进程的固定开销 + 每 MB（一次要复制四份、重建两份）。"""
    return 10 + 3 * size / 1e6


def units(manifest: dict, types: list) -> list:
    return [(b["set"], kind, b["book"]) for b in manifest["books"] for kind in types]


def split(manifest: dict, types: list, machines: int) -> list:
    """大的先放、放到当前最空的机器。每台各自算一遍，结果只由清单与类型决定，不用另起一个任务传名单。"""
    size = {(b["set"], b["book"]): b["bytes"] for b in manifest["books"]}
    shards, load = [[] for _ in range(machines)], [0.0] * machines
    for unit in sorted(units(manifest, types), key=lambda u: (-size[(u[0], u[2])], u)):
        index = load.index(min(load))
        shards[index].append(unit)
        load[index] += cost(size[(unit[0], unit[2])])
    return shards


# ── 跑一份 ──────────────────────────────────────────────────────────────────────────────────


def run_unit(unit, corpus_dir: Path, work: Path, python: str) -> dict:
    set_name, kind, book = unit
    tag = hashlib.sha256("/".join(unit).encode()).hexdigest()[:12]
    out = work / f"{tag}.jsonl"
    env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV}
    src = str(ROOT / "companion" / "src")
    started = time.monotonic()
    try:
        done = subprocess.run([python, "-I", str(REGRESSION), "--type", kind, "--source", str(corpus_dir / set_name), "--pattern", book,
                               "--work", str(work / tag), "--old", src, "--new", src,
                               "--runner", str(ROOT / "companion" / "packaging" / "native" / "cdx_reindex_runner.exe"), "--out", str(out)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=5400)
        rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()] if out.exists() else []
        error = "" if len(rows) == 1 else f"{len(rows)} rows, exit {done.returncode}: {(done.stderr or done.stdout)[-800:]}"
    except subprocess.TimeoutExpired:
        rows, error = [], "timed out"
    finally:
        shutil.rmtree(work / tag, ignore_errors=True)
    return {"set": set_name, "type": kind, "book": book, "sec": round(time.monotonic() - started, 1),
            "row": rows[0] if not error else None, "error": error}


def run_shard(corpus: str, key: bytes, index: int, machines: int, lanes: int, work: Path, types: list, python: str = sys.executable) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    manifest = load_manifest(key, fetch(corpus, MANIFEST, work))
    mine = split(manifest, types, machines)[index]
    wanted = {(s, b) for s, _t, b in mine}
    corpus_dir = work / "corpus"
    for number, item in enumerate(b for b in manifest["books"] if (b["set"], b["book"]) in wanted):
        data = unseal(key, item["object"], fetch(corpus, item["object"], work))
        folder = corpus_dir / item["set"]
        folder.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            tar.extractall(folder, filter="data")
        if book_digest(folder / item["book"]) != item["digest"]:
            raise SystemExit(f"book #{number} does not match the manifest")
    prepared = time.monotonic() - started
    print(f"shard {index}/{machines}: {len(mine)} units on {len(wanted)} books, corpus ready in {prepared:.0f} s, "
          f"{shutil.disk_usage(work).free / 1e9:.0f} GB free", flush=True)
    done, lowest = [], shutil.disk_usage(work).free
    with ThreadPoolExecutor(lanes) as pool:
        for got in pool.map(lambda u: run_unit(u, corpus_dir, work, python), mine):
            done.append(got)
            lowest = min(lowest, shutil.disk_usage(work).free)
            state = got["row"]["state"] if got["row"] else "NO RESULT"
            print(f"{len(done)}/{len(mine)} {got['set']} {got['type']} {state} {got['sec']:.0f} s", flush=True)   # 不打账套名与原因
    shutil.rmtree(corpus_dir, ignore_errors=True)
    print(f"done in {time.monotonic() - started:.0f} s, lowest free disk {lowest / 1e9:.0f} GB", flush=True)
    return {"tree": tree_hash(), "corpus": manifest["corpus"], "shard": index, "machines": machines, "prepared": round(prepared),
            "seconds": round(time.monotonic() - started), "units": done}


def run_quietly(args, types: list) -> int:
    """``run`` 的外壳：日志公开，任何异常只打异常类型；解开的语料不论成败都删。"""
    if args.corpus.startswith("s3://") and os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise SystemExit("the stored corpus is only unpacked on GitHub-hosted machines")
    try:
        key = read_key(args.key_file)
        index, machines = map(int, args.shard.split("/"))
        result = run_shard(args.corpus, key, index, machines, args.lanes, args.work, types)
        args.out.write_bytes(seal(key, f"shard-{index}", json.dumps(result, ensure_ascii=False).encode()))
        return 1 if any(u["row"] is None for u in result["units"]) else 0
    except Reportable as error:
        print(f"shard failed: {error}", flush=True)
        return 1
    except (Exception, SystemExit) as error:  # noqa: BLE001  报错原文可能带账套名、路径、单据内容
        print(f"shard failed: {type(error).__name__}", flush=True)
        return 1
    finally:
        shutil.rmtree(args.work, ignore_errors=True)


# ── 合并与比对 ───────────────────────────────────────────────────────────────────────────────


def merge(manifest: dict, shards: list, types: list, out: Path) -> list:
    """回 问题清单；有问题就什么都不写。"""
    problems = []
    trees = {s["tree"] for s in shards}
    if len(trees) != 1:
        problems.append(f"shards ran different companion/src trees: {sorted(trees)}")
    if {s["corpus"] for s in shards} != {manifest["corpus"]}:
        problems.append("shards ran a different corpus than this manifest")
    got = {}
    for shard in shards:
        for unit in shard["units"]:
            key = (unit["set"], unit["type"], unit["book"])
            if unit["row"] is None:
                problems.append(f"{'/'.join(key)}: no result ({unit['error'][:200]})")
            if key in got:
                problems.append(f"{'/'.join(key)}: reported twice")
            got[key] = unit
    expected = set(units(manifest, types))
    problems += [f"{'/'.join(key)}: not run" for key in sorted(expected - set(got))]
    problems += [f"{'/'.join(key)}: not in the plan" for key in sorted(set(got) - expected)]
    if problems:
        return problems
    out.mkdir(parents=True, exist_ok=True)
    for suite, sets in SUITE_SETS.items():
        lines = [f"tree {next(iter(trees))} corpus {manifest['corpus']}"]
        for name in sets:
            for kind in types:
                rows = [got[k] for k in sorted(got) if k[0] == name and k[1] == kind]
                with open(out / f"{kind}-{name}.jsonl", "w", encoding="utf-8") as fh:
                    fh.writelines(json.dumps(r["row"], ensure_ascii=False) + "\n" for r in rows)
                counts = {s: sum(r["row"]["state"] == s for r in rows) for s in ("ok", "fail", "skip")}
                lines.append(f"{kind} {name} {json.dumps(counts)} sec={sum(r['sec'] for r in rows):.0f}")
        (out / f"summary-{suite}.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return []


COMPARED = ("state", "why", "docnum", "calsta_cells", "calsta_unmarked", "hot_reads")


def compare(left: Path, right: Path, types: list) -> tuple:
    """两个结果目录逐类型、逐本比 → (比了几条, 差异)。"""
    same, problems = 0, []

    def load(folder, name):
        path = folder / name
        if not path.exists():
            return None
        return {r["book"]: r for r in map(json.loads, path.read_text(encoding="utf-8-sig").splitlines())}

    for name in SETS:
        for kind in types:
            file = f"{kind}-{name}.jsonl"
            a, b = load(left, file), load(right, file)
            if a is None or b is None:
                problems.append(f"{file}: missing in {left if a is None else right}")
                continue
            for book in sorted(set(a) | set(b)):
                one, two = a.get(book), b.get(book)
                diff = ["row"] if one is None or two is None else [f for f in COMPARED if one.get(f) != two.get(f)]
                if diff:
                    problems.append(f"{kind} {name} {book}: " + "; ".join(
                        f"{f}: {str((one or {}).get(f))[:120]} | {str((two or {}).get(f))[:120]}" for f in diff))
                else:
                    same += 1
    return same, problems


# ── 自检（合成数据）──────────────────────────────────────────────────────────────────────────


def selftest() -> int:
    """托管机器上的可行性：runner 真的能起、能共享追加一行并读得回；打包 → 加密 → 切分 → 跑 → 合并整条路走通。
    合成账套只有一张两栏的表，写不成任何一类（多数 skip，收款两类连发票都种不出来、记 fail），只看结果收齐；不算任何一格通过。"""
    sys.path.insert(0, str(ROOT / "companion" / "src"))
    import dbf
    from companion import cdx_reindex, dbf_schema as S, shared_write as W

    status = cdx_reindex.runner_status()
    print(f"runner_status={status}")
    if status != "ok":
        return 1
    types = matrix_types()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        base = Path(tmp)
        for name, (folder, _pattern) in SETS.items():
            for number in range(1 if name == "nl68" else 2):
                book = base / "root" / folder / ("ro" if name == "nl68" else f"TSYN{number}")
                book.mkdir(parents=True)
                table = dbf.Table(str(book / "ARTRN.DBF"), "DOCNUM C(12); AMOUNT N(12,2)", dbf_type="vfp", codepage=S.CODEPAGE)
                table.open(dbf.READ_WRITE)
                table.append({"DOCNUM": "IV1", "AMOUNT": 100})
                table.close()
        probe = base / "probe"
        shutil.copytree(base / "root" / "books" / "TSYN0", probe)
        W.apply(probe, [W.Append("ARTRN", {"DOCNUM": "IV2", "AMOUNT": 5})]).close()
        table = dbf.Table(str(probe / "ARTRN.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_ONLY)
        wrote = [str(r["DOCNUM"]).strip() for r in table]
        table.close()
        print(f"runner APPLY read back: {wrote}")
        if wrote != ["IV1", "IV2"]:
            return 1
        key = os.urandom(32)
        manifest = pack(base / "root", base / "sealed", key)
        shards = []
        for index in range(3):
            result = run_shard(str(base / "sealed"), key, index, 3, os.cpu_count() or 2, base / f"work{index}", types)
            shards.append(json.loads(unseal(key, "x", seal(key, "x", json.dumps(result).encode()))))
        problems = merge(manifest, shards, types, base / "res")
        print("\n".join(problems[:10]) or f"merged {sum(len(s['units']) for s in shards)} units")
        states = {u["row"]["state"] for s in shards for u in s["units"] if u["row"]}
        same, differences = compare(base / "res", base / "res", types)
        print(f"states={sorted(states)} compared={same} differences={len(differences)}")
        return 1 if problems or differences or "ok" in states else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen")
    k.add_argument("--key-file", required=True)
    a = sub.add_parser("pack")
    a.add_argument("--root", required=True, type=Path)
    a.add_argument("--out", required=True, type=Path)
    a.add_argument("--key-file", default="")
    r = sub.add_parser("run")
    r.add_argument("--corpus", required=True)
    r.add_argument("--shard", required=True, help="第几份/共几份，从 0 起")
    r.add_argument("--lanes", type=int, default=3)
    r.add_argument("--work", required=True, type=Path)
    r.add_argument("--out", required=True, type=Path)
    r.add_argument("--key-file", default="")
    m = sub.add_parser("merge")
    m.add_argument("--corpus-manifest", required=True, type=Path)
    m.add_argument("--out", required=True, type=Path)
    m.add_argument("--key-file", default="")
    m.add_argument("shards", nargs="+", type=Path)
    c = sub.add_parser("compare")
    c.add_argument("left", type=Path)
    c.add_argument("right", type=Path)
    sub.add_parser("selftest")
    args = p.parse_args(argv)
    if args.cmd == "selftest":
        return selftest()
    if args.cmd != "run" and os.environ.get("GITHUB_ACTIONS"):
        raise SystemExit(f"{args.cmd} prints book names and is not run in Actions")
    if args.cmd == "keygen":
        path = Path(args.key_file).expanduser().resolve()
        if path.is_relative_to(ROOT):
            raise SystemExit("the key is kept outside the repository")
        path.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:   # 已有密钥不覆盖
            fh.write(base64.b64encode(os.urandom(32)).decode())
        return 0
    types = matrix_types()
    if args.cmd == "compare":
        same, problems = compare(args.left, args.right, types)
        print("\n".join(problems))
        print(f"{same} rows identical, {len(problems)} different")
        return 1 if problems or not same else 0
    if args.cmd == "run":
        return run_quietly(args, types)
    key = read_key(args.key_file)
    if args.cmd == "pack":
        manifest = pack(args.root, args.out, key)
        print(f"{len(manifest['books'])} books, corpus {manifest['corpus']}, "
              f"{sum(p.stat().st_size for p in args.out.glob('*.bin')) / 1e6:.0f} MB sealed")
        return 0
    shards = [json.loads(unseal(key, path.stem, path.read_bytes())) for path in args.shards]
    problems = merge(load_manifest(key, args.corpus_manifest.read_bytes()), shards, types, args.out)
    if problems:
        print("\n".join(problems[:50]))
        print(f"{len(problems)} problems, nothing written")
        return 1
    print(f"{sum(len(s['units']) for s in shards)} units merged for companion/src {shards[0]['tree']}, "
          f"slowest shard {max(s['seconds'] for s in shards)} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
