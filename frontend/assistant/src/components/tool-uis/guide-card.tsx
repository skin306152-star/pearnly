// 引导卡（工具 pearnly_guide，CC 引导式录入第 1 期；评估 docs/work/2026-11-12-cc-guided-entry.md 6.2、10.1）：写入前要人定的事由服务端出题，
// 这里只照卡渲染、交回答案，不出题、不拼选项、不翻译（题目、选项、来源的文字服务端按本轮语言出好，放在调用的输入 card 里）。
// 标准组件库：Card + Questionnaire（一题一页、第 n 项共 m 项、跳过 / 下一步 / 提交）+ Badge（推荐）+ Collapsible（已定 n 项，展开可改）。
// 三档（服务端定）：怎么录的题推荐项预选（defaultChecked），点「提交」才算；做不做的题不预选；已定的不出题、收进「已定 n 项」。
// 交回：[{key, value}]（跳过的题不交；已定项只交改过的），随「允许」交给服务端（sessions.confirm → toolrun.decide → guide_tool）。

import type { ToolCallMessagePartComponent } from "@assistant-ui/react";
import { ChevronDownIcon, ChevronRightIcon } from "lucide-react";
import { type FC, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Item, ItemContent, ItemDescription, ItemTitle } from "@/components/ui/item";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { ConnectReasons } from "@/components/connect-button";
import { co, guide, steps } from "@/i18n";
import { codeText, isMarkerCode } from "./operator-words";
import type { CardPart } from "@/lib/approval-card";
import { reportCaught, withReport } from "@/lib/caught";
import { keptDecided } from "@/lib/guide-kept";
import { loadCard, saveCard } from "@/lib/managed-agents/drafts";
import { fetchGuideCard } from "@/lib/guide";
import type { DocReason } from "@/lib/guide-run";
import { getSessionController } from "@/lib/managed-agents/session-controller";
import { useToolLabels } from "@/lib/tool-labels";
import { AskCard, askPhase } from "./ask-card";
import { CardFrame, CardLine } from "./card-frame";
import { conditionOf, distinctLabels, isMarkerOption, keepOrder, LONG_LIST, LONG_SHOWN, resultFrom, type AskQuestion, type AskResult, type AskState, type AskWhen } from "./ask-shared";
import { useSessionId } from "./operator-card";

export { GUIDE_TOOL } from "./guide-shared";

export type GuideOption = { code: string; label?: string; name?: string; note?: string; recommended?: boolean; hint?: boolean;
  /** 对方档上写给人看的编号（ERP 客户档：Express 客户编码，code 是记录号；空 = 不写编号） */ ref?: string;
  /** 选它还要填一个数，交「码:数」（A3 四题 11-16） */ entry?: { input: "number"; min_exclusive?: string } };
export type GuideQuestion = {
  key: string;
  kind: string;
  tier: "how" | "whether";
  title?: string;
  title_params?: { label?: string; count?: number };
  count?: number;
  options?: GuideOption[];
  preselected?: string;
  /** 允许自己填（卡上这一题末尾出「其他」，服务端定） */
  free?: boolean;
  /** 这题涉及的单据（大列表题按第一张定账套去服务端搜） */
  docs?: string[];
  /** 大列表题：「其他」去服务端搜这一类（科目 / 物料 / 对方…，`write_precheck.api.search`），选中交编码 */
  search?: string;
  /** 这一题的「新建」写不进 Express（MR.ERP、没接账本，服务端定）：下面不出「允许负库存」勾选（12-18） */
  no_negallow?: boolean;
  /** 题下那一行（提问重做 12-16，服务端按本轮语言给）：对方 · 这一行「数量 × 单价」· 管多久 */
  detail?: string;
  /** 描述句（用户 12-17，服务端按本轮语言给）：卡片左上角，取代题名 */
  prompt?: string;
  /** 原件地址与说法（服务端给） */
  original?: { url: string; label: string };
  /** 源题（产品标 drives）：答了它别的题要按这个答重判，卡上当场补出依赖题（车 2） */
  drives?: boolean;
  /** 另一题答成这个值才问（费用科目等物料题答「记费用」，12-22）；服务端把它排在那题后面 */
  when?: AskWhen;
};
export type GuideDecided = { key: string; kind: string; title?: string; label?: string; value: string; value_label?: string; source_label?: string; options?: GuideOption[] };
/** act / act_reasons：写不了、要人去连接账套的（没有账套这类，服务端 guide.documents.card_for 定，同引导运行的卡）：卡上那几行带「连接」 */
export type GuideCardData = { questions: GuideQuestion[]; decided: GuideDecided[]; act?: "connect"; act_reasons?: DocReason[] };
/** negallow：存货题答「新建」时下面那个勾选（「允许负库存」，12-17）勾没勾，Y / N 随这一题交 */
export type GuideAnswer = { key: string; value: string; negallow?: "Y" | "N" };
/** 存货题「新建」的编码（同服务端 `write_precheck.contracts.NEW_ITEM`）：选它时下面跟「允许负库存」勾选，默认不勾 */
const NEW_ITEM = "__new__";
const offersNegallow = (question: GuideQuestion, code: string | undefined) => question.kind === "item" && code === NEW_ITEM && !question.no_negallow;

