// 引导卡的复核与结果（引导式分支 3 前端 F3 + N2 / N1b / N5；A2 线 G2）。两种来源同一套外观：
//   表单（收款这类，review(ctx, draft)）：lines 一行一项（标签左、值右），tables 一组一张（名字 + 金额），合计；带 step 的行可点「编辑」回那一步；
//   单据（采购 / 销售，documents 源）：每张一块票面（单号 · 对方 · 合计 + 标记），展开是表头八格与明细，能改的格就地改（失焦提交），
//        算出来的格只读（行上 editable 定，没带按 review.EDITABLE）；写不进账本的格（blocking）标红、这一张这次不写；
//        先填票面（review.fill：手工新建、修改单据）时主按钮是「确定」，确定后出判定卡、再回复核写入；
//   确定：consent=confirm 是「写入」（输入框上方那一枚已上线的词），consent=allow（N5，删除 / 结束类）是「拒绝 / 允许」，没有始终允许；
//   结果：表单一行（状态 · 单号 / 原因），带文件的可下载（N2），带追问的就地答（N1b）；单据每张一行（已入账带单号 / 进行中 / 已跳过 / 未完成）。
// 卡上的字：标签与说明由服务端翻好；状态与格名沿用已上线的词。只用标准组件与令牌。

import { ChevronDownIcon, ChevronRightIcon, DownloadIcon, PlusIcon, Trash2Icon } from "lucide-react";
import { type FC, type ReactNode, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "@/components/ui/item";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { Spinner } from "@/components/ui/spinner";
import { ask, co, guide, op, run as runWords, t } from "@/i18n";
import { businessName } from "@/lib/business";
import type { GuideAct } from "@/lib/guide-act";
import { fileUrl } from "@/lib/managed-agents/api";
import { readingText } from "@/lib/managed-agents/progress";
import {
  canEdit, cancelGuide, cellValue, confirmGuide, type DocChoice, type DocMark, type DocRow, editGuide, followGuide, type GuideDocResult, type GuideDocReview,
  type GuideResult, type GuideReview as FormReviewData, type GuideReviewTable, type GuideTableRow, type GuideUploads, type GuideView, HEAD_FIELDS, isDocResult, isDocReview,
  LINE_FIELDS, refusedText, reopenGuide, retryInsteadOfWrite, subsAnswered, viewGuide,
} from "@/lib/guide-run";
import { cn } from "@/lib/utils";
import { ChangeList } from "./approval-bar";
import { CardFrame, CardLine, type FrameButton } from "./card-frame";
import { operatorTitle } from "./guide-operator";
import { ConnectButton } from "@/components/connect-button";
import { codeText, isInternalId } from "./operator-words";
import { usePendingCell } from "./guide-drafts";
import { SubQuestionsField } from "./guide-inputs";

/** 卡外框上给流程脚本认的属性（同运行卡）。 */
export const runAttrs = (view: GuideView) => ({ "data-run": view.run, "data-status": view.status, "data-business": view.business });

type Act = GuideAct;
type Props = { view: GuideView; sessionId: string | null; busy: boolean; failure: string; act: Act;
  /** 卡片还在过一会儿再取（复核里等电脑读账套那一行转圈；取的次数用完就不转，原因句照旧） */ polling?: boolean };

/** 脚上的按钮（卡片骨架 card-frame.tsx）：次按钮照线上允许卡叫「拒绝」（灰底，在主按钮左边；= 取消这次引导），主按钮确定是「写入」、
 *  允许卡式确定（N5）是「允许」（主会话 11-16 定）。 */
/** 单据复核卡上的复核指纹 */
const docSeen = (now: GuideView): string | undefined => (now.review && isDocReview(now.review) ? now.review.seen : undefined);

function decideButtons({ view, act }: Props, ready: boolean, seen?: string, label?: string): FrameButton[] {
  // 发的时候拿卡上那一版（排在刚失焦的改格后面时，版本与复核指纹都是改完的；lib/guide-act.ts）
  const confirm = () => act((now) => confirmGuide(now.run, now.version, seen === undefined ? undefined : docSeen(now) ?? seen));
  const cancel = () => act((now) => cancelGuide(now.run, true));   // 卡上点「拒绝」：这几张这次不入账（可在结束的卡上撤回）
  const allow = view.consent === "allow";
  if (retryInsteadOfWrite(view)) {
    // 有单在等电脑 / 读账套而此刻一张都写不了：不留一个灰着的「写入」，给「重试」马上再取（卡片本来也会隔一会儿自己再取）
    const retry = () => act((now) => viewGuide(now.run));
    return [
      { slot: "cc-guide-cancel", label: t("deny"), onClick: cancel },
      { slot: "cc-guide-retry", label: t("retry"), primary: true, onClick: retry },
    ];
  }
  return [
    { slot: "cc-guide-cancel", label: t("deny"), onClick: cancel },
    // 写入 / 允许（都是开始写）点下后脚上出「录入中」+ 转圈；「确定」（填好表单 / 定完各步）不是写，不出
    { slot: "cc-guide-confirm", label: label ?? (allow ? t("allow") : t("recordNow")), primary: true, disabled: !ready, onClick: confirm,
      pending: label ? undefined : op.doc.entering },
  ];
}

/** 复核里能回到某一步的一行：整行是按钮（同「已定 n 项」那一行的写法：ghost 小按钮通栏），右边一个箭头。 */
const StepRow: FC<{ label: string; value?: string; step?: string; busy: boolean; onBack: (step: string) => void; strong?: boolean }> = ({
  label, value, step, busy, onBack, strong,
}) => {
  const body = (
    <>
      <span className={strong ? "min-w-0 flex-1 text-start" : "min-w-0 flex-1 text-start text-(--cc-ink-3)"}>{label}</span>
      {value ? <span className="text-end">{value}</span> : null}
    </>
  );
  if (!step) {
    return <div className="cc-op-line" data-slot="cc-guide-line">{body}</div>;
  }
  return (
    <Button type="button" variant="ghost" size="sm" className="w-full justify-start" data-slot="cc-guide-back" data-step={step} disabled={busy}
      aria-label={`${t("edit")} ${label}`} onClick={() => onBack(step)}>
      {body}
      <ChevronRightIcon />
    </Button>
  );
};

// ── 表单复核里逐行可改的表（P3 预扣税待确认行，11-16）：每行一块（名称 · 说明 · 金额 + 问题句），下面按 columns 一格一行；
//    editable 里的格就地改（选项用原生下拉、其余一格输入，失焦 / 回车 / 选中即交 guide_edit），其余只读；被拒时在那一格下显示译文。──

const TableCell: FC<{
  row: GuideTableRow; column: { key: string; label: string }; disabled: boolean; refused: string;
  onCommit: (field: string, value: string) => void;
}> = ({ row, column, disabled, refused, onCommit }) => {
  const shown = row.cells?.[column.key] ?? "";
  const edit = row.editable?.[column.key];
  const [draft, setDraft] = useState<string | null>(null);
  const send = (value: string) => {
    forget();
    if (value !== shown) onCommit(column.key, value);
    setDraft(null);
  };
  const forget = usePendingCell(`${row.code}:${column.key}`, draft, shown, send);
  const commit = send;
  let body;
  if (!edit) {
    body = <span data-slot="cc-guide-cell" data-field={column.key} data-readonly>{shown}</span>;
  } else if (edit.input === "choice") {
    body = (
      <NativeSelect data-slot="cc-guide-cell" data-field={column.key} aria-label={column.label} value={shown} disabled={disabled}
        onChange={(event) => commit(event.currentTarget.value)}>
        {(edit.options ?? []).map((option) => <NativeSelectOption key={option.code} value={option.code}>{option.name}</NativeSelectOption>)}
      </NativeSelect>
    );
  } else {
    body = (
      <Input data-slot="cc-guide-cell" data-field={column.key} aria-label={column.label} value={draft ?? shown} disabled={disabled}
        type={edit.input === "date" ? "date" : "text"} inputMode={edit.input === "number" ? "decimal" : undefined} aria-invalid={!!refused || undefined}
        className={edit.input === "number" ? "cc-guide-amount w-(--cc-guide-amount-w) shrink-0" : undefined}
        onChange={(event) => setDraft(event.currentTarget.value)} onBlur={() => draft !== null && commit(draft)}
        onKeyDown={(event) => { if (event.key === "Enter" && draft !== null) { event.preventDefault(); commit(draft); } }} />
    );
  }
  return (
    <Item size="sm" data-field={column.key}>
      <ItemContent>
        <ItemDescription>{column.label}</ItemDescription>
        {refused ? <ItemDescription data-slot="cc-guide-cell-refused">{refused}</ItemDescription> : null}
      </ItemContent>
      <ItemActions>{body}</ItemActions>
    </Item>
  );
};

const EditableTable: FC<Props & { table: GuideReviewTable }> = ({ view, busy, act, table }) => {
  const [last, setLast] = useState<{ code: string; field: string } | null>(null);
  const columns = table.columns ?? [];
  const edit = (code: string, field: string, value: string) => {
    setLast({ code, field });
    act((now) => editGuide(now.run, code, field, value, now.version), { quiet: true });
  };
  return (
    <ItemGroup data-key={table.key} data-slot="cc-guide-table">
      <Item size="sm"><ItemContent><ItemTitle>{table.label}</ItemTitle></ItemContent></Item>
      {table.rows.map((row) => (
        <Collapsible key={row.code} defaultOpen={(row.issues ?? []).length > 0} data-slot="cc-guide-table-row" data-code={row.code}>
          <CollapsibleTrigger className="cc-guide-doc-head" data-slot="cc-guide-doc-head">
              <ChevronRightIcon />
              <span className="flex min-w-0 flex-1 flex-col items-start gap-(--cc-space-4)">
                <span className="wrap-break-word text-start">{[row.name || codeText(row.code), row.note].filter(Boolean).join(" · ")}</span>
                <span className="flex w-full flex-wrap items-center gap-(--cc-space-6)">
                  {(row.issues ?? []).length > 0 && <Badge variant="destructive">{row.issues!.length}</Badge>}
                  {row.amount ? <span className="ms-auto tabular-nums">{row.amount}</span> : null}
                </span>
              </span>
          </CollapsibleTrigger>
          <CollapsibleContent>
            {(row.issues ?? []).map((issue) => <p key={issue} className="cc-askq-desc" data-slot="cc-guide-issue">{issue}</p>)}
            {columns.map((column) => (
              <TableCell key={column.key} row={row} column={column} disabled={busy} onCommit={(field, value) => edit(row.code, field, value)}
                refused={last?.code === row.code && last.field === column.key && view.outcome === "refused" ? refusedText(view, column.key) : ""} />
            ))}
          </CollapsibleContent>
        </Collapsible>
      ))}
    </ItemGroup>
  );
};

// ── 表单复核 ──────────────────────────────────────────────────────────────────────────────────────────

const FormReview: FC<Props & { review: FormReviewData; head?: ReactNode }> = (props) => {
  const { view, busy, act, review, head } = props;
  const back = (step: string) => act((now) => reopenGuide(now.run, step, now.version));
  return (
    <CardFrame title={view.consent_title || businessName(view.business)} note={view.consent_note} slot="cc-guide-run" attrs={runAttrs(view)}
      buttons={decideButtons(props, review.ready)}
      failure={props.failure} busy={busy}>
      {head}
      {view.consent === "allow" ? (
        // 允许式确定（删除 / 结束类）：照线上允许卡——标题栏 + 带框的内容块（ChangeList）+ 拒绝 / 允许
        <ChangeList preview={[...(review.lines ?? []).map((line) => ({ field: line.label, before: "", after: line.value })),
          ...(review.tables ?? []).flatMap((table) => table.rows.map((row) => ({ field: row.name || codeText(row.code), before: "", after: row.amount ?? "" })))]} />
      ) : null}
      <div data-slot="cc-guide-review" data-source="form" className="cc-op-before-body" hidden={view.consent === "allow"}>
        {(review.lines ?? []).map((line) => (
          <StepRow key={line.key} label={line.label} value={line.value} step={line.step} busy={busy} onBack={back} />
        ))}
        {(review.tables ?? []).filter((table) => table.columns?.length).map((table) => <EditableTable key={table.key} {...props} table={table} />)}
        {(review.tables ?? []).filter((table) => !table.columns?.length).map((table) => (
          <div key={table.key} data-key={table.key} className="flex min-w-0 flex-col">
            <StepRow label={table.label} step={table.step} busy={busy} onBack={back} strong />
            {table.rows.map((row) => (
              <div key={row.code} data-code={row.code} className="cc-op-line">
                <span className="min-w-0 flex-1">{[row.name || codeText(row.code), row.note].filter(Boolean).join(" · ")}</span>
                <span className="tabular-nums">{row.amount}</span>
              </div>
            ))}
          </div>
        ))}
        {review.total ? (
          <div className="cc-op-line" data-slot="cc-guide-total">
            <span className="min-w-0 flex-1 font-medium">{guide.total}</span>
            <span className="tabular-nums font-medium">{review.total}</span>
          </div>
        ) : null}
        {review.problem_text ? <Alert variant="destructive" data-slot="cc-guide-problem"><AlertDescription>{review.problem_text}</AlertDescription></Alert> : null}
      </div>
    </CardFrame>
  );
};

// ── 没有复核的表单答完了（readback / recon / vat 这类不写账的，声明闸门：写账的表单必须有复核）──────────────────────────────

/** 题都答完、服务端 ``card.ready`` 且这类引导没有复核步骤：已定各项一行一项（点一行回到那一步改），脚上同复核卡的「拒绝 / 确定」，
 *  确定同样交 ``guide_confirm``。不写账，主按钮叫「确定」不叫「写入」。 */
export const GuideReady: FC<Props> = (props) => {
  const { view, busy, act } = props;
  const card = view.card!;
  const back = (step: string) => act((now) => reopenGuide(now.run, step, now.version));
  return (
    <CardFrame title={businessName(view.business)} slot="cc-guide-run" attrs={{ ...runAttrs(view), "data-stage": "ready" }}
      buttons={decideButtons(props, card.ready, undefined, t("confirm"))} failure={props.failure} busy={busy}>
      <div data-slot="cc-guide-ready" className="cc-op-before-body">
        {card.decided.map((item) => (
          <StepRow key={item.key} label={item.title} step={item.key} busy={busy} onBack={back}
            value={item.value_label ?? (typeof item.value === "string" ? item.value : "")} />
        ))}
        {(card.skipped ?? []).map((item) => (
          <StepRow key={item.key} label={item.title} step={item.key} busy={busy} onBack={back} value={item.value} />
        ))}
      </div>
    </CardFrame>
  );
};

// ── 单据复核 ──────────────────────────────────────────────────────────────────────────────────────────

/** 标记码 → 行上最短的词（沿用已上线的词）。 */
const MARK_WORD: Record<Exclude<DocMark, "doc_type">, () => string> = {
  number: () => co.proposal.docNo, duplicate: () => co.ledger.code.duplicate_number ?? co.proposal.docNo, tax_id: () => guide.taxId,
  amount: () => guide.amount, date: () => co.proposal.date,
};
const HEAD_LABEL: Record<(typeof HEAD_FIELDS)[number], () => string> = {
  doc_no: () => co.proposal.docNo, party_name: () => co.proposal.party, party_tax: () => guide.taxId, party_branch: () => co.branchShort,
  date: () => co.proposal.date, due_date: () => co.proposal.dueDate, subtotal: () => co.proposal.beforeVat, vat: () => co.proposal.vat, total: () => co.proposal.total,
};
const LINE_LABEL: Record<(typeof LINE_FIELDS)[number], () => string> = {
  description: () => guide.description, qty: () => guide.qty, unit: () => guide.unit, unit_price: () => guide.unitPrice, amount: () => guide.amount,
};
/** 这一行摆不摆单位：票面写了，或这一格能改（Cowork）。旧记录没有这一格、票面没写又不能改的不摆。 */
const showsUnit = (row: DocRow, index: number): boolean =>
  row.face.lines[index]?.unit !== undefined && (!!row.face.lines[index].unit || canEdit(row, `lines.${index}.unit`));
const NUMERIC = new Set(["subtotal", "vat", "total", "printed_total", "qty", "unit_price", "amount"]);

/** 一格：能改的是输入框（失焦或回车时值变了才交），不能改的是只读字；有标记的标红，写不进账本的同样标红。 */
const Cell: FC<{ row: DocRow; field: string; label: string; disabled: boolean; onCommit: (field: string, value: string) => void; fill?: boolean }> = ({
  row, field, label, disabled, onCommit, fill,
}) => {
  const shown = cellValue(row.face, field);
  const [draft, setDraft] = useState<string | null>(null);
  const column = field.split(".").pop() ?? field;
  const wrong = !!row.cells[field] || row.blocking.includes(field);
  const send = (value: string) => {
    forget();
    if (value !== shown) onCommit(field, value);
    setDraft(null);
  };
  // 改了没提交：「确定 / 写入」前由提交层先交（不靠失焦，手机点按钮不一定失焦；12-04 真机 C2）
  const forget = usePendingCell(`${row.doc_id}:${field}`, draft, shown, send);
  const commit = () => {
    if (draft !== null) send(draft);
  };
  if (!canEdit(row, field)) {
    return (
      <span data-slot="cc-guide-cell" data-field={field} data-readonly aria-invalid={wrong || undefined}
        className={NUMERIC.has(column) ? (fill ? "tabular-nums text-end" : "tabular-nums") : undefined}>
        {shown}
      </span>
    );
  }
  return (
    <Input data-slot="cc-guide-cell" data-field={field} aria-label={label} value={draft ?? shown} disabled={disabled} aria-invalid={wrong || undefined}
      inputMode={NUMERIC.has(column) ? "decimal" : undefined}
      className={fill ? "cc-guide-amount" : NUMERIC.has(column) ? "cc-guide-amount w-(--cc-guide-amount-w) shrink-0" : undefined}
      onChange={(event) => setDraft(event.currentTarget.value)} onBlur={commit}
      onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); commit(); } }} />
  );
};

