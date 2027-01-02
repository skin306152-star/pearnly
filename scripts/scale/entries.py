"""全站「性能与量大」入口清单：从代码与产品地图机器生成（用户 2027-01-01 的硬要求：不凭记忆列、不许漏）。

- `collect()`：全部入口，一条一个 `Entry`。来源见 `SOURCES`，每个来源一个函数，都按声明或语法树扫，不按某个页面、某个租户单独写；
- `classify()`：按 `classes.toml` 里从上到下第一条对上的规则归进十类之一；一条都对不上的 `klass = 0`，单列，不硬塞；
- `marks`：静态线索（走没走共用导出、有没有分页参数、够不够得着循环查库……）。**线索是读代码得出的，不是实测结论**，
  只用来排先后和给闸门（scripts/check-scale.py）用。

纯离线：只读仓库文件，不导入产品代码，不连网络。
"""
from __future__ import annotations

import ast
import functools
import gc
import importlib.util
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APPS = {"pearnly_core": "共用", "pearnly_erp_portal": "ERP", "pearnly_cowork": "Cowork", "pearnly_dms": "DMS",
        "pearnly_control": "控制面"}
DEEP = 8      # 线索往下找几层本仓函数
NEAR = 2      # 闸门只认这么近的：再远就分不清是这个入口的事还是共用层的事


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@dataclass
class Entry:
    id: str
    kind: str
    product: str
    channel: str
    file: str
    line: int = 0
    where: str = ""
    function: str = ""                          # 对应的服务端函数全名；页面、按钮这类没有
    callers: list = field(default_factory=list)
    marks: dict = field(default_factory=dict)   # 线索 -> 最近在第几层（0 = 入口自己）
    klass: int = 0
    rule: str = ""


# ---------------------------------------------------------------- 本仓函数与线索

PARSERS = {"load_workbook", "load_workbook_sheets", "load_csv_sheets", "open_workbook", "read_xlsx_file_from_attached_file"}
ENQUEUES = {"enqueue", "enqueue_once", "enqueue_latest", "enqueue_doc"}
SHARED_EXPORT = {"pearnly_core.exports.service.deliver", "pearnly_core.exports.service.enqueue",
                 "pearnly_core.exports.service.give", "pearnly_core.exports.stepped.enqueue"}
LEDGER_JOB = {"pearnly_core.cc_desktop.jobs.enqueue"}
SHARED_IMPORT = {"pearnly_core.desk.sheet_import.start"}   # 大表导入共用的启动函数：第一个参数就是后台跑的函数，任务名与时限由它给
PAGING = {"start", "limit_start", "page", "page_length", "limit_page_length", "offset", "cursor", "after", "before", "limit"}
PAGE_KEYS = PAGING - {"after", "before", "start", "page"}


def _remember(loops) -> None:
    """同一次扫描里每个文件只解析一次、每个函数里的调用只找一次（只改本进程里这份副本，检查脚本自己照旧）。"""
    plain, known = loops.calls_in, {}
    loops.Module = functools.cache(loops.Module)

    def calls_in(node, deferred=True):
        if not deferred:
            return plain(node, deferred)
        if id(node) not in known:
            known[id(node)] = (node, plain(node))   # 连节点一起留着：放掉后编号会被别的节点用上
        return known[id(node)][1]

    loops.calls_in = calls_in


