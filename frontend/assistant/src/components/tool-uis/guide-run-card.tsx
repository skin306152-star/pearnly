// 按表单的引导卡（引导式分支 3 接线 F2 / F4 / F5；服务端 assistant/guide/run.py · view()）：一次引导在对话里是一张卡，按服务端此刻的状态画——
//   在问：这一轮要答的题，版式同提问卡（卡头题目 + 翻页器、通栏选项、右下「跳过」「下一步 / 提交」，⌘ / Ctrl + 回车同主按钮）；
//        每题按 input 画（十一种：choice / multi 可服务端搜索、amounts〔可搜索加行、可为 0〕、split、file、month、date、time、number、text、questions 子题）；
//        题下灰字是服务端给的事实行（facts）；还在读（wait）出一行「正在加载」并过一会儿再取（退避，有上限）；被规则退回的题停在那一题、说明原因；
//        已定的项收在「已定 n 项」里。
//   复核 / 办完：见 guide-review.tsx（G2）。
//   取消 / 失效（F5）：只剩一行（业务名 · 已取消 / 已失效），不能点。
// 卡上交回的值都是服务端给的选项码、对话文件 id 或用户在卡上填的数，按键交回（answerGuide），页面不拼、不改、不经模型。
// 标题、选项名、事实行由服务端按本页语言翻好。只用标准组件（问卷部件、按钮、徽章、折叠）与 globals.css 的令牌。

import { useAuiState } from "@assistant-ui/react";
import { ChevronDownIcon, ChevronLeftIcon, ChevronRightIcon } from "lucide-react";
import { type FC, type KeyboardEvent, type RefObject, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { getSessionController } from "@/lib/managed-agents/session-controller";
import { Shortcut } from "@/components/shortcut";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Item, ItemActions, ItemContent, ItemDescription, ItemTitle } from "@/components/ui/item";
import {
  Questionnaire, QuestionnaireActions, QuestionnaireDescription, QuestionnaireItem, QuestionnaireTitle,
} from "@/components/ui/questionnaire";
import { Skeleton } from "@/components/ui/skeleton";
import { Spinner } from "@/components/ui/spinner";
import { ask, guide, steps, t } from "@/i18n";
import { businessName, noteRunView } from "@/lib/business";
import { reportCaught } from "@/lib/caught";
import { companyFirst, companyMissing, offerOnce } from "@/lib/company-first";
import { dropCard, loadCard, saveCard } from "@/lib/managed-agents/drafts";
import { type KeptForm, keptForm, packForm } from "@/lib/guide-kept";
import { NearBottom } from "@/lib/follow-scroll";
import { shownError } from "@/lib/frappe";
import type { AmountRow } from "@/lib/guide-inputs";
import {
  answerGuide, answeredOk, cancelGuide, reaskGuide, rerouteGuide, refusedText, restoreGuide, firstPosition, type GuideDecided, type GuideOption, type GuideQuestion, type GuideView, initialValue, isClosed, isEmpty,
  followsLedgers, isDocResult, isDocReview, isWaiting, LEDGERS_EVENT, nextPoll, readingWait, retryInsteadOfWrite, peekGuide, searchGuide, splitTotal, toSend, viewGuide, waitsOnPerson, waitSignal, wakesOn,
} from "@/lib/guide-run";
import { onSiteEvent } from "@/lib/managed-agents/realtime";
import { operatorDocsKey } from "@/lib/operator-docs";
import { createGuideActs, type GuideAct, type GuideActs } from "@/lib/guide-act";
import type { GuideRun } from "@/lib/managed-agents/reducer";
import { notePeriod } from "@/lib/managed-agents/projects";
import {
  AmountsField, ChoiceField, type ChoiceItem, FileField, SearchAmountsField, SplitField, SubQuestionsField, ValueField,
} from "./guide-inputs";
import { CardFoot, CardFrame, CardLine, QuestionFrame } from "./card-frame";
import { GuideCardBody, guideCardOf } from "./guide-card";
import { type DraftRegister, GuideDrafts } from "./guide-drafts";
import { GuideOperatorHead, operatorTitle } from "./guide-operator";
import { GuideReady, GuideResultCard, GuideReview, GuideUploadsLine, runAttrs } from "./guide-review";
import { PlainText, shownText } from "@/components/plain-text";

type Values = Record<string, unknown>;

/** 卡里加载占位（ccs：卡里加载用骨架，不写字、不转圈）：三条字高的条。 */
const GuideSkeleton: FC = () => (
  <div className="cc-guide-body flex min-w-0 flex-col gap-(--cc-space-8)" data-slot="cc-guide-wait" aria-busy>
    <Skeleton /><Skeleton /><Skeleton className="w-1/2" />
  </div>
);
type Act = GuideAct;

