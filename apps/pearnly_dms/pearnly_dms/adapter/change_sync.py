# -*- coding: utf-8 -*-
"""操作动作顺手把 DMS **使用记录**里的增量补回缓存。

一个 DMS 被几十上百人共用：别人新增/改了客户、车型、地址、员工，我们这边拿的是
缓存，不会自己知道。全量重扫又慢又贵，手动刷新还要求人记得点。DMS 自己为每次
增删改都记了一行使用记录（`client/eventlog_reader`），所以"哪几条变了"可以直接问它，
**只补读被点名的那几条**。

## 唯一的两个时点

1. **绑定成功** → 建一次基线（`seed`）：记下每个模块此刻最新一行的流水号，
   本轮不补任何东西 —— 底座由同一次绑定的四组全量读取负责。
2. **操作员每次真实使用 DMS** → `catch_up`：拿最新流水号和上次比，变了才翻流水，
   把被点名的记录补读回来。没变化时每个模块只花 1 个请求。

除此之外没有定时任务、没有手动按钮、没有第二个账号。

## 判断规则（宁可不判断，也不猜）

* **读不到＝新鲜度未知**：绝不把"读不到"当成"没变化"，读不到的模块水位一律不动
  （对方的数据端点没有权限校验，随时可能被收紧）。最新流水号读不到时按原因分两种（2026-10-13，#11）：
  - **连不上**（传输失败、非 200、让路给操作员等，凡不是下面这一种的）：本轮立刻停手，下一轮从它重来。
  - **内容读不懂**（`ERR_DMS_SNAPSHOT_INCOMPLETE`：对方改版、`err::`、行形状不对、某行缺项）：
    只跳过这一个模块、记下从何时起读不懂（`unreadable_since`，读懂了就清掉），其余模块照常；
    连着两个模块都读不懂就当整体改版，本轮停在这两个之后，下一轮接着往后轮。
  以前一个模块读不懂整轮就停，`next_index` 又一直指回它：2026-10-11 对方改版，白天同步静默停了约 10 小时。
* **往回翻流水时读不懂** → 按"翻不完整"处理（见下），交整组重读，不让这个模块永远卡在旧水位。
* **读不懂太久**（只在白天同步的后台任务里）→ 车辆、公司组有模块读不懂满 `STALL_SECONDS`，改走现有的
  整组重读，每组至多 `STALL_REFRESH_SECONDS` 一次；客户、地址组白天不读（ADR-014），仍留给凌晨。
  要恢复到分钟级仍得改解析代码 —— 这里只保证"降级但可用"。
* **点名不到具体记录**（标识为空、或动作我们不认识）→ 不逐条猜，登记一次整组重读。
* **删除** → 不在这里猜"删掉了谁"，同样交给整组重读（按原生列表的真实成员收敛）。
* **积压太多**（一轮页数上限还没追上游标）→ 整组重读，不逐页硬啃。
* **最新流水号比水位还小**、或翻到底没碰到水位（记录被删、被保留窗口截断）→ 同样按"未知"处理，整组重读。
* 为什么看流水号不看总数：2026-10-11 对方不再回总数、分页还多给一行（见 `client/eventlog_reader`），
  而且对方加了"按日期删除使用记录"，总数本来就会被删记录打乱；流水号只增不减。

## 并发与代价

* 一轮同步有硬预算：`PULL_SECONDS` 秒 / `PULL_REQUESTS` 个请求；用不完就下一轮接着来，
  并且从上次停下的模块轮着开始，不让后面的模块永远轮不上。
* 同一个连接同时只跑一轮（Redis 互斥，拿不到就跳过，不排队不等待）。
* 水位写在快照表自己的 `changes` 行上，按"更靠前"合并，绝不回退。
* 整组重读走既有队列（`manual.request`），**不阻塞操作员**，并以 `Administrator`
  的名义登记（服务自身的动作，不是某个操作员发起的）。

## 已知边界（如实登记，不当作已解决）

* 批量导入可能只记一条"导入"事件、不带明细 → 那时走整组重读兜底。
* 使用记录有保留窗口，太久以前的改动翻不到 → 水位断档时同样是整组重读。
* 我们缓存的表里还有几张（`typecardesc`/`cargear`/`businessowner`/`setcbc`/`cusbank`/
  `numdayspullcarback`）没找到对应的原生模块名，它们的变化暂时只能靠整组重读发现。
"""
from __future__ import annotations

import dataclasses
import logging
import re
import time

import frappe

from pearnly_dms.client import eventlog_reader
from pearnly_dms.client.eventlog_reader import EventLogLimits
from pearnly_dms.client.snapshot_reader import SnapshotLimits, customer_count, read_customer_complete
from pearnly_dms.contracts.client_base import DmsClientError
from pearnly_dms.snapshots import manual, store

logger = logging.getLogger(__name__)

VERSION = 1
#: 基线建不起来时，隔多久再试一次（别让每次操作都白花 2 秒重读一遍流水头）。
SEED_RETRY_SECONDS = 900
#: 同一个数据集两次整组重读之间至少隔这么久。
REFRESH_COOLDOWN_SECONDS = 600
#: 一轮同步的互斥时长（进程被杀由它自动解）。
LOCK_SECONDS = 120
#: 一轮同步的硬预算。
PULL_SECONDS = 6.0
PULL_REQUESTS = 90
#: 追水位最多翻几页；翻不完就是积压太多，交整组重读。
MAX_NEW_PAGES = 4
#: 第 1 页整页读不懂时改读这么多行再试一次（`_new_events`）。
REREAD_ROWS = 25
#: 客户代码认不出时（新客户对读档会话的隐身期、读取超时等），之后每轮再试多久才交给凌晨全量。
PENDING_SECONDS = 1800
#: 同时挂着重试的客户代码最多几个（每个每轮最多一次搜索 + 一次读表单）。
PENDING_MAX = 10
#: 服务自身的动作以谁的名义登记（Frappe 的 Administrator 具备全部角色）。
SERVICE_ACTOR = "Administrator"
#: 使用记录"内容读不懂"的错误码：只有它才跳过这个模块、接着往后轮；其余错误照旧整轮停手。
UNREADABLE_CODE = "ERR_DMS_SNAPSHOT_INCOMPLETE"
#: 一轮里连着几个模块读不懂就当整体改版，本轮停在它们之后。
UNREADABLE_RUN = 2
#: 一个模块读不懂满这么久，白天同步改走整组重读兜底（只车辆、公司这类小组）。
STALL_SECONDS = 600
#: 兜底整组重读的最短间隔（这一组读过或试过都算）：ris 车辆组一次约 10 分钟，不能一直占着账号。
STALL_REFRESH_SECONDS = 3600

