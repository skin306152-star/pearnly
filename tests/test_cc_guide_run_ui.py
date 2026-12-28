"""按表单的引导卡（引导式分支 3 前端 F1–F5，A2 线 G1）：组件吃服务端 ``run.view()`` 的形状，值交回的形状同服务端 ``steps.value_problem``。

断言的是应有状态：
- 何时算答好：单选要有码、多选 / 交文件要非空、金额多选每行是正数且不超上限（声明 ``zero`` 时 0 也算）、分摊合计等于总额
  （题目没带总额时取本卡金额多选那一步的合计）、月份 / 日期 / 时刻（HH:MM 24 小时）/ 数字 / 文字、子题要答的都答了；
- 交回的形状：金额两位小数只带填了的、数字去空白、子题只带答了的；开头的值只有答过的，推荐只标徽章不预选；
- 等读取时退避再取（3、5、8、13 秒……封顶 30 秒），有次数上限；结束 / 失效 / 上下文变了（stale）只剩一行；
- 退回的题：卡停在第一道退回的题；
- 菜单：按声明的 order 排、菜单字用服务端翻好的、没给退回第 1 期的三个；
- 替身引擎（展示页用的）照约定走完收款整条：选客户 → 发票在读 → 勾发票 → 方式 + 凭证 → 复核 → 写入 → 排队 → 已入账；版本不对回 changed；
- 卡在四种语言下都画得出来（问 / 复核 / 结果 / 失效），只用标准组件与令牌。

    python3 tests/test_cc_guide_run_ui.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend/assistant/src"
sys.path.insert(0, str(ROOT / "tests"))

from test_assistant_ui import ESBUILD, NODE, run_ts  # noqa: E402
from test_cc_ask import STUBS as ASK_STUBS  # noqa: E402

# 复核 / 题卡引了第 1 期引导卡（→ 提问卡 → 会话控制器、快捷键 → profile 用 Vite 的 import.meta.glob）：同第 1 期卡的测试桩掉
STUBS = ASK_STUBS


def read(rel):
    return (SRC / rel).read_text(encoding="utf-8")


LOGIC = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { answeredOk, firstPosition, initialValue, isClosed, isWaiting, resultProgress, splitTotal, toSend, WAIT_TRIES, waitDelay,
  type GuideQuestion } from "@/lib/guide-run";
import { menuOf, businessName, useBusiness } from "@/lib/business";
import { followsLedgers, guidePlacement, LATE_DELAY, MISS_TRIES, nextPoll, READING_TRIES, readingWait, retryInsteadOfWrite, waitSignal, wakesOn, waitsOnPerson, waitTries } from "@/lib/guide-run";
import { NEAR_BOTTOM_PX, NearBottom, revealTop } from "@/lib/follow-scroll";

const q = (input: string, extra: Partial<GuideQuestion> = {}): GuideQuestion =>
  ({ key: input, input: input as GuideQuestion["input"], rule: "always", tier: "how", title: input, required: true, ...extra });

// 单选 / 多选 / 交文件
assert.equal(answeredOk(q("choice"), "2100883"), true);
assert.equal(answeredOk(q("choice"), ""), false);
assert.equal(answeredOk(q("multi"), []), false);
assert.equal(answeredOk(q("file"), ["UPL-1"]), true);
// 金额多选：上限、0
const inv = q("amounts", { options: [{ code: "IV1", max: "1000.00" }] });
assert.equal(answeredOk(inv, [{ code: "IV1", amount: "600" }]), true);
assert.equal(answeredOk(inv, [{ code: "IV1", amount: "1000.01" }]), false);
assert.equal(answeredOk(inv, [{ code: "IV1", amount: "0" }]), false);
assert.equal(answeredOk({ ...inv, zero: true }, [{ code: "IV1", amount: "0" }]), true);
// 分摊：题目带总额用它，否则用本卡金额多选的合计
const split = q("split", { options: [{ code: "cash" }, { code: "transfer:KB" }] });
const all = [inv, split];
assert.equal(splitTotal(split, all, { amounts: [{ code: "IV1", amount: "600" }] }), "600.00");
assert.equal(splitTotal({ ...split, total: "50.00" }, all, {}), "50.00");
// 没带合计时带正负号：勾了的抵减单（选项 negative）从合计里扣，不是加上（12-03，原来 600 + 100 = 700）
const credit = q("amounts", { options: [{ code: "IV1", max: "1000.00" }, { code: "SR1", max: "300.00", negative: true }] });
const picked = { amounts: [{ code: "IV1", amount: "600" }, { code: "SR1", amount: "100" }] };
assert.equal(splitTotal(split, [credit, split], picked), "500.00");
// 抵过头：合计是负数（差额退给客户）
assert.equal(splitTotal(split, [credit, split], { amounts: [{ code: "IV1", amount: "100" }, { code: "SR1", amount: "300" }] }), "-200.00");
// 已答的那一题（本卡值里没有、只在答案里）：按键找到同名题的选项照样带符号；本卡没有那一题时只能各行相加
assert.equal(splitTotal(split, [{ ...credit, key: "invoices" }, split], { invoices: picked.amounts }), "500.00");
assert.equal(splitTotal(split, [split], { invoices: picked.amounts }), "700.00");
assert.equal(answeredOk(split, [{ code: "cash", amount: "100" }, { code: "transfer:KB", amount: "500" }], "600.00"), true);
assert.equal(answeredOk(split, [{ code: "cash", amount: "100" }], "600.00"), false);
// 一格输入
assert.equal(answeredOk(q("time"), "09:30"), true);
assert.equal(answeredOk(q("time"), "24:00"), false);
assert.equal(answeredOk(q("time"), "9:30"), false);
assert.equal(answeredOk(q("month"), "2026-13"), false);
assert.equal(answeredOk(q("date"), "2026-02-29"), false);
assert.equal(answeredOk(q("number"), " 12.5 "), true);
// 子题
const subs = q("questions", { questions: [
  { key: "kind", input: "choice", title: "k", required: true, options: [{ code: "sales", name: "s" }] },
  { key: "from", input: "time", title: "t", required: false },
] });
assert.equal(answeredOk(subs, { kind: "sales" }), true);
assert.equal(answeredOk(subs, { kind: "other" }), false);
assert.equal(answeredOk(subs, { kind: "sales", from: "25:00" }), false);
assert.equal(answeredOk(subs, {}), false);

// 交回的形状
assert.deepEqual(toSend(inv, [{ code: "IV1", amount: "1,000" }, { code: "IV2", amount: "" }]), [{ code: "IV1", amount: "1000.00" }]);
assert.equal(toSend(q("number"), " 12 "), "12");
assert.deepEqual(toSend(subs, { kind: "sales", from: "" }), { kind: "sales" });

// 开头的值：只有答过的；推荐（preselected）只标徽章、不预选（用户口径 11-16）
assert.equal(initialValue(q("choice", { value: "A", preselected: "B" })), "A");
assert.equal(initialValue(q("choice", { preselected: "B" })), undefined);
assert.equal(initialValue(q("choice", { tier: "whether", preselected: "B" })), undefined);

// 金额多选只有一项可答：服务端给的 prefill 先填上、能直接交；答过的照答过的（12-22）
const one = q("amounts", { options: [{ code: "IV1", amount: "160.50", max: "160.50" }], prefill: [{ code: "IV1", amount: "160.50" }] });
assert.deepEqual(initialValue(one), [{ code: "IV1", amount: "160.50" }]);
assert.equal(answeredOk(one, initialValue(one)), true);
assert.deepEqual(initialValue({ ...one, value: [{ code: "IV1", amount: "10.00" }] }), [{ code: "IV1", amount: "10.00" }]);

// 等待退避有上限
assert.deepEqual([0, 1, 2, 3].map(waitDelay), [3000, 5000, 8000, 13000]);
assert.equal(waitDelay(20), 30000);
// 12-14 第二车：一次写 22 张，取满次数时最后两张还在写、停在「录入中」：又有一张有结论就重新算取的次数（按已有结论的张数）
const rowsOf = (...states) => ({ result: { status: "started", wait: true, rows: states.map((status, i) => ({ doc_id: `H${i}`, status })) } });
assert.equal(resultProgress(rowsOf("entered", "queued", "queued")), 1);
assert.equal(resultProgress(rowsOf("entered", "failed", "held", "queued")), 3);
assert.equal(resultProgress({ result: { status: "done" } }), -1);
assert.equal(resultProgress(null), -1);
assert.ok(WAIT_TRIES > 0 && WAIT_TRIES <= 20);
const asking = { run: "R", business: "collection", status: "asking", version: 1 };
assert.equal(isWaiting({ ...asking, card: { questions: [q("amounts", { wait: true })], decided: [], ready: false } }), true);
assert.equal(isWaiting({ ...asking, stale: true, card: { questions: [q("amounts", { wait: true })], decided: [], ready: false } }), false);
assert.equal(isWaiting({ ...asking, status: "confirmed", result: { status: "queued", wait: true } }), true);
// 结束 / 失效
assert.equal(isClosed({ status: "expired" }), true);
assert.equal(isClosed({ status: "cancelled" }), true);
assert.equal(isClosed({ status: "asking", stale: true }), true);
assert.equal(isClosed({ status: "reviewing" }), false);
// 退回的题
assert.equal(firstPosition([q("customer"), q("amounts")], { amounts: { reason: "over_collected" } }), 1);
assert.equal(firstPosition([q("customer")], undefined), 0);

// 菜单：按 order 排、服务端的字；没给退回老三个
const offered = { chat: ["collection", "recon", "purchase"], operator: [], forms: ["collection", "recon"],
  labels: { recon: "对账" }, order: { recon: 1, collection: 2, purchase: 3 } };
assert.deepEqual(menuOf(offered, "chat"), ["recon", "collection", "purchase"]);
assert.deepEqual(menuOf({ chat: ["sales", "purchase"], operator: [] }, "chat"), ["sales", "purchase"]);
useBusiness.setState({ offered });

// 引导卡按时间插进对话：排在开始时刻之后的第一条消息前面，比所有消息都晚的为 ""（末尾）
const at = (m: number) => new Date(Date.UTC(2026, 10, 16, 10, m));
const msgs = [{ id: "m1", createdAt: at(0) }, { id: "m2", createdAt: at(5) }, { id: "m3", createdAt: at(10) }];
const placed = guidePlacement([{ run: "A", startedAt: at(3).toISOString() }, { run: "B", startedAt: at(12).toISOString() }, { run: "C", startedAt: "" }], msgs);
assert.equal(placed.get("A"), "m2");
assert.equal(placed.get("B"), "");
assert.equal(placed.get("C"), "");
// 12-03 引导式一步接一步往下走：开着的（等人答 / 复核）不管哪时开始都排在末尾——点业务开卡、之后上传与 CC 的说明，卡都在它们下面
const open = guidePlacement([{ run: "O", startedAt: at(3).toISOString(), status: "reviewing" },
  { run: "Q", startedAt: at(3).toISOString(), status: "asking" }], msgs);
assert.equal(open.get("O"), "");
assert.equal(open.get("Q"), "");
// 已结束的按用户最后一次动它的时刻（确定在 m2 之后）排，没有回落开始时刻
const done = guidePlacement([{ run: "D", startedAt: at(3).toISOString(), actedAt: at(7).toISOString(), status: "done" },
  { run: "E", startedAt: at(3).toISOString(), status: "done" }], msgs);
assert.equal(done.get("D"), "m3");
assert.equal(done.get("E"), "m2");
// 11-26 不回归：待处理在 m1 之后被点确定（acted 2 分），后台在 12 分才写完；它开出来的销售引导 4 分开始、还开着
// —— 待处理排在 m2 前面，销售引导在末尾（不会跑到待处理上面）
const pending = guidePlacement([{ run: "P", startedAt: at(1).toISOString(), actedAt: at(2).toISOString(), status: "done" },
  { run: "S", startedAt: at(4).toISOString(), actedAt: at(4).toISOString(), status: "reviewing" }], msgs);
assert.equal(pending.get("P"), "m2");
assert.equal(pending.get("S"), "");

// 换到新的一步滚到眼前（lib/follow-scroll.ts revealTop）：整张看得见不动；放得下贴着输入框上沿；放不下卡顶露在上沿下面
const box = { scrollTop: 0, scrollHeight: 2000, clientHeight: 800, topCover: 40, bottomCover: 120 };
assert.equal(revealTop({ ...box, scrollTop: 1200, cardTop: 1500, cardHeight: 300 }), null);          // 1240..1880 里看得全
assert.equal(revealTop({ ...box, scrollTop: 400, cardTop: 1500, cardHeight: 300 }), 1120);            // 卡底 1800 + 120 - 800
assert.equal(revealTop({ ...box, scrollTop: 400, cardTop: 1100, cardHeight: 900 }), 1060);            // 放不下：卡顶 1100 - 40
assert.equal(revealTop({ ...box, scrollTop: 0, cardTop: 1900, cardHeight: 300, scrollHeight: 2000 }), 1200); // 不超过最底下
// 在不在底部附近按滚动事件记：卡变高（scrollHeight 变大）之前在底部，就还算在底部
const listeners: Record<string, () => void> = {};
const vp = { scrollTop: 1200, scrollHeight: 2000, clientHeight: 800,
  addEventListener: (type: string, fn: () => void) => { listeners[type] = fn; }, removeEventListener: () => {} } as any;
const watcher = NearBottom.of(vp);
assert.equal(NearBottom.of(vp), watcher);
assert.equal(watcher.near, true);
vp.scrollHeight = 2600;               // 新的一步画出来，内容变高：没有滚动事件，还算在底部
assert.equal(watcher.near, true);
vp.scrollTop = 600; listeners.scroll(); // 用户往上翻
assert.equal(watcher.near, false);
assert.equal(NEAR_BOTTOM_PX, 120);
// 复核里有等电脑读账套的单（12-03）：卡片过一会儿再取；读到了、复核不再带 wait 就停
const reviewing = { run: "R", business: "purchase", status: "reviewing", version: 3 };
assert.equal(isWaiting({ ...reviewing, review: { rows: [], held: [], seen: "", ready: false, wait: true } } as any), true);
assert.equal(isWaiting({ ...reviewing, review: { rows: [], held: [], seen: "", ready: false } } as any), false);
assert.equal(READING_TRIES > WAIT_TRIES, true);
// 要人处理的等待（CC 桌面版不在线读不了科目表，12-14 实验栈）：不转圈，但悄悄隔 30 秒再取、按长的那档，电脑上线后卡片自己变可写
const offline = { rows: [], held: [], seen: "", ready: false, waiting: [{ reason: "waiting_for_computer", text: "CC 桌面版不在线", docs: ["D1"], wait: false }] };
assert.equal(isWaiting({ ...reviewing, review: offline } as any), false);
assert.equal(waitsOnPerson({ ...reviewing, review: offline } as any), true);
assert.equal(waitTries({ ...reviewing, review: offline } as any), READING_TRIES);
assert.equal(waitsOnPerson({ ...reviewing, review: { ...offline, waiting: [] } } as any), false);
assert.equal(waitsOnPerson({ ...reviewing, status: "cancelled", review: offline } as any), false);
// 有单在等电脑而一张都写不了（12-14 用户：「都不是重试按钮，且无法点击」）：主按钮换成能点的「重试」，不留灰着的「写入」
assert.equal(retryInsteadOfWrite({ ...reviewing, review: offline } as any), true);
assert.equal(retryInsteadOfWrite({ ...reviewing, review: { ...offline, ready: true } } as any), false);   // 有能写的照常「写入」
assert.equal(retryInsteadOfWrite({ ...reviewing, review: { ...offline, waiting: [] } } as any), false);
// 结果卡上排着、等人把电脑打开才写的行：同样悄悄再取，写完卡片自己变「已入账」
assert.equal(waitsOnPerson({ ...reviewing, status: "done", result: { status: "started", wait: false, rows: [{ doc_id: "D1", status: "queued", wait: false }] } } as any), true);
assert.equal(waitsOnPerson({ ...reviewing, status: "done", result: { status: "started", wait: false, rows: [{ doc_id: "D1", status: "entered" }] } } as any), false);
// 识别中要多久等多久（12-20 线上：70 页 22 分钟读完，卡取满 40 次约 18 分钟停在 63/70、出「重试」）：不封顶，期限归服务端识别队列
assert.equal(waitTries({ ...reviewing, uploads: { wait: true, files: [] } } as any), Number.POSITIVE_INFINITY);
assert.equal(waitTries({ ...reviewing, card: { questions: [q("amounts", { wait: true })], decided: [], ready: false } } as any), WAIT_TRIES);
// 结果卡在等电脑读账套（读回；账套被独占时服务端自己再读几轮，12-16）：按长的那档，读完卡片自己换；逐张写入的结果也按长档（12-19）
assert.equal(waitTries({ ...reviewing, status: "done", result: { status: "queued", wait: true, reason_text: "x" } } as any), READING_TRIES);
// 12-19 真机：逐张写入的结果也按长档（电脑一张要几分钟才回结论，取 12 次约 4 分钟就停、停下的那张一直是「录入中」）
assert.equal(waitTries({ ...reviewing, status: "done", result: { status: "started", wait: true, rows: [{ doc_id: "D1", status: "queued" }] } } as any), READING_TRIES);
// ── 账套名单变了（12-22）：开着的卡跟着再取，办完 / 取消 / 失效的不动 ──
for (const status of ["asking", "reviewing"]) assert.equal(followsLedgers({ run: "R", business: "purchase", status, version: 1 } as any), true);
for (const status of ["done", "confirmed", "failed", "cancelled", "expired"]) assert.equal(followsLedgers({ run: "R", business: "purchase", status, version: 1 } as any), false);
assert.equal(followsLedgers({ run: "R", business: "purchase", status: "asking", version: 1, stale: true } as any), false);
assert.equal(followsLedgers({ run: "R", business: "purchase", status: "done", version: 1,
  result: { status: "queued", rows: [{ doc_id: "D", status: "queued", wait: false }] } } as any), true);   // 等人开电脑的结果
assert.equal(followsLedgers(null), false);
// ── 长识别（12-20 线上 70 页油票）：卡片的取卡计划 nextPoll ──
const readingView = (done: number, extra: any = {}) => ({ run: "R", business: "purchase", status: "asking", version: 2, stage: "reading",
  source: "documents", card: { version: 2, source: "documents", ready: false, decided: [], questions: [], wait: true },
  uploads: { wait: true, files: [{ batch: "OCR-1", state: "reading", pages_done: done, page_count: 70 }] }, ...extra }) as any;
assert.equal(readingWait(readingView(63)), true);
assert.equal(readingWait({ ...readingView(63), stale: true }), false);
// 取过上百次（远过原来 40 次 ≈ 18 分钟的上限）还在读：照样过 30 秒再取，不给「重试」
for (const tries of [0, 5, READING_TRIES, READING_TRIES + 1, 200]) {
  const plan = nextPoll(readingView(63), tries);
  assert.equal(plan.kind, "poll", `tries ${tries}`);
}
assert.deepEqual(nextPoll(readingView(63), 200), { kind: "poll", delay: 30000 });
// 页面在后台：不排定时器（回到前台马上取、推送照收）
assert.deepEqual(nextPoll(readingView(63), 3, 0, true), { kind: "paused" });
// 取卡连着失败（网络断了）：失败也接着排，连着 MISS_TRIES 次才停下给「重试」
assert.equal(nextPoll(readingView(63), 3, MISS_TRIES - 1).kind, "poll");
assert.equal(nextPoll(readingView(63), 3, MISS_TRIES).kind, "gave_up");
// 打开对话第一次取卡就没取到（还没有卡）：隔一会儿再取，连着 MISS_TRIES 次才停下给「重试」
assert.equal(nextPoll(null, 0).kind, "none");
assert.equal(nextPoll(null, 1, 1).kind, "poll");
assert.equal(nextPoll(null, 12, MISS_TRIES).kind, "gave_up");
// 读完：服务端出题卡（不再 wait），不再取
const asked = { ...readingView(70), stage: "asking", uploads: { wait: false, files: [{ batch: "OCR-1", state: "done", documents: 176 }] },
  card: { version: 2, source: "documents", ready: false, decided: [], questions: [q("choice")] } } as any;
assert.equal(nextPoll(asked, 200).kind, "none");
// 别的等待照旧封顶：题的选项在读取满 WAIT_TRIES 次给「重试」；在后台也照旧取（只有不封顶的识别在后台停）
const optionWait = { ...asking, card: { questions: [q("amounts", { wait: true })], decided: [], ready: false } } as any;
assert.equal(nextPoll(optionWait, WAIT_TRIES - 1, 0, true).kind, "poll");
assert.equal(nextPoll(optionWait, WAIT_TRIES).kind, "gave_up");
// 单据结果卡取满次数后每 LATE_DELAY 再取一次（M14）；页面在后台不排（回来马上取），连着取不到的不再对着出错的接口取；有了结论就不取
const writing = (status: string) => ({ ...reviewing, status: "done", result: { status: "started", wait: status === "queued", rows: [{ doc_id: "D1", status }] } }) as any;
assert.deepEqual(nextPoll(writing("queued"), READING_TRIES + 50), { kind: "gave_up", delay: LATE_DELAY });
assert.deepEqual(nextPoll(writing("queued"), READING_TRIES, 0, true), { kind: "gave_up" });
assert.deepEqual(nextPoll(writing("queued"), READING_TRIES, MISS_TRIES), { kind: "gave_up" });
assert.deepEqual(nextPoll(writing("entered"), READING_TRIES + 50), { kind: "none" });
// 出题、复核的卡取一次要整张重判，取满就停
assert.deepEqual(nextPoll(optionWait, WAIT_TRIES + 50), { kind: "gave_up" });
assert.deepEqual(nextPoll({ ...reviewing, review: offline } as any, READING_TRIES + 50), { kind: "gave_up" });
assert.deepEqual(nextPoll({ ...reviewing, review: offline } as any, 0), { kind: "poll", delay: 30000 });
assert.equal(nextPoll({ ...reviewing, review: offline } as any, READING_TRIES).kind, "gave_up");
// 真进展换掉取的次数：多读了几页、换段（识别中 → 复核等电脑读账套）都算，同一版同一状态里也分得开
assert.notEqual(waitSignal(readingView(56)), waitSignal(readingView(63)));
assert.equal(waitSignal(readingView(63)), waitSignal(readingView(63)));
const reviewWait = { ...readingView(70), stage: "review", uploads: { wait: false, files: [{ batch: "OCR-1", state: "done", documents: 176 }] },
  review: { rows: [], held: [], seen: "", ready: false, wait: true, waiting: [{ reason: "waiting_for_computer", text: "x", docs: ["D1"], wait: true }] } } as any;
assert.notEqual(waitSignal(readingView(70)), waitSignal(reviewWait));
assert.notEqual(waitSignal(rowsOf("entered", "queued") as any), waitSignal(rowsOf("entered", "entered") as any));
assert.equal(waitSignal(null), "");
const rechecking = (checked: number) => readingView(70, { uploads: { wait: true, files: [{ batch: "OCR-1", state: "reading", pages_done: 70,
  page_count: 70, checked, to_check: 19 }] } });
assert.notEqual(waitSignal(rechecking(3)), waitSignal(rechecking(4)));
// 识别推送：只认这张卡在等的那份；读完了、别的批次的不取
assert.equal(wakesOn(readingView(63), { kind: "cowork.invoice", reference: "OCR-1", pages_done: 64 }), true);
assert.equal(wakesOn(readingView(63), { kind: "cowork.invoice", reference: "OCR-9", status: "succeeded" }), false);
assert.equal(wakesOn(readingView(63), {}), true);
assert.equal(wakesOn(asked, { reference: "OCR-1", status: "succeeded" }), false);
assert.equal(wakesOn(null, { reference: "OCR-1" }), false);
assert.equal(businessName("recon"), "对账");
assert.equal(businessName("collection"), "Collection");
assert.equal(businessName("unknown_biz"), "unknown_biz");
(globalThis as any).done();
"""

