// 远程控制里要确认一次的动作（解除绑定、停用、移除设备、删除与替换文件、电源）：标准弹窗，同「删除对话？」：标题就是问话，
// 有事实要说时带一行说明，右下「取消」与主按钮；按 Esc、点外面、点 × 都算取消。只是告知的不走这里，用轻提示（components/toast.tsx）。
import { type ReactNode, useCallback, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { t } from "@/i18n";

/** 小弹窗的宽：最宽一档 sm，手机上两边留边。写成工具类：组件库的外框自带宽度工具类，样式表里的类盖不过它，弹窗会横贯整窗。 */
export const SMALL_DIALOG = "z-(--cc-z-confirm) w-[calc(100%-var(--cc-dialog-gutter)*2)] max-w-(--cc-dialog-w-sm)";

export type Question = { title: string; fact?: string; action: string; danger?: boolean; run: () => unknown; /** 选了取消 */ skip?: () => void };

/** 回 [问一次, 要放进页面的确认框]。`closed`：框收起以后落点放哪，自己放好了回 true；不给就回到点开它的那枚按钮。 */
export function useConfirm(closed?: () => boolean): [(question: Question) => void, ReactNode] {
  const [question, setQuestion] = useState<Question | null>(null);
  /** 收起的那一下还显示着原来的字，不先变空。 */
  const last = useRef<Question | null>(null);
  if (question) last.current = question;
  const shown = last.current;
  // 一直是同一个函数：有的副作用依赖它，换一个就会整个重来（打字的绑定重来会清掉正在组的词）。
  // 从菜单项里点的：等菜单收起再开，不然菜单会把焦点抢回去、框一开就关
  const ask = useCallback((next: Question) => void requestAnimationFrame(() => setQuestion(next)), []);
  return [
    ask,
    <Dialog key="confirm" open={!!question} onOpenChange={(open) => {
      if (open) return;
      question?.skip?.();
      setQuestion(null);
    }}>
      <DialogContent className={SMALL_DIALOG} data-slot="cc-remote-confirm" {...(shown?.fact ? {} : { "aria-describedby": undefined })} onCloseAutoFocus={(e) => closed?.() && e.preventDefault()}>
        <DialogTitle className="cc-remote-dialog-title">{shown?.title}</DialogTitle>
        {shown?.fact && <DialogDescription>{shown.fact}</DialogDescription>}
        <DialogFooter>
          <DialogClose asChild><Button variant="outline">{t("cancel")}</Button></DialogClose>
          <Button variant={shown?.danger ? "destructive" : "default"} onClick={() => { const chosen = question; setQuestion(null); void chosen?.run(); }}>{shown?.action}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>,
  ];
}
