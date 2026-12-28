// 引导卡上的各种输入（总设计 docs/work/2026-11-14-cc-guided-master-design.md 2.2）：金额多选（勾发票、每张可改金额）、
// 分摊（一个总额分到几种方式上）、一格输入（月份 / 日期 / 数字 / 文字）。取值与核对在 lib/guide-inputs.ts（纯函数，规则同服务端），
// 这里只管显示：标准组件库 Item（一行一项，电脑手机同一种排法，不用表格——手机上表格太宽）+ Checkbox + Input + Button。
// 标红不拦：不对的那一格 aria-invalid，交不交由题卡的「下一步 / 提交」按服务端的答复定。
import { PaperclipIcon } from "lucide-react";
import { type FC, useEffect, useId, useMemo, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item";
import { QuestionnaireChoice, QuestionnaireChoiceDescription, QuestionnaireChoices } from "@/components/ui/questionnaire";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Spinner } from "@/components/ui/spinner";
import { co, guide, lang, t } from "@/i18n";
import { codeText } from "./operator-words";
import { reportCaught, withReport } from "@/lib/caught";
import { shownError } from "@/lib/frappe";
import { type GuideSub, guideFiles, subApplies } from "@/lib/guide-run";
import { ACCEPT, refusalOf } from "@/lib/managed-agents/attachments";
import { PlainText, shownText } from "@/components/plain-text";
import {
  type AmountOption, type AmountRow, type ValueKind, amountsProblem, fillRest, formatMinor, lockedRows, setAmount, signedSumMinor, splitRemainder, sumMinor,
  shownAmount, toMinor, toggleRow, typedAmount, valueOk,
} from "@/lib/guide-inputs";

// 只有编码的选项（服务端给「新建」时名称是空的）按编码翻成人话（`codeText`），不露 `__new__`
const optionName = (option: AmountOption) => option.name || codeText(option.code);

/** 合计那一行（金额多选与分摊共用）：左边「合计」，右边数；分摊另带还差 / 多出多少。 */
const TotalLine: FC<{ total: bigint; rest?: bigint }> = ({ total, rest }) => (
  <Item size="sm" data-slot="cc-guide-total">
    <ItemContent>
      <ItemTitle>{guide.total}</ItemTitle>
      {rest !== undefined && rest !== 0n ? (
        <ItemDescription data-rest={rest > 0n ? "left" : "over"}>
          {rest > 0n ? guide.remaining(formatMinor(rest, lang)) : guide.over(formatMinor(-rest, lang))}
        </ItemDescription>
      ) : null}
    </ItemContent>
    <ItemActions>
      <span className="tabular-nums">{formatMinor(total, lang)}</span>
    </ItemActions>
  </Item>
);

/** 金额多选：勾上一行填它的默认数（发票的未收余额，同网页收款弹窗 collection-new.js 的 fill_checked），可改；交回 [{code, amount}]。
 *  zero（N4 盘点记数）：行上可以填 0。 */
export const AmountsField: FC<{
  options: readonly AmountOption[];
  rows: readonly AmountRow[];
  disabled?: boolean;
  zero?: boolean;
  /** 每行填的是数量（库存单的物料、盘点数，题上的 qty）：格子标「数量」、不出合计、提示值不按金额格式（用户 12-03 确认） */
  qty?: boolean;
  /** 一次最多几行（题上的 max_rows）：满了其余没勾的行（不带 free）禁用 */
  maxRows?: number;
  onChange: (rows: AmountRow[]) => void;
}> = ({ options, rows, disabled, zero, qty, maxRows, onChange }) => {
  const id = useId();
  const picked = new Map(rows.map((row) => [row.code, row.amount]));
  const wrong = amountsProblem(options, rows, zero);
  const locked = lockedRows(options, rows, maxRows);
  return (
    <ItemGroup data-slot="cc-guide-amounts" className="cc-guide-body">
      {options.map((option) => {
        const checked = picked.has(option.code);
        const off = disabled || (!checked && locked.has(option.code));
        const boxId = `${id}-${option.code}`;
        return (
          <Item key={option.code} size="sm" data-checked={checked || undefined}>
            <ItemMedia>
              <Checkbox id={boxId} checked={checked} disabled={off}
                onCheckedChange={(value) => onChange(toggleRow(options, rows, option.code, value === true))} />
            </ItemMedia>
            <ItemContent>
              <ItemTitle>
                <label htmlFor={boxId}>{optionName(option)}</label>
              </ItemTitle>
              {option.note ? <ItemDescription>{option.note}</ItemDescription> : null}
            </ItemContent>
            <ItemActions>
              <Input className="cc-guide-amount w-(--cc-guide-amount-w) shrink-0" inputMode="decimal"
                aria-label={`${qty ? guide.qty : guide.amount} ${optionName(option)}`}
                disabled={disabled || !checked} value={shownAmount(option, picked.get(option.code) ?? "")}
                placeholder={qty ? (option.max ?? option.amount ?? undefined) : toMinor(option.max ?? option.amount) !== null
                  ? formatMinor((option.negative ? -1n : 1n) * (toMinor(option.max ?? option.amount) as bigint), lang) : undefined}
                aria-invalid={(wrong.code === option.code && wrong.problem !== "") || undefined}
                onChange={(event) => onChange(setAmount(rows, option.code, typedAmount(option, event.currentTarget.value)))} />
            </ItemActions>
          </Item>
        );
      })}
      {qty ? null : <TotalLine total={signedSumMinor(options, rows)} />}
    </ItemGroup>
  );
};

