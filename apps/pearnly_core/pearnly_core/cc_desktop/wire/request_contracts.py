"""CC 桌面端的按需请求（2026-10 CC 闭环）：服务端请某台电脑上的 CC 桌面端读一样东西交回来——Express 账套
（``express_read``）、已授权文件夹里的文件清单（``folder_list``）或其中一份文件（``folder_fetch``）、一本账套近 12 个月
「供应商 → 常用科目」的次数（``account_history``，科目建议）、一本账套的整套主档与各仓结存（``express_masters``，
ERP 前台的主档镜像与准备写账载荷的账套资料）。纯规则，不连库、不依赖框架。Cowork 的按需请求（`pearnly_cowork.companion.request_service`）
与共用机器通道（`pearnly_core.cc_desktop.requests`，ERP 用，ADR-025）共用这一份线上约定，CC 桌面版领请求、交结果的代码不分叉。

结果属于发起人的（回读、取文件）只给发起人；``SHARED_KINDS`` 的结果属于这条连接与账套（科目建议的历史、整套主档），同一请求号
谁建都是同一件，凡此刻能用这条连接的人都能看状态、取结果、删（`request_service` 核连接使用授权）。

与推送队列（lease / ack）完全分开：自己一张表（Cowork Companion Request）、两条机器方法（``request_api``，登记在
``http_auth.REQUEST_METHODS``），小助手另起一条轮询线程领取；读得再慢也不挡推送、不碰推送的围栏、写者锁与看门狗。
状态：requested（等电脑来领）→ leased（电脑在做，带一次性的 handle）→ done / failed；没人来领或做到一半超时算
expired。结果字节分块交回（每块 ``CHUNK_BYTES``，base64 后仍在 Frappe 默认 25MB 请求上限之内，更在租户站点 nginx 45m 之内），
存在站点私有目录，取走即删。时间一律存 UTC。

加一种请求（kind）：
1. 这里与小助手 ``companion/src/companion/request_contract.py`` 的 ``KINDS``、``MAX_BYTES``、``LEASE_SECONDS`` 各加一项
   （``tests/test_companion_contract.py`` 逐值比对）；只有 Express 连接能做的（读账套）不进 ``FOLDER_KINDS``；
2. 发起它的业务域自己校验参数（这里只管是不是一个不大的 JSON 对象），先 ``request_service.find`` 同一请求号还没了结的
   那一件（有就接着等），没有再问 ``waiting``（电脑离线 / 要升级就不建），最后
   ``request_service.create(kind, connection, params, request_key)``，再用 ``status`` / ``result`` / ``drop`` 取结果；
3. 小助手在 ``request_worker.HANDLERS`` 登记处理函数 ``fn(cfg, params) -> Result``；结果字节的格式由这一种请求自己定
   （JSON 一律 gzip 后交），处理不了回 ``RequestFailed(code)``。

多台电脑（ADR-021 第 4 批，方案 2.7）：请求交给哪台电脑由服务端定，领取的请求体不变（``{version, kinds, device}``，
电脑是谁由配对码推出）。
- 读文件夹（``FOLDER_KINDS``）定向给持有那个根目录的电脑（``target_device``），别的电脑领不到；
- 读账套（``ACCOUNT_KINDS``）不定向，带这份账套的规范键（``account_key``）：回读只由发起人自己登录过 CC 的、够得到它的
  电脑领；科目历史（``SHARED_KINDS``）够得到它的电脑先来先领（ADR-021 第 54 条，用户 10-16「谁的活谁的电脑做」）；
  交给电脑的参数里，通用位置键
  ``LOCATION_KEYS``（就是回读与科目历史参数里的账套文件夹与 Express 根目录）换成领取那台电脑可达行里的本机写法
  （:func:`localize`，它只认本机数据根或授权根下的路径）；存着的参数不改；
- 两样都没有的（部署前建的）照旧谁领都行。
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

MIB = 1024 * 1024
KINDS = ("express_read", "folder_list", "folder_fetch", "account_history", "express_masters", "express_marks",
         "express_doc_check", "express_ar_open", "companion_logs", "remote_control")
FOLDER_KINDS = ("folder_list", "folder_fetch")
# 这台电脑自己的 CC 桌面版日志（NLT #9，12-03）：管理员在网页「连接」里点一台电脑取，只派给那台（``target_device``），
# 不读账套、不读文件夹；结果属于发起人，存 KEEP_SECONDS（7 天）后删
LOG_KINDS = ("companion_logs",)
# 远程控制（ADR-030）：手机点了自己绑过的那台电脑，请它开 / 关被控；只派给那台，结果是只有那部手机解得开的连接信息，取走即删
REMOTE_KINDS = ("remote_control",)
# 定向给一台电脑、发起人的权限另有判据的种类（取日志只给管理员，远程控制只给绑过的本人），不看账套与连接使用授权
OWN_RULE_KINDS = LOG_KINDS + REMOTE_KINDS
# 定向给一台电脑的种类（领取时只给 ``target_device`` 那台）
DEVICE_KINDS = FOLDER_KINDS + LOG_KINDS + REMOTE_KINDS
# 读一本账套的种类：按账套的规范键分派，参数里的位置换成领取电脑的写法
ACCOUNT_KINDS = ("express_read", "account_history", "express_masters", "express_marks", "express_doc_check", "express_ar_open")
# 参数里的通用位置键：账套文件夹、所在的 Express 根目录（`readback.contracts.read_params` / `history_rules.read_params`）
LOCATION_KEYS = ("account_set", "account_root")
# 结果属于连接与账套（谁先来谁读、能用这条连接的人都能取）：科目历史；整套主档（ERP 的主档同步由后台发起，发起人不一定在哪台
# 电脑上登录过 CC，非共享种类不会有电脑领）
# express_ar_open：一本账套全部未收清的发票（收款单 RE 的快照，ERP 后台发起）
SHARED_KINDS = ("account_history", "express_masters", "express_marks", "express_ar_open")
# 电脑一次只读一件：排着的里「有人等着的」先领，再按发起先后（D-190：账套服务器重连后几十本主档的自动重读排在前面，LINE 收款
# 选客户等了约 4 分钟）。没人等的两类：没记发起人的（系统自动排的读，建的时候 ``actor`` 给空）、科目历史（只供科目建议，读不到
# 照常录）。两条通道（`request_service.lease_next`、`cc_desktop.requests.lease_next`）共用；只定先后，领取的请求与回复不变。
LEASE_ORDER = "(kind = 'account_history' OR IFNULL(actor, '') = ''), requested_at, name"
# 电脑报的这几种失败换哪台都一样（参数、大小、位置本身不对），不换台重读（用户 12-14 的「失败换台」只对跟电脑有关的失败）
SAME_EVERYWHERE = ("params_invalid", "too_large", "path_invalid", "type_not_allowed", "outside_root")
# 读账套时账套被独占（Express 整理 / 压缩账套；电脑端已隔 3 / 10 / 20 秒试过，`companion express_read.COPY_WAITS`）：是等得来的，
# 不算失败——服务端把这件放回排队、谁来谁再读（不记成「这台试过」，独占的是账套不是电脑），产品那边照旧「读取中」、卡片接着等
# （用户 12-16：重试要闭环，系统先自己试）。最多这么多轮：每轮电脑端至少等 33 秒，10 轮约 6 分钟，够 Express 整理 / 压缩完一本
# 账套；一直独占（有人开着整理窗口没关）就照旧按 account_busy 失败收尾，不让请求和卡片无限期挂着，人用完 Express 再点一次。
BUSY_CODE = "account_busy"
BUSY_ROUNDS = 10


def busy_again(kind: str, code: str, rounds: Any) -> bool:
    """电脑交回的这次失败是不是账套被独占、而且还能放回排队再读一轮（:data:`BUSY_ROUNDS`）。只管读账套的种类。"""
    try:
        done = int(rounds or 0)
    except (TypeError, ValueError):
        done = BUSY_ROUNDS
    return kind in ACCOUNT_KINDS and code == BUSY_CODE and done < BUSY_ROUNDS
# 哪种连接的电脑能做哪几种：Express 的电脑都能做；MR.ERP 的小助手成员只读文件夹。
ADAPTER_KINDS = {"express": KINDS, "mrerp": FOLDER_KINDS + LOG_KINDS + REMOTE_KINDS}
STATUSES = ("requested", "leased", "done", "failed", "expired")
OPEN = ("requested", "leased")
CHUNK_BYTES = 4 * MIB
# express_masters：gzip 后的大小（商品上万、STLOC 十几万行时实测远小于它）；超了 CC 回 too_large，不截断
MAX_BYTES = {"express_read": 50 * MIB, "folder_list": 2 * MIB, "folder_fetch": 44 * MIB, "account_history": 5 * MIB,
             "express_masters": 16 * MIB, "express_marks": 64 * 1024, "express_doc_check": 256 * 1024,
             "express_ar_open": 2 * MIB, "companion_logs": 8 * MIB, "remote_control": 16 * 1024}
# 旧版 CC 桌面版从文件夹取一份只交得了这么多（(这一版起不受限, 之前的上限)）：``MAX_BYTES`` 是新版的数，那台电脑还没更新时按它的版本
# 给上限、说上限（:func:`max_bytes`）。取文件的上限与对话附件同一个数（tests/test_companion_contract.py 核对），只在放宽时加一行
OLDER_MAX_BYTES = {"folder_fetch": ("1.12.66", 40 * MIB)}
LEASE_SECONDS = {"express_read": 900, "folder_list": 180, "folder_fetch": 600, "account_history": 900,
                 "express_masters": 900, "express_marks": 120, "express_doc_check": 120, "express_ar_open": 180,
                 "companion_logs": 300, "remote_control": 45}
# 这么久没有电脑来领就算过期（code not_claimed）；领了以后每交一块续一次租约。
CLAIM_SECONDS = 600
# 小助手空闲时每 POLL_SECONDS 来领一次：SEEN_SECONDS 之内来过才算此刻在线（漏一次也还在线：2 × POLL_SECONDS < SEEN_SECONDS）。
# 有新请求时不等这一拍：领单回复带 requests_waiting 叫醒（`request_wake`）。1.12.25 起 15 → 30 秒（电脑在做单时仍 15 秒），旧版仍 15 秒，都在 SEEN_SECONDS 内。
POLL_SECONDS = 30
SEEN_SECONDS = 90
# 旧请求行（含没取走的结果）在同一连接下一次新建请求时顺手删掉，不另开定时任务。
KEEP_SECONDS = 7 * 86400
# 同一个人在同一条连接上同时等着的请求最多这么多（防止一次排上几百个读文件）。
OPEN_PER_ACTOR = 20
# 读账套要点名推送过的单据号（最多 2000 个，`readback.contracts.DOCNUMS_MAX`），参数要放得下。
PARAMS_MAX = 64 * 1024
META_MAX = 4 * 1024
MIN_COMPANION = "1.5.0"
# 后加的种类要更新的 CC 桌面端才会领（旧版领请求时不声明它，请求只会等到过期）：发起前按 :func:`minimum` 判。
# express_marks：一本账套主档几张表的大小与修改时间（只看文件属性），ERP 比一比变了才请整套读（1.12.0）
# express_doc_check：录过的票先核账本里还在不在（只读单头，录过的票先核账本，11-10，1.12.20）
# express_ar_open：未收清发票（收款单 RE，载荷 20 同一版 CC 起；发版时本值要与带它的那一版 VERSION 对齐）
# companion_logs：取这台电脑的日志（NLT #9；发版时与带它的那一版 VERSION 对齐）
KIND_MIN_COMPANION = {"express_masters": "1.10.0", "express_marks": "1.12.0", "express_doc_check": "1.12.20",
                      "express_ar_open": "1.12.20", "companion_logs": "1.12.27",
                      # remote_control：远程控制（ADR-030；发版时与带它的那一版 VERSION 对齐）
                      "remote_control": "1.12.78"}
# 后加的参数同理：带了它的请求只派给这一版起的 CC 桌面端（旧版对不认的参数回 ``params_invalid``）。
# express_ar_open.docnums：按单号查这几张发票在账套里的状态（已收清 / 已作废 / 账套里没有，1.12.22）
# express_ar_open.offsets：另列抵减单（减项 RECTYP 5、定金 RECTYP 0；退货 / 减项进收款，1.12.26；发版时与带它的那一版 VERSION 对齐）
PARAM_MIN_COMPANION = {"express_ar_open": {"docnums": "1.12.22", "offsets": "1.12.26"}}
_KEY = re.compile(r"^[A-Za-z0-9_.:-]{1,140}$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CODE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


class ContractError(ValueError):
    def __init__(self, code: str, **extra: Any):
        self.code = code
        self.extra = extra
        super().__init__(code)


def kind(value: Any) -> str:
    if value not in KINDS:
        raise ContractError("companion.on_demand_invalid")
    return value


def request_key(value: Any) -> str:
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise ContractError("companion.on_demand_invalid")
    return value


def params(value: Any) -> Dict[str, Any]:
    """请求参数：一个不大的 JSON 对象（各业务域自己校验内容）。"""
    if not isinstance(value, dict):
        raise ContractError("companion.on_demand_invalid")
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ContractError("companion.on_demand_invalid") from error
    if len(text.encode("utf-8")) > PARAMS_MAX:
        raise ContractError("companion.on_demand_invalid")
    return json.loads(text)


def shared(value: Any) -> bool:
    """这种请求的结果属于连接与账套、不属于发起人（``SHARED_KINDS``）。"""
    return value in SHARED_KINDS


def allowed_kinds(adapter: Any, declared: List[str]) -> List[str]:
    """小助手声明能做的，再按连接的 ERP 筛（MR.ERP 的成员不领读账套）。"""
    usable = ADAPTER_KINDS.get(str(adapter or ""), ())
    return [item for item in declared if item in usable]


def next_request(body: Any) -> Dict[str, Any]:
    """小助手来领：{version, kinds, device}。新版小助手声明了本服务端还不认识的种类就略过那几种，不整个拒绝。"""
    if not isinstance(body, dict):
        raise ContractError("companion.on_demand_invalid")
    version, device, declared = body.get("version"), body.get("device"), body.get("kinds")
    if not isinstance(version, str) or len(version) > 40 or not isinstance(declared, list) or len(declared) > 20:
        raise ContractError("companion.on_demand_invalid")
    if device is not None and (not isinstance(device, str) or len(device) > 60):
        raise ContractError("companion.on_demand_invalid")
    kinds = []
    for item in declared:
        if item in KINDS and item not in kinds:
            kinds.append(item)
    return {"version": version.strip(), "kinds": kinds, "device": str(device or "").strip()}


def _b64_limit(size: int) -> int:
    return 4 * ((size + 2) // 3)


def _meta(value: Any) -> Dict[str, Any]:
    if value in (None, {}):
        return {}
    if not isinstance(value, dict):
        raise ContractError("companion.on_demand_invalid")
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ContractError("companion.on_demand_invalid") from error
    if len(text.encode("utf-8")) > META_MAX:
        raise ContractError("companion.on_demand_invalid")
    return json.loads(text)


def complete_request(body: Any) -> Dict[str, Any]:
    """小助手交结果。失败：{request, handle, ok: false, code}；成功：一块一块交 {request, handle, ok: true, offset,
    content(base64), final}，最后一块另带 {size, sha256, meta}。"""
    if not isinstance(body, dict):
        raise ContractError("companion.on_demand_invalid")
    request, handle, ok = body.get("request"), body.get("handle"), body.get("ok")
    if not isinstance(request, str) or not _HEX32.fullmatch(request) or not isinstance(handle, str) \
            or not _HEX32.fullmatch(handle) or not isinstance(ok, bool):
        raise ContractError("companion.on_demand_invalid")
    if not ok:
        code = body.get("code")
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            raise ContractError("companion.on_demand_invalid")
        return {"request": request, "handle": handle, "ok": False, "code": code}
    offset, encoded, final = body.get("offset"), body.get("content"), body.get("final")
    if type(offset) is not int or offset < 0 or not isinstance(encoded, str) \
            or len(encoded) > _b64_limit(CHUNK_BYTES) or not isinstance(final, bool):
        raise ContractError("companion.on_demand_invalid")
    try:
        content = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ContractError("companion.on_demand_invalid") from error
    out = {"request": request, "handle": handle, "ok": True, "offset": offset, "content": content, "final": final}
    if final:
        size, digest = body.get("size"), body.get("sha256")
        if type(size) is not int or size < 0 or not isinstance(digest, str) or not _HEX64.fullmatch(digest):
            raise ContractError("companion.on_demand_invalid")
        out.update(size=size, sha256=digest, meta=_meta(body.get("meta")))
    return out


def effective(status: str, code: Optional[str], requested_at: Optional[datetime],
              lease_expires_at: Optional[datetime], now: datetime) -> Tuple[str, str]:
    """此刻的状态：等太久没人领、领了超时未交的，不必等到下一次有人来领才落库，读的时候就按过期算。"""
    if status == "requested" and requested_at and now - requested_at > timedelta(seconds=CLAIM_SECONDS):
        return "expired", "not_claimed"
    if status == "leased" and (not lease_expires_at or lease_expires_at <= now):
        return "expired", "lease_expired"
    return status, code or ""


def localize(params: Dict[str, Any], path: Any, root: Any = "") -> Dict[str, Any]:
    """交给领取电脑的参数副本：通用位置键换成它可达行里的本机写法（数据目录 ``path``、Express 根目录 ``root``）。
    ``path`` 为空时原样（不编一个位置）。存着的参数不改。"""
    result = dict(params or {})
    path = str(path or "").strip()
    if path:
        result.update({LOCATION_KEYS[0]: path, LOCATION_KEYS[1]: str(root or "").strip()})
    return result


def target(kind_value: Any, device: Any = "", account_key: Any = "") -> Tuple[str, str]:
    """请求交给谁：(定向的电脑, 账套规范键)。读文件夹、取日志只认电脑，读账套只认账套键，别的种类两样都不带。"""
    device, account_key = str(device or "").strip(), str(account_key or "").strip()
    if len(device) > 140 or len(account_key) > 500:
        raise ContractError("companion.on_demand_invalid")
    return (device if kind_value in DEVICE_KINDS else "", account_key if kind_value in ACCOUNT_KINDS else "")


LOG_HOURS = (6, 24, 72)


def log_params(hours: Any) -> Dict[str, Any]:
    """取日志的参数：最近几小时（``LOG_HOURS`` 之一）。"""
    if type(hours) is str and hours.isdigit():
        hours = int(hours)
    if hours not in LOG_HOURS:
        raise ContractError("companion.on_demand_invalid")
    return {"hours": hours}


def version_tuple(value: Any) -> tuple:
    try:
        return tuple(int(part) for part in str(value or "").strip().split("."))
    except ValueError:
        return (0,)


def supports(version: Any, minimum: str = MIN_COMPANION) -> bool:
    """这个版本的 CC 桌面端会来领按需请求。"""
    return version_tuple(version) >= version_tuple(minimum)


# 从这一版起，CC 桌面版心跳 / 按账套读回的主档目录带全了服务端判题要的东西（库存品的单位与换算、单位表、付款 / 收款方式、现销单张数）。以后
# 目录再加判题要用的字段，把它改成那一版：旧版报的目录就会在电脑更新后、写账前先重读一次（12-29 D-235）
FULL_CATALOG_FROM = "1.12.78"


def full_catalog(version) -> bool:
    return supports(str(version or ""), FULL_CATALOG_FROM)


def minimum(kind_value: Any, params_value: Any = None) -> str:
    """这种请求（带这些参数时）要求的最低 CC 桌面端版本（``supports(version, minimum(kind, params))``）。"""
    found = KIND_MIN_COMPANION.get(kind_value, MIN_COMPANION)
    for key, version in (PARAM_MIN_COMPANION.get(kind_value) or {}).items():
        if isinstance(params_value, dict) and key in params_value and version_tuple(version) > version_tuple(found):
            found = version
    return found


def max_bytes(kind_value: str, version: Any) -> int:
    """这个版本的 CC 桌面版做这种请求，一件结果最多交多少字节。"""
    since, older = OLDER_MAX_BYTES.get(kind_value, ("", 0))
    return older if since and not supports(version, since) else MAX_BYTES[kind_value]


def seen_recently(at: Optional[datetime], now: datetime) -> bool:
    return at is not None and abs((now - at).total_seconds()) <= SEEN_SECONDS
