# -*- coding: utf-8 -*-
"""一批单：进度落盘、暂停 / 停止 / 跳过、断点续录不重录、录完正常退出 Express。

- 一批只录一家公司的一本账套；整批持有这本账套的写者锁（``PEARNLY.LCK``，与直写同一把），期间直写单按「等账套」排队；
- 每张单开录前记下各表行数并落盘（状态「正在录」）；崩了 / 断电 / CC 重启后续录：先读这之后新增的行，找到同对方同日同金额
  的单就当已存（不重录），只找到金额 0 的空单头就交给人作废（不自动改已存的单），什么都没有才重录；同一张崩两次挂起；
- 暂停：录完当前这张再停；停止：当前这张存完或放弃（放弃即作废）后停；跳过：还没开始的单直接标跳过；
- 服务器连不上（-70）：什么都不点，每分钟只读探一次账套文件夹，10 分钟内恢复就重开 Express 续录，否则整批停；
- 必须人工的单挂起，其余照录；整批停的原因见 ``contract.BATCH_STOPPERS``；
- 停下以后站点按原批次号交来的新写账件（人在任务里作答、点重试、整批继续）是新指令：已停的这一批重新打开，这张重录（已存的
  回原单号、不重录；停下时正在录的先读账套判断存没存）；同一个写账件再派来（租约过期后派回这台）不是新指令，照上次的结果；
- 批次文件只存在本机（``%APPDATA%\\Pearnly\\operator``），删批次连同存档截图一起真删。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import book as B
from . import contract as K
from . import payment
from .draft import Draft
from .engine import LEFT_OPEN, STOPPED, Crash, NeedHuman, Stopped
from .helper import BudgetStop
from .. import watchdog
from ..account_write_lock import Busy
from ..logger import get_logger

log = get_logger(__name__)

EVENTS_SHOWN = 12
ASIDE = "@"   # 批次文件名里：这一份是同一批在另一本账套里的记录


PAST_VOID = "past_void"   # :meth:`Runner._past_void`


@dataclass
class DocState:
    doc_id: str
    doc_type: str
    draft: Dict
    status: str = K.PENDING
    docnum: str = ""
    voided: List[str] = field(default_factory=list)
    placeholders: List[str] = field(default_factory=list)  # 没存成时 Express 留下的金额 0 空单头，要人作废
    reason: str = ""
    detail: str = ""
    reports: List[Dict] = field(default_factory=list)
    issues: List[Dict] = field(default_factory=list)
    counts_before: Dict[str, int] = field(default_factory=dict)
    crashes: int = 0
    seconds: float = 0.0
    readback_ok: Optional[bool] = None
    # 最后交来这一张的写账件号（``task_journal.key_of``：同一件写账每次派都一样）。旧批次文件没有这一项，按空读
    task: str = ""
    # 停下时这张正在录、结果不明：再交来时先读账套判断存没存（同续录），不当新单重录。旧批次文件没有这一项，按否读
    recheck: bool = False
    # 原因 menu_choice 时子菜单里的候选菜单文字（回执 meta 带给站点问人）。旧批次文件没有这一项，按空读
    menu_options: List[str] = field(default_factory=list)
    # 转人工那一刻的截图（本机路径，回执 meta.evidence；1.12.15 起不进说明）。旧批次文件没有这一项，按空读
    evidence: str = ""
    # 保存途中停住、Express 原样留着等人答框（``engine._after_save_trouble``）：收尾不退出 Express。旧批次文件没有，按否读
    held: bool = False
    # 账套里留下的半截单 ``{"docnum", "missing"}``（回执 meta.partial）。旧批次文件没有，按空读
    partial: Dict = field(default_factory=dict)
    # 原因 dialog_choice：配方外业务选择框的样子 ``engine.dialog_info``（回执 meta.dialog，对话里出卡）。旧批次文件没有，按空读
    dialog: Dict = field(default_factory=dict)
    # 原因 interrupted：有人在本批的 Express 里动过、这张停在哪 ``{stage, where, what}``（回执 meta.interrupt）。旧批次文件没有，按空读
    interrupt: Dict = field(default_factory=dict)
    # 留着等人的这张按「未完成」回过的回执号与成员档案（``Host.note_late``）：人答完框、单在账套里存完后，用同一个回执号补报
    # 「已写入 + 原单号」（服务端只收这一种迟到终态）。补报成功或放手时没存完就清空。旧批次文件没有，按空读
    late_ack: str = ""
    late_profile: str = ""


@dataclass
class BatchState:
    id: str
    company: str
    account_set: str
    account_dir: str
    docs: List[DocState]
    status: str = K.BATCH_READY
    reason: str = ""
    start_at: float = 0.0  # 0 = 现在开始；否则是指定时刻（如下班后）
    created: float = field(default_factory=time.time)
    started: float = 0.0
    finished: float = 0.0
    current: str = ""
    counts_start: Dict[str, int] = field(default_factory=dict)  # 批次开录前账套各表行数（作废闸：只认之后新建的单）
    detail: str = ""  # 整批停下时看到的画面文字（host 记）
    site: str = ""  # 站点上的公司编号（载荷 operator.batch.company）：CC 重启后页面拿它向站点核这一批
    held: str = ""  # Express 留着等人答框的那一张（单据号）：这期间不退出 Express、这本账套的别的单等着（account_busy）

    @classmethod
    def new(cls, company: str, account_set: str, account_dir: str, drafts: List[Draft], *, start_at: float = 0.0):
        docs = [DocState(d.doc_id, d.doc_type, asdict(d)) for d in drafts]
        return cls(uuid.uuid4().hex[:12], company, account_set, account_dir, docs, start_at=start_at)

    @classmethod
    def from_json(cls, data: Dict) -> "BatchState":
        docs = [DocState(**d) for d in data.pop("docs")]
        return cls(docs=docs, **data)

    def doc(self, doc_id: str) -> Optional[DocState]:
        return next((d for d in self.docs if d.doc_id == doc_id), None)


def snapshot_of(s: "BatchState", *, now: float, events=(), pauses=(), evidence_state=lambda _doc_id: "none") -> Dict:
    """批次给 CC 窗口看的样子（录单中的批次与 CC 重启后从本机批次文件读回的批次同一个形状）。"""
    by: Dict[str, int] = {}
    for d in s.docs:
        by[d.status] = by.get(d.status, 0) + 1
    done = [d for d in s.docs if d.status in K.DONE_STATES or d.status == K.WAITING]
    avg = (sum(d.seconds for d in done) / len(done)) if done else 0.0
    left = len([d for d in s.docs if d.status in (K.PENDING, K.ENTERING)])
    return {"id": s.id, "status": s.status, "reason": s.reason, "company": s.company, "site": s.site,
            "account_set": s.account_set, "held": s.held,
            "total": len(s.docs), "counts": by, "current": s.current,
            "index": next((i + 1 for i, d in enumerate(s.docs) if d.doc_id == s.current), 0),
            "events": list(events), "pauses": list(pauses), "started": s.started, "finished": s.finished,
            "created": s.created, "elapsed": round((s.finished or now) - s.started, 1) if s.started else 0.0,
            "remaining_estimate": round(avg * left, 1),
            "docs": [{"doc_id": d.doc_id, "doc_type": d.doc_type, "status": d.status, "docnum": d.docnum,
                      "voided": d.voided, "placeholders": d.placeholders, "reason": d.reason,
                      "held": d.held, "partial": d.partial,
                      "reports": d.reports, "issues": d.issues,
                      "seconds": d.seconds, "evidence": evidence_state(d.doc_id)} for d in s.docs]}


class BatchStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def path(self, batch_id: str) -> Path:
        return self.root / f"{batch_id}.json"

    def save(self, state: BatchState) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.path(state.id).with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(state), ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path(state.id))

    def load(self, batch_id: str) -> BatchState:
        return BatchState.from_json(json.loads(self.path(batch_id).read_text(encoding="utf-8")))

    def ids(self) -> List[str]:
        return sorted(p.stem for p in self.root.glob("*.json"))

    # 一批只有一份「正在用」的文件，绑着一本账套。批里剩下的单改写另一本时（D-252），原来那本的整份挪到 ``<批次号>@<账套摘要>.json``，
    # 换回来再挪回来：每本账套各记各的单、各记各的开录前行数，不混着用。不加字段：退回旧版 CC 时批次文件要照样读得了
    def aside_id(self, batch_id: str, account_dir: str) -> str:
        return f"{batch_id}{ASIDE}{hashlib.sha256(str(account_dir).strip().casefold().encode('utf-8')).hexdigest()[:10]}"

    def aside(self, batch_id: str) -> List["BatchState"]:
        """这一批在别的账套里录过的那几份。有一份读不出就整个抛：不知道哪张写过，就不能当没写过。"""
        return [self.load(p.stem) for p in sorted(self.root.glob("*.json")) if p.stem.startswith(f"{batch_id}{ASIDE}")]

    def recent(self, limit: int, *, aside: bool = False) -> List[str]:
        """最近改过的批次（新的在前）；挪到一边的不算，``aside`` 才带上。"""
        return [Path(name).stem for _at, name in sorted(self._files(), reverse=True) if aside or ASIDE not in name][:limit]

    def _files(self) -> List[tuple]:
        """``(修改时间, 文件名)``。一次列目录就带回时间，不逐个再查（空闲时每分钟看一次，``Host.late``）。"""
        try:
            with os.scandir(self.root) as entries:
                return [(e.stat().st_mtime, e.name) for e in entries if e.name.endswith(".json")]
        except OSError:
            return []

    def delete(self, batch_id: str) -> None:
        self.path(batch_id).unlink(missing_ok=True)
        for path in list(self.root.glob("*.json")):
            if path.stem.startswith(f"{batch_id}{ASIDE}"):
                path.unlink(missing_ok=True)


def _write_lock(account_dir: str):
    from ..account_write_lock import held

    return held(account_dir)


def release(state: "BatchState") -> None:
    """放手：这一批不再留着 Express 等人（held 标记清掉）。"""
    for doc in state.docs:
        doc.held = False
    state.held = ""


class Held(Exception):
    """这本账套的 Express 正留着等人答框（``BatchState.held``）：这一张先不录，按「等账套」放回，人处理完再录。"""


class Runner:
    def __init__(self, state: BatchState, store: BatchStore, engine, session, book: B.Book, *,
                 probe: Optional[Callable[[str], Dict]] = None,
                 lock: Callable[[str], object] = _write_lock,
                 reachable: Callable[[], bool] = lambda: True,
                 on_change: Callable[[Dict], None] = lambda _s: None,
                 housekeeping: Callable[[], None] = lambda: None,
                 evidence_state: Callable[[str], str] = lambda _doc_id: "none",
                 pauses: Callable[[], List[Dict]] = lambda: [],
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time,
                 net_wait_s: float = 600, net_poll_s: float = 60,
                 draft_type: Callable[..., object] = Draft,
                 before: Optional[Callable[[object], Dict]] = None,
                 find_saved: Optional[Callable[[object, Dict], Dict]] = None):
        """``draft_type`` / ``before`` / ``find_saved``：别的执行目标（ADR-026，MR.ERP）换上自己的草稿形状、开录前记录、
        续录前查存没存；不传就是 Express 原来的（草稿 ``Draft``、账套各表行数、读之后新增的行）。"""
        self.state, self.store, self.engine, self.session, self.book = state, store, engine, session, book
        self.draft_type, self.before, self.find_saved = draft_type, before, find_saved
        self.probe, self.lock, self.reachable = probe, lock, reachable
        self.on_change, self.clock = on_change, clock

        def marked_sleep(seconds: float) -> None:
            # 批次自己的等待（暂停、等服务器恢复、等开始时刻）也是在干活：刷新代录进展时标，看门狗的旁路照常替它报活
            #（不刷新时暂停 / 断线等满约 150 秒就被判卡死、重启取任务线程，同 11-01 录制机事故）。等之前按这一下的时长预留
            watchdog.OPERATOR.mark(hold_s=float(seconds or 0) + 30)
            sleep(seconds)
            watchdog.OPERATOR.mark()

        self.sleep = marked_sleep
        self.housekeeping, self.evidence_state = housekeeping, evidence_state  # 截图到期清理（开始前、结束后各一次）
        self.pauses = pauses  # 每次「有人在用电脑」暂停的证据（presence.evidence），汇报里列出
        self.net_wait_s, self.net_poll_s = net_wait_s, net_poll_s
        self._pause = threading.Event()
        self._stop = threading.Event()
        self._skip: set = set()
        self._unopened: Dict = {}  # 要作废时单据窗口没开成：引擎那次的记录（原因、候选菜单）
        self._pid = None   # 上一次开着的那个 Express
        self._fresh = False   # 下一次开 Express 要新开一个（刚建过主档）
        self._kept_open = False   # ``session.leave_open`` 是为人的单设的
        self._left_pid = None   # 为人的单留着没退出的那个 Express
        self.users_own = False   # 收拾上次留下的 Express 时，确实认出编辑中的是人自己的单（读不出来的不算）
        self.unread = ""  # 这一轮里录到一半、还没读到账套里有没有它的那张（回执 ``maybe_written``，宿主用）
        self._paused_by: str = ""
        self._probed: set = set()
        # 下一张先开 / 接管 Express 并核公司：批中途为建主档退出过（close_express），或 CC 重启后接着同一批（批次已开始）
        self._reopen = bool(state.started)
        if hasattr(engine, "may_void"):
            engine.may_void = self.may_void  # 作废第二道闸由批次把关
        if hasattr(engine, "batch_id"):
            engine.batch_id = state.id  # 引擎写日志时带上批次号

    # ── 控制（CC 窗口经桥调用，任意线程）──────────────────────────────────────
    def pause(self) -> None:
        self._pause.set()

    def resume(self) -> None:
        self._pause.clear()

    def stop(self) -> None:
        self._stop.set()

    def skip(self, doc_id: str) -> None:
        """跳过一张：还没轮到的，轮到时不录；已经停在「需要处理」的（Express 里那张已经放弃、两道作废闸处理过），当场标成跳过，
        排在后面的单照常接着录（10-27 实机：原来点了没反应）。"""
        self._skip.add(doc_id)
        found = next((d for d in self.state.docs if d.doc_id == doc_id), None)
        if found is not None and found.status == K.WAITING:
            found.status = K.SKIPPED
            self._set()

    def stop_now(self) -> bool:
        """停止：这时没有单正在 Express 里录（``current`` 空）就当场停——没轮到的单标成停止跳过、批次停下，回 True 让调用方退出
        Express；正在录的那张由录单线程在这一张收尾时停（占了号的走作废两道闸）。"""
        self._stop.set()
        if self.state.current:
            return False
        for d in self.state.docs:
            if d.status == K.PENDING:
                d.status, d.reason = K.SKIPPED, "stopped"
        self._set(status=K.BATCH_STOPPED, reason="", current="")
        return True

    def stop_requested(self) -> bool:
        return self._stop.is_set()

    # presence 的回调：锁屏 / 有人在用时整批显示「已暂停」，原因带上
    def may_void(self, docnum: str) -> bool:
        """作废的第二道闸：本批次开录后账套里才新建的单号，且不是本批次已存好的单。读不了账套就不许作废。"""
        if not docnum or any(d.docnum == docnum and d.status == K.SAVED for d in self.state.docs):
            return False
        if not self.state.counts_start:
            return False
        try:
            rows = self.book.rows_since(self.state.counts_start, ["APTRN", "ARTRN"])
        except Exception:  # noqa: BLE001
            return False
        return any(str(r.get("DOCNUM") or "").strip() == docnum and not r.get("_del")
                   for table in rows.values() for r in table)

    def presence_paused(self, reason: str) -> None:
        self._paused_by = reason
        self._set(status=K.BATCH_PAUSED, reason=reason)

    def presence_resumed(self) -> None:
        self._paused_by = ""
        self._set(status=K.BATCH_RUNNING, reason="")

    # ── 状态 ────────────────────────────────────────────────────────────────
    def _set(self, **changes) -> None:
        for key, value in changes.items():
            setattr(self.state, key, value)
        self.store.save(self.state)
        self.on_change(self.snapshot())

    def snapshot(self) -> Dict:
        s = self.state
        events = self.engine.rec.get("events", [])[-EVENTS_SHOWN:] if s.current and self.engine.rec else []
        return snapshot_of(s, now=self.clock(), events=events, pauses=list(self.pauses()),
                           evidence_state=self.evidence_state)

    # ── 跑 ──────────────────────────────────────────────────────────────────
    def run(self) -> BatchState:
        s = self.state
        while s.start_at and self.clock() < s.start_at:
            if self._stop.is_set():
                self._set(status=K.BATCH_STOPPED, reason="")
                return s
            if s.reason != "waiting_start":
                self._set(reason="waiting_start")
            self.sleep(min(30.0, s.start_at - self.clock()))
        self._tidy()
        try:
            guard = self.lock(s.account_dir) if self.lock else nullcontext()
            with guard:
                if not s.counts_start:
                    s.counts_start = B.opening_counts(self.book, sleep=self._hold)
                self._set(status=K.BATCH_RUNNING, reason="", started=s.started or self.clock())
                try:
                    self._open()
                    self._probe()
                    self._loop()
                finally:
                    self._close()
                    self._tidy()
        except NeedHuman as e:
            self._set(status=K.BATCH_STOPPED, reason=e.reason)
        except Stopped:   # 开录前等账套时点了停止
            self._set(status=K.BATCH_STOPPED, reason="", current="")
        except BudgetStop:
            self._set(status=K.BATCH_STOPPED, reason="budget")
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ == "Busy":  # 别的电脑正在写这本账套：按「等账套」，过一会儿再开始
                self._set(status=K.BATCH_READY, reason="account_busy")
                return s
            raise
        return s

    def _open(self) -> None:
        """开 Express 到这家公司：先告诉会话本批工作日期该填哪天（第一张还没录完的单的日期；Express 弹「不在期间」时才用，12-01）。"""
        if hasattr(self.session, "work_day"):
            self.session.work_day = next((str((d.draft or {}).get("date") or "") for d in self.state.docs
                                          if d.status in (K.PENDING, K.ENTERING, K.WAITING)), "")
        if not self._fresh:
            self._reclaim()
        self._fresh = False
        self.session.ensure_open()
        pid = getattr(self.session, "pid", None)
        if self._left_pid is None:
            self.engine.mine = False
        was, self._pid = self._pid, pid or self._pid
        if self._left_pid is not None and pid != self._left_pid or was is not None and pid is not None and pid != was:   # 换了一个 Express：里头没有人的单
            self._forget_users()

    # ── 一件一件来（写账队列每次交一张，代录宿主 ``host`` 用）─────────────────────
    def add(self, draft: Draft, task: str = "") -> DocState:
        """把交来的这一张放进批次。``task``：交来它的写账件号（同一件写账每次派都一样）。

        - 同一个写账件再派来（租约过期、CC 重启后派回这台）：不是新指令，原样不动，照上次的结果回执；
        - 换了写账件号（站点按原批次号交来的新指令：人在任务里作答、点重试、整批继续，10-30 实机）：已存的不重录、回原单号；
          等人 / 跳过的换上新草稿重录（作废过的单号留着进汇报；没写成的才会是这两种，重录不会重复入账）；停下时正在录的
          （结果不明）先读账套判断存没存；这一批已经停了就重新打开（第一张照常重开 Express、核登录与公司）。"""
        d, self.unread = self.state.doc(draft.doc_id), ""
        if d is None:
            d = DocState(draft.doc_id, draft.doc_type, asdict(draft), task=task)
            self.state.docs.append(d)
            self._set()
            return d
        if task and task == d.task:
            self._found_since(d)
            self.unread = d.doc_id if d.status == K.ENTERING else self.unread
            return d
        d.task = task
        if d.held and self.state.held == d.doc_id and self.still_held():
            # 还留着等人答框：原样回上次的结论（带单号），等人处理完再说（人答完存好了的，still_held 已记成已写入）
            self._set()
            return d
        if d.status == K.SAVED:
            self._set()
            return d
        if d.status in (K.WAITING, K.SKIPPED, K.VOIDED):
            d.draft, d.doc_type, d.reason, d.detail, d.menu_options = asdict(draft), draft.doc_type, "", "", []
            if (d.recheck or d.placeholders or d.partial) and d.counts_before:
                # 账套里可能已有这张的行（保存后出事、留了半截单 / 空单头）：开录前行数留着，先读这之后新增的行，
                # 已完整回单号、半截带单号交人，确认一行都没有才从头录（11-13 设计要点 3：半截单再交不出第二张）
                d.status, d.recheck, self.unread = K.ENTERING, False, d.doc_id
            else:
                d.status = K.PENDING
                d.counts_before, d.issues, d.readback_ok = {}, [], None
        self._skip.discard(d.doc_id)
        self._reopen_batch()
        self._set()
        return d

    def _found_since(self, d: DocState) -> None:
        """同一件被派回来核（站点把结果不明的钉回这台，12-22）：上次没弄清存没存的，只读一次账套，已完整就记已写入、回原单号；没有的照上次的
        结论回，不在这里重录（不是新指令）。读不了当没看到，标记留着，下次再交仍先读。已带着单号交人核对的（读回对不上）不重判。"""
        if not (d.recheck and d.counts_before and d.status in (K.WAITING, K.SKIPPED)) or d.held or d.docnum:
            return
        try:
            found = self._in_book(d, self.draft_type(**d.draft))
        except Exception as error:  # noqa: BLE001
            log.info("operator recheck unread · %s", type(error).__name__)
            self.unread = d.doc_id
            return
        if found["docnum"]:
            d.status, d.docnum, d.reason, d.detail, d.partial, d.recheck = K.SAVED, found["docnum"], "", "", {}, False
            d.reports.append({"reason": "express_restarted"})
            self._set()

    def _reopen_batch(self) -> None:
        """已停的这一批重新打开：清停止 / 暂停、原因与画面文字，下一张先开 Express、核登录与公司。"""
        s = self.state
        if s.status != K.BATCH_STOPPED:
            return
        self._stop.clear()
        self._pause.clear()
        self._reopen = self._reopen or bool(s.started)
        s.status, s.reason, s.detail, s.current, s.finished = K.BATCH_READY, "", "", "", 0.0

    def park(self, doc_id: str) -> None:
        """整批停下时正在录的这张（结果不明，还是「正在录」）：人点的停止记停止跳过，整批停的原因记等人；都标上「再交来时先读账套
        判断存没存」。不是正在录的不动。"""
        s, d = self.state, self.state.doc(doc_id)
        if d is None or d.status != K.ENTERING:
            return
        if s.reason:
            d.status, d.reason = K.WAITING, s.reason
        else:
            d.status, d.reason = K.SKIPPED, "stopped"
        d.recheck = True
        self._set(current="")

    def _in_book(self, d: DocState, draft) -> Dict:
        found = self.find_saved(draft, d.counts_before) if self.find_saved else B.state_of(draft, self.book, d.counts_before)
        self.unread = ""
        return found

    def starts_over(self, doc_id: str) -> bool:
        """这张接下来会不会从头录：还没录过的；或再交时要先读账套、账套里一行都没有的。读不了的按不是（录的时候照旧报）。"""
        d = self.state.doc(doc_id)
        if d.status != K.ENTERING:
            return d.status == K.PENDING
        try:
            found = self._in_book(d, self.draft_type(**d.draft))
        except Exception as error:  # noqa: BLE001
            log.info("operator recheck unread before entry · %s", type(error).__name__)
            return False
        return not found["docnum"] and (not found["placeholders"] or bool(self._to_void(self.draft_type(**d.draft), found)))

    def _to_void(self, draft, found: Dict) -> str:
        """人点了【作废】的那张空单号：账套里此刻留着的正好只有它、仍认准是空单头、是本批次开录后新出现的，才回单号；差一条回空。"""
        want, partial = getattr(draft, "void_empty", ""), found.get("partial") or []
        if not want or found.get("docnum") or len(partial) != 1 or partial[0].get("docnum") != want or not partial[0].get("empty") or not hasattr(self.engine, "void_empty"):
            return ""
        return want if self.may_void(want) else ""

    def _void_empty(self, d: DocState, draft, found: Dict) -> Dict:
        """作废上次留下的空单头（D-19），回这之后账套里的样子（同 ``_in_book``）：做成了就没有半截单，这张接着从头录；没做成的照旧停下、
        带单号交人。点确认之后读不回、或报没做成的，都以再读一次账套为准。人点了停止抛 ``Stopped``，服务器断了抛 ``Crash``。"""
        docnum, self._unopened = self._to_void(draft, found), {}
        if not docnum:
            return found
        self._set(current=d.doc_id)
        try:
            outcome, problem = self.engine.void_empty(draft, docnum, d.counts_before,
                                                      lambda: bool(self._to_void(draft, self._in_book(d, draft))))
            if getattr(self.engine, "given_up", False):   # 不是留着等人：那个 Express 归人了，整批停
                raise NeedHuman("company_mismatch", problem)
            if outcome == "failed":
                self._unopened = dict(self.engine.rec)   # 单据窗口就没开成：原因照正常录单说（``_one``）
            if outcome == "held" or (outcome == "failed" and self.engine.rec.get("held")):
                d.held, self.state.held = True, d.doc_id
            if outcome != "done":
                d.issues.append({"kind": "void_empty", "docnum": docnum, "detail": problem})
            log.info("operator void empty · batch=%s · doc=%s · %s · %s %s", self.state.id, d.doc_id, docnum, outcome, problem)
            try:
                after, gone = self._in_book(d, draft), outcome == "done" or self._cancelled(draft, docnum, d.counts_before)
            except Exception as error:  # noqa: BLE001 — 这会儿读不了：确认作废过的算作废，别的照原来的样子交人
                log.info("operator void empty · book unread · %s", type(error).__name__)
                after, gone = {"docnum": "", "partial": [], "placeholders": []} if outcome == "done" else found, outcome == "done"
            if gone:
                self._note_voided(d, docnum)
            if gone or after["docnum"] or after["placeholders"]:   # 单头被人改得认不出来、又没作废的，照原来的样子交人，不录第二张
                found = after
            return found
        except (Stopped, Crash):
            raise
        except Exception:
            self._set(current="")
            raise

    def _note_voided(self, d: DocState, docnum: str) -> None:
        """空单头作废掉了：记进回执。账套里没有这张的痕迹了，重新从头录，以前断过几次不再算。"""
        d.voided.append(docnum)
        d.reports.append({"reason": "voided", "docnum": docnum})
        d.placeholders, d.partial, d.crashes = [n for n in d.placeholders if n != docnum], {}, 0

    def _after_void(self, d: DocState, draft, found: Dict) -> Dict:
        """要作废的那张，账套里已经认不出是这张票的了（作废途中断线、CC 重启，或作废后没读到）：真成了作废才补记、接着录；还有效的
        （断开那会儿被人改过）照旧带单号交人，不录第二张。"""
        want = getattr(draft, "void_empty", "")
        if not want or want in d.voided or found["docnum"] or found["placeholders"]:
            return found
        table = B.DOC_TYPES[draft.doc_type]["head"]
        alive = [r for r in self.book.rows_since(d.counts_before, [table]).get(table, [])
                 if str(r.get("DOCNUM") or "").strip() == want and not r.get("_del")]
        if alive and not self._cancelled(draft, want, d.counts_before):
            return {"docnum": "", "placeholders": [want], "partial": [{"docnum": want, "missing": []}]}
        if alive:
            self._note_voided(d, want)
        return found

    @staticmethod
    def _past_void(d: DocState, draft) -> bool:
        """人点了【作废】的那张空单已经了结（作废了、或早被人删掉）、这张开始从头录过了：这之后断掉，编辑中的是 CC 自己的新单（D-284）。记在内部
        记录里，不给批次文件加栏：退回上一版 CC 也要读得了。"""
        return any(one.get("kind") == PAST_VOID and one.get("docnum") == draft.void_empty for one in d.issues)

    def _clear_left_bank_lines(self, d: DocState, draft) -> None:
        """从头重录之前：上次那张半截单若已在 Express 里作废、户头上还挂着它的流水，收掉（``payment.clear_left_bank_line``）。收不了的只记
        日志、照常录：给人看的说明本来就写着要核对银行流水。"""
        if not hasattr(self.book, "rows_with") or not hasattr(self.book, "dir"):
            return
        for docnum in dict.fromkeys([*d.placeholders, str((d.partial or {}).get("docnum") or "")]):
            if not docnum:
                continue
            try:
                if payment.clear_left_bank_line(self.book, draft.doc_type, docnum):
                    d.issues.append({"kind": "bank_line_cleared", "docnum": docnum})
                    log.info("operator left bank line cleared · batch=%s · doc=%s · %s", self.state.id, d.doc_id, docnum)
            except Exception as error:  # noqa: BLE001
                log.warning("operator left bank line not cleared · %s · %s", docnum, type(error).__name__)

    def _still_there(self, d: DocState, draft) -> str:
        """人点了【作废】，本机却没有这张开录的记录（批次文件过期清掉了、CC 重装过）：不知道从哪一行起是它的，不能替人作废；按单号
        到账套里看，那张还有效就回单号（带单号交人，不悄悄录第二张、让人以为作废了），没有了或已作废回空串，照常从头录。"""
        want = getattr(draft, "void_empty", "")
        if not want or want in d.voided or d.status == K.ENTERING or not hasattr(self.book, "rows_with"):
            return ""
        return want if any(str(r.get("DOCSTAT") or "").strip().upper() != "C"
                           for r in self.book.rows_with(B.DOC_TYPES[draft.doc_type]["head"], "DOCNUM", [want])) else ""

    def _cancelled(self, draft, docnum: str, since: Dict[str, int]) -> bool:
        """这个单号在账套里是不是已成作废（DOCSTAT C）。"""
        table = B.DOC_TYPES[draft.doc_type]["head"]
        return any(str(r.get("DOCNUM") or "").strip() == docnum and str(r.get("DOCSTAT") or "").strip().upper() == "C"
                   for r in self.book.rows_since(since, [table]).get(table, []))

    def replan(self, draft: Draft) -> None:
        """开工前核过的草稿（单价与折扣按账套小数位换过）换进批次文件，录与续录都用它。"""
        self.state.doc(draft.doc_id).draft = asdict(draft)
        self._set()

    def refuse(self, doc_id: str, issue: Dict) -> None:
        """开工前查出这张必然录不进去（``precheck.before_open``）：记等人、带原因与缺的码，不开 Express、不占号。再交来照样先查。"""
        d = self.state.doc(doc_id)
        d.status, d.reason, d.detail = K.WAITING, issue["reason"], str(issue.get("detail") or "")[:K.DETAIL_MAX]
        d.issues.append(dict(issue))
        self._set()

    def halt(self, doc_id: str, reason: str, detail: str = "", *, hold: bool = False, evidence: str = "") -> None:
        """宿主收尾整批停：批次记停止 + 原因 + 画面文字并落盘（不留 running）；正在录的这张按 ``park``；``hold``：还没开始的
        这张也记等人（同原因，意外发生在开 Express / 探路时）。"""
        s = self.state
        s.status, s.reason, s.detail = K.BATCH_STOPPED, reason, str(detail or "")[:K.DETAIL_MAX]
        self.park(doc_id)
        d = s.doc(doc_id)
        if hold and d is not None and d.status == K.PENDING:
            d.status, d.reason, d.detail = K.WAITING, reason, s.detail
        if evidence and d is not None:
            d.evidence = evidence
        self._set(current="")

    def run_one(self, doc_id: str) -> DocState:
        """录批次里的一张（写账线里调；锁由写账线拿着）。第一次先开 Express、核公司；每种单第一次先探路。
        整批停的原因（登录、公司、授权名额、服务器、预算）抛 ``NeedHuman``，由调用方回执。"""
        s, d = self.state, self.state.doc(doc_id)
        if d.status in K.DONE_STATES or d.status == K.WAITING:
            return d
        if self.still_held():
            raise Held(s.held)
        if self._stop.is_set() or s.status == K.BATCH_STOPPED:
            if d.status == K.ENTERING:  # 停下时正在录的那张（同一件再派来）：结果不明，不当跳过
                self.park(doc_id)
            else:
                d.status, d.reason = K.SKIPPED, "stopped"  # 人点了停止：剩下的单不录，按「没写、退回」回执
            self._set(status=K.BATCH_STOPPED, current="")
            return d
        if doc_id in self._skip and d.status == K.PENDING:
            d.status = K.SKIPPED
            self._set()
            return d
        while self._pause.is_set() and not self._stop.is_set():
            if s.status != K.BATCH_PAUSED:
                self._set(status=K.BATCH_PAUSED, reason="")
            self.sleep(1)
        try:
            self._prepare_through_drops(d)
        except NeedHuman as e:
            if e.reason == "menu_choice":  # 探路时子菜单定不下来：只停这一张（候选带回站点），下一张同种单再探
                self._probed.discard(d.doc_type)
                d.status, d.reason, d.detail = K.WAITING, "menu_choice", e.detail[:K.DETAIL_MAX]
                d.menu_options = list(getattr(e, "options", []) or [])
                self._set(current="")
                return d
            if e.reason == LEFT_OPEN:   # 探路时碰上人录到一半的单：同录单途中，停这一张、等他处理完
                self._probed.discard(d.doc_type)
                d.recheck = d.recheck or d.status == K.ENTERING
                d.status, d.reason, d.detail, d.held, s.held = K.WAITING, LEFT_OPEN, e.detail[:K.DETAIL_MAX], True, d.doc_id
                self._set(current="")
                return d
            raise
        except BudgetStop:
            raise NeedHuman("budget", "probe")
        except Stopped:
            d.recheck = d.recheck or d.status == K.ENTERING   # 录到一半再交的：再来时仍先读账套，不从头重录
            d.status, d.reason = K.SKIPPED, "stopped"
            self._set(status=K.BATCH_STOPPED, reason="", current="")
            return d
        except Held:   # 上一张自己的还没收掉：这张不录，等人处理完
            raise
        except Busy:   # 开录前数不到行数：还没开 Express，这张原样放回等账套（宿主接）
            raise
        except Exception as e:  # noqa: BLE001 — 开 Express / 探路时没接住的意外：同 _one 的口径收尾，不留 running
            shot = self._shot(d.doc_id)
            text = f"{type(e).__name__}: {e}"
            d.status, d.reason, d.detail = K.WAITING, "unknown_screen", text[:K.DETAIL_MAX]
            d.evidence = shot or d.evidence
            if hasattr(self.engine, "form_open"):
                self.engine.form_open = None
            self._set(status=K.BATCH_STOPPED, reason="unknown_screen", current="", detail=d.detail)
            return d
        if d.status == K.WAITING:
            return d
        if not self._one(d) and d.status == K.ENTERING:
            if s.reason in K.BATCH_STOPPERS:
                raise NeedHuman(s.reason, "")  # 宿主记下原因与画面文字后同样 park
            self.park(doc_id)  # 停在半路（人点了停止、重开时要人选公司）：再交来时先读账套判断存没存
        return d

    def _prepare_through_drops(self, d: DocState) -> None:
        """:meth:`_prepare`，开 Express、探路时服务器断开（``Crash``）就同录单途中一样先等：每 ``net_poll_s`` 探一次，恢复了重开
        Express 再来（:meth:`_recover_crash`）；这张一格都还没录，重来不会重录。等满了抛 ``NeedHuman("network_down")``（宿主头一次
        按「等账套」放回，同途中断线），人点了停止抛 ``Stopped``；连着 :data:`PREPARE_DROPS` 次恢复了又掉的不是断线，照原样抛给
        ``run_one`` 按没接住的意外停下。以前这里一断线就整批停、要人点继续（A12，12-27；用户口径：系统先自己重试）。
        MR.ERP 代录的服务端准备（``pearnly_cowork.push.mrerp.operator.stage``）断线仍是一次就失败：那个入口关着（ADR-026），
        重开时要补同样的再试。"""
        for left in range(PREPARE_DROPS, -1, -1):
            try:
                self._prepare(d)
                return
            except Crash:
                if not left:
                    raise
                # 不动 ``d.crashes``：那个数只数录单途中崩过几次，管途中重录的额度、付款方式补不补、半截单怎么报；这里的次数由 left 管
                self._probed.discard(d.doc_type)   # 探到一半断的：恢复后这种单重新探
                try:
                    recovered = self._recover_crash()
                except Crash:                      # 恢复后重开 Express 的那一下又断：也算一次，下一轮先重开再来
                    self._reopen = True
                    continue
                if recovered:
                    continue
                if self._stop.is_set():
                    raise Stopped()
                raise NeedHuman(self.state.reason or "network_down", "the server was lost before the document was started")

    def _prepare(self, d: DocState) -> None:
        """第一次先开 Express、核公司；每种单第一次先探路（菜单开表单、读标签）。异常由 ``run_one`` 收尾。"""
        s = self.state
        if not s.started:
            self._tidy()
            s.counts_start = s.counts_start or self._counted(d)
            self._set(status=K.BATCH_RUNNING, reason="", started=self.clock())
            self._open()
        else:
            self._finish_own_first()
            if s.status != K.BATCH_RUNNING:
                self._set(status=K.BATCH_RUNNING, reason="")
            if self._reopen:
                self._reopen = False
                self._open()
        if hasattr(self.session, "still_here"):
            self.session.still_here()   # 每一张录之前都核一次 Express 此刻开着的账套（D-252）：开着以后也可能被人换到别的公司
        if self.probe and d.doc_type not in self._probed:
            self._probed.add(d.doc_type)
            self._hint(d)
            try:
                result = self.probe(d.doc_type)
            except NeedHuman as e:
                if e.reason == "unknown_screen":  # 探路时 AI 也接不住：截一张当时的画面，路径走 meta.evidence（不进说明）
                    shot = self._shot(d.doc_id)
                    if shot:
                        d.evidence = shot
                        e.evidence = shot
                raise
            self._finish_own_first()   # 探路开的那张空单取消得慢：先收掉，不当成人的单
            if result is not None and not result.get("ok", True):
                d.status, d.reason, d.detail = K.WAITING, "recipe_mismatch", ",".join(result.get("missing", []))
                self._set(current="")   # 数行数时标过「正在录」：不清，这时点停止会以为还有单在录

    def _hint(self, d: DocState) -> None:
        """探路时没有草稿单：把这一张的菜单选择（站点记住的菜单文字、付款方式）交给引擎，子菜单多候选时照它选。"""
        if hasattr(self.engine, "menu_hint"):
            draft = d.draft or {}
            self.engine.menu_hint = (str(draft.get("form_choice") or ""), str(draft.get("pay_route") or ""))

    def _shot(self, doc_id: str) -> str:
        shot = getattr(self.engine, "evidence_shot", None)
        try:
            return shot(doc_id) if shot else ""
        except Exception:  # noqa: BLE001
            return ""

    def answer(self, doc_id: str, digest: str, button: str) -> Dict:
        """对话里答了留着的框（1.12.23 ④）：只认这一批正留着、还在等人的那一张；点了以后由 ``still_held`` 读账套判存完没有。"""
        s = self.state
        d = s.doc(doc_id) if s.held == doc_id else None
        if d is None or d.status != K.WAITING or not hasattr(self.engine, "answer_held"):
            return {"state": "not_held"}
        result = self.engine.answer_held(d.doc_type, digest, button)
        if result.get("state") == "busy":
            # Express 这时无响应、点不了：答案留在本机，空闲时「留着等人」检查（``still_held``）再点（点前照样核框没变）
            self._pending_answer = (doc_id, digest, button)
            return result
        self._pending_answer = None
        if result.get("state") == "pressed" and (d.dialog or {}).get("stage") == "editing" and hasattr(self.engine, "abandon"):
            # 录入中途的框：点完后单据还在编辑中、没存。按放弃收拾这张（作废两道闸照旧），放手；站点带着记住的答案再交，
            # 重录时遇到同一个框照点（``dialog_answers``）。不在半截的编辑状态上接着录（画面状态读不全，宁可重录）
            try:
                self.engine.begin(self.draft_type(**d.draft))
                self.engine._before = dict(d.counts_before or {}) or None
                self.engine.mine = True   # 留着等答的就是这张
                voided = self.engine.abandon()
            except Exception:  # noqa: BLE001 — 收拾不了：照旧留着，等下一次「留着等人」检查
                return {"state": "pressed", "redo": False}
            d.voided += list(voided or [])
            d.recheck = True
            release(s)
            self._set()
            return {"state": "pressed", "redo": True}
        return result

    def still_held(self) -> bool:
        """Express 还留着等人答框吗（只读；只有 CC 自己弹的作废确认框会点「取消」收掉）。认不出的框还开着 → 真（不读账套：框没答完，单不会存完）。框没了 / Express 没了
        → 读一次账套：那张存完了记已写入（带原单号，等补报）；没存完放手，那张仍等人（再交来先读账套），不补报。"""
        s = self.state
        if not s.held:
            return False
        pending = getattr(self, "_pending_answer", None)
        if pending and pending[0] == s.held:  # Express 无响应时没点成的答案：现在再点一次
            if self.answer(*pending).get("state") == "pressed":
                return bool(self.state.held)  # 点上了：还留着就下一次检查再看存完没有（录入中途的框点完已按放弃收拾、放手）
        d = s.doc(s.held)
        if hasattr(self.engine, "drop_void_box") and self.engine.drop_void_box():   # 留着的是 CC 自己弹的作废确认框：自己收掉（D-294）
            log.info("operator held check · batch=%s · doc=%s · own void box cancelled", s.id, s.held)
        opened = self.engine.open_unknown() if hasattr(self.engine, "open_unknown") else None
        if opened and d is not None and d.status == K.WAITING:
            # 诊断（11-19 测试机2：Express 被强关后这本账套一直判占着，直到 CC 重启）：记下判占着时看到的是什么
            log.info("operator held check · batch=%s · doc=%s · still held: box %s", s.id, s.held,
                     [str(w.get("title") or "")[:40] for w in opened][:3])
            return True
        if opened is not None and self._unfinished():
            return True
        if opened is not None and getattr(self.engine, "mine", False) and hasattr(self.engine, "sync_forms"):
            try:
                self.engine.sync_forms()   # 人已经把 CC 那张收了的，马上划掉：他接着在同一个窗口录的就不会算成 CC 的
            except Exception as error:  # noqa: BLE001 — 看不了下次再看
                log.info("operator held check · batch=%s · the forms could not be read: %s", s.id, str(error)[:200])
        if d is not None and d.status == K.WAITING and d.counts_before:
            try:
                draft = self.draft_type(**d.draft)
                found = self._in_book(d, draft)
            except Exception:  # noqa: BLE001 — 读不了：当没存完放手，再交来照样先读账套
                found = {}
            if found.get("docnum"):
                d.status, d.docnum, d.reason, d.detail, d.partial = K.SAVED, found["docnum"], "", "", {}
                self.engine.mine = False   # 存好了：这之后编辑中的是人自己的
            else:
                d.late_ack, d.late_profile = "", ""
        log.info("operator held check · batch=%s · doc=%s · released (express %s, doc %s)", s.id, s.held,
                 "gone" if opened is None else "no unknown box", getattr(d, "status", ""))
        release(s)
        if opened is None:   # Express 已经没了（12-26 真机：在付款页上被结束）：这一批再有单来先重开，不然每张都停在「没有 Express 窗口」
            self._forget_users()
            self._reopen, self.engine.form_open = bool(s.started), None
        self._set()
        if opened is not None and s.status in (K.BATCH_FINISHED, K.BATCH_STOPPED):
            # 这一批早已收尾（当时 Express 留着等人没退出）：现在框没了，正常退出 Express，释放授权名额（11-14 测试机2）
            self._close()
        return False

    def _unfinished(self) -> bool:
        """没有框挡着了，可为人的单停下的、他那张还在编辑中：接着等，后面的单一起等，不一张张撞上去。读不出来不算，照旧放手。"""
        engine = self.engine
        if not getattr(engine, "waits_user", False):
            return False
        try:
            now = engine.sync_forms()
            now -= {engine.my_form} if engine.mine else set()
            engine.waits_user = engine.blocker in now if engine.blocker else bool(now)   # 只等挡路的那一张；压在后面、只填了单头的不挡
        except Exception as error:  # noqa: BLE001
            log.info("operator held check · batch=%s · the forms could not be read: %s", self.state.id, str(error)[:200])
            engine.waits_user = False
        return engine.waits_user

    def _finish_own_first(self) -> None:
        """上一张停下时自己那张没收掉（锁着、被别的窗口盖住……），现在放手了：录下一张之前先收掉，不然会把它当成人的单。收不掉接着等人。"""
        if getattr(self.engine, "mine", False) and self.state.started and not self._leave_clean():
            raise Held(self.state.held)

    def _whose(self) -> str:
        """前台编辑中的是谁的：``mine`` / ``users`` / ``unknown``。记着是自己的也要再认一次：等着的那会儿人可能已经把它收了、又在同一个窗口
        录自己的，窗口没变、单换了。"""
        engine = self.engine
        if not hasattr(engine, "sync_forms"):
            return "mine"
        try:
            engine.sync_forms()
            if not engine.mine:
                return "users"
            front = engine._front_form()
            if not front and engine.my_form:   # 前台是只在看的窗口：先把那个窗口换到前台，内容核过才算
                engine._bring_mine_forward()
                front = engine._front_form()
                if not front:
                    return "unknown"
            if not front:
                return "mine"
            if engine.my_form and front != engine.my_form and not engine.front_only:   # 人的单盖在自己那张上面：只登记他的，自己的还记着
                engine._users_form()
                return "unknown"
            if engine.my_shown is None and engine.waited:   # 停下时没记下来、又等过人：说不准，由人在 Express 里取消
                return "unknown"
            left = engine.still_as_left()
            if not left and engine.draft is not None:
                if not self._book_reads():   # 账套一时读不了，说不准
                    return "unknown"
                left = "changed" if engine.not_ours(engine.draft) else "same"
                if left == "changed" and not self._book_reads():
                    return "unknown"
            if left == "same" and engine.my_shown is None:
                left = engine.number_kept() or left
            if left == "unsure":
                return "unknown"
            if left == "changed":
                engine.mine = False
                engine._users_form()
                return "users"
            return "mine"
        except Crash:
            raise
        except Exception as error:  # noqa: BLE001 — 读不出来就不收：窗口没变、单可能换了
            log.info("operator leftover · batch=%s · the forms could not be read: %s", self.state.id, str(error)[:200])
            return "unknown"

    def _forget_users(self) -> None:
        """那个 Express 没了、或换了一个：里头没有人的单了。"""
        self._left_pid, self.engine.user_form_kept, self.session.leave_open, self._kept_open = None, False, False, False
        self.engine.users, self.engine.waits_user, self.engine.mine = set(), False, False
        self.engine.my_form, self.engine.users_unseen = 0, False

    def _reclaim(self) -> bool:
        """为人的单留着、放过手的那个还开着：重新认领，不另开一个占授权名额；窗口归属也写得进它的记录。人已经把它换到别的公司在用的归他，回否。"""
        bound = getattr(getattr(self.session, "desk", None), "pid", None)
        if getattr(self.session, "pid", None) is not None or not bound or bound != self._left_pid or not self.session.alive(bound):
            return False
        from .session import claimed

        if bound in claimed():   # 同一本账套的另一批已经在用它了
            self.session.desk.pid = None
            self._forget_users()
            return False
        self.session._claim(bound)
        self.session.attached = True
        if self._given_up():
            self.session.release()
            self.session.hands_off = self.engine.given_up = False
            self._forget_users()
            return False
        return True

    def close_express(self) -> None:
        """批中途要建主档：正常退出 Express（开过才退），下一张从头开、核公司，单据窗口也从菜单重开（Express 重新读主档）。"""
        self._fresh = True   # 要重新读主档：不接着用留下的那个
        if self.state.started and self._reopen and self._reclaim():
            self._close()   # 当初为人的单留着的：他处理完了就正常退出，不挡着重建索引；还没处理完照旧留着
        if self.state.started and not self._reopen:
            self._close()
            self.engine.form_open = None
            self._reopen = not self.state.held   # 没收干净、留着等人的还是原来那个 Express

    def recover_orphan(self) -> None:
        """上次 CC 留下的 Express（宿主按本机记下的进程号认出、已绑定）没有单再来接着录时收拾掉（主会话 10-27）：还停在登录窗、
        公司列表的按取消关掉（什么都没写）；进了公司、正有一张在录的按放弃走作废两道保护（批次文件里有这张的草稿、开录前行数与
        批次开录前行数），再正常退出。这张记「CC 重启时中断」等人处理。"""
        s = self.state
        stage = self.session.stage()
        if stage in ("login", "company"):
            self.session.leave_unopened()
            return
        if stage == "work_date":  # 刚进公司、还在工作日期框：按确定（同开公司那一步），下面按主窗口收
            for _ in range(5):
                self.session.desk.act([{"do": "dialog_button", "text": "ตกลง"}], windows=False)
                self.sleep(2)
                if self.session.stage() != "work_date":
                    break
            else:   # 一直进不去（日期不在期间、Express 慢）：还没开过单，直接退出，不当成人在换公司留着（D-291）
                self.session.leave_unopened()
                return
        d = next((d for d in s.docs if d.status == K.ENTERING), None)
        self.session.attached = True   # 上次留下的：开着别的公司时说不准是人换的还是 CC 开错的，当人在用
        if self._given_up():
            if d is not None:
                d.status, d.reason, d.recheck = K.WAITING, "cc_restarted", True
                self._set(current="")
            return
        if d is not None:
            draft = Draft(**d.draft)
            self.engine.begin(draft)
            self.engine._before = d.counts_before or None
            self.engine.mine = True   # 上次录到一半的就是它；不是的由下面认出来，不碰
            if draft.void_empty and draft.void_empty not in d.voided and not self._past_void(d, draft):
                self.engine._hands_off = True   # 停在作废那一步：还没开过新单，编辑中的是人的
                self.users_own = self._surely_editing()
            elif self._someone_elses(draft):
                self.engine._hands_off = True   # 编辑中的不是这张（O4）：CC 停在按「新建」之前，或人后来自己录的
            s.current = d.doc_id
            if not self._leave_clean():  # 收不干净：那张记 left_open、Express 原样留给人，不关
                self._set(current="")
                return
            d.status, d.reason, d.recheck = K.WAITING, "cc_restarted", True  # 可能已存好：再交来先读账套
            self._set(current="")
        elif self._left_editing():
            # 这一批没有正在录的单，单据窗口却停在编辑中：那是人自己录到一半的（O4），关 Express 会丢掉它，只放手
            log.warning("operator recover · batch=%s · a document of the user is open in Express, left as it is", s.id)
            self.session.leave_open = self.users_own = True
        self._close()

    def _other_window(self, draft: Draft) -> bool:
        """前台是别的单种的窗口：看不见压在后面的有没有在编辑。"""
        fg = str((self.engine.act([{"do": "wait", "ms": 0}]).get("fg") or {}).get("title", ""))
        return bool(self.engine._other_form(self.engine.recipe.form(draft.doc_type), fg))

    def _book_reads(self) -> bool:
        try:
            self.book.rows_since(self.engine._before or {})
            return True
        except Exception:  # noqa: BLE001
            return False

    def _surely_editing(self) -> bool:
        """确实读到单据窗口停在编辑中。无响应、读不出来的不算（``engine.unsaved_open`` 那是宁可当还开着）。"""
        try:
            self.engine.act([{"do": "wait", "ms": 0}])
            return bool(self.engine.in_edit())
        except Exception as error:  # noqa: BLE001
            log.warning("operator recover · batch=%s · the form could not be read: %s", self.state.id, str(error)[:200])
            return False

    def given_away(self, clean: bool) -> bool:
        """收拾之后那个 Express 确凿归人了：编辑中的是人自己的单、被人换到别的公司在用，或 CC 自己那张收干净了（``clean``）、只剩压着的人的半张单。"""
        return bool(self.users_own or getattr(self.engine, "given_up", False) or (clean and getattr(self.engine, "user_form_kept", False)))

    def left_blocked(self) -> bool:
        """留着等人的那个 Express 上还有没处理完的吗：弹着框（认得的也算，人还没答），或单据窗口还在编辑中。只读；读不出来抛给调用方。"""
        d = self.state.doc(self.state.held)
        self.engine.begin(Draft(**d.draft) if d is not None else None)
        try:
            self.engine.take_over()
            opened = self.engine.open_unknown()
            if opened is None:   # 坏了（读写错的框）、一个窗口都没有了：没有东西可等
                return False
            # 所有单据窗口都看，压在后面的也算；单号格写着 NEW 的「保存」可能是灰的，另看
            # 早就认出是人的那几张不等；别的在编辑中的，前台的、压在后面的都算
            known = set(self.engine.users)
            forms = {int(f["hwnd"]) for f in self.engine._editing()} - known
            return bool(opened or self.engine._dialogs() or forms) or d is not None and self.engine._front_form() not in known \
                and "NEW" in self.engine.docnum_text().upper()
        except Crash:   # 已经坏了、没了：不用等人，照收拾那条路关掉
            return False

    def _someone_elses(self, draft: Draft) -> bool:
        """编辑中的不是 ``draft`` 这张。Express 坏了（服务器读写错）照原来的路关掉；无响应、读不到的当成不是：不碰，这张停下等人——不能抛出去，
        抛出去这张就一直停在「正在录」，没人收（12-29 独立审查）。这个 Express 从此归人，后面的单另开一个。"""
        reads = self._book_reads()
        try:
            found = self.engine.not_ours(draft)
        except Crash:
            return False
        except Exception as error:  # noqa: BLE001 — 读不准就不碰，原因进日志
            found = f"{type(error).__name__}: {error}"
            self.users_own = False
            log.warning("operator recover · batch=%s · doc=%s · could not be read", self.state.id, draft.doc_id)
            return True
        # 单号是不是这张新出的要读账套，读不了时也会说「不是」；前台换成别的窗口，自己那张可能还压在后面：都不算认准
        self.users_own = bool(found) and reads and self._book_reads() and not self._other_window(draft)
        if found:
            log.warning("operator recover · batch=%s · doc=%s · left as it is: %s", self.state.id, draft.doc_id, found[:200])
        return bool(found)

    def _left_editing(self) -> bool:
        """这一批没有正在录的单时，画面在不在编辑中；坏了的照原来的路关，读不准的当在编辑中、不关。"""
        try:
            return self.engine.left_editing()
        except Crash:
            return False
        except Exception as error:  # noqa: BLE001 — 同上
            log.warning("operator recover · batch=%s · the screen could not be read: %s", self.state.id, str(error)[:200])
            return True

    def finish(self) -> None:
        """批次最后一张录完（或停止）：正常退出 Express、清过期截图。Express 留着等人答框（``held``）时不退出。"""
        self._close()
        self._tidy()
        if self.state.status not in (K.BATCH_STOPPED,):
            self._set(status=K.BATCH_FINISHED, reason="", current="", finished=self.clock())

    def _tidy(self) -> None:
        try:
            self.housekeeping()
        except Exception:  # noqa: BLE001 — 清理失败不影响录单，下次再清
            pass

    def _close(self) -> None:
        """正常退出 Express——代录里**唯一**关 Express 的地方（批次收尾、闲置退出、建主档前退出、断网恢复后重开都经这里；
        ``tests/test_operator_clean_exit.py`` 守着别处不直接关）。关之前单据窗口不许停在编辑中：还在编辑就先按放弃收；
        收不干净（认不出的框挡着、取消不掉）就不关，Express 原样留给人（``held``），关了就是一张半截单（11-24 测试机2 RR0000309）。"""
        if self._given_up():   # 有人把它换到别的公司在用（D-252）：不看编辑没编辑、不按取消、不退出，只放手
            self.session.close()
            return
        if self.state.held:  # 存档停在人要答的框上：退出 Express 就把单断在半截（11-13 IV0000045），留给人
            self.engine.form_open = None
            return
        if not self._leave_clean():
            self.engine.form_open = None
            return
        look = getattr(self.engine, "users_form_open", None)
        if hasattr(self.session, "pid") and not (self.session.pid or getattr(getattr(self.session, "desk", None), "pid", None)):
            look = None   # 这一批从没开过 Express（开工前核对就退回了）：看到的会是用户自己开的那个
        if look is not None:   # 以这一刻为准：压在后面的、后来录的也不能丢；人已经处理完的不再留
            users = look()
            if users is None:   # 这一刻读不出来：不退出，也不当成人的；空闲时再看
                self.state.held = str((getattr(self.engine, "rec", None) or {}).get("doc_id") or "?")
                self.engine.form_open = None
                self._set()
                return
            self.engine.user_form_kept = users
            self.engine._tell()
        if self._kept_open and not getattr(self.engine, "user_form_kept", False):   # 上次为人的单留着的，他已经处理完
            self._kept_open = self.session.leave_open = False
        if getattr(self.engine, "user_form_kept", False):
            self._kept_open = True
            self._left_pid = getattr(self.session, "pid", None) or self._left_pid   # 放过手的再收一次尾，进程号已经清了
            self.session.leave_open = True  # 后面还压着用户没存的半张单：退出 Express 就会丢掉它，留着、只放手
        try:
            self.session.close()
        except Exception:  # noqa: BLE001 — 退不掉不掩盖批次结果；Express 留着，下次开录前会核对公司
            pass
        # 退出过 Express：这一批再有单来（作答、重试、整批继续）先重开、核公司，单据窗口也从菜单重开
        self._reopen = bool(self.state.started)
        self.engine.form_open = None

    def _given_up(self) -> bool:
        """这个 Express 被人换到别的公司在用了：收尾、断线恢复、重启收拾动手之前都先核一次。"""
        check = getattr(self.session, "taken_over", None)
        if not (check() if check is not None else getattr(self.session, "hands_off", False)):
            return False
        self.engine.given_up, self.engine.form_open = True, None
        return True

    def _leave_clean(self) -> bool:
        """关 Express 前看单据窗口：不在编辑中（或 Express 已经没了）回真；在编辑中先按放弃收（引擎同一个 ``abandon``），
        收干净了回真；收不干净记 ``held``（落盘，留给人），回假。"""
        unsaved = getattr(self.engine, "unsaved_open", None)
        behind = getattr(self.engine, "mine_behind", lambda: False)
        getattr(self.engine, "wait_stored", lambda: None)()
        if unsaved is None or not unsaved() and not behind():
            self.engine.mine = False
            return True
        if not getattr(self.engine, "mine", True) and not getattr(self.engine, "_hands_off", False):   # 自己的都已存好、收干净：编辑中的是人后来录的，不取消，也不退出
            try:
                users = self.engine._front_users()
            except Crash:
                users = False
            except Exception:  # noqa: BLE001 — 读不出来：不冒险退出，也不当成人的；记着，空闲时再看（``still_held`` 放手后重新收尾）
                self.state.held = str((getattr(self.engine, "rec", None) or {}).get("doc_id") or "?")
                self._set()
                return False
            if users:
                self.engine._users_form()
            return True
        try:
            whose = "mine" if getattr(self.engine, "_hands_off", False) else self._whose()
        except Crash:   # 看的时候坏了、没了：没有可收的，照坏了的路关掉重开（同 ``unsaved_open``）
            self.engine.mine, whose = False, "users"
        if whose == "users":
            return True
        doc = self.state.doc(self.state.current) if self.state.current else None
        if doc is None:  # 停下时那张已经收过尾：找最近一张没录成的（引擎上次录的就是它）
            last = str((getattr(self.engine, "rec", None) or {}).get("doc_id") or "")
            doc = self.state.doc(last) if last else None
            if doc is not None and doc.status == K.SAVED:
                doc = None  # 那张已存好：开着的不是它（探路留下的空单等），不把存好的单记成留着
        voided = self.engine.settle_open() if whose != "unknown" else None
        if whose == "unknown":
            self.engine.rec["held"] = True
        if doc is not None:
            doc.voided += list(voided or [])
            refused = (getattr(self.engine, "rec", None) or {}).get("void_refused")
            if refused and refused not in doc.placeholders:
                doc.placeholders.append(refused)
        if not (getattr(self.engine, "rec", None) or {}).get("held") and not unsaved() and not behind():
            self._set()
            return True
        held = doc.doc_id if doc is not None else "?"
        if doc is not None and doc.status != K.SAVED:
            doc.status, doc.reason, doc.held, doc.recheck = K.WAITING, LEFT_OPEN, True, True
        self.state.held = held
        log.warning("operator close · batch=%s · doc=%s · a document is still open in Express, left for a person",
                    self.state.id, held)
        self._set()
        return False

    def _probe(self) -> None:
        if not self.probe:
            return
        for doc_type in dict.fromkeys(d.doc_type for d in self.state.docs if d.status == K.PENDING):
            self._hint(next(d for d in self.state.docs if d.doc_type == doc_type and d.status == K.PENDING))
            try:
                result = self.probe(doc_type)
            except NeedHuman as e:
                if e.reason not in ("menu_choice", LEFT_OPEN):
                    raise
                continue  # 人的单挡着：同下，录到那一张时停； 子菜单定不下来：不探，录到每一张时各按自己的选择开（定不下来那张停 menu_choice）
            self._finish_own_first()
            if result is not None and not result.get("ok", True):
                for d in self.state.docs:
                    if d.doc_type == doc_type and d.status == K.PENDING:
                        d.status, d.reason, d.detail = K.WAITING, "recipe_mismatch", ",".join(result.get("missing", []))
                self._set()

    def _loop(self) -> None:
        s = self.state
        for d in s.docs:
            if d.status in K.DONE_STATES or d.status == K.WAITING:
                continue
            if self._stop.is_set():
                self._set(status=K.BATCH_STOPPED, reason="", current="")
                return
            if self._pause.is_set():
                self._set(status=K.BATCH_PAUSED, reason="", current="")
                while self._pause.is_set() and not self._stop.is_set():
                    self.sleep(1)
                if self._stop.is_set():
                    self._set(status=K.BATCH_STOPPED, reason="")
                    return
                self._set(status=K.BATCH_RUNNING, reason="")
            if d.doc_id in self._skip and d.status == K.PENDING:
                d.status = K.SKIPPED
                self._set()
                continue
            if not self._one(d):
                return
            if s.held:  # 留着等人答框：剩下的单先不录（等账套），人处理完再交
                self._set(status=K.BATCH_READY, reason="account_busy", current="")
                return
        self._set(status=K.BATCH_FINISHED, reason="", current="", finished=self.clock())

    def _unpaid(self, d: DocState, draft, found: Dict) -> str:
        """上次存成了付现金、只差付款方式的那张单号：这种单真机走通了「按单号找回补完」（配方 ``payment_page.resume``）、是本批次开录后新出现的，
        才自己补；别的回空，照旧带单号交人。"""
        docnum = payment.cash_docnum(found)
        page = getattr(getattr(self.engine, "recipe", None), "payment_page", None) or {}
        return docnum if docnum and draft.doc_type in page.get("resume", ()) and d.crashes < 2 and self.may_void(docnum) else ""

    def _left(self, d: DocState, found: Dict) -> None:
        """账套里留着这张的半截单：带单号交人。崩溃留下的空单头照旧 placeholder_left；保存途中停下的半截单 partial_saved（带缺什么）。"""
        partial = (found.get("partial") or [{}])[-1]
        d.reason = payment.LEFT if partial.get("cash") else "placeholder_left" if d.crashes else "partial_saved"
        d.status, d.detail = K.WAITING, ",".join(found["placeholders"])
        d.partial = dict((found.get("partial") or [{}])[-1]) if found.get("partial") else {}
        d.recheck = True
        self._set(current="")

    def _not_opened(self, d: DocState, found: Dict, rec: Dict) -> bool:
        """要作废时单据窗口没开成：那张空单照旧带单号，原因照正常录单说（菜单要人选、业务选择框、授权、预算……），该停整批的停。"""
        self._left(d, found)
        if rec.get("reason") and not rec.get("stop_batch"):   # 工具层报错那一类没有人能选的，仍说「未存完」
            d.reason, d.detail = rec["reason"], str(rec.get("detail") or "")[:K.DETAIL_MAX]
            d.menu_options, d.dialog = list(rec.get("menu_options") or []), dict(rec.get("dialog") or {})
            d.interrupt = dict(rec.get("interrupt") or {})
        self._set()
        if d.reason in K.BATCH_STOPPERS or rec.get("stop_batch"):   # 同正常录单：后面的单不一张张撞上去
            self._set(status=K.BATCH_STOPPED, reason=str(rec.get("reason") or d.reason))
            return False
        return True

    def _hold(self, seconds: float) -> None:
        """等账套（开录前数行数）：一秒一段，点了停止当场抛 ``Stopped``，不等满。"""
        while seconds > 0:
            if self._stop.is_set():
                raise Stopped()
            self.sleep(min(1.0, seconds))
            seconds -= 1.0

    def _counted(self, d: DocState, draft=None) -> Dict:
        """开录前的行数（D-265）。要等的时候这张就算「正在录」（``current``）：这时点停止由这里收（:meth:`stop_now` 看见有单在录就不动它），
        不会一边说停了、一边接着录。数不到抛 ``Busy``，点了停止抛 ``Stopped``，都还一个字没录。"""
        self._set(current=d.doc_id)
        try:
            counts = B.opening_counts(self.book, draft, sleep=self._hold)
        except Exception:
            self._set(current="")
            raise
        return counts

    def _stopped_before_entry(self, d: DocState) -> bool:
        """这张还没开始录、停止已经点了：没录过的记停止跳过；录到一半再交的不动状态，由调用方 ``park``。"""
        if not self._stop.is_set():
            return False
        if d.status == K.PENDING:
            d.status, d.reason = K.SKIPPED, STOPPED
        self._set(status=K.BATCH_STOPPED, reason="", current="")
        return True

    def _one(self, d: DocState) -> bool:
        """录一张（含崩溃后的重开续录）。回 False 表示整批要停。"""
        draft = self.draft_type(**d.draft)
        void_tries = 0   # 这一次交来作废途中断了几回（不落盘：人再点一次就重新算）
        there = self._still_there(d, draft)
        if there:
            self._left(d, {"docnum": "", "placeholders": [there], "partial": [{"docnum": there, "missing": []}]})
            return True
        while True:
            unpaid = ""
            if d.status == K.ENTERING:
                try:
                    found = self._in_book(d, draft)
                except B.Uncounted as error:   # 上次开录前没记下要核的表：弄不清录没录过，交人核对，不重录
                    d.status, d.reason, d.detail, d.recheck = K.WAITING, "readback_mismatch", str(error)[:K.DETAIL_MAX], True
                    self._set(current="")
                    return True
                if found["docnum"]:
                    d.status, d.docnum = K.SAVED, found["docnum"]
                    d.reports.append({"reason": "express_restarted"})
                    self._set()
                    return True
                found = self._after_void(d, draft, found)
                if found["placeholders"] and void_tries < 2:
                    try:
                        found = self._void_empty(d, draft, found)
                    except Stopped:   # 人点了停止：这张记半截单交人，整批照停止收；自己弹的框没收掉就不关 Express
                        if self.engine.rec.get("held"):
                            d.held, self.state.held = True, d.doc_id
                        self._left(d, found)
                        self._set(status=K.BATCH_STOPPED, reason="", current="")
                        return False
                    except Crash:   # 作废途中服务器断了：同录单途中，等恢复、重开 Express，再从读账套判断起
                        void_tries += 1
                        self.unread = d.doc_id
                        if not self._recover_crash():
                            return False
                        continue
                    if found["docnum"]:   # 就在这会儿被人接着录完、存好了
                        d.status, d.docnum = K.SAVED, found["docnum"]
                        self._set(current="")
                        return True
                    if self._unopened and found["placeholders"]:
                        return self._not_opened(d, found, self._unopened)
                    if self._stop.is_set() and not found["placeholders"] and not d.held:   # 作废途中点了停止：作废算数，不接着录
                        d.status, d.reason, d.detail, d.recheck = K.SKIPPED, STOPPED, "", True
                        self._set(status=K.BATCH_STOPPED, reason="", current="")
                        return False
                unpaid = self._unpaid(d, draft, found)
                if found["placeholders"] and not unpaid:
                    self._left(d, found)
                    return True
                if d.held and self.state.held == d.doc_id:   # 作废成了，但 Express 上还挡着框：不在上面录，留给人；再交来先读账套
                    d.status, d.reason, d.detail, d.recheck = K.WAITING, LEFT_OPEN, "", True
                    self._set(current="")
                    if self._stop.is_set():
                        self._set(status=K.BATCH_STOPPED, reason="")
                        return False
                    return True
                if d.crashes >= 2:
                    d.status, d.reason = K.WAITING, "crash_repeated"
                    self._set(current="")
                    return True
            if not unpaid:
                self._clear_left_bank_lines(d, draft)
                # 先数完再标「正在录」：数不到抛 ``Busy``，这张原样放回（没录过的还是没录过）
                try:
                    before = self.before(draft) if self.before else self._counted(d, draft)
                except Stopped:
                    before = None
                if self._stopped_before_entry(d):
                    return False
                d.status, d.counts_before = K.ENTERING, before
                if getattr(draft, "void_empty", "") and not self._past_void(d, draft):
                    d.issues.append({"kind": PAST_VOID, "docnum": draft.void_empty})   # 空单已经了结，从头录了
            elif self._stopped_before_entry(d):
                return False
            self._set(current=d.doc_id)
            # 开 Express、探路、读开录前行数这十几秒里点的停止、跳过：一格都还没录，这张不录（B6，12-29 真机）；停过又继续的那张也一样，再交来先读账套。
            # 先标「正在录」再看：点停止那一头是先记停止再看有没有单在录（:meth:`stop_now`），两头总有一头看得见
            stopped = self._stop.is_set()
            if stopped or d.doc_id in self._skip:
                d.status, d.reason, d.recheck = K.SKIPPED, STOPPED if stopped else "", True
                self._set(current="", **({"status": K.BATCH_STOPPED, "reason": ""} if stopped else {}))
                return not stopped
            try:
                rec = self.engine.run(draft) if self.before else self.engine.run(draft, unpaid=unpaid, since=d.counts_before)
            except Stopped:
                self._set(status=K.BATCH_STOPPED, reason="", current="")
                return False
            except Exception as e:  # noqa: BLE001 — 引擎没接住的意外（认不出的框留在 Express 上、菜单命令被禁用）
                # 这张如实记「未完成」（原因 + 原文），不留「正在录」；Express 上留着认不出的东西不乱点，整批停下等人，
                # 后面的单不再一张张撞上去（11-01 录制机：一张出意外后其余每张都报「命令被禁用」、页面一直「进行中」）
                d.status, d.reason, d.detail = K.WAITING, "unknown_screen", f"{type(e).__name__}: {e}"[:K.DETAIL_MAX]
                d.recheck = True  # 出意外前可能已存好：再交来先读账套
                self.engine.form_open = None
                self._set(status=K.BATCH_STOPPED, reason="unknown_screen", current="")
                return False
            if getattr(self.engine, "given_up", False) and rec["outcome"] not in ("saved", STOPPED):
                rec.update(outcome="need_human", reason="company_mismatch", held=False)
            d.seconds = round(d.seconds + rec.get("seconds", 0.0), 1)
            d.reports += rec.get("reports", [])
            # 内部记录（不进回执、不进界面）：等锁 / Express 无响应等了多久、怎么结束的（12-04 706：等锁秒数原来不落盘，
            # 从批次文件判断不了那次有没有正常等过）
            d.issues += rec.get("issues", [])
            d.voided += rec.get("voided", [])
            d.placeholders += rec.get("placeholders", [])
            if rec.get("recheck"):  # 保存键按下之后出的事：再交来时先读账套判断存没存，不从头重录（11-12）
                d.recheck = True
            d.partial = dict(rec.get("partial") or {})
            d.dialog = dict(rec.get("dialog") or {})
            d.interrupt = dict(rec.get("interrupt") or {})
            if rec.get("held"):  # Express 原样留着等人答框：收尾不退出，这本账套的别的单等着
                d.held, self.state.held = True, d.doc_id
            readback = rec.get("readback") or {}
            d.readback_ok = readback.get("ok") if readback else None
            outcome = rec["outcome"]
            if outcome == "crash":
                d.crashes += 1
                self._set()
                self.unread = d.doc_id
                if not self._recover_crash():
                    return False
                continue  # 还是「正在录」：回到循环开头先读账套判断
            if outcome == "saved":
                d.status, d.docnum, d.reason = K.SAVED, rec["docnum"], ""
            elif outcome == STOPPED:
                # 人点了停止：引擎已按放弃收拾好这张（作废两道闸照旧）。记停止跳过；再交来先读账套、确认没写成才从头录
                d.status, d.reason, d.detail, d.recheck = K.SKIPPED, STOPPED, "", True
                if rec.get("void_refused") and rec["void_refused"] not in d.placeholders:
                    d.placeholders.append(rec["void_refused"])
                self._set(status=K.BATCH_STOPPED, reason="", current="")
                return False
            else:
                d.status, d.reason, d.detail = K.WAITING, rec.get("reason") or "unknown_screen", rec.get("detail", "")
                d.docnum = rec.get("docnum", "")
                d.menu_options = list(rec.get("menu_options") or [])
                d.evidence = str(rec.get("evidence") or "")
                if rec.get("void_refused") and rec["void_refused"] not in d.placeholders:  # 放弃时作废闸没过：那张半截单留着，交给人处理
                    d.placeholders.append(rec["void_refused"])
            self._set(current="")
            if rec.get("stop_batch"):  # 工具层报错、没接住的异常（引擎已收拾好这张）：整批停下等人，后面的单不一张张撞上去
                self._set(status=K.BATCH_STOPPED, reason=d.reason)
                return False
            if d.reason in K.BATCH_STOPPERS:
                self._set(status=K.BATCH_STOPPED, reason=d.reason)
                return False
            return True

    def _recover_crash(self) -> bool:
        """服务器连不上：先别点，每 ``net_poll_s`` 只读探一次，恢复了就重开 Express；超时整批停。"""
        self._set(status=K.BATCH_PAUSED, reason="network_wait")
        waited = 0.0
        while not self.reachable():
            if self._stop.is_set() or waited >= self.net_wait_s:
                self._set(status=K.BATCH_STOPPED, reason="" if self._stop.is_set() else "network_down")
                return False
            self.sleep(self.net_poll_s)
            waited += self.net_poll_s
        if self._given_up():   # 等着的时候有人把它换到别的公司在用：不收、不关，整批停；再交来另开一个，先读账套
            self._set(status=K.BATCH_STOPPED, reason="company_mismatch")
            return False
        if not self._leave_clean():  # 恢复了：关 Express 重开前先收掉编辑中的那张，收不干净就留给人
            self._set(status=K.BATCH_STOPPED, reason=LEFT_OPEN)
            return False
        self._close()
        self._fresh = True   # 为人的单没退出的那个还弹着读写错的框：不接着用，另开
        try:
            self._open()
            self._reopen = False  # 这里已经重开、核过公司
        except NeedHuman as e:
            self._set(status=K.BATCH_STOPPED, reason=e.reason)
            return False
        self._set(status=K.BATCH_RUNNING, reason="")
        return True


PREPARE_DROPS = 3   # 开 Express / 探路时断线后恢复、又断，最多接着试这么多次；再断按没接住的意外停下


@contextmanager
def no_lock(_account_dir: str):
    yield
