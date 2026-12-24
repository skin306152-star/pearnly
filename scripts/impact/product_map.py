"""产品地图：用户能碰到的入口清单（评估与审定见 docs/work/2026-11-04-product-map.md）。

本模块只做三件事，闸门（scripts/check-product-map.py）与部署脚本共用：
- `discover()`：从代码枚举入口（锚点），一类一个发现器，不按某个页面、某个租户单独写；
- `load()`：读地图文件 scripts/impact/product-map/*.toml 与旁边的 not_entries.toml、config.toml、untested_baseline.txt；
- `validate()` / `status()`：地图行本身的格式与引用是否成立、每行每端的测试强度（绿 / 黄 / 真机 / 红）；
- `e2e_scenarios()`：登录后端到端场景登记表 tests/e2e/registry.toml（部署后对测试租户跑，docs/work/2026-11-05-product-map-next.md）。

纯离线：只读 tracked 文件，不导入产品代码、不连网络。
"""
from __future__ import annotations

import ast
import fnmatch
import re
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAP_DIR = ROOT / "scripts" / "impact" / "product-map"
SHARED_PARTS = ROOT / "scripts" / "impact" / "shared-parts.toml"
FLOWS = ROOT / "tests" / "flows" / "registry.toml"
E2E = ROOT / "tests" / "e2e" / "registry.toml"

# 一期范围：ERP 与 Cowork（DMS、控制面第二期）
APPS = {"pearnly_erp_portal": "ERP", "pearnly_cowork": "Cowork"}
CODE = {"ERP": "erp", "Cowork": "cowork"}
LINE_CODE = {**CODE, "DMS": "dms"}  # 只给 LINE 扫描用（DMS 其余入口第二期）
PRODUCTS = {"ERP", "Cowork", "DMS", "控制面", "共用"}
CHANNELS = {"desk", "line", "cc-chat", "cc-operator", "cc-desktop"}
ENDS = ("desktop", "mobile")
KINDS = {"nav-page", "page-action", "page", "report", "line-menu", "line-postback", "line-link", "line-event",
         "line-message", "liff-page", "cc-tool", "cc-operator-hook", "cc-view", "cc-action", "cc-nav", "scan"}
# 还没有可扫声明的类型（F 块 11-04 给 CC 外壳动作加了 `// map:` 注释，现在没有了）
UNSCANNED_KINDS: set = set()
PROBES = {"liff", "http", "assistant-gate"}
ENDPOINT_KINDS = {"dynamic", "compat", "internal", "delete"}
CONFIG_CLASSES = {"same", "shape", "presence", "varies", "infra"}
ROW_FIELDS = {"id", "product", "products", "channel", "ends", "kind", "anchor", "where", "parts", "config", "tests",
              "device", "device_only", "must_verify", "probe", "group", "na", "incidents", "note", "cc", "cc_na"}
CONFIG_REF = re.compile(r"^(site|liff|line|feature|kc|ext|dns|tls):\S+$")
FLOW_VIEWPORTS = {"desktop": "desktop", "mobile": "mobile"}
# 站外设置（config.toml 的 [ext."<引用>"]，11-05 G 块）：只有三类，读法在部署前对比（scripts/production/check-external-config.py）
EXT_CLASSES = {"same", "shape", "presence"}
EXT_WHERE = {"production", "local"}
# e2e 的三种跑法与它们算哪一端：iPhone 近似（WebKit）算手机
E2E_RUNS = {"desktop": "desktop", "mobile": "mobile", "iphone": "mobile"}
E2E_FIELDS = {"id", "product", "runs", "where", "asserts", "since"}


def tracked(root=ROOT) -> list[str]:
    out = subprocess.run(["git", "-c", "core.quotepath=off", "ls-files"], cwd=root, check=True, capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if line]


def is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith("tests/") or "/tests/" in path or name.startswith("test_") or name.startswith("test-") \
        or "/patches/" in path


def _match(path: str, pattern: str) -> bool:
    return fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(path, pattern.replace("**/", ""))


# ---------------------------------------------------------------- 发现

@dataclass
class Found:
    anchor: str
    kind: str
    product: str
    channel: str
    ends: list
    files: list
    where: str = ""


class Repo:
    """一次读完 tracked 文件，发现器共用。"""

    def __init__(self, root=ROOT, files=None):
        self.root = Path(root)
        self.files = files if files is not None else tracked(self.root)
        self.present = set(self.files)
        self._text = {}

    def text(self, path: str) -> str:
        if path not in self._text:
            try:
                self._text[path] = (self.root / path).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                self._text[path] = ""
        return self._text[path]

    def tree(self, path: str):
        return ast.parse(self.text(path))

    def glob(self, pattern: str) -> list[str]:
        return [path for path in self.files if _match(path, pattern)]


def _assigned(tree, name):
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == name for t in node.targets):
            return node.value
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == name and node.value is not None:
            return node.value
    return None


def hooks_value(repo: Repo, app: str, name: str):
    node = _assigned(repo.tree(f"apps/{app}/{app}/hooks.py"), name)
    return ast.literal_eval(node) if node is not None else None


def _module_file(repo: Repo, dotted: str) -> str:
    """`pearnly_x.a.b` → `apps/pearnly_x/pearnly_x/a/b.py`（或包的 __init__.py）；找不到返回空串。"""
    app, *rest = dotted.split(".")
    base = f"apps/{app}/{app}/" + "/".join(rest)
    for candidate in (base + ".py", base + "/__init__.py"):
        if candidate in repo.present:
            return candidate
    return ""


def _impact_entries(repo: Repo) -> list:
    if not SHARED_PARTS.exists() and "scripts/impact/shared-parts.toml" not in repo.present:
        return []
    return tomllib.loads(repo.text("scripts/impact/shared-parts.toml")).get("entry", [])


