// 复核卡上「改了、还没提交」的格子登记到所在那张引导卡的提交层（lib/guide-act.ts 的 draft）：点「确定 / 写入」这类非改格的提交前，
// 先把它们提交掉，不靠输入框失焦（手机触屏点按钮不一定让输入框失焦；12-04 真机 C2）。
import { createContext, useContext, useEffect, useRef } from "react";

export type DraftRegister = (key: string, flush: (() => void) | null) => void;

export const GuideDrafts = createContext<DraftRegister>(() => {});

/** 这一格有没提交的改动时登记「把它提交掉」；提交了、改回原值、卸载时撤销登记。回撤销登记的函数（格子自己提交时先调它，免得再交一次）。 */
export function usePendingCell(key: string, draft: string | null, shown: string, send: (value: string) => void): () => void {
  const register = useContext(GuideDrafts);
  const latest = useRef({ draft, shown, send });
  latest.current = { draft, shown, send };
  useEffect(() => {
    if (draft !== null && draft !== shown) {
      register(key, () => {
        const now = latest.current;
        if (now.draft !== null && now.draft !== now.shown) now.send(now.draft);
      });
    } else {
      register(key, null);
    }
  }, [key, draft, shown, register]);
  useEffect(() => () => register(key, null), [key, register]);
  return () => register(key, null);
}
