// 起名字的小弹窗：给电脑重命名、文件重命名、新建文件夹共用。没做成就留在弹窗里说原因，写好的名字还在。
import { useEffect, useState } from "react";
import { SMALL_DIALOG } from "@/components/remote/confirm";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogClose, DialogContent, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { rc, t } from "@/i18n";

/** `run` 回空串 = 做成了；回一句话 = 没做成的原因。 */
export type Naming = { title: string; value: string; max?: number; run: (name: string) => Promise<string> };

export function NamingDialog({ naming, onClose }: { naming: Naming | null; onClose: () => void }) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    setValue(naming?.value ?? "");
    setProblem("");
    setBusy(false);
  }, [naming]);
  const save = async (name: string) => {
    if (!naming) return;
    if (name === naming.value) return onClose();
    setBusy(true);
    setProblem("");
    const said = await naming.run(name);
    setBusy(false);
    if (said) setProblem(said);
    else onClose();
  };
  return (
    <Dialog open={!!naming} onOpenChange={(next) => !next && onClose()}>
      <DialogContent aria-describedby={undefined} className={SMALL_DIALOG} data-slot="cc-remote-naming">
        <DialogTitle className="cc-remote-dialog-title">{naming?.title}</DialogTitle>
        <form className="contents" onSubmit={(e) => {
          e.preventDefault();
          const name = value.trim();
          if (name && !busy) void save(name);
        }}>
          <Input autoFocus maxLength={naming?.max ?? 200} aria-label={rc.copyName} aria-invalid={!!problem} value={value} onFocus={(e) => e.target.select()} onChange={(e) => setValue(e.target.value)} />
          {problem && <Alert variant="destructive"><AlertDescription>{problem}</AlertDescription></Alert>}
          <DialogFooter><DialogClose asChild><Button variant="outline">{t("cancel")}</Button></DialogClose><Button type="submit" disabled={!value.trim() || busy}>{rc.save}</Button></DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