def _page_files(repo: Repo, page: str, product: str | None, impact: list) -> list:
    stem = page.replace("-", "_")
    files = [p for p in repo.files if p.endswith(f"/page/{stem}/{stem}.js")]
    for entry in impact:
        if entry.get("url") == f"/desk/{page}" and (product is None or entry.get("product") == product):
            files.extend(entry.get("files", []))
    return sorted(dict.fromkeys(files))


def discover_desk(repo: Repo) -> list[Found]:
    impact = _impact_entries(repo)
    found, nav_pages = [], set()
    for app, product in APPS.items():
        code = CODE[product]
        hooks = f"apps/{app}/{app}/hooks.py"
        navigation = (hooks_value(repo, app, "pearnly_navigation") or [{}])[0]
        for page in navigation.get("pages", []):
            name = page[1]
            nav_pages.add(name)
            found.append(Found(f"nav:{code}:{name}", "nav-page", product, "desk", list(ENDS),
                               _page_files(repo, name, product, impact) or [hooks], f"侧栏「{name}」"))
        for page, codes in navigation.get("actions", {}).items():
            files = _page_files(repo, page, product, impact) if page.startswith("pearnly-") else [hooks]
            for action in codes:
                found.append(Found(f"action:{code}:{page}:{action}", "page-action", product, "desk", list(ENDS),
                                   files or [hooks], f"{page} 页头「{action}」"))
    for app in ("pearnly_dms",):  # DMS 二期入图；它导航里的页不算 ERP / Cowork 的「不在导航的页」
        if f"apps/{app}/{app}/hooks.py" in repo.present:
            for page in (hooks_value(repo, app, "pearnly_navigation") or [{}])[0].get("pages", []):
                nav_pages.add(page[1])
    for path in repo.files:
        match = re.match(r"apps/(pearnly_core|pearnly_erp_portal|pearnly_cowork)/.+/page/([a-z_]+)/\2\.json$", path)
        if not match:
            continue
        page = match.group(2).replace("_", "-")
        if page in nav_pages:
            continue
        owners = {e.get("product") for e in impact if e.get("url") == f"/desk/{page}"} & set(CODE)
        product = owners.pop() if len(owners) == 1 else APPS.get(match.group(1), "共用")
        code = CODE.get(product, "shared")
        found.append(Found(f"page:{code}:{page}", "page", product, "desk", list(ENDS),
                           _page_files(repo, page, None, impact) or [path], f"页面 /desk/{page}（不在侧栏）"))
    for app, product in APPS.items():
        for path in repo.glob(f"apps/{app}/**/report/*/*.json"):
            name = path.rsplit("/", 2)[-2]
            if path.endswith(f"/{name}/{name}.json"):
                files = [p for p in repo.files if p.startswith(path.rsplit("/", 1)[0] + "/") and not is_test(p)]
                found.append(Found(f"report:{CODE[product]}:{name}", "report", product, "desk", list(ENDS),
                                   sorted(files), f"报表 {name}"))
    return found


LINE_FILES = {
    "ERP": ["apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_*.py",
            "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/handlers.py",
            "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/intake.py"],
    "Cowork": ["apps/pearnly_cowork/pearnly_cowork/line/*.py"],
    # DMS 整体是第二期（SCAN_PRODUCTS）；先扫 11-26 新加的「报表查询 → 库存停放报表」（主会话：LINE 入口要有地图行，真机记录必备）
    "DMS": ["apps/pearnly_dms/pearnly_dms/query/stock_flow.py",
            "apps/pearnly_dms/pearnly_dms/menu/manual.py"],  # 第 6 项「使用手册」（12-01 三个产品统一）
}
MESSAGE_TYPES = ("text", "image", "file", "video", "audio", "sticker", "location")


POSTBACK_KEYS = ("a", "action")
# 处理器里的分发事件不单列：postback / message 由各个按钮与消息类型的行代表
DISPATCH_EVENTS = {"postback", "message"}


def _postback_action(value: str) -> str:
    """postback 数据里的动作键：`a=mode:purchase` → mode，`a=erp&s=cancel` → erp，`action=cowork_erp_start` → cowork_erp_start。"""
    key, _, rest = value.partition("=")
    return re.split(r"[&:%]", rest, 1)[0] if key in POSTBACK_KEYS else ""


