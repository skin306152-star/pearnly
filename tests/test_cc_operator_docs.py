"""代录对话里每张单此刻的状态只有一处来源（frontend/assistant/src/lib/operator-docs.ts）：结果卡、写入计划卡跟着单据步骤变。

12-23 真机：停止后点「继续」录成了，单据步骤是「已录入」，下面的引导结果卡仍是「失败」——结果卡靠消息条数变了才重取，而收尾那句
是换掉旧的、并在同一条消息里，条数不变。

    python3 tests/test_cc_operator_docs.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from test_assistant_ui import run_ts  # noqa: E402
from test_cc_guide_run_ui import STUBS  # noqa: E402

CODE = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { applyEvent, initialProjection } from "@/lib/managed-agents/reducer";
import { enteredDocs, operatorDocsKey } from "@/lib/operator-docs";
import { latestGone, skippedLine } from "@/components/tool-uis/write-plan";
import { MISS_TRIES, nextPoll } from "@/lib/guide-run";

const at = (s: number) => new Date(Date.UTC(2026, 11, 23, 2, 0, s)).toISOString();
let state = initialProjection();
const feed = (...events: any[]) => { for (const event of events) state = applyEvent(state, event); };
const result = (id: string, s: number, value: object, bad: boolean) => ({ type: "agent.tool_result", id, processed_at: at(s), tool_use_id: "pop_t_d1",
  is_error: bad, content: [{ type: "text", text: JSON.stringify(value) }] });
const end = (kind: string, s: number, text: string) => ({ type: "agent.message", id: `pop_t_end_${kind}_${s}`, processed_at: at(s),
  content: [{ type: "text", text }], operator: { kind, task: "t", counts: {} } });
const key = () => operatorDocsKey(state.messages, state.progress);

feed({ type: "agent.tool_use", id: "pop_t_d1", name: "operator_document", processed_at: at(1), input: { doc_id: "P:1", ref: "A5-1" } },
  result("r1", 2, { doc_id: "P:1", state: "not_done", reason: "stopped", docnum: "" }, true), end("attention", 3, "未完成 1 张"));
const stopped = { count: state.messages.length, key: key() };
assert.equal(enteredDocs(state.messages).size, 0);
// 点了继续、又排上：指纹变（结果卡从「失败」换成在写）
const texts = () => state.messages.flatMap((m: any) => m.content.filter((p: any) => p.type === "text").map((p: any) => p.text));
assert.ok(texts().includes("未完成 1 张"));
feed({ type: "session.status_running", id: "pop_t_st_run_4", processed_at: at(4) },
  { type: "pearnly.progress", id: "pop_t_d1_q4", processed_at: at(4), tool_use_id: "pop_t_d1", done: 0, total: 0, label: "queued" });
// 正在重录：上一轮的「未完成 1 张」与这张的失败结论都撤掉（同重放），不和「录入中」并排
assert.ok(!texts().includes("未完成 1 张"));
const step = () => state.messages.flatMap((m: any) => m.content).find((p: any) => p.toolCallId === "pop_t_d1") as any;
assert.ok(step().result === undefined && !step().isError);
const queued = key();
assert.notEqual(queued, stopped.key);
// 录成：收尾那句换掉旧的、并在同一条消息里——条数不变（原来就靠它），指纹变
feed(result("r2", 6, { doc_id: "P:1", state: "saved", docnum: "RR0000679" }, false), end("finished", 7, "已录入：RR0000679"));
assert.equal(state.messages.length, stopped.count);
assert.notEqual(key(), queued);
assert.deepEqual([...enteredDocs(state.messages)], [["P:1", "RR0000679"]]);
// 收卡那条没推到、任务已停下来：服务端没列的那张收掉不画，列着的留着；别的任务、普通提问卡不动
const ask = (id: string, name = "operator_choose") => ({ type: "agent.custom_tool_use", id, name, processed_at: at(5), input: { task: "t", docs: [] } });
let cards = initialProjection();
for (const event of [ask("pop_t_round_1"), ask("pop_t_round_2"), ask("pop_x_round_1"), ask("sevt_ask", "ask_user"),
  { type: "session.status_idle", id: "pop_t_st_act_9", processed_at: at(9), stop_reason: { type: "requires_action", event_ids: ["pop_t_round_2"] } }] as any[]) cards = applyEvent(cards, event);
const closed = cards.messages.flatMap((m: any) => m.content).filter((p: any) => p.result?.text === '{"merged":true}').map((p: any) => p.toolCallId);
assert.deepEqual(closed, ["pop_t_round_1"]);
// 模型在说话（别的消息变了）不算：不为它重取
const settled = key();
feed({ type: "agent.message", id: "sevt_1", processed_at: at(8), content: [{ type: "text", text: "好的" }] });
assert.equal(key(), settled);

// 读不出的那张跳过，不把整段对话画崩
assert.equal(enteredDocs([{ content: [{ type: "tool-call", toolName: "operator_document", args: { doc_id: "P:9" }, result: { text: "{bad" } }] }]).size, 0);

// 写入计划卡：建计划时没录成、之后录成了的，按此刻的样子说；没录成的、别的跳过原因照旧
const gone = { doc_id: "P:1", ref: "A5-1", reason: "no_longer_waiting", state: "not_done", result_unknown: true };
const other = { doc_id: "P:2", reason: "left_out", reason_text: "这次不录" };
const lines = latestGone([gone, { ...gone, doc_id: "P:3" }, other], enteredDocs(state.messages)).map((doc) => skippedLine(doc).reason);
assert.ok(lines[0]!.includes("RR0000679") && lines[0] !== lines[1]);
assert.equal(lines[1], skippedLine({ ...gone, doc_id: "P:3" }).reason);
assert.equal(lines[2], "这次不录");

// 办完的卡重取那一次没取到：接着再取，次数有上限；没失败过的不排定时器
const done = { run: "g", version: 3, status: "done", result: { status: "started", wait: false, rows: [{ doc_id: "P:1", status: "failed" }] } } as any;
assert.equal(nextPoll(done, 0).kind, "none");
assert.equal(nextPoll(done, 0, 1).kind, "poll");
assert.equal(nextPoll(done, 0, MISS_TRIES).kind, "none");
(globalThis as any).done();
"""


