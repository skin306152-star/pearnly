"""CC 引导卡（工具 pearnly_guide，``frontend/assistant/src/components/tool-uis/guide-card.tsx``，引导式录入第 1 期）。

断言的是应有状态：
- 卡由服务端出（调用的输入 ``card``）：页面只照它画——题目文字、选项文字是服务端翻好的；
- 三档：「怎么录」的题推荐项带「推荐」徽章、排第一，不预选（11-16 用户口径：点了才算，没点「下一步」不可用、可跳过）；「做不做」的题不预选、不带徽章；已定的不出题、收进「已定 n 项」，展开可改；
- 交回 ``[{key, value}]``：跳过的题不交，已定项只交改过的；
- 用标准组件库（Card / Questionnaire / Badge / Collapsible / NativeSelect），四语词条齐；
- 单独成卡（不进步骤组）、手机上不浮成允许卡。

    python3 tests/test_cc_guide_card.py
"""
import sys
import unittest
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
sys.path.insert(0, ROOT + "/tests")

from test_assistant_ui import run_ts  # noqa: E402
from test_cc_ask import STUBS  # noqa: E402

SRC = Path(ROOT) / "frontend/assistant/src"

CARD = r"""
const card = {
  questions: [
    { key: "k-pay", kind: "payment", tier: "how", title: "PAY-TITLE", title_params: { label: "ABC", count: 5 }, count: 5,
      preselected: "credit",
      options: [{ code: "credit", label: "CREDIT", recommended: true, note: "NOTE-CREDIT" }, { code: "cash", label: "CASH" }] },
    { key: "k-detail", kind: "detail", tier: "whether", title: "DETAIL-TITLE", title_params: { label: "XYZ", count: 1 }, count: 1,
      preselected: "",
      options: [{ code: "amount_only", label: "AMOUNT-ONLY" }, { code: "skip", label: "SKIP-DOC" }] },
  ],
  decided: [
    { key: "k-loc", kind: "location", title: "LOC-TITLE", value: "01", value_label: "Main",
      source_label: "REMEMBERED", options: [{ code: "01", label: "Main" }, { code: "02", label: "Second" }] },
  ],
};
"""