class Code:
    """全部产品 Python 的函数、调用关系与每个函数自己的线索。"""

    def __init__(self, root: Path = ROOT):
        self.root = root
        self.loops = _load("pearnly_check_loop_queries", ROOT / "scripts/check-loop-queries.py")
        self.unbounded = _load("pearnly_check_unbounded", ROOT / "scripts/check-unbounded-queries.py")
        self.loops.ROOT = root
        _remember(self.loops)
        self.modules, self.functions = {}, {}   # 全名 -> (Module, 节点)
        for path in self.loops.sources():
            module = self.loops.Module(path)
            self.modules[module.name] = module
            for name, node in module.functions.items():
                self.functions[f"{module.name}.{name}"] = (module, node)
            for owner in module.tree.body:
                if isinstance(owner, ast.ClassDef):
                    for node in owner.body:
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            self.functions[f"{module.name}.{owner.name}.{node.name}"] = (module, node)
        looped = {}
        for rel, line, what in self.loops.findings():
            looped.setdefault(rel, []).append(line)
        self.own, self.calls = {}, {}
        for full, (module, node) in self.functions.items():
            owner = full[len(module.name) + 1:].rpartition(".")[0]
            self.own[full], self.calls[full] = self._read(module, node, owner, looped)

    def rel(self, module) -> str:
        return module.path.relative_to(self.root).as_posix()

    def _relative(self, module) -> dict:
        """相对导入（``from .x import y``）的名字 → 全名；检查脚本的 Module 只认绝对导入。"""
        if not hasattr(module, "relative_names"):
            module.relative_names = {}
            package = module.name.split(".")
            if module.path.name != "__init__.py":
                package.pop()
            for node in ast.walk(module.tree):
                if isinstance(node, ast.ImportFrom) and node.level:
                    base = package[:len(package) - node.level + 1] + (node.module.split(".") if node.module else [])
                    for alias in node.names:
                        module.relative_names[alias.asname or alias.name] = ".".join(base + [alias.name])
        return module.relative_names

    def target(self, module, node, owner="") -> str | None:
        """一个名字或属性指到哪个函数：同文件、导入（含相对导入）、``self.方法``，再顺着转手导出往下找。"""
        names = self._relative(module)
        full = None
        if isinstance(node, ast.Name):
            full = f"{module.name}.{node.id}" if node.id in module.functions else names.get(node.id) or module.imported.get(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id in ("self", "cls") and owner:
                full = f"{module.name}.{owner}.{node.attr}"
            else:
                base = names.get(node.value.id) or module.aliases.get(node.value.id)
                full = f"{base}.{node.attr}" if base else None
        for _ in range(4):
            if not full or full in self.functions:
                break
            holder, _, name = full.rpartition(".")
            passed = self.modules.get(holder)
            following = passed and (self._relative(passed).get(name) or passed.imported.get(name))
            if not following or following == full:
                break
            full = following
        return full

    def _read(self, module, node, owner, looped):
        marks, targets = set(), set()
        for call in self.loops.calls_in(node):
            name = self.loops._dotted(call.func)
            last = name.rpartition(".")[2]
            target = self.target(module, call.func, owner)
            # 当参数传出去的函数也算会被调（`_transaction(upload.create, …)`）
            for reference in [target] + [self.target(module, a, owner) for a in list(call.args) + [k.value for k in call.keywords]
                                         if isinstance(a, (ast.Name, ast.Attribute))]:
                if reference in self.functions and self.functions[reference][1] is not node:
                    targets.add(reference)
            if last in PARSERS:
                marks.add("parse")
            if last in ENQUEUES and is_queue_call(name, target):
                marks.add("job")
            if target in SHARED_EXPORT:
                marks.add("export-shared")
            if target in LEDGER_JOB:
                marks.add("ledger-job")
            if last == "get_pdf":
                marks.add("pdf")
            if any(k.arg == "filecontent" for k in call.keywords):
                marks.add("download")
            if last == "get_all" or last == "get_list":
                if any(k.arg in ("limit_start", "start") for k in call.keywords):
                    marks.add("paged-query")
        if "filecontent" in module.text or "request.files" in module.text:
            marks |= self._files(node)
        inside = range(node.lineno, node.end_lineno + 1)
        if any(line in inside for line in looped.get(self.rel(module), ())):
            marks.add("loop-query")
        if any(line in inside for line in self._unbounded(module)):
            marks.add("unbounded")
        return marks, targets

    def _files(self, node) -> set:
        """收上传、往响应里塞文件。"""
        marks = set()
        for part in ast.walk(node):
            if isinstance(part, ast.Attribute) and part.attr == "filecontent" and isinstance(part.ctx, ast.Store):
                marks.add("download")
            elif isinstance(part, ast.Subscript) and isinstance(part.ctx, ast.Store) and isinstance(part.slice, ast.Constant) \
                    and part.slice.value == "filecontent":
                marks.add("download")
            elif isinstance(part, ast.Dict) and any(isinstance(k, ast.Constant) and k.value == "filecontent" for k in part.keys):
                marks.add("download")
            elif isinstance(part, ast.Attribute) and part.attr == "files" and self.loops._dotted(part) == "frappe.request.files":
                marks.add("upload")
        return marks

    def _unbounded(self, module):
        if not hasattr(module, "unbounded_lines"):
            module.unbounded_lines = self.unbounded.python_hits(module.path)
        return module.unbounded_lines

    def reach(self, full: str, depth: int = DEEP) -> dict:
        """从这个函数出发够得着的线索 → 最近在第几层。"""
        found, seen, layer = {}, {full}, [full]
        for level in range(depth + 1):
            following = []
            for name in layer:
                for mark in self.own.get(name, ()):
                    found.setdefault(mark, level)
                for target in self.calls.get(name, ()):
                    if target not in seen and target in self.functions:
                        seen.add(target)
                        following.append(target)
            layer = following
            if not layer:
                break
        return found

    def params(self, full: str) -> set:
        _, node = self.functions[full]
        given = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        return {a.arg for a in given}

    def paged(self, full: str, depth: int = 2) -> bool:
        """入口收分页参数，或自己读请求里的分页键；只写 ``**kwargs`` 原样往下交的，看接手的函数。"""
        if self.params(full) & PAGING:
            return True
        _, node = self.functions[full]
        if any(isinstance(p, ast.Constant) and p.value in PAGE_KEYS for p in ast.walk(node)):
            return True
        return bool(node.args.kwarg and depth) and any(self.paged(t, depth - 1) for t in self.calls[full] if t in self.functions)


def is_queue_call(name: str, target: str | None) -> bool:
    """真的排后台任务的调用；产品里同名的别的函数（排导出、排写账件、排出题）不算。"""
    last = name.rpartition(".")[2]
    if last in ("enqueue_once", "enqueue_latest"):
        return True
    return name in ("frappe.enqueue", "frappe.enqueue_doc", "frappe.utils.background_jobs.enqueue") \
        or target in ("frappe.enqueue", "frappe.utils.background_jobs.enqueue", "pearnly_dms.line.out.enqueue")


# ---------------------------------------------------------------- 各来源

def product_of(path: str) -> str:
    return next((name for app, name in APPS.items() if path.startswith(f"apps/{app}/")), "共用")


def _whitelisted(node) -> bool:
    for mark in node.decorator_list:
        target = mark.func if isinstance(mark, ast.Call) else mark
        if isinstance(target, ast.Attribute) and target.attr == "whitelist":
            return True
    return False


def endpoints(code: Code, repo, pm) -> list[Entry]:
    """白名单接口（五个应用，含 DocType 类里的方法）。"""
    callers = {k: v.callers for k, v in pm.discover_endpoints(repo).items()}
    index, _ = pm.caller_index(repo)
    found = []
    for full, (module, node) in code.functions.items():
        if not _whitelisted(node):
            continue
        rel = code.rel(module)
        known = callers.get(full)
        if known is None:
            known = sorted(p for p in index.get(full, set()) | index.get(module.name, set())
                           if p != rel and re.search(rf"\b{re.escape(node.name)}\b", repo.text(p)))
        found.append(Entry(f"api:{full}", "api", product_of(rel), _channel(known), rel, node.lineno,
                           (ast.get_docstring(node) or "").strip().split("\n")[0][:90], full, known))
    return found


def _channel(callers) -> str:
    """接口被谁调：对话页、桌面版、LINE 网页、电脑网页；一个都没有就写「内部」。"""
    seen = []
    for path in callers:
        name = "cc-chat" if path.startswith("frontend/assistant/") else "cc-desktop" if path.startswith("companion/") \
            else "line" if "/www/" in path or "/liff/" in path or path.startswith("frontend/") \
            else "desk" if path.endswith((".js", ".html")) else ""
        if name and name not in seen:
            seen.append(name)
    return "+".join(sorted(seen)) or "internal"


def product_map_entries(code: Code, repo, pm) -> list[Entry]:
    """产品地图发现的入口：页面、页头按钮、LINE 菜单 / 按钮 / 消息、CC 工具、代录钩子、CC 视图与动作、扫码。"""
    found = []
    for item in pm.discover(repo).values():
        found.append(Entry(item.anchor, item.kind, item.product, item.channel, (item.files or [""])[0], 0, item.where[:90]))
    return found


def other_pages(code: Code, repo, pm) -> list[Entry]:
    """产品地图第一期没收的：DMS 与控制面的页面、页头按钮，DMS 其余 LINE 入口，不登录 Desk 的网页。"""
    found = []
    navigation = (pm.hooks_value(repo, "pearnly_dms", "pearnly_navigation") or [{}])[0]
    hooks = "apps/pearnly_dms/pearnly_dms/hooks.py"
    for page in navigation.get("pages", []):
        files = pm._page_files(repo, page[1], "DMS", [])
        found.append(Entry(f"nav:dms:{page[1]}", "nav-page", "DMS", "desk", (files or [hooks])[0], 0, f"侧栏「{page[1]}」"))
    for page, actions in navigation.get("actions", {}).items():
        for action in actions:
            found.append(Entry(f"action:dms:{page}:{action}", "page-action", "DMS", "desk", hooks, 0, f"{page} 页头「{action}」"))
    for path in repo.files:
        match = re.match(r"apps/pearnly_control/.+/page/([a-z_]+)/\1\.json$", path)
        if match:
            found.append(Entry(f"page:control:{match[1].replace('_', '-')}", "page", "控制面", "desk", path, 0, f"页面 {match[1]}"))
        match = re.match(r"apps/(pearnly_\w+)/\1/www/(.+)\.html$", path)
        if match and "/liff/" not in path:
            found.append(Entry(f"www:{APPS[match[1]]}:/{match[2]}", "www-page", APPS[match[1]], "web", path, 0, f"网页 /{match[2]}"))
    declared = dict(pm.LINE_FILES)
    try:   # 同一个发现器，把 DMS 的范围放宽到整个应用
        pm.LINE_FILES = {"DMS": ["apps/pearnly_dms/pearnly_dms/**/*.py"]}
        for item in pm.discover_line(repo):
            found.append(Entry(item.anchor, item.kind, "DMS", "line", item.files[0], 0, item.where[:90]))
    finally:
        pm.LINE_FILES = declared
    return found


def _strings(node) -> list[str]:
    return [p.value for p in ast.walk(node) if isinstance(p, ast.Constant) and isinstance(p.value, str)]


def hook_entries(code: Code, repo, pm) -> list[Entry]:
    """hooks.py 里声明的：定时任务、LINE 回调处理器、识别工作流、引导卡、每次请求 / 开页 / 保存 / 列表过滤都跑的钩子。"""
    wanted = {"scheduler_events": "schedule", "pearnly_line_handlers": "line-webhook", "pearnly_ocr_handlers": "ocr-flow",
              "pearnly_guides": "cc-guide", "permission_query_conditions": "list-filter", "doc_events": "on-save",
               "boot_session": "boot", "extend_bootinfo": "boot", "before_request": "every-request",
              "after_request": "every-request", "pearnly_dms_snapshot_collectors": "sync"}
    found = {}
    for app, product in APPS.items():
        path = f"apps/{app}/{app}/hooks.py"
        tree = repo.tree(path)
        names = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign) for t in n.targets
                 if isinstance(t, ast.Name) and isinstance(n.value, ast.Constant)}
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                kind = wanted.get(getattr(target, "id", ""))
                if not kind:
                    continue
                loose = [names.get(p.id) for p in ast.walk(node.value) if isinstance(p, ast.Name)]
                for dotted in _strings(node.value) + [x for x in loose if isinstance(x, str)]:
                    if not dotted.startswith("pearnly_") or dotted.count(".") < 2:
                        continue
                    if kind == "cc-guide":
                        found.update(_guides(code, repo, pm, dotted, product))
                        continue
                    module, line = code.functions.get(dotted, (None, None))
                    file = code.rel(module) if module else pm._module_file(repo, dotted.rpartition(".")[0]) or path
                    found[f"{kind}:{dotted}"] = Entry(f"{kind}:{dotted}", kind, product, "background" if kind in
                                                     ("schedule", "ocr-flow", "sync") else "line" if kind == "line-webhook" else "desk",
                                                     file, line.lineno if line is not None else 0,
                                                     f"{getattr(target, 'id', '')}", dotted if module else "")
    return list(found.values())


