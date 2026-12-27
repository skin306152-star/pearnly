"""Versioned multi-Profile configuration for the Windows Companion.

The JSON file contains only DPAPI ciphertext. Plain bearer tokens exist only in
the runtime ``CompanionConfig`` objects handed to the scheduler.
"""

from __future__ import annotations

import json

import ntpath
import os
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Optional

from . import channel as channels

from .config import CONFIG_FILE, CompanionConfig
from .logger import get_logger
from .token_protector import (
    ProfileStoreError,
    TokenProtector,
    UnavailableProtector,
    WindowsCurrentUserProtector,
    default_protector,
)

_log = get_logger(__name__)
log = _log   # 日志文件只挂在 pearnly_companion 下：原来按模块名另建的日志器写的行哪个文件里都没有（11-09）

SCHEMA_VERSION = 4
SUPPORTED_SCHEMA_VERSIONS = frozenset({2, 3, SCHEMA_VERSION})
ACCOUNT_MAP_KEYS = (
    "revenue_acc",
    "ar_acc",
    "vat_output_acc",
    "fallback_acc",
    "ap_acc",
    "vat_input_acc",
)


# 「Express 位置」几项只由位置操作（set_places / add_place / remove_place / fill_default_places / set_place_channels，
# 都在锁里重读文件再改）写；成员存盘一律沿用文件里此刻的值，旧副本不把移除了的位置、墓碑写回去（12-15 测试机 2）
PLACE_FIELDS = ("express_places", "places_touched", "places_removed", "place_channels")

@dataclass(frozen=True)
class GlobalSettings:
    backend_url: str
    poll_interval_ms: int
    debug_mode: bool
    dpi_simulation: Optional[float]
    log_level: str
    max_retry: int
    companion_id: str
    heartbeat_interval_s: int
    autostart: bool
    ui_lang: str
    # CC 开着时保持电脑唤醒（默认开）/ 用电池时也保持（默认关，用户 10-18 定，D8）（keep_awake.py）；
    # keep_awake_on_battery_set：用电池那个开关用户亲手改过（from_dict 据此区分「没设过 = 用默认」与「用户设过」）
    keep_awake: bool = True
    keep_awake_on_battery: bool = False
    keep_awake_on_battery_set: bool = False
    # 这台电脑的「Express 位置」（express_places，用户 10-24）：只读这些盘 / 文件夹下的 Express，Cowork 与 ERP 成员共用
    express_places: tuple = ()
    # 每个位置给哪几种成员读（place_channels，11-07 共用电脑隔离）：((位置, (通道, ...)), ...)，见 express_places 文件头
    place_channels: tuple = ()
    # 位置清单用户亲手加 / 删过（12-03 测试机2 首装：用户加 DEMOVDO、删 P:\\ 后被之后结束的全机查找整份写回 P:\\）：
    # 之后第一次装的自动默认（fill_default_places）不再写；places_removed = 用户删掉的位置（墓碑），自动默认不再加回
    places_touched: bool = False
    places_removed: tuple = ()

    @classmethod
    def from_config(cls, cfg: CompanionConfig) -> "GlobalSettings":
        return cls(**{field.name: getattr(cfg, field.name) for field in fields(cls)})

    @classmethod
    def from_dict(cls, raw: dict) -> "GlobalSettings":
        defaults = cls.from_config(CompanionConfig())
        values = asdict(defaults)
        for field in fields(cls):
            if field.name in raw:
                values[field.name] = raw[field.name]
        # 1.4.2–1.6 的「常驻模式」（always_on）里防睡眠那一半就是现在的 keep_awake：开着的照旧开着（新默认本来也是开）；
        # 旧键不在白名单里，下次写回时丢掉（ADR-021 第 58 条）
        if "keep_awake" not in raw and raw.get("always_on") is True:
            values["keep_awake"] = True
        # 「用电池时也保持」10-18 起默认关（D8）。之前每次存盘都把整份全局设置写进文件，文件里的 keep_awake_on_battery
        # 是用户亲手开的还是默认值写进去的分不出来；这个开关只在没发布的 1.7.0 测试包里出现过（默认开，用户关掉才会写 False）。
        # 所以没有 keep_awake_on_battery_set 标记的一律按「没设过」处理、取新默认（关）：写着 False 的本来就是关，
        # 写着 True 的多半是旧默认，最多丢掉测试机上一次手动的「开」。标记是用户在设置里改过才写上的，之后照用户的值。
        values["keep_awake_on_battery_set"] = bool(values["keep_awake_on_battery_set"])
        if not values["keep_awake_on_battery_set"]:
            values["keep_awake_on_battery"] = defaults.keep_awake_on_battery
        for name in ("keep_awake", "keep_awake_on_battery"):
            values[name] = bool(values[name])
        places = values.get("express_places")
        values["express_places"] = tuple(str(place).strip() for place in places if str(place).strip()) \
            if isinstance(places, (list, tuple)) else ()
        removed = values.get("places_removed")
        values["places_removed"] = tuple(str(place).strip() for place in removed if str(place).strip()) \
            if isinstance(removed, (list, tuple)) else ()
        values["places_touched"] = bool(values.get("places_touched"))
        from .express_places import normalize_channels

        values["place_channels"] = normalize_channels(values.get("place_channels"))
        return cls(**values)