#: 补读单个客户时的读取上限。
RECORD_LIMITS = SnapshotLimits(max_seconds=15)
#: 客户编号往后探读（12-19，用户「要全要快要新」）：使用记录不点名的新客户（订车单里顺手建的、导入的……
#: 12-19 生产 5 位就是这样一整天没进来）也要白天带进来。DMS 客户内部编号自增，所以每轮只看
#: 「已知最大编号之后」的几个：读到完整客户档就写回、接着往后，连续读不到这么多个就停（编号可能因
#: 插入失败跳号）；每轮最多读进这么多位，其余下一轮接着读。只在白天后台那一轮做，不在操作员路径上。
PROBE_MISSES = 3
PROBE_MAX = 5
#: 客户总数比上一轮多出来、探读却没读到那么多位：新编号前面隔着一串空号（12-19 DMS-TEST 实测新客户 152 前面
#: 136–151 全是空号）。这时跨轮接着往后扫：每轮最多多读这么多个、最远扫到已知位置之后这么远，读到就收进来。
PROBE_SCAN_ROUND = 10
PROBE_SCAN_MAX = 300
#: 客户组里的两张小表（称谓、客户分店）：白天模块一有新记录就另排一个只读这几张小表的后台任务补进快照
#: （12-19 G4），不再等凌晨整组；整组「待重读」照旧留着当凌晨的兜底。
AUX_MODULES = frozenset({"คำนำหน้านาม", "สาขาของลูกค้า"})
#: 使用记录里找不到对应模块的表（见文件头「已知边界」）：白天每隔 `UNLOGGED_EVERY` 秒看一次它们的记号
#: （列表表看总数、单表看内容摘要），变了就重读它所在的那一组（12-19 G5）。改名之类不改总数的改动仍留给凌晨。
UNLOGGED_TABLES = (
    ("vehicles", ("typecardesc", "cargear", "numdayspullcarback")),
    ("company", ("businessowner", "setcbc")),
    ("customer_aux", ("cusbank",)),
)
#: 同一张表在别的组里还另存一份的（12-20）：表记号变了，这些组也要一起重读，不然只更新了一份。
#: cusbank 目录本身存在客户组小表里，公司组的四张付款银行下拉（source / cheque / cashier / card_banks，
#: 订车单原生 typeahead）读的也是它。其余缓存表每张只归一组（见各目录登记的 `dataset`）。
UNLOGGED_ALSO = {"cusbank": ("company",)}
UNLOGGED_EVERY = 600
#: 这些模块里只有动作带「[ลูกค้า]」的行是客户的改动（动作「เพิ่ม [ลูกค้า]」，标识是客户代码）；其余行与客户缓存无关，
#: 既不补读也不登记整组重读。
CUSTOMER_TAGGED_MODULES = frozenset({"ใบจอง"})
_CUSTOMER_TAG = re.compile(r"^(\S+)\s*\[ลูกค้า\]$")
#: 客户模块名（总数变少 = 有人被删：标它待重读，凌晨全量按原生列表收敛）。
CUSTOMER_MODULE = "ลูกค้า"

#: 模块 → (归属的整组数据集, 是否支持按记录补读)。
#: 只登记**我们缓存里有的**表（覆盖度实测见任务记录），别的模块与我们无关。
MODULES = (
    ("ลูกค้า", "customers", True),               # 客户
    ("คำนำหน้านาม", "customers", False),          # 客户称谓（前缀）
    # 订车单：在订车单里快速建客记在这里（12-19 DMS-TEST 实测「เพิ่ม [ลูกค้า] | <客户代码>」，「ลูกค้า」里没有）；
    # 只取带「[ลูกค้า]」的行按客户代码补读，订车单自己的增改不归我们缓存（`CUSTOMER_TAGGED_MODULES`）。
    ("ใบจอง", "customers", True),
    ("สาขาของลูกค้า", "customers", False),        # 客户分店
    ("รุ่นรถ", "vehicles", False),               # 车型
    ("สีรถ", "vehicles", False),                 # 颜色
    ("ยี่ห้อรถยนต์", "vehicles", False),          # 品牌
    ("ประเภทรถ", "vehicles", False),             # 车辆类型
    ("ประเภทย่อย", "vehicles", False),           # 车辆子类型
    ("เกรด", "vehicles", False),                 # 等级
    ("ขนาดกำลังเครื่องยนต์", "vehicles", False),   # 发动机排量
    ("รหัสเครื่องยนต์", "vehicles", False),       # 发动机号
    ("หมวดแคมเปญ", "vehicles", False),           # 活动分组
    ("แคมเปญรถ", "vehicles", False),             # 车辆活动
    ("สินค้า", "vehicles", False),               # 商品
    ("หน่วยสินค้า", "vehicles", False),           # 商品单位
    ("บริษัท", "company", False),                # 公司
    ("สาขา", "company", False),                  # 分店
    ("ทีมสาขา", "company", False),               # 分店团队
    ("คลัง", "company", False),                  # 仓库
    ("งาน", "company", False),                   # 工单
    ("ออเดอร์", "company", False),               # 订单
    ("พนักงาน", "company", False),               # 员工
    ("ธนาคารของบริษัท", "company", False),        # 公司银行
    ("ตั้งค่าใบจอง", "company", False),            # 订车单设置（setcbc，12-19 DMS-TEST 实测：改它记在这个模块）
    ("บริษัทสินเชื่อ", "company", False),         # 金融公司
    ("จังหวัด", "geo", False),                   # 省
    ("อำเภอ", "geo", False),                     # 区
    ("ตำบล", "geo", False),                      # 镇
    ("รหัสไปรษณีย์", "geo", False),              # 邮编
)

