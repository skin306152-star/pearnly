// 写入计划（工具 pearnly_write_plan，共用层 assistant/write_plan.py）：平常是步骤组里的一行；这次有跳过的单时单独一张，
// 逐张列出跳过的单（单号 · 对方、日期 · 金额、原因），不靠 CC 复述（12-04 真机：跳过 11 张，CC 只说「其余 11 张已跳过」）。
// 原因句由服务端按本轮语言给（reason_text，共用原因表 guide.reasons）；没有时按码出已有的字。先列 ROWS_SHOWN 张，其余点「显示更多」。

import type { ToolCallMessagePartComponent } from "@assistant-ui/react";
import { type FC, useState } from "react";
import { Button } from "@/components/ui/button";
import { Marquee } from "@/components/ui/marquee";
import { co, op } from "@/i18n";
import { formatAmount } from "@/lib/companies";
import { docTitle, goneLabel, reasonText, resultOf } from "./operator-shared";
import { StepRow } from "./steps";

export const WRITE_PLAN = "pearnly_write_plan";
/** 先列几张（其余收进「显示更多」）。 */
export const SKIPPED_ROWS = 5;

export type SkippedDoc = {
  doc_id: string; reason?: string; reason_text?: string; ref?: string; party?: string; date?: string; total?: number | string;
  state?: string; docnum?: string;
};

/** 写入计划跳过原因：代录列出过、已不在待录清单里（服务端 write_plan.SKIP_LEFT，带 state / docnum）。 */
const GONE = "no_longer_waiting";

/** 计划结果里跳过的单与总张数（读不出回空）。取值走代录卡片共用的 ``resultOf``：对话里的工具结果是 ``{text, isError}``
 *  （JSON 在 text 里；12-04 真机：这里另写一套只认字串 / 对象，一张都读不出、卡不出），也认 JSON 字串。 */
export function skippedOf(result: unknown): { docs: SkippedDoc[]; count: number } {
  const found = resultOf<{ skipped: unknown; skipped_count: unknown }>(result);
  if (!found || typeof found !== "object") return { docs: [], count: 0 };
  const raw = (found as { skipped?: unknown }).skipped;
  const docs = Array.isArray(raw)
    ? raw.filter((d): d is SkippedDoc => !!d && typeof d === "object" && typeof (d as SkippedDoc).doc_id === "string")
    : [];
  const count = Number((found as { skipped_count?: unknown }).skipped_count);
  return { docs, count: Number.isFinite(count) && count > docs.length ? count : docs.length };
}

/** 这一步要不要单独成卡（不收进步骤组）：写入计划、这次有跳过的单。 */
export function writePlanCard(part: { toolName?: string; result?: unknown }): boolean {
  return part.toolName === WRITE_PLAN && skippedOf(part.result).count > 0;
}

/** 一张跳过的单在卡上的样子：标题（单号 · 对方，没有时不露内部编号）、日期 · 金额、原因。 */
export function skippedLine(doc: SkippedDoc): { title: string; detail: string; reason: string } {
  const total = doc.total === undefined || doc.total === "" ? "" : formatAmount(doc.total);
  return {
    title: docTitle(doc, doc.doc_id),
    detail: [doc.date ?? "", total].filter(Boolean).join(" · "),
    // 列出过、已不在待录清单里的：按它此刻的样子说（已入账带 Express 单号 / 等待 / 失败……，同代录资料步骤的 goneLabel）
    reason: (doc.reason_text ?? "").trim() || (doc.reason === GONE ? goneLabel(doc) : reasonText(doc.reason)),
  };
}

export const WritePlanStep: ToolCallMessagePartComponent = (props) => {
  const { docs, count } = skippedOf(props.result);
  if (!count) return <StepRow {...props} />;
  return (
    <div className="flex flex-col gap-(--cc-space-8)">
      <StepRow {...props} />
      <SkippedList docs={docs} count={count} />
    </div>
  );
};

const SkippedList: FC<{ docs: SkippedDoc[]; count: number }> = ({ docs, count }) => {
  const [all, setAll] = useState(false);
  const shown = all ? docs : docs.slice(0, SKIPPED_ROWS);
  return (
    <div className="cc-op-group" data-slot="cc-plan-skipped">
      <div className="cc-op-group-head">
        <Marquee className="min-w-0 flex-1 truncate">{op.doc.skipped}</Marquee>
        <span className="cc-op-count">{count}</span>
      </div>
      {shown.map((doc) => {
        const line = skippedLine(doc);
        return (
          <div key={doc.doc_id} className="cc-op-doc" data-slot="cc-plan-skipped-doc">
            <span className="cc-op-doc-handle">
              <Marquee className="min-w-0 flex-1 truncate">{line.title}</Marquee>
              {line.detail && <span className="cc-op-count">{line.detail}</span>}
            </span>
            <span className="text-caption text-ink-3" data-slot="cc-plan-skipped-reason">{line.reason}</span>
          </div>
        );
      })}
      {!all && docs.length > SKIPPED_ROWS && (
        <Button type="button" variant="link" className="self-start" data-slot="cc-plan-skipped-more" onClick={() => setAll(true)}>
          {co.showMore}
        </Button>
      )}
    </div>
  );
};