@dataclass(frozen=True)
class ProfileRecord:
    profile_id: str
    token_ciphertext: str
    account_dir: str
    account_set: str
    account_company: str
    account_set_row: int = 1
    express_root: str = ""
    authorized_roots: tuple[str, ...] = ()
    express_exe: str = ""
    method: str = "dbf"
    default_depcod: str = ""
    revenue_acc: str = ""
    ar_acc: str = ""
    vat_output_acc: str = ""
    fallback_acc: str = ""
    ap_acc: str = ""
    vat_input_acc: str = ""
    express_workdate: str = ""
    pack_backup_enabled: bool = True
    pack_backup_dir: str = ""
    pack_backup_keep: int = 3
    paused: bool = False
    endpoint_id: str = ""
    endpoint_name: str = ""
    pearnly_account: str = ""
    kind: str = "express"  # folder = MR.ERP 的小助手成员：只读文件夹，没有 Express 账套
    # 认电脑时服务端说这把密钥不能再用（superseded / claimed_elsewhere，device_link）：这个成员停用，等对话页重新登记
    # 换上新密钥时清空（配对写新密钥时一并清掉）。
    device_state: str = ""
    # 没有 Express、按只读文件夹的成员加入 Express 池的（找到 Express 后只按它升级，见 CompanionConfig.pool）
    pool: bool = False
    waiting_account: bool = False  # 还没有默认账套的 Express 成员（见 CompanionConfig.waiting_account；文件里的写法见 to_dict）
    # 每个成员自己的站点与通道（1.11.0，ADR-025：同一台电脑可以同时连一个 Cowork 站点和一个 ERP 站点）。旧文件里没有这两键：
    # 读的时候站点取全局设置里那一个（以前所有成员同一个站点），通道是 cowork。
    backend_url: str = ""
    channel: str = channels.COWORK

    @classmethod
    def from_dict(cls, raw: dict) -> "ProfileRecord":
        allowed = {field.name for field in fields(cls)}
        clean = {key: value for key, value in raw.items() if key in allowed}
        clean["waiting_account"] = waiting = bool(clean.get("waiting_account")) and not clean.get("account_dir")
        if waiting:
            clean.update(kind="express", pool=False)
        roots = clean.get("authorized_roots")
        if isinstance(roots, list):
            clean["authorized_roots"] = tuple(
                str(root).strip() for root in roots if str(root).strip()
            )
        elif roots is not None and not isinstance(roots, tuple):
            clean["authorized_roots"] = ()
        try:
            record = cls(**clean)
        except TypeError as exc:
            raise ProfileStoreError("profile record is incomplete") from exc
        if not record.profile_id or not record.token_ciphertext:
            raise ProfileStoreError("profile identity or token is missing")
        if not waiting and record.kind != "folder" and (not record.account_dir or not record.account_set):
            raise ProfileStoreError("profile account selection is incomplete")
        return record

    def to_dict(self) -> dict:
        """写进文件的样子。连上时账套还读不到的 Express 成员（pairing.pair_waiting，还没有默认账套）记成「只读成员 + 标记」：
        1.12.52 及以前遇到没有账套的 Express 成员会判整份配置坏掉、CC 打不开；这样退回旧版时它只当只读成员。"""
        data = asdict(self)
        if self.waiting_account:
            data.update({"kind": "folder", "pool": True})
        return data