def discover_line(repo: Repo) -> list[Found]:
    found = {}

    def add(anchor, kind, product, path, where, ends=("mobile",)):
        item = found.setdefault(anchor, Found(anchor, kind, product, "line", list(ends), [], where))
        if path not in item.files:
            item.files.append(path)

    for product, patterns in LINE_FILES.items():
        code = LINE_CODE[product]
        paths = sorted({p for pattern in patterns for p in repo.glob(pattern) if not is_test(p)})
        for path in paths:
            tree = repo.tree(path)
            consts = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign)
                      for t in n.targets if isinstance(t, ast.Name)
                      and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)}
            functions = _assigned(tree, "FUNCTIONS")
            if functions is not None and path.endswith("menu.py"):
                for name in ast.literal_eval(functions):
                    add(f"line:{code}:menu:{name}", "line-menu", product, path, f"LINE 富菜单「{name}」格")
            if isinstance(consts.get("MANUAL"), str) and path.endswith(("menu.py", "manual.py")):
                # 「使用手册」格人人都有、不在权限格 FUNCTIONS 里；三个产品同一套（共用 line_ui.tutorials，12-01）
                add(f"line:{code}:menu:{consts['MANUAL']}", "line-menu", product, path, "LINE 富菜单「使用手册」格")
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                        and node.value.startswith(tuple(k + "=" for k in POSTBACK_KEYS)):
                    action = _postback_action(node.value)
                    if action:
                        add(f"line:{code}:postback:{action}", "line-postback", product, path,
                            f"LINE 按钮（postback {action}）")
                elif isinstance(node, ast.Dict):
                    for key, value in zip(node.keys, node.values):
                        if isinstance(key, ast.Constant) and key.value in POSTBACK_KEYS and isinstance(value, ast.Constant) \
                                and isinstance(value.value, str):
                            add(f"line:{code}:postback:{value.value}", "line-postback", product, path,
                                f"LINE 按钮（postback {value.value}）")
                elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "entry_url" \
                        and node.args and not path.endswith("menu.py"):  # 富菜单格打开的网页由菜单格那一行代表
                    route = _route(node.args[0], consts)
                    if route:
                        add(f"line:{code}:link:{route}", "line-link", product, path, f"LINE 里打开网页 {route}")
                elif isinstance(node, ast.Compare) and len(node.comparators) == 1:
                    left, right = node.left, node.comparators[0]
                    if isinstance(left, ast.Name) and left.id == "etype" and isinstance(right, ast.Constant) \
                            and right.value not in DISPATCH_EVENTS:
                        add(f"line:{code}:event:{right.value}", "line-event", product, path, f"LINE 事件 {right.value}")
                    elif _is_message_type(left):
                        values = [right] if isinstance(right, ast.Constant) else \
                            list(right.elts) if isinstance(right, (ast.Tuple, ast.List, ast.Set)) else []
                        for value in values:
                            if isinstance(value, ast.Constant) and value.value in MESSAGE_TYPES:
                                add(f"line:{code}:message:{value.value}", "line-message", product, path,
                                    f"LINE 里发{value.value}")
        if product not in APPS.values():  # DMS 其余页面随第二期登记；LINE 里打开的先登记（12-22）
            for path in repo.glob("apps/pearnly_dms/pearnly_dms/www/liff/*.html"):
                route = "/" + path.split("/www/", 1)[1][:-len(".html")]
                add(f"liff:{code}:{route}", "liff-page", product, path, f"LINE 里的网页 {route}")
            continue
        for path in repo.glob(f"apps/{_app_of(product)}/{_app_of(product)}/www/**/*.html"):
            route = "/" + path.split("/www/", 1)[1][:-len(".html")]
            add(f"liff:{code}:{route}", "liff-page", product, path, f"LINE 里的网页 {route}")
    return list(found.values())


def _app_of(product: str) -> str:
    return next(app for app, name in APPS.items() if name == product)


def _is_message_type(node) -> bool:
    """`message.get("type")` 或 `media_type`。"""
    if isinstance(node, ast.Name):
        return node.id == "media_type"
    return isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "get" and node.args \
        and isinstance(node.args[0], ast.Constant) and node.args[0].value == "type"


def _route(node, consts) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id, "")
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(str(value.value))
            else:
                inner = value.value
                parts.append("{" + (inner.id if isinstance(inner, ast.Name) else "x") + "}")
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _route(node.left, consts), _route(node.right, consts)
        return (left or "") + (right or "{x}") if left else ""
    return ""


def _tool_names(repo: Repo, path: str, variable: str) -> list[str]:
    node = _assigned(repo.tree(path), variable)
    if node is None:
        return []
    names = []
    for item in getattr(node, "elts", []):
        if isinstance(item, ast.Dict):
            for key, value in zip(item.keys, item.values):
                if isinstance(key, ast.Constant) and key.value == "name" and isinstance(value, ast.Constant):
                    names.append(value.value)
    return names


CORE_TOOLS = ("apps/pearnly_core/pearnly_core/assistant/tools.py", "CORE_TOOLS")
CC_VIEWS = "frontend/assistant/src/lib/nav.ts"
CC_SHELL = "frontend/assistant/src/assistant.tsx"
CC_OPERATOR = "frontend/assistant/src/components/operator/"


def discover_cc(repo: Repo) -> list[Found]:
    found = []
    for app, product in APPS.items():
        code = CODE[product]
        declared = [(CORE_TOOLS[0], CORE_TOOLS[1])]
        for dotted in hooks_value(repo, app, "pearnly_assistant_tools") or []:
            module, variable = dotted.rsplit(".", 1)
            path = _module_file(repo, module)
            if path:
                declared.append((path, variable))
        for path, variable in declared:
            for name in _tool_names(repo, path, variable):
                channel = "cc-operator" if name.startswith("express_operator") else "cc-chat"
                found.append(Found(f"tool:{code}:{name}", "cc-tool", product, channel, list(ENDS), [path],
                                   f"CC 工具 {name}"))
        for key, dotted in (hooks_value(repo, app, "pearnly_express_operator") or {}).items():
            path = _module_file(repo, dotted.rsplit(".", 1)[0])
            found.append(Found(f"operator:{code}:{key}", "cc-operator-hook", product, "cc-operator", ["desktop"],
                               [path] if path else [f"apps/{app}/{app}/hooks.py"], f"代录 {key}"))
        if CC_VIEWS in repo.present:
            match = re.search(r"export type View\s*=\s*([^;]+);", repo.text(CC_VIEWS))
            operator_files = sorted(p for p in repo.files if p.startswith(CC_OPERATOR) and p.endswith((".ts", ".tsx"))
                                    and ".test." not in p)
            for view in re.findall(r'"(\w+)"', match.group(1) if match else ""):
                channel = "cc-operator" if view == "operator" else "cc-chat"
                # 代录视图的页面在 components/operator/ 里（调共用层 express_operator 接口的就是它们）
                files = [CC_SHELL, CC_VIEWS] + (operator_files if view == "operator" else [])
                found.append(Found(f"ccview:{code}:{view}", "cc-view", product, channel, list(ENDS), files, f"CC 视图 {view}"))
    return found


CC_SOURCE = "frontend/assistant/src/"
MAP_NOTE = re.compile(r"//\s*map:\s*(.+?)\s*$")
NAVIGATION = re.compile(r"window\.open\(|location\.(?:assign|replace)\(|location\.href\s*=(?!=)")


