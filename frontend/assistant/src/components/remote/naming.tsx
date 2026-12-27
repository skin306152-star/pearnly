// 填一样东西的小弹窗：给电脑重命名、文件重命名、新建文件夹、输绑定代码共用。没做成就留在弹窗里说原因，写好的名字还在。
import { useEffect, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { rc } from "@/i18n";

/** `run` 回空串 = 做成了；回一句话 = 没做成的原因。 */
export type Naming = { title: string; value: string; max?: number; /** 填的是几位数字的代码：只收数字，填够才能点。 */ digits?: number; /** 按钮上的字，不给是「保存」。 */ action?: string; run: (name: string) => Promise<string> };

export function NamingDialog({ naming, onClose }: { naming: Naming | null; onClose: () => void }) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    setValue(naming?.value ?? "");
    setProblem("");
    setBusy(false);
  }, [naming]);
  const ready = naming?.digits ? value.length === naming.digits : !!value.trim();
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
      <DialogContent aria-describedby={undefined} className="cc-remote-naming">
        <DialogTitle>{naming?.title}</DialogTitle>
        <form className="contents" onSubmit={(e) => {
          e.preventDefault();
          const name = value.trim();
          if (ready && !busy) void save(name);
        }}>
          <Input autoFocus maxLength={naming?.max ?? 200} {...(naming?.digits ? { inputMode: "numeric", autoComplete: "one-time-code", className: "cc-remote-digits" } as const : {})} aria-label={naming?.digits ? naming.title : rc.copyName} aria-invalid={!!problem} value={value} onFocus={(e) => e.target.select()} onChange={(e) => setValue(naming?.digits ? e.target.value.replace(/\D/g, "").slice(0, naming.digits) : e.target.value)} />
          {problem && <Alert variant="destructive"><AlertDescription>{problem}</AlertDescription></Alert>}
          <DialogFooter><Button type="submit" disabled={!ready || busy}>{naming?.action ?? rc.save}</Button></DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