def _state_store():
    """不淘汰的状态存储（``pearnly_core.execution.state``；用到时才导入，离线检查导入本模块不需要共用层）。"""
    from pearnly_core.execution import state as pearnly_state

    return pearnly_state.store()


def _state_release(key, owner):
    """原子释放自己持有的锁（``pearnly_core.execution.state.release``）。"""
    from pearnly_core.execution import state as pearnly_state

    return pearnly_state.release(key, owner)



def seeded(state):
    """基线是否已经建好。没建好就不能做增量判断。"""
    return bool((state or {}).get("seeded_at"))


# ── 互斥 ───────────────────────────────────────────────────────────────
def _lock_key(scope_key):
    return "dms-changes:" + scope_key


def _acquire(scope_key):
    """拿到牌子返回 token；别人在跑返回 None；Redis 不可用返回 ""（照做，不互斥）。"""
    token = frappe.generate_hash(length=16)
    try:
        store = _state_store()
        if not store.set(store.make_key(_lock_key(scope_key)), token, nx=True, ex=LOCK_SECONDS):
            return None
    except Exception:
        logger.warning("[dms changes] 互斥不可用，本轮不加锁继续")
        return ""
    return token


def _release(scope_key, token):
    if not token:
        return
    try:
        # 不淘汰的状态存储、按站点加前缀；只删自己那把（原先先读再删，中间别人刚拿到的锁会被误删）
        _state_release(_state_store().make_key(_lock_key(scope_key)), token)
    except Exception:
        logger.warning("[dms changes] 互斥释放失败（会自然过期）")


# ── 时点一：建基线 ─────────────────────────────────────────────────────
def seed(endpoint, actor=None):
    """把每个模块此刻的水位记下来。**本轮不补任何东西。**"""
    from pearnly_dms.adapter.operations import run_logged_in

    def capture(client, adapter):
        return _establish_baseline(endpoint, client=client, actor=actor or SERVICE_ACTOR)

    return run_logged_in(endpoint, capture, authoritative_read=True, background=True,
                         read_only_batch=True)


def _establish_baseline(endpoint, *, client, actor, base=None, expected_scope=None):
    base = (store.change_state(endpoint) if base is None else base) or {}
    modules = dict(base.get("modules") or {})
    limits, usage = EventLogLimits(), None
    complete = True
    for module, _dataset, _records in MODULES:
        try:
            seq, usage = eventlog_reader.head(client, module, limits=limits, usage=usage)
        except Exception as exc:
            # 读不到就先别写：没有基线比"错的基线"安全得多。
            logger.warning("[dms changes] 基线读不到（模块 %s）：%s", module, exc)
            complete = False
            break
        modules[module] = {"seq": seq, "dirty_since": 0, "checked_at": time.time()}
    now = time.time()
    incoming = {**base, "version": VERSION, "actor": base.get("actor") or actor,
                "modules": modules, "seed_attempt": now,
                "seeded_at": now if complete else float(base.get("seeded_at") or 0),
                "next_index": int(base.get("next_index") or 0) % len(MODULES)}
    store.merge_change_state(endpoint, incoming, base=base, expected_scope=expected_scope)
    logger.info("[dms changes] 基线%s（%s/%s 个模块）", "完成" if complete else "未完成",
                len(modules), len(MODULES))
    return {"ok": True, "seeded": complete, "modules": len(modules)}


# ── 时点二：操作顺手同步 ───────────────────────────────────────────────
def catch_up(endpoint, *, client, background=False):
    """**从不抛异常**：同步是顺手做的，坏了也不能让操作员那一笔变成失败。

    `background=True` 只由白天同步（`live_sync.pull`）传：读不懂太久时才做整组重读兜底。
    操作员那一笔顺手同步时不传 —— 不在操作员的路径上新增重读。

    返回读到没有：使用记录连不上、中途出错回 ``False``（白天同步据此记失败）；读到了、或这一轮不用读回 ``True``。"""
    try:
        return _catch_up(endpoint, client=client, background=background) is not False
    except Exception:
        logger.warning("[dms changes] 顺手同步没做完（不影响本次操作）", exc_info=True)
        return False


def _catch_up(endpoint, *, client, background=False):
    try:
        expected_scope = store.scope(endpoint)
    except Exception:
        return                      # 没有可用凭据 → 谈不上新鲜度
    token = _acquire(expected_scope)
    if token is None:
        return                      # 有别人在同步，跳过
    try:
        state = store.change_state(endpoint) or {}
        if not seeded(state):
            if time.time() - float(state.get("seed_attempt") or 0) < SEED_RETRY_SECONDS:
                return
            _establish_baseline(endpoint, client=client, actor=SERVICE_ACTOR,
                                base=state, expected_scope=expected_scope)
            return
        return _pull(endpoint, client=client, state=state, expected_scope=expected_scope,
                     background=background)
    finally:
        _release(expected_scope, token)


def _unreadable(exc):
    """使用记录回来了但内容读不懂（改版、`err::`、行形状不对）—— 只认这一个错误码（白名单）。"""
    return isinstance(exc, DmsClientError) and exc.error_code == UNREADABLE_CODE


