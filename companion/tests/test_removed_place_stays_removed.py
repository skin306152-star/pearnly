"""移除的「Express 位置」移除了就不再回来（12-15 测试机 2 真机缺陷）。

实况：设置里移除 ``\\\\srv\\d$\\ACCOUNT`` 后心跳只报 42 套；半分钟后「改连」，新成员照抄 ``express_machine.machine_roots``
（全部成员数据根的并集），已移除位置下的年度又回来，位置清单也复活，634 套报到了真实租户。
根因（本机复现）：取任务线程手里的成员记录 / 配置副本是启动时读的，``ProfileStore`` 存一个成员时把手里**整份**成员列表
写回，别的成员与它自己的旧数据根都被盖回去；``set_paused`` / ``set_device_state`` / ``remove_profile`` 连全局设置也整份写。
修法按类：存盘先重读、只换这一个成员；位置几项只由位置操作写；并集只取此刻位置里的；心跳前跟上文件里的位置。
"""
from types import SimpleNamespace

from src.companion import desktop_settings, express_machine, pairing_flow, worker
from src.companion.express_machine import machine_roots
from src.companion.profile_store import ProfileStore
from tests.test_desktop_settings import _Protector, _settings

P, D = r"P:\69EXP", "\\\\srv\\d$\\ACCOUNT"
D70 = D + r"\70EXP"


def _member(store, url, token, state=""):
    cfg = store.new_runtime_config()
    cfg.update(backend_url=url, bearer_token=token, account_dir=D70 + r"\TEST", account_set=D70 + r"\TEST",
               express_root=D70, authorized_roots=[D70, P], pearnly_account="a@b.c", paired=True)
    store.save_profile(cfg)
    if state:
        store.set_device_state(cfg.profile_id, state)
    return cfg.profile_id


def _machine(tmp_path, monkeypatch):
    monkeypatch.setenv("PEARNLY_FOLDER_STATE_DIR", str(tmp_path / "folders"))
    store = ProfileStore.load(tmp_path / "companion.json", protector=_Protector())
    cowork = _member(store, "https://testcowork.pearnly.com", "exp_endpoint-1_secret")
    erp = _member(store, "https://testerp.pearnly.com", "exp_endpoint-2_secret", "rejected")   # 停用的那个
    store.set_places([P, D])
    monkeypatch.setattr(express_machine, "probe_account_sets", lambda root, include_details=True: [])
    monkeypatch.setattr(desktop_settings, "places_roots", lambda places: [P])
    monkeypatch.setattr(desktop_settings, "gone_test", lambda: (lambda root: False))
    monkeypatch.setattr(worker, "_share_roots", lambda cfg, added: None)
    monkeypatch.setattr(desktop_settings.master_refresh, "rescan_soon", lambda: None)
    return store, cowork, erp


def _load(store):
    return ProfileStore.load(store.path, protector=_Protector())


def _all_roots(store):
    return [root for record in _load(store).profiles for root in express_machine.member_roots(record)]