PURE = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { answersFrom, askQuestionsOf, decidedText, filesHanded, guideAnswersOf, guideCardOf, askedTooMany, nothingAsked, optionText, preselectOf } from "@/components/tool-uis/guide-card";
import { resultFrom } from "@/components/tool-uis/ask-shared";
import { co, guide, op } from "@/i18n";
""" + CARD + r"""
// 存货题「新建」下的「允许负库存」勾选（12-17）：勾选状态按选项序号记、按选项编码交回，不按显示文字（12-18）。
// 「新建」不在第一项时勾的仍是它；勾选不跟着显示文字走；没勾交 N，选已有物料不带
{
  const itemCard = { questions: [{ key: "k-item", kind: "item", title: "ITEM", options: [{ code: "P1", name: "Rice" }, { code: "__new__" }] }],
    decided: [] } as any;
  const [q] = askQuestionsOf(itemCard);
  const at = q!.options.findIndex((o) => o.value === "__new__");
  assert.equal(at, 1);
  assert.equal(q!.options[at]!.check, guide.negallow);
  assert.equal(q!.options[0]!.check, undefined);
  const picked = (checked: boolean) => resultFrom([q!], [{ labels: [q!.options[at]!.label], other: null, checks: { [at]: checked } }]);
  assert.deepEqual(picked(true).answers[0]!.checks, { __new__: true });
  assert.deepEqual(guideAnswersOf(itemCard, picked(true)), [{ key: "k-item", value: "__new__", negallow: "Y" }]);
  assert.deepEqual(guideAnswersOf(itemCard, picked(false)), [{ key: "k-item", value: "__new__", negallow: "N" }]);
  const rice = resultFrom([q!], [{ labels: [q!.options[0]!.label], other: null, checks: { [at]: true } }]);
  assert.equal(rice.answers[0]!.checks, undefined);
  assert.deepEqual(guideAnswersOf(itemCard, rice), [{ key: "k-item", value: "P1" }]);
  // 12-18：这一题的「新建」写不进 Express（MR.ERP、没接账本，服务端标 no_negallow）：不出勾选、不交这一项
  // 新建物料的单位（12-22）：带 when 的题只在物料题选「新建」时才问；没问到的不交
  const unitCard = { questions: [itemCard.questions[0], { key: "k-unit", kind: "unit", title: "UNIT", options: [{ code: "U1", name: "Piece" }, { code: "U2", name: "Box" }],
    when: { key: "k-item", value: "__new__" } }], decided: [] } as any;
  const unitAsk = askQuestionsOf(unitCard);
  assert.deepEqual(unitAsk[1].showIf, { question: 1, labels: [unitAsk[0].options[1].label] });
  assert.deepEqual(guideAnswersOf(unitCard, { answers: [{ header: "", question: "", labels: [], values: ["P1"] }, { header: "", question: "", labels: [], not_asked: true }] } as any),
    [{ key: "k-item", value: "P1" }]);
  assert.deepEqual(guideAnswersOf(unitCard, { answers: [{ header: "", question: "", labels: [], values: ["__new__"] }, { header: "", question: "", labels: [], values: ["U2"] }] } as any)[1],
    { key: "k-unit", value: "U2" });
  const quietCard = { questions: [{ ...itemCard.questions[0], no_negallow: true }], decided: [] } as any;
  const [quiet] = askQuestionsOf(quietCard);
  assert.ok(quiet!.options.every((o) => o.check === undefined));
  const quietNew = resultFrom([quiet!], [{ labels: [quiet!.options[at]!.label], other: null }]);
  assert.deepEqual(guideAnswersOf(quietCard, quietNew), [{ key: "k-item", value: "__new__" }]);
}
// 12-19 真机 NLTTEST：出库仓库题 100 多个仓位、没有搜索——超过 12 项的固定列表只列前 4 项（历史推荐排前），其余在「其他」里就地找、
// 选中才算答了，交回那一项的编码；12 项以内照旧全列、没有「其他」
{
  const locs = Array.from({ length: 120 }, (_v, i) => ({ code: `L${i + 1}`, label: `Loc ${i + 1}` }));
  const longCard = { questions: [{ key: "k-loc", kind: "location", title: "LOC", options: locs.map((o, i) => i === 50 ? { ...o, hint: true } : o) }],
    decided: [] } as any;
  const [lq] = askQuestionsOf(longCard);
  assert.deepEqual(lq!.options.map((o) => o.value), ["L51", "L1", "L2", "L3"]);
  assert.equal(lq!.noOther, undefined);
  assert.equal(lq!.pickOnly, true);
  assert.equal(lq!.choices!.length, 120);
  assert.deepEqual(lq!.choices![99], { code: "L100", name: "Loc 100" });
  const typed = resultFrom([lq!], [{ labels: [], other: "Loc 1", otherCode: undefined }]);
  assert.equal(typed.answers[0]!.skipped, true);  // 只打字没选：不算答了（提交不亮）
  const viaOther = resultFrom([lq!], [{ labels: [], other: "L100 Loc 100", otherCode: "L100" }]);
  assert.deepEqual(guideAnswersOf(longCard, viaOther), [{ key: "k-loc", value: "L100" }]);
  const listed = resultFrom([lq!], [{ labels: [lq!.options[1]!.label], other: null, picks: [1] }]);
  assert.deepEqual(guideAnswersOf(longCard, listed), [{ key: "k-loc", value: "L1" }]);
  // 12-22：费用科目等物料题——答「记费用」才出，选「新建」不出、不交
  const waitCard = { questions: [
    { key: "k-item", kind: "item", title: "ITEM", options: [{ code: "__new__" }, { code: "__expense__" }] },
    { key: "k-acc", kind: "account", title: "ACC", options: [{ code: "51", name: "Exp" }], when: { key: "k-item", value: "__expense__" } },
  ], decided: [] } as any;
  const waitQ = askQuestionsOf(waitCard);
  assert.deepEqual(waitQ[1]!.showIf, { question: 1, labels: [waitQ[0]!.options.find((o) => o.value === "__expense__")!.label] });
  const pickItem = (value: string) => { const at = waitQ[0]!.options.findIndex((o) => o.value === value);
    return resultFrom(waitQ, [{ labels: [waitQ[0]!.options[at]!.label], other: null, picks: [at] }, { labels: [waitQ[1]!.options[0]!.label], other: null, picks: [0] }]); };
  assert.deepEqual(guideAnswersOf(waitCard, pickItem("__new__")).map((a) => a.key), ["k-item"]);
  assert.deepEqual(guideAnswersOf(waitCard, pickItem("__expense__")).map((a) => a.key), ["k-item", "k-acc"]);
  // 整单一题的科目等全部物料题（用户 12-22）：都答完、有一题记费用才出
  const wholeCard = { questions: [waitCard.questions[0], { ...waitCard.questions[0], key: "k-item2" },
    { ...waitCard.questions[1], when: { keys: ["k-item", "k-item2"], value: "__expense__" } }], decided: [] } as any;
  const wholeQ = askQuestionsOf(wholeCard);
  assert.deepEqual(wholeQ[2]!.waits!.questions, [1, 2]);
  const pickBoth = (...values: string[]) => resultFrom(wholeQ, [...values.map((value) => { const at = wholeQ[0]!.options.findIndex((o) => o.value === value);
    return at < 0 ? { labels: [], other: null } : { labels: [wholeQ[0]!.options[at]!.label], other: null, picks: [at] }; }), { labels: [wholeQ[2]!.options[0]!.label], other: null, picks: [0] }]);
  const has = (...values: string[]) => guideAnswersOf(wholeCard, pickBoth(...values)).some((a) => a.key === "k-acc");
  assert.deepEqual([has("__expense__", ""), has("__new__", "__expense__"), has("__new__", "__new__")], [false, true, false]);
  const anyQ = askQuestionsOf({ ...wholeCard, questions: [wholeCard.questions[0], wholeCard.questions[1], { ...wholeCard.questions[2], when: { keys: ["k-item", "k-item2"] } }] } as any);
  assert.deepEqual(anyQ[2]!.waits, { questions: [1, 2] });
  // 新建 / 只记账这类固定动作在大列表里也一直列出，勾选框照旧在「新建」上
  const itemsCard = { questions: [{ key: "k-item", kind: "item", title: "ITEM", options: [...locs.slice(0, 20), { code: "__new__" }, { code: "@record" }] }], decided: [] } as any;
  const [iq] = askQuestionsOf(itemsCard);
  assert.deepEqual(iq!.options.map((o) => o.value), ["L1", "L2", "L3", "L4", "__new__", "@record"]);
  assert.equal(iq!.options[4]!.check, guide.negallow);
  assert.ok(iq!.choices!.every((c) => !c.code.startsWith("__") && !c.code.startsWith("@")));
  const shortCard = { questions: [{ key: "k-loc", kind: "location", title: "LOC", options: locs.slice(0, 12) }], decided: [] } as any;
  const [sq] = askQuestionsOf(shortCard);
  assert.equal(sq!.options.length, 12);
  assert.equal(sq!.noOther, true);
  // 带服务端搜索的大列表：「其他」里只打字也不算答了
  const searchCard = { questions: [{ key: "k-acc", kind: "account", title: "ACC", search: "accounts", options: locs.slice(0, 3) }], decided: [] } as any;
  assert.equal(askQuestionsOf(searchCard, "CO")[0]!.pickOnly, true);
}
// 调用的输入 → 卡；读不出回空卡
assert.deepEqual(guideCardOf({ card }).questions.length, 2);
assert.deepEqual(guideCardOf(null), { questions: [], decided: [] });
// 要人去连接账套的组（12-05，服务端 documents.card_for 定）随卡带过来；act 不是 connect 或没有组的不带
{
  const held = { reason: "not_writable", text: "NO-BOOK", docs: ["d2"], act: "connect" };
  assert.deepEqual(guideCardOf({ card: { ...card, act: "connect", act_reasons: [held] } }).act_reasons, [held]);
  assert.equal(guideCardOf({ card: { ...card, act: "connect", act_reasons: [] } }).act, undefined);
  assert.equal(guideCardOf({ card: { ...card, act: "other", act_reasons: [held] } }).act_reasons, undefined);
}
assert.equal(optionText({ code: "X", name: "Name" }), "Name");
assert.equal(optionText({ code: "X" }), "X");
assert.equal(optionText({ code: "เงินสด", name: "เงินสด" }, "party"), "เงินสด");
// 对方档只写人认得的编号（D-110，12-25）：Cowork 交 Express 编码照旧「编码 · 名称」；ERP 交记录号、ref 带 Express 编码；散客标记码、
// 没接 Express 的 ERP 客户只写名称
assert.equal(optionText({ code: "ท001", name: "บริษัท ก" }, "party"), "ท001 · บริษัท ก");
assert.equal(optionText({ code: "CUS-230895", ref: "ท001", name: "บริษัท ก" }, "party"), "ท001 · บริษัท ก");
assert.equal(optionText({ code: "CUS-230896", ref: "", name: "บริษัท ข" }, "party"), "บริษัท ข");
assert.equal(optionText({ code: "@any", ref: "", name: "散客" }, "party"), "散客");
assert.equal(optionText({ code: "@any", name: "散客" }, "party"), "散客");
// 同名的两项：Cowork 补 Express 编码照旧；ERP 交记录号（ref 空）不补记录号，补序号（D-110 审查：两个都叫 Main 的仓）
{
  const labels = (options: any[], kind: string) =>
    askQuestionsOf({ questions: [{ key: "k", kind, title: "T", options }], decided: [] } as any)[0]!.options.map((o) => o.label);
  assert.deepEqual(labels([{ code: "WH-00001", ref: "", name: "Main" }, { code: "WH-00002", ref: "", name: "Main" }], "location"), ["Main", "Main (2)"]);
  assert.deepEqual(labels([{ code: "01", name: "Main" }, { code: "02", name: "Main" }], "location"), ["Main", "Main · 02"]);
}
// 只有编码的选项与已定项不露内部码（12-03 窗口 9：物料调整卡「新建」显示成 __new__、销售卡「只记账」显示成 @record）
assert.equal(optionText({ code: "__new__" }), op.option.new);
assert.equal(optionText({ code: "__new__" }, "item"), op.option.newItem);
assert.equal(optionText({ code: "@record" }), op.option.recordOnly);
assert.equal(decidedText({ key: "k", kind: "account_set", value: "__new__" }), op.option.new);
assert.equal(decidedText({ key: "k", kind: "item", value: "@record" }), op.option.recordOnly);
assert.equal(decidedText({ key: "k", kind: "item", value: "P1", options: [{ code: "P1", name: "Rice" }] }), "Rice");
assert.equal(decidedText({ key: "k", kind: "item", value: "P1", value_label: "Rice 5kg" }), "Rice 5kg");
// 服务端只给编码的固定选项（12-04 真机：代录开始卡「明细」一问显示 amount_only / skip）：按类给文字，选项与已定项同一份
assert.equal(optionText({ code: "amount_only" }, "detail"), op.option.amountOnly);
assert.equal(optionText({ code: "skip" }, "detail"), op.option.notEntered);
assert.equal(optionText({ code: "enter" }, "document_policy"), op.option.enter);
assert.equal(optionText({ code: "cash_basis" }, "service_vat"), op.option.cashBasis);
assert.equal(optionText({ code: "sales" }, "direction"), op.option.sales);
assert.equal(decidedText({ key: "k", kind: "detail", value: "amount_only" }), op.option.amountOnly);
assert.equal(optionText({ code: "skip" }), "skip");  // 不分类不套（可能是真主档编码）
{
  const { optionLabel } = await import("@/components/tool-uis/operator-words");
  assert.equal(optionLabel("detail", { code: "amount_only", name: "" }), op.option.amountOnly);
  assert.equal(optionLabel("detail", { code: "skip", name: "" }), op.option.notEntered);
  assert.equal(optionLabel("direction", { code: "expense", name: "" }), op.option.expenseDoc);
  // ERP 被拦补问的服务品口径（12-14 真机 O4：「accrual accrual」）：服务端名称留空，按类出人话
  assert.equal(optionLabel("service_vat", { code: "accrual", name: "" }), op.option.accrual);
  // 12-16 真机：ERP 代录开始卡付款方式带了名称，曾显示「credit 未付 / cash 现金」——写账规则的固定值只写名称
  assert.equal(optionLabel("payment", { code: "credit", name: "未付" }), "未付");
  assert.equal(optionLabel("payment", { code: "promptpay", name: "PromptPay" }), "PromptPay");
  // D-110：Cowork 主档照旧「编码 名称」；ERP 交记录号时写 ref（客户档的 Express 编码），物料、仓库 ref 空着只写名称
  assert.equal(optionLabel("party", { code: "ท001", name: "บริษัท ก", branch: "00001" }), "ท001 · บริษัท ก · 00001");
  assert.equal(optionLabel("item", { code: "A-01", name: "Mug" }), "A-01 Mug");
  assert.equal(optionLabel("party", { code: "CUS-230895", ref: "ท001", name: "บริษัท ก" }), "ท001 · บริษัท ก");
  assert.equal(optionLabel("party", { code: "@any", ref: "", name: "散客" }), "散客");
  assert.equal(optionLabel("item", { code: "PRD-00001", ref: "", name: "Mug" }), "Mug");
  assert.equal(optionLabel("location", { code: "WH-00001", ref: "", name: "Main" }), "Main");
  assert.equal(optionLabel("payment", { code: "cash", name: "" }), co.payCash);   // Cowork 只给编码：照旧按码翻
  assert.equal(optionLabel("vat", { code: "claim", name: "" }), co.vatClaim);
  // 主档类照旧「编码 名称」（Express 里人认编码）
  assert.equal(optionLabel("account", { code: "5300", name: "ค่าใช้จ่าย" }), "5300 ค่าใช้จ่าย");
  assert.equal(optionLabel("party", { code: "S1", name: "A" }), "S1 · A");
  assert.equal(optionLabel("service_vat", { code: "cash_basis", name: "" }), op.option.cashBasis);
}
// 交回：答了的题；跳过的不交；没值的不交；已定项只交改过的
assert.deepEqual(answersFrom(card, { "k-pay": "cash", "k-detail": "skip", "decided:k-loc": "01" }, new Set()),
  [{ key: "k-pay", value: "cash" }, { key: "k-detail", value: "skip" }]);
