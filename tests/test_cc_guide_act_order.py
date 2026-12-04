"""引导卡的提交排队、只认不比卡上旧的回包（frontend/assistant/src/lib/guide-act.ts，所有引导卡共用）。

12-04 真机（窗口5 接手 3，单据卡先填票面）：第一次点「确定」时刚填的那一行明细和合计被清空。测试机日志：改格逐个落定，
每次改格后都有一次按事件的取卡；取卡与提交的回包谁先到不定，旧的一份能把新票面盖回去。修法：
- 取卡与提交的回包都过同一道：版本比卡上旧的不换上；
- 提交一个接一个发，发的时候拿此刻卡上那一版（失焦的改格后面紧跟「确定」：确定用改完的版本与复核指纹）；
- 前一次没收下（拒收、改过、已停、等锁超时）或出错，排在后面的不再发；
- 改格不置忙（格子失焦时「确定」照旧能点）。

做法同 tests/test_assistant_ui.py：源码断言 + 用 esbuild 打包交给 node 跑的行为检查（要先 npm ci --prefix frontend/assistant）。

    python3 tests/test_cc_guide_act_order.py
"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from test_assistant_ui import ESBUILD, NODE, SRC, run_ts  # noqa: E402

needs_node = unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")

HARNESS_HEAD = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { createGuideActs } from "@/lib/guide-act";

const v = (version: number, extra: Record<string, unknown> = {}) => ({ run: "r1", business: "b", status: "reviewing", version, ...extra }) as any;
const shown: any[] = [];
const busy: boolean[] = [];
const settled: any[] = [];
const failed: unknown[] = [];
const acts = createGuideActs({
  show: (view) => shown.push(view), busy: (b) => busy.push(b),
  settled: (next) => settled.push(next), failed: (e) => failed.push(e),
});
// 可以由测试决定何时回包的一次调用
const later = () => { let done!: (view: any) => void; const p = new Promise<any>((r) => { done = r; }); return { p, done }; };
const tick = () => new Promise((r) => setTimeout(r, 0));
"""