/** 调用的输入 → 卡（读不出回空卡）。 */
export function guideCardOf(args: unknown): GuideCardData {
  const card = (args as { card?: Partial<GuideCardData> } | null)?.card;
  return { questions: Array.isArray(card?.questions) ? card.questions : [], decided: Array.isArray(card?.decided) ? card.decided : [],
    ...connectOf(card) };
}

/** 卡上 / 不用问的结果里要人去连接账套的那几组（只认 act connect 且有组的）。 */
function connectOf(found: Partial<Pick<GuideCardData, "act" | "act_reasons">> | null | undefined): Pick<GuideCardData, "act" | "act_reasons"> {
  const reasons = found?.act === "connect" && Array.isArray(found.act_reasons) ? found.act_reasons.filter((r) => r && Array.isArray(r.docs)) : [];
  return reasons.length ? { act: "connect", act_reasons: reasons } : {};
}

/** 选项上显示的字：服务端翻好的 label，主档选项是名称（对方档照 Express 里看到的「代码 · 名称」，同税号几个档名称常一样），
 * 都没有用编码。 */
export const optionText = (option: GuideOption, kind = "") =>
  option.label || (option.name && kind === "party" && partyCode(option) ? `${partyCode(option)} · ${option.name}` : option.name)
  || codeText(option.code, kind);
/** 对方档选项上写的编号（同服务端 `guide.documents._option_label`，D-110）：带 ref 的写 ref（ERP 客户档的 Express 编码，code 是记录号），
 *  否则写 code；标记码（@any、__new__）与名称相同的不写 */
const partyCode = (option: GuideOption) => {
  const shown = shownCode(option);
  return shown !== option.name ? shown : "";
};
/** 选项上能给人看的编号：带 ref 的是 ref，否则 code；标记码不算 */
const shownCode = (option: GuideOption) => {
  const shown = option.ref !== undefined ? option.ref ?? "" : option.code;
  return shown && !isMarkerCode(shown) ? shown : "";
};
/** 已定项显示的值：服务端的说法，没有就取选项上的字，再没有按编码翻（`codeText`，不露 `__new__` / `@record`）。 */
export const decidedText = (item: GuideDecided) => {
  const found = item.options?.find((option) => option.code === item.value);
  return item.value_label || (found ? optionText(found, item.kind) : codeText(item.value, item.kind));
};

/** 默认勾选哪个选项：只有「怎么录」的题、且是服务端给的预选值；「做不做」的题一个都不选。 */
export const preselectOf = (question: GuideQuestion) =>
  question.tier === "how" && (question.options ?? []).some((o) => o.code === question.preselected) ? question.preselected ?? "" : "";

/** 表单值 → 交回的答案：没跳过、有值的题；已定项只交改过的。 */
export function answersFrom(card: GuideCardData, values: Record<string, string>, skipped: ReadonlySet<string>): GuideAnswer[] {
  const asked = card.questions
    .filter((q) => !skipped.has(q.key))
    .map((q) => ({ key: q.key, value: values[q.key] || "" }))
    .filter((a) => a.value);
  const changed = card.decided
    .filter((d) => values[`decided:${d.key}`] && values[`decided:${d.key}`] !== d.value)
    .map((d) => ({ key: d.key, value: values[`decided:${d.key}`] }));
  return [...asked, ...changed];
}