/** 一题的输入（按 input 选组件）。 */
const QuestionBody: FC<{
  run: string; sessionId: string | null; question: GuideQuestion; all: readonly GuideQuestion[]; values: Values; disabled: boolean;
  known?: readonly ChoiceItem[]; onKnown: (rows: ChoiceItem[]) => void;
  onChange: (value: unknown) => void;
}> = ({ run, sessionId, question: q, all, values, disabled, known, onKnown, onChange }) => {
  const value = values[q.key];
  // 取服务端的选项：声明了搜索的打字搜，带 more 的「显示更多」取下一页（guide_search 任何选项步骤都给，约定第 3 条）；
  // 搜索框只在声明了搜索的题上出
  const search = q.search || q.more ? (txt: string, start: number) => searchGuide(run, q.key, txt, start) : undefined;
  const box = !!q.search;
  switch (q.input) {
    case "choice":
    case "multi":
      return (
        <ChoiceField options={q.options ?? []} more={q.more} search={search} searchBox={box} multi={q.input === "multi"} label={q.title} disabled={disabled}
          value={value as string | string[] | undefined} recommended={q.tier === "how" && typeof q.preselected === "string" ? q.preselected : undefined}
          query={q.query} known={known} onKnown={onKnown} onChange={onChange} />
      );
    case "amounts":
      return search || q.more ? (
        <SearchAmountsField options={q.options ?? []} more={q.more} search={search} searchBox={box} rows={(value as AmountRow[]) ?? []} zero={q.zero} qty={q.qty} maxRows={q.max_rows}
          label={q.title} disabled={disabled} known={known} onKnown={onKnown} onChange={onChange} />
      ) : (
        <AmountsField options={q.options ?? []} rows={(value as AmountRow[]) ?? []} zero={q.zero} qty={q.qty} maxRows={q.max_rows} disabled={disabled} onChange={onChange} />
      );
    case "split":
      return <SplitField options={q.options ?? []} rows={(value as AmountRow[]) ?? []} total={splitTotal(q, all, values)} maxRows={q.max_rows} disabled={disabled} onChange={onChange} />;
    case "file":
      return <FileField sessionId={sessionId} value={(value as string[]) ?? []} label={q.title} disabled={disabled} onChange={onChange} />;
    case "questions":
      return <SubQuestionsField sessionId={sessionId} questions={q.questions ?? []} value={(value as Values) ?? {}} disabled={disabled} onChange={onChange} />;
    default:
      return (
        <div className="cc-guide-body">
          <ValueField kind={q.input as "month" | "date" | "time" | "number" | "text"} label={q.title} disabled={disabled}
            value={typeof value === "string" ? value : ""} onChange={onChange} />
        </div>
      );
  }
};

/** 已定项改值（11-16 引擎定：选项走 guide_search 取第一页，decided 不带选项）：选项类用单选，其余按输入方式一格。 */
const DecidedEdit: FC<{ run: string; item: GuideDecided; value: unknown; disabled: boolean; onChange: (value: unknown) => void }> = ({
  run, item, value, disabled, onChange,
}) => {
  const [page, setPage] = useState<{ options: GuideOption[]; more: boolean } | null>(null);
  const choice = !item.input || item.input === "choice";
  useEffect(() => {
    if (!choice) return;
    let alive = true;
    void searchGuide(run, item.key, "", 0).then((found) => alive && setPage(found), (err) => reportCaught(err, "guide-decided"));
    return () => { alive = false; };
  }, [run, item.key, choice]);
  if (!choice) {
    return (
      <ValueField kind={item.input as "month" | "date" | "time" | "number" | "text"} label={item.title} disabled={disabled}
        value={typeof value === "string" ? value : typeof item.value === "string" ? item.value : ""} onChange={onChange} />
    );
  }
  if (!page) return <GuideSkeleton />;
  return (
    <ChoiceField options={page.options} more={page.more} search={(txt, start) => searchGuide(run, item.key, txt, start)} multi={false}
      label={item.title} disabled={disabled} value={(value as string | undefined) ?? (typeof item.value === "string" ? item.value : undefined)}
      onChange={onChange} />
  );
};

/** 「已定 n 项」：后台能定的、不用问的（照服务端给的显示名），收在折叠里；每项可点「编辑」改，改了随这一轮一起交。 */
const Decided: FC<{
  run: string; items: readonly GuideDecided[]; open?: boolean; values: Values; disabled: boolean; onChange: (key: string, value: unknown) => void;
}> = ({ run, items, open, values, disabled, onChange }) => {
  const [shown, setShown] = useState(!!open);
  const [editing, setEditing] = useState<string | null>(null);
  if (!items.length) return null;
  return (
    <Collapsible open={shown} onOpenChange={setShown} data-slot="cc-guide-decided">
      <CollapsibleTrigger asChild>
        <Button variant="ghost" size="sm" type="button">
          {shown ? <ChevronDownIcon /> : <ChevronRightIcon />}
          {guide.decided(items.length)}
        </Button>
      </CollapsibleTrigger>
      <CollapsibleContent>
        {items.map((item) => (
          <div key={item.key} data-key={item.key} className="flex min-w-0 flex-col">
            {/* 整行是按钮（同复核卡能回到某一步的那一行），点了展开改值 */}
            <Button type="button" variant="ghost" size="sm" className="w-full justify-start" aria-label={`${t("edit")} ${item.title}`}
              aria-expanded={editing === item.key} disabled={disabled} data-slot="cc-guide-decided-edit"
              onClick={() => setEditing(editing === item.key ? null : item.key)}>
              <span className="min-w-0 flex-1 text-start text-(--cc-ink-3)">{item.title}</span>
              <span className="text-end">{item.value_label ?? (typeof item.value === "string" ? item.value : "")}</span>
              {editing === item.key ? <ChevronDownIcon /> : <ChevronRightIcon />}
            </Button>
            {editing === item.key && (
              <DecidedEdit run={run} item={item} value={values[item.key]} disabled={disabled} onChange={(value) => onChange(item.key, value)} />
            )}
          </div>
        ))}
      </CollapsibleContent>
    </Collapsible>
  );
};

