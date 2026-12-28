// 通用提问卡片（工具 ask_user，形状照 Claude Code 的 AskUserQuestion；用户 11-05：卡片 1:1 照 Code 的原生提问卡片，组件固定，问什么、
// 几道题、什么选项由 CC 按当前情况决定）的纯函数，不碰 React：
//   - 入参 {questions: 1–4 题}，每题 {question, header（≤12 字）, multiSelect, options: 2–4 个 {label, description}}；推荐项排第一、
//     label 带「(推荐)」，默认选中（这就是预选）；「其他」由卡片自己加，不在 options 里。我们多认一个可选的 search（「其他」接服务端
//     可搜索的选择框：{company, doc_id, kind}）与 choices（「其他」里可选的全部值，页面自己出题时给）。
//   - 每题此刻的答（选了哪几个 label、「其他」打的字或选的值、跳过）；整理成 {answers: [{header, question, labels, other?, skipped?}]}，
//     按题序，没答的题算跳过。ask_user 的作答随对话的「允许」交给服务端（confirm 的确认项带 answers：[{labels, other?, skipped?}]，
//     W2 定稿），服务端记下、以 user.custom_tool_result 交回模型。
//   - show_if（11-09 测试机：选了「按服务录入」还问出库仓）：{question: 前面第几题, labels}，那一题选中其中之一才问，否则藏起、交回 not_asked。
//   - 页面自己出题的两处（对话末尾的待处理框按共用判定的回包、代录中途那一张按站点 precheck 的要选项）：一项一题；答案再换回
//     判定接口的 [{key, value}] 或代录 task_answer 的 {单据: [{kind, subject, value, label}]}。
// 字走 i18n（ask.*）。

import { ask, op } from "@/i18n";
import { getMethod, postMethod } from "@/lib/frappe";
import { type ChoiceOption, optionLabel } from "./operator-words";
import type { PrecheckNeed } from "./operator-shared";

// ── 形状（AskUserQuestion）──────────────────────────────────────────────────
export { ASK_TOOL } from "@/lib/approval-card";
/** 一个选项。value：编码（页面 / 服务端出题时给，交回时按它换回）；recommended：推荐项（显示「推荐」徽章、默认选中，引导卡由服务端标）。 */
export type AskOption = { label: string; description?: string; value?: string; recommended?: boolean;
  /** 历史推荐：显示「推荐」徽章但不默认选中（用户 12-17 存货题「保留推荐但不预选」）。 */ hint?: boolean;
  /** 选它还要填一个数（A3 四题 11-16：单位题「填换算」、成本题「填单位成本」）：交回「码:数」，数要大于 min_exclusive */
  entry?: { input: "number"; min_exclusive?: string };
  /** 选它时下面跟一个勾选框（引导卡：存货题选「新建」时的「允许负库存」，12-17）：这里是勾选框的字，默认不勾 */
  check?: string };
/** 「其他」接服务端搜索：搜哪类（accounts / products …）、按哪家公司哪张单定账套。 */
export type AskSearch = { company: string; doc_id?: string; kind: string; /** 在哪段对话里搜：对话里的卡片按本对话账套；网页待处理不带 */ session?: string };
export type AskQuestion = {
  question: string;
  header?: string;
  multiSelect?: boolean;
  options: AskOption[];
  search?: AskSearch;
  /** 「其他」里可选的全部值（页面自己出题时给；编码 → 说法）；不给就是打字。 */
  choices?: ChoiceOption[];
  /** 前面第几题（从 1 起）选中这几个之一才问（工具入参 show_if）。 */
  showIf?: { question: number; labels: string[] };
  /** 前面这几题（从 1 起）都答完才问；有 labels 的还要其中一题选中它（整单一题的费用科目等全部物料题，12-22）。 */
  waits?: { questions: number[]; labels?: string[] };
  /** 题目下面一行灰字（引导卡：这一题管哪家几张单）。 */
  subtitle?: string;
  /** 描述句（用户 12-17：为什么问 + 请做什么，服务端按本轮语言给）：卡片左上角放它、取代题名；题名 ``question`` 留给答过后那一行。 */
  prompt?: string;
  /** 必答（提问重做 12-16 用户：CC 上写账要人选的题必选、关不掉）：不出「跳过」，选了才能下一步。 */
  required?: boolean;
  /** 原件（提问重做 12-16：看得到是哪张票；服务端给地址与说法，`write_precheck.api._with_reasons` / `guide.documents._translate`）。 */
  original?: { url: string; label: string };
  /** 不出「其他」（引导卡：选项来自主档、不许自己填的题，服务端定）。 */
  noOther?: boolean;
  /** 「其他」只认从列表里点的一条，打的字不算答了（页面自己出题、交回编码的题：服务端只认编码，打字会被拒）。 */
  pickOnly?: boolean;
  /** 题自己的键（引导卡：服务端题的 key）：题目换了（点源题后按暂答重判，车 2）按它接回原来的答（`carryStates`）。 */
  id?: string;
  /** 源题（服务端标 drives）：答了它，别的题要按这个答重判（引导卡当场补出依赖题，车 2）。 */
  drives?: boolean;
};
export type AskInput = { questions: AskQuestion[] };

/** 一题此刻的答：选了的 label（单选至多一个）；other：选了「其他」时打的字或选的值（null = 没选「其他」）；skipped：点了「跳过」。 */
export type AskState = { labels: string[]; other: string | null; otherCode?: string; skipped?: boolean;
  /** 点中的是第几个选项（选中态与交回按它，不按字；12-18 真机 B：同名两项点第 2 项记成第 1 项） */ picks?: number[];
  /** 带 entry 的选项填的数（按选项 label 记） */ entries?: Record<string, string>;
  /** 带 check 的选项勾没勾：按选项在本题 options 里的序号记（同选中按序号，不按显示文字：同名两项不串，12-18） */
  checks?: Record<number, boolean> };