@needs_node
class GuideActOrderTests(unittest.TestCase):
    def test_an_older_view_never_covers_a_newer_one(self):
        run_ts(HARNESS_HEAD + r"""
acts.accept(v(3, { tag: "改格前" }));
// 改格的回包（版本 4，带刚填的明细）先到，按事件的取卡（发出时还是版本 3）后到
const edit = later();
const done = acts.act(() => edit.p, true);
await tick();
edit.done(v(4, { tag: "改完" }));
await done;
assert.equal(acts.current()!.version, 4);
assert.equal(acts.accept(v(3, { tag: "旧取卡" })), false);
assert.equal(acts.current()!.tag, "改完");
assert.deepEqual(shown.map((s) => s.tag), ["改格前", "改完"]);
// 同一版本（等待中再取、后台状态换了）照旧换上
assert.equal(acts.accept(v(4, { tag: "同版再取" })), true);
// 提交的回包比卡上旧（取卡已经拿到更新的）也不换上，但仍交给 settled（拒收文案等照旧处理）
const confirm = later();
const d2 = acts.act(() => confirm.p);
await tick();
acts.accept(v(6, { tag: "取卡更新" }));
confirm.done(v(5, { tag: "确定回包" }));
await d2;
assert.equal(acts.current()!.tag, "取卡更新");
assert.equal(settled.at(-1).tag, "确定回包");
console.log("HARNESS OK");
""")

    def test_confirm_waits_for_the_cell_edit_and_uses_its_version(self):
        run_ts(HARNESS_HEAD + r"""
acts.accept(v(7, { review: { seen: "旧指纹" } }));
const sent: string[] = [];
const edit = later();
// 格子失焦提交（quiet：不置忙），紧接着点「确定」
const e = acts.act((now) => { sent.push(`edit@${now.version}`); return edit.p; }, true);
assert.deepEqual(busy, []);
const c = acts.act(async (now) => { sent.push(`confirm@${now.version}:${now.review.seen}`); return v(now.version + 1, { status: "confirmed" }); });
assert.deepEqual(busy, [true]);
await tick();
// 改格还没回包：确定没发
assert.deepEqual(sent, ["edit@7"]);
edit.done(v(8, { review: { seen: "新指纹" } }));
await e; await c;
assert.deepEqual(sent, ["edit@7", "confirm@8:新指纹"]);
assert.equal(acts.current()!.status, "confirmed");
assert.deepEqual(busy, [true, false]);
console.log("HARNESS OK");
""")

    def test_confirm_first_sends_cells_changed_but_not_yet_sent(self):
        # 12-04 真机 C2：手机触屏点「写入」不一定让输入框失焦，最后一改没交；确定前提交层先把登记的格子交掉、再用改完的版本确认
        run_ts(HARNESS_HEAD + r"""
acts.accept(v(3, { review: { seen: "s3" } }));
const sent: string[] = [];
const edit = (field: string) => () => { void acts.act(async (now) => { sent.push(`${field}@${now.version}`); return v(now.version + 1, { review: { seen: `s${now.version + 1}` } }); }, true); };
acts.draft("D1:lines.0.description", edit("description"));
acts.draft("D1:lines.0.qty", edit("qty"));
acts.draft("D1:lines.0.qty", null);   // 这一格自己交了（失焦 / 回车）：撤销登记，不会再交一次
await acts.act(async (now) => { sent.push(`confirm@${now.version}:${now.review.seen}`); return v(now.version + 1); });
assert.deepEqual(sent, ["description@3", "confirm@4:s4"]);
// 交过就清掉：下一次确定不再交
await acts.act(async (now) => { sent.push(`again@${now.version}`); return v(now.version + 1); });
assert.deepEqual(sent.slice(2), ["again@5"]);
// 改格（quiet）本身不触发别的格先交
acts.draft("D1:doc_no", edit("doc_no"));
await acts.act(async (now) => { sent.push(`cell@${now.version}`); return v(now.version + 1); }, true);
assert.deepEqual(sent.slice(3), ["cell@6"]);
console.log("HARNESS OK");
""")

    def test_a_refused_or_failed_call_drops_what_was_queued_behind_it(self):
        run_ts(HARNESS_HEAD + r"""
acts.accept(v(1));
const sent: string[] = [];
for (const outcome of ["refused", "changed", "stopped", "busy"]) {
  const e = acts.act(async (now) => { sent.push(`edit-${outcome}`); return v(now.version, { outcome }); }, true);
  const c = acts.act(async (now) => { sent.push(`confirm-${outcome}`); return v(now.version + 1); });
  await e; await c;
}
assert.deepEqual(sent, ["edit-refused", "edit-changed", "edit-stopped", "edit-busy"]);
// 出错同样不再发后面的；之后新点的照常发
const e = acts.act(async () => { throw new Error("网络断了"); }, true);
const c = acts.act(async () => { sent.push("confirm-after-error"); return v(9); });
await e; await c;
assert.equal(failed.length, 1);
assert.ok(!sent.includes("confirm-after-error"));
await acts.act(async (now) => { sent.push(`again@${now.version}`); return v(now.version + 1); });
assert.equal(sent.at(-1), "again@1");
assert.equal(busy.at(-1), false);
console.log("HARNESS OK");
""")


class GuideActWiringTests(unittest.TestCase):
    def test_every_guide_card_goes_through_the_shared_layer(self):
        card = (SRC / "components/tool-uis/guide-run-card.tsx").read_text(encoding="utf-8")
        review = (SRC / "components/tool-uis/guide-review.tsx").read_text(encoding="utf-8")
        operator = (SRC / "components/tool-uis/guide-operator.tsx").read_text(encoding="utf-8")
        self.assertIn("acts.current ??= createGuideActs({", card)
        # 取卡也过同一道（不直接 setView）
        self.assertIn("void viewGuide(run.run).then((next) => { acts.current?.accept(next); }", card)
        self.assertNotIn("viewGuide(run.run).then(setView", card)
        self.assertIn("void acts.current?.act(call, options?.quiet);", card)
        # 卡片里没有按点击那一刻的版本发的提交
        for source in (card, review, operator):
            self.assertNotIn("act(() =>", source)
            self.assertIn("type Act = GuideAct;", source)
        # 改格不置忙；确定用发的那一刻的版本与复核指纹
        self.assertEqual(review.count("editGuide(now.run, "), 2)
        self.assertEqual(review.count("now.version), { quiet: true });"), 2)
        self.assertIn("confirmGuide(now.run, now.version, seen === undefined ? undefined : docSeen(now) ?? seen)", review)
        # 改了没提交的格子登记到提交层（两种格子都登记），卡片外面挂上登记入口
        self.assertEqual(review.count("usePendingCell("), 2)
        self.assertIn("<GuideDrafts.Provider value={drafts}>", card)
        self.assertIn("acts.current?.draft(key, flush)", card)


if __name__ == "__main__":
    unittest.main()