/** 分摊：每种方式一格金额，合计要等于总额；空着的一格在还有余额时出「填入余额」。 */
export const SplitField: FC<{
  options: readonly AmountOption[];
  rows: readonly AmountRow[];
  total: string;
  disabled?: boolean;
  /** 一次最多几行（题上的 max_rows）：满了其余还空着的格（不带 free）禁用、不出「填入差额」 */
  maxRows?: number;
  onChange: (rows: AmountRow[]) => void;
}> = ({ options, rows, total, disabled, maxRows, onChange }) => {
  const byCode = new Map(rows.map((row) => [row.code, row.amount]));
  const all = options.map((option) => ({ code: option.code, amount: byCode.get(option.code) ?? "" }));
  const locked = lockedRows(options, all, maxRows);
  const filled = all.filter((row) => row.amount.trim() !== "");
  const rest = splitRemainder(filled, total);
  // 应分为负（收款抵减单抵过头，差额退现金）：不用分，合计行照现有金额格式显示这个负数
  const owed = total.trim().startsWith("-") && !filled.length ? -(toMinor(total.trim().slice(1)) ?? 0n) : null;
  return (
    <ItemGroup data-slot="cc-guide-split" className="cc-guide-body">
      {options.map((option) => {
        const value = byCode.get(option.code) ?? "";
        const bad = value.trim() !== "" && (toMinor(value) ?? 0n) <= 0n;
        const off = disabled || (value.trim() === "" && locked.has(option.code));
        return (
          <Item key={option.code} size="sm">
            <ItemContent>
              <ItemTitle>{optionName(option)}</ItemTitle>
              {option.note ? <ItemDescription>{option.note}</ItemDescription> : null}
            </ItemContent>
            <ItemActions>
              {value.trim() === "" && rest > 0n && !off ? (
                <Button variant="secondary" size="xs" type="button" data-slot="cc-guide-fill-rest" onClick={() => onChange(fillRest(all, total, option.code))}>
                  {guide.fillRest}
                </Button>
              ) : null}
              <Input className="cc-guide-amount w-(--cc-guide-amount-w) shrink-0" inputMode="decimal" aria-label={`${guide.amount} ${optionName(option)}`}
                disabled={off} value={value} aria-invalid={bad || undefined}
                onChange={(event) => onChange(setAmount(all, option.code, event.currentTarget.value))} />
            </ItemActions>
          </Item>
        );
      })}
      {owed !== null ? <TotalLine total={owed} /> : <TotalLine total={sumMinor(filled)} rest={rest} />}
    </ItemGroup>
  );
};

const INPUT_TYPE: Record<ValueKind, string> = { month: "month", date: "date", time: "time", number: "text", text: "text" };

/** 一格输入：月份 / 日期 / 时刻用浏览器自带的选择器；数字用小数键盘；填了但不对的标红。 */
export const ValueField: FC<{ kind: ValueKind; value: string; label: string; disabled?: boolean; onChange: (value: string) => void }> = ({
  kind, value, label, disabled, onChange,
}) => (
  <Input data-slot="cc-guide-value" type={INPUT_TYPE[kind]} inputMode={kind === "number" ? "decimal" : undefined} aria-label={label}
    disabled={disabled} value={value} aria-invalid={(value !== "" && !valueOk(kind, value)) || undefined}
    onChange={(event) => onChange(event.currentTarget.value)} />
);

// ── 单选 / 多选（可服务端搜索）、交文件、子题 ─────────────────────────────────────────────────────────────