/** 交回的一题。other：选「其他」时打的字，或选的条目「编码 名称」（给模型看的，W2 约定）；code：选的条目的编码（页面自己出题时
 *  存答案用，不交给模型）；skipped：跳过（含没答的）。 */
export type AskAnswer = { header: string; question: string; labels: string[]; other?: string; code?: string; skipped?: true; not_asked?: true;
  entries?: Record<string, string>;
  /** 带 check 的选项勾没勾：按选项的键（``value``，没有键的按序号）交回，文字只给人看（12-18） */ checks?: Record<string, boolean>;
  /** 点中的选项自己的键（选项给了 value 的：页面自己出的题，编码 / 账套键）；页面按它取值，不按字反查。模型出的 ask_user 选项没有键，
   *  不带这一项（照 labels 交回给模型） */ values?: string[] };
export type AskResult = { answers: AskAnswer[] };

/** 推荐项：服务端 / 页面标了 recommended，或模型照旧在名字后面写了「(推荐)」（四语，大小写不论；日文「おすすめ」以前认不出，审计 D-4）。
 *  显示时去掉名字后缀、改成独立的「推荐」徽章（用户 11-12 批准的改已有文案）。 */
const RECOMMENDED = /\s*[(（]\s*(推荐|recommended|แนะนำ|おすすめ)\s*[)）]\s*$/i;
export const isRecommended = (option: AskOption | undefined) => !!option && (!!option.recommended || RECOMMENDED.test(option.label));
/** 选项显示的名字：去掉「(推荐)」后缀（推荐改由徽章表示）。 */
export const shownLabel = (label: string) => label.replace(RECOMMENDED, "");

/** 入参整理：最多 4 题；每题至少要有问题；选项去掉空的（最多 4 个，「其他」另加）。读不出的回空数组。 */
export function questionsOf(input: unknown): AskQuestion[] {
  const raw = (input && typeof input === "object" ? (input as { questions?: unknown }).questions : null) ?? [];
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((q): q is Record<string, unknown> => !!q && typeof q === "object" && typeof (q as { question?: unknown }).question === "string")
    .slice(0, 4)
    .map((q) => ({
      question: String(q.question),
      header: typeof q.header === "string" ? q.header : "",
      multiSelect: q.multiSelect === true,
      options: (Array.isArray(q.options) ? q.options : [])
        .filter((o): o is { label: string; description?: unknown } => !!o && typeof (o as { label?: unknown }).label === "string" && !!(o as { label: string }).label.trim())
        .slice(0, 4)
        .map((o) => ({ label: o.label, description: typeof o.description === "string" ? o.description : "" })),
      ...(q.search && typeof q.search === "object" ? { search: q.search as AskSearch } : {}),
      ...(Array.isArray(q.choices) ? { choices: q.choices as ChoiceOption[] } : {}),
      ...showIfOf(q.show_if),
    }));
}

function showIfOf(raw: unknown): { showIf?: { question: number; labels: string[] } } {
  if (!raw || typeof raw !== "object") return {};
  const { question, labels } = raw as { question?: unknown; labels?: unknown };
  if (typeof question !== "number" || !Array.isArray(labels)) return {};
  return { showIf: { question, labels: labels.filter((l): l is string => typeof l === "string") } };
}

/** 此刻要问的题（下标）：没有 show_if 的都问；有的看前面那一题此刻选中的（那一题自己被藏起来就当没选）。 */
export function shownQuestions(questions: readonly AskQuestion[], states: readonly (AskState | undefined)[]): number[] {
  const shown: boolean[] = [];
  questions.forEach((q, i) => {
    if (q.waits) {
      const waits = q.waits.questions.map((n) => n - 1).filter((n) => shown[n]);
      shown[i] = waits.every((n) => answered(states[n], questions[n]))
        && (!q.waits.labels || waits.some((n) => (states[n]?.labels ?? []).some((l) => q.waits!.labels!.includes(l))));
      return;
    }
    const at = q.showIf ? q.showIf.question - 1 : -1;
    shown[i] = !q.showIf || (at >= 0 && at < i && !!shown[at] && !states[at]?.skipped && (states[at]?.labels ?? []).some((l) => q.showIf!.labels.includes(l)));
  });
  return questions.map((_, i) => i).filter((i) => shown[i]);
}

/** 初始的答：preselect 时推荐项（第一个、带「(推荐)」）默认选中（模型提的 ask_user，同 Claude）；写账前要人定的题（引导卡、代录开始 /
 *  中途卡、待处理）preselect=false：推荐项只排第一、标「推荐」，不预选，点了才算（用户口径 11-16：钱的事不做默认勾选）。 */
export function initialStates(questions: readonly AskQuestion[], preselect = true): AskState[] {
  return questions.map((q) => (preselect && isRecommended(q.options[0]) ? { labels: [q.options[0]!.label], picks: [0], other: null }
    : { labels: [], other: null }));
}

/** 题目换了（引导卡点了源题、按卡上的暂答重判回来的整张题，车 2）：同一个 ``id`` 的题接回原来的答，选项按自己的值（value，没有按字）
 *  对回新的序号（点中的 picks 与勾选框 checks 同样），对不上的那一项清掉；新出的题空着（不预选）；没了的题连答案一起丢。没有 ``id`` 的题按原来的规矩：题数一样照旧，不一样重来。 */
