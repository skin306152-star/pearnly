"""数字会计员第 1 期月结台账的页面一侧（docs/work/2026-10-15-digital-accountant-plan.md；外壳设计文档 3.13 / 4.4 / 4.5）：

- 右侧会话栏「本月」卡（对话挂的公司与月份）与公司页概览第一节（月份胶囊，默认上个月）共用 components/month-ledger.tsx；
- 四段（收单 / 录账 / 核对 / 报税）一行一段：状态点 + 段名 + 12px 淡色短计数；服务端给 null 的段不列；
- 异常按严重度分组（要处理 → 看一眼 → 知悉），一行 26：码名、单据 / 对方、金额，行尾去处；choice_needed 当场选（待处理的
  ChooseRow，F18 规则），任务到任务页，其余交给 CC（预填不发送）；知悉的淡色；
- 会话栏里整个月什么都没有时不显示；跟着推送 / 定时任务的站点事件重取（只在挂着时）；
- 服务端只给码：每个码在三种语言里都有短名（码表从 companies/exceptions.py 读）；保留的码不出现。

假数据就是服务端测试断言过的真实输出（tests/fixtures/cc-month-contract.json）。做法同 tests/test_assistant_ui.py。
"""
from pathlib import Path
import json
import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from test_assistant_ui import ESBUILD, MA_SETUP, NODE, ROOT, block, keys, read, run_ts  # noqa: E402

COWORK = ROOT / "apps/pearnly_cowork/pearnly_cowork"
FIXTURE = (ROOT / "tests/fixtures/cc-month-contract.json").read_text(encoding="utf-8")


