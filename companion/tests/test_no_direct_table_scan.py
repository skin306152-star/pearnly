"""关卡：companion 产品模块不许直接逐行迭代读取层打开的 Express 表——按值的来源判，不按变量名、不按写法。

dbf 库每读一条记录都 seek + read 一次，账套在网络盘上就是一次网络往返（12-06 主档逐行扫、12-10 退货播种逐行读 ARTRN、
12-11 small 回归 TEST70 ``for r in (按码 if x else t)`` 读 STMAS 578 次）。逐行读要走读取层：``S.live_rows`` / ``S.all_rows``
（整表一次读进内存）、``S.field_rows`` / ``S.block_rows``（4 MB 块读）、``S.range_rows``（行号区间先预取）。

两层（ADR-029「读取层」）：
1. 运行时（``dbf_schema._guarded``）：读取层打开的表对象本身带守卫，不管怎么写，只要产品模块直接迭代就记
   ``#direct-iteration`` 计量，``over_budget`` 判失败；conftest 每个用例结束断言没有新增（见 ``test_read_layer``）。
2. 静态（本文件）：用 AST 追踪「这个值可能是一张表」——``Table(...)`` 的返回值、返回表的帮手函数（跨模块传递）、被传进表的
  形参（按调用点传递）、赋值 / ``with … as`` / 海象、条件表达式任一支、``or`` / ``and`` 任一项、装表的容器取下标或迭代出来的元素、
  ``self.x`` 属性。凡在迭代位置（``for`` / 推导式 / ``yield from`` / ``*x`` / ``iter list tuple set sorted sum any all min max
  enumerate reversed zip map filter dict frozenset islice``）用到它、切片它、``range(len(它))`` 从 0 起按下标扫它，或对它调
  ``query`` / ``index`` / ``create_index``，都拦下。运行时只看跑到的路，静态看全部的路，两者互补。

白名单只认 ``dbf_schema.DIRECT_ITERATION_MODULES``（运行时同一份）。"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "companion"
sys.path.insert(0, str(SRC.parent))
from companion import dbf_schema as S  # noqa: E402

ITERATING_CALLS = {"iter", "list", "tuple", "set", "frozenset", "sorted", "sum", "any", "all", "min", "max", "enumerate",
                   "reversed", "zip", "map", "filter", "dict", "islice", "chain", "next"}
WRAPPERS = {"enumerate", "reversed", "islice", "iter", "zip", "chain", "filter", "map"}   # 包一层仍是逐行迭代表
SCAN_METHODS = {"query", "index", "create_index"}


def _func_name(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


class Flow:
    """全包一遍：返回表的函数、被传进表的 (函数, 形参)、每个作用域里可能是表的名字 / 装表的容器名、``self.x`` 属性。调用按真实
    解析认函数（同模块、``from .m import f``、``模块别名.f``、``self.方法``），解析不了的调用不传递（运行时守卫兜底）。
    反复传递到不再变化。"""

    def __init__(self, modules: dict):
        self.modules = modules                     # 相对路径 → ast.Module
        self.funcs = {}                            # fid=(相对路径, 限定名) → (FunctionDef, 所在类名)
        self.top = {rel: {} for rel in modules}    # 相对路径 → {函数名 / 类名.方法名: fid}
        for rel, tree in modules.items():
            self._collect(rel, tree, "", None)
        self.imports = {rel: self._imports(rel, tree) for rel, tree in modules.items()}
        self.returns_table, self.returns_tables, self.table_params, self.attrs = set(), set(), set(), set()
        self.local = {}                            # fid 或 相对路径 → (表名字集合, 容器名字集合)
        changed = True
        while changed:
            changed = False
            for rel, tree in modules.items():
                changed |= self._scan_scope(rel, tree, None)
            for fid in self.funcs:
                changed |= self._scan_scope(fid[0], self.funcs[fid][0], fid)

    def _collect(self, rel, node, prefix, cls):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fid = (rel, prefix + child.name)
                self.funcs[fid] = (child, cls)
                if prefix.count(".") <= 1:
                    self.top[rel].setdefault(prefix + child.name, fid)
                self._collect(rel, child, prefix + child.name + ".<locals>.", None)
            elif isinstance(child, ast.ClassDef):
                self._collect(rel, child, prefix + child.name + ".", child.name)

    def _module_rel(self, parts):
        for rel in ("/".join(parts) + ".py", "/".join(parts) + "/__init__.py"):
            if rel in self.modules:
                return rel
        return None

    def _imports(self, rel, tree) -> dict:
        package = rel.split("/")[:-1]
        out = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    base = package[:len(package) - (node.level - 1)] if node.level > 1 else list(package)
                elif (node.module or "").startswith("companion"):
                    base = []
                    node_module = node.module[len("companion"):].lstrip(".")
                    base += node_module.split(".") if node_module else []
                    for alias in node.names:
                        self._import_name(out, base, alias)
                    continue
                else:
                    continue
                base = base + (node.module.split(".") if node.module else [])
                for alias in node.names:
                    self._import_name(out, base, alias)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("companion.") and alias.asname:
                        target = self._module_rel(alias.name.split(".")[1:])
                        if target:
                            out[alias.asname] = ("module", target)
        return out

    def _import_name(self, out, base, alias):
        name = alias.asname or alias.name
        sub = self._module_rel(base + [alias.name])
        if sub:
            out[name] = ("module", sub)
            return
        owner = self._module_rel(base)
        if owner:
            out[name] = ("name", owner, alias.name)

    def _resolve(self, call, rel, cls):
        func = call.func
        if isinstance(func, ast.Name):
            if func.id in self.top[rel]:
                return self.top[rel][func.id]
            hit = self.imports[rel].get(func.id)
            if hit and hit[0] == "name":
                return self.top[hit[1]].get(hit[2])
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            if func.value.id in ("self", "cls") and cls:
                return self.top[rel].get(f"{cls}.{func.attr}")
            hit = self.imports[rel].get(func.value.id)
            if hit and hit[0] == "module":
                return self.top[hit[1]].get(func.attr)
        return None

    # ── 判断一个表达式「可能是表」/「可能是装表的容器」──
    def is_table(self, node, ctx) -> bool:
        rel, cls, (tables, boxes) = ctx
        if isinstance(node, ast.Name):
            return node.id in tables
        if isinstance(node, ast.Attribute):
            return self._attr_key(node, rel, cls) in self.attrs
        if isinstance(node, ast.Call):
            if _func_name(node.func) == "Table":
                return True
            if _func_name(node.func) in ("enter_context", "closing") and node.args:
                return self.is_table(node.args[0], ctx)
            return self._resolve(node, rel, cls) in self.returns_table
        if isinstance(node, ast.IfExp):
            return self.is_table(node.body, ctx) or self.is_table(node.orelse, ctx)
        if isinstance(node, ast.BoolOp):
            return any(self.is_table(v, ctx) for v in node.values)
        if isinstance(node, ast.NamedExpr):
            return self.is_table(node.value, ctx)
        if isinstance(node, ast.Subscript):
            return self.is_box(node.value, ctx) and not isinstance(node.slice, ast.Slice)
        if isinstance(node, ast.Starred):
            return self.is_table(node.value, ctx)
        return False

    def is_box(self, node, ctx) -> bool:
        rel, cls, (tables, boxes) = ctx
        if isinstance(node, ast.Name):
            return node.id in boxes
        if isinstance(node, ast.Attribute):
            return ("box",) + self._attr_key(node, rel, cls) in self.attrs
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return any(self.is_table(e, ctx) for e in node.elts)
        if isinstance(node, ast.Dict):
            return any(v is not None and self.is_table(v, ctx) for v in node.values)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self.is_table(node.elt, self._with_comp(node, ctx))
        if isinstance(node, ast.DictComp):
            return self.is_table(node.value, self._with_comp(node, ctx))
        if isinstance(node, ast.Call):
            name = _func_name(node.func)
            if isinstance(node.func, ast.Attribute) and name in ("values", "items", "copy", "get") :
                return self.is_box(node.func.value, ctx) and name != "get"
            if isinstance(node.func, ast.Name) and name in ("list", "tuple", "sorted", "reversed", "dict") and node.args:
                return self.is_box(node.args[0], ctx)
            return self._resolve(node, rel, cls) in self.returns_tables
        if isinstance(node, ast.IfExp):
            return self.is_box(node.body, ctx) or self.is_box(node.orelse, ctx)
        if isinstance(node, ast.BoolOp):
            return any(self.is_box(v, ctx) for v in node.values)
        return False

    def _with_comp(self, node, ctx):
        rel, cls, (tables, boxes) = ctx
        inner = (rel, cls, (set(tables), set(boxes)))
        for gen in node.generators:
            self._bind_iter_target(gen.target, gen.iter, inner)
        return inner

    def _bind_iter_target(self, target, source, ctx) -> None:
        """``for x in 容器`` / ``for k, x in 容器.items()``：取出来的元素是表。"""
        if self.is_box(source, ctx):
            ctx[2][0].update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))

    @staticmethod
    def _attr_key(node, rel, cls):
        if isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
            return (rel, cls, node.attr)
        return (rel, None, ast.unparse(node))

    # ── 在一个作用域里收集名字，并把表沿调用点传给被调函数的形参 ──
    def _scan_scope(self, rel, scope, fid) -> bool:
        cls = self.funcs[fid][1] if fid else None
        names = self.local.setdefault(fid or rel, (set(), set()))
        if fid:
            for arg in scope.args.args + scope.args.kwonlyargs + scope.args.posonlyargs:
                if (fid, arg.arg) in self.table_params:
                    names[0].add(arg.arg)
        ctx = (rel, cls, names)
        size = lambda: (len(names[0]), len(names[1]), len(self.returns_table), len(self.returns_tables),  # noqa: E731
                        len(self.table_params), len(self.attrs))
        before = size()
        for node in self._own_nodes(scope):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if self.is_table(node.value, ctx):
                        self._bind(target, ctx, box=False)
                    elif self.is_box(node.value, ctx):
                        self._bind(target, ctx, box=True)
                    elif isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                        for t, v in zip(target.elts, node.value.elts):
                            if self.is_table(v, ctx):
                                self._bind(t, ctx, box=False)
                    if isinstance(target, ast.Subscript) and self.is_table(node.value, ctx):
                        self._bind(target.value, ctx, box=True)
            elif isinstance(node, ast.NamedExpr) and self.is_table(node.value, ctx):
                names[0].add(node.target.id)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None and self.is_table(item.context_expr, ctx):
                        self._bind(item.optional_vars, ctx, box=False)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                self._bind_iter_target(node.target, node.iter, ctx)
            elif isinstance(node, ast.Return) and fid and node.value is not None:
                if self.is_table(node.value, ctx):
                    self.returns_table.add(fid)
                elif self.is_box(node.value, ctx):
                    self.returns_tables.add(fid)
            elif isinstance(node, ast.Yield) and fid and node.value is not None and self.is_table(node.value, ctx):
                self.returns_table.add(fid)   # contextmanager 帮手：with helper() as t
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute) and node.func.attr in ("append", "add", "setdefault", "extend") \
                        and any(self.is_table(a, ctx) or self.is_box(a, ctx) for a in node.args):
                    self._bind(node.func.value, ctx, box=True)
                self._pass_to_params(node, ctx)
        return before != size()

    def _bind(self, target, ctx, *, box: bool) -> None:
        rel, cls, (tables, boxes) = ctx
        if isinstance(target, ast.Name):
            (boxes if box else tables).add(target.id)
        elif isinstance(target, ast.Attribute):
            key = self._attr_key(target, rel, cls)
            self.attrs.add(("box",) + key if box else key)
        elif isinstance(target, ast.Starred):
            self._bind(target.value, ctx, box=box)

    def _pass_to_params(self, call, ctx) -> None:
        rel, cls, _ = ctx
        fid = self._resolve(call, rel, cls)
        if fid is None:
            return
        fn = self.funcs[fid][0]
        params = [a.arg for a in fn.args.posonlyargs + fn.args.args]
        if params and params[0] in ("self", "cls") and self.funcs[fid][1]:
            params = params[1:]
        for index, arg in enumerate(call.args):
            if index < len(params) and self.is_table(arg, ctx):
                self.table_params.add((fid, params[index]))
        for kw in call.keywords:
            if kw.arg and self.is_table(kw.value, ctx):
                self.table_params.add((fid, kw.arg))

    @staticmethod
    def _own_nodes(scope):
        """作用域自己的节点（不进嵌套函数 / 类；推导式、lambda 算在里面）。"""
        stack = list(ast.iter_child_nodes(scope))
        while stack:
            node = stack.pop()
            yield node
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                stack.extend(ast.iter_child_nodes(node))

    # ── 找违规 ──
    def violations(self, rel) -> list:
        hits = []
        scopes = [(None, self.modules[rel])] + [(fid, node) for fid, (node, _c) in self.funcs.items() if fid[0] == rel]
        for fid, scope in scopes:
            ctx = (rel, self.funcs[fid][1] if fid else None, self.local.get(fid or rel, (set(), set())))
            for node in self._own_nodes(scope):
                inner = self._with_comp(node, ctx) if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp,
                                                                         ast.DictComp)) else ctx
                for where, expr in self._iterated(node, inner):
                    if self._iterates_table(expr, inner):
                        hits.append((expr.lineno, where))
        return sorted(set(hits))

    def refetches(self, rel) -> list:
        """循环 / 推导式里按同一个下标反复取表的同一行（``{n: t[0][n] for n in t.field_names}``、``for f in names: t[0].X``）：
        dbf 每次 ``t[i]`` 都从盘上重读这一行，网络盘上就是一次往返（12-11 BIGA：补齐读 ISINFO 约 500 栏 = 498 次）。下标用到循环变量的
        （``t[i]`` 逐行取）不算——那归直接迭代 / 计量管。白名单模块也查（白名单只豁免迭代）。"""
        hits = []
        scopes = [(None, self.modules[rel])] + [(fid, node) for fid, (node, _c) in self.funcs.items() if fid[0] == rel]
        for fid, scope in scopes:
            ctx = (rel, self.funcs[fid][1] if fid else None, self.local.get(fid or rel, (set(), set())))
            for node in self._own_nodes(scope):
                if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
                    inner = self._with_comp(node, ctx)
                    bodies = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
                    targets = {n.id for gen in node.generators for n in ast.walk(gen.target) if isinstance(n, ast.Name)}
                elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                    inner, bodies = ctx, node.body
                    targets = {n.id for n in ast.walk(node.target) if isinstance(n, ast.Name)} if not isinstance(node, ast.While) else set()
                else:
                    continue
                for body in bodies:
                    for sub in ast.walk(body):
                        row = sub.value if isinstance(sub, (ast.Subscript, ast.Attribute)) else None
                        if not (isinstance(row, ast.Subscript) and not isinstance(row.slice, ast.Slice)
                                and self.is_table(row.value, inner)):
                            continue
                        used = {n.id for n in ast.walk(row.slice) if isinstance(n, ast.Name)}
                        if not used & targets:
                            hits.append((sub.lineno, "循环里反复按下标取同一行"))
        return sorted(set(hits))

    def _iterated(self, node, ctx):
        if isinstance(node, (ast.For, ast.AsyncFor)):
            yield "for", node.iter
            yield from self._range_scan(node.iter)
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            for gen in node.generators:
                yield "推导式", gen.iter
                yield from self._range_scan(gen.iter)
        elif isinstance(node, ast.YieldFrom):
            yield "yield from", node.value
        elif isinstance(node, ast.Starred):
            yield "*展开", node.value
        elif isinstance(node, ast.Call):
            name = _func_name(node.func)
            if (isinstance(node.func, ast.Name) or name in ("islice", "chain")) and name in ITERATING_CALLS:
                for arg in node.args:
                    yield f"{name}()", arg
            if isinstance(node.func, ast.Attribute) and name in SCAN_METHODS and self.is_table(node.func.value, ctx):
                yield f".{name}()", node.func.value
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            yield "切片", node.value
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], (ast.Tuple, ast.List)):
            yield "解包", node.value

    @staticmethod
    def _range_scan(source):
        """``range(len(t))`` / ``range(0, len(t))``：从头按下标扫整张表。从某个行号起读尾部（``range(since, len(t))``）
        是读刚写进的几行，归运行时计量管。"""
        if isinstance(source, ast.Call) and _func_name(source.func) == "range":
            args = source.args
            whole = (len(args) == 1) or (len(args) >= 2 and isinstance(args[0], ast.Constant) and args[0].value == 0)
            end = args[-1] if len(args) == 1 else args[1] if len(args) >= 2 else None
            if whole and isinstance(end, ast.Call) and _func_name(end.func) == "len" and end.args:
                yield "range(len())", end.args[0]

    def _iterates_table(self, expr, ctx) -> bool:
        if self.is_table(expr, ctx):
            return True
        if isinstance(expr, ast.Call) and _func_name(expr.func) in WRAPPERS:
            return any(self._iterates_table(a, ctx) for a in expr.args)
        if isinstance(expr, ast.Starred):
            return self._iterates_table(expr.value, ctx)
        return False


def _flow(sources: dict) -> Flow:
    return Flow({rel: ast.parse(text) for rel, text in sources.items()})


def _product_sources() -> dict:
    return {p.relative_to(SRC).as_posix(): p.read_text(encoding="utf-8") for p in sorted(SRC.rglob("*.py"))}


def test_no_product_module_iterates_an_opened_table_directly():
    flow = _flow(_product_sources())
    hits = []
    for rel in flow.modules:
        if Path(rel).stem in S.DIRECT_ITERATION_MODULES:
            continue
        hits += [f"{rel}:{line}: {where}" for line, where in flow.violations(rel)]
    hits += [f"{rel}:{line}: {where}" for rel in flow.modules for line, where in flow.refetches(rel)]
    assert not hits, "直接逐行迭代读取层打开的表（改用 S.live_rows / S.all_rows / S.field_rows / S.block_rows / S.range_rows）：\n" \
        + "\n".join(hits)


CAUGHT = {
    "plain": "def f(d):\n    t = S.Table(d)\n    for r in t:\n        pass\n",
    "ifexp": "def f(d, x):\n    t = S.Table(d)\n    for r in (g(t) if x else t):\n        pass\n",
    "boolop": "def f(d, x):\n    t = S.Table(d)\n    for r in (x or t):\n        pass\n",
    "helper": "def _open(d):\n    return S.Table(d)\n\ndef f(d):\n    tab = _open(d)\n    return [r for r in tab]\n",
    "param": "def scan(rows):\n    return sum(1 for r in rows)\n\ndef f(d):\n    scan(S.Table(d))\n",
    "keyword_param": "def scan(*, src):\n    return list(src)\n\ndef f(d):\n    scan(src=S.Table(d))\n",
    "with": "def f(d):\n    with closing(S.Table(d)) as anything:\n        return list(anything)\n",
    "walrus": "def f(d):\n    if (x := S.Table(d)) is not None:\n        return sorted(x)\n",
    "enumerate": "def f(d):\n    t = S.Table(d)\n    for i, r in enumerate(t):\n        pass\n",
    "dict_box": "def f(d):\n    opened = {n: S.Table(n) for n in d}\n    for r in opened['A']:\n        pass\n",
    "box_loop": "def f(d):\n    tabs = [S.Table(n) for n in d]\n    for one in tabs:\n        for r in one:\n            pass\n",
    "slice": "def f(d):\n    t = S.Table(d)\n    return t[0:10]\n",
    "range_len": "def f(d):\n    t = S.Table(d)\n    for i in range(len(t)):\n        r = t[i]\n",
    "yield_from": "def f(d):\n    yield from S.Table(d)\n",
    "attr": "class A:\n    def open(self, d):\n        self.tab = S.Table(d)\n    def scan(self):\n        return [r for r in self.tab]\n",
    "unpack_starred": "def f(d):\n    t = S.Table(d)\n    return [*t]\n",
    "query": "def f(d):\n    t = S.Table(d)\n    return t.query('x')\n",
    "map": "def f(d):\n    t = S.Table(d)\n    return list(map(str, t))\n",
    "cross_module": None,
}
PASSES = {
    "read_layer": "def f(d):\n    t = S.Table(d)\n    for r in S.live_rows(t):\n        pass\n    return [x for x in S.all_rows(t)]\n",
    "field_names": "def f(d):\n    t = S.Table(d)\n    return [n for n in t.field_names]\n",
    "tail": "def f(d, since):\n    t = S.Table(d)\n    for i in range(since, len(t)):\n        r = t[i]\n",
    "rows_not_table": "def f(rows):\n    for table in rows.values():\n        for r in table:\n            pass\n",
    "membership": "def f(d, x):\n    t = S.Table(d)\n    return x in t.field_names\n",
    "len_only": "def f(d):\n    t = S.Table(d)\n    return len(t)\n",
}


def test_the_flow_catches_every_shape_it_is_meant_to():
    for shape, code in CAUGHT.items():
        if code is None:
            continue
        assert _flow({"m.py": code}).violations("m.py"), shape
    flow = _flow({"a.py": "def open_it(d):\n    return S.Table(d)\n",
                  "b.py": "from .a import open_it\n\ndef f(d):\n    for r in open_it(d):\n        pass\n"})
    assert flow.violations("b.py"), "cross_module"
    for shape, code in PASSES.items():
        assert not _flow({"m.py": code}).violations("m.py"), shape
        assert not _flow({"m.py": code}).refetches("m.py"), shape
    for shape, code in REFETCH.items():
        assert _flow({"m.py": code}).refetches("m.py"), shape
    for shape, code in REFETCH_OK.items():
        assert not _flow({"m.py": code}).refetches("m.py"), shape


REFETCH = {
    "dict_comp": "def f(d):\n    t = S.Table(d)\n    return {n: t[0][n] for n in t.field_names}\n",
    "attr_in_loop": "def f(d, names):\n    t = S.Table(d)\n    for n in names:\n        x = t[0].DOCNUM\n",
    "fixed_var_index": "def f(d, k):\n    t = S.Table(d)\n    return [t[k][n] for n in t.field_names]\n",
}
REFETCH_OK = {
    "row_once": "def f(d):\n    t = S.Table(d)\n    row = t[0]\n    return {n: row[n] for n in t.field_names}\n",
    "by_loop_index": "def f(d, since):\n    t = S.Table(d)\n    return [t[i]['DOCNUM'] for i in range(since, len(t))]\n",
}