def _pull(endpoint, *, client, state, expected_scope, background=False):
    started = time.monotonic()
    limits = EventLogLimits()
    usage = eventlog_reader.Usage(limits)
    modules = dict(state.get("modules") or {})
    order = list(MODULES)
    start = int(state.get("next_index") or 0) % len(order)
    order = order[start:] + order[:start]
    actor = state.get("actor") or SERVICE_ACTOR
    next_index = 0
    unreadable_run = 0
    unreachable = False

    for index, (module, dataset, per_record) in enumerate(order):
        if time.monotonic() - started > PULL_SECONDS or usage.requests >= PULL_REQUESTS:
            next_index = (start + index) % len(MODULES)
            break
        entry = dict(modules.get(module) or {})
        try:
            head, usage = eventlog_reader.head(client, module, limits=limits, usage=usage)
        except Exception as exc:
            # **绝不把"读不到"当成"没变化"**：水位不动。原因写进日志（错误文字不带响应正文），
            # 2026-10-11 对方改版时这里只说"读不到"，查了一晚上才知道是格式变了。
            if not _unreadable(exc):
                # 连不上（或任何别的错误）：整轮停手，下一轮从它重来。
                logger.warning("[dms changes] 使用记录读不到，本轮停止（模块 %s）：%s", module, exc)
                next_index = (start + index) % len(MODULES)
                unreachable = True
                break
            # 内容读不懂：只跳过这一个模块，其余照常；记下从何时起读不懂（跨轮保留）。
            logger.warning("[dms changes] 使用记录读不懂，跳过这个模块（模块 %s）：%s", module, exc)
            modules[module] = {**entry, "unreadable_since":
                               float(entry.get("unreadable_since") or 0) or time.time()}
            unreadable_run += 1
            if unreadable_run >= UNREADABLE_RUN:
                # 连着几个都读不懂＝整体改版：本轮停在它们之后，下一轮接着往后轮（每轮只花这几个请求）。
                next_index = (start + index + 1) % len(MODULES)
                break
            continue
        unreadable_run = 0
        if entry.pop("unreadable_since", None) is not None:
            modules[module] = dict(entry)   # 又读得懂了：先清掉标记（后面增量处理失败也不该留着它）
        try:
            advance = _advance_records if per_record else _advance
            entry, usage = advance(endpoint, client=client, module=module, dataset=dataset,
                                   entry=entry, head=head, limits=limits, usage=usage,
                                   actor=actor, expected_scope=expected_scope)
        except Exception:
            # 这一模块没处理成功：留着旧水位，下一轮再来；别的模块照常。
            logger.warning("[dms changes] 模块 %s 的增量处理失败，保留旧水位", module)
            continue
        modules[module] = entry

    incoming = {**state, "version": VERSION, "modules": modules,
                "next_index": max(0, next_index), "checked_at": time.time()}
    if background and not unreachable:   # 连不上就别再白等几个读取超时
        probe = _probe_new_customers(endpoint, client=client, state=state,
                                     expected_scope=expected_scope, started=started)
        if probe is not None:
            if probe.pop("deleted", False):
                entry = dict(modules.get(CUSTOMER_MODULE) or {})
                entry["dirty_since"] = _note_dirty(endpoint, "customers", entry, time.time(), actor)
                modules[CUSTOMER_MODULE] = entry
            incoming["customer_probe"] = probe
        marks = _unlogged_marks(endpoint, client=client, state=state, actor=actor, started=started)
        if marks is not None:
            incoming["unlogged"] = marks
    store.merge_change_state(endpoint, incoming, base=state, expected_scope=expected_scope)
    if background:
        _fallback_refresh(endpoint, modules, actor=actor)
    return not unreachable


def _probe_new_customers(endpoint, *, client, state, expected_scope, started):
    """读「已知最大客户编号」之后的几个客户档，读到的写回本地。返回新的探读位置（存进水位那一行）。

    读到 = 一份带客户代码的完整客户档；读不到、读不懂、读取出错一律只算「这个编号没有」，不写任何东西，
    所以返回形状认错最多晚一轮、不会写错。时间用的是这一轮剩下的预算（`PULL_SECONDS`）。
    本地还没有客户快照（刚绑定、首次全量没读完）就不探：没有起点。"""
    probe = dict(state.get("customer_probe") or {})
    start = int(probe.get("next") or 0)
    if start <= 0:
        try:
            top = store.customer_max_id(endpoint)
        except Exception:
            logger.warning("[dms changes] 本地客户最大编号读不到，这一轮不探读")
            return None
        if not top:
            return None
        start = top + 1
    following, cid, found, misses = start, start, 0, 0
    while found < PROBE_MAX and misses < PROBE_MISSES:
        if time.monotonic() - started > PULL_SECONDS:
            break
        fields = _probe_read(client, cid)
        if fields is None:
            misses += 1
        else:
            if not _probe_write(endpoint, cid, fields, expected_scope):  # loop-query: 每轮至多 PROBE_MAX 位
                break
            found, misses, following = found + 1, 0, cid + 1
        cid += 1
    # 总数说还有人没读到（`wide`）：从上一轮扫到的地方接着往后扫，跨过一串空号。
    scan = None
    if probe.get("wide") and found < PROBE_MAX:
        scan = max(int(probe.get("scan") or 0), cid)
        reads = 0
        while (reads < PROBE_SCAN_ROUND and scan < following + PROBE_SCAN_MAX and found < PROBE_MAX
               and time.monotonic() - started <= PULL_SECONDS):
            fields = _probe_read(client, scan)
            reads += 1
            if fields is not None:
                if not _probe_write(endpoint, scan, fields, expected_scope):  # loop-query: 每轮至多 PROBE_MAX 位
                    break
                found, following = found + 1, scan + 1
            scan += 1
        if scan >= following + PROBE_SCAN_MAX:
            scan = None   # 扫到头了：交给总数信号的半小时期限（到期标待重读、凌晨全量）
    if found:
        logger.info("[dms changes] 客户编号探读：补进 %s 位（到编号 %s）", found, following - 1)
    out = {"next": following, "checked_at": time.time()}
    out.update(_count_signal(client, probe, found, started, capped=found >= PROBE_MAX))
    if out.get("wide") and scan is not None and scan > following:
        out["scan"] = scan
    return out


def _probe_write(endpoint, cid, fields, expected_scope):
    """探读到的一位写进完整客户组；写不成返回 False（这一轮停在这里，下一轮再读）。"""
    try:
        if store.probed_customer(endpoint, str(cid), fields, expected_scope=expected_scope):
            return True
        return False   # 完整客户组不在了（换了读档账号等）：不写、不前进
    except Exception as exc:
        store.report_too_large(exc, endpoint)
        logger.warning("[dms changes] 探读到的新客户写回失败（编号 %s），下一轮再读", cid)
        return False