STOPPING = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { applyEvent, applyRunStatus, initialProjection, markStopping, unmarkStopping } from "@/lib/managed-agents/reducer";
import { isStopping, progressText } from "@/lib/managed-agents/progress";

const at = (s: number) => new Date(Date.UTC(2026, 11, 23, 2, 0, s)).toISOString();
const progress = (id: string, s: number, label: string, done = 0) => ({ type: "pearnly.progress", id, processed_at: at(s), tool_use_id: "", done, total: 3, label, detail: "" });
let state = initialProjection();
const feed = (...events: any[]) => { for (const event of events) state = applyEvent(state, event); };
const text = () => progressText(state.progress.get("")!);

feed({ type: "session.status_running", id: "pop_t_run", processed_at: at(1) }, progress("pop_t_pg_entering", 1, "entering"));
assert.equal(isStopping(state), false);
// 点下去、服务端还没回话：当场换；没有整段进度的普通对话不动
const plain = applyEvent(initialProjection(), { type: "session.status_running", id: "r", processed_at: at(1) } as any);
assert.equal(markStopping(plain), plain);
state = markStopping(state);
assert.ok(isStopping(state) && text().includes("Stopping"));
// 执行电脑的页面照桥合成的进度几秒一条：张数更新，仍是正在停止（本机时钟快也一样）
feed(progress("local-b_1", 50, "entering", 1));
assert.ok(isStopping(state) && text().startsWith(progressText({ done: 1, total: 3, label: "entering" })));
// 停下了：不再说；接着继续时按新的进度来
feed({ type: "session.status_idle", id: "pop_t_idle", processed_at: at(9), stop_reason: { type: "end_turn" } });
assert.equal(isStopping(state), false);
feed({ type: "session.status_running", id: "pop_t_run2", processed_at: at(20) }, progress("local-b_x", 90, "entering"));
assert.equal(isStopping(state), false);
// 别的设备点的停止：服务端那条盖过本机合成的（本机时钟快也一样）
feed(progress("pop_t_pg_stopping", 22, "stopping"));
assert.equal(isStopping(state), true);
// 状态核对出已停下（断线期间停的、没收到那条事件）：同样不再说
for (const status of ["idle", "requires_action", "terminated"]) {
  assert.equal(isStopping(applyRunStatus(state, { status, as_of: at(100), parked: ["pop_t_c"], awaiting_approval: ["pop_t_c"], executing: [] } as any)), false, status);
}
assert.equal(isStopping(applyRunStatus(state, { status: "running", as_of: at(100) } as any)), true);
// 停止没交上：本页标的换回来（期间本机进度又来过也一样，张数留最新的）；服务端已经说了正在停止的不动
const before = { ...progress("pop_t_pg_entering2", 30, "entering"), type: "pearnly.progress" } as any;
let failed = markStopping({ ...state, isRunning: true, progress: new Map([["", before]]) });
failed = applyEvent(failed, progress("local-b_9", 95, "entering", 2) as any);
assert.ok(isStopping(failed));
failed = unmarkStopping(failed, before);
assert.ok(!isStopping(failed) && failed.progress.get("")!.done === 2);
assert.equal(isStopping(unmarkStopping(state, before)), true);
(globalThis as any).done();
"""


class OperatorDocsTests(unittest.TestCase):
    def test_stop_is_answered_at_once(self):
        run_ts(STOPPING, STUBS)
        thread = (ROOT / "frontend/assistant/src/components/assistant-ui/thread.tsx").read_text(encoding="utf-8")
        self.assertIn("disabled={stopping}", thread)
        self.assertIn("!running || stopping ||", thread)          # Esc 同停止键

    def test_cards_follow_the_document_step(self):
        run_ts(CODE, STUBS)


if __name__ == "__main__":
    unittest.main()