def discover_cc_actions(repo: Repo) -> list[Found]:
    """CC 外壳动作：代码里 `// map: <动作>[@<产品>] …` 注释（同一份前端两个产品都用，`@cowork` 表示只有 Cowork）。
    格式：注释写在实现这个动作的函数 / 组件上一行，一行可写几个动作（空格分开）；动作名用小写加连字符，对应地图行
    `ccaction:<erp|cowork>:<动作名>`。改界面时同一提交维护：删界面 → 删注释、删两个产品的行与基线条目；改名 → 改注释与行的 anchor。
    另外每一处页面跳转（window.open / location.assign / replace / href =）都要在同一行或上两行带 `// map:`；
    没带的生成 `ccnav:<文件>:<那一行>` 锚点，要么加注释，要么在 not_entries.toml 写为什么不是入口（安装引导、会话过期回跳等）。"""
    found = {}
    for path in repo.files:
        if not path.startswith(CC_SOURCE) or not path.endswith((".ts", ".tsx")) or ".test." in path:
            continue
        lines = repo.text(path).splitlines()
        for number, line in enumerate(lines):
            note = MAP_NOTE.search(line)
            if note:
                for token in note.group(1).split():
                    name, _, only = token.partition("@")
                    for product, code in CODE.items():
                        if only and only != code:
                            continue
                        anchor = f"ccaction:{code}:{name}"
                        item = found.setdefault(anchor, Found(anchor, "cc-action", product, "cc-chat", list(ENDS), [], f"CC 外壳动作 {name}"))
                        if path not in item.files:
                            item.files.append(path)
            if NAVIGATION.search(line) and not line.lstrip().startswith("//") \
                    and not any(MAP_NOTE.search(lines[i]) for i in range(max(0, number - 2), number + 1)):
                anchor = f"ccnav:{path[len(CC_SOURCE):]}:{line.strip()[:100]}"
                found.setdefault(anchor, Found(anchor, "cc-nav", "共用", "cc-chat", list(ENDS), [path], f"CC 页面跳转（{path[len(CC_SOURCE):]}）"))
    return list(found.values())


SCAN_PARTS = ("desk-scan-core", "erp-scan-dialog")
SCAN_PRODUCTS = {"ERP", "Cowork", "共用"}   # DMS 第二期


def discover_scan(repo: Repo) -> list[Found]:
    """相机 / 扫码入口逐个成行（11-04 事故回放待补项 E）：取共用件登记表里扫码两个共用件的入口——那张表的调用方由
    check-impact.py 按代码核，新加扫码入口不登记就过不了那道闸。扫码枪是电脑，其余是手机相机。"""
    if "scripts/impact/shared-parts.toml" not in repo.present:
        return []
    data = tomllib.loads(repo.text("scripts/impact/shared-parts.toml"))
    entries = {entry["id"]: entry for entry in data.get("entry", [])}
    wanted = [entry_id for part in data.get("part", []) if part["id"] in SCAN_PARTS for entry_id in part["entries"]]
    found = []
    for entry_id in dict.fromkeys(wanted):
        entry = entries.get(entry_id)
        if not entry or entry["product"] not in SCAN_PRODUCTS:
            continue
        # 扫码枪与上传框「拍照」是电脑（手机上「拍照」调手机自己的相机应用），其余是手机相机
        ends = ["desktop"] if "scanner-gun" in entry_id or entry_id == "shared.upload.take-photo" else ["mobile"]
        channel = "line" if ".line." in entry_id else "desk"
        found.append(Found(f"scan:{entry_id}", "scan", entry["product"], channel, ends, list(entry["files"]),
                           f"{entry['where']}：{entry['steps']}"))
    return found


def discover(repo: Repo | None = None) -> dict[str, Found]:
    repo = repo or Repo()
    result = {}
    for item in discover_desk(repo) + discover_line(repo) + discover_cc(repo) + discover_cc_actions(repo) + discover_scan(repo):
        result.setdefault(item.anchor, item)
    return result


# ---------------------------------------------------------------- site_config 键

CONFIG_SCAN = ("apps/pearnly_core/**/*.py", "apps/pearnly_erp_portal/**/*.py", "apps/pearnly_cowork/**/*.py")


def discover_config(repo: Repo | None = None) -> tuple[dict, dict]:
    """站点配置里读到的键 {键: [文件…]} 与按前缀拼出来读的整族 {前缀: [文件…]}。"""
    repo = repo or Repo()
    keys, families = {}, {}
    for path in sorted({p for pattern in CONFIG_SCAN for p in repo.glob(pattern) if not is_test(p)}):
        text = repo.text(path)
        if "conf" not in text and "site_config" not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        consts = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign) for t in n.targets
                  if isinstance(t, ast.Name) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)}

        def note(arg):
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                keys.setdefault(arg.value, []).append(path)
            elif isinstance(arg, ast.Name) and arg.id in consts:
                keys.setdefault(consts[arg.id], []).append(path)
            elif isinstance(arg, ast.JoinedStr) and arg.values and isinstance(arg.values[0], ast.Constant):
                families.setdefault(arg.values[0].value, []).append(path)

        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args:
                func = node.func
                name = getattr(func, "attr", getattr(func, "id", ""))
                owner = getattr(func, "value", None)
                if name == "get" and _is_conf(owner):
                    note(node.args[0])
                elif name == "update_site_config":
                    note(node.args[0])
            elif isinstance(node, ast.Subscript) and _is_conf(node.value):
                note(node.slice)
            elif isinstance(node, ast.Attribute) and _is_conf(node.value) and node.attr.startswith("pearnly_"):
                keys.setdefault(node.attr, []).append(path)
    keys = {k: sorted(set(v)) for k, v in keys.items() if k.startswith("pearnly_") or k in ("maintenance_mode", "host_name")}
    return keys, {k: sorted(set(v)) for k, v in families.items() if k.startswith("pearnly_")}


def _is_conf(node) -> bool:
    """`frappe.conf`、`frappe.local.conf`、`conf`、`frappe.get_site_config()`。"""
    if isinstance(node, ast.Attribute) and node.attr == "conf":
        return True
    if isinstance(node, ast.Name) and node.id == "conf":
        return True
    return isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "get_site_config"