/** 题卡是按哪本账套画的：换了账套就是一张空的新卡，存在本机没交的也不接回来（开卡时账套没定的，换了不会失效、版本也不变，D-201）。 */
const bookTail = (view: GuideView | null) => (view?.ledger ? `@${view.ledger}` : "");

/** 在问的这一轮。 */
const Asking: FC<{ view: GuideView; sessionId: string | null; busy: boolean; failure: string; act: Act; decidedOpen?: boolean; polling?: boolean }> = ({
  view, sessionId, busy, failure, act, decidedOpen, polling,
}) => {
  const card = view.card!;
  const questions = card.questions;
  // 上次离开时答了没交的（存本机，同一次引导的同一版才接）：接回答案、回到离开时那一题；有被退回的题时停在退回的那题
  const keepAs = `guide:${view.run}${bookTail(view)}`;
  const [kept] = useState<KeptForm | null>(() => keptForm(loadCard(keepAs, view.version), questions, card.decided));
  const [pos, setPos] = useState(() => {
    const left = kept && !Object.keys(card.returned ?? {}).length ? questions.findIndex((question) => question.key === kept.at) : -1;
    return left >= 0 ? left : firstPosition(questions, card.returned);
  });
  // 只记人动过的（取消勾选、跳过也算动过）；没动过的照题此刻的开头值——选项读好后才来的 prefill 也带得上，又多出一张时跟着撤
  const [touched, setValues] = useState<Values>(kept?.values ?? {});
  const [known, setKnown] = useState<Record<string, ChoiceItem[]>>(kept?.known ?? {});
  const values: Values = { ...Object.fromEntries(questions.map((q) => [q.key, initialValue(q)])), ...touched };
  const place = Math.min(pos, Math.max(questions.length - 1, 0));
  const q = questions[place];
  const all: Values = { ...(card.answers ?? {}), ...values };
  const ok = (question: GuideQuestion) => answeredOk(question, values[question.key], question.input === "split" ? splitTotal(question, questions, all) : "");
  const skippable = (question: GuideQuestion) => !question.required && isEmpty(values[question.key]);
  const last = place >= questions.length - 1;
  // 还在读的题（服务端 wait、选项还没来）：不往下、不提交、不跳过——12-03 窗口 5：第 2 页还在读就按了 Ctrl↵，整张卡按没答提交、票被留下。
  // 只在页面还在过一会儿再取时拦：取的次数用完（电脑没开、读失败）还拦就卡死、只剩拒绝，那时照旧可跳过
  const loading = (question: GuideQuestion) => !!polling && !!question.wait && !(question.options ?? []).length;
  const ready = !questions.some(loading) && questions.every((question) => ok(question) || skippable(question));
  const [decidedValues, setDecided] = useState<Values>(kept?.decided ?? {});
  const at = q?.key ?? "";
  useEffect(() => {
    const pack = packForm({ at, values: touched, decided: decidedValues, known });
    if (pack) saveCard(keepAs, view.version, pack);
    else dropCard(keepAs);
  }, [keepAs, view.version, at, touched, decidedValues, known]);
  const submit = () => {
    const given: Values = {};
    for (const question of questions) if (ok(question)) given[question.key] = toSend(question, values[question.key]);
    // 已定项只交改过的（同第 1 期卡）
    for (const item of card.decided) {
      const changed = decidedValues[item.key];
      if (!isEmpty(changed) && changed !== item.value) given[item.key] = changed;
    }
    act(async (now) => {
      const next = await answerGuide(now.run, given, now.version, view.ledger);
      if (sessionId && given.period && next.period === given.period) notePeriod(sessionId, next.period);
      return next;
    });
  };
  const primary = () => {
    if (q && loading(q)) return;
    if (last) {
      if (ready) submit();
    } else setPos(place + 1);
  };
  const skip = () => {
    if (loading(q)) return;
    setValues((s) => ({ ...s, [q.key]: undefined }));
    if (last) submit(); else setPos(place + 1);
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && !busy) {
      e.preventDefault();
      primary();
    }
  };
  const refused = refusedText(view, q?.key ?? "");
  const returned = card.returned?.[q?.key ?? ""];
  if (!q) {
    // 没有要问的（全都定了、等服务端生成草稿）：只留已定项
    return (
      <Decided run={view.run} items={card.decided} open={decidedOpen} values={decidedValues} disabled={busy}
        onChange={(key, value) => setDecided((s) => ({ ...s, [key]: value }))} />
    );
  }
  const multi = q.input === "multi" || q.input === "file";
  return (
    <div className="cc-askq-wrap" onKeyDown={onKey}>
      <Questionnaire noValidate onSubmit={(e) => { e.preventDefault(); primary(); }} data-phase="ask">
        <QuestionnaireItem key={q.key} name={q.key} multiple={multi} data-slot="cc-guide-question" data-key={q.key} data-input={q.input}>
          <QuestionnaireTitle data-slot="cc-askq-question">{q.title || businessName(view.business)}</QuestionnaireTitle>
          {questions.length > 1 && (
            <div className="cc-ui-questionnaire-pager" data-slot="cc-askq-pager">
              <Button type="button" variant="ghost" size="icon-xs" aria-label={ask.prev} disabled={place === 0} onClick={() => setPos(place - 1)}>
                <ChevronLeftIcon />
              </Button>
              <span className="cc-askq-nth cc-ui-questionnaire-progress">{ask.nth(place + 1, questions.length)}</span>
              <Button type="button" variant="ghost" size="icon-xs" aria-label={ask.after} disabled={last} onClick={() => setPos(place + 1)}>
                <ChevronRightIcon />
              </Button>
            </div>
          )}
          {(q.facts ?? []).map(shownText).filter(Boolean).map((fact) => <QuestionnaireDescription key={fact} data-slot="cc-guide-fact"><PlainText value={fact} /></QuestionnaireDescription>)}

          {(returned || refused) && (
            <Alert variant="destructive" data-slot="cc-guide-returned">
              <AlertDescription>{returned?.text || refused}</AlertDescription>
            </Alert>
          )}
          {/* 还在读（服务端 wait）：题下那行事实就是服务端的说法，选项处只放骨架占位，不再写「正在加载」（验收 B8：同一件事说两遍） */}
          {q.wait && !(q.options ?? []).length ? (
            <GuideSkeleton />
          ) : (
            <QuestionBody run={view.run} sessionId={sessionId} question={q} all={questions} values={all} disabled={busy}
              known={known[q.key]} onKnown={(rows) => setKnown((s) => (rows.length || s[q.key]?.length ? { ...s, [q.key]: rows } : s))}
              onChange={(value) => setValues((s) => ({ ...s, [q.key]: value }))} />
          )}
        </QuestionnaireItem>
        <Decided run={view.run} items={card.decided} open={decidedOpen} values={decidedValues} disabled={busy}
          onChange={(key, value) => setDecided((s) => ({ ...s, [key]: value }))} />
        {failure && (
          <Alert variant="destructive" data-slot="cc-ask-failure">
            <AlertDescription className="line-clamp-(--cc-alert-lines)">{failure}</AlertDescription>
          </Alert>
        )}
        <QuestionnaireActions>
          {skippable(q) && (
            <Button type="button" variant="secondary" size="xs" className="col-start-2" data-slot="cc-askq-skip" disabled={busy || loading(q)} onClick={skip}>
              {ask.skip}
            </Button>
          )}
          {/* 不用 type=submit：问卷部件在提交时会先把焦点跳到空着的输入格（分摊里没用的方式本来就空着），不交 */}
          <Button type="button" size="xs" className="col-start-3" data-slot="cc-askq-next" onClick={primary} disabled={busy || loading(q) || (last ? !ready : !(ok(q) || skippable(q)))}>
            {last ? ask.submit : ask.next}
            <Shortcut keys="Ctrl↵" />
          </Button>
        </QuestionnaireActions>
      </Questionnaire>
    </div>
  );
};

