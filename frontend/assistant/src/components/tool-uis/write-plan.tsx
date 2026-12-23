// 写入计划（工具 pearnly_write_plan，共用层 assistant/write_plan.py）：平常是步骤组里的一行；这次有跳过的单时单独一张，
// 逐张列出跳过的单（单号 · 对方、日期 · 金额、原因），不靠 CC 复述（12-04 真机：跳过 11 张，CC 只说「其余 11 张已跳过」）。
// 原因句由服务端按本轮语言给（reason_text，共用原因表 guide.reasons）；没有时按码出已有的字。先列 ROWS_SHOWN 张，其余点「显示更多」。
// 照预选写的项（proposed：预选、没人点，同意计划就照它写）也单独成卡逐项列出：题目、预选值、依据（服务端按本轮语言给，12-04 ②）。
// 这次要写的单（writing）也逐张列出（单号 · 对方、日期 · 金额）：12-14 J，计划带上公司里挂着的 6 张旧单、CC 只说「共 7 张」，
// 用户看不出要写哪几张。总张数按 count（服务端只回前若干张时也报实数）。

import { type ToolCallMessagePartComponent, useAuiState } from "@assistant-ui/react";
import { type FC, useState } from "react";
import { Button } from "@/components/ui/button";
import { Marquee } from "@/components/ui/marquee";
import { co, guide, op, t } from "@/i18n";
import { formatAmount } from "@/lib/companies";
import { enteredDocs } from "@/lib/operator-docs";
import { docTitle, goneLabel, reasonText, resultOf } from "./operator-shared";
import { StepRow } from "./steps";

export const WRITE_PLAN = "pearnly_write_plan";
/** 先列几张（其余收进「显示更多」）。 */
export const SKIPPED_ROWS = 5;

export type SkippedDoc = {
  doc_id: string; reason?: string; reason_text?: string; ref?: string; party?: string; date?: string; total?: number | string;
  state?: string; docnum?: string; result_unknown?: boolean;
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

/** 计划结果里这次要写的单与总张数（读不出回空）。 */
export function writingOf(result: unknown): { docs: SkippedDoc[]; count: number } {
  const found = resultOf<{ writing: unknown; count: unknown }>(result);
  if (!found || typeof found !== "object") return { docs: [], count: 0 };
  const raw = (found as { writing?: unknown }).writing;
  const docs = Array.isArray(raw)
    ? raw.filter((d): d is SkippedDoc => !!d && typeof d === "object" && typeof (d as SkippedDoc).doc_id === "string")
    : [];
  const count = Number((found as { count?: unknown }).count);
  return { docs, count: Number.isFinite(count) && count > docs.length ? count : docs.length };
}

export type ProposedItem = { key: string; title?: string; value: string; label?: string; why?: string };

/** 计划结果里照预选写的项（读不出回空）。 */
export function proposedOf(result: unknown): ProposedItem[] {
  const found = resultOf<{ proposed: unknown }>(result);
  const raw = found && typeof found === "object" ? (found as { proposed?: unknown }).proposed : undefined;
  return Array.isArray(raw)
    ? raw.filter((row): row is ProposedItem => !!row && typeof row === "object" && typeof (row as ProposedItem).key === "string"
        && typeof (row as ProposedItem).value === "string")
    : [];
}

/** 这一步要不要单独成卡（不收进步骤组）：写入计划、这次有要写的单、跳过的单或照预选写的项。 */
export function writePlanCard(part: { toolName?: string; result?: unknown }): boolean {
  return part.toolName === WRITE_PLAN
    && (writingOf(part.result).count > 0 || skippedOf(part.result).count > 0 || proposedOf(part.result).length > 0);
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

/** 建计划时没录成、之后录成了的单：按代录单据步骤此刻的样子说（已录入带单号），不停在当时的「失败」。 */
export function latestGone(docs: SkippedDoc[], entered: ReadonlyMap<string, string>): SkippedDoc[] {
  return docs.map((doc) => (doc.reason === GONE && entered.has(doc.doc_id)
    ? { ...doc, state: "saved", docnum: entered.get(doc.doc_id) ?? "", reason_text: "", result_unknown: false } : doc));
}

export const WritePlanStep: ToolCallMessagePartComponent = (props) => {
  const { docs: planned, count } = skippedOf(props.result);
  const gone = planned.some((doc) => doc.reason === GONE);
  const entered = useAuiState((s) => (gone ? JSON.stringify([...enteredDocs(s.thread.messages)]) : ""));
  const docs = entered ? latestGone(planned, new Map(JSON.parse(entered) as [string, string][])) : planned;
  const writing = writingOf(props.result);
  const proposed = proposedOf(props.result);
  if (!count && !proposed.length && !writing.count) return <StepRow {...props} />;
  return (
    <div className="flex flex-col gap-(--cc-space-8)">
      <StepRow {...props} />
      {writing.count > 0 && <DocList slot="cc-plan-writing" title={t("recordNow")} docs={writing.docs} count={writing.count} />}
      {proposed.length > 0 && <ProposedList items={proposed} />}
      {count > 0 && <DocList slot="cc-plan-skipped" title={op.doc.skipped} docs={docs} count={count} reasons />}
    </div>
  );
};

/** 照预选写的项：每项一行（题目 · 预选值），下面一行依据；同跳过清单的版式。 */
const ProposedList: FC<{ items: ProposedItem[] }> = ({ items }) => (
  <div className="cc-op-group" data-slot="cc-plan-proposed">
    <div className="cc-op-group-head">
      <Marquee className="min-w-0 flex-1 truncate">{guide.recommended}</Marquee>
      <span className="cc-op-count">{items.length}</span>
    </div>
    {items.map((item) => (
      <div key={item.key} className="cc-op-doc" data-slot="cc-plan-proposed-item">
        <span className="cc-op-doc-handle">
          <Marquee className="min-w-0 flex-1 truncate">{item.title || item.key}</Marquee>
          <span className="cc-op-count">{item.label || item.value}</span>
        </span>
        {item.why && <span className="text-caption text-ink-3" data-slot="cc-plan-proposed-why">{item.why}</span>}
      </div>
    ))}
  </div>
);

/** 一组单（这次要写的 / 跳过的）：每张一行（单号 · 对方，日期 · 金额），跳过的下面一行原因；先列几张，其余「显示更多」。 */
const DocList: FC<{ slot: string; title: string; docs: SkippedDoc[]; count: number; reasons?: boolean }> = ({
  slot, title, docs, count, reasons,
}) => {
  const [all, setAll] = useState(false);
  const shown = all ? docs : docs.slice(0, SKIPPED_ROWS);
  return (
    <div className="cc-op-group" data-slot={slot}>
      <div className="cc-op-group-head">
        <Marquee className="min-w-0 flex-1 truncate">{title}</Marquee>
        <span className="cc-op-count">{count}</span>
      </div>
      {shown.map((doc) => {
        const line = skippedLine(doc);
        return (
          <div key={doc.doc_id} className="cc-op-doc" data-slot={`${slot}-doc`}>
            <span className="cc-op-doc-handle">
              <Marquee className="min-w-0 flex-1 truncate">{line.title}</Marquee>
              {line.detail && <span className="cc-op-count">{line.detail}</span>}
            </span>
            {reasons && <span className="text-caption text-ink-3" data-slot={`${slot}-reason`}>{line.reason}</span>}
          </div>
        );
      })}
      {!all && docs.length > SKIPPED_ROWS && (
        <Button type="button" variant="link" className="self-start" data-slot={`${slot}-more`} onClick={() => setAll(true)}>
          {co.showMore}
        </Button>
      )}
    </div>
  );
};
