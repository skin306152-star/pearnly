// 写入中停下等人的单（方案 14.10，工具 operator_choose）：同一轮停下的并成一张卡（服务端 `express_operator.feed._round`，
// input {task, company, docs: [{doc_id, ref, party, reason, reason_text, detail, result_unknown}]}；用户 12-16「问题一起冒出来」，12-17 定
// 「同一轮并卡、答完自动接着录」）。一张卡、一次交回：
//   - 要人选的（预检这几张，precheck 的 needed：对方、Express 框、选公司、菜单……）：同一题（同类、同对象、同一个框）只问一次；
//   - 结果不明的：每张一页「没有入账 / 已入账」→ 站点 resolve；
//   - 别的（没得选的失败）：列在卡上，随提交一起交回重试；整张卡都没有题时只有「重试」（被人在 Express 里打断的叫「继续」）。
// 提交 → resolve 结果不明的、task_answer_many 交回其余（空答案 = 重试），站点交回队列后出 user.custom_tool_result {answered: true}；
// 同一轮后到的单并进来时服务端换一张新卡、旧卡收成 {merged: true}（不画）。答过的收成一行，可展开看当时的单（只读）。
// 同一时刻还有已停止的单（input.stopped，12-23「同一时刻最多一张待答卡」）：并在同一张卡的后一段，次按钮【继续】只管那几张；点完哪个，
// 服务端都换一张只剩另一段的卡。

import { type ToolCallMessagePartComponent, useAuiState } from "@assistant-ui/react";
import { useEffect, useMemo, useRef, useState } from "react";
import { guide, op, steps } from "@/i18n";
import type { CardPart } from "@/lib/approval-card";
import { reportCaught } from "@/lib/caught";
import { enteredDocs } from "@/lib/operator-docs";
import { AskCard } from "./ask-card";
import { type AskItem, type AskQuestion, type AskResult, answeredLine, docAnswers, docItemQuestion, itemsOfNeeded, withConditions } from "./ask-shared";
import { CardLine } from "./card-frame";
import { type CardButton, OperatorCard, useCardAction, useSessionId } from "./operator-card";
import { resumeButtons, resumeQuestion, useCanAuthorize } from "./operator-resume";
import { cardPhase, type ChooseInput, docTitle, handedLabel, laterRound, operatorActions, reasonLine, reasonText, resultOf, RESULT_UNKNOWN, type RoundDoc, roundDocs, roundKey } from "./operator-shared";

const isUnknown = (doc: RoundDoc) => !!doc.result_unknown || doc.reason === RESULT_UNKNOWN;

/** 结果不明那一张的一页：问话是这张单，选项「没有入账 / 已入账」（同原来卡上那两个按钮）。 */
export function unknownQuestion(doc: RoundDoc): AskQuestion {
  return {
    question: [docTitle(doc, doc.doc_id), doc.reason_text || reasonText(RESULT_UNKNOWN)].filter(Boolean).join(" · "),
    header: op.entered,
    multiSelect: false,
    options: [{ label: op.notEntered }, { label: op.entered }],
    noOther: true,
    // 结果不明要人核对后才能接着录（同提问重做的写账题：必答、不出「跳过」）
    required: true,
  };
}

/** 卡上一行一张单：单号 · 对方，下面一行原因（产品那句，同单据页）。 */
const DocLines = ({ docs }: { docs: readonly RoundDoc[] }) => (
  <div className="cc-op-before-body">
    {docs.map((doc) => (
      <div key={doc.doc_id} className="cc-op-line" data-doc={doc.doc_id}>
        <span className="min-w-0 flex-1 wrap-break-word">
          {docTitle(doc, doc.doc_id)}
          <span className="block text-ink-3 text-caption" data-slot="cc-op-reason">
            {[reasonLine(doc), doc.stop ? op.stopAt(doc.stop.step, doc.stop.line) : ""].filter(Boolean).join(" · ")}
          </span>
          {doc.detail ? <span className="cc-op-detail" data-slot="cc-op-detail">{doc.detail}</span> : null}
        </span>
      </div>
    ))}
  </div>
);