FLOW = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { fixtureTransport as t, seed } from "@/kit/guide-run-fixtures";

const run = seed("collection");
let v = await t.view(run);
assert.equal(v.status, "asking");
assert.deepEqual(v.card!.questions.map((x) => x.key), ["customer"]);
assert.equal(v.card!.questions[0].search, true);
assert.deepEqual(v.card!.decided.map((x) => x.key), ["company", "day", "book"]);
const page = await t.search(run, "customer", "ทุ่งกุลา", 0);
assert.deepEqual(page.options.map((o) => o.code), ["2100883"]);
// 版本不对：changed，不收
v = await t.answer(run, { customer: "2100883" }, 99);
assert.equal(v.outcome, "changed");
v = await t.answer(run, { customer: "2100883" }, v.version);
assert.equal(v.card!.questions[0].key, "invoices");
assert.equal(v.card!.questions[0].wait, true);                  // 第一次取：在读
v = await t.view(run);
assert.equal(v.card!.questions[0].wait, undefined);              // 再取：有了
assert.equal(v.card!.questions[0].options!.length, 4);   // 三张发票 + 一张减项单（SR6900007）
v = await t.answer(run, { invoices: [{ code: "IV6900123", amount: "10700.00" }] }, v.version);
assert.deepEqual(v.card!.questions.map((x) => x.key), ["methods"]);
v = await t.answer(run, { methods: [{ code: "transfer:KB", amount: "10700.00" }] }, v.version);
assert.deepEqual(v.card!.questions.map((x) => x.key), ["voucher"]);   // 选了转账才问凭证
v = await t.answer(run, { voucher: ["UPL-1"] }, v.version);
assert.equal(v.status, "reviewing");
assert.equal(v.review!.total, "10700.00");
assert.equal(v.review!.tables![0].rows[0].code, "IV6900123");
v = await t.confirm(run, v.version);
assert.equal(v.status, "confirmed");
assert.equal(v.result!.status, "queued");
assert.equal(v.result!.wait, true);
v = await t.view(run);
assert.equal(v.status, "done");
assert.equal(v.result!.docnum, "RE6911-0042");
v = await t.cancel(seed("collection"));
assert.equal(v.status, "cancelled");
(globalThis as any).done();
"""

# 长识别（12-20 线上：70 页油票 CC 引导 22 分钟读完，前 63 页约 12.5 分钟，最后 7 页约 9.5 分钟）：卡片按 nextPoll 取卡（定时器按它排，
# 有了真进展 waitSignal 次数从头算，同 guide-run-card.tsx），服务端是替身、按模拟的时钟答。断言应有状态：
# - 识别超过原来的等待上限（40 次 ≈ 18 分钟）后才读完：卡一直在取、不给「重试」，读完 30 秒内变成题卡；
# - 进行中刷新（重新挂上这张卡）：接着同一次的真进度往下取，读完同样变题卡；已读完再刷新：第一取就是题卡、不再取；
# - 只取卡（guide_view），不交文件、不作答：不会再识别一次、不再扣费；
# - 识别真失败：服务端回交文件段、列原因，卡不再取、没有「重试」（「重试」只在取卡连着失败时出）。
LONG_READ = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { isWaiting, LATE_DELAY, nextPoll, READING_TRIES, setGuideTransport, viewGuide, waitDelay, waitSignal, type GuideView } from "@/lib/guide-run";

const MIN = 60_000;
const DONE_AT = 22 * MIN;            // 19:29:09 发出 → 19:51 读完
let now = 0;
let fail = false;                    // 识别真失败的那一份
let late = 0;                        // 写入的结果这时刻才有
let broken = 0;                      // 接下来几次取卡失败（网络断了）
let brokenFrom = Number.POSITIVE_INFINITY;   // 这时刻以后一直取不到
const calls: string[] = [];
const pagesAt = (t: number) => Math.min(63, Math.floor(t / (12.5 * MIN / 9)) * 7);   // 每段 7 页，前 9 段约 12.5 分钟，最后一段到读完
function server(): GuideView {
  const base = { run: "GR-1", business: "purchase", status: "asking", version: 2, source: "documents" } as const;
  if (late) {
    const written = now >= late;
    return { ...base, status: "done", stage: "result", result: { status: written ? "done" : "started", wait: !written,
      rows: [{ doc_id: "D1", status: written ? "entered" : "queued" }] } } as any;
  }
  if (fail && now >= 3 * MIN) {
    return { ...base, stage: "files", uploads: { wait: false, files: [{ batch: "OCR-1", state: "failed", reason_text: "อ่านไฟล์ไม่ได้" }] },
             card: { version: 2, ready: false, decided: [], questions: [{ key: "documents", input: "file", rule: "always", tier: "how", title: "", required: true }] } } as any;
  }
  if (now < DONE_AT) {
    return { ...base, stage: "reading", card: { version: 2, ready: false, decided: [], questions: [], wait: true },
             uploads: { wait: true, files: [{ batch: "OCR-1", state: "reading", pages_done: pagesAt(now), page_count: 70 }] } } as any;
  }
  return { ...base, stage: "asking", uploads: { wait: false, files: [{ batch: "OCR-1", state: "done", documents: 176 }] },
           card: { version: 2, ready: false, decided: [], questions: [{ key: "ledger|x", input: "choice", rule: "always", tier: "how", title: "", required: true }] } } as any;
}
const refuse = (name: string) => async () => { calls.push(name); throw new Error(`${name} must not be called`); };
setGuideTransport({
  view: async (run: string) => {
    calls.push(`view:${run}`);
    if (broken > 0 || now >= brokenFrom) { broken = Math.max(0, broken - 1); throw new Error("network"); }
    return server();
  },
  start: refuse("start"), answer: refuse("answer"), confirm: refuse("confirm"), edit: refuse("edit"), reopen: refuse("reopen"),
  follow: refuse("follow"), cancel: refuse("cancel"), search: refuse("search"), files: () => null,
} as any);

/** 挂上这张卡（打开 / 刷新对话）到 until：同卡片的循环，回最后一版、有没有给「重试」、读完那一版是几时拿到的。 */
async function mount(until: number) {
  let tries = 0, misses = 0, gaveUp = false, turnedAt = -1;
  let view: GuideView | null = null;
  const load = async () => {
    try { const next = await viewGuide("GR-1"); misses = 0; if (!view || waitSignal(next) !== waitSignal(view)) tries = 0; view = next; }
    catch { misses += 1; }
  };
  await load();
  while (now < until) {
    if (view && !isWaiting(view) && turnedAt < 0) turnedAt = now;
    const plan = nextPoll(view, tries, misses);
    if (plan.kind === "gave_up") gaveUp = true;
    const delay = (plan as { delay?: number }).delay;
    if (delay === undefined) break;
    now += delay;
    tries += 1;
    await load();
  }
  if (view && !isWaiting(view) && turnedAt < 0) turnedAt = now;
  return { view: view as GuideView | null, gaveUp, turnedAt };
}

// 原来的上限只够这么久：40 次取卡约 18 分钟（< 22 分钟）
const oldCap = Array.from({ length: READING_TRIES }, (_, i) => waitDelay(i)).reduce((a, b) => a + b, 0);
assert.ok(oldCap < DONE_AT && oldCap > 15 * MIN, `old cap ${oldCap}`);

// 1) 从发出一直开着：读到 63/70 后最后一段 9 分多钟没有页数变化、总共 22 分钟，卡不停、不给重试，读完 30 秒内变题卡
let r = await mount(40 * MIN);
assert.equal(r.gaveUp, false);
assert.equal(r.view?.stage, "asking");
assert.ok(r.turnedAt >= DONE_AT && r.turnedAt <= DONE_AT + 30_000, `turned at ${r.turnedAt}`);
assert.ok(calls.every((c) => c.startsWith("view:")), calls.join(","));

// 2) 进行中刷新（15 分钟时重开对话）：第一取就是同一次的真进度，接着取到读完
now = 15 * MIN; calls.length = 0;
r = await mount(40 * MIN);
assert.equal(r.gaveUp, false);
assert.equal(r.view?.stage, "asking");
assert.ok(r.turnedAt <= DONE_AT + 30_000);
assert.ok(calls.every((c) => c === "view:GR-1"));

// 3) 读完以后刷新：第一取就是题卡，只取这一次
now = 30 * MIN; calls.length = 0;
r = await mount(40 * MIN);
assert.equal(r.view?.stage, "asking");
assert.deepEqual(calls, ["view:GR-1"]);

// 4) 中途网络断了几次（少于 MISS_TRIES）：照样接着取到读完，不给重试；一直断才给（点了也只是再取卡）
now = 5 * MIN; calls.length = 0; broken = 5;
r = await mount(40 * MIN);
assert.equal(r.gaveUp, false);
assert.equal(r.view?.stage, "asking");
now = 5 * MIN; brokenFrom = 8 * MIN;
r = await mount(40 * MIN);
assert.equal(r.gaveUp, true);
assert.equal(r.view?.stage, "reading");
brokenFrom = Number.POSITIVE_INFINITY;

// 4b) 写入的结果 60 分钟后才有（电脑排着队、中间没有进展），页面一直开着不动：次数用完给「重试」，之后隔久一点再取，结果到了卡自己换（M14）
now = 0; calls.length = 0; late = 60 * MIN;
r = await mount(70 * MIN);
assert.equal(r.gaveUp, true);
assert.equal((r.view?.result as any)?.rows[0].status, "entered");
assert.ok(r.turnedAt >= late && r.turnedAt <= late + LATE_DELAY, `late result at ${r.turnedAt}`);
assert.ok(calls.length < READING_TRIES + 30, `views ${calls.length}`);
late = 0;

// 5) 识别真失败：卡回到交文件、列出原因，不再取、不给「重试」
now = 0; fail = true; calls.length = 0;
r = await mount(40 * MIN);
assert.equal(r.gaveUp, false);
assert.equal(r.view?.stage, "files");
assert.equal(isWaiting(r.view), false);
assert.ok(calls.every((c) => c === "view:GR-1"));
(globalThis as any).done();
"""