def _count_signal(client, probe, found, started, *, capped):
    """客户总数与上一轮比：多出来的应当正好是这一轮探读进来的那几位。

    * 多出来的比探读到的多 → 新编号前面隔着空号：下一轮接着往后扫（`wide`）；这一轮读满了上限的不算（下一轮接着读）；
    * 上一轮多出来没读到的记在 `owed`，这一轮读到的先抵它们（否则下一轮读到时会被当成「有人被删」）；
      放宽读了 `PENDING_SECONDS` 仍对不上就不再放宽，标客户组待重读；
    * 比「上一轮 + 欠着的 + 探读到的」少 → 有人被删：返回 `deleted`，调用方标客户组待重读（凌晨按原生列表收敛）；
    * 读不到总数 → 什么都不判，保留上一轮的数（下一轮再比）。"""
    last, owed = probe.get("count"), int(probe.get("owed") or 0)
    keep = {key: probe[key] for key in ("count", "owed", "owed_since") if probe.get(key) is not None}
    if time.monotonic() - started > PULL_SECONDS:
        return keep
    try:
        count = customer_count(client, limits=RECORD_LIMITS)
    except Exception:
        logger.warning("[dms changes] 客户总数读不到，这一轮不比对")
        return keep
    out = {"count": count}
    if last is None:
        return out
    # `owed`：上一轮总数已经多出来、但还没读到的那几位（读满上限、或编号跳得远）——这一轮读到的先抵它们。
    surplus = count - int(last) + owed - found
    if surplus > 0:
        since = float(probe.get("owed_since") or 0) or time.time()
        if time.time() - since > PENDING_SECONDS:
            # 扫了半小时仍对不上（编号不在已知最大之后，或读档账号看不到）：不再扫，交凌晨全量。
            out["deleted"] = True
            logger.info("[dms changes] 客户总数多出 %s 位一直没读到，客户组标待重读", surplus)
            return out
        out.update(owed=surplus, owed_since=since)
        if not capped:
            out["wide"] = True
            logger.info("[dms changes] 客户总数多出 %s 位探读没读到，下一轮接着往后扫", surplus)
    elif surplus < 0:
        out["deleted"] = True
        logger.info("[dms changes] 客户总数变少（%s → %s），客户组标待重读", last, count)
    return out


def _unlogged_marks(endpoint, *, client, state, actor, started):
    """每 `UNLOGGED_EVERY` 秒一次：读 `UNLOGGED_TABLES` 的记号，和上一次比，变了的表重读它那一组。

    第一次只记下记号；某一组读不出记号就这一组不比（保留上一次的）。返回新的 `unlogged` 条目，不到时候返回 None。"""
    seen = dict(state.get("unlogged") or {})
    now = time.time()
    if not UNLOGGED_TABLES or now - float(seen.get("checked_at") or 0) < UNLOGGED_EVERY:
        return None
    if time.monotonic() - started > PULL_SECONDS:
        return None
    old = dict(seen.get("marks") or {})
    marks = dict(old)
    for dataset, kinds in UNLOGGED_TABLES:  # loop-query: 固定三组（车型 / 公司 / 客户小表），每 10 分钟一次
        try:
            fresh = table_marks(client, kinds)
        except Exception:
            logger.warning("[dms changes] %s 的表记号读不到，这一轮不比", dataset)
            continue
        marks.update(fresh)
        for kind in kinds:
            if kind not in old or old[kind] == fresh[kind]:
                continue
            targets = (dataset, *UNLOGGED_ALSO.get(kind, ()))
            logger.info("[dms changes] 没有使用记录的表变了（%s），重读 %s", kind, ", ".join(targets))
            # 有一组没登记上就保留旧记号：下一轮还会看到「变了」再排一次（已排上的组由队列去重）。
            queued = [_request_group(endpoint, target, actor=actor) for target in targets]  # loop-query: 每张表最多两组，变了才登记
            if not all(queued):
                marks[kind] = old[kind]
    return {"checked_at": now, "marks": marks}


def _request_group(endpoint, dataset, *, actor):
    """重读一组：客户组小表走单独的小任务，其余走整组重读登记。登记不上返回 False。"""
    if dataset == "customer_aux":
        return _request_aux_refresh(endpoint)
    return _request_refresh(endpoint, dataset, actor=actor)


#: `UNLOGGED_TABLES` 里只有一张表单、没有列表的（`status=n` 打开就是现值）。
UNLOGGED_SINGLETONS = frozenset({"numdayspullcarback", "businessowner", "setcbc"})
#: 列表表记号读第 1 页的行数（这几张表都很小：DMS-TEST 0–2 行）。
MARK_ROWS = 100
_LIST_PARAMS = {"sd": "", "ftd": "1", "selcolsort": "1", "selcolsorttype": "1"}


