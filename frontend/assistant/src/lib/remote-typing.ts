// 手机键盘打的字 → 电脑（ADR-030）。边打边发：手机键盘常把正在打的词留在「组词」里（三星、Gboard 打英文都这样），等它组完才发，
// 电脑上就要按了空格才看得到字（12-27 三星实测）。所以看输入框里的字和已经发出去的差在哪：多出来的发过去，改掉的先退格再发。
// 中文、日文选字时也是同一条路：先看到拼音 / 假名，选定后换成汉字。
import { touchOnly } from "./touch";
import { LOCAL_IS_MAC } from "@/vendor/openuu/keymap.js";

export type Typing = {
  text: (value: string) => void;
  /** 一个键，值是 KeyboardEvent.code。 */
  key: (code: string) => void;
  /** 屏上按着 Ctrl / Alt / Shift 时打了一个字母或数字：当组合键发掉了回 true。 */
  combo: (letter: string) => boolean;
  /** 实体键盘按了组合键、功能键：发掉了回 true。没接上就不拦，照浏览器自己的来。 */
  chord: (e: KeyboardEvent) => boolean;
  /** 单按了一下 Windows 键（按下到松开之间没有别的键）。 */
  win: () => void;
  /** 按了粘贴键：本机剪贴板里的字（没有字是空串）。 */
  paste: (text: string) => void;
};

// 框里一直垫着一个看不见的字：空框里按退格，键盘不给任何动静
const PAD = "\u200b";
/** 不是打字的键（外接键盘、iPhone 的退格与回车会给真的键名；安卓屏幕键盘给不出来，走下面的比对）。 */
const KEYS = new Set(["Backspace", "Delete", "Enter", "Tab", "Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"]);

const MODIFIER = /^(Control|Shift|Alt|Meta|OS)(Left|Right)?$/;
/** 当组合键发了以后最久等多久放掉输入法手上的字。 */
const LET_GO_MS = 400;

/** 从 `sent` 变成 `now` 要退几格、再补什么字（按字符算，表情不拆成两半）。 */
export function change(sent: string, now: string): { back: number; add: string } {
  const a = [...sent], b = [...now];
  let same = 0;
  while (same < a.length && same < b.length && a[same] === b[same]) same++;
  return { back: a.length - same, add: b.slice(same).join("") };
}

