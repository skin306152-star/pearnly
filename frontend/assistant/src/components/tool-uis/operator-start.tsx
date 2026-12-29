// 开始前（方案 14.10，工具 operator_start，input {task, company, company_title, period}）：样子同「允许」卡片（operator-card.tsx）。
// 用户 11-05：要人定的事（账套、对方档、科目……）都由 CC 先判定（write_precheck check）再用通用提问卡片 ask_user 一题一题问（ask-card.tsx）。
// 用户 11-10（一句话下令，A 线 11-11）：卡片只做预选、看清、就地改，没有「开始」：写之前 CC 按服务端的写入计划一句话复述，用户在对话里
// 同意后才开始（共用层 assistant/write_plan.py）；「再录一次」也在对话里说。卡片没有结果时（任务还在准备）自己调代录接口取数：
// 资料第一页（documents，服务端分页，「显示更多」再取）→ 预检（precheck：写入目标 B4，几份账套就列几份；结果不明的单）。
// 主体只有不是选择题的两样：Express 登录没设置的一行〔设置〕（本页就在那台电脑上时）、上次推送结果不明的单〔已入账〕〔没有入账〕
// （resolve 后再预检，防重复入账的流程锁）；卡里答的题只记下（remember）。交单结果（user.custom_tool_result {sent, not_sent[]}）到了，
// 那一行下面列没收的单与原因。不调对话的 confirm / run_tool。

import { useStartCardAside } from "@/lib/guide-runs";
import { type ToolCallMessagePartComponent, useAuiState } from "@assistant-ui/react";
import { type FC, type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Marquee } from "@/components/ui/marquee";
import { co, lang, op } from "@/i18n";
import type { CardPart } from "@/lib/approval-card";
import { reportCaught } from "@/lib/caught";
import { AskCard } from "./ask-card";
import { type AskResult, docAnswers, itemQuestions, itemsOfNeeded, joinQuestions } from "./ask-shared";
import { askQuestionsOf, guideAnswersOf, guideCardOf, type GuideQuestion } from "./guide-card";
import { OperatorCard, useCardAction, useSessionId } from "./operator-card";
import { uploadStateOf } from "./operator-steps";
import {
  authorizeHere,
  type DocGroup,
  type DocRef,
  docTitle,
  goneLabel,
  groupOf,
  loginHere,
  operatorActions,
  type PrecheckDoc,
  reasonText,
  RESULT_UNKNOWN,
  resultOf,
  type StartInput,
  type StartResult,
  type WriteTarget,
} from "./operator-shared";

/** 问话：写入 {公司} · {账套} · {电脑} 的本地 / 云端 Express（不知道的那一项不写）；一批写进几份账套时列出每一份（服务端 targets，张数多的在前）。
 *  几份同名的带上位置（同账套选择器的「名称 · 位置」，D-201），位置也一样的是同一份、只写一次。 */
export function writeLine(input: Pick<StartInput, "company" | "company_title">, targets: readonly WriteTarget[]): string {
  // 没有名称写位置；账套编号是内部编号（ERP 是 book_key），不给人看（测试机1 11-13）
  const nameOf = (t: WriteTarget) => t.account_set_title || t.account_set_path || "";
  // 共享位置同一路径就是同一份；盘符路径两台电脑各有一个，要连接、电脑也一样才算
  const whereOf = (t: WriteTarget) => [placeOf(t), ...(placeOf(t).startsWith("\\\\") ? [] : [t.connection_title ?? "", t.computer ?? ""])].join("\n");
  const placeOf = (t: WriteTarget) => (t.account_set_path ?? "").replaceAll("/", "\\").replace(/\\+$/, "").toLowerCase();
  const books = targets.filter((t, i) => nameOf(t) && targets.findIndex((o) => nameOf(o) === nameOf(t) && whereOf(o) === whereOf(t)) === i);
  const sets = books.map((t) => books.some((o) => o !== t && nameOf(o) === nameOf(t)) && t.account_set_path && t.account_set_path !== nameOf(t)
    ? `${nameOf(t)} · ${t.account_set_path}` : nameOf(t));
  const named = sets.length > 1 ? new Intl.ListFormat(lang, { type: "conjunction" }).format(sets) : sets[0];
  const computers = [...new Set(targets.map((t) => t.computer ?? "").filter(Boolean))];
  // 本地 / 云端分开叫（12-16）：要写的几份全是云端那份才说云端
  const cloud = targets.length > 0 && targets.every((t) => t.source === "cloud");
  return op.writeTo([input.company_title || input.company, named, computers.join("、")].filter(Boolean).join(" · "), cloud);
}