def table_marks(client, kinds):
    """几张表各自的「变没变」记号，每张 1 个请求（12-19 G5）。

    * 列表表：第 1 页的内容摘要——增、删、改名都会变（DMS-TEST 实测 cargear / cusbank 改名不进使用记录、
      总数也不变，只有列表内容变）；一页装不下时再加原生总数，超出那一页的改名留给凌晨；
    * 单表：那一张表单现有值的摘要。
    回的不是原生形状（`err::`、登录页……）就抛，调用方当这一组没比。"""
    import hashlib
    import json

    marks = {}
    for kind in kinds:  # loop-query: 固定几张小表，不查本地库
        if kind in UNLOGGED_SINGLETONS:
            body = str(client._post_text(kind + "/form.php", {"status": "n"}) or "")
            if body.lstrip().startswith("err::") or "<form" not in body.lower():
                raise DmsClientError("native table form is unusable", UNREADABLE_CODE)
            values = client._parse_form_defaults(body)
            marks[kind] = "h:" + hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False)
                                                .encode()).hexdigest()[:16]
            continue
        body = str(client._post_text(kind + "/component/showdata.php",
                                     {**_LIST_PARAMS, "sdtamt": str(MARK_ROWS), "sdtpage": "1"}) or "")
        head = body.lstrip()
        if head.startswith("ndt::"):
            marks[kind] = "p:0"
            continue
        if not head.startswith("dt::"):
            raise DmsClientError("native table page is unusable", UNREADABLE_CODE)
        rows = len(re.findall(r"\bdata-val\s*=", body, re.I))
        text = " ".join(re.sub(r"<[^>]+>", " ", head[len("dt::"):]).split())
        mark = "p:%d:%s" % (rows, hashlib.sha256(text.encode()).hexdigest()[:16])
        if rows >= MARK_ROWS:
            count = re.fullmatch(r"dt::(0|[1-9][0-9]{0,8})",
                                 str(client._post_text(kind + "/component/showdata.php", dict(_LIST_PARAMS)) or "").strip())
            if not count:
                raise DmsClientError("native table count is unusable", UNREADABLE_CODE)
            mark += ":n" + count[1]
        marks[kind] = mark
    return marks


def _probe_read(client, cid):
    try:
        fields = read_customer_complete(client, str(cid), limits=RECORD_LIMITS)
    except Exception:
        return None
    if not isinstance(fields, dict) or not str(fields.get("cuscode") or "").strip():
        return None
    return fields


def _fallback_refresh(endpoint, modules, *, actor):
    """白天同步的兜底：车辆、公司组有模块读不懂满 `STALL_SECONDS`，就走现有的整组重读。

    只扫内存里的模块条目；平时没有读不懂的模块，什么都不做（不读库、不登记）。
    这一组正在读，或 `STALL_REFRESH_SECONDS` 内读过、试过（完成时刻与请求更新时刻取较晚的），就不再排。
    客户、地址组白天绝不在这里重读（一次可能一个多小时，ADR-014），读不懂时仍留给凌晨全量。
    """
    from pearnly_dms.adapter.live_sync import HEAVY_DATASETS

    now = time.time()
    stalled = []
    for module, dataset, _records in MODULES:
        since = float((modules.get(module) or {}).get("unreadable_since") or 0)
        if (since and now - since >= STALL_SECONDS and dataset not in HEAVY_DATASETS
                and dataset not in stalled):
            stalled.append(dataset)
    for dataset in stalled:
        try:
            status = manual.status(endpoint, dataset, reader="authority")
        except Exception:
            logger.warning("[dms changes] 整组重读状态读不到（%s），这一轮不兜底", dataset)
            continue
        last = max(float(status.get("completed_at") or 0), float(status.get("updated_at") or 0))
        if status.get("state") in manual.ACTIVE or now - last < STALL_REFRESH_SECONDS:
            continue
        logger.warning("[dms changes] 使用记录读不懂已满 %s 秒，整组重读兜底（%s）", STALL_SECONDS, dataset)
        _request_refresh(endpoint, dataset, actor=actor)


def _advance(endpoint, *, client, module, dataset, entry, head,
             limits, usage, actor, expected_scope):
    """整组模块推进一步（`_advance_group`）；客户组小表（`AUX_MODULES`）另外：流水号比上次排任务时大
    就排一次小表重读，`aux_seq` 记到这次的流水号（整组待重读期间水位不动，不能拿它判断，否则每分钟重排）。"""
    seen = None
    if module in AUX_MODULES and entry.get("seq") is not None:
        seen = max(int(entry.get("aux_seq") or 0), int(entry.get("seq") or 0))
        if head > seen:
            _request_aux_refresh(endpoint)
            seen = head
    out, usage = _advance_group(endpoint, client=client, module=module, dataset=dataset, entry=entry,
                                head=head, limits=limits, usage=usage, actor=actor,
                                expected_scope=expected_scope)
    if seen is not None and ("aux_seq" in entry or seen != int(entry.get("seq") or 0)):
        out = {**out, "aux_seq": seen}   # 平时不多写一个键
    return out, usage


def _advance_group(endpoint, *, client, module, dataset, entry, head,
                   limits, usage, actor, expected_scope):
    """把一个整组模块（车型、公司、地址……）推进到"此刻"。返回 `(新的水位条目, 用量)`。

    `head` 是这个模块此刻最新一行的流水号。这些组小、整组重读几分钟就完，所以
    "有变化就登记整组重读、落地前不再翻流水"。客户组按记录补读，走 `_advance_records`。"""
    now = time.time()
    dirty = float(entry.get("dirty_since") or 0)
    if dirty:
        if _refreshed(endpoint, dataset, since=dirty):
            return {"seq": head or int(entry.get("seq") or 0),
                    "dirty_since": 0, "checked_at": now}, usage
        if now - dirty > REFRESH_COOLDOWN_SECONDS and _request_refresh(endpoint, dataset, actor=actor):
            dirty = now
        return {"seq": entry.get("seq") or 0,
                "dirty_since": dirty, "checked_at": now}, usage

    if entry.get("seq") is None:
        # 还没有基线（例如基线任务没跑成）：先记下此刻的水位，本轮不补东西。
        return {"seq": head, "dirty_since": 0, "checked_at": now}, usage

    cursor = int(entry.get("seq") or 0)
    if head == cursor:
        return {**entry, "checked_at": now}, usage
    if head < cursor:
        # 最新一行比水位还旧（记录被删）：这一段少了什么没法判断，按"未知"处理。
        return {"seq": head,
                "dirty_since": _note_dirty(endpoint, dataset, entry, now, actor),
                "checked_at": now}, usage

    events, newest, complete = _new_events(client, module, cursor=cursor, limits=limits,
                                           usage=usage, head=head)
    if not complete or not events:
        return {"seq": cursor,
                "dirty_since": _note_dirty(endpoint, dataset, entry, now, actor),
                "checked_at": now}, usage
    if _request_refresh(endpoint, dataset, actor=actor):
        # 整组重读已登记：水位推进到最新，dirty 标记等它落地才对账。
        return {"seq": newest, "dirty_since": now, "checked_at": now}, usage
    return {**entry, "checked_at": now}, usage


