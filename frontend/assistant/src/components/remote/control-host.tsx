// 正在控制哪台电脑：挂在页面最外层（assistant.tsx），不挂在「我的设备」页里——手机横过来宽过 768，外壳会从手机换成电脑布局、
// 里面的页面整个重建，画面要是挂在页里就跟着断开。
import { OnDemand } from "@/components/remote/on-demand";
import { Dialog, DialogHeading, DialogPortal, DialogSurface } from "@/components/ui/dialog";
import { useWindowBar, WindowBar } from "@/components/window-bar";
import { rc } from "@/i18n";
import { create } from "zustand";
import type { Computer } from "@/lib/remote";

// 画面、解码、键盘映射那一包 1 MB 以上：进了一台电脑才加载
const loadControl = () => import("@/components/remote/control");

/** start：连上以后直接打开哪一块（设备页里点「文件」「终端」进来的）。 */
export const useControlling = create<{ computer: Computer | null; start: "" | "files" | "terminal" }>(() => ({ computer: null, start: "" }));

const exit = () => useControlling.setState({ computer: null });

export function RemoteControlHost() {
  const computer = useControlling((s) => s.computer);
  const start = useControlling((s) => s.start);
  const bar = useWindowBar();
  if (!computer) return null;
  return (
    <OnDemand
      load={loadControl}
      onClose={exit}
      frame={(waiting) => (
        <Dialog open onOpenChange={(open) => !open && exit()}>
          <DialogPortal>
            <DialogSurface aria-describedby={undefined} className="cc-remote-screen" data-winbar={bar || undefined}>
              <DialogHeading className="sr-only">{`${rc.title} ${computer.name}`}</DialogHeading>
              {bar && <WindowBar title={computer.name} />}
              {waiting}
            </DialogSurface>
          </DialogPortal>
        </Dialog>
      )}
    >
      {(RemoteControl) => <RemoteControl computer={computer} start={start} onExit={exit} />}
    </OnDemand>
  );
}
