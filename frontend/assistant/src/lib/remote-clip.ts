// 电脑控制电脑时两边剪贴板的字（ADR-030）。按粘贴键时，本机和对面哪边是后来复制的，就粘哪边的：判错了会贴出旧内容，填账时就是旧金额。
// 网页平时读不到本机剪贴板（只有粘贴那一下读得到），所以靠「人离开过这个页面没有」来判：没离开过，本机剪贴板不会变。
import { reportCaught, withReport } from "./caught";

export class Clip {
  /** 上次两边对齐以后，本机可能又复制过东西。刚进来时算可能：在本机复制好了再进来粘，是最常见的用法。 */
  private fresh = true;
  /** 已知在本机剪贴板里、对面也有过的字。 */
  private known: string | null = null;
  private unkept = "";

  /** 离开过页面，或在页面里自己复制了东西。 */
  left = () => void (this.fresh = true);
  /** 正在对面复制（按了 Ctrl + C / X）：那边会是新的，不等它报过来。 */
  copying = () => void (this.fresh = false);
  /** 对面的剪贴板变了；不是文字（文件、图片、密码、太长的）时是空串，那时本机留的是旧的。 */
  remote(text: string) {
    this.fresh = false;
    this.known = text || null;
    if (text) void this.keep(text);
  }
  /** 按了粘贴键，本机剪贴板里是 `text`：要不要先带过去（不带就粘对面自己的）。 */
  paste(text: string): boolean {
    const send = this.fresh && !!text && text !== this.known;
    this.fresh = false;
    if (send) this.known = text;
    return send;
  }
  /** 放进本机剪贴板。Chrome、Edge 当场就许；Safari、Firefox 要本人动一下手才许：记着，下一次点或按键时放。 */
  private async keep(text: string) {
    this.unkept = "";
    try {
      await navigator.clipboard.writeText(text);
    } catch (e) {
      if (!(e instanceof DOMException)) return reportCaught(e, "remote");
      this.unkept = text;
    }
  }
  /** 人动了一下手。 */
  touched = () => {
    if (this.unkept) void navigator.clipboard.writeText(this.unkept).catch(withReport(() => undefined, "remote"));
    this.unkept = "";
  };
}