/** 从清单里选的一格（ERP 的部门）：能改是原生下拉，选了就交；不能改显示选中项的名称。 */
const ChoiceCell: FC<{ row: DocRow; field: string; choice: DocChoice; disabled: boolean; onCommit: (field: string, value: string) => void }> = ({
  row, field, choice, disabled, onCommit,
}) => {
  const value = cellValue(row.face, field);
  if (!canEdit(row, field)) {
    return <span data-slot="cc-guide-cell" data-field={field} data-readonly>{choice.options.find((option) => option.code === value)?.name ?? value}</span>;
  }
  return (
    <NativeSelect data-slot="cc-guide-cell" data-field={field} aria-label={choice.label} value={value} disabled={disabled}
      onChange={(event) => onCommit(field, event.currentTarget.value)}>
      {choice.options.map((option) => <NativeSelectOption key={option.code} value={option.code}>{option.name}</NativeSelectOption>)}
    </NativeSelect>
  );
};

const DocBlock: FC<{
  row: DocRow; open: boolean; disabled: boolean; choices?: Record<string, DocChoice>; onCommit: (docId: string, field: string, value: string) => void;
}> = ({ row, open, disabled, choices, onCommit }) => {
  const [shown, setShown] = useState(open || row.blocking.length > 0);
  const face = row.face;
  const commit = (field: string, value: string) => onCommit(row.doc_id, field, value);
  return (
    <Collapsible open={shown} onOpenChange={setShown} data-slot="cc-guide-doc" data-doc={row.doc_id} data-blocking={row.blocking.length > 0 || undefined}>
      {/* 行头两行（验收 C5：手机泰 / 英 / 日下对方名被挤没、金额越出卡外）：第一行单号 · 对方完整换行，第二行标记与合计 */}
      <CollapsibleTrigger className="cc-guide-doc-head" data-slot="cc-guide-doc-head">
          {shown ? <ChevronDownIcon /> : <ChevronRightIcon />}
          <span className="flex min-w-0 flex-1 flex-col items-start gap-(--cc-space-4)">
            <span className="wrap-break-word text-start">{[face.doc_no, face.party_name].filter(Boolean).join(" · ")}</span>
            <span className="flex w-full flex-wrap items-center gap-(--cc-space-6)">
              {row.marks.map((mark) => <Badge key={mark} variant="destructive" data-mark={mark}>{mark === "doc_type" ? row.doc_type?.label : MARK_WORD[mark]?.() ?? mark}</Badge>)}
              <span className="ms-auto tabular-nums">{face.total}</span>
            </span>
          </span>
      </CollapsibleTrigger>
      <CollapsibleContent>
        <ItemGroup>
          {/* 判成借项 / 贷项通知单的：这一格标着、这一张不写，选别的类型就接着判（12-22） */}
          {row.doc_type ? (
            <Item size="sm" data-field="doc_type">
              <ItemContent>
                <ItemDescription>{row.doc_type.label}</ItemDescription>
                {row.doc_type.reason ? <ItemDescription data-slot="cc-guide-type-reason">{row.doc_type.reason}</ItemDescription> : null}
              </ItemContent>
              <ItemActions>
                <NativeSelect data-slot="cc-guide-cell" data-field="doc_type" aria-label={row.doc_type.label} value={row.doc_type.value}
                  disabled={disabled} aria-invalid={row.blocking.includes("doc_type") || undefined}
                  onChange={(event) => commit("doc_type", event.currentTarget.value)}>
                  {row.doc_type.options.map((option) => <NativeSelectOption key={option.code} value={option.code}>{option.name}</NativeSelectOption>)}
                </NativeSelect>
              </ItemActions>
            </Item>
          ) : null}
          {HEAD_FIELDS.map((field) => (
            <Item key={field} size="sm" data-field={field}>
              <ItemContent><ItemDescription>{HEAD_LABEL[field]()}</ItemDescription></ItemContent>
              <ItemActions><Cell row={row} field={field} label={HEAD_LABEL[field]()} disabled={disabled} onCommit={commit} /></ItemActions>
            </Item>
          ))}
          {/* 识别读到的票面合计与明细对不上的：多一格可改（ERP，同网页单据页「票面合计」那一栏），对上了这一张才写 */}
          {face.printed_total === undefined ? null : (
            <Item size="sm" data-field="printed_total">
              <ItemContent><ItemDescription>{guide.printedTotal}</ItemDescription></ItemContent>
              <ItemActions><Cell row={row} field="printed_total" label={guide.printedTotal} disabled={disabled} onCommit={commit} /></ItemActions>
            </Item>
          )}
          {Object.entries(choices ?? {}).filter(([field]) => field in face).map(([field, choice]) => (
            <Item key={field} size="sm" data-field={field}>
              <ItemContent><ItemDescription>{choice.label}</ItemDescription></ItemContent>
              <ItemActions><ChoiceCell row={row} field={field} choice={choice} disabled={disabled} onCommit={commit} /></ItemActions>
            </Item>
          ))}
          {/* 会怎么写进账本（只看，12-24）：标签与值由服务端按真正要写的那份给好，说不准的不给；上面已有同一格可选的（部门）不重复 */}
          {(row.effect?.head ?? []).filter((item) => !(choices && item.key in choices && item.key in face)).map((item) => (
            <Item key={item.key} size="sm" data-effect={item.key}>
              <ItemContent><ItemDescription>{item.label}</ItemDescription></ItemContent>
              <ItemActions><span className="wrap-break-word text-end">{item.value}</span></ItemActions>
            </Item>
          ))}
          {/* 明细一行一块：说明占整行，下面数量 / 单价 / 金额三格等宽一排（有单位的两格一排：数量｜单位、单价｜金额，同网页复核页），每格上面写自己的列名（验收 D5：列名与格子不同列） */}
          {face.lines.map((_line, index) => (
            <div key={index} data-line={index} className="flex min-w-0 flex-col gap-(--cc-space-6)" data-slot="cc-guide-line">
              <div className="flex min-w-0 items-center gap-(--cc-space-6)">
                <div className="min-w-0 flex-1">
                  <Cell row={row} field={`lines.${index}.description`} label={LINE_LABEL.description()} disabled={disabled} onCommit={commit} />
                </div>
                {/* 删这一行（产品给了 lines.<行>.remove 才有；手工新建的空白票、改识别结果） */}
                {canEdit(row, `lines.${index}.remove`) ? (
                  <Button type="button" variant="ghost" size="icon-sm" data-slot="cc-guide-line-remove" aria-label={t("delete")}
                    disabled={disabled} onClick={() => commit(`lines.${index}.remove`, "")}>
                    <Trash2Icon />
                  </Button>
                ) : null}
              </div>
              <div className={cn("grid gap-(--cc-space-8)", showsUnit(row, index) ? "grid-cols-2" : "grid-cols-3")}>
                {(showsUnit(row, index) ? ["qty", "unit", "unit_price", "amount"] as const : ["qty", "unit_price", "amount"] as const).map((column) => (
                  <label key={column} className="flex min-w-0 flex-col gap-(--cc-space-4)">
                    <span className="cc-askq-desc">{LINE_LABEL[column]()}</span>
                    <Cell row={row} field={`lines.${index}.${column}`} label={LINE_LABEL[column]()} disabled={disabled} onCommit={commit} fill />
                  </label>
                ))}
              </div>
              {row.effect?.lines?.[index] ? <span className="cc-askq-desc wrap-break-word" data-slot="cc-guide-line-effect">{row.effect.lines[index]}</span> : null}
            </div>
          ))}
          {/* 明细末尾加一行（产品给了 lines.add 才有） */}
          {canEdit(row, "lines.add") ? (
            <Button type="button" variant="secondary" size="sm" className="self-start" data-slot="cc-guide-line-add" disabled={disabled}
              onClick={() => commit("lines.add", "")}>
              <PlusIcon />{co.add}
            </Button>
          ) : null}
        </ItemGroup>
      </CollapsibleContent>
    </Collapsible>
  );
};