def _guides(code: Code, repo, pm, dotted: str, product: str) -> dict:
    """引导卡：``X.GUIDES`` 是纯字面量，每个字典的 ``id`` 一张；列不出来就整份算一条，不丢。"""
    path = pm._module_file(repo, dotted.rpartition(".")[0])
    node = pm._assigned(repo.tree(path), dotted.rpartition(".")[2]) if path else None
    names = [v.value for item in getattr(node, "elts", []) if isinstance(item, ast.Dict)
             for k, v in zip(item.keys, item.values) if isinstance(k, ast.Constant) and k.value == "id" and isinstance(v, ast.Constant)]
    names = names or ["*"]
    module = dotted.rpartition(".")[0]
    return {f"guide:{module}:{n}": Entry(f"guide:{module}:{n}", "cc-guide", product, "cc-chat", path, 0, f"引导卡 {n}") for n in names}


def jobs(code: Code, repo, pm) -> list[Entry]:
    """代码里排的后台任务：按被排的函数一条；目标是变量、认不出的按「排它的函数」一条，不丢。"""
    found = {}
    for full, (module, node) in code.functions.items():
        if "enqueue" not in module.text and "sheet_import" not in module.text:
            continue
        constants = {t.id: n.value for n in module.tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
        for call in code.loops.calls_in(node):
            name = code.loops._dotted(call.func)
            called = code.target(module, call.func)
            if called not in SHARED_IMPORT and (name.rpartition(".")[2] not in ENQUEUES or not is_queue_call(name, called)):
                continue
            if full.startswith("pearnly_core.transaction.queue."):
                continue   # 共用的排队函数本身
            first = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "method"), None)
            target = _text(first, constants)
            known = target in code.functions
            ident = f"job:{target}" if known else f"job:{full}→{target or '变量'}"
            entry = found.setdefault(ident, Entry(ident, "job", product_of(code.rel(module)), "background", code.rel(module),
                                                  call.lineno, f"由 {full} 排", target if known else ""))
            if full not in entry.callers:
                entry.callers.append(full)
            given = {k.arg for k in call.keywords}
            direct = name.startswith("frappe.")   # 经共用排队函数、DMS 发信层的，任务名由那一层给
            if direct and "job_id" not in given and None not in given:
                entry.marks["job-no-id"] = 0
            if direct and "timeout" not in given and None not in given:
                entry.marks["job-no-timeout"] = 0
    return list(found.values())