# ---------------------------------------------------------------- 地图文件

@dataclass
class Row:
    id: str
    product: str
    channel: str
    ends: list
    kind: str
    anchor: str
    where: str
    products: list = field(default_factory=list)
    parts: list = field(default_factory=list)
    config: list = field(default_factory=list)
    tests: list = field(default_factory=list)
    device: str = ""
    device_only: str = ""
    must_verify: bool = False
    probe: dict = field(default_factory=dict)
    group: str = ""
    na: dict = field(default_factory=dict)
    incidents: list = field(default_factory=list)
    note: str = ""
    # CC 覆盖（ADR-027 标准一）：网页动作行对上的 CC 工具名，或不适用的原因（两个都没写 = 缺，`check-product-map.py` 按 cc_baseline 拦）
    cc: list = field(default_factory=list)
    cc_na: str = ""
    source: str = ""


@dataclass
class Map:
    rows: dict
    not_entries: dict           # 锚点 → 原因
    config: dict                # 键或前缀族 → {class, note, ...}
    baseline: list              # "<行 id>@<端>"
    errors: list
    kinds: dict = field(default_factory=dict)   # not_entries 里接口的分诊（dynamic / compat / internal / delete）
    ext: dict = field(default_factory=dict)     # 站外设置引用 → {class, check, reads, where}


def load(directory=MAP_DIR) -> Map:
    directory = Path(directory)
    rows, errors = {}, []
    anchors = {}
    for path in sorted(directory.glob("*.toml")):
        if path.name in ("not_entries.toml", "config.toml"):
            continue
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        for raw in data.get("row", []):
            unknown = set(raw) - ROW_FIELDS
            if unknown:
                errors.append(f"{path.name}：行 {raw.get('id')!r} 有不认识的字段 {sorted(unknown)}")
                continue
            try:
                row = Row(**raw, source=path.name)
            except TypeError as error:
                errors.append(f"{path.name}：行 {raw.get('id')!r} 格式不对：{error}")
                continue
            if row.id in rows:
                errors.append(f"行 id 重复：{row.id}（{rows[row.id].source}、{path.name}）")
            if row.anchor in anchors:
                errors.append(f"锚点重复：{row.anchor}（行 {anchors[row.anchor]}、{row.id}）")
            rows[row.id] = row
            anchors[row.anchor] = row.id
    not_entries, config, kinds, ext = {}, {}, {}, {}
    if (directory / "not_entries.toml").exists():
        for raw in tomllib.loads((directory / "not_entries.toml").read_text(encoding="utf-8")).get("anchor", []):
            if not str(raw.get("reason") or "").strip():
                errors.append(f"not_entries.toml：{raw.get('anchor')} 没写原因")
            if str(raw.get("anchor", "")).startswith("endpoint:") and raw.get("kind") not in ENDPOINT_KINDS:
                errors.append(f"not_entries.toml：{raw.get('anchor')} 的 kind 只能是 {sorted(ENDPOINT_KINDS)}")
            not_entries[raw.get("anchor")] = raw.get("reason", "")
            if raw.get("kind"):
                kinds[raw.get("anchor")] = raw["kind"]
    if (directory / "config.toml").exists():
        data = tomllib.loads((directory / "config.toml").read_text(encoding="utf-8"))
        for name, spec in {**data.get("key", {}), **{k + "*": v for k, v in data.get("family", {}).items()}}.items():
            if spec.get("class") not in CONFIG_CLASSES:
                errors.append(f"config.toml：{name} 的 class 只能是 {sorted(CONFIG_CLASSES)}")
            if spec.get("class") == "shape":
                try:
                    re.compile(spec.get("pattern") or "")
                except re.error as error:
                    errors.append(f"config.toml：{name} 的 pattern 不是正则：{error}")
                if not spec.get("pattern"):
                    errors.append(f"config.toml：{name} 是 shape，要写 pattern（部署前对比按它判）")
            config[name] = spec
        for name, spec in data.get("ext", {}).items():
            if not CONFIG_REF.match(name) or name.startswith("site:"):
                errors.append(f"config.toml：[ext] 的 {name!r} 要写成 liff: / line: / kc: / ext: / dns: / tls: 开头的引用")
            if spec.get("class") not in EXT_CLASSES:
                errors.append(f"config.toml：[ext] {name} 的 class 只能是 {sorted(EXT_CLASSES)}")
            if spec.get("where") not in EXT_WHERE:
                errors.append(f"config.toml：[ext] {name} 的 where 只能是 {sorted(EXT_WHERE)}（在生产机上读还是本机读）")
            if not str(spec.get("check") or "").strip() or not str(spec.get("reads") or "").strip():
                errors.append(f"config.toml：[ext] {name} 要写 check（核什么、按什么拦）与 reads（怎么只读地取到）")
            ext[name] = spec
    baseline = []
    if (directory / "untested_baseline.txt").exists():
        baseline = [line.strip() for line in (directory / "untested_baseline.txt").read_text(encoding="utf-8").splitlines()
                    if line.strip() and not line.startswith("#")]
    return Map(rows, not_entries, config, baseline, errors, kinds, ext)


def test_sources(root=ROOT):
    """引用得到的测试：流程登记表 {id: 流程}、shared-parts 入口 {id: 入口}。"""
    flows = {f["id"]: f for f in tomllib.loads((Path(root) / "tests/flows/registry.toml").read_text(encoding="utf-8"))["flow"]}
    impact = {e["id"]: e for e in tomllib.loads((Path(root) / "scripts/impact/shared-parts.toml").read_text(encoding="utf-8"))["entry"]}
    parts = {p["id"] for p in tomllib.loads((Path(root) / "scripts/impact/shared-parts.toml").read_text(encoding="utf-8"))["part"]}
    return flows, impact, parts