assert.deepEqual(answersFrom(card, { "k-pay": "cash", "k-detail": "skip" }, new Set(["k-detail"])),
  [{ key: "k-pay", value: "cash" }]);
assert.deepEqual(answersFrom(card, { "k-pay": "credit", "decided:k-loc": "02" }, new Set()),
  [{ key: "k-pay", value: "credit" }, { key: "k-loc", value: "02" }]);
assert.deepEqual(answersFrom(card, {}, new Set()), []);
// 预选：怎么录那一题是服务端的预选值；做不做那一题、预选值不在选项里的都不选
assert.equal(preselectOf(card.questions[0]), "credit");
assert.equal(preselectOf(card.questions[1]), "");
assert.equal(preselectOf({ ...card.questions[1], preselected: "skip" }), "");
assert.equal(preselectOf({ ...card.questions[0], preselected: "bitcoin" }), "");
// 服务端没出卡（nothing_to_ask）：对话里不画卡（不写「已答 0 项」）；答过 / 读不出的照旧
assert.equal(nothingAsked('{"status": "nothing_to_ask", "writable": []}'), true);
assert.equal(nothingAsked({ text: '{"status": "nothing_to_ask"}' }), true);
// 一次给的单太多（too_many）：没出卡，同样不画
assert.equal(askedTooMany('{"status": "too_many", "count": 250, "max": 200}'), true);
assert.equal(askedTooMany('{"status": "answered", "answered": 2}'), false);
assert.equal(nothingAsked('{"status": "answered", "answered": 1}'), false);
assert.equal(nothingAsked(undefined), false);
// 结果还没到全（补拉时先给空正文）：当作还没有，不解析也不当错误上报（11-16 实验栈手机格偶发 Unexpected end of JSON input）
assert.equal(nothingAsked(""), false);
assert.equal(nothingAsked({ text: "  " }), false);
// 带 files 的调用（输入框 / 打字交的票据进单据引导）：这次调用没有卡，不画（11-30：画成空的「已答 0 项」）；只给单据的照旧画
assert.equal(filesHanded({ company: "C1", business: "purchase", files: ["/mnt/session/uploads/f1/a.png"] }), true);
assert.equal(filesHanded({ company: "C1", doc_ids: ["D1"] }), false);
assert.equal(filesHanded({ company: "C1", files: [] }), false);
assert.equal(filesHanded(undefined), false);
(globalThis as any).done();
"""

RENDER = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server.browser";
import { GuideCardBody, askQuestionsOf, guideAnswersOf } from "@/components/tool-uis/guide-card";
import { initialStates, resultFrom, toggle } from "@/components/tool-uis/ask-shared";
import { ask, guide, op, steps } from "@/i18n";
""" + CARD + r"""
const html = (extra: any = {}) =>
  renderToStaticMarkup(createElement(GuideCardBody, { card, phase: "ask", busy: false, onSubmit: () => {}, ...extra }));
// 同一个提问卡组件（用户 11-13：两张卡同一种版式）：一页一题，卡头题目 + 翻页器，第一项左箭头禁用
const out = html();
assert.ok(out.includes('data-slot="cc-askq-question"') && out.includes("PAY-TITLE") && !out.includes("DETAIL-TITLE"));
assert.ok(out.includes(ask.nth(1, 2)) && out.includes("cc-ui-questionnaire-card"));
assert.match(out, new RegExp(`<button(?=[^>]*aria-label="${ask.prev}")(?=[^>]*disabled="")`));
// 题目下一行：这一题管哪家几张；选项名、灰色说明；推荐徽章只一个、推荐项排第一但不预选（用户口径 11-16：钱的事点了才算）
assert.ok(out.includes(guide.documents("ABC", 5)));
assert.ok(out.includes("CREDIT") && out.includes("CASH") && out.includes("NOTE-CREDIT"));
assert.equal(out.split(`>${guide.recommended}<`).length - 1, 1);
const checked = [...out.matchAll(/<input[^>]* checked=""[^>]*value="([^"]+)"/g)].map((m) => m[1]);
assert.deepEqual(checked, []);
// 「其他」只在服务端标了 free 的题
assert.ok(!out.includes('data-slot="cc-askq-other-option"'));
// 第二题（做不做）：不预选、不带徽章；末项右箭头禁用、主按钮「提交」
const last = html({ startAt: 1 });
assert.ok(last.includes("DETAIL-TITLE") && !last.includes(`>${guide.recommended}<`));
assert.ok(![...last.matchAll(/<input[^>]* checked=""/g)].length);
assert.match(last, new RegExp(`<button(?=[^>]*aria-label="${ask.after}")(?=[^>]*disabled="")`));
assert.ok(last.includes(`>${ask.submit}<`));
// 已定 n 项
assert.ok(out.includes(guide.decided(1)));
// 允许自己填的题出「其他」
const free = renderToStaticMarkup(createElement(GuideCardBody, { card: { questions: [{ ...card.questions[0], free: true }], decided: [] }, phase: "ask", onSubmit: () => {} }));
assert.ok(free.includes('data-slot="cc-askq-other-option"'));
// 题目映射与答案换回：推荐项排第一；按选项编码交回；跳过 / 没问的不交；free 题「其他」交填的字
const qs = askQuestionsOf(card);
assert.equal(qs[0].options[0].value, "credit");
assert.equal(qs[0].options[0].recommended, true);
assert.equal(qs[1].noOther, true);
// 说明就是题目本身（仓库题：题目「仓库」、说明「仓库」）只管一张时不再写第二遍；管几张时照写几张
const place = { ...card.questions[0], title: "Warehouse", title_params: { label: "Warehouse" }, count: 1 };
assert.equal(askQuestionsOf({ ...card, questions: [place] })[0].subtitle, undefined);
assert.ok(askQuestionsOf({ ...card, questions: [{ ...place, count: 3 }] })[0].subtitle);
assert.deepEqual(guideAnswersOf(card, { answers: [
  { header: "", question: "", labels: ["CASH"] }, { header: "", question: "", labels: [], skipped: true }] }), [{ key: "k-pay", value: "cash" }]);
// 12-18 真机 B：同名两项（两份同名账套）选项字补上区分，点第 2 项交第 2 项的编码（原来按字对回第一项）
const twins = { ...card, questions: [{ ...card.questions[0], options: [{ code: "book-a", name: "NLT" }, { code: "book-b", name: "NLT" }] }] };
const twinLabels = askQuestionsOf(twins)[0].options.map((o: any) => o.label);
assert.equal(new Set(twinLabels).size, 2);   // 显示上分得开（只给人看）
// 取值按点中项自己的键：人为把两项的字弄成完全一样，点第 2 项交回的仍是第 2 项的编码
const sameQs = askQuestionsOf(twins).map((q: any) => ({ ...q, options: q.options.map((o: any) => ({ ...o, label: "NLT" })) }));
const second = toggle(sameQs[0], initialStates(sameQs, false)[0], "NLT", 1);
assert.deepEqual(guideAnswersOf(twins, resultFrom(sameQs, [second])), [{ key: "k-pay", value: "book-b" }]);
assert.deepEqual(guideAnswersOf({ ...card, questions: [{ ...card.questions[0], free: true }] },
  { answers: [{ header: "", question: "", labels: [], other: "12.50" }] }), [{ key: "k-pay", value: "12.50" }]);
// 大列表题：带 search 的题按公司与第一张单去服务端搜，出「其他」；搜出来选的交编码，不交显示的字；没给公司照旧不出「其他」
const big = { ...card, questions: [{ ...card.questions[0], search: "accounts", docs: ["D1", "D2"] }] };
assert.deepEqual(askQuestionsOf(big, "C1")[0].search, { company: "C1", doc_id: "D1", kind: "accounts" });
assert.equal(askQuestionsOf(big, "C1")[0].noOther, undefined);
assert.equal(askQuestionsOf(big)[0].noOther, true);
assert.deepEqual(guideAnswersOf(big, { answers: [{ header: "", question: "", labels: [], other: "5100 Sales", code: "5100" }] }),
  [{ key: "k-pay", value: "5100" }]);
// 12-04 真机：只有编码的固定选项按题型给文字（代录开始卡「明细」显示 amount_only / skip），选中后按同一份文字换回编码
const detail = { ...card, questions: [{ key: "k-detail", kind: "detail", tier: "whether", title: "Line items",
  title_params: { label: "W5C6-1203-05 · Shop D" }, count: 1, options: [{ code: "amount_only" }, { code: "skip" }] }] };
const dq = askQuestionsOf(detail as any);
assert.deepEqual(dq[0].options.map((o: any) => o.label), [op.option.amountOnly, op.option.notEntered]);
assert.equal(dq[0].subtitle, "W5C6-1203-05 · Shop D");
assert.deepEqual(guideAnswersOf(detail as any, { answers: [{ header: "", question: "", labels: [op.option.amountOnly!] }] }),
  [{ key: "k-detail", value: "amount_only" }]);
// 答完 / 没答就没了
assert.ok(html({ phase: "answered", answered: 2 }).includes(guide.answered(2)));
assert.ok(html({ phase: "cancelled" }).includes(steps.cancelled));
(globalThis as any).done();
"""


