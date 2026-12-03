// 只渲染文字（12-04 拼车 O2：服务端 / 模型交来的卡片文字位偶尔是对象，React 当文字渲染会整页崩成「重新加载」）。
// 卡片上来自服务端或模型工具输入的文字位（提问卡题目 / 选项 / 说明、允许卡问句 / 说明 / 改动、引导卡事实行）一律经它：
// 文字照用；数字、真假转成文字；对象、列表、空都不画。服务端也已校验 / 转成文字，这里是最后一道。
import type { FC } from "react";
import { shownText } from "@/lib/plain-text";

export { shownText };

export const PlainText: FC<{ value: unknown }> = ({ value }) => <>{shownText(value)}</>;