def _advance_records(endpoint, *, client, module, dataset, entry, head,
                     limits, usage, actor, expected_scope):
    """客户组：**每条改动各自补读，一条认不出不连累别的，也不冻结之后的改动**（2026-10-06）。

    以前一条认不出就把整组标成待重读，而待重读期间不再翻流水——白天出一次意外，当天后面
    所有客户改动都要等凌晨全量。现在：
    * 能认出的客户当场补进缓存；
    * 认不出的客户代码挂进 ``pending``，之后每轮再试，满 ``PENDING_SECONDS`` 仍不行才交凌晨全量；
    * 点不出记录（标识为空）、删除、积压翻不完、对不上账 → 照旧登记整组重读（白天留给凌晨），
      但水位照常前进、能认出的照常补；
    * 待重读期间新来的改动照常逐条处理，整组重读落地后清掉待重读标记和 pending；
    * 只有"该登记整组重读却登记不上"时才不推进水位，下一轮从原处重来，保证不悄悄丢。
    """
    now = time.time()
    dirty = float(entry.get("dirty_since") or 0)
    pending = dict(entry.get("pending") or {})
    if dirty and _refreshed(endpoint, dataset, since=dirty):
        dirty, pending = 0.0, {}   # 整组重读已经覆盖了这之前的一切

    if entry.get("seq") is None:
        return {"seq": head, "dirty_since": dirty,
                "pending": pending, "checked_at": now}, usage

    cursor = int(entry.get("seq") or 0)
    events, newest, gap = [], cursor, False
    if head < cursor:
        newest, gap = head, True   # 最新一行比水位还旧（记录被删）：按"未知"处理
    elif head > cursor:
        events, newest, complete = _new_events(client, module, cursor=cursor, limits=limits,
                                               usage=usage, head=head)
        gap = not complete or not events
    if module in CUSTOMER_TAGGED_MODULES:
        events = _customer_events(events)   # 先筛：订车单自己的行不该让这一轮去加载整份客户缓存
    retry = {code: since for code, since in pending.items() if now - float(since) <= PENDING_SECONDS}
    expired = len(retry) < len(pending)
    if not events and not retry and not gap and not expired:
        # 没有新改动、也没有待重试的：只记一下检查时刻（不加载整份客户缓存）。订车单里筛掉的那些行照常越过。
        return {"seq": newest, "dirty_since": dirty, "pending": {},
                "checked_at": now}, usage
    unresolved, needs_group = _apply_customers(client, events, endpoint=endpoint,
                                               expected_scope=expected_scope, retry=list(retry))
    pending = {code: retry.get(code, now) for code in unresolved}
    if len(pending) > PENDING_MAX:
        pending = dict(sorted(pending.items(), key=lambda item: item[1])[-PENDING_MAX:])
        expired = True
    if gap or needs_group or expired:
        marked = _note_dirty(endpoint, dataset, {"dirty_since": dirty}, now, actor)
        if not marked:
            # 整组重读登记不上：不推进水位，下一轮从原处重来（补读过的客户再读一次无害）。
            return {**entry, "dirty_since": dirty, "pending": dict(entry.get("pending") or {}),
                    "checked_at": now}, usage
        dirty = marked
    return {"seq": newest, "dirty_since": dirty, "pending": pending,
            "checked_at": now}, usage


def _customer_events(events):
    """别的模块里与客户有关的那几行，动作还原成原生的「เพิ่ม / แก้ไข / ลบ」；其余行丢掉。"""
    out = []
    for event in events:
        matched = _CUSTOMER_TAG.match(str(event.action or "").strip())
        if matched:
            out.append(dataclasses.replace(event, action=matched.group(1)))
    return out


def _note_dirty(endpoint, dataset, entry, now, actor):
    """需要整组重读：登记成功就记下时刻，登记不上就保持原样（下一轮再试）。"""
    since = float(entry.get("dirty_since") or 0)
    if since and now - since <= REFRESH_COOLDOWN_SECONDS:
        return since
    return now if _request_refresh(endpoint, dataset, actor=actor) else since


def _new_events(client, module, *, cursor, limits, usage, head=0, pages=MAX_NEW_PAGES):
    """游标之后的新事件（按流水号从新到旧、去重）。返回 `(事件, 见到的最新流水号, 是否完整)`。

    "完整"＝**第 1 页**里就碰到了流水号不大于游标的行。对方按日期时间排、同一秒先后不定，分页又是按偏移
    （2026-10-11）：要翻到第 2 页时，压在页边的同一秒几行可能有一行两页都没出现，所以只要翻过第 1 页就算
    不完整（照常补翻到的，再交整组重读）。翻到底都没碰到游标（游标为 0 的除外）说明游标那段记录已被删，
    页数用满还没追到游标是积压太多 —— 也都不完整。平时每分钟的新改动远少于一页，碰不到这些情况。

    往回翻时某页**内容读不懂**（例如一行缺账号，挤出最新几行后还会在这 200 行里停很久）：同样算不完整，
    最新流水号至少记到 `head`（这个模块此刻最新一行），交整组重读 —— 以前异常被上层吞掉，
    这个模块就永远停在旧水位、每轮白翻一遍。连不上等其他错误照旧往上抛（保留旧水位，下一轮重来）。

    第 1 页读不懂先只读最上面 `REREAD_ROWS` 行再试一次（2027-01-02：ris 订车单 12-21、12-22 偶发三次，下一轮又能读）：
    整页 200 行里只要有一处读不懂就全不要，而新改动平时就在最上面几行。小页读得懂又碰到游标就是完整的；
    小页也读不懂、或没碰到游标，照旧按不完整。只换读法，不放宽校验。
    """
    events, seen, newest = [], set(), cursor
    for number in range(1, pages + 1):
        try:
            rows, usage = eventlog_reader.page(client, module, page_number=number,
                                               limits=limits, usage=usage)
        except DmsClientError as exc:
            if not _unreadable(exc):
                raise
            if number == 1 and limits.page_size > REREAD_ROWS:
                logger.warning("[dms changes] 使用记录第 1 页读不懂（模块 %s），改读 %s 行：%s", module, REREAD_ROWS, exc)
                rows, newest, complete = _new_events(client, module, cursor=cursor, usage=usage, head=head, pages=1,
                                                     limits=dataclasses.replace(limits, page_size=REREAD_ROWS))
                return rows, newest if complete else max(newest, head or 0), complete
            logger.warning("[dms changes] 使用记录第 %s 页读不懂（模块 %s），按不完整交整组重读：%s",
                           number, module, exc)
            return _newest_first(events), max(newest, head or 0), False
        if not rows:
            return events, newest, cursor == 0 and number == 1
        newest = max(newest, rows[0].seq)
        for event in rows:
            if event.seq > cursor and event.seq not in seen:
                seen.add(event.seq)
                events.append(event)
        if rows[-1].seq <= cursor:
            return _newest_first(events), newest, number == 1
        if len(rows) < limits.page_size:
            return _newest_first(events), newest, cursor == 0 and number == 1
    return _newest_first(events), newest, False