export function carryStates(before: readonly AskQuestion[], states: readonly AskState[], after: readonly AskQuestion[], preselect = true): AskState[] {
  if (!after.every((q) => q.id) || !before.every((q) => q.id)) {
    return before.length === after.length ? [...states] : initialStates(after, preselect);
  }
  const fresh = initialStates(after, preselect);
  return after.map((question, i) => {
    const at = before.findIndex((q) => q.id === question.id);
    const state = at >= 0 ? states[at] : undefined;
    if (!state) return fresh[i]!;
    const old = before[at]!;
    const key = (o: AskOption | undefined) => (o ? o.value ?? o.label : "");
    const same = old.options.length === question.options.length && old.options.every((o, n) => key(o) === key(question.options[n]));
    if (same) return state;
    const picked = state.picks ?? state.labels.map((l) => old.options.findIndex((o) => o.label === l));
    const picks = picked.map((n) => question.options.findIndex((o) => key(o) === key(old.options[n]))).filter((n) => n >= 0);
    const labels = picks.map((n) => question.options[n]!.label);
    // 勾选框（允许负库存）按选项序号记：同选中一样按选项的值对回新序号，对不上的那一项丢掉
    const moved = (n: number) => question.options.findIndex((o) => key(o) === key(old.options[n]));
    const checks = state.checks ? Object.fromEntries(Object.entries(state.checks)
      .map(([n, on]) => [moved(Number(n)), on] as const).filter(([n]) => n >= 0)) : undefined;
    return { ...state, picks, labels, ...(state.entries ? { entries: Object.fromEntries(Object.entries(state.entries).filter(([l]) => labels.includes(l))) } : {}),
      ...(checks ? { checks } : {}) };
  });
}

/** 卡上的题换成重判回来的整张：已经在卡上的不换位置，新出的接在最后（同网页弹窗 `choice-dialog.js` 的 follow），带 ``when`` 的仍排在它等的题后面。
 *  原来照服务端的顺序整张换，新题会排到答过的题前面，人已经翻过去了，容易漏（12-24）。 */
export function keepOrder<T extends { key: string; when?: AskWhen }>(shown: readonly T[], next: readonly T[]): T[] {
  const rank = new Map(shown.map((q, i) => [q.key, i]));
  const place = (q: T, i: number) => rank.get(q.key) ?? shown.length + i;
  const todo = next.map((q, i) => ({ q, at: place(q, i) })).sort((a, b) => a.at - b.at).map(({ q }) => q);
  const here = new Set(next.map((q) => q.key));
  const done = new Set<string>();
  const out: T[] = [];
  while (todo.length) {
    const free = todo.findIndex((q) => !q.when || whenKeys(q.when).every((key) => key === q.key || !here.has(key) || done.has(key)));
    const [q] = todo.splice(Math.max(free, 0), 1);   // 互相等的（产品写错）照原样
    done.add(q!.key);
    out.push(q!);
  }
  return out;
}

/** 题换了以后停在哪一页：原来看着的那一题在新卡里的页码；它没了（或没轮到）回 null，照旧停在这一页。 */
export function samePage(before: readonly AskQuestion[], states: readonly AskState[], pos: number, after: readonly AskQuestion[],
  carried: readonly AskState[]): number | null {
  const shown = shownQuestions(before, states);
  const at = shown[Math.min(pos, shown.length - 1)];
  const id = at === undefined ? undefined : before[at]!.id;
  if (!id) return null;
  const now = shownQuestions(after, carried).findIndex((i) => after[i]!.id === id);
  return now >= 0 ? now : null;
}

// ── 答了还没交的存本机（12-22，`drafts.saveCard`）─────────────────────────────────────────────────
/** 存下的一题：选项按自己的键（value，没有按字）记，不按序号、也不按题的顺序——回来时选项可能换了序、多了几项。 */
export type KeptAnswer = { picks?: string[]; other?: string; otherCode?: string; skipped?: true; entries?: Record<string, string>; checks?: Record<string, boolean> };
export type KeptAnswers = { at: string; answers: Record<string, KeptAnswer> };

const optionKey = (option: AskOption) => option.value ?? option.label;
/** 题的键：引导卡是服务端的 key；模型出的题没有键，用序号加题面。 */
export const questionKey = (question: AskQuestion, index: number) => question.id ?? `${index}|${question.question}`;

/** 此刻的答 → 存下的样子；没答过的题、没轮到的题（show_if）不存；一题都没有回 null。 */
export function packAnswers(questions: readonly AskQuestion[], states: readonly AskState[], at: number): KeptAnswers | null {
  const answers: Record<string, KeptAnswer> = {};
  for (const i of shownQuestions(questions, states)) {
    const [q, s] = [questions[i]!, states[i]];
    if (!s) continue;
    const picked = q.options.flatMap((o, n) => (isPicked(s, n, o.label) ? [[o, n] as const] : []));
    if (!picked.length && s.other === null && !s.skipped) continue;
    const entries = picked.filter(([o]) => s.entries?.[o.label]).map(([o]) => [optionKey(o), s.entries![o.label]!]);
    const checks = picked.filter(([, n]) => s.checks?.[n] !== undefined).map(([o, n]) => [optionKey(o), s.checks![n]!]);
    answers[questionKey(q, i)] = {
      ...(picked.length ? { picks: picked.map(([o]) => optionKey(o)) } : {}),
      ...(s.other !== null ? { other: s.other } : {}), ...(s.otherCode ? { otherCode: s.otherCode } : {}), ...(s.skipped ? { skipped: true as const } : {}),
      ...(entries.length ? { entries: Object.fromEntries(entries) } : {}), ...(checks.length ? { checks: Object.fromEntries(checks) } : {}),
    };
  }
  return Object.keys(answers).length ? { at: questions[at] ? questionKey(questions[at]!, at) : "", answers } : null;
}

/** 存下的一题 → 这一题此刻的答：选项已经没有了的不接（那一题空着，重新选）；对不上回 null。 */
export function unpackAnswer(question: AskQuestion, kept: KeptAnswer | undefined): AskState | null {
  if (!kept || typeof kept !== "object") return null;
  const wanted = Array.isArray(kept.picks) ? kept.picks : [];
  const picks = wanted.map((key) => question.options.findIndex((o) => optionKey(o) === key)).filter((n) => n >= 0);
  const other = typeof kept.other === "string" && !question.noOther ? kept.other : null;
  if (!picks.length && other === null && !(kept.skipped && !question.required)) return null;
  const by = <T,>(from: Record<string, T> | undefined, name: (n: number) => string | number) =>
    Object.fromEntries(picks.flatMap((n) => { const v = from?.[optionKey(question.options[n]!)]; return v === undefined ? [] : [[name(n), v] as const]; }));
  return { picks, labels: picks.map((n) => question.options[n]!.label), other, ...(other !== null && kept.otherCode ? { otherCode: kept.otherCode } : {}),
    ...(kept.skipped && !question.required ? { skipped: true } : {}),
    ...(kept.entries ? { entries: by(kept.entries, (n) => question.options[n]!.label) } : {}), ...(kept.checks ? { checks: by(kept.checks, (n) => n) } : {}) };
}