const DocReview: FC<Props & { review: GuideDocReview; head?: ReactNode }> = (props) => {
  const { view, busy, act, review, head } = props;
  const edit = (docId: string, field: string, value: string) => act((now) => editGuide(now.run, docId, field, value, now.version), { quiet: true });
  return (
    <CardFrame title={view.consent_title || operatorTitle(view) || businessName(view.business)} slot="cc-guide-run" attrs={runAttrs(view)}
      buttons={decideButtons(props, review.ready, review.seen, review.fill ? t("confirm") : undefined)} failure={refusedText(view) || props.failure} busy={busy}>
      {head}
      <div data-slot="cc-guide-review" data-source="documents" className="cc-op-before-body">
        {review.rows.map((row) => (
          <DocBlock key={row.doc_id} row={row} open={review.rows.length === 1} disabled={busy} choices={review.choices} onCommit={edit} />
        ))}
        {/* 等电脑读账套的单不算跳过：一行原因（服务端已翻好）带张数，卡片过一会儿再取，读到了服务端重判、该问的出题（12-03）。
            只有会自己好的组转圈；电脑没开、要更新 CC 桌面版这类只列原因（`wait: false`，旧服务端不带时照旧转圈） */}
        {(review.waiting ?? []).map((group) => (
          <div key={`wait:${group.wait !== false}:${group.text}`} className="cc-op-line" data-slot="cc-guide-waiting"
            data-reason={group.reason} data-state={group.state}>
            <span className="min-w-0 flex-1">{group.text || op.doc.waiting}</span>
            {props.polling && group.wait !== false ? <Spinner /> : null}
            <span className="tabular-nums">{group.docs.length}</span>
          </div>
        ))}
        {/* 留下的按原因一行一个（Express 也写不了 / 上次结果不明 / 这次没答的题）；旧服务端没有分组时照旧一行「已跳过 N」 */}
        {review.held_reasons
          ? review.held_reasons.map((group) => group.reason === "held" ? (
              // 这次没答的题留下的（「待选择」）：点一下这几张重新出题（12-03 窗口 5：原来没有再答的入口，只能拒绝重来）
              <Button key={`held:${group.reason}:${group.text}`} type="button" variant="ghost" size="sm" className="w-full justify-start"
                data-slot="cc-guide-held" data-reason={group.reason} disabled={busy}
                onClick={() => act((now) => reopenGuide(now.run, "held", now.version))}>
                <span className="min-w-0 flex-1 text-start">{group.text || op.doc.skipped}</span>
                <span className="tabular-nums">{group.docs.length}</span>
                <ChevronRightIcon />
              </Button>
            ) : (
              <div key={`held:${group.reason}:${group.text}:${group.act ?? ""}`} className="cc-op-line" data-slot="cc-guide-held"
                data-reason={group.reason} data-act={group.act}>
                <span className="min-w-0 flex-1">{group.text || op.doc.skipped}</span>
                <span className="tabular-nums">{group.docs.length}</span>
                {/* 没有账套这类：给设置里的「连接」（12-05：原来只有这一行和灰着的「写入」，没有去处） */}
                {group.act === "connect" ? <ConnectButton busy={busy} /> : null}
              </div>
            ))
          : review.held.length > 0 && (
              <div className="cc-op-line" data-slot="cc-guide-held">
                <span className="min-w-0 flex-1">{op.doc.skipped}</span>
                <span className="tabular-nums">{review.held.length}</span>
              </div>
            )}
      </div>
    </CardFrame>
  );
};