def server_codes():
    """companies/exceptions.py 的 CODES 键（account_match 的常量换成码）与 RESERVED。"""
    source = (COWORK / "companies/exceptions.py").read_text(encoding="utf-8")
    table = source.split("CODES = {", 1)[1].split("\n}", 1)[0]
    match = (Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/express_rules/targets/account_match.py").read_text(encoding="utf-8")
    constants = dict(re.findall(r'^(\w+_MISMATCH) = "(\w+)"', match, re.M))
    codes = set(re.findall(r'^\s+"(\w+)": \(', table, re.M))
    codes |= {constants[name] for name in re.findall(r"^\s+account_match\.(\w+): \(", table, re.M)}
    reserved = set(re.findall(r'"(\w+)"', source.split("RESERVED = (", 1)[1].split(")", 1)[0]))
    return codes, reserved


class LedgerSourceTests(unittest.TestCase):
    def test_every_code_stage_state_and_severity_has_words_in_every_language(self):
        codes, reserved = server_codes()
        self.assertEqual(len(codes), 22)  # 第 3 期加 cc_proposal、cc_judged、written_mismatch；11-04 删本方税号、分店不符
        self.assertEqual(reserved, {"missing_document", "rule_conflict", "month_reopened"})
        company = block(read("i18n.ts"), "const COMPANY = {")
        sets = {}
        i18n = read("i18n.ts")
        for lang in ("en", "zh", "th"):
            ledger = block(block(company, f"  {lang}: {{"), "    ledger: {")
            self.assertEqual(keys(block(ledger, "code: {")) & codes, codes, lang)
            self.assertFalse(keys(block(ledger, "code: {")) & reserved, lang)  # 第 4–6 期的码不先写
            self.assertEqual(keys(block(ledger, "stage: {")), {"intake", "entry", "verify", "tax"}, lang)
            self.assertEqual(keys(block(ledger, "state: {")), {"empty", "open", "attention", "clear"}, lang)
            self.assertEqual(keys(block(ledger, "severity: {")), {"action", "warn", "info"}, lang)
            sets[lang] = keys(ledger)
        self.assertEqual(sets["en"], sets["zh"])
        self.assertEqual(sets["en"], sets["th"])
        self.assertTrue({"title", "docs", "issues", "entered", "recognizedOnly", "readBack", "readCount", "readFailed", "reading",
                         "due", "openTask", "partial", "moreItems", "readbackText", "duplicateText",
                         "automation", "tier", "dropped", "auto"} <= sets["en"])
        for lang in ("en", "zh", "th"):
            ledger = block(block(company, f"  {lang}: {{"), "    ledger: {")
            self.assertEqual(keys(block(ledger, "tier: {")), {"L0", "L1", "L2", "first_month"}, lang)
            self.assertEqual(keys(block(ledger, "dropped: {")), {"written_mismatch", "changed"}, lang)
        # 第 3 期产品用词（点验时给用户看）：定时任务自动推送（用户 12-15 改：档位只管定时任务）、三个档名与「首月照推」、三个码名；
        # 没有「全部推送」（用户 10-19 定）
        self.assertNotIn("pushAll", i18n)
        for words in ('automation: "定时任务自动推送"', 'tier: { L0: "只提议", L1: "按规则", L2: "整月", first_month: "首月照推" }',
                      'cc_proposal: "待推送"', 'cc_judged: "CC 判断推送"', 'written_mismatch: "写入与预期不符"',
                      'dropped: { written_mismatch: "核不上", changed: "被改" }'):
            self.assertIn(words, i18n)
        i18n = read("i18n.ts")
        self.assertIn('stage: { intake: "收单", entry: "录账", verify: "核对", tax: "报税" }', i18n)
        # 卡片标题是「月结」（11-07 卡头带了月份胶囊，用户同意不再写「本月 / 2026年9月」），交给 CC、显示更多沿用
        self.assertIn('      title: "月结",', i18n)
        self.assertNotIn("thisMonth", i18n)
        self.assertIn('handToCC: "交给 CC"', i18n)
        # 同一张单在相邻的「待处理」卡里叫什么，这里就叫什么（服务端已有词条 cowork.company.pending.not_pushed）
        tsv = (COWORK / "i18n/messages.tsv").read_text(encoding="utf-8")
        self.assertIn("Not pushed\t未推送\tยังไม่ได้ส่ง\t", tsv)
        for words in ('not_pushed: "Not pushed"', 'not_pushed: "未推送"', 'not_pushed: "ยังไม่ได้ส่ง"'):
            self.assertIn(words, i18n)
        # 泰文的「在 Express 里改了 / 删了 / 作废了」是被动（不是叫人去删）
        for words in ('express_changed: "ถูกแก้ไขใน Express"', 'express_deleted: "ถูกลบใน Express"', 'express_voided: "ถูกยกเลิกใน Express"'):
            self.assertIn(words, i18n)

    def test_the_panel_card_carries_the_ledger_and_its_own_month_chip(self):
        panel = read("components/session-panel.tsx")
        self.assertIn("month: <MonthCard company={company} period={period} />,", panel)
        self.assertNotIn("const MonthCard: FC = () => null;", panel)
        # 用户 11-07：公司页（连同它的「月结」卡 MonthSection、公司页自己的月份）删了；会话栏「本月」卡头带月份胶囊，
        # 只换卡里看的月份（本地状态），选回对话那个月就是不另看；换公司、换对话月份时回到对话那个月（主会话定案 #4）
        self.assertNotIn("MonthSection", panel)
        self.assertNotIn("setPagePeriod", panel)
        ledger = read("components/month-ledger.tsx")
        self.assertIn('extra={<PeriodChip value={period} onChange={(next) => setSeen(next === own ? "" : next)} allowNone={false} look="cc-chin-btn" />}', ledger)
        self.assertIn("summary={month ? monthSummary(month) : undefined}", ledger)
        # 段行右侧的状态完整显示，左边段名让位、放不下时由它滚；同一行不会两处一起滚（用户 10-16 截图）
        self.assertEqual(ledger.count('className="cc-panel-extra cc-month-status"'), 1)
        css = read("globals.css")
        self.assertIn('[data-slot="cc-month-stage"] > .cc-panel-extra.cc-month-status { max-width: calc(100% - var(--cc-month-name-min)); }', css)
        # 账套行两行（第 8 轮：1024 宽、右侧栏 280 时状态要 178px 只给了 156px、账套名压到 60px）：账套名一行、状态一行（12px 淡色），
        # 各自全宽、各自是一行悬停滚动的范围
        self.assertIn('<div key={`${set.connection}|${set.key}`} className="cc-panel-row cc-panel-indent cc-month-set" data-slot="cc-month-set">\n'
                      '            <Marquee className="cc-month-set-name" data-marquee-host="">{set.label || set.key}</Marquee>\n'
                      '            <Marquee className="cc-month-set-status" data-marquee-host="">{setSummary(set)}</Marquee>', ledger)
        self.assertIn(".cc-panel-row.cc-month-set { flex-direction: column; align-items: stretch; gap: 0; padding-block: var(--cc-panel-row-py); }", css)
        status = css.split("  .cc-month-set-status {", 1)[1].split("}", 1)[0]
        for part in ("min-width: 0; overflow: hidden; white-space: nowrap; color: var(--cc-ink-3);",
                     "font-size: var(--cc-text-caption); line-height: var(--cc-text-caption-lh);"):
            self.assertIn(part, status)
        self.assertNotIn("max-width", status)
        # 第 8 轮审查：账套名沿用原来子行的 12px 淡色（不与段名同级）；段行的段名、状态各自是悬停滚动的范围（都放不下时不两处一起滚）
        name = css.split("  .cc-month-set-name {", 1)[1].split("}", 1)[0]
        for part in ("color: var(--cc-ink-3);", "font-size: var(--cc-text-caption); line-height: var(--cc-text-caption-lh);"):
            self.assertIn(part, name)
        self.assertIn('<Marquee className="min-w-0 flex-1 truncate" data-marquee-host="">{co.ledger.stage[stage]}</Marquee>\n'
                      '        <Marquee className="cc-panel-extra cc-month-status" data-marquee-host="">{stageSummary(stage, month) || word}</Marquee>',
                      ledger)
        # 会话栏：看的是对话那个月时，没取到、空月不显示；换到别的月一直显示，还没取到是骨架；出错显示原因
        card = ledger.split("export const MonthCard: FC", 1)[1].split("\n};", 1)[0]
        self.assertIn("const period = seen || own;", card)
        self.assertIn("useEffect(() => setSeen(\"\"), [company, own]);", card)
        self.assertIn("  if (!seen) {\n    if (!month && !error) return null;\n    if (month && emptyMonth(month) && !error) return null;\n  }", card)
        self.assertIn("{loading && !month && <PanelSkeleton />}", card)
        self.assertIn('<p role="alert"', card)
        # 卡头：标题「月结」，看的是哪个月由卡头胶囊写着
        self.assertIn("      title={co.ledger.title}\n", card)
        # 重复单号只是知悉：单独一句「核对同号」，不用「处理这几张」；草稿用表名，不带内部码
        self.assertIn("start(filing, duplicatePrefill(item), false);", ledger)
        self.assertIn("return co.ledger.duplicateText(docList(lines));", ledger)
        self.assertIn('co.draftText(FORM_NAME[item.kind ?? ""] ?? item.kind ?? "", month)', ledger)
        # 当场选、待选账套、MR.ERP 要选的沿用待处理的提问卡 PendingAsk（11-05；F18 规则在提问卡里：只有预选值才默认选中）；
        # 交给 CC 同一个 useAskCC
        self.assertIn("return <PendingAsk company={company} items={[pendingOf(item, company)]} framed={false} head={<ItemHead item={item} />}", ledger)
        self.assertIn("const ask = useAskCC(company, title);", ledger)
        pending = read("components/pending.tsx")
        self.assertIn("export const PendingAsk: FC<", pending)
        self.assertIn("export function useAskCC(", pending)
        self.assertIn("preselect && isRecommended(q.options[0]) ? { labels: [q.options[0]!.label], picks: [0], other: null }", read("components/tool-uis/ask-shared.ts"))

    def test_reads_are_live_only_while_mounted_and_use_get(self):
        month = read("lib/month.ts")
        self.assertIn('const API = "pearnly_cowork.companies.api.month";', month)
        self.assertIn("return getMethod<Month>(API, { company, period, limit });", month)
        # 推送状态与定时任务的站点事件（PENDING_EVENTS 含 TASK_EVENTS 的那一个）；没有月份时不挂
        # 整月现算比较重：两次至少隔 15 秒、空闲 10 分钟才兜底一次；还在回读时有上限地定时重取（回读完成不发站点事件）
        self.assertIn("useLiveRefresh(reload, { events: ok ? PENDING_EVENTS : [], busy, busyMs: REFRESH_MIN_MS, idleMs: IDLE_MS, minMs: REFRESH_MIN_MS });", month)
        self.assertIn("export const REFRESH_MIN_MS = 15_000;", month)
        self.assertIn("export const IDLE_MS = 10 * 60_000;", month)
        self.assertIn("const busy = reading && Date.now() - since.current < READING_POLL_MS;", month)
        # 同一个错误不重设，role="alert" 不反复播报
        self.assertIn("before.key === key && before.error === error ? before :", month)
        companies = read("lib/companies.ts")
        self.assertIn('PENDING_EVENTS = ["cowork_intake_changed", "cowork_folder_changed"] as const;', companies)
        self.assertIn('TASK_EVENTS = ["cowork_folder_changed"] as const;', companies)

    def test_styles_use_the_measured_tokens(self):
        css = read("globals.css")
        section = css.split("/* 月结台账（数字会计员第 1 期", 1)[1].split("\n\n", 1)[0]
        self.assertNotRegex(re.sub(r"/\*.*?\*/", "", "/*" + section, flags=re.S), r"\d+px")  # 尺寸只引用变量（注释不算）
        self.assertIn("width: var(--cc-row-pulse); height: var(--cc-row-pulse);", section)  # 状态点同行尾脉冲点
        self.assertIn("width: var(--cc-icon-sm); height: var(--cc-icon-sm);", section)     # 20 槽里的 16
        for state, token in (("open", "processing"), ("attention", "attention"), ("clear", "online")):
            self.assertIn(f'.cc-month-dot[data-state="{state}"]::before {{ background: var(--cc-status-{token}); }}', section)
        self.assertIn('.cc-month-dot[data-state="empty"]::before { box-shadow: var(--cc-dot-ring); }', section)
        self.assertIn("font-size: var(--cc-text-caption); line-height: var(--cc-text-caption-lh);", section)  # 12px 淡色
        self.assertIn('.cc-panel-row[data-severity="info"] { color: var(--cc-ink-3); }', section)
        # 行就是会话栏的行（26、13/19）
        ledger = read("components/month-ledger.tsx")
        self.assertIn('className="cc-panel-row" data-slot="cc-month-stage"', ledger)
        self.assertIn('className="cc-panel-row" data-slot="cc-month-item"', ledger)
        self.assertIn('className={head ? "cc-pending-toggle cc-panel-row"', read("components/pending.tsx"))


STUBS = {"socket.io-client": "export function io() { return { on() { return this; }, off() { return this; }, connected: true }; }",
         "@/lib/profile": 'export const APP_NAME = "CC"; export const useProfile = () => undefined; export const loadProfile = async () => ({});',
         "cc-ma-setup": MA_SETUP, "cc-month-fixture": "export default " + FIXTURE + ";"}

RENDER = r"""
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server.browser";
import fixture from "cc-month-fixture";
import { LedgerBody, GROUP_SHOWN, GROUP_SHOWN_BY, stageSummary, codeName } from "@/components/month-ledger";
import { choosable } from "@/components/pending";
import { attentionCount, dayShort, dayTime, emptyMonth, exceptionSubject, groupExceptions, loadMonth, pendingOf, readingNow, shownStages, taxDue, unlisted } from "@/lib/month";

const g = globalThis as any;
const month: any = fixture.month;
const noop = () => {};
const html = (m: any) => renderToStaticMarkup(createElement(LedgerBody, { month: m, company: "COMPANY", onAct: noop, onDone: noop, onChanged: noop }));
const text = (markup: string) =>
  markup.replace(/<[^>]+>/g, "\n").replace(/&#x27;/g, "'").replace(/&amp;/g, "&").split("\n").map((s) => s.trim()).filter(Boolean);
const rows = (markup: string, slot: string) => [...markup.matchAll(new RegExp(`<(?:div|button)[^>]*data-slot="${slot}"[^>]*>([\\s\\S]*?)</(?:div|button)>`, "g"))];
"""


@unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
class LedgerBehaviourTests(unittest.TestCase):
    def run_page(self, body, lang="en"):
        run_ts('import "cc-test-setup";\nimport "cc-ma-setup";\n' + RENDER + body + "\n(globalThis as any).done();\n", stubs=STUBS, lang=lang)

    def test_stages_show_state_and_short_counts(self):
        self.run_page(r"""
const page = html(month);
const stages = [...page.matchAll(/data-slot="cc-month-stage" data-stage="(\w+)" data-state="(\w+)"/g)].map((m) => [m[1], m[2]]);
assert.deepEqual(stages, [["intake", "attention"], ["entry", "attention"], ["verify", "attention"], ["tax", "attention"]]);
// 收单 8 张有日期 + 1 张没日期；录账 已推 2 / 共 7；核对 最近完成的回读；报税 ภ.พ.30 电子申报截止
assert.equal(stageSummary("intake", month), "9 documents");
// 录账写出另有 2 张只识别（收单 9 = 录账 7 + 只识别 2）；核对写谁、何时读的（能用这条连接的人都看得到）
assert.equal(stageSummary("entry", month), "2/7 entered · 2 recognized only");
assert.equal(stageSummary("verify", month), `Read back ${dayTime("2026-10-02T03:01:00Z")} · Bee`);
const due = taxDue(month.stages.tax);
assert.equal(stageSummary("tax", { stages: { ...month.stages, tax: { ...month.stages.tax } } }), due ? `Due ${dayShort(due)}` : "");
// 都过了：不写截止日，行上写状态词（不写「逾期」）
const late = { stages: { ...month.stages, tax: { ...month.stages.tax, deadlines: { pp30: { efiling: "2020-01-23" }, pnd: { efiling: "2020-01-15" } } } } };
assert.equal(stageSummary("tax", late), "");
assert.equal(dayShort("2026-10-23"), "Oct 23");
// 卡头下一行是自动推送的档位（第 3 期），再是四段
assert.ok(text(page).slice(0, 14).join("|").startsWith("Scheduled task auto push|Propose only|Intake|9 documents|Entry|2/7 entered · 2 recognized only|Verify|Read back"));
// 截止日：只有 ภ.พ.30 → 它；有 ภ.ง.ด. 草稿 → 更早的 ภ.ง.ด.；过了的跳过；都过了不写截止日（也不说逾期，测试窗口第 3 轮）
const tax = month.stages.tax;
assert.equal(taxDue(tax, "2026-10-10"), "2026-10-23");
const withWht = { ...tax, wht: [{ draft: "W1" }] };
assert.equal(taxDue(withWht, "2026-10-10"), "2026-10-15");
assert.equal(taxDue(withWht, "2026-10-16"), "2026-10-23");
assert.equal(taxDue(withWht, "2026-11-01"), "");
assert.equal(taxDue(tax, "2026-10-24"), "");
// 核对一段的回读时刻写到时分（这台设备的时区），只有日期的照旧
process.env.TZ = "Asia/Bangkok";
assert.equal(dayTime("2026-10-02T03:01:00Z"), "Oct 2, 10:01");
// Frappe 的裸时间（站点时区）照钟点到时分，不带秒和小数（11-28，同 lib/when serverTime）
assert.equal(dayTime("2026-11-28 11:08:35.095638"), "Nov 28, 11:08");
assert.equal(dayShort("2026-11-28 11:08:35"), "Nov 28");
assert.equal(dayTime("2026-10-02T15:30:00Z"), "Oct 2, 22:30");
assert.equal(dayTime("2026-10-23"), "Oct 23");
assert.equal(dayTime(""), "");
assert.equal(dayTime("soon"), "soon");
// 多本账套：主行写读了几本，每本一行缩进子行（谁、何时；还在读；还没读）
const set0 = month.stages.verify.sets[0];
const two = { ...month, stages: { ...month.stages, verify: { ...month.stages.verify, sets: [set0, { ...set0, key: "s:\\b", label: "B", status: "none", readback: null, requested_by: "", requested_by_name: "", ready_at: "", counts: null }] } } };
assert.equal(stageSummary("verify", two), "1/2 read back");
const subs = [...html(two).matchAll(/data-slot="cc-month-set">([\s\S]*?)<\/div>/g)].map((m) => text(m[1]).join(" · "));
assert.deepEqual(subs, [`ABC 69 · Read back ${dayTime(set0.ready_at)} · Bee`, "B · Not read back"]);
assert.equal(readingNow(two), false);
// 状态点有可读的名字
assert.match(page, /<span class="cc-month-dot" data-state="attention" role="img" aria-label="Needs attention" title="Needs attention"><\/span>/);
// 回读中：写「Reading…」；没有可写的数：写状态词
const reading = { ...month, stages: { ...month.stages, verify: { ...month.stages.verify, sets: [{ ...month.stages.verify.sets[0], newer: "reading" }] } } };
assert.equal(stageSummary("verify", reading), "Reading…");
const quiet = { ...month, stages: { ...month.stages, intake: { ...month.stages.intake, received: 0, no_date: 0, state: "empty" } }, exceptions: { items: [], total: 0, counts: {} } };
assert.ok(text(html(quiet)).slice(2, 4).join("|") === "Intake|Nothing yet");
// 核对、报税给 null（不是 Express / 没有权限）：不列
const limited = { ...month, stages: { ...month.stages, verify: null, tax: null } };
assert.deepEqual(shownStages(limited), ["intake", "entry"]);
assert.deepEqual([...html(limited).matchAll(/data-stage="(\w+)"/g)].map((m) => m[1]), ["intake", "entry"]);
""")

    def test_exceptions_are_grouped_by_severity_with_the_right_actions(self):
        self.run_page(r"""
const page = html(month);
// 分组：要处理 → 看一眼 → 知悉，组内服务端顺序
assert.deepEqual(groupExceptions(month.exceptions.items).map(([s, list]) => [s, list.map((i: any) => i.code)]), [
  ["action", ["task_folder_missing", "intake_file_failed", "choice_needed", "account_period_mismatch", "not_pushed", "push_failed", "tax_issue"]],
  ["warn", ["express_missing", "tax_draft_stale"]],
  ["info", ["duplicate_number", "not_invoice", "express_changed"]],
]);
assert.deepEqual([...page.matchAll(/data-slot="cc-month-group" data-severity="(\w+)"/g)].map((m) => m[1]), ["action", "warn", "info"]);
assert.ok(text(page).join("|").includes("To do|7"));
assert.equal(attentionCount(month), 9);   // 卡头的数：知悉的不算
// 组标题与卡头用服务端按全部算的数（清单截断了也对）；截断时卡底写还有几条；单据只算了一部分时写一行
const cut = { ...month, truncated: true, exceptions: { ...month.exceptions, items: month.exceptions.items.slice(0, 3), total: 13 } };
assert.equal(attentionCount(cut), 9);
assert.equal(unlisted(cut), 10);
assert.ok(text(html(cut)).join("|").includes("To do|7"));
assert.deepEqual([...html(cut).matchAll(/data-slot="cc-month-note">([\s\S]*?)<\/div>/g)].map((m) => text(m[1]).join("")),
  ["10 more not listed", "Only some documents counted"]);
assert.equal(unlisted(month), 0);
assert.ok(!page.includes("cc-month-note"));
// 组标题是语义标题
assert.match(page, /<div class="cc-subheading flex items-center gap-\(--cc-space-6\)" role="heading" aria-level="3"><span>To do<\/span>/);
// choice_needed：当场选的那一行（待处理的提问卡 PendingAsk 的行变体），码名 · 单据 · 金额，点开前不判定、不出题
assert.match(page, /data-slot="cc-pending-ask" data-variant="row"/);
const choose = page.split('data-variant="row"')[1].split("</button>")[0];
assert.match(choose, /class="cc-pending-toggle cc-panel-row" aria-expanded="false"/);
assert.deepEqual(text(choose).slice(1), ["Needs a choice", "INV-h1 · Makro", "1,070.50"]);
assert.equal(g.calls.length, 0);
// 其余单据：交给 CC；任务：打开任务（汇总的写件数）；知悉的整行淡色
const items = [...page.matchAll(/<button type="button" class="cc-panel-row" data-slot="cc-month-item" data-code="(\w+)" data-severity="(\w+)" title="([^"]+)">([\s\S]*?)<\/button>/g)]
  .map((m) => [m[1], m[2], m[3], text(m[4]).join(" · ")]);
// 行尾去处读屏也读得到（sr-only，同 title）；汇总的件数写「N 张」，不和金额混成一列裸数字
assert.deepEqual(items[0], ["task_folder_missing", "action", "Open task", "Folder not found · Buy · Open task"]);
assert.deepEqual(items[1], ["intake_file_failed", "action", "Open task", "File failed · Buy · 2 documents · Open task"]);
assert.deepEqual(items[2], ["account_period_mismatch", "action", "Ask CC", "Period mismatch · INV-h2 · Makro · 1,070.50 · Ask CC"]);
assert.deepEqual(items.find((i) => i[0] === "express_missing"), ["express_missing", "warn", "Ask CC", "Not found in Express · ABC 69 · 1 document · Ask CC"]);
assert.deepEqual(items.find((i) => i[0] === "tax_draft_stale"), ["tax_draft_stale", "warn", "Ask CC", "Draft out of date · Head office · Ask CC"]);
assert.deepEqual(items.find((i) => i[0] === "tax_issue"), ["tax_issue", "action", "Ask CC", "Draft issue · Past the 6-month claim period · Head office · 1 issue · Ask CC"]);
assert.deepEqual(items.filter((i) => i[1] === "info").map((i) => i[0]), ["duplicate_number", "not_invoice", "express_changed"]);  // 知悉先列 3 条
// 同号的一组只占一行：「单号 · N 张」（测试窗口第 3 轮）
assert.deepEqual(items.find((i) => i[0] === "duplicate_number"), ["duplicate_number", "info", "Ask CC", "Duplicate number · INV-7 · 2 documents · Ask CC"]);
// 每个码都有短名（不显示码本身）
for (const item of month.exceptions.items) assert.notEqual(codeName(item), item.code, item.code);
// 每组先列 8 条，其余「显示更多」
const many = { ...month, exceptions: { ...month.exceptions, items: Array.from({ length: GROUP_SHOWN + 3 }, (_, i) => ({ ...month.exceptions.items[3], document: `d${i}` })) } };
const long = html(many);
assert.equal((long.match(/data-slot="cc-month-item"/g) ?? []).length, GROUP_SHOWN);
assert.ok(text(long).includes("Show more"));
// 知悉的先列 3 条（不把下面的卡挤下去）
assert.equal(GROUP_SHOWN_BY.info, 3);
const fyi = { ...month, exceptions: { ...month.exceptions, items: Array.from({ length: 5 }, (_, i) => ({ ...month.exceptions.items.find((x: any) => x.code === "not_invoice"), task: `t${i}` })) } };
assert.equal((html(fyi).match(/data-slot="cc-month-item"/g) ?? []).length, 3);
""")

    def test_helpers_follow_the_pending_contract(self):
        self.run_page(r"""
const [choice] = month.exceptions.items.filter((i: any) => i.code === "choice_needed");
const item = pendingOf(choice, "COMPANY");
assert.equal(choosable(item), true);
assert.equal(item.code, "choice_needed");
assert.equal(item.reason_code, "choice_needed");
assert.deepEqual(item.choice, { connection: "C1", account_set_key: "S:\\69EXP\\ABC", kinds: ["party"] });
const failed = pendingOf(month.exceptions.items.find((i: any) => i.code === "push_failed"), "COMPANY");
assert.equal(failed.action, "open");
assert.equal(failed.reason_code, "failed");   // 原待处理粗分
// 次要信息：任务名、账套名、草稿分店、单据
const by = (code: string) => month.exceptions.items.find((i: any) => i.code === code);
assert.equal(exceptionSubject(by("task_folder_missing")), "Buy");
assert.equal(exceptionSubject(by("express_changed")), "ABC 69");
assert.equal(exceptionSubject(by("tax_issue"), (b: string) => `#${b}`), "Past the 6-month claim period · #00000");
assert.equal(exceptionSubject(by("duplicate_number")), "INV-7 · Makro");
// 空月：每段 empty、没有异常 → 会话栏不显示；有异常或有一段不空 → 显示
const blank = { ...month, stages: { intake: { ...month.stages.intake, state: "empty" }, entry: { ...month.stages.entry, state: "empty" }, verify: null, tax: { ...month.stages.tax, state: "empty" } },
  exceptions: { items: [], total: 0, counts: {} } };
assert.equal(emptyMonth(blank), true);
assert.equal(emptyMonth(null), true);
assert.equal(emptyMonth(month), false);
assert.equal(emptyMonth({ ...blank, stages: { ...blank.stages, entry: { ...blank.stages.entry, state: "open" } } }), false);
// 读：GET companies.api.month，带公司与月份
g.respond = async () => ({ ok: true, status: 200, json: async () => ({ message: month }) });
const got = await loadMonth("COMPANY", "2026-09");
const asked = g.calls.at(-1);
assert.equal(asked.method, "/api/method/pearnly_cowork.companies.api.month");
assert.deepEqual(asked.args, { company: "COMPANY", period: "2026-09" });
assert.equal(asked.body, null);
assert.equal(got.exceptions.total, 12);
""")

    def test_hand_to_cc_names_documents_by_number_never_by_record(self):
        # 测试窗口第 3 轮：「交给 CC」的预填写了 CWH-…；改成单号 · 对方 · 金额 · 日期，一张 / 几张各一种说法；同号的一组列每一张
        self.run_page(r"""
import { duplicatePrefill } from "@/components/month-ledger";
import { handText } from "@/components/pending";
const dup = month.exceptions.items.find((i: any) => i.code === "duplicate_number");
assert.equal(duplicatePrefill(dup), "Check these documents with the same number: \nINV-7 · Makro · 1,070.50 · 2026-09-20\nINV-7 · Makro · 1,070.50 · 2026-09-20");
assert.ok(!/\b(h3|h7)\b/.test(duplicatePrefill(dup)));
const one = pendingOf(month.exceptions.items.find((i: any) => i.code === "push_failed"), "COMPANY");
assert.equal(handText([one]), `Handle this one: ${[one.invoice_no, one.counterparty, "1,070.50", one.date].join(" · ")}`);
const two = handText([one, { ...one, document: "CWH-0002", invoice_no: "INV-9", amount: "5", date: "" }]);
assert.equal(two, `Handle these: \n${[one.invoice_no, one.counterparty, "1,070.50", one.date].join(" · ")}\nINV-9 · Makro · 5.00`);
assert.ok(!two.includes("CWH-") && !two.includes(`[${one.document}]`));
// 单号、对方、金额、日期都没有的单（推送失败、没识别出来的）写文件名，不静默丢掉（复审第 3 轮）：选 3 张就写 3 张
const bare = { ...one, document: "CWH-0003", invoice_no: "", counterparty: "", amount: null, date: "", filename: "scan-0915.pdf" };
assert.equal(handText([one, bare, { ...bare, document: "CWH-0004", filename: "IMG_2231.jpg" }]).split("\n").length, 4);
assert.equal(handText([bare]), "Handle this one: scan-0915.pdf");
assert.equal(handText([pendingOf({ ...month.exceptions.items.find((i: any) => i.code === "push_failed"), ...bare } as any, "COMPANY")]),
             "Handle this one: scan-0915.pdf");
const blank = { ...dup, invoice_no: "", documents: [{ document: "h3", invoice_no: "INV-7", counterparty: "Makro", amount: "1070.5", date: "2026-09-20" },
  { document: "h9", invoice_no: "", counterparty: "", amount: null, date: "", filename: "dup.pdf" }] };
assert.equal(duplicatePrefill(blank), "Check these documents with the same number: \nINV-7 · Makro · 1,070.50 · 2026-09-20\ndup.pdf");
""")
        self.run_page(r"""
import { duplicatePrefill } from "@/components/month-ledger";
import { handText } from "@/components/pending";
const one = pendingOf(month.exceptions.items.find((i: any) => i.code === "push_failed"), "COMPANY");
assert.ok(handText([one]).startsWith("处理这张："));
assert.ok(handText([one, one]).startsWith("处理这几张：\n"));
assert.ok(duplicatePrefill(month.exceptions.items.find((i: any) => i.code === "duplicate_number")).startsWith("核对这几张同号单据：\n"));
""", lang="zh")

    def test_card_waits_hidden_until_its_month_arrives(self):
        self.run_page(r"""
import * as ledger from "@/components/month-ledger";
import { SidebarProvider } from "@/components/ui/sidebar";
const render = (type: any, props: any) => renderToStaticMarkup(createElement(SidebarProvider, null, createElement(type, props)));
// 会话栏：还没取到不占位；对话没定月份不取
assert.ok(!render(ledger.MonthCard, { company: "COMPANY", period: "2026-09" }).includes("cc-panel-month"));
assert.ok(!render(ledger.MonthCard, { company: "COMPANY", period: "" }).includes("cc-panel-month"));
// 公司页的「月结」卡（MonthSection）11-07 随公司页删了
assert.equal("MonthSection" in ledger, false);
""")

    def test_thai_and_chinese_words(self):
        self.run_page(r"""
const zh = text(html(month));
assert.deepEqual([zh[0], zh[1]], ["定时任务自动推送", "只提议"]);
assert.deepEqual([zh[2], zh[4], zh[6], zh[8]], ["收单", "录账", "核对", "报税"]);
assert.equal(zh[3], "9 张");
assert.equal(zh[5], "已录 2/7 · 仅识别 2");
assert.equal(zh[7], `Bee ${dayTime("2026-10-02T03:01:00Z")} 回读`);
assert.ok(zh.includes("INV-7 · 2 张"));
assert.ok(zh.includes("需处理") && zh.includes("需留意") && zh.includes("知悉"));
assert.ok(zh.includes("待选择") && zh.includes("Express 中找不到"));
""", lang="zh")
        self.run_page(r"""
const th = text(html(month));
assert.deepEqual([th[0], th[1]], ["ส่งอัตโนมัติจากงานตามกำหนดเวลา", "เสนอเท่านั้น"]);
assert.deepEqual([th[2], th[4], th[6], th[8]], ["รับเอกสาร", "บันทึกบัญชี", "ตรวจสอบ", "ภาษี"]);
assert.ok(th.includes("ต้องเลือก"));
assert.ok(th.includes("1 ฉบับ"));
""", lang="th")



@unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
class AutomationUiTests(unittest.TestCase):
    """数字会计员第 3 期第 12、14 条：卡头下一行的自动推送档位（降过档时跟短原因）、录账段「（自动 M）」、提议行尾「推送」与组
    标题旁「全部推送」（同待处理一条路，没有确认步骤）、写入与预期不符 / CC 判断推送交给 CC；手机同一组件，行不撑宽。"""

    def run_page(self, body, lang="en"):
        run_ts('import "cc-test-setup";\nimport "cc-ma-setup";\n' + RENDER + AUTO + body + "\n(globalThis as any).done();\n",
               stubs=STUBS, lang=lang)

    def test_the_tier_line_and_automatic_pushes_in_the_entry_count(self):
        self.run_page(r"""
import { automationSummary } from "@/components/month-ledger";
const line = (m: any) => [...html(m).matchAll(/data-slot="cc-month-automation" data-tier="(\w+)">([\s\S]*?)<\/div>/g)].map((x) => [x[1], text(x[2]).join(" · ")]);
assert.deepEqual(line(month), [["L0", "Scheduled task auto push · Propose only"]]);
assert.deepEqual(line(withTier("L1", "readback")), [["L1", "Scheduled task auto push · By rules"]]);          // 升档的原因不写
assert.deepEqual(line(withTier("L0", "written_mismatch")), [["L0", "Scheduled task auto push · Propose only · Write mismatch"]]);
assert.deepEqual(line(withTier("L0", "changed")), [["L0", "Scheduled task auto push · Propose only · Changed after push"]]);
assert.equal(automationSummary({ tier: "L2" }), "Whole month");
// 定时任务还在头一个月（用户 12-15）：L0 显示「首月照推」，档位仍是 L0
assert.equal(automationSummary({ tier: "L0", first_month: true }), "First month: pushed");
assert.deepEqual(line({ ...month, automation: { tier: "L0", first_month: true } }), [["L0", "Scheduled task auto push · First month: pushed"]]);
assert.equal(automationSummary({ tier: "L0", first_month: false }), "Propose only");
assert.deepEqual(line({ ...month, automation: null }), []);   // 不是 Express 公司
assert.deepEqual(line({ ...month, automation: undefined }), []);  // 旧服务端
const auto = { ...month, stages: { ...month.stages, entry: { ...month.stages.entry, auto: 1 } } };
assert.equal(stageSummary("entry", auto), "2/7 entered (1 auto) · 2 recognized only");
assert.equal(stageSummary("entry", month), "2/7 entered · 2 recognized only");
""")
        self.run_page(r"""
const auto = { ...withTier("L1", "readback"), stages: { ...month.stages, entry: { ...month.stages.entry, auto: 1 } } };
const zh = text(html(auto));
assert.deepEqual(zh.slice(0, 2), ["定时任务自动推送", "按规则"]);
assert.equal(zh[5], "已录 2/7（自动 1） · 仅识别 2");
assert.deepEqual(text(html(withTier("L0", "written_mismatch"))).slice(0, 2), ["定时任务自动推送", "只提议 · 核不上"]);
assert.ok(text(html(withItems([proposalItem, judged, mismatch]))).join("|").includes("待推送"));
""", lang="zh")
        self.run_page(r"""
assert.deepEqual(text(html(withTier("L2", ""))).slice(0, 2), ["ส่งอัตโนมัติจากงานตามกำหนดเวลา", "ทั้งเดือน"]);
""", lang="th")

    def test_a_proposal_row_opens_before_it_can_be_pushed_and_there_is_no_push_all(self):
        self.run_page(r"""
import { pushProposal } from "@/lib/companies";
import { proposalException } from "@/lib/month";
const page = html(withItems([proposalItem, { ...proposalItem, document: "p2", invoice_no: "INV-p2" }, mismatch, judged]));
// 提议：码名 · 单据 · 金额，行上不露「推送」（用户 10-19 定）：整行是展开钮，点开才有「推送」
const proposals = [...page.matchAll(/data-slot="cc-pending-proposal" data-variant="row">([\s\S]*?)<\/button><\/div>/g)];
assert.equal(proposals.length, 2);
assert.deepEqual(text(proposals[0][1]), ["Ready to push", "INV-p1 · Makro", "1,070.50"]);
assert.match(proposals[0][1], /<button type="button" class="cc-pending-toggle cc-panel-row" aria-expanded="false">/);
assert.ok(!page.includes('data-slot="cc-pending-push"'));
assert.equal(proposalException(proposalItem), true);
assert.equal(proposalException({ ...proposalItem, choice: null }), false);
// 组标题只有严重度与条数，没有「全部推送」
assert.match(page, /data-slot="cc-month-group" data-severity="action"><div class="cc-subheading flex items-center gap-\(--cc-space-6\)" role="heading" aria-level="3"><span>To do<\/span>/);
assert.ok(!page.includes("cc-month-push-all"));
assert.ok(!page.includes("cc-month-group-head"));
// 写入与预期不符、CC 判断推送：交给 CC（预填不发送，同其余单据）；CC 判断推送只是知悉
const items = [...page.matchAll(/data-slot="cc-month-item" data-code="(\w+)" data-severity="(\w+)" title="([^"]+)"/g)].map((m) => [m[1], m[2], m[3]]);
assert.deepEqual(items, [["written_mismatch", "action", "Ask CC"], ["cc_judged", "info", "Ask CC"]]);
assert.equal(codeName(mismatch), "Written not as expected");
assert.equal(codeName(judged), "Pushed on CC's judgement");
// 推一张：同当场选完重推那一条路，交空的选择
g.respond = async () => ({ ok: true, status: 200, json: async () => ({ message: { document: "p1", status: "sent" } }) });
const one = await pushProposal({ document: "p1" });
assert.equal(one.status, "sent");
const asked = g.calls.at(-1);
assert.equal(asked.method, "/api/method/pearnly_cowork.assistant.pending_api.answer");
assert.deepEqual(asked.body, { document: "p1", items: "[]" });
""")

    def test_the_pending_page_pushes_proposals_and_does_not_hand_them_to_cc(self):
        self.run_page(r"""
import { PendingItems, proposal } from "@/components/pending";
const item = pendingOf(proposalItem, "COMPANY");
assert.equal(item.action, "push");
assert.equal(proposal(item), true);
const other = pendingOf(mismatch, "COMPANY");
const page = renderToStaticMarkup(createElement(PendingItems, { items: [item, other], error: "", done: noop, changed: noop, company: "COMPANY" }));
assert.match(page, /data-slot="cc-pending-proposal"/);
assert.ok(!page.includes('data-slot="cc-pending-push"'));  // 点开这一行才有「推送」
// 「交给 CC」只带交给 CC 的那几张（提议自己有「推送」）
assert.equal((page.match(/data-slot="cc-hand-to-cc"/g) ?? []).length, 1);
""")

    def test_a_proposal_shows_what_cc_prepared_once_opened_with_push_below(self):
        # 用户 10-19：「先点开这一行看单据内容，展开后才有推送」。没点开：没有内容也没有「推送」；点开先转圈取内容
        # （assistant.pending_api.proposal_detail，只读），取到了是账套名与每一项做法、日期、单号、对方、金额，「推送」在下面
        self.run_page(r"""
import { PendingItems, ProposalBody, proposalRows } from "@/components/pending";
import { loadProposal } from "@/lib/companies";
const item = pendingOf(proposalItem, "COMPANY");
const closed = renderToStaticMarkup(createElement(PendingItems, { items: [item], error: "", done: noop, changed: noop, company: "COMPANY" }));
assert.ok(!closed.includes("cc-proposal-detail"));
assert.ok(!closed.includes('data-slot="cc-pending-push"'));
const body = (view: any, error = "") => renderToStaticMarkup(createElement(ProposalBody, { view, error, busy: false, onPush: noop }));
assert.match(body(null), /cc-spinner/);
assert.ok(!body(null).includes("cc-pending-push"));
assert.equal(body(null, "Not permitted"), "");
const view: any = {
  document: "p1", account_set: { key: "s:\\69exp\\abc", label: "ABC 69" },
  items: [
    { kind: "party", label: "Express record", value: "S001", value_label: "S001 Makro" },
    { kind: "account", label: "Expense account", value: "5300", value_label: "5300 Supplies" },
    { kind: "payment", label: "Payment", value: "credit", value_label: "Credit" },
    { kind: "vat", label: "Tax on this receipt", value: "claim", value_label: "Claim VAT" },
    { kind: "item", label: "Stock item", value: "P1,P2", value_label: "P1 Paper, P2" },
  ],
  date: "2026-09-20", ref_no: "INV-p1", party: "Makro", party_tax: "0105548064214", before_vat: "1000.47", vat: "70.03", total: "1070.5",
};
const open = body(view);
const shown = [...open.matchAll(/<dt[^>]*>([^<]*)<\/dt><dd[^>]*>([^<]*)<\/dd>/g)].map((m) => [m[1], m[2]]);
assert.deepEqual(shown, [
  ["Account set", "ABC 69"], ["Party", "S001 Makro"], ["Expense account", "5300 Supplies"], ["Payment", "Credit"],
  ["Tax on receipts", "Claim VAT"], ["Item", "P1 Paper, P2"], ["Date", "2026-09-20"], ["Document no.", "INV-p1"],
  ["Counterparty", "Makro"], ["Before VAT", "1,000.47"], ["VAT", "70.03"], ["Total", "1,070.50"],
]);
assert.ok(open.indexOf("cc-proposal-detail") < open.indexOf('data-slot="cc-pending-push"'));
assert.match(open, /<button type="button" class="cc-card-btn self-end" data-primary="" data-slot="cc-pending-push">Push<\/button>$/);
// 读不到名称时服务端回码：照码显示；空的项不列
assert.deepEqual(proposalRows({ ...view, account_set: { key: "s:\\x", label: "" }, items: [{ kind: "department", label: "", value: "D1", value_label: "" }],
  before_vat: "", vat: "", party: "" }), [["Account set", "s:\\x"], ["Department", "D1"], ["Date", "2026-09-20"], ["Document no.", "INV-p1"], ["Total", "1,070.50"]]);
// 取内容：GET，只带单据编号
g.respond = async () => ({ ok: true, status: 200, json: async () => ({ message: view }) });
const urls: Array<[string, string]> = [];
const fetchBefore = g.fetch;
g.fetch = async (url: string, init: any = {}) => (urls.push([String(url), String(init.method ?? "GET")]), fetchBefore(url, init));
const got = await loadProposal({ document: "p1" });
g.fetch = fetchBefore;
assert.equal(got.account_set.label, "ABC 69");
assert.equal(g.calls.at(-1).method, "/api/method/pearnly_cowork.assistant.pending_api.proposal_detail");
assert.equal(g.calls.at(-1).body, null);
assert.equal(urls.length, 1);
assert.match(urls[0][0], /pending_api\.proposal_detail\?document=p1$/);
assert.equal(urls[0][1], "GET");
""")
        self.run_page(r"""
import { proposalRows } from "@/components/pending";
const view: any = { document: "p1", account_set: { key: "k", label: "T.7" }, items: [
  { kind: "payment", label: "", value: "cash", value_label: "Cash" }, { kind: "vat", label: "", value: "expense", value_label: "Expense it" },
  { kind: "payment", label: "", value: "HS", value_label: "Cash" }],
  date: "2026-09-20", ref_no: "INV-1", party: "Makro", before_vat: "1000", vat: "70", total: "1070" };
// 现 / 赊、抵 / 记费用用当场选同一套词（optionsOf 的 FIXED）；销项的单据类型用服务端的名称
assert.deepEqual(proposalRows(view), [["账套", "T.7"], ["付款方式", "现金"], ["票面税额", "记费用"], ["付款方式", "Cash"], ["日期", "2026-09-20"],
  ["单号", "INV-1"], ["对方", "Makro"], ["税前", "1,000.00"], ["税额", "70.00"], ["合计", "1,070.00"]]);
""", lang="zh")
        self.run_page(r"""
import { proposalRows } from "@/components/pending";
const view: any = { document: "p1", account_set: { key: "k", label: "T.7" }, items: [], date: "2026-09-20", ref_no: "INV-1", party: "Makro",
  before_vat: "1000", vat: "70", total: "1070" };
assert.deepEqual(proposalRows(view).map(([label]) => label), ["ชุดบัญชี", "วันที่", "เลขที่เอกสาร", "คู่ค้า", "ยอดก่อนภาษี", "ภาษีมูลค่าเพิ่ม", "ยอดรวม"]);
""", lang="th")

    def test_an_mrerp_menu_stop_is_chosen_on_the_spot_and_pushed_again(self):
        # 2026-10-19：MR.ERP 停在要选导入菜单 / 默认值的单，待处理页与「本月」卡当场选（action mrerp），不再只能交给 CC。
        # 11-05 起同当场选一样是一张提问卡（PendingAsk）：共用写账前置判定（write_precheck check）出题，「提交」交回判定接口记下并重推
        self.run_page(r"""
import { mrerpChoosable, PendingItems } from "@/components/pending";
import { askActions, itemQuestion, itemsOfCheck, keyAnswers } from "@/components/tool-uis/ask-shared";
import { mrerpException } from "@/lib/month";
const stop: any = { code: "push_failed", stage: "entry", severity: "action", action: "mrerp", group: "failed", document: "r1", ...doc,
  invoice_no: "INV-r1", reason_label: "Choose the MR.ERP menu", choice: { connection: "M1", account_set_key: "12:3", kinds: [] } };
assert.equal(mrerpException(stop), true);
assert.equal(mrerpException({ ...stop, choice: null }), false);
const item = pendingOf(stop, "COMPANY");
assert.equal(item.action, "mrerp");
assert.equal(mrerpChoosable(item), true);
// 待处理列表：要选的进提问卡，不再单列一行；只有交给 CC 的那一张带「交给 CC」
const page = renderToStaticMarkup(createElement(PendingItems, { items: [item, pendingOf(mismatch, "COMPANY")], error: "", done: noop, changed: noop, company: "COMPANY" }));
assert.match(page, /data-slot="cc-pending-ask"/);
assert.ok(!page.includes("cc-pending-mrerp"));
assert.equal((page.match(/data-slot="cc-hand-to-cc"/g) ?? []).length, 1);
// 「本月」卡：收着的一行，点开才判定
const card = html(withItems([stop]));
assert.match(card, /data-slot="cc-pending-ask" data-variant="row"/);
assert.equal(g.calls.length, 0);
g.respond = async () => ({ ok: true, status: 200, json: async () => ({ message: { groups: [{ group: "book", items: [
  { key: "km", kind: "mrerp_menu", subject: "purchase", label: "Purchase (goods)", state: "open", value: "",
    options: [{ code: "68", name: "ซื้อ" }, { code: "454", name: "ซื้อ2" }], docs: ["r1"] }] }] } }) });
const items = itemsOfCheck(await askActions.check("COMPANY", ["r1"]));
assert.equal(g.calls.at(-1).method, "/api/method/pearnly_core.write_precheck.api.check");
const questions = items.map((i) => itemQuestion(i, "COMPANY"));
assert.equal(questions[0]!.options.length, 2);                  // 没有预选：两个菜单都列出、都不默认选
g.respond = async () => ({ ok: true, status: 200, json: async () => ({ message: {} }) });
await askActions.remember("COMPANY", ["r1"], keyAnswers(items, questions, { answers: [{ header: "", question: "", labels: [questions[0]!.options[0]!.label] }] }));
assert.equal(g.calls.at(-1).method, "/api/method/pearnly_core.write_precheck.api.answer");
assert.deepEqual(g.calls.at(-1).body, { company: "COMPANY", doc_ids: '["r1"]', answers: JSON.stringify([{ key: "km", value: "68" }]), resume: 1 });
""")

    def test_a_push_that_stops_for_a_choice_never_shows_the_reason_code(self):
        # 10-19 验收：推一张提议停在要人选时，行里先冒出原始码「choice_needed:account」约 1 秒才刷新。现在要人选（needs_choice，或停下
        # 原因是 choice_needed:*）不报错、直接重取；其余显示服务端给人看的话，没有就写通用的「推送失败」。当场选、换账套两行同一套
        self.run_page(r"""
import { pushOutcome } from "@/lib/companies";
const failed = "Push failed";
assert.deepEqual(pushOutcome({ document: "p1", status: "sent" }, failed), { kind: "done" });
assert.deepEqual(pushOutcome({ document: "p1", status: "already_success" }, failed), { kind: "done" });
assert.deepEqual(pushOutcome({ document: "p1", status: "needs_choice", reason: "choice_needed:account", reason_label: "Choose the expense account" }, failed), { kind: "choose" });
assert.deepEqual(pushOutcome({ document: "p1", status: "manual", reason: "choice_needed:party,account" }, failed), { kind: "choose" });
assert.deepEqual(pushOutcome({ document: "p1", status: "failed", reason: "account_match:period", reason_label: "Period mismatch" }, failed),
  { kind: "error", text: "Period mismatch" });
assert.deepEqual(pushOutcome({ document: "p1", status: "failed", reason: "account_match:period" }, failed), { kind: "error", text: "Push failed" });
assert.deepEqual(pushOutcome({ document: "p1", status: "failed", reason: "update_needed", reason_label: "update_needed" }, failed),
  { kind: "error", text: "Push failed" });  // 服务端翻不了的原因，给人看的话就是码本身
assert.deepEqual(pushOutcome({ document: "p1", status: "waiting_for_cc", reason: "reading", reason_label: "Reading the account set" }, failed),
  { kind: "error", text: "Reading the account set" });
""")
        pending = read("components/pending.tsx")
        # 当场选、换账套 11-05 起是提问卡（存下答案后重取列表，不显示原因码）；推送提议那一行照旧
        for name in ("ProposalRow",):
            row = pending.split(f"export const {name}: FC<", 1)[1].split("\n};", 1)[0]
            self.assertIn("pushOutcome(", row, name)
            self.assertIn("co.ledger.code.push_failed!", row, name)
            self.assertNotRegex(row, r"setError\(result\.reason", name)  # 不再把原因码显示出来
        self.assertIn('else if (outcome.kind === "choose") onChanged();', pending.split("export const ProposalRow: FC<", 1)[1])
        ask = pending.split("export const PendingAsk: FC<", 1)[1].split("\n};", 1)[0]
        self.assertIn("await askActions.remember(company, docs, answers);", ask)
        # 一次最多判 200 张（服务端上限）：超过时先出这一批，答完列表重取、接着出下一批（M9：原来整批「请求无效」）
        self.assertIn("items.slice(0, ASK_DOCS).map((item) => item.document)", ask)
        self.assertIn("const ASK_DOCS = 200;", pending)
        self.assertIn("onChanged();", ask)
        self.assertNotIn("reason", ask)

    def test_rows_stay_within_a_phone_width(self):
        # 手机同一组件（会话栏照 ERP 手机端）：行里的字可截断；「推送」在展开后（同当场选那一行的展开：卡片按钮靠右，手机 44）
        pending = read("components/pending.tsx")
        row = pending.split("export const ProposalRow: FC<", 1)[1].split("\n};", 1)[0]
        self.assertIn('className={head ? "cc-pending-toggle cc-panel-row" : "cc-pending-toggle flex min-w-0 items-center gap-(--cc-space-8) text-start"}', row)
        self.assertIn("{open && <ProposalBody view={view} error={error} busy={busy} onPush={() => void push()} />}", row)
        body = pending.split("export const ProposalBody: FC<", 1)[1].split("\n);\n", 1)[0]
        self.assertIn('<ProposalDetail view={view} />\n        <button type="button" className="cc-card-btn self-end" data-primary="" data-slot="cc-pending-push"', body)
        # 展开后的内容是两列只读行（左类别名、右值，放不下的值换行），只用标准类与变量
        detail = pending.split("export const ProposalDetail: FC<", 1)[1].split("\n);\n", 1)[0]
        self.assertIn('<div key={i} className="flex min-w-0 items-baseline justify-between gap-(--cc-space-12)">', detail)
        self.assertIn('<dd className="min-w-0 text-end text-ink wrap-break-word">{value}</dd>', detail)
        self.assertNotIn("cc-proposal-detail {", read("globals.css"))
        ledger = read("components/month-ledger.tsx")
        self.assertNotIn("cc-month-group-head", ledger)
        self.assertIn('<Marquee className="min-w-0 flex-1 truncate">{co.ledger.automation}</Marquee>', ledger)
        css = read("globals.css")
        self.assertIn("flex-shrink: 0; align-items: center; gap: var(--cc-space-4); height: var(--cc-list-btn);", css)  # .cc-btn-sm 不缩（间距照标准化 B1 走 --cc-space-4）
        # 只用 globals.css 现有的零件与变量：这一批不加新样式
        self.assertNotIn("cc-month-automation {", css)
        self.assertNotIn("cc-pending-proposal {", css)
        # 没有确认步骤、不加说明文字
        self.assertNotIn("confirm(", row)
        self.assertNotIn("window.confirm", ledger)


AUTO = r"""
const withTier = (tier: string, reason: string) => ({ ...month, automation: { tier, since: "2026-09-01T03:00:00Z", reason } });
const doc = { invoice_no: "INV-p1", counterparty: "Makro", amount: "1070.50", date: "2026-09-20", filename: "" };
const proposalItem: any = { code: "cc_proposal", stage: "entry", severity: "action", action: "push", group: "cc_proposal",
  document: "p1", ...doc, reason_label: "", choice: { connection: "C1", account_set_key: "S:\\69EXP\\ABC", kinds: [] } };
const mismatch: any = { code: "written_mismatch", stage: "verify", severity: "action", action: "open", group: null,
  document: "m1", ...doc, invoice_no: "INV-m1", detail: "refnum" };
const judged: any = { code: "cc_judged", stage: "entry", severity: "info", action: "open", group: null,
  document: "a2", ...doc, invoice_no: "INV-a2" };
const withItems = (items: any[]) => ({ ...month, exceptions: { items, total: items.length, counts: {} } });
"""


if __name__ == "__main__":
    unittest.main()