/** 交给 start 的分组：交出的每张单此刻在哪一组（拖动改过的以站点记住的为准，documents 已带回）。 */
export function groupsToStart(docs: readonly DocRef[], docIds: readonly string[]): Record<string, DocGroup> {
  const wanted = new Set(docIds);
  return Object.fromEntries(docs.filter((d) => wanted.has(d.doc_id)).map((d) => [d.doc_id, groupOf(d)]));
}

/** 交给 start 的单：不入账的不交，结果不明还没标的不交，同一张票已写进 Express 的不交——除非人点了「再录一次」（again）。 */
export function docsToStart(docs: readonly DocRef[], prechecks: readonly PrecheckDoc[], again: ReadonlySet<string> = new Set()): string[] {
  const unknown = new Set(prechecks.filter((p) => p.state === "blocked" && p.reason === RESULT_UNKNOWN).map((p) => p.doc_id));
  const written = new Set(prechecks.filter((p) => p.state === "written" && !again.has(p.doc_id)).map((p) => p.doc_id));
  return docs.filter((d) => groupOf(d) !== "skip" && !unknown.has(d.doc_id) && !written.has(d.doc_id)).map((d) => d.doc_id);
}

/** 一行单据与它能做的。 */
// 卡片里逐张列的单（结果不明、要人处理）先列这么多行，其余收进「显示更多」（11-09 发布前流程：45 张逐行列出卡片高 2300px，
// 把用户的话和回复挤出视口；全部的单在「资料」那一步）
export const ROWS_SHOWN = 5;

/** 先列的几行：几组按先后占这几行（结果不明的在前、各带按钮，再是要人处理的、已写进 Express 的）；`all` 时全列。 */
export function rowsShown<T>(groups: readonly (readonly T[])[], all: boolean): { groups: T[][]; hidden: number } {
  let left = all ? Infinity : ROWS_SHOWN;
  const shown = groups.map((group) => {
    const taken = group.slice(0, Math.max(0, left));
    left -= taken.length;
    return taken;
  });
  return { groups: shown, hidden: groups.reduce((n, group, i) => n + group.length - shown[i]!.length, 0) };
}

const DocLine: FC<{ title: string; detail?: string; slot: string; children?: ReactNode }> = ({ title, detail, slot, children }) => (
  <div className="cc-op-handle" data-slot={slot}>
    <Marquee className="block min-w-0 truncate text-ink">{title}</Marquee>
    {detail && <span className="text-ink-3 text-caption">{detail}</span>}
    {children}
  </div>
);

type Prep = { docs: DocRef[]; next: number | null; prechecks: PrecheckDoc[]; targets: WriteTarget[]; login: { set: boolean; user: string } | null;
  /** 这次列出过、已不在待录清单里的单（服务端按任务快照补，按现状；不预检、开始时跳过）。 */
  gone: DocRef[];
  /** 「已入账」题（整份清单里已写进账本、还没答的，服务端出，与对话里交票同一道，用户 12-23 两个入口一致）。 */
  entered: GuideQuestion[];
  /** 题是按哪本账套出的（「已入账」题、其余各题），答的时候带回去核（D-201） */
  enteredBook?: string | undefined; book?: string | undefined };

/** 第一页重取后合上已取过的「显示更多」那几页：第一页在前（新上传的落在这里），别的页里已有的照留，同一张只留一次。 */
export function mergeDocs(first: readonly DocRef[], before: readonly DocRef[]): DocRef[] {
  const seen = new Set(first.map((d) => d.doc_id));
  return [...first, ...before.filter((d) => !seen.has(d.doc_id))];
}