export const GuideReview: FC<Props & { head?: ReactNode }> = (props) => {
  const review = props.view.review!;
  return isDocReview(review) ? <DocReview {...props} review={review} /> : <FormReview {...props} review={review} />;
};

// ── 识别中（documents ②）─────────────────────────────────────────────────────────────────────────────

/** 交了文件、还在识别：一行真数。在读的多页文件写读到第几页（同代录上传卡片，`readingText`；几份同时在读按页数相加），
 *  各页都读完、在逐页重读的写重读到第几页（`checkingPages`），
 *  交了几份、还在读时后面带已读完 / 共几份；识别完只写识别出几张票（不带份数）；全都没识别成的不写「已识别 0 张」。
 *  识别不了的那份写原因。 */
export const GuideUploadsLine: FC<{ uploads: GuideUploads }> = ({ uploads }) => {
  const total = uploads.files.length;
  const done = uploads.files.filter((file) => file.state !== "reading" && file.state !== "queued").length;
  const failed = uploads.files.filter((file) => file.state === "failed");
  const paged = uploads.files.filter((file) => file.state === "reading" && (file.page_count ?? 0) > 0);
  const pages = paged.reduce((sum, file) => sum + (file.page_count ?? 0), 0);
  const read = paged.reduce((sum, file) => sum + Math.min(file.pages_done ?? 0, file.page_count ?? 0), 0);
  const toCheck = paged.reduce((sum, file) => sum + (file.to_check ?? 0), 0);
  const checked = paged.reduce((sum, file) => sum + Math.min(file.checked ?? 0, file.to_check ?? 0), 0);
  const reading = toCheck > 0 && read >= pages ? runWords.checkingPages(checked, toCheck) : readingText(read, pages);
  const counted = uploads.files.every((file) => file.state !== "done" || typeof file.documents === "number");
  const tickets = uploads.files.reduce((sum, file) => sum + (file.state === "done" ? file.documents ?? 0 : 0), 0);
  return (
    <div data-slot="cc-guide-uploads" className="cc-guide-body flex min-w-0 flex-col gap-(--cc-space-4)">
      {uploads.wait || failed.length < total ? <div className="flex items-center gap-(--cc-space-8)">
        {uploads.wait ? <Spinner /> : null}
        <span>{uploads.wait ? reading : runWords.read(counted ? tickets : done - failed.length)}</span>
        {/* 读完份数 / 共几份只在几份还在读时带（读完后挂在「已识别 n 张」后面会被读成票数，12-14 一份 25 张显示「已识别 1 张 1/1」） */}
        {uploads.wait && total > 1 ? <span className="tabular-nums">{done}/{total}</span> : null}
      </div> : null}
      {failed.map((file) => (
        <p key={file.batch} className="cc-askq-desc" data-batch={file.batch}>{file.reason_text || op.doc.notDone}</p>
      ))}
    </div>
  );
};

