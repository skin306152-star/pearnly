"""Claude Managed Agents 适配器（ADR-019）。

- 智能体与运行环境不让人配编号：按站点密钥在其所属账号里按元数据找，找不到才建，说明变了就更新——
  同一产品在同一账号里始终只有一个智能体；密钥换成另一个账号时自动在新账号里备好。
- 统一对话事件就是 Managed Agents 的事件格式，这里原样进出。
- 附件存进 Anthropic 文件库，只读挂进会话沙箱；智能体写到 `/mnt/session/outputs/` 的文件作为结果列出。
"""
import hashlib
import json
import os

import anthropic

from pearnly_core.assistant.engines import base

BETA = "managed-agents-2026-04-01"
# 思考强度：所有模型默认最低档（用户 2026-10-10）；四个可选模型都实测接受 low。
EFFORT = "low"
MANAGED_BY = "pearnly-assistant"
ENVIRONMENT = {"name": "pearnly-assistant", "config": {"type": "cloud", "networking": {"type": "limited"}}}
# 部署环境（容器环境变量 PEARNLY_DEPLOYMENT）：生产 compose 默认 production；测试机 `infrastructure/testenv/run.sh` 设 testenv、
# 回归实验室 dev、本机 ERP 验收栈 acceptance、盘点预览 preview（11-07）。
# 测试机导入的是线上租户的 site_config（同一把 Anthropic 密钥、同一个站点名），只靠站点配置分不出来：
# 明确标了非生产的用自己的智能体（名字后缀 + 元数据 `pearnly_deployment`），按它匹配，永远不会更新线上那个。
# 没设或认不出（生产上某个容器漏了这个变量）：安全失败——只用账号里已有的生产智能体，不新建、不更新，记一条错误日志；
# 找不到生产智能体就报错（不在生产密钥下建出一个「[dev]」把线上 CC 分裂）。生产的名字与元数据保持原样，部署这一改不动线上智能体。
DEPLOYMENT_ENV = "PEARNLY_DEPLOYMENT"
PRODUCTION = "production"
LABELLED = ("testenv", "dev", "acceptance", "preview")
UPLOADS = "/mnt/session/uploads"
OUTPUTS = "/mnt/session/outputs"
# 产出约定只与本引擎的沙箱有关，所以写在适配器里：写进这个目录的文件才会出现在对话页右侧的结果面板。
WORKSPACE = f"""

Files in this workspace:
- Files the user attaches are in {UPLOADS}/ and are read-only.
- When the user asks for a table, list, report, spreadsheet, document, chart or any other result to keep, \
create it as a file in {OUTPUTS}/ (tables and lists as .xlsx, documents as .docx or .pdf, charts and pages as .html) \
and reply with a short summary of what the file contains instead of repeating its full content.
- When you mention a file, give only its file name (the user clicks it in the chat or opens it from the panel beside \
the chat, so do not call it a folder); never show paths such as {OUTPUTS} or {UPLOADS}.
- In spreadsheets write the calculated values; use formulas only when the user asks for them.
- Files can be large. Check a file's size first (pages, rows, bytes); never open a whole PDF of more than a few pages, \
a whole spreadsheet or a long text file with the read tool or by printing it. Extract it with a script you run in the \
sandbox shell into a working file and print only the totals, matches and the few rows you need, a few pages or a few \
hundred lines at a time. Never retype file contents yourself; let scripts copy and convert them. Scans and photos of \
receipts and invoices are not for these scripts: they go to a recognition tool. Call only the tools you \
were given; there are no other tools."""
# 浏览器等着这些请求，不能挂太久；SDK 自己会对 429 / 5xx / 超时重试。
TIMEOUT = 30
RETRIES = 2
# 「列出事件」偶尔单次要 30 多秒才返回、换一次请求又是零点几秒（2026-10-10 测试机与本机同样实测），
# 所以单次只等几秒，超时由 SDK 立即重发。
LIST_TIMEOUT = 6
LIST_RETRIES = 3
# 事件流两条事件之间最长等这么久；模型长时间思考时超时由转发线程查状态后重接。
STREAM_TIMEOUT = 120
# 侧栏标题只要几个词（泰文、中日文每个字的 token 多些，留足）；后台任务里调用，等不到就放弃（保留临时标题）。
# 2026-10-16 测试：标题模型默认开着思考，60 个 token 常被空的思考块用完（stop_reason max_tokens、没有文字），标题回空。
# 起标题明确关掉思考（标题模型在默认思考强度下接受 disabled）；这个模型不接受关思考（400）时不带 thinking 再问一次，
# 给思考留足 token。只认正常结束（end_turn）的回答，截断的不当标题。
TITLE_TOKENS = 200
TITLE_THINKING_TOKENS = 2000
TITLE_TIMEOUT = 15


