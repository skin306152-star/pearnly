# -*- coding: utf-8 -*-
"""开 Express、自动登录、确认开的是这家公司的这本账套、录完正常退出（占一个授权名额，录完即释放）。

- 只启动配置里的服务器版 Express 程序（``express_exe``，与直写同一组授权）；
- 登录：配方里的登录窗口样子核过（``login.verified``）才自动填；没核过、或这台电脑还没授权登录 → 必须人工
  （login_missing，请人先在 CC 里授权登录 / 自己打开 Express）；自动登录只试一次，失败就停（login_failed，防锁账号）；
- 程序：配置里的程序文件不在时按 ``program.find_program`` 重找一次，找不到 → program_missing（整批停，不是登录问题）；
- 公司核对：Express 开着这本账套时独占着它的 ISRUN（``account_lock.is_account_busy``，和直写判断「Express 开着账套」同一条），
  再加上 Express 窗口文字里能找到公司名就更稳；对不上整批停（company_mismatch），不在别的公司里录；
- 退出：给主窗口发 WM_CLOSE（试点收尾实测正常退出），等窗口没了。
"""
from __future__ import annotations

import ntpath
import os
import re
import subprocess
import threading
import time
from pathlib import Path, PureWindowsPath
from typing import Callable, Dict, Iterable, Optional, Tuple

from ..logger import get_logger
from . import credentials
from .engine import NeedHuman
from .program import has_registry as _has_registry
from .recipe import Recipe

log = get_logger(__name__)


def _terminate(pid: int) -> bool:
    from .program import terminate_express

    return terminate_express(pid)


def _alive(pid: int) -> bool:
    from .host import express_alive

    return express_alive(pid)


def _busy(account_dir) -> bool:
    from ..account_lock import is_account_busy

    return is_account_busy(account_dir)


OPEN_SECONDS = 90  # 开到这家公司的总时限（启动、登录、选公司、工作日期框）
# 状态栏读不到字、停在主窗、占用一直查不到（没开着任何账套目录）满这么多秒：不再干等，把核公司推迟到单据窗口打开之后
# （``Session.confirm_company``）。12-22 真机：云端这版 Express 停在主窗时一个表文件都不开（本机那版进公司约 10 秒后开着 23 个），
# 主窗上按占用核永远是 none。启动时主框架先于登录窗出来约 1 秒，不会被当成这种情况。
DEFER_SECONDS = 12
GLANCE_SECONDS = 4    # 本地状态栏一时读不到字，等它变回来的时限
CONFIRM_SECONDS = 20  # 单据窗口打开后等占用出现的时限（云端查一次约 6 秒）
# 读不到字的状态栏控件类名前缀（云端 Express 主窗，12-01 真机）：遇到它核公司改用进程占用（``Session.company_ok``）
UNREADABLE_STATUS = "BCGPStatusBar"
# 状态栏：「公司名 (账套路径) by 用户」（10-26 实机，69EXP 服务器版）
# 状态栏「公司名 (账套路径) by 用户」：账套路径取**最后一对**括号（路径里没有括号）。公司名本身常带括号（「…(ไทยแลนด์) จำกัด」
# 「…(ประเทศไทย)…」），以前取第一对，把公司名里的括号当成路径，这类公司整批停在 company_mismatch（11-18 实机）
_STATUS = re.compile(r"^(.+)\s*\(([^()]+)\)\s*by\s+\S.*$")


def _plain(text) -> str:
    return " ".join(str(text or "").replace("\xa0", " ").split())


def _bare(name: str) -> str:
    """COMPNAM 去掉公司列表排序用的前缀（「9.บริษัท Pearnly จำกัด」→「บริษัท Pearnly จำกัด」）。"""
    return re.sub(r"^\s*[0-9A-Za-z]{1,3}\.\s*", "", str(name or ""))


def _norm_path(path) -> str:
    text = str(path or "").replace("/", "\\").strip()
    return (text[:1] + re.sub(r"\\{2,}", r"\\", text[1:])).rstrip("\\").strip().upper()   # 中间多打的斜杠不算；开头两个是网络路径


def _share_path(path: str) -> str:
    from ..device_facts import share_path

    return share_path(path)


def _file_uid(path: str) -> str:
    from ..device_facts import file_uid

    return file_uid(path)


def same_book(a, b, *, share: Optional[Callable[[str], str]] = None, uid: Optional[Callable[[str], str]] = None) -> bool:
    """两个写法是不是同一本账套目录，认不准一律当不是（「只写对话选中的账套」，认错宁可停下请人选）：

    1. 字面相同；
    2. 换成网络路径后相同（映射盘按本机的映射换算，10-29 实机：P:\\69EXP\\TEST 与 \\\\bookserver\\ACCOUNT\\69EXP\\test）；
    3. 同一台服务器的两个共享名指着同一个目录（11-16 验收：\\\\bookserver\\d$\\ACCOUNT\\69EXP\\TEST2 与 P: 映射的
       \\\\bookserver\\ACCOUNT\\69EXP\\TEST2，网络路径对不上）：两边的目录文件号（卷序列号 + 文件号，`device_facts.file_uid`）
       **都取得到且相同**、并且最后一级文件夹名也相同才认。复制出来的账套是另一个目录、文件号不同；克隆盘会带着相同的文件号，
       文件夹名不同就不认；取不到文件号（NAS、部分服务器回 0）不用它。只对文件夹名相同的那一对取文件号（一般一两次）。"""
    share, uid = share or _share_path, uid or _file_uid
    if _norm_path(a) == _norm_path(b):
        return True
    unc_a, unc_b = (_norm_path(share(str(x or ""))) for x in (a, b))
    if unc_a and unc_a == unc_b:
        return True
    name_a, name_b = (PureWindowsPath(_norm_path(x)).name.casefold() for x in (a, b))
    if not name_a or name_a != name_b:
        return False
    uid_a, uid_b = uid(str(a or "")), uid(str(b or ""))
    return bool(uid_a) and uid_a == uid_b


