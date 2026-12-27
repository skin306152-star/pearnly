// 正在控制哪台电脑：挂在页面最外层（assistant.tsx），不挂在「我的设备」页里——手机横过来宽过 768，外壳会从手机换成电脑布局、
// 里面的页面整个重建，画面要是挂在页里就跟着断开。
import { lazy, Suspense } from "react";
import { create } from "zustand";
import type { Computer } from "@/lib/remote";

// 画面、解码、键盘映射那一包 1 MB 以上：进了一台电脑才加载
const RemoteControl = lazy(() => import("@/components/remote/control"));

/** start：连上以后直接打开哪一块（设备页里点「文件」「终端」进来的）。 */
export const useControlling = create<{ computer: Computer | null; start: "" | "files" | "terminal" }>(() => ({ computer: null, start: "" }));

export function RemoteControlHost() {
  const computer = useControlling((s) => s.computer);
  const start = useControlling((s) => s.start);
  if (!computer) return null;
  return (
    <Suspense fallback={null}>
      <RemoteControl computer={computer} start={start} onExit={() => useControlling.setState({ computer: null })} />
    </Suspense>
  );
}
