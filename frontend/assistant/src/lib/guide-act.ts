/**
 * 一张引导卡上的提交（作答、改格、确定、取消……）与取卡：所有引导卡共用这一层（`guide-run-card.tsx`）。
 *
 * - 提交一个接一个发：后一次等前一次的回包落定再发，发的时候拿此刻卡上的那一版（版本、复核指纹），不拿点击那一刻的；
 *   格子失焦就提交、紧接着点「确定」：「确定」排在改格后面，用改完的那一版确认（12-04 真机：先填票面第一次点确定明细清空）。
 * - 只认版本不比卡上旧的回包：取卡（事件到了、等待中再取）与提交的回包谁先到都行，旧的一份不会把新票面盖回去。
 * - 前一次没收下（拒收、票在别处改过、已停、等锁超时）或出错：排在后面的不再发，卡停在服务端给的那一版。
 * - 改格（`quiet`）不把整张卡置忙：格子失焦提交时「确定」照旧能点，点了排在后面。
 * - 改了没提交的格子（`draft` 登记，`components/tool-uis/guide-drafts.ts`）：非改格的提交（确定、写入、回到某步……）排队前先把它们提交掉，
 *   不靠输入框失焦（手机触屏点按钮不一定失焦；12-04 真机 C2「最后一改没进写入」）。
 */
import { reportCaught } from "./caught";
import type { GuideView } from "./guide-run";

export type GuideCall = (now: GuideView) => Promise<GuideView>;
/** 卡片组件拿到的提交入口：`call` 收到发的那一刻卡上的那一版；改格带 `{ quiet: true }` */
export type GuideAct = (call: GuideCall, options?: { quiet?: boolean }) => void;

/** 回包是这几种时排在后面的提交不再发 */
const HALTS: ReadonlySet<string> = new Set(["refused", "changed", "stopped", "busy"]);

export type GuideActHooks = {
  /** 卡上换成这一版 */
  show: (view: GuideView) => void;
  /** 有没有在途（排着或在发）的非 quiet 提交 */
  busy: (busy: boolean) => void;
  /** 一次提交有了回包（卡上换没换成它都算） */
  settled: (next: GuideView) => void;
  /** 出错（已回传）：卡上显示原因 */
  failed: (error: unknown) => void;
};

export type GuideActs = {
  /** 取卡 / 回包：版本不比卡上旧才换上，回 true */
  accept: (view: GuideView) => boolean;
  /** 排一次提交；回的 Promise 在这次落定（发完或不发）后 resolve，不会 reject */
  act: (call: GuideCall, quiet?: boolean) => Promise<void>;
  current: () => GuideView | null;
  /** 登记 / 撤销一格「改了没提交」：``flush`` 把它提交掉（同改格，quiet）；``null`` 撤销 */
  draft: (key: string, flush: (() => void) | null) => void;
};

export function createGuideActs(hooks: GuideActHooks): GuideActs {
  let shown: GuideView | null = null;
  let tail: Promise<void> = Promise.resolve();
  let loud = 0;
  let epoch = 0;
  const drafts = new Map<string, () => void>();
  const accept = (view: GuideView): boolean => {
    if (shown && view.version < shown.version) return false;
    shown = view;
    hooks.show(view);
    return true;
  };
  const act = (call: GuideCall, quiet = false): Promise<void> => {
    if (!quiet && drafts.size) {
      // 先提交改了没提交的格子（它们各自排成改格），这次提交排在它们后面、用改完的那一版
      const flushes = [...drafts.values()];
      drafts.clear();
      for (const flush of flushes) flush();
    }
    const at = epoch;
    if (!quiet && ++loud === 1) hooks.busy(true);
    const step = async () => {
      try {
        if (at !== epoch || !shown) return;
        const next = await call(shown);
        if (HALTS.has(next.outcome ?? "")) epoch += 1;
        accept(next);
        hooks.settled(next);
      } catch (error) {
        epoch += 1;
        reportCaught(error, "guide-act");
        hooks.failed(error);
      } finally {
        if (!quiet && --loud === 0) hooks.busy(false);
      }
    };
    tail = tail.then(step);
    return tail;
  };
  const draft = (key: string, flush: (() => void) | null) => {
    if (flush) drafts.set(key, flush);
    else drafts.delete(key);
  };
  return { accept, act, current: () => shown, draft };
}
