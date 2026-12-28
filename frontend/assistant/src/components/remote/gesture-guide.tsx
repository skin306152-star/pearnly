// 手势说明：第一次看到电脑画面时出一次，之后从「···」里再看。看过没有记在这台手机上。
import { HandIcon, MoveIcon, MoveVerticalIcon, PointerIcon, ZoomInIcon } from "lucide-react";
import { SMALL_DIALOG } from "@/components/remote/confirm";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { Item, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item";
import { rc } from "@/i18n";
import { reportCaught } from "@/lib/caught";

const SEEN_KEY = "cc.remote.gestures";

export function gesturesSeen(): boolean {
  try {
    return localStorage.getItem(SEEN_KEY) === "1";
  } catch (e) { reportCaught(e, "remote");
    return true; // 存不了的手机不每次都弹
  }
}

function markSeen() {
  try {
    localStorage.setItem(SEEN_KEY, "1");
  } catch (e) { reportCaught(e, "remote"); }
}

const ROWS = [["tap", PointerIcon], ["hold", HandIcon], ["drag", MoveIcon], ["pinch", ZoomInIcon], ["scroll", MoveVerticalIcon]] as const;

export function GestureGuide({ open, onClose }: { open: boolean; onClose: () => void }) {
  const close = () => {
    markSeen();
    onClose();
  };
  return (
    <Dialog open={open} onOpenChange={(next) => !next && close()}>
      <DialogContent aria-describedby={undefined} data-slot="cc-remote-gestures" className={SMALL_DIALOG}>
        <DialogTitle className="cc-remote-dialog-title">{rc.gestures}</DialogTitle>
        <ItemGroup>
          {ROWS.map(([name, Icon]) => (
            <Item key={name} role="listitem" size="sm">
              <ItemMedia variant="icon"><Icon /></ItemMedia>
              <ItemContent>
                <ItemTitle>{rc.gesture[name][1]}</ItemTitle>
                <ItemDescription>{rc.gesture[name][0]}</ItemDescription>
              </ItemContent>
            </Item>
          ))}
        </ItemGroup>
        <DialogFooter><Button onClick={close}>{rc.done}</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
