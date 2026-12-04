// 代录开始前那张引导卡的卡头（A4，共享笔记「A4-代录开始前题卡-约定-11-16」第 2 节；原 operator-start.tsx 要保留的那几行）：
//   写入 公司 · 账套 · 电脑（operator.targets，writeLine 同一口径）；Express 登录：页面自己问本机 CC 桌面版（loginHere，服务端拿不到），
//   已设置写登录名，没设置一行 +「设置」（authorizeHere 后再问一次、重取 view）；
//   没电脑能写时服务端那句；documents 题卡上的事实行（card.facts：停下 / 等待的单，带原因的那句）。
// 确定之后的进度、等电脑空出来、未连接仍是代录事件，不归这张卡。

import { type FC, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Marquee } from "@/components/ui/marquee";
import { op, st } from "@/i18n";
import { reportCaught } from "@/lib/caught";
import { openSettings, useHasConnections } from "@/lib/desktop";
import type { GuideAct } from "@/lib/guide-act";
import { type GuideView, viewGuide } from "@/lib/guide-run";
import { authorizeHere, loginHere } from "./operator-shared";

type Login = { set: boolean; user: string } | null;
/** 问本机 CC 桌面版 Express 登录（展示页换成替身）。 */
let askLogin: () => Promise<Login> = loginHere;
export const setGuideLogin = (next: () => Promise<Login>) => { askLogin = next; };
import { writeLine } from "./operator-start";
import { PlainText, shownText } from "@/components/plain-text";

type Act = GuideAct;

/** 代录卡的卡头（卡片骨架的头一行）：写入 公司 · 账套 · 电脑；不是代录回 null（用业务名）。 */
export function operatorTitle(view: GuideView): string | null {
  const block = view.operator;
  return block ? writeLine({ company: view.company ?? "", company_title: block.targets[0]?.connection_title }, block.targets) : null;
}

/** 「连接」入口（12-05：没有账套这类写不了的，原来卡上只有灰按钮、没有去处）：打开设置里的「连接」（同选公司弹窗一家都没有时那枚，
 *  company-picker.tsx）；没有这一栏的地方不出。 */
export const ConnectButton: FC<{ busy?: boolean }> = ({ busy }) => {
  const has = useHasConnections();
  if (!has) return null;
  return (
    <Button type="button" variant="secondary" size="xs" data-slot="cc-guide-connect" disabled={busy} onClick={() => openSettings("connections")}>
      {st.connect}
    </Button>
  );
};

/** 卡头下面那几行：Express 登录、没电脑那句、事实行（卡头本身由卡片骨架画，见 operatorTitle）。 */
export const GuideOperatorHead: FC<{ view: GuideView; busy: boolean; act: Act }> = ({ view, busy, act }) => {
  const block = view.operator;
  // 事实行只认文字（约定：服务端已翻好的一句）；旧服务端交来对象时跳过，不把整页渲染崩（12-04 拼车 O2）
  const facts = Object.values(view.card?.facts ?? {}).flat().map(shownText).filter(Boolean);
  const [login, setLogin] = useState<Login>(null);
  const operator = !!block;
  useEffect(() => {
    if (!operator) return;
    let alive = true;
    void askLogin().then((found) => alive && setLogin(found), (err) => reportCaught(err, "guide-login"));
    return () => { alive = false; };
  }, [operator]);
  const connect = view.card?.act === "connect" && facts.length > 0;
  if (!(block && login) && !block?.computer && !facts.length) return null;
  const setUp = () => act(async () => {
    try {
      if (await authorizeHere()) setLogin(await askLogin());
    } catch (err) {
      reportCaught(err, "guide-authorize");
    }
    return viewGuide(view.run);
  });
  return (
    <div data-slot="cc-guide-operator" className="cc-op-before-body">
      {block && login?.set && login.user && (
        <div className="cc-op-line" data-slot="cc-op-login-user">
          <Marquee className="min-w-0 flex-1 truncate">{op.expressLogin}</Marquee>
          <span>{login.user}</span>
        </div>
      )}
      {block && login?.set === false && (
        <div className="cc-op-line" data-slot="cc-op-login">
          <Marquee className="min-w-0 flex-1 truncate">{op.reason.login_missing}</Marquee>
          <Button type="button" variant="secondary" size="xs" data-slot="cc-op-authorize" disabled={busy} onClick={setUp}>{op.setUp}</Button>
        </div>
      )}
      {block?.computer && (
        <div className="cc-op-line" data-slot="cc-op-computer"><span className="min-w-0 flex-1 wrap-break-word">{block.computer}</span></div>
      )}
      {facts.map((fact) => (
        <div key={fact} className="cc-op-line" data-slot="cc-guide-fact"><span className="min-w-0 flex-1 wrap-break-word"><PlainText value={fact} /></span></div>
      ))}
      {connect && (
        <div className="cc-op-line" data-slot="cc-guide-fact-act"><ConnectButton busy={busy} /></div>
      )}
    </div>
  );
};