// ── 结果 ──────────────────────────────────────────────────────────────────────────────────────────────

/** 结果上服务端给的码 → 月结台账的已有词条（带条数的加「n 项」），不另起文案。 */
const markWord = (mark: { code: string; count?: number }) =>
  [co.ledger.code[mark.code] ?? "", mark.count ? co.ledger.issues(mark.count) : ""].filter(Boolean).join(" · ");

const STATUS_WORD: Record<string, () => string> = {
  entered: () => op.doc.saved, queued: () => op.doc.entering, confirmed: () => op.doc.entering, held: () => op.doc.skipped,
  failed: () => op.doc.notDone, withdrawn: () => op.doc.skipped,
  // 等得来、不自己再试的（读回时账套被占用）：只说「等待」+ 原因，不转圈（12-15）
  waiting: () => op.doc.waiting,
  // 结果不明（账本里可能有、还没核对）单独一类，沿用已有词，不算失败（主会话 11-25）
  unconfirmed: () => co.ledger.code.result_unknown ?? "",
};

const DocResultRows: FC<{ result: GuideDocResult }> = ({ result }) => (
  <div data-slot="cc-guide-result" data-result={result.status} className="cc-op-before-body">
    {result.reason_text ? <p className="cc-askq-desc" data-slot="cc-guide-result-reason">{result.reason_text}</p> : null}
    {result.rows.map((row) => (
      <div key={row.doc_id} className="cc-op-line" data-doc={row.doc_id} data-status={row.status}>
        <span className="min-w-0 flex-1 wrap-break-word">
          {row.doc_no || (isInternalId(row.doc_id) ? op.untitled : row.doc_id)}
          {row.reason_text || row.reason_code
            ? <span className="block text-(--cc-ink-3)">{row.reason_text || markWord({ code: row.reason_code ?? "" })}</span> : null}
        </span>
        {/* 排队中而要人处理才会写（电脑离线…，服务端带 wait: false）：只说原因、不转圈（12-04） */}
        {row.status === "queued" && row.wait !== false ? <Spinner /> : null}
        <span>{STATUS_WORD[row.status]?.() ?? ""}</span>
        {row.docnum ? <span className="tabular-nums">{row.docnum}</span> : null}
      </div>
    ))}
  </div>
);