/** 读回来的东西是不是存下的样子（坏数据当没有）。 */
export const keptAnswers = (raw: unknown): KeptAnswers | null =>
  raw && typeof raw === "object" && (raw as KeptAnswers).answers && typeof (raw as KeptAnswers).answers === "object" ? (raw as KeptAnswers) : null;

/** 这个选项此刻选中没有：记了点中的序号就按序号（同名两项各是各的），旧状态照字。 */
export const isPicked = (state: AskState, index: number, label: string) =>
  state.picks ? state.picks.includes(index) : state.labels.includes(label);

/** 点了一个选项：单选换成它（并取消「其他」），多选加上或去掉。 */
export function toggle(question: AskQuestion, state: AskState, label: string, index?: number): AskState {
  const at = index ?? question.options.findIndex((o) => o.label === label);
  if (!question.multiSelect) return { labels: [label], picks: [at], other: null, ...(state.entries ? { entries: state.entries } : {}),
    ...(state.checks ? { checks: state.checks } : {}) };
  const picks = state.picks ?? state.labels.map((l) => question.options.findIndex((o) => o.label === l));
  const has = picks.includes(at);
  const next = has ? picks.filter((i) => i !== at) : [...picks, at];
  return { ...state, skipped: false, picks: next, labels: next.map((i) => question.options[i]?.label ?? "").filter(Boolean) };
}

/** 点了「其他」：单选只剩它，多选开 / 关它。 */
export function toggleOther(question: AskQuestion, state: AskState): AskState {
  if (!question.multiSelect) return { labels: [], other: state.other ?? "" };
  return { ...state, skipped: false, other: state.other === null ? "" : null, otherCode: undefined };
}

/** 带 entry 的选项填的数对不对：是数、且大于 min_exclusive（没给就只要是数）。 */
export function entryOk(entry: NonNullable<AskOption["entry"]>, text: string | undefined): boolean {
  const clean = String(text ?? "").trim();
  if (!/^\d+(\.\d+)?$/.test(clean)) return false;
  return entry.min_exclusive === undefined || Number(clean) > Number(entry.min_exclusive);
}

/** 这一题答了没有（选了选项，或「其他」填了字 / 选了值）；给了题目时，选中的带 entry 的选项还要填好数。 */
export const answered = (state: AskState | undefined, question?: AskQuestion) =>
  !!state && !state.skipped && (state.labels.length > 0 || (!!(state.other ?? "").trim() && (!question?.pickOnly || !!(state.otherCode ?? "").trim())))
  && !(question?.options ?? []).some((o) => o.entry && state.labels.includes(o.label) && !entryOk(o.entry, state.entries?.[o.label]));

/** 提交：按题序，没答的算跳过。 */
export function resultFrom(questions: readonly AskQuestion[], states: readonly AskState[]): AskResult {
  const shown = new Set(shownQuestions(questions, states));
  return {
    answers: questions.map((q, i) => {
      const s = states[i];
      const base = { header: q.header ?? "", question: q.question };
      if (!shown.has(i)) return { ...base, labels: [], not_asked: true as const };
      if (!answered(s, q)) return { ...base, labels: [], skipped: true as const };
      const other = (s!.other ?? "").trim();
      const code = (s!.otherCode ?? "").trim();
      const entries = Object.fromEntries(q.options.filter((o) => o.entry && s!.labels.includes(o.label)).map((o) => [o.label, (s!.entries?.[o.label] ?? "").trim()]));
      const checks = Object.fromEntries(q.options.flatMap((o, i) => o.check && isPicked(s!, i, o.label)
        ? [[o.value ?? String(i), !!s!.checks?.[i]] as const] : []));
      // 点中项自己的键（选项给了 value 才有）：页面按它取值（`itemValue`、`guideAnswersOf`），同名两项不会对错
      const values = (s!.picks ?? []).map((i) => q.options[i]?.value ?? "");
      const keyed = values.length > 0 && values.every(Boolean);
      return { ...base, labels: [...s!.labels], ...(other ? { other } : {}), ...(other && code ? { code } : {}),
        ...(Object.keys(entries).length ? { entries } : {}), ...(Object.keys(checks).length ? { checks } : {}), ...(keyed ? { values } : {}) };
    }),
  };
}

/** 随「允许」交给服务端的作答（confirm 的 answers）：按题序，每题只留选的、「其他」、跳过。 */
export function confirmAnswers(result: AskResult): Array<{ labels: string[]; other?: string; skipped?: true; not_asked?: true }> {
  return result.answers.map((a) =>
    a.not_asked ? { labels: [], not_asked: true as const } : a.skipped ? { labels: [], skipped: true as const } : { labels: a.labels, ...(a.other ? { other: a.other } : {}) },
  );
}

/** 点完后卡片标题：按答过的那几题（结果里自带题头）拼，不按此刻的题 —— 开始前卡片答完后站点按新状态重新出题，题变了（多了存货科目组），
 *  标题照新题写成「付款方式 · 存货 · 存货科目组」、下面一行却是付款 / 存货 / 仓库（11-22 测试环境）。没有结果（取消、过期）照此刻的题。 */