/** 这段对话里识别完的上传（operator_upload 有结果、已识别）：编号连成一串，变了卡片就重取资料。 */
export function uploadsDoneKey(messages: ReadonlyArray<{ content: ReadonlyArray<unknown> }>): string {
  const done: string[] = [];
  for (const message of messages) {
    for (const part of message.content as ReadonlyArray<{ type?: string; toolName?: string; toolCallId?: string; result?: unknown; isError?: boolean }>) {
      if (part.type !== "tool-call" || part.toolName !== "operator_upload" || part.result === undefined) continue;
      if (uploadStateOf(part.result, !!part.isError, null).kind === "done") done.push(String(part.toolCallId));
    }
  }
  return done.join("|");
}

/** 准备中的资料与预检（只在卡片能点时取）。上传识别完了（uploads 变了）重取；点「开始」前也重取（测试机 11-05：卡片出现后再上传的单，
 *  第一次点「开始」报「没有要处理的单据」、刷新才列出来）。重取保留已用「显示更多」取过的页。 */
function usePrep(input: StartInput, on: boolean, uploads: string) {
  const [prep, setPrep] = useState<Prep | null>(null);
  const load = useCallback(async (offset: number, before: Prep | null, refresh = false): Promise<Prep> => {
    const page = await operatorActions.documents(input.company, input.period, offset, input.task);
    const docs = refresh ? mergeDocs(page.documents, before?.docs ?? []) : [...(before?.docs ?? []), ...page.documents];
    const next = refresh && before ? before.next : page.next;
    const gone = offset ? (before?.gone ?? []) : page.gone;
    const [checked, login, entered] = await Promise.all([operatorActions.precheck(input.company, docs.map((d) => d.doc_id), input.task), loginHere(),
      operatorActions.enteredQuestions(input.task)]);
    const fresh = { docs, next, prechecks: checked.documents, targets: checked.targets, login, gone, entered: guideCardOf({ card: { questions: entered.questions } }).questions, enteredBook: entered.book, book: checked.book };
    setPrep(fresh);
    return fresh;
  }, [input.company, input.period, input.task]);
  const latest = useRef<Prep | null>(null);
  latest.current = prep;
  useEffect(() => {
    if (!on || !input.company) return;
    void load(0, latest.current, true).catch((caughtError: unknown) => reportCaught(caughtError, "operator-start"));
  }, [on, input.company, load, uploads]);
  return {
    prep,
    more: () => (prep && prep.next !== null ? load(prep.next, prep) : Promise.resolve()),
    reload: () => load(0, null),
    refresh: () => load(0, latest.current, true),
  };
}