QTY = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server.browser";
import { AmountsField } from "@/components/tool-uis/guide-inputs";
import { guide } from "@/i18n";

// 数量题（库存单的物料、盘点数，用户 12-03 确认）：格子标「数量」、不出合计；金额题照旧标「金额」、有合计
const options = [{ code: "P1", name: "Rice" }, { code: "P2", name: "Oil" }];
const rows = [{ code: "P1", amount: "10" }, { code: "P2", amount: "3" }];
const draw = (qty: boolean) => renderToStaticMarkup(createElement(AmountsField, { options, rows, qty, onChange: () => {} }));
const counted = draw(true);
assert.ok(counted.includes(`aria-label="${guide.qty} Rice"`));
assert.ok(!counted.includes(`aria-label="${guide.amount} Rice"`));
assert.ok(!counted.includes('data-slot="cc-guide-total"'));
const money = draw(false);
assert.ok(money.includes(`aria-label="${guide.amount} Rice"`));
assert.ok(money.includes('data-slot="cc-guide-total"'));
(globalThis as any).done();
"""


def read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


class GuideCardTests(unittest.TestCase):
    def test_answers_follow_the_three_tiers(self):
        run_ts(PURE, stubs=STUBS, lang="zh")

    def test_quantity_rows_are_labelled_quantity_without_a_total(self):
        run_ts(QTY, stubs=STUBS, lang="zh")

    def test_card_renders_the_server_card_with_kit_components(self):
        for lang in ("zh", "en", "th", "ja"):
            run_ts(RENDER, stubs=STUBS, lang=lang)

    def test_registered_as_a_single_card_not_floated_on_phones(self):
        index = read("components/tool-uis/index.tsx")
        self.assertIn('pearnly_guide: { type: "backend", render: GuideCard }', index)
        self.assertIn('"pearnly_guide"]', index)
        self.assertIn("GUIDE_TOOL) return null;", read("components/tool-uis/approval-sheet.tsx"))

    def test_same_component_as_the_question_card(self):
        """两张卡同一个组件（用户 11-13）：引导卡渲染的就是 AskCard；AskCard 用问卷部件与按钮，不再手写选项行。"""
        source = read("components/tool-uis/guide-card.tsx")
        self.assertIn("<AskCard", source)
        for name in ("@/components/ui/collapsible", "@/components/ui/native-select", "@/components/ui/button"):
            self.assertIn(name, source)
        self.assertNotIn("<button", source)
        self.assertNotIn("<input", source)
        card = read("components/tool-uis/ask-card.tsx")
        self.assertIn("@/components/ui/questionnaire", card)
        self.assertNotIn('className="cc-askq-opt"', card)

    def test_a_call_with_files_draws_no_card(self):
        """带 files 的调用回 opened / refused、没有卡：组件在拿到结果前后都不画（不出骨架、不写「已答 0 项」）。"""
        source = read("components/tool-uis/guide-card.tsx")
        self.assertIn('if (filesHanded(props.args) || askedTooMany(props.result)) return null;', source)

    def test_typed_cards_carry_the_connect_entry_like_the_guide_run_card(self):
        """12-05：打字开的卡（pearnly_guide）遇到「没有账套」带「连接」，同引导运行的卡（服务端 documents.card_for 同一处定 act /
        act_reasons）：要问的卡在已定项下面一行行画；不用问（nothing_to_ask）只在有要连接的组时画一张「账套」小卡，其余照旧不画。"""
        source = read("components/tool-uis/guide-card.tsx")
        self.assertIn('if (result?.status === "nothing_to_ask") return result.act_reasons?.length ? <GuideConnectCard reasons={result.act_reasons} /> : null;', source)
        self.assertIn("<ConnectReasons reasons={live.act_reasons} busy={!!busy} />", source)   # 卡上此刻的题（点源题重判后换上的整张）
        self.assertIn('<CardFrame title={co.accountSets} slot="cc-guide-card" attrs={{ "data-phase": "connect" }}>', source)   # 沿用已有词条
        self.assertIn('found?.act === "connect" && Array.isArray(found.act_reasons)', source)
        shared = read("components/connect-button.tsx")
        self.assertIn('onClick={() => openSettings("connections")}', shared)
        self.assertIn("{st.connect}", shared)   # 沿用已有词条「连接」
        self.assertIn('data-slot="cc-guide-held" data-reason={group.reason} data-act="connect"', shared)
        # 引导运行的卡与右栏用同一枚
        for rel in ("components/tool-uis/guide-operator.tsx", "components/tool-uis/guide-review.tsx", "components/session-panel.tsx"):
            self.assertIn('import { ConnectButton } from "@/components/connect-button";', read(rel), rel)



PEEK = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { askQuestionsOf, guideAnswersOf, nextCard } from "@/components/tool-uis/guide-card";
import { carryStates, initialStates, isPicked, keepOrder, resultFrom, samePage, toggle } from "@/components/tool-uis/ask-shared";
// 车 2（12-18）：源题（drives）点了，按卡上的暂答只读重判，回整张新题卡；页面换上，答案按题的键接回
const dir = { key: "k-dir", kind: "direction", tier: "how", title: "DIR", drives: true,
  options: [{ code: "purchase", label: "BUY" }, { code: "expense", label: "EXP" }, { code: "sales", label: "SELL" }] };
const pay = { key: "k-pay", kind: "payment", tier: "how", title: "PAY", options: [{ code: "credit", label: "CREDIT" }, { code: "cash", label: "CASH" }] };
const acct = { key: "k-acct", kind: "account", tier: "how", title: "ACCT", options: [{ code: "5100", label: "A5100" }, { code: "5200", label: "A5200" }] };
const first = { questions: [dir, pay], decided: [] };
const qs1 = askQuestionsOf(first);
// 题带自己的键与源题标记
assert.deepEqual(qs1.map((q: any) => [q.id, !!q.drives]), [["k-dir", true], ["k-pay", false]]);
let states = initialStates(qs1, false);
states = [toggle(qs1[0], states[0], "BUY", 0), toggle(qs1[1], states[1], "CASH", 1)];
// 重判时交卡上此刻的全部暂答（按编码）
assert.deepEqual(guideAnswersOf(first, resultFrom(qs1, states)), [{ key: "k-dir", value: "purchase" }, { key: "k-pay", value: "cash" }]);
// 新卡：源题后面插出依赖题（科目），付款那题选项换了顺序（现金排前）
const second = { questions: [dir, acct, { ...pay, options: [pay.options[1], pay.options[0]] }], decided: [] };
const qs2 = askQuestionsOf(second);
const carried = carryStates(qs1, states, qs2, false);
assert.equal(carried.length, 3);
assert.ok(isPicked(carried[0], 0, "BUY"));              // 源题的答原样接回
assert.deepEqual(carried[1], { labels: [], other: null }); // 新出的题空着、不预选
assert.ok(isPicked(carried[2], 0, "CASH") && !isPicked(carried[2], 1, "CREDIT"));   // 选项挪了位置：按编码对回新序号
assert.deepEqual(guideAnswersOf(second, resultFrom(qs2, carried)), [{ key: "k-dir", value: "purchase" }, { key: "k-pay", value: "cash" }]);
// 改选源题后再判：依赖题没了连答案一起丢；选过的选项在新卡里没有了，那一项清掉（不留作废的答）
const picked = [carried[0], toggle(qs2[1], carried[1], "A5200", 1), carried[2]];
const third = { questions: [dir, { ...pay, options: [pay.options[0]] }], decided: [] };
const qs3 = askQuestionsOf(third);
const after = carryStates(qs2, picked, qs3, false);
assert.equal(after.length, 2);
assert.deepEqual(after[1].picks, []);
assert.deepEqual(guideAnswersOf(third, resultFrom(qs3, after)), [{ key: "k-dir", value: "purchase" }]);
// 允许负库存（存货题「新建」自带的勾选框，按选项序号记）：重判后选项挪了位置，勾选按选项编码跟着挪，交回照旧带 Y
const item = { key: "k-item", kind: "item", tier: "how", title: "ITEM", drives: true, options: [{ code: "P1", label: "Prod 1" }, { code: "__new__", label: "NEW" }] };
const withItem = { questions: [item], decided: [] };
const qi1 = askQuestionsOf(withItem);
const ticked = [{ ...toggle(qi1[0], initialStates(qi1, false)[0], qi1[0].options[1].label, 1), checks: { 1: true } }];
const moved = { questions: [{ ...item, options: [item.options[1], { code: "P2", label: "Prod 2" }, item.options[0]] }, acct], decided: [] };
const qi2 = askQuestionsOf(moved);
const carriedItem = carryStates(qi1, ticked, qi2, false);
assert.deepEqual(carriedItem[0].picks, [0]);
assert.deepEqual(carriedItem[0].checks, { 0: true });
assert.deepEqual(guideAnswersOf(moved, resultFrom(qi2, carriedItem)), [{ key: "k-item", value: "__new__", negallow: "Y" }]);
// 重判后的题序（12-24）：服务端把新题排在答过的题前面，卡上仍是原来的题在前、新题接在最后，停在原来看着的那一题
const loc = { key: "k-loc", kind: "location", tier: "how", title: "LOC", options: [{ code: "01", label: "L1" }, { code: "30", label: "L30" }] };
const askedFirst = { questions: [item, pay], decided: [] };
const judged = nextCard(askedFirst, { questions: [loc, item, pay], decided: [] });
assert.deepEqual(judged.questions.map((q: any) => q.key), ["k-item", "k-pay", "k-loc"]);
const qa1 = askQuestionsOf(askedFirst), qa2 = askQuestionsOf(judged);
const st1 = [toggle(qa1[0], initialStates(qa1, false)[0], "Prod 1", 0), initialStates(qa1, false)[1]];
assert.equal(samePage(qa1, st1, 1, qa2, carryStates(qa1, st1, qa2, false)), 1);
// 前面的题收回去了：页码跟着原来那一题走；原来那一题没了：照旧停在这一页
const fewer = askQuestionsOf(nextCard(judged, { questions: [pay, loc], decided: [] }));
assert.deepEqual(fewer.map((q: any) => q.id), ["k-pay", "k-loc"]);
assert.equal(samePage(qa2, carryStates(qa1, st1, qa2, false), 1, fewer, initialStates(fewer, false)), 0);
assert.equal(samePage(qa2, carryStates(qa1, st1, qa2, false), 0, fewer, initialStates(fewer, false)), null);
// 等别的题的（费用科目等物料题）仍排在它等的题后面，等的是新题也一样；互相等的照原样、不丢题
const waits = { ...acct, when: { keys: ["k-item", "k-item2"], value: "__expense__" } };
const two = nextCard({ questions: [item, waits, pay], decided: [] } as any, { questions: [{ ...item, key: "k-item2" }, item, waits, pay], decided: [] } as any);
assert.deepEqual(two.questions.map((q: any) => q.key), ["k-item", "k-pay", "k-item2", "k-acct"]);
const loop = [{ key: "a", when: { key: "b", value: "x" } }, { key: "b", when: { key: "a", value: "x" } }];
assert.deepEqual(keepOrder([], loop).map((q: any) => q.key), ["a", "b"]);
// 没有键的题（模型出的 ask_user）照旧：题数一样接着用，不一样重来
const plain = [{ question: "Q", options: [{ label: "A" }] }];
const kept = [{ labels: ["A"], other: null }];
assert.deepEqual(carryStates(plain, kept, [{ question: "Q2", options: [{ label: "A" }] }]), kept);
assert.equal(carryStates(plain, kept, [...plain, ...plain], false).length, 2);
(globalThis as any).done();
"""