RENDER = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server.browser";
import { GuideRunView } from "@/components/tool-uis/guide-run-card";
import { fixtureTransport as t, seed } from "@/kit/guide-run-fixtures";

const html = async (name: string) => renderToStaticMarkup(createElement(GuideRunView,
  { view: await t.view(seed(name)), sessionId: "S", busy: false, failure: "", act: () => {} }));
const ask = await html("collection");
assert.match(ask, /data-slot="cc-guide-run"/);
assert.match(ask, /data-slot="cc-guide-question"[^>]*data-key="customer"/);
assert.match(ask, /data-slot="cc-guide-search"/);
assert.match(ask, /data-slot="cc-guide-decided"/);
assert.match(ask, /data-slot="cc-askq-next"/);
const back = await html("collection-returned");
assert.match(back, /data-slot="cc-guide-returned"/);
const review = await html("review");
assert.match(review, /data-slot="cc-guide-review"/);
assert.match(review, /data-slot="cc-guide-confirm"/);
const gone = await html("expired");
assert.match(gone, /data-ended/);
assert.doesNotMatch(gone, /<button/);                            // 失效只剩一行，不能点
const inputs = await html("inputs");
assert.match(inputs, /data-input="month"/);
console.log(JSON.stringify({ ended: gone.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim() }));
(globalThis as any).done();
"""

DOCS = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { canEdit, cellValue, isDocResult, isDocReview, refusedText, type DocRow } from "@/lib/guide-run";
import { askQuestionsOf, guideAnswersOf } from "@/components/tool-uis/guide-card";
import { answered, resultFrom } from "@/components/tool-uis/ask-shared";
import { fixtureTransport as t, seed } from "@/kit/guide-run-fixtures";

// 可改的格：行上带 editable 照它（明细按列 lines.*.<列>）；没带按 review.EDITABLE（表头八格 + 明细四列）
const face = { doc_no: "A", party_name: "P", party_tax: "", party_branch: "", date: "2026-11-03", subtotal: "1", vat: "0.07", total: "1.07",
  lines: [{ description: "x", qty: "1", unit_price: "1", amount: "1" }] };
const row: DocRow = { doc_id: "D", face, marks: [], cells: {}, blocking: [], editable: ["doc_no", "lines.*.qty"] };
assert.equal(canEdit(row, "doc_no"), true);
assert.equal(canEdit(row, "total"), false);
assert.equal(canEdit(row, "lines.0.qty"), true);
assert.equal(canEdit(row, "lines.0.amount"), false);
assert.equal(canEdit({ ...row, editable: undefined }, "total"), true);
assert.equal(canEdit({ ...row, editable: undefined }, "lines.0.amount"), true);
assert.equal(canEdit({ ...row, editable: undefined }, "lines.0.bogus"), false);
assert.equal(cellValue(face, "lines.0.description"), "x");
assert.equal(cellValue(face, "total"), "1.07");

// 按单据整条（替身）：交文件 → 识别中 → 第 1 期题卡 → 复核（改一格、算出来的格拒）→ 指纹不对回 changed → 写入 → 每张一行
const run = seed("purchase");
let v = await t.view(run);
assert.equal(v.source, "documents");
assert.equal(v.stage, "files");
assert.equal(v.card!.questions[0].input, "file");
v = await t.answer(run, { documents: ["UPL-1", "UPL-2"] }, v.version);
assert.equal(v.stage, "reading");
assert.equal(v.uploads!.wait, true);
assert.deepEqual(v.uploads!.files.map((f) => f.state), ["reading", "reading"]);
v = await t.view(run);
assert.equal(v.stage, "asking");
assert.equal((v.card!.questions[0] as any).kind, "payment");          // 第 1 期卡的形状
v = await t.answer(run, { answers: [{ key: "pay|D-1", value: "credit" }] }, v.version);
assert.equal(v.stage, "review");
assert.ok(isDocReview(v.review));
const review = v.review as any;
assert.deepEqual(review.rows.map((r: any) => r.doc_id), ["D-1", "D-2"]);
assert.deepEqual(review.rows[1].blocking, ["doc_no"]);                // 没单号：这一张这次不写
assert.ok(review.rows[1].marks.includes("number"));
v = await t.edit(run, "D-1", "total", "9", v.version);
assert.equal(v.outcome, "refused");                                    // 算出来的格不收
assert.ok(Object.values(v.refused!)[0]);
v = await t.edit(run, "D-1", "lines.0.qty", "12", v.version);
const d1 = (v.review as any).rows[0];
assert.equal(d1.face.subtotal, "1200.00");
assert.equal(d1.face.total, "1284.00");
v = await t.confirm(run, v.version, "old-seen");
assert.equal(v.outcome, "changed");                                    // 复核看到的样子变了：不写
v = await t.confirm(run, v.version, (v.review as any).seen);
assert.ok(isDocResult(v.result));
assert.deepEqual((v.result as any).rows.map((r: any) => r.status), ["queued", "held"]);
assert.equal(v.result!.wait, true);
v = await t.view(run);
assert.deepEqual((v.result as any).rows.map((r: any) => r.status), ["entered", "held"]);
assert.equal((v.result as any).rows[0].docnum, "PO6911-0007");

// 表单复核点一行回那一步：那一步与之后的答案作废，回到问
const back = seed("review");
let r = await t.view(back);
r = await t.reopen(back, "invoices", r.version);
assert.equal(r.status, "asking");
assert.equal(r.card!.questions[0].key, "invoices");
// 结果里的追问（N1b）：答了重算结果
const fol = seed("follow");
let f = await t.view(fol);
assert.equal((f.result as any).questions[0].key, "fee");
f = await t.follow(fol, { fee: "5310" }, f.version);
assert.equal((f.result as any).questions, undefined);

// 拒绝原因只显示服务端翻好的字：引擎 {键: {code, text}}、documents 的 refused_text；只有码时不给人看
assert.equal(refusedText({ refused: { invoices: { code: "over_collected", text: "已被收" } } }, "invoices"), "已被收");
assert.equal(refusedText({ refused: { total: "computed" }, refused_text: { total: "自动计算" } }), "自动计算");
assert.equal(refusedText({ refused: { total: "computed" } }), "");

// 选项带 entry（A3）：交「码:数」，没填数不算答好
const card = { questions: [{ key: "unit|D-1|0", kind: "unit", tier: "how", title: "u",
  options: [{ code: "same", label: "S" }, { code: "factor", label: "F", entry: { input: "number", min_exclusive: "0" } }] }], decided: [] } as any;
const [q] = askQuestionsOf(card);
const state = { labels: ["F"], other: null, entries: { F: "0" } };
assert.equal(answered(state, q), false);                                // 不大于 0
assert.equal(answered({ ...state, entries: { F: "6" } }, q), true);
const result = resultFrom([q], [{ ...state, entries: { F: "6" } }]);
assert.deepEqual(guideAnswersOf(card, result), [{ key: "unit|D-1|0", value: "factor:6" }]);
assert.deepEqual(guideAnswersOf(card, resultFrom([q], [{ labels: ["S"], other: null }])), [{ key: "unit|D-1|0", value: "same" }]);

// 表单复核里逐行可改的表（P3 预扣税）：改错被拒带译文，改对写进行里、问题句消失
const wht = seed("wht");
let w = await t.view(wht);
const table = (w.review as any).tables[0];
assert.ok(table.columns.length && table.rows[1].editable.payee_tax_id);
w = await t.edit(wht, "W-2", "payee_tax_id", "123", w.version);
assert.equal(w.outcome, "refused");
assert.ok(refusedText(w, "payee_tax_id"));
w = await t.edit(wht, "W-2", "payee_tax_id", "9999999999999", w.version);
assert.equal((w.review as any).tables[0].rows[1].cells.payee_tax_id, "9999999999999");
assert.deepEqual((w.review as any).tables[0].rows[1].issues, []);

// 代录开始前（A4）：operator 块、事实行、做不做的「再录一次」
const opRun = seed("operator");
const ov = await t.view(opRun);
assert.equal((ov.operator as any).login, undefined);                  // 登录不在回包里（页面问本机 CC 桌面版）
assert.equal(ov.operator!.targets[0].computer, "ACC-PC01");
assert.ok(Object.values(ov.card!.facts!).flat().length > 0);
assert.ok((ov.card!.questions as any[]).some((x) => x.kind === "again" && x.tier === "whether" && !x.preselected));
(globalThis as any).done();
"""