/** 卡的外框（同提问卡，共用骨架 card-frame.tsx 的 QuestionFrame）。 */
const Frame: FC<{ view: GuideView; children: React.ReactNode; head?: React.ReactNode; headBody?: React.ReactNode }> = ({ view, children, head, headBody }) => (
  <QuestionFrame slot="cc-guide-run" attrs={runAttrs(view)} head={head} headBody={headBody}>
    {children}
  </QuestionFrame>
);

/** 取消 / 失效（F5）：一行，不能点（共用骨架的一行态）。按单据的卡被拒绝的：一行写「已拒绝 N」，带「撤回」（那几张回到待录，12-03）。 */
export const GuideClosed: FC<{ view: GuideView; busy?: boolean; act?: Act }> = ({ view, busy, act }) => {
  const held = view.rejected ?? [];
  const answer = held.length && act ? (
    <span className="flex min-w-0 items-center gap-(--cc-space-8)">
      <span className="min-w-0 flex-1">{guide.rejected(held.length)}</span>
      <Button type="button" variant="secondary" size="xs" data-slot="cc-guide-restore" disabled={busy}
        onClick={() => act((now) => restoreGuide(now.run, now.version))}>
        {guide.withdraw}
      </Button>
    </span>
  ) : view.status === "cancelled" ? steps.cancelled : guide.expired;
  return (
    <CardLine slot="cc-guide-run" phase="cancelled"
      attrs={{ "data-run": view.run, "data-status": view.stale ? "expired" : view.status, "data-ended": "",
        ...(held.length ? { "data-rejected": String(held.length) } : { "aria-disabled": "true" }) }}
      title={businessName(view.business)} answer={answer} />
  );
};

/** 按单据的题卡（documents 源的题卡段）：就是第 1 期那张卡（同一组件、同一种答案 [{key, value}]），交给这次引导。代录时卡头
 *  （写入 公司 · 账套 · 电脑）与登录 / 事实行在同一张卡的上半截，题目接在下面（一张卡，不另起一张）。 */
