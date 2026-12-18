"""定时任务表单「文件夹」格的「在电脑上选择」（用户 12-18：任何路径由用户自定义选择添加；frontend/assistant/src/lib/task-folder-pick.ts）。

守住主会话审定的几条：
1. 只在新文件夹一定会记到这条任务能用的读者下时出按钮（本机恰好一个 Express 成员且以 Express 读者出现在任务里，或没有
   Express 成员、只有一个成员且出现在读者里）；两个以上 Express 成员等认不准的情形不出按钮——不留「能点、点完必失败」的路；
2. 选完立即重取选项并选中（服务端已认）；没认时先摆临时项，按 RECHECK_MS 再取，都没到交界面提示这一格；保存前再取一次确认；
3. 任意深度：复用已授权根目录时记相对路径，显示名 = 根目录显示名 + 相对路径；同一路径在两台电脑上根目录编号相同时按电脑名分；
4. 取消不提示，桥回的失败原样给这一格（提示文字由桌面版按术语表给）；页面源码只调已有的 pick_folder、不传路径。

做法同 tests/test_cc_guide_act_order.py：源码断言 + esbuild 打包交给 node 跑（要先 npm ci --prefix frontend/assistant）。

    python3 tests/test_cc_task_folder_pick.py
"""
import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from test_assistant_ui import ESBUILD, NODE, SRC, run_ts  # noqa: E402

needs_node = unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
PAGE = SRC / "components/scheduled-tasks.tsx"
LIB = SRC / "lib/task-folder-pick.ts"

HEAD = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { canPickHere, matchPicked, pickTaskFolder, confirmPicked, RECHECK_MS } from "@/lib/task-folder-pick";
import { folderParts } from "@/lib/folder-value";

const exp = { kind: "express", channel: "cowork" } as any;
const fold = { kind: "folder", channel: "cowork" } as any;
const erp = { kind: "express", channel: "core" } as any;
const reader = (label: string, connection: string, adapter = "express", roots: any[] = []) =>
  ({ connection, reader: `dev-${label}|${connection}`, label, adapter, roots });
const binding = (extra: Record<string, string> = {}) =>
  ({ reader: "CONN-A", root_id: "r1", folder: "", label: "D:\\票据", share: "", device: "PC1", ...extra }) as any;
"""


class SourceTests(unittest.TestCase):
    def test_page_uses_the_existing_bridge_and_term(self):
        page = PAGE.read_text(encoding="utf-8")
        # 复用公司页同一个桥方法与词条，不另造选择框、不新增文案
        self.assertIn("pickFolder", page)
        self.assertIn("co.chooseOnComputer", page)
        self.assertIn("canPickHere(members, readers, deviceName)", page)
        # 保存前对没确认的选择再取一次
        self.assertRegex(page, r"folderPick && !folderPick\.confirmed[\s\S]{0,200}confirmPicked")
        # 选择途中换了推送目标：那次结果不落到表单上（审查 12-18）
        self.assertRegex(page, r"const started = target;[\s\S]{0,600}if \(!current\(\)\) return;")
        lib = LIB.read_text(encoding="utf-8")
        # 页面不把路径交给桥（pick_folder 不带参数）
        self.assertNotRegex(page + lib, re.compile(r"call\(\s*\"pick_folder\"\s*,"))


@needs_node
class PickTests(unittest.TestCase):
    def test_button_only_where_the_new_root_lands_on_a_usable_reader(self):
        run_ts(HEAD + r"""
const rs = [reader("PC1", "CONN-A"), reader("PC2", "CONN-A")];
// 一个 Express 成员（另有 ERP 通道成员不算）：本机以 Express 读者出现 → 出
assert.equal(canPickHere([exp, erp], rs, "PC1"), true);
// 本机不在这条任务的读者里（任务是另一条 Express 连接）→ 不出
assert.equal(canPickHere([exp], rs, "PC9"), false);
// 一个 Express 成员 + 一个 MR.ERP 只读文件夹成员：新文件夹记在 Express 成员下；任务读者里本机只以 MR.ERP 出现 → 不出
assert.equal(canPickHere([exp, fold], [reader("PC1", "MR-1", "mrerp")], "PC1"), false);
assert.equal(canPickHere([exp, fold], [reader("PC1", "MR-1", "mrerp"), reader("PC1", "CONN-A")], "PC1"), true);
// 两个 Express 成员：认不出记到哪条连接下 → 不出
assert.equal(canPickHere([exp, exp], rs, "PC1"), false);
// 只有一个 MR.ERP 只读文件夹成员：出现在读者里就出
assert.equal(canPickHere([fold], [reader("PC1", "MR-1", "mrerp")], "PC1"), true);
assert.equal(canPickHere([fold, fold], [reader("PC1", "MR-1", "mrerp")], "PC1"), false);
// 浏览器 / 旧桌面版（没有成员、没有电脑名）→ 不出
assert.equal(canPickHere(null, rs, "PC1"), false);
assert.equal(canPickHere([exp], rs, ""), false);
console.log("HARNESS OK");
""")

    def test_match_any_depth_and_tell_computers_apart(self):
        run_ts(HEAD + r"""
