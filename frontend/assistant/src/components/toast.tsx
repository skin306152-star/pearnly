// 轻提示：页面底部居中一条，自己消失，不挡操作。只用来告知（做成了什么、没做成的原因）；要人重试、要人选的不用它。
import { useCallback, useEffect, useRef, useState } from "react";

const SHOW_MS = 2600;

export function useToast() {
  const [message, setMessage] = useState("");
  const timer = useRef<number>(0);
  const show = useCallback((text: string) => {
    setMessage(text);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setMessage(""), SHOW_MS);
  }, []);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const node = message ? <div className="cc-toast" role="status">{message}</div> : null;
  return { show, node };
}