/** 工具结果正文里答了几项（读不出回 null）；不用问的结果另带要人去连接账套的那几组（connectOf）。 */
function answeredCount(result: unknown): ({ status: string; answered: number } & Pick<GuideCardData, "act" | "act_reasons">) | null {
  if (result === undefined || result === null) return null;
  const text = typeof result === "object" && "text" in (result as object) ? String((result as { text: unknown }).text) : String(result);
  // 结果还没到全（补拉时先给空正文）：当作还没有，不解析、不报错（11-16 实验栈：手机格偶发 Unexpected end of JSON input）
  if (!text.trim()) return null;
  try {
    const parsed = JSON.parse(text) as { status?: string; answered?: number } & Partial<Pick<GuideCardData, "act" | "act_reasons">>;
    return { status: String(parsed.status ?? ""), answered: Number(parsed.answered ?? 0), ...connectOf(parsed) };
  } catch (caughtError) {
    reportCaught(caughtError, "guide-result");
    return null;
  }
}

/** 服务端没出卡（不用问，``nothing_to_ask``）：对话里不画这张卡；只有要人去连接账套的（没有账套这类）画那几行与「连接」
 *  （GuideConnectCard，同引导运行的卡，12-05）。 */
export const nothingAsked = (result: unknown) => answeredCount(result)?.status === "nothing_to_ask";

/** 一次给的单太多、服务端叫 CC 分批再来（``too_many``，M9）：这次没出卡，不画。 */
export const askedTooMany = (result: unknown) => answeredCount(result)?.status === "too_many";

/** 不用问、但有要人去连接账套的：卡头「账套」，下面一组一行（原因 · 张数 ·「连接」）。 */
export const GuideConnectCard: FC<{ reasons: readonly DocReason[] }> = ({ reasons }) => (
  <CardFrame title={co.accountSets} slot="cc-guide-card" attrs={{ "data-phase": "connect" }}>
    <ConnectReasons reasons={reasons} />
  </CardFrame>
);

/** 带 ``files`` 的调用（用户上传的票据，服务端开这项业务的单据引导并当场交识别，回 opened / refused）：这次调用本身没有卡，
 *  题卡、复核都在对话里的引导卡上，这里不画（11-30 testerp 副本：画成一行空的「已答 0 项」）。 */
export const filesHanded = (args: unknown) => {
  const files = (args as { files?: unknown } | null | undefined)?.files;
  return Array.isArray(files) && files.length > 0;
};

const Decided: FC<{ items: GuideDecided[]; changed?: Record<string, string>; disabled: boolean; open?: boolean; onChange?: (key: string, value: string) => void }> = ({
  items,
  changed = {},
  disabled,
  open,
  onChange,
}) => {
  const [shown, setShown] = useState(!!open);
  if (!items.length) return null;
  return (
    <Collapsible open={shown} onOpenChange={setShown}>
      <CollapsibleTrigger asChild>
        <Button variant="ghost" size="sm" type="button">
          {shown ? <ChevronDownIcon /> : <ChevronRightIcon />}
          {guide.decided(items.length)}
        </Button>
      </CollapsibleTrigger>
      <CollapsibleContent>
        {items.map((item) => (
          <Item key={item.key} size="sm">
            <ItemContent>
              <ItemTitle>{item.title || item.label}</ItemTitle>
              {item.options?.length ? (
                <NativeSelect value={changed[item.key] ?? item.value} disabled={disabled} aria-label={item.title || item.label}
                  onChange={(event) => onChange?.(item.key, event.currentTarget.value)}>
                  {item.options.map((option) => (
                    <NativeSelectOption key={option.code} value={option.code}>
                      {optionText(option, item.kind)}
                    </NativeSelectOption>
                  ))}
                </NativeSelect>
              ) : (
                <ItemDescription>{decidedText(item)}</ItemDescription>
              )}
              {item.source_label ? <ItemDescription>{item.source_label}</ItemDescription> : null}
            </ItemContent>
          </Item>
        ))}
      </CollapsibleContent>
    </Collapsible>
  );
};

/** 服务端的卡 → 提问卡的题（同一个组件 AskCard，用户 11-13：两张卡必须同一种版式）。推荐项标 recommended（徽章、默认选中，只有「怎么录」的题）；
 *  说明行是服务端给的；「其他」只在服务端标了 free 的题出；题目下一行写这一题管哪家几张。 */