RENDER2 = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server.browser";
import { GuideRunView } from "@/components/tool-uis/guide-run-card";
import { fixtureTransport as t, seed } from "@/kit/guide-run-fixtures";

const html = async (name: string, steps: (n: string, v: any) => Promise<any> = async (_n, v) => v) => {
  const run = seed(name);
  const view = await steps(run, await t.view(run));
  return renderToStaticMarkup(createElement(GuideRunView, { view, sessionId: "S", busy: false, failure: "", act: () => {} }));
};
const files = await html("purchase");
assert.match(files, /data-input="file"/);
assert.match(files, /data-slot="cc-guide-add-file"/);
const reading = await html("purchase-reading");
assert.match(reading, /data-slot="cc-guide-uploads"/);
const asking = await html("purchase-asking", async (n) => { await t.view(n); return t.view(n); });
assert.match(asking, /data-slot="cc-guide-card"/);                    // 第 1 期那张卡
const review = await html("purchase-review");
// 一张都写不了、有单在等电脑（CC 桌面版不在线读不了科目表）：主按钮是能点的「重试」，没有灰着的「写入」
const offlineReview = await html("purchase-review", async (_n, v) => ({ ...v, review: { ...v.review, ready: false,
  waiting: [{ reason: "waiting_for_computer", text: "CC 桌面版不在线", docs: ["I:1"], wait: false }] } }));
