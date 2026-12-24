"""产品地图闸门 scripts/check-product-map.py 的四条规则（评估与审定 docs/work/2026-11-04-product-map.md）。纯离线。
真实地图与代码是否一致不在这里核：同一 CI 步骤紧接着跑闸门本身。"""
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "impact"))
import product_map as pm  # noqa: E402

spec = importlib.util.spec_from_file_location("check_product_map", ROOT / "scripts" / "check-product-map.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

FLOWS = {"f.both": {"id": "f.both", "viewports": ["desktop", "mobile"]}, "f.desk": {"id": "f.desk", "viewports": ["desktop"]}}
IMPACT = {"e.manual": {"id": "e.manual", "check": "manual"}}
REPO = pm.Repo(ROOT, ["tests/test_check_product_map.py"])


def found(*anchors):
    return {a: pm.Found(a, "nav-page", "ERP", "desk", ["desktop", "mobile"], [f"apps/x/{a[-1]}.js"], f"页面 {a}") for a in anchors}


def row(anchor, **overrides):
    base = dict(id="erp." + anchor.split(":")[-1], product="ERP", channel="desk", ends=["desktop", "mobile"], kind="nav-page",
                anchor=anchor, where="侧栏", tests=["flow:f.both"])
    base.update(overrides)
    return pm.Row(**base)


def run(rows, discovered, *, baseline=(), not_entries=None, config=None, keys=None, families=None, endpoints=None, ext=None):
    product_map = pm.Map({r.id: r for r in rows}, not_entries or {}, config or {}, list(baseline), [], {}, ext or {})
    return gate.check(product_map, REPO, discovered, keys or {}, families or {}, FLOWS, IMPACT, set(), endpoints or {})


class Rules(unittest.TestCase):
    def test_a_map_that_matches_the_code_passes(self):
        self.assertEqual(run([row("nav:erp:a")], found("nav:erp:a"), config={"pearnly_x": {"class": "same"}},
                             keys={"pearnly_x": ["a.py"]}), [])

    def test_rule_1_new_entries_and_config_keys_must_be_registered(self):
        errors = "\n".join(run([], found("nav:erp:b"), keys={"pearnly_new": ["a.py"]}, families={"pearnly_line_": ["l.py"]}))
        self.assertIn("未登记：ERP nav-page nav:erp:b", errors)
        self.assertIn("site_config 键 pearnly_new", errors)
        self.assertIn("前缀族 pearnly_line_*", errors)
        self.assertEqual(run([], found("nav:erp:b"), not_entries={"nav:erp:b": "只给框架加载"}), [])

    def test_rule_2_rows_and_exemptions_whose_code_is_gone_are_stale(self):
        errors = "\n".join(run([row("nav:erp:gone", config=["site:pearnly_gone"])], {}, not_entries={"tool:erp:old": "x"},
                               config={"pearnly_unread": {"class": "same"}}))
        self.assertIn("已过期：行 erp.gone 的锚点 nav:erp:gone", errors)
        self.assertIn("配置依赖 site:pearnly_gone 不在 config.toml", errors)
        self.assertIn("not_entries.toml 里的 tool:erp:old", errors)
        self.assertIn("config.toml 里的 pearnly_unread", errors)
        # CC 外壳动作从 F 块起也按 `// map:` 注释核锚点：注释删了，行就过期
        self.assertIn("已过期：行 erp.switch 的锚点 ccaction:erp:switch",
                      "\n".join(run([row("ccaction:erp:switch", kind="cc-action", channel="cc-chat")], {})))
        # 前缀族覆盖的键不算过期
        self.assertEqual(run([row("nav:erp:a", config=["site:pearnly_line_channel_secret"])], found("nav:erp:a"),
                             config={"pearnly_line_*": {"class": "presence"}}, families={"pearnly_line_": ["l.py"]}), [])

    def test_cc_front_end_errors_say_how_to_fix_them(self):
        action = {"ccaction:erp:new": pm.Found("ccaction:erp:new", "cc-action", "ERP", "cc-chat", ["desktop"], ["frontend/assistant/src/a.ts"]),
                  "ccnav:a.ts:location.href = x": pm.Found("ccnav:a.ts:location.href = x", "cc-nav", "共用", "cc-chat", ["desktop"],
                                                           ["frontend/assistant/src/a.ts"])}
        errors = "\n".join(run([row("ccaction:erp:gone", kind="cc-action", channel="cc-chat")], action))
        self.assertIn("erp.toml / cowork.toml 各加一行", errors)
        self.assertIn('not_entries.toml 按原文登记 anchor，kind = "internal"', errors)
        self.assertIn("两个产品各一行", errors)
        self.assertIn("sibling_baseline.txt", errors)

    def test_rule_3_every_end_needs_a_test_and_the_baseline_only_shrinks(self):
        desk_only = row("nav:erp:a", tests=["flow:f.desk"])
        errors = "\n".join(run([desk_only], found("nav:erp:a")))
        self.assertIn("没有测试：ERP 侧栏（行 erp.a，手机）", errors)
        self.assertNotIn("电脑）", errors)
        self.assertEqual(run([desk_only], found("nav:erp:a"), baseline=["erp.a@mobile"]), [])
        # 人工清单（黄）不算有测试
        manual = row("nav:erp:a", tests=["impact:e.manual"])
        self.assertEqual(len(run([manual], found("nav:erp:a"))), 2)
        # 有了测试，基线里的条目就要删；行不在了也要删
        errors = "\n".join(run([row("nav:erp:a")], found("nav:erp:a"), baseline=["erp.a@mobile", "erp.gone@desktop"]))
        self.assertIn("基线该删：untested_baseline.txt 里的 erp.a@mobile", errors)
        self.assertIn("基线该删：untested_baseline.txt 里的 erp.gone@desktop", errors)
        self.assertIn("重复", "\n".join(run([desk_only], found("nav:erp:a"), baseline=["erp.a@mobile", "erp.a@mobile"])))
        # 只能真机：写了理由与清单才算
        device = row("nav:erp:a", tests=[], device_only="要真 LINE App", device="点卡片 → 打开编辑页")
        self.assertEqual(run([device], found("nav:erp:a")), [])

    def test_rule_3_must_verify_rows_need_tests_on_every_end_or_a_probe(self):
        must = row("nav:erp:a", tests=["flow:f.desk"], must_verify=True)
        errors = "\n".join(run([must], found("nav:erp:a"), baseline=["erp.a@mobile"]))
        self.assertIn("标了上线必验", errors)
        must.probe = {"type": "liff"}
        self.assertEqual(run([must], found("nav:erp:a"), baseline=["erp.a@mobile"]), [])

    def test_rule_4_impact_lists_rows_by_file_shared_part_and_config_key(self):
        rows = [row("nav:erp:a"), row("nav:erp:b", parts=["line"]), row("nav:erp:c", config=["site:pearnly_liff"], must_verify=True,
                                                                         probe={"type": "liff"}),
                row("nav:erp:d")]
        product_map = pm.Map({r.id: r for r in rows}, {}, {}, [], [])
        discovered = found("nav:erp:a", "nav:erp:b", "nav:erp:c", "nav:erp:d")
        changes = ["apps/x/a.js", "apps/pearnly_core/pearnly_core/line.py", "apps/y/reads.py"]
        hits, parts = gate.impact_rows(product_map, discovered, {"pearnly_liff": ["apps/y/reads.py"]}, changes)
        self.assertEqual(hits, {"erp.a": ["改到入口文件"], "erp.b": ["改到共用件 line"], "erp.c": ["改到读这项配置的代码"]})
        report = gate.render(product_map, hits, FLOWS, IMPACT, markdown=True)
        self.assertIn("--flow f.both", report)
        self.assertIn("部署后逐个正式租户核（上线必验）：`erp.c`", report)
        self.assertEqual(gate.render(product_map, {}, FLOWS, IMPACT, markdown=True), "没有改到地图里的入口。")


    def test_imports_on_lines_next_to_each_other_are_all_seen(self):
        """12-24：正则把下一行一起吞掉，连着的导入隔一行才认一行；谁在上面加一行，后面认得到的就全换一批。"""
        text = ("from pearnly_core.a import one\nfrom pearnly_core.b import two as b2\nfrom pearnly_core.c import (three,  # note\n    four)\n"
                "from pearnly_core.d import five  # why\n")
        found = {(module, name) for module, several, one in pm.FROM_IMPORT.findall(text)
                 for name in ("one", "two", "three", "four", "five", "note", "why") if re.search(rf"\b{name}\b", re.sub(r"#[^\n]*", "", several or one))}
        self.assertEqual(found, {("pearnly_core.a", "one"), ("pearnly_core.b", "two"), ("pearnly_core.c", "three"), ("pearnly_core.c", "four"),
                                 ("pearnly_core.d", "five")})

    def test_rule_1_and_2_endpoints_without_callers(self):
        endpoints = {"pearnly_x.api.dead": pm.Endpoint("pearnly_x.api.dead", "apps/x/api.py", []),
                     "pearnly_x.api.live": pm.Endpoint("pearnly_x.api.live", "apps/x/api.py", ["apps/x/a.js"])}
        errors = "\n".join(run([], {}, endpoints=endpoints))
        self.assertIn("未登记：白名单接口 pearnly_x.api.dead", errors)
        self.assertNotIn("live", errors)
        self.assertEqual(run([], {}, endpoints=endpoints, not_entries={"endpoint:pearnly_x.api.dead": "拼名调用"}), [])
        errors = "\n".join(run([], {}, endpoints=endpoints, not_entries={"endpoint:pearnly_x.api.live": "x",
                                                                         "endpoint:pearnly_x.api.gone": "x",
                                                                         "endpoint:pearnly_x.api.dead": "x"}))
        self.assertIn("endpoint:pearnly_x.api.live 现在有调用方", errors)
        self.assertIn("endpoint:pearnly_x.api.gone 接口已经不在了", errors)

    def test_rule_4_changing_an_endpoint_hits_the_rows_that_call_it(self):
        rows = [row("nav:erp:a"), row("nav:erp:b")]
        product_map = pm.Map({r.id: r for r in rows}, {}, {}, [], [])
        endpoints = {"pearnly_x.api.f": pm.Endpoint("pearnly_x.api.f", "apps/x/api.py", ["apps/x/a.js"])}
        hits, _ = gate.impact_rows(product_map, found("nav:erp:a", "nav:erp:b"), {}, ["apps/x/api.py"], endpoints=endpoints)
        self.assertEqual(hits, {"erp.a": ["改到它调用的接口"]})

    def test_rule_4_an_endpoint_counts_as_changed_only_when_its_own_function_has_a_diff(self):
        """主会话 11-05：按函数算「改到它调用的接口」；同文件里别的函数删了不算，拿不准（模块级、装饰器、import）照旧命中。"""
        import difflib
        old = "import frappe\n\n\n@frappe.whitelist()\ndef called():\n    return 1\n\n\n@frappe.whitelist()\ndef other():\n    return 2\n"

        def changes(new):
            diff = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), n=0))
            return pm.function_changes(old, new, diff)

        self.assertEqual(changes(old.replace("\n\n\n@frappe.whitelist()\ndef other():\n    return 2\n", "\n")), {"other"})
        self.assertEqual(changes(old.replace("return 1", "return 3")), {"called"})
        self.assertIsNone(changes(old.replace("import frappe\n", "import frappe\nimport json\n")))
        self.assertIsNone(changes(old.replace("@frappe.whitelist()\ndef called", "@frappe.whitelist(methods=[\"POST\"])\ndef called")))
        self.assertIsNone(changes(old + "\nLIMIT = 5\n"))
        self.assertEqual(changes(old + "\n\n# 说明\n"), set())
        self.assertIsNone(pm.function_changes(None, old, ""))                 # 新文件整个算
        self.assertEqual(pm.deleted_whitelisted(old, old.split("\n\n\n@frappe.whitelist()\ndef other")[0]), {"other"})

        rows = [row("nav:erp:a"), row("nav:erp:b")]
        product_map = pm.Map({r.id: r for r in rows}, {}, {}, [], [])
        endpoints = {"pearnly_x.api.called": pm.Endpoint("pearnly_x.api.called", "apps/x/api.py", ["apps/x/a.js"])}
        hit = lambda functions: gate.impact_rows(product_map, found("nav:erp:a", "nav:erp:b"), {}, ["apps/x/api.py"],
                                                 endpoints=endpoints, functions=functions)[0]
        self.assertEqual(hit({"apps/x/api.py": {"other"}}), {})              # 删同文件里别的函数：不命中
        self.assertEqual(hit({"apps/x/api.py": {"called"}}), {"erp.a": ["改到它调用的接口"]})
        self.assertEqual(hit({"apps/x/api.py": None}), {"erp.a": ["改到它调用的接口"]})   # 模块级改动：整个文件算
        self.assertEqual(hit(None), {"erp.a": ["改到它调用的接口"]})          # 没给函数（--files）：整个文件算

        import tempfile
        root = Path(tempfile.mkdtemp())
        (root / "apps/x").mkdir(parents=True)
        (root / "scripts/impact").mkdir(parents=True)
        (root / "scripts/impact/shared-parts.toml").write_text("part = []\n", encoding="utf-8")
        (root / "apps/x/a.js").write_text('const api = "pearnly_x.api."; p.call(api + "gone");', encoding="utf-8")
        (root / "apps/y").mkdir(parents=True)
        (root / "apps/y/b.js").write_text('p.call("pearnly_y.other.gone");', encoding="utf-8")
        removed = {"apps/pearnly_x/pearnly_x/api.py": {"gone"}}
        hits, _ = gate.impact_rows(product_map, {**found("nav:erp:a"), **{"nav:erp:b": pm.Found("nav:erp:b", "nav-page", "ERP", "desk",
                                   ["desktop"], ["apps/y/b.js"], "页面 b")}}, {}, ["apps/pearnly_x/pearnly_x/api.py"], root=root,
                                   endpoints={}, functions={"apps/pearnly_x/pearnly_x/api.py": {"gone"}}, removed=removed)
        self.assertEqual(hits, {"erp.a": ["改到它调用的接口"]})              # 页面还在调的接口被删：命中；别的模块同名不算

    def test_rule_6_changed_must_verify_or_shared_rows_need_green_tests_or_a_device_record(self):
        import tempfile
        rows = [row("nav:erp:a", must_verify=True, probe={"type": "liff"}, tests=["flow:f.desk"]),
                row("nav:erp:b", parts=["line"], tests=["impact:e.manual"]),
                row("nav:erp:c", tests=[]),                                   # 不是上线必验、没有共用件、没出过事：不管
                row("nav:erp:e", tests=[], incidents=["2026-11-03 事故"]),       # 出过事的一律管
                row("nav:erp:d", parts=["line"], tests=[], device_only="要真 LINE App", device="点卡片")]
        product_map = pm.Map({r.id: r for r in rows}, {}, {}, [], [])
        hits = {r.id: ["改到入口文件"] for r in rows}
        root = Path(tempfile.mkdtemp())
        (root / "docs/work").mkdir(parents=True)
        errors = "\n".join(gate.enforce_hits(product_map, hits, FLOWS, IMPACT, [], root))
        self.assertIn("命中要补测试：erp.a（上线必验", errors)
        self.assertIn("手机红", errors)
        self.assertIn("命中要补测试：erp.b（共用件 line", errors)
        self.assertIn("电脑黄", errors)
        self.assertNotIn("erp.c", errors)
        self.assertIn("命中要补测试：erp.e（出过事", errors)
        self.assertIn("命中要附真机记录：erp.d", errors)
        record = root / "docs/work/device.md"

        def judged(text):
            record.write_text(text, encoding="utf-8")
            return "\n".join(gate.enforce_hits(product_map, hits, FLOWS, IMPACT, ["docs/work/device.md"], root)), None

        # 固定格式的一行六栏：算记录（表格行、列表项、全角竖线都认）
        for good in ("真机记录 | erp.d | 2026-11-04 | 4ffe8aea6 | 三星 SM-A146P LINE | 通过 | 点卡片 → 打开编辑页\n",
                     "| 真机记录 | `erp.d` | 2026-11-04 | 4ffe8aea6 | 三星 | 通过 |\n",
                     "- 真机记录｜erp.d｜2026-11-04｜4ffe8aea6｜三星｜通过\n",
                     "2. 真机记录 | erp.d | 2026-11-04 | 4ffe8aea6 | 三星 | 通过\n",
                     "> - 真机记录 | erp.d | 2026-11-04 | 4ffe8aea6 | 三星 | 通过\n"):
            self.assertNotIn("erp.d", judged(good)[0], good)
        # 反例（11-14：一句待办因为同文件别处有日期和十六进制串被当成了记录）：都不算
        for bad in ("已真机\n",
                    "剩 erp.d 要真机记录\n\n2026-11-14 改了 4ffe8aea6\n",                      # 待办句 + 别处的日期与 SHA
                    "erp.d 这一行这次改到了\n",                                                  # 只有 id 的句子
                    "erp.d 2026-11-04 4ffe8aea6 三星 LINE 点卡片 → 通过\n",                       # 旧写法：没有固定栏目
                    "真机记录 | erp.d | 2026-11-04 | 三星 | 通过\n\n被测提交 4ffe8aea6\n",        # SHA 不在同一条目
                    "真机记录 | erp.x | 2026-11-04 | 4ffe8aea6 | 三星 | 通过\n\nerp.d 也看了\n",   # 条目是别的行的
                    "真机记录 | erp.d | 2026-11-04 | 4ffe8aea6 | 三星 | 待测\n",                    # 结果不是三种之一
                    "真机记录 | erp.d | 2026-11-04 | 4ffe8aea6 | 三星 | 没测到\n",                  # 没测到没写原因
                    "真机记录 | erp.d | 2026-13-40 | 4ffe8aea6 | 三星 | 通过\n",                    # 日期不成立
                    "真机记录 | erp.d | 2026-11-04 | 4ffe8aea6 |  | 通过\n"):                       # 没写设备
            self.assertIn("命中要附真机记录：erp.d", judged(bad)[0], bad)
        found, notes = judged("真机记录 | erp.d | 2026-11-04 | 4ffe8aea6 | 三星 | 不通过：编辑页白屏\n")
        self.assertIn("真机不通过：erp.d", found)                                                  # 不通过的记录不放行
        self.assertIn("编辑页白屏", found)
        found, _ = judged("真机记录 | erp.d | 2026-11-04 | 4ffe8aea6 | 三星 | 没测到：手机不在线\n")
        self.assertIn("真机没测到：erp.d", found)                                                  # 没测到也不放行，报错里写明出路
        self.assertIn("进集成分支，由拼车窗口安排真机", found)
        found, _ = judged("真机记录 | erp.d | 2026-11-03 | 1111111 | 三星 | 没测到：手机不在线\n"
                          "真机记录 | erp.d | 2026-11-04 | 4ffe8aea6 | 三星 | 通过\n")
        self.assertNotIn("erp.d", found)                                                           # 之后补测通过：放行
        found, _ = judged("真机记录 | erp.d | 2026-11-04 | 4ffe8aea6 | 三星 | 通过\n"
                          "真机记录 | erp.d | 2026-11-04 | 4ffe8aea6 | iPhone | 不通过：相机黑屏\n")
        self.assertIn("真机不通过：erp.d", found)                                                  # 有一条不通过就不放行
        self.assertEqual(gate.enforce_hits(product_map, {}, FLOWS, IMPACT, [], root), [])

    def test_rule_6_a_device_record_counts_only_when_the_tested_commit_has_the_change(self):
        # 12-22 真实例子：线上旧版的 LINE 真机记录随文档分支进了集成分支，cowork_save 的「通过」把本批刚改的入口顶绿，
        # dms.line.menu.manual 的「不通过」又一直压着、补测通过也转不绿。
        import os
        import subprocess
        import tempfile
        root = Path(tempfile.mkdtemp())
        clock = [1766300000]

        def git(*args):
            clock[0] += 60
            stamp = f"{clock[0]} +0700"
            env = dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
            return subprocess.run(["git", "-c", "core.quotepath=off", "-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false", *args],
                                  cwd=root, env=env, check=True, capture_output=True, text=True).stdout.strip()

        def commit(message, **files):
            for name, text in files.items():
                (root / f"{name}.py").write_text(text, encoding="utf-8")
            git("add", "-A")
            git("commit", "-qm", message)
            return git("rev-parse", "HEAD")

        body = "def save():\n    return {}\n\n\ndef other():\n    return {}\n"
        git("init", "-q", "-b", "main")
        (root / "docs/work").mkdir(parents=True)
        live = commit("live", cards=body.format(1, 1), ask="a = 1\n")
        git("checkout", "-qb", "source")
        source = commit("the change", cards=body.format(2, 1))
        git("checkout", "-q", "main")
        fork = commit("main moves on", ask="a = 2\n")
        git("checkout", "-qb", "batch")
        git("cherry-pick", source)
        batch = git("rev-parse", "HEAD")
        self.assertNotEqual(source, batch)
        product_map = pm.Map({"erp.d": row("nav:erp:d", parts=["line"], tests=[], device_only="要真 LINE App", device="点卡片")}, {}, {}, [], [])
        record = root / "docs/work/device.md"

        def judged(*lines, names=None):
            record.write_text("".join(f"真机记录 | erp.d | {line}\n" for line in lines), encoding="utf-8")
            commits = gate.TestedCommits({"erp.d": {"cards.py": names}}, fork, root)
            return "\n".join(gate.enforce_hits(product_map, {"erp.d": ["改到入口文件"]}, FLOWS, IMPACT, ["docs/work/device.md"], root, commits))

        # 旧版的「通过」不能让本批改动转绿，按没测处理并说原因；旧版的「不通过」照样算不通过，要有更新的「通过」才消（主会话 12-23 改）
        found_errors = judged(f"2026-12-22 | {live} | 三星 | 通过")
        self.assertIn("命中要附真机记录：erp.d", found_errors)
        self.assertIn(f"被测提交 {live} 还没有 {batch[:9]} 对 cards.py 的改动", found_errors)
        self.assertIn("真机不通过：erp.d", judged(f"2026-12-22 | {live} | 三星 | 不通过：按钮消失"))
        # 测的提交已包含这次改动：算数；搬进集成分支后提交号变了、改法没变的也算
        for tested in (batch, batch[:9], source):
            self.assertEqual(judged(f"2026-12-22 | {tested} | 三星 | 通过"), "", tested)
        self.assertIn("真机不通过：erp.d", judged(f"2026-12-22 | {batch} | 三星 | 不通过：白屏"))
        # 旧「不通过」不再永久压着：补测通过转绿，行的先后不影响
        for order in (1, -1):
            self.assertEqual(judged(*[f"2026-12-22 | {live} | 三星 | 不通过：按钮消失", f"2026-12-22 | {batch} | 三星 | 通过"][::order]), "")
        # 提交号在仓库里找不到、没写提交号：没测，说明原因
        self.assertIn("被测提交 0123456789 在仓库里找不到", judged("2026-12-22 | 0123456789 | 三星 | 通过"))
        self.assertIn("没写被测提交号", judged("2026-12-22 | 三星 | 通过"))
        # 最新一条为准：同一天按被测提交的先后；新的不通过盖掉旧的通过，新的通过盖掉旧的不通过
        later = commit("something else", ask="a = 3\n")
        for old, new, expected in (("通过", "不通过：白屏", "真机不通过：erp.d"), ("不通过：白屏", "通过", "")):
            for order in (1, -1):
                got = judged(*[f"2026-12-22 | {batch} | 三星 | {old}", f"2026-12-22 | {later} | 三星 | {new}"][::order])
                self.assertIn(expected, got) if expected else self.assertEqual(got, "")
        self.assertEqual(judged(f"2026-12-22 | {later} | 三星 | 不通过：断网", f"2026-12-22 | {later} | 三星 | 通过"), "")  # 同一台设备重测
        self.assertEqual(judged(f"2026-12-22 | {batch} | 三星 | 通过", f"2026-12-23 | {later} | 三星 | 没测到：手机不在线"), "")
        # 同一天的「不通过」、被测提交在仓库里找不到：分不出先后，按不通过算；隔天有通过就消。同一条上后来补测通过的不算
        lost = "0123456789"
        self.assertIn("真机不通过：erp.d", judged(f"2026-12-22 | {lost} | 三星 | 不通过：白屏", f"2026-12-22 | {later} | 三星 | 通过"))
        self.assertEqual(judged(f"2026-12-21 | {lost} | 三星 | 不通过：白屏", f"2026-12-22 | {later} | 三星 | 通过"), "")
        self.assertNotIn("真机不通过", judged(f"2026-12-22 | {lost} | 三星 | 不通过：白屏", f"2026-12-22 | {lost} | 三星 | 通过"))
        # 测完又改到同一处：要重测。按函数算的入口，只改别的函数不用重测；没提交的改动也算没测到
        commit("another function", cards=body.format(2, 9))
        self.assertIn("还没有", judged(f"2026-12-22 | {later} | 三星 | 通过"))
        self.assertEqual(judged(f"2026-12-22 | {later} | 三星 | 通过", names={"save"}), "")
        head = commit("the same function", cards=body.format(3, 9))
        self.assertIn("还没有", judged(f"2026-12-22 | {later} | 三星 | 通过", names={"save"}))
        (root / "cards.py").write_text(body.format(4, 9), encoding="utf-8")
        self.assertIn("cards.py 还有没提交的改动", judged(f"2026-12-22 | {head} | 三星 | 通过"))

    def test_a_failed_device_record_counts_for_every_changed_entry_until_a_newer_pass(self):
        # 12-23 真实例子：erp.cc.action.guide-run 有自动测试，真机记了「不通过」（2 打记成 2 个），检查没报
        import tempfile
        rows = [row("nav:erp:a", must_verify=True, tests=["flow:f.both"], ends=["desktop"]), row("nav:erp:c", tests=[]),
                row("nav:erp:z", tests=["flow:f.both"])]
        product_map = pm.Map({r.id: r for r in rows}, {}, {}, [], [])
        root = Path(tempfile.mkdtemp())
        (root / "docs/work").mkdir(parents=True)
        hits = {"erp.a": ["改到入口文件"], "erp.c": ["改到入口文件"]}

        def judged(*lines, changes=()):
            (root / "docs/work/old.md").write_text("前言\n" + "\n".join(lines) + "\n", encoding="utf-8")
            entries, unread = gate.all_records(root)
            return ("\n".join(e for e in gate.enforce_hits(product_map, hits, FLOWS, IMPACT, list(changes), root) if "真机" in e),
                    gate.record_reminders(product_map, hits, entries, None), unread)

        bad = "真机记录 | erp.a | 2026-12-23 | c22f183a7 | 测试机 1 | 不通过：数量记错"
        # 有自动测试的入口、记录文件不是这次改的：照样红；不是上线必验、没有共用件的行也一样
        self.assertIn("真机不通过：erp.a", judged(bad)[0])
        self.assertIn("数量记错", judged(bad)[0])
        self.assertIn("真机不通过：erp.c", judged(bad.replace("erp.a", "erp.c"))[0])
        # 不通过在后：红；之后有更晚的通过：不红；没测到盖不掉不通过。写的先后不影响
        good, untested = bad.replace("不通过：数量记错", "通过"), bad.replace("不通过：数量记错", "没测到：手机不在")
        for order in (1, -1):
            self.assertIn("真机不通过：erp.a", judged(*[good.replace("12-23", "12-20"), bad][::order])[0])
            self.assertEqual(judged(*[bad, good.replace("12-23", "12-24")][::order])[0], "")
            self.assertIn("真机不通过：erp.a", judged(*[bad, untested.replace("12-23", "12-24")][::order])[0])
        # 没改到的行、名字不在地图里的：只提醒，指到文件和行
        for name, said in (("erp.z", "这次没改到的入口"), ("erp.gone", "不在地图里")):
            errors, reminded, _ = judged(bad.replace("erp.a", name))
            self.assertEqual(errors, "")
            self.assertIn(said, reminded)
            self.assertIn(f"{name}", reminded)
            self.assertIn("docs/work/old.md:2", reminded)
        self.assertEqual(judged(good)[1], "")
        # 认不出格式的一律报，指到文件和行（里面可能就有一条不通过）
        for broken in (bad.replace("c22f183a7", "c22f183a7（含 abc1234）"), bad.replace("不通过：数量记错", "部分通过：一半"), "| 真机记录 | erp.a | 场景 | 没测到 |"):
            self.assertIn("docs/work/old.md:2（erp.a）", "\n".join(judged(broken)[2]), broken)
        self.assertEqual(judged(bad)[2], [])
        self.assertEqual(gate.all_records(ROOT)[1], [], "仓库里现有的记录都认得出")

    def test_the_files_behind_a_hit_are_known_for_every_reason(self):
        rows = [row("nav:erp:a", parts=["line"]), row("nav:erp:b", config=["site:pearnly_liff"]), row("nav:erp:c")]
        product_map = pm.Map({r.id: r for r in rows}, {}, {}, [], [])
        shared = next(p for p in __import__("tomllib").loads((ROOT / "scripts/impact/shared-parts.toml").read_text(encoding="utf-8"))["part"]
                      if any("*" not in path for path in p["paths"]))
        rows[0].parts = [shared["id"]]
        part_file = next(path for path in shared["paths"] if "*" not in path)
        api = pm.Endpoint("x.api.save", "apps/x/api.py", ["apps/x/a.js"])
        triggers = {}
        hits, _ = gate.impact_rows(product_map, found("nav:erp:a", "nav:erp:b", "nav:erp:c"), {"pearnly_liff": ["apps/y/reads.py"]},
                                   ["apps/x/a.js", part_file, "apps/x/api.py", "apps/y/reads.py"],
                                   endpoints={api.dotted: api}, functions={"apps/x/api.py": {"save", "other"}}, triggers=triggers)
        self.assertEqual(sorted(hits), ["erp.a", "erp.b"])
        self.assertEqual(triggers, {"erp.a": {"apps/x/a.js": None, part_file: None, "apps/x/api.py": {"save"}},
                                    "erp.b": {"apps/y/reads.py": None}})

    def test_rule_5_siblings_missing_or_weaker_and_their_baseline(self):
        rows = [row("nav:erp:a", group="g"), row("nav:cowork:a", id="cowork.a", product="Cowork", tests=["flow:f.desk"], group="g"),
                row("nav:erp:x", id="erp.x", group="lonely")]
        product_map = pm.Map({r.id: r for r in rows}, {}, {}, [], [])
        gaps = gate.sibling_gaps(product_map, FLOWS, IMPACT)
        self.assertEqual(sorted(gaps), ["cowork.a@mobile", "lonely@Cowork"])
        self.assertIn("比兄弟 erp.a 弱", gaps["cowork.a@mobile"])
        rows[2].na = {"Cowork": "Cowork 没有这一项"}
        self.assertEqual(sorted(gate.sibling_gaps(product_map, FLOWS, IMPACT)), ["cowork.a@mobile"])
        errors = gate.check_siblings(gaps, ["cowork.a@mobile", "gone@ERP", "gone@ERP"])
        self.assertTrue(any("lonely@Cowork" in e and "na" in e for e in errors))
        self.assertTrue(any("基线该删" in e and "gone@ERP" in e for e in errors))
        self.assertTrue(any("重复" in e for e in errors))
        self.assertEqual(gate.check_siblings(gaps, sorted(gaps)), [])

    def test_cc_coverage_every_web_action_has_a_cc_tool_or_a_reason(self):
        """ADR-027 标准一：ERP / Cowork 的网页动作（页面、页头按钮）对上 CC 工具（cc）或写不适用（cc_na）；两个都没写的要在
        cc_baseline.txt（只许减少）；写的工具要是这个产品地图里真有的 CC 工具；cc 与 cc_na 只写一个；只写在网页动作行上。"""
        tool = row("tool:erp:erp_list_documents", id="erp.cc.tool.erp_list_documents", kind="cc-tool", channel="cc-chat")
        covered = row("nav:erp:purchase", id="erp.purchase", cc=["erp_list_documents"])
        reason = row("nav:erp:cashier", id="erp.cashier", cc_na="当面收款")
        missing = row("nav:erp:sales", id="erp.sales")
        wrong = row("nav:erp:stock", id="erp.stock", cc=["cowork_list_documents"])
        both = row("nav:erp:team", id="erp.team", cc=["erp_list_documents"], cc_na="x")
        misplaced = row("tool:erp:erp_pending", id="erp.cc.tool.erp_pending", kind="cc-tool", channel="cc-chat", cc_na="x")
        dms = row("nav:dms:home", id="dms.home", product="DMS")  # 只管 ERP、Cowork
        rows = [tool, covered, reason, missing, wrong, both, misplaced, dms]
        product_map = pm.Map({r.id: r for r in rows}, {}, {}, [], [])
        errors = gate.check_cc(product_map, [])
        self.assertTrue(any("erp.sales" in e and "cc_na" in e for e in errors))  # 新加的网页动作没配就拦
        self.assertTrue(any("cowork_list_documents" in e and "erp.stock" in e for e in errors))
        self.assertTrue(any("erp.team" in e and "只写一个" in e for e in errors))
        self.assertTrue(any("erp.cc.tool.erp_pending" in e and "只写在网页动作行" in e for e in errors))
        self.assertFalse(any(name in e for e in errors for name in ("erp.purchase", "erp.cashier", "dms.home")))
        product_map = pm.Map({r.id: r for r in (tool, covered, reason, missing)}, {}, {}, [], [])
        self.assertEqual(gate.check_cc(product_map, ["erp.sales"]), [])
        errors = gate.check_cc(product_map, ["erp.sales", "erp.purchase", "erp.purchase"])
        self.assertTrue(any("基线该删" in e and "erp.purchase" in e for e in errors))
        self.assertTrue(any("重复" in e for e in errors))

    def test_rule_4_lists_the_siblings_of_a_changed_row(self):
        rows = [row("nav:erp:a", group="g"), row("nav:cowork:a", id="cowork.a", product="Cowork", tests=["flow:f.desk"], group="g")]
        product_map = pm.Map({r.id: r for r in rows}, {}, {}, [], [])
        report = gate.render(product_map, {"erp.a": ["改到入口文件"]}, FLOWS, IMPACT, markdown=True)
        self.assertIn("同组兄弟入口", report)
        self.assertIn("`erp.a` 的兄弟 `cowork.a`（Cowork，侧栏）：电脑绿 手机红", report)

    def test_export_carries_config_classes_and_only_must_verify_or_device_rows(self):
        rows = [row("nav:erp:a"), row("nav:erp:b", must_verify=True, probe={"type": "liff", "path": "/desk/x"}),
                row("nav:erp:c", tests=[], device_only="要真 LINE App", device="点卡片 → 打开编辑页")]
        product_map = pm.Map({r.id: r for r in rows}, {}, {"pearnly_x": {"class": "same"}}, [], [])
        exported = gate.export(product_map)
        self.assertEqual(exported["version"], gate.EXPORT_VERSION)
        self.assertEqual(exported["config"], {"pearnly_x": {"class": "same"}})
        self.assertEqual([r["id"] for r in exported["rows"]], ["erp.b", "erp.c"])
        self.assertEqual(exported["rows"][0]["probe"], {"type": "liff", "path": "/desk/x"})
        report = gate.batch(product_map, {"erp.b": ["改到入口文件"], "erp.c": ["改到入口文件"]})
        self.assertIn("上线必验 1 个", report)
        self.assertIn("真机 erp.c：点卡片 → 打开编辑页（只能真机：要真 LINE App）", report)
        self.assertIn("真机单：本批没有只能真机的入口", gate.batch(product_map, {"erp.b": ["x"]}))

    def test_the_real_export_has_a_probe_on_every_must_verify_row(self):
        exported = gate.export(pm.load())
        must = [r for r in exported["rows"] if r["must_verify"]]
        self.assertTrue(must)
        self.assertTrue(all(r["probe"].get("type") in pm.PROBES for r in must))
        shape = [rule for rule in exported["config"].values() if rule.get("class") == "shape"]
        self.assertTrue(shape and all(rule.get("pattern") for rule in shape))