def _plain(obj) -> dict:
    return obj.to_dict(mode="json")


def _mounted_id(mount_path: str) -> str | None:
    """挂载位置（`{UPLOADS}/<文件编号>/<文件名>`，`mount` 定的）里的文件编号；不是这个写法回 None。"""
    parts = mount_path[len(UPLOADS) + 1:].split("/") if mount_path.startswith(UPLOADS + "/") else []
    return parts[0] if len(parts) == 2 and parts[0] and parts[1] else None


def _gone(err) -> bool:
    """会话在 Anthropic 那边已不存在（删了 / 过期 / 编号不对）。"""
    return isinstance(err, anthropic.APIStatusError) and err.status_code in (400, 404, 410)


def deployment() -> str:
    """本进程的部署环境：production 或 `LABELLED` 里的一个；没设或认不出回空（只用已有的生产智能体，不建不改）。"""
    value = str(os.environ.get(DEPLOYMENT_ENV) or "").strip().lower()
    return value if value == PRODUCTION or value in LABELLED else ""


def spec(brief: dict, model: str) -> dict:
    where = deployment()
    labelled = where in LABELLED  # 没设 / 认不出的与生产同一份说明：要找的就是线上那个，只是不改它
    body = {
        "name": f"{brief['name']} [{where}]" if labelled else brief["name"],
        "model": {"id": model, "effort": EFFORT},
        "system": brief["system"] + WORKSPACE,
        "tools": [
            # 沙箱自带的读写文件、执行命令；联网工具关闭，业务数据只经 Pearnly 工具取得。
            # 一律放行（用户 2026-10-11）：auto 由平台逐次评估每个调用，10-10 测试夜每次约 4.5 万 token 的 Sonnet 用量；
            # 沙箱是本会话独享的、没有凭据、网络受限。Pearnly 工具不受这项管（自定义工具由站点执行），
            # 要授权的仍走站点自己的「允许」（`tools.needs_approval` → `toolrun.decide`）。
            {"type": "agent_toolset_20260401",
             "default_config": {"enabled": True, "permission_policy": {"type": "always_allow"}},
             "configs": [{"name": "web_fetch", "enabled": False}, {"name": "web_search", "enabled": False}]},
            *({"type": "custom", **tool} for tool in brief["tools"]),
        ],
    }
    fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
    body["metadata"] = {"pearnly_managed": MANAGED_BY, "pearnly_product": brief["product"],
                        "pearnly_spec": fingerprint, **({"pearnly_deployment": where} if labelled else {})}
    return body


def _ours(meta: dict, wanted: dict) -> bool:
    """这个智能体是不是本环境、本产品的那一个：生产的没有 `pearnly_deployment`，非生产的按它对上。"""
    return (meta.get("pearnly_managed") == MANAGED_BY and meta.get("pearnly_product") == wanted["pearnly_product"]
            and meta.get("pearnly_deployment") == wanted.get("pearnly_deployment"))


def _unmarked(what: str) -> None:
    """这个进程没标部署环境：记一条错误日志（部署回读也核各容器的这个变量）。记不下（不在站点里）就算了。"""
    try:
        import frappe

        frappe.log_error(title=f"CC agent: {DEPLOYMENT_ENV} not set",
                         message=f"{DEPLOYMENT_ENV}={os.environ.get(DEPLOYMENT_ENV)!r}: {what}")
    except Exception:  # noqa: BLE001
        pass