export function answeredTitle(questions: readonly AskQuestion[], result: AskResult | null | undefined): string {
  const answers = result?.answers ?? [];
  if (answers.length) {
    const shown = answers.filter((a) => !a.not_asked);
    return shown.length === 1 ? shown[0]!.question || shown[0]!.header : shown.map((a) => a.header || a.question).join(" · ");
  }
  if (questions.length === 1) return questions[0]!.question;
  return questions.map((x) => x.header || x.question).join(" · ");
}

/** 点完那一行（同允许卡片点完只剩一行淡色所选）：每题「标签：所选」，跳过的写「跳过」。 */
export function answeredLine(result: AskResult | null | undefined): string {
  return (result?.answers ?? [])
    .filter((a) => !a.not_asked)
    .map((a) => {
      const shown = a.skipped ? ask.skip : [...a.labels, ...(a.other ? [a.other] : [])].join("、");
      return a.header ? `${a.header}：${shown}` : shown;
    })
    .join(" · ");
}

// ── 页面自己出题（待处理框、代录中途那一张）──────────────────────────────────────
/** 一个要定的项（共用判定 write_precheck 回包里没定下的那一项，或代录 precheck 的一项 needed）。 */
export type AskItem = {
  key: string;
  kind: string;
  subject: string;
  label: string;
  /** 预选值（没有 = 未定）。 */
  value?: string;
  value_label?: string;
  /** 预选值的依据（服务端按本轮语言给，`write_precheck.api._with_reasons`）：显示在推荐项下面（12-04 ②）。 */
  why?: string;
  /** 题下那一行（提问重做 12-16，服务端按本轮语言给）：对方 · 这一行「数量 × 单价」· 管多久。 */
  detail?: string;
  /** 描述句（用户 12-17，服务端按本轮语言给）：卡片左上角。 */
  prompt?: string;
  /** 原件地址与说法（服务端给）。 */
  original?: { url: string; label: string };
  options?: ChoiceOption[];
  search?: string;
  docs: string[];
  /** 这一项涉及的单号（共用判定 `write_precheck.merge` 的 refs）：题目上写，看得出问的是哪张（12-04 真机） */
  refs?: string[];
  /** 只在等的那几项答完 / 选成 value 时才成立（共用判定的 when）。 */
  when?: AskWhen;
  /** 共用判定给的分组（科目题按它叫费用科目 / 收入科目 / 存货科目，`write_precheck.contracts.group_of`）。 */
  group?: string;
};

const NEW = "__new__";
/** 一项的分类名：对方按方向写客户 / 供应商（主题以 sales| / purchase| 开头），判不出写「供应商 / 客户」；没有译名的才写「其他」
 *  （11-08 生产：对方一项的题目写成「อื่นๆ · บมจ.บิ๊กซี…」）。 */
const ACCOUNT_KIND: Record<string, string> = { sales: "income", stock: "stockAccount" };

export function kindName(item: { kind: string; subject?: string; group?: string }): string {
  // 科目题按分组叫（销项收入科目、存货科目，其余费用科目）：类名表里没有 account 这一类，以前显示成「其他」（11-17）
  if (item.kind === "account") return op.precheck.kind[ACCOUNT_KIND[item.group ?? ""] ?? "expense"] ?? op.kind.other!;
  if (item.kind === "party") {
    const side = String(item.subject ?? "").split("|")[0];
    // 题目用 Express 的栏名「客户编号 / 供应商编号」（同引导卡 `guide.q.customer` / `guide.q.supplier`，12-14 用户认可）
    return side === "sales" ? op.precheck.kind.customer_code! : side === "purchase" ? op.precheck.kind.supplier_code! : op.kind.party!;
  }
  return op.precheck.kind[item.kind] ?? op.kind.other!;
}
/** 题目上的单号：最多 3 张，再多的写「…」（同服务端 `write_precheck.contracts.shown_label`）。 */
export const REFS_SHOWN = 3;
export function refsText(refs: readonly string[] | undefined): string {
  const list = (refs ?? []).filter(Boolean);
  return list.slice(0, REFS_SHOWN).join(", ") + (list.length > REFS_SHOWN ? "…" : "");
}
/** 选项按钮上的字：预选值排第一、带「(推荐)」；再列别的几个（最多 4 个），其余进「其他」。 */
/** 一项出题时列出的选项编码（出题 :func:`itemQuestion` 与对回答案 :func:`itemValue` 同一份）：预选的排第一；带服务端搜索的大列表
 *  （对方、物料、科目）只列前 4 个，其余在「其他」里搜；固定的小列表（付款方式等）全列——12-19 真机：ERP 销售付款是 4 种收款方式 +
 *  「未付」，截到 4 个把「未付（赊账）」截掉了，赊 30 天的票选不了赊账。 */
/** 固定列表超过这么多项就当大列表（同 LINE「选一个」的口径 `line_ui.pick`：12 项以内全列）：只列前 :data:`LONG_SHOWN` 项，其余在
 *  「其他」里就地找（12-19 真机 NLTTEST：出库仓库题 100 多个仓位整列铺开、没有搜索）。 */
export const LONG_LIST = 12;
export const LONG_SHOWN = 4;
/** 固定动作的选项（新建、只记账、记费用……编码以 ``__`` / ``@`` 开头）：大列表里也一直列出，不收进「其他」。 */
export const isMarkerOption = (code: string | undefined) => /^(__|@)/.test(code ?? "");

export function shownCodes(item: AskItem): string[] {
  const codes: string[] = [];
  if (item.value) codes.push(item.value);
  const cut = !!item.search || (item.options?.length ?? 0) > LONG_LIST;
  const long = !item.search && cut;  // 没有搜索的大列表：固定动作的选项另外一直列出
  for (const o of item.options ?? []) if ((!cut || codes.length < LONG_SHOWN) && !codes.includes(o.code) && !(long && isMarkerOption(o.code))) codes.push(o.code);
  if (long) for (const o of item.options ?? []) if (isMarkerOption(o.code) && !codes.includes(o.code)) codes.push(o.code);
  if (codes.length < 2 && !codes.includes(NEW) && item.search) codes.push(NEW);
  return codes;
}

