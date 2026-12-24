"""账套所在的服务器关着时照样连得上（D-107，12-25 真机：夜里服务器关了，被移除的电脑点【连接】报「配对失败」）。

配对只认电脑；账套读不到是连上之后的另一种状态。覆盖：换密钥 / 被移除后重连、首次配对、断开后重连、重装后只剩位置、
服务器回来后自己补上默认账套。``\\\\server`` 是这会儿关着的服务器（关卡换成不碰网络的替身）。
"""
import json
from types import SimpleNamespace

import pytest

from src.companion import (device_link, express_machine, master_refresh, pairing, pairing_flow, scan_pace, worker)
from src.companion.account_probe import AccountSet, RegistryUnavailable
from src.companion.profile_store import ProfileStore, ProfileStoreError
from test_stale_roots import OFFLINE, _Protector, _load, _settings, _store

BOOK = OFFLINE + r"\ACME"
SITE = "@testcowork.pearnly.com"


@pytest.fixture
def net(tmp_path, monkeypatch):
    """``down``：服务器关着；``sent``：配对时发给 Pearnly 的上报；``touched``：碰过哪些数据根的登记表。"""
    net = SimpleNamespace(down=True, sent=[], touched=[], sets=[], locked=False)
    monkeypatch.setattr(scan_pace, "GATE", scan_pace.HostGate(lambda path: not (net.down and "server" in path.lower()),
                                                              fresh_seconds=0, backoff=(0.0,)))
    monkeypatch.setenv("PEARNLY_FOLDER_STATE_DIR", str(tmp_path / "folders"))

    class Client:
        def __init__(self, cfg):
            self.cfg = cfg

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def health(self, **report):
            net.sent.append(report)
            return {"ok": True, "connection": {"endpoint_id": "CWEC-1", "endpoint_name": "Express"}}

    def probe(root, **_kw):
        net.touched.append(root)
        if net.locked:
            raise RegistryUnavailable("held")
        return list(net.sets)

    monkeypatch.setattr(pairing, "QueueClient", Client)
    monkeypatch.setattr(pairing.autostart, "enable", lambda: None)
    monkeypatch.setattr(pairing, "with_identity", lambda rows: rows)
    monkeypatch.setattr(pairing_flow.pairing, "connection_kind", lambda token, cfg: "express")
    monkeypatch.setattr(pairing_flow, "probe_account_sets", probe)
    monkeypatch.setattr(pairing, "probe_account_sets", probe)
    monkeypatch.setattr(pairing_flow, "probe_default_accounts", lambda path: {})
    monkeypatch.setattr(express_machine, "places_roots", lambda places: [])
    monkeypatch.setattr(device_link.ANNOUNCER, "forget", lambda token: None)
    return net


def _member(tmp_path, *authorized):
    roots = SimpleNamespace(acme=BOOK, books=str(tmp_path / "local"))
    store, (member,) = _store(tmp_path, roots, ("exp_CWEC-1_old", OFFLINE, [OFFLINE, *authorized]))
    cfg = store.runtime_config(member)
    cfg.update(endpoint_id="CWEC-1", revenue_acc="4999", account_set_row=7, device_state="superseded")
    store.save_profile(cfg)
    return _load(store.path), member


def test_a_removed_computer_connects_again_while_the_server_is_off(tmp_path, net):
    store, member = _member(tmp_path)
    settings = _settings(store)

    assert settings.pair("exp_CWEC-1_new" + SITE, "zh") == {"ok": True, "profiles_changed": True}

    after = _load(store.path)
    cfg = after.runtime_config(member)
    assert len(after.profiles) == 1 and cfg.bearer_token == "exp_CWEC-1_new" and cfg.device_state == ""
    # 只换密钥：默认账套、行号、人工改过的科目、数据根都不变；名单不报，服务端留着上一份；不去碰关着的服务器
    assert (cfg.account_dir, cfg.account_set, cfg.account_set_row, cfg.revenue_acc) == (BOOK, BOOK, 7, "4999")
    assert cfg.express_root == OFFLINE and cfg.authorized_roots == (OFFLINE,)
    assert net.sent[0]["account_sets"] is None and net.sent[0]["account_sets_unchanged"] is True
    assert net.touched == []
    assert settings.snapshot()["express_offline"] is True


def test_a_registry_held_by_express_does_not_stop_the_new_key_either(tmp_path, net):
    store, member = _member(tmp_path)
    net.down, net.locked = False, True
    assert _settings(store).pair("exp_CWEC-1_new" + SITE, "zh")["ok"] is True
    assert _load(store.path).runtime_config(member).account_dir == BOOK


