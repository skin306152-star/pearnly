// 卡片文字位的取值（12-04 拼车 O2）：文字照用；数字、真假转成文字；对象、列表、空都回空串（不当文字渲染，免得整页崩）。
// 组件 `components/plain-text` 用它；不能渲染组件的地方（aria-label、拼句、过滤）直接用它。
export function shownText(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return "";
}