_E2E_CACHE: dict = {}


def e2e_scenarios(path=E2E) -> dict:
    """登录后端到端场景 {id: 场景}。场景写了 `since`（第一次在测试租户上真实跑通过的日期与提交）才能被地图行引用、才算绿。"""
    path = Path(path)
    if not path.exists():
        return {}
    return {s["id"]: s for s in tomllib.loads(path.read_text(encoding="utf-8")).get("scenario", [])}


def _e2e(e2e):
    if e2e is not None:
        return e2e
    if "default" not in _E2E_CACHE:
        _E2E_CACHE["default"] = e2e_scenarios()
    return _E2E_CACHE["default"]


def validate_e2e(scenarios: dict, path=E2E) -> list[str]:
    errors = []
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8")).get("scenario", []) if Path(path).exists() else []
    if len(raw) != len(scenarios):
        errors.append("tests/e2e/registry.toml：场景 id 重复")
    for scenario in scenarios.values():
        where = f"tests/e2e/registry.toml：场景 {scenario.get('id')}"
        unknown = set(scenario) - E2E_FIELDS
        if unknown:
            errors.append(f"{where} 有不认识的字段 {sorted(unknown)}")
        if scenario.get("product") not in CODE:
            errors.append(f"{where} 的 product 只能是 {sorted(CODE)}")
        if not scenario.get("runs") or set(scenario["runs"]) - set(E2E_RUNS):
            errors.append(f"{where} 的 runs 只能是 {sorted(E2E_RUNS)} 的非空子集")
        if not str(scenario.get("where") or "").strip() or not scenario.get("asserts"):
            errors.append(f"{where} 要写 where（怎么走）与 asserts（断言的业务结果）")
        since = str(scenario.get("since") or "")
        if since and not re.fullmatch(r"\d{4}-\d{2}-\d{2} [0-9a-f]{7,40}", since):
            errors.append(f"{where} 的 since 写成「日期 提交」，如 2026-11-05 56c1807ed")
    return errors


def validate(product_map: Map, repo: Repo, flows: dict, impact: dict, parts: set) -> list[str]:
    """地图行自身：取值、引用（流程 / 入口 / 共用件 / 单测文件与名字）、真机行与上线必验的要求。锚点与代码是否对上由闸门判。"""
    errors = []
    for row in product_map.rows.values():
        where = f"行 {row.id}（{row.source}）"
        if row.product not in PRODUCTS:
            errors.append(f"{where}：product 只能是 {sorted(PRODUCTS)}")
        if row.channel not in CHANNELS:
            errors.append(f"{where}：channel 只能是 {sorted(CHANNELS)}")
        if row.kind not in KINDS:
            errors.append(f"{where}：kind 只能是 {sorted(KINDS)}")
        if not row.ends or set(row.ends) - set(ENDS):
            errors.append(f"{where}：ends 只能是 {list(ENDS)} 的非空子集")
        if not row.where.strip():
            errors.append(f"{where}：where 要写人话的位置")
        for part in row.parts:
            if part not in parts:
                errors.append(f"{where}：共用件 {part} 不在 shared-parts.toml")
        for ref in row.config:
            if not CONFIG_REF.match(ref):
                errors.append(f"{where}：配置依赖 {ref!r} 要写成 site: / liff: / line: / feature: / kc: / ext: / dns: / tls: 开头")
        for ref in row.tests:
            problem = _test_ref_problem(ref, repo, flows, impact)
            if problem:
                errors.append(f"{where}：测试 {ref!r} {problem}")
        if row.device_only and not row.device.strip():
            errors.append(f"{where}：标了只能真机（device_only）就要写 device（步骤与预期）")
        if row.device and not row.device_only:
            errors.append(f"{where}：真机清单只对只能真机的行有效——写 device_only（不能自动化的理由），或改成自动测试")
        if row.probe and row.probe.get("type") not in PROBES:
            errors.append(f"{where}：probe.type 只能是 {sorted(PROBES)}")
    return errors


def _test_ref_problem(ref: str, repo: Repo, flows: dict, impact: dict, e2e: dict | None = None) -> str:
    kind, _, value = ref.partition(":")
    if kind == "flow":
        flow_id, _, end = value.partition("@")
        if flow_id not in flows:
            return "引用的流程不在 tests/flows/registry.toml"
        if end and end not in FLOW_VIEWPORTS:
            return "端只能写 @desktop / @mobile"
        if end and end not in flows[flow_id].get("viewports", []):
            return f"这条流程不跑 {end}"
        return ""
    if kind == "impact":
        return "" if value in impact else "引用的入口不在 shared-parts.toml"
    if kind == "unit":
        path, _, name = value.partition("::")
        if path not in repo.present:
            return "测试文件不存在"
        if name and not re.search(r"\b" + re.escape(name) + r"\b", repo.text(path)):
            return f"测试文件里找不到 {name}"
        return ""
    if kind == "e2e":
        scenario_id, _, end = value.partition("@")
        scenario = _e2e(e2e).get(scenario_id)
        if scenario is None:
            return "引用的场景不在 tests/e2e/registry.toml"
        if not scenario.get("since"):
            return "这个场景还没在测试租户上真实跑通过（registry 里没有 since），先不能引用"
        if end and end not in {E2E_RUNS[r] for r in scenario.get("runs", []) if r in E2E_RUNS}:
            return f"这个场景不跑 {end}"
        return ""
    return "只能是 flow: / impact: / unit: / e2e: 开头"


GREEN, YELLOW, DEVICE, RED = "绿", "黄", "真机", "红"


