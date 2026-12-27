// 远程控制 · 工具栏的一枚按钮：图标下面带两三个字，不用猜图标是什么（用户 12-27：「那个旋转的图标我都看不懂」）。
import { createLucideIcon } from "lucide-react";
import type { ComponentProps } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function ToolButton({ label, className, children, ...props }: { label: string } & ComponentProps<typeof Button>) {
  return (
    <Button variant="ghost" size="icon" aria-label={label} title={props["aria-label"] ?? label} className={cn("cc-remote-tool", className)} {...props}>
      {children}
      <span aria-hidden>{label}</span>
    </Button>
  );
}

/** 竖着的手机转成横着的（图标库里没有这一个，用图标库自己的画法补）。 */
export const TurnPhoneIcon = createLucideIcon("turn-phone", [
  ["path", { d: "M6 20H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5a2 2 0 0 1 2 2v4", key: "upright" }],
  ["path", { d: "M11.5 13h9a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2h-9a2 2 0 0 1-2-2v-4a2 2 0 0 1 2-2", key: "sideways" }],
  ["path", { d: "M15 3.5a5.5 5.5 0 0 1 4.5 5.5", key: "turn" }],
  ["path", { d: "m17 7 2.5 2.5L22 7", key: "head" }],
]);
