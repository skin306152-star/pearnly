// 起名字的小弹窗：给电脑重命名、文件重命名、新建文件夹共用。
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { rc } from "@/i18n";

export type Naming = { title: string; value: string; run: (name: string) => unknown };

export function NamingDialog({ naming, onClose }: { naming: Naming | null; onClose: () => void }) {
  const [value, setValue] = useState("");
  useEffect(() => setValue(naming?.value ?? ""), [naming]);
  return (
    <Dialog open={!!naming} onOpenChange={(next) => !next && onClose()}>
      <DialogContent aria-describedby={undefined} className="cc-remote-naming">
        <DialogTitle>{naming?.title}</DialogTitle>
        <form className="contents" onSubmit={(e) => {
          e.preventDefault();
          const name = value.trim();
          if (!name || !naming) return;
          onClose();
          void naming.run(name);
        }}>
          <Input autoFocus maxLength={200} aria-label={rc.copyName} value={value} onChange={(e) => setValue(e.target.value)} />
          <DialogFooter><Button type="submit" disabled={!value.trim()}>{rc.save}</Button></DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