def test_remove_then_stale_writers_then_switch_site_does_not_bring_the_place_back(tmp_path, monkeypatch):
    store, cowork, erp = _machine(tmp_path, monkeypatch)
    # 取任务线程：移除之前读的（协作式重启，这一拍还没做完）；托盘手里也有一份旧的
    worker_store = _load(store)
    worker_cfg = worker_store.runtime_config(cowork)
    erp_cfg = worker_store.runtime_config(erp)
    tray_store = _load(store)

    assert _settings(store).remove_place(D, "zh")["ok"] is True
    # 移除对这台电脑上所有成员生效（停用的也改）
    assert machine_roots(_load(store)) == [P] and all(root == P for root in _all_roots(store))
    assert _load(store).global_settings.express_places == (P,)

    # 旧副本存盘（账套名同步之类）、旧副本心跳补数据根、旧 store 标密钥状态 / 暂停：都不把移除了的带回来
    worker_cfg.update(account_company="Acme").save()
    worker._adopt_machine_roots(erp_cfg)
    assert worker.scan_roots(erp_cfg, list(erp_cfg.authorized_roots)) == [P]   # 这一拍也不扫已移除的
    tray_store.set_device_state(erp, "superseded")
    tray_store.set_paused(cowork, False)
    fresh = _load(store)
    assert machine_roots(fresh) == [P]
    assert fresh.global_settings.express_places == (P,) and D in fresh.global_settings.places_removed
    assert fresh.runtime_config(cowork).account_company == "Acme"          # 旧副本自己的改动照常写
    assert fresh.runtime_config(erp).device_state == "superseded"

    # 改连：新成员照抄的数据根里没有已移除的；原来的成员删掉后也不被旧副本加回
    copied = []

    def paired(_store, code, roots, profile_id, lang):
        copied.append(list(roots))
        cfg = _store.new_runtime_config()
        cfg.update(backend_url="https://erpcowork.example", bearer_token="exp_c_s", account_dir=P + r"\ACME",
                   account_set=P + r"\ACME", express_root=roots[0], authorized_roots=list(roots), paired=True)
        _store.save_profile(cfg)
        return SimpleNamespace(ok=True, error_key="", error_fmt={})

    monkeypatch.setattr(pairing_flow, "run", paired)
    settings = _settings(store, leave=lambda url, token: True)
    assert settings.pair("exp_c_s@erpcowork.example", "zh", switch=True)["ok"] is True
    assert copied == [[P]]
    worker_cfg.update(account_company="Acme 2").save()   # 已删的成员：旧副本存盘不写回
    after = _load(store)
    assert cowork not in [record.profile_id for record in after.profiles]
    assert machine_roots(after) == [P] and after.global_settings.express_places == (P,)
    # 重启（重新读文件）照旧
    assert settings.snapshot()["express_roots"] == [P]


def test_a_member_record_still_holding_a_removed_year_is_not_copied(tmp_path, monkeypatch):
    # 并集只取此刻位置里的：成员记录里留着的（旧版本写的、核不了的）不进新成员、不进补数据根
    store, cowork, erp = _machine(tmp_path, monkeypatch)
    store.remove_place(D)   # 只改清单，成员记录不动
    fresh = _load(store)
    assert machine_roots(fresh) == [P]
    assert D70 in _all_roots(store)
    # 还没有位置清单（读文件时换算之前、测试替身）不筛
    legacy = SimpleNamespace(profiles=fresh.profiles, global_settings=SimpleNamespace(express_places=()))
    assert set(machine_roots(legacy)) == {D70, P}


def test_adding_a_place_still_reaches_every_member(tmp_path, monkeypatch):
    # 同类：添加位置也写进每个成员（停用的也写），先写成员再加清单的顺序不被新的筛法吃掉
    store, cowork, erp = _machine(tmp_path, monkeypatch)
    store.set_places([P])
    monkeypatch.setattr(desktop_settings, "places_roots", lambda places: [r"T:\ACCOUNT\EXP70"] if r"T:\ACCOUNT" in places else [P])
    assert _settings(store).add_place(r"T:\ACCOUNT", "zh")["ok"] is True
    fresh = _load(store)
    assert fresh.global_settings.express_places == (P, r"T:\ACCOUNT")
    for record in fresh.profiles:
        assert r"T:\ACCOUNT\EXP70" in express_machine.member_roots(record)
    assert r"T:\ACCOUNT\EXP70" in machine_roots(fresh)


def test_a_rekey_of_a_member_removed_meanwhile_is_a_failure_not_a_success(tmp_path, monkeypatch):
    # 存盘不把别处刚删的成员写回，且回读得出它已不在（pairing.pair 据此报 pair_err_profile_save，不回成功）
    store, cowork, erp = _machine(tmp_path, monkeypatch)
    stale = _load(store)
    _load(store).remove_profile(cowork)
    cfg = stale.runtime_config(cowork)
    stale.save_profile(cfg)
    assert cowork not in [record.profile_id for record in _load(store).profiles]
    assert cowork not in [record.profile_id for record in stale.profiles]