E2E = {"e2e.erp.login": {"id": "e2e.erp.login", "product": "ERP", "runs": ["desktop", "iphone"], "where": "登录",
                         "asserts": ["落回本站"], "since": "2026-11-05 56c1807ed"},
       "e2e.erp.planned": {"id": "e2e.erp.planned", "product": "ERP", "runs": ["desktop", "mobile"], "where": "还没跑通",
                           "asserts": ["x"]}}
EXT = {"kc:pearnly-business:remember-me": {"class": "shape", "where": "production", "check": "记住我 30 天", "reads": "GET realm"}}


class Imports(unittest.TestCase):
    def test_every_import_line_counts_and_brackets_span_lines(self):
        """12-24：不带括号的导入曾把下一行的 ``from`` 一起吞掉，隔一行漏一行——多加一行导入，别的接口有没有调用方就翻过来。"""
        lines = ["from pearnly_x import one", "from pearnly_x.a import api as x_api", "from pearnly_x.b import two, three",
                 "from pearnly_x.c import (", "    four,", "    five,", ")", "", "    scope = 1"]
        for text in ("\n".join(lines), "\n".join(lines[1:])):
            found = {module: (several or one).split() for module, several, one in pm.FROM_IMPORT.findall(text)}
            self.assertEqual(found["pearnly_x.a"], ["api", "as", "x_api"])
            self.assertEqual(found["pearnly_x.b"], ["two,", "three"])
            self.assertEqual(found["pearnly_x.c"], ["four,", "five,"])