class ProfileStore:
    def __init__(
        self,
        path: Path,
        global_settings: GlobalSettings,
        profiles: list[ProfileRecord],
        protector: TokenProtector,
        device_cipher: str = "",
    ) -> None:
        self.path = Path(path)
        self.global_settings = global_settings
        self._profiles = list(profiles)
        self._protector = protector
        # 这台电脑的设备密钥（DPAPI 密文，device_link）：一经生成就不换；文件里已有的永远优先（见 _write）。
        # 只有解不开、或是从另一台电脑（系统标识不同）带过来的，才在 device_key() 里显式换一把新的。
        self._device_cipher = str(device_cipher or "")
        self._device_machine = ""

    @property
    def profiles(self) -> tuple[ProfileRecord, ...]:
        return tuple(self._profiles)

    @classmethod
    def load(
        cls, path: Path | None = None, protector: Optional[TokenProtector] = None
    ) -> "ProfileStore":
        target = Path(path or CONFIG_FILE)
        cipher = protector or default_protector()
        if not target.exists():
            store = cls(
                target, GlobalSettings.from_config(CompanionConfig()), [], cipher
            )
            store._write(store.global_settings, [])
            return store
        original = target.read_bytes()
        try:
            raw = json.loads(original.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProfileStoreError("companion config is not valid JSON") from exc
        if raw.get("schema_version") in SUPPORTED_SCHEMA_VERSIONS:
            store = cls._from_versioned(target, raw, cipher)
            if raw.get("schema_version") != SCHEMA_VERSION:
                store._write(store.global_settings, list(store.profiles))
            store._settle_places()
            store._settle_channels()
            return store
        store = cls._migrate_flat(target, raw, original, cipher)
        store._settle_places()
        store._settle_channels()
        return store

    @classmethod
    def _from_versioned(
        cls, path: Path, raw: dict, protector: TokenProtector
    ) -> "ProfileStore":
        if not isinstance(raw.get("global"), dict) or not isinstance(
            raw.get("profiles"), list
        ):
            raise ProfileStoreError("profile config schema is invalid")
        global_settings = GlobalSettings.from_dict(raw["global"])
        profiles = [ProfileRecord.from_dict(item) for item in raw["profiles"]]
        # 1.10 及更早的成员没记自己的站点：以前所有成员同一个站点（全局设置那一个）
        profiles = [record if record.backend_url else ProfileRecord(**{**asdict(record),
                                                                       "backend_url": global_settings.backend_url})
                    for record in profiles]
        store = cls(path, global_settings, profiles, protector, _device_of(raw))
        store._device_machine = _machine_of(raw)
        store._assert_unique_profile_ids(profiles)
        return store

    @classmethod
    def _migrate_flat(
        cls,
        path: Path,
        raw: dict,
        original: bytes,
        protector: TokenProtector,
    ) -> "ProfileStore":
        allowed = {field.name for field in fields(CompanionConfig)}
        legacy = CompanionConfig(
            **{key: value for key, value in raw.items() if key in allowed}
        )
        global_settings = GlobalSettings.from_config(legacy)
        profiles: list[ProfileRecord] = []
        token = str(legacy.bearer_token or "").strip()
        if legacy.paired:
            if not token:
                raise ProfileStoreError("paired legacy config has no token")
            profiles.append(cls._record_from_runtime(legacy, protector))
        store = cls(path, global_settings, profiles, protector)
        try:
            store._write(global_settings, profiles)
        except Exception:
            # Same-directory os.replace keeps the source path intact on every failed write.
            if not path.exists() or path.read_bytes() != original:
                raise ProfileStoreError(
                    "legacy config migration did not preserve the source file"
                )
            raise
        return store

    @staticmethod
    def _profile_id(value: str = "") -> str:
        clean = str(value or "").strip()
        return clean or f"profile-{uuid.uuid4().hex}"

    @classmethod
    def _record_from_runtime(
        cls,
        cfg: CompanionConfig,
        protector: TokenProtector,
        paused: Optional[bool] = None,
    ) -> ProfileRecord:
        token = str(cfg.bearer_token or "").strip()
        if not token:
            raise ProfileStoreError("profile token is empty")
        return ProfileRecord(
            profile_id=cls._profile_id(getattr(cfg, "profile_id", "")),
            token_ciphertext=protector.protect(token),
            account_dir=str(cfg.account_dir or ""),
            account_set=str(cfg.account_set or ""),
            account_company=str(cfg.account_company or ""),
            account_set_row=int(cfg.account_set_row or 0),
            express_root=str(cfg.express_root or ""),
            authorized_roots=tuple(
                str(root).strip()
                for root in (getattr(cfg, "authorized_roots", None) or ())
                if str(root).strip()
            ),
            express_exe=str(cfg.express_exe or ""),
            method=str(cfg.method or "dbf"),
            default_depcod=str(cfg.default_depcod or ""),
            **{key: str(getattr(cfg, key, "") or "") for key in ACCOUNT_MAP_KEYS},
            express_workdate=str(cfg.express_workdate or ""),
            pack_backup_enabled=bool(cfg.pack_backup_enabled),
            pack_backup_dir=str(cfg.pack_backup_dir or ""),
            pack_backup_keep=int(cfg.pack_backup_keep or 0),
            paused=bool(getattr(cfg, "paused", False) if paused is None else paused),
            endpoint_id=str(getattr(cfg, "endpoint_id", "") or ""),
            endpoint_name=str(getattr(cfg, "endpoint_name", "") or ""),
            pearnly_account=str(getattr(cfg, "pearnly_account", "") or ""),
            kind="folder" if getattr(cfg, "kind", "") == "folder" else "express",
            device_state=str(getattr(cfg, "device_state", "") or ""),
            pool=bool(getattr(cfg, "pool", False)) and getattr(cfg, "kind", "") == "folder",
            waiting_account=bool(getattr(cfg, "waiting_account", False)) and getattr(cfg, "kind", "") != "folder"
            and not str(cfg.account_dir or "").strip(),
            backend_url=str(cfg.backend_url or ""),
            channel=channels.of_token(token),
        )

    def _runtime(self, record: ProfileRecord) -> CompanionConfig:
        values = asdict(self.global_settings)
        for field in fields(ProfileRecord):
            if field.name not in {"token_ciphertext"}:
                values[field.name] = getattr(record, field.name)
        if not record.backend_url:
            values["backend_url"] = self.global_settings.backend_url
        values["bearer_token"] = self._protector.unprotect(record.token_ciphertext)
        values["paired"] = True
        cfg = CompanionConfig(**values)
        object.__setattr__(cfg, "_source_path", self.path)
        object.__setattr__(cfg, "_profile_save", self.save_profile)
        object.__setattr__(cfg, "_profile_store", self)
        _stamp_globals(cfg, self.global_settings)
        return cfg

    def runtime_configs(self, *, include_paused: bool = False) -> list[CompanionConfig]:
        return [
            self._runtime(profile)
            for profile in self._profiles
            if include_paused or not profile.paused
        ]

    def active_runtime_configs(self) -> list[CompanionConfig]:
        return self.runtime_configs(include_paused=False)

    def runtime_config(self, profile_id: str) -> CompanionConfig:
        for profile in self._profiles:
            if profile.profile_id == profile_id:
                return self._runtime(profile)
        raise ProfileStoreError("profile not found")

    def new_runtime_config(self) -> CompanionConfig:
        cfg = CompanionConfig(**asdict(self.global_settings))
        cfg.bearer_token = ""
        cfg.profile_id = self._profile_id()
        cfg.paired = False
        object.__setattr__(cfg, "_source_path", self.path)
        object.__setattr__(cfg, "_profile_save", self.save_profile)
        object.__setattr__(cfg, "_profile_store", self)
        _stamp_globals(cfg, self.global_settings)
        return cfg

    def save_profile(self, cfg: CompanionConfig, paused: Optional[bool] = None) -> Path:
        with _DEVICE_LOCK:   # 读文件里最新的全局设置与写回之间不插进别的写
            return self._save_profile_locked(cfg, paused)

    def _merged_globals(self, cfg: CompanionConfig) -> GlobalSettings:
        """这次要写的全局设置：只取这份配置**自己改过**的全局项，其余以文件里最新的为准。

        同一台电脑的全局设置（界面语言、开机自启、保持电脑唤醒……）有好几个持有者：托盘、设置页、取任务线程各自的配置副本。
        副本存盘（心跳同步账套名、连接名、新年度文件夹）时若整份写回自己读到时的全局设置，就会把别处刚改的新值盖回旧值
        （10-16 审查：关掉「CC 开着时保持电脑唤醒」后被心跳写回成开）。所以从本文件读出的配置记着读到时的全局设置
        （_globals_seen），存盘时与它相同的项沿用文件里最新的值；不是从本文件读出的（直接构造的）配置照旧整份写。"""
        ours = GlobalSettings.from_config(cfg)
        seen = getattr(cfg, "_globals_seen", None)
        latest = asdict(self._latest_globals())
        if not isinstance(seen, dict):
            # 直接构造 / dataclasses.replace 出来的配置（配对、apply_roots）：整份写，但「Express 位置」几项照旧取文件里的
            return GlobalSettings(**{**asdict(ours), **{name: latest[name] for name in PLACE_FIELDS}})
        for name, value in asdict(ours).items():
            if name in PLACE_FIELDS:
                continue
            if name not in seen or value != seen[name]:
                latest[name] = value
        return GlobalSettings(**latest)

    def _latest_globals(self) -> GlobalSettings:
        """文件里此刻的全局设置；读不到（还没有文件、不是这一版的格式）用手里这份。"""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self.global_settings
        if raw.get("schema_version") in SUPPORTED_SCHEMA_VERSIONS and isinstance(raw.get("global"), dict):
            return GlobalSettings.from_dict(raw["global"])
        return self.global_settings

    def _save_profile_locked(self, cfg: CompanionConfig, paused: Optional[bool] = None) -> Path:
        # 先按文件里此刻的成员更新手里这份，只换这一个成员：手里的旧副本（取任务线程启动时读的）不把别的成员改过的
        # 数据根、账套、密钥状态盖回去（12-15 测试机 2：移除位置后旧副本存盘，已移除位置下的年度又回到成员里，改连时被新成员照抄）
        known = {item.profile_id for item in self._profiles}
        self._reload_locked()
        global_settings = self._merged_globals(cfg)
        _adopt_globals(cfg, global_settings)
        if not cfg.paired and not str(cfg.account_dir or "").strip():
            self._write(global_settings, self._profiles)
            self.global_settings = global_settings
            object.__setattr__(cfg, "_source_path", self.path)
            object.__setattr__(cfg, "_profile_save", self.save_profile)
            object.__setattr__(cfg, "_profile_store", self)
            return self.path
        record = self._record_from_runtime(cfg, self._protector, paused)
        profiles = list(self._profiles)
        for index, item in enumerate(profiles):
            if item.profile_id == record.profile_id:
                profiles[index] = record
                break
        else:
            if record.profile_id in known:
                # 手里有、文件里已经没了：别处刚删了它（移除、断开、改连）。旧副本存盘不把它加回来
                _log.warning("成员已在别处删除，不写回 · profile=%s", record.profile_id)
                return self.path
            profiles.append(record)
        self._assert_unique_profile_ids(profiles)
        global_settings = self._settled(global_settings, profiles)
        _adopt_globals(cfg, global_settings)
        self._write(global_settings, profiles)
        self.global_settings = global_settings
        self._profiles = profiles
        cfg.profile_id = record.profile_id
        cfg.paused = record.paused
        object.__setattr__(cfg, "_source_path", self.path)
        object.__setattr__(cfg, "_profile_save", self.save_profile)
        object.__setattr__(cfg, "_profile_store", self)
        return self.path

    # ── Express 位置：按操作改（12-03 首装覆盖）──
    # 位置清单有好几个写者：设置页的添加 / 移除、第一次装的全机查找（几十秒）、「重新查找」，各自拿着读得早的 ProfileStore。
    # 以前都是「拿手里那份整份写回」，后结束的那个把别处刚做的加 / 删盖掉（连带把旧的成员列表写回）。现在每次在锁里先重读文件，
    # 只做这一个操作再写；用户加 / 删过就记下（places_touched），删掉的留墓碑（places_removed），自动默认只在「文件里仍为空、
    # 用户没动过」时才写。

    def set_places(self, places) -> None:
        """整份换掉「Express 位置」（升级、测试准备用；不算用户动过）。成员的数据根由调用方随后按新位置写（express_machine.apply_roots）。
        按给的原样存，只去掉同一个文件夹的重复写法；一个在另一个下面的照样单列（express_places.add，11-08）。"""
        from .express_places import add

        with _DEVICE_LOCK:
            self._reload_locked()
            kept: list = []
            for place in places or ():
                kept = add(kept, place)
            self._write_places_locked(kept)

    def add_place(self, path: str, *, replace_all: bool = False) -> tuple:
        """用户添加一个位置（``replace_all``：旧设置页的「更换…」，换成只剩这一个）。回写好后的位置清单。"""
        from .express_places import add, same_root

        with _DEVICE_LOCK:
            self._reload_locked()
            before = list(self.global_settings.express_places)
            places = add([] if replace_all else before, path)
            dropped = [place for place in before if not any(same_root(place, item) for item in places)]
            self._write_places_locked(places, touched=True, removed=_tombstones(
                self.global_settings.places_removed, dropped, places))
            return self.global_settings.express_places

    def remove_place(self, path: str) -> tuple:
        """用户移除一个位置（留墓碑）。不在清单里就不改。回写好后的位置清单。"""
        from .express_places import same_root

        with _DEVICE_LOCK:
            self._reload_locked()
            before = list(self.global_settings.express_places)
            places = [place for place in before if not same_root(place, path)]
            if len(places) != len(before):
                dropped = [place for place in before if same_root(place, path)]
                self._write_places_locked(places, touched=True, removed=_tombstones(
                    self.global_settings.places_removed, dropped, places))
            return self.global_settings.express_places

    def fill_default_places(self, places) -> tuple:
        """第一次装自动找到的默认位置：只在文件里仍没有位置、用户也没加 / 删过时写（用户删过的不加回）。回此刻的位置清单
        （用户在查找期间已经加了位置，就是用户的那份）。"""
        from .express_places import add, within

        with _DEVICE_LOCK:
            self._reload_locked()
            settings = self.global_settings
            if settings.express_places or settings.places_touched:
                return settings.express_places
            kept: list = []
            for place in places or ():
                if not within(place, settings.places_removed):
                    kept = add(kept, place)
            if kept:
                self._write_places_locked(kept)
            return self.global_settings.express_places

    def _write_places_locked(self, places, *, touched: Optional[bool] = None, removed: Optional[tuple] = None) -> None:
        changes: dict = {"express_places": tuple(places)}
        if touched is not None:
            changes["places_touched"] = bool(touched)
        if removed is not None:
            changes["places_removed"] = tuple(removed)
        settings = self._settled(replace(self.global_settings, **changes), self._profiles)
        self._write_locked(settings, self._profiles)
        self.global_settings = settings

    def _reload_locked(self) -> None:
        """（锁里）先按文件里此刻的全局设置与成员更新手里这份，再改：别的 ProfileStore 刚写的位置、成员不被旧副本盖掉。
        读不到（还没有文件、不是这一版的格式、文件坏了）就用手里这份。"""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if raw.get("schema_version") not in SUPPORTED_SCHEMA_VERSIONS or not isinstance(raw.get("global"), dict) \
                or not isinstance(raw.get("profiles"), list):
            return
        try:
            fresh = self._from_versioned(self.path, raw, self._protector)
        except (ProfileStoreError, TypeError, ValueError):
            _log.warning("重读配置文件失败（按手里这份改）", exc_info=True)
            return
        self.global_settings, self._profiles = fresh.global_settings, list(fresh._profiles)

    def set_place_channels(self, path: str, kinds, *, by: str = "设置页") -> None:
        """一个位置给哪几种成员读（设置页的「Cowork / ERP」勾，place_channels）。位置不在清单里抛 :class:`ProfileStoreError`。
        改了就记一行日志：哪个位置、从什么改成什么、谁改的（入口 + Windows 登录名；11-08 测试机查「谁勾上了 ERP」只能靠文件时间）。"""
        from .express_places import CHANNELS, channels_of, same_root

        with _DEVICE_LOCK:
            self._reload_locked()
            place = next((item for item in self.global_settings.express_places if same_root(item, path)), "")
            if not place:
                raise ProfileStoreError("place not found")
            wanted = tuple(name for name in CHANNELS if name in set(kinds or ()))
            before = tuple(channels_of(place, self.global_settings.place_channels))
            pairs = tuple(item for item in self.global_settings.place_channels if not same_root(item[0], place))
            # 别的位置照旧；万一还有没登记的，按成员补（_settled），不因为改了这一个就给出去
            settings = self._settled(replace(self.global_settings, place_channels=((place, wanted), *pairs)),
                                     self._profiles)
            self._write_locked(settings, self._profiles)
            self.global_settings = settings
        if before != wanted:
            log.info("Express 位置 %s 给哪几种成员：%s → %s（%s，%s）", place, list(before), list(wanted), by, _login_name())

    @staticmethod
    def _settled(settings: GlobalSettings, profiles) -> GlobalSettings:
        """按位置清单与这些成员整理 place_channels（express_places.settle_channels）：没登记的位置补上，移除了的去掉。"""
        from .express_places import settle_channels

        present = {getattr(record, "channel", "") or channels.COWORK for record in profiles
                   if getattr(record, "kind", "express") != "folder"}
        pairs = settle_channels(settings.express_places, settings.place_channels, present)
        return settings if pairs == settings.place_channels else replace(settings, place_channels=pairs)

    def _settle_channels(self) -> None:
        """读文件时：位置还没登记给谁的按这台电脑现有的成员补上（升级到 1.12.17 时同时连着 Cowork 与 ERP 的电脑，ERP 不勾）。"""
        settings = self._settled(self.global_settings, self._profiles)
        if settings != self.global_settings:
            self._write(settings, self._profiles)
            self.global_settings = settings
            log.info("Express 位置登记给哪几种成员：%s", [list(item) for item in settings.place_channels])

    def _settle_places(self) -> None:
        """升级（1.12.0 之前没有位置清单）：按各 Express 成员的主数据根换算出所在位置记下来；授权的数据根只留位置里的——
        原来整台电脑、局域网自动搜进来、不在用户所选位置里的（别的盘、局域网服务器上的年度）不再读、不再报（用户 10-24）。
        已有位置清单、没有 Express 成员（还没连过）的不动。"""
        from .express_places import merge, place_of, within

        if self.global_settings.express_places:
            return
        express = [record for record in self._profiles if record.kind != "folder"]
        primaries = [record.express_root or ntpath.dirname(str(record.account_dir or "").rstrip("\\/")) for record in express]
        places = tuple(merge(place_of(root) for root in primaries if root))
        if not places:
            return
        profiles = [ProfileRecord(**{**asdict(record), "authorized_roots": tuple(
                        root for root in record.authorized_roots if within(root, places))})
                    if record.kind != "folder" else record for record in self._profiles]
        settings = replace(self.global_settings, express_places=places)
        self._write(settings, profiles)
        self.global_settings, self._profiles = settings, profiles
        log.info("Express 位置按原来的主数据根换算：%s", list(places))

    def set_paused(self, profile_id: str, paused: bool) -> None:
        with _DEVICE_LOCK:   # 在文件里此刻的成员与全局设置上改这一项，不拿手里的旧副本整份写回
            self._reload_locked()
            found = False
            profiles = []
            for item in self._profiles:
                if item.profile_id == profile_id:
                    item = ProfileRecord(**{**asdict(item), "paused": bool(paused)})
                    found = True
                profiles.append(item)
            if not found:
                raise ProfileStoreError("profile not found")
            self._write_locked(self.global_settings, profiles)
            self._profiles = profiles

    def set_express_exe(self, profile_id: str, exe: str) -> None:
        """只改一个成员的 Express 程序路径（代录找到真实程序后写回，``express_operator.host.express_program``）。"""
        with _DEVICE_LOCK:   # 在文件里此刻的成员与全局设置上改这一项，不拿手里的旧副本整份写回（同 set_paused，12-27 整批审查 O8）
            self._reload_locked()
            found = False
            profiles = []
            for item in self._profiles:
                if item.profile_id == profile_id:
                    item = ProfileRecord(**{**asdict(item), "express_exe": str(exe or "")})
                    found = True
                profiles.append(item)
            if not found:
                raise ProfileStoreError("profile not found")
            self._write_locked(self.global_settings, profiles)
            self._profiles = profiles

    def set_device_state(self, profile_id: str, state: str) -> None:
        with _DEVICE_LOCK:   # 在文件里此刻的成员与全局设置上改这一项，不拿手里的旧副本整份写回
            self._reload_locked()
            found = False
            profiles = []
            for item in self._profiles:
                if item.profile_id == profile_id:
                    item = ProfileRecord(**{**asdict(item), "device_state": str(state or "")})
                    found = True
                profiles.append(item)
            if not found:
                raise ProfileStoreError("profile not found")
            self._write_locked(self.global_settings, profiles)
            self._profiles = profiles

    def device_key(self) -> str:
        """这台电脑（当前 Windows 用户）的设备密钥：文件里有就解开，没有就从注册表备份恢复，都没有才生成一把存下（device_link）。

        - 文件与备份互相补齐（旧版重写文件会丢掉设备密钥那一键，备份它不碰，``device_key_backup``）；
        - 解不开（换了 Windows 用户、恢复了别处的配置文件）或存下的系统标识不是这台的（克隆出来的电脑）→ 生成新的并显式盖掉
          文件与备份，不再永远沿用坏的那份；
        - 同一进程里几条线程同时第一次取，锁里先重读文件，只生成一次；别的进程（不会有：单实例）也以文件里先写下的为准。"""
        from . import device_key_backup as backup_mod
        from .device_link import new_device_key

        with _DEVICE_LOCK:
            backup = backup_mod.default_backup()
            machine = backup_mod.machine_id()
            on_disk = _read_device(self.path)
            # 文件里的优先（可能已被同进程里另一份配置换过）；文件里没有（被旧版重写过）再用手里这份
            if on_disk:
                cipher, stored_machine = on_disk["key"], on_disk.get("machine", "")
            else:
                cipher, stored_machine = self._device_cipher, (self._device_machine if self._device_cipher else "")
            saved = backup_mod.clean(backup.read())
            if not cipher and saved:
                cipher, stored_machine = saved["key"], saved.get("machine", "")
                _log.info("设备密钥从注册表备份恢复（配置文件里没有：多半被旧版重写过）")
            value = ""
            if cipher and backup_mod.other_machine(stored_machine, machine):
                _log.warning("设备密钥是从另一台电脑带过来的（系统标识不同）：这台换一把新的")
            elif cipher:
                try:
                    value = self._protector.unprotect(cipher)
                except Exception:
                    _log.warning("设备密钥解不开（换了 Windows 用户或配置来自别处）：换一把新的", exc_info=True)
            if value:
                fresh = {"key": cipher, "machine": stored_machine or machine}
                if on_disk != fresh:
                    self._device_cipher, self._device_machine = cipher, fresh["machine"]
                    self._write_locked(self.global_settings, list(self._profiles), replace_device=True)
                if saved != fresh:
                    backup.write(fresh)
                self._device_cipher, self._device_machine = cipher, fresh["machine"]
                return value
            value = new_device_key()
            self._device_cipher, self._device_machine = self._protector.protect(value), machine
            self._write_locked(self.global_settings, list(self._profiles), replace_device=True)
            backup.write({"key": self._device_cipher, "machine": machine})
            return self._protector.unprotect(self._device_cipher)

    def remove_profile(self, profile_id: str) -> None:
        with _DEVICE_LOCK:   # 同上：重读后只删这一个
            self._reload_locked()
            profiles = [item for item in self._profiles if item.profile_id != profile_id]
            if len(profiles) == len(self._profiles):
                raise ProfileStoreError("profile not found")
            settings = self._settled(self.global_settings, profiles)
            self._write_locked(settings, profiles)
            self.global_settings, self._profiles = settings, profiles

    def refresh(self) -> None:
        """按文件里此刻的全局设置与成员更新手里这份（取任务线程每拍心跳前：别处刚移除的位置、改过的成员马上看得到）。"""
        with _DEVICE_LOCK:
            self._reload_locked()

    @staticmethod
    def _assert_unique_profile_ids(profiles: list[ProfileRecord]) -> None:
        ids = [profile.profile_id for profile in profiles]
        if len(set(ids)) != len(ids):
            raise ProfileStoreError("duplicate profile identity")

    @staticmethod
    def _document(
        global_settings: GlobalSettings, profiles: list[ProfileRecord], device_cipher: str = "",
        device_machine: str = "",
    ) -> dict:
        document = {
            "schema_version": SCHEMA_VERSION,
            "global": asdict(global_settings),
            "profiles": [profile.to_dict() for profile in profiles],
        }
        if device_cipher:
            # 旧版（≤1.6）读这份文件时忽略这一键（它重写文件会丢掉它，再升级时这台电脑按新电脑登记一次）
            document["device"] = {"key": device_cipher}
            if device_machine:
                document["device"]["machine"] = device_machine
        return document

    def _write(
        self, global_settings: GlobalSettings, profiles: list[ProfileRecord]
    ) -> None:
        with _DEVICE_LOCK:   # 本进程里的写一个接一个：读文件里的设备密钥与写回之间不插进别的写
            self._write_locked(global_settings, profiles)

    def _write_locked(
        self, global_settings: GlobalSettings, profiles: list[ProfileRecord], *, replace_device: bool = False
    ) -> None:
        # 设备密钥一经写下就不换：手里这份配置读得早（还没有设备密钥）时，沿用文件里已有的那把，不把它盖掉。
        # 只有 device_key() 判定文件里那把不能用（解不开、来自别的电脑）或要补上时才显式盖（replace_device）。
        if not replace_device:
            on_disk = _read_device(self.path)
            if on_disk:
                self._device_cipher = on_disk["key"]
                self._device_machine = on_disk.get("machine", "")
        document = self._document(global_settings, profiles, self._device_cipher, self._device_machine)
        encoded = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode(
            "utf-8"
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=str(self.path.parent)
        )
        temp_path = Path(temp_name)
        try:
            try:
                os.chmod(temp_path, 0o600)
            except OSError:
                pass
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            check = json.loads(temp_path.read_text(encoding="utf-8"))
            parsed = [
                ProfileRecord.from_dict(item) for item in check.get("profiles", [])
            ]
            self._assert_unique_profile_ids(parsed)
            for profile in parsed:
                if not self._protector.unprotect(profile.token_ciphertext):
                    raise ProfileStoreError("profile token verification failed")
            if self._device_cipher and _device_of(check) != self._device_cipher:
                raise ProfileStoreError("device key verification failed")
            os.replace(temp_path, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise


_DEVICE_LOCK = threading.RLock()


def _tombstones(removed, dropped, places) -> tuple:
    """用户删掉的位置（墓碑）：加上这次删的，去掉这次又加回来的（同一个文件夹的不同写法算一个）。"""
    from .express_places import same_root

    kept = [item for item in removed or () if not any(same_root(item, place) for place in places)]
    for item in dropped:
        if not any(same_root(item, old) for old in kept):
            kept.append(item)
    return tuple(kept)


def _device_of(raw) -> str:
    device = raw.get("device") if isinstance(raw, dict) else None
    value = device.get("key") if isinstance(device, dict) else ""
    return value if isinstance(value, str) else ""


def _machine_of(raw) -> str:
    device = raw.get("device") if isinstance(raw, dict) else None
    value = device.get("machine") if isinstance(device, dict) else ""
    return value if isinstance(value, str) else ""


def _stamp_globals(cfg: CompanionConfig, settings: GlobalSettings) -> None:
    """记下这份配置读到的全局设置（save_profile 据此只写它自己改过的项）。整份换掉、不原地改：取任务线程用 copy()
    复制配置，副本与原件共用同一个字典。"""
    object.__setattr__(cfg, "_globals_seen", asdict(settings))


def _adopt_globals(cfg: CompanionConfig, settings: GlobalSettings) -> None:
    """存盘后这份配置的全局项跟上文件里的值，并重新记下（下次存盘照样只写之后改过的）。"""
    for name, value in asdict(settings).items():
        setattr(cfg, name, value)
    _stamp_globals(cfg, settings)


def _read_device(path: Path) -> dict:
    """文件里的设备密钥 ``{"key", "machine"}``；没有回 {}。"""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    key = _device_of(raw)
    return {"key": key, "machine": _machine_of(raw)} if key else {}


__all__ = [
    "GlobalSettings",
    "ProfileRecord",
    "ProfileStore",
    "ProfileStoreError",
    "TokenProtector",
    "UnavailableProtector",
    "WindowsCurrentUserProtector",
]


def _login_name() -> str:
    """这台电脑当前登录的 Windows 用户名（记日志用）；取不到写「未知」。"""
    try:
        import getpass

        return getpass.getuser() or "未知"
    except Exception:
        return "未知"
