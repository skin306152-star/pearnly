"""CC 卡片上答了还没交的存本机（12-22）：引导卡答到一半切走对话、刷新，回来答过的还在、停在离开时那一题。

断言的是应有状态：按「人 + 哪张卡 + 第几版」存；换人读不到、换了一版不接、7 天过期、退出登录清掉；选项按自己的键接回，已经没有的不接；
没轮到的题不存；源题重判补出来的题接得回自己的答。页面上切走 / 刷新由流程 `cc.guide.answers-kept` 断言。

    python3 tests/test_cc_card_answers_kept.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_assistant_ui import ESBUILD, NODE, run_ts  # noqa: E402

SRC = ROOT / "frontend/assistant/src"
STORE = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
const store: Record<string, string> = {};
(globalThis as any).localStorage = { getItem: (k: string) => store[k] ?? null, setItem: (k: string, v: string) => { store[k] = String(v); },
  removeItem: (k: string) => { delete store[k]; }, key: (i: number) => Object.keys(store)[i] ?? null, get length() { return Object.keys(store).length; } };
store["cc.sidebar.user"] = "a@x.com";
"""


@unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
class CardAnswersKept(unittest.TestCase):
    def test_the_store_is_per_person_card_and_version(self):
        run_ts(STORE + r"""
import { clearDrafts, dropCard, loadCard, saveCard } from "@/lib/managed-agents/drafts";
saveCard("guide:R1", 3, { x: 1 });
assert.deepEqual(loadCard("guide:R1", 3), { x: 1 });
assert.equal(loadCard("guide:R2", 3), null);
store["cc.sidebar.user"] = "b@x.com";
assert.equal(loadCard("guide:R1", 3), null);           // 换人读不到
store["cc.sidebar.user"] = "a@x.com";
assert.equal(loadCard("guide:R1", 4), null);           // 换了一版：不接，旧的删掉
assert.equal(Object.keys(store).filter((k) => k.startsWith("cc.card:")).length, 0);
saveCard("guide:R1", 3, 1);
const key = Object.keys(store).find((k) => k.startsWith("cc.card:"))!;
store[key] = JSON.stringify({ ...JSON.parse(store[key]!), at: Date.now() - 8 * 86400e3 });
assert.equal(loadCard("guide:R1", 3), null);
store[key] = "{bad";
assert.equal(loadCard("guide:R1", 3), null);
saveCard("guide:R1", 3, 1); dropCard("guide:R1");
assert.equal(loadCard("guide:R1", 3), null);
saveCard("guide:R1", 3, 1); store["cc.card:b@x.com:guide:R9"] = "{}";
clearDrafts();
assert.equal(loadCard("guide:R1", 3), null);
assert.ok(store["cc.card:b@x.com:guide:R9"]);          // 退出登录只清本人的
store["cc.sidebar.user"] = "";
saveCard("guide:R1", 3, 1);                             // 不知道是谁时不存
assert.equal(Object.keys(store).filter((k) => k.startsWith("cc.card::")).length, 0);
(globalThis as any).done();
""")

    def test_asked_options_come_back_by_their_own_key(self):
        run_ts(STORE + r"""
import { type AskQuestion, type AskState, keptAnswers, packAnswers, questionKey, unpackAnswer } from "@/components/tool-uis/ask-shared";
const book: AskQuestion = { id: "book", question: "Book", drives: true, required: true, options: [{ label: "Same", value: "A" }, { label: "Same", value: "B" }] };
const item: AskQuestion = { id: "item", question: "Item", required: true, options: [{ label: "New", value: "__new__", check: "Allow negative" }, { label: "Oil", value: "P1", entry: { input: "number" } }] };
const late: AskQuestion = { id: "late", question: "Late", required: true, options: [{ label: "x", value: "x" }], showIf: { question: 1, labels: ["never"] } };
const none: AskState = { labels: [], other: null };
const states: AskState[] = [{ labels: ["Same"], picks: [1], other: null }, { labels: ["Oil"], picks: [1], other: null, entries: { Oil: "12" }, checks: { 0: true } },
  { labels: ["x"], picks: [0], other: null }];
const kept = keptAnswers(JSON.parse(JSON.stringify(packAnswers([book, item, late], states, 1))))!;
assert.deepEqual(Object.keys(kept.answers), ["book", "item"]);   // 没轮到的题不存
assert.equal(kept.at, "item");
// 回来时选项换了序、多了一项：按键接回（同名两项不串）
const again = unpackAnswer({ ...book, options: [{ label: "New one", value: "C" }, ...book.options] }, kept.answers.book)!;
assert.deepEqual([again.picks, again.labels], [[2], ["Same"]]);
assert.deepEqual(unpackAnswer(item, kept.answers.item)!.entries, { Oil: "12" });
// 选项没有了：这题空着
assert.equal(unpackAnswer({ ...book, options: [{ label: "Same", value: "A" }] }, kept.answers.book), null);
// 「其他」里搜到的：字与编码都在；勾选框按选项接
const other = packAnswers([item], [{ labels: [], other: "P9 Tyre", otherCode: "P9" }], 0)!;
assert.deepEqual([unpackAnswer(item, other.answers.item)!.other, unpackAnswer(item, other.answers.item)!.otherCode], ["P9 Tyre", "P9"]);
const ticked = packAnswers([item], [{ labels: ["New"], picks: [0], other: null, checks: { 0: true } }], 0)!;
assert.deepEqual(unpackAnswer({ ...item, options: [item.options[1]!, item.options[0]!] }, ticked.answers.item)!.checks, { 1: true });
assert.equal(packAnswers([book, item], [none, none], 0), null);  // 什么都没答不存
assert.equal(unpackAnswer(book, { skipped: true }), null);        // 必答题不接「跳过」
assert.equal(questionKey({ question: "Q", options: [] }, 2), "2|Q");
for (const bad of [null, 1, "x", {}, { answers: 3 }]) assert.equal(keptAnswers(bad), null);
(globalThis as any).done();
""")

    def test_form_answers_come_back_where_the_question_and_option_still_are(self):
        run_ts(STORE + r"""
import { keptDecided, keptForm, packForm } from "@/lib/guide-kept";
const q = (key: string, input: any, more: any = {}): any => ({ key, input, rule: "", tier: "", title: key, required: true, ...more });
const questions = [q("day", "date"), q("customer", "choice", { search: true, options: [{ code: "C1" }] }), q("method", "choice", { options: [{ code: "cash" }, { code: "bank" }] }),
  q("bills", "amounts", { options: [{ code: "I1" }, { code: "I2" }] }), q("note", "text"), q("tags", "multi", { options: [{ code: "a" }] })];
const form = { at: "bills", decided: { book: "B2", gone: "x" }, known: { customer: [{ code: "C99", name: "ลูกค้า" }] },
  values: { day: "2026-12-22", customer: "C99", method: "bank", bills: [{ code: "I1", amount: "10" }, { code: "I9", amount: "5" }], note: undefined, tags: ["a", "z"], old: "1" } };
const back = keptForm(JSON.parse(JSON.stringify(packForm(form))), questions, [{ key: "book", title: "", value: "B1" }])!;
assert.equal(back.at, "bills");
assert.deepEqual(back.values, { day: "2026-12-22", customer: "C99", method: "bank", bills: [{ code: "I1", amount: "10" }], note: undefined, tags: ["a"] });
assert.ok("note" in back.values);                                 // 清空 / 跳过的也算动过
assert.deepEqual(back.decided, { book: "B2" });
assert.equal(back.known.customer![0]!.name, "ลูกค้า");
// 选项没有了的不接
assert.ok(!("method" in keptForm({ values: { method: "cheque" }, decided: {} }, questions, [])!.values));
// 一组小题逐格接：没填完的那格原样在，选项没有了的那格空着，不连累别的格
const group = q("setup", "questions", { questions: [{ key: "date", input: "date", required: true }, { key: "store", input: "choice", required: true, options: [{ code: "W1" }] },
  { key: "qty", input: "number", required: true }, { key: "kinds", input: "multi", options: [{ code: "a" }] }] });
assert.deepEqual(keptForm({ values: { setup: { date: "2026-12-22", store: "W1", qty: "12.", kinds: ["a", "z"] } }, decided: {} }, [group], [])!.values,
  { setup: { date: "2026-12-22", store: "W1", qty: "12.", kinds: ["a"] } });
assert.deepEqual(keptForm({ values: { setup: { date: "2026-12-22", store: "W9" } }, decided: {} }, [group], [])!.values, { setup: { date: "2026-12-22" } });
// 单据题卡「已定」里改过的：还列着、选项还在的才接
const items = [{ key: "account", options: [{ code: "5300" }, { code: "5310" }] }, { key: "vat", options: [{ code: "claim" }] }];
assert.deepEqual(keptDecided({ account: "5310", vat: "gone", old: "x" }, items), { account: "5310" });
assert.deepEqual(keptDecided(null, items), {});
assert.equal(packForm({ at: "day", values: {}, decided: {}, known: {} }), null);
for (const bad of [null, "x", [], {}, { values: 1, decided: {} }]) assert.equal(keptForm(bad, questions, []), null);
(globalThis as any).done();
""")

    def test_every_card_that_waits_for_answers_is_wired(self):
        read = lambda path: (SRC / path).read_text(encoding="utf-8")  # noqa: E731
        run = read("components/tool-uis/guide-run-card.tsx")
        self.assertIn("keep={{ card: `guide:${view.run}${bookTail(view)}`, version: view.version }}", run)      # 按单据的题卡
        self.assertIn("saveCard(keepAs, view.version, pack);", run)                             # 按表单的题卡
        self.assertIn("if (!answering) for (const tail of [\"\", \"+decided\", bookTail(view), `${bookTail(view)}+decided`]) dropCard(`guide:${run.run}${tail}`);", run)
        self.assertIn("saveCard(decidedAs, version, next);", read("components/tool-uis/guide-card.tsx"))
        self.assertIn("keep={part.approval ? { card: `ask:${part.approval.id}`, version: 0 } : undefined}", read("components/tool-uis/ask-card.tsx"))
        self.assertIn('keep={{ card: `pending:${company}:${[...docs].sort().join(",")}`, version: 0 }}', read("components/pending.tsx"))   # 「需要处理」
        # 换了账套是一张新卡：存在本机没交的也接不回来（D-201 第五轮审查：原来再点一次就把 A 本的选择按 B 本收下）
        self.assertIn('keep={{ card: `tool:${props.toolCallId}${prep?.book ? `:${prep.book}|${prep.enteredBook ?? ""}` : ""}`, version: 0 }}', read("components/tool-uis/operator-start.tsx"))
        self.assertIn('keep={{ card: `tool:${roundKey(props.toolCallId)}${book ? `:${book}` : ""}`, version: 0 }}', read("components/tool-uis/operator-choose.tsx"))
        for path in ("guide-card", "operator-choose", "operator-start"):
            self.assertIn("card: `tool:${", read(f"components/tool-uis/{path}.tsx"), path)


if __name__ == "__main__":
    unittest.main()