/** 选项行：问卷部件的通栏行（圆点 / 复选框 + 名字 + 推荐徽章 + 灰色说明），同提问卡。 */
const ChoiceRows: FC<{
  options: readonly ChoiceItem[];
  picked: readonly string[];
  multi: boolean;
  recommended?: string;
  disabled?: boolean;
  label: string;
  /** 交文件题：每行带 data-file-name（流程脚本按文件名点） */
  files?: boolean;
  onToggle: (code: string) => void;
}> = ({ options, picked, multi, recommended, disabled, label, files, onToggle }) => (
  <QuestionnaireChoices aria-label={label}>
    {/* 推荐项排第一（同第 1 期卡 askQuestionsOf；验收 B11），只标徽章、不预选 */}
    {[...options].sort((a, b) => Number(!multi && b.code === recommended) - Number(!multi && a.code === recommended)).map((option) => (
      <QuestionnaireChoice key={option.code} value={option.code} checked={picked.includes(option.code)} disabled={disabled}
        data-slot="cc-guide-option" data-code={option.code} data-file-name={files ? option.name : undefined} onChange={() => onToggle(option.code)}>
        <span className="flex flex-wrap items-center gap-(--cc-space-8)">
          <span className="cc-askq-label">{optionName(option)}</span>
          {!multi && (recommended === option.code || option.hint) && <Badge variant="secondary">{guide.recommended}</Badge>}
        </span>
        {option.note && <QuestionnaireChoiceDescription className="cc-askq-desc">{option.note}</QuestionnaireChoiceDescription>}
      </QuestionnaireChoice>
    ))}
  </QuestionnaireChoices>
);

export type ChoiceItem = { code: string; name?: string; note?: string; amount?: string; max?: string; hint?: boolean };
export type SearchFn = (txt: string, start: number) => Promise<{ options: ChoiceItem[]; more: boolean }>;

/** 选项来源：题目自带的一页；带 search 的打字后去服务端搜（一页一页取，「显示更多」接着取）。选中过的记住名字（搜别的字时仍显示在最上面）。
 *  只交选项码，不交显示的字。 */
/** 先列几条（同提问卡「其他」：其余「显示更多」，本页已取到的先放出，不够再向服务端取下一页）。 */
export const FIRST_ROWS = 5;