/** 选它还要填一个数的选项（填换算、填单位成本）：带上那格数字与服务端给的说明，同引导卡（12-22）。 */
function entryOf(item: AskItem, code: string): Partial<AskOption> {
  const found = item.options?.find((o) => o.code === code);
  return found?.entry ? { entry: found.entry, ...(found.note ? { description: found.note } : {}) } : {};
}

export function itemQuestion(item: AskItem, company: string, session = ""): AskQuestion {
  const name = (code: string) => {
    const found = item.options?.find((o) => o.code === code);
    if (found) return optionLabel(item.kind, found);
    if (code === item.value && item.value_label) return item.value_label;
    return optionLabel(item.kind, { code, name: "" });
  };
  const codes = shownCodes(item);
  // 历史推荐（这家以前记成的那一项）排在已有档最前、只标徽章不选中；新建等固定项照旧在后（12-17）
  const hinted = (item.options ?? []).find((o) => o.hint)?.code;
  if (hinted && !item.value && codes.includes(hinted)) codes.splice(0, codes.length, hinted, ...codes.filter((c) => c !== hinted));
  const labels = distinctLabels(codes.map((code) => name(code)), codes);
  const options = codes.map((code, i) => ({
    label: i === 0 && item.value ? ask.recommended(labels[i]!) : labels[i]!,
    value: code,
    description: i === 0 && item.value ? item.why ?? "" : "",
    ...(code === hinted && !item.value ? { hint: true } : {}),
    ...entryOf(item, code),
  }));
  const kind = kindName(item);
  // 说明就是类名本身的（仓库题的说明是「仓库」）不再写第二遍：11-20 线上题目显示「仓库 · 仓库」
  const own = item.label && item.label.trim().toLocaleLowerCase() !== kind.trim().toLocaleLowerCase() ? item.label : "";
  return {
    question: [kind, refsText(item.refs), own].filter(Boolean).join(" · "),
    header: kind.slice(0, 12),
    required: true,
    ...(item.detail ? { subtitle: item.detail } : {}),
    ...(item.prompt ? { prompt: item.prompt } : {}),
    ...(item.original?.url ? { original: item.original } : {}),
    multiSelect: false,
    options,
    ...(item.kind === "operator_void" || item.kind === "operator_again" || item.subject.startsWith("@handed") ? { noOther: true } : {}),  // 只有作废 / 重试、原来那本 / 现在这本账套，没有别的可填
    ...(item.search || item.options?.length ? { pickOnly: true } : {}),
    ...(item.search ? { search: { company, doc_id: item.docs[0] ?? "", kind: item.search, ...(session ? { session } : {}) } } : {}),
    ...(item.options?.length ? { choices: item.options } : {}),
  };
}

/** 同一题里显示名相同的选项补上区分（12-18 真机 B：两份同名账套，点第 2 项记成第 1 项——选中与交回都按显示名对回编码，同名永远
 *  对回第一项）：第二个起在名字后接「 · 编码」（编码不同就分得开；编码也相同的再接序号）。服务端能给更好区分的（账套带年度文件夹 /
 *  位置，`companies.identity.ledger_labels`）先给；这里兜底，保证一题里每个选项的字唯一，按字对回的编码就是点的那一项。 */
export function distinctLabels(labels: readonly string[], codes: readonly string[]): string[] {
  const seen = new Map<string, number>();
  const out = labels.map((label, i) => {
    const n = seen.get(label) ?? 0;
    seen.set(label, n + 1);
    return n === 0 || !codes[i] ? label : `${label} · ${codes[i]}`;
  });
  return out.map((label, i) => (out.indexOf(label) === i ? label : `${label} (${i + 1})`));
}

/** 一组项 → 一组题：带 when 的项的题带 show_if（依赖的那一项在它前面出题、选项里有那个值时；依赖的项没出题就照问）。 */
export function itemQuestions(items: readonly AskItem[], company: string, session = ""): AskQuestion[] {
  return withConditions(items, items.map((item) => itemQuestion(item, company, session)));
}

/** 题已经画好了，按各项的 when 挂上条件（题与项一一对应、同序）。 */
export function withConditions(items: readonly AskItem[], questions: readonly AskQuestion[]): AskQuestion[] {
  return questions.map((q, i) => ({ ...q, ...conditionOf(items[i]!.when, i, (key) => items.findIndex((other) => other.key === key),
    (at, value) => questions[at]!.options.find((_o, n) => itemValue(items[at]!, questions[at]!, { header: "", question: "", labels: [questions[at]!.options[n]!.label] }) === value)?.label) }));
}

/** 一题的 when → 挂在题上的条件：等一题的是 show_if；等几题的是 waits（都答完，有 value 的还要其中一题选中它）。等的题不在前面、
 *  要的那个值哪一题的选项里都没有时回空（照常问）。引导卡与待处理 / 代录卡共用。 */
export function conditionOf(when: AskWhen | undefined, index: number, find: (key: string) => number,
  labelAt: (at: number, value: string) => string | undefined): Pick<AskQuestion, "showIf" | "waits"> {
  if (!when) return {};
  const at = whenKeys(when).map(find).filter((n) => n >= 0 && n < index);
  if (!at.length) return {};
  const labels = when.value ? [...new Set(at.map((n) => labelAt(n, when.value!)).filter((l): l is string => !!l))] : undefined;
  if (labels && !labels.length) return {};
  if (at.length === 1 && labels) return { showIf: { question: at[0]! + 1, labels } };
  return { waits: { questions: at.map((n) => n + 1), ...(labels ? { labels } : {}) } };
}

/** 两组题接成一张卡：后一组里按题号挂的条件跟着往后挪。 */
export function joinQuestions(first: readonly AskQuestion[], then: readonly AskQuestion[]): AskQuestion[] {
  const n = first.length;
  return [...first, ...then.map((q) => ({ ...q,
    ...(q.showIf ? { showIf: { ...q.showIf, question: q.showIf.question + n } } : {}),
    ...(q.waits ? { waits: { ...q.waits, questions: q.waits.questions.map((at) => at + n) } } : {}) }))];
}

