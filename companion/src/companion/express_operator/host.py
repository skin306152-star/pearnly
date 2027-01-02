# -*- coding: utf-8 -*-
"""代录宿主：写账线（``worker``）领到 ``entry_mode=operator`` 的单时交到这里，CC 窗口经桥（``tomo_bridge``）在这里看进度、控制。

- 写账队列一次交一张；同一批（载荷 ``operator.batch.id``）的单共用一个 ``batch.Runner``：第一张时开 Express（或接管已开着的、
  核对公司），每种单第一次先探路；批次最后一张（``index == total``）录完或人点停止 → 正常退出 Express；
  队列空了还剩没来的单（被别处拦下）时，空闲 ``IDLE_CLOSE_S`` 秒后也退出，释放授权名额；
- 后台做法（``bg_desk``）：不碰真键盘鼠标，人照常用电脑、锁屏都不停；只有人在 Express 里操作才暂停（``presence``）；
- 账套锁由写账线拿着（与直写同一把 PEARNLY.LCK）；放弃即作废、两道作废闸、断点续录都在 ``batch`` / ``engine`` 里；
- 批次文件与存档截图只在本机（``%APPDATA%\\Pearnly\\operator``），截图满 30 天按批次日期自动删（开始前、结束后、CC 启动时）。

不代录时不导入本模块（写账线按需导入），不开线程、不轮询。

执行目标（ADR-026）：按载荷 ``operator.target`` 选装配函数（:data:`ASSEMBLERS`）。``express`` 就是 :func:`express_factory`（原来的
那段装配原样）；``mrerp``（网页，:func:`mrerp_factory` → ``mrerp_operator.host.assemble``）只在开关打开时装（与心跳报的能力同一个
开关，``payload_contract.operator_targets``）；没装的目标不开批次、不碰任何账本，这一张按「不支持」回执。
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

from . import contract as K
from .draft import Draft, from_payload
from ..logger import get_logger

log = get_logger(__name__)

IDLE_CLOSE_S = 120
HELD_CHECK_S = 60  # 留着等人的 Express：空闲时隔多久看一次框答没答完（只读）
CHANGING_S = 120     # 换账套中途出了意外、一直没建起录单台的（主档没建成等），过这么久就不再护着
STOPS_KEPT_S = 24 * 3600   # 停止的时刻记多久（只跟正在办的那一件比，记久了没有用）
RECENT_SHOWN = 50  # CC 窗口里列出的最近任务数
# 本机记下「代录开 / 接管的 Express」：进程号 → 批次、账套、程序，正常退出后删掉（主会话 10-27）
EXPRESS_MARKS = "express.json"
BANK_LEDGER = "bank ledger"   # 半截单说明的开头：服务端据此多说一句核对银行流水（``express_operator.feed.next_step``）
# CC 启动后等这么久：原批次的单没派回来接管上次留下的 Express，才按 Express 原生方式收拾掉它
ORPHAN_GRACE_S = 180
_MARKS_LOCK = threading.Lock()


def read_marks(root: Path) -> Dict[str, Dict]:
    try:
        found = json.loads((Path(root) / EXPRESS_MARKS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _write_marks(root: Path, marks: Dict[str, Dict]) -> None:
    path = Path(root) / EXPRESS_MARKS
    if not marks:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(marks, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def mark_opened(root: Path, pid: int, batch_id: str, exe: str, account_dir: str) -> None:
    with _MARKS_LOCK:
        marks = read_marks(root)
        before = marks.get(str(int(pid))) or {}
        marks[str(int(pid))] = {"batch": batch_id, "exe": exe, "account_dir": account_dir, "at": time.time(),
                                **({name: before[name] for name in ("user_form", "users", "own_form") if before.get(name)}
                                   if before.get("batch") == batch_id else {})}
        _write_marks(root, marks)


def mark_user_form(root: Path, pid: Optional[int], engine=None) -> None:
    """这个 Express 里压着用户没存的半张单（``engine.user_form_kept``）、CC 自己那张开在哪个窗口：记在它的进程号上，CC 重启后收拾时不关人的、
    认得出自己的（O4、D-283）。"""
    with _MARKS_LOCK:
        marks = read_marks(root)
        if pid is not None and str(int(pid)) in marks:
            info = marks[str(int(pid))]
            info["user_form"] = engine is None or bool(engine.user_form_kept)
            if engine is not None:
                info["users"], info["own_form"] = sorted(engine.users), engine.my_form
            _write_marks(root, marks)


def _know_forms(engine, info: Dict) -> None:
    """接管上次留下的 Express：人的单、CC 自己的单各开在哪个窗口。"""
    engine.user_form_kept = bool(info.get("user_form"))
    engine.users, engine.my_form = {int(one) for one in info.get("users") or []}, int(info.get("own_form") or 0)


def unmark(root: Path, pid: int) -> None:
    with _MARKS_LOCK:
        marks = read_marks(root)
        if marks.pop(str(int(pid)), None) is not None:
            _write_marks(root, marks)


def express_alive(pid: int) -> bool:
    """这个进程号还是不是一个在跑的 Express（进程号会被别的程序复用：名字对不上的不认；名字按 ``program.is_express_name``）。"""
    import sys

    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return False
        code = wintypes.DWORD()
        if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:  # STILL_ACTIVE
            return False
        from .program import is_express_name

        return is_express_name(buffer.value)
    finally:
        kernel.CloseHandle(handle)


def _before_open(draft, payload: Dict, account_dir) -> Optional[Dict]:
    """:func:`precheck.before_open`；账套目录不在（测试的假账套、断线）或查的时候出错都不拦，照录。"""
    from .precheck import before_open

    try:
        return before_open(draft, payload, account_dir) if Path(str(account_dir)).is_dir() else None
    except Exception as error:  # noqa: BLE001
        log.warning("operator precheck failed · %s: %s", type(error).__name__, str(error)[:200])
        return None


def _refit(draft, account_dir) -> bool:
    """把草稿的单价与折扣按这本账套的小数位换好（``draft.fit_lines``，同开工前检查里的那一步）；读不到位数、账套目录不在回 False。"""
    from .draft import fit_lines
    from .precheck import places

    try:
        digits = places(account_dir) if Path(str(account_dir)).is_dir() else None
        if not digits:
            return False
        fit_lines(draft, *digits)
        return True
    except Exception as error:  # noqa: BLE001
        log.warning("operator refit failed · %s: %s", type(error).__name__, str(error)[:200])
        return False


def operator_root() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "Pearnly" / "operator"


class Host:
    def __init__(self, root: Optional[Path] = None, *, factory: Optional[Callable] = None,
                 notify: Callable[[Dict], None] = lambda _s: None, clock: Callable[[], float] = time.time,
                 alive: Callable[[int], bool] = express_alive, assemblers: Optional[Dict[str, Callable]] = None,
                 precheck: Optional[Callable] = None, refit: Optional[Callable] = None):
        self.root = Path(root or operator_root())
        self.factory = factory or default_factory
        # 每种执行目标一个装配函数；``factory`` 是 Express 的（测试注入假 Express 用它）；MR.ERP 只在开发开关打开时装（ADR-026）
        self.assemblers: Dict[str, Callable] = {**enabled_assemblers(), K.TARGET_EXPRESS: self.factory,
                                                **(assemblers or {})}
        self.notify, self.clock, self.alive = notify, clock, alive
        self.precheck = precheck or _before_open  # 动 Express 之前核这张要的码都在账套里（测试的假账套没有 DBF，注入自己的）
        self.refit = refit or _refit
        self.started_at = clock()
        self._orphans_done = False
        self._stops: Dict[str, float] = {}   # 批次号 → 人最近一次点停止的时刻：换账套那会儿没有录单台，停止照样要算数
        self._arrived: tuple = ("", 0.0)     # 写账线正在办的这一件与领到它的时刻：不比它早的停止才是冲着它来的
        self._changing: tuple = ("", 0.0)   # 正在换账套、还没建好录单台的那一批：这会儿不删、不收尾它的记录
        self._cut: Dict[str, tuple] = {}   # 批次号 → 重启时录到一半的（单据号, 写账件号）：留下的 Express 收干净了，等那一件派回来接着录
        self._holder = ""  # 最近一次判出「留着等人」时，留着 Express 的是哪张单（站点上的单据编号，随等账套回执带回）
        self.runners: Dict[str, object] = {}
        self.parts: Dict[str, Dict] = {}  # 批次号 → 这一批的 desk / evidence / presence（实时画面、证据用）
        self.last_used: Dict[str, float] = {}
        self.lock = threading.Lock()

    # ── 写账线 ────────────────────────────────────────────────────────────
    def handle(self, task_id: str, payload: Dict, settings, member=None) -> Dict:
        """录一张。回 ``{"status": saved / human / stopped / skipped / waiting, "docnum", "reason", "detail", "meta"}``。

        ``settings``：这张单的 Express 设置（``ExpressSettings``：程序、账套目录、公司）；``member``：领到这张单的成员配置
        （``CompanionConfig``：站点地址、令牌、通道），AI 接手的模型调用走它的通道（11-05 测试机：原来拿 ExpressSettings
        建通道，没有令牌，每一批都没接上 AI）。

        ``task_id``：写账件号（写账线给 ``task_journal.key_of``：同一件写账每次派都一样，投递号会换）。同一件再派来照上次的结果；
        换了号是站点按原批次号交来的新指令，已停的这一批重新打开（``batch.Runner.add``）。

        录到一半断了、没读到账套里有没有它的，回执说明里带 ``maybe_written``（12-22）：等账套 / 等网络的看批次文件（:meth:`maybe_written`），
        转人工的只在这一轮没读成账套时带（读过的照结论回）；登录、开公司时断的还没开始录，不带。只有 Express 目标。"""
        result = self._enter(task_id, payload, settings, member)
        if K.target_of(payload) != K.TARGET_EXPRESS or result["status"] == "saved":
            return result
        runner, doc = self._entered(payload, task_id)
        if self.maybe_written(payload, task_id) if result["status"] == "waiting" else (
                doc is not None and not doc.held and getattr(runner, "unread", "") == doc.doc_id):
            result["meta"] = {**(result.get("meta") or {}), K.MAYBE_WRITTEN: True}
        return result

    def _entered(self, payload: Dict, task_id: str):
        """交来的这张在本机的批次与记录（内存里的，没有就读批次文件）；没录过的回 ``(None, None)``。"""
        info = (payload.get("operator") or {}).get("batch") or {}
        batch_id = str(info.get("id") or f"single-{task_id}")
        state, _store = self._state_of(batch_id)
        return self.runners.get(batch_id), state.doc(str(info.get("doc") or task_id)) if state is not None else None

    def maybe_written(self, payload: Dict, task_id: str) -> bool:
        """这张在这台电脑上录到一半、或已录成过：还没读账套就要回执时（够不到账套、被占着、断网）据此说明。这一批在别的账套里录过的也算。"""
        _runner, doc = self._entered(payload, task_id)
        found = [doc]
        info = (payload.get("operator") or {}).get("batch") or {}
        try:
            store = self._state_of(str(info.get("id") or f"single-{task_id}"))[1]
            found += [one.doc(str(info.get("doc") or task_id)) for one in store.aside(str(info.get("id") or f"single-{task_id}"))]
        except (OSError, ValueError, KeyError, TypeError):
            return True   # 读不出就是不知道
        return any(one is not None and (one.recheck or one.status in (K.ENTERING, K.SAVED)) for one in found)

    def _enter(self, task_id: str, payload: Dict, settings, member=None) -> Dict:
        info = (payload.get("operator") or {}).get("batch") or {}
        batch_id = str(info.get("id") or f"single-{task_id}")
        target = K.target_of(payload)
        factory = self.assemblers.get(target)
        if factory is None:
            # 这一版还不会录这个目标（ADR-026）：不开批次、不碰任何账本，这一张转人工（原因沿用「这种单暂不支持」）
            return {"status": "human", "reason": "unsupported",
                    "detail": f"operator target {target[:20]!r} is not available in this CC Desktop version",
                    "meta": {"batch": batch_id, "target": target[:20]}}
        # 单据号用站点上这张单的编号（载荷 operator.batch.doc），页面按它对上是哪一张；旧载荷没有就用写账任务号。
        # 别的目标（MR.ERP）的装配函数自带草稿形状与「设置」（公司、账套、连接都在载荷里，没有本机账套）
        draft = (getattr(factory, "draft_of", None) or from_payload)(str(info.get("doc") or task_id), payload)
        if settings is None and callable(getattr(factory, "settings_of", None)):
            settings = factory.settings_of(payload)
        stopped = self.settle_book(task_id, payload, settings)   # 这一批以前绑着别的账套：先换过来（D-252）
        if stopped is not None:
            return stopped
        if getattr(getattr(self.runners.get(batch_id), "session", None), "hands_off", False):
            self._finish(batch_id)   # 上一回收尾时才看出那个 Express 归人了：录单台不留用
        if target == K.TARGET_EXPRESS and batch_id not in self.runners and not self._put_away(batch_id):
            self._changing = ("", 0.0)
            if self._stopped_since(batch_id, task_id):   # 收拾要等一会儿，这期间点的停止
                return {"status": "stopped", "reason": "stopped", "meta": {"batch": batch_id, "doc": str(info.get("doc") or task_id),
                                                                           **({K.MAYBE_WRITTEN: True} if self.maybe_written(payload, task_id) else {})}}
            return self._busy(batch_id)
        self._resume_cut(batch_id, str(info.get("doc") or task_id), task_id)
        with self.lock:
            runner = self.runners.get(batch_id) or self._start(batch_id, info, settings, factory, member)
        self._changing = ("", 0.0)
        if not self._bound(runner, target, settings):
            # 最后一道：录单台、开 Express 的会话、读回用的账套，有一样不是载荷指定的这本就一个字都不写
            log.error("operator book mismatch · batch=%s · doc=%s · wanted %s", batch_id, draft.doc_id, settings.account_dir)
            return self._other_book(batch_id, draft.doc_id, f"the batch is bound to another account set | wanted {settings.account_dir}")
        from ..account_write_lock import Busy
        from .batch import Held
        from .engine import NeedHuman

        if self._held_elsewhere(batch_id, str(getattr(settings, "account_dir", "") or "")):
            return self._busy(batch_id)
        try:
            state = runner.add(draft, task_id)
            if self._stopped_since(batch_id, task_id):   # 重新交来会清掉以前的停止；领到以后才点的不许清
                runner.stop()
            swapped = target == K.TARGET_EXPRESS and state.draft == asdict(draft)   # 这次交来的草稿换进了批次（停过的单再交）
            if target == K.TARGET_EXPRESS and not runner.stop_requested() and runner.starts_over(state.doc_id):
                issue = self.precheck(draft, payload, settings.account_dir)
                if issue:
                    log.info("operator precheck stopped · batch=%s · doc=%s · %s", batch_id, draft.doc_id, issue["reason"])
                    runner.refuse(draft.doc_id, issue)
                else:
                    runner.replan(draft)  # 单价与折扣换成账套小数位录得进、正好是行金额的（``draft.fit_lines``）
            elif swapped and state.status == K.ENTERING and self.refit(draft, settings.account_dir):
                # 不从头录（账套里已经有这张的行：保存后出事、只差付款方式）：不再预检，但读回要拿换算过的单价与折扣去比——
                # 上一次就是按换算后的录进去的。以前拿没换算的比，对的单报成「读回不符」（12-27 审查）
                runner.replan(draft)
            doc = runner.run_one(draft.doc_id)
        except Held as held:
            # 这本账套的 Express 正留着等人答框（这一批前面那张保存途中停住）：这张不录、不碰 Express，按「等账套」放回
            self.last_used[batch_id] = self.clock()
            self._holder = str(held)
            return self._busy(batch_id)
        except Busy as error:
            # 开录前数不到账套各表的行数：这张一个字没录，按「等账套」放回。被占着的同「Express 开着这本账套」等，够不到的同「够不到账套」等：
            # 服务端都歇半分钟再派（``ack_rules.REST_CODES``），不会一直拿着写账线反复来
            log.info("operator waits for the account set · batch=%s · doc=%s · %s", batch_id, draft.doc_id, error)
            self.last_used[batch_id] = self.clock()
            opened = bool(getattr(error, "express_open", False))
            return {"status": "waiting", "reason": "account_busy", "express_open": opened, "unreachable": not opened,
                    "detail": str(error)[:K.DETAIL_MAX], "meta": {"batch": batch_id}}
        except NeedHuman as error:
            # 整批停在哪一步、看到了什么（没截图时也查得到）；停在半路的这张记等人（原因同整批），再交来时先读账套判断存没存
            evidence = str(getattr(error, "evidence", "") or "")
            runner.halt(draft.doc_id, error.reason, error.detail, evidence=evidence)
            self._finish(batch_id)
            meta = {"batch": batch_id, **({"evidence": evidence} if evidence else {})}
            return {"status": "waiting" if error.reason in ("network_down",) else "human", "reason": error.reason,
                    "detail": error.detail[:K.DETAIL_MAX], "meta": meta}
        except Exception as error:  # noqa: BLE001 — 最后一道兜底（批次没接住的意外）：同上收尾成「认不出的画面」，不留 running
            detail = f"{type(error).__name__}: {error}"[:K.DETAIL_MAX]
            runner.halt(draft.doc_id, "unknown_screen", detail, hold=True)
            self._finish(batch_id)
            return {"status": "human", "reason": "unknown_screen", "detail": detail, "meta": {"batch": batch_id}}
        self.last_used[batch_id] = self.clock()
        total = int(info.get("total") or 0)
        index = int(info.get("index") or 0)
        if runner.state.status == K.BATCH_STOPPED or (total and index >= total):
            self._finish(batch_id)
        return self._result(batch_id, doc)

    # ── 写哪一本（D-252）──────────────────────────────────────────────────
    # 批次号是站点上的任务号，任务里剩下的单可以改写另一本账套，批次号不变。录单台（会话、读回、开录前行数）建的时候绑死一本，以前
    # 按批次号直接沿用：主档建进新选的那本，单却录进原来那本，核公司、读回也都拿原来那本比，报成功（12-29 真机）。
    @staticmethod
    def _same_book(target: str, state, settings) -> bool:
        """批次记录绑着的，是不是这张单要写的那本。认不准一律当不是。"""
        here, wanted = str(getattr(state, "account_dir", "") or ""), str(getattr(settings, "account_dir", "") or "")
        if target != K.TARGET_EXPRESS:   # 网页账本没有目录：连接、公司、账套名三样都同才算
            return (here, state.company, state.account_set) == (
                wanted, str(getattr(settings, "account_company", "") or ""), str(getattr(settings, "account_set", "") or ""))
        from .session import same_book

        return bool(here and wanted) and same_book(here, wanted)

    def _bound(self, runner, target: str, settings) -> bool:
        if not self._same_book(target, runner.state, settings):
            return False
        if target != K.TARGET_EXPRESS:
            return True
        from .session import same_book

        used = [getattr(getattr(runner, "session", None), "account_dir", None), getattr(getattr(runner, "book", None), "dir", None)]
        return all(same_book(path, settings.account_dir) for path in used if path is not None)

    @staticmethod
    def _other_book(batch_id: str, doc_id: str, detail: str, *, unsure: bool = False, written_in: Optional[Dict] = None) -> Dict:
        """``written_in``：确定已经录进了哪一本、几号。站点据此写明、问人，不再给【继续】（点了也只会原样拦下）。和 ``unsure`` 一起带 =
        另一本里确定有，要写的这本里也留着没录完的或读不准：站点不能写「所选账套中没有此单」。"""
        meta = {"batch": batch_id, "doc": doc_id, "reason": "company_mismatch", **({K.MAYBE_WRITTEN: True} if unsure else {}),
                **({"written_in": written_in} if written_in else {})}
        return {"status": "human", "reason": "company_mismatch", "detail": detail[:K.DETAIL_MAX], "meta": meta}

    def _stopped_since(self, batch_id: str, task_id: str) -> bool:
        """领到这一件以后，人点过停止（以前点的、又让它接着录的不算）。"""
        return self._arrived[0] == task_id and self._stops.get(batch_id, -1.0) >= self._arrived[1]

    def settle_book(self, task_id: str, payload: Dict, settings, since: Optional[float] = None) -> Optional[Dict]:
        """这一批的录单台绑到这张单要写的那本账套（写账线建主档之前先调，``_enter`` 里再过一遍）。已经是这本：什么都不做。不是：正常退出
        原来那本的 Express，记录挪到一边，换成这本的。能接着录回 ``None``；不能录时回结果，一个字都没写：

        - 原来那本的 Express 正留着等人答框：等账套；
        - 这张在原来那本里写过、或写没写成弄不清：交人，不在这本再写一张，也不拿原来的单号报成功；
        - 领到以后人点了停止：不录。

        ``since``：写账线领到这一件的时刻（从那时起的停止都算；换账套要等 Express 退出、建主档，中间没有录单台）。"""
        if self._arrived[0] != task_id or since is not None:
            self._arrived = (task_id, self.clock() if since is None else since)
        stopped = self._settle_book(task_id, payload, settings)
        if stopped is not None:
            self._changing = ("", 0.0)
        return stopped

    def _settle_book(self, task_id: str, payload: Dict, settings) -> Optional[Dict]:
        target, info = K.target_of(payload), (payload.get("operator") or {}).get("batch") or {}
        factory = self.assemblers.get(target)
        if settings is None and callable(getattr(factory, "settings_of", None)):
            settings = factory.settings_of(payload)
        if factory is None or settings is None:
            return None
        batch_id = str(info.get("id") or f"single-{task_id}")
        doc_id = str(info.get("doc") or task_id)
        state, store = self._state_of(batch_id)
        if state is None and store.path(batch_id).exists():   # 记录在、却读不出：不知道哪张写过，不能当没写过
            log.warning("operator batch record unread · batch=%s · doc=%s", batch_id, doc_id)
            return self._other_book(batch_id, doc_id, "the record of this batch cannot be read", unsure=True)
        if state is not None and not self._same_book(target, state, settings):
            stopped = {"status": "stopped", "reason": "stopped", "meta": {"batch": batch_id, "doc": doc_id}}
            if self._stopped_since(batch_id, task_id):
                return stopped
            if not self._leave_book(batch_id, state):
                return self._busy(batch_id)
            if self._stopped_since(batch_id, task_id):   # 退出原来那本要等一会儿，这期间点的
                return stopped
            state, store = self._state_of(batch_id)
            if state is None or state.held:
                return self._busy(batch_id)
            self._changing = (batch_id, self.clock())
            log.info("operator book changed · batch=%s · doc=%s · %s -> %s", batch_id, doc_id, state.account_dir, settings.account_dir)
            self._switch_book(store, state, target, settings, info)
            state, store = self._state_of(batch_id)
        mine, unclear = state.doc(doc_id) if state is not None else None, False   # unclear：要写的这本里也留着没录完的、或读不准
        try:
            others = [(one, one.doc(doc_id)) for one in store.aside(batch_id)]
            if mine is not None and self._touched(mine):
                # 只录过一本的、这本里确定有它的：照原来的规矩接着。换过账套、这本里没有它的（录到一半停了、存过又作废了）往下看：
                # 它可能已经录进另一本，不能在这本再录一张，也不能拿作废了的单号报成功
                if not others:
                    return None
                left, docnum = self._left_in(target, state, mine)
                if docnum or (left and mine.status == K.SAVED):
                    return None
                unclear = bool(left)
                if mine.status == K.SAVED:
                    mine.status, mine.docnum, mine.counts_before = K.SKIPPED, "", {}
                    store.save(state)
        except (OSError, ValueError, KeyError, TypeError) as error:
            log.warning("operator earlier books unread · batch=%s · %s", batch_id, type(error).__name__)
            return self._other_book(batch_id, doc_id, "the records of this batch in another account set cannot be read", unsure=True)
        for other, doc in others:
            left, docnum = self._left_in(target, other, doc) if doc is not None else ("", "")
            if self._same_book(target, other, settings):
                # 就是这本自己挪开的旧份（换回来那一下断了，或断网时把同一本认成了两本）：里头这张存好了、账套里核得到，就照它接着；
                # 留着东西却核不实的不当没录过，按结果不明交人。这一份里也录到一半的，照它自己的规矩读账套
                if left and docnum and doc.status == K.SAVED and state is not None and self._stored_as(other, doc) == docnum:
                    state.docs = [one for one in state.docs if one.doc_id != doc_id] + [doc]
                    store.save(state)
                    return None
                if left and not (mine is not None and self._touched(mine)):
                    return self._other_book(batch_id, doc_id, f"{left} | an earlier record of the same account set", unsure=True)
                unclear = unclear or bool(left)
                continue
            if left:
                log.warning("operator doc kept out · batch=%s · doc=%s · %s in %s", batch_id, doc_id, left, other.account_dir)
                return self._other_book(batch_id, doc_id, f"{left} | {other.account_dir} | wanted {settings.account_dir}", unsure=not docnum or unclear,
                                        written_in={"account_dir": other.account_dir, "docnum": docnum} if docnum else None)
        return None

    @staticmethod
    def _stored_as(state, doc) -> str:
        """按草稿（对方、日期、票号）到账套里认出来的这张，几号；认不出、读不了回空。"""
        from . import book as B
        from .draft import Draft

        try:
            return str(B.state_of(Draft(**doc.draft), B.DbfBook(state.account_dir), doc.counts_before)["docnum"] or "") if doc.counts_before else ""
        except Exception as error:  # noqa: BLE001 — 读不了就是认不出
            log.info("operator stored doc unread · %s", type(error).__name__)
            return ""

    def _leave_book(self, batch_id: str, state) -> bool:
        """原来那本的 Express 正常退出（收尾同批次录完）。留着等人答框、收不干净的不退出，回否。"""
        runner = self.runners.get(batch_id)
        if runner is None:
            if state.held:
                if self._stored_held(state.account_dir):
                    return False
                fresh, store = self._state_of(batch_id)
                if fresh is not None and fresh.held:   # Express 已经不在了、记号也没了：照账套里的样子放手
                    self._settle_stored(store, fresh, alive=False)
            self.recover_orphans(only=batch_id)   # CC 重启过：上次留下的 Express 还开着原来那本，先按老规矩收拾掉
            return True
        if runner.still_held():
            self._holder = str(runner.state.held)
            return False
        self._finish(batch_id)
        if runner.state.held:
            self._holder = str(runner.state.held)
            return False
        with self.lock:
            self.runners.pop(batch_id, None)
            self.parts.pop(batch_id, None)
        return True

    def _left_express(self, batch_id: str) -> bool:
        """上次的 CC 给这一批开的 Express 还开着（本机记着、进程还在）。"""
        return any(str(info.get("batch") or "") == batch_id and self.alive(int(pid)) for pid, info in read_marks(self.root).items())

    def _put_away(self, batch_id: str) -> bool:
        """CC 重启后这一批的单又来了（自动派回、人点作废 / 重试 / 继续都走这里）：上次的 CC 给它开的 Express 还开着的话先收拾掉。留着不收，那张
        半截单一直锁着自己的记录，另开的 Express 等满锁时限报有人占着，再点还是一样（D-282，12-31 真机 RR0000121）。

        回否 = 没收干净，那个 Express 留着等人处理，这张先等。收干净的记下当时在录的是哪张、哪一件写账（:meth:`_resume_cut`）。"""
        if not self._left_express(batch_id):
            return True
        state, _store = self._state_of(batch_id)
        if state is None:
            return True
        self._changing = (batch_id, self.clock() + CHANGING_S)   # 要等锁、要作废：这期间没有录单台，页面来的停止 / 删除 / 收尾按「正在处理」对待，时限放宽一倍
        cut = next((one for one in state.docs if one.status == K.ENTERING), None)
        if cut is None and not state.held:   # 没有录到一半的（停在选公司等）：照旧由开 Express 那一步认出它、接着用
            self._changing = ("", 0.0)
            return True
        if not (state.held and self._stored_held(state.account_dir)):
            self.recover_orphans(only=batch_id)
        state, _store = self._state_of(batch_id)
        if state is not None and state.held and self._stored_held(state.account_dir):
            return False
        if cut is not None:
            self._cut[batch_id] = (cut.doc_id, cut.task)
        return True

    def _handled(self, batch_id: str) -> bool:
        """上次没收干净、留着等人的那个 Express：人处理完了吗（取消了、作废了、答完了框，只是没关 Express）。只读地看一眼：没有挡着的框、也不在
        编辑中就放手，回真；还挡着、读不出来回否，不点、不收，免得和正在处理它的人抢。"""
        state, store = self._state_of(batch_id)
        for key, info in read_marks(self.root).items():
            if str(info.get("batch") or "") != batch_id or not self.alive(int(key)):
                continue
            bound = None
            try:
                runner, _parts = self.factory(state, store, self._left_settings(state, info), self.root, self.notify, member=None)
                runner.session._claim(int(key))
                bound = runner.session
                _know_forms(runner.engine, info)
                if runner.left_blocked():
                    return False
            except Exception as error:  # noqa: BLE001 — 看不了当还挡着
                log.warning("operator held · batch=%s · express %s could not be read: %s: %s", batch_id, key, type(error).__name__, str(error)[:200])
                return False
            finally:
                if bound is not None:
                    bound.release()
        if not self._book_readable(state):   # 看画面的这会儿刚存完、或读不了账套：存完的留着回执号补报，读不了的接着等
            return False
        if self._settle_stored(store, state, alive=True):
            self._let_go(state, store)
        self.recover_orphans(only=batch_id)   # 不用等人了：正常退出，不占着授权名额
        return True

    @staticmethod
    def _book_readable(state) -> bool:
        """留着等人的那张，账套此刻读得了吗（读得了才说得准它存没存完）。"""
        from .book import DbfBook, state_of
        from .draft import Draft

        doc = state.doc(state.held)
        if doc is None or not doc.counts_before:
            return True
        try:
            state_of(Draft(**doc.draft), DbfBook(state.account_dir), doc.counts_before)
            return True
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _hold_left(state, store, doc_id: str) -> None:
        """重启时录到一半的那张没收干净：停下等人（``left_open``）。"""
        from .engine import LEFT_OPEN

        doc = state.doc(doc_id)
        doc.status, doc.reason, doc.held, doc.recheck, state.held, state.current = K.WAITING, LEFT_OPEN, True, True, doc.doc_id, ""
        store.save(state)

    @staticmethod
    def _let_go(state, store) -> None:
        """留着等人的那张不用再等了（人处理完了、那个 Express 没了）：放手。停下等过人的，一律等人点了才再录，不自动接着录：人可能已经在
        Express 里改了对方或票号存好，按原来的草稿认不出它，自动录就成了两张。"""
        from .batch import release

        doc = state.doc(state.held)
        if doc is not None:
            doc.late_ack, doc.late_profile = "", ""   # 没存完就放手的不补报（同 ``still_held``）
        release(state)
        store.save(state)

    def _resume_cut(self, batch_id: str, doc_id: str, task_id: str) -> None:
        """重启时录到一半的那张，留下的 Express 已收干净：同一件写账自动派回来的，接着算「正在录」，按账套里有没有它往下走，不多要人点一次；
        换了写账件号的是人的新指令，不改，由 ``Runner.add`` 换上这次交来的内容。"""
        if self._cut.get(batch_id, ("", ""))[0] != doc_id:
            return
        _doc, task = self._cut.pop(batch_id)
        state, store = self._state_of(batch_id)
        doc = state.doc(doc_id) if state is not None else None
        if doc is not None and task == task_id and (doc.status, doc.reason) == (K.WAITING, "cc_restarted") and not doc.held:
            other = self._finished_by_hand(store, state, doc)
            if other:   # 不自己再录一张：带那张的单号交人核对，人看过再点继续才录
                log.warning("operator resume · batch=%s · doc=%s · %s was saved in Express meanwhile, left for a person", batch_id, doc_id, other)
                doc.reason, doc.docnum, doc.recheck = "readback_mismatch", other, True
                store.save(state)
                return
            doc.status, doc.reason, doc.recheck = K.ENTERING, "", False
            store.save(state)

    @staticmethod
    def _finished_by_hand(store, state, doc) -> str:
        """CC 中断到自动派回之间，人可能在留下的那个 Express 里把这张的票号、对方改了再存好（D-284）：按草稿认不出它，会再录一张。回开录之后
        这本账套里新出现的同种有效单的单号：同一个 Express 账号录的、不是 CC 直写的（录入人记的也是这个账号，
        看凭证头的机器标记）、也不是这一批和别的批次代录的。按草稿认得出的回空（照常认）；读不了也回空，
        录之前那一步会再读。"""
        from . import book as B
        from . import credentials
        from .. import writer_id
        from .draft import Draft

        if not doc.counts_before:
            return ""
        try:
            draft, book = Draft(**doc.draft), B.DbfBook(state.account_dir)
            found = B.state_of(draft, book, doc.counts_before)
            if found["docnum"] or found["placeholders"]:
                return ""
            heads = B.heads_for(draft, book.rows_since(doc.counts_before, [B.DOC_TYPES[draft.doc_type]["head"]]))
        except Exception as error:  # noqa: BLE001
            log.warning("operator resume · the account set was not read: %s: %s", type(error).__name__, str(error)[:200])
            return ""
        user = str(credentials.user_name(credentials.target("default")) or "").strip().upper()
        mine = [number for head in heads for number in [str(head.get("DOCNUM") or "").strip()]
                if str(head.get("DOCSTAT") or "").strip().upper() != "C"
                and (not user or str(head.get("USERID") or "").strip().upper() == user)]
        if not mine:   # 平常到这里就完：下面要翻别的批次、读凭证
            return ""
        known = Host._entered_numbers(store, state) | writer_id.cc_written(state.account_dir, mine)
        return next((number for number in mine if number not in known), "")

    @staticmethod
    def _entered_numbers(store, state) -> set:
        """这本账套里 CC 代录过的单号（这一批的和别的批次的，作废的、留下空单头的也算）。别的批次有一份读不出就跳过它：多问人一次，
        不自己再录一张。"""
        from .session import same_book

        states = [state]
        for batch_id in store.ids():
            if batch_id == state.id:
                continue
            try:
                other = store.load(batch_id)
            except (OSError, ValueError, KeyError, TypeError) as error:
                log.warning("operator resume · batch=%s was not read: %s", batch_id, type(error).__name__)
                continue
            if same_book(other.account_dir, state.account_dir):
                states.append(other)
        return {number for one in states for doc in one.docs for number in (doc.docnum, *doc.voided, *doc.placeholders) if number}

    def _switch_book(self, store, state, target: str, settings, info: Dict) -> None:
        """原来那本的记录挪到一边，正在用的换成这本的：以前录过就换回它的，没录过就先存一份空的。正在用的那份从不空着——空着时再换回
        原来那本，会当成没录过、把存好的重录一遍（12-29 审查）。先存好挪开的那份再动正在用的，中途断了下次照样从头来一遍。"""
        batch_id = state.id
        back = next((one for one in store.aside(batch_id) if self._same_book(target, one, settings)), None)
        state.id = store.aside_id(batch_id, f"{state.account_dir}|{state.company}|{state.account_set}")
        store.save(state)
        if back is None:
            store.save(self._empty_state(batch_id, settings, info, site=state.site))
            return
        gone = store.path(back.id)
        back.id = batch_id
        if back.status in (K.BATCH_STOPPED, K.BATCH_FINISHED):   # 人让它接着录这本了：以前停下、录完的都不算
            back.status, back.reason, back.detail, back.current, back.finished = K.BATCH_READY, "", "", "", 0.0
        store.save(back)
        gone.unlink(missing_ok=True)

    @staticmethod
    def _empty_state(batch_id: str, settings, info: Dict, *, site: str = ""):
        from .batch import BatchState

        return BatchState(batch_id, str(getattr(settings, "account_company", "") or ""), str(getattr(settings, "account_set", "") or ""),
                          str(settings.account_dir), [], start_at=float(info.get("start_at") or 0), site=str(info.get("company") or "") or site)

    @staticmethod
    def _touched(doc) -> bool:
        """这张在它那本账套里存过、或可能存过。没轮到的、等人的、跳过的，都是一格没存就停下的，不算。"""
        return bool(doc.status in (K.SAVED, K.ENTERING) or doc.recheck or doc.placeholders or doc.partial or doc.docnum or doc.held)

    def _left_in(self, target: str, state, doc) -> Tuple[str, str]:
        """这张在原来那本账套（``state``）里留下了什么：``(说明, 单号)``。说明空 = 没写过，可以在新的这本从头录；有单号 = 确定在那本里；
        有说明没单号 = 读不了、认不清，不当没写过。"""
        if not self._touched(doc):
            return "", ""
        if target != K.TARGET_EXPRESS:
            return (f"already entered as {doc.docnum}", doc.docnum) if doc.docnum else ("unsure whether it was entered", "")
        from . import book as B
        from .draft import Draft

        book, head = B.DbfBook(state.account_dir), (B.DOC_TYPES.get(doc.doc_type) or {}).get("head", "")
        try:
            if doc.docnum:   # 人在 Express 里作废、删掉了的不算还在
                alive = [r for r in book.rows_with(head, "DOCNUM", [doc.docnum]) if str(r.get("DOCSTAT") or "").strip().upper() != "C"]
                return (f"already entered as {doc.docnum}", doc.docnum) if alive else ("", "")
            if not doc.counts_before:
                return "unsure whether it was entered", ""
            found = B.state_of(Draft(**doc.draft), book, doc.counts_before)
        except Exception as error:  # noqa: BLE001 — 读不了就是不知道
            return f"unsure whether it was entered ({type(error).__name__})", ""
        if found["docnum"]:
            return f"already entered as {found['docnum']}", found["docnum"]
        return ("unsure: an unfinished document is left", "") if found["placeholders"] else ("", "")

    def close_express(self, payload: Dict) -> None:
        """这张单要先建主档（``masters``）：这一批开着 Express 就先正常退出，下一张再开、重新核公司（主档索引要独占重建）。
        Express 正留着等人答框（``held``）时不退出、也不建主档：抛 ``Busy``，写账线按「等账套」放回。"""
        info = (payload.get("operator") or {}).get("batch") or {}
        runner = self.runners.get(str(info.get("id") or ""))
        account_dir = str(getattr(runner, "state", None) and runner.state.account_dir or "")
        if (runner is not None and runner.still_held()) or self._stored_held(account_dir):
            from ..account_write_lock import Busy

            held = Busy("express held for a person")
            held.express_open = True  # 写账线按「Express 开着这本账套」等（ACCOUNT_BUSY_LOCKED）
            raise held
        if runner is not None:
            runner.close_express()
            if runner.state.held:   # 自己那张没收干净：不建主档，等人处理
                from ..account_write_lock import Busy

                held = Busy("express held for a person")
                held.express_open = True
                raise held

    def _busy(self, batch_id: str) -> Dict:
        """这本账套的 Express 留着等人答框：这张不录、不碰 Express，按「Express 开着这本账套」放回（``express_open``）。带上是哪张单
        占着（``held.doc``），站点在排着的单上写明在等谁（D-16，12-22 真机：后面的单一直排队、没有说明）。"""
        held = {**self._held_info(), **({"doc": self._holder[:140]} if self._holder else {})}
        return {"status": "waiting", "reason": "account_busy", "express_open": True, "meta": {"batch": batch_id, "held": held}}

    @staticmethod
    def _held_info(account_set: str = "") -> Dict:
        """留着等人的 Express 在哪台电脑、哪本账套（CC 与任务说明照此写明）。"""
        import platform

        return {"computer": platform.node()[:60], **({"account_set": account_set[:60]} if account_set else {})}

    def _held_elsewhere(self, batch_id: str, account_dir: str) -> bool:
        """同一本账套别的批次的 Express 正留着等人答框：这一批先不开、不接管、不关（等人处理完）。同一本按 `session.same_book` 认
        （映射盘、两个共享名指着同一个目录也算，11-16）。"""
        from .session import same_book

        for other, runner in list(self.runners.items()):
            mine = str(getattr(runner.state, "account_dir", "") or "")
            if other == batch_id or not account_dir or not mine or not same_book(mine, account_dir):
                continue
            if getattr(runner.state, "held", "") and runner.still_held():
                log.info("operator held elsewhere · batch=%s waits for batch %s (in memory)", batch_id, other)
                self._holder = str(runner.state.held)
                return True
        return self._stored_held(account_dir, skip=batch_id)

    def _stored_held(self, account_dir: str, skip: str = "") -> bool:
        """CC 重启后（内存里没有那一批）：本机记着、进程还在的 Express 属于一个「留着等人答框」的批次、同一本账套 → 还占着。
        那一张在账套里已经存完了（人答完存好）就放手、记下（批次文件 held 清掉）；Express 进程没了也放手（记录照旧删）。"""
        from .batch import BatchStore
        from .session import same_book

        if not account_dir:
            return False
        store = BatchStore(self.root / "batches")
        for pid, info in read_marks(self.root).items():
            batch_id = str(info.get("batch") or "")
            marked = str(info.get("account_dir") or "")
            if batch_id == skip or batch_id in self.runners or not marked or not same_book(marked, account_dir):
                continue
            try:
                state = store.load(batch_id)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if not state.held:
                continue
            alive = self.alive(int(pid))
            if self._settle_stored(store, state, alive=alive) and not self._handled(batch_id):
                log.info("operator held elsewhere · batch=%s still held after restart (express pid %s alive=%s)", batch_id,
                         pid, alive)
                self._holder = str(state.held)
                return True
        return False

    def _settle_stored(self, store, state, *, alive: bool) -> bool:
        """内存里没有的那一批（CC 重启过）还占着吗：那张在账套里存完了 → 记已写入（等补报）、放手；Express 进程没了 → 放手，
        没存完的不补报；进程还在、没存完 → 还占着（看不到框，只能以账套为准）。"""
        from .batch import release
        from .book import DbfBook, state_of
        from .draft import Draft

        doc = state.doc(state.held)
        try:
            found = state_of(Draft(**doc.draft), DbfBook(state.account_dir), doc.counts_before) \
                if doc is not None and doc.counts_before else {}
        except Exception:  # noqa: BLE001 — 读不了：Express 还在就当还占着
            found = {}
        if found.get("docnum"):
            doc.status, doc.docnum, doc.reason, doc.partial = K.SAVED, found["docnum"], "", {}
        elif alive:
            return True
        elif doc is not None:
            doc.late_ack, doc.late_profile = "", ""
        release(state)
        store.save(state)
        return False

    # ── 留着等人的单：人答完框后补报（代录 held，11-14）─────────────────────────────
    def note_late(self, batch_id: str, doc_id: str, ack_id: str, profile: str) -> None:
        """这张按「未完成」回过回执、Express 留着等人答框：记下回执号与成员档案，人答完存好后用它补报。"""
        state, store = self._state_of(batch_id)
        doc = state.doc(doc_id) if state is not None else None
        if doc is None or not doc.held:
            return
        doc.late_ack, doc.late_profile = str(ack_id or ""), str(profile or "")
        store.save(state)

    def answer_dialog(self, batch_id: str, doc_id: str, digest: str, button: str) -> Dict:
        """领单回复 ``operator_controls`` 里的 answer（1.12.23 ④）：在取任务线程里跑，与录单不并发。点上了就让下一次空闲马上看一眼
        留着的单（存完就用原回执号补报）。这一批不在本机内存里（CC 重启过）回 not_held：看不到框，不点。"""
        runner = self.runners.get(batch_id)
        if runner is None or not hasattr(runner, "answer"):
            return {"state": "not_held"}
        result = runner.answer(doc_id, digest, button)
        if result.get("state") == "pressed":
            self._held_checked = 0.0
        return result

    def late_results(self, profile: str) -> list:
        """（写账线空闲时，隔 ``HELD_CHECK_S`` 一次）留着等人的单现在怎样：框答完、单存完的回 ``[{batch, doc, ack, docnum}]``，
        由写账线用原回执号补报「已写入」；只读、不碰 Express。"""
        now = self.clock()
        if now - getattr(self, "_held_checked", 0.0) < HELD_CHECK_S:
            return []
        self._held_checked = now
        from .batch import BatchStore

        for runner in list(self.runners.values()):
            if getattr(runner.state, "held", ""):
                try:
                    runner.still_held()
                except Exception:  # noqa: BLE001 — 看不了下次再看
                    pass
        store = BatchStore(self.root / "batches")
        marks = {str(info.get("batch") or ""): int(pid) for pid, info in read_marks(self.root).items()}
        out = []
        for batch_id in store.recent(RECENT_SHOWN, aside=True):   # 换了账套挪到一边的也看：存完了还没补报的在里面（D-252）
            live = self.runners.get(batch_id)
            try:
                state = live.state if live is not None else store.load(batch_id)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if live is None and state.held:
                pid = marks.get(batch_id)
                if not self._settle_stored(store, state, alive=bool(pid) and self.alive(pid)) and pid and self.alive(pid):
                    self.recover_orphans()  # 放手了、Express 还开着：按「上次留下的 Express」收拾流程正常退出
            for doc in state.docs:
                if doc.late_ack and doc.status == K.SAVED and doc.late_profile == profile and doc.docnum:
                    out.append({"batch": batch_id, "doc": doc.doc_id, "ack": doc.late_ack, "docnum": doc.docnum, "account_dir": state.account_dir})
        return out

    def late_done(self, batch_id: str, doc_id: str) -> None:
        state, store = self._state_of(batch_id)
        doc = state.doc(doc_id) if state is not None else None
        if doc is not None:
            doc.late_ack, doc.late_profile = "", ""
            store.save(state)

    def _state_of(self, batch_id: str):
        from .batch import BatchStore

        store = BatchStore(self.root / "batches")
        runner = self.runners.get(batch_id)
        if runner is not None:
            return runner.state, runner.store
        try:
            return store.load(batch_id), store
        except (OSError, ValueError, KeyError, TypeError):
            return None, store

    def idle(self) -> None:
        """写账线队列空时调：剩下的单迟迟不来，就先退出 Express 释放授权名额；CC 启动满 ``ORPHAN_GRACE_S``、这会儿没有批次
        开着 Express，收拾上次 CC 留下的（一次）。看的是现在有没有在用，不是启动后录没录过：录过的批次一直留在 ``runners`` 里。"""
        now = self.clock()
        for batch_id in [b for b, used in self.last_used.items() if now - used >= IDLE_CLOSE_S]:
            self._finish(batch_id)
        if not self._orphans_done and not self.last_used and now - self.started_at >= ORPHAN_GRACE_S:
            self._orphans_done = True
            self.recover_orphans()

    @staticmethod
    def _left_settings(state, info: Dict):
        from types import SimpleNamespace

        return SimpleNamespace(account_dir=state.account_dir or str(info.get("account_dir") or ""), account_company=state.company,
                               account_set=state.account_set, express_root="", express_exe=str(info.get("exe") or ""))

    def recover_orphans(self, only: str = "") -> list:
        """上次 CC 开 / 接管、没正常退出的 Express（本机记下的进程号，主会话 10-27）：原批次没在跑、进程还是 ExpressI 的，绑定它
        按 Express 原生方式收拾（``Runner.recover_orphan``：没进公司按取消；正在录的按放弃走作废两道保护，再正常退出）。
        不是本机记下的 Express 一律不碰；进程已经没了的只删记录。回收拾过的进程号。

        CC 自己那张没收干净、留着等人的，记录留着：删了就谁也找不到它，这一批再来会另开一个、一直等锁。"""
        from .batch import BatchState, BatchStore
        from .session import claimed, same_book

        done = []
        for key, info in read_marks(self.root).items():
            pid, batch_id = int(key), str(info.get("batch") or "")
            if only and batch_id != only:
                continue
            if batch_id in self.runners or pid in claimed():
                continue  # 这一批正在跑：它自己接管
            if not self.alive(pid):
                unmark(self.root, pid)
                continue
            store = BatchStore(self.root / "batches")
            try:
                state = store.load(batch_id)
            except (OSError, ValueError, KeyError, TypeError):
                state = BatchState(batch_id or f"express-{pid}", "", "", str(info.get("account_dir") or ""), [])
            marked = str(info.get("account_dir") or "")
            if marked and state.account_dir and not same_book(marked, state.account_dir):   # 这一批后来换了账套：它开着的是原来那本
                try:
                    old = [one for one in store.aside(batch_id) if same_book(marked, one.account_dir)]
                except (OSError, ValueError, KeyError, TypeError):
                    old = []
                state = old[0] if old else BatchState(f"express-{pid}", "", "", marked, [])
            if state.held:
                continue  # 留着等人答框的 Express：不收拾、不关（记录留着，人处理完、退出 Express 后再删）
            settings = self._left_settings(state, info)
            cut = next((one.doc_id for one in state.docs if one.status == K.ENTERING), "")
            runner, clean = None, False
            try:
                runner, _parts = self.factory(state, store, settings, self.root, self.notify, member=None)  # 只收拾，不接 AI
                _know_forms(runner.engine, info)   # 压着用户没存的半张单：收掉 CC 自己的那张，不退出 Express
                runner.session._claim(pid)
                runner.recover_orphan()
                clean = not state.held
                done.append(pid)
            except Exception as error:  # noqa: BLE001 — 收拾不了的留给人
                log.warning("operator recover · batch=%s · express %s not put away: %s: %s", batch_id, pid, type(error).__name__, str(error)[:200])
            finally:
                # 录到一半的那张：Express 还在（正常退出的，``Session.close`` 已删了记录）、又没有确凿认出它归人了，一律算没收干净（出错、读不出、
                # 退不掉都是），留着记录等人
                left = self.alive(pid) and key in read_marks(self.root)
                away = runner is not None and runner.given_away(clean)
                if cut and left and not away:
                    self._hold_left(state, store, cut)
                elif state.held and not left:
                    self._let_go(state, store)
                if not left or away:   # 还开着、又没归人的一律记着：忘了它，下次就会另开一个去等它的锁
                    unmark(self.root, pid)
                if runner is not None:
                    runner.session.release()
                    self.notify(runner.snapshot())
        return done

    def _start(self, batch_id: str, info: Dict, settings, factory: Optional[Callable] = None, member=None):
        from .batch import BatchStore

        state = self._empty_state(batch_id, settings, info)
        store = BatchStore(self.root / "batches")
        try:
            state = store.load(batch_id)  # CC 重启后同一批接着来：续用批次文件（断点续录不重录）
            state.site = state.site or str(info.get("company") or "")
        except (OSError, ValueError, KeyError):
            store.save(state)
        runner, parts = (factory or self.factory)(state, store, settings, self.root, self.notify, member=member)
        self.runners[batch_id], self.parts[batch_id] = runner, parts
        return runner

    def _finish(self, batch_id: str) -> None:
        runner = self.runners.get(batch_id)
        self.last_used.pop(batch_id, None)
        if runner is not None:
            try:
                runner.finish()
            finally:
                presence = self.parts.get(batch_id, {}).get("presence")
                if presence is not None:
                    presence.close()  # 录完摘键鼠钩子
                echo = getattr(self.parts.get(batch_id, {}).get("desk"), "echo", None)
                if echo is not None and echo.eaten:
                    log.info("operator echo keys · batch=%s · %d kept from other windows", batch_id, echo.eaten)
                self.notify(runner.snapshot())
                if getattr(getattr(runner, "session", None), "hands_off", False):   # 那个 Express 归人了：录单台不留，再录时另起一个
                    with self.lock:
                        self.runners.pop(batch_id, None)
                        self.parts.pop(batch_id, None)

    def _result(self, batch_id: str, doc) -> Dict:
        meta = {"batch": batch_id, "doc": getattr(doc, "doc_id", ""), "docnum": doc.docnum, "voided": doc.voided, "placeholders": doc.placeholders,
                "reports": doc.reports, "seconds": doc.seconds, "reason": doc.reason}
        if doc.reason == "menu_choice":  # 站点据此问一次走哪个菜单、记住后按 operator.form_choice 再交
            meta.update(doc_type=doc.doc_type, menu_options=list(doc.menu_options))
        missing = next((i.get("missing") for i in reversed(getattr(doc, "issues", None) or [])
                        if i.get("kind") == "precheck" and i.get("reason") == doc.reason), None)
        if missing:  # 开工前查出账套里没有的码（一张也没开、没占号）
            meta["missing"] = [dict(row) for row in missing]
        dialog = getattr(doc, "dialog", None)  # 别的目标（MR.ERP）的单据状态没有这一项
        if dialog:  # 配方外业务选择框（dialog_choice，或保存途中留了半截单的 partial_saved）：原文与按钮带回对话出卡（1.12.23 ③）
            meta["dialog"] = dict(dialog)
        interrupt = getattr(doc, "interrupt", None)
        if interrupt:  # 有人在本批的 Express 里动过：停在哪一步、哪一格（1.12.23 ⑥），对话里给「继续 / 停止」
            meta["interrupt"] = dict(interrupt)
        if doc.evidence:  # 转人工那一刻的截图（本机路径）：站点单独处理，不在说明里
            meta["evidence"] = doc.evidence
        partial = getattr(doc, "partial", None)  # 别的目标（MR.ERP）的单据状态没有这两项
        if partial:  # 账套里留下的半截单：单号与缺什么（人一眼知道账套里留了哪张）
            meta["partial"] = dict(partial)
            meta["docnum"] = meta["docnum"] or str(partial.get("docnum") or "")
        if getattr(doc, "held", False):  # Express 原样留着等人答框：哪台电脑、哪本账套
            runner = self.runners.get(batch_id)
            meta["held"] = self._held_info(getattr(getattr(runner, "state", None), "account_set", "") or "")
        if doc.status == K.SAVED:
            read = getattr(getattr(self.runners.get(batch_id), "book", None), "dir", None)
            if read is not None:
                meta["account_dir"] = str(read)   # 单号是在哪本账套里读回来的：站点收下，认出不是要写的那本就记结果不明（D-252）
            return {"status": "saved", "docnum": doc.docnum, "meta": meta}
        if doc.status == K.SKIPPED:
            return {"status": "stopped" if doc.reason == "stopped" else "skipped", "reason": doc.reason or "skipped",
                    "meta": meta}
        if doc.status == K.ENTERING:
            return {"status": "waiting", "reason": doc.reason or "network_wait", "meta": meta}
        detail = doc.detail
        if doc.reason == "partial_saved" and (getattr(doc, "draft", None) or {}).get("pay_bank"):
            detail = f"{BANK_LEDGER} · {detail}"   # 付款方式挂银行户头：银行流水可能已写进去，作废那张时 Express 不一定带走（12-26 真机 HP0000106）
        return {"status": "human", "reason": doc.reason or "unknown_screen", "detail": detail[:K.DETAIL_MAX],
                "meta": meta}

    # ── CC 窗口（桥）──────────────────────────────────────────────────────
    def snapshots(self) -> list:
        """录单中的批次 + 本机批次文件里最近的批次（CC 重启后任务列表照样在，已完成的可回看，10-27 实机：原来重启后清空）。"""
        from .batch import BatchStore, snapshot_of
        from .evidence import Evidence

        live = [{**runner.snapshot(), "live": True} for runner in self.runners.values()]
        seen = {item["id"] for item in live}
        store, stored = BatchStore(self.root / "batches"), []
        for batch_id in store.recent(RECENT_SHOWN):
            if batch_id in seen:
                continue
            try:
                state = store.load(batch_id)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            # 本机没在跑（CC 重启前那一批、或剩下的单还没来）：照实标出来，进度以站点为准（页面问站点后经 settle 收尾）
            stored.append({**snapshot_of(state, now=self.clock(), evidence_state=Evidence(self.root / "evidence", batch_id).state),
                           "live": False})
        return live + stored

    def control(self, batch_id: str, action: str, doc_id: str = "", results: Optional[Dict] = None) -> bool:
        if action == "stop":
            now = self.clock()
            self._stops = {**{one: at for one, at in self._stops.items() if now - at < STOPS_KEPT_S}, batch_id: now}
        runner = self.runners.get(batch_id)
        if action == "delete":
            return self.delete(batch_id)
        if action == "settle":
            return self.settle(batch_id, results or {})
        if runner is None:
            return action == "stop" and self._is_changing(batch_id)   # 正在换账套：停止已记下，录第一格之前会看
        if action == "pause":
            runner.pause()
        elif action == "resume":
            runner.resume()
            presence = (self.parts.get(batch_id) or {}).get("presence")
            if presence is not None:
                presence.resume_now()
        elif action == "stop":
            if runner.stop_now():  # 这时没有单在录：当场停、正常退出 Express（不等下一张领到）
                self._finish(batch_id)
        elif action == "skip" and doc_id:
            runner.skip(doc_id)
        else:
            return False
        return True

    def settle(self, batch_id: str, results: Dict) -> bool:
        """本机没在跑的任务按站点的结论收尾（主会话 10-27：不留僵尸「进行中」）。``results``：``{单据号: {"state": saved /
        queued / not_done / cancelled / unknown, "docnum", "reason"}}``（页面经共用层 ``status`` 问来）。已入账的记上 Express
        单号；未完成的转「等人处理」带原因；站点已撤回的记跳过（原因 stopped）；仍在队列、认不出的不动（单子来了接着录）。
        没有单再等时整批收尾：有撤回的记「已停止」，否则「已完成」。录单中的任务不碰。"""
        from .batch import BatchStore

        if not batch_id or batch_id in self.runners or self._is_changing(batch_id):
            return False
        store = BatchStore(self.root / "batches")
        try:
            state = store.load(batch_id)
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if any(d.status == K.ENTERING for d in state.docs) and self._left_express(batch_id):
            return False   # 上次的 Express 还开着那张：先收拾、再收尾。先收了尾，它不再是「正在录」，收拾时会当成人的单放手（D-282）
        cancelled = False
        for d in state.docs:
            found = results.get(d.doc_id) if isinstance(results, dict) else None
            if not isinstance(found, dict) or d.status in K.DONE_STATES:
                continue
            kind = found.get("state")
            elsewhere = kind == "saved" and not self._saved_here(store, state, d, str(found.get("docnum") or ""))
            if (kind in ("not_done", "cancelled") or elsewhere) and d.status == K.ENTERING:
                d.recheck = True  # 录到一半 CC 没了：账套里可能已有这张，再交来先读账套，不从头录（12-22）
            if elsewhere:
                d.status, d.reason = K.SKIPPED, ""   # 站点说存了，存的是换过去的那本：这本里没有它，不能记成这本的（D-252）
            elif kind == "saved":
                d.status, d.reason = K.SAVED, ""
                d.docnum = str(found.get("docnum") or d.docnum or "")
            elif kind == "not_done":
                d.status, d.reason = K.WAITING, str(found.get("reason") or d.reason or "unknown_screen")[:300]
            elif kind == "cancelled":
                d.status, d.reason, cancelled = K.SKIPPED, "stopped", True
        if not any(d.status in (K.PENDING, K.ENTERING) for d in state.docs) \
                and state.status not in (K.BATCH_FINISHED, K.BATCH_STOPPED):
            state.status = K.BATCH_STOPPED if cancelled or any(d.reason == "stopped" for d in state.docs) \
                else K.BATCH_FINISHED
            state.current, state.finished = "", state.finished or self.clock()
        store.save(state)
        return True

    def _is_changing(self, batch_id: str) -> bool:
        return self._changing[0] == batch_id and self.clock() - self._changing[1] < CHANGING_S

    @staticmethod
    def _saved_here(store, state, d, docnum: str) -> bool:
        """站点说这张存好了：是不是存在 ``state`` 这本里。一直只录一本的不用问；换过账套的，到这本里找这个单号，找不到、读不了都不算。"""
        try:
            if not store.aside(state.id):
                return True
            from . import book as B

            head = (B.DOC_TYPES.get(d.doc_type) or {}).get("head", "")
            if any(one.doc(d.doc_id) is not None and one.doc(d.doc_id).docnum == docnum for one in store.aside(state.id)):
                return False   # 两本恰好同号时，记着它的是那一本
            rows = B.DbfBook(state.account_dir).rows_with(head, "DOCNUM", [docnum]) if docnum else []
            return any(str(r.get("DOCSTAT") or "").strip().upper() != "C" for r in rows)   # 作废了的不算还在
        except Exception as error:  # noqa: BLE001
            log.info("operator settle · book unread · %s", type(error).__name__)
            return False

    def delete(self, batch_id: str) -> bool:
        """删掉一个已结束的任务：只删本机的批次记录与存档截图，不动账套里任何东西；录单中的不能删。"""
        import shutil

        from .batch import BatchStore
        from .evidence import _safe

        if not batch_id or batch_id in self.runners or self._is_changing(batch_id):
            return False
        BatchStore(self.root / "batches").delete(batch_id)
        shutil.rmtree(self.root / "evidence" / _safe(batch_id), ignore_errors=True)
        return True

    def show(self, batch_id: str = "") -> bool:
        """「显示 Express 窗口」：把这个任务在用的 Express（没有就这台电脑上开着的那一个）切到前面给人看。是人点的，可以抢前台。"""
        desk = (self.parts.get(batch_id) or {}).get("desk")
        if desk is None:
            from .win32_desk import IS_WIN, WindowsDesk

            desk = WindowsDesk("") if IS_WIN else None
        try:
            return bool(desk and desk.show_main())
        except Exception:  # noqa: BLE001
            return False

    def frame(self, batch_id: str) -> str:
        """实时画面（只给桌面窗口）：只画 Express 主窗口，不截别的窗口；Express 没开时回空。"""
        desk = (self.parts.get(batch_id) or {}).get("desk")
        if desk is None:
            return ""
        try:
            return desk.screenshot([960, 540])["png"]
        except Exception:  # noqa: BLE001
            return ""


def express_program(settings, member=None, *, find: Optional[Callable] = None,
                    save: Optional[Callable[[str, str], None]] = None) -> str:
    """开哪个 Express 程序（本地、云端同一套，``program.find_program``）：这张单所在数据根（年度文件夹）里的 ExpressI.exe 优先
    （10-27 实机：69EXP 的单用了成员默认的 68EXP 程序），其次成员配置里还在的那个，再按本会话在跑的 Express、系统登记找。
    都没有回 ``""``（代录按 program_missing 停）。

    成员配置里的程序文件不在了而这次找到了：写回这个成员的配置（``member`` 是成员配置，带 ``profile_id``），下次直接用；
    成员配置的程序还在时不改（本地按年度取的程序不写回，与原来一样）。"""
    from .program import find_program

    root = str(getattr(settings, "express_root", "") or "").strip()
    saved = str(getattr(settings, "express_exe", "") or "").strip()
    found = (find or find_program)(roots=[root] if root else [], saved=saved)
    profile = str(getattr(member, "profile_id", "") or "") if member is not None else ""
    if found and profile and found != saved and not (saved and os.path.isfile(saved)):
        try:
            (save or _save_program)(profile, found)
            if hasattr(member, "update"):
                member.update(express_exe=found)
            log.info("Express 程序已找到并写回成员配置 · 成员=%s · 程序=%s", profile, found)
        except Exception as exc:  # noqa: BLE001 — 写不回只影响下次还要再找
            log.warning("Express 程序写回成员配置失败：%s", type(exc).__name__)
    return found


def _save_program(profile_id: str, exe: str) -> None:
    from ..profile_store import ProfileStore

    ProfileStore.load().set_express_exe(profile_id, exe)


def front_of(desk) -> Dict:
    """整台电脑的前台窗口，标上是不是这一批绑定的那个 Express（``mine``；还没绑定时任何 Express 都算）。"""
    from .win32_desk import WindowsDesk

    fg = WindowsDesk.foreground(desk)
    fg["mine"] = desk.pid is None or int(fg.get("pid") or 0) == int(desk.pid)
    return fg


def cloud_login():
    """云端模式下代录要 Express 登录时先调的函数（本机凭据管理器没有就经隧道向桥要）；本地模式回 None（行为不变）。"""
    from .. import runtime_mode

    if not runtime_mode.cloud():
        return None
    from ..cloud_link import cloud_side

    return cloud_side.ensure_express_login


def express_factory(state, store, settings, root: Path, notify, member=None):
    """Express 的装配（Windows 上的真实组装）：后台做法（不碰真键盘鼠标）+ 真账套 + 本机截图。``settings`` 是 Express 设置，
    ``member`` 是成员配置（AI 通道用它的站点与令牌；没有就不接 AI，认不出的画面交人）。"""
    from . import credentials
    from . import recipe as R
    from .batch import Runner, no_lock
    from .bg_desk import BackgroundDesk
    from .book import DbfBook
    from .engine import Engine
    from .evidence import Evidence, prune
    from .presence import Presence, WindowsSignals
    from .probe import MenuMemory, ProbeStore, probe_form
    from .session import Session

    recipe = R.load()
    exe = express_program(settings, member)
    desk = BackgroundDesk(exe)
    evidence_root = root / "evidence"
    evidence = Evidence(evidence_root, state.id)
    trail = None
    if (root / "trail.on").is_file():  # 同 ``trail.enabled``，没开就连模块都不导入；逐步留证（实测用，``trail``）：本机放了开关文件才导入、才套这一层
        from .trail import Trail, TrailDesk

        trail = Trail(evidence)
        desk = TrailDesk(desk, trail)
    book = DbfBook(settings.account_dir)
    if recipe.find_document:   # 会按单号找单才认空单头（``book.is_empty`` 要代录登录 Express 用的账号）
        book.user = lambda: credentials.user_name(credentials.target("default"))
    session = Session(desk, recipe, express_exe=exe, account_dir=str(settings.account_dir),
                      company_name=str(getattr(settings, "account_company", "") or ""),
                      credential_target=credentials.target("default"),  # 这个 Windows 用户的 Express 登录，一份
                      on_claim=lambda pid: mark_opened(root, pid, state.id, session.express_exe, str(settings.account_dir)),
                      on_gone=lambda pid: unmark(root, pid),
                      own_pids=lambda: [int(pid) for pid in read_marks(root)],
                      ensure_login=cloud_login(),
                      relocate=lambda: express_program(settings, member),
                      express_root=str(getattr(settings, "express_root", "") or ""))
    holder: Dict = {}
    presence = Presence(WindowsSignals(target=lambda: desk.pid, echo=getattr(desk, "echo", None),
                                        is_express=lambda hwnd: desk.is_express(hwnd, True)), lambda: desk.last_input_tick,
                        stop_requested=lambda: holder["runner"].stop_requested(),
                        on_pause=lambda r: holder["runner"].presence_paused(r),
                        on_resume=lambda: holder["runner"].presence_resumed(),
                        background=True, foreground=lambda: front_of(desk))
    # AI 接手（规则表认不出的画面）：模型调用经产品站点（`companion.operator_ai`，密钥只在服务端）；连不上站点的成员照旧判断不了就交人
    from .helper import ComputerUseHelper
    from ..operator_ai import transport_for

    transport = transport_for(member, state.id)  # 成员配置（站点、令牌）；不是 settings（ExpressSettings 没有令牌）
    probes = ProbeStore(root / "probe.json")
    account_key = str(settings.account_dir).lower()
    engine = Engine(desk, recipe, book, presence=presence, evidence=evidence.save,
                    helper=ComputerUseHelper(transport, batch=state.id) if transport else None,
                    menus=MenuMemory(probes, account_key, recipe.version), confirm_book=lambda: session.confirm_company())
    engine.taken_over = lambda: session.taken_over()
    engine.on_user_form = lambda: mark_user_form(root, session.pid, engine)
    if trail is not None:
        trail.engine = engine
        engine.trail = trail

    def probe(doc_type):
        cached = probes.get(account_key, recipe.version, doc_type)
        if cached is not None:
            return cached
        result = probe_form(engine, doc_type)
        probes.put(account_key, recipe.version, doc_type, result)
        return result

    runner = Runner(state, store, engine, session, book, probe=probe, lock=no_lock, on_change=notify,
                    housekeeping=lambda: prune(evidence_root), evidence_state=evidence.state,
                    pauses=lambda: presence.evidence)
    holder["runner"] = runner
    return runner, {"desk": desk, "presence": presence, "evidence": evidence}


default_factory = express_factory  # 旧名：收拾上次留下的 Express（``recover_orphans``）与测试仍按它取


def mrerp_factory(state, store, settings, root: Path, notify, member=None):
    """MR.ERP 网页的装配（``mrerp_operator.host.assemble``）：领到 MR.ERP 代录单才导入那个包。``member`` 与 Express 同一个调用
    形状（宿主 ``_start`` / ``recover_orphans`` 都带它），原样交给装配。"""
    from ..mrerp_operator.host import assemble

    return assemble(state, store, settings, root, notify, member=member)


def _mrerp_settings(payload: Dict):
    from ..mrerp_operator.host import settings_of

    return settings_of(payload)


def _mrerp_draft(doc_id: str, payload: Dict):
    from ..mrerp_operator.host import draft_of

    return draft_of(doc_id, payload)


mrerp_factory.settings_of = _mrerp_settings
mrerp_factory.draft_of = _mrerp_draft

# 执行目标 → 装配函数（ADR-026）。默认与 ``payload_contract.OPERATOR_TARGETS``（心跳报的能力）一致：只有 Express；
# MR.ERP 只在开发开关打开时才装、才报（``enabled_assemblers`` 与 ``payload_contract.operator_targets`` 同一个开关）。
ASSEMBLERS: Dict[str, Callable] = {K.TARGET_EXPRESS: express_factory}
OPTIONAL_ASSEMBLERS: Dict[str, Callable] = {K.TARGET_MRERP: mrerp_factory}


def enabled_assemblers() -> Dict[str, Callable]:
    """这台 CC 现在装哪些目标：与心跳报的 ``payload_contract.operator_targets()`` 一致。"""
    from ..payload_contract import operator_targets

    return {target: ASSEMBLERS.get(target) or OPTIONAL_ASSEMBLERS[target] for target in operator_targets()}


_HOST: Optional[Host] = None


def host(notify: Optional[Callable[[Dict], None]] = None) -> Host:
    """托盘进程里只有一个宿主（写账线与桥共用）。"""
    global _HOST
    if _HOST is None:
        _HOST = Host(notify=notify or (lambda _s: None))
    elif notify is not None:
        _HOST.notify = notify
    return _HOST


def startup_tidy(root: Optional[Path] = None) -> None:
    """CC 启动时扫一次过期截图（不开线程、不轮询）；本机记着上次留下的 Express 时先建好宿主，写账线空闲满
    ``ORPHAN_GRACE_S`` 后由它收拾（``Host.idle``）。"""
    from .evidence import prune

    base = Path(root or operator_root())
    try:
        prune(base / "evidence")
    except Exception:  # noqa: BLE001
        log.exception("operator startup tidy failed")
    if root is None and read_marks(base):
        host()