/** query：搜索框的初值（服务端已按它搜好了 first 这一页，例：对话里说的客户名预填进「客户」）；只是初值，不当答案、不勾选。 */
export function useOptions(first: readonly ChoiceItem[], firstMore: boolean, search: SearchFn | undefined, picked: readonly string[], query = "",
  known: readonly ChoiceItem[] = [], onKnown?: (rows: ChoiceItem[]) => void) {
  const [txt, setTxtRaw] = useState(query);
  const [shown, setShown] = useState(FIRST_ROWS);
  const setTxt = (next: string) => { setTxtRaw(next); setShown(FIRST_ROWS); };
  const [page, setPage] = useState<{ options: ChoiceItem[]; more: boolean }>({ options: [...first], more: firstMore });
  const seen = useRef(new Map<string, ChoiceItem>());
  for (const option of known) if (!seen.current.has(option.code)) seen.current.set(option.code, option);
  for (const option of first) seen.current.set(option.code, option);
  for (const option of page.options) seen.current.set(option.code, option);
  const firstKey = first.map((o) => o.code).join("\n");
  useEffect(() => {
    if (!search) return setPage({ options: [...first], more: firstMore });
    // 空的、或还是服务端已搜好的那个初值：用题上给的这一页，不再搜一遍
    if (!txt || (query && txt === query)) return setPage({ options: [...first], more: firstMore });
    let alive = true;
    const timer = window.setTimeout(() => void search(txt.trim(), 0).then((found) => alive && setPage(found), withReport(undefined, "guide-search")), 250);
    return () => { alive = false; window.clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [txt, firstKey]);
  // 选中而不在题目自带那一页里的（搜出来的）：把名字交出去存着，回来时照样显示名字
  const pickedKey = picked.join("\n");
  useEffect(() => {
    if (!onKnown) return;
    const listed = new Set(first.map((o) => o.code));
    onKnown(picked.filter((code) => !listed.has(code)).flatMap((code) => seen.current.get(code) ?? []));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pickedKey]);
  const more = () => {
    if (search && page.more && page.options.length <= shown + FIRST_ROWS) {
      void search(txt.trim(), page.options.length).then(
        (found) => setPage((before) => ({ options: [...before.options, ...found.options], more: found.more })), withReport(undefined, "guide-search"));
    }
    setShown((n) => n + FIRST_ROWS);
  };
  const visible = page.options.slice(0, shown);
  const listed = visible.map((o) => o.code);
  const pinned = picked.filter((code) => !listed.includes(code)).map((code) => seen.current.get(code) ?? { code });
  return { txt, setTxt, options: [...pinned, ...visible], more: page.options.length > shown || (!!search && page.more), loadMore: more, searched: !!txt };
}

/** 搜索框（选项多、服务端可搜的题）：打字即搜，结果替换下面的选项。 */
const SearchBox: FC<{ value: string; label: string; disabled?: boolean; onChange: (txt: string) => void }> = ({ value, label, disabled, onChange }) => (
  <div className="cc-guide-body">
    <Input data-slot="cc-guide-search" type="search" value={value} disabled={disabled} placeholder={t("search")} aria-label={`${t("search")} ${label}`}
      onChange={(event) => onChange(event.currentTarget.value)} />
  </div>
);

const MoreButton: FC<{ onClick: () => void }> = ({ onClick }) => (
  <Button type="button" variant="ghost" size="sm" className="self-start" data-slot="cc-guide-more" onClick={onClick}>
    {co.showMore}
  </Button>
);

/** 单选 / 多选：交回码（单选一个字符串，多选一组）。recommended：怎么办（how）的题后台推荐的那一项，带「推荐」徽章。 */
export const ChoiceField: FC<{
  options: readonly ChoiceItem[];
  more?: boolean;
  search?: SearchFn;
  multi: boolean;
  value: string | string[] | undefined;
  recommended?: string;
  /** 搜索框初值（题上的 query） */
  query?: string;
  /** 出不出搜索框（不给 = 有 search 就出）；只带 more 的题有 search 只为取下一页、不出框 */
  searchBox?: boolean;
  label: string;
  disabled?: boolean;
  /** 存着的选中项（名字）与它们变了时交出去（答了没交的存本机，`guide-run-card` 的 Asking） */
  known?: readonly ChoiceItem[];
  onKnown?: (rows: ChoiceItem[]) => void;
  onChange: (value: string | string[]) => void;
}> = ({ options, more = false, search, searchBox = !!search, multi, value, recommended, query, label, disabled, known, onKnown, onChange }) => {
  const picked = Array.isArray(value) ? value : value ? [value] : [];
  const found = useOptions(options, more, search, picked, query, known, onKnown);
  const toggle = (code: string) => {
    if (!multi) return onChange(code);
    onChange(picked.includes(code) ? picked.filter((c) => c !== code) : [...picked, code]);
  };
  return (
    <div className="flex min-w-0 flex-col" data-slot="cc-guide-choice">
      {search && searchBox && <SearchBox value={found.txt} label={label} disabled={disabled} onChange={found.setTxt} />}
      <ChoiceRows options={found.options} picked={picked} multi={multi} recommended={recommended} disabled={disabled} label={label} onToggle={toggle} />
      {found.searched && !found.options.length && <div className="cc-menu-label">{t("noResults")}</div>}
      {found.more && <MoreButton onClick={found.loadMore} />}
    </div>
  );
};

/** 金额多选带搜索（N4 连续录多行：搜物料、勾上、填数量）：勾过的行一直留在最上面。 */
export const SearchAmountsField: FC<{
  options: readonly AmountOption[];
  more?: boolean;
  search?: SearchFn;
  rows: readonly AmountRow[];
  zero?: boolean;
  qty?: boolean;
  maxRows?: number;
  searchBox?: boolean;
  label: string;
  disabled?: boolean;
  known?: readonly ChoiceItem[];
  onKnown?: (rows: ChoiceItem[]) => void;
  onChange: (rows: AmountRow[]) => void;
}> = ({ options, more = false, search, searchBox = !!search, rows, zero, qty, maxRows, label, disabled, known, onKnown, onChange }) => {
  const found = useOptions(options, more, search, rows.map((row) => row.code), "", known, onKnown);
  return (
    <div className="flex min-w-0 flex-col">
      {search && searchBox && <SearchBox value={found.txt} label={label} disabled={disabled} onChange={found.setTxt} />}
      <AmountsField options={found.options} rows={rows} zero={zero} qty={qty} maxRows={maxRows} disabled={disabled} onChange={onChange} />
      {found.searched && !found.options.length && <div className="cc-menu-label">{t("noResults")}</div>}
      {found.more && <MoreButton onClick={found.loadMore} />}
    </div>
  );
};

/** 交文件：列本对话已交过的文件（勾选），也可当场添加（传进本对话，勾上）；交回文件 id 列表。登记归这次引导由服务端在作答时做。 */
export const FileField: FC<{
  sessionId: string | null;
  value: readonly string[];
  label: string;
  disabled?: boolean;
  onChange: (ids: string[]) => void;
}> = ({ sessionId, value, label, disabled, onChange }) => {
  const [listed, setListed] = useState<{ id: string; filename: string }[]>([]);
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const pick = useRef<HTMLInputElement>(null);
  const source = useMemo(() => guideFiles(sessionId), [sessionId]);
  useEffect(() => {
    if (!source) return;
    let alive = true;
    void source.list().then((rows) => alive && setListed(rows), withReport(undefined, "guide-files"));
    return () => { alive = false; };
  }, [source]);
  const add = async (chosen: FileList | null) => {
    if (!source || !chosen?.length) return;
    setFailure("");
    setBusy(true);
    const ids = [...value];
    try {
      for (const file of Array.from(chosen)) {
        const refusal = refusalOf(file);
        if (refusal) { setFailure(refusal); continue; }
        const stored = await source.upload(file);
        setListed((rows) => [...rows.filter((row) => row.id !== stored.fileId), { id: stored.fileId, filename: stored.filename }]);
        if (!ids.includes(stored.fileId)) ids.push(stored.fileId);
      }
    } catch (err) {
      reportCaught(err, "guide-upload");
      setFailure(shownError(err));
    } finally {
      setBusy(false);
      onChange(ids);
    }
  };
  const toggle = (id: string) => onChange(value.includes(id) ? value.filter((v) => v !== id) : [...value, id]);
  return (
    <div className="cc-guide-body flex min-w-0 flex-col gap-(--cc-space-8)" data-slot="cc-guide-file">
      {listed.length > 0 && (
        <ChoiceRows options={listed.map((row) => ({ code: row.id, name: row.filename }))} picked={[...value]} multi label={label} files
          disabled={disabled || busy} onToggle={toggle} />
      )}
      <Input ref={pick} type="file" multiple accept={ACCEPT} hidden onChange={(event) => { void add(event.currentTarget.files); event.currentTarget.value = ""; }} />
      <Button type="button" variant="secondary" size="xs" className="w-fit" disabled={disabled || busy || !source} data-slot="cc-guide-add-file"
        onClick={() => pick.current?.click()}>
        {busy ? <Spinner /> : <PaperclipIcon />}
        {t("attach")}
      </Button>
      {failure && <Alert variant="destructive"><AlertDescription>{failure}</AlertDescription></Alert>}
    </div>
  );
};

/** 子题里的一张图（库存单逐行的物料图片）：选图或当场拍，传进本对话，交回文件 id；换一张就是移除后再选。 */
const PhotoField: FC<{
  sessionId: string | null;
  value: string;
  label: string;
  disabled?: boolean;
  onChange: (id: string) => void;
}> = ({ sessionId, value, label, disabled, onChange }) => {
  const [name, setName] = useState("");
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const pick = useRef<HTMLInputElement>(null);
  const source = useMemo(() => guideFiles(sessionId), [sessionId]);
  useEffect(() => {
    // 回到这一题（刷新、点「改」）：手上只有编号，名字从本对话的文件里认
    if (!source || !value || name) return;
    let alive = true;
    void source.list().then((rows) => alive && setName(rows.find((row) => row.id === value)?.filename ?? ""), withReport(undefined, "guide-files"));
    return () => { alive = false; };
  }, [source, value, name]);
  const add = async (file: File | undefined) => {
    if (!source || !file) return;
    const refusal = refusalOf(file);
    setFailure(refusal ?? "");
    if (refusal) return;
    setBusy(true);
    try {
      const stored = await source.upload(file);
      setName(stored.filename);
      onChange(stored.fileId);
    } catch (err) {
      reportCaught(err, "guide-upload");
      setFailure(shownError(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex min-w-0 flex-col gap-(--cc-space-8)" data-slot="cc-guide-photo" data-file={value || undefined}>
      <Input ref={pick} type="file" accept="image/*,.heic,.heif" hidden
        onChange={(event) => { void add(event.currentTarget.files?.[0]); event.currentTarget.value = ""; }} />
      {value ? (
        <Item size="sm">
          <ItemContent><ItemTitle>{name || label}</ItemTitle></ItemContent>
          <ItemActions>
            <Button type="button" variant="secondary" size="xs" disabled={disabled} onClick={() => { setName(""); onChange(""); }}>{t("removeFile")}</Button>
          </ItemActions>
        </Item>
      ) : (
        <Button type="button" variant="secondary" size="xs" className="w-fit" disabled={disabled || busy || !source} data-slot="cc-guide-add-photo"
          aria-label={`${t("attach")} ${label}`} onClick={() => pick.current?.click()}>
          {busy ? <Spinner /> : <PaperclipIcon />}
          {t("attach")}
        </Button>
      )}
      {failure && <Alert variant="destructive"><AlertDescription>{failure}</AlertDescription></Alert>}
    </div>
  );
};

/** 子题里的选项（一张卡里几组）：标准 RadioGroup / Checkbox 一行一项，不用问卷部件（问卷部件一题一组）。 */
const PlainChoices: FC<{
  options: readonly { code: string; name?: string }[];
  picked: readonly string[];
  multi: boolean;
  label: string;
  disabled?: boolean;
  onToggle: (code: string) => void;
}> = ({ options, picked, multi, label, disabled, onToggle }) => {
  const id = useId();
  if (!multi) {
    return (
      <RadioGroup aria-label={label} value={picked[0] ?? ""} disabled={disabled} onValueChange={onToggle}>
        {options.map((option) => (
          <Item key={option.code} size="sm" asChild>
            <label>
              <RadioGroupItem value={option.code} />
              <ItemContent><ItemTitle>{optionName(option)}</ItemTitle></ItemContent>
            </label>
          </Item>
        ))}
      </RadioGroup>
    );
  }
  return (
    <ItemGroup aria-label={label}>
      {options.map((option) => (
        <Item key={option.code} size="sm">
          <ItemMedia>
            <Checkbox id={`${id}-${option.code}`} checked={picked.includes(option.code)} disabled={disabled} onCheckedChange={() => onToggle(option.code)} />
          </ItemMedia>
          <ItemContent><ItemTitle><label htmlFor={`${id}-${option.code}`}>{optionName(option)}</label></ItemTitle></ItemContent>
        </Item>
      ))}
    </ItemGroup>
  );
};

/** 子题（N1a / N1b）：一组小题一次答，值 = {子题 key: 值}。 */
export const SubQuestionsField: FC<{
  /** 有图的子题才用得上 */ sessionId?: string | null;
  questions: readonly GuideSub[];
  value: Record<string, unknown>;
  disabled?: boolean;
  onChange: (value: Record<string, unknown>) => void;
}> = ({ sessionId = null, questions, value, disabled, onChange }) => {
  // 传图要等几秒，几行可以同时传：按最新的整组答案拼，不用点选那一刻的（后传完的会盖掉先传完的那一行）
  const latest = useRef(value);
  latest.current = value;
  return (
  <div className="cc-guide-body flex min-w-0 flex-col gap-(--cc-space-12)" data-slot="cc-guide-subs">
    {questions.filter((sub) => subApplies(sub, value)).map((sub) => {
      const set = (next: unknown) => {
        latest.current = { ...latest.current, [sub.key]: next };
        onChange(latest.current);
      };
      const current = value[sub.key];
      return (
        <div key={sub.key} className="flex min-w-0 flex-col gap-(--cc-space-4)" data-slot="cc-guide-subquestion" data-key={sub.key}>
          <div className="cc-askq-label">{sub.title}</div>
          {(sub.facts ?? []).map(shownText).filter(Boolean).map((fact) => <p key={fact} className="cc-askq-desc"><PlainText value={fact} /></p>)}
          {sub.input === "choice" || sub.input === "multi" ? (
            <PlainChoices options={sub.options ?? []} multi={sub.input === "multi"} label={sub.title} disabled={disabled}
              picked={Array.isArray(current) ? current : typeof current === "string" && current ? [current] : []}
              onToggle={(code) => {
                if (sub.input === "choice") return set(code);
                const list = Array.isArray(current) ? (current as string[]) : [];
                set(list.includes(code) ? list.filter((c) => c !== code) : [...list, code]);
              }} />
          ) : sub.input === "photo" ? (
            <PhotoField sessionId={sessionId} label={sub.title} disabled={disabled} value={typeof current === "string" ? current : ""} onChange={set} />
          ) : (
            <ValueField kind={sub.input} label={sub.title} disabled={disabled} value={typeof current === "string" ? current : ""} onChange={set} />
          )}
        </div>
      );
    })}
  </div>
  );
};