/** 一题各选项显示的字：同名的补上区分（`distinctLabels`），出题与对回答案同用这一份。 */
function optionTexts(question: GuideCardData["questions"][number]): string[] {
  const options = question.options ?? [];
  // 同名补的也是给人看的编号（带 ref 的写 ref；ERP 记录号、标记码不补，退回序号，D-110）
  return distinctLabels(options.map((option) => optionText(option, question.kind)), options.map(shownCode));
}

/** 没有服务端搜索、不许自己填、选项超过 :data:`LONG_LIST` 项的固定列表（仓库 100 多个仓位）：只列前几项，其余在「其他」里就地找。 */
const longFixed = (question: GuideCardData["questions"][number]) =>
  !question.search && !question.free && (question.options ?? []).length > LONG_LIST;

export function askQuestionsOf(card: GuideCardData, company = "", session = ""): AskQuestion[] {
  const drawn = card.questions.map((question): AskQuestion => {
    const label = question.title_params?.label ?? "";
    const preselect = preselectOf(question);
    const texts = optionTexts(question);
    const options = (question.options ?? []).map((option, i) => ({
      label: texts[i]!,
      value: option.code,
      ...(option.note ? { description: option.note } : {}),
      ...(option.code === preselect ? { recommended: true } : {}),
      ...(option.hint && option.code !== preselect ? { hint: true } : {}),  // 历史推荐：标「推荐」、不选中（12-17）
      ...(option.entry ? { entry: option.entry } : {}),
      ...(offersNegallow(question, option.code) ? { check: guide.negallow } : {}),
    }));
    // 推荐项排第一（AskCard 按第一个是不是推荐项定默认选中）；大的固定列表历史推荐也排到前面，只列前几项
    options.sort((a, b) => Number(!!b.recommended) - Number(!!a.recommended));
    const long = longFixed(question);
    if (long) options.sort((a, b) => Number(!!b.recommended || !!b.hint) - Number(!!a.recommended || !!a.hint));
    const count = question.count ?? 1;
    // 说明就是题目本身的（仓库题的说明是「仓库」）只管一张时不再写第二遍：11-22 测试环境「仓库」下面又一行「仓库」
    const same = !!question.title && label.trim().toLocaleLowerCase() === question.title.trim().toLocaleLowerCase();
    return {
      id: question.key,
      ...(question.drives ? { drives: true } : {}),
      question: question.title || label,
      header: question.title || label,
      // 大列表只列前几项；新建 / 只记账这类固定动作一直列出（带的勾选框只在列出的项上）
      options: long ? [...options.filter((o) => !isMarkerOption(o.value)).slice(0, LONG_SHOWN), ...options.filter((o) => isMarkerOption(o.value))] : options,
      required: true,  // 写账要人选的题必选、不出「跳过」（提问重做 12-16 用户）
      ...((question.title && label && !(same && count <= 1)) || question.detail
        ? { subtitle: [question.title && label && !(same && count <= 1) ? (count > 1 ? guide.documents(label, count) : label) : "",
          question.detail ?? ""].filter(Boolean).join(" · ") } : {}),
      ...(question.original?.url ? { original: question.original } : {}),
      ...(question.prompt ? { prompt: question.prompt } : {}),
      ...(question.search && company ? { search: { company, doc_id: question.docs?.[0] ?? "", kind: question.search, ...(session ? { session } : {}) } } : {}),
      // 已有「选它填一个数」的选项（出库成本填单位成本）时，自己填的就在那一项里，不再另出「其他」（12-22）
      ...((question.free && !options.some((o) => "entry" in o)) || (question.search && company) || long ? {} : { noOther: true }),
      // 「其他」里只认选中的那一项（服务端搜出来的、或大列表里就地找到的），只打了字不算答了（12-19 真机：打「5」不选，「提交」就亮）
      ...(!question.free && ((question.search && company) || long) ? { pickOnly: true } : {}),
      ...(long ? { choices: (question.options ?? []).flatMap((option, i) => isMarkerOption(option.code) ? [] : [{ code: option.code, name: texts[i]! }]) } : {}),
    };
  });
  // 带条件的题：它等的题排在前面、选项里有那个值才挂条件，否则照常问（同 ask-shared.withConditions）
  return drawn.map((q, i) => ({ ...q, ...conditionOf(card.questions[i]!.when, i, (key) => card.questions.findIndex((other) => other.key === key),
    (at, value) => drawn[at]!.options.find((option) => option.value === value)?.label) }));
}