assert.match(offlineReview, /data-slot="cc-guide-retry"/);
assert.doesNotMatch(offlineReview, /data-slot="cc-guide-confirm"/);
assert.doesNotMatch(offlineReview, /data-slot="cc-guide-retry"[^>]*disabled/);
assert.match(review, /data-source="documents"/);
assert.match(review, /data-blocking="true"/);
assert.match(review, /data-mark="number"/);
assert.match(review, /data-field="total"[^>]*data-readonly/);               // 算出来的格只读
assert.match(review, /data-slot="cc-guide-confirm"/);
// 会怎么写进账本（12-24）：只读的几行，明细那一句写在那一行下面；旧服务端没有就不画
const written = await html("purchase-review", async (_n, v) => ({ ...v, review: { ...v.review, rows: [{ ...v.review.rows[0],
  effect: { head: [{ key: "account", label: "ACC", value: "5301 · Fuel" }], lines: ["P1 · Ice"] } }] } }));
assert.match(written, /data-effect="account"/);
assert.match(written, /5301 · Fuel/);
assert.match(written, /data-slot="cc-guide-line-effect">P1 · Ice/);
assert.doesNotMatch(review, /data-effect=/);
// 票面单位（12-24）：写了就在数量旁边；不能改的是只读字，能改的（Cowork）是输入框、没写也给；没写又不能改、旧记录没有这一格的不摆
const unitOf = async (given: any, editable: string[]) => (await html("purchase-review", async (_n, v) => ({ ...v, review: { ...v.review,
  rows: [{ ...v.review.rows[0], editable, face: { ...v.review.rows[0].face, lines: [given] } }] } }))).match(/<[^>]*data-field="lines\.0\.unit"[^>]*>[^<]*/)?.[0] ?? "";