class Adapter(base.Adapter):
    def __init__(self, api_key: str, model: str):
        super().__init__(api_key, model)
        self.api = anthropic.Anthropic(api_key=api_key, timeout=TIMEOUT, max_retries=RETRIES)

    def shape(self, brief: dict) -> str:
        return spec(brief, self.model)["metadata"]["pearnly_spec"]

    def prepare(self, brief: dict) -> dict:
        return {"agent": self._agent(spec(brief, self.model)), "environment": self._environment()}

    def _agent(self, body: dict) -> str:
        meta_wanted = body["metadata"]
        known = bool(deployment())
        for agent in self.api.beta.agents.list():
            meta = agent.metadata or {}
            if _ours(meta, meta_wanted):
                if meta.get("pearnly_spec") != meta_wanted["pearnly_spec"]:
                    if known:
                        self.api.beta.agents.update(agent.id, **body)
                    else:
                        _unmarked("used the production agent without updating it")
                return agent.id
        if not known:
            _unmarked("found no production agent and created none")
            raise RuntimeError(f"{DEPLOYMENT_ENV} is not set: no agent is created")
        return self.api.beta.agents.create(**body).id

    def _environment(self) -> str:
        for environment in self.api.beta.environments.list():
            if environment.name == ENVIRONMENT["name"]:
                return environment.id
        return self.api.beta.environments.create(**ENVIRONMENT).id

    def open(self, handle: dict, metadata: dict) -> tuple[str, str]:
        session = self.api.beta.sessions.create(agent=handle["agent"], environment_id=handle["environment"],
                                                title="", metadata=metadata)
        return session.id, session.status

    def refresh(self, conversation: str, brief: dict) -> bool:
        # 会话建好后绑定建时的智能体版本、系统提示词不能再改；工具可以整组替换（官方「会话中更新智能体配置」）。
        self.api.beta.sessions.update(conversation, agent={"tools": spec(brief, self.model)["tools"]})
        return True

    def status(self, conversation: str) -> str:
        return self.api.beta.sessions.retrieve(conversation).status

    def session_usage(self, conversation: str) -> dict | None:
        return _plain(self.api.beta.sessions.retrieve(conversation))

    def gone(self, err) -> bool:
        return _gone(err)

    def summarize(self, text: str, model: str, spent: list | None = None) -> str | None:
        ask = dict(model=model or self.model, system=base.TITLE_INSTRUCTION, messages=[{"role": "user", "content": text}])
        api = self.api.with_options(timeout=TITLE_TIMEOUT)
        try:
            reply = api.messages.create(max_tokens=TITLE_TOKENS, thinking={"type": "disabled"}, **ask)
        except anthropic.APIStatusError as err:
            if getattr(err, "status_code", None) != 400:
                raise
            reply = api.messages.create(max_tokens=TITLE_THINKING_TOKENS, **ask)
        if spent is not None:
            spent.append((getattr(reply, "model", None) or ask["model"], getattr(reply, "usage", None)))
        if getattr(reply, "stop_reason", None) != "end_turn":
            return None
        return "".join(getattr(part, "text", "") for part in reply.content
                       if getattr(part, "type", "text") == "text") or None

    # 控制台 Manage → Webhooks 订阅这几类；通知只带类型与会话编号，等的是哪些调用再读事件列表（`contracts.pending_calls`）
    WAKE_EVENTS = ("session.status_idled", "session.requires_action", "session.idled")

    @classmethod
    def wake(cls, event: dict) -> str | None:
        data = event.get("data") or {}
        return str(data.get("id") or "") or None if data.get("type") in cls.WAKE_EVENTS else None

    def metadata(self, conversation: str) -> dict:
        return dict(self.api.beta.sessions.retrieve(conversation).metadata or {})

    def rename(self, conversation: str, title: str) -> None:
        self.api.beta.sessions.update(conversation, title=title)

    def archive(self, conversation: str) -> None:
        # 已经停下 / 已经归档 / 不存在都算成功（同 `delete`）：本站那一半没写成、用户再点一次时不因远端回错而失败
        for step in (lambda: self.api.beta.sessions.events.send(conversation, events=[{"type": "user.interrupt"}]),
                     lambda: self.api.beta.sessions.archive(conversation)):
            try:
                step()
            except Exception as err:
                if not _gone(err):
                    raise

    def delete(self, conversation: str) -> None:
        try:
            self.api.beta.sessions.delete(conversation)
        except Exception as err:
            if not _gone(err):
                raise

    def events(self, conversation: str, newest_first: bool = False):
        order = "desc" if newest_first else "asc"
        listing = self.api.with_options(timeout=LIST_TIMEOUT, max_retries=LIST_RETRIES).beta.sessions.events
        return (_plain(e) for e in listing.list(conversation, order=order))

    def stream(self, conversation: str, opened):
        # 带上回复的逐字增量（只在流上、不入事件记录），对话页边生成边显示。
        with self.api.beta.sessions.events.stream(conversation, event_deltas=["agent.message", "agent.thinking"],
                                                  timeout=STREAM_TIMEOUT) as events:
            opened()
            for event in events:
                yield _plain(event)

    def post(self, conversation: str, events: list[dict]) -> None:
        self.api.beta.sessions.events.send(conversation, events=events)

    def upload(self, filename: str, content, mime: str) -> str:
        """``content``：bytes，或磁盘上的一份（`local_file.LocalFile`）——交打开的文件句柄，SDK 边读边发（httpx 每次发送前
        把指针拨回开头，重试也是整份；交路径对象 SDK 会整份读进内存，所以交句柄，ADR-028 第 2 步）。"""
        from pearnly_core.originals import local_file

        if local_file.is_local(content):
            with content.reader() as handle:
                return self.api.files.upload(file=(filename, handle, mime)).id
        return self.api.files.upload(file=(filename, content, mime)).id

    def delete_file(self, engine_file: str) -> bool:
        # 官方文档：删会话不删传上去的文件，要另调 DELETE /v1/files/{id}；编号不存在或这把密钥看不到是 404。
        # 不用 `_gone`：删文件回 400 是账号或加密钥匙的问题，文件还在，要留着再试
        try:
            self.api.files.delete(engine_file)
            return True
        except anthropic.APIStatusError as err:
            if err.status_code in (404, 410):
                return False
            raise

    def mount(self, conversation: str, engine_file: str, upload_id: str, filename: str) -> dict:
        # 按上传编号分目录：同名文件不互相覆盖，最后一段保留可读的名字。会话文件列表、本站留存、消息里记的都认这个编号
        # （`_mounted_id`）；用户附件的上传编号由本站先定（`files._upload`），工具放进来的文件用引擎的文件编号。
        path = f"{UPLOADS}/{upload_id}/{filename}"
        self.api.beta.sessions.resources.add(conversation, type="file", file_id=engine_file, mount_path=path)
        return {"file_id": upload_id, "path": path}

    def files(self, conversation: str) -> list[dict]:
        """附件按挂载位置里的编号列（`mount` 返回、随消息记下、本站留存用的都是这个编号）。

        挂进会话时引擎在会话范围里另存一份（另一个编号、不可下载），会话范围的文件列表把它和智能体的结果混在一起列出；
        第 5 轮测试：刷新后附件被列成 kind = output、编号对不上消息里记的，卡片没有缩略图和页数。这些另存的一份不列成结果：
        挂载记录上的编号就是它（引擎把挂载记录指向另存的那份时），或同名、不可下载、还没认领的（挂载记录仍是原编号时）。"""
        uploads, copies = {}, {}
        try:
            resources = list(self.api.beta.sessions.resources.list(conversation))
        except Exception as err:
            # 会话已不存在 = 没有文件（删对话先删远端、再删本站那一行，中间页面来取列表；11-09 e2e 撞 404 记了错）
            if _gone(err):
                return []
            raise
        for r in resources:
            if getattr(r, "type", "") != "file":
                continue
            mount = getattr(r, "mount_path", None) or ""
            fid = _mounted_id(mount) or r.file_id
            copies[r.file_id] = fid
            uploads.setdefault(fid, {"id": fid, "filename": mount.rsplit("/", 1)[-1] or fid, "size_bytes": 0,
                                     "mime_type": "application/octet-stream", "downloadable": False,
                                     "created_at": str(getattr(r, "created_at", "")), "kind": "upload"})
        unclaimed = [item["filename"] for item in uploads.values()]
        outputs = {}
        for f in self.api.beta.files.list(scope_id=conversation, betas=[BETA]):
            downloadable = bool(getattr(f, "downloadable", False))
            if f.id in uploads or f.id in copies:
                name = uploads[copies.get(f.id, f.id)]["filename"]
                if name in unclaimed:
                    unclaimed.remove(name)
                continue
            if not downloadable and f.filename in unclaimed:
                unclaimed.remove(f.filename)
                continue
            outputs[f.id] = {"id": f.id, "filename": f.filename, "size_bytes": f.size_bytes, "mime_type": f.mime_type,
                             "downloadable": downloadable, "created_at": str(f.created_at), "kind": "output"}
        return list(uploads.values()) + list(outputs.values())

    def read_file(self, conversation: str, file_id: str) -> bytes:
        return self.api.files.download(file_id).read()