def test_a_new_key_never_moves_the_member_to_another_book_when_its_own_cannot_be_checked(tmp_path, net):
    """登记表在本机读得到、账套自己在关着的服务器上：原来会换成名单里第一份够得到的。"""
    local = tmp_path / "local" / "70EXP"
    (local / "OTHER").mkdir(parents=True)
    roots = SimpleNamespace(acme=BOOK, books=str(tmp_path / "local"))
    store, (member,) = _store(tmp_path, roots, ("exp_CWEC-1_old", str(local), [str(local)]))
    net.sets = [AccountSet("O", "OTHER", "Other", str(local / "OTHER"), "", True, 1),
                AccountSet("A", "ACME", "Acme", BOOK, "", False, 2)]
    assert pairing_flow.run(store, "exp_CWEC-1_new" + SITE, roots=[], profile_id=member, lang="zh").ok
    assert _load(store.path).runtime_config(member).account_dir == BOOK


def test_a_new_key_with_another_root_out_of_reach_does_not_send_a_short_list(tmp_path, net):
    local = tmp_path / "local" / "70EXP"
    (local / "ACME").mkdir(parents=True)
    book = str(local / "ACME")
    roots = SimpleNamespace(acme=book, books=str(tmp_path / "local"))
    store, (member,) = _store(tmp_path, roots, ("exp_CWEC-1_old", str(local), [str(local), OFFLINE]))
    net.sets = [AccountSet("A", "ACME", "Acme", book, "", True, 1)]
    assert pairing_flow.run(store, "exp_CWEC-1_new" + SITE, roots=[], profile_id=member, lang="zh").ok
    assert net.sent[0]["account_sets"] is None and net.sent[0]["account_sets_unchanged"] is True
    assert net.touched == [str(local)]


@pytest.mark.parametrize("code", ["exp_CWEC-2_new", "pcc_device_new"])
def test_after_a_disconnect_the_computer_connects_with_its_folders(tmp_path, net, code):
    store, member = _member(tmp_path)
    settings = _settings(store)
    settings.disconnect(member)

    assert settings.pair(code + "@site.pearnly.com", "zh")["ok"] is True

    after = _load(store.path)
    record = after.profiles[0]
    assert (record.kind, record.account_dir, record.authorized_roots) == ("express", "", (OFFLINE,))


@pytest.mark.parametrize("code", ["exp_CWEC-2_new", "pcc_device_new"])
def test_after_a_reinstall_only_the_place_is_known_and_it_still_connects(tmp_path, net, code):
    store = _load(tmp_path / "companion.json")
    store.add_place(r"\\server\ACC")
    assert _settings(store).pair(code + "@site.pearnly.com", "zh")["ok"] is True
    record = _load(store.path).profiles[0]
    assert record.kind == "express" and record.authorized_roots == ()


def test_the_config_of_a_member_without_a_book_opens_in_an_older_version(tmp_path, net):
    store = _load(tmp_path / "companion.json")
    store.add_place(r"\\server\ACC")
    _settings(store).pair("exp_CWEC-2_new" + SITE, "zh")
    row = json.loads(store.path.read_text(encoding="utf-8"))["profiles"][0]
    assert row["kind"] == "folder" and row["pool"] is True   # 旧版：没有账套的 Express 成员会判配置坏掉
    row["waiting_account"] = False
    raw = json.loads(store.path.read_text(encoding="utf-8"))
    raw["profiles"] = [{**row, "kind": "express"}]
    store.path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ProfileStoreError):   # 真缺账套的坏记录照旧拦
        ProfileStore.load(store.path, protector=_Protector())


def test_a_wrong_key_is_still_refused_while_the_server_is_off(tmp_path, net, monkeypatch):
    store, member = _member(tmp_path)
    monkeypatch.setattr(pairing, "_report_with_retry", lambda cfg, **kw: {"ok": False})
    assert _settings(store).pair("exp_CWEC-1_new" + SITE, "zh")["ok"] is False
    assert _load(store.path).runtime_config(member).bearer_token == "exp_CWEC-1_old"


def test_the_default_book_is_settled_once_it_can_be_read(tmp_path, net):
    store = _load(tmp_path / "companion.json")
    store.add_place(r"\\server\ACC")
    _settings(store).pair("exp_CWEC-2_new" + SITE, "zh")
    store = _load(store.path)
    cfg = store.runtime_configs()[0]
    worker._settle_account(cfg, [])
    assert cfg.account_dir == ""
    rows = [{"path": OFFLINE + r"\RO", "root": OFFLINE, "writable": False, "row": 1},
            {"path": BOOK, "root": OFFLINE, "writable": True, "row": 2, "company": "Acme", "mapping": {"ar_acc": "1130"}}]
    worker._settle_account(cfg, rows)
    saved = _load(store.path).profiles[0]
    assert (saved.account_dir, saved.account_set, saved.express_root, saved.account_set_row, saved.ar_acc) == (
        BOOK, BOOK, OFFLINE, 2, "1130")
    worker._settle_account(cfg, [{**rows[1], "path": OFFLINE + r"\OTHER"}])
    assert cfg.account_dir == BOOK   # 定过的不再换