/** 后一段：已停止的那几张（【继续】管的），小标题写为什么停下与几张，同继续卡的问话。 */
const StoppedLines = ({ stopped }: { stopped: NonNullable<ChooseInput["stopped"]> }) => (
  <div className="cc-op-before-body" data-slot="cc-op-stopped">
    <div className="cc-op-line">
      <span className="min-w-0 flex-1 wrap-break-word font-semibold">
        {[resumeQuestion(stopped), op.docCount(stopped.doc_ids?.length ?? 0)].join(" · ")}
        {stopped.detail ? <span className="cc-op-detail block font-normal" data-slot="cc-op-detail">{stopped.detail}</span> : null}
      </span>
    </div>
    {(stopped.docs ?? []).map((doc) => (
      <div key={doc.doc_id} className="cc-op-line" data-doc={doc.doc_id}>
        <span className="min-w-0 flex-1 wrap-break-word">{docTitle(doc, doc.doc_id)}</span>
      </div>
    ))}
  </div>
);

export const OperatorChooseCard: ToolCallMessagePartComponent = (props) => {
  const input = (props.args ?? {}) as unknown as ChooseInput;
  const part = props as unknown as CardPart;
  const phase = cardPhase(part);
  const asking = phase === "ask";
  const action = useCardAction(props.toolCallId);
  const session = useSessionId() ?? "";
  // 卡还开着时其中一张迟到的回执补上了单号：不再问它（编号没变，服务端换不了这张卡的内容）
  const entered = useAuiState((s) => (asking ? [...enteredDocs(s.thread.messages).keys()].join(",") : ""));
  const docs = useMemo(() => roundDocs(input).filter((doc) => !entered.split(",").includes(doc.doc_id)), [input, entered]);
  const docKey = [...docs.map((doc) => doc.doc_id), ...(input.stopped?.doc_ids ?? [])].join(",");
  const superseded = useAuiState((s) => asking && laterRound(s.thread.messages, props.toolCallId, String(input.task ?? ""), docKey.split(",")));
  const unknown = useMemo(() => docs.filter(isUnknown), [docs]);
  const others = useMemo(() => docs.filter((doc) => !isUnknown(doc)), [docs]);
  const [items, setItems] = useState<AskItem[] | null>(null);
  const [book, setBook] = useState<string | undefined>(undefined);  // 题是按哪本账套出的
  const [again, setAgain] = useState(0);  // 答的时候已经换了账套：重新出题
  const [sent, setSent] = useState<AskResult | null>(null);
  const othersKey = others.map((doc) => doc.doc_id).join(",");
  // 单号只给题目补字用：放进 ref，预检只随这几张单变（不随每次画出来的新数组再预检一遍）
  const refs = useRef(others);
  refs.current = others;
  useEffect(() => {
    if (!asking || !input.company || !othersKey) return;
    let alive = true;
    const refOf = (id: string) => refs.current.find((doc) => doc.doc_id === id)?.ref ?? "";
    void operatorActions.precheck(input.company, othersKey.split(","), "", String(input.task ?? "")).then(
      (reply) => { if (alive) { setBook(reply.book); setItems(itemsOfNeeded(reply.documents ?? [], refOf)); } },
      (caughtError: unknown) => { reportCaught(caughtError, "operator-choose"); if (alive) setItems([]); },
    );
    return () => {
      alive = false;
    };
  }, [asking, input.company, input.task, othersKey, again]);
  const single = docs.length === 1 ? docTitle(docs[0]!, docs[0]!.doc_id) : "";
  const questions = useMemo(
    () => [...withConditions(items ?? [], (items ?? []).map((item) => docItemQuestion(item, input.company, single, session))), ...unknown.map(unknownQuestion)],
    [items, input.company, single, session, unknown],
  );
  const covered = new Set((items ?? []).flatMap((item) => item.docs));
  const retried = others.filter((doc) => !covered.has(doc.doc_id));
  const canAuthorize = useCanAuthorize();
  const stopped = input.stopped;
  // 有后一段时前一段也写小标题「需要处理 · n 张」，一眼分得清哪个按钮管哪几张；只有一段时照旧
  const title = stopped ? [op.section.handle, op.docCount(docs.length)].join(" · ") : docs.length > 1 ? op.docCount(docs.length) : single;
  const resuming: CardButton[] = stopped ? resumeButtons({ task: String(input.task ?? ""), reason: stopped.reason }, canAuthorize, action, false) : [];

  if (resultOf<{ merged: boolean }>(props.result)?.merged || superseded || !docs.length) return null;  // 同一轮后到的单并进了新卡 / 重交后又停下出了新一轮：这张不画
  if (!asking) {
    // 答过 / 失效 / 已取消：一行（答过写所选，没有本页的所选时写点的那个按钮：这张卡的「继续」，或新卡上的「写入」），展开看这几张单
    const answer = phase === "answered" ? (sent ? answeredLine(sent) : "") || handedLabel(props.result)
      : phase === "expired" ? guide.expired : phase === "cancelled" ? steps.cancelled : "";
    return (
      <CardLine slot="cc-op-choose" phase={phase === "answered" ? "answered" : "cancelled"} title={title} answer={answer}
        detail={<DocLines docs={docs} />} />
    );
  }

  const handBack = async (answers: Record<string, Array<{ kind: string; subject: string; value: string; label: string }>>) => {
    if (!others.length) return false;
    const all = Object.fromEntries(others.map((doc) => [doc.doc_id, answers[doc.doc_id] ?? []]));
    const reply = others.length === 1 ? await operatorActions.answer(input.task, others[0]!.doc_id, all, book)
      : await operatorActions.answerMany(input.task, all, book);
    if (reply?.changed) setAgain((n) => n + 1);
    return !!reply?.changed;
  };

  if (questions.length) {
    const submit = (result: AskResult) =>
      void action.run(async () => {
        const count = items?.length ?? 0;
        if (await handBack(docAnswers(items ?? [], questions.slice(0, count), result))) return false;  // 换了账套：一条没收，重新出题
        for (const [i, doc] of unknown.entries()) {
          const picked = result.answers[count + i]?.labels[0];
          if (picked) await operatorActions.resolve(input.company, doc.doc_id, picked === op.entered);
        }
        await operatorActions.settle(input.task);
        setSent(result);
        return true;
      });
    return (
      <AskCard key={book ?? ""} questions={questions} preselect={false} phase={sent ? "answered" : phase} result={sent} busy={action.busy}
        failure={action.failure} onSubmit={submit} keep={{ card: `tool:${roundKey(props.toolCallId)}${book ? `:${book}` : ""}`, version: 0 }}
        extra={retried.length || stopped ? <>{retried.length ? <DocLines docs={retried} /> : null}{stopped ? <StoppedLines stopped={stopped} /> : null}</> : undefined}
        aside={resuming} />
    );
  }

  // 还在预检（items 为空且还没回）：先列单，不给按钮
  const loading = !!others.length && items === null;
  // 卡上还有已停止的单时，【继续】是那几张的（后一段）：这里写「重试」，不出两个同名的按钮
  const interrupted = !stopped && others.length > 0 && others.every((doc) => doc.reason === "interrupted");
  const buttons: CardButton[] = loading ? [] : [{
    // 被人在 Express 里打断（CC 桌面版 1.12.23）：这张已按放弃收拾，「继续」= 交回接着录（先读账套、不重复）；停止用对话里的停止
    slot: "cc-op-retry", label: interrupted ? op.resume : op.retry, primary: true,
    onClick: () => void action.run(async () => { await handBack({}); await operatorActions.settle(input.task); }),
  }];
  return (
    <OperatorCard part={part} slot="cc-op-choose" question={title} answer={buttons[0]?.label ?? op.retry}
      body={stopped ? <><DocLines docs={docs} /><StoppedLines stopped={stopped} /></> : <DocLines docs={docs} />}
      buttons={[...resuming, ...buttons]} busy={action.busy} failure={action.failure} />
  );
};
