"""云端找账套、状态文件、重新查找 / 添加文件夹（第二阶段 D4）：云端报 ``ctl\\status.json``（会话加密，内容变了才写），桥读来给设置页；
「重新查找」「添加文件夹」经 ``ctl`` 交云端那份做，带编号、做过不再做；手填路径不许在 ``\\tsclient`` 下、要在、下面要找得到登记表；
另加直接探 ``<盘>:\\<用户名>\\`` 与其下一层（不列盘根）。离线测：盘、登记表、远程桌面都是假的。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from companion.cloud_link import cloud_books, cloud_members, cloud_side, ctl_files, settings_link
from companion.cloud_link import tunnel_protocol as protocol

from test_cloud_host import CORE_TOKEN, HOST, _host, _saved
from test_cloud_members import SITE_ERP, _Protector

ROOT = r"D:\CLOUDUSER01\ExpressI-Cloud"


def _link(tmp_path):
    for name in ("in", "out", "ctl"):
        (tmp_path / name).mkdir(exist_ok=True)
    return cloud_side.CloudLink(tmp_path, protocol.new_session(), take=lambda root: None)


# ── 找账套：用户名目录 ─────────────────────────────────────────────────────────

def test_user_dirs_list_only_the_users_own_folder_and_one_level_below():
    dirs = {"D:\\CLOUDUSER01": ["ExpressI-Cloud", "notes.txt"], "C:\\CLOUDUSER01": None}
    listed = []

    def listdir(path):
        listed.append(path)
        return dirs[path]

    found = cloud_books.user_dirs(user="CLOUDUSER01", drives=lambda: ["C:\\", "D:\\"], listdir=listdir,
                                  is_dir=lambda p: p in dirs and dirs[p] is not None or p.endswith("ExpressI-Cloud"))
    assert found == ["D:\\CLOUDUSER01", ROOT]
    assert listed == ["D:\\CLOUDUSER01"]   # 盘根从不列


@pytest.mark.parametrize("user", ["", "..\\x", "a/b", "C:"])
def test_user_dirs_refuse_odd_user_names(user):
    assert cloud_books.user_dirs(user=user, drives=lambda: ["D:\\"], listdir=lambda p: pytest.fail("listed"),
                                 is_dir=lambda p: True) == []


def test_user_dirs_skip_folders_that_cannot_be_listed():
    def listdir(path):
        raise PermissionError(path)

    assert cloud_books.user_dirs(user="u", drives=lambda: ["D:\\"], listdir=listdir, is_dir=lambda p: True) == ["D:\\u"]


# ── 手填路径 ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path, code", [
    ("", cloud_books.BAD_PATH),
    ("relative\\x", cloud_books.BAD_PATH),
    ("D:\\" + "x" * 300, cloud_books.BAD_PATH),
    ("D:\\a\x07b", cloud_books.BAD_PATH),
    ("\\\\tsclient\\C\\Express", cloud_books.NOT_ALLOWED),
    ("D:\\missing", cloud_books.BAD_PATH),
    (ROOT, cloud_books.OK),
])
def test_check_place(path, code):
    assert cloud_books.check_place(path, exists=lambda p: p == ROOT) == code


def test_add_place_uses_found_roots_and_records_the_result_with_its_id(tmp_path):
    link = _link(tmp_path)
    link.last_members = [ctl_files.member_entry(SITE_ERP, "core")]
    synced = []

    def sync(members, detect):
        synced.append((members, detect(None)))
        return cloud_members.READY, True

    load = lambda: SimpleNamespace(profiles=())  # noqa: E731
    code = cloud_books.add_place(link, ROOT, "a" * 32, load=load, find_under=lambda p: [p], sync=sync,
                                 check=lambda p: cloud_books.OK)
    assert code == cloud_books.OK and link.add_result == {"id": "a" * 32, "code": "ok"}
    assert synced == [([{"site": SITE_ERP, "channel": "core", "endpoint": ""}], [ROOT])]
    assert link.members_code == cloud_members.READY and link.generation == 1


def test_add_place_reports_not_found_and_changes_nothing(tmp_path):
    link = _link(tmp_path)
    code = cloud_books.add_place(link, ROOT, "b" * 32, load=lambda: pytest.fail("loaded"), find_under=lambda p: [],
                                 sync=lambda *a, **k: pytest.fail("synced"), check=lambda p: cloud_books.OK)
    assert code == cloud_books.NOT_FOUND and link.add_result["code"] == "not_found"
    code = cloud_books.add_place(link, "\\\\tsclient\\C", "c" * 32, find_under=lambda p: pytest.fail("searched"))
    assert code == cloud_books.NOT_ALLOWED


def test_rescan_with_members_writes_the_roots_into_them(tmp_path, monkeypatch):
    from companion import express_machine

    link = _link(tmp_path)
    store = SimpleNamespace(profiles=(SimpleNamespace(profile_id="cloud-x", kind="express"),))
    applied = []
    monkeypatch.setattr(express_machine, "apply_roots", lambda s, roots, offline=(): applied.append(roots) or 1)
    assert cloud_books.rescan(link, load=lambda: store, find=lambda s: [ROOT], clock=lambda: 1700000000) == "found"
    assert applied == [[ROOT]] and link.scanned_at == 1700000000
    assert link.generation == 1                                        # 直写循环重读成员，新文件夹不用重启就生效
    assert cloud_books.rescan(link, load=lambda: store, find=lambda s: []) == "not_found"
    assert applied == [[ROOT]]
    monkeypatch.setattr(express_machine, "apply_roots", lambda s, roots, offline=(): 0)
    cloud_books.rescan(link, load=lambda: store, find=lambda s: [ROOT])
    assert link.generation == 1                                        # 没改动不重起


# ── 状态文件 ─────────────────────────────────────────────────────────────────

def test_status_is_sealed_with_the_session_and_rewritten_only_when_it_changes(tmp_path):
    link = _link(tmp_path)
    link.members_code = "ready"
    places = [{"path": ROOT, "ledgers": 12}]
    payload = lambda lk, store: cloud_books.status_payload(lk, store, places_of=lambda s: places, version="1.12.26")  # noqa: E731
    path = link.ctl_dir / ctl_files.STATUS_FILE
    assert cloud_books.write_status(link, load=lambda: None, payload_of=payload) is True
    got = ctl_files.open_(path.read_bytes(), link.session, "status")[1]
    assert got == {"version": "1.12.26", "members": "ready", "places": places, "scan": "", "scanned_at": 0, "add": {},
                   "browse": {}, "own_session": False, "taken": False}
    path.unlink()   # 桥读走了
    assert cloud_books.write_status(link, load=lambda: None, payload_of=payload) is False
    places.append({"path": "E:\\x", "ledgers": 1})
    assert cloud_books.write_status(link, load=lambda: None, payload_of=payload) is True
    assert cloud_books.write_status(link, load=lambda: None, payload_of=payload, force=True) is True


def test_report_status_waits_five_minutes_unless_forced(tmp_path):
    link = _link(tmp_path)
    writes = []
    write = lambda lk, force: writes.append(force) or True  # noqa: E731
    assert cloud_side.report_status(link, write=write, clock=lambda: 100.0) is True
    assert cloud_side.report_status(link, write=write, clock=lambda: 200.0) is False
    assert cloud_side.report_status(link, force=True, write=write, clock=lambda: 200.0) is True
    assert cloud_side.report_status(link, write=write, clock=lambda: 200.0 + cloud_books.STATUS_EVERY) is True
    assert writes == [False, True, False]


# ── 命令文件 ─────────────────────────────────────────────────────────────────

def test_commands_run_once_per_id_and_old_session_files_are_dropped(tmp_path):
    link = _link(tmp_path)
    ran = []
    run = lambda lk, kind, payload, item_id: ran.append((kind, payload, item_id))  # noqa: E731
    rescan = link.ctl_dir / ctl_files.RESCAN_FILE
    add = link.ctl_dir / ctl_files.ADD_PLACE_FILE
    rescan.write_bytes(ctl_files.seal(link.session, "rescan", {}, item_id="1" * 32))
    add.write_bytes(ctl_files.seal(link.session, "add_place", {"path": ROOT}, item_id="2" * 32))
    assert cloud_side.take_commands(link, run=run) == ["rescan", "add_place"]
    assert ran == [("rescan", {}, "1" * 32), ("add_place", {"path": ROOT}, "2" * 32)]
    assert not rescan.exists() and not add.exists()

    rescan.write_bytes(ctl_files.seal(link.session, "rescan", {}, item_id="1" * 32))   # 同一编号再来一次
    rescan_old = ctl_files.seal(protocol.new_session(), "rescan", {}, item_id="3" * 32)
    assert cloud_side.take_commands(link, run=run) == []
    rescan.write_bytes(rescan_old)
    assert cloud_side.take_commands(link, run=run) == []
    assert len(ran) == 2


def test_check_ctl_reports_status_at_once_after_a_new_session(tmp_path):
    link = _link(tmp_path)
    new = protocol.new_session()
    link._take = lambda root: new
    forced = []
    cloud_side.check_ctl(link, members=lambda lk: None, commands=lambda lk: [],
                         status=lambda lk, force: forced.append(force))
    link._take = lambda root: None
    cloud_side.check_ctl(link, members=lambda lk: None, commands=lambda lk: [],
                         status=lambda lk, force: forced.append(force))
    assert forced == [True, False]


# ── 桥：读状态、发命令、设置页 ─────────────────────────────────────────────────

def test_the_bridge_reads_the_cloud_status_and_shows_places(tmp_path):
    _saved(tmp_path).set_token(HOST, SITE_ERP, "https://" + SITE_ERP, CORE_TOKEN)
    host, *_ = _host(tmp_path)
    host.start()
    status = {"version": "1.12.26", "members": "ready", "places": [{"path": ROOT, "ledgers": 12}], "scan": "found",
              "scanned_at": 1, "add": {"id": "a" * 32, "code": "ok"}}
    (host.ctl_dir / ctl_files.STATUS_FILE).write_bytes(ctl_files.seal(host._session, "status", status))
    host.pump()
    assert host.cloud_state == status and not (host.ctl_dir / ctl_files.STATUS_FILE).exists()
    shown = settings_link.status(_saved(tmp_path), None, host.cloud_state)
    assert shown["places"] == [{"path": ROOT, "ledgers": 12}]
    assert shown["cloud"] == {"version": "1.12.26", "members": "ready", "scan": "found", "scanned_at": 1,
                              "add": {"id": "a" * 32, "code": "ok"}, "browse": {}}
    (host.ctl_dir / ctl_files.STATUS_FILE).write_bytes(ctl_files.seal(protocol.new_session(), "status", {}))
    assert host.pump_state() is False and host.cloud_state == status   # 旧会话的不认
    host.stop()
    assert host.cloud_state is None


def test_the_bridge_sends_commands_sealed_with_the_session(tmp_path):
    _saved(tmp_path)
    host, *_ = _host(tmp_path)
    with pytest.raises(Exception):
        host.request("rescan")
    host.start()
    item_id = host.request("add_place", {"path": ROOT})
    got = ctl_files.open_((host.ctl_dir / ctl_files.ADD_PLACE_FILE).read_bytes(), host._session, "add_place")
    assert got == (item_id, {"path": ROOT})
    host.stop()
    assert not (host.ctl_dir / ctl_files.ADD_PLACE_FILE).exists()


def test_status_without_cloud_state_keeps_the_old_shape(tmp_path):
    assert settings_link.status(_saved(tmp_path))["places"] == []
    assert "cloud" not in settings_link.status(_saved(tmp_path))
    assert settings_link.places_of({"places": [{"path": "x", "ledgers": "no"}, {"path": ""}, "junk"]}) == [
        {"path": "x", "ledgers": -1}]


def test_bridge_command_actions(tmp_path):
    from companion import tomo_bridge

    bridge = tomo_bridge.TomoBridge.__new__(tomo_bridge.TomoBridge)
    bridge._cloud_host = None
    bridge._cloud_step = ""
    bridge._set_cloud_step = lambda step: setattr(bridge, "_cloud_step", step)
    assert bridge._cloud_command("cloud_rescan", {}) == {"ok": False, "code": "not_running"}
    sent = []
    bridge._cloud_host = SimpleNamespace(running=True, cloud_state={"version": "1"},
                                         request=lambda kind, payload: sent.append((kind, payload)) or "i")
    assert bridge._cloud_command("cloud_rescan", {}) == {"ok": True, "id": "i"}
    assert bridge._cloud_step == ""   # 云端 CC 报过状态：行上照常（查完随下一份状态回来）
    # 12-16 真机：云端 CC 还没起来时点「重新查找」没有任何反馈——命令照放，行上显示现有的「查找账套」，等它报来状态再清
    bridge._cloud_host.cloud_state = None
    assert bridge._cloud_command("cloud_rescan", {}) == {"ok": True, "id": "i"}
    assert bridge._cloud_step == "finding"
    assert bridge._cloud_command("cloud_add_place", {"path": " " + ROOT + " "}) == {"ok": True, "id": "i"}
    assert bridge._cloud_command("cloud_add_place", {"path": "x" * 300}) == {"ok": False, "code": "invalid"}
    assert sent == [("rescan", {}), ("rescan", {}), ("add_place", {"path": ROOT})]


# ── 「添加文件夹」弹窗：在云端主机上点选（12-17 用户）、文件夹行移除 ─────────────

def test_browse_lists_local_drives_then_folders_with_ledger_counts_and_skips_system_folders(tmp_path):
    link = _link(tmp_path)
    code = cloud_books.browse(link, "", "a" * 32, drives=lambda: ["C:\\", "D:\\"])
    assert code == "ok" and link.browse_result == {"id": "a" * 32, "code": "ok", "path": "",
                                                   "entries": [{"name": "C:", "path": "C:\\", "ledgers": None},
                                                               {"name": "D:", "path": "D:\\", "ledgers": None}]}
    tree = {"D:\\CLOUDUSER01": ["ExpressI-Cloud", "Windows", "$tmp", "notes.txt", "Docs"]}
    dirs = {"D:\\CLOUDUSER01", ROOT, "D:\\CLOUDUSER01\\Windows", "D:\\CLOUDUSER01\\$tmp", "D:\\CLOUDUSER01\\Docs"}
    code = cloud_books.browse(link, "D:\\CLOUDUSER01\\", "b" * 32, listdir=lambda p: tree[p], is_dir=lambda p: p in dirs,
                              is_root=lambda p: p == ROOT, ledgers=lambda p: 16)
    assert code == "ok" and link.browse_result["path"] == "D:\\CLOUDUSER01"
    assert link.browse_result["entries"] == [{"name": "Docs", "path": "D:\\CLOUDUSER01\\Docs", "ledgers": None},
                                             {"name": "ExpressI-Cloud", "path": ROOT, "ledgers": 16}]


def test_browse_refuses_client_drives_and_missing_folders(tmp_path):
    link = _link(tmp_path)
    assert cloud_books.browse(link, "\\\\tsclient\\C", "c" * 32, listdir=lambda p: pytest.fail("listed")) == "not_allowed"
    assert cloud_books.browse(link, "D:\\gone", "d" * 32, is_dir=lambda p: False) == "bad_path"
    assert link.browse_result == {"id": "d" * 32, "code": "bad_path", "path": "D:\\gone", "entries": []}


def test_browse_marks_more_instead_of_cutting_silently(tmp_path):
    link = _link(tmp_path)
    names = [f"F{i:04d}" for i in range(cloud_books.BROWSE_MAX + 5)]
    cloud_books.browse(link, "D:\\x", "e" * 32, listdir=lambda p: names, is_dir=lambda p: True, is_root=lambda p: False)
    assert len(link.browse_result["entries"]) == cloud_books.BROWSE_MAX and link.browse_result["more"] is True


def test_remove_place_keeps_the_rest_and_never_removes_the_last(tmp_path, monkeypatch):
    from companion import express_machine

    link = _link(tmp_path)
    other = "D:\\CLOUDUSER01\\ExpressI-2569"
    roots = [ROOT, other]
    monkeypatch.setattr(express_machine, "machine_roots", lambda store: list(roots))
    applied = []
    monkeypatch.setattr(cloud_books, "_apply", lambda load, left, link, sync=None: applied.append(left) or "ready")
    load = lambda: SimpleNamespace(profiles=())  # noqa: E731
    assert cloud_books.remove_place(link, other.lower() + "\\", load=load) == "ok" and applied == [[ROOT]]
    roots[:] = [ROOT]
    assert cloud_books.remove_place(link, ROOT, load=load) == cloud_books.LAST_PLACE and len(applied) == 1
    assert cloud_books.remove_place(link, "D:\\nope", load=load) == cloud_books.BAD_PATH


def test_status_and_summary_carry_the_browse_result(tmp_path):
    link = _link(tmp_path)
    link.browse_result = {"id": "f" * 32, "code": "ok", "path": "D:\\", "entries": [{"name": "X", "path": "D:\\X", "ledgers": 3},
                                                                                {"name": "bad"}]}
    payload = cloud_books.status_payload(link, None, places_of=lambda store: [], version="1")
    assert payload["browse"]["id"] == "f" * 32
    shown = settings_link.cloud_summary(payload)["browse"]
    assert shown == {"id": "f" * 32, "code": "ok", "path": "D:\\", "entries": [{"name": "X", "path": "D:\\X", "ledgers": 3}]}
    assert settings_link.cloud_summary({"browse": {"code": "ok"}})["browse"] == {}


def test_bridge_browse_and_remove_wait_for_the_cloud_cc(tmp_path):
    from companion import tomo_bridge

    bridge = tomo_bridge.TomoBridge.__new__(tomo_bridge.TomoBridge)
    sent = []
    bridge._cloud_step, bridge._later = "x", lambda ms, fn: None
    bridge._cloud_host = SimpleNamespace(running=True, cloud_state=None,
                                         request=lambda kind, payload: sent.append((kind, payload)) or "i")
    assert bridge._cloud_command("cloud_browse", {"path": ""}) == {"ok": False, "code": "not_ready"}
    assert bridge._cloud_command("cloud_remove_place", {"path": ROOT}) == {"ok": False, "code": "not_ready"}
    bridge._cloud_host.cloud_state = {"version": "1"}
    assert bridge._cloud_command("cloud_browse", {"path": ""}) == {"ok": True, "id": "i"}
    assert bridge._cloud_command("cloud_remove_place", {"path": ""}) == {"ok": False, "code": "invalid"}
    assert bridge._cloud_command("cloud_remove_place", {"path": ROOT}) == {"ok": True, "id": "i"}
    assert sent == [("browse", {"path": ""}), ("remove_place", {"path": ROOT})]


def test_a_browse_the_cloud_never_answers_turns_into_a_timeout_for_the_dialog(monkeypatch):
    from companion import tomo_bridge

    bridge = tomo_bridge.TomoBridge.__new__(tomo_bridge.TomoBridge)
    clock = [100.0]
    monkeypatch.setattr(tomo_bridge.time, "monotonic", lambda: clock[0])
    bridge._cloud_step, bridge._later = "", lambda ms, fn: None
    bridge._cloud_host = SimpleNamespace(running=True, cloud_state={"version": "1"}, request=lambda kind, payload: "id-9")
    assert bridge._cloud_command("cloud_browse", {"path": "D:\\"})["id"] == "id-9"
    result = {"cloud": {"browse": {}}}
    bridge._browse_timed_out(result)
    assert result["cloud"]["browse"] == {}   # 还没到点
    clock[0] += tomo_bridge.BROWSE_WAIT + 1
    bridge._browse_timed_out(result)
    assert result["cloud"]["browse"] == {"id": "id-9", "code": "timeout", "path": "", "entries": []}
    answered = {"cloud": {"browse": {"id": "id-9", "code": "ok", "path": "D:\\", "entries": []}}}
    bridge._browse_timed_out(answered)
    assert answered["cloud"]["browse"]["code"] == "ok" and bridge._browse_wait is None


def test_browse_stops_by_size_so_the_status_file_stays_readable(tmp_path):
    link = _link(tmp_path)
    names = [("N" * 200) + f"{i:03d}" for i in range(200)]
    cloud_books.browse(link, "D:\\" + "P" * 40, "g" * 32, listdir=lambda p: names, is_dir=lambda p: True,
                       is_root=lambda p: False)
    used = sum(len(e["name"]) + len(e["path"]) + 32 for e in link.browse_result["entries"])
    assert used <= cloud_books.BROWSE_BYTES and link.browse_result["more"] is True
    assert len(link.browse_result["entries"]) < len(names)


def test_rescan_keeps_a_year_whose_registry_could_not_be_read_this_once(tmp_path, monkeypatch):
    """云端「重新查找」：某个年度的登记表一时读不到，不把它从授权里去掉（12-27 cc-b3-6 复现，D-132 的同类）；文件夹确实没了才去掉。"""
    from types import SimpleNamespace

    from companion import express_locate, express_machine
    from test_account_index import _data_root

    a, b = _data_root(tmp_path / "69EXP", ["X", "Y"]), _data_root(tmp_path / "70EXP", ["A", "B"])
    monkeypatch.setattr(express_machine, "candidate_roots", lambda: [])
    rec = SimpleNamespace(kind="express", profile_id="p", express_root=str(b), authorized_roots=[str(a)], account_dir=str(b / "A"))
    store = SimpleNamespace(profiles=[rec], global_settings=None)
    assert len(cloud_books.detect(store, extra=lambda: [])) == 2
    real = express_machine.sccomp_company_count if hasattr(express_machine, "sccomp_company_count") else express_locate.sccomp_company_count
    busy = lambda root: 0 if "69EXP" in str(root) else real(root)
    for m in (express_machine, express_locate):
        if hasattr(m, "sccomp_company_count"): monkeypatch.setattr(m, "sccomp_company_count", busy)
    used = []
    monkeypatch.setattr(cloud_books, "_apply", lambda load, roots, link, sync=None, offline=(): used.append((list(roots), list(offline))))
    link = SimpleNamespace()
    cloud_books.rescan(link, load=lambda: store, find=lambda s: cloud_books.detect(s, extra=lambda: []))
    roots, offline = used[0]
    assert len(roots) == 2 and [str(a)] == [str(r) for r in offline]   # 读不到的那个年度照旧留着，标成暂时读不到
    import shutil

    shutil.rmtree(a)                                        # 文件夹确实没了：去掉
    used.clear()
    cloud_books.rescan(link, load=lambda: store, find=lambda s: cloud_books.detect(s, extra=lambda: []))
    assert [len(r) for r, _ in used] == [1] and used[0][1] == []