def _text(node, constants) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and node.id in constants:
        return _text(constants[node.id], {})
    if isinstance(node, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else
                       _text(v.value, constants) or "{" + getattr(v.value, "id", "x") + "}" for v in node.values)
    return ""


def tables(code: Code, repo, pm) -> list[Entry]:
    """会一直长的东西：每张自有的表（单例与子表除外——子表跟着主表长）。"""
    import json

    found = []
    for path in repo.files:
        if not re.match(r"apps/pearnly_\w+/.+/doctype/([a-z0-9_]+)/\1\.json$", path):
            continue
        spec = json.loads(repo.text(path))
        if spec.get("issingle") or spec.get("istable") or spec.get("is_virtual"):
            continue
        found.append(Entry(f"table:{spec['name']}", "table", product_of(path), "storage", path, 0, f"表 {spec['name']}"))
    return found


def desktop(code: Code, repo, pm) -> list[Entry]:
    """CC 桌面版：向服务端领的每种活，和每个直接写 Express 账本的模块。"""
    found = []
    contract = "companion/src/companion/request_contract.py"
    for kind in ast.literal_eval(pm._assigned(repo.tree(contract), "KINDS")):
        found.append(Entry(f"desktop-request:{kind}", "desktop-request", "共用", "cc-desktop", contract, 0, f"桌面版读取 {kind}"))
    for path in repo.glob("companion/src/companion/**/*.py"):
        if pm.is_test(path) or path.endswith("/shared_write.py"):
            continue
        if re.search(r"^\s*(?:from|import)\s[^\n]*\bshared_write\b", repo.text(path), re.M):
            name = path[len("companion/src/companion/"):-3].replace("/", ".")
            found.append(Entry(f"desktop-write:{name}", "desktop-write", "共用", "cc-desktop", path, 0, f"桌面版写账模块 {name}"))
    return found


