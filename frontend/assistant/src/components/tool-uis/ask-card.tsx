// 通用提问卡片（工具 ask_user，用户 11-05：1:1 照 Claude Code 的原生提问卡片；组件固定，问什么、几道题、什么选项由 CC 决定）。
// 一张卡一次只问一题，几题在同一张卡里翻页：
//   - 头部一行：左边问题，右边「‹ 第 1 项，共 4 项 ›」（不止一题时），左右箭头来回翻；
//   - 选项一行一个：左边单选圆点（多选题是复选框），右边两行字（选项名；浅色小字说明依据），行间分隔线；推荐项排第一、名字带「(推荐)」、
//     默认选中；最后一项固定「其他」：选了可以自己输入（题目带 search 时是服务端可搜索的选择框，带 choices 时在给定的值里筛）；
//   - 底部靠右「跳过」（次要）与「下一步 ⌘↵」（主要），最后一题主按钮是「提交 ⌘↵」（快捷键提示经共用的 Shortcut：Windows 写 Ctrl↵、触屏不写），⌘ / Ctrl + 回车同主按钮；
//   - 卡片下方橙色小点 +「需要您的输入」（等人的时候）。
// 单选题照 Claude（B25）：选项前是编号 1 / 2 / 3（数字键同点），点一下（鼠标、触屏或数字键）就翻到下一题；最后一题、要填数的选项、
// 带勾选的选项（存货题「新建」下的「允许负库存」，12-17）、「其他」不自动翻。方向键在选项间移动不算点。
// 点完（交回了答案）：同「允许」卡片点完只剩问话与一行淡色所选；没答就没了写「已取消」。
// 带 show_if 的题（前面那一题选中某几个才问）随前面的回答收起 / 放出：翻页与「第 n 项，共 m 项」只算此刻要问的题（测试机 11-09）。
// 「跳过」= 这一题不定（交回时标 skipped），依赖它的单这次不写、留在对话里，其余照写（由 CC / 服务端处理）。
// 三处复用：ask_user 工具卡片（AskUserCard，答案交回这段会话）、代录中途那一张（operator-choose.tsx）、对话末尾的待处理框（pending.tsx），
// 后两处页面自己出题（ask-shared.ts 的 itemQuestion）。样式只用 globals.css 的 .cc-askq-* 与变量。

import type { ToolCallMessagePartComponent } from "@assistant-ui/react";
import { CheckIcon, ChevronLeftIcon, ChevronRightIcon, FileTextIcon, PencilIcon } from "lucide-react";
import { type FC, type KeyboardEvent, type ReactNode, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { Shortcut } from "@/components/shortcut";
import { Marquee } from "@/components/ui/marquee";
import { ask, co, guide, steps, t } from "@/i18n";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Questionnaire,
  QuestionnaireActions,
  QuestionnaireChoice,
  QuestionnaireChoiceDescription,
  QuestionnaireChoices,
  QuestionnaireDescription,
  QuestionnaireItem,
  QuestionnaireTitle,
} from "@/components/ui/questionnaire";
import type { CardPart } from "@/lib/approval-card";
import { reportCaught, withReport } from "@/lib/caught";
import { dropCard, loadCard, saveCard } from "@/lib/managed-agents/drafts";
import { approvalCard, floatingAsk, type Gates } from "@/lib/approval-card";
import { noteSentAnswer, offerAskReply, useSentAnswer } from "@/lib/ask-reply";
import { getSessionController } from "@/lib/managed-agents/session-controller";
import { useToolLabels } from "@/lib/tool-labels";
import {
  answered,
  answeredLine,
  carryStates,
  answeredTitle,
  entryOk,
  askActions,
  type AskQuestion,
  confirmAnswers,
  type AskResult,
  type AskState,
  initialStates,
  isRecommended,
  questionsOf,
  resultFrom,
  samePage,
  shownLabel,
  shownQuestions,
  isPicked, keptAnswers, packAnswers, questionKey, toggle,
  toggleOther, unpackAnswer,
} from "./ask-shared";
import type { CardPhase } from "./card-phase";
import { useSessionId } from "./operator-card";
import { type ChoiceOption, optionLabel } from "./operator-words";
import { PlainText, shownText } from "@/components/plain-text";