def another_book(a, b, *, share: Optional[Callable[[str], str]] = None, uid: Optional[Callable[[str], str]] = None) -> bool:
    """断定得了是两本账套（:func:`same_book` 认不出相同，只说明「不敢说是同一本」）：文件夹名不同；同一个盘、同一个共享下路径不同
    （P:\\69EXP\\TEST 与 P:\\70EXP\\TEST，换成网络路径后也这样比）；两边文件号都取得到、又不同。断网时盘符与共享名混着写的断定不了。"""
    share, uid = share or _share_path, uid or _file_uid
    if not a or not b or same_book(a, b, share=share, uid=uid):
        return False
    left, right = _norm_path(a), _norm_path(b)
    if PureWindowsPath(left).name.casefold() != PureWindowsPath(right).name.casefold():
        return True
    for one, two in ((left, right), (_norm_path(share(str(a))) or left, _norm_path(share(str(b))) or right)):
        if ntpath.splitdrive(one)[0].casefold() == ntpath.splitdrive(two)[0].casefold():
            return True
    one, two = uid(str(a)), uid(str(b))
    return bool(one and two) and one != two


class Session:
    def __init__(self, desk, recipe: Recipe, *, express_exe: str, account_dir: str, company_name: str,
                 credential_target: str, account_open: Callable[[str], bool] = _busy,
                 launch: Optional[Callable[[str], None]] = None, sleep: Callable[[float], None] = time.sleep,
                 registry: Optional[Callable[[], Tuple[int, str]]] = None,
                 on_claim: Callable[[int], None] = lambda _pid: None, on_gone: Callable[[int], None] = lambda _pid: None,
                 share: Optional[Callable[[str], str]] = None, own_pids: Callable[[], Iterable[int]] = lambda: (),
                 uid: Optional[Callable[[str], str]] = None, ensure_login: Optional[Callable[[], object]] = None,
                 relocate: Optional[Callable[[], str]] = None, express_root: str = "",
                 terminate: Optional[Callable[[int], bool]] = None, alive: Optional[Callable[[int], bool]] = None):
        self.desk, self.recipe = desk, recipe
        self.share = share or _share_path
        self._uids: Dict[str, str] = {}
        self._read_uid = uid or _file_uid
        self.registry = registry or self._registry_target
        self.picked: Dict = {}
        self.express_exe, self.account_dir, self.company_name = express_exe, account_dir, company_name
        self.credential_target = credential_target
        self.account_open = account_open
        self.launch = launch or self._launch
        self.sleep = sleep
        self.opened_by_us = False
        self.leave_open = False  # 停在公司列表请人选：收尾不退出 Express
        self.pid: Optional[int] = None
        self.attached = False  # 开录前核对过公司、接管了 Express：录完才由我们退出
        self.odd_path = ""
        self.hands_off = False  # 有人把它换到了别的公司：整个不碰（:meth:`_someone_changed_it`）
        # 宿主在本机记下「代录开 / 接管的 Express」（进程号），正常退出后删掉；CC 重启后据此认出上次留下的（host.recover_orphans）
        self.on_claim, self.on_gone = on_claim, on_gone
        # CC 自己启动过的 Express 进程号（宿主本机记下的）：只认这些，人自己开的 Express 一律不碰（主会话 10-30）
        self.own_pids = own_pids
        # 云端模式：本机凭据管理器里没有 Express 登录时先经隧道向桥要（cloud_link.cloud_side.ensure_express_login）；本地为 None
        self.ensure_login = ensure_login
        # 程序文件不在了（装到别处、云端推断的路径不对）时重找一次（``host.express_program``：同一套查找，找到写回成员配置）
        self.relocate = relocate
        # 这张单的数据根（年度文件夹）：公司登记表先看程序所在文件夹，那里没有再看这里（云端程序不在数据目录里）
        self.express_root = express_root
        # 本批的工作日期（公历 ISO，批次在开 Express 前给）：Express 默认填本机今天，不在这本账套期间里会弹 Message#.70 / #.71，
        # 这时按掉提示、把工作日期改成这一天再确定（12-01 云端旧年度账套）。没给就不改
        self.work_day = ""
        # CC 自己起的 Express 始终没出认得出的窗口（启动失败、收尾时窗口没了进程还在）：结束这个进程，不留残留（12-01 云端留下两个）
        self.terminate = terminate or _terminate
        self.alive = alive or _alive
        # 状态栏读不到字时按进程占用核公司的结论（``company_ok``）与查询出错的原因（只给日志 / 停下说明）
        self.holder_verdict = ""
        # 核公司推迟到单据窗口打开之后（见 DEFER_SECONDS）：为真时一个字都不许写，引擎开了单据窗口先调 ``confirm_company``
        self.company_deferred = False
        self.holder_error = ""
        self._holders_said = ""  # 上一次记进日志的占用结论（变了才再记）

    def _launch(self, exe: str) -> int:
        return subprocess.Popen([exe], cwd=self.workdir(exe)).pid  # noqa: S603 — 只启动配置里的 Express 程序

    def workdir(self, exe: str) -> str:
        """启动 Express 的「起始位置」：程序所在文件夹（本地服务器版程序就在年度文件夹里，原来的取法）；程序文件夹里没有公司登记表、
        这张单的数据根里有时用数据根（云端程序装在别处，12-01；与快捷方式「起始位置」指向数据目录的装法一致）。"""
        return self._list_home(os.path.dirname(exe))[0]

    def _list_home(self, home: str) -> Tuple[str, int, str]:
        """公司列表用哪个文件夹的登记表：(起始位置, 这本账套的行号, 显示名)；没登记行号回 0 = 请人选。

        Express 显示的公司列表是程序所在文件夹的那份登记表，不跟起始位置走（12-22 本机实测：起始位置设成数据根，列的仍是程序文件夹
        那份；两份差一行，按数据根的行号点开了另一家，被核公司拦下）。所以：

        1. 程序所在文件夹有登记表：行号只认它，那里没登记这本就在动列表之前停下请人选；起始位置是程序文件夹；
        2. 程序文件夹里没有登记表（云端程序装在别处，12-01）：起始位置与行号用这张单的数据根。
        按行号选完照旧逐字核对公司与账套路径（:meth:`company_ok`），对不上停下、不写。"""
        root = str(self.express_root or "")
        if _has_registry(home):
            return (home, *self._row_in(home))
        folder = root or home
        row, name = self._row_in(folder) if folder else (0, "")
        return (root if root and _has_registry(root) else home), row, name

    def _row_in(self, folder: str) -> Tuple[int, str]:
        """这本账套在这个文件夹的公司登记表里的行号与显示名（表按 COMPNAM 升序，行号 = CC 的 account_set_row）；读不到、没登记回 (0, "")。"""
        from ..account_probe import probe_account_sets

        try:
            sets = probe_account_sets(folder, include_details=False)
        except Exception:  # noqa: BLE001 — 读不到登记表：当没登记
            return 0, ""
        for item in sets:
            if self.same_place(item.path, self.account_dir):
                return int(item.row or 0), str(item.name or "")
        return 0, ""

    def _windows(self):
        if self.pid is None and hasattr(self.desk, "instances"):
            return []  # 还没绑定 CC 自己的 Express：这台电脑上开着的都是人的，当作没开（另开自己的）
        return self.desk.act([{"do": "windows"}], windows=False)["results"][0].get("windows", [])

    def _main(self) -> Optional[Dict]:
        mains = [w for w in self._windows() if not w.get("owned")]
        return max(mains, key=lambda w: (w["rect"][2] - w["rect"][0]) * (w["rect"][3] - w["rect"][1]), default=None)

    def seen_text(self) -> str:
        main = self._main()
        return " ".join([main.get("title", "")] + main.get("texts", [])) if main else ""

    def program_ok(self) -> bool:
        """开着的这个 Express 是不是配置里那套程序（同一个年度文件夹）：登录、选公司之前先核，对不上一个键都不按（10-29 实机：
        桌面上另一套 70EXP 的 Express 开着，公司列表是那套的，按这套登记表的行号选会进错账套）。没配置程序、窗口没带程序路径时
        不在这里拦，进公司后照样由 :meth:`company_ok` 逐字核对状态栏。"""
        want = _norm_path(PureWindowsPath(self.express_exe).parent.name) if self.express_exe else ""
        if not want:
            return True
        seen = {_norm_path(PureWindowsPath(w["exe"]).parent.name) for w in self._windows() if w.get("exe")}
        return not seen or seen == {want}

    def company_ok(self) -> bool:
        """进的是不是这家公司的这本账套：只认 Express 状态栏「公司名 (账套路径) by 用户」（10-26 实机），公司名与账套路径逐字核对
        （主会话 10-27：对不上立刻退出、一个字段都不写）。读不到状态栏、格式认不出都算对不上。

        例外（主会话 12-16）：状态栏是读不到字的那种控件（云端 Express 的 BCGPStatusBar）时，改用进程占用作依据
        （:mod:`book_holders`）：目标账套目录的表文件被 CC 自己起的这个 Express 开着、且它没开着别的账套目录才算对。查到它开着别的
        账套目录记在 ``holder_verdict = other``，调用方据此按开错公司停下。"""
        self.holder_verdict = self.holder_error = ""
        found = _STATUS.match(_plain(self.status_line()))
        if not found:
            if not self.status_line() and self._status_unreadable():
                self.holder_verdict = self._held_by_me()
                return self.holder_verdict == "ok"
            return False
        name, path = found.group(1).strip(), found.group(2).strip()
        if not self.same_place(path, self.account_dir):
            return False
        # 公司列表名去掉排序前缀（「9.」）比；名字本身以「J.P.」这类缩写打头时去前缀会去错，所以原样的也认
        picked = self.picked.get("name", "")
        names = {_plain(n) for n in (self.company_name, _bare(picked), picked) if _plain(n)}
        return not names or _plain(name) in names

    def _status_unreadable(self) -> bool:
        """主窗的状态栏是读不到字的那种控件：BCGPStatusBar（云端 Express，12-01 三种读法都读不到）。本地 Express 的状态栏是
        通用控件 msctls_statusbar32，照旧读字核对。"""
        main = self._main()
        kids = main.get("kids", []) if main else []
        return any(str(kid[0] if isinstance(kid, (list, tuple)) and kid else "").startswith(UNREADABLE_STATUS) for kid in kids)

    def _held_by_me(self) -> str:
        """``ok`` / ``other`` / ``none``（:func:`book_holders.verdict`）；查询出错、超时当 ``none``（不满足）。"""
        from . import book_holders

        if self.pid is None or not self.account_dir:
            return book_holders.NONE
        program_dir = os.path.dirname(self.express_exe) if self.express_exe else ""
        dirs = [self.account_dir, *book_holders.other_books(self.account_dir, program_dir)]
        began = time.monotonic()
        reply = self.desk.act([{"do": "book_holders", "dirs": dirs}], windows=False)
        result = (reply.get("results") or [{}])[0] if isinstance(reply, dict) else {}
        if not result.get("ok", True) or not isinstance(result.get("holders"), dict):
            self.holder_error = str(result.get("error") or "no reply")[:200]
            self._note_holders(f"error={self.holder_error!r}", dirs, began)
            return book_holders.NONE
        verdict = book_holders.verdict(self.pid, result["holders"], self.account_dir)
        held = " ".join(f"{PureWindowsPath(str(path)).name}={list(pids)}" for path, pids in result["holders"].items() if pids)
        self._note_holders(f"verdict={verdict} · held=[{held}]", dirs, began)
        return verdict

    def _note_holders(self, said: str, dirs, began: float) -> None:
        """按进程占用核公司的每次结论记一行（只在结论变了时记，等待中每 2 秒查一次）：云端真机上这一步只能靠日志定因——
        Express 进程号、比了几个目录、目标目录有几个表文件、哪些目录被谁开着、查询用了几秒。只记目录名与进程号。"""
        try:
            tables = sum(1 for name in os.listdir(self.account_dir) if name.upper().endswith(".DBF"))
        except OSError:
            tables = -1
        line = f"pid={self.pid} · dirs={len(dirs)} · target={PureWindowsPath(str(self.account_dir)).name} · tables={tables} · {said}"
        if line != self._holders_said:
            self._holders_said = line
            log.info(f"operator book holders · {line} · seconds={time.monotonic() - began:.1f}")

    def same_place(self, a: str, b: str) -> bool:
        """两个写法是不是同一个账套目录（:func:`same_book`）：字面、网络路径、同一目录的文件号依次认；文件号一个路径只取一次。"""
        return same_book(a, b, share=self.share, uid=self._uid)

    def _uid(self, path: str) -> str:
        key = _norm_path(path)
        if key not in self._uids:
            self._uids[key] = str(self._read_uid(path) or "")
        return self._uids[key]

    def status_line(self) -> str:
        """主窗口状态栏第一格（windows() 把状态栏的字放在最前面）。"""
        main = self._main()
        texts = main.get("texts", []) if main else []
        return next((t for t in texts if _STATUS.match(_plain(t))), "")

    # ── 开到这家公司：按画面所处的那一步走（登录窗 → 公司列表 → 工作日期框 → 主窗口）───────────────────────
    def stage(self) -> str:
        """现在停在哪一步：none（Express 没开）/ login / company / work_date / main。认法写在配方 ``session`` 里。"""
        windows = self._windows()
        if not windows:
            return "none"
        marks = self.recipe.data.get("session") or {}
        texts = [" ".join([w.get("title", "")] + w.get("texts", [])).replace("&", "") for w in windows]
        # 先认后面的步骤：登录窗正在关、公司列表已经弹出来的那一下两个都在（10-27 实机），这时已经登录过了
        if marks.get("work_date") and any(marks["work_date"] in text for text in texts):
            return "work_date"
        if marks.get("company_list") and any(all(m in text for m in marks["company_list"]) for text in texts) and not self._in_company(windows):
            return "company"
        login = self.recipe.login.get("title_contains")
        if login and any(login in w.get("title", "") for w in windows):
            return "login"
        return "main"

    @staticmethod
    def _in_company(windows) -> bool:
        """已经进了公司、开着单据窗口：主窗口标题带着单据窗口名。录单时选物料、选客户的列表跟公司列表的钮一样（ค้นหา、เรียงใหม่ <Tab>），
        只看钮会当成还停在选公司、什么都没录，按取消就退出 Express，留下半截单（D-286，12-31 真机）。
        不看状态栏：录单时它写的是菜单名，换公司时又还写着原来那家。"""
        return any(not w.get("owned") and "Express Accounting - " in w.get("title", "") for w in windows)

    def _bind_existing(self) -> None:
        """多个代录会话并行（§15.1）：还没绑定进程时，从 CC 自己启动过、还开着的 Express 里认出这本账套的那一个（状态栏写着
        账套路径）绑定它；别的会话已经绑定的不认。人自己开的 Express（同一账套也一样）一律不认、不接管（主会话 10-30）：
        认不出就不绑，下面按「没开」启动 CC 自己的。"""
        if not hasattr(self.desk, "instances") or getattr(self.desk, "pid", None):
            return
        own = {int(pid) for pid in self.own_pids()}
        folder = str(self.account_dir).rstrip("\\/").upper()
        free = [w for w in self.desk.instances() if w["pid"] not in claimed() and int(w["pid"]) in own]
        for w in free:
            text = " ".join([w.get("title", "")] + w.get("texts", [])).replace("\xa0", " ").upper()
            shown = [m.group(2).strip() for m in (_STATUS.match(_plain(x)) for x in w.get("texts", [])[:1]) if m]
            if (folder and re.search(re.escape(folder) + r"(?![^\s()\[\]\"'])", text.replace("/", "\\"))) or any(self.same_place(p, self.account_dir) for p in shown):
                self._claim(w["pid"])
                return

    def _claim(self, pid: int) -> None:
        with _CLAIM_LOCK:
            _CLAIMED.add(int(pid))
        try:
            self.desk.bind(pid)
            self.pid = int(pid)
            self.on_claim(self.pid)
        except Exception:   # 没绑成、没记下，就不算占着，不然直到 CC 重启谁也收拾不了它
            self.pid = int(pid)
            self.release()
            raise

    def release(self) -> None:
        self.attached = False   # 放手以后再开的是另一个，要重新核过才算
        if self.pid is not None:
            with _CLAIM_LOCK:
                _CLAIMED.discard(self.pid)
            self.pid = None

    def ensure_open(self) -> None:
        """把 Express 开到这家公司的这本账套：没开就启动；停在登录窗就自动登录（本人授权过才行）；停在公司列表就选这家
        （配方核过才行，没核过请人选）；工作日期框按「ตกลง」；最后核对公司。开着别的公司 → company_mismatch（不碰）。"""
        self._bind_existing()
        self.company_deferred = False
        idle, idle_since = 0, 0.0  # 停在主窗、占用查不到（没出错）连续等了几秒（按假等待数 / 按真钟，哪个先到算哪个：云端查一次约 6 秒）
        failing_since = 0.0  # 占用查询从什么时候起一直出错（真钟）
        pressed = ""
        filled = ""  # 改过的工作日期（只改一次；改过仍弹「不在期间」就停）
        refused_seen = False
        waited = 0  # 按等过的秒数算时限（测试里 sleep 是假的）；每一步本身的等待在各自方法里
        while waited < OPEN_SECONDS:
            stage = self.stage()
            said = self._period_refused() if stage == "work_date" else ""
            if stage == "main":
                if self.company_ok():
                    self.attached = True
                    return
                if self.holder_verdict == "other":
                    # 状态栏读不到字、改用进程占用核：CC 起的这个 Express 开着别的账套目录 = 开错了公司，立刻停、不写
                    raise self._wrong_company("book files held in another account set")
                if not self.holder_error:
                    failing_since = 0.0
                if self.holder_verdict == "none" and not self.holder_error:
                    idle_since = idle_since or time.monotonic()
                    idle += 1
                    if idle >= DEFER_SECONDS or time.monotonic() - idle_since >= DEFER_SECONDS:
                        # 这版 Express 停在主窗时不开表文件：先不下结论，开了单据窗口、动任何格子之前再核（confirm_company）
                        log.info("operator company check deferred to the document window · no book files held on the main window")
                        self.company_deferred = True
                        self.attached = True
                        return
                    # 占用还没出现不等于开错公司：接着等（12-22 真机：单据窗口标题一有字 ``_starting`` 就为假，占用晚一拍出现时
                    # 被判成开错公司关掉，误杀 3 次）。开着别的账套由上面的 other 判，不在这里判
                    self.sleep(1)
                    waited += 1
                    continue
                idle, idle_since = 0, 0.0
                if self.holder_error:
                    # 占用查询出错、超时：查不出来不等于开错公司（12-27 整批审查 O3），接着查；查一次要好几秒，时限按真钟也算，
                    # 等满照下面报认不出的画面，带上出错原因
                    failing_since = failing_since or time.monotonic()
                    if time.monotonic() - failing_since >= OPEN_SECONDS:
                        break
                    self.sleep(1)
                    waited += 1
                    continue
                if self._starting() or self._main_hung():
                    # 刚启动：主框架先出来、还没有状态栏字，登录窗约 1 秒后才弹（10-27 实机）——不是开着别的公司，接着等。
                    # Express 无响应（12-04 706：锁重试中不处理消息）时状态栏读不了，同样不下「开着别的公司」的结论：接着等，
                    # 等满总时限照下面报认不出的画面
                    self.sleep(1)
                    waited += 1
                    continue
                raise self._wrong_company(self.status_line() or self.seen_text())
            if stage == "none":
                self._start_express()
            elif stage in ("login", "company") and not self.program_ok():
                exe = next((w["exe"] for w in self._windows() if w.get("exe")), "")
                raise NeedHuman("company_mismatch", f"program {exe}"[:300])
            elif stage == "login":
                self._login(self.recipe.login)
            elif stage == "company":
                self._pick_company()
            elif stage == "work_date" and said:
                # Express 说工作日期不在这本账套期间里（Message#.70 / #.71）：改过一次还弹 → 停下，带提示原文
                if filled:
                    raise NeedHuman("period_outside", f"work date {filled}: {said}"[:600])
                self.desk.act([{"do": "dialog_button", "text": "ตกลง"}], windows=False)  # 按掉提示，回到工作日期框
                refused_seen = True
                self.sleep(1)
            elif stage == "work_date" and refused_seen and not filled:
                # 按本批单据日期改工作日期（框里现值什么格式、什么历法就照着写），再按确定
                if not self.work_day:
                    raise NeedHuman("period_outside", "work date: no document date")
                reply = self.desk.act([{"do": "work_date_fill", "label": (self.recipe.data.get("session") or {}).get(
                    "work_date", "วันที่ทำการ"), "day": self.work_day, "button": "ตกลง"}], windows=False)
                result = (reply.get("results") or [{}])[0] if isinstance(reply, dict) else {}
                if result.get("ok", True):
                    filled = str(result.get("filled") or self.work_day)
                else:
                    # 填不进去（例如刚按掉提示、工作日期框还没恢复可用）：下一轮再试，时限用完时连同原因一起报
                    pressed = "fill: " + str(result.get("error") or "")[:120]
                self.sleep(2)
            elif stage == "work_date":
                # 进公司后 Express 问工作日期（默认今天）：按「ตกลง」（10-26 实机）
                reply = self.desk.act([{"do": "dialog_button", "text": "ตกลง"}], windows=False)
                result = (reply.get("results") or [{}])[0] if isinstance(reply, dict) else {}
                if not result.get("ok", True):
                    pressed = str(result.get("error") or "")[:120]  # 按不下去（例如按钮字不同）：记下，停下时一起报
                self.sleep(2)
            waited += 2
        # 一直没走到这家公司的主窗口（卡在某一步）：如实报认不出的画面，不说成「开着别的公司」；
        # 带上当时弹窗的标题、文字与按钮（12-01 云端停在工作日期一步，日志里看不出是哪个框）
        stage = self.stage()
        said = self.dialog_text() if stage != "login" else ""  # 登录窗不记（有用户名格）
        held = f"book holders: {self.holder_verdict}{' ' + self.holder_error if self.holder_error else ''}" \
            if self.holder_verdict else ""  # 状态栏读不到字、按进程占用核过：带上结论与查询出错原因
        detail = " | ".join(part for part in (f"{stage}: {self.seen_text()}", said,
                                              f"press: {pressed}" if pressed else "", held) if part)
        raise NeedHuman("unknown_screen", detail[:600])

    def _open_book(self, *, ask_holders: bool = True) -> str:
        """Express 此刻开着的是哪本：``ok`` 就是这本 / ``other`` 看得出是别的 / 空串说不准。状态栏读得到就按它；读不到、或写着的路径既认不出
        相同也断定不了不同（断网时映射盘换不成网络路径；``self.odd_path`` 记着它）的，再看进程占用（``ask_holders``，云端查一次约 6 秒）。"""
        self.holder_verdict = self.holder_error = self.odd_path = ""
        if self._choosing():
            return "other"
        found = _STATUS.match(_plain(self.status_line()))
        if found:
            path = found.group(2).strip()
            if self.same_place(path, self.account_dir):
                return "ok"
            if another_book(path, self.account_dir, share=self.share, uid=self._uid):
                return "other"
            self.odd_path = path
        if not ask_holders:
            return ""
        self.holder_verdict = self._held_by_me()
        return self.holder_verdict if self.holder_verdict in ("ok", "other") else ""

    def _choosing(self) -> bool:
        """单据窗口都关了，停在登录、选公司、工作日期这几步：人正在换公司（D-291）。这时状态栏还写着原来那家，不能照它当没换。"""
        return not self._in_company(self._windows()) and self.stage() in ("login", "company", "work_date")

    def still_here(self) -> None:
        """每一张动手之前先看一眼状态栏（D-252）：开着以后被人换到别的公司的，菜单都不点。看不出的留给 :meth:`confirm_company`。"""
        if self._open_book(ask_holders=False) == "other":
            raise self._not_this_book(self.status_line())

    def confirm_company(self) -> None:
        """每一张点新增、动任何格子之前调（单据窗口已开、在浏览态）：Express 此刻开着的必须是这本账套。看得出是别的那本 → company_mismatch，
        一个字都不写。状态栏本来就读不到字的（云端）只认进程占用：等满时限还查不到、查询出错 → unknown_screen。本地的状态栏一时读不到
        （临时显示别的字）等几秒，仍读不到、占用也查不出时照录——开的时候逐字核过，录完还要在这本账套里读回才算成。"""
        blind, waited = self.company_deferred or self._status_unreadable(), 0
        limit = CONFIRM_SECONDS if blind else GLANCE_SECONDS
        while True:
            seen = self._open_book()
            if seen == "ok":
                self.company_deferred = False
                return
            if seen == "other":
                raise self._not_this_book(self.status_line() or "book files held in another account set (document window open)")
            if waited >= limit:
                break
            self.sleep(2)
            waited += 2
        held = f"book holders: {self.holder_verdict}{' ' + self.holder_error if self.holder_error else ''}"
        if self.odd_path:   # 状态栏读得到、写的却不是这本的路径：不是「读不到」，不录
            raise NeedHuman("unknown_screen", f"express shows {self.odd_path} | wanted {self.account_dir} | {held}"[:600])
        if not blind:
            log.warning("operator company not readable before entry, checked when it was opened · %s", held)
            return
        raise NeedHuman("unknown_screen", f"document window open | {held}"[:600])

    def _was_ours(self) -> bool:
        """这个 Express 核对通过过是这本账套。没核过就开着别的 = CC 自己开错了，照旧退出（留着就一直占着授权名额）；核过以后才变的 = 人换的。"""
        return self.attached and not self.company_deferred

    def _not_this_book(self, seen: str) -> NeedHuman:
        return self._someone_changed_it(seen) if self._was_ours() else self._wrong_company(seen)

    def taken_over(self) -> bool:
        """收尾、收拾之前看一眼（D-252）：核对通过过、现在开着的却是别的公司 = 有人在用它，从此不碰。看不出的、CC 自己开错的照原来的收。"""
        if not self.hands_off and self.attached:
            try:   # 推迟核公司的（云端）还没核过，开着别的说不准是谁开的；停在选公司那几步的一定是人
                changed = self.pid is not None and (self._choosing() if self.company_deferred else self._open_book() == "other")
            except Exception as error:  # noqa: BLE001 — Express 没了、读不到：不是有人在用
                log.info("operator company not read before closing · %s", type(error).__name__)
                changed = False
            if changed:
                self._someone_changed_it("before closing")
                log.warning("operator express left alone: another company is open in it · wanted %s", self.account_dir)
        return self.hands_off

    def _someone_changed_it(self, seen: str) -> NeedHuman:
        """CC 开的这个 Express 里现在是别的公司：有人在用它。从此不碰——不退出、不按取消，记号也删掉（以后不当成 CC 留下的收拾）；
        再录时另起一个。"""
        self.hands_off = self.leave_open = True
        self.attached = False
        if self.pid is not None:
            self.on_gone(self.pid)
        stop = self._wrong_company(seen)
        stop.hands_off = True   # 引擎据此不关窗、不取消、不截图
        return stop

    def _wrong_company(self, seen: str) -> NeedHuman:
        """进的不是这家公司：整批停。说明会原样给用户看，只放 Express 上写着的公司与账套；选的哪一行、要的哪本写进本机日志（D-288）。"""
        log.warning("operator another company is open · express shows %s · picked %s · wanted %s", seen[:300], self.picked, self.account_dir)
        return NeedHuman("company_mismatch", seen[:300])

    def _period_refused(self) -> str:
        """Express 弹着「工作日期不在期间」的提示框（配方 ``session.work_date_refused`` 的标题）时回它的字，没有回空。"""
        titles = (self.recipe.data.get("session") or {}).get("work_date_refused") or []
        for w in self._windows():
            title = str(w.get("title", ""))
            if any(title.startswith(t) for t in titles):
                return " / ".join([title] + [t for t in w.get("texts", []) if t not in w.get("buttons", [])])[:400] or title
        return ""

    def dialog_text(self) -> str:
        """本批这个 Express 当前弹窗（非主窗口）的标题、控件字与按钮，给停下时的说明用。只读窗口清单里已有的字。"""
        parts = []
        for w in self._windows():
            if not (w.get("owned") or w.get("cls") == "#32770"):
                continue
            texts = [t for t in w.get("texts", []) if t not in w.get("buttons", [])]
            parts.append(" / ".join(x for x in [w.get("title", ""), " ".join(texts)[:240],
                                                ("[" + ", ".join(w.get("buttons", [])) + "]") if w.get("buttons") else ""]
                                   if x))
        return " || ".join(parts)

    def _starting(self) -> bool:
        """Express 还在启动：主框架是空的（没有状态栏、没有任何控件字；登录窗弹没弹都算）。开着某家公司时状态栏一定有字。"""
        mains = [w for w in self._windows() if not w.get("owned")]  # 只读一次：登录窗随时会弹出来
        return bool(mains) and not any(w.get("texts") for w in mains)

    def _main_hung(self) -> bool:
        """Express 主窗口无响应（``desk.windows`` 的 ``hung``：``IsHungAppWindow``），或这一轮没读全（``partial``：状态栏没读）：
        这时核不了公司。"""
        main = self._main()
        return bool(main and (main.get("hung") or main.get("partial")))

    def _start_express(self) -> None:
        login = self.recipe.login
        if self.ensure_login is not None and login.get("verified"):
            self.ensure_login()
        if not login.get("verified") or not credentials.exists(self.credential_target):
            raise NeedHuman("login_missing", "auto login not set up")
        if not (self.express_exe and Path(self.express_exe).is_file()):
            found = self.relocate() if self.relocate is not None else ""
            if not found:
                raise NeedHuman("program_missing", "Express program not found")
            self.express_exe = found
            if hasattr(self.desk, "express_exe"):
                self.desk.express_exe = found
        pid = self.launch(self.express_exe)
        self.opened_by_us = True
        if pid and hasattr(self.desk, "bind"):
            self._claim(pid)  # 这个会话自己开的 Express：只认它
        if not self._wait(lambda: self.stage() != "none", 60):
            self._discard_started(pid)
            raise NeedHuman("login_failed", "Express did not start")

    def _discard_started(self, pid: Optional[int]) -> None:
        """CC 刚起的 Express 一直没出认得出的窗口（什么都没录）：结束这个进程、删本机记录、松开绑定。只动 CC 自己起的这一个。"""
        if pid:
            try:
                self.terminate(int(pid))
            except Exception:  # noqa: BLE001 — 结束不了也照样报原因；CC 重启后按本机记录再收拾
                pass
            if not self.alive(int(pid)):
                self.on_gone(int(pid))
        self.opened_by_us = False
        self.release()

    def _pick_company(self) -> None:
        """公司列表里选这家（配方 ``session.company_pick``，主会话 10-27 定、10-30 改）：按账套路径在登记表里定的行号移过去
        （绝不在默认第一行上按确定），按确定；进去后由 :meth:`company_ok` 逐字核对状态栏的公司名与账套路径，对不上就退出。
        配方没核过、或登记表里找不到这本账套：Express 留在公司列表上请人选（不退出），人选好后点「继续」。"""
        pick = (self.recipe.data.get("session") or {}).get("company_pick") or {}
        row, name = self.registry() if pick.get("verified") else (0, "")
        if not row:
            self.leave_open = True
            raise NeedHuman("company_pick", "company list: pick by hand")
        # 只按行号选，不用 Express 的「ค้นหา」查名字：它从选中行往下找名字以它开头的下一行，公司名带同样前缀（分公司、新旧年度、
        # 复制出来的 TEST2）时会跳到别家（10-30 实机）。行号由账套路径在登记表里定，排法同 Express 的索引（account_probe）
        reply = self.desk.act([{"do": "company_pick", "row": row, "name": "",
                                "search_button": pick.get("search_button", "ค้นหา")}], windows=False)
        self.picked = {**(reply["results"][0] if reply.get("results") else {}), "name": name}
        self.sleep(2)

    def _registry_target(self) -> Tuple[int, str]:
        """这本账套在公司列表里的行号与显示名（:meth:`_list_home`，与 Express 的起始位置同一份登记表）；没登记回 (0, "")。"""
        home = str(Path(self.express_exe).parent) if self.express_exe else ""
        _folder, row, name = self._list_home(home)
        return row, name

    def _wait(self, ok: Callable[[], bool], seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if ok():
                return True
            self.sleep(1)
        return ok()

    def _login(self, login: Dict) -> None:
        """登录窗（「เข้าสู่ระบบ/LogIn」，10-27 实机）：按标签找到用户名格、密码格直接填，按「OK」。只试一次，失败就停（防锁账号）。
        用户名密码只从这台电脑的凭据管理器取，填完马上丢掉引用；回复里没有内容。"""
        if self.ensure_login is not None:
            self.ensure_login()
        found = credentials.read(self.credential_target)
        if found is None:
            raise NeedHuman("login_missing", "no stored login")
        user, password = found
        try:
            reply = self.desk.act([{"do": "login_fill", "title": login["title_contains"],
                                    "user_label": login["user_label"], "password_label": login["password_label"],
                                    "button": login.get("button", "OK"), "user": user, "password": password}],
                                  windows=False)
        finally:
            user = password = ""  # noqa: F841
        if not all(r.get("ok") for r in reply["results"]):
            raise NeedHuman("login_failed", "login window not as recorded")
        # 按了 OK：服务器版验密码要几秒（10-27 实机固定等 3 秒不够）——等登录窗关掉；Express 弹了提示（如密码不对）就停，
        # 记下提示的字（只记弹窗文字，不记任何输入框）。只试这一次，不重填（防锁账号）。
        # 只按「还在不在登录这一步」判：登录成功时公司列表会在登录窗关掉前后弹出来，那一下不能当成出错提示（10-27 实机）；
        # 等满了还在登录这一步才算失败，这时才去读 Express 弹的提示
        waited = 0
        while waited < int(login.get("wait_s", 20)):
            if self.stage() != "login":
                return
            self.sleep(1)
            waited += 1
        said = self._login_message(login["title_contains"])
        raise NeedHuman("login_failed", ("Express: " + said)[:300] if said else "login window still open")

    def _login_message(self, login_title: str) -> str:
        """登录窗之外 Express 弹出的提示框的字（按了 OK 之后，例如密码不对）。"""
        for w in self._windows():
            if w.get("owned") and login_title not in w.get("title", ""):
                text = " ".join(t for t in w.get("texts", []) if not t.startswith("&")).strip()
                if text:
                    return text
        return ""

    def close(self) -> None:
        """正常退出 Express，释放授权名额。只退核对过公司、由批次接管或启动的那个；公司对不上时那是别人在用的，不碰。"""
        if self.leave_open or not (self.attached or self.opened_by_us) or self._main() is None:
            if (not self.leave_open and self.opened_by_us and not self.attached and self.pid is not None
                    and not self._windows()):
                # CC 自己起的 Express 从没进过公司、也没有任何认得出的窗口：等它自己退 5 秒，还在就结束（没录东西）。
                # 进过公司的一律不结束（主窗关了、提示框还在时结束会把单断在半截）
                pid = self.pid
                if not self._wait(lambda: not self.alive(pid), 5):
                    self._discard_started(pid)
                    return
                self.on_gone(pid)
            self.release()
            return
        self.desk.act([{"do": "close_express"}], windows=False)
        self._wait(lambda: self._main() is None, 30)
        if self.pid is not None and self._main() is None:
            self.on_gone(self.pid)
        self.release()

    def leave_unopened(self) -> bool:
        """收拾上次 CC 留下、还没进公司的 Express（主会话 10-27）：登录窗、公司列表按取消关掉（这时什么都没写），空的主框架
        正常退出。回是否已退出。"""
        cancel = {"login": self.recipe.login.get("cancel", "Cancel"), "company": "ยกเลิก"}
        for _ in range(6):
            stage = self.stage()
            if stage not in cancel:
                break
            try:
                self.desk.act([{"do": "dialog_button", "text": cancel[stage]}], windows=False)
            except Exception:  # noqa: BLE001 — 按不到就照下面整个退出
                break
            self.sleep(1)
        if self._main() is not None and (stage == "work_date" or not self.status_line()):  # 没进公司（停在工作日期、或状态栏没有公司）才直接退出
            self.desk.act([{"do": "close_express"}], windows=False)
            self._wait(lambda: self._main() is None, 30)
        gone = self._main() is None
        if gone and self.pid is not None:
            self.on_gone(self.pid)
        return gone


_CLAIMED: set = set()
_CLAIM_LOCK = threading.Lock()


def claimed() -> set:
    """各会话已经绑定的 ExpressI 进程号（同一台电脑上多个代录会话并行时，互不认对方的 Express）。"""
    with _CLAIM_LOCK:
        return set(_CLAIMED)