class InheritedFromTheIntegrationHead(unittest.TestCase):
    """--onto（主会话 12-24）：任务分支不替集成头报真机缺口；判法不变松，三条判据各一条、反例各一条。"""
    DEVICE = "2026-12-23 | {sha} | 三星 | {result}"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git("init", "-q", "-b", "main")
        (self.root / "docs/work").mkdir(parents=True)
        self.commit("base", {"a.js": "1", "b.js": "1"})
        self.git("checkout", "-qb", "pearnly/integ-web9")
        self.start = self.commit("batch", {"a.js": "2", "b.js": "2"})
        self.commit("device run", {"docs/work/device.md": self.record("erp.a", "不通过：白屏")})
        self.start = self.git("rev-parse", "HEAD")
        self.git("checkout", "-qb", "pearnly/task-1")
        self.map = pm.Map({name: row("nav:" + name.replace(".", ":"), id=name, parts=["line"], tests=[], device_only="要真 LINE App", device="点卡片")
                           for name in ("erp.a", "erp.b")}, {}, {}, [], [])

    def git(self, *args):
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        return subprocess.run(["git", "-c", "core.quotepath=off", "-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false", *args],
                              cwd=self.root, env=env, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message, files):
        for name, text in files.items():
            (self.root / name).write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def record(self, row_id, result):
        return f"真机记录 | {row_id} | {self.DEVICE.format(sha=self.start, result=result)}\n"

    def errors(self):
        """此刻按 main 全量判：两个入口都被这一批改到，erp.a 真机不通过、erp.b 还没有记录。"""
        changes = ["a.js", "b.js"] + [f"docs/work/{path.name}" for path in (self.root / "docs/work").glob("*.md")]
        return gate.enforce_hits(self.map, {"erp.a": ["改到入口文件"], "erp.b": ["改到入口文件"]}, FLOWS, IMPACT, changes, self.root,
                                 gate.TestedCommits({}, None, self.root))

    def test_device_gaps_already_at_the_start_are_listed_apart(self):
        at_start = self.errors()
        self.assertEqual(len(at_start), 2)
        self.commit("something else", {"c.js": "1"})
        self.assertEqual(gate.split_inherited(self.errors(), {}, set(at_start)), ([], at_start))

    def test_an_entry_this_branch_changed_is_its_own(self):
        at_start = self.errors()
        own, inherited = gate.split_inherited(at_start, {"erp.a": ["改到入口文件"]}, set(at_start))
        self.assertEqual([len(own), len(inherited)], [1, 1])
        self.assertIn("真机不通过：erp.a", own[0])

    def test_a_failure_this_branch_wrote_is_its_own(self):
        at_start = self.errors()
        self.commit("a new failure", {"docs/work/task.md": self.record("erp.b", "不通过：卡片不出")})
        own, inherited = gate.split_inherited(self.errors(), {}, set(at_start))
        self.assertEqual([len(own), len(inherited)], [1, 1])
        self.assertIn("真机不通过：erp.b", own[0])
        # 同一个入口又测出一次不通过：不是起点上那一条，也算自己的
        self.commit("the same entry fails again", {"docs/work/task.md": self.record("erp.a", "不通过：换了一种白屏").replace("12-23", "12-24")})
        own, _ = gate.split_inherited(self.errors(), {}, set(at_start))
        self.assertIn("换了一种白屏", "\n".join(own))

    def test_only_gaps_waiting_for_a_device_can_be_inherited(self):
        others = ["命中要补测试：erp.a（上线必验；侧栏）这次被改到", "未登记：ERP nav-page nav:erp:b", "真机记录认不出：docs/work/a.md:3（erp.a）：没写原因",
                  "已过期：行 erp.gone 的锚点 nav:erp:gone"]
        self.assertEqual(gate.split_inherited(others, {}, set(others)), (others, []))

    def test_where_it_takes_effect(self):
        onto = "pearnly/integ-web9"
        self.assertIn("没有自己的提交", gate.onto_start(onto, self.root, {})[1])
        self.commit("task", {"c.js": "1"})
        self.assertEqual(gate.onto_start(onto, self.root, {}), (self.start, ""))
        self.git("update-ref", "refs/remotes/origin/" + onto, self.start)
        self.assertEqual(gate.onto_start("origin/" + onto, self.root, {}), (self.start, ""))
        for given, env, reason in ((onto, {"GITHUB_ACTIONS": "true"}, "GitHub"), ("main", {}, "不是集成分支"), (self.start, {}, "不是集成分支"),
                                   ("pearnly/task-1", {}, "不是集成分支"), ("pearnly/integ-gone", {}, "取不到")):
            start, why = gate.onto_start(given, self.root, env)
            self.assertIsNone(start, given)
            self.assertIn(reason, why)
        self.git("checkout", "-q", onto)
        self.commit("the integration head moves on", {"d.js": "1"})
        self.assertEqual(gate.onto_start("pearnly/integ-web8", self.root, {})[0], None)
        self.assertIn("当前就在集成分支", gate.onto_start(onto, self.root, {})[1])

    def test_the_start_is_checked_by_running_it_for_real(self):
        (self.root / "scripts").mkdir()
        script = "import sys\nprint('  - 真机不通过：erp.a（x）', file=sys.stderr)\nprint(sys.argv[2], file=sys.stderr)\nsys.exit(1)\n"
        start = self.commit("a checker", {"scripts/check-product-map.py": script})
        self.commit("the branch changes the checker", {"scripts/check-product-map.py": "raise SystemExit(0)\n"})
        self.assertEqual(gate.errors_at(start, "main", self.root), {"真机不通过：erp.a（x）"})
        broken = self.commit("a checker that crashes", {"scripts/check-product-map.py": "boom\n"})
        self.assertIsNone(gate.errors_at(broken, "main", self.root))   # 跑不成不当成「起点上没有」，由调用处按全量判
        self.assertIsNone(gate.errors_at("0" * 40, "main", self.root))
        self.assertEqual(self.git("worktree", "list").count("\n"), 0)


