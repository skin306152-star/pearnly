# -*- coding: utf-8 -*-
"""账套放在盘符根 / UNC 共享根时的路径（12-03 NLT 上线）：``Z:\\`` 被削成 ``Z:``，登记表里的相对路径 ``NLT2565`` 拼成
``Z:NLT2565``（Windows 上是「Z 盘当前目录」下的相对路径），写入闸门判它会被系统改写、3 笔收款全部 ACCOUNT_DIR_NOT_ALLOWED；
读取碰巧正常（当前目录正好是根）。数据根一律经 ``express_places.trim_root``：去尾斜杠但盘符根留反斜杠，UNC 根照常拼。"""
from __future__ import annotations

import ntpath
import types
from unittest.mock import patch

from companion import account_probe, express_locate, express_machine, master_refresh, pairing
from companion.express_places import norm_root, parent_of, same_root, trim_root

DRIVE, UNC = "Z:\\", "\\\\server\\share"


def test_trim_root_keeps_the_drive_root_and_trims_everything_else():
    for raw in ("Z:\\", "Z:", "Z:/", " Z:\\\\ "):
        assert trim_root(raw) == "Z:\\", raw
    assert trim_root("Z:\\NLT2565\\") == "Z:\\NLT2565"
    assert trim_root(UNC + "\\") == UNC and trim_root(UNC) == UNC
    assert trim_root("/") == "/" and trim_root("/tmp/x/") == "/tmp/x" and trim_root("") == ""
    # 拼账套目录：盘符根拼出绝对路径，不是 Z:NLT2565；UNC 根照常
    assert ntpath.join(trim_root("Z:"), "NLT2565") == "Z:\\NLT2565"
    assert ntpath.join(trim_root(UNC + "\\"), "NLT2565") == UNC + "\\NLT2565"
    # 比较口径不变：Z:\ 与 Z: 是同一个根
    assert same_root("Z:\\", "Z:") and norm_root(trim_root("Z:")) == norm_root("Z:\\")


def test_member_roots_keep_a_drive_root_and_a_unc_share_root():
    record = types.SimpleNamespace(express_root="Z:\\", account_dir="Z:\\NLT2565",
                                   authorized_roots=["Z:", UNC + "\\", "S:\\2569\\EXP69\\"])
    assert express_machine.member_roots(record) == ["Z:\\", UNC, "S:\\2569\\EXP69"]
    # 没配主根：取账套的上一级（盘符根）
    bare = types.SimpleNamespace(express_root="", account_dir="Z:\\NLT2565\\", authorized_roots=[])
    assert express_machine.member_roots(bare) == ["Z:\\"]


def test_picking_a_book_on_a_drive_root_finds_the_drive_root_as_its_data_root(monkeypatch):
    book = "Z:\\NLT2565"
    assert parent_of(book) == "Z:\\"
    counts = {"Z:\\": 1}
    monkeypatch.setattr("companion.express_locate.sccomp_company_count", lambda p: counts.get(p, 0) if p != book else 0)
    from companion.scan_pace import GATE

    monkeypatch.setattr(GATE, "reachable", lambda _p: True)
    monkeypatch.setattr(express_machine, "_scan_exp_roots", lambda _d: [])
    monkeypatch.setattr(express_machine, "_deep_scan", lambda *_a, **_k: [])
    monkeypatch.setattr(express_machine, "rank_roots", lambda roots: [(r, 12) for r in roots])
    monkeypatch.setattr(express_machine, "pick_default", lambda ranked: ranked[0][0])
    assert express_machine.places_roots([book]) == ["Z:\\"]


def test_master_refresh_roots_keep_drive_and_unc_roots():
    assert master_refresh._roots("Z:\\", ["Z:", UNC + "\\"]) == ["Z:\\", UNC]


def test_pairing_roots_keep_drive_and_unc_roots():
    assert pairing._clean_roots(["Z:\\", "Z:\\", "", UNC + "\\", "S:\\2569\\EXP69\\"]) == ["Z:\\", UNC, "S:\\2569\\EXP69"]


def test_the_registry_and_relative_book_paths_under_a_drive_root_are_absolute():
    # Path("Z:") / "secure" 在 Windows 上是 Z 盘当前目录下的 secure；带上根反斜杠
    assert str(express_locate.sccomp_path("Z:")).startswith("Z:\\")
    # 登记表 SCCOMP.PATH 写相对路径（NLT2565）：拼在数据根下（Windows 的 os.path = ntpath）
    with patch.object(account_probe.os, "path", ntpath):
        assert account_probe._resolve_path("NLT2565", "Z:") == "Z:\\NLT2565"
        assert account_probe._resolve_path("NLT2565", "Z:\\") == "Z:\\NLT2565"
        assert account_probe._resolve_path("NLT2565", UNC + "\\") == UNC + "\\NLT2565"


def test_pairing_keeps_the_drive_root_for_the_member_root_and_the_express_program():
    import inspect

    source = inspect.getsource(pairing.pair)
    # 配对存下的主根与推出的程序路径都经 trim_root（不能存成 Z:、推出 Z:ExpressI.exe）
    assert "effective_root = trim_root(" in source
    assert 'Path(trim_root(express_root or Path(account_dir).parent)) / "ExpressI.exe"' in source
    assert str(__import__("pathlib").PureWindowsPath(trim_root("Z:")) / "ExpressI.exe") == "Z:\\ExpressI.exe"
