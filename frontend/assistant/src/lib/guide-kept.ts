// 按表单的引导卡上答了还没交的那几题（12-22）：存本机（lib/managed-agents/drafts.ts 的 saveCard），切走对话、刷新后回来接着答。
// 只存人动过的。回来时只接「题还在、选项还在」的：题上给了全部选项的，已经没有的选项不接；带搜索 / 显示更多的题页面看不全，交的时候由
// 服务端核。跳过的题（值清空了）也算动过，照样记着。
import { type AmountRow } from "./guide-inputs";
import { type GuideDecided, type GuideQuestion, subsAnswered } from "./guide-run";

type Values = Record<string, unknown>;
export type KnownRow = { code: string; name?: string; note?: string; amount?: string; max?: string };
/** at：离开时在哪一题；values / decided：题的答、改过的已定项；known：选中的搜索结果（名字，回来时照样显示）。 */
export type KeptForm = { at: string; values: Values; decided: Values; known: Record<string, KnownRow[]> };

const plain = (raw: unknown): raw is Record<string, unknown> => !!raw && typeof raw === "object" && !Array.isArray(raw);

/** → 存下的样子；人什么都没动回 null（不存）。清空的值记成 null（JSON 里没有 undefined）。 */
export function packForm(form: KeptForm): KeptForm | null {
  if (!Object.keys(form.values).length && !Object.keys(form.decided).length) return null;
  return { ...form, values: Object.fromEntries(Object.entries(form.values).map(([key, value]) => [key, value ?? null])) };
}

/** 这一题的答现在还接不接得上：接得上回那个值，接不上回 null。 */
function still(question: GuideQuestion, value: unknown): unknown {
  if (question.input === "questions") return plain(value) && subsAnswered((question.questions ?? []).filter((sub) => sub.key in value), value) ? value : null;
  const whole = !question.search && !question.more && (question.options ?? []).length > 0;
  const has = (code: unknown) => !whole || question.options!.some((option) => option.code === code);
  if (question.input === "choice") return typeof value === "string" && has(value) ? value : null;
  if (question.input === "multi") return Array.isArray(value) ? value.filter(has) : null;
  if (question.input === "amounts" || question.input === "split") return Array.isArray(value) ? (value as AmountRow[]).filter((row) => plain(row) && has(row.code)) : null;
  if (question.input === "file") return Array.isArray(value) ? value : null;
  return typeof value === "string" ? value : null;
}

/** 读回来的 → 这张卡此刻接得上的；没有、坏数据回 null。 */
export function keptForm(raw: unknown, questions: readonly GuideQuestion[], decided: readonly GuideDecided[]): KeptForm | null {
  if (!plain(raw) || !plain(raw.values) || !plain(raw.decided)) return null;
  const values: Values = {};
  for (const question of questions) {
    if (!(question.key in raw.values)) continue;
    const before = raw.values[question.key];
    if (before === null) {
      values[question.key] = undefined;   // 人清空 / 跳过的
      continue;
    }
    const value = still(question, before);
    if (value !== null) values[question.key] = value;
  }
  const old = raw.decided;
  const changed = Object.fromEntries(decided.filter((item) => item.key in old).map((item) => [item.key, old[item.key]]));
  return { at: typeof raw.at === "string" ? raw.at : "", values, decided: changed, known: plain(raw.known) ? (raw.known as Record<string, KnownRow[]>) : {} };
}