/** 一题的答 → 这一项选的值（编码）：选项按出题时的顺序对回编码；「其他」用选的编码或打的字；跳过回空。 */
export function itemValue(item: AskItem, question: AskQuestion, answer: AskAnswer | undefined): string {
  if (!answer || answer.skipped || answer.not_asked) return "";
  if (answer.other) return answer.code ?? answer.other;
  // 带 entry 的选项交「码:数」（光交码服务端拒）；填的数按选项上的字存（`resultFrom`）
  const filled = question.options.find((o) => o.entry && answer.labels.includes(o.label));
  if (filled) {
    const typed = answer.entries?.[filled.label];
    return typed ? `${filled.value}:${typed}` : "";
  }
  // 按点中项自己的键（出题时 value 就是编码）；没带键的旧答案才按字对回（12-18 真机 B）
  if (answer.values?.[0]) return answer.values[0];
  const at = question.options.findIndex((o) => o.label === answer.labels[0]);
  if (at < 0) return "";
  return shownCodes(item)[at] ?? "";
}

/** 判定接口 answer 的入参：每项的值（跳过的不交，依赖它的单这次不写）。 */
export function keyAnswers(items: readonly AskItem[], questions: readonly AskQuestion[], result: AskResult): Array<{ key: string; value: string }> {
  return items
    .map((item, i) => ({ key: item.key, value: itemValue(item, questions[i]!, result.answers[i]) }))
    .filter((a) => a.value);
}

/** 代录 task_answer 的入参：{单据: [{kind, subject, value, label}]}（按每项影响的单展开）。 */
export function docAnswers(items: readonly AskItem[], questions: readonly AskQuestion[], result: AskResult) {
  const out: Record<string, Array<{ kind: string; subject: string; value: string; label: string }>> = {};
  items.forEach((item, i) => {
    const value = itemValue(item, questions[i]!, result.answers[i]);
    if (!value) return;
    for (const id of item.docs) (out[id] ??= []).push({ kind: item.kind, subject: item.subject, value, label: item.label });
  });
  return out;
}

/** 共用判定回包里在等电脑的单的原因句（去重，按出现顺序）：Cowork 给的是翻好的句子（科目表在读 / 电脑没开…）；只有码的
 *  （ERP 的 express.*）不给人看（12-03 B 下半截：待处理里科目表没读到的单原来只出一个「推送」，不说为什么）。 */
export function waitingOfCheck(reply: unknown): string[] {
  const facts = reply && typeof reply === "object" ? (reply as { waiting?: unknown }).waiting : null;
  if (!Array.isArray(facts)) return [];
  const texts = facts
    .map((f) => String((f as { reason?: unknown } | null)?.reason ?? "").trim())
    .filter((text) => text && !/^[a-z0-9_.:-]+$/.test(text));
  return [...new Set(texts)];
}

/** 共用判定的回包（write_precheck check，形状同 contracts.merge）里没定下的项（预选、未定），按卡片上的顺序。 */
export function itemsOfCheck(reply: unknown): AskItem[] {
  const groups = (reply && typeof reply === "object" ? (reply as { groups?: unknown }).groups : null) ?? [];
  if (!Array.isArray(groups)) return [];
  return groups
    .flatMap((g) => (g && Array.isArray((g as { items?: unknown }).items)
      ? (g as { group?: unknown; items: Record<string, unknown>[] }).items.map((i): Record<string, unknown> => ({ group: (g as { group?: unknown }).group, ...i }))
      : []))
    .filter((i) => i && i.state !== "decided" && typeof i.key === "string")
    .map((i) => ({
      key: String(i.key), kind: String(i.kind ?? ""), subject: String(i.subject ?? ""), label: String(i.label ?? ""),
      value: i.state === "proposed" ? String(i.value ?? "") : "", value_label: String(i.value_label ?? ""),
      ...(i.state === "proposed" && typeof i.why === "string" && i.why ? { why: i.why } : {}),
      options: Array.isArray(i.options) ? (i.options as ChoiceOption[]) : [], ...(i.search ? { search: String(i.search) } : {}),
      docs: Array.isArray(i.docs) ? (i.docs as unknown[]).map(String) : [],
      ...(Array.isArray(i.refs) && i.refs.length ? { refs: (i.refs as unknown[]).map(String).filter(Boolean) } : {}),
      ...(i.group ? { group: String(i.group) } : {}),
      ...whenOf(i.when),
    }))
    .reduce<AskItem[]>(afterWhatTheyNeed, []);
}

/** 共用判定的条件：等一项 ``{key, value}``；等几项 ``{keys, value?}``（都答完、有一项选成 value；没有 value = 都答完就问，12-22）。 */
export type AskWhen = { key?: string; keys?: string[]; value?: string };
const whenKeys = (when: AskWhen | undefined): string[] => when?.keys ?? (when?.key ? [when.key] : []);

function whenOf(raw: unknown): { when?: AskWhen } {
  const w = raw as { key?: unknown; keys?: unknown; value?: unknown } | null | undefined;
  if (Array.isArray(w?.keys) && w.keys.length) return { when: { keys: w.keys.map(String), ...(typeof w.value === "string" ? { value: w.value } : {}) } };
  return w && typeof w.key === "string" && typeof w.value === "string" ? { when: { key: w.key, value: w.value } } : {};
}

/** 排序：带 when 的项排在它依赖的那几项后面（卡片按组内状态排，未定的出库仓会排在预选的入账方式前面）。 */
function afterWhatTheyNeed(out: AskItem[], item: AskItem, _i: number, all: readonly AskItem[]): AskItem[] {
  if (out.includes(item)) return out;
  const waits = whenKeys(item.when).filter((key) => key !== item.key && all.some((other) => other.key === key));
  if (waits.some((key) => !out.some((other) => other.key === key))) return out; // 等依赖的那几项
  return all.filter((other) => whenKeys(other.when).includes(item.key)).reduce((placed, other) => afterWhatTheyNeed(placed, other, 0, all), [...out, item]);
}