const printed = { description: "A", qty: "10", unit_price: "1", amount: "10" };
assert.match(await unitOf({ ...printed, unit: "ถุง" }, []), /<span[^>]*data-readonly[^>]*>ถุง/);
assert.match(await unitOf({ ...printed, unit: "ถุง" }, ["lines.0.unit"]), /<input[^>]*value="ถุง"/);
assert.match(await unitOf({ ...printed, unit: "" }, ["lines.0.unit"]), /<input/);
assert.equal(await unitOf({ ...printed, unit: "" }, []), "");
assert.equal(await unitOf(printed, ["lines.0.unit"]), "");
const allow = await html("allow");
assert.match(allow, /data-slot="cc-card-head">[^<]*[?？]/);               // 标题栏是问句（consent_title）
assert.match(allow, /data-slot="cc-card-foot"/);                        // 同一套卡片脚（拒绝 / 允许）
const follow = await html("follow");
assert.match(follow, /download="recon-2026-10.xlsx"/);
assert.match(follow, /data-slot="cc-guide-follow"/);
const opHead = await html("operator");
assert.match(opHead, /data-slot="cc-card-head">[^<]*ACC-PC01/);          // 卡头 = 写入 公司 · 账套 · 电脑（同一张卡的头）
assert.match(opHead, /data-slot="cc-guide-fact"/);
const whtHtml = await html("wht");
assert.match(whtHtml, /data-slot="cc-guide-table"/);
assert.match(whtHtml, /data-slot="cc-guide-issue"/);
assert.match(whtHtml, /<select[^>]*data-field="form"/);                 // 选项类的格是原生下拉
const formReview = await html("review");
assert.match(formReview, /data-slot="cc-guide-back"[^>]*data-step="invoices"/);
// 识别那一行用真数（12-14 用户：70 页的文件十来分钟一直「识别中 0/1」）：多页文件写读到第几页（同代录上传卡片那句），
// 还没读完一页只写共几页；识别完写识别出几张票，不按份数
const { GuideUploadsLine } = await import("@/components/tool-uis/guide-review");
const { run: words } = await import("@/i18n");
const line = (uploads: any) => renderToStaticMarkup(createElement(GuideUploadsLine, { uploads })).replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
assert.equal(line({ wait: true, files: [{ batch: "B1", state: "reading", pages_done: 12, page_count: 70 }] }), words.readingPages(12, 70));
assert.equal(line({ wait: true, files: [{ batch: "B1", state: "reading", pages_done: 0, page_count: 70 }] }), words.readingTotal(70));
assert.equal(line({ wait: true, files: [{ batch: "B1", state: "reading" }] }), words.reading);
// 各页都读完、在逐页重读（12-20 线上：最后约 9 分钟停在 63/70）：写重读到第几页；还有别的份没读完的照旧写读到第几页
assert.equal(line({ wait: true, files: [{ batch: "B1", state: "reading", pages_done: 70, page_count: 70, checked: 3, to_check: 19 }] }),
             words.checkingPages(3, 19));
