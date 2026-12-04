"""Companion 队列客户端 → Pearnly 新平台的原生接口(出站拉取)。

新平台(本仓 `apps/pearnly_cowork/pearnly_cowork/companion/`)的三个机器接口,地址是租户自己的域名
(配对码 `exp_…@<租户域名>` 带来,见 `pairing.split_pairing_code`):
  POST /api/method/pearnly_cowork.companion.heartbeat.report        心跳 + 上报账套
  POST /api/method/pearnly_cowork.companion.queue_api.lease         领取待录入发票
  POST /api/method/pearnly_cowork.companion.queue_api.acknowledge   回报录入结果
请求体与旧线上相同;回应是 Frappe 的 `{"message": {...}}` 封套,这里取出里面那一层。

鉴权:Authorization: Bearer <exp_ 密钥>。站点 ERP 推送总闸关着时服务端拒绝(403)。

契约小适配,公开接口(health/poll/ack_success/ack_failure + IncomingTask 字段)保持不变,
故 main.py / 其余 companion 模块零改动。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import httpx

from . import channel, http_tls, net, request_wake, runtime_mode
from .logger import get_logger

log = get_logger(__name__)

_METHOD = "/api/method/pearnly_cowork.companion."
_HEARTBEAT = _METHOD + "heartbeat.report"
_LEASE = _METHOD + "queue_api.lease"
_ACK = _METHOD + "queue_api.acknowledge"
MAX_INDEX_PENDING = 500  # 与服务端 queue_contracts.MAX_INDEX_PENDING 相同（多了服务端当没报）
MAX_OPERATOR_CONTROLS = 20  # 一次领单回复最多执行几条代录指令（多的下一拍再领）
SESSION_MAX = 140  # 单上的对话编号最长几个字（同服务端 queue_contracts.SESSION_MAX）
_NOT_SENT = object()  # health() 的 update_blocked 没传：不带这个键（None 是「没被拦」，要照发）
# 带整份账套名单的心跳（配对、刚启动、名单变了、每 30 分钟一次）的读超时。服务端头一回收这台电脑的名单时逐行登记账套与
# 可达行，几百份要十来秒（教程问题第 10 条，10-20 生产：679 份 heartbeat.report 9.1 秒、另一次超过 10 秒被这边断开 499）；
# 按普通请求的 10 秒断开只会让服务端白做一遍、下次再来。只报在线的心跳与领取、回报仍是 10 秒。
FULL_REPORT_TIMEOUT_S = 60.0


def unwrap(response: httpx.Response) -> dict:
    """原生接口回 `{"message": {...}}`;取出里面那一层(其余形状原样返回,由调用方判 ok)。"""
    data = response.json()
    if isinstance(data, dict) and isinstance(data.get("message"), dict):
        return data["message"]
    return data if isinstance(data, dict) else {}


def _device_name() -> str:
    """本机名(给网页显示是哪台电脑在连)。取不到则空串(不影响心跳)。"""
    try:
        import socket

        return (socket.gethostname() or "")[:60]
    except Exception:
        return ""


@dataclass
class QueueClientConfig:
    backend_url: str
    bearer_token: str
    companion_id: str  # 上报为 agent_id(租约归属 + 审计)
    timeout: float = 10.0


@dataclass
class IncomingTask:
    id: str  # = erp_push_logs 行 id(log_id),ack 时回传
    invoice_no: Optional[str]
    payload: dict
    attempt_count: int = 0  # P1 lease 不下发尝试次数,保留字段兼容 main.py 日志
    # 多台电脑（ADR-021，1.7.0 起）：服务端说这张单的录入人可能就在这台电脑前（True）还是没人在（False：定时任务、
    # 没有录入人登录记录的电脑，第 55 条）。
    # False 不弹「账套被占用」，按「等账套」回报；旧服务端不带 → None，按有人值守处理（gui_tray_workers）。
    attended: Optional[bool] = None
    # 同一条推送记录每次领都一样的键（ADR-021 11-02 修订）：丢在这台电脑手里的单重发时投递号（id）换新，本机记账
    # （task_journal）按它认「写过没有」。旧服务端不带 → None，按 id 记（同以前）。
    key: Optional[str] = None
    # 推的人在哪段对话里推的（1.12.23 ⑨；只在推的人登录过这台电脑时服务端才给）：一批没录成的通知点开回到那段对话。没有 → None。
    session: Optional[str] = None


class QueueClient:
    def __init__(self, cfg: QueueClientConfig) -> None:
        self.cfg = cfg
        self._master_refresh: Optional[dict] = None
        self._operator_controls: list = []
        # 共用机器通道的成员（``pcc_`` 密钥，ERP 站点，ADR-025）换成 pearnly_core 的路径；请求体与回复两边相同
        self._paths = {op: channel.path(cfg.bearer_token, op) for op in ("heartbeat", "lease", "ack")}
        self._client = net.client(
            base_url=cfg.backend_url,
            headers={"Authorization": f"Bearer {cfg.bearer_token}"},
            # 显式分项超时:连接/读/写/连接池取用都封顶。任一处卡住即抛(被 poll loop 的
            # fail_streak 接住转离线),绝不无限期阻塞在 HTTP 上。非 HTTP 的僵死(账套文件
            # I/O 等)另由看门狗兜底。
            timeout=httpx.Timeout(cfg.timeout, connect=min(5.0, cfg.timeout)),
            verify=http_tls.context(), limits=http_tls.limits(),
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "QueueClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def health(
        self,
        *,
        account_sets: Optional[list] = None,
        accounts: Optional[list] = None,
        method: Optional[str] = None,
        selected: Optional[dict] = None,
        mapping: Optional[dict] = None,
        catalog: Optional[dict] = None,
        companion_version: Optional[str] = None,
        max_payload_version: Optional[int] = None,
        master_refresh_request_id: Optional[str] = None,
        master_refresh_scope: Optional[str] = None,
        master_refresh_account_set: Optional[str] = None,
        master_refresh_error: Optional[str] = None,
        offline: bool = False,
        account_sets_unchanged: bool = False,
        update_blocked: object = _NOT_SENT,
        reindex_runner: Optional[str] = None,
        operator_targets: Optional[list] = None,
        mrerp_logins: Optional[list] = None,
        mrerp_users: Optional[dict] = None,
        ledger_changes: Optional[list] = None,
        away_after: Optional[float] = None,
        attention_device: Optional[str] = None,
    ) -> dict:
        """心跳 · 上报探测到的账套列表 + 科目表 + 录入方式 + **客户所选账套**(供 FE 选/镜像)· 返回连接状态。

        account_sets:account_probe 探到的 [{code,name,company,path,tax_id,writable,row}, ...]。
        accounts:所选账套科目表 [{code,name,type}, ...](GLACC·供 FE「科目映射」下拉按名字选)。
        selected:客户所选账套整组 {account_set, account_dir, account_company,
                 account_set_row, express_root}
                 —— **放 body 顶层**(云端 _clean_selected/store_selected_account 读顶层这 4 键),
                 让网页镜像 + 端点 config 锁定一致。唯一键 = account_set(= 账套 PATH·见 pairing)。
        max_payload_version:本机 payload_contract.SUPPORTED_PAYLOAD_VERSIONS 上限 → 云端据此判断
                 能否安全下发新版载荷(见 payload_contract)。
        operator_targets:这一版能代录到哪些目标(payload_contract.OPERATOR_TARGETS,ADR-026)→ 云端只把
                 Express 以外目标的代录单派给报了它的电脑;不报 = 只有 Express。
        mrerp_logins:这台电脑上已授权了这个站点哪些 MR.ERP 连接(只有连接号,不报账号,ADR-026 第 7 条);
                 None = 不带这个键(云端保留上次),空列表照发(一条都没有了)。
        mrerp_users:同一批连接的 {连接号: MR.ERP 用户名}(用户名不是秘密,不报密码;ADR-026 第 8 条,站点给代录批次租账号用);
                 None = 不带这个键,空对象照发。
        update_blocked:自动更新被 Windows 拦下 {version, at}(update_block.reported),没被拦是 None;
                 None 也照发(云端据此清掉旧值),只有不传这个参数才不带这个键(云端原样保留)。
        ledger_changes:盯着的账套变了哪几张表 [{key, tables}](ledger_watch,11-22 即时同步;key 是心跳回复
                 watch_books 给的);None / 空不带这个键。
        云端旧版忽略请求体仍正常。
        """
        body: dict = {}
        if account_sets is not None:
            body["account_sets"] = account_sets
        elif account_sets_unchanged:
            # 账套名单与上次相同：只说「没变」，不整份上传（服务端回过 `account_sets_unchanged_ok` 才这样发）
            body["account_sets_unchanged"] = True
        if accounts is not None:
            body["accounts"] = accounts
        if method is not None:
            body["method"] = method
        if mapping is not None:
            body["mapping"] = mapping  # 6 个科目码 → 云端写进 config(网页只读镜像)
        if catalog is not None:
            body["catalog"] = (
                catalog  # {products,customers,fingerprint} → 云端喂目录解析/记账画像
            )
        if companion_version is not None:
            body["companion_version"] = companion_version
        if max_payload_version is not None:
            body["max_payload_version"] = max_payload_version
        if update_blocked is not _NOT_SENT:
            body["update_blocked"] = update_blocked
        if reindex_runner:
            body["reindex_runner"] = reindex_runner  # ok / missing / broken(cdx_reindex.runner_status)
        if operator_targets is not None:
            body["operator_targets"] = [str(target) for target in operator_targets]
        if mrerp_logins is not None:
            body["mrerp_logins"] = [str(connection) for connection in mrerp_logins]
        if mrerp_users is not None:
            body["mrerp_users"] = {str(connection): str(user) for connection, user in mrerp_users.items()}
        if ledger_changes:
            body["ledger_changes"] = [dict(item) for item in ledger_changes]
        if away_after is not None:
            # 回复完成（12-04 E12）：上次收到哪一刻为止、本机 CC 页面设备编号；服务端回 away / mute_sounds（旧服务端不认，忽略）
            body["away_after"] = float(away_after)
            body["attention_device"] = str(attention_device or "")
        if master_refresh_request_id:
            body["master_refresh_request_id"] = str(master_refresh_request_id)
        if master_refresh_scope:
            body["master_refresh_scope"] = str(master_refresh_scope)
        if master_refresh_account_set:
            body["master_refresh_account_set"] = str(master_refresh_account_set)
        if master_refresh_error:
            body["master_refresh_error"] = str(master_refresh_error)
        if offline:
            body["offline"] = True  # 优雅退出信号 → 云端立即标离线(不等 3 分钟)
        else:
            body["device"] = (
                _device_name()
            )  # 上报本机名 → 网页显示"已连接:<电脑名>"(链接设备身份)
            link = runtime_mode.link()
            if link:
                body["link"] = link  # 云端那份 CC：经哪台电脑（桥）连上来；本地模式不带这个键
        if selected:
            body.update(selected)  # 整组所选账套并入 body 顶层(对齐云端契约)
        timeout = (
            httpx.Timeout(max(self.cfg.timeout, FULL_REPORT_TIMEOUT_S), connect=min(5.0, self.cfg.timeout))
            if account_sets is not None
            else httpx.USE_CLIENT_DEFAULT
        )
        r = self._client.post(self._paths["heartbeat"], json=body, timeout=timeout)
        r.raise_for_status()
        return unwrap(r)

    def poll(self, index_pending: Optional[list] = None) -> Optional[IncomingTask]:
        """领取首个待录入发票(max=1)。空队列返回 None。

        index_pending(1.7.0 起每次都带,没有就是空列表):这台电脑写过、主档索引还没重建的账套文件号
        (cdx_reindex.IndexBatch 里还没重建的账套)。服务端据此把这些账套的下一张交回这台(按账套黏住,
        别的电脑写会查不到刚建的主档);报空列表表示都重建了。旧服务端忽略。"""
        pending = sorted({str(uid) for uid in (index_pending or ()) if str(uid or "").strip()})[:MAX_INDEX_PENDING]
        r = self._client.post(
            self._paths["lease"], json={"max": 1, "agent_id": self.cfg.companion_id, "index_pending": pending}
        )
        r.raise_for_status()
        response = unwrap(r)
        command = response.get("master_refresh")
        if isinstance(command, dict) and command.get("request_id"):
            self._master_refresh = command
        controls = response.get("operator_controls")
        if isinstance(controls, list):
            # 对话里人对留着等人的代录单做的选择（1.12.23 ④）：领单线程取走、在这条线程里执行（与录单不并发）
            self._operator_controls = [c for c in controls[:MAX_OPERATOR_CONTROLS] if isinstance(c, dict)]
        if response.get("requests_waiting") is True:
            # 服务端刚建了这台能领的按需请求（1.12.22）：叫醒按需请求线程马上去领，不等它空闲的 15 秒
            request_wake.ring()
        jobs = response.get("jobs") or []
        if not jobs:
            return None
        job = jobs[0]
        attended = job.get("attended")
        key = job.get("task_key")
        session = job.get("session")
        return IncomingTask(
            id=str(job["log_id"]),
            invoice_no=job.get("invoice_no"),
            payload=job.get("payload") or {},
            attended=attended if isinstance(attended, bool) else None,
            key=str(key) if isinstance(key, str) and key else None,
            session=session.strip()[:SESSION_MAX] if isinstance(session, str) and session.strip() else None,
        )

    def take_operator_controls(self) -> list:
        controls, self._operator_controls = self._operator_controls, []
        return controls

    def take_master_refresh(self) -> Optional[dict]:
        command = self._master_refresh
        self._master_refresh = None
        return command

    def ack_success(
        self,
        task_id: str,
        extracted_invoice_no: Optional[str] = None,
        line_modes: Optional[list] = None,
        meta: Optional[dict] = None,
    ) -> bool:
        return self._ack(
            task_id,
            "success",
            express_docnum=extracted_invoice_no,
            line_modes=line_modes,
            meta=meta,
        )

    def ack_failure(
        self,
        task_id: str,
        error: str,
        error_code: Optional[str] = None,
        outcome: Optional[str] = None,
        meta: Optional[dict] = None,
    ) -> bool:
        # P1 ack 只收 error 文本;把 error_code 前缀进去避免信息丢失。
        # outcome(V3)= waiting_lock/rolled_back/needs_review/needs_mapping(覆盖 failed)。
        detail = f"[{error_code}] {error}" if error_code else error
        return self._ack(task_id, "failed", error=detail, outcome=outcome, meta=meta)

    def _ack(
        self,
        task_id: str,
        result: str,
        *,
        express_docnum: Optional[str] = None,
        error: Optional[str] = None,
        line_modes: Optional[list] = None,
        outcome: Optional[str] = None,
        meta: Optional[dict] = None,
    ) -> bool:
        body = {
            "log_id": str(task_id),
            "result": result,
            "express_docnum": express_docnum,
            "error": error,
            "agent_id": self.cfg.companion_id,
        }
        if line_modes:  # V2 逐行 mode(兜底原因)回传云端记日志
            body["line_modes"] = line_modes
        if outcome:  # V3 细粒度 outcome(云端据此分流·旧云端忽略)
            body["outcome"] = outcome
        if meta:  # V3 富元数据(写了哪些表/建客户商品/CDX 回查等)
            body["meta"] = meta
        r = self._client.post(self._paths["ack"], json=body)
        r.raise_for_status()
        return bool(unwrap(r).get("ok", False))