def test_a_place_whose_server_comes_back_is_searched_at_the_next_look(tmp_path, net, monkeypatch):
    """每天一次的找新年度刚好碰上服务器关着：回来后下一眼就找，不等第二天；关着期间不反复找别的位置。"""
    import time

    from test_account_index import _data_root

    year = _data_root(tmp_path / "69EXP", ["X"])
    place, searched = r"\\server\ACC", []
    monkeypatch.setattr(express_machine, "places_roots",
                        lambda places: searched.append(list(places)) or ([] if net.down else [str(year)]))
    master_refresh._reset_for_tests()

    def look(newer):
        master_refresh_payload = master_refresh.request_master("", "", newer_than=newer, discover=(place,))
        for _ in range(200):
            if not any(item.running for item in master_refresh._refreshes.values()):
                break
            time.sleep(0.02)
        for item in master_refresh._refreshes.values():
            item.checked_at = 0.0
        return master_refresh_payload

    look(0.0)
    first, version = look(0.0)
    assert first["away"] == [place] and first["account_sets"] == [] and "accounts" not in first
    look(version)
    assert len(searched) == 1
    net.down = False
    look(version)
    found, _version = look(version)
    assert [row["code"] for row in found["account_sets"]] == ["X"] and found["roots"] == [str(year)]
    master_refresh._reset_for_tests()


def test_a_server_that_just_came_back_is_searched_again_before_deciding_there_is_no_express(tmp_path, net, monkeypatch):
    """查找时服务器还不在、配对那一下它回来了：再找一遍，不存成只读成员。"""
    store = _load(tmp_path / "companion.json")
    store.add_place(r"\\server\ACC")
    settings = _settings(store)
    scan_pace.GATE.reachable(r"\\server\ACC", retry=True)
    net.down = False
    settings._detected = []
    monkeypatch.setattr(pairing_flow, "places_roots", lambda places: [OFFLINE])
    net.sets = [AccountSet("A", "ACME", "Acme", BOOK, "", True, 1)]
    monkeypatch.setattr(pairing.Path, "exists", lambda path: True)
    assert settings.pair("exp_CWEC-2_new" + SITE, "zh")["ok"] is True
    record = _load(store.path).profiles[0]
    assert (record.kind, record.account_dir) == ("express", BOOK)


def test_places_can_be_changed_while_a_member_waits_for_its_book(tmp_path, net, monkeypatch):
    store = _load(tmp_path / "companion.json")
    for place in (r"\\server\ACC", r"\\server\OLD"):
        store.add_place(place)
    settings = _settings(store)
    settings.pair("exp_CWEC-2_new" + SITE, "zh")
    assert settings.remove_place(r"\\server\OLD", "zh")["ok"] is True
    assert _load(store.path).global_settings.express_places == (r"\\server\ACC",)
    # 有数据根、登记表读不到：照样改得动
    fresh = _load(store.path)
    cfg = fresh.runtime_configs()[0]
    cfg.update(authorized_roots=[OFFLINE], express_root=OFFLINE).save()
    monkeypatch.setattr(express_machine, "probe_account_sets",
                        lambda root, **kw: (_ for _ in ()).throw(RegistryUnavailable("held")))
    assert express_machine.apply_roots(_load(store.path), [OFFLINE]) == 1
    assert express_machine.apply_roots(_load(store.path), [OFFLINE], [OFFLINE]) == 1
    assert _load(store.path).profiles[0].waiting_account is True


def test_two_waiting_members_with_different_places_do_not_share_a_scan():
    one = master_refresh._key("", "", False, [], ("S:\\A",))
    assert one != master_refresh._key("", "", False, [], ("S:\\B",))


def test_a_drive_that_is_not_mapped_now_counts_as_away(monkeypatch):
    gate = scan_pace.HostGate(lambda path: True, drive_type=lambda drive: 1)
    monkeypatch.setattr(scan_pace, "GATE", gate)
    assert express_machine.place_away("S:\\ACC") is True   # 「找不到路径」不是网络错误，关卡放行，盘符却不在
    assert gate.down("S:\\ACC") is True


@pytest.mark.parametrize("master, listed", [
    (None, None),                                                       # 还没扫完
    ({"account_sets": [], "unread_roots": [OFFLINE]}, None),            # 服务器不在
    ({"account_sets": [], "away": [OFFLINE]}, None),                    # 位置所在的服务器不在
    ({"account_sets": []}, []),                                         # 都读到了，真的一份都没有
])
def test_the_heartbeat_does_not_wipe_the_list_it_cannot_read(tmp_path, net, monkeypatch, master, listed):
    store = _load(tmp_path / "companion.json")
    store.add_place(r"\\server\ACC")
    _settings(store).pair("exp_CWEC-2_new" + SITE, "zh")
    cfg = _load(store.path).runtime_configs()[0]
    monkeypatch.setattr(worker.projection_refresh, "collect_endpoint", lambda *a, **k: (master, 1.0, ""))
    monkeypatch.setattr(worker.projection_refresh, "load_account_sets", lambda *a, **k: None)
    sent = []
    qc = SimpleNamespace(health=lambda **report: sent.append(report) or {"ok": True})
    worker._run_periodic(cfg, qc, {})
    assert sent[0]["account_sets"] == listed and sent[0]["account_sets_unchanged"] is (listed is None)