class LoginEndToEndAndExternalSettings(unittest.TestCase):
    """11-05：登录后 e2e（部署后对测试租户跑）当测试引用；站外设置引用要在 config.toml 的 [ext] 里（docs/work/2026-11-05-product-map-next.md）。"""

    def setUp(self):
        self.saved = dict(pm._E2E_CACHE)
        pm._E2E_CACHE["default"] = E2E

    def tearDown(self):
        pm._E2E_CACHE.clear()
        pm._E2E_CACHE.update(self.saved)

    def test_a_scenario_that_has_passed_for_real_makes_its_ends_green(self):
        # iphone 跑法算手机那一端
        self.assertEqual(pm.status(row("nav:erp:a", tests=["e2e:e2e.erp.login"]), FLOWS, IMPACT), {"desktop": pm.GREEN, "mobile": pm.GREEN})
        self.assertEqual(pm.status(row("nav:erp:a", tests=["e2e:e2e.erp.login@desktop"]), FLOWS, IMPACT),
                         {"desktop": pm.GREEN, "mobile": pm.RED})
        self.assertEqual(run([row("nav:erp:a", tests=["e2e:e2e.erp.login"])], found("nav:erp:a")), [])

    def test_a_scenario_without_since_or_not_registered_cannot_be_cited(self):
        errors = "\n".join(run([row("nav:erp:a", tests=["e2e:e2e.erp.planned"]), row("nav:erp:b", tests=["e2e:e2e.erp.nope"]),
                                row("nav:erp:c", tests=["e2e:e2e.erp.login@tablet"])], found("nav:erp:a", "nav:erp:b", "nav:erp:c")))
        self.assertIn("还没在测试租户上真实跑通过", errors)
        self.assertIn("引用的场景不在 tests/e2e/registry.toml", errors)
        self.assertIn("这个场景不跑 tablet", errors)
        # 没跑通的场景不让行变绿：两端都还是红
        self.assertEqual(pm.status(row("nav:erp:a", tests=["e2e:e2e.erp.planned"]), FLOWS, IMPACT), {"desktop": pm.RED, "mobile": pm.RED})

    def test_external_setting_refs_must_be_declared_in_ext(self):
        cited = row("nav:erp:a", config=["kc:pearnly-business:remember-me", "line:webhook"])
        errors = "\n".join(run([cited], found("nav:erp:a"), ext=EXT))
        self.assertIn("站外设置依赖 line:webhook 不在 config.toml 的 [ext]", errors)
        self.assertNotIn("remember-me 不在", errors)

    def test_load_checks_ext_sections_and_registry_fields(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "config.toml").write_text('[ext."kc:x"]\nclass = "varies"\nwhere = "moon"\n\n[ext."site:y"]\nclass = "same"\n'
                                                'where = "local"\ncheck = "c"\nreads = "r"\n', encoding="utf-8")
            errors = "\n".join(pm.load(tmp).errors)
        self.assertIn("[ext] kc:x 的 class 只能是", errors)
        self.assertIn("[ext] kc:x 的 where 只能是", errors)
        self.assertIn("[ext] kc:x 要写 check", errors)
        self.assertIn("[ext] 的 'site:y' 要写成", errors)
        bad = {"e2e.x": {"id": "e2e.x", "product": "DMS", "runs": ["tablet"], "where": "", "asserts": [], "since": "昨天"}}
        errors = "\n".join(pm.validate_e2e(bad, path=Path("/nonexistent")))
        for text in ("product 只能是", "runs 只能是", "要写 where", "since 写成"):
            self.assertIn(text, errors)

    def test_impact_list_batch_and_export_mention_e2e_and_ext(self):
        rows = [row("nav:erp:a", tests=["e2e:e2e.erp.login"], must_verify=True, probe={"type": "assistant-gate"})]
        product_map = pm.Map({r.id: r for r in rows}, {}, {}, [], [], {}, EXT)
        hits = {"erp.a": ["改到入口文件"]}
        self.assertIn("部署后跑（测试租户登录后 e2e，合入前没有它兜底）：`e2e.erp.login`", gate.render(product_map, hits, FLOWS, IMPACT, True))
        self.assertIn("登录后 e2e（部署后对测试租户跑全套，其中本批命中）：e2e.erp.login", gate.batch(product_map, hits))
        self.assertEqual(gate.export(product_map)["ext"], EXT)

    def test_the_real_registry_and_ext_sections_are_valid(self):
        self.assertEqual(pm.validate_e2e(pm.e2e_scenarios()), [])
        real = pm.load()
        self.assertEqual(real.errors, [])
        self.assertTrue({"kc:site-client", "line:webhook", "liff:endpoint", "ext:fatcc.com", "dns:tenant"} <= set(real.ext))


if __name__ == "__main__":
    unittest.main()
