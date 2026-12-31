# -*- coding: utf-8 -*-
"""代录开哪个 Express 程序（``express_operator.program.find_program``，本地与云端同一个函数）、找不到时的原因码与重找、
找到后写回成员配置（12-01 云端首次代录 ``[OPERATOR_LOGIN_MISSING] Express program not found``）。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from companion.express_operator import contract as K
from companion.express_operator import credentials
from companion.express_operator import host as H
from companion.express_operator import program as P
from companion.express_operator.engine import NeedHuman
from companion.express_operator.session import Session


def _exe(folder: Path) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "ExpressI.exe"
    path.write_bytes(b"")
    return str(path)


def _never():
    raise AssertionError("前面已经找到了，不该再查")


# ── 查找顺序 ───────────────────────────────────────────────────────────────
def test_the_documents_year_folder_comes_first(tmp_path):
    year = _exe(tmp_path / "69EXP")
    saved = _exe(tmp_path / "68EXP")
    assert P.find_program(roots=[str(tmp_path / "69EXP")], saved=saved, running=_never, registered=_never) == year


def test_a_saved_program_that_still_exists_comes_before_running_and_registered(tmp_path):
    saved = _exe(tmp_path / "Express")
    assert P.find_program(roots=[str(tmp_path / "data")], saved=saved, running=_never, registered=_never) == saved


def test_the_running_express_of_this_session_is_used_when_the_saved_path_is_gone(tmp_path):
    program = _exe(tmp_path / "Program Files" / "ExpressI")
    found = P.find_program(roots=[str(tmp_path / "ExpressI-Cloud")], saved=str(tmp_path / "ExpressI-Cloud" / "ExpressI.exe"),
                           running=lambda: [program], registered=_never)
    assert found == program


def test_system_registrations_are_the_last_place_looked(tmp_path):
    program = _exe(tmp_path / "Apps" / "Express")
    found = P.find_program(roots=[], saved="", running=lambda: [],
                           registered=lambda: [f'"{program}",0', str(tmp_path / "gone" / "ExpressI.exe")])
    assert found == program


def test_nothing_found_is_an_empty_answer_and_other_programs_never_count(tmp_path):
    other = tmp_path / "SQL" / "sqlservr.exe"
    other.parent.mkdir()
    other.write_bytes(b"")
    assert P.find_program(roots=[str(tmp_path)], saved=str(other), running=lambda: [str(other)],
                          registered=lambda: [str(other)]) == ""


def test_a_failing_probe_does_not_stop_the_next_one(tmp_path):
    program = _exe(tmp_path / "Apps")

    def broken():
        raise OSError("access denied")

    assert P.find_program(roots=[], saved="", running=broken, registered=lambda: [program]) == program


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="Windows 上读真实进程与注册表")
def test_probes_off_windows_find_nothing():
    assert P.running_programs() == [] and P.registered_programs() == []


# ── 本地、云端同一个函数（host.express_program），找到后写回 ─────────────────────
def test_local_keeps_the_year_program_and_writes_nothing_back(tmp_path):
    year = _exe(tmp_path / "69EXP")
    member_exe = _exe(tmp_path / "68EXP")
    saved = []
    settings = SimpleNamespace(express_root=str(tmp_path / "69EXP"), express_exe=member_exe)
    member = SimpleNamespace(profile_id="profile-1")
    assert H.express_program(settings, member, save=lambda *a: saved.append(a)) == year
    assert saved == []  # 成员的程序还在：按年度取的程序不写回（与原来一样）


def test_cloud_finds_the_running_program_and_writes_it_back_once(tmp_path):
    program = _exe(tmp_path / "Program Files" / "ExpressI")
    stale = str(tmp_path / "ExpressI-Cloud" / "ExpressI.exe")
    settings = SimpleNamespace(express_root=str(tmp_path / "ExpressI-Cloud"), express_exe=stale)
    member = SimpleNamespace(profile_id="cloud-erp", update=lambda **kw: member.__dict__.update(kw))
    saved = []

    def find(**kw):
        return P.find_program(**kw, running=lambda: [program], registered=lambda: [])

    assert H.express_program(settings, member, find=find, save=lambda *a: saved.append(a)) == program
    assert saved == [("cloud-erp", program)] and member.express_exe == program


def test_the_same_finder_serves_cloud_members_and_operator_entry(tmp_path, monkeypatch):
    """云端建成员（cloud_members.sync）与代录（host.express_program）用的是同一个 find_program。"""
    from companion.cloud_link import cloud_members

    calls = []
    monkeypatch.setattr(P, "find_program", lambda **kw: calls.append(kw) or "")
    H.express_program(SimpleNamespace(express_root="R", express_exe=""))
    assert calls == [{"roots": ["R"], "saved": ""}]
    assert "find_program" in Path(cloud_members.__file__).read_text(encoding="utf-8")


def test_profile_store_writes_only_the_program_path(tmp_path):
    from companion.profile_store import ProfileStore, ProfileStoreError

    import base64

    class _Protector:
        def protect(self, value):
            return "dpapi-current-user:v1:" + base64.b64encode(value[::-1].encode()).decode()

        def unprotect(self, value):
            return base64.b64decode(value.split(":", 2)[2]).decode()[::-1]

    store = ProfileStore.load(tmp_path / "companion.json", protector=_Protector())
    cfg = store.new_runtime_config()
    cfg.update(bearer_token="exp_X_y", account_dir="D:\\b", account_set="D:\\b", express_exe="D:\\old\\ExpressI.exe",
               profile_id="p1")
    store.save_profile(cfg)
    ProfileStore.load(tmp_path / "companion.json", protector=_Protector()).set_express_exe("p1", "C:\\E\\ExpressI.exe")
    again = ProfileStore.load(tmp_path / "companion.json", protector=_Protector()).runtime_config("p1")
    assert again.express_exe == "C:\\E\\ExpressI.exe" and again.bearer_token == "exp_X_y" and again.account_dir == "D:\\b"
    with pytest.raises(ProfileStoreError):
        store.set_express_exe("nobody", "x")


def test_writing_the_program_path_back_keeps_what_another_holder_just_changed(tmp_path):
    """写回 Express 程序路径只改这一项：手里这份是早先读的，别处（设置页、托盘）刚改过的暂停、全局设置不能被它整份盖回去
    （12-27 整批审查 O8；同 ``set_paused`` / ``set_device_state`` 的写法）。"""
    import base64

    from companion.profile_store import ProfileStore

    class _Protector:
        def protect(self, value):
            return "dpapi-current-user:v1:" + base64.b64encode(value[::-1].encode()).decode()

        def unprotect(self, value):
            return base64.b64decode(value.split(":", 2)[2]).decode()[::-1]

    path = tmp_path / "companion.json"
    store = ProfileStore.load(path, protector=_Protector())
    cfg = store.new_runtime_config()
    cfg.update(bearer_token="exp_X_y", account_dir="D:\\b", account_set="D:\\b", profile_id="p1")
    store.save_profile(cfg)
    stale = ProfileStore.load(path, protector=_Protector())             # 代录那边早先读的一份
    ProfileStore.load(path, protector=_Protector()).set_paused("p1", True)   # 别处刚改
    stale.set_express_exe("p1", "C:\\E\\ExpressI.exe")
    again = ProfileStore.load(path, protector=_Protector()).runtime_config("p1")
    assert again.express_exe == "C:\\E\\ExpressI.exe" and again.paused is True


# ── 开 Express 前：程序不在了就重找；找不到是 program_missing，不是 login_missing ──────────────
class _Desk:
    express_exe = ""


def _session(exe, **kw):
    recipe = SimpleNamespace(login={"verified": True}, data={})
    launched = []
    s = Session(_Desk(), recipe, express_exe=exe, account_dir="D:\\c\\TEST", company_name="", credential_target="t",
                launch=lambda path: launched.append(path) or 0, sleep=lambda _s: None, **kw)
    s.stage = lambda: "login"
    return s, launched


def test_a_missing_program_is_its_own_reason_and_stops_the_whole_task(monkeypatch, tmp_path):
    monkeypatch.setattr(credentials, "exists", lambda _t: True)
    s, launched = _session(str(tmp_path / "gone" / "ExpressI.exe"), relocate=lambda: "")
    with pytest.raises(NeedHuman) as e:
        s._start_express()
    assert e.value.reason == "program_missing" and launched == []
    assert K.level("program_missing") == K.HUMAN and "program_missing" in K.BATCH_STOPPERS


def test_a_program_that_moved_is_found_again_before_starting(monkeypatch, tmp_path):
    monkeypatch.setattr(credentials, "exists", lambda _t: True)
    program = _exe(tmp_path / "new")
    s, launched = _session(str(tmp_path / "gone" / "ExpressI.exe"), relocate=lambda: program)
    s._start_express()
    assert launched == [program] and s.express_exe == program and s.desk.express_exe == program


def test_login_not_set_up_is_still_login_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(credentials, "exists", lambda _t: False)
    s, launched = _session(_exe(tmp_path / "E"), relocate=_never)
    with pytest.raises(NeedHuman) as e:
        s._start_express()
    assert e.value.reason == "login_missing" and launched == []


# ── 程序不在数据目录里：起始位置与公司登记表看数据根 ────────────────────────────
def _registry(folder: Path) -> None:
    (folder / "secure").mkdir(parents=True, exist_ok=True)
    (folder / "secure" / "SCCOMP.DBF").write_bytes(b"")


def test_express_starts_in_its_own_year_folder_when_it_has_the_registry(tmp_path):
    year = tmp_path / "69EXP"
    exe = _exe(year)
    _registry(year)
    s, _ = _session(exe, express_root=str(tmp_path / "other"))
    assert s.workdir(exe) == str(year)


def test_express_installed_elsewhere_starts_in_the_data_root(tmp_path):
    exe = _exe(tmp_path / "Program Files" / "ExpressI")
    data = tmp_path / "ExpressI-Cloud"
    _registry(data)
    s, _ = _session(exe, express_root=str(data))
    assert s.workdir(exe) == str(data)
    s2, _ = _session(exe, express_root="")
    assert s2.workdir(exe) == str(Path(exe).parent)


def test_company_row_falls_back_to_the_data_root_registry(monkeypatch, tmp_path):
    from companion import account_probe

    exe = str(tmp_path / "Program Files" / "ExpressI.exe")
    data = str(tmp_path / "ExpressI-Cloud")
    seen = []

    def probe(root, include_details=False):
        seen.append(root)
        if root != data:
            raise FileNotFoundError(root)
        return [SimpleNamespace(path="D:\\c\\TEST", row=4, name="Z1")]

    monkeypatch.setattr(account_probe, "probe_account_sets", probe)
    s, _ = _session(exe, express_root=data)
    assert s._registry_target() == (4, "Z1") and seen == [data]  # 程序文件夹里没有登记表：读数据根


def test_a_program_folder_with_its_own_registry_is_the_only_list_read(monkeypatch, tmp_path):
    """本地：程序所在年度文件夹有登记表、但没登记这本账套 → 请人选（不拿数据根那份登记表的行号去点这个程序的列表）。"""
    from companion import account_probe

    year = tmp_path / "70EXP"
    exe = _exe(year)
    _registry(year)
    seen = []
    monkeypatch.setattr(account_probe, "probe_account_sets",
                        lambda root, include_details=False: seen.append(root) or [SimpleNamespace(path="X", row=2, name="A")])
    s, _ = _session(exe, express_root=str(tmp_path / "69EXP"))
    assert s._registry_target() == (0, "") and seen == [str(year)]


def test_a_book_only_the_data_root_registers_is_left_for_a_person_and_express_starts_at_its_own_folder(monkeypatch, tmp_path):
    """12-22 本机实测：Express 列的是程序所在文件夹的登记表，不跟起始位置走。程序文件夹有登记表但没登记这本、数据根登记了
    → 不拿数据根的行号去点（两份差一行就点开另一家），行号 0 请人选，起始位置仍是程序文件夹。"""
    from companion import account_probe

    year, data = tmp_path / "70EXP", tmp_path / "DATA"
    exe = _exe(year)
    _registry(year)
    _registry(data)
    books = {str(year): [SimpleNamespace(path="X", row=2, name="A")],
             str(data): [SimpleNamespace(path="D:\\c\\TEST", row=5, name="Z1")]}
    seen = []
    monkeypatch.setattr(account_probe, "probe_account_sets",
                        lambda root, include_details=False: seen.append(root) or books[root])
    s, _ = _session(exe, express_root=str(data))
    assert s._registry_target() == (0, "") and s.workdir(exe) == str(year)
    assert set(seen) == {str(year)}                                            # 数据根那份没读
    books[str(year)].append(SimpleNamespace(path="D:\\c\\TEST", row=3, name="Z1"))
    assert s._registry_target() == (3, "Z1") and s.workdir(exe) == str(year)   # 程序文件夹登记了：用它的行号


def test_a_running_express_of_another_year_is_never_borrowed(tmp_path):
    """本地：69EXP 的单、成员程序不在了，人开着 70EXP 的 Express（它的文件夹有自己的登记表）→ 不借，报找不到。"""
    other = tmp_path / "70EXP"
    program = _exe(other)
    _registry(other)
    found = P.find_program(roots=[str(tmp_path / "69EXP")], saved=str(tmp_path / "gone" / "ExpressI.exe"),
                           running=lambda: [program], registered=lambda: [program])
    assert found == ""
    # 同一个程序就在这张单的数据根里（年度文件夹本身）照用
    assert P.find_program(roots=[str(other)], saved="", running=lambda: [program], registered=_never) == program


# ── 程序名不固定：云端叫 ExpressI-Cloud.exe（12-01 云端会话里实取） ─────────────────────
@pytest.mark.parametrize("name,ok", [
    ("ExpressI.exe", True), ("expressi.EXE", True), ("ExpressI-Cloud.exe", True), (r"D:\u\ExpressI-Cloud\ExpressI-Cloud.exe", True),
    ("ExpressI_2024.exe", True), ("ExpressInstall.exe", False), ("Express.exe", False), ("ExpressI-Cloud.lnk", False),
    ("sqlservr.exe", False), ("", False)])
def test_express_program_names(name, ok):
    assert P.is_express_name(name) is ok


def test_the_cloud_program_in_the_data_root_is_found_by_its_own_name(tmp_path):
    data = tmp_path / "ExpressI-Cloud"
    data.mkdir()
    program = data / "ExpressI-Cloud.exe"
    program.write_bytes(b"")
    (data / "ExpressInstall.exe").write_bytes(b"")
    found = P.find_program(roots=[str(data)], saved=str(data / "ExpressI.exe"), running=_never, registered=_never)
    assert found == str(program)


def test_expressi_exe_comes_before_other_names_in_the_same_folder(tmp_path):
    data = tmp_path / "69EXP"
    _exe(data)
    (data / "ExpressI-Cloud.exe").write_bytes(b"")
    assert P.find_program(roots=[str(data)], running=_never, registered=_never) == str(data / "ExpressI.exe")


def test_a_running_cloud_express_is_recognised_by_its_name(tmp_path):
    program = tmp_path / "Apps" / "ExpressI-Cloud.exe"
    program.parent.mkdir()
    program.write_bytes(b"")
    assert P.find_program(roots=[], saved="", running=lambda: [str(program)], registered=_never) == str(program)


def test_every_place_that_recognises_express_uses_the_shared_name_check():
    """认窗口、前台守卫、判进程还活着、是否在前台：都用 program.is_express_name，不再写死 expressi.exe。"""
    base = Path(P.__file__).parent
    for name in ("win32_desk.py", "presence.py", "host.py"):
        text = (base / name).read_text(encoding="utf-8")
        assert "is_express_name" in text, name
        assert '== "expressi.exe"' not in text and "!= PROCESS" not in text and "== PROCESS" not in text, name


# ── CC 自己起的 Express 不留残留（12-01 云端启动失败留下两个进程） ─────────────────────────
class _BindDesk:
    express_exe = ""

    def __init__(self):
        self.pid = None

    def bind(self, pid):
        self.pid = pid


def _own_session(monkeypatch, tmp_path, *, alive):
    monkeypatch.setattr(credentials, "exists", lambda _t: True)
    killed, gone = [], []
    recipe = SimpleNamespace(login={"verified": True}, data={})
    s = Session(_BindDesk(), recipe, express_exe=_exe(tmp_path / "E"), account_dir="D:\\c\\TEST", company_name="",
                credential_target="t", launch=lambda _p: 4242, sleep=lambda _s: None,
                terminate=lambda pid: killed.append(pid) or True, alive=alive, on_gone=gone.append)
    s.stage = lambda: "none"
    return s, killed, gone


def test_a_start_that_shows_no_express_window_ends_the_process_it_started(monkeypatch, tmp_path):
    s, killed, gone = _own_session(monkeypatch, tmp_path, alive=lambda _pid: False)
    monkeypatch.setattr(s, "_wait", lambda ok, seconds: False)
    with pytest.raises(NeedHuman) as e:
        s._start_express()
    assert e.value.reason == "login_failed" and killed == [4242] and gone == [4242]
    assert s.pid is None and not s.opened_by_us and 4242 not in __import__("companion.express_operator.session",
                                                                          fromlist=["claimed"]).claimed()


def test_closing_ends_an_own_express_whose_window_never_came(monkeypatch, tmp_path):
    s, killed, gone = _own_session(monkeypatch, tmp_path, alive=lambda _pid: True)
    s._claim(4242)
    s.opened_by_us = True
    s._main = lambda: None
    s._windows = lambda: []
    monkeypatch.setattr(s, "_wait", lambda ok, seconds: ok())
    s.close()
    assert killed == [4242] and s.pid is None


def test_closing_never_ends_an_express_that_entered_the_company(monkeypatch, tmp_path):
    """进过公司的（attached）：主窗关了、提示框（owned）还在时不结束，免得把单断在半截。"""
    s, killed, gone = _own_session(monkeypatch, tmp_path, alive=lambda _pid: True)
    s._claim(4242)
    s.opened_by_us = s.attached = True
    s._main = lambda: None
    s._windows = lambda: [{"owned": True, "title": "Express", "texts": ["บันทึก?"]}]
    s.close()
    assert killed == [] and gone == [] and s.pid is None


def test_closing_does_not_end_an_express_that_already_exited(monkeypatch, tmp_path):
    s, killed, gone = _own_session(monkeypatch, tmp_path, alive=lambda _pid: False)
    s._claim(4242)
    s.opened_by_us = True
    s._main = lambda: None
    s._windows = lambda: []
    s.close()
    assert killed == [] and gone == [4242] and s.pid is None


def test_an_express_cc_did_not_start_is_never_ended(monkeypatch, tmp_path):
    """人 / 登录时自启的 Express（不是 CC 起的、没绑定）：收尾不结束它。"""
    s, killed, gone = _own_session(monkeypatch, tmp_path, alive=lambda _pid: True)
    s._main = lambda: None
    s.close()
    assert killed == [] and gone == []


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="Windows 上会去开真实进程")
def test_terminate_off_windows_does_nothing():
    assert P.terminate_express(4242) is False


# ── 开公司这一段停下时带上当时弹窗的字（12-01 云端停在工作日期一步，日志里看不出是哪个框） ─────────────
class _StuckDesk:
    express_exe = ""

    def __init__(self, windows, refuse=""):
        self.wins, self.refuse, self.pressed = windows, refuse, 0

    def act(self, actions, windows=True):
        if actions[0].get("do") == "windows":
            return {"results": [{"ok": True, "windows": self.wins}]}
        self.pressed += 1
        return {"results": [{"ok": False, "error": self.refuse, "refused": True}] if self.refuse else [{"ok": True}]}


def _stuck(windows, refuse=""):
    recipe = SimpleNamespace(login={"title_contains": "LogIn"},
                             data={"session": {"work_date": "วันที่ทำการ", "company_list": ["ค้นหา"]}})
    desk = _StuckDesk(windows, refuse)
    return Session(desk, recipe, express_exe="", account_dir="D:\\c\\TEST", company_name="", credential_target="t",
                   sleep=lambda _s: None), desk


MAIN = {"title": "Express Accounting", "texts": [], "owned": False, "cls": "Afx:400000:8", "rect": [0, 0, 800, 600],
        "buttons": []}


def test_a_stop_while_opening_reports_the_dialog_and_why_the_button_was_not_pressed():
    box = {"title": "Express", "texts": ["วันที่ทำการ 01/12/2569 ไม่อยู่ในงวดบัญชี", "OK"], "owned": True, "cls": "#32770",
           "rect": [0, 0, 300, 120], "buttons": ["OK"]}
    s, desk = _stuck([MAIN, box], refuse="0 buttons named 'ตกลง'")
    with pytest.raises(NeedHuman) as e:
        s.ensure_open()
    assert e.value.reason == "unknown_screen" and desk.pressed > 0
    assert e.value.detail.startswith("work_date: Express Accounting")
    assert "ไม่อยู่ในงวดบัญชี" in e.value.detail and "[OK]" in e.value.detail and "press: 0 buttons" in e.value.detail


def test_a_stop_on_the_login_window_never_reports_its_fields():
    login = {"title": "เข้าสู่ระบบ/LogIn", "texts": ["BIT9"], "owned": True, "cls": "#32770", "rect": [0, 0, 300, 120],
             "buttons": ["OK", "Cancel"]}
    s, _desk = _stuck([MAIN, login])
    s._login = lambda _login: None
    s.program_ok = lambda: True
    with pytest.raises(NeedHuman) as e:
        s.ensure_open()
    assert e.value.detail.startswith("login:") and "BIT9" not in e.value.detail


# ── 工作日期不在这本账套期间里（12-01 云端旧年度账套：Express 默认填本机今天，弹 Message#.70 / #.71） ─────────
from companion.express_operator.desk import work_date_text  # noqa: E402


@pytest.mark.parametrize("current,day,want", [
    ("20261201", "2021-06-15", "20210615"),      # 云端实取：公历 YYYYMMDD
    ("25691201", "2021-06-15", "25640615"),      # 佛历 YYYYMMDD
    ("01/12/2569", "2021-06-15", "15/06/2564"),  # 佛历 DD/MM/YYYY
    ("01-12-2026", "2021-06-15", "15-06-2021"),
    ("1/12/2026", "2021-06-05", "05/06/2021"),
    ("01/12/69", "2021-06-15", ""),              # 认不出：不猜
    ("", "2021-06-15", ""), ("20261201", "", ""), ("20261201", "bad", "")])
def test_work_date_follows_the_fields_own_format_and_calendar(current, day, want):
    assert work_date_text(current, day) == want


SESSION_MARKS = {"work_date": "วันที่ทำการ", "company_list": ["ค้นหา"],
                 "work_date_refused": ["Message#. 70", "Message#. 71"]}


class _WorkDateExpress:
    """工作日期框 + 两个提示框的小模拟：按确定时日期不在期间（2021–2023）就依次弹 #.71、#.70。"""

    def __init__(self, field="20261201", period=("20210101", "20231231")):
        self.field, self.period, self.msgs, self.fills, self.inside = field, period, [], [], False
        self.express_exe = ""

    def _ok(self):
        if self.period[0] <= self.field <= self.period[1]:
            self.inside = True
        else:
            self.msgs = ["Message#. 71", "Message#. 70"]

    def act(self, actions, windows=True):
        a = actions[0]
        if a["do"] == "windows":
            wins = [MAIN] if self.inside else [MAIN, {"title": "", "texts": ["วันที่ทำการ", self.field, "ตกลง", "..."],
                                                    "owned": True, "cls": "#32770", "buttons": ["ตกลง", "..."]}]
            if self.msgs and not self.inside:
                wins.append({"title": self.msgs[0], "texts": ["วันที่ไม่อยู่ในงวด", "&ตกลง"], "owned": True, "cls": "#32770",
                             "buttons": ["&ตกลง"]})
            return {"results": [{"ok": True, "windows": wins}]}
        if a["do"] == "dialog_button":
            if self.msgs:
                self.msgs.pop(0)
            else:
                self._ok()
            return {"results": [{"ok": True}]}
        if a["do"] == "work_date_fill":
            text = work_date_text(self.field, a["day"])
            self.fills.append(text)
            self.field = text
            self._ok()
            return {"results": [{"ok": True, "filled": text}]}
        raise AssertionError(a)