def operations(code: Code, repo, pm) -> list[Entry]:
    """部署与运维：生产脚本（各自的测试除外）、生产容器、站外主机上的服务。"""
    found = []
    for path in repo.files:
        if path.startswith("scripts/production/") and path.endswith((".sh", ".py")) and not path.rsplit("/", 1)[1].startswith("test"):
            found.append(Entry(f"ops:{path[len('scripts/production/'):]}", "ops-script", "共用", "ops", path, 0, _purpose(repo.text(path))))
    for path in repo.glob("infrastructure/compose/0*.yml"):
        if "dev-mounts" in path:
            continue   # 只在开发机挂源码用，不是另一套容器
        block = repo.text(path).partition("\nservices:")[2]
        for name in re.findall(r"^  ([a-z][\w-]*):\s*$", re.split(r"^\S", block, maxsplit=1, flags=re.M)[0], re.M):
            found.append(Entry(f"container:{path.rsplit('/', 1)[1]}:{name}", "container", "共用", "ops", path, 0, f"容器 {name}"))
    return found


def _purpose(text: str) -> str:
    for line in text.splitlines()[:12]:
        line = line.strip().strip('"#').strip()
        if line and not line.startswith("!"):
            return line[:90]
    return ""


SOURCES = (endpoints, product_map_entries, other_pages, hook_entries, jobs, tables, desktop, operations)