def status(row: Row, flows: dict, impact: dict, e2e: dict | None = None) -> dict:
    """每端的测试强度：绿 = 有业务断言（流程、单测、离线入口、读码 / 消息等业务探针、跑通过的登录后 e2e）；
    真机 = 标了只能真机、有真机清单；黄 = 只有打开冒烟 / 人工清单；红 = 都没有。只有绿和真机算有测试（主会话 11-04）。"""
    result = {end: RED for end in row.ends}

    def raise_to(end, level):
        order = (RED, YELLOW, DEVICE, GREEN)
        if end in result and order.index(level) > order.index(result[end]):
            result[end] = level

    for ref in row.tests:
        kind, _, value = ref.partition(":")
        if kind == "flow" and value.partition("@")[0] in flows:
            flow_id, _, only = value.partition("@")
            for end in flows[flow_id].get("viewports", []):
                if not only or end == only:
                    raise_to(end, GREEN)
        elif kind == "unit":
            for end in row.ends:
                raise_to(end, GREEN)
        elif kind == "e2e":
            scenario_id, _, only = value.partition("@")
            scenario = _e2e(e2e).get(scenario_id)
            if scenario and scenario.get("since"):
                for end in {E2E_RUNS[r] for r in scenario.get("runs", []) if r in E2E_RUNS}:
                    if not only or end == only:
                        raise_to(end, GREEN)
        elif kind == "impact" and value in impact:
            entry = impact[value]
            level = GREEN if entry["check"] == "offline" or (entry["check"] == "auto" and entry.get("smoke") != "page") \
                else YELLOW
            for end in row.ends:
                raise_to(end, level)
    if row.device_only and row.device:
        for end in row.ends:
            raise_to(end, DEVICE)
    return result


def tested(level: str) -> bool:
    return level in (GREEN, DEVICE)


# ---------------------------------------------------------------- 白名单接口（D 块）

ENDPOINT_APPS = ("pearnly_core", "pearnly_erp_portal", "pearnly_cowork")
WHITELIST = re.compile(r"^[ \t]*@frappe\.whitelist\b[^\n]*\n(?:[ \t]*@[^\n]*\n)*[ \t]*(?:async[ \t]+)?def[ \t]+(\w+)", re.M)
DOTTED = re.compile(r"\bpearnly_[a-z_]+(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
# 括号里可以换行，没有括号的到行尾为止：以前不管有没有括号都往下一行吞，连着几行导入只认得到隔一行的（12-24）
FROM_IMPORT = re.compile(r"^[ \t]*from[ \t]+(pearnly_[\w.]+)[ \t]+import[ \t]+(?:\(([^)]*)\)|([^\n(#\\]+))", re.M)
CALLER_SUFFIXES = (".py", ".js", ".html", ".ts", ".tsx", ".vue", ".json", ".sh", ".ftl", ".conf", ".yml", ".yaml")
# 调用方可能在：产品代码、前端单页、CC 桌面版、站外配置（Keycloak 主题、nginx）、开户与部署脚本。
# 流程用例、冒烟、回归与 sample 验证脚本是测试，不算调用方
CALLER_ROOTS = ("apps/", "frontend/", "companion/src/", "infrastructure/", "scripts/production/")
API_WORD = re.compile(r"\bapi_[A-Za-z0-9_]+")
QUOTED = re.compile(r"[\"'`]([A-Za-z_][A-Za-z0-9_]*)[\"'`]")
CALLER_SKIP = ("/node_modules/", "/public/assistant/", "/public/pearnly-app/", "/vendor/", "/dist/", ".min.js")


@dataclass
class Endpoint:
    dotted: str
    file: str
    callers: list = field(default_factory=list)


def module_of(path: str) -> str:
    """`apps/pearnly_x/pearnly_x/a/b.py` → `pearnly_x.a.b`。"""
    return path[len("apps/"):].split("/", 1)[1][:-3].replace("/", ".").removesuffix(".__init__")


def caller_index(repo: Repo) -> tuple[dict, list]:
    """一次扫完：{点分名（含它的每一级前缀）: {提到它的文件…}}，以及参与的文件。测试、补丁、构建产物不算调用方。"""
    index, files = {}, []
    for path in repo.files:
        if not path.endswith(CALLER_SUFFIXES) or is_test(path) or any(s in path for s in CALLER_SKIP):
            continue
        if not path.startswith(CALLER_ROOTS):
            continue
        text = repo.text(path)
        files.append(path)   # 前端文件都要：方法名可能单独写在一个不带前缀的文件里
        if "pearnly_" not in text:
            continue
        names = set(DOTTED.findall(text))
        for module, several, one in FROM_IMPORT.findall(text):
            names.update(f"{module}.{name}" for name in re.split(r"[,\s]+", re.sub(r"#[^\n]*", "", several or one)) if name.isidentifier())
        for name in names:
            parts = name.split(".")
            for size in range(2, len(parts) + 1):
                index.setdefault(".".join(parts[:size]), set()).add(path)
    return index, files


def discover_endpoints(repo: Repo | None = None) -> dict[str, Endpoint]:
    """一期范围（共用层、ERP、Cowork）的白名单接口与它们的调用方（前端、Python、CC 桌面版；接口自己的文件不算）。"""
    repo = repo or Repo()
    index, files = caller_index(repo)
    front = [p for p in files if p.endswith((".js", ".html", ".ts", ".tsx", ".vue"))]
    quoted, scripts_in = {}, {}
    words = {}
    for p in front:
        text = repo.text(p)
        for found in QUOTED.findall(text):
            quoted.setdefault(found, set()).add(p)
        for found in set(API_WORD.findall(text)):
            words.setdefault(found, set()).add(p)
    for p in repo.files:
        if p.endswith(".js") and p.startswith("apps/"):
            scripts_in.setdefault(p.rsplit("/", 1)[0], []).append(p)
    endpoints = {}
    for path in repo.files:
        if not (path.endswith(".py") and path.startswith(tuple(f"apps/{a}/" for a in ENDPOINT_APPS))) or is_test(path):
            continue
        text = repo.text(path)
        if "frappe.whitelist" not in text:
            continue
        module = module_of(path)
        for name in WHITELIST.findall(text):
            dotted = f"{module}.{name}"
            word = re.compile(r"\b" + re.escape(name) + r"\b")
            callers = {p for p in index.get(dotted, set()) | index.get(module, set())
                       if p != path and (dotted in repo.text(p) or word.search(repo.text(p)))}
            # DocType 表单脚本 `frm.call("方法名")` 不带模块路径：同目录的 .js 提到这个名字也算
            callers |= {p for p in scripts_in.get(path.rsplit("/", 1)[0], ()) if word.search(repo.text(p))}
            # 前端把前缀和方法名分在两个文件（`u.api = "x.purchasing.api."` 与 `u.call("api_post_purchase")`）：同一个 App 的
            # 前端（共用层的接口看全部前端）里带引号写出这个方法名也算；宁可多认一个调用方，不把在用的接口当成没人调
            app = module.split(".")[0]
            # 带引号的方法名只在「同一目录里有文件写了这个接口的完整模块路径」时算：前缀常量和调用分在同目录两个文件
            # （ERP `u.api = "x.purchasing.api."` + `u.call("api_post_purchase")`、CC 代录 live-source.ts 的 API + "intake"）。
            # `status`、`intake` 这类通用短名在别处带引号出现不算（11-04 误判：product.js 的 EXPORT_API + "status"、
            # purchase-form.js 的 "intake" 被当成代录接口的调用方，挡了不相干的合入）
            dirs = {p.rsplit("/", 1)[0] for p in index.get(module, ())}
            callers |= {p for p in quoted.get(name, ()) if p.rsplit("/", 1)[0] in dirs}
            if name.startswith("api_"):
                # ERP 的 `api_` 名字够独特：同一 App 前端里作为单词出现（模板串 `${u.api}api_sales_export`）就算
                callers |= {p for p in words.get(name, ()) if app == "pearnly_core" or p.startswith(f"apps/{app}/")}
            stem, _, suffix = name.rpartition("_")
            if stem and suffix:
                # 前缀常量加后缀拼名：`STOCK = "x.inventory.api.api_stock_upload"` 与 `${method}_begin`
                joined = re.compile(r"(?:\}|[\"'`])_" + re.escape(suffix) + r"\b")
                callers |= {p for p in index.get(f"{module}.{stem}", ()) if p != path and joined.search(repo.text(p))}
            callers = sorted(callers)
            endpoints[dotted] = Endpoint(dotted, path, callers)
    return endpoints


# ---------------------------------------------------------------- 按函数算「改到它调用的接口」

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)