def _work_session(desk, day):
    recipe = SimpleNamespace(login={"title_contains": "LogIn"}, data={"session": SESSION_MARKS})
    s = Session(desk, recipe, express_exe="", account_dir="D:\\c\\TEST", company_name="", credential_target="t",
                sleep=lambda _s: None)
    s.work_day = day
    s.company_ok = lambda: True
    return s


def test_an_old_ledger_gets_the_batch_date_as_work_date_and_opens():
    desk = _WorkDateExpress()
    s = _work_session(desk, "2021-06-15")
    s.ensure_open()
    assert desk.fills == ["20210615"] and s.attached


def test_a_work_date_inside_the_period_is_left_as_express_set_it():
    desk = _WorkDateExpress(field="20261201", period=("20260101", "20261231"))
    s = _work_session(desk, "2026-11-30")
    s.ensure_open()
    assert desk.fills == [] and s.attached  # 本地当年度账套：照旧只按确定，不改工作日期


def test_a_date_still_refused_after_one_change_stops_with_expresss_words():
    desk = _WorkDateExpress()
    s = _work_session(desk, "2024-06-15")  # 本批日期也不在 2021–2023 里（预检本该拦下；这里兜底）
    with pytest.raises(NeedHuman) as e:
        s.ensure_open()
    assert e.value.reason == "period_outside" and desk.fills == ["20240615"]
    assert "20240615" in e.value.detail and "วันที่ไม่อยู่ในงวด" in e.value.detail