export const OperatorStartCard: ToolCallMessagePartComponent = (props) => {
  const input = (props.args ?? {}) as unknown as StartInput;
  const part = props as unknown as CardPart;
  // 开始由用户在对话里一句话下令（写入计划，用户 11-10）：卡片没有结果就是还在准备，只做预选、看清、就地改，不再停着等人点
  const asking = part.result === undefined;
  const aside = useStartCardAside();
  const action = useCardAction(props.toolCallId);
  const uploads = useAuiState((s) => uploadsDoneKey(s.thread.messages));
  const { prep, more, reload, refresh } = usePrep(input, asking, uploads);
  const [notice, setNotice] = useState("");
  const session = useSessionId() ?? "";
  const [allRows, setAllRows] = useState(false);
  const prechecks = prep?.prechecks ?? [];
  const titleOf = (id: string) => docTitle(prep?.docs.find((d) => d.doc_id === id) ?? prep?.gone.find((d) => d.doc_id === id) ?? {}, id);
  const unknown = prechecks.filter((p) => p.state === "blocked" && p.reason === RESULT_UNKNOWN);
  const stopped = prechecks.filter((p) => (p.state === "blocked" || p.state === "waiting") && p.reason !== RESULT_UNKNOWN);
  const result = resultOf<StartResult>(props.result);
  // 还没定的项（11-08 生产事故：CC 没先问就点了开始，同一客户在 24 张上各停一次、问 24 遍）：开始前在这张卡里一次问完，
  // 几张单的同一题（同一类、同一对象）只问一次（`itemsOfNeeded`），答案随「开始」交给站点记住，后面的单不再问
  const docs = prep?.docs;
  const items = useMemo(() => itemsOfNeeded(prechecks, (id) => docs?.find((d) => d.doc_id === id)?.ref ?? ""), [prechecks, docs]);
  // 每题带自己的键：换题时按键接回答案，不按位置（刚答的「再写一次」会落到下一道付款题的第二项上）
  const own = useMemo(() => itemQuestions(items, input.company, session).map((q, i) => ({ ...q, id: items[i]!.key })), [items, input.company, session]);
  // 「已入账」题排最前（同引导卡）：1 张一题，几张先出总题、选「逐张选择」才出每张那题
  const entered = useMemo(() => ({ questions: prep?.entered ?? [], decided: [] }), [prep?.entered]);
  const before = useMemo(() => askQuestionsOf(entered, input.company), [entered, input.company]);
  const questions = useMemo(() => joinQuestions(before, own), [before, own]);
  // 带上出题的账套：换了账套，题键一样也是另一道题，不把原来那本的「已答」安上去（D-201）
  const asked = JSON.stringify([prep?.book ?? "", prep?.enteredBook ?? "", entered.questions.map((q) => q.key), items.map((item) => [item.key, item.docs])]);
  const [answered, setAnswered] = useState<{ asked: string; result: AskResult; round: number } | null>(null);
  // 答过又判出新题（选了「再写一次」的那几张还要定付款、科目……）：新题照常问，不停在「已答」
  const sent = answered?.asked === asked ? answered.result : null;
  // 同一张票已写进 Express、人答了「不入账」的（答「再写一次」的服务端不再标 written）
  const written = prechecks.filter((p) => p.state === "written");
  // 列出过、已不在待录清单里的（服务端快照补的）按现状列出：已入账带单号、没录成 / 已取消 / 读不到照状态词，不凭空消失（主会话 11-24）
  const gone = prep?.gone ?? [];
  const shown = rowsShown<PrecheckDoc | DocRef>([unknown, stopped, written, gone], allRows);
  const [shownUnknown, shownStopped, shownWritten, shownGone] = shown.groups as [PrecheckDoc[], PrecheckDoc[], PrecheckDoc[], DocRef[]];
  // 卡里答的题只记下（同写账前置判定的记法），不开始写；写不写、写哪几张由写入计划定（「已入账」题的答案它照着用）
  const remember = (given: AskResult) =>
    void action.run(async () => {
      const chosen = guideAnswersOf(entered, { answers: given.answers.slice(0, before.length) });
      // 出题以后换了账套：这张卡上的答案都是对原来那本答的，一条不记，照此刻那一本重新出题
      if (chosen.length && (await operatorActions.answerEntered(input.task, chosen, prep?.enteredBook))?.changed) return void (await refresh());
      const answers = docAnswers(items, own, { answers: given.answers.slice(before.length) });
      if (Object.keys(answers).length) {
        if ((await operatorActions.remember(input.company, answers, input.task, prep?.book))?.changed) return void (await refresh());  // 与预检同一段对话（同一口径）
      }
      setAnswered({ asked, result: given, round: (answered?.round ?? 0) + 1 });
      await refresh();
    }, false);
  const resolve = (docId: string, entered: boolean) =>
    void action.run(async () => {
      await operatorActions.resolve(input.company, docId, entered);
      await reload();
    }, false);

  const body = prep && (
    <div className="cc-op-before-body">
      {prep.login?.set && prep.login.user && (
        <div className="cc-op-line" data-slot="cc-op-login-user">
          <Marquee className="min-w-0 flex-1 truncate">{op.expressLogin}</Marquee>
          <span>{prep.login.user}</span>
        </div>
      )}
      {prep.login?.set === false && (
        <div className="cc-op-line" data-slot="cc-op-login">
          <Marquee className="min-w-0 flex-1 truncate">{op.reason.login_missing}</Marquee>
          <button type="button" className="cc-card-btn" data-slot="cc-op-authorize" disabled={action.busy}
            onClick={() => void action.run(async () => (await authorizeHere()) && reload(), false)}>
            {op.setUp}
          </button>
        </div>
      )}
      {shownUnknown.map((d) => (
        <DocLine key={d.doc_id} slot="cc-op-unknown" title={titleOf(d.doc_id)} detail={reasonText(d.reason, d.message)}>
          <div className="cc-card-actions">
            <button type="button" className="cc-card-btn" data-slot="cc-op-entered" disabled={action.busy} onClick={() => resolve(d.doc_id, true)}>
              {op.entered}
            </button>
            <button type="button" className="cc-card-btn" data-slot="cc-op-not-entered" disabled={action.busy} onClick={() => resolve(d.doc_id, false)}>
              {op.notEntered}
            </button>
          </div>
        </DocLine>
      ))}
      {shownStopped.map((d) => (
        <DocLine key={d.doc_id} slot="cc-op-handle" title={titleOf(d.doc_id)} detail={reasonText(d.reason, d.message)} />
      ))}
      {shownWritten.map((d) => (
        <DocLine key={d.doc_id} slot="cc-op-written" title={titleOf(d.doc_id)} detail={d.reason ? d.message || reasonText(d.reason) : [op.doc.saved, d.docnum].filter(Boolean).join(" · ")} />
      ))}
      {shownGone.map((d) => (
        <DocLine key={d.doc_id} slot="cc-op-gone" title={titleOf(d.doc_id)} detail={goneLabel(d)} />
      ))}
      {(shown.hidden > 0 || prep.next !== null) && (
        <button type="button" className="cc-show-more" disabled={action.busy}
          onClick={() => (shown.hidden > 0 ? setAllRows(true) : void action.run(more, false))}>
          {co.showMore}
        </button>
      )}
    </div>
  );
  // 交单结果：没收的单与原因（点完那一行下面）
  const refused = result?.not_sent ?? [];
  const after = refused.length ? (
    <div className="cc-op-before-body" data-slot="cc-op-refused">
      {refused.map((d) => (
        <DocLine key={d.doc_id} slot="cc-op-row" title={docTitle(d, d.doc_id)} detail={reasonText(d.reason)} />
      ))}
    </div>
  ) : null;

  // 这段对话里有一张开着的引导卡（代录对话交票也开单据引导卡，12-03；它出的就是开始前这几题）：这张旧开始卡先不出题、不占「等人答」，
  // 让给引导卡——两张卡问同一批题、各记各的，答完一张另一张又全问一遍（12-19 真机：补问卡答过付款 / 科目 / 服务税口径，开始卡再问一遍）。
  // 点了「写入」、单子还在交的几秒里也让着（D-240）。引导卡结束后照旧（重取预检，答过记住的不再出），同「需要处理」尾框
  if (asking && aside) return null;
  // 换了账套就是一张新卡：原来那本的选择（连同存在本机没交的）不带过来，再点一次也不会按新的那本收下（D-201）
  if (asking && questions.length && !result) {
    return (
      <div data-slot="cc-op-before-ask">
        <AskCard key={`${answered?.round ?? 0}|${prep?.book ?? ""}|${prep?.enteredBook ?? ""}`} questions={questions} preselect={false} phase={sent ? "answered" : "ask"} result={sent} busy={action.busy || !prep}
          failure={notice || action.failure} onSubmit={remember} keep={{ card: `tool:${props.toolCallId}${prep?.book ? `:${prep.book}|${prep.enteredBook ?? ""}` : ""}`, version: 0 }} />
      </div>
    );
  }

  return (
    <OperatorCard
      part={part}
      phase={asking ? "ask" : "answered"}
      slot="cc-op-before"
      question={<span data-slot="cc-op-target">{writeLine(input, prep?.targets ?? [])}</span>}
      answer={op.start}
      body={body}
      after={after}
      buttons={[]}
      busy={action.busy || (asking && !prep)}
      failure={notice || action.failure}
    />
  );
};
