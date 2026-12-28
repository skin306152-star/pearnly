// 远程控制里要确认一次的动作（解除绑定、停用、移除设备、删除与替换文件）：标准确认框，标题就是问话，只在有事实要说时带一行说明。
import { type ReactNode, useCallback, useState } from "react";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { t } from "@/i18n";

export type Question = { title: string; fact?: string; action: string; danger?: boolean; /** 只是告知，没有可取消的 */ tell?: boolean; run: () => unknown; /** 选了取消 */ skip?: () => void };

/** 回 [问一次, 要放进页面的确认框]。`closed`：框收起以后落点放哪，自己放好了回 true；不给就回到点开它的那枚按钮。 */
export function useConfirm(closed?: () => boolean): [(question: Question) => void, ReactNode] {
  const [question, setQuestion] = useState<Question | null>(null);
  // 一直是同一个函数：有的副作用依赖它，换一个就会整个重来（打字的绑定重来会清掉正在组的词）。
  // 从菜单项里点的：等菜单收起再开，不然菜单会把焦点抢回去、框一开就关
  const ask = useCallback((next: Question) => void requestAnimationFrame(() => setQuestion(next)), []);
  return [
    ask,
    <AlertDialog key="confirm" open={!!question} onOpenChange={(open) => {
      if (open) return;
      question?.skip?.();
      setQuestion(null);
    }}>
      <AlertDialogContent size="sm" aria-describedby={question?.fact ? undefined : ""} onCloseAutoFocus={(e) => closed?.() && e.preventDefault()}>
        <AlertDialogHeader>
          <AlertDialogTitle>{question?.title}</AlertDialogTitle>
          {question?.fact && <AlertDialogDescription>{question.fact}</AlertDialogDescription>}
        </AlertDialogHeader>
        <AlertDialogFooter>
          {!question?.tell && <AlertDialogCancel>{t("cancel")}</AlertDialogCancel>}
          <AlertDialogAction variant={question?.danger ? "destructive" : "default"} onClick={() => { const chosen = question; setQuestion(null); void chosen?.run(); }}>
            {question?.action}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>,
  ];
}