def _newest_first(events):
    return sorted(events, key=lambda event: event.seq, reverse=True)


# ── 按记录补读（目前只有客户） ──────────────────────────────────────────
def _apply_customers(client, events, *, endpoint, expected_scope, retry=()):
    """把流水点名的客户（以及上几轮没认出、还在重试期内的 ``retry``）逐个补读回缓存。

    返回 ``(认不出的客户代码, 是否需要整组重读)``。每个客户各自成败，一个失败不影响其他。

    流水里点名客户用的是**客户代码**（รหัสลูกค้า），不是身份证号；本产品建的客户代码恰好
    等于证号，车行自编代码的不是（2026-10-06 实测，见 `search_customer_by_code`）。
    标识为空的事件点不到具体记录 → 需要整组重读。

    删除：不逐条猜"删掉之后还剩什么"，但**必须先把自己这条 overlay 撤掉** ——
    overlay 会被下一次整组重读当成必须读到的目标，留着它会让客户缓存永久读不出来。
    撤掉之后仍然交整组重读（由它按原生列表决定这条客户到底还在不在）。

    认不出（读档账号的列表里找不到、读取失败、读回来的代码对不上）→ 留日志、交回调用方挂起重试，
    不猜客户号。
    """
    known = store.customer_codes(endpoint)
    targets, needs_group = [], False
    for event in events:
        target = str(event.target or "").strip()
        if not event.names_record or not target:
            needs_group = True       # 点不到记录 → 交给整组重读
            continue
        if event.action == eventlog_reader.ACTION_DELETE:
            cid = known.get(target)
            if cid:
                store.forget_customer(endpoint, cid, expected_scope=expected_scope)
            needs_group = True
            if target in targets:
                targets.remove(target)
            continue
        if target not in targets:
            targets.append(target)
    for code in retry:
        if code not in targets:
            targets.append(code)
    unresolved = []
    for target in targets:
        try:
            cid = known.get(target) or _search_customer(client, target)
            fields = read_customer_complete(client, cid, limits=RECORD_LIMITS) if cid else None
            if not fields or str(fields.get("cuscode") or "").strip() != target:
                raise LookupError("not resolved")
            store.verified_customer(endpoint, cid, fields, expected_scope=expected_scope)
        except Exception as exc:
            store.report_too_large(exc, endpoint)
            # 原因：采集器的固定短语（`DmsClientError`）或"没认出"；其它异常只记类名，不记客户字段。
            reason = str(exc) if isinstance(exc, DmsClientError) else type(exc).__name__
            logger.warning("[dms changes] 客户代码 %s 这一轮补不上（读档账号看不到、读取失败或代码已改），"
                           "之后再试，过期交凌晨全量：%s", target, " ".join(reason.split())[:200])
            unresolved.append(target)
    return unresolved, needs_group


def _search_customer(client, target):
    """按客户代码反查客户号；找不到或有歧义都返回空（由 `snapshot_reader` 严格判定）。"""
    from pearnly_dms.client.snapshot_reader import search_customer_by_code

    return search_customer_by_code(client, target, limits=RECORD_LIMITS)


# ── 客户组小表（称谓、客户分店）白天单独重读 ───────────────────────────────
def _request_aux_refresh(endpoint):
    """排一个只读客户组小表的后台任务（同一连接去重，不叠加）。排不上记日志并返回 False：凌晨照读。"""
    try:
        from pearnly_core.transaction.queue import enqueue_once

        enqueue_once("pearnly_dms.adapter.snapshot_sync.refresh_customer_aux", endpoint=endpoint,
                     queue=manual.QUEUE, timeout=300, job_id=f"dms-customer-aux-{endpoint}")
        return True
    except Exception:
        logger.warning("[dms changes] 客户组小表重读排不上，留给凌晨")
        return False


# ── 整组重读的登记 ─────────────────────────────────────────────────────
def _refreshed(endpoint, dataset, *, since):
    """这个数据集是不是在我们登记之后真的整组读过一遍。"""
    try:
        return float(manual.status(endpoint, dataset, reader="authority").get("completed_at") or 0) >= since
    except Exception:
        return False


def _request_refresh(endpoint, dataset, *, actor):
    """登记一次整组重读（走既有队列，不阻塞操作员）。登记不上返回 False。

    白天窗口内客户/地址这两个大组**不马上读**（一次可能一个多小时，会长时间占着账号），
    只算"已处理"：模块保持待重读，由凌晨全量完成后 `_refreshed` 自然对上账（ADR-014）。
    """
    from pearnly_dms.adapter import live_sync

    if live_sync.defer_heavy(dataset):
        logger.info("[dms changes] daytime: %s group read left for the nightly refresh", dataset)
        return True
    try:
        manual.request(endpoint, dataset, reader="authority", actor=actor or SERVICE_ACTOR)
        return True
    except Exception:
        logger.warning("[dms changes] 整组重读登记失败（%s）", dataset)
        return False
