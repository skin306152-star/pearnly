"""CC 写入计划卡（工具 pearnly_write_plan，``frontend/assistant/src/components/tool-uis/write-plan.tsx``）。

断言的是应有状态（12-04 真机：跳过 11 张，CC 复述只说「其余 11 张已跳过」，看不出是哪几张）：
- 这次有跳过的单：单独成卡（不收进步骤组），逐张列出单号 · 对方、日期 · 金额、原因——由页面按服务端结果确定地显示，不靠模型复述；
- 原因句用服务端给的 ``reason_text``（共用原因表），没有时按码出已有的字；内部编号（I: / P: / S:）不给人看；
- 跳过的多于先列的几张时，「显示更多」再看全；总张数按 ``skipped_count``（服务端只回前若干张时也报实数）；
- 没有跳过的：照旧是步骤组里的一行。

    python3 tests/test_cc_write_plan_card.py
"""
import sys
import unittest
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
sys.path.insert(0, ROOT + "/tests")

from test_assistant_ui import ESBUILD, NODE, run_ts  # noqa: E402
from test_cc_ask import STUBS  # noqa: E402

SRC = Path(ROOT) / "frontend/assistant/src"

PURE = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { SKIPPED_ROWS, skippedLine, skippedOf, writePlanCard, writingOf } from "@/components/tool-uis/write-plan";

const result = JSON.stringify({
  status: "ready", count: 1, documents: ["I:LI-1"], skipped_count: 7,
  skipped: [
    { doc_id: "I:LI-2", reason: "left_out", reason_text: "SKIP-TEXT", ref: "W9LO-02", party: "ACME", date: "2026-12-03", total: 214 },
    { doc_id: "I:LI-3", reason: "left_out" },
    ...[4, 5, 6, 7, 8].map((n) => ({ doc_id: `I:LI-${n}`, reason: "left_out", ref: `R-${n}` })),
  ],
});

// 读结果（走共用的 resultOf）：JSON 字串与对话里的 {text, isError}；总张数按 skipped_count（不少于列出的张数）
const found = skippedOf(result);
assert.equal(found.docs.length, 7);
assert.equal(found.count, 7);
// 对话里真实的形状：{text, isError}（JSON 在 text 里；12-04 真机只认字串时卡不出）
assert.equal(skippedOf({ text: result, isError: false }).count, 7);
assert.equal(writePlanCard({ toolName: "pearnly_write_plan", result: { text: result, isError: false } }), true);
// 做不了（nothing_to_write）也列跳过的单
const nothing = JSON.stringify({ status: "nothing_to_write", count: 0, skipped_count: 2, skipped: [{ doc_id: "I:LI-9", reason: "left_out", ref: "R-9" }, { doc_id: "I:LI-10", reason: "waiting_for_computer" }] });
assert.equal(writePlanCard({ toolName: "pearnly_write_plan", result: { text: nothing, isError: false } }), true);
assert.equal(skippedOf(JSON.stringify({ skipped: [{ doc_id: "A" }], skipped_count: 60 })).count, 60);
assert.deepEqual(skippedOf("not json"), { docs: [], count: 0 });
assert.deepEqual(skippedOf(undefined), { docs: [], count: 0 });

// 一张跳过的单：单号 · 对方、日期 · 金额、原因句照服务端
const first = skippedLine(found.docs[0]);
assert.equal(first.title, "W9LO-02 · ACME");
assert.ok(first.detail.startsWith("2026-12-03 · "), first.detail);
assert.ok(first.detail.includes("214"), first.detail);
assert.equal(first.reason, "SKIP-TEXT");
// 没有单号、没有原因句：不露内部编号，原因按码出已有的字（不是空）
const bare = skippedLine(found.docs[1]);
assert.ok(!bare.title.includes("I:LI"), bare.title);
assert.ok(bare.reason.length > 0);

// 列出过、已不在待录清单里的（no_longer_waiting）：按此刻的样子说（已入账带 Express 单号），不是「需要处理」（12-04 真机）
const gone = skippedLine({ doc_id: "I:LI-231302", reason: "no_longer_waiting", state: "saved", docnum: "HP0000099", ref: "W5NEW", party: "ACME" });
assert.equal(gone.title, "W5NEW · ACME");
assert.ok(gone.reason.includes("HP0000099"), gone.reason);

// 单独成卡：只认写入计划、只在这次有跳过时
assert.equal(writePlanCard({ toolName: "pearnly_write_plan", result }), true);
assert.equal(writePlanCard({ toolName: "pearnly_write_plan", result: JSON.stringify({ skipped: [], skipped_count: 0 }) }), false);
assert.equal(writePlanCard({ toolName: "pearnly_write_plan" }), false);
assert.equal(writePlanCard({ toolName: "pearnly_push_documents", result }), false);
assert.ok(SKIPPED_ROWS < 7);

// 12-14 J：这次要写的单逐张给（writing），总张数按 count；只有要写的、没有跳过的也单独成卡（用户看得见写哪几张）
const plan = JSON.stringify({ status: "ready", count: 7, documents: ["I:LI-1"], skipped_count: 0, skipped: [],
  writing: [{ doc_id: "I:LI-1", ref: "LT1214-OS1", party: "ACME", date: "2026-12-14", total: 171.2 }] });
const writing = writingOf({ text: plan, isError: false });
assert.equal(writing.count, 7);
assert.equal(writing.docs.length, 1);
assert.equal(skippedLine(writing.docs[0]).title, "LT1214-OS1 · ACME");
assert.equal(writePlanCard({ toolName: "pearnly_write_plan", result: plan }), true);
assert.deepEqual(writingOf("not json"), { docs: [], count: 0 });
console.log("HARNESS OK");
"""


@unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
class WritePlanCardTests(unittest.TestCase):
    def test_skipped_documents_are_read_from_the_plan_result_and_shown_one_by_one(self):
        run_ts(PURE, STUBS)

    def test_the_card_lists_every_skipped_document_and_folds_the_rest_behind_show_more(self):
        source = (SRC / "components/tool-uis/write-plan.tsx").read_text(encoding="utf-8")
        self.assertIn('slot="cc-plan-skipped"', source)
        self.assertIn('data-slot={`${slot}-doc`}', source)
        self.assertIn('slot="cc-plan-writing"', source)  # 12-14 J：这次要写的单也逐张列
        self.assertIn('t("recordNow")', source)  # 现有词条「写入」，不新增文案
        self.assertIn("co.showMore", source)
        self.assertIn("op.doc.skipped", source)  # 现有词条「已跳过」，不新增文案

    def test_the_plan_with_skips_is_its_own_card_not_folded_into_the_steps(self):
        index = (SRC / "components/tool-uis/index.tsx").read_text(encoding="utf-8")
        thread = (SRC / "components/assistant-ui/thread.tsx").read_text(encoding="utf-8")
        self.assertIn("[WRITE_PLAN]: { type: \"backend\", render: WritePlanStep }", index)
        self.assertIn("writePlanCard(part)", thread)


if __name__ == "__main__":
    unittest.main()