class PeekTests(unittest.TestCase):
    """车 2（12-18）：点了源题，在同一张卡里当场补出依赖题（只读 peek，不提交、不换卡）；改选源题时依赖页重算、作废的答案清掉。"""

    def test_questions_carry_answers_by_their_own_key(self):
        run_ts(PEEK, stubs=STUBS, lang="zh")

    def test_the_card_judges_again_only_for_a_source_question(self):
        card = read("components/tool-uis/guide-card.tsx")
        self.assertIn("if (!peek || !questions[at]?.drives) return;", card)
        self.assertIn("const given = guideAnswersOf(live, resultFrom(questions, states));", card)
        self.assertIn("if (seq !== peeking.current.seq) return;", card)   # 晚到的旧回包不换上
        # 换卡按内容认：调用方每次渲染都新建同内容的卡对象，按对象比会在重画时把补出的依赖题打回原卡
        self.assertIn("const cardKey = JSON.stringify(card);", card)
        self.assertIn("if (base !== cardKey) {", card)
        self.assertIn("waiting={judging}", card)                           # 重判在途不让交（交了也是按旧卡）
        # 填数字停手才重判，在途时数字格不禁用（12-24 D-97：禁用丢焦点，逐字打的 12 只留下 1）
        self.assertIn("if (filling) typing.current = setTimeout(() => judge(given, seq), TYPING_MS);", card)
        self.assertIn('value={state.entries?.[o.label] ?? ""} disabled={sending}', read("components/tool-uis/ask-card.tsx"))
        self.assertIn("onSubmit([...guideAnswersOf(live, result), ...decided]);", card)
        ask = read("components/tool-uis/ask-card.tsx")
        self.assertIn("const carried = carryStates(seen, states, questions, preselect);", ask)
        # 离开再回来、还没落定时，补出来的题另接回自己存着的答（12-22）；平时只按题的键接
        self.assertIn("setStates(settling ? back(questions, carried) : carried);", ask)
        self.assertIn("onAnswer?.(all, at);", ask)
        self.assertIn("onAnswer?.(next, at);", ask)
        run = read("components/tool-uis/guide-run-card.tsx")
        self.assertIn("peek={(answers) => peekGuide(view.run, answers, view.version).then((out) => {", run)
        self.assertIn("if (out.changed) act((now) => viewGuide(now.run), { quiet: true });", run)
        lib = read("lib/guide-run.ts")
        self.assertIn('post<GuidePeek>("guide_peek", { run_name: run, answers: JSON.stringify(answers), version })', lib)