def test_no_document_date_means_no_guessing():
    s = _work_session(_WorkDateExpress(), "")
    with pytest.raises(NeedHuman) as e:
        s.ensure_open()
    assert e.value.reason == "period_outside"


def test_the_batch_gives_the_first_unfinished_documents_date_before_opening():
    from companion.express_operator import batch as Bt

    opened = []
    session = SimpleNamespace(work_day="", ensure_open=lambda: opened.append(session.work_day))
    docs = [SimpleNamespace(status=K.SAVED, draft={"date": "2021-06-01"}),
            SimpleNamespace(status=K.PENDING, draft={"date": "2021-06-15"})]
    runner = SimpleNamespace(session=session, state=SimpleNamespace(docs=docs), _fresh=True, _left_pid=None, _pid=None, engine=SimpleNamespace())
    Bt.Runner._open(runner)
    assert opened == ["2021-06-15"]


def test_a_work_date_field_not_ready_yet_is_tried_again():
    desk = _WorkDateExpress()
    real = desk.act
    tries = []

    def act(actions, windows=True):
        if actions[0]["do"] == "work_date_fill" and not tries:
            tries.append(1)
            return {"results": [{"ok": False, "error": "0 work date windows", "refused": True}]}
        return real(actions, windows)

    desk.act = act
    s = _work_session(desk, "2021-06-15")
    s.ensure_open()
    assert tries == [1] and desk.fills == ["20210615"] and s.attached


def test_backfilling_last_years_ledger_after_new_year_opens_with_the_document_date():
    """跨年后补录上一年的单（本地、云端都会碰到）：2026 年度账套，本机今天 2027-02-03 不在期间里，单据日期 2026-12-20 在期间里
    → 改工作日期为单据日期后进公司。"""
    desk = _WorkDateExpress(field="20270203", period=("20260101", "20261231"))
    s = _work_session(desk, "2026-12-20")
    s.ensure_open()
    assert desk.fills == ["20261220"] and s.attached