/** 几张票并成一题、各等各的：等的取并集；有一张不用等的整题直接问（同服务端 `write_precheck.contracts._either`，12-22）。 */
function eitherWhen(one: AskWhen | undefined, other: AskWhen | undefined): AskWhen | undefined {
  if (!one || !other) return undefined;
  const keys = [...new Set([...whenKeys(one), ...whenKeys(other)])];
  if (keys.length === 1 && one.value === other.value) return one;
  return { keys, ...(one.value && one.value === other.value ? { value: one.value } : {}) };
}

const needWhen = (when: NonNullable<PrecheckNeed["when"]>): AskWhen => (when.subjects
  ? { keys: when.subjects.map((subject) => `${when.kind}\n${subject}`), ...(when.value ? { value: when.value } : {}) }
  : { key: `${when.kind}\n${when.subject}`, value: when.value });

/** 代录 precheck 一张单要选的（needed：同一类同一对象只问一次）。预选（current）排第一、带「推荐」，只能搜的项带 search：11-20 线上
 *  代录 H3，丢了这两样的物料题只剩「其他」打字，交回的字服务端不认（417）。 */
export function itemsOfNeeded(docs: ReadonlyArray<{ doc_id: string; state: string; needed?: PrecheckNeed[] }>,
  refOf: (docId: string) => string = () => ""): AskItem[] {
  const map = new Map<string, AskItem>();
  for (const doc of docs) {
    if (doc.state !== "choose") continue;
    for (const need of doc.needed ?? []) {
      const key = `${need.kind}\n${need.subject}`;
      const found = map.get(key);
      if (found) {
        found.when = eitherWhen(found.when, need.when && needWhen(need.when));
        if (!found.docs.includes(doc.doc_id)) {
          found.docs.push(doc.doc_id);
          const ref = refOf(doc.doc_id);
          if (ref && !found.refs?.includes(ref)) (found.refs ??= []).push(ref);
        }
        continue;
      }
      map.set(key, {
        key, kind: need.kind, subject: need.subject, label: need.label || need.subject, options: need.options ?? [], docs: [doc.doc_id],
        ...(refOf(doc.doc_id) ? { refs: [refOf(doc.doc_id)] } : {}),
        ...(need.current ? { value: String(need.current), ...(need.value_label ? { value_label: String(need.value_label) } : {}) } : {}),
        ...(need.search ? { search: String(need.search) } : {}),
        ...(need.when ? { when: needWhen(need.when) } : {}),
      });
    }
  }
  return [...map.values()].reduce<AskItem[]>(afterWhatTheyNeed, []);
}

// ── 站点请求 ────────────────────────────────────────────────────────────────
export const PRECHECK_API = "pearnly_core.write_precheck.api.";
/** 对话里的题卡搜索：在那段对话里、按本对话账套（D-201）。 */
export const CARD_SEARCH = "pearnly_core.assistant.api.card_search";
export const SEARCH_PAGE = 20;
export type SearchPage = { options: ChoiceOption[]; more: boolean };

type Get = <T>(method: string, args?: Record<string, string | number | undefined>) => Promise<T>;
type Post = <T>(method: string, args?: Record<string, unknown>) => Promise<T>;
let site: { get: Get; post: Post } = { get: getMethod, post: postMethod };
/** 测试换掉站点请求。 */
export const setAskSite = (next: Partial<typeof site>) => {
  site = { ...site, ...next };
};

export const askActions = {
  /** 这几张单判一次（待处理框自己出题用）。 */
  check: (company: string, docIds: readonly string[]) => site.post<unknown>(PRECHECK_API + "check", { company, doc_ids: JSON.stringify(docIds), mode: "pending" }),
  /** 存下答案（照各自现有的记法记住），并按原来的写入路径重推这几张（``resume``：产品 `pearnly_write_precheck.resume` 钩子；
   *  12-18 真机 B DB-6912-1804：原来不带，待选账套答完现用账套记住了、票一直停在「待选账套」不推——同网页编辑页选账套当场推）。 */
  remember: (company: string, docIds: readonly string[], answers: ReadonlyArray<{ key: string; value: string }>) =>
    site.post(PRECHECK_API + "answer", { company, doc_ids: JSON.stringify(docIds), answers: JSON.stringify(answers), resume: 1 }),
  /** 「其他」里的服务端搜索：一页 SEARCH_PAGE 条，「显示更多」取下一页。 */
  search: async (search: AskSearch, txt: string, start: number): Promise<SearchPage> => {
    const reply = await site.get<{ options?: ChoiceOption[]; more?: boolean }>(search.session ? CARD_SEARCH : PRECHECK_API + "search", {
      company: search.company, doc_id: search.doc_id ?? "", search: search.kind, txt, start, page_length: SEARCH_PAGE, ...(search.session ? { session_id: search.session } : {}),
    });
    const options = (reply?.options ?? []).map((o) => ({ code: String(o.code ?? ""), name: String(o.name ?? "") })).filter((o) => o.code);
    return { options, more: !!reply?.more };
  },
};

/** 代录中途那一张的题：前面带单据标题（单号 · 对方）；题目自己的说明就是那个对方名时不再写第二遍（欠账 B70：选项卡一行里
 *  供应商名连写两遍）。 */
export function docItemQuestion(item: AskItem, company: string, title: string, session = ""): AskQuestion {
  // 前面的单据标题已带单号：题目里不再写一遍
  const q = itemQuestion(title ? { ...item, refs: [] } : item, company, session);
  if (!title) return q;
  const repeated = !!item.label && title.split(" · ").includes(item.label);
  return { ...q, question: `${title} · ${repeated ? kindName(item) : q.question}` };
}
