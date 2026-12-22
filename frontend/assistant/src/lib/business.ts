// 本对话业务（输入框上方的业务菜单，引导式录入第 1 期；服务端 pearnly_core.assistant.guided / sessions.set_business）。
//   清单 GET businesses() → {chat: [...], operator: [...]}：这个产品 × 这个模式真能做的业务（产品 hooks 声明），只读一次
//   当前 会话摘要带 business（侧栏列表读到时记下，noteBusiness）；本页选了先按本页显示
//   改   POST business(session_id, business)；还没有会话的新建页先记在本页（draft），会话建好后补交（useBusinessCarry，from_start）
//   请交票据 选了业务，页面在对话里画一句「请上传…」（不进模型上下文；模型从每条消息的系统说明知道，contracts.business_note）：
//        选的时刻（business_at）之后用户还没交过文件（收款：还没说过话）才出，promptOf
import { useEffect } from "react";
import { create } from "zustand";
import { get, post } from "@/lib/frappe";
import { guide, op } from "@/i18n";
import { withReport } from "./caught";
import { useLedgers } from "./conversation-ledger";
import { noteOperator, useProjects } from "./managed-agents/projects";

export type Business = string;
/** 清单（服务端 api.businesses，S1）：两种模式各能做的业务、按表单走的业务；菜单字（已按本页语言翻好）、图标（声明 ICONS 里的 lucide 名）、顺序。
 *  labels / icons / order 是 S1 要加的（引擎窗口 11-16 答复），没带时退回第 1 期写死的三个。 */
export type Offered = {
  chat: Business[]; operator: Business[];
  /** 按表单走的业务：点了开一次引导运行（guide_start） */ forms?: string[];
  labels?: Record<string, string>; icons?: Record<string, string>; order?: Record<string, number>;
  /** 带 project 取时：这家公司不能代录（账本是 MR.ERP，12-22） */ no_operator?: boolean;
};


type State = { offered: Offered | null; bySession: Record<string, string>; atBySession: Record<string, number>; draft: string;
  draftAt: number;
  /** 按这段对话公司的账本种类过滤过的菜单（businesses(session_id)，A1 11-19）；key = 公司|账套，换了就重取 */
  forSession: Record<string, { key: string; offered: Offered }>;
  /** 新建页按首页下巴里选的公司过滤过的菜单（businesses(project)，12-02 真机：选了 Express 公司「…」里仍没有库存四项）；按公司记 */
  forProject: Record<string, Offered> };
export const useBusiness = create<State>(() => ({ offered: null, bySession: {}, atBySession: {}, draft: "", draftAt: 0, forSession: {},
  forProject: {} }));

/** 服务端的时刻（RFC3339，空 = 从会话开头算）→ 毫秒；读不出当 0（从开头算，宁可少出一句）。 */
const msOf = (value: string | undefined) => {
  const at = value ? new Date(value).getTime() : 0;
  return Number.isFinite(at) ? at : 0;
};

const shapeOf = (out: Offered | null | undefined): Offered => ({ chat: out?.chat ?? [], operator: out?.operator ?? [], forms: out?.forms ?? [],
  labels: out?.labels ?? {}, icons: out?.icons ?? {}, order: out?.order ?? {} });

let loading: Promise<void> | null = null;
/** 读一次这个产品能做的业务（读不到当没有，不出菜单）。 */
export function loadOffered(): Promise<void> {
  loading ??= get<Offered>("businesses")
    .then((out) => useBusiness.setState({ offered: shapeOf(out) }))
    .catch(withReport(() => useBusiness.setState({ offered: { chat: [], operator: [] } }), "business-offered"));
  return loading;
}

/** 这段对话的菜单：带对话号取（服务端按它公司的账本种类过滤：不在声明 ledgers 里的不出，公司没接账本一项都不出，没挂公司不过滤）。
 *  取不到（服务端还不认这个参数、断网）就用全产品那份，不报错。 */