assert.equal(line({ wait: true, files: [{ batch: "B1", state: "reading", pages_done: 70, page_count: 70, checked: 3, to_check: 19 },
  { batch: "B2", state: "reading", pages_done: 2, page_count: 10 }] }), `${words.readingPages(72, 80)} 0/2`);
assert.equal(line({ wait: true, files: [{ batch: "B1", state: "reading", pages_done: 5, page_count: 10 }, { batch: "B2", state: "done", documents: 3 }] }),
             `${words.readingPages(5, 10)} 1/2`);
assert.equal(line({ wait: false, files: [{ batch: "B1", state: "done", documents: 4 }] }), words.read(4));
// 一份 25 页读出 25 张：「已识别 25 张」，不带「1/1」（12-14 实验栈：显示成「已识别 1 张 1/1」）
assert.equal(line({ wait: false, files: [{ batch: "B1", state: "done", documents: 25 }] }), words.read(25));
assert.equal(line({ wait: false, files: [{ batch: "B1", state: "done", documents: 2 }, { batch: "B2", state: "done", documents: 3 }] }), words.read(5));
// 全都没识别成（12-14 实验栈识别失败后卡停在「识别中」）：只列原因，不写「已识别 0 张」；卡回到交文件（服务端 stage files）
assert.equal(line({ wait: false, files: [{ batch: "B1", state: "failed", reason_text: "读不了这份文件" }] }), "读不了这份文件");
console.log(JSON.stringify({ allow: allow.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim(), review: review.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim().slice(0, 400) }));
(globalThis as any).done();
"""


@unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
class GuideRunBehaviourTests(unittest.TestCase):
    def test_values_waiting_menu_logic(self):
        run_ts(LOGIC, stubs=STUBS)

    def test_a_long_reading_card_waits_it_out_and_resumes_after_reload(self):
        run_ts(LONG_READ, stubs=STUBS)

    def test_the_fixture_engine_walks_the_whole_collection(self):
        run_ts(FLOW, stubs=STUBS)

    def test_the_card_draws_in_four_languages(self):
        words = {"zh": "已失效", "th": "หมดอายุ", "en": "Expired", "ja": "期限切れ"}
        for lang, word in words.items():
            with self.subTest(lang=lang):
                # 快捷键提示经 shortcut → lib/desktop → lib/profile（Vite 的 import.meta.glob）：同别的页面测试桩掉 profile
                out = run_ts(RENDER, lang=lang, stubs=STUBS)
                self.assertIn(word, out)


    def test_documents_review_edit_confirm_and_follow(self):
        run_ts(DOCS, stubs=STUBS)

    def test_review_allow_and_result_draw_in_four_languages(self):
        words = {"zh": ("允许", "拒绝", "税号"), "th": ("อนุญาต", "ปฏิเสธ", "เลขประจำตัวผู้เสียภาษี"), "en": ("Allow", "Deny", "Tax ID"),
                 "ja": ("許可", "拒否", "納税者番号")}
        for lang, expect in words.items():
            with self.subTest(lang=lang):
                out = run_ts(RENDER2, lang=lang, stubs=STUBS)
                for word in expect:
                    self.assertIn(word, out)


class GuideRunSourceTests(unittest.TestCase):
    def test_a_card_that_stopped_polling_while_still_waiting_offers_retry(self):
        # 12-14 主会话：题的选项在读、识别中这类等待取满次数后，不留一个不转也不能点的卡——给「重试」，与复核卡的「重试」同一机制
        card = read("components/tool-uis/guide-run-card.tsx")
        self.assertIn("gaveUp && isWaiting(view) && !retryInsteadOfWrite(view)", card)
        self.assertIn('slot: "cc-guide-retry", label: t("retry")', card)
        self.assertIn("tries.current = 0; misses.current = 0; setGaveUp(false); load(); } }];", card)
        # 回到窗口时还在等的卡再取一次、次数从头算
        self.assertIn('document.addEventListener("visibilitychange", back)', card)

    def test_a_reading_card_follows_the_recognition_queue_push_and_the_shared_poll_plan(self):
        # 12-20 线上 70 页油票：卡取满次数停在 63/70，后台读完卡也不变。卡按共用的取卡计划排定时器（识别中不封顶），
        # 有了真进展次数从头算，识别推送（pearnly_ocr_work，只推提交人）来了这张卡在等的那份就马上取
        card = read("components/tool-uis/guide-run-card.tsx")
        self.assertIn('const plan = nextPoll(view, tries.current, misses.current, document.visibilityState === "hidden");', card)
        self.assertIn("const progressKey = `${view?.version ?? \"\"}|${view?.status ?? \"\"}|${waitSignal(view)}`;", card)
        # 次数在排下一次之前清（同一次画出来里先排后清的话，取满次数的那一版会先判停下）
        effect = card[card.index("if (progressKey !== counted.current) {"):]
        self.assertLess(effect.index("tries.current = 0;"), effect.index("const plan = nextPoll("))
        self.assertIn('onSiteEvent("pearnly_ocr_work", (data) => {', card)
        self.assertIn("if (timer || !wakesOn(viewRef.current, data)) return;", card)
        # 第一次取卡慢（一百多张票的卡要十几秒，12-22 实测）：卡的位置转圈，取不到给「重试」，不留空白
        self.assertIn("if (!slow || !OPEN_STEP.has(run.status)) return null;", card)
        self.assertIn('{gaveUp ? <CardFoot busy={busy} buttons={retry} /> : <Spinner />}', card)
        # 取卡失败也接着排（失败时卡片不变）
        self.assertIn('(err) => { misses.current += 1; setMissed((n) => n + 1); reportCaught(err, "guide-view"); }', card)
        self.assertNotIn("waitTries(view)", card)

    def test_only_standard_parts_and_tokens(self):
        for rel in ("components/tool-uis/guide-run-card.tsx", "components/tool-uis/guide-review.tsx", "components/tool-uis/guide-inputs.tsx",
                    "components/business-icon.tsx"):
            src = read(rel)
            self.assertNotRegex(src, r"#[0-9a-fA-F]{3,6}\b", rel)        # 不写死颜色
            self.assertNotRegex(src, r"\b\d+px\b", rel)                  # 不写死尺寸
            self.assertNotIn("style={{", src, rel)
        card = read("components/tool-uis/guide-run-card.tsx")
        for part in ('from "@/components/ui/questionnaire"', 'from "@/components/ui/button"', 'from "@/components/ui/collapsible"'):
            self.assertIn(part, card)
        self.assertNotIn("<button", card)

    def test_only_waits_that_heal_by_themselves_spin(self):
        # 12-03 B 下半截：电脑没开 / 要更新 CC 桌面版这类等待组服务端带 wait: false，只列原因不转圈；旧服务端不带时照旧转圈
        review = read("components/tool-uis/guide-review.tsx")
        self.assertIn("{props.polling && group.wait !== false ? <Spinner /> : null}", review)
        self.assertIn("wait?: boolean; state?: string", read("lib/guide-run.ts"))

    def test_the_pending_ask_says_why_a_document_waits(self):
        # 12-03 B 下半截：待处理里在等电脑的单先说原因句再给「推送」；只有码的（ERP express.*）不给人看
        shared = read("components/tool-uis/ask-shared.ts")
        self.assertIn("export function waitingOfCheck(reply: unknown): string[]", shared)
        self.assertIn("!/^[a-z0-9_.:-]+$/.test(text)", shared)
        pending = read("components/pending.tsx")
        self.assertIn("setWaits(waitingOfCheck(reply));", pending)
        after = pending[pending.index('data-slot="cc-pending-waiting"'):]
        self.assertIn('data-slot="cc-pending-push"', after[:600])  # 原因句之后紧跟「推送」

    def test_values_come_only_from_the_card(self):
        # 写账的值只来自卡片上的选择与填写：交回走 toSend（码、文件 id、卡上填的数），不拼显示的字
        card = read("components/tool-uis/guide-run-card.tsx")
        self.assertIn("given[question.key] = toSend(question, values[question.key])", card)
        self.assertIn("answerGuide(now.run, given, now.version, view.ledger)", card)  # 发的那一刻卡上的版本（lib/guide-act.ts，12-04）
        inputs = read("components/tool-uis/guide-inputs.tsx")
        self.assertIn("onChange(code)", inputs)                         # 单选交码
        self.assertIn("guideFiles(sessionId)", inputs)                  # 文件 id 来自本对话的文件

    def test_operator_head_asks_the_local_desktop_for_the_express_login(self):
        # A4 更正（ERP 直写窗口 11-16）：Express 登录服务端拿不到，卡头照旧问本机 CC 桌面版；「设置」authorizeHere 后再问、重取
        head = read("components/tool-uis/guide-operator.tsx")
        self.assertIn("let askLogin: () => Promise<Login> = loginHere;", head)
        self.assertIn("if (await authorizeHere()) setLogin(await askLogin());", head)
        self.assertIn("return viewGuide(view.run);", head)
        self.assertNotIn("block.login", head)

    def test_idle_composer_keeps_send_and_allow_cards_ask_a_question(self):
        # 主会话 11-16 更正（守用户 11-08「模型空闲就是发送，模型在工作就是停止」）：引导开着时空闲的输入框照旧是发送键，
        # 不出停止键、Esc 不结束引导；退出靠用户说「不做了」由服务端结束（卡读回失效）。允许式标题栏是 consent_title
        thread = read("components/assistant-ui/thread.tsx")
        self.assertNotIn("guideStop", thread)
        # 取消引导只在业务菜单选中那一项的「×」上（用户 11-17 菜单定稿②），输入框与 Esc 不碰引导
        menu = thread[thread.index("const BusinessMenu: FC"):thread.index("\n};", thread.index("const BusinessMenu: FC"))]
        self.assertEqual(thread.count("cancelGuide("), menu.count("cancelGuide("))
        self.assertEqual(menu.count("cancelGuide("), 1)
        self.assertIn("<AuiIf condition={(s) => !s.thread.isRunning || !s.composer.isEmpty}>{send}</AuiIf>", thread)
        review = read("components/tool-uis/guide-review.tsx")
        self.assertIn("title={view.consent_title || businessName(view.business)}", review)

    def test_unknown_result_status_is_not_shown_as_a_result(self):
        # 主会话 11-17：不认识的状态不兜底成已写入，也不把服务端的原始码给人看
        review = read("components/tool-uis/guide-review.tsx")
        self.assertIn('{STATUS_WORD[row.status]?.() ?? ""}', review)
        self.assertIn('{STATUS_WORD[form.status]?.() ?? ""}', review)
        self.assertNotIn("?? row.status}", review)
        self.assertNotIn("?? form.status}", review)

    def test_menu_reads_labels_icons_order_from_the_server(self):
        thread = read("components/assistant-ui/thread.tsx")
        self.assertIn("const list = menuOf(offered, mode);", thread)
        self.assertIn("<BusinessIcon business={business} icon={offered?.icons?.[business]} />", thread)
        self.assertIn("{businessName(business)}", thread)
        icons = read("components/business-icon.tsx")
        decl = (ROOT / "apps/pearnly_core/pearnly_core/assistant/guide/declaration.py").read_text(encoding="utf-8")
        start = decl.index("ICONS = frozenset({")
        names = [n.strip().strip('"') for n in decl[start + len("ICONS = frozenset({"):decl.index("})", start)].replace("\n", " ").split(",") if n.strip()]
        for name in names:                                               # 声明白名单里的每个图标前端都认识
            self.assertRegex(icons, rf'["\s]{name}"?:', name)


if __name__ == "__main__":
    unittest.main()
