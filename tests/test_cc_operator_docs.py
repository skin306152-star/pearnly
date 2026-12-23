"""代录对话里每张单此刻的状态只有一处来源（frontend/assistant/src/lib/operator-docs.ts）：结果卡、写入计划卡跟着单据步骤变。

12-23 真机：停止后点「继续」录成了，单据步骤是「已录入」，下面的引导结果卡仍是「失败」——结果卡靠消息条数变了才重取，而收尾那句
是换掉旧的、并在同一条消息里，条数不变。

    python3 tests/test_cc_operator_docs.py
"""
import datetime
import json
import random
import sys
import tempfile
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


WALKS = 300
# 一直开着的页面（逐条并推来的事件）与刚刷新的页面（并整段）：在不在跑、开着几张待答卡、各问哪几张，每一刻都一样
REPLAY = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { applyEvent, initialProjection } from "@/lib/managed-agents/reducer";
import { enteredDocs } from "@/lib/operator-docs";
import { laterRound } from "@/components/tool-uis/operator-shared";

const look = (s: any) => {
  const entered = enteredDocs(s.messages);
  const ask = (docs: any[]) => docs.filter((id) => !entered.has(id)).join(",");
  const open = s.messages.flatMap((m: any) => m.content).filter((p: any) => p.type === "tool-call"
    && ["operator_choose", "operator_resume"].includes(p.toolName) && p.result === undefined && p.run === "awaiting_approval")
    // 卡片组件的让位也算在内（operator-choose / operator-resume 的 superseded）：让位的那张不画
    .filter((p: any) => !laterRound(s.messages, p.toolCallId, String(p.args.task ?? ""), [...(p.args.docs ?? []).map((d: any) => d.doc_id)
      .filter((id: string) => !entered.has(id)), ...(p.args.stopped?.doc_ids ?? []), ...(p.args.doc_ids ?? [])]));
  return JSON.stringify({ running: s.isRunning, cards: open.map((p: any) => [p.toolName, ask((p.args.docs ?? []).map((d: any) => d.doc_id)),
    ask(p.args.stopped?.doc_ids ?? p.args.doc_ids ?? [])]) });
};
let marks = 0;
for (const walk of JSON.parse(readFileSync(__FILE__, "utf8"))) {
  let live = initialProjection(), at = 0;
  for (const mark of walk.marks) {
    for (; at < mark.at; at++) live = applyEvent(live, walk.pushed[at]);
    let fresh = initialProjection();
    for (const event of mark.full) fresh = applyEvent(fresh, event);
    assert.equal(look(live), look(fresh), `seed ${walk.seed}: ${mark.steps.join(" → ")}`);
    marks += 1;
  }
}
assert.ok(marks > __WALKS__ * 3);
(globalThis as any).done();
"""


def walk(case, seed):
    """一个任务随机走：2–4 张单随机停下（要人处理 / 已停止 / 结果不明 / 录成），随机重试、继续、迟到的回执补上单号；每次保存后记一刻。"""
    import test_express_operator_feed as feed_tests

    rnd, stopped, unknown = random.Random(seed), feed_tests.REASONS["stopped"], feed_tests.REASONS["unknown"]
    tasks, feed, state = feed_tests._env(case)
    name = tasks.create("CO-1", "2026-10", "Siam")["name"]
    tasks.message_sent(name)
    docs = [f"H-{n}" for n in range(rnd.randint(2, 4))]
    now = state["statuses"] = {doc: {"state": "queued"} for doc in docs}
    marks, steps = [], []

    def mark(what):
        steps.append(what)
        full = feed.project(state["frappe"].get_doc(feed_tests.TASK, name), None, feed_tests.TZ)
        marks.append({"steps": list(steps), "at": len(state["pushed"]), "full": full})
        state["now"] += datetime.timedelta(seconds=rnd.randint(1, 90), microseconds=1234)

    tasks.attach(name, [{"doc_id": doc, "status": "sent"} for doc in docs], {}, "CCD-1", None)
    mark("hand in")
    for _step in range(rnd.randint(3, 9)):
        rows = {row.doc_id: row for row in state["frappe"].get_doc(feed_tests.TASK, name).documents}
        by = lambda test: [doc for doc in docs if test(rows[doc])]  # noqa: E731
        opened, lost = by(lambda r: r.state == "queued"), by(lambda r: r.reason == unknown)
        held = by(lambda r: r.state == "not_done" and r.reason != unknown)
        halted = by(lambda r: r.state == "not_done" and r.reason == stopped)
        what = rnd.choice(["end"] * (3 if opened else 0) + ["retry"] * bool(held) + ["continue"] * bool(halted) + ["late"] * bool(lost) or [""])
        if what == "end":
            for doc in rnd.sample(opened, rnd.randint(1, len(opened))):
                reason = rnd.choice([feed_tests.REASONS["human"], stopped, unknown, ""])
                now[doc] = {"state": "not_done", "reason": reason} if reason else {"state": "saved", "docnum": "RR" + doc}
            tasks.settle(name)
        elif what == "late":
            now[rnd.choice(lost)] = {"state": "saved", "docnum": "RR-LATE"}
            tasks.settle(name)
        elif what == "retry":
            doc = rnd.choice(held)
            now[doc] = {"state": "queued"}
            tasks.answer(name, doc, [])
        elif what == "continue":
            now.update({doc: {"state": "queued"} for doc in halted})
            try:
                tasks.resume(name)
            except feed_tests._Throw:  # 别的单还在录、停下后没人交回过什么：还不能继续
                break
        else:
            break
        mark(f"{what} {[(r.doc_id, r.state, r.reason) for r in state['frappe'].get_doc(feed_tests.TASK, name).documents]}")
    pushed = [message["event"] if isinstance(message, dict) and message.get("event") else {"type": "none"} for _e, message, _u, _a in state["pushed"]]
    return {"seed": seed, "marks": marks, "pushed": pushed}


class OperatorDocsTests(unittest.TestCase):
    def test_the_open_page_says_what_a_reload_says_at_every_moment(self):
        """D-36（12-23 真机）：点继续录成后，开着的页面还在走、没有【重试】，刷新才对。两边都由同一份任务记录来，任何先后都该一样。"""
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "walks.json"
            file.write_text(json.dumps([walk(self, seed) for seed in range(WALKS)], ensure_ascii=False, default=str), encoding="utf-8")
            run_ts(REPLAY.replace("__FILE__", json.dumps(str(file))).replace("__WALKS__", str(WALKS)), STUBS)

    def test_stop_is_answered_at_once(self):
        run_ts(STOPPING, STUBS)
        thread = (ROOT / "frontend/assistant/src/components/assistant-ui/thread.tsx").read_text(encoding="utf-8")
        self.assertIn("disabled={stopping}", thread)
        self.assertIn("!running || stopping ||", thread)          # Esc 同停止键

    def test_cards_follow_the_document_step(self):
        run_ts(CODE, STUBS)


if __name__ == "__main__":
    unittest.main()