function loadOfferedFor(sessionId: string, key: string) {
  void get<Offered>("businesses", { session_id: sessionId })
    .then((out) => useBusiness.setState((s) => ({ forSession: { ...s.forSession, [sessionId]: { key, offered: shapeOf(out) } } })))
    .catch(() => undefined);
}

/** 新建页（还没有对话号）的菜单：带首页选的公司取（服务端核过本人能用，按它的账本种类过滤；不能用当没选）。取不到照用没选公司的那份
 *  （出错照常上报）。 */
export function loadOfferedForProject(project: string): Promise<void> {
  return get<Offered>("businesses", { project })
    .then((out) => {
      noteOperator([{ id: project, ok: !out?.no_operator }]);
      useBusiness.setState((s) => ({ forProject: { ...s.forProject, [project]: shapeOf(out) } }));
    })
    .catch(withReport(() => undefined, "business-offered-project"));
}

/** 菜单用的清单：有对话号时用这段对话过滤过的（公司|账套 变了就重取，取到之前先用上一份）；新建页选了公司用按这家公司过滤过的
 *  （换公司即时重取），没选公司用不带公司的那份（只有不挑账本的业务）。 */
export function useOffered(sessionId: string | null): Offered | null {
  const project = useProjects((s) => (sessionId ? s.filings[sessionId]?.project : s.draft.project) ?? "");
  const ledger = useLedgers((s) => (sessionId ? s.views[sessionId]?.current : "") ?? "");
  const key = `${project}|${ledger}`;
  const all = useBusiness((s) => s.offered);
  const own = useBusiness((s) => (sessionId ? s.forSession[sessionId] : undefined));
  // 新建页按公司取到的那份；第一句刚建好对话、这段对话的还没取到时也先用它（同一家公司），不闪回没选公司的那份
  const drafted = useBusiness((s) => (project ? s.forProject[project] : undefined));
  useEffect(() => {
    void loadOffered();
    if (sessionId) loadOfferedFor(sessionId, key);
    else if (project) void loadOfferedForProject(project);
  }, [sessionId, key, project]);
  if (sessionId) return own?.offered ?? drafted ?? all;
  return project ? drafted ?? all : all;
}

/** 侧栏列表读到的会话业务。 */
export function noteBusiness(sessionId: string, business: string | undefined, at?: string | number) {
  if (!sessionId || business === undefined) return;
  const when = typeof at === "number" ? at : msOf(at);
  const state = useBusiness.getState();
  if ((state.bySession[sessionId] ?? "") === business && (at === undefined || state.atBySession[sessionId] === when)) return;
  useBusiness.setState((s) => ({ bySession: { ...s.bySession, [sessionId]: business },
    atBySession: at === undefined ? s.atBySession : { ...s.atBySession, [sessionId]: when } }));
}

/** 选 / 取消（"" = 取消）。有会话就交给服务端，没收下就撤回；没有会话记在本页。 */
export function chooseBusiness(sessionId: string | null, business: string, fromStart = false) {
  if (!sessionId) {
    useBusiness.setState({ draft: business, draftAt: Date.now() });
    return;
  }
  const state = useBusiness.getState();
  const before = state.bySession[sessionId] ?? "";
  const beforeAt = state.atBySession[sessionId] ?? 0;
  noteBusiness(sessionId, business, fromStart ? 0 : Date.now());
  void post<{ business?: string; business_at?: string }>("business", { session_id: sessionId, business, ...(fromStart ? { from_start: 1 } : {}) })
    .then((out) => noteBusiness(sessionId, out?.business ?? business, fromStart ? 0 : msOf(out?.business_at)))
    .catch(withReport(() => noteBusiness(sessionId, before, beforeAt), "business-set"));
}

/** 这段对话选业务的时刻（毫秒；0 = 从会话开头算）。 */
export const useBusinessAt = (sessionId: string | null): number =>
  useBusiness((s) => (sessionId ? (s.atBySession[sessionId] ?? 0) : s.draftAt));