const DocumentsCard: FC<{ view: GuideView; sessionId: string | null; busy: boolean; failure: string; act: Act }> = ({ view, sessionId, busy, failure, act }) => {
  const title = operatorTitle(view);
  // 按版本重置题卡：服务端回「卡变了」（出题到作答之间判定变了）时加了版本，换成此刻的题、不沿用上一张的选择与「已提交」状态；
  // 服务端不收的原因（已翻好的字）写在卡上（出错 / 等锁照旧在卡脚），不再「点了不动、不说原因」（12-14 erpcowork）
  // 直写也是一张卡：业务名（代录是「写入 公司 · 账套 · 电脑」）作卡头、事实行在下，题目接在同一张卡里（12-17：原来直写有事实行时
  // 业务名单独一个框、题目另一个框，看着是两张卡）
  const facts = !!title || !!view.card?.facts || !!view.later;
  const body = (
    <GuideCardBody key={`${view.run}:${view.version}:${view.ledger ?? ""}`} card={guideCardOf({ card: view.card })} company={view.company} session={sessionId ?? ""} phase="ask"
      busy={busy} framed={!facts} failure={view.outcome === "refused" ? refusedText(view) : ""}
      peek={(answers) => peekGuide(view.run, answers, view.version).then((out) => {
        // 判定 / 版本变了：按正常取卡重画（同一次运行取最新的一版），这张不换
        if (out.changed) act((now) => viewGuide(now.run), { quiet: true });
        return out.card?.questions ? guideCardOf({ card: out.card }) : null;
      })}
      keep={{ card: `guide:${view.run}${bookTail(view)}`, version: view.version }}
      onSubmit={(answers) => act((now) => answerGuide(now.run, { answers }, now.version, view.ledger))} />
  );
  if (facts) {
    // 卡头（代录「写入 公司 · 账套 · 电脑」，直写是业务名）与事实行在同一张卡的上半截，题目接在下面；12-17：原来直写有事实行时
    // 业务名单独一个框、题目另一个框，看着是两张卡
    return (
      <QuestionFrame slot="cc-guide-run" attrs={{ ...runAttrs(view), "data-stage": "asking" }} head={title ?? businessName(view.business)}
        headBody={<GuideOperatorHead view={view} busy={busy} act={act} />}>
        {body}
        <CardFoot buttons={[]} failure={failure} />
      </QuestionFrame>
    );
  }
  return (
    <div data-slot="cc-guide-run" data-run={view.run} data-status={view.status} data-business={view.business} data-stage="asking"
      className="flex min-w-0 flex-col gap-(--cc-turn-gap)">
      {body}
      <CardFoot buttons={[]} failure={failure} />
    </div>
  );
};

/** 一张卡此刻的样子（只画，不取）：展示页与对话页共用。卡片骨架一套（card-frame.tsx）：问答是问卷版式，复核 / 结果 / 识别中是头体脚。 */
export const GuideRunView: FC<{
  view: GuideView; sessionId: string | null; busy: boolean; failure: string; act: Act; decidedOpen?: boolean;
  /** 卡片还在过一会儿再取（等待里转圈用；取的次数用完就不转了，原因句照旧） */ polling?: boolean;
  /** 对话里排在最后（后面没有别的卡和消息）：结果卡整张显示；不是最后的收成一行（12-17） */ latest?: boolean;
}> = ({ view, sessionId, busy, failure, act, decidedOpen, polling, latest = true }) => {
  if (isClosed(view)) return <GuideClosed view={view} busy={busy} act={act} />;
  const props = { view, sessionId, busy, failure, act, polling };
  const documents = view.source === "documents";
  const head = documents ? (
    <>
      <GuideOperatorHead view={view} busy={busy} act={act} />
      {view.uploads && view.stage !== "reading" ? <GuideUploadsLine uploads={view.uploads} /> : null}
    </>
  ) : null;
  if (view.result) return <GuideResultCard {...props} latest={latest} head={documents ? <GuideOperatorHead view={view} busy={busy} act={act} /> : null} />;
  if (documents && view.stage === "asking" && view.card) return <DocumentsCard view={view} sessionId={sessionId} busy={busy} failure={failure} act={act} />;
  if (documents && view.stage === "reading" && view.uploads) {
    return (
      <CardFrame title={operatorTitle(view) ?? businessName(view.business)} slot="cc-guide-run" attrs={runAttrs(view)} failure={failure}>
        <GuideOperatorHead view={view} busy={busy} act={act} />
        <GuideUploadsLine uploads={view.uploads} />
      </CardFrame>
    );
  }
  if (view.review && (documents ? view.stage === "review" : view.status === "reviewing")) return <GuideReview {...props} head={head} />;
  // 没有复核的表单（不写账的）能确定了：出确定卡，不停在只剩「已定 n 项」的问卷上。跳过的选填题服务端不再出（12-22），
  // 还有题就是没出现过的或点「改」回来补的，照常画题
  if (!documents && view.status === "asking" && view.card?.ready && !view.card.questions.length) return <GuideReady {...props} />;
  if (view.card && (view.status === "asking" || (documents && view.stage === "files"))) {
    const title = documents ? operatorTitle(view) : null;
    return (
      <Frame view={view} head={title} headBody={title ? <GuideOperatorHead view={view} busy={busy} act={act} /> : null}>
        {/* 交过的都没识别成、回到交文件（服务端 stage files 带 uploads）：每份的原因照旧列着，下面换一份再交 */}
        {documents && view.uploads ? <GuideUploadsLine uploads={view.uploads} /> : null}
        <Asking key={`${view.run}:${view.version}:${view.ledger ?? ""}`} view={view} sessionId={sessionId} busy={busy} failure={failure} act={act} decidedOpen={decidedOpen} polling={polling} />
      </Frame>
    );
  }
  return null;
};

