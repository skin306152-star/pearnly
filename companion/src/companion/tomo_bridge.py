# -*- coding: utf-8 -*-
"""Tomo 窗口里对话页和本机之间的桥（QWebChannel，对象名 tomoDesktop）。

对话页的设置（「此电脑」：连接、系统）经这里读写本机设置（desktop_settings.py）；文件夹选择框由这里弹本机原生的。
只在 Tomo 自己的对话页（*.pearnly.com/assistant）上应答，登录页等其他页面调用一律拒绝。

公司的文件夹（2026-10-15，CC 按公司分组）：``pick_folder`` 不收任何路径（网页传来的一概不看），在界面线程弹原生
选择框，选好后在后台判定（desktop_settings.pick_folder），只回绑定（读者、根目录编号、相对路径、显示名…），由页面交给
服务端。另要求对话页的站点就是这台电脑连着的那家公司（``page_url``），否则回 ``other_site``。
``state()`` 带 ``features: ["company_folders", "devices"]``（旧版没有，页面据此降级）与 ``legacy_roots``（设置页的旧授权清理行）。

MR.ERP 登录（ADR-026 第 7 条，11-02；11-23 用户「第一个弹窗不行吗」）：``mrerp_authorize`` 收站点发给对话页的一次性票和
「连接 MR.ERP」弹窗里输的用户名、密码，经机器通道交给站点、站点收下了再存本机凭据管理器（mrerp_login.py）；只回成没成，
不回显、不写日志。旧对话页只带票：照旧弹原生小窗收。

原生小窗（Express 授权登录、MR.ERP 代录登录、上面的旧页面兜底、云端 Express 账号、云端代录的 Express 登录）一律经 ``ask_login`` 弹：托盘里请 CC 窗口进程弹（以 CC 窗口
为父、模态、置前，``WindowHost.login``，11-23 用户：小窗落在 CC 后面看不到），同选文件夹的 ``pick``。

多台电脑（ADR-021，1.7.0）：``state()`` 另带 ``device: {key, name}``（这台电脑的设备密钥与电脑名；取不到是空对象），对话页每次
打开都带它调 ``companion.api.register``（对话页一侧在第 6 批）；成员带 ``device_state``（``superseded`` / ``claimed_elsewhere``：
这把密钥不再用，对话页重新登记，前者带 ``rekey``）。设备密钥只交给本站自己的对话页（``allowed``），不进任何地址栏参数。

云端 Express 配对代登记（评估 2026-11-11 第 4.2 节，步 G）：桥本机存了云端连接（``cloud_link/link_store.py``）时 ``state()``
多一项 ``cloud_link: true``（没有云端连接的电脑 state() 逐字节不变、不导入 cloud_link）。对话页据此调 ``cloud_pending``：
回本站还没登记的云端电脑 ``[{host, device: {key, name}}]``（设备密钥是桥为云端那台生成的，设备名是云端主机名），对话页照
登记这台电脑的同一个接口登记，新发的令牌经 ``cloud_token {host, token}`` 交回桥只存本机（不配对、不进地址栏）。两个动作都只认
对话页所在、这台电脑连着的站点；令牌的通道要与本站成员相同。

「设置 → 连接」的「云端 Express」一行（步 E，用户 11-16；逻辑在 ``cloud_link/settings_link.py``，只在调到时导入）：
``cloud_prefill``（连接弹窗预填主机、端口、用户名，不含任何密码）、``cloud_connect {host, port, user}``（同 MR.ERP 授权
（ADR-026 第 7 条）：密码不经页面，桥经 ``ask_login`` 弹 CC 原生小窗（标题 ``cloud_login_title``，账号预填页面上那个；托盘里由窗口进程弹、置前）收账号和密码，只存本机凭据管理器；
存连接配置、生成云端设备密钥；存好后在界面线程起这条连接的宿主 ``cloud_link/host.py``——隧道盘、会话交接、中转、可见的连接
窗口（默认最小化），回包的状态换成会话实况；一个桥一个宿主，再点「连接」先停旧的再起）、``cloud_disconnect``（先停宿主——关窗即
断开、停中转、撤隧道盘——再 ``LinkStore.remove``）、``cloud_status``（连接与状态词，状态来自宿主的会话）。人把连接窗口关掉
= 断开，宿主随之停。CC 启动时存有云端连接、本机存着密码、上次不是被别处登录挤下线，就自动连（D5，``cloud_autoconnect``）。
旧版桥没有这几个动作（回 ``{ok: false}``），页面据此不出这一行；``state()`` 与 FEATURES 不变。

云端代录的 Express 登录（做法页 11-16 第二版，``cloud_link/cred_handoff.py``）：``cloud_operator_authorize {connection}`` 经 ``ask_login`` 弹 CC
原生小窗（同本地代录的「授权登录」，托盘里由窗口进程弹、置前），用户本人输 Express 用户名和密码，只存桥本机凭据管理器
``Pearnly CC/cloud-express/<云端主机>/<连接>``（页面不收密码，回包不含密码）；云端那份 CC 要用时经隧道 ``ctl\\`` 加密交过去
（宿主 ``cloud_link/host.py`` 处理）。``cloud_operator_forget {connection}`` 删本机这条，并经 ``ctl`` 请云端删掉它那条（宿主没起
时先记着，下次起宿主补发）。前端按钮另做；旧版桥回 ``{ok: false}``。

设备密钥的一次性配对（``cloud_link/device_pairing.py``）：``cloud_pair_begin`` 先在后台确保隧道盘 ``cc\\`` 里有云端安装文件
（``cloud_link/cloud_package.py``：本机缓存或按发布清单下载、核 sha256、写 ``cloud_install.ps1`` / ``CC-Cloud.zip`` / ``cloud.json``；
回 job），准备失败回 ``{ok: false, code}``（``no_package`` / ``download_failed`` / ``checksum`` / ``write_failed``，``cloud_status``
另带 ``package`` 同一个码，设置页沿用现有状态词）；就绪了再请正在运行的宿主生成一次性令牌（2 分钟、一次、失败即作废），回包
``token``、``expires``（墙上时钟秒）、``drive``（隧道盘符）与 ``command``（云端 PowerShell 里打的那一行，令牌已填入），供设置页显示
给人照打；令牌与命令不进日志、不写文件。``cloud_pair_status`` 回 ``{state, code, expires}``（idle / waiting / answered / paired /
failed），不含令牌。宿主没起回 ``not_running``。点「连接」起宿主后，只有 ``cc\\cloud.json`` 已经在时才在后台看一次发布清单，云端包
版本变了才重新放（``cc\\`` 是空的不联网、不导入 cloud_package）；空闲时不做任何事。

窗口在自己的进程里（2026-10-18 轻量化，window_link.py / window_main.py）：这个桥在托盘进程里照旧应答，窗口进程的
``RemoteBridge`` 把页面的调用转过来；选择文件夹框经 ``pick`` 请窗口进程弹（以 CC 窗口为父），窗口按钮在窗口进程里做。

协议（网页侧见 frontend/assistant/src/lib/desktop.ts）：
- state() → 当前设置的 JSON；本机状态变了发 changed()，网页再取一次。
- call(method, args_json) → 结果 JSON；慢的操作（配对、换 Express 文件夹、找 Express）先回 {"job": id}，
  做完发 done(id, 结果 JSON)。
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from typing import Callable, Optional, Tuple
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, QStandardPaths, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from . import folder_plan as plan
from .desktop_settings import DesktopSettings, inside, picker_start, program_folder
from .gui_pairing_support import Probes
from .i18n import LANGS, normalize, t
from .logger import get_logger

log = get_logger(__name__)

REFUSED = json.dumps({"ok": False, "refused": True})
# 本版桥能做的事（页面按这里判断，旧版没有这一项）：company_folders = 公司的「选择文件夹…」（pick_folder）；
# devices = 多台电脑（ADR-021，1.7.0）：state() 带 ``device``（设备密钥与电脑名，对话页每次打开带它调 register）、成员带
# ``device_state``（这把密钥不再用、要重新登记），``remove`` 先吊销本机这把密钥再删成员（慢，回 job）；
# sites = 每个成员带自己的站点与通道（1.11.0，ADR-025）：同一台电脑可以同时连一个 Cowork 站点和一个 ERP 站点，ERP 站点的
# 对话页据此登记这台电脑（配对码 ``pcc_…``）。
# operator = 代录 Express（10-26，入口与直写分开）：operator_state / operator_control / operator_frame / operator_authorize。
# mrerp_login = MR.ERP 登录在 CC 里授权（ADR-026 第 7 条，11-02）：mrerp_authorize 收对话页发的一次性票，经这台电脑连着这个站点的
# 成员的机器通道交给站点，站点收下了再存本机凭据管理器，只回成没成。
# mrerp_login_inline = mrerp_authorize 另收页面「连接 MR.ERP」弹窗里输的 username / password（11-23），不再弹原生小窗；没有这项的
# 旧桌面版页面提示更新。
# place_channels = 每个位置给哪几种成员读（11-07 共用电脑隔离）：state() 带 ``place_channels``，``place_channels`` 动作改一个位置的勾。
# connect_dialog = 共用连接弹窗（第二阶段 D5，MR.ERP 与云端 Express 同一个弹窗外壳）收密码：带 ``inline: true`` 的 cloud_connect 用
# 弹窗里填的 password，没填就用本机存的（没存回 password_required），不再弹原生小窗；带 ``inline: true`` 的
# cloud_operator_authorize（「代录登录」）收 username / password；cloud_status 带 remembered / reason；cloud_rescan /
# cloud_add_place（D4）。不带 inline 的旧页面照旧弹原生小窗、页面交的密码一概不看。
# 连接弹窗选服务商登录程序（12-17 用户）不进 FEATURES（没连云端的电脑 state() 要与没有云端功能的版本逐字节相同）：页面看
# cloud_prefill 带不带 ``program`` 判断（cloud_pick_program 弹原生选文件框、启动它一次，盯本机 Session.rdp 出现 / 变了就通知页面）；
# 旧桌面版的 cloud_prefill 没有这一项，页面照旧手填地址。
# remote_control = 远程控制的被控端（ADR-030）：remote_state / remote_enable（慢，回 job）/ remote_disable（慢）/ remote_disconnect（慢）/
# remote_join（慢；登录的人没有写账权限时，把「只能远程控制」的密钥交给本机）。
# remote_view = 在 CC 里看另一台电脑的画面：remote_view_open（慢，回 job）由窗口进程自己答（window_main.RemoteBridge），不到这里。
FEATURES = ("company_folders", "devices", "sites", "express_places", "operator", "mrerp_login", "place_channels",
            "mrerp_login_inline", "connect_dialog", "remote_control", "remote_view")
# 选了登录程序后盯 Session.rdp 多久（秒）：用户在服务商程序里登录一次要时间；每 2 秒看一次文件时刻
PROGRAM_WATCH = 900.0
PROGRAM_WATCH_MS = 2000
# 「添加文件夹」弹窗等云端回一层目录最多这么久（秒）
BROWSE_WAIT = 20.0


# 段 ③ a 首次自动安装：连上后最多等多久（秒）、起安装连接后最多等配对多久（秒）、轮询间隔（毫秒）
AUTO_INSTALL_CONNECT_WAIT = 90.0
# 让开时每隔多久看一次本机的登录程序关了没有、连着几次没有才连回去（约 30 秒：她关了马上又开、程序重连的空当不抢）
LOCAL_LOOK_MS = 10_000
CLOUD_BUSY = "busy"   # 云端回执：另一个会话里那份正在写单，什么都没删（cloud_self.BUSY）
CLOUD_REMOVED = ("scheduled", "not_ours")   # 云端回执：已安排删 / 那里没有我们装的（它存的凭据照删，cloud_self.handle_uninstall）
SILENT_COLLISIONS = ("没回音", "登录上就断")   # _collided 的这两种原因：云端没动静，没真碰到会计
COLLIDE_AGAIN = 300.0   # 换了号重连后，这么久以内又撞上：主机不给单独的会话，认定共用
APP_REFUSED = 5         # RemoteApp 会话连着这么多次登录上就断、云端没有动静：退到兜底的桌面会话
UNHEARD_MS = 95_000   # 连上以后云端那份 CC 这么久一声没有：多半落进了别人的会话
LANDED_MS = 3_000   # 连上以后过这么久看：会计在本机的那条连接还在不在（不在 = 接走了她的会话）
LOCAL_FREE_TIMES = 3
# 安装连接：断开 3 秒 → 登录 → 远端拷包解压 → 配对（令牌 device_pairing.INSTALL_TOKEN_TTL = 300 秒，安装脚本自己最多等 150 秒）
AUTO_INSTALL_PAIR_WAIT = 320.0
AUTO_INSTALL_TICK_MS = 1000
# 连上之后先等云端那份 CC 报状态这么久（秒），到点还没报才当作没装：云端 CC 是登录后从启动项起来、再找隧道与会话，比桥这边
# 「已连接 + 有隧道盘」晚几秒到几十秒；不等就会在每次重启 / 重连时对已装好的云端再装一遍（抢前台、发键、重新配对）
AUTO_INSTALL_REPORT_WAIT = 45.0
# 安装连接登录后等安装脚本握手（ctl\install-hello）多久：11-30 真机登录到云端第一次动作 16.6 秒，按 3.5 倍余量；
# 没握手多半是重连回了同账号已断开的旧会话（启动程序只在新建会话时跑），要人去云端注销一次
AUTO_INSTALL_HELLO_WAIT = 60.0
# 配对完成后等安装会话自己注销多久（脚本建快捷方式后就注销，通常几秒）
AUTO_INSTALL_LOGOFF_WAIT = 30.0
# 回到平常连接后等云端 CC 报到多久（新登录一次、启动文件夹拉起、找账套、报状态；真机 19:54 那次脚本起的 CC 两秒内就写日志）
AUTO_INSTALL_START_WAIT = 120.0


def _host_key(name) -> str:
    """地址按存连接时的规则规范（同 ``CloudHost.host``）；不合规照原样。"""
    from .cloud_link import rdp

    try:
        return rdp.host(name)
    except rdp.RdpValueError:
        return str(name)


def _host_connected(host) -> bool:
    """宿主的连接窗口是不是已连接（已登录）。"""
    from .cloud_link import settings_link

    session = getattr(host, "session", None)
    return settings_link.status_of(session.snapshot() if session is not None else None) == "connected"


def _host_idle(host) -> bool:
    """宿主的连接窗口是不是还没连（建好没连 / 人断开后）。"""
    from .cloud_link.session import State

    session = getattr(host, "session", None)
    snapshot = session.snapshot() if session is not None else None
    return getattr(snapshot, "state", None) is State.IDLE


def _install_outcome(host) -> str:
    outcome = getattr(host, "install_outcome", None)
    if not callable(outcome):
        return ""
    try:
        return str(outcome() or "")
    except Exception:  # noqa: BLE001
        return ""


def _install_greeted(host) -> bool:
    """安装脚本握过手没有；旧宿主 / 测试替身没有这一项时当握过（不按握手判）。"""
    greeted = getattr(host, "install_greeted", None)
    if not callable(greeted):
        return True
    try:
        return bool(greeted())
    except Exception:  # noqa: BLE001
        return True


def _later(ms: int, fn) -> None:
    """界面线程上过 ``ms`` 毫秒再做 ``fn``（测试注入同步的）。"""
    from PySide6.QtCore import QTimer

    QTimer.singleShot(int(ms), fn)


def _local_login(parent, lang: str, title_key: str, user: str) -> Optional[Tuple[str, str]]:
    """在本进程弹账号密码小窗（以 ``parent`` 为父、置前）：单进程与测试用；托盘里桥收的是 ``WindowHost.login``。"""
    from .express_operator import login_dialog

    return login_dialog.ask(lang, parent, title_key=title_key, user=user)


class TomoBridge(QObject):
    changed = Signal()
    done = Signal(str, str)
    open_settings = Signal(str)   # 托盘「连接与设置」：让网页打开设置的某一栏

    def __init__(self, settings: DesktopSettings, *, allowed: Callable[[], bool], window: Callable[[], object],
                 set_lang: Callable[[str], None], page_url: Callable[[], str] = lambda: "",
                 pick: Optional[Callable[[str, str], str]] = None,
                 on_attention: Callable[[str, bool], None] = lambda _session, _visible: None,
                 on_reply_done: Callable[[dict, bool], None] = lambda _item, _silent: None,
                 cloud_links: Optional[Callable[[], object]] = None,
                 cloud_new: Optional[Callable[[], object]] = None,
                 session_rdp: Optional[Callable[[], object]] = None,
                 cloud_session: Optional[Callable[[], object]] = None,
                 cloud_host: Optional[Callable[[str, Callable], object]] = None,
                 cloud_cred_store: Optional[Callable[[str, str, str], None]] = None,
                 cloud_cred_forget: Optional[Callable[[str], object]] = None,
                 cloud_prepare: Optional[Callable[[object, str], object]] = None,
                 cloud_refresh: Optional[Callable[[object, str], object]] = None,
                 ask_login: Optional[Callable[[str, str, str], Optional[Tuple[str, str]]]] = None,
                 pick_program: Optional[Callable[[str], str]] = None) -> None:
        super().__init__()
        self._settings = settings
        self._allowed = allowed
        self._page_url = page_url   # 对话页当前地址：pick_folder 核对它的站点就是这台电脑连着的那家公司
        self._window = window
        self._set_lang = set_lang
        # pick(标题, 从哪打开) → 选好的文件夹（没选是空串）：默认在本进程弹（以窗口为父）；托盘里经窗口进程弹（WindowHost.pick）
        self._pick = pick or (lambda title, start: QFileDialog.getExistingDirectory(self._window(), title, start))
        # 选服务商登录程序（只收 .exe）：同 pick，默认在本进程以窗口为父弹；托盘里经窗口进程弹（WindowHost.pick_file，
        # 托盘弹的会落在 CC 后面）
        self._pick_program = pick_program or (lambda start: QFileDialog.getOpenFileName(self._window(), "", start, "*.exe")[0])
        self._launch_program = _launch_program
        self._cloud_program = ""   # 这次在连接弹窗里选的登录程序（完整路径）；连上时存进连接记录
        self._program_watch = 0    # 盯 Session.rdp 的轮次（换了一轮旧的计时器自己停）
        self._browse_wait = None   # 「添加文件夹」弹窗在等的那一层目录：(编号, 截止时刻)
        # ask_login(界面语言, 标题词条, 预填用户名) → (用户名, 密码) 或 None：默认在本进程弹（以窗口为父、置前）；托盘里经窗口进程弹
        # （WindowHost.login）。要人输账号密码的原生小窗都走它
        self._ask_login = ask_login or (lambda lang, title_key, user: _local_login(self._window(), lang, title_key, user))
        self._probes = Probes()
        self._remote_panel = None   # 远程控制（remote_control.panel），第一次用到才建
        # 对话页报「现在开着哪段对话、看不看得见」（1.12.23 ⑨）：托盘据此判这条对话提醒要不要弹
        self._on_attention = on_attention
        # 页面收到的「回复完成」（12-04 E12）：交托盘弹（窗口最小化时网页通知弹不出）
        self._on_reply_done = on_reply_done
        # 本机的云端连接（cloud_link.link_store.LinkStore，没有云端连接回 None）；测试注入
        self._cloud_links = cloud_links or _cloud_store
        # 还没有云端连接时新建一份（不建文件，存的时候才写）、本机 TSplus 的 Session.rdp；测试注入
        self._cloud_new = cloud_new or _cloud_store_new
        self._session_rdp = session_rdp or _session_rdp
        # 云端连接宿主（cloud_link.host.CloudHost）：(主机, 状态回调) → 宿主；一个桥最多一个，点「连接」时才建；测试注入
        self._cloud_host_new = cloud_host or _cloud_host_new
        self._cloud_host = None
        # 连接窗口的会话：默认取宿主的（宿主没起是 None = 未连接）；测试注入
        self._cloud_session = cloud_session or self._host_session
        # 云端代录的 Express 登录存 / 删桥本机凭据（目标名, …）；测试注入。小窗同本地代录「授权登录」，经 ask_login 弹
        self._cloud_cred_store = cloud_cred_store or _cloud_cred_store
        self._cloud_cred_forget = cloud_cred_forget or _cloud_cred_forget
        self._cloud_cred_exists = _cloud_cred_exists
        # 宿主没起时点了「取消授权」的连接号：下次起宿主时请云端删
        self._cloud_forgets: set = set()
        self._cloud_busy: set = set()        # 其中只因为云端回「另一份正在写单」留着的：不算「说过一次」（见 cloud_forget）
        self._cloud_unremoved: set = set()   # 点过「移除」、云端没删成的主机（cloud_forget）：页面照实写；再点一次仍不成才只删本机
        # 隧道盘 cc\ 的云端安装文件（cloud_link/cloud_package.py）：(隧道根, 主机) → 准备 / 版本变了才重放；测试注入。
        # 两条路径同一把锁（不会同时写 cc\）；最近一次失败的状态码给 cloud_status
        self._cloud_prepare = cloud_prepare or _cloud_prepare
        self._cloud_refresh = cloud_refresh or _cloud_refresh
        self._cloud_package_lock = threading.Lock()
        self._cloud_package_code = ""
        # 段 ③ a 首次自动安装：每台云端主机本进程只试一次；进行中的主机名（cloud_status 回 installing，页面不自己发令牌）
        self._auto_install_tried: set = set()
        self._auto_installing = ""
        # 起过安装连接却没拿到配对回执的主机（页面显示需服务商处理；云端 CC 报来状态后清掉）
        self._install_blocked: set = set()
        # 安装连接登录后没握手的主机（页面显示需先注销云端登录）；人下次点连接时再试一次（自动连、退避重连不试）
        self._install_logoff: set = set()
        # 挂着需先注销时人注销了 CC 连接窗口里那个会话、桥已替人再连过一次的主机（每台只替一次，人点连接 / 移除时清）
        self._logoff_retried: set = set()
        self._install_again: set = set()    # 已经接着装过一回的主机（:meth:`_install_later`，人点连接 / 移除时重置）
        self._install_got_in = None         # 带安装命令的那次连接登录上过的宿主（登上后线路闪断、窗口接回的，脚本还在里面跑）
        self._install_when_connected = ""   # 自动安装时一次都没登录上的主机：连上了接着装（:meth:`_install_now_connected`）
        self._auto_install_host = None   # 正在装的那个宿主对象（同一主机新起一轮时，上一轮的计时器不去收尾这一轮）
        self._retry_by_person: set = set()
        # 自动安装走到哪一步（⑥，11-28 用户：等待时显示在做哪一步）：preparing / installing / pairing / finding；空 = 不在装
        self._cloud_step = ""
        self._later = _later
        self._auto_install_report_wait = AUTO_INSTALL_REPORT_WAIT
        # 连接停住（被挤 / 登录失败 / 远端断开）后自动关掉的那次快照：窗口已关，状态照样回给页面；人点连接、断开、移除时清掉
        self._cloud_halted = None
        self._cloud_agreed = ""   # 人在「别处的登录将断开」之后点的连接：接到会计的会话是他要的，不还回去
        self._cloud_moved: dict = {}   # 主机 → 上次换号重连的时刻（_collided）
        self._cloud_met: set = set()   # 上次换号是因为真碰到了会计（被挤、接走了她）的主机：刚换过又撞上时记实的认定，不记下次重试的那种
        self._app_dropped: tuple = (0, None)   # RemoteApp 会话登录上又断、云端一声没有，连着几次、数到哪一次连接（_app_refused）
        self._app_retried: set = set()   # RemoteApp 会话里没回音、已经原样再连过一次的主机（_unheard）
        self._cloud_landed = None   # 已经替它看过「有没有接走本机会计」的那个宿主

    @Slot(result=str)
    def state(self) -> str:
        if not self._allowed():
            return REFUSED
        try:
            # window.frameless：本版窗口没有系统标题栏，对话页要自己画（旧版桌面端没有这一项，页面就不画，免得两层标题栏）
            extra = {"cloud_link": True} if self._has_cloud() else {}
            return json.dumps({**self._settings.snapshot(), "window": {"frameless": True}, "features": list(FEATURES),
                               **extra}, ensure_ascii=False)
        except Exception:
            log.exception("读取本机设置失败")
            return json.dumps({"ok": False})

    @Slot(str, str, result=str)
    def call(self, method: str, args_json: str) -> str:
        if not self._allowed():
            return REFUSED
        try:
            args = json.loads(args_json or "{}")
        except ValueError:
            args = {}
        lang = str(args.get("lang") or "")
        try:
            result = self._dispatch(str(method), args, lang)
        except Exception:
            log.exception("本机设置操作失败：%s", method)
            result = {"ok": False, "message": t("profiles_error", normalize(lang))}
        return json.dumps(result, ensure_ascii=False)

    def _dispatch(self, method: str, args: dict, lang: str) -> dict:
        s = self._settings
        member = str(args.get("id") or "")
        if method == "attention_seen":
            # 页面切换对话、可见性 / 焦点变化时各报一次（不轮询）：session 是当前对话编号（没开对话为空），visible 是看得见且有焦点
            self._on_attention(str(args.get("session") or "")[:200], args.get("visible") is True)
            # 页面的设备编号（12-04 起页面才带）：心跳带上，服务端只给这个用户最后在用的那台电脑带回复完成（away）
            if args.get("device"):
                from . import away

                away.set_device(str(args.get("device")))
            return {"ok": True}
        if method == "reply_done":
            # 页面收到服务端推来的回复完成（编号 reply:…）：交托盘弹——同心跳带回的那条按编号只弹一次、正看着那段不弹、静音不响
            item = {"id": str(args.get("reply") or "")[:200], "session": str(args.get("session") or "")[:200],
                    "title": str(args.get("title") or "")[:140], "text": str(args.get("text") or "")[:200]}
            if not item["id"].startswith("reply:") or not item["session"]:
                return {"ok": False}
            log.info("页面转来回复完成：%s", item["id"])
            self._on_reply_done(item, args.get("silent") is True)
            return {"ok": True}
        if method == "lang":
            if lang in LANGS:
                self._set_lang(lang)
            return {"ok": True}
        if method == "pair":
            code, profile_id = str(args.get("code") or ""), (member or None)
            switch = bool(args.get("switch"))
            return self._job(lambda: s.pair(code, lang, profile_id, switch))
        if method == "detect":
            return self._job(lambda: {"ok": True, "roots": s.detect()})
        if method == "pick_roots":
            picked = self._pick(t("browse_title", normalize(lang)), self._start(s.snapshot().get("express_roots") or []))
            if not picked:
                return {"ok": False, "cancelled": True}
            return self._job(lambda: s.change_roots(picked, lang))
        if method == "rescan":
            return self._job(lambda: s.rescan(lang))
        if method == "pause":
            return self._changed(s.set_paused(member, bool(args.get("paused"))))
        if method == "add_place":
            # 「Express 位置」添加一个盘 / 文件夹（用户 10-24）：只认这里弹的原生选择框，args 里的路径不看
            places = s.snapshot().get("express_places") or s.snapshot().get("express_roots") or []
            picked = self._pick(t("browse_title", normalize(lang)), self._start(places))
            if not picked:
                return {"ok": False, "cancelled": True}
            return self._job(lambda: s.add_place(picked, lang))
        if method == "remove_place":
            path = str(args.get("path") or "")
            return self._job(lambda: s.remove_place(path, lang))
        if method == "place_channels":
            # 一个位置给哪几种成员读（11-07 共用电脑隔离）：只认位置清单里已有的位置
            path = str(args.get("path") or "")
            kinds = [str(item) for item in args.get("channels") or [] if isinstance(item, str)]
            return self._job(lambda: s.set_place_channels(path, kinds))
        if method == "remove":
            # 断开连接：先请服务端吊销本机这把密钥（device_leave，要连网），再删成员；做完由 _job 回界面线程重启各线程
            return self._job(lambda: s.disconnect(member))
        if method == "pick_folder":
            # 公司的「选择文件夹…」：args 里的路径一概不看，只认这里弹的原生选择框
            failed = s.pick_ready(self._page_host(), lang)
            if failed is not None:
                return failed
            current = [path for row in s.snapshot().get("members") or [] for path in row.get("folders") or []]
            picked = self._pick(t("folders_pick", normalize(lang)), self._start(current))
            if not picked:
                return {"ok": False, "cancelled": True}
            host = self._page_host()   # 选择框开着时页面可能换了：后台再核一次
            return self._job(lambda: s.pick_folder(picked, host, lang))
        if method == "add_folder":
            # 旧设置页（回退、旧服务端）的「添加文件夹…」：保留，判定口径同公司选文件夹（不许整块盘、系统位置、程序文件夹）
            current = self._folders(member)
            picked = self._pick(t("folders_pick", normalize(lang)), self._start(current))
            if not picked:
                return {"ok": False, "cancelled": True}
            program = program_folder()
            if program and (inside(picked, program) or inside(program, picked)):
                return {"ok": False, "message": t("folders_program", normalize(lang))}
            if plan.too_broad(picked):
                return {"ok": False, "message": t("folders_too_broad", normalize(lang))}
            if picked in current:
                return {"ok": True}
            return self._changed(s.set_folders(member, current + [picked], lang))
        if method == "remove_folder":
            path = str(args.get("path") or "")
            return self._changed(s.set_folders(member, [p for p in self._folders(member) if p != path], lang))
        if method == "autostart":
            return self._changed(s.set_autostart(bool(args.get("enabled"))))
        if method == "keep_awake":
            return self._changed(s.set_keep_awake(enabled=bool(args.get("enabled"))))
        if method == "keep_awake_on_battery":
            return self._changed(s.set_keep_awake(on_battery=bool(args.get("enabled"))))
        if method == "update":
            return self._changed(s.update())
        if method == "download_update":
            return s.download()
        if method == "logs":
            return s.open_logs()
        if method.startswith("operator_"):
            return self._operator(method, args, lang)
        if method == "mrerp_authorize":
            return self._mrerp_authorize(args, lang)
        if method in ("remote_state", "remote_enable", "remote_disable", "remote_disconnect", "remote_join"):
            return self._remote(method, args)
        if method == "cloud_pending":
            return self._cloud_pending()
        if method == "cloud_token":
            return self._cloud_token(args)
        if method in ("cloud_prefill", "cloud_pick_program", "cloud_connect", "cloud_disconnect", "cloud_forget", "cloud_status"):
            return self._cloud_settings(method, args, lang)
        if method in ("cloud_operator_authorize", "cloud_operator_forget"):
            return self._cloud_operator(method, args, lang)
        if method in ("cloud_pair_begin", "cloud_pair_status"):
            return self._cloud_pair(method, lang)
        if method in ("cloud_rescan", "cloud_add_place", "cloud_browse", "cloud_remove_place"):
            return self._cloud_command(method, args)
        if method == "window":
            # 对话页画的标题栏（同 Claude 桌面端）：最小化 / 最大化 / 关闭 / 拖动 / 缩放（gui_tomo.TomoWindow.window_action）
            window = self._window()
            return window.window_action(str(args.get("action") or ""), args) if window is not None else {"ok": False}
        return {"ok": False}

    def _operator(self, method: str, args: dict, lang: str) -> dict:
        """代录 Express（入口与直写分开，评估 §10）：批次进度、暂停 / 继续 / 停止 / 跳过、实时画面、授权登录。代录包按需导入，
        托盘不代录时这几个调用只读一份空清单。授权登录弹的是原生小窗，页面拿不到密码，只回成没成。"""
        if str(args.get("target") or "") == "mrerp" and method in ("operator_authorize", "operator_forget"):
            return self._mrerp_operator_login(method, args, lang)
        from .express_operator import host as operator_host

        current = operator_host.host()
        if method == "operator_state":
            from .express_operator import login_dialog

            state = {"ok": True, "batches": current.snapshots(), "login": login_dialog.stored(),
                     # 已授权的 Express 账户名（直写与代录都记这个人为录入人；不回密码）
                     "login_user": login_dialog.stored_user()}
            login = self._mrerp_login_module()
            if login is not None:
                # 这台电脑存了哪些 MR.ERP 连接的登录（只有连接号，第 2 步 mrerp_operator.login.stored）
                state["mrerp_logins"] = list(login.stored())
            return state
        if method == "operator_control":
            results = args.get("results") if isinstance(args.get("results"), dict) else None  # settle：站点对各张单的结论
            ok = current.control(str(args.get("batch") or ""), str(args.get("action") or ""), str(args.get("doc") or ""),
                                 results)
            return {"ok": ok}
        if method == "operator_frame":
            return {"ok": True, "png": current.frame(str(args.get("batch") or ""))}
        if method == "operator_show":
            return {"ok": current.show(str(args.get("batch") or ""))}
        if method == "operator_authorize":
            from .express_operator import login_dialog

            return {"ok": login_dialog.ask_and_store(normalize(lang), asker=self._ask_login)}
        if method == "operator_forget":
            from .express_operator import login_dialog

            return {"ok": login_dialog.forget()}
        return {"ok": False}

    def _remote(self, method: str, args: dict) -> dict:
        """远程控制的被控端（ADR-030）：这台电脑启用没启用、装到哪一步、正被谁控制。绑定与解绑由对话页找站点办。"""
        if self._remote_panel is None:
            from .remote_control.panel import Panel

            self._remote_panel = Panel(changed=self.changed.emit)
        panel = self._remote_panel
        if method == "remote_state":
            return panel.state()
        if method == "remote_join":
            return self._job(lambda: panel.join(str(args.get("site") or ""), str(args.get("token") or "")))   # 要读写本机文件
        if method == "remote_disconnect":
            return self._job(panel.disconnect)   # 关要等组件答话：不占界面线程
        return self._job(panel.enable if method == "remote_enable" else panel.disable)

    @staticmethod
    def _mrerp_login_module():
        """第 2 步代录 MR.ERP 的本机登录（``mrerp_operator.login``）；这一版没有这个包、或 MR.ERP 代录开关没开（默认）回 None，
        与没有执行层时一样诚实回不支持，不导入执行层。"""
        from .payload_contract import mrerp_operator_enabled

        if not mrerp_operator_enabled():
            return None
        try:
            from .mrerp_operator import login  # type: ignore[import-not-found]
        except ImportError:
            return None
        return login

    def _mrerp_operator_login(self, method: str, args: dict, lang: str) -> dict:
        """实操页「MR.ERP 登录」（第 2 步）：``{target: "mrerp", url, connection}`` 交给 ``mrerp_operator.login`` 的
        ``ask_and_store`` / ``forget``（只存本机，站点那份走 ``mrerp_authorize``）。这一版没有那个包：诚实回不支持。"""
        login = self._mrerp_login_module()
        if login is None:
            return {"ok": False, "code": "unsupported"}
        url, connection = str(args.get("url") or ""), str(args.get("connection") or "")
        if method == "operator_authorize":
            return {"ok": bool(login.ask_and_store(url, connection, normalize(lang), asker=self._ask_login))}
        return {"ok": bool(login.forget(url, connection))}

    def _mrerp_authorize(self, args: dict, lang: str) -> dict:
        """MR.ERP 登录在 CC 里授权（ADR-026 第 7 条）：收票与「连接 MR.ERP」弹窗里输的用户名、密码（11-23，地址一概不看），对话页
        必须是这台电脑连着的站点；在后台交给站点、再存本机（``mrerp_login.authorize``）。旧对话页只带票：经 ``ask_login`` 弹原生
        小窗收。用户名、密码只给了一样不收。回 ``{ok}`` 或 ``{ok: false, code | cancelled}``，从不回密码、不写日志。"""
        from . import mrerp_login

        ticket = str(args.get("ticket") or "")
        if not mrerp_login.valid_ticket(ticket):
            return {"ok": False, "code": "login_invalid"}
        username, password = args.get("username"), args.get("password")
        args = None   # 不再留着页面交来的密码
        typed = username is not None or password is not None
        if typed and not (isinstance(username, str) and username and isinstance(password, str) and password):
            return {"ok": False, "code": "login_invalid"}
        member = self._settings.member_for(self._page_host())
        if member is None:
            return {"ok": False, "code": "not_connected"}
        found = (username, password) if typed else self._ask_login(normalize(lang), "mrerp_login_title", "")
        username = password = None
        if found is None:
            return {"ok": False, "cancelled": True}
        site, backend_url, token = member
        username, password = found
        found = None
        return self._job(lambda: mrerp_login.authorize(site=site, backend_url=backend_url, token=token, ticket=ticket,
                                                       username=username, password=password))

    def _has_cloud(self) -> bool:
        try:
            store = self._cloud_links()
            return bool(store is not None and store.links)
        except Exception:
            log.exception("读本机的云端连接失败")
            return False

    def _cloud_pending(self) -> dict:
        """本站还没登记的云端电脑（设备密钥 + 设备名），只交给这台电脑连着的站点自己的对话页。"""
        member = self._settings.member_for(self._page_host())
        if member is None:
            return {"ok": False, "code": "not_connected"}
        store = self._cloud_links()
        if store is None:
            return {"ok": True, "links": []}
        return {"ok": True, "links": [{"host": link.host, "device": {"key": store.device_key(link.host),
                                                                     "name": link.device_name}}
                                      for link in store.pending(member[0])]}

    def _cloud_token(self, args: dict) -> dict:
        """对话页登记云端电脑后交回的令牌：通道与本站成员相同才存（link_store，只存本机）。从不回令牌。"""
        from . import channel

        member = self._settings.member_for(self._page_host())
        if member is None:
            return {"ok": False, "code": "not_connected"}
        site, backend_url, own_token = member
        token = str(args.get("token") or "")
        if not channel.known(token) or channel.of_token(token) != channel.of_token(own_token):
            return {"ok": False, "code": "token_invalid"}
        store = self._cloud_links()
        host = str(args.get("host") or "")
        if store is None or store.get(host) is None:
            return {"ok": False, "code": "not_found"}
        store.set_token(host, site, backend_url, token)
        running = self._cloud_host
        if running is not None and running.host == store.get(host).host:
            try:
                running.publish_members()   # 云端那份 CC 马上为这个站点建成员（D3）
            except Exception:
                log.exception("下发云端成员失败（下次换会话时补发）")
        return {"ok": True}

    def _cloud_command(self, method: str, args: dict) -> dict:
        """「重新查找」「添加文件夹」（D4）：交云端那份 CC 去做（经 ctl，宿主 ``request``），回编号；结果随下一份 ``cloud_status``
        的 ``places`` / ``cloud.scan`` / ``cloud.add``（编号对上）回来。宿主没起回 ``not_running``；手填路径太长回 ``invalid``。"""
        host = self._cloud_host
        if host is None or not getattr(host, "running", False):
            return {"ok": False, "code": "not_running"}
        kind = {"cloud_rescan": "rescan", "cloud_add_place": "add_place", "cloud_browse": "browse",
                "cloud_remove_place": "remove_place"}[method]
        if kind in ("browse", "remove_place") and getattr(host, "cloud_state", None) is None:
            # 「添加文件夹」弹窗看目录、文件夹行移除（12-17）：云端那份 CC 没报过状态时不发（弹窗照未就绪显示，不拿旧结果冒充现状）
            return {"ok": False, "code": "not_ready"}
        payload = {}
        if kind in ("add_place", "browse", "remove_place"):
            path = str(args.get("path") or "").strip()
            if (kind != "browse" and not path) or len(path) > 260:
                return {"ok": False, "code": "invalid"}
            payload = {"path": path}
        try:
            item_id = host.request(kind, payload)
            if kind == "browse":
                # 等云端回这一层最多 BROWSE_WAIT 秒：到点没回，cloud_status 按 timeout 回给弹窗（页面不自己计时）
                self._browse_wait = (item_id, time.monotonic() + BROWSE_WAIT)
                self._later(int(BROWSE_WAIT * 1000) + 200, self.changed.emit)
        except Exception as exc:
            log.info("发云端命令失败：%s", type(exc).__name__)
            return {"ok": False, "code": "not_running"}
        if getattr(host, "cloud_state", None) is None and not self._cloud_step:
            # 云端那份 CC 还没报过状态（没装好 / 还没起来）：命令放进 ctl 了，但要等它起来才做。行上照现有「查找账套」显示，
            # 不让人点了没反应（12-16 真机）；云端报来状态时清掉（`cloud_status`），迟迟不报由 2 分钟那次核查换成需先注销
            self._set_cloud_step("finding")
        return {"ok": True, "id": item_id}

    def _cloud_operator(self, method: str, args: dict, lang: str) -> dict:
        """云端代录的 Express 登录：授权 = 收用户名和密码（页面「代录登录」弹窗交来，旧页面弹原生小窗）、只存桥本机；取消授权 =
        删本机这条并请云端删。回包从不含密码、不写日志。"""
        from .cloud_link import cred_handoff

        try:
            connection = cred_handoff.connection_of(args.get("connection") or "default")
        except cred_handoff.Refused:
            return {"ok": False, "code": "invalid"}
        store = self._cloud_links()
        link = store.links[0] if store is not None and store.links else None   # 一个桥最多一条云端连接
        if link is None:
            return {"ok": False, "code": "not_found"}
        target = cred_handoff.bridge_target(link.host, connection)
        if method == "cloud_operator_authorize":
            typed = args.get("inline") is True
            username, password = (args.get("username"), args.get("password")) if typed else (None, None)
            args = None   # 不再留着页面交来的密码
            if typed and not (isinstance(username, str) and username.strip() and isinstance(password, str) and password):
                return {"ok": False, "code": "invalid"}
            # 「代录登录」（D5）：页面弹窗里填的就用；旧页面弹原生小窗
            found = (username.strip(), password) if typed else self._ask_login(normalize(lang), "op_login_title", "")
            username = password = None
            if not found:
                return {"ok": False, "cancelled": True}
            user, password = found
            found = None
            try:
                self._cloud_cred_store(target, user, password)
            except Exception as exc:
                log.warning("存云端代录登录失败 · 连接=%s: %s", connection, type(exc).__name__)
                return {"ok": False, "code": "credential_failed"}
            finally:
                password = ""
            log.info("云端代录登录已授权 · 连接=%s", connection)
            return {"ok": True}
        try:
            removed = bool(self._cloud_cred_forget(target))
        except Exception as exc:
            log.warning("删云端代录登录失败 · 连接=%s: %s", connection, type(exc).__name__)
            removed = False
        host = self._cloud_host
        if host is not None and getattr(host, "host", "") == link.host and getattr(host, "running", False):
            try:
                host.request_forget(connection)
            except Exception as exc:
                log.warning("请云端删登录失败（下次起连接补发） · 连接=%s: %s", connection, type(exc).__name__)
                self._cloud_forgets.add(connection)
        else:
            self._cloud_forgets.add(connection)
        log.info("云端代录登录已取消授权 · 连接=%s", connection)
        return {"ok": True, "removed": removed}

    def _cloud_operator_saved(self) -> bool:
        """桥上存着这条云端连接的实操登录（只看在不在，不读内容）。"""
        store = self._cloud_links()
        link = store.links[0] if store is not None and store.links else None
        if link is None:
            return False
        try:
            from .cloud_link import cred_handoff

            return bool(self._cloud_cred_exists(cred_handoff.bridge_target(link.host, "default")))
        except Exception:  # noqa: BLE001 - 不是 Windows / 读不了：当没存
            return False

    def _forget_cloud_operator(self, host_name: str) -> None:
        """「删除连接」时连带删桥上存的实操登录（与「断开」不删一致：都只在删除连接时删）。"""
        from .cloud_link import cred_handoff

        self._cloud_forgets.discard("default")
        self._cloud_cred_forget(cred_handoff.bridge_target(host_name, "default"))

    # ---- 段 ③ a：云端 CC 首次自动安装（路径 A：安装连接指定启动程序，不发键） ----
    def _link_seen(self, name: str) -> bool:
        try:
            store = self._cloud_links()
            link = store.get(name) if store is not None else None
        except Exception:  # noqa: BLE001
            return False
        return bool(getattr(link, "cloud_seen", False))

    def _link_may_hold_cloud(self, name: str) -> bool:
        """这条连接的云端可能装着我们的东西（「移除」用）：报到过的算；旧版（1.12.49 及以前）写的连接没有这一项、读成 None，说不清
        装没装过，也算（认不清不当没装过）。刚存、还没报到过的连接记的是 False，不算。别处（换会话、等回音）仍只认报到过的。"""
        try:
            store = self._cloud_links()
            link = store.get(name) if store is not None else None
        except Exception:  # noqa: BLE001
            return False
        return link is not None and getattr(link, "cloud_seen", False) is not False

    def _first_install(self, host, by_person: bool) -> bool:
        """这条连接的云端 CC 从没报过状态、这一轮会自动装：第一次连接直接走安装连接（11-30 真机：先建的平常会话装完后
        被重连回去，启动文件夹的 CC.lnk 不会在里面执行，云端 CC 起不来）。"""
        name = getattr(host, "host", "")
        if not name or not callable(getattr(host, "run_install_program", None)):
            return False
        if name in self._auto_install_tried and not by_person:
            return False
        try:
            store = self._cloud_links()
            link = store.get(name) if store is not None else None
        except Exception:  # noqa: BLE001 - 读不到就按平常连接
            return False
        seen = getattr(link, "cloud_seen", True) if link is not None else True
        if seen:
            return False
        if seen is False:   # 1.12.30 起建的连接、云端 CC 还没报过（首装、首装没成后人点重试）：直接走安装连接
            return True
        # None：1.12.30 之前的版本建的连接，没有这一项（11-30 真机：装上 1.12.30 一连上就起了安装连接，云端明明装着 CC 在跑）。
        # 隧道盘 cc\ 放过安装文件就说明以前装过：走平常连接，等云端报状态（报了就记 cloud_seen），迟迟不报再按原来的处理。
        # 只对这类旧连接这样认：新连接首装没成时 cc\ 也在，不能据此当成装好了
        from pathlib import Path

        try:
            placed = (Path(str(getattr(host, "root", "") or "")) / "cc" / "cloud.json").is_file()
        except OSError:
            placed = False
        return not placed

    def _start_auto_install(self, host, by_person: bool = False, fresh: bool = False) -> None:
        """（界面线程）连上云端、云端那份 CC 还没报过状态时，替人装：等连上 → 再等云端报状态 → 备好 cc\\ → 拿令牌 →
        断开后单开一次「安装连接」，让远端登录后直接跑安装命令（``CloudHost.run_install_program``，不经桌面外壳、不发键、
        不抢前台）→ 等配对回执 → 回到平常的连接。每台主机本进程自动只试一次，人点「连接 / 重新连接」再试（12-16）；拿不到配对回执记 ``install_blocked``（页面显示需服务商处理）。"""
        name = getattr(host, "host", "")
        if not name or getattr(host, "cloud_state", None) is not None \
                or not callable(getattr(host, "run_install_program", None)):
            return
        if name in self._auto_install_tried and not by_person:
            return
        if self._link_seen(name):
            # 云端 CC 报到过的连接不再自动装（被服务商清掉 / 换了云端账号时由人用「···」→ 云端安装命令）；连上后迟迟不报到，
            # 页面显示需先注销云端登录（11-30 主会话）
            self._later(int((AUTO_INSTALL_CONNECT_WAIT + AUTO_INSTALL_START_WAIT) * 1000), lambda: self._check_cloud_started(host))
            return
        self._retry_by_person.discard(name)
        self._auto_install_tried.add(name)
        self._auto_installing = name
        self._auto_install_host = host
        deadline = time.monotonic() + AUTO_INSTALL_CONNECT_WAIT
        reported_by: list = []   # 连上后等云端报状态的截止时刻（连上那一刻才定）
        log.info("云端自动安装 · 开始 · 主机=%s", name)

        def tick() -> None:
            if self._cloud_host is not host or getattr(host, "cloud_state", None) is not None:
                return self._end_auto_install(host, "skipped")
            if fresh:   # 还没连：隧道盘已映射就直接备包、起安装连接
                if not getattr(host, "drive", ""):
                    return self._end_auto_install(host, "not_connected")
                self._set_cloud_step("preparing")
                return self._job(lambda: self._package_step(self._cloud_prepare, host.root, name) or {"ok": True},
                                 after=lambda result: self._auto_install_send(host, result))
            if not (_host_connected(host) and getattr(host, "drive", "")):
                if time.monotonic() < deadline:
                    return self._later(AUTO_INSTALL_TICK_MS, tick)
                self._install_when_connected = name   # 没起过安装连接：连上了再装
                return self._end_auto_install(host, "not_connected")
            if not reported_by:
                reported_by.append(time.monotonic() + self._auto_install_report_wait)
            if time.monotonic() < reported_by[0]:
                return self._later(AUTO_INSTALL_TICK_MS, tick)   # 已装好的云端 CC 这段时间里会报来状态 → 上面 skipped
            self._set_cloud_step("preparing")
            self._job(lambda: self._package_step(self._cloud_prepare, host.root, name) or {"ok": True},
                      after=lambda result: self._auto_install_send(host, result))

        tick()

    def _auto_install_send(self, host, result: dict) -> dict:
        """（界面线程）cc\\ 备好了：生成令牌、起安装连接，再等配对回执。命令（含令牌）只在这里的局部变量里，不进日志、不落盘。"""
        if not result.get("ok") or self._cloud_host is not host:
            self._end_auto_install(host, str(result.get("code") or "prepare_failed"))
            return result
        if getattr(host, "cloud_state", None) is not None:   # 备 cc\ 的时候云端报来了：已装好，不装
            self._end_auto_install(host, "skipped")
            return result
        try:
            from .cloud_link.cloud_package import install_command
            from .cloud_link.device_pairing import INSTALL_TOKEN_TTL

            self._install_got_in = None
            ticket = host.begin_pairing("", ttl=INSTALL_TOKEN_TTL)
            started = host.run_install_program(install_command(str(host.drive or ""), ticket.token, logoff=True))
            ticket = None
        except Exception as exc:
            log.warning("云端自动安装没能开始：%s", type(exc).__name__)
            self._end_auto_install(host, "not_running")
            return result
        if not started:
            self._end_auto_install(host, "not_running")
            return result
        self._set_cloud_step("installing")
        self._auto_install_wait(host)
        return result

    def _install_later(self, host) -> bool:
        """安装命令没跑成是因为那次没登录上：不替它换连接（换一次就多交一次密码，D-232），已连上就接着装，没连上的照自己的次序重试、
        连上了再装。每台主机只接一回，再不成回 False、照原来的结果写。"""
        name = getattr(host, "host", "")
        if name in self._install_again:
            return False
        self._install_again.add(name)
        connected = _host_connected(host)
        self._end_auto_install(host, "not_connected")
        if connected:
            self._later(0, lambda: self._cloud_host is host and self._start_auto_install(host, by_person=True))
        else:
            self._install_when_connected = name
        return True

    def _install_now_connected(self, snapshot) -> None:
        """上一轮自动安装时一次都没登录上：现在连上了，接着装。"""
        from .cloud_link.session import State

        host = self._cloud_host
        if host is None or getattr(snapshot, "state", None) is not State.CONNECTED:
            return
        if getattr(host, "install_connection", False) is True:
            self._install_got_in = host
        if self._install_when_connected != host.host:
            return
        self._install_when_connected = ""
        self._later(0, lambda: self._cloud_host is host and self._start_auto_install(host, by_person=True))

    def _auto_install_wait(self, host) -> None:
        """（界面线程）安装连接起了：每 2 秒看一次配对，成了或超时都回到平常的连接；没成记 ``install_blocked``。"""
        deadline = time.monotonic() + AUTO_INSTALL_PAIR_WAIT
        logged: list = []   # 安装连接登录上的时刻（握手从这一刻算）

        def check() -> None:
            if self._cloud_host is not host:
                return self._end_auto_install(host, "stopped")
            if _install_outcome(host) == "running":   # 脚本看到本用户已有在跑的云端 CC：没重新配对，当作装好了
                return self._end_auto_install(host, "running")
            state = str((host.pairing_status() or {}).get("state") or "")
            if state != "answered" and state != "paired" and not _install_greeted(host):
                now = time.monotonic()
                if _host_connected(host) and getattr(host, "install_connection", True) is False and \
                        self._install_got_in is not host and self._install_later(host):
                    return   # 带安装命令的那次没登录上，连上的是窗口自己重试的平常连接：里面没有安装脚本，等不到握手
                if not logged and _host_connected(host):
                    logged.append(now)
                if logged and now - logged[0] >= AUTO_INSTALL_HELLO_WAIT:
                    return self._end_auto_install(host, "no_handshake")
            if state in ("answered", "waiting") and self._cloud_step != "pairing":
                self._set_cloud_step("pairing")
            if state == "paired":
                return self._end_auto_install(host, "paired")
            if state == "failed" or time.monotonic() >= deadline:
                if not logged and self._install_got_in is not host and not _install_greeted(host) and self._install_later(host):
                    return   # 一次都没登录上（主机慢、断网）：不是服务商不放行
                return self._end_auto_install(host, state or "timeout")
            self._later(AUTO_INSTALL_TICK_MS * 2, check)

        check()

    def _set_cloud_step(self, step: str) -> None:
        self._cloud_step = step
        self.changed.emit()

    def _end_auto_install(self, host, outcome: str) -> None:
        if self._auto_installing != getattr(host, "host", "") or \
                (self._auto_install_host is not None and self._auto_install_host is not host):
            return   # 已经结束过（或已是同一主机新起的一轮）（例如停住时关窗那里先结束了），等待里的计时器随后再来不重复收尾
        log.info("云端自动安装 · 结束 · 主机=%s 结果=%s", getattr(host, "host", ""), outcome)
        self._auto_installing = ""
        self._auto_install_host = None
        # 配好了：云端 CC 起来后去找账套，直到它报来状态（cloud_status 里清掉）；起过安装连接却没配上：服务商那边不放行连接时
        # 启动程序（或同账号的旧会话接走了这次连接）→ 页面显示需服务商处理，「···」里留「云端安装命令」给看得到桌面的人手动用
        self._cloud_step = "finding" if outcome == "paired" else ""
        if outcome in ("timeout", "failed"):
            self._install_blocked.add(getattr(host, "host", ""))
        if outcome == "no_handshake":   # 脚本没跑：先注销云端旧会话；人下次点连接时再试
            self._install_logoff.add(getattr(host, "host", ""))
            self._retry_by_person.add(getattr(host, "host", ""))
        if outcome == "running":
            self._remember_seen(getattr(host, "host", ""))   # 云端已装着、在跑：之后只建平常连接
            cancel = getattr(host, "cancel_pairing", None)
            if callable(cancel):
                try:
                    cancel()   # 这次发出的配对令牌没用上：作废，不让它挂到过期
                except Exception:
                    log.exception("作废云端配对令牌失败")
        if outcome in ("paired", "running") and self._cloud_host is host:
            self._resume_after_logoff(host)
            self._later(int(AUTO_INSTALL_START_WAIT * 1000), lambda: self._check_cloud_started(host))
        elif outcome in ("timeout", "failed", "no_handshake") and self._cloud_host is host:
            self._resume(host)
        elif self._cloud_host is host and _host_idle(host):
            try:
                host.connect_now()   # 首装没起安装连接（备包失败、窗口不支持……）：照常连
            except Exception:
                log.exception("云端连接失败")
        self.changed.emit()

    def _check_cloud_started(self, host) -> None:
        """（界面线程）装好后回到平常连接 :data:`AUTO_INSTALL_START_WAIT` 秒，云端 CC 还没报状态：平常连接多半重连回了装之前就登录着的
        会话（启动文件夹的 CC.lnk 只在新登录时执行）→ 页面显示需先注销云端登录；注销后人点「重新连接」新登录一次即可。"""
        if self._cloud_host is not host or getattr(host, "cloud_state", None) is not None:
            return   # 已报到 / 宿主换了：不提示
        if not _host_connected(host):   # 人断开了 / 还没连上：不提示，也不再写着「查找账套」（那样行上没有「重新连接」，D-232）
            if self._cloud_step == "finding":
                self._set_cloud_step("")
            return
        name = getattr(host, "host", "")
        log.info("云端 CC 装好后没报到，提示先注销云端登录 · 主机=%s", name)
        self._install_logoff.add(name)
        if self._cloud_step == "finding":
            self._cloud_step = ""
        self.changed.emit()

    def _resume(self, host) -> None:
        try:
            host.resume_connection()   # 安装连接结束 → 回到平常的连接
        except Exception:
            log.exception("云端回到平常连接失败")

    def _resume_after_logoff(self, host) -> None:
        """（界面线程）配好了：安装脚本带 -Logoff，接着会注销安装会话；等它自己断开（最多 :data:`AUTO_INSTALL_LOGOFF_WAIT` 秒）
        再回平常连接——提前断开会让安装会话只是断开不注销（11-30 真机：云端 CC 留在那个会话里、够不到隧道）。"""
        deadline = time.monotonic() + AUTO_INSTALL_LOGOFF_WAIT

        def check() -> None:
            if self._cloud_host is not host:
                return
            if _install_outcome(host) == "kept":
                # 脚本的护栏判定这不是刚新建的安装会话（不是刚登录的 / 有业务程序）：没注销、也没在里面起 CC（CC.lnk 已建好）；
                # 回平常连接，页面提示需先注销云端登录——注销后新登录一次，CC.lnk 拉起云端 CC
                name = getattr(host, "host", "")
                log.info("云端安装会话不是新建的，脚本没注销，提示先注销云端登录 · 主机=%s", name)
                self._install_logoff.add(name)
                if self._cloud_step == "finding":
                    self._cloud_step = ""
                self.changed.emit()
                return self._resume(host)
            if _host_connected(host) and time.monotonic() < deadline:
                return self._later(AUTO_INSTALL_TICK_MS, check)
            if _host_connected(host):
                log.info("云端安装会话 %d 秒内没注销，照常回平常连接 · 主机=%s", int(AUTO_INSTALL_LOGOFF_WAIT),
                         getattr(host, "host", ""))
            self._resume(host)

        check()

    def _cloud_pair(self, method: str, lang: str) -> dict:
        """设备密钥的一次性配对：查状态（不含令牌）/ 先在后台备好隧道盘 ``cc\\``，再生成令牌（回 job）。宿主没起回 ``not_running``。"""
        host = self._cloud_host
        if host is None or not getattr(host, "running", False):
            return {"ok": False, "code": "not_running"}
        if method == "cloud_pair_status":
            return {"ok": True, **host.pairing_status()}
        root, name = host.root, host.host

        def work() -> dict:
            return self._package_step(self._cloud_prepare, root, name) or {"ok": True}

        return self._job(work, after=lambda result: self._after_cloud_package(result, lang))

    def _package_step(self, step, root, name) -> Optional[dict]:
        """（后台）准备 / 重放 ``cc\\``：成功回 None，失败回 ``{ok: false, code}``。日志只有状态码。"""
        with self._cloud_package_lock:
            try:
                step(root, name)
            except Exception as exc:
                code = str(getattr(exc, "code", "") or "write_failed")
                log.warning("准备隧道盘 cc 目录失败：%s", code)
                return {"ok": False, "code": code}
        return None

    def _after_cloud_package(self, result: dict, lang: str) -> dict:
        """（界面线程）``cc\\`` 备好了才生成令牌，回令牌、过期时间、隧道盘符与那一行命令；令牌与命令不进日志。"""
        self._cloud_package_code = "" if result.get("ok") else str(result.get("code") or "")
        if not result.get("ok"):
            return result
        host = self._cloud_host
        if host is None or not getattr(host, "running", False):
            return {"ok": False, "code": "not_running"}
        try:
            ticket = host.begin_pairing(normalize(lang))
            drive = str(host.drive or "")
            from .cloud_link.cloud_package import install_command

            command = install_command(drive, ticket.token)
        except Exception as exc:
            log.warning("生成云端配对令牌失败：%s", type(exc).__name__)
            return {"ok": False, "code": "not_running"}
        log.info("云端配对令牌已生成")
        return {"ok": True, "token": ticket.token, "expires": ticket.expires, "drive": drive, "command": command}

    def _refresh_cloud_package(self, host) -> None:
        """（界面线程，起宿主之后）``cc\\`` 里的包齐着就在后台看一次发布清单，版本变了才重放。缺了清单或包而云端那份 CC 报到过，照样
        备一次——不然云端再也升不了级，页面上也没有补救入口（D-161，12-27 真机）；没报到过的什么都不做，首装时自己会备。"""
        root = getattr(host, "root", None)
        if root is None:
            return
        from pathlib import Path

        from .cloud_link import cloud_package

        name = host.host
        step = self._cloud_refresh
        if not cloud_package.whole(Path(root)):
            if self._link_seen(name):
                log.info("云端安装包不齐，重新准备 · 主机=%s", name)
                step = self._cloud_prepare
            elif not (Path(root) / "cc" / "cloud.json").is_file():
                return

        def finished(result) -> None:
            code = str((result or {}).get("code") or "")
            if code != self._cloud_package_code:
                self._cloud_package_code = code
                self.changed.emit()

        self._probes.spawn("cloud_package", lambda: self._package_step(step, root, name) or {"ok": True},
                           finished)

    def _cloud_settings(self, method: str, args: dict, lang: str) -> dict:
        """「云端 Express」一行的四个动作。``cloud_connect`` 只收地址与预填的账号（args 里的密码一概不看）：地址不合规直接回，
        合规才在界面线程弹原生小窗收账号和密码，再在后台存本机凭据与连接配置（回 job）；删连接要连网吊销令牌，也在后台。"""
        from .cloud_link import settings_link

        if method == "cloud_prefill":
            return settings_link.prefill(self._cloud_links(), self._session_rdp(), self._cloud_program)
        if method == "cloud_pick_program":
            return self._cloud_pick_program()
        if method == "cloud_status":
            host = self._cloud_host
            result = settings_link.status(self._cloud_links(), self._cloud_session(),
                                          getattr(host, "cloud_state", None) if host is not None else None,
                                          halted=self._cloud_halted if host is None else None)
            aside = getattr(host, "aside", False) is True
            if aside:
                # 让开着：云端 CC 还经会计那条连接领着单就是「已连接」，听不到它就写账号已在别处登录
                heard = not host.unanswered() and not host.silent()
                result["state"] = settings_link.CONNECTED if heard else settings_link.REPLACED
            if self._cloud_package_code:
                result["package"] = self._cloud_package_code
            self._browse_timed_out(result)
            # 「删除连接」（cloud_forget，11-28 用户：断开只断开，「重新登录」仍免输；删凭据是单独的明确动作）：cloud_disconnect
            # 只停连接、留着连接记录与已存密码（启动不自动连）；cloud_forget 停连接并删连接记录、远程桌面密码与实操登录。
            # 同其它云端动作不进 FEATURES，页面看这一项决定出不出「删除连接」
            result["forget"] = True
            # 连接弹窗里「实操登录」两格（⑤，11-28 用户：一个弹窗一次输完）：存过就显示圆点，空着点「连接」不动它
            result["operator_remembered"] = self._cloud_operator_saved()
            if self._auto_installing:
                result["installing"] = True   # 桥在替人装云端 CC：页面别自己点 cloud_pair_begin（会让桥的令牌作废）
            if self._cloud_step == "finding" and host is not None and getattr(host, "cloud_state", None) is not None:
                self._cloud_step = ""   # 云端 CC 报来状态（账套已找过）：这一步完了
            if self._cloud_step:
                result["step"] = self._cloud_step
            silent, unanswered = getattr(host, "silent", None), getattr(host, "unanswered", None)
            if callable(silent) and not aside and not self._auto_installing and not self._cloud_step and \
                    (getattr(host, "cloud_state", None) is not None or self._link_seen(host.host)):
                if silent():
                    result["silent"] = True   # 远程桌面连着、云端 CC 没动静：页面照电脑离线写「连接中断」，给「重新连接」（12-22）
                elif result.get("state") == settings_link.CONNECTED and host.host not in self._install_logoff and \
                        callable(unanswered) and unanswered():
                    result["state"] = settings_link.CONNECTING   # 云端 CC 还没回第一声：远程桌面通了也不算连上（D-64）
            if host is not None and host.host in self._install_logoff:
                if getattr(host, "cloud_state", None) is not None:
                    self._install_logoff.discard(host.host)
                else:
                    result["install_logoff"] = True
            elif host is None and result.get("state") == "replaced" and \
                    str((result.get("link") or {}).get("host") or "") in self._install_logoff:
                # 挂着需先注销时被挤（多半是人按提示用服务商登录程序进去注销）：页面仍写需先注销，不写成账号已在别处登录（12-18）
                result["install_logoff"] = True
            if str((result.get("link") or {}).get("host") or "") in self._cloud_unremoved:
                result["remove_failed"] = True   # 点过「移除」，云端上装的东西没删成：连接留着，页面写没移除（12-27 整批审查 C3）
            if host is not None and host.host in self._install_blocked:
                if getattr(host, "cloud_state", None) is not None:
                    self._install_blocked.discard(host.host)   # 有人手动装好了：云端报来状态
                else:
                    result["install_blocked"] = True
            return result
        if method in ("cloud_disconnect", "cloud_forget"):
            # 「断开」只停连接、留着连接记录与已存密码（重新登录免输，启动不自动连）；「删除连接」（cloud_forget）停了再删连接记录、
            # 远程桌面密码与实操登录（11-28 用户：删凭据是单独的明确动作）
            forget = method == "cloud_forget"
            # 段 ③「移除」：还连着时先在后台请云端删我们装的东西、等回执（最多 20 秒，cloud_host.uninstall_cloud），
            # 再回界面线程关窗即断开、停中转、撤隧道盘，最后后台删连接。「断开」只断开、云端的安装留着（11-30 主会话：以 11-28
            # 「断开只断开」为准，11-24 的断开连带删作废）。
            # 云端没删成（没回执、回了失败、此刻没连着而云端装过）不算移除（12-27 整批审查 C3 / O1）：本机的连接一删就再没有通道请
            # 云端删，装的东西与它存的凭据会留在服务商主机上。所以这时什么都不停、不删，回 cloud_not_removed，页面照实写，人重新
            # 连接后再点。说过一次之后再点仍没删成（主机再也连不上）才只删本机这边，不让连接永远删不掉。
            held: dict = {}
            host = self._cloud_host
            name = str(getattr(host, "host", "") or "") if host is not None else ""
            if not name:
                try:
                    name = next((link.host for link in self._cloud_links().links), "")
                except Exception:  # noqa: BLE001 - 读不到连接记录：按没有连接走
                    name = ""
            # 云端回 busy（另一份正在写单，``cloud_self.BUSY``）是明确在线、这会儿不能删：照实写未移除，但不算「说过一次」——
            # 它还在写时再点多少次都不只删本机这边，写完了再点就删成
            told = name in self._cloud_unremoved and name not in self._cloud_busy

            def stop_here() -> None:
                self._cloud_halted = None
                held["store"], held["session"] = None, None   # 下面任一步出错，后台照样按「没有连接」收尾而不是 KeyError
                if self._cloud_host is not host:
                    held["replaced"] = True   # 等回执的 20 秒里人又点了「连接」：以后点的为准，新起的不停、连接不删
                    return
                busy = held.get("cloud") == CLOUD_BUSY
                if forget and held.get("asked") and held.get("cloud") not in CLOUD_REMOVED and (busy or not told):
                    held["kept"] = True       # 云端没删成，头一次（或它正忙着写单）：留着不动
                    if not busy:
                        self._cloud_busy.discard(name)          # 真没删成：从这一次起算「说过一次」
                    elif name not in self._cloud_unremoved:
                        self._cloud_busy.add(name)              # 到现在只是它在忙
                    self._cloud_unremoved.add(name)
                    log.info("云端没移除成，连接留着 · 主机=%s 结果=%s", name, held.get("cloud") or "-")
                    return
                try:
                    self._stop_cloud_host()
                    self._cloud_package_code = ""
                finally:
                    held["store"], held["session"] = self._cloud_links(), self._cloud_session()
                if host is None:
                    self._cloud_release_stale(held["store"])   # 没连着就断开：上次强行结束留下的隧道盘也撤掉
                if forget:
                    self._cloud_unremoved.discard(name)
                    self._cloud_busy.discard(name)
                    self._forget_install_marks(host, held["store"])

            def work() -> dict:
                if held.get("replaced"):
                    return {"ok": True}
                if held.get("kept"):
                    return {"ok": False, "code": "cloud_not_removed"}
                return settings_link.disconnect(held["store"], held["session"],
                                                forget_operator=self._forget_cloud_operator if forget else None)

            def ask_cloud() -> None:
                held["asked"] = True
                held["cloud"] = host.uninstall_cloud()

            if forget and host is not None and getattr(host, "running", False) and hasattr(host, "uninstall_cloud"):
                return self._job(work, prelude=ask_cloud, between=stop_here)
            if forget and name and not told and self._link_may_hold_cloud(name):
                # 没连着、云端装过：没有通道请它删
                self._cloud_unremoved.add(name)
                log.info("没连着云端，云端装的东西没法移除，连接留着 · 主机=%s", name)
                return self._job(lambda: {"ok": False, "code": "cloud_not_removed"})
            stop_here()
            return self._job(work)
        if method == "cloud_connect":
            return self._cloud_connect(settings_link, args, lang)
        return {"ok": False}

    def _forget_install_marks(self, host, store) -> None:
        """「移除」后这台主机按新连接算：本进程里记的「试过自动安装 / 待人点重试 / 需服务商处理 / 需先注销」一并清掉（12-16 真机：
        移除后重填连接，同一进程里不再首装，要重启 CC）。"""
        names = {str(getattr(host, "host", "") or "")}
        try:
            names |= {link.host for link in (store.links if store is not None else ())}
        except Exception:  # noqa: BLE001 - 读不到连接记录就只清当前宿主那台
            pass
        for marks in (self._auto_install_tried, self._retry_by_person, self._install_blocked, self._install_logoff,
                      self._logoff_retried, self._install_again):
            marks.difference_update(names)

    def _browse_timed_out(self, result: dict) -> None:
        """「添加文件夹」弹窗等的那一层目录到点没回（云端那份 CC 旧版不认这条命令、云端卡住）：回包里换成 ``timeout``。"""
        waiting = getattr(self, "_browse_wait", None)
        cloud = result.get("cloud") if isinstance(result.get("cloud"), dict) else None
        if not waiting or cloud is None:
            return
        item_id, deadline = waiting
        if (cloud.get("browse") or {}).get("id") == item_id:
            self._browse_wait = None
        elif time.monotonic() >= deadline:
            cloud["browse"] = {"id": item_id, "code": "timeout", "path": "", "entries": []}

    def _cloud_pick_program(self) -> dict:
        """（界面线程）连接弹窗「选择… / 更换…」：弹原生选文件框选服务商日常用的登录程序（只收 .exe），启动它一次（不拆、不解密、
        不传任何参数），再盯本机 ``Session.rdp``：出现或变了就通知页面重取预填（地址 / 端口 / 域从它读）。页面交来的路径一概不看。"""
        from pathlib import PureWindowsPath

        current = self._cloud_program or next((link.program for link in getattr(self._cloud_links(), "links", None) or ()
                                               if getattr(link, "program", "")), "")
        start = str(PureWindowsPath(current).parent) if current else ""
        picked = str(self._pick_program(start) or "")
        if not picked:
            return {"ok": False, "cancelled": True}
        if not picked.lower().endswith(".exe") or len(picked) > 260 or _own_program(picked):
            return {"ok": False, "code": "invalid"}   # CC 自己目录里的程序不是服务商登录程序（12-22 真机选成了账套索引工具）
        self._cloud_program = picked
        before = self._rdp_stamp()
        started = False
        try:
            started = bool(self._launch_program(picked))
        except Exception as exc:   # noqa: BLE001 - 起不来照样记下选择，页面照 rdp 有没有显示
            log.info("启动登录程序失败：%s", type(exc).__name__)
        log.info("云端登录程序已选 · 已启动=%s", started)
        self._watch_session_rdp(before)
        self.changed.emit()
        return {"ok": True, "program": PureWindowsPath(picked).name, "started": started}

    def _rdp_stamp(self) -> tuple:
        path = self._session_rdp()
        try:
            return (str(path), path.stat().st_mtime_ns) if path is not None else ("", 0)
        except OSError:
            return ("", 0)

    def _watch_session_rdp(self, before: tuple) -> None:
        """（界面线程）每 :data:`PROGRAM_WATCH_MS` 看一次 Session.rdp，出现 / 变了就 ``changed``（页面重取预填）并停；最多
        :data:`PROGRAM_WATCH` 秒。"""
        self._program_watch += 1
        round_no, deadline = self._program_watch, time.monotonic() + PROGRAM_WATCH

        def check() -> None:
            if round_no != self._program_watch:
                return
            if self._rdp_stamp() != before:
                log.info("Session.rdp 已出现或更新")
                self.changed.emit()
                return
            if time.monotonic() < deadline:
                self._later(PROGRAM_WATCH_MS, check)

        self._later(PROGRAM_WATCH_MS, check)

    def _cloud_connect(self, settings_link, args: dict, lang: str) -> dict:
        """连接 / 重新登录。新页面（``inline``）：密码在弹窗里填，带了就用，没带就用本机存的（没存回 ``password_required``）；
        旧页面：弹原生小窗收账号和密码。"""
        host, port = str(args.get("host") or ""), args.get("port")
        failed = settings_link.check_address(host, port)
        if failed is not None:
            return failed
        inline = args.get("inline") is True
        password = args.get("password") if inline else None
        user = str(args.get("user") or "")
        args = None   # 不再留着页面交来的密码
        if inline:
            if password is not None and not (isinstance(password, str) and password):
                return {"ok": False, "code": "invalid", "field": "password"}
            if not user.strip():
                return {"ok": False, "code": "invalid", "field": "user"}
        else:
            found = self._ask_login(normalize(lang), "cloud_login_title", user)
            if not found:
                return {"ok": False, "cancelled": True}
            user, password = found
            found = None
        typed = host if password is not None else ""
        old = self._cloud_session()
        if typed and old is not None and _host_key(getattr(self._cloud_host, "host", "")) == _host_key(host):
            old.proven = False   # 旧连接换掉之前若正好重试，用的已是新密码：不能再按「成功过」算（D-232）
        store, session_rdp, via, program = self._cloud_links(), self._session_rdp(), self._device_name(), self._cloud_program
        self._cloud_agreed = _host_key(host) if self._said_other_ends(store, host) else ""

        def work() -> dict:
            nonlocal password
            try:
                return settings_link.connect(store, new_store=self._cloud_new, session_rdp=session_rdp, host=host,
                                             port=port, user=user, password=password, via=via, program=program)
            finally:
                password = ""

        return self._job(work, after=lambda result: self._person_connected(settings_link, result, typed))

    def _said_other_ends(self, store, name: str) -> bool:
        """页面这一刻写的是不是「账号已在别处登录」：是的话点连接前已经说过别处的登录将断开。"""
        from .cloud_link.reasons import Outcome

        link = store.get(name) if store is not None else None
        return getattr(link, "halted", "") == "replaced" or getattr(self._cloud_host, "aside", False) is True or \
            getattr(self._cloud_halted, "halt", None) is Outcome.REPLACED

    def _person_connected(self, settings_link, result: dict, typed: str = "") -> dict:
        """（界面线程）人点了「连接 / 重新连接」：「注销后替人再连一次」的额度随之重置。``typed``：这次给哪台主机输了密码。"""
        self._logoff_retried.discard(str(result.get("host") or ""))
        self._install_again.discard(str(result.get("host") or ""))
        if typed:
            self._after_typed(typed, bool(result.get("host")))
        if result.get("host"):
            self._forget_disconnect(str(result["host"]))
            self._app_session(str(result["host"]))
        return self._after_cloud_connect(settings_link, result, by_person=True)

    def _forget_disconnect(self, name: str) -> None:
        """人点了连接：上次点「断开」留下的标记清掉——这次连不上（主机慢）CC 又重启了，照常自动连。登录失败、被挤的标记等连上才清。"""
        try:
            store = self._cloud_links()
            link = store.get(name) if store is not None else None
            if link is not None and link.halted == "user":
                store.set_halted(name, "")
        except Exception:
            log.exception("清云端断开标记失败")

    def _after_typed(self, name: str, saved: bool) -> None:
        """重新输了密码、存好了：到这一步之前旧连接可能又报过一次「已登录」、把「成功过」记回来，说的是旧密码——再清一次（D-232）。
        没存成：旧连接照文件里的记录算（密码没换成时那里还记着）。"""
        try:
            store = self._cloud_links()
            link = store.get(name) if store is not None else None
            if link is not None and not saved:
                old = self._cloud_session()
                if old is not None and link.host == getattr(self._cloud_host, "host", ""):
                    old.proven = link.proven
            elif link is not None:
                store.set_halted(name, link.halted, proven=False, reason=link.login_reason)
        except Exception:
            log.exception("清云端登录成功记录失败")

    def _after_cloud_connect(self, settings_link, result: dict, by_person: bool = False, yielding: bool = False) -> dict:
        """（界面线程）存好了：起这条连接的宿主（先停旧的），回包的状态换成会话实况；起不来照样存着、回「未连接」。"""
        if not result.get("ok") or not result.get("host"):
            return result
        # 重新起连接（人点的、CC 自己重连的都算）：又有通道了，「云端没移除」那行收掉，之后再点「移除」照常先请云端删、仍算头一次
        self._cloud_unremoved.clear()
        self._cloud_busy.clear()
        self._install_when_connected = ""
        from .cloud_link.host import HostUnavailable

        self._stop_cloud_host()
        self._cloud_halted = None
        try:
            host = self._cloud_host_new(result["host"], self._cloud_changed)
            self._cloud_host = host
            fresh = self._first_install(host, by_person)
            wait = getattr(host, "must_wait", None)
            if yielding and callable(wait) and wait():   # 不是人点的，会计正在本机用着、连上去会挤到她：等她关了再连
                host.start(connect=False)
                self._stand_aside(host)
                return result
            if fresh:
                host.start(connect=False)   # 云端 CC 从没报过：第一次连接直接就是安装连接，不先建平常会话（11-30）
            else:
                host.start()
            for connection in sorted(self._cloud_forgets):
                host.request_forget(connection)
            self._cloud_forgets.clear()
            self._refresh_cloud_package(host)
            if by_person:
                self._install_logoff.discard(host.host)   # 人点了连接：这一轮结果重新决定
            self._start_auto_install(host, by_person, fresh=fresh)
        except HostUnavailable:
            log.info("这台电脑起不了云端连接窗口（不是 Windows 或没有 PySide6、comtypes）")
        except Exception as exc:
            log.warning("起云端连接失败：%s", type(exc).__name__)
        session = self._cloud_session()
        return {**result, "state": settings_link.status_of(session.snapshot() if session is not None else None)}

    def cloud_autoconnect(self) -> bool:
        """（界面线程）CC 启动 / 重启 / 升级后：存有云端连接且本机存着密码就自动连（D5，同 MR.ERP 记住）；已在连、没存就不做。"""
        if self._cloud_host is not None:
            return False
        try:
            store = self._cloud_links()
        except Exception:
            log.exception("读本机的云端连接失败")
            return False
        link = store.links[0] if store is not None and store.links else None
        if link is None:
            return False
        from .cloud_link import settings_link

        if not settings_link.remembered(link.host):
            log.info("云端连接没存密码，启动时不自动连")
            self._cloud_release_stale(store)
            return False
        if link.halted == "replaced":
            log.info("云端上次被别处登录挤下线，启动时不自动连（等人点重新登录）")
            self._cloud_release_stale(store)
            return False
        if link.halted == "remote":
            log.info("云端上次被服务器断开（原因不明），启动时不自动连（等人点重新连接）")
            self._cloud_release_stale(store)
            return False
        if link.halted == "login":
            log.info("云端上次登录失败，启动时不拿同一个密码再试（等人点连接）")
            self._cloud_release_stale(store)
            return False
        if link.halted == "user":
            log.info("云端上次是人点了断开，启动时不自动连（等人点连接）")
            self._cloud_release_stale(store)
            return False
        if getattr(link, "cloud_seen", False) is None:
            # 这条连接最后是由不认识停住标记的旧版（1.12.49 及以前的正式版）写的：人断开过、被挤过都没留下记录，不替人连
            # （12-19：旧版改写文件时把 halted 丢了）。人点一次连接、云端 CC 报到后记下 cloud_seen，之后照常自动连
            log.info("云端连接由旧版写的、没有停住记录，启动时不自动连（等人点连接）")
            self._cloud_release_stale(store)
            return False
        log.info("启动时自动连云端")
        self._app_session(link.host)
        self._cloud_agreed = ""
        self._after_cloud_connect(settings_link, {"ok": True, "host": link.host}, yielding=True)
        self.changed.emit()
        return True

    def _host_session(self):
        host = self._cloud_host
        return host.session if host is not None else None

    def _cloud_changed(self, snapshot=None, description: str = "") -> None:
        """（界面线程）连接窗口状态变了：对话页重取状态；被挤下线 / 被服务器断开（原因不明）/ 登录失败记下来（重启不自动连），连上了清掉。"""
        self._remember_halt(snapshot)
        self._install_now_connected(snapshot)
        self._close_when_halted(snapshot)
        self._remember_cloud_seen()
        self._look_who_was_there(snapshot)
        self._connect_after_logoff(snapshot)
        self.changed.emit()

    def _connect_after_logoff(self, snapshot) -> None:
        """挂着「需先注销云端登录」时，CC 自己的连接窗口被远端注销（只认 exDiscReasonLogoffByUser）：挡路的那个会话已经没了，
        替人再连一次（同人点「重新连接」：没报到过的连接走安装连接，报到过的新登录一次由 CC.lnk 拉起云端 CC）。每台主机只替一次，
        再不成就停在现有状态等人点（不成环）；人点连接 / 移除时重置（12-18 主会话）。挡路的会话我们不注销，只接着人注销之后的那一步。"""
        from .cloud_link.session import State

        host = self._cloud_host
        name = str(getattr(host, "host", "") or "")
        if not name or name not in self._install_logoff or name in self._logoff_retried or self._auto_installing:
            return
        if getattr(snapshot, "state", None) is not State.IDLE or \
                "exDiscReasonLogoffByUser" not in str(getattr(snapshot, "last_reason", "") or ""):
            return
        self._logoff_retried.add(name)
        log.info("需先注销的云端会话已被注销，替人再连一次 · 主机=%s", name)

        def again() -> None:
            if self._cloud_host is not host:
                return   # 这期间人点了连接 / 断开 / 移除：不再替
            from .cloud_link import settings_link

            self._after_cloud_connect(settings_link, {"ok": True, "host": name}, by_person=True)

        self._later(0, again)

    def _remember_seen(self, name: str) -> None:
        try:
            store = self._cloud_links()
            if name and store is not None and hasattr(store, "set_cloud_seen"):
                store.set_cloud_seen(name)
        except Exception:
            log.exception("记云端 CC 已装失败")

    def _remember_cloud_seen(self) -> None:
        """云端那份 CC 报来过状态：记进连接（之后只建平常连接、不再自动装）。"""
        host = self._cloud_host
        if host is None or getattr(host, "cloud_state", None) is None:
            return
        try:
            store = self._cloud_links()
            if store is not None and hasattr(store, "set_cloud_seen"):
                store.set_cloud_seen(host.host)
            if store is not None and hasattr(store, "set_own_session"):
                store.set_own_session(host.host, host.cloud_state.get("own_session") is True)
        except Exception:
            log.exception("记云端 CC 已报到失败")

    def _close_when_halted(self, snapshot) -> None:
        """连接停住（被挤 / 登录失败 / 远端断开）就不再留着一块白屏的连接窗口（11-30 用户）：回到事件循环后停宿主（关窗、停中转、
        撤隧道盘），状态由 :attr:`_cloud_halted` 接着回给页面。正在替人装云端 CC 的话一并结束（记「被挤」等，不记需服务商处理）。"""
        from .cloud_link.session import State

        from .cloud_link.reasons import Outcome

        host = self._cloud_host
        if host is None or getattr(snapshot, "state", None) is not State.HALTED:
            return
        if self._auto_installing == getattr(host, "host", "") and getattr(snapshot, "halt", None) is Outcome.REMOTE_ENDED:
            return   # 安装连接里脚本跑完、会话随之注销也可能报成服务器断开：交给安装流程回到平常连接，不关窗
        self._cloud_halted = snapshot

        def close() -> None:
            if self._cloud_host is not host:
                return
            session = getattr(host, "session", None)
            current = session.snapshot() if session is not None else None
            if getattr(current, "state", None) is not State.HALTED:
                return   # 这期间又连上 / 人点了连接：不关
            if self._auto_installing == getattr(host, "host", "") and \
                    getattr(current, "halt", None) is not Outcome.REMOTE_ENDED:
                halt = getattr(current, "halt", None)
                self._end_auto_install(host, str(getattr(halt, "value", "") or "halted"))
            self._cloud_halted = current
            # CC 自己的 RemoteApp 会话只会被另一台电脑上的 CC 接走（会计的登录碰不到它）：停住等人点，两台不来回抢
            pushed = getattr(current, "halt", None) is Outcome.REPLACED and getattr(host, "app", False) is not True
            if pushed and self._collided(host, "被挤"):
                return
            if pushed and self._yield_to_local(host):
                self.changed.emit()
                return
            log.info("云端连接停住，关掉连接窗口 · 主机=%s 原因=%s", getattr(host, "host", ""),
                     getattr(getattr(current, "halt", None), "value", ""))
            self._stop_cloud_host()
            self.changed.emit()

        self._later(0, close)

    # ---- 接到了会计正用着的会话：还回去（主机每人只给一个会话时，用户 12-26） ----
    def _look_who_was_there(self, snapshot) -> None:
        """连接前不提示「别处的登录将断开」，因为 CC 有自己的会话；主机不给单独的会话时，连上去就把正用着的会计挤掉了。认出来就还：
        云端 CC 报「这个会话刚才有人在用」，或会计在本机的那条连接随着我们连上就没了。人在提示之后点的连接不算；正在装云端 CC 时不看
        （那时接到旧会话有「需先注销」那条路）。"""
        from .cloud_link.session import State

        host = self._cloud_host
        name = getattr(host, "host", "")
        if host is None or getattr(host, "aside", False) is True or self._cloud_agreed == name or self._auto_installing:
            return
        if (getattr(host, "cloud_state", None) or {}).get("taken") is True:
            self._later(0, lambda: self._give_back(host))
            return
        self._app_refused(host, snapshot)
        landed = (host, getattr(host, "epoch", None))   # 每次连上都看：断线很久后自己重连，正是容易认错的时候
        if getattr(snapshot, "state", None) is not State.CONNECTED or self._cloud_landed == landed:
            return
        self._cloud_landed = landed
        self._cloud_unremoved.discard(name)   # 同一个宿主断线后自己连回来：同上
        self._cloud_busy.discard(name)
        if getattr(host, "local_before", False):
            self._later(LANDED_MS, lambda: self._cloud_landed == landed and host.took_local() and
                        (self._collided(host, "接走了本机的会计") or self._give_back(host)))
        if self._link_seen(name):
            self._later(UNHEARD_MS, lambda: self._cloud_landed == landed and self._unheard(host))

    def _app_refused(self, host, snapshot) -> None:
        """RemoteApp 会话登录上了又被主机结束、云端那份 CC 一声没有，连着 :data:`APP_REFUSED` 次：主机不许这种会话，退到兜底。
        没登录上的（断网、主机关着）不算，登录上以后线路自己断的也不算（网不稳不能把 CC 推到会碰到会计的兜底会话）；
        中间有过一次动静就重新数。"""
        from .cloud_link.session import State

        count, last = self._app_dropped
        landed = (host, getattr(host, "epoch", None))
        if getattr(host, "app", False) is not True or getattr(snapshot, "state", None) is not State.RETRY_WAIT or \
                self._cloud_landed != landed or last == landed or not callable(getattr(host, "heard", None)) or \
                getattr(snapshot, "ended_there", False) is not True:
            return
        count = 0 if host.heard() else count + 1
        self._app_dropped = (count, landed)
        if count >= APP_REFUSED:
            self._app_dropped = (0, landed)
            self._later(0, lambda: self._cloud_host is host and self._collided(host, "登录上就断"))

    def _unheard(self, host) -> None:
        """连上这么久云端那份 CC 一声没有：主机不许 RemoteApp，或（兜底的桌面会话）落进了别人的会话，那里的云端 CC 不取会话
        （``own_session.may_take``）。换下一个编号另开一个。人答应过、正在装、已断开的不管。"""
        heard = getattr(host, "heard", None)
        if self._cloud_host is host and callable(heard) and not heard() and _host_connected(host) and \
                not getattr(host, "aside", False) and not self._auto_installing:
            from .cloud_link import settings_link

            if getattr(host, "app", False) is True and host.host not in self._app_retried:
                # RemoteApp 会话里第一次没回音：多半是云端那份起慢了、正在换版本；原样再连一次（连上会再叫它起一次），还不行才退兜底
                self._app_retried.add(host.host)
                log.info("云端没回音，再连一次 · 主机=%s", host.host)
                self._after_cloud_connect(settings_link, {"ok": True, "host": host.host})
                self.changed.emit()
                return
            before = self._shared(host.host)
            if not self._collided(host, "没回音") and not before and self._shared(host.host):
                # 刚认定共用：这次的会话还写着只给某个编号，会计会话里那份云端 CC 不会取；按「谁在谁取」重连一次
                self._after_cloud_connect(settings_link, {"ok": True, "host": host.host})
                self.changed.emit()

    def _app_session(self, name: str) -> None:
        """重新从 CC 自己的 RemoteApp 会话试起（``own_session`` 编号 0）。"""
        try:
            store = self._cloud_links()
            if store is not None and hasattr(store, "app_session"):
                store.app_session(name)
                self._cloud_moved.pop(name, None)
                self._cloud_met.discard(name)
                self._app_retried.discard(name)
        except Exception:
            log.exception("云端会话回到编号 0 失败")

    def _shared(self, name: str) -> bool:
        try:
            store = self._cloud_links()
            return getattr(store.get(name) if store is not None else None, "shared_session", False) is True
        except Exception:
            log.exception("读云端连接失败")
            return False

    # ---- 与会计撞到同一个会话：换一个，另开自己的（用户 12-26：她登着，CC 也照常用） ----
    def _collided(self, host, why: str) -> bool:
        """（界面线程）被挤下线、或落进了别人的会话：换下一个编号马上重连，主机就另给一个会话，原来那个留给她。回换了没有。
        这台主机已认定共用、或刚换过又撞上（:data:`COLLIDE_AGAIN`）：主机每人只给一个会话，换也没用，认定共用，回 False 走让开 / 停住。"""
        name = getattr(host, "host", "")
        if self._cloud_host is not host or self._auto_installing or not self._link_seen(name):
            return False   # 云端还没装好（没报到过）：新会话里也没有云端 CC，照原来停住
        try:
            store = self._cloud_links()
            link = store.get(name) if store is not None else None
            if link is None or not hasattr(store, "next_session") or link.shared_session:
                return False
            last, now = self._cloud_moved.get(name), time.monotonic()
            if last is not None and now - last < COLLIDE_AGAIN:
                # 没回音、登录上就断不是碰到她的证据（云端那份没起来、正在换版本也是这样）：记成下次启动重新试的那种。换号前那次
                # 是真碰到她的不算在内——主机每人只给一个会话时正是「被挤 → 换了号落进她的会话、云端不应答」这个次序
                store.set_shared_session(name, soft=why in SILENT_COLLISIONS and name not in self._cloud_met)
                log.info("换了会话又撞上（%s），这台云端主机按共用一个会话处理 · 主机=%s", why, name)
                return False
            number = store.next_session(name)
            store.set_halted(name, "")
        except Exception:
            log.exception("换云端会话失败")
            return False
        self._cloud_moved[name] = now
        (self._cloud_met.discard if why in SILENT_COLLISIONS else self._cloud_met.add)(name)   # 这一轮换号是不是因为真碰到了她
        log.info("云端会话撞上了（%s），另开一个 · 主机=%s 编号=%d", why, name, number)
        from .cloud_link import settings_link

        self._after_cloud_connect(settings_link, {"ok": True, "host": name})
        self.changed.emit()
        return True

    def _give_back(self, host) -> None:
        """（界面线程）关掉连接窗口让她登回来。她在本机：等她关了再自己连（同让开）。在别的电脑上看不到她：停住写「账号已在别处登录」，等人点。"""
        from .cloud_link.reasons import Outcome
        from .cloud_link.session import Snapshot, State

        if self._cloud_host is not host or getattr(host, "aside", False) is True:
            return
        log.info("接到了会计正用着的云端会话，还回去 · 主机=%s 在本机=%s", host.host, getattr(host, "local_before", False))
        halted = "" if getattr(host, "local_before", False) else "replaced"
        self._remember_shared(host.host, halted)
        if not halted:
            self._stand_aside(host)
            return
        self._stop_cloud_host()
        self._cloud_halted = Snapshot(State.HALTED, Outcome.REPLACED, Outcome.REPLACED, "taken", 0, None)
        self.changed.emit()

    def _remember_shared(self, name: str, halted: str) -> None:
        try:
            store = self._cloud_links()
            if store is not None:
                store.set_shared_session(name)
                store.set_halted(name, halted)   # 空串：不算「被别处挤下线」，CC 重启后照常自动连（那时会再看本机）
        except Exception:
            log.exception("记云端会话共用失败")

    # ---- 让开：会计在同一台电脑上用服务商的登录程序（用户 12-26） ----
    def _yield_to_local(self, host) -> bool:
        """被挤下线：是本机的登录程序挤的就让开、等它关了自己连回去，回 True；看不到本机有（别的电脑上的人）回 False，照旧停住等人点。"""
        busy = getattr(host, "busy_here", None)
        if not callable(busy) or not busy():
            return False
        self._stand_aside(host)
        self._remember_shared(host.host, "")
        return True

    def _stand_aside(self, host) -> None:
        host.stand_aside()
        self._cloud_halted = None
        free = 0

        def look() -> None:
            nonlocal free
            if self._cloud_host is not host or not host.aside:
                return   # 人点了连接 / 断开 / 移除
            free = 0 if host.busy_here() else free + 1
            if free < LOCAL_FREE_TIMES:
                return self._later(LOCAL_LOOK_MS, look)
            from .cloud_link import settings_link

            log.info("本机的登录程序已关，云端自己连回去 · 主机=%s", host.host)
            self._after_cloud_connect(settings_link, {"ok": True, "host": host.host}, yielding=True)
            self.changed.emit()

        self._later(LOCAL_LOOK_MS, look)
        self.changed.emit()

    def _remember_halt(self, snapshot) -> None:
        from .cloud_link import settings_link
        from .cloud_link.reasons import Outcome
        from .cloud_link.session import State

        state = getattr(snapshot, "state", None)
        if state not in (State.HALTED, State.CONNECTED):
            return
        halt = getattr(snapshot, "halt", None) if state is State.HALTED else None
        halted = {Outcome.REPLACED: "replaced", Outcome.REMOTE_ENDED: "remote", Outcome.LOGIN_FAILED: "login"}.get(halt, "")
        # 登录成功记「这组密码成功过」，登录失败清掉；被挤、被服务器断开说的不是密码，不动它（D-232）
        proven = True if state is State.CONNECTED else False if halt is Outcome.LOGIN_FAILED else None
        host = self._cloud_host
        try:
            store = self._cloud_links()
            link = store.get(host.host) if store is not None and host is not None else None
            if link is not None and halted == "login" and getattr(snapshot, "unclear", False) is True:
                # 说不清的（主机可能只是慢）不算被拒：不挡重启后自动连，只是不再当「成功过」；原来记着的停住原因不动
                store.set_halted(host.host, link.halted, proven=False, reason=link.login_reason)
            elif link is not None:
                store.set_halted(host.host, halted, proven=proven, reason=settings_link.login_reason(snapshot))
        except Exception:
            log.exception("记云端停住原因失败")

    def _cloud_release_stale(self, store) -> None:
        """（界面线程）这次不起宿主时撤掉上次 CC 被强行结束留下的隧道盘（``cloud_link.host.release_stale_drive``）。"""
        try:
            from .cloud_link import host as cloud_host

            for link in list(getattr(store, "links", None) or ()):
                cloud_host.release_stale_drive(link.host, link.tunnel_drive)
        except Exception:
            log.exception("撤残留隧道盘失败")

    def _stop_cloud_host(self) -> None:
        host, self._cloud_host = self._cloud_host, None
        if not self._auto_installing:
            self._cloud_step = ""   # 断开 / 停住 / 换连接后行上不再显示「查找账套」（在装的由安装流程收尾）
        if host is not None:
            try:
                host.stop()
            except Exception:
                log.exception("停云端连接失败")

    def _device_name(self) -> str:
        try:
            device = self._settings.snapshot().get("device") or {}
            return str(device.get("name") or "") if isinstance(device, dict) else ""
        except Exception:
            return ""

    @staticmethod
    def _start(current: list) -> str:
        return picker_start(current, QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation),
                            program_folder())

    def _page_host(self) -> str:
        try:
            return (urlsplit(str(self._page_url() or "")).hostname or "").lower()
        except ValueError:
            return ""

    def _folders(self, member: str) -> list:
        row = next((m for m in self._settings.snapshot()["members"] if m["id"] == member), None)
        return list((row or {}).get("folders") or [])

    def _changed(self, result: dict) -> dict:
        self.changed.emit()
        return result

    def _job(self, work, after: Optional[Callable[[dict], dict]] = None, *, prelude: Optional[Callable[[], object]] = None,
             between: Optional[Callable[[], None]] = None) -> dict:
        """后台做 ``work``，做完回界面线程 ``after`` 并发 ``done``。给了 ``prelude`` 就先后台做它（结果不用、失败也接着），
        再回界面线程做 ``between``，然后才后台做 ``work``——页面只等同一个 job。"""
        job = uuid.uuid4().hex

        def finished(result) -> None:   # 回到界面线程
            result = dict(result or {"ok": False})
            if after is not None:
                try:
                    result = after(result)
                except Exception:
                    log.exception("本机设置后台任务的收尾失败")
            if result.pop("profiles_changed", False):
                try:
                    self._settings.profiles_changed()
                except Exception:
                    log.exception("重启取任务线程失败")
            self.done.emit(job, json.dumps(result, ensure_ascii=False))
            self.changed.emit()

        def failed(exc) -> None:
            log.error("本机设置后台任务失败：%r", exc)
            self.done.emit(job, json.dumps({"ok": False}))

        if prelude is None:
            self._probes.spawn(job, work, finished, failed)
            return {"job": job}

        def then(_result=None) -> None:   # 回到界面线程
            if between is not None:
                try:
                    between()
                except Exception:
                    log.exception("本机设置后台任务的中间一步失败")
            self._probes.spawn(job, work, finished, failed)

        self._probes.spawn(job, prelude, then, then)
        return {"job": job}

    def shutdown(self) -> None:
        self._stop_cloud_host()
        self._probes.shutdown()


def _own_program(path: str, home: str = "") -> bool:
    """这个程序是不是在 CC 自己的安装目录里（含子目录）。``home`` 不给时取本进程程序所在文件夹（只在打包后的 CC 里取，源码运行回 False）。"""
    import ntpath
    import sys

    if not home:
        if not getattr(sys, "frozen", False):
            return False
        home = ntpath.dirname(sys.executable)
    home = ntpath.normcase(ntpath.normpath(home)).rstrip("\\")
    target = ntpath.normcase(ntpath.normpath(str(path or "")))
    return bool(home) and target.startswith(home + "\\")


def _launch_program(path: str) -> bool:
    """启动服务商登录程序一次（参数列表、不经 shell、工作目录是它自己的文件夹，与 CC 脱离）。不是 Windows 回 False。"""
    import subprocess
    import sys
    from pathlib import Path

    if sys.platform != "win32" or not Path(path).is_file():
        return False
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([path], cwd=str(Path(path).parent), close_fds=True, creationflags=flags,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def _cloud_store():
    """本机的云端连接；没有那个文件（没连云端的电脑）回 None，不导入 cloud_link。"""
    from .config import CLOUD_LINK_FILE

    if not CLOUD_LINK_FILE.exists():
        return None
    from .cloud_link.link_store import LinkStore

    return LinkStore.load()


def _cloud_store_new():
    """还没有云端连接时新建一份空的（不建文件，``save_link`` 时才写）。"""
    from .cloud_link.link_store import LinkStore

    return LinkStore.load()


def _cloud_prepare(root, host: str):
    """配对前备好隧道盘 cc\\（只在这时导入 cloud_link.cloud_package）。"""
    from .cloud_link import cloud_package

    return cloud_package.prepare(root, host)


def _cloud_refresh(root, host: str):
    """起宿主后：cc\\ 放过且云端包版本变了才重放。"""
    from .cloud_link import cloud_package

    return cloud_package.refresh(root, host)


def _cloud_host_new(host: str, on_change):
    """这条云端连接的宿主（只在点「连接」时导入 cloud_link.host）；连接配置每次现读。"""
    from .cloud_link.host import CloudHost
    from .cloud_link.link_store import LinkStore

    return CloudHost(host, links=LinkStore.load, on_change=on_change)


def _cloud_cred_store(target: str, user: str, password: str) -> None:
    """存进桥本机凭据管理器（Generic，DPAPI）；不是 Windows 抛 RuntimeError。"""
    import sys

    from .express_operator import credentials

    if sys.platform != "win32":
        raise RuntimeError("credential store needs Windows")
    credentials.store(target, user, password)


def _cloud_cred_exists(target: str) -> bool:
    from .express_operator import credentials

    return credentials.exists(target)


def _cloud_cred_forget(target: str) -> bool:
    from .express_operator import credentials

    return credentials.forget(target)


def _session_rdp():
    """本机 TSplus 便携客户端的 ``Session.rdp``（``%USERPROFILE%\\RDP6``）；没有回 None。"""
    from pathlib import Path

    from .cloud_link.rdp import find_session_rdp

    return find_session_rdp(Path.home())