type SeenMessage = { role: string; createdAt?: Date; attachments?: readonly unknown[] };

/** 对话里该不该画「请上传… / 请告诉我客户和收款金额」那一句（纯函数）：选了业务，且选的时刻之后用户还没交过文件
 *  （收款：还没说过话）、输入框里没挂着附件、正在发的那句也没带文件（收款：没在发）时出；回业务或 ""。 */
export function promptOf(business: string, at: number, messages: readonly SeenMessage[], composerFiles: number,
  pending: { text?: string; files?: readonly unknown[] } | null): string {
  if (!business) return "";
  const after = messages.filter((m) => m.role === "user" && (m.createdAt?.getTime() ?? 0) >= at);
  if (business === "collection") return after.length || pending ? "" : business;
  if (composerFiles || pending?.files?.length || after.some((m) => (m.attachments?.length ?? 0) > 0)) return "";
  return business;
}

/** 这段对话此刻的业务（新建页是本页记的那个）。 */
export const useCurrentBusiness = (sessionId: string | null): string =>
  useBusiness((s) => (sessionId ? (s.bySession[sessionId] ?? "") : s.draft));

/** 新建页选了业务、会话随第一句建好之后补交给服务端。 */
export function useBusinessCarry(sessionId: string | null) {
  useEffect(() => {
    const { draft, bySession } = useBusiness.getState();
    if (!sessionId || !draft || bySession[sessionId] !== undefined) return;
    useBusiness.setState({ draft: "", draftAt: 0 });
    chooseBusiness(sessionId, draft, true);
  }, [sessionId]);
}

/** 本页刚开的引导运行（实验栈与推送断开时，事件要等下一次补拉才到）：开了就先画，事件到了按版本取更新的那一份。 */
export type StartedRun = { run: string; business: string; status: string; version: number; startedAt: string; actedAt?: string };
export const useStartedRuns = create<{ bySession: Record<string, StartedRun[]> }>(() => ({ bySession: {} }));
/** 卡片取到这次运行更新的一版（作答、写入后）：本页记的那份跟上状态、版本与用户最后一次动它的时刻（开始时刻不变）；本页没记的不加。 */
export function noteRunView(sessionId: string, view: { run: string; status: string; version: number; acted_at?: string }) {
  useStartedRuns.setState((s) => {
    const runs = s.bySession[sessionId];
    const was = runs?.find((r) => r.run === view.run);
    if (!runs || !was || was.version >= view.version) return s;
    return { bySession: { ...s.bySession, [sessionId]: runs.map((r) => (r.run === view.run
      ? { ...r, status: view.status, version: view.version, actedAt: view.acted_at || r.actedAt } : r)) } };
  });
}

export function noteStartedRun(sessionId: string, run: StartedRun) {
  useStartedRuns.setState((s) => ({ bySession: { ...s.bySession, [sessionId]: [...(s.bySession[sessionId] ?? []).filter((r) => r.run !== run.run), run] } }));
}

const FALLBACK: Record<string, () => string> = { collection: () => guide.collection, purchase: () => op.group.purchase, sales: () => op.group.sales };
/** 业务的菜单字：服务端清单给的（已翻好）；没给退回第 1 期的三个；都没有用业务 id。 */
export function businessName(business: string): string {
  return useBusiness.getState().offered?.labels?.[business] || FALLBACK[business]?.() || business;
}

/** 某模式的菜单（按声明的 order 排，没给照清单原顺序）。 */
export function menuOf(offered: Offered | null, mode: "chat" | "operator"): Business[] {
  const list = [...(offered?.[mode] ?? [])];
  const order = offered?.order ?? {};
  return list.map((id, i) => ({ id, i })).sort((a, b) => (order[a.id] ?? a.i) - (order[b.id] ?? b.i) || a.i - b.i).map((row) => row.id);
}
