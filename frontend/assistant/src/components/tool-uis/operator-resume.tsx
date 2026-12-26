// 继续（方案 14.10，工具 operator_resume，input {task, company, reason, doc_id, ref, party, doc_ids}）：任务因整批停（登录、选公司、授权……）
// 或停止（reason = stopped）停下时一张。样子同「允许」卡片（operator-card.tsx）：问话是停下的原因（代码 → 文案；卡住的那张写在后面），
// 底部靠右〔设置〕（要设置 Express 登录、且本页就在能设置的电脑上）与〔继续〕。继续照旧调站点 task_resume，本页先定下卡片；
// 交回后出 user.custom_tool_result {resumed: true}。

import { type ToolCallMessagePartComponent, useAuiState } from "@assistant-ui/react";
import { useEffect, useState } from "react";
import { op } from "@/i18n";
import type { CardPart } from "@/lib/approval-card";
import { desktop, OPERATOR } from "@/lib/desktop";
import { type CardButton, OperatorCard, useCardAction } from "./operator-card";
import { authorizeHere, cardPhase, docTitle, handedLabel, laterRound, LOGIN_REASONS, operatorActions, reasonNext, reasonText, resultOf, type ResumeInput } from "./operator-shared";

/** 本页在支持实操的 CC 桌面版窗口里（能就地设置 Express 登录）。 */
export function useCanAuthorize(): boolean {
  const [can, setCan] = useState(false);
  useEffect(() => {
    let alive = true;
    void desktop()
      .then(async (found) => !!found && !!(await found.state()).features?.includes(OPERATOR))
      .then((ok) => alive && setCan(ok), () => undefined);
    return () => {
      alive = false;
    };
  }, []);
  return can;
}

/** 问话：停下的原因（停止写「已停止」）与账本里留下的单号，卡住的那张写在后面。 */
export function resumeQuestion(input: Pick<ResumeInput, "reason" | "next" | "docnum" | "doc_id" | "ref" | "party">): string {
  const reason = input.reason === "stopped" ? op.stopped : reasonText(input.reason);
  const doc = input.reason === "stopped" ? "" : docTitle(input, "");
  return [reason, input.docnum, doc, reasonNext(input.next ?? input.reason)].filter(Boolean).join(" · ");
}

/** 〔设置〕（要设置 Express 登录、且本页能设置）与〔继续〕：继续卡、补问卡的后一段（operator-choose.tsx）同一份。 */
export function resumeButtons(input: Pick<ResumeInput, "task" | "reason">, canAuthorize: boolean, action: Pick<ReturnType<typeof useCardAction>, "run">, primary: boolean): CardButton[] {
  const buttons: CardButton[] = [];
  if (LOGIN_REASONS.has(input.reason) && canAuthorize) {
    buttons.push({ slot: "cc-op-authorize", label: op.setUp, onClick: () => void action.run(authorizeHere, false) });
  }
  buttons.push({ slot: "cc-op-resume", label: op.resume, primary, onClick: () => void action.run(() => operatorActions.resume(input.task)) });
  return buttons;
}

export const OperatorResumeCard: ToolCallMessagePartComponent = (props) => {
  const input = (props.args ?? {}) as unknown as ResumeInput;
  const part = props as unknown as CardPart;
  const action = useCardAction(props.toolCallId);
  const canAuthorize = useCanAuthorize();
  const docIds = input.doc_ids ?? [];
  const superseded = useAuiState((s) => cardPhase(part) === "ask" && laterRound(s.thread.messages, props.toolCallId, String(input.task ?? ""), docIds));
  if (resultOf<{ merged: boolean }>(props.result)?.merged || superseded) return null;  // 并进了补问卡（12-23）/ 后面出了新的一张：这张不画
  const buttons = resumeButtons(input, canAuthorize, action, true);
  return (
    <OperatorCard
      part={part}
      slot="cc-op-resume"
      question={resumeQuestion(input)}
      answer={handedLabel(props.result)}
      body={
        input.detail ? (
          <div className="cc-op-before-body">
            <span className="cc-op-detail" data-slot="cc-op-detail">{input.detail}</span>
          </div>
        ) : undefined
      }
      buttons={buttons}
      busy={action.busy}
      failure={action.failure}
    />
  );
};
