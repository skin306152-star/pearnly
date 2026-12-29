// 这段对话的引导卡（多处共用）：事件里的与本页刚开的合在一起；此刻有没有一张开着、等人操作的。
// 「需要处理」尾框（thread.tsx）与旧的代录开始卡（operator-start.tsx）都按它让位：同一时刻只有一张等人答的卡（12-17 / 12-19）。

import { useMemo } from "react";
import { useStartedRuns } from "@/lib/business";
import { OPEN_RUN, startCardStepsAside, waitsForAnswer } from "@/lib/guide-run";
import type { GuideRun } from "@/lib/managed-agents/reducer";
import { useActiveSessionSnapshot } from "@/lib/managed-agents/runtime-provider";

/** 时刻字符串 → 毫秒（服务端的 +00:00 与本页的 Z 写法混着比）；读不出当最晚。 */
const ms = (at: string | undefined): number => {
  const value = at ? new Date(at).getTime() : Number.NaN;
  return Number.isNaN(value) ? Number.MAX_SAFE_INTEGER : value;
};

/** 这段对话的引导运行：事件里的与本页刚开的合在一起，同一次取版本大的那份（用户最后一次动它的时刻两边谁有用谁的、取晚的）。
 *  排序：已结束的按用户最后一次动它的时刻（没有回落开始时刻），开着的排最后（同 guidePlacement：要人操作的卡在最下面）。 */
export function useGuideRunList(): GuideRun[] {
  const snapshot = useActiveSessionSnapshot();
  const started = useStartedRuns((s) => (snapshot.sessionId ? s.bySession[snapshot.sessionId] : undefined));
  return useMemo(() => {
    const byRun = new Map<string, GuideRun>();
    for (const run of started ?? []) byRun.set(run.run, run as GuideRun);
    for (const run of snapshot.guides.values()) {
      const was = byRun.get(run.run);
      const actedAt = [was?.actedAt, run.actedAt].filter((v): v is string => !!v).sort((a, b) => ms(a) - ms(b)).pop();
      if (!was || was.version <= run.version) byRun.set(run.run, { ...run, actedAt });
      else if (actedAt) byRun.set(run.run, { ...was, actedAt });
    }
    const at = (run: GuideRun) => ms(run.actedAt || run.startedAt);
    const open = (run: GuideRun) => (OPEN_RUN.has(run.status) ? 1 : 0);
    return [...byRun.values()].sort((a, b) => open(a) - open(b) || at(a) - at(b) || ms(a.startedAt) - ms(b.startedAt));
  }, [snapshot.guides, started]);
}

/** 这段对话此刻有一张开着（出题 / 复核）的引导卡。放太久没人动的（服务端已判失效、事件里状态仍是出题 / 复核）不算开着。 */
export function useGuideCardOpen(): boolean {
  const runs = useGuideRunList();
  return runs.some((run) => waitsForAnswer(run.status, ms(run.actedAt || run.startedAt), Date.now()));
}

/** 旧的代录开始卡此刻要不要让位（`startCardStepsAside`）。 */
export function useStartCardAside(): boolean {
  const runs = useGuideRunList();
  return runs.some((run) => startCardStepsAside(run.status, ms(run.actedAt || run.startedAt), Date.now()));
}