/** 结果卡（同一骨架）：表单一行状态（· 单号 / 合计 · 原因）、文件下载（N2）、追问（N1b，脚上「提交」交 guide_follow）；单据每张一行。 */
/** 结果收成一行时那一行的字：单据按状态数张数（「已入账 2 · 已跳过 1」），表单写状态与单号。 */
export function resultSummary(result: GuideView["result"]): string {
  if (!result) return "";
  if (isDocResult(result)) {
    const counts = new Map<string, number>();
    for (const row of result.rows) {
      const word = STATUS_WORD[row.status]?.() ?? "";
      if (word) counts.set(word, (counts.get(word) ?? 0) + 1);
    }
    return [...counts].map(([word, n]) => `${word} ${n}`).join(" · ");
  }
  const form = result as GuideResult;
  return [STATUS_WORD[form.status]?.() ?? "", form.docnum && !isInternalId(form.docnum) ? form.docnum : "", form.total ?? ""]
    .filter(Boolean).join(" · ");
}

export const GuideResultCard: FC<Props & { head?: ReactNode; latest?: boolean }> = (props) => {
  const { view, sessionId, busy, act, head, latest = true } = props;
  const result = view.result!;
  const [answers, setAnswers] = useState<Record<string, unknown>>({});
  const title = operatorTitle(view) ?? businessName(view.business);
  // 后面已有别的卡或消息、这张也没有要答的追问：收成一行（12-17 用户定：确定过的卡不再整张留在历史里），展开只读看每张单
  if (!latest && !(!isDocResult(result) && (result as GuideResult).questions?.length)) {
    return (
      <CardLine slot="cc-guide-run" phase="answered" attrs={runAttrs(view)} title={title} answer={resultSummary(result)}
        detail={isDocResult(result) ? <DocResultRows result={result} /> : null} />
    );
  }
  if (isDocResult(result)) {
    return (
      <CardFrame title={title} slot="cc-guide-run" attrs={runAttrs(view)} phase="answered" failure={props.failure}>
        {head}
        <DocResultRows result={result} />
      </CardFrame>
    );
  }
  const form = result as GuideResult;
  const subs = form.questions ?? [];
  const buttons: FrameButton[] = subs.length
    ? [{ slot: "cc-guide-follow-submit", label: ask.submit, primary: true, disabled: !subsAnswered(subs, answers),
      onClick: () => act((now) => followGuide(now.run, answers, now.version)) }]
    : [];
  return (
    <CardFrame title={title} slot="cc-guide-run" attrs={runAttrs(view)} phase={subs.length ? "ask" : "answered"} buttons={buttons}
      failure={props.failure} busy={busy}>
      {head}
      <div data-slot="cc-guide-result" data-result={form.status} className="cc-op-before-body">
        <div className="cc-op-line">
          <span className="min-w-0 flex-1 wrap-break-word">
            {STATUS_WORD[form.status]?.() ?? ""}
            {form.reason_text ? <span className="block text-(--cc-ink-3)">{form.reason_text}</span> : null}
            {(form.marks ?? []).map((mark) => (
              <span key={mark.code} className="block text-(--cc-ink-3)" data-mark={mark.code}>{markWord(mark)}</span>
            ))}
          </span>
          {form.wait ? <Spinner /> : null}
          <span className="tabular-nums">{[form.docnum && !isInternalId(form.docnum) ? form.docnum : "", form.total].filter(Boolean).join(" · ")}</span>
        </div>
        {sessionId && (form.files ?? []).map((file) => (
          <div key={file.file} className="cc-op-line" data-slot="cc-guide-result-file" data-file-name={file.name}>
            <span className="min-w-0 flex-1 wrap-break-word">{file.name}</span>
            <Button asChild variant="secondary" size="xs" aria-label={`${t("download")} ${file.name}`}>
              <a href={fileUrl(sessionId, file.file)} download={file.name}><DownloadIcon />{t("download")}</a>
            </Button>
          </div>
        ))}
      </div>
      {subs.length > 0 && (
        <div data-slot="cc-guide-follow"><SubQuestionsField questions={subs} value={answers} disabled={busy} onChange={setAnswers} /></div>
      )}
    </CardFrame>
  );
};