/** 识别推送来了以后多久取一次卡（几份同时逐页推时合成一次）。 */
const OCR_WAKE_MS = 1500;
/** 账套名单变了推来的事件合成一次的间隔 */
const LEDGERS_WAKE_MS = 2000;

const NO_TICK = () => () => {};
/** 这段对话有没有新动静（来了新消息、代录的某张单状态变了）；没有会话回空串。 */
function useConversationTick(sessionId: string | null): string {
  const controller = sessionId ? getSessionController(sessionId) : null;
  const last = useRef<{ messages: unknown; progress: unknown; key: string } | null>(null);
  return useSyncExternalStore(controller?.subscribe ?? NO_TICK, () => {
    if (!controller) return "";
    const { messages, progress } = controller.getSnapshot();
    if (last.current?.messages !== messages || last.current.progress !== progress) {
      last.current = { messages, progress, key: `${messages.length}\n${operatorDocsKey(messages, progress)}` };
    }
    return last.current.key;
  });
}

/** 对话里的一次引导：按事件的版本取 view；在等读取时退避再取；作答 / 确定 / 取消后用服务端回的那份。 */
export const GuideRunCard: FC<{ run: GuideRun; sessionId: string | null; latest?: boolean }> = ({ run, sessionId, latest = true }) => {
  const [view, setView] = useState<GuideView | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const tries = useRef(0);
  // 等待的取数次数用完了（电脑没开、读失败这类不会自己好的，原因句写着）：不再转圈
  const [gaveUp, setGaveUp] = useState(false);
  // 刚在这张卡上点过（作答、确定、改格……）：下一步出来时不管在不在底部都滚到它（用户就在看这张卡）
  const acted = useRef(false);
  // 提交排队、只认不比卡上旧的一版（lib/guide-act.ts；12-04 真机：先填票面第一次点确定明细清空）
  const acts = useRef<GuideActs | null>(null);
  acts.current ??= createGuideActs({
    show: setView,
    busy: setBusy,
    settled: (next) => {
      // 没收下（拒收）：这张卡还停在这一步，不留「刚点过」——之后后台换步时用户可能已经在翻历史
      if (next.outcome === "refused" || next.outcome === "stopped") acted.current = false;
      // 确定撞上等锁超时（服务端已自己重来过）：卡回到确定前、照旧可点「确定」，卡上显示服务端给的现成「请稍后重试」（12-02）
      if (next.outcome === "busy") { acted.current = false; setFailure(next.reason_text ?? ""); }
    },
    failed: (err) => { acted.current = false; setFailure(shownError(err)); },
  });
  // 取卡连着失败的次数（网络断了、服务端一时出错）：取到新的一版清零。失败时卡片不变，`missed` 加一让下面接着排下一次
  const misses = useRef(0);
  const [missed, setMissed] = useState(0);
  const seen = useRef<GuideView | null>(null);
  // 第一次取卡超过一秒还没回来（一百多张票的卡服务端逐张预检，要十几秒）：卡的位置转圈，不留空白像没了（12-22 实测）
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    if (view) return;
    const timer = window.setTimeout(() => setSlow(true), 1000);
    return () => window.clearTimeout(timer);
  }, [view]);
  const load = useCallback(() => {
    void viewGuide(run.run).then((next) => { acts.current?.accept(next); },
      (err) => { misses.current += 1; setMissed((n) => n + 1); reportCaught(err, "guide-view"); });
  }, [run.run]);
  useEffect(load, [load, run.version]);
  // 换版本、换状态时次数从头算；卡上有了真进展（换段、多读了几页、又一张写出结论……）也从头算（`waitSignal`）。在排下一次之前算：
  // 同一次画出来里先排后清的话，取满次数的那一版会先判「停下」
  const progressKey = `${view?.version ?? ""}|${view?.status ?? ""}|${waitSignal(view)}`;
  const counted = useRef(progressKey);
  useEffect(() => {
    if (view !== seen.current) { seen.current = view; misses.current = 0; }
    if (progressKey !== counted.current) {
      counted.current = progressKey;
      tries.current = 0;
      setGaveUp(false);
    }
    // 识别中要多久等多久（不封顶，`readingWait`）；复核里等电脑读账套、等人把电脑打开按长档；读完 / 电脑上线后卡片自己换，不用切走再切回、不用重传
    const plan = nextPoll(view, tries.current, misses.current, document.visibilityState === "hidden");
    if (plan.kind === "gave_up") {
      // 取满次数还在等：报一条（转圈本身不当卡死报，见 lib/stall-report.ts），卡上给「重试」
      if (!gaveUp && isWaiting(view)) reportCaught(new Error(`CC wait_gave_up: ${view?.stage ?? view?.status ?? ""}`), "wait_gave_up");
      setGaveUp(true);
    }
    // 取满次数的隔久一点再取（plan.delay）：结果晚到了卡片自己换；「重试」留着
    if (plan.kind === "none" || plan.kind === "paused" || plan.delay === undefined) return;
    const timer = window.setTimeout(() => { tries.current += 1; load(); }, plan.delay);
    return () => window.clearTimeout(timer);
  }, [view, missed, load, progressKey]);
  // 识别中：共用识别队列推来这张卡在等的那份有了新进展（读到第几页、有结论）马上取一次，读完当场换成题卡，不等下一次定时
  const reading = readingWait(view);
  const viewRef = useRef(view);
  viewRef.current = view;
  useEffect(() => {
    if (!reading) return;
    let timer = 0;
    const off = onSiteEvent("pearnly_ocr_work", (data) => {
      if (timer || !wakesOn(viewRef.current, data)) return;
      // 几份同时识别、逐页推时推得密：这么久里最多取一次
      timer = window.setTimeout(() => { timer = 0; load(); }, OCR_WAKE_MS);
    });
    return () => { off(); if (timer) window.clearTimeout(timer); };
  }, [reading, load]);
  // 可写的账套变了：开着的卡马上再取一次（卡是服务端现算的），不用切走再切回。几件事挨着推时合成一次；版本不变，答了没交的留着
  const follows = followsLedgers(view);
  useEffect(() => {
    if (!follows) return;
    let timer = 0;
    const off = onSiteEvent(LEDGERS_EVENT, () => {
      if (timer) return;
      timer = window.setTimeout(() => { timer = 0; tries.current = 0; setGaveUp(false); load(); }, LEDGERS_WAKE_MS);
    });
    return () => { off(); if (timer) window.clearTimeout(timer); };
  }, [follows, load]);
  // 回到这个窗口（切回来、电脑从睡眠醒来）：还在等的卡再取一次、次数从头算（取的次数用完后人回来看时不停在旧的那一版；
  // 识别中在后台时不排定时器，也靠这一下接上）
  useEffect(() => {
    const back = () => {
      if (document.visibilityState !== "visible" || !(isWaiting(view) || waitsOnPerson(view))) return;
      tries.current = 0;
      misses.current = 0;
      setGaveUp(false);
      load();
    };
    document.addEventListener("visibilitychange", back);
    window.addEventListener("focus", back);
    return () => { document.removeEventListener("visibilitychange", back); window.removeEventListener("focus", back); };
  }, [view, load]);
  // 不在答题了（到了复核、办完、取消、失效）：存在本机的那份删掉
  const answering = !view || (view.status === "asking" && !!view.card);
  useEffect(() => { if (!answering) for (const tail of ["", "+decided", bookTail(view), `${bookTail(view)}+decided`]) dropCard(`guide:${run.run}${tail}`); }, [answering, run.run, view]);
  // 没选公司时开出来的卡（打字说收款）：随即弹「选择公司」，选好这张卡接着走（服务端补进这次引导，不算换卡）；关掉了可点下面的「公司」
  const thread = useAuiState((s) => s.threadListItem.id);
  const unfiled = latest && !!view && OPEN_STEP.has(view.status) && !view.company && companyMissing(sessionId);
  useEffect(() => {
    if (unfiled && offerOnce(run.run)) void companyFirst(thread, sessionId, true).then((chosen) => { if (chosen) load(); });
  }, [unfiled, run.run, thread, sessionId, load]);
  // 本页记的运行状态跟上（菜单在引导开着时不出，推送断开时也按卡上这一版判）
  useEffect(() => { if (view && sessionId) noteRunView(sessionId, view); }, [view, sessionId]);
  const act: Act = useMemo(() => (call, options) => {
    acted.current = true;
    setFailure("");
    void acts.current?.act(call, options?.quiet);
  }, []);
  // 没点业务交的票识别完了（view.reroute）：随即请服务端按票面方向改投一次（取卡是 GET 不写库）；同一版只请一次
  const rerouted = useRef("");
  useEffect(() => {
    if (!view?.reroute || busy) return;
    const key = `${view.run}:${view.version}`;
    if (rerouted.current === key) return;
    rerouted.current = key;
    // 没请成（网络一时不通）：下次取到卡再请；服务端在作答 / 确定前也会补改投
    void rerouteGuide(view.run).then(setView, (err) => { rerouted.current = ""; reportCaught(err, "guide-reroute"); });
  }, [view, busy]);
  // 直写确定后有停在要人选的（结果里 reask）：随即请服务端把这张卡转回出题，只问这几张（车 2，12-18）；同一版只请一次，
  // 服务端不收（已转回过一次 / 不是这一版）就照结果卡显示
  const reasked = useRef("");
  useEffect(() => {
    if (!view || busy || view.status !== "done" || !isDocResult(view.result) || !view.result.reask) return;
    const key = `${view.run}:${view.version}`;
    if (reasked.current === key) return;
    reasked.current = key;
    act((now) => reaskGuide(now.run, now.version), { quiet: true });
  }, [view, busy, act]);
  // 对话里来了新消息（代录收尾、推送晚到的结论），这张结果卡还有没写成的行：重取一次（12-18 真机：代录点「继续」写成 RR…，
  // 结果卡仍是「失败」——结论定了就不再取，后来的重试它不知道）。同一张单只显示它最新的结果。12-23 真机仍出：收尾那句并在原来那条
  // 消息里，条数没变；现在代录单据的状态一变也重取（lib/operator-docs.ts）
  const tick = useConversationTick(sessionId);
  const seenTick = useRef(tick);
  useEffect(() => {
    if (tick === seenTick.current || !view) return;  // 卡还没取到时的变化留着：取到的那份可能是变化之前算的
    seenTick.current = tick;
    if (view.status !== "done" || !isDocResult(view.result)) return;
    if (view.result.rows.some((row) => row.status !== "entered")) load();
  }, [tick, view, load]);
  // 复核卡上改了没提交的格子登记到这里，「确定 / 写入」前先提交（guide-drafts.ts）
  const drafts: DraftRegister = useCallback((key, flush) => acts.current?.draft(key, flush), []);
  const frame = useRef<HTMLDivElement>(null);
  useRevealStep(frame, view, acted);
  const retry = [{ slot: "cc-guide-retry", label: t("retry"), primary: true,
    onClick: () => { tries.current = 0; misses.current = 0; setGaveUp(false); load(); } }];
  if (!view) {
    if (!slow || !OPEN_STEP.has(run.status)) return null;
    return (
      <div data-slot="cc-guide-run-loading" role="status">
        {gaveUp ? <CardFoot busy={busy} buttons={retry} /> : <Spinner />}
      </div>
    );
  }
  return (
    <div ref={frame} data-slot="cc-guide-run-step" className="empty:hidden" data-cc-wait={isWaiting(view) && !gaveUp ? "polling" : undefined}>
      <GuideDrafts.Provider value={drafts}>
        <GuideRunView view={view} sessionId={sessionId} busy={busy} failure={failure} act={act} polling={isWaiting(view) && !gaveUp} latest={latest} />
        {/* 取满次数还在等（题的选项在读、识别中、结果在写……）：不留一个不转也不能点的卡，给「重试」马上再取、次数从头算
            （复核卡自己的主按钮已是「重试」的不重复给；12-14 主会话：与「重试」同一机制） */}
        {gaveUp && isWaiting(view) && !retryInsteadOfWrite(view) ? (
          <CardFoot busy={busy} buttons={retry} />
        ) : null}
      </GuideDrafts.Provider>
    </div>
  );
};