def _spans(source: str):
    """顶层语句的行范围：{函数名: (起, 止, 装饰器止)}，以及其余顶层语句（模块级、类、import）的范围。解析不了返回 None。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    functions, others = {}, []
    for node in tree.body:
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions[node.name] = (start, node.end_lineno, node.lineno - 1)
        else:
            others.append((start, node.end_lineno))
    return functions, others


def _touched(lines: set, source: str, spans) -> tuple[set, set, bool]:
    """这些行落在哪些函数（整体）、哪些函数的装饰器上，以及有没有落在函数外的实际代码上（空行与纯注释行不算）。"""
    functions, others = spans
    text = source.split("\n")
    names, decorators, outside = set(), set(), False
    for line in lines:
        hit = next((name for name, (start, end, _) in functions.items() if start <= line <= end), None)
        if hit:
            names.add(hit)
            if line <= functions[hit][2]:
                decorators.add(hit)
            continue
        if any(start <= line <= end for start, end in others):
            outside = True
            continue
        content = text[line - 1].strip() if 0 < line <= len(text) else ""
        if content and not content.startswith("#"):
            outside = True
    return names, decorators, outside


def function_changes(old: str | None, new: str | None, diff: str):
    """一个 .py 文件的改动 → 函数体有 diff 的顶层函数名（新增 / 删除 / 改动）。

    拿不准就返回 None（整个文件算改到，宁可多拦，主会话 11-05）：新建或删掉的文件、解析不了、改到模块级代码
    （import、常量、类、顶层语句）、改到一个前后都在的函数的装饰器。"""
    if old is None or new is None:
        return None
    old_spans, new_spans = _spans(old), _spans(new)
    if old_spans is None or new_spans is None:
        return None
    old_lines, new_lines = set(), set()
    for start, count, new_start, new_count in HUNK.findall(diff):
        start, count = int(start), int(count) if count != "" else 1
        new_start, new_count = int(new_start), int(new_count) if new_count != "" else 1
        old_lines |= set(range(start, start + count))
        new_lines |= set(range(new_start, new_start + new_count))
        if count == 0 and new_count == 0:
            return None
    names, decorators, outside = set(), set(), False
    for lines, source, spans in ((old_lines, old, old_spans), (new_lines, new, new_spans)):
        touched, decorated, beyond = _touched(lines, source, spans)
        names |= touched
        decorators |= decorated
        outside = outside or beyond
    kept = set(old_spans[0]) & set(new_spans[0])
    if outside or decorators & kept:
        return None
    return names


def changed_functions(root: Path, base: str, paths) -> dict:
    """{改到的 .py 文件: 函数名集合或 None（整个文件算）}，相对 `base`（分叉点）对比工作区（含未提交改动）。"""
    def git(*args):
        result = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=root, capture_output=True, text=True)
        return result.stdout if result.returncode == 0 else None

    out = {}
    for path in paths:
        if not path.endswith(".py"):
            continue
        old = git("show", f"{base}:{path}")
        new_file = root / path
        new = new_file.read_text(encoding="utf-8") if new_file.is_file() else None
        diff = git("diff", "-U0", base, "--", path)
        out[path] = None if diff is None else function_changes(old, new, diff)
    return out


def deleted_whitelisted(old: str | None, new: str | None) -> set:
    """这次删掉的白名单接口名（基线里有、工作区没了）：调用它的行照样算改到。"""
    if not old:
        return set()
    return set(WHITELIST.findall(old)) - set(WHITELIST.findall(new or ""))