/** 提问卡交回的答（按题序）→ 服务端要的 [{key, value}]：跳过的不交；选项按编码；允许自己填的题「其他」交填的字。 */
export function guideAnswersOf(card: GuideCardData, result: AskResult): GuideAnswer[] {
  const out: GuideAnswer[] = [];
  card.questions.forEach((question, index) => {
    const answer = result.answers[index];
    if (!answer || answer.skipped || answer.not_asked) return;
    // 按出题时的字对回选项（同名的出题时已补上区分，`optionTexts`；12-18 真机 B：同名两份账套点第 2 项记成第 1 项）
    // 按点中项自己的键（出题时 value 就是选项编码）取；没带键的旧答案才按字对回
    const texts = optionTexts(question);
    const keyed = answer.values?.[0];
    const at = keyed ? (question.options ?? []).findIndex((option) => option.code === keyed)
      : texts.findIndex((text) => answer.labels.includes(text));
    // 大的固定列表在「其他」里就地找到的：按它的编码对回那一项（同列出来的项一样交）
    const found = at < 0 && answer.code && longFixed(question) ? (question.options ?? []).findIndex((option) => option.code === answer.code) : -1;
    const pos = at >= 0 ? at : found;
    const picked = pos >= 0 ? (question.options ?? [])[pos] : undefined;
    // 大列表题在「其他」里从服务端搜出来选的交编码；允许自己填的题交填的字
    // 带 entry 的选项交「码:数」（光交码服务端拒）
    const entered = picked?.entry ? answer.entries?.[texts[pos]!] : undefined;
    const value = picked ? (picked.entry ? (entered ? `${picked.code}:${entered}` : "") : picked.code)
      : (question.search && answer.code ? answer.code : question.free ? (answer.other ?? "").trim() : "");
    if (value && picked && offersNegallow(question, picked.code)) {
      // 勾选按选项的键（编码）交回，不按显示文字（12-18）
      out.push({ key: question.key, value, negallow: answer.checks?.[picked.code] ? "Y" : "N" });
    } else if (value) out.push({ key: question.key, value });
  });
  return out;
}

/** 填数字停手多久才重判。 */
export const TYPING_MS = 600;
/** 卡上换成新的整张题：题的次序照 `keepOrder`，其余照新的。 */
export const nextCard = (shown: GuideCardData, next: GuideCardData): GuideCardData =>
  ({ ...next, questions: keepOrder(shown.questions, next.questions) });