export function bindTyping(box: HTMLTextAreaElement, to: Typing): () => void {
  let sent = "";
  let composing = false;
  let winAlone = false;
  /** 这一下已经当组合键发了，输入法组着的、还要拿它组的字都不再算打字（D-246）。 */
  let taken = false;
  let later: ReturnType<typeof setTimeout> | undefined;

  const clear = () => {
    clearTimeout(later);
    sent = "";
    box.value = PAD;
    if (document.activeElement === box) box.setSelectionRange(1, 1);
  };
  /** 一个词打完了：换回空框，不让字越积越多。等键盘自己收完这一下再动它的框。 */
  const settle = () => {
    clearTimeout(later);
    later = setTimeout(() => !composing && clear(), 0);
  };
  /** 焦点回到框里：手上组着的字都不作数了。 */
  const afresh = () => {
    composing = taken = false;
    clear();
  };
  /** 组合键那一下完了：焦点离开一下，输入法才会放掉手上的字，不留候选框。不放的话，接着选字会用退格去改对面，而对面可能刚被全选。
   *  焦点已经去了别处就不抢回来；手机上不离开，那会把键盘收掉。 */
  const letGo = () => {
    if (!taken) return;
    if (document.activeElement === box && !touchOnly()) {
      box.blur();
      box.focus({ preventScroll: true });
    }
    afresh();
  };
  const input = () => {
    if (taken) return;
    const padded = box.value.includes(PAD);
    const now = box.value.replaceAll(PAD, "");
    const { back, add } = change(sent, now);
    sent = now;
    for (let i = 0; i < back; i++) to.key("Backspace");
    if (!padded && !back && !add) to.key("Backspace"); // 退到垫着的那个字了：框里没字，是要删电脑上的
    if (add && !(!back && to.combo(add))) add.split(/\r?\n/).forEach((line, i) => {
      if (i) to.key("Enter");
      if (line) to.text(line);
    });
    if (!composing) settle();
  };
  const start = () => {
    composing = true;
    if (!taken) clearTimeout(later);
  };
  const end = () => {
    if (taken) return;
    composing = false;
    input();
  };
  const down = (e: KeyboardEvent) => {
    const single = MODIFIER.test(e.code) || ["Control", "Shift", "Alt", "Meta"].includes(e.key); // 输入法开着时名字可能是 Process，还得看 code
    winAlone = (e.key === "Meta" || /^(Meta|OS)/.test(e.code)) && !LOCAL_IS_MAC;
    // 输入法开着时按组合键（D-246）：Windows 键配的都是给对面的，被它拿走（229）也照发，认 code 与 metaKey；
    // Ctrl、Alt、⌘ 配的，正组着字也照发，但它拿走的是它自己的（切中英文、选字），不替它发。粘贴照旧让浏览器来
    const ime = e.keyCode === 229, busy = composing || e.isComposing;
    const windows = e.metaKey && !LOCAL_IS_MAC, held = windows || (!ime && (e.ctrlKey || e.metaKey || e.altKey) && !e.getModifierState("AltGraph"));
    const pasting = e.code === "KeyV" && (LOCAL_IS_MAC ? e.metaKey : e.ctrlKey);
    if ((ime || busy) && held && !pasting && !single && to.chord(e)) {
      if (!ime) e.preventDefault();
      // 输入法组字、补交都在松键之前：等松键再放。松键没到（被系统拿走）就过一会儿放
      taken = true;
      clearTimeout(later);
      later = setTimeout(letGo, LET_GO_MS);
      return;
    }
    if (!single) letGo(); // 接着打字了，上一下还没松
    if (e.isComposing || ime) return;
    if (single) return; // 单按着还不算：配上别的键再一起发
    // 粘贴键让浏览器照常来：只有它发的 paste 里读得到本机剪贴板，还不用授权
    if (e.code === "KeyV" && (LOCAL_IS_MAC ? e.metaKey : e.ctrlKey) && !e.altKey && !e.shiftKey) return;
    // 单按 Shift 打大写照常走输入框；AltGr（欧洲键盘打特殊字符）也是
    const chord = (e.ctrlKey || e.metaKey || e.altKey) && !e.getModifierState("AltGraph");
    if ((chord || (e.shiftKey && KEYS.has(e.key)) || /^F\d+$/.test(e.key)) && to.chord(e)) return e.preventDefault();
    if (chord || !KEYS.has(e.key)) return;
    e.preventDefault();
    to.key(e.key);
  };
  const up = (e: KeyboardEvent) => {
    if (e.key === "Meta" && winAlone) to.win();
    winAlone = false;
    if (!MODIFIER.test(e.code)) letGo();
  };
  /** 本机的开始菜单、别的窗口把焦点抢走了：那一下不是给对面的。 */
  const left = () => void (winAlone = false);
  const paste = (e: ClipboardEvent) => {
    // 手机键盘上点「粘贴」也走这里：照打字发，不动电脑的剪贴板
    if (touchOnly()) return;
    e.preventDefault();
    to.paste(e.clipboardData?.getData("text/plain") ?? "");
    // 字正组到一半就粘贴：接着选字会按拼音的长度退格，删掉的是刚贴的末尾几位（可能是金额）
    if (composing) {
      taken = true;
      letGo();
    }
  };
  clear();
  box.addEventListener("paste", paste);
  box.addEventListener("input", input);
  box.addEventListener("compositionstart", start);
  box.addEventListener("compositionend", end);
  box.addEventListener("keydown", down);
  box.addEventListener("keyup", up);
  box.addEventListener("blur", left);
  box.addEventListener("focus", afresh);
  return () => {
    clearTimeout(later);
    box.removeEventListener("paste", paste);
    box.removeEventListener("input", input);
    box.removeEventListener("compositionstart", start);
    box.removeEventListener("compositionend", end);
    box.removeEventListener("keydown", down);
    box.removeEventListener("keyup", up);
    box.removeEventListener("blur", left);
    box.removeEventListener("focus", afresh);
  };
}
