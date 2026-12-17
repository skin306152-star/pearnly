// 对话里的卡片骨架（一套，所有卡共用；用户 11-16「同一套，不许两套」）：照线上已在用的允许卡 / 代录卡（steps.tsx 的 AskStep、
// operator-card.tsx 的 OperatorCard）——
//   头：.cc-ask-q 灰底一行——允许式（删除 / 结束 / 立即运行这类）写问句（服务端 consent_title），其余写业务名或代录的「写入 公司 · 账套 · 电脑」；
//   问句下面一行浅色事实（.cc-ask-note，服务端给，没有不出）；
//   体：内容；
//   脚：.cc-ask-foot 里出错一行（Alert）+ 靠右一组卡片按钮（Button size="xs"：次按钮 variant="secondary" 在左、主按钮默认样式在右）。
// 按钮文字的规则：次按钮 = 取消 / 跳过 / 拒绝，主按钮 = 下一步 / 提交 / 写入 / 允许；一张卡最多一个主按钮。
// 提问（问卷版式，ask-card.tsx 的 AskCard）是同一族：头是题目栏 + 翻页，脚是同样两档卡片按钮靠右。新卡只能用这两个，不自造。

import { type FC, type ReactNode, useEffect, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { ChevronDownIcon, ChevronRightIcon } from "lucide-react";

/** ``pending``：点了这个按钮、卡片还在等回包时，脚上一行转圈 + 这句（写入的「录入中」，12-15：点「写入」后十来秒卡上没动静） */
export type FrameButton = { slot: string; label: string; primary?: boolean; disabled?: boolean; pending?: string; onClick: () => void };

/** 脚上等回包那一行的字：卡片在忙、且忙是点了带 ``pending`` 的那个按钮起的才出；别的（拒绝、改格、轮询）不出。 */
export const pendingText = (buttons: readonly FrameButton[], pressed: string | null, busy?: boolean): string | undefined =>
  busy && pressed ? buttons.find((b) => b.slot === pressed)?.pending : undefined;

/** 卡片脚：出错一行 + 靠右按钮（次在左、主在右；按给的顺序画，主按钮放最后）。 */
export const CardFoot: FC<{ buttons: readonly FrameButton[]; failure?: string; busy?: boolean }> = ({ buttons, failure, busy }) => {
  const [pressed, setPressed] = useState<string | null>(null);
  useEffect(() => {
    if (!busy) setPressed(null);
  }, [busy]);
  if (!buttons.length && !failure) return null;
  const ordered = [...buttons.filter((b) => !b.primary), ...buttons.filter((b) => b.primary)];
  const pending = pendingText(buttons, pressed, busy);
  return (
    <div className="cc-ask-foot" data-slot="cc-card-foot">
      {pending ? (
        <div className="cc-op-line" data-slot="cc-card-pending">
          <Spinner />
          <span className="min-w-0 flex-1">{pending}</span>
        </div>
      ) : null}
      {failure ? (
        <Alert variant="destructive" data-slot="cc-ask-failure">
          <AlertDescription className="line-clamp-(--cc-alert-lines)">{failure}</AlertDescription>
        </Alert>
      ) : null}
      {ordered.length > 0 && (
        <div className="cc-card-actions">
          {ordered.map((button) => (
            <Button key={button.slot} type="button" size="xs" variant={button.primary ? "default" : "secondary"} data-slot={button.slot}
              disabled={busy || button.disabled} onClick={() => {
                setPressed(button.slot);
                button.onClick();
              }}>
              {button.label}
            </Button>
          ))}
        </div>
      )}
    </div>
  );
};

/** 卡片：头 + 体 + 脚。slot / attrs 给流程脚本认。 */
export const CardFrame: FC<{
  title: ReactNode;
  /** 标题栏下面一行浅色事实（同允许卡的 note），没有不出 */
  note?: string;
  children?: ReactNode;
  buttons?: readonly FrameButton[];
  failure?: string;
  busy?: boolean;
  slot?: string;
  attrs?: Record<string, string | undefined>;
  phase?: string;
}> = ({ title, note, children, buttons = [], failure, busy, slot, attrs, phase = "ask" }) => (
  <div className="cc-steps-card" data-slot={slot} {...attrs}>
    <div className="aui-step cc-ask" data-phase={phase}>
      <div className="cc-ask-q" data-slot="cc-card-head">{title}</div>
      {note ? <p className="cc-ask-note" data-slot="cc-card-note">{note}</p> : null}
      {children}
      <CardFoot buttons={buttons} failure={failure} busy={busy} />
    </div>
  </div>
);

/** 一行态（已答 / 已取消 / 已失效）：头一行 + 下面一行淡色状态，同允许卡点完之后的样子（steps.tsx AskStep 的 answered / cancelled）。
 *  ``detail``：当时的内容（答案、单号…），收在头一行右端的展开钮里，展开只读、不带任何按钮（12-17 用户定：答过的卡收成一行、
 *  可展开看当时的答案、不可再改；照 Claude Code 已完成的步骤一行、点开看详情）。 */
export const CardLine: FC<{ title: ReactNode; answer: ReactNode; phase: "answered" | "cancelled"; slot?: string;
  attrs?: Record<string, string | undefined>; detail?: ReactNode }> = ({ title, answer, phase, slot, attrs, detail }) => {
  const [open, setOpen] = useState(false);
  const head = (
    <>
      <div className="cc-ask-q" data-slot="cc-card-head" data-settled={detail ? "" : undefined}>
        <span className="min-w-0 flex-1">{title}</span>
        {detail ? (
          <CollapsibleTrigger asChild>
            <Button type="button" variant="ghost" size="icon-sm" aria-expanded={open} aria-label={typeof title === "string" ? title : undefined}
              data-slot="cc-card-detail-toggle">
              {open ? <ChevronDownIcon /> : <ChevronRightIcon />}
            </Button>
          </CollapsibleTrigger>
        ) : null}
      </div>
      <div data-slot="cc-ask-answer" className="cc-ask-answer">{answer}</div>
    </>
  );
  return (
    <div className="cc-steps-card" data-slot={slot} data-settled="" {...attrs}>
      {detail ? (
        <Collapsible open={open} onOpenChange={setOpen} className="aui-step cc-ask" data-phase={phase}>
          {head}
          <CollapsibleContent data-slot="cc-card-detail" className="cc-op-before-body">{detail}</CollapsibleContent>
        </Collapsible>
      ) : (
        <div className="aui-step cc-ask" data-phase={phase}>{head}</div>
      )}
    </div>
  );
};

/** 提问（问卷版式）的外框：同提问卡（ask-card.tsx 的 framed）。head：代录时卡头（写入 公司 · 账套 · 电脑）一行与下面几行，同一张卡里题目接在后面。 */
export const QuestionFrame: FC<{ head?: ReactNode; headBody?: ReactNode; children: ReactNode; slot?: string; attrs?: Record<string, string | undefined> }> = ({
  head, headBody, children, slot, attrs,
}) => (
  <div className="cc-steps-card cc-ui-questionnaire-card" data-slot={slot} {...attrs}>
    {head ? (
      <div className="aui-step cc-ask" data-phase="ask">
        <div className="cc-ask-q" data-slot="cc-card-head">{head}</div>
        {headBody}
      </div>
    ) : null}
    {children}
  </div>
);