/** 卡片本体（页面与展示页共用）：就是提问卡 AskCard，加上「已定 n 项」附加区。phase answered 只剩一行；cancelled 写「已取消」。 */
export const GuideCardBody: FC<{
  card: GuideCardData;
  /** 大列表题去服务端搜要按公司（调用参数里的 company） */
  company?: string;
  /** 在哪段对话里：大列表题搜的是本对话账套的主档，不是票上原来的去向（D-201） */
  session?: string;
  phase: "ask" | "answered" | "cancelled" | "expired" | "ended";
  answered?: number | null;
  busy?: boolean;
  /** 「已定 n 项」一开始就展开（展示页截图用；对话里默认收起）。 */
  decidedOpen?: boolean;
  /** 一开始停在第几题（展示页截图用）。 */
  startAt?: number;
  /** 自己带外框（默认）；嵌在别的卡里（代录卡头下面）时 false */
  framed?: boolean;
  /** 这次作答没办成的原因（服务端翻好的字 / 出错），写在卡上 */
  failure?: string;
  /** 点了源题、还没交：按卡上此刻的答只读重判（车 2「开始前一次判全」）。回整张新题卡就地换上（新出的题插在后面、作废的题连答案拿掉，
   *  不提交、不换卡）；回 null 不变。不给的卡（工具卡）不重判。 */
  peek?: (answers: GuideAnswer[]) => Promise<GuideCardData | null>;
  onSubmit: (answers: GuideAnswer[]) => void;
  /** 答了还没交的存本机用的号（`AskCard` 的 keep） */
  keep?: { card: string; version: number };
}> = ({ card, company, session, phase, answered, busy, decidedOpen, startAt, framed = true, failure = "", peek, onSubmit, keep }) => {
  // 卡上此刻的题：一开始是服务端出的卡，点了源题按重判换成新的整张（同一张卡、同一个版本，答案按题的键接回，`carryStates`）
  const [live, setLive] = useState(card);
  const [rejudge, setRejudge] = useState(false);   // 人点过源题（卡上的题是按暂答重判过的）
  // 按卡的内容认「服务端换了卡」：调用方每次渲染都会新建同样内容的卡对象（`guideCardOf`），按对象比会在对话来新消息、
  // 忙闲切换时把重判补出的题打回原卡、丢掉依赖题的答
  const cardKey = JSON.stringify(card);
  const [base, setBase] = useState(cardKey);
  // 卡按同一版换了新（账套名单变了，12-22）：人已点过源题的，新卡先按那时的答重判一次再换上，补出来的题和它们的答不丢
  const [stale, setStale] = useState(0);
  if (base !== cardKey) {
    setBase(cardKey);
    if (peek && rejudge) setStale(stale + 1);
    else setLive(nextCard(live, card));
  }
  const questions = useMemo(() => askQuestionsOf(live, company, session), [live, company, session]);
  const fresh = useRef(card);
  fresh.current = card;
  useEffect(() => {
    if (!stale || !peek) return;
    const seq = ++peeking.current.seq;
    setJudging(true);
    void peek(JSON.parse(peeking.current.sent || "[]") as GuideAnswer[]).then(
      (next) => { if (seq === peeking.current.seq) { setJudging(false); setLive((now) => nextCard(now, next ?? fresh.current)); } },
      (err) => { if (seq === peeking.current.seq) { setJudging(false); setLive((now) => nextCard(now, fresh.current)); } reportCaught(err, "guide-peek"); },
    );
    // 只在卡换了时重判一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stale]);
  // 「已定」里改过的：同答了没交的一起存本机，切走、刷新后回来还是改过的值（选项已经没有的不接）
  const decidedAs = keep ? `${keep.card}+decided` : "";
  const version = keep?.version ?? 0;
  const [edited, setEdited] = useState<unknown>(() => (decidedAs ? loadCard(decidedAs, version) : null));
  const changed = keptDecided(edited, live.decided);
  const editDecided = (key: string, value: string) => {
    const next = { ...changed, [key]: value };
    setEdited(next);
    saveCard(decidedAs, version, next);
  };
  // 重判在途：排在后面的才算（前一次的回包晚到不换上）；同样的答不重判；在途时不让交（交了也是按旧卡）
  const peeking = useRef({ seq: 0, sent: "" });
  const [judging, setJudging] = useState(false);
  // 正在填数字的题停手才重判：每打一位就判，「12」打到「1」时会按 1 判出多余的题
  const typing = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(typing.current), []);
  const onAnswer = (states: readonly AskState[], at: number) => {
    if (!peek || !questions[at]?.drives) return;
    const given = guideAnswersOf(live, resultFrom(questions, states));
    const sent = JSON.stringify(given);
    if (sent === peeking.current.sent) return;
    clearTimeout(typing.current);
    const seq = ++peeking.current.seq;
    peeking.current.sent = sent;
    setRejudge(true);
    setJudging(true);
    const filling = questions[at]!.options.some((o) => o.entry && states[at]?.labels.includes(o.label));
    if (filling) typing.current = setTimeout(() => judge(given, seq), TYPING_MS);
    else judge(given, seq);
  };
  const judge = (given: GuideAnswer[], seq: number) => {
    if (!peek || seq !== peeking.current.seq) return;
    void peek(given).then(
      (next) => {
        if (seq !== peeking.current.seq) return;
        setJudging(false);
        if (next) setLive((now) => nextCard(now, next));
      },
      (err) => {
        if (seq !== peeking.current.seq) return;
        setJudging(false);
        peeking.current.sent = "";
        reportCaught(err, "guide-peek");
      },
    );
  };
  // 已结束、不说结果（执行记录是不认识的状态）：不画空框，同允许卡收起
  if (phase === "ended") return null;
  if (phase !== "ask") {
    // 一行态走共用骨架（card-frame.tsx CardLine）：头是这张卡问过的题，下面一行已答几项 / 已取消
    return (
      <CardLine slot="cc-guide-card" attrs={{ "data-phase": phase }} phase={phase === "answered" ? "answered" : "cancelled"}
        title={questions.map((q) => q.header || q.question).join(" · ")}
        answer={phase === "answered" ? guide.answered(answered ?? 0) : phase === "expired" ? guide.expired : steps.cancelled} />
    );
  }
  const submit = (result: AskResult) => {
    const decided = live.decided
      .filter((item) => changed[item.key] && changed[item.key] !== item.value)
      .map((item) => ({ key: item.key, value: changed[item.key]! }));
    onSubmit([...guideAnswersOf(live, result), ...decided]);
  };
  return (
    <div data-slot="cc-guide-card" data-phase={phase}>
      <AskCard
        questions={questions}
        preselect={false}
        framed={framed}
        phase="ask"
        busy={!!busy}
        waiting={judging}
        failure={failure}
        onSubmit={submit}
        onAnswer={peek ? onAnswer : undefined}
        status={false}
        startAt={startAt}
        keep={keep}
        extra={
          <>
            <Decided items={live.decided} changed={changed} disabled={!!busy} open={decidedOpen} onChange={editDecided} />
            <ConnectReasons reasons={live.act_reasons} busy={!!busy} />
          </>
        }
      />
    </div>
  );
};

const GUIDE_CARD_RETRIES = 5;
const GUIDE_CARD_RETRY_MS = 800;

/** 工具 pearnly_guide 的卡片：同 ask_user，调用登记成等人作答；「提交」= 对话的「允许」带上答案。 */
export const GuideCard: ToolCallMessagePartComponent = (props) => {
  const part = props as unknown as CardPart & { approval?: { id: string; failure?: string; sending?: boolean } };
  const argsKey = JSON.stringify(props.args ?? null);
  const fromArgs = useMemo(() => guideCardOf(JSON.parse(argsKey)), [argsKey]);
  const sessionIdForCard = useSessionId();
  const useId = part.approval?.id ?? (props as { toolCallId?: string }).toolCallId ?? "";
  // 页面拿到的调用参数是模型给的单据；卡由服务端出卡前存在执行记录里，按本人本对话这一次调用取（assistant.api.guide_card）
  const [stored, setStored] = useState<GuideCardData | null>(null);
  // 服务端先出卡、存进执行记录，再回「等作答」（页面这时才挂上 approval）：等 approval 出现再取；取到空卡（记录还没读到）隔一会儿再取几次
  const gated = !!part.approval;
  useEffect(() => {
    if (fromArgs.questions.length || fromArgs.decided.length || !sessionIdForCard || !useId || !gated) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const fetchCard = (left: number) => {
      void fetchGuideCard(sessionIdForCard, useId).then(
        (out) => {
          if (!alive) return;
          const found = guideCardOf(out);
          if (found.questions.length || found.decided.length || left <= 0) setStored(found);
          else timer = setTimeout(() => fetchCard(left - 1), GUIDE_CARD_RETRY_MS);
        },
        withReport(undefined, "guide-card"),
      );
    };
    fetchCard(GUIDE_CARD_RETRIES);
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
  }, [fromArgs, sessionIdForCard, useId, gated]);
  const card = fromArgs.questions.length || fromArgs.decided.length ? fromArgs : (stored ?? fromArgs);
  const labels = useToolLabels();
  const sessionId = useSessionId();
  const [sent, setSent] = useState<number | null>(null);
  const phase = askPhase(part, labels);
  const submit = (answers: GuideAnswer[]) => {
    if (!sessionId || !part.approval) return;
    setSent(answers.length);
    getSessionController(sessionId).respondToApproval(part.approval.id, true, undefined, answers);
  };
  const result = answeredCount(props.result);
  if (filesHanded(props.args) || askedTooMany(props.result)) return null;
  if (result?.status === "nothing_to_ask") return result.act_reasons?.length ? <GuideConnectCard reasons={result.act_reasons} /> : null;
  return (
    <GuideCardBody
      session={sessionId ?? ""}
      card={card}
      company={String((props.args as { company?: unknown } | undefined)?.company ?? "")}
      phase={phase ?? "ask"}
      answered={result?.answered ?? sent}
      busy={phase === null || !!part.approval?.sending || (phase === "ask" && !card.questions.length && !card.decided.length)}
      onSubmit={submit}
      keep={useId ? { card: `tool:${useId}`, version: 0 } : undefined}
    />
  );
};