class LedgersChangedTests(unittest.TestCase):
    """账套名单变了，开着的引导卡自己再取一次（12-22）：不用切走再切回；点过源题的按那时的答重判后再换上。"""

    def test_an_open_card_fetches_itself_again_and_keeps_what_was_picked(self):
        read = lambda name: (Path(ROOT) / "frontend/assistant/src" / name).read_text(encoding="utf-8")
        server = (Path(ROOT) / "apps/pearnly_core/pearnly_core/assistant/guide/run.py").read_text(encoding="utf-8")
        self.assertIn('LEDGERS_EVENT = "pearnly_ledgers_changed"', server)
        self.assertIn('export const LEDGERS_EVENT = "pearnly_ledgers_changed";', read("lib/guide-run.ts"))
        run = read("components/tool-uis/guide-run-card.tsx")
        self.assertIn("const off = onSiteEvent(LEDGERS_EVENT, () => {", run)
        card = read("components/tool-uis/guide-card.tsx")
        self.assertIn("if (peek && rejudge) setStale(stale + 1);", card)
        self.assertIn("setLive((now) => nextCard(now, next ?? fresh.current));", card)


class EmptyResultTests(unittest.TestCase):
    def test_an_empty_result_is_not_parsed_and_not_reported(self):
        source = (Path(ROOT) / "frontend/assistant/src/components/tool-uis/guide-card.tsx").read_text(encoding="utf-8")
        body = source[source.index("function answeredCount"):]
        self.assertLess(body.index("if (!text.trim()) return null;"), body.index("JSON.parse(text)"))

if __name__ == "__main__":
    unittest.main()
