"""写入层关卡（01-02）：账本文件只许共用写入层动。读的那一半在 ``test_read_layer``（只许经 ``dbf_schema.Table`` / ``open_raw``）。

两条，都按语法树认，不按行文字：
1. **改 Express 的表**（按可写打开、打 / 去删除标记、叫写入程序 APPLY / UNDO）只许 ``shared_write``；写入程序本身只有登记的三处能叫。
2. **别的写文件**（建、改、换名、删、整个目录删）按模块登记写的是什么。新模块要写文件就得来这里登记一行、说明写的不是账本；
   登记了却已经不写的也红，名单只留还在用的。

新写法要改账本：走 ``shared_write.recording / commit``，不在这里加名字（ADR-029）。"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "companion"
WRITER = "shared_write.py"
RUNNER_CALLERS = {"shared_write.py", "cdx_lookup.py", "cdx_reindex.py"}   # 改表与撤回、按索引查行、重建索引
RUNNER_WRITES = {"APPLY", "UNDO"}

# 放在账套目录里、但不是 Express 的表
IN_THE_BOOK = {
    "docno.py": "发号记录与它的锁文件",
    "account_write_lock.py": "写者锁文件",
    "express_repair.py": "补齐前锁一个字节探 Express 的行锁（不改内容）；做过哪些补齐的记录在本机",
}
# 写的都是 CC 自己的文件（本机的设置、日志、临时与下载的文件、发给云端的件）
OWN_FILES = {
    "shared_write.py": "写入计划、撤销日志（改表走第 1 条）",
    "cdx_lookup.py": "查行的清单与结果（临时）", "cdx_reindex.py": "重建索引的日志（临时）",
    "account_history.py": "账套快照的本机副本", "express_read.py": "账套快照的本机副本", "account_index.py": "账套清单的本机缓存",
    "pack_backup.py": "旧的整份快照（已不调用）", "product_master.py": "建过哪些物料的本机记录",
    "task_journal.py": "写账件登记", "folder_store.py": "文件夹录入的本机记录", "folder_worker.py": "识别件的临时文件",
    "projection_refresh.py": "报过哪些主档的本机记录", "profile_store.py": "连接档案", "update_block.py": "暂不更新的标记",
    "updater.py": "下载的安装包", "tidy.py": "清理自己的旧文件", "logger.py": "日志", "render_safety.py": "画面核对结果",
    "single_instance.py": "单实例锁文件",
    "mrerp_operator/book.py": "MR.ERP 代录的本机记录",
    "express_operator/batch.py": "代录批次", "express_operator/host.py": "代录开着的 Express 与留证目录",
    "express_operator/evidence.py": "代录留证", "express_operator/probe.py": "记住的菜单",
    "remote_control/component.py": "下载的组件安装包", "remote_control/line.py": "远程控制线路记录",
    "remote_control/service_pipe.py": "组件的本机管道",
    "cloud_link/cloud_package.py": "云端隧道", "cloud_link/cloud_self.py": "云端隧道", "cloud_link/cloud_side.py": "云端隧道",
    "cloud_link/cred_handoff.py": "云端隧道", "cloud_link/host.py": "云端隧道", "cloud_link/link_store.py": "云端连接档案",
    "cloud_link/own_session.py": "云端隧道", "cloud_link/tunnel_relay.py": "云端隧道", "cloud_link/tunnel_transport.py": "云端隧道",
}

PATH_WRITES = {"write_bytes", "write_text", "unlink", "touch", "rename"}
MODULE_WRITES = {"os": {"replace", "rename", "remove", "unlink", "truncate", "open", "write"},
                 "shutil": {"copy", "copy2", "copyfile", "copytree", "move", "rmtree"}}
TABLE_WRITES = {"delete", "undelete", "write", "pack", "reindex"}


def _called(node):
    """调用的 (前缀名, 函数名)：``os.replace(…)`` → ("os", "replace")，``path.unlink()`` → ("", "unlink")，``open(…)`` → (None, "open")。"""
    func = node.func
    if isinstance(func, ast.Name):
        return None, func.id
    if isinstance(func, ast.Attribute):
        return (func.value.id if isinstance(func.value, ast.Name) else ""), func.attr
    return None, ""


def _mode(node, at):
    found = next((k.value for k in node.keywords if k.arg == "mode"), node.args[at] if len(node.args) > at else None)
    return found.value if isinstance(found, ast.Constant) and isinstance(found.value, str) else ""


def writes(source: str) -> dict:
    """``{"table": [行号], "runner": [行号], "file": [行号]}``。"""
    out = {"table": [], "runner": [], "file": []}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr == "READ_WRITE":
            out["table"].append(node.lineno)
        if not isinstance(node, ast.Call):
            continue
        owner, name = _called(node)
        if owner == "dbf" and name in TABLE_WRITES:
            out["table"].append(node.lineno)
        if name == "runner_path":
            out["runner"].append(node.lineno)
        opened = name == "open" and owner is None and _mode(node, 1) or name == "fdopen" and _mode(node, 1) \
            or name == "open" and owner not in (None, "os", "dbf", "S") and _mode(node, 0)
        if opened and set(opened) <= set("rwxabt+") and set(opened) & set("wxa+"):
            out["file"].append(node.lineno)
        if owner in MODULE_WRITES:
            if name in MODULE_WRITES[owner]:
                out["file"].append(node.lineno)
        elif owner is not None and name in PATH_WRITES:
            out["file"].append(node.lineno)
    return out


def _all():
    return {path.relative_to(SRC).as_posix(): writes(path.read_text(encoding="utf-8")) for path in sorted(SRC.rglob("*.py"))}


def test_only_the_shared_writer_changes_express_tables():
    found = _all()
    assert [f"{rel}:{line}" for rel, seen in found.items() for line in seen["table"] if rel != WRITER] == [], "改表要走 shared_write"
    assert found[WRITER]["table"], "写表的写法变了，这条关卡认不出来了"
    assert {rel for rel, seen in found.items() if seen["runner"]} == RUNNER_CALLERS
    verbs = {rel for rel in found for node in ast.walk(ast.parse((SRC / rel).read_text(encoding="utf-8")))
             if isinstance(node, ast.List) and any(isinstance(item, ast.Constant) and item.value in RUNNER_WRITES for item in node.elts)}
    assert verbs == {WRITER}


def test_every_module_that_writes_files_says_what_it_writes():
    listed = {**IN_THE_BOOK, **OWN_FILES}
    assert not set(IN_THE_BOOK) & set(OWN_FILES)
    writing = {rel: seen["file"] for rel, seen in _all().items() if seen["file"]}
    assert {rel: lines for rel, lines in writing.items() if rel not in listed} == {}, "写账本走 shared_write；写自己的文件先登记写的是什么"
    assert sorted(set(listed) - set(writing)) == [], "已经不写文件了，从名单拿掉"


@pytest.mark.parametrize("kind, code", [
    ("table", "t.open(dbf.READ_WRITE)"), ("table", "t.open(mode=S.READ_WRITE)"), ("table", "dbf.delete(rec)"), ("table", "dbf.write(rec, QTY=1)"),
    ("runner", "subprocess.run([str(cdx_reindex.runner_path()), 'APPLY'])"),
    ("file", "open(p, 'r+b')"), ("file", "open(p, mode='ab')"), ("file", "path.open('w')"), ("file", "Path(d, 'STMAS.DBF').write_bytes(b'')"),
    ("file", "os.replace(a, b)"), ("file", "shutil.copy2(a, b)"), ("file", "os.fdopen(fd, 'wb')"), ("file", "(folder / name).unlink()"),
    ("file", "os.open(p, os.O_RDWR)"),
])
def test_the_gate_sees_each_way_of_writing(kind, code):
    assert writes(code)[kind] == [1]


@pytest.mark.parametrize("code", ["open(p)", "open(p, 'rb')", "S.open_raw(p)", "t.open(dbf.READ_ONLY)", "text.replace('a', 'b')",
                                  "window.open({'op': 'show'})", "path.read_bytes()", "webbrowser.open(url)"])
def test_reading_is_not_taken_for_writing(code):
    assert not any(writes(code).values())
