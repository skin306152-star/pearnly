/** 定时任务表单里文件夹下拉的值（ADR-021 第 6 批）：读者编号（「电脑|连接」，本身带竖线）、根目录编号、相对路径各自编码后
 *  用竖线连起来，拆的时候不会被编号里的竖线拆错（Desk 定时任务页同一写法）。 */
export const folderValue = (reader: string, rootId: string, folder = "") =>
  [reader, rootId, folder].map(encodeURIComponent).join("|");

export function folderParts(value: string): { reader: string; root_id: string; folder: string } {
  const [reader = "", root_id = "", folder = ""] = String(value || "").split("|").map(decodeURIComponent);
  return { reader, root_id, folder };
}