const root = { id: "r1", label: "S:\\客户A\\" };
const rs = [reader("PC1", "CONN-A", "express", [root]), reader("PC2", "CONN-A", "express", [root])];
const deep = binding({ folder: "2026\\12\\采购", device: "PC2" });
const m = matchPicked(deep, rs, true)!;
assert.equal(m.label, "PC2 · S:\\客户A\\2026\\12\\采购");
assert.deepEqual(folderParts(m.value), { reader: "dev-PC2|CONN-A", root_id: "r1", folder: "2026\\12\\采购" });
// 服务端还没收到这个根目录 → null
assert.equal(matchPicked(binding({ root_id: "r9" }), rs), null);
// 连接对不上（新文件夹记到了别的成员下）→ null
assert.equal(matchPicked(binding({ reader: "CONN-B" }), rs), null);
console.log("HARNESS OK");
""")

    def test_picked_is_selected_at_once_when_the_server_has_it(self):
        run_ts(HEAD + r"""
const rs = [reader("PC1", "CONN-A", "express", [{ id: "r1", label: "D:\\票据" }])];
let reloads = 0;
const waits: number[] = [];
const out = await pickTaskFolder({
  pick: async () => ({ ok: true, binding: binding(), name: "票据", created: true, reported: true }) as any,
  reload: async () => { reloads++; return rs; },
  wait: async (ms) => { waits.push(ms); },
});
assert.equal(out.kind, "picked");
assert.equal((out as any).confirmed, true);
assert.equal(reloads, 1);
assert.deepEqual(waits, []);
assert.equal(folderParts((out as any).option.value).reader, "dev-PC1|CONN-A");
console.log("HARNESS OK");
""")

    def test_recheck_order_when_the_quick_report_was_lost(self):
        run_ts(HEAD + r"""
const later = [reader("PC1", "CONN-A", "express", [{ id: "r1", label: "D:\\票据" }])];
const steps: string[] = [];
let reloads = 0;
// 前两次取选项还没有这个根目录，第三次（第二次重取）有了
const out = await pickTaskFolder({
  pick: async () => { steps.push("pick"); return ({ ok: true, binding: binding(), name: "票据", created: true, reported: false }) as any; },
  reload: async () => { reloads++; steps.push(`reload${reloads}`); return reloads >= 3 ? later : [reader("PC1", "CONN-A")]; },
  wait: async (ms) => { steps.push(`wait${ms}`); },
  progress: (shown) => { steps.push(`show:${shown.confirmed}`); },
});
assert.deepEqual(steps, ["pick", "reload1", "show:false", `wait${RECHECK_MS[0]}`, "reload2", `wait${RECHECK_MS[1]}`, "reload3"]);
assert.equal((out as any).confirmed, true);

// 都没到：交回未确认（界面在这一格提示）；保存前再取一次确认，到了就用正式值
reloads = 0;
const never = await pickTaskFolder({
  pick: async () => ({ ok: true, binding: binding(), name: "票据", created: true, reported: false }) as any,
  reload: async () => { reloads++; return [reader("PC1", "CONN-A")]; },
  wait: async () => {},
});
assert.equal((never as any).confirmed, false);
assert.equal(reloads, 1 + RECHECK_MS.length);
// 临时项的值只带成员连接（服务端按根目录认电脑）
assert.deepEqual(folderParts((never as any).option.value), { reader: "CONN-A", root_id: "r1", folder: "" });
assert.equal(await confirmPicked(binding(), { reload: async () => [reader("PC1", "CONN-A")] }), null);
assert.equal(await confirmPicked(binding(), { reload: async () => { throw new Error("offline"); } }), null);
const ok = await confirmPicked(binding(), { reload: async () => later });
assert.equal(folderParts(ok!.value).reader, "dev-PC1|CONN-A");
console.log("HARNESS OK");
""")

    def test_cancel_and_failure(self):
        run_ts(HEAD + r"""
let reloads = 0;
const reload = async () => { reloads++; return []; };
assert.deepEqual(await pickTaskFolder({ pick: async () => ({ ok: false, cancelled: true }) as any, reload }), { kind: "cancelled" });
assert.deepEqual(await pickTaskFolder({ pick: async () => null, reload }), { kind: "cancelled" });
const failed = await pickTaskFolder({
  pick: async () => ({ ok: false, code: "too_broad", message: "不能选择整个磁盘或系统文件夹。" }) as any, reload,
});
assert.deepEqual(failed, { kind: "failed", message: "不能选择整个磁盘或系统文件夹。" });
assert.equal(reloads, 0);
console.log("HARNESS OK");
""")


if __name__ == "__main__":
    unittest.main()