/** 这张卡此刻在哪一步（变了就是走到了新的一步）：版本、状态、阶段、题、有没有复核 / 结果、等不等。 */
function stepOf(view: GuideView): string {
  return [view.version, view.status, view.stage ?? "", (view.card?.questions ?? []).map((q) => q.key).join(","),
    view.review ? "review" : "", view.result ? "result" : "", isWaiting(view) ? "wait" : ""].join("|");
}

/** 引导式一步接一步往下走（12-03）：卡换到新的一步时滚进可见区——在底部附近、或刚在这张卡上点过才滚；往上翻在看历史不拉回
 *  （lib/follow-scroll.ts NearBottom / revealTop）。第一次画出来只对开着的卡（打开旧对话不为已结束的卡挪画面）。 */
function useRevealStep(frame: RefObject<HTMLDivElement | null>, view: GuideView | null, acted: { current: boolean }) {
  const last = useRef("");
  const step = view ? stepOf(view) : "";
  useLayoutEffect(() => {
    if (!view || !step || step === last.current) return;
    const first = last.current === "";
    last.current = step;
    if (first && !OPEN_STEP.has(view.status)) return;
    const by = acted.current;
    acted.current = false;
    const card = frame.current;
    const viewport = card?.closest<HTMLElement>('[data-slot="aui_thread-viewport"]');
    if (!card || !viewport) return;
    const watcher = NearBottom.of(viewport);
    if (!(by || watcher.near)) return;
    // 等这一步画好、量出高度（两帧：React 提交后浏览器排版一次）
    let frameId = requestAnimationFrame(() => {
      frameId = requestAnimationFrame(() => {
        // 上沿被盖住的：电脑是滚动区顶上的淡出条；手机是浮在内容上的顶栏（.cc-mtopbar，滚动区不另加淡出），取盖进视口的那一截
        const fade = viewport.querySelector<HTMLElement>('[data-slot="cc-thread-fade"]')?.offsetHeight ?? 0;
        const bar = document.querySelector<HTMLElement>(".cc-mtopbar");
        const top = Math.max(fade, bar ? bar.getBoundingClientRect().bottom - viewport.getBoundingClientRect().top : 0);
        const bottom = viewport.querySelector<HTMLElement>(".aui-thread-viewport-footer")?.offsetHeight ?? 0;
        watcher.reveal(card, { top, bottom });
      });
    });
    return () => cancelAnimationFrame(frameId);
  }, [step]);
}

/** 第一次画出来就滚到眼前的卡：还开着、等人操作的。 */
const OPEN_STEP: ReadonlySet<string> = new Set(["asking", "reviewing"]);