/** 按下后多久内的选中算「点了一下」（数字键、鼠标、触屏），单选题就翻到下一题。 */
const PICK_MS = 1000;

/** 「其他」展开后先列几条（其余「显示更多」：本页已取到的先放出，不够再向服务端取下一页）。 */
const OTHER_ROWS = 5;

/** 「其他」：打字；题目给了可选值（choices）就在里面筛，带 search 就去服务端搜（一页一页取），点一条就是它。 */
const OtherInput: FC<{ question: AskQuestion; state: AskState; onChange: (other: string, code?: string) => void }> = ({ question, state, onChange }) => {
  const [txt, setTxt] = useState(state.other ?? "");
  const [found, setFound] = useState<{ options: ChoiceOption[]; more: boolean } | null>(null);
  const [shown, setShown] = useState(OTHER_ROWS);
  const search = question.search;
  // 题目每次重画都是新对象：按内容认，不然打字后的计时会被反复重来、一直搜不出来
  const searchKey = search ? JSON.stringify(search) : "";
  useEffect(() => {
    if (!search) return;
    let alive = true;
    const timer = window.setTimeout(
      () => void askActions.search(search, txt.trim(), 0).then((page) => alive && setFound(page), withReport(undefined, "ask-search")),
      txt ? 250 : 0,
    );
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [searchKey, txt]);
  const more = () =>
    void askActions.search(search!, txt.trim(), found?.options.length ?? 0).then(
      (page) => setFound((before) => ({ options: [...(before?.options ?? []), ...page.options], more: page.more })),
      withReport(undefined, "ask-search"),
    );
  const needle = txt.trim().toLocaleLowerCase();
  const local = (question.choices ?? []).filter((c) => !needle || `${c.code} ${c.name}`.toLocaleLowerCase().includes(needle));
  const rows = search ? (found?.options ?? []) : local;
  const listed = rows.slice(0, shown);
  const hasMore = rows.length > shown || (!!search && !!found?.more);
  const showMore = () => {
    if (search && rows.length <= shown + OTHER_ROWS && found?.more) more();
    setShown((n) => n + OTHER_ROWS);
  };
  const listing = !!search || !!question.choices?.length;
  return (
    <div className="cc-askq-other" data-slot="cc-askq-other">
      <input
        className="cc-input w-full"
        autoFocus
        value={txt}
        aria-label={ask.other}
        placeholder={listing ? t("search") : undefined}
        onChange={(e) => {
          setTxt(e.target.value);
          setShown(OTHER_ROWS);
          onChange(e.target.value);
        }}
      />
      {listing && (
        <div className="cc-askq-other-list" role="listbox" aria-label={ask.other}>
          {listed.map((c) => {
            // 选项说法只认一处（`optionLabel`：新建 / 记费用 / 标记码只写名称 / 编码 + 名称）
            const label = optionLabel("", c);
            const on = state.otherCode === c.code;
            return (
              <button key={c.code} type="button" role="option" aria-selected={on} className="cc-menu-item" data-slot="cc-askq-choice" onClick={() => onChange(label, c.code)}>
                <Marquee className="min-w-0 flex-1 truncate">{label}</Marquee>
                {on && <CheckIcon />}
              </button>
            );
          })}
          {search && found !== null && !rows.length && <div className="cc-menu-label">{t("noResults")}</div>}
          {hasMore && (
            <button type="button" className="cc-show-more" data-slot="cc-askq-more" onClick={showMore}>
              {co.showMore}
            </button>
          )}
        </div>
      )}
    </div>
  );
};


/** 卡片本体。phase：ask 能答；answered 只剩问话与一行所选（result）；cancelled 写「已取消」。framed：自己带一层框与「需要您的输入」
 *  （待处理列表里嵌着用时不带）。 */
export const AskCard: FC<{
  questions: readonly AskQuestion[];
  phase: CardPhase;
  result?: AskResult | null | undefined;
  busy: boolean;
  /** 卡在按刚答的重判（引导卡源题）：选项与按钮先不能点，正在填的数字格照常能打——禁用会丢焦点，后面几位就打不进去（12 只留下 1，D-97） */
  waiting?: boolean;
  failure: string;
  onSubmit: (result: AskResult) => void;
  framed?: boolean;
  /** 卡片下方「需要您的输入」：不给时跟着 framed（嵌在列表里不画）；ask_user 在电脑上由对话的工作状态行画，这里不画。 */
  status?: boolean;
  slot?: string;
  /** 选项下面、按钮上面的附加区（引导卡的「已定 n 项」）。 */
  extra?: ReactNode;
  /** 按钮行最左边的次按钮：不交这几题、管别的事（补问卡上已停止的单的【继续】）。 */
  aside?: readonly { slot: string; label: string; onClick: () => void }[];
  /** 一开始停在第几题（展示页截图用）。 */
  startAt?: number;
  /** 推荐项默认选中。一律不预选（主会话 11-19，用户定「钱和对象的题不预选」，同引导卡）：推荐项只排第一、标「推荐」，点了才算。 */
  preselect?: boolean;
  /** 输入框里直接打字作答（浮着的 ask_user）：卡片把「用这句话交当前这题的『其他』」放进来。 */
  typed?: { current: ((text: string) => void) | null };
  /** 某一题的答改了（点选项、「其他」、填数）：引导卡点了源题按此刻的答重判（车 2）。 */
  onAnswer?: (states: readonly AskState[], at: number) => void;
  /** 答了还没交的存本机用的号（哪张卡、第几版）：切走对话、刷新后回来接着答；不给就不存。 */
  keep?: { card: string; version: number };
}> = ({ questions, phase, result, busy: sending, waiting = false, failure, onSubmit, framed = true, status = framed, slot = "cc-askq", extra, aside = [], startAt = 0, preselect = false, typed, onAnswer, keep }) => {
  const busy = sending || waiting;
  // pos：此刻要问的题里的第几题（带 show_if 的题随前面的回答收起，不占位置）
  const [pos, setPos] = useState(startAt);
  // 上次离开时答了没交的：按题的键接回，选项已经没有了的那题空着
  const [kept] = useState(() => (keep && phase === "ask" ? keptAnswers(loadCard(keep.card, keep.version)) : null));
  const back = (list: readonly AskQuestion[], now: AskState[]) =>
    now.map((s, i) => (answered(s) || s.skipped || s.other !== null ? s : unpackAnswer(list[i]!, kept?.answers[questionKey(list[i]!, i)]) ?? s));
  const [states, setStates] = useState<AskState[]>(() => back(questions, initialStates(questions, preselect)));
  // 接回来的还没落定：源题要按接回的答重判，补出来的题回来后再接它们的答、回到离开时那一题；人一动手就不再接
  const [settling, setSettling] = useState(!!kept);
  // 题目换了（引导卡点源题后重判回来的整张题）：当场按题的键接回答案（`carryStates`），不等下一轮，免得一帧用错位的答
  const [seen, setSeen] = useState(questions);
  if (seen !== questions) {
    setSeen(questions);
    const carried = carryStates(seen, states, questions, preselect);
    setStates(settling ? back(questions, carried) : carried);
    const page = samePage(seen, states, pos, questions, carried);   // 前面少了题也仍停在原来那一题
    if (page !== null && page !== pos) setPos(page);
  }
  const shown = shownQuestions(questions, states);
  const left = settling ? shown.findIndex((i) => questionKey(questions[i]!, i) === kept?.at) : -1;
  if (left >= 0 && left !== pos) setPos(left);
  const place = Math.min(pos, Math.max(shown.length - 1, 0));
  const at = shown[place] ?? 0;
  const q = questions[at];
  const state = states[at] ?? { labels: [], other: null };
  const last = place >= shown.length - 1;
  // 换题、改答都存；还在接回时不存（补出来的题还没回来，存了会丢它们的答）。答完就删；取消、失效的放着自己过期
  const card = keep?.card ?? "";
  const version = keep?.version ?? 0;
  useEffect(() => {
    if (!card) return;
    if (phase === "answered") return dropCard(card);
    if (phase !== "ask" || settling) return;
    const pack = packAnswers(questions, states, at);
    if (pack) saveCard(card, version, pack);
    else dropCard(card);
  }, [card, version, phase, settling, questions, states, at]);
  const judged = useRef(false);
  useEffect(() => {
    if (!kept || !settling) return;
    const here = new Set(questions.map(questionKey));
    const all = Object.keys(kept.answers).every((key) => here.has(key));
    const source = questions.findIndex((question, i) => question.drives && answered(states[i], question));
    if (source >= 0 && onAnswer && (!judged.current || !all)) {
      judged.current = true;
      onAnswer(states, source);
    } else if (all) setSettling(false);
    // 接回来时、重判换了题时各看一次（答的变化不用看：人一动手就落定）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [questions]);
  const move = (next: number) => { setSettling(false); setPos(next); };
  const set = (next: AskState) => {
    setSettling(false);
    const all = states.map((s, i) => (i === at ? next : s));
    setStates(all);
    onAnswer?.(all, at);
  };
  // 人刚刚点过（按下鼠标 / 触屏、按数字键）：方向键在单选项间移动也会选中，那不算点，不翻页
  const touched = useRef(0);
  const touch = () => { touched.current = Date.now(); };
  const pickAndGo = (label: string, index: number) => {
    if (q.multiSelect || last || busy || Date.now() - touched.current > PICK_MS) return;
    const next = states.map((s, i) => (i === at ? toggle(q, s, label, index) : s));
    setSettling(false);
    setStates(next);
    forward(next);
    onAnswer?.(next, at);
  };
  const forward = (next: AskState[]) => {
    const visible = shownQuestions(questions, next);
    const now = visible.indexOf(at);
    if (now < 0 || now >= visible.length - 1) onSubmit(resultFrom(questions, next));
    else move(now + 1);
  };
  const primary = () => forward(states);
  const skip = () => {
    const next = states.map((s, i) => (i === at ? { labels: [], other: null, skipped: true } : s));
    setStates(next);
    forward(next);
  };
  // 输入框直接打字发出：这句是当前这题的「其他」，后面还没答的题记跳过，前面答过的照旧（照 Claude）
  if (typed) {
    typed.current = (text: string) => {
      if (busy || phase !== "ask") return;
      const visible = shownQuestions(questions, states);
      const now = visible.indexOf(at);
      const next = states.map((s, i) =>
        i === at ? { labels: [], other: text, skipped: false } : visible.indexOf(i) > now ? { labels: [], other: null, skipped: true } : s);
      onSubmit(resultFrom(questions, next));
    };
  }
  const onKey = (e: KeyboardEvent) => {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && !busy && phase === "ask") {
      e.preventDefault();
      // 同「下一步」按钮：这题没答不往下走（写账题必选，原来 Ctrl↵ 把没答的题当跳过交上去，票留在「待选择」）
      if (answered(state, q)) primary();
    }
  };
  // 数字键：问卷部件在按键冒泡时就点了那一项，要在它之前（捕获阶段）记下「点了」
  const onKeyCapture = (e: KeyboardEvent) => {
    if (/^[1-9]$/.test(e.key) && !e.metaKey && !e.ctrlKey && !e.altKey) touch();
  };
  const frame = (body: ReactNode) =>
    framed ? <div className="cc-steps-card cc-ui-questionnaire-card" data-slot={slot}>{body}</div> : <div className="cc-ui-questionnaire-card" data-slot={slot}>{body}</div>;

  if (!q) return null;
  if (phase !== "ask") {
    return frame(
      <div className="aui-step cc-ask" data-phase={phase}>
        <div className="cc-ask-q">
          {answeredTitle(questions, phase === "answered" ? result : null)}
        </div>
        <div data-slot="cc-ask-answer" className="cc-ask-answer">
          {phase === "answered" ? answeredLine(result) : phase === "expired" ? guide.expired : phase === "ended" ? "" : steps.cancelled}
        </div>
      </div>,
    );
  }
  const multi = !!q.multiSelect;
  // 版式照 Claude 的提问卡（用户 11-13）：卡头（题目左、翻页器右，首末项箭头变淡）、通栏行选项（圆点 + 名字 + 推荐徽章 + 灰色说明）、
  // 「其他」、附加区、右下「跳过」「下一步 / 提交」。全用 components/ui 的问卷部件与按钮，外观是问卷部件的卡片外观（.cc-ui-questionnaire-card）；
  // 翻页与答案由本卡管（带 show_if 的题、多选、「其他」搜索），问卷部件只画这一题
  return (
    <div className="cc-askq-wrap" onKeyDown={onKey} onKeyDownCapture={onKeyCapture}>
      {frame(
        <Questionnaire noValidate onSubmit={(e) => { e.preventDefault(); primary(); }} data-phase="ask" shortcuts={multi ? undefined : "numbers"}>
          {/* 有描述句（用户 12-17）：左上角是描述句、取代题名；手机上原件与翻页挪到卡底与「下一步」同一行（globals.css [data-prompt]） */}
          <QuestionnaireItem key={at} name={`q${at}`} multiple={multi} data-prompt={q.prompt ? "" : undefined}>
            <QuestionnaireTitle data-slot="cc-askq-question"><PlainText value={q.prompt || q.question} /></QuestionnaireTitle>
            {(shown.length > 1 || q.original?.url) && (
              <div className="cc-ui-questionnaire-pager" data-slot="cc-askq-pager">
                {/* 原件（提问重做 12-16）：卡头右侧同级的小图标按钮，不抢题目（用户 12-17「按钮太大」） */}
                {q.original?.url && (
                  <Button type="button" variant="ghost" size="icon-xs" aria-label={q.original.label} title={q.original.label} data-slot="cc-askq-original"
                    onClick={() => window.open(q.original!.url, "_blank", "noopener,noreferrer")}>
                    <FileTextIcon />
                  </Button>
                )}
                {shown.length > 1 && (
                  <>
                    <Button type="button" variant="ghost" size="icon-xs" aria-label={ask.prev} disabled={place === 0} onClick={() => move(place - 1)}>
                      <ChevronLeftIcon />
                    </Button>
                    <span className="cc-askq-nth cc-ui-questionnaire-progress">
                      <span data-slot="cc-askq-nth-long">{ask.nth(place + 1, shown.length)}</span>
                      <span data-slot="cc-askq-nth-short">{place + 1} / {shown.length}</span>
                    </span>
                    <Button type="button" variant="ghost" size="icon-xs" aria-label={ask.after} disabled={last} onClick={() => move(place + 1)}>
                      <ChevronRightIcon />
                    </Button>
                  </>
                )}
              </div>
            )}
            {shownText(q.subtitle) && <QuestionnaireDescription><PlainText value={q.subtitle} /></QuestionnaireDescription>}
            <QuestionnaireChoices aria-label={shownText(q.question)}>
              {q.options.map((o, n) => (
                <QuestionnaireChoice key={n} value={o.value ?? o.label} checked={isPicked(state, n, o.label)} data-slot="cc-askq-option"
                  disabled={busy} onChange={() => set(toggle(q, state, o.label, n))} onPointerDown={touch}
                  onClick={() => { if (!o.entry && !o.check) pickAndGo(o.label, n); }}>
                  <span className="flex flex-wrap items-center gap-(--cc-space-8)">
                    <span className="cc-askq-label">{shownLabel(shownText(o.label))}</span>
                    {(isRecommended(o) || o.hint) && <Badge variant="secondary">{guide.recommended}</Badge>}
                  </span>
                  {shownText(o.description) && <QuestionnaireChoiceDescription className="cc-askq-desc"><PlainText value={o.description} /></QuestionnaireChoiceDescription>}
                </QuestionnaireChoice>
              ))}
              {!q.noOther && (
                <QuestionnaireChoice value="__other" checked={state.other !== null} data-slot="cc-askq-other-option" disabled={busy}
                  onChange={() => set(toggleOther(q, state))} lead={multi ? undefined : <PencilIcon />}>
                  <span className="cc-askq-label">{ask.other}</span>
                </QuestionnaireChoice>
              )}
            </QuestionnaireChoices>
            {q.options.filter((o) => o.entry && state.labels.includes(o.label)).map((o) => (
              <div key={o.label} className="cc-guide-body" data-slot="cc-askq-entry">
                <Input inputMode="decimal" aria-label={shownLabel(shownText(o.label))} value={state.entries?.[o.label] ?? ""} disabled={sending}
                  aria-invalid={(!!state.entries?.[o.label] && !entryOk(o.entry!, state.entries?.[o.label])) || undefined}
                  onChange={(e) => set({ ...state, entries: { ...state.entries, [o.label]: e.target.value } })} />
              </div>
            ))}
            {q.options.map((o, i) => o.check && isPicked(state, i, o.label) && (
              <div key={i} className="cc-guide-body flex items-center gap-(--cc-space-8)" data-slot="cc-askq-check">
                <Checkbox id={`cc-askq-check-${at}-${i}`} checked={!!state.checks?.[i]} disabled={busy}
                  onCheckedChange={(value) => set({ ...state, checks: { ...state.checks, [i]: value === true } })} />
                <Label htmlFor={`cc-askq-check-${at}-${i}`}>{o.check}</Label>
              </div>
            ))}
            {!q.noOther && state.other !== null && (
              <OtherInput key={at} question={q} state={state} onChange={(other, code) => set({ ...state, other, otherCode: code, skipped: false })} />
            )}
          </QuestionnaireItem>
          {extra}
          {failure && (
            <div role="alert" data-slot="cc-ask-failure" className="cc-alert">
              <p className="line-clamp-(--cc-alert-lines)">{failure}</p>
            </div>
          )}
          <QuestionnaireActions>
            {aside.length > 0 && (
              <div className="col-start-1 flex flex-wrap items-center gap-(--cc-space-8) justify-self-start">
                {aside.map((button) => (
                  <Button key={button.slot} type="button" variant="secondary" size="xs" data-slot={button.slot} disabled={busy} onClick={button.onClick}>
                    {button.label}
                  </Button>
                ))}
              </div>
            )}
            {!q.required && (
              <Button type="button" variant="secondary" size="xs" className="col-start-2" data-slot="cc-askq-skip" disabled={busy} onClick={skip}>
                {ask.skip}
              </Button>
            )}
            <Button type="submit" size="xs" className="col-start-3" data-slot="cc-askq-next" disabled={busy || !answered(state, q)}>
              {last ? ask.submit : ask.next}
              <Shortcut keys="Ctrl↵" />
            </Button>
          </QuestionnaireActions>
        </Questionnaire>,
      )}
      {status && (
        <div className="cc-askq-status" data-slot="cc-askq-status">
          <span className="cc-needs-input-dot" aria-hidden="true" />
          <span className="cc-needs-input">{t("needsInput")}</span>
        </div>
      )}
    </div>
  );
};

/** ask_user 工具卡片此刻的样子（同「允许」卡片的判定，lib/approval-card.ts 的 approvalCard：服务端声明它要等人作答）：等作答 = ask；
 *  有结果 / 执行记录做完 = 点完；没答就没了 = 已取消。还没登记成等人作答（页面刚提醒服务端执行、门还没回来）回 null：卡片照样画、不能点。 */
export function askPhase(part: CardPart, gates: Gates): CardPhase | null {
  const card = approvalCard(part, gates);
  if (!card) return null;
  return card.phase === "answered" ? "answered" : card.phase === "ended" ? "ended" : card.phase;
}

/** 工具结果的正文 → 交回的答（读不出回 null）。 */
export function askResultOf(result: unknown): AskResult | null {
  if (result === undefined || result === null) return null;
  const text = typeof result === "object" && "text" in (result as object) ? String((result as { text: unknown }).text) : String(result);
  if (!/^\s*\{/.test(text)) return null;
  try {
    const parsed = JSON.parse(text) as AskResult;
    return Array.isArray(parsed?.answers) ? parsed : null;
  } catch (caughtError) {
    reportCaught(caughtError, "ask-result");
    return null;
  }
}

/** ask_user 这一张此刻的卡片（对话流里的 AskUserCard 与输入框上方的浮层 approval-sheet.tsx 共用）：「提交」= 对话的「允许」带上作答
 *  （session-controller 的 respondToApproval → confirm 的 answers），本页先定下；服务端核作答对不上题目会回「请求无效」，门放回来、
 *  卡片上方写原因，可以重答。status：卡片下方自己带「需要您的输入」。 */
export const AskUserBody: FC<{
  part: CardPart & { approval?: { id: string; failure?: string; sending?: boolean } };
  toolResult: unknown;
  sessionId: string | null;
  status: boolean;
  /** 浮在输入框上方的那张：输入框里直接打字就用来作答（lib/ask-reply.ts）。 */
  floating?: boolean;
}> = ({ part, toolResult, sessionId, status, floating = false }) => {
  // 入参按内容认（每次投影都是新对象，不然卡片里「其他」的搜索会被反复重来）
  const argsKey = JSON.stringify(part.args ?? null);
  const questions = useMemo(() => questionsOf(JSON.parse(argsKey)), [argsKey]);
  const labels = useToolLabels();
  // 本页刚交的（浮层里交的也算：浮层收起后对话流里这张接着显示所选）
  const sent = (useSentAnswer(part.approval?.id) as AskResult | undefined) ?? null;
  const phase = askPhase(part, labels);
  const submit = (result: AskResult) => {
    if (!sessionId || !part.approval) return;
    noteSentAnswer(part.approval.id, result);
    getSessionController(sessionId).respondToApproval(part.approval.id, true, undefined, confirmAnswers(result));
  };
  // 门放回来了（作答没送到 / 对不上题目）：本页刚交的不算，卡片回到能答
  const failure = part.approval?.failure ?? "";
  const shown: CardPhase = phase ?? "ask";
  const typed = useRef<((text: string) => void) | null>(null);
  useEffect(() => {
    if (!floating || !sessionId) return;
    return offerAskReply(sessionId, (text) => typed.current?.(text));
  }, [floating, sessionId]);
  return (
    <AskCard
      questions={questions}
      phase={shown}
      result={askResultOf(toolResult) ?? (shown === "answered" ? sent : null)}
      busy={phase === null || !!part.approval?.sending}
      failure={failure}
      onSubmit={submit}
      status={status}
      typed={floating ? typed : undefined}
      keep={part.approval ? { card: `ask:${part.approval.id}`, version: 0 } : undefined}
    />
  );
};

const NO_STORE = () => () => {};

/** 这段对话此刻浮在输入框上的那张提问卡是哪一步（没有回 undefined）；只订这一个值，回复每来一段不重画卡片。
 *  输入框（thread.tsx 的 Composer）也用它：浮着时占位字是「或直接回复…」。 */
export function useFloatingAskId(sessionId: string | null): string | undefined {
  const controller = sessionId ? getSessionController(sessionId) : null;
  return useSyncExternalStore(controller?.subscribe ?? NO_STORE, () => {
    const part = controller ? floatingAsk(controller.getSnapshot().messages) : undefined;
    return part?.type === "tool-call" ? part.toolCallId : undefined;
  });
}

/** 对话流里「正在提问」小标签（照 Claude）：这一张浮在输入框正上方答，对话流不撑开。 */
const AskingTag: FC = () => (
  <div className="cc-asking" data-slot="cc-asking">
    <span className="cc-needs-input-dot" aria-hidden="true" />
    <span className="cc-needs-input">{t("askingTag")}</span>
  </div>
);

/** 工具 ask_user 的卡片（W2：工具声明要等人作答，调用登记成 awaiting_approval，同「允许」卡片）。等作答、且是最早一张等回答的
 *  （approval-card.ts 的 floatingAsk）：电脑、手机都浮在输入框正上方答（B24，approval-sheet.tsx），这里只留「正在提问」；
 *  答完、取消了、或前面还有别的卡等回答时照旧在对话流里画。 */
export const AskUserCard: ToolCallMessagePartComponent = (props) => {
  const sessionId = useSessionId();
  if (useFloatingAskId(sessionId) === props.toolCallId) return <AskingTag />;
  const part = props as unknown as CardPart & { approval?: { id: string; failure?: string; sending?: boolean } };
  return <AskUserBody part={part} toolResult={props.result} sessionId={sessionId} status={false} />;
};