# ---------------------------------------------------------------- 归类

def rules(path: Path | None = None) -> dict:
    return tomllib.loads((path or ROOT / "scripts/scale/classes.toml").read_text(encoding="utf-8"))


def classify(entry: Entry, config: dict) -> None:
    for rule in config["rule"]:
        if "kind" in rule and entry.kind not in rule["kind"]:
            continue
        if "channel" in rule and not set(entry.channel.split("+")) & set(rule["channel"]):
            continue
        if "mark" in rule and not any(entry.marks.get(m, 99) <= rule.get("within", NEAR) for m in rule["mark"]):
            continue
        if "match" in rule and not re.search(rule["match"], entry.id + " " + entry.file):
            continue
        entry.klass, entry.rule = rule["class"], rule["why"]
        return


def collect(root: Path = ROOT, config: dict | None = None) -> tuple[list[Entry], Code]:
    """全部入口（归好类、带线索）与代码索引。扫描只建不丢，中途不做垃圾回收，快约三分之一。"""
    collecting = gc.isenabled()
    gc.disable()
    try:
        return _collect(Path(root), config)
    finally:
        if collecting:
            gc.enable()


def _collect(root: Path, config: dict | None) -> tuple[list[Entry], Code]:
    sys.path.insert(0, str(ROOT / "scripts" / "impact"))
    import product_map as pm

    repo, code = pm.Repo(root), Code(root)
    entries = {}
    for source in SOURCES:
        for entry in source(code, repo, pm):
            entries.setdefault(entry.id, entry)
    config = config or rules()
    for entry in entries.values():
        if entry.function:
            for mark, level in code.reach(entry.function).items():
                entry.marks.setdefault(mark, level)
            if code.paged(entry.function):
                entry.marks["paged"] = 0
        classify(entry, config)
    return sorted(entries.values(), key=lambda e: (e.klass or 99, e.kind, e.id)), code
