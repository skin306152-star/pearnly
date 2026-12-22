// 先选公司（用户 12-02 / 12-22 定）：没选公司时点菜单、传票、说收款，都先弹「选择公司」，选好接着走，票不用重传。两个产品、直写 / 代录、
// 电脑 / 手机同一条。
//   - 新对话：选的记进草稿（projects.ts 的 draft），建会话时带上；
//   - 已有而还没挂公司的对话：挂上（服务端 sessions.file_first：只能从「最近」挂一次，挂上后不能换）；
//   - 本人只有一家公司：不弹，直接用那一家；
//   - 弹窗里点「最近」= 这段对话就不挂公司，之后不再弹（随便问问、不录单的）；关掉弹窗 = 这一下不做了。
// 弹窗由 components/company-picker.tsx 登记进来：lib 不引组件。
import { chatMonth } from "./companies";
import { reportCaught } from "./caught";
import { fileFirst, hintTitle, noteFilings, projectsReady, setDraft, setError, useProjects } from "./managed-agents/projects";
import { listMode } from "./managed-agents/list-mode";
import { shownError } from "./frappe";

type Asker = (chosen: (id: string, title: string) => void, closed: () => void, current: string | null) => void;
let asker: Asker | null = null;
export const offerCompanyPicker = (open: Asker) => { asker = open; };

/** 说过「最近」的对话（本页内，按对话的本地编号）；同一段对话正弹着的那一次（一批加几份票只弹一次）。 */
const declined = new Set<string>();
const asking = new Map<string, Promise<boolean>>();
/** 拖进来的几份票是一份接一份加的：关掉弹窗的答案留这么久给后面几份用，不每份再弹一次（人来不及在这么短里再加一次）。 */
const SAME_DROP_MS = 300;
/** 卡开出来已经弹过一次的引导：切走再回来、卡重新挂上都不再弹（要挂公司点「公司」）。 */
const offered = new Set<string>();
export const offerOnce = (run: string) => !offered.has(run) && !!offered.add(run);
export const declineCompany = (thread: string) => { declined.add(thread); };
export const companyDeclined = (thread: string) => declined.has(thread);

/** 这段对话还没选公司没有：null = 用不着（产品没有公司分组、已经选了、列表里还没有这段对话）。 */
export function companyMissing(sessionId: string | null): boolean {
  const { kind, draft, filings } = useProjects.getState();
  if (!kind) return false;
  if (!sessionId) return !draft.project;
  const filing = filings[sessionId];
  return !!filing && !filing.project;
}

/** 给这段对话选上一家：新对话记草稿，已有的挂上。 */
export async function chooseCompany(sessionId: string | null, id: string, title: string): Promise<boolean> {
  const { period: withPeriod } = useProjects.getState();
  const period = withPeriod ? chatMonth() : "";
  if (title) hintTitle(id, title);   // 侧栏还没有这家的组时先按这个名称搭出来
  if (!sessionId) {
    setDraft({ project: id, period, scope: "" });
    return true;
  }
  try {
    const out = await fileFirst(sessionId, id, period);
    if (out.status === "filed") noteFilings({ [sessionId]: { project: id, period: out.period ?? period, scope: "" } });
    return out.status === "filed" || out.reason === "already_filed";
  } catch (err) {
    reportCaught(err, "company-first");
    setError(shownError(err));
    return false;
  }
}

/** 要录单之前叫：公司选好了（或说了「最近」、用不着）回 true，人把弹窗关了回 false。again：明说要录单了（打字说收款），之前说过
 *  「最近」的也再问一次。 */
export function companyFirst(thread: string, sessionId: string | null, again = false): Promise<boolean> {
  const running = asking.get(thread);
  if (running) return running;
  const run: Promise<boolean> = (async () => {
    await projectsReady();
    if (!companyMissing(sessionId) || (declined.has(thread) && !again)) return true;
    const operator = !sessionId && listMode() === "operator";
    const state = useProjects.getState();
    const only = operator ? state.onlyOperator : state.only;
    if (only) return chooseCompany(sessionId, only.id, only.title);
    if (!asker) return true;
    return new Promise<boolean>((done) => {
      asker!((id, title) => {
        if (id) return void chooseCompany(sessionId, id, title).then(done);
        declined.add(thread);
        done(true);
      }, () => done(false), operator ? null : "");   // 代录一定要有公司：不给「最近」
    });
  })();
  asking.set(thread, run);
  const over = () => void asking.delete(thread);
  run.then((go) => { if (go) over(); else setTimeout(over, SAME_DROP_MS); }, over);
  return run;
}
